"""Studio drawing: fonts, text layout and the scene renderer (a Studio scene page -> a PDF page).

Runs only inside the Studio worker (studio_worker.py), in a Python that has PyMuPDF; the app itself never imports it.
The same renderer makes the PDF export of posters and slides, the PNG previews an agent looks at, and the new or
edited objects on a page that came from a PDF.

Text is laid out here the way the canvas lays it out in the browser (greedy wrap on real font widths, kerning and
ligatures off, CSS half-leading), from the same font files the browser is served, so a box wraps the same in both."""
import io
import json
import math
import os
import re
import struct
import sys
import time
from pathlib import Path

import pymupdf as fitz

# ------------------------------------------------------------------------------------------------ colours
NAMED = {"black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000", "blue": "#0000ff",
         "yellow": "#ffff00", "orange": "#ffa500", "purple": "#800080", "grey": "#808080", "gray": "#808080",
         "pink": "#ffc0cb", "teal": "#008080", "navy": "#000080", "transparent": None, "none": None}


def rgb(c):
    """'#rrggbb' / '#rgb' / '#rrggbbaa' / 'rgb(r,g,b)' / name -> ((r, g, b) floats, alpha) or (None, 0)."""
    if c is None or c is False or c == "":
        return None, 0.0
    if isinstance(c, (list, tuple)) and len(c) >= 3:
        return tuple(float(v) for v in c[:3]), float(c[3]) if len(c) > 3 else 1.0
    s = str(c).strip().lower()
    if s in NAMED:
        s = NAMED[s]
        if s is None:
            return None, 0.0
    m = re.match(r"rgba?\(([^)]+)\)", s)
    if m:
        p = [x.strip() for x in m.group(1).replace("/", ",").split(",")]
        try:
            col = tuple(max(0.0, min(1.0, float(x) / 255.0)) for x in p[:3])
            return col, float(p[3]) if len(p) > 3 else 1.0
        except ValueError:
            return (0.0, 0.0, 0.0), 1.0
    s = s.lstrip("#")
    if len(s) in (3, 4):
        s = "".join(ch * 2 for ch in s)
    try:
        col = tuple(int(s[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
        return col, (int(s[6:8], 16) / 255.0 if len(s) >= 8 else 1.0)
    except ValueError:
        return (0.0, 0.0, 0.0), 1.0


def hexc(col):
    if col is None:
        return None
    if isinstance(col, int):
        return "#%06x" % (col & 0xFFFFFF)
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(v * 255)))) for v in col[:3])


# ------------------------------------------------------------------------------------------------ system fonts
def font_dirs():
    out = []
    if sys.platform == "win32":
        out += [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
                Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts"]
    elif sys.platform == "darwin":
        out += [Path("/System/Library/Fonts"), Path("/System/Library/Fonts/Supplemental"), Path("/Library/Fonts"),
                Path.home() / "Library" / "Fonts"]
    else:
        out += [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".fonts",
                Path.home() / ".local" / "share" / "fonts"]
    return [d for d in out if str(d) and d.is_dir()]


def _name_table(f, base):
    """(family, subfamily, weight, italic) of the font whose offset table starts at `base`, or None."""
    f.seek(base)
    head = f.read(12)
    if len(head) < 12:
        return None
    n = struct.unpack(">H", head[4:6])[0]
    recs = f.read(16 * n)
    tabs = {}
    for i in range(n):
        tag, _, off, ln = struct.unpack(">4sIII", recs[i * 16:i * 16 + 16])
        tabs[tag] = (off, ln)
    if b"name" not in tabs:
        return None
    off, ln = tabs[b"name"]
    f.seek(off)
    data = f.read(min(ln, 1 << 18))
    if len(data) < 6:
        return None
    _, count, strings = struct.unpack(">HHH", data[:6])
    got = {}
    for i in range(count):
        r = data[6 + i * 12:18 + i * 12]
        if len(r) < 12:
            break
        pid, eid, lid, nid, ln2, off2 = struct.unpack(">HHHHHH", r)
        if nid not in (1, 2, 16, 17):
            continue
        raw = data[strings + off2:strings + off2 + ln2]
        if pid == 3:
            rank = 3 if lid == 0x409 else 2
            try:
                val = raw.decode("utf-16-be")
            except UnicodeDecodeError:
                continue
        elif pid == 1 and lid == 0:
            rank, val = 1, raw.decode("mac_roman", "replace")
        else:
            continue
        if got.get(nid, (0, ""))[0] < rank:
            got[nid] = (rank, val.strip())
    fam = got.get(1, (0, ""))[1] or got.get(16, (0, ""))[1]
    sub = got.get(2, (0, ""))[1] or got.get(17, (0, ""))[1] or "Regular"
    if not fam:
        return None
    weight, italic = 400, False
    if b"OS/2" in tabs:
        f.seek(tabs[b"OS/2"][0])
        os2 = f.read(64)
        if len(os2) >= 64:
            weight = struct.unpack(">H", os2[4:6])[0]
            italic = bool(struct.unpack(">H", os2[62:64])[0] & 1)
    low = sub.lower()
    return fam, sub, weight, italic or "italic" in low or "oblique" in low


def scan_fonts(cache_file=None):
    """{family: {"": file, "b": file, "i": file, "bi": file}} for the fonts on this computer (first face of a .ttc)."""
    dirs = font_dirs()
    files = []
    for d in dirs:
        try:
            for p in d.rglob("*"):
                if p.suffix.lower() in (".ttf", ".otf", ".ttc"):
                    files.append(p)
        except OSError:
            pass
    sig = f"{len(files)}:{sum(int(d.stat().st_mtime) for d in dirs)}"
    if cache_file:
        try:
            c = json.loads(Path(cache_file).read_text(encoding="utf-8"))
            if c.get("sig") == sig:
                return c["fonts"]
        except (OSError, ValueError, KeyError):
            pass
    fonts = {}
    for p in files:
        try:
            with open(p, "rb") as f:
                base = 0
                if f.read(4) == b"ttcf":
                    f.seek(12)
                    base = struct.unpack(">I", f.read(4))[0]
                info = _name_table(f, base)
        except (OSError, struct.error):
            continue
        if not info:
            continue
        fam, sub, weight, italic = info
        low = sub.lower()
        bold = "bold" in low and "semi" not in low and "demi" not in low
        if not bold and low not in ("regular", "italic", "oblique", "normal", "roman", "book", ""):
            continue                                   # Light, Black, Condensed...: their own families elsewhere
        key = ("b" if bold else "") + ("i" if italic else "")
        slot = fonts.setdefault(fam, {})
        if key not in slot or p.suffix.lower() == ".ttf":
            slot[key] = str(p)
    fonts = {k: v for k, v in fonts.items() if "" in v or "b" in v}
    if cache_file:
        try:
            Path(cache_file).parent.mkdir(parents=True, exist_ok=True)
            Path(cache_file).write_text(json.dumps({"sig": sig, "fonts": fonts}), encoding="utf-8")
        except OSError:
            pass
    return fonts


ALIASES = {"helvetica": "Arial", "helveticaneue": "Arial", "helv": "Arial", "arialmt": "Arial", "arial": "Arial",
           "times": "Times New Roman", "timesnewroman": "Times New Roman", "timesnewromanps": "Times New Roman",
           "timesroman": "Times New Roman", "tiro": "Times New Roman", "nimbusromno9l": "Times New Roman",
           "courier": "Courier New", "couriernew": "Courier New", "cour": "Courier New", "nimbusmonl": "Courier New",
           "nimbussanl": "Arial", "liberationsans": "Arial", "liberationserif": "Times New Roman",
           "dejavusans": "Verdana", "cmr": "Cambria", "cmbx": "Cambria", "cmti": "Cambria", "cmss": "Arial",
           "lmroman": "Cambria", "sfrm": "Cambria", "symbol": "Symbol", "sansserif": "Arial", "serif": "Times New Roman",
           "monospace": "Consolas", "+mn-lt": "Calibri", "+mj-lt": "Calibri Light"}
SANS, SERIF, MONO = ("Arial", "Segoe UI", "Verdana", "DejaVu Sans"), ("Times New Roman", "Georgia", "Cambria", "DejaVu Serif"), ("Consolas", "Courier New", "DejaVu Sans Mono")
SANS_NAMES = (r"sans|barlow|inter|roboto(?!slab)|lato|montserrat|poppins|nunito|raleway|worksans|manrope|plex|firasans|ubuntu|oswald|"
              r"gotham|futura|avenir|proxima|gill|franklin|univers|myriad|frutiger|dmsans|karla|rubik|mulish|outfit|archivo|lexend|aptos")
SERIF_NAMES = r"serif|times|roman|garamond|georgia|merriweather|playfair|lora|crimson|baskerville|minion|palatino|caslon|bodoni|slab|charter|cambria|book"
_norm = lambda s: re.sub(r"[^a-z0-9]", "", str(s).lower())


class Fonts:
    """Finds a font file for a family name (with bold and italic) and keeps the opened fonts."""

    def __init__(self, cache_file=None):
        self.cache_file = cache_file
        self._index = None
        self._by_norm = {}
        self._open = {}

    @property
    def index(self):
        if self._index is None:
            self._index = scan_fonts(self.cache_file)
            self._by_norm = {_norm(k): k for k in self._index}
        return self._index

    def family(self, name, serif=False, mono=False):
        """The installed family closest to `name` (a PDF or PowerPoint font name)."""
        idx = self.index
        raw = str(name or "")
        if "+" in raw and len(raw.split("+", 1)[0]) == 6:
            raw = raw.split("+", 1)[1]                                   # ABCDEF+Calibri-Bold
        if raw in idx:
            return raw
        base = re.split(r"[-,]", raw, 1)[0]
        cands = [raw, base, re.sub(r"(PS)?MT$", "", base), re.sub(r"(Bold|Italic|Oblique|Regular|Roman|Medium|Light|Semibold|Book)+$", "", re.sub(r"(PS)?MT$", "", base))]
        for c in cands:
            n = _norm(c)
            if n in self._by_norm:
                return self._by_norm[n]
            if n in ALIASES and ALIASES[n] in idx:
                return ALIASES[n]
        n = _norm(cands[-1])
        if len(n) >= 4:
            for k, fam in self._by_norm.items():                         # "calibrilight" ~ "calibri"
                if n.startswith(k) and len(k) >= 5:
                    return fam
            m = re.match(r"[a-z]+", n)
            if m and m.group(0) in ALIASES and ALIASES[m.group(0)] in idx:
                return ALIASES[m.group(0)]
        low = _norm(raw)
        if re.search(r"mono|code|courier|consol|typewriter", low):
            mono, serif = True, False
        elif re.search(SANS_NAMES, low):
            mono, serif = False, False
        elif re.search(SERIF_NAMES, low):
            mono, serif = False, True
        if not mono and not serif and re.search(r"condensed|narrow|compressed", low) and "Arial Narrow" in idx:
            return "Arial Narrow"
        for fam in (MONO if mono else SERIF if serif else SANS):
            if fam in idx:
                return fam
        return next(iter(idx), "Helvetica")

    def file(self, family, bold=False, italic=False):
        """(path, fake_bold, fake_italic) for a family, the nearest style when one is missing."""
        slot = self.index.get(family) or self.index.get(self.family(family)) or {}
        key = ("b" if bold else "") + ("i" if italic else "")
        if key in slot:
            return slot[key], False, False
        if bold and "b" in slot:
            return slot["b"], False, italic
        if italic and "i" in slot:
            return slot["i"], bold, False
        if "" in slot:
            return slot[""], bold, italic
        return (next(iter(slot.values())), False, False) if slot else (None, bold, italic)

    def get(self, family, bold=False, italic=False):
        """(fitz.Font, fake_bold, fake_italic)."""
        path, fb, fi = self.file(family, bold, italic)
        key = path or ("base", bold, italic)
        f = self._open.get(key)
        if f is None:
            try:
                f = fitz.Font(fontfile=path) if path else None
            except Exception:
                f = None
            if f is None:
                f = fitz.Font({(0, 0): "helv", (1, 0): "hebo", (0, 1): "heit", (1, 1): "hebi"}[(int(bool(bold)), int(bool(italic)))])
                fb = fi = False
            self._open[key] = f
        return f, fb, fi

    def families(self):
        return sorted(self.index, key=str.lower)


# ------------------------------------------------------------------------------------------------ text model
RUN_KEYS = ("b", "i", "u", "s", "color", "size", "font", "sup", "sub", "hl")


def paras_of(el):
    """The element's paragraphs in canonical form: [{"r": [{"t": text, ...style}], "align", "list", "lvl"}]."""
    ps = el.get("paras")
    if isinstance(ps, list) and ps:
        out = []
        for p in ps:
            if isinstance(p, str):
                out.append({"r": [{"t": p}]})
            elif isinstance(p, dict):
                runs = p.get("r")
                if isinstance(runs, str):
                    runs = [{"t": runs}]
                runs = [({"t": r} if isinstance(r, str) else r) for r in (runs or []) if r is not None]
                out.append({**p, "r": [r for r in runs if isinstance(r, dict)]})
        return out
    text = el.get("text")
    if isinstance(text, str) and text != "":
        return [{"r": [{"t": line}]} for line in text.split("\n")]
    return []


def plain_text(el):
    return "\n".join("".join(str(r.get("t", "")) for r in p.get("r", [])) for p in paras_of(el))


def pad_of(el):
    p = el.get("pad", 0)
    if isinstance(p, (list, tuple)) and len(p) == 4:
        return [float(v or 0) for v in p]
    return [float(p or 0)] * 4                       # top, right, bottom, left


BULLETS = ["\u2022", "\u2013", "\u25e6", "\u2022"]
BREAK_AFTER = "-\u2010\u2013\u2014/"


def _tokens(text):
    """Split into (chunk, is_space) pieces at the places a browser may break a line."""
    out, cur = [], ""
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in " \t":
            if cur:
                out.append((cur, False))
                cur = ""
            j = i
            while j < n and text[j] in " \t":
                j += 1
            out.append((text[i:j].replace("\t", "    "), True))
            i = j
            continue
        cur += ch
        if ch in BREAK_AFTER and i + 1 < n and text[i + 1].isalnum() and len(cur) > 1 and not (ch == "/" and cur[-2:-1] == "/"):
            out.append((cur, False))
            cur = ""
        i += 1
    if cur:
        out.append((cur, False))
    return out


class Layout:
    """Lines of positioned text pieces for one text element; all numbers in points, relative to the box's top left."""

    def __init__(self, el, fonts, width=None):
        self.el, self.fonts = el, fonts
        self.pad = pad_of(el)
        self.size = float(el.get("size") or 18)
        self.lh = float(el.get("lh") or 1.2)
        self.ls = float(el.get("ls") or 0)
        self.wrap = el.get("wrap", True) is not False
        w = float(width if width is not None else el.get("w") or 0)
        self.inner = max(1.0, w - self.pad[1] - self.pad[3])
        self.lines = []                                  # {"y": baseline, "top", "h", "items": [...], "x0", "w"}
        self.height = 0.0
        self.width = 0.0
        self._run()

    def style(self, r):
        el = self.el
        size = float(r.get("size") or self.size)
        if r.get("sup") or r.get("sub"):
            size *= 0.62
        bold = bool(r["b"]) if "b" in r else bool(el.get("b"))
        italic = bool(r["i"]) if "i" in r else bool(el.get("i"))
        font, fb, fi = self.fonts.get(r.get("font") or el.get("font") or "Arial", bold, italic)
        return {"font": font, "fb": fb, "fi": fi, "size": size, "color": r.get("color") or el.get("color") or "#111111",
                "u": bool(r["u"]) if "u" in r else bool(el.get("u")), "s": bool(r.get("s")), "sup": bool(r.get("sup")),
                "sub": bool(r.get("sub")), "hl": r.get("hl")}

    def _w(self, st, text):
        return st["font"].text_length(text, st["size"]) + self.ls * len(text)

    def _run(self):
        y = self.pad[0]
        number = 0
        for p in paras_of(self.el):
            lvl = int(p.get("lvl") or 0)
            kind = p.get("list") or self.el.get("list") or ""
            if kind in ("none", "0", 0, False):
                kind = ""
            number = number + 1 if kind == "number" else 0
            indent = (lvl + (1 if kind else 0)) * 1.35 * self.size
            avail = max(1.0, self.inner - indent)
            align = p.get("align") or self.el.get("align") or "left"
            y += float(p.get("sb") or 0)
            pieces = []                                       # (text, style, is_space)
            for r in p.get("r", []):
                st = self.style(r)
                for part in str(r.get("t", "")).split("\v"):
                    for chunk, sp in _tokens(part):
                        pieces.append((chunk, st, sp))
            if not pieces:
                pieces = [("", self.style({}), False)]
            rows, cur, cur_w = [], [], 0.0
            for chunk, st, sp in pieces:
                w = self._w(st, chunk)
                if self.wrap and not sp and cur and cur_w + w > avail + 0.01:
                    rows.append(cur)
                    cur, cur_w = [], 0.0
                if self.wrap and not sp and w > avail + 0.01:           # a word wider than the box: break inside it
                    piece = ""
                    for ch in chunk:
                        if piece and self._w(st, piece + ch) > avail - cur_w + 0.01:
                            cur.append((piece, st, False, self._w(st, piece)))
                            rows.append(cur)
                            cur, cur_w, piece = [], 0.0, ""
                        piece += ch
                    chunk, w = piece, self._w(st, piece)
                if sp and not cur and rows and self.wrap:
                    continue                                              # the space a line broke at
                cur.append((chunk, st, sp, w))
                cur_w += w
            rows.append(cur)
            first = True
            for ri, row in enumerate(rows):
                while self.wrap and row and row[-1][2] and ri < len(rows) - 1:
                    row = row[:-1]                                        # trailing spaces hang
                sts = [it[1] for it in row] or [self.style({})]
                above = max(st["font"].ascender * st["size"] + (self.lh - (st["font"].ascender - st["font"].descender)) * st["size"] / 2 for st in sts)
                below = max(-st["font"].descender * st["size"] + (self.lh - (st["font"].ascender - st["font"].descender)) * st["size"] / 2 for st in sts)
                roww = sum(it[3] for it in row)
                extra = avail - roww
                x = self.pad[3] + indent + (extra / 2 if align == "center" else extra if align == "right" else 0)
                gaps = sum(1 for it in row if it[2])
                stretch = extra / gaps if (align == "justify" and gaps and ri < len(rows) - 1 and extra > 0) else 0.0
                items = []
                if first and kind:
                    st0 = dict(sts[0])
                    mark = (str(number) + ".") if kind == "number" else BULLETS[min(lvl, 3)]
                    mw = st0["font"].text_length(mark, st0["size"])
                    bx = self.pad[3] + indent - (0.45 * self.size + mw if kind == "number" else 0.95 * self.size)
                    items.append({"x": bx, "t": mark, "st": st0, "w": mw})
                for chunk, st, sp, w in row:
                    if chunk:
                        items.append({"x": x, "t": chunk, "st": st, "w": w})
                    x += w + (stretch if sp else 0)
                self.lines.append({"y": y + above, "top": y, "h": above + below, "items": items,
                                   "x0": self.pad[3] + indent, "w": roww})
                self.width = max(self.width, roww + indent)
                y += above + below
                first = False
            y += float(p.get("sa") or 0)
        self.height = y + self.pad[2]

    def offset_y(self, box_h):
        va = self.el.get("valign") or "top"
        free = float(box_h) - self.height
        return free / 2 if va == "middle" else free if va == "bottom" else 0.0


# ------------------------------------------------------------------------------------------------ geometry
def rot_matrix(deg):
    """Clockwise on the page (y grows downwards) for a positive angle, as CSS rotate() does."""
    return fitz.Matrix(-float(deg or 0))


def el_rect(el):
    return fitz.Rect(float(el.get("x") or 0), float(el.get("y") or 0), float(el.get("x") or 0) + float(el.get("w") or 0),
                     float(el.get("y") or 0) + float(el.get("h") or 0))


def el_morph(el):
    r = float(el.get("rot") or 0)
    if not r:
        return None
    rc = el_rect(el)
    return (fitz.Point((rc.x0 + rc.x1) / 2, (rc.y0 + rc.y1) / 2), rot_matrix(r))


def rotated_bbox(el):
    rc = el_rect(el)
    r = math.radians(float(el.get("rot") or 0))
    if not r:
        return rc
    cx, cy = (rc.x0 + rc.x1) / 2, (rc.y0 + rc.y1) / 2
    c, s = abs(math.cos(r)), abs(math.sin(r))
    hw, hh = (rc.width * c + rc.height * s) / 2, (rc.width * s + rc.height * c) / 2
    return fitz.Rect(cx - hw, cy - hh, cx + hw, cy + hh)


PATH_RE = re.compile(r"([MLCQZHVmlcqzhv])|(-?\d*\.?\d+(?:[eE][-+]?\d+)?)")


def parse_path(d):
    """SVG path data (M L H V C Q Z, absolute or relative) -> [("M", x, y) | ("L", x, y) | ("C", x1, y1, x2, y2, x, y) | ("Z",)]."""
    out, nums, cmd = [], [], None
    cx = cy = sx = sy = 0.0

    def flush():
        nonlocal cx, cy, sx, sy, nums
        if cmd is None:
            return
        up = cmd.upper()
        rel = cmd.islower()
        need = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "Q": 4, "Z": 0}[up]
        if up == "Z":
            out.append(("Z",))
            cx, cy = sx, sy
            return
        first = True
        while len(nums) >= need and need:
            v, nums = nums[:need], nums[need:]
            if up == "M":
                x, y = (cx + v[0], cy + v[1]) if rel else (v[0], v[1])
                out.append(("M" if first else "L", x, y))
                if first:
                    sx, sy = x, y
                cx, cy = x, y
            elif up == "L":
                cx, cy = (cx + v[0], cy + v[1]) if rel else (v[0], v[1])
                out.append(("L", cx, cy))
            elif up == "H":
                cx = cx + v[0] if rel else v[0]
                out.append(("L", cx, cy))
            elif up == "V":
                cy = cy + v[0] if rel else v[0]
                out.append(("L", cx, cy))
            elif up == "C":
                p = [(cx if rel else 0) + v[0], (cy if rel else 0) + v[1], (cx if rel else 0) + v[2], (cy if rel else 0) + v[3],
                     (cx if rel else 0) + v[4], (cy if rel else 0) + v[5]]
                out.append(("C", *p))
                cx, cy = p[4], p[5]
            elif up == "Q":
                qx, qy = (cx if rel else 0) + v[0], (cy if rel else 0) + v[1]
                x, y = (cx if rel else 0) + v[2], (cy if rel else 0) + v[3]
                out.append(("C", cx + 2 / 3 * (qx - cx), cy + 2 / 3 * (qy - cy), x + 2 / 3 * (qx - x), y + 2 / 3 * (qy - y), x, y))
                cx, cy = x, y
            first = False

    for m in PATH_RE.finditer(d or ""):
        if m.group(1):
            flush()
            cmd, nums = m.group(1), []
            if cmd in "Zz":
                flush()
                cmd = None
        else:
            nums.append(float(m.group(2)))
    flush()
    return out


def shape_path(el):
    """The outline of a preset shape as path segments in the element's own box (0..w, 0..h), or None for rect/ellipse/line."""
    w, h = float(el.get("w") or 0), float(el.get("h") or 0)
    kind = el.get("shape") or "rect"
    if kind == "triangle":
        return [("M", w / 2, 0), ("L", w, h), ("L", 0, h), ("Z",)]
    if kind == "diamond":
        return [("M", w / 2, 0), ("L", w, h / 2), ("L", w / 2, h), ("L", 0, h / 2), ("Z",)]
    if kind == "star":
        pts = []
        for k in range(10):
            a = -math.pi / 2 + k * math.pi / 5
            rr = 0.5 if k % 2 == 0 else 0.2
            pts.append((w / 2 + rr * w * math.cos(a), h / 2 + rr * h * math.sin(a)))
        return [("M", *pts[0])] + [("L", *p) for p in pts[1:]] + [("Z",)]
    if kind == "hexagon":
        q = min(w * 0.25, h * 0.5)
        return [("M", q, 0), ("L", w - q, 0), ("L", w, h / 2), ("L", w - q, h), ("L", q, h), ("L", 0, h / 2), ("Z",)]
    if kind == "chevron":
        q = min(w * 0.3, h * 0.5)
        return [("M", 0, 0), ("L", w - q, 0), ("L", w, h / 2), ("L", w - q, h), ("L", 0, h), ("L", q, h / 2), ("Z",)]
    if kind == "blockarrow":
        q, t = min(w * 0.4, h * 0.6), h * 0.25
        return [("M", 0, t), ("L", w - q, t), ("L", w - q, 0), ("L", w, h / 2), ("L", w - q, h), ("L", w - q, h - t), ("L", 0, h - t), ("Z",)]
    if kind == "callout":
        r = min(float(el.get("radius") or min(w, h) * 0.12), w / 2, h * 0.4)
        bh = h * 0.8                                    # the bubble; the tail takes the last fifth
        k = 0.5523 * r
        return [("M", r, 0), ("L", w - r, 0), ("C", w - r + k, 0, w, r - k, w, r), ("L", w, bh - r),
                ("C", w, bh - r + k, w - r + k, bh, w - r, bh), ("L", w * 0.42, bh), ("L", w * 0.22, h), ("L", w * 0.26, bh),
                ("L", r, bh), ("C", r - k, bh, 0, bh - r + k, 0, bh - r), ("L", 0, r), ("C", 0, r - k, r - k, 0, r, 0), ("Z",)]
    if kind in ("path", "icon") and el.get("d"):
        vb = el.get("vb") or [w or 1, h or 1]
        sx, sy = (w / vb[0] if vb[0] else 1), (h / vb[1] if vb[1] else 1)
        out = []
        for seg in parse_path(el["d"]):
            if seg[0] == "Z":
                out.append(seg)
            else:
                out.append((seg[0], *[v * (sx if i % 2 == 0 else sy) for i, v in enumerate(seg[1:])]))
        return out
    return None


def radius_of(el):
    w, h = float(el.get("w") or 0), float(el.get("h") or 0)
    if (el.get("shape") or "rect") == "pill":
        return min(w, h) / 2
    return max(0.0, min(float(el.get("radius") or 0), w / 2, h / 2))


def dashes_of(el):
    d, sw = el.get("dash"), float(el.get("sw") or 1)
    if d in ("dash", "dashed"):
        return f"[{sw * 4:g} {sw * 3:g}] 0"
    if d in ("dot", "dotted"):
        return f"[{sw:g} {sw * 2:g}] 0"
    return None


# ------------------------------------------------------------------------------------------------ renderer
_orig_q_balance = fitz.Page._count_q_balance


def _q_balance(self):
    """A page this module builds from nothing is balanced by construction; PyMuPDF would re-read all of it on every
    insert to make sure (6 ms each on a poster, hundreds of times)."""
    if getattr(self.parent, "studio_balanced", False):
        return (0, 0)
    return _orig_q_balance(self)


fitz.Page._count_q_balance = _q_balance


def _n(v):
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def outline(el, dx=0.0, dy=0.0, grow=0.0):
    """The element's outline as absolute path segments, and whether it is a closed figure."""
    x, y = float(el.get("x") or 0) + dx - grow, float(el.get("y") or 0) + dy - grow
    w, h = float(el.get("w") or 0) + 2 * grow, float(el.get("h") or 0) + 2 * grow
    kind = el.get("shape") or "rect"
    if el.get("t") in ("text", "image", "table", "opaque") and kind in ("line", "arrow", "divider"):
        kind = "rect"
    if kind in ("line", "arrow", "divider"):
        return [("M", x, y + h / 2), ("L", x + w, y + h / 2)], False
    if kind == "ellipse":
        rx, ry, cx, cy = w / 2, h / 2, x + w / 2, y + h / 2
        kx, ky = 0.5523 * rx, 0.5523 * ry
        return [("M", cx + rx, cy), ("C", cx + rx, cy + ky, cx + kx, cy + ry, cx, cy + ry), ("C", cx - kx, cy + ry, cx - rx, cy + ky, cx - rx, cy),
                ("C", cx - rx, cy - ky, cx - kx, cy - ry, cx, cy - ry), ("C", cx + kx, cy - ry, cx + rx, cy - ky, cx + rx, cy), ("Z",)], True
    segs = shape_path({**el, "w": w, "h": h})
    if segs is None:
        if w < 0.01 or h < 0.01:
            return [], False
        r = radius_of(el)
        r = min(r + grow, w / 2, h / 2) if r else 0
        if r > 0.05:
            k = 0.5523 * r
            return [("M", x + r, y), ("L", x + w - r, y), ("C", x + w - r + k, y, x + w, y + r - k, x + w, y + r), ("L", x + w, y + h - r),
                    ("C", x + w, y + h - r + k, x + w - r + k, y + h, x + w - r, y + h), ("L", x + r, y + h),
                    ("C", x + r - k, y + h, x, y + h - r + k, x, y + h - r), ("L", x, y + r), ("C", x, y + r - k, x + r - k, y, x + r, y), ("Z",)], True
        return [("M", x, y), ("L", x + w, y), ("L", x + w, y + h), ("L", x, y + h), ("Z",)], True
    out = []
    for seg in segs:
        if seg[0] == "Z":
            out.append(seg)
        else:
            out.append((seg[0], *[v + (x if i % 2 == 0 else y) for i, v in enumerate(seg[1:])]))
    return out, True


class PathWriter:
    """Vector drawing as one PDF content stream per run of shapes (PyMuPDF's own Shape costs 30 ms a figure)."""

    def __init__(self):
        self.page, self.buf = None, []

    def add(self, page, segs, fill=None, stroke=None, sw=1.0, fa=1.0, sa=1.0, dash=None, morph=None, evenodd=False, cap=0, clips=None):
        if not segs or (fill is None and (stroke is None or sw <= 0)):
            return
        if self.page is not page:
            self.flush()
            self.page = page
        o = ["q"]
        gs = page._set_opacity(CA=sa if stroke is not None else 1, ca=fa if fill is not None else 1)
        if gs:
            o.append(f"/{gs} gs")
        if morph:
            (cx, cy), deg = morph
            t = math.radians(deg)
            c, sn = math.cos(t), math.sin(t)
            o.append(f"{_n(c)} {_n(sn)} {_n(-sn)} {_n(c)} {_n(cx - c * cx + sn * cy)} {_n(cy - sn * cx - c * cy)} cm")
        for cl_segs, cl_eo in (clips or ()):
            if not cl_segs:
                continue
            for seg in cl_segs:
                if seg[0] == "M":
                    o.append(f"{_n(seg[1])} {_n(seg[2])} m")
                elif seg[0] == "L":
                    o.append(f"{_n(seg[1])} {_n(seg[2])} l")
                elif seg[0] == "C":
                    o.append(" ".join(_n(v) for v in seg[1:]) + " c")
                elif seg[0] == "Z":
                    o.append("h")
            o.append("W* n" if cl_eo else "W n")
        if fill is not None:
            o.append(f"{_n(fill[0])} {_n(fill[1])} {_n(fill[2])} rg")
        if stroke is not None and sw > 0:
            o.append(f"{_n(stroke[0])} {_n(stroke[1])} {_n(stroke[2])} RG {_n(sw)} w")
            if dash:
                o.append(f"{dash} d")
            if cap:
                o.append(f"{int(cap)} J")
        for seg in segs:
            if seg[0] == "M":
                o.append(f"{_n(seg[1])} {_n(seg[2])} m")
            elif seg[0] == "L":
                o.append(f"{_n(seg[1])} {_n(seg[2])} l")
            elif seg[0] == "C":
                o.append(" ".join(_n(v) for v in seg[1:]) + " c")
            elif seg[0] == "Z":
                o.append("h")
        both = fill is not None and stroke is not None and sw > 0
        o.append(("B*" if evenodd else "B") if both else (("f*" if evenodd else "f") if fill is not None else "S"))
        o.append("Q")
        self.buf.append("\n".join(o))

    def flush(self):
        if self.page is not None and self.buf:
            page = self.page
            h = page.mediabox.height                         # the stream is written top-left based, like the scene
            data = f"\nq 1 0 0 -1 0 {_n(h)} cm\n" + "\n".join(self.buf) + "\nQ\n"
            if not getattr(page.parent, "studio_balanced", False):
                page.wrap_contents()
            xref = fitz.TOOLS._insert_contents(page, b" ", True)
            page.parent.update_stream(xref, data.encode("latin-1"))
        self.buf = []
        self.page = None


class Renderer:
    def __init__(self, fonts, assets_dir=None):
        self.fonts = fonts
        self.assets = Path(assets_dir) if assets_dir else None
        self.pw = PathWriter()

    def flush(self):
        self.pw.flush()

    @staticmethod
    def _morph(el):
        r = float(el.get("rot") or 0)
        if not r:
            return None
        rc = el_rect(el)
        return ((rc.x0 + rc.x1) / 2, (rc.y0 + rc.y1) / 2), r

    # ---- shapes
    def _shadow(self, page, el, op=1.0):
        sd = el.get("shadow")
        if not sd:
            return
        sd = sd if isinstance(sd, dict) else {}
        scol, salpha = rgb(sd.get("color") or "#000000")
        blur = float(sd.get("blur") if sd.get("blur") is not None else 12)
        strength = float(sd.get("op") if sd.get("op") is not None else 0.35) / 0.35
        ghost = {**el, "shape": "ellipse" if el.get("shape") == "ellipse" else (el.get("shape") if el.get("t") == "shape" else "rect")}
        for k in range(4):                                    # a soft shadow from four widening, fading layers
            segs, closed = outline(ghost, float(sd.get("x") or 0), float(sd.get("y") if sd.get("y") is not None else 4), blur * (k - 1) / 4)
            if closed:
                self.pw.add(page, segs, fill=scol, fa=min(1.0, 0.07 * salpha * op * strength), morph=self._morph(el))

    @staticmethod
    def _clip_segs(el):
        raw_clips = el.get("clips")
        if not raw_clips:
            return None
        x, y = float(el.get("x") or 0), float(el.get("y") or 0)
        w, h = float(el.get("w") or 0), float(el.get("h") or 0)
        vb = el.get("vb") or [w or 1, h or 1]
        sx, sy = (w / vb[0] if vb[0] else 1), (h / vb[1] if vb[1] else 1)
        out = []
        for cl in raw_clips:
            d = cl.get("d") if isinstance(cl, dict) else None
            if not d:
                continue
            segs = []
            for seg in parse_path(d):
                if seg[0] == "Z":
                    segs.append(seg)
                else:
                    segs.append((seg[0], *[v * (sx if i % 2 == 0 else sy) + (x if i % 2 == 0 else y) for i, v in enumerate(seg[1:])]))
            if segs:
                out.append((segs, bool(cl.get("eo"))))
        return out or None

    def draw_shape(self, page, el):
        fill, fa = rgb(el.get("fill"))
        stroke, sa = rgb(el.get("stroke"))
        sw = float(el.get("sw") if el.get("sw") is not None else (1 if stroke else 0))
        kind = el.get("shape") or "rect"
        op = float(el.get("op") if el.get("op") is not None else 1)
        fop = float(el.get("fop") if el.get("fop") is not None else 1)
        sop = float(el.get("sop") if el.get("sop") is not None else 1)
        morph = self._morph(el)
        line = kind in ("line", "arrow", "divider") and el.get("t") == "shape"
        if line and stroke is None:
            stroke, sa = (rgb(el.get("fill"))[0] or (0.1, 0.1, 0.1)), 1.0
            fill = None
        if line and sw <= 0:
            sw = 1.5
        if fill is None and (stroke is None or sw <= 0):
            return
        if fill is not None and not line:
            self._shadow(page, el, op)
        segs, closed = outline(el)
        clips = self._clip_segs(el)
        self.pw.add(page, segs, fill=fill if closed else None, stroke=stroke if sw > 0 else None, sw=sw, fa=fa * op * fop, sa=sa * op * sop,
                    dash=dashes_of(el), morph=morph, evenodd=bool(el.get("evenodd")), cap=1 if el.get("cap") == "round" else 0, clips=clips)
        if line and (kind == "arrow" or el.get("head")):
            head = el.get("head") or "end"
            x, y, w = float(el["x"]), float(el["y"]) + float(el.get("h") or 0) / 2, float(el["w"])
            a = max(sw * 4.2, 7.0)
            ends = ([(x + w, -1)] if head in ("end", "both") else []) + ([(x, 1)] if head in ("start", "both") else [])
            for ex, dirn in ends:
                self.pw.add(page, [("M", ex, y), ("L", ex + dirn * a, y - a * 0.5), ("L", ex + dirn * a, y + a * 0.5), ("Z",)],
                            fill=stroke, fa=sa * op * sop, morph=morph)

    # ---- text
    def draw_text(self, page, el):
        if not paras_of(el):
            return None
        lay = Layout(el, self.fonts)
        x0, y0 = float(el.get("x") or 0), float(el.get("y") or 0) + lay.offset_y(float(el.get("h") or 0))
        op = float(el.get("op") if el.get("op") is not None else 1)
        morph = el_morph(el)
        pmorph = self._morph(el)
        writers = {}
        lines_after = []
        page_rect = page.rect
        for ln in lay.lines:
            for it in ln["items"]:
                st = it["st"]
                by = y0 + ln["y"]
                if st["sup"]:
                    by -= st["size"] * 0.55
                elif st["sub"]:
                    by += st["size"] * 0.22
                px = x0 + it["x"]
                if st["hl"]:
                    hc, ha = rgb(st["hl"])
                    if hc:
                        t, bt = y0 + ln["top"], y0 + ln["top"] + ln["h"]
                        self.pw.add(page, [("M", px, t), ("L", px + it["w"], t), ("L", px + it["w"], bt), ("L", px, bt), ("Z",)], fill=hc, fa=ha * op, morph=pmorph)
                key = (st["color"], st["fb"], st["fi"])
                tw = writers.get(key)
                if tw is None:
                    tw = writers[key] = fitz.TextWriter(page_rect)
                if lay.ls:
                    cx = px
                    for ch in it["t"]:
                        tw.append(fitz.Point(cx, by), ch, font=st["font"], fontsize=st["size"])
                        cx += st["font"].text_length(ch, st["size"]) + lay.ls
                else:
                    tw.append(fitz.Point(px, by), it["t"], font=st["font"], fontsize=st["size"])
                col = rgb(st["color"])[0] or (0, 0, 0)
                if st["u"]:
                    lines_after.append((px, by + st["size"] * 0.11, px + it["w"], col, st["size"] * 0.055))
                if st["s"]:
                    lines_after.append((px, by - st["size"] * 0.28, px + it["w"], col, st["size"] * 0.055))
        self.flush()
        for (color, fb, fi), tw in writers.items():
            col, alpha = rgb(color)
            m = morph
            if fi:                                           # no italic file for this family: lean the upright one
                shear = fitz.Matrix(1, 0, -0.2, 1, 0, 0)
                m = (morph[0], shear * morph[1]) if morph else (fitz.Point(x0, y0), shear)
            tw.write_text(page, color=col or (0, 0, 0), opacity=alpha * op, morph=m, render_mode=2 if fb else 0)
        for (ax, ay, bx, col, wd) in lines_after:
            self.pw.add(page, [("M", ax, ay), ("L", bx, ay)], stroke=col, sw=wd, sa=op, morph=pmorph)
        return lay

    # ---- images
    def asset_path(self, name):
        if not name or not self.assets:
            return None
        p = (self.assets / os.path.basename(str(name)))
        return p if p.is_file() else None

    def draw_image(self, page, el):
        p = self.asset_path(el.get("asset"))
        rect = el_rect(el)
        if p is None or rect.width < 0.5 or rect.height < 0.5:
            if p is None:                                   # a missing picture is drawn as a quiet placeholder, never an error
                self.pw.add(page, outline({**el, "shape": "rect"})[0], fill=(0.92, 0.92, 0.92), stroke=(0.6, 0.6, 0.6), sw=0.5, morph=self._morph(el))
            return
        crop = el.get("crop") or [0, 0, 0, 0]
        rot = float(el.get("rot") or 0)
        radius = radius_of(el) if (el.get("radius") or el.get("shape") in ("pill", "ellipse")) else 0
        op = float(el.get("op") if el.get("op") is not None else 1)
        ellipse = el.get("shape") == "ellipse"
        plain = not any(abs(float(c)) > 1e-4 for c in crop) and not radius and not ellipse and op >= 0.999 and rot % 90 == 0 and not el.get("flip")
        self._shadow(page, {**el, "t": "image"})
        self.flush()
        if plain:
            page.insert_image(rect, filename=str(p), keep_proportion=False, rotate=int(-rot) % 360)
        else:
            from PIL import Image, ImageDraw
            im = Image.open(p).convert("RGBA")
            W, H = im.size
            box = (int(W * float(crop[0])), int(H * float(crop[1])), int(W * (1 - float(crop[2]))), int(H * (1 - float(crop[3]))))
            if box[2] - box[0] > 1 and box[3] - box[1] > 1:
                im = im.crop(box)
            if el.get("flip") in ("h", "hv"):
                im = im.transpose(Image.FLIP_LEFT_RIGHT)
            if el.get("flip") in ("v", "hv"):
                im = im.transpose(Image.FLIP_TOP_BOTTOM)
            W, H = im.size
            px = W / rect.width                                # image pixels per point
            if radius or ellipse:
                mask = Image.new("L", (W * 2, H * 2), 0)
                d = ImageDraw.Draw(mask)
                if ellipse:
                    d.ellipse((0, 0, W * 2 - 1, H * 2 - 1), fill=255)
                else:
                    d.rounded_rectangle((0, 0, W * 2 - 1, H * 2 - 1), radius=int(radius * px * 2), fill=255)
                mask = mask.resize((W, H), Image.LANCZOS)
                alpha = im.getchannel("A")
                from PIL import ImageChops
                im.putalpha(ImageChops.multiply(alpha, mask))
            if op < 0.999:
                im.putalpha(im.getchannel("A").point(lambda a: int(a * op)))
            target = rect
            if rot % 360:
                if abs(W / rect.width - H / rect.height) > 0.01 * px:      # make pixels square before turning
                    im = im.resize((max(1, int(rect.width * px)), max(1, int(rect.height * px))), Image.LANCZOS)
                im = im.rotate(-rot, expand=True, resample=Image.BICUBIC)
                target = rotated_bbox(el)
            buf = io.BytesIO()
            im.save(buf, "PNG", optimize=False)
            page.insert_image(target, stream=buf.getvalue(), keep_proportion=False)
        stroke, sa = rgb(el.get("stroke"))
        sw = float(el.get("sw") or 0)
        if stroke is not None and sw > 0:
            self.pw.add(page, outline({**el, "t": "image"})[0], stroke=stroke, sw=sw, sa=sa * op, morph=self._morph(el))

    # ---- tables and placeholders
    def draw_table(self, page, el):
        cols, rows = el.get("cols") or [], el.get("rows") or []
        cells = el.get("cells") or []
        if not cols or not rows:
            return
        sx = float(el.get("w") or sum(cols)) / (sum(cols) or 1)
        sy = float(el.get("h") or sum(rows)) / (sum(rows) or 1)
        y = float(el.get("y") or 0)
        for ri, rh in enumerate(rows):
            x = float(el.get("x") or 0)
            for ci, cw in enumerate(cols):
                cell = (cells[ri][ci] if ri < len(cells) and ci < len(cells[ri]) else None) or {}
                if cell.get("skip"):
                    x += cw * sx
                    continue
                w = sum(cols[ci:ci + int(cell.get("span") or 1)]) * sx
                h = sum(rows[ri:ri + int(cell.get("rspan") or 1)]) * sy
                box = {"t": "text", "x": x, "y": y, "w": w, "h": h, "fill": cell.get("fill"), "stroke": cell.get("stroke", el.get("stroke") or "#9a9a9a"),
                       "sw": cell.get("sw", el.get("sw") if el.get("sw") is not None else 0.75), "pad": cell.get("pad", el.get("pad", 4)),
                       "size": cell.get("size") or el.get("size") or 12, "font": cell.get("font") or el.get("font"), "color": cell.get("color") or el.get("color"),
                       "b": cell.get("b", el.get("b")), "i": cell.get("i"), "align": cell.get("align") or el.get("align"), "valign": cell.get("valign") or "middle",
                       "lh": el.get("lh") or 1.15, "paras": cell.get("paras"), "text": cell.get("text"), "op": el.get("op")}
                self.draw_shape(page, box)
                self.draw_text(page, box)
                x += cw * sx
            y += rh * sy

    def draw(self, page, el):
        """One scene element that is drawn from its own data (not lifted from a source PDF)."""
        if el.get("hide"):
            return
        t = el.get("t")
        if t == "image":
            self.draw_image(page, el)
        elif t == "table":
            self.draw_table(page, el)
        elif t == "opaque":
            ghost = {**el, "t": "shape", "shape": "rect", "fill": el.get("fill") or "#f1f1f1", "stroke": "#b5b5b5", "sw": 0.75, "dash": "dash"}
            self.draw_shape(page, ghost)
            self.draw_text(page, {**el, "t": "text", "text": el.get("label") or "Object", "paras": None, "size": max(8, min(float(el.get("h") or 20) / 5, 16)),
                                   "color": "#6a6a6a", "align": "center", "valign": "middle", "fill": None})
        else:
            self.draw_shape(page, el)
            self.draw_text(page, el)

    def draw_background(self, page, pg):
        col, a = rgb(pg.get("bg"))
        if col is not None and a > 0:
            r = page.rect
            self.pw.add(page, [("M", 0, 0), ("L", r.width, 0), ("L", r.width, r.height), ("L", 0, r.height), ("Z",)], fill=col, fa=a)
        if pg.get("bgimg"):
            p = self.asset_path(pg["bgimg"])
            if p:
                self.flush()
                page.insert_image(page.rect, filename=str(p), keep_proportion=False)
