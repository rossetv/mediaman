// What the TV app says of titles on their way, in tv_harness.js's fake TV: on Home's cards and in
// its hero ('home'), and on Search's cards ('search'). Usage:
// node --expose-internals tv_downloads_row_harness.js <home|search>
'use strict';
const { tv, ready } = require('./tv_harness');

const STATES = ['downloading', 'importing', 'queued', 'needs_attention', 'searching', 'wanted', 'stuck', 'finding_copy', null];
const card = (n, state) => ({ ref: 'movie-' + n, rating_key: null, title: 'Title ' + n, year: 2024, kind: 'movie', poster: null, progress: null, state });
const cards = () => STATES.map((state, i) => card(i + 1, state));

function opened() {
  const t = tv({ kept: 'tok', app: { script: "TV.screen.add('title', { draw: function () {} });" } });
  t.answers.poll = () => ready({ play: null });
  t.answers.me = { ok: true, capabilities: { ai: false } };
  t.answers['app/home'] = { hero: card(2, 'importing'), rows: [{ id: 'downloads', title: 'Downloads', items: cards(), after: null }] };
  t.run();
  return t;
}

const said = (nodes, sel) => nodes.map((c) => { const st = c.querySelector(sel); return st ? st.textContent : null; });

const SCENARIOS = {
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
  async search() {
    const t = opened();
    t.answers['app/search?q=ti&only=library'] = { library: cards(), elsewhere: [] };
    await t.step(50);
    t.appDoc.getElementById('tva-search').click();
    await t.step(400);
    const field = t.appDoc.querySelector('.tv-search input');
    field.value = 'ti';
    field.listeners.input.forEach((fn) => fn({}));
    await t.step(1000);
    return { said: said(t.appDoc.querySelectorAll('.tv-sc'), '.tv-sc-tag'), errors: t.errors };
  },
};

SCENARIOS[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)),
  (e) => { console.error(e); process.exit(1); });
