// Whether each pair of scripts parses to the same tree, positions aside.
// Usage: node --expose-internals same_ast.js <a.js> <b.js> [<c.js> <d.js> ...]; prints {"a.js": true|"why"}.
'use strict';
const fs = require('fs');
const acorn = require('internal/deps/acorn/acorn/dist/acorn');

const tree = (file) => JSON.stringify(
  acorn.parse(fs.readFileSync(file, 'utf8'), { ecmaVersion: 'latest' }),
  (key, value) => (key === 'start' || key === 'end' ? undefined : value),
);

const out = {};
for (let i = 2; i < process.argv.length; i += 2) {
  try {
    out[process.argv[i]] = tree(process.argv[i]) === tree(process.argv[i + 1]) || 'trees differ';
  } catch (e) {
    out[process.argv[i]] = e.message;
  }
}
console.log(JSON.stringify(out));
