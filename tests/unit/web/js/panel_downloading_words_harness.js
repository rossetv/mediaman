// Calls the Downloads page's wording, which touches no page, under node. Usage: node <this>
// '[[function, ...arguments], ...]' prints what each call gives.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ctx = { URL };
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(
  path.resolve(__dirname, '../../../../src/mediaman/web/static/js/settings/downloading/words.js'), 'utf8'), ctx);

const W = ctx.MM.settings.downloadingWords;
console.log(JSON.stringify(JSON.parse(process.argv[2]).map(([name, ...args]) => W[name](...args))));
