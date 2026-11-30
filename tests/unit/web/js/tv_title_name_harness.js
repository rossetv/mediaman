// The size a title's name is drawn at (static/js/tv/title.js), in tv_harness.js's fake TV.
// Usage: node --expose-internals tv_title_name_harness.js <name> [wraps]: with `wraps`, the name
// lays out on two lines at the big size, as wide letters do. With `waiting` the name is read before
// the title's data arrives, from the name the page was opened with.
'use strict';
const { tv, ready, SCREENS } = require('./tv_harness');

(async () => {
  const t = tv({ kept: 'tok', app: { script: SCREENS } });
  t.answers.poll = () => ready({ play: null });
  // A name's height as laid out: one line at 64 px, or at 84 px unless it wraps there.
  const make = t.appDoc.createElement;
  t.appDoc.createElement = (tag) => Object.defineProperty(make(tag), 'offsetHeight', {
    get() { return tag !== 'h1' || /\bis-long\b/.test(this.className) ? 72 : modes.includes('wraps') ? 181 : 94; },
  });
  t.answers['app/home'] = { rows: [] };
  const modes = process.argv.slice(3);
  const waiting = modes.includes('waiting');
  const failing = modes.includes('failing');
  const kind = (modes.find((m) => m.startsWith('kind=')) || '').slice(5);
  const data = {
    ok: true, ref: 'movie-101', kind: 'movie', in_library: true, library_ref: 'movie-101', title: process.argv[2], year: 2024,
    ratings: {}, play: null, leaving: null, leaving_seasons: [], seasons: [], more_seasons: [], episodes: [], cast: [],
  };
  t.answers['app/title/movie-101'] = failing ? [404, { ok: false }] : waiting ? [200, data, undefined, 5000] : data;
  t.run();
  await t.step(50);
  t.win.TV.screen.push('title', { ref: 'movie-101', title: process.argv[2], kind: kind || undefined });
  await t.step(waiting ? 100 : 400);
  const name = t.appDoc.querySelector('.tvt-name');
  const kick = t.appDoc.querySelector('.tvt-kick');
  const before = kick ? kick.nextSibling === name : false;
  return { name: name.textContent, className: name.className, kick: kick ? kick.textContent : null, kickBeforeName: before,
    head: t.appDoc.querySelector('.tvt-head').className };
})().then((out) => process.stdout.write(JSON.stringify(out)), (e) => { console.error(e); process.exit(1); });
