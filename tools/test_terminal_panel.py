"""Tests for the right-hand Terminal tab (backend feed, live Bash output streaming, and UI wiring)."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testhome  # noqa: F401,E402  (first: a data folder of its own, never the live app's)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_TMP = tempfile.mkdtemp(prefix="flock_term_test_")      # folders the shell tests cd into

from harness import activity, config, store, terminal_feed, terminal_shell, tools  # noqa: E402

assert testhome.ok(config.DATA), f"Refusing to run against a non-test data folder: {config.DATA}"


class TestTerminalFeed(unittest.TestCase):
    def setUp(self):
        with terminal_feed._lock:
            terminal_feed._global.clear()
            terminal_feed._by_chat.clear()
            terminal_feed._call_meta.clear()
            terminal_feed._user_runs.clear()
        with terminal_shell._lock:
            terminal_shell._sessions.clear()

    def test_classification_and_formatting(self):
        self.assertEqual(terminal_feed.classify_tool("Bash"), "cmd")
        self.assertEqual(terminal_feed.classify_tool("run_command"), "cmd")
        self.assertEqual(terminal_feed.classify_tool("Edit"), "file")
        self.assertEqual(terminal_feed.classify_tool("read_file"), "file")
        self.assertEqual(terminal_feed.classify_tool("Agent"), "sub")
        self.assertEqual(terminal_feed.classify_tool("mcp__harness__harness_agent"), "sub")
        self.assertEqual(terminal_feed.classify_tool("mcp__search__web_search"), "tool")
        self.assertEqual(terminal_feed.classify_tool("Schedule"), "tool")

        kind, title, body = terminal_feed.format_tool_call("Bash", json.dumps({"command": "echo hello\necho world"}))
        self.assertEqual(kind, "cmd")
        self.assertEqual(title, "$ echo hello")
        self.assertIn("echo world", body)

    def test_record_and_snapshot_all_and_chat(self):
        c1 = store.create(project=str(ROOT), endpoint="test", title="Build API")
        c2 = store.create(project=str(ROOT), endpoint="test", title="Fix CSS")
        c1.append({"role": "user", "content": "Run unit tests"})
        c1.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "call_1", "name": "Bash", "arguments": json.dumps({"command": "pytest -q"})}],
        })
        c1.append({
            "role": "tool",
            "tool_call_id": "call_1",
            "name": "Bash",
            "content": "3 passed in 0.4s",
            "ui": {"exit": 0, "secs": 0.4},
        })

        # Live events across two chats + a subagent + an error
        terminal_feed.record(c1.id, {
            "type": "tool_start",
            "call": {"id": "call_live", "name": "Bash", "args": json.dumps({"command": "python run.py"})},
        })
        terminal_feed.record(c1.id, {
            "type": "tool_output",
            "call_id": "call_live",
            "chunk": "\x1b[32mListening on 8780\x1b[0m\n",
        })
        terminal_feed.record(c1.id, {
            "type": "sub",
            "call": "sub_1",
            "event": {"type": "sub_start", "description": "Audit tests", "model": "claude"},
        })
        terminal_feed.record(c2.id, {
            "type": "message",
            "message": {
                "role": "tool",
                "tool_call_id": "call_err",
                "name": "Bash",
                "content": "SyntaxError: bad token",
                "ui": {"exit": 1, "secs": 0.2},
            },
        })

        # Scope: this chat
        snap_chat = terminal_feed.snapshot(chat_id=c1.id, scope="chat")
        self.assertEqual(snap_chat["scope"], "chat")
        titles = [e["title"] for e in snap_chat["entries"]]
        self.assertTrue(any("$ pytest -q" in t for t in titles))
        self.assertTrue(any("Subagent started: Audit tests" in t for t in titles))
        # ANSI stripped from streamed output
        bodies = "\n".join(e.get("body", "") for e in snap_chat["entries"])
        self.assertIn("Listening on 8780", bodies)
        self.assertNotIn("\x1b[32m", bodies)

        # Scope: all chats
        snap_all = terminal_feed.snapshot(chat_id=c1.id, scope="all")
        self.assertEqual(snap_all["scope"], "all")
        chats_seen = {e["chat"] for e in snap_all["entries"]}
        self.assertIn(c1.id, chats_seen)
        self.assertIn(c2.id, chats_seen)
        errs = [e for e in snap_all["entries"] if e["kind"] == "err"]
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]["exit_code"], 1)

    def test_activity_active_steps_tail(self):
        log_path = Path(_TMP) / "live_cmd.log"
        log_path.write_text("line 1\n\x1b[31mline 2\x1b[0m\n", encoding="utf-8")
        activity.start("chat-tail", "k1", "Bash: python train.py", log=str(log_path))
        try:
            steps = activity.active_steps("chat-tail")
            self.assertEqual(len(steps), 1)
            self.assertEqual(steps[0]["id"], "k1")
            self.assertIn("line 2", steps[0].get("tail", ""))
            self.assertNotIn("\x1b[31m", steps[0].get("tail", ""))
        finally:
            activity.done("chat-tail", "k1")

    def test_live_bash_streaming_emits_tool_output(self):
        # Verify _wait_cmd tails out_f and emits tool_output chunks
        out_f = Path(_TMP) / "stream_out.txt"
        out_f.write_bytes(b"")
        emitted = []

        class FakeCtx:
            cancel = threading.Event()
            call_id = "call_stream_1"
            steer = None

            @staticmethod
            def emit(ev):
                emitted.append(ev)

        done = threading.Event()

        def writer():
            time.sleep(0.05)
            with open(out_f, "ab") as fh:
                fh.write(b"first live line\n")
                fh.flush()
            time.sleep(0.35)
            with open(out_f, "ab") as fh:
                fh.write(b"second live line\n")
                fh.flush()
            time.sleep(0.35)
            done.set()

        th = threading.Thread(target=writer, daemon=True)
        th.start()
        why, steered = tools._wait_cmd(
            FakeCtx(), lambda: not done.is_set(), lambda: None,
            time.time() - 1.0, 10, False, tick=0.05, out_f=out_f,
        )
        self.assertIsNone(why)
        self.assertFalse(steered)
        chunks = [e["chunk"] for e in emitted if e.get("type") == "tool_output"]
        joined = "".join(chunks)
        self.assertIn("first live line", joined)
        self.assertIn("second live line", joined)

    def test_live_output_keeps_a_split_character_whole(self):
        # a character whose bytes arrive in two reads (here an e-acute) streams as itself, not as two replacement marks
        out_f = Path(_TMP) / "stream_utf8.txt"
        out_f.write_bytes(b"")
        emitted = []

        class FakeCtx:
            cancel = threading.Event()
            call_id = "call_stream_utf8"
            steer = None

            @staticmethod
            def emit(ev):
                emitted.append(ev)

        done = threading.Event()

        def writer():
            with open(out_f, "ab") as fh:
                fh.write("caf".encode("utf-8") + "é".encode("utf-8")[:1])
                fh.flush()
            time.sleep(0.6)
            with open(out_f, "ab") as fh:
                fh.write("é".encode("utf-8")[1:] + b" ok\n")
                fh.flush()
            time.sleep(0.6)
            done.set()

        threading.Thread(target=writer, daemon=True).start()
        tools._wait_cmd(FakeCtx(), lambda: not done.is_set(), lambda: None, time.time() - 1.0, 10, False,
                        tick=0.05, out_f=out_f)
        chunks = [e["chunk"] for e in emitted if e.get("type") == "tool_output"]
        self.assertGreaterEqual(len(chunks), 2, chunks)          # it really came in two reads
        self.assertEqual("".join(chunks), "café ok\n")
        self.assertNotIn("�", "".join(chunks))

    def test_html_and_js_wired(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-tab="terminal"', html)
        self.assertIn('id="pane-terminal"', html)
        self.assertIn('id="termInput"', html)
        self.assertIn('id="termCwd"', html)
        self.assertIn('id="termFollowBtn"', html)
        self.assertIn('/static/terminal.js', html)
        js = (ROOT / "web" / "terminal.js").read_text(encoding="utf-8")
        self.assertIn("window.KCT", js)
        self.assertIn("/api/terminal/run", js)
        self.assertIn("/api/terminal/stdin", js)
        self.assertIn("/api/terminal/stop", js)

    def test_cwd_detection_and_model_follow(self):
        sub_a = Path(_TMP) / "alpha"
        sub_b = sub_a / "beta"
        sub_b.mkdir(parents=True, exist_ok=True)
        # Chained cd
        d = terminal_shell.extract_cmd_cwd("cd alpha && cd beta && ls", base_cwd=_TMP)
        self.assertEqual(Path(d).resolve(), sub_b.resolve())
        # PowerShell Set-Location
        d2 = terminal_shell.extract_cmd_cwd(f'Set-Location "{sub_a}"; Get-ChildItem', base_cwd=_TMP)
        self.assertEqual(Path(d2).resolve(), sub_a.resolve())
        # Explicit cwd arg
        d3 = terminal_shell.extract_cmd_cwd("pytest", base_cwd=_TMP, args={"cwd": str(sub_b)})
        self.assertEqual(Path(d3).resolve(), sub_b.resolve())

        c = store.create(project=_TMP, endpoint="test", title="CWD Follow")
        terminal_feed.record(c.id, {
            "type": "tool_start",
            "call": {"id": "c_cd", "name": "Bash", "args": json.dumps({"command": "cd alpha && dir"})},
        })
        st = terminal_shell.state(c.id)
        self.assertEqual(Path(st["model_cwd"]).resolve(), sub_a.resolve())
        self.assertEqual(Path(st["cwd"]).resolve(), sub_a.resolve())

        # Turn off follow_model: model cd updates model_cwd but keeps user's cwd
        terminal_shell.configure(c.id, follow_model=False)
        terminal_feed.record(c.id, {
            "type": "tool_start",
            "call": {"id": "c_cd2", "name": "Bash", "args": json.dumps({"command": "cd beta && dir"})},
        })
        st2 = terminal_shell.state(c.id)
        self.assertEqual(Path(st2["model_cwd"]).resolve(), sub_b.resolve())
        self.assertEqual(Path(st2["cwd"]).resolve(), sub_a.resolve())

    def test_interactive_shell_cd_stdin_and_stop(self):
        sub = Path(_TMP) / "worksub"
        sub.mkdir(parents=True, exist_ok=True)
        c = store.create(project=_TMP, endpoint="test", title="Interactive Shell")

        def wait_idle(timeout=15.0):
            deadline = time.time() + timeout
            while time.time() < deadline:
                if terminal_shell.state(c.id)["running"] is None:
                    return True
                time.sleep(0.05)
            return False

        # 1) Persistent cd across commands
        r1 = terminal_shell.run_command(c.id, "cd worksub")
        self.assertTrue(r1["ok"])
        self.assertTrue(wait_idle(), "cd command did not finish")
        self.assertEqual(Path(terminal_shell.state(c.id)["cwd"]).resolve(), sub.resolve())

        # 2) Interactive stdin forwarding
        py = sys.executable.replace("\\", "/")
        r2 = terminal_shell.run_command(
            c.id,
            f'& "{py}" -c "import sys; print(\'ASK\', flush=True); line = sys.stdin.readline().strip(); print(\'GOT:\' + line, flush=True)"'
            if terminal_shell.state(c.id)["shell"] in ("pwsh", "powershell")
            else f'"{py}" -c "import sys; print(\'ASK\', flush=True); line = sys.stdin.readline().strip(); print(\'GOT:\' + line, flush=True)"',
        )
        self.assertTrue(r2["ok"])
        # Wait briefly for ASK then write stdin
        deadline = time.time() + 10
        while time.time() < deadline:
            snap = terminal_feed.snapshot(chat_id=c.id, scope="chat")
            if any("ASK" in (e.get("body") or "") for e in snap["entries"] if e.get("call_id") == r2["run_id"]):
                break
            time.sleep(0.05)
        terminal_shell.send_stdin(c.id, "hello-there\n")
        self.assertTrue(wait_idle(), "stdin command did not finish")
        snap = terminal_feed.snapshot(chat_id=c.id, scope="chat")
        rec2 = next((e for e in snap["entries"] if e.get("call_id") == r2["run_id"]), None)
        self.assertIsNotNone(rec2)
        self.assertIn("GOT:hello-there", rec2.get("body", ""))
        self.assertEqual(rec2.get("exit_code"), 0)

        # 3) Stop / Ctrl+C tree-kill on a long-running command
        r3 = terminal_shell.run_command(
            c.id,
            f'& "{py}" -c "import time; print(\'SLEEPING\', flush=True); time.sleep(30)"'
            if terminal_shell.state(c.id)["shell"] in ("pwsh", "powershell")
            else f'"{py}" -c "import time; print(\'SLEEPING\', flush=True); time.sleep(30)"',
        )
        deadline = time.time() + 10
        while time.time() < deadline:
            snap = terminal_feed.snapshot(chat_id=c.id, scope="chat")
            if any("SLEEPING" in (e.get("body") or "") for e in snap["entries"] if e.get("call_id") == r3["run_id"]):
                break
            time.sleep(0.05)
        stop_res = terminal_shell.stop_command(c.id)
        self.assertTrue(stop_res["stopped"])
        self.assertTrue(wait_idle(timeout=10), "stopped command did not exit")
        snap3 = terminal_feed.snapshot(chat_id=c.id, scope="chat")
        rec3 = next((e for e in snap3["entries"] if e.get("call_id") == r3["run_id"]), None)
        self.assertIsNotNone(rec3)
        self.assertEqual(rec3.get("exit_code"), 130)
        self.assertIn("interrupted", rec3.get("body", ""))

    def test_tab_autocomplete_paths_spaces_and_commands(self):
        base = Path(_TMP) / "comp_root"
        (base / "My Folder").mkdir(parents=True, exist_ok=True)
        (base / "shared_one.txt").write_text("1", encoding="utf-8")
        (base / "shared_two.txt").write_text("2", encoding="utf-8")
        (base / "unique_dir").mkdir(parents=True, exist_ok=True)
        c = store.create(project=str(base), endpoint="test", title="Autocomplete")

        sep = "\\" if os.name == "nt" else "/"       # pwsh on Windows completes with \, a Unix shell with /

        # 1) Unique directory completion for cd (dir-only)
        r_dir = terminal_shell.complete(c.id, line="cd uniq", cursor=7, shell="pwsh")
        self.assertEqual(len(r_dir["candidates"]), 1)
        self.assertEqual(r_dir["candidates"][0]["kind"], "dir")
        self.assertEqual(r_dir["candidates"][0]["insert"], "unique_dir" + sep)

        # 2) Directory with spaces gets cleanly quoted
        r_sp = terminal_shell.complete(c.id, line="cd My", cursor=5, shell="pwsh")
        self.assertEqual(len(r_sp["candidates"]), 1)
        self.assertEqual(r_sp["candidates"][0]["insert"], '"My Folder' + sep + '"')

        # 3) Multiple matches return longest common prefix
        r_multi = terminal_shell.complete(c.id, line="cat sh", cursor=6, shell="pwsh")
        self.assertEqual(len(r_multi["candidates"]), 2)
        self.assertEqual(r_multi["common"], "shared_")

        # 4) First-token command completion
        r_cmd = terminal_shell.complete(c.id, line="pyth", cursor=4, shell="pwsh")
        labels = [x["label"].lower() for x in r_cmd["candidates"]]
        self.assertTrue(any(x.startswith("python") for x in labels), labels[:20])


if __name__ == "__main__":
    unittest.main()
