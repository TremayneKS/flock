"""Tests for embedded ZIP viewer endpoints (/api/files/raw?download=1, /api/files/zip-list,
/api/files/zip-entry, /api/preview-url?entry=...) and mobile/desktop ZIP UI behavior.

Run: python -X utf8 tools/test_zip_viewer.py
"""
import io
import json
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testhome  # noqa: F401,E402  (first: a data folder of its own, never the live app's)

ROOT = Path(__file__).resolve().parent.parent


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _make_png(w=4, h=3):
    """Minimal valid RGB PNG."""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\xff\x40\x20" * w for _ in range(h))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _make_pdf():
    """Minimal valid 1-page PDF."""
    return (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >> endobj\n"
        b"xref\n0 4\n0000000000 65535 f \n"
        b"0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n"
        b"trailer << /Size 4 /Root 1 0 R >>\nstartxref\n190\n%%EOF\n"
    )


def _build_sample_zip(path: Path):
    png = _make_png(8, 6)
    pdf = _make_pdf()
    txt = b"Hello from inside the zip!\nLine two.\n"
    jsn = json.dumps({"ok": True, "items": [1, 2, 3], "label": "sample"}, indent=2).encode("utf-8")
    csv = b"name,score\nalice,95\nbob,88\n"
    html = b"<!doctype html><html><body><h1 id='h'>Zip HTML Page</h1><p>Sandboxed</p></body></html>"
    md = b"# Zip Readme\n\nSome **bold** text.\n"
    uni = b"Unicode entry bytes\n"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("pack/", b"")
        zf.writestr("pack/photo.png", png)
        zf.writestr("pack/notes.txt", txt)
        zf.writestr("pack/data.json", jsn)
        zf.writestr("pack/table.csv", csv)
        zf.writestr("pack/page.html", html)
        zf.writestr("pack/doc.pdf", pdf)
        zf.writestr("pack/README.md", md)
        zf.writestr("pack/caf\u00e9 report.txt", uni)
    return {
        "pack/photo.png": png,
        "pack/notes.txt": txt,
        "pack/data.json": jsn,
        "pack/table.csv": csv,
        "pack/page.html": html,
        "pack/doc.pdf": pdf,
        "pack/README.md": md,
        "pack/caf\u00e9 report.txt": uni,
    }


def _get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, dict(r.headers.items()), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()), e.read()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="kch-zip-test-"))
    port = _free_port()
    pport = _free_port()
    os.environ["KCH_HOME"] = str(tmp / "home")
    os.environ["KCH_PORT"] = str(port)
    os.environ["KCH_PREVIEW_PORT"] = str(pport)
    sys.path.insert(0, str(ROOT))

    try:
        from harness import config, preview, server

        pport = config.PREVIEW_PORT
        prev_srv = preview.serve()
        srv = preview.Server(("127.0.0.1", port), server.Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()

        base = f"http://127.0.0.1:{port}"
        work = tmp / "work"
        work.mkdir(parents=True, exist_ok=True)
        zpath = work / "jam-pack.zip"
        expected = _build_sample_zip(zpath)
        bad = work / "not-a-zip.zip"
        bad.write_bytes(b"definitely not a zip")
        qpath = urllib.parse.quote(str(zpath), safe="")

        # 1. Full ZIP download via /api/files/raw?download=1
        st, hdrs, body = _get(f"{base}/api/files/raw?path={qpath}&download=1")
        assert st == 200, f"raw download status {st}"
        assert body == zpath.read_bytes(), "raw download bytes mismatch"
        cd = hdrs.get("Content-Disposition") or ""
        assert "attachment" in cd and "jam-pack.zip" in cd, f"bad Content-Disposition: {cd}"
        assert hdrs.get("Content-Type") == "application/octet-stream", hdrs.get("Content-Type")
        assert "sandbox" in (hdrs.get("Content-Security-Policy") or ""), hdrs
        assert hdrs.get("X-Content-Type-Options") == "nosniff"

        # 2. Range read still works on /api/files/raw
        st, hdrs, body = _get(f"{base}/api/files/raw?path={qpath}", headers={"Range": "bytes=0-3"})
        assert st == 206 and body == b"PK\x03\x04", f"range failed: {st} {body!r}"

        # 3. /api/files/zip-list
        st, _, body = _get(f"{base}/api/files/zip-list?path={qpath}")
        assert st == 200, f"zip-list status {st}: {body}"
        j = json.loads(body.decode("utf-8"))
        names = {e["name"]: e for e in j["entries"]}
        for name, data in expected.items():
            assert name in names, f"missing entry {name}"
            assert names[name]["size"] == len(data), f"wrong size for {name}"
            assert names[name]["dir"] is False
        assert names["pack/"]["dir"] is True

        # Bad zip -> 400
        st, _, _ = _get(f"{base}/api/files/zip-list?path={urllib.parse.quote(str(bad), safe='')}")
        assert st == 400, f"expected 400 on bad zip, got {st}"

        # 4. /api/files/zip-entry inline + download
        for name, data in expected.items():
            qe = urllib.parse.quote(name, safe="")
            st, hdrs, body = _get(f"{base}/api/files/zip-entry?path={qpath}&entry={qe}")
            assert st == 200, f"inline {name}: {st}"
            assert body == data, f"inline bytes mismatch for {name}"
            if name.endswith(".png"):
                assert hdrs.get("Content-Type") == "image/png", hdrs.get("Content-Type")
            else:
                assert hdrs.get("Content-Type") == "application/octet-stream", (name, hdrs.get("Content-Type"))
            assert "Content-Disposition" not in hdrs

            st, hdrs, body = _get(f"{base}/api/files/zip-entry?path={qpath}&entry={qe}&download=1")
            assert st == 200, f"dl {name}: {st}"
            assert body == data, f"dl bytes mismatch for {name}"
            cd = hdrs.get("Content-Disposition") or ""
            assert cd.startswith("attachment;") and "filename*=UTF-8''" in cd, f"bad cd for {name}: {cd}"
            assert hdrs.get("Content-Type") == "application/octet-stream"

        # Missing entry -> 404, folder entry -> 400
        st, _, _ = _get(f"{base}/api/files/zip-entry?path={qpath}&entry=nope.txt")
        assert st == 404, f"expected 404, got {st}"
        st, _, _ = _get(f"{base}/api/files/zip-entry?path={qpath}&entry=pack/")
        assert st == 400, f"expected 400 on dir, got {st}"

        # 5. /api/preview-url?path=...&entry=... serves PDF and HTML on preview port
        for entry, want_ct in [("pack/doc.pdf", "application/pdf"), ("pack/page.html", "text/html; charset=utf-8")]:
            qe = urllib.parse.quote(entry, safe="")
            st, _, body = _get(f"{base}/api/preview-url?path={qpath}&entry={qe}")
            assert st == 200, f"preview-url {entry}: {st} {body}"
            purl = json.loads(body.decode("utf-8"))["url"]
            assert f":{pport}/__zip/" in purl, purl
            st, hdrs, pbody = _get(purl)
            assert st == 200, f"preview fetch {purl}: {st}"
            assert hdrs.get("Content-Type") == want_ct, (entry, hdrs.get("Content-Type"))
            assert pbody == expected[entry]

        print("Backend ZIP endpoint checks PASSED (raw download, range, zip-list, zip-entry inline+download, preview-url).")

        # 6. Optional Playwright live UI test (mobile 390x844 + desktop 1280x800)
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            print("Playwright Python package not installed in this interpreter; skipping browser UI check.")
        else:
            with sync_playwright() as pw:
                browser = None
                for kwargs in ({}, {"channel": "chrome"}, {"channel": "msedge"}):
                    try:
                        browser = pw.chromium.launch(**kwargs)
                        break
                    except Exception:
                        continue
                if browser is None:
                    print("No Chromium/Chrome/Edge browser executable found for Playwright; skipping browser UI check.")
                else:
                    for label, vp in [("mobile", {"width": 390, "height": 844}), ("desktop", {"width": 1280, "height": 800})]:
                        ctx = browser.new_context(viewport=vp)
                        page = ctx.new_page()
                        errors = []
                        page.on("pageerror", lambda e: errors.append(str(e)))
                        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                        page.goto(base, wait_until="networkidle")
                        page.wait_for_function("() => Boolean(window.KCH && window.KCF && window.KCV)", timeout=15000)
                        page.evaluate("(p) => { window.KCH.setRight?.(true); window.KCF.showPane?.('files'); window.KCF.openFile(p); }", str(zpath))
                        page.wait_for_selector(".kv-arch .kv-row.file", timeout=10000)

                        # .kv-detail must actually be hidden before clicking an entry
                        detail_hidden = page.evaluate("""() => {
                            const d = document.querySelector('.kv-detail');
                            return d && d.hidden && getComputedStyle(d).display === 'none';
                        }""")
                        assert detail_hidden, f"{label}: .kv-detail was not hidden initially"

                        # Download ZIP link + per-entry download links present and actually download exact bytes
                        zip_dl_href = page.get_attribute(".kv-bar a.kv-dl", "href")
                        assert zip_dl_href and "download=1" in zip_dl_href, f"{label}: missing zip download link: {zip_dl_href}"
                        with page.expect_download(timeout=10000) as dl_info:
                            page.locator(".kv-bar a.kv-dl").click()
                        dl_zip = dl_info.value
                        assert dl_zip.suggested_filename == "jam-pack.zip", dl_zip.suggested_filename
                        assert Path(dl_zip.path()).read_bytes() == zpath.read_bytes(), f"{label}: downloaded zip bytes mismatch"

                        ed_dl_href = page.get_attribute("#edDownload", "href")
                        assert ed_dl_href and "download=1" in ed_dl_href, f"{label}: missing #edDownload link: {ed_dl_href}"
                        row_dl_hrefs = page.eval_on_selector_all(".kv-row.file a.kv-row-dl", "els => els.map(e => e.getAttribute('href'))")
                        assert len(row_dl_hrefs) == len(expected), f"{label}: expected {len(expected)} row download links, got {len(row_dl_hrefs)}"
                        assert all("/api/files/zip-entry?" in h and "download=1" in h for h in row_dl_hrefs)

                        # Clicking a per-entry download button downloads without opening preview
                        with page.expect_download(timeout=10000) as dl_entry_info:
                            page.locator(".kv-row.file", has_text="notes.txt").locator("a.kv-row-dl").click()
                        dl_entry = dl_entry_info.value
                        assert dl_entry.suggested_filename == "notes.txt", dl_entry.suggested_filename
                        assert Path(dl_entry.path()).read_bytes() == expected["pack/notes.txt"]
                        assert page.evaluate("() => document.querySelector('.kv-detail').hidden === true"), f"{label}: row download should not open preview"

                        # Click photo.png -> opens full-height on mobile, image loads cleanly
                        page.locator(".kv-row.file", has_text="photo.png").click()
                        page.wait_for_selector(".kv-detail .kv-stage img", timeout=10000)
                        page.wait_for_function("""() => {
                            const img = document.querySelector('.kv-detail .kv-stage img');
                            return img && img.complete && img.naturalWidth === 8 && img.naturalHeight === 6;
                        }""", timeout=10000)
                        d_dl = page.get_attribute(".kv-dhead a.kv-dl", "href")
                        assert d_dl and "photo.png" in d_dl and "download=1" in d_dl, f"{label}: bad detail download href {d_dl}"
                        if label == "mobile":
                            tree_hidden = page.evaluate("() => getComputedStyle(document.querySelector('.kv-arch > .kv-tree')).display === 'none'")
                            assert tree_hidden, "mobile: tree should hide while entry preview is open"
                            page.locator(".kv-dhead .kv-back").click()
                            page.wait_for_function("() => document.querySelector('.kv-detail').hidden === true", timeout=5000)

                        # Click data.json -> renders JSON tree
                        page.locator(".kv-row.file", has_text="data.json").click()
                        page.wait_for_selector(".kv-detail .j-key", timeout=10000)
                        if label == "mobile":
                            page.locator(".kv-dhead .kv-back").click()

                        # Click table.csv -> renders table
                        page.locator(".kv-row.file", has_text="table.csv").click()
                        page.wait_for_selector(".kv-detail .kv-table td", timeout=10000)
                        if label == "mobile":
                            page.locator(".kv-dhead .kv-back").click()

                        # Click page.html -> renders sandboxed iframe with srcdoc AND Source toggle works
                        page.locator(".kv-row.file", has_text="page.html").click()
                        page.wait_for_selector(".kv-detail iframe.kv-frame[sandbox='allow-scripts']", timeout=10000)
                        srcdoc = page.get_attribute(".kv-detail iframe.kv-frame", "srcdoc")
                        assert "Zip HTML Page" in (srcdoc or ""), f"{label}: missing HTML srcdoc"
                        page.locator(".kv-detail .kv-bar button", has_text="Source").click()
                        page.wait_for_selector(".kv-detail pre.kv-text", timeout=5000)
                        if label == "mobile":
                            page.locator(".kv-dhead .kv-back").click()

                        # Click notes.txt -> renders text
                        page.locator(".kv-row.file", has_text="notes.txt").click()
                        page.wait_for_selector(".kv-detail pre.kv-text", timeout=10000)
                        txt_seen = page.locator(".kv-detail pre.kv-text").inner_text()
                        assert "Hello from inside the zip!" in txt_seen

                        # Close preview -> hidden again
                        page.locator(".kv-dhead .kv-close").click()
                        page.wait_for_function("() => getComputedStyle(document.querySelector('.kv-detail')).display === 'none'", timeout=5000)
                        assert not errors, f"{label}: console/page errors: {errors}"
                        ctx.close()
                        print(f"Playwright {label} ZIP viewer UI checks PASSED.")
                    browser.close()

        srv.shutdown()
        prev_srv.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
