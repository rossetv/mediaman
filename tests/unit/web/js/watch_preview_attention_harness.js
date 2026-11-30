// Scenarios for a preview whose download Radarr or Sonarr will not import. It borrows the page
// builder of watch_preview_harness.js. Usage: node watch_preview_attention_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');

const source = fs.readFileSync(path.join(__dirname, 'watch_preview_harness.js'), 'utf8')
  .replace(/scenarios\[process\.argv\[2\]\][\s\S]*$/, 'module.exports = { load, OUTSIDE, showOf, season };');
const mod = { exports: {} };
new Function('require', 'module', '__dirname', source)(require, mod, __dirname);
const { load, OUTSIDE, showOf, season } = mod.exports;

const stuck = (data) => ({ ...data, download: { ...data.download, state: 'needs_attention', pct: null } });

const scenarios = {
  // All of it in, as the downloads say it: its one line says Importing, by the rule every page shares.
  async importing() {
    const h = load({ api: { [OUTSIDE.ref]: { ...OUTSIDE, download: { ...OUTSIDE.download, state: 'almost_ready', pct: null } } } });
    await h.rest('outside', 1000);
    return h.text('.pv__first');
  },
  // Its one line says so, and nothing offers to download it again.
  async saysItNeedsAttention() {
    const of = async (data, id) => {
      const h = load({ api: { [data.ref]: stuck(data) } });
      await h.rest(id, 1000);
      const first = h.doc.querySelector('.pv__first');
      return [h.text('.pv__first'), first.getAttribute('aria-disabled')];
    };
    return { film: await of(OUTSIDE, 'outside'), show: await of(showOf([season(1, false)]), 'show') };
  },
};

scenarios[process.argv[2]]().then((out) => {
  process.stdout.write(JSON.stringify(out));
}).catch((err) => {
  process.stderr.write(String(err && err.stack || err));
  process.exit(1);
});
