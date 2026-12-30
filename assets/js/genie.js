/* OpenGenie site — Genie's body, its dust and its pixel font.
   The orb is the same creature as on the desktop (docs/02 §5.7) and in the settings window (apps/macos/web/settings.js):
   51 pixels on a disc, two cut-out eyes, no mouth. Here it is a renderer you can draw anywhere on a 2D canvas:
   at any size, in light mode (luminous pixels on dark ground) or ink mode (dark pixels on light ground, 02 §3.1). */
(() => {
  'use strict';

  const C = {
    ion: [124, 140, 255], tide: [94, 230, 200], orchid: [196, 139, 255], ember: [255, 180, 138],
    grey: [118, 120, 138], danger: [255, 107, 107], white: [255, 255, 255], void: [9, 9, 14],
    ink: [29, 27, 58], frost: [236, 238, 244],
  };
  const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
  const rgba = (c, a) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`;
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const ease = (t) => 1 - Math.pow(1 - clamp(t, 0, 1), 3.4);          // ease.emerge
  const smooth = (t) => { t = clamp(t, 0, 1); return t * t * (3 - 2 * t); };

  /* ------------------------------------------------------------ pixel font (5×7, from PixelArt.swift) */
  const GLYPHS = {
    '0': ['.XXX.', 'X...X', 'X..XX', 'X.X.X', 'XX..X', 'X...X', '.XXX.'], '1': ['..X..', '.XX..', '..X..', '..X..', '..X..', '..X..', '.XXX.'],
    '2': ['.XXX.', 'X...X', '....X', '...X.', '..X..', '.X...', 'XXXXX'], '3': ['XXXXX', '...X.', '..X..', '...X.', '....X', 'X...X', '.XXX.'],
    '4': ['...X.', '..XX.', '.X.X.', 'X..X.', 'XXXXX', '...X.', '...X.'], '5': ['XXXXX', 'X....', 'XXXX.', '....X', '....X', 'X...X', '.XXX.'],
    '6': ['..XX.', '.X...', 'X....', 'XXXX.', 'X...X', 'X...X', '.XXX.'], '7': ['XXXXX', '....X', '...X.', '..X..', '.X...', '.X...', '.X...'],
    '8': ['.XXX.', 'X...X', 'X...X', '.XXX.', 'X...X', 'X...X', '.XXX.'], '9': ['.XXX.', 'X...X', 'X...X', '.XXXX', '....X', '...X.', '.XX..'],
    A: ['.XXX.', 'X...X', 'X...X', 'XXXXX', 'X...X', 'X...X', 'X...X'], B: ['XXXX.', 'X...X', 'X...X', 'XXXX.', 'X...X', 'X...X', 'XXXX.'],
    C: ['.XXX.', 'X...X', 'X....', 'X....', 'X....', 'X...X', '.XXX.'], D: ['XXX..', 'X..X.', 'X...X', 'X...X', 'X...X', 'X..X.', 'XXX..'],
    E: ['XXXXX', 'X....', 'X....', 'XXXX.', 'X....', 'X....', 'XXXXX'], F: ['XXXXX', 'X....', 'X....', 'XXXX.', 'X....', 'X....', 'X....'],
    G: ['.XXX.', 'X...X', 'X....', 'X.XXX', 'X...X', 'X...X', '.XXXX'], H: ['X...X', 'X...X', 'X...X', 'XXXXX', 'X...X', 'X...X', 'X...X'],
    I: ['.XXX.', '..X..', '..X..', '..X..', '..X..', '..X..', '.XXX.'], J: ['..XXX', '...X.', '...X.', '...X.', '...X.', 'X..X.', '.XX..'],
    K: ['X...X', 'X..X.', 'X.X..', 'XX...', 'X.X..', 'X..X.', 'X...X'], L: ['X....', 'X....', 'X....', 'X....', 'X....', 'X....', 'XXXXX'],
    M: ['X...X', 'XX.XX', 'X.X.X', 'X.X.X', 'X...X', 'X...X', 'X...X'], N: ['X...X', 'X...X', 'XX..X', 'X.X.X', 'X..XX', 'X...X', 'X...X'],
    O: ['.XXX.', 'X...X', 'X...X', 'X...X', 'X...X', 'X...X', '.XXX.'], P: ['XXXX.', 'X...X', 'X...X', 'XXXX.', 'X....', 'X....', 'X....'],
    Q: ['.XXX.', 'X...X', 'X...X', 'X...X', 'X.X.X', 'X..X.', '.XX.X'], R: ['XXXX.', 'X...X', 'X...X', 'XXXX.', 'X.X..', 'X..X.', 'X...X'],
    S: ['.XXXX', 'X....', 'X....', '.XXX.', '....X', '....X', 'XXXX.'], T: ['XXXXX', '..X..', '..X..', '..X..', '..X..', '..X..', '..X..'],
    U: ['X...X', 'X...X', 'X...X', 'X...X', 'X...X', 'X...X', '.XXX.'], V: ['X...X', 'X...X', 'X...X', 'X...X', 'X...X', '.X.X.', '..X..'],
    W: ['X...X', 'X...X', 'X...X', 'X.X.X', 'X.X.X', 'X.X.X', '.X.X.'], X: ['X...X', 'X...X', '.X.X.', '..X..', '.X.X.', 'X...X', 'X...X'],
    Y: ['X...X', 'X...X', '.X.X.', '..X..', '..X..', '..X..', '..X..'], Z: ['XXXXX', '....X', '...X.', '..X..', '.X...', 'X....', 'XXXXX'],
    '!': ['..X..', '..X..', '..X..', '..X..', '..X..', '.....', '..X..'], '?': ['.XXX.', 'X...X', '....X', '...X.', '..X..', '.....', '..X..'],
    '+': ['.....', '..X..', '..X..', 'XXXXX', '..X..', '..X..', '.....'], '-': ['.....', '.....', '.....', 'XXXXX', '.....', '.....', '.....'],
    '.': ['.....', '.....', '.....', '.....', '.....', '.....', '..X..'], ':': ['.....', '..X..', '.....', '.....', '.....', '..X..', '.....'],
    '/': ['....X', '....X', '...X.', '..X..', '.X...', 'X....', 'X....'], ' ': ['...', '...', '...', '...', '...', '...', '...'],
    '✓': ['.......', '......X', '.....X.', 'X...X..', '.X.X...', '..X....', '.......'],
    '✕': ['.....', 'X...X', '.X.X.', '..X..', '.X.X.', 'X...X', '.....'],
    '⌘': ['XX...XX', 'X.X.X.X', '.XXXXX.', '..X.X..', '.XXXXX.', 'X.X.X.X', 'XX...XX'],
    '⌥': ['.......', 'XX...XX', '..X....', '...X...', '....X..', '.....XX', '.......'],
    '⇧': ['...X...', '..X.X..', '.X...X.', 'XXX.XXX', '..X.X..', '..X.X..', '..XXX..'],
    '⌃': ['.......', '...X...', '..X.X..', '.X...X.', 'X.....X', '.......', '.......'],
    '⎋': ['XXX....', 'XX.....', 'X.X....', '...X...', '....X..', '.....X.', '.......'],
    '→': ['.......', '....X..', '.....X.', 'XXXXXXX', '.....X.', '....X..', '.......'],
    '↓': ['..X..', '..X..', '..X..', '..X..', 'X.X.X', '.XXX.', '..X..'],
  };
  /** Lays `text` out on one line of 7-row glyphs with one blank column between glyphs. */
  function bitmap(text) {
    const rows = ['', '', '', '', '', '', ''];
    let first = true;
    for (const ch of String(text)) {
      const g = GLYPHS[ch.toUpperCase()] || GLYPHS[ch];
      if (!g) continue;
      const w = Math.max(...g.map((r) => r.length));
      for (let i = 0; i < 7; i++) rows[i] += (first ? '' : '.') + g[i].padEnd(w, '.');
      first = false;
    }
    return rows;
  }
  /** Lit cells of a bitmap as [col, row] pairs. */
  function cells(rows) {
    const out = [];
    rows.forEach((r, y) => [...r].forEach((ch, x) => { if (ch === 'X') out.push([x, y]); }));
    return out;
  }
  /** A crisp pixel-text canvas (for keycaps, version numbers, small marks). */
  function pixelText(text, { cell = 3, color = '#fff', gap = 0.16 } = {}) {
    const rows = bitmap(text), d = Math.max(1, Math.round(devicePixelRatio || 1));
    const w = rows[0].length, cv = document.createElement('canvas');
    cv.width = Math.max(1, w * cell * d); cv.height = 7 * cell * d;
    cv.style.width = w * cell + 'px'; cv.style.height = 7 * cell + 'px';
    const g = cv.getContext('2d'), s = cell * d, inset = s * gap / 2;
    g.fillStyle = color;
    for (const [x, y] of cells(rows)) g.fillRect(x * s + inset, y * s + inset, s - 2 * inset, s - 2 * inset);
    cv.className = 'pxt'; cv.setAttribute('aria-hidden', 'true');
    return cv;
  }

  /* ------------------------------------------------------------ glow sprites */
  const sprites = new Map();
  function glowSprite(col) {
    const key = col.map((v) => v | 0).join(',');
    let s = sprites.get(key);
    if (s) return s;
    s = document.createElement('canvas'); s.width = s.height = 64;
    const g = s.getContext('2d'), gr = g.createRadialGradient(32, 32, 0, 32, 32, 32);
    gr.addColorStop(0, rgba(col, 0.55)); gr.addColorStop(0.25, rgba(col, 0.22)); gr.addColorStop(1, rgba(col, 0));
    g.fillStyle = gr; g.fillRect(0, 0, 64, 64);
    sprites.set(key, s);
    return s;
  }

  /* ------------------------------------------------------------ the orb */
  const DISC = [];
  for (let dy = -4; dy <= 4; dy++) for (let dx = -4; dx <= 4; dx++) if (dx * dx + dy * dy <= 20) DISC.push([dx, dy]);
  const EYES = {
    open: [[0, -1], [0, 0]], wide: [[0, -2], [0, -1], [0, 0]], closed: [[-1, 0], [0, 0], [1, 0]],
    happy: [[-1, 0], [0, -1], [1, 0]], sad: [[-1, -1], [0, 0], [1, 0]], tight: [[-1, -1], [0, 0], [-1, 1]],
    dot: [[0, 0]], x: [[-1, -1], [1, -1], [0, 0], [-1, 1], [1, 1]],
  };
  const DUR = { hello: 1.3, happy: 1.4, nod: 0.6, shake: 1.3, oops: 0.8, surprise: 0.7, wiggle: 0.9, look: 2.4, dizzy: 1.8,
    wave: 1.6, tilt: 1.3, proud: 1.2 };

  /**
   * A Genie. Call `draw(g, cx, cy, cell, now)` every frame (device pixels; one body cell = `cell` px, body radius ≈ 4.6 cells).
   * Moods: idle | think | work | confirm | listen | talk | sleep | blind | error. Hands / ring are optional props.
   */
  function createOrb(opts = {}) {
    const st = Object.assign({ mood: 'idle', hands: 0, ring: 0, ink: 0, sleepAfter: 50000, glow: 1 }, opts);
    let last = 0, lastInput = performance.now(), sleepy = false;
    let gaze = [0, 0], blinkAt = 0, blinkStart = -1e9, emote = null, emoteT = 0;
    let lookPt = null, lookUntil = 0, mouse = null, mouseAt = -1e9, glance = [0, 0], glanceAt = 0;
    let hear = 0, hearRaw = 0, hearAt = 0, talkAmt = 0, busyAmt = 0, blindAmt = 0, ringAmt = st.ring, handsAmt = st.hands, inkAmt = st.ink;
    let over = false, overAt = 0, pet = 0, heartAt = 0, hue = C.ion.slice(), lastC = [0, 0, 1];
    const talks = [], parts = [];

    function speech(t) {
      for (const w of talks) if (t >= w.start && t < w.end) {
        const x = t - w.start, left = w.end - t, ramp = Math.min(1, x / 0.1, left / 0.15);
        const syl = Math.pow(Math.abs(Math.sin(Math.PI * 4.4 * x + w.seed)), 1.4);
        return ramp * (0.2 + 0.8 * syl * (0.7 + 0.3 * Math.sin(x * 1.9 + w.seed * 3)));
      }
      return null;
    }
    function spawn(kind, n, col) {
      for (let i = 0; i < n; i++) {
        const a = kind === 'heart' ? -Math.PI / 2 + (Math.random() - 0.5) * 1.2 : Math.random() * Math.PI * 2;
        const sp = kind === 'heart' ? 1.6 + Math.random() : 3 + Math.random() * 3.5;
        parts.push({ kind, x: Math.cos(a) * 4.2, y: Math.sin(a) * 4.2 - (kind === 'heart' ? 2 : 0), vx: Math.cos(a) * sp, vy: Math.sin(a) * sp,
          life: 0, max: kind === 'heart' ? 1.6 : 0.9 + Math.random() * 0.4, col: col || [C.tide, C.ion, C.orchid, C.ember][i % 4] });
      }
    }
    function touch(now) { lastInput = now; if (sleepy) { sleepy = false; play('surprise'); } }
    function play(name) {
      emote = name; emoteT = performance.now() / 1000;
      if (name === 'hello' || name === 'happy' || name === 'proud') spawn('spark', 10);
    }
    function towards(p) {
      const [cx, cy, cell] = lastC, dx = p[0] - cx, dy = p[1] - cy, l = Math.hypot(dx, dy);
      if (l < 1) return [0, 0];
      const m = clamp(l / (cell * 19 * 0.55 + 260), 0, 1);
      return [dx / l * m, dy / l * m * 0.85];
    }

    function draw(g, cx0, cy0, cell, now) {
      const t = now / 1000, dt = Math.min(0.05, last ? (now - last) / 1000 : 0.016);
      last = now;
      lastC = [cx0, cy0, cell];

      // ---- inputs
      if (now - hearAt > 180) hearRaw = 0;
      hear += (hearRaw - hear) * (1 - Math.exp(-dt / (hearRaw > hear ? 0.03 : 0.25)));
      while (talks.length && talks[0].end < t - 1) talks.shift();
      const env = speech(t);
      talkAmt += ((env != null || st.mood === 'talk' ? 1 : 0) - talkAmt) * Math.min(1, dt * 7);
      const e = (env != null ? env : st.mood === 'talk' ? autoTalk(t) : 0) * talkAmt;
      const listenMood = st.mood === 'listen';
      const hearLvl = listenMood ? 0.35 + 0.45 * Math.abs(Math.sin(t * 2.3) * Math.sin(t * 5.1 + 1)) : hear;
      ringAmt += (Math.max(st.ring, listenMood ? 1 : 0) - ringAmt) * Math.min(1, dt * 4);
      handsAmt += (st.hands - handsAmt) * Math.min(1, dt * 5);
      inkAmt += (st.ink - inkAmt) * Math.min(1, dt * 5);
      busyAmt += ((st.mood === 'think' ? 1 : 0) - busyAmt) * Math.min(1, dt * 5);
      blindAmt += ((st.mood === 'blind' ? 1 : 0) - blindAmt) * Math.min(1, dt * 4);
      if (!sleepy && st.sleepAfter && now - lastInput > st.sleepAfter && !emote && talkAmt < 0.01) sleepy = true;
      const asleep = sleepy || st.mood === 'sleep';
      pet += ((over && now - overAt > 450 && !asleep ? 1 : 0) - pet) * Math.min(1, dt * 4);
      if (pet > 0.6 && now > heartAt) { spawn('heart', 1, C.ember); heartAt = now + 650; }

      // ---- pose
      const pose = { x: 0, y: 0, sx: 1, sy: 1, rot: 0 };
      const breath = 0.5 + 0.5 * Math.sin(t * 2 * Math.PI / (asleep ? 6.5 : 4.2));
      pose.sx = pose.sy = 1 + 0.03 * breath;
      let eye = asleep ? 'closed' : st.mood === 'error' ? 'sad' : st.mood === 'work' ? 'dot' : 'open';
      if (st.mood === 'confirm') { pose.rot += 0.18; eye = 'wide'; }
      if (busyAmt > 0.5) pose.rot += 0.06 * Math.sin(t * 1.3);
      const listening = ringAmt > 0.5 && hearLvl > 0.22;
      if (listening && eye === 'open') eye = 'wide';
      pose.y += 0.35 * hearLvl * ringAmt;
      pose.sx += 0.06 * e; pose.sy += 0.08 * e; pose.y -= 0.45 * e;
      if (pet > 0.5) { eye = 'happy'; pose.sx *= 1 + 0.03 * pet; pose.sy *= 1 - 0.03 * pet; }
      if (asleep) pose.y += 0.25;
      if (st.mood === 'work') pose.y += 0.12 * Math.sin(t * 5);

      let want = null, waveArm = 0;
      if (emote) {
        const s = t - emoteT, D = DUR[emote] || 1;
        if (s > D) emote = null;
        else switch (emote) {
          case 'hello': case 'happy': {
            const hgt = emote === 'hello' ? 1.2 : 0.9;
            if (s < 0.42) pose.y -= hgt * Math.sin(Math.PI * s / 0.42);
            else if (s < 0.62) { const k = Math.sin(Math.PI * (s - 0.42) / 0.2); pose.sx *= 1 + 0.14 * k; pose.sy *= 1 - 0.16 * k; }
            if (s > 0.05 && s < D - 0.1) eye = 'happy';
            if (emote === 'hello') waveArm = Math.sin(s * 14) * (s < D - 0.2 ? 1 : 0);
            break;
          }
          case 'nod': pose.y += 0.35 * Math.max(0, Math.sin(s / 0.6 * 4 * Math.PI)); want = [0, 1]; break;
          case 'shake': if (s < 0.75) pose.x += 0.45 * Math.sin(s / 0.75 * 6 * Math.PI) * (1 - s / 0.75); eye = 'sad'; break;
          case 'oops': { const k = s < 0.18 ? s / 0.18 : Math.max(0, 1 - (s - 0.18) / 0.5); pose.sx *= 1 + 0.16 * k; pose.sy *= 1 - 0.2 * k; if (s < 0.65) eye = 'tight'; break; }
          case 'surprise': { const k = s < 0.1 ? s / 0.1 : Math.max(0, 1 - (s - 0.1) / 0.5); pose.sx *= 1 + 0.12 * k; pose.sy *= 1 + 0.12 * k; pose.y -= 0.35 * k; eye = 'wide'; break; }
          case 'wiggle': pose.rot += 0.16 * Math.sin(s / 0.9 * 4 * Math.PI) * (1 - s / 0.9); break;
          case 'look': want = [s < 1.0 ? -1 : s < 2.0 ? 1 : 0, 0]; break;
          case 'dizzy': pose.rot += 0.28 * Math.sin(s * 9) * (1 - s / D); pose.x += 0.3 * Math.cos(s * 9) * (1 - s / D); eye = 'x'; break;
          case 'wave': waveArm = Math.sin(s * 13); if (s > 0.1 && s < D - 0.1) eye = 'happy'; break;
          case 'tilt': pose.rot += 0.22 * Math.min(1, s / 0.2) * (s > D - 0.25 ? (D - s) / 0.25 : 1); eye = 'wide'; break;
          case 'proud': { const k = Math.sin(Math.PI * Math.min(1, s / D)); pose.sx *= 1 + 0.1 * k; pose.sy *= 1 + 0.1 * k; pose.y -= 0.25 * k; eye = 'happy'; break; }
        }
      }
      const bs = now - blinkStart;
      if (!asleep && now >= blinkAt) { blinkStart = now; blinkAt = now + (Math.random() < 0.2 ? 260 : 2400 + Math.random() * 3800); }
      const blink = !asleep && bs < 150 && (eye === 'open' || eye === 'wide') ? Math.sin(Math.PI * bs / 150) : 0;

      // ---- gaze: the eyes glide, they don't jump
      if (!want) {
        if (asleep) want = [0, 0.3];
        else if (lookPt && now < lookUntil) want = towards(typeof lookPt === 'function' ? lookPt() : lookPt);
        else if (busyAmt > 0.5) want = [Math.sin(t * 0.95) > 0 ? 0.9 : -0.9, -0.9];
        else if (st.mood === 'work') want = [0.8, 0.7];
        else if (over) want = [0, 0.15];
        else if (mouse && now - mouseAt < 5000) want = towards(mouse);
        else {
          if (now > glanceAt) { glance = Math.random() < 0.55 ? [0, 0] : [Math.random() * 1.6 - 0.8, Math.random() * 0.6 - 0.3]; glanceAt = now + 1600 + Math.random() * 3200; }
          want = glance;
        }
      }
      const k = Math.min(1, dt * 9);
      gaze[0] += (want[0] - gaze[0]) * k; gaze[1] += (want[1] - gaze[1]) * k;

      // ---- colour of the mood
      let tint = C.ion;
      if (st.mood === 'error') tint = C.danger;
      else if (st.mood === 'blind') tint = C.grey;
      else if (busyAmt > 0.5) tint = C.orchid;
      else if (st.mood === 'work') tint = C.tide;
      else if (st.mood === 'confirm' || talkAmt > 0.3) tint = C.ember;
      else if (listening) tint = C.tide;
      hue = mix(hue, tint, Math.min(1, dt * 3));
      const ink = inkAmt;

      // ---- draw
      const cx = cx0 + pose.x * cell, cy = cy0 + pose.y * cell;
      if (!Number.isFinite(cx + cy + cell)) return { x: cx0, y: cy0, r: 0 };
      if (st.glow) {
        const glow = g.createRadialGradient(cx, cy, 0, cx, cy, cell * 9);
        const a0 = (asleep ? 0.07 : 0.2 + 0.07 * breath + 0.12 * e + 0.12 * hearLvl * ringAmt) * (1 - 0.45 * ink) * st.glow;
        glow.addColorStop(0, rgba(hue, a0));
        glow.addColorStop(0.55, rgba(hue, (asleep ? 0.02 : 0.05) * st.glow));
        glow.addColorStop(1, rgba(hue, 0));
        g.fillStyle = glow; g.fillRect(cx - cell * 9, cy - cell * 9, cell * 18, cell * 18);
      }
      // ears: the listening ring
      if (ringAmt > 0.01) {
        const n = 30, lv = clamp((hearLvl - 0.12) / 0.6, 0, 1);
        for (let i = 0; i < n; i++) {
          const a = i / n * Math.PI * 2 + t * 0.22;
          const wob = 0.55 + 0.45 * Math.sin(4 * a + t * 6.5) * Math.cos(3 * a - t * 4.1);
          const r = (6.15 + 1.5 * lv * wob + 0.12 * Math.sin(t * 1.7 + i * 0.7)) * cell * (0.85 + 0.15 * ringAmt);
          const col = mix(mix(C.tide, C.ion, 0.25 * (1 - lv)), C.ink, ink * 0.55);
          const al = ringAmt * (0.16 + 0.12 * Math.max(0, Math.sin(t * 1.6 - i * 0.42)) + 0.55 * lv * wob);
          const s = cell * (0.3 + 0.12 * lv * wob);
          g.fillStyle = rgba(col, al);
          g.fillRect(cx + Math.cos(a) * r - s / 2, cy + Math.sin(a) * r - s / 2, s, s);
        }
      }
      // thinking: a comet of pixels
      if (busyAmt > 0.02) {
        const n = 12, R = 7.3 * cell;
        for (let i = 0; i < n; i++) {
          const a = i / n * Math.PI * 2 + t * 2.6, s = cell * 0.36;
          g.fillStyle = rgba(mix(C.orchid, C.ink, ink * 0.3), busyAmt * (i / n) * 0.9);
          g.fillRect(cx + Math.cos(a) * R - s / 2, cy + Math.sin(a) * R - s / 2, s, s);
        }
      }

      const cr = Math.cos(pose.rot), sr = Math.sin(pose.rot);
      const place = (x, y) => { const X = x * cell * pose.sx, Y = y * cell * pose.sy; return [cx + X * cr - Y * sr, cy + X * sr + Y * cr]; };
      const sq = (x, y, size, col) => { const [px, py] = place(x, y); g.fillStyle = col; g.fillRect(px - size / 2, py - size / 2, size, size); };

      // body: luminous on dark ground, ink on light ground (02 §3.1 adaptive ink)
      const size = cell * 0.86;
      for (const [dx, dy] of DISC) {
        let col = mix(C.ion, C.orchid, (dx + dy + 8) / 16);
        col = mix(col, hue, 0.35);
        if (asleep) col = mix(col, C.grey, 0.65);
        col = mix(col, C.white, Math.max(0, (-dx - dy) / 8) * 0.32 + 0.25 * e);
        if (ink > 0) col = mix(col, mix(C.ink, hue, 0.16 + 0.1 * Math.max(0, (-dx - dy) / 8)), ink);
        const rim = dx * dx + dy * dy > 15;
        sq(dx, dy, size, rgba(col, (asleep ? 0.62 : 1) * (rim ? 0.82 : 1)));
      }
      // ×× blindfold when it can't see
      if (blindAmt > 0.02) {
        for (let dx = -4; dx <= 4; dx++) for (const dy of [-1, 0]) if (dx * dx + dy * dy <= 20) sq(dx, dy, size * 1.02, rgba(ink > 0.5 ? [70, 70, 90] : [38, 38, 52], blindAmt));
      }
      // eyes: cut-outs (dark holes on light pixels, light holes on ink pixels)
      const hole = ink > 0.5 ? C.frost : C.void;
      const cellsE = blindAmt > 0.6 ? EYES.x : (EYES[eye] || EYES.open), gx = blindAmt > 0.6 ? 0 : gaze[0], gy = blindAmt > 0.6 ? 0 : gaze[1];
      for (const side of [-1, 1]) for (const [ex, ey] of cellsE) {
        const x = side * 2 + (side < 0 ? ex : -ex) + gx, y = ey + gy;
        const [px, py] = place(x, y);
        const hgt = size * 1.02 * (1 - 0.82 * blink), wdt = size * 1.02;
        g.fillStyle = blindAmt > 0.6 ? rgba(C.white, 0.85 * blindAmt) : rgba(hole, 0.96);
        g.fillRect(px - wdt / 2, py - hgt / 2 + (blink ? size * 0.4 * blink : 0), wdt, hgt);
      }
      if ((eye === 'open' || eye === 'wide') && !blink && blindAmt < 0.6 && ink < 0.5) for (const side of [-1, 1]) {
        const top = eye === 'wide' ? -2 : -1, [px, py] = place(side * 2 + gaze[0] + 0.22, top + gaze[1] - 0.22);
        g.fillStyle = 'rgba(255,255,255,.75)'; g.fillRect(px - size * 0.13, py - size * 0.13, size * 0.26, size * 0.26);
      }
      // hands
      if (handsAmt > 0.02) {
        const MITT = [[0, -1], [1, -1], [-1, 0], [0, 0], [1, 0]];
        for (const side of [-1, 1]) {
          const bob = 0.16 * Math.sin(t * 2 * Math.PI / 4.2 + (side > 0 ? 1.2 : 0));
          const lift = side > 0 ? -1.4 * Math.max(0, waveArm) - 0.9 * Math.abs(waveArm) : 0;
          const hx = side * (3.4 + 1.9 * handsAmt), hy = 3.25 + bob + lift - 0.6 * e - (st.mood === 'work' ? 0.5 * Math.abs(Math.sin(t * 5 + side)) : 0);
          let col = mix(mix(C.ion, C.orchid, 0.35), hue, 0.3);
          if (ink > 0) col = mix(col, mix(C.ink, hue, 0.2), ink);
          for (const [mx, my] of MITT) {
            const X = cx + (hx + side * mx) * cell, Y = cy + (hy + my) * cell;
            g.fillStyle = rgba(asleep ? mix(col, C.grey, 0.6) : col, handsAmt * 0.95);
            g.fillRect(X - size * 0.42, Y - size * 0.42, size * 0.84, size * 0.84);
          }
        }
      }
      // sound bars while it talks
      if (talkAmt > 0.02) {
        for (const side of [-1, 1]) for (let k2 = 0; k2 < 4; k2++) {
          const lvK = ((env != null ? speech(t - k2 * 0.07) : autoTalk(t - k2 * 0.07)) || 0) * talkAmt, hc = Math.round(lvK * (1 - 0.15 * k2) * 5);
          for (let j = -2; j <= 2; j++) {
            if (Math.abs(j) * 2 + 1 > Math.max(1, hc)) continue;
            const X = cx + side * (5.6 + k2 * 0.95 + (handsAmt > 0.5 ? 0.9 : 0)) * cell, Y = cy + j * 0.95 * cell, s = cell * 0.5;
            g.fillStyle = rgba(mix(C.ember, C.ink, ink * 0.35), talkAmt * (1 - 0.18 * k2) * (0.45 + 0.55 * lvK));
            g.fillRect(X - s / 2, Y - s / 2, s, s);
          }
        }
      }
      // particles: sparks and hearts
      for (let i = parts.length - 1; i >= 0; i--) {
        const p = parts[i];
        p.life += dt; if (p.life > p.max) { parts.splice(i, 1); continue; }
        p.x += p.vx * dt; p.y += p.vy * dt; p.vx *= 0.94; p.vy = p.vy * 0.94 + (p.kind === 'heart' ? -0.4 : 0.6) * dt;
        const a = Math.sin(Math.PI * p.life / p.max), X = cx + p.x * cell, Y = cy + p.y * cell, s = cell * 0.3;
        const pc = ink > 0.5 ? mix(p.col, C.ink, 0.35) : p.col;
        g.fillStyle = rgba(pc, a);
        if (p.kind === 'heart') for (const [hx2, hy2] of [[-1, 0], [1, 0], [-1.5, -0.7], [-0.5, -0.7], [0.5, -0.7], [1.5, -0.7], [0, 0.7]]) g.fillRect(X + hx2 * s - s / 2, Y + hy2 * s - s / 2, s * 0.9, s * 0.9);
        else { g.fillRect(X - s / 2, Y - s / 2, s, s); g.fillStyle = rgba(pc, a * 0.35); g.fillRect(X - s * 1.5, Y - s * 0.15, s * 3, s * 0.3); g.fillRect(X - s * 0.15, Y - s * 1.5, s * 0.3, s * 3); }
      }
      // dozing: a little pixel z drifting up
      if (asleep) {
        for (const off of [0, 1.6]) {
          const p = ((t + off) % 3.2) / 3.2, zx = cx + cell * (4.4 + p * 1.2), zy = cy - cell * (4.2 + p * 2.6), z = cell * 0.3;
          g.fillStyle = ink > 0.5 ? `rgba(29,27,58,${0.5 * Math.sin(Math.PI * p)})` : `rgba(210,210,230,${0.55 * Math.sin(Math.PI * p)})`;
          for (const [x, y] of [[0, 0], [1, 0], [2, 0], [1, 1], [0, 2], [1, 2], [2, 2]]) g.fillRect(zx + x * z, zy + y * z, z * 0.86, z * 0.86);
        }
      }
      return { x: cx, y: cy, r: cell * 4.6 };
    }
    // a speech envelope for a mood that just "keeps talking" (the gallery)
    function autoTalk(t) {
      const ph = t % 2.6;
      if (ph > 2.0) return 0;
      return Math.pow(Math.abs(Math.sin(Math.PI * 4.4 * ph)), 1.4) * (0.6 + 0.4 * Math.sin(ph * 2.3));
    }

    return {
      draw,
      set(p) { Object.assign(st, p); },
      get state() { return st; },
      get asleep() { return sleepy || st.mood === 'sleep'; },
      get busy() { return !!emote; },
      hear(l) { hearRaw = l; hearAt = performance.now(); if (l > 0.3) touch(hearAt); },
      talk(seconds) { const t = performance.now() / 1000; talks.push({ start: t, end: t + seconds, seed: Math.random() * 6 }); touch(performance.now()); },
      hush() { talks.length = 0; },
      emote(n) { touch(performance.now()); play(n); },
      look(target, ms = 1600) {
        if (!target) { lookUntil = 0; return; }
        lookPt = target; lookUntil = performance.now() + ms; touch(performance.now());
      },
      mouse(p) { const now = performance.now(); mouse = p; mouseAt = now; touch(now); },
      hover(on) { if (on && !over) overAt = performance.now(); over = on; },
      touch() { touch(performance.now()); },
      wake() { touch(performance.now()); },
      sleep() { sleepy = true; },
    };
  }

  /* ------------------------------------------------------------ dust: sprung pixels (spring.dust k=170, c=20) */
  function createDust() {
    const ps = [];
    function add(p) {
      const q = Object.assign({ x: 0, y: 0, vx: 0, vy: 0, tx: 0, ty: 0, col: C.ion, size: 4, a: 1, ta: 1, delay: 0, k: 170, c: 20,
        glow: 1, born: performance.now(), die: false, curl: (Math.random() - 0.5) * 2 }, p);
      ps.push(q);
      return q;
    }
    function step(dt, now) {
      for (let i = ps.length - 1; i >= 0; i--) {
        const p = ps[i];
        if (now - p.born < p.delay) continue;
        const ax = (p.tx - p.x) * p.k - p.vx * p.c, ay = (p.ty - p.y) * p.k - p.vy * p.c;
        // a little sideways drift while flying (curl-ish), so a stream reads as one gust
        const sp = Math.hypot(p.vx, p.vy);
        p.vx += (ax + -p.vy * p.curl * 1.6) * dt; p.vy += (ay + p.vx * p.curl * 1.6) * dt;
        if (sp > 4000) { p.vx *= 4000 / sp; p.vy *= 4000 / sp; }
        p.x += p.vx * dt; p.y += p.vy * dt;
        p.a += (p.ta - p.a) * Math.min(1, dt * (p.die ? 5 : 8));
        if (p.die && p.a < 0.02) ps.splice(i, 1);
      }
    }
    function draw(g, ox = 0, oy = 0, scale = 1) {
      const now = performance.now();
      for (const p of ps) {
        if (now - p.born < p.delay || p.a < 0.01) continue;
        const x = ox + p.x * scale, y = oy + p.y * scale, s = p.size * scale;
        const sp = Math.hypot(p.vx, p.vy) * scale;
        if (p.glow > 0) {
          const gs = s * 4.2;
          g.globalAlpha = p.a * p.glow;
          g.drawImage(glowSprite(p.col), x - gs / 2, y - gs / 2, gs, gs);
        }
        g.globalAlpha = p.a;
        g.fillStyle = p.fill || rgba(mix(p.col, C.white, 0.35), 1);
        if (sp > 260) {    // stretched along the velocity while flying (≤ 3×)
          const ang = Math.atan2(p.vy, p.vx), len = Math.min(3, 1 + sp / 900);
          g.save(); g.translate(x, y); g.rotate(ang); g.fillRect(-s * len / 2, -s * 0.38, s * len, s * 0.76); g.restore();
        } else g.fillRect(x - s / 2, y - s / 2, s, s);
      }
      g.globalAlpha = 1;
    }
    return { ps, add, step, draw, clear() { ps.length = 0; }, release() { ps.forEach((p) => { p.die = true; p.ta = 0; }); } };
  }

  /* ------------------------------------------------------------ mist: the subtitle that hugs the words (apps/macos/web/genie-ui.css)
     Words fade in one by one while a near-opaque ribbon grows under them, then the line evaporates. */
  function createMist(el) {
    const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const content = el.querySelector('.content'), band = el.querySelector('.band');
    let timers = [], token = 0;
    const later = (fn, ms) => timers.push(setTimeout(fn, ms));
    function stop() { timers.forEach(clearTimeout); timers = []; token++; }
    function fitBand(spans, startW) {
      let l = 1e9, t = 1e9, r = -1e9, b = -1e9;
      for (const s of spans) { const x = s.offsetLeft, y = s.offsetTop; l = Math.min(l, x); t = Math.min(t, y); r = Math.max(r, x + s.offsetWidth); b = Math.max(b, y + s.offsetHeight); }
      if (r < l) return;
      const instant = startW != null;
      if (instant) band.style.transition = 'none';
      band.style.left = content.offsetLeft + l - 13 + 'px'; band.style.top = content.offsetTop + t - 6 + 'px';
      band.style.width = (instant ? startW : r - l + 26) + 'px'; band.style.height = b - t + 12 + 'px';
      if (instant) { void band.offsetWidth; band.style.transition = ''; }
    }
    function say(text, { hold = 2600, rate = 78 } = {}) {
      stop(); const my = token;
      el.classList.remove('evap', 'typing', 'cut'); el.classList.add('on');
      content.textContent = '';
      const chars = [...text], kw = new Set();
      for (const m of text.matchAll(/\d+(?:\.\d+)?\s?[%万]?|⌥|⇧|Option|Esc/g)) { const s = [...text.slice(0, m.index)].length; for (let i = 0; i < [...m[0]].length; i++) kw.add(s + i); }
      const spans = chars.map((ch, i) => { const s = document.createElement('span'); s.className = 'g' + (kw.has(i) ? ' kw' : ''); s.textContent = ch; content.appendChild(s); return s; });
      fitBand(spans.slice(0, 1), 0);
      let tt = 140; const shown = [];
      spans.forEach((s) => {
        later(() => { if (my !== token) return; s.classList.add('on'); shown.push(s); fitBand(shown); }, tt);
        tt += /[，。、！？,.!?…：]/.test(s.textContent) ? rate * 2.8 : rate;
      });
      return {
        seconds: tt / 1000,
        done: new Promise((res) => {
          if (still) spans.forEach((s) => s.classList.add('on'));
          later(() => { if (my !== token) return res(); el.classList.add('evap'); later(() => { if (my === token) el.classList.remove('on'); res(); }, 900); }, tt + hold);
        }),
      };
    }
    function prompt(placeholder, { onKey, onSubmit, onCancel }) {
      stop();
      el.classList.remove('evap', 'cut'); el.classList.add('on', 'typing');
      content.textContent = '';
      const inp = document.createElement('input');
      inp.type = 'text'; inp.placeholder = placeholder; inp.setAttribute('aria-label', placeholder); inp.maxLength = 60;
      content.appendChild(inp);
      requestAnimationFrame(() => { fitBand([inp], 0); fitBand([inp]); inp.focus({ preventScroll: true }); });
      inp.addEventListener('keydown', (e) => {
        e.stopPropagation();
        if (e.key === 'Enter' && inp.value.trim()) { const v = inp.value.trim(); el.classList.remove('typing'); onSubmit(v); }
        else if (e.key === 'Escape') { hush(); onCancel && onCancel(); }
        else onKey && onKey();
      });
      inp.addEventListener('blur', () => setTimeout(() => { if (el.classList.contains('typing') && document.activeElement !== inp) { hush(); onCancel && onCancel(); } }, 120));
    }
    function hush() { stop(); el.classList.remove('typing'); el.classList.add('evap'); later(() => el.classList.remove('on'), 900); }
    /** Interrupted mid-sentence (the user started talking): the words vanish at once. */
    function cut() { stop(); el.classList.remove('typing'); el.classList.add('evap', 'cut'); later(() => el.classList.remove('on', 'cut'), 450); }
    function clear() { stop(); el.classList.remove('on', 'evap', 'typing', 'cut'); content.textContent = ''; band.style.width = '0px'; }
    return { el, say, prompt, hush, cut, clear, get typing() { return el.classList.contains('typing'); }, get on() { return el.classList.contains('on'); } };
  }

  window.Genie = { C, mix, rgba, clamp, ease, smooth, bitmap, cells, pixelText, glowSprite, createOrb, createDust, createMist, GLYPHS };
})();
