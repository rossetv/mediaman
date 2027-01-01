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

// One of the strip's rows, as the Downloads panel lists it.
function row(n, state, over) {
  return Object.assign({ key: 'movie-' + n, kind: 'film', title: 'Film ' + n, state, percent: 0, left: null, ready: 0, of: 0,
    season: null, seasons: [], room_bytes: null, next_look: null, out: null }, over);
}
const coming = (n, percent, left, over) => row(n, 'downloading', Object.assign({ percent, left }, over));

const ready = (n, days, over) => item(n, 'ready', Object.assign({ arrived_at: new Date(NOON - days * 86400000).toISOString() }, over));

function load(answer, opts = {}) {
  const doc = makeDocument();
  const clock = { now: opts.now || NOON, timers: [] };
  const api = { answer, gets: 0 };
  const left = [];
  const win = {};
  doc.body.appendChild(build(doc, ['div', { class: 'watch-rows' }, ['div', { id: 'watch-asked', hidden: '' }],
    ...(opts.skeleton ? [['div', { class: 'asked-skel' }]] : []), ['section', { class: 'watch-row', id: 'next' }]]));
  if (opts.behind) doc.body.firstElementChild.classList.add('is-behind');
  if (opts.upNext) doc.body.appendChild(build(doc, ['script', { id: 'watch-page-data' }, JSON.stringify({ up_next: opts.upNext, just_added: !!opts.justAdded })]));
  if (opts.recent) {
    doc.body.appendChild(build(doc, ['section', { class: 'watch-row', 'data-row-id': 'recent' }, ['h2', { class: 'watch-row__title' }, 'New in the library'],
      ['div', { class: 'watch-row__viewport' }, ['div', { class: 'watch-row__scroll' }, ...opts.recent.map((ref) => ['article', { class: 'watch-card' },
        ['a', { class: 'watch-card__link', 'data-title-ref': ref }]])]]]));
  }
  // Up next at the foot of the lead, as _watch_hero.html draws it: what the page came with, where
  // something is in progress, and what *standing* adds since.
  const foot = build(doc, ['section', { class: 'watch-banner watch-lead' }, ['div', { class: 'watch-lead__dock' }]]);
  doc.body.appendChild(foot);
  const standing = {
    add: (ref) => foot.firstElementChild.appendChild(build(doc, ['article', { class: 'watch-card watch-lead__th', 'data-lead-dismiss': ref }])),
    delete: (ref) => foot.querySelectorAll('[data-lead-dismiss="' + ref + '"]').forEach((n) => n.remove()),
    clear: () => foot.querySelectorAll('[data-lead-dismiss]').forEach((n) => n.remove()),
  };
  [...(opts.justAdded ? [] : opts.upNext || []), ...(opts.continues || [])].forEach(standing.add);
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).slice().forEach((fn) => fn(e));
  const ctx = {
    document: doc, console, JSON, Array, Object, String, Number, Math, Promise, isNaN,
    Date: class extends Date { static now() { return clock.now; } },
    setTimeout: (fn, ms) => clock.timers.push({ fn, at: clock.now + (ms || 0) }),
    clearTimeout: (id) => { if (clock.timers[id - 1]) clock.timers[id - 1].fn = () => {}; },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    matchMedia: () => ({ matches: !!opts.reduced }),
    addEventListener: (t, fn) => { win[t] = fn; },
    MM: { api: { poll: (fn) => fn, get: (url) => {
      api.gets += 1;
      api.url = url;
      if (api.answer instanceof Error) return Promise.reject(api.answer);
      if (api.held) return new Promise((r) => api.held.push(r));
      return Promise.resolve(JSON.parse(JSON.stringify(Object.assign({ complete: true }, api.answer))));
    } } },
    MMWatch: {},
  };
  ctx.window = ctx;
  const went = []; // where a press led: the player, or Downloads at a title
  ctx.location = { assign: (to) => went.push(to) };
  doc.body.appendChild(build(doc, ['button', { class: 'dl-chip', 'data-admin': '' }]));
  // The header's strip: what it last said reaches whoever subscribes, and each answer after.
  const strip = { readers: [], last: null };
  ctx.MM.downloading = { importing, label, left, subscribe: (fn) => { strip.readers.push(fn); if (strip.last) fn(strip.last); return () => {}; } };
  vm.createContext(ctx);
  const run = (f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx);
  ['watch/day.js', 'core/dom.js', 'downloads/say.js', 'watch/core.js'].forEach(run);
  ctx.MM.downloads.panel = { open: (chip, admin, from, key) => went.push({ admin, key, from: from.className }) };
  const watch = ctx.MMWatch;
  let source = null;
  watch.browse = { card: (i) => build(doc, ['article', { class: 'watch-card' }, ['a', { class: 'watch-card__link', href: '/title/' + i.ref },
    ['span', { class: 'watch-card__poster' }, ...(i.poster_url ? [['img', { src: i.poster_url }]] : []),
      ['span', { class: 'watch-card__title' }, i.title]], ['span', { class: 'watch-card__sub' }, 'Movie']]]) };
  watch.expand = {
    head: (id, title) => build(doc, ['div', { class: 'watch-row__head' }, ['h2', {}, title]]),
    row() {}, source: (id, make) => { source = () => make({ id }); },
  };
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
    doc, api, left, standing, win, went, source: () => source(),
    async strip(rows, over) {
      strip.last = Object.assign({ summary: {}, items: [], outage: '', lost: false, chip: null, rows }, over);
      strip.readers.forEach((fn) => fn(strip.last));
      await settle();
    },
    card: (n) => cards().filter((c) => c.getAttribute('data-asked') === 'movie-' + n)[0],
    fills: () => cards().map((c) => c.style['--fill']),
    greys: () => cards().map((c) => !!c.querySelector('.asked-grey')),
    links: () => cards().map((c) => c.querySelectorAll('a').map((a) => a.getAttribute('href'))),
    playable: () => cards().map((c) => c.classList.contains('is-playable')),
    news: () => cards().map((c) => !!c.querySelector('.asked-new')),
    bars: () => cards().filter((c) => c.querySelector('progress')).length,
    press(n) {
      const e = { type: 'click', button: 0, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
      const link = cards().filter((c) => c.getAttribute('data-asked') === 'movie-' + n)[0].querySelector('.watch-card__link');
      (link.listeners.click || []).forEach((fn) => fn(e));
      return e.defaultPrevented;
    },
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
  item(9, 'coming', { release_date: '2026-12-14', comes: 'Out 14\u00a0Dec' }), item(10, 'coming', { release_date: '2027-03-01', comes: 'At home from 1\u00a0Mar' }), item(11, 'coming'),
  item(13, 'downloading', { download_state: 'needs_attention' }),
];

const scenarios = {
  // What stands in Up next is left out of this row, and what this row holds leaves New in the library.
  async notTwice() {
    const answer = { items: [ready(1, 0), ready(2, 0), ready(3, 0)] };
    const some = load(answer, { upNext: ['movie-1'], recent: ['movie-2', 'movie-9'] });
    await settle();
    const recent = () => some.doc.querySelectorAll('[data-row-id="recent"] .watch-card__link').map((a) => a.getAttribute('data-title-ref'));
    const all = load(answer, { recent: ['movie-2', 'movie-3'] });
    await settle();
    return { asked: some.keys(), recent: recent(), emptied: [all.doc.querySelector('.watch-row__title').textContent, !!all.doc.querySelector('[data-row-id="recent"]')] };
  },

  // Of a title that only just arrived, what is still to come is no repeat of the lead's foot.
  async still_to_come() {
    const t = load({ items: [ready(1, 0), item(2, 'coming', { held_ref: 'show-2' })] }, { upNext: ['movie-1', 'show-2'], justAdded: true });
    await settle();
    return t.keys();
  },

  // The server is told what the page shows as arrived, and nothing of what is in progress.
  async asks_by_arrived() {
    const urls = [];
    for (const justAdded of [true, false]) {
      const t = load({ items: [] }, { upNext: ['movie-1', 'show-2'], justAdded });
      await settle();
      urls.push(t.api.url);
    }
    return urls;
  },

  // The focus does not go with a card that leaves New in the library.
  async recentFocus() {
    const at = async (held, focused) => {
      const t = load({ items: held.map((n) => ready(n, 0)) }, { recent: ['movie-1', 'movie-2', 'movie-3'] });
      t.doc.querySelectorAll('[data-row-id="recent"] .watch-card__link')[focused].focus();
      await settle();
      const to = t.doc.activeElement;
      return to.getAttribute('data-title-ref') || (to.closest('.asked-row') && to.className);
    };
    return { next: await at([2], 1), before: await at([2, 3], 1), none: await at([1, 2, 3], 1) };
  },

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
      row(6, 'placing', { percent: 100 }),
      coming(7, 38, 540),
      row(8, 'looking'),
      row(9, 'later', { out: '2026-12-14', comes: 'Out 14\u00a0Dec' }),
      row(10, 'finding'),
      row(13, 'getting', { percent: 12 }),
    ]);
    const rowNode = t.row();
    return { before, lines: t.lines(), fills: t.fills(), greys: t.greys(), playable: t.playable(), news: t.news(), bars: t.bars(), skeleton: !!t.q('.asked-skel'), after: rowNode.nextElementSibling.id,
      title: rowNode.querySelector('.watch-row__head').children[0].textContent, read: rowNode.querySelectorAll('.asked-state .sr-only').map((n) => n.textContent) };
  },
  async asked_now() {
    const t = load({ items: [ready(1, 3)] });
    await settle();
    await t.answer({ items: [item(2, 'queued'), ready(1, 3)] });
    t.doc.dispatchEvent({ type: 'mm:title-changed', detail: { ref: 'tmdb-movie-2', download_state: 'queued' } });
    await t.pass(0);
    return { keys: t.keys(), gets: t.api.gets };
  },
  // Shows that are only partly here with nothing more coming, on the row and in its "See all".
  async part_here() {
    const notes = ['3 of 6 episodes are ready', '3 of 10 episodes are ready', undefined];
    const t = load({ items: notes.map((note, i) => item(i + 1, 'ready', { kind: 'show', held_ref: 'show-' + (i + 1), play: '/watch/play/' + (i + 1), ready_note: note, started: i === 2 })) });
    await settle();
    await t.strip([]);
    const grid = t.doc.body.appendChild(build(t.doc, ['div', { class: 'watch-grid' }]));
    t.source().cards.forEach((c) => grid.appendChild(c));
    return { row: t.lines(), grid: grid.querySelectorAll('.asked-state__text').map((n) => n.textContent),
      read: t.card(2).querySelector('.asked-state .sr-only').textContent };
  },
  // The row and its "See all" both on the page as the strip answers, and as the row's own answer does.
  async grid_follows() {
    const t = load({ items: [item(2, 'queued', { kind: 'show', says: 'Not available yet' }), item(3, 'downloading')] });
    await settle();
    const grid = t.doc.body.appendChild(build(t.doc, ['div', { class: 'watch-grid' }]));
    t.source().cards.forEach((c) => grid.appendChild(c));
    const lines = () => grid.querySelectorAll('.asked-state__text').map((n) => n.textContent);
    await t.strip([row(2, 'looking', { kind: 'show', season: 1, ready: 3, of: 4 }), coming(3, 38, 540)]);
    const heard = { row: t.lines(), grid: lines() };
    // The film comes: the strip drops it and the row's own answer says it is there.
    await t.answer({ items: [ready(3, 0), item(2, 'queued', { kind: 'show' })] });
    await t.strip([row(2, 'looking', { kind: 'show', season: 1, ready: 3, of: 4 })]);
    await t.pass(6000);
    return { heard, after: { row: t.lines(), grid: lines() } };
  },
  async filling() {
    const t = load({ items: [item(2, 'downloading', { download_state: 'downloading' })] });
    await settle();
    await t.strip([coming(2, 38, 540)]);
    const first = t.card(2);
    first.querySelector('.watch-card__link').focus();
    await t.strip([coming(2, 80, 180)]);
    // The row's own answer comes round again.
    await t.answer({ items: [item(2, 'downloading', { download_state: 'downloading', download_pct: 79 })] });
    t.fire('mm:title-changed');
    await t.pass(6000);
    const gets = t.api.gets;
    await t.pass(3600000);
    return { same: t.card(2) === first, focused: first.contains(t.doc.activeElement), lines: t.lines(), fills: t.fills(), greys: t.greys(),
      polls: t.api.gets - gets, gets };
  },
  async press() {
    const t = load({ items: [ready(1, 0), item(2, 'downloading'), item(3, 'ready', { kind: 'show', held_ref: 'show-3', play: null })] });
    await settle();
    await t.strip([coming(2, 38, 540)]);
    return { taken: [t.press(1), t.press(2), t.press(3)], went: t.went, links: t.links() };
  },
  async partly() {
    // A film's card says the time; a season's says first how many of it play.
    const t = load({ items: [item(2, 'ready', { kind: 'show', held_ref: 'show-2', play: '/watch/play/21' })] });
    await settle();
    await t.strip([coming(2, 50, 1500, { kind: 'show', season: 1, ready: 3, of: 9 })]);
    const some = { lines: t.lines(), fills: t.fills(), greys: t.greys(), playable: t.playable() };
    // Stopped half way: what is there is ready.
    await t.strip([]);
    await t.pass(800); // past the colour's run to the top
    return { some, stopped: { lines: t.lines(), greys: t.greys(), playable: t.playable() } };
  },
  async unlisted() {
    const says = ['Looking for a copy', 'Not available yet', null];
    const t = load({ items: says.map((words, i) => item(20 + i, 'queued', { says: words })).concat(item(30, 'coming', { release_date: '2027-03-01', comes: 'At home from 1\u00a0Mar' })) });
    await settle();
    await t.strip([]);
    return t.lines();
  },
  async outage() {
    const t = load({ items: [item(2, 'downloading', { download_state: 'downloading' })] });
    await settle();
    const moving = [coming(2, 38, 540)];
    await t.strip(moving, { chip: { outage: 'no_space', stops: ['no_space'] } });
    const held = { lines: t.lines(), fills: t.fills(), going: t.card(2).classList.contains('is-going') };
    // Fetched all the same, only not filed.
    await t.strip(moving, { chip: { outage: 'filing', stops: [] } });
    const unfiled = t.lines();
    await t.strip([], { lost: true });
    return { held, unfiled, lost: t.lines() };
  },
  async text() {
    const t = load({ items: [ready(1, 0, { title: '<img src=x onerror=alert(1)>', poster_url: null }), item(2, 'coming', { says: '<b>x</b>', poster_url: null })] });
    await settle();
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
    await t.strip([coming(2, 90, 60)]);
    t.card(2).querySelector('.watch-card__link').focus();
    await t.answer({ items: [ready(2, 0), ready(1, 3)] });
    const at = t.api.gets;
    // The strip drops it: the row's own answer places it, lit where it now stands.
    await t.strip([]);
    await t.pass(6000);
    await t.pass(800); // past the colour's run to the top
    const out = { asked: t.api.gets - at, keys: t.keys(), lines: t.lines(), greys: t.greys(), playable: t.playable(), news: t.news(),
      focused: t.card(2).contains(t.doc.activeElement),
      lit: t.doc.querySelectorAll('.asked-arriving').map((c) => c.getAttribute('data-asked')), said: t.q('[role="status"]').textContent };
    await t.pass(2000);
    await t.strip([]);
    out.after = [t.doc.querySelectorAll('.asked-arriving').length, t.doc.querySelectorAll('.asked-sweep').length];
    return out;
  },
  async calm() {
    const t = load({ items: [item(2, 'downloading', { download_state: 'downloading' })] }, { reduced: true });
    await settle();
    await t.strip([coming(2, 90, 60)]);
    await t.answer({ items: [ready(2, 0)] });
    await t.strip([]);
    await t.pass(6000);
    return { lines: t.lines(), lit: t.doc.querySelectorAll('.asked-arriving, .asked-sweep').length };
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
