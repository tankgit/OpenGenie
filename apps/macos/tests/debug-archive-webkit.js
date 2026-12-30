// Executed by debug-archive-webkit.swift in two independent, nonpersistent web views.
const one = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const check = (ok, label) => { if (!ok) throw new Error(label); };
const tick = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
const row = (at, lane, title, data = {}, ref = '') => ({at:10000 + at, lane, title, data, ref, group:'R1', link:{id:'D1'}});
const shot = (at, ref, color) => {
  const canvas = document.createElement('canvas');
  canvas.width = 1900; canvas.height = 1200;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = color; ctx.fillRect(0,0,1900,1200);
  return [row(at-30, 'tool', 'Core → App · see.screenshot · 调用', {}, ref),
    {...row(at, 'tool', 'Core → App · see.screenshot · 返回', {jpeg_b64:'••••••'}, ref),
      media:{mime:'image/jpeg', pixels:[1900,1200], b64:canvas.toDataURL('image/jpeg').split(',')[1]}}];
};
const clips = Array.from({length:241}, (_,i) => ({id:`C${i}`, at:10000+40*i,
  lane:['audio_mic','audio_o5','audio_play'][i%3], label:`音频 ${i}`, encoding:'pcm_s16le',
  durationMs:40, sampleRate:16000, channels:1, pcm:btoa('\x00\x00'.repeat(640)), peaks:[0,.1,.4,.1]}));
if (!snapshot) {
  window.traceState(true,true,true);
  window.traceBatch({stats:{model:'source-model',first:112,brain:'source-brain'},rows:[
    row(20, 'route', '进入快速通道'),
    row(40, 'brain', '后台任务开始', {event:'task_start', task:'lp-1', goal:'测试'}),
    ...shot(120,'S1','#225599'),
    row(180,'tool','act.click · 调用',{x:200},'R'), row(500,'tool','act.click · 返回',{ok:true},'R'),
    ...shot(590,'S2','#990099'),
    row(750,'brain','后台任务结束',{event:'task_done',task:'lp-1'}),
    row(800,'route','快速通道 · done',{status:'done'}),
  ]});
  one('#zoom-fit').click();
  await tick();
  one('.tree-source-tool').click();
  one('.screen-preview-image').click();
  await one('.viewer-image').decode();
  await tick();
  check(one('#viewer').open && one('#viewer-label').textContent.startsWith('操作前'), 'open viewer');
  check(one('.viewer-image').width < 1900, 'fit');
  one('#viewer-actual').click();
  check(one('.viewer-image').width === 1900 && one('#viewer-stage').scrollWidth > 1800, 'original size');
  one('#viewer').dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight', bubbles:true}));
  await one('.viewer-image').decode(); await tick();
  check(one('#viewer-label').textContent.startsWith('操作后') && one('#viewer-next').disabled,'next frame');
  one('#viewer-save').click();
  one('#viewer-close').click();
  await tick();
  check(!one('#viewer').open && !one('.viewer-image'), 'close and release image');
  window.traceBatch({rows:Array.from({length:4001}, (_,i) => ({at:11000+i,lane:'system',title:'event '+i})),audio:clips});
  one('#search').value = 'non-matching-filter';
  one('#search').dispatchEvent(new Event('input'));
  one('#export').click();
  one('#export-zip').click();
  return 'Source captured 4,011 events and 241 clips, including records evicted by both live buffers';
}
window.traceState(false,false,false);
window.traceImport(JSON.parse(snapshot));
await tick();
check(one('#state').textContent.includes('4011 条') && one('#state').textContent.includes('241 段'), 'replay lost history');
check(one('#front').textContent.includes('source-model') && one('#first').textContent === '112','offline stats');
check(one('#clear').getBoundingClientRect().right <= innerWidth, 'header clips at min width');
check(all('.tree-branches path').length === 2, 'tree edges');
const action = one('.tree-source-tool');
action.querySelector('.event-thumb').click();
await one('.viewer-image').decode();
check(one('#viewer').open && all('.screen-preview-image').length === 2, 'thumbnail opens pair');
one('#viewer-close').click();
await tick();
await Promise.all(all('.screen-preview-image').map(image => image.decode()));
all('.frame-save')[1].click();
for (const lane of ['audio_mic','audio_o5','audio_play']) {
  one(`.lane-${lane} .audio-chip`).click();
  const player = one('#detail audio');
  check(player && player.src.startsWith('blob:'), 'missing audio '+lane);
  if (!player.readyState) await new Promise((resolve,reject) => {player.onloadedmetadata=resolve;player.onerror=()=>reject(new Error('WAV error'));});
  check(Math.abs(player.duration - .04) < .001, 'audio duration');
}
try {window.traceImport({schema:'opengenie.debug-log',version:2,rows:[null]});} catch {}
check(one('#state').textContent.includes('4011 条') && one('.tree-source-tool'), 'bad import discarded trace');
return 'Fresh offline page restored 4,011 events, 241 clips, tree, images, original bytes and three WAV lanes';
