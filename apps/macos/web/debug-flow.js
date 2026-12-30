'use strict';

// Presentation and correlation only. Each original row still has one owner,
// including rows folded into the timing of another event.
const DebugFlow = (() => {
  const commands = {new:'委派', replace:'改为', stop:'停止', skip:'跳过', also:'补充', pause:'暂停',
    resume:'继续', drop:'移除', front:'提前', edit:'修改'};
  const states = {queued:'排队中', running:'执行中', done:'完成', failed:'失败', cancelled:'取消',
    paused:'暂停', needs_confirmation:'等候回答', need_input:'等候回答', ask:'等候回答', blocked:'已阻塞',
    skipped:'跳过', interrupted:'中断', partial:'部分完成', denied:'拒绝', handoff:'已转交'};
  const state = value => Object.hasOwn(states, value) ? states[value] : text(value);
  const text = v => typeof v === 'string' ? v.replace(/\s+/g, ' ').trim().slice(0, 240) : '';
  const withText = (label, value) => [label, text(value)].filter(Boolean).join(' · ');
  const folded = new Set(['protocol', 'system']);
  const taskTreeLanes = new Set(['route', 'brain', 'tool']);
  const statusIcons = {queued:['○','pending'], running:['…','running'], done:['✓','done'], failed:['×','failed'],
    cancelled:['×','cancelled'], paused:['Ⅱ','paused'], needs_confirmation:['?','needs'], need_input:['?','needs'],
    ask:['?','needs'], blocked:['!','blocked'], skipped:['↷','skipped'], interrupted:['×','cancelled'],
    partial:['!','partial'], denied:['×','failed'], handoff:['→','handoff']};
  const statusIcon = value => statusIcons[value] || ['·','unknown'];
  const isQueue = r => r.origin === 'queue' || (r.lane === 'route' && /^动作(入队|开始|结束|暂停|等待用户回答)$/.test(r.title));
  function feedback(r) {
    if (r.title !== '发给前台' || typeof r.data !== 'string' || !r.data.startsWith('[情境]')) return null;
    try {
      const data = JSON.parse(r.data.slice(4).trim());
      if (data?.task_id || data?.queue_id != null || data?.call_id) return data;
    } catch { /* Some older, redacted summaries are plain text. */ }
    return null;
  }
  function classify(e) {
    const item = e.parts[0], r = item.r;
    if (!r) { e.lane = item.c.lane; return; }
    const {title, lane, origin, data: d} = r;
    const last = e.parts.at(-1).r;
    e.lane = lane;
    if (origin === 'log') { e.lane = 'system'; return; }
    if (lane === 'app') { e.lane = 'app'; return; }
    if (lane === 'tool' && title.startsWith('O5 → ')) {
      const args = d?.arguments || {}, cmd = args.cmd || 'new';
      const label = Object.hasOwn(commands, cmd) ? commands[cmd] : '调用';
      e.goal = text(args.task) || text(args.action) || text(r.preview);
      e.title = withText(title === 'O5 → delegate_task' ? label : '原子操作', e.goal || (args.id != null ? `Q${args.id}` : ''));
      e.lane = 'front';
      e.role = 'delegate';
      e.receipt = last !== r ? last.data : null;
      // Issuing a command is a point. Receipt latency is not execution time.
      e.end = e.at;
    } else if (lane === 'tool' && title === '工具 → O5') {
      e.lane = 'front'; e.title = withText('调用回执', state(d?.status));
    } else if (lane === 'front') {
      if (/^(音视频单元|O5 输出单元|O5 准备调用工具|会话输入|O5 会话|首包送播|首个输出片段|输出片段|Core → App · voice\.|App → 语音状态|注入操作静默情境)/.test(title)) {
        e.lane = 'protocol';
      } else if (title === '发给前台') {
        e.lane = 'context'; e.role = 'summary'; e.feedback = feedback(r);
        e.title = e.feedback ? withText(state(e.feedback.state) || '回传', e.feedback.result || e.feedback.reason || e.feedback.goal) : withText('发给前台', d);
      } else if (title === '前台输出') e.title = withText('回答', d?.text);
    } else if (lane === 'input') {
      if (/转写|定稿|文字输入/.test(title)) e.title = withText(title, d?.text || r.preview);
      if (title === '检测到说话' && last.title === '检测到句末') {
        const silence = Number(last.data?.silence_ms);
        if (silence > 0 && silence < e.end - e.at) e.silence = silence;
      }
    } else if (isQueue(r)) {
      e.lane = 'queue';
      e.role = title === '动作入队' ? 'queued' : title === '动作开始' ? 'run' : 'queue';
    } else if (lane === 'decision') {
      e.lane = 'route'; e.title = withText(title, d?.route);
    } else if (lane === 'route') {
      if (title === '进入快速通道') {
        e.role = 'route'; e.goal = text(d?.text);
        const meta = last.data?.meta;
        e.engine = meta?.engine || meta?.tier;
        e.title = meta?.fallback === 'verified_local_open' ? '模型不可用 · 本机打开' :
          e.engine === 'livepilot' ? 'LivePilot 执行' : e.engine === 'instant' ? '本机直接执行' : withText('执行路径', e.engine);
      } else if (title === '选择执行方式' || title === '切换执行方式') {
        e.role = 'choice'; e.reason = text(d?.reason);
        e.title = d?.engine === 'local' ? '本机打开' : 'LivePilot 规划';
      } else if (title === 'O5 电脑委派到达') {
        e.role = 'arrival'; e.title = withText('收到委派', d?.speaking ? '句末检测前' : '句末检测后');
      } else if (title === '后台任务摘要已回传') {
        e.lane = 'context'; e.role = 'summary';
      } else if (/用户打断|重复停机口令/.test(title)) e.lane = 'front';
      else if (/后台请求用户回答|用户回答转交|回答已优先入队/.test(title)) e.lane = 'queue';
    } else if (lane === 'brain') {
      if (d?.event === 'task_start') {
        e.role = 'planner'; e.goal = text(d.goal); e.title = withText('任务', e.goal);
      } else if (r.origin === 'llm' || /模型 · 调用$/.test(title)) {
        e.role = 'model';
        const blocks = last.data?.blocks;
        const action = Array.isArray(blocks) && blocks[0]?.input?.op;
        e.title = action === 'done' ? '确认完成' : action ? withText('规划', action) : e.title;
      } else if (d?.event === 'obs') {
        e.role = 'observation';
        e.title = withText(d.stage === 'initial' ? '观察' : '复查', d.app);
        const ms = Number(d.obs_ms);
        if (ms > 0 && Number.isFinite(ms)) e.at = e.end - ms;
      } else if (d?.event === 'action') {
        e.lane = d.op === 'done' ? 'system' : 'tool'; e.role = 'metric';
        e.title = withText(d.ok === false ? '未成功' : '动作', d.label || d.op);
      } else if (['context','turn','engine_done'].includes(d?.event)) e.lane = 'system';
    } else if (lane === 'tool') {
      if (/^Core → App · (see\.|ui\.status|hands\.)/.test(title)) e.lane = 'system';
      else if (/^ops_group(?: · (?:调用|返回|取消|失败))?$/.test(title)) {
        e.role = 'batch';
        e.title = text(last.preview) || 'ops_group';
      } else if (/^act\./.test(title)) {
        e.role = 'action';
        e.title = withText(e.title.replace(/^act\./,''), d?.app || d?.layout);
        if (last !== r && last.data?.verified === true) e.title += ' · 已核验';
      }
    }
  }

  // A planner receipt and a Bridge batch describe one execution. Only a
  // matching dispatch can own its actions, even when two jobs overlap.
  function batches(events, merge) {
    const groups = events.filter(e => e.role === 'batch');
    const metrics = events.filter(e => e.role === 'metric' && e.parts[0].r.data?.op === 'ops_group');
    if (!groups.length && !metrics.length) return;
    const batchId = e => e.parts[0].r.data?.batch_id || e.parts[0].r.link?.batch_id;
    const steps = e => e.parts.find(p => Array.isArray(p.r.data?.steps))?.r.data.steps || [];
    for (const metric of metrics) {
      const id = batchId(metric);
      const matches = groups.filter(g => !g.metric && (id ? batchId(g) === id :
        !batchId(g) && Math.abs(g.end - metric.end) <= 100 &&
        Math.abs((g.end - g.at) - (metric.end - metric.at)) <= 2 &&
        JSON.stringify(steps(g)) === JSON.stringify(steps(metric))));
      const group = matches.length === 1 ? matches[0] : metric;
      group.role = 'batch';
      group.metric = metric.parts[0].r.data;
      group.title = text(group.metric.label) || group.title;
      if (group === metric) groups.push(group);
      else merge(group, metric);
    }
    const actions = events.filter(e => e.role === 'action').sort((a,b) => a.at - b.at);
    const aliases = {axpress:['press', 'click'], axset:['set_value'], select_all:['key']};
    for (const group of groups) {
      const id = batchId(group);
      const sequence = steps(group);
      let children;
      if (id) {
        children = actions.filter(e => e.parts[0].r.link?.batch_id === id);
      } else {
        // Old exports have only a closing row and a measured duration. Require
        // an unambiguous sequence, including AX → Bridge method translations.
        if (!sequence.length) continue;
        children = actions.filter(e => !e.parts[0].r.link?.batch_id && e.at >= group.at - 2 && e.end <= group.end + 2);
        if (children.length !== sequence.length || !children.every((e, i) => {
          const op = sequence[i]?.op;
          const method = e.parts[0].r.title.split(' · ')[0].slice(4);
          return Object.hasOwn(aliases, op) ? aliases[op].includes(method) : op === method;
        })) continue;
      }
      for (const [i, child] of children.entries()) {
        const step = child.parts[0].r.link?.step || i + 1;
        child.batch = group;
        child.step = step;
        child.title = `${step} · ${child.title}`;
      }
    }
  }

  function build(projection) {
    // Do not mutate raw-mode spans (or their part arrays) when merging summaries.
    const byItem = new Map();
    const flowByItem = new Map();
    const flows = [], absorbed = new Set();
    const queue = new Map(), calls = new Map(), tasks = new Map(), links = new Map();
    const prepared = new Map(), units = new Map();
    const running = new Set();
    function attach(flow, event) {
      if (!flow || !event || event.flow) return;
      event.flow = flow; flow.events.push(event);
      if (event.goal && !flow.goal) flow.goal = event.goal;
    }
    function create() {
      const flow = {events: [], goal:'', status:'', models:0};
      flows.push(flow);
      return flow;
    }
    function merge(into, other) {
      if (!into || !other || into === other || absorbed.has(other)) return;
      into.parts.push(...other.parts);
      into.parts.sort((a,b) => a.at - b.at);
      for (const p of other.parts) byItem.set(p, into);
      if (other.level === 'error' || !into.level) into.level = other.level;
      absorbed.add(other);
    }
    // Walk in trace order (not by inferred start of an elapsed interval). Only
    // legacy serial calls without IDs use the single active queue entry.
    const ordered = projection.events.map(e => {
      const copy = {...e, parts:[...e.parts]};
      for (const item of copy.parts) byItem.set(item,copy);
      return copy;
    }).sort((a,b)=>a.parts[0].at-b.parts[0].at);
    const unlinked = new Map();
    let session = 0;
    for (const e of ordered) {
      classify(e);
      const r = e.parts[0].r;
      if (!r) continue;
      const d = r.data, last = e.parts.at(-1), link = r.link;
      if (r.title === '调试已开启' && r.lane === 'system') {
        session++; running.clear(); links.clear(); tasks.clear();
      }
      if (r.title === '正在连接前台' || r.title === 'O5 会话已建立') session++;
      const scope = JSON.stringify([session, r.group || '']) + ':';
      const call = link?.call_id || e.feedback?.call_id || (['front','route','tool'].includes(r.lane) && r.ref);
      const callKey = call && scope + call;
      const task = e.feedback?.task_id || r.task || (['brain','route'].includes(r.lane) && typeof d?.task === 'string' ? d.task : '');
      const taskKey = task && scope + task;
      const id = link?.queue_id ?? e.feedback?.queue_id ?? e.receipt?.queue_id ?? d?.queue_id ?? (isQueue(r) ? d?.id : null);
      const qKey = id != null ? scope + id : '';
      if (r.title === 'O5 准备调用工具' && callKey) prepared.set(callKey,e);
      if (r.title === 'O5 输出单元开始' && d?.unit != null) units.set(scope + d.unit,e);
      for (const run of running) if (run.end < r.at && run.parts.length > 1) running.delete(run);
      let f = link?.id && links.get(link.id);
      if (!f && callKey && e.role !== 'delegate') f = calls.get(callKey);
      if (!f && taskKey) f = tasks.get(taskKey);
      if (!f && qKey && e.role !== 'delegate') {
        const known = queue.get(qKey);
        if (known && (e.role !== 'queued' || !known.queued)) f = known;
      }
      if (!f && (e.role === 'delegate' || e.role === 'queued' || e.role === 'run' || e.feedback || link?.id)) f = create();
      if (!f && running.size === 1 && (e.role === 'model' || e.role === 'action' || e.role === 'batch' || e.role === 'route' ||
          e.role === 'planner' || (r.origin === 'metric' && d?.event === 'context'))) {
        const run = running.values().next().value;
        if (run.parts[0].r.group === r.group && run.parts.length > 1 && !run.flow.link &&
            (!task || !run.flow.task || run.flow.task === task)) f = run.flow;
      }
      if (!f) {
        if (e.role === 'batch' || e.role === 'action' || (e.role === 'metric' && d?.op === 'ops_group')) {
          const key = scope + (r.task || '');
          if (!unlinked.has(key)) unlinked.set(key, []);
          unlinked.get(key).push(e);
        }
        continue;
      }
      attach(f,e);
      if (link?.id) { links.set(link.id,f); f.link = link.id; }
      if (taskKey) { tasks.set(taskKey,f); f.task = task; }
      if (qKey) { queue.set(qKey,f); f.q = id; }
      if (callKey && (e.role === 'delegate' || link?.call_id || e.feedback)) calls.set(callKey,f);
      if (e.role === 'delegate') {
        f.delegate = e; f.call = call; f.status = e.receipt?.status || '';
        const begin = prepared.get(callKey);
        if (begin) { attach(f,begin); f.generatedMs = r.at - begin.at; }
      } else if (e.role === 'queued') {
        f.queued = e; f.status = 'queued'; f.goal ||= text(d?.goal);
      } else if (e.role === 'run') {
        f.run = e; running.add(e);
        f.wait = Number(d?.wait_ms) || 0;
        f.status = last.r.data?.status || 'running';
        f.runMs = last.r.data?.run_ms ?? last.r.ms ?? (last.r !== r ? e.end - e.at : null);
        if (f.queued && !absorbed.has(f.queued)) {
          e.started = e.at; e.at = Math.min(e.at, f.queued.at);
          merge(e, f.queued);
        }
      } else if (e.role === 'arrival') {
        f.unit = d?.unit; f.arrivalMs = r.ms; f.speaking = d?.speaking;
        attach(f,units.get(scope + d?.unit));
      } else if (e.role === 'model') f.models++;
      else if (e.role === 'route') f.route = e;
      else if (e.feedback) { f.feedback = e; f.status ||= e.feedback.state; f.goal ||= text(e.feedback.goal); }
      else if (r.title === '修改排队目标') f.goal = text(d?.goal) || f.goal;
      else if (r.title === '排队取消' || r.title === '前置操作未完成，跳过关联动作') f.status = d.status || 'cancelled';
    }
    for (const rows of unlinked.values()) batches(rows, merge);
    for (const f of flows) {
      batches(f.events, merge);
      for (const e of f.events) {
        if (e.role === 'arrival' && f.delegate) merge(f.delegate,e);
        if (e.role === 'summary' && f.feedback) merge(f.feedback,e);
        if (e.role === 'choice' && f.route) {
          f.route.title = e.title; f.route.reason = e.reason; merge(f.route,e);
        }
        if (e.role === 'route' && !e.reason && f.models) {
          e.title = e.engine === 'livepilot' ? 'LivePilot 规划' : '模型规划';
          e.reason = `记录到 ${f.models} 次后台模型调用`;
        }
        if (e.role === 'queued' || e.role === 'run') {
          e.statusKey = e.role === 'run' ? (e.parts.at(-1).r.data?.status || f.status || 'running') : (f.status || 'queued');
          e.statusText = state(e.statusKey);
          e.statusIcon = statusIcon(e.statusKey);
          e.queueGoal = f.goal || `Q${f.q}`;
          // The queue chip carries its real interval. The state is rendered as
          // an icon at the right edge so the title stays the user's goal.
          e.title = e.queueGoal;
        }
        if (e.role === 'metric' && e.lane === 'tool') {
          const op = e.parts[0].r.data?.op;
          const candidates = f.events.filter(a => a.role === 'action' && !a.batch && a.parts[0].r.title === `act.${op} · 调用` &&
            a.at <= e.end && a.end >= e.at && !a.metric);
          if (candidates.length === 1) {
            const a = candidates[0]; a.metric = e.parts[0].r.data; merge(a,e);
          }
        }
      }
      f.events = f.events.filter(e => !absorbed.has(e)).sort((a,b)=>a.at-b.at);
    }
    const events = ordered.filter(e => !absorbed.has(e)).sort((a,b)=>a.at-b.at);
    // Reserve the next depth for group children, including partial exports.
    for (const event of events) {
      for (const part of event.parts) flowByItem.set(part, event);
      event.displayLane = event.lane;
      if (!taskTreeLanes.has(event.lane)) continue;
      event.displayLane = 'task_tree';
      event.treeKind = event.role || event.lane;
      event.treeLevel = event.lane === 'route' ? 0 : event.role === 'planner' ? 1 : event.batch ? 3 : 2;
      event.treeParent = ['', 'route', 'planner', 'batch'][event.treeLevel];
    }
    return {events, byItem, flowByItem, flows};
  }
  return {build, folded, state, statusIcon, taskTreeLanes};
})();
if (typeof module !== 'undefined') module.exports = DebugFlow;
