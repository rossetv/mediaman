// Scenarios for a title on the Asked row whose download Radarr or Sonarr will not import. It borrows the
// page builder of watch_asked_harness.js. Usage: node watch_asked_attention_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');

const source = fs.readFileSync(path.join(__dirname, 'watch_asked_harness.js'), 'utf8')
  .replace(/scenarios\[process\.argv\[2\]\][\s\S]*$/, 'module.exports = { load, item, settle };');
const mod = { exports: {} };
new Function('require', 'module', '__dirname', source)(require, mod, __dirname);
const { load, item, settle } = mod.exports;

const scenarios = {
  // Its line says it needs attention, with the warning icon; one still coming in says Downloading.
  async needsAttention() {
    const t = load({ items: [item(1, 'downloading', { download_state: 'needs_attention' }), item(2, 'downloading', { download_state: 'downloading', download_pct: 40 })] });
    await settle();
    return t.doc.querySelectorAll('.asked-state').map((s) => [s.querySelector('.asked-state__text').textContent, s.querySelector('use').getAttribute('href')]);
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)), (err) => { console.error(err); process.exit(1); });
