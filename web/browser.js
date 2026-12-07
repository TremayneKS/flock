'use strict';
/* The Browser tab: Flock's built-in browser (harness/browser.py), live. You see what the agent's Browser tool does, as it
   does it, and can use the same page yourself: click, scroll and type on the picture, or go somewhere with the address
   bar. Pictures are fetched only while the tab is showing (one request per new frame), so a hidden tab costs nothing. */
(() => {
  const { $, api, toast } = window.KCH;
  const B = { st: { open: false, available: true, w: 1280, h: 800 }, frame: 0, loop: false, url: '', text: '', textT: 0,
              queue: Promise.resolve(), wheel: null, imgUrl: '' };

  const showing = () => !$('pane-browser').hidden && $('pane-browser').offsetParent !== null && document.visibilityState === 'visible';

  function paint(st) {
    if (!st) return;
    const was = B.st;
    B.st = { ...B.st, ...st };
    const s = B.st;
    if (document.activeElement !== $('brUrl')) $('brUrl').value = s.open ? (s.url && s.url !== 'about:blank' ? s.url : '') : '';
    $('brTitle').textContent = s.open ? (s.error ? 'Could not open the page: ' + s.error : (s.title || s.url || '')) : '';
    $('brTitle').title = $('brTitle').textContent;
    $('brTitle').classList.toggle('bad', !!(s.open && s.error));
    $('brWho').textContent = s.open && s.browser ? s.browser : '';
    $('brLoad').hidden = !(s.open && s.loading);
    for (const id of ['brBack', 'brFwd', 'brReload', 'brClose']) $(id).disabled = !s.open;
    const empty = !s.open || !B.frame;
    $('brImg').hidden = !s.open || !B.frame;
    $('brEmpty').hidden = !empty;
    $('brEmpty').innerHTML = !s.available
      ? '<b>No browser found</b><br>Install Google Chrome (or Microsoft Edge or Chromium) to use the built-in Browser.'
      : !s.open
        ? '<b>The browser is closed</b><br>Type an address above, or ask the agent to open a page. You will see it here, live, and can click and type in it.'
        : 'Opening…';
    if (!s.open && was.open) { B.frame = 0; $('brImg').hidden = true; $('brEmpty').hidden = false; }
    if (s.open && !showing() && (s.url !== was.url || (!was.open && s.open))) $('brDot').hidden = false;   // the agent did something
    kick();
  }

  /* ---- live pictures: one long-poll per frame while the tab is showing */
  async function pump() {
    if (B.loop) return;
    B.loop = true;
    try {
      while (B.st.open && showing()) {
        let r;
        const t0 = Date.now();
        try { r = await fetch('/api/browser/frame?after=' + B.frame, { cache: 'no-store' }); }
        catch { await new Promise((ok) => setTimeout(ok, 1200)); continue; }
        const n = +(r.headers.get('X-Frame') || 0);
        if (r.status === 200) {
          const blob = await r.blob();
          const url = URL.createObjectURL(blob);
          const img = $('brImg');
          img.onload = () => { if (B.imgUrl && B.imgUrl !== url) URL.revokeObjectURL(B.imgUrl); B.imgUrl = url; };
          img.src = url;
          B.frame = n;
          if (img.hidden) { img.hidden = false; $('brEmpty').hidden = true; }
        } else if (Date.now() - t0 < 400) await new Promise((ok) => setTimeout(ok, 700));   // not started yet, or gone
      }
    } finally { B.loop = false; }
  }
  function kick() { if (B.st.open && showing() && !B.loop) pump(); }

  /* ---- actions (in order: a click, then the keys typed after it) */
  function act(body, quiet) {
    B.queue = B.queue.then(async () => {
      try { const r = await api('/api/browser/action', body); paint(r.state); }
      catch (e) { if (e.data?.state) paint(e.data.state); if (!quiet) toast(e.message); }
    });
    return B.queue;
  }
  function open(v) {
    v = String(v || '').trim();
    if (!v) return;
    $('brUrl').blur();
    paint({ open: true, loading: true, url: v, error: '' });
    act({ action: 'open', url: v });
  }

  /* ---- the person's own mouse and keys on the picture, mapped to the page's pixels */
  function at(e) {
    const r = $('brImg').getBoundingClientRect();
    return { x: Math.round((e.clientX - r.left) * (B.st.w || 1280) / r.width), y: Math.round((e.clientY - r.top) * (B.st.h || 800) / r.height) };
  }
  function flushText() {
    clearTimeout(B.textT);
    if (B.text) { const t = B.text; B.text = ''; act({ action: 'text', text: t }, true); }
  }
  const SPECIAL = new Set(['Enter', 'Tab', 'Escape', 'Backspace', 'Delete', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
    'Home', 'End', 'PageUp', 'PageDown', 'F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'F8', 'F9', 'F10', 'F11', 'F12']);

  $('brImg').addEventListener('click', (e) => {
    $('brView').focus({ preventScroll: true });
    flushText();
    act({ action: 'pointer', ...at(e), clicks: e.detail >= 2 ? 2 : 1 }, true);
  });
  $('brImg').addEventListener('contextmenu', (e) => e.preventDefault());
  $('brImg').addEventListener('dragstart', (e) => e.preventDefault());
  $('brView').addEventListener('wheel', (e) => {
    if (!B.st.open || $('brImg').hidden) return;
    e.preventDefault();
    const k = e.deltaMode === 1 ? 40 : e.deltaMode === 2 ? 800 : 1;
    const p = at(e);
    if (!B.wheel) {
      B.wheel = { ...p, dx: 0, dy: 0 };
      setTimeout(() => { const w = B.wheel; B.wheel = null; act({ action: 'wheel', ...w }, true); }, 60);
    }
    B.wheel.dx += (e.shiftKey && !e.deltaX ? e.deltaY : e.deltaX) * k;
    B.wheel.dy += (e.shiftKey && !e.deltaX ? 0 : e.deltaY) * k;
  }, { passive: false });
  $('brView').addEventListener('keydown', (e) => {
    if (!B.st.open || e.isComposing) return;
    const mod = e.ctrlKey || e.metaKey || e.altKey;
    if (mod && !e.altKey && e.key.toLowerCase() === 'v') { e.stopPropagation(); return; }   // the paste event below sends it
    e.stopPropagation();                                    // the app's own shortcuts (Ctrl+E...) stay out of the page
    if (!mod && e.key.length === 1) {
      e.preventDefault();
      B.text += e.key;
      clearTimeout(B.textT);
      B.textT = setTimeout(flushText, 45);
      return;
    }
    if (SPECIAL.has(e.key) || mod) {
      if (['Control', 'Shift', 'Alt', 'Meta'].includes(e.key)) return;
      e.preventDefault();
      flushText();
      const combo = [e.ctrlKey && 'Control', e.altKey && 'Alt', e.metaKey && 'Meta', e.shiftKey && (mod || SPECIAL.has(e.key)) && 'Shift', e.key]
        .filter(Boolean).join('+');
      act({ action: 'key', key: combo }, true);
    }
  });
  $('brView').addEventListener('paste', (e) => {
    const t = e.clipboardData?.getData('text/plain');
    if (!t || !B.st.open) return;
    e.preventDefault();
    flushText();
    act({ action: 'text', text: t }, true);
  });

  /* ---- the bar */
  $('brGo').onclick = () => open($('brUrl').value);
  $('brUrl').addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); open($('brUrl').value); } if (e.key === 'Escape') { $('brUrl').value = B.st.url || ''; $('brUrl').blur(); } });
  $('brBack').onclick = () => act({ action: 'back' });
  $('brFwd').onclick = () => act({ action: 'forward' });
  $('brReload').onclick = () => act({ action: 'reload' });
  $('brClose').onclick = () => act({ action: 'close' });
  $('brWide').onclick = () => {
    const on = !document.body.classList.contains('br-wide');
    document.body.classList.toggle('br-wide', on);
    $('brWide').classList.toggle('on', on);
    $('brWide').title = on ? 'Back to the normal width' : 'Wider: more room for the page';
  };

  function shown(on) {
    if (on) { $('brDot').hidden = true; kick(); }
    else if (document.body.classList.contains('br-wide')) $('brWide').click();
  }
  document.addEventListener('visibilitychange', kick);
  setInterval(kick, 2000);                                  // the panel was opened another way (its button, Ctrl+E)
  api('/api/browser/state').then(paint).catch(() => {});

  window.KCB = { onState: paint, shown, open };
})();
