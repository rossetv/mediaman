// The TV app's person screen (static/js/tv/person.js) against a fake server's answer for one
// person. Usage: node --expose-internals tv_person_harness.js <held|shown|all>
'use strict';
const { tv, ready } = require('./tv_harness');

const HOME = "TV.screen.add('home', { draw: function (el) { TV.api.get('app/home'); } });"
  + "TV.screen.add('title', { draw: function () {} });";

const credit = (n, more) => ({ ref: 'tmdb-movie-' + n, title: 'Film ' + n, year: 2000 + n, in_library: false, download_state: null, ...more });

async function person(answer) {
  const t = tv({ kept: 'tok', app: { script: HOME } });
  t.answers.poll = () => ready({ play: null });
  t.answers['app/home'] = { rows: [] };
  t.answers['app/person/7'] = { ok: true, tmdb_configured: true, person: { name: 'Ana Lund', job: 'Acting' }, ...answer };
  t.run();
  await t.step(50);
  t.win.TV.screen.push('person', { id: 7, name: 'Ana Lund' });
  await t.step(400);
  const rows = {};
  t.appDoc.querySelectorAll('.tvt-sec').forEach((sec) => {
    rows[sec.querySelector('.tvt-h').textContent] = sec.querySelectorAll('.tvt-card .tvt-cap').map((c) => c.textContent);
  });
  return { rows, kick: t.appDoc.querySelector('.tvt-kick').textContent, errors: t.errors };
}

const SCENARIOS = {
  // A title Plex has, one Radarr or Sonarr holds, one part held, and ones nobody has.
  held: () => person({
    total: 5,
    items: [
      credit(1),
      credit(2, { download_state: 'in_library' }),
      credit(3, { in_library: true, library_ref: 'movie-3' }),
      credit(4, { download_state: 'partial' }),
      credit(5, { download_state: 'downloading' }),
    ],
  }),
  // As many credits as the server sends of a longer list, and the whole of a short one.
  shown: () => person({ total: 143, items: Array.from({ length: 60 }, (_, i) => credit(i + 1)) }),
  all: () => person({ total: 3, items: [credit(1), credit(2), credit(3)] }),
};

SCENARIOS[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)),
  (e) => { console.error(e); process.exit(1); });
