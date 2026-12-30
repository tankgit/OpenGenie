// Run with node site/tests/release.cjs <site URL> using Chrome and playwright-core.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--mute-audio'] });
  try {
    const page = await browser.newPage({ viewport: {width: 390, height: 844} });
    const release = { tag_name: 'v1.2.3', draft: false, prerelease: false, assets: [
      { name: 'OpenGenie-1.2.3.dmg', state: 'uploaded', digest: 'sha256:' + 'a'.repeat(64), size: 1048576 }
    ] };
    let mode;
    await page.route('https://api.github.com/repos/tankgit/OpenGenie/releases/latest', route => {
      if (mode === 'offline') return route.abort();
      if (mode === 'preview') return route.fulfill({ json: {...release, prerelease: true} });
      return route.fulfill({ status: mode, json: release });
    });
    for (mode of [200, 403, 429, 'offline', 404, 'preview']) {
      const url = new URL(process.argv[2]);
      url.searchParams.set('case', mode);
      url.hash = 'download';
      await page.goto(url.href, {waitUntil: 'domcontentloaded'});
      const card = page.locator('#dl-card:not([data-state=loading])');
      await card.waitFor();
      const href = await page.locator('#dl-btn').getAttribute('href');
      if (mode === 404 || mode === 'preview') {
        assert.equal(await card.getAttribute('data-state'), 'fallback');
        assert(href.endsWith('/releases'));
        assert(await page.locator('.dl-sha').isHidden());
      } else {
        assert.equal(await card.getAttribute('data-source'), mode === 200 ? 'api' : 'snapshot');
        const version = await card.locator('[data-ver]').innerText();
        assert.match(version, /^\d+\.\d+\.\d+$/);
        assert.equal(href, `https://github.com/tankgit/OpenGenie/releases/tag/v${version}`);
        assert.equal(await page.locator('.hero .dl-link').getAttribute('href'), href);
        const hash = await page.locator('[data-sha]').innerText();
        assert.match(hash, /^[a-f0-9]{64}$/);
        if (mode === 200) assert.equal(hash, 'a'.repeat(64));
      }
      assert(await page.evaluate(() => document.scrollingElement.scrollWidth <= innerWidth));
      console.log('Release', mode, 'OK');
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
