// Runs the real say.js and title/words.js with no page round them, at a fixed time, and
// prints what each asked call, of the words or else of say.js, answers. Usage: node title_words_harness.js '[[name, ...args]]'
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const NOW = Date.parse('2026-12-22T15:00:00+00:00');

const window = {};
const context = vm.createContext({ window });
vm.runInContext(`Date.now = function () { return ${NOW}; };`, context);
require('./fake_reach')(context);
for (const file of ['downloads/say.js', 'title/words.js']) {
  vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), context, { filename: file });
}
const words = window.MM.title.words;
const out = JSON.parse(process.argv[2]).map(([name, ...args]) => (words[name] || window.MM.downloads[name])(...args));
process.stdout.write(JSON.stringify(out));
