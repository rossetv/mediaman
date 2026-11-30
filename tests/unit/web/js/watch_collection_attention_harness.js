// Scenarios for a film of a collection whose download Radarr or Sonarr will not import. It borrows the
// page builder of watch_collection_harness.js. Usage: node watch_collection_attention_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');

const source = fs.readFileSync(path.join(__dirname, 'watch_collection_harness.js'), 'utf8')
  .replace(/scenarios\[process\.argv\[2\]\][\s\S]*$/, 'module.exports = { load, SAGA, settle };');
const mod = { exports: {} };
new Function('require', 'module', '__dirname', source)(require, mod, __dirname);
const { load, SAGA, settle } = mod.exports;

const scenarios = {
  // Asked for elsewhere and stuck: it counts as asked for, not as in the library.
  async needsAttention() {
    const p = load(SAGA());
    await p.into('tmdb-movie-2');
    p.told(3, { download_state: 'needs_attention' });
    await settle();
    await p.press(p.q('.coll__get'));
    return { name: p.q('.coll__name').textContent, out: p.q('.coll-out').textContent };
  },
};

scenarios[process.argv[2]]().then((out) => { process.stdout.write(JSON.stringify(out)); }, (err) => { console.error(err); process.exit(1); });
