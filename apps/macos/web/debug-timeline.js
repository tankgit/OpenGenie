'use strict';

// A projection for the timeline only. Keep the actual trace (and export) lossless.
const DebugTimeline = (() => {
  const number = v => v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null;
  const positive = v => Math.max(0, number(v) || 0);

  // Names alone are not correlation IDs. A single ref can appear in several lanes,
  // and the first token of a model invocation is not its return value.
  function endpoint(r) {
    if (r.origin === 'log') return null;
    const {lane, title, data, ref, group, task} = r;
    const edge = (family, id, phase, label) => {
      if (id == null || id === '') return null;
      const key = JSON.stringify([lane, group || '', family, id]);
      return {key, phase, label};
    };
    const call = title.match(/^(.+) · (调用|请求|首个输出|返回|响应|失败|取消)$/);
    if (call && ref) {
      const phase = ['调用', '请求'].includes(call[2]) ? 'start' : call[2] === '首个输出' ? 'middle' : 'end';
      return edge('call:' + call[1], [task || '', ref], phase, call[1]);
    }
    if (lane === 'front' && /^O5 输出单元(开始|完成|结束)$/.test(title)) {
      const unit = data?.unit ?? data?.unit_index ?? ref;
      return edge('unit', unit, title.endsWith('开始') ? 'start' : 'end', `O5 输出单元 #${unit}`);
    }
    if (lane === 'tool' && (title.startsWith('O5 → ') || title === '工具 → O5' || title === '工具结果发送失败')) {
      return edge('o5-tool', ref, title.startsWith('O5 → ') ? 'start' : 'end', title);
    }
    if (lane === 'route' && /^动作(开始|结束|暂停|等待用户回答)$/.test(title)) {
      const id = ref || data?.id;
      return edge('action', id, title === '动作开始' ? 'start' : 'end', `动作 ${id ?? ''}`);
    }
    if (lane === 'brain' && ['task_start', 'task_done', 'task_aborted'].includes(data?.event)) {
      return edge('planner', data.task, data.event === 'task_start' ? 'start' : 'end', `后台任务 ${data.task}`);
    }
    if (lane === 'route' && (title === '后台任务开始' || title.startsWith('后台任务 · '))) {
      return edge('task', task || ref, title === '后台任务开始' ? 'start' : 'end', '后台任务');
    }
    if (lane === 'input' && (title === '检测到说话' || title === '检测到句末')) {
      return edge('speech', group, title === '检测到说话' ? 'start' : 'end', '用户说话');
    }
    // These two operations are serialized (the voice lane lock and the connection loop).
    if (lane === 'route' && (title === '进入快速通道' || title.startsWith('快速通道 · ') || title === '快速通道异常')) {
      return edge('fast', task || group || ref, title === '进入快速通道' ? 'start' : 'end', '快速通道');
    }
    if (lane === 'system' && (title === '正在连接前台' || title === '前台已连接')) {
      return edge('connect', 'front', title === '正在连接前台' ? 'start' : 'end', '连接前台');
    }
    const lifecycle = title.match(/^(.+?)(?: · )?(开始|完成|结束)$/);
    if (lifecycle && ref) return edge('lifecycle:' + lifecycle[1], ref,
      lifecycle[2] === '开始' ? 'start' : 'end', lifecycle[1]);
    return null;
  }

  function single(item, phase) {
    const {r, c, at} = item;
    if (item.kind === 'clip') return {at, end: at + positive(c.durationMs), parts: [item], title: c.label || '音频'};
    // Trace.emit timestamps the *observation* of an elapsed time. Audio, explicit
    // start records and durationMs instead carry the beginning of the interval.
    let start = number(r.startAt) ?? at, end = number(r.endAt);
    if (end == null) {
      if (r.durationMs != null || phase === 'start' || r.startAt != null) {
        end = start + positive(r.durationMs ?? r.ms);
      } else {
        end = at;
        // These route markers report time since speech began, NOT a fresh
        // multi-second invocation for every probe. Preserve the latency in detail.
        const probe = r.lane === 'route' && r.title === '首个应用动作核对';
        const arrival = r.lane === 'route' && r.title === 'O5 电脑委派到达';
        start = at - positive(probe ? r.data?.asr_ms : arrival ? 0 : r.ms);
      }
    }
    return {at: start, end: Math.max(start, end), parts: [item], title: r.title || '事件', level: r.level};
  }

  function project(items) {
    const pending = new Map(), byItem = new Map(), events = [];
    // Stable order is essential: several events can share a millisecond, even a
    // request and its reply. Never sort by a string id (r10 sorts before r9).
    for (const item of [...items].sort((a, b) => a.at - b.at)) {
      const r = item.r;
      if (r?.lane === 'system' && r.title === '调试已开启') pending.clear();
      if ((r?.lane === 'system' && r.title === '正在连接前台') ||
          (r?.lane === 'front' && ['O5 会话已建立', 'O5 会话关闭'].includes(r.title))) {
        // Unit indexes restart with each O5 session. Other tasks can outlive it.
        for (const [key, value] of pending) if (value.start.r.lane === 'front') pending.delete(key);
      }
      const edge = r && endpoint(r);
      const open = edge && pending.get(edge.key);
      if (edge?.phase === 'start') {
        pending.set(edge.key, {start: item, label: edge.label, middle: []});
      } else if (open && edge.phase === 'middle') {
        open.middle.push(item);
      } else if (open && edge.phase === 'end') {
        pending.delete(edge.key);
        const parts = [open.start, ...open.middle, item];
        const event = byItem.get(open.start);
        event.parts = parts;
        event.at = open.start.at;
        event.end = item.at;
        // Wall-clock timestamps have only ms precision; preserve sub-ms calls.
        if (event.end === event.at && positive(r.ms) < 1) event.end += positive(r.ms);
        event.title = open.label;
        event.level = parts.some(p => p.r.level === 'error') ? 'error' : parts.some(p => p.r.level === 'warn') ? 'warn' : '';
        for (const p of parts) byItem.set(p, event);
        continue;
      }
      const event = single(item, edge?.phase);
      events.push(event);
      byItem.set(item, event);
    }
    // Unmatched milestones (partial exports, evicted starts) remain inspectable.
    return {events: events.filter(e => byItem.get(e.parts[0]) === e).sort((a, b) => a.at - b.at), byItem};
  }

  // Lay out the entire filtered channel before projecting into the viewport.
  // Only real intervals reserve space in time. A label yields to the next start,
  // never forces a later event onto another row, and can straddle either edge.
  function layout(events, pxPerMs, measure, options = {}) {
    const rowKey = typeof options.rowKey === 'function' ? options.rowKey : null;
    const layoutGroup = group => {
      const ends = [], boxes = [];
      for (let i = 0; i < group.length;) {
        const at = group[i].at;
        let next = i + 1;
        while (next < group.length && group[next].at === at) next++;
        const space = next < group.length ? (group[next].at - at) * pxPerMs : Infinity;
        // Equal timestamps need distinct slots. Longer intervals get first choice.
        const batch = next === i + 1 ? [group[i]] : group.slice(i, next).sort((a, b) => b.end - a.end);
        let row = 0;
        for (const event of batch) {
          while (ends[row] > at) row++;
          ends[row] = event.end;
          const timed = event.end > at;
          const width = timed ? (event.end - at) * pxPerMs :
            Math.min(measure(event.title, event), space - Math.min(3, space * .1));
          boxes.push({event, row, timed, width});
          row++;
        }
        i = next;
      }
      return {boxes, rowCount: Math.max(1, ends.length)};
    };

    if (!rowKey) return layoutGroup([...events].sort((a, b) => a.at - b.at));

    // A task tree reserves a vertical band for each depth. This keeps the
    // route parent above planning and desktop execution even when their time
    // intervals overlap. Events at the same depth still get parallel rows.
    const groups = new Map();
    for (const event of events) {
      const key = rowKey(event);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(event);
    }
    let offset = 0;
    const boxes = [];
    for (const [key, group] of [...groups.entries()].sort((a, b) => Number(a[0]) - Number(b[0]))) {
      const result = layoutGroup(group.sort((a, b) => a.at - b.at));
      for (const box of result.boxes) boxes.push({...box, row: box.row + offset});
      offset += result.rowCount;
    }
    return {boxes, rowCount: Math.max(1, offset)};
  }

  function viewport(boxes, start, pxPerMs, width) {
    const result = [];
    for (const box of boxes) {
      const left = (box.event.at - start) * pxPerMs;
      if (left < width && left + box.width > 0) result.push({...box, left});
    }
    return result;
  }

  return {project, layout, viewport};
})();

if (typeof module !== 'undefined') module.exports = DebugTimeline;
