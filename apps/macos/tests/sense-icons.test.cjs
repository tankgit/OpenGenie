const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');

// The fan is rendered with Metal particles, while Settings paints a canvas.
// Keep both sources in sync without requiring WebKit or a running desktop.
test('settings and hover use the same centered sense glyphs and switch order', () => {
  const read = name => readFileSync(join(__dirname, '..', name), 'utf8');
  const js = read('web/settings.js');
  const swift = read('Sources/OpenGenie/Stage/SenseFan.swift');
  const glyphs = [...swift.matchAll(/\.init\(id: "(\w+)", tip: "(.)", hue: .*?glyph: \[([^\]]+)\]/g)];
  const buttons = [...js.matchAll(/senseItem\('(\w+)', '(\w+)', '(.)'/g)];
  assert.deepEqual(buttons.map(m => m[1]), ['mic', 'speak', 'screen', 'ax']);
  assert.deepEqual(glyphs.map(m => m.slice(1, 3)), buttons.map(m => m.slice(2, 4)));
  const pixels = rows => rows.match(/[X.]+/g);
  for (const [, id, , rows] of glyphs) {
    const pattern = new RegExp(`^  ${id}: \\[([^\\]]+)\\]`, 'm');
    const grid = pixels(rows);
    assert.deepEqual(pixels(js.match(pattern)[1]), grid, id);
    assert.equal(grid.length % 2, 1, id);
    assert.ok(grid.every(row => row.length === grid.length), id);
  }
});
