const {test} = require('node:test');
const assert = require('node:assert/strict');
const Timeline = require('../web/debug-timeline.js');
const Flow = require('../web/debug-flow.js');

let uid = 0;
function row(at, lane, title, data = {}, extra = {}) {
  const r = {at, lane, title, data, group: 'R1', ref: '', task: '', preview: '', origin: '', module: lane, ...extra};
  return {kind: 'row', uid: `r${++uid}`, at, r, search: JSON.stringify(r).toLowerCase()};
}
function build() {
  const rows = [
    row(100, 'front', 'O5 准备调用工具', {call_id: 'c1'}, {ref: 'c1'}),
    row(110, 'tool', 'O5 → delegate_task', {arguments: {cmd: 'new', task: '打开 Finder'}}, {ref: 'c1', origin: 'o5'}),
    row(111, 'tool', '工具 → O5', {status: 'queued', queue_id: 3}, {ref: 'c1', origin: 'o5'}),
    row(112, 'route', 'O5 电脑委派到达', {epoch: 1, unit: 8, speaking: true}, {ref: 'c1'}),
    row(113, 'route', '动作入队', {id: 3, kind: 'action', source: 'o5', goal: '打开 Finder'}, {origin: 'queue'}),
    row(120, 'route', '动作开始', {id: 3, kind: 'action', wait_ms: 7}, {ref: 'Q3', origin: 'queue'}),
    row(130, 'brain', '后台任务开始', {event: 'task_start', task: 'lp-1', goal: '打开 Finder'}, {origin: 'metric'}),
    row(140, 'brain', 'LivePilot 模型 · 调用', {model: 'planner'}, {ref: 'L1', origin: 'llm'}),
    row(150, 'tool', 'act.open · 调用', {app: 'Finder'}, {ref: 'C1', origin: 'bridge'}),
    row(160, 'tool', 'act.open · 返回', {ok: true}, {ref: 'C1', origin: 'bridge'}),
    row(161, 'brain', '后台动作', {event: 'action', task: 'lp-1', op: 'open', ok: true, label: 'open Finder'}, {origin: 'metric'}),
    row(200, 'route', '动作结束', {id: 3, status: 'done', run_ms: 80}, {ref: 'Q3', origin: 'queue', ms: 80}),
    row(201, 'brain', '后台任务结束', {event: 'task_done', task: 'lp-1', status: 'done'}, {origin: 'metric'}),
    row(202, 'front', '发给前台', '[情境] {"task_id":"lp-1","queue_id":3,"call_id":"c1","goal":"打开 Finder","state":"done","result":"Finder 已打开"}', {origin: 'o5'}),
  ];
  return {rows, projection: Timeline.project(rows)};
}

test('builds one readable flow from O5 delegate to queue, planner, tool and context receipt', () => {
  const {rows, projection} = build();
  const result = Flow.build(projection);
  assert.equal(result.flows.length, 1);
  const flow = result.flows[0];
  assert.equal(flow.goal, '打开 Finder');
  assert.equal(flow.status, 'done');
  assert.equal(flow.task, 'lp-1');
  assert.equal(flow.q, 3);
  assert.equal(flow.models, 1);
  assert.equal(flow.events.some(e => e.role === 'delegate'), true);
  assert.equal(flow.events.some(e => e.role === 'action'), true);
  assert.equal(flow.events.some(e => e.role === 'summary'), true);
  assert.equal(flow.events.some(e => e.title.includes('LivePilot')), true);
  assert.equal(result.events.reduce((n, e) => n + e.parts.length, 0), rows.length);
});

test('keeps two same-turn delegates separate by queue receipt and task id', () => {
  const a = build();
  const b = build();
  b.rows.forEach((item, i) => {
    item.uid = `b${i}`;
    item.r = {...item.r, group: 'R1'};
    item.at += 500;
    item.r.at = item.at;
  });
  const result = Flow.build(Timeline.project([...a.rows, ...b.rows]));
  assert.equal(result.flows.length, 2);
  assert.deepEqual(result.flows.map(x => [x.goal, x.q, x.task]), [['打开 Finder', 3, 'lp-1'], ['打开 Finder', 3, 'lp-1']]);
});

test('raw trace remains available for export and protocol rows are not discarded', () => {
  const {rows, projection} = build();
  const result = Flow.build(projection);
  assert.equal(result.events.reduce((n, e) => n + e.parts.length, 0), rows.length);
  assert.equal(projection.events.some(e => e.parts.some(p => p.r.title === 'O5 准备调用工具')), true);
});

test('queue labels keep the goal and expose terminal state separately', () => {
  const {projection} = build();
  const result = Flow.build(projection);
  const flow = result.flows[0];
  const queue = flow.events.find(e => e.role === 'run');
  assert.equal(queue.title, '打开 Finder');
  assert.deepEqual(queue.statusIcon, ['✓', 'done']);
  assert.equal(queue.statusText, '完成');
  assert.equal(queue.title.includes('完成'), false);
});

test('front and queue remain independent while backend events use the merged tree', () => {
  const {projection} = build();
  const flow = Flow.build(projection).flows[0];
  const byRole = role => flow.events.find(e => e.role === role);
  assert.equal(byRole('delegate').displayLane, 'front');
  assert.equal(byRole('run').displayLane, 'queue');
  assert.equal(byRole('planner').displayLane, 'task_tree');
  assert.equal(byRole('model').displayLane, 'task_tree');
  assert.equal(byRole('action').displayLane, 'task_tree');
  assert.equal(flow.events.filter(e => e.displayLane === 'task_tree').every(e => ['route', 'brain', 'tool'].includes(e.lane)), true);
});

test('App logs remain a separate bottom channel from system events', () => {
  const {rows, projection} = build();
  rows.push({kind: 'row', uid: 'app-log', at: 250, r: {at: 250, lane: 'app', title: 'App 记录', data: {}, origin: 'app', module: 'App'}, search: 'app 记录'});
  const result = Flow.build(Timeline.project(rows));
  const app = result.events.find(e => e.parts.some(p => p.uid === 'app-log'));
  assert.equal(app.lane, 'app');
  assert.equal(app.displayLane, 'app');
});

test('only route, brain and desktop tool events enter the merged backend task tree', () => {
  const {projection} = build();
  const result = Flow.build(projection);
  const all = result.events;
  assert.equal(all.filter(e => e.displayLane === 'task_tree').every(e => ['route', 'brain', 'tool'].includes(e.lane)), true);
  assert.equal(all.filter(e => e.lane === 'front').some(e => e.role === 'delegate' && e.displayLane === 'front'), true);
  assert.equal(all.filter(e => e.lane === 'queue').every(e => e.displayLane === 'queue'), true);
  assert.equal(all.filter(e => ['protocol', 'context', 'system'].includes(e.lane)).every(e => e.displayLane !== 'task_tree'), true);
});

test('backend tree keeps source lanes and parent arrows data separate from display lane', () => {
  const {projection} = build();
  const flow = Flow.build(projection).flows[0];
  const tree = flow.events.filter(e => e.displayLane === 'task_tree');
  assert.equal(tree.some(e => e.lane === 'brain' && e.role === 'planner' && e.treeLevel === 1 && e.treeParent === 'route'), true);
  assert.equal(tree.some(e => e.lane === 'brain' && e.role === 'model' && e.treeLevel === 2 && e.treeParent === 'planner'), true);
  assert.equal(tree.some(e => e.lane === 'tool' && e.treeLevel === 2 && e.treeParent === 'planner'), true);
});

function groupTrace(legacy = false, id = 'B1', dispatch = 'D1') {
  const link = {id:dispatch, queue_id:1};
  const steps = Array.from({length:9}, () => ({op:'axpress', ok:true, wait_ms:0, ms:120}));
  const meta = legacy ? {} : {batch_id:id};
  const rows = [row(50,'brain','后台任务开始',{event:'task_start',task:'lp-1'},{origin:'metric',link})];
  if (!legacy) rows.push(row(100,'tool','ops_group · 调用',meta,{ref:id,link}));
  for (let i = 0; i < steps.length; i++) {
    const options = {link:legacy ? link : {...link,...meta,step:i+1},ref:`${id}-C${i}`,origin:'bridge'};
    rows.push(row(104+i*120,'tool','act.press · 调用',{},options),
      row(210+i*120,'tool','act.press · 返回',{ok:true},options));
  }
  rows.push(row(1222,'tool',legacy ? 'ops_group' : 'ops_group · 返回',{steps,ok:true,...meta},
      {ref:legacy ? '' : id,link,ms:1122.3,preview:'ops_group（9/9 步）'}),
    row(1224,'brain','后台动作',{event:'action',task:'lp-1',op:'ops_group',label:'ops_group（9/9 步）',steps,ok:true,...meta},
      {link,origin:'metric',ms:1122.3}),
    row(1300,'brain','后台任务结束',{task:'lp-1',event:'task_done',status:'done'},{link,origin:'metric'}));
  return rows;
}
for (const legacy of [true,false]) test(`one ops_group above nine presses, raw retained (legacy=${legacy})`, () => {
  const rows = groupTrace(legacy), raw = Timeline.project(rows);
  const original = raw.events.map(e => e.parts.length);
  const {events,flowByItem} = Flow.build(raw);
  const batches = events.filter(e => e.role === 'batch');
  assert.equal(batches.length, 1);
  const batch = batches[0];
  assert.equal(batch.title, 'ops_group（9/9 步）');
  assert.equal(batch.treeLevel,2);
  assert.equal(batch.treeParent,'planner');
  assert.equal(batch.parts.length,legacy ? 2 : 3);
  assert.equal(flowByItem.get(rows.at(-2)),batch);
  assert.deepEqual(raw.events.map(e => e.parts.length),original);
  assert.equal(raw.byItem.get(rows.at(-2)).parts.length,1);
  const presses = events.filter(e => e.role === 'action');
  assert.equal(presses.length,9);
  assert.ok(presses.every((e,i) => e.batch === batch && e.treeLevel === 3 && e.treeParent === 'batch' && e.step === i+1));
  const {boxes} = Timeline.layout(events,1,()=>40,{rowKey:e=>e.treeLevel});
  assert.ok(boxes.filter(b=>b.event.batch).every(b=>b.row>boxes.find(b=>b.event===batch).row));
  assert.equal(events.reduce((n,e)=>n+e.parts.length,0),rows.length);
});

test('batch identity works while running, across overlapping jobs and on cancellation', () => {
  const rows = groupTrace().slice(0,6);
  const other = groupTrace(false,'B2','D2');
  const unrelated = row(109,'tool','act.press · 调用',{},{ref:'other',link:{id:'D1'}});
  const cancel = row(409,'tool','ops_group · 取消',{},{ref:'B1',link:{id:'D1'},level:'warn'});
  for (const extra of [[], [cancel]]) {
    const {events,flowByItem} = Flow.build(Timeline.project([...rows,...other,unrelated,...extra]));
    assert.equal(events.filter(e=>e.role==='batch').length,2);
    assert.equal(flowByItem.get(unrelated).batch,undefined);
    assert.equal(flowByItem.get(rows[2]).batch,flowByItem.get(rows[1]));
    assert.equal(flowByItem.get(other[2]).batch,flowByItem.get(other[1]));
    assert.equal(flowByItem.get(rows[1]).level || '',extra.length ? 'warn' : '');
  }
});

test('ambiguous partial legacy trace does not adopt unrelated actions', () => {
  const rows = groupTrace(true);
  rows.splice(1,2);
  const {events} = Flow.build(Timeline.project(rows));
  assert.equal(events.filter(e=>e.role==='batch').length,1);
  assert.equal(events.filter(e=>e.batch).length,0);
});
