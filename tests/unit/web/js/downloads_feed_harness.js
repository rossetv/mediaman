// Runs downloading.js and watch/downloading.js against the fake DOM, with a clock that is
// stepped and a reader that records every answer, and prints every scenario's outcome as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const SOURCES = ['core/dom.js', 'core/api.js', 'downloading.js', 'downloads/say.js', 'watch/core.js', 'watch/downloading.js'].map((name) =>
  new vm.Script(fs.readFileSync(path.join(JS, name), 'utf8'), { filename: name }));

const item = (title, over) => ({
  key: 'radarr:' + title, title, kind: 'movie', state: 'downloading', percent: 40, minutes_left: 14, line: '', held: false,
  ready_seconds: null, mine: true, ref: 'tmdb-movie-' + title.length, href: '/watch#title=tmdb-movie-' + title.length,
  poster_url: '/api/poster/1', art_url: '', ...over,
});
const ready = (title) => item(title, { state: 'ready', percent: 100, minutes_left: null, ready_seconds: 60 });
const answer = (items, outage = '') => {
  const of = (...states) => items.filter((i) => states.includes(i.state)).length;
  const active = of('downloading', 'almost_ready');
  return { ok: true, outage, items, summary: { total: items.length, active, ready: of('ready'), waiting: items.length - active - of('ready'), percent: 0 } };
};

/* *answers*: what the server gives, the last one for good; a number is an error's status, 'never' no answer.
   A reader subscribes at once unless *opts.quiet*. */
function load(answers, opts = {}) {
  const doc = makeDocument();
  doc.hidden = false;
  doc.body.appendChild(build(doc, ['div', { id: 'watch-page' },
    ...(opts.drawn ? [['script', { id: 'watch-page-data' }, JSON.stringify({ downloading: opts.drawn })]] : [])]));
  const p = { doc, asks: 0, aborted: 0, answers: answers.slice(), time: 1000000, got: [] };
  let timers = [];
  let ids = 0;
  const clock = {
    set(fn, ms) { timers.push({ id: ++ids, fn, at: p.time + (ms || 0) }); return ids; },
    clear(id) { timers = timers.filter((t) => t.id !== id); },
  };
  p.step = async (ms) => {
    const until = p.time + ms;
    await settle();
    for (;;) {
      const next = timers.filter((t) => t.at <= until).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!next) break;
      p.time = next.at;
      clock.clear(next.id);
      next.fn();
      await settle();
    }
    p.time = until;
  };
  const ctx = {
    document: doc, console, JSON, Array, Object, String, Number, Math, Promise, WeakMap, WeakSet, Set, Map, Error, parseFloat, AbortController,
    Date: { now: () => p.time },
    setTimeout: clock.set, clearTimeout: clock.clear,
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    matchMedia: () => ({ matches: true }),
    addEventListener() {}, requestAnimationFrame: (fn) => clock.set(fn, 16),
    location: { pathname: '/settings', href: 'start' },
    fetch: (url, o) => {
      p.asks += 1;
      const a = p.answers.length > 1 ? p.answers.shift() : p.answers[0];
      if (typeof a === 'number') return Promise.resolve({ ok: false, status: a, json: () => Promise.resolve({}) });
      if (a === 'never') return new Promise((_ok, no) => o.signal.addEventListener('abort', () => { p.aborted += 1; no(new Error('aborted')); }));
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(a) });
    },
    MM: {},
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  require('./fake_reach')(ctx);
  SOURCES.forEach((s) => s.runInContext(ctx));
  p.MM = ctx.MM;
  p.watch = ctx.MMWatch;
  p.tell = (name) => (doc.listeners[name] || []).forEach((fn) => fn({ type: name }));
  p.hide = (on) => { doc.hidden = on; p.tell('visibilitychange'); };
  if (!opts.quiet) p.MM.downloading.subscribe((s) => p.got.push(s));
  p.titles = () => { const s = p.got[p.got.length - 1]; return s ? s.items.map((i) => i.title) : null; };
  p.lost = () => { const s = p.got[p.got.length - 1]; return s ? [s.lost, s.signedOut === true] : null; };
  return p;
}

const scenarios = {
  async lines() {
    const p = load([answer([])], { quiet: true });
    const why = 'Single episode file contains all episodes in seasons';
    // An item of the strip, and the row Downloads has of its title.
    const of = (title, over, listed) => item(title, { ...over, listed: listed && { kind: 'film', group: 'way', can: [], ...listed } });
    const sought = { group: 'looking', state: 'searching', looking: false, sought: true };
    const all = [
      of('Down', {}, { state: 'downloading', percent: 71, minutes: 6 }),
      of('Unknown', {}, { state: 'downloading', percent: 40, minutes: null }),
      of('Almost', { state: 'almost_ready' }, { state: 'almost_ready' }),
      of('All', { percent: 100 }, { state: 'downloading', percent: 100 }),
      of('Waits', { state: 'almost_ready', line: 'Waiting to import' }, { state: 'almost_ready' }),
      of('Queued', { state: 'queued' }, { state: 'queued' }),
      of('Paused', { state: 'queued' }, { state: 'paused' }),
      of('Room', { state: 'searching' }, { state: 'waiting_for_space' }),
      of('Looking', { state: 'searching' }, { state: 'searching', looking: true }),
      of('Wanted', { state: 'stuck', looking: false, line: 'last tried 15h ago' }, { ...sought, told: 'none_found' }),
      of('Turn', { state: 'searching', looking: false }, { ...sought, group: 'way', told: 'turn', sought: false }),
      of('Failed', { state: 'searching', looking: false }, { ...sought, told: 'failed' }),
      of('GivenUp', { state: 'stuck', looking: false }, { ...sought, state: 'given_up' }),
      ready('Ready'),
      item('Part', { state: 'ready', line: 'Some episodes ready' }),
      of('Told', { state: 'needs_attention' }, { group: 'needs', state: 'needs_attention', stuck: 'other', why }),
      of('Viewer', { state: 'needs_attention' }, { state: 'needs_attention', stuck: 'admin' }),
      of('NoRow', { state: 'stuck', looking: false }, null),
    ];
    const lines = {};
    all.forEach((i) => { lines[i.title] = p.watch.downloading.line(i); });
    return lines;
  },
  async links() {
    const p = load([answer([])], { quiet: true });
    const d = p.watch.downloading;
    const of = (over) => { const i = item('X', over); return { ref: d.ref(i), href: d.href(i) }; };
    return {
      own: of({}),
      library: of({ ref: 'movie-12', href: '/watch#title=movie-12' }),
      noRef: of({ ref: 'tmdb-person-1' }),
      elsewhere: of({ href: 'https://elsewhere.example/watch' }),
      picture: [d.picture('/api/poster/1'), d.picture('https://elsewhere.example/p.jpg')],
    };
  },
  async signedOut() {
    const p = load([answer([item('A')]), 401]);
    await p.step(600000);
    const first = { asks: p.asks, lost: p.lost(), titles: p.titles() };
    p.hide(true);
    p.hide(false);
    await p.step(600000);
    first.shownAgain = p.asks;
    p.answers = [answer([item('A')])];
    p.hide(true);
    p.hide(false);
    await p.step(10);
    first.signedIn = p.lost();
    return first;
  },
  async refused() {
    const p = load([answer([item('A')]), 403]);
    await p.step(600000);
    return { asks: p.asks, lost: p.lost() };
  },
  async outage() {
    const p = load([answer([item('B')], "Can't reach Radarr"), answer([item('B')])]);
    await p.step(10);
    const first = p.got[p.got.length - 1].outage;
    await p.step(30000);
    return { first, after: p.got[p.got.length - 1].outage };
  },
  async failed() {
    const p = load([answer([item('A')]), 500, 500, answer([item('A')])]);
    await p.step(5010);
    const once = { titles: p.titles(), lost: p.lost() };
    await p.step(10000);
    const twice = { titles: p.titles(), lost: p.lost() };
    await p.step(20000);
    return { once, twice, after: p.lost() };
  },
  async failedFirst() {
    const p = load([503, answer([item('A')])]);
    await p.step(10);
    const first = p.got.length;
    await p.step(10000);
    return { first, titles: p.titles() };
  },
  async pace() {
    const asksIn = async (a, ms) => { const p = load([a]); await p.step(10); const n = p.asks; await p.step(ms); return p.asks - n; };
    return {
      busy: await asksIn(answer([item('A')]), 30000), idle: await asksIn(answer([]), 60000),
      stuck: await asksIn(answer([item('A', { state: 'stuck' })]), 60000), refused: await asksIn(401, 300000),
      failing: await asksIn(500, 600000), ready: await asksIn(answer([ready('B')]), 60000),
      // One of the person's own that the titles and their count leave out.
      own: await asksIn({ ...answer([]), own: [{ key: 'movie-1', state: 'downloading' }] }, 30000),
    };
  },
  async hidden() {
    const p = load([answer([item('A')])]);
    await p.step(10);
    p.hide(true);
    const before = p.asks;
    await p.step(600000);
    const during = p.asks - before;
    p.hide(false);
    await p.step(10);
    return { during, back: p.asks - before };
  },
  async hiddenWhileAsking() {
    const p = load(['never', answer([item('A')])]);
    await p.step(10);
    p.hide(true);
    p.hide(false);
    await p.step(10);
    return { aborted: p.aborted, titles: p.titles() };
  },
  async hung() {
    const p = load(['never', answer([item('A')])]);
    await p.step(61000);
    const given = p.aborted;
    await p.step(10000);
    return { given, titles: p.titles() };
  },
  async justAsked() {
    const p = load([answer([])]);
    await p.step(10);
    const before = p.asks;
    p.tell('mm:title-changed');
    await p.step(1000);
    const soon = p.asks - before;
    await p.step(20000);
    return { soon, then: p.asks - before };
  },
  async drawn() {
    const p = load([answer([item('Later')])], { drawn: answer([item('A')]) });
    const now = { titles: p.titles(), asks: p.asks };
    await p.step(5000);
    return { now, titles: p.titles() };
  },
  async drawnIdle() {
    const p = load([answer([item('New')])], { drawn: answer([]) });
    const asks = p.asks;
    await p.step(1500);
    return { asks, titles: p.titles() };
  },
  async heldIdle() {
    const p = load([{ ...answer([]), age_ms: 2500 }, answer([item('New')])], { drawn: answer([]) });
    await p.step(3000);
    const fresh = load([answer([])], { drawn: answer([]) });
    await fresh.step(20000);
    const down = load([{ ...answer([], "Can't check downloads"), age_ms: 60000 }], { drawn: answer([]) });
    await down.step(20000);
    return { titles: p.titles(), asks: fresh.asks, down: down.asks };
  },
  async readers() {
    const p = load([answer([item('A')]), answer([item('A'), item('B')])]);
    await p.step(10);
    const got = [];
    const stop = p.MM.downloading.subscribe((s) => got.push(s.summary.total));
    let told = 0;
    p.MM.downloading.subscribe(() => { told += 1; if (told > 1) throw new Error('a reader of its own'); });
    const after = [];
    p.MM.downloading.subscribe((s) => after.push(s.summary.total));
    await p.step(5000);
    stop();
    await p.step(5000);
    return { got, after, asks: p.asks, last: p.MM.downloading.last().summary.total };
  },
};

(async () => {
  const out = {};
  for (const name of Object.keys(scenarios)) {
    const quiet = console.error;
    console.error = () => {};
    try { out[name] = await scenarios[name](); } finally { console.error = quiet; }
  }
  process.stdout.write(JSON.stringify(out));
})().catch((err) => { process.stderr.write(String(err && err.stack || err)); process.exit(1); });
