"""Copying a message, and the message menu (headless Chrome, a wide window and a touch phone).

Checks:
- a Copy button on a user message, on a reply (at the end of its line), on a subagent report (both kinds) and on a
  Group Chat post, each copying the words as written (markdown), once per message;
- a reply copies its prose only (every part of it, in order), never its thinking, tool output, numbers or buttons;
- a code block's own Copy button still copies only the code;
- clicking a subagent report's Copy button does not open or close the report;
- right-click on a message opens the menu: Copy message, Copy code block (on a code block), Edit and resend (on a user
  message); Escape and a click elsewhere close it; right-click over selected text is left to the browser; the menu
  moves with its message when the chat scrolls and closes once the message has left it (a scroll elsewhere: no change);
- press-and-hold (touch) opens the same menu with "Select part of the text", which turns the menu off for 10 s; a finger
  that moves (scrolling) opens nothing;
- with no clipboard API (a page opened from another device over plain http) copying still works;
- Edit and resend puts the message back in the box and cuts the chat there.

Runs in its own data folder on a free port; never touches a running app.

    python -X utf8 tools/test_message_copy.py
"""
import os
import socket
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testhome  # noqa: F401,E402  (first: a data folder of its own, never the live app's)

WORKSPACE = Path(tempfile.mkdtemp(prefix="kch-msgcopy-ws-"))
os.environ["KCH_WORKSPACE"] = str(WORKSPACE)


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

USER_TEXT = "Hey, can you check the deploy script?\nSecond line of **my** prompt."
CODE_TEXT = 'def greet(name):\n    return f"hello {name}"'
PRE_TOOL_TEXT = "Let me look at `run.py` first."
ASSISTANT_TEXT = f"Here is the helper you asked for:\n\n```python\n{CODE_TEXT}\n```\n\nLet me know if you want tests too."
REPLY_TEXT = PRE_TOOL_TEXT + "\n\n" + ASSISTANT_TEXT
SUB_REPORT_TEXT = "Subagent finished auditing 3 files with zero errors."
LATE_REPORT_BODY = "The late report body, in *markdown*."
GROUP_POST_TEXT = "Sol reporting: build is **green** and ready to ship."
ERROR_TEXT = "Model server did not answer (connection refused)."


def seed():
    config.update(lambda c: c.update({
        "endpoint": "local",
        "endpoints": [{"id": "local", "name": "Local", "kind": "openai", "base": "http://127.0.0.1:1/v1", "model": "m"}],
    }))
    store.add_project(str(WORKSPACE), "msgcopy")
    sections._ensure()
    c = store.create(str(WORKSPACE), "local", title="Copy test")
    c.append({"id": "u1", "role": "user", "content": USER_TEXT})
    c.append({"id": "a1_tool", "role": "assistant", "endpoint": "local", "content": PRE_TOOL_TEXT,
              "reasoning_content": "SECRET_THINKING_SHOULD_NOT_BE_COPIED",
              "tool_calls": [{"id": "tc1", "name": "Read", "arguments": '{"file_path": "run.py"}'}],
              "stats": {"prompt_new": 100, "out_tokens": 20, "secs": 0.5}})
    c.append({"id": "t1", "role": "tool", "tool_call_id": "tc1", "name": "Read",
              "content": "SECRET_TOOL_OUTPUT_SHOULD_NOT_BE_COPIED", "ok": True})
    c.append({"id": "a1_final", "role": "assistant", "endpoint": "local", "content": ASSISTANT_TEXT,
              "stats": {"prompt_new": 120, "out_tokens": 40, "secs": 0.7}})
    c.append({"id": "sr1", "role": "sub_report", "sub_name": "Auditor", "content": SUB_REPORT_TEXT})
    c.append({"id": "u_rep", "role": "user",
              "content": '[Report from subagent Scout on "deps". Read it at the next break.]\n' + LATE_REPORT_BODY})
    c.append({"id": "gp1", "role": "group_post", "member_name": "Sol", "member_endpoint": "local",
              "content": GROUP_POST_TEXT})
    c.append({"id": "e1", "role": "error", "content": ERROR_TEXT})

    e = store.create(str(WORKSPACE), "local", title="Edit test")
    e.append({"id": "eu1", "role": "user", "content": "first question"})
    e.append({"id": "ea1", "role": "assistant", "endpoint": "local", "content": "first answer"})
    e.append({"id": "eu2", "role": "user", "content": "second question to edit"})
    e.append({"id": "ea2", "role": "assistant", "endpoint": "local", "content": "second answer"})
    return c.id, e.id


def launch(p):
    for kw in ({"channel": "chrome"}, {"channel": "msedge"}, {}):
        try:
            return p.chromium.launch(headless=True, **kw)
        except Exception:
            continue
    raise RuntimeError("No Chrome, Edge or Chromium for Playwright")


SPY = """() => {
  window._copied = [];
  const record = (t) => { window._copied.push(String(t)); };
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: (t) => { record(t); return Promise.resolve(); } } });
  const orig = document.execCommand.bind(document);
  document.execCommand = (cmd, ...rest) => {
    if (cmd === 'copy') { const ae = document.activeElement; if (ae && ae.tagName === 'TEXTAREA') { record(ae.value); return true; } }
    return orig(cmd, ...rest);
  };
}"""

REPLY = "#msgs > .turn:not(.grp-turn)"


def open_chat(page, base, cid, ready):
    page.goto(base, wait_until="domcontentloaded", timeout=20000)
    page.wait_for_function("() => window.KCH && window.KCH.openChat", timeout=15000)
    page.evaluate("(p) => window.KCH.setProject && window.KCH.setProject(p)", str(WORKSPACE))
    page.evaluate("(id) => window.KCH.openChat(id)", cid)
    page.wait_for_function("(id) => window.KCH.S.chat === id", arg=cid, timeout=10000)
    page.wait_for_function("(sel) => document.querySelector(sel)", arg=ready, timeout=10000)
    page.wait_for_timeout(150)
    page.evaluate(SPY)


def last_copied(page):
    page.wait_for_timeout(90)
    got = page.evaluate("() => window._copied.slice()")
    assert got, "nothing was copied"
    return got[-1]


def menu_items(page):
    return page.evaluate("() => [...document.querySelectorAll('.msg-menu [data-msg-act]')].map((b) => b.dataset.msgAct)")


def check_desktop(browser, base, cid, eid):
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        page = ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        open_chat(page, base, cid, "#msgs > .turn.grp-turn")

        # one Copy button per message
        counts = page.evaluate("""() => ({
          user: document.querySelectorAll('#msgs > .msg.user [data-msg-copy]').length,
          users: document.querySelectorAll('#msgs > .msg.user').length,
          reply: document.querySelectorAll('#msgs > .turn:not(.grp-turn) [data-msg-copy]').length,
          replyInSum: document.querySelectorAll('#msgs > .turn:not(.grp-turn) > .turnsum [data-msg-copy]').length,
          sub: document.querySelectorAll('#msgs > details.sub-report [data-msg-copy]').length,
          subs: document.querySelectorAll('#msgs > details.sub-report').length,
          grp: document.querySelectorAll('#msgs > .turn.grp-turn [data-msg-copy]').length,
        })""")
        print("[desktop] buttons", counts)
        assert counts["users"] == 1 and counts["user"] == 1, counts
        assert counts["reply"] == 1 and counts["replyInSum"] == 1, counts
        assert counts["subs"] == 2 and counts["sub"] == 2, counts
        assert counts["grp"] == 1, counts

        # the user message
        page.locator("#msgs > .msg.user [data-msg-copy]").click()
        assert last_copied(page) == USER_TEXT
        assert page.locator("#msgs > .msg.user [data-msg-copy].ok").count() == 1, "the button should show it copied"

        # the reply: both of its prose parts, never its thinking or tool output
        page.locator(f"{REPLY} [data-msg-copy]").click()
        got = last_copied(page)
        assert got == REPLY_TEXT, f"reply copy: {got!r}"
        assert page.locator(f"{REPLY} [data-msg-copy]").inner_text().strip() == "Copied"
        page.wait_for_timeout(1700)
        assert page.locator(f"{REPLY} [data-msg-copy]").inner_text().strip() == "Copy", "the label should come back"

        # the code block's own button: the code only
        page.locator(f"{REPLY} .code [data-copy]").click()
        assert last_copied(page).strip() == CODE_TEXT

        # both kinds of subagent report; the button leaves the report open or shut
        for i, want in ((0, SUB_REPORT_TEXT), (1, LATE_REPORT_BODY)):
            rep = page.locator("#msgs > details.sub-report").nth(i)
            was = rep.evaluate("(n) => n.open")
            rep.locator("[data-msg-copy]").click()
            assert last_copied(page) == want, f"report {i}"
            assert rep.evaluate("(n) => n.open") == was, "Copy opened or shut the report"

        # the Group Chat post
        page.locator("#msgs > .turn.grp-turn [data-msg-copy]").click()
        assert last_copied(page) == GROUP_POST_TEXT

        # right-click a user message: Copy message and Edit and resend
        page.locator("#msgs > .msg.user .m-user-txt").click(button="right")
        assert menu_items(page) == ["copy", "edit"], menu_items(page)
        assert page.locator("#msgs > .msg.user.msg-lp-hit").count() == 1, "the message the menu is for is marked"
        box = page.locator(".msg-menu").bounding_box()
        assert box and box["x"] >= 8 and box["x"] + box["width"] <= 1280 - 7, box
        page.locator(".msg-menu [data-msg-act='copy']").click()
        assert last_copied(page) == USER_TEXT
        assert page.locator(".msg-menu").count() == 0 and page.locator(".msg-lp-hit").count() == 0

        # right-click a code block: Copy message and Copy code block; no Edit on a reply
        page.locator(f"{REPLY} .code code").click(button="right")
        assert menu_items(page) == ["copy", "copy-code"], menu_items(page)
        page.locator(".msg-menu [data-msg-act='copy-code']").click()
        assert last_copied(page).strip() == CODE_TEXT

        # right-click the reply's words: Copy message copies the whole reply
        page.locator(f"{REPLY} > .prose p").last.click(button="right")
        assert menu_items(page) == ["copy"], menu_items(page)
        page.locator(".msg-menu [data-msg-act='copy']").click()
        assert last_copied(page) == REPLY_TEXT

        # a scroll somewhere else (the chat list, a file tree) leaves the menu alone; scrolling the chat (a reply
        # streaming in) moves the menu with its message, and closes it once the message has left the chat
        page.evaluate("""() => { const c = document.getElementById('conv');
          document.getElementById('msgs').style.paddingBottom = '2400px'; c.scrollTop = 0; }""")
        page.wait_for_timeout(120)
        page.locator("#msgs > .msg.user .m-user-txt").click(button="right")
        top0 = page.evaluate("() => document.querySelector('.msg-menu').getBoundingClientRect().top")
        page.evaluate("""() => { const n = document.getElementById('chatList');
          n.dispatchEvent(new Event('scroll')); }""")
        assert page.locator(".msg-menu").count() == 1, "a scroll in another panel closed the menu"
        page.evaluate("() => { document.getElementById('conv').scrollTop = 30; }")
        page.wait_for_function("(t0) => { const m = document.querySelector('.msg-menu'); return m && Math.abs(m.getBoundingClientRect().top - (t0 - 30)) < 1.5; }",
                               arg=top0, timeout=3000)
        page.evaluate("() => { document.getElementById('conv').scrollTop = 1800; }")
        page.wait_for_function("() => !document.querySelector('.msg-menu') && !document.querySelector('.msg-lp-hit')", timeout=3000)
        page.evaluate("""() => { document.getElementById('msgs').style.paddingBottom = '';
          const c = document.getElementById('conv'); c.scrollTop = c.scrollHeight; }""")
        page.wait_for_timeout(120)

        # an error message copies too
        page.locator("#msgs > .msg.error").click(button="right")
        page.locator(".msg-menu [data-msg-act='copy']").click()
        assert last_copied(page) == ERROR_TEXT

        # Escape closes the menu; so does a click elsewhere; right-clicking near the right edge keeps it on screen
        page.locator("#msgs > .msg.user .m-user-txt").click(button="right")
        page.keyboard.press("Escape")
        assert page.locator(".msg-menu").count() == 0, "Escape should close the menu"
        page.locator(f"{REPLY} > .prose p").last.click(button="right")
        page.mouse.click(5, 5)
        assert page.locator(".msg-menu").count() == 0, "a click elsewhere should close the menu"
        page.evaluate("""() => document.querySelector('#msgs > .msg.error').dispatchEvent(
          new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: innerWidth - 3, clientY: innerHeight - 3 }))""")
        box = page.locator(".msg-menu").bounding_box()
        assert box["x"] + box["width"] <= 1280 - 7 and box["y"] + box["height"] <= 900 - 7, f"menu off screen: {box}"
        page.keyboard.press("Escape")

        # right-click a button inside a message is the button's, not the menu's
        page.locator(f"{REPLY} [data-msg-copy]").click(button="right")
        assert page.locator(".msg-menu").count() == 0

        # right-click over selected text is left to the browser (its own menu copies the selection)
        opened = page.evaluate("""() => {
          const p = document.querySelector('#msgs > .turn:not(.grp-turn) > .prose p');
          const r = document.createRange(); r.selectNodeContents(p);
          const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r);
          const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 200, clientY: 200 });
          p.dispatchEvent(ev);
          sel.removeAllRanges();
          return ev.defaultPrevented;
        }""")
        assert not opened and page.locator(".msg-menu").count() == 0, "the menu took over a right-click on a selection"

        # no clipboard API (another device over plain http): the hidden-textarea fallback still copies
        page.evaluate("() => Object.defineProperty(window, 'isSecureContext', { configurable: true, value: false })")
        page.locator("#msgs > .msg.user [data-msg-copy]").click()
        assert last_copied(page) == USER_TEXT, "fallback copy failed"
        assert page.locator("textarea[readonly]").count() == 0, "the fallback textarea should be removed"
        page.locator(f"{REPLY} .code [data-copy]").click()
        assert last_copied(page).strip() == CODE_TEXT, "a code block's Copy should use the fallback too"

        # Edit and resend from the menu: the message goes back in the box, the chat is cut there
        open_chat(page, base, eid, "#msgs > .msg.user")
        page.locator("#msgs > .msg.user .m-user-txt").nth(1).click(button="right")
        page.locator(".msg-menu [data-msg-act='edit']").click()
        page.wait_for_function("() => document.getElementById('input').value === 'second question to edit'", timeout=5000)
        page.wait_for_function("() => document.querySelectorAll('#msgs > .msg.user').length === 1", timeout=5000)
        assert "first answer" in page.locator("#msgs").inner_text()
        assert "second answer" not in page.locator("#msgs").inner_text()

        assert not errs, f"[desktop] page errors: {errs}"
        print("[desktop] PASS")
    finally:
        ctx.close()


TOUCH = """([sel, kind, dx, dy]) => {
  const node = document.querySelector(sel);
  if (!node) throw new Error('missing ' + sel);
  const rect = node.getBoundingClientRect();
  const x = rect.left + Math.min(24, rect.width / 2) + dx, y = rect.top + Math.min(18, rect.height / 2) + dy;
  const touch = new Touch({ identifier: 1, target: node, clientX: x, clientY: y, pageX: x, pageY: y });
  const touches = kind === 'touchend' || kind === 'touchcancel' ? [] : [touch];
  const ev = new TouchEvent(kind, { bubbles: true, cancelable: true, touches, targetTouches: touches, changedTouches: [touch] });
  node.dispatchEvent(ev);
  return ev.defaultPrevented;
}"""


def check_phone(browser, base, cid):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    try:
        page = ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        open_chat(page, base, cid, "#msgs > .turn.grp-turn")

        def touch(sel, kind, dx=0, dy=0):
            return page.evaluate(TOUCH, [sel, kind, dx, dy])

        def hold(sel):
            touch(sel, "touchstart")
            page.wait_for_timeout(500)
            return touch(sel, "touchend")

        prose = f"{REPLY} > .prose p"
        # a short tap opens nothing
        touch(prose, "touchstart")
        page.wait_for_timeout(150)
        touch(prose, "touchend")
        page.wait_for_timeout(400)
        assert page.locator(".msg-menu").count() == 0, "a tap opened the menu"

        # press and hold a reply: the menu, at most the phone's width, with Copy message and Select part of the text
        prevented = hold(prose)
        assert prevented, "the touchend after a hold should be swallowed (no click on what is under the finger)"
        assert menu_items(page) == ["copy", "select"], menu_items(page)
        box = page.locator(".msg-menu").bounding_box()
        assert box["x"] >= 8 and box["x"] + box["width"] <= 390 - 7, f"menu off screen: {box}"
        page.locator(".msg-menu [data-msg-act='copy']").click()
        assert last_copied(page) == REPLY_TEXT
        assert page.locator(".msg-menu").count() == 0, "the menu stayed open after Copy"

        # a finger that moves is scrolling: no menu
        touch(prose, "touchstart")
        page.wait_for_timeout(140)
        touch(prose, "touchmove", 0, 26)
        page.wait_for_timeout(420)
        touch(prose, "touchend", 0, 26)
        assert page.locator(".msg-menu").count() == 0, "a drag opened the menu"

        # holding a button is the button's
        touch(f"{REPLY} [data-msg-copy]", "touchstart")
        page.wait_for_timeout(500)
        touch(f"{REPLY} [data-msg-copy]", "touchend")
        assert page.locator(".msg-menu").count() == 0, "holding a button opened the menu"

        # a user message: Copy, Edit and resend, Select part of the text
        hold("#msgs > .msg.user .m-user-txt")
        assert menu_items(page) == ["copy", "edit", "select"], menu_items(page)
        page.locator(".msg-menu [data-msg-act='copy']").click()
        assert last_copied(page) == USER_TEXT

        # a code block: Copy code block as well
        hold(f"{REPLY} .code code")
        assert "copy-code" in menu_items(page), menu_items(page)
        page.locator(".msg-menu [data-msg-act='copy-code']").click()
        assert last_copied(page).strip() == CODE_TEXT

        # Select part of the text: the hold menu stays off for a while, so the phone's own selection works
        hold("#msgs > .msg.user .m-user-txt")
        page.locator(".msg-menu [data-msg-act='select']").click()
        assert page.locator(".msg-menu").count() == 0
        assert "select" in (page.locator("#toast").inner_text() or "").lower()
        hold("#msgs > .msg.user .m-user-txt")
        assert page.locator(".msg-menu").count() == 0, "the menu opened during the 10 s selection time"
        # 10 s later (the clock moved on only for this hold: the app's own timers must not see it)
        page.evaluate("() => { window._realNow = Date.now; const t = Date.now; Date.now = () => t() + 11000; }")
        try:
            hold("#msgs > .msg.user .m-user-txt")
        finally:
            page.evaluate("() => { Date.now = window._realNow; }")
        assert page.locator(".msg-menu").count() == 1, "the menu should come back after 10 s"
        page.keyboard.press("Escape")

        # the Copy buttons on a phone
        page.locator("#msgs > .turn.grp-turn [data-msg-copy]").click()
        assert last_copied(page) == GROUP_POST_TEXT
        page.locator("#msgs > details.sub-report [data-msg-copy]").first.click()
        assert last_copied(page) == SUB_REPORT_TEXT
        page.wait_for_function("""() => {             // shown without a hover on a phone (after its fade-in)
          const n = document.querySelector('#msgs > .msg.user [data-msg-copy]');
          return n && parseFloat(getComputedStyle(n.closest('.msg-acts')).opacity) > 0.5;
        }""", timeout=3000)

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
    cid, eid = seed()
    httpd = server.ThreadingHTTPServer(("127.0.0.1", PORT), server.Handler)
    httpd.handle_error = lambda *a: None          # a page closed mid-request is not a failure
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{PORT}"
    try:
        with sync_playwright() as p:
            browser = launch(p)
            try:
                check_phone(browser, base, cid)
                check_desktop(browser, base, cid, eid)
            finally:
                browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
    print("PASS: Copy buttons and the message menu, on a wide window and a touch phone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
