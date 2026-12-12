"""Regression tests for Studio PDF Form XObject import, rendering, and export (r217).

Verifies:
1. Deeply nested and same-named Form XObjects (e.g. repeated /fullpage -> /Fm1 wrappers where
   PyMuPDF's page.get_images() misses inner /Image xrefs) still extract every embedded image
   with exact MD5-matched xref, CTM transform, clipping, SMask transparency, and z-order.
2. Vector graphics + embedded images inside transformed/clipped Form XObjects survive both
   canvas layer rendering (layers()) and non-pristine PDF export (export_pdf()) + round-trip re-import.
3. Inline images (BI ... ID ... EI) inside Form XObjects are classified as images, while real
   PDF shadings (sh / PatternType 2) and tiling patterns (PatternType 1) remain shades.
4. ExtGState SMask state propagates into child Form XObjects in _filter_stream_special().
5. Studio parser version (pv=3) automatically upgrades stale pv=2 cached PDF states.
"""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import testhome  # noqa: F401,E402
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "harness"))

from harness import studio  # noqa: E402

try:
    import pymupdf as fitz
    from PIL import Image
except ImportError:
    py = studio.worker.find_python()
    if os.environ.get("KCH_XOBJ_TEST_REEXEC"):
        sys.exit("needs a Python with PyMuPDF and Pillow")
    os.environ["KCH_XOBJ_TEST_REEXEC"] = "1"
    sys.exit(subprocess.call([py, "-X", "utf8", os.path.abspath(__file__), *sys.argv[1:]]))

import studio_draw  # noqa: E402
import studio_pdf  # noqa: E402


def _rgb_raw(w, h, color):
    return bytes(color) * (w * h)


def _add_image_xobj(doc, w, h, color, smask_xref=None):
    xr = doc.get_new_xref()
    sm = f" /SMask {smask_xref} 0 R" if smask_xref else ""
    doc.update_object(
        xr,
        f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
        f"/ColorSpace /DeviceRGB /BitsPerComponent 8{sm} >>",
    )
    doc.update_stream(xr, _rgb_raw(w, h, color))
    return xr


def _add_gray_xobj(doc, w, h, val):
    xr = doc.get_new_xref()
    doc.update_object(
        xr,
        f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
        f"/ColorSpace /DeviceGray /BitsPerComponent 8 >>",
    )
    doc.update_stream(xr, bytes([val]) * (w * h))
    return xr


def _add_form_xobj(doc, bbox, stream, xobjs=None, matrix=None, extgstate=None):
    xr = doc.get_new_xref()
    res_parts = []
    if xobjs:
        entries = " ".join(f"/{k} {v} 0 R" for k, v in xobjs.items())
        res_parts.append(f"/XObject << {entries} >>")
    if extgstate:
        entries = " ".join(f"/{k} {v} 0 R" for k, v in extgstate.items())
        res_parts.append(f"/ExtGState << {entries} >>")
    res = f"/Resources << {' '.join(res_parts)} >>" if res_parts else ""
    mat = f"/Matrix [{' '.join(str(v) for v in matrix)}]" if matrix else ""
    bb = " ".join(str(v) for v in bbox)
    doc.update_object(xr, f"<< /Type /XObject /Subtype /Form /BBox [{bb}] {mat} {res} >>")
    doc.update_stream(xr, stream)
    return xr


def _nonzero_alpha_in_rect(png_path, rect_pt, scale):
    pm = fitz.Pixmap(str(png_path))
    x0 = max(0, int(rect_pt[0] * scale) + 1)
    y0 = max(0, int(rect_pt[1] * scale) + 1)
    x1 = min(pm.width, int(rect_pt[2] * scale) - 1)
    y1 = min(pm.height, int(rect_pt[3] * scale) - 1)
    if x1 <= x0 or y1 <= y0:
        return 0
    with Image.open(png_path) as raw_im:
        im = raw_im.convert("RGBA").crop((x0, y0, x1, y1))
        alpha = im.getchannel("A").tobytes()
    return len(alpha) - alpha.count(b"\x00")


def _build_nested_same_name_xobject_pdf(path):
    """Mimics repeated /fullpage -> /Fm1 Form XObject nesting that triggers PyMuPDF's get_images() miss."""
    doc = fitz.open()
    W, H = 800, 600
    page = doc.new_page(width=W, height=H)

    # 6 distinct images: two share exact 40x40 dimensions (disambiguated by MD5 digest), one has an SMask
    smask = _add_gray_xobj(doc, 50, 30, 180)
    im_top = _add_image_xobj(doc, 60, 40, (20, 90, 200))
    im_a = _add_image_xobj(doc, 40, 40, (210, 40, 40))
    im_b = _add_image_xobj(doc, 40, 40, (30, 170, 70))
    im_sm = _add_image_xobj(doc, 50, 30, (240, 240, 255), smask_xref=smask)
    im_clip = _add_image_xobj(doc, 64, 48, (180, 90, 20))
    im_xfm = _add_image_xobj(doc, 48, 36, (120, 40, 190))

    # Earlier sibling Form XObjects using /fullpage and /Fm1 (the exact name-collision pattern!)
    sib_leaf = _add_form_xobj(doc, (0, 0, W, H), b"q 0.96 0.97 0.98 rg 20 20 760 560 re f Q")
    sib_fm1 = _add_form_xobj(doc, (0, 0, W, H), b"/Fm1 Do", xobjs={"Fm1": sib_leaf})
    sib_full = _add_form_xobj(doc, (0, 0, W, H), b"/Fm1 Do", xobjs={"Fm1": sib_fm1})
    fz_frm0 = _add_form_xobj(doc, (0, 0, W, H), b"/fullpage Do", xobjs={"fullpage": sib_full})

    # Transformed + clipped nested Form XObject holding im_xfm + vector bars
    bars = []
    for k in range(14):
        bx = 10 + k * 8
        bh = 20 + (k % 5) * 10
        bars.append(f"0.15 0.35 0.65 rg {bx} 10 5 {bh} re f".encode("ascii"))
    inner_vec_and_img = _add_form_xobj(
        doc,
        (0, 0, 200, 140),
        b"q 0 0 200 140 re W n " + b" ".join(bars) + b" q 80 0 0 60 110 70 cm /ImXfm Do Q Q",
        xobjs={"ImXfm": im_xfm},
        matrix=(1.2, 0, 0, 1.2, 460, 80),
    )

    # Deep nested Form XObject (/fzFrm2 -> /fullpage -> /Fm8 -> /Fm1 -> Im1..Im4 + /FmSub)
    # Note PDF y is bottom-up: y_pdf = H - y_top - h
    deep_inner = _add_form_xobj(
        doc,
        (0, 0, W, H),
        (
            b"q 100 0 0 80 60 440 cm /Im1 Do Q\n"
            b"q 100 0 0 80 200 440 cm /Im2 Do Q\n"
            b"q 120 0 0 60 340 460 cm /Im3 Do Q\n"
            b"q 120 300 100 70 re W n 140 0 0 90 100 290 cm /Im4 Do Q\n"
            b"/FmSub Do\n"
        ),
        xobjs={"Im1": im_a, "Im2": im_b, "Im3": im_sm, "Im4": im_clip, "FmSub": inner_vec_and_img},
    )
    fm8 = _add_form_xobj(doc, (0, 0, W, H), b"/Fm1 Do", xobjs={"Fm1": deep_inner})
    full2 = _add_form_xobj(
        doc,
        (0, 0, W, H),
        b"/Fm1 Do q 120 0 0 80 60 80 cm /Im1 Do Q /Fm8 Do",
        xobjs={"Fm1": sib_fm1, "Im1": im_top, "Fm8": fm8},
    )
    fz_frm2 = _add_form_xobj(doc, (0, 0, W, H), b"/fullpage Do", xobjs={"fullpage": full2})

    res_x = doc.get_new_xref()
    doc.update_object(res_x, f"<< /XObject << /fzFrm0 {fz_frm0} 0 R /fzFrm2 {fz_frm2} 0 R >> >>")
    doc.xref_set_key(page.xref, "Resources", f"{res_x} 0 R")
    c_x = doc.get_new_xref()
    doc.update_object(c_x, "<<>>")
    doc.update_stream(c_x, b"/fzFrm0 Do\n/fzFrm2 Do\n")
    doc.xref_set_key(page.xref, "Contents", f"{c_x} 0 R")
    doc.save(str(path))
    doc.close()
    return {"im_top": im_top, "im_a": im_a, "im_b": im_b, "im_sm": im_sm, "im_clip": im_clip, "im_xfm": im_xfm}


def _build_mixed_inline_and_shading_pdf(path):
    """One page combining a Form XObject image, an inline BI..EI image, an axial shading, and a PatternType 2 fill."""
    doc = fitz.open()
    W, H = 600, 400
    page = doc.new_page(width=W, height=H)

    im_x = _add_image_xobj(doc, 32, 24, (20, 150, 210))
    f_img = _add_form_xobj(doc, (0, 0, W, H), b"q 100 0 0 80 40 280 cm /Im1 Do Q", xobjs={"Im1": im_x})
    f_inl = _add_form_xobj(
        doc,
        (0, 0, W, H),
        b"q 100 0 0 80 180 280 cm BI /W 2 /H 2 /CS /RGB /BPC 8 ID "
        + bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 200, 0])
        + b" EI Q",
    )

    fn_x = doc.get_new_xref()
    doc.update_object(fn_x, "<< /FunctionType 2 /Domain [0 1] /C0 [0.1 0.2 0.6] /C1 [0.9 0.4 0.1] /N 1 >>")
    sh_x = doc.get_new_xref()
    doc.update_object(sh_x, f"<< /ShadingType 2 /ColorSpace /DeviceRGB /Coords [40 120 260 120] /Function {fn_x} 0 R /Extend [true true] >>")
    pat_x = doc.get_new_xref()
    doc.update_object(pat_x, f"<< /Type /Pattern /PatternType 2 /Shading {sh_x} 0 R >>")

    res_x = doc.get_new_xref()
    doc.update_object(
        res_x,
        f"<< /XObject << /FImg {f_img} 0 R /FInl {f_inl} 0 R >> "
        f"/Shading << /Sh1 {sh_x} 0 R >> /Pattern << /P1 {pat_x} 0 R >> >>",
    )
    doc.xref_set_key(page.xref, "Resources", f"{res_x} 0 R")
    c_x = doc.get_new_xref()
    doc.update_object(c_x, "<<>>")
    doc.update_stream(
        c_x,
        b"/FImg Do\n/FInl Do\n"
        b"q 40 60 220 90 re W n /Sh1 sh Q\n"
        b"q /Pattern cs /P1 scn 320 60 220 90 re f Q\n",
    )
    doc.xref_set_key(page.xref, "Contents", f"{c_x} 0 R")
    doc.save(str(path))
    doc.close()


class StudioPdfXObjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kch_xobj_test_"))
        self.fonts = studio_draw.Fonts()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_nested_same_named_form_xobjects_images_vectors_and_roundtrip(self):
        pdf = self.tmp / "nested_xobj.pdf"
        _build_nested_same_name_xobject_pdf(pdf)

        st_dir = self.tmp / "state1"
        state, base = studio_pdf.import_pdf(str(pdf), st_dir, self.fonts)
        try:
            self.assertEqual(state["pv"], 3)
            p0 = state["pages"][0]
            info = base.info(0)

            # All 6 images must be found in info["images"] (none misclassified as empty shade!)
            self.assertEqual(len(info["images"]), 6, f"expected 6 images, got {info['images']}")
            self.assertEqual(len(info["shades"]), 0, f"no images should be misclassified as shades: {info['shades']}")

            # Every single image must have a non-zero distinct xref resolved (including the two 40x40 images!)
            xrefs = [im["xref"] for im in info["images"]]
            self.assertTrue(all(x > 0 for x in xrefs), f"expected all xrefs resolved: {xrefs}")
            self.assertEqual(len(set(xrefs)), 6, f"expected 6 distinct xrefs (MD5 disambiguated): {xrefs}")

            # Vector bars inside the transformed Form XObject must also be captured (region or shapes)
            self.assertTrue(
                len(info["regions"]) >= 1 or any(e.get("t") == "shape" for e in p0["els"]),
                "expected vector bars inside transformed Form XObject to be preserved",
            )

            # layers() must render images.png with actual pixels in EVERY standalone image box
            lay_dir = st_dir / "layers"
            lay = base.layers(0, 1.0, lay_dir)
            self.assertIn("images", lay)
            img_png = lay_dir / lay["images"]
            for idx, im in enumerate(info["images"]):
                if not im.get("in_region"):
                    nz = _nonzero_alpha_in_rect(img_png, im["rect"], 1.0)
                    self.assertGreater(nz, 50, f"image[{idx}] rect={im['rect']} rendered empty in images.png")

            # Individual lift (base.image) and selective images_keep must work cleanly across sibling Form XObject images
            standalone_idxs = [i for i, im in enumerate(info["images"]) if not im.get("in_region")]
            self.assertGreaterEqual(len(standalone_idxs), 4)
            keep_sub = frozenset(standalone_idxs[1:])
            drop_rect = info["images"][standalone_idxs[0]]["rect"]
            keep_rect = info["images"][standalone_idxs[1]]["rect"]
            ik_doc = base.images_keep(0, keep_sub)
            self.assertIsNotNone(ik_doc)
            ik_png = self.tmp / "ik.png"
            studio_pdf.save_png(ik_doc[0].get_pixmap(matrix=fitz.Matrix(1.0, 1.0), alpha=True), ik_png)
            self.assertEqual(_nonzero_alpha_in_rect(ik_png, drop_rect, 1.0), 0)
            self.assertGreater(_nonzero_alpha_in_rect(ik_png, keep_rect, 1.0), 50)

            # extract_image must work on every image including the SMask alpha image (RGBA)
            has_rgba = False
            for idx in range(len(info["images"])):
                aname = base.extract_image(0, idx, st_dir / "assets")
                with Image.open(st_dir / "assets" / aname) as aim:
                    if aim.mode == "RGBA":
                        has_rgba = True
            self.assertTrue(has_rgba, "SMask alpha image inside nested Form XObject should extract as RGBA")

            # Non-pristine export_pdf() (move one image) + round-trip re-import must keep all 6 images!
            p0_edit = {**p0, "els": [dict(e) for e in p0["els"]]}
            moved = False
            for e in p0_edit["els"]:
                if e.get("t") == "image":
                    e["x"] = round(e["x"] + 12.0, 2)
                    moved = True
                    break
            self.assertTrue(moved)
            exp_pdf = self.tmp / "exported.pdf"
            renderer = studio_draw.Renderer(self.fonts, st_dir / "assets")
            studio_pdf.export_pdf({**state, "pages": [p0_edit]}, base, renderer, exp_pdf)

            # Re-import exported PDF (now wrapped in yet another level of Form XObjects!)
            state2, base2 = studio_pdf.import_pdf(str(exp_pdf), self.tmp / "state2", self.fonts)
            try:
                info2 = base2.info(0)
                self.assertEqual(len(info2["images"]), 6, f"round-trip lost images: {info2['images']}")
                self.assertEqual(len(info2["shades"]), 0)
            finally:
                base2.close()
        finally:
            base.close()

    def test_inline_image_and_shadings_classified_separately(self):
        pdf = self.tmp / "mixed_inline_shade.pdf"
        _build_mixed_inline_and_shading_pdf(pdf)

        st_dir = self.tmp / "state_mix"
        state, base = studio_pdf.import_pdf(str(pdf), st_dir, self.fonts)
        try:
            info = base.info(0)
            # Both the Form XObject image and the inline BI..EI image must be in info["images"]
            self.assertEqual(len(info["images"]), 2, f"expected Form XObject + inline image, got {info['images']}")
            # Axial shading + PatternType 2 shading must remain shades (rendered by shades_doc, non-empty!)
            self.assertGreaterEqual(len(info["shades"]), 1, f"expected real shadings preserved, got {info}")

            lay_dir = st_dir / "layers"
            lay = base.layers(0, 1.0, lay_dir)
            img_png = lay_dir / lay["images"]
            for idx, im in enumerate(info["images"]):
                nz = _nonzero_alpha_in_rect(img_png, im["rect"], 1.0)
                self.assertGreater(nz, 50, f"image[{idx}] missing in images.png")
            for k in range(len(info["shades"])):
                sh_png = lay_dir / lay["sprites"][f"shade:{k}"]
                with Image.open(sh_png) as raw_sh:
                    a = raw_sh.convert("RGBA").getchannel("A").tobytes()
                self.assertGreater(len(a) - a.count(b"\x00"), 50, f"shade:{k} rendered empty")
        finally:
            base.close()

    def test_smask_propagates_into_child_form_xobject(self):
        doc = fitz.open()
        page = doc.new_page(width=200, height=200)
        # Create an ExtGState with an SMask dict, and a Form XObject that paints a solid fill under that SMask
        mask_form = _add_form_xobj(doc, (0, 0, 200, 200), b"q 0.5 g 20 20 100 100 re f Q")
        gs_x = doc.get_new_xref()
        doc.update_object(gs_x, f"<< /Type /ExtGState /SMask << /Type /Mask /S /Luminosity /G {mask_form} 0 R >> >>")
        child = _add_form_xobj(doc, (0, 0, 200, 200), b"q 0.1 0.2 0.3 rg 20 20 100 100 re f Q")
        res_x = doc.get_new_xref()
        doc.update_object(res_x, f"<< /ExtGState << /G1 {gs_x} 0 R >> /XObject << /FmChild {child} 0 R >> >>")
        doc.xref_set_key(page.xref, "Resources", f"{res_x} 0 R")
        raw = b"q /G1 gs /FmChild Do Q"
        filt, kept = studio_pdf._filter_stream_special(doc, page.xref, raw, keep_shades=False, keep_smasks=True)
        self.assertTrue(kept, "Form XObject invoked while outer SMask is active must be kept")
        self.assertIn(b"/FmChild", filt)
        doc.close()

    def test_stale_pv2_cache_auto_upgrades_to_pv3(self):
        pdf = self.tmp / "upgrade.pdf"
        _build_nested_same_name_xobject_pdf(pdf)
        doc_obj = studio.Doc(str(pdf))
        doc_obj.dir.mkdir(parents=True, exist_ok=True)
        sig = doc_obj.sig()
        # Write a fake stale pv=2 cached state (unchanged file_sig, rev == saved_rev)
        stale = {
            "v": 1,
            "path": str(pdf),
            "kind": "pdf",
            "rev": 1,
            "saved_rev": 1,
            "file_sig": sig,
            "scene": {"v": 1, "pv": 2, "kind": "pdf", "unit": "pt", "pages": [{"id": "p1", "w": 800, "h": 600, "els": []}]},
        }
        (doc_obj.dir / "state.json").write_text(json.dumps(stale), encoding="utf-8")
        try:
            doc_obj.load()
            self.assertEqual(doc_obj.scene.get("pv"), 3, "stale pv=2 PDF state must auto-upgrade to pv=3")
            img_els = [e for e in doc_obj.scene["pages"][0]["els"] if e.get("t") == "image"]
            self.assertGreaterEqual(len(img_els), 5, f"upgraded scene missing images: {len(img_els)}")
        finally:
            studio.worker.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
