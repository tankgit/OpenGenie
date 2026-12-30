// node --test apps/macos/tests/debug-timeline.test.cjs
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {project, layout, viewport} = require('../web/debug-timeline.js');

function row(at, title, args = {}) {
  return {kind: 'row', at, r: {at, lane: 'front', title, group: 'R1', ...args}};
}
function unit(at, n, status, args = {}) {
  return row(at, `O5 输出单元${status}`, {data: {unit: n}, ...args});
}
const span = (at, end, title = 'x') => ({at, end, title});
const point = (at, title = 'x') => span(at, at, title);
const natural = text => text.length * 11 + 16;

test('O5 unit zero, out-of-order finishes, and a partial unit keep their true endpoints', () => {
  const raw = [unit(1, 0, '开始'), unit(2, 1, '开始'), unit(3, 1, '完成'), unit(4, 0, '完成'), unit(5, 2, '开始')];
  const original = JSON.stringify(raw);
  const {byItem, events} = project(raw);
  assert.deepEqual(events.map(e => [e.at, e.end, e.parts.length]), [[1, 4, 2], [2, 3, 2], [5, 5, 1]]);
  assert.equal(byItem.get(raw[0]), byItem.get(raw[3]));
  assert.equal(JSON.stringify(raw), original);
});

test('do not merge across turns, sessions, unrelated lifecycle names or missing IDs', () => {
  const raw = [unit(1, 1, '开始'), unit(2, 1, '完成', {group:'R2'}),
    row(3, '正在连接前台', {lane: 'system'}), unit(4, 1, '完成'),
    unit(5, null, '开始'), unit(6, null, '完成'), row(7, 'a · 调用', {ref:'X'}),
    row(8, 'b · 返回', {ref:'X'}), row(9, 'a · 返回', {ref:'X', lane:'tool'})];
  assert.equal(project(raw).events.length, raw.length);
});

test('LLM invocation keeps the first token, failure status and both payloads together', () => {
  const opts = {lane:'brain', ref:'L1'};
  const raw = [row(30, '模型 · 调用', opts), row(42, '模型 · 首个输出', {...opts, ms:12}),
    row(80, '模型 · 失败', {...opts, level:'error', ms:49.5})];
  const {events, byItem} = project(raw);
  assert.equal(events.length, 1);
  assert.deepEqual(events[0].parts, raw);
  assert.deepEqual([events[0].at, events[0].end, events[0].level], [30, 80, 'error']);
  assert.equal(byItem.get(raw[1]), events[0]);
  assert.equal(project(raw.slice(0, 2)).events.length, 2);
});

test('several roles reusing a ref do not hijack a tool response; receipt can arrive from a child task', () => {
  const tool = {lane:'tool', ref:'c7'};
  const raw = [row(10, 'O5 → delegate_task', tool), row(10, 'O5 电脑委派到达', {...tool, lane:'route'}),
    row(11, 'O5 直接操作 · 调用', tool), row(19, 'O5 直接操作 · 取消', {...tool, level:'warn'}),
    row(20, '工具 → O5', {...tool, task:'child'})];
  assert.deepEqual(project(raw).events.map(e => [e.at,e.end]), [[10,20],[10,10],[11,19]]);
});

test('queue resumes, speech turns, planner tasks and Bridge requests match exactly once', () => {
  const q = {lane:'route', ref:'Q1'};
  const planner = event => ({lane:'brain', data:{event,task:'lp-1'}});
  const raw = [row(1, '动作开始', q), row(3, '动作等待用户回答', q),
    row(4, '检测到说话', {lane:'input'}), row(5, '检测到句末', {lane:'input'}),
    row(6, '动作开始', q), row(7, '后台任务开始', planner('task_start')),
    row(8, 'Core → App · act.click · 调用', {lane:'tool',ref:'C1'}),
    row(9, 'Core → App · act.click · 返回', {lane:'tool',ref:'C1'}),
    row(10, '后台任务结束', planner('task_done')), row(11, '动作结束', q)];
  assert.deepEqual(project(raw).events.map(e => [e.at,e.end]), [[1,3],[4,5],[6,11],[7,10],[8,9]]);
});

test('completion timestamps look backward, explicit ranges and audio look forward', () => {
  const raw = [row(5000,'最终转写',{ms:125.5}), row(3000,'look',{durationMs:600}),
    row(5200,'x',{endAt:5300}), {kind:'clip',at:1000,c:{durationMs:1200}}];
  assert.deepEqual(project(raw).events.map(e => [e.at,e.end]), [[1000,2200],[3000,3600],[4874.5,5000],[5200,5300]]);
});

test('natural point labels yield to the next start, including when the neighbor is offscreen', () => {
  const events = [point(0, '非常长的事件标题'), point(42, '短'), point(100, '长'.repeat(40))];
  const {boxes, rowCount} = layout(events, 1, natural);
  assert.equal(rowCount, 1);
  assert.deepEqual(boxes.map(b => b.width), [39,27,456]);
  assert.deepEqual(viewport(boxes, 5, 1, 30).map(b => [b.left,b.width]), [[-5,39]]);
  assert.deepEqual(viewport(boxes, 38, 1, 5).map(b => [b.left,b.width]), [[-38,39],[4,27]]);
  assert.equal(viewport(boxes,39,1,2).length, 0);
});

test('real intervals allocate as many parallel tracks as needed; adjacent intervals reuse a row', () => {
  const events = [span(0,30), span(1,60), span(2,90), span(3,120), point(4), span(30,40)];
  const {boxes, rowCount} = layout(events, 2, natural);
  assert.equal(rowCount, 5);
  assert.deepEqual(boxes.map(b => b.row), [0,1,2,3,4,0]);
  assert.deepEqual(boxes.filter(b=>b.timed).map(b=>b.width), [60,118,176,234,20]);
});

test('simultaneous starts are separate; no three-row or 240-item ceiling', () => {
  const events = Array.from({length: 501}, (_,i)=>point(Math.floor(i/5)));
  const {boxes, rowCount} = layout(events, .1, natural);
  assert.equal(rowCount,5);
  assert.equal(viewport(boxes,0,.1,200).length,501);
  assert.ok(boxes[0].width > 0 && boxes[0].width < .1);
});

test('pan preserves full spans, waveform scale and stable row positions; no sticky label', () => {
  const {boxes} = layout([span(0,10000),span(20,240),span(40,5000)], 2, natural);
  const first = viewport(boxes,200,2,900);
  const second = viewport(boxes,300,2,900);
  assert.deepEqual(first.map(b=>[b.left,b.width,b.row]), [[-400,20000,0],[-360,440,1],[-320,9920,2]]);
  assert.deepEqual(second.map(b=>[b.left,b.width,b.row]), [[-600,20000,0],[-520,9920,2]]);
  assert.equal(viewport(boxes,10000,2,900).length,0);
});

test('task tree layout reserves separate depth bands for parent and child tracks', () => {
  const events = [
    {...span(0, 80, 'route'), treeLevel: 0, treeKind: 'route'},
    {...span(5, 75, 'planner'), treeLevel: 1, treeKind: 'planner'},
    {...span(10, 30, 'model'), treeLevel: 2, treeKind: 'model'},
    {...span(20, 50, 'tool'), treeLevel: 3, treeKind: 'action'},
  ];
  const result = layout(events, 1, natural, {rowKey: event => event.treeLevel});
  assert.equal(result.rowCount, 4);
  assert.deepEqual(result.boxes.map(box => [box.event.title, box.row]), [
    ['route', 0], ['planner', 1], ['model', 2], ['tool', 3],
  ]);
});

test('elapsed since speech is not a repeated action; use actual probe time when available', () => {
  const events = project([row(4000,'首个应用动作核对',{lane:'route',ms:3000,data:{asr_ms:120}}),
    row(5000,'首个应用动作核对',{lane:'route',ms:4000}),
    row(6000,'O5 电脑委派到达',{lane:'route',ms:5000})]).events;
  assert.deepEqual(events.map(e=>[e.at,e.end]), [[3880,4000],[5000,5000],[6000,6000]]);
  assert.equal(layout(events,.5,natural).rowCount,1);
});
