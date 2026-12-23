// Runs the real title/more.js, watch/another-copy.js and watch/languages.js against the fake DOM,
// with a scripted server, a clock stepped by hand and a stand-in for the page's sheet.
// Usage: node title_more_harness.js <scenario>; prints the scenario's observations as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, click, settle } = require('../js/fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

/* *gets*: what each ask of the swap's state answers, in turn (the last for ever). */
function page({ gets, noTracks = false, posted = { step: 'looking', tried: true } }) {
  const doc = makeDocument();
  doc.hidden = false;
  const opener = doc.body.appendChild(doc.createElement('button'));
  const pane = doc.body.appendChild(doc.createElement('div'));
  const timers = [];
  const log = [];
  let clock = 1000000;
  let state = 0;
  let subtitles = [];
  let host = null;
  let given = null;
  let made = 0;
  let closed = 0;
  doc.dispatchEvent = () => {};
  const ctx = {
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    document: doc, Promise, Array, Object, String, Math, Date: { now: () => clock }, performance: { now: () => clock }, encodeURIComponent,
    setTimeout: (fn) => timers.push(fn), clearTimeout: (id) => { timers[id - 1] = null; },
    addEventListener() {},
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  ctx.MM.api = {
    poll: (ask) => () => ask(),
    get(url) {
      if (noTracks && url.includes('/tracks/')) return Promise.reject({ status: 404 });
      if (url.includes('/tracks/')) return Promise.resolve({ audio_tracks: [{ language: 'en' }], subtitle_tracks: subtitles });
      log.push('asked');
      return Promise.resolve(gets[Math.min(state++, gets.length - 1)]);
    },
    post() { log.push('sent'); return Promise.resolve(posted); },
    messageOf: (err, fallback) => fallback,
  };
  ctx.MM.tracks = {
    fadeEnds() {}, nameIn: (c) => c, langWords: () => 'English',
    create: (opts) => {
      host = opts;
      made += 1;
      return { set: (state) => { given = state; }, close() { closed += 1; }, openLanguages: (by) => log.push(by === opener ? 'chooser by the opener' : 'chooser'), isOpen: () => true };
    },
  };
  let stack = [];
  const render = () => { if (!stack.length) return; pane.textContent = ''; stack[stack.length - 1].draw(pane); };
  const close = () => {
    const gone = stack;
    stack = [];
    log.push('sheet closed');
    gone.forEach((v) => v.closed && v.closed());
  };
  ctx.MM.title = {
    sheet: {
      show: (v) => { stack = [v]; render(); ctx.MM.dom.placed(pane); },
      push: (v) => { stack.push(v); render(); ctx.MM.dom.placed(pane); },
      render,
      close,
      deep() {},
    },
  };
  ['watch/another-copy.js', 'watch/languages.js', 'title/more.js']
    .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  const rows = () => pane.querySelectorAll('.play-on__row');
  // A key's press, which acts at once, and a finger's.
  const press = (b) => click(doc, b, { detail: 0 });
  const tap = (b) => click(doc, b, { detail: 1 });
  return {
    log, press, tap, rows, pane,
    openOne: async (key) => { ctx.MM.title.more.langs({ key, title: 'Quarry', episode: null }, opener); await settle(); },
    kept: () => made - closed,
    given: () => given,
    openSeason: async () => { ctx.MM.title.more.open({ key: '42', title: 'Harbour Lights', episode: { number: 1, title: '' }, season: { name: 'Season 3', keys: ['42', '43'] } }, opener); await settle(); },
    open: async () => { ctx.MM.title.more.open({ key: '42', title: 'Quarry', episode: null }, opener); await settle(); },
    wait: () => { clock += 1000; },
    shut: close,
    line: () => ctx.MM.title.more.line({ key: '42', title: 'Quarry', episode: null }),
    added: async () => { subtitles = [{ language: 'en' }]; host.changed(); await settle(); },
    tick: async () => { const fn = timers.find(Boolean); if (fn) { timers[timers.indexOf(fn)] = null; fn(); } await settle(); },
    subs: () => rows().map((r) => r.querySelector('small').textContent),
    button: () => pane.querySelector('.lp-wide'),
    words: () => pane.textContent,
    steps: () => pane.querySelectorAll('.copy-step').map((li) => li.textContent),
  };
}

const at = (step, more) => ({ step, reason: null, tried: !!step, ...more });

const scenarios = {
  /* One press on the row gets another copy; the sheet shut, it is not asked after any more. */
  async poor() {
    const p = page({ gets: [at(null), at('downloading')] });
    await p.open();
    const subs = p.subs();
    p.press(p.rows()[1]);
    await settle();
    const said = p.words();
    p.press(p.rows()[1] || p.pane);
    const sent = p.log.filter((x) => x === 'sent').length;
    p.shut();
    const before = p.log.filter((x) => x === 'asked').length;
    await p.tick();
    await p.tick();
    return { subs, said, sent, askedAfterShut: p.log.filter((x) => x === 'asked').length - before };
  },

  /* The swap ends while the sheet is open, and the copy it brought is pressed as no good either. */
  async done() {
    const p = page({ gets: [at(null), at('looking'), at('done', { reason: 'The new copy is in.' })] });
    await p.open();
    p.press(p.rows()[1]);
    await settle();
    await p.tick();
    const said = p.words();
    const [play, other] = p.pane.querySelectorAll('.lp-wide');
    const out = { said, play: [play.textContent, play.getAttribute('href'), play.className], other: other.textContent };
    p.wait();
    p.press(other);
    await settle();
    return { ...out, sent: p.log.filter((x) => x === 'sent').length, then: p.words() };
  },

  /* An earlier swap that is over, however it ended, is no answer to a new press. */
  async again() {
    const said = {};
    for (const step of ['done', 'waiting', 'limit']) {
      const p = page({ gets: [at(step, { spent: step === 'limit' })] });
      await p.open();
      p.press(p.rows()[1]);
      await settle();
      said[step] = [p.words(), p.log.filter((x) => x === 'sent').length];
    }
    return said;
  },

  /* What the press itself was answered, where there is nothing to get. */
  async none() {
    const p = page({ gets: [at(null)], posted: at('limit', { reason: 'It was replaced twice.' }) });
    await p.open();
    p.press(p.rows()[1]);
    await settle();
    return { said: p.words(), pressable: !!p.button() };
  },

  /* A season's: its languages alone, and the chooser told of every episode. */
  async season() {
    const p = page({ gets: [at(null)] });
    await p.openSeason();
    const lost = page({ gets: [at(null)], noTracks: true });
    await lost.openSeason();
    const rows = p.rows().map((r) => r.querySelector('b').textContent);
    p.press(p.rows()[0]);
    await settle();
    return { rows, lost: lost.subs(), asked: p.log.filter((x) => x === 'asked').length, log: p.log, given: p.given().wholeSeason };
  },

  /* A person who looks at many titles, then at the first again. */
  async many() {
    const p = page({ gets: [at(null)] });
    for (let n = 1; n <= 70; n++) await p.openOne(String(n));
    return { kept: p.kept() };
  },

  async languages() {
    const p = page({ gets: [at(null)] });
    const line = p.line();
    await p.open();
    p.press(p.rows()[0]);
    await settle();
    const log = p.log.filter((x) => x !== 'asked');
    const before = line.textContent;
    await p.added();
    return { log, before, after: line.textContent };
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)));
