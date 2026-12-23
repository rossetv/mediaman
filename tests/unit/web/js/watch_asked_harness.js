// Runs watch/asked.js against the fake DOM, with stand-ins for the modules it needs, and prints
// one scenario's outcome as JSON. It is noon on 25 November 2026.
// Usage: TZ=Europe/Dublin node watch_asked_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const { Node, makeDocument, build, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
// The rule of downloading.js the page shares.
const realDownloading = (() => {
  const c = { document: { getElementById: () => null, addEventListener() {} }, window: {} };
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), c);
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'downloading.js'), 'utf8'), c);
  return c.window.MM.downloading;
})();
const { importing, label, left } = realDownloading;
const NOON = Date.UTC(2026, 10, 25, 12);

Object.defineProperty(Node.prototype, 'hidden', {
  get() { return this.hasAttribute('hidden'); },
  set(v) { if (v) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); },
});
Node.prototype.scrollTo = function (o) { this.scrollLeft = o.left; };

function item(n, state, over) {
  return Object.assign({ key: 'movie-' + n, ref: (state === 'ready' ? 'movie-' : 'tmdb-movie-') + n,
    held_ref: state === 'ready' ? 'movie-' + n : null, kind: 'movie', title: 'Film ' + n, poster_url: '/api/poster/' + n,
    subtitle: null, state, arrived_at: null, release_date: null, leaving_days: null, download_state: null,
    play: state === 'ready' ? '/watch/play/' + n + '?resume=1' : null }, over);
}

// One of the header strip's own titles.
function own(n, state, over) {
  return Object.assign({ key: 'movie-' + n, state, percent: null, minutes: null, fill: state === 'ready' ? 100 : 0,
    ready: 0, of: 0, day: null, looking: false, play: state === 'ready' ? '/watch/play/' + n + '?resume=1' : null }, over);
}

const ready = (n, days, over) => item(n, 'ready', Object.assign({ arrived_at: new Date(NOON - days * 86400000).toISOString() }, over));

function load(answer, opts = {}) {
  const doc = makeDocument();
  const clock = { now: opts.now || NOON, timers: [] };
  const api = { answer, gets: 0 };
  const left = [];
  const standing = new Set(opts.continues); // the refs in Continue watching
  const win = {};
  doc.body.appendChild(build(doc, ['div', { class: 'watch-rows' }, ['div', { id: 'watch-asked', hidden: '' }],
    ...(opts.skeleton ? [['div', { class: 'asked-skel' }]] : []), ['section', { class: 'watch-row', id: 'next' }]]));
  if (opts.behind) doc.body.firstElementChild.classList.add('is-behind');
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).slice().forEach((fn) => fn(e));
  const ctx = {
    document: doc, console, JSON, Array, Object, String, Number, Math, Promise, isNaN,
    Date: class extends Date { static now() { return clock.now; } },
    setTimeout: (fn, ms) => clock.timers.push({ fn, at: clock.now + (ms || 0) }),
    clearTimeout: (id) => { if (clock.timers[id - 1]) clock.timers[id - 1].fn = () => {}; },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    matchMedia: () => ({ matches: !!opts.reduced }),
    addEventListener: (t, fn) => { win[t] = fn; },
    MM: { api: { poll: (fn) => fn, get: () => {
      api.gets += 1;
      if (api.answer instanceof Error) return Promise.reject(api.answer);
      if (api.held) return new Promise((r) => api.held.push(r));
      return Promise.resolve(JSON.parse(JSON.stringify(Object.assign({ complete: true }, api.answer))));
    } } },
    MMWatch: {},
  };
  ctx.window = ctx;
  // The header's strip: what it last said reaches whoever subscribes, and each answer after.
  const strip = { readers: [], last: null };
  ctx.MM.downloading = { importing, label, left, subscribe: (fn) => { strip.readers.push(fn); if (strip.last) fn(strip.last); return () => {}; } };
  vm.createContext(ctx);
  const run = (f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx);
  ['core/dom.js', 'downloads/say.js', 'watch/core.js'].forEach(run);
  const watch = ctx.MMWatch;
  let source = null;
  watch.browse = { card: (i) => build(doc, ['article', { class: 'watch-card' }, ['a', { class: 'watch-card__link' },
    ['span', { class: 'watch-card__poster' }, ...(i.poster_url ? [['img', { src: i.poster_url }]] : []),
      ['span', { class: 'watch-card__title' }, i.title]], ['span', { class: 'watch-card__sub' }, 'Movie']]]) };
  watch.expand = {
    head: (id, title) => build(doc, ['div', { class: 'watch-row__head' }, ['h2', {}, title]]),
    row() {}, source: (id, make) => { source = () => make({ id }); },
  };
  watch.marks = { continues: (ref) => standing.has(ref) };
  watch.address = { putRowsBack() {} };
  watch.keep = {
    growIn() {},
    foldAway: (n) => n.remove(),
    fromRow: (card, row) => {
      left.push(card.getAttribute('data-asked'));
      // The last one leaves with its row, which takes a moment to go.
      if (row.querySelectorAll('.watch-card').length > 1) card.remove();
      else { card.classList.add('is-kept'); row.setAttribute('data-going', ''); ctx.setTimeout(() => row.remove(), 20000); }
      return { focus: null, undo() {} };
    },
  };
  run('watch/asked.js');
  const cards = () => doc.querySelectorAll('.asked-row .watch-card').filter((c) => !c.closest('[data-going]'));
  return {
    doc, api, left, standing, win, source: () => source(),
    async strip(titles, over) {
      strip.last = Object.assign({ summary: {}, items: [], outage: '', lost: false, own: titles }, over);
      strip.readers.forEach((fn) => fn(strip.last));
      await settle();
    },
    card: (n) => cards().filter((c) => c.getAttribute('data-asked') === 'movie-' + n)[0],
    fills: () => cards().map((c) => c.style['--fill']),
    greys: () => cards().map((c) => !!c.querySelector('.asked-grey')),
    plays: () => cards().map((c) => { const a = c.querySelector('.asked-play'); return a && a.getAttribute('href'); }),
    fire: (type, ref, refs) => doc.dispatchEvent({ type, detail: { ref, refs: refs || [ref] } }),
    async pass(ms) {
      clock.now += ms;
      clock.timers.filter((t) => t.at <= clock.now).forEach((t) => { const fn = t.fn; t.fn = () => {}; t.at = Infinity; fn(); });
      await settle();
    },
    async answer(next) { api.answer = next; },
    keys: () => cards().map((c) => c.getAttribute('data-asked')),
    states: () => cards().map((c) => c.getAttribute('data-asked-state')),
    lines: () => cards().map((c) => c.querySelector('.asked-state__text').textContent),
    row: () => doc.querySelectorAll('.asked-row').filter((r) => !r.hasAttribute('data-going'))[0] || null,
    q: (sel) => doc.querySelector(sel),
    has: (sel) => cards().map((c) => !!c.querySelector(sel)),
  };
}

const KINDS = [
  ready(1, 0), ready(2, 1), ready(3, 3), ready(4, 14), ready(5, 2), ready(12, 1, { started: true }),
  item(6, 'arriving'), item(7, 'downloading', { download_state: 'downloading' }), item(8, 'queued'),
  item(9, 'coming', { release_date: '2026-12-14' }), item(10, 'coming', { release_date: '2027-03-01' }), item(11, 'coming'),
  item(13, 'downloading', { download_state: 'needs_attention' }),
];

const scenarios = {
  async behind() {
    const t = load({ items: [ready(1, 0)] }, { behind: true });
    await settle();
    t.fire('mm:title-changed');
    await t.pass(6000);
    const before = t.api.gets;
    t.doc.dispatchEvent({ type: 'mm:home-shown' });
    await settle();
    return { before, after: t.api.gets, keys: t.keys() };
  },
  async drawn() {
    const t = load({ items: KINDS }, { skeleton: true });
    await settle();
    const before = t.lines();
    await t.strip([
      own(6, 'almost_ready', { percent: 100, fill: 100 }),
      own(7, 'downloading', { percent: 38, minutes: 9, fill: 38 }),
      own(8, 'searching', { looking: true }),
      own(9, 'coming', { day: '2026-12-14' }),
      own(10, 'coming', { day: '2027-03-01' }),
      own(13, 'needs_attention', { percent: 12, fill: 12 }),
    ]);
    const row = t.row();
    return { before: before.slice(6), lines: t.lines(), news: t.has('.asked-new'), fills: t.fills(), greys: t.greys(), plays: t.plays(),
      skeleton: !!t.q('.asked-skel'), after: row.nextElementSibling.id, title: row.querySelector('.watch-row__head').children[0].textContent,
      above: row.querySelectorAll('.asked-way, .asked-line').length, playName: t.card(1).querySelector('.asked-play').getAttribute('aria-label') };
  },
  async filling() {
    const t = load({ items: [item(2, 'downloading', { download_state: 'downloading', download_pct: 10 })] });
    await settle();
    await t.strip([own(2, 'downloading', { percent: 38, minutes: 9, fill: 38 })]);
    const first = t.card(2);
    first.querySelector('.watch-card__link').focus();
    await t.strip([own(2, 'downloading', { percent: 80, minutes: 3, fill: 80 })]);
    // The row's own answer comes round with a newer figure of its own.
    await t.answer({ items: [item(2, 'downloading', { download_state: 'downloading', download_pct: 79 })] });
    t.fire('mm:title-changed');
    await t.pass(6000);
    const gets = t.api.gets;
    await t.pass(3600000);
    return { same: t.card(2) === first, focused: first.contains(t.doc.activeElement), lines: t.lines(), fills: t.fills(),
      greys: t.greys(), polls: t.api.gets - gets, gets };
  },
  async partly() {
    const t = load({ items: [item(2, 'downloading', { kind: 'show', download_state: 'downloading' })] });
    await settle();
    await t.strip([own(2, 'downloading', { percent: 50, minutes: 9, fill: 44, ready: 3, of: 8, play: '/watch/play/5511?resume=1' })]);
    return { lines: t.lines(), fills: t.fills(), greys: t.greys(), plays: t.plays() };
  },
  async part_there() {
    const notes = ['3 of 10 episodes are ready; 2 episodes are still missing',
      '1 of 3 episodes is ready', '1 episode is still missing'];
    const t = load({ items: notes.map((n, i) => ready(i + 1, 1, { ready_note: n })) });
    await settle();
    const read = (c) => c.querySelector('.sr-only');
    return { lines: t.lines(), shown: t.row().querySelectorAll('.asked-state__text').map((n) => n.getAttribute('aria-hidden')),
      read: t.row().querySelectorAll('.asked-state').map((n) => read(n) && read(n).textContent) };
  },

  async several_seasons() {
    const t = load({ items: [item(2, 'downloading', { kind: 'show', download_state: 'downloading' })] });
    await settle();
    const words = [];
    // Whatever one season of them has there, the others are still missing.
    for (const ready of [3, 8]) {
      await t.strip([own(2, 'downloading', { fill: 44, ready, of: 8, several: true, play: '/watch/play/5511?resume=1' })]);
      words.push(...t.lines());
    }
    return { words };
  },
  // Of what the strip does not list the row's own answer says how it stands.
  async unlisted() {
    const says = ['Looking for a copy', 'Not available yet', 'On hold', null];
    const t = load({ items: says.map((words, i) => item(20 + i, 'queued', { says: words })) });
    await settle();
    return t.lines();
  },
  async just_asked() {
    const t = load({ items: [item(8, 'queued'), item(9, 'queued'), item(10, 'queued')] });
    await settle();
    // Not searched yet, searched without a find, and waiting for the news server.
    await t.strip([own(8, 'searching', { group: 'way', told: '' }), own(9, 'searching', { group: 'looking', told: 'none_found', sought: true }),
      own(10, 'searching', { group: 'looking', told: 'news_server' })]);
    return { lines: t.lines() };
  },
  async ready_show() {
    const t = load({ items: [item(2, 'ready', { kind: 'show', held_ref: 'show-2', play: '/watch/play/21' })] });
    await settle();
    const unheard = t.plays();
    // Every episode that just came is seen, so the strip offers none.
    await t.strip([own(2, 'ready', { play: null })]);
    return { unheard, heard: t.plays() };
  },
  async outage() {
    const t = load({ items: [item(2, 'downloading', { download_state: 'downloading' })] });
    await settle();
    const moving = [own(2, 'downloading', { percent: 38, minutes: 9, fill: 38 })];
    await t.strip(moving, { outage: 'The download program is not answering' });
    const held = t.lines();
    // Fetched all the same, only not filed: the share that rises is not said to be on hold.
    await t.strip(moving, { outage: 'A library folder is missing.', chip: { outage: 'filing' } });
    const unfiled = t.lines();
    await t.strip([], { lost: true });
    return { held, unfiled, lost: t.lines() };
  },
  async setup() {
    const t = load({ items: [item(8, 'queued')], setup: 'An admin has to finish setting up downloads.' });
    await settle();
    await t.strip([own(8, 'searching')]);
    return { lines: t.lines() };
  },
  async late_evening() {
    // Came at 23:30 yesterday, by the person's own clock; it is 9 in the morning.
    const t = load({ items: [item(1, 'ready', { arrived_at: '2026-11-24T23:30:00+00:00' })] }, { now: NOON - 3 * 3600000 });
    await settle();
    return { lines: t.lines() };
  },
  async text() {
    const t = load({ items: [ready(1, 0, { title: '<img src=x onerror=alert(1)>', poster_url: null, release_date: '2026-13-01"><b>' }), item(2, 'coming', { release_date: '2026-99-01', poster_url: null })] });
    await settle();
    await t.strip([own(2, 'coming', { day: '"><b>' })]);
    return { tags: t.row().querySelectorAll('img, .watch-card b').length, title: t.q('.watch-card__title').textContent, lines: t.lines() };
  },
  async nothing() {
    const t = load({ items: [] }, { skeleton: true });
    await settle();
    return { row: !!t.row(), skeleton: !!t.q('.asked-skel') };
  },
  async failed() {
    const t = load(new Error('down'), { skeleton: true });
    await settle();
    const at = { row: !!t.row(), skeleton: !!t.q('.asked-skel') };
    await t.answer({ items: [ready(1, 0)] });
    t.fire('visibilitychange');
    await t.pass(6000);
    return { at, keys: t.keys() };
  },
  async watched() {
    const t = load({ items: [ready(1, 0), ready(2, 1)] });
    await settle();
    await t.answer({ items: [ready(2, 1)] });
    t.fire('mm:watch-marked');
    const shown = t.keys();
    await t.pass(6000);
    const one = { shown, left: t.left.slice(), keys: t.keys() };
    await t.answer({ items: [] });
    t.fire('mm:watch-marked');
    await t.pass(6000);
    const none = !!t.row();
    await t.answer({ items: [ready(2, 1)] });
    t.fire('mm:watch-marked');
    await t.pass(6000);
    return { ...one, none, back: t.keys() };
  },
  async arrives() {
    const t = load({ items: [ready(1, 3), item(2, 'downloading', { download_state: 'downloading' })] });
    await settle();
    await t.strip([own(2, 'downloading', { percent: 90, minutes: 1, fill: 90 })]);
    t.card(2).querySelector('.watch-card__link').focus();
    await t.answer({ items: [ready(2, 0), ready(1, 3)] });
    const at = t.api.gets;
    // The strip says so first; the card stays where it is.
    await t.strip([own(2, 'ready')]);
    const out = { keys: t.keys(), lines: t.lines(), fills: t.fills(), plays: t.plays(), greys: t.greys(),
      lit: t.doc.querySelectorAll('.asked-arriving').map((c) => c.getAttribute('data-asked')), said: t.q('[role="status"]').textContent };
    await t.pass(800);
    out.filled = t.greys();
    await t.pass(6000);
    // The row's own answer: the card takes its new place, and is not celebrated twice.
    out.asked = t.api.gets - at;
    out.then = { keys: t.keys(), greys: t.greys(), lines: t.lines(), focused: t.card(2).contains(t.doc.activeElement) };
    await t.pass(2000);
    await t.strip([own(2, 'ready')]);
    await t.pass(6000);
    out.after = [t.api.gets - at, t.doc.querySelectorAll('.asked-arriving').length, t.doc.querySelectorAll('.asked-sweep').length];
    return out;
  },
  async calm() {
    const t = load({ items: [item(2, 'downloading', { download_state: 'downloading' })] }, { reduced: true });
    await settle();
    await t.strip([own(2, 'downloading', { percent: 90, minutes: 1, fill: 90 })]);
    await t.strip([own(2, 'ready')]);
    return { lines: t.lines(), greys: t.greys(), lit: t.doc.querySelectorAll('.asked-arriving, .asked-sweep').length };
  },
  async hidden() {
    const t = load({ items: [item(2, 'downloading', { download_state: 'downloading' })] });
    await settle();
    await t.pass(60000);
    await t.pass(600000);
    return { gets: t.api.gets };
  },
  async unanswered() {
    const t = load({ items: [ready(1, 3), ready(3, 4), item(2, 'downloading', { download_state: 'downloading' })] });
    await settle();
    await t.answer({ items: [ready(1, 3)], complete: false });
    t.fire('mm:title-changed');
    await t.pass(6000);
    return { keys: t.keys() };
  },
  async unchanged() {
    const t = load({ items: [ready(1, 3), ready(2, 4)] });
    await settle();
    const first = t.q('.asked-row .watch-card');
    first.querySelector('.watch-card__link').focus();
    await t.answer({ items: [ready(1, 3), ready(2, 4, { leaving_days: 6 }), item(3, 'queued')] });
    t.fire('mm:title-changed');
    t.fire('mm:title-changed');
    await t.pass(1000);
    const early = t.api.gets;
    await t.pass(5000);
    return { same: t.q('.asked-row .watch-card') === first, focused: first.contains(t.doc.activeElement), keys: t.keys(), gets: [early, t.api.gets], lit: t.doc.querySelectorAll('.asked-arriving').length };
  },
  async marked() {
    const t = load({ items: [ready(1, 3)] });
    await settle();
    await t.pass(60000);
    t.fire('mm:watch-marked', 'movie-1');
    await t.pass(300);
    const early = t.api.gets;
    await t.pass(700);
    const once = t.api.gets;
    await t.answer({ items: [ready(1, 3)] });
    await t.pass(60000);
    const before = t.api.gets;
    t.fire('mm:watch-marked', 'tmdb-movie-1', ['tmdb-movie-1', 'movie-1']);
    await t.pass(300);
    const named = t.api.gets - before;
    await t.pass(700);
    return { gets: [early, once], by: [named, t.api.gets - before] };
  },
  async many() {
    const t = load({ items: Array.from({ length: 27 }, (_x, n) => ready(n + 1, n)) });
    await settle();
    const grid = t.source();
    const drawn = t.keys().length;
    t.fire('mm:title-changed');
    await t.answer({ items: Array.from({ length: 27 }, (_x, n) => ready(n + 2, n)) });
    await t.pass(6000);
    return { row: [drawn, t.keys().length], more: t.q('.watch-row__viewport').hasAttribute('data-row-more'), said: t.row().getAttribute('data-row-total'),
      grid: grid.cards.length, total: grid.total, next: grid.next };
  },
  async continued() {
    const t = load({ items: [ready(1, 0), ready(2, 1, { started: true }), item(3, 'coming', { held_ref: 'show-3' })] }, { continues: ['movie-2', 'show-3'] });
    await settle();
    const out = { keys: t.keys(), total: t.row().getAttribute('data-row-total'), grid: t.source().total };
    t.standing.delete('movie-2');
    t.fire('mm:watch-continue');
    await t.pass(6000);
    out.dismissed = [t.keys(), t.lines()];
    t.standing.add('movie-2');
    t.fire('mm:watch-continue');
    out.undone = [t.keys(), t.row().getAttribute('data-row-total'), t.api.gets];
    return out;
  },
  async continued_mark() {
    // Marked as watched in Continue watching: the server's answer comes before the row takes it.
    const t = load({ items: [ready(1, 0), ready(2, 1)] }, { continues: ['movie-2'] });
    await settle();
    t.standing.delete('movie-2');
    t.fire('mm:watch-continue');
    const early = t.keys();
    await t.answer({ items: [ready(1, 0)] });
    await t.pass(6000);
    return { early, keys: t.keys() };
  },
  async all_continued() {
    const t = load({ items: [ready(1, 0)] }, { continues: ['movie-1'], skeleton: true });
    await settle();
    const at = { row: !!t.row(), skeleton: !!t.q('.asked-skel'), grid: (await t.source().fetchPage()).cards.length };
    t.standing.clear();
    t.fire('mm:watch-continue');
    await t.pass(6000);
    const alone = t.keys();
    t.standing.add('movie-1');
    t.fire('mm:watch-continue');
    return { ...at, alone, left: t.left };
  },
  async replaced() {
    const t = load({ items: [ready(1, 0)] });
    await settle();
    const row = t.row();
    await t.answer({ items: [ready(2, 0)] });
    t.fire('visibilitychange');
    await t.pass(6000);
    return { keys: t.keys(), same: t.row() === row, left: t.left };
  },
  async own_marks() {
    // Two marked within five seconds, then an undo; something else of the page calls for a look meanwhile.
    const t = load({ items: [ready(1, 0), ready(2, 1), ready(3, 2)] });
    await settle();
    await t.pass(60000);
    const out = [];
    const step = async (ref, items, ms) => {
      await t.answer({ items });
      t.fire('mm:watch-marked', ref);
      t.fire('mm:title-changed');
      await t.pass(ms);
      out.push(t.keys());
    };
    await step('movie-1', [ready(2, 1), ready(3, 2)], 900);
    await step('movie-2', [ready(3, 2)], 900);
    await step('movie-2', [ready(2, 1), ready(3, 2)], 0);
    const gets = t.api.gets;
    t.fire('mm:title-changed');
    await t.pass(4900);
    const early = t.api.gets - gets;
    await t.pass(100);
    return { keys: out, others: [early, t.api.gets - gets] };
  },
  async undone_in_flight() {
    // Marked, and undone while the asking that the mark called for is out; its answer comes
    // *late*, with the undo's own asking waiting for it, or before that is due; or the tab is *shown* meanwhile.
    const run = async (late, shown) => {
      const t = load({ items: [ready(1, 0), ready(2, 1)] });
      await settle();
      await t.pass(60000);
      t.api.held = [];
      t.fire('mm:watch-marked', 'movie-1');
      await t.pass(900);
      t.fire('mm:watch-marked', 'movie-1');
      if (late) await t.pass(1000);
      if (shown) { t.fire('visibilitychange'); await t.pass(5000); }
      const reply = t.api.held[0];
      t.api.held = null;
      reply({ complete: true, items: [ready(2, 1)] });
      await settle();
      const keys = [t.keys()];
      await t.pass(1000);
      return keys.concat([t.keys()], t.left);
    };
    return { early: await run(false), late: await run(true), shown: await run(true, true) };
  },
  async in_flight() {
    // Marked while a slow asking is on its way; its answer, from before the mark, comes after *wait*.
    const run = async (wait) => {
      const t = load({ items: [ready(1, 0), ready(2, 1)] });
      await settle();
      await t.pass(60000);
      t.api.held = [];
      t.fire('visibilitychange');
      await t.pass(0);
      const reply = t.api.held[0];
      t.api.held = null;
      t.fire('mm:watch-marked');
      await t.pass(wait);
      await t.answer({ items: [ready(2, 1)] });
      reply({ complete: true, items: [ready(1, 0), ready(2, 1)] });
      await settle();
      const stale = t.keys();
      await t.pass(6000);
      return { stale, keys: t.keys(), gets: t.api.gets };
    };
    return { soon: await run(1000), late: await run(8000) };
  },
  async grid_failed() {
    const t = load(new Error('down'));
    await settle();
    const grid = t.source();
    const failed = await grid.fetchPage(grid.next).then(() => false, () => true);
    await t.answer({ items: [ready(1, 0)] });
    const page = await grid.fetchPage(grid.next);
    return { failed, then: page.cards.length };
  },
  async grid_first() {
    const t = load({ items: [ready(1, 0), ready(2, 1)] });
    const grid = t.source();
    const page = await grid.fetchPage(grid.next);
    return { first: grid.cards.length, then: page.cards.length, next: page.next, gets: t.api.gets };
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)));
