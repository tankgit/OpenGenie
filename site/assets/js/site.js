/* OpenGenie site — one Genie that lives on this page: it greets you in the hero, flies up under the notch as you scroll,
   watches what you do, frames what you point at (hold ⌥), stops when you press Esc, and comes out to wave at the download. */
(() => {
  'use strict';
  const G = window.Genie;
  const { C, mix, rgba, clamp, smooth, createMist } = G;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const touchOnly = matchMedia('(hover: none)').matches;
  const RELEASE_API = 'https://api.github.com/repos/tankgit/OpenGenie/releases/latest';

  /* ================================================================== helpers */
  const dpr = () => Math.min(2, window.devicePixelRatio || 1);
  /** Size a canvas to its CSS box (device pixels) and return a context in CSS pixels. */
  function fit(cv) {
    const r = cv.getBoundingClientRect(), d = dpr();
    const w = Math.max(1, Math.round(r.width * d)), h = Math.max(1, Math.round(r.height * d));
    if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
    const g = cv._g || (cv._g = cv.getContext('2d'));
    g.setTransform(d, 0, 0, d, 0, 0);
    return { g, w: r.width, h: r.height, r };
  }
  function pxInto(cv, text, cell, color) {
    const rows = G.bitmap(text), d = dpr(), w = rows[0].length;
    cv.width = Math.max(1, Math.round(w * cell * d)); cv.height = Math.round(7 * cell * d);
    cv.style.width = w * cell + 'px'; cv.style.height = 7 * cell + 'px';
    const g = cv.getContext('2d'), s = cell * d, inset = s * 0.08;
    g.clearRect(0, 0, cv.width, cv.height); g.fillStyle = color;
    for (const [x, y] of G.cells(rows)) g.fillRect(x * s + inset, y * s + inset, s - 2 * inset, s - 2 * inset);
  }
  const visible = new Set();
  const io = new IntersectionObserver((es) => es.forEach((e) => (e.isIntersecting ? visible.add(e.target) : visible.delete(e.target))), { rootMargin: '80px' });
  const watch = (el) => { if (el) io.observe(el); return el; };

  // pixel type: brand, axis ticks, keycaps
  $$('[data-px]').forEach((el) => {
    const txt = el.dataset.px;
    if (!G.bitmap(txt)[0]) return;
    const cell = el.classList.contains('brand-px') ? 2.2 : el.tagName === 'KBD' ? (txt.length > 1 ? 2 : 3) : 1.6;
    const col = el.tagName === 'KBD' ? 'rgba(244,244,250,.92)' : el.closest('.axis') ? 'rgba(236,236,246,.85)' : '#f4f4fa';
    el.appendChild(G.pixelText(txt, { cell, color: col }));
  });

  /* ================================================================== the stage: one Genie for the whole page */
  const stage = $('#stage');
  const sg = stage.getContext('2d');
  let W = 0, H = 0;
  function resizeStage() {
    const d = dpr(); W = innerWidth; H = innerHeight;
    stage.width = Math.round(W * d); stage.height = Math.round(H * d);
    stage.style.width = W + 'px'; stage.style.height = H + 'px';
  }
  resizeStage();
  addEventListener('resize', () => { resizeStage(); layoutWordmark(); });

  const genie = G.createOrb({ hands: 1, ring: 0.6, sleepAfter: 70000 });
  const mist = createMist($('#mist'));
  const hit = $('#genie-hit');
  const ctaDock = $('#dock-cta'), notch = $('.notch');
  const hero = $('#hero'), frost = $('#alive'), dlSec = $('#download');
  const pos = { x: 0, y: 0, lc: Math.log(10), vx: 0, vy: 0, vl: 0, init: false };
  let orb = { x: 0, y: 0, r: 40 }, docked = false, atCta = 0, heroP = 0;
  const mouse = { x: -1, y: -1, at: 0 };

  function dockOf(el) { const r = el.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2, cell: r.width / 19 }; }
  function notchDock() { const r = notch.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.bottom + (W < 760 ? 13 : 17), cell: W < 760 ? 2.6 : 3.3 }; }
  function lerpDock(a, b, t) {
    return { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t - Math.sin(Math.PI * t) * 30, cell: Math.exp(Math.log(a.cell) + (Math.log(b.cell) - Math.log(a.cell)) * t) };
  }
  function journey() {
    const hr = hero.getBoundingClientRect();
    const p = smooth(clamp(-hr.top / (Math.max(420, hr.height) * 0.42), 0, 1));
    let t = lerpDock(heroHome(), notchDock(), p);
    // fully home once the download section's top has come up to a quarter of the window
    const dr = dlSec.getBoundingClientRect();
    const q = smooth(clamp((H * 0.8 - dr.top) / (H * 0.55), 0, 1));
    if (q > 0) t = lerpDock(t, dockOf(ctaDock), q);
    docked = p > 0.97 && q < 0.03; atCta = q; heroP = p;
    return t;
  }

  /* ---------------------------------------------------------------- dust on the stage: trails and reticles */
  const sdust = G.createDust();
  let lastTrail = 0;

  /* ---------------------------------------------------------------- the hero lockup: Genie is the O in OPENGENIE.
     The other letters are dust that pours out of it on load; when it flies off to the notch, a pixel O fills its place. */
  const wordEl = $('#wordmark');
  const wdust = G.createDust();
  const ORB_SCALE = 1.22;          // Genie stands a little taller than the letters
  const SLOT = 7 * ORB_SCALE;      // columns it takes up as the O
  const GAP_O = 1.5;               // air between Genie and the P
  const colsOf = (t) => G.bitmap(t)[0].length;
  let wcell = 10, wordBorn = false, layoutPts = [], homeLocal = { x: 0, y: 0, cell: 5 };
  function layoutWordmark() {
    const w = wordEl.getBoundingClientRect().width;
    const lines = w > 700 ? [{ o: true, t: 'PENGENIE' }] : [{ o: true, t: 'PEN' }, { o: false, t: 'GENIE' }];
    const cols = Math.max(...lines.map((l) => (l.o ? SLOT + GAP_O : 0) + colsOf(l.t)));
    const c = w / cols, lineH = 7 * c * ORB_SCALE, lineGap = 1.6 * c;
    const pts = [];
    let y0 = 0;
    lines.forEach((l) => {
      const top = y0 + (lineH - 7 * c) / 2, x0 = l.o ? (SLOT + GAP_O) * c : 0;
      for (const [cx, cy] of G.cells(G.bitmap(l.t))) pts.push({ x: x0 + (cx + 0.5) * c, y: top + (cy + 0.5) * c, o: false });
      if (l.o) {
        const ox = (SLOT - 5) / 2 * c;
        for (const [cx, cy] of G.cells(G.bitmap('O'))) pts.push({ x: ox + (cx + 0.5) * c, y: top + (cy + 0.5) * c, o: true });
        homeLocal = { x: SLOT / 2 * c, y: top + 3.5 * c, cell: 7 * c * ORB_SCALE / 9.2 };
      }
      y0 += lineH + lineGap;
    });
    wordEl.style.height = (y0 - lineGap).toFixed(1) + 'px';
    wcell = c; layoutPts = pts;
    pts.forEach((q, i) => {
      const p = wdust.ps[i];
      if (!p) return;
      p.bx = q.x; p.by = q.y; p.o = q.o; p.size = c * 0.8;
      if (reduce) { p.x = q.x; p.y = q.y; }
    });
  }
  layoutWordmark();
  function heroHome() { const r = wordEl.getBoundingClientRect(); return { x: r.left + homeLocal.x, y: r.top + homeLocal.y, cell: homeLocal.cell }; }
  function bornWordmark() {
    if (wordBorn) return;
    wordBorn = true;
    layoutWordmark();
    const w = wordEl.getBoundingClientRect().width, spec = [C.ion, C.tide, C.orchid, C.ember];
    const ox = homeLocal.x, oy = homeLocal.y;
    layoutPts.forEach((q) => {
      const u = clamp(q.x / w, 0, 1), seg = Math.min(2.999, u * 3), k = Math.floor(seg);
      const col = mix(mix(spec[k], spec[k + 1], seg - k), [200, 204, 230], 0.4);
      const dist = Math.hypot(q.x - ox, q.y - oy);
      wdust.add({ x: ox + (Math.random() - 0.5) * homeLocal.cell * 4, y: oy + (Math.random() - 0.5) * homeLocal.cell * 4, tx: q.x, ty: q.y, bx: q.x, by: q.y,
        o: q.o, col, size: wcell * 0.8, a: 0, ta: q.o ? 0 : 1, delay: reduce || q.o ? 0 : 160 + dist * 0.62 + Math.random() * 70,
        glow: 0.55, k: 120, c: 17, curl: 0.4 + Math.random() * 0.6 });
    });
    // it watches its own name being spelled out
    const r0 = performance.now();
    genie.look(() => { const r = wordEl.getBoundingClientRect(), k = clamp((performance.now() - r0) / 1400, 0, 1); return [r.left + homeLocal.x + k * (r.width - homeLocal.x), r.top + homeLocal.y]; }, 1500);
  }

  /* ---------------------------------------------------------------- speaking */
  let saying = null;
  function say(text, opts) {
    const s = mist.say(text, opts);
    genie.talk(s.seconds);
    saying = s;
    s.done.then(() => { if (saying === s) saying = null; });
    return s.done;
  }

  /* ---------------------------------------------------------------- a tiny pretend brain for the page */
  function reply(text) {
    const t = text.toLowerCase();
    genie.emote('nod');
    genie.set({ mood: 'think' });
    setTimeout(() => {
      genie.set({ mood: 'idle' });
      if (/电脑操作|边说边做|分屏|cua|pdf/.test(t)) { say('试试这两份 PDF。'); $('#cua').scrollIntoView({ behavior: reduce ? 'auto' : 'smooth' }); }
      else if (/下载|安装|download|get/.test(t)) { say('好，带你去下载。'); $('#download').scrollIntoView({ behavior: reduce ? 'auto' : 'smooth' }); }
      else if (/影片|演示|视频|录屏|功能|能做|video|demo/.test(t)) { say('一样一样演给你看。'); $('#cua').scrollIntoView({ behavior: reduce ? 'auto' : 'smooth' }); }
      else if (/连接|agent|claude|mcp|接入/.test(t)) { say('别的程序都能连我，我替它们传话。'); $('#connect').scrollIntoView({ behavior: reduce ? 'auto' : 'smooth' }); }
      else if (/记忆|记住|性格|人设/.test(t)) { say('你说过的我都记着。'); $('#self').scrollIntoView({ behavior: reduce ? 'auto' : 'smooth' }); }
      else if (/你是谁|是什么|介绍|who/.test(t)) say('我是 Genie，住在你 Mac 刘海里的全双工助手。装上之后，我能看、能听、能说，还能动手。');
      else if (/你好|嗨|hi|hello|hey/.test(t)) { genie.emote('hello'); say('你好呀！'); }
      else if (/可爱|萌|喜欢|cute/.test(t)) { genie.emote('happy'); say('嘿嘿，你也是。'); }
      else if (/钱|价格|收费|免费/.test(t)) say('我不收钱。在设置里接上你自己的模型，我就能干活。');
      else if (/windows|win|linux|安卓|iphone|ipad/.test(t)) { genie.emote('shake'); say('暂时只住在 Mac 上，Apple 芯片的那种。'); }
      else if (/停|stop/.test(t)) stopAll();
      else say('在网页里我只能陪你聊两句。装上之后，这句话我会真的去做。', { hold: 3400 });
    }, reduce ? 0 : 750);
  }
  function openInput() {
    if (mist.typing) { mist.hush(); return; }
    genie.emote('surprise');
    mist.prompt('告诉 Genie 要做什么…', {
      onKey: () => genie.hear(0.55 + Math.random() * 0.3),
      onSubmit: reply,
    });
  }

  /* ---------------------------------------------------------------- pointing: hold ⌥ (02 §5.4 reticle) */
  const POINTABLE = 'a, button, h1, h2, h3, p, li, img, figure, kbd, .mat, .screen, .doc, .busy, .glass-stage, .dl-card, .wordmark, .scene, .mwin, .mcard, .feat-copy';
  const reticles = [];            // { el, ps: [...], n }
  let pointing = false, pointEl = null, sayDone = new WeakSet();
  function cornerCells(rect) {
    const step = 6, pad = 6;
    const x0 = rect.left - pad, y0 = rect.top - pad, x1 = rect.right + pad, y1 = rect.bottom + pad;
    const arm = clamp(Math.round(Math.min(rect.width, rect.height) / step / 4), 2, 5);
    const pts = [];
    for (const [cx, cy, sx, sy] of [[x0, y0, 1, 1], [x1, y0, -1, 1], [x0, y1, 1, -1], [x1, y1, -1, -1]]) {
      for (let i = 0; i < arm; i++) pts.push([cx + sx * i * step, cy]);
      for (let i = 1; i < arm; i++) pts.push([cx, cy + sy * i * step]);
    }
    return pts;
  }
  function onFrost(y) { const r = frost.getBoundingClientRect(); return y > r.top && y < r.bottom; }
  function retarget(ret) {
    const r = ret.el.getBoundingClientRect();
    const pts = cornerCells(r), ink = onFrost(r.top + r.height / 2);
    while (ret.ps.length < pts.length) ret.ps.push(sdust.add({ x: orb.x, y: orb.y, tx: orb.x, ty: orb.y, size: 4, a: 0, ta: 0.92, glow: 0.8, k: 170, c: 20, col: ret.n ? C.tide : C.ion }));
    ret.ps.forEach((p, i) => {
      const q = pts[i] || pts[pts.length - 1];
      p.tx = q[0]; p.ty = q[1]; p.ta = pts[i] ? 0.92 : 0;
      p.fill = ink ? '#1d1b3a' : null; p.glow = ink ? 0.45 : 0.8;
    });
    ret.badge = ret.n ? [r.left - 6, r.top - 6] : null;
  }
  function pointAt(el) {
    if (el === pointEl) return;
    pointEl = el;
    let ret = reticles[reticles.length - 1];
    if (!el) { if (ret && !ret.n) { ret.ps.forEach((p) => { p.die = true; p.ta = 0; }); reticles.pop(); } return; }
    if (!ret || ret.n) { ret = { el, ps: [], n: 0 }; reticles.push(ret); }
    ret.el = el;
    retarget(ret);
    genie.look(() => { const r = el.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }, 1e9);
    const holder = el.closest('[data-say]');
    if (holder && !sayDone.has(holder)) { sayDone.add(holder); say(holder.dataset.say, { hold: 1800 }); }
  }
  function pinPoint() {     // ⌥⇧: keep this one, numbered, and keep pointing
    const ret = reticles[reticles.length - 1];
    if (!ret || ret.n || !pointEl) return;
    ret.n = reticles.filter((r) => r.n).length + 1;
    ret.ps.forEach((p) => { p.col = C.tide; });
    retarget(ret);
    genie.emote('nod');
    pointEl = null;
  }
  function releasePoint() {
    pointing = false; pointEl = null;
    reticles.forEach((r) => r.ps.forEach((p) => { p.die = true; p.ta = 0; }));
    reticles.length = 0;
    genie.look(null);
    keycap('⌥', false);
  }
  function findPointable(x, y) {
    let el = document.elementFromPoint(x, y);
    if (!el || el === document.documentElement || el === document.body) return null;
    if (el === hit) return null;
    el = el.closest(POINTABLE);
    if (!el || el.closest('#mist')) return null;
    const r = el.getBoundingClientRect();
    if (r.width > W * 0.92 && r.height > H * 0.8) return null;
    return el;
  }

  /* ---------------------------------------------------------------- stop everything (Esc) */
  function stopAll() {
    genie.emote('oops');
    genie.set({ mood: 'idle' });
    releasePoint();
    if (mist.typing) mist.hush();
    say('好，停下了。', { hold: 1200 });
  }

  /* ---------------------------------------------------------------- keys */
  function keycap(glyph, down) { $$('.caps kbd').forEach((k) => { if (k.dataset.px === glyph) k.classList.toggle('down', down); }); }
  let altDownAt = 0, altUpAt = 0;
  addEventListener('keydown', (e) => {
    genie.touch();
    if (e.key === 'Alt') {
      if (e.repeat) return;
      const now = performance.now();
      keycap('⌥', true);
      if (now - altUpAt < 380 && altUpAt - altDownAt < 320) { altUpAt = 0; releasePoint(); openInput(); return; }
      altDownAt = now; pointing = true; pointEl = null;
      if (mouse.at) pointAt(findPointable(mouse.x, mouse.y));
    } else if (e.key === 'Shift') {
      keycap('⇧', true);
      if (pointing) pinPoint();
    } else if (e.key === 'Escape') {
      keycap('⎋', true);
      stopAll();
    }
  });
  addEventListener('keyup', (e) => {
    if (e.key === 'Alt') { altUpAt = performance.now(); releasePoint(); }
    else if (e.key === 'Shift') keycap('⇧', false);
    else if (e.key === 'Escape') keycap('⎋', false);
  });
  addEventListener('blur', () => { releasePoint(); keycap('⇧', false); });

  /* ---------------------------------------------------------------- pointer */
  addEventListener('pointermove', (e) => {
    mouse.x = e.clientX; mouse.y = e.clientY; mouse.at = performance.now();
    genie.mouse([e.clientX, e.clientY]);
    const inside = Math.hypot(e.clientX - orb.x, e.clientY - orb.y) < orb.r * 1.15;
    genie.hover(inside);
    if (pointing && !e.altKey) releasePoint();
    else if (e.altKey) { if (!pointing) { pointing = true; keycap('⌥', true); } pointAt(findPointable(e.clientX, e.clientY)); }
  }, { passive: true });
  const clicks = [];
  hit.addEventListener('click', () => {
    const now = performance.now();
    clicks.push(now); while (clicks.length && now - clicks[0] > 1600) clicks.shift();
    if (clicks.length >= 5) { clicks.length = 0; if (mist.typing) mist.hush(); genie.emote('dizzy'); say('有点晕……', { hold: 1400 }); return; }
    openInput();
  });
  hit.addEventListener('contextmenu', (e) => { e.preventDefault(); genie.emote('wiggle'); say('菜单在 App 里。下载我，右键就能看到。', { hold: 2200 }); });
  let dlHover = false;
  $$('.dl-link, .nav-dl').forEach((a) => {
    a.addEventListener('pointerenter', () => { genie.look(() => { const r = a.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }, 2200); if (!dlHover) { dlHover = true; genie.emote('surprise'); } });
  });

  /* ---------------------------------------------------------------- aura: the browser window's edge breathes */
  const auraEl = $('.aura');
  function auraFrame() {
    let lx = 50, ly = 100, lo = 0, lc = 'var(--tide)';
    if (saying) { lx = orb.x / W * 100; ly = orb.y < H * 0.3 ? 0 : orb.y / H * 100; lo = 0.32; lc = 'var(--ember)'; }
    else if (mouse.at && performance.now() - mouse.at < 4000) {
      const d = [mouse.x, W - mouse.x, mouse.y, H - mouse.y], m = Math.min(...d), i = d.indexOf(m);
      lx = i === 0 ? 0 : i === 1 ? 100 : mouse.x / W * 100; ly = i === 2 ? 0 : i === 3 ? 100 : mouse.y / H * 100;
      lo = clamp(1 - m / 200, 0, 1) * 0.5; lc = pointing ? 'var(--ion)' : 'var(--tide)';
    }
    auraEl.style.setProperty('--lx', lx.toFixed(1) + '%'); auraEl.style.setProperty('--ly', ly.toFixed(1) + '%');
    auraEl.style.setProperty('--lo', lo.toFixed(3)); auraEl.style.setProperty('--lc', lc);
    auraEl.style.setProperty('--ring', genie.state.mood === 'think' ? '.2' : '.11');
  }

  /* ================================================================== 光: the little screen */
  const scr = $('#aura-screen'), scrGlow = $('.screen-glow', scr), miniCv = $('.mini-orb', scr);
  const mini = G.createOrb({ sleepAfter: 0, glow: 0.8 });
  let auraMode = 'calm', auraTouched = false, auraCycleAt = 0;
  const AURA_ORDER = ['calm', 'listen', 'talk', 'think'];
  function setAura(m, byUser) {
    auraMode = m; if (byUser) auraTouched = true;
    scr.dataset.aura = m;
    $$('[data-aura]').forEach((b) => b.setAttribute('aria-checked', String(b.dataset.aura === m)));
    mini.set({ mood: m === 'calm' ? 'idle' : m });
    if (m === 'talk') mini.talk(60);
    else mini.hush();
  }
  $$('[data-aura]').forEach((b) => b.addEventListener('click', () => setAura(b.dataset.aura, true)));
  watch(scr);
  scr.addEventListener('pointermove', (e) => { const r = scr.getBoundingClientRect(); scr._m = [e.clientX - r.left, e.clientY - r.top, r.width, r.height]; mini.mouse([e.clientX - r.left, e.clientY - r.top]); });
  scr.addEventListener('pointerleave', () => { scr._m = null; });
  function auraScreenFrame(now) {
    if (!visible.has(scr)) return;
    if (!auraTouched && !reduce && now > auraCycleAt) { auraCycleAt = now + 4200; setAura(AURA_ORDER[(AURA_ORDER.indexOf(auraMode) + 1) % 4]); }
    const t = now / 1000;
    let sx = 50, sy = 100, so = 0, sc = 'var(--tide)';
    if (auraMode === 'listen') { sx = 50 + 14 * Math.sin(t * 0.9); sy = 100; so = 0.55 + 0.4 * Math.abs(Math.sin(t * 2.3) * Math.sin(t * 5.1 + 1)); }
    else if (auraMode === 'talk') { sx = 50; sy = 0; sc = 'var(--ember)'; so = 0.5 + 0.4 * Math.pow(Math.abs(Math.sin(Math.PI * 4.4 * t)), 1.4); }
    else if (auraMode === 'calm' && scr._m) {
      const [x, y, w, h] = scr._m, d = [x, w - x, y, h - y], m = Math.min(...d), i = d.indexOf(m);
      sx = i === 0 ? 0 : i === 1 ? 100 : x / w * 100; sy = i === 2 ? 0 : i === 3 ? 100 : y / h * 100; so = clamp(1 - m / 120, 0, 1) * 0.6; sc = 'var(--ion)';
    }
    scrGlow.style.setProperty('--sx', sx + '%'); scrGlow.style.setProperty('--sy', sy + '%'); scrGlow.style.setProperty('--so', so.toFixed(3)); scrGlow.style.setProperty('--sc', sc);
    if (auraMode === 'listen') mini.hear(0.3 + 0.5 * Math.abs(Math.sin(t * 2.3)));
    const { g, w, h } = fit(miniCv);
    g.clearRect(0, 0, w, h);
    mini.draw(g, w / 2, h / 2, w / 19, now);
  }
  setAura('calm');

  /* ================================================================== 砂: dust points at a document */
  const doc = $('#dust-doc'), docCv = $('.dust-cv', doc), docName = $('.dust-name', doc);
  const ddust = G.createDust();
  const DPOOL = 96;
  let dIdx = -1, dNext = 0, scanStart = 0;
  const FORMS = [
    ['框选', (R) => { const r = R('kpi'); const pts = []; const s = 6, x0 = r.left - 6, y0 = r.top - 6, x1 = r.right + 6, y1 = r.bottom + 6;
      for (const [cx, cy, sx, sy] of [[x0, y0, 1, 1], [x1, y0, -1, 1], [x0, y1, 1, -1], [x1, y1, -1, -1]]) { for (let i = 0; i < 4; i++) pts.push([cx + sx * i * s, cy]); for (let i = 1; i < 4; i++) pts.push([cx, cy + sy * i * s]); }
      return pts; }],
    ['划线', (R) => { const r = R('row'); const pts = []; for (let x = r.left + 2; x < r.right - 2; x += 6) pts.push([x, r.bottom - 3]); return pts; }],
    ['指向', (R, t) => { const r = R('plus'); const pts = []; const cx = r.left - 16 + 3 * Math.sin(t * 6), cy = r.top + r.height / 2;
      for (let i = 0; i < 4; i++) { pts.push([cx - i * 6, cy - i * 6]); if (i) pts.push([cx - i * 6, cy + i * 6]); } for (let i = 1; i < 5; i++) pts.push([cx - 12 - i * 6, cy]); return pts; }],
    ['键帽 ⌘T', (R) => { const r = R('plus'); const rows = G.bitmap('⌘T'), cell = 4, gw = rows[0].length * cell, gh = 7 * cell;
      const bx = r.right - gw - 30, by = r.bottom + 18; const pts = [];
      const L = bx - 10, T = by - 10, Rr = bx + gw + 10, B = by + gh + 10;
      for (let x = L; x <= Rr; x += 6) { pts.push([x, T]); pts.push([x, B]); } for (let y = T + 6; y < B; y += 6) { pts.push([L, y]); pts.push([Rr, y]); }
      for (const [x, y] of G.cells(rows)) pts.push([bx + x * cell, by + y * cell]); return pts; }],
    ['扫描', (R, t) => { const r = R('rows'); const k = ((t - scanStart) / 1.5) % 1, y = r.top + 4 + k * (r.height - 8); const pts = [];
      for (let x = r.left; x < r.right; x += 6) pts.push([x, y]); return pts; }],
    ['字形 ✓', (R) => { const r = R('kpi'); const rows = G.bitmap('✓'), cell = 6; const bx = r.right - 7 * cell - 8, by = r.top + 6; return G.cells(rows).map(([x, y]) => [bx + x * cell, by + y * cell]); }],
  ];
  watch(doc);
  function docRect(name) {
    const el = $(`[data-t="${name}"]`, doc), dr = doc.getBoundingClientRect(), r = el.getBoundingClientRect();
    return { left: r.left - dr.left, top: r.top - dr.top, right: r.right - dr.left, bottom: r.bottom - dr.top, width: r.width, height: r.height };
  }
  function dustDocFrame(now, dt) {
    if (!visible.has(doc)) return;
    const { g, w, h } = fit(docCv);
    const t = now / 1000;
    if (!ddust.ps.length) for (let i = 0; i < DPOOL; i++) ddust.add({ x: w * 0.5, y: -10, tx: w * 0.5, ty: -10, size: 4, a: 0, ta: 0, glow: 0.55, fill: '#1d1b3a', col: C.ion, k: 170, c: 20 });
    if (now > dNext) {
      dIdx = (dIdx + 1) % FORMS.length; dNext = now + (reduce ? 1e9 : 2700); docName.textContent = FORMS[dIdx][0];
      if (FORMS[dIdx][0] === '扫描') scanStart = t;
      ddust.ps.forEach((p) => { p.curl = (Math.random() - 0.5) * 1.4; });
    }
    const pts = FORMS[dIdx][1](docRect, t);
    // greedy nearest assignment keeps the stream from crossing itself
    const free = ddust.ps.slice();
    pts.slice(0, DPOOL).forEach((q) => {
      let bi = 0, bd = 1e18;
      for (let i = 0; i < free.length; i++) { const p = free[i], d = (p.tx - q[0]) ** 2 + (p.ty - q[1]) ** 2; if (d < bd) { bd = d; bi = i; } }
      const p = free.splice(bi, 1)[0]; p.tx = q[0]; p.ty = q[1]; p.ta = 0.92;
    });
    const last = pts[pts.length - 1] || [w / 2, h / 2];
    free.forEach((p) => { p.tx = last[0]; p.ty = last[1]; p.ta = 0; });
    ddust.step(dt, now);
    g.clearRect(0, 0, w, h);
    ddust.draw(g);
  }

  /* ================================================================== 烟: mist over a busy page */
  const mistDemoEl = $('#mist-demo'), mistDemo = createMist(mistDemoEl);
  const MIST_LINES = ['柱状图好了，三月最高，比二月多两成。', '华东区贡献最大，占全季营收 38%。', '新客户 342 人，比上个季度多 12%。'];
  let mistI = 0, mistBusy = false;
  watch(mistDemoEl.parentElement);
  async function mistLoop() {
    if (mistBusy || !visible.has(mistDemoEl.parentElement)) return;
    mistBusy = true;
    const s = mistDemo.say(MIST_LINES[mistI++ % MIST_LINES.length], { hold: 2400, rate: 90 });
    await s.done;
    await new Promise((r) => setTimeout(r, 500));
    mistBusy = false;
  }

  /* ================================================================== 璃: crystallise a card out of dust */
  const gstage = $('#glass-stage'), gcard = $('#gcard'), gcv = $('.glass-cv', gstage), gchips = $('.gchips', gstage);
  const gdust = G.createDust();
  let gPhase = 'idle', gAt = 0;
  watch(gstage);
  function cardCells() {
    const sr = gstage.getBoundingClientRect(), r = gcard.getBoundingClientRect(), s = 12, out = [];
    for (let y = r.top - sr.top + 6; y < r.bottom - sr.top - 2; y += s) for (let x = r.left - sr.left + 6; x < r.right - sr.left - 2; x += s) out.push([x, y]);
    return { cells: out, x0: r.left - sr.left };
  }
  function glassFrame(now, dt) {
    if (!visible.has(gstage)) { if (gPhase !== 'idle') { gPhase = 'idle'; gcard.classList.remove('on', 'off'); gchips.classList.remove('on'); gdust.clear(); } return; }
    const { g, w, h } = fit(gcv);
    if (reduce) { gcard.classList.add('on'); gchips.classList.add('on'); return; }
    if (gPhase === 'idle' || (gPhase === 'gone' && now > gAt)) {
      gPhase = 'mosaic'; gAt = now + 900; gcard.classList.remove('on', 'off'); gchips.classList.remove('on'); gdust.clear();
      const { cells, x0 } = cardCells();
      cells.forEach(([x, y]) => gdust.add({ x: -20 - Math.random() * 60, y: y + (Math.random() - 0.5) * 80, tx: x, ty: y, size: 9, a: 0, ta: 0.55, glow: 0,
        fill: 'rgba(214,220,255,.9)', col: C.ion, delay: (x - x0) * 1.1 + Math.random() * 90, k: 150, c: 19, curl: (Math.random() - 0.5) * 1.2 }));
    } else if (gPhase === 'mosaic' && now > gAt) {
      gPhase = 'glass'; gAt = now + 5200; gcard.classList.add('on');
      gdust.ps.forEach((p, i) => { p.ta = 0; p.die = true; p.delay = 0; });
      setTimeout(() => gchips.classList.add('on'), 520);
    } else if (gPhase === 'glass' && now > gAt) {
      gPhase = 'shatter'; gAt = now + 900; gcard.classList.add('off'); gchips.classList.remove('on');
      const { cells } = cardCells();
      cells.forEach(([x, y]) => {
        const toL = x, toR = w - x, toB = h - y, m = Math.min(toL, toR, toB);
        const tx = m === toL ? -30 : m === toR ? w + 30 : x, ty = m === toB ? h + 30 : y;
        const p = gdust.add({ x, y, tx, ty, size: 9, a: 0.6, ta: 0.6, glow: 0, fill: 'rgba(214,220,255,.9)', col: C.ion, k: 40, c: 9, delay: Math.random() * 120, curl: (Math.random() - 0.5) * 2 });
        setTimeout(() => { p.die = true; p.ta = 0; }, 260 + Math.random() * 200);
      });
    } else if (gPhase === 'shatter' && now > gAt) { gPhase = 'gone'; gAt = now + 900; gcard.classList.remove('on'); }
    gdust.step(dt, now);
    g.clearRect(0, 0, w, h);
    gdust.draw(g);
  }

  /* ================================================================== it is alive: twelve faces (ink mode) */
  const faces = $$('#faces li').map((li) => {
    const kind = li.dataset.face, cv = $('canvas', li);
    const o = G.createOrb({ ink: 1, glow: 0.75, sleepAfter: 0, hands: kind === 'work' ? 1 : 0, ring: 0 });
    const mood = { listen: 'listen', talk: 'talk', think: 'think', work: 'work', confirm: 'confirm', sleep: 'sleep', blind: 'blind', shake: 'error' }[kind] || 'idle';
    o.set({ mood });
    const loopEmote = { happy: 'happy', shake: 'shake', oops: 'oops' }[kind];
    const f = { li, kind, cv, o, loopEmote, next: performance.now() + 600 + Math.random() * 1600, clicks: [] };
    li.addEventListener('pointerenter', () => { if (loopEmote) { o.emote(loopEmote); f.next = performance.now() + 2600; } else if (kind === 'think') o.emote('nod'); else if (kind === 'idle') o.emote('hello'); else if (kind === 'sleep') { o.set({ mood: 'idle' }); o.emote('surprise'); } genie.look(() => { const r = li.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.width / 2]; }, 1400); });
    li.addEventListener('pointerleave', () => { if (kind === 'sleep') o.set({ mood: 'sleep' }); });
    li.addEventListener('click', () => {
      const now = performance.now();
      f.clicks.push(now); while (f.clicks.length && now - f.clicks[0] > 1600) f.clicks.shift();
      if (kind === 'dizzy' && f.clicks.length >= 5) { f.clicks.length = 0; o.emote('dizzy'); return; }
      o.emote(loopEmote || (kind === 'dizzy' ? 'surprise' : 'happy'));
    });
    watch(li);
    return f;
  });
  function facesFrame(now) {
    for (const f of faces) {
      if (!visible.has(f.li)) continue;
      const { g, w, h, r } = fit(f.cv);
      if (mouse.at) f.o.mouse([mouse.x - r.left, mouse.y - r.top]);
      if (f.loopEmote && now > f.next && !reduce) { f.o.emote(f.loopEmote); f.next = now + 2600 + Math.random() * 600; }
      g.clearRect(0, 0, w, h);
      f.o.draw(g, w / 2, h / 2, w / 19 * 0.92, now);
    }
  }

  /* ================================================================== small orbs: footer */
  const footCv = $('.foot-orb'), footOrb = G.createOrb({ sleepAfter: 0, glow: 0.7, mood: 'sleep' });
  watch(footCv);
  footCv.addEventListener('pointerenter', () => { footOrb.set({ mood: 'idle' }); footOrb.emote('surprise'); });
  footCv.addEventListener('pointerleave', () => setTimeout(() => footOrb.set({ mood: 'sleep' }), 1600));
  function smallFrame(now) {
    if (visible.has(footCv)) { const { g, w, h } = fit(footCv); g.clearRect(0, 0, w, h); footOrb.draw(g, w / 2, h / 2, w / 19, now); }
  }

  /* ================================================================== GitHub Releases (links also work without the API) */
  const card = $('#dl-card');
  const fmtSize = (b) => (b / 1048576).toFixed(b > 104857600 ? 0 : 1) + ' MB';
  function fmtDate(s) {
    const d = new Date(s); if (isNaN(d)) return '';
    const y = d.getFullYear(), now = new Date().getFullYear();
    return `${y !== now ? y + ' 年 ' : ''}${d.getMonth() + 1} 月 ${d.getDate()} 日发布`;
  }
  // Verified release snapshot for visitors sharing a rate-limited GitHub API address.
  const published = {
    tag_name: 'v1.0.0', published_at: '2026-12-30T09:57:39Z',
    assets: [{name: 'OpenGenie-1.0.0.dmg', state: 'uploaded', size: 43333317,
      digest: 'sha256:406d140e2e4710059dfebde594938978c01e66ad422116046a077bca25e858f8'}]
  };
  function displayRelease(release, source) {
    const version = /^v?(\d+\.\d+\.\d+)$/.exec(release.tag_name)?.[1];
    const asset = release.assets?.find(a => a.name === `OpenGenie-${version}.dmg` && a.state === 'uploaded');
    if (!version || !asset || release.draft || release.prerelease) return false;
    $$('[data-ver]').forEach(el => { el.textContent = version; el.hidden = false; });
    $('[data-size]').textContent = asset.size ? fmtSize(asset.size) : '';
    $('[data-date]').textContent = fmtDate(release.published_at);
    $('[data-notes]').textContent = release.body || '';
    $('.notes-box').hidden = !release.body;
    if (/^sha256:[a-f0-9]{64}$/.test(asset.digest)) {
      $('[data-sha]').textContent = asset.digest.slice(7);
      $('.dl-sha').hidden = false;
    }
    $$('.dl-link').forEach(a => {
      a.href = `https://github.com/tankgit/OpenGenie/releases/tag/${release.tag_name}`;
      $('.btn-label', a).textContent = `下载 macOS 版 ${version} ↗`;
    });
    card.dataset.source = source;
    card.dataset.state = 'ready';
    return true;
  }
  async function loadLatest() {
    try {
      const res = await fetch(RELEASE_API, {credentials: 'omit', signal: AbortSignal.timeout(6000)});
      if (res.ok && displayRelease(await res.json(), 'api')) return;
      // If the release was withdrawn, never advertise the saved DMG.
      if (!res.ok && res.status !== 404) throw new Error();
    } catch {
      displayRelease(published, 'snapshot');
      return;
    }
    card.dataset.state = 'fallback';
    $('.dl-err').textContent = '当前没有可用的 macOS 安装包。可在 GitHub 查看源码和构建说明。';
    const hero = $('.hero .dl-link');
    hero.href = 'https://github.com/tankgit/OpenGenie';
    $('.btn-label', hero).textContent = '查看源码 ↗';
  }
  loadLatest();
  $('[data-copy]').addEventListener('click', async (e) => {
    const b = e.currentTarget;
    try { await navigator.clipboard.writeText($('[data-sha]').textContent); b.textContent = '已复制'; }
    catch { b.textContent = '复制失败'; }
    setTimeout(() => { b.textContent = '复制'; }, 1600);
  });

  /* ================================================================== section moments */
  let greeted = false, waved = false, aliveSeen = false;
  const sec = (id) => $('#' + id);
  new IntersectionObserver((es) => es.forEach((e) => {
    if (!e.isIntersecting) return;
    if (e.target.id === 'alive' && !aliveSeen) { aliveSeen = true; setTimeout(() => genie.emote('wiggle'), 400); }
  }), { threshold: 0.35 }).observe(sec('alive'));

  /* ================================================================== the frame loop */
  let last = performance.now();
  function frame(now) {
    const dt = Math.min(0.05, (now - last) / 1000); last = now;
    const d = dpr();
    sg.setTransform(d, 0, 0, d, 0, 0);
    sg.clearRect(0, 0, W, H);

    // ---- where Genie should be, and a sprung flight there
    const tgt = journey();
    if (!pos.init || reduce) { pos.x = tgt.x; pos.y = tgt.y; pos.lc = Math.log(tgt.cell); pos.init = true; }
    else {
      const k = 95, c = 17.5;
      pos.vx += ((tgt.x - pos.x) * k - pos.vx * c) * dt; pos.vy += ((tgt.y - pos.y) * k - pos.vy * c) * dt;
      pos.vl += ((Math.log(tgt.cell) - pos.lc) * k - pos.vl * c) * dt;
      pos.x += pos.vx * dt; pos.y += pos.vy * dt; pos.lc += pos.vl * dt;
    }
    if (!Number.isFinite(pos.x + pos.y + pos.lc + pos.vx + pos.vy + pos.vl)) {
      console.warn('genie: bad position', JSON.stringify(tgt), JSON.stringify(pos), dt);
      Object.assign(pos, { x: tgt.x, y: tgt.y, lc: Math.log(tgt.cell), vx: 0, vy: 0, vl: 0 });
    }
    const cell = Math.exp(pos.lc), speed = Math.hypot(pos.vx, pos.vy);
    const big = clamp((cell - 4) / 4, 0, 1);
    const ink = onFrost(pos.y) ? 1 : 0;
    const away = Math.max(heroP, atCta);
    genie.set({ hands: big > 0.5 && away > 0.6 ? 1 : 0, ring: away > 0.6 ? big * 0.6 : 0, ink });
    document.body.classList.toggle('on-frost', onFrost(30));
    document.body.classList.toggle('past-hero', wordEl.getBoundingClientRect().bottom < 70);

    // ---- dust trail while flying
    if (speed > 700 && now - lastTrail > 16 && !reduce) {
      lastTrail = now;
      sdust.add({ x: pos.x + (Math.random() - 0.5) * cell * 6, y: pos.y + (Math.random() - 0.5) * cell * 6, tx: pos.x, ty: pos.y, vx: -pos.vx * 0.1, vy: -pos.vy * 0.1,
        k: 0, c: 3, size: Math.max(2, cell * 0.6), a: 0.8, ta: 0, die: true, glow: 0.7, col: [C.ion, C.tide, C.orchid, C.ember][Math.floor(Math.random() * 4)] });
    }

    // ---- wordmark (hero only)
    const wr = wordEl.getBoundingClientRect();
    if (wordBorn && wr.bottom > -20 && wr.top < H + 20) {
      const lx = mouse.x - wr.left, ly = mouse.y - wr.top, t = now / 1000, oVis = smooth(clamp((heroP - 0.06) * 5, 0, 1));
      wdust.ps.forEach((p, i) => {
        let ox = 0, oy = 0;
        if (mouse.at) { const dx = p.bx - lx, dy = p.by - ly, dd = Math.hypot(dx, dy), R = wcell * 4.5; if (dd < R && dd > 0.1) { const f = (1 - dd / R) ** 2 * wcell * 1.6; ox = dx / dd * f; oy = dy / dd * f; } }
        p.tx = p.bx + ox; p.ty = p.by + oy;
        if (p.o) p.ta = oVis * (0.82 + 0.18 * Math.sin(t * 1.3 + i * 0.37));
        else if (performance.now() - p.born > p.delay + 600) p.ta = 0.82 + 0.18 * Math.sin(t * 1.3 + i * 0.37);
      });
      wdust.step(dt, now);
      wdust.draw(sg, wr.left, wr.top);
    }

    // ---- Genie itself
    orb = genie.draw(sg, pos.x, pos.y, cell, now);

    // ---- reticles and trail on top
    for (const ret of reticles) { if (ret.el.isConnected) { const r = ret.el.getBoundingClientRect(); const pts = cornerCells(r); ret.ps.forEach((p, i) => { const q = pts[i]; if (q) { p.tx = q[0]; p.ty = q[1]; } }); if (ret.badge) ret.badge = [r.left - 6, r.top - 6]; } }
    sdust.step(dt, now);
    sdust.draw(sg);
    for (const ret of reticles) if (ret.n && ret.badge) {
      const rows = G.bitmap(String(ret.n)), c2 = 3, [bx, by] = ret.badge;
      sg.fillStyle = 'rgba(8,8,12,.85)'; sg.fillRect(bx - 4, by - 30, 5 * c2 + 8, 7 * c2 + 8);
      sg.fillStyle = '#5ee6c8';
      for (const [x, y] of G.cells(rows)) sg.fillRect(bx + x * c2, by - 26 + y * c2, c2 - 0.5, c2 - 0.5);
    }

    // ---- the subtitle hangs under Genie; the hit area sits on it
    const me = mist.el;
    if (mist.on) {
      const mw = me.offsetWidth, mh = me.offsetHeight;
      const below = orb.y + orb.r * (big > 0.5 ? 1.55 : 1.4) + 10;
      let mx = clamp(orb.x - mw / 2, 12, W - mw - 12), my = below + mh > H - 10 ? orb.y - orb.r * 1.4 - mh - 10 : below;
      if (atCta > 0.5 || heroP < 0.3) my = orb.y - orb.r * 1.35 - mh - 6;   // above it, off the letters and the copy
      me.style.transform = `translate(${mx.toFixed(1)}px, ${my.toFixed(1)}px)`;
    }
    const hs = orb.r * 2.3;
    hit.style.width = hit.style.height = hs + 'px';
    hit.style.transform = `translate(${(orb.x - hs / 2).toFixed(1)}px, ${(orb.y - hs / 2).toFixed(1)}px)`;

    auraFrame();
    auraScreenFrame(now);
    dustDocFrame(now, dt);
    if (visible.has(mistDemoEl.parentElement)) mistLoop();
    glassFrame(now, dt);
    facesFrame(now);
    smallFrame(now);

    // ---- moments
    if (!greeted && wordBorn && now - bornAt > 1500) { greeted = true; genie.emote('hello'); say('你好，我是 Genie。', { hold: 1300 }).then(() => { if (!pointing && !mist.typing && heroP < 0.3) say(touchOnly ? '戳我一下，跟我说句话。' : '按住 ⌥，指给我看页面上的任何东西。', { hold: 3200 }); }); }
    // a feature scene has its own Genie talking: the page's one keeps quiet while it is on screen
    if (saying && heroP > 0.6 && atCta < 0.5 && !mist.typing && document.querySelector('.scene .scene-mist.on')) { mist.hush(); saying = null; }
    if (!waved && atCta > 0.96 && Math.abs(pos.vy) < 40) { waved = true; genie.emote('wave'); say('准备好了，就带我回家吧。', { hold: 2600 }); }
    if (atCta < 0.2) waved = false;

    requestAnimationFrame(frame);
  }
  let bornAt = 1e12;
  window.__genie = { genie, pos, wdust, sdust, get orb() { return orb; } };   // for poking at it from the console
  requestAnimationFrame((t) => {
    last = t;
    requestAnimationFrame(frame);
    // one orchestrated load moment: the wordmark pours out of the orb
    setTimeout(() => { bornWordmark(); bornAt = performance.now(); }, reduce ? 0 : 650);
  });
  document.fonts && document.fonts.ready.then(() => layoutWordmark());
})();
