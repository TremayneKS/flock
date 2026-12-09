"""Interactive per-chat shell runner and working-directory tracker for the Terminal tab.

Runs user-typed commands asynchronously in hidden child processes (never flashing a console
window on Windows), streams stdout/stderr live via agent.emit() + terminal_feed, supports
stdin forwarding and tree-kill Ctrl+C interrupts, persists cwd across commands (cd /
Set-Location / Push-Location), and optionally follows directory changes detected from
model shell commands. Standard library only.
"""
import base64
import ctypes
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time

from . import osutil, store

_lock = threading.Lock()
_sessions = {}   # chat_key -> _Session
_path_cmds_cache = {"at": 0.0, "cmds": []}

_COMMON_COMMANDS = (
    "cd", "ls", "dir", "pwd", "echo", "cat", "type", "clear", "cls",
    "mkdir", "rmdir", "rm", "del", "cp", "copy", "mv", "move",
    "git", "python", "python3", "pytest", "pip", "uv", "node", "npm", "npx",
    "rg", "grep", "find", "where", "which", "curl", "ssh", "scp", "tar", "code",
    "Set-Location", "Get-ChildItem", "Get-Content", "Select-String",
    "Push-Location", "Pop-Location", "Test-Path", "New-Item", "Remove-Item",
)
_DIR_ONLY_CMDS = {"cd", "set-location", "push-location", "sl", "chdir", "rmdir", "rd", "pushd"}


def _attach_windows_job(proc):
    """Attach `proc` to an anonymous Windows Job Object so TerminateJobObject atomically kills
    every descendant (even reparented stubs / MSIX aliases that break taskkill /T). Returns handle or 0."""
    if not osutil.WINDOWS or not proc:
        return 0
    try:
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        hjob = k32.CreateJobObjectW(None, None)
        if not hjob:
            return 0
        if not k32.AssignProcessToJobObject(hjob, wintypes.HANDLE(int(proc._handle))):
            k32.CloseHandle(hjob)
            return 0
        return int(hjob)
    except Exception:
        return 0


def _terminate_windows_job(hjob):
    if not osutil.WINDOWS or not hjob:
        return False
    try:
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.TerminateJobObject.restype = wintypes.BOOL
        k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        ok = bool(k32.TerminateJobObject(wintypes.HANDLE(int(hjob)), 130))
        k32.CloseHandle(wintypes.HANDLE(int(hjob)))
        return ok
    except Exception:
        return False


def _close_windows_job(hjob):
    if not osutil.WINDOWS or not hjob:
        return
    try:
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle(wintypes.HANDLE(int(hjob)))
    except Exception:
        pass


def _peek_pipe_windows(fd):
    """Return (alive, available_bytes) for a Windows pipe fd via PeekNamedPipe."""
    try:
        import msvcrt
        from ctypes import wintypes
        h = msvcrt.get_osfhandle(fd)
        avail = wintypes.DWORD(0)
        k32 = ctypes.windll.kernel32
        k32.PeekNamedPipe.restype = wintypes.BOOL
        k32.PeekNamedPipe.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
            ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        ok = k32.PeekNamedPipe(wintypes.HANDLE(h), None, 0, None, ctypes.byref(avail), None)
        if not ok:
            return False, 0
        return True, int(avail.value)
    except Exception:
        return False, 0

# Regexes for detecting explicit directory changes inside model shell commands
_CD_PATTERNS = [
    # PowerShell: Set-Location / Push-Location / sl / chdir [-LiteralPath|-Path] <dir>
    re.compile(
        r"(?:^|[;&|]\s*)(?:Set-Location|Push-Location|sl|chdir)\s+"
        r"(?:-(?:LiteralPath|Path)\s+)?"
        r"(?:\"([^\"]+)\"|'([^']+)'|([^\s;&|]+))",
        re.IGNORECASE,
    ),
    # POSIX / cmd / PowerShell: cd [/d] <dir>
    re.compile(
        r"(?:^|[;&|]\s*)cd\s+(?:/d\s+)?(?:-L\s+|-P\s+)?"
        r"(?:\"([^\"]+)\"|'([^']+)'|([^\s;&|]+))",
        re.IGNORECASE,
    ),
    # git -C <dir>
    re.compile(
        r"(?:^|[;&|]\s*)git\s+-C\s+"
        r"(?:\"([^\"]+)\"|'([^']+)'|([^\s;&|]+))",
        re.IGNORECASE,
    ),
]


def available_shells():
    """Return ordered list of usable shells on this OS: [{'id', 'label', 'exe'}]."""
    out = []
    if osutil.WINDOWS:
        pwsh = shutil.which("pwsh")
        if pwsh:
            out.append({"id": "pwsh", "label": "pwsh", "exe": pwsh})
        ps = shutil.which("powershell")
        if ps:
            out.append({"id": "powershell", "label": "PowerShell", "exe": ps})
        b = osutil.bash()
        if b and os.path.exists(b):
            out.append({"id": "bash", "label": "Git Bash", "exe": b})
        cmd = shutil.which("cmd") or os.environ.get("COMSPEC")
        if cmd and os.path.exists(cmd):
            out.append({"id": "cmd", "label": "cmd", "exe": cmd})
    else:
        for sid, label in (("bash", "bash"), ("zsh", "zsh"), ("sh", "sh")):
            exe = shutil.which(sid)
            if exe:
                out.append({"id": sid, "label": label, "exe": exe})
        if not out:
            out.append({"id": "sh", "label": "sh", "exe": "/bin/sh"})
    return out


def default_shell_id():
    shells = available_shells()
    return shells[0]["id"] if shells else ("powershell" if osutil.WINDOWS else "sh")


def _shell_exe(shell_id):
    shells = available_shells()
    wanted = str(shell_id or "").strip().lower()
    for s in shells:
        if s["id"] == wanted:
            return s["id"], s["exe"]
    if shells:
        return shells[0]["id"], shells[0]["exe"]
    return ("powershell", "powershell.exe") if osutil.WINDOWS else ("sh", "/bin/sh")


def _resolve_dir(raw, base_cwd):
    if not raw:
        return None
    s = str(raw).strip().strip('"').strip("'")
    if not s or s == "-" or s.startswith("$") or "%" in s:
        return None
    # Convert Git Bash /c/... path to C:\... on Windows
    if osutil.WINDOWS and re.match(r"^/[a-zA-Z](?:/|$)", s):
        drive = s[1].upper()
        rest = s[2:].lstrip("/").replace("/", "\\")
        s = f"{drive}:\\{rest}" if rest else f"{drive}:\\"
    try:
        p = Path(os.path.expanduser(s))
        if not p.is_absolute():
            p = Path(base_cwd or os.getcwd()) / p
        p = p.resolve()
        if p.is_dir():
            return str(p)
    except OSError:
        return None
    return None


def extract_cmd_cwd(cmd, base_cwd="", args=None):
    """Return the effective working directory for a model shell command, or None if unchanged/invalid.

    Checks explicit cwd/workdir arguments first, then scans the command string for cd /
    Set-Location / Push-Location targets in order so chained `cd a && cd b` resolves to `b`.
    """
    cur = base_cwd if (base_cwd and os.path.isdir(base_cwd)) else os.getcwd()
    changed = False
    if isinstance(args, dict):
        for k in ("cwd", "Cwd", "workdir", "working_directory", "dir", "directory", "path"):
            v = args.get(k)
            if isinstance(v, str) and v.strip():
                cand = _resolve_dir(v, cur)
                if cand:
                    cur = cand
                    changed = True
                    break
    text = str(cmd or "")
    if text:
        # Walk matches in positional order across the command string
        hits = []
        for rx in _CD_PATTERNS:
            for m in rx.finditer(text):
                raw = m.group(1) or m.group(2) or m.group(3) or ""
                if raw:
                    hits.append((m.start(), raw))
        hits.sort(key=lambda x: x[0])
        for _, raw in hits:
            cand = _resolve_dir(raw, cur)
            if cand:
                cur = cand
                changed = True
    return cur if changed else None


def _default_cwd_for_chat(chat_id):
    if chat_id and chat_id != "_global":
        try:
            meta = store.Chat(chat_id).meta()
            proj = str(meta.get("project") or "").strip()
            if proj and os.path.isdir(proj):
                return str(Path(proj).resolve())
        except Exception:
            pass
    return str(Path(os.getcwd()).resolve())


class _Session:
    def __init__(self, chat_id):
        self.chat_id = chat_id
        self.cwd = _default_cwd_for_chat(chat_id)
        self.model_cwd = self.cwd
        self.follow_model = True
        self.shell = default_shell_id()
        self.running = None   # {"run_id", "cmd", "cwd", "shell", "proc", "started", "stopped"}
        self.lock = threading.Lock()


def _session(chat_id):
    key = str(chat_id or "_global")
    with _lock:
        s = _sessions.get(key)
        if s is None:
            s = _Session(key)
            _sessions[key] = s
        return s


def _emit(chat_id, ev):
    from . import agent, terminal_feed
    cid = "" if chat_id == "_global" else chat_id
    try:
        terminal_feed.record(cid, ev)
    except Exception:
        pass
    try:
        agent.hub.publish({**ev, "chat": cid})
    except Exception:
        pass


def state(chat_id=None):
    """Return current interactive terminal state for chat_id."""
    s = _session(chat_id)
    with s.lock:
        if not s.cwd or not os.path.isdir(s.cwd):
            s.cwd = _default_cwd_for_chat(s.chat_id)
        run = None
        if s.running:
            run = {
                "run_id": s.running["run_id"],
                "cmd": s.running["cmd"],
                "cwd": s.running["cwd"],
                "shell": s.running["shell"],
                "since": s.running["started"],
            }
        return {
            "chat": "" if s.chat_id == "_global" else s.chat_id,
            "cwd": s.cwd,
            "model_cwd": s.model_cwd,
            "follow_model": s.follow_model,
            "shell": s.shell,
            "shells": [{"id": x["id"], "label": x["label"]} for x in available_shells()],
            "running": run,
        }


def current_cwd(chat_id=None):
    s = _session(chat_id)
    with s.lock:
        if not s.cwd or not os.path.isdir(s.cwd):
            s.cwd = _default_cwd_for_chat(s.chat_id)
        return s.cwd


def note_model_cwd(chat_id, path):
    """Record a working directory detected from a model shell command.

    Updates session.model_cwd and, if follow_model is enabled and no user command is
    currently executing, updates session.cwd and broadcasts a term_cwd SSE event.
    """
    if not chat_id or not path or not os.path.isdir(path):
        return None
    resolved = str(Path(path).resolve())
    s = _session(chat_id)
    changed = False
    with s.lock:
        if s.model_cwd != resolved:
            s.model_cwd = resolved
            changed = True
        if s.follow_model and s.running is None and s.cwd != resolved:
            s.cwd = resolved
            changed = True
        snap = {
            "type": "term_cwd",
            "cwd": s.cwd,
            "model_cwd": s.model_cwd,
            "follow_model": s.follow_model,
        }
    if changed:
        try:
            from . import agent
            agent.hub.publish({**snap, "chat": chat_id})
        except Exception:
            pass
    return resolved


def configure(chat_id=None, shell=None, cwd=None, follow_model=None):
    """Update shell, cwd, or follow_model for chat_id and return updated state."""
    s = _session(chat_id)
    with s.lock:
        if shell is not None:
            sid, _ = _shell_exe(shell)
            s.shell = sid
        if follow_model is not None:
            s.follow_model = bool(follow_model)
            if s.follow_model and s.model_cwd and os.path.isdir(s.model_cwd) and s.running is None:
                s.cwd = s.model_cwd
        if cwd is not None:
            resolved = _resolve_dir(cwd, s.cwd)
            if not resolved:
                raise ValueError(f"Directory not found: {cwd}")
            s.cwd = resolved
    st = state(chat_id)
    try:
        from . import agent
        agent.hub.publish({
            "type": "term_cwd",
            "chat": st["chat"],
            "cwd": st["cwd"],
            "model_cwd": st["model_cwd"],
            "follow_model": st["follow_model"],
            "shell": st["shell"],
        })
    except Exception:
        pass
    return st


def _build_argv(shell_id, exe, command, cwd_file):
    """Build argv for running `command` in `shell_id` while capturing final cwd into `cwd_file`."""
    if shell_id in ("pwsh", "powershell"):
        escaped_path = str(cwd_file).replace("'", "''")
        script = (
            "$ErrorActionPreference = 'Continue'\n"
            "$global:LASTEXITCODE = 0\n"
            "$__flock_ec = 0\n"
            "try {\n"
            f"{command}\n"
            "  if ($global:LASTEXITCODE -and $global:LASTEXITCODE -ne 0) { $__flock_ec = [int]$global:LASTEXITCODE }\n"
            "  elseif (-not $?) { $__flock_ec = 1 }\n"
            "} catch {\n"
            "  [Console]::Error.WriteLine($_.ToString())\n"
            "  $__flock_ec = 1\n"
            "} finally {\n"
            f"  try {{ [System.IO.File]::WriteAllText('{escaped_path}', (Get-Location).ProviderPath, [System.Text.Encoding]::UTF8) }} catch {{}}\n"
            "}\n"
            "exit $__flock_ec\n"
        )
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        return [exe, "-NoLogo", "-NoProfile", "-EncodedCommand", encoded]

    if shell_id in ("bash", "zsh", "sh"):
        cf = str(cwd_file).replace("\\", "/").replace("'", "'\"'\"'")
        script = (
            f"{command}\n"
            "__flock_ec=$?\n"
            f"(pwd -W 2>/dev/null || pwd) > '{cf}'\n"
            "exit $__flock_ec\n"
        )
        return [exe, "-c", script]

    # Windows cmd.exe
    cf = str(cwd_file).replace('"', "")
    wrapped = f'({command}) & set "__flock_ec=%ERRORLEVEL%" & cd > "{cf}" & exit /b %__flock_ec%'
    return [exe, "/D", "/V:ON", "/C", wrapped]


def run_command(chat_id, command, shell=None, cwd=None):
    """Start an interactive user command asynchronously for chat_id.

    Returns dict with ok, run_id, cwd, shell. Raises ValueError for empty command or
    invalid cwd, and RuntimeError if a user command is already running in this chat.
    """
    cmd = str(command or "").strip()
    if not cmd:
        raise ValueError("Command is empty")

    s = _session(chat_id)
    with s.lock:
        if s.running is not None:
            raise RuntimeError("A command is already running in this terminal (press Stop or Ctrl+C first)")
        if shell:
            s.shell, _ = _shell_exe(shell)
        if cwd:
            resolved = _resolve_dir(cwd, s.cwd)
            if not resolved:
                raise ValueError(f"Directory not found: {cwd}")
            s.cwd = resolved
        if not s.cwd or not os.path.isdir(s.cwd):
            s.cwd = _default_cwd_for_chat(s.chat_id)

        shell_id, exe = _shell_exe(s.shell)
        run_cwd = s.cwd
        run_id = "ush_" + secrets.token_hex(6)
        started = time.time()

        fd, cwd_file = tempfile.mkstemp(prefix="flock_term_cwd_", suffix=".txt")
        os.close(fd)

        argv = _build_argv(shell_id, exe, cmd, cwd_file)
        env = os.environ.copy()
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("TERM", "dumb")

        try:
            proc = subprocess.Popen(
                argv,
                cwd=run_cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                **osutil.group(),
            )
        except Exception:
            try:
                os.unlink(cwd_file)
            except OSError:
                pass
            raise

        hjob = _attach_windows_job(proc)

        rec = {
            "run_id": run_id,
            "cmd": cmd,
            "cwd": run_cwd,
            "shell": shell_id,
            "proc": proc,
            "hjob": hjob,
            "started": started,
            "stopped": False,
            "cwd_file": cwd_file,
        }
        s.running = rec

    _emit(s.chat_id, {
        "type": "term_shell_start",
        "run_id": run_id,
        "cmd": cmd,
        "cwd": run_cwd,
        "shell": shell_id,
    })

    th = threading.Thread(
        target=_pump_process,
        args=(s, rec),
        name=f"term-shell-{run_id}",
        daemon=True,
    )
    th.start()
    return {"ok": True, "run_id": run_id, "cwd": run_cwd, "shell": shell_id}


def _pump_process(s, rec):
    proc = rec["proc"]
    run_id = rec["run_id"]
    cwd_file = rec["cwd_file"]
    stdout = proc.stdout
    try:
        if stdout is not None:
            fd = stdout.fileno()
            while True:
                if osutil.WINDOWS:
                    alive_pipe, avail = _peek_pipe_windows(fd)
                    if not alive_pipe:
                        break
                    if avail <= 0:
                        if rec["stopped"] and proc.poll() is not None:
                            break
                        time.sleep(0.02)
                        continue
                    to_read = min(4096, avail)
                else:
                    to_read = 4096
                try:
                    raw = os.read(fd, to_read)
                except OSError:
                    break
                if not raw:
                    break
                chunk = raw.decode("utf-8", errors="replace")
                if chunk:
                    _emit(s.chat_id, {
                        "type": "term_shell_output",
                        "run_id": run_id,
                        "chunk": chunk,
                    })
    finally:
        try:
            if stdout is not None:
                stdout.close()
        except Exception:
            pass
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        try:
            rc = proc.wait(timeout=5)
        except Exception:
            osutil.kill_tree(proc.pid)
            rc = -1

        new_cwd = rec["cwd"]
        try:
            txt = Path(cwd_file).read_text(encoding="utf-8-sig", errors="replace").strip()
            if txt:
                cand = _resolve_dir(txt.splitlines()[0].strip(), rec["cwd"])
                if cand:
                    new_cwd = cand
        except OSError:
            pass
        finally:
            try:
                os.unlink(cwd_file)
            except OSError:
                pass

        secs = round(max(0.0, time.time() - rec["started"]), 2)
        with s.lock:
            stopped = bool(rec["stopped"])
            hjob = rec.get("hjob") or 0
            rec["hjob"] = 0
            if not stopped and os.path.isdir(new_cwd):
                s.cwd = new_cwd
            final_cwd = s.cwd
            if s.running is rec:
                s.running = None
        if hjob:
            _close_windows_job(hjob)

        _emit(s.chat_id, {
            "type": "term_shell_end",
            "run_id": run_id,
            "cmd": rec["cmd"],
            "cwd": final_cwd,
            "shell": rec["shell"],
            "exit_code": 130 if stopped else rc,
            "secs": secs,
            "stopped": stopped,
        })


def send_stdin(chat_id, data="", eof=False):
    """Write text to the running user command's stdin pipe (and optionally close EOF)."""
    s = _session(chat_id)
    with s.lock:
        rec = s.running
        if rec is None or rec["proc"].stdin is None:
            raise RuntimeError("No command is currently running")
        pipe = rec["proc"].stdin
        run_id = rec["run_id"]
    payload = str(data or "")
    try:
        if payload:
            pipe.write(payload.encode("utf-8", errors="replace"))
            pipe.flush()
        if eof:
            pipe.close()
    except OSError as exc:
        raise RuntimeError(f"Could not send input: {exc}") from exc
    return {"ok": True, "run_id": run_id}


def stop_command(chat_id):
    """Interrupt and tree-kill the currently running user command for chat_id."""
    s = _session(chat_id)
    with s.lock:
        rec = s.running
        if rec is None:
            return {"ok": True, "stopped": False}
        rec["stopped"] = True
        proc = rec["proc"]
        pid = proc.pid
        hjob = rec.get("hjob") or 0
        rec["hjob"] = 0
        run_id = rec["run_id"]
    try:
        if proc.stdin is not None:
            proc.stdin.close()
    except Exception:
        pass
    # Run taskkill /F /T FIRST while parent pid is still alive (kills MSIX/Store children linked by ParentProcessId),
    # then TerminateJobObject to catch any reparented grandchildren in the Job Object.
    osutil.kill_tree(pid)
    if hjob:
        _terminate_windows_job(hjob)
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass
    return {"ok": True, "stopped": True, "run_id": run_id}


def _path_commands():
    """Cached list of executable command names on PATH + common builtins (refreshed every 60 s)."""
    now = time.time()
    if _path_cmds_cache["cmds"] and now - _path_cmds_cache["at"] < 60.0:
        return _path_cmds_cache["cmds"]
    seen = {}
    for c in _COMMON_COMMANDS:
        key = c.lower() if osutil.WINDOWS else c
        seen.setdefault(key, c)
    pathext = tuple(
        x.lower() for x in (os.environ.get("PATHEXT") or ".EXE;.CMD;.BAT;.PS1;.COM").split(";") if x.strip()
    ) if osutil.WINDOWS else ()
    for folder in (os.environ.get("PATH") or "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if not folder or not os.path.isdir(folder):
            continue
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    name = entry.name
                    if osutil.WINDOWS:
                        low = name.lower()
                        for ext in pathext:
                            if low.endswith(ext):
                                stem = name[:-len(ext)]
                                if stem:
                                    seen.setdefault(stem.lower(), stem)
                                break
                    else:
                        try:
                            if entry.is_file() and os.access(entry.path, os.X_OK):
                                seen.setdefault(name, name)
                        except OSError:
                            pass
        except OSError:
            continue
    cmds = sorted(seen.values(), key=lambda x: x.lower())
    _path_cmds_cache["at"] = now
    _path_cmds_cache["cmds"] = cmds
    return cmds


def _parse_token_at_cursor(line, cursor):
    """Parse the token ending at `cursor`, tracking open quotes and whether it is the command position."""
    before = line[:cursor]
    # Find the last unquoted command separator (;, &&, ||, |) to isolate the current command segment
    seg_start = 0
    in_q = ""
    i = 0
    while i < len(before):
        ch = before[i]
        if in_q:
            if ch == in_q:
                in_q = ""
        else:
            if ch in ("'", '"'):
                in_q = ch
            elif ch in (";", "|"):
                seg_start = i + 1
            elif ch == "&" and i + 1 < len(before) and before[i + 1] == "&":
                seg_start = i + 2
                i += 1
        i += 1

    # Split segment into tokens tracking start offsets and open quotes
    tokens = []
    i = seg_start
    n = len(before)
    while i < n:
        while i < n and before[i].isspace():
            i += 1
        if i >= n:
            break
        t_start = i
        q = ""
        buf = []
        while i < n:
            ch = before[i]
            if q:
                if ch == q:
                    q = ""
                else:
                    buf.append(ch)
            else:
                if ch.isspace():
                    break
                if ch in ("'", '"'):
                    q = ch
                else:
                    buf.append(ch)
            i += 1
        tokens.append((t_start, i, "".join(buf), q, before[t_start] if t_start < n and before[t_start] in ("'", '"') else ""))

    # If cursor is right after whitespace (or empty segment), we are starting a brand-new empty token
    if not tokens or (tokens[-1][1] < n):
        first_word = tokens[0][2].lower() if tokens else ""
        return {
            "start": n,
            "end": n,
            "raw": "",
            "quote": "",
            "is_first": len(tokens) == 0,
            "cmd_word": first_word,
        }

    t_start, t_end, raw, open_q, lead_q = tokens[-1]
    first_word = tokens[0][2].lower() if len(tokens) > 1 else ""
    return {
        "start": t_start,
        "end": t_end,
        "raw": raw,
        "quote": open_q or lead_q,
        "is_first": len(tokens) == 1,
        "cmd_word": first_word,
    }


def _common_prefix(strings):
    if not strings:
        return ""
    if len(strings) == 1:
        return strings[0]
    first = strings[0]
    ci = osutil.WINDOWS
    best = len(first)
    for s in strings[1:]:
        limit = min(best, len(s))
        k = 0
        if ci:
            while k < limit and first[k].lower() == s[k].lower():
                k += 1
        else:
            while k < limit and first[k] == s[k]:
                k += 1
        best = k
        if best == 0:
            break
    return first[:best]


def _quote_if_needed(val, quote_char=""):
    needs_quote = any(ch in val for ch in (" ", "\t", "&", "(", ")", "'", ";"))
    if quote_char == "'":
        return "'" + val.replace("'", "''") + "'"
    if quote_char == '"' or needs_quote:
        return '"' + val + '"'
    return val


def complete(chat_id=None, line="", cursor=None, shell=None):
    """Compute fast Tab-completion candidates for `line` at `cursor` in chat_id's current cwd."""
    text = str(line or "")
    pos = len(text) if cursor is None else max(0, min(int(cursor), len(text)))
    st = state(chat_id)
    cwd = st["cwd"] or os.getcwd()
    sh = str(shell or st["shell"] or default_shell_id()).lower()
    sep = "/" if (sh in ("bash", "zsh", "sh") or not osutil.WINDOWS) else "\\"

    tok = _parse_token_at_cursor(text, pos)
    raw = tok["raw"]
    is_path_like = (not tok["is_first"]) or ("/" in raw) or ("\\" in raw) or raw.startswith(".") or raw.startswith("~") or (":" in raw)

    candidates = []
    if not is_path_like:
        # Command / executable completion for first token
        low = raw.lower()
        for cmd in _path_commands():
            if not low or cmd.lower().startswith(low):
                candidates.append({"label": cmd, "insert": cmd, "kind": "cmd"})
        candidates.sort(key=lambda c: (0 if c["label"].lower() == low else 1, len(c["label"]), c["label"].lower()))
        candidates = candidates[:60]
    else:
        # File / directory path completion relative to cwd
        last_sep = max(raw.rfind("/"), raw.rfind("\\"))
        if last_sep >= 0:
            dir_part = raw[:last_sep + 1]
            prefix = raw[last_sep + 1:]
            use_sep = "/" if raw[last_sep] == "/" else "\\"
        else:
            dir_part = ""
            prefix = raw
            use_sep = sep

        if dir_part:
            search_dir = _resolve_dir(dir_part, cwd)
        else:
            search_dir = cwd if os.path.isdir(cwd) else os.getcwd()

        dir_only = tok["cmd_word"] in _DIR_ONLY_CMDS
        low_pref = prefix.lower()
        show_hidden = prefix.startswith(".")

        if search_dir and os.path.isdir(search_dir):
            try:
                with os.scandir(search_dir) as it:
                    for entry in it:
                        name = entry.name
                        if not show_hidden and name.startswith("."):
                            continue
                        is_dir = False
                        try:
                            is_dir = entry.is_dir()
                        except OSError:
                            continue
                        if dir_only and not is_dir:
                            continue
                        if osutil.WINDOWS:
                            if low_pref and not name.lower().startswith(low_pref):
                                continue
                        else:
                            if prefix and not name.startswith(prefix):
                                continue
                        full_val = dir_part + name + (use_sep if is_dir else "")
                        ins = _quote_if_needed(full_val, tok["quote"])
                        candidates.append({
                            "label": name + (use_sep if is_dir else ""),
                            "insert": ins,
                            "kind": "dir" if is_dir else "file",
                        })
            except OSError:
                pass
        candidates.sort(key=lambda c: (0 if c["kind"] == "dir" else 1, c["label"].lower()))
        candidates = candidates[:80]

    common = _common_prefix([c["insert"] for c in candidates]) if candidates else ""
    return {
        "ok": True,
        "replace_start": tok["start"],
        "replace_end": tok["end"],
        "common": common,
        "candidates": candidates,
    }

