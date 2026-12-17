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

const wayOf = (t) => {
  const way = t.doc.querySelector('.asked-way');
  return { said: way.getAttribute('aria-label'), warn: way.querySelectorAll('.asked-way__warn').map((s) => s.textContent), cards: t.doc.querySelectorAll('.asked-state').length };
};
const scenarios = {
  // Downloads are one line on the row: one that needs attention is said on it, with the warning look.
  async needsAttention() {
    const t = load({ items: [item(1, 'downloading', { download_state: 'needs_attention' }), item(2, 'downloading', { download_state: 'downloading', download_pct: 40 })] });
    await settle();
    return wayOf(t);
  },
  // All of it in and the import all that is left: still on its way, with nothing to fix.
  async importing() {
    const t = load({ items: [item(1, 'downloading', { download_state: 'downloading', download_pct: 100 })] });
    await settle();
    return wayOf(t);
  },
};
scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)), (err) => { console.error(err); process.exit(1); });
