// What the TV app says of titles on their way, in tv_harness.js's fake TV: on Home's cards and in
// its hero. Usage: node --expose-internals tv_downloads_row_harness.js home
'use strict';
const { tv, ready } = require('./tv_harness');

const STATES = ['downloading', 'importing', 'queued', 'needs_attention', 'searching', 'wanted', 'stuck', null];
// Each card's row of Downloads; one only wanted has none.
const ROWS = [{ state: 'downloading', percent: 38, minutes: 12 }, { state: 'almost_ready' }, { state: 'queued' }, { state: 'needs_attention' },
  { state: 'searching', looking: true }, null, { state: 'stuck', stuck: 'admin' }, null];
const card = (n, state) => ({ ref: 'movie-' + n, rating_key: null, title: 'Title ' + n, year: 2024, kind: 'movie', poster: null, progress: null, state,
  download: ROWS[n - 1] && { group: 'way', kind: 'film', title: 'Title ' + n, percent: null, minutes: null, season: null, ready: 0, of: 0, play: null, ...ROWS[n - 1] } });
const cards = () => STATES.map((state, i) => card(i + 1, state));

function opened(items = cards()) {
  const t = tv({ kept: 'tok', app: { script: "TV.screen.add('title', { draw: function () {} });" } });
  t.answers.poll = () => ready({ play: null });
  t.answers.me = { ok: true, capabilities: { ai: false } };
  t.answers['app/home'] = { hero: card(2, 'importing'), rows: [{ id: 'downloads', title: 'Downloads', items, after: null }] };
  t.run();
  return t;
}

const said = (nodes, sel) => nodes.map((c) => { const st = c.querySelector(sel); return st ? st.textContent : null; });

const SCENARIOS = {
  // A search that ended with a library's disk away, and one not yet looked for while nothing is filed.
  async stopped() {
    const away = card(5, 'searching');
    Object.assign(away.download, { looking: false, sought: true, told: 'library_away' });
    const t = opened([away, { ...card(6, 'wanted'), outage: 'filing' }]);
    await t.step(50);
    return { said: said(t.appDoc.querySelectorAll('.tvr-trk')[0].children, '.tvc-st'), errors: t.errors };
  },
  // Films in Continue watching: one whose disk is away, one of those got again, and one that plays.
  async away() {
    const film = (n, more) => ({ ...card(n, null), download: null, progress: 0.4, ...more });
    const t = opened([film(1, { away: true }), film(2, { away: true, state: 'queued' }), film(3)]);
    await t.step(50);
    const all = t.appDoc.querySelectorAll('.tvr-trk')[0].children;
    const dimmed = all.map((c) => c.classList.contains('is-away'));
    await t.step(1500);
    return { said: said(all, '.tvc-st'), dimmed, hero: t.appDoc.querySelectorAll('.tvh-meta').pop().textContent, errors: t.errors };
  },
  // Which words stand with downloads off.
  async dates() {
    const t = opened();
    await t.step(50);
    const words = ['Home 14\u00a0Dec', 'Cinema 14\u00a0Dec', 'Home 14\u00a0Dec 2028', 'Home videos'];
    return words.map((w) => t.win.TV.rows.told(w, 'off'));
  },
  async home() {
    const t = opened();
    await t.step(50);
    const all = t.appDoc.querySelectorAll('.tvr-trk')[0].children;
    const heroes = [];
    for (let i = 0; i < all.length; i += 1) {
      await t.step(1500);
      heroes.push(t.appDoc.querySelectorAll('.tvh-meta').pop().textContent);
      t.key(39);
    }
    return { said: said(all, '.tvc-st'), dimmed: all.map((c) => c.classList.contains('tvc-dl')), heroes, errors: t.errors };
  },
};

SCENARIOS[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)),
  (e) => { console.error(e); process.exit(1); });
