'use strict';
/* 第一次见面 (docs/07 · 欢迎引导): the first run, walked through with Genie itself.
   The settings page's own orb comes to the middle and talks you through what it needs, one thing at a time — a
   name, a brain (an LLM key), a voice (the realtime model), its senses (the three macOS permissions, asked one by one
   instead of all at once at launch), a colour — and each step is tested for real before it moves on. At the end the
   window folds into the orb on the desktop, which says hello and waits for the first real request.
   Loaded after settings.js and uses its helpers (h, call, Orb, S, val, loadCfg, setApp, toast, px …). */

const Welcome = (() => {
  let root = null, orbHome = null, step = 0, timer = 0, typing = 0;
  let speechEl, cardEl, dotsEl, backBtn, skipBtn;
  const state = { asked: {}, wanted: { name: '', assistant: '' }, voiceSkipped: false, brainOK: false, voiceOK: false };

  /* ---------------------------------------------------------------- speaking: the line under the orb */
  function speak(text, { tone = '' } = {}) {
    clearInterval(typing);
    speechEl.className = 'wl-say' + (tone ? ' ' + tone : '');
    speechEl.innerHTML = '';
    const chars = Array.from(String(text || ''));
    const spans = chars.map((c) => { const s = h('span', null, c); speechEl.append(s); return s; });
    let i = 0;
    typing = setInterval(() => {
      if (i >= spans.length) { clearInterval(typing); return; }
      spans[i++].classList.add('on');
    }, 38);
    Orb.talk(text, Math.max(0.8, chars.length * 0.038 + 0.3));
  }
  const pulse = (emote) => { Orb.emote(emote); call('app.orb', { emote }).catch(() => {}); };   // both orbs react

  /* ---------------------------------------------------------------- the card: one step at a time */
  function show(nodes, { wide } = {}) {
    const old = cardEl.querySelector('.wl-step');
    const next = h('div', { class: 'wl-step in' }, nodes);
    const from = cardEl.offsetHeight;
    if (old) { old.classList.add('out'); setTimeout(() => old.remove(), 260); }
    cardEl.classList.toggle('wide', !!wide);
    cardEl.append(next);
    glide(from, next.offsetHeight + 44);   // the card glides to its new height instead of jumping
    setTimeout(() => next.classList.remove('in'), 30);
    const f = next.querySelector('input:not([type=hidden])');
    if (f) setTimeout(() => f.focus(), 360);
  }
  /* From one height to another, then back to auto. Not tied to animation frames (a covered window pauses those). */
  let glideT = 0;
  function glide(from, to) {
    clearTimeout(glideT);
    cardEl.style.height = from + 'px';
    void cardEl.offsetHeight;   // commit the start, so the change below animates
    cardEl.style.height = to + 'px';
    const done = () => { cardEl.style.height = ''; cardEl.removeEventListener('transitionend', onEnd); };
    const onEnd = (e) => { if (e.target === cardEl && e.propertyName === 'height') done(); };
    cardEl.addEventListener('transitionend', onEnd);
    glideT = setTimeout(done, 560);
  }
  function grow() {   // the content inside a step changed size: keep the glide
    const s = cardEl.querySelector('.wl-step:not(.out)');
    const from = cardEl.offsetHeight;
    cardEl.style.height = '';
    const to = (s ? s.offsetHeight : 0) + 44;
    glide(from, to);
  }
  function paintDots() {
    dotsEl.innerHTML = '';
    STEPS.forEach((s, i) => dotsEl.append(h('i', { class: i < step ? 'done' : i === step ? 'now' : '', title: s.title })));
    backBtn.style.visibility = step > 0 && step < STEPS.length - 1 ? 'visible' : 'hidden';
    skipBtn.style.visibility = step < STEPS.length - 1 ? 'visible' : 'hidden';
  }
  function go(i) {
    step = clamp(i, 0, STEPS.length - 1);
    paintDots();
    syncOrb();
    STEPS[step].run();
  }
  const next = () => go(step + 1);

  const field = (label, input, hint) => h('label', { class: 'wl-field' }, h('span', { class: 'wl-lab' }, label), input, hint ? h('span', { class: 'wl-hint', html: hint }) : null);
  const input = (attrs) => {
    const i = watchFocus(h('input', { class: 'wl-in', spellcheck: 'false', autocomplete: 'off', ...attrs }));
    return i;
  };
  const button = (text, onclick, cls = '') => h('button', { class: 'wl-btn ' + cls, onclick }, text);
  const result = () => h('div', { class: 'wl-res' });
  function setResult(el, ok, text) {
    el.className = 'wl-res ' + (ok === null ? 'busy' : ok ? 'ok' : 'bad');
    el.innerHTML = '';
    el.append(h('i', { class: 'dot ' + (ok === null ? 'busy' : ok ? 'ok' : 'bad') }), h('span', null, text));
    grow();
  }
  /** Run a core call when the core is up; wait (and say so) while it is still waking. */
  async function core() {
    if (S.core.connected) return true;
    speak('我还在醒来……再等我几秒。');
    for (let i = 0; i < 60 && !S.core.connected; i++) await new Promise((r) => setTimeout(r, 500));
    return S.core.connected;
  }
  const secretSet = (k) => !!(S.cfg && S.cfg.secrets && S.cfg.secrets[k]);

  /* ---------------------------------------------------------------- 1 · hello */
  function hello() {
    pulse('hello');
    const nm = name();
    speak(`你好，我是 ${nm}。我住在你的屏幕上：看得见、听得见，也能替你动手。花两分钟，把我叫醒吧。`);
    const you = input({ placeholder: '比如 小刘', value: state.wanted.name });
    const me = input({ placeholder: nm, value: state.wanted.assistant && state.wanted.assistant !== nm ? state.wanted.assistant : '' });
    you.addEventListener('input', () => { if (you.value.trim().length === 1) Orb.emote('look'); });
    const go1 = async () => {
      state.wanted.name = you.value.trim();
      state.wanted.assistant = me.value.trim();
      if (state.wanted.name) { Orb.emote('happy'); speak(`好的，${state.wanted.name}。`); }
      next();
    };
    [you, me].forEach((i) => i.addEventListener('keydown', (e) => { if (e.key === 'Enter') go1(); }));
    show([
      h('div', { class: 'wl-title' }, '先认识一下'),
      h('p', { class:'wl-hint' }, 'OpenGenie 由 Tank（@tankgit）个人开发。'),
      h('div', { class: 'wl-row2' }, field('怎么称呼你？', you, '它会记住，以后这样叫你。'), field('想叫我什么？', me, `不填就叫 ${esc(nm)}。`)),
      h('div', { class: 'wl-acts' }, h('span', { class: 'grow' }), button('开始', go1, 'pri')),
    ]);
  }

  /* ---------------------------------------------------------------- 2 · the brain */
  function brain() {
    speak('后台模型负责规划和操作电脑。只想试试语音聊天，也可以稍后配置。');
    const protocol = h('select', { class:'wl-in', 'aria-label':'后台接口协议' },
      ...brainProtocols.map(([value, title]) => h('option', {value}, title)));
    protocol.value = val('brain.protocol') || 'anthropic';
    const hint = h('div', {class:'wl-note'}, brainEndpointHint(protocol.value));
    const has = secretSet('brain.api_key');
    const key = input({ type: 'password', placeholder: has ? `已保存：${val('brain.api_key') || '••••'}（留空就用它）` : '粘贴 API Key' });
    const url = input({ value: val('brain.base_url') || '', placeholder: 'https://…' });
    const model = input({ value: val('brain.model') || '', placeholder: '模型名', list: 'wl-models' });
    const models = h('datalist', { id: 'wl-models' });
    const adv = h('div', { class: 'wl-adv on' }, h('div', { class: 'wl-row2' }, field('服务根地址', url), field('模型 ID', model, '<span class="wl-link">列出可用的模型</span>')), models);
    protocol.onchange = () => {
      hint.textContent = brainEndpointHint(protocol.value);
      models.replaceChildren();
      res.textContent = '';
    };
    adv.querySelector('.wl-link').onclick = async () => {
      if (!(await core())) return;
      try {
        if (!key.value.trim() && !sameEndpoint(val('brain.base_url'), url.value.trim())) { toast('请先填入新服务的 Key'); return; }
        const v = { 'brain.protocol': protocol.value, 'brain.base_url': url.value.trim() }; if (key.value.trim()) v['brain.api_key'] = key.value.trim();
        const r = await call('settings.models', { values: v });
        models.innerHTML = ''; (r.models || []).forEach((m) => models.append(h('option', { value: m })));
        toast(r.error || (r.models?.length ? `找到 ${r.models.length} 个模型` : '请直接填写模型 ID')); model.focus();
      } catch (e) { toast(errText(e), 'bad'); }
    };
    const res = result();
    const test = async () => {
      const values = {};
      if (key.value.trim()) values['brain.api_key'] = key.value.trim();
      values['brain.protocol'] = protocol.value;
      values['brain.base_url'] = url.value.trim(); values['brain.model'] = model.value.trim();
      if (!url.value.trim() || !model.value.trim()) return setResult(res, false, '请填写服务根地址和模型 ID');
      if (!key.value.trim() && !sameEndpoint(val('brain.base_url'), url.value.trim())) return setResult(res, false, '请填写新服务的 API Key');
      if (!values['brain.api_key'] && !has) { setResult(res, false, '先把 API Key 粘进来'); Orb.emote('tilt'); key.focus(); return; }
      if (!(await core())) { setResult(res, false, '大脑进程还没起来：等一会儿再试，或者重开一次 OpenGenie'); return; }
      setResult(res, null, '在想……'); Orb.busy(true); speak('我试着想一下……');
      let r;
      try { r = await call('settings.test', { target: 'brain', values }); } catch (e) { r = { ok: false, detail: errText(e) }; }
      Orb.busy(false);
      if (!r.ok) { setResult(res, false, r.detail || '没连上'); pulse('shake'); speak('没连上。看看 Key 对不对，或者换个接口地址。', { tone: 'warn' }); return; }
      try { if (Object.keys(values).length) await call('settings.set', { values }); await loadCfg(); } catch (e) { setResult(res, false, errText(e)); return; }
      state.brainOK = true;
      setResult(res, true, `通了 · ${r.detail || ''}${r.ms ? ` · ${r.ms} ms` : ''}`);
      pulse('happy'); speak('通了，我能想事情了。');
      setTimeout(() => { if (STEPS[step] === STEPS[1]) next(); }, 1500);
    };
    key.addEventListener('keydown', (e) => { if (e.key === 'Enter') test(); });
    show([
      h('div', { class: 'wl-title' }, px('brain', '#C48BFF', 16), '大脑 · 想与做'),
      h('div', {class:'wl-note'}, '电脑操作需要流式工具调用，发送截图还需支持图像输入。'),
      field('接口协议', protocol), hint,
      adv, field('后台 API Key', key, '使用上述服务的密钥。连接测试会发送一条简短文本。'),
      h('div', { class: 'wl-acts' }, button('稍后设置', next, 'ghost'), h('span', { class: 'grow' }), button('连上试试', test, 'pri')),
      res,
    ]);
    if (has && state.brainOK) setResult(res, true, '已经连好了');
  }

  /* ---------------------------------------------------------------- 3 · the voice */
  function voice() {
    const live = (fst().state === 'live');
    speak(live ? '我的嗓子和耳朵已经连好了。' : '再给我一副嗓子和耳朵：实时语音模型。有了它，你直接开口跟我说就行。');
    const protocol = h('select', { class:'wl-in', 'aria-label':'实时协议' },
      ...voiceProtocols.map(([value, title]) => h('option', {value}, title)));
    protocol.value = val('front.realtime_protocol') || 'auto';
    const url = input({ value: val('front.url') || '', placeholder: voiceEndpointExample });
    const hasKey = secretSet('front.api_key');
    const key = input({ type: 'password', placeholder: hasKey ? `已保存：${val('front.api_key') || '••••'}` : '粘贴语音模型的 API Key' });
    const res = result();
    const test = async () => {
      const values = {};
      values['front.realtime_protocol'] = protocol.value;
      if (url.value.trim()) values['front.url'] = url.value.trim();
      if (key.value.trim()) values['front.api_key'] = key.value.trim();
      if (!key.value.trim() && hasKey && !sameEndpoint(val('front.url'), url.value.trim())) values['front.api_key'] = '';
      if (!values['front.url']) { setResult(res, false, '先填实时接口地址'); Orb.emote('tilt'); url.focus(); return; }
      if (!(await core())) { setResult(res, false, '大脑进程还没起来：等一会儿再试'); return; }
      setResult(res, null, '在连……'); Orb.busy(true);
      let r;
      try { r = await call('settings.test', { target: 'front', values }); } catch (e) { r = { ok: false, detail: errText(e) }; }
      Orb.busy(false);
      if (!r.ok) { setResult(res, false, r.detail || '没连上'); pulse('shake'); speak('没连上这个接口。地址和 Key 再看一眼？', { tone: 'warn' }); return; }
      try { if (Object.keys(values).length) await call('settings.set', { values: { ...values, 'front.enabled': true } }); await loadCfg(); } catch (e) { setResult(res, false, errText(e)); return; }
      state.voiceOK = true; state.voiceSkipped = false;
      setResult(res, true, `通了 · ${r.detail || ''}`);
      pulse('happy'); speak('听得见你了。语音会话我在后台接上。');
      setTimeout(() => { if (STEPS[step] === STEPS[2]) next(); }, 1600);
    };
    url.addEventListener('keydown', (e) => { if (e.key === 'Enter') test(); });
    key.addEventListener('keydown', (e) => { if (e.key === 'Enter') test(); });
    show([
      h('div', { class: 'wl-title' }, px('wave', '#5EE6C8', 16), '声音 · 听与说'),
      field('实时协议', protocol, '自动模式下，本机用 MAP，远程用托管协议。远程自部署请选择 MAP。'),
      voiceSetup(() => {
        protocol.value = 'auto'; url.value = localVoiceExample; key.value = ''; url.focus();
        url.setSelectionRange(url.value.indexOf('YOUR_MODEL_ID'), url.value.length);
      }),
      field('实时 WebSocket 地址', url, '自部署先启动 Realtime Server，按实际主机、端口和模型 ID 修改示例。'),
      field('语音 API Key', key, '填自己的服务密钥。本机未启用鉴权时可留空。'),
      h('div', { class: 'wl-acts' },
        button('先跳过，我打字', () => { state.voiceSkipped = true; Orb.emote('nod'); speak('好，先打字。以后在「听与说」里随时能加上。'); setTimeout(next, 900); }, 'ghost'),
        h('span', { class: 'grow' }),
        live ? button('继续', next, 'ghost') : null, button('连上试试', test, 'pri')),
      res,
    ]);
    if (live) setResult(res, true, `已经连好了 · ${fst().model || ''}`);
  }

  /* ---------------------------------------------------------------- Permissions */
  const SENSES = [
    { k: 'mic', glyph: 'hear', t: '听', n: '麦克风', d: '听见你说话。', ok: (p) => p.mic === 'granted' },
    { k: 'screen', glyph: 'see', t: '看', n: '屏幕录制', d: '看见屏幕，知道你指的是哪个。打开后可能要重开一次 OpenGenie 才生效。', ok: (p) => !!p.screen },
    { k: 'ax', glyph: 'act', t: '做', n: '辅助功能', d: '读懂界面、替你点击和输入。', ok: (p) => !!p.ax },
  ];
  function transcription() {
    speak('要把说过的话转成文字，可以另接一个转写服务。跳过也能实时对话。');
    const url = input({ value: val('asr.url') || '', placeholder: 'https://…' });
    const model = input({ value: val('asr.model') || '', placeholder: '转写模型 ID' });
    const id = input({ type: 'number', value: val('asr.service') ?? 3, min: 0, max: 9999 });
    const key = input({ type: 'password', placeholder: secretSet('asr.api_key') ? '已保存，留空沿用' : '转写服务的 Bearer 密钥' });
    const format = h('select', {class:'wl-in'}, h('option', {value:'transcriptions'}, 'file + model'), h('option', {value:'service'}, 'audio + service_id'));
    format.value = val('asr.format') || 'transcriptions';
    const second = h('div', {class:'wl-row2'}), hint = h('div', {class:'wl-hint'}), res = result();
    const renderInput = () => {
      const legacy = format.value === 'service';
      second.replaceChildren(field('接口协议', format), legacy ? field('服务编号', id) : field('模型 ID', model));
      hint.textContent = legacy ? '请求 /api/v1/asr/transcriptions，响应需含 data.text。' : '请求 /v1/audio/transcriptions，响应需含 text。';
    };
    format.onchange = renderInput; renderInput();
    const test = async () => {
      const values = {'asr.url':url.value.trim(), 'asr.format':format.value};
      if (format.value === 'service') values['asr.service'] = id.value;
      else values['asr.model'] = model.value.trim();
      if (key.value.trim()) values['asr.api_key'] = key.value.trim();
      else if (!sameEndpoint(val('asr.url'), url.value.trim())) return setResult(res, false, '请填写新服务的密钥');
      if (!(await core())) return setResult(res, false, '后台尚未连接');
      try {
        setResult(res, null, '正在测试半秒静音…');
        const r = await call('settings.test', {target:'asr', values});
        if (!r.ok) return setResult(res, false, r.detail);
        await call('settings.set', {values}); await loadCfg();
        if (STEPS[step].title === '转写') next();
      } catch (e) { setResult(res, false, errText(e)); }
    };
    show([
      h('div', {class:'wl-title'}, px('ear','#7C8CFF',16), '语音转写 ASR · 可选'),
      field('服务根地址',url), second, hint,
      field('ASR API Key',key,'启用后会把语音片段发给该服务。可在「听与说」里清除密钥停用。'),
      h('div',{class:'wl-acts'},button('跳过',next,'ghost'), h('span',{class:'grow'}),button('测试并保存',test,'pri')), res,
    ]);
  }

  function senses() {
    speak('接下来开几个感官。每个都会弹出系统的确认，我们一个一个来。');
    const rows = SENSES.map((s) => {
      const btn = button('允许', async () => {
        state.asked[s.k] = true;
        paint();
        Orb.look(btn, 2500);
        try { await call('app.permit', { target: s.k }); } catch (e) { toast(errText(e), 'bad'); }
      }, 'pri sm');
      const st = h('span', { class: 'wl-perm-st' });
      const row = h('div', { class: 'wl-perm' }, h('div', { class: 'wl-perm-ic' }, px(s.glyph, '#ECECF6', 18)),
        h('div', { class: 'wl-perm-tx' }, h('b', null, `${s.t} · ${s.n}`), h('span', null, s.d)), st, btn);
      return { s, row, btn, st, was: null };
    });
    const paint = () => {
      const p = (S.app || {}).permissions || {};
      rows.forEach((r) => {
        const ok = r.s.ok(p);
        if (r.was === false && ok) { pulse(r.s.k === 'mic' ? 'surprise' : 'happy'); speak(`「${r.s.t}」好了。`); }
        r.was = ok;
        r.row.classList.toggle('ok', ok);
        r.btn.style.display = ok ? 'none' : '';
        r.btn.textContent = state.asked[r.s.k] ? '再打开一次' : '允许';
        r.st.textContent = ok ? '✓ 已允许' : state.asked[r.s.k] ? '等你在系统里打开…' : '';
        r.st.className = 'wl-perm-st' + (ok ? ' ok' : state.asked[r.s.k] ? ' wait' : '');
      });
      const all = rows.every((r) => r.s.ok(p));
      cont.textContent = all ? '继续' : '先这样，继续';
      cont.classList.toggle('pri', all);
    };
    const cont = button('先这样，继续', next, '');
    show([
      h('div', { class: 'wl-title' }, px('senses', '#FFB48A', 16), '感官 · 系统权限'),
      h('div', { class: 'wl-perms' }, rows.map((r) => r.row)),
      h('div', { class: 'wl-note' }, '「说」不需要权限。哪个不想开都可以跳过，以后在 设置 › 感官与手势 里再开。'),
      h('div', { class: 'wl-acts' }, h('span', { class: 'grow' }), cont),
    ], { wide: true });
    paint();
    tick = async () => { try { S.app = await call('app.get'); } catch (e) { /* ignore */ } paint(); };
  }

  /* ---------------------------------------------------------------- 5 · a colour */
  function look() {
    speak('最后挑个颜色。桌面上的我也会跟着换。');
    const grid = h('div', { class: 'wl-themes' });
    const paint = () => {
      grid.innerHTML = '';
      const a = S.app || {}, cur = a.theme || 'starlight';
      (a.themes || []).forEach((t) => grid.append(h('button', { class: 'wl-theme' + (t.id === cur ? ' on' : ''), title: t.name, onclick: async () => {
        if (await setApp('theme', t.id, 'happy')) { call('app.orb', { emote: 'happy' }).catch(() => {}); speak(`${t.name}。好看。`); paint(); }
      } }, h('span', { class: 'th-orb', style: `--c:${t.ion};--h:${t.orchid}` }), h('span', { class: 'th-n' }, t.name))));
    };
    paint();
    show([
      h('div', { class: 'wl-title' }, px('look', '#C48BFF', 16), '样子 · 形象'),
      grid,
      h('div', { class: 'wl-note' }, '待机小动作、字幕底色这些，以后在 设置 › 形象 里慢慢调。'),
      h('div', { class: 'wl-acts' }, h('span', { class: 'grow' }), button('就它了', next, 'pri')),
    ], { wide: true });
  }

  /* ---------------------------------------------------------------- 6 · ready */
  function ready() {
    const p = (S.app || {}).permissions || {};
    const voiceOn = state.voiceOK || fst().state === 'live';
    const hasBrain = state.brainOK || !!bst().configured;
    speak(hasBrain || voiceOn ? '设置已保存。点一下桌面上的光球，就可以打字给我。' : '还没有连接模型。随时可以从设置里接入语音或后台模型。');
    pulse('proud');
    const way = (keys, t, d) => h('div', { class: 'wl-way' }, h('div', { class: 'wl-keys' }, keys.map((k) => h('kbd', null, k))), h('div', null, h('b', null, t), h('span', null, d)));
    const relaunch = state.asked.screen && !p.screen;
    show([
      h('div', { class: 'wl-title' }, '怎么叫我'),
      h('div', { class: 'wl-ways' },
        voiceOn ? way(['说'], '直接开口', hasBrain ? '试试说“打开计算器”。' : '先试试语音聊天。电脑操作还需要在「想与做」配置后台模型。') : null,
        way(['点', '光球'], '点一下我', '屏幕上方的小光球：点一下就能打字给我。'),
        way(['⌥', '按住'], '指着问', '按住 Option，指着屏幕上的东西，再问“这是什么？”'),
        way(['悬停'], '我的四个开关', '鼠标停在光球上：听 · 说 · 看 · 做，随时关掉哪个。')),
      relaunch ? h('div', { class: 'wl-note warn' }, '「看」要重开一次才生效。', h('span', { class: 'wl-link', onclick: () => call('app.relaunch').catch((e) => toast(errText(e), 'bad')) }, '现在重开')) : null,
      h('div', { class: 'wl-acts' }, h('span', { class: 'muted' }, '设置随时在菜单栏的光球图标里。'), h('span', { class: 'grow' }), button('开始用', finish, 'pri big')),
    ], { wide: true });
  }

  let tick = null;
  const STEPS = [
    { title: '认识一下', run: () => { tick = null; hello(); } },
    { title: '大脑', run: () => { tick = null; brain(); } },
    { title: '声音', run: () => { tick = null; voice(); } },
    { title: '转写', run: () => { tick = null; transcription(); } },
    { title: '感官', run: () => { tick = null; senses(); } },
    { title: '样子', run: () => { tick = null; look(); } },
    { title: '开始', run: () => { tick = null; ready(); } },
  ];

  /* ---------------------------------------------------------------- in and out */
  async function applyNames() {
    if (!(await core())) return;
    const { name: you, assistant } = state.wanted;
    try {
      if (assistant && assistant !== name()) await call('settings.set', { values: { 'assistant.name': assistant } });
      if (you) await call('memory.add', { text: `用户希望被称呼为「${you}」` });
      await loadCfg();
    } catch (e) { /* not fatal: it can be set later */ }
  }

  function start() {
    if (root) return;
    document.body.classList.add('welcome');
    if (S.sheet) closeSheet();
    Field.threads(false);
    const cv = $('#orb');
    orbHome = cv ? { parent: cv.parentNode, next: cv.nextSibling } : null;
    speechEl = h('div', { class: 'wl-say' });
    cardEl = h('div', { class: 'wl-card' });
    dotsEl = h('div', { class: 'wl-dots' });
    backBtn = h('button', { class: 'wl-nav', onclick: () => { Orb.emote('nod'); go(step - 1); } }, '上一步');
    skipBtn = h('button', { class: 'wl-nav', onclick: skip }, '跳过，我自己设置');
    const slot = h('div', { class: 'wl-orb' });
    root = h('div', { class: 'wl', id: 'welcome' }, slot, speechEl, cardEl, h('div', { class: 'wl-foot' }, backBtn, dotsEl, skipBtn));
    document.body.append(root);
    if (cv) slot.append(cv);
    requestAnimationFrame(() => root.classList.add('on'));
    step = 0;
    setTimeout(() => go(0), 420);
    clearInterval(timer);
    timer = setInterval(() => { if (tick) tick(); }, 1100);
  }

  function close() {
    clearInterval(timer); clearInterval(typing); tick = null;
    const cv = $('#orb');
    if (cv && orbHome) orbHome.parent.insertBefore(cv, orbHome.next);
    if (root) { root.remove(); root = null; }
    document.body.classList.remove('welcome');
    Field.threads(true);
    refreshBinds(); renderChrome();
  }

  async function finish() {
    await applyNames();
    root.classList.add('leaving');
    try { await call('app.welcomeDone', { voice: !!(state.voiceOK || fst().state === 'live'), name: state.wanted.name || '' }); } catch (e) { /* the browser mock */ }
    setTimeout(close, 900);
  }

  async function skip() {
    const r = await call('app.confirm', { title: '跳过欢迎引导？', message: '之后可从设置配置后台模型、语音、转写和权限。菜单栏光球 › 欢迎引导 可以再走一遍。', ok: '跳过' });
    if (!r.ok) return;
    await applyNames();
    try { await call('app.welcomeDone', { stay: true }); } catch (e) { /* mock */ }
    Orb.emote('nod');
    close();
  }

  /** How the orb looks meanwhile: awake and whole while it introduces itself; from the senses step on, the real
      permissions — so granting the microphone visibly opens its ears, screen recording its eyes. */
  function orb() {
    const a = S.app || {}, p = a.permissions || {};
    const real = step >= 3;
    return { mood: S.core.connected ? (fst().state === 'live' ? 'live' : 'idle') : 'idle', voice: true, hands: true,
      screen: real ? !!p.screen : true, mic: real ? p.mic === 'granted' : true, ax: real ? !!p.ax : true, confirmAll: false, actDirect: false };
  }

  return { start, orb, get active() { return !!root; } };
})();
window.Welcome = Welcome;
window.Settings.welcome = () => Welcome.start();   // the app opens the walk-through (first run, or the menu)
