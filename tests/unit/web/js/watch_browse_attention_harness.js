// Scenarios for the badge of a card whose download Radarr or Sonarr will not import. It borrows the
// page builder of watch_browse_harness.js. Usage: node watch_browse_attention_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');

const source = fs.readFileSync(path.join(__dirname, 'watch_browse_harness.js'), 'utf8')
  .replace(/const name = process\.argv\[2\];[\s\S]*$/, 'module.exports = { load, choose };');
const mod = { exports: {} };
new Function('require', 'module', '__dirname', source)(require, mod, __dirname);
const { load, choose } = mod.exports;

/* The page with Trending chosen, which holds tmdb-movie-5. */
async function trending() {
  const p = load();
  await choose(p, 'trending');
  return p;
}

const badgeOf = (p, ref) => {
  const link = p.doc.querySelectorAll('[data-title-ref]').find((a) => a.getAttribute('data-title-ref') === ref);
  return link && link.querySelector('.watch-badge--state') ? link.querySelector('.watch-badge--state').textContent : null;
};

const scenarios = {
  // All of it in, as the downloads say it: the badge says Almost ready, by the rule every page shares.
  async importing() {
    const p = await trending();
    (p.doc.listeners['mm:title-changed'] || []).forEach((fn) => fn({ detail: { ref: 'tmdb-movie-5', download_state: 'almost_ready', download_pct: null } }));
    return badgeOf(p, 'tmdb-movie-5');
  },
  // A detail reports the download needs attention: the cards of that title say so, in the queued look.
  async needsAttention() {
    const p = await trending();
    (p.doc.listeners['mm:title-changed'] || []).forEach((fn) => fn({ detail: { ref: 'tmdb-movie-5', download_state: 'needs_attention', download_pct: null } }));
    const link = p.doc.querySelectorAll('[data-title-ref]').find((a) => a.getAttribute('data-title-ref') === 'tmdb-movie-5');
    const badge = link && link.querySelector('.watch-badge--state');
    return badge ? [badge.textContent, badge.getAttribute('class')] : null;
  },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
