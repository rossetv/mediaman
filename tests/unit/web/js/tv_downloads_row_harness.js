// The TV app's Home with a Downloads row of a card in each state, in tv_harness.js's fake TV, and
// what each card shows. Usage: node --expose-internals tv_downloads_row_harness.js
'use strict';
const { tv, ready } = require('./tv_harness');

const card = (n, state) => ({ ref: 'movie-' + n, rating_key: null, title: 'Title ' + n, year: 2024, kind: 'movie', poster: null, progress: null, state });

(async () => {
  const t = tv({ kept: 'tok', app: { script: "TV.screen.add('title', { draw: function () {} });" } });
  t.answers.poll = () => ready({ play: null });
  t.answers['app/home'] = {
    hero: card(1, 'downloading'),
    rows: [{ id: 'downloads', title: 'Downloads', items: [card(1, 'downloading'), card(2, 'importing'), card(3, 'queued'), card(4, null)], after: null }],
  };
  t.run();
  await t.step(50);
  const cards = t.appDoc.querySelectorAll('.tvr-trk')[0].children;
  process.stdout.write(JSON.stringify({
    said: cards.map((c) => { const st = c.querySelector('.tvc-st'); return st ? st.textContent : null; }),
    dimmed: cards.map((c) => c.classList.contains('tvc-dl')),
    errors: t.errors,
  }));
})().catch((e) => { console.error(e); process.exit(1); });
