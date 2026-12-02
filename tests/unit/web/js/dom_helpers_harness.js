// Runs core/dom.js's wording helpers and watch/core.js's plural at a fixed noon, and prints their
// answers as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const NOW = Date.UTC(2026, 11, 2, 12, 0, 0); // Wednesday 2 December 2026
class Noon extends Date { static now() { return NOW; } }
const { makeDocument } = require('./fake_dom');
const ctx = { document: makeDocument(), console, JSON, Array, Object, String, Math, Number, Promise, Error, Date: Noon,
  setTimeout: () => 0, clearTimeout: () => {} };
ctx.window = ctx;
vm.createContext(ctx);
for (const f of ['core/dom.js', 'watch/core.js']) vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx);
const dom = ctx.MM.dom;
const plural = ctx.MMWatch.core.plural;
console.log(JSON.stringify({
  minutes: [0, 40, 60, 65, 120].map(dom.minutes),
  rate: [undefined, 850 * 1024, 3 * 1048576, 3.04 * 1048576, 250 * 1048576, 1280 * 1048576].map(dom.rate),
  leaving: [-1, 0, 1, 5].map(dom.leavingText),
  leavingShort: [-1, 0, 1, 5].map(dom.leavingShortText),
  day: ['2026-03-03T10:00:00Z', '2025-03-03T10:00:00Z'].map(dom.day),
  dayTime: dom.dayTime('2026-03-03T10:05:00Z'),
  lately: ['2026-12-02T09:30:00Z', '2026-11-30T09:30:00Z', '2026-11-20T09:30:00Z', 'nope'].map(dom.lately),
  plural: [plural(undefined, 'title'), plural(1, 'title'), plural(1200, 'title'), plural(2, 'film', 'films')],
}));
