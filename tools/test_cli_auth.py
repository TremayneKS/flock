#!/usr/bin/env python3
"""End-to-end tests for Flock's one-click CLI install/sign-in and API key onboarding.

Covers:
1. Auth URL, device code, ANSI stripping, and secret redaction helpers.
2. Live CLI status pills: Not installed -> Install -> Needs sign-in -> Sign in (OAuth URL + device code) -> Ready,
   for both Claude Code CLI and Codex CLI, using isolated temp mock executables (never touches real user accounts).
3. Cancel in-progress sign-in and graceful error when npm is missing.
4. Direct Anthropic API preset alongside OpenAI, Gemini, DeepSeek, and OpenRouter in /api/presets (with key_url and
   env_key_present without leaking secrets).
5. HTTP API routes (/api/cli/status, /api/cli/install, /api/cli/login, /api/cli/cancel, /api/cli/connect),
   X-Flock-App guard enforcement, /api/endpoints/health, and non-blocking /api/endpoints/statuses.

    python -X utf8 tools/test_cli_auth.py
"""
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testhome  # noqa: F401,E402

TMP = Path(tempfile.mkdtemp(prefix="kch-cli-auth-"))
os.environ["KCH_HOME"] = str(TMP / "home")
os.environ["KCH_PROFILE"] = str(TMP / "no-profile.json")
os.environ["ANTHROPIC_API_KEY"] = "sk-ant-test-env-0000000000000000000000000000"  # publish-scan: ok

from harness import cli_auth, config, osutil, presets, providers, server  # noqa: E402


def _make_cmd_wrapper(folder, name, py_script):
    """Create a cross-platform executable wrapper (.cmd on Windows, sh script on POSIX) that runs py_script."""
    script_path = folder / f"{name}_impl.py"
    script_path.write_text(py_script, encoding="utf-8")
    if os.name == "nt":
        wrapper = folder / f"{name}.cmd"
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" -X utf8 "{script_path}" %*\r\n', encoding="utf-8")
        return str(wrapper)
    wrapper = folder / name
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" -X utf8 "{script_path}" "$@"\n', encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    return str(wrapper)


FAKE_CLAUDE_PY = r'''
import json, os, sys, time
from pathlib import Path

state_file = Path(os.environ["MOCK_CLI_STATE"]) / "claude_logged_in"
args = sys.argv[1:]

if args[:2] == ["auth", "status"]:
    if state_file.exists():
        print(json.dumps({
            "loggedIn": True,
            "authMethod": "claude.ai",
            "subscriptionType": "max",
            "email": "tester@example.com",
        }))
        sys.exit(0)
    print(json.dumps({"loggedIn": False}))
    sys.exit(1)

if args[:2] == ["auth", "login"]:
    mode = os.environ.get("MOCK_LOGIN_MODE", "fast")
    print("\x1b[32mOpening browser to sign in...\x1b[0m", flush=True)
    print("If your browser did not open, visit: https://claude.ai/oauth/authorize?client_id=test&state=xyz", flush=True)
    if mode == "hang":
        time.sleep(15)
        sys.exit(1)
    time.sleep(0.35)
    state_file.write_text("ok", encoding="utf-8")
    print("Login successful.", flush=True)
    sys.exit(0)

print("unknown args", args, file=sys.stderr)
sys.exit(2)
'''

FAKE_CODEX_PY = r'''
import os, sys, time
from pathlib import Path

state_file = Path(os.environ["MOCK_CLI_STATE"]) / "codex_logged_in"
args = sys.argv[1:]

if args[:2] == ["login", "status"]:
    if state_file.exists():
        print("Logged in using ChatGPT")
        sys.exit(0)
    print("Not logged in", file=sys.stderr)
    sys.exit(1)

if args[:1] == ["login"]:
    if "--device-auth" in args:
        print("Open this URL in your browser: https://auth.openai.com/codex/device", flush=True)
        print("Enter this one-time code: ABCD-7890", flush=True)
    else:
        print("Starting local callback server...", flush=True)
        print("Authorize at https://auth.openai.com/oauth/authorize?scope=openid", flush=True)
    time.sleep(0.35)
    state_file.write_text("ok", encoding="utf-8")
    print("Successfully logged in.", flush=True)
    sys.exit(0)

sys.exit(2)
'''

FAKE_NPM_PY = r'''
import os, sys, time
from pathlib import Path

args = sys.argv[1:]
pkg = args[-1] if args else ""
print(f"npm info resolving {pkg}", flush=True)
time.sleep(0.15)
marker_dir = Path(os.environ["MOCK_CLI_STATE"])
if "claude-code" in pkg:
    (marker_dir / "claude_installed").write_text("1", encoding="utf-8")
elif "codex" in pkg:
    (marker_dir / "codex_installed").write_text("1", encoding="utf-8")
print(f"added 1 package ({pkg})", flush=True)
sys.exit(0)
'''


class TestCliAuthUnit(unittest.TestCase):
    def test_parse_auth_hints_oauth_and_device_code(self):
        sample_claude = "\x1b[1mOpen this link:\x1b[0m https://claude.ai/oauth/authorize?code_challenge=abc123.\n"
        url, code = cli_auth.parse_auth_hints(sample_claude)
        self.assertEqual(url, "https://claude.ai/oauth/authorize?code_challenge=abc123")
        self.assertEqual(code, "")

        sample_device = (
            "Visit https://docs.openai.com/codex for docs.\n"
            "Then sign in at https://auth.openai.com/codex/device\n"
            "Enter the one-time code: WXYZ-4829\n"
        )
        url2, code2 = cli_auth.parse_auth_hints(sample_device)
        self.assertEqual(url2, "https://auth.openai.com/codex/device")
        self.assertEqual(code2, "WXYZ-4829")

        # Bare date-like numeric line must not be misread as a device code
        _, no_code = cli_auth.parse_auth_hints("Timestamp:\n2026-1207\n")
        self.assertEqual(no_code, "")

    def test_sanitize_line_redacts_secrets(self):
        raw = "\x1b[31mToken sk-ant-secretvalue1234567890abcdef and Bearer abcdefghijklmnopqrstuvwx\x1b[0m"  # publish-scan: ok
        clean = cli_auth.sanitize_line(raw)
        self.assertNotIn("sk-ant-secretvalue", clean)
        self.assertNotIn("abcdefghijklmnopqrstuvwx", clean)
        self.assertIn("[redacted]", clean)


class TestCliAuthE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin_dir = TMP / "mock-bin"
        cls.state_dir = TMP / "mock-state"
        cls.bin_dir.mkdir(parents=True, exist_ok=True)
        cls.state_dir.mkdir(parents=True, exist_ok=True)
        os.environ["MOCK_CLI_STATE"] = str(cls.state_dir)

        cls.fake_claude = _make_cmd_wrapper(cls.bin_dir, "claude", FAKE_CLAUDE_PY)
        cls.fake_codex = _make_cmd_wrapper(cls.bin_dir, "codex", FAKE_CODEX_PY)
        cls.fake_npm = _make_cmd_wrapper(cls.bin_dir, "npm", FAKE_NPM_PY)

        # Patch config.HOME to an isolated folder so real ~/.claude and ~/.codex files never interfere
        cls.fake_home = TMP / "fake-home"
        cls.fake_home.mkdir(parents=True, exist_ok=True)

        cls.patches = [
            mock.patch.object(config, "HOME", cls.fake_home),
            mock.patch.object(
                config, "claude_exe",
                side_effect=lambda: cls.fake_claude if (cls.state_dir / "claude_installed").exists() else "",
            ),
            mock.patch.object(
                config, "codex_exe",
                side_effect=lambda: cls.fake_codex if (cls.state_dir / "codex_installed").exists() else "",
            ),
            mock.patch.object(osutil, "npm", side_effect=lambda: cls.fake_npm),
        ]
        for p in cls.patches:
            p.start()

        cli_auth.invalidate_cache()
        config.load()

        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        server.ALLOWED_HOSTS.add(f"127.0.0.1:{cls.port}")
        server.ALLOWED_ORIGINS.add(cls.base)
        cls.srv_thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.srv_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for p in cls.patches:
            p.stop()

    def _get(self, path):
        req = urllib.request.Request(self.base + path)
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))

    def _post(self, path, data, with_header=True):
        hdrs = {"Content-Type": "application/json", "Origin": self.base}
        if with_header:
            hdrs["X-Flock-App"] = "1"
        req = urllib.request.Request(self.base + path, data=json.dumps(data).encode("utf-8"), headers=hdrs, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                body = json.loads(raw)
            except ValueError:
                body = {"raw": raw}
            return e.code, body

    def _wait_job_done(self, tool, timeout=10.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            _, res = self._get(f"/api/cli/status?tool={tool}")
            last = res["status"]
            if not (last.get("job") and last["job"].get("running")):
                return last
            time.sleep(0.1)
        return last

    def test_01_presets_include_anthropic_and_major_api_keys_plus_cli_status(self):
        code, res = self._get("/api/presets")
        self.assertEqual(code, 200)
        by_id = {p["preset"]: p for p in res["presets"]}
        for pid in ("anthropic", "openai", "gemini", "deepseek", "openrouter", "claude-plan", "chatgpt-plan"):
            self.assertIn(pid, by_id, f"missing preset {pid}")
        self.assertEqual(by_id["anthropic"]["kind"], "anthropic")
        self.assertTrue(by_id["anthropic"]["env_key_present"])
        self.assertTrue(by_id["anthropic"].get("key_url", "").startswith("https://"))
        # Secret value must never leak
        self.assertNotIn("sk-ant-test-env", json.dumps(res))
        # Fast CLI statuses present on /api/presets
        self.assertIn("cli", res)
        self.assertEqual(res["cli"]["claude"]["pill"], "Not installed")
        self.assertEqual(res["cli"]["codex"]["pill"], "Not installed")

    def test_02_post_guard_enforced(self):
        code, _ = self._post("/api/cli/install", {"tool": "claude"}, with_header=False)
        self.assertEqual(code, 403)
        code2, _ = self._post("/api/cli/login", {"tool": "claude"}, with_header=False)
        self.assertEqual(code2, 403)

    def test_03_claude_not_installed_to_install_to_signin_to_ready(self):
        # 1. Starts Not installed
        code, res = self._get("/api/cli/status?tool=claude&fresh=1")
        self.assertEqual(code, 200)
        st = res["status"]
        self.assertEqual(st["state"], "not_installed")
        self.assertEqual(st["pill"], "Not installed")

        # 2. One-click Install via npm
        code, res = self._post("/api/cli/install", {"tool": "claude"})
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        st = self._wait_job_done("claude")
        self.assertEqual(st["state"], "needs_signin")
        self.assertEqual(st["pill"], "Needs sign-in")
        self.assertTrue(st["installed"])
        self.assertTrue(st["endpoint_connected"])

        # Health check should report needs_signin while logged out
        _, h = self._get(f"/api/endpoints/health?id={st['endpoint_id']}")
        self.assertFalse(h["ok"])
        self.assertEqual(h["state"], "needs_signin")

        # 3. One-click Sign in -> captures OAuth URL and flips to Ready automatically
        code, res = self._post("/api/cli/login", {"tool": "claude", "method": "browser"})
        self.assertEqual(code, 200)
        st = self._wait_job_done("claude")
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["pill"], "Ready")
        self.assertTrue(st["signed_in"])
        self.assertIn("https://claude.ai/oauth/authorize", st["job"]["auth_url"])

        # Health check now reports ok=True, state=ready
        _, h2 = self._get(f"/api/endpoints/health?id={st['endpoint_id']}")
        self.assertTrue(h2["ok"])
        self.assertEqual(h2["state"], "ready")

    def test_04_codex_install_and_device_code_signin(self):
        code, res = self._post("/api/cli/install", {"tool": "codex"})
        self.assertEqual(code, 200)
        st = self._wait_job_done("codex")
        self.assertEqual(st["state"], "needs_signin")
        self.assertEqual(st["pill"], "Needs sign-in")

        code, res = self._post("/api/cli/login", {"tool": "codex", "method": "device"})
        self.assertEqual(code, 200)
        st = self._wait_job_done("codex")
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["pill"], "Ready")
        self.assertEqual(st["job"]["auth_url"], "https://auth.openai.com/codex/device")
        self.assertEqual(st["job"]["device_code"], "ABCD-7890")
        self.assertIn("Logged in using ChatGPT", st["detail"])

        # One-click connect activates Codex as default endpoint
        code, conn = self._post("/api/cli/connect", {"tool": "codex", "set_default": True})
        self.assertEqual(code, 200)
        self.assertEqual(conn["config"]["endpoint"], conn["id"])

    def test_05_cancel_running_signin_and_missing_npm_error(self):
        (self.state_dir / "claude_logged_in").unlink(missing_ok=True)
        cli_auth.invalidate_cache("claude")
        with mock.patch.dict(os.environ, {"MOCK_LOGIN_MODE": "hang"}):
            code, _ = self._post("/api/cli/login", {"tool": "claude"})
            self.assertEqual(code, 200)
            # Wait briefly until auth URL appears while still running
            deadline = time.time() + 4.0
            seen_url = ""
            while time.time() < deadline:
                _, cur = self._get("/api/cli/status?tool=claude")
                seen_url = (cur["status"].get("job") or {}).get("auth_url") or ""
                if seen_url:
                    break
                time.sleep(0.05)
            self.assertIn("https://claude.ai/oauth/authorize", seen_url)
            code, res = self._post("/api/cli/cancel", {"tool": "claude"})
            self.assertEqual(code, 200)
            self.assertFalse((res["status"].get("job") or {}).get("running"))

        with mock.patch.object(osutil, "npm", return_value=""):
            code, res = self._post("/api/cli/install", {"tool": "claude"})
            self.assertEqual(code, 400)
            self.assertIn("Node.js", res["error"])

    def test_06_endpoints_statuses_fast_and_has_pills(self):
        t0 = time.perf_counter()
        code, res = self._get("/api/endpoints/statuses")
        dt_ms = (time.perf_counter() - t0) * 1000
        self.assertEqual(code, 200)
        self.assertLess(dt_ms, 250, f"/api/endpoints/statuses took {dt_ms:.1f} ms")
        sts = res["statuses"]
        self.assertIn("chatgpt", sts)
        self.assertEqual(sts["chatgpt"]["pill"], "Ready")

    def test_07_browser_quick_connect_and_settings_ui(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed")

        # Reset mock CLIs and config to fresh first-run state (0 endpoints, neither CLI installed)
        for name in ("claude_installed", "claude_logged_in", "codex_installed", "codex_logged_in"):
            (self.state_dir / name).unlink(missing_ok=True)
        cli_auth.invalidate_cache()
        config.update(lambda c: c.update(endpoints=[], endpoint=""))

        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome")
            try:
                ctx = browser.new_context(viewport={"width": 1280, "height": 840}, color_scheme="dark")
                page = ctx.new_page()
                errs = []
                page.on("pageerror", lambda e: errs.append(str(e)))
                page.goto(self.base + "/", wait_until="domcontentloaded")
                page.wait_for_selector(".qc-card .cli-card", timeout=10000)

                # Both CLI account cards render with "Not installed" pills + Install buttons
                pills = page.locator(".qc-card .cli-pill").all_text_contents()
                self.assertEqual(pills, ["Not installed", "Not installed"])

                # Featured API key pills include Anthropic API alongside OpenAI, Gemini, DeepSeek, OpenRouter
                api_pills = [t.strip() for t in page.locator(".qc-card .qc-pill").all_text_contents()]
                for expected in ("Anthropic API", "OpenAI API", "Gemini", "DeepSeek", "OpenRouter"):
                    self.assertTrue(any(expected in t for t in api_pills), f"missing {expected} in {api_pills}")
                self.assertTrue(page.locator(".qc-card .qc-env").is_visible())
                self.assertTrue(page.locator(".qc-card .qc-keylink").is_visible())

                # One-click Install on Claude inside Quick Connect -> flips to Needs sign-in
                claude_card = page.locator(".qc-card .cli-card").first
                claude_card.locator("button", has_text="Install").click()
                page.wait_for_function(
                    "() => document.querySelector('.qc-card .cli-card .cli-pill')?.textContent?.trim() === 'Needs sign-in'",
                    timeout=10000,
                )

                # Open Settings > Connections and verify live account cards + one-click Sign in + Codex device code
                page.locator("#setBtn").click()
                page.wait_for_selector("#dialog[open] .cli-card", timeout=10000)
                dlg_cards = page.locator("#dialog .cli-card")
                self.assertEqual(dlg_cards.count(), 2)
                dlg_cards.nth(0).locator("button", has_text="Sign in").click()
                page.wait_for_function(
                    "() => document.querySelectorAll('#dialog .cli-card .cli-pill')[0]?.textContent?.trim() === 'Ready'",
                    timeout=10000,
                )

                # Install Codex then sign in with Device code -> flips to Ready
                dlg_cards.nth(1).locator("button", has_text="Install").click()
                page.wait_for_function(
                    "() => document.querySelectorAll('#dialog .cli-card .cli-pill')[1]?.textContent?.trim() === 'Needs sign-in'",
                    timeout=10000,
                )
                dlg_cards.nth(1).locator("button", has_text="Device code").click()
                page.wait_for_function(
                    "() => document.querySelectorAll('#dialog .cli-card .cli-pill')[1]?.textContent?.trim() === 'Ready'",
                    timeout=10000,
                )

                # Quick add API key pill opens pre-filled Anthropic API form with Get a key link
                page.locator("#dialog .set-quick-api button", has_text="Anthropic API").click()
                page.wait_for_selector("#epKind", timeout=5000)
                self.assertEqual(page.locator("#epKind").input_value(), "anthropic")
                self.assertEqual(page.locator("#epName").input_value(), "Anthropic API (Claude)")
                self.assertTrue(page.locator("#epHelp .qc-keylink").is_visible())

                self.assertEqual(errs, [], f"Browser page errors: {errs}")
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
