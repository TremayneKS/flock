"""Studio worker: the one process that reads and writes PDF and PowerPoint files for the Studio (harness/studio.py).

The app itself is standard library only, so everything that needs PyMuPDF or python-pptx lives here and runs in a
Python that has them (studio.worker_python() finds one). It stays running: opened files and the pieces lifted out of
them are kept in memory, which is what makes a save after one small edit take tens of milliseconds.

Protocol: one JSON object per line on stdin ({"id", "op", ...}), one per line back ({"id", "ok", ...} or
{"id", "error"}). Nothing else is ever written to stdout."""
import json
import os
import sys
import time
import traceback
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

PROTO = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", newline="\n")
sys.stdout = sys.stderr                        # a stray print from a library must never break the protocol

import pymupdf as fitz                         # noqa: E402

import studio_draw as D                        # noqa: E402
import studio_pdf as PDF                       # noqa: E402

try:
    fitz.TOOLS.mupdf_display_errors(False)
    fitz.TOOLS.mupdf_display_warnings(False)
except Exception:
    pass

FONTS = None
BASES = {}                                     # state dir -> PdfBase
_PPTX = None


def fonts(cache_dir=None):
    global FONTS
    if FONTS is None:
        FONTS = D.Fonts(str(Path(cache_dir) / "fonts.json") if cache_dir else None)
    return FONTS


def pptx():
    global _PPTX
    if _PPTX is None:
        import studio_pptx
        _PPTX = studio_pptx
    return _PPTX


def base_of(state):
    key = str(state)
    b = BASES.get(key)
    if b is None:
        b = BASES[key] = PDF.PdfBase(state, fonts())
        while len(BASES) > 6:
            old = next(iter(BASES))
            if old == key:
                break
            BASES.pop(old).close()
    return b


def drop_base(state):
    b = BASES.pop(str(state), None)
    if b is not None:
        b.close()


def renderer(state):
    return D.Renderer(fonts(), str(Path(state) / "assets"))


def kind_of(path):
    return "pptx" if str(path).lower().endswith(".pptx") else "pdf"


def fix_heights(scene):
    """Text boxes that grow with their text get the height their text needs (as the canvas would give them)."""
    for pg in scene.get("pages") or []:
        for el in pg.get("els") or []:
            if el.get("t") == "text" and el.get("auto", "height") == "height" and not PDF.raw(el) and D.paras_of(el) and float(el.get("w") or 0) > 1:
                try:
                    need = D.Layout(el, fonts()).height
                except Exception:
                    continue
                if need > float(el.get("h") or 0) + 0.5:
                    el["h"] = round(need, 2)


def pdf_scene_for_pptx(scene, state):
    """A scene read from a PDF, made of things PowerPoint has: lifted text becomes text boxes, lifted pictures their
    own pixels, a vector region a sharp picture of itself."""
    base = base_of(state)
    rend = renderer(state)
    out = {"v": 1, "kind": "pptx", "unit": "pt", "pages": []}
    assets = Path(state) / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    for pi, pg in enumerate(scene.get("pages") or []):
        if pg.get("lazy") and pg.get("src") and base.doc is not None:
            els, bg = base.take_apart(pg["src"]["i"], len(base.doc))
            pg = {**pg, "els": els, "lazy": False, **({"bg": bg} if bg else {})}
        new = {"id": pg.get("id") or f"s{pi + 1}", "w": pg["w"], "h": pg["h"], "bg": pg.get("bg") or "#ffffff", "els": [], "anims": pg.get("anims") or []}
        for el in pg.get("els") or []:
            if el.get("hide"):
                continue
            e = {k: v for k, v in el.items() if k not in ("src", "reflow", "dir", "label")}
            src = el.get("src") or {}
            if PDF.raw(el):
                if el["t"] == "text":
                    e["wrap"] = False if len(D.paras_of(el)) == 1 and "\n" not in D.plain_text(el) and float(el["h"]) < float(el.get("size") or 12) * 1.8 else True
                    e["pad"], e["auto"] = 0, "none"
                    e["w"] = round(float(el["w"]) * 1.03 + 2, 2)
                elif el["t"] == "image":
                    e["asset"] = base.extract_image(src["p"], src["i"], assets)
                else:
                    r = fitz.Rect(src["bbox"])
                    s = min(4.0, 2200.0 / max(r.width, r.height, 1))
                    src_doc = base.piece(src)
                    data = src_doc[0].get_pixmap(matrix=fitz.Matrix(s, s), clip=r, alpha=True).tobytes("png")
                    import hashlib
                    name = hashlib.sha1(data).hexdigest()[:16] + ".png"
                    (assets / name).write_bytes(data)
                    e = {"id": el["id"], "t": "image", "x": el["x"], "y": el["y"], "w": el["w"], "h": el["h"], "asset": name}
                    if el.get("rot"):
                        e["rot"] = el["rot"]
            new["els"].append(e)
        out["pages"].append(new)
    return out


# ------------------------------------------------------------------------------------------------ operations
def op_ping(a):
    import pymupdf
    info = {"pymupdf": pymupdf.__version__, "python": sys.version.split()[0]}
    try:
        import pptx as _p
        info["pptx"] = _p.__version__
    except Exception as e:
        info["pptx"] = None
        info["pptx_error"] = str(e)
    return info


def op_fonts(a):
    f = fonts(a.get("cache"))
    return {"families": f.families()}


def op_font_file(a):
    f = fonts(a.get("cache"))
    fam = f.family(a.get("family") or "Arial")
    path, fb, fi = f.file(fam, bool(a.get("b")), bool(a.get("i")))
    return {"family": fam, "path": path, "fake_bold": fb, "fake_italic": fi}


def op_open(a):
    """Read a file into a scene. Its copy and everything made from it live in the state folder."""
    state, path = a["state"], a["path"]
    fonts(a.get("cache"))
    kind = kind_of(path)
    t0 = time.perf_counter()
    if kind == "pptx":
        scene = pptx().import_pptx(path, state, fonts())
    else:
        drop_base(state)
        scene, base = PDF.import_pdf(path, state, fonts())
        BASES[str(state)] = base
    return {"scene": scene, "ms": round((time.perf_counter() - t0) * 1000)}


def op_pdf_page(a):
    base = base_of(a["state"])
    els, bg = base.take_apart(int(a["i"]), len(base.doc))
    return {"els": els, "bg": bg}


def op_layers(a):
    base = base_of(a["state"])
    i = int(a["i"])
    if base.info(i) is None:
        base.take_apart(i, len(base.doc))
    info = base.info(i)
    long_side = max(info["w"], info["h"])
    want = float(a.get("px") or 1700)
    scale = max(0.25, min(4.0, want / long_side))
    name = f"p{i}@{int(round(scale * 1000))}"
    res = base.layers(i, scale, Path(a["state"]) / "render" / name)
    res["dir"] = f"render/{name}"
    return res


def op_image_asset(a):
    base = base_of(a["state"])
    return {"asset": base.extract_image(int(a["p"]), int(a["i"]), Path(a["state"]) / "assets")}


def op_new(a):
    """The base for a document made in the Studio (nothing for a PDF: it is drawn whole from the scene)."""
    state = Path(a["state"])
    state.mkdir(parents=True, exist_ok=True)
    (state / "assets").mkdir(exist_ok=True)
    if a.get("kind") == "pptx":
        pptx().new_pptx(state, float(a["w"]), float(a["h"]))
    return {"ok": True}


def op_export(a):
    """Write the scene to a file: "pdf", "pptx" or "png" (one page)."""
    state, scene, out = a["state"], a["scene"], a["out"]
    fmt = a.get("format") or kind_of(out)
    kind = scene.get("kind") or "pdf"
    fonts(a.get("cache"))
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    if fmt == "pptx":
        if kind == "pptx":
            return pptx().export_pptx(scene, state, out)
        tmp_state = Path(state) / "to-pptx"
        tmp_state.mkdir(exist_ok=True)
        conv = pdf_scene_for_pptx(scene, state)
        import shutil
        shutil.rmtree(tmp_state / "assets", ignore_errors=True)
        shutil.copytree(Path(state) / "assets", tmp_state / "assets")
        for f in ("base.pptx", "base_scene.json"):
            try:
                (tmp_state / f).unlink()
            except OSError:
                pass
        pptx().new_pptx(tmp_state, conv["pages"][0]["w"] if conv["pages"] else 960, conv["pages"][0]["h"] if conv["pages"] else 540)
        return pptx().export_pptx(conv, tmp_state, out)
    base = base_of(state) if kind == "pdf" else None
    if base is not None and base.doc is None:
        base = None
    rend = renderer(state)
    if fmt == "png":
        pages = scene.get("pages") or []
        i = max(0, min(len(pages) - 1, int(a.get("page") or 0)))
        pg = pages[i]
        scale = float(a.get("scale") or 0) or min(4.0, float(a.get("px") or 1600) / max(pg["w"], pg["h"]))
        data = PDF.render_png(pg, base, rend, scale)
        tmp = str(out) + ".studio-tmp"
        Path(tmp).write_bytes(data)
        Path(tmp).replace(out)
        return {"pages": 1, "px": [round(pg["w"] * scale), round(pg["h"] * scale)]}
    return PDF.export_pdf(scene, base, rend, out)


def op_measure(a):
    """The height each text element's words need at its width: {"heights": {id: points}}."""
    f = fonts(a.get("cache"))
    out = {}
    for el in a.get("els") or []:
        try:
            out[el.get("id")] = round(D.Layout(el, f).height, 2)
        except Exception:
            pass
    return {"heights": out}


def op_close(a):
    drop_base(a["state"])
    return {"ok": True}


OPS = {"ping": op_ping, "fonts": op_fonts, "font_file": op_font_file, "open": op_open, "pdf_page": op_pdf_page, "layers": op_layers,
       "image_asset": op_image_asset, "new": op_new, "export": op_export, "measure": op_measure, "close": op_close}


def main():
    for raw in sys.stdin.buffer:
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            continue
        rid = msg.get("id")
        try:
            fn = OPS.get(msg.get("op"))
            if fn is None:
                raise ValueError(f"unknown op {msg.get('op')!r}")
            res = fn(msg)
            out = {"id": rid, "ok": True, **(res or {})}
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            out = {"id": rid, "error": f"{e.__class__.__name__}: {e}"}
        PROTO.write(json.dumps(out, ensure_ascii=False, default=str) + "\n")
        PROTO.flush()


if __name__ == "__main__":
    main()
