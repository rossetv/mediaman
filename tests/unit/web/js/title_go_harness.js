// Runs the real title/now.js and title/go.js (with words.js, say.js and core/dom.js) over the
// fake DOM and a clock stepped by hand, and prints what one scenario saw.
// Usage: node title_go_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const TITLES = JSON.parse(fs.readFileSync(path.join(__dirname, 'title_fixtures.json'), 'utf8')).titles;
const START = Date.parse('2026-12-22T15:00:00+00:00');

const copy = (x) => JSON.parse(JSON.stringify(x));
const nowOf = (name, more) => Object.assign(copy(TITLES[name].now), more);

function world() {
  const document = makeDocument();
  const clock = { at: START, timers: [], next: 1 };
  const reads = [];
  const posts = [];
  const toasts = [];
  const window = {
    UIFeedback: { toast: (text, opts) => toasts.push({ text, undo: opts && opts.action && opts.action.onClick }), error: (text) => toasts.push({ text }) },
    performance,
    MMWatch: { core: { safePath: (p) => p, settingsUrl: '/settings#notifications', viewerRefusal: () => '', toast: (text) => toasts.push({ text }) } },
    MM: {
      api: {
        poll: (fn) => fn,
        messageOf: (err, words) => err.message || words,
        post: (url, body) => new Promise((resolve, reject) => posts.push({ url, body, resolve, reject })),
        get: (url, how) => new Promise((resolve, reject) => reads.push({ url, at: clock.at - START, signal: how && how.signal, resolve, reject })),
      },
    },
  };
  const context = vm.createContext({
    window,
    document,
    clock,
    setTimeout: (fn, ms) => { clock.timers.push({ id: clock.next, fn, due: clock.at + ms }); return clock.next++; },
    clearTimeout: (id) => { clock.timers = clock.timers.filter((t) => t.id !== id); },
    AbortController,
  });
  vm.runInContext('Date.now = function () { return clock.at; };', context);
  const lose = require('./fake_reach')(context);
  for (const file of ['core/dom.js', 'downloads/say.js', 'title/words.js', 'title/now.js', 'title/go.js']) {
    vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), context, { filename: file });
  }
  /* The delay of the one read waiting to be made, or null. */
  const next = () => (clock.timers.length ? clock.timers[0].due - clock.at : null);
  const step = async (ms) => {
    clock.at += ms;
    const due = clock.timers.filter((t) => t.due <= clock.at);
    clock.timers = clock.timers.filter((t) => t.due > clock.at);
    due.forEach((t) => t.fn());
    await settle();
  };
  const answer = async (now) => { reads[reads.length - 1].resolve(copy(now)); await settle(); };
  const fail = async (status) => { reads[reads.length - 1].reject({ status }); await settle(); };
  return { window, document, clock, reads, posts, toasts, next, step, answer, fail, lose };
}

function watching(first) {
  const w = world();
  const seen = { changed: [], arrived: 0 };
  w.watch = w.window.MM.title.now.watch('/now', copy(first), (now) => seen.changed.push(copy(now)), () => seen.arrived++);
  return Object.assign(w, { seen });
}

/* A page holding the title *name*, its button and line drawn into the body. */
function paged(name, admin) {
  const w = world();
  const state = { d: copy(TITLES[name].d), now: copy(TITLES[name].now), asked: [], refreshed: 0, opened: [], lines: 0 };
  w.window.MM.title.more = {
    line: (film) => { state.lines++; const b = w.document.createElement('button'); b.textContent = 'languages of ' + film.key; return b; },
    open: (film) => state.opened.push(film.key),
  };
  const page = {
    admin: !!admin,
    data: () => state.d,
    now: () => state.now,
    ref: () => state.d.ref,
    ask: (seasons, from) => new Promise((resolve, reject) => { state.asked.push({ seasons, from }); state.resolve = resolve; state.reject = reject; }),
    refresh: () => state.refreshed++,
  };
  const go = w.window.MM.title.go.make(page);
  [go.button, go.cancel, go.more, go.under].forEach((n) => w.document.body.appendChild(n));
  go.draw();
  return Object.assign(w, { state, go });
}

const face = (b) => ({
  text: b.textContent, mode: b.className.split(' ').find((c) => c.startsWith('is-')),
  href: b.getAttribute('href'), role: b.getAttribute('role'), busy: b.getAttribute('aria-busy'),
});

/* A press on Cancel, answered with *answer*, and its Undo: what was sent, and what was said. */
async function cancelling(name, answer, { can = 'stop', change = () => {} } = {}) {
  const p = paged(name, can === 'stop');
  p.state.now.item.can = [can];
  change(p.state.now);
  p.go.draw();
  const shown = !p.go.cancel.hasAttribute('hidden');
  click(p.document, p.go.cancel);
  const said = p.go.cancel.textContent;
  const sent = p.posts.map((c) => [c.url, c.body]);
  p.posts[0].resolve(answer);
  await settle();
  const after = { ...copy(p.state.now), item: null };
  p.state.now = after;
  p.go.draw();
  const toast = p.toasts[0];
  if (toast.undo) toast.undo();
  await settle();
  return { shown, said, sent, toast: toast.text, asked: p.state.asked, again: p.posts.slice(1).map((c) => [c.url, c.body]), over: p.go.cancel.hasAttribute('hidden') };
}

const SCENARIOS = {
  async cancelFilm() {
    const late = await cancelling('ttl_coming', { ok: true, arrived: 1, all: true, again: [] });
    return {
      over: await cancelling('ttl_coming', { ok: true, arrived: 0, all: false, again: [{}] }),
      late: [late.toast, late.asked],
      viewer: await cancelling('ttl_coming', { ok: true, arrived: 0, all: false, again: [{}] }, { can: 'forget' }),
    };
  },
  async cancelAskedShow() {
    const out = await cancelling('ttl_coming_show', { ok: true, arrived: 0, all: false, again: [{ search_seasons: [2] }] }, { can: 'forget' });
    return [out.sent[0], out.asked];
  },
  async cancelShow() {
    return cancelling('ttl_coming_show', { ok: true, arrived: 2, all: false, again: [{ season: 1, episodes: [3, 4] }] }, { change: (now) => {
      now.item.season = null;
      now.item.seasons = [{ n: 1 }, { n: 2 }];
      now.seasons[0].coming = [1, 2, 3, 4].map((n) => ({ n, percent: 10 }));
    } });
  },
  async cancelRefused() {
    const p = paged('ttl_coming', true);
    click(p.document, p.go.cancel);
    p.posts[0].reject({ message: 'The download engine is starting.' });
    await settle();
    return [p.toasts.map((t) => t.text), p.go.cancel.textContent];
  },
  /* "Try again" goes as it is pressed: the focus goes to the button above it. */
  async retryFocus() {
    const w = paged('ttl_none', false);
    click(w.document, w.go.button);
    w.state.reject({ text: 'No.' });
    await settle();
    const retry = w.go.under.querySelector('.ttl__retry');
    retry.focus();
    click(w.document, retry);
    return { asked: w.state.asked.length, onButton: w.document.activeElement === w.go.button };
  },
  /* A lost film got again by somebody else, and only to be listed: the button has nothing to say. */
  async buttonGone() {
    const w = paged('ttl_none', false);
    w.go.button.focus();
    w.state.now.plex = { note: 'It waits to be listed.', badge: 'B' };
    w.go.draw();
    const at = w.document.activeElement;
    return { hidden: w.go.button.hasAttribute('hidden'), at: at === w.go.under, takes: at.getAttribute('tabindex'), said: at.textContent };
  },
  /* What is said aloud as it is asked for and lands, with nothing under the button either time. */
  async spoken() {
    const w = paged('ttl_none', false);
    const said = () => w.document.body.querySelectorAll('.sr-only').filter((n) => n.getAttribute('role') === 'status').map((n) => n.textContent).join('');
    const out = [said()];
    w.state.now.mail = null;
    w.go.draw();
    w.state.now = { ...w.state.now, item: { ...copy(TITLES.ttl_coming.now.item), state: 'searching', told: null, looking: true, percent: null } };
    w.go.draw();
    out.push(said());
    w.state.d = copy(TITLES.ttl_here.d);
    w.state.now = copy(TITLES.ttl_here.now);
    w.go.draw();
    out.push(said());
    return out;
  },
  async paces() {
    const out = {};
    for (const name of ['ttl_coming', 'ttl_lost', 'ttl_soon_asked', 'ttl_here', 'ttl_none', 'ttl_off', 'ttl_mixed']) {
      out[name] = watching(TITLES[name].now).next();
    }
    out.plexToPutRight = watching({ ...TITLES.ttl_none.now, plex: { note: 'N', badge: 'B' } }).next();
    return out;
  },
  async starting() {
    const w = watching(TITLES.ttl_starting.now);
    const delays = [];
    for (let i = 0; i < 8 && w.next() !== null; i++) {
      delays.push(w.next());
      await w.step(w.next());
      await w.answer(TITLES.ttl_starting.now);
    }
    return { delays, stalled: w.watch.get().stalled === true };
  },
  async afterAPress() {
    const w = watching(TITLES.ttl_lost.now);
    const before = w.next();
    const done = w.watch.press();
    const during = w.next();
    done();
    const atOnce = w.reads.length;
    const looking = nowOf('ttl_lost', { item: Object.assign(copy(TITLES.ttl_lost.now.item), { looking: true }) });
    await w.answer(looking);
    const soon = w.next();
    let quick = 0;
    while (w.next() === 2000 && quick < 60) { await w.step(2000); await w.answer(looking); quick++; }
    return { before, during, atOnce, soon, quick, later: w.next() };
  },
  async stale() {
    const w = watching(TITLES.ttl_coming.now);
    await w.step(5000);
    const older = w.reads[0];
    const first = w.watch.press();
    const second = w.watch.press();
    older.resolve(copy(TITLES.ttl_stuck.now));
    await settle();
    first();
    const whileOneIsOut = w.reads.length;
    second();
    return { changed: w.seen.changed.length, whileOneIsOut, thenReads: w.reads.length - whileOneIsOut };
  },
  // None of the reads is answered, as in an outage.
  async shownInAnOutage() {
    const w = watching(TITLES.ttl_coming.now);
    for (let i = 0; i < 4; i++) {
      w.document.hidden = true;
      w.document.listeners.visibilitychange.forEach((fn) => fn());
      w.document.hidden = false;
      w.document.listeners.visibilitychange.forEach((fn) => fn());
    }
    const held = w.reads.filter((r) => !r.signal.aborted).length;
    w.watch.stop();
    return { held, afterStop: w.reads.filter((r) => !r.signal.aborted).length };
  },
  async hiddenTab() {
    const w = watching(TITLES.ttl_coming.now);
    w.document.hidden = true;
    w.document.listeners.visibilitychange.forEach((fn) => fn());
    const hidden = w.next();
    w.document.hidden = false;
    w.document.listeners.visibilitychange.forEach((fn) => fn());
    const shown = w.reads.length;
    w.watch.stop();
    await w.answer(TITLES.ttl_stuck.now);
    return { hidden, shown, afterStop: { next: w.next(), changed: w.seen.changed.length } };
  },
  /* A press that brings something of a title that had nothing on its way, a moment later. */
  async pressOnIdle() {
    const w = watching(TITLES.ttl_here.now);
    const before = w.next();
    w.watch.press()();
    await w.answer(TITLES.ttl_here.now);
    const soon = w.next();
    for (let i = 0; i < 20 && w.next() !== null; i++) { await w.step(w.next()); await w.answer(TITLES.ttl_here.now); }
    return { before, soon, after: w.next() };
  },
  /* A page with nothing to read for by itself, shown again. */
  async shownAgain() {
    const read = (now) => {
      const w = watching(now);
      const alone = w.next();
      w.document.listeners.visibilitychange.forEach((fn) => fn());
      return [alone, w.reads.length];
    };
    return { idle: read(TITLES.ttl_none.now), off: read({ ...TITLES.ttl_none.now, outage: 'off' }) };
  },
  async unreached() {
    const w = watching(TITLES.ttl_coming.now);
    const at = () => { const now = w.seen.changed[w.seen.changed.length - 1]; return now ? [now.lost, w.clock.at - now.readAt] : []; };
    await w.step(5000);
    await w.fail(500);
    const failed = at();
    w.lose(true);
    const lost = at();
    w.lose(false);
    return { failed, lost, back: at()[0] };
  },
  async gone() {
    const w = watching(TITLES.ttl_coming.now);
    await w.step(5000);
    await w.fail(404);
    return { next: w.next() };
  },
  /* Evicted as it is read: only the ref it now goes by is answered. */
  async evicted() {
    const w = watching(nowOf('ttl_coming'));
    await w.step(5000);
    await w.answer({ ok: true, library_ref: 'tmdb-movie-77' });
    return { changed: w.seen.changed.length, arrived: w.seen.arrived, held: !!w.watch.get().seasons };
  },

  async landing() {
    const show = TITLES.ttl_coming_show.now;
    const w = watching(show);
    const more = copy(show);
    more.seasons[0].have = 9;
    await w.step(5000);
    await w.answer(more);
    await w.step(5000);
    await w.answer(more);
    const seasons = w.seen.arrived;
    const film = watching(TITLES.ttl_coming.now);
    await film.step(5000);
    const there = nowOf('ttl_coming', { library_ref: 'movie-501', item: null });
    await film.answer(there);
    const held = film.watch.get().item.state;
    // The whole title could not be read: it is asked for again.
    await film.step(5000);
    await film.answer(there);
    const copied = watching(nowOf('ttl_here', { copy: copy(TITLES.ttl_coming.now.item) }));
    await copied.step(5000);
    await copied.answer(TITLES.ttl_here.now);
    return { seasons, film: film.seen.arrived, held, drawn: film.seen.changed.length, copy: copied.seen.arrived, changed: w.seen.changed.length };
  },
  async oneButton() {
    const p = paged('ttl_none');
    const b = p.go.button;
    b.focus();
    const seen = [face(b)];
    const draw = (name, more) => { p.state.d = copy(TITLES[name].d); p.state.now = copy(TITLES[name].now); Object.assign(p.state.d, more); p.go.draw(); seen.push(face(b)); };
    draw('ttl_lost');
    draw('ttl_coming');
    const fill = b.querySelector('.ttl-go__fill').style.transform;
    const words = b.querySelector('.ttl-go__face');
    p.state.now.item.percent = 35;
    p.go.draw();
    const sameWords = b.querySelector('.ttl-go__face') === words;
    draw('ttl_here');
    return { seen, fill, sameWords, same: p.go.button === b && b.parentNode === p.document.body, focused: p.document.activeElement === b };
  },
  async pressed() {
    const p = paged('ttl_none_show');
    const b = p.go.button;
    fire(p.document, b, 'keydown', { key: 'Enter' });
    fire(p.document, b, 'keydown', { key: ' ' });
    click(p.document, b);
    const sending = face(b);
    p.state.reject({ text: 'That is your limit for today.', final: false });
    await settle();
    const refused = p.go.under.textContent;
    click(p.document, p.go.under.querySelector('.ttl__retry'));
    p.state.reject({ text: 'Deleted by an admin.', final: true });
    await settle();
    return { asked: p.state.asked, sending, refused, final: { text: p.go.under.textContent, retry: !!p.go.under.querySelector('.ttl__retry') } };
  },
  async keyboard() {
    const p = paged('ttl_none');
    fire(p.document, p.go.button, 'keydown', { key: 'Enter' });
    return { asked: p.state.asked, tab: p.go.button.getAttribute('tabindex') };
  },
  /* A tap as the button comes under the finger, a key held down on it, and a tap a moment later. */
  async justDrawn() {
    const p = paged('ttl_none');
    const drawn = performance.now();
    click(p.document, p.go.button, { detail: 1 });
    fire(p.document, p.go.button, 'keydown', { key: 'Enter', repeat: true });
    const early = p.state.asked.length;
    p.window.performance = { now: () => drawn + 1000 };
    click(p.document, p.go.button, { detail: 1 });
    return { early, asked: p.state.asked.length };
  },
  /* The line's Get and Try again, each tapped as it comes under the finger and a moment later. */
  async underDrawn() {
    const p = paged('ttl_mixed');
    let at = performance.now() + 1000;
    p.window.performance = { now: () => at };
    p.state.now.item = null;
    p.state.now.seasons = [p.state.now.seasons[2], Object.assign(p.state.now.seasons[15], { askable: true })];
    p.go.draw();
    const taps = [];
    const tap = (sel) => { click(p.document, p.go.under.querySelector(sel), { detail: 1 }); taps.push(p.state.asked.length); };
    tap('.ttl-link');
    at += 500;
    tap('.ttl-link');
    p.state.reject({ text: 'No indexer answered.' });
    await settle();
    tap('.ttl__retry');
    at += 500;
    tap('.ttl__retry');
    return taps;
  },
  /* A show that plays with nothing to say, a season of it asked for, and back. */
  async roomKept() {
    const p = paged('ttl_here_show');
    p.state.now.follows = false;
    p.state.now.seasons.forEach((s) => Object.assign(s, { status: 'held', askable: false, part: null, airs: null }));
    p.go.draw();
    const quiet = { text: p.go.under.textContent, hidden: p.go.under.hasAttribute('hidden') };
    p.state.now.seasons[0].part = { state: 'queued' };
    p.go.draw();
    return { quiet, then: { text: p.go.under.textContent, hidden: p.go.under.hasAttribute('hidden') } };
  },
  async line() {
    const p = paged('ttl_lost', true);
    p.state.now.mail = null;
    p.go.draw();
    const line = p.go.under.querySelector('.ttl__status');
    p.go.draw();
    return {
      button: { href: p.go.button.getAttribute('href'), label: p.go.button.getAttribute('aria-label') },
      text: line.textContent, kept: p.go.under.querySelector('.ttl__status') === line,
    };
  },
  async lineGet() {
    const p = paged('ttl_mixed');
    p.state.now.item = null;
    p.state.now.seasons = [p.state.now.seasons[2], Object.assign(p.state.now.seasons[15], { askable: true })];
    p.go.draw();
    click(p.document, p.go.under.querySelector('.ttl-link'));
    p.state.reject({ text: 'No indexer answered.' });
    await settle();
    return { button: p.go.button.textContent, asked: p.state.asked, under: p.go.under.textContent };
  },
  async held() {
    const p = paged('ttl_none');
    const before = { more: p.go.more.hasAttribute('hidden'), under: p.go.under.textContent };
    p.state.d = copy(TITLES.ttl_here.d);
    p.state.now = copy(TITLES.ttl_here.now);
    p.go.draw();
    p.go.draw();
    click(p.document, p.go.more);
    return { before, after: { more: p.go.more.hasAttribute('hidden'), under: p.go.under.textContent }, lines: p.state.lines, opened: p.state.opened };
  },
  async size() {
    const gb = 1024 ** 3;
    const p = paged('ttl_none', true);
    const viewer = paged('ttl_none');
    p.reads[0].resolve({ low: 7 * gb, high: 20 * gb, spare: 410 * gb });
    await settle();
    p.go.draw();
    return { urls: p.reads.map((r) => r.url), viewer: viewer.reads.length, line: p.go.under.textContent };
  },
};

/* The press that gets again what can't be played just now: what it sends, and what a refusal says. */
SCENARIOS.getAgain = async () => {
  const again = { url: '/api/watch/title/tmdb-movie-501/again', body: {} };
  const p = paged('ttl_here', false);
  p.state.now.plex = { note: 'N', badge: 'Can’t be played right now' };
  p.state.now.again = again;
  p.go.draw();
  const before = { button: p.go.button.textContent, more: p.go.more.hasAttribute('hidden'), languages: p.go.under.textContent.includes('languages of') };
  click(p.document, p.go.button);
  p.posts[0].reject({ message: 'No room.', data: {} });
  await settle();
  const refused = p.go.under.textContent;
  click(p.document, p.go.under.querySelector('.ttl__retry'));
  p.posts[1].resolve({ ok: true, joined: true, message: 'Already on its way.' });
  await settle();
  return { before, sent: p.posts.map((c) => [c.url, c.body]), refused, asked: p.state.asked.length, toasts: p.toasts.map((t) => t.text), refreshed: p.state.refreshed };
};

SCENARIOS[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)));
