/* Node test of the plugin settings-panel bridge helpers in apps/macos/web/settings.js (docs/11 §4.2, P2-4):
   loads exactly the `panel-bridge:begin … panel-bridge:end` block (pure functions, no DOM) into a vm context and
   checks the srcdoc it builds, the message filter, `get` never carrying a secret, and the rate limit.
   It does NOT drive a real WKWebView iframe (sandbox / CSP enforcement is the browser's job).

       node core/tests/settings_panel_bridge_test.js
*/
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const src = fs.readFileSync(path.join(__dirname, '..', '..', 'apps', 'macos', 'web', 'settings.js'), 'utf8');
const a = src.indexOf('/* ---- panel-bridge:begin');
const b = src.indexOf('/* ---- panel-bridge:end */');
if (a < 0 || b < 0) throw new Error('panel-bridge block not found');
const ctx = { crypto: require('crypto').webcrypto, JSON, Math, Number, Array, Object, String, Uint8Array, Error };
vm.createContext(ctx);
vm.runInContext(src.slice(a, b) + '\nthis.API = { PANEL_CSP, PANEL_SANDBOX, PANEL_OPS, plPanelToken, plPanelDoc, plPanelCheck, plPanelGet, plPanelSchema, plPanelRate, PANEL_RATE };', ctx);
const P = ctx.API;

let ok = 0;
function check(cond, what) { if (!cond) { console.error('✗ ' + what); process.exit(1); } ok += 1; console.log('✓ ' + what); }
function throws(fn) { try { fn(); return false; } catch (e) { return true; } }

// ---- token + document
const tok = P.plPanelToken();
check(/^[0-9a-f]{32}$/.test(tok) && tok !== P.plPanelToken(), 'token: 128 random bits, hex, new each render');
check(P.PANEL_SANDBOX === 'allow-scripts', 'sandbox is allow-scripts only (no same-origin / popups / forms / top-navigation)');
for (const d of ["default-src 'none'", "connect-src 'none'", "form-action 'none'", "base-uri 'none'", "frame-src 'none'", "img-src data: blob:"]) {
  check(P.PANEL_CSP.includes(d), `CSP has ${d}`);
}
check(!/https?:|\*/.test(P.PANEL_CSP), 'CSP allows no remote origin at all');
const PANEL = '<!doctype html><html><head><title>x</title><meta http-equiv="Content-Security-Policy" content="default-src *"></head><body><p>hi</p></body></html>';
const doc = P.plPanelDoc(tok, PANEL);
const iCsp = doc.indexOf('Content-Security-Policy'), iScript = doc.indexOf('<script>'), iPanel = doc.indexOf(PANEL);
check(doc.startsWith('<!doctype html><html><head><meta charset="utf-8">'), 'srcdoc starts with our own doctype / head');
check(iCsp > 0 && iCsp < iScript && iScript < iPanel, 'order: CSP meta first, then the prelude, then the plugin HTML');
check(doc.endsWith(PANEL), "the plugin's HTML is appended unchanged (its own CSP can only narrow ours)");
check(doc.includes(JSON.stringify(tok)), 'the token is embedded as a JSON string literal');
check(throws(() => P.plPanelDoc('"};alert(1)//', PANEL)) && throws(() => P.plPanelDoc('ABC', PANEL)), 'a non-hex token is refused (nothing unescaped goes into the prelude)');
const prelude = doc.slice(iScript + 8, doc.indexOf('</script>', iScript));
check(!prelude.includes('</'), 'the prelude cannot close its own <script> early');
check(prelude.includes('e.source!==window.parent') && prelude.includes('d.token!==T'), 'the panel side only accepts replies from its parent with its token');

// ---- the prelude actually works: run it in a fake window and look at what it posts
const posted = [];
const listeners = [];
const fakeParent = { postMessage: (m, o) => posted.push([m, o]) };
const win = { parent: fakeParent, addEventListener: (t, f) => { if (t === 'message') listeners.push(f); } };
win.window = win;
const pctx = vm.createContext({ window: win, Promise, Object, String, Error });
vm.runInContext(prelude, pctx);
const GS = win.GenieSettings;
check(GS && typeof GS.get === 'function' && typeof GS.set === 'function' && typeof GS.schema === 'function' && Object.isFrozen(GS), 'window.GenieSettings: get / set / schema / all / resize, frozen');
check(throws(() => { 'use strict'; Object.defineProperty(win, 'GenieSettings', { value: {} }); }), 'GenieSettings cannot be replaced');
const pr = GS.set('city', '上海');
const [m0, origin] = posted[0];
check(m0.genie === 'settings' && m0.token === tok && m0.op === 'set' && m0.key === 'city' && m0.value === '上海' && m0.id === 1 && origin === '*',
  'set() posts {genie, token, id, op, key, value} to the parent');
listeners.forEach((f) => f({ source: {}, data: { genie: 'settings-reply', token: tok, id: 1, ok: true, result: 'forged' } }));
listeners.forEach((f) => f({ source: fakeParent, data: { genie: 'settings-reply', token: 'x', id: 1, ok: true, result: 'forged' } }));
listeners.forEach((f) => f({ source: fakeParent, data: { genie: 'settings-reply', token: tok, id: 1, ok: true, result: { changed: true } } }));
const pr2 = GS.get('nope');
listeners.forEach((f) => f({ source: fakeParent, data: { genie: 'settings-reply', token: tok, id: 2, ok: false, error: '这个插件没有设置项 nope' } }));

// ---- parent-side message filter
const C = (d) => P.plPanelCheck(d, tok);
check(C({ genie: 'settings', token: tok, id: 1, op: 'get' }).ok, 'a well-formed get passes');
check(C({ genie: 'settings', token: tok, id: 2, op: 'get', key: 'city' }).req.key === 'city', 'get with a key passes');
check(C({ genie: 'settings', token: tok, id: 3, op: 'set', key: 'city', value: '上海' }).req.value === '上海', 'a set passes with its value');
check(C({ genie: 'settings', token: 'f'.repeat(32), id: 1, op: 'get' }).ignore, 'a wrong token is ignored (no answer)');
check(C({ genie: 'other', token: tok, id: 1, op: 'get' }).ignore && C(null).ignore && C('get').ignore && C([1]).ignore, 'foreign / malformed messages are ignored');
check(C({ genie: 'settings', token: tok, id: 'x', op: 'get' }).ignore && C({ genie: 'settings', token: tok, id: -1, op: 'get' }).ignore, 'a bad id is ignored');
for (const op of ['call', 'rpc', 'plugins.settings_set', 'settings.set', 'vault.get', '__proto__']) {
  const r = C({ genie: 'settings', token: tok, id: 4, op });
  check(!r.ok && r.error === '不支持的操作', `op ${op} is refused (fixed whitelist: ${P.PANEL_OPS.join(' / ')})`);
}
check(!C({ genie: 'settings', token: tok, id: 5, op: 'set', key: 'assistant.name', value: 'x' }).ok, 'a dotted (global) setting key is refused');
check(!C({ genie: 'settings', token: tok, id: 5, op: 'set', key: '../x', value: 'x' }).ok, 'a path-like key is refused');
check(!C({ genie: 'settings', token: tok, id: 5, op: 'set', value: 'x' }).ok, 'set without a key is refused');
check(!C({ genie: 'settings', token: tok, id: 5, op: 'set', key: 'a', value: { method: 'vault.get' } }).ok, 'an object value is refused');
check(!C({ genie: 'settings', token: tok, id: 5, op: 'set', key: 'a', value: 'x'.repeat(20001) }).ok, 'an oversized value is refused');
check(C({ genie: 'settings', token: tok, id: 5, op: 'set', key: 'tags', value: ['a', 'b'] }).ok, 'a list of strings is fine');
check(C({ genie: 'settings', token: tok, id: 5, op: 'get', plugin: 'com.other', method: 'x' }).req.plugin === undefined, 'extra fields (plugin id, method) are dropped');
check(C({ genie: 'settings', token: tok, id: 6, op: 'resize', value: 99999 }).req.value === 1200 && C({ genie: 'settings', token: tok, id: 6, op: 'resize', value: 1 }).req.value === 80,
  'resize is clamped to 80–1200 px');

// ---- get never carries a secret
const st = { schema: [{ key: 'city', type: 'string', label: '城市', default: '北京' }, { key: 'api_key', type: 'secret', label: 'Key', default: 'sk-should-not-show' }],
  values: { city: '上海', api_key: 'sk-LEAK' }, secrets: { api_key: true } };
const all = P.plPanelGet(st);
check(all.values.city === '上海' && !('api_key' in all.values) && all.secrets.api_key === true, 'get(): non-secret values + filled flags');
check(!JSON.stringify(all).includes('sk-'), 'get(): no secret value even if one leaked into values');
check(JSON.stringify(P.plPanelGet(st, 'api_key')) === '{"filled":true}' && P.plPanelGet(st, 'city') === '上海', 'get(key): a secret → {filled}, others → the value');
check(throws(() => P.plPanelGet(st, 'other')), "get(key) of a key the plugin doesn't have: rejected");
check(!JSON.stringify(P.plPanelSchema(st)).includes('sk-') && P.plPanelSchema(st)[0].label === '城市', 'schema(): labels / types, never a secret default');

// ---- rate limit
const times = [];
let allowed = 0;
for (let i = 0; i < 100; i++) if (P.plPanelRate(times, 1000)) allowed++;
check(allowed === P.PANEL_RATE.n, `rate limit: ${P.PANEL_RATE.n} per ${P.PANEL_RATE.ms / 1000} s`);
check(P.plPanelRate(times, 1000 + P.PANEL_RATE.ms + 1), '…and it recovers after the window');

Promise.all([pr, pr2.then(() => 'resolved', (e) => e.message)]).then(([r1, r2]) => {
  check(r1 && r1.changed === true, 'the promise resolves only from the real reply (forged ones ignored)');
  check(r2 === '这个插件没有设置项 nope', 'an error reply rejects with the readable message');
  console.log(`\nall ${ok} checks passed`);
});
