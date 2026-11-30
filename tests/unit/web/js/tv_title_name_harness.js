// The size a title's name is drawn at (static/js/tv/title.js), in tv_harness.js's fake TV.
// Usage: node --expose-internals tv_title_name_harness.js <name>
'use strict';
const { tv, ready, SCREENS } = require('./tv_harness');

(async () => {
  const t = tv({ kept: 'tok', app: { script: SCREENS } });
  t.answers.poll = () => ready({ play: null });
  t.answers['app/home'] = { rows: [] };
  t.answers['app/title/movie-101'] = {
    ok: true, ref: 'movie-101', kind: 'movie', in_library: true, library_ref: 'movie-101', title: process.argv[2], year: 2024,
    ratings: {}, play: null, leaving: null, leaving_seasons: [], seasons: [], more_seasons: [], episodes: [], cast: [],
  };
  t.run();
  await t.step(50);
  t.win.TV.screen.push('title', { ref: 'movie-101' });
  await t.step(400);
  const name = t.appDoc.querySelector('.tvt-name');
  return { name: name.textContent, className: name.className };
})().then((out) => process.stdout.write(JSON.stringify(out)), (e) => { console.error(e); process.exit(1); });
