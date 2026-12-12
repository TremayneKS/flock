'use strict';
/* Studio, the parts around the canvas: the tool bar, the bar of controls for what is selected, the page strip, the
   animation timeline with its preview and Present mode, export, new documents, and the prompt bar that hands a
   request about the selection to the chat beside it. The canvas itself is studio.js. */
(() => {
  const { el, esc, api, toast, base } = window.KCH;
  const K = window.KCS, U = K._, h = U.h, r2 = U.r2;
  const ic = (d, extra = '') => `<svg viewBox="0 0 16 16" aria-hidden="true">${extra}<path d="${d}"/></svg>`;
  const IC = {
    undo: ic('M6 3.5L2.5 7 6 10.5M3 7h6.5a3.5 3.5 0 0 1 0 7H7'), redo: ic('M10 3.5L13.5 7 10 10.5M13 7H6.5a3.5 3.5 0 0 0 0 7H9'),
    select: ic('M3.5 2.5l9 5-4 1.2-1.4 4z'), hand: ic('M5.5 8.5V4a.9.9 0 0 1 1.8 0v3.2M7.3 7.2V3a.9.9 0 0 1 1.8 0v4.2M9.1 7.2V3.8a.9.9 0 0 1 1.8 0v3.7M10.9 7.5V5.2a.9.9 0 0 1 1.8 0v4.6a4.1 4.1 0 0 1-4.1 4.1H7.7a3.6 3.6 0 0 1-3.1-1.8L3.1 9.5a.95.95 0 0 1 1.5-1.1l.9 1.1'), text: ic('M3.5 4V3h9v1M8 3v10M6.2 13h3.6'), rect: ic('M2.5 4h11v8h-11z'), ellipse: ic('M8 3.2c3.3 0 5.6 2 5.6 4.8s-2.3 4.8-5.6 4.8S2.4 10.8 2.4 8 4.7 3.2 8 3.2z'),
    line: ic('M3 13L13 3'), arrow: ic('M3 13L12.5 3.5M7 3.5h5.5V9'), shapes: ic('M8 2l2.2 4H5.8zM2.5 9h5v4.5h-5zM12 9.2a2.2 2.2 0 1 1 0 4.4 2.2 2.2 0 0 1 0-4.4z'),
    image: ic('M2.5 3.5h11v9h-11zM2.5 10.5l3.2-3 2.6 2.4 2-1.8 3.2 3', '<circle cx="10.6" cy="6.2" r="1"/>'), table: ic('M2.5 3.5h11v9h-11zM2.5 6.5h11M2.5 9.5h11M6.2 3.5v9M9.8 3.5v9'),
    fit: ic('M3 6V3h3M10 3h3v3M13 10v3h-3M6 13H3v-3'), play: ic('M5 3.5l7.5 4.5L5 12.5z'), present: ic('M2 3h12v8H2zM8 11v2.5M5.5 13.5h5'), more: ic('M3.5 8h.01M8 8h.01M12.5 8h.01'),
    anim: ic('M2.5 12.5c2-6 4-9 5.5-9s1.5 3 3 3 1.6-1.5 2.5-3M11 12.5h2.5M12.2 11.2v2.6'), exportI: ic('M8 2.5v7.5M4.8 6L8 2.5 11.2 6M3 11v2.5h10V11'),
    expand: ic('M9.5 2.5h4v4M6.5 13.5h-4v-4M13.5 2.5L9 7M2.5 13.5L7 9'), shrink: ic('M13.5 6.5h-4v-4M2.5 9.5h4v4M9.5 6.5L14 2M6.5 9.5L2 14'), front: ic('M2.5 9.5h6v4h-6zM7 3h6.5v6.5H9.5'), back: ic('M7.5 6.5h6v7h-6zM2.5 2.5h7v3M2.5 2.5v7h4'),
    lock: ic('M4 7.5h8v6H4zM5.5 7.5V5a2.5 2.5 0 0 1 5 0v2.5'), dup: ic('M5.5 5.5h8v8h-8zM2.5 10.5v-8h8'), del: ic('M3 4.5h10M6 4.5V3h4v1.5M4.5 4.5l.6 9h5.8l.6-9'),
    group: ic('M2.5 2.5h5v5h-5zM8.5 8.5h5v5h-5zM7.5 5h3.5v3.5'), al: ic('M2.5 2.5v11M5 4.5h7v2.5H5zM5 9h4.5v2.5H5z'), ac: ic('M8 2.5v11M3.5 4.5h9v2.5h-9zM5 9h6v2.5H5z'), ar: ic('M13.5 2.5v11M4 4.5h7v2.5H4zM6.5 9H11v2.5H6.5z'),
    at: ic('M2.5 2.5h11M4.5 5v7h2.5V5zM9 5v4.5h2.5V5z'), am: ic('M2.5 8h11M4.5 3.5v9h2.5v-9zM9 5v6h2.5V5z'), ab: ic('M2.5 13.5h11M4.5 4v7h2.5V4zM9 6.5V11h2.5V6.5z'),
    dh: ic('M2.5 2.5v11M13.5 2.5v11M6.5 5h3v6h-3z'), dv: ic('M2.5 2.5h11M2.5 13.5h11M5 6.5h6v3H5z'), spark: ic('M8 1.5l1.5 4.2 4.2 1.5-4.2 1.5L8 12.9 6.5 8.7 2.3 7.2l4.2-1.5zM12.5 11l.6 1.6 1.6.6-1.6.6-.6 1.6-.6-1.6-1.6-.6 1.6-.6z'),
    bullets: ic('M6 4.5h7.5M6 8h7.5M6 11.5h7.5M3 4.5h.01M3 8h.01M3 11.5h.01'), pages: ic('M4 2.5h6l2.5 2.5v8.5H4zM10 2.5V5h2.5'), prev: ic('M10 3.5L5.5 8 10 12.5'), next: ic('M6 3.5L10.5 8 6 12.5'), up: ic('M4 10l4-4 4 4'), down: ic('M4 6l4 4 4-4'), x: ic('M4 4l8 8M12 4l-8 8'),
  };
  const btn = (html, title, fn, cls = '') => { const b = h('button', 'st-b ' + cls, html); b.type = 'button'; if (title) b.title = title; if (fn) b.onclick = (ev) => { ev.stopPropagation(); fn(ev); }; return b; };
  const sep = () => h('span', 'st-sep');
  const FONTS_TOP = ['Arial', 'Calibri', 'Cambria', 'Georgia', 'Segoe UI', 'Times New Roman', 'Verdana', 'Trebuchet MS', 'Tahoma', 'Consolas', 'Impact', 'Garamond'];
  let fontList = null;
  const fonts = () => (fontList ||= api('/api/studio/fonts').then((r) => r.families || []).catch(() => FONTS_TOP));
  const FX = [['in', 'appear', 'Appear'], ['in', 'fade', 'Fade in'], ['in', 'fly', 'Fly in'], ['in', 'wipe', 'Wipe'], ['in', 'zoom', 'Zoom in'], ['in', 'float', 'Float in'],
    ['emph', 'pulse', 'Pulse'], ['emph', 'grow', 'Grow'], ['emph', 'spin', 'Spin'],
    ['out', 'appear', 'Disappear'], ['out', 'fade', 'Fade out'], ['out', 'fly', 'Fly out'], ['out', 'wipe', 'Wipe out'], ['out', 'zoom', 'Zoom out'], ['out', 'float', 'Float out']];
  const DUR = { appear: 0.01, fade: 0.5, fly: 0.5, wipe: 0.5, zoom: 0.5, float: 1, pulse: 0.5, grow: 1, spin: 1 };
  const SIZES = [['a0-landscape', 'A0 landscape'], ['a0-portrait', 'A0 portrait'], ['a1-landscape', 'A1 landscape'], ['a1-portrait', 'A1 portrait'], ['a2-landscape', 'A2 landscape'], ['a2-portrait', 'A2 portrait'],
    ['a3-landscape', 'A3 landscape'], ['a3-portrait', 'A3 portrait'], ['a4-landscape', 'A4 landscape'], ['a4-portrait', 'A4 portrait'], ['16:9', 'Widescreen 16:9'], ['4:3', 'Standard 4:3'],
    ['instagram-square', 'Instagram square'], ['instagram-portrait', 'Instagram portrait 4:5'], ['instagram-story', 'Story 9:16'], ['social-wide', 'Social wide 16:9']];

  /* ---------------------------------------------------------------- small pop-up menu */
  let openMenu = null;
  function closeMenu() { if (openMenu) { openMenu.remove(); openMenu = null; document.removeEventListener('pointerdown', outside, true); } }
  function outside(ev) { if (openMenu && !openMenu.contains(ev.target)) closeMenu(); }
  function menu(anchor, build, cls = '') {
    closeMenu();
    const m = h('div', 'st-menu ' + cls);
    build(m);
    document.body.appendChild(m);
    const r = anchor.getBoundingClientRect(), mr = m.getBoundingClientRect();
    m.style.left = Math.max(6, Math.min(window.innerWidth - mr.width - 6, r.left)) + 'px';
    m.style.top = (r.bottom + mr.height + 8 > window.innerHeight ? Math.max(6, r.top - mr.height - 4) : r.bottom + 4) + 'px';
    openMenu = m;
    setTimeout(() => document.addEventListener('pointerdown', outside, true), 0);
    return m;
  }
  const item = (m, label, fn, hint) => { const b = h('button', 'st-mi', `<span>${label}</span>${hint ? `<i>${esc(hint)}</i>` : ''}`); b.type = 'button'; b.onclick = () => { closeMenu(); fn(); }; m.appendChild(b); return b; };

  /* ---------------------------------------------------------------- building the frame */
  function build(I) {
    const R = I.root;
    R.classList.add(I.kind);
    const bar = I.bar = h('div', 'st-bar');
    const props = I.props = h('div', 'st-props');
    const mid = h('div', 'st-mid');
    const nav = I.nav = h('div', 'st-nav');
    const foot = h('div', 'st-foot');
    I.animBox = h('div', 'st-anim'); I.animBox.hidden = true;
    I.noteEl = h('div', 'st-note'); I.noteEl.hidden = true;
    mid.append(nav, I.view);
    R.append(bar, props, mid, I.animBox, I.noteEl, foot);

    I.bUndo = btn(IC.undo, 'Undo (Ctrl+Z): yours or the AI\'s last step', () => I.undo(false));
    I.bRedo = btn(IC.redo, 'Redo (Ctrl+Shift+Z)', () => I.undo(true));
    bar.append(I.bUndo, I.bRedo, sep());
    I.tools = {};
    for (const [t, title] of [['select', 'Select and move (V)'], ['hand', 'Hand / pan (H): drag to move around the page'], ['text', 'Text (T): click or drag on the page'], ['rect', 'Rectangle (R)'], ['ellipse', 'Circle or oval (O)'], ['line', 'Line (L)'], ['arrow', 'Arrow']]) {
      const tb = btn(IC[t], title, () => setTool(I, t), 'st-tool');
      tb.dataset.tool = t;
      bar.appendChild(I.tools[t] = tb);
    }
    bar.appendChild(btn(IC.shapes, 'More shapes and icons', (ev) => menu(ev.currentTarget, (m) => {
      const g = h('div', 'st-grid');
      for (const s of ['triangle', 'diamond', 'star', 'pill', 'callout', 'hexagon', 'chevron', 'blockarrow']) {
        const b = btn(`<svg viewBox="-2 -2 28 22"><path d="${U.outlineD({ shape: s, w: 24, h: 18, radius: 4 })}"/></svg>`, s, () => { closeMenu(); I.add({ ...defaults(I, 'rect'), shape: s, w: r2(180 * I.unit()), h: r2(130 * I.unit()) }); }, 'shape');
        g.appendChild(b);
      }
      for (const name of Object.keys(U.ICONS)) g.appendChild(btn(`<svg viewBox="0 0 24 24"><path d="${U.ICONS[name]}"/></svg>`, name, () => { closeMenu(); I.add({ t: 'shape', shape: 'icon', icon: name, d: U.ICONS[name], vb: [24, 24], fill: '#c1121f', w: r2(90 * I.unit()), h: r2(90 * I.unit()) }); }, 'shape icon'));
      m.appendChild(g);
      item(m, 'Divider line', () => I.add({ t: 'shape', shape: 'line', stroke: '#9aa2ad', sw: r2(Math.max(1, 2 * I.unit())), w: r2(I.page.w * 0.5), h: 0 }));
    })));
    const file = document.createElement('input');
    file.type = 'file'; file.accept = 'image/png,image/jpeg,image/gif,image/webp'; file.multiple = true; file.hidden = true;
    file.onchange = () => { addImages(I, [...file.files]); file.value = ''; };
    I.fileInput = file;
    bar.append(btn(IC.image, 'Picture: choose files, or drop or paste one onto the page', () => file.click()), file);
    bar.appendChild(btn(IC.table, 'Table', () => { const u = I.unit(); I.add({ t: 'table', w: r2(420 * u), h: r2(150 * u), cols: [1, 1, 1].map(() => r2(140 * u)), rows: [1, 1, 1].map(() => r2(50 * u)), size: r2(16 * u), font: I.kind === 'pptx' ? 'Calibri' : 'Arial', color: '#111111', stroke: '#8a919c', sw: r2(Math.max(0.75, u)), cells: [[{ text: 'Heading', b: true, fill: '#e6e9ef' }, { text: 'Heading', b: true, fill: '#e6e9ef' }, { text: 'Heading', b: true, fill: '#e6e9ef' }], [{ text: '' }, { text: '' }, { text: '' }], [{ text: '' }, { text: '' }, { text: '' }]] }); }));
    bar.appendChild(sep());
    bar.append(btn('−', 'Zoom out (Ctrl+-)', () => { I.userZoomed = true; I.zoomAt(0.8); }, 'st-t'));
    I.zoomEl = btn('100%', 'Zoom: click for 100%', () => { I.userZoomed = true; I.zoomAt(1 / I.zoom); }, 'st-t st-zoom');
    bar.append(I.zoomEl, btn('+', 'Zoom in (Ctrl++)', () => { I.userZoomed = true; I.zoomAt(1.25); }, 'st-t'), btn(IC.fit, 'Fit the page (Ctrl+0)', () => { I.userZoomed = false; I.fit(); }));
    bar.appendChild(h('span', 'st-sp'));
    I.statusEl = h('span', 'st-status');
    bar.appendChild(I.statusEl);
    const pnav = h('span', 'st-pnav');
    const stepPage = (delta) => {
      const idx = I.scene.pages.findIndex((p) => p.id === I.pageId);
      const next = I.scene.pages[idx + delta];
      if (next) I.showPage(next.id, false, { align: 'top' });
    };
    I.bPrevPage = btn(IC.prev, I.kind === 'pptx' ? 'Previous slide' : 'Previous page', () => stepPage(-1), 'st-pbtn');
    I.bPrevPage.dataset.act = 'prev-page';
    I.pageNumEl = btn('1 / 1', I.kind === 'pptx' ? 'Jump to slide' : 'Jump to page', (ev) => menu(ev.currentTarget, (m) => {
      const noun = I.kind === 'pptx' ? 'Slide' : 'Page';
      I.scene.pages.forEach((pg, k) => {
        item(m, `${noun} ${k + 1}${pg.id === I.pageId ? ' ✓' : ''}`, () => I.showPage(pg.id, false, { align: 'top' }));
      });
      item(m, `+ New ${noun.toLowerCase()}`, () => I.send([{ op: 'add_page', after: I.pageId }]).then((r) => { const id = r && r.results[0].page; if (id) setTimeout(() => I.showPage(id, false, { align: 'top' }), 30); }));
    }), 'st-t st-pnum');
    I.pageNumEl.dataset.act = 'page-jump';
    I.bNextPage = btn(IC.next, I.kind === 'pptx' ? 'Next slide' : 'Next page', () => stepPage(1), 'st-pbtn');
    I.bNextPage.dataset.act = 'next-page';
    pnav.append(I.bPrevPage, I.pageNumEl, I.bNextPage);
    bar.appendChild(pnav);
    I.bPages = btn(IC.pages, I.kind === 'pptx' ? 'Slides strip' : 'Pages strip', () => { nav.classList.toggle('open'); I.navOpen = nav.classList.contains('open'); I.bPages.classList.toggle('on', I.navOpen); if (I.navOpen) pagesChanged(I); setTimeout(() => { if (!I.userZoomed) I.fit(); else { I.overlay(); I.syncScrollbars(); } }, 30); });
    I.bPages.dataset.act = 'pages-strip';
    bar.appendChild(I.bPages);
    if (I.kind === 'pptx') bar.appendChild(I.bAnim = btn(IC.anim + '<span>Animate</span>', 'Animations on this slide', () => { I.animBox.hidden = !I.animBox.hidden; I.bAnim.classList.toggle('on', !I.animBox.hidden); animsChanged(I); setTimeout(() => { if (!I.userZoomed) I.fit(); else { I.overlay(); I.syncScrollbars(); } }, 30); }, 'st-w'));
    bar.appendChild(btn(IC.present + '<span>Present</span>', I.kind === 'pptx' ? 'Play the slides full screen, with their animations' : 'Show full screen', () => present(I, I.scene.pages.findIndex((p) => p.id === I.pageId)), 'st-w'));
    bar.appendChild(btn(IC.exportI + '<span>Export</span>', 'Export', (ev) => menu(ev.currentTarget, (m) => {
      item(m, 'PDF, print ready', () => exportAs(I, 'pdf'), I.kind === 'pdf' ? 'this file' : '.pdf');
      item(m, 'PowerPoint', () => exportAs(I, 'pptx'), I.kind === 'pptx' ? 'this file' : '.pptx');
      item(m, 'PNG of this page', () => exportAs(I, 'png'), '.png');
    }), 'st-w'));
    bar.appendChild(btn(IC.more, 'More', (ev) => menu(ev.currentTarget, (m) => {
      item(m, I.autosave ? 'Saving automatically ✓' : 'Save automatically', () => api('/api/studio/settings', { doc: I.doc, autosave: !I.autosave }).then((r) => { I.autosave = r.autosave; status(I); }));
      item(m, 'Save now', () => api('/api/studio/save', { doc: I.doc, force: true }).catch((e) => toast(e.message)), 'Ctrl+S');
      item(m, 'What changed (history)', () => history(I));
      item(m, 'Put the original file back…', () => { if (window.confirm('Put the file back as it was before the Studio first changed it? Edits made here are dropped.')) api('/api/studio/revert', { doc: I.doc }).catch((e) => toast(e.message)); });
      item(m, 'Add to chat', () => window.KCH.addChip(I.path));
      if (I.opts.classic) item(m, 'Open in the plain viewer', () => I.opts.classic());
    })));
    I.bFull = btn(IC.expand, 'Clean full-pane view: single toolbar beside chat', () => setFull(I, !document.body.classList.contains('st-full')));
    I.bFull.dataset.act = 'fullscreen';
    bar.appendChild(I.bFull);
    if (window.innerWidth >= 1100 && !document.body.classList.contains('st-full')) document.body.classList.add('st-wide');


    /* the prompt bar: a request about what is selected, sent to the chat beside the editor */
    const form = h('form', 'st-ai');
    form.innerHTML = `<span class="st-ai-ic">${IC.spark}</span><span class="st-ai-sel"></span><input class="st-ai-in" placeholder="Ask the AI to change this…" spellcheck="true" autocomplete="off"><button class="st-ai-go" title="Send to the chat beside the editor (Enter)">Send</button>`;
    I.aiSel = form.querySelector('.st-ai-sel'); I.aiIn = form.querySelector('.st-ai-in');
    I.aiIn.addEventListener('keydown', (ev) => { ev.stopPropagation(); if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); form.requestSubmit(); } });
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const text = I.aiIn.value.trim();
      if (!text) return;
      try {
        await I.queue;
        if (!I.chat) { toast('Open a chat first: the request goes to the chat beside the editor'); return; }
        await api('/api/studio/arm', { doc: I.doc, chat: I.chat, page: I.pageId, ids: [...I.sel] });
        I.aiIn.value = '';
        await window.KCH.send({ text, files: [] });
        note(I, 'Sent to the chat. Its edits will appear here as they are made.');
      } catch (e) { toast(e.message || 'Not sent'); }
    };
    foot.appendChild(form);
    setTool(I, 'select'); histChanged(I); selChanged(I);
    if (I.scene.pages.length > 1 || I.kind === 'pptx') { nav.classList.add('open'); I.navOpen = true; I.bPages.classList.add('on'); }
    pagesChanged(I);
    syncPageNav(I);
    fonts();
    R.addEventListener('pointerdown', () => { if (!I.editing && !document.activeElement?.closest('.st-props, .st-ai, .st-anim, .st-menu')) return; }, true);
  }

  function setFull(I, on) {
    const next = !!on;
    document.body.classList.toggle('st-full', next);
    if (next) {
      I._wideBeforeFull = document.body.classList.contains('st-wide');
      document.body.classList.remove('st-wide');
    } else if (I._wideBeforeFull || window.innerWidth >= 1100) {
      document.body.classList.add('st-wide');
    }

    if (I.bFull) {
      I.bFull.classList.toggle('on', next);
      I.bFull.innerHTML = next ? IC.shrink : IC.expand;
      I.bFull.title = next ? 'Restore Studio toolbars (Esc)' : 'Clean full-pane view: single toolbar beside chat';
    }
    if (next) {
      I._navBeforeFull = !!I.navOpen;
      if (I.navOpen) {
        I.nav.classList.remove('open');
        I.navOpen = false;
        I.bPages?.classList.remove('on');
      }
    } else if (I._navBeforeFull) {
      I._navBeforeFull = false;
      I.nav.classList.add('open');
      I.navOpen = true;
      I.bPages?.classList.add('on');
      pagesChanged(I);
    }
    I.userZoomed = false;
    requestAnimationFrame(() => I.fit());
    setTimeout(() => { if (I.alive) I.fit(); }, 60);
  }
  function syncPageNav(I) {
    if (!I.pageNumEl || !I.scene) return;
    const pages = I.scene.pages || [];
    const idx = Math.max(0, pages.findIndex((p) => p.id === I.pageId));
    const total = pages.length || 1;
    I.pageNumEl.textContent = `${idx + 1} / ${total}`;
    if (I.bPrevPage) I.bPrevPage.disabled = idx <= 0;
    if (I.bNextPage) I.bNextPage.disabled = idx >= total - 1;
  }

  function setTool(I, t) {
    I.tool = t;
    for (const k in I.tools) I.tools[k].classList.toggle('on', k === t);
    I.view.classList.toggle('drawing', t !== 'select' && t !== 'hand');
    I.view.classList.toggle('grab', t === 'hand' || !!I.space);
  }
  function defaults(I, tool) {
    const u = I.unit(), pptx = I.kind === 'pptx';
    if (tool === 'text') return { t: 'text', paras: [], font: pptx ? 'Calibri' : 'Arial', size: r2(Math.max(8, (pptx ? 28 : 26) * u * (pptx ? 0.68 : 1))), color: '#111111', auto: 'height' };
    if (tool === 'line') return { t: 'shape', shape: 'line', stroke: '#222222', sw: r2(Math.max(1, 2 * u)) };
    if (tool === 'arrow') return { t: 'shape', shape: 'arrow', stroke: '#222222', sw: r2(Math.max(1, 2 * u)), head: 'end' };
    return { t: 'shape', shape: tool === 'ellipse' ? 'ellipse' : 'rect', fill: '#dfe4ec', ...(tool === 'rect' ? {} : {}) };
  }
  async function addImages(I, files, at) {
    for (const f of files) {
      if (f.size > 60 * 1048576) { toast(`${f.name} is over 60 MB`); continue; }
      const buf = new Uint8Array(await f.arrayBuffer());
      let s = '';
      for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
      try {
        const r = await api('/api/studio/asset', { doc: I.doc, name: f.name, data: btoa(s) });
        const pg = I.page, k = Math.min(pg.w * 0.45 / r.w, pg.h * 0.45 / r.h, 0.75 * (Math.max(pg.w, pg.h) / 1000));
        const w = r2(r.w * k), hh = r2(r.h * k);
        const elm = { t: 'image', asset: r.asset, w, h: hh, name: f.name.replace(/\.[a-z0-9]+$/i, '') };
        if (at) { elm.x = r2(at[0] - w / 2); elm.y = r2(at[1] - hh / 2); at = [at[0] + 20 * I.unit(), at[1] + 20 * I.unit()]; }
        await I.add(elm);
      } catch (e) { toast(e.message || 'Could not add that picture'); }
    }
  }

  /* ---------------------------------------------------------------- the bar for what is selected */
  const num = (label, title, val, fn, opt = {}) => {
    const w = h('label', 'st-num', `<span>${label}</span>`);
    w.title = title;
    const i = document.createElement('input');
    i.type = 'number'; i.value = val == null ? '' : r2(val); i.step = opt.step || 1;
    if (opt.min != null) i.min = opt.min;
    i.onchange = () => { const v = parseFloat(i.value); if (!isNaN(v)) fn(v); };
    i.addEventListener('keydown', (ev) => { ev.stopPropagation(); if (ev.key === 'Enter') i.blur(); });
    w.appendChild(i);
    return w;
  };
  const colour = (label, title, val, fn, none) => {
    const w = h('span', 'st-col' + (val ? '' : ' none'), `<span>${label}</span><i></i>`);
    w.title = title;
    const sw = w.querySelector('i');
    sw.style.background = val || '';
    const i = document.createElement('input');
    i.type = 'color'; i.value = /^#[0-9a-f]{6}/i.test(val || '') ? val.slice(0, 7) : '#888888';
    let t = 0;
    i.oninput = () => { sw.style.background = i.value; w.classList.remove('none'); clearTimeout(t); t = setTimeout(() => fn(i.value), 140); };
    w.appendChild(i);
    if (none) { const x = btn('∅', 'None', () => { w.classList.add('none'); fn(null); }, 'tiny'); w.appendChild(x); }
    return w;
  };
  const common = (els, k) => { const v = els.map((e) => e[k]); return v.every((x) => JSON.stringify(x) === JSON.stringify(v[0])) ? v[0] : undefined; };
  function selChanged(I) {
    const P = I.props, els = I.selected();
    I.root?.classList.toggle('has-sel', els.length > 0 || !!I.editing);
    if (document.activeElement && P.contains(document.activeElement) && document.activeElement.tagName === 'INPUT' && document.activeElement.type !== 'color') return;   // typing a number: leave the bar be
    P.textContent = '';
    I.aiSel.textContent = els.length ? (els.length === 1 ? els[0].id : `${els.length} selected`) : (I.kind === 'pptx' ? 'this slide' : 'this page');
    if (!els.length) return pageProps(I, P);
    const texty = els.filter((e) => (e.t === 'text' || (e.t === 'shape' && !U.isLine(e)) || e.t === 'table'));
    const shapey = els.filter((e) => (e.t === 'shape' || e.t === 'text') && !U.isRaw(e));
    const one = els.length === 1 ? els[0] : null;
    const tag = h('span', 'st-what', esc(one ? (one.name || one.id) : `${els.length} elements`));
    tag.title = one ? `${one.id} · ${one.t}${U.isRaw(one) ? ' · the PDF\'s own content (double-click text to re-type it)' : ''}` : els.map((e) => e.id).join(', ');
    P.appendChild(tag);
    if (texty.length && !els.some((e) => U.isRaw(e) && e.t !== 'text')) {
      const f = document.createElement('input');
      f.className = 'st-font'; f.value = common(texty, 'font') || ''; f.placeholder = 'Font'; f.title = 'Font'; f.setAttribute('list', 'st-fonts');
      f.addEventListener('keydown', (ev) => { ev.stopPropagation(); if (ev.key === 'Enter') f.blur(); });
      f.onchange = () => { if (f.value.trim()) I.style({ font: f.value.trim() }); };
      f.onfocus = () => f.select();
      if (!document.getElementById('st-fonts')) { const dl = document.createElement('datalist'); dl.id = 'st-fonts'; document.body.appendChild(dl); fonts().then((list) => { dl.innerHTML = [...FONTS_TOP.filter((x) => list.includes(x)), ...list.filter((x) => !FONTS_TOP.includes(x))].map((x) => `<option value="${esc(x)}">`).join(''); }); }
      P.append(f, num('', 'Text size (points)', common(texty, 'size'), (v) => I.style({ size: v }), { min: 1, step: 1 }));
      const tog = (k, label, title) => { const b = btn(label, title, () => I.style({ [k]: 'toggle' }), 'st-tg ' + k + (common(texty, k) ? ' on' : '')); return b; };
      P.append(tog('b', '<b>B</b>', 'Bold (Ctrl+B)'), tog('i', '<i>I</i>', 'Italic (Ctrl+I)'), tog('u', '<u>U</u>', 'Underline (Ctrl+U)'));
      P.appendChild(colour('A', 'Text colour', common(texty, 'color') || '#111111', (v) => I.style({ color: v })));
      const al = common(texty, 'align') || 'left';
      for (const [v, icn, title] of [['left', IC.al, 'Left'], ['center', IC.ac, 'Centre'], ['right', IC.ar, 'Right']]) P.appendChild(btn(icn, 'Align text: ' + title, () => I.style({ align: v }), al === v ? 'on' : ''));
      P.appendChild(btn(IC.bullets, 'Bullets, numbers or none', (ev) => menu(ev.currentTarget, (m) => { item(m, 'Bullets', () => listStyle(I, 'bullet')); item(m, 'Numbers', () => listStyle(I, 'number')); item(m, 'None', () => listStyle(I, '')); }), common(texty, 'list') ? 'on' : ''));
      P.appendChild(btn('⋯', 'Spacing and position in the box', (ev) => menu(ev.currentTarget, (m) => {
        m.append(num('Line height', 'Line height (1.2 is normal)', common(texty, 'lh') || 1.2, (v) => I.style({ lh: v }), { step: 0.05, min: 0.6 }),
          num('Letter spacing', 'Space between letters (points)', common(texty, 'ls') || 0, (v) => I.style({ ls: v || null }), { step: 0.5 }),
          num('Padding', 'Space inside the box (points)', (() => { const p = common(texty, 'pad'); return Array.isArray(p) ? p[0] : p || 0; })(), (v) => I.style({ pad: v }), { min: 0 }));
        for (const [v, l] of [['top', 'Top'], ['middle', 'Middle'], ['bottom', 'Bottom']]) item(m, 'Text at the ' + l.toLowerCase(), () => I.style({ valign: v === 'top' ? null : v }));
      }, 'st-form')));
      P.appendChild(sep());
    }
    if (shapey.length) {
      const lines = shapey.every(U.isLine);
      if (!lines) P.appendChild(colour('Fill', 'Fill colour', common(shapey, 'fill'), (v) => I.style({ fill: v }), true));
      P.appendChild(colour(lines ? 'Line' : 'Edge', 'Outline colour', common(shapey, 'stroke'), (v) => I.style(v ? { stroke: v, ...(common(shapey, 'sw') ? {} : { sw: r2(Math.max(1, 1.5 * I.unit())) }) } : { stroke: null }), !lines));
      P.appendChild(num('', 'Outline thickness (points)', common(shapey, 'sw') || 0, (v) => I.style({ sw: v }), { min: 0, step: 0.5 }));
      if (!lines && shapey.some((e) => (e.shape || 'rect') === 'rect')) P.appendChild(num('◜', 'Corner radius (points)', common(shapey, 'radius') || 0, (v) => I.style({ radius: v || null }), { min: 0 }));
      P.appendChild(sep());
    }
    if (one && one.t === 'image') {
      P.appendChild(btn('Replace', 'Choose another picture', () => { const i = document.createElement('input'); i.type = 'file'; i.accept = 'image/*'; i.onchange = async () => { const f = i.files[0]; if (!f) return; const b = new Uint8Array(await f.arrayBuffer()); let s = ''; for (let k = 0; k < b.length; k += 0x8000) s += String.fromCharCode.apply(null, b.subarray(k, k + 0x8000)); const r = await api('/api/studio/asset', { doc: I.doc, name: f.name, data: btoa(s) }); I.update([[one.id, { asset: r.asset, crop: null, h: r2(one.w * r.h / r.w) }]]); }; i.click(); }, 'st-t'));
      P.appendChild(btn('Crop', 'Trim the picture\'s edges', (ev) => menu(ev.currentTarget, (m) => {
        const c = (one.crop || [0, 0, 0, 0]).slice();
        ['Left', 'Top', 'Right', 'Bottom'].forEach((l, k) => { const w = h('label', 'st-range', `<span>${l}</span>`); const i = document.createElement('input'); i.type = 'range'; i.min = 0; i.max = 45; i.value = Math.round(c[k] * 100); i.oninput = () => { c[k] = i.value / 100; one.crop = c.slice(); I.refresh(one.id); }; i.onchange = () => I.send([{ op: 'update', id: one.id, set: { crop: c.some((x) => x > 0) ? c.map(r2) : null } }]); w.appendChild(i); m.appendChild(w); });
      }, 'st-form'), 'st-t'));
      P.appendChild(num('◜', 'Rounded corners (points)', one.radius || 0, (v) => I.style({ radius: v || null }), { min: 0 }));
      P.appendChild(sep());
    }
    P.appendChild(num('Opacity', 'Opacity (%)', Math.round((common(els, 'op') == null ? 1 : common(els, 'op')) * 100), (v) => I.style({ op: v >= 100 ? null : Math.max(0, v) / 100 }), { min: 0, step: 5 }));
    P.appendChild(btn('Shadow', 'Soft shadow', () => I.style({ shadow: common(els, 'shadow') ? null : { y: r2(4 * I.unit()), blur: r2(14 * I.unit()), op: 0.3 } }), 'st-t' + (common(els, 'shadow') ? ' on' : '')));
    P.appendChild(sep());
    P.appendChild(btn(IC.front, 'Order: front, forward, backward, back', (ev) => menu(ev.currentTarget, (m) => { item(m, 'Bring to front', () => I.order('front'), 'Ctrl+Shift+]'); item(m, 'Bring forward', () => I.order('forward'), 'Ctrl+]'); item(m, 'Send backward', () => I.order('backward'), 'Ctrl+['); item(m, 'Send to back', () => I.order('back'), 'Ctrl+Shift+['); })));
    P.appendChild(btn(IC.ac, 'Align and space out', (ev) => menu(ev.currentTarget, (m) => {
      const ids = els.map((e) => e.id), to = els.length === 1 ? 'page' : 'selection';
      const row = h('div', 'st-row');
      for (const [how, icn] of [['left', IC.al], ['center', IC.ac], ['right', IC.ar], ['top', IC.at], ['middle', IC.am], ['bottom', IC.ab]]) row.appendChild(btn(icn, `Align ${how}` + (to === 'page' ? ' on the page' : ''), () => { closeMenu(); I.send([{ op: 'align', ids, how, to }]); }));
      m.appendChild(row);
      if (els.length > 1) { item(m, 'Align to the page instead…', () => I.send([{ op: 'align', ids, how: 'center', to: 'page' }, { op: 'align', ids, how: 'middle', to: 'page' }])); }
      if (els.length > 2) { item(m, 'Space out evenly, across', () => I.send([{ op: 'distribute', ids, axis: 'h' }])); item(m, 'Space out evenly, down', () => I.send([{ op: 'distribute', ids, axis: 'v' }])); }
    })));
    if (els.length > 1 || els.some((e) => e.group)) P.appendChild(btn(IC.group, els.some((e) => e.group) ? 'Ungroup (Ctrl+Shift+G)' : 'Group (Ctrl+G)', () => I.send([{ op: els.some((e) => e.group) ? 'ungroup' : 'group', ids: els.map((e) => e.id) }]), els.some((e) => e.group) ? 'on' : ''));
    P.appendChild(btn(IC.lock, 'Lock in place (and unlock)', () => I.send([{ op: els.some((e) => e.lock) ? 'unlock' : 'lock', ids: els.map((e) => e.id) }]), els.some((e) => e.lock) ? 'on' : ''));
    P.appendChild(btn(IC.dup, 'Duplicate (Ctrl+D)', () => { I.copy(); I.paste(); }));
    P.appendChild(btn(IC.del, 'Delete (Del)', () => I.del()));
    if (I.kind === 'pptx') P.appendChild(btn(IC.anim, 'Animate', (ev) => fxMenu(I, ev.currentTarget, els.map((e) => e.id))));
    if (one) {
      P.appendChild(h('span', 'st-sp'));
      const geo = (k, label, title) => num(label, title, one[k] || 0, (v) => I.update([[one.id, { [k]: k === 'rot' ? (v % 360 || null) : v }]]));
      P.append(geo('x', 'X', 'Left edge (points)'), geo('y', 'Y', 'Top edge (points)'), geo('w', 'W', 'Width (points)'));
      if (!U.isLine(one)) P.appendChild(geo('h', 'H', 'Height (points)'));
      P.appendChild(geo('rot', '∠', 'Turn (degrees)'));
    }
  }
  function listStyle(I, kind) {
    const ch = [];
    for (const e of I.selected()) { if (!(e.t === 'text' || e.t === 'shape')) continue; const paras = U.deep(U.parasOf(e)).map((p) => { const q = { ...p }; delete q.list; return q; }); ch.push([e.id, { list: kind || null, ...(e.paras ? { paras } : {}) }]); }
    if (ch.length) I.update(ch);
  }
  function styleRange(I, set) {                       // while typing: style the selected words (or the whole box when nothing is selected)
    const sel = window.getSelection();
    const e = I.el(I.editing);
    if (!sel || sel.isCollapsed || !e) return false;
    document.execCommand('styleWithCSS', false, true);
    for (const k in set) {
      const v = set[k];
      if (k === 'b') document.execCommand('bold');
      else if (k === 'i') document.execCommand('italic');
      else if (k === 'u') document.execCommand('underline');
      else if (k === 'color' && v) document.execCommand('foreColor', false, v);
      else if (k === 'font' && v) { U.needFont(v, I); document.execCommand('fontName', false, v); }
      else if (k === 'size' && v) {
        document.execCommand('fontSize', false, '7');
        I.nodes.get(I.editing).querySelectorAll('font[size="7"], span[style*="xxx-large"]').forEach((n) => { n.removeAttribute('size'); n.style.fontSize = v * (e.fit || 1) + 'px'; });
      } else return false;
    }
    return true;
  }
  function pageProps(I, P) {
    const pg = I.page;
    if (!pg) return;
    P.appendChild(h('span', 'st-what', esc(`${I.kind === 'pptx' ? 'Slide' : 'Page'} ${I.scene.pages.indexOf(pg) + 1} of ${I.scene.pages.length}`)));
    const s = h('select', 'st-selbox');
    s.title = I.kind === 'pptx' ? 'Slide size (all slides)' : 'Page size';
    const mm = (v) => Math.round(v / 72 * 25.4);
    s.innerHTML = `<option value="">${mm(pg.w)} × ${mm(pg.h)} mm</option>` + SIZES.map(([v, l]) => `<option value="${v}">${l}</option>`).join('');
    s.onchange = () => { if (s.value) I.send([{ op: 'set_page', page: pg.id, preset: s.value }]).then(() => setTimeout(() => I.fit(), 50)); };
    P.append(s, colour('Background', 'Background colour', pg.bg || '#ffffff', (v) => I.send([{ op: 'set_page', page: pg.id, bg: v || '#ffffff' }])));
    P.appendChild(h('span', 'st-hint', 'Click to select · Double-click text to edit · Space+drag to pan · Ctrl+wheel to zoom'));
  }

  /* ---------------------------------------------------------------- pages */
  function pagesChanged(I) {
    syncPageNav(I);
    const nav = I.nav;
    nav.textContent = '';
    if (!I.navOpen) return;
    I.scene.pages.forEach((pg, k) => {
      const d = h('div', 'st-thumb' + (pg.id === I.pageId ? ' on' : ''));
      d.dataset.page = pg.id;
      d.innerHTML = `<b>${k + 1}</b><span class="im" style="aspect-ratio:${pg.w}/${pg.h}"><img loading="lazy" alt="" src="/api/studio/thumb?doc=${I.doc}&page=${encodeURIComponent(pg.id)}&px=260&r=${I.rev}"></span>`;
      d.onclick = () => I.showPage(pg.id, false, { align: 'top' });
      d.oncontextmenu = (ev) => { ev.preventDefault(); pageMenu(I, d, pg, k); };
      nav.appendChild(d);
    });
    const add = btn('+', I.kind === 'pptx' ? 'New slide' : 'New page', () => I.send([{ op: 'add_page', after: I.pageId }]).then((r) => { const id = r && r.results[0].page; if (id) setTimeout(() => I.showPage(id, false, { align: 'top' }), 30); }), 'addpage');
    nav.appendChild(add);
  }
  function pageMenu(I, anchor, pg, k) {
    menu(anchor, (m) => {
      item(m, 'Duplicate', () => I.send([{ op: 'add_page', after: pg.id, copy_of: pg.id }]));
      item(m, 'New after this', () => I.send([{ op: 'add_page', after: pg.id }]));
      if (k > 0) item(m, 'Move up', () => I.send([{ op: 'move_page', page: pg.id, to: k }]));
      if (k < I.scene.pages.length - 1) item(m, 'Move down', () => I.send([{ op: 'move_page', page: pg.id, to: k + 2 }]));
      if (I.scene.pages.length > 1) item(m, 'Delete', () => I.send([{ op: 'delete_page', page: pg.id }]));
    });
  }
  function pageChanged(I) { I.nav.querySelectorAll('.st-thumb').forEach((n) => n.classList.toggle('on', n.dataset.page === I.pageId)); syncPageNav(I); selChanged(I); animsChanged(I); }
  function thumbsSoon(I) {
    clearTimeout(I._thumbT);
    I._thumbT = setTimeout(() => { if (!I.alive || !I.navOpen) return; const n = I.nav.querySelector(`.st-thumb[data-page="${CSS.escape(I.pageId)}"] img`); if (n) n.src = `/api/studio/thumb?doc=${I.doc}&page=${encodeURIComponent(I.pageId)}&px=260&r=${I.rev}`; }, 1800);
  }
  function zoomChanged(I) { if (I.zoomEl) I.zoomEl.textContent = Math.round(I.zoom * 100) + '%'; }
  function histChanged(I) { if (!I.bUndo) return; I.bUndo.disabled = !I.undoN; I.bRedo.disabled = !I.redoN; }
  function status(I, ms) {
    if (!I.statusEl) return;
    const s = I.statusEl;
    s.className = 'st-status' + (I.saveError ? ' err' : I.saved ? ' ok' : '');
    s.textContent = I.saveError ? 'Not saved: ' + I.saveError : I.saved ? `Saved · rev ${I.rev}` : I.autosave ? `Saving… rev ${I.rev}` : `Not saved · rev ${I.rev}`;
    s.title = `Revision ${I.rev}. Every edit, yours or the AI's, gets the next number.` + (ms ? ` Last save took ${ms} ms.` : '');
    I.cx.info(`${I.kind === 'pptx' ? 'PowerPoint' : 'PDF'} · ${I.scene.pages.length} ${I.kind === 'pptx' ? 'slide' : 'page'}${I.scene.pages.length === 1 ? '' : 's'} · rev ${I.rev}`);
  }
  function note(I, text, undo) {
    const n = I.noteEl;
    n.textContent = '';
    n.appendChild(h('span', '', esc(text)));
    if (undo) n.appendChild(btn('Undo', 'Take that step back', () => { I.undo(false); n.hidden = true; }, 'st-t'));
    n.appendChild(btn(IC.x, 'Close', () => { n.hidden = true; }, 'tiny'));
    n.hidden = false;
    clearTimeout(I._noteT);
    I._noteT = setTimeout(() => { n.hidden = true; }, undo ? 14000 : 5000);
  }
  function diskChanged(I) {
    const n = I.noteEl;
    n.textContent = '';
    n.appendChild(h('span', '', 'The file changed on disk while there were edits here.'));
    n.appendChild(btn('Keep mine', 'Write this version over the file', () => { api('/api/studio/reload', { doc: I.doc, take: 'mine' }); n.hidden = true; }, 'st-t'));
    n.appendChild(btn('Load the file', 'Drop the edits made here', () => { api('/api/studio/reload', { doc: I.doc, take: 'disk' }); n.hidden = true; }, 'st-t'));
    n.hidden = false;
    clearTimeout(I._noteT);
  }
  async function history(I) {
    const r = await api(`/api/studio/log?doc=${I.doc}`);
    const d = modal('What changed', (box) => {
      const list = h('div', 'st-log');
      for (const c of r.log.slice().reverse()) list.appendChild(h('div', 'row ' + (c.who === I.user ? 'me' : c.who === 'ai' ? 'ai' : 'file'), `<b>r${c.rev}</b><i>${esc(c.who === I.user ? 'you' : c.who === 'ai' ? 'AI' : c.who)}</i><span>${esc(c.summary || '')}</span><time>${new Date(c.at * 1000).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })}</time>`));
      if (!r.log.length) list.appendChild(h('div', 'row', '<span>No edits yet.</span>'));
      box.appendChild(list);
    });
    return d;
  }
  async function exportAs(I, format) {
    try {
      await I.queue;
      note(I, 'Exporting…');
      const r = await api('/api/studio/export', { doc: I.doc, format, page: I.pageId });
      const n = I.noteEl;
      n.textContent = '';
      n.appendChild(h('span', '', esc(`Exported ${base(r.path)}`)));
      if (format !== 'png') n.appendChild(btn('Open', 'Open it here', () => window.KCF.openFile(r.path), 'st-t'));
      const a = document.createElement('a'); a.className = 'st-b st-t'; a.textContent = 'Download'; a.href = '/api/files/raw?path=' + encodeURIComponent(r.path) + '&download=1'; a.setAttribute('download', base(r.path));
      n.append(a, btn(IC.x, 'Close', () => { n.hidden = true; }, 'tiny'));
      n.hidden = false; clearTimeout(I._noteT);
      window.KCF?.refreshSoon();
    } catch (e) { toast(e.message || 'Export failed'); }
  }
  function modal(title, fill) {
    const back = h('div', 'st-modal');
    const box = h('div', 'st-dialog');
    const head = h('div', 'st-dhead', `<b>${esc(title)}</b>`);
    head.appendChild(btn(IC.x, 'Close', () => back.remove(), 'tiny'));
    box.appendChild(head);
    fill(box, () => back.remove());
    back.appendChild(box);
    back.addEventListener('pointerdown', (ev) => { if (ev.target === back) back.remove(); });
    back.addEventListener('keydown', (ev) => { ev.stopPropagation(); if (ev.key === 'Escape') back.remove(); });
    document.body.appendChild(back);
    return back;
  }
  function editCell(I, e, td) {
    if (!td || e.lock) return;
    const ri = +td.dataset.r, ci = +td.dataset.c;
    td.contentEditable = 'true'; td.focus();
    const done = () => { td.contentEditable = 'false'; const cells = U.deep(e.cells); cells[ri][ci] = { ...(cells[ri][ci] || {}), text: td.innerText.replace(/\n$/, '') }; if (cells[ri][ci].text !== ((e.cells[ri] || [])[ci] || {}).text) I.update([[e.id, { cells }]]); };
    td.addEventListener('blur', done, { once: true });
    td.addEventListener('keydown', (ev) => { ev.stopPropagation(); if (ev.key === 'Escape' || (ev.key === 'Enter' && !ev.shiftKey)) { ev.preventDefault(); td.blur(); } });
  }

  /* ---------------------------------------------------------------- animations: the timeline, the preview, Present */
  function fxMenu(I, anchor, ids) {
    menu(anchor, (m) => {
      let last = '';
      for (const [cls, fx, label] of FX) {
        if (cls !== last) { m.appendChild(h('div', 'st-mh', { in: 'Entrance', emph: 'Emphasis', out: 'Exit' }[cls])); last = cls; }
        item(m, label, () => { I.send([{ op: 'add_animation', ids, fx, cls, on: 'click' }]).then(() => { I.animBox.hidden = false; I.bAnim.classList.add('on'); animsChanged(I); }); });
      }
      if (ids.length > 1) { m.appendChild(h('div', 'st-mh', 'Several at once')); item(m, 'Fly in, one after another', () => I.send([{ op: 'add_animation', ids, fx: 'fly', cls: 'in', dir: 'down', stagger: 0.15, on: 'click' }]).then(() => { I.animBox.hidden = false; animsChanged(I); })); item(m, 'Fade in, one after another', () => I.send([{ op: 'add_animation', ids, fx: 'fade', cls: 'in', stagger: 0.2, on: 'click' }]).then(() => { I.animBox.hidden = false; animsChanged(I); })); }
      if (I.page.anims && I.page.anims.some((a) => ids.includes(a.el))) item(m, 'Remove its animations', () => I.send([{ op: 'clear_animations', ids }]));
    });
  }
  function animsChanged(I) {
    const B = I.animBox;
    if (!B || B.hidden || I.kind !== 'pptx') return;
    const pg = I.page, anims = pg.anims || [];
    B.textContent = '';
    const head = h('div', 'st-ahead', `<b>Animations on this slide</b><span>${anims.length ? anims.length + (anims.length === 1 ? ' step' : ' steps') : 'none yet: select something and choose Animate'}</span>`);
    head.appendChild(h('span', 'st-sp'));
    head.appendChild(btn(IC.play + '<span>Play</span>', 'Preview this slide\'s animations on the canvas', () => preview(I), 'st-w'));
    head.appendChild(btn(IC.x, 'Close', () => { B.hidden = true; I.bAnim.classList.remove('on'); setTimeout(() => { if (!I.userZoomed) I.fit(); else { I.overlay(); I.syncScrollbars(); } }, 30); }, 'tiny'));
    B.appendChild(head);
    const list = h('div', 'st-alist');
    const put = (next) => I.send([{ op: 'set_animation', page: pg.id, anims: next }]);
    let click = 0;
    anims.forEach((a, k) => {
      if (a.on === 'click' || k === 0) click++;
      const e = pg.els.find((x) => x.id === a.el);
      const row = h('div', 'st-arow' + (I.sel.has(a.el) ? ' on' : ''));
      row.appendChild(h('b', '', a.on === 'click' || k === 0 ? String(click) : ''));
      const nm = btn(esc(e ? (e.name || e.id) : a.el || '?'), 'Select it', () => { if (e) I.select([e.id]); }, 'st-t name');
      row.appendChild(nm);
      if (a.raw != null) row.appendChild(h('span', 'st-raw', esc(a.label || 'PowerPoint effect') + ' (kept as it is)'));
      else {
        const s = h('select', 'st-selbox');
        s.innerHTML = [['in', 'Entrance'], ['emph', 'Emphasis'], ['out', 'Exit']].map(([c, l]) => `<optgroup label="${l}">` + FX.filter((f) => f[0] === c).map((f) => `<option value="${f[0]}:${f[1]}"${a.cls === f[0] && a.fx === f[1] ? ' selected' : ''}>${f[2]}</option>`).join('') + '</optgroup>').join('');
        s.onchange = () => { const [cls, fx] = s.value.split(':'); const n = U.deep(anims); n[k] = { ...n[k], cls, fx, dur: DUR[fx] }; if (!['fly', 'wipe'].includes(fx)) delete n[k].dir; put(n); };
        row.appendChild(s);
        if (['fly', 'wipe'].includes(a.fx)) { const d = h('select', 'st-selbox'); d.title = a.cls === 'out' ? 'Towards' : 'From'; d.innerHTML = [['left', 'left'], ['right', 'right'], ['up', 'top'], ['down', 'bottom']].map(([v, l]) => `<option value="${v}"${(a.dir || 'down') === v ? ' selected' : ''}>${a.cls === 'out' ? 'to the ' : 'from the '}${l}</option>`).join(''); d.onchange = () => { const n = U.deep(anims); n[k].dir = d.value; put(n); }; row.appendChild(d); }
      }
      const on = h('select', 'st-selbox');
      on.innerHTML = [['click', 'On click'], ['with', 'With previous'], ['after', 'After previous']].map(([v, l]) => `<option value="${v}"${a.on === v ? ' selected' : ''}>${l}</option>`).join('');
      on.onchange = () => { const n = U.deep(anims); n[k].on = on.value; put(n); };
      row.appendChild(on);
      if (a.raw == null) row.append(num('s', 'How long it takes (seconds)', a.dur, (v) => { const n = U.deep(anims); n[k].dur = Math.max(0.01, v); put(n); }, { step: 0.1, min: 0 }), num('wait', 'Wait before it starts (seconds)', a.delay || 0, (v) => { const n = U.deep(anims); if (v > 0) n[k].delay = v; else delete n[k].delay; put(n); }, { step: 0.1, min: 0 }));
      row.appendChild(h('span', 'st-sp'));
      row.append(btn(IC.up, 'Earlier', () => { if (!k) return; const n = U.deep(anims); [n[k - 1], n[k]] = [n[k], n[k - 1]]; put(n); }, 'tiny'), btn(IC.down, 'Later', () => { if (k >= anims.length - 1) return; const n = U.deep(anims); [n[k + 1], n[k]] = [n[k], n[k + 1]]; put(n); }, 'tiny'), btn(IC.x, 'Remove', () => put(anims.filter((_, j) => j !== k)), 'tiny'));
      list.appendChild(row);
    });
    B.appendChild(list);
  }
  /* The steps of a slide: each click starts a group; inside it "with" starts with the one before, "after" when it ends. */
  function schedule(anims) {
    const groups = [];
    let g = null, prevStart = 0, prevEnd = 0;
    (anims || []).forEach((a, k) => {
      if (a.raw != null && !['fade', 'fly', 'wipe', 'zoom', 'float', 'appear', 'pulse', 'grow', 'spin'].includes(a.fx)) a = { ...a, fx: 'fade', cls: a.cls || 'in' };
      if (a.on === 'click' || !g) { g = { auto: a.on !== 'click' && k === 0, items: [] }; groups.push(g); prevStart = 0; prevEnd = 0; }
      const start = (a.on === 'after' ? prevEnd : a.on === 'with' ? prevStart : 0) + (a.delay || 0);
      const dur = Math.max(0.01, a.dur || DUR[a.fx] || 0.5);
      g.items.push({ a, start, dur });
      prevStart = start - (a.delay || 0); prevEnd = Math.max(prevEnd, start + dur);
      g.len = Math.max(g.len || 0, start + dur);
    });
    return groups;
  }
  function keyframes(a, pg, e) {
    const d = a.dir || (a.fx === 'fly' ? 'down' : 'left');
    const off = { left: [-(e.x + e.w) - 20, 0], right: [pg.w - e.x + 20, 0], up: [0, -(e.y + e.h) - 20], down: [0, pg.h - e.y + 20] }[d] || [0, 0];
    const wipe = { left: 'inset(0 100% 0 0)', right: 'inset(0 0 0 100%)', up: 'inset(0 0 100% 0)', down: 'inset(100% 0 0 0)' }[d];
    const full = 'inset(0 0 0 0)';
    const k = { appear: [{ opacity: 0 }, { opacity: 1 }], fade: [{ opacity: 0 }, { opacity: 1 }], fly: [{ translate: `${off[0]}px ${off[1]}px` }, { translate: '0px 0px' }], wipe: [{ clipPath: wipe }, { clipPath: full }],
      zoom: [{ scale: 0, opacity: 0 }, { scale: 1, opacity: 1 }], float: [{ translate: `0px ${pg.h * 0.1}px`, opacity: 0 }, { translate: '0px 0px', opacity: 1 }] }[a.fx];
    if (a.cls === 'emph') return { pulse: [{ scale: 1, opacity: 1 }, { scale: 1.05, opacity: 0.6, offset: 0.5 }, { scale: 1, opacity: 1 }], grow: [{ scale: 1 }, { scale: 1.5 }], spin: [{ rotate: '0deg' }, { rotate: '360deg' }] }[a.fx] || [{ opacity: 1 }, { opacity: 1 }];
    return a.cls === 'out' ? (k || [{ opacity: 0 }, { opacity: 1 }]).slice().reverse() : (k || [{ opacity: 0 }, { opacity: 1 }]);
  }
  /* Runs a slide's timeline on a set of element nodes. Returns {next(): plays the next click group, false when done; stop()}. */
  function player(pg, nodes, onIdle) {
    const groups = schedule(pg.anims), running = [];
    const firstIn = new Map();
    (pg.anims || []).forEach((a, k) => { if (!firstIn.has(a.el)) firstIn.set(a.el, a.cls === 'in' ? k : -1); });
    for (const [id, k] of firstIn) if (k >= 0) { const n = nodes.get(id); if (n) n.style.visibility = 'hidden'; }       // it will come in: hidden until then
    let gi = 0;
    const run = (g) => {
      let left = g.items.length;
      for (const it of g.items) {
        const n = nodes.get(it.a.el), e = (pg.els || []).find((x) => x.id === it.a.el);
        if (!n || !e) { left--; continue; }
        const t = setTimeout(() => {
          if (it.a.cls === 'in') n.style.visibility = '';
          const an = n.animate(keyframes(it.a, pg, e), { duration: it.dur * 1000, easing: it.a.fx === 'spin' || it.a.fx === 'wipe' ? 'linear' : 'cubic-bezier(.2,.7,.3,1)', fill: it.a.cls === 'emph' && it.a.fx !== 'grow' ? 'none' : 'forwards' });
          running.push(an);
          an.onfinish = () => { if (it.a.cls === 'out') n.style.visibility = 'hidden'; if (--left <= 0 && onIdle) onIdle(); };
        }, it.start * 1000);
        running.push({ cancel: () => clearTimeout(t) });
      }
      if (!g.items.length && onIdle) onIdle();
    };
    const api2 = {
      groups: groups.length,
      next() { if (gi >= groups.length) return false; run(groups[gi++]); while (gi < groups.length && groups[gi].auto) run(groups[gi++]); return true; },
      stop() { running.forEach((r) => { try { r.cancel(); } catch { /* done */ } }); for (const n of nodes.values()) n.style.visibility = ''; },
    };
    if (groups.length && groups[0].auto) api2.next();
    return api2;
  }
  function preview(I) {
    if (I._pv) { I._pv.stop(); I._pv = null; }
    const pg = I.page;
    if (!(pg.anims || []).length) { toast('Nothing to play yet: select something and choose Animate', 1800); return; }
    I.select([]);
    const p = I._pv = player(pg, I.nodes);
    const step = () => { if (I._pv !== p) return; if (!p.next()) { setTimeout(() => { if (I._pv === p) { p.stop(); I._pv = null; } }, 900); return; } const g = schedule(pg.anims); setTimeout(step, ((g[Math.min(p._i = (p._i || 0) + 1, g.length) - 1] || {}).len || 0.5) * 1000 + 450); };
    step();
  }
  function present(I, start) {
    if (I.editing) I.endEdit();
    const back = h('div', 'st-present');
    back.tabIndex = 0;
    const stage = h('div', 'st-stage'), hud = h('div', 'st-hud');
    back.append(stage, hud);
    document.body.appendChild(back);
    let k = Math.max(0, start || 0), play = null;
    const show = async () => {
      let pg = I.scene.pages[k];
      if (pg.lazy) { const r = await api(`/api/studio/page?doc=${I.doc}&page=${encodeURIComponent(pg.id)}`); I.scene.pages[k] = pg = r.page; }
      stage.textContent = '';
      const P = h('div', 'st-page');
      P.style.cssText = `width:${pg.w}px;height:${pg.h}px;background-color:${pg.bg || '#fff'};background-size:100% 100%`;
      if (pg.bggrad) P.style.backgroundImage = pg.bggrad; else if (pg.bgimg) P.style.backgroundImage = `url("${U.fileUrl(I, 'assets/' + pg.bgimg)}")`;
      const s = Math.min(window.innerWidth / pg.w, window.innerHeight / pg.h);
      P.style.transform = `translate(${(window.innerWidth - pg.w * s) / 2}px, ${(window.innerHeight - pg.h * s) / 2}px) scale(${s})`;
      const nodes = new Map();
      const raws = (pg.els || []).some(U.isRaw);
      if (raws && I.kind === 'pdf') P.style.backgroundImage = `url("/api/studio/thumb?doc=${I.doc}&page=${encodeURIComponent(pg.id)}&px=2400&r=${I.rev}")`;
      else for (const e of pg.els || []) { const n = h('div', 'st-el st-' + e.t); n.dataset.id = e.id; U.fill(n, e, { sel: new Set(), layers: I.layers, doc: I.doc }); nodes.set(e.id, n); P.appendChild(n); }
      stage.appendChild(P);
      play = player(pg, nodes);
      hud.textContent = `${k + 1} / ${I.scene.pages.length}`;
    };
    const fwd = () => { if (play && play.next()) return; if (k < I.scene.pages.length - 1) { k++; show(); } else close(); };
    const bwd = () => { if (k > 0) { k--; show(); } };
    const close = () => { if (play) play.stop(); back.remove(); if (document.fullscreenElement) document.exitFullscreen().catch(() => {}); I.view.focus({ preventScroll: true }); };
    back.addEventListener('keydown', (ev) => { ev.stopPropagation(); ev.preventDefault(); if (ev.key === 'Escape') close(); else if (['ArrowRight', 'ArrowDown', ' ', 'Enter', 'PageDown'].includes(ev.key)) fwd(); else if (['ArrowLeft', 'ArrowUp', 'PageUp', 'Backspace'].includes(ev.key)) bwd(); });
    back.addEventListener('click', fwd);
    back.addEventListener('contextmenu', (ev) => { ev.preventDefault(); bwd(); });
    back.requestFullscreen?.().catch(() => {});
    window.addEventListener('resize', function rs() { if (!back.isConnected) { window.removeEventListener('resize', rs); return; } show(); });
    back.focus();
    show();
    I._present = { close, fwd, bwd, get index() { return k; } };
  }

  /* ---------------------------------------------------------------- a new poster or presentation */
  function newDialog(dir) {
    modal('New poster or presentation', (box, close) => {
      const f = h('form', 'st-new');
      f.innerHTML = `
        <div class="kinds"><label><input type="radio" name="kind" value="pdf" checked><span><b>Poster</b><i>a print-ready PDF</i></span></label>
          <label><input type="radio" name="kind" value="pptx"><span><b>Presentation</b><i>a PowerPoint file</i></span></label>
          <label><input type="radio" name="kind" value="social"><span><b>Social post</b><i>a PDF, export as PNG</i></span></label></div>
        <label class="fld"><span>Name</span><input name="name" value="Poster" spellcheck="false" autocomplete="off"></label>
        <label class="fld"><span>Size</span><select name="preset"></select></label>
        <label class="fld"><span>Start from</span><select name="tpl"></select></label>
        <div class="st-where"></div>
        <div class="st-acts"><button type="button" class="st-b txt cancel">Cancel</button><button class="st-b txt go">Create</button></div>`;
      const sync = () => {
        const kind = f.kind.value;
        const sizes = kind === 'pptx' ? SIZES.filter((s) => ['16:9', '4:3'].includes(s[0])) : kind === 'social' ? SIZES.filter((s) => /insta|social/.test(s[0])) : SIZES.filter((s) => /^a\d/.test(s[0]));
        f.preset.innerHTML = sizes.map(([v, l]) => `<option value="${v}">${l}</option>`).join('');
        f.tpl.innerHTML = kind === 'pptx' ? '<option value="talk">Title and content slides</option><option value="blank">Blank</option>' : kind === 'social' ? '<option value="blank">Blank</option>' : '<option value="academic">Scientific poster</option><option value="blank">Blank</option>';
        if (['Poster', 'Presentation', 'Post'].includes(f.name.value)) f.name.value = kind === 'pptx' ? 'Presentation' : kind === 'social' ? 'Post' : 'Poster';
      };
      f.querySelectorAll('[name=kind]').forEach((r) => { r.onchange = sync; });
      sync();
      f.querySelector('.st-where').textContent = 'In ' + dir;
      f.querySelector('.cancel').onclick = close;
      f.addEventListener('keydown', (ev) => ev.stopPropagation());
      f.onsubmit = async (ev) => {
        ev.preventDefault();
        const go = f.querySelector('.go');
        go.disabled = true; go.textContent = 'Creating…';
        try {
          const r = await api('/api/studio/new', { dir, name: f.name.value.trim(), kind: f.kind.value === 'pptx' ? 'pptx' : 'pdf', preset: f.preset.value, template: f.tpl.value, chat: window.KCH.S?.chat });
          close();
          window.KCF?.refreshSoon();
          setTimeout(() => window.KCF.openFile(r.path), 150);
        } catch (e) { toast(e.message || 'Could not create it'); go.disabled = false; go.textContent = 'Create'; }
      };
      box.appendChild(f);
      setTimeout(() => f.name.select(), 30);
    });
  }

  function dispose(I) { closeMenu(); clearTimeout(I._thumbT); clearTimeout(I._noteT); if (I._pv) I._pv.stop(); if (I._present) I._present.close(); document.body.classList.remove('st-wide', 'st-full'); }

  K._ui = { build, setTool, setFull, syncPageNav, defaults, addImages, selChanged, styleRange, pageChanged, pagesChanged, zoomChanged, histChanged, animsChanged, thumbsSoon, status, note, diskChanged, editCell, dispose, present, preview, player, schedule };
  K.newDialog = newDialog;
})();
