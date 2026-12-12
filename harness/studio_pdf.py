"""Studio PDF translation: a PDF page <-> editable scene objects.

Runs only inside the Studio worker (PyMuPDF). The app's copy of the file (state/base.pdf) is never changed; every save
is made from it plus the scene, so saving twice never compounds a loss.

In: a page is taken apart into
  text    one object per text block (its words, font, size and colour are read out; the glyphs stay the PDF's own),
  image   one per placed picture,
  shape   simple vector paths (rectangles, lines, ovals, short paths), redrawn from their own numbers,
  region  a dense cluster of vector paths (a chart, a diagram) with the labels inside it, kept as one vector object.
Each text, image and region object remembers where it came from (`src`): on screen it is shown as a crisp cut-out of
the page, and on export the very same PDF content is lifted out and placed where the object now is, so moved text is
still real text in its original embedded font and a moved chart is still vector.

Out: a page nobody touched is copied through as it is. A changed page is put together again in the scene's order from
those lifted pieces, the redrawn shapes, and whatever was added or re-typed (drawn by studio_draw.Renderer)."""
import hashlib
import json
import math
import re
import shutil
import time
from pathlib import Path

import pymupdf as fitz

import studio_draw as D

R_TEXT_KEEP, R_TEXT_DROP = fitz.PDF_REDACT_TEXT_NONE, fitz.PDF_REDACT_TEXT_REMOVE
R_IMG_KEEP, R_IMG_DROP = fitz.PDF_REDACT_IMAGE_NONE, fitz.PDF_REDACT_IMAGE_REMOVE
R_ART_KEEP, R_ART_TOUCHED = fitz.PDF_REDACT_LINE_ART_NONE, fitz.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED
EPS = 0.02


def slug(text, n=22):
    words = re.findall(r"[A-Za-z0-9]+", str(text or "").lower())
    out = ""
    for w in words[:4]:
        if len(out) + len(w) + 1 > n:
            break
        out += ("_" if out else "") + w
    return out


def r4(rect):
    return [round(float(v), 2) for v in rect]


def _union(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _inside(inner, outer, pad=0.0):
    return inner[0] >= outer[0] - pad and inner[1] >= outer[1] - pad and inner[2] <= outer[2] + pad and inner[3] <= outer[3] + pad


def _center_in(r, outer, pad=0.0):
    cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
    return outer[0] - pad <= cx <= outer[2] + pad and outer[1] - pad <= cy <= outer[3] + pad


def _area(r):
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _touch(a, b, gap=0.0):
    return a[0] <= b[2] + gap and b[0] <= a[2] + gap and a[1] <= b[3] + gap and b[1] <= a[3] + gap


def save_png(pix, path):
    """Write a pixmap as PNG, quickly (the pictures are for the screen; a light compression is three times faster).
    PyMuPDF's alpha pixmaps store premultiplied samples, so decode as PIL 'RGBa' and convert to straight 'RGBA'."""
    try:
        from PIL import Image
        if pix.alpha:
            im = Image.frombuffer("RGBa", (pix.width, pix.height), pix.samples, "raw", "RGBa", pix.stride, 1).convert("RGBA")
        else:
            im = Image.frombuffer("RGB", (pix.width, pix.height), pix.samples, "raw", "RGB", pix.stride, 1)
        im.save(str(path), "PNG", compress_level=1)
    except Exception:
        pix.save(str(path))


class Ids:
    def __init__(self, prefix, taken=None):
        self.prefix, self.taken, self.n = prefix, set(taken or ()), {}

    def make(self, base, numbered=False):
        base = re.sub(r"[^a-z0-9_]", "", str(base).lower()) or "el"
        if numbered or not base:
            self.n[base] = self.n.get(base, 0) + 1
            cand = f"{self.prefix}_{base}{self.n[base]}"
            while cand in self.taken:
                self.n[base] += 1
                cand = f"{self.prefix}_{base}{self.n[base]}"
        else:
            cand, k = f"{self.prefix}_{base}", 1
            while cand in self.taken:
                k += 1
                cand = f"{self.prefix}_{base}{k}"
        self.taken.add(cand)
        return cand


# ------------------------------------------------------------------------------------------------ taking a page apart
def _text_blocks(page, fonts):
    flags = fitz.TEXT_PRESERVE_LIGATURES | fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP
    d = page.get_text("dict", flags=flags)
    out = []
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        lines = []
        for ln in b.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s.get("text")]
            if not spans or not "".join(s["text"] for s in spans).strip():
                continue
            lines.append({"bbox": list(ln["bbox"]), "spans": spans, "dir": ln.get("dir") or (1, 0)})
        if not lines:
            continue
        # labels that sit side by side on one row with a clear gap are separate objects, not one paragraph
        parent = list(range(len(lines)))

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        for i in range(len(lines)):
            a = lines[i]["bbox"]
            em = max(s["size"] for s in lines[i]["spans"])
            for j in range(i + 1, len(lines)):
                c = lines[j]["bbox"]
                em_j = max(s["size"] for s in lines[j]["spans"])
                same_row = min(a[3], c[3]) - max(a[1], c[1]) > 0.5 * min(a[3] - a[1], c[3] - c[1])
                hgap = max(a[0], c[0]) - min(a[2], c[2])
                if same_row:
                    join = hgap < min(em, em_j) * 0.9
                else:
                    vgap = max(a[1], c[1]) - min(a[3], c[3])
                    size_ratio = max(em, em_j) / max(0.1, min(em, em_j))
                    join = hgap < 0 and vgap < min(em, em_j) * 1.1 and size_ratio <= 1.35
                if join:
                    parent[find(j)] = find(i)
        groups = {}
        for i in range(len(lines)):
            groups.setdefault(find(i), []).append(lines[i])
        for grp in groups.values():
            grp.sort(key=lambda ln: (round(ln["bbox"][1] / 2), ln["bbox"][0]))
            merged = []
            for ln in grp:                                    # pieces of one row read as one line
                if merged and min(merged[-1]["bbox"][3], ln["bbox"][3]) - max(merged[-1]["bbox"][1], ln["bbox"][1]) > 0.5 * (ln["bbox"][3] - ln["bbox"][1]) \
                        and ln["bbox"][0] >= merged[-1]["bbox"][0]:
                    prev = merged[-1]
                    if ln["bbox"][0] - prev["bbox"][2] > 0.15 * ln["spans"][0]["size"] and not prev["spans"][-1]["text"].endswith(" ") and not ln["spans"][0]["text"].startswith(" "):
                        prev["spans"] = prev["spans"] + [{**ln["spans"][0], "text": " " + ln["spans"][0]["text"]}] + ln["spans"][1:]
                    else:
                        prev["spans"] = prev["spans"] + ln["spans"]
                    prev["bbox"] = _union(prev["bbox"], ln["bbox"])
                else:
                    merged.append({"bbox": list(ln["bbox"]), "spans": list(ln["spans"]), "dir": ln["dir"]})
            rect = list(merged[0]["bbox"])
            for ln in merged[1:]:
                rect = _union(rect, ln["bbox"])
            if rect[2] - rect[0] < 0.5 or rect[3] - rect[1] < 0.5:
                continue
            out.append({"rect": rect, "lines": merged})
    return out


def _block_element(b, fonts):
    """A text block's words and look, as the scene's text fields."""
    weight = {}
    for ln in b["lines"]:
        for s in ln["spans"]:
            k = (s["font"], round(s["size"], 1), s["color"], s["flags"])
            weight[k] = weight.get(k, 0) + len(s["text"].strip())
    (dfont, dsize, dcolor, dflags) = max(weight, key=weight.get)
    serif, mono = bool(dflags & 4), bool(dflags & 8)
    fam = fonts.family(dfont, serif=serif, mono=mono)
    is_bold = lambda name, fl: bool(fl & 16) or bool(re.search(r"bold|black|heavy|semibold|demi", name, re.I))
    is_ital = lambda name, fl: bool(fl & 2) or bool(re.search(r"italic|oblique", name, re.I))
    base = {"font": fam, "size": round(dsize, 2), "color": D.hexc(dcolor), "b": is_bold(dfont, dflags), "i": is_ital(dfont, dflags)}
    x0, x1 = b["rect"][0], b["rect"][2]
    width = max(1.0, x1 - x0)
    paras, cur = [], None
    prev = None
    pitches = []
    for ln in b["lines"]:
        text = "".join(s["text"] for s in ln["spans"])
        lead = text.lstrip()[:2]
        bullet = bool(re.match(r"^[•●◦▪–‣⁃\-\*]\s", lead + " ")) and len(text.strip()) > 2
        new = cur is None
        if prev is not None:
            pitch = ln["bbox"][1] - prev["bbox"][1]
            if 0 < pitch < dsize * 4:
                pitches.append(pitch)
            short = (x1 - prev["bbox"][2]) > max(width * 0.22, dsize * 2.5)
            gap = pitch > (prev["bbox"][3] - prev["bbox"][1]) * 1.55
            if bullet or gap or (short and len(b["lines"]) > 2):
                new = True
        if new:
            cur = {"r": []}
            if bullet:
                cur["list"] = "bullet"
            paras.append(cur)
        elif cur["r"]:
            last = cur["r"][-1]
            if last["t"].endswith("-") and len(last["t"]) > 2 and last["t"][-2].isalpha():
                last["t"] = last["t"][:-1]                          # a word split by a hyphen at the line end
            elif not last["t"].endswith(" "):
                last["t"] += " "
        first = True
        for s in ln["spans"]:
            t = s["text"]
            if first and bullet:
                t = re.sub(r"^\s*[•●◦▪–‣⁃\-\*]\s*", "", t)
            first = False
            if not t:
                continue
            run = {"t": t}
            sb, si = is_bold(s["font"], s["flags"]), is_ital(s["font"], s["flags"])
            if sb != base["b"]:
                run["b"] = sb
            if si != base["i"]:
                run["i"] = si
            if abs(s["size"] - dsize) > 0.25:
                if s["flags"] & 1 and s["size"] < dsize:
                    run["sup"] = True
                else:
                    run["size"] = round(s["size"], 2)
            if s["color"] != dcolor:
                run["color"] = D.hexc(s["color"])
            sfam = fonts.family(s["font"], serif=bool(s["flags"] & 4), mono=bool(s["flags"] & 8))
            if sfam != fam:
                run["font"] = sfam
            prevr = cur["r"][-1] if cur["r"] else None
            if prevr and {k: v for k, v in prevr.items() if k != "t"} == {k: v for k, v in run.items() if k != "t"}:
                prevr["t"] += t
            else:
                cur["r"].append(run)
        prev = ln
    for p in paras:
        if p["r"]:
            p["r"][-1]["t"] = p["r"][-1]["t"].rstrip()
    paras = [p for p in paras if any(r["t"] for r in p["r"])]
    lefts = [ln["bbox"][0] - x0 for ln in b["lines"]]
    rights = [x1 - ln["bbox"][2] for ln in b["lines"]]
    align = "left"
    if len(b["lines"]) > 1:
        tol = max(1.0, dsize * 0.25)
        ragged_l, ragged_r = max(lefts) > tol, max(rights) > tol
        if ragged_l and ragged_r and all(abs(l - r) <= tol * 2 for l, r in zip(lefts, rights)):
            align = "center"
        elif ragged_l and not ragged_r:
            align = "right"
        elif not ragged_l and not ragged_r and len(b["lines"]) > 2:
            align = "justify"
    lh = 1.2
    if pitches:
        pitches.sort()
        lh = max(0.9, min(2.6, round(pitches[len(pitches) // 2] / dsize, 2)))
    el = {"t": "text", **base, "paras": paras, "lh": lh}
    if align != "left":
        el["align"] = align
    d0 = b["lines"][0]["dir"]
    if abs(d0[1]) > 0.01:
        el["dir"] = round(math.degrees(math.atan2(d0[1], d0[0])), 1)        # the text itself runs at an angle
    return el


def _path_d(items, rect, close=False):
    """A drawing's segments as SVG path data relative to its own box."""
    x0, y0 = rect[0], rect[1]
    out, cur, start = [], None, None

    def pt(p):
        return f"{p[0] - x0:.2f} {p[1] - y0:.2f}"

    def move(p):
        nonlocal cur, start
        if cur is None or abs(cur[0] - p[0]) > EPS or abs(cur[1] - p[1]) > EPS:
            if close and cur is not None and start is not None:
                out.append("Z")
            out.append("M" + pt(p))
            start = p
        cur = p

    for it in items:
        op = it[0]
        if op == "l":
            move(it[1])
            out.append("L" + pt(it[2]))
            cur = it[2]
        elif op == "c":
            move(it[1])
            out.append("C" + pt(it[2]) + " " + pt(it[3]) + " " + pt(it[4]))
            cur = it[4]
        elif op == "re":
            if close and cur is not None and start is not None:
                out.append("Z")
            r = it[1]
            out.append(f"M{pt((r[0], r[1]))}L{pt((r[2], r[1]))}L{pt((r[2], r[3]))}L{pt((r[0], r[3]))}Z")
            cur = start = None
        elif op == "qu":
            if close and cur is not None and start is not None:
                out.append("Z")
            q = it[1]
            out.append(f"M{pt(q[0])}L{pt(q[1])}L{pt(q[3])}L{pt(q[2])}Z")
            cur = start = None
    if close and cur is not None and start is not None:
        out.append("Z")
    return "".join(out)


def _simple(dr):
    """'rect' | 'ellipse' | 'line' | 'round' (rounded rectangle) | None for a path that is one plain figure."""
    items = dr["items"]
    ops = [it[0] for it in items]
    if ops == ["re"]:
        return "rect"
    if ops == ["qu"]:
        q = items[0][1]
        if abs(q[0][1] - q[1][1]) < EPS and abs(q[0][0] - q[2][0]) < EPS:
            return "rect"
        return None
    if ops == ["l"]:
        return "line"
    if len(ops) == 4 and all(o == "c" for o in ops):
        return "ellipse"
    if all(o == "l" for o in ops) and 3 <= len(ops) <= 5:
        pts = [items[0][1]] + [it[2] for it in items]
        xs, ys = sorted({round(p[0], 1) for p in pts}), sorted({round(p[1], 1) for p in pts})
        if len(xs) == 2 and len(ys) == 2 and all(abs(a[0] - b[0]) < 0.06 or abs(a[1] - b[1]) < 0.06 for a, b in zip(pts, pts[1:])):
            return "rect"
        return None
    if 6 <= len(ops) <= 9 and ops.count("c") == 4 and ops.count("l") in (2, 3, 4, 5):
        for it in items:                                    # every straight side must be level or upright
            if it[0] == "l" and abs(it[1][0] - it[2][0]) > 0.06 and abs(it[1][1] - it[2][1]) > 0.06:
                return None
        return "round"
    return None


def _fill_ratio(dr):
    """How much of its own box a path's outline covers (1 for a rectangle, 0.79 for an oval, small for a thin stroke)."""
    r = dr["rect"]
    box = _area(r)
    if box <= 0:
        return 0.0
    pts = []
    for it in dr["items"]:
        if it[0] == "l":
            pts += [it[1], it[2]]
        elif it[0] == "c":
            pts += [it[1], it[4]]
        elif it[0] == "re":
            q = it[1]
            pts += [(q[0], q[1]), (q[2], q[1]), (q[2], q[3]), (q[0], q[3])]
        elif it[0] == "qu":
            q = it[1]
            pts += [q[0], q[1], q[3], q[2]]
    if len(pts) < 3:
        return 0.0
    a = 0.0
    for k in range(len(pts)):
        x1, y1 = pts[k]
        x2, y2 = pts[(k + 1) % len(pts)]
        a += x1 * y2 - x2 * y1
    return min(1.0, abs(a) / 2 / box)


def _figures(dr):
    """How many separate plain figures a path draws: thirty bars drawn as one path are thirty; a path with curves
    (a letter's outline, a rounded box, an icon) is one whatever it is made of."""
    if any(it[0] == "c" for it in dr["items"]):
        return 1
    return _subpaths(dr)


def _subpaths(dr):
    n, cur = 0, None
    for it in dr["items"]:
        if it[0] in ("re", "qu"):
            n += 1
            cur = None
        else:
            if cur is None or abs(cur[0] - it[1][0]) > EPS or abs(cur[1] - it[1][1]) > EPS:
                n += 1
            cur = it[-1]
    return n


def _round_radius(dr):
    best = 0.0
    for it in dr["items"]:
        if it[0] == "c":
            best = max(best, abs(it[1][0] - it[4][0]), abs(it[1][1] - it[4][1]))
    return round(best, 2)


_PDF_TOK_RE = re.compile(
    rb"%[^\r\n]*"
    rb"|\((?:\\.|[^\\()])*\)"
    rb"|<<|>>|\[|\]|<[0-9A-Fa-f\s]*>"
    rb"|/[^\s<>\[\]()/{}%]+"
    rb"|[^\s<>\[\]()/{}%]+"
)
_XREF_PAIR_RE = re.compile(r"/([^\s<>\[\]()/{}%]+)\s+(\d+)\s+0\s+R")
_SOLID_FILL_OPS = frozenset((b"g", b"rg", b"k"))
_SOLID_STROKE_OPS = frozenset((b"G", b"RG", b"K"))
_PAINT_FILL_OPS = frozenset((b"f", b"F", b"f*"))
_PAINT_STROKE_OPS = frozenset((b"S", b"s"))
_PAINT_BOTH_OPS = frozenset((b"B", b"B*", b"b", b"b*"))


def _res_subdict(doc, owner_xref, key):
    """Resolve /Resources/<key> dict text for a page or Form XObject."""
    try:
        rk, rv = doc.xref_get_key(owner_xref, f"Resources/{key}")
    except Exception:
        return ""
    if rk == "dict":
        return rv
    if rk == "xref":
        try:
            return doc.xref_object(int(rv.split()[0]))
        except Exception:
            return ""
    if rk == "null":
        try:
            rk2, rv2 = doc.xref_get_key(owner_xref, "Resources")
            if rk2 == "xref":
                rx = int(rv2.split()[0])
                rk3, rv3 = doc.xref_get_key(rx, key)
                if rk3 == "dict":
                    return rv3
                if rk3 == "xref":
                    return doc.xref_object(int(rv3.split()[0]))
        except Exception:
            pass
    return ""


_INLINE_BI_RE = re.compile(rb"(?:^|[\s\[\]()<>/{}%])BI(?=[\s/])(.*?)(?:[\s])ID(?=[\s])", re.S)
_INLINE_W_RE = re.compile(rb"/(?:W|Width)\s+(\d+)")
_INLINE_H_RE = re.compile(rb"/(?:H|Height)\s+(\d+)")


def _inline_image_sizes(stream_bytes):
    """Extract (width, height) pairs for any inline images (`BI ... ID ... EI`) in a PDF content stream."""
    if not stream_bytes or b"BI" not in stream_bytes:
        return set()
    sizes = set()
    for m in _INLINE_BI_RE.finditer(stream_bytes):
        hdr = m.group(1)
        mw = _INLINE_W_RE.search(hdr)
        mh = _INLINE_H_RE.search(hdr)
        if mw and mh:
            try:
                sizes.add((int(mw.group(1)), int(mh.group(1))))
            except Exception:
                pass
    return sizes


def _walk_page_xobject_images(page):
    """Recursively walk /Resources/XObject through all Form XObjects (by xref, unlimited depth, cycle-safe).

    PyMuPDF's page.get_images() can miss /Image XObjects inside deeply nested or same-named Form XObjects (such as
    repeated /Fm1 or /fullpage wrappers), causing page.get_image_info(xrefs=True) to report xref=0. Walking only
    /Resources/XObject finds every real page-content /Image XObject (and inline BI..EI images) without descending
    into /ExtGState/SMask drop shadows or /Pattern tiling/shading patterns.
    """
    doc = page.parent
    by_wh = {}
    inline_sizes = set()
    seen_forms = set()
    seen_imgs = set()
    try:
        inline_sizes.update(_inline_image_sizes(page.read_contents()))
    except Exception:
        pass

    def walk(owner_xref):
        xo_txt = _res_subdict(doc, owner_xref, "XObject")
        for _name, xnum in _XREF_PAIR_RE.findall(xo_txt):
            try:
                x = int(xnum)
                tk, tv = doc.xref_get_key(x, "Subtype")
            except Exception:
                continue
            if tk == "name" and tv == "/Image":
                if x in seen_imgs:
                    continue
                seen_imgs.add(x)
                try:
                    wk, wv = doc.xref_get_key(x, "Width")
                    hk, hv = doc.xref_get_key(x, "Height")
                    if wk == "int" and hk == "int":
                        by_wh.setdefault((int(wv), int(hv)), []).append(x)
                except Exception:
                    pass
            elif tk == "name" and tv == "/Form":
                if x in seen_forms:
                    continue
                seen_forms.add(x)
                try:
                    raw = doc.xref_stream(x)
                    if raw and b"BI" in raw:
                        inline_sizes.update(_inline_image_sizes(raw))
                except Exception:
                    pass
                walk(x)

    if doc is not None:
        walk(page.xref)
    return by_wh, inline_sizes


def _filter_stream_special(doc, owner_xref, stream_bytes, keep_shades=True, keep_smasks=False, form_cache=None, init_smask=False):
    """Keep graphics state, clips, transforms, and only shading/Pattern and/or SMask-masked paints; turn solid paints into `n`."""
    form_cache = {} if form_cache is None else form_cache
    smask_on, smask_off = set(), set()
    if keep_smasks:
        gs_txt = _res_subdict(doc, owner_xref, "ExtGState")
        for name, xnum in _XREF_PAIR_RE.findall(gs_txt):
            try:
                sk, sv = doc.xref_get_key(int(xnum), "SMask")
                bname = b"/" + name.encode("latin-1")
                if sk in ("dict", "xref"):
                    smask_on.add(bname)
                elif sk == "name" and sv == "/None":
                    smask_off.add(bname)
            except Exception:
                pass
    form_xobjs = {}
    xo_txt = _res_subdict(doc, owner_xref, "XObject")
    for name, xnum in _XREF_PAIR_RE.findall(xo_txt):
        try:
            x = int(xnum)
            tk, tv = doc.xref_get_key(x, "Subtype")
            if tk == "name" and tv == "/Form":
                form_xobjs[b"/" + name.encode("latin-1")] = x
        except Exception:
            pass

    raw_bytes = stream_bytes or b""
    if not form_xobjs:
        if keep_shades and not keep_smasks and b"sh" not in raw_bytes and b"/Pattern" not in raw_bytes:
            return b"", False
        if keep_smasks and not keep_shades and not init_smask and not smask_on:
            return b"", False

    tokens = _PDF_TOK_RE.findall(raw_bytes)
    out, ops_buf = [], []
    stack = [[False, False, bool(init_smask)]]  # [fill_is_pattern, stroke_is_pattern, smask_on]
    has_kept = False

    def is_op(tok):
        c = tok[0:1]
        return c not in b"/([<0123456789+-.%>" and tok not in (b"true", b"false", b"null", b"]", b">>")

    for tok in tokens:
        if tok.startswith(b"%"):
            continue
        if not is_op(tok):
            ops_buf.append(tok)
            continue
        op = tok
        if op == b"q":
            stack.append(stack[-1][:])
            out.extend(ops_buf); out.append(op); ops_buf = []
        elif op == b"Q":
            if len(stack) > 1:
                stack.pop()
            out.extend(ops_buf); out.append(op); ops_buf = []
        elif op == b"cs":
            stack[-1][0] = bool(ops_buf and ops_buf[-1] == b"/Pattern")
            out.extend(ops_buf); out.append(op); ops_buf = []
        elif op == b"CS":
            stack[-1][1] = bool(ops_buf and ops_buf[-1] == b"/Pattern")
            out.extend(ops_buf); out.append(op); ops_buf = []
        elif op in _SOLID_FILL_OPS:
            stack[-1][0] = False
            out.extend(ops_buf); out.append(op); ops_buf = []
        elif op in _SOLID_STROKE_OPS:
            stack[-1][1] = False
            out.extend(ops_buf); out.append(op); ops_buf = []
        elif op == b"gs":
            if ops_buf:
                gn = ops_buf[-1]
                if gn in smask_on:
                    stack[-1][2] = True
                elif gn in smask_off:
                    stack[-1][2] = False
            out.extend(ops_buf); out.append(op); ops_buf = []
        elif op == b"sh":
            if keep_shades:
                has_kept = True
                out.extend(ops_buf); out.append(op)
            ops_buf = []
        elif op == b"Do":
            nm = ops_buf[-1] if ops_buf else None
            if nm in form_xobjs:
                fx = form_xobjs[nm]
                child_sm = bool(keep_smasks and stack[-1][2])
                ckey = (fx, child_sm)
                if ckey not in form_cache:
                    form_cache[ckey] = False  # cycle guard
                    try:
                        fraw = doc.xref_stream(fx)
                    except Exception:
                        fraw = b""
                    ffilt, fkept = _filter_stream_special(
                        doc, fx, fraw, keep_shades=keep_shades, keep_smasks=keep_smasks,
                        form_cache=form_cache, init_smask=child_sm,
                    )
                    form_cache[ckey] = fkept
                    if fkept and not child_sm:
                        try:
                            doc.update_stream(fx, ffilt)
                        except Exception:
                            pass
                if form_cache[ckey]:
                    has_kept = True
                    out.extend(ops_buf); out.append(op)
            ops_buf = []
        elif op in _PAINT_FILL_OPS:
            fp, _, sm = stack[-1]
            if (keep_shades and fp) or (keep_smasks and sm):
                has_kept = True
                out.extend(ops_buf); out.append(op)
            else:
                out.extend(ops_buf); out.append(b"n")
            ops_buf = []
        elif op in _PAINT_STROKE_OPS:
            _, sp, sm = stack[-1]
            if (keep_shades and sp) or (keep_smasks and sm):
                has_kept = True
                out.extend(ops_buf); out.append(op)
            else:
                out.extend(ops_buf); out.append(b"n")
            ops_buf = []
        elif op in _PAINT_BOTH_OPS:
            fp, sp, sm = stack[-1]
            kf = (keep_shades and fp) or (keep_smasks and sm)
            ks = (keep_shades and sp) or (keep_smasks and sm)
            if kf and ks:
                has_kept = True
                out.extend(ops_buf); out.append(op)
            elif kf:
                has_kept = True
                out.extend(ops_buf); out.append(b"f*" if op.endswith(b"*") else b"f")
            elif ks:
                has_kept = True
                out.extend(ops_buf); out.append(b"S")
            else:
                out.extend(ops_buf); out.append(b"n")
            ops_buf = []
        else:
            out.extend(ops_buf); out.append(op); ops_buf = []
    if ops_buf:
        out.extend(ops_buf)
    return b" ".join(out), has_kept


def _is_trivial_clip(cl, r, W, H):
    """True when a clip is a single axis-aligned rectangle that already encloses `r` (so it clips nothing of `r`)."""
    items = cl.get("items") or []
    if not items:
        return True
    sc = cl.get("scissor")
    if not sc:
        return True
    encloses = sc[0] <= r[0] + 0.25 and sc[1] <= r[1] + 0.25 and sc[2] >= r[2] - 0.25 and sc[3] >= r[3] - 0.25
    if not encloses:
        return False
    if len(items) == 1 and items[0][0] == "re":
        return True
    # full-page axis-aligned quad or 4-edge rect clip
    if sc[0] <= 1.0 and sc[1] <= 1.0 and sc[2] >= W - 1.0 and sc[3] >= H - 1.0 and _simple({"items": items}) == "rect":
        return True
    return False


def decompose(page, fonts, ids, pno):
    """A page's objects in drawing order. Returns (elements, background colour, info); info is what the worker keeps to
    lift each piece out again (the rectangles of every block, picture, shade and region)."""
    W, H = page.rect.width, page.rect.height
    page_area = W * H
    diag = math.hypot(W, H)
    blocks = _text_blocks(page, fonts)
    try:
        images_raw = [im for im in page.get_image_info(hashes=True, xrefs=True) if im["bbox"][2] - im["bbox"][0] > 1.5 and im["bbox"][3] - im["bbox"][1] > 1.5]
    except Exception:
        try:
            images_raw = [im for im in page.get_image_info(xrefs=True) if im["bbox"][2] - im["bbox"][0] > 1.5 and im["bbox"][3] - im["bbox"][1] > 1.5]
        except Exception:
            images_raw = []
    try:
        log = page.get_bboxlog()
    except Exception:
        log = []
    try:
        ext_drawings = page.get_cdrawings(extended=True)
    except Exception:
        try:
            ext_drawings = page.get_cdrawings()
        except Exception:
            ext_drawings = []
    bg = None
    paths = []
    stack = []
    orphan_clips = []
    used_stack = set()
    last_seq = 0
    for idx, dr in enumerate(ext_drawings):
        lvl = dr.get("level", 0)
        while stack and stack[-1][1].get("level", 0) >= lvl:
            old_idx, old_d, old_seq = stack.pop()
            if old_d.get("type") == "clip" and old_idx not in used_stack:
                sc = old_d.get("scissor")
                if sc and 4.0 < (sc[2] - sc[0]) < W * 0.98 and (sc[3] - sc[1]) > 4.0:
                    orphan_clips.append((old_seq, list(sc)))
        dtype = dr.get("type")
        if dtype in ("clip", "group"):
            stack.append((idx, dr, last_seq))
            continue
        if dtype not in ("f", "s", "fs") or not dr.get("items"):
            continue
        seq = dr.get("seqno", len(paths))
        last_seq = max(last_seq, seq)
        for si, _, _ in stack:
            used_stack.add(si)
        r = list(dr.get("rect") or (0, 0, 0, 0))
        if r[2] < 0 or r[3] < 0 or r[0] > W or r[1] > H:
            continue
        group_op = 1.0
        eff_clips = []
        for _, s, _ in stack:
            st = s.get("type")
            if st == "group":
                gop = s.get("opacity")
                if gop is not None:
                    group_op *= float(gop)
            elif st == "clip" and not _is_trivial_clip(s, r, W, H):
                eff_clips.append(s)
        fill = dr.get("fill") if "f" in dtype else None
        stroke = dr.get("color") if "s" in dtype else None
        fop = (1.0 if dr.get("fill_opacity") is None else float(dr["fill_opacity"])) * group_op
        sop = (1.0 if dr.get("stroke_opacity") is None else float(dr["stroke_opacity"])) * group_op
        if fill is not None and fop <= 0.002:
            fill = None
        if stroke is not None and sop <= 0.002:
            stroke = None
        if fill is None and stroke is None:
            continue
        if fill is not None and stroke is None and not paths and not eff_clips and _area(r) >= page_area * 0.985 and _simple(dr) == "rect" and fop >= 0.99:
            c = D.hexc(fill)
            if bg is None or bg == c:
                bg = c                                       # the page's own background, not an object
                continue
        paths.append({"rect": r, "dr": dr, "seq": seq, "simple": _simple(dr), "clips": eff_clips,
                      "fill": fill, "stroke": stroke, "fop": fop, "sop": sop})
    while stack:
        old_idx, old_d, old_seq = stack.pop()
        if old_d.get("type") == "clip" and old_idx not in used_stack:
            sc = old_d.get("scissor")
            if sc and 4.0 < (sc[2] - sc[0]) < W * 0.98 and (sc[3] - sc[1]) > 4.0:
                orphan_clips.append((old_seq, list(sc)))

    # ---- separate real images (including those inside nested Form XObjects and inline images),
    #      soft-mask drop shadows (cs==1 virtual images matching a low-opacity fill), and gradients/shades
    virtual_imgs = [im for im in images_raw if not im.get("xref")]
    images = [im for im in images_raw if im.get("xref")]
    xobj_by_wh, inline_sizes = ({}, set())
    md5_cache = {}
    fill_img_bbs = [bb for kind, bb in log if kind == "fill-image"]

    def _matches_fill_image(bb):
        return (not log) or any(all(abs(a - b) <= 2.0 for a, b in zip(bb, fbb)) for fbb in fill_img_bbs)

    def _xref_md5(x):
        if x not in md5_cache:
            doc = page.parent
            digs = set()
            if doc is not None:
                for fn in (doc.xref_stream, doc.xref_stream_raw):
                    try:
                        b = fn(x)
                        if b:
                            digs.add(hashlib.md5(b).digest())
                    except Exception:
                        pass
            md5_cache[x] = digs
        return md5_cache[x]

    if virtual_imgs:
        xobj_by_wh, inline_sizes = _walk_page_xobject_images(page)

    smask_bboxes = []
    shade_imgs = []
    smask_paths = set()
    for im in virtual_imgs:
        bb = list(im["bbox"])
        wh = (int(im.get("width") or 0), int(im.get("height") or 0))
        # 1. Real /Image XObjects inside nested Form XObjects (PyMuPDF's get_images can skip deeply nested or
        #    same-named Form XObjects and report xref=0). Never matches ExtGState/SMask or Pattern resources.
        cands = xobj_by_wh.get(wh) or []
        if cands:
            dig = im.get("digest")
            matched_x = 0
            if dig:
                for cx in cands:
                    if dig in _xref_md5(cx):
                        matched_x = cx
                        break
            if matched_x:
                images.append({**im, "xref": matched_x})
                continue
            if len(cands) == 1 and _matches_fill_image(bb):
                images.append({**im, "xref": cands[0]})
                continue
            if _matches_fill_image(bb):
                images.append({**im, "xref": 0})
                continue
        # 2. Soft-mask drop shadows (grayscale virtual image from ExtGState/SMask matching a low-opacity fill)
        matched = False
        if im.get("colorspace") == 1:
            for pi, p in enumerate(paths):
                if pi in smask_paths:
                    continue
                pr = p["rect"]
                if p["fill"] is not None and p["stroke"] is None and p["fop"] <= 0.35 and all(abs(a - b) <= 2.0 for a, b in zip(pr, bb)):
                    smask_paths.add(pi)
                    smask_bboxes.append(bb)
                    matched = True
                    break
        if matched:
            continue
        # 3. Inline images (BI ... ID ... EI) inside the page or Form XObjects
        if wh in inline_sizes and _matches_fill_image(bb):
            images.append({**im, "xref": 0})
            continue
        # 4. Remaining virtual images are shadings / gradients / tiling patterns
        shade_imgs.append(im)
    if smask_paths:
        paths = [p for pi, p in enumerate(paths) if pi not in smask_paths]
    # Also check bboxlog for fill-shade entries to assign accurate z-order to standalone shades
    shade_log_seqs = [seq for seq, (kind, _bb) in enumerate(log) if kind == "fill-shade"]
    standalone_shades = []
    bg_shade = False
    for si, im in enumerate(shade_imgs):
        bb = list(im["bbox"])
        r = [max(0.0, bb[0]), max(0.0, bb[1]), min(W, bb[2]), min(H, bb[3])]
        if _area(r) >= page_area * 0.90:
            bg_shade = True                                  # full-page gradient stays on the page background (rest.png)
            continue
        z = None
        for oseq, osc in orphan_clips:
            if all(abs(a - b) <= 3.0 for a, b in zip(r, osc)):
                z = oseq + 0.5
                break
        if z is None and si < len(shade_log_seqs):
            z = shade_log_seqs[si]
        if z is None:
            z = 0
        standalone_shades.append({"rect": r, "seq": z})
    if shade_log_seqs and not standalone_shades:
        bg_shade = True

    # ---- panels, cards and long strokes stand alone; small pieces that sit together are one figure
    for p in paths:
        r, dr = p["rect"], p["dr"]
        frac = _area(r) / page_area
        p["boxlike"] = p["fill"] is not None and (p["simple"] in ("rect", "round", "ellipse") or _fill_ratio(dr) >= 0.75)
        p["container"] = ((p["boxlike"] and frac >= 0.0015) or frac >= 0.012 or bool(p["clips"])) and _figures(dr) < 6
    loose = [p for p in paths if not p["container"]]
    gap = max(1.5, diag * 0.004)
    parent = list(range(len(loose)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    cell = max(24.0, diag * 0.02)
    grid = {}
    for i, p in enumerate(loose):
        r = p["rect"]
        for gx in range(int((r[0] - gap) // cell), int((r[2] + gap) // cell) + 1):
            for gy in range(int((r[1] - gap) // cell), int((r[3] + gap) // cell) + 1):
                grid.setdefault((gx, gy), []).append(i)
    for members in grid.values():
        if len(members) > 400:                                # a very dense cell is one figure
            for j in members[1:]:
                parent[find(j)] = find(members[0])
            continue
        for a in range(len(members)):
            ra = loose[members[a]]["rect"]
            for b in range(a + 1, len(members)):
                if _touch(ra, loose[members[b]]["rect"], gap):
                    parent[find(members[b])] = find(members[a])
    clusters = {}
    for i, p in enumerate(loose):
        clusters.setdefault(find(i), []).append(p)
    regions, shapes = [], [p for p in paths if p["container"]]
    n_group = 0
    for members in clusters.values():
        rect = list(members[0]["rect"])
        for m in members[1:]:
            rect = _union(rect, m["rect"])
        real = members
        figures = sum(_figures(m["dr"]) for m in real)
        edge = max([float(m["dr"].get("width") or 0) for m in real if m["stroke"] is not None] or [0.0]) / 2 + 0.5
        rect = [rect[0] - edge, rect[1] - edge, rect[2] + edge, rect[3] + edge]     # a stroke reaches half its width past its path
        if figures >= 12 and _area(rect) <= page_area * 0.6:
            seqs = [m["seq"] for m in real] or [0]
            regions.append({"rect": rect, "seq": min(seqs), "seq_max": max(seqs), "n": len(members), "chart": True,
                            "texts": [], "images": []})
        else:
            if 2 <= len(real) <= 11 and _area(rect) <= page_area * 0.1:
                n_group += 1
                for m in real:
                    m["group"] = f"{ids.prefix}_g{n_group}"        # a small drawing made of a few pieces moves as one
            shapes.extend(real)
    if len(shapes) > 700:                                       # far too many loose pieces to edit one by one
        keep = [p for p in shapes if p["container"]]
        for p in shapes:
            if not p["container"]:
                regions.append({"rect": list(p["rect"]), "seq": p["seq"], "seq_max": p["seq"], "n": 1, "chart": True, "texts": [], "images": []})
        shapes = keep
    # ---- regions take the labels, pictures and backdrop boxes that belong to them; overlapping regions join
    changed = True
    while changed and len(regions) > 1:
        changed = False
        for a in range(len(regions)):
            for b in range(a + 1, len(regions)):
                if _touch(regions[a]["rect"], regions[b]["rect"], gap) and _area(_union(regions[a]["rect"], regions[b]["rect"])) <= page_area * 0.6:
                    regions[a]["rect"] = _union(regions[a]["rect"], regions[b]["rect"])
                    regions[a]["seq"] = min(regions[a]["seq"], regions[b]["seq"])
                    regions[a]["seq_max"] = max(regions[a]["seq_max"], regions[b]["seq_max"])
                    regions[a]["n"] += regions[b]["n"]
                    regions[a]["chart"] = regions[a]["chart"] or regions[b]["chart"]
                    del regions[b]
                    changed = True
                    break
            if changed:
                break

    def take_in():
        for rg in regions:
            r = rg["rect"]
            pad = max(5.0, min(r[2] - r[0], r[3] - r[1]) * 0.08) if rg["chart"] else 0.0
            for bi, b in enumerate(blocks):
                if b.get("region") is None and _center_in(b["rect"], r, pad) and _area(b["rect"]) < _area(r) * 0.3:
                    b["region"] = rg
                    rg["texts"].append(bi)
            for ii, im in enumerate(images):
                if im.get("region") is None and _center_in(im["bbox"], r) and _area(im["bbox"]) < _area(r) * 1.05:
                    im["region"] = rg
                    rg["images"].append(ii)
            full = list(r)
            for bi in rg["texts"]:
                full = _union(full, blocks[bi]["rect"])
            for ii in rg["images"]:
                full = _union(full, images[ii]["bbox"])
            rg["rect"] = [max(0.0, full[0] - 1), max(0.0, full[1] - 1), min(W, full[2] + 1), min(H, full[3] + 1)]

    def join(boxes):
        """A chart's own axes (long strokes), inner bands/dots, and backdrop box belong to it and move with it."""
        for p in list(shapes):
            if not p["container"]:
                if not boxes:
                    for rg in regions:
                        if rg["chart"] and _inside(p["rect"], rg["rect"], pad=2.0):
                            rg["seq"] = min(rg["seq"], p["seq"])
                            shapes.remove(p)
                            break
                continue
            if bool(p["boxlike"]) != boxes:
                continue
            for rg in regions:
                inter = [max(p["rect"][0], rg["rect"][0]), max(p["rect"][1], rg["rect"][1]), min(p["rect"][2], rg["rect"][2]), min(p["rect"][3], rg["rect"][3])]
                inter_a = _area(inter) if inter[2] > inter[0] and inter[3] > inter[1] else 0.0
                interleaved = rg["seq"] <= p["seq"] <= rg.get("seq_max", rg["seq"]) and inter_a / max(_area(p["rect"]), 1e-6) >= 0.5 and _area(p["rect"]) <= _area(rg["rect"]) * 1.25
                if not rg["chart"] or not _area(p["rect"]):
                    continue
                if not interleaved and (inter_a / _area(p["rect"]) < 0.72 or _area(p["rect"]) > _area(rg["rect"]) * (1.25 if boxes else 2.2)):
                    continue
                inner_band = interleaved or (boxes and _area(p["rect"]) < _area(rg["rect"]) * 0.5)
                if boxes and not inner_band and any(b.get("region") is None and _center_in(b["rect"], p["rect"]) for b in blocks):
                    continue                                    # a panel with its own text in it is a panel, not a backdrop
                rg["rect"] = _union(rg["rect"], p["rect"])
                rg["seq"] = min(rg["seq"], p["seq"])
                rg["seq_max"] = max(rg.get("seq_max", rg["seq"]), p["seq"])
                shapes.remove(p)
                break

    join(False)
    take_in()
    join(True)
    take_in()
    join(False)
    # ---- drawing order: pictures and text are placed by the page's own order of drawing where it can be read
    order_img, order_txt = {}, {}
    for seq, (kind, bb) in enumerate(log):
        if kind == "fill-image":
            for ii, im in enumerate(images):
                if ii not in order_img and all(abs(a - b) < 1.0 for a, b in zip(im["bbox"], bb)):
                    order_img[ii] = seq
                    break
        elif kind in ("fill-text", "stroke-text"):
            for bi, b in enumerate(blocks):
                if _center_in(bb, b["rect"], 0.5):
                    order_txt[bi] = max(order_txt.get(bi, -1), seq)
                    break
    els = []
    top = len(log) + 10
    for p in shapes:
        dr, r, kind = p["dr"], p["rect"], p["simple"]
        clips = p.get("clips") or []
        el = {"t": "shape", "x": r[0], "y": r[1], "w": r[2] - r[0], "h": r[3] - r[1]}
        fill = D.hexc(p["fill"]) if p["fill"] is not None else None
        stroke = D.hexc(p["stroke"]) if p["stroke"] is not None else None
        sw = float(dr.get("width") or 1) if stroke else 0
        if kind == "line" and not clips:
            a, b = dr["items"][0][1], dr["items"][0][2]
            length = math.hypot(b[0] - a[0], b[1] - a[1])
            ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
            if ang > 90 or ang <= -90:
                ang = ang - 180 if ang > 0 else ang + 180
            cx, cy = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            el.update({"shape": "line", "x": cx - length / 2, "y": cy, "w": length, "h": 0, "rot": round(ang, 2), "stroke": stroke or fill or "#000000", "sw": sw or 1})
            el["_name"] = "line"
        else:
            if kind == "rect":
                el["shape"] = "rect"
            elif kind == "ellipse":
                el["shape"] = "ellipse"
            elif kind == "round":
                el["shape"] = "rect"
                el["radius"] = _round_radius(dr)
            else:
                el["shape"] = "path"
                el["d"] = _path_d(dr["items"], r, close=bool(dr.get("closePath")))
                el["vb"] = [round(el["w"], 2) or 1, round(el["h"], 2) or 1]
                if dr.get("even_odd"):
                    el["evenodd"] = True
            el["fill"], el["stroke"], el["sw"] = fill, stroke, round(sw, 3)
            el["_name"] = {"rect": "box", "ellipse": "oval"}.get(el["shape"], "shape")
        if clips:
            cpaths = []
            for cl in clips:
                cd = _path_d(cl["items"], r, close=bool(cl.get("closePath")))
                if cd:
                    cpaths.append({"d": cd, **({"eo": True} if cl.get("even_odd") else {})})
            if cpaths:
                el["clips"] = cpaths
                if "vb" not in el:
                    el["vb"] = [round(el["w"], 2) or 1, round(el["h"], 2) or 1]
        fop, sop = p["fop"], p["sop"]
        if fill and stroke:
            if abs(fop - sop) < 0.005:
                if fop < 0.995:
                    el["op"] = round(fop, 3)
            else:
                if fop < 0.995:
                    el["fop"] = round(fop, 3)
                if sop < 0.995:
                    el["sop"] = round(sop, 3)
        elif fill and fop < 0.995:
            el["op"] = round(fop, 3)
        elif stroke and sop < 0.995:
            el["op"] = round(sop, 3)
        lc = dr.get("lineCap")
        if stroke and (lc == 1 or (isinstance(lc, (list, tuple)) and lc and lc[0] == 1)):
            el["cap"] = "round"
        if dr.get("dashes") and dr["dashes"] not in ("[] 0", "[ ] 0"):
            el["dash"] = "dash"
        if el.get("w", 0) < 0.3 and el.get("h", 0) < 0.3:
            continue
        if p.get("group"):
            el["group"] = p["group"]
        el["_z"] = p["seq"]
        els.append(el)
    info = {"w": W, "h": H, "blocks": [], "images": [], "regions": [], "shades": [], "has_smask": bool(smask_paths), "bg_shade": bg_shade}
    for si, sh in enumerate(standalone_shades):
        r = sh["rect"]
        info["shades"].append({"rect": r4(r)})
        els.append({"t": "region", "x": r[0], "y": r[1], "w": r[2] - r[0], "h": r[3] - r[1],
                    "src": {"p": pno, "k": "shade", "i": si, "bbox": r4(r)},
                    "label": "gradient", "_name": "shade", "_z": sh["seq"]})
    for ii, im in enumerate(images):
        raw_bb = list(im["bbox"])
        bb = [max(0.0, raw_bb[0]), max(0.0, raw_bb[1]), min(W, raw_bb[2]), min(H, raw_bb[3])]
        if bb[2] - bb[0] <= 0.5 or bb[3] - bb[1] <= 0.5:
            bb = raw_bb
        info["images"].append({"rect": r4(bb), "xref": im.get("xref") or 0, "in_region": im.get("region") is not None})
        if im.get("region") is not None:
            continue
        el = {"t": "image", "x": bb[0], "y": bb[1], "w": bb[2] - bb[0], "h": bb[3] - bb[1], "src": {"p": pno, "k": "image", "i": ii, "bbox": r4(bb)},
              "_name": "img", "_z": order_img.get(ii, top - 5)}
        if _area(bb) >= page_area * 0.92:
            el["lock"] = True                                     # a scanned page: the picture is the page
        els.append(el)
    for ri, rg in enumerate(regions):
        r = rg["rect"]
        info["regions"].append({"rect": r4(r), "texts": rg["texts"], "images": rg["images"]})
        els.append({"t": "region", "x": r[0], "y": r[1], "w": r[2] - r[0], "h": r[3] - r[1], "src": {"p": pno, "k": "region", "i": ri, "bbox": r4(r)},
                    "label": " ".join("".join(s["text"] for s in blocks[bi]["lines"][0]["spans"]).strip() for bi in rg["texts"][:3])[:60],
                    "_name": "fig", "_z": rg["seq"]})
    biggest = max((max(s["size"] for ln in b["lines"] for s in ln["spans"]) for b in blocks if b.get("region") is None), default=0)
    titled = False
    for bi, b in enumerate(blocks):
        info["blocks"].append({"rect": r4(b["rect"]), "lines": [r4(ln["bbox"]) for ln in b["lines"]], "in_region": b.get("region") is not None})
        if b.get("region") is not None:
            continue
        el = _block_element(b, fonts)
        r = b["rect"]
        el.update({"x": r[0], "y": r[1], "w": r[2] - r[0], "h": r[3] - r[1], "src": {"p": pno, "k": "text", "i": bi, "bbox": r4(r)}})
        text = D.plain_text(el)
        if not titled and biggest and el["size"] >= biggest - 0.01 and r[1] < H * 0.45 and len(text) < 200 and pno == 0:
            el["_name"], titled = "title", True
        else:
            el["_name"] = slug(text) or "text"
        el["_z"] = order_txt.get(bi, top)
        els.append(el)
    els.sort(key=lambda e: (e["_z"], 0))
    for el in els:
        base = el.pop("_name")
        el.pop("_z")
        numbered = base in ("box", "line", "oval", "shape", "img", "fig", "shade", "text")
        el["id"] = ids.make(base, numbered=numbered)
        for k in ("x", "y", "w", "h"):
            el[k] = round(float(el[k]), 2)
        if el["t"] == "shape":
            el["src"] = {"p": pno, "k": "shape", "sig": shape_sig(el)}
        el.update({k: el.pop(k) for k in list(el) if k not in ("id",)})          # id first when printed
    info["ids"] = [e["id"] for e in els]
    info["bg"] = bg
    return els, bg, info


# ------------------------------------------------------------------------------------------------ the base file
class PdfBase:
    """The file as it was opened (state/base.pdf), the notes on how each page was taken apart, and the pieces lifted
    out of it so far (kept in memory: lifting is the slow part of a save)."""

    def __init__(self, state_dir, fonts):
        self.dir = Path(state_dir)
        self.fonts = fonts
        self.path = self.dir / "base.pdf"
        self.doc = fitz.open(str(self.path)) if self.path.exists() else None
        self._info = {}
        self._src = {}
        self._src_order = []

    def close(self):
        for d in self._src.values():
            try:
                d.close()
            except Exception:
                pass
        self._src.clear()
        if self.doc is not None:
            self.doc.close()
            self.doc = None

    def info(self, i):
        if i not in self._info:
            f = self.dir / "info" / f"p{i}.json"
            self._info[i] = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        return self._info[i]

    def take_apart(self, i, n_pages):
        page = self.doc[i]
        prefix = "el" if i == 0 else f"p{i + 1}"            # the first page's ids are el_...; later pages carry their page
        els, bg, info = decompose(page, self.fonts, Ids(prefix), i)
        (self.dir / "info").mkdir(parents=True, exist_ok=True)
        (self.dir / "info" / f"p{i}.json").write_text(json.dumps(info), encoding="utf-8")
        self._info[i] = info
        return els, bg

    # ---- lifted pieces: each a one-page document holding only that content, on the page's own coordinates
    def _copy(self, src_doc, i=0):
        d = fitz.open()
        d.insert_pdf(src_doc, from_page=i, to_page=i, links=False, annots=False)
        return d

    def _keep(self, key, make):
        d = self._src.get(key)
        if d is None:
            d = self._src[key] = make()
            self._src_order.append(key)
            while len(self._src_order) > 160:
                old = self._src_order.pop(0)
                dd = self._src.pop(old, None)
                if dd is not None:
                    dd.close()
        return d

    @staticmethod
    def _bands(page, rect, pad=0.8):
        """Redaction marks on everything outside `rect`."""
        W, H = page.rect.width, page.rect.height
        x0, y0, x1, y1 = rect[0] - pad, rect[1] - pad, rect[2] + pad, rect[3] + pad
        for r in ((0, 0, W, y0), (0, y1, W, H), (0, y0, x0, y1), (x1, y0, W, y1)):
            if r[2] - r[0] > 0.05 and r[3] - r[1] > 0.05:
                page.add_redact_annot(fitz.Rect(r), fill=False, cross_out=False)

    @staticmethod
    def _mark_lines(page, block):
        for ln in block["lines"]:
            inset = min(1.2, (ln[3] - ln[1]) * 0.12)
            page.add_redact_annot(fitz.Rect(ln[0] - 0.3, ln[1] + inset, ln[2] + 0.3, ln[3] - inset), fill=False, cross_out=False)

    def text_all(self, i):
        """Only the page's text (without the labels that belong to a region)."""
        def make():
            d = self._copy(self.doc, i)
            p = d[0]
            p.add_redact_annot(p.rect, fill=False, cross_out=False)
            p.apply_redactions(images=R_IMG_DROP, graphics=R_ART_TOUCHED, text=R_TEXT_KEEP)
            inside = [b for b in self.info(i)["blocks"] if b["in_region"]]
            if inside:
                for b in inside:
                    self._mark_lines(p, b)
                p.apply_redactions(images=R_IMG_KEEP, graphics=R_ART_KEEP, text=R_TEXT_DROP)
            return d
        return self._keep(("ta", i), make)

    def text_keep(self, i, keep):
        """Only the text of the blocks in `keep` (a frozenset of block numbers), where they are."""
        info = self.info(i)
        every = frozenset(k for k, b in enumerate(info["blocks"]) if not b["in_region"])
        if keep == every:
            return self.text_all(i)

        def make():
            d = self._copy(self.text_all(i))
            p = d[0]
            if len(keep) == 1:
                self._bands(p, info["blocks"][next(iter(keep))]["rect"])
            else:
                kept = [info["blocks"][k]["rect"] for k in keep]
                for k in every - keep:
                    blk = info["blocks"][k]
                    r = blk["rect"]
                    if any(_touch(r, o) for o in kept):          # tight to a block that stays: mark line by line
                        self._mark_lines(p, blk)
                    else:
                        p.add_redact_annot(fitz.Rect(r[0] - 0.3, r[1] + 0.3, r[2] + 0.3, r[3] - 0.3), fill=False, cross_out=False)
            p.apply_redactions(images=R_IMG_KEEP, graphics=R_ART_KEEP, text=R_TEXT_DROP)
            return d
        return self._keep(("tk", i, keep), make)

    def region(self, i, k):
        def make():
            info = self.info(i)
            rg = info["regions"][k]
            d = self._copy(self.doc, i)
            p = d[0]
            self._bands(p, rg["rect"], pad=0.2)
            p.apply_redactions(images=R_IMG_DROP, graphics=R_ART_TOUCHED, text=R_TEXT_DROP)
            mine = set(rg["texts"])
            marked = False
            for bi, b in enumerate(info["blocks"]):
                if bi not in mine and _touch(b["rect"], rg["rect"]):
                    self._mark_lines(p, b)
                    marked = True
            if marked:
                p.apply_redactions(images=R_IMG_KEEP, graphics=R_ART_KEEP, text=R_TEXT_DROP)
            return d
        return self._keep(("rg", i, k), make)

    def image(self, i, k):
        def make():
            rect = self.info(i)["images"][k]["rect"]
            d = self._copy(self.doc, i)
            p = d[0]
            self._bands(p, rect, pad=0.2)
            p.apply_redactions(images=R_IMG_DROP, graphics=R_ART_TOUCHED, text=R_TEXT_DROP)
            p.add_redact_annot(fitz.Rect(rect), fill=False, cross_out=False)
            p.apply_redactions(images=R_IMG_KEEP, graphics=R_ART_TOUCHED, text=R_TEXT_DROP)
            return d
        return self._keep(("im", i, k), make)

    def _special(self, i, keep_shades, keep_smasks):
        """A one-page PDF holding only Pattern/`sh` shadings and/or SMask-masked draws from page `i`."""
        d = self._copy(self.doc, i)
        p = d[0]
        p.add_redact_annot(p.rect, fill=False, cross_out=False)
        p.apply_redactions(images=R_IMG_DROP, graphics=R_ART_KEEP, text=R_TEXT_DROP)
        try:
            p.clean_contents()
            xrefs = p.get_contents()
            if xrefs:
                raw = d.xref_stream(xrefs[0])
                filtered, kept = _filter_stream_special(d, p.xref, raw, keep_shades=keep_shades, keep_smasks=keep_smasks)
                d.update_stream(xrefs[0], filtered)
                return d, kept
        except Exception:
            pass
        return d, False

    def shades_doc(self, i):
        """Only page `i`'s Pattern/`sh` shadings (for standalone gradient banners/cards)."""
        def make():
            d, _ = self._special(i, keep_shades=True, keep_smasks=False)
            return d
        return self._keep(("sh", i), make)

    def rest(self, i):
        """What is left on the page background (soft-mask drop shadows, full-page shadings, and any non-path leftovers), or None."""
        info = self.info(i) or {}
        need_smask = bool(info.get("has_smask"))
        need_bg_shade = bool(info.get("bg_shade"))

        def make():
            if need_smask or need_bg_shade:
                d, kept = self._special(i, keep_shades=need_bg_shade, keep_smasks=need_smask)
                self._info[("rs?", i)] = kept
                return d
            d = self._copy(self.doc, i)
            p = d[0]
            p.add_redact_annot(p.rect, fill=False, cross_out=False)
            p.apply_redactions(images=R_IMG_DROP, graphics=R_ART_TOUCHED, text=R_TEXT_DROP)
            return d
        d = self._keep(("rs", i), make)
        if ("rs?", i) not in self._info:
            try:
                self._info[("rs?", i)] = any(k not in ("clip-fill-path", "clip-stroke-path", "clip-fill-text", "clip-stroke-text", "ignore-text")
                                             for k, _ in d[0].get_bboxlog())
            except Exception:
                self._info[("rs?", i)] = True
        return d if self._info[("rs?", i)] else None

    def images_keep(self, i, keep):
        """Only the pictures in `keep` (a frozenset of picture numbers), where they are; None when they cannot be told
        apart from the ones left out (overlapping pictures)."""
        info = self.info(i)
        every = frozenset(k for k, im in enumerate(info["images"]) if not im.get("in_region"))
        if keep == every and not any(im.get("in_region") for im in info["images"]):
            return self.images_all(i)
        drop = [info["images"][k]["rect"] for k in range(len(info["images"])) if k not in keep]
        if any(_touch(d, info["images"][k]["rect"]) for d in drop for k in keep):
            return None

        def make():
            d = self._copy(self.images_all(i))
            p = d[0]
            for r in drop:
                p.add_redact_annot(fitz.Rect(r[0] + 0.5, r[1] + 0.5, r[2] - 0.5, r[3] - 0.5), fill=False, cross_out=False)
            p.apply_redactions(images=R_IMG_DROP, graphics=R_ART_KEEP, text=R_TEXT_KEEP)
            return d
        return self._keep(("ik", i, keep), make)

    def piece(self, src):
        k = src.get("k")
        if k == "text":
            return self.text_keep(src["p"], frozenset([src["i"]]))
        if k == "image":
            return self.image(src["p"], src["i"])
        if k == "region":
            return self.region(src["p"], src["i"])
        if k == "shade":
            return self.shades_doc(src["p"])
        return None

    def images_all(self, i):
        """Only the page's pictures."""
        def make():
            d = self._copy(self.doc, i)
            p = d[0]
            p.add_redact_annot(p.rect, fill=False, cross_out=False)
            p.apply_redactions(images=R_IMG_KEEP, graphics=R_ART_TOUCHED, text=R_TEXT_DROP)
            return d
        return self._keep(("ia", i), make)

    # ---- pictures of the pieces, for the canvas
    def layers(self, i, scale, out_dir):
        """Write the page's display layers as PNGs: the text alone, the pictures alone, each region/shade, and the leftovers."""
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        info = self.info(i)
        m = fitz.Matrix(scale, scale)
        res = {"scale": scale, "w": info["w"], "h": info["h"], "sprites": {}}
        f = out / "text.png"
        if not f.exists():
            save_png(self.text_all(i)[0].get_pixmap(matrix=m, alpha=True), f)
        res["text"] = f.name
        if any(not im.get("in_region") for im in info["images"]):
            f = out / "images.png"
            if not f.exists():
                save_png(self.images_all(i)[0].get_pixmap(matrix=m, alpha=True), f)
            res["images"] = f.name
        rest = self.rest(i)
        if rest is not None:
            f = out / "rest.png"
            if not f.exists():
                save_png(rest[0].get_pixmap(matrix=m, alpha=True), f)
            res["rest"] = f.name
        for k, it in enumerate(info.get("shades") or []):
            f = out / f"sh{k}.png"
            if not f.exists():
                r = fitz.Rect(it["rect"])
                s = max(scale, min(2.0, 1600.0 / max(r.width, r.height, 1)))
                save_png(self.shades_doc(i)[0].get_pixmap(matrix=fitz.Matrix(s, s), clip=r, alpha=True), f)
            res["sprites"][f"shade:{k}"] = f.name
        for k, it in enumerate(info["regions"]):
            f = out / f"rg{k}.png"
            if not f.exists():
                r = fitz.Rect(it["rect"])
                s = max(scale, min(3.0, 1100.0 / max(r.width, r.height, 1)))
                save_png(self.region(i, k)[0].get_pixmap(matrix=fitz.Matrix(s, s), clip=r, alpha=True), f)
            res["sprites"][f"region:{k}"] = f.name
        return res

    def extract_image(self, i, k, assets_dir):
        """The picture's own pixels as an asset file (for cropping or restyling it). Returns the asset name."""
        info = self.info(i)["images"][k]
        assets = Path(assets_dir)
        assets.mkdir(parents=True, exist_ok=True)
        data, ext = None, "png"
        xref = info.get("xref") or 0
        if xref:
            try:
                img = self.doc.extract_image(xref)
                if img and not img.get("smask") and img.get("ext") in ("png", "jpeg", "jpg") and img.get("colorspace") in (1, 3):
                    data, ext = img["image"], ("jpg" if img["ext"].startswith("jp") else "png")
                elif img:
                    pix = fitz.Pixmap(self.doc, xref)
                    if img.get("smask"):
                        mask = fitz.Pixmap(self.doc, img["smask"])
                        if pix.alpha:
                            pix = fitz.Pixmap(pix, 0)
                        try:
                            pix = fitz.Pixmap(pix, mask)
                        except Exception:
                            pass
                    if pix.colorspace and pix.colorspace.n > 3:
                        pix = fitz.Pixmap(fitz.csRGB, pix)
                    data = pix.tobytes("png")
            except Exception:
                data = None
        if data is None:                                        # no stream to read: a sharp cut-out does the job
            r = fitz.Rect(info["rect"])
            s = min(4.0, 2400.0 / max(r.width, r.height, 1))
            data = self.image(i, k)[0].get_pixmap(matrix=fitz.Matrix(s, s), clip=r, alpha=True).tobytes("png")
        name = hashlib.sha1(data).hexdigest()[:16] + "." + ext
        f = assets / name
        if not f.exists():
            f.write_bytes(data)
        return name


# ------------------------------------------------------------------------------------------------ putting a page together
SIG_SKIP = ("id", "src", "name", "lock", "group")


def shape_sig(el):
    """A fingerprint of a redrawn shape's numbers and look: unchanged means the page's own drawing still stands."""
    body = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in sorted(el.items()) if k not in SIG_SKIP and not k.startswith("_")}
    return hashlib.sha1(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:12]


def raw(el):
    """True while a lifted object still shows the PDF's own content (not re-typed, re-styled or replaced)."""
    src = el.get("src")
    return bool(src) and src.get("k") in ("text", "image", "region", "shade") and not el.get("reflow") and not (el.get("t") == "image" and el.get("asset"))


def unmoved(el):
    if not raw(el) or el.get("hide"):
        return False
    b = el["src"]["bbox"]
    return (abs(el["x"] - b[0]) < 0.05 and abs(el["y"] - b[1]) < 0.05 and abs(el["w"] - (b[2] - b[0])) < 0.05 and
            abs(el["h"] - (b[3] - b[1])) < 0.05 and not float(el.get("rot") or 0) and el["src"].get("p") is not None)


def pristine(pg, base):
    """True when the scene page still equals the page it came from, so it can be copied through untouched."""
    src = pg.get("src")
    if not src or base is None or base.doc is None:
        return False
    if pg.get("lazy"):
        return True
    info = base.info(src["i"])
    if not info:
        return False
    els = pg.get("els") or []
    return (abs(pg["w"] - info["w"]) < 0.05 and abs(pg["h"] - info["h"]) < 0.05 and (pg.get("bg") or None) == (info.get("bg") or None)
            and [e.get("id") for e in els] == info["ids"]
            and all(_untouched(e, src["i"]) for e in els))


def _untouched(e, i):
    s = e.get("src")
    if not s or s.get("p") != i or e.get("hide"):
        return False
    if s.get("k") == "shape":
        return shape_sig(e) == s.get("sig")
    return unmoved(e)


def compose(out_page, pg, base, renderer):
    """Draw the scene page onto an empty PDF page, bottom object first.

    Text and pictures that still sit where the PDF had them are lifted together, as few lifts as their stacking allows:
    a lift is put down only when something that overlaps one of its pieces has to go on top of it."""
    out_page.parent.studio_balanced = True
    renderer.draw_background(out_page, pg)
    src = pg.get("src")
    has_base = base is not None and base.doc is not None
    if src and has_base:
        rest = base.rest(src["i"])
        if rest is not None:
            renderer.flush()
            out_page.show_pdf_page(rest[0].rect, rest, 0)
    open_runs = {"text": [], "image": []}

    def put_down(kind):
        run = open_runs[kind]
        if not run:
            return
        open_runs[kind] = []
        renderer.flush()
        pno = run[0]["src"]["p"]
        keep = frozenset(e["src"]["i"] for e in run)
        d = base.text_keep(pno, keep) if kind == "text" else base.images_keep(pno, keep)
        if d is not None:
            out_page.show_pdf_page(d[0].rect, d, 0)
            return
        for e in run:                                          # overlapping pictures: one lift each
            dd = base.piece(e["src"])
            r = fitz.Rect(e["src"]["bbox"])
            out_page.show_pdf_page(r, dd, 0, clip=r)

    def overlaps(el, kind):
        r = D.rotated_bbox(el)
        box = (r.x0, r.y0, r.x1, r.y1)
        return any(_touch(box, e["src"]["bbox"]) for e in open_runs[kind])

    for el in pg.get("els") or []:
        if el.get("hide"):
            continue
        if has_base and raw(el):
            s = el["src"]
            kind = el.get("t")
            if kind in ("text", "image") and unmoved(el):
                other = "image" if kind == "text" else "text"
                if overlaps(el, other):
                    put_down(other)
                if open_runs[kind] and open_runs[kind][0]["src"]["p"] != s["p"]:
                    put_down(kind)
                open_runs[kind].append(el)
                continue
            for k in ("image", "text"):
                if overlaps(el, k):
                    put_down(k)
            d = base.piece(s)
            if d is not None:
                clip = fitz.Rect(s["bbox"])
                rot = float(el.get("rot") or 0)
                target = D.rotated_bbox(el) if rot else D.el_rect(el)
                if target.width > 0.2 and target.height > 0.2 and clip.width > 0.2 and clip.height > 0.2:
                    renderer.flush()
                    out_page.show_pdf_page(target, d, 0, clip=clip, keep_proportion=bool(rot), rotate=-rot)
            continue
        for k in ("image", "text"):
            if overlaps(el, k):
                put_down(k)
        renderer.draw(out_page, el)
    put_down("image")
    put_down("text")
    renderer.flush()


_TU = re.compile(rb"(<[0-9A-Fa-f]{4}>\s*)<(00[Aa]0|00[Aa][Dd])>")


def fix_tounicode(doc):
    """Typed text must copy out as typed: a font draws a space and a no-break space with one glyph, and the map back
    to characters names the later one, so a search or a copy would not find the plain space or hyphen."""
    seen = set()
    for xref in range(1, doc.xref_length()):
        try:
            kind, val = doc.xref_get_key(xref, "ToUnicode")
        except Exception:
            continue
        if kind != "xref":
            continue
        tu = int(val.split()[0])
        if tu in seen:
            continue
        seen.add(tu)
        try:
            data = doc.xref_stream(tu)
            if not data or (b"00A0" not in data.upper() and b"00AD" not in data.upper()):
                continue
            fixed = _TU.sub(lambda m: m.group(1) + (b"<0020>" if m.group(2).upper() == b"00A0" else b"<002D>"), data)
            if fixed != data:
                doc.update_stream(tu, fixed)
        except Exception:
            pass


def export_pdf(scene, base, renderer, out_path, meta=None):
    """The scene as a PDF file. Returns {"pages", "passed", "ms"}."""
    t0 = time.perf_counter()
    out = fitz.open()
    out.studio_balanced = True
    passed = 0
    for pg in scene.get("pages") or []:
        if pristine(pg, base):
            out.insert_pdf(base.doc, from_page=pg["src"]["i"], to_page=pg["src"]["i"])
            passed += 1
            continue
        page = out.new_page(width=float(pg["w"]), height=float(pg["h"]))
        compose(page, pg, base, renderer)
    if not len(out):
        out.new_page()
    if base is not None and base.doc is not None:
        try:
            md = dict(base.doc.metadata or {})
            md = {k: v for k, v in md.items() if k in ("title", "author", "subject", "keywords", "creator") and v}
            out.set_metadata({**md, "producer": "Flock Studio"})
        except Exception:
            pass
    else:
        out.set_metadata({"producer": "Flock Studio", **(meta or {})})
    try:
        out.subset_fonts()
    except Exception:
        pass
    fix_tounicode(out)
    tmp = str(out_path) + ".studio-tmp"
    out.save(tmp, garbage=3, deflate=True, deflate_images=False, use_objstms=1)
    out.close()
    n = len(scene.get("pages") or [])
    Path(tmp).replace(out_path)
    return {"pages": n, "passed": passed, "ms": round((time.perf_counter() - t0) * 1000)}


def render_png(pg, base, renderer, scale=1.0, clip=None):
    """One scene page as PNG bytes (what an export of it would look like)."""
    if pristine(pg, base):
        page = base.doc[pg["src"]["i"]]
        return page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False).tobytes("png")
    d = fitz.open()
    d.studio_balanced = True
    page = d.new_page(width=float(pg["w"]), height=float(pg["h"]))
    compose(page, pg, base, renderer)
    data = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False).tobytes("png")
    d.close()
    return data


def import_pdf(path, state_dir, fonts, eager=2):
    """Copy the file in as the base and take its first pages apart. Returns the scene."""
    sd = Path(state_dir)
    sd.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(sd / "info", ignore_errors=True)
    shutil.rmtree(sd / "render", ignore_errors=True)
    shutil.rmtree(sd / "thumbs", ignore_errors=True)
    src = fitz.open(str(path))
    if src.needs_pass:
        raise ValueError("This PDF is password protected.")
    turned = any(p.rotation for p in src)
    if turned:
        for p in src:
            if p.rotation:
                p.remove_rotation()
        src.save(str(sd / "base.pdf"), garbage=1, deflate=True)
    else:
        shutil.copyfile(str(path), str(sd / "base.pdf"))
    src.close()
    base = PdfBase(sd, fonts)
    n = len(base.doc)
    pages = []
    for i in range(n):
        r = base.doc[i].rect
        pg = {"id": f"p{i + 1}", "w": round(r.width, 2), "h": round(r.height, 2), "src": {"i": i}}
        if i < eager:
            els, bg = base.take_apart(i, n)
            pg["els"] = els
            if bg:
                pg["bg"] = bg
        else:
            pg["lazy"] = True
            pg["els"] = []
        pages.append(pg)
    return {"v": 1, "pv": 3, "kind": "pdf", "unit": "pt", "pages": pages}, base
