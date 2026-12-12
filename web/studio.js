'use strict';
/* Studio: the canvas editor for posters, PDFs and presentations (the file pane's viewer for .pdf and .pptx).

   The scene lives on the server (harness/studio.py): one document per file, edited by the person here and by agents
   through tools, each edit a small set of operations with a revision number. This file draws the scene as DOM (text is
   real text, shapes are SVG, pictures are <img>; what a PDF page already held is shown as crisp cut-outs of the page
   until it is re-typed), moves things at 60 fps by transform alone, and sends an edit when a gesture ends. Every commit,
   anyone's, comes back on the app's event stream and is applied here the same way, so the canvas never guesses.

   studio-ui.js adds the bars, panels, animation playback and the prompt bar on top of what this file exposes (KCS._). */
(() => {
  const { el, esc, api, toast, base } = window.KCH;
  const h = (tag, cls, html) => el(tag, cls, html);
  const NSVG = 'http://www.w3.org/2000/svg';
  const CLIENT = 'c' + Math.random().toString(36).slice(2, 10);
  const TEXT_KEYS = ['paras', 'text', 'font', 'size', 'color', 'b', 'i', 'u', 'align', 'valign', 'lh', 'ls', 'list', 'pad', 'wrap', 'fit'];
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const r2 = (v) => Math.round(v * 100) / 100;
  const deep = (o) => JSON.parse(JSON.stringify(o));
  const fileUrl = (I, f, v) => `/api/studio/file?doc=${I.doc}&f=${encodeURIComponent(f)}${v ? '&v=' + encodeURIComponent(v) : ''}`;
  let clipSeq = 0;
  const live = new Set();                           // mounted instances (the file pane shows one viewer at a time; a tab switch can overlap two for a moment)
  const current = () => { let c = null; for (const I of live) if (I.alive && I.root.isConnected) c = I; return c; };

  /* ---------------------------------------------------------------- fonts: the same files the PDF export uses */
  const fontsAsked = new Set();
  function needFont(family, I) {
    if (!family || fontsAsked.has(family)) return;
    fontsAsked.add(family);
    const faces = [['', 'normal', 'normal'], ['b', 'bold', 'normal'], ['i', 'normal', 'italic'], ['bi', 'bold', 'italic']];
    Promise.all(faces.map(([k, weight, style]) => {
      const f = new FontFace(family, `url(/api/studio/font?family=${encodeURIComponent(family)}&b=${k.includes('b') ? 1 : 0}&i=${k.includes('i') ? 1 : 0})`, { weight, style });
      return f.load().then((x) => { document.fonts.add(x); }).catch(() => {});
    })).then(() => { const c = current(); if (c) c.refit(); });
  }

  /* ---------------------------------------------------------------- shapes (the same outlines studio_draw.py draws) */
  const ICONS = {
    check: 'M3 12.5L9 18.5L21 5.5L18.5 3.5L8.8 14L5.2 10.2Z', cross: 'M5 3L12 10L19 3L21 5L14 12L21 19L19 21L12 14L5 21L3 19L10 12L3 5Z',
    plus: 'M10 3L14 3L14 10L21 10L21 14L14 14L14 21L10 21L10 14L3 14L3 10L10 10Z', bolt: 'M13 2L4 14L11 14L9 22L20 9L13 9Z',
    flag: 'M5 2L7 2L7 3L19 3L16 8L19 13L7 13L7 22L5 22Z', bookmark: 'M6 2L18 2L18 22L12 17L6 22Z', play: 'M6 3L20 12L6 21Z',
    home: 'M12 2L22 11L19 11L19 21L14 21L14 14L10 14L10 21L5 21L5 11L2 11Z', sparkle: 'M12 1L14.5 9.5L23 12L14.5 14.5L12 23L9.5 14.5L1 12L9.5 9.5Z',
    heart: 'M12 21C5 15 2 11.5 2 8C2 5 4.2 3 7 3C9 3 11 4.2 12 6C13 4.2 15 3 17 3C19.8 3 22 5 22 8C22 11.5 19 15 12 21Z',
    drop: 'M12 2C8 8 5 11.5 5 15C5 19 8.2 22 12 22C15.8 22 19 19 19 15C19 11.5 16 8 12 2Z',
    pin: 'M12 2C8 2 5 5 5 9C5 14 12 22 12 22C12 22 19 14 19 9C19 5 16 2 12 2Z',
  };
  function radiusOf(e) {
    const w = e.w || 0, hh = e.h || 0;
    if ((e.shape || 'rect') === 'pill') return Math.min(w, hh) / 2;
    return clamp(e.radius || 0, 0, Math.min(w, hh) / 2);
  }
  function scalePath(d, sx, sy) {
    if (Math.abs(sx - 1) < 1e-4 && Math.abs(sy - 1) < 1e-4) return String(d);
    let i = 0;
    return String(d).replace(/-?\d*\.?\d+(?:e[-+]?\d+)?/gi, (m) => { const v = parseFloat(m) * (i % 2 === 0 ? sx : sy); i++; return String(r2(v)); });
  }
  function outlineD(e) {
    const w = e.w || 0, hh = e.h || 0, kind = e.shape || 'rect';
    if (kind === 'ellipse') { const rx = w / 2, ry = hh / 2; return `M${w} ${ry}A${rx} ${ry} 0 1 1 0 ${ry}A${rx} ${ry} 0 1 1 ${w} ${ry}Z`; }
    if (kind === 'triangle') return `M${w / 2} 0L${w} ${hh}L0 ${hh}Z`;
    if (kind === 'diamond') return `M${w / 2} 0L${w} ${hh / 2}L${w / 2} ${hh}L0 ${hh / 2}Z`;
    if (kind === 'star') {
      const p = [];
      for (let k = 0; k < 10; k++) { const a = -Math.PI / 2 + k * Math.PI / 5, rr = k % 2 === 0 ? 0.5 : 0.2; p.push(`${r2(w / 2 + rr * w * Math.cos(a))} ${r2(hh / 2 + rr * hh * Math.sin(a))}`); }
      return 'M' + p.join('L') + 'Z';
    }
    if (kind === 'hexagon') { const q = Math.min(w * 0.25, hh * 0.5); return `M${q} 0L${w - q} 0L${w} ${hh / 2}L${w - q} ${hh}L${q} ${hh}L0 ${hh / 2}Z`; }
    if (kind === 'chevron') { const q = Math.min(w * 0.3, hh * 0.5); return `M0 0L${w - q} 0L${w} ${hh / 2}L${w - q} ${hh}L0 ${hh}L${q} ${hh / 2}Z`; }
    if (kind === 'blockarrow') { const q = Math.min(w * 0.4, hh * 0.6), t = hh * 0.25; return `M0 ${t}L${w - q} ${t}L${w - q} 0L${w} ${hh / 2}L${w - q} ${hh}L${w - q} ${hh - t}L0 ${hh - t}Z`; }
    if (kind === 'callout') {
      const r = Math.min(e.radius || Math.min(w, hh) * 0.12, w / 2, hh * 0.4), bh = hh * 0.8, k = 0.5523 * r;
      return `M${r} 0L${w - r} 0C${w - r + k} 0 ${w} ${r - k} ${w} ${r}L${w} ${bh - r}C${w} ${bh - r + k} ${w - r + k} ${bh} ${w - r} ${bh}L${w * 0.42} ${bh}L${w * 0.22} ${hh}L${w * 0.26} ${bh}L${r} ${bh}C${r - k} ${bh} 0 ${bh - r + k} 0 ${bh - r}L0 ${r}C0 ${r - k} ${r - k} 0 ${r} 0Z`;
    }
    if ((kind === 'path' || kind === 'icon') && (e.d || ICONS[e.icon])) {
      const d = e.d || ICONS[e.icon], vb = e.vb || (e.d ? [w || 1, hh || 1] : [24, 24]);
      return scalePath(d, vb[0] ? w / vb[0] : 1, vb[1] ? hh / vb[1] : 1);
    }
    const r = radiusOf(e);
    if (r > 0.05) { const k = 0.5523 * r; return `M${r} 0L${w - r} 0C${w - r + k} 0 ${w} ${r - k} ${w} ${r}L${w} ${hh - r}C${w} ${hh - r + k} ${w - r + k} ${hh} ${w - r} ${hh}L${r} ${hh}C${r - k} ${hh} 0 ${hh - r + k} 0 ${hh - r}L0 ${r}C0 ${r - k} ${r - k} 0 ${r} 0Z`; }
    return `M0 0L${w} 0L${w} ${hh}L0 ${hh}Z`;
  }
  const isLine = (e) => e.t === 'shape' && ['line', 'arrow', 'divider'].includes(e.shape);
  const isRaw = (e) => !!(e.src && ['text', 'image', 'region', 'shade'].includes(e.src.k) && !e.reflow && !(e.t === 'image' && e.asset));
  const hasText = (e) => (e.paras && e.paras.length) || (typeof e.text === 'string' && e.text);
  function svgNode(tag, attrs) { const n = document.createElementNS(NSVG, tag); for (const k in attrs) if (attrs[k] != null) n.setAttribute(k, attrs[k]); return n; }
  function shapeSvg(e) {
    const w = e.w || 0, hh = e.h || 0, sw = e.sw != null ? e.sw : (e.stroke ? 1 : 0);
    const svg = svgNode('svg', { class: 'st-svg', width: Math.max(w, 1), height: Math.max(hh, 1), viewBox: `0 0 ${Math.max(w, 1)} ${Math.max(hh, 1)}` });
    if (isLine(e)) {
      const col = e.stroke || e.fill || '#111', wd = sw > 0 ? sw : 1.5;
      svg.appendChild(svgNode('path', { d: `M0 0L${w} 0`, stroke: col, 'stroke-width': wd, 'stroke-opacity': e.sop != null ? e.sop : null, fill: 'none', 'stroke-dasharray': dashOf(e, wd), 'stroke-linecap': e.cap === 'round' ? 'round' : 'butt' }));
      if (e.shape === 'arrow' || e.head) {
        const head = e.head || 'end', a = Math.max(wd * 4.2, 7);
        if (head === 'end' || head === 'both') svg.appendChild(svgNode('path', { d: `M${w} 0L${w - a} ${-a / 2}L${w - a} ${a / 2}Z`, fill: col, 'fill-opacity': e.sop != null ? e.sop : null }));
        if (head === 'start' || head === 'both') svg.appendChild(svgNode('path', { d: `M0 0L${a} ${-a / 2}L${a} ${a / 2}Z`, fill: col, 'fill-opacity': e.sop != null ? e.sop : null }));
      }
      return svg;
    }
    if (!e.fill && !(e.stroke && sw > 0) && !e.grad) return null;
    const p = svgNode('path', {
      d: outlineD(e), fill: e.fill || 'none', 'fill-opacity': e.fop != null ? e.fop : null,
      stroke: e.stroke && sw > 0 ? e.stroke : 'none', 'stroke-width': sw || null, 'stroke-opacity': e.sop != null ? e.sop : null,
      'stroke-dasharray': dashOf(e, sw), 'stroke-linecap': e.cap === 'round' ? 'round' : null, 'fill-rule': e.evenodd ? 'evenodd' : null,
    });
    if (e.grad && !e.fill0) { p.setAttribute('fill', 'none'); }
    if (e.clips && e.clips.length) {
      const defs = svgNode('defs', {}), vb = e.vb || [w || 1, hh || 1];
      const sx = vb[0] ? w / vb[0] : 1, sy = vb[1] ? hh / vb[1] : 1;
      let target = svg;
      for (const cl of e.clips) {
        if (!cl || !cl.d) continue;
        const cid = 'stcp_' + (++clipSeq);
        const cp = svgNode('clipPath', { id: cid });
        cp.appendChild(svgNode('path', { d: scalePath(cl.d, sx, sy), 'clip-rule': cl.eo ? 'evenodd' : null }));
        defs.appendChild(cp);
        const g = svgNode('g', { 'clip-path': `url(#${cid})` });
        target.appendChild(g);
        target = g;
      }
      svg.insertBefore(defs, svg.firstChild);
      target.appendChild(p);
    } else {
      svg.appendChild(p);
    }
    return svg;
  }
  function dashOf(e, sw) { return e.dash === 'dash' || e.dash === 'dashed' ? `${sw * 4} ${sw * 3}` : e.dash === 'dot' || e.dash === 'dotted' ? `${sw} ${sw * 2}` : null; }

  /* ---------------------------------------------------------------- text */
  function parasOf(e) {
    if (Array.isArray(e.paras) && e.paras.length) return e.paras.map((p) => (typeof p === 'string' ? { r: [{ t: p }] } : { ...p, r: (typeof p.r === 'string' ? [{ t: p.r }] : (p.r || [])).map((r) => (typeof r === 'string' ? { t: r } : r)) }));
    if (typeof e.text === 'string' && e.text) return e.text.split('\n').map((t) => ({ r: [{ t }] }));
    return [];
  }
  const plainOf = (e) => parasOf(e).map((p) => p.r.map((r) => r.t || '').join('')).join('\n');
  const padOf = (e) => (Array.isArray(e.pad) && e.pad.length === 4 ? e.pad : [e.pad || 0, e.pad || 0, e.pad || 0, e.pad || 0]);
  const BULLETS = ['•', '–', '◦', '•'];
  function textNode(e, I) {
    const box = h('div', 'st-text');
    const pad = padOf(e), size = (e.size || 18) * (e.fit || 1);
    needFont(e.font, I);
    const st = box.style;
    st.padding = pad.map((v) => v + 'px').join(' ');
    st.fontFamily = `"${e.font || 'Arial'}", Arial, sans-serif`;
    st.fontSize = size + 'px';
    st.lineHeight = String(e.lh || 1.2);
    st.color = e.color || '#111111';
    st.fontWeight = e.b ? '700' : '400';
    st.fontStyle = e.i ? 'italic' : 'normal';
    st.textDecoration = e.u ? 'underline' : 'none';
    st.letterSpacing = e.ls ? e.ls + 'px' : '0';
    st.justifyContent = e.valign === 'middle' ? 'center' : e.valign === 'bottom' ? 'flex-end' : 'flex-start';
    if (e.wrap === false) box.classList.add('nowrap');
    const paras = parasOf(e);
    let number = 0;
    for (const p of paras) {
      const d = h('div', 'st-p');
      const kind = p.list !== undefined ? p.list : e.list;
      const lvl = p.lvl || 0, listed = kind === 'bullet' || kind === 'number';
      number = kind === 'number' ? number + 1 : 0;
      d.style.textAlign = p.align || e.align || 'left';
      if (p.align) d.dataset.align = p.align;
      if (listed || lvl) {
        d.style.paddingLeft = (lvl + (listed ? 1 : 0)) * 1.35 * (e.size || 18) + 'px';
        if (listed) { d.dataset.list = kind; d.dataset.mark = kind === 'number' ? number + '.' : BULLETS[Math.min(lvl, 3)]; d.classList.add(kind === 'number' ? 'st-nump' : 'st-bul'); d.style.setProperty('--st-ind', (e.size || 18) + 'px'); }
      }
      if (lvl) d.dataset.lvl = lvl;
      if (p.sb) d.style.marginTop = p.sb + 'px';
      if (p.sa) d.style.marginBottom = p.sa + 'px';
      for (const r of p.r) {
        const parts = String(r.t || '').split('\v');
        parts.forEach((part, k) => {
          if (k) d.appendChild(document.createElement('br'));
          if (!part) return;
          const s = document.createElement('span');
          s.textContent = part;
          const ss = s.style;
          if (r.b !== undefined) ss.fontWeight = r.b ? '700' : '400';
          if (r.i !== undefined) ss.fontStyle = r.i ? 'italic' : 'normal';
          if (r.u !== undefined) ss.textDecoration = r.u ? 'underline' : 'none';
          if (r.s) ss.textDecoration = 'line-through';
          if (r.color) ss.color = r.color;
          if (r.size) ss.fontSize = r.size * (e.fit || 1) + 'px';
          if (r.font) { ss.fontFamily = `"${r.font}", Arial, sans-serif`; needFont(r.font, I); }
          if (r.hl) ss.backgroundColor = r.hl;
          if (r.sup) { ss.verticalAlign = 'super'; ss.fontSize = '0.62em'; }
          if (r.sub) { ss.verticalAlign = 'sub'; ss.fontSize = '0.62em'; }
          d.appendChild(s);
        });
      }
      if (!d.childNodes.length) d.appendChild(document.createElement('br'));
      box.appendChild(d);
    }
    return box;
  }
  const hex = (c) => {
    const m = /rgba?\(([^)]+)\)/.exec(c || '');
    if (!m) return c;
    const p = m[1].split(',').map((x) => parseFloat(x));
    return '#' + p.slice(0, 3).map((v) => clamp(Math.round(v), 0, 255).toString(16).padStart(2, '0')).join('');
  };
  /* what an edited text box holds, read back as paragraphs and runs (only what differs from the box's own look) */
  function readText(box, e) {
    const baseW = e.b ? 700 : 400, size = (e.size || 18) * (e.fit || 1), color = (e.color || '#111111').toLowerCase();
    const paras = [];
    const blocks = [...box.childNodes].filter((n) => n.nodeType === 1 || (n.nodeType === 3 && n.textContent));
    const kids = blocks.some((n) => n.nodeType === 1 && /^(DIV|P|LI|UL|OL)$/.test(n.tagName)) ? blocks : [box];
    const flat = [];
    for (const k of kids) { if (k.nodeType === 1 && /^(UL|OL)$/.test(k.tagName)) flat.push(...k.children); else flat.push(k); }
    for (const blk of flat) {
      const para = { r: [] };
      if (blk.nodeType === 1 && blk !== box) {
        if (blk.dataset.list) para.list = blk.dataset.list;
        if (blk.dataset.lvl) para.lvl = +blk.dataset.lvl;
        if (blk.dataset.align) para.align = blk.dataset.align;
        if (blk.tagName === 'LI') para.list = blk.parentNode.tagName === 'OL' ? 'number' : 'bullet';
      }
      const walk = (n) => {
        if (n.nodeType === 3) {
          const t = n.textContent.replace(/​/g, '');
          if (!t) return;
          const cs = getComputedStyle(n.parentNode), run = { t };
          const w = parseInt(cs.fontWeight, 10) || 400;
          if ((w >= 600) !== (baseW >= 600)) run.b = w >= 600;
          if ((cs.fontStyle === 'italic') !== !!e.i) run.i = cs.fontStyle === 'italic';
          const und = (cs.textDecorationLine || '').includes('underline') || !!n.parentNode.closest('u');
          if (und !== !!e.u) run.u = und;
          if ((cs.textDecorationLine || '').includes('line-through')) run.s = true;
          const col = (hex(cs.color) || '').toLowerCase();
          if (col && col !== color) run.color = col;
          const fs = parseFloat(cs.fontSize);
          if (fs && Math.abs(fs - size) > 0.3) run.size = r2(fs / (e.fit || 1));
          const fam = (cs.fontFamily || '').split(',')[0].replace(/["']/g, '').trim();
          if (fam && fam !== (e.font || 'Arial')) run.font = fam;
          const last = para.r[para.r.length - 1];
          if (last && JSON.stringify({ ...last, t: '' }) === JSON.stringify({ ...run, t: '' })) last.t += t; else para.r.push(run);
        } else if (n.nodeType === 1) {
          if (n.tagName === 'BR') { if (n.nextSibling && para.r.length) para.r[para.r.length - 1].t += '\v'; return; }
          n.childNodes.forEach(walk);
        }
      };
      walk(blk);
      paras.push(para);
    }
    while (paras.length > 1 && !paras[paras.length - 1].r.length) paras.pop();
    return paras.length === 1 && !paras[0].r.length ? [] : paras;
  }

  /* ---------------------------------------------------------------- one element's node */
  function elNode(e, I) {
    const n = h('div', 'st-el st-' + e.t);
    n.dataset.id = e.id;
    fill(n, e, I);
    return n;
  }
  function fill(n, e, I) {
    n.textContent = '';
    n.className = 'st-el st-' + e.t + (e.lock ? ' locked' : '') + (e.layer === 'master' ? ' master' : '') + (I.sel.has(e.id) ? ' sel' : '');
    n.hidden = !!e.hide;
    const st = n.style;
    st.width = (e.w || 0) + 'px';
    st.height = (isLine(e) ? 0 : (e.h || 0)) + 'px';
    st.opacity = e.op != null && e.op < 1 ? String(e.op) : '';
    st.background = '';
    st.boxShadow = '';
    st.borderRadius = '';
    place(n, e);
    const raw = isRaw(e);
    if (raw) {
      n.classList.add('raw');
      const b = e.src.bbox, bw = b[2] - b[0], bh = b[3] - b[1];
      const L = I.layers[e.src.p];
      if (e.src.k === 'region' || e.src.k === 'shade') {
        const f = L && L.sprites && L.sprites[`${e.src.k}:${e.src.i}`];
        if (f) { st.backgroundImage = `url("${fileUrl(I, L.dir + '/' + f, L.v)}")`; st.backgroundSize = '100% 100%'; }
      } else if (L && (e.src.k === 'text' ? L.text : L.images)) {
        const kx = (e.w || 1) / (bw || 1), ky = (e.h || 1) / (bh || 1);
        st.backgroundImage = `url("${fileUrl(I, L.dir + '/' + (e.src.k === 'text' ? L.text : L.images), L.v)}")`;
        st.backgroundSize = `${L.w * kx}px ${L.h * ky}px`;
        st.backgroundPosition = `${-b[0] * kx}px ${-b[1] * ky}px`;
      }
      st.backgroundRepeat = 'no-repeat';
      return;
    }
    if (e.t === 'image') {
      const wrap = h('div', 'st-imgwrap');
      const r = e.shape === 'ellipse' ? '50%' : radiusOf(e) + 'px';
      wrap.style.borderRadius = r;
      if (e.asset) {
        const img = document.createElement('img');
        img.draggable = false;
        img.src = fileUrl(I, 'assets/' + e.asset);
        const c = e.crop || [0, 0, 0, 0], fw = 1 - c[0] - c[2], fh = 1 - c[1] - c[3];
        img.style.width = 100 / (fw || 1) + '%';
        img.style.height = 100 / (fh || 1) + '%';
        img.style.left = -100 * c[0] / (fw || 1) + '%';
        img.style.top = -100 * c[1] / (fh || 1) + '%';
        if (e.flip) img.style.transform = `scale(${e.flip.includes('h') ? -1 : 1}, ${e.flip.includes('v') ? -1 : 1})`;
        wrap.appendChild(img);
      } else wrap.classList.add('missing');
      if (e.stroke && e.sw) wrap.style.boxShadow = `inset 0 0 0 ${e.sw}px ${e.stroke}`;
      n.appendChild(wrap);
      if (e.shadow) st.filter = shadowCss(e.shadow); else st.filter = '';
      return;
    }
    if (e.t === 'table') { n.appendChild(tableNode(e, I)); return; }
    if (e.t === 'opaque') { n.appendChild(h('div', 'st-opaque', esc(e.label || 'Object'))); return; }
    const svg = shapeSvg(e);
    if (svg) n.appendChild(svg);
    if (e.grad && !isLine(e)) { const g = h('div', 'st-grad'); g.style.background = e.grad; g.style.borderRadius = e.shape === 'ellipse' ? '50%' : radiusOf(e) + 'px'; n.insertBefore(g, n.firstChild); }
    st.filter = e.shadow && (e.fill || e.grad) ? shadowCss(e.shadow) : '';
    if (!isLine(e) && (hasText(e) || e.t === 'text')) n.appendChild(textNode(e, I));
  }
  function shadowCss(s) { const d = typeof s === 'object' ? s : {}; return `drop-shadow(${d.x || 0}px ${d.y != null ? d.y : 4}px ${(d.blur != null ? d.blur : 12) / 2}px rgba(0,0,0,${d.op != null ? d.op : 0.35}))`; }
  function place(n, e) {
    const y = isLine(e) ? (e.y || 0) + (e.h || 0) / 2 : (e.y || 0);
    n.style.transform = `translate(${e.x || 0}px, ${y}px)` + (e.rot ? ` rotate(${e.rot}deg)` : '');
    n.style.transformOrigin = isLine(e) ? `${(e.w || 0) / 2}px 0px` : '50% 50%';
  }
  function tableNode(e, I) {
    const t = h('table', 'st-table');
    const cols = e.cols || [], rows = e.rows || [], sx = (e.w || 1) / (cols.reduce((a, b) => a + b, 0) || 1), sy = (e.h || 1) / (rows.reduce((a, b) => a + b, 0) || 1);
    needFont(e.font, I);
    t.style.fontFamily = `"${e.font || 'Arial'}", Arial, sans-serif`;
    rows.forEach((rh, ri) => {
      const tr = document.createElement('tr');
      tr.style.height = rh * sy + 'px';
      cols.forEach((cw, ci) => {
        const c = ((e.cells || [])[ri] || [])[ci] || {};
        if (c.skip) return;
        const td = document.createElement('td');
        td.dataset.r = ri; td.dataset.c = ci;
        if (c.span) td.colSpan = c.span;
        if (c.rspan) td.rowSpan = c.rspan;
        td.style.width = cw * sx + 'px';
        td.style.background = c.fill || '';
        td.style.color = c.color || e.color || '#111';
        td.style.fontSize = (c.size || e.size || 12) + 'px';
        td.style.fontWeight = c.b ? '700' : '400';
        td.style.textAlign = c.align || e.align || 'left';
        td.style.border = `${e.sw != null ? e.sw : 0.75}px solid ${e.stroke || '#9a9a9a'}`;
        td.textContent = c.text || '';
        tr.appendChild(td);
      });
      t.appendChild(tr);
    });
    return t;
  }

  /* ---------------------------------------------------------------- geometry */
  function rotPt(x, y, cx, cy, deg) { const a = deg * Math.PI / 180, c = Math.cos(a), s = Math.sin(a); return [cx + (x - cx) * c - (y - cy) * s, cy + (x - cx) * s + (y - cy) * c]; }
  function boxOf(e) {
    const hh = isLine(e) ? 0 : (e.h || 0), y = isLine(e) ? (e.y || 0) + (e.h || 0) / 2 : (e.y || 0);
    if (!e.rot) return [e.x || 0, y, (e.x || 0) + (e.w || 0), y + hh];
    const cx = (e.x || 0) + (e.w || 0) / 2, cy = y + hh / 2;
    const pts = [[e.x, y], [e.x + e.w, y], [e.x + e.w, y + hh], [e.x, y + hh]].map(([px, py]) => rotPt(px, py, cx, cy, e.rot));
    return [Math.min(...pts.map((p) => p[0])), Math.min(...pts.map((p) => p[1])), Math.max(...pts.map((p) => p[0])), Math.max(...pts.map((p) => p[1]))];
  }
  function unionBox(els) {
    let b = null;
    for (const e of els) { const x = boxOf(e); b = b ? [Math.min(b[0], x[0]), Math.min(b[1], x[1]), Math.max(b[2], x[2]), Math.max(b[3], x[3])] : x; }
    return b || [0, 0, 0, 0];
  }

  /* ---------------------------------------------------------------- the instance */
  class Studio {
    constructor(cx, H, opts) {
      this.cx = cx; this.H = H; this.opts = opts || {};
      this.path = cx.src.path; this.alive = true;
      this.sel = new Set(); this.layers = {}; this.nodes = new Map();
      this.zoom = 1; this.panX = 0; this.panY = 0; this.tool = 'select';
      this.userZoomed = false; this._overscrollY = 0; this._overscrollAt = 0; this._pageFlipUntil = 0; this._flipping = false;
      this.editing = null; this.rev = 0; this.pageId = null; this.clip = null;
      this.queue = Promise.resolve();
      this.root = h('div', 'st');
      this.root.tabIndex = -1;
      cx.root.appendChild(this.root);
      this.view = h('div', 'st-view');
      this.view.tabIndex = 0;
      this.world = h('div', 'st-world');
      this.pageEl = h('div', 'st-page');
      this.ov = h('div', 'st-ov');
      this.sbX = h('div', 'st-sb st-sb-x', '<div class="st-sb-thumb"></div>');
      this.sbY = h('div', 'st-sb st-sb-y', '<div class="st-sb-thumb"></div>');
      this.sbX.hidden = true;
      this.sbY.hidden = true;
      this.sbXThumb = this.sbX.firstElementChild;
      this.sbYThumb = this.sbY.firstElementChild;
      this.world.appendChild(this.pageEl);
      this.view.append(this.world, this.ov, this.sbX, this.sbY);
      this.loading = h('div', 'st-loading', '<span class="st-eye"></span><span>Opening…</span>');
      this.root.appendChild(this.loading);
    }
    get chat() { return window.KCH.S?.chat || null; }
    get page() { return this.scene ? (this.scene.pages.find((p) => p.id === this.pageId) || this.scene.pages[0]) : null; }
    get els() { return (this.page && this.page.els) || []; }
    el(id) { return this.els.find((e) => e.id === id); }
    selected() { return this.els.filter((e) => this.sel.has(e.id)); }

    async open() {
      const t0 = performance.now();
      const r = await api('/api/studio/open?path=' + encodeURIComponent(this.path) + (this.chat ? '&chat=' + encodeURIComponent(this.chat) : ''));
      if (!this.alive) return;
      Object.assign(this, { doc: r.doc, kind: r.kind, rev: r.rev, scene: r.scene, saved: r.saved, autosave: r.autosave, user: r.user, undoN: r.undo, redoN: r.redo, log: r.log || [] });
      this.pageId = (r.sel && r.sel.page && r.scene.pages.some((p) => p.id === r.sel.page)) ? r.sel.page : r.scene.pages[0].id;
      this.loading.remove();
      if (!this.root.isConnected) return;
      window.KCS._ui.build(this);
      this.wire();
      await this.showPage(this.pageId, true);
      this.openMs = Math.round(performance.now() - t0);
      this.status();
      if (r.disk_changed) window.KCS._ui.diskChanged(this);
    }

    /* ---- pages */
    panBounds(pg = this.page, z = this.zoom) {
      const r = this.view ? this.view.getBoundingClientRect() : null;
      if (!pg || !r || r.width < 20 || r.height < 20) return null;
      const pad = 24, pw = pg.w * z, ph = pg.h * z;
      const minX = pw + pad * 2 > r.width ? r.width - pw - pad : (r.width - pw) / 2;
      const maxX = pw + pad * 2 > r.width ? pad : (r.width - pw) / 2;
      const minY = ph + pad * 2 > r.height ? r.height - ph - pad : (r.height - ph) / 2;
      const maxY = ph + pad * 2 > r.height ? pad : (r.height - ph) / 2;
      return { minX, maxX, minY, maxY, vw: r.width, vh: r.height, pw, ph, pad };
    }
    async stepPage(delta, opts = {}) {
      if (!this.scene || !this.scene.pages || this.scene.pages.length < 2 || this._flipping) return false;
      const idx = this.scene.pages.findIndex((p) => p.id === this.pageId);
      const next = this.scene.pages[idx + delta];
      if (!next) return false;
      this._flipping = true;
      try {
        await this.showPage(next.id, false, { align: opts.align || (delta < 0 ? 'bottom' : 'top') });
        return true;
      } finally {
        this._flipping = false;
        this._pageFlipUntil = Math.max(this._pageFlipUntil, performance.now() + 260);
      }
    }
    async showPage(id, fit, opts = {}) {
      const prevPanX = this.panX;
      this._overscrollY = 0;
      this.pageId = id;
      let pg = this.page;
      if (pg.lazy) {
        const r = await api(`/api/studio/page?doc=${this.doc}&page=${encodeURIComponent(id)}`);
        const k = this.scene.pages.findIndex((p) => p.id === id);
        this.scene.pages[k] = r.page; pg = r.page;
      }
      this.sel.clear();
      this.renderPage();
      if (!this.fitted || !this.userZoomed) {
        this.fit();
      } else {
        const b = this.panBounds(pg, this.zoom);
        if (b) {
          const nextX = (b.pw + b.pad * 2 > b.vw) ? clamp(prevPanX, b.minX, b.maxX) : (b.vw - b.pw) / 2;
          const nextY = opts.align === 'bottom' ? b.minY : b.maxY;
          this.setView(this.zoom, nextX, nextY);
        } else {
          this.fit();
        }
      }
      this.overlay();
      window.KCS._ui.pageChanged(this);
      this.sendSel();
      if (this.kind === 'pdf' && pg.src) {
        const need = Math.max(pg.w, pg.h) * this.zoom * (window.devicePixelRatio || 1);
        const initPx = need > 1875 ? Math.min(7000, need > 3800 ? 7000 : 3800) : 1500;
        this.loadLayers(pg, initPx);
      }
    }
    async loadLayers(pg, px) {
      const i = pg.src.i, have = this.layers[i];
      if (have && have.px >= px) return;
      try {
        const r = await api(`/api/studio/layers?doc=${this.doc}&page=${encodeURIComponent(pg.id)}&px=${px}`);
        if (!this.alive || !r.layers) return;
        clearTimeout(this._ghostT);
        r.layers.px = px;
        const lv = r.layers.v || '';
        const urls = [r.layers.rest, r.layers.text, r.layers.images, ...Object.values(r.layers.sprites || {})].filter(Boolean).map((f) => fileUrl(this, r.layers.dir + '/' + f, lv));
        await Promise.all(urls.map((u) => new Promise((ok) => {
          const im = new Image();
          im.onload = () => { if (im.decode) im.decode().then(ok, ok); else ok(); };
          im.onerror = ok;
          im.src = u;
        })));   // swap in only once decoded: no flash
        if (!this.alive) return;
        this.layers[i] = r.layers;
        if (this.page === pg) {
          for (const e of pg.els) {
            if (isRaw(e)) {
              const n = this.nodes.get(e.id);
              if (n) fill(n, e, this);
            }
          }
          this.pageEl.style.backgroundImage = r.layers.rest ? `url("${fileUrl(this, r.layers.dir + '/' + r.layers.rest, lv)}")` : (pg.bggrad || (pg.bgimg ? `url("${fileUrl(this, 'assets/' + pg.bgimg)}")` : ''));
          this.pageEl.classList.remove('st-ghost');
        }
      } catch (err) { console.warn('studio layers', err); }
    }
    renderPage() {
      const pg = this.page, P = this.pageEl;
      clearTimeout(this._ghostT);
      P.textContent = '';
      this.nodes.clear();
      P.style.width = pg.w + 'px'; P.style.height = pg.h + 'px';
      P.style.backgroundColor = pg.bg || '#ffffff';
      P.style.backgroundImage = pg.bggrad || (pg.bgimg ? `url("${fileUrl(this, 'assets/' + pg.bgimg)}")` : '');
      P.style.backgroundSize = '100% 100%';
      const needs = this.kind === 'pdf' && pg.src && !this.layers[pg.src.i];
      P.classList.toggle('st-ghost', !!needs);
      if (needs) {
        // Delay lightweight ghost preview slightly so cached layers swap in directly without contending on the worker lock.
        const ghostUrl = `url("/api/studio/thumb?doc=${this.doc}&page=${encodeURIComponent(pg.id)}&px=480&r=${this.rev}")`;
        this._ghostT = setTimeout(() => {
          if (this.alive && this.page === pg && !this.layers[pg.src.i]) {
            P.style.backgroundImage = ghostUrl;
          }
        }, 160);
      } else if (this.kind === 'pdf' && pg.src && this.layers[pg.src.i] && this.layers[pg.src.i].rest) {
        P.style.backgroundImage = `url("${fileUrl(this, this.layers[pg.src.i].dir + '/' + this.layers[pg.src.i].rest, this.layers[pg.src.i].v)}")`;
      }
      const frag = document.createDocumentFragment();
      for (const e of pg.els || []) { const n = elNode(e, this); this.nodes.set(e.id, n); frag.appendChild(n); }
      P.appendChild(frag);
    }
    refresh(id) { const e = this.el(id), n = this.nodes.get(id); if (e && n && id !== this.editing) fill(n, e, this); }
    refit() {                                          // fonts arrived: boxes that grow with their text may need a new height
      if (!this.page) return;
      for (const e of this.els) if ((e.t === 'text' || hasText(e)) && !isRaw(e) && e.id !== this.editing) this.refresh(e.id);
      this.overlay();
    }
    reorderDom() { for (const e of this.els) { const n = this.nodes.get(e.id); if (n) this.pageEl.appendChild(n); } }

    /* ---- view */
    setView(z, px, py) {
      this.zoom = clamp(z, 0.02, 24); this.panX = px; this.panY = py;
      this.world.style.transform = `translate(${this.panX}px, ${this.panY}px) scale(${this.zoom})`;
      this.overlay();
      this.syncScrollbars();
      window.KCS._ui.zoomChanged(this);
      const pg = this.page;
      if (pg && this.kind === 'pdf' && pg.src) {
        const need = Math.max(pg.w, pg.h) * this.zoom * (window.devicePixelRatio || 1);
        const have = (this.layers[pg.src.i] || {}).px || 0;
        clearTimeout(this._hi);
        if (have && need > have * 1.25 && have < 7000) this._hi = setTimeout(() => this.loadLayers(pg, Math.min(7000, need > 3800 ? 7000 : 3800)), 350);
      }
    }
    scrollAxis(axis) {
      const pg = this.page, V = this.view;
      if (!pg || !V) return null;
      const vw = V.clientWidth, vh = V.clientHeight;
      if (vw < 20 || vh < 20) return null;
      const isX = axis === 'x';
      const viewLen = isX ? vw : vh;
      const pageLen = (isX ? pg.w : pg.h) * this.zoom;
      const pan = isX ? this.panX : this.panY;
      const pad = 24;
      const baseMin = -pad;
      const baseMax = pageLen + pad;
      const curMin = -pan;
      const curMax = viewLen - pan;
      const contentMin = Math.min(baseMin, curMin);
      const contentMax = Math.max(baseMax, curMax);
      const contentSpan = contentMax - contentMin;
      const scrollRange = contentSpan - viewLen;
      const overflow = pageLen + pad * 2 > viewLen + 1 || pan < -1 || pan + pageLen > viewLen + 1;
      if (!overflow || scrollRange <= 1) return null;
      return { viewLen, contentMin, contentSpan, scrollRange, pos: curMin - contentMin };
    }
    syncScrollbars() {
      if (!this.sbX || !this.sbY) return;
      const ax = this.scrollAxis('x'), ay = this.scrollAxis('y');
      this.sbX.hidden = !ax;
      this.sbY.hidden = !ay;
      this.view.classList.toggle('sb-both', Boolean(ax && ay));
      const paint = (bar, thumb, info, isX) => {
        if (!info) return;
        const trackLen = isX ? bar.clientWidth : bar.clientHeight;
        if (trackLen < 16) return;
        const thumbLen = clamp(Math.round(trackLen * (info.viewLen / info.contentSpan)), 28, trackLen);
        const maxOffset = Math.max(0, trackLen - thumbLen);
        const frac = clamp(info.pos / info.scrollRange, 0, 1);
        const offset = Math.round(frac * maxOffset);
        if (isX) {
          thumb.style.width = thumbLen + 'px';
          thumb.style.transform = `translateX(${offset}px)`;
        } else {
          thumb.style.height = thumbLen + 'px';
          thumb.style.transform = `translateY(${offset}px)`;
        }
      };
      paint(this.sbX, this.sbXThumb, ax, true);
      paint(this.sbY, this.sbYThumb, ay, false);
    }
    wireScrollbar(bar, thumb, axis) {
      const isX = axis === 'x';
      bar.addEventListener('pointerdown', (ev) => {
        if (ev.button !== 0) return;
        ev.preventDefault();
        ev.stopPropagation();
        const info = this.scrollAxis(axis);
        if (!info) return;
        const rect = bar.getBoundingClientRect();
        const trackLen = isX ? rect.width : rect.height;
        const thumbLen = clamp(Math.round(trackLen * (info.viewLen / info.contentSpan)), 28, trackLen);
        const maxOffset = Math.max(1, trackLen - thumbLen);
        const clickCoord = (isX ? ev.clientX - rect.left : ev.clientY - rect.top);
        const setFromOffset = (off) => {
          const frac = clamp(off / maxOffset, 0, 1);
          const nextPan = -(info.contentMin + frac * info.scrollRange);
          this.userZoomed = true;
          if (isX) this.setView(this.zoom, nextPan, this.panY);
          else this.setView(this.zoom, this.panX, nextPan);
        };
        let grabOffset;
        if (ev.target === thumb) {
          const curFrac = clamp(info.pos / info.scrollRange, 0, 1);
          grabOffset = clickCoord - curFrac * maxOffset;
        } else {
          grabOffset = thumbLen / 2;
          setFromOffset(clickCoord - grabOffset);
        }
        bar.classList.add('dragging');
        try { bar.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
        const onMove = (e2) => {
          const coord = isX ? e2.clientX - rect.left : e2.clientY - rect.top;
          setFromOffset(coord - grabOffset);
        };
        const onUp = () => {
          bar.removeEventListener('pointermove', onMove);
          bar.removeEventListener('pointerup', onUp);
          bar.removeEventListener('pointercancel', onUp);
          bar.classList.remove('dragging');
          try { bar.releasePointerCapture(ev.pointerId); } catch { /* ignore */ }
        };
        bar.addEventListener('pointermove', onMove);
        bar.addEventListener('pointerup', onUp);
        bar.addEventListener('pointercancel', onUp);
      });
    }
    fit() {
      const pg = this.page, r = this.view.getBoundingClientRect();
      if (!pg || r.width < 20) return;
      const z = Math.min((r.width - 48) / pg.w, (r.height - 48) / pg.h);
      this.fitted = true;
      this.setView(z, (r.width - pg.w * z) / 2, (r.height - pg.h * z) / 2);
    }
    zoomAt(factor, cx, cy) {
      const r = this.view.getBoundingClientRect();
      const x = cx == null ? r.width / 2 : cx - r.left, y = cy == null ? r.height / 2 : cy - r.top;
      const z = clamp(this.zoom * factor, 0.02, 24), k = z / this.zoom;
      this.setView(z, x - (x - this.panX) * k, y - (y - this.panY) * k);
    }
    toWorld(cx, cy) { const r = this.view.getBoundingClientRect(); return [(cx - r.left - this.panX) / this.zoom, (cy - r.top - this.panY) / this.zoom]; }
    toScreen(x, y) { return [x * this.zoom + this.panX, y * this.zoom + this.panY]; }

    /* ---- selection */
    select(ids, add) {
      if (!add) this.sel.clear();
      for (const id of ids) {
        const e = this.el(id);
        if (!e || e.layer === 'master') continue;
        const group = e.group && !this.inGroup ? this.els.filter((x) => x.group === e.group).map((x) => x.id) : [id];
        if (add && this.sel.has(id)) group.forEach((g) => this.sel.delete(g)); else group.forEach((g) => this.sel.add(g));
      }
      for (const [id, n] of this.nodes) n.classList.toggle('sel', this.sel.has(id));
      this.overlay();
      window.KCS._ui.selChanged(this);
      this.sendSel();
    }
    sendSel() {
      clearTimeout(this._selT);
      this._selT = setTimeout(() => { if (this.alive) api('/api/studio/select', { doc: this.doc, page: this.pageId, ids: [...this.sel], chat: this.chat }).catch(() => {}); }, 220);
    }
    overlay() {
      const ov = this.ov;
      ov.querySelectorAll('.st-box, .st-hd').forEach((n) => n.remove());
      const els = this.selected();
      if (!els.length || this.editing) return;
      const one = els.length === 1 ? els[0] : null;
      const b = one ? null : unionBox(els);
      const box = h('div', 'st-box');
      let x, y, w, hh, rot = 0;
      if (one) { x = one.x || 0; y = isLine(one) ? one.y + (one.h || 0) / 2 : one.y || 0; w = one.w || 0; hh = isLine(one) ? 0 : one.h || 0; rot = one.rot || 0; }
      else { x = b[0]; y = b[1]; w = b[2] - b[0]; hh = b[3] - b[1]; }
      const [sx, sy] = this.toScreen(x, y), sw = w * this.zoom, sh = hh * this.zoom;
      box.style.cssText = `left:${sx}px;top:${sy}px;width:${sw}px;height:${sh}px;transform:rotate(${rot}deg);transform-origin:${sw / 2}px ${sh / 2}px`;
      const locked = els.some((e) => e.lock);
      box.classList.toggle('locked', locked);
      if (!locked) {
        const line = one && isLine(one);
        const hs = line ? ['w', 'e'] : ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];
        for (const k of hs) {
          if (!line && k.length === 1 && ((k === 'n' || k === 's') ? sw < 48 : sh < 30)) continue;
          const d = h('div', 'st-hd st-hd-' + k + (line ? ' end' : ''));
          d.dataset.h = k;
          box.appendChild(d);
        }
        if (!line && (sw >= 28 || sh >= 22)) { const rh = h('div', 'st-hd st-hd-rot'); rh.dataset.h = 'rot'; rh.title = 'Rotate (hold Shift for 15° steps)'; box.appendChild(rh); }
      }
      ov.appendChild(box);
    }
    guides(lines, label, at) {
      this.ov.querySelectorAll('.st-guide, .st-tip').forEach((n) => n.remove());
      for (const g of lines || []) {
        const d = h('div', 'st-guide ' + (g.v ? 'v' : 'hz'));
        if (g.v) { const [sx, sy0] = this.toScreen(g.at, g.a), sy1 = this.toScreen(g.at, g.b)[1]; d.style.cssText = `left:${sx}px;top:${sy0}px;height:${sy1 - sy0}px`; }
        else { const [sx0, sy] = this.toScreen(g.a, g.at), sx1 = this.toScreen(g.b, g.at)[0]; d.style.cssText = `left:${sx0}px;top:${sy}px;width:${sx1 - sx0}px`; }
        if (g.gap != null) { const t = h('span', 'st-gap', String(Math.round(g.gap))); d.appendChild(t); }
        this.ov.appendChild(d);
      }
      if (label) { const t = h('div', 'st-tip', esc(label)); t.style.left = at[0] + 14 + 'px'; t.style.top = at[1] + 16 + 'px'; this.ov.appendChild(t); }
    }

    /* ---- edits: to the server, then back through the event stream like everyone else's */
    send(ops, summary) {
      const body = { doc: this.doc, ops, client: CLIENT, who: this.user, chat: this.chat, summary };
      this.queue = this.queue.then(() => api('/api/studio/ops', body)).then((r) => { this.undoN = r.undo; this.redoN = r.redo; window.KCS._ui.histChanged(this); return r; })
        .catch((e) => { toast(e.message || 'That edit did not go through'); this.resync(); return null; });
      return this.queue;
    }
    update(changes, summary) {                      // [[id, {field: value}], ...]: applied here at once, then sent
      const ops = [];
      for (const [id, set] of changes) {
        const e = this.el(id);
        if (!e) continue;
        for (const k in set) { if (set[k] === null || set[k] === undefined) delete e[k]; else e[k] = set[k]; }
        this.refresh(id);
        ops.push({ op: 'update', id, set });
      }
      this.overlay();
      if (ops.length) return this.send(ops, summary);
    }
    async resync() {
      try {
        const r = await api('/api/studio/open?doc=' + this.doc);
        if (!this.alive) return;
        this.editing = null;
        this.scene = r.scene; this.rev = r.rev; this.undoN = r.undo; this.redoN = r.redo;
        if (!this.scene.pages.some((p) => p.id === this.pageId)) this.pageId = this.scene.pages[0].id;
        const keep = [...this.sel];
        this.layers = {};
        await this.showPage(this.pageId);
        this.select(keep.filter((id) => this.el(id)));
        window.KCS._ui.histChanged(this); window.KCS._ui.pagesChanged(this);
      } catch (e) { console.warn('studio resync', e); }
    }
    applyPrims(prims) {
      let structure = false, here = false;
      const arrived = [];
      for (const p of prims) {
        const pg = (id) => this.scene.pages.find((x) => x.id === id);
        if (p[0] === 'set') {
          const P = pg(p[1]); if (!P) continue;
          const e = (P.els || []).find((x) => x.id === p[2]); if (!e) continue;
          for (const f in p[3]) { const v = p[3][f][1]; if (v === null || v === undefined) delete e[f]; else e[f] = v; }
          if (P.id === this.pageId && !(this.drag && this.sel.has(e.id)) && this.editing !== e.id) { this.refresh(e.id); here = true; }
        } else if (p[0] === 'add') {
          const P = pg(p[1]); if (!P) continue;
          if (!(P.els || []).some((x) => x.id === p[3].id)) P.els.splice(Math.min(p[2], P.els.length), 0, deep(p[3]));
          if (P.id === this.pageId) { const n = elNode(P.els.find((x) => x.id === p[3].id), this); this.nodes.set(p[3].id, n); this.reorderDom(); here = true; if (this.pending && this.pending.has(p[3].id)) arrived.push(p[3].id); }
        } else if (p[0] === 'del') {
          const P = pg(p[1]); if (!P) continue;
          P.els = P.els.filter((x) => x.id !== p[3].id);
          if (P.anims) P.anims = P.anims.filter((a) => a.el !== p[3].id);
          if (P.id === this.pageId) { const n = this.nodes.get(p[3].id); if (n) n.remove(); this.nodes.delete(p[3].id); this.sel.delete(p[3].id); here = true; }
        } else if (p[0] === 'order') {
          const P = pg(p[1]); if (!P) continue;
          const by = new Map(P.els.map((x) => [x.id, x]));
          P.els = p[3].filter((i) => by.has(i)).map((i) => by.get(i)).concat(P.els.filter((x) => !p[3].includes(x.id)));
          if (P.id === this.pageId) { this.reorderDom(); here = true; }
        } else if (p[0] === 'anims') { const P = pg(p[1]); if (P) P.anims = deep(p[3]); if (p[1] === this.pageId) window.KCS._ui.animsChanged(this); }
        else if (p[0] === 'padd') { if (!this.scene.pages.some((x) => x.id === p[2].id)) this.scene.pages.splice(Math.min(p[1], this.scene.pages.length), 0, deep(p[2])); structure = true; }
        else if (p[0] === 'pdel') { this.scene.pages = this.scene.pages.filter((x) => x.id !== p[2].id); structure = true; }
        else if (p[0] === 'pset') { const P = pg(p[1]); if (P) { for (const f in p[2]) { const v = p[2][f][1]; if (v === null) delete P[f]; else P[f] = v; } if (P.id === this.pageId) { this.renderPage(); here = true; } } structure = true; }
        else if (p[0] === 'porder') { const by = new Map(this.scene.pages.map((x) => [x.id, x])); this.scene.pages = p[2].filter((i) => by.has(i)).map((i) => by.get(i)).concat(this.scene.pages.filter((x) => !p[2].includes(x.id))); structure = true; }
      }
      if (structure) {
        if (!this.scene.pages.some((x) => x.id === this.pageId)) this.showPage(this.scene.pages[0].id, true);
        window.KCS._ui.pagesChanged(this);
      }
      if (arrived.length) {                              // what this canvas just added: it becomes the selection
        for (const id of arrived) this.pending.delete(id);
        this.select([...this.sel, ...arrived], false);
        if (this.pendingEdit && arrived.length === 1) { this.pendingEdit = false; this.editText(arrived[0]); }
        return;
      }
      if (here) { this.overlay(); window.KCS._ui.selChanged(this); }
    }
    onEvent(ev) {
      if (ev.type === 'studio_saved') { this.saved = !ev.dirty; this.saveError = ev.error || null; if (ev.disk_changed) window.KCS._ui.diskChanged(this); this.status(ev.ms); this.cx.setDirty(false); return; }
      if (ev.reload || ev.rev > this.rev + 1) { this.resync(); if (ev.reload) window.KCS._ui.note(this, 'The file changed on disk and was read again.'); return; }
      if (ev.rev <= this.rev) return;
      this.rev = ev.rev;
      this.applyPrims(ev.prims || []);
      if (ev.undo != null) { this.undoN = ev.undo; this.redoN = ev.redo; window.KCS._ui.histChanged(this); }
      this.saved = false;
      this.status();
      window.KCS._ui.thumbsSoon(this);
      if (ev.who !== this.user) {                        // someone else's edit (an agent's): show what moved, offer undo
        for (const id of ev.ids || []) { const n = this.nodes.get(id); if (n) { n.classList.remove('flash'); void n.offsetWidth; n.classList.add('flash'); } }
        window.KCS._ui.note(this, `${ev.who === 'ai' ? 'AI' : ev.who}: ${ev.summary || 'edited'}`, true);
      }
    }
    status(ms) { window.KCS._ui.status(this, ms); }
    undo(redo) { api('/api/studio/' + (redo ? 'redo' : 'undo'), { doc: this.doc, who: this.user }).then((r) => { if (!r.ok) toast(redo ? 'Nothing to redo' : 'Nothing to undo', 900); }).catch((e) => toast(e.message)); }

    /* ---- common actions */
    del() { const ids = this.selected().filter((e) => !e.lock).map((e) => e.id); if (ids.length) { this.select([]); this.send([{ op: 'delete', ids }]); } }
    async add(elm, opts = {}) {
      const pg = this.page;
      if (elm.x == null) { const [cx, cy] = this.toWorld(...(() => { const r = this.view.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()); elm.x = r2(clamp(cx - (elm.w || 0) / 2, 0, Math.max(0, pg.w - (elm.w || 0)))); elm.y = r2(clamp(cy - (elm.h || 0) / 2, 0, Math.max(0, pg.h - (elm.h || 0)))); }
      const id = this.newId(elm.name || plainOf(elm).slice(0, 40) || (elm.t === 'text' ? 'text' : elm.t === 'image' ? 'img' : elm.t === 'table' ? 'table' : elm.shape || 'shape'));
      this.expect([id], opts.edit);
      await this.send([{ op: 'add', page: pg.id, el: elm, id }]);
      return id;
    }
    /* New objects get their id here, so the moment they arrive (with everyone else's edits, on the event stream) they
       are the selection; until then nothing is selected, so a quick Delete can never hit what was selected before. */
    newId(base) {
      const taken = new Set();
      for (const p of this.scene.pages) { taken.add(p.id); for (const e of p.els || []) taken.add(e.id); }
      for (const i of this.pending || []) taken.add(i);
      const prefix = this.kind === 'pptx' || this.scene.pages[0].id !== this.pageId ? this.pageId : 'el';
      let stem = String(base).toLowerCase().match(/[a-z0-9]+/g) || ['el'];
      stem = stem.slice(0, 3).join('_').slice(0, 22).replace(/_+$/, '') || 'el';
      let id = `${prefix}_${stem}`, k = 1;
      while (taken.has(id)) id = `${prefix}_${stem}${++k}`;
      return id;
    }
    expect(ids, edit) {
      this.pending = new Set(ids); this.pendingEdit = !!edit;
      this.select([]);
    }
    unit() { const pg = this.page; return Math.max(pg.w, pg.h) / 1000; }          // a "screen pixel" for this page's default sizes
    copy() { this.clip = { els: deep(this.selected()), page: this.pageId, n: 0 }; }
    paste() {
      if (!this.clip || !this.clip.els.length) return false;
      this.clip.n++;
      const d = this.unit() * 14 * this.clip.n;
      const ids = [];
      this.pending = new Set();
      const ops = this.clip.els.map((e) => { const c = deep(e); delete c.id; delete c.lock; if (this.kind === 'pptx') delete c.src; c.x = r2((c.x || 0) + d); c.y = r2((c.y || 0) + d); const id = this.newId(e.id.replace(/^[a-z]+\d*_/, '').replace(/\d+$/, '')); ids.push(id); this.pending.add(id); return { op: 'add', page: this.pageId, el: c, id }; });
      this.expect(ids);
      this.send(ops, 'pasted');
      return true;
    }
    nudge(dx, dy) { const ch = this.selected().filter((e) => !e.lock).map((e) => [e.id, { x: r2((e.x || 0) + dx), y: r2((e.y || 0) + dy) }]); if (ch.length) this.update(ch); }
    order(to) { const ids = this.selected().map((e) => e.id); if (ids.length) this.send(ids.map((id) => ({ op: 'reorder', id, to }))); }
    style(set) {                                       // on the selection (or on the words selected while typing)
      if (this.editing && window.KCS._ui.styleRange(this, set)) { this._editStyled = true; return; }
      set = { ...set };
      for (const k of ['b', 'i', 'u']) if (set[k] === 'toggle') set[k] = this.selected().every((e) => e[k]) ? null : true;
      const ch = [];
      for (const e of this.selected()) {
        if (e.lock) continue;
        const s = {};
        for (const k in set) {
          if (TEXT_KEYS.includes(k) && !(e.t === 'text' || e.t === 'shape' || e.t === 'table')) continue;
          if (['fill', 'radius'].includes(k) && (isLine(e) || e.t === 'region')) continue;
          s[k] = set[k];
        }
        if (['b', 'i', 'u', 'color', 'size', 'font'].some((k) => k in s) && e.paras) {                // the whole box takes the look: runs stop overriding it
          const keys = ['b', 'i', 'u', 'color', 'size', 'font'].filter((k) => k in s);
          const paras = deep(parasOf(e));
          let hit = false;
          for (const p of paras) for (const r of p.r) for (const k of keys) if (k in r) { delete r[k]; hit = true; }
          if (hit) s.paras = paras;
        }
        if (Object.keys(s).length) {
          if (e.t === 'text' && !isRaw(e) && ['size', 'font', 'lh', 'ls', 'b', 'paras', 'pad'].some((k) => k in s) && e.auto !== 'none') { Object.assign(e, s); this.refresh(e.id); const mh = this.measure(e.id); if (mh) s.h = mh; }
          ch.push([e.id, s]);
        }
      }
      if (ch.length) this.update(ch);
    }
    measure(id) {                                      // the height a text box's words need at its width
      const n = this.nodes.get(id), t = n && n.querySelector('.st-text');
      if (!t) return 0;
      const old = [n.style.height, t.style.position, t.style.inset, t.style.height, t.style.minHeight];
      n.style.height = 'auto';
      t.style.position = 'relative';
      t.style.inset = 'auto';
      t.style.height = 'auto';
      t.style.minHeight = '0';
      const hh = r2(t.getBoundingClientRect().height / this.zoom);
      n.style.height = old[0];
      t.style.position = old[1];
      t.style.inset = old[2];
      t.style.height = old[3];
      t.style.minHeight = old[4];
      return hh;
    }

    /* ---- typing in a box */
    editText(id) {
      const e = this.el(id);
      if (!e || e.lock || !(e.t === 'text' || (e.t === 'shape' && !isLine(e)))) return;
      const wasRaw = isRaw(e);
      this._editOrig = { wasRaw, reflow: e.reflow, auto: e.auto, w: e.w, h: e.h };
      this._editStyled = false;
      if (wasRaw) {                                     // preview as editable DOM text without mutating the PDF until something actually changes
        e.reflow = true; e.auto = 'height';
        this.refresh(id);
      }
      const n = this.nodes.get(id);
      let box = n.querySelector('.st-text');
      if (!box) { box = textNode(e, this); n.appendChild(box); }
      this.editing = id;
      this.before = JSON.stringify(parasOf(e));
      n.classList.add('editing');
      if (wasRaw) n.classList.add('from-raw');
      box.contentEditable = 'true';
      box.spellcheck = false;
      box.focus();
      const sel = window.getSelection(), rg = document.createRange();
      rg.selectNodeContents(box); sel.removeAllRanges(); sel.addRange(rg);
      this.overlay();
      box.addEventListener('input', this._grow = () => { if (e.t === 'text' && e.auto !== 'none') { n.style.height = 'auto'; } });
      box.addEventListener('keydown', this._ek = (ev) => {
        ev.stopPropagation();
        if (ev.key === 'Escape') { ev.preventDefault(); this.endEdit(); }
        if ((ev.ctrlKey || ev.metaKey) && 'biu'.includes(ev.key.toLowerCase())) { ev.preventDefault(); this.style({ [ev.key.toLowerCase()]: 'toggle' }); }
      });
      window.KCS._ui.selChanged(this);
    }
    endEdit() {
      const id = this.editing;
      if (!id) return;
      const e = this.el(id), n = this.nodes.get(id);
      const orig = this._editOrig;
      const styled = !!this._editStyled;
      this.editing = null;
      this._editOrig = null;
      this._editStyled = false;
      if (!e || !n) return;
      const box = n.querySelector('.st-text');
      box.removeEventListener('input', this._grow); box.removeEventListener('keydown', this._ek);
      const paras = readText(box, e);
      box.contentEditable = 'false';
      n.classList.remove('editing', 'from-raw');
      const changed = JSON.stringify(paras) !== this.before || styled;
      if (!changed) {
        if (orig && orig.wasRaw) {
          delete e.reflow;
          if (orig.auto === undefined) delete e.auto; else e.auto = orig.auto;
          e.w = orig.w; e.h = orig.h;
          this.refresh(id);
        }
        this.overlay();
        window.KCS._ui.selChanged(this);
        this.view.focus({ preventScroll: true });
        return;
      }
      if (!paras.length && e.t === 'text' && !e.fill && !e.stroke) { this.sel.delete(id); this.send([{ op: 'delete', ids: [id] }]); this.overlay(); return; }
      const set = {};
      if (orig && orig.wasRaw) {
        e.w = r2(orig.w * 1.02 + 2);
        set.reflow = true;
        set.auto = 'height';
        set.w = e.w;
      }
      set.paras = paras;
      e.paras = paras;
      delete e.text;
      this.refresh(id);
      if (e.t === 'text' && e.auto !== 'none') {
        const mh = this.measure(id);
        if (mh && Math.abs(mh - e.h) > 0.5) set.h = mh;
      }
      this.update([[id, set]]);
      this.overlay();
      window.KCS._ui.selChanged(this);
      this.view.focus({ preventScroll: true });
    }

    /* ---- pointer: select, move, resize, rotate, pan, marquee, draw */
    wire() {
      const V = this.view;
      this.wireScrollbar(this.sbX, this.sbXThumb, 'x');
      this.wireScrollbar(this.sbY, this.sbYThumb, 'y');
      const OVERSCROLL_THRESHOLD = 180;
      const OVERSCROLL_RESET_MS = 450;
      const PAGE_FLIP_COOLDOWN_MS = 320;
      V.addEventListener('wheel', (ev) => {
        ev.preventDefault();
        if (ev.ctrlKey || ev.metaKey) {
          this.userZoomed = true;
          this._overscrollY = 0;
          this.zoomAt(Math.exp(-ev.deltaY * (ev.deltaMode ? 0.05 : 0.0022)), ev.clientX, ev.clientY);
          return;
        }
        const scale = ev.deltaMode === 1 ? 18 : ev.deltaMode === 2 ? Math.max(V.clientHeight * 0.85, 240) : 1;
        const rawX = ev.deltaX * scale;
        const rawY = ev.deltaY * scale;
        const dx = ev.shiftKey ? (rawY || rawX) : rawX;
        const dy = ev.shiftKey ? 0 : rawY;
        const b = this.panBounds();
        if (!b) {
          this.setView(this.zoom, this.panX - dx, this.panY - dy);
          return;
        }
        const now = performance.now();
        if (now < this._pageFlipUntil) return;
        const pages = (this.scene && this.scene.pages) || [];
        const idx = pages.findIndex((p) => p.id === this.pageId);
        const hasNext = idx >= 0 && idx < pages.length - 1;
        const hasPrev = idx > 0;
        const nextX = dx ? clamp(this.panX - dx, b.minX, b.maxX) : this.panX;
        const verticalIntent = dy !== 0 && Math.abs(dy) >= Math.abs(dx);

        if (verticalIntent) {
          if (now - this._overscrollAt > OVERSCROLL_RESET_MS) this._overscrollY = 0;
          if (dy > 0) {
            if (this.panY > b.minY + 1) {
              this._overscrollY = 0;
              this.setView(this.zoom, nextX, Math.max(b.minY, this.panY - dy));
              return;
            }
            if (hasNext) {
              if (this._overscrollY < 0) this._overscrollY = 0;
              this._overscrollY += dy;
              this._overscrollAt = now;
              if (this._overscrollY >= OVERSCROLL_THRESHOLD) {
                this._overscrollY = 0;
                this._pageFlipUntil = now + PAGE_FLIP_COOLDOWN_MS;
                this.stepPage(1, { align: 'top' });
                return;
              }
            }
            this.setView(this.zoom, nextX, b.minY);
            return;
          }
          if (this.panY < b.maxY - 1) {
            this._overscrollY = 0;
            this.setView(this.zoom, nextX, Math.min(b.maxY, this.panY - dy));
            return;
          }
          if (hasPrev) {
            if (this._overscrollY > 0) this._overscrollY = 0;
            this._overscrollY += dy;
            this._overscrollAt = now;
            if (this._overscrollY <= -OVERSCROLL_THRESHOLD) {
              this._overscrollY = 0;
              this._pageFlipUntil = now + PAGE_FLIP_COOLDOWN_MS;
              this.stepPage(-1, { align: 'bottom' });
              return;
            }
          }
          this.setView(this.zoom, nextX, b.maxY);
          return;
        }
        this._overscrollY = 0;
        this.setView(this.zoom, nextX, clamp(this.panY - dy, b.minY, b.maxY));
      }, { passive: false });
      V.addEventListener('pointerdown', (ev) => this.down(ev));
      V.addEventListener('dblclick', (ev) => {
        if (this.tool === 'hand' || ev.target.closest('.st-sb')) return;
        const under = document.elementFromPoint(ev.clientX, ev.clientY);      // (the pointer was captured by the canvas for the drag: the event's own target is the canvas)
        const n = (under && under.closest('.st-el')) || ev.target.closest('.st-el');
        if (!n || this.editing) return;
        const e = this.el(n.dataset.id);
        if (!e || e.layer === 'master') return;
        if (e.group && !this.inGroup) { this.inGroup = true; this.select([e.id]); this.inGroup = false; return; }
        if (e.t === 'table') { window.KCS._ui.editCell(this, e, (under || ev.target).closest('td')); return; }
        this.select([e.id]); this.editText(e.id);
      });
      V.addEventListener('keydown', (ev) => this.key(ev));
      V.addEventListener('keyup', (ev) => { if (ev.code === 'Space') { this.space = false; if (this.tool !== 'hand') V.classList.remove('grab'); } });
      V.addEventListener('dragover', (ev) => { if ([...ev.dataTransfer.types].includes('Files')) { ev.preventDefault(); ev.stopPropagation(); } });
      V.addEventListener('drop', (ev) => { const files = [...ev.dataTransfer.files].filter((f) => /^image\//.test(f.type)); if (files.length) { ev.preventDefault(); ev.stopPropagation(); window.KCS._ui.addImages(this, files, this.toWorld(ev.clientX, ev.clientY)); } });
      V.addEventListener('paste', (ev) => {
        if (this.editing) return;
        const files = [...(ev.clipboardData?.files || [])].filter((f) => /^image\//.test(f.type));
        if (files.length) { ev.preventDefault(); window.KCS._ui.addImages(this, files); } else if (this.paste()) ev.preventDefault();
      });
      this.ro = new ResizeObserver(() => {
        if (!this.fitted) { this.fit(); }
        else if (this.autoFit !== false && !this.userZoomed) { this.fit(); }
        else { this.overlay(); this.syncScrollbars(); }
      });
      this.ro.observe(V);
    }
    key(ev) {
      if (this.editing) return;
      const k = ev.key, mod = ev.ctrlKey || ev.metaKey, big = ev.shiftKey ? 10 : 1, u = this.unit();
      const done = () => { ev.preventDefault(); ev.stopPropagation(); };
      if (ev.code === 'Space' && !this.space) { this.space = true; this.view.classList.add('grab'); return done(); }
      if (k === 'Delete' || k === 'Backspace') { this.del(); return done(); }
      if (k === 'Escape') {
        if (this.tool !== 'select') window.KCS._ui.setTool(this, 'select');
        else if (this.sel.size) this.select([]);
        else if (document.body.classList.contains('st-full')) window.KCS._ui.setFull?.(this, false);
        return done();
      }
      if (k.startsWith('Arrow')) { this.nudge((k === 'ArrowLeft' ? -1 : k === 'ArrowRight' ? 1 : 0) * big * u, (k === 'ArrowUp' ? -1 : k === 'ArrowDown' ? 1 : 0) * big * u); return done(); }
      if (mod && k.toLowerCase() === 'z') { this.undo(ev.shiftKey); return done(); }
      if (mod && k.toLowerCase() === 'y') { this.undo(true); return done(); }
      if (mod && k.toLowerCase() === 'a') { this.select(this.els.filter((e) => e.layer !== 'master' && !e.lock && !e.hide).map((e) => e.id)); return done(); }
      if (mod && k.toLowerCase() === 'c') { this.copy(); return done(); }
      if (mod && k.toLowerCase() === 'x') { this.copy(); this.del(); return done(); }
      if (mod && k.toLowerCase() === 'd') { this.copy(); this.paste(); return done(); }
      if (mod && k.toLowerCase() === 'g') { const ids = [...this.sel]; if (ids.length) this.send([{ op: ev.shiftKey ? 'ungroup' : 'group', ids }]); return done(); }
      if (mod && k === ']') { this.order(ev.shiftKey ? 'front' : 'forward'); return done(); }
      if (mod && k === '[') { this.order(ev.shiftKey ? 'back' : 'backward'); return done(); }
      if (mod && k.toLowerCase() === 's') { api('/api/studio/save', { doc: this.doc, force: true }).catch((e) => toast(e.message)); return done(); }
      if (mod && (k === '0')) { this.userZoomed = false; this.fit(); return done(); }
      if (mod && (k === '=' || k === '+')) { this.userZoomed = true; this.zoomAt(1.25); return done(); }
      if (mod && k === '-') { this.userZoomed = true; this.zoomAt(0.8); return done(); }
      if (!mod && k === 'PageDown') { this.stepPage(1, { align: 'top' }); return done(); }
      if (!mod && k === 'PageUp') { this.stepPage(-1, { align: 'top' }); return done(); }
      if (!mod && k === 'Enter' && this.sel.size === 1) { this.editText([...this.sel][0]); return done(); }
      if (!mod && k.length === 1 && 'vhtrol'.includes(k.toLowerCase())) { window.KCS._ui.setTool(this, { v: 'select', h: 'hand', t: 'text', r: 'rect', o: 'ellipse', l: 'line' }[k.toLowerCase()]); return done(); }
    }
    down(ev) {
      if (ev.button === 2 || ev.target.closest('.st-sb')) return;
      const V = this.view;
      if (this.editing) { if (ev.target.closest('.st-el.editing')) return; this.endEdit(); }
      V.focus({ preventScroll: true });
      const [wx, wy] = this.toWorld(ev.clientX, ev.clientY);
      const start = { cx: ev.clientX, cy: ev.clientY, wx, wy };
      const track = (move, up) => {
        V.setPointerCapture(ev.pointerId);
        let raf = 0, last = null;
        const mv = (e2) => { last = e2; if (!raf) raf = requestAnimationFrame(() => { raf = 0; if (last) move(last); }); };
        const end = (e2) => { V.removeEventListener('pointermove', mv); V.removeEventListener('pointerup', end); V.removeEventListener('pointercancel', end); cancelAnimationFrame(raf); raf = 0; try { V.releasePointerCapture(ev.pointerId); } catch { /* gone */ } this.drag = null; this.guides(); up(e2); };
        V.addEventListener('pointermove', mv); V.addEventListener('pointerup', end); V.addEventListener('pointercancel', end);
      };
      if (ev.button === 1 || this.space || this.tool === 'hand') {             // pan
        ev.preventDefault();
        const p0 = [this.panX, this.panY];
        V.classList.add('grabbing');
        track((e2) => { this.userZoomed = true; this.setView(this.zoom, p0[0] + e2.clientX - start.cx, p0[1] + e2.clientY - start.cy); }, () => V.classList.remove('grabbing'));
        return;
      }
      const hd = ev.target.closest('.st-hd');
      if (hd) { ev.preventDefault(); return this.handle(hd.dataset.h, start, track, ev); }
      if (this.tool !== 'select') { ev.preventDefault(); return this.draw(start, track); }
      const node = ev.target.closest('.st-el');
      const hit = node && this.el(node.dataset.id);
      if (hit && hit.layer !== 'master') {
        ev.preventDefault();
        if (ev.shiftKey || ev.ctrlKey || ev.metaKey) { this.select([hit.id], true); return; }
        if (!this.sel.has(hit.id)) this.select([hit.id]);
        if (this.selected().some((e) => e.lock)) return;
        return this.move(start, track, ev);
      }
      // empty canvas: a marquee
      if (!ev.shiftKey) this.select([]);
      const mq = h('div', 'st-mq');
      this.ov.appendChild(mq);
      const keep = new Set(this.sel);
      track((e2) => {
        const [x2, y2] = this.toWorld(e2.clientX, e2.clientY);
        const b = [Math.min(wx, x2), Math.min(wy, y2), Math.max(wx, x2), Math.max(wy, y2)];
        const [sx, sy] = this.toScreen(b[0], b[1]);
        mq.style.cssText = `left:${sx}px;top:${sy}px;width:${(b[2] - b[0]) * this.zoom}px;height:${(b[3] - b[1]) * this.zoom}px`;
        const inside = this.els.filter((e) => e.layer !== 'master' && !e.lock && !e.hide).filter((e) => { const x = boxOf(e); return x[0] < b[2] && x[2] > b[0] && x[1] < b[3] && x[3] > b[1]; });
        this.sel = new Set([...keep, ...inside.map((e) => e.id)]);
        for (const e of inside) if (e.group) this.els.filter((x) => x.group === e.group).forEach((x) => this.sel.add(x.id));
        for (const [id, n] of this.nodes) n.classList.toggle('sel', this.sel.has(id));
      }, () => { mq.remove(); this.overlay(); window.KCS._ui.selChanged(this); this.sendSel(); });
    }
    snapLines() {
      const pg = this.page, xs = [0, pg.w / 2, pg.w], ys = [0, pg.h / 2, pg.h], boxes = [];
      let n = 0;
      for (const e of this.els) {
        if (this.sel.has(e.id) || e.hide || e.layer === 'master' || n++ > 500) continue;
        const b = boxOf(e);
        xs.push(b[0], (b[0] + b[2]) / 2, b[2]); ys.push(b[1], (b[1] + b[3]) / 2, b[3]); boxes.push(b);
      }
      return { xs, ys, boxes };
    }
    move(start, track, ev0) {
      const els = this.selected(), orig = els.map((e) => ({ e, x: e.x || 0, y: e.y || 0 }));
      const b0 = unionBox(els), snap = this.snapLines();
      let moved = false, dx = 0, dy = 0;
      track((e2) => {
        const raw = [(e2.clientX - start.cx) / this.zoom, (e2.clientY - start.cy) / this.zoom];
        if (!moved && Math.hypot(e2.clientX - start.cx, e2.clientY - start.cy) < 5) return;
        if (!moved) { moved = true; this.drag = 'move'; this.pageEl.classList.add('dragging'); this.ov.querySelectorAll('.st-hd').forEach((n) => n.style.display = 'none'); }
        dx = raw[0]; dy = raw[1];
        if (e2.shiftKey) { if (Math.abs(dx) > Math.abs(dy)) dy = 0; else dx = 0; }
        const tol = 6 / this.zoom, lines = [];
        if (!e2.altKey) {
          let best = [tol, 0, null], bestY = [tol, 0, null];
          for (const off of [0, (b0[2] - b0[0]) / 2, b0[2] - b0[0]]) for (const gx of snap.xs) { const d = gx - (b0[0] + dx + off); if (Math.abs(d) < Math.abs(best[0])) best = [d, 1, gx]; }
          for (const off of [0, (b0[3] - b0[1]) / 2, b0[3] - b0[1]]) for (const gy of snap.ys) { const d = gy - (b0[1] + dy + off); if (Math.abs(d) < Math.abs(bestY[0])) bestY = [d, 1, gy]; }
          const pg = this.page;
          if (best[1]) { dx += best[0]; lines.push({ v: true, at: best[2], a: 0, b: pg.h }); }
          if (bestY[1]) { dy += bestY[0]; lines.push({ v: false, at: bestY[2], a: 0, b: pg.w }); }
          const nb = [b0[0] + dx, b0[1] + dy, b0[2] + dx, b0[3] + dy];
          let gl = null, gr = null, gu = null, gd = null;         // the nearest neighbours level with it: their gaps are shown
          for (const o of snap.boxes) {
            if (o[1] < nb[3] && o[3] > nb[1]) { if (o[2] <= nb[0] && (!gl || o[2] > gl[2])) gl = o; if (o[0] >= nb[2] && (!gr || o[0] < gr[0])) gr = o; }
            if (o[0] < nb[2] && o[2] > nb[0]) { if (o[3] <= nb[1] && (!gu || o[3] > gu[3])) gu = o; if (o[1] >= nb[3] && (!gd || o[1] < gd[1])) gd = o; }
          }
          const my = (nb[1] + nb[3]) / 2, mx = (nb[0] + nb[2]) / 2;
          if (gl && gr) { const a = nb[0] - gl[2], c = gr[0] - nb[2]; if (Math.abs(a - c) < tol * 2 && !best[1]) { dx += (c - a) / 2; nb[0] += (c - a) / 2; nb[2] += (c - a) / 2; } }
          if (gu && gd) { const a = nb[1] - gu[3], c = gd[1] - nb[3]; if (Math.abs(a - c) < tol * 2 && !bestY[1]) { dy += (c - a) / 2; nb[1] += (c - a) / 2; nb[3] += (c - a) / 2; } }
          if (gl) lines.push({ v: false, at: my, a: gl[2], b: nb[0], gap: nb[0] - gl[2] });
          if (gr) lines.push({ v: false, at: my, a: nb[2], b: gr[0], gap: gr[0] - nb[2] });
          if (gu) lines.push({ v: true, at: mx, a: gu[3], b: nb[1], gap: nb[1] - gu[3] });
          if (gd) lines.push({ v: true, at: mx, a: nb[3], b: gd[1], gap: gd[1] - nb[3] });
        }
        for (const o of orig) { o.e.x = o.x + dx; o.e.y = o.y + dy; place(this.nodes.get(o.e.id), o.e); }
        const bx = this.ov.querySelector('.st-box');
        if (bx) { const [sx, sy] = this.toScreen(els.length === 1 ? els[0].x : b0[0] + dx, els.length === 1 ? (isLine(els[0]) ? els[0].y + (els[0].h || 0) / 2 : els[0].y) : b0[1] + dy); bx.style.left = sx + 'px'; bx.style.top = sy + 'px'; }
        const r = this.view.getBoundingClientRect();
        this.guides(lines, `${Math.round(b0[0] + dx)}, ${Math.round(b0[1] + dy)}`, [e2.clientX - r.left, e2.clientY - r.top]);
      }, () => {
        this.pageEl.classList.remove('dragging');
        if (!moved) { if (els.length > 1 && !ev0.shiftKey) { const n = ev0.target.closest('.st-el'); if (n) this.select([n.dataset.id]); } return; }
        const ch = orig.map((o) => { const x = r2(o.e.x), y = r2(o.e.y); o.e.x = o.x; o.e.y = o.y; return [o.e.id, { x, y }]; }).filter(([, s], k) => s.x !== orig[k].x || s.y !== orig[k].y);
        this.update(ch);
      });
    }
    handle(k, start, track, ev0) {
      const els = this.selected();
      if (!els.length) return;
      const r = this.view.getBoundingClientRect();
      this.drag = 'handle';
      if (els.length > 1 || k === 'rot') return this.multi(k, els, start, track);
      const e = els[0], o = deep(e), line = isLine(e);
      const node = this.nodes.get(e.id);
      if (line) {                                       // an end of a line: the other end stays put
        const a = (o.rot || 0) * Math.PI / 180, cx = o.x + o.w / 2, cy = o.y + (o.h || 0) / 2;
        const ends = [[cx - Math.cos(a) * o.w / 2, cy - Math.sin(a) * o.w / 2], [cx + Math.cos(a) * o.w / 2, cy + Math.sin(a) * o.w / 2]];
        const fixed = k === 'e' ? ends[0] : ends[1];
        track((e2) => {
          let [px, py] = this.toWorld(e2.clientX, e2.clientY);
          let ang = Math.atan2(py - fixed[1], px - fixed[0]) * 180 / Math.PI, len = Math.hypot(px - fixed[0], py - fixed[1]);
          if (e2.shiftKey) { ang = Math.round(ang / 15) * 15; px = fixed[0] + Math.cos(ang * Math.PI / 180) * len; py = fixed[1] + Math.sin(ang * Math.PI / 180) * len; }
          const p1 = k === 'e' ? fixed : [px, py], p2 = k === 'e' ? [px, py] : fixed;
          const L = Math.hypot(p2[0] - p1[0], p2[1] - p1[1]), A = Math.atan2(p2[1] - p1[1], p2[0] - p1[0]) * 180 / Math.PI;
          Object.assign(e, { w: L, h: 0, x: (p1[0] + p2[0]) / 2 - L / 2, y: (p1[1] + p2[1]) / 2, rot: A });
          fill(node, e, this); this.overlay();
          this.guides([], `${Math.round(L)} · ${Math.round(A)}°`, [e2.clientX - r.left, e2.clientY - r.top]);
        }, () => { const set = { x: r2(e.x), y: r2(e.y), w: r2(e.w), h: 0, rot: r2(e.rot) || null }; Object.assign(e, o); if (!o.rot) delete e.rot; this.update([[e.id, set]]); });
        return;
      }
      const rot = o.rot || 0, cx0 = o.x + o.w / 2, cy0 = o.y + o.h / 2;
      const ax = k.includes('w') ? 1 : k.includes('e') ? -1 : 0, ay = k.includes('n') ? 1 : k.includes('s') ? -1 : 0;      // the corner that stays, in the box's own axes
      const anchor = rotPt(cx0 + ax * o.w / 2, cy0 + ay * o.h / 2, cx0, cy0, rot);
      const corner = k.length === 2, rawText = isRaw(o) && o.t === 'text', scaleText = o.t === 'text' && !isRaw(o) && corner;
      const keep = corner && (ev0.shiftKey || o.t === 'image' || o.t === 'region' || isRaw(o) || scaleText);
      const snap = !rot ? this.snapLines() : null;
      track((e2) => {
        let [px, py] = this.toWorld(e2.clientX, e2.clientY);
        const lines = [];
        if (snap && !e2.altKey) {
          const tol = 6 / this.zoom;
          if (ax) { let b = tol, g = null; for (const gx of snap.xs) if (Math.abs(gx - px) < Math.abs(b)) { b = gx - px; g = gx; } if (g != null) { px = g; lines.push({ v: true, at: g, a: 0, b: this.page.h }); } }
          if (ay) { let b = tol, g = null; for (const gy of snap.ys) if (Math.abs(gy - py) < Math.abs(b)) { b = gy - py; g = gy; } if (g != null) { py = g; lines.push({ v: false, at: g, a: 0, b: this.page.w }); } }
        }
        const [lx, ly] = rotPt(px, py, anchor[0], anchor[1], -rot);      // the pointer in the box's own axes, from the fixed corner
        let w = ax ? Math.max(2, (lx - anchor[0]) * -ax) : o.w, hh = ay ? Math.max(2, (ly - anchor[1]) * -ay) : o.h;
        if (keep && o.w && o.h) { const s = Math.max(w / o.w, hh / o.h); w = o.w * s; hh = o.h * s; }
        const center = rotPt(anchor[0] - ax * w / 2, anchor[1] - ay * hh / 2, anchor[0], anchor[1], rot);   // the fixed corner stays where it is
        Object.assign(e, { w, h: hh, x: center[0] - w / 2, y: center[1] - hh / 2 });
        if (scaleText) { const s = w / o.w; e.size = o.size * s; if (o.paras) e.paras = o.paras.map((p) => ({ ...p, r: (p.r || []).map((rr) => (rr.size ? { ...rr, size: rr.size * s } : rr)) })); }
        if (rawText && !corner) { e.reflow = true; e.auto = 'height'; }
        fill(node, e, this);
        if (e.t === 'text' && !isRaw(e) && !corner && e.auto !== 'none' && ax) { const mh = this.measure(e.id); if (mh) { e.h = mh; node.style.height = mh + 'px'; } }
        this.overlay();
        this.guides(lines, `${Math.round(e.w)} × ${Math.round(e.h)}`, [e2.clientX - r.left, e2.clientY - r.top]);
      }, () => {
        const set = { x: r2(e.x), y: r2(e.y), w: r2(e.w), h: r2(e.h) };
        if (scaleText) { set.size = r2(e.size); if (e.paras && JSON.stringify(e.paras) !== JSON.stringify(o.paras)) set.paras = e.paras.map((p) => ({ ...p, r: p.r.map((rr) => (rr.size ? { ...rr, size: r2(rr.size) } : rr)) })); }
        if (rawText && !corner) { set.reflow = true; set.auto = 'height'; }
        for (const f of Object.keys(e)) if (!(f in o)) delete e[f];
        Object.assign(e, o);
        this.update([[e.id, set]]);
      });
    }
    multi(k, els, start, track) {                       // several at once (scaled about the opposite corner) or a turn
      const orig = els.map((e) => deep(e)), b = unionBox(els), r = this.view.getBoundingClientRect();
      const cx = (b[0] + b[2]) / 2, cy = (b[1] + b[3]) / 2;
      if (k === 'rot') {
        const a0 = Math.atan2(start.wy - cy, start.wx - cx);
        let d = 0;
        track((e2) => {
          const [px, py] = this.toWorld(e2.clientX, e2.clientY);
          d = (Math.atan2(py - cy, px - cx) - a0) * 180 / Math.PI;
          if (els.length === 1) { let t = ((orig[0].rot || 0) + d) % 360; if (e2.shiftKey) t = Math.round(t / 15) * 15; else for (const s of [0, 90, 180, 270, -90, -180, -270, 360]) if (Math.abs(t - s) < 3) t = s; d = t - (orig[0].rot || 0); }
          else if (e2.shiftKey) d = Math.round(d / 15) * 15;
          els.forEach((e, i) => {
            const o = orig[i], oc = [o.x + o.w / 2, (isLine(o) ? o.y : o.y + (o.h || 0) / 2)], nc = rotPt(oc[0], oc[1], cx, cy, d);
            e.rot = ((o.rot || 0) + d) % 360; e.x = nc[0] - o.w / 2; e.y = isLine(o) ? nc[1] : nc[1] - (o.h || 0) / 2;
            place(this.nodes.get(e.id), e);
          });
          this.overlay();
          this.guides([], `${Math.round((((orig[0].rot || 0) + d) % 360 + 360) % 360)}°`, [e2.clientX - r.left, e2.clientY - r.top]);
        }, () => { const ch = els.map((e, i) => { const set = { x: r2(e.x), y: r2(e.y), rot: r2(((e.rot % 360) + 360) % 360) || null }; Object.assign(e, { x: orig[i].x, y: orig[i].y, rot: orig[i].rot }); if (!orig[i].rot) delete e.rot; return [e.id, set]; }); this.update(ch); });
        return;
      }
      const ax = k.includes('w') ? b[2] : b[0], ay = k.includes('n') ? b[3] : b[1], w0 = b[2] - b[0], h0 = b[3] - b[1];
      track((e2) => {
        const [px, py] = this.toWorld(e2.clientX, e2.clientY);
        const s = Math.max(0.02, k.length === 2 ? Math.max(Math.abs(px - ax) / (w0 || 1), Math.abs(py - ay) / (h0 || 1)) : (k === 'e' || k === 'w') ? Math.abs(px - ax) / (w0 || 1) : Math.abs(py - ay) / (h0 || 1));
        els.forEach((e, i) => { const o = orig[i]; Object.assign(e, { x: ax + (o.x - ax) * s, y: ay + (o.y - ay) * s, w: o.w * s, h: (o.h || 0) * s }); if (o.size && !isRaw(o)) e.size = o.size * s; if (o.sw && !isRaw(o)) e.sw = o.sw * s; fill(this.nodes.get(e.id), e, this); });
        this.overlay();
        this.guides([], `${Math.round(s * 100)}%`, [e2.clientX - r.left, e2.clientY - r.top]);
      }, () => { const ch = els.map((e, i) => { const set = { x: r2(e.x), y: r2(e.y), w: r2(e.w), h: r2(e.h) }; if (e.size !== orig[i].size) set.size = r2(e.size); if (e.sw !== orig[i].sw) set.sw = r2(e.sw); for (const f of Object.keys(e)) if (!(f in orig[i])) delete e[f]; Object.assign(e, orig[i]); return [e.id, set]; }); this.update(ch); });
    }
    draw(start, track) {                                // drag out a new box, text box or line
      const tool = this.tool, u = this.unit(), line = tool === 'line' || tool === 'arrow';
      const ghost = h('div', 'st-mq draw');
      this.ov.appendChild(ghost);
      let end = [start.wx, start.wy];
      track((e2) => {
        end = this.toWorld(e2.clientX, e2.clientY);
        if (e2.shiftKey && !line) { const s = Math.max(Math.abs(end[0] - start.wx), Math.abs(end[1] - start.wy)); end = [start.wx + Math.sign(end[0] - start.wx || 1) * s, start.wy + Math.sign(end[1] - start.wy || 1) * s]; }
        const b = [Math.min(start.wx, end[0]), Math.min(start.wy, end[1]), Math.max(start.wx, end[0]), Math.max(start.wy, end[1])];
        const [sx, sy] = this.toScreen(b[0], b[1]);
        ghost.style.cssText = `left:${sx}px;top:${sy}px;width:${(b[2] - b[0]) * this.zoom}px;height:${(b[3] - b[1]) * this.zoom}px`;
      }, () => {
        ghost.remove();
        const dx = end[0] - start.wx, dy = end[1] - start.wy, tiny = Math.hypot(dx, dy) * this.zoom < 6;
        const d = window.KCS._ui.defaults(this, tool);
        let elm;
        if (line) {
          const L = tiny ? 160 * u : Math.hypot(dx, dy), A = tiny ? 0 : Math.atan2(dy, dx) * 180 / Math.PI;
          const mx = tiny ? start.wx + L / 2 : (start.wx + end[0]) / 2, my = tiny ? start.wy : (start.wy + end[1]) / 2;
          elm = { ...d, x: r2(mx - L / 2), y: r2(my), w: r2(L), h: 0, ...(A ? { rot: r2(A) } : {}) };
        } else {
          const w = tiny ? (tool === 'text' ? 320 * u : 180 * u) : Math.abs(dx), hh = tiny ? (tool === 'text' ? d.size * 1.4 : 120 * u) : Math.abs(dy);
          elm = { ...d, x: r2(tiny ? start.wx : Math.min(start.wx, end[0])), y: r2(tiny ? start.wy : Math.min(start.wy, end[1])), w: r2(w), h: r2(tool === 'text' ? Math.max(hh, d.size * 1.4) : hh) };
        }
        window.KCS._ui.setTool(this, 'select');
        this.add(elm, { edit: tool === 'text' });
      });
    }

    dispose() {
      this.alive = false;
      if (this.editing) this.endEdit();
      this.ro && this.ro.disconnect();
      clearTimeout(this._selT); clearTimeout(this._hi); clearTimeout(this._ghostT);
      window.KCS._ui.dispose(this);
      live.delete(this);
    }
  }

  async function mount(cx, H, opts) {
    if (!cx.root.isConnected) return null;            // the tab was switched away while the scripts loaded
    const I = new Studio(cx, H, opts);
    live.add(I);
    cx.later(() => I.dispose());
    await I.open();
    if (!cx.root.isConnected) { I.dispose(); return null; }
    return I;
  }
  function onEvent(ev) {
    if (ev.type === 'studio_open') { if (ev.path && (!ev.chat || ev.chat === window.KCH.S?.chat)) window.KCF?.openFile(ev.path); return; }
    for (const I of [...live]) if (I.alive && ev.doc === I.doc) I.onEvent(ev);
  }

  window.KCS = { mount, onEvent, get cur() { return current(); }, CLIENT, _: { h, r2, clamp, deep, isLine, isRaw, hasText, parasOf, plainOf, boxOf, unionBox, fileUrl, ICONS, needFont, textNode, readText, place, fill, outlineD }, _ui: null };
})();
