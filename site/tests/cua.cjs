// Usage: node site/tests/cua.cjs http://127.0.0.1:8080/ (Chrome and playwright-core).
// Serve site/ with HTTP byte ranges enabled to test audio seeking. No live desktop access.
const assert = require('node:assert/strict');
const { chromium } = require('playwright-core');

async function check(page, width, reduced) {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(new URL('#cua', process.argv[2]).href, { waitUntil: 'domcontentloaded' });
  const player = page.locator('.cua-player');
  const get = selector => player.locator(selector);
  const tab = name => get(`.cua-tabs [data-mode=${name}]`).click();
  const step = () => player.getAttribute('data-step');
  const seek = value => get('input').evaluate((el, value) => {
    el.value = value;
    el.dispatchEvent(new Event('input'));
  }, value);
  const fit = async () => {
    assert.equal(await page.evaluate(() => document.scrollingElement.scrollWidth), width);
    assert(await player.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
  };
  assert.deepEqual(await get('.cua-tabs button').allTextContents(), ['边说边做','快速操作','实时游戏','自由绘制']);
  if (reduced) {
    assert.equal(await step(), '8');
    assert.equal(await get('.cua-play').getAttribute('aria-label'), '重播演示');
  } else {
    await page.waitForSelector('.cua-player.is-playing');
    await page.keyboard.press('Escape');
  }
  await fit();
  await seek(3170);
  assert.equal(await get('.cua-lines [aria-pressed=true]').textContent(), '看看有几份。');
  assert.equal(await get('.cua-other:visible').count(), 0);
  await seek(9050);
  assert.match(await get('.cua-status').textContent(), /空隙/);
  await seek(9900);
  const swapped = () => player.evaluate(el => el.querySelector('.cua-alpine').getBoundingClientRect().left >
    el.querySelector('.cua-coast').getBoundingClientRect().left);
  assert(!await swapped());
  await get('.cua-swap').click();
  await player.evaluate(el => Promise.all(el.getAnimations({subtree:true}).map(a => a.finished)));
  assert(await swapped());

  await tab('calc');
  await fit();
  for (const [i,key] of [...'123×45+6='].entries()) {
    await seek(4280 + i*224);
    assert.equal(await get('.cua-calculator .pressed').textContent(), key);
    assert.equal(await get('.cua-batch b.done').count(), i+1);
  }
  assert.equal(await get('.cua-calculator strong').textContent(), '5,541');

  await tab('pop');
  await fit();
  for (const [t,n] of [[3030,'5'],[5500,'10'],[920,'0']]) {
    await seek(t);
    assert.equal(await step(), n);
  }
  await get('.cua-swap').click();
  await get('.cua-desktop').scrollIntoViewIfNeeded();
  for (const bubble of await get('.cua-targets button').all()) {
    // Moving targets never settle for a standard locator click.
    const b = await bubble.boundingBox();
    const input = width < 900 ? page.touchscreen : page.mouse;
    const x = b.x + b.width/2, y = b.y + b.height/2;
    if (width < 900) await input.tap(x,y);
    else await input.click(x,y);
  }
  assert.equal(await step(), '10');
  await tab('art');
  await fit();
  await seek(4400);
  const desktop = await get('.cua-desktop').boundingBox();
  assert((await get('.cua-art').boundingBox()).width < desktop.width*.7);
  await seek(9020);
  assert((await get('.cua-art').boundingBox()).width > desktop.width*.99);
  assert(await get('.cua-art canvas').evaluate(c => c.getContext('2d')
    .getImageData(0,0,c.width,c.height).data.some((value,i) => i%4 === 1 && value > 180)));
  await get('.cua-swap').click();
  assert.match(await get('.cua-art strong').textContent(), /花/);
  if (width === 1440) {
    await tab('files');
    await get('.cua-audio').click();
    await page.waitForFunction(() => window.commandAudio.currentTime > .4);
    await seek(6200);
    await get('.cua-play').click();
    await page.waitForFunction(() => window.commandAudio.currentTime > 6.45);
    await page.keyboard.press('Escape');
    assert(await page.evaluate(() => window.commandAudio.paused && Math.abs(
      window.commandAudio.currentTime*1000 - document.querySelector('.cua-seek').valueAsNumber) < 200));
  }
  assert.deepEqual(errors, []);
}

(async () => {
  const browser = await chromium.launch({channel:'chrome',headless:true,args:['--mute-audio']});
  try {
    for (const width of [1440,1100,901,768,390,320]) {
      const reduced = width === 768;
      const page = await browser.newPage({viewport:{width,height:width === 320 ? 690 : 900},
        reducedMotion: reduced ? 'reduce' : 'no-preference', hasTouch:width < 900});
      await page.addInitScript(() => {
        window.Audio = class extends window.Audio {
          constructor(...args) { super(...args); window.commandAudio = this; }
        };
      });
      await check(page,width,reduced);
      await page.close();
      console.log(`CUA ${width}px OK`);
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
