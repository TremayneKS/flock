'use strict';
/* Settings: model connections (presets for subscriptions, API keys and local models, or any OpenAI-compatible endpoint),
   the model-server launcher when the profile has one, tools and MCP servers, importing skills and MCP servers from
   Claude Code and Codex, and updates (Flock itself and its tools). */
(() => {
  const { S, $, esc, el, api, toast } = window.KCH;
  const dlg = $('dialog');
  const KIND = { anthropic: 'Anthropic API', openai: 'OpenAI-compatible', 'opencode-go': 'OpenCode Go', 'claude-code': 'Claude Code CLI', codex: 'Codex CLI', agy: 'Antigravity CLI' };

  function pages() {
    const p = [['connections', 'Connections']];
    if (S.cfg?.features?.runtime) p.push(['runtime', S.runtime?.label || 'Model server']);
    p.push(['tools', 'Tools'], ['import', 'Import'], ['updates', 'Updates']);
    if (DESKTOP) p.push(['phone', 'Phone']);        // set up on the computer only, never from the phone it serves
    return p.concat([['general', 'General']]);
  }

  function open(page = 'connections', adding = false) {
    dlg.innerHTML = `<div class="dlg"><nav><h2>Settings</h2>${pages().map(([k, l]) => `<button data-p="${k}">${esc(l)}</button>`).join('')}<div class="spacer"></div><button data-close>Close</button></nav><div class="body" id="setBody"></div></div>`;
    dlg.querySelectorAll('nav [data-p]').forEach((b) => { b.onclick = () => show(b.dataset.p); });
    dlg.querySelector('[data-close]').onclick = () => dlg.close();
    dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); }, { once: true });
    dlg.showModal();
    markUpdate(lastApp);
    show(page);
    if (adding) editEp($('setBody'), null);
  }
  $('setBtn').onclick = () => open();
  document.addEventListener('keydown', (e) => {          // Ctrl+, opens Settings, as in most desktop apps
    if ((e.ctrlKey || e.metaKey) && e.key === ',' && !dlg.open) { e.preventDefault(); open(); }
  });

  function show(p) {
    dlg.querySelectorAll('nav [data-p]').forEach((b) => b.classList.toggle('on', b.dataset.p === p));
    const body = $('setBody');
    body.innerHTML = '';
    ({ connections, runtime, tools, import: imports, updates, phone, general })[p](body);
  }

  async function refreshCfg() {
    const st = await api('/api/state');
    S.cfg = st.config; S.runtime = st.runtime;
    window.KCH.applyFeatures?.();
  }
  async function after(r) { S.cfg = r.config; await refreshCfg(); window.KCH.repaint?.(); }

  /* ---- connections */
  const QUICK_API_PRESETS = [
    ['anthropic', 'Anthropic API'],
    ['openai', 'OpenAI'],
    ['gemini', 'Gemini'],
    ['deepseek', 'DeepSeek'],
    ['openrouter', 'OpenRouter'],
  ];

  function connections(body) {
    const accHead = el('div', 'set-sec-head');
    accHead.innerHTML = '<h3>Accounts (sign in with your plan)</h3><button type="button" class="link" data-refresh>Refresh status</button>';
    body.appendChild(accHead);
    body.appendChild(el('p', 'muted', 'Use your Claude or ChatGPT subscription with no API key. Install the CLI and sign in right here.'));
    const cliHost = el('div', '');
    body.appendChild(cliHost);
    const cliMount = window.KCH.cliAuth?.mount(cliHost, {
      mode: 'settings',
      fresh: true,
      onConnected: async () => { await refreshCfg(); show('connections'); },
    });
    accHead.querySelector('[data-refresh]').onclick = async () => {
      await cliMount?.refresh(true);
      toast('Account status refreshed');
    };
    window.KCH.onCliConfigChanged = () => {
      if (dlg.open && dlg.querySelector('nav [data-p="connections"]')?.classList.contains('on') && cliHost.isConnected) {
        show('connections');
      }
    };

    const quickHead = el('div', 'set-sec-head');
    quickHead.innerHTML = '<h3>Quick add API key</h3>';
    body.appendChild(quickHead);
    const qRow = el('div', 'set-quick-api');
    for (const [pid, label] of QUICK_API_PRESETS) {
      const b = el('button', 'qc-pill', '+ ' + label);
      b.type = 'button';
      b.dataset.pid = pid;
      b.onclick = () => editEp(body, null, pid);
      qRow.appendChild(b);
    }
    const moreBtn = el('button', 'ghost', 'All providers & local models...');
    moreBtn.type = 'button';
    moreBtn.onclick = () => editEp(body, null);
    qRow.appendChild(moreBtn);
    body.appendChild(qRow);
    api('/api/presets').then((r) => {
      if (!qRow.isConnected) return;
      const byId = Object.fromEntries((r.presets || []).map((p) => [p.preset, p]));
      qRow.querySelectorAll('[data-pid]').forEach((b) => {
        const p = byId[b.dataset.pid];
        if (p?.env_key_present) {
          b.textContent = '+ ' + b.textContent.replace(/^\+ /, '').replace(/ •$/, '') + ' •';
          b.title = `${p.name} (${p.key_env} detected)`;
        }
      });
    }).catch(() => {});

    body.appendChild(el('h3', '', 'Model connections'));
    body.appendChild(el('p', 'muted', 'Keys are saved in their own files (never in settings JSON) and are never shown again.'));
    if (!S.cfg.endpoints.length) body.appendChild(el('p', 'muted', 'Nothing is connected yet. Sign in above or pick an API key provider.'));
    for (const ep of S.cfg.endpoints) {
      const c = el('div', 'card');
      const shown = ep.show_in_picker !== false;
      const epSt = (S.statuses || {})[ep.id];
      let stPillHtml = '';
      if (ep.kind === 'claude-code' || ep.kind === 'codex') {
        const stKey = epSt?.cli_state || (epSt?.state === 'ready' ? 'ready' : epSt?.state === 'signed out' ? 'needs_signin' : epSt?.state === 'offline' ? 'not_installed' : '');
        if (stKey === 'ready') stPillHtml = '<span class="cli-pill ready">Ready</span>';
        else if (stKey === 'needs_signin') stPillHtml = '<span class="cli-pill warn">Needs sign-in</span>';
        else if (stKey === 'not_installed') stPillHtml = '<span class="cli-pill off">Not installed</span>';
      } else if (ep.kind in { openai: 1, anthropic: 1, 'opencode-go': 1 } && !ep.has_key && !/127\.0\.0\.1|localhost/.test(ep.base || '')) {
        stPillHtml = '<span class="cli-pill warn">Needs key</span>';
      } else if (epSt?.state === 'ready') {
        stPillHtml = '<span class="cli-pill ready">Ready</span>';
      }
      const tags = [KIND[ep.kind] || ep.kind, ep.id === S.cfg.endpoint ? 'default' : '', !shown ? 'hidden from picker' : '',
        ep.from_profile ? (ep.detected ? 'found on this computer' : 'profile') : ''].filter(Boolean);
      const dotCls = epSt?.state === 'ready' ? ' ok' : epSt?.state === 'signed out' ? ' wait' : epSt?.state === 'offline' ? ' bad' : '';
      c.innerHTML = `<div class="top"><span class="dot${dotCls}"></span><b>${esc(ep.name)}</b>${stPillHtml}${tags.map((t) => `<span class="tag">${esc(t)}</span>`).join('')}<span class="spacer"></span>` +
        `<button class="link" data-a="pick" title="Show or hide in the model picker">${shown ? 'Hide' : 'Show'}</button>` +
        `<button class="link" data-a="test">Test</button><button class="link" data-a="edit">Edit</button><button class="link danger-link" data-a="del">Remove</button></div>` +
        `<div class="sub">${esc(ep.base || '')} ${ep.model ? '· model ' + esc(ep.model) : ep.kind === 'claude-code' || ep.kind === 'codex' ? '· the CLI\'s default model' : ''} · window ${KCH.fmtK(ep.context)}${ep.runtime ? ' · started by the harness (' + esc(ep.runtime) + ')' : ''}${ep.vision ? ' · sees images' : ''}${ep.effort_default ? ' · effort ' + esc((ep.levels || []).find((x) => x.id === ep.effort_default)?.label || ep.effort_default) : ''}${ep.key_source ? ' · key from ' + esc(ep.key_source) : ''}</div>`;
      c.querySelector('[data-a="pick"]').onclick = async () => {
        try {
          await after(await api('/api/endpoints', { endpoint: { id: ep.id, show_in_picker: !shown } }));
          show('connections');
          toast(!shown ? `${ep.name} shown in picker` : `${ep.name} hidden from picker (connection kept)`);
        } catch (err) { toast(err.message); }
      };
      c.querySelector('[data-a="test"]').onclick = async () => {
        const d = c.querySelector('.dot');
        d.className = 'dot wait';
        const r = await api('/api/endpoints/health?id=' + encodeURIComponent(ep.id)).catch((e) => ({ ok: false, error: e.message }));
        d.className = 'dot ' + (r.ok ? 'ok' : 'bad');
        toast(r.ok ? `${ep.name} is ready${r.n_ctx ? ` (server window ${r.n_ctx.toLocaleString()} tokens)` : r.detail ? ` (${r.detail})` : ''}` : `${ep.name}: ${r.error || 'no answer'}`);
      };
      c.querySelector('[data-a="edit"]').onclick = () => editEp(body, ep);
      c.querySelector('[data-a="del"]').onclick = async () => {
        if (!window.confirm(`Remove ${ep.name}?${ep.from_profile ? ' (It comes from profile.json or was found on this computer: it is hidden, not deleted.)' : ' Its saved key is deleted too.'}`)) return;
        await after(await api('/api/endpoints/delete', { id: ep.id })); show('connections');
      };
      body.appendChild(c);
    }
    const add = el('button', 'primary', 'Add a connection');
    add.onclick = () => editEp(body, null);
    body.appendChild(add);
  }

  async function editEp(body, ep, initialPreset = '') {
    const presets = ep ? [] : (await api('/api/presets')).presets;
    const blank = { name: '', kind: 'openai', base: 'http://127.0.0.1:8080/v1', model: '', context: 128000, max_output: 16384 };
    const picked = (!ep && initialPreset) ? presets.find((x) => x.preset === initialPreset) : null;
    let e = ep ? { ...ep } : picked ? { ...blank, ...picked } : { ...blank };
    body.innerHTML = `<h3>${ep ? 'Edit ' + esc(ep.name) : 'New connection'}</h3>`;
    const f = el('div', 'form');
    const groups = {};
    for (const p of presets) (groups[p.group] = groups[p.group] || []).push(p);
    f.innerHTML = (ep ? '' : `<label>Start from</label><select id="epPreset"><option value="">Choose...</option>${Object.entries(groups).map(([g, ps]) => `<optgroup label="${esc(g)}">${ps.map((p) => `<option value="${esc(p.preset)}">${esc(p.name)}${p.env_key_present ? ' (env key detected)' : ''}</option>`).join('')}</optgroup>`).join('')}</select><div></div><div class="muted" id="epHelp"></div>`) +
      `<label>Name</label><input id="epName">` +
      `<label>Type</label><select id="epKind">${Object.entries(KIND).map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join('')}</select>` +
      `<label class="api">Base URL</label><input class="api" id="epBase" placeholder="http://127.0.0.1:8080/v1">` +
      `<label>Model name</label><input id="epModel" placeholder="what the server calls it">` +
      `<label class="api">API key</label><input class="api" id="epKey" type="password" autocomplete="off">` +
      `<label>Context window</label><input id="epCtx" type="number">` +
      `<label class="cli">Default effort</label><div class="cli"><select id="epEffort"></select><div class="muted" id="epEffortHint">New chats start here; the top bar changes it for one chat, from its next message.</div></div>` +
      `<label class="api">Max output</label><input class="api" id="epOut" type="number">` +
      `<label class="api">Options</label><div class="chk api"><input type="checkbox" id="epLlama"> llama.cpp server (prompt cache, thinking switch)</div>` +
      `<label>Model picker</label><div class="chk"><input type="checkbox" id="epPicker"> show in the model picker</div>`;
    body.appendChild(f);
    const cliBox = el('div', '');
    body.appendChild(cliBox);
    const setHelp = (p) => {
      const h = $('epHelp');
      if (!h) return;
      h.innerHTML = esc(p?.help || '') + (p?.key_url ? ` <a class="qc-keylink" href="${esc(p.key_url)}" target="_blank" rel="noopener">Get a key</a>` : '');
    };
    const renderCliInline = () => {
      cliBox.innerHTML = '';
      const tool = e.kind === 'claude-code' ? 'claude' : e.kind === 'codex' ? 'codex' : '';
      if (tool && window.KCH.cliAuth?.mount) {
        window.KCH.cliAuth.mount(cliBox, { tools: [tool], mode: 'inline', fresh: false });
      }
    };
    const fill = () => {
      $('epName').value = e.name || ''; $('epKind').value = e.kind || 'openai'; $('epBase').value = e.base || '';
      $('epModel').value = e.model || ''; $('epCtx').value = e.context || 128000; $('epOut').value = e.max_output || 16384;
      $('epLlama').checked = !!e.llama;
      $('epPicker').checked = e.show_in_picker !== false;
      $('epKey').placeholder = e.has_key ? `saved (${e.key_source || 'set'}); leave empty to keep` : e.env_key_present ? `detected in ${e.key_env} (or paste to override)` : e.key_env ? `paste a key, or set ${e.key_env}` : 'optional for local servers';
      const cli = e.kind === 'claude-code' || e.kind === 'codex' || e.kind === 'agy';
      f.querySelectorAll('.api').forEach((x) => { x.hidden = cli; });
      f.querySelectorAll('.cli').forEach((x) => { x.hidden = !cli; });
      const lv = (S.cfg.effort_levels || {})[e.kind] || [];
      $('epEffort').innerHTML = lv.map((x) => `<option value="${esc(x.id)}">${esc(x.label)}: ${esc(x.hint)}</option>`).join('');
      if (lv.length) $('epEffort').value = lv.some((x) => x.id === e.effort) ? e.effort : (e.effort_default || lv[0].id);
      renderCliInline();
    };
    if (picked && $('epPreset')) {
      $('epPreset').value = picked.preset;
      setHelp(picked);
    }
    fill();
    if (picked && !$('epKey').hidden) setTimeout(() => $('epKey')?.focus(), 0);
    $('epKind').onchange = () => { e.kind = $('epKind').value; fill(); };
    $('epPreset')?.addEventListener('change', () => {
      const p = presets.find((x) => x.preset === $('epPreset').value);
      e = p ? { ...blank, ...p } : { ...blank };
      setHelp(p);
      fill();
    });
    const row = el('div', '', '');
    row.style.display = 'flex'; row.style.gap = '8px';
    const save = el('button', 'primary', 'Save');
    const cancel = el('button', 'ghost', 'Cancel');
    row.append(save, cancel);
    body.appendChild(row);
    cancel.onclick = () => show('connections');
    save.onclick = async () => {
      const out = { id: ep?.id, preset: ep ? undefined : ($('epPreset').value || undefined), name: $('epName').value.trim() || 'Model',
        kind: $('epKind').value, model: $('epModel').value.trim(), context: +$('epCtx').value || 128000,
        show_in_picker: $('epPicker').checked };
      if (!['claude-code', 'codex', 'agy'].includes(out.kind)) {
        Object.assign(out, { base: $('epBase').value.trim(), max_output: +$('epOut').value || 16384, llama: $('epLlama').checked });
      } else if ($('epEffort').value) out.effort = $('epEffort').value;
      if ($('epKey').value) out.key = $('epKey').value;
      try { await after(await api('/api/endpoints', { endpoint: out })); show('connections'); toast('Saved'); } catch (err) { toast(err.message); }
    };
  }

  /* ---- the model-server launcher (profile.json "runtime") */
  const RUNNING = ['ready', 'starting', 'warming'];
  async function runtime(body) {
    await refreshCfg();
    const r = S.runtime || {};
    body.innerHTML = `<h3>${esc(r.label || 'Model server')}</h3><p class="muted">Started by the harness for ${esc(S.cfg.endpoints.find((e) => e.id === r.endpoint)?.name || r.endpoint)}, from the launcher in profile.json. It keeps running when the harness closes; stop it here.</p>`;
    const choices = Object.entries(r.choices || {});
    if (choices.length) {
      const grid = el('div', 'gpus');
      grid.style.display = 'grid'; grid.style.gridTemplateColumns = `repeat(${Math.min(3, choices.length)},1fr)`; grid.style.gap = '8px';
      for (const [id, g] of choices) {
        const on = r.choice === id && RUNNING.includes(r.state);
        const b = el('button', 'gpu' + (on ? ' on' : ''), `<b>${esc(g.label || id)}</b>${g.speed ? `<span>${esc(g.speed)}</span>` : ''}${g.rate ? `<span>${g.rate} ${esc(r.unit || '')}/hour</span>` : ''}${g.note ? `<span>${esc(g.note)}</span>` : ''}`);
        b.onclick = async () => {
          try {
            if (RUNNING.includes(r.state) && r.choice !== id) { toast(`${r.choice_label} keeps running. Press Stop first, then pick ${g.label || id}.`, 6000); return; }
            if (RUNNING.includes(r.state)) return;
            await api('/api/runtime/start', { choice: id });
            toast('Starting ' + (g.label || id));
            setTimeout(() => show('runtime'), 800);
          } catch (e) { toast(e.message); }
        };
        grid.appendChild(b);
      }
      body.appendChild(grid);
    }
    const st = el('div', 'card');
    st.innerHTML = `<div class="top"><span class="dot ${r.state === 'ready' || r.state === 'external' ? 'ok' : ['starting', 'warming', 'stopping'].includes(r.state) ? 'wait' : r.state === 'failed' ? 'bad' : ''}"></span><b>${esc(r.state)}</b><span class="sub">${esc(r.detail || '')}</span><span class="spacer"></span>${RUNNING.includes(r.state) ? '<button class="danger" id="rtStop">Stop</button>' : (!choices.length && r.state !== 'external' ? '<button class="primary" id="rtStart">Start</button>' : '')}</div>` +
      (['ready', 'warming'].includes(r.state) ? `<div class="sub">${esc(r.choice_label || r.label)} up ${Math.round(r.up_min)} min${r.rate ? `, about ${r.cost} ${esc(r.unit || '')}` : ''}</div>` : '') +
      (r.log ? `<div class="sub">Log: ${esc(r.log)}</div>` : '') + (r.tail?.length ? `<pre style="margin:0;font:11px/1.5 var(--mono);color:var(--soft);white-space:pre-wrap;max-height:12rem;overflow:auto">${esc(r.tail.join('\n'))}</pre>` : '');
    body.appendChild(st);
    st.querySelector('#rtStop')?.addEventListener('click', async () => { await api('/api/runtime/stop', {}); toast('Stopping'); setTimeout(() => show('runtime'), 800); });
    st.querySelector('#rtStart')?.addEventListener('click', async () => { try { await api('/api/runtime/start', {}); toast('Starting'); } catch (e) { toast(e.message); } setTimeout(() => show('runtime'), 800); });
    const keys = Object.keys(r.settings || {});
    if (keys.length) {
      const f = el('div', 'form');
      f.innerHTML = keys.map((k) => `<label>${esc(r.setting_labels?.[k] || k)}</label><input data-k="${esc(k)}" value="${esc(String(r.settings[k]))}">`).join('');
      body.appendChild(f);
      const sv = el('button', 'ghost', 'Save (used at the next start)');
      sv.onclick = async () => {
        const settings = {};
        f.querySelectorAll('[data-k]').forEach((i) => { const old = r.settings[i.dataset.k]; settings[i.dataset.k] = typeof old === 'number' ? +i.value : i.value; });
        await api('/api/config', { runtime: { settings } });
        toast('Saved');
      };
      body.appendChild(sv);
    }
  }

  /* ---- tools */
  async function tools(body) {
    await refreshCfg();
    body.innerHTML = '<h3>Tools</h3><p class="muted">Built in: Read, Write, Edit, Bash, Glob, Grep, TodoWrite, Notes, Skill. These come from MCP servers:</p>';
    for (const [name, m] of Object.entries(S.cfg.mcp)) {
      const row = el('div', 'imp');
      const label = { web: 'Web search and fetch (web, news, papers, clean page text)', browser: 'Browser (Playwright, headless, its own profile)' }[name] || name;
      row.innerHTML = `<button class="switch ${m.enabled && m.installed ? 'on' : ''}" ${m.installed ? '' : 'disabled'}></button><div class="txt"><b>${esc(label)}</b><span>${m.installed ? esc(m.command) : 'not installed: run python install.py'}</span></div>`;
      row.querySelector('.switch').onclick = async (e) => {
        const on = !e.currentTarget.classList.contains('on');
        e.currentTarget.classList.toggle('on', on);
        await api('/api/config', { mcp_enabled: { [name]: on } });
      };
      body.appendChild(row);
    }
    if ((S.cfg.imported_mcp || []).length) {
      body.appendChild(el('p', 'muted', 'Imported MCP servers (their tools show up as mcp__name__tool):'));
      for (const m of S.cfg.imported_mcp) body.appendChild(el('div', 'imp', `<div class="txt"><b>${esc(m.name)}</b><span>from ${esc(m.source)}</span></div>`));
    }
    const pf = el('div', 'imp', `<button class="switch ${S.cfg.project_files ? 'on' : ''}"></button><div class="txt"><b>Read AGENTS.md from the project folder</b><span>Off by default: the model gets the harness's short prompt, the project notes and the chat's notes, and nothing else.</span></div>`);
    pf.querySelector('.switch').onclick = async (e) => { const on = !e.currentTarget.classList.contains('on'); e.currentTarget.classList.toggle('on', on); await api('/api/config', { project_files: on }); };
    body.appendChild(pf);
    const sa = S.cfg.subagents || {};      // the Agent tool (harness/subagents.py)
    for (const [k, title, sub] of [
      ['enabled', 'Subagents (the Agent tool)', `Any model can hand a task to a subagent on any connected model, and Claude and ChatGPT get it as harness_agent. New chats only; nested ${sa.max_depth ?? 2} deep at most; each runs until it finishes or you press Stop.`],
      ['start_servers', 'Subagents may start the model server', 'Off: a subagent on a connection whose server is off (a cloud GPU) says so instead of starting it, since that can cost money.']]) {
      const row = el('div', 'imp', `<button class="switch ${sa[k] ? 'on' : ''}"></button><div class="txt"><b>${esc(title)}</b><span>${esc(sub)}</span></div>`);
      row.querySelector('.switch').onclick = async (e) => {
        const on = !e.currentTarget.classList.contains('on');
        e.currentTarget.classList.toggle('on', on);
        const r = await api('/api/config', { subagents: { [k]: on } });
        S.cfg = r.config;
      };
      body.appendChild(row);
    }
    const subWrap = el('div', 'sub-presets');
    function paintSubPresets() {
      subWrap.innerHTML = '';
      const list = S.cfg?.subagents?.presets || [];
      const eps = S.cfg?.endpoints || [];
      subWrap.appendChild(el('h4', 'sub-pre-h', 'Named subagents'));
      subWrap.appendChild(el('p', 'muted', 'Give any model in your model selector a name (and optional role). Chats can call your named subagents by name or spawn any connected model directly.'));
      for (const p of list) {
        const c = el('div', 'card sub-pre-card');
        c.innerHTML = `<div class="top"><b>${esc(p.name)}</b><span class="tag">${esc(p.model_name || p.model)}</span><span class="spacer"></span><button class="link danger-link" data-rm>Remove</button></div>` +
          (p.instructions ? `<div class="sub">${esc(p.instructions)}</div>` : '');
        c.querySelector('[data-rm]').onclick = async () => {
          try {
            const r = await api('/api/subagents/presets/delete', { id: p.id });
            S.cfg = r.config;
            paintSubPresets();
            toast(`Removed ${p.name}`);
          } catch (err) { toast(err.message); }
        };
        subWrap.appendChild(c);
      }
      const form = el('div', 'card sub-pre-form');
      form.innerHTML = '<div class="sub-pre-row">' +
        '<input type="text" data-name placeholder="Subagent name (e.g. Reviewer)" maxlength="60">' +
        `<select data-model>${eps.map((e) => `<option value="${esc(e.id)}">${esc(e.name)}</option>`).join('')}</select>` +
        '</div><div class="sub-pre-row">' +
        '<input type="text" data-inst placeholder="Optional role or instructions (leave blank to use default)" maxlength="500">' +
        '<button class="primary" data-add>Add</button></div>';
      form.querySelector('[data-add]').onclick = async () => {
        const name = form.querySelector('[data-name]').value.trim();
        const model = form.querySelector('[data-model]').value;
        const instructions = form.querySelector('[data-inst]').value.trim();
        if (!name) return toast('Enter a name for this subagent');
        if (!model) return toast('Select a model');
        try {
          const r = await api('/api/subagents/presets', { name, model, instructions });
          S.cfg = r.config;
          paintSubPresets();
          toast(`Added ${r.preset.name} (${r.preset.model_name})`);
        } catch (err) { toast(err.message); }
      };
      subWrap.appendChild(form);
    }
    paintSubPresets();
    body.appendChild(subWrap);
    await window.KCC?.settings(body);      // computer use (web/computer.js)
  }

  /* ---- import from Claude Code and Codex */
  async function imports(body) {
    body.innerHTML = '';
    window.KCI?.mount(body);                 // chats from ChatGPT, Claude.ai, Claude Code and Codex (chat-import.js)
    body.insertAdjacentHTML('beforeend', '<h3>Skills and MCP servers from Claude Code and Codex</h3><p class="muted">Skills are linked to their folders (updates there show up here). MCP servers are read from their own config each time, so keys in them are never copied.</p><div class="muted" id="impScan">Scanning…</div>');
    const r = await api('/api/imports');
    $('impScan')?.remove();
    const groups = {};
    for (const it of r.items) (groups[it.where] = groups[it.where] || []).push(it);
    for (const [where, items] of Object.entries(groups)) {
      body.appendChild(el('div', 'section-title', `<h2>${esc(where)}</h2>`));
      for (const it of items) {
        const row = el('div', 'imp');
        row.innerHTML = `<button class="switch ${it.imported ? 'on' : ''}" ${it.importable === false ? 'disabled' : ''}></button><div class="txt"><b>${esc(it.name)}</b><span>${esc(it.description || it.path || '')}</span></div>`;
        row.querySelector('.switch').onclick = async (e) => {
          const on = !e.currentTarget.classList.contains('on');
          e.currentTarget.classList.toggle('on', on);
          await api('/api/imports', { selected: [{ kind: it.kind, source: it.source, name: it.name, path: it.path, on }] });
          await refreshCfg();
          toast(on ? `${it.name} imported (new chats see it)` : `${it.name} removed`);
        };
        body.appendChild(row);
      }
    }
    if (!r.items.length) body.appendChild(el('p', 'muted', 'Nothing found to import.'));
  }

  /* ---- updates: Flock itself (selfupdate.py), then the tools it uses (updates.py) */
  const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : 'never');
  let lastApp = null;

  function markUpdate(r) {   // the dot on the Settings button and on Updates: only for a definite newer version
    lastApp = r;
    const on = !!(r && r.available && !r.unknown);
    $('setBtn').classList.toggle('has-update', on);
    $('setBtn').title = on ? `Settings (${r.message})` : 'Settings';
    dlg.querySelector('nav [data-p="updates"]')?.classList.toggle('has-update', on);
  }
  async function pollUpdate() { try { markUpdate(await api('/api/updates/app')); } catch { /* restarting */ } }
  setTimeout(pollUpdate, 5000);
  setInterval(pollUpdate, 30 * 60 * 1000);

  async function updates(body, force) {
    body.innerHTML = '<h3>Updates</h3>';
    const app = el('div', 'card upd');
    body.appendChild(app);
    appCard(app, force);
    body.appendChild(el('h3', '', 'Tools'));
    const dep = el('div', 'upddeps');
    body.appendChild(dep);
    deps(dep, force);
  }

  async function appCard(c, force, result) {
    if (!result) c.innerHTML = '<div class="muted">Checking…</div>';
    let r;
    try { r = await api('/api/updates/app' + (force ? '?force=1' : '')); } catch (e) { c.innerHTML = `<div class="muted">${esc(e.message)}</div>`; return; }
    markUpdate(r);
    const cur = r.current;
    const ver = `v${cur.version}${cur.commit ? ' · ' + cur.commit.slice(0, 7) : ''} · ${cur.kind === 'git' ? 'git checkout' + (cur.branch ? ' on ' + cur.branch : '') : 'zip install'}`;
    const dot = r.available ? 'wait' : r.state === 'ok' ? 'ok' : ['offline', 'error', 'rate-limited'].includes(r.state) ? 'bad' : '';
    let h = `<div class="top"><span class="dot ${dot}"></span><b>Flock</b><span class="tag">${esc(ver)}</span><span class="spacer"></span>` +
      (r.repo ? `<button class="link" data-a="check">${r.checking ? 'Checking…' : 'Check now'}</button>` : '') + '</div>' +
      `<div class="updmsg${r.available ? ' avail' : ''}">${esc(r.message)}</div>`;
    if (r.available) {
      const rel = r.latest;
      if (rel && (cur.kind !== 'git' || (r.message || '').includes('v' + rel.version))) {   // a newer release: its notes
        h += `<div class="sub">${esc(rel.name)}${rel.published ? ' · ' + esc(new Date(rel.published).toLocaleDateString()) : ''}${rel.url ? ` · <a href="${esc(rel.url)}" target="_blank" rel="noopener">on GitHub</a>` : ''}</div>`;
        if (rel.notes) h += `<div class="notes md">${window.marked && window.DOMPurify ? DOMPurify.sanitize(marked.parse(rel.notes)) : esc(rel.notes)}</div>`;
      }
      if (r.commits?.length) {
        h += `<div class="sub">New commits${r.repo ? ` (<a href="${esc(r.repo)}/commits" target="_blank" rel="noopener">all commits</a>)` : ''}:</div><ul class="commits">` +
          r.commits.map((x) => `<li><code>${esc(x.sha.slice(0, 7))}</code> ${esc(x.title)}</li>`).join('') + '</ul>';
      }
      if (r.blocked) h += `<pre class="updout">${esc(r.blocked)}</pre>`;
    }
    if (result) h += `<pre class="updout">${esc(result.out || '')}</pre>`;
    h += '<div class="acts"></div>';
    h += `<div class="imp"><button class="switch ${r.auto ? 'on' : ''}" data-a="auto" ${r.repo ? '' : 'disabled'}></button><div class="txt"><b>Check automatically</b><span>On start, then every 12 hours, in the background. It only asks GitHub what is newest; nothing is installed until you click Update.</span></div></div>`;
    h += `<p class="muted">${r.repo ? `From <a href="${esc(r.repo)}" target="_blank" rel="noopener">${esc(r.repo.replace(/^https:\/\//, ''))}</a>. Last checked ${esc(when(r.checked_at))}.` : 'Set "updates": {"repo": "https://github.com/owner/flock"} in profile.json to check one.'} ` +
      (cur.kind === 'git' ? 'This copy is a git checkout: Update is a fast-forward git pull, and it never overwrites local changes.' :
        'Update downloads the release, checks it, and keeps the replaced files so Roll back can undo it.') +
      ' Your chats, keys, settings and profile are never touched.</p>';
    c.innerHTML = h;
    const acts = c.querySelector('.acts');
    const busy = (b, txt) => { c.querySelectorAll('button').forEach((x) => { x.disabled = true; }); b.textContent = txt; };
    if (r.available && r.can_update) {
      const b = el('button', 'primary', cur.kind === 'git' ? 'Update (git pull)' : 'Download and install');
      b.onclick = async () => {
        busy(b, 'Updating…');
        const x = await api('/api/updates/apply', { id: 'harness' }).catch((e) => ({ ok: false, out: e.message }));
        toast(x.ok ? (x.restart ? 'Updated: restart to use it' : 'Up to date') : 'Not updated');
        appCard(c, false, x);
      };
      acts.appendChild(b);
    }
    if (r.restart_needed || result?.restart) {
      const b = el('button', r.available ? 'ghost' : 'primary', 'Restart now');
      b.onclick = () => restartApp(b);
      acts.appendChild(b);
    }
    if (r.backup) {
      const b = el('button', 'ghost', r.backup.kind === 'git' ? `Undo the last update (back to ${r.backup.commit})` : `Roll back to v${r.backup.version}`);
      b.onclick = async () => {
        if (!window.confirm(`${b.textContent}? You can update again later.`)) return;
        busy(b, 'Rolling back…');
        const x = await api('/api/updates/rollback', {}).catch((e) => ({ ok: false, out: e.message }));
        appCard(c, false, x);
      };
      acts.appendChild(b);
    }
    c.querySelector('[data-a="check"]')?.addEventListener('click', () => appCard(c, true));
    c.querySelector('[data-a="auto"]').onclick = async (e) => {
      const on = !e.currentTarget.classList.contains('on');
      e.currentTarget.classList.toggle('on', on);
      await api('/api/config', { updates_auto: on });
      toast(on ? 'Automatic update checks on' : 'Automatic update checks off');
    };
  }

  async function restartApp(b) {
    const before = (await api('/api/state').catch(() => ({}))).started;
    let r = await api('/api/restart', {}).catch((e) => ({ ok: false, out: e.message }));
    if (!r.ok && r.busy) {
      if (!window.confirm(`${r.out} Restarting stops them. Restart anyway?`)) return;
      r = await api('/api/restart', { force: true }).catch((e) => ({ ok: false, out: e.message }));
    }
    if (!r.ok) { toast(r.out || 'Could not restart'); return; }
    b.disabled = true;
    b.textContent = 'Restarting…';
    const t0 = Date.now();
    const wait = async () => {
      try { const s = await api('/api/state'); if (s.started && s.started !== before) { location.reload(); return; } } catch { /* not back yet */ }
      if (Date.now() - t0 > 90000) { toast('Flock did not come back: start it again (python run.py)', 10000); b.textContent = 'Restart now'; b.disabled = false; return; }
      setTimeout(wait, 1000);
    };
    setTimeout(wait, 1500);
  }

  async function deps(body, force) {
    body.innerHTML = '<div class="muted">Checking the tools…</div>';
    const r = await api('/api/updates' + (force ? '?force=1' : '')).catch((e) => ({ items: [], error: e.message }));
    body.innerHTML = '';
    const t = el('table', 'tbl');
    t.innerHTML = '<tr><th>Package</th><th>Installed</th><th>Newest</th><th></th></tr>' + r.items.map((i) =>
      `<tr><td>${esc(i.name)}${i.note ? `<div class="muted">${esc(i.note)}</div>` : ''}${i.error ? `<div class="muted">${esc(i.error)}</div>` : ''}</td><td>${esc(i.current || '')}</td><td class="${i.outdated ? 'new' : ''}">${esc(i.latest || '')}</td>` +
      `<td>${i.outdated && i.action === 'update' ? `<button class="link" data-up="${esc(i.id)}">Update</button>` : ''}</td></tr>`).join('');
    body.appendChild(t);
    const foot = el('p', 'muted', `Checked in the background at most every 12 hours; last ${esc(when(r.at))}. `);
    const btn = el('button', 'link', 'Check now');
    btn.onclick = () => deps(body, true);
    foot.appendChild(btn);
    body.appendChild(foot);
    t.querySelectorAll('[data-up]').forEach((b) => {
      b.onclick = async () => { b.textContent = 'Updating…'; const x = await api('/api/updates/apply', { id: b.dataset.up }); toast(x.ok ? 'Updated' : x.out); deps(body, true); };
    });
  }

  /* ---- phone: this app on the user's own phone through Tailscale Serve (harness/phone.py) */
  const DESKTOP = ['127.0.0.1', 'localhost'].includes(location.hostname);
  const PHONE_DOT = { ready: 'ok', off: '', funnel: 'bad', error: 'bad', missing: 'bad', collision: 'bad' };
  const PHONE_HEAD = { ready: 'On', off: 'Off', missing: 'Tailscale not installed', stopped: 'Tailscale disconnected',
    signed_out: 'Tailscale signed out', needs_approval: 'Waiting for approval', tagged: 'Tagged device', no_dns: 'MagicDNS off',
    needs_https: 'HTTPS needs approval', collision: 'No free port', funnel: 'Funnel is on', moved: 'Name changed',
    account: 'Account changed', route_gone: 'Route missing', profile: 'Blocked by profile.json', error: 'Problem' };
  async function phone(body, given) {
    if (!DESKTOP) { body.innerHTML = '<h3>Phone</h3><p class="muted">Phone access is set up on the computer itself.</p>'; return; }
    body.innerHTML = '<h3>Phone</h3><p class="muted">Use Flock in your phone\'s browser, privately over Tailscale. The work still runs on this computer; Flock keeps listening only here, and only your own Tailscale account gets in. Never public: Funnel is never used.</p>';
    const card = el('div', 'card phone-card');
    card.innerHTML = '<div class="top"><span class="dot wait"></span><b>Checking Tailscale…</b></div>';
    body.appendChild(card);
    let r = given;
    if (!r) {
      try { r = await api('/api/phone'); } catch (e) { r = { state: 'error', detail: e.message, fix: '' }; }
    }
    if (!card.isConnected) return;
    const busy = (txt) => { card.querySelectorAll('button').forEach((b) => { b.disabled = true; }); const w = card.querySelector('[data-busy]'); if (w) { w.hidden = false; w.textContent = txt; } };
    const act = async (path, txt) => {
      busy(txt);
      let res;
      try { res = await api(path, {}); } catch (e) { res = { state: 'error', detail: e.message }; }
      if (!body.isConnected) return;
      if (res.kept) toast(res.kept, 7000);
      else if (path.endsWith('/off')) toast(res.removed ? 'Phone access off. Its Tailscale route was removed.' : 'Phone access off.');
      else if (res.state === 'ready') toast('Phone access on');
      body.innerHTML = '';
      phone(body, res);
    };
    const on = r.on && !['missing', 'stopped', 'signed_out', 'needs_approval', 'tagged', 'no_dns'].includes(r.state);
    const canOn = !r.on ? !['missing', 'stopped', 'signed_out', 'needs_approval', 'tagged', 'no_dns', 'error', 'collision'].includes(r.state)
      : ['route_gone', 'moved', 'account', 'needs_https'].includes(r.state);
    const dot = PHONE_DOT[r.state] ?? 'wait';
    card.innerHTML = `<div class="top"><span class="dot ${dot}"></span><b>${esc(PHONE_HEAD[r.state] || r.state || 'Unknown')}</b><span class="spacer"></span>` +
      '<button class="link" data-a="check">Check again</button>' +
      (canOn ? `<button class="primary" data-a="on">${r.on ? 'Turn on again' : 'Turn on'}</button>` : '') +
      (r.on ? '<button class="ghost" data-a="off">Turn off</button>' : '') + '</div>' +
      `<div class="sub">${esc(r.detail || '')}</div>` +
      (r.fix ? `<div class="sub phone-fix">${esc(r.fix)}</div>` : '') +
      (r.link ? `<div class="sub"><a href="${esc(r.link)}" target="_blank" rel="noopener noreferrer">${esc(r.link)}</a></div>` : '') +
      '<div class="sub" data-busy hidden></div>';
    card.querySelector('[data-a="check"]').onclick = () => { busy('Checking…'); body.innerHTML = ''; phone(body); };
    card.querySelector('[data-a="on"]')?.addEventListener('click', () => act('/api/phone/on', 'Turning on… Tailscale can take up to 20 seconds.'));
    card.querySelector('[data-a="off"]')?.addEventListener('click', () => act('/api/phone/off', 'Turning off…'));
    if (on && r.url) {
      const box = el('div', 'phone-share');
      box.innerHTML = (r.qr ? `<img class="phone-qr" alt="QR code for ${esc(r.url)}" src="data:image/svg+xml;charset=utf-8,${encodeURIComponent(r.qr)}">` : '') +
        `<div class="phone-steps"><label>Your phone address</label><div class="phone-url"><code>${esc(r.url)}</code><button class="ghost" data-a="copy">Copy</button></div>` +
        `<ol><li>On your phone, install Tailscale and sign in as <b>${esc(r.login)}</b> (the same account as this computer).</li>` +
        '<li>Scan this code with the phone\'s camera, or type the address into its browser.</li>' +
        '<li>Optional: in the browser menu, choose <b>Add to Home screen</b>.</li></ol>' +
        '<p class="muted">Keep this computer awake, Tailscale connected and Flock running. Anyone else on your tailnet sees "not shared with you".</p></div>';
      body.appendChild(box);
      box.querySelector('[data-a="copy"]').onclick = async () => {
        try { await navigator.clipboard.writeText(r.url); toast('Address copied'); } catch { toast('Copy failed: select the address and copy it'); }
      };
    }
    if (r.refused) {
      const when = new Date(r.refused.t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
      body.appendChild(el('p', 'muted', `Last refused at ${esc(when)}: ${esc(r.refused.login || 'a device')} ${esc(r.refused.reason || '')}.`));
    }
    const route = r.on && r.host ? `https://${r.host}${+r.port === 443 ? '' : ':' + r.port}/` : (r.port_free && r.dns ? `https://${r.dns}${+r.port_free === 443 ? '' : ':' + r.port_free}/` : '');
    if (route) body.appendChild(el('p', 'muted', `${r.on ? 'Route' : 'Turn on adds one route'}: ${esc(route)} → ${esc(r.target)} (Tailscale Serve, your tailnet only). Other Serve routes are left alone.`));
  }

  /* ---- general */
  function general(body) {
    body.innerHTML = '<h3>General</h3>';
    const f = el('div', 'form');
    f.innerHTML = `<label>Default model</label><select id="gEp">${S.cfg.endpoints.map((e) => `<option value="${esc(e.id)}">${esc(e.name)}</option>`).join('')}</select>` +
      `<label>Default thinking</label><select id="gR"><option value="fast">Fast (no thinking)</option><option value="think">Think</option><option value="deep">Deep</option></select>` +
      `<label>Compact at</label><select id="gC"><option value="0.7">70% of the window</option><option value="0.8">80%</option><option value="0.85">85%</option><option value="0.9">90%</option></select>` +
      `<label>Mic button</label><select id="gD"><option value="">Automatic (phone dictation or keyboard, Whisper on desktop if installed)</option>` +
      `<option value="browser">Browser speech recognition (audio may go to the browser provider)</option><option value="off">Off</option></select>`;
    body.appendChild(f);
    f.querySelector('#gEp').value = S.cfg.endpoint;
    f.querySelector('#gR').value = S.cfg.reasoning;
    f.querySelector('#gC').value = String(S.cfg.compact_at);
    f.querySelector('#gD').value = ['browser', 'off'].includes(S.cfg.features?.dictation_engine) ? S.cfg.features.dictation_engine : '';
    const sv = el('button', 'primary', 'Save');
    sv.onclick = async () => {
      const r = await api('/api/config', { endpoint: $('gEp').value, reasoning: $('gR').value, compact_at: +$('gC').value,
        dictation_engine: $('gD').value });
      S.cfg = r.config;
      KCH.applyFeatures?.();
      toast('Saved');
    };
    body.appendChild(sv);
    body.appendChild(el('p', 'muted', `Data (chats, notes, logs, keys): ${esc(S.cfg.data)}. New projects go in ${esc(S.cfg.workspace)}.` +
      (S.cfg.profile ? ` This machine's own setup: ${esc(S.cfg.profile)}.` : ' No profile.json: everything here is set in the app.')));
  }

  window.KCS = { open };
})();
