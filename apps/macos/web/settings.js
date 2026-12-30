'use strict';
/* OpenGenie settings (docs/07) — a constellation around Genie.
   The orb sits in the middle and is itself part of the controls (its ears = voice, its hands = acting, its speech = the
   subtitle style and how much it says). The everyday settings orbit it as small satellites linked by pixel threads;
   anything detailed opens in a sheet from the right. Talks to Swift via the `genie` message handler; Swift answers
   `app.*` itself and forwards everything else to genie-core. Runs standalone in a browser with a mock backend. */

/* ================================================================== bridge */
const native = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.genie;
if (native) {
  window.addEventListener('error', (e) => native.postMessage({ type: 'log', text: `${e.message} @${e.lineno}:${e.colno}` }));
  window.addEventListener('unhandledrejection', (e) => {
    const r = e.reason || {};
    if (!r.code) native.postMessage({ type: 'log', text: `unhandled: ${r.message || r}` });
  });
}
const pending = new Map();
let seq = 0;
function call(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = 'j' + (++seq);
    pending.set(id, { resolve, reject });
    if (native) native.postMessage({ type: 'call', id, method, params });
    else Mock.call(method, params).then((r) => Settings.resolve(id, true, r), (e) => Settings.resolve(id, false, e));
  });
}
window.Settings = {
  resolve(id, ok, v) {
    const p = pending.get(id); if (!p) return;
    pending.delete(id);
    if (ok) p.resolve(v); else p.reject(v || { message: '出错了' });
  },
  event(name, data) {
    if (name === 'app') { S.app = data; onApp(); }
    if (name === 'core') onCore(data);
    if (name === 'level') Orb.hear(Number(data) || 0);
    if (name === 'talk') Orb.talk((data && data.text) || '', data && data.seconds);
    if (name === 'rec' && Rec.onEvent) Rec.onEvent(data || {});
  },
  go(sec) { go(sec); },
  commitModelField() {
    const field = document.activeElement;
    if (field?.matches('input[data-key^="front."], input[data-key^="brain."], input[data-key^="asr."]')) field.blur();
  },
};

/* ================================================================== state */
const S = { app: null, core: { connected: false, status: {} }, cfg: null, prompts: null, memory: null, models: [], loaded: false,
  sheet: null, onSave: null, dirty: null };
const val = (k) => S.cfg ? S.cfg.values[k] : undefined;
const src = (k) => (S.cfg && S.cfg.sources[k]) || 'default';
const name = () => (S.cfg && val('assistant.name')) || S.core.status.name || 'Genie';
const fst = () => (S.core.status && S.core.status.front) || {};
const bst = () => (S.core.status && S.core.status.brain) || {};

/* ================================================================== dom helpers */
function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'html') e.innerHTML = v;
    else if (k === 'style') e.style.cssText = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat(9)) if (c != null && c !== false) e.append(c.nodeType ? c : String(c));
  return e;
}
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const editing = () => { const a = document.activeElement; return a && (a.matches('input, textarea') || a.isContentEditable); };
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

let toastTimer;
function toast(text, tone = 'ok') {
  const t = $('#toast');
  t.innerHTML = '';
  t.append(h('i', { class: `dot ${tone}` }), h('span', null, text));
  t.classList.add('on');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('on'), tone === 'bad' ? 5200 : 2600);
}
const EFFECT = { none: '已保存', hot: '已保存 · 下个任务起生效', front: '已保存 · 语音会话已重连', core: '已保存 · 大脑正在重启…' };
const errText = (e) => (e && (e.message || e.code)) || '出错了';

/* ================================================================== pixel icons */
const BITMAPS = {
  persona: ['XXXXXXX', 'X.....X', 'X.X.X.X', 'X.....X', 'XXXXXXX', '.XX....', '.X.....'],
  memory: ['.XXXXX.', '.X...X.', '.X.X.X.', '.X...X.', '.X.X.X.', '.XX.XX.', '.X...X.'],
  prompts: ['.XX.XX.', '.X...X.', '.X...X.', 'X.....X', '.X...X.', '.X...X.', '.XX.XX.'],
  about: ['...X...', '.......', '..XX...', '...X...', '...X...', '...X...', '..XXX..'],
  wave: ['...X...', '.X.X...', '.X.X.X.', 'XX.XXXX', '.X.X.X.', '.X.X...', '...X...'],
  brain: ['...X...', '..XXX..', '.XX.XX.', 'XX...XX', '.XX.XX.', '..XXX..', '...X...'],
  ear: ['XXXXXXX', '.......', 'XXXXX..', '.......', 'XXXXXX.', '.......', 'XXX....'],
  plus: ['.......', '...X...', '...X...', '.XXXXX.', '...X...', '...X...', '.......'],
  eye: ['.......', '..XXX..', '.X...X.', 'X..X..X', '.X...X.', '..XXX..', '.......'],
  hand: ['..X.X..', '.XX.X.X', '.XX.X.X', 'XXXXXXX', 'XXXXXXX', '.XXXXX.', '..XXX..'],
  compass: ['...X...', '..X.X..', '.X...X.', 'X..X..X', '.X...X.', '..X.X..', '...X...'],
  pin: ['.XXXXX.', '.X...X.', '.XXXXX.', '.X...X.', '.XXXXX.', '...X...', '...X...'],
  senses: ['X.....X', '.X...X.', '..XXX..', '.XX.XX.', '..XXX..', '.X...X.', 'X.....X'],
  plug: ['..X.X..', '..X.X..', '.XXXXX.', '.XXXXX.', '..XXX..', '...X...', '...X...'],
  wrench: ['....XX.', '...X..X', '...X.X.', '..XXX..', '.XXX...', 'XXX....', 'XX.....'],
  skill: ['XXX.XXX', 'X..X..X', 'X.XXX.X', 'X..X..X', 'X..X..X', 'XXXXXXX', '...X...'],
  library: ['XX.XX.X', 'XX.XX.X', 'XX.XX.X', 'XX.XX.X', 'XX.XX.X', 'XX.XX.X', 'XXXXXXX'],
  plane: ['......X', '....XXX', '..XXXX.', 'XXXXXX.', '..XXX..', '...XX..', '....X..'],
  // Match the pixel grids in Stage/SenseFan.swift. Permission keys stay unchanged.
  hear: [
    '....XXXXX....',
    '..XXX...XX...',
    '..X......XX..',
    '.XX..XXX..XX.',
    '.X..XX..X..X.',
    '.X..X......X.',
    '....XX....XX.',
    '.....XX..XX..',
    '....XX..XX...',
    '.......XX....',
    '..X....X.....',
    '..XX..XX.....',
    '...XXXX......',
  ],
  speak: [
    '.............',
    '.............',
    '...XXX.XXX...',
    '..XX..X..XX..',
    '.XX.......XX.',
    '.X..XXXXX..X.',
    'XXXX.....XXXX',
    '.XX.......XX.',
    '..XX.....XX..',
    '...XXXXXXX...',
    '.............',
    '.............',
    '.............',
  ],
  see: [
    '.............',
    '.............',
    '....XXXXX....',
    '..XX.....XX..',
    '.XX..XXX..XX.',
    'XX..X..XX..XX',
    'X...X.XXX...X',
    '.X..XXXXX..X.',
    '..X..XXX..X..',
    '...XX...XX...',
    '.....XXX.....',
    '.............',
    '.............',
  ],
  act: ['X......', 'XX.....', 'XXX....', 'XXXX...', 'XXXXX..', 'XX.X...', '...XX..'],
  look: ['..XXX..', '.XXXXX.', 'XX.X.XX', 'XX.X.XX', 'XXXXXXX', '.XXXXX.', '..XXX..'],
  cards: ['..XXXXX', '..X...X', 'XXXXX.X', 'X...X.X', 'X...XXX', 'X...X..', 'XXXXX..'],
  puzzle: ['..XX...', 'XXXXXX.', 'X....X.', 'X....XX', 'X....XX', 'X....X.', 'XXXXXX.'],
};
function px(name, color, css = 14) {
  const rows = BITMAPS[name], n = rows.length, scale = 3, cell = Math.round(css * scale / n);
  const c = h('canvas', { class: 'px', width: n * cell, height: n * cell });
  c.style.width = c.style.height = css + 'px';
  const g = c.getContext('2d');
  g.fillStyle = color;
  const inset = n > 7 ? 0.2 : 0.6;
  rows.forEach((r, y) => [...r].forEach((ch, x) => {
    if (ch === 'X') g.fillRect(x * cell + inset, y * cell + inset, cell - 2 * inset, cell - 2 * inset);
  }));
  return c;
}

/* ================================================================== the living orb
   Same body as Genie on the desktop: 51 pixels on a disc, two cut-out eyes, no mouth. Around it: the ring of its ears
   (voice), its two hands (acting on the computer), sound bars when it talks. It follows the pointer, looks at what you
   hover or type into, blinks, dozes off when nothing happens, and reacts to what you change. */
const Orb = (() => {
  const DISC = [];
  for (let dy = -4; dy <= 4; dy++) for (let dx = -4; dx <= 4; dx++) if (dx * dx + dy * dy <= 20) DISC.push([dx, dy]);
  const C = { ion: [124, 140, 255], orchid: [196, 139, 255], tide: [94, 230, 200], ember: [255, 180, 138], grey: [118, 120, 138],
    danger: [255, 107, 107], white: [255, 255, 255], void: [9, 9, 14] };
  const mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
  const rgba = (c, a) => `rgba(${c.map(Math.round).join(',')},${a})`;
  const DUR = { hello: 1.3, happy: 1.4, nod: 0.6, shake: 1.3, oops: 0.8, surprise: 0.7, wiggle: 0.9, look: 2.4, gulp: 1.0, dizzy: 1.8,
    wave: 1.6, tilt: 1.3, proud: 1.2 };

  let cv, g, W = 0, cell = 10;
  const st = { mood: 'idle', voice: true, hands: true, screen: true, mic: true, ax: true, confirmAll: false, actDirect: false };
  let last = performance.now(), lastInput = performance.now(), sleepy = false;
  let gaze = [0, 0], blinkAt = 0, blinkStart = -1e9, emote = null, emoteT = 0;
  let lookPt = null, lookUntil = 0, mouse = null, mouseAt = -1e9, glance = [0, 0], glanceAt = 0;
  let hear = 0, hearRaw = 0, hearAt = 0, ringAmt = 1, handsAmt = 1, talkAmt = 0, busyAmt = 0, blindAmt = 0, busyN = 0;
  let over = false, overAt = 0, pet = 0, heartAt = 0, hue = C.ion.slice();
  const talks = [], parts = [], clicks = [];

  function resize() {
    const r = cv.getBoundingClientRect(), d = devicePixelRatio || 1;
    const w = Math.round(r.width * d);
    if (w && w !== W) { W = w; cv.width = cv.height = w; }
    cell = W / 19;
  }
  /** Orb centre and body radius in client (CSS) pixels. */
  function center() {
    const r = cv.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2, r: r.width / 19 * 4.6, w: r.width };
  }
  function towards(p) {
    const c = center(), dx = p[0] - c.x, dy = p[1] - c.y, l = Math.hypot(dx, dy);
    if (l < 1) return [0, 0];
    const m = clamp(l / (c.w * 0.55), 0, 1);
    return [dx / l * m, dy / l * m * 0.85];
  }
  let live = null;   // { fn, until }: a real audio level while a voice sample plays
  function speech(t) {
    if (live && t < live.until) return clamp(live.fn(), 0, 1);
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
  function touch(now) {
    lastInput = now;
    if (sleepy) { sleepy = false; play('surprise'); }
  }
  function play(name) {
    if (st.mood === 'offline' && name !== 'surprise') return;
    emote = name; emoteT = performance.now() / 1000;
    if (name === 'hello' || name === 'happy' || name === 'proud') spawn('spark', 10);
    if (name === 'gulp') setTimeout(() => spawn('spark', 12), 380);
    if (name === 'wave' && !st.hands) emote = 'happy';
  }

  const EYES = {
    open: [[0, -1], [0, 0]], wide: [[0, -2], [0, -1], [0, 0]], closed: [[-1, 0], [0, 0], [1, 0]],
    happy: [[-1, 0], [0, -1], [1, 0]], sad: [[-1, -1], [0, 0], [1, 0]], tight: [[-1, -1], [0, 0], [-1, 1]],
    dot: [[0, 0]], x: [[-1, -1], [1, -1], [0, 0], [-1, 1], [1, 1]],
  };

  function frame(now) {
    resize();
    if (!W) { requestAnimationFrame(frame); return; }
    const t = now / 1000, dt = Math.min(0.05, (now - last) / 1000);
    last = now;

    // ---- inputs
    if (now - hearAt > 180) hearRaw = 0;
    hear += (hearRaw - hear) * (1 - Math.exp(-dt / (hearRaw > hear ? 0.03 : 0.25)));
    while (talks.length && talks[0].end < t - 1) talks.shift();
    const env = speech(t);
    talkAmt += ((env != null ? 1 : 0) - talkAmt) * Math.min(1, dt * 7);
    const e = (env || 0) * talkAmt;
    const offline = st.mood === 'offline';
    ringAmt += ((st.voice && !offline ? 1 : 0) - ringAmt) * Math.min(1, dt * 4);
    handsAmt += ((st.hands && !offline ? 1 : 0) - handsAmt) * Math.min(1, dt * 5);
    busyAmt += ((busyN > 0 || st.mood === 'busy' ? 1 : 0) - busyAmt) * Math.min(1, dt * 5);
    blindAmt += ((st.screen ? 0 : 1) - blindAmt) * Math.min(1, dt * 4);
    if (!sleepy && !offline && now - lastInput > 50000 && !emote && talkAmt < 0.01 && hear < 0.05 && busyAmt < 0.1) sleepy = true;
    const asleep = sleepy || offline;
    pet += ((over && now - overAt > 450 && !asleep ? 1 : 0) - pet) * Math.min(1, dt * 4);
    if (pet > 0.6 && now > heartAt) { spawn('heart', 1, C.ember); heartAt = now + 650; }

    // ---- pose
    const pose = { x: 0, y: 0, sx: 1, sy: 1, rot: 0 };
    const breath = 0.5 + 0.5 * Math.sin(t * 2 * Math.PI / (asleep ? 6.5 : 4.2));
    pose.sx = pose.sy = 1 + 0.03 * breath;
    if (st.actDirect) { pose.sx *= 1.025; pose.sy *= 1.025; }
    if (st.confirmAll) pose.rot += 0.07;
    let eye = asleep ? 'closed' : st.mood === 'error' ? 'sad' : 'open';
    if (busyAmt > 0.5) pose.rot += 0.05 * Math.sin(t * 1.3);
    const listening = ringAmt > 0.5 && hear > 0.22;
    if (listening && eye === 'open') eye = 'wide';
    pose.y += 0.35 * hear * ringAmt;
    pose.sx += 0.06 * e; pose.sy += 0.08 * e; pose.y -= 0.45 * e;
    if (pet > 0.5) { eye = 'happy'; pose.sx *= 1 + 0.03 * pet; pose.sy *= 1 - 0.03 * pet; }
    if (asleep) pose.y += 0.25;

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
        case 'gulp': {
          if (s < 0.35) { const k = s / 0.35; pose.sx *= 1 - 0.1 * k; pose.sy *= 1 + 0.12 * k; eye = 'closed'; }
          else if (s < 0.6) { const k = Math.sin(Math.PI * (s - 0.35) / 0.25); pose.sx *= 0.9 + 0.26 * k; pose.sy *= 1.12 - 0.26 * k; eye = 'happy'; }
          else eye = 'happy';
          break;
        }
        case 'dizzy': pose.rot += 0.28 * Math.sin(s * 9) * (1 - s / D); pose.x += 0.3 * Math.cos(s * 9) * (1 - s / D); eye = 'x'; break;
        case 'wave': waveArm = Math.sin(s * 13); if (s > 0.1 && s < D - 0.1) eye = 'happy'; break;
        case 'tilt': pose.rot += 0.22 * Math.min(1, s / 0.2) * (s > D - 0.25 ? (D - s) / 0.25 : 1); eye = 'wide'; break;
        case 'proud': { const k = Math.sin(Math.PI * Math.min(1, s / D)); pose.sx *= 1 + 0.1 * k; pose.sy *= 1 + 0.1 * k; pose.y -= 0.25 * k; eye = 'happy'; break; }
      }
    }
    const bs = now - blinkStart;
    if (!asleep && now >= blinkAt) { blinkStart = now; blinkAt = now + (Math.random() < 0.2 ? 260 : 2400 + Math.random() * 3800); }
    const blink = !asleep && bs < 150 && (eye === 'open' || eye === 'wide') ? Math.sin(Math.PI * bs / 150) : 0;

    // ---- gaze (continuous: the eyes glide, they don't jump)
    if (!want) {
      if (asleep) want = [0, 0.3];
      else if (lookPt && now < lookUntil) want = towards(typeof lookPt === 'function' ? lookPt() : lookPt);
      else if (busyAmt > 0.5) want = [Math.sin(t * 0.95) > 0 ? 0.9 : -0.9, -0.9];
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
    if (offline) tint = C.grey;
    else if (st.mood === 'error') tint = C.danger;
    else if (busyAmt > 0.5) tint = C.orchid;
    else if (talkAmt > 0.3) tint = C.ember;
    else if (listening) tint = C.tide;
    hue = mix(hue, tint, Math.min(1, dt * 3));

    // ---- draw
    g.clearRect(0, 0, W, W);
    const cx = W / 2 + pose.x * cell, cy = W / 2 + pose.y * cell;
    const glow = g.createRadialGradient(cx, cy, 0, cx, cy, cell * 9);
    glow.addColorStop(0, rgba(hue, asleep ? 0.07 : 0.2 + 0.07 * breath + 0.12 * e + 0.12 * hear * ringAmt));
    glow.addColorStop(0.55, rgba(hue, asleep ? 0.02 : 0.05));
    glow.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = glow; g.fillRect(0, 0, W, W);

    // ears: the listening ring
    if (ringAmt > 0.01) {
      const n = 30, lv = clamp((hear - 0.12) / 0.6, 0, 1);
      for (let i = 0; i < n; i++) {
        if (!st.mic && i % 5 === 2) continue;
        const a = i / n * Math.PI * 2 + t * 0.22;
        const wob = 0.55 + 0.45 * Math.sin(4 * a + t * 6.5) * Math.cos(3 * a - t * 4.1);
        const r = (6.15 + 1.5 * lv * wob + 0.12 * Math.sin(t * 1.7 + i * 0.7)) * cell * (0.85 + 0.15 * ringAmt);
        const col = st.mic ? mix(C.tide, C.ion, 0.25 * (1 - lv)) : C.danger;
        const al = ringAmt * (st.mic ? 0.16 + 0.12 * Math.max(0, Math.sin(t * 1.6 - i * 0.42)) + 0.55 * lv * wob : 0.28);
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
        g.fillStyle = rgba(C.orchid, busyAmt * (i / n) * 0.9);
        g.fillRect(cx + Math.cos(a) * R - s / 2, cy + Math.sin(a) * R - s / 2, s, s);
      }
    }

    const cr = Math.cos(pose.rot), sr = Math.sin(pose.rot);
    const place = (x, y) => { const X = x * cell * pose.sx, Y = y * cell * pose.sy; return [cx + X * cr - Y * sr, cy + X * sr + Y * cr]; };
    const sq = (x, y, size, col) => { const [px2, py2] = place(x, y); g.fillStyle = col; g.fillRect(px2 - size / 2, py2 - size / 2, size, size); };

    // body
    const size = cell * 0.86;
    for (const [dx, dy] of DISC) {
      let col = mix(C.ion, C.orchid, (dx + dy + 8) / 16);
      col = mix(col, hue, 0.35);
      if (asleep) col = mix(col, C.grey, 0.65);
      col = mix(col, C.white, Math.max(0, (-dx - dy) / 8) * 0.32 + 0.25 * e);
      const rim = dx * dx + dy * dy > 15;
      sq(dx, dy, size, rgba(col, (asleep ? 0.62 : 1) * (rim ? 0.82 : 1)));
    }
    // blindfold when it can't see the screen
    if (blindAmt > 0.02) {
      for (let dx = -4; dx <= 4; dx++) for (const dy of [-1, 0]) if (dx * dx + dy * dy <= 20) sq(dx, dy, size * 1.02, rgba([38, 38, 52], blindAmt));
      sq(4.7, -0.2, size * 0.6, rgba([38, 38, 52], blindAmt)); sq(5.2, 0.5, size * 0.5, rgba([38, 38, 52], blindAmt * 0.8));
    }
    // eyes (drawn over the body so they can glide between cells)
    if (blindAmt < 0.6) {
      const cells = EYES[eye] || EYES.open, gx = gaze[0], gy = gaze[1];
      for (const side of [-1, 1]) for (const [ex, ey] of cells) {
        const x = side * 2 + (side < 0 ? ex : -ex) + gx, y = ey + gy;
        const [px2, py2] = place(x, y);
        const hgt = size * 1.02 * (1 - 0.82 * blink), wdt = size * 1.02;
        g.fillStyle = rgba(C.void, 0.96 * (1 - blindAmt));
        g.fillRect(px2 - wdt / 2, py2 - hgt / 2 + (blink ? size * 0.4 * blink : 0), wdt, hgt);
      }
      if ((eye === 'open' || eye === 'wide') && !blink) for (const side of [-1, 1]) {
        const top = eye === 'wide' ? -2 : -1, [px2, py2] = place(side * 2 + gaze[0] + 0.22, top + gaze[1] - 0.22);
        g.fillStyle = 'rgba(255,255,255,.75)'; g.fillRect(px2 - size * 0.13, py2 - size * 0.13, size * 0.26, size * 0.26);
      }
    }
    // hands
    if (handsAmt > 0.02) {
      const MITT = [[0, -1], [1, -1], [-1, 0], [0, 0], [1, 0]];
      for (const side of [-1, 1]) {
        const bob = 0.16 * Math.sin(t * 2 * Math.PI / 4.2 + (side > 0 ? 1.2 : 0));
        const lift = side > 0 ? -1.4 * Math.max(0, waveArm) - 0.9 * Math.abs(waveArm) : 0;
        const hx = side * (3.4 + 1.9 * handsAmt), hy = 3.25 + bob + lift - 0.6 * e;
        const col = st.ax ? mix(mix(C.ion, C.orchid, 0.35), hue, 0.3) : C.grey;
        for (const [mx, my] of MITT) {
          const X = cx + (hx + side * mx) * cell, Y = cy + (hy + my) * cell;
          g.fillStyle = rgba(asleep ? mix(col, C.grey, 0.6) : col, handsAmt * (st.ax ? 0.95 : 0.45));
          g.fillRect(X - size * 0.42, Y - size * 0.42, size * 0.84, size * 0.84);
        }
      }
    }
    // sound bars while it talks
    if (talkAmt > 0.02) {
      for (const side of [-1, 1]) for (let k2 = 0; k2 < 4; k2++) {
        const lvK = (speech(t - k2 * 0.07) || 0) * talkAmt, hcells = Math.round(lvK * (1 - 0.15 * k2) * 5);
        for (let j = -2; j <= 2; j++) {
          if (Math.abs(j) * 2 + 1 > Math.max(1, hcells)) continue;
          const X = cx + side * (5.5 + k2 * 0.95) * cell, Y = cy + j * 0.95 * cell, s = cell * 0.5;
          g.fillStyle = rgba(C.ember, talkAmt * (1 - 0.18 * k2) * (0.45 + 0.55 * lvK));
          g.fillRect(X - s / 2, Y - s / 2, s, s);
        }
      }
    }
    // particles
    for (let i = parts.length - 1; i >= 0; i--) {
      const p = parts[i];
      p.life += dt; if (p.life > p.max) { parts.splice(i, 1); continue; }
      p.x += p.vx * dt; p.y += p.vy * dt; p.vx *= 0.94; p.vy = p.vy * 0.94 + (p.kind === 'heart' ? -0.4 : 0.6) * dt;
      const a = Math.sin(Math.PI * p.life / p.max), X = cx + p.x * cell, Y = cy + p.y * cell, s = cell * 0.3;
      g.fillStyle = rgba(p.col, a);
      if (p.kind === 'heart') for (const [hx2, hy2] of [[-1, 0], [1, 0], [-1.5, -0.7], [-0.5, -0.7], [0.5, -0.7], [1.5, -0.7], [0, 0.7]]) g.fillRect(X + hx2 * s - s / 2, Y + hy2 * s - s / 2, s * 0.9, s * 0.9);
      else { g.fillRect(X - s / 2, Y - s / 2, s, s); g.fillStyle = rgba(p.col, a * 0.35); g.fillRect(X - s * 1.5, Y - s * 0.15, s * 3, s * 0.3); g.fillRect(X - s * 0.15, Y - s * 1.5, s * 0.3, s * 3); }
    }
    // dozing: a little pixel z drifting up
    if (asleep) {
      for (const off of [0, 1.6]) {
        const p = ((t + off) % 3.2) / 3.2, zx = cx + cell * (4.4 + p * 1.2), zy = cy - cell * (4.2 + p * 2.6), z = cell * 0.3;
        g.fillStyle = `rgba(210,210,230,${0.55 * Math.sin(Math.PI * p)})`;
        for (const [x, y] of [[0, 0], [1, 0], [2, 0], [1, 1], [0, 2], [1, 2], [2, 2]]) g.fillRect(zx + x * z, zy + y * z, z * 0.86, z * 0.86);
      }
    }
    requestAnimationFrame(frame);
  }

  return {
    /** Colour theme: the four roles as hex; the orb eases into the new body colour by itself. */
    setPalette(p) {
      const rgb = (h) => [1, 3, 5].map((i) => parseInt(String(h).slice(i, i + 2), 16));
      for (const k of ['ion', 'tide', 'orchid', 'ember']) if (p && /^#[0-9a-f]{6}$/i.test(p[k] || '')) C[k] = rgb(p[k]);
    },
    start(c) {
      cv = c; g = c.getContext('2d');
      document.addEventListener('mousemove', (e) => {
        const now = performance.now();
        mouse = [e.clientX, e.clientY]; mouseAt = now; touch(now);
        const ctr = center(), inside = Math.hypot(e.clientX - ctr.x, e.clientY - ctr.y) < ctr.r * 1.15;
        if (inside && !over) overAt = now;
        over = inside;
      });
      document.addEventListener('mouseleave', () => { over = false; });
      document.addEventListener('keydown', () => touch(performance.now()));
      c.addEventListener('click', () => {
        const now = performance.now();
        clicks.push(now); while (clicks.length && now - clicks[0] > 1600) clicks.shift();
        if (clicks.length >= 5) { clicks.length = 0; play('dizzy'); say('有点晕……'); }
        else play(st.hands && Math.random() < 0.4 ? 'wave' : 'happy');
      });
      requestAnimationFrame(frame);
    },
    set(p) { Object.assign(st, p); },
    hear(l) { hearRaw = l; hearAt = performance.now(); if (l > 0.3) touch(hearAt); },
    /** Show it talking for a while (text length or seconds). */
    /** Talk along with real audio: `fn` returns the current level 0…1. */
    speakLive(fn, seconds) {
      live = fn ? { fn, until: performance.now() / 1000 + seconds } : null;
      touch(performance.now());
    },
    talk(text, seconds) {
      const t = performance.now() / 1000, d = seconds || Math.max(0.6, String(text || '').length * 0.12);
      talks.push({ start: t, end: t + d, seed: Math.random() * 6 });
      touch(performance.now());
      return d;
    },
    emote(n) { touch(performance.now()); play(n); },
    /** Look at a point, an element or a point-returning function (client coords) for a while. */
    look(target, ms = 1600) {
      if (!target) { lookUntil = 0; return; }
      lookPt = target.getBoundingClientRect ? () => { const r = target.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; } : target;
      lookUntil = performance.now() + ms;
      touch(performance.now());
    },
    busy(on) { busyN = Math.max(0, busyN + (on ? 1 : -1)); },
    center,
  };
})();

/* ================================================================== the field: dust, threads and packets */
const Field = (() => {
  let cv, g, W = 0, H = 0, d = 1;
  const links = [];
  const packets = [];
  let hotLink = null, packetAt = 0, threadsOn = true;
  function resize() {
    d = devicePixelRatio || 1;
    const w = Math.round(innerWidth * d), hh = Math.round(innerHeight * d);
    if (w !== W || hh !== H) { W = w; H = hh; cv.width = w; cv.height = hh; }
  }
  function ends(l) {
    const r = l.el.getBoundingClientRect(), o = Orb.center();
    if (!r.width || !o.w) return null;
    const ay = r.top + Math.min(r.height / 2, 30);
    const a = l.side === 'l' ? [r.right - 6, ay] : [r.left + 6, ay];
    const dx = a[0] - o.x, dy = a[1] - o.y, len = Math.hypot(dx, dy) || 1;
    const R = o.r * 1.55;
    const b = [o.x + dx / len * R, o.y + dy / len * R];
    const c = [a[0] * 0.45 + b[0] * 0.55, a[1] * 0.2 + b[1] * 0.8];
    return { a, b, c };
  }
  const bez = (e, t) => { const u = 1 - t; return [u * u * e.a[0] + 2 * u * t * e.c[0] + t * t * e.b[0], u * u * e.a[1] + 2 * u * t * e.c[1] + t * t * e.b[1]]; };
  function frame(now) {
    resize();
    const t = now / 1000;
    g.clearRect(0, 0, W, H);
    const o = Orb.center(), ox = o.x * d, oy = o.y * d;
    // dust grid: brightest around the orb, fading out
    const sp = 22 * d, maxR = Math.max(W, H) * 0.62;
    g.fillStyle = '#fff';
    for (let y = sp / 2; y < H; y += sp) for (let x = sp / 2; x < W; x += sp) {
      const r = Math.hypot(x - ox, y - oy);
      if (r > maxR || r < o.r * d * 1.9) continue;
      const a = 0.055 * (1 - r / maxR) * (0.6 + 0.4 * Math.sin(t * 0.7 + x * 0.013 + y * 0.021));
      if (a < 0.006) continue;
      g.globalAlpha = a;
      g.fillRect(x - d, y - d, 2 * d, 2 * d);
    }
    g.globalAlpha = 1;
    // threads
    for (const l of threadsOn ? links : []) {
      const e = ends(l); l.e = e; if (!e) continue;
      const hot = l === hotLink || l.flash > now;
      const n = Math.max(6, Math.round(Math.hypot(e.b[0] - e.a[0], e.b[1] - e.a[1]) / 9));
      for (let i = 1; i < n; i++) {
        const [x, y] = bez(e, i / n);
        const fade = Math.sin(Math.PI * i / n);
        g.fillStyle = l.col;
        g.globalAlpha = (hot ? 0.45 : 0.16) * (0.35 + 0.65 * fade) * (l.dim ? 0.3 : 1);
        const s = (hot ? 2.2 : 1.6) * d;
        g.fillRect(x * d - s / 2, y * d - s / 2, s, s);
      }
    }
    // packets flowing toward the orb
    if (hotLink && now > packetAt) { packets.push({ l: hotLink, p: 0, v: 0.9 + Math.random() * 0.3 }); packetAt = now + 420; }
    for (let i = packets.length - 1; i >= 0; i--) {
      const k = packets[i];
      k.p += k.v * 0.016;
      if (k.p >= 1 || !k.l.e) { packets.splice(i, 1); continue; }
      for (let j = 0; j < 4; j++) {
        const q = k.p - j * 0.025; if (q < 0) continue;
        const [x, y] = bez(k.l.e, q);
        g.fillStyle = k.l.col; g.globalAlpha = (1 - j / 4) * 0.95 * Math.sin(Math.PI * Math.min(1, k.p));
        const s = (3 - j * 0.5) * d;
        g.fillRect(x * d - s / 2, y * d - s / 2, s, s);
      }
    }
    g.globalAlpha = 1;
    requestAnimationFrame(frame);
  }
  return {
    start(c) { cv = c; g = c.getContext('2d'); requestAnimationFrame(frame); },
    link(el, side, col) { const l = { el, side, col }; links.push(l); return l; },
    hot(l) { hotLink = l; packetAt = 0; },
    /** A burst of light along a thread (a setting just changed there). */
    pulse(l, n = 5) {
      if (!l) return;
      l.flash = performance.now() + 1200;
      for (let i = 0; i < n; i++) packets.push({ l, p: -i * 0.09, v: 1.4 });
    },
    dim(on) { links.forEach((l) => { l.dim = on; }); },
    /** The welcome walk-through hides the satellites: their threads go too. */
    threads(on) { threadsOn = on; },
  };
})();

/* ================================================================== status words */
function frontWord() {
  if (!S.core.connected) return ['offline', '大脑没连上'];
  const f = fst();
  return {
    live: ['ok', '在线 · 正在听'], connecting: ['busy', '连接中…'], error: ['bad', '连接失败'],
    unconfigured: ['idle', '未配置 · 文字模式'], off: ['idle', '已关闭'], asleep: ['idle', '「听」关着 · 已断开'],
  }[f.state] || ['idle', '未知'];
}
function orbMood() {
  if (!S.core.connected) return 'offline';
  const f = fst().state;
  return f === 'connecting' ? 'busy' : f === 'error' ? 'error' : f === 'live' ? 'live' : 'idle';
}
function syncOrb() {
  const a = S.app || {}, p = a.permissions || {};
  if (window.Welcome && Welcome.active) { Orb.set(Welcome.orb()); return; }   // the walk-through decides how it looks
  Orb.set({
    mood: orbMood(), voice: !!a.voiceOn, hands: a.hands !== false,
    screen: p.screen !== false && a.eyes !== false, mic: p.mic === undefined || p.mic === 'granted', ax: p.ax !== false,
    confirmAll: !!val('behavior.confirm_all'), actDirect: !!val('behavior.act_directly'),
  });
}

/* ================================================================== field kit (bound to core settings) */
let binds = [];
function bind(fn) { binds.push(fn); fn(); return fn; }
function refreshBinds() { binds.forEach((f) => { try { f(); } catch (e) { console.error(e); } }); syncOrb(); }

async function loadCfg() { S.cfg = await call('settings.get'); }
// A credential belongs to the service for which it was entered.
function sameEndpoint(before, after) {
  if (!before || !after) return before === after;
  try { return new URL(before).origin === new URL(after).origin; } catch { return false; }
}
const brainProtocols = [['anthropic', 'Anthropic Messages'], ['responses', 'OpenAI Responses'], ['openai', 'OpenAI Chat Completions']];
function brainEndpointHint(protocol) {
  if (protocol === 'responses') return '示例 https://api.openai.com/v1，自动请求 /v1/responses。';
  return protocol === 'openai' ? '示例 https://api.openai.com/v1，自动请求 /v1/chat/completions。'
    : '示例 https://api.anthropic.com，自动请求 /v1/messages。';
}
const voiceEndpointExample = 'wss://voice.example.org/v1/realtime?model=YOUR_MODEL_ID';
const voiceProtocols = [['auto', '自动'], ['hosted', '托管'], ['map', '自部署 MAP']];
function voiceSetup(fill) {
  return h('div', { class:'provider-links' },
    h('button', {type:'button', class:'link', onclick: () => openUrl('https://github.com/tankgit/OpenGenie/blob/main/docs/Setup.md#实时语音')}, '配置指南 ↗'),
    h('button', {type:'button', class:'btn ghost sm', onclick: fill}, '填入本机示例'));
}
const localVoiceExample = 'ws://127.0.0.1:8000/v1/realtime?model=YOUR_MODEL_ID';
let voiceWrite = Promise.resolve(true);
function saveField(key, value, message) {
  if (!/^(front|brain|asr)\./.test(key)) return save({ [key]: value }, message);
  // A click on Test can fire in the same event turn as a password field change.
  // Finish the write and masked readback first. Never re-send the password from the DOM.
  voiceWrite = voiceWrite.then(async () => {
    const values = { [key]: value };
    const secret = key.split('.')[0] + '.api_key';
    if (['brain.base_url', 'asr.url', 'front.url'].includes(key) && S.cfg?.secrets?.[secret] &&
        !sameEndpoint(val(key), value)) {
      values[secret] = '';
      message = '服务地址已更换，请填写新服务的 API Key';
    }
    return save(values, message);
  });
  return voiceWrite;
}
async function save(values, okText, { react = 'nod', link } = {}) {
  try {
    const r = await call('settings.set', { values });
    await loadCfg();
    if ('front.cua_mode' in values && S.sheet === 'front') openSheet('front', {force:true});
    refreshBinds(); renderChrome();
    toast(okText || r.message || EFFECT[r.effect] || '已保存');
    if (react) Orb.emote(react);
    if (link) Field.pulse(link);
    return true;
  } catch (e) {
    toast(errText(e), 'bad');
    Orb.emote('shake');
    refreshBinds();
    return false;
  }
}
async function resetKeys(keys) {
  try {
    const r = await call('settings.reset', { keys });
    await loadCfg(); refreshBinds(); renderChrome();
    toast(`已恢复默认${r.effect && r.effect !== 'none' ? ' · ' + EFFECT[r.effect].split(' · ')[1] : ''}`);
    Orb.emote('nod');
    return true;
  } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); return false; }
}
async function setApp(key, value, react) {
  try { S.app = await call('app.set', { key, value }); onApp(); if (react) Orb.emote(react); return true; }
  catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); return false; }
}

function badge(key) {
  const b = h('span', { class: 'src' });
  bind(() => {
    const s = src(key);
    // docs/11 §7.3: a default a plugin set (approved by the user) — "此项默认值由插件 X 设置"
    const pd = (S.cfg && S.cfg.plugin_defaults || {})[key];
    const pn = pd ? (pd.plugin_name || pd.plugin) : '';
    const plug = s.startsWith('plugin:');
    b.className = 'src ' + (plug ? 'env' : s);
    b.textContent = s === 'env' ? '环境配置' : s === 'user' ? '已修改' : plug ? `插件「${pn}」的默认值` : '';
    b.style.display = s === 'default' ? 'none' : '';
    b.title = s === 'user' ? (pd ? `点击恢复默认（会回到插件「${pn}」设的默认值）` : '点击恢复默认')
      : s === 'env' ? '来自环境变量或项目的 .env，在这里改会覆盖它'
      : plug ? `此项默认值由插件「${pn}」设置（你同意过）。你在这里改的值永远优先；在 设置 › 插件 里可以撤销。` : '';
  });
  b.onclick = () => {
    if (src(key) !== 'user') return;
    if (key === 'front.url' || key === 'front.realtime_protocol' || key === 'front.api_key') voiceWrite = voiceWrite.then(() => resetKeys([key]));
    else resetKeys([key]);
  };
  return b;
}
function row(label, desc, ctl, { key, top, wide, cls } = {}) {
  return h('div', { class: 'row' + (top ? ' top' : '') + (cls ? ' ' + cls : '') },
    h('div', { class: 'lab' }, h('div', { class: 'n' }, label, key ? badge(key) : null), desc ? h('div', { class: 'd', html: desc }) : null),
    h('div', { class: 'ctl' + (wide ? ' wide' : '') }, ctl));
}
/** While you type into something, Genie looks at it. */
function watchFocus(el) {
  el.addEventListener('focus', () => Orb.look(el, 60000));
  el.addEventListener('blur', () => Orb.look(null));
  el.addEventListener('input', () => Orb.look(el, 60000));
  return el;
}
function fText(key, label, desc, { ph = '', mono = false } = {}) {
  const i = watchFocus(h('input', { class: 'inp' + (mono ? ' mono' : ''), placeholder: ph, spellcheck: 'false' }));
  bind(() => { if (document.activeElement !== i) i.value = val(key) ?? ''; });
  i.addEventListener('change', () => { const v = i.value.trim(); if (v !== String(val(key) ?? '')) saveField(key, v); });
  i.addEventListener('keydown', (e) => { if (e.key === 'Enter') i.blur(); });
  i.dataset.key = key; i.collect = () => i.value.trim();
  return row(label, desc, i, { key, wide: true });
}
function fSecret(key, label, desc) {
  const i = watchFocus(h('input', { type: 'password', spellcheck: 'false', autocomplete: 'off' }));
  const clear = h('button', { class: 'btn ghost sm', onclick: () => saveField(key, '', '已清除') }, '清除');
  const box = h('div', { class: 'inp secret' }, h('i', { class: 'lock' }), i, clear);
  bind(() => {
    const has = S.cfg && S.cfg.secrets[key];
    box.classList.toggle('has', !!has);
    i.placeholder = has ? `${val(key) || '已设置'}${src(key) === 'env' ? '   ·  环境配置' : ''}` : '粘贴 API Key';
    if (document.activeElement !== i) i.value = '';
    clear.style.display = has && (src(key) === 'user' || key.endsWith('.api_key')) ? '' : 'none';
  });
  i.addEventListener('change', () => { const v = i.value.trim(); if (v) saveField(key, v, key === 'front.api_key' ? undefined : '密钥已保存'); });
  i.addEventListener('keydown', (e) => { if (e.key === 'Enter') i.blur(); });
  i.dataset.key = key; i.collect = () => i.value.trim() || undefined;
  return row(label, desc, box, { key, wide: true });
}
function fNum(key, label, desc, { min, max, step = 1, unit = '' } = {}) {
  const i = watchFocus(h('input', { class: 'inp num', inputmode: 'decimal' }));
  bind(() => { if (document.activeElement !== i) i.value = val(key) ?? ''; });
  i.addEventListener('change', () => {
    const v = Number(i.value);
    if (!Number.isFinite(v) || v < min || v > max) { toast(`${label}：请输入 ${min}–${max}`, 'bad'); Orb.emote('shake'); i.value = val(key); return; }
    if (v !== val(key)) saveField(key, step % 1 === 0 ? Math.round(v) : v);
  });
  i.addEventListener('keydown', (e) => { if (e.key === 'Enter') i.blur(); });
  if (key === 'asr.service') { i.dataset.key = key; i.collect = () => Number(i.value); }
  return row(label, desc, [i, unit ? h('span', { class: 'muted' }, unit) : null], { key });
}
function fSlider(key, label, desc, { min, max, step, fmt = (v) => v } = {}) {
  const r = h('input', { type: 'range', min, max, step });
  const o = h('output');
  bind(() => { if (document.activeElement !== r) r.value = val(key); o.textContent = fmt(Number(r.value)); });
  r.addEventListener('input', () => { o.textContent = fmt(Number(r.value)); Orb.look(r, 1200); });
  r.addEventListener('change', () => { r.blur(); save({ [key]: Number(r.value) }); });
  return row(label, desc, h('div', { class: 'sl' }, r, o), { key });
}
function seg(options, get, set) {
  const box = h('div', { class: 'seg' });
  const paint = () => [...box.children].forEach((c, i) => c.classList.toggle('on', options[i][0] === get()));
  options.forEach(([v, l]) => box.append(h('span', { onclick: () => { if (v !== get()) set(v); } }, l)));
  bind(paint);
  return box;
}
function fSeg(key, label, desc, options) {
  return row(label, desc, seg(options, () => val(key), (v) => saveField(key, v)), { key });
}
function tg(get, set, { disabled } = {}) {
  const t = h('div', { class: 'tg', role: 'switch' });
  bind(() => { t.classList.toggle('on', !!get()); t.classList.toggle('dis', !!(disabled && disabled())); });
  t.onclick = (e) => { e.stopPropagation(); e.preventDefault(); set(!get()); };
  return t;
}
function fToggle(key, label, desc) {
  return row(label, desc, tg(() => val(key), (v) => save({ [key]: v })), { key });
}
function fFile(key, label, desc, builtin) {
  const shown = h('span', { class: 'mono muted', style: 'max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;direction:rtl' });
  const reset = h('button', { class: 'btn ghost sm', onclick: () => save({ [key]: '' }, `已改回${builtin}`) }, '用内置');
  bind(() => {
    const v = val(key);
    shown.textContent = v ? v.split('/').pop() : builtin;
    shown.title = v || '';
    reset.style.display = v ? '' : 'none';
  });
  const pick = h('button', { class: 'btn sm', onclick: async () => { const r = await call('app.pickFile', { kind: 'audio' }); if (r && r.path) save({ [key]: r.path }); } }, '选择…');
  return row(label, desc, [shown, reset, pick], { key });
}
/** Runs a connection test; the orb thinks while it runs. */
async function runTest(target, values) {
  if (!(await voiceWrite)) return { ok: false, detail: '模型设置保存失败，请重新填写后测试' };
  Orb.busy(true);
  try { return await call('settings.test', { target, values }); }
  finally { Orb.busy(false); }
}
function testButton(target, collect, label = '测试连接') {
  const res = h('span', { class: 'res' });
  const b = h('button', { class: 'btn' }, label);
  let revision = 0;
  b.invalidate = (edited = true) => {
    if (edited) revision++;
    res.className = 'res'; res.textContent = ''; res.title = '';
  };
  b.onclick = async () => {
    Settings.commitModelField();
    const ticket = revision;
    b.disabled = true; b.innerHTML = '<i class="spin"></i>测试中';
    res.className = 'res'; res.textContent = '';
    try {
      const r = await runTest(target, collect ? collect() : undefined);
      if (ticket !== revision) return;
      res.className = 'res ' + (r.ok ? 'ok' : 'bad');
      res.textContent = (r.ok ? '✓ ' : '✗ ') + [r.ms != null ? `${Math.round(r.ms)} ms` : '', r.detail].filter(Boolean).join(' · ');
      res.title = r.info ? JSON.stringify(r.info, null, 1) : '';
      Orb.emote(r.ok ? 'happy' : 'shake');
      if (r.ok) Field.pulse(L[target], 7);
    } catch (e) {
      if (ticket === revision) { res.className = 'res bad'; res.textContent = '✗ ' + errText(e); Orb.emote('shake'); }
    } finally { b.disabled = false; b.textContent = label; }
  };
  return [b, res];
}
function collector(el) {
  return () => {
    const out = {};
    el.querySelectorAll('[data-key]').forEach((i) => { if (i.closest('[hidden]')) return; const v = i.collect(); if (v !== undefined && v !== '') out[i.dataset.key] = v; });
    return out;
  };
}
function sec(title, act) { return h('h2', { class: 'sec' }, title, act ? h('span', { class: 'act' }, act) : null); }
function offlineBanner() {
  if (S.core.connected) return null;
  return h('div', { class: 'banner' }, h('span', null, 'genie-core 没有连上，模型、记忆和提示词暂时改不了。它通常几秒内会自动重启。'), h('span', { class: 'sp' }),
    h('button', { class: 'btn sm', onclick: restartCore }, '重启大脑'));
}
function restartCore() { call('app.restartCore').then(() => { toast('正在重启大脑…', 'busy'); Orb.emote('nod'); }); }
function ago(ts) {
  if (ts == null) return '';
  const ms = typeof ts === 'number' ? (ts < 1e12 ? ts * 1000 : ts) : Date.parse(ts);
  const s = (Date.now() - ms) / 1000;
  if (!Number.isFinite(s)) return '';
  if (s < 60) return '刚刚';
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  if (s < 86400 * 30) return `${Math.floor(s / 86400)} 天前`;
  const d = new Date(ms); return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`;
}

/* ================================================================== the stage */
const LINES = {
  zh: { brief: '好，放在右边了。', normal: '好，三份报告的要点整理好了，放在右边。',
    detailed: '好，三份报告的要点整理好了，放在右边：营收 128 万，华东贡献最大，退货率降到 2.1%。' },
  en: { brief: 'Done — it’s on the right.', normal: 'Done. The three reports are summed up on the right.',
    detailed: 'Done. The three reports are summed up on the right: revenue ¥1.28M, East China leads, returns down to 2.1%.' },
};
const VERB = ['brief', 'normal', 'detailed'];
const VERB_T = { brief: '简短', normal: '适中', detailed: '详细' };
const L = {};   // threads by satellite id

/** Typewriter reveal of a line in the sample subtitle, with the orb talking along. */
let sayTimer = null;
function say(text) {
  const bubble = $('#sayBubble');
  if (!bubble) return;
  const tx = bubble.querySelector('.tx');
  clearInterval(sayTimer);
  const chars = Array.from(text);
  tx.textContent = '';
  tx.dataset.full = text;
  bubble.style.width = measureLine(text) + 'px';
  const dur = Orb.talk(text, Math.max(0.8, chars.length * 0.085));
  let i = 0;
  const step = Math.max(18, (dur * 1000) / Math.max(chars.length, 1));
  sayTimer = setInterval(() => { i++; tx.textContent = chars.slice(0, i).join(''); if (i >= chars.length) clearInterval(sayTimer); }, step);
}
function sampleLine(verb) {
  const lang = val('behavior.language') === 'en' ? 'en' : 'zh';
  return LINES[lang][verb || val('behavior.verbosity') || 'brief'];
}
function measureLine(text) {
  const m = measureLine.el || (measureLine.el = document.body.appendChild(h('span', { class: 'bubble measure' }, h('span', { class: 'tx' }))));
  m.firstChild.textContent = text;
  return Math.ceil(m.getBoundingClientRect().width);
}

function node(id, side, row, color, kids, { sheet, cls } = {}) {
  const el = h('section', { class: `node ${side} r${row}` + (cls ? ' ' + cls : ''), 'data-id': id }, kids);
  const l = Field.link(el, side, color);
  L[id] = l;
  el.style.setProperty('--accent', color);
  el.addEventListener('mouseenter', () => { Field.hot(l); Orb.look(el, 60000); });
  el.addEventListener('mouseleave', () => { Field.hot(null); if (!el.contains(document.activeElement)) Orb.look(null); });
  // a satellite on the left opens its sheet from the right, and the other way round
  if (sheet) el.querySelectorAll('[data-open]').forEach((x) => x.addEventListener('click', () => openSheet(sheet, { from: side === 'l' ? 'right' : 'left' })));
  return el;
}
const kick = (icon, color, label, extra) => h('div', { class: 'kick' }, h('span', { class: 'kt', 'data-open': '' }, px(icon, color, 11), h('span', null, label)), extra);
const more = (t = '详细设置') => h('span', { class: 'more', 'data-open': '' }, t, h('i', { class: 'arr' }, '→'));
const moreRow = (t) => h('div', { class: 'acts more-row' }, more(t));
function pill(label, get, set, { icon, color, title } = {}) {
  const p = h('button', { class: 'pill', title: title || '' }, icon ? px(icon, color || '#9AA6FF', 10) : null, h('span', null, label));
  bind(() => { p.classList.toggle('on', !!get()); });
  p.onclick = (e) => { e.stopPropagation(); set(!get()); };
  return p;
}
/** Controls that need Genie's eyes go quiet while the 看 switch is off. */
function eyesGate(el) {
  bind(() => {
    const shut = S.app && S.app.eyes === false;
    el.classList.toggle('gated', !!shut);
    if (shut) el.title = '「看」关着：在感官里打开眼睛后才有画面';
  });
  return el;
}
function stateDot(fn) {
  const d = h('i', { class: 'dot' });
  bind(() => { d.className = 'dot ' + fn(); });
  return d;
}
function inlineTest(target) {
  const res = h('span', { class: 'tres' });
  const b = h('button', { class: 'pill ghosty' }, h('span', null, '测一下'));
  let previous;
  if (target === 'front') bind(() => {
    const signature = [val('front.url'), val('front.realtime_protocol'), val('front.api_key'), fst().state].join('|');
    if (previous !== signature) { res.textContent = ''; res.title = ''; }
    previous = signature;
  });
  b.onclick = async (e) => {
    e.stopPropagation();
    const pendingWrite = voiceWrite;
    b.disabled = true; b.firstChild.textContent = '测试中…'; res.textContent = ''; res.className = 'tres';
    try {
      const r = await runTest(target);
      if (target === 'front' && pendingWrite !== voiceWrite) return;
      res.className = 'tres ' + (r.ok ? 'ok' : 'bad');
      res.textContent = r.ok ? (target === 'front' ? '✓ 已连接' : `✓ ${r.ms != null ? Math.round(r.ms) + ' ms' : '通了'}`) : `✗ ${r.detail || '不通'}`;
      res.title = r.detail || '';
      Orb.emote(r.ok ? 'happy' : 'shake');
      if (r.ok) Field.pulse(L[target], 7);
    } catch (err) { res.className = 'tres bad'; res.textContent = '✗ ' + errText(err); Orb.emote('shake'); }
    finally { b.disabled = false; b.firstChild.textContent = '测一下'; }
  };
  return [b, res];
}

function buildStage() {
  const stage = $('#stage');
  stage.innerHTML = '';

  /* ---------- hero: the orb and what's attached to it */
  const orbBox = h('div', { class: 'orb-box' });
  const cv = h('canvas', { id: 'orb' });
  orbBox.append(cv);

  const voiceTag = h('button', { class: 'tag voice' }, h('i', { class: 'led' }), h('span', { class: 't' }), h('span', { class: 'ts' }));
  bind(() => {
    const a = S.app || {}, mic = a.permissions && a.permissions.mic;
    const on = !!a.voiceOn;
    voiceTag.classList.toggle('on', on);
    const problem = on && a.voiceInput?.problem;
    voiceTag.classList.toggle('warn', !!(mic && mic !== 'granted') || !!problem);
    voiceTag.querySelector('.t').textContent = mic && mic !== 'granted' ? '听不见 · 需要麦克风' : on ? '耳朵开着 · 随时说话' : '耳朵关着';
    voiceTag.querySelector('.ts').textContent = mic && mic !== 'granted' ? '听不见' : on ? '耳朵 · 开' : '耳朵 · 关';
    voiceTag.title = mic && mic !== 'granted' ? '去授权麦克风' : on ? '点一下：关上耳朵' : '点一下：打开语音对话';
    if (problem && mic === 'granted') {
      voiceTag.querySelector('.t').textContent = '收音暂停 · 选择设备';
      voiceTag.querySelector('.ts').textContent = '收音暂停';
      voiceTag.title = problem;
    }
  });
  voiceTag.onclick = async () => {
    const a = S.app || {};
    if (a.permissions && a.permissions.mic && a.permissions.mic !== 'granted') { call('app.open', { target: 'mic' }); return; }
    if (a.voiceOn && a.voiceInput?.problem) { openSheet('senses'); return; }
    const on = !a.voiceOn;
    if (await setApp('voiceOn', on, on ? 'surprise' : 'oops')) toast(on ? '开始听了' : '耳朵关上了');
  };
  const handsTag = h('button', { class: 'tag hands' }, h('i', { class: 'led' }), h('span', { class: 't' }), h('span', { class: 'ts' }));
  bind(() => {
    const a = S.app || {}, ax = a.permissions ? a.permissions.ax : true;
    const on = a.hands !== false;
    handsTag.classList.toggle('on', on);
    handsTag.classList.toggle('warn', !ax);
    handsTag.querySelector('.t').textContent = !ax ? '手够不着 · 需要辅助功能' : on ? '手 · 可以替你操作' : '手收起来了 · 只看不动';
    handsTag.querySelector('.ts').textContent = !ax ? '手够不着' : on ? '手 · 能动' : '手 · 收起';
    handsTag.title = !ax ? '去授权辅助功能' : on ? '点一下：不让它动手' : '点一下：允许它替你操作';
  });
  handsTag.onclick = async () => {
    const a = S.app || {};
    if (a.permissions && !a.permissions.ax) { call('app.open', { target: 'ax' }); return; }
    const on = a.hands === false;
    if (await setApp('hands', on, on ? 'wave' : 'nod')) toast(on ? '它可以动手了' : '它只看不动了');
  };
  const blindTag = h('button', { class: 'tag blind' }, h('i', { class: 'led' }), h('span', { class: 't' }, '看不见屏幕 · 去授权'));
  bind(() => { blindTag.style.display = S.app && S.app.permissions && S.app.permissions.screen === false ? '' : 'none'; });
  blindTag.onclick = () => call('app.open', { target: 'screen' });
  for (const t of [voiceTag, handsTag, blindTag]) {
    t.addEventListener('mouseenter', () => Orb.look(t, 60000));
    t.addEventListener('mouseleave', () => Orb.look(null));
  }
  const updTag = h('button', { class: 'tag update' }, h('i', { class: 'led' }), h('span', { class: 't' }), h('span', { class: 'ts' }));
  bind(() => {
    const u = (S.app || {}).update || {}, l = u.latest;
    const show = l && (u.state === 'available' || u.state === 'ready' || u.state === 'downloading') && !u.skipped;
    updTag.style.display = show ? '' : 'none';
    if (show) {
      updTag.querySelector('.t').textContent = u.state === 'downloading' ? `正在下载 ${l.version} · ${Math.round((u.progress || 0) * 100)}%` : `有新版本 ${l.version}`;
      updTag.querySelector('.ts').textContent = u.state === 'downloading' ? `${Math.round((u.progress || 0) * 100)}%` : `新版 ${l.version}`;
    }
  });
  updTag.onclick = () => { Orb.emote('hello'); openSheet('about', { from: 'top' }); };
  updTag.addEventListener('mouseenter', () => Orb.look(updTag, 60000));
  updTag.addEventListener('mouseleave', () => Orb.look(null));
  orbBox.append(voiceTag, handsTag, blindTag, updTag);

  // name: the wake word, edited in place
  const nm = h('span', { class: 'nm', contenteditable: 'plaintext-only', spellcheck: 'false', title: '点击改名' });
  bind(() => { if (document.activeElement !== nm) nm.textContent = name(); });
  nm.addEventListener('focus', () => { Orb.look(nm, 60000); const r = document.createRange(); r.selectNodeContents(nm); getSelection().removeAllRanges(); getSelection().addRange(r); });
  nm.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); nm.blur(); } if (e.key === 'Escape') { nm.textContent = name(); nm.blur(); } });
  nm.addEventListener('input', () => { Orb.look(nm, 60000); if (nm.textContent.length > 24) nm.textContent = nm.textContent.slice(0, 24); });
  nm.addEventListener('blur', async () => {
    Orb.look(null);
    const v = nm.textContent.trim();
    if (!v) { nm.textContent = name(); return; }
    if (v === name()) return;
    if (await save({ 'assistant.name': v }, `好，以后它叫 ${v}`, { react: 'hello' })) say(val('behavior.language') === 'en' ? `Hi, I'm ${v} now.` : `好，以后我叫 ${v}。`);
  });
  const nameBox = h('div', { class: 'name needs-core' }, nm, h('i', { class: 'pen', title: '改名' }));

  const wake = h('label', { class: 'wake needs-core' });
  const wakeTg = tg(() => val('behavior.only_when_called'), (v) => save({ 'behavior.only_when_called': v },
    v ? `只在叫"${name()}"时开口` : '听到合适的时机就会开口', { react: v ? 'nod' : 'happy' }));
  wakeTg.classList.add('sm');
  const wakeT = h('span');
  bind(() => { wakeT.innerHTML = `只在叫「<b>${esc(name())}</b>」时才开口`; });
  wake.append(wakeTg, wakeT);
  wake.addEventListener('click', (e) => { if (e.target !== wakeTg) { e.preventDefault(); wakeTg.click(); } });

  const stateLine = h('div', { class: 'state' }, h('i', { class: 'dot' }), h('span'));
  bind(() => {
    const [tone, word] = frontWord();
    stateLine.firstChild.className = 'dot ' + (tone === 'offline' ? 'bad' : tone);
    stateLine.lastChild.textContent = S.core.connected ? word : '大脑还没醒';
  });
  const wakeBtn = h('button', { class: 'pill wakeup', onclick: restartCore }, h('span', null, '叫醒它'));
  bind(() => { wakeBtn.style.display = S.core.connected ? 'none' : ''; });

  /* the sample subtitle: shows the subtitle style, and stretching it changes how much it says */
  const bubble = h('div', { class: 'bubble', id: 'sayBubble', title: '点一下听它说；拖右边的把手调话量' }, h('span', { class: 'tx' }), h('i', { class: 'grip' }));
  const ticks = h('div', { class: 'ticks' }, VERB.map((v) => h('span', { 'data-v': v, onclick: () => setVerb(v) }, VERB_T[v])));
  const lang = seg([['auto', '跟随'], ['zh', '中'], ['en', 'EN']], () => val('behavior.language') || 'auto',
    (v) => save({ 'behavior.language': v }, { auto: '跟着你说的语言回答', zh: '用中文回答', en: 'Answers in English' }[v], { react: 'nod' }).then((ok) => ok && say(sampleLine())));
  lang.classList.add('lang');
  lang.title = '回答用的语言';
  const tones = h('div', { class: 'tones', title: '字幕底色' }, [['dark', '石墨'], ['light', '月白'], ['auto', '跟随系统']].map(([v, t]) =>
    h('i', { 'data-v': v, title: `字幕底色：${t}`, onclick: async () => { if ((S.app || {}).mistTone !== v && await setApp('mistTone', v, 'nod')) { toast(`字幕底色：${t}`); say(sampleLine()); } } })));
  let dragging = false;
  bind(() => {
    const tone = (S.app || {}).mistTone || 'dark';
    bubble.dataset.tone = tone;
    tones.querySelectorAll('i').forEach((i) => i.classList.toggle('on', i.dataset.v === tone));
    const v = val('behavior.verbosity') || 'brief';
    if (!dragging) ticks.querySelectorAll('span').forEach((s) => s.classList.toggle('on', s.dataset.v === v));
    const tx = bubble.querySelector('.tx');
    if (!dragging && !tx.dataset.full && S.cfg) { tx.textContent = sampleLine(); bubble.style.width = measureLine(tx.textContent) + 'px'; }
  });
  const vchip = h('button', { class: 'vchip', title: '它的声音' }, h('i', { class: 'note' }), h('span'));
  bind(() => { vchip.lastChild.textContent = voiceName(); vchip.classList.toggle('playing', !!Voice.playing); });
  const vpop = h('div', { class: 'vpop' });
  vchip.onclick = (e) => {
    e.stopPropagation();
    if (vpop.classList.toggle('on')) { vpop.innerHTML = ''; vpop.append(voicePicker({ compact: true })); Orb.look(vpop, 4000); }
  };
  document.addEventListener('click', (e) => { if (!vpop.contains(e.target)) vpop.classList.remove('on'); });
  const say0 = h('div', { class: 'say needs-core' }, ticks, bubble,
    h('div', { class: 'say-ctl' }, lang, h('i', { class: 'vsep' }), tones, h('i', { class: 'vsep' }), vchip), vpop);

  // dragging the grip: the line grows or shrinks to the nearest verbosity
  const grip = bubble.querySelector('.grip');
  grip.addEventListener('pointerdown', (e) => {
    e.preventDefault(); e.stopPropagation();
    grip.setPointerCapture(e.pointerId); dragging = true; say0.classList.add('drag');
    const x0 = e.clientX, w0 = bubble.getBoundingClientRect().width, start = VERB.indexOf(val('behavior.verbosity') || 'brief');
    const widths = VERB.map((v) => measureLine(sampleLine(v)));
    let cur = start;
    const tx = bubble.querySelector('.tx');
    clearInterval(sayTimer);
    const moveFn = (ev) => {
      const want = clamp(w0 + (ev.clientX - x0) * 2, widths[0] - 30, widths[2] + 30);
      bubble.style.transition = 'none';
      bubble.style.width = want + 'px';
      let best = 0; widths.forEach((w, i) => { if (Math.abs(w - want) < Math.abs(widths[best] - want)) best = i; });
      if (best !== cur) { cur = best; tx.textContent = sampleLine(VERB[cur]); tx.dataset.full = tx.textContent; Orb.emote('nod'); Orb.talk('', 0.35); }
      ticks.querySelectorAll('span').forEach((s) => s.classList.toggle('on', s.dataset.v === VERB[cur]));
      Orb.look(grip, 2000);
    };
    const up = () => {
      grip.removeEventListener('pointermove', moveFn); grip.removeEventListener('pointerup', up);
      dragging = false; say0.classList.remove('drag');
      bubble.style.transition = ''; bubble.style.width = widths[cur] + 'px';
      if (cur !== start) setVerb(VERB[cur]); else refreshBinds();
    };
    grip.addEventListener('pointermove', moveFn); grip.addEventListener('pointerup', up);
  });
  bubble.addEventListener('click', (e) => { if (e.target !== grip) say(sampleLine()); });
  async function setVerb(v) {
    if (v === val('behavior.verbosity')) { say(sampleLine()); return; }
    if (await save({ 'behavior.verbosity': v }, `话量：${VERB_T[v]}`, { react: null })) say(sampleLine(v));
  }

  const hero = h('div', { class: 'hero' }, orbBox, nameBox, h('div', { class: 'state-row' }, stateLine, wakeBtn), wake, say0);

  /* ---------- left: listening, senses, memory */
  const fBig = h('div', { class: 'big', 'data-open': '' });
  const fMeta = h('div', { class: 'meta' });
  bind(() => {
    const f = fst();
    fBig.textContent = !S.core.connected ? '—' : f.state === 'unconfigured' ? '还没配置' : f.state === 'off' ? '已关闭' : (f.model || '实时语音');
    fMeta.textContent = S.core.connected ? [frontWord()[1], val('front.cua_mode') === 'explore' ? 'LivePilot · 前台仅听' : (S.app || {}).eyes === false ? '眼睛闭着' : val('front.mode') === 'audio' ? '只听声音' : '边听边看'].join(' · ') : '大脑醒来后显示';
  });
  const frontFrames = eyesGate(pill('边听边看', () => val('front.mode') !== 'audio', (v) => save({ 'front.mode': v ? 'omni' : 'audio' }, v ? '语音模型会边听边看屏幕' : '语音模型只听声音了', { react: v ? 'surprise' : 'nod', link: L.front }),
        { icon: 'eye', color: '#5EE6C8', title: '语音模型每秒附带一帧屏幕画面' }));
  bind(() => { frontFrames.style.display = val('front.cua_mode') === 'explore' ? 'none' : ''; });
  const nFront = node('front', 'l', 1, '#5EE6C8', [
    kick('wave', '#5EE6C8', '听与说', stateDot(() => { const t = frontWord()[0]; return t === 'offline' ? 'bad' : t; })),
    fBig, fMeta,
    h('div', { class: 'acts needs-core' },
      frontFrames,
      ...inlineTest('front')),
    moreRow('接口与参数'),
  ], { sheet: 'front' });

  const permOK = (k) => { const p = (S.app || {}).permissions || {}; return k === 'speak' ? true : k === 'mic' ? p.mic === 'granted' : !!p[k]; };
  /* the four senses, in the order and with the glyphs of the fan that opens when you hover the orb: 听 = voice
     conversation, 说 = speaking out loud, 看 = may look at the screen, 做 = may operate the computer. Each is a switch;
     without the system permission it shows that instead, and a click goes to grant it. */
  const SENSE = {
    mic: { pref: 'voiceOn', on: '开始听了', off: '耳朵关上了：不听你说话', react: ['surprise', 'oops'] },
    speak: { pref: 'speak', on: '可以出声了', off: '不出声了：只用字幕回答', react: ['happy', 'oops'] },
    screen: { pref: 'eyes', on: '它会看屏幕', off: '闭上眼睛：不截图、不看屏幕', react: ['surprise', 'oops'] },
    ax: { pref: 'hands', on: '它可以动手了', off: '手收起来了：只看不动', react: ['wave', 'nod'] },
  };
  const senseOn = (k) => { const a = S.app || {}; const v = a[SENSE[k].pref]; return SENSE[k].pref === 'voiceOn' ? !!v : v !== false; };
  const senseItem = (k, icon, t, how) => {
    const glyph = px(icon, '#ECECF6', icon === 'act' ? 15 : 19);
    const it = h('button', { class: 'sense' }, h('span', { class: 'sense-icon' }, glyph),
      h('span', { class: 't' }, t), h('span', { class: 's' }));
    bind(() => {
      const ok = permOK(k), on = senseOn(k);
      it.classList.toggle('bad', !!S.app && !ok);
      it.classList.toggle('off', !!S.app && ok && !on);
      it.querySelector('.s').textContent = !S.app ? '' : !ok ? how((S.app || {}).permissions || {}) : on ? '开' : '关';
      it.title = !ok ? '还没有系统权限：点击去授权' : on ? `点一下：${SENSE[k].off}` : '点一下：打开';
    });
    it.onclick = async (e) => {
      e.stopPropagation();
      if (!permOK(k)) { call('app.open', { target: k }); return; }
      const next = !senseOn(k), c = SENSE[k];
      if (await setApp(c.pref, next, next ? c.react[0] : c.react[1])) { toast(next ? c.on : c.off); Field.pulse(L.senses, 4); }
    };
    it.addEventListener('mouseenter', () => { if (S.app && !permOK(k)) Orb.emote(k === 'screen' ? 'tilt' : 'oops'); });
    return it;
  };
  const sMeta = h('div', { class: 'meta' });
  bind(() => {
    const p = (S.app || {}).permissions || {};
    const miss = [!p.screen && '屏幕录制', p.mic !== 'granted' && '麦克风', !p.ax && '辅助功能'].filter(Boolean);
    const shut = ['mic', 'speak', 'screen', 'ax'].filter((k) => permOK(k) && !senseOn(k)).map((k) => ({ mic: '不听', speak: '不出声', screen: '不看', ax: '不动手' }[k]));
    sMeta.textContent = !S.app ? '' : miss.length ? `还差${miss.join('、')}权限` : shut.length ? `现在${shut.join('、')}` : '听得见 · 说得出 · 看得见 · 做得到';
    sMeta.classList.toggle('warn', !!miss.length);
  });
  const nSense = node('senses', 'l', 2, '#FFB48A', [
    kick('senses', '#FFB48A', '感官'),
    h('div', { class: 'senses four' }, senseItem('mic', 'hear', '听', (p) => p.mic === 'ask' ? '允许' : '去授权'), senseItem('speak', 'speak', '说', () => ''),
      senseItem('screen', 'see', '看', () => '去授权'), senseItem('ax', 'act', '做', () => '去授权')),
    sMeta, moreRow('收音设备、权限与手势'),
  ], { sheet: 'senses' });

  const memN = h('span', { class: 'num' });
  const memQ = h('div', { class: 'quote' });
  bind(() => { memN.textContent = (S.memory || []).length || (S.core.status.memory && S.core.status.memory.count) || 0; });
  const memIn = watchFocus(h('input', { class: 'remember', placeholder: '让它记住…（回车）', spellcheck: 'false' }));
  memIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') remember(memIn); });
  const nMem = node('memory', 'l', 3, '#C48BFF', [
    kick('memory', '#C48BFF', '记忆'),
    h('div', { class: 'big', 'data-open': '' }, memN, h('small', null, ' 件关于你的事')),
    memQ, h('div', { class: 'acts needs-core' }, memIn), moreRow('翻看记忆'),
  ], { sheet: 'memory', cls: 'mem-node' });
  cycleMemories(memQ);

  /* ---------- right: thinking, temperament, agreements */
  const bBig = h('div', { class: 'big mono', 'data-open': '' });
  const bMeta = h('div', { class: 'meta' });
  const thinkQuick = pill('深思', () => val('brain.thinking') === 'enabled', (v) => save({ 'brain.thinking': v ? 'enabled' : 'disabled' }, v ? '它会先想清楚再动手（更慢）' : '关掉深思，回应更快', { react: v ? 'tilt' : 'nod', link: L.brain }),
        { icon: 'brain', color: '#C48BFF', title: '打开后更聪明，但每一步更慢' });
  bind(() => { thinkQuick.style.display = val('brain.protocol') !== 'anthropic' ? 'none' : ''; });
  bind(() => {
    const b = bst();
    bBig.textContent = !S.core.connected ? '—' : b.configured === false ? '待配置' : (val('brain.model') || b.model || '—');
    bMeta.textContent = S.core.connected ? [(val('brain.base_url') || b.base_url || '').replace(/^https?:\/\//, '').replace(/\/.*$/, ''), val('brain.protocol') !== 'anthropic' ? 'OpenAI' : val('brain.thinking') === 'enabled' ? '先深思再动手' : '快速作答'].filter(Boolean).join(' · ') : '大脑醒来后显示';
  });
  const nBrain = node('brain', 'r', 1, '#C48BFF', [
    kick('brain', '#C48BFF', '想与做', stateDot(() => !S.core.connected ? 'bad' : bst().configured === false ? 'bad' : 'ok')),
    bBig, bMeta,
    h('div', { class: 'acts needs-core' },
      thinkQuick,
      ...inlineTest('brain')),
    moreRow('模型与参数'),
  ], { sheet: 'brain' });

  const nCompass = node('compass', 'r', 2, '#7C8CFF', [
    kick('compass', '#7C8CFF', '分寸'),
    compass(),
    moreRow('人设与说话方式'),
  ], { sheet: 'persona', cls: 'compass-node' });

  const slips = h('div', { class: 'slips needs-core' });
  const ruleIn = watchFocus(h('input', { class: 'remember', placeholder: '+ 加一条约定（回车）', spellcheck: 'false' }));
  ruleIn.addEventListener('keydown', async (e) => {
    if (e.key !== 'Enter') return;
    const v = ruleIn.value.trim(); if (!v) return;
    ruleIn.value = '';
    if (await save({ 'behavior.rules': [...(val('behavior.rules') || []), v] }, '约定好了', { react: 'nod', link: L.rules })) {
      const last = slips.lastElementChild; if (last) last.classList.add('new');
    }
  });
  const ruleCount = h('span');
  bind(() => {
    const rs = val('behavior.rules') || [];
    slips.innerHTML = '';
    rs.slice(-3).forEach((r, i) => {
      const idx = rs.length - Math.min(3, rs.length) + i;
      slips.append(h('div', { class: 'slip', style: `--rot:${[-1.2, 0.9, -0.5][i]}deg`, title: r }, h('span', null, r),
        h('i', { class: 'x', title: '删除这条', onclick: (e) => { e.stopPropagation(); const n = rs.slice(); n.splice(idx, 1); save({ 'behavior.rules': n }, '已删除这条约定', { react: 'nod' }); } }, '×')));
    });
    if (!rs.length) slips.append(h('div', { class: 'slip empty' }, '还没有约定，比如"不要用表情符号"。'));
    ruleCount.textContent = rs.length > 3 ? `全部 ${rs.length} 条` : '管理约定';
  });
  const nRules = node('rules', 'r', 3, '#FFB48A', [
    kick('pin', '#FFB48A', '约定'), slips, h('div', { class: 'acts needs-core' }, ruleIn),
    h('div', { class: 'acts more-row' }, h('span', { class: 'more', 'data-open': '' }, ruleCount, h('i', { class: 'arr' }, '→'))),
  ], { sheet: 'persona', cls: 'rules-node' });

  stage.append(nFront, nSense, nMem, hero, nBrain, nCompass, nRules);
  Orb.start(cv);
}

/** The temperament pad: teach ↔ do it for me, ask every step ↔ only ask before consequences. */
function compass() {
  const pad = h('div', { class: 'pad' });
  const puck = h('i', { class: 'puck' });
  const cap = h('div', { class: 'cap' });
  pad.append(
    h('span', { class: 'ax l' }, '先教我'), h('span', { class: 'ax r' }, '替我做'),
    h('span', { class: 'ax t' }, '每步都问'), h('span', { class: 'ax b' }, '有后果才问'),
    h('i', { class: 'cross h' }), h('i', { class: 'cross v' }), puck);
  const CAP = {
    '00': '先指给你看怎么做，有后果的事才问你', '10': '直接替你做完，有后果的事先问你',
    '01': '一步步教你，每一步都先问你', '11': '替你做，但每一步都先问你',
  };
  const pos = (x, y) => { puck.style.left = (x ? 70 : 30) + '%'; puck.style.top = (y ? 31 : 69) + '%'; };
  bind(() => {
    const x = val('behavior.act_directly') ? 1 : 0, y = val('behavior.confirm_all') ? 1 : 0;
    if (!pad.classList.contains('drag')) pos(x, y);
    cap.textContent = CAP[`${x}${y}`];
    pad.querySelectorAll('.ax').forEach((a) => a.classList.remove('on'));
    pad.querySelector(x ? '.ax.r' : '.ax.l').classList.add('on');
    pad.querySelector(y ? '.ax.t' : '.ax.b').classList.add('on');
  });
  const pick = (e) => {
    const r = pad.getBoundingClientRect();
    return [e.clientX - r.left > r.width / 2 ? 1 : 0, e.clientY - r.top < r.height / 2 ? 1 : 0,
      clamp((e.clientX - r.left) / r.width, 0.1, 0.9), clamp((e.clientY - r.top) / r.height, 0.14, 0.86)];
  };
  pad.addEventListener('pointerdown', (e) => {
    if (!S.core.connected) return;
    pad.setPointerCapture(e.pointerId); pad.classList.add('drag');
    const mv = (ev) => { const [, , fx, fy] = pick(ev); puck.style.left = fx * 100 + '%'; puck.style.top = fy * 100 + '%'; Orb.look(puck, 1500); };
    const up = async (ev) => {
      pad.removeEventListener('pointermove', mv); pad.removeEventListener('pointerup', up); pad.classList.remove('drag');
      const [x, y] = pick(ev);
      const ox = val('behavior.act_directly') ? 1 : 0, oy = val('behavior.confirm_all') ? 1 : 0;
      pos(x, y);
      if (x === ox && y === oy) return;
      const react = y && !oy ? 'tilt' : x && !ox ? 'proud' : 'nod';
      await save({ 'behavior.act_directly': !!x, 'behavior.confirm_all': !!y }, CAP[`${x}${y}`], { react, link: L.compass });
    };
    mv(e);
    pad.addEventListener('pointermove', mv); pad.addEventListener('pointerup', up);
  });
  return h('div', { class: 'compass needs-core' }, pad, cap);
}

/** Memories drift past in the memory satellite, one at a time. */
function cycleMemories(el) {
  let i = 0;
  const show = () => {
    const ms = (S.memory || []).slice(0, 6);
    if (!ms.length) { el.textContent = S.core.connected && S.loaded ? '还什么都没记住。' : ''; el.classList.add('on'); return; }
    el.classList.remove('on');
    setTimeout(() => { el.textContent = `「${ms[i % ms.length].text}」`; el.classList.add('on'); i++; }, 380);
  };
  show();
  setInterval(show, 5200);
  cycleMemories.now = () => { i = 0; show(); };
}

/** "Remember this": the words fly into the orb, it swallows them and is pleased. */
async function remember(input) {
  const v = input.value.trim(); if (!v) return;
  const r0 = input.getBoundingClientRect(), o = Orb.center();
  const fly = h('div', { class: 'flyer' }, v);
  $('#flyers').append(fly);
  fly.style.left = r0.left + 'px'; fly.style.top = r0.top + 'px';
  input.value = '';
  const fr = fly.getBoundingClientRect();
  const dx = o.x - (fr.left + fr.width / 2), dy = o.y - (fr.top + fr.height / 2);
  Orb.look([fr.left + fr.width / 2, fr.top], 700);
  fly.animate([
    { transform: 'translate(0,0) scale(1)', opacity: 1, filter: 'blur(0)' },
    { transform: `translate(${dx * 0.55}px,${dy * 0.35 - 40}px) scale(.85)`, opacity: 1, offset: 0.55 },
    { transform: `translate(${dx}px,${dy}px) scale(.08)`, opacity: 0.2, filter: 'blur(2px)' },
  ], { duration: 900, easing: 'cubic-bezier(.5,0,.6,1)' }).onfinish = () => fly.remove();
  setTimeout(() => Orb.emote('gulp'), 620);
  Field.pulse(L.memory, 6);
  try {
    await call('memory.add', { text: v });
    await loadMemory(); refreshBinds(); if (cycleMemories.now) cycleMemories.now();
    toast('记住了');
  } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); input.value = v; }
}

/* ================================================================== dock + chrome */
const SHEETS = {
  front: { t: '听与说', s: '前台 · 全双工语音', icon: 'wave', col: '#5EE6C8', key: '1' },
  brain: { t: '想与做', s: '大脑 · 模型、思考、终端', icon: 'brain', col: '#C48BFF', key: '2' },
  persona: { t: '人设与分寸', s: '性格、说话方式、行为和约定', icon: 'persona', col: '#7C8CFF', key: '3' },
  memory: { t: '记忆', s: '它记得的关于你的事', icon: 'memory', col: '#C48BFF', key: '4' },
  senses: { t: '感官与手势', s: '听 · 说 · 看 · 做 · 系统权限 · 快捷键', icon: 'senses', col: '#FFB48A', key: '5' },
  look: { t: '形象', s: '颜色主题 · 待机小动作 · 字幕', icon: 'look', col: '#C48BFF', key: '' },
  prompts: { t: '提示词', s: '高级 · 发给模型的原始提示词', icon: 'prompts', col: '#9AA6FF', key: '6', wide: true },
  about: { t: '关于', s: '版本与更新 · 启动 · 文件和大脑进程', icon: 'about', col: '#9AA6FF', key: '7' },
  connectors: { t: '连接', s: '别的 AI 和程序 · 通知、提问、回传', icon: 'plug', col: '#5EE6C8', key: '8' },
  tools: { t: '工具与技能', s: '模型能调用的工具 · 能照着做的技能', icon: 'wrench', col: '#C48BFF', key: '9', wide: true },
  library: { t: '信息库', s: '笔记、截图、图片和文件 · 对话时都能翻出来', icon: 'library', col: '#5EE6C8', key: '', wide: true },
  cards: { t: '卡片', s: '保存的卡片 · 重启后恢复 · 收进哪边', icon: 'cards', col: '#7C8CFF', key: '', wide: true },
  plugins: { t: '插件', s: '装上就能用的新本事 · 工具、语音命令、技能、提示词', icon: 'puzzle', col: '#5EE6C8', key: '', wide: true },
};
/** Where a sheet comes from when it isn't opened by clicking something (keyboard, the app). */
const SHEET_FROM = { front: 'right', senses: 'right', memory: 'right', brain: 'left', persona: 'left', prompts: 'top', about: 'top', connectors: 'top', tools: 'top', library: 'top', look: 'top', cards: 'top', plugins: 'top' };
function buildDock() {
  const dock = $('#dock');
  dock.innerHTML = '';
  const appTg = (key, label, react) => {
    const b = h('button', { class: 'dk tgl' }, h('i', { class: 'mini' }), h('span', null, label));
    const isOn = () => { const a = S.app || {}; return key === 'login' ? a.login === 'on' : !!a[key]; };
    bind(() => b.classList.toggle('on', isOn()));
    b.onclick = async () => { const next = !isOn(); if (await setApp(key, next, react)) toast(`${label}：${next ? '开' : '关'}`); };
    return b;
  };
  const sh = (id) => h('button', { class: 'dk', onclick: () => openSheet(id, { from: 'top' }), title: SHEETS[id].key ? `⌘${SHEETS[id].key}` : null }, px(SHEETS[id].icon, SHEETS[id].col, 11), h('span', null, SHEETS[id].t));
  const about = sh('about');
  bind(() => { const u = (S.app || {}).update || {}; about.classList.toggle('badge', !!u.latest && (u.state === 'available' || u.state === 'ready') && !u.skipped); });
  const cx = sh('connectors');   // a dot while a connector waits for you (a pairing request or a question)
  bind(() => { const c = (S.core.status || {}).connectors || {}; cx.classList.toggle('badge', (c.pairings || 0) + (c.asks || 0) > 0); });
  dock.append(appTg('tts', '朗读回答', 'happy'), appTg('login', '开机时醒来', 'nod'), h('i', { class: 'sep' }), sh('persona'), sh('look'), sh('cards'), sh('library'), sh('tools'), sh('plugins'), sh('prompts'), cx, about);
}
function renderChrome() {
  const conn = $('#conn');
  conn.innerHTML = '';
  conn.append(h('i', { class: 'dot ' + (S.core.connected ? 'ok' : 'bad') }), S.core.connected ? `大脑在线${bst().model ? ' · ' + bst().model : ''}` : '大脑未连接');
  const sh = S.sheet && SHEETS[S.sheet];
  $('#crumb').innerHTML = sh ? `<span class="home">${esc(name())}</span><i>›</i><b>${esc(sh.t)}</b>` : `<b>${esc(name())}</b><span class="dim"> · 设置</span>`;
  const home = $('#crumb .home'); if (home) home.onclick = () => closeSheet();
  document.body.classList.toggle('offline', !S.core.connected);
  syncOrb();
}

/* ================================================================== sheets */
let sheetBinds = -1;
function openSheet(id, { force, from } = {}) {
  if (!SHEETS[id]) return;
  if (S.sheet === id && !force) return;
  const doOpen = () => {
    Settings.commitModelField();
    if (sheetBinds >= 0) binds.length = sheetBinds;
    sheetBinds = binds.length;
    const wasOpen = !!S.sheet;
    S.sheet = id; S.onSave = null; S.dirty = null;
    const m = SHEETS[id], sheet = $('#sheet');
    // keep the side while one sheet replaces another; otherwise come from where the click was
    const dir = wasOpen ? (S.sheetFrom || 'right') : (from || SHEET_FROM[id] || 'right');
    if (!wasOpen) {
      sheet.classList.add('no-anim');
      sheet.classList.remove('from-left', 'from-right', 'from-top');
      sheet.classList.add('from-' + dir);
      void sheet.offsetWidth;
      sheet.classList.remove('no-anim');
    }
    S.sheetFrom = dir;
    sheet.innerHTML = '';
    sheet.classList.toggle('wide', !!m.wide);
    sheet.style.setProperty('--accent', m.col);
    const body = h('div', { class: 'sh-body' });
    sheet.append(h('div', { class: 'sh-hd' }, h('div', { class: 'ic' }, px(m.icon, m.col, 16)),
      h('div', null, h('div', { class: 't' }, m.t), h('div', { class: 's' }, m.s)), h('span', { class: 'grow' }),
      h('span', { class: 'kbd' }, 'esc'), h('button', { class: 'btn sm', onclick: closeSheet }, '完成')), body);
    body.append(...[SHEET[id]()].flat(3).filter(Boolean));
    body.querySelectorAll('[data-open]').forEach((e) => { e.onclick = () => call('app.open', { target: e.dataset.open }); });
    document.body.classList.add('sheeted');
    document.body.classList.remove('sheeted-left', 'sheeted-right', 'sheeted-top');
    document.body.classList.add('sheeted-' + dir);
    document.body.classList.toggle('sheeted-wide', !!m.wide);
    placeStage(dir, !!m.wide);
    sheet.classList.add('on'); $('#sheetVeil').classList.add('on');
    Field.dim(true);
    Orb.look(() => {
      const r = $('#sheet').getBoundingClientRect();
      return dir === 'top' ? [r.left + r.width / 2, r.bottom - 40] : dir === 'left' ? [r.right - 80, r.top + 160] : [r.left + 80, r.top + 160];
    }, 2400);
    renderChrome();
  };
  if (S.dirty && S.dirty()) {
    call('app.confirm', { title: '有改动还没保存', message: '切换会丢掉没保存的改动。', ok: '丢掉改动', danger: true }).then((r) => { if (r.ok) { S.dirty = null; doOpen(); } });
  } else doOpen();
}
function closeSheet() {
  if (!S.sheet) return;
  const doClose = () => {
    Settings.commitModelField();
    S.sheet = null; S.onSave = null; S.dirty = null;
    if (sheetBinds >= 0) binds.length = sheetBinds;
    sheetBinds = -1;
    $('#sheet').classList.remove('on'); $('#sheetVeil').classList.remove('on');
    document.body.classList.remove('sheeted', 'sheeted-wide', 'sheeted-left', 'sheeted-right', 'sheeted-top');
    placeStage(null);
    Field.dim(false);
    renderChrome(); refreshBinds();
    Orb.look(null);
  };
  if (S.dirty && S.dirty()) {
    call('app.confirm', { title: '有改动还没保存', message: '关掉会丢掉没保存的改动。', ok: '丢掉改动', danger: true }).then((r) => { if (r.ok) doClose(); });
  } else doClose();
}
$('#sheetVeil').onclick = closeSheet;
/** Move the main page out of the sheet's way, keeping the orb in view and turned toward the sheet. */
function placeStage(dir, wide) {
  const st = $('#stage');
  if (!dir) { st.style.transform = ''; st.style.transformOrigin = ''; return; }
  const W = innerWidth, H = innerHeight;
  const sw = Math.min(wide ? 900 : 640, W * (wide ? 0.88 : 0.64));
  if (dir === 'right') { st.style.transformOrigin = ''; st.style.transform = `translateX(${-sw / 2 + 6}px) scale(${wide ? 0.9 : 0.94})`; return; }
  if (dir === 'left') { st.style.transformOrigin = ''; st.style.transform = `translateX(${sw / 2 - 6}px) scale(${wide ? 0.9 : 0.94})`; return; }
  // from the top: shrink the page around the orb and let it peek up from under the sheet
  st.style.transform = '';
  const o = Orb.center(), sr = st.getBoundingClientRect();
  st.style.transformOrigin = `${o.x - sr.left}px ${o.y - sr.top}px`;
  st.style.transform = `translateY(${H - 66 - o.y}px) scale(.5)`;
}
addEventListener('resize', () => { if (S.sheet) placeStage(S.sheetFrom, !!SHEETS[S.sheet].wide); });
function go(sec) {
  const map = { now: null, models: 'front', interaction: 'senses' };
  const id = sec in map ? map[sec] : sec;
  if (!id) closeSheet(); else openSheet(id);
}
const lead = (html) => h('p', { class: 'lead', html });

const SHEET = {};
SHEET.front = () => {
  const front = h('div', { class: 'card needs-core' });
  const connection = h('div', { class: 'card-ft res', role: 'status' });
  const check = testButton('front');
  let previous;
  bind(() => {
    const [tone, word] = frontWord(), f = fst();
    const signature = [val('front.url'), val('front.realtime_protocol'), val('front.api_key'), f.state].join('|');
    if (signature !== previous) check[0].invalidate(false);
    previous = signature;
    connection.className = 'card-ft res ' + tone;
    const detail = ['error','connecting'].includes(f.state) ? f.detail : '';
    connection.textContent = [word, detail].filter(Boolean).join(' · ');
  });
  front.addEventListener('input', () => check[0].invalidate());
  front.addEventListener('click', e => {
    if (e.target.closest('.secret button,.src.user,.seg')) check[0].invalidate();
  });
  const fEnabled = tg(() => val('front.enabled'), (v) => save({ 'front.enabled': v }, v ? '已打开语音前台 · 大脑正在重启…' : '已关闭语音前台 · 大脑正在重启…'));
  front.append(
    h('div', { class: 'card-hd' }, h('div', { class: 'ic' }, px('wave', '#5EE6C8', 22)),
      h('div', null, h('div', { class: 't' }, '全双工实时语音'), h('div', { class: 's' }, '使用自己的平台密钥，或启动自部署的 Realtime Server。')),
      h('div', { class: 'r' }, badge('front.enabled'), fEnabled)),
    fSeg('front.realtime_protocol', '实时协议', '自动模式下，本机用 MAP，远程用托管协议。远程自部署请选择 MAP。', voiceProtocols),
    voiceSetup(() => {
      const field = front.querySelector('[data-key="front.url"]');
      field.value = localVoiceExample;
      field.focus();
      field.setSelectionRange(field.value.indexOf('YOUR_MODEL_ID'), field.value.length);
      field.dispatchEvent(new Event('input', {bubbles:true}));
    }),
    fText('front.url', '实时接口', '填 WebSocket 地址，保留 ?model=模型 ID。自部署请按实际主机和端口修改。', { ph: voiceEndpointExample, mono: true }),
    fSecret('front.api_key', 'API Key', '仅本机无鉴权服务可留空。更换服务需重新填 Key，保存后自动重连。'),
    connection,
    ...(!val('front.cua_mode') || val('front.cua_mode') === 'off' ? [fSeg('front.mode', '感知', '音频 + 画面会每秒向语音服务发送一帧屏幕截图。', [['omni', '音频 + 画面'], ['audio', '仅音频']])] : []),
    ...(val('front.cua_mode') ? [fSeg('front.cua_mode', '电脑操作',
      'LivePilot 边听边执行，由后台核对结果。关闭后仅对话，不执行桌面或终端操作。切换会停止任务并重启后台，请留意下方感知设置。',
      [['explore', 'LivePilot'], ['off', '关']])] : []),
    ...(val('front.cua_screenshot') && val('front.cua_mode') !== 'off' ? [fSeg('front.cua_screenshot', '每步截图',
      '每一步操作前后都附一张屏幕截图，模型看得最准，但每步更慢。自动：只在界面文字不够用时附。不附：只看界面文字。',
      [['always', '总是'], ['auto', '自动'], ['off', '不附']])] : []),
    fToggle('front.sleep_when_deaf', '关掉「听」时断开', `关掉「听」就挂断语音模型，不白占一个会话；这期间 ${esc(name())} 说的话只出字幕，打的字直接交给大脑。打开「听」时自动重新连上，并接着之前的对话（它知道断开前聊了什么、哪些感官被关过）。关掉这个开关则一直连着，只是听不到你。`),
  );
  front.append(
    h('div', { class: 'card-ft' }, ...check, h('span', { class: 'grow' }), h('span', { class: 'link', onclick: () => preview('front') }, '查看前台提示词')),
    h('details', { class: 'adv' }, h('summary', null, '高级参数'), h('div', { class: 'rows' },
      fSeg('front.layout', '提示词布局', '"训练对齐"会在任务前加上固定开场和参考音频。', [['task_only', '仅任务'], ['sysalign', '训练对齐']]),
      fText('front.profile_id', 'Checkpoint', '留空用服务端默认版本。', { ph: '服务端默认', mono: true }),
      fText('front.protocol_version', '协议版本', '留空自动协商。', { ph: '自动', mono: true }),
      fText('front.decoding_policy', '解码策略', '', { mono: true }),
      fFile('front.ref_audio', '参考音频', '"训练对齐"布局放进系统提示里的参考音频。默认跟随上面选的音色；只有想单独指定时才选文件。', '跟随音色'),
      fSlider('front.frame_max_dim', '画面最长边', '越大越清楚，也越慢。', { min: 320, max: 2560, step: 32, fmt: (v) => `${v} px` }),
      fSlider('front.frame_quality', '画面质量', 'JPEG 质量。', { min: 0.2, max: 0.95, step: 0.05, fmt: (v) => v.toFixed(2) }),
      fSlider('front.vad_db', '说话阈值', '高于这个音量才算你在说话（回声消除之后）。', { min: -60, max: -10, step: 1, fmt: (v) => `${v} dB` }),
      fSlider('front.end_silence', '句尾静音', '停顿多久算一句话说完（用于转写）。', { min: 0.2, max: 3, step: 0.1, fmt: (v) => `${v.toFixed(1)} s` }),
      fNum('front.max_backlog', '最大积压', '模型跟不上时，积压超过这么多秒就丢弃旧的音频。', { min: 1, max: 30, unit: '秒' }))));
  const asr = h('div', { class: 'card needs-core' },
    h('div', { class: 'card-hd' }, h('div', { class: 'ic' }, px('ear', '#7C8CFF', 22)),
      h('div', null, h('div', { class: 't' }, '语音转写 ASR · 可选'), h('div', { class: 's' }, '将语音片段发送给转写服务，用于核对原话。留空不影响实时对话。清除密钥可停用。'))),
    fSeg('asr.format', '接口协议', '按服务文档选择提交字段。测试只发送半秒静音。', [['transcriptions','file + model'], ['service','audio + service_id']]),
    fText('asr.url', '服务地址', '填服务根地址。两种协议分别请求 /v1/audio/transcriptions 和 /api/v1/asr/transcriptions。', { ph: 'https://…', mono: true }),
    fSecret('asr.api_key', 'API Key', '转写服务的 Bearer 密钥。'),
    fText('asr.model', '模型 ID', '填写转写服务中可用的模型名，响应需含 text。', {mono:true}),
    fNum('asr.service', '服务编号', '由转写服务提供，响应需含 data.text。', { min: 0, max: 9999 }));
  bind(() => {
    const legacy = val('asr.format') === 'service';
    asr.querySelector('[data-key="asr.model"]').closest('.row').hidden = legacy;
    asr.querySelector('[data-key="asr.service"]').closest('.row').hidden = !legacy;
  });
  asr.append(h('div', { class: 'card-ft' }, ...testButton('asr', collector(asr))));
  return [offlineBanner(), lead(`${esc(name())} 的耳朵和嘴：实时听你说、看屏幕、开口回答。改动会自动重连语音会话。`),
    sec('声音', h('span', { class: 'muted' }, '托管服务使用默认音色。MAP 自部署会发送所选的参考音频。')), h('div', { class: 'card needs-core vcard' }, voicePicker({})),
    h('div', { class: 'card' }, row('朗读回答', '没有语音模型（或它没连上）时，用系统声音把回答读出来。',
      tg(() => !!(S.app || {}).tts, (v) => setApp('tts', v, 'happy')))),
    sec('模型'), front, asr];
};
SHEET.brain = () => {
  const brain = h('div', { class: 'card needs-core' });
  const model = watchFocus(h('input', { class: 'inp mono', list: 'modelList', spellcheck: 'false', placeholder: '服务商提供的模型 ID' }));
  const dl = h('datalist', { id: 'modelList' });
  const fillModels = () => { dl.innerHTML = ''; (S.models || []).forEach((m) => dl.append(h('option', { value: m }))); };
  let source;
  bind(() => {
    const next = [val('brain.protocol'), val('brain.base_url'), val('brain.api_key')].join('|');
    if (source !== next) { source = next; S.models = []; fillModels(); }
  });
  bind(() => { if (document.activeElement !== model) model.value = val('brain.model') || ''; });
  model.addEventListener('change', () => { const v = model.value.trim(); if (v !== val('brain.model')) saveField('brain.model', v); });
  model.addEventListener('keydown', (e) => { if (e.key === 'Enter') model.blur(); });
  model.dataset.key = 'brain.model'; model.collect = () => model.value.trim();
  const refresh = h('button', { class: 'btn sm', title: '从接口拉取可用模型' }, '获取列表');
  refresh.onclick = async () => {
    refresh.disabled = true; Orb.busy(true);
    try {
      Settings.commitModelField();
      if (!(await voiceWrite)) return;
      const requested = source;
      const r = await call('settings.models', {});
      if (requested !== source) return;
      S.models = r.models || []; fillModels();
      toast(S.models.length ? `找到 ${S.models.length} 个模型，点输入框选择` : (r.error || '接口没有返回模型列表'), S.models.length ? 'ok' : 'bad');
      Orb.emote(S.models.length ? 'happy' : 'shake');
      if (S.models.length) model.focus();
    } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); } finally { refresh.disabled = false; Orb.busy(false); }
  };
  const budget = fNum('brain.thinking_budget', '思考预算', '每一步最多用于思考的 token。', { min: 1024, max: 32000, unit: 'tokens' });
  const endpoint = fText('brain.base_url', '接口地址', '服务根地址', { ph: 'https://…', mono: true });
  const thinking = row('深思', '打开会延长每一步的等待时间。',
    tg(() => val('brain.thinking') === 'enabled', (v) => save({ 'brain.thinking': v ? 'enabled' : 'disabled' }, null, { react: v ? 'tilt' : 'nod' })), { key: 'brain.thinking' });
  const temperature = fSlider('brain.temperature', '温度', '越低越稳定，动手类任务建议 0.2–0.4。', { min: 0, max: 2, step: 0.05, fmt: (v) => v.toFixed(2) });
  const protocolPicker = h('select', {class:'inp', 'aria-label':'后台接口协议'},
    ...brainProtocols.map(([value, title]) => h('option', {value}, title)));
  protocolPicker.onchange = () => saveField('brain.protocol', protocolPicker.value);
  bind(() => { protocolPicker.value = val('brain.protocol') || 'anthropic'; });
  const [test, result] = testButton('brain');
  let checked;
  bind(() => {
    const protocol = val('brain.protocol');
    const revision = source + '|' + val('brain.model');
    if (checked !== revision) { test.invalidate(); checked = revision; }
    endpoint.querySelector('.lab .d').textContent = brainEndpointHint(protocol);
    thinking.style.display = temperature.style.display = protocol !== 'anthropic' ? 'none' : '';
    budget.style.display = protocol === 'anthropic' && val('brain.thinking') === 'enabled' ? '' : 'none';
  });
  brain.append(
    h('div', { class: 'card-hd' }, h('div', { class: 'ic' }, px('brain', '#C48BFF', 22)),
      h('div', null, h('div', { class: 't' }, '大脑模型'), h('div', { class: 's' }, '电脑操作需要流式工具调用，启用截图时还需支持图像输入。'))),
    row('接口协议', 'OpenAI 官方服务建议使用 Responses。兼容服务按提供商文档选择。', protocolPicker, {key:'brain.protocol'}),
    endpoint,
    fSecret('brain.api_key', 'API Key', '填写后台服务的密钥。更换服务需重新填 Key。'),
    row('模型', '填模型 ID。若服务没有提供模型列表，请直接输入。测试仅验证文本请求。', [model, dl, refresh], { key: 'brain.model', wide: true }),
    thinking, budget);
  brain.append(
    h('div', { class: 'card-ft' }, test, result),
    h('details', { class: 'adv' }, h('summary', null, '高级参数'), h('div', { class: 'rows' },
      temperature,
      fNum('brain.max_tokens', '单步最大输出', '', { min: 256, max: 64000, unit: 'tokens' }),
      fNum('brain.max_steps', '最多步数', '一个任务最多调用几轮工具，超过就停下。', { min: 1, max: 100, unit: '步' }),
      fNum('brain.timeout', '请求超时', '', { min: 10, max: 600, unit: '秒' }),
      fNum('brain.max_retries', '失败重试', '', { min: 0, max: 10, unit: '次' }),
      fToggle('brain.context_screenshot', '任务开始时附带截图', '把你指着的窗口截图一起交给大脑。关掉更快、更省，但它看不到画面。'))));
  return [offlineBanner(), lead('前台把需要想清楚、要动手的事交给大脑。改动下个任务起生效。'), brain,
    sec('终端', h('span', { class: 'muted' }, '大脑在终端里跑命令前，要不要先问你')), shellCard()];
};
// docs/11 §4.1 prompts.override: which plugin's replacement is in effect (the user's own edit always wins over it)
const overrideNote = (P) => {
  if (!P || !(P.plugin_overrides || []).length) return null;
  const w = P.plugin_overrides[0];
  const txt = P.effective_from === 'user'
    ? `插件「${w.plugin_name}」想替换这段提示词（优先级 ${w.priority}），但你自己改过：你的版本优先。恢复默认后插件版本才生效。`
    : `现在生效的是插件「${w.plugin_name}」的替换版本（优先级 ${w.priority}）。你在这里保存的修改会优先于它；停用插件即恢复。`;
  return h('details', { class: 'adv', style: 'margin:6px 18px' }, h('summary', null, txt),
    h('pre', { class: 'muted', style: 'white-space:pre-wrap;max-height:180px;overflow:auto' }, w.text || ''));
};
SHEET.persona = () => {
  const P = (S.prompts || []).find((p) => p.name === 'persona');
  const ta = watchFocus(h('textarea', { class: 'inp', spellcheck: 'false', rows: 7 }));
  ta.value = P ? P.text : '';
  const count = h('span');
  const saveB = h('button', { class: 'btn pri sm', disabled: true }, '保存');
  const resetB = h('button', { class: 'btn ghost sm' }, '恢复默认');
  const sync = () => { count.textContent = `${ta.value.length} 字`; saveB.disabled = !P || ta.value === P.text; resetB.style.display = P && P.modified ? '' : 'none'; };
  ta.addEventListener('input', sync); sync();
  const doSave = async () => {
    if (!P || ta.value === P.text) return;
    try { const r = await call('prompts.set', { name: 'persona', text: ta.value }); P.text = ta.value; P.modified = ta.value !== P.default_text; sync(); toast(EFFECT[r.effect] || '已保存'); Orb.emote('proud'); }
    catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
  };
  saveB.onclick = doSave;
  resetB.onclick = async () => {
    try { const r = await call('prompts.reset', { name: 'persona' }); P.text = r.text ?? P.default_text; P.modified = false; ta.value = P.text; sync(); toast('人设已恢复默认'); Orb.emote('nod'); }
    catch (e) { toast(errText(e), 'bad'); }
  };
  S.onSave = doSave;
  S.dirty = () => P && ta.value !== P.text;

  const rules = () => (val('behavior.rules') || []).slice();
  const list = h('div', { class: 'rules' });
  bind(() => {
    list.innerHTML = '';
    const rs = rules();
    if (!rs.length) list.append(h('div', { class: 'empty-rules' }, '还没有约定。写下你希望它一直遵守的事，比如"不要用表情符号"。'));
    rs.forEach((r, i) => {
      const tx = h('div', { class: 'tx', contenteditable: 'plaintext-only', spellcheck: 'false' }, r);
      tx.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); tx.blur(); } if (e.key === 'Escape') { tx.textContent = r; tx.blur(); } });
      tx.addEventListener('blur', () => {
        const v = tx.textContent.trim(); if (v === r) return;
        const next = rules(); if (v) next[i] = v; else next.splice(i, 1);
        save({ 'behavior.rules': next }, v ? '约定已更新' : '已删除这条约定', { link: L.rules });
      });
      list.append(h('div', { class: 'rule' }, tx, h('button', { class: 'btn ghost sm x', onclick: () => { const n = rules(); n.splice(i, 1); save({ 'behavior.rules': n }, '已删除这条约定', { link: L.rules }); } }, '删除')));
    });
  });
  const addIn = watchFocus(h('input', { class: 'inp', placeholder: '加一条约定，回车保存', spellcheck: 'false' }));
  const add = (text) => { const v = (text ?? addIn.value).trim(); if (!v) return; addIn.value = ''; save({ 'behavior.rules': [...rules(), v] }, '约定好了', { link: L.rules }); };
  addIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') add(); });
  const ideas = ['不要用表情符号', '涉及金额时保留两位小数', '写给别人的消息先给我看一眼', '回答技术问题时先给结论，再给步骤', '称呼我"你"，不要用"您"'];
  const chips = h('div', { class: 'chips' });
  bind(() => { chips.innerHTML = ''; ideas.filter((t) => !rules().includes(t)).forEach((t) => chips.append(h('span', { class: 'chip', onclick: () => add(t) }, '+ ' + t))); chips.style.display = chips.children.length ? '' : 'none'; });

  return [
    offlineBanner(),
    lead('名字、语言、话量和分寸可以在主页上直接摆弄；这里是完整的性格描述和全部约定。'),
    sec('人设'),
    h('div', { class: 'card needs-core' }, overrideNote(P), h('div', { class: 'pane' }, ta),
      h('div', { class: 'editor-foot' }, count, h('span', null, '· 前台和大脑共用 · 可用 {{name}}'), h('span', { class: 'sp' }), resetB, saveB)),
    sec('说话方式'),
    h('div', { class: 'card needs-core' },
      fSeg('behavior.language', '语言', '"跟随你"：你用什么语言，它就用什么语言回答。', [['auto', '跟随你'], ['zh', '中文'], ['en', 'English']]),
      fSeg('behavior.verbosity', '话量', '影响口头回答和屏幕上结果的详略。', [['brief', '简短'], ['normal', '适中'], ['detailed', '详细']])),
    sec('分寸'),
    h('div', { class: 'card needs-core' },
      fToggle('behavior.only_when_called', '只在叫名字时开口', `不叫"${esc(name())}"就不插话，即使它听到了你在说话。`),
      fToggle('behavior.act_directly', '直接动手，不用先教', '问"怎么做 X"时直接替你做完，而不是一步步指给你看。'),
      fToggle('behavior.confirm_all', '任何操作前都先确认', '默认只有发送、删除、提交这类有后果的操作才确认。打开后，点击和输入也要你点头。')),
    sec('约定', h('span', { class: 'link', onclick: () => preview('brain') }, '查看最终提示词 →')),
    h('div', { class: 'card needs-core' }, list, h('div', { class: 'adder' }, addIn, h('button', { class: 'btn', onclick: () => add() }, '添加')),
      chips,
      fToggle('behavior.rules_to_front', '前台也遵守这些约定', '关掉后只有大脑遵守。前台提示词越短，语音模型越稳定。'),
      fToggle('settings.self_manage', '可以在对话里改', `你说"以后别用表情符号""把第二条删了""换成低沉男声"，${esc(name())} 会直接改约定和声音。`)),
  ];
};
SHEET.memory = () => {
  const input = watchFocus(h('input', { placeholder: `让 ${name()} 记住…（回车）`, spellcheck: 'false' }));
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') remember(input).then(paint); });
  const search = watchFocus(h('input', { class: 'inp search', placeholder: '搜索', spellcheck: 'false' }));
  const grid = h('div', { class: 'mems' });
  const emptyBox = h('div');
  function paint() {
    const q = search.value.trim().toLowerCase();
    const list = (S.memory || []).filter((m) => !q || m.text.toLowerCase().includes(q));
    grid.innerHTML = ''; emptyBox.innerHTML = '';
    if (!list.length) {
      emptyBox.append(h('div', { class: 'empty' }, h('div', { class: 't' }, q ? '没有找到' : '还什么都没记住'),
        h('div', null, q ? '换个词试试。' : `写下你的偏好、常用信息、习惯，${name()} 每次做事前都会参考。也可以直接对它说"记住……"。`)));
      return;
    }
    list.forEach((m) => {
      const tx = h('div', { class: 'tx', contenteditable: 'plaintext-only', spellcheck: 'false' }, m.text);
      tx.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); tx.blur(); } if (e.key === 'Escape') { tx.textContent = m.text; tx.blur(); } });
      tx.addEventListener('blur', async () => {
        const v = tx.textContent.trim(); if (v === m.text) return;
        if (!v) { tx.textContent = m.text; return; }
        try { await call('memory.update', { id: m.id, text: v }); m.text = v; toast('已更新'); Orb.emote('nod'); } catch (e) { tx.textContent = m.text; toast(errText(e), 'bad'); }
      });
      const del = h('button', { class: 'btn ghost sm danger', onclick: async () => {
        try { await call('memory.delete', { id: m.id }); await loadMemory(); paint(); refreshBinds(); toast('已忘记'); Orb.emote('oops'); } catch (e) { toast(errText(e), 'bad'); }
      } }, '忘记');
      grid.append(h('div', { class: 'mem' }, tx, h('div', { class: 'ft' },
        h('span', { class: 'who' + (m.source === 'genie' ? ' genie' : '') }, h('i'), m.source === 'genie' ? `${name()} 记的` : '你写的'),
        h('span', null, '· ' + ago(m.updated || m.created)), h('span', { class: 'sp' }), del)));
    });
  }
  search.addEventListener('input', paint);
  paint();
  const clearAll = async () => {
    const r = await call('app.confirm', { title: `清空 ${name()} 的全部记忆？`, message: '这会删除所有记忆，不能撤销。', ok: '全部清空', danger: true });
    if (!r.ok) return;
    try { await call('memory.clear'); await loadMemory(); paint(); refreshBinds(); toast('已清空'); Orb.emote('dizzy'); } catch (e) { toast(errText(e), 'bad'); }
  };
  return [
    offlineBanner(),
    lead(`大脑每个任务都会参考这些；和 ${esc(name())} 语音聊天时，它会在需要时自己翻记忆。你说"记住……"，它也会直接记下来。点文字可以直接改。`),
    h('div', { class: 'mem-top needs-core' }, h('div', { class: 'composer' }, px('plus', '#9AA6FF'), input), search),
    h('div', { class: 'needs-core' }, grid, emptyBox),
    sec('设置'),
    h('div', { class: 'card needs-core' },
      fToggle('memory.enabled', '使用记忆', '关掉后大脑看不到任何记忆，也不能新增。'),
      fToggle('memory.auto', `允许 ${esc(name())} 自己记`, '你说"记住……"，或者它发现了你稳定的偏好时，会自动记下来。不会记密码这类敏感信息。'),
      fToggle('memory.to_front', '直接写进前台提示词', '语音模型平时会在需要时自己查记忆（很快，不经过大脑）。打开后，最近的记忆会直接写进它的提示词：不用查，但提示词变长、反应可能变慢。'),
      row('清空全部记忆', '不能撤销。', h('button', { class: 'btn danger', onclick: clearAll }, '清空…'))),
  ];
};
function voiceInputRow() {
  const select = h('select', { class: 'inp', 'aria-label': '收音设备', style: 'max-width:240px;cursor:pointer' });
  const retry = h('button', { class: 'btn sm', onclick: () => apply() }, '重试');
  const item = row('收音设备', '只影响 Genie 的语音对话。', [select, retry]);
  const desc = item.querySelector('.d');
  desc.setAttribute('aria-live', 'polite');
  let last = '';
  const refresh = bind(() => {
    const a = S.app || {}, mic = a.voiceInput || {}, devices = mic.devices || [];
    const missing = mic.uid && !devices.some(d => d.uid === mic.uid);
    const signature = JSON.stringify([devices, mic.system, missing, mic.name]);
    if (last !== signature) {
      last = signature;
      select.replaceChildren(new Option('跟随系统' + (mic.system ? `（${mic.system}）` : ''), ''),
        ...devices.map(d => new Option(d.name, d.uid)));
      if (missing) select.add(new Option(`${mic.name || '所选设备'}（已断开）`, mic.uid));
    }
    select.value = mic.uid || '';
    const issue = missing ? '设备已断开，重新连接后会自动恢复。' : mic.problem;
    retry.style.display = issue && !missing && a.voiceOn ? '' : 'none';
    desc.style.color = issue ? 'var(--ember)' : '';
    desc.textContent = issue || (!a.voiceOn ? '已关闭「听」，打开后使用所选设备。'
      : mic.active ? `正在使用 ${mic.active}。只影响 Genie 的语音对话。` : '只影响 Genie 的语音对话，不更改系统输入。');
  });
  async function apply() {
    select.disabled = retry.disabled = true;
    await setApp('voiceInput', select.value);
    select.disabled = retry.disabled = false;
    refresh();
  }
  select.onchange = apply;
  return item;
}
SHEET.senses = () => {
  const perm = (key, n, d, how) => {
    const ctl = h('span');
    bind(() => {
      const p = (S.app || {}).permissions || {};
      const ok = key === 'mic' ? p.mic === 'granted' : !!p[key];
      ctl.innerHTML = '';
      ctl.append(ok ? h('span', { class: 'res ok', style: 'color:var(--tide)' }, '✓ 已授权')
        : h('button', { class: 'btn sm', onclick: () => call('app.open', { target: key }) }, key === 'mic' && p.mic === 'ask' ? '允许' : how));
    });
    return row(n, d, ctl);
  };
  const appTg = (key, react) => tg(() => key === 'login' ? (S.app || {}).login === 'on' : ['eyes', 'hands', 'speak'].includes(key) ? (S.app || {})[key] !== false : !!(S.app || {})[key], (v) => setApp(key, v, react));
  const key = (keys, what) => h('div', { class: 'key' }, h('span', { class: 'w' }, what),
    h('span', { class: 'cap' }, keys.map((k) => k.startsWith('~') ? h('em', null, k.slice(1)) : h('kbd', null, k))));
  return [
    lead(`${esc(name())} 在桌面上怎么出现、怎么听你说话、可以碰什么。这些设置保存在 App 里，不需要大脑在线。`),
    sec('感官权限'),
    h('div', { class: 'card' },
      perm('screen', '屏幕录制 · 眼睛', '看见屏幕画面，截图和识别文字。没有它，它就像蒙着眼睛。', '去授权'),
      perm('mic', '麦克风 · 耳朵', '听见你说话。', '去授权'),
      perm('ax', '辅助功能 · 手', '读取界面元素、替你点击和输入。没有它就只能看截图。', '去授权')),
    sec('感官开关'),
    lead('和指针停在光球上时出现的那四个一样，点哪边都行。'),
    h('div', { class: 'card' },
      row('听 · 语音对话', '打开麦克风，和前台语音模型实时对话。关掉后只能打字。', appTg('voiceOn', 'surprise')),
      voiceInputRow(),
      row('说 · 出声', '关掉后它不出声，只用字幕回答（连接器的通知也只显示不念）。', appTg('speak', 'happy')),
      row('看 · 允许看屏幕', '关掉后它闭上眼睛：语音模型收到的是黑画面，大脑也不能截图或识别屏幕文字（仍可读取界面元素）。', appTg('eyes', 'surprise')),
      row('做 · 允许操作电脑', '关掉后它只能看和说，不能点击、输入或移动窗口。', appTg('hands', 'wave'))),
    sec('手势与快捷键'),
    h('div', { class: 'card', style: 'padding:6px 20px' }, h('div', { class: 'keys' },
      key(['点圆球'], '打开输入框'), key(['右键圆球'], '打开菜单'),
      key(['⌥', '~按住'], '指认指针下的东西'), key(['⌥', '⇧'], '追加指认（可多选）'),
      key(['⌥', '~按住时点一下 / ', '␣'], '就它提问'),
      key(['⌥', '~双击'], '说出要做的事'), key(['⌃', '⌥', 'Space'], '同上'),
      key(['Esc'], '叫停所有动作'), key(['⌘', ','], '打开设置'))),
  ];
};
/* ================================================================== 卡片: the cards the user kept (docs/02 §7.8) */
const CARD_KIND = { glimpse: '小卡片', panel: '卡片', canvas: '宽卡片', stage: '大画布', widget: '桌面小控件' };
SHEET.cards = () => {
  const grid = h('div', { class: 'sc-grid' });
  const empty = h('div', { class: 'sc-empty' }, h('div', { class: 'sc-empty-ic' }, px('cards', '#7C8CFF', 30)),
    h('div', null, '还没有保存的卡片。'),
    h('div', { class: 'muted' }, '卡片右上角的书签按钮（或右键 › 保存卡片）会把它现在的内容和大小留下来，以后在这里一键放回桌面。'));
  const q = watchFocus(h('input', { class: 'inp sc-q', placeholder: '找卡片：标题或内容', spellcheck: 'false' }));
  const view = h('div', { class: 'sc-view' });
  let cards = [], rev = null;
  const load = async () => { try { const r = await call('app.savedCards'); cards = r.cards || []; } catch (e) { cards = []; } paint(); };
  const restore = async (c, after) => {
    try { await call('app.cardRestore', { id: c.id }); toast(c.onScreen ? '在桌面上了' : '放回桌面了'); Orb.emote('happy'); after && after(); setTimeout(load, 600); }
    catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
  };
  const remove = async (c) => {
    const r = await call('app.confirm', { title: `删除保存的「${c.title || '卡片'}」？`, message: '只删掉保存的这一份；桌面上开着的那张不受影响。', ok: '删除', danger: true });
    if (!r.ok) return;
    try { await call('app.cardDelete', { id: c.id }); toast('删掉了'); Orb.emote('nod'); load(); } catch (e) { toast(errText(e), 'bad'); }
  };
  const rename = (c, el) => {
    const i = h('input', { class: 'inp sc-rename', value: c.title || '', spellcheck: 'false' });
    el.replaceWith(i); i.focus(); i.select();
    const done = async (keep) => {
      const t = i.value.trim();
      if (keep && t && t !== c.title) { try { await call('app.cardRename', { id: c.id, title: t }); c.title = t; } catch (e) { toast(errText(e), 'bad'); } }
      paint();
    };
    i.addEventListener('keydown', (e) => { if (e.key === 'Enter') done(true); if (e.key === 'Escape') done(false); });
    i.addEventListener('blur', () => done(true));
  };
  const meta = (c) => [CARD_KIND[c.kind] || '卡片', c.w ? `${Math.round(c.w)}×${Math.round(c.h || 0) || '自动'}` : null, `保存于 ${ago(c.savedAt)}`].filter(Boolean).join(' · ');
  const tags = (c) => h('span', { class: 'sc-tags' }, c.onScreen ? h('i', { class: 'sc-tag on' }, '在桌面上') : null, c.pinned ? h('i', { class: 'sc-tag' }, '固定') : null,
    String(c.origin || '').startsWith('plugin:') ? h('i', { class: 'sc-tag', title: '来自插件的卡片整套：' + c.origin.split(':')[1] }, '插件') : null);
  const thumb = (c, big) => c.thumb ? h('img', { src: c.thumb, alt: c.title || '' })
    : h('div', { class: 'sc-nothumb' + (big ? ' big' : '') }, h('b', null, c.title || '卡片'), h('span', null, (c.text || '').slice(0, big ? 600 : 140)));
  /* the big preview: the picture at full size, its text, and the same actions */
  const open = (c) => {
    view.innerHTML = '';
    const close = () => { view.classList.remove('on'); };
    view.append(h('div', { class: 'sc-veil', onclick: close }),
      h('div', { class: 'sc-box' },
        h('div', { class: 'sc-box-hd' }, h('b', null, c.title || '卡片'), tags(c), h('span', { class: 'grow' }),
          h('button', { class: 'btn ghost sm', onclick: close }, '关闭')),
        h('div', { class: 'sc-box-img' }, thumb(c, true)),
        c.text ? h('div', { class: 'sc-box-text' }, c.text.slice(0, 1200)) : null,
        h('div', { class: 'sc-box-act' }, h('span', { class: 'muted' }, meta(c)), h('span', { class: 'grow' }),
          h('button', { class: 'btn ghost sm', onclick: () => { close(); remove(c); } }, '删除'),
          h('button', { class: 'btn pri', onclick: () => restore(c, close) }, c.onScreen ? '在桌面上显示' : '放到桌面'))));
    view.classList.add('on');
    Orb.look(view, 3000);
  };
  function paint() {
    const term = q.value.trim().toLowerCase();
    const shown = cards.filter((c) => !term || `${c.title} ${c.text}`.toLowerCase().includes(term));
    grid.innerHTML = '';
    q.style.display = cards.length > 6 ? '' : 'none';
    empty.style.display = cards.length ? 'none' : '';
    shown.forEach((c) => {
      const title = h('div', { class: 'sc-t', title: '双击改名' }, c.title || '卡片');
      title.ondblclick = () => rename(c, title);
      grid.append(h('div', { class: 'sc-tile' + (c.onScreen ? ' live' : '') },
        h('button', { class: 'sc-thumb', title: '看大图', onclick: () => open(c) }, thumb(c, false)),
        h('div', { class: 'sc-info' }, title, tags(c)),
        h('div', { class: 'sc-meta muted' }, meta(c)),
        h('div', { class: 'sc-act' },
          h('button', { class: 'btn sm pri', onclick: () => restore(c) }, c.onScreen ? '显示' : '放到桌面'),
          h('button', { class: 'btn sm ghost', onclick: () => open(c) }, '预览'),
          h('span', { class: 'grow' }),
          h('button', { class: 'btn sm ghost sc-del', title: '删除这张保存的卡片', onclick: () => remove(c) }, '删除'))));
    });
    if (cards.length && !shown.length) grid.append(h('div', { class: 'muted sc-none' }, '没有对得上的卡片。'));
  }
  q.addEventListener('input', paint);
  bind(() => { const r = ((S.app || {}).savedCards || {}).rev; if (r !== rev) { rev = r; load(); } });
  return [
    lead('保存下来的卡片：卡片右上角的书签按钮（或右键 › 保存卡片）会把它<b>当时的内容</b>和你拖出来的大小留下来。在这里预览、双击标题改名，或者一键放回桌面。'),
    q, grid, empty, view,
    sec('预设', h('span', { class: 'muted' }, '插件带来的整套卡片 · 放到桌面后就是你的保存卡片')),
    presetsCard(load),
    sec('服务', h('span', { class: 'muted' }, '卡片的后端：Genie 在这台 Mac 上帮它们跑着')),
    servicesCard(),
    sec('设置'),
    h('div', { class: 'card' },
      row('重启后恢复卡片', '退出或重启以后，桌面上的卡片原样回来：内容、位置、你拖出来的大小、固定、收在边上的那一摞和卡片集合都在。任务进度和等你回答的问题不会回来。',
        tg(() => (S.app || {}).restoreCards !== false, (v) => setApp('restoreCards', v, v ? 'happy' : 'nod'))),
      row('收进哪边', '卡片展示几秒后收进屏幕边，叠成一摞（像文件夹里错开的文件）；指针沿着那一摞滑过去，碰到哪张就在那个位置弹出哪张，离开了再收回原位。右键卡片也能马上收。默认收进离它更近的一边，这里可以强制。', (() => {
        const opts = [['auto', '自动'], ['left', '左边'], ['right', '右边']];
        const box = h('div');
        bind(() => {
          box.innerHTML = '';
          const cur = (S.app || {}).cardDock || 'auto';
          box.append(h('div', { class: 'actions' }, ...opts.map(([v, t]) => h('button', {
            class: 'btn sm' + (v === cur ? ' pri' : ''), onclick: () => setApp('cardDock', v, 'nod'),
          }, t))));
        });
        return box;
      })())),
  ];
};

/* 预设 (docs/11 §5): card sets from enabled plugins. 放到桌面 makes them saved cards (a card the user already has from the
   set is left as they made it) and shows them — several in one collection. */
function presetsCard(reloadSaved) {
  const card = h('div', { class: 'card needs-core sc-presets' });
  let list = null, busy = null, rev = null;
  const load = async () => { try { list = (await call('plugins.presets')).presets || []; } catch (e) { list = []; } paint(); };
  const place = async (p) => {
    busy = p.origin; paint();
    try {
      const r = await call('plugins.preset_place', { id: p.plugin, set: p.id });
      toast(r.added ? `放到桌面了（新加 ${r.added} 张）` : '放到桌面了（用的是你之前的那几张）'); Orb.emote('happy');
      reloadSaved && setTimeout(reloadSaved, 600);
    } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
    busy = null; paint();
  };
  function paint() {
    card.innerHTML = '';
    if (list === null) { card.append(h('div', { class: 'muted svc-empty' }, '加载中…')); return; }
    if (!list.length) { card.append(h('div', { class: 'muted svc-empty' }, '启用的插件里还没有卡片整套。装一个卡片包插件（比如内置的「专注计时」）后会出现在这里。')); return; }
    list.forEach((p) => card.append(h('div', { class: 'svc-row' },
      h('div', { class: 'svc-hd' }, px('cards', '#7C8CFF', 12), h('b', null, p.title), h('span', { class: 'tl-tag custom' }, '插件 · ' + (p.plugin_name || p.plugin)),
        h('span', { class: 'muted' }, `${(p.cards || []).length} 张`), h('span', { class: 'grow' }),
        h('button', { class: 'btn sm pri', disabled: busy === p.origin, onclick: () => place(p) }, busy === p.origin ? h('i', { class: 'spin' }) : null, '放到桌面')),
      p.description ? h('div', { class: 'svc-meta muted' }, p.description) : null,
      h('div', { class: 'svc-meta muted' }, (p.cards || []).map((c) => c.title).join(' · ')))));
  }
  bind(() => { const r = ((S.core.status || {}).plugins || {}).rev; if (r !== rev) { rev = r; load(); } });
  paint();
  return card;
}

/* 服务 (docs/02 §7.13): the backends cards use, run by Genie on this Mac */
const SVC_STATE = { running: ['ok', '运行中'], starting: ['busy', '启动中'], stopped: ['idle', '已停止'], crashed: ['bad', '一直崩溃'],
  waiting_approval: ['warn', '等你允许'] };
function servicesCard() {
  const card = h('div', { class: 'card needs-core svc-card' });
  let list = [], idle = 10, rev = null;
  const load = async () => { try { const r = await call('services.list'); list = r.services || []; idle = r.idle_stop || 10; } catch (e) { list = []; } paint(); };
  const act = async (sv, action, okText) => {
    if (action === 'delete') {
      const r = await call('app.confirm', { title: `删除服务「${sv.title}」？`, message: '会停掉它，并删掉它的代码和日志（在 Genie 的文件夹里）。用到它的卡片会显示连不上。', ok: '删除', danger: true });
      if (!r.ok) return;
    }
    try { await call('services.action', { name: sv.name, action }); toast(okText); Orb.emote(action === 'delete' || action === 'stop' ? 'nod' : 'happy'); }
    catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
    load();
  };
  const logs = async (sv) => {
    const dr = $('#drawer'), veil = $('#veil');
    dr.innerHTML = '';
    const pre = h('pre', null, '加载中…');
    const refresh = async () => { try { const r = await call('services.logs', { name: sv.name, lines: 400 }); pre.textContent = r.logs || '（还没有日志）'; pre.scrollTop = pre.scrollHeight; } catch (e) { pre.textContent = errText(e); } };
    dr.append(h('div', { class: 'dh' }, h('div', null, h('div', { class: 't' }, `${sv.title} · 日志`), h('div', { class: 's mono' }, sv.folder)),
      h('span', { class: 'grow' }), h('button', { class: 'btn sm', onclick: refresh }, '刷新'),
      h('button', { class: 'btn ghost sm', onclick: closeDrawer }, '关闭')), pre);
    dr.classList.add('on'); veil.classList.add('on');
    refresh();
  };
  function paint() {
    card.innerHTML = '';
    if (!list.length) {
      card.append(h('div', { class: 'muted svc-empty' }, `还没有服务。让 Claude Code 或 ${esc(name())} 做一张需要后端的卡片时（比如“做一张访问计数卡，带个小服务记数”），它会把服务交给 Genie 托管，第一次运行前会先问你。`));
      return;
    }
    list.forEach((sv) => {
      const [dot, word] = SVC_STATE[sv.state] || ['idle', sv.state];
      const up = sv.uptime ? (sv.uptime > 3600 ? `${Math.floor(sv.uptime / 3600)} 小时` : sv.uptime > 60 ? `${Math.floor(sv.uptime / 60)} 分钟` : `${sv.uptime} 秒`) : '';
      const meta = [word, sv.state === 'running' ? `端口 ${sv.port}` : null, up ? `已运行 ${up}` : null, sv.restarts ? `重启过 ${sv.restarts} 次` : null,
        sv.used ? '有卡片在用' : (sv.state === 'running' ? `没卡片用，${idle} 分钟后停` : null)].filter(Boolean).join(' · ');
      const running = sv.state === 'running' || sv.state === 'starting';
      card.append(h('div', { class: 'svc-row' },
        h('div', { class: 'svc-hd' }, h('i', { class: 'dot ' + dot }), h('b', null, sv.title), h('span', { class: 'muted mono' }, `svc://${sv.name}`),
          h('span', { class: 'grow' }),
          h('button', { class: 'btn ghost sm', onclick: () => logs(sv) }, '日志'),
          running ? h('button', { class: 'btn ghost sm', onclick: () => act(sv, 'restart', '重启了') }, '重启') : h('button', { class: 'btn sm', onclick: () => act(sv, 'start', sv.state === 'waiting_approval' ? '桌面上会问你允不允许' : '启动了') }, '启动'),
          running ? h('button', { class: 'btn ghost sm', onclick: () => act(sv, 'stop', '停掉了') }, '停止') : null,
          h('button', { class: 'btn ghost sm svc-del', onclick: () => act(sv, 'delete', '删掉了') }, '删除')),
        h('div', { class: 'svc-meta muted' }, meta),
        h('div', { class: 'svc-cmd mono' }, sv.cmd),
        sv.detail ? h('div', { class: 'svc-detail' + (sv.state === 'crashed' ? ' bad' : '') }, sv.detail) : null));
    });
  }
  bind(() => { const r = ((S.core.status || {}).services || {}).rev; if (r !== rev) { rev = r; if (S.core.connected) load(); } });
  return card;
}

/* ================================================================== 形象: how Genie looks and behaves on its own */
SHEET.look = () => {
  const tone = (k, n) => {
    const el = h('div', { class: `tone ${k}`, onclick: () => setApp('mistTone', k, 'nod') }, h('div', { class: 'sw2' }, h('span', null, '好，我来。')), h('div', { class: 'n' }, n));
    bind(() => el.classList.toggle('on', (S.app || {}).mistTone === k));
    return el;
  };
  return [
    lead(`${esc(name())} 长什么样、闲着时做什么、字幕是什么样子。都是偏好，随时改，不需要大脑在线。卡片的设置在「卡片」里。`),
    sec('颜色主题'),
    themeCard(),
    sec('待机小动作'),
    actsCard(),
    sec('字幕'),
    h('div', { class: 'card' }, row('字幕底色', '字幕背后那层光的颜色。石墨最清楚，几乎不透光。', h('div', { class: 'tones-big' }, tone('dark', '石墨'), tone('light', '月白'), tone('auto', '跟随系统')), { top: true })),
  ];
};
/** 颜色主题 (docs/02 §3.1): the orb, the edge glow, cards and this page all switch together. */
function themeCard() {
  const card = h('div', { class: 'card' });
  bind(() => {
    card.innerHTML = '';
    const a = S.app || {}, list = a.themes || [];
    // a plugin theme whose plugin went away: the app is back on the default one
    const cur = list.some((t) => t.id === a.theme) ? a.theme : 'starlight';
    const grid = h('div', { class: 'themes' }, ...list.map((t) => {
      const b = h('button', { class: 'theme' + (t.id === cur ? ' on' : '') + (t.plugin ? ' plug' : ''), title: t.plugin ? `${t.name} · 来自插件「${t.plugin}」` : t.name, onclick: () => setApp('theme', t.id, 'happy') },
        h('span', { class: 'th-orb', style: `--c:${t.ion};--h:${t.orchid}` }),
        h('span', { class: 'th-dots' }, ...['tide', 'orchid', 'ember'].map((k) => h('i', { style: `background:${t[k]}` }))),
        h('span', { class: 'th-n' }, t.name), t.plugin ? h('span', { class: 'th-tag' }, '插件') : null);
      return b;
    }));
    card.append(row('Genie 的颜色', '光球、屏幕边缘的光、卡片和选项按钮的强调色、这个设置页，一起换。', null, { top: true }), grid);
  });
  return card;
}
/** 待机小动作 (docs/02 §5.7): what the orb does on its own while nobody needs it. */
const ACT_EVERY = [[300, '很少', '约 5 分钟一次'], [120, '偶尔', '约 2 分钟一次'], [60, '常常', '约 1 分钟一次'], [20, '一直', '约 20 秒一次']];
const ACT_LEN = [[8, '短', '8 秒'], [15, '中', '15 秒'], [30, '长', '30 秒']];
function actsCard() {
  const card = h('div', { class: 'card' });
  const near = (list, v) => list.reduce((b, x) => (Math.abs(x[0] - v) < Math.abs(b[0] - v) ? x : b), list[0])[0];
  const seg = (list, cur, key) => h('div', { class: 'actions' }, ...list.map(([v, t, d]) => h('button', {
    class: 'btn sm' + (v === cur ? ' pri' : ''), title: d, onclick: () => setApp(key, v, 'nod'),
  }, t)));
  bind(() => {
    card.innerHTML = '';
    const a = S.app || {};
    const on = a.idleActs !== false;
    const music = a.music || {};
    card.append(
      row('待机时偶尔做点小动作', `没人找 ${name()} 的时候，它会自己找点事做：看书、打游戏、吹泡泡、喝咖啡、看星星……你一碰它、开口或有任务就停。深睡之后不再做。`,
        tg(() => (S.app || {}).idleActs !== false, (v) => setApp('idleActs', v, v ? 'happy' : 'nod'))),
      row('多久一次', '大概的间隔，每次会随机一点。', on ? seg(ACT_EVERY, near(ACT_EVERY, a.idleActEvery || 120), 'idleActEvery') : h('span', { class: 'muted' }, '已关闭')),
      row('每次多长', '', on ? seg(ACT_LEN, near(ACT_LEN, a.idleActLength || 15), 'idleActLength') : h('span', { class: 'muted' }, '已关闭')),
      row('听歌时戴上耳机', '音乐软件（Apple 音乐、Spotify、网易云音乐、QQ 音乐、酷狗、酷我、播客……）正在出声时，它戴上耳机跟着摇，不睡觉。' +
        (music.playing ? `　现在：在听「${esc(music.app || '音乐')}」` : ''),
        tg(() => (S.app || {}).musicAct !== false, (v) => setApp('musicAct', v, 'happy'))),
      row('试一下', '桌面上的光球现在就演一个。', null, { top: true }),
      h('div', { class: 'actions acts-try' }, ...(a.acts || []).map((x) => h('button', {
        class: 'btn sm ghost', title: x.plugin ? `来自插件「${x.plugin}」，也会出现在随机的小动作里` : '',
        onclick: async () => { try { await call('app.act', { name: x.id }); Orb.emote('happy'); } catch (e) { toast(errText(e), 'bad'); } },
      }, x.name, x.plugin ? h('span', { class: 'tl-tag' }, '插件') : null))));
  });
  return card;
}
/** 终端: which commands run without asking, and the 放行 window (docs/04 §7.7). */
const SHELL_LEVELS = [
  ['ask', '每条都问', '任何命令都先给你看，你点头才跑。'],
  ['read', '只读不问', '看文件、查 git 状态这类只读命令直接跑；会改动的先问。'],
  ['write', '改文件不问', '创建、修改文件、跑项目脚本也直接跑；删除、联网、装软件、sudo 仍然先问。'],
  ['all', '全部放行', '什么命令都不问。只在你完全信任当前任务时用。'],
];
function shellCard() {
  const card = h('div', { class: 'card needs-core' });
  let timer = 0;
  const paint = () => {
    card.innerHTML = '';
    const cur = val('shell.allow') || 'read';
    const until = ((S.core.status || {}).shell || {}).window_until || 0;
    const left = Math.max(0, until - Date.now() / 1000);
    const opts = h('div', { class: 'sh-levels' }, ...SHELL_LEVELS.map(([v, t, d], i) => h('button', {
      class: 'sh-level' + (v === cur ? ' on' : '') + (v === 'all' ? ' risky' : ''),
      onclick: () => { if (v !== cur) save({ 'shell.allow': v }, `终端：${t}`, { react: v === 'all' ? 'surprise' : 'nod' }); },
    }, h('span', { class: 'sh-bar' }, ...[0, 1, 2, 3].map((k) => h('i', { class: k <= i ? 'lit' : '' }))), h('b', null, t), h('span', null, d))));
    const win = left > 0
      ? h('div', { class: 'sh-window on' }, h('i', { class: 'dot ok' }), h('span', null, `正在放行：所有命令都直接跑，还剩 ${Math.floor(left / 60)}:${String(Math.floor(left % 60)).padStart(2, '0')}`),
        h('span', { class: 'grow' }), h('button', { class: 'btn sm', onclick: async () => { try { const r = await call('shell.window', { seconds: 0 }); setWindow(r); toast('已结束放行'); } catch (e) { toast(errText(e), 'bad'); } } }, '现在结束'))
      : h('div', { class: 'sh-window' }, h('span', null, `${name()} 问你要不要跑某条命令时，可以选「放行 5 分钟」：之后 5 分钟内的命令都不再问，到时自动恢复。`),
        h('span', { class: 'grow' }), h('button', { class: 'btn sm ghost', onclick: async () => { try { const r = await call('shell.window', { seconds: 300 }); setWindow(r); toast('放行 5 分钟'); } catch (e) { toast(errText(e), 'bad'); } } }, '现在放行 5 分钟'));
    const localRow = row('访问本机服务不用问',
      `只连这台 Mac 上的服务（<code>localhost</code>、<code>127.0.0.1</code>）的 curl / wget 直接跑，比如做一张连本地接口的卡片时查一下数据——不出这台电脑，不算联网。` +
      `存成文件、走代理、连外网的照样会问。`,
      tg(() => val('shell.localhost') !== false, (v) => save({ 'shell.localhost': v }, v ? '访问本机服务不再问' : '访问本机服务也会先问', { react: v ? 'happy' : 'nod' })),
      { key: 'shell.localhost' });
    localRow.classList.add('sh-local');
    card.append(row('不用问就能跑的命令', '大脑在终端里跑命令前，按这里决定要不要先问你。', null, { top: true }), opts, win, localRow);
    clearTimeout(timer);
    if (left > 0 && card.isConnected !== false) timer = setTimeout(paint, 1000);
  };
  const setWindow = (r) => { S.core.status.shell = { ...(S.core.status.shell || {}), window_until: (r && r.window_until) || 0 }; paint(); };
  bind(paint);
  return card;
}
const PROMPT_META = {
  persona: ['人设', '前台和大脑共用'],
  front_task: ['前台任务说明', 'O5 · 什么时候开口、怎么交给大脑'],
  brain_system: ['大脑系统提示词', '工作方式、风险分级、信息归位'],
  front_protocol: ['O5 协议头', '训练对齐的协议说明 · 慎改'],
};
let promptSel = 'front_task';
SHEET.prompts = () => {
  const ps = S.prompts || [];
  if (!ps.find((p) => p.name === promptSel) && ps[0]) promptSel = ps[0].name;
  const P = ps.find((p) => p.name === promptSel);
  const list = h('div', { class: 'pr-list' }, ps.map((p) => {
    const [t, s] = PROMPT_META[p.name] || [p.title || p.name, ''];
    return h('div', { class: 'pr-i' + (p.name === promptSel ? ' on' : ''), onclick: () => {
      if (p.name === promptSel) return;
      const sw = () => { promptSel = p.name; S.dirty = null; openSheet('prompts', { force: true }); };
      if (S.dirty && S.dirty()) call('app.confirm', { title: '有改动还没保存', message: '切换会丢掉没保存的改动。', ok: '丢掉改动', danger: true }).then((r) => { if (r.ok) sw(); });
      else sw();
    } }, h('div', { class: 't' }, t, p.modified ? h('i', { class: 'mod', title: '已修改' }) : null), h('div', { class: 's' }, s || p.title || ''));
  }));
  if (!P) return [offlineBanner(), h('div', { class: 'card' }, h('div', { class: 'row muted' }, '提示词还没加载。'))];
  const ta = watchFocus(h('textarea', { class: 'inp', spellcheck: 'false' }));
  ta.value = P.text;
  const count = h('span');
  const saveB = h('button', { class: 'btn pri sm' }, '保存');
  const resetB = h('button', { class: 'btn ghost sm' }, '恢复默认');
  const state = h('span', { class: 'src user' });
  const sync = () => {
    count.textContent = `${ta.value.length} 字`;
    saveB.disabled = ta.value === P.text;
    resetB.disabled = !P.modified && ta.value === P.default_text;
    state.textContent = ta.value !== P.text ? '未保存' : P.modified ? '已修改' : '';
    state.style.display = state.textContent ? '' : 'none';
  };
  ta.addEventListener('input', sync);
  ta.addEventListener('keydown', (e) => { if (e.key === 'Tab') { e.preventDefault(); document.execCommand('insertText', false, '  '); } });
  const doSave = async () => {
    if (ta.value === P.text) return;
    try {
      const r = await call('prompts.set', { name: P.name, text: ta.value });
      P.text = ta.value; P.modified = ta.value !== P.default_text; sync(); toast(EFFECT[r.effect] || '已保存'); Orb.emote('nod');
      list.querySelector('.pr-i.on .t').replaceWith(h('div', { class: 't' }, (PROMPT_META[P.name] || [P.title])[0], P.modified ? h('i', { class: 'mod' }) : null));
    } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
  };
  saveB.onclick = doSave;
  resetB.onclick = async () => {
    const r0 = await call('app.confirm', { title: '恢复默认提示词？', message: `"${(PROMPT_META[P.name] || [P.title])[0]}"会回到出厂内容，你的修改会丢失。`, ok: '恢复默认', danger: true });
    if (!r0.ok) return;
    try { const r = await call('prompts.reset', { name: P.name }); P.text = r.text ?? P.default_text; P.modified = false; ta.value = P.text; sync(); openSheet('prompts', { force: true }); toast('已恢复默认'); }
    catch (e) { toast(errText(e), 'bad'); }
  };
  S.onSave = doSave;
  S.dirty = () => ta.value !== P.text;
  sync();
  const vars = h('div', { class: 'vars' }, '变量', (P.vars && P.vars.length ? P.vars : ['name']).map((v) =>
    h('code', { title: '点击插入', onclick: () => { ta.focus(); document.execCommand('insertText', false, `{{${v}}}`); } }, `{{${v}}}`)));
  return [
    offlineBanner(),
    lead('直接编辑发给模型的原始提示词。名字、人设、约定和记忆会在发送前自动拼进去。改坏了随时恢复默认。'),
    h('div', { class: 'pr needs-core' }, h('div', null, list,
      h('div', { class: 'mt', style: 'display:flex;flex-direction:column;gap:6px;padding:0 4px' },
        h('span', { class: 'link', onclick: () => preview('front') }, '预览最终前台提示词 →'),
        h('span', { class: 'link', onclick: () => preview('brain') }, '预览最终大脑提示词 →'))),
      h('div', { class: 'card pr-ed' },
        h('div', { class: 'card-hd', style: 'padding:14px 18px 12px' }, h('div', null, h('div', { class: 't' }, (PROMPT_META[P.name] || [P.title])[0]), h('div', { class: 's' }, (PROMPT_META[P.name] || [])[1] || '')),
          h('div', { class: 'r' }, state)),
        overrideNote(P),
        ta,
        h('div', { class: 'editor-foot' }, vars, h('span', { class: 'sp' }), count, resetB, saveB, h('span', { class: 'muted' }, '⌘S')))),
  ];
};
SHEET.about = () => {
  const a = S.app || {}, paths = a.paths || {};
  const icon = h('canvas', { width: 192, height: 192, class: 'about-orb' });
  stillOrb(icon);
  const lk = (t, s, onclick) => h('div', { class: 'lk', onclick }, h('div', null, h('div', { class: 't' }, t), h('div', { class: 's' }, s)));
  return [
    h('div', { class: 'card about' }, icon, h('div', null, h('div', { class: 't' }, 'OpenGenie'), h('div', { class: 's' }, `版本 ${a.version || ''}${a.update && a.update.build ? ` (${a.update.build})` : ''} · 大脑 ${bst().model || '—'}`),
      h('div', { class: 's muted', style: 'margin-top:8px;font-size:12px' }, '由 Tank（@tankgit）个人开发。'))),
    h('div', {class:'links'}, lk('GitHub ↗', 'tankgit/OpenGenie', () => openUrl('https://github.com/tankgit/OpenGenie'))),
    sec('更新'), updateCard(),
    sec('启动'),
    h('div', { class: 'card', style: 'padding:4px 20px' },
      row('开机时醒来', a.login === 'approval' ? '需要在 系统设置 › 通用 › 登录项 里允许。 <span class="link" data-open="login">去允许</span>' : '开机后自动出现在桌面上。',
        tg(() => (S.app || {}).login === 'on', (v) => setApp('login', v, 'nod'))),
      row('欢迎引导', `再走一遍第一次见面：${esc(name())} 带你把大脑、声音、权限和样子一步一步配好。`,
        h('button', { class: 'btn sm', onclick: () => { closeSheet(); setTimeout(() => window.Welcome && Welcome.start(), 380); } }, '重新走一遍'))),
    sec('文件'),
    h('div', { class: 'links' },
      lk('设置、记忆、提示词', paths.data || '', () => call('app.open', { target: 'data' })),
      lk('日志', paths.logs || '', () => call('app.open', { target: 'logs' })),
      lk('项目目录', paths.repo || '', () => call('app.open', { target: 'repo' })),
      lk('重启大脑', '重新启动 genie-core 进程', restartCore)),
  ];
};
/** A still, small Genie (the about card's app icon). */
function stillOrb(c) {
  const g = c.getContext('2d'), W = c.width, cell = W / 11, cx = W / 2, cy = W / 2;
  const grd = g.createLinearGradient(0, 0, 0, W); grd.addColorStop(0, '#1F1F2B'); grd.addColorStop(1, '#0A0A10');
  g.fillStyle = grd; g.fillRect(0, 0, W, W);
  for (let dy = -4; dy <= 4; dy++) for (let dx = -4; dx <= 4; dx++) {
    if (dx * dx + dy * dy > 20) continue;
    if ((dx === -2 || dx === 2) && (dy === -1 || dy === 0)) continue;
    const t = (dx + dy + 8) / 16, lift = Math.max(0, (-dx - dy) / 8) * 0.32;
    const col = [124 + (196 - 124) * t, 140 + (139 - 140) * t, 255].map((v) => v + (255 - v) * lift);
    g.fillStyle = `rgb(${col.map(Math.round).join(',')})`;
    g.fillRect(cx + dx * cell - cell * 0.43, cy + dy * cell - cell * 0.43, cell * 0.86, cell * 0.86);
  }
}

/* ================================================================== voice: who it sounds like */
async function loadVoices() { try { const r = await call('voices.list'); S.voices = r.voices || []; S.voiceCur = r.current || ''; } catch { /* offline */ } }
function voiceName() {
  const v = (S.voices || []).find((x) => x.id === (S.voiceCur ?? val('front.voice') ?? ''));
  return v ? v.name : (S.voices ? '默认' : '声音');
}
/** Plays a voice clip; the orb's sound bars follow the real audio. */
const Voice = (() => {
  let ctx = null, src = null, playing = null;
  async function play(id) {
    stop();
    playing = id; refreshBinds();
    try {
      const r = await call('voices.sample', { id });
      const ab = r.data ? Uint8Array.from(atob(r.data), (c) => c.charCodeAt(0)).buffer : await (await fetch(r.url)).arrayBuffer();
      ctx = ctx || new (window.AudioContext || window.webkitAudioContext)();
      if (ctx.state === 'suspended') await ctx.resume();
      const audio = await ctx.decodeAudioData(ab);
      if (playing !== id) return;
      src = ctx.createBufferSource(); src.buffer = audio;
      const an = ctx.createAnalyser(); an.fftSize = 1024;
      const buf = new Float32Array(an.fftSize);
      src.connect(an); an.connect(ctx.destination);
      src.onended = () => { if (playing === id) { playing = null; src = null; refreshBinds(); } };
      src.start();
      Orb.speakLive(() => {
        an.getFloatTimeDomainData(buf);
        let e = 0; for (const v of buf) e += v * v;
        return clamp((20 * Math.log10(Math.max(Math.sqrt(e / buf.length), 1e-6)) + 48) / 34, 0, 1);
      }, audio.duration);
    } catch (e) { playing = null; refreshBinds(); toast(errText(e), 'bad'); }
  }
  function stop() { try { if (src) src.stop(); } catch { /* already stopped */ } src = null; playing = null; Orb.speakLive(null, 0); }
  return { play, stop, get playing() { return playing; } };
})();
/** Voices as cards: click one to use it (and hear it), ▶ to only listen, or bring your own clip. */
function voicePicker({ compact } = {}) {
  const box = h('div', { class: 'voices' + (compact ? ' compact' : '') });
  const paint = () => {
    box.innerHTML = '';
    const cur = S.voiceCur ?? (val('front.voice') || '');
    // The live session tells us whether the endpoint actually took the clip (core: front.voice_check).
    const f = (S.core.status || {}).front || {};
    if (f.state === 'live' && f.voice_check === 'replaced' && cur) {
      box.append(h('div', { class: 'vwarn' }, h('i', { class: 'dot bad' }),
        h('span', null, '当前语音服务使用固定音色。如需自选音色，请在「听与说」里配置支持参考音频的服务。')));
    }
    for (const v of S.voices || []) {
      const on = v.id === cur, playing = Voice.playing === v.id;
      const play = h('button', { class: 'vplay' + (playing ? ' on' : ''), title: playing ? '停' : '试听', onclick: (e) => { e.stopPropagation(); if (playing) { Voice.stop(); refreshBinds(); } else Voice.play(v.id); } },
        h('i', { class: playing ? 'stop' : 'tri' }));
      const del = v.kind === 'custom' ? h('button', { class: 'vdel', title: '删除这段声音', onclick: async (e) => {
        e.stopPropagation();
        const r = await call('app.confirm', { title: `删除「${v.name}」？`, message: '这段声音会从 OpenGenie 里删掉（原文件不受影响）。', ok: '删除', danger: true });
        if (!r.ok) return;
        try { await call('voices.remove', { id: v.id }); await loadVoices(); await loadCfg(); refreshBinds(); toast('删掉了'); } catch (err) { toast(errText(err), 'bad'); }
      } }, '×') : null;
      // a plugin's voice (docs/11 §4.2): labelled with its plugin + licence; removed by switching the plugin off
      const plug = v.kind === 'plugin' && !v.missing ? `插件「${v.plugin_name}」 · 许可 ${v.license} · 来源 ${v.source}` : '';
      box.append(h('div', { class: 'vitem' + (on ? ' on' : '') + (v.missing ? ' missing' : ''), title: v.missing ? (v.kind === 'plugin' ? '它的插件停用了，现在用默认声音' : '找不到这段音频了') : `${v.desc}${v.seconds ? ` · ${v.seconds} 秒` : ''}${plug ? '\n' + plug : ''}`,
        onclick: () => pickVoice(v) }, play, h('div', { class: 'vt' }, h('b', null, v.name, v.kind === 'plugin' ? h('span', { class: 'tl-tag' }, '插件') : null), h('span', null, v.desc)), del, on ? h('i', { class: 'vcheck' }) : null));
    }
    box.append(h('div', { class: 'vitem add', onclick: openRecorder }, h('i', { class: 'plus rec-dot' }, h('i')),
      h('div', { class: 'vt' }, h('b', null, '用我自己的声音'), h('span', null, '念一段话，现场克隆'))));
  };
  bind(paint);
  return box;
}
async function pickVoice(v) {
  if (v.missing) { toast('找不到这段音频了', 'bad'); return; }
  const cur = S.voiceCur ?? (val('front.voice') || '');
  if (v.id === cur) { Voice.play(v.id); return; }
  if (await save({ 'front.voice': v.id }, `换成「${v.name}」的声音了`, { react: 'hello', link: L.front })) {
    S.voiceCur = v.id; refreshBinds(); Voice.play(v.id);
  }
}
async function addVoice(path) {
  if (!path) { const r = await call('app.pickFile', { kind: 'audio' }); path = r && r.path; }
  if (!path) return null;
  Orb.busy(true);
  try {
    const { voice } = await call('voices.add', { path });
    await loadVoices();
    await pickVoice(voice);
    return voice;
  } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); return null; } finally { Orb.busy(false); }
}

/* ================================================================== voice: record your own (现场克隆)
   Read a passage aloud; the app records the raw mic (the live session hears silence meanwhile), genie-core trims and
   levels the clip and saves it as a voice, and the voice session reconnects with it — Genie greets you in it. */
const PASSAGES = [
  '今天天气真不错，阳光照进窗户，暖洋洋的。我想先把手头的事情做完，再泡一杯茶，翻几页喜欢的书。要是有空，晚上一起出去走走吧。',
  '你好呀，很高兴认识你。有什么想做的，尽管跟我说：查资料、整理文件、提醒日程，我都可以帮你。我们慢慢来，一件一件把事情做好。',
  '春天到了，路边的树发了新芽，风里带着一点花香。我喜欢在这样的早晨出门，买一份热乎的早餐，听听身边的声音，心情也跟着亮了起来。',
];
const PACE = 4.4;   // characters a second at an easy reading speed: the guide that lights the passage up
const Rec = { state: 'ready', t: 0, lv: [], passage: 0, voice: null, err: '', name: '', paint: null, raf: 0 };
function openRecorder() {
  const dr = $('#drawer'), veil = $('#veil');
  Object.assign(Rec, { state: 'ready', t: 0, lv: [], voice: null, err: '' });
  Rec.name = Rec.name || '我的声音';
  dr.innerHTML = '';
  dr.classList.add('rec-drawer');
  const body = h('div', { class: 'rec-panel' });
  dr.append(h('div', { class: 'dh' }, h('div', null, h('div', { class: 't' }, '用你的声音'), h('div', { class: 's' }, `念一遍下面这段话，${name()} 就学着用你的声音说话`)),
    h('span', { class: 'grow' }), h('button', { class: 'btn ghost sm', onclick: closeDrawer }, '关闭')), body);
  S.onDrawerClose = () => { if (Rec.state === 'rec') call('app.voiceRecord', { action: 'cancel' }).catch(() => {}); Rec.state = 'ready'; cancelAnimationFrame(Rec.raf); dr.classList.remove('rec-drawer'); };
  const wave = h('canvas', { class: 'rec-wave', width: 1040, height: 120 });
  const passage = h('div', { class: 'rec-text' });
  const paintPassage = () => {
    passage.innerHTML = '';
    [...PASSAGES[Rec.passage]].forEach((c) => passage.append(h('span', null, c)));
  };
  const lightPassage = () => {
    const n = Rec.state === 'rec' ? Math.floor(Rec.t * PACE) : Rec.state === 'ready' ? 0 : 1e9;
    [...passage.children].forEach((sp, i) => { sp.classList.toggle('read', i < n); sp.classList.toggle('now', i === n || i === n + 1); });
  };
  const drawWave = () => {
    const g = wave.getContext('2d'), W = wave.width, H = wave.height, N = 64, bw = W / N;
    g.clearRect(0, 0, W, H);
    const lv = Rec.lv.slice(-N);
    for (let i = 0; i < N; i++) {
      const v = lv[i - (N - lv.length)] ?? 0, age = (N - 1 - i) / N;
      const bh = Math.max(4, v * (H - 10));
      g.fillStyle = Rec.state === 'rec' ? `rgba(255, 180, 138, ${0.95 - age * 0.7})` : `rgba(236, 236, 246, ${0.16 + v * 0.4})`;
      const x = i * bw + bw * 0.22, w = bw * 0.56, y = (H - bh) / 2;
      g.beginPath(); g.roundRect(x, y, w, bh, Math.min(w / 2, 6)); g.fill();
    }
  };
  const loop = () => {
    lightPassage(); drawWave();
    const c = body.querySelector('.rec-clock'); if (c && Rec.state === 'rec') c.textContent = `${Math.floor(Rec.t)} 秒 · 最长 20 秒`;
    if (Rec.state === 'rec') Rec.raf = requestAnimationFrame(loop);
  };
  const nameIn = watchFocus(h('input', { class: 'inp', value: Rec.name, maxlength: 20, spellcheck: 'false', placeholder: '我的声音' }));
  nameIn.addEventListener('input', () => { Rec.name = nameIn.value; });
  const start = async () => {
    try {
      Rec.lv = []; Rec.t = 0; Rec.err = '';
      await call('app.voiceRecord', { action: 'start' });
      Rec.state = 'rec'; Orb.emote('look'); paint(); loop();
    } catch (e) { Rec.state = 'error'; Rec.err = errText(e); Rec.mic = e && e.code === 'mic'; paint(); Orb.emote('shake'); }
  };
  const finish = async (clip) => {
    cancelAnimationFrame(Rec.raf);
    if (!clip || !clip.path) { Rec.state = 'ready'; paint(); return; }
    if ((clip.seconds || 0) < 4) { Rec.state = 'error'; Rec.err = `只录到 ${(clip.seconds || 0).toFixed(1)} 秒。把整段念完再停，大约 12 秒。`; paint(); return; }
    Rec.state = 'saving'; paint(); Orb.busy(true);
    try {
      const { voice } = await call('voices.add', { path: clip.path, name: (Rec.name || '').trim() || '我的声音', recorded: true });
      Rec.voice = voice;
      await loadVoices();
      if (await save({ 'front.voice': voice.id }, `换成「${voice.name}」了`, { react: 'proud', link: L.front })) { S.voiceCur = voice.id; refreshBinds(); }
      Rec.state = 'done';
    } catch (e) { Rec.state = 'error'; Rec.err = errText(e); Orb.emote('shake'); }
    finally { Orb.busy(false); paint(); }
  };
  const stop = async () => {
    if (Rec.state !== 'rec') return;
    Rec.state = 'saving'; paint();
    try { await finish(await call('app.voiceRecord', { action: 'stop' })); } catch (e) { Rec.state = 'error'; Rec.err = errText(e); paint(); }
  };
  Rec.onEvent = (d) => {
    if (Rec.state !== 'rec') return;
    if (d.done) { finish(d); return; }
    Rec.t = d.t || 0; Rec.lv.push(d.level || 0); if (Rec.lv.length > 200) Rec.lv.splice(0, 100);
    Orb.hear(d.level || 0);
  };
  const paint = () => {
    body.innerHTML = '';
    lightPassage();
    const st = Rec.state, f = fst();
    const big = h('button', { class: 'rec-btn st-' + st, onclick: st === 'rec' ? stop : st === 'saving' ? null : start, disabled: st === 'saving' },
      h('i'), h('span', null, st === 'rec' ? '念完了' : st === 'saving' ? '正在克隆…' : st === 'done' || st === 'error' ? '重录' : '开始录音'));
    const clock = h('div', { class: 'rec-clock' }, st === 'rec' ? `${Rec.t.toFixed(0)} 秒 · 最长 20 秒` : st === 'ready' ? '大约 12 秒' : '');
    const swap = h('span', { class: 'link', onclick: () => { Rec.passage = (Rec.passage + 1) % PASSAGES.length; paintPassage(); paint(); } }, '换一段');
    body.append(
      h('div', { class: 'rec-card' + (st === 'rec' ? ' live' : '') }, h('div', { class: 'rec-hd' }, h('span', null, st === 'rec' ? '照着念，不用急' : '请用平常说话的语气念'), h('span', { class: 'grow' }), st === 'rec' ? null : swap), passage),
      h('div', { class: 'rec-stage' }, wave, h('div', { class: 'rec-ctl' }, big, clock)));
    if (st === 'ready' || st === 'rec') {
      body.append(h('div', { class: 'rec-tips' }, ...['安静的房间', '离麦克风一拳远', '像平时聊天那样念'].map((t) => h('span', null, t))),
        h('div', { class: 'rec-name' }, h('span', null, '叫它'), nameIn));
    }
    if (st === 'error') {
      body.append(h('div', { class: 'rec-msg bad' }, h('i', { class: 'dot bad' }), h('span', null, Rec.err),
        Rec.mic ? h('span', { class: 'link', 'data-open': 'mic', onclick: () => call('app.open', { target: 'mic' }) }, '打开麦克风设置 →') : null));
    }
    if (st === 'done' && Rec.voice) {
      const v = Rec.voice, live = f.state === 'live';
      const note = !live ? '存好了。语音连上之后就用这个声音说话。'
        : f.voice_check === 'replaced' ? '存好了，也选上了。不过现在连的语音服务不接受自选音色，听起来还会是它原来的声音（在「听与说」里换一个支持音色的服务地址）。'
        : `存好了，也换上了。语音会话正在重连，${name()} 一会儿就用你的声音跟你打招呼。`;
      body.append(h('div', { class: 'rec-msg ok' }, h('i', { class: 'dot ok' }), h('div', null, h('b', null, `「${v.name}」· ${v.seconds} 秒`), h('div', null, note))),
        h('div', { class: 'rec-acts' },
          h('button', { class: 'btn', onclick: () => Voice.play(v.id) }, '听听录下的原声'),
          h('span', { class: 'grow' }),
          h('button', { class: 'btn pri', onclick: closeDrawer }, '好了')));
    }
    body.append(h('div', { class: 'rec-foot' }, '录音只存在这台 Mac 上，用来让语音模型模仿你的音色。也可以',
      h('span', { class: 'link', onclick: async () => { const v = await addVoice(); if (v) closeDrawer(); } }, '导入一段现成的音频'), '。'));
    drawWave();
  };
  Rec.paint = paint;
  paintPassage(); paint();
  dr.classList.add('on'); veil.classList.add('on');
  Orb.emote('hello');
}

/* ================================================================== updates (GitHub Releases) */
function fmtSize(n) { return n > 1e6 ? `${(n / 1048576).toFixed(1)} MB` : n > 1e3 ? `${Math.round(n / 1024)} KB` : `${n} B`; }
async function updateAction(action) {
  try { S.app = await call('app.update', { action }); onApp(); } catch (e) { toast(errText(e), 'bad'); }
}
function updateCard() {
  const card = h('div', { class: 'card upd' });
  bind(() => {
    const a = S.app || {}, u = a.update || {}, l = u.latest;
    card.innerHTML = '';
    const head = h('div', { class: 'upd-hd' });
    const acts = h('div', { class: 'upd-acts' });
    let title, sub;
    switch (u.state) {
      case 'checking': title = '正在检查…'; sub = '正在查询 GitHub Releases'; break;
      case 'available': title = `发现新版本 ${l.version}`; sub = `${l.build ? `build ${l.build} · ` : ''}${l.size ? fmtSize(l.size) : ''}${l.pubDate ? ` · ${l.pubDate.slice(0, 10)} 发布` : ''}`; break;
      case 'downloading': title = `正在下载 ${l.version}`; sub = `${Math.round((u.progress || 0) * 100)}%`; break;
      case 'ready': title = `${l.version} 已下载好`; sub = u.packaged ? '装好后会自动重启' : '开发版：装到「应用程序」并从那里重启'; break;
      case 'installing': title = '正在安装…'; sub = '马上回来'; break;
      case 'failed': title = '这次没成功'; sub = u.error || ''; break;
      case 'current': title = '已经是最新版本'; sub = u.checkedAt ? `${ago(u.checkedAt)}检查过` : ''; break;
      default: title = `OpenGenie ${u.current || a.version || ''}`; sub = '还没检查过更新';
    }
    head.append(h('div', { class: 'upd-ic ' + (u.state || '') }, h('i')), h('div', null, h('div', { class: 't' }, title), h('div', { class: 's' }, sub)));
    card.append(head);
    if (u.state === 'downloading') card.append(h('div', { class: 'upd-bar' }, h('i', { style: `width:${Math.round((u.progress || 0) * 100)}%` })));
    if ((u.state === 'available' || u.state === 'ready' || u.state === 'downloading') && l && l.notes) card.append(h('div', { class: 'upd-notes' }, l.notes));
    if (u.state === 'available') acts.append(h('button', { class: 'btn pri', onclick: () => { Orb.emote('happy'); updateAction('install'); } }, '更新'),
      h('button', { class: 'btn', onclick: () => updateAction('download') }, '只下载'),
      h('button', { class: 'btn ghost sm', onclick: () => updateAction('later') }, '稍后'), h('button', { class: 'btn ghost sm', onclick: () => updateAction('skip') }, '跳过这个版本'));
    else if (u.state === 'downloading') acts.append(h('button', { class: 'btn ghost sm', onclick: () => updateAction('cancel') }, '取消'));
    else if (u.state === 'ready') acts.append(h('button', { class: 'btn pri', onclick: () => { Orb.emote('happy'); updateAction('install'); } }, u.packaged ? '安装并重启' : '装到「应用程序」并重启'));
    else if (u.state !== 'checking' && u.state !== 'installing') acts.append(h('button', { class: 'btn', onclick: () => { Orb.busy(true); setTimeout(() => Orb.busy(false), 1500); updateAction('check'); } }, u.state === 'failed' ? '重试' : '检查更新'));
    acts.append(h('span', { class: 'grow' }), h('label', { class: 'upd-auto' }, tgInline(() => u.auto !== false, (v) => setApp('autoUpdate', v, 'nod')), '自动检查更新'));
    card.append(acts);
  });
  return card;
}
/** A toggle that doesn't register its own bind (used inside a bind that repaints). */
function tgInline(get, set) {
  const t = h('div', { class: 'tg sm' + (get() ? ' on' : ''), role: 'switch' });
  t.onclick = (e) => { e.stopPropagation(); set(!get()); };
  return t;
}

/* ================================================================== tools & skills (docs/07 · 工具与技能)
   Every tool either model can call — built-in and custom — tagged 前台 / 后台 / 前后台, 内置 / 自定义, by category and risk,
   with its description and JSON Schema; custom tools are written and tried here. Skills are Agent Skills (SKILL.md). */
const TL = { tab: 'tools', scope: 'all', source: 'all', cat: null, q: '', open: new Set(), edit: null, skOpen: new Set(), skEdit: null };
const SCOPE_T = { front: '前台', brain: '后台', both: '前后台' };
const scopeOf = (sc = []) => (sc.includes('front') && sc.includes('brain') ? 'both' : sc.includes('front') ? 'front' : 'brain');
const RISK_T = { L0: '只读', L1: '可撤回', L2: '有后果' };
const KIND_T = { python: 'Python', shell: 'Shell', http: 'HTTP' };
function tlTag(cls, text, title) { return h('span', { class: 'tl-tag ' + cls, title: title || null }, text); }
function tlTags(t) {
  const sc = scopeOf(t.scopes);
  return [tlTag('sc-' + sc, SCOPE_T[sc], sc === 'both' ? '前台和后台都能用' : `只有${SCOPE_T[sc]}能用`),
    t.source === 'custom' ? tlTag('custom', (KIND_T[t.kind] || '自定义') + (t.author === 'genie' ? ' · Genie 造的' : ''), '自定义工具')
      : String(t.source || '').startsWith('plugin:') ? tlTag('custom', '插件 · ' + (t.plugin_name || t.plugin || ''), '来自插件，在 设置 › 插件 里管理') : tlTag('builtin', '内置'),
    t.risk === 'L2' ? tlTag('risk', '有后果', 'L2：运行前要你确认') : null,
    t.enabled === false ? tlTag('off', '已停用') : null];
}
function schemaRows(schema) {
  const props = (schema && schema.properties) || {}, req = new Set((schema && schema.required) || []);
  return Object.entries(props).map(([k, v]) => ({ k, type: v.type || (v.enum ? 'enum' : 'any'), req: req.has(k),
    desc: [v.description, v.enum ? v.enum.join(' | ') : ''].filter(Boolean).join(' · ') }));
}
function sampleArgs(schema) {
  const out = {};
  for (const r of schemaRows(schema)) out[r.k] = { string: '', number: 0, integer: 0, boolean: false, array: [], object: {} }[r.type] ?? '';
  return out;
}
function tlMatches(t) {
  const sc = scopeOf(t.scopes);
  if (TL.scope === 'front' && !t.scopes.includes('front')) return false;
  if (TL.scope === 'brain' && !t.scopes.includes('brain')) return false;
  if (TL.scope === 'both' && sc !== 'both') return false;
  if (TL.source === 'builtin' && t.source !== 'builtin') return false;
  if (TL.source === 'custom' && t.source !== 'custom') return false;
  if (TL.source === 'off' && t.enabled !== false) return false;
  const q = TL.q.trim().toLowerCase();
  return !q || t.name.toLowerCase().includes(q) || (t.description || '').toLowerCase().includes(q);
}
async function tlToggle(t, on) {
  try { await call('tools.toggle', { name: t.name, enabled: on }); t.enabled = on; toast(`${t.name}：${on ? '已启用' : '已停用'}`); Orb.emote(on ? 'nod' : 'oops'); return true; }
  catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); return false; }
}

/* 导出为插件 (docs/11 §6.6): your own custom tools + skills + a colour theme → one plugin folder (and optionally a
   .genieplugin next to it). Secret-looking values never go in: header / query secrets become empty plugin settings,
   tools with literal keys in their code are skipped with the reason. */
const TL_PALETTES = [['', '不带主题'], ['starlight', '星光'], ['aurora', '极光'], ['sakura', '樱花'], ['amber', '琥珀'], ['ocean', '深海'], ['neon', '霓虹'], ['moon', '月白']];
function tlExportDrawer() {
  const dr = $('#drawer'), veil = $('#veil');
  dr.innerHTML = '';
  const tools = ((S.tools || {}).tools || []).filter((t) => t.source === 'custom');
  const skills = (S.skills || []).filter((x) => x.source === 'user');
  const st = { tools: new Set(), skills: new Set(), theme: '', pack: true, busy: false, res: null, err: null };
  const id = watchFocus(h('input', { class: 'inp mono', placeholder: 'com.yourname.kit', spellcheck: 'false' }));
  const nm = watchFocus(h('input', { class: 'inp', placeholder: '我的工具包' }));
  const dir = watchFocus(h('input', { class: 'inp mono', placeholder: '默认：~/Documents/OpenGenie 插件/<id>', spellcheck: 'false' }));
  const body = h('div', { class: 'tl-export' });
  const pickBox = (items, set, label) => items.length ? h('div', { class: 'tl-exl' }, items.map((x) => {
    const cb = h('input', { type: 'checkbox' });
    cb.checked = set.has(x.name);
    cb.onchange = () => { cb.checked ? set.add(x.name) : set.delete(x.name); };
    return h('label', { class: 'tl-exi' }, cb, h('code', null, x.name), h('span', { class: 'muted' }, ' ' + (x.description || '').slice(0, 40)));
  })) : h('div', { class: 'muted' }, `你还没有自己的${label}`);
  const paint = () => {
    body.innerHTML = '';
    const th = h('select', { class: 'inp' }, TL_PALETTES.map(([v, l]) => h('option', { value: v, selected: v === st.theme ? '' : null }, l)));
    th.onchange = () => { st.theme = th.value; };
    const pk = h('input', { type: 'checkbox' }); pk.checked = st.pack; pk.onchange = () => { st.pack = pk.checked; };
    body.append(
      h('div', { class: 'tl-k' }, '插件'), h('div', { class: 'row' }, h('div', { class: 'lab' }, h('div', { class: 'n' }, 'id')), h('div', { class: 'ctl wide' }, id)),
      h('div', { class: 'row' }, h('div', { class: 'lab' }, h('div', { class: 'n' }, '名字')), h('div', { class: 'ctl wide' }, nm)),
      h('div', { class: 'tl-k' }, `自定义工具（${tools.length}）`), pickBox(tools, st.tools, '工具'),
      h('div', { class: 'tl-k' }, `你的技能（${skills.length}）`), pickBox(skills, st.skills, '技能'),
      h('div', { class: 'tl-k' }, '主题'), th,
      h('div', { class: 'tl-k' }, '放到哪里'), dir,
      h('label', { class: 'tl-exi' }, pk, h('span', null, '同时打包成 .genieplugin（放在文件夹旁边，可以直接发给别人安装）')),
      h('div', { class: 'muted' }, '不会导出：密钥、API Key、钥匙串 / 密钥库里的值、环境变量、你的个人文件夹路径。请求头 / 网址里像密钥的值会变成插件设置，安装后重新填写。'),
      st.err ? h('div', { class: 'pl-err' }, h('b', null, '没有导出'), h('pre', null, st.err)) : null,
      st.res ? h('div', { class: 'tl-exres' },
        h('div', null, h('b', null, '已导出 '), h('code', null, st.res.path)),
        st.res.pack ? h('div', null, '已打包 ', h('code', null, st.res.pack.path), h('span', { class: 'muted' }, ` · sha256 ${st.res.pack.sha256.slice(0, 16)}…`)) : null,
        (st.res.tools || []).map((t) => h('div', { class: 'muted' }, `工具 ${t.from} → ${t.to}`)),
        (st.res.skills || []).map((t) => h('div', { class: 'muted' }, `技能 ${t.from} → ${t.to}`)),
        (st.res.settings || []).map((k) => h('div', { class: 'pl-warn' }, `设置 ${k}：原来的值像密钥，已去掉，安装后重新填写`)),
        (st.res.skipped || []).map((x) => h('div', { class: 'pl-warn' }, `没导出 ${x.name}：${x.reason}`)),
        h('div', { class: 'tl-act' }, h('span', { class: 'sp' }), h('button', { class: 'btn sm', onclick: async () => {
          const r = await plTry(() => call('plugins.dev_link', { path: st.res.path }), (x) => x.ok ? '已用开发模式载入（设置 › 插件）' : '没通过检查');
          if (r && !r.ok) toast((r.errors || []).join('；'), 'bad');
        } }, '用开发模式试用'))) : null);
  };
  const go = async () => {
    st.busy = true; st.err = null; st.res = null; paint();
    try {
      st.res = await call('plugins.export', { id: id.value.trim(), name: nm.value.trim(), tools: [...st.tools], skills: [...st.skills], theme: st.theme || null,
        dir: dir.value.trim() || null, pack: st.pack });
      Orb.emote('happy');
    } catch (e) { st.err = errText(e); Orb.emote('shake'); }
    st.busy = false; paint();
  };
  dr.append(h('div', { class: 'dh' }, h('div', null, h('div', { class: 't' }, '导出为插件'), h('div', { class: 's' }, '把你的工具、技能和一个主题装进一个插件文件夹')),
    h('span', { class: 'grow' }), h('button', { class: 'btn pri sm', onclick: go }, '导出'), h('button', { class: 'btn ghost sm', onclick: closeDrawer }, '关闭')), body);
  paint();
  dr.classList.add('on'); veil.classList.add('on');
}
SHEET.tools = () => {
  const box = h('div', { class: 'tl needs-core' });
  const search = watchFocus(h('input', { class: 'inp search', placeholder: '搜索名字或描述', spellcheck: 'false' }));
  search.value = TL.q;
  search.addEventListener('input', () => { TL.q = search.value; paint(); });
  const tabs = seg([['tools', `工具 ${((S.tools || {}).tools || []).length}`], ['skills', `技能 ${(S.skills || []).length}`]], () => TL.tab,
    (v) => { if (S.dirty && S.dirty()) return toast('先保存或取消正在编辑的内容', 'bad'); TL.tab = v; TL.edit = null; TL.skEdit = null; TL.scope = 'all'; TL.source = 'all'; TL.cat = null; openSheet('tools', { force: true }); });
  const addB = h('button', { class: 'btn pri sm', onclick: () => {
    if (TL.tab === 'tools') { TL.edit = { isNew: true, spec: { name: '', description: '', kind: 'python', scopes: ['brain'], category: '自定义', risk: 'L1', timeout: 30,
      params: { type: 'object', properties: { name: { type: 'string', description: '要打招呼的人' } } }, code: ((S.tools || {}).templates || {}).python || '' } }; }
    else TL.skEdit = { isNew: true, skill: { name: '', description: '', scope: 'brain', body: '## 什么时候用\n\n## 步骤\n1. \n2. \n\n## 注意\n- ' } };
    paint(); box.querySelector('.tl-ed input, .tl-ed textarea')?.focus();
  } }, TL.tab === 'tools' ? '＋ 新建工具' : '＋ 新建技能');
  const expB = h('button', { class: 'btn sm', title: '把你自己的工具、技能和一个主题打包成插件文件夹（迁移 / 分享；不含密钥）', onclick: tlExportDrawer }, '导出为插件');
  const head = h('div', { class: 'tl-head' }, tabs, h('span', { class: 'sp' }), search, expB, addB);
  const filters = h('div', { class: 'tl-filters' });
  const edBox = h('div');
  const list = h('div', { class: 'tl-list' });

  function chip(label, n, on, onclick, cls = '') {
    return h('button', { class: 'tl-chip ' + cls + (on ? ' on' : ''), onclick }, label, n != null ? h('b', null, n) : null);
  }
  function paintFilters() {
    filters.innerHTML = '';
    if (TL.tab === 'tools') {
      const all = (S.tools || {}).tools || [];
      const base = all.filter((t) => { const s = TL.scope, src = TL.source, q = TL.q; TL.scope = 'all'; TL.source = 'all'; const m = tlMatches(t); TL.scope = s; TL.source = src; TL.q = q; return m; });
      const cnt = (f) => base.filter(f).length;
      filters.append(h('div', { class: 'tl-fr' }, h('span', { class: 'tl-fl' }, '谁能用'),
        chip('全部', cnt(() => true), TL.scope === 'all', () => { TL.scope = 'all'; paint(); }),
        chip('前台', cnt((t) => t.scopes.includes('front')), TL.scope === 'front', () => { TL.scope = 'front'; paint(); }, 'sc-front'),
        chip('后台', cnt((t) => t.scopes.includes('brain')), TL.scope === 'brain', () => { TL.scope = 'brain'; paint(); }, 'sc-brain'),
        chip('前后台', cnt((t) => scopeOf(t.scopes) === 'both'), TL.scope === 'both', () => { TL.scope = 'both'; paint(); }, 'sc-both'),
        h('i', { class: 'tl-sep' }), h('span', { class: 'tl-fl' }, '来源'),
        chip('全部', null, TL.source === 'all', () => { TL.source = 'all'; paint(); }),
        chip('内置', cnt((t) => t.source === 'builtin'), TL.source === 'builtin', () => { TL.source = 'builtin'; paint(); }),
        chip('自定义', cnt((t) => t.source === 'custom'), TL.source === 'custom', () => { TL.source = 'custom'; paint(); }),
        chip('已停用', cnt((t) => t.enabled === false), TL.source === 'off', () => { TL.source = 'off'; paint(); })));
      const shown = all.filter(tlMatches);
      const cats = ((S.tools || {}).categories || []).filter((c) => all.some((t) => t.category === c));
      filters.append(h('div', { class: 'tl-fr' }, h('span', { class: 'tl-fl' }, '分类'),
        chip('全部', shown.length, !TL.cat, () => { TL.cat = null; paint(); }),
        cats.map((c) => chip(c, shown.filter((t) => t.category === c).length, TL.cat === c, () => { TL.cat = TL.cat === c ? null : c; paint(); }))));
    } else {
      const all = S.skills || [];
      const cnt = (f) => all.filter(f).length;
      filters.append(h('div', { class: 'tl-fr' }, h('span', { class: 'tl-fl' }, '谁能用'),
        chip('全部', all.length, TL.scope === 'all', () => { TL.scope = 'all'; paint(); }),
        chip('前台', cnt((s) => s.scope !== 'brain'), TL.scope === 'front', () => { TL.scope = 'front'; paint(); }, 'sc-front'),
        chip('后台', cnt((s) => s.scope !== 'front'), TL.scope === 'brain', () => { TL.scope = 'brain'; paint(); }, 'sc-brain'),
        chip('前后台', cnt((s) => s.scope === 'both'), TL.scope === 'both', () => { TL.scope = 'both'; paint(); }, 'sc-both'),
        h('i', { class: 'tl-sep' }),
        chip('已停用', cnt((s) => !s.enabled), TL.source === 'off', () => { TL.source = TL.source === 'off' ? 'all' : 'off'; paint(); })));
    }
  }

  /* ---- tools */
  function toolRow(t) {
    const open = TL.open.has(t.name);
    const row = h('div', { class: 'tl-row' + (open ? ' open' : '') + (t.enabled === false ? ' off' : '') });
    const sw = t.protected ? h('span', { class: 'tl-lock', title: '必需的工具，不能停用' }, '必需')
      : tgInline(() => t.enabled !== false, async (v) => { if (await tlToggle(t, v)) paint(); });
    const top = h('div', { class: 'tl-top', onclick: (e) => { if (e.target.closest('.tg')) return; open ? TL.open.delete(t.name) : TL.open.add(t.name); paint(); } },
      h('i', { class: 'tl-caret' }),
      h('div', { class: 'tl-main' }, h('div', { class: 'tl-n' }, h('span', { class: 'tl-name' }, t.name), tlTags(t)),
        h('div', { class: 'tl-d' }, t.description || '')),
      sw);
    row.append(top);
    if (open) row.append(toolDetail(t));
    return row;
  }
  function toolDetail(t) {
    const rows = schemaRows(t.schema);
    const d = h('div', { class: 'tl-detail' },
      h('div', { class: 'tl-desc' }, t.description || ''),
      t.front_via ? h('div', { class: 'tl-via' }, h('i'), t.front_via) : null,
      h('div', { class: 'tl-k' }, '参数'),
      rows.length ? h('div', { class: 'tl-params' }, rows.map((r) => h('div', { class: 'tl-p' }, h('code', null, r.k), h('span', { class: 'ty' }, r.type),
        r.req ? h('span', { class: 'rq' }, '必填') : null, h('span', { class: 'ds' }, r.desc)))) : h('div', { class: 'muted' }, '没有参数'),
      h('details', { class: 'tl-sch' }, h('summary', null, 'JSON Schema'), h('pre', null, JSON.stringify(t.schema || {}, null, 2))));
    const meta = [t.category, RISK_T[t.risk] ? `${t.risk} ${RISK_T[t.risk]}` : t.risk, t.source === 'custom' && t.updated ? `${ago(t.updated)}更新` : ''].filter(Boolean).join(' · ');
    if (t.source === 'custom') {
      const impl = t.kind === 'python' ? t.code : t.kind === 'shell' ? t.command : `${t.method || 'GET'} ${t.url}${t.body ? '\n\n' + t.body : ''}`;
      d.append(h('div', { class: 'tl-k' }, KIND_T[t.kind] || '实现'), h('pre', { class: 'tl-impl' }, impl || ''));
      d.append(h('div', { class: 'tl-act' }, h('span', { class: 'muted' }, meta), h('span', { class: 'sp' }),
        h('button', { class: 'btn ghost sm danger', onclick: async () => {
          const r = await call('app.confirm', { title: `删除工具 ${t.name}？`, message: '删除后模型就不能再调用它了（文件会移到 tools/.trash，可以手动找回）。', ok: '删除', danger: true });
          if (!r.ok) return;
          try { await call('tools.delete', { name: t.name }); await loadToolbox(); TL.open.delete(t.name); paint(); toast('已删除'); Orb.emote('oops'); } catch (e) { toast(errText(e), 'bad'); }
        } }, '删除'),
        h('button', { class: 'btn sm', onclick: () => { TL.edit = { isNew: false, original: t.name, spec: JSON.parse(JSON.stringify({ ...t, params: t.schema })) }; paint(); edBox.scrollIntoView({ block: 'nearest' }); } }, '编辑')));
    } else d.append(h('div', { class: 'tl-act' }, h('span', { class: 'muted' }, meta)));
    return d;
  }
  function toolEditor() {
    const E = TL.edit, sp = E.spec;
    const nameI = watchFocus(h('input', { class: 'inp mono', placeholder: 'weather_now', spellcheck: 'false', value: sp.name || '' }));
    const catI = watchFocus(h('input', { class: 'inp', placeholder: '自定义', list: 'tl-cats', value: sp.category || '' }));
    const cats = h('datalist', { id: 'tl-cats' }, ((S.tools || {}).categories || []).map((c) => h('option', { value: c })));
    const descI = watchFocus(h('textarea', { class: 'inp', rows: 3, spellcheck: 'false', placeholder: '做什么、什么时候用、返回什么。模型靠这句话决定要不要调用它。' }));
    descI.value = sp.description || '';
    const sch = watchFocus(h('textarea', { class: 'inp mono', rows: 6, spellcheck: 'false' }));
    sch.value = JSON.stringify(sp.params || { type: 'object', properties: {} }, null, 2);
    const implBox = h('div');
    const codeI = watchFocus(h('textarea', { class: 'inp mono code', rows: 12, spellcheck: 'false' }));
    const cmdI = watchFocus(h('textarea', { class: 'inp mono', rows: 3, spellcheck: 'false' }));
    const urlI = watchFocus(h('input', { class: 'inp mono', placeholder: 'https://…?q={{query}}', spellcheck: 'false' }));
    const hdrI = watchFocus(h('textarea', { class: 'inp mono', rows: 2, spellcheck: 'false', placeholder: '{"Authorization": "Bearer …"}' }));
    const bodyI = watchFocus(h('textarea', { class: 'inp mono', rows: 3, spellcheck: 'false', placeholder: '不写时 POST 发送全部参数；也可以写模板：{"q": {{query}}}' }));
    const tpl = (S.tools || {}).templates || {};
    codeI.value = sp.code || tpl.python || ''; cmdI.value = sp.command || tpl.shell || ''; urlI.value = sp.url || '';
    hdrI.value = sp.headers && Object.keys(sp.headers).length ? JSON.stringify(sp.headers) : ''; bodyI.value = sp.body || '';
    let kind = sp.kind || 'python', method = sp.method || 'GET', risk = sp.risk || 'L1';
    const scopes = new Set(sp.scopes || ['brain']);
    const scopeChip = (v, label) => {
      const c = h('button', { class: `tl-chip sc-${v}` + (scopes.has(v) ? ' on' : ''), onclick: () => {
        if (scopes.has(v) && scopes.size === 1) return toast('至少要有一个能用它', 'bad');
        scopes.has(v) ? scopes.delete(v) : scopes.add(v); c.classList.toggle('on', scopes.has(v)); hint();
      } }, label);
      return c;
    };
    const frontHint = h('div', { class: 'tl-hint' });
    const hint = () => { frontHint.textContent = scopes.has('front') ? '前台（语音模型）只能传一句话：它会被填进第一个文字参数。有后果（L2）的工具前台不能直接用。' : ''; };
    hint();
    const kindSeg = seg([['python', 'Python'], ['shell', 'Shell'], ['http', 'HTTP']], () => kind, (v) => { kind = v; paintImpl(); refreshBinds(); });
    const riskSeg = seg([['L0', 'L0 只读'], ['L1', 'L1 可撤回'], ['L2', 'L2 有后果']], () => risk, (v) => { risk = v; refreshBinds(); });
    const methodSeg = seg(['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => [m, m]), () => method, (v) => { method = v; refreshBinds(); });
    const toI = h('input', { class: 'inp num', value: sp.timeout || 30 });
    function paintImpl() {
      implBox.innerHTML = '';
      if (kind === 'python') implBox.append(h('div', { class: 'tl-fd' }, h('label', null, '代码', h('span', null, '定义 run(args) 并返回结果；在独立的 Python 里运行，可以用标准库，print 的内容也会带回')), codeI));
      else if (kind === 'shell') implBox.append(h('div', { class: 'tl-fd' }, h('label', null, '命令', h('span', null, 'zsh；{{参数名}} 会换成转义好的值，全部参数也在 $GENIE_ARGS（JSON）里')), cmdI));
      else implBox.append(h('div', { class: 'tl-fd' }, h('label', null, '请求'), h('div', { class: 'tl-line' }, methodSeg, urlI)),
        h('div', { class: 'tl-fd' }, h('label', null, '请求头', h('span', null, 'JSON，可选')), hdrI),
        h('div', { class: 'tl-fd' }, h('label', null, '请求体', h('span', null, '可选')), bodyI));
    }
    paintImpl();
    const collect = () => {
      let params;
      try { params = JSON.parse(sch.value || '{}'); } catch (e) { throw { message: '参数 Schema 不是合法的 JSON：' + e.message }; }
      let headers = {};
      if (kind === 'http' && hdrI.value.trim()) { try { headers = JSON.parse(hdrI.value); } catch { throw { message: '请求头应该是 JSON 对象' }; } }
      const o = { name: nameI.value.trim(), description: descI.value.trim(), kind, params, scopes: [...scopes], category: catI.value.trim() || '自定义', risk,
        timeout: Number(toI.value) || 30, enabled: sp.enabled !== false };
      if (kind === 'python') o.code = codeI.value; else if (kind === 'shell') o.command = cmdI.value.trim();
      else Object.assign(o, { url: urlI.value.trim(), method, headers, body: bodyI.value });
      return o;
    };
    const argsI = watchFocus(h('textarea', { class: 'inp mono', rows: 3, spellcheck: 'false' }));
    try { argsI.value = JSON.stringify(sampleArgs(JSON.parse(sch.value))); } catch { argsI.value = '{}'; }
    const out = h('pre', { class: 'tl-out' });
    out.style.display = 'none';
    const runB = h('button', { class: 'btn sm' }, '▶ 试运行');
    runB.onclick = async () => {
      let tool, args;
      try { tool = collect(); args = JSON.parse(argsI.value || '{}'); } catch (e) { toast(e.message || '参数不是合法的 JSON', 'bad'); return; }
      runB.disabled = true; runB.innerHTML = '<i class="spin"></i>运行中'; Orb.busy(true);
      try {
        const r = await call('tools.test', { tool, args });
        out.style.display = ''; out.className = 'tl-out ' + (r.ok ? 'ok' : 'bad');
        out.textContent = r.ok ? JSON.stringify(r.result, null, 2) : r.error;
        Orb.emote(r.ok ? 'happy' : 'shake');
      } catch (e) { out.style.display = ''; out.className = 'tl-out bad'; out.textContent = errText(e); }
      finally { runB.disabled = false; runB.textContent = '▶ 试运行'; Orb.busy(false); }
    };
    const fmtB = h('button', { class: 'btn ghost sm', onclick: () => { try { sch.value = JSON.stringify(JSON.parse(sch.value), null, 2); } catch (e) { toast('不是合法的 JSON：' + e.message, 'bad'); } } }, '格式化');
    const doSave = async () => {
      let tool;
      try { tool = collect(); } catch (e) { toast(e.message, 'bad'); Orb.emote('shake'); return; }
      try {
        await call('tools.save', { tool, original: E.isNew ? null : E.original });
        await loadToolbox(); TL.edit = null; S.dirty = null; S.onSave = null; TL.open.add(tool.name); paint();
        toast(E.isNew ? `造好了：${tool.name}` : '已保存'); Orb.emote(E.isNew ? 'happy' : 'nod');
      } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
    };
    S.onSave = doSave;
    const initial = (() => { try { return JSON.stringify(collect()); } catch { return ''; } })();
    S.dirty = () => { try { return JSON.stringify(collect()) !== initial; } catch { return true; } };
    const cancel = () => { TL.edit = null; S.dirty = null; S.onSave = null; paint(); };
    return h('div', { class: 'card tl-ed' },
      h('div', { class: 'card-hd' }, h('div', { class: 'ic' }, px('wrench', '#C48BFF', 20)),
        h('div', null, h('div', { class: 't' }, E.isNew ? '新建工具' : `编辑 ${E.original}`), h('div', { class: 's' }, '自定义工具保存在 ~/Library/Application Support/OpenGenie/tools/，保存后模型下一步就能调用。'))),
      h('div', { class: 'tl-form' },
        h('div', { class: 'tl-line' }, h('div', { class: 'tl-fd grow' }, h('label', null, '名称', h('span', null, '小写字母开头，字母数字下划线')), nameI),
          h('div', { class: 'tl-fd' }, h('label', null, '分类'), catI, cats)),
        h('div', { class: 'tl-fd' }, h('label', null, '描述'), descI),
        h('div', { class: 'tl-line' }, h('div', { class: 'tl-fd' }, h('label', null, '谁能用'), h('div', { class: 'tl-line' }, scopeChip('brain', '后台'), scopeChip('front', '前台'))),
          h('div', { class: 'tl-fd' }, h('label', null, '类型'), kindSeg), h('div', { class: 'tl-fd' }, h('label', null, '风险'), riskSeg),
          h('div', { class: 'tl-fd' }, h('label', null, '超时（秒）'), toI)),
        frontHint, implBox,
        h('div', { class: 'tl-fd' }, h('label', null, '参数 Schema', h('span', null, 'JSON Schema：模型按它传参')), sch, h('div', { class: 'tl-line end' }, fmtB)),
        h('div', { class: 'tl-fd' }, h('label', null, '试运行参数', h('span', null, 'JSON；不用先保存')), argsI, h('div', { class: 'tl-line' }, runB)), out),
      h('div', { class: 'card-ft' }, h('span', { class: 'sp', style: 'flex:1' }), h('button', { class: 'btn ghost sm', onclick: cancel }, '取消'),
        h('button', { class: 'btn pri sm', onclick: doSave }, E.isNew ? '保存' : '保存修改'), h('span', { class: 'muted' }, '⌘S')));
  }

  /* ---- skills */
  function skillCard(s) {
    const open = TL.skOpen.has(s.name);
    const c = h('div', { class: 'sk' + (s.enabled ? '' : ' off') + (open ? ' open' : '') });
    const fromPlugin = String(s.source || '').startsWith('plugin:');
    const by = s.source === 'builtin' ? '内置' : fromPlugin ? `插件 ${s.source.slice(7)}` : s.author === 'genie' ? `${name()} 写的` : '你写的';
    c.append(h('div', { class: 'sk-hd' }, px('skill', s.scope === 'front' ? '#5EE6C8' : s.scope === 'both' ? '#9AA6FF' : '#C48BFF', 13),
      h('span', { class: 'tl-name' }, s.name), tlTag('sc-' + s.scope, SCOPE_T[s.scope]), h('span', { class: 'sp' }),
      fromPlugin ? null : tgInline(() => s.enabled, async (v) => {
        try { await call('skills.toggle', { name: s.name, enabled: v }); s.enabled = v; toast(`${s.name}：${v ? '已启用' : '已停用'}`); Orb.emote(v ? 'nod' : 'oops'); paint(); }
        catch (e) { toast(errText(e), 'bad'); }
      })),
      h('div', { class: 'sk-d' }, s.description));
    const body = h('pre', { class: 'sk-body' }, '加载中…');
    if (open) {
      c.append(body);
      call('skills.get', { name: s.name }).then((r) => { body.textContent = r.skill.body; if (r.skill.files.length) c.insertBefore(h('div', { class: 'sk-files' }, '附带文件：', r.skill.files.join('  ·  ')), body.nextSibling); })
        .catch((e) => { body.textContent = errText(e); });
    }
    c.append(h('div', { class: 'sk-ft' }, h('span', null, by), h('span', null, `· ${s.chars} 字`), s.files.length ? h('span', null, `· ${s.files.length} 个附件`) : null,
      h('span', null, '· ' + ago(s.updated)), h('span', { class: 'sp' }),
      h('button', { class: 'btn ghost sm', onclick: () => { open ? TL.skOpen.delete(s.name) : TL.skOpen.add(s.name); paint(); } }, open ? '收起' : '查看'),
      s.source === 'builtin' || fromPlugin ? null : h('button', { class: 'btn ghost sm', onclick: async () => {
        try { const r = await call('skills.get', { name: s.name }); TL.skEdit = { isNew: false, original: s.name, skill: r.skill }; paint(); edBox.scrollIntoView({ block: 'nearest' }); }
        catch (e) { toast(errText(e), 'bad'); }
      } }, '编辑'),
      s.source === 'builtin' || fromPlugin ? null : h('button', { class: 'btn ghost sm danger', onclick: async () => {
        const r = await call('app.confirm', { title: `删除技能 ${s.name}？`, message: '模型就不会再用它了（文件夹会移到 skills/.trash，可以手动找回）。', ok: '删除', danger: true });
        if (!r.ok) return;
        try { await call('skills.delete', { name: s.name }); await loadToolbox(); paint(); toast('已删除'); Orb.emote('oops'); } catch (e) { toast(errText(e), 'bad'); }
      } }, '删除')));
    return c;
  }
  function skillEditor() {
    const E = TL.skEdit, sk = E.skill;
    let mode = 'form', scope = sk.scope || 'brain';
    const nameI = watchFocus(h('input', { class: 'inp mono', placeholder: 'weekly-report', spellcheck: 'false', value: sk.name || '' }));
    const descI = watchFocus(h('textarea', { class: 'inp', rows: 2, spellcheck: 'false', placeholder: '做什么、什么时候用。模型靠这句话判断要不要读这个技能。' }));
    descI.value = sk.description || '';
    const bodyI = watchFocus(h('textarea', { class: 'inp mono code', rows: 14, spellcheck: 'false' }));
    bodyI.value = sk.body || '';
    const rawI = watchFocus(h('textarea', { class: 'inp mono code', rows: 18, spellcheck: 'false',
      placeholder: '---\nname: weekly-report\ndescription: 写周报时用：…\nmetadata:\n  scope: brain\n---\n\n# 正文…' }));
    rawI.value = sk.raw || '';
    const note = h('div', { class: 'tl-hint' });
    const paintNote = () => { note.textContent = scope === 'brain' ? '后台：大脑的提示词里只放名字和描述，需要时再读正文——正文可以写长。'
      : '前台：正文会直接写进语音模型的提示词（每个最多约 600 字），要短、写成一条条规矩。改了会让语音会话重连一次。'; };
    paintNote();
    const scopeSeg = seg([['brain', '后台'], ['front', '前台'], ['both', '前后台']], () => scope, (v) => { scope = v; paintNote(); refreshBinds(); });
    const formBox = h('div', { class: 'tl-form' },
      h('div', { class: 'tl-line' }, h('div', { class: 'tl-fd grow' }, h('label', null, '名称', h('span', null, '小写字母、数字、连字符')), nameI),
        h('div', { class: 'tl-fd' }, h('label', null, '谁能用'), scopeSeg)),
      note,
      h('div', { class: 'tl-fd' }, h('label', null, '描述'), descI),
      h('div', { class: 'tl-fd' }, h('label', null, '正文', h('span', null, 'Markdown：什么时候用、步骤、规范、例子')), bodyI));
    const rawBox = h('div', { class: 'tl-form' }, h('div', { class: 'tl-fd' }, h('label', null, 'SKILL.md', h('span', null, '整段粘贴标准的 Agent Skill（frontmatter 里要有 name 和 description）')), rawI));
    const body = h('div');
    const modeSeg = seg([['form', '表单'], ['raw', '粘贴 SKILL.md']], () => mode, (v) => { mode = v; body.innerHTML = ''; body.append(v === 'form' ? formBox : rawBox); refreshBinds(); });
    body.append(formBox);
    const before = JSON.stringify([sk.name, sk.description, sk.body, sk.scope]);
    const doSave = async () => {
      const p = mode === 'raw' ? { raw: rawI.value, original: E.isNew ? null : E.original }
        : { name: nameI.value.trim(), description: descI.value.trim(), body: bodyI.value, scope, original: E.isNew ? null : E.original };
      try {
        const r = await call('skills.save', p);
        await loadToolbox(); TL.skEdit = null; S.dirty = null; S.onSave = null; paint();
        toast(E.isNew ? `学会了：${r.skill.name}` : '已保存'); Orb.emote(E.isNew ? 'gulp' : 'nod');
      } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
    };
    S.onSave = doSave;
    S.dirty = () => E.isNew || mode === 'raw' || JSON.stringify([nameI.value.trim(), descI.value.trim(), bodyI.value, scope]) !== before;
    return h('div', { class: 'card tl-ed' },
      h('div', { class: 'card-hd' }, h('div', { class: 'ic' }, px('skill', '#C48BFF', 20)),
        h('div', null, h('div', { class: 't' }, E.isNew ? '新建技能' : `编辑 ${E.original}`), h('div', { class: 's' }, '按 Agent Skills 标准保存成 skills/<名字>/SKILL.md，可以和别的工具互相拷贝。')),
        h('div', { class: 'r' }, modeSeg)),
      body,
      h('div', { class: 'card-ft' }, h('span', { style: 'flex:1' }), h('button', { class: 'btn ghost sm', onclick: () => { TL.skEdit = null; S.dirty = null; S.onSave = null; paint(); } }, '取消'),
        h('button', { class: 'btn pri sm', onclick: doSave }, '保存'), h('span', { class: 'muted' }, '⌘S')));
  }

  let edFor = null;   // the open editor survives repaints (filters, toggles) so nothing typed is lost
  function paintEditor() {
    const cur = TL.tab === 'tools' ? TL.edit : TL.skEdit;
    if (cur && cur === edFor && edBox.firstChild) return;
    edBox.innerHTML = ''; edFor = cur;
    if (cur) edBox.append(TL.tab === 'tools' ? toolEditor() : skillEditor());
  }
  function paint() {
    paintFilters();
    paintEditor();
    list.innerHTML = '';
    if (TL.tab === 'tools') {
      addB.textContent = '＋ 新建工具';
      const all = ((S.tools || {}).tools || []).filter(tlMatches).filter((t) => !TL.cat || t.category === TL.cat);
      if (!all.length) { list.append(h('div', { class: 'empty' }, h('div', { class: 't' }, '没有符合的工具'), h('div', null, '换个标签或关键词试试。'))); return; }
      const cats = ((S.tools || {}).categories || []);
      const groups = [...new Set([...cats, ...all.map((t) => t.category)])].filter((c) => all.some((t) => t.category === c));
      for (const c of groups) {
        const items = all.filter((t) => t.category === c);
        list.append(h('div', { class: 'tl-grp' }, h('div', { class: 'tl-gh' }, c, h('b', null, items.length)), h('div', { class: 'card' }, items.map(toolRow))));
      }
    } else {
      addB.textContent = '＋ 新建技能';
      const q = TL.q.trim().toLowerCase();
      const all = (S.skills || []).filter((s) => (TL.scope === 'all' || (TL.scope === 'front' ? s.scope !== 'brain' : TL.scope === 'brain' ? s.scope !== 'front' : s.scope === 'both'))
        && (TL.source !== 'off' || !s.enabled) && (!q || s.name.includes(q) || s.description.toLowerCase().includes(q)));
      if (!all.length && !TL.skEdit) {
        list.append(h('div', { class: 'empty' }, h('div', { class: 't' }, (S.skills || []).length ? '没有符合的技能' : '还没有技能'),
          h('div', null, (S.skills || []).length ? '换个标签或关键词试试。' : `技能是一段"照着做"的说明：怎么写周报、开会时怎么配合你、某个项目的规矩……写好后 ${name()} 遇到相关的事会先读它。也可以直接对它说"把刚才的做法存成技能"。`)));
        return;
      }
      list.append(h('div', { class: 'sk-grid' }, all.map(skillCard)));
    }
  }
  paint();
  return [
    offlineBanner(),
    lead(`${esc(name())} 的两个模型能调用哪些工具、会照着哪些技能做事。<b>前台</b>是实时语音模型（只有一个原生工具 delegate_task，其余能力借它的前缀），<b>后台</b>是大脑。点一行看描述和参数 Schema。`),
    head, filters, edBox, list,
    sec('设置'),
    h('div', { class: 'card needs-core' },
      fToggle('tools.self_manage', `允许 ${esc(name())} 自己管理工具和技能`, '打开后大脑可以创造、修改、停用工具，也可以写和改技能。会在电脑上运行代码的工具、以及任何删除，都要先问你。')),
  ];
};

/* ================================================================== final-prompt preview (drawer over everything) */
async function preview(target) {
  const dr = $('#drawer'), veil = $('#veil');
  dr.innerHTML = '';
  const pre = h('pre', null, '加载中…');
  const meta = h('div', { class: 's' });
  const tabs = seg([['front', '前台'], ['brain', '大脑']], () => target, (v) => preview(v));
  dr.append(h('div', { class: 'dh' }, h('div', null, h('div', { class: 't' }, '最终提示词'), meta), h('span', { class: 'grow' }), tabs,
    h('button', { class: 'btn sm', onclick: () => { navigator.clipboard.writeText(pre.textContent).then(() => toast('已拷贝')); } }, '拷贝'),
    h('button', { class: 'btn ghost sm', onclick: closeDrawer }, '关闭')), pre);
  dr.classList.add('on'); veil.classList.add('on');
  try {
    const r = await call('prompts.preview', { target });
    pre.textContent = r.text;
    meta.textContent = `${target === 'front' ? '发给语音前台的任务提示词' : '发给大脑的系统提示词'} · ${r.chars ?? r.text.length} 字`;
  } catch (e) { pre.textContent = errText(e); }
}
function closeDrawer() {
  if (S.onDrawerClose) { const f = S.onDrawerClose; S.onDrawerClose = null; f(); }
  $('#drawer').classList.remove('on'); $('#veil').classList.remove('on');
}
$('#veil').onclick = closeDrawer;

/* ================================================================== connectors (docs/08) */
const CX_LEVELS = [['silent', '静默'], ['notify', '提示'], ['speak', '开口'], ['ask', '要回答']];
const CX_PERMS = [['speak', '出声', '可以让 Genie 开口转告'], ['wake', '唤醒', '睡着时可以叫醒它'], ['ask', '提问', '可以问你问题、等你回答'],
  ['card', '卡片', '可以在桌面上显示卡片和进度'], ['task', '派任务', '可以请 Genie 操作电脑（照样会先征得你同意）'],
  ['secret', '密钥', '可以向你要密钥库里的密码、API Key：每次都弹出指纹（或 Mac 密码）验证，你同意了才给，给了会告诉你给的是哪一条']];
const CX_SNIPS = [
  ['claude_mcp', 'Claude Code · MCP', '在终端运行一次。之后 Claude Code 就多了 genie_notify、genie_ask、genie_status、genie_inbox 等工具：干完活告诉你、需要决定时问你、读你让 Genie 转告的话。'],
  ['claude_hook', 'Claude Code · Hook', '合并进 ~/.claude/settings.json（或项目里的 .claude/settings.json）。每次 Claude Code 结束一轮回答，Genie 都会提示你。'],
  ['curl', 'curl', '任何脚本、定时任务、CI 都能用。text 是要说的话；加 "level":"speak" 让 Genie 开口，加 "trigger" 给它分类。'],
  ['python', 'Python', '只用标准库。ask 会等到你回答（或超时）再返回。'],
  ['websocket', 'WebSocket', '常驻连接：随时发消息，也随时收到你的回答、转告和动作调用。'],
];
const cxUI = { open: new Set(), expand: new Set(), folds: new Set(), tab: {}, snips: {}, composing: false, wake: {}, main: null };
const IG = { tools: null, busy: null };
const IG_STATE = { on: ['ok', '已接入'], off: ['idle', '没接入'], stale: ['bad', 'token 失效了，重新接入一下'], moved: ['bad', 'Genie 换了位置，重新接入一下'] };
async function loadConnectors() { try { S.cx = await call('connectors.list'); } catch { /* offline */ } }
function cxSeg(options, cur, pick) {
  const box = h('div', { class: 'seg cx-seg' });
  options.forEach(([v, l]) => {
    const s = h('span', { class: v === cur ? 'on' : '' }, l);
    s.onclick = (e) => { e.stopPropagation(); if (v !== cur) pick(v); };
    box.append(s);
  });
  return box;
}
function copyBtn(get, label = '拷贝') {
  return h('button', { class: 'btn sm', onclick: (e) => { e.stopPropagation(); navigator.clipboard.writeText(get()).then(() => { toast('已拷贝'); Orb.emote('nod'); }); } }, label);
}
/** A collapsible section: remembers whether it's open across repaints, shows a count on the right. Content may be a
    node, a list, or a function called the first time it opens (so expensive parts load only when looked at). */
function fold(key, label, content, { count = 0, onOpen } = {}) {
  const n = h('span', { class: 'fold-n' }, count ? String(count) : '');
  if (!count) n.style.display = 'none';
  const body = h('div', { class: 'fold-b' });
  const head = h('button', { class: 'fold-h', type: 'button' }, h('i', { class: 'chev' }), h('span', null, label), n);
  const box = h('div', { class: 'fold' });
  let built = false;
  const fill = () => {
    if (built) return;
    built = true;
    const c = typeof content === 'function' ? content() : content;
    body.append(...[].concat(c).filter((x) => x != null));
    if (onOpen) onOpen();
  };
  const apply = () => { const on = cxUI.folds.has(key); box.classList.toggle('open', on); body.style.display = on ? '' : 'none'; head.setAttribute('aria-expanded', on); if (on) fill(); };
  head.onclick = () => { if (cxUI.folds.has(key)) cxUI.folds.delete(key); else cxUI.folds.add(key); apply(); Orb.emote('nod'); };
  apply();
  box.append(head, body);
  box.setCount = (v) => { n.textContent = v ? String(v) : ''; n.style.display = v ? '' : 'none'; };
  box.body = body;
  box.fill = fill;
  return box;
}
async function cxCall(method, params, ok, react) {
  try {
    const r = await call(method, params);
    if (ok) toast(ok);
    if (react) Orb.emote(react);
    await loadConnectors();
    if (S.cxPaint) S.cxPaint();
    return r;
  } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); return null; }
}
SHEET.connectors = () => {
  const strip = h('div', { class: 'conn-strip' });
  const head = h('div', { class: 'card cx-hubline needs-core' });
  const asks = h('div'), pairs = h('div'), list = h('div', { class: 'cx-list' }), activity = h('div', { class: 'cx-act' });
  const tplBox = h('div', { class: 'cx-tplbox' });
  const newBtn = h('button', { class: 'btn sm', onclick: () => { cxUI.composing = !cxUI.composing; paint(); } }, '＋ 新建');
  const composer = h('div', { class: 'card cx-new' });
  const fsCard = feishuCard();
  const ccCard = claudeCard();
  const ccLink = h('div', { class: 'ig-one' });
  const aiBox = h('div', { class: 'ig-list' });
  const actFold = fold('cx-act', '最近动态', activity);
  const moreFold = fold('cx-more', '通知与高级', h('div', null,
    fToggle('connectors.speak_notify', '念出通知', '连接器发来的通知，' + esc(name()) + ' 会用它的声音念给你听。关掉后只显示字幕；标成「开口」「要回答」的消息照样会念。单个连接器的「出声」权限、关掉「说」也会让它不出声。'),
    fNum('connectors.card_over', '长消息另开卡片', '超过这么多字的消息，字幕和语音只说开头，完整内容放在一张卡片里，看完它会自己收到屏幕边上。', { min: 20, max: 2000, unit: '字' }),
    h('div', { class: 'cx-hr' }),
    fNum('connectors.port', '端口', '被占用时会自动顺延到下一个可用端口。', { min: 1024, max: 65535 }),
    fToggle('connectors.lan', '允许局域网访问', '默认只有这台 Mac 上的程序能连。打开后，同一网络里的设备也能用 token 连进来。'),
    h('div', { class: 'muted cx-note' }, '接入说明：把这个地址发给任何 AI，它读一下就知道怎么连（也可以自己申请配对，你点「允许」即可）。')));

  function hubCard() {
    const L = S.cx || {};
    head.innerHTML = '';
    const state = !L.enabled ? ['idle', '已关闭'] : L.running ? ['ok', '在听'] : ['bad', '端口没开起来'];
    head.append(
      h('i', { class: 'dot ' + state[0] }),
      h('span', { class: 'muted' }, '接入口'),
      h('span', { class: 'mono cx-url' }, L.url || '—'),
      h('span', { class: 'muted' }, state[1]),
      L.url ? copyBtn(() => L.url, '拷贝') : null,
      h('span', { class: 'grow' }),
      h('span', { class: 'muted cx-hub-n' }, `${(L.connectors || []).length} 个`),
      tgInline(() => !!L.enabled, (v) => save({ 'connectors.enabled': v }, v ? '接入口已打开' : '接入口已关闭').then(() => setTimeout(async () => { await loadConnectors(); paint(); }, 500))));
  }

  function pendingPairs() {
    const L = S.cx || {};
    pairs.innerHTML = '';
    if (!(L.pairings || []).length) return;
    pairs.append(sec('等你批准'));
    (L.pairings || []).forEach((p) => {
      pairs.append(h('div', { class: 'card cx-pend' },
        h('div', { class: 'cx-pend-tx' }, h('b', null, p.name), h('span', null, ' 想连接到 ', name()), p.description ? h('div', { class: 'muted' }, p.description) : null,
          (p.triggers || []).length ? h('div', { class: 'muted' }, '会用到：' + p.triggers.map((t) => (typeof t === 'string' ? t : t.name)).join('、')) : null),
        h('div', { class: 'cx-pend-act' },
          h('button', { class: 'btn pri sm', onclick: () => cxCall('connectors.pair', { id: p.id, ok: true }, `已允许 ${p.name}`, 'happy') }, '允许'),
          h('button', { class: 'btn ghost sm', onclick: () => cxCall('connectors.pair', { id: p.id, ok: false }, '已拒绝', 'shake') }, '拒绝'))));
    });
  }

  function pendingAsks() {
    const L = S.cx || {};
    asks.innerHTML = '';
    if (!(L.asks || []).length) return;
    asks.append(sec('等你回答'));
    (L.asks || []).forEach((a) => {
      const answer = h('input', { class: 'inp', placeholder: '写下回答，回车发送', spellcheck: 'false' });
      answer.addEventListener('keydown', (e) => { if (e.key === 'Enter' && answer.value.trim()) cxCall('connectors.reply', { ask: a.id, text: answer.value.trim() }, `已回复 ${a.name}`, 'nod'); });
      asks.append(h('div', { class: 'card cx-ask' },
        h('div', { class: 'cx-ask-q' }, h('b', null, a.name), '：', a.question, h('span', { class: 'muted' }, ' · ' + ago(a.at))),
        h('div', { class: 'cx-ask-a' },
          ...(a.options || []).map((o) => h('button', { class: 'btn sm', onclick: () => cxCall('connectors.reply', { ask: a.id, choice: o.id }, `已回复 ${a.name}：${o.label}`, 'nod') }, o.label)),
          a.free_text ? watchFocus(answer) : null)));
    });
  }

  function snippets(c) {
    const box = h('div', { class: 'cx-snips' });
    const data = cxUI.snips[c.id];
    if (!data) {
      box.append(h('div', { class: 'muted' }, '正在取接入方式…'));
      call('connectors.snippets', { id: c.id }).then((r) => { cxUI.snips[c.id] = r; paint(); }).catch((e) => toast(errText(e), 'bad'));
      return box;
    }
    const tab = cxUI.tab[c.id] || 'claude_mcp';
    const meta = CX_SNIPS.find((s) => s[0] === tab) || CX_SNIPS[0];
    const code = data.snippets[tab] || '';
    box.append(
      h('div', { class: 'cx-tok' }, h('span', { class: 'muted' }, 'token'), h('span', { class: 'mono' }, data.token), copyBtn(() => data.token),
        h('span', { class: 'muted cx-tok-n' }, '像密码一样，只给你信任的程序。')),
      cxSeg(CX_SNIPS.map((s) => [s[0], s[1]]), tab, (v) => { cxUI.tab[c.id] = v; paint(); }),
      h('p', { class: 'muted cx-snip-n' }, meta[2]),
      h('div', { class: 'cx-code' }, h('pre', { class: 'mono' }, code), copyBtn(() => code)));
    return box;
  }

  /** One connector: a compact row; 详情 opens what it may do, its triggers and how to connect. */
  function connectorCard(c) {
    const open = cxUI.expand.has(c.id);
    const el = h('div', { class: 'card cx' + (c.enabled ? '' : ' off') + (open ? ' open' : ''), style: `--c:${c.color}` });
    const seen = c.live ? '在线 · 常驻连接' : c.online ? `在线 · ${ago(c.last_seen)}` : c.last_seen ? `上次 ${ago(c.last_seen)}` : '还没连过';
    const nm = h('b', { class: 'cx-name', contenteditable: 'plaintext-only', spellcheck: 'false', title: '点击改名' }, c.name);
    nm.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); nm.blur(); } if (e.key === 'Escape') { nm.textContent = c.name; nm.blur(); } });
    nm.addEventListener('blur', () => { const v = nm.textContent.trim(); if (v && v !== c.name) cxCall('connectors.update', { id: c.id, name: v }, '已改名', 'nod'); else nm.textContent = c.name; });
    const stats = c.stats || {};
    const trs = c.triggers || [];
    el.append(h('div', { class: 'cx-hd' },
      h('i', { class: 'cx-dot' + (c.live ? ' live' : c.online ? ' on' : '') }),
      h('div', { class: 'cx-title' }, nm, h('span', { class: 'cx-meta' }, seen,
        h('span', { class: 'muted' }, ` · 收 ${stats.in || 0} · 发 ${stats.out || 0}${trs.length ? ` · ${trs.length} 个触发器` : ''}`),
        c.origin === 'paired' ? h('span', { class: 'muted' }, ' · 自己申请的') : null,
        c.origin === 'plugin' ? h('span', { class: 'muted', title: `插件 ${c.plugin || ''} 的模板 ${c.template || ''}；之后和手动建的连接器一样` }, ' · 来自插件模板') : null)),
      h('span', { class: 'grow' }),
      h('button', { class: 'cx-x' + (open ? ' on' : ''), title: open ? '收起' : '详情', onclick: (e) => { e.stopPropagation(); open ? cxUI.expand.delete(c.id) : cxUI.expand.add(c.id); paint(); } }, open ? '收起' : '详情'),
      tgInline(() => c.enabled, (v) => cxCall('connectors.update', { id: c.id, enabled: v }, v ? `${c.name} 已启用` : `${c.name} 已停用`, v ? 'nod' : 'oops'))));
    if (!open) return el;

    if (c.description) el.append(h('div', { class: 'cx-desc' }, c.description));
    el.append(h('div', { class: 'cx-perms' }, ...CX_PERMS.map(([k, l, d]) => {
      const on = !!(c.perms || {})[k];
      return h('button', { class: 'pill' + (on ? ' on' : ''), title: d, onclick: () => cxCall('connectors.update', { id: c.id, perms: { [k]: !on } }, `${l}：${on ? '关' : '开'}`, on ? 'oops' : 'nod') }, l);
    })));
    if (trs.length) {
      el.append(h('div', { class: 'cx-trs' }, ...trs.map((t) => h('div', { class: 'cx-tr' + (t.enabled === false ? ' off' : '') },
        h('div', { class: 'cx-tr-n' }, h('span', { class: 'mono' }, t.name), t.kind === 'action' ? h('span', { class: 'cx-k' }, '动作') : null,
          t.description ? h('span', { class: 'muted' }, t.description) : null),
        t.kind === 'action' ? h('span', { class: 'muted cx-tr-hint' }, `${name()} 可以让它去做`)
          : cxSeg(CX_LEVELS, t.effective || t.level, (v) => cxCall('connectors.update', { id: c.id, trigger: { name: t.name, override: v } }, `${t.name}：${CX_LEVELS.find((x) => x[0] === v)[1]}`, 'nod')),
        tgInline(() => t.enabled !== false, (v) => cxCall('connectors.update', { id: c.id, trigger: { name: t.name, enabled: v } }, v ? '已打开' : '已静音', v ? 'nod' : 'oops'))))));
    }
    el.append(fold('cx-snip-' + c.id, '接入方式', () => snippets(c), { onOpen: () => Orb.emote('look') }));
    el.append(h('div', { class: 'cx-ft' },
      h('span', { class: 'cx-test' }, h('span', { class: 'muted' }, '试一下'),
        ...[['notify', '提示'], ['speak', '开口'], ['ask', '提问']].map(([k, l]) =>
          h('button', { class: 'btn ghost sm', onclick: () => cxCall('connectors.test', { id: c.id, kind: k }, null, null) }, l))),
      h('span', { class: 'grow' }),
      h('button', { class: 'btn ghost sm', onclick: async () => {
        const r = await call('app.confirm', { title: `重置 ${c.name} 的 token？`, message: '旧 token 立刻失效，用它的程序需要换成新的。', ok: '重置' });
        if (!r.ok) return;
        const out = await cxCall('connectors.rotate', { id: c.id }, '已重置，新 token 在「接入方式」里', 'nod');
        if (out) { cxUI.snips[c.id] = out; cxUI.folds.add('cx-snip-' + c.id); cxUI.expand.add(c.id); paint(); }
      } }, '重置 token'),
      h('button', { class: 'btn ghost sm danger', onclick: async () => {
        const r = await call('app.confirm', { title: `删除 ${c.name}？`, message: '它将不能再连到 Genie。', ok: '删除', danger: true });
        if (r.ok) { cxUI.expand.delete(c.id); delete cxUI.snips[c.id]; cxCall('connectors.delete', { id: c.id }, '已删除', 'oops'); }
      } }, '删除')));
    return el;
  }

  function composerCard() {
    composer.innerHTML = '';
    const L = S.cx || {};
    const show = cxUI.composing || !(L.connectors || []).length;
    composer.style.display = show ? '' : 'none';
    if (!show) return;
    const nm = watchFocus(h('input', { class: 'inp', placeholder: '名字，比如 Claude Code、备份脚本、CI', spellcheck: 'false' }));
    const ds = watchFocus(h('input', { class: 'inp', placeholder: '它是做什么的（可选）', spellcheck: 'false' }));
    const make = async (preset) => {
      const n = (preset && preset.name) || nm.value.trim();
      if (!n) { nm.focus(); Orb.emote('tilt'); return; }
      const r = await cxCall('connectors.create', { name: n, description: (preset && preset.description) || ds.value.trim(), triggers: preset && preset.triggers }, `已新建 ${n}`, 'happy');
      if (r) { cxUI.composing = false; cxUI.expand.add(r.connector.id); cxUI.snips[r.connector.id] = r; if (preset && preset.tab) cxUI.tab[r.connector.id] = preset.tab; paint(); }
    };
    nm.addEventListener('keydown', (e) => { if (e.key === 'Enter') make(); });
    composer.append(
      h('div', { class: 'cx-new-row' }, nm, ds, h('button', { class: 'btn pri', onclick: () => make() }, '新建')),
      h('div', { class: 'cx-new-presets' }, h('span', { class: 'muted' }, '常用：'),
        h('button', { class: 'pill', onclick: () => make({ name: 'Claude Code', description: '写代码的 AI 助手：干完活告诉我，需要决定时问我', tab: 'claude_mcp',
          triggers: [{ name: 'task.done', level: 'notify', description: '完成了一轮任务' }, { name: 'need.input', level: 'ask', description: '需要你做决定' }] }) }, 'Claude Code'),
        h('button', { class: 'pill', onclick: () => make({ name: 'CI', description: '构建和测试', tab: 'curl',
          triggers: [{ name: 'build.failed', level: 'speak', description: '构建失败' }, { name: 'build.passed', level: 'notify', description: '构建通过' }] }) }, 'CI / 构建'),
        h('button', { class: 'pill', onclick: () => make({ name: '脚本', description: '定时任务和自动化脚本', tab: 'python' }) }, '脚本 / 定时任务')));
  }

  /** Connector templates of the enabled plugins (docs/11 §4.4): nothing exists until the user clicks 添加连接器. */
  function templatesCard() {
    tplBox.innerHTML = '';
    const ts = (S.cx && S.cx.templates) || [];
    if (!ts.length) return;
    const add = async (t) => {
      const r0 = await call('app.confirm', { title: `添加「${t.name}」？`, ok: '添加',
        message: `来自插件「${t.plugin_name}」。它会得到自己的 token，可以：${(t.perms_text || []).join('、') || '什么也不能'}。`
          + (t.callback_url ? `\n回调地址：${t.callback_url}` : '') + '\n之后和手动建的连接器一样，权限可以随时改；停用或卸载插件不会删掉它。' });
      if (!r0.ok) return;
      const r = await cxCall('connectors.create_from_template', { plugin: t.plugin_id, template: t.id }, `已添加 ${t.name}`, 'happy');
      if (r) { cxUI.expand.add(r.connector.id); cxUI.snips[r.connector.id] = r; cxUI.folds.add('cx-snip-' + r.connector.id); paint(); }
    };
    tplBox.append(sec('插件连接器模板', h('span', { class: 'muted' }, `${ts.length} 个 · 点了才会创建`)),
      h('div', { class: 'card cx-tpls needs-core' }, ts.map((t) => h('div', { class: 'cx-tpl', style: `--c:${/^#[0-9A-Fa-f]{6}$/.test(t.color || '') ? t.color : '#5EE6C8'}` },
        h('i', { class: 'cx-dot on' }),
        h('div', { class: 'cx-tpl-b' },
          h('div', null, h('b', null, t.name), h('span', { class: 'muted' }, ` · 插件「${t.plugin_name}」`), t.created ? h('span', { class: 'muted' }, ` · 已添加 ${t.created} 个`) : null),
          t.description ? h('div', { class: 'cx-desc' }, t.description) : null,
          (t.triggers || []).length ? h('div', { class: 'muted' }, '触发器：' + t.triggers.map((x) => x.name + (x.kind === 'action' ? '（动作）' : `（${(CX_LEVELS.find((l) => l[0] === x.level) || [0, x.level])[1]}）`)).join('、')) : null,
          h('div', { class: 'muted' }, '可以：' + ((t.perms_text || []).join('、') || '什么也不能')),
          t.callback_url ? h('div', { class: 'muted mono' }, '回调 ' + t.callback_url) : null),
        h('button', { class: 'btn sm pri', onclick: () => add(t) }, '添加连接器')))));
  }

  function activityList() {
    const L = S.cx || {};
    activity.innerHTML = '';
    const items = (L.activity || []).slice(0, 30);
    actFold.setCount((L.activity || []).length);
    if (!items.length) { activity.append(h('div', { class: 'muted cx-act-empty' }, '还没有动静。')); return; }
    const KIND = { notify: '通知', ask: '提问', status: '进度', context: '同步', task: '任务', card: '卡片', result: '结果', reply: '回答', message: '转告',
      invoke: '调用', card_action: '按钮', pair: '配对', created: '新建', secret: '密钥' };
    items.forEach((e) => activity.append(h('div', { class: 'cx-ev ' + e.dir },
      h('span', { class: 'cx-ev-t' }, ago(e.at)), h('span', { class: 'cx-ev-d' }, e.dir === 'in' ? '→' : '←'),
      h('b', null, e.name || ''), h('span', { class: 'cx-ev-k' }, KIND[e.kind] || e.kind),
      h('span', { class: 'cx-ev-x' }, e.text || ''), e.delivered ? h('span', { class: 'muted' }, ({ inbox: '只记下', subtitle: '字幕', spoken: '开口', muted: '已静音' })[e.delivered] || e.delivered) : null)));
  }

  /** 一键接入: other AI tools on this Mac get Genie's MCP bridge written into their config (docs/08). */
  function igRow(t, { big } = {}) {
    const [dot, word] = !t.present ? ['idle', '这台 Mac 上没装'] : IG_STATE[t.state] || ['idle', t.state];
    const busy = IG.busy === t.key;
    const btn = (label, cls, fn) => h('button', { class: 'btn sm ' + cls, disabled: busy || !t.present, onclick: fn }, label);
    const acts = !t.present ? [] : t.state === 'on'
      ? [btn('重新接入', 'ghost', () => igAct('integrations.install', t)), btn('断开', 'ghost danger', () => igRemove(t))]
      : [btn(busy ? '接入中…' : '一键接入', 'pri', () => igAct('integrations.install', t))];
    return h('div', { class: 'ig-row' + (big ? ' big' : '') + (t.state === 'on' ? ' on' : '') },
      h('div', { class: 'ig-tx' }, h('div', { class: 'ig-n' }, h('b', null, t.name), h('span', { class: 'ig-st ' + dot }, h('i', { class: 'dot ' + dot }), word)),
        h('div', { class: 'muted ig-d' }, t.state === 'on' ? `${t.what} · ${t.after}` : t.what)),
      h('div', { class: 'ig-a' }, ...acts));
  }
  async function igAct(method, t) {
    IG.busy = t.key; paintIG();
    try {
      const r = await call(method, { key: t.key });
      toast(`${t.name} 接上了 · ${(r.tool && r.tool.after) || t.after}`); Orb.emote('happy');
      await loadConnectors();
    } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
    IG.busy = null; await loadIG(); paint();
  }
  async function igRemove(t) {
    const ok = await call('app.confirm', { title: `断开 ${t.name}？`, message: `从 ${t.name} 的配置里删掉 Genie，它的 token 也作废。之后它找不到 ${name()} 了，随时可以再一键接入。`, ok: '断开', danger: true });
    if (!ok || !ok.ok) return;
    IG.busy = t.key; paintIG();
    try { await call('integrations.remove', { key: t.key }); toast(`已断开 ${t.name}`); Orb.emote('oops'); await loadConnectors(); }
    catch (e) { toast(errText(e), 'bad'); }
    IG.busy = null; await loadIG(); paint();
  }
  async function loadIG() { try { IG.tools = (await call('integrations.list')).tools || []; } catch { IG.tools = IG.tools || []; } }
  function paintIG() {
    const ts = IG.tools || [];
    const cc = ts.find((t) => t.key === 'claude_code');
    ccLink.innerHTML = '';
    if (cc) ccLink.append(h('div', { class: 'card ig-card needs-core' },
      h('div', { class: 'ig-hd' }, h('div', { class: 'ig-dir' }, h('span', null, 'Claude Code'), h('i', null, '→'), h('span', null, name())),
        h('div', { class: 'muted' }, `让 Claude Code 能找到你：干完活告诉你、需要决定时问你、要密钥时请你按指纹，也能读你让 ${name()} 转告它的话。`)),
      igRow(cc, { big: true })));
    aiBox.innerHTML = '';
    ts.filter((t) => t.key !== 'claude_code').forEach((t) => aiBox.append(igRow(t)));
  }

  /** The four tabs: each is its own panel below; the tile says how it stands. */
  function paintStrip() {
    const st = S.core.status || {};
    const f = st.feishu || {}, c = st.claude || {}, cx = st.connectors || {};
    const count = (S.cx && S.cx.connectors || []).length, live = (S.cx && S.cx.connectors || []).filter((x) => x.live || x.online).length;
    const waiting = (cx.pairings || 0) + (cx.asks || 0);
    const [fdot, fword] = FS_STATE[f.state] || ['idle', '还没连'];
    const claudeBusy = c.running || 0;
    const ts = IG.tools || [];
    const ccOn = (ts.find((t) => t.key === 'claude_code') || {}).state === 'on';
    const others = ts.filter((t) => t.key !== 'claude_code' && t.present), othersOn = others.filter((t) => t.state === 'on').length;
    const tile = (key, icon, col, title, sub, dot, extra) => h('div', { class: 'conn-tile' + (cxUI.main === key ? ' on' : ''), onclick: () => show(key) },
      h('div', { class: 'ct-ic' }, px(icon, col, 13)),
      h('div', { class: 'ct-tx' }, h('div', { class: 'ct-n' }, h('span', null, title), dot ? h('i', { class: 'dot ' + dot }) : null), h('div', { class: 'ct-s' }, sub)),
      extra || null);
    strip.innerHTML = '';
    strip.append(
      tile('feishu', 'plane', '#7C8CFF', '飞书', f.configured ? `${f.bot || '机器人'} · ${fword}` : fword, fdot,
        f.state === 'deaf' ? h('span', { class: 'ct-badge warn', title: '收不到你在飞书上发的消息' }, '!') : null),
      tile('claude', 'wrench', '#FFB48A', 'Claude Code', claudeBusy ? `${claudeBusy} 件在做` : ccOn ? '双向连着' : '还没接入', claudeBusy ? 'busy' : ccOn ? 'ok' : 'idle'),
      tile('ai', 'brain', '#C48BFF', '其他 AI', others.length ? `${othersOn}/${others.length} 个已接入` : '一键接入', othersOn ? 'ok' : 'idle'),
      tile('cx', 'plug', '#5EE6C8', '脚本与程序', count ? `${count} 个连接器 · ${live} 在线` : '通知、提问、回传', count ? (live ? 'ok' : 'idle') : 'idle',
        waiting ? h('span', { class: 'ct-badge' }, waiting) : null));
  }

  const guideUrl = () => ((S.cx || {}).url || 'http://127.0.0.1:47830') + '/';
  const panels = {
    feishu: h('div', { class: 'conn-panel' }, fsCard),
    claude: h('div', { class: 'conn-panel' }, ccLink, h('div', { class: 'ig-sub' }, h('span', null, name()), h('i', null, '→'), h('span', null, 'Claude Code'),
      h('span', { class: 'muted' }, '交活给它、读桌面版会话的进展')), ccCard),
    ai: h('div', { class: 'conn-panel' },
      h('div', { class: 'cx-lead' }, `这台 Mac 上的 AI 工具，点一下就能连到 ${esc(name())}：它们会多出 genie_notify、genie_ask、genie_secret 这些工具，用法 ${esc(name())} 已经写进去了，不用你教。`),
      h('div', { class: 'card ig-card needs-core' }, aiBox),
      h('div', { class: 'card ig-card ig-other needs-core' },
        h('div', { class: 'ig-n' }, h('b', null, '别的 AI 或程序')),
        h('div', { class: 'muted ig-d' }, `把这份接入说明发给它（或让它自己打开）：里面写着怎么拿 token、各家客户端怎么配、每个工具什么时候用。它申请配对时你点「允许」就行。`),
        h('div', { class: 'ig-a' }, h('span', { class: 'mono muted' }, guideUrl()), copyBtn(() => guideUrl(), '拷贝地址'),
          h('button', { class: 'btn ghost sm', onclick: () => call('app.openURL', { url: guideUrl() }).catch((e) => toast(errText(e), 'bad')) }, '打开看看')))),
    cx: h('div', { class: 'conn-panel' },
      h('div', { class: 'cx-lead' }, `脚本、CI、定时任务这类程序连到 ${esc(name())}：它们发来的通知和问题会转告你，你的回答会传回给它们。`),
      sec('连接器', newBtn), head, composer, list, tplBox,
      h('div', { class: 'card cx-more-card' }, actFold, moreFold)),
  };
  function show(tab) {
    cxUI.main = tab;
    Object.entries(panels).forEach(([k, el]) => el.classList.toggle('on', k === tab));
    paintStrip();
    Orb.look(strip, 900);
  }

  function paint() {
    paintStrip(); paintIG();
    hubCard(); pendingPairs(); pendingAsks(); composerCard(); templatesCard();
    list.innerHTML = '';
    (S.cx && S.cx.connectors || []).forEach((c) => list.append(connectorCard(c)));
    activityList();
  }
  S.cxPaint = () => { if (S.sheet === 'connectors' && !editing()) paint(); };
  if (!S.cx) loadConnectors().then(paint);
  loadIG().then(paint);
  if (!cxUI.main) cxUI.main = 'feishu';
  show(cxUI.main);
  paint();
  return [
    offlineBanner(),
    pairs, asks,
    strip,
    h('div', { class: 'conn-stage' }, ...Object.values(panels)),
  ];
};


/* ================================================================== Claude Code (docs/09): Genie hands work over, and reads what it did */
const CC_STATE = { starting: ['busy', '开始中'], running: ['busy', '在做'], done: ['ok', '做完了'], failed: ['bad', '没做成'], stopped: ['idle', '已停止'] };
const CC_SESS = { working: ['busy', '正在做'], open: ['ok', '开着'], closed: ['idle', '已关闭'] };
let ccRev = null;
/* 权限: what each choice means for work handed to Claude Code (claude.py permission_args, hub.permit) */
const CC_PERMS = [
  ['plan', '只出方案', '只读代码、出方案，不改任何东西。'],
  ['ask', '每步问我', '改文件直接做；跑命令、上网这类没放行的，每一步先问你：<b>允许</b> · <b>本任务都允许</b> · <b>不允许</b>。'],
  ['acceptEdits', '能改文件', '改文件直接做；没放行的命令直接跳过、不打扰你，做完告诉你还差哪一步。'],
  ['auto', '自动判断', 'Claude Code 自己判断：安全的直接做，有风险的再来问你。'],
  ['bypassPermissions', '全部放行', '什么都不问，直接做。只在你信得过的项目里用。'],
];
const CC_MODELS = [['', '默认'], ['opus', 'Opus'], ['sonnet', 'Sonnet'], ['haiku', 'Haiku']];
const CC_ALLOW_PRESETS = [
  ['看 git', 'Bash(git status), Bash(git diff:*), Bash(git log:*), Bash(git show:*)'],
  ['跑测试', 'Bash(npm test:*), Bash(pytest:*), Bash(go test:*), Bash(cargo test:*)'],
  ['构建', 'Bash(npm run:*), Bash(make:*), Bash(swift build:*)'],
  ['上网查', 'WebFetch, WebSearch'],
];
const CC_DENY_PRESETS = [
  ['推送', 'Bash(git push:*)'],
  ['删除', 'Bash(rm -rf:*)'],
  ['发布', 'Bash(npm publish:*)'],
];
const ccPermMode = () => { const m = val('claude.permission_mode'); return m === 'default' ? 'ask' : (m || 'ask'); };
function ccPermRow() {
  const explain = h('div', { class: 'cc-perm-d' });
  bind(() => {
    const m = CC_PERMS.find((x) => x[0] === ccPermMode()) || CC_PERMS[1];
    explain.innerHTML = m[2];
    explain.classList.toggle('warn', m[0] === 'bypassPermissions');
  });
  return row('权限', '它在后台做事、没人盯着：碰到要确认的步骤怎么办。它自己要问你的选择题，哪种权限下都会变成按钮——光球下面，或者（从飞书交的活、你不在电脑前时）飞书卡片。',
    h('div', { class: 'cc-perm' }, seg(CC_PERMS.map(([v, l]) => [v, l]), ccPermMode, (v) => save({ 'claude.permission_mode': v })), explain),
    { key: 'claude.permission_mode', wide: true });
}
function ccModelRow() {
  const i = watchFocus(h('input', { class: 'inp mono', placeholder: '或填完整的模型名', spellcheck: 'false' }));
  const preset = () => { const v = String(val('claude.model') || ''); return CC_MODELS.some((m) => m[0] === v) ? v : null; };
  bind(() => { if (document.activeElement !== i) i.value = preset() === null ? String(val('claude.model') || '') : ''; });
  i.addEventListener('change', () => { const v = i.value.trim(); if (v && v !== val('claude.model')) save({ 'claude.model': v }); });
  i.addEventListener('keydown', (e) => { if (e.key === 'Enter') i.blur(); });
  return row('模型', '交给它的活用哪个模型。默认就是 Claude Code 自己的设置（你在终端里用 /model 选的那个）。',
    h('div', { class: 'cc-model' }, seg(CC_MODELS, preset, (v) => save({ 'claude.model': v })), i), { key: 'claude.model', wide: true });
}
const ccSplit = (s) => { const out = []; let depth = 0, cur = '';
  for (const ch of String(s || '')) { if (ch === '(') depth++; else if (ch === ')') depth = Math.max(0, depth - 1);
    if (',\n；，'.includes(ch) && depth === 0) { if (cur.trim()) out.push(cur.trim()); cur = ''; } else cur += ch; }
  if (cur.trim()) out.push(cur.trim()); return out; };
function ccToolsRow(key, label, desc, ph, presets) {
  const ta = watchFocus(h('textarea', { class: 'inp mono cc-tools', placeholder: ph, spellcheck: 'false', rows: 2 }));
  const chips = h('div', { class: 'cc-presets' });
  const has = (rules) => { const cur = new Set(ccSplit(val(key))); return ccSplit(rules).every((r) => cur.has(r)); };
  presets.forEach(([l, rules]) => chips.append(h('span', { class: 'cc-pre', title: rules, onclick: () => {
    const cur = ccSplit(val(key)), add = ccSplit(rules);
    const next = has(rules) ? cur.filter((r) => !add.includes(r)) : [...cur, ...add.filter((r) => !cur.includes(r))];
    save({ [key]: next.join(', ') }, has(rules) ? `去掉了「${l}」` : `加上了「${l}」`);
  } }, l)));
  bind(() => {
    if (document.activeElement !== ta) ta.value = ccSplit(val(key)).join(', ');
    [...chips.children].forEach((c, n) => c.classList.toggle('on', has(presets[n][1])));
  });
  ta.addEventListener('change', () => { const v = ccSplit(ta.value).join(', '); if (v !== ccSplit(val(key)).join(', ')) save({ [key]: v }); });
  return row(label, desc, h('div', { class: 'cc-toolbox' }, chips, ta), { key, wide: true });
}
function claudeCard() {
  const card = h('div', { class: 'card cc needs-core' });
  const tasks = h('div', { class: 'cc-tasks' });
  const allBox = h('div', { class: 'cc-tasks' });
  const sessBox = h('div', { class: 'cc-sess' });
  const check = h('span', { class: 'muted cc-check' });
  const allFold = fold('cc-all', '全部任务', allBox);
  const sessFold = fold('cc-sess', '桌面版最近的会话', sessBox);
  const optsFold = fold('cc-opts', '设置', h('div', { class: 'cc-opts' },
    fToggle('claude.read_sessions', '允许读桌面版会话', `${esc(name())} 能读桌面版 Code 会话的标题、进展和最后的结论，回答“那边做到哪了”。读到的内容会交给大脑模型总结。只读，不会改动任何会话。`),
    ccPermRow(),
    ccModelRow(),
    ccToolsRow('claude.allowed_tools', '直接放行', '这些不用问就能做。逗号或换行分开，写法同 Claude Code 的权限规则：<code>Bash(git status)</code> 是一条命令，<code>Bash(npm test:*)</code> 是以它开头的所有命令，<code>WebFetch</code> 是整个工具。', 'Bash(git status), Bash(npm test:*), WebFetch', CC_ALLOW_PRESETS),
    ccToolsRow('claude.disallowed_tools', '一律不许', '这些永远不做，哪种权限都一样，也不会来问你。', 'Bash(git push:*), Bash(rm -rf:*)', CC_DENY_PRESETS),
    fText('claude.default_dir', '默认项目文件夹', '没说在哪个项目里做时用它；留空就用最近在用的那个 Claude Code 会话的项目。', { ph: '~/Documents/playground/openGenie', mono: true }),
    row('能不能用', '实际跑一轮最小的对话，确认它能登录、能回复（几秒，几分钱）。', h('div', { class: 'cc-checkrow' }, check, h('button', { class: 'btn sm', onclick: async (e) => {
      e.target.disabled = true; check.textContent = '试一下…'; check.className = 'muted cc-check';
      try { const r = await call('claude.check'); check.textContent = r.detail; check.className = 'cc-check ' + (r.ok ? 'ok' : 'bad'); Orb.emote(r.ok ? 'nod' : 'shake'); }
      catch (err) { check.textContent = errText(err); check.className = 'cc-check bad'; } finally { e.target.disabled = false; }
    } }, '试一下')))));
  let data = null, timer = 0;
  const load = async () => { try { data = await call('claude.status'); } catch { data = null; } paintTasks(); };
  const taskRow = (t) => {
    const [dot, word] = CC_STATE[t.status] || ['idle', t.status];
    const busy = t.status === 'running' || t.status === 'starting';
    return h('div', { class: 'cc-task' + (busy ? ' busy' : '') },
      h('div', { class: 'cc-t' }, h('i', { class: 'dot ' + dot }), h('b', null, t.title), h('span', { class: 'muted' }, ` · ${t.folder} · ${word}${t.turns > 1 ? ` · ${t.turns} 轮` : ''}`),
        h('span', { class: 'grow' }), busy ? h('button', { class: 'btn ghost sm', onclick: async () => { try { await call('claude.stop', { id: t.id }); load(); toast('停掉了'); } catch (e) { toast(errText(e), 'bad'); } } }, '停止') : null),
      busy && t.waiting ? h('div', { class: 'cc-wait' }, h('i', { class: 'dot warn' }), `等你：${t.waiting}`) : null,
      busy && !t.waiting && t.steps && t.steps.length ? h('div', { class: 'cc-steps mono' }, t.steps.slice(-3).join('  ›  ')) : null,
      !busy && (t.result || t.error) ? h('div', { class: 'cc-res' + (t.error ? ' bad' : '') }, (t.error || t.result).slice(0, 220)) : null);
  };
  function paintTasks() {
    tasks.innerHTML = ''; allBox.innerHTML = ''; sessBox.innerHTML = '';
    if (!data) return;
    if (!data.cli) tasks.append(h('div', { class: 'cc-warn' }, h('i', { class: 'dot bad' }), '这台 Mac 上找不到 Claude Code（claude 命令）。装好后，或在「设置」里填它的路径。'));
    const ts = data.tasks || [];
    const busy = ts.filter((t) => t.status === 'running' || t.status === 'starting');
    if (busy.length) tasks.append(...busy.slice(0, 2).map(taskRow));
    else tasks.append(h('div', { class: 'muted cc-empty' }, ts.length ? '现在没有在跑的活。' : `对 ${name()} 说“让 Claude Code 在 openGenie 里把测试跑一下”，它就会开一个会话去做，做完再告诉你。`));
    ts.forEach((t) => allBox.append(taskRow(t)));
    allFold.style.display = ts.length > busy.length ? '' : 'none';
    allFold.setCount(ts.length);
    const ss = data.sessions || [];
    sessFold.style.display = ss.length ? '' : 'none';
    sessFold.setCount(ss.length);
    ss.slice(0, 8).forEach((x) => { const [dot, word] = CC_SESS[x.state] || ['idle', x.state];
      sessBox.append(h('span', { class: 'cc-chip', title: `${x.folder} · ${word}` }, h('i', { class: 'dot ' + dot }), x.title || x.folder, h('span', { class: 'muted' }, ago(x.last)))); });
    clearTimeout(timer);
    if (busy.length && card.isConnected) timer = setTimeout(load, 2000);
  }
  bind(() => { const rev = ((S.core.status || {}).claude || {}).rev; if (rev !== ccRev) { ccRev = rev; load(); } });
  card.append(
    h('div', { class: 'card-hd' }, h('div', { class: 'ic' }, px('wrench', '#FFB48A', 22)),
      h('div', null, h('div', { class: 't' }, 'Claude Code'), h('div', { class: 's' }, `把写代码、改项目、跑测试这类事交给它，也能读桌面版会话的进展。`)),
      h('div', { class: 'r' }, tg(() => val('claude.enabled'), (v) => save({ 'claude.enabled': v }, v ? '可以交活给 Claude Code 了' : '不再交活给 Claude Code')))),
    tasks,
    h('div', { class: 'cc-folds' }, allFold, optsFold, sessFold));
  load();
  return card;
}

/* ================================================================== 飞书 (docs/10): Genie as a Feishu bot */
const FS_STATE = { online: ['ok', '在线'], deaf: ['bad', '收不到消息'], connecting: ['busy', '正在连接'], retrying: ['busy', '正在重连'], failed: ['bad', '连不上'],
  error: ['bad', '有问题'], idle: ['idle', '没连'], off: ['idle', '已关闭'], unconfigured: ['idle', '还没连'] };
const FS = { data: null, manual: false, form: { app_id: '', app_secret: '', brand: 'feishu' }, qr: {}, busy: false };
let fsRev = null;
const openUrl = (url) => call('app.openURL', { url }).catch((e) => toast(errText(e), 'bad'));
function feishuCard() {
  const card = h('div', { class: 'card fs needs-core' });
  const body = h('div', { class: 'fs-body' });
  const toggle = h('div', { class: 'r' });
  let tick = 0;
  const load = async () => { try { FS.data = await call('feishu.status'); } catch { FS.data = null; } paint(); };
  const act = async (method, params, okText) => {
    try {
      const r = await call(method, params || {});
      if (r && r.ok === false) { toast(r.error || r.detail || '没成功', 'bad'); Orb.emote('shake'); }
      else if (okText) { toast(okText); Orb.emote('nod'); }
      await load();
      return r;
    } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); return null; }
  };
  const logBox = h('div', { class: 'fs-log' });
  const logFold = fold('fs-log', '最近的消息', logBox);
  const optsFold = fold('fs-opts', '选项', h('div', { class: 'fs-opts' },
    settingsRows(),
    h('div', { class: 'fs-foot' }, h('span', { class: 'muted' }, '不再收飞书消息，App Secret 从钥匙串里删掉；机器人本身还在你的飞书里。'),
      h('button', { class: 'btn ghost sm danger', onclick: async () => {
        const ok = await call('app.confirm', { title: '断开飞书机器人？', message: `${name()} 不再收飞书消息，App Secret 从钥匙串里删掉。机器人本身还在你的飞书里，不要了可以在开发者后台删除。` });
        if (ok && ok.ok) act('feishu.unbind', {}, '断开了');
      } }, '断开机器人'))));
  const folds = h('div', { class: 'fs-folds' }, logFold, optsFold);

  async function qr(url) {
    if (!FS.qr[url]) { try { FS.qr[url] = 'data:image/png;base64,' + (await call('app.qr', { text: url })).png; } catch { FS.qr[url] = ''; } }
    return FS.qr[url];
  }
  function intro() {
    return h('div', { class: 'fs-hero' },
      h('div', { class: 'fs-hero-t' }, `在手机上跟 ${name()} 说话`),
      h('div', { class: 'fs-hero-d' }, `连上一个飞书机器人：你在飞书里发消息，${name()} 在这台 Mac 上帮你做事，把结果、截图、文件发回飞书；你不在电脑前时，它要告诉你的事也会发到飞书上。`),
      h('div', { class: 'fs-hero-a' },
        h('button', { class: 'btn pri', onclick: begin }, '扫码创建飞书机器人'),
        h('button', { class: 'btn ghost', onclick: () => { FS.manual = true; paint(); } }, '我已经有机器人，手动填写')),
      h('div', { class: 'muted fs-fine' }, '会用你的飞书账号新建一个只属于你的机器人，不用自己配置权限和事件。App Secret 存在这台 Mac 的钥匙串里。',
        h('br'), '如果企业要求审批，也可以改用手动填写：只要三个基础权限（收私聊、收群 @、以机器人身份发消息），审批范围最小。'));
  }
  async function begin() {
    FS.manual = false;
    const r = await act('feishu.begin');
    if (r && r.ok) Orb.emote('look');
  }
  function registration(rg) {
    const box = h('div', { class: 'fs-reg' });
    const img = h('img', { class: 'fs-qr', alt: '' });
    qr(rg.url).then((src) => { if (src) img.src = src; else img.replaceWith(h('div', { class: 'fs-qr empty' }, '二维码')); });
    const left = h('span', { class: 'muted' });
    const countdown = () => { const s = Math.max(0, (rg.expires_in || 0) - Math.floor((Date.now() - FS.regAt) / 1000)); left.textContent = s ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} 后过期` : ''; };
    if (rg.state === 'waiting') {
      FS.regAt = FS.regAt || Date.now(); countdown(); clearInterval(tick); tick = setInterval(() => { if (!card.isConnected) clearInterval(tick); else countdown(); }, 1000);
      box.append(img, h('div', { class: 'fs-reg-side' },
        h('div', { class: 'fs-reg-t' }, '用飞书扫一扫'),
        h('div', { class: 'fs-reg-d' }, '手机飞书扫码，按提示确认，机器人就建好了，这里会自动连上。', h('br'), '也可以在电脑上确认：'),
        h('div', { class: 'fs-reg-a' }, h('button', { class: 'btn sm', onclick: () => openUrl(rg.url) }, '在浏览器里打开'),
          h('button', { class: 'btn ghost sm', onclick: () => act('feishu.cancel') }, '取消')),
        h('div', { class: 'fs-reg-c' }, h('i', { class: 'spin' }), '等你在飞书里确认…', left, rg.user_code ? h('span', { class: 'mono muted' }, rg.user_code) : null)));
    } else {
      clearInterval(tick); FS.regAt = 0;
      const msg = { done: '创建好了，正在连接…', denied: '在飞书里点了拒绝。', expired: '二维码过期了。', failed: '没创建成功：' + (rg.detail || '') }[rg.state] || rg.detail;
      box.append(h('div', { class: 'fs-reg-side' }, h('div', { class: 'fs-reg-t' }, msg),
        rg.state === 'done' ? null : h('div', { class: 'fs-reg-a' }, h('button', { class: 'btn pri sm', onclick: begin }, '再试一次'),
          h('button', { class: 'btn ghost sm', onclick: () => { FS.manual = true; act('feishu.cancel'); } }, '改为手动填写'))));
    }
    return box;
  }
  function manualForm() {
    const f = FS.form;
    const appId = watchFocus(h('input', { class: 'inp mono', placeholder: 'cli_a1b2c3d4e5f6…', spellcheck: 'false', value: f.app_id }));
    const secret = watchFocus(h('input', { class: 'inp mono', type: 'password', placeholder: 'App Secret', autocomplete: 'off', value: f.app_secret }));
    appId.oninput = () => { f.app_id = appId.value.trim(); };
    secret.oninput = () => { f.app_secret = secret.value.trim(); };
    const brand = seg([['feishu', '飞书'], ['lark', 'Lark（海外）']], () => f.brand, (v) => { f.brand = v; paint(); });
    const go = h('button', { class: 'btn pri sm' }, '连接');
    go.onclick = async () => {
      if (!f.app_id || !f.app_secret) { toast('App ID 和 App Secret 都要填', 'bad'); return; }
      go.disabled = true; go.innerHTML = '<i class="spin"></i>连接中';
      const r = await act('feishu.manual', { ...f }, '连上了');
      go.disabled = false; go.textContent = '连接';
      if (r && r.ok) { f.app_secret = ''; FS.manual = false; paint(); }
    };
    const dev = f.brand === 'lark' ? 'https://open.larksuite.com/app' : 'https://open.feishu.cn/app';
    const link = (t, u) => h('a', { href: '#', onclick: (e) => { e.preventDefault(); openUrl(u); } }, t);
    return h('div', { class: 'fs-manual' },
      row('App ID', '在开发者后台「凭证与基础信息」里。', appId, { wide: true }),
      row('App Secret', '同一页。只存在这台 Mac 的钥匙串里。', secret, { wide: true }),
      row('版本', '', brand),
      h('div', { class: 'fs-steps' },
        h('div', { class: 'fs-sub' }, '还没有机器人？在开发者后台：'),
        h('ol', null,
          h('li', null, '打开 ', link('飞书开放平台', dev), '，创建「企业自建应用」，添加「机器人」能力。'),
          h('li', null, '「权限管理」里开通三个基础权限：收私聊消息、收群里 @ 它的消息、以机器人身份发消息（企业里通常免审）。可选权限（收发图片和文件、正在输入表情回应、读取群信息）先不用开，开了审批可能更大；连上后缺什么这里会提示。'),
          h('li', null, '先在这里点「连接」；再到「事件与回调」把订阅方式设为「使用长连接接收事件」，添加事件「接收消息」（im.message.receive_v1）。'),
          h('li', null, '「版本管理与发布」里创建版本并发布。然后在飞书里给机器人发一句话，回到这里确认是你。'))),
      h('div', { class: 'fs-actions' }, go, h('button', { class: 'btn ghost sm', onclick: () => { FS.manual = false; paint(); } }, '返回')));
  }
  function connected(d) {
    const [dot, word] = FS_STATE[d.state] || ['idle', d.state];
    const out = [];
    out.push(h('div', { class: 'fs-head' },
      d.bot.avatar ? h('img', { class: 'fs-av', src: d.bot.avatar, alt: '' }) : h('div', { class: 'fs-av ph' }, px('plane', '#7C8CFF', 18)),
      h('div', { class: 'fs-who' },
        h('div', { class: 'fs-name' }, d.bot.name || '飞书机器人', h('span', { class: 'fs-state ' + dot }, h('i', { class: 'dot ' + dot }), word)),
        h('div', { class: 'muted fs-meta' }, d.owner.bound ? `只听 ${d.owner.name || '你'} 的` : '还没绑定你', ' · ', h('span', { class: 'mono' }, d.app_id))),
      h('span', { class: 'grow' }),
      h('button', { class: 'btn sm', onclick: () => openUrl(d.links.chat) }, '在飞书里打开')));
    if (d.detail && (d.state === 'error' || d.state === 'failed' || d.state === 'retrying'))
      out.push(h('div', { class: 'cc-warn fs-warn' }, h('i', { class: 'dot ' + (d.state === 'retrying' ? 'busy' : 'bad') }), h('span', null, d.detail),
        h('span', { class: 'grow' }), d.fix ? h('button', { class: 'btn ghost sm', onclick: () => openUrl(d.fix) }, '去修') : null,
        d.state !== 'retrying' ? h('button', { class: 'btn ghost sm', onclick: () => act('feishu.check') }, '重试') : null));
    if (d.no_events) {
      const step = (n, text, btn) => h('li', null, h('span', { class: 'fs-fix-n' }, n), h('span', { class: 'fs-fix-t' }, ...[].concat(text)), btn || null);
      out.push(h('div', { class: 'fs-fix' },
        h('div', { class: 'fs-fix-hd' }, h('i', { class: 'dot bad' }), h('b', null, '你在飞书上发的消息，飞书还没推给 ' + name()),
          h('div', { class: 'muted' }, '这个机器人能发消息，但没订阅「接收消息」事件。在开发者后台点三下就好，Genie 已经连着，订阅方式可以直接保存：')),
        h('ol', null,
          step('1', ['打开「事件与回调」，订阅方式选 ', h('b', null, '使用长连接接收事件'), '，保存'],
            h('button', { class: 'btn sm', onclick: () => openUrl(d.links.events) }, '打开')),
          step('2', ['点「添加事件」，搜 ', h('b', null, '接收消息'), '（', h('span', { class: 'mono' }, d.event || 'im.message.receive_v1'), '），添加'],
            h('button', { class: 'btn ghost sm', onclick: () => navigator.clipboard.writeText(d.event || 'im.message.receive_v1').then(() => toast('已拷贝事件名')) }, '拷贝事件名')),
          step('3', '「版本管理与发布」里创建一个版本并发布', h('button', { class: 'btn sm', onclick: () => openUrl(d.links.version) }, '打开'))),
        h('div', { class: 'fs-fix-ft muted' }, h('i', { class: 'spin' }), '发布后这里会自动变绿，', name(), ' 也会在飞书上跟你说一声。',
          h('span', { class: 'grow' }), h('button', { class: 'btn ghost sm', onclick: () => act('feishu.check') }, '我配好了，检查一下'))));
    }
    if (d.missing && d.missing.length)
      out.push(h('div', { class: 'cc-warn fs-warn' }, h('i', { class: 'dot bad' }), h('span', null, '机器人缺权限：' + d.missing.map((m) => m.what).join('、')),
        h('span', { class: 'grow' }), h('button', { class: 'btn ghost sm', onclick: () => openUrl(d.links.scopes) }, '一键去开通')));
    if (d.optional && d.optional.length)
      out.push(h('div', { class: 'muted fs-fine' }, '可选权限没开：' + d.optional.map((m) => m.what).join('、') + '（只影响发图片文件、正在输入提示和群列表，文字消息不受影响）',
        d.links.scopes_optional ? h('a', { href: '#', onclick: (e) => { e.preventDefault(); openUrl(d.links.scopes_optional); } }, ' 去开通') : null));
    if (!d.owner.bound) {
      out.push(h('div', { class: 'fs-pair' + (d.pending.length ? ' on' : '') },
        d.pending.length ? h('div', { class: 'fs-sub' }, '有人在飞书上找机器人：确认是你，就绑定给你') :
          h('div', { class: 'muted' }, '在飞书里给机器人发一句话（', h('a', { href: '#', onclick: (e) => { e.preventDefault(); openUrl(d.links.chat); } }, '打开聊天'),
            '），这里会出现确认。只有绑定的人能在飞书上指挥 ', name(), '。'),
        ...d.pending.map((p) => h('div', { class: 'fs-req' }, h('b', null, p.name || '一位飞书用户'), h('span', { class: 'muted' }, `「${p.text || ''}」 · ${ago(p.at)}`),
          h('span', { class: 'grow' }), h('button', { class: 'btn pri sm', onclick: () => act('feishu.bind', { open_id: p.open_id }, '绑定好了') }, '是我，绑定'),
          h('button', { class: 'btn ghost sm', onclick: () => act('feishu.dismiss', { open_id: p.open_id }) }, '不是我')))));
    }
    const check = h('span', { class: 'muted cc-check' });
    out.push(h('div', { class: 'fs-actions' },
      h('button', { class: 'btn sm', disabled: !d.owner.bound || d.state !== 'online', onclick: async (e) => {
        e.target.disabled = true; const r = await act('feishu.test', {}); if (r && r.ok) { check.textContent = '发出去了，看看飞书'; check.className = 'cc-check ok'; Orb.emote('happy'); } e.target.disabled = false; } }, '发一条试试'),
      h('button', { class: 'btn ghost sm', onclick: async () => { check.textContent = '检查中…'; check.className = 'muted cc-check';
        const r = await call('feishu.check').catch((e) => ({ ok: false, detail: errText(e) }));
        check.textContent = r.detail; check.className = 'cc-check ' + (r.ok ? 'ok' : 'bad'); Orb.emote(r.ok ? 'nod' : 'shake'); load(); } }, '检查'),
      h('button', { class: 'btn ghost sm', onclick: () => openUrl(d.links.console) }, '开发者后台'),
      check));
    return out;
  }
  function settingsRows() {
    return h('div', { class: 'fs-opts' },
      fSeg('feishu.remote', '在飞书上能让它做什么', '你在飞书上发的话，它能在这台 Mac 上做到哪一步。有后果的事（发消息、删文件…）照样先在飞书上问你。',
        [['full', '能看能动'], ['look', '只能看'], ['chat', '只聊天']]),
      fSeg('feishu.others', '别人发给机器人的消息', '群里别人 @ 它、或者别人私聊它时：转告你；或者替你礼貌地回一句（这时它不能用任何工具，也不会透露你的任何信息）；或者不理。',
        [['relay', '转告我'], ['answer', '替我回答'], ['ignore', '不理']]),
      fSeg('feishu.relay', '要告诉你的事也发到飞书', `Claude Code 做完了、连接器的通知……${esc(name())} 本来会在电脑上说的话。`,
        [['away', '不在电脑前时'], ['always', '总是'], ['off', '不发']]),
      fNum('feishu.away_minutes', '多久没动电脑算不在', '锁屏也算。', { min: 1, max: 240, unit: '分钟' }));
  }
  function logList(d) {
    return (d.log || []).map((x) => h('div', { class: 'fs-msg ' + x.dir }, h('span', { class: 'muted fs-t' }, ago(x.at)), h('span', { class: 'fs-d' }, x.dir === 'in' ? '→' : '←'),
      h('b', null, x.dir === 'in' ? (x.who === '主人' ? (d.owner.name || '你') : x.who) : name()), x.chat_name && x.chat_name !== '和你的私聊' ? h('span', { class: 'muted' }, x.chat_name) : null,
      h('span', { class: 'fs-x' }, x.text)));
  }
  function paint() {
    if (editing() && card.contains(document.activeElement)) return;
    const d = FS.data;
    body.innerHTML = '';
    toggle.innerHTML = '';
    if (!d) { body.append(h('div', { class: 'muted fs-empty' }, '读不到飞书的状态。')); return; }
    if (d.configured) toggle.append(tg(() => val('feishu.enabled'), (v) => save({ 'feishu.enabled': v }, v ? '飞书机器人开了' : '飞书机器人关了，不再收消息')));
    const rg = d.registration;
    const inReg = rg && rg.state !== 'cancelled' && !(rg.state === 'done' && d.configured);
    const wide = !d.configured || inReg || FS.manual;
    card.classList.toggle('span2', wide);
    if (card.parentElement) card.parentElement.classList.toggle('span-all', wide);
    if (inReg) body.append(registration(rg));
    else if (FS.manual) body.append(manualForm());
    else if (!d.configured) body.append(intro());
    else {
      body.append(...connected(d));
      const n = (d.log || []).length;
      logBox.innerHTML = '';
      logBox.append(...logList(d));
      logFold.setCount(n);
      logFold.style.display = n ? '' : 'none';
      body.append(folds);
    }
  }
  bind(() => { const rev = ((S.core.status || {}).feishu || {}).rev; if (rev !== fsRev) { fsRev = rev; load(); } });
  card.append(
    h('div', { class: 'card-hd' }, h('div', { class: 'ic' }, px('plane', '#7C8CFF', 22)),
      h('div', null, h('div', { class: 't' }, '飞书机器人'), h('div', { class: 's' }, `在飞书上跟 ${esc(name())} 说话、收它发来的消息。`)), toggle),
    body);
  load();
  return card;
}

/* ================================================================== 信息库 (docs/07): notes, screenshots, images, files */
const LIB = { kind: 'all', q: '', hits: null, adding: false };
const LIB_KIND = { text: '笔记', image: '图片', file: '文件', secret: '密钥' };
/* 密钥库: values live in the Keychain; showing or copying one asks for Touch ID (or the Mac's password) every time. */
const VAULT = { shown: {}, method: null };
async function vaultReveal(it, row) {
  try {
    const r = await call('app.vaultReveal', { id: it.id, title: it.title });
    VAULT.shown[it.id] = r.value; Orb.emote('nod');
    if (S.libPaint) S.libPaint();
    setTimeout(() => { delete VAULT.shown[it.id]; if (S.libPaint) S.libPaint(); }, 15000);   // hides itself again
  } catch (e) { toast(e && e.code === 'denied' ? '没有通过验证' : errText(e), 'bad'); Orb.emote('shake'); }
}
async function vaultCopy(it) {
  try { await call('app.vaultCopy', { id: it.id, title: it.title }); toast('已拷贝，30 秒后自动清掉'); Orb.emote('nod'); }
  catch (e) { toast(e && e.code === 'denied' ? '没有通过验证' : errText(e), 'bad'); Orb.emote('shake'); }
}
function vaultComposer(onDone, editing) {
  const box = h('div', { class: 'lib-compose on vault-compose' });
  const n = watchFocus(h('input', { class: 'inp', placeholder: '名字，比如「OpenAI API Key」', spellcheck: 'false', maxlength: 80, value: editing ? editing.title : '' }));
  const acct = watchFocus(h('input', { class: 'inp', placeholder: '账号或服务（可选）', spellcheck: 'false', maxlength: 120, value: editing ? (editing.account || '') : '' }));
  const v = watchFocus(h('input', { class: 'inp mono', type: 'password', placeholder: editing ? '新的值（会替换旧的）' : '密码 / API Key / token', spellcheck: 'false', autocomplete: 'off' }));
  const note = watchFocus(h('input', { class: 'inp', placeholder: '备注（可选）', spellcheck: 'false', maxlength: 200 }));
  const eye = h('button', { class: 'btn ghost sm', onclick: () => { v.type = v.type === 'password' ? 'text' : 'password'; eye.textContent = v.type === 'password' ? '显示' : '隐藏'; } }, '显示');
  const go = async () => {
    if (!editing && !n.value.trim()) { n.focus(); return; }
    if (!v.value) { v.focus(); return; }
    try {
      if (editing) await call('vault.set', { id: editing.id, value: v.value });
      else await call('vault.add', { name: n.value, value: v.value, account: acct.value, note: note.value });
      v.value = '';
      await loadLibrary(); toast(editing ? '换好了' : '存进钥匙串了'); Orb.emote('gulp'); onDone();
    } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
  };
  [n, acct, v, note].forEach((x) => x.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); if (e.key === 'Escape') onDone(); }));
  box.append(editing ? h('div', { class: 'muted' }, `换「${editing.title}」的值`) : n, editing ? null : acct, h('div', { class: 'vault-v' }, v, eye), editing ? null : note,
    h('div', { class: 'acts' }, h('span', { class: 'muted' }, '值只存在这台 Mac 的钥匙串里，不会写进任何文件。'), h('span', { class: 'grow' }),
      h('button', { class: 'btn ghost sm', onclick: onDone }, '取消'), h('button', { class: 'btn pri sm', onclick: go }, editing ? '换掉' : '存进去')));
  setTimeout(() => (editing ? v : n).focus(), 30);
  return box;
}
function vaultRow(it, repaint) {
  const shown = VAULT.shown[it.id];
  const row = h('div', { class: 'vault-row' + (shown != null ? ' open' : '') });
  const val = shown != null ? h('span', { class: 'vault-val mono' }, shown) : h('span', { class: 'vault-val mono locked' }, '••••••••••••', it.hint ? h('span', { class: 'muted' }, ` ${it.hint}`) : null);
  row.append(
    h('div', { class: 'vault-ic' }, h('i')),
    h('div', { class: 'vault-main' },
      h('div', { class: 'vault-t' }, h('b', null, it.title), it.account ? h('span', { class: 'muted' }, ` · ${it.account}`) : null),
      val,
      it.note ? h('div', { class: 'muted vault-note' }, it.note) : null,
      h('div', { class: 'vault-ft muted' }, it.source === 'genie' ? `${name()} 存的` : '你存的', ' · ', ago(it.created), it.used ? ` · 上次使用 ${ago(it.used)}` : '')),
    h('div', { class: 'vault-acts' },
      shown != null ? h('button', { class: 'btn ghost sm', onclick: () => { delete VAULT.shown[it.id]; repaint(); } }, '藏起来')
        : h('button', { class: 'btn sm', title: '要验证指纹', onclick: () => vaultReveal(it, row) }, '显示'),
      h('button', { class: 'btn ghost sm', title: '要验证指纹，30 秒后清掉', onclick: () => vaultCopy(it) }, '拷贝'),
      h('button', { class: 'btn ghost sm', onclick: () => { VAULT.editing = it.id; repaint(); } }, '换值'),
      h('button', { class: 'btn ghost sm danger', onclick: async () => {
        const r = await call('app.confirm', { title: `删掉「${it.title}」？`, message: '会从钥匙串里删掉，不能撤销。', ok: '删除', danger: true });
        if (!r.ok) return;
        try { await call('vault.delete', { id: it.id }); await loadLibrary(); repaint(); toast('删掉了'); Orb.emote('oops'); } catch (e) { toast(errText(e), 'bad'); }
      } }, '删除')));
  if (VAULT.editing === it.id) row.append(vaultComposer(() => { VAULT.editing = null; repaint(); }, it));
  return row;
}
const thumbCache = new Map();
function libThumb(it, cls) {
  const box = h('div', { class: cls });
  const put = (src) => { box.style.backgroundImage = `url("${src}")`; box.classList.add('has'); };
  if (thumbCache.has(it.id)) put(thumbCache.get(it.id));
  else if (it.thumb) call('library.thumb', { id: it.id }).then((r) => { if (r && r.data) { const u = `data:${r.mime || 'image/jpeg'};base64,${r.data}`; thumbCache.set(it.id, u); put(u); } }).catch(() => {});
  return box;
}
function fileExt(it) { const n = it.name || ''; return n.includes('.') ? n.split('.').pop().slice(0, 4).toUpperCase() : 'FILE'; }
async function libAddPaths(paths) {
  if (!paths || !paths.length) return;
  Orb.busy(true);
  let ok = 0;
  for (const path of paths) {
    try { await call('library.add', { path }); ok++; } catch (e) { toast(errText(e), 'bad'); }
  }
  Orb.busy(false);
  if (ok) { await loadLibrary(); if (S.libPaint) S.libPaint(); toast(ok > 1 ? `放进去了 ${ok} 个` : '放进去了'); Orb.emote('gulp'); }
}
async function libAddData(blob, filename) {
  const buf = new Uint8Array(await blob.arrayBuffer());
  let bin = ''; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
  Orb.busy(true);
  try { await call('library.add', { data: btoa(bin), name: filename }); await loadLibrary(); if (S.libPaint) S.libPaint(); toast('放进去了'); Orb.emote('gulp'); }
  catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); } finally { Orb.busy(false); }
}
async function libAddText(text, title) {
  try { await call('library.add', { text, title }); await loadLibrary(); if (S.libPaint) S.libPaint(); toast('存好了'); Orb.emote('gulp'); return true; }
  catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); return false; }
}
async function libOpen(it) {
  const dr = $('#drawer'), veil = $('#veil');
  dr.innerHTML = '';
  dr.classList.add('lib-drawer');
  S.onDrawerClose = () => dr.classList.remove('lib-drawer');
  let full = it;
  try { full = (await call('library.get', { id: it.id })).item; } catch { /* keep the list copy */ }
  const title = watchFocus(h('input', { class: 'inp lib-title-in', value: full.title || '', maxlength: 80, spellcheck: 'false' }));
  const tags = watchFocus(h('input', { class: 'inp', value: (full.tags || []).join('，'), placeholder: '标签，用逗号隔开', spellcheck: 'false' }));
  const note = watchFocus(h('textarea', { class: 'inp lib-note', rows: 2, placeholder: '备注（可选）', spellcheck: 'false' }));
  note.value = full.note || '';
  const body = watchFocus(h('textarea', { class: 'inp lib-content', spellcheck: 'false', readonly: full.kind !== 'text' ? 'readonly' : null }));
  body.value = full.text || '';
  const saveB = h('button', { class: 'btn pri sm', onclick: async () => {
    const patch = { id: full.id, title: title.value, tags: tags.value, note: note.value };
    if (full.kind === 'text') patch.text = body.value;
    try { await call('library.update', patch); await loadLibrary(); if (S.libPaint) S.libPaint(); toast('改好了'); Orb.emote('nod'); closeDrawer(); }
    catch (e) { toast(errText(e), 'bad'); }
  } }, '保存');
  const del = h('button', { class: 'btn ghost sm danger', onclick: async () => {
    const r = await call('app.confirm', { title: `从信息库删掉「${full.title}」？`, message: full.path ? '拷进信息库的副本会删掉，你原来的文件不受影响。' : '这条笔记会删掉，不能撤销。', ok: '删除', danger: true });
    if (!r.ok) return;
    try { await call('library.delete', { id: full.id }); await loadLibrary(); if (S.libPaint) S.libPaint(); toast('删掉了'); Orb.emote('oops'); closeDrawer(); } catch (e) { toast(errText(e), 'bad'); }
  } }, '删除');
  const meta = [LIB_KIND[full.kind], full.source === 'genie' ? `${name()} 存的` : '你存的', ago(full.created)];
  if (full.width) meta.push(`${full.width}×${full.height}`);
  if (full.pages) meta.push(`${full.pages} 页`);
  if (full.size) meta.push(fmtSize(full.size));
  const preview = full.kind === 'image' ? libThumb(full, 'lib-big') : full.path ? h('div', { class: 'lib-big file' }, h('b', null, fileExt(full)), h('span', null, full.name)) : null;
  dr.append(
    h('div', { class: 'dh' }, h('div', { class: 'grow' }, title, h('div', { class: 's' }, meta.filter(Boolean).join(' · '))),
      full.path ? h('button', { class: 'btn sm', onclick: () => call('app.revealPath', { path: full.path, open: true }) }, '打开') : null,
      full.path ? h('button', { class: 'btn ghost sm', onclick: () => call('app.revealPath', { path: full.path }) }, '在访达中显示') : null,
      h('button', { class: 'btn ghost sm', onclick: closeDrawer }, '关闭')),
    h('div', { class: 'lib-detail' }, preview,
      h('div', { class: 'lib-fields' }, tags, note),
      h('div', { class: 'lib-sub' }, full.kind === 'text' ? '内容' : full.text ? `识别出的文字 · ${full.text.length} 字（搜索靠它）` : '没有识别出文字'),
      (full.kind === 'text' || full.text) ? body : null),
    h('div', { class: 'lib-foot' }, del, h('span', { class: 'grow' }), h('span', { class: 'kbd' }, `编号 ${full.id}`), saveB));
  dr.classList.add('on'); veil.classList.add('on');
}
SHEET.library = () => {
  const grid = h('div', { class: 'lib-grid needs-core' });
  const search = watchFocus(h('input', { class: 'inp search', placeholder: '搜标题、标签和里面的字（图片和 PDF 里的也算）', spellcheck: 'false', value: LIB.q }));
  const kinds = seg([['all', '全部'], ['text', '笔记'], ['image', '图片'], ['file', '文件'], ['secret', '密钥']], () => LIB.kind, (v) => { LIB.kind = v; LIB.adding = false; VAULT.adding = false; paint(); refreshBinds(); });
  const composer = h('div', { class: 'lib-compose' });
  const count = h('span', { class: 'lib-count' });
  let timer = 0;
  search.addEventListener('input', () => {
    LIB.q = search.value; clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!LIB.q.trim()) { LIB.hits = null; paint(); return; }
      try { LIB.hits = (await call('library.search', { query: LIB.q, kind: LIB.kind === 'all' ? '' : LIB.kind })).items || []; } catch { LIB.hits = []; }
      paint();
    }, 180);
  });
  const openComposer = (on) => {
    LIB.adding = on; composer.innerHTML = '';
    composer.classList.toggle('on', on);
    if (!on) return;
    const t = watchFocus(h('input', { class: 'inp', placeholder: '标题（可以不写）', spellcheck: 'false', maxlength: 80 }));
    const b = watchFocus(h('textarea', { class: 'inp', rows: 4, placeholder: '要存的文字：地址、账号说明、会议纪要、一段摘录……', spellcheck: 'false' }));
    const go = async () => { if (!b.value.trim()) { b.focus(); return; } if (await libAddText(b.value, t.value)) openComposer(false); };
    b.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.metaKey) go(); if (e.key === 'Escape') openComposer(false); });
    composer.append(t, b, h('div', { class: 'acts' }, h('span', { class: 'muted' }, '⌘↩ 保存'), h('span', { class: 'grow' }),
      h('button', { class: 'btn ghost sm', onclick: () => openComposer(false) }, '取消'), h('button', { class: 'btn pri sm', onclick: go }, '存进去')));
    setTimeout(() => b.focus(), 30);
  };
  const tools = h('div', { class: 'lib-adds' },
    h('button', { class: 'btn', onclick: () => openComposer(!LIB.adding) }, px('plus', '#5EE6C8', 10), '写一条'),
    h('button', { class: 'btn', onclick: async () => { const r = await call('app.pickFile', { kind: 'any' }); libAddPaths((r && (r.paths || (r.path ? [r.path] : []))) || []); } }, '文件和图片…'),
    h('button', { class: 'btn', onclick: async () => { const r = await call('app.captureRegion'); if (r && r.path) libAddPaths([r.path]); } }, '截一张图'));
  function card(it) {
    const kind = it.kind;
    const head = kind === 'image' ? libThumb(it, 'lib-thumb') : kind === 'file' ? (it.thumb ? libThumb(it, 'lib-thumb doc') : h('div', { class: 'lib-thumb file' }, h('b', null, fileExt(it)))) : null;
    const text = it.snippet || it.text || '';
    return h('div', { class: `lib-card ${kind}`, onclick: () => libOpen(it) },
      head,
      h('div', { class: 'lib-body' },
        h('div', { class: 'lib-t' }, it.title || it.name || '（无标题）'),
        text ? h('div', { class: 'lib-x' + (kind === 'text' ? ' note' : '') }, text) : null,
        (it.tags || []).length ? h('div', { class: 'lib-tags' }, ...it.tags.map((t) => h('span', null, '#' + t))) : null,
        h('div', { class: 'lib-ft' }, h('span', { class: 'who' + (it.source === 'genie' ? ' genie' : '') }, h('i'), it.source === 'genie' ? `${name()} 存的` : '你存的'),
          h('span', null, '· ' + LIB_KIND[kind]), h('span', null, '· ' + ago(it.created)))));
  }
  const vaultBox = h('div', { class: 'vault needs-core' });
  const bar = h('div', { class: 'lib-bar needs-core' }, tools, h('span', { class: 'grow' }), h('span', { class: 'muted' }, '也可以 ⌘V 粘贴'));
  function paintVault(list) {
    vaultBox.innerHTML = '';
    const how = VAULT.method === null ? '' : VAULT.method ? `用 ${VAULT.method} 验证` : '这台 Mac 没有可用的验证方式';
    vaultBox.append(h('div', { class: 'vault-hd' }, h('div', { class: 'vault-lock' }, h('i')),
      h('div', null, h('b', null, '密钥库'), h('div', { class: 'muted' }, `密码、API Key、token。值存在 macOS 钥匙串里；你或 ${name()} 每次要看、要用，都会先${VAULT.method ? `用 ${VAULT.method} ` : ''}确认一次。${how && !VAULT.method ? how : ''}`)),
      h('span', { class: 'grow' }), h('button', { class: 'btn pri sm', onclick: () => { VAULT.adding = !VAULT.adding; paint(); } }, VAULT.adding ? '收起' : '＋ 存一条')));
    if (VAULT.adding) vaultBox.append(vaultComposer(() => { VAULT.adding = false; paint(); }));
    if (!list.length && !VAULT.adding) vaultBox.append(h('div', { class: 'empty' }, h('div', { class: 't' }, LIB.hits ? '没找到' : '还没有密钥'),
      h('div', null, LIB.hits ? '换个名字试试。' : `把常用的 API Key、密码存进来。之后跟 ${name()} 说"把 OpenAI 的 key 填到这里"，它会先让你按一下指纹，再替你粘贴，key 不会经过任何模型。`)));
    list.forEach((it) => vaultBox.append(vaultRow(it, paint)));
  }
  function paint() {
    const all = S.lib || [];
    const list = (LIB.hits || all).filter((it) => LIB.kind === 'all' ? it.kind !== 'secret' : it.kind === LIB.kind);
    grid.innerHTML = '';
    const vault = LIB.kind === 'secret';
    grid.style.display = vault ? 'none' : '';
    vaultBox.style.display = vault ? '' : 'none';
    tools.style.display = vault ? 'none' : '';
    bar.style.display = vault ? 'none' : '';
    if (vault) { count.textContent = `${list.length} 条`; paintVault(list); return; }
    count.textContent = LIB.hits ? `找到 ${list.length} 条` : `${all.length} 条`;
    if (!list.length) {
      grid.append(h('div', { class: 'empty' }, h('div', { class: 't' }, LIB.hits ? '没找到' : '信息库还是空的'),
        h('div', null, LIB.hits ? '换个说法试试，或者看看是不是在别的类型里。' : `存点东西进来：一段文字、一张截图、一份合同或发票。之后跟 ${name()} 说"我存的那张发票"，它就能翻出来。也可以直接 ⌘V 粘贴图片或文字。`)));
      return;
    }
    list.forEach((it) => grid.append(card(it)));
  }
  S.libPaint = paint;
  if (VAULT.method === null) call('vault.info').then((r) => { VAULT.method = r.method || ''; if (LIB.kind === 'secret') paint(); }).catch(() => {});
  paint();
  const onPaste = async (e) => {
    if (S.sheet !== 'library' || editing()) return;
    if (LIB.kind === 'secret') { e.preventDefault(); return; }   // never turn a pasted password into a plain note
    const items = [...(e.clipboardData || {}).items || []];
    const img = items.find((x) => x.type.startsWith('image/'));
    if (img) { e.preventDefault(); const f = img.getAsFile(); if (f) libAddData(f, `粘贴的图片 ${new Date().toLocaleString('zh-CN', { hour12: false }).replace(/[/:]/g, '-')}.png`); return; }
    const text = (e.clipboardData && e.clipboardData.getData('text/plain')) || '';
    if (text.trim()) { e.preventDefault(); libAddText(text, ''); }
  };
  document.removeEventListener('paste', S.libPasteHandler || (() => {}));
  S.libPasteHandler = onPaste;
  document.addEventListener('paste', onPaste);
  return [
    offlineBanner(),
    lead(`存在这里的东西，${esc(name())} 对话时都能翻出来：你说"我存的那张发票""上次那份合同写了什么"，它会先来这里找，图片和 PDF 里的字也认得。你让它"截个图存起来""把这段存一下"，也会放到这里。`),
    h('div', { class: 'lib-top needs-core' }, search, kinds, count),
    bar,
    composer,
    grid,
    vaultBox,
    sec('设置'),
    h('div', { class: 'card needs-core' },
      fToggle('library.enabled', '使用信息库', `关掉后 ${esc(name())} 查不到、也存不进信息库（里面的东西还在）。`),
      fToggle('library.genie_saves', `允许 ${esc(name())} 自己存和整理`, '你让它存一下、截个图存起来，它会直接放进来，也能改标题、删掉。关掉后只有你能往里放。'),
      fToggle('vault.enabled', `让 ${esc(name())} 用密钥库`, `打开后 ${esc(name())} 能看到密钥的名字，用的时候每次都会先让你按指纹；它能直接把值粘贴到输入框，不经过任何模型。关掉后它完全碰不到密钥库。`)),
  ];
};

/* ================================================================== data + events */
async function loadMemory() { try { S.memory = (await call('memory.list')).items || []; } catch { /* offline */ } }
async function loadLibrary() { try { const r = await call('library.list'); S.lib = r.items || []; } catch { /* offline */ } }
async function loadToolbox() {
  await Promise.allSettled([
    call('tools.list').then((r) => { S.tools = r; }),
    call('skills.list').then((r) => { S.skills = r.skills || []; }),
  ]);
}
async function loadAll() {
  await Promise.allSettled([
    loadCfg(),
    call('prompts.list').then((r) => { S.prompts = r.prompts || []; }),
    loadMemory(),
    loadToolbox(),
    loadVoices(),
    loadConnectors(),
    loadLibrary(),
  ]);
  S.loaded = true;
}
function applyTheme() {
  const p = (S.app || {}).palette;
  if (!p) return;
  const r = document.documentElement.style;
  for (const k of ['ion', 'tide', 'orchid', 'ember']) if (p[k]) r.setProperty('--' + k, p[k]);
  Orb.setPalette(p);
}
function onApp() { applyTheme(); refreshBinds(); renderChrome(); }
let lastConnected = null, greeted = false;
async function onCore(d) {
  S.core = { connected: !!d.connected, status: d.status || {} };
  const came = S.core.connected && lastConnected !== true;
  const went = !S.core.connected && lastConnected === true;
  lastConnected = S.core.connected;
  renderChrome();
  if (came) {
    await loadAll();
    refreshBinds(); renderChrome();
    if (cycleMemories.now) cycleMemories.now();
    memSig = JSON.stringify((S.memory || []).map((m) => [m.id, m.text]));
    if (!greeted) {
      greeted = true; Orb.emote('hello');
      const u = (S.app || {}).update || {};
      say(u.latest && (u.state === 'available' || u.state === 'ready') && !u.skipped ? `我有新版本了：${u.latest.version}。` : sampleLine());
    } else Orb.emote('surprise');
    if (S.sheet && !editing()) openSheet(S.sheet, { force: true });
  } else {
    refreshBinds();
    if (went) Orb.emote('oops');
    if (S.core.connected && S.loaded) { syncMemories(); syncConnectors(); syncToolbox(); syncSettings(); syncLibrary(); syncPlugins(); }
  }
}
/** A connector connected, asked something or sent a message: refresh the 连接 panel in place (keeps what's expanded). */
let cxRev = null;
async function syncConnectors() {
  const c = (S.core.status || {}).connectors || {};
  if (c.rev === cxRev) return;
  const firstSeen = cxRev === null;
  const wasPending = S.cx ? (S.cx.pairings || []).length + (S.cx.asks || []).length : 0;
  cxRev = c.rev;
  await loadConnectors();
  const pending = S.cx ? (S.cx.pairings || []).length + (S.cx.asks || []).length : 0;
  if (!firstSeen && pending > wasPending) Orb.emote('surprise');
  refreshBinds();
  if (S.cxPaint) S.cxPaint();
}
/** Genie may have remembered, corrected or forgotten something by voice: keep the page in step, and react. */
let memSig = null;
async function syncMemories() {
  const before = S.memory ? S.memory.length : null;
  await loadMemory();
  const sig = JSON.stringify((S.memory || []).map((m) => [m.id, m.text]));
  if (memSig !== null && sig !== memSig) {
    const n = (S.memory || []).length;
    Orb.emote(before !== null && n > before ? 'gulp' : before !== null && n < before ? 'oops' : 'nod');
    Field.pulse(L.memory, 5);
    if (cycleMemories.now) cycleMemories.now();
    refreshBinds();
    if (S.sheet === 'memory' && !editing()) openSheet('memory', { force: true });
  }
  memSig = sig;
}


/** Genie may have created, changed or removed a tool or skill (tool_* / skill_*): reload, and repaint if it's open. */
let toolboxRev = null;
async function syncToolbox() {
  const rev = (S.core.status.toolbox || {}).rev;
  if (rev == null || rev === toolboxRev) return;
  const first = toolboxRev === null;
  toolboxRev = rev;
  if (first) return;
  await loadToolbox();
  if (S.sheet === 'tools' && !editing() && !(S.dirty && S.dirty())) openSheet('tools', { force: true });
  refreshBinds();
}

/** Genie changed a setting in conversation (voice_set, rule_*): reload the values so every control shows them. */
let settingsRev = null;
async function syncSettings() {
  const rev = S.core.status.settings_rev;
  if (rev == null || rev === settingsRev) return;
  const first = settingsRev === null;
  settingsRev = rev;
  if (first) return;
  await Promise.allSettled([loadCfg(), loadVoices()]);
  Orb.emote('nod');
  refreshBinds();
  if (S.sheet && !editing() && !(S.dirty && S.dirty()) && S.sheet !== 'library') openSheet(S.sheet, { force: true });
}
/** Something went into or out of the library (by voice, a tool, or this page): keep the sheet in step. */
let libRev = null;
async function syncLibrary() {
  const rev = (S.core.status.library || {}).rev;
  if (rev == null || rev === libRev) return;
  const first = libRev === null;
  libRev = rev;
  if (first) return;
  await loadLibrary();
  refreshBinds();
  if (S.libPaint) S.libPaint();
}

/* ================================================================== 插件 (docs/11 · 设置 › 插件)
   Plugins add tools, skills, voice commands, prompt pieces and settings, packed in one folder (genie-plugin.json).
   Install = choose a folder / .genieplugin → read the approval sheet (what it may do, in plain words; what it adds;
   its content hash) → 允许. Nothing is written before that. Each plugin: on / off, its settings, README, what it adds,
   its log, uninstall (keeping or deleting its data). The list follows `plugins.rev` in core.status. */
const PL = { list: [], open: null, detail: {}, review: null, path: '', busy: false, err: null, paint: null, devPath: '', devErr: null, devBusy: false };
const PL_STATE = { enabled: ['ok', '启用'], disabled: ['idle', '停用'], error: ['bad', '出错了'], update_pending: ['warn', '有更新等你批准'] };
const PL_SRC = { builtin: '内置', installed: '已安装', dev: '开发' };
const PL_TARGET = { persona: '人设', brain_system: '大脑', front_task: '语音前台' };
async function loadPlugins() {
  try { const r = await call('plugins.list'); PL.list = r.plugins || []; PL.safe = r.safe_mode || null; } catch (e) { PL.list = []; }
}
/* 安全模式 (docs/11 §7.6): every third-party plugin off at once, built-ins carry on; each plugin keeps its own switch,
   so turning it off brings back exactly the ones that were on. GENIE_SAFE_MODE=1 forces it on (shown, not switchable). */
function plSafeCard() {
  const sm = PL.safe || { on: false, env: false, setting: false };
  const set = async (v) => {
    try { const r = await call('plugins.safe_mode', { on: v }); PL.safe = r.safe_mode;
      toast(r.safe_mode.on ? (v ? '安全模式开了：第三方插件全部停用' : '设置关了，但环境变量 GENIE_SAFE_MODE 还开着') : '安全模式关了：之前启用的插件恢复'); Orb.emote(v ? 'nod' : 'happy'); }
    catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
    await loadPlugins(); PL.paint();
  };
  return h('div', { class: 'card pl-safe needs-core' + (sm.on ? ' on' : '') },
    h('div', { class: 'row' }, h('div', { class: 'lab' }, h('div', { class: 'n' }, '安全模式 · 停用所有第三方插件'),
      h('div', { class: 'd' }, sm.env ? '环境变量 GENIE_SAFE_MODE 打开了安全模式（去掉它才能关）。内置插件照常工作。'
        : '怀疑插件把 Genie 搞坏了就打开：已安装和开发中的插件全部停用，内置插件照常；关掉后，原来启用的插件原样恢复。')),
      h('div', { class: 'ctl' }, sm.env ? h('span', { class: 'tl-tag' }, '环境变量强制打开') : tgInline(() => !!sm.setting, set))));
}
async function loadPluginDetail(id) {
  try {
    const [g, s] = await Promise.all([call('plugins.get', { id }), call('plugins.settings_get', { id })]);
    PL.detail[id] = { ...g.plugin, settings: s };
  } catch (e) { PL.detail[id] = { error: errText(e) }; }
}
function plIcon(p, size = 22) {
  const col = p.state === 'error' ? '#FF6B6B' : p.source === 'builtin' ? '#9AA6FF' : '#5EE6C8';
  return h('div', { class: 'pl-ic' }, px('puzzle', col, size));
}
function plPerms(perms) {
  if (!perms || !perms.length) return h('div', { class: 'muted' }, '不需要任何权限');
  return h('ul', { class: 'pl-perms' }, perms.map((p) => h('li', { class: p.high ? 'high' : '' }, h('i'), h('span', null, p.text), h('code', null, p.perm))));
}
function plContrib(r) {
  const out = [];
  (r.tools || []).forEach((t) => out.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag' }, '工具'), h('code', null, t.name),
    tlTag('sc-' + scopeOf(t.scopes), SCOPE_T[scopeOf(t.scopes)]), t.risk === 'L2' ? tlTag('risk', '有后果') : tlTag('', `${t.risk} ${RISK_T[t.risk] || ''}`),
    h('span', { class: 'muted' }, t.description || ''))));
  (r.commands || []).forEach((c) => out.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag sc-front' }, '语音命令'), h('code', null, c.usage || c.prefix + '…'), h('span', { class: 'muted' }, `→ ${c.tool}`))));
  (r.skills || []).forEach((s) => out.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag' }, '技能'), h('code', null, s.name), tlTag('sc-' + s.scope, SCOPE_T[s.scope] || s.scope))));
  (r.prompts || []).forEach((p) => out.push(h('div', { class: 'pl-c top' }, h('span', { class: 'tl-tag' }, '提示词'), h('span', { class: 'muted' }, `追加到${PL_TARGET[p.target] || p.target}：`), h('span', { class: 'pl-quote' }, p.text))));
  // prompts.override: approval sheet entries carry `why` + a diff; detail entries carry `in_effect`
  const OV_EFFECT = { yes: '生效中', user: '你自己改过这段，你的版本优先', no: '未生效' };
  (r.overrides || []).forEach((o) => out.push(h('div', { class: 'pl-c top' }, tlTag('risk', '替换提示词'),
    h('span', { class: 'muted' }, `${o.removed ? '不再替换' : '替换'}${PL_TARGET[o.target] || o.target}${o.priority != null ? `（优先级 ${o.priority}）` : ''}：`),
    o.why || o.in_effect ? h('span', null, o.why || OV_EFFECT[o.in_effect] || `插件 ${String(o.in_effect).slice(7)} 的优先级更高`) : null,
    o.diff ? h('pre', { class: 'pl-diff' }, o.diff) : o.text ? h('span', { class: 'pl-quote' }, o.text) : null)));
  (r.rules || []).forEach((t) => out.push(h('div', { class: 'pl-c top' }, h('span', { class: 'tl-tag' }, '约定'), h('span', { class: 'pl-quote' }, t))));
  (r.settings_list || []).forEach((s) => out.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag' }, '设置'), h('span', null, s.label), h('code', { class: 'muted' }, s.key))));
  (r.cards || []).forEach((c) => out.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag' }, '卡片模板'), h('code', null, c.id), h('span', null, c.title),
    h('span', { class: 'muted' }, c.description || ''))));
  (r.cardSets || []).forEach((c) => out.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag' }, '卡片整套'), h('span', null, c.title),
    h('span', { class: 'muted' }, `${typeof c.cards === 'number' ? c.cards : (c.cards || []).length} 张${c.autoShow ? ' · 装好后放到桌面' : ''}`))));
  (r.services || []).forEach((sv) => out.push(h('div', { class: 'pl-c top' }, tlTag('risk', '服务'), h('code', null, sv.svc || `svc://${sv.full}/`),
    h('span', { class: 'pl-quote mono' }, sv.cmd), h('span', { class: 'muted' }, `${(sv.files || []).length} 个文件 · 第一次运行前还会再问你`))));
  (((r.appearance || {}).idleActs) || []).forEach((x) => out.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag' }, '待机小动作'), h('span', null, x.name),
    h('span', { class: 'muted' }, `基于「${x.base_name || x.base}」${x.duration ? ` · ${x.duration} 秒` : ''}`),
    x.tint ? h('span', { class: 'pl-sw' }, h('i', { style: `background:${x.tint}`, title: `道具颜色 ${x.tint}` })) : null,
    !('token' in r) && (x.full || x.id) ? h('button', { class: 'btn ghost sm', onclick: async () => { try { await call('app.act', { name: x.full || x.id }); Orb.emote('happy'); } catch (e) { toast(errText(e), 'bad'); } } }, '试一下') : null)));
  (r.voices || []).forEach((v) => out.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag' }, '音色'), h('span', null, v.name),
    h('span', { class: 'muted' }, `许可 ${v.license} · 来源 ${v.source}${v.ready === false ? ' · 音频用不了（见上方提示）' : ''}`))));
  const ui = (r.ui || {}).settings;
  if (ui && ui.panel) out.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag' }, '设置面板'), h('span', null, ui.title || '自定义设置面板'),
    h('span', { class: 'muted' }, `${typeof ui.panel === 'string' ? ui.panel + ' · ' : ''}沙箱里运行，只能读写它自己的设置，不能联网`)));
  (r.connectors || []).forEach((t) => out.push(h('div', { class: 'pl-c top' }, h('span', { class: 'tl-tag' }, '连接器模板'),
    h('div', { class: 'pl-cx' },
      h('div', null, t.color ? h('i', { class: 'pl-cx-dot', style: `background:${/^#[0-9A-Fa-f]{6}$/.test(t.color) ? t.color : '#888'}` }) : null, h('b', null, t.name),
        t.description ? h('span', { class: 'muted' }, ' · ' + t.description) : null),
      (t.triggers || []).length ? h('div', { class: 'muted' }, '触发器：' + t.triggers.map((x) => x.name + (x.kind === 'action' ? '（动作）' : '')).join('、')) : null,
      h('div', { class: 'muted' }, '可以：' + ((t.perms_text || []).join('、') || '什么也不能')),
      t.callback_url ? h('div', { class: 'muted mono' }, '回调 ' + t.callback_url) : null,
      h('div', { class: 'muted' }, 'token' in r ? '不会自动创建：装好后在 设置 › 连接 里点「添加连接器」' : t.created ? `已经用它添加过 ${t.created} 个（停用 / 卸载插件不会删掉它们）` : '在 设置 › 连接 › 脚本与程序 里点「添加连接器」才会创建')))));
  if (r.theme) out.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag' }, '主题'), h('span', null, r.theme.name),
    h('span', { class: 'pl-sw' }, ...['ion', 'tide', 'orchid', 'ember'].map((k) => h('i', { style: `background:${r.theme[k]}`, title: `${k} ${r.theme[k]}` })))));
  return out.length ? h('div', { class: 'pl-contrib' }, out) : h('div', { class: 'muted' }, '（没有贡献）');
}
/** The approval sheet: the user reads what the plugin is, may do and adds, then 允许 / 不允许. */
function plReview(rv) {
  const u = rv.update;
  const au = (rv.author || {}).name;
  // plugin defaults (docs/11 §4.2): one checkbox per item, all ticked; 允许 sends exactly the ticked ones
  rv._dsel = rv._dsel || Object.fromEntries((rv.defaults || []).map((d) => [d.key, true]));
  const decide = async (yes) => {
    PL.busy = true; PL.paint();
    try {
      const r = await call('plugins.approve', { token: rv.token, approved: yes, defaults: rv._dsel });
      PL.review = null; PL.path = '';
      if (yes) { toast(r.updated ? `已更新到 ${r.version}` : `已安装「${rv.name}」 · ${EFFECT[r.effect] || ''}`); Orb.emote('happy'); PL.open = rv.id; }
      else { toast('没有安装，什么也没留下'); Orb.emote('nod'); }
    } catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
    PL.busy = false;
    await loadPlugins(); if (PL.open) await loadPluginDetail(PL.open); PL.paint();
  };
  return h('div', { class: 'card pl-review' },
    h('div', { class: 'card-hd' }, plIcon({ source: 'installed' }, 22),
      h('div', null, h('div', { class: 't' }, `${u ? '更新' : '安装'}「${rv.name}」${rv.version}？`),
        h('div', { class: 's' }, [rv.id, au ? `作者 ${au}` : null, u ? `现在是 ${u.from_version}` : null].filter(Boolean).join(' · ')))),
    h('div', { class: 'pl-body' },
      rv.description ? h('p', { class: 'pl-desc' }, rv.description) : null,
      u && (u.added_permissions || []).length ? h('div', { class: 'pl-warn' }, '这次更新新要了权限：' + u.added_permissions.join('、')) : null,
      u && rv.diff_text ? [h('div', { class: 'tl-k' }, '这次改了什么'), h('pre', { class: 'pl-diff' }, rv.diff_text)] : null,
      (rv.high_risk || []).length ? h('div', { class: 'pl-warn' }, '注意：它要' + rv.high_risk.join('、')) : null,
      h('div', { class: 'tl-k' }, '它可以'), plPerms(rv.permissions),
      h('div', { class: 'tl-k' }, `会加入 · ${rv.summary_text}`), plContrib({ ...rv, settings_list: rv.settings }),
      (rv.defaults || []).length ? [h('div', { class: 'tl-k' }, '修改内置设置的默认值 · 逐项选择'),
        h('div', { class: 'pl-contrib' }, rv.defaults.map((d) => h('label', { class: 'pl-c' },
          h('input', { type: 'checkbox', checked: rv._dsel[d.key], onchange: (e) => { rv._dsel[d.key] = e.target.checked; } }),
          h('span', null, d.label), h('span', { class: 'muted' }, `${d.current_text} → `), h('b', null, d.value_text),
          d.user_set ? h('span', { class: 'muted' }, '（你自己设过，不受影响）') : null))),
        h('div', { class: 'muted' }, '这些只是默认值：你自己改过的设置永远优先，之后也可以在插件详情里逐项撤销。')] : null,
      rv.readme ? h('details', { class: 'tl-sch' }, h('summary', null, 'README'), h('pre', null, rv.readme)) : null,
      h('div', { class: 'pl-hash mono' }, `内容哈希 ${rv.hash} · ${rv.files} 个文件 · ${fmtSize(rv.size)}`)),
    h('div', { class: 'card-ft' }, h('span', { class: 'muted' }, u ? '批准之前旧版本照常工作。' : '允许之前什么也不会写入。'), h('span', { class: 'grow' }),
      h('button', { class: 'btn ghost', disabled: PL.busy, onclick: () => decide(false) }, '不允许'),
      h('button', { class: 'btn pri', disabled: PL.busy, onclick: () => decide(true) }, PL.busy ? h('i', { class: 'spin' }) : null, u ? '允许更新' : '允许安装')));
}
function plInstallCard() {
  const inp = watchFocus(h('input', { class: 'inp mono', placeholder: '插件文件夹或 .genieplugin 的路径，如 ~/Downloads/com.acme.weather', spellcheck: 'false', value: PL.path }));
  inp.oninput = () => { PL.path = inp.value; };
  const go = async () => {
    const path = (PL.path || '').trim();
    if (!path) { toast('先填路径', 'bad'); return; }
    PL.busy = true; PL.err = null; PL.paint();
    try { const r = await call('plugins.preview_install', { path }); PL.review = r.review; Orb.emote('look'); }
    catch (e) { PL.err = errText(e); Orb.emote('shake'); }
    PL.busy = false; PL.paint();
  };
  inp.onkeydown = (e) => { if (e.key === 'Enter') go(); };
  const pick = h('button', { class: 'btn sm', onclick: async () => { const r = await call('app.pickFile', { kind: 'any' }); if (r && r.path) { PL.path = r.path; PL.paint(); } } }, '选文件…');
  return h('div', { class: 'card pl-install needs-core' },
    h('div', { class: 'row' }, h('div', { class: 'lab' }, h('div', { class: 'n' }, '安装插件'), h('div', { class: 'd' }, '先检查、再给你看它要做什么，你允许了才装。文件夹直接填路径；.genieplugin 可以选文件。')),
      h('div', { class: 'ctl wide' }, inp), h('div', { class: 'ctl' }, pick, h('button', { class: 'btn pri sm', disabled: PL.busy, onclick: go }, PL.busy && !PL.review ? h('i', { class: 'spin' }) : null, '检查'))),
    PL.err ? h('div', { class: 'pl-err' }, h('b', null, '没通过检查'), h('pre', null, PL.err)) : null);
}
/* 开发者 (docs/11 §6.6): use a folder in place as a dev plugin — no copy, no approval sheet (it is your folder); a
   running Genie reloads it whenever its files change. Files that don't pass are listed here, nothing is registered. */
function plDevCard() {
  const inp = watchFocus(h('input', { class: 'inp mono', placeholder: '正在开发的插件文件夹，如 ~/code/com.me.hello', spellcheck: 'false', value: PL.devPath }));
  inp.oninput = () => { PL.devPath = inp.value; };
  const go = async () => {
    const path = (PL.devPath || '').trim();
    if (!path) { toast('先填文件夹路径', 'bad'); return; }
    PL.devBusy = true; PL.devErr = null; PL.paint();
    try {
      const r = await call('plugins.dev_link', { path });
      if (r.ok) { toast(`开发模式：已载入「${r.plugin.name}」· 改文件会自动重载`); Orb.emote('happy'); PL.open = r.id; await loadPlugins(); await loadPluginDetail(r.id); }
      else { PL.devErr = (r.errors || []).map((x) => '- ' + x).join('\n') || '没通过检查'; Orb.emote('shake'); }
    } catch (e) { PL.devErr = errText(e); Orb.emote('shake'); }
    PL.devBusy = false; PL.paint();
  };
  inp.onkeydown = (e) => { if (e.key === 'Enter') go(); };
  const pick = h('button', { class: 'btn sm', onclick: async () => { const r = await call('app.pickFile', { kind: 'folder' }); if (r && r.path) { PL.devPath = r.path; PL.paint(); } } }, '选文件夹…');
  return h('details', { class: 'card pl-dev needs-core', open: PL.devPath || PL.devErr ? '' : null },
    h('summary', null, h('b', null, '开发者'), h('span', { class: 'muted' }, ' · 从文件夹加载正在写的插件，改了文件自动重载')),
    h('div', { class: 'row' }, h('div', { class: 'lab' }, h('div', { class: 'n' }, '从文件夹加载'), h('div', { class: 'd' }, '直接用这个文件夹（不复制、不用审批单），标为「开发」。命令行同样可以：genie plugin dev <文件夹>')),
      h('div', { class: 'ctl wide' }, inp), h('div', { class: 'ctl' }, pick, h('button', { class: 'btn pri sm', disabled: PL.devBusy, onclick: go }, PL.devBusy ? h('i', { class: 'spin' }) : null, '加载'))),
    PL.devErr ? h('div', { class: 'pl-err' }, h('b', null, '没通过检查（没有载入）'), h('pre', null, PL.devErr)) : null);
}
/** A dev plugin's detail: its folder, what is wrong with its files now (the last good version keeps running), 重载. */
function plDevInfo(p, d) {
  if (p.source !== 'dev') return null;
  const errs = d.dev_errors || [];
  return h('div', { class: 'pl-devinfo' },
    h('div', { class: 'tl-k' }, '开发模式'),
    h('div', { class: 'row' }, h('div', { class: 'lab' }, h('div', { class: 'n mono' }, d.path || ''), h('div', { class: 'd' }, (d.reloaded_at ? `上次载入 ${ago(d.reloaded_at)} · ` : '') + '改了文件会自动重载')),
      h('div', { class: 'ctl' }, h('button', { class: 'btn sm', onclick: async () => {
        const r = await plTry(() => call('plugins.dev_reload', { id: p.id }), (x) => x.ok ? (x.reloaded ? '已重载' : '没有变化') : '没通过检查，继续用上一个好的版本');
        if (r && r.id && r.id !== p.id) PL.open = r.id;
        await loadPlugins(); await loadPluginDetail(PL.open || p.id); PL.paint();
      } }, '重载'), h('button', { class: 'btn ghost sm', onclick: async () => {
        const r = await plTry(() => call('plugins.pack', { id: p.id }));
        if (!r) return;
        if (r.ok) { toast(`已打包：${r.path}`); call('app.confirm', { title: '已打包', message: `${r.path}\n${r.size} 字节 · sha256 ${r.sha256}`, ok: '好' }).catch(() => {}); }
        else toast('没通过检查，没有打包：' + (r.errors || []).join('；'), 'bad');
      } }, '打包'))),
    errs.length ? h('div', { class: 'pl-err' }, h('b', null, p.state === 'enabled' ? '最新的改动没通过检查（正在运行上一个好的版本）' : '没通过检查'), h('pre', null, errs.map((x) => '- ' + x).join('\n'))) : null);
}
function plSettingsForm(id, d) {
  const st = d.settings || {}, schema = st.schema || [], vals = { ...(st.values || {}) };
  if (!schema.length) return null;
  const setOne = async (key, v) => {
    try { const r = await call('plugins.settings_set', { id, values: { [key]: v } }); st.values = r.values; toast(r.changed && r.changed.length ? '已保存 · 下次调用起生效' : '没有变化'); Orb.emote('nod'); }
    catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); PL.paint(); }
  };
  const rows = schema.map((s) => {
    let ctl;
    const v = vals[s.key];
    if (s.type === 'bool') ctl = tgInline(() => !!st.values[s.key], (nv) => { st.values[s.key] = nv; setOne(s.key, nv); PL.paint(); });
    else if (s.type === 'choice') {
      ctl = h('select', { class: 'inp' }, (s.choices || []).map(([cv, cl]) => h('option', { value: cv, selected: cv === v ? '' : null }, cl)));
      ctl.onchange = () => setOne(s.key, ctl.value);
    } else if (s.type === 'secret') ctl = h('span', { class: 'muted' }, '密钥类设置要等钥匙串接入（后续版本）');
    else if (s.type === 'text' || s.type === 'list') {
      ctl = watchFocus(h('textarea', { class: 'inp', rows: 3 }, s.type === 'list' ? (v || []).join('\n') : (v || '')));
      ctl.onchange = () => setOne(s.key, ctl.value);
    } else {
      ctl = watchFocus(h('input', { class: 'inp' + (s.type === 'int' || s.type === 'float' ? ' num' : ''), value: v ?? '', spellcheck: 'false' }));
      ctl.onchange = () => setOne(s.key, ctl.value);
    }
    return h('div', { class: 'row' }, h('div', { class: 'lab' }, h('div', { class: 'n' }, s.label, h('code', { class: 'pl-key' }, `plugin.${id}.${s.key}`)), s.description ? h('div', { class: 'd' }, s.description) : null),
      h('div', { class: 'ctl' + (s.type === 'text' || s.type === 'list' || s.type === 'string' || s.type === 'path' ? ' wide' : '') }, ctl));
  });
  return h('div', { class: 'pl-form' }, rows);
}
function plLogs(p) {
  const dr = $('#drawer'), veil = $('#veil');
  dr.innerHTML = '';
  const pre = h('pre', null, '加载中…');
  const refresh = async () => { try { const r = await call('plugins.logs', { id: p.id, lines: 400 }); pre.textContent = r.logs || '（还没有日志）'; pre.scrollTop = pre.scrollHeight; } catch (e) { pre.textContent = errText(e); } };
  dr.append(h('div', { class: 'dh' }, h('div', null, h('div', { class: 't' }, `${p.name} · 日志`), h('div', { class: 's mono' }, p.id)),
    h('span', { class: 'grow' }), h('button', { class: 'btn sm', onclick: refresh }, '刷新'), h('button', { class: 'btn ghost sm', onclick: closeDrawer }, '关闭')), pre);
  dr.classList.add('on'); veil.classList.add('on');
  refresh();
}
async function plAct(p, method, params, okText, emote = 'nod') {
  try { const r = await call(method, { id: p.id, ...params }); toast(okText + (r && r.effect && r.effect !== 'none' ? ` · ${EFFECT[r.effect] || ''}` : '')); Orb.emote(emote); }
  catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); }
  await loadPlugins(); if (PL.detail[p.id]) await loadPluginDetail(p.id); PL.paint();
}
/* Detail sections for card packs (docs/11 §6.7): templates to preview, sets to put on the desktop, services with
   their state / approval / log, the theme. */
async function plTry(fn, okText, emote = 'nod') {
  try { const r = await fn(); if (okText) toast(typeof okText === 'function' ? okText(r) : okText); Orb.emote(emote); return r; }
  catch (e) { toast(errText(e), 'bad'); Orb.emote('shake'); return null; }
}
function plCards(p, d) {
  const c = d.contributes || {};
  const rows = [];
  (c.cards || []).forEach((t) => rows.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag' }, '模板'), h('b', null, t.title), h('code', { class: 'muted' }, t.id),
    Object.keys(t.slots || {}).length ? h('span', { class: 'muted' }, '槽位 ' + Object.keys(t.slots).join('、')) : null, h('span', { class: 'grow' }),
    h('button', { class: 'btn ghost sm', disabled: !p.enabled, onclick: () => plTry(() => call('plugins.card_show', { id: p.id, card: t.id }), '在桌面上了', 'happy') }, '预览'))));
  (c.cardSets || []).forEach((t) => rows.push(h('div', { class: 'pl-c' }, h('span', { class: 'tl-tag' }, '整套'), h('b', null, t.title),
    h('span', { class: 'muted' }, `${(t.cards || []).length} 张` + ((d.presets || {})[t.id] ? ' · 放到过桌面' : '')), h('span', { class: 'grow' }),
    h('button', { class: 'btn sm pri', disabled: !p.enabled, onclick: () => plTry(() => call('plugins.preset_place', { id: p.id, set: t.id }),
      (r) => r.added ? `放到桌面了（新加 ${r.added} 张）` : '放到桌面了（用的是你之前那几张）', 'happy') }, '放到桌面'))));
  return rows.length ? [h('div', { class: 'tl-k' }, '卡片'), h('div', { class: 'pl-contrib' }, rows)] : null;
}
function plServices(p, d) {
  const list = d.services || [];
  if (!list.length && !((d.contributes || {}).services || []).length) return null;
  const act = (sv, action, okText) => plTry(() => call('plugins.service', { id: p.id, name: sv.name, action }), okText, action === 'stop' ? 'nod' : 'happy')
    .then(async () => { await loadPluginDetail(p.id); PL.paint(); });
  const logs = (sv) => {
    const dr = $('#drawer'), veil = $('#veil');
    dr.innerHTML = '';
    const pre = h('pre', null, '加载中…');
    const refresh = async () => { try { const r = await call('plugins.service', { id: p.id, name: sv.name, action: 'logs', lines: 400 }); pre.textContent = r.logs || '（还没有日志）'; pre.scrollTop = pre.scrollHeight; } catch (e) { pre.textContent = errText(e); } };
    dr.append(h('div', { class: 'dh' }, h('div', null, h('div', { class: 't' }, `${sv.title} · 服务日志`), h('div', { class: 's mono' }, `svc://${sv.name}/`)),
      h('span', { class: 'grow' }), h('button', { class: 'btn sm', onclick: refresh }, '刷新'), h('button', { class: 'btn ghost sm', onclick: closeDrawer }, '关闭')), pre);
    dr.classList.add('on'); veil.classList.add('on');
    refresh();
  };
  const rows = list.map((sv) => {
    const [dot, word] = SVC_STATE[sv.state] || ['idle', sv.state];
    const running = sv.state === 'running' || sv.state === 'starting';
    return h('div', { class: 'svc-row' },
      h('div', { class: 'svc-hd' }, h('i', { class: 'dot ' + dot }), h('b', null, sv.title), h('span', { class: 'muted mono' }, `svc://${sv.name}`),
        h('span', { class: 'muted' }, word + (sv.update ? ' · 新代码等你允许' : '')), h('span', { class: 'grow' }),
        sv.needs_approval || sv.update ? h('button', { class: 'btn sm pri', onclick: () => act(sv, running ? 'restart' : 'start', '已允许并启动') }, '允许运行…')
          : running ? h('button', { class: 'btn ghost sm', onclick: () => act(sv, 'stop', '停了') }, '停止') : h('button', { class: 'btn ghost sm', onclick: () => act(sv, 'start', '启动了') }, '启动'),
        running ? h('button', { class: 'btn ghost sm', onclick: () => act(sv, 'restart', '重启了') }, '重启') : null,
        h('button', { class: 'btn ghost sm', onclick: () => logs(sv) }, '日志')),
      h('div', { class: 'svc-cmd mono' }, sv.cmd),
      sv.detail ? h('div', { class: 'svc-detail' + (sv.state === 'crashed' ? ' bad' : '') }, sv.detail) : null);
  });
  return [h('div', { class: 'tl-k' }, '服务'), rows.length ? h('div', { class: 'pl-svcs' }, rows)
    : h('div', { class: 'muted' }, p.enabled ? '服务还没登记（genie-core 启动后会登记）' : '启用后登记服务；第一次运行前会问你')];
}
/* Built-in setting defaults a plugin asked for (docs/11 §4.2): each one approved or not, switchable here. */
function plDefaults(p, d) {
  const ds = (d.contributes || {}).defaults || [];
  if (!ds.length) return null;
  return [h('div', { class: 'tl-k' }, '内置设置的默认值'),
    h('div', { class: 'pl-contrib' }, ds.map((x) => h('div', { class: 'pl-c' }, h('span', null, x.label), h('code', { class: 'muted' }, x.key),
      h('span', { class: 'muted' }, `默认改成 ${x.value_text}`), h('span', { class: 'sp' }),
      tgInline(() => x.approved, (v) => plAct(p, 'plugins.defaults', { approved: { [x.key]: v } }, v ? `已同意：${x.label}` : `已撤销：${x.label}`))))),
    h('div', { class: 'muted' }, '只是默认值：你在设置里自己改过的项永远优先。')];
}
function plUpdate(p, d) {
  if (!d.next) return null;
  const u = d.update || {};
  const uu = u.update || {};
  u._dsel = u._dsel || Object.fromEntries((u.defaults || []).map((x) => [x.key, true]));
  return h('div', { class: 'pl-upd' },
    h('div', { class: 'pl-warn row-act' }, h('span', null, `新版本 ${d.next.version} 等你批准（旧版本照常工作）` + ((uu.added_permissions || d.next.added_permissions || []).length ? `，新要了：${(uu.added_permissions || d.next.added_permissions).join('、')}` : '')),
      h('span', { class: 'grow' }), h('button', { class: 'btn ghost sm', onclick: () => plAct(p, 'plugins.approve', { approved: false }, '已拒绝，继续用旧版本') }, '拒绝'),
      h('button', { class: 'btn pri sm', onclick: () => plAct(p, 'plugins.approve', { approved: true, defaults: u._dsel }, '已更新', 'happy') }, '允许更新')),
    u.error ? h('div', { class: 'pl-err' }, u.error) : null,
    (u.defaults || []).length ? h('div', { class: 'pl-contrib' }, h('div', { class: 'muted' }, '新版本申请的内置设置默认值（勾选的才生效；你自己的设置永远优先）：'),
      u.defaults.map((x) => h('label', { class: 'pl-c' }, h('input', { type: 'checkbox', checked: u._dsel[x.key], onchange: (e) => { u._dsel[x.key] = e.target.checked; } }),
        h('span', null, x.label), h('span', { class: 'muted' }, `${x.current_text} → `), h('b', null, x.value_text)))) : null,
    u.overrides_text ? h('details', { class: 'tl-sch' }, h('summary', null, '提示词替换的效果'), h('pre', { class: 'pl-diff' }, u.overrides_text)) : null,
    u.diff_text ? h('details', { class: 'tl-sch', open: '' }, h('summary', null, '这次改了什么（权限 · 提示词 · 服务 …）'), h('pre', { class: 'pl-diff' }, u.diff_text)) : null);
}
/* ---- panel-bridge:begin — a plugin's rich settings panel (contributes.ui.settings, docs/11 §4.2).
   Pure helpers (no DOM, no RPC): core/tests/settings_panel_bridge_test.js loads exactly this block in node.
   The panel runs in <iframe sandbox="allow-scripts"> (no same-origin, no popups, no forms, no top navigation) from a
   srcdoc this page builds: CSP first (no network at all), then the bridge prelude, then the plugin's HTML. Its only
   way out is window.GenieSettings → postMessage → this page, which answers just get / set / schema / resize for that
   one plugin's own settings, through plugins.settings_get / plugins.settings_set. Secret values never go in. */
const PANEL_CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
  + "font-src data:; media-src data: blob:; connect-src 'none'; frame-src 'none'; child-src 'none'; worker-src 'none'; "
  + "object-src 'none'; manifest-src 'none'; form-action 'none'; base-uri 'none'";
const PANEL_SANDBOX = 'allow-scripts';
const PANEL_OPS = ['get', 'set', 'schema', 'resize'];
const PANEL_KEY_RX = /^[a-z][a-z0-9_]{0,31}$/;
const PANEL_MAX_VALUE = 20000;
const PANEL_RATE = { n: 40, ms: 10000 };
function plPanelToken(rand) {
  const b = new Uint8Array(16);
  (rand || ((a) => crypto.getRandomValues(a)))(b);
  return Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
}
/** The iframe's whole document. `token` is hex (checked); the plugin's HTML comes last, after the CSP and the prelude,
    so its own <!doctype>/<html>/<head> merge into ours and nothing it writes can run before the policy is in force. */
function plPanelDoc(token, html) {
  if (!/^[0-9a-f]{32}$/.test(String(token))) throw new Error('bad panel token');
  const T = JSON.stringify(token).replace(/</g, '\\u003c');
  const prelude = '(function(){"use strict";var T=' + T + ',n=0,w={};'
    + 'window.addEventListener("message",function(e){if(e.source!==window.parent)return;var d=e.data;'
    + 'if(!d||d.genie!=="settings-reply"||d.token!==T||!w[d.id])return;var p=w[d.id];delete w[d.id];'
    + 'if(d.ok)p[0](d.result);else p[1](new Error(String(d.error||"出错了")));});'
    + 'function q(op,key,value){return new Promise(function(res,rej){var id=++n;w[id]=[res,rej];'
    + 'window.parent.postMessage({genie:"settings",token:T,id:id,op:op,key:key,value:value},"*");});}'
    + 'var api=Object.freeze({get:function(k){return q("get",k);},all:function(){return q("get");},'
    + 'set:function(k,v){return q("set",k,v);},schema:function(){return q("schema");},'
    + 'resize:function(h){return q("resize",undefined,h);}});'
    + 'Object.defineProperty(window,"GenieSettings",{value:api,writable:false,configurable:false});})();';
  return '<!doctype html><html><head><meta charset="utf-8">'
    + '<meta http-equiv="Content-Security-Policy" content="' + PANEL_CSP + '">'
    + '<meta name="referrer" content="no-referrer"><meta name="color-scheme" content="dark">'
    + '<style>html{color-scheme:dark}body{margin:12px;font:13px/1.5 -apple-system,system-ui,sans-serif;color:#E8ECFF;background:transparent}</style>'
    + '<script>' + prelude + '</' + 'script>' + String(html || '');
}
function plPanelJSONish(v, depth = 0) {
  if (v === null || typeof v === 'boolean' || typeof v === 'string') return true;
  if (typeof v === 'number') return Number.isFinite(v);
  if (Array.isArray(v)) return depth < 2 && v.length <= 200 && v.every((x) => plPanelJSONish(x, depth + 1));
  return false;
}
/** Check one message from the panel. → {ok: true, req: {id, op, key?, value?}} · {ok: false, id?, error} (id only
    when the message was well-formed enough to answer). Anything not addressed to us is {ok: false, ignore: true}. */
function plPanelCheck(data, token) {
  if (!data || typeof data !== 'object' || Array.isArray(data) || data.genie !== 'settings') return { ok: false, ignore: true };
  if (typeof data.token !== 'string' || data.token !== token) return { ok: false, ignore: true };
  const id = data.id;
  if (!(Number.isInteger(id) && id > 0 && id < 1e9)) return { ok: false, ignore: true };
  const bad = (error) => ({ ok: false, id, error });
  if (!PANEL_OPS.includes(data.op)) return bad('不支持的操作');
  const req = { id, op: data.op };
  if (data.op === 'resize') {
    const n = Number(data.value);
    if (!Number.isFinite(n)) return bad('高度要是数字');
    req.value = Math.max(80, Math.min(1200, Math.round(n)));
    return { ok: true, req };
  }
  if (data.op === 'schema') return { ok: true, req };
  if (data.key !== undefined && data.key !== null) {
    if (typeof data.key !== 'string' || !PANEL_KEY_RX.test(data.key)) return bad('设置项名字不对');
    req.key = data.key;
  }
  if (data.op === 'set') {
    if (!req.key) return bad('set 要写设置项名字');
    if (!plPanelJSONish(data.value)) return bad('值只能是文字、数字、开关或它们的列表');
    let size = 0;
    try { size = JSON.stringify(data.value).length; } catch (e) { return bad('值不能序列化'); }
    if (size > PANEL_MAX_VALUE) return bad('值太长了');
    req.value = data.value;
  }
  return { ok: true, req };
}
/** What `get` answers, from plugins.settings_get's result: never a secret's value, only whether it is filled in. */
function plPanelGet(st, key) {
  const schema = (st && st.schema) || [];
  const secrets = (st && st.secrets) || {};
  const values = {};
  schema.forEach((s) => { if (s.type !== 'secret') values[s.key] = ((st && st.values) || {})[s.key]; });
  const filled = Object.fromEntries(schema.filter((s) => s.type === 'secret').map((s) => [s.key, !!secrets[s.key]]));
  if (key == null) return { values, secrets: filled };
  const s = schema.find((x) => x.key === key);
  if (!s) throw new Error(`这个插件没有设置项 ${key}`);
  return s.type === 'secret' ? { filled: filled[key] } : values[key];
}
function plPanelSchema(st) {
  return ((st && st.schema) || []).map((s) => {
    const o = { key: s.key, type: s.type, label: s.label || s.key };
    ['description', 'default', 'choices', 'min', 'max'].forEach((k) => { if (s[k] !== undefined && !(s.type === 'secret' && k === 'default')) o[k] = s[k]; });
    return o;
  });
}
/** A simple sliding-window limiter per panel: a runaway script can't hammer core (or the Keychain). */
function plPanelRate(times, now) {
  while (times.length && now - times[0] > PANEL_RATE.ms) times.shift();
  if (times.length >= PANEL_RATE.n) return false;
  times.push(now);
  return true;
}
/* ---- panel-bridge:end */

const PANELS = new Map();   // token → {pid, token, frame, times, loads}
function plPanelFocused() { const a = document.activeElement; return !!(a && a.tagName === 'IFRAME' && a.classList.contains('pl-panel')); }
function plPanelEntry(src) {
  let hit = null;
  for (const [tok, e] of PANELS) {
    if (!e.frame.isConnected) { PANELS.delete(tok); continue; }
    if (src && src === e.frame.contentWindow) hit = e;
  }
  return hit;
}
window.addEventListener('message', async (ev) => {
  const e = plPanelEntry(ev.source);   // only the current panel iframe's own window — never a nested frame, never another page
  if (!e) return;
  const chk = plPanelCheck(ev.data, e.token);
  if (chk.ignore) return;
  const win = e.frame.contentWindow;
  const reply = (id, ok, v) => { try { win.postMessage({ genie: 'settings-reply', token: e.token, id, ok, [ok ? 'result' : 'error']: v }, '*'); } catch (x) { /* frame gone */ } };
  if (!chk.ok) { reply(chk.id, false, chk.error); return; }
  const r = chk.req;
  if (!plPanelRate(e.times, Date.now())) { reply(r.id, false, '太频繁了，稍等一下'); return; }
  try {
    if (r.op === 'resize') { e.frame.style.height = r.value + 'px'; reply(r.id, true, r.value); return; }
    const st = await call('plugins.settings_get', { id: e.pid });
    if (r.op === 'schema') { reply(r.id, true, plPanelSchema(st)); return; }
    if (r.op === 'get') { reply(r.id, true, plPanelGet(st, r.key)); return; }
    const s = (st.schema || []).find((x) => x.key === r.key);
    if (!s) { reply(r.id, false, `这个插件没有设置项 ${r.key}`); return; }
    if (s.type === 'secret' && typeof r.value !== 'string') { reply(r.id, false, `${s.label} 应该是文字`); return; }
    const out = await call('plugins.settings_set', { id: e.pid, values: { [r.key]: r.value } });
    if (s.type === 'secret') reply(r.id, true, { saved: true });
    else reply(r.id, true, { changed: (out.changed || []).includes(r.key), value: (out.values || {})[r.key] });
    const d = PL.detail[e.pid];
    if (d && d.settings && out.values) d.settings.values = { ...d.settings.values, ...out.values };
  } catch (x) { reply(r.id, false, errText(x)); }
});
/** 设置 › 插件 › <插件>: its own panel, when it declares one and is enabled. The HTML is fetched for this plugin only
    (and again after an update: keyed by the plugin's hash); the iframe is rebuilt on every repaint. */
function plPanel(p, d) {
  const ui = ((d.ui || {}).settings) || null;
  if (!ui || !ui.panel) return null;
  const head = h('div', { class: 'tl-k' }, ui.title ? `设置面板 · ${ui.title}` : '设置面板');
  if (!p.enabled || p.state === 'error' || p.state === 'disabled') return [head, h('div', { class: 'muted' }, '插件启用后才显示它的设置面板')];
  PL.panels = PL.panels || {};
  const key = `${p.id}@${d.hash || ''}`;
  const cached = PL.panels[p.id];
  if (!cached || cached.key !== key) {
    PL.panels[p.id] = { key, loading: true };
    call('plugins.panel', { id: p.id })
      .then((r) => { PL.panels[p.id] = { key, html: r.html }; }, (x) => { PL.panels[p.id] = { key, err: errText(x) }; })
      .then(() => { if (PL.open === p.id) PL.paint(); });
    return [head, h('div', { class: 'muted' }, '加载中…')];
  }
  if (cached.loading) return [head, h('div', { class: 'muted' }, '加载中…')];
  if (cached.err) return [head, h('div', { class: 'pl-err' }, cached.err)];
  const token = plPanelToken();
  const note = h('div', { class: 'muted pl-panel-note' }, '这块由插件自己画：在沙箱里运行，只能读写这个插件自己的设置，不能联网，也看不到密钥的内容。');
  const frame = h('iframe', { class: 'pl-panel', sandbox: PANEL_SANDBOX, referrerpolicy: 'no-referrer', title: ui.title || `${p.name} 的设置面板`,
    allow: "camera 'none'; microphone 'none'; geolocation 'none'; clipboard-read 'none'; clipboard-write 'none'" });
  const entry = { pid: p.id, token, frame, times: [], loads: 0 };
  frame.addEventListener('load', () => {
    entry.loads += 1;
    if (entry.loads > 1) {   // it navigated away from its own document: close it instead of showing someone else's page
      PANELS.delete(token);
      frame.replaceWith(h('div', { class: 'pl-err' }, '这个面板想跳到别的页面，已经关掉了。'));
    }
  });
  PANELS.set(token, entry);
  frame.srcdoc = plPanelDoc(token, cached.html);
  return [head, frame, note];
}
function plDetail(p) {
  const d = PL.detail[p.id];
  if (!d) { loadPluginDetail(p.id).then(() => PL.paint()); return h('div', { class: 'pl-detail muted' }, '加载中…'); }
  if (d.error) return h('div', { class: 'pl-detail pl-err' }, d.error);
  const c = d.contributes;
  const uninstall = async () => {
    const r = await call('app.confirm', { title: `卸载「${p.name}」？`, message: '它加的工具、技能、语音命令、提示词和设置都会撤掉。插件自己的数据默认保留，可以之后在这里彻底删除。', ok: '卸载', danger: true });
    if (!r.ok) return;
    const hasCards = (c && (c.cardSets || []).length) || Object.keys(d.presets || {}).length;
    const r3 = hasCards ? await call('app.confirm', { title: '同时删除它的卡片预设？', message: '它的卡片整套放到桌面后存成了保存卡片（设置 › 卡片 里标着「插件」）。选「一起删除」只删这些；你自己保存的卡片一张都不动。', ok: '一起删除', danger: true }) : { ok: false };
    const r2 = await call('app.confirm', { title: '同时删除它的数据？', message: `数据目录：${d.data_dir}`, ok: '一起删除', danger: true });
    await plAct(p, 'plugins.uninstall', { purge_data: !!r2.ok, remove_cards: !!r3.ok }, (r2.ok ? '已卸载，数据也删了' : '已卸载，数据保留') + (r3.ok ? '，卡片预设也删了' : ''), 'oops');
    PL.open = null;
  };
  return h('div', { class: 'pl-detail' },
    d.error ? h('div', { class: 'pl-err' }, d.error) : null,
    d.safe_mode ? h('div', { class: 'pl-warn' }, '安全模式开着：这个插件暂时停用，关掉安全模式后自动恢复。') : null,
    d.auto_disabled ? h('div', { class: 'pl-warn' }, `Genie 自动停用了它：${d.auto_disabled.reason}（${ago(d.auto_disabled.at)}）。修好后打开开关重新启用；再连续出错还会被停用。`) : null,
    d.failures ? h('div', { class: 'muted' }, `最近连续失败 ${d.failures} 次（到 10 次会自动停用）`) : null,
    (d.notes || []).map((n) => h('div', { class: 'pl-warn' }, n)),
    plDevInfo(p, d),
    plUpdate(p, d),
    d.readme ? h('details', { class: 'tl-sch', open: '' }, h('summary', null, 'README'), h('pre', { class: 'pl-readme' }, d.readme)) : null,
    h('div', { class: 'tl-k' }, '权限'), plPerms(d.permissions_text),
    c ? [h('div', { class: 'tl-k' }, `贡献 · ${d.summary_text || ''}`), plContrib({ ...c, settings_list: c.settings, cards: [], cardSets: [], services: [] })] : null,
    plCards(p, d),
    plServices(p, d),
    plDefaults(p, d),
    d.settings && (d.settings.schema || []).length ? [h('div', { class: 'tl-k' }, '设置'), p.enabled ? plSettingsForm(p.id, d) : h('div', { class: 'muted' }, '启用后可以改设置')] : null,
    plPanel(p, d),
    h('div', { class: 'pl-meta muted mono' }, [d.hash ? `哈希 ${d.hash.slice(0, 23)}…` : null, d.installed_at ? `装于 ${ago(d.installed_at)}` : null, `数据 ${d.data_dir}`].filter(Boolean).join(' · ')),
    h('div', { class: 'tl-act' }, h('span', { class: 'sp' }),
      h('button', { class: 'btn ghost sm', onclick: () => plLogs(p) }, '日志'),
      p.removable ? h('button', { class: 'btn ghost sm', onclick: async () => {
        const r = await call('app.confirm', { title: `删除「${p.name}」的数据？`, message: d.data_dir, ok: '删除', danger: true });
        if (r.ok) plAct(p, 'plugins.purge_data', {}, '数据删了');
      } }, '删除数据') : null,
      p.removable ? h('button', { class: 'btn ghost sm danger', onclick: uninstall }, '卸载') : h('span', { class: 'muted' }, '内置插件不能卸载，可以停用')));
}
function plRow(p) {
  const [dot, word] = p.safe_mode ? ['warn', '安全模式中停用'] : p.auto_disabled && !p.enabled ? ['bad', '连续出错，已自动停用'] : (PL_STATE[p.state] || ['idle', p.state]);
  const open = PL.open === p.id;
  const row = h('div', { class: 'pl-row' + (open ? ' open' : '') + (p.enabled ? '' : ' off') },
    h('div', { class: 'pl-hd', onclick: () => { PL.open = open ? null : p.id; PL.paint(); } }, plIcon(p, 18),
      h('div', { class: 'pl-t' }, h('div', { class: 'n' }, h('b', null, p.name), h('span', { class: 'muted mono' }, p.version), h('span', { class: 'tl-tag' + (p.source === 'builtin' ? '' : ' custom') }, PL_SRC[p.source] || p.source)),
        h('div', { class: 'd' }, h('i', { class: 'dot ' + dot }), h('span', null, word), p.summary_text ? h('span', { class: 'muted' }, ' · ' + p.summary_text) : null,
          p.error ? h('span', { class: 'bad' }, ' · ' + p.error) : null)),
      h('span', { class: 'sp' }),
      tgInline(() => p.enabled, (v) => plAct(p, v ? 'plugins.enable' : 'plugins.disable', {}, v ? `已启用「${p.name}」` : `已停用「${p.name}」`, v ? 'happy' : 'nod'))));
  if (open) row.append(plDetail(p));
  return row;
}
SHEET.plugins = () => {
  const wrap = h('div', { class: 'pl' });
  PL.paint = () => {
    if (S.sheet !== 'plugins') return;
    wrap.innerHTML = '';
    const items = PL.list || [];
    wrap.append(
      lead(`插件给 ${esc(name())} 加新本事：工具、语音命令、技能、提示词和设置，打包在一个文件夹里。安装前会告诉你它要做什么；停用或卸载后它加的东西全部撤掉。`),
      PL.review ? null : plSafeCard(),
      PL.review ? plReview(PL.review) : plInstallCard(),
      PL.review ? null : plDevCard(),
      sec('已有的插件', h('span', { class: 'muted' }, `${items.filter((x) => x.enabled).length} 个启用 · 共 ${items.length} 个`)),
      items.length ? h('div', { class: 'card pl-list needs-core' }, items.map(plRow))
        : h('div', { class: 'card pl-list svc-empty muted' }, '还没有插件。'));
  };
  loadPlugins().then(() => PL.paint());
  PL.paint();
  return wrap;
};
/** Plugins changed (here, from the CLI, by the hub's approval card): reload the list in place. */
let plRev = null;
async function syncPlugins() {
  const rev = ((S.core.status || {}).plugins || {}).rev;
  if (rev == null || rev === plRev) return;
  const first = plRev === null;
  plRev = rev;
  if (first) return;
  if (S.sheet === 'connectors') { await loadConnectors(); if (S.cxPaint) S.cxPaint(); return; }   // plugin connector templates
  if (S.sheet !== 'plugins') return;
  await loadPlugins();
  if (PL.open) await loadPluginDetail(PL.open);
  if (!editing() && !plPanelFocused()) PL.paint();   // typing in a plugin's panel: don't rebuild (reload) it under the user
}

/* ================================================================== keys + boot */
document.addEventListener('keydown', (e) => {
  if (e.metaKey && /^[1-9]$/.test(e.key)) {
    e.preventDefault();
    const id = Object.keys(SHEETS).find((k) => SHEETS[k].key === e.key);
    if (S.sheet === id) closeSheet(); else openSheet(id, { from: SHEET_FROM[id] });
  }
  if (e.metaKey && e.key === '0') { e.preventDefault(); closeSheet(); }
  if (e.metaKey && e.key === 's') { e.preventDefault(); Settings.commitModelField(); if (S.onSave) S.onSave(); }
  if (e.key === 'Escape') {
    if ($('#drawer').classList.contains('on')) closeDrawer();
    else if (editing()) document.activeElement.blur();
    else if (S.sheet) closeSheet();
  }
});

Field.start($('#field'));
buildStage();
buildDock();
renderChrome();
if (native) {
  call('app.get').then((a) => { S.app = a; onApp(); }).catch(() => {});
} else {
  Mock.boot();
}

/* No browser menu on right-click (no Reload / Inspect Element); text you can edit keeps the system's Copy / Paste. */
document.addEventListener('contextmenu', (e) => {
  const t = e.target;
  const editable = t && t.closest && t.closest('input, textarea, [contenteditable=""], [contenteditable="true"], [contenteditable="plaintext-only"]');
  const selected = String(window.getSelection() || '').trim();
  if (!editable && !selected) e.preventDefault();
});
