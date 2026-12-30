'use strict';
/* Browser-only mock of the app + genie-core settings API (docs/07), for designing settings.html without the app. */
window.Mock = (() => {
  const D = {
    'assistant.name': 'Genie', 'brain.protocol': 'anthropic', 'brain.base_url': '', 'brain.api_key': '', 'brain.model': '',
    'brain.thinking': 'disabled', 'brain.thinking_budget': 2048, 'brain.temperature': 0.3, 'brain.max_tokens': 4096, 'brain.max_steps': 30,
    'brain.timeout': 90, 'brain.max_retries': 2, 'brain.context_screenshot': true, 'front.enabled': true, 'front.url': '', 'front.api_key': '',
    'front.realtime_protocol': 'auto', 'front.mode': 'omni', 'front.cua_mode':'explore', 'front.cua_screenshot':'always', 'asr.format':'transcriptions', 'asr.model':'', 'front.layout': 'task_only', 'front.profile_id': '', 'front.protocol_version': '', 'front.decoding_policy': 'constrained_decoding',
    'front.voice': '', 'front.ref_audio': '', 'front.frame_max_dim': 1280, 'front.frame_quality': 0.6, 'front.vad_db': -38, 'front.end_silence': 0.7,
    'front.max_backlog': 6, 'front.sleep_when_deaf': true, 'asr.url': '', 'asr.api_key': '', 'asr.service': 3, 'behavior.language': 'auto',
    'behavior.verbosity': 'brief', 'behavior.only_when_called': false, 'behavior.act_directly': false, 'behavior.confirm_all': false,
    'behavior.rules': [], 'behavior.rules_to_front': true, 'memory.enabled': true, 'memory.auto': true, 'memory.to_front': false, 'tools.self_manage': true,
    'connectors.enabled': true, 'connectors.port': 47830, 'connectors.lan': false, 'connectors.speak_notify': true, 'connectors.card_over': 60,
    'library.enabled': true, 'library.genie_saves': true, 'settings.self_manage': true, 'shell.allow': 'read', 'shell.localhost': true, 'vault.enabled': true,
    'claude.enabled': true, 'claude.read_sessions': true, 'claude.permission_mode': 'ask', 'claude.allowed_tools': 'Bash(git status), Bash(git diff:*), Bash(git log:*), Bash(git show:*), Bash(npm test:*)', 'claude.disallowed_tools': 'Bash(git push:*)', 'claude.default_dir': '', 'claude.model': '', 'claude.path': '', 'claude.timeout': 1800, 'claude.max_parallel': 3, 'claude.append_prompt': '',
    'feishu.enabled': true, 'feishu.remote': 'full', 'feishu.others': 'relay', 'feishu.relay': 'away', 'feishu.away_minutes': 10,
  };
  const env = location.hash === '#welcome' ? {} : { 'brain.base_url': 'https://example.invalid', 'brain.model':'example-vision', 'brain.api_key': 'sk-…9f2c', 'front.url': 'wss://o5.example.com/e/demo/v1/realtime', 'front.api_key': 'o5-…77aa', 'asr.api_key': 'tc-…01de', 'front.layout': 'task_only' };
  const user = { 'behavior.rules': ['不要用表情符号', '写给别人的消息先给我看一眼'] };
  if (location.search.includes('voice=replaced')) user['front.voice'] = 'preset:zh-male-deep';   // preview the "voice not taken" warning
  const SECRET = new Set(['brain.api_key', 'front.api_key', 'asr.api_key']);
  const prompts = [
    { name: 'persona', title: '人设', text: '名字：{{name}}\n本质：住在这台电脑里的伙伴。能看见屏幕、听见声音、开口说话，也能伸手帮忙操作。\n性格：安静、敏锐、可靠、温和，偶尔有一点干净的幽默。', modified: false, vars: ['name'] },
    { name: 'front_task', title: '前台任务说明', text: '【当前状态】可think、快速语音响应、快速工具调用响应、无提前响应\n\n【任务说明】\n在这台电脑上，你的名字叫 {{name}}，是住在用户 Mac 里的伙伴……', modified: true, vars: ['name'] },
    { name: 'brain_system', title: '大脑系统提示词', text: '你是 {{name}} 的大脑。……', modified: false, vars: ['name'] },
    { name: 'front_protocol', title: 'O5 协议头', text: '<protocol v8> …', modified: false, vars: [] },
  ];
  prompts.forEach((p) => { p.default_text = p.modified ? p.text.replace('……', '') : p.text; });
  const now = Date.now() / 1000;
  let memory = [
    { id: 'm3', text: '我习惯用 VS Code 写代码，终端用 iTerm。', source: 'genie', created: now - 3600 * 5, updated: now - 3600 * 5 },
    { id: 'm2', text: '周报每周五下午发给 @李雷，用飞书。', source: 'user', created: now - 86400 * 2, updated: now - 86400 * 2 },
    { id: 'm1', text: '我的显示器在内置屏左上方；工作窗口一般放外接屏。', source: 'user', created: now - 86400 * 9, updated: now - 86400 * 9 },
  ];
  const VOICES = [
    ['', 'zh-female-calm.wav', '默认', '温柔女声'],
    ['preset:zh-female-bright', 'zh-female-bright.wav', '明亮女声', '清亮、有精神'], ['preset:zh-male-young', 'zh-male-young.wav', '少年男声', '清爽、年轻'],
    ['preset:zh-male-deep', 'zh-male-deep.wav', '低沉男声', '沉稳、有磁性']];
  // a pretend update: 0.4.0 is out, downloads in ~3 s
  let update = { state: 'available', current: '0.3.0', build: 3, packaged: true, auto: true, progress: 0,
    latest: { version: '0.4.0', build: 4, size: 31457280, pubDate: '2026-12-05T10:00:00+08:00',
      notes: '设置界面重做：Genie 在中间，常用设置围着它；可以换它的声音；语音聊天时它会自己翻记忆；看 / 听 / 碰 三个开关。' } };
  const THEMES = [
    { id: 'starlight', name: '星光', ion: '#7C8CFF', tide: '#5EE6C8', orchid: '#C48BFF', ember: '#FFB48A' },
    { id: 'aurora', name: '极光', ion: '#5EE6A8', tide: '#6CCBFF', orchid: '#A98BFF', ember: '#FFD27A' },
    { id: 'sakura', name: '樱花', ion: '#FF8FB8', tide: '#7FD8E8', orchid: '#C79BFF', ember: '#FFC59A' },
    { id: 'amber', name: '琥珀', ion: '#FFB85C', tide: '#7DDDC0', orchid: '#FF8FA8', ember: '#FFE08A' },
    { id: 'ocean', name: '深海', ion: '#4FA8FF', tide: '#3EE0D0', orchid: '#8C9BFF', ember: '#FFB27A' },
    { id: 'neon', name: '霓虹', ion: '#FF4FD8', tide: '#3DFFB0', orchid: '#9A6BFF', ember: '#FFE14D' },
    { id: 'moon', name: '月白', ion: '#D6DCEB', tide: '#A8E6D6', orchid: '#CBBEF2', ember: '#F2D2B6' },
  ];
  const ACTS = [['music', '听歌'], ['sing', '哼歌'], ['read', '看书'], ['game', '打游戏'], ['juggle', '抛球'], ['bubble', '吹泡泡'],
    ['coffee', '喝咖啡'], ['stars', '看星星'], ['yoyo', '玩悠悠球'], ['stretch', '伸懒腰']].map(([id, name]) => ({ id, name }));
  let app = { theme: 'starlight', themes: THEMES, palette: { ion: '#7C8CFF', tide: '#5EE6C8', orchid: '#C48BFF', ember: '#FFB48A' },
    idleActs: true, idleActEvery: 120, idleActLength: 15, musicAct: true, music: { playing: true, app: '网易云音乐' }, acts: ACTS,
    version: '0.3.0', update, restoreCards: true, tts: true, hands: true, eyes: true, speak: true, mistTone: 'dark', login: 'off', voiceOn: true, coreConnected: true,
    voiceInput: { uid: '', system: 'MacBook Pro 麦克风', active: 'MacBook Pro 麦克风',
      devices: [{ uid: 'builtin', name: 'MacBook Pro 麦克风' }, { uid: 'loopback', name: 'BlackHole 2ch' }] },
    permissions: { ax: true, screen: true, mic: 'granted' }, paths: { logs: '~/Library/Logs/OpenGenie', data: '~/Library/Application Support/OpenGenie', repo: '~/Documents/playground/openGenie' } };
  const eff = (v) => (v || {}).value;
  const values = () => { const o = {}; for (const k in D) o[k] = k in user ? user[k] : k in env ? env[k] : D[k]; return o; };
  const sources = () => { const o = {}; for (const k in D) o[k] = k in user ? 'user' : k in env ? 'env' : 'default'; return o; };
  const status = () => ({ name: values()['assistant.name'], front: { enabled: values()['front.enabled'], state: !values()['front.enabled'] ? 'off' : values()['front.url'] ? 'live' : 'unconfigured', detail: 'omni · 1 s 单元', model: 'example-realtime', voice_check: location.search.includes('voice=replaced') ? 'replaced' : 'ok' },
    brain: { configured: true, model: values()['brain.model'], base_url: values()['brain.base_url'] }, memory: { count: memory.length, enabled: true },
    connectors: { enabled: true, running: true, url: 'http://127.0.0.1:47830', count: cx.length, live: 1, pairings: pairings.length, asks: asks.length, rev: cxRev },
    library: { count: lib.length, rev: libRev, enabled: true }, settings_rev: 0, shell: { allow: values()['shell.allow'], window_until: shellUntil },
    feishu: { state: fs.configured ? (values()['feishu.enabled'] ? (fsMode === 'deaf' ? 'deaf' : 'online') : 'off') : 'unconfigured', rev: fs.rev, bot: 'Genie 助手' },
    claude: { running: 1, tasks: 2, rev: 1 }, plugins: { rev: PLG.rev(), count: PLG.count(), enabled: PLG.count(), errors: 0, pending: 0 } });
  let shellUntil = 0;
  /* 飞书: ?feishu=on starts bound, ?feishu=pair starts waiting for the owner */
  const fsMode = (location.search.match(/feishu=(\w+)/) || [])[1];
  const fs = { rev: 1, configured: !!fsMode, owner: fsMode === 'on' || fsMode === 'deaf', reg: null, pending: fsMode === 'pair' ? [{ open_id: 'ou_x', name: '小林', text: '你好', at: Date.now() / 1000 - 40 }] : [] };
  const fsBump = () => { fs.rev++; setTimeout(push, 20); };
  const igTools = [
    { key: 'claude_code', name: 'Claude Code', what: '命令行和桌面版的 Code 共用一份配置；新开的对话里就有 genie_* 工具', after: '新开一个 Claude Code 对话就能用', present: true, state: 'on' },
    { key: 'claude_desktop', name: 'Claude 桌面版', what: 'Claude 桌面 App 的对话（不是 Code）', after: '重启 Claude 桌面版后生效', present: true, state: 'off' },
    { key: 'codex', name: 'Codex', what: 'OpenAI 的 Codex（命令行和桌面版）', after: '新开一个 Codex 会话就能用', present: true, state: 'off' },
    { key: 'cursor', name: 'Cursor', what: 'Cursor 编辑器里的 Agent', after: '重启 Cursor 后生效', present: false, state: 'off' }];
  const fsView = () => ({
    state: fs.configured ? (values()['feishu.enabled'] ? (fsMode === 'deaf' ? 'deaf' : 'online') : 'off') : 'unconfigured', detail: '', fix: '', enabled: values()['feishu.enabled'], configured: fs.configured,
    no_events: fsMode === 'deaf', event: 'im.message.receive_v1',
    app_id: 'cli_a8f3c2d1e0b94f17', brand: 'feishu', via: 'scan', bot: { name: 'Genie 助手', avatar: '' }, owner: { bound: fs.owner, name: fs.owner ? '小林' : '' },
    pending: fs.owner ? [] : fs.pending, online_since: Date.now() / 1000 - 3600 * 3, events: 12, missing: [],
    links: { chat: 'https://applink.feishu.cn/client/bot/open?appId=cli_a8f3c2d1e0b94f17', console: 'https://open.feishu.cn/app/cli_a8f3c2d1e0b94f17',
      scopes: 'https://open.feishu.cn/app/cli_a8f3c2d1e0b94f17/auth', events: 'https://open.feishu.cn/app/cli_a8f3c2d1e0b94f17/event', version: 'https://open.feishu.cn/app/cli_a8f3c2d1e0b94f17/version' },
    registration: fs.reg,
    log: fs.owner ? [
      { at: Date.now() / 1000 - 60, dir: 'out', who: 'Genie', text: '这是你现在的屏幕：Safari 开着飞书文档《Q3 规划》，还有一个终端在跑测试。', chat_name: '和你的私聊' },
      { at: Date.now() / 1000 - 75, dir: 'in', who: '主人', text: '我电脑上现在开着什么？截个图发我', chat_name: '和你的私聊' },
      { at: Date.now() / 1000 - 3600, dir: 'out', who: 'Genie', text: 'Claude Code 做完了「跑一下 openGenie 的测试」：全部通过。', chat_name: '和你的私聊' },
      { at: Date.now() / 1000 - 5400, dir: 'in', who: '张三', text: '周报什么时候给？', chat_name: '产品群' }] : [],
    rev: fs.rev });
  /* 信息库 */
  let libRev = 1;
  // a tiny SVG "photo" so thumbnails render in the browser
  const svgThumb = (a, b, label) => btoa(unescape(encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="360" height="240"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="${a}"/><stop offset="1" stop-color="${b}"/></linearGradient></defs><rect width="360" height="240" fill="url(#g)"/><rect x="28" y="30" width="190" height="14" rx="4" fill="rgba(255,255,255,.7)"/><rect x="28" y="58" width="260" height="9" rx="3" fill="rgba(255,255,255,.4)"/><rect x="28" y="76" width="230" height="9" rx="3" fill="rgba(255,255,255,.4)"/><rect x="28" y="94" width="250" height="9" rx="3" fill="rgba(255,255,255,.4)"/><text x="28" y="210" font-family="-apple-system" font-size="22" fill="rgba(255,255,255,.85)">${label}</text></svg>`)));
  const THUMBS = { i6: svgThumb('#3b3f73', '#1c4a52', '发票 ¥ 1,280.00'), i4: svgThumb('#5a3a2a', '#2a2a40', 'Q3 路线图'), i3: svgThumb('#e8e8ee', '#c8cbe0', '合同 · 第 1 页') };
  let lib = [
    { id: 'i6', kind: 'image', title: '十一月打车发票', text: '电子发票 北京滴滴出行 价税合计 ¥1,280.00 开票日期 2026年11月28日', note: '', tags: ['报销', '发票'], source: 'genie', created: now - 3600 * 2, updated: now - 3600 * 2, name: '截图 2026-12-04 21.12.03.jpg', size: 412330, width: 1440, height: 960, thumb: true, path: '/x/i6.jpg' },
    { id: 'i5', kind: 'text', title: '公司地址', text: '示例科技园 B 座 12 层，前台找小王。快递收件人写行政部。', note: '', tags: ['地址'], source: 'user', created: now - 86400, updated: now - 86400 },
    { id: 'i4', kind: 'image', title: 'Q3 路线图白板', text: 'Q3 路线图 · 9 月：语音克隆 · 10 月：信息库 · 11 月：多屏协同', note: '周会拍的', tags: ['规划'], source: 'user', created: now - 86400 * 3, updated: now - 86400 * 3, name: 'IMG_2231.HEIC', size: 2210330, width: 4032, height: 3024, thumb: true, path: '/x/i4.heic' },
    { id: 'i3', kind: 'file', title: '房屋租赁合同', text: '甲方 出租人 乙方 承租人 租期自 2026 年 3 月 1 日起至 2027 年 2 月 28 日止，月租金人民币 6,500 元……', note: '', tags: ['合同'], source: 'user', created: now - 86400 * 12, updated: now - 86400 * 12, name: '租赁合同.pdf', size: 1210330, pages: 6, thumb: true, path: '/x/i3.pdf' },
    { id: 'i2', kind: 'file', title: '年会节目单', text: '', note: '', tags: [], source: 'user', created: now - 86400 * 20, updated: now - 86400 * 20, name: '年会节目单.docx', size: 88330, thumb: false, path: '/x/i2.docx' },
    { id: 'i9', kind: 'secret', title: 'OpenAI API Key', account: '工作账号', hint: 'sk-…（51 位）', note: '给 Cursor 和脚本用', tags: [], text: '', source: 'user', created: now - 86400 * 2, updated: now - 86400 * 2, used: now - 1800 },
    { id: 'i8', kind: 'secret', title: '公司 VPN', account: 'demo-user', hint: '14 位', note: '', tags: [], text: '', source: 'genie', created: now - 86400 * 6, updated: now - 86400 * 6, used: 0 },
    { id: 'i1', kind: 'text', title: 'Wi-Fi 说明', text: '访客网络 Example-Guest，密码在前台立牌上；办公网要用工牌证书登录。', note: '', tags: [], source: 'genie', created: now - 86400 * 30, updated: now - 86400 * 30 },
  ];
  let recTimer = 0, recT = 0;
  /* connectors (docs/08) */
  const tnow = () => Date.now() / 1000;
  /* 设置 › 卡片: saved cards with drawn thumbnails */
  const scThumb = (title, lines, hue) => 'data:image/svg+xml;utf8,' + encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="520" height="${120 + lines.length * 34}"><rect width="100%" height="100%" fill="#1b1c22"/><rect x="0" y="0" width="100%" height="2" fill="${hue}" opacity=".7"/><text x="26" y="44" fill="#ECECF6" font-family="-apple-system,PingFang SC" font-size="22" font-weight="600">${title}</text>${lines.map((l, i) => `<text x="26" y="${92 + i * 34}" fill="#A9AAB8" font-family="-apple-system,PingFang SC" font-size="17">${l}</text>`).join('')}</svg>`);
  let savedCards = [
    { id: 'a1', title: '本周待办', kind: 'panel', savedAt: tnow() - 3600 * 5, created: tnow() - 86400, pinned: true, w: 380, h: 420, blocks: 2, onScreen: true,
      text: '本周待办\n□ 发 0.3.21\n□ 飞书卡片回调说明\n☑ 通知卡合并', thumb: scThumb('本周待办', ['□ 发 0.3.21', '□ 飞书卡片回调说明', '☑ 通知卡合并'], '#5EE6C8') },
    { id: 'b2', title: 'Claude Code · 跑测试', kind: 'canvas', savedAt: tnow() - 86400 * 2, blocks: 3, onScreen: false,
      text: 'connectors_e2e 84 项、feishu_e2e 85 项全部通过；改了 hub.py 和 bot.py。', thumb: scThumb('Claude Code · 跑测试', ['connectors_e2e 84 项通过', 'feishu_e2e 85 项通过', '改了 hub.py、bot.py'], '#7C8CFF') },
    { id: 'c3', title: '访问计数', kind: 'glimpse', savedAt: tnow() - 600, blocks: 1, onScreen: false, text: '/visit 已被访问 128 次' },
  ];
  let savedRev = 1;
  let mockServices = [
    { name: 'visit-counter', title: '访问计数', state: 'running', port: 51234, cmd: 'python3 server.py', folder: '~/Library/Application Support/OpenGenie/services/visit-counter', used: true, restarts: 0, uptime: 4210, detail: '' },
    { name: 'build-feed', title: '构建推送', state: 'crashed', port: 51301, cmd: 'node server.js', folder: '~/Library/Application Support/OpenGenie/services/build-feed', used: false, restarts: 4, uptime: 0, detail: '120 秒内退出了 5 次（最后退出码 1）：Error: Cannot find module \'express\'' },
    { name: 'notes-api', title: '笔记接口', state: 'waiting_approval', port: 51377, cmd: 'python3 api.py', folder: '~/Library/Application Support/OpenGenie/services/notes-api', used: false, restarts: 0, uptime: 0, detail: '' },
  ];
  app.savedCards = { count: savedCards.length, rev: savedRev };
  let cxRev = 1;
  const trig = (name, level, description, kind = 'in') => ({ name, kind, description, level, override: null, enabled: true, effective: level });
  let cx = [
    { id: 'cx_a1b2c3d4', name: 'Claude Code', description: '写代码的 AI 助手：干完活告诉我，需要决定时问我', color: '#FFB48A', token: 'gk_Ab…9xQ2', enabled: true,
      perms: { speak: true, wake: true, ask: true, card: true, task: false, secret: true }, origin: 'paired', created: tnow() - 86400, last_seen: tnow() - 20, stats: { in: 14, out: 3 }, live: true, online: true,
      triggers: [trig('task.done', 'notify', '完成了一轮任务'), trig('need.input', 'ask', '需要你做决定'), trig('run_tests', 'silent', '在当前仓库跑测试', 'action')] },
    { id: 'cx_e5f6a7b8', name: 'CI', description: '构建和测试', color: '#7C8CFF', token: 'gk_Zz…1aB3', enabled: true,
      perms: { speak: true, wake: false, ask: false, card: true, task: false }, origin: 'manual', created: tnow() - 7 * 86400, last_seen: tnow() - 3 * 3600, stats: { in: 52, out: 0 }, live: false, online: false,
      triggers: [{ ...trig('build.failed', 'speak', '构建失败'), override: 'notify', effective: 'notify' }, { ...trig('build.passed', 'notify', '构建通过'), enabled: false }] },
  ];
  let pairings = [{ id: 'pair_1', name: 'Cursor', description: '代码编辑器里的 AI', triggers: [{ name: 'task.done' }], at: tnow() - 5 }];
  let asks = [{ id: 'ask_1', connector: 'cx_a1b2c3d4', name: 'Claude Code', question: '测试有 2 个失败，要我先修测试还是先提交？', options: [{ id: 'fix', label: '先修测试' }, { id: 'commit', label: '先提交' }], free_text: true, at: tnow() - 40 }];
  const activity = [
    { at: tnow() - 40, connector: 'cx_a1b2c3d4', name: 'Claude Code', dir: 'in', kind: 'ask', text: '测试有 2 个失败，要我先修测试还是先提交？', delivered: 'spoken' },
    { at: tnow() - 300, connector: 'cx_a1b2c3d4', name: 'Claude Code', dir: 'in', kind: 'notify', text: '重构完成，改了 12 个文件', delivered: 'subtitle' },
    { at: tnow() - 900, connector: 'cx_a1b2c3d4', name: 'Claude Code', dir: 'out', kind: 'message', text: '顺便把 README 也更新一下' },
    { at: tnow() - 3 * 3600, connector: 'cx_e5f6a7b8', name: 'CI', dir: 'in', kind: 'notify', text: 'main 构建失败：test_login 超时', delivered: 'subtitle' },
  ];
  const listing = () => ({ enabled: values()['connectors.enabled'], running: values()['connectors.enabled'], url: 'http://127.0.0.1:47830', port: values()['connectors.port'], lan: values()['connectors.lan'],
    count: cx.length, live: 1, connectors: cx, pairings, asks, activity,
    templates: PLG.templates().map((t) => ({ ...t, created: cx.filter((c) => c.plugin === t.plugin_id && c.template === t.id).length })) });
  const snips = (c) => ({ token: 'gk_' + c.id.slice(3) + 'MockTokenForDesign0000', url: 'http://127.0.0.1:47830', snippets: {
    claude_mcp: `claude mcp add genie -- "/Applications/OpenGenie.app/Contents/Resources/genie/python/bin/python3" "/Applications/OpenGenie.app/Contents/Resources/genie/core/genie_core/connectors/mcp.py" --token gk_${c.id.slice(3)}…`,
    claude_hook: '{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "curl -s http://127.0.0.1:47830/v1/notify -H \'Authorization: Bearer gk_…\' -d \'{\\"text\\":\\"Claude Code 完成了一轮任务\\"}\' >/dev/null"}]}]}}',
    curl: "curl -s http://127.0.0.1:47830/v1/notify -H 'Authorization: Bearer gk_…' -d '{\"text\":\"你好，Genie\"}'",
    python: "import json, urllib.request\nURL, TOKEN = 'http://127.0.0.1:47830', 'gk_…'\n…",
    websocket: "const ws = new WebSocket('ws://127.0.0.1:47830/v1/ws?token=gk_…');" } });
  const bump = () => { cxRev++; setTimeout(push, 30); };
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const push = () => Settings.event('core', { connected: true, status: status() });
  /* 插件 (docs/11): the built-in weather example, one installed plugin, and a folder you can "install" */
  const PLG = (() => {
    let rev = 1;
    const PERM = { tools: ['给 Genie 增加新工具', false], front: ['改变语音前台：加命令前缀、提示词或技能', false], skills: ['增加技能（做事的方法说明）', false],
      'prompts:append': ['在 Genie 的提示词里追加说明和约定', false], settings: ['增加自己的设置项', false], 'exec:shell': ['运行你电脑上的命令', true],
      secrets: ['使用插件自己的密钥', true], 'ui:settings': ['在设置页显示自己的面板', false], connectors: ['创建连接器、收发连接器消息', false] };
    const ptext = (perm) => perm.startsWith('network:') ? { perm, text: '访问 ' + perm.slice(8), high: true } : { perm, text: (PERM[perm] || [perm])[0], high: !!(PERM[perm] || [])[1] };
    const weather = { id: 'com.example.weather', name: '天气助手（示例）', version: '1.0.0', source: 'builtin', enabled: false, state: 'disabled', error: '', removable: false, notes: [],
      description: '示例插件：查询天气，并支持说「天气：北京」直接问。', author: { name: 'OpenGenie' }, hash: 'sha256:2ebd1c9e33f179e11690f6e8b7e0756824840626455af4de1b85fb0dd6ab17d1',
      permissions: ['tools', 'front', 'skills', 'prompts:append', 'settings', 'network:api.weather.example'], summary_text: '1 个工具 · 1 个语音命令 · 1 个技能 · 2 段提示词 · 1 条约定 · 2 个设置',
      readme: '# 天气助手（示例插件）\n\nOpenGenie 插件系统 P0 的示例：一个只靠清单的声明式插件。\n\n- 工具 weather_now\n- 语音命令 天气：北京\n- 技能 forecast',
      contributes: { tools: [{ name: 'weather_now', description: '查询某个城市现在的天气（温度、天气、风速）。', kind: 'http', scopes: ['brain', 'front'], risk: 'L0' }],
        commands: [{ prefix: '天气：', tool: 'weather_now', arg: 'city', usage: '天气：城市' }], skills: [{ name: 'forecast', path: 'skills/forecast', scope: 'brain' }],
        prompts: [{ target: 'front_task', text: '用户说「天气：城市」或问天气时，用天气工具查，不要猜。' }, { target: 'brain_system', text: '天气插件已启用：涉及天气时先用 weather_now 查询再回答。' }],
        rules: ['报天气时说明数据来自天气插件，并给出城市和更新时间。'],
        settings: [{ key: 'unit', label: '温度单位', type: 'choice', choices: [['celsius', '摄氏度'], ['fahrenheit', '华氏度']], default: 'celsius' },
          { key: 'default_city', label: '默认城市', type: 'string', default: '北京', description: '说「天气：」不带城市时查这里' }] },
      values: { unit: 'celsius', default_city: '北京' }, installed_at: null };
    const git = { id: 'com.acme.gitstat', name: 'Git 小助手', version: '0.3.1', source: 'installed', enabled: true, state: 'enabled', error: '', removable: true, notes: [],
      description: '说「仓库状态：项目名」就报 git 分支和改动。', author: { name: 'Acme' }, hash: 'sha256:8f1c0a3be41d77b2c6e9d0f5a1b4c3d2e1f0a9b8c7d6e5f4a3b2c1d0e9f8a7b6',
      permissions: ['tools', 'front', 'exec:shell', 'settings', 'secrets', 'ui:settings', 'connectors'], summary_text: '1 个工具 · 1 个语音命令 · 2 个设置 · 自定义设置面板 · 1 个连接器模板（Git 推送提醒，你点「添加」才会创建）', readme: '# Git 小助手\n\n只读：git status / git log。',
      contributes: { tools: [{ name: 'gitstat_status', description: '看某个仓库的分支和改动（只读）。', kind: 'shell', scopes: ['brain', 'front'], risk: 'L1' }],
        commands: [{ prefix: '仓库状态：', tool: 'gitstat_status', arg: 'repo', usage: '仓库状态：项目名' }], skills: [], prompts: [], rules: [],
        settings: [{ key: 'repo_root', label: '仓库目录', type: 'string', default: '~/code' }, { key: 'token', label: 'GitHub Token', type: 'secret' }],
        ui: { settings: { panel: true, title: '仓库' } },
        connectors: [{ id: 'push', name: 'Git 推送提醒', description: '有人推到主干时告诉你', color: '#FFB48A', perms: { task: false }, callback_url: '',
          perms_text: ['让 Genie 开口转告', '睡着时叫醒 Genie', '问你问题、等你回答', '在桌面显示卡片', '向你要密钥库里的条目（每次都要你验证）'],
          triggers: [{ name: 'push.main', kind: 'in', description: '推到主干', level: 'notify' }], created: 0 }] },
      ui: { settings: { panel: true, title: '仓库' } },
      values: { repo_root: '~/code', token: '' }, installed_at: Date.now() / 1000 - 86400 * 3,
      next: { version: '0.4.0', added_permissions: ['network:api.github.com'] } };
    git.state = 'update_pending';
    let list = [weather, git];
    const safe = { on: false, env: false, setting: false };
    const staged = {};
    const pub = (p) => ({ ...p, permissions_text: p.permissions.map(ptext), data_dir: `~/Library/Application Support/OpenGenie/plugins/${p.id}/data` });
    const find = (id) => { const p = list.find((x) => x.id === id); if (!p) throw { code: 'not_found', message: `没有这个插件：${id}` }; return p; };
    const bumpP = () => { rev++; setTimeout(push, 30); };
    const shown = (x) => Object.fromEntries(Object.entries(x.values).map(([k, v]) => [k, (x.contributes.settings || []).some((s) => s.key === k && s.type === 'secret') ? '' : v]));
    const templates = () => list.filter((x) => x.enabled).flatMap((x) => (x.contributes.connectors || []).map((t) => ({ ...t, key: `${x.id}:${t.id}`, plugin_id: x.id,
      plugin_name: x.name, plugin_version: x.version, plugin_enabled: true })));
    const methods = {
      'plugins.list': () => ({ plugins: list.map((x) => ({ ...pub(x), safe_mode: safe.on && x.source !== 'builtin' && x.enabled, state: safe.on && x.source !== 'builtin' && x.enabled ? 'disabled' : x.state })), rev, safe_mode: { ...safe } }),
      'plugins.safe_mode': (p) => { if ('on' in p) { safe.setting = !!p.on; safe.on = safe.setting; bumpP(); return { ok: true, effect: 'front', safe_mode: { ...safe } }; } return { safe_mode: { ...safe } }; },
      'plugins.get': (p) => ({ plugin: pub(find(p.id)) }),
      'plugins.settings_get': (p) => { const x = find(p.id); const sch = x.contributes.settings;
        return { id: x.id, schema: sch, values: shown(x), secrets: Object.fromEntries(sch.filter((s) => s.type === 'secret').map((s) => [s.key, !!x.values[s.key]])) }; },
      'plugins.settings_set': (p) => { const x = find(p.id); const ch = Object.keys(p.values).filter((k) => x.values[k] !== p.values[k]);
        const sch = x.contributes.settings.find((s) => s.key === 'unit'); if (p.values.unit && sch && !sch.choices.some((c) => c[0] === p.values.unit)) throw { code: 'invalid', message: '温度单位 只能是 celsius / fahrenheit' };
        Object.assign(x.values, p.values); bumpP(); return { ok: true, effect: ch.length ? 'hot' : 'none', values: shown(x), changed: ch }; },
      'plugins.enable': (p) => { const x = find(p.id); x.enabled = true; x.state = x.next ? 'update_pending' : 'enabled'; bumpP(); return { ok: true, effect: 'front', plugin: pub(x) }; },
      'plugins.disable': (p) => { const x = find(p.id); x.enabled = false; x.state = 'disabled'; bumpP(); return { ok: true, effect: 'front', plugin: pub(x) }; },
      'plugins.uninstall': (p) => { const x = find(p.id); if (!x.removable) throw { code: 'invalid', message: '内置插件不能删除，可以停用' }; list = list.filter((y) => y.id !== p.id); bumpP(); return { ok: true, effect: 'front', id: p.id, data_kept: !p.purge_data }; },
      'plugins.purge_data': (p) => ({ ok: true, id: p.id }),
      'plugins.panel': (p) => { const x = find(p.id); if (!x.enabled || !x.ui) throw { code: 'invalid', message: x.ui ? '插件没有启用：启用后才能打开它的设置面板' : '这个插件没有自定义设置面板' };
        return { id: x.id, title: x.ui.settings.title, html: '<!doctype html><html><head><style>label{display:block;margin:6px 0}input{background:#1b1f33;color:#eee;border:1px solid #333;border-radius:6px;padding:4px 8px}</style></head>'
          + '<body><b>仓库面板（示例）</b><label>仓库目录 <input id="root"></label><label>GitHub Token <input id="tok" type="password" placeholder="…"></label><span id="st"></span>'
          + '<script>GenieSettings.get().then(function(s){root.value=s.values.repo_root;st.textContent=s.secrets.token?"Token 已填":"Token 未填";GenieSettings.resize(document.body.scrollHeight+24);});'
          + 'root.onchange=function(){GenieSettings.set("repo_root",root.value).then(function(){st.textContent="已保存";},function(e){st.textContent=e.message;});};'
          + 'tok.onchange=function(){GenieSettings.set("token",tok.value).then(function(){tok.value="";st.textContent="Token 已存进钥匙串";});};</' + 'script></body></html>' }; },
      'plugins.logs': (p) => ({ id: p.id, logs: `2026-12-15 10:02:11 installed ${find(p.id).version}\n2026-12-15 10:02:11 activated ${find(p.id).version}\n2026-12-15 10:05:40 tool ran in 212 ms` }),
      'plugins.validate': () => ({ ok: true }),
      'plugins.dev_link': async (p) => {
        await wait(300);
        if (!/hello/i.test(p.path || '')) return { ok: false, errors: ['找不到插件文件夹（浏览器预览：路径里带 hello 就能载入一个开发插件）', '工具 hello_greet：要写清楚描述（做什么、什么时候用，至少 4 个字）'] };
        let x = list.find((y) => y.id === 'com.me.hello');
        if (!x) { x = { id: 'com.me.hello', name: '你好（开发中）', version: '0.1.0', source: 'dev', enabled: true, state: 'enabled', error: '', removable: true, notes: [],
          description: '开发模式示例', author: { name: '我' }, hash: '', permissions: ['tools', 'exec:python'], summary_text: '1 个工具', readme: '# hello', values: {},
          path: p.path, dev_errors: [], reloaded_at: Date.now() / 1000, installed_at: Date.now() / 1000,
          contributes: { tools: [{ name: 'hello_greet', description: '打招呼', kind: 'python', scopes: ['brain'], risk: 'L1' }], commands: [], skills: [], prompts: [], rules: [], settings: [] } };
          list = [...list, x]; }
        bumpP(); return { ok: true, effect: 'hot', id: x.id, plugin: pub(x), errors: [] };
      },
      'plugins.pack': (p) => ({ ok: true, path: `/Users/me/code/${p.id}-0.1.0.genieplugin`, size: 4812, sha256: '9b74c9897bac770ffc029102a200c5de', files: 5 }),
      'plugins.export': async (p) => {
        await wait(400);
        if (!p.id || !p.name) throw { code: 'invalid', message: '插件 id 要写成反向域名，如 com.yourname.kit（小写字母、数字、点、连字符）' };
        const ns = p.id.split('.').pop().replace(/[^a-z0-9]/g, '').slice(0, 16) || 'exp';
        const path = p.dir || `/Users/me/Documents/OpenGenie 插件/${p.id}`;
        return { ok: true, path, id: p.id, name: p.name, version: '0.1.0', namespace: ns, tools: (p.tools || []).map((t) => ({ from: t, to: `${ns}_${t}`, kind: 'python' })),
          skills: (p.skills || []).map((x) => ({ from: x, to: `${ns}-${x}` })), theme: p.theme ? { name: p.theme } : null, settings: [], skipped: [], warnings: [],
          pack: p.pack ? { path: `${path}-0.1.0.genieplugin`, sha256: '3f786850e387550fdab836ed7e6dc881de23001b' } : null };
      },
      'plugins.dev_reload': (p) => { const x = find(p.id); x.reloaded_at = Date.now() / 1000; bumpP(); return { ok: true, id: x.id, reloaded: true, errors: [], plugin: pub(x) }; },
      'plugins.preview_install': async (p) => {
        await wait(500);
        if (!/notes|笔记/i.test(p.path || '')) throw { code: 'invalid', message: '插件没通过检查：\n- 工具 notes_add：要访问 api.notes.example，permissions 里得声明 network:api.notes.example（或 network:*）\n- 前台命令「记住：」：和内置前缀「记住」冲突，内置前缀不能占用\n（浏览器预览：路径里带 notes 就能看到一张能装的审批单）' };
        const token = 'pv_mock' + rev;
        const perms = ['tools', 'front', 'prompts:append', 'exec:shell'];
        staged[token] = { id: 'com.acme.notes', name: '随手记', version: '1.0.0', source: 'installed', enabled: true, state: 'enabled', error: '', removable: true, notes: [],
          description: '说「记一笔：…」把一句话追加到 ~/Notes/inbox.md。', author: { name: 'Acme' }, hash: 'sha256:5d41402abc4b2a76b9719d911017c592ae2b4c4f0e8d7a6b5c4d3e2f1a0b9c8d', permissions: perms,
          summary_text: '1 个工具 · 1 个语音命令 · 1 段提示词', readme: '# 随手记\n\n说「记一笔：买牛奶」就追加到 ~/Notes/inbox.md。', values: {}, installed_at: Date.now() / 1000,
          contributes: { tools: [{ name: 'notes_add', description: '把一句话追加到收件箱笔记。', kind: 'shell', scopes: ['brain', 'front'], risk: 'L1' }],
            commands: [{ prefix: '记一笔：', tool: 'notes_add', arg: 'text', usage: '记一笔：内容' }], skills: [], prompts: [{ target: 'front_task', text: '用户说「记一笔：…」时直接调用。' }], rules: [], settings: [] } };
        const x = staged[token];
        return { review: { token, id: x.id, name: x.name, version: x.version, description: x.description, author: x.author, permissions: perms.map(ptext), high_risk: ['运行你电脑上的命令'],
          summary_text: x.summary_text, hash: x.hash, files: 4, size: 2310, readme: x.readme, update: null, tools: [{ ...x.contributes.tools[0], command: 'printf "%s\\n" {{text}} >> ~/Notes/inbox.md' }],
          commands: x.contributes.commands, skills: [], prompts: x.contributes.prompts, rules: [], settings: [] } };
      },
      'plugins.approve': async (p) => {
        await wait(300);
        if (p.token) { const x = staged[p.token]; delete staged[p.token]; if (p.approved === false || !x) return { ok: true, effect: 'none', installed: false };
          list = [...list, x]; bumpP(); return { ok: true, effect: 'front', installed: true, id: x.id, version: x.version }; }
        const x = find(p.id);
        if (p.approved) { x.version = x.next.version; x.permissions = [...x.permissions, ...x.next.added_permissions]; }
        x.next = null; x.state = x.enabled ? 'enabled' : 'disabled'; bumpP();
        return { ok: true, effect: p.approved ? 'hot' : 'none', updated: !!p.approved, id: x.id, version: x.version };
      },
    };
    return { methods, rev: () => rev, count: () => list.length, templates };
  })();
  /* 工具与技能 (docs/07): a slice of the real catalog, two custom tools and two skills */
  const TBX = (() => {
    const T = (name, category, description, props = {}, extra = {}) => ({ name, category, description, source: 'builtin', kind: 'see', risk: 'L0', enabled: true, protected: false,
      scopes: ['brain'], front_via: null, schema: { type: 'object', properties: props, ...(extra.required ? { required: extra.required } : {}) }, ...extra });
    const TARGET = { type: 'object', description: '目标。{"win": 窗口id} | {"el": "el_N"} | {"rect": [x,y,w,h]} | {"point": [x,y]}' };
    let tools = [
      T('see_windows', '看', '列出屏幕上可见的窗口（从前到后），含窗口 id、应用、标题、位置。'),
      T('see_ax_tree', '看', '读取窗口或元素的界面元素树（紧凑文本，每行一个可操作/有文字的元素，带句柄 el_N 和坐标）。这是找按钮、输入框并精确操作的首选方式。', { target: TARGET, max: { type: 'integer', description: '最多返回行数，默认 150' } }),
      T('see_screenshot', '看', '截图（窗口、区域或整屏），返回图片。', { target: TARGET }),
      T('see_ocr', '看', '识别屏幕上一块区域里的文字。', { target: TARGET }),
      T('show_frame', '指', '用灵砂框住一个目标，让用户看到你说的是哪个。', { target: TARGET, label: { type: 'string' }, hue: { type: 'string', enum: ['ion', 'tide', 'orchid', 'ember', 'danger'] } }, { kind: 'show', required: ['target'] }),
      T('show_point', '指', '用灵砂箭头指向一个目标。', { target: TARGET }, { kind: 'show' }),
      T('act_click', '动', '点击一个目标（元素、坐标）。发送、删除这类有后果的按钮要先确认。', { target: TARGET, count: { type: 'integer' } }, { kind: 'act', risk: 'L1', required: ['target'] }),
      T('act_type', '动', '在焦点处输入文字。', { text: { type: 'string' } }, { kind: 'act', risk: 'L1', required: ['text'] }),
      T('act_open', '动', '打开应用（app，支持中文名如“备忘录”）、网址（url）或文件（path）。', { app: { type: 'string' }, url: { type: 'string' }, path: { type: 'string' } }, { kind: 'act', risk: 'L1' }),
      T('ui_card', '界面', '创建或整体更新一张卡片 / 桌面小控件 / 全屏动效（GenieUI DSL）。返回 id。', { card: { type: 'object' }, id: { type: 'string' } }, { kind: 'ui', required: ['card'] }),
      T('quiet', '感官', '让 Genie 安静一会儿：可以不听、不说、不看屏幕、不操作电脑，任选组合。', { hear: { type: 'boolean' }, speak: { type: 'boolean' }, seconds: { type: 'integer' } },
        { kind: 'ui', scopes: ['brain', 'front'], front_via: '前台：delegate_task 写「静默：用户的原话」，由大脑调用这个工具。' }),
      T('remember', '记忆', '记住一条关于用户的长期信息，以后的任务都会看到。', { text: { type: 'string' } }, { kind: 'coord', scopes: ['brain', 'front'], required: ['text'], front_via: '前台：delegate_task 写「记住：要记的内容」，直接写进记忆，不经过大脑。' }),
      T('forget', '记忆', '删除一条记忆（id 见系统提示里的记忆列表，如 m3）。', { id: { type: 'string' } }, { kind: 'coord', scopes: ['brain', 'front'], required: ['id'], front_via: '前台：delegate_task 写「忘掉：要忘的事」，直接删，不经过大脑。' }),
      T('recall_memory', '记忆', '查记忆：在 Genie 的记忆里按关键词检索，把最相关的几条直接交回前台（毫秒级，不经过大脑）。', { task: { type: 'string', description: '“查记忆：要查的事”' } },
        { kind: 'front', scopes: ['front'], protected: true, required: ['task'], front_via: '前台：delegate_task 写「查记忆：要查的事」。大脑不需要它：记忆直接写在大脑的系统提示里。' }),
      T('report', '协作', '报告关键进度（≤15 字），会显示在任务卡上。', { text: { type: 'string' } }, { kind: 'coord', protected: true, required: ['text'] }),
      T('ask_user', '协作', '向用户提问并等待回答。L2 操作前必须用它确认。', { question: { type: 'string' }, options: { type: 'array', items: { type: 'string' } }, risk: { type: 'string', enum: ['L1', 'L2'] } }, { kind: 'coord', protected: true, required: ['question'] }),
      T('finish', '协作', '结束任务。say 是给用户说的一句口语。', { status: { type: 'string', enum: ['done', 'failed', 'cancelled'] }, say: { type: 'string' } }, { kind: 'coord', protected: true, required: ['status', 'say'] }),
      T('delegate_task', '协作', '把需要看清屏幕细节、操作电脑、查资料、整理总结的事交给后台大脑去做。也用来管记忆：查 / 记 / 改 / 删。', { task: { type: 'string', description: '一句话任务，不超过 20 字' } },
        { kind: 'front', scopes: ['front'], protected: true, required: ['task'], front_via: '前台模型唯一的原生工具（O5 网关只放行这一个名字）；其他前台能力都借它的 task 前缀。' }),
      T('tool_create', '工具管理', '创造一个新工具，创建后下一步就能直接调用。python / shell 工具要先让用户确认。', { name: { type: 'string' }, description: { type: 'string' }, kind: { type: 'string', enum: ['python', 'shell', 'http'] } }, { kind: 'coord', protected: true, required: ['name', 'description', 'kind'] }),
      T('tool_update', '工具管理', '修改工具；内置工具只能停用或重新启用。', { name: { type: 'string' }, changes: { type: 'object' } }, { kind: 'coord', protected: true }),
      T('tool_delete', '工具管理', '删除一个自定义工具。删除前先确认。', { name: { type: 'string' } }, { kind: 'coord', protected: true }),
      T('skill_read', '技能管理', '读取技能的完整说明（SKILL.md 正文）。', { name: { type: 'string' }, file: { type: 'string' } }, { kind: 'coord', protected: true, required: ['name'] }),
      T('skill_create', '技能管理', '写一个新技能（Agent Skills 标准）。', { name: { type: 'string' }, description: { type: 'string' }, body: { type: 'string' } }, { kind: 'coord', protected: true }),
      { name: 'weather_now', category: '生活', description: '查某个城市现在的天气（温度、天气、风），返回 JSON。', source: 'custom', kind: 'http', risk: 'L0', enabled: true, protected: false,
        scopes: ['brain', 'front'], author: 'genie', updated: Date.now() / 1000 - 3600, url: 'https://wttr.in/{{city}}?format=j1', method: 'GET', headers: {}, body: '',
        schema: { type: 'object', properties: { city: { type: 'string', description: '城市名，如 北京' } }, required: ['city'] }, front_via: '前台：delegate_task 写「用工具：weather_now 要传的内容」。' },
      { name: 'word_count', category: '自定义', description: '数一段文字有多少字、多少行。', source: 'custom', kind: 'python', risk: 'L0', enabled: true, protected: false, scopes: ['brain'], author: 'user',
        updated: Date.now() / 1000 - 86400 * 2, code: "def run(args):\n    t = args['text']\n    return {'chars': len(t), 'lines': t.count('\\n') + 1}\n",
        schema: { type: 'object', properties: { text: { type: 'string' } }, required: ['text'] }, front_via: null },
    ];
    tools.find((t) => t.name === 'act_type').enabled = false;
    let skills = [
      { name: 'weekly-report', description: '写周报时用：按“完成 / 进行中 / 下周计划 / 风险”四段整理，发给 @李雷前先给用户过目。', scope: 'brain', enabled: true, source: 'user', author: 'user', files: ['template.md'],
        updated: Date.now() / 1000 - 86400, chars: 420, body: '## 什么时候用\n用户说“写周报”“整理这周进展”时。\n\n## 步骤\n1. 读最近一周的飞书文档和日历\n2. 按四段整理：完成 / 进行中 / 下周计划 / 风险\n3. 用 ui_card 给用户过目，确认后再发\n\n## 注意\n- 数字要有出处\n- 不写形容词' },
      { name: 'meeting-manners', description: '用户在开会或打电话时：保持安静，除非被叫名字；需要提醒时只用字幕。', scope: 'front', enabled: true, source: 'user', author: 'genie', files: [],
        updated: Date.now() / 1000 - 3600 * 5, chars: 86, body: '- 听到多人对话、会议软件在前台时，默认在开会\n- 开会时只在被叫名字时回应，一句话说完\n- 有提醒就用字幕，不出声' },
    ];
    const cats = ['看', '指', '动', '界面', '记忆', '感官', '协作', '工具管理', '技能管理', '自定义', '生活'];
    const templates = { python: 'def run(args):\n    """args 是调用时传入的参数（dict）。返回值会交给模型；print 的内容也会保留。"""\n    name = args.get("name", "世界")\n    return {"greeting": f"你好，{name}！"}\n',
      shell: 'echo "你好，{{name}}"', http: 'https://api.example.com/search?q={{query}}' };
    return {
      'tools.list': () => ({ tools, categories: cats, templates, self_manage: true }),
      'tools.toggle': (p) => { const t = tools.find((x) => x.name === p.name); if (t.protected) throw { message: `${p.name} 是必需的工具，不能停用` }; t.enabled = p.enabled; return { ok: true }; },
      'tools.save': (p) => {
        const s = p.tool;
        if (!/^[a-z][a-z0-9_]{1,47}$/.test(s.name || '')) throw { message: '工具名用小写字母开头，只含小写字母、数字、下划线' };
        if ((s.description || '').length < 4) throw { message: '要写清楚描述：做什么、什么时候用、返回什么' };
        if (s.name !== p.original && tools.some((t) => t.name === s.name)) throw { message: `已经有叫 ${s.name} 的工具了` };
        const entry = { ...s, schema: s.params, source: 'custom', author: 'user', updated: Date.now() / 1000, protected: false, front_via: s.scopes.includes('front') ? `前台：delegate_task 写「用工具：${s.name} 要传的内容」。` : null };
        tools = tools.filter((t) => t.name !== (p.original || s.name)).concat([entry]);
        return { ok: true, tool: entry };
      },
      'tools.delete': (p) => { tools = tools.filter((t) => t.name !== p.name); return { ok: true }; },
      'tools.test': async (p) => { await wait(400); return p.tool.kind === 'python' && /def run/.test(p.tool.code) ? { ok: true, result: { result: { greeting: `你好，${p.args.name || '世界'}！` } } } : { ok: false, error: '浏览器预览里不能真的运行（在 App 里试）' }; },
      'skills.list': () => ({ skills }),
      'skills.get': (p) => { const s = skills.find((x) => x.name === p.name); return { skill: { ...s, raw: `---\nname: ${s.name}\ndescription: ${s.description}\nmetadata:\n  scope: ${s.scope}\n---\n\n${s.body}\n` } }; },
      'skills.save': (p) => {
        let s;
        if (p.raw) { const m = /name:\s*(.+)/.exec(p.raw), d = /description:\s*(.+)/.exec(p.raw); if (!m) throw { message: 'SKILL.md 开头要有 frontmatter，至少写 name 和 description' };
          s = { name: m[1].trim(), description: d ? d[1].trim() : '', scope: (/scope:\s*(\w+)/.exec(p.raw) || [])[1] || 'brain', body: p.raw.split(/^---$/m).slice(2).join('---').trim() }; }
        else s = { name: p.name, description: p.description, scope: p.scope, body: p.body };
        if (!/^[a-z0-9]+(-[a-z0-9]+)*$/.test(s.name || '')) throw { message: '技能名只能用小写字母、数字和连字符（如 weekly-report）' };
        if (!s.description) throw { message: '要写一句描述：做什么、什么时候用' };
        const it = { ...s, enabled: true, source: 'user', author: 'user', files: [], updated: Date.now() / 1000, chars: (s.body || '').length };
        skills = skills.filter((x) => x.name !== (p.original || s.name)).concat([it]);
        return { ok: true, skill: it };
      },
      'skills.delete': (p) => { skills = skills.filter((x) => x.name !== p.name); return { ok: true }; },
      'skills.toggle': (p) => { skills.find((x) => x.name === p.name).enabled = p.enabled; return { ok: true }; },
    };
  })();
  const M = {
    'app.get': () => app,
    'app.set': (p) => {
      if (p.key === 'voiceInput') {
        const mic = app.voiceInput, name = mic.devices.find(d => d.uid === p.value)?.name || '';
        app.voiceInput = { ...mic, uid: p.value, name, active: name || mic.system };
        return app;
      }
      app = { ...app, [p.key]: p.key === 'login' ? (p.value ? 'on' : 'off') : p.value };
      if (p.key === 'autoUpdate') update.auto = p.value;
      if (p.key === 'theme') { const t = THEMES.find((x) => x.id === p.value) || THEMES[0]; app.palette = { ion: t.ion, tide: t.tide, orchid: t.orchid, ember: t.ember }; }
      app.update = update; return app;
    },
    'app.act': () => ({}),
    'app.update': (p) => {
      const push = () => { app = { ...app, update: { ...update } }; Settings.event('app', app); };
      if (p.action === 'check') { update.state = 'checking'; setTimeout(() => { update.state = 'available'; update.checkedAt = Date.now() / 1000; push(); }, 900); }
      if (p.action === 'download' || p.action === 'install') {
        update.state = 'downloading'; update.progress = 0;
        const tm = setInterval(() => {
          update.progress = Math.min(1, update.progress + 0.12); push();
          if (update.progress >= 1) { clearInterval(tm); update.state = p.action === 'install' ? 'installing' : 'ready'; push(); }
        }, 300);
      }
      if (p.action === 'later') { update.state = 'available'; }
      if (p.action === 'skip') { update.skipped = true; }
      if (p.action === 'cancel') { update.state = 'available'; }
      app = { ...app, update: { ...update } };
      return app;
    },
    'voices.list': () => ({ current: values()['front.voice'] || '', voices: VOICES.map(([id, f, name, desc]) => ({ id, name, desc, kind: 'preset', seconds: 7 })) }),
    'voices.sample': (p) => ({ url: 'voices/' + (VOICES.find((v) => v[0] === (p.id || ''))?.[1] || 'zh-female-calm.wav') }),
    'voices.add': async (p) => { await wait(900); if (!p.recorded) throw { code: 'invalid', message: '浏览器里没法读本地文件（在 App 里试）' }; return { voice: { id: '/Users/me/Library/Application Support/OpenGenie/voices/' + (p.name || '我的声音') + '.wav', name: p.name || '我的声音', desc: '你自己的声音', kind: 'custom', seconds: 12.4 } }; },
    'app.voiceRecord': (p) => {
      clearInterval(recTimer);
      if (p.action === 'start') {
        recT = 0;
        recTimer = setInterval(() => { recT += 0.05; const syl = Math.abs(Math.sin(recT * 7.3)) * (0.5 + 0.5 * Math.random()); Settings.event('rec', { level: recT % 2.6 < 2.2 ? 0.25 + 0.65 * syl : 0.05, t: recT }); }, 50);
        return { max: 20 };
      }
      return p.action === 'stop' ? { path: '/tmp/og-voice-mock.wav', seconds: recT } : {};
    },
    'library.list': () => ({ items: lib, rev: libRev }),
    'library.search': (p) => { const q = (p.query || '').toLowerCase(); return { items: lib.filter((i) => (!p.kind || i.kind === p.kind) && [i.title, i.text, i.note, (i.tags || []).join(' '), i.name].join(' ').toLowerCase().includes(q)).map((i) => ({ ...i, snippet: i.text.slice(0, 60) })) }; },
    'library.get': (p) => ({ item: lib.find((i) => i.id === p.id) }),
    'library.add': (p) => { const it = p.text ? { id: 'i' + (lib.length + 10), kind: 'text', title: p.title || p.text.slice(0, 20), text: p.text, note: '', tags: [], source: 'user', created: tnow(), updated: tnow() }
      : { id: 'i' + (lib.length + 10), kind: 'image', title: p.name || '截图', text: '', note: '', tags: [], source: 'user', created: tnow(), updated: tnow(), name: p.name || 'shot.png', size: 1000, thumb: false };
      lib = [it, ...lib]; libRev++; return { item: it }; },
    'library.update': (p) => { const it = lib.find((i) => i.id === p.id); Object.assign(it, { title: p.title ?? it.title, note: p.note ?? it.note, tags: typeof p.tags === 'string' ? p.tags.split(/[,，\s]+/).filter(Boolean) : it.tags }); if (p.text != null) it.text = p.text; libRev++; return { item: it }; },
    'library.delete': (p) => { lib = lib.filter((i) => i.id !== p.id); libRev++; return { ok: true }; },
    'library.thumb': (p) => (THUMBS[p.id] ? { data: THUMBS[p.id], mime: 'image/svg+xml' } : { data: null }),
    'app.captureRegion': () => ({}), 'app.revealPath': () => ({}),
    'vault.info': () => ({ method: 'Touch ID', enabled: true }),
    'app.vaultReveal': async (p) => { await wait(700); return { value: p.id === 'i9' ? 'sk-proj-9Hc2…mock…QmX8' : 'mock-password-14' }; },
    'app.vaultCopy': async () => { await wait(700); return { ok: true, seconds: 30 }; },
    'vault.add': (p) => { const it = { id: 'i' + (lib.length + 20), kind: 'secret', title: p.name, account: p.account, hint: p.value.length + ' 位', note: p.note, tags: [], text: '', source: 'user', created: tnow(), updated: tnow(), used: 0 }; lib = [it, ...lib]; libRev++; return { item: it }; },
    'vault.set': (p) => ({ item: lib.find((i) => i.id === p.id) }),
    'vault.delete': (p) => { lib = lib.filter((i) => i.id !== p.id); libRev++; return { ok: true }; },
    'claude.status': () => ({ cli: '/opt/homebrew/bin/claude', tasks: [
      { id: 'cc3', title: '清理构建产物', folder: 'openGenie', status: 'running', turns: 1, waiting: '运行命令 `rm -rf apps/macos/build`', steps: ['读 scripts/build.sh'], result: '', error: '' },
      { id: 'cc2', title: '跑一下 openGenie 的测试', folder: 'openGenie', status: 'running', turns: 1, steps: ['读 pyproject.toml', '跑 core/.venv/bin/python core/tests/connectors_e2e.py', '跑 core/.venv/bin/python core/tests/library_e2e.py'], result: '', error: '' },
      { id: 'cc1', title: '修 Qwen-Audio 限流', folder: 'EA-Eval', status: 'done', turns: 2, steps: [], result: '加了指数退避和并发上限 4，重跑 120 条全部通过，没再出现 429。改了 providers/qwen_audio.py 和 config/eval.yaml。', error: '' }],
      sessions: [{ title: '🚀 官网与发布事项', folder: 'openGenie', state: 'working', last: tnow() - 30 }, { title: 'Eval任务', folder: 'EA-Eval', state: 'open', last: tnow() - 1200 },
                 { title: 'Edgebench平台功能建设', folder: 'EA-Eval', state: 'open', last: tnow() - 1500 }, { title: '日常工作', folder: 'work', state: 'closed', last: tnow() - 4000 }] }),
    // 欢迎引导: a permission is granted a moment after it is asked for (as if the user clicked Allow)
    'app.permit': (p) => { setTimeout(() => { app.permissions = { ...app.permissions, [p.target]: p.target === 'mic' ? 'granted' : true }; Settings.event('app', app); }, 1600); return { ok: true }; },
    'app.welcomeDone': () => ({ ok: true }),
    'app.orb': () => ({ ok: true }),
    'app.relaunch': () => ({ ok: true }),
    'services.list': () => ({ idle_stop: 10, services: mockServices }),
    'services.logs': (p) => ({ name: p.name, logs: '--- 2026-12-11 10:02:11 · genie starts: python3 server.py (PORT=51234) ---\nserving on 127.0.0.1:51234\nGET /count 200\nPOST /hit 200\nGET /count 200' }),
    'services.action': (p) => { mockServices = p.action === 'delete' ? mockServices.filter((x) => x.name !== p.name)
      : mockServices.map((x) => x.name !== p.name ? x : { ...x, state: p.action === 'stop' ? 'stopped' : 'running', uptime: p.action === 'stop' ? 0 : 1 }); return { ok: true }; },
    'app.savedCards': () => ({ cards: savedCards, rev: savedRev }),
    'app.cardRestore': (p) => { savedCards = savedCards.map((c) => c.id === p.id ? { ...c, onScreen: true } : c); return { ok: true }; },
    'app.cardDelete': (p) => { savedCards = savedCards.filter((c) => c.id !== p.id); savedRev++; app.savedCards = { count: savedCards.length, rev: savedRev }; return { ok: true }; },
    'app.cardRename': (p) => { savedCards = savedCards.map((c) => c.id === p.id ? { ...c, title: p.title } : c); return { ok: true }; },
    'claude.check': async () => { await wait(900); return { ok: true, ms: 3100, detail: 'claude 可以用（3.1 秒）' }; },
    'claude.stop': () => ({}),
    'feishu.status': () => fsView(),
    'integrations.list': () => ({ tools: igTools }),
    'integrations.install': async (p) => { await wait(900); const t = igTools.find((x) => x.key === p.key); t.state = 'on'; fs.rev++; return { ok: true, tool: t }; },
    'integrations.remove': async (p) => { await wait(400); const t = igTools.find((x) => x.key === p.key); t.state = 'off'; return { ok: true, tool: t }; },
    'feishu.begin': async () => { await wait(500); fs.reg = { state: 'waiting', url: 'https://open.feishu.cn/page/launcher?user_code=MOCK-7Q2X&from=onboard', user_code: 'MOCK-7Q2X', expires_in: 3600 };
      setTimeout(() => { if (fs.reg && fs.reg.state === 'waiting') { fs.reg.state = 'done'; fsBump(); setTimeout(() => { fs.reg = null; fs.configured = true; fs.owner = true; fsBump(); }, 1500); } }, 9000);
      fsBump(); return { ok: true, ...fs.reg }; },
    'feishu.cancel': () => { fs.reg = null; fsBump(); return { ok: true }; },
    'feishu.manual': async (p) => { await wait(800); if (!/^cli_/.test(p.app_id)) return { ok: false, error: 'App ID 应该是 cli_ 开头的一串字母数字' };
      fs.configured = true; fs.owner = false; fs.pending = []; fsBump(); setTimeout(() => { fs.pending = [{ open_id: 'ou_x', name: '小林', text: '在吗', at: Date.now() / 1000 }]; fsBump(); }, 4000); return { ok: true }; },
    'feishu.check': async () => { await wait(600); return { ok: true, detail: '连上了，在线' }; },
    'feishu.test': async () => { await wait(500); return { ok: true }; },
    'feishu.unbind': () => { fs.configured = false; fs.owner = false; fs.reg = null; fsBump(); return { ok: true }; },
    'feishu.bind': () => { fs.owner = true; fs.pending = []; fsBump(); return { ok: true }; },
    'feishu.dismiss': () => { fs.pending = []; fsBump(); return { ok: true }; },
    'app.openURL': (p) => { window.open(p.url, '_blank'); return {}; },
    'app.qr': () => {   // a stand-in pattern (the app draws the real QR code)
      const c = document.createElement('canvas'), n = 29, k = 6; c.width = c.height = n * k; const g = c.getContext('2d');
      g.fillStyle = '#fff'; g.fillRect(0, 0, n * k, n * k); g.fillStyle = '#000';
      for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) { const f = (a, b) => x >= a && x < a + 7 && y >= b && y < b + 7; const fin = f(0, 0) || f(n - 7, 0) || f(0, n - 7);
        const on = fin ? !((x % (n - 7) === 1 || x % (n - 7) === 5 || y % (n - 7) === 1 || y % (n - 7) === 5) && !(x % (n - 7) > 1 && x % (n - 7) < 5 && y % (n - 7) > 1 && y % (n - 7) < 5)) : Math.sin(x * 12.9898 + y * 78.233) * 43758.5453 % 1 > 0.5;
        if (on) g.fillRect(x * k, y * k, k, k); }
      return { png: c.toDataURL('image/png').split(',')[1] }; },
    'shell.window': (p) => { shellUntil = p.seconds ? Date.now() / 1000 + p.seconds : 0; return { window_until: shellUntil }; },
    'voices.remove': () => ({ ok: true }),
    'app.confirm': (p) => ({ ok: confirm(p.title + '\n' + (p.message || '')) }),
    'app.open': () => ({}), 'app.restartCore': () => ({}), 'app.pickFile': () => ({ path: '/Users/me/voices/genie-warm.wav' }),
    'settings.get': () => {
      const v = values(), s = {};
      for (const k of SECRET) { s[k] = !!v[k]; }
      return { values: v, sources: sources(), defaults: D, secrets: s };
    },
    'settings.set': (p) => {
      for (const [k, v] of Object.entries(p.values)) {
        if (!(k in D)) throw { code: 'invalid', message: `未知设置 ${k}` };
        if (k === 'brain.temperature' && (v < 0 || v > 2)) throw { code: 'invalid', message: '温度要在 0–2 之间' };
        if (v === '' && (k in user)) delete user[k]; else if (v !== '') user[k] = SECRET.has(k) ? `${String(v).slice(0, 3)}…${String(v).slice(-4)}` : v;
      }
      setTimeout(push, 50);
      const k = Object.keys(p.values)[0];
      return { ok: true, effect: ['front.enabled','front.cua_mode'].includes(k) ? 'core' : k.startsWith('front.') || k.startsWith('asr.') ? 'front' : 'hot' };
    },
    'settings.reset': (p) => { p.keys.forEach((k) => delete user[k]); setTimeout(push, 50); return { ok: true, effect: 'hot' }; },
    'settings.test': async (p) => { await wait(700); return p.target === 'asr' ? { ok: false, ms: 812, detail: 'HTTP 401 密钥无效' } : { ok: true, ms: p.target === 'brain' ? 412 : 233, detail: p.target === 'brain' ? '回复"在呢"' : 'protocol 5 · profile example-realtime · 队列 0' }; },
    'settings.models': async () => { await wait(500); return { models: ['example-vision', 'example-chat'] }; },
    'prompts.list': () => ({ prompts }),
    'prompts.set': (p) => { const x = prompts.find((q) => q.name === p.name); x.text = p.text; x.modified = p.text !== x.default_text; return { ok: true, effect: p.name.startsWith('front') ? 'front' : 'hot' }; },
    'prompts.reset': (p) => { const x = prompts.find((q) => q.name === p.name); x.text = x.default_text; x.modified = false; return { ok: true, effect: 'hot', text: x.text }; },
    'prompts.preview': (p) => { const t = (p.target === 'front' ? prompts[1].text : prompts[2].text).replaceAll('{{name}}', values()['assistant.name']) + '\n\n补充规范：\n- ' + values()['behavior.rules'].join('\n- '); return { text: t, chars: t.length }; },
    'memory.list': () => ({ items: memory }),
    'memory.add': (p) => { const it = { id: 'm' + (memory.length + 10), text: p.text, source: 'user', created: Date.now() / 1000, updated: Date.now() / 1000 }; memory = [it, ...memory]; return { item: it }; },
    'memory.update': (p) => { const it = memory.find((m) => m.id === p.id); it.text = p.text; it.updated = Date.now() / 1000; return { item: it }; },
    'memory.delete': (p) => { memory = memory.filter((m) => m.id !== p.id); return { ok: true }; },
    'memory.clear': () => { memory = []; return { ok: true }; },
    'core.status': () => status(),
    'connectors.list': () => listing(),
    'connectors.create': (p) => { const c = { id: 'cx_' + Math.random().toString(16).slice(2, 10), name: p.name, description: p.description || '', color: '#5EE6C8', token: 'gk_…', enabled: true,
      perms: { speak: true, wake: true, ask: true, card: true, task: false, secret: true }, origin: 'manual', created: tnow(), last_seen: 0, stats: { in: 0, out: 0 }, live: false, online: false,
      triggers: (p.triggers || []).map((t) => trig(t.name, t.level || 'notify', t.description || '')) }; cx = [...cx, c]; bump(); return { connector: c, ...snips(c) }; },
    'connectors.create_from_template': (p) => { const t = PLG.templates().find((x) => x.plugin_id === p.plugin && x.id === p.template);
      if (!t) throw { code: 'invalid', message: '这个插件已经停用了：启用后才能用它的连接器模板' };
      const r = M['connectors.create']({ name: t.name, description: t.description, triggers: t.triggers });
      Object.assign(r.connector, { origin: 'plugin', plugin: t.plugin_id, template: t.id, color: t.color || r.connector.color, perms: { ...r.connector.perms, ...t.perms } }); return r; },
    'connectors.update': (p) => { const c = cx.find((x) => x.id === p.id); if (p.name) c.name = p.name; if ('enabled' in p) c.enabled = p.enabled; if (p.perms) Object.assign(c.perms, p.perms);
      if (p.trigger) { const t = c.triggers.find((x) => x.name === p.trigger.name); if ('override' in p.trigger) { t.override = p.trigger.override; t.effective = t.override || t.level; } if ('enabled' in p.trigger) t.enabled = p.trigger.enabled; }
      bump(); return { connector: c }; },
    'connectors.delete': (p) => { cx = cx.filter((x) => x.id !== p.id); bump(); return { ok: true }; },
    'connectors.rotate': (p) => { const c = cx.find((x) => x.id === p.id); bump(); return { connector: c, ...snips(c) }; },
    'connectors.snippets': (p) => snips(cx.find((x) => x.id === p.id)),
    'connectors.pair': (p) => { const q = pairings.find((x) => x.id === p.id); pairings = pairings.filter((x) => x.id !== p.id);
      if (p.ok && q) cx = [...cx, { id: 'cx_99', name: q.name, description: q.description, color: '#C48BFF', token: 'gk_…', enabled: true, perms: { speak: true, wake: true, ask: true, card: true, task: false, secret: true }, origin: 'paired', created: tnow(), last_seen: tnow(), stats: { in: 0, out: 0 }, live: true, online: true, triggers: [trig('task.done', 'notify', '')] }];
      bump(); return { ok: true }; },
    'connectors.reply': (p) => { asks = asks.filter((x) => x.id !== p.ask); bump(); return { ok: true }; },
    'connectors.test': () => ({ ok: true, delivered: 'subtitle' }),
  };
  Object.assign(M, TBX);
  Object.assign(M, PLG.methods);
  return {
    async call(method, params) {
      await wait(40);
      const f = M[method];
      if (!f) throw { code: 'unknown', message: `mock: ${method}` };
      try { return await f(params || {}); } catch (e) { throw e.message ? e : { message: String(e) }; }
    },
    boot() {
      // stand-in for the window's dark vibrancy
      document.documentElement.style.background = '#0c0c12';
      Settings.event('app', app);
      setTimeout(() => Settings.event('core', { connected: false, status: {} }), 50);
      setTimeout(push, 900);
      // a pretend microphone: now and then "you" say something, so the listening ring has a voice to follow
      const speak = () => {
        if (app.voiceOn && !document.hidden) {
          const n = 30 + Math.floor(Math.random() * 30); let i = 0;
          const tm = setInterval(() => {
            const syl = Math.abs(Math.sin(i * 0.9)) * (0.55 + 0.45 * Math.random());
            Settings.event('level', i < n ? 0.25 + 0.6 * syl : 0);
            if (++i > n) clearInterval(tm);
          }, 50);
        }
        setTimeout(speak, 6000 + Math.random() * 6000);
      };
      setTimeout(speak, 3500);
      const sec = location.hash.slice(1);
      if (sec === 'welcome') {   // the first run, as a new user sees it: nothing granted, nothing configured
        app.permissions = { ax: false, screen: false, mic: 'ask' };
        setTimeout(() => Settings.welcome(), 300);
      } else if (sec) setTimeout(() => Settings.go(sec), 1200);
      void eff;
    },
  };
})();
