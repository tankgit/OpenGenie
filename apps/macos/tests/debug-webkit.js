// Executed as the body of WKWebView.callAsyncJavaScript by debug-webkit.swift.
const check = (ok, what) => { if (!ok) throw new Error(what); };
const one = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const tick = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
const enter = (node, altKey = false) => {
  const rect = node.getBoundingClientRect();
  node.dispatchEvent(new MouseEvent('mouseenter', {altKey, clientX:rect.x + 3, clientY:rect.y + 9}));
};
const option = down => document.dispatchEvent(new KeyboardEvent(down ? 'keydown' : 'keyup',
  {bubbles:true, key:'Alt', code:'AltLeft', altKey:down}));
const tipVisible = () => !!one('[role=tooltip]')?.getClientRects().length;
const frame = color => {
  const canvas = document.createElement('canvas');
  canvas.width = 384; canvas.height = 240;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = color; ctx.fillRect(0, 0, 384, 240);
  return {mime:'image/jpeg', b64:canvas.toDataURL('image/jpeg').split(',')[1], rect:[0,0,192,120], pixels:[384,240]};
};
const before = frame('#047857'), after = frame('#9333ea');
const row = (at, lane, title, data = {}, ref = '', id = 'D1') =>
  ({at:10000 + at, lane, title, ref, data, group:'R1', link:{id}});
const shot = (at, ref, media, id) => [
  row(at - 50, 'tool', 'Core → App · see.screenshot · 调用', {}, ref, id),
  {...row(at, 'tool', 'Core → App · see.screenshot · 返回', {jpeg_b64:'••••••'}, ref, id), media},
];
const rows = [
  row(0, 'input', '检测到说话'), row(400, 'input', '检测到句末'),
  row(100, 'route', '进入快速通道'),
  row(130, 'brain', '后台任务开始', {event:'task_start', task:'lp-1', goal:'测试'}),
  ...shot(350, 'C1', before),
  row(355, 'brain', '环境观察', {event:'obs', task:'lp-1', obs_ms:150, image:true}),
  ...shot(480, 'C2', frame('#cc0000'), 'D2'),
  row(500, 'tool', 'act.click · 调用', {}, 'C3'), row(950, 'tool', 'act.click · 返回', {ok:true}, 'C3'),
];
const load = rows => window.traceImport({schema:'opengenie.debug-log', version:2, rows});
window.traceState(true, true, false);
load(rows);
await tick();
const action = () => one('.tree-source-tool');
action().click();
check(all('.screen-preview-image').length === 1 && one('.screen-preview-image').src.endsWith(before.b64), 'wrong task in before frame');
const rest = [...shot(1050, 'C4', after), row(1500,'brain','后台任务结束',{event:'task_done',task:'lp-1'}),
  row(1510,'route','快速通道 · done',{status:'done'})];
window.traceBatch({rows:rest});
await tick();
const images = all('.screen-preview-image');
check(images.length === 2 && images[1].src.endsWith(after.b64), 'late screenshot missing');
check(all('figcaption').map(c=>c.textContent).join('/') === '操作前 · 384×240/操作后 · 384×240', 'incorrect pixel labels');
const idle = one('.tree-branches');
let active = one('.tree-highlight');
const z = node => Number(getComputedStyle(node).zIndex);
check(idle.children.length === 3 && Number(getComputedStyle(idle).opacity) < 0.5, 'idle tree');
check(idle.ownerSVGElement !== active.ownerSVGElement &&
  [idle, active].every(g => getComputedStyle(g.ownerSVGElement).pointerEvents === 'none'), 'independent click-through layers');
check(all('.tree-node').every(chip => z(idle.ownerSVGElement) < z(chip) &&
  getComputedStyle(chip).backgroundColor.startsWith('rgb(')), 'opaque chips cover idle links');
const target = uid => one(`.tree-node[data-uid="${uid}"]`).getBoundingClientRect();
for (const line of idle.children) {
  const box = line.ownerSVGElement.getBoundingClientRect();
  const parent = target(line.dataset.parentUid), child = target(line.dataset.childUid);
  const start = line.getPointAtLength(0);
  const end = line.getPointAtLength(line.getTotalLength() - 10); // Two 5px arrowhead segments.
  check(Math.abs(box.x + start.x - parent.left) < 1 && Math.abs(box.x + end.x - child.left) < 1 &&
        Math.abs(box.y + start.y - (parent.top + parent.height / 2)) < 1 &&
        Math.abs(box.y + end.y - (child.top + child.height / 2)) < 1 &&
        line.getBBox().x < Math.min(start.x, end.x) - 5, 'left midpoint elbows');
}
enter(action());
check(tipVisible() && active.children.length === 2 && all('.tree-related').length === 3, 'action ancestry only');
check(all('.tree-node').every(chip => z(active.ownerSVGElement) > z(chip)), 'highlight above every chip');
for (const path of active.children) {
  check(path.getAttribute('d') === idle.querySelector(`[data-child-uid="${path.dataset.childUid}"]`).getAttribute('d'),
    'hover must not move endpoints');
}
check(getComputedStyle(active).opacity === '1' && parseFloat(getComputedStyle(active).strokeWidth) > 2 &&
  getComputedStyle(active).filter !== 'none', 'highlight style');
for (const image of [one('.event-thumb'), one('.debug-hover-image'), ...images]) {
  await image.decode();
  check(image.naturalWidth === 384 && image.naturalHeight === 240 && image.width > 0, 'image decode / layout');
}
option(true);
check(!tipVisible() && active.children.length === 2, 'Option must preserve tree hover');
// The highlighted line to the click passes through an earlier observation.
// Even here, the chip must still be the mouse target.
const observation = one('.tree-source-brain:not(.tree-related)');
const rect = observation.getBoundingClientRect();
const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
const svgRect = active.ownerSVGElement.getBoundingClientRect();
const crossing = active.querySelector(`[data-child-uid="${action().dataset.uid}"]`);
check(crossing.isPointInStroke(new DOMPoint(x - svgRect.x, y - svgRect.y)) &&
  document.elementFromPoint(x, y)?.closest('.tree-node') === observation, 'click through highlighted line');
window.traceBatch({rows:[]});
await tick();
active = one('.tree-highlight');
check(!idle.isConnected && !tipVisible() && active.children.length === 2 && action().matches('.tree-hovered'),
  'live redraw under stationary pointer preserves Option and highlight');
option(false);
check(tipVisible(), 'stationary release');
enter(one('.tree-source-route'), true);
check(!tipVisible() && active.children.length === 3 && all('.tree-related').length === 4, 'Option + hover parent');
option(false);
check(tipVisible(), 'release on new node');
one('.tree-source-route').dispatchEvent(new MouseEvent('mouseleave'));
check(!tipVisible() && !active.children.length && !one('.tree-related'), 'leave clears hover');
enter(one('.lane-input .event-chip'), true);
check(!tipVisible(), 'Option outside tree');
load(shot(200, 'C5', undefined));
check(!one('img') && one('#detail').textContent.includes('未保留'), 'redacted screenshot');
load(shot(200, 'C6', {...before,b64:'bm90IGFuIGltYWdl'}));
await Promise.allSettled(all('img').map(img => img.decode()));
await tick();
check(!one('img') && one('#detail').textContent.includes('无法预览'), 'corrupt screenshot');
// Same task, same press method repeated nine times. Hovering a child must
// select only its path, while hovering the batch reaches every press.
const steps = Array.from({length:9},()=>({op:'axpress',ok:true,ms:95,wait_ms:0}));
const batch = {batch_id:'B1'};
const nested = [row(0,'route','进入快速通道'), row(40,'brain','后台任务开始',{event:'task_start',task:'T1'}),
  row(100,'tool','ops_group · 调用',batch,'B1')];
for (let i=0; i<9; ++i) {
  const link = {id:'D1',...batch,step:i+1};
  nested.push({...row(130+i*120,'tool','act.press · 调用',{},`K${i}`),link},
              {...row(225+i*120,'tool','act.press · 返回',{ok:true},`K${i}`),link});
}
nested.push(row(1210,'tool','ops_group · 返回',{...batch,steps,ok:true},'B1'),
  {...row(1212,'brain','后台动作',{event:'action',task:'T1',op:'ops_group',label:'ops_group（9/9 步）',steps,...batch}),ms:1110,origin:'metric'},
  row(1350,'brain','后台任务结束',{event:'task_done',task:'T1'}), row(1450,'route','快速通道 · done'));
load(nested);
await tick();
const [parent,...presses] = all('.tree-source-tool');
check(presses.length === 9 && parent.textContent.includes('9/9'), 'one merged batch above nine presses');
const edges = all('.tree-branches .tree-link');
check(presses.every(p=>p.getBoundingClientRect().top>parent.getBoundingClientRect().bottom &&
  edges.some(line=>line.dataset.childUid===p.dataset.uid && line.dataset.parentUid===parent.dataset.uid)), 'press parent links');
enter(presses[4]);
check(all('.tree-related').length===4 && all('.tree-highlight .tree-link').length===3, 'press path without siblings');
enter(parent);
check(all('.tree-related').length===12 && all('.tree-highlight .tree-link').length===11, 'batch subtree hover');
const lastPressLink = one(`.tree-highlight [data-child-uid="${presses.at(-1).dataset.uid}"]`);
const svgOrigin = lastPressLink.ownerSVGElement.getBoundingClientRect();
for (const button of presses.slice(0,-1)) {
  const r = button.getBoundingClientRect();
  check(!lastPressLink.isPointInStroke(new DOMPoint(r.left+r.width/2-svgOrigin.x, r.top+r.height/2-svgOrigin.y)),
    'highlight crosses a sibling label');
}
parent.click();
check(one('#detail').textContent.includes('第 9 步'), 'group steps visible');
return 'WebKit passed: screenshots, CSP, Option, tree geometry, nine grouped presses, hover and details';
