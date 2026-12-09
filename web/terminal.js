'use strict';
// Live Terminal tab inside the Chats right-hand panel (Files | Preview | Notes | Terminal).
// Streams shell commands, live stdout/stderr, file ops, tool calls, subagent steps and errors
// for either the active chat (+ its subagents) or all chats.
(() => {
  const { S, $, LS, esc, el, api, toast } = window.KCH;
  const pane = $('pane-terminal');
  if (!pane) return;

  const MAX_ENTRIES = 500;
  const COLLAPSE_LINES = 14;
  const COLLAPSE_CHARS = 1400;
  const CMD_TOOLS = new Set([
    'bash', 'powershell', 'run_command', 'shell', 'exec_command', 'terminal', 'cmd', 'command', 'run_shell',
  ]);
  const FILE_TOOLS = new Set([
    'read', 'write', 'edit', 'multiedit', 'glob', 'grep',
    'read_file', 'write_file', 'edit_file', 'list_dir', 'find_by_name', 'grep_search',
    'view_file', 'replace_file_content', 'multi_replace_file_content',
  ]);
  const SUB_TOOLS = new Set(['agent', 'task', 'harness_agent', 'invoke_subagent']);
  const ANSI_RE = /\x1b\[[0-9;?]*[A-Za-z]/g;

  const T = {
    visible: false,
    connected: true,
    scope: LS.get('term:scope', 'chat') === 'all' ? 'all' : 'chat',
    filter: LS.get('term:filter', 'all') || 'all',
    wrap: LS.get('term:wrap', true) !== false,
    entries: [],            // normalized terminal entries currently loaded for active scope
    active: [],             // active running steps from /api/terminal
    cleared: false,
    autoScroll: true,
    unseenNew: 0,
    seq: 0,
    loadGen: 0,
    callMeta: new Map(),    // `${chat}:${call_id}` -> { name, kind, title, sub }
    liveNodes: new Map(),   // `${chat}:${call_id}` -> { entry, el, pre, head }
    userRuns: new Map(),    // run_id -> { entry, el, pre, head }
    tickTimer: null,
    shellState: { cwd: '', model_cwd: '', follow_model: true, shell: '', shells: [], running: null },
    history: Array.isArray(LS.get('term:history', [])) ? LS.get('term:history', []).slice(-100) : [],
    histIdx: -1,
    histDraft: '',
    comp: null,             // { prefix, suffix, candidates, idx }
    compGen: 0,
  };

  const feedEl = $('termFeed');
  const statusEl = $('termStatus');
  const statusTxt = $('termStatusText');
  const tabDot = $('termTabDot');
  const activeEl = $('termActive');
  const clearedBar = $('termClearedBar');
  const jumpBtn = $('termJumpBtn');
  const errCntEl = $('termErrCnt');
  const wrapBtn = $('termWrapBtn');
  const compEl = $('termComp');
  const cwdEl = $('termCwd');
  const followBtn = $('termFollowBtn');
  const shellSel = $('termShellSel');
  const inputRow = $('termInputRow');
  const ps1El = $('termPs1');
  const inputEl = $('termInput');
  const runBtn = $('termRunBtn');
  const stopBtn = $('termStopBtn');

  function shortPath(p) {
    const s = String(p || '').trim();
    if (!s) return '';
    const norm = s.replace(/\\/g, '/');
    const parts = norm.split('/').filter(Boolean);
    if (parts.length <= 2) return s;
    return '.../' + parts.slice(-2).join('/');
  }

  function applyShellState(st) {
    if (!st || typeof st !== 'object') return;
    if ('cwd' in st) T.shellState.cwd = st.cwd || '';
    if ('model_cwd' in st) T.shellState.model_cwd = st.model_cwd || '';
    if ('follow_model' in st) T.shellState.follow_model = !!st.follow_model;
    if ('shell' in st && st.shell) T.shellState.shell = st.shell;
    if (Array.isArray(st.shells) && st.shells.length) T.shellState.shells = st.shells;
    if ('running' in st) T.shellState.running = st.running || null;
    paintShellBar();
  }

  function paintShellBar() {
    const st = T.shellState;
    if (cwdEl) {
      cwdEl.textContent = st.cwd || '(no directory)';
      cwdEl.title = st.cwd
        ? `Working directory: ${st.cwd}` + (st.model_cwd && st.model_cwd !== st.cwd ? `\nModel dir: ${st.model_cwd}` : '')
        : 'Current working directory';
    }
    if (followBtn) {
      followBtn.classList.toggle('on', !!st.follow_model);
      followBtn.title = st.follow_model
        ? 'Following model directory changes (click to stay in your own folder)'
        : 'Not following model directory changes (click to auto-follow model cd)';
    }
    if (shellSel && Array.isArray(st.shells) && st.shells.length) {
      const sig = st.shells.map((x) => x.id).join(',');
      if (shellSel.dataset.sig !== sig) {
        shellSel.dataset.sig = sig;
        shellSel.textContent = '';
        for (const sh of st.shells) {
          const opt = document.createElement('option');
          opt.value = sh.id;
          opt.textContent = sh.label || sh.id;
          shellSel.appendChild(opt);
        }
      }
      if (st.shell && shellSel.value !== st.shell) shellSel.value = st.shell;
    }
    const running = !!st.running;
    if (inputRow) inputRow.classList.toggle('running', running);
    if (ps1El) ps1El.textContent = running ? '>' : '$';
    if (inputEl) {
      inputEl.placeholder = running
        ? 'Type stdin and press Enter, or Ctrl+C / Stop to interrupt...'
        : 'Type a command (cd, ls, git status, python...)';
    }
    if (runBtn) runBtn.textContent = running ? 'Send' : 'Run';
    if (stopBtn) stopBtn.hidden = !running;
  }

  async function jumpToDir(dir) {
    if (!dir) return;
    try {
      const r = await api('/api/terminal/config', { chat: S.chat || '', cwd: dir });
      applyShellState(r);
      toast(`cd ${shortPath(r.cwd || dir)}`, 1400);
      inputEl?.focus();
    } catch (e) {
      toast(e.message || 'Could not change directory');
    }
  }

  function cleanText(s, limit = 6000) {
    const out = String(s || '').replace(ANSI_RE, '').replace(/\r\n/g, '\n').replace(/\s+$/, '');
    if (out.length > limit) return out.slice(0, limit) + `\n[... truncated, ${out.length - limit} more chars]`;
    return out;
  }

  function parseArgs(raw) {
    if (raw && typeof raw === 'object') return raw;
    if (typeof raw === 'string' && raw.trim()) {
      try { const v = JSON.parse(raw); if (v && typeof v === 'object') return v; } catch { /* ignore */ }
    }
    return {};
  }

  function classifyTool(name) {
    const low = String(name || '').trim().toLowerCase();
    if (CMD_TOOLS.has(low) || low.endsWith('_command') || low.endsWith('shell')) return 'cmd';
    if (FILE_TOOLS.has(low) || low.startsWith('file_')) return 'file';
    if (SUB_TOOLS.has(low) || low.includes('subagent') || low.endsWith('__harness_agent')) return 'sub';
    return 'tool';
  }

  function formatToolCall(name, rawArgs) {
    const a = parseArgs(rawArgs);
    const kind = classifyTool(name);
    const nm = String(name || 'tool');
    const disp = nm.startsWith('mcp__') ? nm.split('__').slice(1).join(' ') : nm;

    if (kind === 'cmd') {
      const cmd = String(a.command || a.CommandLine || a.cmd || '').trim();
      const first = cmd ? cmd.split('\n')[0] : '';
      const title = first ? `$ ${first.slice(0, 180)}` : `$ ${disp}`;
      const body = (cmd.includes('\n') || cmd.length > 180) ? cleanText(cmd, 3000) : '';
      return { kind, title, body };
    }
    if (kind === 'file') {
      const p = String(a.file_path || a.path || a.Path || a.target_file || a.TargetFile || a.pattern || a.SearchDirectory || '').trim();
      const extra = a.pattern && p && p !== a.pattern ? ` (${a.pattern})` : '';
      const title = `${disp} ${p}${extra}`.trim().slice(0, 220);
      let body = '';
      const editsList = Array.isArray(a.Edits) ? a.Edits : (Array.isArray(a.edits) ? a.edits : (Array.isArray(a.ReplacementChunks) ? a.ReplacementChunks : null));
      if (editsList && editsList.length) {
        const parts = [];
        for (const item of editsList.slice(0, 6)) {
          if (!item || typeof item !== 'object') continue;
          const oldS = item.Target ?? item.old_string ?? item.TargetContent ?? '';
          const newS = item.Replacement ?? item.new_string ?? item.ReplacementContent ?? '';
          if (oldS || newS) parts.push(`- ${String(oldS).slice(0, 400)}\n+ ${String(newS).slice(0, 400)}`);
        }
        body = cleanText(parts.join('\n\n'), 1500);
      } else if ((a.Target ?? a.old_string ?? a.TargetContent) !== undefined || (a.Replacement ?? a.new_string ?? a.ReplacementContent) !== undefined) {
        const oldS = a.Target ?? a.old_string ?? a.TargetContent ?? '';
        const newS = a.Replacement ?? a.new_string ?? a.ReplacementContent ?? '';
        body = cleanText(`- ${String(oldS).slice(0, 600)}\n+ ${String(newS).slice(0, 600)}`, 1500);
      } else {
        const written = a.content ?? a.Content ?? a.text ?? a.CodeContent;
        if (written !== undefined && written !== null && String(written)) {
          body = cleanText(String(written), 1500);
        }
      }
      return { kind, title, body };
    }
    if (kind === 'sub') {
      const role = String(a.description || a.role || a.Role || a.model || '').trim();
      const title = (role ? `${disp}: ${role}` : disp).slice(0, 220);
      const body = cleanText(a.prompt || a.Prompt || '', 1500);
      return { kind, title, body };
    }
    let detail = '';
    for (const k of ['url', 'query', 'text', 'label', 'action', 'app', 'package', 'file_path', 'path', 'seconds', 'prompt']) {
      const v = a[k];
      if (v !== undefined && v !== null && v !== '') {
        detail = `${k}=${String(v).split('\n')[0].slice(0, 120)}`;
        break;
      }
    }
    const title = (detail ? `${disp} ${detail}` : disp).slice(0, 220);
    let body = '';
    if (!detail && Object.keys(a).length) {
      try { body = cleanText(JSON.stringify(a, null, 2), 2000); } catch { /* ignore */ }
    }
    return { kind, title, body };
  }

  function isErrorResult(m, exitCode) {
    if (m.is_error || m.error) return true;
    if (exitCode !== undefined && exitCode !== null && exitCode !== 0) return true;
    const txt = String(m.content || '').trimStart();
    return /^(Error:|ToolError:|Traceback \(most recent call last\)|\[timed out|\[stopped by)/.test(txt);
  }

  function chatTitle(cid) {
    if (!cid) return '';
    if (cid === S.chat && S.meta?.title) return S.meta.title;
    const found = (S.chats || []).find((c) => c.id === cid)
      || (S.embeddedSubs || []).find((c) => c.id === cid);
    return found?.title || found?.name || cid.slice(0, 10);
  }

  function isSubOfActive(cid) {
    if (!cid || !S.chat) return false;
    return (S.embeddedSubs || []).some((x) => x.id === cid);
  }

  function subLabelFor(cid) {
    const sub = (S.embeddedSubs || []).find((x) => x.id === cid);
    return sub ? (sub.name || sub.title || cid.slice(0, 10)) : '';
  }

  function fmtTime(ms) {
    if (!ms) return '--:--:--';
    let n = Number(ms);
    if (n < 1e11) n *= 1000;
    const d = new Date(n);
    if (Number.isNaN(d.getTime())) return '--:--:--';
    return d.toTimeString().slice(0, 8);
  }

  function tagFor(e) {
    switch (e.kind) {
      case 'turn': return 'TURN';
      case 'cmd': return 'CMD';
      case 'user_cmd': return 'YOU';
      case 'out': return e.exit_code !== undefined && e.exit_code !== null ? `OUT:${e.exit_code}` : 'OUT';
      case 'err': return e.exit_code !== undefined && e.exit_code !== null ? `ERR:${e.exit_code}` : 'ERR';
      case 'file': return 'FILE';
      case 'tool': return 'TOOL';
      case 'sub': return 'SUB';
      case 'step': return 'STEP';
      default: return String(e.kind || 'LOG').toUpperCase();
    }
  }

  function matchesFilter(e, f = T.filter) {
    switch (f) {
      case 'all': return true;
      case 'cmd': return e.kind === 'cmd' || e.kind === 'user_cmd' || e.kind === 'out' || (e.kind === 'err' && (e.exit_code !== undefined && e.exit_code !== null || classifyTool(e.tool) === 'cmd'));
      case 'user': return e.kind === 'user_cmd' || e.source === 'user';
      case 'file': return e.kind === 'file';
      case 'tool': return e.kind === 'tool' || e.kind === 'step';
      case 'sub': return e.kind === 'sub' || !!e.sub;
      case 'err': return e.kind === 'err' || e.ok === false || (e.exit_code !== undefined && e.exit_code !== null && e.exit_code !== 0);
      default: return true;
    }
  }

  function matchesScope(cid) {
    if (T.scope === 'all') return true;
    if (!S.chat) return false;
    return cid === S.chat || isSubOfActive(cid);
  }

  function countErrors() {
    let n = 0;
    for (const e of T.entries) if (matchesFilter(e, 'err')) n++;
    return n;
  }

  function updateBadges() {
    const errs = countErrors();
    errCntEl.hidden = errs === 0;
    errCntEl.textContent = errs > 99 ? '99+' : String(errs);

    const activeBusy = (T.scope === 'all'
      ? (S.busy.size > 0)
      : (!!S.chat && (S.busy.has(S.chat) || (S.embeddedSubs || []).some((x) => x.busy))))
      || !!T.shellState.running;
    const anyBusy = S.busy.size > 0 || !!T.shellState.running;

    statusEl.classList.toggle('live', T.connected && activeBusy);
    statusEl.classList.toggle('idle', T.connected && !activeBusy);
    statusEl.classList.toggle('off', !T.connected);
    statusTxt.textContent = !T.connected ? 'Offline' : (activeBusy ? 'Live' : 'Ready');

    if (tabDot) {
      tabDot.classList.toggle('live', T.connected && (activeBusy || anyBusy));
      tabDot.classList.toggle('err', !activeBusy && errs > 0);
    }
  }

  function renderDiff(text) {
    const frag = document.createDocumentFragment();
    const lines = String(text || '').split('\n');
    for (let i = 0; i < lines.length; i++) {
      const ln = lines[i];
      const sp = document.createElement('span');
      sp.className = ln.startsWith('+') && !ln.startsWith('+++') ? 'dl-add'
        : ln.startsWith('-') && !ln.startsWith('---') ? 'dl-del'
        : ln.startsWith('@@') ? 'dl-hunk' : 'dl-ctx';
      sp.textContent = ln + (i + 1 < lines.length ? '\n' : '');
      frag.appendChild(sp);
    }
    return frag;
  }

  function buildEntryNode(e) {
    const row = el('div', `term-entry k-${e.kind || 'out'}${e.live ? ' is-live' : ''}${e.ok === false ? ' is-err' : ''}`);
    const head = el('div', 'term-row-head');
    head.appendChild(el('span', 'term-ts', fmtTime(e.t)));
    head.appendChild(el('span', `term-tag k-${e.kind || 'out'}`, tagFor(e)));

    if (T.scope === 'all' && e.chat) {
      const cb = el('button', 'term-chat-pill', e.chat_title || chatTitle(e.chat));
      cb.type = 'button';
      cb.title = 'Open this chat';
      cb.onclick = () => { if (e.chat !== S.chat) window.openChat?.(e.chat); };
      head.appendChild(cb);
    }
    if (e.sub) {
      head.appendChild(el('span', 'term-sub-pill', `sub:${e.sub}`));
    }
    if (e.shell && e.kind === 'user_cmd') {
      head.appendChild(el('span', 'term-shell-pill', e.shell));
    }
    if (e.cwd && (e.kind === 'cmd' || e.kind === 'user_cmd')) {
      const cp = el('button', 'term-cwd-pill', shortPath(e.cwd));
      cp.type = 'button';
      cp.title = `${e.cwd}\nClick to cd here in the terminal`;
      cp.onclick = (ev) => { ev.stopPropagation(); jumpToDir(e.cwd); };
      head.appendChild(cp);
    }
    if (e.title) {
      const ttl = el('span', 'term-title', e.title);
      ttl.title = e.title;
      head.appendChild(ttl);
    }
    if (e.kind === 'user_cmd' && !e.live && e.exit_code !== undefined && e.exit_code !== null) {
      const ex = el('span', `term-exit-pill ${e.exit_code === 0 ? 'ok' : 'err'}`, `exit ${e.exit_code}`);
      head.appendChild(ex);
    }
    if (e.secs !== undefined && e.secs !== null) {
      head.appendChild(el('span', 'term-dur', `${e.secs}s`));
    }
    row.appendChild(head);

    const hasDiff = !!e.diff;
    const rawBody = hasDiff ? e.diff : (e.body || '');
    let preNode = null;
    if (rawBody) {
      const lines = rawBody.split('\n');
      const needsFold = !e.live && (lines.length > COLLAPSE_LINES || rawBody.length > COLLAPSE_CHARS);
      const pre = el('pre', 'term-pre' + (hasDiff ? ' is-diff' : ''));
      preNode = pre;
      if (needsFold) {
        const preview = lines.slice(0, COLLAPSE_LINES - 2).join('\n').slice(0, COLLAPSE_CHARS);
        if (hasDiff) pre.appendChild(renderDiff(preview));
        else pre.textContent = preview;
        row.appendChild(pre);
        const tog = el('button', 'term-fold', `Show all ${lines.length} lines`);
        tog.type = 'button';
        let open = false;
        tog.onclick = () => {
          open = !open;
          pre.textContent = '';
          if (open) {
            if (hasDiff) pre.appendChild(renderDiff(rawBody));
            else pre.textContent = rawBody;
            tog.textContent = 'Collapse';
          } else {
            if (hasDiff) pre.appendChild(renderDiff(preview));
            else pre.textContent = preview;
            tog.textContent = `Show all ${lines.length} lines`;
          }
        };
        row.appendChild(tog);
      } else {
        if (hasDiff) pre.appendChild(renderDiff(rawBody));
        else pre.textContent = rawBody;
        row.appendChild(pre);
      }
      if (e.live && e.call_id) {
        T.liveNodes.set(`${e.chat || ''}:${e.call_id}`, { entry: e, el: row, pre, head });
      }
    } else if (e.live && e.call_id) {
      const pre = el('pre', 'term-pre');
      pre.hidden = true;
      preNode = pre;
      row.appendChild(pre);
      T.liveNodes.set(`${e.chat || ''}:${e.call_id}`, { entry: e, el: row, pre, head });
    }
    if (e.kind === 'user_cmd' && e.live && e.call_id) {
      T.userRuns.set(e.call_id, { entry: e, el: row, pre: preNode, head });
    }
    return row;
  }

  function nearBottom() {
    return feedEl.scrollHeight - feedEl.scrollTop - feedEl.clientHeight <= 52;
  }

  function scrollBottom() {
    feedEl.scrollTop = feedEl.scrollHeight;
    T.autoScroll = true;
    T.unseenNew = 0;
    jumpBtn.hidden = true;
  }

  function updateJumpBtn() {
    if (T.autoScroll) {
      jumpBtn.hidden = true;
      T.unseenNew = 0;
    } else {
      jumpBtn.hidden = false;
      jumpBtn.textContent = T.unseenNew > 0 ? `↓ Live (${T.unseenNew} new)` : '↓ Live';
    }
  }

  function renderAll() {
    T.liveNodes.clear();
    T.userRuns.clear();
    feedEl.classList.toggle('nowrap', !T.wrap);
    wrapBtn.classList.toggle('on', T.wrap);
    clearedBar.hidden = !T.cleared;

    const vis = T.entries.filter((e) => matchesFilter(e));
    feedEl.textContent = '';
    if (!vis.length) {
      const empty = el('div', 'term-empty');
      empty.textContent = T.cleared
        ? 'Terminal cleared. New commands and tool output will stream here.'
        : (T.filter === 'all'
          ? (T.scope === 'all' ? 'Waiting for live agent activity across chats...' : 'No commands or tool calls in this chat yet. Live output will appear here as the agent works.')
          : `No ${T.filter} entries in this view.`);
      feedEl.appendChild(empty);
    } else {
      const frag = document.createDocumentFragment();
      for (const e of vis) frag.appendChild(buildEntryNode(e));
      feedEl.appendChild(frag);
    }
    updateBadges();
    paintActive();
    if (T.autoScroll) scrollBottom();
    else updateJumpBtn();
  }

  function appendEntry(e) {
    e._seq = ++T.seq;
    T.entries.push(e);
    if (T.entries.length > MAX_ENTRIES) {
      T.entries.splice(0, T.entries.length - MAX_ENTRIES);
    }
    updateBadges();
    if (!T.visible) return;
    if (!matchesFilter(e)) return;

    const empty = feedEl.querySelector('.term-empty');
    if (empty) empty.remove();

    const wasPinned = T.autoScroll || nearBottom();
    feedEl.appendChild(buildEntryNode(e));
    // Keep DOM bounded too
    while (feedEl.children.length > MAX_ENTRIES) {
      feedEl.firstElementChild?.remove();
    }
    if (wasPinned) {
      scrollBottom();
    } else {
      T.autoScroll = false;
      T.unseenNew++;
      updateJumpBtn();
    }
  }

  function paintActive() {
    // Combine backend snapshot active items + live S.act for scope
    const list = [];
    const seen = new Set();
    const pushAct = (cid, what, since, line, sub) => {
      const key = `${cid}:${what}`;
      if (!what || seen.has(key)) return;
      seen.add(key);
      const sec = since ? Math.max(0, Math.round(Date.now() / 1000 - since)) : 0;
      const dur = sec >= 60 ? `${Math.floor(sec / 60)}m ${sec % 60}s` : `${sec}s`;
      list.push({ cid, what, dur, line, sub });
    };

    if (T.scope === 'all') {
      for (const cid of S.busy) {
        const a = S.act?.[cid];
        if (a?.what) pushAct(cid, a.what, a.since || (a.at ? a.at / 1000 : 0), a.line || '', '');
      }
      for (const s of T.active) pushAct(s.chat, s.what, s.since, s.tail ? s.tail.trim().split('\n').pop() : '', s.sub || '');
    } else if (S.chat) {
      const a = S.act?.[S.chat];
      if (S.busy.has(S.chat) && a?.what) pushAct(S.chat, a.what, a.since || (a.at ? a.at / 1000 : 0), a.line || '', '');
      for (const s of T.active) {
        if (s.chat === S.chat || isSubOfActive(s.chat)) {
          pushAct(s.chat, s.what, s.since, s.tail ? s.tail.trim().split('\n').pop() : '', s.sub || '');
        }
      }
    }

    if (!list.length) {
      activeEl.hidden = true;
      activeEl.textContent = '';
      return;
    }
    activeEl.hidden = false;
    activeEl.textContent = '';
    for (const item of list.slice(0, 3)) {
      const row = el('div', 'term-act-row');
      const left = el('span', 'term-act-what');
      const prefix = item.sub ? `[sub:${item.sub}] ` : (T.scope === 'all' ? `[${chatTitle(item.cid)}] ` : '');
      left.textContent = `${prefix}${item.what}`;
      row.append(el('span', 'term-spin'), left, el('span', 'term-act-dur', item.dur));
      activeEl.appendChild(row);
      if (item.line) {
        activeEl.appendChild(el('div', 'term-act-line', item.line));
      }
    }
  }

  function startTicker() {
    if (T.tickTimer) return;
    T.tickTimer = setInterval(() => {
      if (T.visible) {
        paintActive();
        updateBadges();
      }
    }, 1000);
  }

  function entriesFromClientMsgs(cid, msgs) {
    const out = [];
    const calls = new Map();
    const ct = chatTitle(cid);
    for (const m of (msgs || [])) {
      if (!m || typeof m !== 'object') continue;
      const t = m.ts ? (m.ts > 1e12 ? m.ts : m.ts * 1000) : Date.now();
      if (m.role === 'user' && m.content) {
        out.push({ t, chat: cid, chat_title: ct, kind: 'turn', title: 'User prompt', body: cleanText(m.content, 800), ok: true });
      } else if (m.role === 'assistant' && Array.isArray(m.tool_calls)) {
        for (const c of m.tool_calls) {
          const fc = formatToolCall(c.name, c.arguments);
          calls.set(c.id, { name: c.name, ...fc });
          out.push({ t, chat: cid, chat_title: ct, kind: fc.kind, title: fc.title, body: fc.body, ok: true, call_id: c.id, tool: c.name });
        }
      } else if (m.role === 'tool') {
        const info = calls.get(m.tool_call_id) || {};
        const name = m.name || info.name || 'tool';
        const ui = m.ui && typeof m.ui === 'object' ? m.ui : {};
        const err = isErrorResult(m, ui.exit);
        const baseKind = info.kind || classifyTool(name);
        const kind = err ? 'err' : (baseKind === 'cmd' ? 'out' : baseKind);
        out.push({
          t, chat: cid, chat_title: ct, kind,
          title: info.title || `${name} result`,
          body: cleanText(m.content || ''),
          diff: ui.diff ? cleanText(ui.diff, 4000) : '',
          ok: !err, exit_code: ui.exit, secs: ui.secs,
          call_id: m.tool_call_id || '', tool: name,
        });
      } else if (m.role === 'check') {
        const ok = m.ok !== false;
        out.push({ t, chat: cid, chat_title: ct, kind: ok ? 'tool' : 'err', title: m.title || (ok ? 'Checks passed' : 'Checks failed'), body: cleanText(m.content || ''), ok });
      } else if (m.role === 'error') {
        out.push({ t, chat: cid, chat_title: ct, kind: 'err', title: 'Error', body: cleanText(m.content || ''), ok: false });
      }
    }
    return out.slice(-MAX_ENTRIES);
  }

  async function loadSnapshot(force = false) {
    const gen = ++T.loadGen;
    const scope = T.scope;
    const cid = S.chat || '';
    if (T.cleared && !force) return;

    // Immediate instant paint from client S.msgs when switching to This chat
    if (scope === 'chat' && cid && Array.isArray(S.msgs) && S.msgs.length && !T.entries.length) {
      T.entries = entriesFromClientMsgs(cid, S.msgs);
      if (T.visible) renderAll();
    }

    try {
      const qs = `scope=${encodeURIComponent(scope)}&limit=250` + (cid ? `&chat=${encodeURIComponent(cid)}` : '');
      const r = await api('/api/terminal?' + qs);
      if (gen !== T.loadGen) return;
      if (r.shell) applyShellState(r.shell);
      T.active = Array.isArray(r.active) ? r.active : [];
      const fetched = Array.isArray(r.entries) ? r.entries : [];
      // If backend returned entries, use them; else fall back to S.msgs for this chat
      T.entries = fetched.length
        ? fetched.slice(-MAX_ENTRIES)
        : (scope === 'chat' && cid ? entriesFromClientMsgs(cid, S.msgs) : []);
      // If an active command already has a live tail, ensure a live entry shows it
      for (const s of T.active) {
        if (s.tail) {
          const exists = T.entries.some((e) => e.call_id && e.call_id === s.id && e.body);
          if (!exists) {
            T.entries.push({
              t: (s.since || Date.now() / 1000) * 1000,
              chat: s.chat || cid,
              chat_title: s.chat_title || chatTitle(s.chat || cid),
              sub: s.sub || '',
              kind: 'out',
              title: s.what || 'Running command',
              body: cleanText(s.tail, 4000),
              ok: true,
              call_id: s.id || '',
              live: true,
            });
          }
        }
      }
      T.cleared = false;
      if (T.visible) renderAll();
      else updateBadges();
    } catch {
      if (gen !== T.loadGen) return;
      if (scope === 'chat' && cid) {
        T.entries = entriesFromClientMsgs(cid, S.msgs);
        if (T.visible) renderAll();
      }
    }
  }

  function ingestEvent(ev, subLabel = '') {
    if (!ev || typeof ev !== 'object') return;
    const cid = ev.chat || '';

    // Interactive user shell & cwd events (may apply even if no chat id)
    if (ev.type === 'term_cwd') {
      if (!cid || cid === (S.chat || '')) applyShellState(ev);
      return;
    }
    if (ev.type === 'term_shell_start') {
      if (cid && !matchesScope(cid)) return;
      const runId = String(ev.run_id || '');
      const cmd = String(ev.cmd || '').trim();
      const first = cmd ? cmd.split('\n')[0] : '';
      const entry = {
        t: Date.now(), chat: cid, chat_title: chatTitle(cid),
        kind: 'user_cmd', source: 'user',
        title: first ? `$ ${first.slice(0, 180)}` : '$ shell',
        body: '', ok: true, live: true, call_id: runId,
        cwd: ev.cwd || T.shellState.cwd || '', shell: ev.shell || T.shellState.shell || '',
      };
      if (!cid || cid === (S.chat || '')) {
        applyShellState({
          cwd: ev.cwd || T.shellState.cwd,
          shell: ev.shell || T.shellState.shell,
          running: { run_id: runId, cmd, cwd: ev.cwd || '', shell: ev.shell || '', since: Date.now() / 1000 },
        });
      }
      if (!T.entries.some((x) => x.call_id && x.call_id === runId)) {
        appendEntry(entry);
      }
      return;
    }
    if (ev.type === 'term_shell_output') {
      const runId = String(ev.run_id || '');
      const chunk = String(ev.chunk || '').replace(ANSI_RE, '').replace(/\r\n/g, '\n');
      if (!chunk) return;
      const rec = T.userRuns.get(runId);
      const entry = rec?.entry || T.entries.find((x) => x.call_id === runId);
      if (entry) {
        entry.body = (entry.body || '') + chunk;
        if (entry.body.length > 16000) {
          entry.body = '[... earlier output trimmed]\n' + entry.body.slice(-14000);
        }
        if (T.visible && rec?.pre) {
          const wasPinned = T.autoScroll || nearBottom();
          rec.pre.hidden = false;
          rec.pre.textContent = entry.body;
          if (wasPinned) scrollBottom();
        }
      }
      return;
    }
    if (ev.type === 'term_shell_end') {
      const runId = String(ev.run_id || '');
      const rec = T.userRuns.get(runId);
      const entry = rec?.entry || T.entries.find((x) => x.call_id === runId);
      const stopped = !!ev.stopped;
      const exitCode = ev.exit_code;
      const ok = exitCode === 0 && !stopped;
      if (entry) {
        entry.live = false;
        entry.ok = ok;
        entry.exit_code = exitCode;
        entry.secs = ev.secs;
        if (stopped) {
          const cur = entry.body || '';
          entry.body = (cur + (cur && !cur.endsWith('\n') ? '\n' : '') + '[interrupted: Ctrl+C]').trim();
        } else if (entry.body) {
          entry.body = entry.body.replace(/\s+$/, '');
        }
        if (rec) {
          rec.el?.classList.remove('is-live');
          rec.el?.classList.toggle('is-err', !ok);
          if (rec.pre && entry.body) {
            rec.pre.hidden = false;
            rec.pre.textContent = entry.body;
          }
          if (rec.head) {
            if (exitCode !== undefined && exitCode !== null) {
              rec.head.appendChild(el('span', `term-exit-pill ${ok ? 'ok' : 'err'}`, `exit ${exitCode}`));
            }
            if (ev.secs !== undefined && ev.secs !== null) {
              rec.head.appendChild(el('span', 'term-dur', `${ev.secs}s`));
            }
          }
          T.userRuns.delete(runId);
        }
      }
      if (!cid || cid === (S.chat || '')) {
        applyShellState({ cwd: ev.cwd || T.shellState.cwd, running: null });
      }
      updateBadges();
      return;
    }

    if (!cid) return;

    // Handle subagent wrapper event (forwarded onto parent chat)
    if (ev.type === 'sub' && ev.event) {
      if (!matchesScope(cid)) return;
      const inner = ev.event;
      const lbl = subLabel || String(inner.description || inner.model || ev.call || 'subagent').slice(0, 48);
      if (inner.type === 'sub_start') {
        appendEntry({
          t: Date.now(), chat: cid, chat_title: chatTitle(cid), sub: lbl,
          kind: 'sub', title: `Subagent started: ${inner.description || inner.model || 'agent'}`,
          body: `model: ${inner.model || 'default'}`, ok: true,
        });
        return;
      }
      if (inner.type === 'sub_end') {
        const st = String(inner.status || 'done');
        const ok = st !== 'error' && st !== 'failed';
        appendEntry({
          t: Date.now(), chat: cid, chat_title: chatTitle(cid), sub: lbl,
          kind: ok ? 'sub' : 'err', title: `Subagent ${st}: ${lbl}`,
          body: cleanText(inner.answer || '', 1200), ok,
        });
        return;
      }
      ingestEvent({ ...inner, chat: cid }, lbl);
      return;
    }

    if (!matchesScope(cid)) return;
    const effSub = subLabel || (cid !== S.chat && isSubOfActive(cid) ? subLabelFor(cid) : '');
    const ct = chatTitle(cid);

    switch (ev.type) {
      case 'tool_start': {
        const c = ev.call || {};
        const fc = formatToolCall(c.name, c.args || c.arguments);
        const key = `${cid}:${c.id || ''}`;
        if (c.id) T.callMeta.set(key, { name: c.name, ...fc, sub: effSub });
        appendEntry({
          t: Date.now(), chat: cid, chat_title: ct, sub: effSub,
          kind: fc.kind, title: fc.title, body: fc.body, ok: true,
          call_id: c.id || '', tool: c.name || '', live: true,
          cwd: fc.kind === 'cmd' ? (T.shellState.model_cwd || T.shellState.cwd || '') : '',
        });
        break;
      }
      case 'tool_output': {
        const chunk = cleanText(ev.chunk || '', 4000);
        if (!chunk) break;
        const callId = String(ev.call_id || '');
        const key = `${cid}:${callId}`;
        const existing = callId ? T.liveNodes.get(key) : null;
        if (existing) {
          existing.entry.body = existing.entry.body ? (existing.entry.body + '\n' + chunk) : chunk;
          if (existing.entry.body.length > 16000) {
            existing.entry.body = '[... earlier output trimmed]\n' + existing.entry.body.slice(-14000);
          }
          if (T.visible && existing.pre) {
            const wasPinned = T.autoScroll || nearBottom();
            existing.pre.hidden = false;
            existing.pre.textContent = existing.entry.body;
            if (wasPinned) scrollBottom();
          }
        } else {
          const info = T.callMeta.get(key) || {};
          appendEntry({
            t: Date.now(), chat: cid, chat_title: ct, sub: effSub || info.sub || '',
            kind: 'out', title: info.title || 'stdout', body: chunk, ok: true,
            call_id: callId, tool: info.name || 'Bash', live: true,
          });
        }
        break;
      }
      case 'file': {
        if (ev.path) {
          appendEntry({
            t: Date.now(), chat: cid, chat_title: ct, sub: effSub,
            kind: 'file', title: `File ${ev.change || 'modified'}: ${ev.path}`, body: '', ok: true,
          });
        }
        break;
      }
      case 'message': {
        const m = ev.message;
        if (!m) break;
        const t = m.ts ? (m.ts > 1e12 ? m.ts : m.ts * 1000) : Date.now();
        if (m.role === 'user' && m.content) {
          appendEntry({ t, chat: cid, chat_title: ct, sub: effSub, kind: 'turn', title: 'User prompt', body: cleanText(m.content, 800), ok: true });
        } else if (m.role === 'tool') {
          const callId = String(m.tool_call_id || '');
          const key = `${cid}:${callId}`;
          const info = T.callMeta.get(key) || {};
          const liveNode = T.liveNodes.get(key);
          if (liveNode) {
            liveNode.entry.live = false;
            liveNode.el?.classList.remove('is-live');
            T.liveNodes.delete(key);
          }
          const name = m.name || info.name || 'tool';
          const ui = m.ui && typeof m.ui === 'object' ? m.ui : {};
          const err = isErrorResult(m, ui.exit);
          const baseKind = info.kind || classifyTool(name);
          const kind = err ? 'err' : (baseKind === 'cmd' ? 'out' : baseKind);
          appendEntry({
            t, chat: cid, chat_title: ct, sub: effSub || info.sub || '',
            kind, title: info.title || `${name} result`,
            body: cleanText(m.content || ''),
            diff: ui.diff ? cleanText(ui.diff, 4000) : '',
            ok: !err, exit_code: ui.exit, secs: ui.secs,
            call_id: callId, tool: name,
          });
        } else if (m.role === 'check') {
          const ok = m.ok !== false;
          appendEntry({ t, chat: cid, chat_title: ct, sub: effSub, kind: ok ? 'tool' : 'err', title: m.title || (ok ? 'Checks passed' : 'Checks failed'), body: cleanText(m.content || ''), ok });
        } else if (m.role === 'error') {
          appendEntry({ t, chat: cid, chat_title: ct, sub: effSub, kind: 'err', title: 'Error', body: cleanText(m.content || ''), ok: false });
        } else if (m.role === 'ask') {
          appendEntry({ t, chat: cid, chat_title: ct, sub: effSub, kind: 'tool', title: m.title || 'Waiting for answer', body: cleanText(m.content || ''), ok: true });
        }
        break;
      }
      case 'waiting':
        if (ev.text) appendEntry({ t: Date.now(), chat: cid, chat_title: ct, sub: effSub, kind: 'step', title: ev.text, body: '', ok: true });
        break;
      case 'retry':
        appendEntry({ t: Date.now(), chat: cid, chat_title: ct, sub: effSub, kind: 'step', title: `Model busy, retrying (${ev.attempt || '?'})`, body: '', ok: true });
        break;
      case 'compacting':
        appendEntry({ t: Date.now(), chat: cid, chat_title: ct, sub: effSub, kind: 'step', title: `Compacting chat (${ev.why || 'context'})`, body: '', ok: true });
        break;
      case 'activity':
        if (T.visible) paintActive();
        updateBadges();
        break;
      case 'turn_end':
        T.active = T.active.filter((x) => x.chat !== cid);
        for (const [k, v] of T.liveNodes.entries()) {
          if (k.startsWith(cid + ':')) {
            v.entry.live = false;
            v.el?.classList.remove('is-live');
            T.liveNodes.delete(k);
          }
        }
        appendEntry({ t: Date.now(), chat: cid, chat_title: ct, sub: effSub, kind: 'turn', title: 'Turn finished', body: '', ok: true });
        if (T.visible) paintActive();
        break;
      default:
        break;
    }
  }

  function formatPlain(entries) {
    return entries.map((e) => {
      const src = e.sub ? `sub:${e.sub}` : (e.chat_title || chatTitle(e.chat) || 'chat');
      const head = `[${fmtTime(e.t)}] ${tagFor(e)} (${src})${e.title ? ' ' + e.title : ''}${e.secs != null ? ` (${e.secs}s)` : ''}`;
      const body = e.diff || e.body || '';
      return body ? `${head}\n${body}` : head;
    }).join('\n\n');
  }

  /* ---------------------------------------------------------------- UI controls */
  // Scope toggle (This chat / All chats)
  document.querySelectorAll('#termScope button[data-scope]').forEach((b) => {
    b.classList.toggle('on', b.dataset.scope === T.scope);
    b.onclick = () => {
      const next = b.dataset.scope === 'all' ? 'all' : 'chat';
      if (next === T.scope) return;
      T.scope = next;
      LS.set('term:scope', next);
      document.querySelectorAll('#termScope button[data-scope]').forEach((x) => x.classList.toggle('on', x.dataset.scope === next));
      T.cleared = false;
      T.entries = [];
      T.autoScroll = true;
      loadSnapshot(true);
    };
  });

  // Filter chips
  document.querySelectorAll('#termFilters button[data-filter]').forEach((b) => {
    b.classList.toggle('on', b.dataset.filter === T.filter);
    b.onclick = () => {
      T.filter = b.dataset.filter || 'all';
      LS.set('term:filter', T.filter);
      document.querySelectorAll('#termFilters button[data-filter]').forEach((x) => x.classList.toggle('on', x.dataset.filter === T.filter));
      renderAll();
    };
  });

  // Wrap toggle
  wrapBtn.classList.toggle('on', T.wrap);
  wrapBtn.onclick = () => {
    T.wrap = !T.wrap;
    LS.set('term:wrap', T.wrap);
    wrapBtn.classList.toggle('on', T.wrap);
    feedEl.classList.toggle('nowrap', !T.wrap);
  };

  // Copy button
  $('termCopyBtn').onclick = async () => {
    const vis = T.entries.filter((e) => matchesFilter(e));
    if (!vis.length) { toast('Nothing to copy'); return; }
    const txt = formatPlain(vis);
    try {
      await navigator.clipboard.writeText(txt);
      toast(`Copied ${vis.length} terminal ${vis.length === 1 ? 'entry' : 'entries'}`);
    } catch {
      const ta = document.createElement('textarea');
      ta.value = txt;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
      toast(`Copied ${vis.length} terminal ${vis.length === 1 ? 'entry' : 'entries'}`);
    }
  };

  // Clear + Restore buttons
  $('termClearBtn').onclick = () => {
    T.entries = [];
    T.cleared = true;
    T.autoScroll = true;
    T.unseenNew = 0;
    renderAll();
  };
  $('termRestoreBtn').onclick = () => {
    T.cleared = false;
    T.autoScroll = true;
    loadSnapshot(true);
  };

  // Smart auto-scroll detection
  feedEl.addEventListener('scroll', () => {
    const atBottom = nearBottom();
    if (atBottom && !T.autoScroll) {
      T.autoScroll = true;
      T.unseenNew = 0;
      updateJumpBtn();
    } else if (!atBottom && T.autoScroll) {
      T.autoScroll = false;
      updateJumpBtn();
    }
  }, { passive: true });
  jumpBtn.onclick = () => scrollBottom();

  /* ---------------------------------------------------------------- Tab autocomplete */
  function clearComp() {
    T.comp = null;
    T.compGen++;
    if (compEl) {
      compEl.hidden = true;
      compEl.textContent = '';
    }
  }

  function applyCompReplacement(prefix, replacement, suffix, addSpace) {
    if (!inputEl) return;
    const trail = (addSpace && (!suffix || !/^\s/.test(suffix))) ? ' ' : '';
    const nextVal = prefix + replacement + trail + suffix;
    const nextPos = prefix.length + replacement.length + trail.length;
    inputEl.value = nextVal;
    inputEl.setSelectionRange(nextPos, nextPos);
    inputEl.focus({ preventScroll: true });
  }

  function paintComp() {
    if (!compEl) return;
    const c = T.comp;
    if (!c || !c.candidates.length) {
      compEl.hidden = true;
      compEl.textContent = '';
      return;
    }
    compEl.hidden = false;
    compEl.textContent = '';
    const maxShow = 24;
    const shown = c.candidates.slice(0, maxShow);
    shown.forEach((item, i) => {
      const b = el('button', `term-comp-item k-${item.kind || 'file'}${i === c.idx ? ' on' : ''}`, item.label);
      b.type = 'button';
      b.role = 'option';
      b.setAttribute('aria-selected', i === c.idx ? 'true' : 'false');
      b.onclick = (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const addSpace = item.kind !== 'dir';
        const { prefix, suffix } = c;
        clearComp();
        applyCompReplacement(prefix, item.insert, suffix, addSpace);
      };
      compEl.appendChild(b);
    });
    if (c.candidates.length > maxShow) {
      compEl.appendChild(el('span', 'term-comp-more', `+${c.candidates.length - maxShow} more`));
    }
    const active = compEl.querySelector('.term-comp-item.on');
    if (active && typeof active.scrollIntoView === 'function') {
      active.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
  }

  async function handleTabComplete(backwards) {
    if (!inputEl || T.shellState.running) return;
    // Fast client-side cycle when an active candidate list is already open
    if (T.comp && T.comp.candidates.length > 1) {
      const c = T.comp;
      const n = c.candidates.length;
      if (c.idx === -1) {
        c.idx = backwards ? n - 1 : 0;
      } else {
        c.idx = (c.idx + (backwards ? -1 : 1) + n) % n;
      }
      const chosen = c.candidates[c.idx];
      applyCompReplacement(c.prefix, chosen.insert, c.suffix, false);
      paintComp();
      return;
    }

    const line = inputEl.value;
    const cursor = inputEl.selectionStart != null ? inputEl.selectionStart : line.length;
    const gen = ++T.compGen;
    try {
      const r = await api('/api/terminal/complete', {
        chat: S.chat || '',
        line,
        cursor,
        shell: T.shellState.shell || undefined,
      });
      if (gen !== T.compGen) return;
      const list = Array.isArray(r?.candidates) ? r.candidates : [];
      if (!list.length) {
        clearComp();
        return;
      }
      const start = Math.max(0, Math.min(Number(r.replace_start ?? cursor), line.length));
      const end = Math.max(start, Math.min(Number(r.replace_end ?? cursor), line.length));
      const prefix = line.slice(0, start);
      const suffix = line.slice(end);
      const typed = line.slice(start, end);

      if (list.length === 1) {
        const only = list[0];
        clearComp();
        applyCompReplacement(prefix, only.insert, suffix, only.kind !== 'dir');
        return;
      }

      const common = String(r.common || '');
      const extended = common.length > typed.length;
      T.comp = { prefix, suffix, candidates: list, idx: extended ? -1 : (backwards ? list.length - 1 : 0) };
      if (extended) {
        applyCompReplacement(prefix, common, suffix, false);
      } else {
        const chosen = list[T.comp.idx];
        applyCompReplacement(prefix, chosen.insert, suffix, false);
      }
      paintComp();
    } catch {
      clearComp();
    }
  }

  /* ---------------------------------------------------------------- Interactive shell prompt */
  function pushHistory(cmd) {
    const s = String(cmd || '').trim();
    if (!s) return;
    if (T.history[T.history.length - 1] !== s) {
      T.history.push(s);
      if (T.history.length > 100) T.history = T.history.slice(-100);
      LS.set('term:history', T.history);
    }
    T.histIdx = -1;
    T.histDraft = '';
  }

  async function submitPrompt(overrideCmd) {
    clearComp();
    const raw = overrideCmd !== undefined ? String(overrideCmd) : String(inputEl?.value || '');
    const running = T.shellState.running;
    if (running && overrideCmd === undefined) {
      try {
        await api('/api/terminal/stdin', { chat: S.chat || '', data: raw + '\n' });
        if (inputEl) inputEl.value = '';
        const rec = T.userRuns.get(running.run_id);
        if (rec?.entry) {
          rec.entry.body = (rec.entry.body || '') + (rec.entry.body && !rec.entry.body.endsWith('\n') ? '\n' : '') + `> ${raw}\n`;
          if (rec.pre) { rec.pre.hidden = false; rec.pre.textContent = rec.entry.body; }
          if (T.autoScroll || nearBottom()) scrollBottom();
        }
      } catch (e) {
        toast(e.message || 'Could not send input');
      }
      return;
    }
    const cmd = raw.trim();
    if (!cmd) return;
    if (overrideCmd === undefined && inputEl) inputEl.value = '';
    pushHistory(cmd);
    T.autoScroll = true;
    try {
      const r = await api('/api/terminal/run', {
        chat: S.chat || '',
        command: cmd,
        shell: T.shellState.shell || undefined,
      });
      if (r && r.cwd) applyShellState({ cwd: r.cwd, shell: r.shell || T.shellState.shell });
    } catch (e) {
      toast(e.message || 'Could not run command');
    }
  }

  async function stopRunning() {
    try {
      await api('/api/terminal/stop', { chat: S.chat || '' });
    } catch (e) {
      toast(e.message || 'Could not stop command');
    }
  }

  if (runBtn) runBtn.onclick = () => submitPrompt();
  if (stopBtn) stopBtn.onclick = () => stopRunning();

  if (followBtn) {
    followBtn.onclick = async () => {
      try {
        const r = await api('/api/terminal/config', { chat: S.chat || '', follow_model: !T.shellState.follow_model });
        applyShellState(r);
      } catch (e) {
        toast(e.message || 'Could not update setting');
      }
    };
  }
  if (shellSel) {
    shellSel.onchange = async () => {
      try {
        const r = await api('/api/terminal/config', { chat: S.chat || '', shell: shellSel.value });
        applyShellState(r);
      } catch (e) {
        toast(e.message || 'Could not switch shell');
      }
    };
  }
  if (inputEl) {
    inputEl.addEventListener('input', () => {
      if (T.comp) clearComp();
    });
    inputEl.addEventListener('keydown', (ev) => {
      if (ev.key === 'Tab' && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
        ev.preventDefault();
        handleTabComplete(!!ev.shiftKey);
        return;
      }
      if (ev.key === 'Escape' && T.comp) {
        ev.preventDefault();
        clearComp();
        return;
      }
      if (ev.key === 'Enter' && !ev.isComposing) {
        ev.preventDefault();
        submitPrompt();
        return;
      }
      if (ev.key === 'ArrowUp' && !T.shellState.running) {
        clearComp();
        if (!T.history.length) return;
        ev.preventDefault();
        if (T.histIdx === -1) {
          T.histDraft = inputEl.value;
          T.histIdx = T.history.length - 1;
        } else if (T.histIdx > 0) {
          T.histIdx--;
        }
        inputEl.value = T.history[T.histIdx] || '';
        inputEl.setSelectionRange(inputEl.value.length, inputEl.value.length);
        return;
      }
      if (ev.key === 'ArrowDown' && !T.shellState.running) {
        clearComp();
        if (T.histIdx === -1) return;
        ev.preventDefault();
        if (T.histIdx < T.history.length - 1) {
          T.histIdx++;
          inputEl.value = T.history[T.histIdx] || '';
        } else {
          T.histIdx = -1;
          inputEl.value = T.histDraft || '';
        }
        inputEl.setSelectionRange(inputEl.value.length, inputEl.value.length);
        return;
      }
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'c') {
        const hasSel = inputEl.selectionStart !== inputEl.selectionEnd;
        if (T.shellState.running) {
          ev.preventDefault();
          stopRunning();
        } else if (!hasSel && inputEl.value) {
          ev.preventDefault();
          inputEl.value = '';
          T.histIdx = -1;
        }
        return;
      }
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'l') {
        ev.preventDefault();
        $('termClearBtn')?.click();
      }
    });
  }

  // Click anywhere in terminal feed focuses the command input without breaking text selection
  feedEl.addEventListener('mouseup', (ev) => {
    if (ev.button !== 0) return;
    if (ev.target.closest('button, a, input, select')) return;
    const sel = String(window.getSelection?.()?.toString() || '');
    if (sel) return;
    inputEl?.focus({ preventScroll: true });
  });

  startTicker();

  window.KCT = {
    onShown(shown) {
      T.visible = !!shown;
      if (T.visible) {
        if (!T.cleared) loadSnapshot();
        else renderAll();
        setTimeout(() => { if (T.visible && !document.body.classList.contains('phone')) inputEl?.focus({ preventScroll: true }); }, 40);
      }
    },
    onOpenChat(id) {
      clearComp();
      if (T.scope === 'chat') {
        T.cleared = false;
        T.entries = [];
        T.autoScroll = true;
        if (T.visible) loadSnapshot(true);
        else updateBadges();
      } else {
        api('/api/terminal/state?chat=' + encodeURIComponent(id || '')).then(applyShellState).catch(() => {});
        updateBadges();
      }
    },
    onEvent(ev) {
      ingestEvent(ev);
    },
    onConn(ok) {
      T.connected = !!ok;
      updateBadges();
      if (ok && T.visible && !T.cleared) loadSnapshot();
    },
    onBusy() {
      updateBadges();
      if (T.visible) paintActive();
    },
    open() {
      if (window.KCH?.setRight) window.KCH.setRight(true);
      else window.KCH?.showRight?.();
      window.KCF?.showPane?.('terminal');
    },
    run(cmd) {
      return submitPrompt(cmd);
    },
    stop() {
      return stopRunning();
    },
    state() {
      return { ...T.shellState };
    },
  };
})();
