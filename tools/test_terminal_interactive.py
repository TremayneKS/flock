"""The interactive Terminal tab in the right-hand panel (headless Chrome, a wide window and a touch phone).

Checks:
- opening the Terminal tab shows the working folder (#termCwd), the shell picker, Follow model and the prompt (#termInput);
- a command the model ran shows in the feed with the folder it ran in (a `cd tools && ...` shows "tools");
- Tab completes a folder (keeping the focus in the box), a longest common prefix, then cycles with Tab and Shift+Tab;
  Escape closes the list; the first word completes to a command on PATH;
- typed commands run live with their output and exit code; `cd` sticks for the next command;
- Up and Down recall earlier commands and give back the draft;
- a long command streams its output, and Ctrl+C stops it (process tree included);
- the You filter shows only typed commands, All shows the model's too; Ctrl+L clears the view;
- on a phone the tab opens from the panel button and a command runs from the Run button; the tab bar is wider than
  the phone, yet the Terminal tab and the close button stay in full view, and the close button closes the panel;
- no page errors.

Runs in its own data folder on a free port; never touches a running app.

    python -X utf8 tools/test_terminal_interactive.py
"""
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testhome  # noqa: F401,E402  (first: a data folder of its own, never the live app's)

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()                  # before harness is imported: the server only answers on the port it was set up for
for _k in ("FLOCK_PORT", "NEST_PORT", "RAVEN_PORT"):
    os.environ.pop(_k, None)
os.environ["KCH_PORT"] = str(PORT)

from harness import config, sections, server, store  # noqa: E402

assert testhome.ok(config.DATA), f"Refusing to run against a non-test data folder: {config.DATA}"
assert config.PORT == PORT


def seed():
    config.update(lambda c: c.update({
        "endpoint": "local",
        "endpoints": [{"id": "local", "name": "Local", "kind": "openai", "base": "http://127.0.0.1:1/v1", "model": "m"}],
    }))
    store.add_project(str(ROOT), "flock")
    sections._ensure()
    c = store.create(str(ROOT), "local", title="Terminal test")
    c.append({"id": "u1", "role": "user", "content": "Check the tools folder"})
    c.append({"id": "a1", "role": "assistant", "endpoint": "local", "content": "",
              "tool_calls": [{"id": "mc1", "name": "Bash",
                              "arguments": json.dumps({"command": "cd tools && ls test_terminal_panel.py"})}]})
    c.append({"id": "t1", "role": "tool", "tool_call_id": "mc1", "name": "Bash",
              "content": "test_terminal_panel.py", "ok": True, "ui": {"exit": 0, "secs": 0.1}})
    return c.id


def launch(p):
    for kw in ({"channel": "chrome"}, {"channel": "msedge"}, {}):
        try:
            return p.chromium.launch(headless=True, **kw)
        except Exception:
            continue
    raise RuntimeError("No Chrome, Edge or Chromium for Playwright")


def open_chat(page, base, cid):
    page.goto(base, wait_until="domcontentloaded", timeout=20000)
    page.wait_for_function("() => window.KCH && window.KCH.openChat && window.KCT", timeout=15000)
    page.evaluate("(p) => window.KCH.setProject && window.KCH.setProject(p)", str(ROOT))
    page.evaluate("(id) => window.KCH.openChat(id)", cid)
    page.wait_for_function("(id) => window.KCH.S.chat === id", arg=cid, timeout=10000)


def check_desktop(browser, base, cid):
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    try:
        page = ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        open_chat(page, base, cid)
        page.evaluate("() => window.KCT.open()")
        page.wait_for_function("() => document.querySelector('#pane-terminal:not([hidden])') && document.getElementById('termCwd').textContent.length > 0", timeout=10000)
        page.wait_for_timeout(200)

        # the model's command, with the folder it ran in
        model_info = page.evaluate("""() => {
          const cmd = document.querySelector('.term-entry.k-cmd');
          const pill = cmd?.querySelector('.term-cwd-pill');
          return { hasCmd: Boolean(cmd), cwdPill: pill ? pill.textContent.trim() : '',
                   promptCwd: document.getElementById('termCwd').textContent.trim(),
                   shells: document.querySelectorAll('#termShellSel option').length,
                   follow: !!document.getElementById('termFollowBtn') };
        }""")
        print("[desktop] model command", model_info)
        assert model_info["hasCmd"], f"no model command in the feed: {model_info}"
        assert "tools" in model_info["cwdPill"].lower(), f"the model command has no 'tools' folder pill: {model_info}"
        assert model_info["shells"] >= 1 and model_info["follow"], model_info

        windows = os.name == "nt"
        sep = "\\" if windows else "/"
        inp = page.locator("#termInput")

        # Tab: one folder, completed with its separator; the focus stays in the box
        inp.click()
        inp.fill("cd we")
        inp.press("Tab")
        page.wait_for_function("() => document.getElementById('termInput').value.toLowerCase().startsWith('cd web')", timeout=5000)
        tab_dir = page.evaluate("() => ({ val: document.getElementById('termInput').value, active: document.activeElement?.id })")
        assert tab_dir["active"] == "termInput", f"Tab moved the focus out of the box: {tab_dir}"
        assert tab_dir["val"].endswith(("\\", "/")), f"a folder completes without its separator: {tab_dir}"

        # Tab: the longest common prefix, then Tab / Shift+Tab cycle; Escape closes the list
        inp.fill(f"cat web{sep}stud")
        inp.press("Tab")
        page.wait_for_function("(want) => document.getElementById('termInput').value.toLowerCase() === want && !document.getElementById('termComp').hidden",
                               arg=f"cat web{sep}studio", timeout=5000)
        inp.press("Tab")
        page.wait_for_timeout(40)
        v0 = inp.input_value()
        inp.press("Tab")
        page.wait_for_timeout(40)
        v1 = inp.input_value()
        assert v0 != v1 and "studio" in v0.lower() and "studio" in v1.lower(), f"Tab does not cycle: {v0!r} vs {v1!r}"
        inp.press("Shift+Tab")
        page.wait_for_timeout(40)
        assert inp.input_value() == v0, f"Shift+Tab does not cycle back: {inp.input_value()!r} != {v0!r}"
        inp.press("Escape")
        page.wait_for_timeout(40)
        assert page.evaluate("() => document.getElementById('termComp').hidden && document.activeElement?.id === 'termInput'"), "Escape left the list open"

        # Tab on the first word: a command on PATH
        inp.fill("pyth")
        inp.press("Tab")
        page.wait_for_function("() => document.getElementById('termInput').value.toLowerCase().startsWith('python')", timeout=5000)
        inp.press("Escape")

        # a typed command runs, with its output and exit code
        inp.fill("echo HELLO_INTERACTIVE_TERM")
        inp.press("Enter")
        page.wait_for_function(
            "() => [...document.querySelectorAll('.term-entry.k-user_cmd')].some(n => n.textContent.includes('HELLO_INTERACTIVE_TERM') && n.textContent.includes('exit 0'))",
            timeout=15000)

        # cd sticks for the next command
        inp.fill("cd web")
        inp.press("Enter")
        page.wait_for_function("() => document.getElementById('termCwd').textContent.toLowerCase().endsWith('web')", timeout=15000)
        inp.fill("pwd")
        inp.press("Enter")
        page.wait_for_function(
            "() => [...document.querySelectorAll('.term-entry.k-user_cmd')].filter(n => n.textContent.includes('$ pwd') && n.textContent.includes('exit 0')).some(n => n.textContent.toLowerCase().includes('web'))",
            timeout=15000)

        # Up / Down: earlier commands, then the draft back
        inp.press("ArrowUp")
        assert inp.input_value() == "pwd", f"Up did not recall 'pwd': {inp.input_value()!r}"
        inp.press("ArrowUp")
        assert inp.input_value() == "cd web", f"a second Up did not recall 'cd web': {inp.input_value()!r}"
        inp.press("ArrowDown")
        inp.press("ArrowDown")
        assert inp.input_value() == "", f"Down did not give the draft back: {inp.input_value()!r}"

        # a long command streams; Ctrl+C stops it
        py_exe = sys.executable.replace("\\", "/")
        shell_id = page.evaluate("() => window.KCT.state().shell")
        body = "import time; print('LIVE_TICK_1', flush=True); time.sleep(30)"
        sleep_cmd = f'& "{py_exe}" -c "{body}"' if shell_id in ("pwsh", "powershell") else f'"{py_exe}" -c "{body}"'
        inp.fill(sleep_cmd)
        inp.press("Enter")
        page.wait_for_function(
            "() => document.getElementById('termStopBtn').hidden === false && [...document.querySelectorAll('.term-entry.k-user_cmd.is-live')].some(n => n.textContent.includes('LIVE_TICK_1'))",
            timeout=15000)
        inp.press("Control+c")
        page.wait_for_function(
            "() => document.getElementById('termStopBtn').hidden === true && [...document.querySelectorAll('.term-entry.k-user_cmd')].some(n => n.textContent.includes('interrupted'))",
            timeout=15000)

        # You: only typed commands; All: the model's too
        page.locator("#termFilters button[data-filter='user']").click()
        page.wait_for_timeout(60)
        assert page.locator(".term-entry.k-user_cmd").count() >= 4, "the You filter lost typed commands"
        assert page.locator(".term-entry.k-cmd").count() == 0, "the You filter shows the model's commands"
        page.locator("#termFilters button[data-filter='all']").click()
        page.wait_for_timeout(60)
        assert page.locator(".term-entry.k-cmd").count() >= 1 and page.locator(".term-entry.k-user_cmd").count() >= 4

        # Ctrl+L clears the view
        inp.click()
        inp.press("Control+l")
        page.wait_for_timeout(60)
        assert page.locator("#termClearedBar").is_visible(), "Ctrl+L did not clear the view"

        assert not errs, f"[desktop] page errors: {errs}"
        print("[desktop] PASS")
    finally:
        ctx.close()


def check_phone(browser, base, cid):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    try:
        page = ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        open_chat(page, base, cid)
        page.locator("#rightBtn").click()
        page.locator("#termTabBtn").click()
        page.wait_for_function("() => document.querySelector('#pane-terminal:not([hidden])') && document.getElementById('termInput')", timeout=10000)
        page.wait_for_timeout(150)
        box = page.locator("#termInput").bounding_box()
        assert box and box["x"] >= 0 and box["x"] + box["width"] <= 390 + 1 and box["y"] + box["height"] <= 844 + 1, f"the prompt is off screen: {box}"
        page.locator("#termInput").fill("echo PHONE_TERM_OK")
        page.locator("#termRunBtn").click()
        page.wait_for_function(
            "() => [...document.querySelectorAll('.term-entry.k-user_cmd')].some(n => n.textContent.includes('PHONE_TERM_OK') && n.textContent.includes('exit 0'))",
            timeout=15000)

        # five tabs are wider than a phone: the bar scrolls, but the chosen tab and the close button stay in full view
        tabs = page.evaluate("""() => {
          const r = (id) => { const b = document.getElementById(id).getBoundingClientRect(); return { l: b.left, r: b.right }; };
          const bar = document.getElementById('rightTabs').getBoundingClientRect();
          return { bar: { l: bar.left, r: bar.right }, term: r('termTabBtn'), close: r('rightClose'), vw: innerWidth };
        }""")
        print("[phone] tab bar", tabs)
        for name in ("term", "close"):
            box = tabs[name]
            assert box["l"] >= tabs["bar"]["l"] - 1 and box["r"] <= min(tabs["bar"]["r"], tabs["vw"]) + 1, f"{name} is cut off: {tabs}"
        assert tabs["term"]["r"] <= tabs["close"]["l"] + 1, f"the close button covers the Terminal tab: {tabs}"
        page.locator("#rightClose").click()
        page.wait_for_function("""() => { const el = document.getElementById('right'); const b = el.getBoundingClientRect();
          return getComputedStyle(el).display === 'none' || b.width === 0 || b.left >= innerWidth - 1; }""", timeout=5000)
        assert not errs, f"[phone] page errors: {errs}"
        print("[phone] PASS")
    finally:
        ctx.close()


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIP: playwright is not installed")
        return 0
    cid = seed()
    httpd = server.ThreadingHTTPServer(("127.0.0.1", PORT), server.Handler)
    httpd.handle_error = lambda *a: None          # a page closed mid-request is not a failure
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{PORT}"
    try:
        with sync_playwright() as p:
            browser = launch(p)
            try:
                check_desktop(browser, base, cid)
                check_phone(browser, base, cid)
            finally:
                browser.close()
    finally:
        try:
            from harness import terminal_shell
            for s in list(terminal_shell._sessions.values()):      # nothing typed may outlive the test
                if s.running:
                    terminal_shell.stop_command(s.chat_id)
        except Exception:
            pass
        httpd.shutdown()
        httpd.server_close()
        time.sleep(0.2)
    print("PASS: interactive Terminal tab, on a wide window and a touch phone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
