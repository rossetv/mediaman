// Runs the real watch/space.js and watch/keep.js against the fake DOM and a made-up server, and
// prints one scenario's outcome as JSON. Usage: node watch_space_harness.js <scenario> [arg]
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const GB = 1024 ** 3;

// What the browser reflects and the fake DOM does not.
Object.defineProperty(Node.prototype, 'inert', {
  get() { return this.hasAttribute('inert'); },
  set(on) { if (on) this.setAttribute('inert', ''); else this.removeAttribute('inert'); },
});
const classes = Object.getOwnPropertyDescriptor(Node.prototype, 'classList').get;
Object.defineProperty(Node.prototype, 'classList', {
  get() { return Object.assign(classes.call(this), { 0: this.className.split(/\s+/)[0] }); },
});
Object.defineProperty(Node.prototype, 'lastChild', { get() { return this.childNodes[this.childNodes.length - 1] || null; } });
Object.defineProperty(Node.prototype, 'offsetTop', { get() { return 0; } });
Node.prototype.scrollIntoView = function () {};
Node.prototype.scrollTo = function () {};
Node.prototype.focus = function () {
  if (!this.isConnected || this.closest('[inert]')) return;
  this.ownerDocument.activeElement = this;
};

function disk(key, over) {
  return { key, path: key, folders: [key], readable: true, reason: null, state: 'ok', held_by: null,
    total_bytes: 700 * GB, free_bytes: 25 * GB, keep_free_bytes: 20 * GB, above_keep_free_bytes: 5 * GB,
    reclaimable_bytes: 488 * GB, evictable_bytes: 488 * GB, available_bytes: 493 * GB, stays_bytes: 187 * GB, other_bytes: 0, ...over };
}

function stats(over) {
  const movies = disk('/media/movies');
  const tv = disk('/media/tv', { total_bytes: 938 * GB, free_bytes: 20 * GB, above_keep_free_bytes: 0, reclaimable_bytes: 701 * GB, evictable_bytes: 701 * GB });
  return {
    mode: 'on',
    storage: {
      configured: true, readable: true, level: '', would_be: false,
      total_bytes: 1638 * GB, total: '1.6 TB', free_bytes: 45 * GB, free: '45.0 GB', keep_free_bytes: 40 * GB, above_keep_free_bytes: 5 * GB,
      reclaimable_bytes: 1189 * GB, reclaimable: '1.2 TB', evictable_bytes: 1189 * GB, available_bytes: 1194 * GB, available: '1.2 TB',
      stays_bytes: 404 * GB, stays: '404 GB', other_bytes: 145 * GB,
      disks: [movies, tv],
      kinds: {
        movie: { size_bytes: 604 * GB, reclaimable_bytes: 488 * GB, titles: 35, kept: 8, reclaimable_titles: 23, arrived_today: 1, not_reclaimable: 3, disks: ['/media/movies'] },
        tv: { size_bytes: 716 * GB, reclaimable_bytes: 598 * GB, titles: 15, kept: 1, reclaimable_titles: 14, arrived_today: 0, not_reclaimable: 0, disks: ['/media/tv'] },
        anime: { size_bytes: 128 * GB, reclaimable_bytes: 103 * GB, titles: 7, kept: 1, reclaimable_titles: 6, arrived_today: 0, not_reclaimable: 0, disks: ['/media/tv'] },
        other: { size_bytes: 145 * GB, reclaimable_bytes: 0 },
      },
    },
    notices: [],
    foot: { state: 'idle', disk: null },
    last_evicted: { title: 'Windward', at: '2026-12-12T04:40:00+00:00', size_bytes: 20 * GB, keep_free_bytes: 20 * GB, for_title: null, keep_free_disk: '/media/movies' },
    show_storage: true,
    ...over,
  };
}

function lineItem(id, title, gb, over) {
  return { media_item_id: id, ref: 'movie-' + id, title, show_title: null, show_rating_key: null, season_number: null, kind: 'movie',
    size_bytes: gb * GB, size: gb + ' GB', poster_url: '', added_at: '2021-06-01T12:00:00+00:00', last_watched_at: '2023-11-20T12:00:00+00:00',
    untouched_at: '2023-11-20T12:00:00+00:00', after_season: null, status: 'reclaimable', reason: null, copy_found_at: null, next: false, ...over };
}

function reclaimable() {
  return {
    mode: 'on', would_be: false, summary: { titles: 43, bytes: 1189 * GB, size: '1.2 TB' },
    disks: [
      { key: '/media/movies', path: '/media/movies', state: 'ok', free_bytes: 25 * GB, reclaimable_bytes: 488 * GB, evictable_bytes: 488 * GB, titles: 23, more: 18,
        items: [lineItem('1', 'Brass Sparrow', 6), lineItem('2', 'Fourteen Summers', 9), lineItem('3', 'Midnight at the Orchard', 11, { last_watched_at: null })] },
      { key: '/media/tv', path: '/media/tv', state: 'ok', free_bytes: 20 * GB, reclaimable_bytes: 701 * GB, evictable_bytes: 701 * GB, titles: 20, more: 18,
        items: [lineItem('41', 'Dockside · Season 2', 11, { kind: 'tv', show_title: 'Dockside', ref: 'show-40' }),
          lineItem('42', 'Dockside · Season 1', 12, { kind: 'tv', show_title: 'Dockside', ref: 'show-40', after_season: 2 })] },
    ],
    not_reclaimable: [],
  };
}

function evictedRow(id, title, gb, at, over) {
  return { id, media_item_id: 'evicted-' + id, title, kind: 'movie', season_number: null, size_bytes: gb * GB, size: gb + ' GB', at, poster_url: '',
    last_watched_at: null, minutes_in: null, redownload: { title, tmdb_id: 6000 + id }, ...over };
}

function evicted() {
  return {
    mode: 'on', days: 7, keep_free_gb: 20, titles: 2, size_bytes: 35 * GB, size: '35 GB',
    groups: [
      { day: '2026-12-12', at: '2026-12-12T04:40:00+00:00', for_title: null, keep_free_disk: '/media/movies', size_bytes: 20 * GB, count: 1,
        items: [evictedRow(14, 'Windward', 20, '2026-12-12T04:40:00+00:00')] },
      { day: '2026-12-11', at: '2026-12-11T03:10:00+00:00', for_title: 'Quiet Engines', keep_free_disk: null, size_bytes: 15 * GB, count: 1,
        items: [evictedRow(16, 'Sundial', 15, '2026-12-11T03:10:00+00:00', { minutes_in: 41 })] },
    ],
  };
}

/* Answers as the real routes do. */
class Server {
  constructor() {
    this.stats = stats();
    this.recl = reclaimable();
    this.evicted = evicted();
    this.downloads = { items: [] };
    this.coming = []; // the evicted films and seasons on their way back, as /api/watch/again says them
    this.calls = [];
    this.fail = {}; // url part: { status, error }
    this.heavy = {}; // kind: the heaviest titles it lists
    this.question = null; // what the library holds as a Delete is pressed, when not what is listed
    this.holding = null; // url part: its asks are answered only once \`release\` is called
    this.held = [];
    this.deletes = []; // what each delete answers in turn: an error to refuse with, or nothing to go through
  }
  answer(url) {
    if (url.startsWith('/api/dashboard/delete-question?')) {
      const held = this.question;
      if (held) return { items: held, show_keep: null, partly: false };
      const of = decodeURIComponent(url.split('=')[1]);
      const item = Object.values(this.heavy).flat().find((i) => i.media_ids.includes(of));
      return { items: item ? item.media_ids.map((id, n) => ({ id, season: item.seasons ? n + 1 : null, bytes: item.size_bytes / item.media_ids.length, keep: null })) : [], show_keep: null, partly: false };
    }
    if (url === '/api/dashboard/stats') return this.stats;
    if (url.startsWith('/api/dashboard/reclaimable')) return this.recl;
    if (url === '/api/dashboard/evicted') return this.evicted;
    if (url === '/api/downloads') return this.downloads;
    if (url === '/api/users/me/notifications') return { email: null, ready: true, mail_ready: true, mail: null };
    if (url.startsWith('/api/watch/again?')) return { titles: this.coming };
    if (url.startsWith('/api/dashboard/heaviest')) {
      const k = /kind=(\w+)/.exec(url)[1];
      // One that shrank out of the heaviest is listed only when it is asked after.
      const items = (this.heavy[k] || []).filter((i) => String(i.media_item_id) !== this.outgrown || url.includes('&also=' + this.outgrown));
      return { kind: k, titles: this.heavyTitles || (url.includes('kind=tv') ? 15 : 35), items };
    }
    throw new Error('no route ' + url);
  }
  /* A kept title leaves its line and the figures; Undo puts it back. */
  keepOn(id, on) {
    const d = this.recl.disks.find((x) => x.items.some((it) => it.media_item_id === id) || (x.away && x.away.media_item_id === id));
    const by = on ? -1 : 1;
    if (on) { const i = d.items.findIndex((it) => it.media_item_id === id); d.away = d.items[i]; d.awayAt = i; d.items.splice(i, 1); }
    else d.items.splice(d.awayAt, 0, d.away);
    const bytes = by * d.away.size_bytes;
    this.recl.summary.bytes += bytes;
    this.recl.summary.titles += by;
    this.stats.storage.reclaimable_bytes += bytes;
    this.stats.storage.available_bytes += bytes;
  }
  request(method, url, body) {
    this.calls.push([method, url, body]);
    const failing = Object.keys(this.fail).find((k) => url.includes(k));
    if (failing) return Promise.reject(Object.assign(new Error('refused'), this.fail[failing]));
    if (method === 'GET') {
      const reply = () => JSON.parse(JSON.stringify(this.answer(url)));
      if (this.holding && url.includes(this.holding)) return new Promise((resolve) => this.held.push(() => resolve(reply())));
      return Promise.resolve(reply());
    }
    if (/^\/api\/media\/.+\/delete$/.test(url)) {
      const refusal = this.deletes.shift();
      // The server lists a title no longer once it is gone.
      if (refusal && refusal.unlisted) Object.keys(this.heavy).forEach((k) => { this.heavy[k] = this.heavy[k].slice(1); });
      if (refusal && refusal.outgrown) this.outgrown = url.split('/')[3];
      if (refusal && !refusal.ok) return Promise.reject(Object.assign(new Error('refused'), { name: 'APIError', data: {}, ...refusal }));
      if (this.heavyTitles) this.heavyTitles -= 1;
      return Promise.resolve(refusal || { ok: true });
    }
    const kept = /^\/api\/media\/(.+)\/(keep|unprotect)$/.exec(url);
    if (kept) this.keepOn(kept[1], kept[2] === 'keep');
    if (kept && kept[2] === 'keep') return Promise.resolve({ ok: true, keep: KEPT });
    // Either answer takes the disk's notice with it.
    const answered = { '/api/eviction/allow': 'limit', '/api/eviction/check-again': 'stopped' }[url];
    if (answered) this.stats.notices = this.stats.notices.filter((n) => n.kind !== answered || n.disk !== body.disk_key);
    if (url === '/api/eviction/allow') return Promise.resolve({ ok: true, disk: body.disk_key, allowed_bytes: 250 * GB, allowed_gb: 250 });
    if (url === '/api/eviction/check-again') return Promise.resolve({ ok: true, disk: body.disk_key, rise_bytes: this.rise });
    return Promise.resolve({ ok: true });
  }
}

const SEEN = { day: '2026-12-12', allowed_bytes: 0, allow_gb: 250 }; // what a limit notice was drawn with
const KEPT = { action: 'protected', execute_at: '2027-01-11T12:30:00+00:00', kept_at: '2026-12-12T12:30:00+00:00', days: 30, label: '30 days' };

function markup() {
  const pane = (id) => ['div', { class: 'space-pane', id: 'space-' + id, role: 'tabpanel' }];
  const tab = (id) => ['button', { class: 'space-tab', id: 'space-tab-' + id, 'data-space-tab': id }, id, ['span', { class: 'space-tab__count' }]];
  return [
    ['main', { id: 'main' },
      ['button', { class: 'space-meter', 'data-space-open': 'storage', id: 'meter', 'aria-busy': 'true' }],
      ['div', { class: 'watch-keep-menu', id: 'watch-keep-menu', role: 'menu' },
        ...['7', '30', '90'].map((d) => ['button', { class: 'watch-keep-menu__item', 'data-days': d }, d])]],
    ['div', { class: 'space', id: 'space' },
      ['div', { class: 'space__veil', 'data-space-close': '' }],
      ['section', { class: 'space__panel', role: 'dialog' },
        ['div', { class: 'space__grab' }],
        ['div', { class: 'space__tabs' }, ['span', { class: 'space__ink' }], tab('storage'), tab('reclaimable'), tab('evicted')],
        pane('storage'), pane('reclaimable'), pane('evicted'),
        ['footer', { class: 'space__foot' }, ['p', { id: 'space-rule', class: 'space__rule' }, ['span', { class: 'space__rule-say' }]]]],
      ['p', { id: 'space-live' }]],
  ];
}

// With motion on, the page animates as a browser does, and an animation ends when the test says.
let motion = false;
// The page's clock, and the animation frames a scenario steps itself when it holds them in `frames`.
let clock = 1000;
let frames = null;
const animations = [];
Node.prototype.animate = function animate() {
  const a = { done: false, onfinish: null, oncancel: null };
  a.cancel = () => { if (!a.done) { a.done = true; if (a.oncancel) a.oncancel(); } };
  a.finish = () => { if (!a.done) { a.done = true; if (a.onfinish) a.onfinish(); } };
  animations.push(a);
  return a;
};

async function page(setup = () => {}) {
  const doc = makeDocument();
  markup().forEach((m) => doc.body.appendChild(build(doc, m)));
  const $ = (id) => doc.getElementById(id);
  $('space').hidden = true;
  const server = new Server();
  setup(server);
  const toasts = [];
  const asked = [];
  const answers = [];
  const timers = [];
  const ready = [];
  // The figures above are of this day: "today at 04:40" would turn into "yesterday" with the clock.
  let pinned = Date.parse('2026-12-12T12:30:00+00:00');
  class PinnedDate extends Date {
    constructor(...args) { if (args.length) super(...args); else super(pinned); }
    static now() { return pinned; }
  }
  let layer = null;
  const address = {
    layer(def) { layer = def; },
    url: (_params, hash) => '#' + hash,
    push() {}, replace() {},
    close() { layer.close('pop'); },
    top: () => 'storage',
    location: () => ctx.location,
  };
  const ctx = {
    document: doc, console, JSON, Array, Object, String, Number, Math, Promise, WeakMap, Date: PinnedDate, performance: { now: () => clock }, parseInt, parseFloat, Error, RegExp, encodeURIComponent,
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].fn = null; },
    setInterval: () => 0, clearInterval() {},
    CustomEvent: class { constructor(type, init) { Object.assign(this, { type, ...init }); } },
    CSS: { escape: (s) => s },
    getComputedStyle: () => ({ getPropertyValue: () => '', display: 'block', transform: 'none', opacity: '1', position: 'static' }),
    URLSearchParams,
    DOMMatrix: class { constructor() { this.m41 = 0; this.m42 = 0; this.a = 1; } },
    removeEventListener() {},
    matchMedia: (q) => ({ matches: !(motion && /reduced-motion/.test(q)) }), // reduced motion unless a scenario asks for motion
    requestAnimationFrame: (fn) => (frames ? frames.push(fn) : fn(clock + 1e6)), cancelAnimationFrame() {},
    innerHeight: 900, innerWidth: 1280,
    location: { pathname: '/', search: '', hash: '' },
    UIFeedback: {
      toast: (message, opts) => { const t = { message, opts: opts || {} }; toasts.push(t); return t; }, dismiss() {}, dismissConfirm() {},
      // Each question is answered from `answers` in turn, yes when there is none left.
      confirm: (opts) => { asked.push(opts); return Promise.resolve(answers.length ? answers.shift() : true); },
    },
    addEventListener(type, fn) { if (type === 'load') ready.push(fn); },
  };
  ctx.window = ctx;
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  ctx.MM = { reauth: { run: (fn) => fn() }, api: { poll: (fn) => fn,
    get: (url) => server.request('GET', url), post: (url, body) => server.request('POST', url, body),
    postForm: (url, body) => server.request('FORM', url, body), messageOf: (e, f) => (e && e.message !== 'refused' ? e.message : f),
    APIError: class extends Error { constructor(error, message, status) { super(message); this.error = error; this.status = status; } } } };
  doc.readyState = 'interactive';
  vm.createContext(ctx);
  ctx.navigator = { platform: 'Linux' };
  const run = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx);
  run('modal-a11y.js');
  run('core/dom.js');
  run('watch/core.js');
  run('watch/address.js');
  address.name = ctx.MMWatch.address.name;
  address.path = ctx.MMWatch.address.path;
  ctx.MMWatch.address = address;
  ['watch/keep.js', 'watch/admin.js', 'watch/space.js'].forEach(run);
  ready.forEach((fn) => fn());
  await settle();
  const one = (sel) => doc.querySelector(sel);
  const all = (sel) => doc.querySelectorAll(sel);
  const p = {
    doc, ctx, server, toasts, asked, answers, $, one, all,
    async click(node) { click(doc, node); await settle(); },
    async open(name = 'storage') { await p.click($('meter')); if (name !== 'storage') await p.click($('space-tab-' + name)); },
    /* Let the timers that are due after *ms* run, as time passing would. */
    /* The clock moves on by *ms*, and the timers due by then run. */
    async later(ms) { pinned += ms; await p.run(ms); },
    /* How long the timers still waiting wait. */
    waits: () => timers.filter((t) => t.fn).map((t) => t.ms),
    async run(ms) { timers.filter((t) => t.fn && t.ms <= ms).forEach((t) => { const fn = t.fn; t.fn = null; fn(); }); await settle(); },
    /* Every animation that is running comes to its end, as the time for it passing would. */
    async finishAnimations() { animations.splice(0).forEach((a) => a.finish()); await settle(); },
    async refresh() { doc.dispatchEvent({ type: 'mm:watch-admin', detail: { phase: 'done' } }); await p.run(150); },
    text: (sel) => (one(sel) ? one(sel).textContent.replace(/ /g, ' ') : null),
    line: (key) => all('[data-line="' + key + '"] .space-item').filter((li) => !li.inert).map((li) => li.querySelector('.space-item__title').textContent.replace(/ /g, ' ')),
    evictedRows: () => all('#space-evicted .space-item').filter((li) => !li.inert).map((li) => li.querySelector('.space-item__title').textContent.replace(/\u00a0/g, ' ')),
    posts: () => server.calls.filter((c) => c[0] !== 'GET'),
    notices: (pane) => all('#space-' + pane + ' .space-notice').filter((n) => !n.inert).map((n) => n.textContent.replace(/ /g, ' ')),
    last: () => toasts[toasts.length - 1],
  };
  return p;
}

const shape = (n) => (n.nodeType === 3 ? n.textContent : [n.tagName.toLowerCase(), n.getAttribute('class') || '',
  n.getAttribute('aria-label') || n.getAttribute('href') || '', ['--held', '--used'].filter((k) => n.style[k] !== undefined).map((k) => k + ':' + n.style[k]).join(' '),
  ...n.childNodes.map(shape)]);

async function stoppedDisk(rise) {
  const p = await page((s) => {
    const tv = s.stats.storage.disks[1];
    Object.assign(tv, { state: 'stopped', held_by: 'stopped', reclaimable_bytes: 0 });
    Object.assign(s.stats.storage, { reclaimable_bytes: 488 * GB, available_bytes: 493 * GB });
    s.stats.storage.kinds.tv.reclaimable_bytes = 0;
    s.stats.storage.kinds.anime.reclaimable_bytes = 0;
    s.stats.notices = [{ kind: 'stopped', tabs: ['storage'], disk: '/media/tv', title: 'Dockside · Season 2', reason: 'no_rise', waiting: ['Brightwater · Season 2'] }];
    s.stats.foot = { state: 'stopped', disk: '/media/tv' };
  });
  p.server.rise = rise;
  await p.open();
  const before = p.notices('storage');
  p.server.fail['/api/eviction/check-again'] = { status: 409, error: 'not_stopped' };
  await p.click(p.one('[data-act="check"]'));
  const refused = p.last().message;
  delete p.server.fail['/api/eviction/check-again'];
  await p.click(p.one('[data-act="check"]'));
  return {
    line: p.text('.space-fig__one.is-on .space-fig__line'),
    room: p.text('.space-stat[data-part="room"]'),
    tv: p.text('.space-cat[data-k="tv"] .space-cat__size'),
    disk: p.text('[data-disk="/media/tv"] .space-disk__free'),
    before, refused,
    posted: p.posts().map((c) => [c[1], c[2]]),
    after: p.notices('storage'),
  };
}

async function allowing(givenUp) {
  const p = await page((s) => {
    s.stats.notices = [{ kind: 'limit', tabs: ['storage'], disk: '/media/tv', title: 'The Hollow Archive', need_bytes: 262 * GB, allow_gb: 250, seen: SEEN }];
  });
  const asked = [];
  p.ctx.MM.reauth = { run: (fn, words) => {
    asked.push(words);
    return givenUp ? Promise.reject(new p.ctx.MM.api.APIError('reauth_cancelled', 'Cancelled', 0)) : fn();
  } };
  await p.open();
  const before = p.notices('storage');
  await p.click(p.one('[data-act="allow"]'));
  await settled(p);
  return { asked, before, posted: p.posts().length, after: p.notices('storage'), toasts: p.toasts.map((t) => t.message) };
}

const scenarios = {
  // The figures do not come at first, with the panel closed.
  async meterMissed() {
    const p = await page((s) => { s.fail['/api/dashboard/stats'] = { status: 503 }; });
    const m = p.$('meter');
    const asks = () => p.server.calls.filter((c) => c[1] === '/api/dashboard/stats').length;
    const next = () => p.waits().filter((ms) => ms >= 2000);
    const look = () => [m.className, m.getAttribute('aria-busy'), asks(), next()];
    const out = { missed: [look()] };
    for (const ms of [2000, 5000, 15000, 60000]) { await p.run(ms); out.missed.push(look()); }
    p.doc.visibilityState = 'hidden';
    await p.run(60000);
    out.hidden = look();
    p.server.fail = {};
    p.doc.visibilityState = 'visible';
    p.doc.dispatchEvent({ type: 'visibilitychange' });
    await settle();
    out.came = look();
    out.words = p.text('#meter');
    return out;
  },

  // Kept figures come first, then the newest; then a delete the first answer does not show yet;
  // then none that can be told.
  async meterFollows() {
    const p = await page((s) => { s.stats.reading = true; });
    const asks = () => p.server.calls.filter((c) => c[1] === '/api/dashboard/stats').length;
    const look = () => [p.text('#meter'), p.doc.documentElement.classList.contains('has-old-figures'), asks(), p.waits().filter((ms) => ms >= 2000)];
    const tell = (free, reading, outdated) => Object.assign(p.server.stats, { reading, outdated }) && (p.server.stats.storage.available_bytes = free * 1024 ** 3);
    const out = { kept: look() };
    tell(500, false, false);
    await p.run(2000);
    out.newest = look();
    tell(500, true, true);
    p.doc.dispatchEvent({ type: 'mm:watch-admin', detail: { phase: 'done', action: 'delete', id: 'a' } });
    await p.run(1000);
    out.pressed = look();
    tell(600, false, false);
    await p.run(2000);
    out.shown = look();
    p.server.fail['/api/dashboard/stats'] = { status: 503 };
    p.doc.dispatchEvent({ type: 'mm:watch-admin', detail: { phase: 'done', action: 'keep', id: 'b' } });
    await p.run(1000);
    out.silent = look();
    return out;
  },

  // The lines that join their parts with a dot, as they are drawn: no-break spaces left in.
  async dotLines() {
    const p = await page();
    await p.open();
    const raw = (sel) => p.all(sel).filter((n) => !n.inert).map((n) => n.textContent);
    const out = { kinds: raw('.space-cat > span > small'), disks: raw('.space-disk__free') };
    await p.click(p.$('.space-cat[data-k="movie"]'));
    out.kindLine = raw('.space-fig__one.is-on .space-fig__line');
    await p.open('reclaimable');
    out.diskLines = raw('#space-reclaimable [data-dline]');
    out.rows = raw('#space-reclaimable .space-item__when, #space-reclaimable .space-item__text > small');
    await p.open('evicted');
    out.evictedHead = raw('#space-evicted [data-evicted-head]');
    out.evictedRows = raw('#space-evicted .space-item__when');
    out.groupHeads = raw('#space-evicted .space-group');
    return out;
  },

  async figures() {
    const p = await page();
    await p.open();
    return {
      meter: p.text('#meter'),
      big: p.text('.space-fig__one.is-on .space-fig__n'),
      line: p.text('.space-fig__one.is-on .space-fig__line'),
      stats: p.all('.space-stat').map((s) => s.textContent),
      rule: p.text('#space-rule'),
      last: p.text('.space-after'),
    };
  },

  // With Plex not set up the pane says so and sends an admin to set it up.
  async plexNotSetUp() {
    const p = await page((s) => { s.stats.show_storage = false; });
    await p.open();
    const link = p.all('.space-empty a')[0];
    return { words: p.text('.space-empty p'), link: link && [link.textContent, link.href] };
  },

  // The line that says what makes up the figure, with free space under what the disks keep free.
  async leaving() {
    const p = await page((s) => { s.stats.storage.leaving_bytes = 12 * GB; });
    await p.open();
    return { stats: p.all('.space-stat').map((s) => s.textContent) };
  },

  async shortOfKeepFree() {
    const p = await page((s) => {
      Object.assign(s.stats.storage, { above_keep_free_bytes: 0, short_of_keep_free_bytes: 15 * GB, reclaimable_bytes: 40 * GB, keep_free_bytes: 20 * GB, disks: [s.stats.storage.disks[0]] });
    });
    await p.open();
    return { line: p.text('.space-fig__one.is-on .space-fig__line') };
  },

  // The line's parts, for the cases where the parts and the total round apart (sizes in GB).
  async partsRound() {
    const out = {};
    const TB = 1024;
    const cases = {
      a: [100.2, 100.45, 0], b: [60.2, 90.4, 0], gb: [10.04, 10.04, 0],
      tb: [500.3, 499.9, 0], pb: [600 * TB, 500 * TB, 0],
      chip: [5, 1.16 * TB, 0], chip2: [100.2, 100.45, 0], spareTB: [15, 1.2 * TB, 0],
      shortTB: [0, 1.2 * TB, 15], tinyShort: [0.6, 0.04, 0.005], tinySpare: [0.04, 40, 0],
      mixed: [5, 40, 15], mixedRound: [10.04, 20.04, 5.04], noAbove: [0, 40.04, 15.04],
    };
    for (const [name, [above, room, short]] of Object.entries(cases)) {
      const p = await page((s) => {
        Object.assign(s.stats.storage, { above_keep_free_bytes: above * GB, short_of_keep_free_bytes: short * GB, reclaimable_bytes: room * GB, keep_free_bytes: 20 * GB, available_bytes: (above + room - short) * GB, disks: [s.stats.storage.disks[0]] });
      });
      await p.open();
      out[name] = p.text('.space-fig__one.is-on .space-fig__line');
    }
    return out;
  },

  // The line beside the Reclaimable chip over boundary sizes and a seeded spread (sizes in GB).
  async lineSweep() {
    const TB = 1024;
    let seed = 7;
    const rnd = () => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648; };
    const sizes = [0, 0.004, 0.04, 0.6, 5, 15, 99.95, 100.45, 999.5, 1000, 1.17 * TB, 600 * TB];
    const cases = [];
    for (const a of sizes) for (const r of sizes) cases.push([a, r, 0], [a, r, 15]);
    for (let i = 0; i < 40; i++) cases.push([rnd() * 3000 * rnd(), rnd() * 3000 * rnd(), rnd() < 0.5 ? 0 : rnd() * 50]);
    const out = [];
    for (const [above, room, short] of cases) {
      const p = await page((s) => {
        Object.assign(s.stats.storage, { above_keep_free_bytes: above * GB, short_of_keep_free_bytes: short * GB, reclaimable_bytes: room * GB, keep_free_bytes: 20 * GB, available_bytes: (above + room - short) * GB, disks: [s.stats.storage.disks[0]] });
      });
      await p.open();
      out.push({
        above, room, short,
        line: p.text('.space-fig__one.is-on .space-fig__line'),
        chip: p.text('.space-stat[data-part="room"] .space-count'),
      });
    }
    return out;
  },

  // The foot's last eviction names the keep-free amount it was made under, or none when unknown.
  async lastEvictedFoot() {
    const words = async (over) => {
      const p = await page((s) => { Object.assign(s.stats.last_evicted, over); });
      await p.open();
      return p.text('.space-after');
    };
    return { stored: await words({ keep_free_bytes: 30 * GB }), unknown: await words({ keep_free_bytes: null }) };
  },

  // An older date keeps its day and month together, in the foot's sentence and a group's head.
  async olderDates() {
    const p = await page((s) => {
      s.stats.last_evicted.at = '2026-12-08T04:40:00+00:00';
      s.evicted.groups[0].at = '2026-12-08T04:40:00+00:00';
    });
    await p.open();
    const foot = p.$('.space-after').textContent;
    await p.open('evicted');
    return { foot, head: p.$('#space-evicted .space-group b').textContent };
  },

  // What each evicted group says the room was for: the keep-free amount is the one it was made under.
  async groupHeads() {
    const p = await page((s) => {
      s.evicted.groups[0].keep_free_bytes = 20 * GB;
      s.evicted.groups.push({ ...s.evicted.groups[0], day: '2026-12-10', keep_free_bytes: null, keep_free_disk: '/media/tv' });
    });
    await p.open('evicted');
    return { heads: p.all('#space-evicted .space-group').map((h) => h.textContent.replace(/\u00a0/g, ' ')) };
  },

  async idle() {
    const p = await page((s) => {
      s.stats.mode = 'off';
      Object.assign(s.stats.storage, { would_be: true, available_bytes: 45 * GB });
      s.stats.notices = [{ kind: 'off', tabs: ['storage', 'reclaimable'] }];
      s.stats.foot = { state: 'off', disk: null };
    });
    await p.open();
    return {
      label: p.$('meter').getAttribute('aria-label'),
      line: p.text('.space-fig__one.is-on .space-fig__line'),
      room: p.text('.space-stat[data-part="room"]'),
      movies: p.text('.space-cat[data-k="movie"] .space-cat__size'),
      notice: p.notices('storage'),
      rule: p.text('#space-rule'),
    };
  },

  async noFolder() {
    const words = async (libraries) => {
      const p = await page((s) => { s.stats.notices = [{ kind: 'no_folder', tabs: ['storage'], libraries }]; });
      await p.open();
      return p.notices('storage')[0];
    };
    return {
      one: await words([{ id: '3', kind: 'movie' }]),
      two: await words([{ id: '3', kind: 'tv' }, { id: '4', kind: null }]),
    };
  },

  async otherServer() {
    const p = await page((s) => { s.stats.notices = [{ kind: 'plex_server', tabs: ['storage'], reason: 'Plex is another server.' }]; });
    await p.open();
    return p.notices('storage');
  },

  async held() { return stoppedDisk(null); },

  async heldThenRose() { return stoppedDisk(11 * GB); },

  async heldWaiting() {
    const waiting = async (titles) => {
      const p = await page((s) => {
        s.stats.notices = [{ kind: 'stopped', tabs: ['storage'], disk: '/media/tv', title: 'Dockside · Season 2', reason: 'no_rise', waiting: titles }];
      });
      await p.open();
      return p.notices('storage')[0];
    };
    return { none: await waiting([]), one: await waiting(['Brightwater · Season 2']),
      many: await waiting(['A', 'B', 'C', 'D']) };
  },
  // A limit a new day covers, and one it does not.
  async limitWords() {
    const said = async (goesOn, left, need = 60) => {
      const p = await page((s) => {
        s.stats.notices = [{ kind: 'limit', tabs: ['storage'], disk: '/media/tv', title: 'The Hollow Archive', need_bytes: need * GB, allow_gb: 250, goes_on: goesOn, left_bytes: left * GB }];
      });
      await p.open();
      return p.notices('storage')[0];
    };
    return { on: await said(true, 12), held: await said(false, 12, 262), spent: await said(true, 0), short: await said(true, 12, 5) };
  },

  // A download waiting on a disk that today's limit also holds, so nothing there counts as
  // reclaimable for now.
  async waitingWhileHeld() {
    const p = await page((s) => {
      Object.assign(s.stats.storage.disks[1], { held_by: 'limit', reclaimable_bytes: 0 });
      s.stats.notices = [{ kind: 'waiting', tabs: ['storage'], disk: s.stats.storage.disks[1].key, name: 'TV & Anime', title: 'The Hollow Archive', need_bytes: 33 * GB }];
    });
    await p.open();
    return p.notices('storage')[0];
  },

  async allowConfirmed() { return allowing(false); },
  async allowGivenUp() { return allowing(true); },

  async allow() {
    const p = await page((s) => {
      s.stats.notices = [{ kind: 'limit', tabs: ['storage'], disk: '/media/tv', title: 'The Hollow Archive', need_bytes: 262 * GB, allow_gb: 250, seen: SEEN }];
    });
    await p.open();
    const before = p.notices('storage');
    await p.click(p.one('[data-act="allow"]'));
    p.server.stats.notices = [];
    await p.refresh();
    return { before, posted: p.posts().map((c) => [c[1], c[2]]), after: p.notices('storage') };
  },

  // The figures that come after the press are still those from before it, its notice included.
  async allowOutdated() {
    const old = { kind: 'limit', tabs: ['storage'], disk: '/media/tv', title: 'The Hollow Archive', need_bytes: 262 * GB, allow_gb: 250, seen: SEEN };
    const p = await page((s) => { s.stats.notices = [old]; });
    await p.open();
    Object.defineProperty(p.server.stats, 'notices', { enumerable: true, configurable: true, get: () => [old], set() {} });
    Object.assign(p.server.stats, { reading: true, outdated: true });
    const said = [];
    const press = async () => { const b = p.one('[data-act="allow"]'); if (b) await p.click(b); said.push(p.notices('storage')); };
    await press();
    await press();
    await p.run(2000);
    await press();
    Object.defineProperty(p.server.stats, 'notices', { enumerable: true, value: [] });
    Object.assign(p.server.stats, { reading: false, outdated: false });
    await p.run(2000);
    await press();
    return { said, posted: p.posts().length };
  },

  // The server allows nothing, as more was allowed since the notice was drawn.
  async allowRefused() {
    const refused = async (held) => {
      const p = await page((s) => {
        s.stats.notices = [{ kind: 'limit', tabs: ['storage'], disk: '/media/tv', title: 'The Hollow Archive', need_bytes: 262 * GB, allow_gb: 250, seen: SEEN }];
      });
      await p.open();
      const now = { ...SEEN, allowed_bytes: 250 * GB, allow_gb: 500 };
      p.server.fail['/api/eviction/allow'] = { status: 409, error: 'limit_changed', message: 'Nothing was allowed.', data: { held, seen: now } };
      if (held) p.server.fail['/api/dashboard'] = { status: 500 }; else p.server.stats.notices = [];
      await p.click(p.one('[data-act="allow"]'));
      const out = { notices: p.notices('storage'), toasts: p.toasts.map((t) => t.message) };
      p.server.fail = {};
      const b = p.one('[data-act="allow"]');
      if (b) await p.click(b);
      out.sent = p.posts().map((c) => c[2].seen.allowed_bytes / GB);
      return out;
    };
    return { held: await refused(true), free: await refused(false) };
  },

  // What the open panel asks for while nobody touches it, and while its tab is out of sight.
  async quietPanel() {
    const p = await page();
    await p.open();
    const during = async (go) => { const n = p.server.calls.length; await go(); return [...new Set(p.server.calls.slice(n).map((c) => c[1].split('?')[0].replace('/api/dashboard/', '')))].sort(); };
    const out = { idle: await during(async () => { await p.later(15000); await p.later(15000); }) };
    p.server.stats.reading = true;
    out.reading = await during(async () => { await p.later(15000); await p.later(2000); });
    Object.assign(p.server.stats, { reading: false, lines: 7 });
    out.changed = await during(() => p.later(2000));
    p.doc.visibilityState = 'hidden';
    p.server.stats.lines = 8;
    out.hidden = await during(async () => { await p.later(60000); await p.later(60000); });
    out.seen = await during(async () => {
      p.doc.visibilityState = 'visible';
      p.doc.dispatchEvent({ type: 'visibilitychange' });
      await settle();
    });
    // A list from before the reading that was on its way, which the figures already show.
    p.server.recl.reading = true;
    p.server.stats.lines = 9;
    await p.later(15000);
    delete p.server.recl.reading;
    out.behind = await during(() => p.later(15000));
    out.caughtUp = await during(() => p.later(15000));
    return out;
  },

  async keep() {
    const p = await page();
    await p.open('reclaimable');
    const before = p.line('/media/movies');
    const trigger = p.one('[data-space-keep="1"]');
    await p.click(trigger);
    await p.click(p.one('#watch-keep-menu [data-days="30"]'));
    const kept = { line: p.line('/media/movies'), head: p.text('#space-reclaimable .space-list-head small'), meter: p.text('#meter'), toast: p.last().message };
    const undo = p.last().opts.action;
    undo.onClick();
    await p.run(0);
    return { before, kept, undone: p.line('/media/movies'), head: p.text('#space-reclaimable .space-list-head small'), posts: p.posts().map((c) => [c[0], c[1], c[2]]), toast: p.last().message };
  },

  async keepUndoGivenUp() {
    const p = await page();
    await p.open('reclaimable');
    await p.click(p.one('[data-space-keep="1"]'));
    await p.click(p.one('#watch-keep-menu [data-days="30"]'));
    const kept = p.line('/media/movies');
    const asked = [];
    p.ctx.MM.reauth = { run: (fn, words) => {
      asked.push(words.what);
      return Promise.reject(new p.ctx.MM.api.APIError('reauth_cancelled', 'Cancelled', 0));
    } };
    const told = p.toasts.length;
    p.last().opts.action.onClick();
    await p.run(1000);
    return { asked, kept, after: p.line('/media/movies'), told: p.toasts.length - told, posts: p.posts().length };
  },

  // Undo pressed once the figures of the Keep have come: the focus goes back to the title's Keep.
  async undoLater() {
    const p = await page();
    await p.open('reclaimable');
    await p.click(p.one('[data-space-keep="1"]'));
    await p.click(p.one('#watch-keep-menu [data-days="30"]'));
    await p.run(1000);
    p.last().opts.action.onClick();
    const now = () => [p.doc.activeElement.getAttribute('data-space-keep'), p.doc.activeElement.isConnected];
    const atOnce = now();
    await settle();
    await p.run(1000);
    return { atOnce, after: now(), line: p.line('/media/movies') };
  },

  async line() {
    const p = await page((s) => {
      s.stats.notices = [{ kind: 'making_room', tabs: ['storage', 'reclaimable'], disk: '/media/tv', title: 'Brightwater · Season 2', need_bytes: 41 * GB, evicted: 0, freed_bytes: 0, since: '2026-12-12T12:13:00+00:00' }];
    });
    await p.open('reclaimable');
    const front = p.text('[data-line="/media/tv"] .space-item .space-item__when');
    const next = p.text('[data-line="/media/movies"] .space-item .space-item__when');
    const s = p.server;
    s.recl.disks[1].items.shift();
    s.stats.notices[0] = { ...s.stats.notices[0], evicted: 1, freed_bytes: 11 * GB };
    s.evicted.groups.unshift({ day: '2026-12-12', at: '2026-12-12T12:13:00+00:00', for_title: 'Brightwater · Season 2', keep_free_disk: null, size_bytes: 11 * GB, count: 1,
      items: [evictedRow(30, 'Dockside · Season 2', 11, '2026-12-12T12:13:00+00:00', { kind: 'tv', redownload: { title: 'Dockside · Season 2', tvdb_id: 7, season_number: 2 } })] });
    await p.refresh();
    const mid = { line: p.line('/media/tv'), notice: p.notices('reclaimable'), rawNotice: p.all('#space-reclaimable .space-notice').filter((n) => !n.inert).map((n) => n.textContent), count: p.text('#space-tab-evicted .space-tab__count') };
    s.stats.notices = [];
    await p.refresh();
    const done = p.notices('reclaimable');
    await p.click(p.$('space-tab-evicted'));
    return { front, next, more: p.text('.space-more-line .space-more'), mid, done, rows: p.evictedRows(), countAfter: p.text('#space-tab-evicted .space-tab__count') };
  },

  // Where eviction cannot run, nothing is next to go: only a disk that can evict has a front.
  async nextOnStuckDisks() {
    const tagged = async (heldBy) => {
      const p = await page((s) => { Object.assign(s.stats.storage.disks[1], { held_by: heldBy, reclaimable_bytes: 0 }); });
      await p.open('reclaimable');
      return { movies: p.all('[data-line="/media/movies"] .space-next').length, tv: p.all('[data-line="/media/tv"] .space-next').length };
    };
    return { none: await tagged(null), untrusted: await tagged('untrusted'), stopped: await tagged('stopped'), limit: await tagged('limit') };
  },

  async again() {
    const p = await page();
    await p.open('evicted');
    const button = () => p.one('#space-evicted .space-item[data-id="14"] .space-go');
    await p.click(button());
    const steps = [button().textContent];
    const asked = p.posts().map((c) => [c[1], c[2]]);
    const toast = p.last().message;
    // The server drops the row once it is asked for again; it stays while it comes back.
    p.server.evicted.groups.shift();
    p.server.coming = [{ tmdb_id: 6014, tvdb_id: null, season: null, step: 'queued', pct: null }];
    p.server.downloads = { items: [{ key: 'movie-6014', kind: 'film', title: 'Windward', state: 'downloading', percent: 40 }] };
    await p.run(2000);
    steps.push(button().textContent);
    // The download gone without the title being back is not Ready.
    p.server.downloads = { items: [] };
    await p.run(2000);
    steps.push(button().textContent);
    p.server.coming = [];
    await p.run(2000);
    steps.push(button().textContent, p.last().message);
    await p.run(1300);
    steps.push(button().textContent, button().getAttribute('aria-label'));
    const during = p.evictedRows();
    await p.run(1400);
    const followed = [...new Set(p.server.calls.filter((c) => c[1].startsWith('/api/watch/again')).map((c) => c[1]))];
    return { steps, asked, toast, during, after: p.evictedRows(), followed };
  },

  /* A title that does not come back is asked after often for a while, then at the usual pace. */
  async againLong() {
    const p = await page();
    await p.open('evicted');
    p.server.coming = [{ tmdb_id: 6014, tvdb_id: null, season: null, step: 'queued', pct: null }];
    await p.click(p.one('#space-evicted .space-item[data-id="14"] .space-go'));
    const soon = p.waits();
    for (let i = 0; i < 200; i++) await p.later(2000);
    const late = p.waits();
    const asked = p.server.calls.length;
    await p.later(15000);
    return { soon, late, askedLate: p.server.calls.slice(asked).map((c) => c[1]).some((u) => u.startsWith('/api/watch/again')),
      button: p.text('#space-evicted .space-item[data-id="14"] .space-go') };
  },

  /* A title an admin deleted after it was asked for again leaves the list, unannounced. */
  async againGone() {
    const p = await page();
    await p.open('evicted');
    await p.click(p.one('#space-evicted .space-item[data-id="14"] .space-go'));
    p.server.evicted.groups.shift();
    p.server.coming = [{ tmdb_id: 6014, tvdb_id: null, season: null, step: 'gone', pct: null }];
    await p.run(2000);
    const asked = p.server.calls.length;
    await p.run(15000);
    return { rows: p.evictedRows(), toast: p.last().message,
      askedAfter: p.server.calls.slice(asked).some((c) => c[1].startsWith('/api/watch/again')) };
  },

  async againRefused() {
    const p = await page((s) => { s.fail['/api/media/redownload'] = { status: 403 }; });
    await p.open('evicted');
    await p.click(p.one('#space-evicted .space-item[data-id="14"] .space-go'));
    return { button: p.text('#space-evicted .space-item[data-id="14"] .space-go'), toast: p.last().opts.variant };
  },
};

/* The storage panel as it stands: how many layers there are, which one shows and what its header says. */
function stage(p) {
  const layers = p.all('.space-stage .space-layer');
  const shown = layers.filter((l) => !l.classList.contains('is-off'));
  const link = p.one('.space-stage .space-layer:not(.is-off) .space-all');
  return {
    layers: layers.length, shown: shown.map((l) => l.getAttribute('data-layer')), swaps: p.all('.space-layer.is-swap').length,
    heavy: p.all('.space-stage .space-layer:not(.is-off) .space-heavy').length,
    link: link ? link.textContent : null,
    title: p.text('.space-stage .space-layer:not(.is-off) .space-back-line > span'),
    fig: p.text('.space-fig__one.is-on .space-fig__n'),
  };
}

const pick = (p, k) => p.click(p.one('.space-seg[data-k="' + k + '"]'));

async function settled(p) {
  await p.finishAnimations();
  await p.run(1000);
  await p.finishAnimations();
}

scenarios.fastKindChanges = async () => {
  motion = true;
  const out = {};
  for (const [name, path] of [['abc', ['other', 'tv']], ['aba', ['other', 'movie']]]) {
    const p = await page();
    await p.open();
    await p.click(p.one('.space-cat[data-k="movie"]'));
    await settled(p);
    for (const k of path) await pick(p, k);
    await settled(p);
    out[name] = stage(p);
  }
  const p = await page();
  await p.open();
  await p.click(p.one('.space-cat[data-k="movie"]'));
  await p.click(p.one('.space-layer:not(.is-off) .space-back'));
  await p.click(p.one('.space-cat[data-k="tv"]'));
  await settled(p);
  out.inBackIn = stage(p);
  return out;
};

/* Three kinds chosen one after another before any roll has ended: the figures in the clip each time. */
scenarios.closeFigures = async () => {
  motion = true;
  const p = await page();
  await p.open();
  await p.click(p.one('.space-cat[data-k="movie"]'));
  await settled(p);
  const figs = () => p.all('.space-fig > .space-fig__one').map((f) => f.textContent);
  const seen = [];
  for (const k of ['anime', 'tv', 'other']) {
    await pick(p, k);
    seen.push(figs());
  }
  await settled(p);
  return { seen, end: figs() };
};

scenarios.countedFigure = async () => {
  motion = true;
  const p = await page();
  await p.open();
  await p.click(p.one('.space-cat[data-k="movie"]'));
  await settled(p);
  // A refresh counts the open kind's Stays to a new amount ...
  p.server.stats.storage.kinds.movie.reclaimable_bytes = 484 * GB;
  await p.refresh();
  await settled(p);
  const counted = p.text('.space-stat[data-part="stays"] .space-count');
  // ... and the next kind has the amount it showed before the count.
  p.server.stats.storage.kinds.tv.reclaimable_bytes = 600 * GB;
  await p.refresh();
  await pick(p, 'tv');
  await settled(p);
  return { counted, stays: p.text('.space-stat[data-part="stays"] .space-count') };
};

/* Deleting a title from a kind's list, with the server's guards answering as they do. */
const heavyItem = (id, title, over) => ({ media_item_id: id, ref: 'movie-' + id, title, kind: 'movie', size_bytes: 40 * GB, tag: 'reclaimable',
  last_watched_at: null, poster_url: '', media_ids: [String(id)], seasons: 0, ...over });
const REAUTH = { status: 403, error: 'reauth_required', data: { reauth_required: true }, message: 'Enter your password again.' };
const PLAYING = { status: 409, error: 'playing', data: { playing: true }, message: 'Sundial is playing now. Delete it anyway?' };

async function deleting({ replies, answer, items, question, reauth = 'ok', kind = 'movie' }) {
  const p = await page((s) => {
    s.heavy[kind] = items || [heavyItem(1, 'Sundial'), heavyItem(2, 'Windward')];
    s.deletes = replies;
    // The keep of the film, at each ask.
    if (question) Object.defineProperty(s, 'question', { get: () => [{ id: '1', season: null, bytes: 40 * GB, keep: question.length > 1 ? question.shift() : question[0] }] });
  });
  const prompts = [];
  if (reauth) {
    p.ctx.MM.reauth = { run: (fn, words) => fn().catch((err) => {
      if (!err.data || !err.data.reauth_required) throw err;
      prompts.push(words);
      if (reauth === 'cancel') throw new p.ctx.MM.api.APIError('reauth_cancelled', 'Cancelled', 0);
      return fn();
    }) };
  }
  p.answers.push(...(answer || []));
  await p.open();
  await p.click(p.one('.space-cat[data-k="' + kind + '"]'));
  await settled(p);
  p.one('.space-heavy__del').focus(); // as the dialog gives it back in a browser
  await p.click(p.one('.space-heavy__del'));
  await settled(p);
  await settled(p);
  const rows = () => p.all('.space-layer:not(.is-off) .space-heavy__row b').map((b) => b.textContent);
  return {
    posts: p.posts().filter((c) => c[1].endsWith('/delete')), prompts, asked: p.asked.map((a) => [a.title, a.body, a.confirmLabel, a.confirmVariant]),
    toasts: p.toasts.map((t) => t.message), rows: rows(), dimmed: p.all('.space-heavy__slot.is-deleting').length,
    focus: (rowIn(p) || { textContent: p.doc.activeElement.className }).textContent,
  };
}

/* The title in whose row the focus is, where that row is still in the list. */
function rowIn(p) {
  return p.all('.space-layer:not(.is-off) .space-heavy__slot').filter((x) => x.contains(p.doc.activeElement)).map((x) => x.querySelector('.space-heavy__row b'))[0];
}

scenarios.deleteAsksForThePassword = () => deleting({ replies: [REAUTH] });
scenarios.deleteWithNoPasswordPrompt = () => deleting({ replies: [], reauth: null });
scenarios.deleteAsksAgainWhenPlaying = () => deleting({ replies: [PLAYING] });
scenarios.deletePlayingDeclined = () => deleting({ replies: [PLAYING], answer: [true, false] });
scenarios.deleteBackedOutOfThePassword = () => deleting({ replies: [REAUTH], reauth: 'cancel' });
scenarios.deleteRefused = () => deleting({ replies: [{ status: 409, error: 'delete_refused' }] });
/* A kept film's row; and one marked Keep after it was asked about, which the library then says is kept. */
const HELD = { action: 'protected_forever', execute_at: null, kept_at: null, label: 'Kept forever' };
scenarios.deleteKept = () => deleting({ replies: [], items: [heavyItem(1, 'Sundial', { tag: 'kept' })], question: [HELD] });
scenarios.deleteKeptSince = () => deleting({ replies: [{ status: 409, error: 'kept' }], question: [null, HELD] });
const refused = (error, message) => ({ status: 409, error, message });
scenarios.deleteAlreadyDeleted = () => deleting({ replies: [{ ...refused('already_deleted', 'It is already deleted.'), unlisted: true }] });
const GONE = refused('not_in_library', 'This item is no longer in the library. Refresh the page.');
scenarios.deleteNoLongerThere = () => deleting({ replies: [{ ...GONE, unlisted: true }] });
scenarios.deleteShowNoLongerThere = () => deleting({ kind: 'tv', replies: [GONE],
  items: [heavyItem(11, 'Dockside', { kind: 'tv', ref: 'show-40', media_ids: ['11', '12'], seasons: 2 })] });
scenarios.deleteBeingDeleted = () => deleting({ replies: [refused('already_deleting', 'It is already being deleted.')] });
scenarios.deleteLeftAFileThatCame = () => deleting({
  replies: [{ ok: true, message: "Deleted 'Sundial'; its files were removed. 1 file that came meanwhile stays: late.mkv" }] });
scenarios.deleteCutShort = () => deleting({
  replies: [refused('delete_unconfirmed', '1 of 2 files were deleted; 1 file is still on disk: sundial.mkv. Press Delete again.')] });
scenarios.deleteCutShortAndOutgrown = () => deleting({
  replies: [{ ...refused('delete_unconfirmed', '1 of 2 files were deleted. Press Delete again.'), outgrown: true }] });
scenarios.deleteOfASharedFolder = () => deleting({
  replies: [refused('delete_refused', 'Its folder is shared with another title; nothing was deleted')] });
scenarios.deleteShowSomeAlreadyDeleted = () => deleting({ kind: 'tv',
  items: [heavyItem(11, 'Dockside', { kind: 'tv', ref: 'show-40', media_ids: ['11', '12', '13'], seasons: 3 })],
  replies: [refused('already_deleted', 'It is already deleted.')] });
scenarios.deleteShowAllAlreadyDeleted = () => deleting({ kind: 'tv',
  items: [heavyItem(11, 'Dockside', { kind: 'tv', ref: 'show-40', media_ids: ['11', '12', '13'], seasons: 3 })],
  replies: [{ ...refused('already_deleted', 'It is already deleted.'), unlisted: true }] });
const two = () => [heavyItem(11, 'Dockside', { kind: 'tv', ref: 'show-40', media_ids: ['11', '12'], seasons: 2 }), heavyItem(21, 'Windward', { kind: 'tv', ref: 'show-41', media_ids: ['21'], seasons: 1 })];
scenarios.deleteShowGoneWithAnotherLeft = () => deleting({ kind: 'tv', items: two(),
  replies: [{ ...refused('already_deleted', 'It is already deleted.'), unlisted: true }] });
scenarios.deleteShowInOneRequest = () => deleting({ kind: 'tv', replies: [],
  items: [heavyItem(11, 'Dockside', { kind: 'tv', ref: 'show-40', media_ids: ['11', '12', '13'], seasons: 3 })] });
scenarios.deleteShowPlaying = () => deleting({ kind: 'tv', replies: [PLAYING],
  items: [heavyItem(11, 'Dockside', { kind: 'tv', ref: 'show-40', media_ids: ['11', '12', '13'], seasons: 3 })] });

const SHOW = [heavyItem(11, 'Dockside', { kind: 'tv', ref: 'show-40', media_ids: ['11', '12', '13'], seasons: 3 })];
scenarios.deletePlayingUnknown = () => deleting({ replies: [{ ...PLAYING, data: { playing: true, plex_unreadable: true },
  message: 'mediaman couldn’t check whether Sundial is playing on Plex. Delete it anyway?' }] });
scenarios.deleteShowAllGone = () => deleting({ kind: 'tv', items: SHOW,
  replies: [{ status: 409, error: 'delete_refused', data: { deleted: ['11', '12', '13'] }, message: 'Sonarr refused the delete.' }] });
scenarios.deleteShowPartly = () => deleting({ kind: 'tv', items: SHOW,
  replies: [{ status: 409, error: 'delete_refused', data: { deleted: ['11'] }, message: 'Sonarr refused the delete.' }] });

/* The library holds more of a show than its row says: the question and the delete are of that,
   and until it has answered the row waits, taking no second press. */
scenarios.deleteAsksWhatIsThereNow = async () => {
  const p = await page((s) => {
    s.heavy.tv = [heavyItem(11, 'Dockside', { kind: 'tv', ref: 'show-40', media_ids: ['11', '12'], seasons: 2, show_rating_key: '40' }),
      heavyItem(21, 'Windward', { kind: 'tv', ref: 'show-41', media_ids: ['21'], seasons: 1 })];
    s.question = ['11', '12', '13'].map((id, n) => ({ id, season: n + 1, bytes: 10 * GB }));
    s.holding = 'delete-question';
  });
  await p.open();
  await p.click(p.one('.space-cat[data-k="tv"]'));
  await settled(p);
  const [mine, other] = p.all('.space-heavy__del');
  for (const b of [mine, mine, other]) await p.click(b);
  const waiting = [p.all('.space-heavy__slot.is-deleting').length, p.asked.length,
    p.server.calls.filter((c) => c[1].includes('delete-question')).map((c) => c[1])];
  p.server.held.splice(0).forEach((go) => go());
  await settle();
  await settled(p);
  return { waiting, asked: p.asked.map((a) => a.body), posts: p.posts().filter((c) => c[1].endsWith('/delete')) };
};

/* A poll draws the row again, under a new season's id, while the question is open. */
scenarios.deleteConfirmedAfterTheRowWasDrawnAgain = async () => {
  const show = (first, ids) => heavyItem(first, 'Dockside', { kind: 'tv', ref: 'show-40', media_ids: ids, seasons: ids.length });
  const p = await page((s) => { s.heavy.tv = [show(11, ['11', '12'])]; });
  let yes;
  p.answers.push(new Promise((resolve) => { yes = resolve; }));
  await p.open();
  await p.click(p.one('.space-cat[data-k="tv"]'));
  await settled(p);
  const row = p.one('.space-heavy__slot');
  await p.click(p.one('.space-heavy__del'));
  p.server.heavy.tv = [show(13, ['13', '11', '12'])];
  p.server.stats.lines = 2;
  await p.later(15000);
  await settled(p);
  const redrawn = !row.isConnected;
  yes(true);
  await settle();
  await settled(p);
  return { redrawn, posts: p.posts().filter((c) => c[1].endsWith('/delete')).map((c) => [c[1], c[2].seasons, Object.keys(c[2].shown)]), toasts: p.toasts.map((t) => t.message) };
};

/* What the row then says, what was asked of the person and what was posted. */
async function pressedInVain(setup, then = async () => {}) {
  const p = await page((s) => { s.heavy.movie = [heavyItem(1, 'Sundial')]; });
  await p.open();
  await p.click(p.one('.space-cat[data-k="movie"]'));
  await settled(p);
  setup(p.server);
  await p.click(p.one('.space-heavy__del'));
  await then(p);
  const line = p.one('.space-heavy__slot small');
  return { row: line && line.textContent, dimmed: p.all('.space-heavy__slot.is-deleting').length, asked: p.asked.length, posts: p.posts().length };
}

scenarios.deleteQuestionFails = () => pressedInVain((s) => { s.fail['delete-question'] = { status: 500 }; });
scenarios.deleteQuestionLate = () => pressedInVain((s) => { s.holding = 'delete-question'; }, async (p) => {
  await p.later(5000);
  p.server.held.splice(0).forEach((go) => go());
  await settle();
});
scenarios.deleteQuestionGone = () => pressedInVain((s) => { s.question = []; });

/* A first reading of the disks still under way when the lists are asked for, or one that failed. */
async function slowLists(data) {
  const slow = { status: 503, data };
  const p = await page((s) => {
    s.heavy.movie = [heavyItem(1, 'Sundial')];
    s.fail['/api/dashboard/reclaimable'] = slow;
    s.fail['/api/dashboard/heaviest'] = slow;
  });
  await p.open();
  await p.click(p.one('.space-cat[data-k="movie"]'));
  await settled(p);
  const look = () => [p.text('#space-reclaimable').includes('Couldn’t load'), p.text('#space-storage').includes('Couldn’t load'),
    p.line('/media/movies').length, p.all('.space-layer:not(.is-off) .space-heavy__row b').length];
  const during = look();
  p.server.fail = {};
  await p.later(2000);
  await settled(p);
  return { during, after: look() };
}

scenarios.listsStillBeingRead = () => slowLists({ detail: { reading: true } });
scenarios.listsNotRead = () => slowLists({ detail: 'The disks are not answering.' });

/* Nothing at all is kept yet: the meter waits as it does while a page loads. */
scenarios.firstReadingUnderWay = async () => {
  const p = await page((s) => { s.fail['/api/dashboard/stats'] = { status: 503, data: { detail: { reading: true } } }; });
  const during = [p.$('meter').getAttribute('aria-busy'), p.text('#meter').includes('Can’t load')];
  p.server.fail = {};
  await p.run(2000);
  return { during, after: p.text('#meter') };
};

/* The tab is left and seen again while a press's refresh is on its way, and no figure has moved. */
scenarios.refreshCutOff = async () => {
  const p = await page();
  await p.open('reclaimable');
  p.server.recl.disks[0].items.shift();
  p.server.holding = '/api/dashboard/reclaimable';
  p.doc.dispatchEvent({ type: 'mm:watch-admin', detail: { phase: 'done', action: 'keep', id: '1' } });
  await p.run(150);
  p.server.holding = null;
  p.doc.visibilityState = 'hidden';
  p.doc.visibilityState = 'visible';
  p.doc.dispatchEvent({ type: 'visibilitychange' });
  await settle();
  p.server.held.splice(0).forEach((go) => go());
  await settle();
  await p.run(1000);
  return p.line('/media/movies');
};

/* A show's seasons all deleted at once, then two titles' deletes ending a moment apart: the figures are asked for once each time. */
scenarios.deleteDoneAskedOnce = async () => {
  const p = await page((s) => { s.heavy.tv = SHOW; s.deletes = []; });
  await p.open();
  await p.click(p.one('.space-cat[data-k="tv"]'));
  await settled(p);
  const stats = () => p.server.calls.filter((c) => c[1] === '/api/dashboard/stats').length;
  await p.run(1000);
  const before = stats();
  await p.click(p.one('.space-heavy__del'));
  await settled(p);
  await settled(p);
  const soon = stats() - before;
  await p.run(1000);
  const show = stats() - before;
  const mid = stats();
  ['a', 'b'].forEach((id) => p.doc.dispatchEvent({ type: 'mm:watch-admin', detail: { phase: 'done', action: 'delete', id } }));
  await p.later(60);
  p.doc.dispatchEvent({ type: 'mm:watch-admin', detail: { phase: 'done', action: 'keep', id: 'c' } });
  await p.run(1000);
  return { soon, show, burst: stats() - mid, toasts: p.toasts.map((t) => t.message) };
};

/* Nothing is reclaimable anywhere: the Reclaimable figure says so in words. */
scenarios.nothingToReclaim = async () => {
  const p = await page((s) => {
    const st = s.stats.storage;
    st.reclaimable_bytes = 0;
    st.evictable_bytes = 0;
    st.available_bytes = st.above_keep_free_bytes;
    st.disks.forEach((d) => { d.reclaimable_bytes = 0; d.evictable_bytes = 0; });
    Object.values(st.kinds).forEach((k) => { k.reclaimable_bytes = 0; });
  });
  await p.open();
  const room = p.one('.space-stat[data-part="room"]');
  return { room: room.textContent.replace(/ /g, ' '), none: room.classList.contains('is-none') };
};

/* One disk that cannot be read: what lies only on it is not in the total. */
scenarios.unreadDisk = async () => {
  const p = await page((s) => {
    const st = s.stats.storage;
    const d = st.disks[0];
    Object.assign(d, { readable: false, state: 'unreadable', total_bytes: 0, free_bytes: 0, reclaimable_bytes: 0 });
    // The other disk is held by the limit: the held figure leaves out what lies on the unreadable one.
    Object.assign(st.disks[1], { held_by: 'limit', reclaimable_bytes: 0 });
    st.reclaimable_bytes = 0;
    st.evictable_bytes = 1189 * GB;
    st.kinds.movie.reclaimable_bytes = 0;
  });
  await p.open();
  const overall = p.one('.space-stat[data-part="room"]').textContent.replace(/ /g, ' ');
  const cat = p.one('.space-cat[data-k="movie"]');
  const tvCat = p.one('.space-cat[data-k="tv"]');
  const flags = { unread: cat.classList.contains('is-unread'), empty: cat.classList.contains('is-empty'), tvUnread: tvCat.classList.contains('is-unread') };
  const words = p.text('.space-cat[data-k="movie"]');
  await p.click(cat);
  await settled(p);
  const stays = p.one('.space-stat[data-part="stays"]');
  return { overall, flags, words, stays: stays.textContent.replace(/ /g, ' '), dim: stays.classList.contains('is-dim') };
};

/* No disk can be read, or none is listed though the libraries are set: what is reclaimable is not known. */
const unknownRoom = (shape) => async () => {
  const p = await page((s) => {
    const st = s.stats.storage;
    shape(st);
  });
  await p.open();
  const room = p.one('.space-stat[data-part="room"]');
  return { text: p.text('.space-body').replace(/ /g, ' '), room: room ? room.textContent.replace(/ /g, ' ') : null };
};
scenarios.noDiskReadable = unknownRoom((st) => {
  st.disks.forEach((d) => Object.assign(d, { readable: false, state: 'unreadable', reclaimable_bytes: 0, evictable_bytes: 0 }));
  st.reclaimable_bytes = 0;
  st.evictable_bytes = 0;
  Object.values(st.kinds).forEach((k) => { k.reclaimable_bytes = 0; });
});
scenarios.noDiskListed = unknownRoom((st) => {
  st.disks = [];
  st.reclaimable_bytes = 0;
  st.evictable_bytes = 0;
  Object.values(st.kinds).forEach((k) => { k.reclaimable_bytes = 0; });
});

// A size counting to a new amount: halfway in the unit it ends in, then exactly its final text.
scenarios.countUp = async () => {
  motion = true;
  const PB = 1024 ** 5;
  const out = {};
  for (const [name, from, to] of [['gb', 300 * GB, 445 * GB], ['tb', 900 * GB, 2.34 * 1024 * GB], ['pb', 1.2 * PB, 1.35 * PB], ['edge', 999 * GB, 1.17 * 1024 * GB], ['tiny', 0, 0.04 * GB]]) {
    const p = await page((srv) => { srv.stats.storage.available_bytes = from; });
    await p.open();
    p.server.stats.storage.available_bytes = to;
    frames = [];
    await p.refresh();
    // Where the easing has gone two thirds of the way.
    clock += 700 * (1 - Math.cbrt(1 / 3));
    frames.splice(0).forEach((f) => f(clock));
    const step = () => p.text('.space-count');
    const running = step();
    frames.splice(0).forEach((f) => f(clock + 1e6));
    out[name] = { running, end: step() };
    frames = null;
  }
  return out;
};

/* A making-room or waiting notice on the TV disk: *disk* and *notice* over the usual, its words. */
async function shortNotice(disk, notice, pane = 'storage') {
  const p = await page((s) => {
    Object.assign(s.stats.storage.disks[1], disk);
    s.stats.notices = [{ kind: 'making_room', tabs: ['storage', 'reclaimable'], disk: '/media/tv', name: 'TV', title: 'Brightwater · Season 2', need_bytes: 30 * GB, evicted: 0, freed_bytes: 0, ...notice }];
  });
  await p.open(pane);
  return p.notices(pane)[0];
}

scenarios.makingRoomWords = async () => ({
  aboveKeepFree: await shortNotice({ free_bytes: 120 * GB, keep_free_bytes: 100 * GB }, {}),
  underKeepFree: await shortNotice({ free_bytes: 37 * GB, keep_free_bytes: 100 * GB }, { need_bytes: 93 * GB }),
  underWay: await shortNotice({ free_bytes: 57 * GB, keep_free_bytes: 100 * GB }, { need_bytes: 10 * GB, evicted: 2, freed_bytes: 20 * GB }),
  noDownload: await shortNotice({ free_bytes: 90 * GB, keep_free_bytes: 100 * GB }, { title: null, need_bytes: 10 * GB }),
  keepsNothing: await shortNotice({ free_bytes: 5 * GB, keep_free_bytes: 0 }, {}),
});

scenarios.waitsForWords = () => shortNotice({}, { kind: 'waits', disk: undefined, say: 'Making room waits for NZBGet to answer.' });

scenarios.waitingWords = async () => {
  const wait = (disk, notice, pane) => shortNotice(disk, { kind: 'waiting', tabs: ['storage', 'reclaimable'], ...notice }, pane);
  return {
    farAbove: await wait({ free_bytes: 300 * GB, keep_free_bytes: 100 * GB, reclaimable_bytes: 20 * GB }, {}),
    plentyThere: await wait({ free_bytes: 20 * GB, reclaimable_bytes: 500 * GB }, {}),
    nothingThere: await wait({ free_bytes: 20 * GB, reclaimable_bytes: 0 }, {}),
    held: await wait({ free_bytes: 20 * GB, held_by: 'limit', reclaimable_bytes: 0 }, {}),
    noDownload: await wait({ free_bytes: 15 * GB, reclaimable_bytes: 0 }, { title: null, need_bytes: 5 * GB }),
    noDownloadList: await wait({ free_bytes: 15 * GB, reclaimable_bytes: 0 }, { title: null, need_bytes: 5 * GB }, 'reclaimable'),
  };
};

/* Room is made and then the notice goes; *after* is what the server says next. */
async function roomMade({ first = {}, after = [], groups = [], again = false }) {
  const notice = { kind: 'making_room', tabs: ['storage', 'reclaimable'], disk: '/media/tv', name: 'TV', title: 'Brightwater · Season 2', need_bytes: 30 * GB, evicted: 0, freed_bytes: 0, since: MADE, ...first };
  const p = await page((s) => { s.stats.notices = [notice]; });
  await p.open();
  p.server.evicted.groups.unshift(...groups);
  p.server.stats.notices = after;
  await p.refresh();
  if (again) {
    p.server.stats.notices = [notice];
    await p.refresh();
  }
  return p.notices('storage');
}

const MADE = '2026-12-12T12:13:00+00:00';
const group = (title, count, gb, disk) => ({ day: '2026-12-12', at: MADE, for_title: title, keep_free_disk: disk || null, size_bytes: gb * GB, count,
  items: Array.from({ length: count }, () => ({ at: MADE, size_bytes: gb * GB / count })) });

scenarios.roomMadeWords = async () => ({
  // The last eviction comes between two asks: the list of what went has it.
  // An eviction for the same title before this began is not counted.
  counted: await roomMade({ first: { evicted: 1, freed_bytes: 11 * GB }, groups: [group('Brightwater · Season 2', 2, 23),
    { ...group('Brightwater · Season 2', 1, 7), items: [{ at: '2026-12-10T09:00:00+00:00', size_bytes: 7 * GB }] }] }),
  unseen: await roomMade({}),
  noDownload: await roomMade({ first: { title: null }, groups: [group(null, 1, 11, 'TV')] }),
  endedWaiting: await roomMade({ first: { evicted: 1, freed_bytes: 11 * GB }, after: [{ kind: 'waiting', tabs: ['storage'], disk: '/media/tv', name: 'TV', title: 'Brightwater · Season 2', need_bytes: 19 * GB }] }),
  again: await roomMade({ first: { evicted: 1, freed_bytes: 11 * GB }, again: true }),
});

// A disk that does not answer, beside one holding no title.
scenarios.disksWithNothingToShow = async () => {
  const look = async (disk, on) => {
    const p = await page((s) => {
      Object.assign(s.stats.storage.disks[1], disk);
      s.stats.storage.kinds.tv.disks = s.stats.storage.kinds.anime.disks = on;
      Object.assign(s.recl.disks[1], { items: [], titles: 0 });
    });
    await p.open();
    const line = p.text('[data-disk="/media/tv"] .space-disk__free');
    const stays = p.one('[data-disk="/media/tv"] .space-disk__part--stays').style['--w'];
    await p.click(p.$('space-tab-reclaimable'));
    return { line, stays: String(stays), dline: p.text('[data-dline="/media/tv"]'), note: p.text('#space-reclaimable .space-note') };
  };
  return {
    unread: await look({ readable: false, held_by: 'untrusted', total_bytes: 0, free_bytes: 0, reclaimable_bytes: 0 }, []),
    empty: await look({ reclaimable_bytes: 0 }, []),
    allKept: await look({ reclaimable_bytes: 0 }, ['/media/tv']),
  };
};

scenarios.seeAllAfterADelete = async () => {
  const said = async (total) => {
    const p = await page((s) => { s.heavy.movie = [heavyItem(1, 'Sundial'), heavyItem(2, 'Windward')]; s.heavyTitles = total; });
    await p.open();
    await p.click(p.one('.space-cat[data-k="movie"]'));
    await settled(p);
    const before = p.text('.space-layer:not(.is-off) .space-all');
    await p.click(p.one('.space-heavy__del'));
    await settled(p);
    await settled(p);
    return [before, p.text('.space-layer:not(.is-off) .space-all')];
  };
  return { many: await said(230), eight: await said(9) };
};

scenarios.noFolders = async () => {
  const p = await page((s) => {
    const st = s.stats.storage;
    Object.assign(st, { configured: false, would_be: true, disks: [], reclaimable_bytes: 0, evictable_bytes: 0 });
    Object.values(st.kinds).forEach((k) => Object.assign(k, { titles: 0, kept: 0, reclaimable_bytes: 0, disks: [] }));
  });
  await p.open();
  return { movies: p.text('.space-cat[data-k="movie"] small'), room: p.text('.space-stat[data-part="room"]') };
};

scenarios.listWithEvictionOff = async () => {
  const p = await page((s) => { s.stats.mode = 'off'; s.stats.storage.would_be = true; });
  await p.open('reclaimable');
  return { head: p.text('#space-reclaimable .space-list-head small'), next: p.all('#space-reclaimable .space-next').length };
};

scenarios.neverWatched = async () => {
  const p = await page((s) => { s.recl.disks[0].items[0] = lineItem('1', 'Brass Sparrow', 6, { last_watched_at: null, added_at: '2025-05-08T12:00:00+00:00' }); });
  await p.open('reclaimable');
  return p.$('space-reclaimable').querySelector('.space-item__when').textContent;
};

scenarios.heldTwoWays = async () => {
  const p = await page((s) => {
    s.stats.storage.disks[0].held_by = 'limit';
    s.stats.storage.disks[1].held_by = 'stopped';
    s.stats.storage.reclaimable_bytes = 0;
  });
  await p.open();
  return { line: p.text('.space-fig__one.is-on .space-fig__line'), room: p.text('.space-stat[data-part="room"] small') };
};

// Where the focus is once a notice's button has done its work, or a Got it has taken its notice.
scenarios.noticeFocus = async () => {
  const pressed = async (notice, act) => {
    const p = await page((s) => { s.stats.notices = [notice]; });
    await p.open();
    const b = p.one('[data-act="' + act + '"]');
    b.focus();
    await p.click(b);
    const now = p.doc.activeElement;
    const where = now.getAttribute('data-key') || now.id;
    await p.refresh();
    const after = p.doc.activeElement;
    return { where, connected: after.isConnected && !after.closest('[inert]'), after: after.getAttribute('data-key') || after.id };
  };
  const base = { tabs: ['storage'], disk: '/media/tv', title: 'The Hollow Archive' };
  return {
    allow: await pressed({ ...base, kind: 'limit', need_bytes: 262 * GB, allow_gb: 250 }, 'allow'),
    check: await pressed({ ...base, kind: 'stopped', reason: 'no_rise', waiting: [] }, 'check'),
  };
};

// A disk that reaches its limit, or stops, again after the answer, with no reload between.
scenarios.askedAgain = async () => {
  const again = async (notice, act) => {
    const p = await page((s) => { s.stats.notices = [notice]; });
    await p.open();
    await p.click(p.one('[data-act="' + act + '"]'));
    await p.refresh();
    const answered = p.notices('storage');
    p.server.stats.notices = [notice];
    await p.refresh();
    return { answered, later: p.notices('storage'), button: !!p.one('[data-act="' + act + '"]') };
  };
  const base = { tabs: ['storage'], disk: '/media/tv', title: 'The Hollow Archive' };
  return {
    limit: await again({ ...base, kind: 'limit', need_bytes: 262 * GB, allow_gb: 250 }, 'allow'),
    stopped: await again({ ...base, kind: 'stopped', reason: 'no_rise', waiting: [] }, 'check'),
  };
};

// Only a notice's figures move while its button or link has the focus.
scenarios.figuresMove = async () => {
  const moved = async (notice, control, change) => {
    const p = await page((s) => { s.stats.notices = [notice]; });
    await p.open();
    const note = p.one('.space-notice');
    const node = p.one(control);
    node.focus();
    p.server.stats.notices = [{ ...notice, ...change }];
    await p.refresh();
    return { samePlace: p.one('.space-notice') === note, sameControl: p.doc.activeElement === node && node.isConnected, words: p.notices('storage')[0] };
  };
  const base = { tabs: ['storage'], disk: '/media/tv', title: 'The Hollow Archive' };
  return {
    button: await moved({ ...base, kind: 'limit', need_bytes: 60 * GB, allow_gb: 250, next_bytes: 0, goes_on: true, left_bytes: 12 * GB }, '[data-act="allow"]', { need_bytes: 55 * GB }),
    link: await moved({ ...base, kind: 'waiting', need_bytes: 800 * GB }, '.space-notice a', { need_bytes: 790 * GB }),
  };
};

// A notice's figures move, then its words: what a screen reader is given to read each time.
scenarios.wordsMove = async () => {
  const told = async (notice, ...changes) => {
    const p = await page((s) => { s.stats.notices = [notice]; });
    await p.open();
    const steps = [];
    let note = p.one('.space-notice');
    for (const change of changes) {
      change(p.server.stats);
      await p.refresh();
      const now = p.one('.space-notice');
      const say = now.querySelector('.space-notice__say');
      steps.push({ same: now === note, off: now.lastChild.getAttribute('aria-live') === 'off', said: p.text('#space-live'), words: p.notices('storage')[0], sayOff: say && say.getAttribute('aria-live') });
      note = now;
    }
    return steps;
  };
  const is = (over) => (st) => { st.notices = [{ ...st.notices[0], ...over }]; };
  const waiting = { kind: 'waiting', tabs: ['storage'], disk: '/media/tv', title: 'Fixture 2', need_bytes: 800 * GB };
  const making = { kind: 'making_room', tabs: ['storage'], disk: '/media/tv', title: 'Fixture 2', need_bytes: 80 * GB, freed_bytes: 0, evicted: 0, since: '2026-12-12T12:00:00+00:00' };
  return {
    title: await told(waiting, is({ need_bytes: 790 * GB }), is({ title: 'Fixture 3' })),
    more: await told(waiting, is({ need_bytes: 790 * GB }), (st) => { st.storage.kinds.tv.arrived_today = 2; }),
    making: await told(making, is({ freed_bytes: 20 * GB, need_bytes: 60 * GB, evicted: 1 }), is({ title: 'Fixture 3' })),
  };
};

// Opened by a button that names a disk, then by the meter.
scenarios.pointed = async function () {
  const p = await page();
  const way = build(p.doc, ['button', { 'data-space-open': 'storage', 'data-space-disk': '/media/tv' }]);
  p.doc.getElementById('main').appendChild(way);
  const marked = () => p.all('.space-disk.stxf-flashed').map((li) => li.getAttribute('data-disk'));
  await p.click(way);
  const out = { opened: marked() };
  await p.later(2000);
  await p.refresh();
  out.later = marked();
  await p.click(p.one('.space__veil'));
  await p.open();
  out.meter = marked();
  return out;
};

const name = process.argv[2];
if (!scenarios[name]) { console.error('unknown scenario ' + name); process.exit(2); }
scenarios[name]().then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
