// The TV app's person screen (static/js/tv/person.js) against a fake server's answer for one
// person. Usage: node --expose-internals tv_person_harness.js <held|shown|all|wraps|scrolled|crashed>
'use strict';
const { tv, ready } = require('./tv_harness');

const HOME = "TV.screen.add('home', { draw: function (el) { TV.api.get('app/home'); } });"
  + "TV.screen.add('title', { draw: function () {} });";

const credit = (n, more) => ({ ref: 'tmdb-movie-' + n, title: 'Film ' + n, year: 2000 + n, in_library: false, download_state: null, ...more });

async function person(answer, wraps, then) {
  const t = tv({ kept: 'tok', app: { script: HOME } });
  // A name's height as laid out: one line at 64 px, or at 84 px unless it wraps there.
  const make = t.appDoc.createElement;
  t.appDoc.createElement = (tag) => Object.defineProperty(make(tag), 'offsetHeight', {
    get() { return tag !== 'h1' || /\bis-long\b/.test(this.className) ? 72 : wraps ? 181 : 94; },
    configurable: true,
  });
  t.answers.poll = () => ready({ play: null });
  t.answers['app/home'] = { rows: [] };
  t.answers['app/person/7'] = Array.isArray(answer) ? answer
    : { ok: true, tmdb_configured: true, person: { name: 'Ana Lund', job: 'Acting' }, ...answer };
  t.run();
  await t.step(50);
  t.win.TV.screen.push('person', { id: 7, name: 'Ana Lund' });
  await t.step(400);
  const rows = {};
  t.appDoc.querySelectorAll('.tvt-sec').forEach((sec) => {
    rows[sec.querySelector('.tvt-h').textContent] = sec.querySelectorAll('.tvt-card .tvt-cap').map((c) => c.textContent);
  });
  const why = t.appDoc.querySelector('.tvt-fail p');
  if (why) return { why: why.textContent, errors: t.errors };
  const name = t.appDoc.querySelector('.tvt-name');
  const more = then ? then(t) : {};
  return { rows, kick: t.appDoc.querySelector('.tvt-kick').textContent, name: name.className, ...more, errors: t.errors };
}

const SCENARIOS = {
  // mediaman's own crash: a 500 that says nothing.
  crashed: () => person([500, {}]),
  // A title Plex has, one downloaded and not yet in Plex, one part held, and ones nobody has.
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
  // The first row ends a little under the screen, so the page moves up to fit it; the second is far down.
  scrolled: () => person({ total: 3, items: [credit(1, { download_state: 'in_library' }), credit(2, { download_state: 'in_library' }), credit(3)] }, false, (t) => {
    const at = (sec, top) => Object.defineProperties(sec, { offsetTop: { value: top, configurable: true }, offsetHeight: { value: 549, configurable: true } });
    const secs = t.appDoc.querySelectorAll('.tvt-sec');
    at(secs[0], 500);
    at(secs[1], 1000);
    const page = t.appDoc.querySelector('.tvt-page');
    const on = (sec) => {
      const cards = sec.querySelectorAll('.tvt-card');
      t.win.TV.focus.to(cards[cards.length - 1]);
      return { moved: page.style.transform, deep: page.classList.contains('is-deep') };
    };
    return { first: on(secs[0]), second: on(secs[1]), back: on(secs[0]) };
  }),
  // A short name of wide letters, which wraps at the big size.
  wraps: () => person({ person: { name: '架空花子 ・ 見本まどか ・ 例示すず', job: 'Acting' }, total: 0, items: [] }, true),
};

SCENARIOS[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)),
  (e) => { console.error(e); process.exit(1); });
