"""Live terminal feed for the Chats right-hand Terminal tab (this chat + subagents, or all chats).

Records normalized terminal events in a bounded in-memory ring buffer as agent.emit() runs (zero disk
overhead during normal streaming), and reconstructs rich terminal history from a chat's stored messages
plus any currently running command tails in activity.py. Standard library only.
"""
from collections import deque
import json
import re
import threading
import time

from . import activity, store, subagents

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
CMD_TOOLS = {
    "bash", "powershell", "run_command", "shell", "exec_command", "terminal",
    "cmd", "command", "run_shell",
}
FILE_TOOLS = {
    "read", "write", "edit", "multiedit", "glob", "grep",
    "read_file", "write_file", "edit_file", "list_dir", "find_by_name", "grep_search",
    "view_file", "replace_file_content", "multi_replace_file_content",
}
SUB_TOOLS = {"agent", "task", "harness_agent", "invoke_subagent"}
MAX_GLOBAL = 500
MAX_PER_CHAT = 250
MAX_BODY = 6000

_lock = threading.Lock()
_seq = 0
_global = deque(maxlen=MAX_GLOBAL)
_by_chat = {}            # cid -> deque(maxlen=MAX_PER_CHAT)
_call_meta = {}          # (cid, call_id) -> {"name", "kind", "title", "sub_label", "cwd"}
_user_runs = {}          # run_id -> entry dict (live user shell commands)


def _clean(text, limit=MAX_BODY):
    s = ANSI_RE.sub("", str(text or "")).replace("\r\n", "\n").rstrip()
    if len(s) > limit:
        return s[:limit] + f"\n[... truncated, {len(s) - limit} more chars]"
    return s


def _parse_args(raw):
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            v = json.loads(raw)
            if isinstance(v, dict):
                return v
        except ValueError:
            pass
    return {}


def classify_tool(name):
    low = str(name or "").strip().lower()
    if low in CMD_TOOLS or low.endswith("_command") or low.endswith("shell"):
        return "cmd"
    if low in FILE_TOOLS or low.startswith("file_"):
        return "file"
    if low in SUB_TOOLS or "subagent" in low or low.endswith("__harness_agent"):
        return "sub"
    return "tool"


def format_tool_call(name, args):
    """Return (kind, title, body) for a tool invocation."""
    a = _parse_args(args)
    kind = classify_tool(name)
    nm = str(name or "tool")
    if nm.startswith("mcp__"):
        parts = nm.split("__")[1:]
        nm_disp = " ".join(parts) if parts else nm
    else:
        nm_disp = nm

    if kind == "cmd":
        cmd = str(a.get("command") or a.get("CommandLine") or a.get("cmd") or "").strip()
        first = cmd.splitlines()[0] if cmd else ""
        title = ("$ " + first[:180]) if first else f"$ {nm_disp}"
        body = cmd if ("\n" in cmd or len(cmd) > 180) else ""
        return kind, title, _clean(body, 3000)

    if kind == "file":
        path = str(
            a.get("file_path") or a.get("path") or a.get("Path") or a.get("target_file") or a.get("TargetFile")
            or a.get("pattern") or a.get("SearchDirectory") or ""
        ).strip()
        extra = ""
        if a.get("pattern") and path and path != a.get("pattern"):
            extra = f" ({a.get('pattern')})"
        title = f"{nm_disp} {path}{extra}".strip()
        body = ""
        edits_list = a.get("Edits") or a.get("edits") or a.get("ReplacementChunks")
        if isinstance(edits_list, list) and edits_list:
            parts = []
            for item in edits_list[:6]:
                if not isinstance(item, dict):
                    continue
                old_s = item.get("Target") if "Target" in item else (item.get("old_string") if "old_string" in item else item.get("TargetContent"))
                new_s = item.get("Replacement") if "Replacement" in item else (item.get("new_string") if "new_string" in item else item.get("ReplacementContent"))
                if old_s or new_s:
                    parts.append(f"- {str(old_s or '')[:400]}\n+ {str(new_s or '')[:400]}")
            body = "\n\n".join(parts)
        else:
            old_s = a.get("Target") if "Target" in a else (a.get("old_string") if "old_string" in a else a.get("TargetContent"))
            new_s = a.get("Replacement") if "Replacement" in a else (a.get("new_string") if "new_string" in a else a.get("ReplacementContent"))
            if old_s is not None or new_s is not None:
                body = f"- {str(old_s or '')[:600]}\n+ {str(new_s or '')[:600]}"
            else:
                written = a.get("content") if a.get("content") is not None else (
                    a.get("Content") if a.get("Content") is not None else (
                        a.get("text") if a.get("text") is not None else a.get("CodeContent")
                    )
                )
                if written is not None and str(written):
                    body = str(written)[:1500]
        return kind, title[:220], _clean(body, 1500)

    if kind == "sub":
        role = str(a.get("description") or a.get("role") or a.get("Role") or a.get("model") or "").strip()
        title = f"{nm_disp}: {role}" if role else nm_disp
        prompt = str(a.get("prompt") or a.get("Prompt") or "").strip()
        return kind, title[:220], _clean(prompt, 1500)

    # General tool / MCP / browser / schedule
    detail = ""
    for k in ("url", "query", "text", "label", "action", "app", "package", "file_path", "path", "seconds", "prompt"):
        v = a.get(k)
        if v not in (None, "", [], {}):
            detail = f"{k}={str(v).splitlines()[0][:120]}"
            break
    title = f"{nm_disp} {detail}".strip() if detail else nm_disp
    body = ""
    if a and not detail:
        try:
            body = json.dumps(a, ensure_ascii=False, indent=2)
        except Exception:
            body = str(a)
    return kind, title[:220], _clean(body, 2000)


def _is_error_result(msg, exit_code):
    if msg.get("is_error") or msg.get("error"):
        return True
    if exit_code is not None and exit_code != 0:
        return True
    txt = str(msg.get("content") or "").lstrip()
    return bool(re.match(r"^(Error:|ToolError:|Traceback \(most recent call last\)|\[timed out|\[stopped by)", txt))


def _chat_title(cid):
    if not cid:
        return ""
    try:
        meta = store.Chat(cid).meta()
        return str(meta.get("title") or cid[:12])
    except Exception:
        return str(cid)[:12]


def _push(entry):
    global _seq
    with _lock:
        _seq += 1
        entry["seq"] = _seq
        _global.append(entry)
        cid = entry.get("chat") or ""
        if cid:
            dq = _by_chat.get(cid)
            if dq is None:
                dq = deque(maxlen=MAX_PER_CHAT)
                _by_chat[cid] = dq
            dq.append(entry)
    return entry


def _remember_call(cid, call_id, info):
    if not call_id:
        return
    with _lock:
        if len(_call_meta) > 2000:
            # Drop oldest half deterministically
            for k in list(_call_meta.keys())[:1000]:
                _call_meta.pop(k, None)
        _call_meta[(cid, str(call_id))] = info


def _lookup_call(cid, call_id):
    if not call_id:
        return {}
    with _lock:
        return dict(_call_meta.get((cid, str(call_id))) or {})


def _make_entry(cid, kind, title, body="", ok=True, exit_code=None, secs=None,
                call_id="", tool="", sub_label="", t=None, live=False, diff="",
                cwd="", shell="", source=""):
    now_ms = int((t if t is not None else time.time()) * 1000)
    if now_ms < 10_000_000_000:
        now_ms = int(now_ms * 1000)
    rec = {
        "t": now_ms,
        "chat": cid,
        "kind": kind,
        "title": str(title or "").strip()[:260],
        "body": _clean(body) if body else "",
        "ok": bool(ok),
    }
    if exit_code is not None:
        rec["exit_code"] = exit_code
    if secs is not None:
        rec["secs"] = secs
    if call_id:
        rec["call_id"] = str(call_id)
    if tool:
        rec["tool"] = str(tool)
    if sub_label:
        rec["sub"] = str(sub_label)
    if live:
        rec["live"] = True
    if diff:
        rec["diff"] = _clean(diff, 4000)
    if cwd:
        rec["cwd"] = str(cwd)
    if shell:
        rec["shell"] = str(shell)
    if source:
        rec["source"] = str(source)
    return rec


def record(cid, ev, sub_label=""):
    """Normalize an agent.emit() event into the in-memory terminal ring buffer."""
    if not isinstance(ev, dict):
        return None
    t = ev.get("type")
    if t in ("delta", "reasoning", "tool_draft", "activity", "step", "step_cancelled",
             "stats", "title", "queued", "unqueued", "todos", "notes"):
        return None

    if t == "sub":
        inner = ev.get("event") or {}
        if not isinstance(inner, dict):
            return None
        it = inner.get("type")
        lbl = sub_label or str(inner.get("description") or inner.get("model") or ev.get("call") or "subagent")[:48]
        if it == "sub_start":
            return _push(_make_entry(
                cid, "sub", f"Subagent started: {inner.get('description') or inner.get('model') or 'agent'}",
                body=f"model: {inner.get('model') or 'default'}", sub_label=lbl,
            ))
        if it == "sub_end":
            st = str(inner.get("status") or "done")
            ok = st not in ("error", "failed")
            return _push(_make_entry(
                cid, "sub" if ok else "err", f"Subagent {st}: {lbl}",
                body=str(inner.get("answer") or "")[:1200], ok=ok, sub_label=lbl,
            ))
        return record(cid, inner, sub_label=lbl)

    if t == "term_shell_start":
        run_id = str(ev.get("run_id") or "")
        cmd = str(ev.get("cmd") or "").strip()
        first = cmd.splitlines()[0] if cmd else ""
        title = ("$ " + first[:180]) if first else "$ shell"
        entry = _make_entry(
            cid, "user_cmd", title, body="", call_id=run_id,
            tool=str(ev.get("shell") or "shell"), live=True,
            cwd=str(ev.get("cwd") or ""), shell=str(ev.get("shell") or ""), source="user",
        )
        _push(entry)
        if run_id:
            with _lock:
                if len(_user_runs) > 400:
                    for k in list(_user_runs.keys())[:200]:
                        _user_runs.pop(k, None)
                _user_runs[run_id] = entry
        return entry

    if t == "term_shell_output":
        run_id = str(ev.get("run_id") or "")
        chunk = ANSI_RE.sub("", str(ev.get("chunk") or "")).replace("\r\n", "\n")
        if not chunk:
            return None
        with _lock:
            entry = _user_runs.get(run_id)
            if entry is not None:
                cur = entry.get("body") or ""
                nxt = cur + chunk
                if len(nxt) > 16000:
                    nxt = "[... earlier output trimmed]\n" + nxt[-14000:]
                entry["body"] = nxt
                return entry
        return None

    if t == "term_shell_end":
        run_id = str(ev.get("run_id") or "")
        exit_code = ev.get("exit_code")
        stopped = bool(ev.get("stopped"))
        ok = (exit_code == 0) and not stopped
        secs = ev.get("secs")
        with _lock:
            entry = _user_runs.get(run_id)
            if entry is not None:
                entry["live"] = False
                entry["ok"] = ok
                if exit_code is not None:
                    entry["exit_code"] = exit_code
                if secs is not None:
                    entry["secs"] = secs
                if ev.get("cwd"):
                    entry["cwd"] = str(ev.get("cwd"))
                if stopped:
                    cur = entry.get("body") or ""
                    entry["body"] = (cur + ("\n" if cur and not cur.endswith("\n") else "") + "[interrupted: Ctrl+C]").strip()
                elif entry.get("body"):
                    entry["body"] = entry["body"].rstrip()
                return entry
        return None

    if t == "tool_start":
        c = ev.get("call") or {}
        name = c.get("name") or "tool"
        call_id = str(c.get("id") or "")
        raw_args = c.get("args") or c.get("arguments")
        kind, title, body = format_tool_call(name, raw_args)
        cmd_cwd = ""
        if kind == "cmd":
            try:
                from . import terminal_shell
                a = _parse_args(raw_args)
                cmd_str = str(a.get("command") or a.get("CommandLine") or a.get("cmd") or "")
                base_dir = terminal_shell.current_cwd(cid)
                detected = terminal_shell.extract_cmd_cwd(cmd_str, base_cwd=base_dir, args=a)
                if detected:
                    cmd_cwd = detected
                    terminal_shell.note_model_cwd(cid, detected)
                else:
                    cmd_cwd = base_dir
            except Exception:
                cmd_cwd = ""
        _remember_call(cid, call_id, {"name": name, "kind": kind, "title": title, "sub_label": sub_label, "cwd": cmd_cwd})
        return _push(_make_entry(
            cid, kind, title, body=body, call_id=call_id, tool=name, sub_label=sub_label, live=True, cwd=cmd_cwd,
        ))

    if t == "tool_output":
        chunk = _clean(ev.get("chunk") or "", 4000)
        if not chunk:
            return None
        call_id = str(ev.get("call_id") or "")
        info = _lookup_call(cid, call_id)
        return _push(_make_entry(
            cid, "out", info.get("title") or "stdout", body=chunk,
            call_id=call_id, tool=info.get("name") or "Bash", sub_label=sub_label or info.get("sub_label", ""),
            live=True,
        ))

    if t == "file":
        path = str(ev.get("path") or "").strip()
        change = str(ev.get("change") or "modified").strip()
        if path:
            return _push(_make_entry(cid, "file", f"File {change}: {path}", sub_label=sub_label))
        return None

    if t == "message":
        m = ev.get("message") or {}
        role = m.get("role")
        ts = m.get("ts")
        if role == "user":
            txt = str(m.get("content") or "").strip()
            if txt:
                return _push(_make_entry(cid, "turn", "User prompt", body=txt[:1200], sub_label=sub_label, t=ts))
            return None
        if role == "tool":
            call_id = str(m.get("tool_call_id") or "")
            info = _lookup_call(cid, call_id)
            name = str(m.get("name") or info.get("name") or "tool")
            ui = m.get("ui") if isinstance(m.get("ui"), dict) else {}
            exit_code = ui.get("exit")
            secs = ui.get("secs")
            diff = ui.get("diff") or ""
            is_err = _is_error_result(m, exit_code)
            base_kind = info.get("kind") or classify_tool(name)
            kind = "err" if is_err else ("out" if base_kind == "cmd" else base_kind)
            title = info.get("title") or f"{name} result"
            body = str(m.get("content") or "")
            return _push(_make_entry(
                cid, kind, title, body=body, ok=not is_err, exit_code=exit_code, secs=secs,
                call_id=call_id, tool=name, sub_label=sub_label or info.get("sub_label", ""),
                t=ts, diff=diff,
            ))
        if role == "check":
            ok = bool(m.get("ok", True))
            title = str(m.get("title") or ("Checks passed" if ok else "Checks failed"))
            body = str(m.get("content") or "")
            return _push(_make_entry(cid, "tool" if ok else "err", title, body=body, ok=ok, sub_label=sub_label, t=ts))
        if role == "error":
            return _push(_make_entry(cid, "err", "Error", body=str(m.get("content") or ""), ok=False, sub_label=sub_label, t=ts))
        if role == "ask":
            return _push(_make_entry(cid, "tool", str(m.get("title") or "Waiting for answer"), body=str(m.get("content") or ""), sub_label=sub_label, t=ts))
        return None

    if t == "waiting":
        txt = str(ev.get("text") or "").strip()
        if txt:
            return _push(_make_entry(cid, "step", txt, sub_label=sub_label))
        return None

    if t == "retry":
        att = ev.get("attempt")
        return _push(_make_entry(cid, "step", f"Model busy, retrying (attempt {att})", sub_label=sub_label))

    if t == "compacting":
        return _push(_make_entry(cid, "step", f"Compacting chat ({ev.get('why') or 'context'})", sub_label=sub_label))

    if t == "turn_end":
        return _push(_make_entry(cid, "turn", "Turn finished", sub_label=sub_label))

    return None


def _entries_from_messages(cid, msgs, sub_label=""):
    """Convert stored chat messages into terminal entries (fast, read-only)."""
    out = []
    calls = {}
    base_dir = ""
    try:
        from . import terminal_shell
        base_dir = terminal_shell._default_cwd_for_chat(cid)
    except Exception:
        base_dir = ""
    cur_dir = base_dir
    for m in msgs:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        ts = m.get("ts")
        if role == "user":
            txt = str(m.get("content") or "").strip()
            if txt:
                out.append(_make_entry(cid, "turn", "User prompt", body=txt[:800], sub_label=sub_label, t=ts))
        elif role == "assistant":
            for c in (m.get("tool_calls") or []):
                if not isinstance(c, dict):
                    continue
                call_id = str(c.get("id") or "")
                name = str(c.get("name") or "tool")
                args = c.get("arguments") or c.get("args") or ""
                kind, title, body = format_tool_call(name, args)
                cmd_cwd = ""
                if kind == "cmd":
                    try:
                        from . import terminal_shell
                        a = _parse_args(args)
                        cmd_str = str(a.get("command") or a.get("CommandLine") or a.get("cmd") or "")
                        detected = terminal_shell.extract_cmd_cwd(cmd_str, base_cwd=cur_dir or base_dir, args=a)
                        if detected:
                            cur_dir = detected
                        cmd_cwd = cur_dir or base_dir
                    except Exception:
                        cmd_cwd = ""
                calls[call_id] = {"name": name, "kind": kind, "title": title, "cwd": cmd_cwd}
                out.append(_make_entry(cid, kind, title, body=body, call_id=call_id, tool=name, sub_label=sub_label, t=ts, cwd=cmd_cwd))
        elif role == "tool":
            call_id = str(m.get("tool_call_id") or "")
            info = calls.get(call_id) or {}
            name = str(m.get("name") or info.get("name") or "tool")
            ui = m.get("ui") if isinstance(m.get("ui"), dict) else {}
            exit_code = ui.get("exit")
            secs = ui.get("secs")
            diff = ui.get("diff") or ""
            is_err = _is_error_result(m, exit_code)
            base_kind = info.get("kind") or classify_tool(name)
            kind = "err" if is_err else ("out" if base_kind == "cmd" else base_kind)
            title = info.get("title") or f"{name} result"
            body = str(m.get("content") or "")
            out.append(_make_entry(
                cid, kind, title, body=body, ok=not is_err, exit_code=exit_code, secs=secs,
                call_id=call_id, tool=name, sub_label=sub_label, t=ts, diff=diff,
            ))
        elif role == "check":
            ok = bool(m.get("ok", True))
            out.append(_make_entry(
                cid, "tool" if ok else "err",
                str(m.get("title") or ("Checks passed" if ok else "Checks failed")),
                body=str(m.get("content") or ""), ok=ok, sub_label=sub_label, t=ts,
            ))
        elif role == "error":
            out.append(_make_entry(cid, "err", "Error", body=str(m.get("content") or ""), ok=False, sub_label=sub_label, t=ts))
    return out


def snapshot(chat_id=None, scope="chat", limit=250):
    """Return initial terminal state for GET /api/terminal (This chat or All chats)."""
    limit = max(20, min(int(limit or 250), 500))
    scope = "all" if str(scope or "").lower() == "all" else "chat"
    title_cache = {}

    def title_for(c):
        if c not in title_cache:
            title_cache[c] = _chat_title(c)
        return title_cache[c]

    if scope == "all":
        with _lock:
            items = [dict(e) for e in list(_global)[-limit:]]
        for e in items:
            e["chat_title"] = title_for(e.get("chat") or "")
        # Also include currently active commands from activity.py
        active = []
        with activity._lock:
            cids = list(activity._act.keys())
        for c in cids:
            for s in activity.active_steps(c):
                active.append({**s, "chat": c, "chat_title": title_for(c)})
        return {"scope": "all", "chat": chat_id or "", "entries": items, "active": active, "shell": _shell_state(chat_id)}

    # scope == "chat"
    entries = []
    active = []
    if chat_id:
        try:
            _, _, msgs = store.Chat(chat_id).window(limit=140)
            entries = _entries_from_messages(chat_id, msgs)
        except Exception:
            entries = []

        # Include live active steps (including running command stdout tails) for this chat and its children
        active = [{**s, "chat": chat_id, "chat_title": title_for(chat_id)} for s in activity.active_steps(chat_id)]
        try:
            children = subagents.children_of(chat_id) or []
        except Exception:
            children = []
        child_ids = [ch.get("id") for ch in children if isinstance(ch, dict) and ch.get("id")]
        for ch in children:
            cid_sub = ch.get("id")
            if not cid_sub:
                continue
            sub_lbl = ch.get("name") or ch.get("title") or cid_sub[:10]
            for s in activity.active_steps(cid_sub):
                active.append({**s, "chat": cid_sub, "sub": sub_lbl, "chat_title": sub_lbl})

        # Append any live in-memory tool_output / recent subagent events not yet persisted to chat messages
        with _lock:
            live_buf = list(_by_chat.get(chat_id) or ())
            for cid_sub in child_ids:
                for e in (_by_chat.get(cid_sub) or ()):
                    ec = dict(e)
                    if not ec.get("sub"):
                        ec["sub"] = title_for(cid_sub)
                    live_buf.append(ec)
        seen_ids = {(e.get("call_id"), e.get("kind"), e.get("title")) for e in entries if e.get("call_id")}
        for e in live_buf[-80:]:
            key = (e.get("call_id"), e.get("kind"), e.get("title"))
            if e.get("source") == "user" or e.get("live") or (e.get("call_id") and key not in seen_ids) or e.get("sub"):
                ec = dict(e)
                ec["chat_title"] = title_for(ec.get("chat") or chat_id)
                entries.append(ec)

        # Attach chat_title and keep tail
        ct = title_for(chat_id)
        for e in entries:
            e.setdefault("chat_title", ct)
        entries.sort(key=lambda x: x.get("t") or 0)
        if len(entries) > limit:
            entries = entries[-limit:]

    return {"scope": "chat", "chat": chat_id or "", "entries": entries, "active": active, "shell": _shell_state(chat_id)}


def _shell_state(chat_id=None):
    try:
        from . import terminal_shell
        return terminal_shell.state(chat_id)
    except Exception:
        return {"cwd": "", "model_cwd": "", "follow_model": True, "shell": "", "shells": [], "running": None}
