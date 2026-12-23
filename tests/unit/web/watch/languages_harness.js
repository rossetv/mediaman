// Runs the real watch/languages.js against the fake DOM with a scripted server: what the chooser's
// language views show as the server answers or fails. Usage: node languages_harness.js <scenario>;
// prints the scenario's observations as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, click, settle } = require('../js/fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

/* *gets*: what each ask of GET /api/watch/languages/<key> answers, in turn (the last for ever);
   'down' is no answer. */
function page(gets) {
  const doc = makeDocument();
  const host = doc.body.appendChild(doc.createElement('div'));
  const ctx = {
    document: doc, performance, Promise, Array, Object, String, Math, encodeURIComponent,
    setTimeout: () => 0, clearTimeout: () => {}, requestAnimationFrame: () => 0,
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  let asked = 0;
  ctx.MM.api = {
    get() {
      const one = gets[Math.min(asked++, gets.length - 1)];
      if (one && one.refused) return Promise.reject(Object.assign(new Error('refused'), one.refused));
      return one === 'down' ? Promise.reject(Object.assign(new Error('down'), { status: 0 })) : Promise.resolve(one);
    },
  };
  ctx.MM.tracks = { fadeEnds() {}, langWords: (c) => c, nameIn: (c) => c };
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/languages.js'), 'utf8'), ctx);
  const views = [];
  const langs = ctx.MM.languages.create({
    key: '42',
    state: () => ({ audio_tracks: [], subtitle_tracks: [] }),
    push: (v) => { views.push(v); host.textContent = ''; host.appendChild(v.el); },
    settle: (fn) => fn(), fit() {}, isOpen: () => true, busy: () => false, back() {}, home() {}, close() {},
  });
  return { doc, host, langs, views };
}

// A key's press, which acts at once, and a finger's.
const press = (b) => click(b.ownerDocument, b, { detail: 0 });
const tap = (b) => click(b.ownerDocument, b, { detail: 1 });

/* What the language list shows: the skeleton, the failure with its buttons, or the languages. */
function listShows(p) {
  return { ...listOnly(p), at: p.doc.activeElement.className, says: p.host.querySelector('.lp-input').placeholder };
}

function listOnly(p) {
  const list = p.host.querySelector('.lp-list');
  if (list.querySelector('.lp-skel-row')) return { shows: 'loading' };
  const box = list.querySelector('.lp-empty');
  if (box) {
    const acts = box.querySelectorAll('.lp-act');
    return { shows: 'failed', buttons: acts.map((b) => b.textContent), focused: acts.includes(p.doc.activeElement) };
  }
  return { shows: 'languages', codes: list.querySelectorAll('.lp-opt').map((o) => o.getAttribute('data-code')) };
}

const LANGS = { languages: [{ code: 'fr', name: 'French', native: 'Français' }], copies: [] };

/* The chooser's views over a title's page, which pushes and pops them as tracks.js does, with a
   scripted server and a clock stepped by hand. *answers* gives the server's for each path it asks. */
const HOUSE = {
  languages: [['en', 'English'], ['es', 'Spanish'], ['pt', 'Portuguese'], ['pl', 'Polish'], ['fr', 'French'], ['de', 'German']]
    .map(([code, name]) => ({ code, name, native: name })),
  household_audio: ['en', 'pt', 'de'], household_subtitles: ['es'], recent: ['pl'], subtitle_default: null,
  have: { languages: ['en', 'fr'] }, copies: [], season: null,
};

function titlePage({ info = HOUSE, found = {}, asked = {}, season = null } = {}) {
  const doc = makeDocument();
  const host = doc.body.appendChild(doc.createElement('div'));
  let clock = 1000000;
  const told = [];
  doc.dispatchEvent = (e) => told.push(e.type);
  const ctx = {
    document: doc, Promise, Array, Object, String, Math, Date: { now: () => clock }, performance: { now: () => clock }, encodeURIComponent,
    setTimeout: () => 0, clearTimeout: () => {}, requestAnimationFrame: () => 0,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  const sent = [];
  const searched = [];
  const posted = [];
  const answer = (from, url) => {
    const one = Object.keys(from).find((part) => url.includes(part));
    const said = one ? from[one] : null;
    return typeof said === 'function' ? said() : said;
  };
  ctx.MM.api = {
    get(url) {
      searched.push(url);
      const said = answer(found, url) || info;
      return said instanceof Error ? Promise.reject(said) : Promise.resolve(said);
    },
    post(url, body) { sent.push([url.split('/').pop(), { ...body }]); posted.push(url); return Promise.resolve(answer(asked, url)); },
    messageOf: (err, fallback) => fallback,
  };
  ctx.MM.tracks = { fadeEnds() {}, langWords: (c) => c, nameIn: (c) => c };
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/languages.js'), 'utf8'), ctx);
  const stack = [];
  let changed = 0;
  const show = () => { host.textContent = ''; host.appendChild(stack[stack.length - 1].el); ctx.MM.dom.placed(host); };
  const langs = ctx.MM.languages.create({
    key: '42',
    state: () => ({ series: !!season, wholeSeason: season, audio_tracks: [{ language: 'en' }, { language: 'fr' }], subtitle_tracks: [{ language: 'en', id: '1' }] }),
    push: (v) => { stack.push(v); show(); },
    back: () => { stack.pop(); const v = stack[stack.length - 1]; stack[stack.length - 1] = v.remake ? v.remake() : v; show(); },
    settle: (fn) => fn(), fit() {}, isOpen: () => true, busy: () => false, home() {}, close() {},
    changed: () => { changed++; },
  });
  const p = {
    host, sent, searched, posted, told,
    changes: () => changed,
    wait: () => { clock += 1000; },
    open: async () => { stack.push(langs.pageView()); show(); await settle(); },
    button: (code, part) => host.querySelector(`.lp-row[data-lang="${code}"] .lp-got[data-part="${part}"]`),
    rows: () => host.querySelectorAll('.lp-row').map((r) => [
      r.getAttribute('data-lang'), ...r.querySelectorAll('.lp-got').map((b) => b.getAttribute('data-is')),
    ]),
    said: (code) => host.querySelector(`.lp-row[data-lang="${code}"] .lp-row-words`).textContent,
    text: (sel) => host.querySelectorAll(sel).map((n) => n.textContent),
  };
  return p;
}

const COPIES = [
  { languages: ['pl', 'en'], quality: 'HD 1080p', size_bytes: 4e9, age_days: 3, season_pack: false, loses: ['fr'] },
  { languages: ['pl'], quality: '4K', size_bytes: 2e10, age_days: 40, season_pack: false, loses: ['en', 'fr'] },
];

const scenarios = {
  /* Over a title's page: the rows, and another language found by its first letters. */
  async pageRows() {
    const p = titlePage();
    await p.open();
    const rows = p.rows();
    const rest = p.text('.lp-other .lp-row-say');
    press(p.host.querySelector('.lp-other'));
    const input = p.host.querySelector('.lp-input');
    input.value = 'ger';
    input.listeners.input.forEach((fn) => fn({}));
    return { rows, rest, found: p.rows() };
  },

  /* The best copy offered alone, then a press for it: too soon, then twice. */
  async pageAudio(pick) {
    const p = titlePage({ found: { '/audio?': { found: COPIES } }, asked: { '/audio': { copies: [{ id: 7, language: 'pl', status: 'waiting' }] } } });
    await p.open();
    press(p.button('pl', 'audio'));
    await settle();
    const before = {
      offered: p.text('.lp-offer-top'), says: p.text('.lp-note'), others: p.text('.lp-show'),
      listed: p.host.querySelectorAll('.lp-opt').length,
    };
    const yes = () => p.host.querySelector('.lp-wide');
    tap(yes());
    const tooSoon = p.sent.length;
    if (pick) {
      press(p.host.querySelector('.lp-show'));
      press(p.host.querySelectorAll('.lp-opt')[1]);
      before.after = p.text('.lp-note');
    }
    p.wait();
    const button = yes();
    press(button);
    press(button);
    await settle();
    return { before, tooSoon, told: p.told, sent: p.sent, rows: p.rows(), said: p.said('pl') };
  },

  /* Subtitles added at the press, twice over, then another of those found. */
  /* Of two copies only the second waits for room: what the offer says of each, the list of both,
     and the language's row once the second is asked for. */
  async pageWaits() {
    const copies = [COPIES[0], { ...COPIES[1], waits: true, evicts: true }];
    const p = titlePage({ found: { '/audio?': { found: copies } }, asked: { '/audio': { copies: [{ id: 7, language: 'pl', status: 'waiting_for_space' }] } } });
    await p.open();
    press(p.button('pl', 'audio'));
    await settle();
    const fits = p.text('.lp-note')[0];
    press(p.host.querySelector('.lp-show'));
    const listed = p.text('.lp-opt');
    const lines = p.text('.player-av-sub');
    press(p.host.querySelectorAll('.lp-opt')[1]);
    const waits = p.text('.lp-note')[0];
    p.wait();
    press(p.host.querySelector('.lp-wide'));
    await settle();
    return { fits, listed, lines, waits, said: p.said('pl') };
  },

  /* Of two copies on a title's page the second is only taken as a person picks it: what the offer
     says of each, and the lines of the list of both. */
  async pageTakenOnlyByAPerson() {
    const why = 'the downloads by ELSE so far were, or may be, of Another Show (2010)';
    const p = titlePage({ found: { '/audio?': { found: [COPIES[0], { ...COPIES[1], why }] } } });
    await p.open();
    press(p.button('pl', 'audio'));
    await settle();
    const first = p.text('.lp-note')[0];
    press(p.host.querySelector('.lp-show'));
    const lines = p.text('.player-av-sub');
    press(p.host.querySelectorAll('.lp-opt')[1]);
    return { first, lines, second: p.text('.lp-note')[0] };
  },

  async pageSubtitles() {
    const found = [{ file: 'a.srt', provider: 'Example Subs' }, { file: 'b.srt', provider: 'Example Subs' }];
    const p = titlePage({ found: { '/subtitles?': { found } }, asked: { '/subtitles': { subtitle: '99' } } });
    await p.open();
    const button = p.button('pl', 'subs');
    press(button);
    press(button);
    await settle();
    const added = { said: p.said('pl'), row: p.rows().find((r) => r[0] === 'pl'), changes: p.changes(), sent: p.sent.slice() };
    press(p.host.querySelectorAll('.lp-link').find((b) => !b.hidden));
    p.wait();
    press(p.host.querySelectorAll('.lp-opt')[1]);
    await settle();
    return { added, sent: p.sent, searches: p.searched.filter((u) => u.includes('/subtitles?')).length };
  },

  /* Of a season: one episode has them, one is given them, one has none to give; then a refusal half way,
     from which the next press goes on. */
  async pageSeason() {
    const season = { name: 'Season 3', keys: ['41', '42', '43', '44'] };
    const ep = (key, audio, subtitles) => ({ key, audio, subtitles });
    const info = { ...HOUSE, household_audio: ['en', 'pl'], household_subtitles: ['fr'], season: 3, unread: 0,
      episodes: [ep('41', ['en', 'fr'], ['pl']), ep('42', ['en'], []), ep('43', ['en', 'fr'], []), ep('44', ['en', 'de'], [])] };
    const pack = { ...COPIES[0], season_pack: true, loses: ['en', 'fr'], loses_in: { en: 4, fr: 2 } };
    let full = false;
    const some = { found: [{ file: 'a.srt', provider: 'Example Subs' }] };
    const p = titlePage({
      season, info, asked: { '/subtitles': { subtitle: '99' } },
      found: {
        '/42/subtitles?': some, '/43/subtitles?': () => (full ? some : { found: [] }),
        '/44/subtitles?': () => (full ? some : Object.assign(new Error('many'), { status: 429 })), '/audio?': { found: [pack], files: 4, unread: 1 },
      },
    });
    await p.open();
    const note = p.text('.lp-note');
    const rows = p.rows();
    const partly = p.said('fr');
    const rest = p.text('.lp-other .lp-row-say');
    press(p.button('pl', 'subs'));
    await settle();
    const stopped = { said: p.said('pl'), is: p.button('pl', 'subs').getAttribute('data-is'), posted: p.posted.slice(), changes: p.changes() };
    full = true;
    press(p.button('pl', 'subs'));
    await settle();
    const over = { said: p.said('pl'), is: p.button('pl', 'subs').getAttribute('data-is'), posted: p.posted.slice(stopped.posted.length) };
    press(p.button('pl', 'audio'));
    await settle();
    return { note, rows, partly, rest, stopped, over, asked: p.searched[0], loses: p.text('.lp-note b'),
      audio: p.searched.filter((u) => u.includes('/audio?')), choice: p.host.querySelectorAll('[data-scope]').length };
  },

  /* Of a season part of which, or all, could not be read: what is said, and what a press adds. */
  async pageUnread() {
    const keys = ['41', '42', '43', '44'];
    const out = {};
    for (const read of [2, 0]) {
      const p = titlePage({
        season: { name: 'Season 3', keys },
        info: { ...HOUSE, household_audio: ['en'], household_subtitles: ['fr'], season: 3, unread: 4 - read,
          episodes: keys.slice(0, read).map((key) => ({ key, audio: ['en'], subtitles: ['fr'] })) },
        asked: { '/subtitles': { subtitle: '99' } },
        found: { '/44/subtitles?': { found: [{ file: 'a.srt' }], has: false }, '/subtitles?': { found: [{ file: 'a.srt' }], has: true },
          '/audio?': { found: [{ ...COPIES[0], loses: [], loses_in: {} }], files: read, unread: 4 - read } },
      });
      await p.open();
      const note = p.text('.lp-note')[0];
      const partly = p.said('fr');
      press(p.button('fr', 'subs'));
      await settle();
      const added = { posted: p.posted, said: p.said('fr') };
      press(p.button('fr', 'audio'));
      await settle();
      out[read] = { note, partly, added, loses: p.text('.lp-note b')[0] };
    }
    return out;
  },

  /* None found: nothing is added, and the press is there to try again. */
  async pageNoSubtitles() {
    const p = titlePage({ found: { '/subtitles?': { found: [] } } });
    await p.open();
    press(p.button('pl', 'subs'));
    await settle();
    return { said: p.said('pl'), row: p.rows().find((r) => r[0] === 'pl'), sent: p.sent };
  },

  /* The list fails, then fails again after each Try again, then loads. */
  async tryAgain() {
    const p = page(['down', 'down', 'down', LANGS]);
    press(p.langs.subtitleRows()[0]);
    await settle();
    const steps = [listShows(p)];
    for (let i = 0; i < 3; i++) {
      const again = p.host.querySelector('.lp-act');
      if (!again) break;
      press(again);
      steps.push(listShows(p));
      await settle();
      steps.push(listShows(p));
    }
    return steps;
  },

  /* A copy on its way says how long it has left. */
  async left() {
    const out = {};
    for (const minutes of [0, 45, 60, 340]) {
      const p = page([{ ...LANGS, copies: [{ id: 7, language: 'fr', status: 'downloading', progress: 40, minutes_left: minutes }] }]);
      p.langs.opened();
      await settle();
      out[minutes] = p.langs.audioRows()[0].querySelector('.lp-left').textContent;
    }
    return out;
  },

  /* A copy that waits for room, in the player's menu: with nothing going, then with titles going. */
  async waiting() {
    const said = [];
    for (const status of ['waiting_for_space', 'making_room']) {
      const p = page([{ ...LANGS, copies: [{ id: 7, language: 'fr', status, progress: null }] }]);
      p.langs.opened();
      await settle();
      said.push(p.langs.audioRows()[0].querySelector('.lp-state').textContent);
    }
    return said;
  },

  /* A stuck copy says who will not put it in place. */
  async stuck() {
    const p = page([{ ...LANGS, copies: [{ id: 7, language: 'fr', status: 'stuck', progress: 99 }] }]);
    p.langs.opened();
    await settle();
    return p.langs.audioRows()[0].querySelector('.lp-state').textContent;
  },

  /* Of two copies found only the second waits for room: what its card, and what the question before
     it is asked for, say. */
  async waitsForRoom() {
    const copy = (waits, evicts) => ({ languages: ['fr'], quality: '1080p', size_bytes: 1e9, age_days: 1, indexer: null, season_pack: false, loses: [], waits, evicts });
    const out = {};
    for (const evicts of [true, false]) {
      const p = page([{ ...LANGS, copies: [{ id: 7, language: 'fr', status: 'failed' }] },
        { have: { languages: ['en'] }, found: [copy(false, evicts), copy(true, evicts)] }]);
      p.langs.opened();
      await settle();
      press(p.langs.audioRows()[0]);
      await settle();
      const cards = p.host.querySelectorAll('.lp-ver');
      const said = cards.map((c) => c.textContent);
      press(cards[1]);
      await settle();
      out[evicts ? 'on' : 'off'] = { cards: said, facts: p.host.querySelector('.lp-facts').textContent };
    }
    return out;
  },

  /* Of two copies found the second is one mediaman does not take by itself: what each card says, and
     what the question before it is asked for says. */
  async takenOnlyByAPerson() {
    const why = 'the downloads by ELSE so far were, or may be, of Another Show (2010)';
    const copy = (told) => ({ languages: ['fr'], quality: '1080p', size_bytes: 1e9, age_days: 1, indexer: null, season_pack: false, loses: [], waits: false, evicts: false, why: told });
    const p = page([{ ...LANGS, copies: [{ id: 7, language: 'fr', status: 'failed' }] },
      { have: { languages: ['en'] }, found: [copy(null), copy(why)] }]);
    p.langs.opened();
    await settle();
    press(p.langs.audioRows()[0]);
    await settle();
    const cards = p.host.querySelectorAll('.lp-ver');
    const said = cards.map((c) => c.textContent);
    press(cards[1]);
    await settle();
    return { cards: said, facts: p.host.querySelector('.lp-facts').textContent };
  },

  /* A copy search that fails says so in the server's words, else that mediaman did not answer. */
  async searchFails() {
    const out = {};
    const told = { status: 409, error: 'not_ready', data: { error: 'not_ready', message: 'Not ready yet.' } };
    const silent = { status: 502, error: 'unreachable', data: { error: 'unreachable' } };
    for (const [name, refused] of [['silent', silent], ['told', told]]) {
      const p = page([{ ...LANGS, copies: [{ id: 7, language: 'fr', status: 'failed' }] }, { refused }]);
      p.langs.opened();
      await settle();
      press(p.langs.audioRows()[0]);
      await settle();
      const box = p.host.querySelector('.lp-empty');
      out[name] = [box.querySelector('.lp-empty-title').textContent, box.querySelector('.lp-empty-line').textContent];
    }
    return out;
  },
};

scenarios[process.argv[2]](process.argv[3]).then((out) => process.stdout.write(JSON.stringify(out)));
