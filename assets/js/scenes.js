/* OpenGenie site — the feature scenes. Each one is a little Mac desktop (a "scene") with Genie under its notch,
   running a scripted mock of one capability on a loop while it is on screen. Nothing here is a recording:
   the windows, cards, subtitles and pixels are drawn live, with the same materials as the app.

   Scenes: connect (other agents and programs) · duplex (hear, speak, see, act) · wish (cards and mini apps on demand)
           point (⌥ to pick things, then ask) · hands (does it for you, or coaches you) · self (memory, rules, persona) */
(() => {
  'use strict';
  const G = window.Genie;
  const { C, mix, rgba, clamp } = G;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const dpr = () => Math.min(2, window.devicePixelRatio || 1);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const h = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };
  const ease = (t) => 1 - Math.pow(1 - clamp(t, 0, 1), 3);

  /* ================================================================== a scene: desktop, notch, orb, mist, ghost pointer */
  class Scene {
    constructor(root) {
      this.root = root;
      this.desk = $('.desk', root);
      this.layer = h('div', 'layer'); this.desk.appendChild(this.layer);
      this.cv = h('canvas', 'scene-cv'); this.desk.appendChild(this.cv);
      this.g = this.cv.getContext('2d');
      this.notch = h('div', 'sc-notch'); this.desk.appendChild(this.notch);
      this.orb = G.createOrb({ sleepAfter: 0, glow: 0.85, hands: 0 });
      this.mistEl = h('div', 'mist scene-mist', '<div class="glow"><div class="band"><i class="sheen"></i></div></div><div class="content"></div>');
      this.desk.appendChild(this.mistEl);
      this.mist = G.createMist(this.mistEl);
      this.chips = h('div', 'sc-chips'); this.desk.appendChild(this.chips);
      this.ptr = h('div', 'sc-ptr', '<svg viewBox="0 0 16 22" width="16" height="22"><path d="M1 1 L1 17 L5.2 13.2 L8 20 L10.6 18.9 L7.9 12.3 L13.6 12.3 Z" fill="#fff" stroke="#000" stroke-width="1.2" stroke-linejoin="round"/></svg>');
      this.desk.appendChild(this.ptr);
      this.dust = G.createDust();
      this.marks = [];               // pixel shapes on the canvas: {pts:[[x,y]], col, ttl}
      this.running = false; this.gen = 0; this.visible = false;
      this.mouse = null; this.orbPos = null; this.ptrPos = [-50, -50]; this.ptrOn = false;
      this.cell = 3.2;
      this.resize();
      new ResizeObserver(() => this.resize()).observe(this.desk);
      this.desk.addEventListener('pointermove', (e) => { const r = this.desk.getBoundingClientRect(); this.orb.mouse([e.clientX - r.left, e.clientY - r.top]); });
    }
    resize() {
      const r = this.desk.getBoundingClientRect(), d = dpr();
      this.W = r.width; this.H = r.height;
      this.cv.width = Math.round(r.width * d); this.cv.height = Math.round(r.height * d);
      this.cell = clamp(r.width / 175, 2.6, 5);
    }
    home() { const n = this.notch.getBoundingClientRect(), d = this.desk.getBoundingClientRect(); return [n.left - d.left + n.width / 2, n.bottom - d.top + this.cell * 5.6]; }
    /** Where an element sits inside the desk. */
    rect(el) { const a = el.getBoundingClientRect(), d = this.desk.getBoundingClientRect(); return { x: a.left - d.left, y: a.top - d.top, w: a.width, h: a.height, cx: a.left - d.left + a.width / 2, cy: a.top - d.top + a.height / 2, r: a.right - d.left, b: a.bottom - d.top }; }
    alive(gen) { return this.running && gen === this.gen; }
    async wait(ms, gen) { const end = performance.now() + (reduce ? Math.min(ms, 400) : ms); while (performance.now() < end) { if (!this.alive(gen)) throw 'stop'; await sleep(Math.min(120, end - performance.now())); } }
    async say(text, gen, opts = {}) {
      if (!this.alive(gen)) throw 'stop';
      const s = this.mist.say(text, { hold: opts.hold ?? 1600, rate: opts.rate ?? 62 });
      this.orb.talk(s.seconds); this.mist.el.dataset.tone = opts.tone || '';
      if (opts.wait !== false) await this.wait(s.seconds * 1000 + (opts.after ?? 300), gen);
      return s;
    }
    /** The ghost pointer glides to a point (desk coords) over `ms`. */
    async move(x, y, ms, gen) {
      this.ptrOn = true; this.ptr.classList.add('on');
      const [x0, y0] = this.ptrPos, t0 = performance.now(), dur = reduce ? 1 : ms;
      while (true) {
        if (!this.alive(gen)) throw 'stop';
        const k = ease((performance.now() - t0) / dur);
        this.ptrPos = [x0 + (x - x0) * k, y0 + (y - y0) * k - Math.sin(Math.PI * k) * 18];
        this.ptr.style.transform = `translate(${this.ptrPos[0]}px, ${this.ptrPos[1]}px)`;
        if (k >= 1) break;
        await sleep(16);
      }
    }
    click() { this.ptr.classList.remove('click'); void this.ptr.offsetWidth; this.ptr.classList.add('click'); }
    hidePtr() { this.ptr.classList.remove('on'); this.ptrOn = false; }
    /** Pixel corner brackets around a rect (the reticle, 02 §5.4). */
    reticle(r, col = C.ion, n) {
      const s = 5, pad = 5, x0 = r.x - pad, y0 = r.y - pad, x1 = r.x + r.w + pad, y1 = r.y + r.h + pad, arm = clamp(Math.round(Math.min(r.w, r.h) / s / 4), 2, 5), pts = [];
      for (const [cx, cy, sx, sy] of [[x0, y0, 1, 1], [x1, y0, -1, 1], [x0, y1, 1, -1], [x1, y1, -1, -1]]) { for (let i = 0; i < arm; i++) pts.push([cx + sx * i * s, cy]); for (let i = 1; i < arm; i++) pts.push([cx, cy + sy * i * s]); }
      const [ox, oy] = this.home();
      const ps = pts.map(([x, y], i) => this.dust.add({ x: ox, y: oy, tx: x, ty: y, size: 3.4, a: 0, ta: 0.95, glow: 0.75, col, k: 170, c: 20, delay: i * 6 }));
      return { ps, n, r, col };
    }
    unreticle(m) { if (m) m.ps.forEach((p) => { p.die = true; p.ta = 0; }); }
    chipsShow(items, gen) {
      this.chips.innerHTML = '';
      items.forEach((it, i) => { const b = h('span', 'chip' + (it.primary ? ' primary' : ''), (items.length > 1 ? `<b>${i + 1}</b>` : '') + it.label); b.style.animationDelay = i * 70 + 'ms'; this.chips.appendChild(b); });
      this.chips.classList.add('on');
      return $$('.chip', this.chips);
    }
    chipsHide() { this.chips.classList.remove('on'); setTimeout(() => { if (!this.chips.classList.contains('on')) this.chips.innerHTML = ''; }, 400); }
    reset() {
      this.layer.innerHTML = ''; this.mist.clear(); this.chips.innerHTML = ''; this.chips.classList.remove('on');
      this.dust.clear(); this.marks = []; this.hidePtr(); this.ptrPos = [this.W * 0.7, this.H * 0.9];
      this.orb.set({ mood: 'idle', hands: 0, ring: 0 }); this.orb.hush(); this.orb.look(null);
      this.root.dataset.step = '';
    }
    /* per frame */
    frame(now, dt) {
      const { g, W, H } = this, d = dpr();
      g.setTransform(d, 0, 0, d, 0, 0); g.clearRect(0, 0, W, H);
      const [hx, hy] = this.orbPos || this.home();
      this.dust.step(dt, now); this.dust.draw(g);
      for (const m of this.marks) {
        g.fillStyle = rgba(m.col, m.a ?? 0.92);
        for (const [x, y] of m.pts) g.fillRect(x - m.s / 2, y - m.s / 2, m.s, m.s);
      }
      if (this.onFrame) this.onFrame(g, now, dt);
      this.orbBox = this.orb.draw(g, hx, hy, this.cell, now);
      // the subtitle and its chips hang under the orb
      if (this.mist.on) {
        const mw = this.mistEl.offsetWidth;
        this.mistEl.style.transform = `translate(${clamp(hx - mw / 2, 8, W - mw - 8).toFixed(1)}px, ${(hy + this.cell * 6.2).toFixed(1)}px)`;
      }
      const cw = this.chips.offsetWidth, ch = this.mist.on ? this.mistEl.offsetHeight + 10 : 0;
      this.chips.style.transform = `translate(${clamp(hx - cw / 2, 8, W - cw - 8).toFixed(1)}px, ${(hy + this.cell * 6.2 + ch).toFixed(1)}px)`;
    }
    /* run the script on a loop while visible */
    async loop() {
      while (this.running) {
        const gen = this.gen;
        this.reset();
        try { await this.script(gen); await this.wait(1600, gen); } catch (e) { if (e !== 'stop') { console.error(e); await sleep(2000); } }
        if (!this.running || gen !== this.gen) break;
      }
    }
    start() { if (this.running) return; this.running = true; this.gen++; this.loop(); }
    stop() { this.running = false; this.gen++; }
  }

  /* ================================================================== small UI makers for the mocks */
  function win(scene, { x, y, w, h: hh, title, cls = '', body = '' }) {
    const e = h('div', 'mwin ' + cls, `<div class="mbar"><i></i><i></i><i></i><span>${title}</span></div><div class="mbody">${body}</div>`);
    Object.assign(e.style, { left: x + '%', top: y + '%', width: w + '%', height: hh + '%' });
    scene.layer.appendChild(e);
    requestAnimationFrame(() => e.classList.add('in'));
    return e;
  }
  function card(scene, { x, y, w, cls = '', html }) {
    const e = h('div', 'mcard ' + cls, html);
    Object.assign(e.style, { left: x + '%', top: y + '%', width: w + '%' });
    scene.layer.appendChild(e);
    requestAnimationFrame(() => requestAnimationFrame(() => e.classList.add('in')));
    return e;
  }
  const out = (e) => { if (!e) return; e.classList.add('out'); setTimeout(() => e.remove(), 500); };
  async function typeInto(el, text, scene, gen, cps = 26) { el.textContent = ''; for (const ch of text) { if (!scene.alive(gen)) throw 'stop'; el.textContent += ch; await sleep(reduce ? 0 : 1000 / cps); } }

  /* ================================================================== 1 · connect */
  function sceneConnect(sc) {
    const steps = $$('.feat[data-scene="connect"] .beats li');
    const beat = (i) => { steps.forEach((s, k) => s.classList.toggle('on', k === i)); };
    sc.script = async (gen) => {
      // a terminal: Claude Code working on a branch
      const term = win(sc, { x: 5, y: 34, w: 52, h: 50, title: 'Claude Code · ~/work/api', cls: 'term',
        body: '<pre class="tlog"></pre>' });
      const log = $('.tlog', term);
      const line = async (txt, cls = '', ms = 380) => { const l = h('div', 'tl ' + cls); log.appendChild(l); await typeInto(l, txt, sc, gen, 90); await sc.wait(ms, gen); };
      // the other connectors, docked on the right as live sources
      const src = card(sc, { x: 62, y: 34, w: 33, cls: 'sources', html:
        '<div class="src"><i style="--c:#7c8cff"></i><b>Claude Code</b><em>在线</em></div>' +
        '<div class="src"><i style="--c:#5ee6c8"></i><b>CI · GitHub Actions</b><em>build.failed</em></div>' +
        '<div class="src"><i style="--c:#ffb48a"></i><b>定时任务 · 每日备份</b><em>backup.done</em></div>' +
        '<div class="src"><i style="--c:#c48bff"></i><b>Home · 门铃</b><em>door.ring</em></div>' +
        '<p class="src-port">127.0.0.1:47830 · HTTP · SSE · WebSocket · MCP</p>' });
      beat(0);
      await sc.wait(600, gen);
      await line('$ claude "把支付接口迁到 v2，跑完测试"', 'cmd');
      await line('● 正在修改 8 个文件…', 'dim', 500);
      await line('● 测试 214 / 214 通过', 'ok', 400);
      // notify → Genie
      beat(1);
      const pkt = sc.packet(sc.rect(term), 'genie_notify');
      await pkt;
      sc.orb.emote('surprise');
      await sc.say('Claude Code：支付接口迁到 v2 了，214 个测试全过。', gen, { hold: 1500 });
      // ask → choice under the orb → answer back
      beat(2);
      await line('● 要不要合并到 main？', 'ask', 200);
      await sc.packet(sc.rect(term), 'genie_ask');
      sc.orb.set({ mood: 'confirm' });
      await sc.say('它问：要不要合并到 main？', gen, { hold: 2600, wait: false });
      await sc.wait(900, gen);
      const chips = sc.chipsShow([{ label: '合并', primary: true }, { label: '先别' }], gen);
      await sc.wait(900, gen);
      const cr = sc.rect(chips[0]);
      await sc.move(cr.cx, cr.cy, 700, gen); sc.click();
      chips[0].classList.add('picked'); chips[1].classList.add('fade');
      sc.orb.set({ mood: 'idle' }); sc.orb.emote('nod');
      await sc.wait(350, gen); sc.chipsHide(); sc.hidePtr();
      await sc.packet(sc.rect(term), 'reply', true);
      await line('↩ 用户回复：合并', 'reply', 300);
      await line('✓ 已合并到 main，已推送', 'ok', 600);
      // triggers from other programs
      beat(3);
      const s2 = $$('.src', src);
      s2[1].classList.add('ping'); await sc.packet(sc.rect(s2[1]), 'build.failed');
      sc.orb.emote('shake');
      await sc.say('CI 红了：build #482 在 lint 那一步失败。', gen, { hold: 1200 });
      s2[1].classList.remove('ping');
      s2[3].classList.add('ping'); await sc.packet(sc.rect(s2[3]), 'door.ring');
      sc.orb.emote('surprise');
      await sc.say('有人按门铃了。', gen, { hold: 1200 });
      s2[3].classList.remove('ping');
      beat(-1);
    };
  }

  /* ================================================================== 2 · duplex */
  function sceneDuplex(sc) {
    const beats = $$('.feat[data-scene="duplex"] .beats li');
    const beat = (i) => beats.forEach((s, k) => s.classList.toggle('on', k === i));
    sc.script = async (gen) => {
      const doc = win(sc, { x: 8, y: 24, w: 56, h: 66, title: '旅行计划.pages', cls: 'paper',
        body: '<h4>京都 · 四天三晚</h4><p class="ln" style="--w:.9"></p><p class="ln" style="--w:.72"></p><div class="itin"><span>第一天</span><span>第二天</span><span>第三天</span></div><p class="ln" style="--w:.82"></p><p class="ln" style="--w:.6"></p>' });
      const wave = card(sc, { x: 68, y: 66, w: 27, cls: 'you', html: '<b>你</b><div class="vbars"></div><span class="said"></span>' });
      const bars = $('.vbars', wave), said = $('.said', wave);
      for (let i = 0; i < 18; i++) bars.appendChild(h('i'));
      let talking = 0;
      sc.onFrame = (g, now) => { const t = now / 1000; $$('i', bars).forEach((b, i) => { b.style.setProperty('--v', (talking ? 0.25 + 0.75 * Math.abs(Math.sin(t * 9 + i * 0.7) * Math.sin(t * 3.3 + i)) : 0.08).toFixed(2)); }); if (talking) sc.orb.hear(0.5 + 0.4 * Math.abs(Math.sin(t * 7))); };
      const youSay = async (txt, ms) => { talking = 1; wave.classList.add('live'); sc.orb.set({ ring: 1 }); await typeInto(said, txt, sc, gen, 14); await sc.wait(ms, gen); talking = 0; wave.classList.remove('live'); };
      // hear
      beat(0);
      await sc.wait(500, gen);
      await youSay('Genie，帮我看看这份行程，第二天会不会太赶？', 400);
      sc.orb.set({ ring: 0.4 }); sc.orb.emote('nod');
      // see: scan the document
      beat(1);
      const r = sc.rect(doc);
      const scanPts = []; for (let x = r.x + 10; x < r.r - 10; x += 6) scanPts.push([x, 0]);
      const scan = { pts: scanPts, col: C.tide, s: 3, a: 0.85 };
      sc.marks.push(scan);
      const t0 = performance.now();
      while (performance.now() - t0 < 1500) { const k = (performance.now() - t0) / 1500; scan.pts.forEach((p) => { p[1] = r.y + 40 + k * (r.h - 60); }); if (!sc.alive(gen)) throw 'stop'; await sleep(16); }
      sc.marks.length = 0;
      const day2 = $$('.itin span', doc)[1];
      const m1 = sc.reticle(sc.rect(day2), C.ion);
      // speak
      beat(2);
      said.textContent = '';
      await sc.say('第二天排了五个地方，从岚山到伏见要一个半小时……', gen, { hold: 400, wait: false });
      await sc.wait(1500, gen);
      // barge-in: the user talks over it, Genie stops at once (full duplex)
      beat(3);
      sc.mist.cut(); sc.orb.hush(); sc.orb.emote('surprise');
      await youSay('那把伏见挪到第三天吧。', 300);
      sc.orb.emote('nod');
      // act
      beat(4);
      sc.orb.set({ mood: 'work', hands: 1 });
      const items = $$('.itin span', doc);
      const a = sc.rect(items[1]), b = sc.rect(items[2]);
      await sc.move(a.cx, a.cy, 600, gen); sc.click();
      sc.unreticle(m1);
      items[1].classList.add('drag');
      await sc.move(b.cx, b.cy, 800, gen);
      items[1].classList.remove('drag'); items[2].classList.add('bump'); sc.click();
      items[2].textContent = '第三天 · 含伏见';
      sc.hidePtr(); sc.orb.set({ mood: 'idle', hands: 0 }); sc.orb.emote('happy');
      await sc.say('挪好了，第二天现在宽松多了。', gen, { hold: 1600 });
      beat(-1);
    };
  }

  /* ================================================================== 3 · wish → live cards */
  function sceneWish(sc) {
    const beats = $$('.feat[data-scene="wish"] .beats li');
    const beat = (i) => beats.forEach((s, k) => s.classList.toggle('on', k === i));
    sc.script = async (gen) => {
      const say = async (t) => { const b = card(sc, { x: 6, y: 80, w: 44, cls: 'ask-line', html: `<b>你</b><span></span>` }); await typeInto($('span', b), t, sc, gen, 20); await sc.wait(500, gen); return b; };
      // 1: a pomodoro widget
      beat(0);
      let q = await say('右下角给我放一个 25 分钟的番茄钟。');
      sc.orb.set({ mood: 'think' }); await sc.wait(900, gen); sc.orb.set({ mood: 'idle' });
      const pomo = card(sc, { x: 70, y: 56, w: 23, cls: 'widget pomo', html: '<svg viewBox="0 0 100 100"><circle cx="50" cy="50" r="42" class="trk"/><circle cx="50" cy="50" r="42" class="arc"/></svg><b>25:00</b><small>专注中</small>' });
      sc.crystal(pomo);
      out(q);
      let sec = 25 * 60; const pb = $('b', pomo), arc = $('.arc', pomo);
      const tick = setInterval(() => { sec--; pb.textContent = `${String(Math.floor(sec / 60)).padStart(2, '0')}:${String(sec % 60).padStart(2, '0')}`; arc.style.strokeDashoffset = (1 - sec / 1500) * 264; }, 120);
      sc.cleanup = () => clearInterval(tick);
      await sc.say('放好了，已经开始计时。', gen, { hold: 1200 });
      // 2: a dashboard from data
      beat(1);
      q = await say('把这季度的营收做成一张看板。');
      sc.orb.set({ mood: 'think' }); await sc.wait(800, gen); sc.orb.set({ mood: 'idle' });
      const dash = card(sc, { x: 5, y: 24, w: 42, cls: 'glass dash', html: '<div class="gc-head"><span class="gc-mark"></span><b>Q3 营收</b><small>刚刚</small></div><div class="gc-num"><strong>128 万</strong><em>▲ 21%</em></div><div class="spark"><svg viewBox="0 0 200 60" preserveAspectRatio="none"><path class="line" d="M0,48 C20,44 30,40 45,42 S70,30 90,32 S120,20 140,22 S170,8 200,6"/><path class="fill" d="M0,48 C20,44 30,40 45,42 S70,30 90,32 S120,20 140,22 S170,8 200,6 L200,60 L0,60 Z"/></svg></div><div class="regions"><span style="--w:.92">华东</span><span style="--w:.6">华南</span><span style="--w:.52">华北</span><span style="--w:.4">西部</span></div>' });
      sc.crystal(dash);
      out(q);
      await sc.say('三月最高，比二月多两成。华东贡献最大。', gen, { hold: 1200 });
      // 3: a one-off animation (fullscreen canvas)
      beat(2);
      q = await say('季度目标达成了，来点庆祝。');
      out(q);
      sc.orb.emote('happy');
      sc.confetti();
      await sc.say('Q3 达成！', gen, { hold: 1400 });
      beat(-1);
    };
    // pixels pour in from the orb and fuse into glass (02 §7.3)
    sc.crystal = (el) => {
      const r = sc.rect(el), [ox, oy] = sc.home(), s = 13, ps = [];
      for (let y = r.y + 5; y < r.b - 2; y += s) for (let x = r.x + 5; x < r.r - 2; x += s)
        ps.push(sc.dust.add({ x: ox, y: oy, tx: x, ty: y, size: 4.2, a: 0, ta: 0.42, glow: 0.35, fill: 'rgba(200,208,255,.8)', col: C.ion, delay: Math.hypot(x - ox, y - oy) * 0.9, k: 150, c: 19, curl: (Math.random() - 0.5) }));
      el.classList.add('forming');
      setTimeout(() => { ps.forEach((p) => { p.die = true; p.ta = 0; }); el.classList.remove('forming'); }, reduce ? 0 : 700 + r.w * 1.5);
    };
    sc.confetti = () => {
      const cols = [C.ion, C.tide, C.orchid, C.ember];
      for (let i = 0; i < 90; i++) {
        const x = sc.W * (0.2 + Math.random() * 0.6), y = sc.H * 0.3;
        sc.dust.add({ x: sc.W / 2, y: sc.H * 0.18, tx: x + (Math.random() - 0.5) * sc.W * 0.5, ty: y + Math.random() * sc.H * 0.6, size: 3 + Math.random() * 3, a: 1, ta: 1,
          glow: 0.8, col: cols[i % 4], k: 24 + Math.random() * 20, c: 6, delay: i * 8, curl: (Math.random() - 0.5) * 3 });
      }
      setTimeout(() => sc.dust.release(), 1800);
    };
  }

  /* ================================================================== 4 · point (⌥) */
  function scenePoint(sc) {
    const beats = $$('.feat[data-scene="point"] .beats li');
    const beat = (i) => beats.forEach((s, k) => s.classList.toggle('on', k === i));
    const keys = $('.feat[data-scene="point"] .keyhint');
    sc.script = async (gen) => {
      const mail = win(sc, { x: 6, y: 24, w: 44, h: 52, title: '邮件 · 收件箱', cls: 'mail',
        body: '<div class="mrow"><b>财务部</b><span>报销单需要你在周五前签字</span></div><div class="mrow"><b>张三</b><span>Q3 简报初稿，麻烦看看</span></div><div class="mrow"><b>李四</b><span>周会改到周四下午三点</span></div><div class="mrow"><b>HR</b><span>年假余额提醒</span></div>' });
      const sheet = win(sc, { x: 55, y: 30, w: 41, h: 46, title: 'Q3 数据.numbers', cls: 'sheet',
        body: '<table><tr><th>区域</th><th>营收</th><th>同比</th></tr><tr><td>华东</td><td>48.6</td><td class="up">+18%</td></tr><tr><td>华南</td><td>31.2</td><td class="up">+9%</td></tr><tr><td>华北</td><td>27.5</td><td class="dn">-4%</td></tr><tr><td>西部</td><td>20.7</td><td class="up">+2%</td></tr></table>' });
      const rows = $$('.mrow', mail), cells = $$('tr', sheet);
      beat(0);
      await sc.wait(500, gen);
      keys.classList.add('down');
      // hover over things; each gets framed
      const r1 = sc.rect(rows[1]);
      await sc.move(r1.cx, r1.cy, 700, gen);
      let m = sc.reticle(r1, C.ion);
      await sc.wait(600, gen);
      const r2 = sc.rect(cells[3]);
      sc.unreticle(m);
      await sc.move(r2.cx, r2.cy, 600, gen);
      m = sc.reticle(r2, C.ion);
      await sc.wait(500, gen);
      // ⇧ pins it as #1, then pick the email as #2
      beat(1);
      keys.classList.add('shift');
      sc.unreticle(m); const p1 = sc.reticle(r2, C.tide, 1); sc.badge(r2, 1);
      sc.orb.emote('nod');
      await sc.wait(500, gen); keys.classList.remove('shift');
      await sc.move(r1.cx, r1.cy, 700, gen);
      keys.classList.add('shift');
      const p2 = sc.reticle(r1, C.tide, 2); sc.badge(r1, 2);
      sc.orb.emote('nod');
      await sc.wait(500, gen); keys.classList.remove('shift', 'down');
      sc.hidePtr();
      // ask about the picked things
      beat(2);
      const q = card(sc, { x: 22, y: 84, w: 56, cls: 'ask-line', html: '<b>你</b><span></span>' });
      await typeInto($('span', q), '1 为什么掉了？顺便回复 2，说我明天看。', sc, gen, 18);
      await sc.wait(400, gen);
      out(q);
      sc.orb.set({ mood: 'think' }); await sc.wait(900, gen); sc.orb.set({ mood: 'idle' });
      beat(3);
      await sc.say('华北同比 -4%，主要是九月两个大客户延期。', gen, { hold: 900 });
      await sc.say('已回复张三：明天看初稿。', gen, { hold: 1200 });
      sc.unreticle(p1); sc.unreticle(p2); sc.badges = [];
      beat(-1);
    };
    sc.badges = [];
    sc.badge = (r, n) => sc.badges.push({ r, n });
    const prev = sc.onFrame;
    sc.onFrame = (g) => {
      for (const b of sc.badges) {
        // the number sits outside the frame, at its top-left corner, never over the content
        const rows = G.bitmap(String(b.n)), c2 = 2.2, bx = b.r.x - 9 - (5 * c2 + 6), by = b.r.y - 4;
        g.fillStyle = 'rgba(8,8,12,.9)'; g.fillRect(bx - 3, by - 3, 5 * c2 + 6, 7 * c2 + 6);
        g.fillStyle = '#5ee6c8';
        for (const [x, y] of G.cells(rows)) g.fillRect(bx + x * c2, by + y * c2, c2 - 0.4, c2 - 0.4);
      }
    };
  }

  /* ================================================================== 5 · hands: do it, or coach */
  function sceneHands(sc) {
    const beats = $$('.feat[data-scene="hands"] .beats li');
    const beat = (i) => beats.forEach((s, k) => s.classList.toggle('on', k === i));
    sc.script = async (gen) => {
      // A: does it — split two windows, then type into a form
      beat(0);
      const w1 = win(sc, { x: 6, y: 28, w: 40, h: 50, title: '文本编辑', cls: 'paper small', body: '<p class="ln" style="--w:.8"></p><p class="ln" style="--w:.6"></p><p class="ln" style="--w:.7"></p>' });
      const w2 = win(sc, { x: 30, y: 36, w: 46, h: 52, title: 'Safari · 经营简报', cls: 'paper small', body: '<p class="ln" style="--w:.9"></p><p class="ln" style="--w:.5"></p>' });
      const q = card(sc, { x: 20, y: 86, w: 60, cls: 'ask-line', html: '<b>你</b><span></span>' });
      await typeInto($('span', q), '把这两个窗口左右分屏。', sc, gen, 18);
      await sc.wait(400, gen); out(q);
      sc.orb.set({ mood: 'work', hands: 1 });
      // ghost hand shows up on the target first (先亮手，再动手)
      const b1 = sc.rect($('.mbar', w1));
      await sc.move(b1.cx, b1.cy, 700, gen);
      sc.ghost(b1);
      await sc.wait(500, gen); sc.click();
      w1.classList.add('tile-l'); w2.classList.add('tile-r');
      await sc.wait(700, gen);
      sc.hidePtr(); sc.orb.set({ mood: 'idle', hands: 0 }); sc.orb.emote('happy');
      await sc.say('左右排好了。', gen, { hold: 900 });
      out(w1); out(w2);
      await sc.wait(500, gen);
      // B: coaches — points, doesn't click
      beat(1);
      const app = win(sc, { x: 10, y: 24, w: 80, h: 64, title: 'Safari', cls: 'browser',
        body: '<div class="tbar"><span class="url">github.com/tankgit/OpenGenie</span><span class="tbtns"><i></i><i></i><i class="plus">+</i></span></div><div class="pagebody"><p class="ln" style="--w:.7"></p><p class="ln" style="--w:.9"></p><p class="ln" style="--w:.5"></p></div>' });
      const q2 = card(sc, { x: 20, y: 86, w: 60, cls: 'ask-line', html: '<b>你</b><span></span>' });
      await typeInto($('span', q2), '新建标签页的按钮在哪？教我一下。', sc, gen, 18);
      await sc.wait(400, gen); out(q2);
      sc.orb.set({ mood: 'think' }); await sc.wait(700, gen); sc.orb.set({ mood: 'idle' });
      const plus = sc.rect($('.plus', app));
      const m = sc.reticle(plus, C.ion);
      sc.arrowTo(plus);
      sc.keycap(plus, '⌘T');
      await sc.say('在地址栏右边这个加号。也可以按 ⌘T。', gen, { hold: 1800 });
      sc.unreticle(m); sc.marks = [];
      beat(2);
      sc.orb.set({ mood: 'confirm' });
      await sc.say('要我替你点一下吗？', gen, { hold: 2200, wait: false });
      await sc.wait(800, gen);
      const chips = sc.chipsShow([{ label: '我自己来', primary: true }, { label: '你来' }], gen);
      await sc.wait(900, gen);
      const c0 = sc.rect(chips[0]); await sc.move(c0.cx, c0.cy, 600, gen); sc.click();
      chips[0].classList.add('picked'); chips[1].classList.add('fade');
      sc.orb.set({ mood: 'idle' }); sc.orb.emote('happy'); await sc.wait(400, gen); sc.chipsHide();
      await sc.move(plus.cx, plus.cy, 700, gen); sc.click();
      $('.tbtns', app).insertAdjacentHTML('beforebegin', '<span class="tab2">新标签页</span>');
      await sc.say('对，就是这样。', gen, { hold: 1200 });
      beat(-1);
    };
    sc.ghost = (r) => { const pts = G.cells(['X......', 'XX.....', 'XXX....', 'XXXX...', 'XXXXX..', 'XXXXXX.', 'XXXX...', 'XX.XX..']); const cs = 3.2; sc.marks.push({ pts: pts.map(([x, y]) => [r.cx + 14 + x * cs, r.cy - 4 + y * cs]), col: C.tide, s: cs - 0.4, a: 0.9 }); setTimeout(() => sc.marks.pop(), 900); };
    sc.arrowTo = (r) => { const pts = []; const cx = r.x - 10, cy = r.cy; for (let i = 0; i < 4; i++) { pts.push([cx - i * 5, cy - i * 5]); if (i) pts.push([cx - i * 5, cy + i * 5]); } for (let i = 1; i < 6; i++) pts.push([cx - 10 - i * 5, cy]); sc.marks.push({ pts, col: C.ion, s: 3.2, a: 0.95 }); };
    sc.keycap = (r, txt) => { const rows = G.bitmap(txt), cs = 3, gw = rows[0].length * cs, bx = r.r - gw - 4, by = r.b + 22, pts = []; const L = bx - 8, T = by - 8, R = bx + gw + 8, B = by + 7 * cs + 8; for (let x = L; x <= R; x += 5) { pts.push([x, T]); pts.push([x, B]); } for (let y = T + 5; y < B; y += 5) { pts.push([L, y]); pts.push([R, y]); } for (const [x, y] of G.cells(rows)) pts.push([bx + x * cs, by + y * cs]); sc.marks.push({ pts, col: C.ion, s: 2.6, a: 0.95 }); };
  }

  /* ================================================================== 6 · it learns: memory, rules, persona */
  function sceneSelf(sc) {
    const beats = $$('.feat[data-scene="self"] .beats li');
    const beat = (i) => beats.forEach((s, k) => s.classList.toggle('on', k === i));
    sc.script = async (gen) => {
      const mem = card(sc, { x: 60, y: 22, w: 35, cls: 'glass memo', html: '<div class="gc-head"><span class="gc-mark"></span><b>它记得的</b><small class="cnt">3 条</small></div><ul class="mems"><li>你喜欢拍夜景和星空</li><li>早上不排会</li><li>文档默认用中文</li></ul>' });
      const persona = card(sc, { x: 6, y: 22, w: 46, cls: 'glass persona', html: '<div class="gc-head"><span class="gc-mark"></span><b>名字与人设</b></div><div class="pfield"><span>名字</span><b class="nm">Genie</b></div><div class="pfield"><span>话量</span><i class="slider"><u style="--v:.5"></u></i></div><div class="pfield"><span>约定</span><em class="rule">有后果的事先问我</em></div>' });
      const list = $('.mems', mem), cnt = $('.cnt', mem);
      const userSay = async (t) => { const b = card(sc, { x: 6, y: 80, w: 50, cls: 'ask-line', html: '<b>你</b><span></span>' }); await typeInto($('span', b), t, sc, gen, 20); await sc.wait(450, gen); out(b); };
      // remember
      beat(0);
      await sc.wait(500, gen);
      await userSay('记住：我对花生过敏。');
      sc.orb.emote('nod');
      const li = h('li', 'new', '对花生过敏'); list.prepend(li);
      sc.gulp(sc.rect(li)); cnt.textContent = '4 条';
      await sc.say('记住了。', gen, { hold: 800 });
      // uses it later
      beat(1);
      await userSay('中午附近吃点什么？');
      sc.orb.set({ mood: 'think' }); await sc.wait(700, gen); sc.orb.set({ mood: 'idle' });
      li.classList.add('glow');
      await sc.say('街角那家越南粉不错，我让他们不放花生。', gen, { hold: 1200 });
      li.classList.remove('glow');
      // rules and persona are yours to change
      beat(2);
      await userSay('以后叫你小精，说话再简短点。');
      const nm = $('.nm', persona), sl = $('.slider u', persona);
      nm.classList.add('edit'); await typeInto(nm, '小精', sc, gen, 6); nm.classList.remove('edit');
      sl.style.setProperty('--v', '.18');
      sc.orb.emote('proud');
      await sc.say('好。', gen, { hold: 1200 });
      // correct by voice
      beat(3);
      await userSay('改记忆：其实早上可以排会了。');
      const old = $$('li', list).find((e) => e.textContent.includes('早上'));
      if (old) { old.classList.add('strike'); await sc.wait(500, gen); old.textContent = '早上可以排会'; old.classList.remove('strike'); old.classList.add('new'); }
      await sc.say('改好了。', gen, { hold: 1400 });
      beat(-1);
    };
    sc.gulp = (r) => { const [ox, oy] = sc.home(); for (let i = 0; i < 18; i++) sc.dust.add({ x: r.x + Math.random() * r.w, y: r.y + Math.random() * r.h, tx: ox, ty: oy, size: 3, a: 0.9, ta: 0, glow: 0.8, col: [C.ion, C.tide, C.orchid][i % 3], k: 60, c: 12, delay: i * 25, die: true }); setTimeout(() => sc.orb.emote('happy'), 600); };
  }

  /* ================================================================== the light pipe between a source and Genie */
  function packets(sc) {
    sc.packet = (from, label, back = false) => new Promise((res) => {
      const [ox, oy] = sc.home();
      const a = [from.cx, from.y], b = [ox, oy + sc.cell * 3];
      const [p0, p1] = back ? [b, a] : [a, b];
      const col = back ? C.tide : C.ion;
      const tag = h('span', 'ptag', label); sc.desk.appendChild(tag);
      const t0 = performance.now(), dur = reduce ? 1 : 900;
      const pts = [];
      sc.marks.push({ pts, col, s: 3.2, a: 0.95 });
      const step = () => {
        const k = ease((performance.now() - t0) / dur);
        const cx = (p0[0] + p1[0]) / 2, cy = Math.min(p0[1], p1[1]) - 30;
        const at = (u) => { const v = 1 - u; return [v * v * p0[0] + 2 * v * u * cx + u * u * p1[0], v * v * p0[1] + 2 * v * u * cy + u * u * p1[1]]; };
        pts.length = 0; for (let j = 0; j < 5; j++) { const u = clamp(k - j * 0.04, 0, 1); pts.push(at(u)); }
        const [tx, ty] = at(k); tag.style.transform = `translate(${tx + 8}px, ${ty - 22}px)`;
        if (k < 1 && sc.running) requestAnimationFrame(step);
        else { const i = sc.marks.findIndex((m) => m.pts === pts); if (i >= 0) sc.marks.splice(i, 1); tag.remove(); res(); }
      };
      step();
    });
  }

  /* ================================================================== wire up */
  const builders = { connect: sceneConnect, duplex: sceneDuplex, wish: sceneWish, point: scenePoint, hands: sceneHands, self: sceneSelf };
  const scenes = $$('.scene').map((root) => {
    const sc = new Scene(root);
    packets(sc);
    builders[root.dataset.scene](sc);
    const resetBase = sc.reset.bind(sc);
    sc.reset = () => { if (sc.cleanup) { sc.cleanup(); sc.cleanup = null; } resetBase(); };
    return sc;
  });
  const io = new IntersectionObserver((es) => es.forEach((e) => {
    const sc = scenes.find((s) => s.root === e.target);
    if (!sc) return;
    sc.visible = e.isIntersecting;
    if (e.isIntersecting) sc.start(); else { sc.stop(); sc.reset(); }
  }), { threshold: 0.35 });
  scenes.forEach((s) => io.observe(s.root));
  // replay buttons
  $$('.feat .replay2').forEach((b) => b.addEventListener('click', () => { const sc = scenes.find((s) => s.root === b.closest('.feat').querySelector('.scene')); if (sc) { sc.stop(); setTimeout(() => sc.start(), 60); } }));

  let last = performance.now();
  function frame(now) {
    const dt = Math.min(0.05, (now - last) / 1000); last = now;
    for (const sc of scenes) if (sc.visible) sc.frame(now, dt);
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
  window.__scenes = scenes;
})();
