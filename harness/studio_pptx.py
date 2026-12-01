"""Studio PowerPoint translation: a .pptx <-> editable scene objects, with its animations.

Runs only inside the Studio worker (python-pptx + lxml). The app's copy of the file (state/base.pptx) is never changed.

In: every slide becomes a scene page (points, origin top left). Each shape becomes an object with its place, turn, fill,
outline and text as PowerPoint would show them (theme colours and fonts, and the text styles a placeholder takes from
its layout and master, are worked out here). The layout's and master's own artwork comes along as a locked backdrop.
The slide's animation timeline becomes a plain ordered list.

Out: the original file is opened again and only what the scene changed is written into it: a moved shape gets a new
offset, a restyled one new fill or text properties, new objects become new shapes, deleted ones are taken out, and a
changed timeline is written as the same <p:timing> XML PowerPoint itself writes for those effects (the templates here
were read from a deck PowerPoint made). Everything else in the file (charts, SmartArt, notes, masters, untouched
slides) stays as it was, byte for byte in its part."""
import colorsys
import copy
import hashlib
import io
import json
import math
import re
import shutil
import time
from pathlib import Path

from lxml import etree
from pptx import Presentation
from pptx.util import Emu

import studio_draw as D

EMU = 12700.0
NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
A, P, R = "{%s}" % NS["a"], "{%s}" % NS["p"], "{%s}" % NS["r"]
RT_IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
RT_THEME = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme"
RT_LAYOUT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout"
RT_NOTES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"


def pt(emu):
    return round(float(emu or 0) / EMU, 2)


def emu(points):
    return int(round(float(points or 0) * EMU))


def local(node):
    return etree.QName(node).localname


def first(node, *paths):
    for path in paths:
        if node is None:
            return None
        node = node.find(path, NS)
    return node


# ------------------------------------------------------------------------------------------------ theme and colours
class Theme:
    def __init__(self, master):
        self.colors, self.major, self.minor, self.line_widths = {}, "Calibri Light", "Calibri", [6350, 12700, 19050]
        self.map = {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2"}
        try:
            part = master.part.part_related_by(RT_THEME)
            root = etree.fromstring(part.blob)
        except Exception:
            root = None
        if root is not None:
            scheme = root.find(".//a:clrScheme", NS)
            for c in (scheme if scheme is not None else []):
                v = c[0] if len(c) else None
                if v is not None:
                    self.colors[local(c)] = "#" + (v.get("val") if local(v) == "srgbClr" else v.get("lastClr") or "000000").lower()
            mj, mn = root.find(".//a:fontScheme/a:majorFont/a:latin", NS), root.find(".//a:fontScheme/a:minorFont/a:latin", NS)
            if mj is not None and mj.get("typeface"):
                self.major = mj.get("typeface")
            if mn is not None and mn.get("typeface"):
                self.minor = mn.get("typeface")
            widths = [int(ln.get("w") or 0) for ln in root.findall(".//a:fmtScheme/a:lnStyleLst/a:ln", NS)]
            if widths:
                self.line_widths = widths
        cm = master._element.find("p:clrMap", NS)
        if cm is not None:
            self.map.update({k: v for k, v in cm.attrib.items()})

    def scheme(self, name):
        name = self.map.get(name, name)
        return self.colors.get(name, "#000000")

    def font(self, face):
        if not face:
            return None
        if face.startswith("+mj"):
            return self.major
        if face.startswith("+mn"):
            return self.minor
        return face


PRESET_COLORS = {"black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000", "blue": "#0000ff", "yellow": "#ffff00",
                 "gray": "#808080", "grey": "#808080", "orange": "#ffa500", "darkBlue": "#00008b", "lightGray": "#d3d3d3"}


def color_in(parent, theme, ph_color=None):
    """The colour held by a fill-like node (solidFill, a gradient stop, ...) as '#rrggbb' or '#rrggbbaa'."""
    if parent is None:
        return None
    for c in parent:
        tag = local(c)
        if tag == "srgbClr":
            base = "#" + (c.get("val") or "000000").lower()
        elif tag == "schemeClr":
            base = ph_color if c.get("val") == "phClr" and ph_color else theme.scheme(c.get("val"))
        elif tag == "sysClr":
            base = "#" + (c.get("lastClr") or "000000").lower()
        elif tag == "prstClr":
            base = PRESET_COLORS.get(c.get("val"), "#000000")
        elif tag == "scrgbClr":
            base = "#%02x%02x%02x" % tuple(int(max(0, min(100000, int(c.get(k) or 0))) * 255 / 100000) for k in ("r", "g", "b"))
        else:
            continue
        r, g, b = (int(base[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
        alpha = 1.0
        for m in c:
            v = int(m.get("val") or 0) / 100000.0
            t = local(m)
            if t == "alpha":
                alpha = v
            elif t in ("lumMod", "lumOff"):
                h, l, s = colorsys.rgb_to_hls(r, g, b)
                l = max(0.0, min(1.0, l * v if t == "lumMod" else l + v))
                r, g, b = colorsys.hls_to_rgb(h, l, s)
            elif t == "tint":
                r, g, b = (x + (1 - x) * (1 - v) for x in (r, g, b))
            elif t == "shade":
                r, g, b = (x * v for x in (r, g, b))
            elif t == "satMod":
                h, l, s = colorsys.rgb_to_hls(r, g, b)
                r, g, b = colorsys.hls_to_rgb(h, l, max(0.0, min(1.0, s * v)))
        out = "#%02x%02x%02x" % tuple(max(0, min(255, int(round(x * 255)))) for x in (r, g, b))
        return out + ("%02x" % int(round(alpha * 255)) if alpha < 0.995 else "")
    return None


def fill_of(spPr, theme, ph_color=None):
    """(colour or None, css gradient or None, found) for the fill written on a node; found is False when nothing is said."""
    if spPr is None:
        return None, None, False
    for c in spPr:
        tag = local(c)
        if tag == "noFill":
            return None, None, True
        if tag == "solidFill":
            return color_in(c, theme, ph_color), None, True
        if tag == "gradFill":
            stops = []
            for gs in c.findall("a:gsLst/a:gs", NS):
                col = color_in(gs, theme, ph_color)
                if col:
                    stops.append((int(gs.get("pos") or 0) / 1000.0, col))
            stops.sort()
            if not stops:
                return None, None, True
            lin = c.find("a:lin", NS)
            ang = (int(lin.get("ang") or 0) / 60000.0 + 90) if lin is not None else 180
            css = f"linear-gradient({ang:g}deg, " + ", ".join(f"{col} {pos:g}%" for pos, col in stops) + ")"
            return stops[len(stops) // 2][1], css, True
        if tag == "pattFill":
            return color_in(c.find("a:fgClr", NS), theme, ph_color), None, True
        if tag == "blipFill":
            return None, None, True
        if tag == "grpFill":
            return None, None, False
    return None, None, False


# ------------------------------------------------------------------------------------------------ text styles
RPR_ATTRS = ("sz", "b", "i", "u", "strike", "baseline", "spc")


def rpr_props(rpr, theme):
    """What a run-properties node says, as scene fields (only what it says)."""
    out = {}
    if rpr is None:
        return out
    if rpr.get("sz"):
        out["size"] = int(rpr.get("sz")) / 100.0
    if rpr.get("b") is not None:
        out["b"] = rpr.get("b") in ("1", "true")
    if rpr.get("i") is not None:
        out["i"] = rpr.get("i") in ("1", "true")
    if rpr.get("u") is not None:
        out["u"] = rpr.get("u") not in ("none", "")
    if rpr.get("strike") not in (None, "noStrike"):
        out["s"] = True
    if rpr.get("baseline"):
        try:
            bl = int(rpr.get("baseline"))
            if bl > 0:
                out["sup"] = True
            elif bl < 0:
                out["sub"] = True
        except ValueError:
            pass
    if rpr.get("spc"):
        try:
            out["ls"] = int(rpr.get("spc")) / 100.0
        except ValueError:
            pass
    sf = rpr.find("a:solidFill", NS)
    if sf is not None:
        col = color_in(sf, theme)
        if col:
            out["color"] = col
    lat = rpr.find("a:latin", NS)
    if lat is not None and lat.get("typeface"):
        out["font"] = theme.font(lat.get("typeface"))
    hl = rpr.find("a:highlight", NS)
    if hl is not None:
        col = color_in(hl, theme)
        if col:
            out["hl"] = col
    return out


def ppr_props(ppr, theme):
    """What a paragraph-properties (or list-level) node says: alignment, spacing, bullet, and its default run look."""
    out = {}
    if ppr is None:
        return out
    if ppr.get("algn"):
        out["align"] = {"l": "left", "ctr": "center", "r": "right", "just": "justify", "dist": "justify"}.get(ppr.get("algn"), "left")
    ln = ppr.find("a:lnSpc", NS)
    if ln is not None:
        pct, pts = ln.find("a:spcPct", NS), ln.find("a:spcPts", NS)
        if pct is not None:
            out["lh_pct"] = int(pct.get("val") or 100000) / 100000.0
        elif pts is not None:
            out["lh_pts"] = int(pts.get("val") or 0) / 100.0
    for tag, key in (("a:spcBef", "sb"), ("a:spcAft", "sa")):
        sp = ppr.find(tag, NS)
        if sp is not None:
            pts, pct = sp.find("a:spcPts", NS), sp.find("a:spcPct", NS)
            if pts is not None:
                out[key] = int(pts.get("val") or 0) / 100.0
            elif pct is not None:
                out[key + "_pct"] = int(pct.get("val") or 0) / 100000.0
    if ppr.find("a:buNone", NS) is not None:
        out["list"] = ""
    elif ppr.find("a:buAutoNum", NS) is not None:
        out["list"] = "number"
    elif ppr.find("a:buChar", NS) is not None:
        out["list"] = "bullet"
    out.update({"run:" + k: v for k, v in rpr_props(ppr.find("a:defRPr", NS), theme).items()})
    return out


class TextChain:
    """The places a paragraph's look can come from, nearest first: the shape's own list style, its layout placeholder,
    its master placeholder, the master's title/body/other styles, the presentation's defaults."""

    def __init__(self, theme, sources):
        self.theme, self.sources, self._cache = theme, [s for s in sources if s is not None], {}

    def level(self, lvl):
        if lvl not in self._cache:
            merged = {}
            for src in reversed(self.sources):                   # far ones first, so nearer ones win
                node = src.find(f"a:lvl{lvl + 1}pPr", NS)
                if node is None and lvl == 0:
                    node = src.find("a:defPPr", NS)
                merged.update(ppr_props(node, self.theme))
            self._cache[lvl] = merged
        return self._cache[lvl]


def body_props(nodes):
    """bodyPr attributes, the shape's own first then what its placeholders say."""
    out = {}
    for bp in nodes:
        if bp is None:
            continue
        for k in ("wrap", "lIns", "tIns", "rIns", "bIns", "anchor", "vert"):
            if k not in out and bp.get(k) is not None:
                out[k] = bp.get(k)
        if "fit" not in out:
            na = bp.find("a:normAutofit", NS)
            if na is not None:
                out["fit"] = int(na.get("fontScale") or 100000) / 100000.0
            elif bp.find("a:spAutoFit", NS) is not None:
                out["auto"] = "height"
    return out


# ------------------------------------------------------------------------------------------------ reading shapes
PRST = {"rect": "rect", "roundRect": "rect", "ellipse": "ellipse", "triangle": "triangle", "diamond": "diamond", "star5": "star",
        "hexagon": "hexagon", "chevron": "chevron", "homePlate": "chevron", "rightArrow": "blockarrow", "wedgeRectCallout": "callout",
        "wedgeRoundRectCallout": "callout", "line": "line", "straightConnector1": "line", "flowChartProcess": "rect",
        "flowChartAlternateProcess": "rect", "flowChartTerminator": "pill", "round2SameRect": "rect", "snip1Rect": "rect"}
PH_MASTER = {"ctrTitle": "title", "subTitle": "body", "obj": "body", "body": "body", "title": "title", "dt": "dt", "ftr": "ftr", "sldNum": "sldNum"}


class Importer:
    def __init__(self, prs, assets_dir, fonts):
        self.prs, self.assets, self.fonts = prs, Path(assets_dir), fonts
        self.assets.mkdir(parents=True, exist_ok=True)
        self.themes = {}
        self.default_style = prs.part._element.find("p:defaultTextStyle", NS)
        self._blobs = {}

    def theme(self, master):
        key = id(master._element)
        if key not in self.themes:
            self.themes[key] = Theme(master)
        return self.themes[key]

    def asset(self, part):
        key = str(part.partname)
        if key in self._blobs:
            return self._blobs[key]
        blob = part.blob
        ext = str(part.partname).rsplit(".", 1)[-1].lower()
        if ext in ("jpeg", "jpe"):
            ext = "jpg"
        if ext not in ("png", "jpg", "gif", "webp", "svg", "bmp"):
            try:                                            # EMF, WMF, TIFF: the browser cannot show them
                from PIL import Image
                im = Image.open(io.BytesIO(blob))
                buf = io.BytesIO()
                im.convert("RGBA").save(buf, "PNG")
                blob, ext = buf.getvalue(), "png"
            except Exception:
                self._blobs[key] = None
                return None
        if ext == "bmp":
            ext = "png"
            try:
                from PIL import Image
                buf = io.BytesIO()
                Image.open(io.BytesIO(blob)).save(buf, "PNG")
                blob = buf.getvalue()
            except Exception:
                pass
        name = hashlib.sha1(blob).hexdigest()[:16] + "." + ext
        f = self.assets / name
        if not f.exists():
            f.write_bytes(blob)
        self._blobs[key] = name
        return name

    # ---- geometry
    @staticmethod
    def xfrm(node):
        x = first(node, "p:spPr", "a:xfrm")
        if x is None:
            x = first(node, "p:grpSpPr", "a:xfrm")
        if x is None:
            x = node.find("p:xfrm", NS)
        if x is None:
            return None
        off, ext = x.find("a:off", NS), x.find("a:ext", NS)
        if off is None or ext is None:
            return None
        return {"x": int(off.get("x") or 0), "y": int(off.get("y") or 0), "w": int(ext.get("cx") or 0), "h": int(ext.get("cy") or 0),
                "rot": int(x.get("rot") or 0) / 60000.0, "fh": x.get("flipH") in ("1", "true"), "fv": x.get("flipV") in ("1", "true"), "node": x}

    @staticmethod
    def ph_of(node):
        ph = node.find(".//p:nvPr/p:ph", NS)
        if ph is None:
            return None
        return {"type": ph.get("type") or "obj", "idx": ph.get("idx") or "0"}

    def find_ph(self, holder, ph, by_type_only=False):
        """The placeholder shape on a layout or master that a slide placeholder takes its look from."""
        if holder is None or ph is None:
            return None
        cands = holder._element.findall(".//p:cSld/p:spTree/p:sp", NS) + holder._element.findall(".//p:cSld/p:spTree/p:pic", NS)
        want_type = PH_MASTER.get(ph["type"], ph["type"]) if by_type_only else ph["type"]
        best = None
        for c in cands:
            cph = c.find(".//p:nvPr/p:ph", NS)
            if cph is None:
                continue
            ctype, cidx = cph.get("type") or "obj", cph.get("idx") or "0"
            if not by_type_only and cidx == ph["idx"] and (ctype == ph["type"] or ph["idx"] != "0"):
                return c
            if (PH_MASTER.get(ctype, ctype) if by_type_only else ctype) == want_type and best is None:
                best = c
        return best

    # ---- one slide
    def slide(self, slide, index):
        layout = slide.slide_layout
        master = layout.slide_master
        theme = self.theme(master)
        prefix = f"s{index + 1}"
        ids = _Ids(prefix)
        pg = {"id": prefix, "w": pt(self.prs.slide_width), "h": pt(self.prs.slide_height), "src": {"i": index, "sldid": int(slide.slide_id)}, "els": []}
        if slide._element.get("show") in ("0", "false"):
            pg["hidden"] = True
        # background: the slide's own, else its layout's, else its master's
        for holder in (slide, layout, master):
            bg = first(holder._element, "p:cSld", "p:bg")
            if bg is None:
                continue
            bgpr, bgref = bg.find("p:bgPr", NS), bg.find("p:bgRef", NS)
            if bgpr is not None:
                col, grad, found = fill_of(bgpr, theme)
                blip = first(bgpr, "a:blipFill", "a:blip")
                if blip is not None and blip.get(R + "embed"):
                    try:
                        name = self.asset(holder.part.related_part(blip.get(R + "embed")))
                        if name:
                            pg["bgimg"] = name
                    except Exception:
                        pass
                if col:
                    pg["bg"] = col[:7]
                if grad:
                    pg["bggrad"] = grad
            elif bgref is not None:
                col = color_in(bgref, theme)
                if col:
                    pg["bg"] = col[:7]
            break
        pg.setdefault("bg", "#ffffff")
        # the master's and layout's own artwork, as a locked backdrop
        show_master = slide._element.get("showMasterSp") not in ("0", "false") and layout._element.get("showMasterSp") not in ("0", "false")
        n_back = 0
        for holder, on in ((master, show_master), (layout, slide._element.get("showMasterSp") not in ("0", "false"))):
            if not on:
                continue
            tree = first(holder._element, "p:cSld", "p:spTree")
            for node in (tree if tree is not None else []):
                if local(node) not in ("sp", "pic", "cxnSp", "grpSp") or node.find(".//p:nvPr/p:ph", NS) is not None:
                    continue
                for el in self.shape(node, holder, theme, master, None, None, ids, (1, 1, 0, 0), None, backdrop=True):
                    n_back += 1
                    el.update({"id": f"{prefix}_back{n_back}", "layer": "master", "lock": True})
                    el.pop("src", None)
                    pg["els"].append(el)
        tree = slide.shapes._spTree
        for node in tree:
            if local(node) in ("sp", "pic", "cxnSp", "grpSp", "graphicFrame"):
                pg["els"].extend(self.shape(node, slide, theme, master, layout, index, ids, (1, 1, 0, 0), None))
        pg["anims"] = read_timing(slide._element, {e["src"]["sid"]: e["id"] for e in pg["els"] if e.get("src")})
        return pg

    def shape(self, node, holder, theme, master, layout, index, ids, g, group, backdrop=False):
        """A shape node as scene elements (a group gives one per child). g = (sx, sy, tx, ty): child space to slide EMU."""
        tag = local(node)
        cnv = node.find(".//p:cNvPr", NS)
        sid = int(cnv.get("id") or 0) if cnv is not None else 0
        name = (cnv.get("name") or "") if cnv is not None else ""
        hidden = cnv is not None and cnv.get("hidden") in ("1", "true")
        ph = self.ph_of(node) if tag in ("sp", "pic") else None
        lay_ph = self.find_ph(layout, ph) if ph and layout is not None else None
        mas_ph = self.find_ph(master, ph, by_type_only=True) if ph else None
        xf = self.xfrm(node)
        if xf is None and ph:
            for donor in (lay_ph, mas_ph):
                xf = self.xfrm(donor) if donor is not None else None
                if xf is not None:
                    xf = {**xf, "node": None}
                    break
        if tag == "grpSp":
            if xf is None:
                return []
            cx = first(node, "p:grpSpPr", "a:xfrm")
            choff, chext = cx.find("a:chOff", NS), cx.find("a:chExt", NS)
            cw, chh = int(chext.get("cx") or 0) if chext is not None else xf["w"], int(chext.get("cy") or 0) if chext is not None else xf["h"]
            sx, sy = (xf["w"] / cw if cw else 1.0), (xf["h"] / chh if chh else 1.0)
            tx = xf["x"] - (int(choff.get("x") or 0) if choff is not None else xf["x"]) * sx
            ty = xf["y"] - (int(choff.get("y") or 0) if choff is not None else xf["y"]) * sy
            g2 = (g[0] * sx, g[1] * sy, g[0] * tx + g[2], g[1] * ty + g[3])
            gid = group or f"{ids.prefix}_g{sid}"
            out = []
            for child in node:
                if local(child) in ("sp", "pic", "cxnSp", "grpSp", "graphicFrame"):
                    out.extend(self.shape(child, holder, theme, master, layout, index, ids, g2, gid, backdrop))
            return out
        if xf is None:
            return []
        x, y = pt(g[0] * xf["x"] + g[2]), pt(g[1] * xf["y"] + g[3])
        w, h = pt(g[0] * xf["w"]), pt(g[1] * xf["h"])
        el = {"x": x, "y": y, "w": w, "h": h}
        if abs(xf["rot"]) > 0.01:
            el["rot"] = round(xf["rot"], 2)
        src = {"s": index, "sid": sid, "k": tag}
        if g != (1, 1, 0, 0):
            src["g"] = [round(v, 6) for v in g]
        if hidden:
            el["hide"] = True
        if group:
            el["group"] = group
        spPr = node.find("p:spPr", NS)
        style = node.find("p:style", NS)
        if tag == "graphicFrame":
            tbl = node.find(".//a:tbl", NS)
            if tbl is not None:
                el.update(self.table(tbl, theme, master))
                el["t"] = "table"
                base = "table"
            else:
                uri = (first(node, "a:graphic", "a:graphicData").get("uri") or "") if first(node, "a:graphic", "a:graphicData") is not None else ""
                el["t"] = "opaque"
                el["label"] = "Chart" if "chart" in uri else "SmartArt" if "diagram" in uri else "Embedded object"
                base = "chart" if "chart" in uri else "object"
            el["id"] = ids.make(_slug(name) or base, numbered=not _slug(name))
            el["src"] = src
            if name:
                el["name"] = name
            return [el]
        # fill and outline
        fill, grad, found = fill_of(spPr, theme)
        if not found and style is not None and tag != "pic":
            ref = style.find("a:fillRef", NS)
            if ref is not None and int(ref.get("idx") or 0) > 0:
                fill = color_in(ref, theme)
        if not found and ph and tag == "sp":
            for donor in (lay_ph, mas_ph):
                if donor is not None:
                    f2, g2_, found2 = fill_of(donor.find("p:spPr", NS), theme)
                    if found2:
                        fill, grad = f2, g2_
                        break
        ln = spPr.find("a:ln", NS) if spPr is not None else None
        stroke, sw, dash, head = None, 0.0, None, None
        ln_found = False
        if ln is not None:
            if ln.find("a:noFill", NS) is not None:
                ln_found = True
            else:
                col = color_in(ln.find("a:solidFill", NS), theme)
                if col:
                    stroke, ln_found = col, True
                if ln.get("w"):
                    sw = pt(ln.get("w"))
                pd = ln.find("a:prstDash", NS)
                if pd is not None and pd.get("val") not in (None, "solid"):
                    dash = "dot" if "ot" in pd.get("val") and "ash" not in pd.get("val").lower() else "dash"
                he, te = ln.find("a:headEnd", NS), ln.find("a:tailEnd", NS)
                a_he = he is not None and he.get("type") not in (None, "none")
                a_te = te is not None and te.get("type") not in (None, "none")
                head = "both" if a_he and a_te else "end" if a_te else "start" if a_he else None
        if not ln_found and style is not None:
            ref = style.find("a:lnRef", NS)
            if ref is not None and int(ref.get("idx") or 0) > 0:
                stroke = color_in(ref, theme)
                if not sw:
                    idx = int(ref.get("idx"))
                    sw = pt(theme.line_widths[min(idx, len(theme.line_widths)) - 1])
        if stroke and not sw:
            sw = 0.75
        prst = first(spPr, "a:prstGeom")
        prst_name = prst.get("prst") if prst is not None else ("rect" if tag != "cxnSp" else "line")
        custom = spPr.find("a:custGeom", NS) if spPr is not None else None
        if tag == "cxnSp" or prst_name in ("line", "straightConnector1") or (prst_name or "").startswith(("bentConnector", "curvedConnector")):
            # a line from one corner of its box to the other; kept as a length and a turn so it moves like any object
            x1, y1, x2, y2 = x, y, x + w, y + h
            if xf["fh"]:
                x1, x2 = x2, x1
            if xf["fv"]:
                y1, y2 = y2, y1
            length = math.hypot(x2 - x1, y2 - y1)
            ang = math.degrees(math.atan2(y2 - y1, x2 - x1)) + xf["rot"]
            el.update({"t": "shape", "shape": "arrow" if head else "line", "x": round((x1 + x2) / 2 - length / 2, 2), "y": round((y1 + y2) / 2, 2),
                       "w": round(length, 2), "h": 0, "stroke": (stroke or "#000000"), "sw": sw or 1})
            if abs(ang) > 0.01:
                el["rot"] = round(ang, 2)
            else:
                el.pop("rot", None)
            if head:
                el["head"] = head
            if dash:
                el["dash"] = dash
            el["id"] = ids.make(_slug(name) or "line", numbered=not _slug(name))
            el["src"] = {**src, "line": True}
            if name:
                el["name"] = name
            return [el]
        if tag == "pic":
            el["t"] = "image"
            blip = first(node, "p:blipFill", "a:blip")
            rid = blip.get(R + "embed") if blip is not None else None
            if rid:
                try:
                    asset = self.asset(holder.part.related_part(rid))
                    if asset:
                        el["asset"] = asset
                except Exception:
                    pass
            sr = first(node, "p:blipFill", "a:srcRect")
            if sr is not None:
                crop = [int(sr.get(k) or 0) / 100000.0 for k in ("l", "t", "r", "b")]
                if any(abs(c) > 0.0005 for c in crop):
                    el["crop"] = [round(c, 4) for c in crop]
            if prst_name == "ellipse":
                el["shape"] = "ellipse"
            elif prst_name == "roundRect":
                el["radius"] = round(self.adj(prst, 16667) * min(w, h), 2)
            if stroke:
                el["stroke"], el["sw"] = stroke, sw
            if xf["fh"] or xf["fv"]:
                el["flip"] = ("h" if xf["fh"] else "") + ("v" if xf["fv"] else "")
            el["id"] = ids.make(_slug(name) if name and not re.match(r"(picture|image|content placeholder|grafik)\s*\d*$", name, re.I) else "pic", numbered=True)
            el["src"] = src
            if name:
                el["name"] = name
            return [el]
        # an ordinary shape or text box
        txbox = node.find(".//p:cNvSpPr", NS)
        is_txbox = txbox is not None and txbox.get("txBox") in ("1", "true")
        kind = PRST.get(prst_name or "rect")
        el["t"] = "text" if (is_txbox or ph) and not fill and not stroke else "shape"
        if custom is not None:
            d, vb = self.custom_path(custom)
            if d:
                el["shape"], el["d"], el["vb"] = "path", d, vb
        elif kind and kind != "rect":
            el["shape"] = kind
        elif kind is None and prst_name:
            el["shape"] = "rect"
            el["prst"] = prst_name                              # a preset this editor draws as a box; kept as it is on save
        if prst_name in ("roundRect", "flowChartAlternateProcess", "wedgeRoundRectCallout", "round2SameRect"):
            el["radius"] = round(self.adj(prst, 16667) * min(w, h), 2)
        if fill:
            el["fill"] = fill
        if grad:
            el["grad"] = grad
        if stroke:
            el["stroke"], el["sw"] = stroke, round(sw, 2)
        if dash:
            el["dash"] = dash
        if xf["fh"] or xf["fv"]:
            el["flip"] = ("h" if xf["fh"] else "") + ("v" if xf["fv"] else "")
        tx = node.find("p:txBody", NS)
        ph_kind = (ph or {}).get("type")
        if tx is not None:
            self.text(el, node, tx, theme, master, ph, lay_ph, mas_ph, style, is_txbox)
        role = {"title": "title", "ctrTitle": "title", "subTitle": "subtitle", "body": "body", "obj": "body", "sldNum": "slide_number", "ftr": "footer", "dt": "date"}.get(ph_kind)
        text = D.plain_text(el)
        if el["t"] == "shape" and not text:
            for k in ("paras", "font", "size", "color", "b", "i", "align", "valign", "pad", "lh", "wrap", "fit", "auto"):
                el.pop(k, None)
        if backdrop and not text and not fill and not stroke and not el.get("d"):
            return []
        nm = role or (_slug(name) if name and not re.match(r"(textbox|text box|rectangle|oval|shape|freeform|rounded rectangle|title|content placeholder|text placeholder|subtitle|google shape;?)[\s\d;:a-z]*$", name, re.I) else "") \
            or _slug(text) or ("text" if el["t"] == "text" else "shape")
        el["id"] = ids.make(nm, numbered=nm in ("text", "shape"))
        if ph:
            src["ph"] = ph_kind
        el["src"] = src
        if name:
            el["name"] = name
        return [el]

    @staticmethod
    def adj(prst, default):
        gd = prst.find("a:avLst/a:gd", NS) if prst is not None else None
        if gd is not None:
            m = re.match(r"val\s+(-?\d+)", gd.get("fmla") or "")
            if m:
                return max(0.0, min(0.5, int(m.group(1)) / 100000.0))
        return default / 100000.0

    @staticmethod
    def custom_path(custom):
        parts, vb = [], None
        for path in custom.findall("a:pathLst/a:path", NS):
            pw, phh = float(path.get("w") or 0), float(path.get("h") or 0)
            if vb is None and pw and phh:
                vb = [pw, phh]
            for cmd in path:
                t = local(cmd)
                pts = [(float(p.get("x") or 0), float(p.get("y") or 0)) for p in cmd.findall("a:pt", NS)]
                if t == "moveTo" and pts:
                    parts.append(f"M{pts[0][0]:g} {pts[0][1]:g}")
                elif t == "lnTo" and pts:
                    parts.append(f"L{pts[0][0]:g} {pts[0][1]:g}")
                elif t == "cubicBezTo" and len(pts) == 3:
                    parts.append("C" + " ".join(f"{a:g} {b:g}" for a, b in pts))
                elif t == "quadBezTo" and len(pts) == 2:
                    parts.append("Q" + " ".join(f"{a:g} {b:g}" for a, b in pts))
                elif t == "close":
                    parts.append("Z")
                elif t == "arcTo":
                    return None, None                          # arcs: left to PowerPoint, drawn here as a box
        return ("".join(parts), vb) if parts and vb else (None, None)

    def text(self, el, node, tx, theme, master, ph, lay_ph, mas_ph, style, is_txbox):
        ph_type = (ph or {}).get("type")
        tstyles = master._element.find("p:txStyles", NS)
        if ph_type in ("title", "ctrTitle"):
            mstyle = tstyles.find("p:titleStyle", NS) if tstyles is not None else None
        elif ph:
            mstyle = tstyles.find("p:bodyStyle", NS) if tstyles is not None else None
            if ph_type in ("sldNum", "ftr", "dt"):
                mstyle = tstyles.find("p:otherStyle", NS) if tstyles is not None else None
        else:
            mstyle = tstyles.find("p:otherStyle", NS) if tstyles is not None else None
        sources = [tx.find("a:lstStyle", NS),
                   first(lay_ph, "p:txBody", "a:lstStyle") if lay_ph is not None else None,
                   first(mas_ph, "p:txBody", "a:lstStyle") if mas_ph is not None else None,
                   mstyle, self.default_style if not ph else None]
        chain = TextChain(theme, sources)
        bp = body_props([tx.find("a:bodyPr", NS), first(lay_ph, "p:txBody", "a:bodyPr") if lay_ph is not None else None,
                         first(mas_ph, "p:txBody", "a:bodyPr") if mas_ph is not None else None])
        ins = [pt(bp.get(k, d)) for k, d in (("tIns", 45720), ("rIns", 91440), ("bIns", 45720), ("lIns", 91440))]
        el["pad"] = ins
        anchor = bp.get("anchor")
        if anchor in ("ctr", "b"):
            el["valign"] = "middle" if anchor == "ctr" else "bottom"
        if bp.get("wrap") == "none":
            el["wrap"] = False
        if bp.get("fit") and bp["fit"] < 0.999:
            el["fit"] = round(bp["fit"], 4)
        if bp.get("auto"):
            el["auto"] = bp["auto"]
        font_ref = style.find("a:fontRef", NS) if style is not None else None
        ref_color = color_in(font_ref, theme) if font_ref is not None else None
        paras, weight = [], {}
        for p in tx.findall("a:p", NS):
            ppr = p.find("a:pPr", NS)
            lvl = int(ppr.get("lvl") or 0) if ppr is not None else 0
            inherited = chain.level(lvl)
            own = ppr_props(ppr, theme)
            merged = {**inherited, **own}
            para = {"r": []}
            if merged.get("align") and merged["align"] != "left":
                para["align"] = merged["align"]
            if merged.get("list"):
                para["list"] = merged["list"]
            if lvl:
                para["lvl"] = lvl
            if merged.get("lh_pct") and abs(merged["lh_pct"] - 1) > 0.01:
                para["lhk"] = round(merged["lh_pct"], 3)
            for k in ("sb", "sa"):
                if merged.get(k):
                    para[k] = round(merged[k], 2)
            base_run = {k[4:]: v for k, v in merged.items() if k.startswith("run:")}
            if ref_color and "color" not in base_run:
                base_run["color"] = ref_color
            for child in p:
                t = local(child)
                if t in ("r", "fld"):
                    text = "".join(x.text or "" for x in child.findall("a:t", NS))
                    props = {**base_run, **rpr_props(child.find("a:rPr", NS), theme)}
                elif t == "br":
                    text, props = "\v", dict(base_run)
                else:
                    continue
                if not text:
                    continue
                run = {"t": text, **props}
                run.setdefault("size", 18.0)
                run.setdefault("color", theme.scheme("tx1"))
                run.setdefault("font", theme.minor if ph_type not in ("title", "ctrTitle") else theme.major)
                run["font"] = self.fonts.family(run["font"])
                key = (run["font"], run["size"], run["color"], bool(run.get("b")), bool(run.get("i")))
                weight[key] = weight.get(key, 0) + len(text.strip()) + 0.01
                if para["r"] and {k: v for k, v in para["r"][-1].items() if k != "t"} == {k: v for k, v in run.items() if k != "t"}:
                    para["r"][-1]["t"] += text
                else:
                    para["r"].append(run)
            if not para["r"]:
                end = rpr_props(p.find("a:endParaRPr", NS), theme)
                para["_empty"] = {**base_run, **end}
            paras.append(para)
        while paras and not paras[-1]["r"] and len(paras) > 1:
            paras.pop()
        if not any(p["r"] for p in paras):
            hint = paras[0].get("_empty", {}) if paras else {}
            lvl0 = {k[4:]: v for k, v in chain.level(0).items() if k.startswith("run:")}
            hint = {**lvl0, **hint}
            el["size"] = float(hint.get("size") or 18)
            el["font"] = self.fonts.family(hint.get("font") or theme.minor)
            el["color"] = hint.get("color") or ref_color or theme.scheme("tx1")
            if hint.get("b"):
                el["b"] = True
            al = chain.level(0).get("align")
            if al and al != "left":
                el["align"] = al
            el["paras"] = []
            return
        font, size, color, bold, italic = max(weight, key=weight.get)
        el.update({"font": font, "size": size, "color": color})
        if bold:
            el["b"] = True
        if italic:
            el["i"] = True
        aligns = [p.get("align", "left") for p in paras if p["r"]]
        if aligns and all(a == aligns[0] for a in aligns) and aligns[0] != "left":
            el["align"] = aligns[0]
        lhs = [p.get("lhk", 1.0) for p in paras if p["r"]]
        el["lh"] = round(1.2 * (sum(lhs) / len(lhs)), 3) if lhs else 1.2
        for p in paras:
            p.pop("_empty", None)
            p.pop("lhk", None)
            if p.get("align") == el.get("align"):
                p.pop("align", None)
            for run in p["r"]:
                for k, v in (("font", font), ("size", size), ("color", color)):
                    if run.get(k) == v:
                        run.pop(k, None)
                if bool(run.get("b")) == bold:
                    run.pop("b", None)
                elif "b" not in run:
                    run["b"] = False
                if bool(run.get("i")) == italic:
                    run.pop("i", None)
                elif "i" not in run:
                    run["i"] = False
                if not run.get("u"):
                    run.pop("u", None)
        el["paras"] = paras

    def table(self, tbl, theme, master):
        cols = [pt(gc.get("w")) for gc in tbl.findall("a:tblGrid/a:gridCol", NS)]
        rows, cells = [], []
        pr = tbl.find("a:tblPr", NS)
        first_row = pr is not None and pr.get("firstRow") in ("1", "true")
        band = pr is not None and pr.get("bandRow") in ("1", "true")
        accent = theme.scheme("accent1")
        ar, ag, ab = (int(accent[i:i + 2], 16) for i in (1, 3, 5))
        tint = lambda k: "#%02x%02x%02x" % tuple(int(c + (255 - c) * k) for c in (ar, ag, ab))
        for ri, tr in enumerate(tbl.findall("a:tr", NS)):
            rows.append(pt(tr.get("h")))
            row = []
            for tc in tr.findall("a:tc", NS):
                cell = {}
                if tc.get("hMerge") in ("1", "true") or tc.get("vMerge") in ("1", "true"):
                    row.append({"skip": True})
                    continue
                if tc.get("gridSpan"):
                    cell["span"] = int(tc.get("gridSpan"))
                if tc.get("rowSpan"):
                    cell["rspan"] = int(tc.get("rowSpan"))
                text, size, bold, color = [], None, None, None
                for p in tc.findall("a:txBody/a:p", NS):
                    line = ""
                    for r in p.findall("a:r", NS):
                        line += "".join(x.text or "" for x in r.findall("a:t", NS))
                        rp = rpr_props(r.find("a:rPr", NS), theme)
                        size = size or rp.get("size")
                        bold = rp.get("b") if bold is None else bold
                        color = color or rp.get("color")
                    text.append(line)
                    ppr = ppr_props(p.find("a:pPr", NS), theme)
                    if ppr.get("align") and ppr["align"] != "left":
                        cell["align"] = ppr["align"]
                cell["text"] = "\n".join(text).rstrip("\n")
                col, _, found = fill_of(tc.find("a:tcPr", NS), theme)
                if found and col:
                    cell["fill"] = col
                elif first_row and ri == 0:
                    cell["fill"], cell["color"], cell["b"] = accent, "#ffffff", True
                elif band:
                    cell["fill"] = tint(0.8) if (ri - (1 if first_row else 0)) % 2 == 0 else tint(0.9)
                if size:
                    cell["size"] = size
                if bold:
                    cell["b"] = True
                if color:
                    cell["color"] = color
                row.append(cell)
            cells.append(row)
        return {"cols": cols, "rows": rows, "cells": cells, "size": 14, "font": self.fonts.family(theme.minor), "color": theme.scheme("tx1"), "stroke": "#ffffff", "sw": 1}


class _Ids:
    def __init__(self, prefix):
        self.prefix, self.taken, self.n = prefix, set(), {}

    def make(self, base, numbered=False):
        base = re.sub(r"[^a-z0-9_]", "", str(base).lower())[:24] or "el"
        if numbered:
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


def _slug(text, n=22):
    words = re.findall(r"[A-Za-z0-9]+", str(text or "").lower())
    out = ""
    for w in words[:4]:
        if len(out) + len(w) + 1 > n:
            break
        out += ("_" if out else "") + w
    return out


# ------------------------------------------------------------------------------------------------ animations
# (class, presetID) -> effect name, as PowerPoint numbers them
FX = {("entr", 1): "appear", ("entr", 10): "fade", ("entr", 2): "fly", ("entr", 22): "wipe", ("entr", 53): "zoom", ("entr", 23): "zoom",
      ("entr", 42): "float", ("entr", 47): "float", ("emph", 26): "pulse", ("emph", 6): "grow", ("emph", 8): "spin",
      ("exit", 1): "appear", ("exit", 10): "fade", ("exit", 2): "fly", ("exit", 22): "wipe", ("exit", 53): "zoom", ("exit", 23): "zoom",
      ("exit", 42): "float", ("exit", 47): "float"}
CLS = {"entr": "in", "emph": "emph", "exit": "out"}
CLS_BACK = {"in": "entr", "emph": "emph", "out": "exit"}
PRESET = {("in", "appear"): 1, ("in", "fade"): 10, ("in", "fly"): 2, ("in", "wipe"): 22, ("in", "zoom"): 53, ("in", "float"): 42,
          ("emph", "pulse"): 26, ("emph", "grow"): 6, ("emph", "spin"): 8,
          ("out", "appear"): 1, ("out", "fade"): 10, ("out", "fly"): 2, ("out", "wipe"): 22, ("out", "zoom"): 53, ("out", "float"): 42}
DIR_SUB = {"up": 1, "right": 2, "down": 4, "left": 8}                 # the side it comes from (or leaves to)
SUB_DIR = {v: k for k, v in DIR_SUB.items()}
DEFAULT_DUR = {"appear": 0.001, "fade": 0.5, "fly": 0.5, "wipe": 0.5, "zoom": 0.5, "float": 1.0, "pulse": 0.5, "grow": 2.0, "spin": 2.0}
ON = {"clickEffect": "click", "withEffect": "with", "afterEffect": "after"}
ON_BACK = {v: k for k, v in ON.items()}


def read_timing(sld, sid_to_id):
    """The slide's animation timeline as a list, in play order: {"el", "fx", "cls", "on", "dur", "delay", "dir"}.
    An effect this editor has no name for is kept as {"fx": "other", "raw": n} and written back unchanged."""
    timing = sld.find("p:timing", NS)
    if timing is None:
        return []
    out = []
    main = timing.find(".//p:cTn[@nodeType='mainSeq']", NS)
    if main is None:
        return []
    k = 0
    for ctn in main.iter(P + "cTn"):
        cls = ctn.get("presetClass")
        if not cls:
            continue
        tgt = ctn.find(".//p:spTgt", NS)
        sid = int(tgt.get("spid") or 0) if tgt is not None else 0
        el_id = sid_to_id.get(sid)
        pid = int(ctn.get("presetID") or 0)
        fx = FX.get((cls, pid))
        cond = ctn.find("p:stCondLst/p:cond", NS)
        try:
            delay = int(cond.get("delay") or 0) / 1000.0 if cond is not None else 0.0
        except ValueError:
            delay = 0.0
        durs = []
        for inner in ctn.findall(".//p:childTnLst//p:cTn", NS):
            d = inner.get("dur")
            if d and d.isdigit() and int(d) > 1:
                durs.append(int(d) * (2 if inner.get("autoRev") == "1" else 1))
        a = {"el": el_id, "fx": fx or "other", "cls": CLS.get(cls, "in"), "on": ON.get(ctn.get("nodeType"), "click")}
        dur = max(durs) / 1000.0 if durs else DEFAULT_DUR.get(fx or "", 0.5)
        a["dur"] = round(dur, 3)
        if delay:
            a["delay"] = round(delay, 3)
        sub = int(ctn.get("presetSubtype") or 0)
        if fx in ("fly", "wipe") and sub in SUB_DIR:
            a["dir"] = SUB_DIR[sub]
        if fx is None or el_id is None or (tgt is not None and tgt.find("p:txEl", NS) is not None) or (fx in ("fly", "wipe") and sub not in SUB_DIR):
            a["raw"] = k                                    # which effect of the original file it is: copied back as it was
            a["label"] = f"{cls} preset {pid}"
            if fx is None:
                a["fx"] = "other"
        out.append(a)
        k += 1
    return out


def _x(tag, attrs=None, *kids, text=None):
    pre, name = tag.split(":")
    node = etree.Element("{%s}%s" % (NS[pre], name), nsmap=NS)
    for k, v in (attrs or {}).items():
        node.set(k, str(v))
    for kid in kids:
        if kid is not None:
            node.append(kid)
    if text is not None:
        node.text = text
    return node


class _TimingWriter:
    def __init__(self):
        self.n = 2                                           # 1 is the root, 2 the main sequence

    def nid(self):
        self.n += 1
        return str(self.n)

    def tgt(self, sid):
        return _x("p:tgtEl", None, _x("p:spTgt", {"spid": sid}))

    def set_vis(self, sid, value, delay=0):
        return _x("p:set", None,
                  _x("p:cBhvr", None, _x("p:cTn", {"id": self.nid(), "dur": 1, "fill": "hold"}, _x("p:stCondLst", None, _x("p:cond", {"delay": delay}))),
                     self.tgt(sid), _x("p:attrNameLst", None, _x("p:attrName", None, text="style.visibility"))),
                  _x("p:to", None, _x("p:strVal", {"val": value})))

    def anim(self, sid, attr, v0, v1, ms, additive=False, hold=True, num0=False):
        ctn = {"id": self.nid(), "dur": ms}
        if hold:
            ctn["fill"] = "hold"
        val0 = _x("p:fltVal", {"val": v0}) if num0 else _x("p:strVal", {"val": v0})
        return _x("p:anim", {"calcmode": "lin", "valueType": "num"},
                  _x("p:cBhvr", {"additive": "base"} if additive else None, _x("p:cTn", ctn), self.tgt(sid),
                     _x("p:attrNameLst", None, _x("p:attrName", None, text=attr))),
                  _x("p:tavLst", None, _x("p:tav", {"tm": 0}, _x("p:val", None, val0)),
                     _x("p:tav", {"tm": 100000}, _x("p:val", None, _x("p:strVal", {"val": v1})))))

    def effect(self, sid, filt, ms, out=False, extra=None):
        ctn = {"id": self.nid(), "dur": ms}
        ctn.update(extra or {})
        return _x("p:animEffect", {"transition": "out" if out else "in", "filter": filt}, _x("p:cBhvr", None, _x("p:cTn", ctn), self.tgt(sid)))

    def behaviours(self, a, sid):
        fx, cls = a["fx"], a["cls"]
        ms = max(1, int(round(float(a.get("dur") or DEFAULT_DUR.get(fx, 0.5)) * 1000)))
        d = a.get("dir") or ("down" if fx in ("fly",) else "left")
        out = []
        if cls == "in":
            out.append(self.set_vis(sid, "visible"))
            if fx == "fade":
                out.append(self.effect(sid, "fade", ms))
            elif fx == "fly":
                x0 = {"left": "0-#ppt_w/2", "right": "1+#ppt_w/2"}.get(d, "#ppt_x")
                y0 = {"up": "0-#ppt_h/2", "down": "1+#ppt_h/2"}.get(d, "#ppt_y")
                out += [self.anim(sid, "ppt_x", x0, "#ppt_x", ms, additive=True), self.anim(sid, "ppt_y", y0, "#ppt_y", ms, additive=True)]
            elif fx == "wipe":
                out.append(self.effect(sid, f"wipe({d})", ms))
            elif fx == "zoom":
                out += [self.anim(sid, "ppt_w", "0", "#ppt_w", ms, num0=True), self.anim(sid, "ppt_h", "0", "#ppt_h", ms, num0=True), self.effect(sid, "fade", ms)]
            elif fx == "float":
                out += [self.effect(sid, "fade", ms), self.anim(sid, "ppt_x", "#ppt_x", "#ppt_x", ms), self.anim(sid, "ppt_y", "#ppt_y+.1", "#ppt_y", ms)]
        elif cls == "out":
            if fx == "fade":
                out.append(self.effect(sid, "fade", ms, out=True))
            elif fx == "fly":
                x1 = {"left": "0-ppt_w/2", "right": "1+ppt_w/2"}.get(d, "ppt_x")
                y1 = {"up": "0-ppt_h/2", "down": "1+ppt_h/2"}.get(d, "ppt_y")
                out += [self.anim(sid, "ppt_x", "ppt_x", x1, ms, additive=True, hold=False), self.anim(sid, "ppt_y", "ppt_y", y1, ms, additive=True, hold=False)]
            elif fx == "wipe":
                out.append(self.effect(sid, f"wipe({d})", ms, out=True))
            elif fx == "zoom":
                out += [self.anim(sid, "ppt_w", "ppt_w", "0", ms, hold=False), self.anim(sid, "ppt_h", "ppt_h", "0", ms, hold=False), self.effect(sid, "fade", ms, out=True)]
            elif fx == "float":
                out += [self.effect(sid, "fade", ms, out=True), self.anim(sid, "ppt_x", "ppt_x", "ppt_x", ms, hold=False), self.anim(sid, "ppt_y", "ppt_y", "ppt_y+.1", ms, hold=False)]
            out.append(self.set_vis(sid, "hidden", max(0, ms - 1)))
        else:
            if fx == "pulse":
                out.append(self.effect(sid, "fade", ms, out=True, extra={"tmFilter": "0, 0; .2, .5; .8, .5; 1, 0"}))
                out.append(_x("p:animScale", None, _x("p:cBhvr", None, _x("p:cTn", {"id": self.nid(), "dur": max(1, ms // 2), "autoRev": 1, "fill": "hold"}), self.tgt(sid)),
                              _x("p:by", {"x": 105000, "y": 105000})))
            elif fx == "grow":
                out.append(_x("p:animScale", None, _x("p:cBhvr", None, _x("p:cTn", {"id": self.nid(), "dur": ms, "fill": "hold"}), self.tgt(sid)),
                              _x("p:by", {"x": 150000, "y": 150000})))
            elif fx == "spin":
                out.append(_x("p:animRot", {"by": 21600000}, _x("p:cBhvr", None, _x("p:cTn", {"id": self.nid(), "dur": ms, "fill": "hold"}), self.tgt(sid),
                                                               _x("p:attrNameLst", None, _x("p:attrName", None, text="r")))))
        return out

    def renumber(self, node):
        for c in node.iter(P + "cTn"):
            c.set("id", self.nid())


def write_timing(sld, anims, id_to_sid, original=None):
    """Replace the slide's <p:timing> with one for `anims` (an empty list removes it)."""
    old = sld.find("p:timing", NS)
    raw_nodes = []
    if original is not None:
        main = original.find(".//p:cTn[@nodeType='mainSeq']", NS)
        if main is not None:
            raw_nodes = [c for c in main.iter(P + "cTn") if c.get("presetClass")]
    if old is not None:
        sld.remove(old)
    usable = []
    for a in anims or []:
        sid = id_to_sid.get(a.get("el"))
        if a.get("raw") is not None and a["raw"] < len(raw_nodes):
            usable.append((a, sid, raw_nodes[a["raw"]]))
        elif sid and (a.get("cls") or "in", a.get("fx")) in PRESET:
            usable.append((a, sid, None))
    if not usable:
        return 0
    w = _TimingWriter()
    main_kids = _x("p:childTnLst")
    click_kids = None                                        # the open click group's list of with/after groups
    inner_kids = None                                        # the open with/after group's list of effects
    offset = 0.0                                             # where the next "after" effect starts inside its click group
    group_end = 0.0
    for a, sid, raw_node in usable:
        on = a.get("on") or "click"
        if on == "click" or click_kids is None:
            click_kids = _x("p:childTnLst")
            conds = _x("p:stCondLst", None, _x("p:cond", {"delay": "indefinite"}))
            if on != "click":                                 # starts by itself when the slide appears
                conds.append(_x("p:cond", {"evt": "onBegin", "delay": 0}, _x("p:tn", {"val": 2})))
            main_kids.append(_x("p:par", None, _x("p:cTn", {"id": w.nid(), "fill": "hold"}, conds, click_kids)))
            inner_kids, offset, group_end = None, 0.0, 0.0
        if on == "after":
            offset = group_end
            inner_kids = None
        if inner_kids is None:
            inner_kids = _x("p:childTnLst")
            click_kids.append(_x("p:par", None, _x("p:cTn", {"id": w.nid(), "fill": "hold"},
                                                   _x("p:stCondLst", None, _x("p:cond", {"delay": int(round(offset * 1000))})), inner_kids)))
        delay = float(a.get("delay") or 0)
        dur = float(a.get("dur") or DEFAULT_DUR.get(a.get("fx"), 0.5))
        if raw_node is not None:
            node = copy.deepcopy(raw_node)
            node.set("nodeType", ON_BACK.get(on, "clickEffect"))
            w.renumber(node)
            if sid:
                for t in node.iter(P + "spTgt"):
                    t.set("spid", str(sid))
            inner_kids.append(_x("p:par", None, node))
        else:
            cls = a.get("cls") or "in"
            attrs = {"id": w.nid(), "presetID": PRESET[(cls, a["fx"])], "presetClass": CLS_BACK[cls],
                     "presetSubtype": DIR_SUB.get(a.get("dir") or ("down" if a["fx"] == "fly" else "left"), 0) if a["fx"] in ("fly", "wipe") else (16 if a["fx"] == "zoom" and cls == "in" else 32 if a["fx"] == "zoom" else 0),
                     "fill": "hold", "nodeType": ON_BACK.get(on, "clickEffect")}
            kids = _x("p:childTnLst")
            ctn = _x("p:cTn", attrs, _x("p:stCondLst", None, _x("p:cond", {"delay": int(round(delay * 1000))})), kids)
            for b in w.behaviours(a, sid):
                kids.append(b)
            inner_kids.append(_x("p:par", None, ctn))
        group_end = max(group_end, offset + delay + dur)
    seq = _x("p:seq", {"concurrent": 1, "nextAc": "seek"},
             _x("p:cTn", {"id": 2, "dur": "indefinite", "nodeType": "mainSeq"}, main_kids),
             _x("p:prevCondLst", None, _x("p:cond", {"evt": "onPrev", "delay": 0}, _x("p:tgtEl", None, _x("p:sldTgt")))),
             _x("p:nextCondLst", None, _x("p:cond", {"evt": "onNext", "delay": 0}, _x("p:tgtEl", None, _x("p:sldTgt")))))
    timing = _x("p:timing", None, _x("p:tnLst", None, _x("p:par", None, _x("p:cTn", {"id": 1, "dur": "indefinite", "restart": "never", "nodeType": "tmRoot"},
                                                                          _x("p:childTnLst", None, seq)))))
    # p:timing sits after clrMapOvr and transition, before extLst
    after = None
    for tag in ("p:transition", "p:clrMapOvr", "p:cSld"):
        after = sld.find(tag, NS)
        if after is not None:
            break
    if after is not None:
        after.addnext(timing)
    else:
        sld.append(timing)
    return len(usable)


# ------------------------------------------------------------------------------------------------ writing shapes
def _set_fill(spPr, color, before=("a:ln", "a:effectLst", "a:effectDag", "a:scene3d", "a:sp3d", "a:extLst")):
    """Put a solid fill (or none) on a shape-properties node, replacing whatever fill it had."""
    for tag in ("a:noFill", "a:solidFill", "a:gradFill", "a:blipFill", "a:pattFill", "a:grpFill"):
        for old in spPr.findall(tag, NS):
            spPr.remove(old)
    node = _solid(color) if color else _x("a:noFill")
    anchor = None
    for tag in before:
        anchor = spPr.find(tag, NS)
        if anchor is not None:
            break
    if anchor is not None:
        anchor.addprevious(node)
    else:
        spPr.append(node)


def _solid(color):
    col, alpha = D.rgb(color)
    clr = _x("a:srgbClr", {"val": "%02X%02X%02X" % tuple(int(round(v * 255)) for v in (col or (0, 0, 0)))})
    if alpha < 0.995:
        clr.append(_x("a:alpha", {"val": int(round(alpha * 100000))}))
    return _x("a:solidFill", None, clr)


def _set_line(spPr, stroke, sw, dash=None, head=None):
    ln = spPr.find("a:ln", NS)
    if ln is None:
        ln = _x("a:ln")
        anchor = None
        for tag in ("a:effectLst", "a:effectDag", "a:scene3d", "a:sp3d", "a:extLst"):
            anchor = spPr.find(tag, NS)
            if anchor is not None:
                break
        if anchor is not None:
            anchor.addprevious(ln)
        else:
            spPr.append(ln)
    for tag in ("a:noFill", "a:solidFill", "a:gradFill", "a:pattFill", "a:prstDash", "a:custDash"):
        for old in ln.findall(tag, NS):
            ln.remove(old)
    if stroke and float(sw or 0) > 0:
        ln.set("w", str(emu(sw)))
        ln.insert(0, _solid(stroke))
        if dash:
            ln.insert(1, _x("a:prstDash", {"val": "sysDot" if dash == "dot" else "dash"}))
    else:
        ln.insert(0, _x("a:noFill"))
    if head is not None:
        for tag in ("a:headEnd", "a:tailEnd"):
            for old in ln.findall(tag, NS):
                ln.remove(old)
        if head in ("start", "both"):
            ln.append(_x("a:headEnd", {"type": "triangle"}))
        if head in ("end", "both"):
            ln.append(_x("a:tailEnd", {"type": "triangle"}))


def _run_props(run, el):
    """An <a:rPr> saying everything about a run's look outright."""
    size = float(run.get("size") or el.get("size") or 18)
    attrs = {"lang": "en-GB", "sz": int(round(size * 100)), "b": 1 if (run["b"] if "b" in run else el.get("b")) else 0,
             "i": 1 if (run["i"] if "i" in run else el.get("i")) else 0}
    if (run["u"] if "u" in run else el.get("u")):
        attrs["u"] = "sng"
    if run.get("s"):
        attrs["strike"] = "sngStrike"
    if run.get("sup"):
        attrs["baseline"] = 30000
    elif run.get("sub"):
        attrs["baseline"] = -25000
    if el.get("ls"):
        attrs["spc"] = int(round(float(el["ls"]) * 100))
    rpr = _x("a:rPr", attrs)
    rpr.set("dirty", "0")
    rpr.append(_solid(run.get("color") or el.get("color") or "#000000"))
    if run.get("hl"):
        hl = _x("a:highlight")
        hl.append(_solid(run["hl"])[0])
        rpr.append(hl)
    font = run.get("font") or el.get("font")
    if font:
        rpr.append(_x("a:latin", {"typeface": font}))
        rpr.append(_x("a:cs", {"typeface": font}))
    return rpr


ALGN = {"left": "l", "center": "ctr", "right": "r", "justify": "just"}


def _write_text(tx, el, keep_ppr=True):
    """Rewrite a text body's paragraphs from the scene. Each paragraph keeps the properties its old self had
    (indents, bullets, spacing) unless the scene says otherwise; runs say their look outright."""
    old = tx.findall("a:p", NS)
    old_ppr = [copy.deepcopy(p.find("a:pPr", NS)) if p.find("a:pPr", NS) is not None else None for p in old]
    for p in old:
        tx.remove(p)
    paras = D.paras_of(el) or [{"r": []}]
    lh = float(el.get("lh") or 1.2)
    for k, para in enumerate(paras):
        p = _x("a:p")
        ppr = old_ppr[min(k, len(old_ppr) - 1)] if (old_ppr and keep_ppr) else None
        if ppr is None:
            ppr = _x("a:pPr")
        else:
            ppr = copy.deepcopy(ppr)
        align = para.get("align") or el.get("align") or "left"
        ppr.set("algn", ALGN.get(align, "l"))
        if para.get("lvl"):
            ppr.set("lvl", str(int(para["lvl"])))
        kind = para.get("list") if "list" in para else el.get("list")
        has_bu = any(ppr.find(t, NS) is not None for t in ("a:buNone", "a:buChar", "a:buAutoNum"))
        if kind in ("bullet", "number") and (not has_bu or ppr.find("a:buNone", NS) is not None):
            for t in ("a:buNone", "a:buChar", "a:buAutoNum"):
                for o in ppr.findall(t, NS):
                    ppr.remove(o)
            size = float(el.get("size") or 18)
            ppr.set("marL", str(emu(size * 1.35 * (int(para.get("lvl") or 0) + 1))))
            ppr.set("indent", str(-emu(size * 0.95)))
            if kind == "bullet":
                ppr.append(_x("a:buFont", {"typeface": "Arial"}))
                ppr.append(_x("a:buChar", {"char": "•"}))
            else:
                ppr.append(_x("a:buFont", {"typeface": "+mj-lt"}))
                ppr.append(_x("a:buAutoNum", {"type": "arabicPeriod"}))
        elif kind in ("", "none") and has_bu and ppr.find("a:buNone", NS) is None:
            for t in ("a:buChar", "a:buAutoNum", "a:buFont"):
                for o in ppr.findall(t, NS):
                    ppr.remove(o)
            ppr.append(_x("a:buNone"))
        if ppr.find("a:lnSpc", NS) is None and abs(lh - 1.2) > 0.02 and not keep_ppr:
            ppr.insert(0, _x("a:lnSpc", None, _x("a:spcPct", {"val": int(round(lh / 1.2 * 100000))})))
        p.append(ppr)
        for run in para.get("r", []):
            pieces = str(run.get("t", "")).split("\v")
            for j, piece in enumerate(pieces):
                if j:
                    p.append(_x("a:br", None, _run_props(run, el)))
                if piece:
                    p.append(_x("a:r", None, _run_props(run, el), _x("a:t", None, text=piece)))
        tx.append(p)


def _txbody(el, tag="p:txBody"):
    pad = D.pad_of(el)
    bp = {"wrap": "square" if el.get("wrap", True) is not False else "none", "lIns": emu(pad[3]), "tIns": emu(pad[0]), "rIns": emu(pad[1]), "bIns": emu(pad[2]),
          "anchor": {"middle": "ctr", "bottom": "b"}.get(el.get("valign"), "t"), "rtlCol": "0"}
    body = _x("a:bodyPr", bp)
    if el.get("t") == "text" and el.get("auto") != "none":
        body.append(_x("a:spAutoFit"))
    else:
        body.append(_x("a:noAutofit"))
    tx = _x(tag, None, body, _x("a:lstStyle"))
    _write_text(tx, el, keep_ppr=False)
    return tx


def _line_xfrm(el):
    """off, ext and flips for a line kept as (length, turn about its middle)."""
    length, rot = float(el.get("w") or 0), math.radians(float(el.get("rot") or 0))
    cx, cy = float(el.get("x") or 0) + length / 2, float(el.get("y") or 0) + float(el.get("h") or 0) / 2
    dx, dy = math.cos(rot) * length / 2, math.sin(rot) * length / 2
    x1, y1, x2, y2 = cx - dx, cy - dy, cx + dx, cy + dy
    return min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1), x2 < x1 - 1e-6, y2 < y1 - 1e-6


def _set_xfrm(node, el, g=None, create_in=None):
    """Write the element's place, size and turn into the shape's a:xfrm (child space when it sits in a group)."""
    tag = local(node)
    holder = node.find("p:spPr", NS) if tag != "graphicFrame" else node
    xf = holder.find("a:xfrm", NS) if tag != "graphicFrame" else node.find("p:xfrm", NS)
    if xf is None:
        xf = _x("a:xfrm", None, _x("a:off", {"x": 0, "y": 0}), _x("a:ext", {"cx": 0, "cy": 0}))
        holder.insert(0, xf)
    is_line = el.get("shape") in ("line", "arrow", "divider") and el.get("t") == "shape"
    if is_line:
        x, y, w, h, fh, fv = _line_xfrm(el)
        rot = 0.0
        xf.set("flipH", "1") if fh else xf.attrib.pop("flipH", None)
        xf.set("flipV", "1") if fv else xf.attrib.pop("flipV", None)
    else:
        x, y, w, h, rot = float(el.get("x") or 0), float(el.get("y") or 0), float(el.get("w") or 0), float(el.get("h") or 0), float(el.get("rot") or 0)
    ex, ey, ew, eh = emu(x), emu(y), emu(w), emu(h)
    if g:
        sx, sy, tx, ty = g
        ex, ey = int(round((ex - tx) / (sx or 1))), int(round((ey - ty) / (sy or 1)))
        ew, eh = int(round(ew / (sx or 1))), int(round(eh / (sy or 1)))
    off, ext = xf.find("a:off", NS), xf.find("a:ext", NS)
    if off is None:
        off = _x("a:off")
        xf.insert(0, off)
    if ext is None:
        ext = _x("a:ext")
        xf.append(ext)
    off.set("x", str(ex))
    off.set("y", str(ey))
    ext.set("cx", str(max(0, ew)))
    ext.set("cy", str(max(0, eh)))
    if abs(rot) > 0.005:
        xf.set("rot", str(int(round((rot % 360) * 60000))))
    else:
        xf.attrib.pop("rot", None)


PRST_BACK = {"rect": "rect", "ellipse": "ellipse", "triangle": "triangle", "diamond": "diamond", "star": "star5", "hexagon": "hexagon",
             "chevron": "chevron", "blockarrow": "rightArrow", "callout": "wedgeRoundRectCallout", "pill": "roundRect"}


def _geom(el):
    kind = el.get("shape") or "rect"
    if kind in ("path", "icon") and el.get("d"):
        vb = el.get("vb") or [el.get("w") or 1, el.get("h") or 1]
        k = 1000.0                                           # path units: thousandths of the box's own units
        path = _x("a:path", {"w": int(round(vb[0] * k)), "h": int(round(vb[1] * k))})
        for seg in D.parse_path(el["d"]):
            if seg[0] == "M":
                path.append(_x("a:moveTo", None, _x("a:pt", {"x": int(round(seg[1] * k)), "y": int(round(seg[2] * k))})))
            elif seg[0] == "L":
                path.append(_x("a:lnTo", None, _x("a:pt", {"x": int(round(seg[1] * k)), "y": int(round(seg[2] * k))})))
            elif seg[0] == "C":
                path.append(_x("a:cubicBezTo", None, *[_x("a:pt", {"x": int(round(seg[i] * k)), "y": int(round(seg[i + 1] * k))}) for i in (1, 3, 5)]))
            elif seg[0] == "Z":
                path.append(_x("a:close"))
        return _x("a:custGeom", None, _x("a:avLst"), _x("a:gdLst"), _x("a:ahLst"), _x("a:cxnLst"),
                  _x("a:rect", {"l": "0", "t": "0", "r": "r", "b": "b"}), _x("a:pathLst", None, path))
    prst = PRST_BACK.get(kind, "rect")
    av = _x("a:avLst")
    w, h = float(el.get("w") or 0), float(el.get("h") or 0)
    if kind == "pill":
        av.append(_x("a:gd", {"name": "adj", "fmla": "val 50000"}))
    elif kind == "rect" and float(el.get("radius") or 0) > 0.05 and min(w, h) > 0:
        prst = "roundRect"
        av.append(_x("a:gd", {"name": "adj", "fmla": f"val {int(round(min(0.5, float(el['radius']) / min(w, h)) * 100000))}"}))
    return _x("a:prstGeom", {"prst": prst}, av)


class Exporter:
    def __init__(self, prs, base_scene, assets_dir):
        self.prs, self.assets = prs, Path(assets_dir)
        self.base = {}                                       # (base slide index, shape id) -> the element as it was read
        self.base_pages = {}
        for pg in (base_scene or {}).get("pages", []):
            if pg.get("src"):
                self.base_pages[pg["src"]["i"]] = pg
                for e in pg.get("els", []):
                    if e.get("src"):
                        self.base[(pg["src"]["i"], e["src"]["sid"])] = e
        self.stats = {"moved": 0, "restyled": 0, "retyped": 0, "added": 0, "deleted": 0, "timings": 0}

    def next_id(self, tree):
        ids = [int(n.get("id") or 0) for n in tree.iter(P + "cNvPr")]
        return max(ids or [1]) + 1

    def image_rid(self, slide, asset):
        f = self.assets / str(asset)
        if not f.is_file():
            return None
        _, rid = slide.part.get_or_add_image_part(str(f))
        return rid

    # ---- a new shape for an element that did not come from the file
    def create(self, slide, el):
        tree = slide.shapes._spTree
        sid = self.next_id(tree)
        name = el.get("name") or el.get("id") or f"Shape {sid}"
        t = el.get("t")
        is_line = el.get("shape") in ("line", "arrow", "divider") and t == "shape"
        if t == "image":
            rid = self.image_rid(slide, el.get("asset"))
            if rid is None:
                return None
            blipfill = _x("p:blipFill", None, _x("a:blip", {R + "embed": rid}))
            crop = el.get("crop")
            if crop and any(abs(float(c)) > 0.0005 for c in crop):
                blipfill.append(_x("a:srcRect", {k: int(round(float(v) * 100000)) for k, v in zip(("l", "t", "r", "b"), crop)}))
            blipfill.append(_x("a:stretch", None, _x("a:fillRect")))
            geo = _x("a:prstGeom", {"prst": "ellipse" if el.get("shape") == "ellipse" else "roundRect" if el.get("radius") else "rect"}, _x("a:avLst"))
            if el.get("radius") and el.get("shape") != "ellipse":
                m = min(float(el.get("w") or 1), float(el.get("h") or 1)) or 1
                geo[0].append(_x("a:gd", {"name": "adj", "fmla": f"val {int(round(min(0.5, float(el['radius']) / m) * 100000))}"}))
            spPr = _x("p:spPr", None, _x("a:xfrm", None, _x("a:off", {"x": 0, "y": 0}), _x("a:ext", {"cx": 0, "cy": 0})), geo)
            node = _x("p:pic", None, _x("p:nvPicPr", None, _x("p:cNvPr", {"id": sid, "name": name}), _x("p:cNvPicPr", None, _x("a:picLocks", {"noChangeAspect": "1"})), _x("p:nvPr")),
                      blipfill, spPr)
            if el.get("stroke"):
                _set_line(spPr, el["stroke"], el.get("sw") or 1)
        elif t == "table":
            cols, rows = el.get("cols") or [], el.get("rows") or []
            gf = slide.shapes.add_table(max(1, len(rows)), max(1, len(cols)), Emu(emu(el["x"])), Emu(emu(el["y"])), Emu(emu(el["w"])), Emu(emu(el["h"])))
            for ri, row in enumerate(el.get("cells") or []):
                for ci, cell in enumerate(row):
                    if ri < len(gf.table.rows) and ci < len(gf.table.columns) and cell:
                        gf.table.cell(ri, ci).text = str(cell.get("text") or "")
            gf.name = name
            self.stats["added"] += 1
            return gf._element
        elif is_line:
            spPr = _x("p:spPr", None, _x("a:xfrm", None, _x("a:off", {"x": 0, "y": 0}), _x("a:ext", {"cx": 0, "cy": 0})),
                      _x("a:prstGeom", {"prst": "line"}, _x("a:avLst")))
            _set_line(spPr, el.get("stroke") or el.get("fill") or "#000000", el.get("sw") or 1.5, el.get("dash"),
                      (el.get("head") or "end") if el.get("shape") == "arrow" or el.get("head") else "none")
            node = _x("p:cxnSp", None, _x("p:nvCxnSpPr", None, _x("p:cNvPr", {"id": sid, "name": name}), _x("p:cNvCxnSpPr"), _x("p:nvPr")), spPr)
        else:
            spPr = _x("p:spPr", None, _x("a:xfrm", None, _x("a:off", {"x": 0, "y": 0}), _x("a:ext", {"cx": 0, "cy": 0})), _geom(el))
            _set_fill(spPr, el.get("fill"))
            _set_line(spPr, el.get("stroke"), el.get("sw") if el.get("sw") is not None else (1 if el.get("stroke") else 0), el.get("dash"))
            node = _x("p:sp", None, _x("p:nvSpPr", None, _x("p:cNvPr", {"id": sid, "name": name}), _x("p:cNvSpPr", {"txBox": "1"} if t == "text" else None), _x("p:nvPr")),
                      spPr, _txbody(el))
        _set_xfrm(node, el)
        tree.append(node)
        self.stats["added"] += 1
        return node

    # ---- only what changed, on a shape that came from the file
    def patch(self, slide, node, el, base):
        tag = local(node)
        g = (el.get("src") or {}).get("g")
        changed = lambda *keys: any(el.get(k) != base.get(k) for k in keys)
        if changed("x", "y", "w", "h", "rot"):
            if tag == "grpSp":
                pass
            else:
                _set_xfrm(node, el, g)
                self.stats["moved"] += 1
        cnv = node.find(".//p:cNvPr", NS)
        if changed("hide") and cnv is not None:
            cnv.set("hidden", "1") if el.get("hide") else cnv.attrib.pop("hidden", None)
        if changed("name") and cnv is not None and el.get("name"):
            cnv.set("name", str(el["name"]))
        spPr = node.find("p:spPr", NS)
        if tag in ("sp", "pic", "cxnSp") and spPr is not None:
            is_line = (el.get("src") or {}).get("line")
            if changed("fill") and tag == "sp" and not is_line:
                _set_fill(spPr, el.get("fill"))
                self.stats["restyled"] += 1
            if changed("stroke", "sw", "dash", "head"):
                _set_line(spPr, el.get("stroke"), el.get("sw") if el.get("sw") is not None else 1, el.get("dash"),
                          (el.get("head") or "none") if changed("head") else None)
                self.stats["restyled"] += 1
            if changed("radius", "shape") and tag == "sp" and not is_line and not el.get("prst"):
                old = spPr.find("a:prstGeom", NS)
                if old is None:
                    old = spPr.find("a:custGeom", NS)
                new = _geom(el)
                if old is not None:
                    spPr.replace(old, new)
                else:
                    spPr.insert(1 if spPr.find("a:xfrm", NS) is not None else 0, new)
        if tag == "pic":
            if changed("asset") and el.get("asset"):
                rid = self.image_rid(slide, el["asset"])
                blip = first(node, "p:blipFill", "a:blip")
                if rid and blip is not None:
                    blip.set(R + "embed", rid)
                    self.stats["restyled"] += 1
            if changed("crop"):
                bf = node.find("p:blipFill", NS)
                for o in bf.findall("a:srcRect", NS):
                    bf.remove(o)
                crop = el.get("crop")
                if crop and any(abs(float(c)) > 0.0005 for c in crop):
                    blip = bf.find("a:blip", NS)
                    blip.addnext(_x("a:srcRect", {k: int(round(float(v) * 100000)) for k, v in zip(("l", "t", "r", "b"), crop)}))
        if tag == "sp":
            text_keys = ("paras", "text", "font", "size", "color", "b", "i", "u", "align", "list", "ls")
            if changed(*text_keys):
                tx = node.find("p:txBody", NS)
                if tx is None:
                    tx = _txbody(el)
                    node.append(tx)
                else:
                    _write_text(tx, el)
                self.stats["retyped"] += 1
            if changed("valign", "pad", "wrap"):
                bp = first(node, "p:txBody", "a:bodyPr")
                if bp is not None:
                    if changed("valign"):
                        bp.set("anchor", {"middle": "ctr", "bottom": "b"}.get(el.get("valign"), "t"))
                    if changed("pad"):
                        pad = D.pad_of(el)
                        for k, v in zip(("tIns", "rIns", "bIns", "lIns"), pad):
                            bp.set(k, str(emu(v)))
                    if changed("wrap"):
                        bp.set("wrap", "square" if el.get("wrap", True) is not False else "none")
        if tag == "graphicFrame" and el.get("t") == "table" and changed("cells"):
            tcs = [[tc for tc in tr.findall("a:tc", NS)] for tr in node.findall(".//a:tbl/a:tr", NS)]
            for ri, row in enumerate(el.get("cells") or []):
                for ci, cell in enumerate(row):
                    old = ((base.get("cells") or [])[ri][ci] if ri < len(base.get("cells") or []) and ci < len(base["cells"][ri]) else None) or {}
                    if cell and not cell.get("skip") and cell.get("text") != old.get("text") and ri < len(tcs) and ci < len(tcs[ri]):
                        self.cell_text(tcs[ri][ci], str(cell.get("text") or ""))
            self.stats["retyped"] += 1

    @staticmethod
    def cell_text(tc, text):
        tx = tc.find("a:txBody", NS)
        if tx is None:
            tx = _x("a:txBody", None, _x("a:bodyPr"), _x("a:lstStyle"))
            tc.insert(0, tx)
        paras = tx.findall("a:p", NS)
        rpr = None
        for p in paras:
            r = p.find("a:r/a:rPr", NS)
            if r is not None:
                rpr = r
                break
        ppr = paras[0].find("a:pPr", NS) if paras else None
        for p in paras:
            tx.remove(p)
        for line in text.split("\n"):
            p = _x("a:p")
            if ppr is not None:
                p.append(copy.deepcopy(ppr))
            r = _x("a:r")
            r.append(copy.deepcopy(rpr) if rpr is not None else _x("a:rPr", {"lang": "en-GB"}))
            r.append(_x("a:t", None, text=line))
            p.append(r)
            tx.append(p)

    # ---- one page
    def apply(self, slide, pg, base_i):
        tree = slide.shapes._spTree
        nodes = {}
        for n in tree.iter():
            if isinstance(n.tag, str) and local(n) in ("sp", "pic", "cxnSp", "graphicFrame", "grpSp"):
                cnv = n.find(".//p:cNvPr", NS)
                if cnv is not None and local(n) != "grpSp":
                    nodes[int(cnv.get("id") or 0)] = n
        base_pg = self.base_pages.get(base_i) if base_i is not None else None
        seen, id_to_sid, order = set(), {}, []
        for el in pg.get("els") or []:
            if el.get("layer") == "master":
                continue
            src = el.get("src")
            node = nodes.get(src["sid"]) if src and base_i is not None and src.get("s") == base_i else None
            if node is not None and src["sid"] not in seen:
                base = self.base.get((base_i, src["sid"]))
                if base is not None:
                    self.patch(slide, node, el, base)
                seen.add(src["sid"])
                id_to_sid[el["id"]] = src["sid"]
            else:
                node = self.create(slide, el)
                if node is None:
                    continue
                id_to_sid[el["id"]] = int(node.find(".//p:cNvPr", NS).get("id"))
            order.append(node)
        if base_pg is not None:
            for e in base_pg.get("els", []):
                if e.get("src") and e["src"]["sid"] not in seen:
                    node = nodes.get(e["src"]["sid"])
                    if node is not None and node.getparent() is not None:
                        parent = node.getparent()
                        parent.remove(node)
                        self.stats["deleted"] += 1
                        while parent is not None and local(parent) == "grpSp" and not any(local(c) in ("sp", "pic", "cxnSp", "grpSp", "graphicFrame") for c in parent):
                            up = parent.getparent()
                            up.remove(parent)                 # a group left with nothing in it
                            parent = up
        # stacking order: the top-level nodes in the scene's order (a group goes where its first member is)
        tops, seen_top = [], set()
        for n in order:
            top = n
            while top.getparent() is not None and top.getparent() is not tree:
                top = top.getparent()
            if top.getparent() is tree and id(top) not in seen_top:
                seen_top.add(id(top))
                tops.append(top)
        current = [c for c in tree if isinstance(c.tag, str) and local(c) in ("sp", "pic", "cxnSp", "graphicFrame", "grpSp") and id(c) in seen_top]
        if [id(c) for c in current] != [id(c) for c in tops]:
            for n in tops:
                tree.remove(n)
            anchor = tree.find("p:extLst", NS)
            for n in tops:
                if anchor is not None:
                    anchor.addprevious(n)
                else:
                    tree.append(n)
        # background
        if base_pg is None or (pg.get("bg") or None) != (base_pg.get("bg") or None):
            if pg.get("bg"):
                csld = slide._element.find("p:cSld", NS)
                bg = csld.find("p:bg", NS)
                if bg is not None:
                    csld.remove(bg)
                csld.insert(0, _x("p:bg", None, _x("p:bgPr", None, _solid(pg["bg"]), _x("a:effectLst"))))
        # animations
        new_anims = pg.get("anims") or []
        if base_pg is None or new_anims != (base_pg.get("anims") or []):
            orig = copy.deepcopy(slide._element.find("p:timing", NS))
            self.stats["timings"] += write_timing(slide._element, new_anims, id_to_sid, orig)
        if pg.get("hidden"):
            slide._element.set("show", "0")
        elif slide._element.get("show") is not None:
            slide._element.attrib.pop("show")

    def duplicate(self, src_slide):
        new = self.prs.slides.add_slide(src_slide.slide_layout)
        tree = new.shapes._spTree
        for n in list(tree):
            if isinstance(n.tag, str) and local(n) in ("sp", "pic", "cxnSp", "graphicFrame", "grpSp"):
                tree.remove(n)
        remap = {}
        for rid, rel in src_slide.part.rels.items():
            if rel.reltype in (RT_LAYOUT, RT_NOTES):
                continue
            try:
                if rel.is_external:
                    remap[rid] = new.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
                else:
                    remap[rid] = new.part.relate_to(rel.target_part, rel.reltype)
            except Exception:
                pass
        for n in src_slide.shapes._spTree:
            if isinstance(n.tag, str) and local(n) in ("sp", "pic", "cxnSp", "graphicFrame", "grpSp"):
                tree.append(copy.deepcopy(n))
        for extra in ("p:bg",):
            node = first(src_slide._element, "p:cSld", extra)
            if node is not None:
                csld = new._element.find("p:cSld", NS)
                old = csld.find(extra, NS)
                if old is not None:
                    csld.remove(old)
                csld.insert(0, copy.deepcopy(node))
        timing = src_slide._element.find("p:timing", NS)
        if timing is not None:
            new._element.append(copy.deepcopy(timing))
        for n in new._element.iter():
            if not isinstance(n.tag, str):
                continue
            for k, v in list(n.attrib.items()):
                if k.startswith(R) and v in remap:
                    n.set(k, remap[v])
        return new


def blank_layout(prs):
    for lay in prs.slide_layouts:
        if lay.name.lower() == "blank":
            return lay
    best = min(prs.slide_layouts, key=lambda l: len(list(l.placeholders)))
    return best


def export_pptx(scene, state_dir, out_path):
    """Write the scene as a .pptx: the original file with only the scene's changes put into it."""
    t0 = time.perf_counter()
    sd = Path(state_dir)
    base_file = sd / "base.pptx"
    try:
        base_scene = json.loads((sd / "base_scene.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        base_scene = {"pages": []}
    prs = Presentation(str(base_file)) if base_file.exists() else Presentation()
    ex = Exporter(prs, base_scene if base_file.exists() else {"pages": []}, sd / "assets")
    pages = scene.get("pages") or []
    if pages:
        w, h = emu(pages[0]["w"]), emu(pages[0]["h"])
        if abs(int(prs.slide_width) - w) > 20 or abs(int(prs.slide_height) - h) > 20:
            prs.slide_width, prs.slide_height = Emu(w), Emu(h)
    originals = list(prs.slides) if base_file.exists() else []
    if not base_file.exists():
        for _ in range(len(prs.slides._sldIdLst)):
            _drop_slide(prs, 0)
    used, result = set(), []
    for pg in pages:                                         # every slide first (a copy is taken before its original changes)
        i = (pg.get("src") or {}).get("i")
        if i is not None and i < len(originals):
            if i in used:
                slide = ex.duplicate(originals[i])
            else:
                slide = originals[i]
                used.add(i)
        else:
            i = None
            slide = prs.slides.add_slide(blank_layout(prs))
            for n in list(slide.shapes._spTree):
                if isinstance(n.tag, str) and local(n) in ("sp", "pic", "cxnSp", "graphicFrame", "grpSp"):
                    slide.shapes._spTree.remove(n)
        result.append((slide, pg, i))
    for slide, pg, i in result:
        ex.apply(slide, pg, i)
    result = [r[0] for r in result]
    # order and removals in the slide list
    lst = prs.slides._sldIdLst
    by_id = {int(s.get("id")): s for s in lst}
    keep = [by_id[int(s.slide_id)] for s in result]
    for sld_id in list(lst):
        if not any(sld_id is k for k in keep):
            rid = sld_id.get(R + "id")
            lst.remove(sld_id)
            try:
                prs.part.drop_rel(rid)
            except Exception:
                pass
    for k in keep:
        lst.remove(k)
    for k in keep:
        lst.append(k)
    tmp = str(out_path) + ".studio-tmp"
    prs.save(tmp)
    Path(tmp).replace(out_path)
    return {"pages": len(pages), "ms": round((time.perf_counter() - t0) * 1000), **ex.stats}


def _drop_slide(prs, index):
    lst = prs.slides._sldIdLst
    sld = lst[index]
    rid = sld.get(R + "id")
    lst.remove(sld)
    try:
        prs.part.drop_rel(rid)
    except Exception:
        pass


def import_pptx(path, state_dir, fonts):
    """Copy the file in as the base and read every slide. Returns the scene (also kept as base_scene.json)."""
    sd = Path(state_dir)
    sd.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(str(path), str(sd / "base.pptx"))
    prs = Presentation(str(sd / "base.pptx"))
    imp = Importer(prs, sd / "assets", fonts)
    pages = [imp.slide(s, i) for i, s in enumerate(prs.slides)]
    scene = {"v": 1, "kind": "pptx", "unit": "pt", "pages": pages}
    (sd / "base_scene.json").write_text(json.dumps(scene), encoding="utf-8")
    return scene


def new_pptx(state_dir, w, h):
    """An empty deck of the given slide size as the base for a new presentation."""
    sd = Path(state_dir)
    sd.mkdir(parents=True, exist_ok=True)
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(emu(w)), Emu(emu(h))
    for _ in range(len(prs.slides._sldIdLst)):
        _drop_slide(prs, 0)
    prs.save(str(sd / "base.pptx"))
    (sd / "base_scene.json").write_text(json.dumps({"v": 1, "kind": "pptx", "unit": "pt", "pages": []}), encoding="utf-8")
