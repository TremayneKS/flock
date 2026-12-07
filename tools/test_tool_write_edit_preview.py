"""Write / Edit / Read tool boxes in a chat (headless Chrome).

Each engine names its tool arguments differently: Claude and the OpenAI-style engines use file_path / content /
old_string / new_string / command, Neon uses Path / Content / Target / Replacement / Edits / CommandLine. Checks, for
both kinds:
- the collapsed row shows the file name and the +added -removed line counts, from the call itself when the result has
  no diff (Neon's Write and Edit return "{}");
- an open Write shows the path and the written text, a long one cut short with a "Show all N lines" button;
- an open Edit shows the change as a red/green diff (one @@ header per edit for a multi-edit);
- a Write or Edit that worked and said nothing ("{}") shows no empty Result box;
- a Read shows its start line, a shell call its command.

Runs in its own data folder on a free port; never touches a running app.

    python -X utf8 tools/test_tool_write_edit_preview.py
"""
import json
import os
import socket
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testhome  # noqa: F401,E402  (first: a data folder of its own, never the live app's)

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = Path(tempfile.mkdtemp(prefix="kch-toolbox-ws-"))
os.environ["KCH_WORKSPACE"] = str(WORKSPACE)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()                  # before harness is imported: the server only answers on the port it was set up for
for k in ("FLOCK_PORT", "NEST_PORT", "RAVEN_PORT"):
    os.environ.pop(k, None)
os.environ["KCH_PORT"] = str(PORT)

from harness import config, sections, server, store  # noqa: E402

assert testhome.ok(config.DATA), f"Refusing to run against a non-test data folder: {config.DATA}"
assert config.PORT == PORT


def seed():
    config.update(lambda c: c.update({
        "endpoint": "local",
        "endpoints": [{"id": "local", "name": "Local", "kind": "openai", "base": "http://127.0.0.1:1/v1", "model": "m"}],
    }))
    store.add_project(str(WORKSPACE), "toolbox")
    sections._ensure()
    c = store.create(str(WORKSPACE), "local", title="Tool boxes")
    notes = WORKSPACE / "notes"
    long_content = "\n".join(f"line {i:02d}: written payload check" for i in range(1, 51))
    c.append({"id": "u1", "role": "user", "content": "Update the scripts"})
    c.append({
        "id": "a1", "role": "assistant", "endpoint": "local", "content": "",
        "tool_calls": [
            # Neon's keys: a 50-line Write that returns "{}" (no diff): a preview and Show all
            {"id": "neon_write", "name": "Write", "arguments": json.dumps({
                "Path": str(notes / "draft_report.md"), "Content": long_content})},
            # Neon's Edit with Target / Replacement, returning "{}"
            {"id": "neon_edit", "name": "Edit", "arguments": json.dumps({
                "Path": str(notes / "draft_report.md"),
                "Target": "old title line\nold subtitle",
                "Replacement": "new title line\nnew subtitle\nadded summary line"})},
            # Neon's multi-edit (an Edits list)
            {"id": "neon_multi", "name": "Edit", "arguments": json.dumps({
                "Path": str(notes / "multi.py"),
                "Edits": [{"Target": "a = 1", "Replacement": "a = 2"}, {"Target": "b = 3", "Replacement": "b = 4"}]})},
            # Neon's Read with Path + StartLine
            {"id": "neon_read", "name": "Read", "arguments": json.dumps({
                "Path": str(notes / "draft_report.md"), "StartLine": 12})},
            # Neon's shell call
            {"id": "neon_cmd", "name": "run_command", "arguments": json.dumps({"CommandLine": "echo neon-shell"})},
            # the lowercase keys (Claude, the OpenAI-style engines): Bash, and Write + Edit without a diff in the result
            {"id": "lc_cmd", "name": "Bash", "arguments": json.dumps({"command": "echo lower-shell"})},
            {"id": "lc_write", "name": "Write", "arguments": json.dumps({
                "file_path": str(notes / "lower.txt"), "content": "hello lowercase\nsecond line"})},
            {"id": "lc_edit", "name": "Edit", "arguments": json.dumps({
                "file_path": str(notes / "lower.txt"), "old_string": "hello lowercase", "new_string": "hello updated"})},
            # an Edit whose result carries the app's own diff: that diff wins over the one made from the call
            {"id": "ui_edit", "name": "Edit", "arguments": json.dumps({
                "file_path": str(notes / "ui.txt"), "old_string": "x", "new_string": "y"})},
            # a failed Write keeps its Result box
            {"id": "bad_write", "name": "Write", "arguments": json.dumps({
                "file_path": str(notes / "locked.txt"), "content": "nope"})},
        ],
    })
    c.append({"id": "t1", "role": "tool", "tool_call_id": "neon_write", "name": "Write", "content": "{}", "ok": True})
    c.append({"id": "t2", "role": "tool", "tool_call_id": "neon_edit", "name": "Edit", "content": "{}", "ok": True})
    c.append({"id": "t3", "role": "tool", "tool_call_id": "neon_multi", "name": "Edit", "content": "{}", "ok": True})
    c.append({"id": "t4", "role": "tool", "tool_call_id": "neon_read", "name": "Read", "content": "line 12 text", "ok": True})
    c.append({"id": "t5", "role": "tool", "tool_call_id": "neon_cmd", "name": "run_command", "content": "neon-shell", "ok": True})
    c.append({"id": "t5b", "role": "tool", "tool_call_id": "lc_cmd", "name": "Bash", "content": "lower-shell", "ok": True})
    c.append({"id": "t6", "role": "tool", "tool_call_id": "lc_write", "name": "Write", "content": "Wrote 2 lines", "ok": True})
    c.append({"id": "t7", "role": "tool", "tool_call_id": "lc_edit", "name": "Edit", "content": "", "ok": True})
    c.append({"id": "t8", "role": "tool", "tool_call_id": "ui_edit", "name": "Edit", "content": "", "ok": True,
              "ui": {"diff": "@@ -1,2 +1,3 @@\n-from result one\n+from result one\n+from result two\n+from result three"}})
    c.append({"id": "t9", "role": "tool", "tool_call_id": "bad_write", "name": "Write", "content": "Permission denied", "ok": False})
    c.append({"id": "a2", "role": "assistant", "endpoint": "local", "content": "All files updated."})
    return c.id


def launch(p):
    for kw in ({"channel": "chrome"}, {"channel": "msedge"}, {}):
        try:
            return p.chromium.launch(headless=True, **kw)
        except Exception:
            continue
    raise RuntimeError("No Chrome, Edge or Chromium for Playwright")


def check(page, base, cid):
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base, wait_until="domcontentloaded", timeout=20000)
    page.wait_for_function("() => window.KCH && window.KCH.openChat", timeout=15000)
    page.evaluate("(p) => window.KCH.setProject && window.KCH.setProject(p)", str(WORKSPACE))
    page.evaluate("(id) => window.KCH.openChat(id)", cid)
    page.wait_for_selector(".acts-head", timeout=10000)
    page.locator(".acts-head").first.click()
    page.wait_for_selector('.tool[data-id="neon_write"]', timeout=5000)

    rows = page.evaluate("""() => {
      const out = {};
      for (const r of document.querySelectorAll('.tool[data-id]')) out[r.dataset.id] = {
        arg: r.querySelector('.arg')?.textContent?.trim() || '',
        meta: r.querySelector('.meta')?.textContent?.trim() || '',
        ico: r.querySelector('.ico')?.innerHTML || '',
      };
      return out;
    }""")
    print("[rows]", json.dumps(rows, indent=1)[:1600])
    r = rows["neon_write"]
    assert "draft_report.md" in r["arg"] and "+50" in r["meta"], f"Neon Write row: {r}"
    r = rows["neon_edit"]
    assert "draft_report.md" in r["arg"] and "+3" in r["meta"] and "−2" in r["meta"], f"Neon Edit row: {r}"
    r = rows["neon_multi"]
    assert "multi.py" in r["arg"] and "+2" in r["meta"] and "−2" in r["meta"], f"Neon multi-edit row: {r}"
    assert "draft_report.md:12" in rows["neon_read"]["arg"], f"Neon Read row: {rows['neon_read']}"
    assert rows["neon_cmd"]["arg"] == "$ echo neon-shell", f"Neon shell row: {rows['neon_cmd']}"
    assert rows["lc_cmd"]["arg"] == "$ echo lower-shell", f"Bash row: {rows['lc_cmd']}"
    # the shell, Write, Edit and Read icons are the shared ones, whatever the engine called the tool
    assert rows["neon_cmd"]["ico"] == rows["lc_cmd"]["ico"], "run_command should get the shell icon"
    assert rows["neon_write"]["ico"] == rows["lc_write"]["ico"] and rows["neon_edit"]["ico"] == rows["lc_edit"]["ico"]
    assert len({rows[k]["ico"] for k in ("lc_cmd", "lc_write", "lc_edit", "neon_read")}) == 4, "four different icons"
    r = rows["lc_write"]
    assert "lower.txt" in r["arg"] and "+2" in r["meta"], f"lowercase Write row: {r}"
    r = rows["lc_edit"]
    assert "lower.txt" in r["arg"] and "+1" in r["meta"] and "−1" in r["meta"], f"lowercase Edit row: {r}"
    r = rows["ui_edit"]
    assert "+3" in r["meta"] and "−1" in r["meta"], f"an Edit's own result diff should set its counts: {r}"

    def detail(tid):
        page.locator(f'.tool[data-id="{tid}"] > .row').click()
        return page.evaluate("""(id) => {
          const d = document.querySelector(`.tool[data-id="${id}"] .detail`);
          return {
            path: d.querySelector('.detail-path')?.textContent || '',
            pres: [...d.querySelectorAll('pre')].map((n) => n.textContent),
            more: d.querySelector('.detail-more')?.textContent || '',
            labels: [...d.querySelectorAll('.lbl')].map((n) => n.textContent.trim()),
            del: [...d.querySelectorAll('.diff .d')].map((n) => n.textContent),
            add: [...d.querySelectorAll('.diff .a')].map((n) => n.textContent),
            hunks: [...d.querySelectorAll('.diff .h')].map((n) => n.textContent),
          };
        }""", tid)

    nw = detail("neon_write")
    print("[neon_write]", nw["path"], nw["labels"], nw["more"])
    assert "draft_report.md" in nw["path"], nw
    assert "Written (50 lines)" in nw["labels"], nw["labels"]
    assert "line 01: written payload check" in nw["pres"][0]
    assert "line 50: written payload check" not in nw["pres"][0], "a long Write should show a preview first"
    assert nw["more"] == "Show all 50 lines", nw["more"]
    assert "Result" not in nw["labels"], "a Write that returned {} should show no Result box"
    page.locator('.tool[data-id="neon_write"] .detail-more').click()
    assert "line 50: written payload check" in page.locator('.tool[data-id="neon_write"] .detail pre').first.inner_text()
    assert page.locator('.tool[data-id="neon_write"] .detail-more').inner_text() == "Show less"
    page.locator('.tool[data-id="neon_write"] .detail-more').click()
    assert "line 50" not in page.locator('.tool[data-id="neon_write"] .detail pre').first.inner_text()
    assert page.locator('.tool[data-id="neon_write"]').evaluate("(n) => n.classList.contains('open')"), \
        "Show all / Show less must not close the box"

    ne = detail("neon_edit")
    print("[neon_edit]", ne)
    assert ne["del"] == ["-old title line", "-old subtitle"], ne["del"]
    assert ne["add"] == ["+new title line", "+new subtitle", "+added summary line"], ne["add"]
    assert "Result" not in ne["labels"] and "Change" in ne["labels"]

    nm = detail("neon_multi")
    assert nm["hunks"] == ["@@ edit 1 @@", "@@ edit 2 @@"], nm
    assert nm["add"] == ["+a = 2", "+b = 4"] and nm["del"] == ["-a = 1", "-b = 3"], nm

    nr = detail("neon_read")
    assert "Input" in nr["labels"] and "Result" in nr["labels"] and "line 12 text" in nr["pres"][-1], nr

    nc = detail("neon_cmd")
    assert nc["labels"][0] == "Command" and nc["pres"][0] == "echo neon-shell", nc

    lw = detail("lc_write")
    assert "hello lowercase" in lw["pres"][0] and lw["more"] == "", lw
    assert "Result" in lw["labels"] and "Wrote 2 lines" in lw["pres"][-1], "a Write that said something keeps it"

    le = detail("lc_edit")
    assert le["del"] == ["-hello lowercase"] and le["add"] == ["+hello updated"], le
    assert "Result" not in le["labels"], le["labels"]

    ue = detail("ui_edit")
    assert ue["add"] == ["+from result one", "+from result two", "+from result three"], ue
    assert not any("x" == s[1:] for s in ue["del"]), "the result's diff should win over the call's"

    bw = detail("bad_write")
    assert "Result" in bw["labels"] and "Permission denied" in bw["pres"][-1], f"a failed Write keeps its Result: {bw}"

    assert not errs, f"page errors: {errs}"


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIP: playwright is not installed")
        return 0
    cid = seed()
    port = PORT
    httpd = server.ThreadingHTTPServer(("127.0.0.1", port), server.Handler)
    httpd.handle_error = lambda *a: None          # a page closed mid-request is not a failure
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        with sync_playwright() as p:
            browser = launch(p)
            try:
                for vp in ({"width": 1280, "height": 860}, {"width": 400, "height": 820}):
                    ctx = browser.new_context(viewport=vp)
                    try:
                        check(ctx.new_page(), base, cid)
                        print(f"[{vp['width']}px] PASS")
                    finally:
                        ctx.close()
            finally:
                browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
    print("PASS: Write / Edit / Read / shell tool boxes for Neon's and the lowercase argument names.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
