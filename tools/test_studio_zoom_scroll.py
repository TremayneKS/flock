"""E2E Playwright test for r227: Studio desktop PDF/slide viewer preserves zoom across slide
changes (next/prev buttons, page jump, thumbnail strip, wheel overscroll) and advances to the
next slide (or previous slide) when scrolling past a threshold below the bottom (or above top)."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import testhome  # noqa: F401,E402


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(port, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/selfcheck", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def _studio_state(page):
    return page.evaluate("""() => {
        const inst = window.KCS && window.KCS.cur;
        if (!inst || !inst.scene) return null;
        const idx = inst.scene.pages.findIndex((p) => p.id === inst.pageId);
        const b = inst.panBounds();
        return {
            pageIdx: idx,
            pageCount: inst.scene.pages.length,
            zoom: Number(inst.zoom.toFixed(4)),
            zoomLabel: inst.zoomEl ? inst.zoomEl.textContent : '',
            pageLabel: inst.pageNumEl ? inst.pageNumEl.textContent : '',
            userZoomed: !!inst.userZoomed,
            panX: Math.round(inst.panX),
            panY: Math.round(inst.panY),
            minY: b ? Math.round(b.minY) : null,
            maxY: b ? Math.round(b.maxY) : null,
        };
    }""")


def main():
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory(prefix="kch-st-zoom-") as td:
        port = _free_port()
        env = dict(os.environ)
        env["KCH_HOME"] = td
        env["KCH_PORT"] = str(port)
        env["KCH_PROFILE"] = str(Path(td) / "profile.json")
        for key in ("FLOCK_PORT", "NEST_PORT", "RAVEN_PORT"):
            env.pop(key, None)
        env["KCH_NO_OPEN"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", str(ROOT / "run.py")],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            assert _wait_ready(port), f"Test server did not start on {port}"
            base = f"http://127.0.0.1:{port}"
            hdr = {"Content-Type": "application/json", "X-KC-App": "1", "Origin": base}

            def post(path, body):
                req = urllib.request.Request(base + path, data=json.dumps(body).encode("utf-8"), headers=hdr, method="POST")
                with urllib.request.urlopen(req, timeout=20) as r:
                    return json.loads(r.read().decode("utf-8"))

            chat1 = post("/api/chats", {"title": "PDF zoom test"})["id"]
            ws = Path(td) / "workspace" / "scratch"
            ws.mkdir(parents=True, exist_ok=True)
            created = post("/api/studio/new", {
                "dir": str(ws), "name": "slides.pdf", "kind": "pdf",
                "preset": "widescreen", "template": "blank", "chat": chat1,
            })
            pdf_path = created["path"]
            # Open doc and add 2 more pages so we have a 3-slide PDF
            opened = json.loads(urllib.request.urlopen(
                f"{base}/api/studio/open?path={urllib.request.quote(pdf_path)}&chat={chat1}", timeout=20
            ).read().decode("utf-8"))
            doc_id = opened["doc"]
            p0 = opened["scene"]["pages"][0]["id"]
            post("/api/studio/ops", {"doc": doc_id, "ops": [{"op": "add_page", "after": p0}]})
            post("/api/studio/ops", {"doc": doc_id, "ops": [{"op": "add_page", "after": p0}]})

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, channel="chrome")
                try:
                    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                    page = ctx.new_page()
                    page.goto(base + "/", wait_until="domcontentloaded")
                    page.wait_for_function("() => window.KCH && window.KCH.S && !!window.KCH.S.chat", timeout=15000)

                    page.evaluate("(p) => window.KCF.openFile(p)", pdf_path)
                    page.wait_for_function("() => window.KCS && window.KCS.cur && window.KCS.cur.fitted", timeout=20000)

                    s0 = _studio_state(page)
                    print("[init]", s0)
                    assert s0["pageIdx"] == 0 and s0["pageCount"] == 3, f"Expected 3-slide PDF at slide 1: {s0}"
                    fit_zoom = s0["zoom"]

                    # 1. Zoom in (~2.4x fit so slide overflows vertically) via toolbar + button
                    for _ in range(4):
                        page.click('.st-bar button[title="Zoom in (Ctrl++)"]')
                    s_zoomed = _studio_state(page)
                    print("[zoomed]", s_zoomed)
                    assert s_zoomed["userZoomed"] is True
                    assert s_zoomed["zoom"] > fit_zoom * 2.0, f"Zoom did not increase enough: {s_zoomed}"
                    assert s_zoomed["minY"] < s_zoomed["maxY"] - 50, f"Zoomed slide should overflow vertically: {s_zoomed}"
                    target_zoom = s_zoomed["zoom"]

                    # 2. Click Next slide -> zoom MUST stay identical (no reset!), panY at top
                    page.click('button[data-act="next-page"]')
                    page.wait_for_function("() => window.KCS.cur.scene.pages.findIndex(p => p.id === window.KCS.cur.pageId) === 1", timeout=5000)
                    s_next = _studio_state(page)
                    print("[next-btn]", s_next)
                    assert abs(s_next["zoom"] - target_zoom) < 0.001, f"Zoom reset on next slide! {s_next} vs {target_zoom}"
                    assert s_next["userZoomed"] is True
                    assert abs(s_next["panY"] - s_next["maxY"]) <= 2, f"Expected top alignment on next slide: {s_next}"

                    # 3. Scroll down with mouse wheel on zoomed Slide 2 to reach the bottom
                    box = page.locator(".st-view").bounding_box()
                    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                    page.mouse.move(cx, cy)
                    # Scroll to bottom without overshooting past slide 2 on arrival
                    dist_to_bottom = max(100, s_next["maxY"] - s_next["minY"])
                    page.mouse.wheel(0, dist_to_bottom + 40)
                    s_bot = _studio_state(page)
                    print("[at-bottom]", s_bot)
                    assert s_bot["pageIdx"] == 1, f"Should stop at bottom of slide 2 first before flipping: {s_bot}"
                    assert abs(s_bot["panY"] - s_bot["minY"]) <= 2, f"Should clamp at bottom edge: {s_bot}"

                    # 4. Keep scrolling down below the bottom (2 wheel notches >= 180px) -> advance to Slide 3 preserving zoom!
                    page.mouse.wheel(0, 100)
                    s_mid_over = _studio_state(page)
                    assert s_mid_over["pageIdx"] == 1, f"100px overscroll should stay below 180px threshold: {s_mid_over}"
                    page.mouse.wheel(0, 100)
                    page.wait_for_function("() => window.KCS.cur.scene.pages.findIndex(p => p.id === window.KCS.cur.pageId) === 2", timeout=5000)
                    s_wheel_next = _studio_state(page)
                    print("[wheel-next]", s_wheel_next)
                    assert abs(s_wheel_next["zoom"] - target_zoom) < 0.001, f"Zoom reset on wheel next slide: {s_wheel_next}"
                    assert abs(s_wheel_next["panY"] - s_wheel_next["maxY"]) <= 2, f"Expected top alignment on slide 3: {s_wheel_next}"

                    # 5. Wait past cooldown, scroll UP above the top of Slide 3 -> back to Slide 2 at bottom, zoom preserved!
                    time.sleep(0.4)
                    page.mouse.wheel(0, -100)
                    page.mouse.wheel(0, -100)
                    page.wait_for_function("() => window.KCS.cur.scene.pages.findIndex(p => p.id === window.KCS.cur.pageId) === 1", timeout=5000)
                    s_wheel_prev = _studio_state(page)
                    print("[wheel-prev]", s_wheel_prev)
                    assert abs(s_wheel_prev["zoom"] - target_zoom) < 0.001, f"Zoom reset on wheel prev slide: {s_wheel_prev}"
                    assert abs(s_wheel_prev["panY"] - s_wheel_prev["minY"]) <= 2, f"Expected bottom alignment on prev slide: {s_wheel_prev}"

                    # 6. Toggle Pages strip (must NOT reset zoom!) and click thumbnail 1 -> zoom STILL preserved!
                    was_open = page.evaluate("() => document.querySelector('.st-nav')?.classList.contains('open') || false")
                    if not was_open:
                        page.click('button[data-act="pages-strip"]')
                    page.wait_for_selector('.st-nav.open .st-thumb', timeout=5000)
                    page.locator('.st-nav.open .st-thumb').first.click()
                    page.wait_for_function("() => window.KCS.cur.scene.pages.findIndex(p => p.id === window.KCS.cur.pageId) === 0", timeout=5000)
                    s_thumb = _studio_state(page)
                    print("[thumb-click]", s_thumb)
                    assert abs(s_thumb["zoom"] - target_zoom) < 0.001, f"Zoom reset on thumbnail click: {s_thumb}"

                    # 6b. Toggling pages strip closed and open again while zoomed must NOT reset zoom!
                    page.click('button[data-act="pages-strip"]')
                    time.sleep(0.08)
                    assert abs(_studio_state(page)["zoom"] - target_zoom) < 0.001, "Zoom reset when closing pages strip"

                    # 7. Click Fit -> resets to fit; scrolling down past bottom still advances to Slide 2!
                    page.click('.st-bar button[title="Fit the page (Ctrl+0)"]')
                    s_fit = _studio_state(page)
                    print("[refit]", s_fit)
                    assert s_fit["userZoomed"] is False
                    time.sleep(0.4)
                    box = page.locator(".st-view").bounding_box()
                    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                    page.mouse.wheel(0, 100)
                    page.mouse.wheel(0, 100)
                    page.wait_for_function("() => window.KCS.cur.scene.pages.findIndex(p => p.id === window.KCS.cur.pageId) === 1", timeout=5000)
                    s_fit_next = _studio_state(page)
                    print("[fit-wheel-next]", s_fit_next)
                    assert s_fit_next["pageIdx"] == 1

                    print("PASS: Studio PDF zoom persistence and overscroll slide navigation verified end-to-end!")
                finally:
                    browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
