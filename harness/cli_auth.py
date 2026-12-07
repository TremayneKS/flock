"""One-click install and account sign-in for subscription CLIs (Claude Code CLI and Codex CLI).

Provides:
- Live status for each CLI: 'not_installed' (Not installed), 'needs_signin' (Needs sign-in), or 'ready' (Ready).
- Fast non-blocking status hints for the model picker and startup, paired with accurate CLI probes (`claude auth status`,
  `codex login status`).
- One-click background install (`npm install -g ...`) with live sanitized output lines.
- One-click background sign-in (`claude auth login`, `codex login`, optional `codex login --device-auth`) that extracts
  OAuth URLs and device codes from streaming output, broadcasts live SSE updates, and automatically flips the connection
  to Ready once sign-in finishes.
"""
import concurrent.futures
import json
import os
import re
import subprocess
import threading
import time

from . import config, osutil

TOOLS = {
    "claude": {
        "id": "claude",
        "kind": "claude-code",
        "preset": "claude-plan",
        "name": "Claude (your plan)",
        "cli_name": "Claude Code CLI",
        "package": "@anthropic-ai/claude-code",
        "endpoint_id": "claude",
        "endpoint_name": "Claude (your plan, via Claude Code)",
        "context": 200_000,
        "install_hint": "npm install -g @anthropic-ai/claude-code",
        "login_hint": "claude auth login",
        "supports_device": False,
    },
    "codex": {
        "id": "codex",
        "kind": "codex",
        "preset": "chatgpt-plan",
        "name": "ChatGPT / Codex (your plan)",
        "cli_name": "Codex CLI",
        "package": "@openai/codex",
        "endpoint_id": "chatgpt",
        "endpoint_name": "ChatGPT (your plan, via Codex)",
        "context": 272_000,
        "install_hint": "npm install -g @openai/codex",
        "login_hint": "codex login",
        "supports_device": True,
    },
}

TOOL_ORDER = ("claude", "codex")
KIND_TO_TOOL = {spec["kind"]: tid for tid, spec in TOOLS.items()}

PILL_LABELS = {
    "not_installed": "Not installed",
    "needs_signin": "Needs sign-in",
    "ready": "Ready",
}

AUTH_CACHE_TTL_S = 20.0
MAX_LOG_LINES = 60

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+")
_LABELED_CODE_RE = re.compile(
    r"(?i)(?:one[- ]time|device|verification|confirmation|user|enter(?:\s+the)?|paste)\s+code"
    r"[^A-Z0-9\n]{0,24}\b([A-Z0-9]{4,5}-[A-Z0-9]{4,5})\b"
)
_BARE_CODE_RE = re.compile(r"(?m)^\s*([A-Z0-9]{4,5}-[A-Z0-9]{4,5})\s*$")
_AUTH_HOST_RE = re.compile(
    r"(?i)(?:claude\.ai|console\.anthropic\.com|anthropic\.com|auth\.openai\.com|chatgpt\.com|openai\.com|localhost|127\.0\.0\.1)"
)
_AUTH_PATH_RE = re.compile(r"(?i)(?:oauth|login|auth|device|authorize|sign|callback|session)")
_SECRET_RE = re.compile(
    r"(?i)(\bsk-(?:ant-|proj-|orca-|or-v1-)?[A-Za-z0-9_-]{16,}"
    r"|\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}"
    r"|(?:bearer\s+)[A-Za-z0-9._-]{20,}"
    r"|(?:access_token|refresh_token|id_token|api_key)[\"'\s:=]+[A-Za-z0-9._-]{12,})"
)

_lock = threading.Lock()
_auth_cache = {}   # tool -> {"t": float, "exe": str, "signed_in": bool, "detail": str, "account": str}
_jobs = {}         # tool -> dict


def strip_ansi(text):
    return _ANSI_RE.sub("", text or "")


def sanitize_line(text):
    clean = strip_ansi(text).strip()
    if not clean:
        return ""
    return _SECRET_RE.sub("[redacted]", clean)[:320]


def parse_auth_hints(text):
    """Extract (auth_url, device_code) from CLI stdout/stderr text."""
    clean = strip_ansi(text or "")
    urls = [m.group(0).rstrip(".,;:!?") for m in _URL_RE.finditer(clean)]
    auth_url = ""
    if urls:
        ranked = sorted(
            urls,
            key=lambda u: (
                2 if (_AUTH_HOST_RE.search(u) and _AUTH_PATH_RE.search(u)) else
                1 if (_AUTH_HOST_RE.search(u) or _AUTH_PATH_RE.search(u)) else 0,
                len(u),
            ),
            reverse=True,
        )
        auth_url = ranked[0]

    code = ""
    m = _LABELED_CODE_RE.search(clean)
    if m:
        code = m.group(1).upper()
    else:
        for m2 in _BARE_CODE_RE.finditer(clean):
            cand = m2.group(1).upper()
            if any(ch.isalpha() for ch in cand):
                code = cand
                break
    return auth_url, code


def _exe(tool, fresh=False):
    if fresh:
        config.clear_exe_cache(tool)
    if tool == "claude":
        return config.claude_exe()
    if tool == "codex":
        return config.codex_exe()
    return ""


def _nonempty(path):
    try:
        return path.is_file() and path.stat().st_size > 2
    except OSError:
        return False


def _fast_file_signed_in(tool):
    if tool == "claude":
        return _nonempty(config.HOME / ".claude" / ".credentials.json")
    if tool == "codex":
        return _nonempty(config.HOME / ".codex" / "auth.json")
    return False


def _clean_env(tool):
    if tool == "claude":
        from . import claude_engine
        return claude_engine.clean_env()
    return {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}


def _probe_auth(tool, exe):
    """Run the CLI's own fast status command. Returns (signed_in, detail, account)."""
    if not exe:
        return False, f"Install {TOOLS[tool]['cli_name']}", ""
    env = _clean_env(tool)
    if tool == "claude":
        try:
            r = subprocess.run(
                [exe, "auth", "status"],
                capture_output=True, text=True, errors="replace",
                timeout=6, env=env, **osutil.hidden(),
            )
            raw = (r.stdout or "").strip()
            if raw:
                start = raw.find("{")
                end = raw.rfind("}")
                if start != -1 and end > start:
                    data = json.loads(raw[start:end + 1])
                    if isinstance(data, dict) and "loggedIn" in data:
                        signed = bool(data.get("loggedIn"))
                        plan = str(data.get("subscriptionType") or "").strip()
                        method = str(data.get("authMethod") or "").strip()
                        account = str(data.get("email") or "").strip()
                        if signed:
                            suffix = f" ({plan.capitalize()})" if plan else (f" ({method})" if method else "")
                            return True, f"Signed in{suffix}", account
                        return False, "Sign in with your Claude account", ""
            low = (raw + "\n" + (r.stderr or "")).lower()
            if r.returncode == 0 and ("logged in" in low or "authenticated" in low) and "not logged in" not in low:
                return True, "Signed in", ""
        except Exception:
            pass
        if _fast_file_signed_in("claude"):
            return True, "Signed in", ""
        return False, "Sign in with your Claude account", ""

    if tool == "codex":
        try:
            r = subprocess.run(
                [exe, "login", "status"],
                capture_output=True, text=True, errors="replace",
                timeout=6, env=env, **osutil.hidden(),
            )
            txt = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
            low = txt.lower()
            if r.returncode == 0 and "logged in" in low and "not logged in" not in low:
                first = next((sanitize_line(ln) for ln in txt.splitlines() if ln.strip()), "Logged in")
                return True, first, ""
            if "not logged in" in low or r.returncode != 0:
                return False, "Sign in with your ChatGPT account", ""
        except Exception:
            pass
        if _fast_file_signed_in("codex"):
            return True, "Signed in", ""
        return False, "Sign in with your ChatGPT account", ""

    return False, "Unknown CLI", ""


def _endpoint_connected(tool):
    kind = TOOLS[tool]["kind"]
    try:
        eps = config.peek().get("endpoints") or []
    except Exception:
        eps = []
    for e in eps:
        if e.get("kind") == kind:
            return e.get("id")
    return ""


def _public_job(job):
    if not job:
        return None
    return {
        "tool": job["tool"],
        "action": job["action"],
        "method": job.get("method") or "",
        "running": bool(job["running"]),
        "ok": job.get("ok"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "lines": list(job.get("lines") or [])[-24:],
        "last_line": (job.get("lines") or [""])[-1],
        "error": job.get("error") or "",
        "auth_url": job.get("auth_url") or "",
        "device_code": job.get("device_code") or "",
    }


def _build_status(tool, exe, signed_in, detail, account):
    spec = TOOLS[tool]
    installed = bool(exe)
    if not installed:
        state = "not_installed"
        detail = f"Install {spec['cli_name']} to sign in with your account"
    elif not signed_in:
        state = "needs_signin"
        detail = detail or f"Sign in with {spec['cli_name']}"
    else:
        state = "ready"
        detail = detail or "Ready"
    with _lock:
        job = _public_job(_jobs.get(tool))
    ep_id = _endpoint_connected(tool)
    return {
        "id": tool,
        "kind": spec["kind"],
        "preset": spec["preset"],
        "name": spec["name"],
        "cli_name": spec["cli_name"],
        "package": spec["package"],
        "endpoint_id": ep_id or spec["endpoint_id"],
        "endpoint_connected": bool(ep_id),
        "installed": installed,
        "exe": exe or "",
        "signed_in": bool(installed and signed_in),
        "state": state,
        "pill": PILL_LABELS[state],
        "detail": detail,
        "account": account if (installed and signed_in) else "",
        "npm_available": bool(osutil.npm()),
        "supports_device": bool(spec.get("supports_device")),
        "install_hint": spec["install_hint"],
        "login_hint": spec["login_hint"],
        "job": job,
    }


def status(tool, fresh=False, fast=False):
    """Return status dict for one CLI ('claude' or 'codex')."""
    if tool not in TOOLS:
        raise ValueError(f"unknown cli tool: {tool}")
    exe = _exe(tool, fresh=fresh)
    if not exe:
        with _lock:
            _auth_cache.pop(tool, None)
        return _build_status(tool, "", False, "", "")

    now = time.time()
    with _lock:
        hit = _auth_cache.get(tool)
    if hit and hit.get("exe") == exe and (fast or (not fresh and now - hit["t"] < AUTH_CACHE_TTL_S)):
        return _build_status(tool, exe, hit["signed_in"], hit["detail"], hit["account"])

    if fast:
        signed = _fast_file_signed_in(tool)
        detail = "Signed in" if signed else f"Sign in with {TOOLS[tool]['cli_name']}"
        return _build_status(tool, exe, signed, detail, "")

    signed, detail, account = _probe_auth(tool, exe)
    with _lock:
        _auth_cache[tool] = {"t": time.time(), "exe": exe, "signed_in": signed, "detail": detail, "account": account}
    return _build_status(tool, exe, signed, detail, account)


def status_all(fresh=False, fast=False):
    """Return {'tools': {'claude': ..., 'codex': ...}, 'npm_available': bool}."""
    if fast:
        res = {t: status(t, fresh=False, fast=True) for t in TOOL_ORDER}
        return {"tools": res, "npm_available": bool(osutil.npm())}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(TOOL_ORDER)) as ex:
        futs = {t: ex.submit(status, t, fresh, False) for t in TOOL_ORDER}
        res = {t: f.result() for t, f in futs.items()}
    return {"tools": res, "npm_available": bool(osutil.npm())}


def invalidate_cache(tool=None):
    with _lock:
        if tool:
            _auth_cache.pop(tool, None)
        else:
            _auth_cache.clear()
    config.clear_exe_cache(tool)


def ensure_endpoint(tool, set_default=False):
    """Ensure the CLI's endpoint exists and is visible in config. Returns (endpoint_id, endpoint_dict)."""
    if tool not in TOOLS:
        raise ValueError(f"unknown cli tool: {tool}")
    spec = TOOLS[tool]
    config.clear_exe_cache(tool)
    config.load()
    existing_id = ""
    cfg_now = config.get()
    for e in cfg_now.get("endpoints") or []:
        if e.get("kind") == spec["kind"]:
            existing_id = e["id"]
            break
    target_id = existing_id or spec["endpoint_id"]

    def _fn(c):
        eps = c.setdefault("endpoints", [])
        for i, e in enumerate(eps):
            if e.get("id") == target_id or e.get("kind") == spec["kind"]:
                eps[i] = {**e, "show_in_picker": True}
                break
        else:
            eps.append({
                "id": target_id,
                "name": spec["endpoint_name"],
                "kind": spec["kind"],
                "model": "",
                "context": spec["context"],
                "show_in_picker": True,
            })
        if set_default or not c.get("endpoint"):
            c["endpoint"] = target_id

    updated = config.update(_fn)
    ep = next((e for e in updated.get("endpoints") or [] if e.get("id") == target_id), None)
    return target_id, ep


def _publish(tool, st=None, config_changed=False):
    try:
        from . import agent
        payload = {"type": "cli_auth", "tool": tool, "status": st or status(tool, fresh=False, fast=True)}
        if config_changed:
            payload["config_changed"] = True
        agent.hub.publish(payload)
    except Exception:
        pass


def _refresh_provider_statuses():
    try:
        from . import providers
        providers.all_statuses(force=True)
    except Exception:
        pass


def _append_chunk(job, chunk_bytes, carry):
    text = carry + chunk_bytes.decode("utf-8", "replace")
    parts = re.split(r"[\r\n]+", text)
    if text and text[-1] not in "\r\n":
        next_carry = parts.pop()
    else:
        next_carry = ""
    changed = False
    hints_changed = False
    for raw in parts:
        ln = sanitize_line(raw)
        if not ln:
            continue
        if not job["lines"] or job["lines"][-1] != ln:
            job["lines"].append(ln)
            if len(job["lines"]) > MAX_LOG_LINES:
                del job["lines"][:-MAX_LOG_LINES]
            changed = True
    # Parse auth URL and device code across both completed lines and the current partial buffer
    scan_text = "\n".join(parts + ([next_carry] if next_carry else []))
    url, code = parse_auth_hints(scan_text)
    if url and url != job.get("auth_url"):
        job["auth_url"] = url
        hints_changed = True
    if code and code != job.get("device_code"):
        job["device_code"] = code
        hints_changed = True
    return next_carry, changed, hints_changed


def _run_job(tool, job, cmd, env):
    proc = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            **osutil.group(),
        )
        with _lock:
            job["pid"] = proc.pid
            job["_proc"] = proc

        stop_watch = threading.Event()

        def _watch_login():
            """Detect sign-in completion automatically even if the CLI lags before exiting."""
            if job["action"] != "login":
                return
            exe = _exe(tool, fresh=False)
            while not stop_watch.wait(2.0):
                if job.get("cancelled"):
                    return
                signed, detail, account = _probe_auth(tool, exe)
                if signed:
                    with _lock:
                        _auth_cache[tool] = {"t": time.time(), "exe": exe, "signed_in": True, "detail": detail, "account": account}
                    ensure_endpoint(tool, set_default=False)
                    _refresh_provider_statuses()
                    _publish(tool, status(tool, fresh=False, fast=True), config_changed=True)
                    return

        watcher = threading.Thread(target=_watch_login, name=f"cli-watch-{tool}", daemon=True)
        watcher.start()

        carry = ""
        last_pub = 0.0
        fd = proc.stdout.fileno()
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            with _lock:
                carry, changed, hints_changed = _append_chunk(job, chunk, carry)
            now = time.time()
            if hints_changed or (changed and now - last_pub >= 0.3):
                last_pub = now
                _publish(tool)
        if carry:
            with _lock:
                _append_chunk(job, b"\n", carry)
        rc = proc.wait()
        stop_watch.set()

        invalidate_cache(tool)
        st = status(tool, fresh=True)
        cfg_changed = False
        with _lock:
            cancelled = bool(job.get("cancelled"))
            job["running"] = False
            job["finished_at"] = time.time()
            job["pid"] = None
            job["_proc"] = None
            if cancelled:
                job["ok"] = False
                job["error"] = "Cancelled"
            elif job["action"] == "install":
                ok = (rc == 0 and st["installed"]) or st["installed"]
                job["ok"] = ok
                if not ok:
                    tail = job["lines"][-1] if job["lines"] else f"Installer exited with code {rc}"
                    job["error"] = tail
            else:
                ok = bool(st["signed_in"])
                job["ok"] = ok
                if not ok and rc != 0:
                    tail = job["lines"][-1] if job["lines"] else f"Sign-in exited with code {rc}"
                    job["error"] = tail
                elif not ok:
                    job["error"] = "Sign-in did not complete yet. Click Sign in to try again."

        if not cancelled:
            if (job["action"] == "install" and st["installed"]) or (job["action"] == "login" and st["signed_in"]):
                ensure_endpoint(tool, set_default=False)
                cfg_changed = True
                st = status(tool, fresh=False, fast=True)
            _refresh_provider_statuses()
        _publish(tool, st, config_changed=cfg_changed)
    except Exception as e:
        with _lock:
            job["running"] = False
            job["ok"] = False
            job["finished_at"] = time.time()
            job["pid"] = None
            job["_proc"] = None
            job["error"] = str(e)
        _publish(tool)
    finally:
        if proc:
            for stream in (proc.stdin, proc.stdout):
                if stream:
                    try:
                        stream.close()
                    except OSError:
                        pass


def start_install(tool):
    """Start `npm install -g <pkg>` for 'claude' or 'codex'. Returns (ok, payload_dict, http_status)."""
    if tool not in TOOLS:
        return False, {"error": f"Unknown CLI: {tool}"}, 400
    spec = TOOLS[tool]
    npm = osutil.npm()
    if not npm:
        return False, {
            "error": "Node.js (npm) was not found on PATH. Install Node.js from https://nodejs.org and click Install again.",
            "status": status(tool, fresh=False, fast=True),
        }, 400
    with _lock:
        cur = _jobs.get(tool)
        if cur and cur.get("running"):
            return True, {"ok": True, "tool": tool, "already_running": True, "status": status(tool, fresh=False, fast=True)}, 200
        job = {
            "tool": tool,
            "action": "install",
            "method": "npm",
            "running": True,
            "ok": None,
            "cancelled": False,
            "started_at": time.time(),
            "finished_at": None,
            "lines": [f"Installing {spec['package']}..."],
            "error": "",
            "auth_url": "",
            "device_code": "",
            "pid": None,
            "_proc": None,
        }
        _jobs[tool] = job

    cmd = [npm, "install", "-g", spec["package"]]
    env = dict(os.environ)
    env.setdefault("NO_COLOR", "1")
    t = threading.Thread(target=_run_job, args=(tool, job, cmd, env), name=f"cli-install-{tool}", daemon=True)
    t.start()
    st = status(tool, fresh=False, fast=True)
    _publish(tool, st)
    return True, {"ok": True, "tool": tool, "status": st}, 200


def start_login(tool, method=None):
    """Start interactive OAuth / device sign-in for 'claude' or 'codex'. Returns (ok, payload_dict, http_status)."""
    if tool not in TOOLS:
        return False, {"error": f"Unknown CLI: {tool}"}, 400
    spec = TOOLS[tool]
    exe = _exe(tool, fresh=True)
    if not exe:
        return False, {
            "error": f"{spec['cli_name']} is not installed yet. Click Install first.",
            "status": status(tool, fresh=False, fast=True),
        }, 400

    use_method = (method or "browser").strip().lower()
    if tool == "claude":
        if use_method == "console":
            cmd = [exe, "auth", "login", "--console"]
        else:
            use_method = "browser"
            cmd = [exe, "auth", "login", "--claudeai"]
    else:
        if use_method == "device":
            cmd = [exe, "login", "--device-auth"]
        else:
            use_method = "browser"
            cmd = [exe, "login"]

    with _lock:
        cur = _jobs.get(tool)
        if cur and cur.get("running"):
            if cur.get("action") == "login" and cur.get("method") == use_method:
                return True, {"ok": True, "tool": tool, "already_running": True, "status": status(tool, fresh=False, fast=True)}, 200
            # Switching sign-in method (e.g. browser -> device code): stop previous attempt cleanly
            pid = cur.get("pid")
            cur["cancelled"] = True
            cur["running"] = False
            if pid:
                threading.Thread(target=osutil.kill_tree, args=(pid,), daemon=True).start()

        job = {
            "tool": tool,
            "action": "login",
            "method": use_method,
            "running": True,
            "ok": None,
            "cancelled": False,
            "started_at": time.time(),
            "finished_at": None,
            "lines": [f"Starting {spec['cli_name']} sign-in..."],
            "error": "",
            "auth_url": "",
            "device_code": "",
            "pid": None,
            "_proc": None,
        }
        _jobs[tool] = job

    env = _clean_env(tool)
    env["NO_COLOR"] = "1"
    env.setdefault("CI", "")
    t = threading.Thread(target=_run_job, args=(tool, job, cmd, env), name=f"cli-login-{tool}", daemon=True)
    t.start()
    st = status(tool, fresh=False, fast=True)
    _publish(tool, st)
    return True, {"ok": True, "tool": tool, "status": st}, 200


def cancel(tool):
    """Cancel an in-progress install or sign-in job."""
    if tool not in TOOLS:
        return False, {"error": f"Unknown CLI: {tool}"}, 400
    pid = None
    with _lock:
        job = _jobs.get(tool)
        if job and job.get("running"):
            job["cancelled"] = True
            job["running"] = False
            job["ok"] = False
            job["error"] = "Cancelled"
            job["finished_at"] = time.time()
            pid = job.get("pid")
            job["pid"] = None
    if pid:
        osutil.kill_tree(pid)
    st = status(tool, fresh=False, fast=True)
    _publish(tool, st)
    return True, {"ok": True, "tool": tool, "status": st}, 200
