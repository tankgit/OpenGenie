'use strict';

const $ = id => document.getElementById(id);
const lanes = {
  all: '全部频道',
  audio_mic: '麦克风输入',
  audio_o5: 'O5 原始语音',
  audio_play: 'App 播放音频',
  input: '输入 / ASR',
  front: 'O5 前台',
  decision: '语义判别',
  route: '队列 / 路由',
  brain: '后台规划',
  tool: '工具 / 桌面',
  system: '系统',
  app: 'App 日志',
  protocol: 'O5 协议',
  queue: '任务队列',
  context: '上下文回传',
  task_tree: '后台任务树',
};
const laneOrder = ['input', 'audio_mic', 'audio_o5', 'audio_play', 'front', 'protocol', 'queue', 'task_tree', 'context', 'system', 'app'];
const rawLaneOrder = ['input', 'audio_mic', 'audio_o5', 'audio_play', 'front', 'protocol', 'queue', 'route', 'brain', 'tool', 'context', 'decision', 'system', 'app'];
const laneColors = {
  audio_mic: '#70d6a8', audio_o5: '#819eff', audio_play: '#e8b363', input: '#63b6ff',
  front: '#65dcd0', decision: '#b9a0ff', route: '#f2b56d', brain: '#bd91ff',
  tool: '#ff9d6f', system: '#9aaabe', app: '#7cc88f', task_tree: '#d8a6ff', unknown: '#a5afbd',
};
const states = {live:'在线',connecting:'连接中',asleep:'休眠',unconfigured:'未配置',off:'已关闭',error:'连接异常'};
const rowLimit = 4000, charLimit = 12 * 1024 * 1024, audioClipLimit = 240, audioCharLimit = 36 * 1024 * 1024;
// Keep evicted raw records (no DOM nodes or search indexes) only until Clear/Close.
// Leave headroom for a final Bridge batch and the JSON envelope before pausing.
const captureLimit = 112 * 1024 * 1024;
const encoder = new TextEncoder();
let earlierRows = [], earlierClips = [], captureBytes = 0, captureFull = false;
const maxTimelineSpan = 6 * 60 * 60 * 1000;

let rows = [], clips = [], chars = 0, audioChars = 0;
let modules = new Set(), modulesSignature = '';
let current = null, paired = null, visible = [];
let projection = null, flowProjection = null, detailEnd = null, detailStart = null;
let detailFrames = [];
let simplifiedTimeline = true;
let lane = 'all', moduleFilter = '', group = '', query = '', issuesOnly = false, fragments = false;
let online = false, recording = true, audioRecording = true, liveData = false, importedLabel = '';
let viewMode = 'timeline', following = true, windowMs = 30000;
let viewStart = 0, viewEnd = 30000, viewInitialized = false;
let lastStats = {}, copyTimer = null, renderTimer = null, detailAudioURL = '';
let drag = null, uidSeq = 0, hoverTip = null, hoverTarget = null, optionDown = false;

const post = data => window.webkit?.messageHandlers.debug.postMessage(data);
const pad = (n, w = 2) => String(n).padStart(w, '0');
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function clock(at, withMs = true) {
  const d = new Date(Number(at) || 0);
  const base = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  return withMs ? `${base}.${pad(d.getMilliseconds(), 3)}` : base;
}
function duration(ms) {
  if (ms == null || !Number.isFinite(Number(ms))) return '';
  const v = Number(ms);
  if (Math.abs(v) < 1000) return `${v < 10 ? v.toFixed(1) : Math.round(v)} ms`;
  if (Math.abs(v) < 60000) return `${(v / 1000).toFixed(v < 10000 ? 2 : 1)} s`;
  return `${Math.floor(v / 60000)}m ${Math.round((v % 60000) / 1000)}s`;
}
function bytes(n) {
  const v = Number(n) || 0;
  if (v < 1024) return `${Math.round(v)} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  return `${(v / (1024 * 1024)).toFixed(2)} MB`;
}
function laneName(id) { return lanes[id] || id || '未知'; }
function laneClass(id) { return `lane-${String(id || 'unknown').replace(/[^a-zA-Z0-9_-]/g, '_')}`; }
function laneColor(id) { return laneColors[id] || laneColors.unknown; }
function badge(text, id) { return el('span', text, `badge ${laneClass(id)}`); }
function pressed(id, value) { $(id).setAttribute('aria-pressed', String(!!value)); }
function mediaSource(media) {
  if (typeof media?.b64 !== 'string' || !media.b64) return '';
  const mime = media.mime || 'image/jpeg';
  if (!['image/jpeg', 'image/png', 'image/webp'].includes(mime)) return '';
  return `data:${mime};base64,${media.b64}`;
}
function rowMedia(row) {
  if (!row || typeof row !== 'object') return [];
  const values = [];
  if (row.media && mediaSource(row.media)) values.push(row.media);
  if (row.data && typeof row.data === 'object' && row.data.media && mediaSource(row.data.media)) values.push(row.data.media);
  return values;
}
function eventMedia(event) {
  if (!event) return [];
  const seen = new Set();
  const out = [];
  for (const part of event.parts || []) {
    for (const media of rowMedia(part.r)) {
      const key = media.b64;
      if (!seen.has(key)) { seen.add(key); out.push({...media, relation: 'event'}); }
    }
  }
  // A screenshot response owns its own frame, including in the raw view.
  const first = event.parts?.[0]?.r;
  if (out.length || !first || first.title.includes('see.screenshot')) return out;
  const frames = nearbyCaptures(event, 'see.screenshot').filter(item => rowMedia(item.r).length);
  if (!frames.length) return out;
  // The observation timestamp is emitted just after the screenshot returns.
  if (first.data?.event === 'obs') {
    const capture = frames.findLast(item => item.at <= event.end);
    return capture && first.data.image !== false ? rowMedia(capture.r) : [];
  }
  if (first.data?.event === 'task_start') {
    const inside = frames.filter(item => item.at >= event.at && item.at <= event.end);
    if (!inside.length) return [];
    out.push({...rowMedia(inside[0].r)[0], relation:'before'});
    if (inside.length > 1) out.push({...rowMedia(inside.at(-1).r)[0], relation:'after'});
    return out;
  }
  const before = frames.findLast(item => item.at <= event.at);
  const after = frames.find(item => item.at >= event.end && item !== before);
  if (before) out.push({...rowMedia(before.r)[0], relation: 'before'});
  if (after) out.push({...rowMedia(after.r)[0], relation: 'after'});
  return out;
}
function nearbyCaptures(event, method) {
  const first = event.parts[0].r;
  if (!first || !['brain', 'tool'].includes(event.lane || first.lane)) return [];
  const link = first.link?.id;
  if (!link && !first.group && !first.task) return [];
  // A single voice turn can dispatch several jobs. Prefer the dispatch ID,
  // falling back to the running interval for logs predating dispatch IDs.
  const run = event.flow?.run;
  const start = run?.started ?? run?.at ?? -Infinity;
  const end = run?.parts.length > 1 && run.end > start ? run.end : Infinity;
  const candidates = [];
  for (const item of timeline().captures.get(method)) {
    const r = item.r;
    if (r.group !== first.group) continue;
    if (link || r.link?.id) {
      if (link !== r.link?.id) continue;
    } else if ((r.task || '') !== (first.task || '') || item.at < start || item.at > end) continue;
    if (item.at >= event.at - 1600 && item.at <= event.end + 1600) candidates.push(item);
  }
  return candidates;
}
function eventAX(event) {
  if (!event) return null;
  const own = event.parts?.map(part => part.r?.data).find(d => d && typeof d === 'object' &&
    (d.ax === true || d.ax_total != null || Array.isArray(d.windows)));
  if (own) return own;
  let best = null;
  for (const item of nearbyCaptures(event, 'see.ax_elements')) {
    const d = item.r.data;
    if (!d || typeof d !== 'object') continue;
    if (!best || Math.abs(item.at - event.at) < Math.abs(best.at - event.at)) best = {data: d, at: item.at};
  }
  return best?.data || null;
}
function mediaImage(media, className = '') {
  const src = mediaSource(media);
  if (!src) return null;
  const image = el('img', null, className);
  image.onerror = () => {
    if (className === 'screen-preview-image') image.replaceWith(el('div', '截图数据损坏，无法预览', 'description'));
    else image.remove();
  };
  image.src = src;
  image.alt = '操作画面截图';
  image.draggable = false;
  return image;
}

function frameLabel(item, index) {
  const size = item.pixels || item.rect?.slice?.(2, 4);
  const relation = item.relation === 'before' ? '操作前' : item.relation === 'after' ? '操作后' :
    (index ? `画面 ${index + 1}` : '当前画面');
  return Array.isArray(size) && size.length === 2 ? `${relation} · ${size[0]}×${size[1]}` : relation;
}
function saveFrame(item) {
  post({action:'save_image', mime:item.mime || 'image/jpeg', data:item.b64});
}

// Keep a stable pair while live batches replace the selection or rebuild the tracks.
let gallery = [], frameIndex = 0;
function actualSize(on) {
  const stage = $('viewer-stage');
  stage.classList.toggle('actual', on);
  pressed('viewer-fit', !on);
  pressed('viewer-actual', on);
  stage.scrollTo(0, 0);
}
function showFrame(index) {
  if (!gallery[index]) return;
  frameIndex = index;
  const item = gallery[index];
  $('viewer-label').textContent = frameLabel(item, index);
  $('viewer-count').textContent = `${index + 1} / ${gallery.length}`;
  $('viewer-prev').disabled = !index;
  $('viewer-next').disabled = index === gallery.length - 1;
  const stage = $('viewer-stage');
  const image = mediaImage(item, 'viewer-image');
  $('viewer-save').disabled = true;
  image.onload = () => { if (stage.contains(image)) $('viewer-save').disabled = false; };
  image.onerror = () => image.replaceWith(el('div', '截图数据损坏，无法预览', 'description'));
  image.onclick = () => actualSize(!stage.classList.contains('actual'));
  stage.replaceChildren(image);
  stage.scrollTo(0, 0);
}
function previewFrames(frames, index) {
  clearHover();
  gallery = frames;
  actualSize(false);
  showFrame(index);
  $('viewer').showModal();
}
function setupViewer() {
  const dialog = $('viewer');
  $('viewer-close').onclick = () => dialog.close();
  $('viewer-prev').onclick = () => showFrame(frameIndex - 1);
  $('viewer-next').onclick = () => showFrame(frameIndex + 1);
  $('viewer-fit').onclick = () => actualSize(false);
  $('viewer-actual').onclick = () => actualSize(true);
  $('viewer-save').onclick = () => saveFrame(gallery[frameIndex]);
  dialog.onclick = e => { if (e.target === dialog || e.target === $('viewer-stage')) dialog.close(); };
  dialog.onclose = () => {
    if (dialog.open) return;
    gallery = [];
    $('viewer-stage').replaceChildren();
    if (dialog.contains($('file-notice'))) document.body.append($('file-notice'));
  };
  dialog.onkeydown = event => {
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault();
      showFrame(frameIndex + (event.key === 'ArrowLeft' ? -1 : 1));
    }
  };
}
function axNodeCount(value) {
  if (!value || typeof value !== 'object') return 0;
  let count = 0;
  const visit = node => {
    if (!node || typeof node !== 'object' || count > 5000) return;
    if (Array.isArray(node)) { for (const item of node) visit(item); return; }
    if (node.role || node.ax_role || node.element || node.children || node.nodes) count++;
    for (const key of ['children', 'nodes', 'windows']) if (node[key]) visit(node[key]);
  };
  visit(value);
  return count;
}

function wrapRow(r) {
  const {media, ...fields} = r;
  const source = JSON.stringify(fields);
  const search = source.toLowerCase();
  const imageSize = media == null ? 0 : JSON.stringify(media).length;
  return {kind: 'row', uid: `r${++uidSeq}`, r, at: Number(r.at) || 0, search,
    chars: search.length + imageSize, bytes: encoder.encode(source).length + imageSize + 12};
}
function wrapClip(c) {
  const meta = {...c};
  delete meta.pcm;
  return { kind: 'clip', uid: c.id || `a${++uidSeq}`, c, at: Number(c.at) || 0, search: JSON.stringify(meta).toLowerCase() };
}
function itemLane(item) { return item.kind === 'clip' ? item.c.lane : item.r.lane; }
function itemModule(item) {
  if (item.kind === 'clip') return item.c.module || 'audio';
  return item.r.module || item.r.origin || '';
}
function itemGroup(item) { return item.kind === 'clip' ? (item.c.group || '') : (item.r.group || ''); }
function sortedItems() {
  return rows.concat(clips).sort((a, b) => a.at - b.at);
}
function timeline() {
  if (!projection) {
    projection = DebugTimeline.project(rows.concat(clips));
    projection.captures = new Map();
    for (const method of ['see.screenshot', 'see.ax_elements']) {
      const title = `Core → App · ${method} · 返回`;
      projection.captures.set(method, rows.filter(item => item.r.title === title).sort((a,b) => a.at - b.at));
    }
  }
  return projection;
}
function flow() {
  if (!flowProjection) flowProjection = DebugFlow.build(timeline());
  return flowProjection;
}
function eventLane(event) { return event?.displayLane || event?.lane || itemLane(event?.parts?.[0]); }
function rawMatches(item, {ignoreLane = false} = {}) {
  if (!ignoreLane && lane !== 'all' && lane !== itemLane(item)) return false;
  if (moduleFilter && moduleFilter !== itemModule(item)) return false;
  if (group && group !== itemGroup(item)) return false;
  if (issuesOnly && !(item.kind === 'row' && item.r.level)) return false;
  if (item.kind === 'row') {
    if (!fragments && !query && !issuesOnly && item.r.title === '输出片段') return false;
    if (query && !item.search.includes(query)) return false;
  } else if (query && !item.search.includes(query)) return false;
  return true;
}
function flowMatches(event) {
  if (lane !== 'all') {
    const sourceLane = event.displayLane === 'task_tree' ? event.lane : eventLane(event);
    if (eventLane(event) !== lane && sourceLane !== lane) return false;
  }
  if (moduleFilter && !event.parts.some(item => itemModule(item) === moduleFilter)) return false;
  if (group && !event.parts.some(item => itemGroup(item) === group)) return false;
  if (issuesOnly && !event.parts.some(item => item.kind === 'row' && item.r.level)) return false;
  if (!fragments && !query && !issuesOnly && event.parts.every(item => item.kind === 'row' && item.r.title === '输出片段')) return false;
  if (query) {
    const haystack = JSON.stringify({title:event.title, goal:event.goal, reason:event.reason, parts:event.parts.map(item => item.search)}).toLowerCase();
    if (!haystack.includes(query)) return false;
  }
  return true;
}
function eventFor(item) {
  if (simplifiedTimeline) return flow().flowByItem.get(item) || timeline().byItem.get(item);
  return timeline().byItem.get(item);
}
function eventRange(event) {
  const {at, end, parts} = event;
  if (end <= at && parts.length === 1) return clock(at);
  return `${clock(at)} → ${clock(end)} · ${duration(end - at)}`;
}
function matches(item) { return rawMatches(item); }

function ensureLaneOptions(ids = []) {
  const select = $('lane-select');
  const known = new Set([...select.options].map(o => o.value));
  for (const id of ids) if (id && !known.has(id)) {
    const option = el('option', laneName(id));
    option.value = id;
    select.append(option);
    known.add(id);
  }
  select.value = lane;
}
function ensureModuleOptions() {
  const next = new Set();
  for (const item of rows.concat(clips)) {
    const mod = itemModule(item);
    if (mod) next.add(mod);
  }
  const signature = [...next].sort().join('\n');
  if (signature === modulesSignature) return;
  modulesSignature = signature;
  modules = next;
  const select = $('module-select');
  if (moduleFilter && !modules.has(moduleFilter)) moduleFilter = '';
  select.replaceChildren();
  const all = el('option', '全部模块');
  all.value = '';
  select.append(all);
  for (const mod of [...modules].sort()) {
    const option = el('option', mod);
    option.value = mod;
    select.append(option);
  }
  select.value = moduleFilter;
}

function updateChrome() {
  const warn = rows.reduce((n, item) => n + (item.r.level === 'warn' ? 1 : 0), 0);
  const err = rows.reduce((n, item) => n + (item.r.level === 'error' ? 1 : 0), 0);
  $('issues').replaceChildren(el('span', warn, 'warn'), ' / ', el('span', err, 'error'));
  const rawAudioBytes = Math.round(audioChars * 3 / 4);
  $('audio-meta').textContent = `${clips.length} · ${bytes(rawAudioBytes)}`;
  $('audio-meta').title = `保留 ${clips.length} 段，约 ${bytes(rawAudioBytes)} PCM 音频数据`;
  $('retention').textContent = `事件 ${rows.length}` + (earlierRows.length ? ` · ZIP 共 ${rows.length + earlierRows.length} 条` : '');
  $('audio-retention').textContent = `音频 ${clips.length} 段 · ${bytes(rawAudioBytes)}` +
    (earlierClips.length ? ` · ZIP 共 ${clips.length + earlierClips.length} 段` : '');
  const lost = (Number(lastStats.lost) || 0) + (Number(lastStats.audio_lost) || 0);
  $('loss').textContent = [captureFull ? '已达采集上限，请导出后清空' : '', lost ? `本次采集丢失 ${lost} 项` : ''].filter(Boolean).join(' · ');
  $('focus').hidden = !group;
  $('focus').textContent = `${group} ×`;
  $('timeline-tools').hidden = viewMode !== 'timeline';
}

function renderStats() {
  const s = lastStats || {};
  $('front').textContent = `前台　${s.model || 'O5'} · ${states[s.state] || s.state || '—'}`;
  $('front').title = $('front').textContent;
  $('brain').textContent = `后台　${s.brain || '—'}`;
  $('brain').title = $('brain').textContent;
  $('mode').textContent = s.skydive ? 'Skydive' + (s.planner ? ' + Planner' : '') : '';
  for (const id of ['first', 'play', 'backlog']) $(id).textContent = s[id] == null ? '—' : Math.round(s[id]);
  $('skips').textContent = `${s.quiet_skipped || 0} / ${(s.dropped || 0) + (s.missing_frame || 0)}`;
  $('skips').parentNode.title = `核心累计 · 跳过静音 ${s.quiet_skipped || 0} · 积压丢弃 ${s.dropped || 0} · 缺画面 ${s.missing_frame || 0}`;
  $('backlog').parentNode.title = `当前会话已发送 ${s.sent || 0} 个单元 · 最后提交序号 ${s.committed ?? '—'}`;
  updateChrome();
}
function stats(s) {
  if (s && typeof s === 'object') lastStats = {...lastStats, ...s};
  renderStats();
}

function setStateText() {
  const state = $('state');
  if (importedLabel && !liveData) {
    state.textContent = importedLabel;
    state.classList.remove('live');
  } else if (!online) {
    state.textContent = '核心离线';
    state.classList.remove('live');
  } else if (!recording) {
    state.textContent = '已暂停';
    state.classList.remove('live');
  } else if (liveData) {
    state.textContent = '采集中';
    state.classList.add('live');
  } else {
    state.textContent = '正在连接';
    state.classList.remove('live');
  }
}
function syncButtons() {
  $('record').disabled = captureFull;
  $('record').textContent = recording ? '暂停采集' : '继续采集';
  $('audio-toggle').textContent = audioRecording ? '音频：开' : '音频：关';
  pressed('audio-toggle', audioRecording);
  pressed('follow', following);
  $('follow').textContent = following ? '跟随最新 ↓' : '回到最新 ↓';
}

/* ---------- detail rendering ---------- */

function clearDetailAudioURL() {
  if (detailAudioURL) {
    URL.revokeObjectURL(detailAudioURL);
    detailAudioURL = '';
  }
}
function jsonView(value) {
  const pre = el('pre', null, 'json-view');
  let text;
  try { text = JSON.stringify(value, null, 2); } catch (_) { text = String(value); }
  if (text == null) text = String(value);
  const tokens = /"(?:[^"\\]|\\.)*":?|\b(?:true|false|null)\b|-?\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?/g;
  let last = 0;
  for (const match of text.matchAll(tokens)) {
    const t = match[0];
    pre.append(text.slice(last, match.index), el('span', t, t.endsWith(':') ? 'key' : t.startsWith('"') ? 'string' : 'literal'));
    last = match.index + t.length;
  }
  pre.append(text.slice(last));
  return pre;
}
function readableText(d) {
  if (typeof d === 'string') return d;
  if (!d || typeof d !== 'object') return '';
  const out = [];
  for (const key of ['message', 'full_text', 'text', 'say', 'detail', 'error']) {
    if (typeof d[key] === 'string' && d[key] && !out.includes(d[key])) out.push(d[key]);
  }
  if (Array.isArray(d.content)) {
    const text = d.content.map(b => {
      if (typeof b === 'string') return b;
      if (b && typeof b.text === 'string') return b.text;
      if (b && b.input) return JSON.stringify(b.input);
      return '';
    }).filter(Boolean).join('\n');
    if (text && !out.includes(text)) out.push(text);
  }
  return out.join('\n');
}
function makeWaveCanvas(peaks, color, width = 240, height = 44) {
  const canvas = el('canvas');
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext('2d');
  if (!ctx) return canvas;
  ctx.clearRect(0, 0, width, height);
  const list = Array.isArray(peaks) && peaks.length ? peaks : [0];
  const step = width / list.length;
  const bar = Math.max(1, Math.floor(step * .62));
  ctx.fillStyle = color;
  for (let i = 0; i < list.length; i++) {
    const v = clamp(Number(list[i]) || 0, 0, 1);
    const h = Math.max(1, v * (height - 8));
    const x = Math.round(i * step + (step - bar) / 2);
    ctx.fillRect(x, Math.round((height - h) / 2), bar, Math.round(h));
  }
  return canvas;
}
function findPair() {
  const parts = current && eventFor(current)?.parts;
  paired = viewMode === 'list' && parts?.length > 1 ? (current === parts[0] ? parts.at(-1) : parts[0]) : null;
  $('pair').hidden = !paired;
  if (paired) $('pair').textContent = paired === parts[0] ? '查看开始' : '查看结束';
}
function markSelectedDom() {
  for (const node of document.querySelectorAll('.selected')) node.classList.remove('selected');
  $('tracks').querySelector('.tick-selection')?.remove();
  if (!current) return;
  const target = viewMode === 'timeline' ? eventFor(current)?.parts[0] : current;
  if (viewMode === 'list') {
    if (target.node?.isConnected) target.node.classList.add('selected');
  } else {
    const chip = drawn.get(target);
    if (!chip) return;
    if (chip instanceof HTMLElement) chip.classList.add('selected');
    else {
      const mark = el('div', null, 'tick-selection');
      mark.style.left = `${chip.left}px`;
      mark.style.top = `${chip.top}px`;
      mark.style.height = `${chip.height}px`;
      chip.track.append(mark);
    }
  }
}
function renderClipDetail(c) {
  const box = $('detail');
  const meta = el('div', null, 'meta');
  meta.append(badge(laneName(c.lane), c.lane), el('span', `${clock(c.at)} → ${clock(Number(c.at) + Number(c.durationMs || 0))}`),
    el('span', `${c.sampleRate || '—'} Hz`, 'tag'), el('span', c.encoding || 'pcm_s16le', 'tag'));
  if (c.group) {
    const groupBtn = el('button', group ? `${c.group} ×` : `只看 ${c.group}`);
    groupBtn.onclick = () => { group = group ? '' : c.group; render(); };
    meta.append(groupBtn);
  }
  if (c.task) meta.append(el('span', c.task, 'tag'));
  box.append(meta, el('h2', c.label || '音频片段'));

  const grid = el('div', null, 'stat-grid');
  const addStat = (name, value) => { const cell = el('div', null, 'stat'); cell.append(el('span', name), el('b', String(value))); grid.append(cell); };
  addStat('时长', duration(c.durationMs));
  addStat('采样率', `${c.sampleRate || '—'} Hz`);
  addStat('数据量', bytes(c.bytes || Math.round((c.pcm || '').length * .75)));
  addStat('峰值', c.peak == null ? '—' : `${Math.round(Number(c.peak) * 100)}%`);
  addStat('RMS', c.rms == null ? '—' : `${Math.round(Number(c.rms) * 100)}%`);
  addStat('片段 ID', c.id || '—');
  box.append(grid);

  const wav = wavBuffer(c);
  if (wav) {
    detailAudioURL = URL.createObjectURL(new Blob([wav], {type: 'audio/wav'}));
    const audio = el('audio');
    audio.controls = true;
    audio.preload = 'metadata';
    audio.src = detailAudioURL;
    box.append(audio);
    const save = el('button', '下载 WAV', 'download-link');
    save.onclick = () => post({
      action: 'save_audio',
      name: `genie-${c.kind || 'audio'}-${String(c.at || Date.now())}.wav`,
      data: bytesToBase64(new Uint8Array(wav)),
    });
    box.append(save);
  } else {
    box.append(el('div', '此片段没有可解码的 PCM 数据。', 'description'));
  }
  const wave = makeWaveCanvas(c.peaks, laneColor(c.lane), 640, 96);
  wave.className = 'waveform';
  box.append(wave);
  if (c.meta && typeof c.meta === 'object') {
    const text = typeof c.meta.text === 'string' ? c.meta.text : '';
    if (text) box.append(el('div', text, 'readable'));
  }
  const metaOnly = {...c};
  delete metaOnly.pcm;
  const details = el('details', null, 'payload');
  details.open = true;
  details.append(el('summary', '音频元数据 · JSON'), jsonView(metaOnly));
  box.append(details);
}
function renderRowDetail(r, box = $('detail'), event = null) {
  const shown = event ? {...r, lane: event.lane || r.lane, title: event.title || r.title, level: event.level || r.level} : r;
  const meta = el('div', null, 'meta');
  const shownLane = event ? eventLane(event) : shown.lane;
  meta.append(badge(laneName(shownLane), shownLane));
  if (event && event.displayLane === 'task_tree' && event.lane && event.lane !== 'task_tree') {
    meta.append(el('span', `来源 · ${laneName(event.lane)}`, 'tag'));
  }
  if (!event) meta.append(el('span', clock(r.at)));
  if (!event && r.ms != null) meta.append(el('span', duration(r.ms), 'tag'));
  if (event && r.title === '首个应用动作核对' && r.ms != null) meta.append(el('span', `距开口 ${duration(r.ms)}`, 'tag'));
  if (shown.module) meta.append(el('span', shown.module, 'tag'));
  if (shown.origin && shown.origin !== shown.module) meta.append(el('span', shown.origin, 'tag'));
  if (shown.level) meta.append(el('span', shown.level === 'error' ? '错误' : '警告', `tag ${shown.level}`));
  if (r.group) {
    const groupBtn = el('button', group ? `${r.group} ×` : `只看 ${r.group}`);
    groupBtn.onclick = () => { group = group ? '' : r.group; render(); };
    meta.append(groupBtn);
  }
  if (r.task) meta.append(el('span', r.task, 'tag'));
  if (r.ref) meta.append(el('span', `ID ${r.ref}`, 'tag'));
  box.append(meta, el('h2', event?.title || r.title, event?.level || r.level || ''));
  if (event) {
    const stats = el('div', null, 'stat-grid timing');
    for (const [name, value] of [['开始', clock(event.at)], ['结束', clock(event.end)], ['持续', duration(event.end - event.at)]]) {
      const cell = el('div', null, 'stat');
      cell.append(el('span', name), el('b', value));
      stats.append(cell);
    }
    box.append(stats);
    const related = event.flow?.events || [];
    if (related.length > 1) {
      const chain = el('details', null, 'payload flow-summary');
      chain.open = false;
      const goal = event.flow.goal || event.title;
      chain.append(el('summary', `任务链路 · ${goal}`));
      const chainBody = el('div', null, 'flow-chain');
      for (const step of related) {
        const item = step.parts[0];
        const button = el('button', null, `flow-step ${step === event ? 'current' : ''}`);
        const stepLane = step.displayLane === 'task_tree' ? `任务树 · ${laneName(step.lane)}` : laneName(eventLane(step));
        if (step.treeLevel != null) {
          button.dataset.treeLevel = String(step.treeLevel);
          button.classList.add('tree-step');
          button.style.setProperty('--tree-depth', String(step.treeLevel));
        }
        button.append(el('span', stepLane, 'flow-step-lane'),
                      el('span', step.title || item.r.title, 'flow-step-title'),
                      el('time', eventRange(step), 'flow-step-time'));
        button.onclick = e => { e.stopPropagation(); inspect(item, false); };
        chainBody.append(button);
      }
      chain.append(chainBody);
      box.append(chain);
    }
    if (event.parts.length > 1) {
      const taskVisual = visualSummary(r, r.data, event);
      if (taskVisual) box.append(taskVisual);
      renderMediaPreview(box, detailFrames, event.parts.map(p => p.r));
      for (const part of event.parts) {
        const panel = el('details', null, 'payload endpoint');
        const summary = el('summary', part.r.title, part.r.level || '');
        summary.append(el('time', clock(part.at)));
        if (part.r.ms != null) summary.append(el('span', ` · ${duration(part.r.ms)}`, 'elapsed'));
        panel.open = true;
        const body = el('div', null, 'endpoint-body');
        renderPayload(part.r, body, null, {includeMedia: false});
        panel.append(summary, body);
        box.append(panel);
      }
      return;
    }
  }
  renderPayload(r, box, event);
}
function visualSummary(r, d, event = null) {
  if (!d || typeof d !== 'object') return null;
  const card = el('div', null, 'visual-summary');
  const add = (label, value, cls='') => {
    if (value == null || value === '') return;
    const row = el('div', null, `visual-field ${cls}`);
    row.append(el('span', label, 'visual-label'), el('b', String(value), 'visual-value'));
    card.append(row);
  };
  if (event && (event.statusKey || event.queueGoal || event.flow)) {
    add('目标', event.queueGoal || event.goal || event.flow?.goal || r.preview);
    add('状态', event.statusText || event.statusKey || event.flow?.status);
    add(event.lane === 'queue' ? '队列耗时' : '耗时', event.end > event.at ? duration(event.end - event.at) : '', 'mono');
    add('队列编号', event.flow?.q, 'mono');
  }
  if (event?.batch) {
    add('所属操作', event.batch.title);
    add('步骤', event.step, 'mono');
  }
  if (event?.role === 'batch') {
    const steps = event.metric?.steps || event.parts.find(p => p.r.data?.steps)?.r.data.steps;
    if (Array.isArray(steps)) for (const [i, step] of steps.slice(0, 16).entries()) {
      if (!step || typeof step !== 'object') continue;
      add(`第 ${i + 1} 步`, [step.op, step.ok ? '成功' : '失败', duration(step.ms),
        step.wait_ms ? `等待 ${duration(step.wait_ms)}` : ''].filter(Boolean).join(' · '));
    }
  }
  const axData = eventAX(event) || d;
  if (axData.ax === true || axData.ax_total != null || Array.isArray(axData.windows)) {
    add('AX 状态', axData.ax === false ? '不可用' : '已获取');
    add('窗口', axData.window_title || axData.app);
    add('AX 元素', axData.elements ?? axData.ax_total ?? axNodeCount(axData.windows), 'mono');
  }
  const metricEvent = d.event;
  if (metricEvent === 'task_start') { add('目标', d.goal); add('任务', d.task, 'mono'); }
  else if (metricEvent === 'task_done' || metricEvent === 'engine_done') { add('状态', d.status); add('任务', d.task, 'mono'); add('耗时', d.ms ?? d.elapsed_ms, 'mono'); add('结果', d.say || d.detail); }
  else if (metricEvent === 'obs') { add('阶段', d.stage); add('应用', d.app); add('AX 元素', d.elements ?? d.ax_total, 'mono'); add('观察耗时', d.obs_ms, 'mono'); }
  else if (metricEvent === 'action') { add('动作', d.label || d.op); add('结果', d.ok === false ? '失败' : d.ok === true ? '成功' : '—'); add('核验', d.verified === false ? '未核验' : d.verified === true ? '已核验' : '—'); add('耗时', d.exec_ms, 'mono'); }
  else if (d.arguments?.cmd) { add('工具', r.title.replace(/^O5 → /,'')); add('命令', d.arguments.cmd); add('目标', d.arguments.task); }
  else if (d.ok !== undefined && (r.title.startsWith('act.') || r.title.includes('返回'))) { add('结果', d.ok ? '成功' : '失败'); add('窗口', d.window?.title || d.app); add('核验', d.verified ? '已核验' : ''); }
  else if (d.state && (d.task_id || d.queue_id != null)) { add('状态', d.state); add('目标', d.goal); add('结果', d.result || d.reason); add('队列', d.queue_id, 'mono'); }
  return card.childElementCount ? card : null;
}
function renderMediaPreview(box, media, records) {
  if (!media.length) {
    if (records.some(r => r.title.includes('see.screenshot') && r.data?.jpeg_b64)) {
      box.append(el('div', '这条记录未保留可预览的截图。', 'description'));
    }
    return;
  }
  const card = el('div', null, 'screen-preview');
  card.append(el('div', '操作画面 · 点击查看大图', 'screen-preview-title'));
  const grid = el('div', null, 'screen-preview-grid');
  media.forEach((item, index) => {
    const frame = el('figure', null, 'screen-preview-frame');
    const image = mediaImage(item, 'screen-preview-image');
    const label = frameLabel(item, index);
    if (image) {
      const save = el('button', '保存…', 'frame-save');
      save.setAttribute('aria-label', `保存${label}`);
      save.onclick = () => saveFrame(item);
      image.addEventListener('error', () => save.remove());
      image.setAttribute('role', 'button');
      image.setAttribute('aria-label', `放大${label}`);
      image.tabIndex = 0;
      image.onclick = () => previewFrames(media, index);
      image.onkeydown = event => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); image.click(); }
      };
      frame.append(image, save);
    }
    frame.append(el('figcaption', label));
    grid.append(frame);
  });
  card.append(grid);
  box.append(card);
}

function renderPayload(r, box, event = null, options = {}) {
  const d = r.data;
  const text = readableText(d);
  const visual = visualSummary(r, d, event);
  if (visual) box.append(visual);
  if (options.includeMedia !== false) {
    renderMediaPreview(box, event ? detailFrames : rowMedia(r), [r]);
  }
  if (text && !visual) box.append(el('div', text, 'readable'));
  if (typeof d === 'object' && d) {
    if (typeof d.system === 'string' && d.system) {
      const panel = el('details', null, 'payload');
      panel.open = true;
      panel.append(el('summary', '系统提示词'), el('div', d.system, 'readable'));
      box.append(panel);
    }
    if (d.latest != null) {
      const latest = d.latest.content;
      const prompt = Array.isArray(latest) ? latest.map(b => b && b.text).filter(Boolean).join('\n') : latest;
      if (typeof prompt === 'string' && prompt && prompt !== text) {
        const panel = el('details', null, 'payload');
        panel.open = true;
        panel.append(el('summary', '最近输入'), el('div', prompt, 'readable'));
        box.append(panel);
      }
    }
    if (d.history_count > 20) box.append(el('div', `历史共 ${d.history_count} 条，当前记录保留最近 ${Array.isArray(d.history) ? d.history.length : 0} 条`, 'description'));
    if (d.logger) {
      const where = [d.func, d.line ? `L${d.line}` : '', d.thread].filter(Boolean).join(' · ');
      box.append(el('div', `${d.logger}${where ? ' · ' + where : ''}`, 'description'));
    }
    const panel = el('details', null, 'payload');
    panel.open = true;
    panel.append(el('summary', '完整数据 · JSON'), jsonView(d));
    box.append(panel);
  } else if (!text) {
    box.append(el('div', r.preview || '无附加数据', 'description'));
  } else if (r.preview && r.preview !== text) {
    box.append(el('div', r.preview, 'description'));
  }
}
function select(item) {
  current = item || null;
  const event = item && viewMode === 'timeline' ? eventFor(item) : null;
  detailStart = event?.parts[0];
  detailEnd = event?.parts.at(-1);
  detailFrames = eventMedia(event);
  markSelectedDom();
  clearDetailAudioURL();
  const box = $('detail');
  box.replaceChildren();
  box.scrollTop = 0;
  $('copy').disabled = !item;
  $('copy').textContent = '复制 JSON';
  if (!item) {
    box.append(el('div', '点击时间轴上的事件或音频片段，查看完整输入输出和内部状态。', 'hint'));
    $('pair').hidden = true;
    return;
  }
  if (item.kind === 'clip') renderClipDetail(item.c);
  else if (event) renderRowDetail(event.parts[0].r, box, event);
  else renderRowDetail(item.r);
  findPair();
}
function inspect(item, stopFollowing = true) {
  if (!item) return;
  if (stopFollowing && following) setFollow(false);
  select(item);
  if (viewMode === 'list' && item.node?.scrollIntoView) item.node.scrollIntoView({block:'nearest'});
}

/* ---------- timeline view ---------- */

function allBounds(items) {
  if (!items.length) {
    const now = Date.now();
    return [now - 30000, now];
  }
  let lo = items[0].at, hi = items[0].at;
  for (const item of items) {
    lo = Math.min(lo, item.at);
    hi = Math.max(hi, item.end);
  }
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) { const now = Date.now(); return [now - 30000, now]; }
  if (hi <= lo) hi = lo + 1000;
  return [lo, hi];
}
function ensureView(items, trackWidth) {
  const [lo, hi] = allBounds(items);
  // Leave room for the last point's title without moving it to the left of
  // its timestamp. An explicit pan always takes precedence over this padding.
  let tail = 0;
  if (following || !viewInitialized || windowMs === 0) {
    for (const event of items) {
      if (event.at === hi && event.end === hi) tail = Math.max(tail, titleWidth(event.title, event) + 6);
    }
  }
  const ratio = Math.min(.25, tail / Math.max(1, trackWidth));
  if (windowMs === 0) {
    const span = Math.max(1000, hi - lo);
    const padMs = Math.max(250, span * .025);
    viewStart = lo - padMs;
    viewEnd = hi + Math.max(padMs, (hi - viewStart) * ratio / (1 - ratio));
  } else if (following || !viewInitialized) {
    const rightPad = windowMs * Math.max(.07, ratio);
    viewEnd = hi + rightPad;
    viewStart = viewEnd - windowMs;
  } else if (!Number.isFinite(viewStart) || !Number.isFinite(viewEnd) || viewEnd <= viewStart) {
    viewEnd = hi + 500;
    viewStart = viewEnd - (windowMs || 30000);
  }
  viewInitialized = true;
  const span = Math.max(1, viewEnd - viewStart);
  return span;
}
function niceStep(span) {
  const candidates = [50, 100, 200, 500, 1000, 2000, 5000, 10000, 15000, 30000, 60000, 120000, 300000, 600000, 1800000, 3600000];
  const ideal = span / 7;
  return candidates.find(step => step >= ideal) || candidates[candidates.length - 1];
}
function buildTicks(start, end) {
  const span = Math.max(1, end - start), step = niceStep(span);
  const ticks = [];
  const first = Math.ceil(start / step) * step;
  for (let t = first; t <= end && ticks.length < 40; t += step) ticks.push(t);
  return {ticks, step};
}
function tickLabel(t, step) {
  const d = new Date(t);
  const base = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  return step < 1000 ? `${base}.${pad(d.getMilliseconds(), 3)}` : base;
}
function setCustomWindow(ms) {
  windowMs = clamp(Math.round(ms), 250, maxTimelineSpan);
  const select = $('window-select');
  let option = select.querySelector('option[value="custom"]');
  if (!option) {
    option = el('option');
    option.value = 'custom';
    select.append(option);
  }
  option.textContent = `自定义 · ${duration(windowMs)}`;
  select.value = 'custom';
}
function applyZoom(factor, anchorPct = null) {
  const span = Math.max(100, (viewEnd - viewStart) || windowMs || 30000);
  const next = clamp(span * factor, 250, maxTimelineSpan);
  if (anchorPct != null) {
    const anchor = viewStart + clamp(anchorPct, 0, 1) * span;
    viewStart = anchor - clamp(anchorPct, 0, 1) * next;
    viewEnd = viewStart + next;
    setFollow(false);
    setCustomWindow(next);
  } else if (following) {
    setCustomWindow(next);
  } else {
    const center = (viewStart + viewEnd) / 2;
    viewStart = center - next / 2;
    viewEnd = center + next / 2;
    setCustomWindow(next);
  }
  renderTimeline();
}
function setFollow(value) {
  following = !!value;
  pressed('follow', following);
  $('follow').textContent = following ? '跟随最新 ↓' : '回到最新 ↓';
}
function followToLatest() {
  setFollow(true);
  viewInitialized = false;
  render();
}
function focusRangeAround(item) {
  const span = Math.max(250, viewEnd - viewStart || windowMs || 30000);
  const center = (item.at + item.end) / 2;
  viewStart = center - span * .45;
  viewEnd = viewStart + span;
  viewInitialized = true;
  setFollow(false);
}
function makeLaneRow(id, totalCount, inViewCount) {
  const row = el('div', null, `lane-row ${laneClass(id)}${String(id).startsWith('audio_') ? ' audio' : ''}`);
  const label = el('div', null, `lane-label${lane === id ? ' active' : ''}`);
  const heading = el('div', null, 'lane-heading');
  heading.append(el('span', null, 'lane-dot'), el('span', laneName(id), 'lane-name'));
  const countText = `${inViewCount} / ${totalCount} ${String(id).startsWith('audio_') ? '段' : '条'}`;
  label.append(heading, el('span', countText, 'lane-stats'));
  label.title = lane === id ? '取消频道筛选' : `只看 ${laneName(id)}`;
  label.onclick = () => filterLane(lane === id ? 'all' : id);
  const track = el('div', null, 'lane-track');
  row.append(label, track);
  return {row, label, track};
}
function addTrackGrid(track, ticks, span) {
  for (const tick of ticks) {
    const x = ((tick - viewStart) / span) * 100;
    if (x < 0 || x > 100) continue;
    const line = el('div', null, 'grid-line');
    line.style.left = `${x}%`;
    track.append(line);
  }
}
const titleWidths = new WeakMap();
const measureContext = document.createElement('canvas').getContext('2d');
measureContext.font = `11px ${getComputedStyle(document.body).fontFamily}`;
function titleWidth(title, event) {
  const item = event.parts[0];
  const cached = titleWidths.get(item);
  if (cached?.title === title) return cached.width;
  const width = Math.ceil(measureContext.measureText(title).width) + 16;
  titleWidths.set(item, {title, width});
  return width;
}
// WebKit can round subpixel intervals down to zero. Paint their true positions
// as ticks in one bitmap per occupied row. Full-width blocks stay above it;
// adjacent ticks sharing a device pixel are still distinct keyboard selections.
const drawn = new Map();
function tooltipData(event) {
  const first = event?.parts?.[0]?.r || {};
  const d = first.data && typeof first.data === 'object' ? first.data : {};
  const media = eventMedia(event);
  const ax = eventAX(event);
  const lines = [
    [event?.title || first.title || '事件', 'title'],
    [event ? eventRange(event) : clock(first.at), 'time'],
    [laneName(eventLane(event)), 'lane'],
  ];
  const core = event?.batch?.title || event?.goal || event?.queueGoal || d.label || d.op || d.stage || d.app || first.preview;
  if (core) lines.push([String(core), 'core']);
  if (event?.statusText) lines.push([`状态 · ${event.statusText}`, 'status']);
  const axData = ax || d;
  if (axData.ax === true || axData.ax_total != null || Array.isArray(axData.windows)) {
    const n = axData.elements ?? axData.ax_total ?? axNodeCount(axData.windows);
    lines.push([`AX · ${n || '已获取'} 个元素`, 'ax']);
  }
  return {lines, media};
}
function ensureHoverTip() {
  if (hoverTip?.isConnected) return hoverTip;
  hoverTip = el('div', null, 'debug-hover-tip');
  hoverTip.setAttribute('role', 'tooltip');
  document.body.append(hoverTip);
  return hoverTip;
}
function refreshHoverTip() {
  if (!hoverTarget || optionDown || !hoverTarget.node.isConnected) {
    if (hoverTip) {
      hoverTip.hidden = true;
      hoverTip.replaceChildren();
    }
    return;
  }
  const {event, node, tickX} = hoverTarget;
  const tip = ensureHoverTip();
  tip.replaceChildren();
  const {lines, media} = tooltipData(event);
  const body = el('div', null, 'debug-hover-body');
  for (const [text, kind] of lines) body.append(el('div', text, `debug-hover-line ${kind}`));
  if (media.length) {
    const thumb = mediaImage(media[0], 'debug-hover-image');
    if (thumb) body.append(thumb);
  }
  tip.append(body);
  tip.hidden = false;
  const rect = node.getBoundingClientRect();
  const margin = 8;
  const width = tip.offsetWidth;
  const center = tickX ?? (Math.max(rect.left, 0) + Math.min(rect.right, window.innerWidth)) / 2;
  const left = clamp(center - width / 2, margin, window.innerWidth - width - margin);
  const above = rect.top - tip.offsetHeight - margin;
  tip.style.left = `${left}px`;
  tip.style.top = `${clamp(above >= margin ? above : rect.bottom + margin, margin, window.innerHeight - tip.offsetHeight - margin)}px`;
}
function setOptionDown(down) {
  if (optionDown === down) return;
  optionDown = down;
  refreshHoverTip();
}
function clearHover() {
  if (!hoverTarget) return;
  setTreeHover(hoverTarget.event, hoverTarget.visual, false);
  hoverTarget = null;
  refreshHoverTip();
}
function hoverEvent(event, node, visual, mouse, tickX) {
  if (!event || drag?.moved) { clearHover(); return; }
  if (hoverTarget?.event === event && hoverTarget.node === node) {
    hoverTarget.x = mouse.clientX;
    hoverTarget.y = mouse.clientY;
    setOptionDown(mouse.altKey);
    return;
  }
  clearHover();
  optionDown = mouse.altKey;
  hoverTarget = {event, node, visual, tickX, x:mouse.clientX, y:mouse.clientY};
  setTreeHover(event, visual, true);
  refreshHoverTip();
}
function renderTicks(track, ticks, top, height, trackWidth, visual) {
  const scale = window.devicePixelRatio || 1;
  const canvas = el('canvas', null, 'tiny-ticks');
  canvas.style.top = `${top}px`;
  canvas.style.height = `${height}px`;
  canvas.width = Math.ceil(trackWidth * scale);
  canvas.height = 1;
  const ctx = canvas.getContext('2d');
  for (const {event, left, width} of ticks) {
    const item = event.parts[0];
    drawn.set(item, {track, left, top, height});
    ctx.fillStyle = event.level === 'error' ? '#ff858d' : event.level === 'warn' ? '#f3bd72' : laneColor(itemLane(item));
    ctx.fillRect(Math.max(0, Math.floor(left * scale)), 0, Math.max(1, Math.round(width * scale)), 1);
  }
  const nearest = x => {
    let best = null, gap = 3;
    for (const tick of ticks) {
      const d = Math.abs(tick.left - x);
      if (d < gap) { best = tick.event; gap = d; }
      if (tick.left > x) break;
    }
    return best;
  };
  canvas.onmousemove = e => {
    const event = nearest(e.offsetX);
    hoverEvent(event, canvas, visual, e, e.clientX);
    canvas.style.cursor = event ? 'pointer' : 'grab';
  };
  canvas.onmouseleave = clearHover;
  canvas.onclick = e => {
    const event = nearest(e.offsetX);
    if (event) inspect(event.parts[0]);
  };
  track.append(canvas);
}
function treeParentBox(child, boxes) {
  if (child.event.treeLevel == null || child.event.treeLevel <= 0) return null;
  if (child.event.batch) return boxes.find(box => box.event === child.event.batch) || null;
  const level = child.event.treeLevel - 1;
  const flow = child.event.flow;
  // Don't connect an orphan to a different job that happened to overlap it.
  const candidates = boxes.filter(box => box.event.treeLevel === level &&
    box.event.treeKind === child.event.treeParent && box.event.flow === flow &&
    (flow || (box.event.parts[0].r.group === child.event.parts[0].r.group &&
      box.event.at <= child.event.at && child.event.at <= box.event.end)));
  if (!candidates.length) return null;
  return [...candidates].sort((a, b) => {
    const aContains = a.event.at <= child.event.at && a.event.end >= child.event.at ? 0 : 1;
    const bContains = b.event.at <= child.event.at && b.event.end >= child.event.at ? 0 : 1;
    if (aContains !== bContains) return aContains - bContains;
    return Math.abs(a.event.at - child.event.at) - Math.abs(b.event.at - child.event.at);
  })[0];
}
function treeRelatedEvents(event, visual) {
  const related = new Set([event]);
  const addParents = current => {
    const parent = visual.parentByEvent.get(current);
    if (parent && !related.has(parent)) {
      related.add(parent);
      addParents(parent);
    }
  };
  const addChildren = current => {
    for (const child of visual.childrenByEvent.get(current) || []) {
      if (related.has(child)) continue;
      related.add(child);
      addChildren(child);
    }
  };
  addParents(event);
  addChildren(event);
  return related;
}
function setTreeHover(event, visual, active) {
  if (!visual) return;
  if (!active) {
    visual.track.classList.remove('tree-hover-active');
    for (const node of visual.chips.values()) node.classList.remove('tree-related', 'tree-hovered');
    if (visual.highlight) visual.highlight.replaceChildren();
    return;
  }
  const related = treeRelatedEvents(event, visual);
  visual.track.classList.add('tree-hover-active');
  for (const [nodeEvent, node] of visual.chips) {
    node.classList.toggle('tree-related', related.has(nodeEvent));
    node.classList.toggle('tree-hovered', nodeEvent === event);
  }
  for (const {path, child, parent} of visual.links) {
    if (related.has(child) && related.has(parent)) visual.highlight.append(path.cloneNode());
  }
}
function renderTreeLinks(track, boxes, rowStride, rowHeight, inset, height, trackWidth) {
  const treeBoxes = boxes.filter(box => box.event.treeLevel != null);
  const visual = {
    track,
    links: [],
    chips: new Map(),
    parentByEvent: new Map(),
    childrenByEvent: new Map(),
  };
  if (!treeBoxes.some(box => box.event.treeLevel > 0)) return visual;

  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.classList.add('tree-links');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('viewBox', `0 0 ${Math.max(1, trackWidth)} ${Math.max(1, height)}`);
  svg.setAttribute('preserveAspectRatio', 'none');

  // A group inside the lower SVG cannot paint above sibling event chips.
  // Keep the shared trunks underneath, and lift only the hovered branch.
  const overlay = svg.cloneNode(false);
  overlay.classList.add('tree-overlay');
  const branches = document.createElementNS(ns, 'g');
  branches.classList.add('tree-branches');
  visual.highlight = document.createElementNS(ns, 'g');
  visual.highlight.classList.add('tree-highlight');
  svg.append(branches);
  overlay.append(visual.highlight);

  const midY = box => inset + box.row * rowStride + rowHeight / 2;
  for (const child of treeBoxes) {
    const parent = treeParentBox(child, treeBoxes);
    if (!parent) continue;
    visual.parentByEvent.set(child.event, parent.event);
    if (!visual.childrenByEvent.has(parent.event)) visual.childrenByEvent.set(parent.event, new Set());
    visual.childrenByEvent.get(parent.event).add(child.event);

    // Keep coordinates in timeline space so panning clips the line and its
    // endpoints together, including when the parent starts offscreen.
    const x = Math.min(parent.left, child.left) - 12;
    if (x > trackWidth || Math.max(parent.left, child.left) < 0) continue;
    const path = document.createElementNS(ns, 'path');
    // Batch siblings share a row. Carry the horizontal stroke in the gap
    // above them so a highlighted branch never strikes through earlier labels.
    const branch = child.event.batch ?
      `V ${midY(child) - rowStride / 2} H ${child.left - 5} ` : '';
    path.setAttribute('d', `M ${parent.left} ${midY(parent)} H ${x} ${branch}V ${midY(child)} H ${child.left} m -4 -3 l 4 3 -4 3`);
    path.dataset.parentUid = parent.event.parts[0]?.uid || '';
    path.dataset.childUid = child.event.parts[0]?.uid || '';
    path.classList.add('tree-link');
    branches.append(path);
    visual.links.push({path, parent:parent.event, child:child.event});
  }
  track.append(svg, overlay);
  return visual;
}
function renderTrack(track, boxes, rowCount, audio, trackWidth, allBoxes = boxes) {
  const treeTrack = !audio && allBoxes.some(box => box.event.treeLevel != null);
  const rowHeight = audio ? 44 : 22;
  const rowGap = treeTrack ? 16 : 3;
  const step = audio ? 48 : rowHeight + rowGap;
  const height = Math.max(53, (audio ? 10 : 13) + rowCount * step);
  track.style.height = `${height}px`;
  const inset = (height - rowCount * step + (audio ? 4 : 3)) / 2;
  const treeVisual = treeTrack ? renderTreeLinks(track, allBoxes, step, rowHeight, inset, height, trackWidth) : null;
  const ticks = new Map();
  for (const box of boxes) {
    const {event, left, width, row, timed} = box;
    if (width < 1) {
      if (!ticks.has(row)) ticks.set(row, []);
      ticks.get(row).push(box);
      continue;
    }
    const item = event.parts[0];
    const id = eventLane(event);
    const tree = event.treeLevel == null ? '' : ` tree-source-${event.lane || 'event'} tree-node`;
    const chip = el('div', null, `${audio ? 'audio' : 'event'}-chip ${laneClass(id)}${event.level ? ' ' + event.level : ''}${timed ? ' span' : ''}${tree}`);
    chip.dataset.uid = item.uid;
    drawn.set(item, chip);
    if (treeVisual && event.treeLevel != null) treeVisual.chips.set(event, chip);
    // Never clamp to the viewport or flip the label. Only .lane-track clips;
    // the text, waveform and end cap all travel with the real start time.
    chip.style.left = `${left}px`;
    chip.style.top = `${inset + row * step}px`;
    chip.style.width = `${width}px`;
    if (width < 8) chip.style.borderRadius = '0';
    chip.onmouseenter = chip.onmousemove = mouse => hoverEvent(event, chip, treeVisual, mouse);
    chip.onmouseleave = clearHover;
    const media = eventMedia(event);
    if (media.length) {
      const thumb = mediaImage(media[0], 'event-thumb');
      if (thumb) {
        thumb.onclick = e => { e.stopPropagation(); inspect(item); previewFrames(media, 0); };
        chip.append(thumb);
      }
    }
    if (item.kind === 'clip') {
      const c = item.c;
      chip.append(makeWaveCanvas(c.peaks, laneColor(id), 240, 30));
      chip.append(el('span', `${event.title} · ${duration(c.durationMs)}`, 'audio-label'));
    } else {
      chip.append(el('span', event.title, 'chip-label'));
      if (timed && width >= titleWidth(event.title, event) + 62) chip.append(el('span', duration(event.end - event.at), 'dur'));
      if (event.statusIcon) {
        const status = el('span', event.statusIcon[0], `status-icon ${event.statusIcon[1]}`);
        status.setAttribute('aria-label', event.statusText || '');
        chip.append(status);
      }
    }
    chip.onclick = e => { e.stopPropagation(); inspect(item); };
    track.append(chip);
  }
  for (const [row, items] of ticks) renderTicks(track, items, inset + row * step, rowHeight, trackWidth, treeVisual);
}

function renderRuler(ticks, step) {
  const ruler = $('ruler');
  ruler.replaceChildren();
  for (const tick of ticks) {
    const pct = ((tick - viewStart) / (viewEnd - viewStart)) * 100;
    if (pct < 0 || pct > 100) continue;
    const node = el('span', tickLabel(tick, step), 'ruler-tick');
    node.style.left = `${pct}%`;
    ruler.append(node);
  }
}
function renderTimeline() {
  const pointer = hoverTarget;
  clearHover();
  // Pair before filtering. Explanation mode projects O5 → queue → Brain → App
  // into task flows, while raw mode remains available for protocol debugging.
  const all = (simplifiedTimeline ? flow().events : timeline().events)
    .filter(event => simplifiedTimeline ? flowMatches(event) : event.parts.some(matches));
  visible = all.map(event => event.parts[0]);
  const trackWidth = $('ruler').getBoundingClientRect().width;
  const span = ensureView(all, trackWidth);
  const {ticks, step} = buildTicks(viewStart, viewEnd);
  renderRuler(ticks, step);
  const range = `${clock(viewStart)} → ${clock(viewEnd)} · ${duration(span)}`;
  $('timeline-range').textContent = range;
  $('timeline-range').title = range;
  const tracks = $('tracks');
  drawn.clear();
  const empty = $('timeline-empty');
  if (!all.length) {
    tracks.replaceChildren();
    updateChrome();
    empty.hidden = false;
    empty.textContent = rows.length || clips.length ? '没有匹配当前筛选的事件' :
      (!online ? '正在等待 Genie 核心连接' : recording ? '正在等待下一次对话' : '已暂停采集');
    return;
  }
  empty.hidden = true;
  const grouped = new Map();
  for (const item of all) {
    const id = simplifiedTimeline ? eventLane(item) : itemLane(item.parts[0]);
    if (!grouped.has(id)) grouped.set(id, []);
    grouped.get(id).push(item);
  }
  const order = simplifiedTimeline ? laneOrder : rawLaneOrder;
  let ids = lane === 'all' ? order.filter(id => grouped.has(id)) : [lane];
  if (lane === 'all') {
    for (const id of grouped.keys()) if (!ids.includes(id)) ids.push(id);
  }
  if (trackWidth <= 0) return;
  const pxPerMs = trackWidth / span;
  const latest = all.reduce((a, b) => a.end > b.end ? a : b);
  const frag = document.createDocumentFragment();
  for (const id of ids) {
    const laneItems = grouped.get(id) || [];
    const layoutOptions = id === 'task_tree' ? {rowKey: event => event.treeLevel ?? 0} : undefined;
    const {boxes, rowCount} = DebugTimeline.layout(laneItems, pxPerMs, titleWidth, layoutOptions);
    const inView = DebugTimeline.viewport(boxes, viewStart, pxPerMs, trackWidth);
    const {row, track} = makeLaneRow(id, laneItems.length, inView.length);
    addTrackGrid(track, ticks, span);
    if (latest.end >= viewStart && latest.end <= viewEnd) {
      const now = el('div', null, 'now-line');
      now.style.left = `${((latest.end - viewStart) / span) * 100}%`;
      track.append(now);
    }
    if (!inView.length) track.append(el('span', '当前时间窗内无事件', 'lane-hint'));
    const allBoxes = boxes.map(box => ({...box, left: (box.event.at - viewStart) * pxPerMs}));
    renderTrack(track, inView, rowCount, String(id).startsWith('audio_'), trackWidth, allBoxes);
    frag.append(row);
  }
  tracks.replaceChildren(frag);
  // Live batches replace the chips under a stationary pointer. Keep Option and
  // the highlighted branch in sync even if the mouse hasn't moved again.
  if (pointer && !drag) {
    const node = document.elementFromPoint(pointer.x, pointer.y)?.closest('.event-chip,.audio-chip');
    if (node) node.onmouseenter({clientX:pointer.x, clientY:pointer.y, altKey:optionDown});
  }
  const active = following ? latest : eventFor(current);
  const frames = eventMedia(active);
  const changed = frames.length !== detailFrames.length || frames.some((f, i) =>
    f.b64 !== detailFrames[i].b64 || f.relation !== detailFrames[i].relation);
  if (active && (detailStart !== active.parts[0] || detailEnd !== active.parts.at(-1) || changed)) {
    select(active.parts[0]);
  } else markSelectedDom();
  updateChrome();
}

/* ---------- list view ---------- */

function rowNode(item) {
  const r = item.r;
  const row = el('div', null, `row ${r.level || ''}`);
  row.dataset.uid = item.uid;
  const center = el('div', null, 'cut');
  center.append(el('div', r.title || '事件', 'name'));
  if (r.preview) center.append(el('div', r.preview, 'preview'));
  const end = el('div', duration(r.ms), 'ms' + (Number(r.ms) >= 1500 ? ' slow' : ''));
  if (r.group) end.append(el('span', r.group, 'id'));
  row.append(el('time', clock(r.at), 'time'), badge(laneName(r.lane), r.lane), center, end);
  row.onclick = () => inspect(item);
  return row;
}
function audioRowNode(item) {
  const c = item.c;
  const row = el('div', null, 'row audio-row');
  row.dataset.uid = item.uid;
  const center = el('div', null, 'cut');
  center.append(el('div', c.label || '音频片段', 'name'));
  const mini = makeWaveCanvas(c.peaks, laneColor(c.lane), 220, 20);
  mini.className = 'mini-wave';
  center.append(mini);
  const end = el('div', duration(c.durationMs), 'ms');
  if (c.group) end.append(el('span', c.group, 'id'));
  row.append(el('time', clock(c.at), 'time'), badge(laneName(c.lane), c.lane), center, end);
  row.onclick = () => inspect(item);
  return row;
}
function renderList() {
  const filtered = sortedItems().filter(matches);
  visible = filtered;
  const box = $('events');
  const keepScroll = box.scrollTop;
  const frag = document.createDocumentFragment();
  for (const item of filtered) {
    const node = item.kind === 'clip' ? audioRowNode(item) : rowNode(item);
    item.node = node;
    frag.append(node);
  }
  box.replaceChildren(frag);
  $('count').textContent = `${filtered.length} 条`;
  const empty = $('empty');
  empty.hidden = !!filtered.length;
  empty.textContent = rows.length || clips.length ? '没有匹配事件，试试调整筛选条件' : !online ? '正在等待 Genie 核心连接' : recording ? '正在等待下一次对话' : '已暂停采集';
  if (following && filtered.length) {
    select(filtered[filtered.length - 1]);
    box.scrollTop = box.scrollHeight;
  } else {
    box.scrollTop = keepScroll;
    if (detailStart) select(current);
    else { markSelectedDom(); findPair(); }
  }
  updateChrome();
}
function render() {
  if (viewMode === 'timeline') {
    $('timeline-pane').hidden = false;
    $('list-pane').hidden = true;
    renderTimeline();
  } else {
    $('timeline-pane').hidden = true;
    $('list-pane').hidden = false;
    renderList();
  }
}
function scheduleRender() {
  if (renderTimer != null) return;
  renderTimer = requestAnimationFrame(() => {
    renderTimer = null;
    render();
  });
}

/* ---------- input / WAV / export ---------- */

function bytesToBase64(bytes) {
  let binary = '';
  for (let i = 0; i < bytes.length; i += 4096) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 4096));
  }
  return btoa(binary);
}
function wavBuffer(c) {
  if (!c || typeof c.pcm !== 'string' || !c.pcm) return null;
  let raw;
  try { raw = Uint8Array.from(atob(c.pcm), ch => ch.charCodeAt(0)); } catch (_) { return null; }
  if (!raw.length) return null;
  const buf = new ArrayBuffer(44 + raw.length);
  const view = new DataView(buf);
  const write = (offset, text) => { for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i)); };
  const rate = Number(c.sampleRate) || 16000;
  const channels = Number(c.channels) || 1;
  const bits = 16;
  write(0, 'RIFF');
  view.setUint32(4, 36 + raw.length, true);
  write(8, 'WAVE');
  write(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, channels, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * channels * bits / 8, true);
  view.setUint16(32, channels * bits / 8, true);
  view.setUint16(34, bits, true);
  write(36, 'data');
  view.setUint32(40, raw.length, true);
  new Uint8Array(buf, 44).set(raw);
  return buf;
}
function clipMeta(c) {
  const copy = {...c};
  delete copy.pcm;
  return copy;
}
function currentJSON() {
  if (!current) return '';
  const parts = viewMode === 'timeline' && eventFor(current)?.parts;
  if (parts?.length > 1) return JSON.stringify(parts.map(p => p.r), null, 2);
  return JSON.stringify(current.kind === 'clip' ? clipMeta(current.c) : current.r, null, 2);
}
function clearData() {
  if ($('viewer').open) $('viewer').close();
  clearHover();
  detailFrames = [];
  projection = detailStart = detailEnd = null;
  drawn.clear();
  visible = [];
  rows = []; clips = []; chars = 0; audioChars = 0;
  earlierRows = []; earlierClips = []; captureBytes = 0; captureFull = false;
  lastStats = {};
  modules = new Set(); modulesSignature = '';
  current = null; paired = null; group = ''; query = ''; moduleFilter = ''; lane = 'all';
  projection = null; flowProjection = null;
  issuesOnly = false; fragments = false;
  liveData = false; importedLabel = '';
  clearDetailAudioURL();
  $('search').value = '';
  $('module-select').replaceChildren(Object.assign(el('option', '全部模块'), {value: ''}));
  ensureLaneOptions();
  $('lane-select').value = 'all';
  pressed('problems', false); pressed('fragments', false);
  const detail = $('detail');
  detail.replaceChildren(el('div', '点击时间轴上的事件或音频片段，查看完整输入输出和内部状态。', 'hint'));
  $('copy').disabled = true;
  $('pair').hidden = true;
}

function addRow(r, replay = false) {
  if (!r || typeof r !== 'object' || typeof r.title !== 'string' || typeof r.lane !== 'string') return;
  const item = wrapRow(r);
  projection = null; flowProjection = null;
  rows.push(item);
  chars += item.chars;
  captureBytes += item.bytes;
  while (!replay && (rows.length > rowLimit || chars > charLimit)) {
    const old = rows.shift();
    chars -= old.chars;
    earlierRows.push(old.r);
  }
}
function addClip(c, replay = false) {
  if (!c || typeof c !== 'object' || typeof c.lane !== 'string') return;
  if (typeof c.pcm !== 'string') c = {...c, pcm: ''};
  if (!Array.isArray(c.peaks)) c = {...c, peaks: []};
  const item = wrapClip(c);
  projection = null; flowProjection = null;
  clips.push(item);
  if (!replay) clips.sort((a, b) => a.at - b.at);
  audioChars += (c.pcm || '').length;
  captureBytes += encoder.encode(item.search).length + c.pcm.length + 10;
  while (!replay && (clips.length > audioClipLimit || audioChars > audioCharLimit)) {
    const old = clips.shift();
    audioChars -= (old.c.pcm || '').length;
    earlierClips.push(old.c);
  }
}
function checkCaptureSize() {
  if (captureFull || (captureBytes < captureLimit && rows.length + earlierRows.length < 30000 &&
      clips.length + earlierClips.length < 2000)) return;
  captureFull = true;
  if (recording) {
    recording = false;
    post({action:'record', on:false});
    window.traceFileNotice('采集已自动暂停。请先导出完整包，清空后可继续采集。', true);
  }
  syncButtons();
  setStateText();
}
function addRows(list) {
  if (!Array.isArray(list)) return;
  for (const r of list) addRow(r);
}
function addClips(list) {
  if (!Array.isArray(list)) return;
  for (const c of list) addClip(c);
}

function filterLane(id) {
  lane = id || 'all';
  $('lane-select').value = lane;
  ensureLaneOptions(lane === 'all' ? [] : [lane]);
  viewInitialized = false;
  render();
}
function syncFilters() {
  $('lane-select').value = lane;
  $('module-select').value = moduleFilter;
  $('search').value = query;
  pressed('problems', issuesOnly);
  pressed('fragments', fragments);
  ensureModuleOptions();
}
function reveal(item) {
  if (viewMode === 'list') {
    select(item);
    item.node?.scrollIntoView({block:'nearest'});
    return;
  }
  const event = eventFor(item);
  if (!event) return;
  if (!drawn.has(item)) focusRangeAround(event);
  select(item);
  renderTimeline();
}
function stepSelection(delta) {
  if (!visible.length) return;
  const active = viewMode === 'timeline' ? eventFor(current)?.parts[0] : current;
  let index = visible.indexOf(active);
  index = clamp(index + delta, 0, visible.length - 1);
  const next = visible[index];
  if (following) setFollow(false);
  reveal(next);
}

/* ---------- live events / import ---------- */

function setView(mode) {
  clearHover();
  viewMode = mode === 'list' ? 'list' : 'timeline';
  if (viewMode === 'list') { drawn.clear(); $('tracks').replaceChildren(); }
  else { $('events').replaceChildren(); for (const item of visible) item.node = null; }
  pressed('view-timeline', viewMode === 'timeline');
  pressed('view-list', viewMode === 'list');
  render();
}

window.traceState = (connected, active, audioActive) => {
  online = !!connected;
  recording = !!active;
  audioRecording = audioActive !== false;
  if (!online && !importedLabel) {
    liveData = false;
    lastStats = {...lastStats, state: 'off'};
    renderStats();
  } else if (recording) {
    importedLabel = '';
  }
  setStateText();
  syncButtons();
  updateChrome();
  if (viewMode === 'timeline' && following) scheduleRender();
  else if (viewMode === 'list' && following && liveData) scheduleRender();
};

window.traceAppRow = row => {
  if (!online || !recording) return;
  if (!row || typeof row !== 'object' || typeof row.title !== 'string' || typeof row.lane !== 'string') return;
  liveData = true;
  setStateText();
  addRow(row);
  checkCaptureSize();
  ensureModuleOptions();
  updateChrome();
  scheduleRender();
};

window.traceBatch = packet => {
  if (!online || !recording || !packet) return;
  liveData = true;
  setStateText();
  if (packet.stats && typeof packet.stats === 'object') stats(packet.stats);
  if (Array.isArray(packet.rows)) addRows(packet.rows);
  if (Array.isArray(packet.audio)) addClips(packet.audio);
  checkCaptureSize();
  ensureModuleOptions();
  ensureLaneOptions();
  updateChrome();
  scheduleRender();
};

window.traceImport = packet => {
  const audio = packet?.version === 2 ? (packet.audio ?? []) : [];
  const valid = (list, name, limit) => Array.isArray(list) && list.length <= limit &&
    list.every(v => v && typeof v.lane === 'string' && typeof v[name] === 'string' && Number.isFinite(Number(v.at ?? 0)));
  if (packet?.schema !== 'opengenie.debug-log' || ![1, 2].includes(packet.version) ||
      !valid(packet.rows, 'title', 32000) || !valid(audio, 'label', 2048)) {
    throw new Error('无法识别调试日志或记录数量超出限制');
  }
  clearData();
  // A replay is a fixed snapshot. Never apply the live display's rolling limits.
  for (const r of packet.rows) addRow(r, true);
  for (const c of audio) addClip(c, true);
  clips.sort((a, b) => a.at - b.at);
  checkCaptureSize();
  if (packet.stats && typeof packet.stats === 'object') lastStats = {...packet.stats};
  liveData = false;
  importedLabel = `已导入 ${rows.length} 条` + (clips.length ? ` · ${clips.length} 段音频` : '');
  lane = 'all'; moduleFilter = ''; group = ''; query = ''; issuesOnly = false; fragments = false;
  $('search').value = '';
  ensureLaneOptions();
  ensureModuleOptions();
  syncFilters();
  windowMs = 0;
  $('window-select').value = '0';
  viewInitialized = false;
  setFollow(true);
  setStateText();
  syncButtons();
  stats(lastStats);
  render();
  updateChrome();
};
let noticeTimer;
window.traceFileNotice = (text, error = false, busy = false) => {
  const notice = $('file-notice');
  if ($('viewer').open) $('viewer').append(notice);
  clearTimeout(noticeTimer);
  notice.textContent = text;
  notice.classList.toggle('error', error);
  notice.hidden = false;
  for (const id of ['export', 'export-zip', 'import', 'clear']) $(id).disabled = busy;
  if (!busy) noticeTimer = setTimeout(() => { notice.hidden = true; }, error ? 6500 : 3200);
};
function exportLog(archive) {
  const records = rows.map(item => item.r);
  const audio = clips.map(item => item.c);
  const packet = {
    schema: 'opengenie.debug-log', version: 2, exportedAt: new Date().toISOString(),
    rows: archive ? earlierRows.concat(records) : records,
    audio: archive ? earlierClips.concat(audio) : audio,
  };
  packet.stats = {...lastStats, retained_rows: packet.rows.length, retained_audio: packet.audio.length};
  post({action:archive ? 'export_zip' : 'export', text:JSON.stringify(packet, null, archive ? 0 : 2)});
}

/* ---------- controls ---------- */

function populateControls() {
  const laneSelect = $('lane-select');
  for (const [id, name] of Object.entries(lanes)) {
    const option = el('option', name);
    option.value = id;
    laneSelect.append(option);
  }
  $('module-select').replaceChildren(Object.assign(el('option', '全部模块'), {value: ''}));
  laneSelect.onchange = () => filterLane(laneSelect.value);
  $('module-select').onchange = event => { moduleFilter = event.target.value; render(); };
  $('view-timeline').onclick = () => setView('timeline');
  $('view-list').onclick = () => setView('list');
  $('problems').onclick = () => { issuesOnly = !issuesOnly; pressed('problems', issuesOnly); render(); };
  $('fragments').onclick = () => { fragments = !fragments; pressed('fragments', fragments); render(); };
  $('search').oninput = event => { query = event.target.value.trim().toLowerCase(); render(); };
  $('focus').onclick = () => { group = ''; render(); };
  $('flow-toggle').onclick = () => {
    simplifiedTimeline = !simplifiedTimeline;
    $('flow-toggle').textContent = simplifiedTimeline ? '解释视图' : '原始视图';
    pressed('flow-toggle', simplifiedTimeline);
    projection = null; flowProjection = null; render();
  };
  $('record').onclick = () => post({action: 'record', on: !recording});
  $('audio-toggle').onclick = () => {
    audioRecording = !audioRecording;
    syncButtons();
    post({action: 'audio', on: audioRecording});
  };
  $('clear').onclick = () => {
    clearData();
    setStateText();
    renderStats();
    windowMs = 30000;
    $('window-select').value = '30000';
    viewInitialized = false;
    setFollow(true);
    syncButtons();
    render();
    post({action: 'clear'});
  };
  $('copy').onclick = () => {
    if (!current) return;
    const text = currentJSON();
    post({action: 'copy', text});
    $('copy').textContent = '已复制';
    clearTimeout(copyTimer);
    copyTimer = setTimeout(() => $('copy').textContent = '复制 JSON', 1400);
  };
  $('export').onclick = () => exportLog(false);
  $('export-zip').onclick = () => exportLog(true);
  $('import').onclick = () => post({action: 'import'});
  $('pair').onclick = () => {
    if (!paired) return;
    const dest = paired;
    if (!sortedItems().filter(matches).includes(dest)) {
      lane = 'all'; moduleFilter = ''; group = ''; query = ''; issuesOnly = false;
      $('search').value = '';
      syncFilters();
    }
    if (following) setFollow(false);
    renderList();
    reveal(dest);
  };
  $('follow').onclick = () => {
    if (following) { setFollow(false); return; }
    followToLatest();
  };
  $('window-select').onchange = event => {
    const value = event.target.value;
    if (value === 'custom') return;
    windowMs = Number(value) || 0;
    viewInitialized = false;
    setFollow(true);
    render();
    syncButtons();
  };
  $('zoom-in').onclick = () => applyZoom(.72);
  $('zoom-out').onclick = () => applyZoom(1.35);
  $('zoom-fit').onclick = () => {
    windowMs = 0;
    $('window-select').value = '0';
    viewInitialized = false;
    setFollow(true);
    render();
    syncButtons();
  };
  $('empty').addEventListener('click', () => {});
  $('detail').addEventListener('pointerdown', () => { if (following) setFollow(false); });
  $('detail').addEventListener('wheel', () => { if (following) setFollow(false); }, {passive: true});
  $('events').addEventListener('wheel', event => { if (event.deltaY < 0 && following) setFollow(false); }, {passive: true});
  $('events').onscroll = () => {
    const list = $('events');
    if (following && list.scrollTop + list.clientHeight < list.scrollHeight - 8) setFollow(false);
  };

  const hosts = $('timeline-hosts');
  // Modifier-only changes may occur without any mouse movement in WKWebView.
  window.addEventListener('keydown', e => { if (e.key === 'Alt') setOptionDown(true); });
  window.addEventListener('keyup', e => { if (e.key === 'Alt') setOptionDown(e.altKey); });
  window.addEventListener('blur', () => { clearHover(); optionDown = false; });
  hosts.addEventListener('scroll', clearHover, {passive: true});
  hosts.addEventListener('pointerdown', event => {
    if (event.button !== 0 || !event.target.closest('.lane-track, #ruler')) return;
    const rect = $('ruler').getBoundingClientRect();
    if (rect.width <= 0) return;
    drag = {x: event.clientX, start: viewStart, end: viewEnd, span: Math.max(1, viewEnd - viewStart), width: rect.width, moved: false};
    hosts.classList.add('dragging');
    event.preventDefault();
  });
  window.addEventListener('pointermove', event => {
    if (!drag) return;
    const dx = event.clientX - drag.x;
    if (Math.abs(dx) > 3) drag.moved = true;
    if (!drag.moved) return;
    const shift = -(dx / drag.width) * drag.span;
    viewStart = drag.start + shift;
    viewEnd = drag.end + shift;
    if (windowMs === 0) setCustomWindow(drag.span);
    if (following) setFollow(false);
    scheduleRender();
  });
  const endDrag = () => {
    drag = null;
    hosts.classList.remove('dragging');
  };
  window.addEventListener('pointerup', endDrag);
  window.addEventListener('pointercancel', endDrag);
  new ResizeObserver(() => { if (viewMode === 'timeline') scheduleRender(); }).observe($('ruler'));
  hosts.addEventListener('wheel', event => {
    if (!(event.ctrlKey || event.metaKey || event.shiftKey || Math.abs(event.deltaX) > Math.abs(event.deltaY))) return;
    event.preventDefault();
    const rect = $('ruler').getBoundingClientRect();
    if (rect.width <= 0) return;
    const span = Math.max(1, viewEnd - viewStart);
    if (event.ctrlKey || event.metaKey) {
      const pct = clamp((event.clientX - rect.left) / rect.width, 0, 1);
      const factor = event.deltaY > 0 ? 1.18 : .85;
      applyZoom(factor, pct);
    } else {
      const delta = event.shiftKey ? event.deltaY : (event.deltaX || event.deltaY);
      const shift = (delta / rect.width) * span;
      viewStart += shift;
      viewEnd += shift;
      if (windowMs === 0) setCustomWindow(span);
      if (following) setFollow(false);
      scheduleRender();
    }
  }, {passive: false});

  document.onkeydown = event => {
    if ($('viewer').open) return;
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'f') {
      event.preventDefault();
      $('search').select();
      return;
    }
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(event.target.tagName)) return;
    if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
    event.preventDefault();
    stepSelection(event.key === 'ArrowUp' ? -1 : 1);
  };
}

setupViewer();
populateControls();
ensureLaneOptions();
syncFilters();
setStateText();
syncButtons();
select(null);
renderStats();
render();
