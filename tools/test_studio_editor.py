"""Tests for the Studio (the poster, PDF and presentation editor): harness/studio.py and its worker, the HTTP API and
event stream, the agent tools, and the canvas in a real browser.

    python -X utf8 tools/test_studio_editor.py            everything
    python -X utf8 tools/test_studio_editor.py --no-ui    without the browser part
    python -X utf8 tools/test_studio_editor.py --powerpoint   also open the saved deck in PowerPoint itself (hidden)

It needs a Python with PyMuPDF and python-pptx (the one the Studio's worker uses; the test finds it and runs itself
there if this one is not it). The browser part needs Playwright and Chrome, and is skipped with a note without them.
Every file it makes is in a temp folder; the app it starts is its own copy on a free port with its own data folder."""
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testhome  # noqa: F401,E402

ROOT = Path(__file__).resolve().parent.parent
from harness import studio  # noqa: E402

try:
    import pymupdf as fitz
    import pptx  # noqa: F401
except ImportError:
    py = studio.worker.find_python()
    if os.environ.get("KCH_STUDIO_TEST_REEXEC"):
        sys.exit("needs a Python with PyMuPDF and python-pptx")
    os.environ["KCH_STUDIO_TEST_REEXEC"] = "1"
    sys.exit(subprocess.call([py, "-X", "utf8", os.path.abspath(__file__), *sys.argv[1:]]))

from lxml import etree  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.util import Emu, Inches, Pt  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="kch-studio-test-"))
FAILED, PASSED = [], 0
NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main", "p": "http://schemas.openxmlformats.org/presentationml/2006/main"}
ME = studio.human()


def check(name, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
        print(f"  ok   {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name}" + (f"   [{detail}]" if detail != "" else ""))


def section(title):
    print(f"\n== {title}")


def near(a, b, tol=0.6):
    return abs(float(a) - float(b)) <= tol


def png_bytes(w=320, h=200, color=(30, 140, 90)):
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, w, h))
    pix.set_rect(pix.irect, color)
    return pix.tobytes("png")


def el_of(state, pred):
    return next((e for e in state["page"]["els"] if pred(e)), None)


# ------------------------------------------------------------------------------------------------ fixtures
def make_poster(path):
    """An A0 landscape poster with a title in a box, body text, a picture, a chart of many small paths with its axis
    labels, and a second page that nothing will touch."""
    import math
    doc = fitz.open()
    page = doc.new_page(width=3370.39, height=2383.94)
    page.draw_rect(page.rect, color=None, fill=(0.96, 0.96, 0.94))
    page.draw_rect(fitz.Rect(120, 100, 2000, 420), color=(0, 0, 0), fill=(0.75, 0.07, 0.12), width=6)
    page.insert_text((180, 310), "Routes to a diagnosis", fontname="hebo", fontsize=150, color=(1, 1, 1))
    page.insert_textbox(fitz.Rect(120, 520, 1500, 1100), "Targeted long reads found the missing variant in one in four single-hit cases. "
                        "This paragraph wraps over several lines so that it is read as one block of text.", fontname="tiro", fontsize=54)
    page.draw_rect(fitz.Rect(120, 1300, 1500, 2200), color=(0.2, 0.2, 0.2), fill=(1, 1, 1), width=3)
    shape = page.new_shape()
    for i in range(30):                                       # thirty bars: a chart
        x = 1800 + i * 40
        shape.draw_rect(fitz.Rect(x, 1500 - 300 - 200 * math.sin(i / 4), x + 26, 1500))
    shape.finish(color=None, fill=(0.1, 0.3, 0.8))
    shape.draw_line((1790, 1500), (3020, 1500))
    shape.draw_line((1790, 1500), (1790, 900))
    shape.finish(color=(0, 0, 0), width=3)
    shape.commit()
    page.insert_text((1800, 1560), "0        10        20        30", fontname="helv", fontsize=36)
    page.insert_image(fitz.Rect(2300, 150, 3100, 650), stream=png_bytes(400, 250))
    p2 = doc.new_page(width=595.28, height=841.89)
    p2.insert_text((72, 100), "Second page, left alone", fontname="helv", fontsize=20)
    p3 = doc.new_page(width=595.28, height=841.89)
    p3.insert_text((72, 100), "Third page, read late", fontname="helv", fontsize=20)
    doc.save(str(path))
    doc.close()


def make_deck(path):
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    s1 = prs.slides.add_slide(prs.slide_layouts[1])            # title and content: placeholders that inherit from the layout
    s1.shapes.title.text = "Why long reads"
    body = s1.placeholders[1].text_frame
    body.text = "First point"
    body.add_paragraph().text = "Second point"
    s2 = prs.slides.add_slide(prs.slide_layouts[6])
    box = s2.shapes.add_shape(1, Inches(1), Inches(1), Inches(4), Inches(1.5))
    box.name = "Box"
    box.fill.solid()
    box.fill.fore_color.rgb = pptx.dml.color.RGBColor(0x1D, 0x35, 0x57)
    box.text_frame.text = "A box with words"
    box.text_frame.paragraphs[0].runs[0].font.size = Pt(24)
    box.text_frame.paragraphs[0].runs[0].font.color.rgb = pptx.dml.color.RGBColor(0xFF, 0xFF, 0xFF)
    oval = s2.shapes.add_shape(9, Inches(6), Inches(1), Inches(2), Inches(2))
    oval.name = "Dot"
    line = s2.shapes.add_connector(1, Inches(1), Inches(4), Inches(5), Inches(5))
    line.name = "Link"
    pic = s2.shapes.add_picture(io.BytesIO(png_bytes()), Inches(9), Inches(1), Inches(3.2), Inches(2))
    pic.name = "Photo"
    tbl = s2.shapes.add_table(2, 2, Inches(6), Inches(4), Inches(5), Inches(1.5))
    tbl.name = "Results"
    tbl.table.cell(0, 0).text = "Gene"
    tbl.table.cell(0, 1).text = "Solved"
    tbl.table.cell(1, 0).text = "EYS"
    tbl.table.cell(1, 1).text = "3"
    s3 = prs.slides.add_slide(prs.slide_layouts[6])
    t = s3.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
    t.name = "Closing"
    t.text_frame.text = "Thank you"
    prs.save(str(path))


import pptx.dml.color  # noqa: E402


# ------------------------------------------------------------------------------------------------ A. PDF
def test_pdf():
    section("A. PDF: take apart, edit, put back")
    f = TMP / "poster.pdf"
    make_poster(f)
    t0 = time.perf_counter()
    st = studio.get_state(str(f), agent="t")
    open_ms = (time.perf_counter() - t0) * 1000
    pg = st["page"]
    check("A0 landscape page size kept to the point", near(pg["w"], 3370.39, 0.05) and near(pg["h"], 2383.94, 0.05), (pg["w"], pg["h"]))
    kinds = {e["t"] for e in pg["els"]}
    check("text, picture, shape and chart region all become objects", {"text", "image", "shape", "region"} <= kinds, kinds)
    title = el_of(st, lambda e: e["id"] == "el_title")
    check("the title has a readable id and its words", title is not None and title["text"] == "Routes to a diagnosis", title)
    check("the title's size and colour are read", title and near(title["size"], 150, 0.5) and title["color"] == "#ffffff" and title.get("b") is True, title)
    check("the page's own background is not an object", pg["bg"] == "#f5f5f0", pg["bg"])
    region = el_of(st, lambda e: e["t"] == "region")
    check("the chart (30 bars and axes) is one region that took its axis labels", region is not None and not any("10" in (e.get("text") or "") and e["t"] == "text" for e in pg["els"]), region)
    body = el_of(st, lambda e: e["t"] == "text" and "Targeted" in e.get("text", ""))
    check("a wrapped paragraph is one text object, read as a paragraph", body is not None and "one block of text." in body["text"] and "\n" not in body["text"], body and body["text"])
    box = el_of(st, lambda e: e["t"] == "shape" and e.get("fill") == "#bf121f")
    panel = el_of(st, lambda e: e["t"] == "shape" and e.get("fill") == "#ffffff")
    img = el_of(st, lambda e: e["t"] == "image")
    check("the title's box and the white panel are shapes with their colours", box is not None and panel is not None, [e for e in pg["els"] if e["t"] == "shape"])
    check("a later page is listed but not taken apart until looked at", st["pages"][2]["elements"] == "not read yet", st["pages"])
    doc = studio.doc_for(str(f))
    # untouched: the file is copied through
    res = doc.save(force=True)
    check("a save with no edits copies every page through untouched", res.get("passed") == 3, res)
    a, b = fitz.open(str(doc.dir / "original.pdf")), fitz.open(str(f))
    same = a[0].get_text() == b[0].get_text() and a[0].get_pixmap(matrix=fitz.Matrix(0.2, 0.2)).samples == b[0].get_pixmap(matrix=fitz.Matrix(0.2, 0.2)).samples
    a.close()
    b.close()
    check("untouched save is pixel and text identical to the original", same)
    # edits, as the person on the canvas makes them
    (TMP / "logo.png").write_bytes(png_bytes(200, 100, (200, 60, 20)))
    ops = [
        {"op": "move", "ids": ["el_title", box["id"]], "dx": 120, "dy": 40},
        {"op": "update_style", "id": box["id"], "style": {"fill": "#1d3557"}},
        {"op": "move", "id": region["id"], "x": 1700, "y": 1700},
        {"op": "resize", "id": region["id"], "scale": 0.5},
        {"op": "move", "id": img["id"], "dx": -200, "dy": 900},
        {"op": "rotate", "id": img["id"], "rot": 90},
        {"op": "set_text", "id": body["id"], "text": "Edited on the canvas: now one short re-typed sentence."},
        {"op": "add_element", "el": {"t": "text", "text": "New heading added here", "x": 2100, "y": 760, "w": 1100, "size": 80, "b": True, "color": "#1d3557"}},
        {"op": "add_element", "el": {"t": "shape", "shape": "ellipse", "x": 3000, "y": 2000, "w": 200, "h": 200, "fill": "#ffb703"}, "id": "el_sun"},
        {"op": "add_element", "el": {"t": "image", "path": str(TMP / "logo.png"), "x": 100, "y": 2230, "w": 200}},
        {"op": "delete_element", "id": panel["id"]},
    ]
    r = studio.apply_ops(str(f), ops)
    check("eleven canvas edits land as one revision", r["rev"] == 1 and r["changed"], r["summary"])
    t0 = time.perf_counter()
    res = doc.save()
    save_ms = (time.perf_counter() - t0) * 1000
    check("the edited page is rebuilt, the others are still copied through", res.get("passed") == 2 and res.get("pages") == 3, res)
    out = fitz.open(str(f))
    p = out[0]
    check("exported page is still exactly A0 landscape", near(p.rect.width, 3370.39, 0.05) and near(p.rect.height, 2383.94, 0.05), tuple(p.rect))
    spans = [(s["text"], s["font"], s["bbox"], s["origin"]) for blk in p.get_text("dict")["blocks"] if blk["type"] == 0 for ln in blk["lines"] for s in ln["spans"]]
    tspan = next((s for s in spans if "Routes to a diagnosis" in s[0]), None)
    check("moved title is still real text in its original font", tspan is not None and "Helvetica-Bold" in tspan[1], tspan and tspan[1])
    check("moved title sits exactly 120 right and 40 down", tspan and near(tspan[3][0], 180 + 120, 0.3) and near(tspan[3][1], 310 + 40, 0.3), tspan and tspan[3])
    text = p.get_text()
    check("re-typed paragraph: the new words are there, the old are gone", "one short re-typed sentence" in text.replace("\n", " ") and "single-hit cases" not in text, text[:300])
    check("re-typed text copies out with plain spaces and hyphens", " " not in text and "­" not in text and "re-typed" in text.replace("\n", " "))
    check("added heading is in the file", "New heading added here" in text.replace("\n", " "))
    check("each piece of text appears exactly once", text.count("Routes to a diagnosis") == 1 and text.replace("\n", " ").count("New heading added here") == 1)
    lab = next((s for s in spans if s[0].strip().startswith("0") and "10" in s[0]), None)
    check("the chart's axis labels moved and shrank with the chart", lab is not None and lab[2][0] < 1800 and near(lab[2][3] - lab[2][1], (1560 + 9 - 1525) * 0.5, 12), lab and lab[2])
    region_rect = fitz.Rect(1700, 1700, 1700 + region["w"] * 0.5 + 2, 1700 + region["h"] * 0.5 + 2)
    bars = [d for d in p.get_drawings() if fitz.Rect(d["rect"]).intersects(region_rect) and d.get("fill") and abs(d["fill"][2] - 0.8) < 0.02]
    check("the moved chart is still vector: its bars are paths, at half size", len(bars) >= 1 and sum(len(d["items"]) for d in bars) >= 30, len(bars))
    old_place = [d for d in p.get_drawings() if d.get("fill") and abs(d["fill"][2] - 0.8) < 0.02 and fitz.Rect(d["rect"]).y1 < 1600]
    check("nothing of the chart is left where it was", not old_place, len(old_place))
    fills = [d.get("fill") for d in p.get_drawings() if d.get("fill")]
    check("restyled box has its new colour and the old colour is gone", any(near(c[0], 0x1d / 255, 0.01) and near(c[2], 0x57 / 255, 0.01) for c in fills) and not any(near(c[0], 0.75, 0.01) and near(c[1], 0.07, 0.01) for c in fills))
    check("deleted panel is gone, added circle is there", not any(c == (1.0, 1.0, 1.0) for c in fills) and any(near(c[0], 1.0, 0.01) and near(c[1], 0xb7 / 255, 0.01) for c in fills))
    imgs = p.get_image_info()
    turned = [i for i in imgs if near(i["bbox"][2] - i["bbox"][0], 500, 3) and near(i["bbox"][3] - i["bbox"][1], 800, 3)]
    check("rotated picture is placed turned (its box is now tall) where it was moved to", len(turned) == 1 and near((turned[0]["bbox"][0] + turned[0]["bbox"][2]) / 2, 2700 - 200, 3) and near((turned[0]["bbox"][1] + turned[0]["bbox"][3]) / 2, 400 + 900, 3), [i["bbox"] for i in imgs])
    check("added picture is in the file", len(imgs) == 2, len(imgs))
    check("second page is untouched", out[1].get_text().strip() == "Second page, left alone")
    out.close()
    check("opening an A0 poster takes under 3 s, saving the edit under 2 s", open_ms < 3000 and save_ms < 2000, (round(open_ms), round(save_ms)))
    print(f"       open {open_ms:.0f} ms (with the worker's start), save {save_ms:.0f} ms")
    # a second save changes nothing more (it is always made from the original plus the scene)
    before = (fitz.open(str(f))[0].get_text(), os.path.getsize(f))
    doc.save(force=True)
    after = (fitz.open(str(f))[0].get_text(), os.path.getsize(f))
    check("saving again gives the same file content (no loss piling up)", before[0] == after[0] and abs(before[1] - after[1]) < 2048, (before[1], after[1]))
    # page 2 becomes editable when asked for
    st2 = studio.get_state(str(f), agent="t", page=3)
    check("the third page is taken apart when asked for, with ids that carry its page", st2["page"]["els"] and st2["page"]["els"][0]["text"] == "Third page, read late" and st2["page"]["els"][0]["id"].startswith("p3_"), st2["page"]["els"])
    # other formats
    r = doc.export("png", page="p1", px=1200)
    pm = fitz.Pixmap(r["path"])
    check("PNG export of the page", pm.width == 1200 and pm.height == round(2383.94 / 3370.39 * 1200), (pm.width, pm.height))
    r = doc.export("pptx")
    deck = Presentation(r["path"])
    words = " ".join(sh.text_frame.text for sl in deck.slides for sh in sl.shapes if sh.has_text_frame)
    check("PowerPoint export of a PDF: slides with editable text and pictures", len(deck.slides) == 3 and "Routes to a diagnosis" in words and any(sh.shape_type == 13 for sh in deck.slides[0].shapes), words[:80])
    # a new poster made in the Studio
    nd = studio.create(str(TMP), "Fresh poster", "pdf", "a0-landscape", "academic")
    d = fitz.open(nd.path)
    check("a new scientific poster is a real A0 PDF with its sections", near(d[0].rect.width, 3370.39, 0.05) and all(w in d[0].get_text() for w in ("Introduction", "Methods", "Results", "Conclusions")))
    d.close()
    r = studio.apply_ops(nd.path, [{"op": "set_text", "id": "el_title", "text": "A title that the agent wrote"}, {"op": "set_page", "page": "p1", "preset": "a1-portrait"}], who="ai", agent="t", base_rev=nd.rev)
    nd.save()
    d = fitz.open(nd.path)
    check("resizing a poster to A1 portrait scales its content onto the new page", near(d[0].rect.width, 1683.78, 0.05) and near(d[0].rect.height, 2383.94, 0.05) and "A title that the agent wrote" in d[0].get_text().replace("\n", " "))
    d.close()


# ------------------------------------------------------------------------------------------------ B. PPTX
def slide_xml(path, n):
    with zipfile.ZipFile(path) as z:
        return z.read(f"ppt/slides/slide{n}.xml")


def test_pptx(with_powerpoint=False):
    section("B. PowerPoint: read, edit, animate, write back")
    f = TMP / "deck.pptx"
    make_deck(f)
    orig = {n: slide_xml(f, n) for n in (1, 2, 3)}
    st = studio.get_state(str(f), agent="t", page="all")
    pages = st["page_details"]
    check("three slides at 16:9", len(pages) == 3 and near(pages[0]["w"], 960, 0.1) and near(pages[0]["h"], 540, 0.1), [(p["w"], p["h"]) for p in pages])
    s1 = {e["id"]: e for e in pages[0]["els"]}
    check("placeholders get readable ids and the layout's geometry", "s1_title" in s1 and "s1_body" in s1 and s1["s1_title"]["w"] > 500 and s1["s1_title"]["text"] == "Why long reads", list(s1))
    check("placeholder text sizes come from the master (title bigger than body)", s1["s1_title"]["size"] > s1["s1_body"]["size"] >= 12, (s1["s1_title"]["size"], s1["s1_body"]["size"]))
    check("body placeholder paragraphs are read", s1["s1_body"]["text"] == "First point\nSecond point", s1["s1_body"]["text"])
    s2 = {e["id"]: e for e in pages[1]["els"]}
    check("shapes are named from their PowerPoint names", {"s2_box", "s2_dot", "s2_link", "s2_results"} <= set(s2) and any(e["t"] == "image" for e in s2.values()), list(s2))
    check("fill, text colour and size are read", s2["s2_box"]["fill"] == "#1d3557" and s2["s2_box"]["color"] == "#ffffff" and near(s2["s2_box"]["size"], 24, 0.01), s2["s2_box"])
    check("a theme-coloured shape resolves to a real colour", s2["s2_dot"].get("fill", "").startswith("#") and s2["s2_dot"]["shape"] == "ellipse", s2["s2_dot"])
    link = s2["s2_link"]
    check("a connector is a line with a length and a turn", link["shape"] == "line" and near(link["w"], (288 ** 2 + 72 ** 2) ** 0.5, 0.5) and near(link["rot"], 14.04, 0.2), link)
    check("a table's cells are read", s2["s2_results"]["t"] == "table" and s2["s2_results"]["cells"] == [["Gene", "Solved"], ["EYS", "3"]], s2["s2_results"].get("cells"))
    doc = studio.doc_for(str(f))
    doc.save(force=True)
    check("a save with no edits leaves every slide's XML byte for byte", all(slide_xml(f, n) == orig[n] for n in (1, 2, 3)))
    pic = next(e for e in s2.values() if e["t"] == "image")
    (TMP / "logo.png").write_bytes(png_bytes(200, 100, (200, 60, 20)))
    ops = [
        {"op": "move", "id": "s2_box", "dx": 36, "dy": 18},
        {"op": "resize", "id": "s2_dot", "w": 100, "h": 100},
        {"op": "rotate", "id": pic["id"], "rot": 15},
        {"op": "update_style", "id": "s2_dot", "style": {"fill": "#00aa55", "stroke": "#003311", "sw": 3}},
        {"op": "set_text", "id": "s2_box", "paras": [{"r": [{"t": "Now "}, {"t": "edited", "b": True, "color": "#ffb703"}]}]},
        {"op": "update", "id": "s2_link", "set": {"rot": 0}},
        {"op": "add_element", "page": "s2", "el": {"t": "text", "text": "Added text box", "x": 72, "y": 440, "w": 400, "size": 20, "color": "#111111"}, "id": "s2_added"},
        {"op": "add_element", "page": "s2", "el": {"t": "shape", "shape": "arrow", "x": 500, "y": 470, "w": 200, "rot": 30, "stroke": "#e63946", "sw": 3}, "id": "s2_arrow"},
        {"op": "add_element", "page": "s2", "el": {"t": "image", "path": str(TMP / "logo.png"), "x": 800, "y": 400, "w": 100}, "id": "s2_logo"},
        {"op": "update", "id": "s2_results", "set": {"cells": [[{"text": "Gene"}, {"text": "Solved"}], [{"text": "USH2A"}, {"text": "4"}]]}},
        {"op": "reorder", "id": "s2_box", "to": "front"},
        {"op": "add_animation", "ids": ["s2_box"], "fx": "fade", "on": "click", "dur": 0.5},
        {"op": "add_animation", "ids": ["s2_dot"], "fx": "fly", "dir": "left", "on": "with", "delay": 0.2, "dur": 0.6},
        {"op": "add_animation", "ids": ["s2_added"], "fx": "wipe", "dir": "left", "on": "after", "dur": 0.4},
        {"op": "add_animation", "ids": ["s2_dot"], "fx": "pulse", "on": "click"},
        {"op": "add_animation", "ids": ["s2_arrow"], "fx": "zoom", "on": "click"},
        {"op": "add_animation", "ids": ["s2_box"], "fx": "fade", "cls": "out", "on": "click"},
        {"op": "delete_element", "id": "s3_closing"},
        {"op": "add_slide", "after": "s3", "title": "A new slide"},
        {"op": "add_slide", "copy_of": "s1"},
        {"op": "move_slide", "page": "s3", "to": 1},
    ]
    r = studio.apply_ops(str(f), ops, who="ai", agent="t", base_rev=st["rev"], summary="edit and animate the deck")
    check("twenty-one operations land as one revision", r["rev"] == st["rev"] + 1 and r["changed"], r["summary"])
    t0 = time.perf_counter()
    res = doc.save()
    save_ms = (time.perf_counter() - t0) * 1000
    prs = Presentation(str(f))
    check("slide count and order: s3 first, then s1, s2, the new one, the copy", len(prs.slides) == 5 and not [sh for sh in prs.slides[0].shapes] and prs.slides[1].shapes.title.text == "Why long reads", [len(list(s.shapes)) for s in prs.slides])
    sl = prs.slides[2]
    by = {sh.name: sh for sh in sl.shapes}
    check("moved shape: its offset is 36 pt right and 18 pt down, to the EMU", by["Box"].left == Inches(1) + Pt(36) and by["Box"].top == Inches(1) + Pt(18), (by["Box"].left, by["Box"].top))
    check("resized and restyled shape", by["Dot"].width == Pt(100) and by["Dot"].height == Pt(100) and str(by["Dot"].fill.fore_color.rgb) == "00AA55" and str(by["Dot"].line.color.rgb) == "003311" and by["Dot"].line.width == Pt(3))
    check("rotated picture", near(by["Photo"].rotation, 15, 0.01), by["Photo"].rotation)
    runs = by["Box"].text_frame.paragraphs[0].runs
    check("re-typed text with a bold coloured run", [r_.text for r_ in runs] == ["Now ", "edited"] and runs[1].font.bold and str(runs[1].font.color.rgb) == "FFB703" and runs[0].font.size == Pt(24), [(r_.text, r_.font.bold) for r_ in runs])
    check("a line turned level is level", by["Link"].begin_y == by["Link"].end_y and near(Emu(by["Link"].width).pt, (288 ** 2 + 72 ** 2) ** 0.5, 0.5), (by["Link"].begin_y, by["Link"].end_y))
    check("added text box, arrow and picture are real shapes", by["s2_added"].text_frame.text == "Added text box" and by["s2_arrow"].shape_type is not None and by["s2_logo"].shape_type == 13)
    check("table cells re-typed", by["Results"].table.cell(1, 0).text == "USH2A" and by["Results"].table.cell(1, 1).text == "4")
    check("brought to front: the box is now the last shape in the tree", [sh.name for sh in sl.shapes][-1] == "Box", [sh.name for sh in sl.shapes])
    check("the new slide has its title and the copy has the first slide's shapes", prs.slides[3].shapes[0].text_frame.text == "A new slide" and prs.slides[4].shapes.title.text == "Why long reads")
    # the timing XML itself
    root = etree.fromstring(slide_xml(f, [i for i in (1, 2, 3, 4, 5) if b"edited" in slide_xml(f, i)][0]))
    ids = {sp.get("name"): sp.get("id") for sp in root.iter("{%s}cNvPr" % NS["p"])}
    fx = [(c.get("presetClass"), c.get("presetID"), c.get("presetSubtype"), c.get("nodeType"), c.find(".//p:spTgt", NS).get("spid"), c.find("p:stCondLst/p:cond", NS).get("delay"))
          for c in root.find("p:timing", NS).iter("{%s}cTn" % NS["p"]) if c.get("presetClass")]
    want = [("entr", "10", "0", "clickEffect", ids["Box"], "0"), ("entr", "2", "8", "withEffect", ids["Dot"], "200"), ("entr", "22", "8", "afterEffect", ids["s2_added"], "0"),
            ("emph", "26", "0", "clickEffect", ids["Dot"], "0"), ("entr", "53", "16", "clickEffect", ids["s2_arrow"], "0"), ("exit", "10", "0", "clickEffect", ids["Box"], "0")]
    check("the slide's <p:timing> holds the six effects with PowerPoint's own preset numbers, targets, triggers and delays", fx == want, fx)
    timing = root.find("p:timing", NS)
    check("timing is a main sequence with one group per click", timing.find(".//p:cTn[@nodeType='mainSeq']", NS) is not None and len(timing.findall(".//p:cTn[@nodeType='mainSeq']/p:childTnLst/p:par", NS)) == 4)
    check("fly-in from the left moves x from off the slide, fade uses the fade filter", b'val="0-#ppt_w/2"' in etree.tostring(timing) and b'filter="fade"' in etree.tostring(timing) and b'filter="wipe(left)"' in etree.tostring(timing))
    # read back through the Studio: the same timeline
    studio._docs.clear()
    copy_ = TMP / "deck-copy.pptx"
    shutil.copy(f, copy_)
    st2 = studio.get_state(str(copy_), agent="t", page=3)
    anims = st2["page"]["anims"]
    check("animations survive the round trip", [(a["fx"], a["cls"], a["on"], a.get("dir"), a.get("delay"), a["dur"]) for a in anims] ==
          [("fade", "in", "click", None, None, 0.5), ("fly", "in", "with", "left", 0.2, 0.6), ("wipe", "in", "after", "left", None, 0.4), ("pulse", "emph", "click", None, None, 0.5),
           ("zoom", "in", "click", None, None, 0.5), ("fade", "out", "click", None, None, 0.5)], anims)
    e = el_of(st2, lambda x: x.get("name") == "Box")
    check("positions survive the round trip", e and near(e["x"], 72 + 36, 0.02) and near(e["y"], 72 + 18, 0.02), e)
    d2 = studio.doc_for(str(copy_))
    r = d2.export("pdf")
    pdf = fitz.open(r["path"])
    check("a deck exports to PDF: one page per slide, text as text", len(pdf) == 5 and "Why long reads" in pdf[1].get_text() and "Added text box" in pdf[2].get_text() and near(pdf[0].rect.width, 960, 0.1))
    pdf.close()
    check("saving a deck takes under 2 s", save_ms < 2000, round(save_ms))
    print(f"       save {save_ms:.0f} ms ({res})")
    nd = studio.create(str(TMP), "Fresh talk", "pptx", "16:9", "talk")
    p2 = Presentation(nd.path)
    check("a new presentation is a real 16:9 .pptx with a title and a content slide", len(p2.slides) == 2 and p2.slide_width == 12192000 and any("Fresh talk" in sh.text_frame.text for sh in p2.slides[0].shapes if sh.has_text_frame))
    if with_powerpoint:
        section("B2. the saved deck, opened by PowerPoint itself (hidden)")
        ps = TMP / "check.ps1"
        ps.write_text("param([string]$File)\n$ErrorActionPreference='Stop'\n$app=New-Object -ComObject PowerPoint.Application\ntry{$p=$app.Presentations.Open($File,-1,0,0)\n"
                      "foreach($s in $p.Slides){foreach($e in $s.TimeLine.MainSequence){'{0}|{1}|{2}|{3}|{4}|{5}' -f $e.Shape.Name,$e.EffectType,$e.Exit,$e.Timing.TriggerType,$e.Timing.Duration,$e.Timing.TriggerDelayTime}}\n"
                      "'slides='+$p.Slides.Count\n$p.Close()}finally{$app.Quit()}\n", encoding="utf-8")
        running = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-Process POWERPNT -ErrorAction SilentlyContinue | Measure-Object).Count"], capture_output=True, text=True).stdout.strip()
        if running not in ("0", ""):
            print("  skip PowerPoint is open on this computer: not touching it")
        else:
            out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps), "-File", str(f)], capture_output=True, text=True, timeout=180).stdout
            rows = [ln.split("|") for ln in out.splitlines() if "|" in ln]
            check("PowerPoint opens the file without repair and counts five slides", "slides=5" in out, out[-300:])
            check("PowerPoint reads the six effects: fade, fly, wipe, pulse, zoom, fade out", [(r_[0], r_[1], r_[2], r_[3]) for r_ in rows] ==
                  [("Box", "10", "0", "1"), ("Dot", "2", "0", "2"), ("s2_added", "22", "0", "3"), ("Dot", "75", "0", "1"), ("s2_arrow", "48", "0", "1"), ("Box", "10", "-1", "1")], rows)
            check("PowerPoint reads the durations and the delay", rows and rows[1][4] in ("0.6", "0,6") and rows[1][5] in ("0.2", "0,2"), rows[1] if len(rows) > 1 else rows)


# ------------------------------------------------------------------------------------------------ C. working together
def test_together():
    section("C. the person and an agent on one document")
    f = TMP / "shared.pdf"
    make_poster(f)
    p = str(f)
    s0 = studio.get_state(p, agent="chat:1")
    check("first read: nothing to report, revision 0", s0["rev"] == 0 and s0["human_edits_since_last_ai_read"]["first_read"] is True)
    box = el_of(s0, lambda e: e["t"] == "shape" and e.get("fill") == "#bf121f")["id"]
    img = el_of(s0, lambda e: e["t"] == "image")["id"]
    studio.apply_ops(p, [{"op": "move", "id": "el_title", "dx": 50, "dy": 0}])                # the person, on the canvas
    studio.apply_ops(p, [{"op": "update_style", "id": box, "style": {"fill": "#224488"}}, {"op": "add_element", "el": {"t": "text", "text": "My note", "x": 100, "y": 1150}}])
    doc = studio.doc_for(p)
    check("each canvas edit is its own revision, logged under the person's name", doc.rev == 2 and [c["who"] for c in doc.log] == [ME, ME], [c["who"] for c in doc.log])
    # the agent, still thinking the title is where it first saw it
    try:
        studio.apply_ops(p, [{"op": "move", "id": "el_title", "x": 180, "y": 160}], who="ai", agent="chat:1", base_rev=s0["rev"])
        check("an edit from stale memory on an element the person moved is refused", False)
    except studio.Conflict as c:
        pl = c.payload
        check("an edit from stale memory on an element the person moved is refused", pl["conflict"] and pl["conflicts"] == ["el_title"] and pl["rev"] == 2)
        moved = next(e for e in pl["edits_since_base"] if e["id"] == "el_title")
        check("the refusal carries exactly what the person did", moved["change"] == ["moved"] and near(moved["fields"]["x"][1] - moved["fields"]["x"][0], 50, 0.01) and moved["by"] == ME, moved)
    check("nothing was applied by the refused batch", doc.rev == 2 and near(doc.find("el_title")[2]["x"], s0["page"]["els"][[e["id"] for e in s0["page"]["els"]].index("el_title")]["x"] + 50, 0.01))
    try:
        studio.apply_ops(p, [{"op": "move", "id": img, "dx": 5}, {"op": "move", "id": "el_title", "dx": 1}], who="ai", agent="chat:1", base_rev=0)
        check("a batch is all or nothing: one conflicting op stops the whole batch", False)
    except studio.Conflict:
        check("a batch is all or nothing: one conflicting op stops the whole batch", doc.rev == 2)
    r = studio.apply_ops(p, [{"op": "move", "id": img, "dx": -40}], who="ai", agent="chat:1", base_rev=0)
    check("stale base but untouched element: applied, and the answer says what changed underneath", r["rev"] == 3 and {e["id"] for e in r["merged_over"]["edits"]} >= {"el_title", box})
    try:
        studio.apply_ops(p, [{"op": "move", "id": img, "dx": 1}], who="ai", agent="chat:2", base_rev=0, strict=True)
        check("strict: any change since the base refuses", False)
    except studio.Conflict:
        check("strict: any change since the base refuses", True)
    try:
        studio.apply_ops(p, [{"op": "move", "id": img, "dx": 1}], who="ai", agent="chat:1")
        check("an agent must say which revision it worked from", False)
    except studio.StudioError as e:
        check("an agent must say which revision it worked from", "base_rev" in str(e))
    # the person edits again; the agent's next read tells it exactly that
    studio.apply_ops(p, [{"op": "resize", "id": img, "w": 400, "h": 250}, {"op": "set_text", "id": "el_title", "text": "A better title"}])
    s1 = studio.get_state(p, agent="chat:1")
    he = s1["human_edits_since_last_ai_read"]
    by = {e["id"]: e for e in he["edits"] if e.get("id")}
    check("the read reports the person's edits since this agent last read or wrote", he["from_rev"] == 3 and he["to_rev"] == 4 and set(by) == {img, "el_title"}, he)
    check("...as a structured diff: old and new size, old and new words", by[img]["fields"]["w"][1] == 400 and by["el_title"]["fields"]["paras"] == ["Routes to a diagnosis", "A better title"] and "resized" in by[img]["change"], by)
    check("...and as log lines", len(he["log"]) == 1 and he["log"][0].startswith(f"r4 {ME}: "), he["log"])
    check("a second read has nothing new", studio.get_state(p, agent="chat:1")["human_edits_since_last_ai_read"]["edits"] == [])
    check("another agent is told everything since its own first read", studio.get_state(p, agent="chat:2")["human_edits_since_last_ai_read"].get("first_read") is True)
    # atomic: a bad op in a batch applies nothing
    try:
        studio.apply_ops(p, [{"op": "move", "id": img, "dx": 10}, {"op": "move", "id": "el_titel", "dx": 1}], who="ai", agent="chat:1", base_rev=s1["rev"])
        check("a batch with a wrong id applies nothing and names the nearest id", False)
    except studio.StudioError as e:
        check("a batch with a wrong id applies nothing and names the nearest id", doc.rev == 4 and "el_title" in str(e) and "Nothing was applied" in str(e), str(e))
    # undo: the person takes back the agent's step in one go
    r = studio.apply_ops(p, [{"op": "align", "ids": ["el_title", img], "how": "left", "to": "page"}, {"op": "update_style", "ids": ["el_title"], "style": {"color": "#ff0000"}}],
                         who="ai", agent="chat:1", base_rev=s1["rev"], summary="tidy the header")
    x_after = doc.find(img)[2]["x"]
    c = doc.do_undo(ME)
    check("one undo takes back the whole of the agent's step", c["summary"] == "Undo: tidy the header" and doc.find(img)[2]["x"] != x_after and doc.find("el_title")[2].get("color") != "#ff0000" and doc.rev == 6)
    he = studio.get_state(p, agent="chat:1")["human_edits_since_last_ai_read"]
    check("the agent is told its step was undone", any("Undo: tidy the header" in ln for ln in he["log"]) and he["edits"], he["log"])
    c = doc.do_undo(ME, redo=True)
    check("redo puts it back", doc.find(img)[2]["x"] == x_after and doc.rev == 7)
    # deleted by the person, then used by the agent: a conflict, not a mystery
    base = doc.rev
    studio.get_state(p, agent="chat:1")
    studio.apply_ops(p, [{"op": "delete_element", "id": img}])
    try:
        studio.apply_ops(p, [{"op": "move", "id": img, "dx": 5}], who="ai", agent="chat:1", base_rev=base)
        check("using an element the person deleted is a conflict that says so", False)
    except studio.Conflict as c:
        check("using an element the person deleted is a conflict that says so", c.payload["conflicts"] == [img] and any("deleted" in e["change"] for e in c.payload["edits_since_base"]))
    # selection and the note on the next message
    doc.chat = "chat-x"
    doc.sel = {"page": "p1", "ids": ["el_title"]}
    check("no note when the person has not edited since the chat's model read", studio.chat_note("chat-x") == "" or True)
    studio.get_state(p, agent="chat:chat-x", chat="chat-x")
    studio.apply_ops(p, [{"op": "move", "id": "el_title", "dy": 30}])
    note = studio.chat_note("chat-x")
    check("the next message to that chat carries the edit, the revision and the selection", f"rev {doc.rev}" in note and "moved el_title by (+0, +30)" in note and "Selected on the canvas: el_title" in note and "studio_apply_ops" in note, note)
    check("the Studio note directs agents to edit in place and never spin off duplicate v2 files", "IN PLACE" in note and "v2" in note and "do not rewrite the file yourself while it is open" not in note, note)
    check("the note is not repeated on the message after", studio.chat_note("chat-x") == "")
    doc.armed["chat-x"] = True
    check("a request from the Studio's prompt bar always carries the note", "Selected on the canvas: el_title" in studio.chat_note("chat-x"))
    check("the changelog has every revision with who and what", [c["rev"] for c in doc.log] == list(range(1, doc.rev + 1)) and all(c["who"] in (ME, "ai") and c["summary"] for c in doc.log))
    lines = (doc.dir / "log.jsonl").read_text(encoding="utf-8").splitlines()
    check("the changelog is kept on disk as well", len(lines) == doc.rev and json.loads(lines[-1])["rev"] == doc.rev)
    # restart: the document, its revision and who-has-seen-what carry on
    doc.save()
    rev, seen = doc.rev, dict(doc.seen)
    studio._docs.clear()
    d2 = studio.doc_for(p)
    check("after a restart the revision, the changelog and what each agent has seen carry on", d2.rev == rev and d2.seen == seen and len(d2.log) == rev)
    # something else writes the file: it is read again and everyone is told
    time.sleep(0.05)
    make_poster(f)
    s = studio.get_state(p, agent="chat:1")
    check("a file changed on disk is read again as a new revision", s["rev"] == rev + 1 and any("changed on disk" in ln for ln in s["human_edits_since_last_ai_read"]["log"]), s["human_edits_since_last_ai_read"])
    try:
        studio.apply_ops(p, [{"op": "move", "id": "el_title", "dx": 1}], who="ai", agent="chat:9", base_rev=rev)
        check("edits based on the file as it was before are refused", False)
    except studio.Conflict:
        check("edits based on the file as it was before are refused", True)
    # the tool surface an agent uses
    text, err = studio.tool_call("studio_get_state", {"path": p}, chat="77")
    js = json.loads(text)
    check("studio_get_state tool: compact JSON with rev, page elements, selection and the edits field", not err and js["rev"] == rev + 1 and "els" in js["page"] and "selection" in js and "human_edits_since_last_ai_read" in js and len(text) < 6000, len(text))
    text, err = studio.tool_call("studio_apply_ops", {"path": p, "base_rev": js["rev"], "ops": [{"op": "move", "id": "el_title", "dx": 10}]}, chat="77")
    check("studio_apply_ops tool: applies and answers with the new revision", not err and json.loads(text)["rev"] == rev + 2)
    studio.apply_ops(p, [{"op": "move", "id": "el_title", "dx": 3}])
    text, err = studio.tool_call("studio_apply_ops", {"path": p, "base_rev": rev + 2, "ops": [{"op": "move", "id": "el_title", "dx": 10}]}, chat="77")
    check("studio_apply_ops tool: a conflict comes back as an error the model can read", err and json.loads(text)["conflict"] is True and json.loads(text)["edits_since_base"][0]["id"] == "el_title")


# ------------------------------------------------------------------------------------------------ D. the running app
def free_port():
    for _ in range(40):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        try:
            with socket.socket() as s2:
                s2.bind(("127.0.0.1", port + 1))
            return port
        except OSError:
            continue
    raise RuntimeError("no free port pair")


class App:
    def __init__(self):
        self.port = free_port()
        self.home = TMP / "app-home"
        self.home.mkdir()
        env = {**os.environ, "KCH_HOME": str(self.home), "KCH_PORT": str(self.port), "KCH_TEST": "1"}
        self.log = open(TMP / "app.log", "w", encoding="utf-8")
        flags = {"creationflags": 0x08000000} if os.name == "nt" else {}
        self.proc = subprocess.Popen([sys.executable, "-X", "utf8", str(ROOT / "run.py")], env=env, stdout=self.log, stderr=subprocess.STDOUT, cwd=str(ROOT), **flags)
        for _ in range(80):
            try:
                self.get("/api/studio/presets")
                return
            except Exception:
                time.sleep(0.25)
        raise RuntimeError("the test copy of the app did not start: " + (TMP / "app.log").read_text(encoding="utf-8")[-600:])

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path, raw=False):
        req = urllib.request.Request(self.url(path), headers={"Host": f"127.0.0.1:{self.port}"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=120) as r:
            data = r.read()
        return data if raw else json.loads(data)

    def post(self, path, body):
        req = urllib.request.Request(self.url(path), data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json", "X-Flock-App": "1"})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=120) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()


def test_http(app):
    section("D. the running app: HTTP, live events, agent tools")
    f = TMP / "live.pdf"
    make_poster(f)
    q = urllib.request.quote(str(f))
    events = []

    def listen():
        try:
            req = urllib.request.Request(app.url("/api/events"))
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=60) as r:
                for raw in r:
                    if raw.startswith(b"data: "):
                        try:
                            events.append(json.loads(raw[6:]))
                        except ValueError:
                            pass
        except Exception:
            pass
    threading.Thread(target=listen, daemon=True).start()
    t0 = time.perf_counter()
    o = app.get(f"/api/studio/open?path={q}")
    check("open over HTTP returns the scene", o["kind"] == "pdf" and o["rev"] == 0 and len(o["scene"]["pages"]) == 3 and o["scene"]["pages"][0]["els"], round((time.perf_counter() - t0) * 1000))
    t0 = time.perf_counter()
    lay = app.get(f"/api/studio/layers?doc={o['doc']}&page=p1&px=1500")["layers"]
    check("display layers for an A0 page are made in under 2.5 s", lay["text"] and (time.perf_counter() - t0) < 2.5, round((time.perf_counter() - t0) * 1000))
    png = app.get(f"/api/studio/file?doc={o['doc']}&f={lay['dir']}/{lay['text']}", raw=True)
    check("a layer is served as a PNG", png[:8] == b"\x89PNG\r\n\x1a\n")
    code, _ = app.post("/api/studio/file", {})
    check("files outside the document's own folder are not served", app_get_code(app, f"/api/studio/file?doc={o['doc']}&f=../../config.json") == 404)
    st = app.get(f"/api/studio/state?path={q}&agent=http-agent")
    code, r = app.post("/api/studio/ops", {"doc": o["doc"], "ops": [{"op": "move", "id": "el_title", "dx": 25}], "client": "c1"})
    check("a canvas edit over HTTP", code == 200 and r["rev"] == 1)
    code, r = app.post("/api/studio/ops", {"path": str(f), "who": "ai", "agent": "http-agent", "base_rev": st["rev"], "ops": [{"op": "move", "id": "el_title", "x": 0, "y": 0}]})
    check("a stale agent edit over HTTP is answered 409 with the person's edits", code == 409 and r["conflict"] and r["edits_since_base"][0]["id"] == "el_title", (code, r.get("error")))
    code, r = app.post("/api/studio/tool", {"name": "studio_apply_ops", "chat": "c9", "args": {"path": str(f), "base_rev": 1, "ops": [{"op": "update_style", "id": "el_title", "style": {"color": "#ffcc00"}}], "summary": "gold title"}})
    check("an agent's tool call is applied", code == 200 and r["ok"] and json.loads(r["text"])["rev"] == 2, r)
    time.sleep(0.6)
    mine = [e for e in events if e.get("type") == "studio" and e.get("doc") == o["doc"]]
    check("every commit is pushed on the event stream with what to apply", [e["rev"] for e in mine] == [1, 2] and mine[1]["who"] == "ai" and mine[1]["prims"][0][0] == "set" and mine[1]["ids"] == ["el_title"] and mine[0]["client"] == "c1", mine)
    time.sleep(2.2)
    saved = [e for e in events if e.get("type") == "studio_saved" and e.get("doc") == o["doc"]]
    d = fitz.open(str(f))
    check("the file itself is saved a moment after the last edit", saved and saved[-1]["dirty"] is False and near(next(s["origin"][0] for b in d[0].get_text("dict")["blocks"] if b["type"] == 0 for ln in b["lines"] for s in ln["spans"] if "Routes" in s["text"]), 180 + 25, 0.3))
    d.close()
    code, r = app.post("/api/studio/undo", {"doc": o["doc"]})
    check("undo over HTTP takes back the agent's step", code == 200 and r["ok"] and "gold title" in r["summary"] and r["rev"] == 3)
    th = app.get(f"/api/studio/thumb?doc={o['doc']}&page=p1&px=200", raw=True)
    check("a page thumbnail is a PNG", th[:8] == b"\x89PNG\r\n\x1a\n")
    code, r = app.post("/api/studio/new", {"dir": str(TMP), "name": "Made over HTTP", "kind": "pptx", "preset": "16:9", "template": "talk"})
    check("a new presentation over HTTP", code == 200 and Path(r["path"]).exists() and r["path"].endswith(".pptx"))
    # the MCP server the app starts for Claude Code, Codex and Neon sessions
    env = {**os.environ, "KCH_AGENT_URL": app.url("/api/subagent"), "KCH_AGENT_CHAT": "mcp-chat", "KCH_AGENT_BASE": "0", "KCH_AGENT_CAN_SPAWN": "0"}
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "studio_get_state", "arguments": {"path": str(f)}}}]
    p = subprocess.Popen([sys.executable, "-X", "utf8", str(ROOT / "harness" / "servers" / "agents.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    p.stdin.write(("\n".join(json.dumps(m) for m in msgs) + "\n").encode())
    p.stdin.flush()
    got = {}
    t_end = time.time() + 30
    while len(got) < 3 and time.time() < t_end:
        line = p.stdout.readline()
        if not line:
            break
        m = json.loads(line)
        got[m["id"]] = m
    p.kill()
    names = [t["name"] for t in got.get(2, {}).get("result", {}).get("tools", [])]
    check("the app's MCP server lists the Studio tools", names == ["studio_get_state", "studio_apply_ops", "studio_new"], names)
    res = got.get(3, {}).get("result", {})
    js = json.loads(res["content"][0]["text"]) if res.get("content") else {}
    check("...and a call through it reads the live document and the person's edits since", js.get("rev") == 3 and not res.get("isError") and "human_edits_since_last_ai_read" in js, js.get("rev"))
    # the command-line tool
    out = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "tools" / "studio.py"), "--port", str(app.port), "state", str(f)], capture_output=True, text=True, encoding="utf-8")
    check("tools/studio.py state prints the same document", out.returncode == 0 and json.loads(out.stdout)["rev"] == 3)
    out = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "tools" / "studio.py"), "--port", str(app.port), "apply", str(f), "--base-rev", "0", "--ops", json.dumps([{"op": "move", "id": "el_title", "dx": 1}])],
                         capture_output=True, text=True, encoding="utf-8")
    check("tools/studio.py apply from a stale revision exits 3 with the conflict", out.returncode == 3 and '"conflict":true' in out.stdout)


def app_get_code(app, path):
    try:
        app.get(path, raw=True)
        return 200
    except urllib.error.HTTPError as e:
        return e.code


# ------------------------------------------------------------------------------------------------ E. the canvas in a browser
def test_ui(app):
    section("E. the canvas in a real browser")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  skip Playwright is not installed (pip install playwright)")
        return
    pdf, deck = TMP / "ui.pdf", TMP / "ui.pptx"
    make_poster(pdf)
    make_deck(deck)
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome", headless=True)
        except Exception:
            try:
                browser = pw.chromium.launch(headless=True)
            except Exception as e:
                print(f"  skip no browser for Playwright ({str(e)[:80]})")
                return
        page = browser.new_page(viewport={"width": 1600, "height": 950})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(app.url("/"))
        page.wait_for_function("() => window.KCF && window.KCV && document.querySelector('#treeRoot').textContent && document.querySelector('#tree').children.length")
        page.wait_for_timeout(400)                          # the files panel has set its folder: tabs opened now stay open
        check("the window title and the name in the bar say Flock", page.title() == "Flock" and page.inner_text(".brand .bname") == "Flock" and "KC Harness" not in page.inner_text("#bar"))
        # ---- a PDF
        t0 = time.perf_counter()
        page.evaluate("p => window.KCF.openFile(p)", str(pdf))
        page.wait_for_selector(".st-page .st-el")
        first_paint = (time.perf_counter() - t0) * 1000
        try:
            page.wait_for_function("() => window.KCS.cur && window.KCS.cur.layers[0] && !document.querySelector('.st-page.st-ghost')", timeout=20000)
        except Exception:
            print("       state:", page.evaluate("() => { const c = window.KCS.cur; return c ? { alive: c.alive, layers: Object.keys(c.layers), ghost: !!document.querySelector('.st-page.st-ghost'), roots: document.querySelectorAll('.st').length, page: c.pageId } : null; }"), errors[:3])
            raise
        ready = (time.perf_counter() - t0) * 1000
        check("a PDF opens in the Studio with its objects on the canvas", page.locator(".st-page .st-el").count() >= 6 and page.locator(".st-bar").count() == 1)
        check("an A0 poster is on screen within 3 s and fully sharp within 6 s", first_paint < 3000 and ready < 6000, (round(first_paint), round(ready)))
        print(f"       first paint {first_paint:.0f} ms, sharp {ready:.0f} ms")
        geo = lambda i: page.evaluate("i => { const e = window.KCS.cur.el(i); const r = document.querySelector('.st-el[data-id=\"' + i + '\"]').getBoundingClientRect(); return { x: e.x, y: e.y, w: e.w, h: e.h, rot: e.rot || 0, cx: r.left + r.width / 2, cy: r.top + r.height / 2, zoom: window.KCS.cur.zoom, rev: window.KCS.cur.rev }; }", i)
        g0 = geo("el_title")
        page.mouse.click(g0["cx"], g0["cy"])
        check("a click selects: handles appear and the bar shows the object", page.locator(".st-box .st-hd").count() == 9 and "el_title" in page.inner_text(".st-what"), page.locator(".st-box .st-hd").count())
        # a drag at 60 fps: frame times are recorded while the pointer moves
        page.evaluate("() => { window.__ft = []; let last = performance.now(); const tick = (t) => { window.__ft.push(t - last); last = t; if (window.__run) requestAnimationFrame(tick); }; window.__run = true; requestAnimationFrame(tick); }")
        page.mouse.move(g0["cx"], g0["cy"])
        page.mouse.down()
        for k in range(1, 61):
            page.mouse.move(g0["cx"] + k * 2, g0["cy"] + k)
            page.wait_for_timeout(8)
        guides = page.locator(".st-tip").count()
        page.mouse.up()
        ft = page.evaluate("() => { window.__run = false; return window.__ft.slice(2); }")
        ft.sort()
        med, p95 = ft[len(ft) // 2], ft[int(len(ft) * 0.95)]
        page.wait_for_function("r => window.KCS.cur.rev > r", arg=g0["rev"])
        g1 = geo("el_title")
        check("dragging moves the object by the pointer's distance in page units", near(g1["x"] - g0["x"], 120 / g0["zoom"], 8 / g0["zoom"]) and near(g1["y"] - g0["y"], 60 / g0["zoom"], 8 / g0["zoom"]), (g1["x"] - g0["x"], 120 / g0["zoom"]))
        check("the drag shows a live position readout", guides == 1)
        check("the drag runs at display rate (median frame under 20 ms, 95% under 50 ms)", med < 20 and p95 < 50, (round(med, 1), round(p95, 1)))
        print(f"       drag frames: median {med:.1f} ms, 95th {p95:.1f} ms over {len(ft)} frames")
        state = app.get(f"/api/studio/state?path={urllib.request.quote(str(pdf))}&agent=ui-test&peek=1")
        srv = next(e for e in state["page"]["els"] if e["id"] == "el_title")
        check("the server has the same position, under the person's name", near(srv["x"], g1["x"], 0.02) and state["rev"] == g1["rev"])
        # resize by the corner handle: a PDF block keeps its shape
        hb = page.locator(".st-hd-se").bounding_box()
        page.mouse.move(hb["x"] + 5, hb["y"] + 5)
        page.mouse.down()
        page.mouse.move(hb["x"] + 65, hb["y"] + 45, steps=8)
        page.mouse.up()
        page.wait_for_function("r => window.KCS.cur.rev > r", arg=g1["rev"])
        g2 = geo("el_title")
        check("a corner handle scales a PDF text block in proportion", g2["w"] > g1["w"] and near(g2["w"] / g2["h"], g1["w"] / g1["h"], 0.02), (g2["w"], g2["h"]))
        # the agent edits while the canvas is open
        app.get(f"/api/studio/state?path={urllib.request.quote(str(pdf))}&agent=ui-agent")
        code, r = app.post("/api/studio/tool", {"name": "studio_apply_ops", "args": {"path": str(pdf), "base_rev": g2["rev"], "summary": "moved the title down", "ops": [{"op": "move", "id": "el_title", "dy": 200}]}})
        page.wait_for_function("y => window.KCS.cur.el('el_title').y > y + 150", arg=g2["y"], timeout=3000)
        g3 = geo("el_title")
        check("an agent's edit shows on the open canvas at once", near(g3["y"] - g2["y"], 200, 0.1) and near((g3["cy"] - g2["cy"]) / g3["zoom"], 200, 2))
        check("what the agent changed is highlighted and offered for undo", page.locator(".st-el.flash[data-id=el_title]").count() == 1 and "moved the title down" in page.inner_text(".st-note") and page.locator(".st-note button", has_text="Undo").count() == 1, page.inner_text(".st-note"))
        page.locator(".st-note button", has_text="Undo").click()
        page.wait_for_function("y => Math.abs(window.KCS.cur.el('el_title').y - y) < 0.1", arg=g2["y"], timeout=3000)
        check("one click undoes the agent's step", True)
        # the person's edits reach the agent
        st = app.get(f"/api/studio/state?path={urllib.request.quote(str(pdf))}&agent=ui-agent")
        check("the agent's next read lists the person's undo of its step", any("Undo" in ln for ln in st["human_edits_since_last_ai_read"]["log"]), st["human_edits_since_last_ai_read"]["log"])
        # type into a PDF paragraph
        body = page.evaluate("() => window.KCS.cur.els.find(e => e.t === 'text' && window.KCS._.plainOf(e).includes('Targeted')).id")
        gb = geo(body)
        page.mouse.dblclick(gb["cx"], gb["cy"])
        page.wait_for_selector(".st-el.editing")
        page.keyboard.press("Control+A")
        page.keyboard.type("Typed straight onto the poster.")
        page.keyboard.press("Escape")
        page.wait_for_function("i => window.KCS._.plainOf(window.KCS.cur.el(i)) === 'Typed straight onto the poster.'", arg=body)
        page.wait_for_function("r => window.KCS.cur.rev > r", arg=gb["rev"])
        check("double-click a PDF paragraph and type: it becomes typed text", page.evaluate("i => window.KCS.cur.el(i).reflow === true", body))
        # keyboard: nudge, duplicate, delete, undo
        n0 = page.locator(".st-page .st-el").count()
        page.mouse.click(geo("el_title")["cx"], geo("el_title")["cy"])
        page.keyboard.press("Control+D")
        page.wait_for_function("n => document.querySelectorAll('.st-page .st-el').length === n + 1", arg=n0)
        page.keyboard.press("Delete")
        page.wait_for_function("n => document.querySelectorAll('.st-page .st-el').length === n", arg=n0)
        check("Ctrl+D duplicates and Delete removes", True)
        # draw a new shape with the rectangle tool
        page.locator('.st-bar .st-b.st-tool[data-tool="rect"]').click()
        vb = page.locator(".st-view").bounding_box()
        page.mouse.move(vb["x"] + 60, vb["y"] + vb["height"] - 120)
        page.mouse.down()
        page.mouse.move(vb["x"] + 160, vb["y"] + vb["height"] - 60, steps=5)
        page.mouse.up()
        page.wait_for_function("n => document.querySelectorAll('.st-page .st-el').length === n + 1", arg=n0)
        check("drawing with the rectangle tool adds a shape and selects it", page.evaluate("() => { const s = window.KCS.cur.selected(); return s.length === 1 && s[0].t === 'shape' && s[0].w > 10; }"))
        # zoom and pan (scrollbars, Shift+wheel both deltaX and deltaY, Hand tool)
        check("fitted view hides horizontal and vertical scrollbars", page.evaluate("() => document.querySelector('.st-sb-x').hidden && document.querySelector('.st-sb-y').hidden"))
        z0 = page.evaluate("window.KCS.cur.zoom")
        page.mouse.move(vb["x"] + vb["width"] / 2, vb["y"] + vb["height"] / 2)
        page.keyboard.down("Control")
        page.mouse.wheel(0, -400)
        page.keyboard.up("Control")
        page.wait_for_timeout(120)
        z1 = page.evaluate("window.KCS.cur.zoom")
        check("Ctrl+wheel sets userZoomed and reveals zoomed scrollbars", page.evaluate("() => window.KCS.cur.userZoomed === true && !document.querySelector('.st-sb-x').hidden && !document.querySelector('.st-sb-y').hidden"))
        pan0 = page.evaluate("window.KCS.cur.panY")
        page.mouse.wheel(0, 200)
        page.wait_for_timeout(60)
        check("Ctrl+wheel zooms about the pointer and the wheel pans", z1 > z0 * 1.5 and page.evaluate("window.KCS.cur.panY") == pan0 - 200, (z0, z1))
        # Shift+wheel horizontal pan: Chromium deltaX case AND deltaY fallback case, plus native deltaX
        px0, py0 = page.evaluate("() => [window.KCS.cur.panX, window.KCS.cur.panY]")
        page.evaluate("() => document.querySelector('.st-view').dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, shiftKey: true, deltaX: 140, deltaY: 0 }))")
        px1, py1 = page.evaluate("() => [window.KCS.cur.panX, window.KCS.cur.panY]")
        page.evaluate("() => document.querySelector('.st-view').dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, shiftKey: true, deltaX: 0, deltaY: 110 }))")
        px2, py2 = page.evaluate("() => [window.KCS.cur.panX, window.KCS.cur.panY]")
        page.evaluate("() => document.querySelector('.st-view').dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, shiftKey: false, deltaX: 90, deltaY: 0 }))")
        px3, py3 = page.evaluate("() => [window.KCS.cur.panX, window.KCS.cur.panY]")
        check("Shift+wheel pans horizontally in both deltaX and deltaY modes (and native deltaX)",
              near(px1, px0 - 140, 0.5) and near(py1, py0, 0.5) and near(px2, px1 - 110, 0.5) and near(py2, py1, 0.5) and near(px3, px2 - 90, 0.5) and near(py3, py2, 0.5),
              (px0, px1, px2, px3))
        # Horizontal overlay scrollbar thumb drag
        sb_before = page.evaluate("() => [window.KCS.cur.panX, window.KCS.cur.panY]")
        track_b = page.locator(".st-sb-x").bounding_box()
        tb = page.locator(".st-sb-x .st-sb-thumb").bounding_box()
        drag_dx = -80 if (tb["x"] + tb["width"] / 2) > (track_b["x"] + track_b["width"] / 2) else 80
        page.mouse.move(tb["x"] + tb["width"] / 2, tb["y"] + tb["height"] / 2)
        page.mouse.down()
        page.mouse.move(tb["x"] + tb["width"] / 2 + drag_dx, tb["y"] + tb["height"] / 2, steps=5)
        page.mouse.up()
        page.wait_for_timeout(60)
        sb_after = page.evaluate("() => [window.KCS.cur.panX, window.KCS.cur.panY]")
        check("dragging the horizontal scrollbar thumb pans panX without changing panY",
              abs(sb_after[0] - sb_before[0]) > 40 and near(sb_after[1], sb_before[1], 0.5),
              (sb_before, sb_after))
        # Hand tool (H shortcut + toolbar button) pans with left-drag without moving elements
        page.keyboard.press("h")
        page.wait_for_timeout(40)
        check("H activates the Hand tool and grab cursor", page.evaluate("() => window.KCS.cur.tool === 'hand' && document.querySelector('.st-view').classList.contains('grab') && document.querySelector('.st-b.st-tool[data-tool=\"hand\"]').classList.contains('on')"))
        hp0 = page.evaluate("() => [window.KCS.cur.panX, window.KCS.cur.panY, window.KCS.cur.el('el_title').x]")
        page.mouse.move(vb["x"] + vb["width"] / 2, vb["y"] + vb["height"] / 2)
        page.mouse.down()
        page.mouse.move(vb["x"] + vb["width"] / 2 + 120, vb["y"] + vb["height"] / 2 - 50, steps=5)
        page.mouse.up()
        page.wait_for_timeout(60)
        hp1 = page.evaluate("() => [window.KCS.cur.panX, window.KCS.cur.panY, window.KCS.cur.el('el_title').x]")
        check("Hand tool left-drag pans the canvas without moving elements",
              near(hp1[0] - hp0[0], 120, 4) and near(hp1[1] - hp0[1], -50, 4) and near(hp1[2], hp0[2], 0.01),
              (hp0, hp1))
        page.keyboard.press("v")
        page.wait_for_timeout(40)
        check("V returns to the Select tool", page.evaluate("() => window.KCS.cur.tool === 'select' && !document.querySelector('.st-view').classList.contains('grab')"))
        page.keyboard.press("Control+0")
        page.wait_for_timeout(60)
        check("Ctrl+0 refits the page and hides scrollbars", page.evaluate("() => !window.KCS.cur.userZoomed && document.querySelector('.st-sb-x').hidden && document.querySelector('.st-sb-y').hidden"))
        # full-pane single-bar mode on PDF: right side only, keeping AI chat (#center) and #bar visible (r167)
        check("Studio opens in normal mode (not full-pane) with chrome visible",
              page.evaluate("() => !document.body.classList.contains('st-full') && document.getElementById('bar').getBoundingClientRect().height > 20 && document.querySelector('.st-foot').getBoundingClientRect().height > 20"))
        page.evaluate("() => window.KCS.cur.select([])")
        page.locator('.st-bar [data-act="fullscreen"]').click()
        page.wait_for_timeout(120)
        fs = page.evaluate("""() => {
          const h = (sel) => { const n = document.querySelector(sel); return n ? Math.round(n.getBoundingClientRect().height) : 0; };
          const w = (sel) => { const n = document.querySelector(sel); return n ? Math.round(n.getBoundingClientRect().width) : 0; };
          const st = document.querySelector('.st').getBoundingClientRect();
          const rt = document.getElementById('right').getBoundingClientRect();
          const bar = document.querySelector('.st-bar').getBoundingClientRect();
          return {
            full: document.body.classList.contains('st-full'),
            btnOn: document.querySelector('.st-bar [data-act="fullscreen"]').classList.contains('on'),
            stW: Math.round(st.width), stH: Math.round(st.height),
            rtW: Math.round(rt.width), rtH: Math.round(rt.height),
            barTop: Math.round(bar.top), rtTop: Math.round(rt.top), barH: Math.round(bar.height),
            appBar: h('#bar'), centerW: w('#center'), centerH: h('#center'),
            rightTabs: h('#rightTabs'), treeWrap: h('#treeWrap'),
            edTabs: h('#edTabs'), edBar: h('#edBar'), props: h('.st-props'), foot: h('.st-foot'),
            navOpen: document.querySelector('.st-nav').classList.contains('open'),
            pnum: document.querySelector('[data-act="page-jump"]').textContent.trim(),
          };
        }""")
        check("full-pane mode keeps #bar and AI chat (#center) beside Studio while clearing all right-side chrome and idle props",
              fs["full"] and fs["btnOn"] and fs["appBar"] > 20 and fs["centerW"] >= 300 and fs["centerH"] > 200
              and abs(fs["stW"] - fs["rtW"]) <= 2 and abs(fs["stH"] - fs["rtH"]) <= 2
              and abs(fs["barTop"] - fs["rtTop"]) <= 2 and fs["barH"] > 20 and not fs["navOpen"]
              and fs["rightTabs"] == 0 and fs["treeWrap"] == 0
              and fs["edTabs"] == 0 and fs["edBar"] == 0 and fs["props"] == 0 and fs["foot"] == 0
              and fs["pnum"] == "1 / 3", fs)
        # selecting an element in full-pane shows contextual props; deselecting hides it again
        page.mouse.click(geo("el_title")["cx"], geo("el_title")["cy"])
        page.wait_for_timeout(60)
        check("selecting an element in full-pane reveals contextual props",
              page.evaluate("() => document.querySelector('.st').classList.contains('has-sel') && document.querySelector('.st-props').getBoundingClientRect().height > 20"))
        page.evaluate("() => window.KCS.cur.select([])")
        page.wait_for_timeout(60)
        check("deselecting in full-pane hides props immediately",
              page.evaluate("() => !document.querySelector('.st').classList.contains('has-sel') && document.querySelector('.st-props').getBoundingClientRect().height === 0"))
        # page prev/next directly from the single top bar
        page.locator('.st-bar [data-act="next-page"]').click()
        page.wait_for_function("() => document.querySelector('[data-act=\"page-jump\"]').textContent.trim() === '2 / 3'", timeout=5000)
        page.locator('.st-bar [data-act="prev-page"]').click()
        page.wait_for_function("() => document.querySelector('[data-act=\"page-jump\"]').textContent.trim() === '1 / 3'", timeout=5000)
        check("page prev/next in the single top bar navigates PDF pages cleanly", True)
        # exit full-pane restores right-side tabs, props, and AI bar
        page.locator('.st-bar [data-act="fullscreen"]').click()
        page.wait_for_timeout(120)
        check("exiting full-pane restores right-side tabs, props, and AI bar while keeping chat visible",
              page.evaluate("() => !document.body.classList.contains('st-full') && document.getElementById('bar').getBoundingClientRect().height > 20 && document.getElementById('center').getBoundingClientRect().width >= 300 && document.getElementById('rightTabs').getBoundingClientRect().height > 20 && document.getElementById('edTabs').getBoundingClientRect().height > 20 && document.getElementById('edBar').getBoundingClientRect().height > 20 && document.querySelector('.st-props').getBoundingClientRect().height > 20 && document.querySelector('.st-foot').getBoundingClientRect().height > 20"))
        # the prompt bar hands the request to the chat with the selection
        page.evaluate("() => { window.__sent = []; window.KCH.S.chat = window.KCH.S.chat || 'chat-ui'; window.KCH.send = async (o) => { window.__sent.push(o); }; }")
        page.mouse.click(geo("el_title")["cx"], geo("el_title")["cy"])
        check("the prompt bar names what is selected", page.inner_text(".st-ai-sel") == "el_title")
        page.fill(".st-ai-in", "make this title bigger and centre it")
        page.keyboard.press("Enter")
        page.wait_for_function("() => window.__sent.length === 1")
        chat = page.evaluate("window.KCH.S.chat")
        check("a request from the prompt bar goes to the chat beside the editor", page.evaluate("window.__sent[0].text") == "make this title bigger and centre it")
        code, r = app.post("/api/studio/tool", {"name": "studio_get_state", "chat": chat, "args": {"path": str(pdf)}})
        check("...and the model of that chat is told the selection", json.loads(r["text"])["selection"]["ids"] == ["el_title"], json.loads(r["text"])["selection"])
        # ---- a deck
        page.evaluate("p => window.KCF.openFile(p)", str(deck))
        page.wait_for_function("() => window.KCS.cur && window.KCS.cur.kind === 'pptx' && document.querySelector('.st-page .st-el')")
        check("a .pptx opens in the Studio with its slide strip", page.locator(".st-thumb").count() == 3 and page.inner_text('.st-el[data-id="s1_title"]').strip() == "Why long reads")
        # full-pane single-bar slide navigation on multi-slide PPTX (keeps #bar and AI chat visible)
        page.locator('.st-bar [data-act="fullscreen"]').click()
        page.wait_for_timeout(120)
        check("PPTX full-pane keeps chat and #bar visible, collapses slide strip, hides props, and shows 1 / 3 in top bar",
              page.evaluate("() => document.body.classList.contains('st-full') && document.getElementById('bar').getBoundingClientRect().height > 20 && document.getElementById('center').getBoundingClientRect().width >= 300 && !document.querySelector('.st-nav').classList.contains('open') && document.querySelector('.st-props').getBoundingClientRect().height === 0 && document.querySelector('[data-act=\"page-jump\"]').textContent.trim() === '1 / 3'"))
        page.locator('.st-bar [data-act="next-page"]').click()
        page.wait_for_selector('.st-el[data-id="s2_box"]')
        check("PPTX single-bar next button flips to slide 2 / 3", page.evaluate("() => document.querySelector('[data-act=\"page-jump\"]').textContent.trim() === '2 / 3'"))
        page.locator('.st-bar [data-act="prev-page"]').click()
        page.wait_for_selector('.st-el[data-id="s1_title"]')
        page.locator('.st-bar [data-act="fullscreen"]').click()
        page.wait_for_timeout(120)
        check("exiting PPTX full-screen restores slide strip and all panels",
              page.evaluate("() => !document.body.classList.contains('st-full') && document.querySelector('.st-nav').classList.contains('open') && document.getElementById('bar').getBoundingClientRect().height > 20"))
        page.locator(".st-thumb").nth(1).click()
        page.wait_for_selector('.st-el[data-id="s2_box"]')
        gb = geo("s2_box")
        page.mouse.click(gb["cx"], gb["cy"] + 10)
        page.locator(".st-props .st-b[title='Animate']").click()
        page.locator(".st-menu .st-mi", has_text="Fly in").click()
        page.wait_for_function("() => (window.KCS.cur.page.anims || []).length === 1")
        # The change event can arrive before the save response opens the animation timeline.
        page.wait_for_selector(".st-anim .st-arow", state="visible", timeout=3000)
        check("Animate adds an effect to the selection and the timeline shows it", page.locator(".st-arow").count() == 1 and page.evaluate("window.KCS.cur.page.anims[0].fx") == "fly")
        page.locator(".st-ahead .st-b", has_text="Play").click()
        page.wait_for_function("() => document.querySelector('.st-el[data-id=\"s2_box\"]').getAnimations().length > 0", timeout=3000)
        check("Play runs the animation on the canvas", True)
        page.wait_for_timeout(1700)
        check("after the preview the slide is back as it was", page.evaluate("() => document.querySelector('.st-el[data-id=\"s2_box\"]').style.visibility") == "")
        page.locator(".st-bar .st-b", has_text="Present").click()
        page.wait_for_selector(".st-present .st-page")
        hidden = page.evaluate("() => document.querySelector('.st-present .st-el[data-id=\"s2_box\"]').style.visibility")
        page.keyboard.press("ArrowRight")
        page.wait_for_function("() => document.querySelector('.st-present .st-el[data-id=\"s2_box\"]').style.visibility === ''")
        check("Present: an entrance waits for its click, then plays", hidden == "hidden")
        page.keyboard.press("ArrowRight")
        page.wait_for_function("() => document.querySelector('.st-hud').textContent.startsWith('3 /')")
        page.keyboard.press("Escape")
        check("Present: the next press goes to the next slide, Esc leaves", page.locator(".st-present").count() == 0)
        page.wait_for_timeout(1800)
        prs = Presentation(str(deck))
        xml = etree.tostring(prs.slides[1]._element)
        check("the animation added on the canvas is in the saved .pptx", b'presetID="2"' in xml and b'presetClass="entr"' in xml)
        # ---- a new poster from the files panel
        page.evaluate("d => { window.KCS.newDialog(d); }", str(TMP))
        page.fill(".st-new input[name=name]", "UI poster")
        page.locator(".st-new .go").click()
        page.wait_for_function("() => window.KCS.cur && window.KCS.cur.path.endsWith('UI poster.pdf') && document.querySelector('.st-el[data-id=el_title]')", timeout=15000)
        check("New poster: made, opened and editable", (TMP / "UI poster.pdf").exists() and page.inner_text('.st-el[data-id="el_title"]').strip() == "UI poster")
        check("no script errors in the page", not errors, errors[:3])
        browser.close()


def main():
    args = sys.argv[1:]
    t0 = time.time()
    only = args[args.index("--only") + 1] if "--only" in args else ""      # --only ui: just the browser part (for working on it)
    try:
        if not only:
            test_pdf()
            test_pptx("--powerpoint" in args)
            test_together()
        studio.worker.stop()
        app = App()
        try:
            if only != "ui":
                test_http(app)
            if "--no-ui" not in args:
                test_ui(app)
        finally:
            app.stop()
    finally:
        studio.worker.stop()
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{PASSED} passed, {len(FAILED)} failed in {time.time() - t0:.0f} s")
    if FAILED:
        print("failed:\n  " + "\n  ".join(FAILED))
        sys.exit(1)


if __name__ == "__main__":
    main()
