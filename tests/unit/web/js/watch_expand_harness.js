// Runs the rows that grow into grids (watch/expand.js, browse.js and library.js, on the real address.js, grid.js and rows-load.js)
// against the fake DOM and a fake history, with reduced motion unless a scenario allows it, and prints the outcome of one scenario as JSON.
// Usage: node watch_expand_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
// The rule of downloading.js the page shares.
const realDownloading = (() => {
  const c = { document: { getElementById: () => null }, window: {} };
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), c);
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'downloading.js'), 'utf8'), c);
  return c.window.MM.downloading;
})();
const { importing, label, left } = realDownloading;
const { Node, makeDocument, build, click, settle } = require('./fake_dom');

const CARD_PX = 160;
const VIEW_PX = 800;

function shown(node) {
  for (let a = node; a; a = a.parentNode) if (a.hidden) return false;
  return node.ownerDocument.body.contains(node);
}

const define = (name, get) => Object.defineProperty(Node.prototype, name, { configurable: true, get });
define('clientWidth', function () { return shown(this) ? VIEW_PX : 0; });
define('scrollWidth', function () { return this.children.length * CARD_PX; });
define('offsetLeft', function () { return this.parentNode.children.indexOf(this) * CARD_PX; });
Object.defineProperty(Node.prototype, 'hidden', {
  get() { return this.hasAttribute('hidden'); },
  set(v) { if (v) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); },
});
Node.prototype.scrollLeft = 0;
Node.prototype.scrollTo = function (o) { this.scrollLeft = o.left; };
Node.prototype.getClientRects = function () { return shown(this) ? [this.getBoundingClientRect()] : []; };
Node.prototype.replaceChildren = function (...kids) { this.textContent = ''; kids.forEach((k) => this.appendChild(k)); };
Node.prototype.removeEventListener = () => {};

const range = (from, to) => Array.from({ length: to - from }, (_, i) => from + i);

function libraryCard(n, over = {}) {
  return ['article', { class: 'watch-card', ...(over.dismiss ? { 'data-dismiss-ref': over.dismiss } : {}) },
    ['a', { class: 'watch-card__link', href: over.dismiss ? '/watch/play/' + n : '/watch/movie/' + n, ...(over.dismiss ? {} : { 'data-title-ref': 'movie-' + n }) },
      ['span', { class: 'watch-card__poster' }, ['span', { class: 'watch-card__title' }, over.title || 'Film ' + n]], ['span', { class: 'watch-card__sub' }, 'Movie']],
    ['button', { class: 'watch-more', 'data-watch-more': '' }]];
}

function serverRow(id, title, cards, total, next) {
  const viewport = { class: 'watch-row__viewport', ...(next ? { 'data-row-kind': id, 'data-row-next': next } : {}) };
  return ['section', { class: 'watch-row', 'data-row-id': id, 'data-row-total': String(total) },
    ['div', { class: 'watch-row__head' }, ['h2', { class: 'watch-row__title' },
      ['a', { class: 'row-open', href: '/?all=' + id, 'data-row-open': id }, ['span', { 'data-row-title': '' }, title],
        ['span', { class: 'row-open__cue', 'data-grid-fade': '' }, ['span', { class: 'row-open__word' }, 'See all'], ['svg', { class: 'ico' }]]]]],
    ['div', viewport, ['div', { class: 'watch-row__scroll', 'aria-label': title }, ...cards]]];
}

const GRIDS = { library: 'All titles', 'continue': 'Continue watching', later: 'Saved for later', movies: 'Movies', tv: 'TV',
  recommended: 'Recommended for you', trending: 'Trending this week', popular_movies: 'Popular movies' };

const tmdb = (n, kind = 'movie') => ({ ref: 'tmdb-' + (kind === 'movie' ? 'movie' : 'tv') + '-' + n, kind, title: 'T' + n, year: 2026 });
const pick = (n) => ({ ref: 'pick-' + n, pick_ref: 'pick-' + n, kind: 'movie', title: 'P' + n, year: 2026, ai_pick: true, own: true });
const BATCHES = [{ id: 'b3', label: 'Latest picks', date_label: '23 Nov' }, { id: 'b2', label: 'Earlier', date_label: '9 Nov' }, { id: 'b1', label: 'Earlier', date_label: '26 Oct' }];
const recommended = (batch, items, next) => ({ ok: true, enabled: true, batch, batches: BATCHES, items, next_batch: next,
  my_refresh: { available: false, reason: 'not_enough_plays', next_available_at: null, running: false } });
const film = (n, title) => ({ kind: 'movie', title: title || 'Film ' + n, subtitle: 'Movie', href: '/watch/movie/' + n, mark_kind: 'movie', mark_key: String(n) });

const COUNTS = { '': 40, movies: 32, tv: 6, anime: 2, unseen: 3, evicted: 0, kept: 1 };
const titles = (type, ns, next, total = 32) => ({ type, items: ns.map((n) => ({ ...film(n), key: 'id:' + n })), next, total, counts: COUNTS, fact: null });

async function load(opts = {}) {
  const doc = makeDocument();
  const tab = { entries: [{ url: opts.url || '/', state: null }], index: 0 };
  const here = () => new URL(tab.entries[tab.index].url, 'http://mm');
  const listeners = {};
  const calls = [];
  const toasts = [];
  const routes = {
    '/api/watch/discover': () => ({ rows: [{ id: 'trending', items: [tmdb(1), tmdb(2, 'show'), tmdb(3)], next_page: 2 }, { id: 'popular_movies', items: range(10, 30).map((n) => tmdb(n)), next_page: null }] }),
    '/api/watch/discover?row=trending&page=2': () => ({ items: [tmdb(4, 'show'), tmdb(5)], next_page: null }),
    '/api/watch/recommended': () => recommended('b3', [pick(1), pick(2)], 'b2'),
    '/api/watch/recommended?batch=b2&start=b3': () => recommended('b2', [pick(3)], 'b1'),
    '/api/watch/recommended?batch=b1&start=b3': () => recommended('b1', [pick(4)], null),
    '/api/watch/recommended?flat=1': () => recommended('b3', [pick(1), pick(2), pick(3), { ...pick(4), title: 'Apple' }], null),
    '/api/watch/library/movies/row?after=c30': () => ({ items: [film(31)], next: null, total: 32 }),
    '/api/watch/library/movies/row?after=c30&limit=60': () => ({ items: [film(31), film(32)], next: null, total: 32 }),
    '/api/watch/library/library/row?limit=60&type=movies': () => titles('movies', range(1, 33), null),
    '/api/watch/library/library/row?limit=60&type=movies&sort=az': () => titles('movies', [9, 1], 'z'),
    '/api/watch/library/library/row?limit=60&type=movies&sort=az&after=z': () => titles('movies', [], null),
    '/api/watch/library/library/row?limit=60&type=movies&sort=year': () => titles('movies', [5, 3], 'y'),
    '/api/watch/library/library/row?limit=60&type=movies&sort=year&after=y': () => titles('movies', [7], null),
    '/api/watch/library/library/row?limit=60&type=movies&sort=unwatched': () => titles('movies', [4, 6], null),
    '/api/watch/library/library/row?limit=60&type=unseen': () => titles('unseen', [2, 8, 3], null, 3),
    '/api/watch/library/library/row?limit=60&type=unseen&sort=az': () => titles('unseen', [3, 2], null, 3),
    '/api/watch/library/library/row?limit=60': () => titles('', [1, 2, 90], null, 40),
    '/api/watch/library/library/row?limit=60&type=kept&sort=size': () => titles('kept', [6], null, 1),
    '/api/watch/library/library/row?limit=60&type=movies&sort=size': () => titles('movies', [6, 5], null),
    ...opts.routes,
  };
  const server = opts.server ? [['section', { class: 'watch-all', id: 'watch-all' },
    ['div', { class: 'watch-all__head' }, ['a', { class: 'watch-all__back', href: '/' }], ['h1', { class: 'watch-all__title', id: 'watch-all-title' }],
      ['span', { class: 'watch-all__count' }], ['div', { class: 'watch-all__tools' }]], ['div', { class: 'watch-all__bar' }],
    ['div', { class: 'watch-all__body' }, ['div', { class: 'watch-grid' }, ...opts.server.map((n) => libraryCard(n))], ['div', { class: 'grid-tail' }]]]] : [];
  doc.body.appendChild(build(doc, ['div', { class: 'watch-page', id: 'watch-page' }, ['input', { id: 'watch-search' }],
    ['div', { id: 'watch-browse', ...(opts.server ? { hidden: '' } : {}) }, ['div', { class: 'watch-rows' },
      serverRow('continue', 'Continue watching', [['The Zebra', 41], ['Orchard', 42], ['An Apple', 43], ['Éclair', 44], ['Fig', 45], ['Gnu', 46]]
        .map(([title, n]) => libraryCard(n, { title, dismiss: 'movie-' + n })), 6),
      serverRow('later', 'Saved for later', [51, 52].map((n) => libraryCard(n)), 2),
      ['div', { id: 'watch-discover-slot' }],
      serverRow('movies', 'Movies', range(1, 31).map((n) => libraryCard(n)), 32, 'c30')]],
    ...server,
    ['div', { class: 'watch-keep-menu', id: 'watch-keep-menu', hidden: '' }, ['button', { class: 'watch-keep-menu__item', 'data-days': '7' }, '7 days']]]));
  doc.body.appendChild(build(doc, ['script', { id: 'watch-page-data' }, JSON.stringify({ is_admin: !!opts.admin, tmdb_configured: true, grids: opts.grids || GRIDS, grid: opts.grid || null })]));
  doc.createRange = () => ({ selectNodeContents() {}, getBoundingClientRect: () => ({ top: 0, bottom: 0, left: 0, width: 0, height: 0 }) });
  const get = (url) => {
    // The page's first ask for the picks is the person's visit; it is answered as any other.
    url = url.replace(/\?visit=1$/, '');
    calls.push(url);
    const found = routes[url];
    return found ? Promise.resolve().then(found) : Promise.reject(Object.assign(new Error('404 ' + url), { status: 404 }));
  };
  const fire = (type, e) => (listeners[type] || []).slice().forEach((fn) => fn(e || {}));
  const go = (by) => setImmediate(() => { tab.index += by; fire('popstate'); });
  const ctx = {
    document: Object.assign(doc, { dispatchEvent: () => {} }), CustomEvent: class {}, console, JSON, Array, Object, String, Number, Math, Promise, WeakMap, WeakSet, Map, Set, Date, Error, Infinity,
    URLSearchParams, parseInt, parseFloat, encodeURIComponent,
    setTimeout: (fn) => { setImmediate(fn); return 1; }, clearTimeout: () => {},
    getComputedStyle: () => ({ getPropertyValue: () => '', visibility: 'visible', display: 'block', paddingLeft: '0', paddingRight: '0', gridTemplateColumns: '1px 1px 1px' }),
    matchMedia: (q) => ({ matches: /coarse/.test(q) ? !!opts.touch : !opts.motion }),
    requestAnimationFrame: (fn) => fn(),
    MutationObserver: class { observe() {} disconnect() {} },
    innerHeight: 900, innerWidth: 1280, scrollY: 0, scrollTo() {}, scrollBy() {},
    sessionStorage: { getItem: () => null, setItem() {} },
    history: {
      get state() { return tab.entries[tab.index].state; },
      pushState(state, _t, url) { tab.entries = tab.entries.slice(0, tab.index + 1).concat({ url, state }); tab.index++; },
      replaceState(state, _t, url) { tab.entries[tab.index] = { url, state }; },
      go,
    },
    location: { get pathname() { return here().pathname; }, get search() { return here().search; }, get hash() { return here().hash; } },
    UIFeedback: { toast: (m, o) => toasts.push(o), dismiss() {} },
    MM: { api: { get, post: () => Promise.resolve({}), messageOf: (_e, f) => f } },
    addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); },
    removeEventListener: (t, fn) => { listeners[t] = (listeners[t] || []).filter((f) => f !== fn); },
  };
  ctx.window = ctx;
  ctx.MM.downloading = { importing, label, left };
  vm.createContext(ctx);
  ['core/dom.js', 'watch/core.js', 'watch/address.js', 'watch/keep.js', 'watch/search.js', 'watch/rows-load.js', 'watch/grid.js', 'watch/expand.js', 'watch/spotlight.js', 'watch/browse.js', 'watch/library.js']
    .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx, { filename: f }));
  // Stands in for watch-rows.js.
  if (opts.rows) ctx.MMWatch.rows = opts.rows;
  if (opts.beforeStart) await settle();
  ctx.MMWatch.address.start();
  if (!opts.early) await settle();
  const p = { doc, ctx, calls, tab, fire, toasts };
  p.at = () => tab.entries[tab.index].url;
  p.row = (id) => doc.querySelectorAll('#watch-browse [data-row-id]').find((s) => s.getAttribute('data-row-id') === id);
  p.open = async (id) => { const link = p.row(id).querySelector('.row-open'); link.focus(); const e = press(link); await settle(); fire('scroll'); await p.settle(); return e; };
  const press = (node, keys) => {
    const e = { target: node, button: 0, ...keys, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
    for (let a = node; a; a = a.parentNode) (a.listeners.click || []).forEach((fn) => fn(e));
    (doc.listeners.click || []).forEach((fn) => fn(e));
    return e.defaultPrevented;
  };
  p.press = press;
  p.step = async (by) => { go(by); await settle(); fire('scroll'); await p.settle(); };
  p.settle = async () => { await settle(); await settle(); };
  p.grid = () => {
    const all = doc.getElementById('watch-all');
    const text = (s) => { const n = all.querySelector(s); return n ? n.textContent : null; };
    return all && !all.hidden ? {
      title: text('.watch-all__title'), count: text('.watch-all__count'), sort: text('.watch-all__value'),
      things: all.querySelector('.watch-grid').children.map((n) => (n.classList.contains('watch-card') ? n.querySelector('.watch-card__title').textContent
        : n.classList.contains('grid-group') ? '[' + n.textContent + ']' : '(skel)')),
      tail: text('.grid-tail'), filters: all.querySelectorAll('[data-grid-filter]').map((a) => a.textContent + (a.getAttribute('aria-current') ? '*' : '')),
    } : null;
  };
  p.choose = async (value) => {
    const button = doc.getElementById('watch-all-sort');
    click(doc, button);
    const items = doc.getElementById('watch-all-menu').children;
    const labels = items.map((i) => i.textContent);
    click(doc, items.find((i) => i.getAttribute('data-value') === value));
    await p.settle();
    return labels;
  };
  p.filter = async (value) => {
    const chip = p.doc.querySelectorAll('[data-grid-filter]').find((a) => a.getAttribute('data-grid-filter') === value);
    chip.focus();
    const prevented = press(chip);
    await p.settle();
    return prevented;
  };
  p.scroll = async (id, left) => {
    const scroller = p.row(id).querySelector('.watch-row__scroll');
    scroller.scrollLeft = left;
    doc.listeners.scroll.forEach((fn) => fn({ target: scroller }));
    await settle();
  };
  p.link = (id) => p.row(id).querySelector('.row-open');
  p.offer = (id) => p.link(id).classList.contains('is-offered');
  p.call = (id) => p.link(id).classList.contains('is-calling');
  p.animation = (type, node) => (doc.listeners[type] || []).forEach((fn) => fn({ target: node }));
  return p;
}

const scenarios = {
  // The tab names the grid that is open by the heading the grid shows.
  async tabName() {
    const p = await load();
    await p.scroll('movies', 0);
    await p.open('movies');
    await p.settle();
    return { title: p.grid().title, tab: p.doc.title };
  },

  // The heading opens the row's grid: its cards, then on from where the row stands; Back brings the rows.
  async library() {
    const p = await load();
    const link = p.row('movies').querySelector('.row-open');
    const label = link.getAttribute('aria-label');
    await p.scroll('movies', 0);
    const prevented = await p.open('movies');
    await p.settle();
    const open = p.grid();
    const out = { label, prevented, at: p.at(), title: open.title, count: open.count, sort: open.sort, n: open.things.length, last: open.things.slice(-2), tail: open.tail,
      rows: p.doc.getElementById('watch-browse').hidden, calls: p.calls.filter((c) => /limit=60/.test(c)), filters: open.filters };
    p.press(p.doc.querySelector('.watch-all__back'));
    await p.settle();
    return { ...out, back: { at: p.at(), grid: p.grid(), rows: !p.doc.getElementById('watch-browse').hidden, focus: p.doc.activeElement === link } };
  },

  // A to Z is asked of the server; the address has it, and Back and Forward keep it.
  async sorted() {
    const p = await load();
    await p.open('movies');
    const labels = await p.choose('az');
    const sorted = { at: p.at(), grid: p.grid() };
    await p.step(-1);
    const back = { at: p.at(), grid: p.grid() };
    await p.step(1);
    const forward = { at: p.at(), things: p.grid().things, sort: p.grid().sort };
    await p.choose('added');
    return { labels, sorted, back, forward, again: { at: p.at(), n: p.grid().things.length, first: p.grid().things[0] } };
  },

  // The other orders go on in their own, from the menu and from a link.
  async ordered() {
    const p = await load();
    await p.open('movies');
    const seen = [];
    for (const sort of ['unwatched', 'added', 'year']) {
      await p.choose(sort);
      await p.settle();
      seen.push({ at: p.at(), sort: p.grid().sort, things: p.grid().things });
    }
    const link = await load({ url: '/?all=movies&sort=unwatched' });
    await p.step(-1);
    await p.step(1);
    const forward = p.grid().things;
    const plain = await load({ url: '/?all=continue&sort=unwatched' });
    return { seen, forward, link: link.grid().sort, other: plain.grid().sort };
  },

  // The filters: chosen, chosen again, beside an order, and the way back.
  async filters() {
    const p = await load();
    await p.open('movies');
    const prevented = await p.filter('unseen');
    const unseen = { at: p.at(), ...p.grid(), focus: p.doc.activeElement.getAttribute('data-grid-filter'), say: p.doc.querySelectorAll('[role="status"]').map((n) => n.textContent).filter((t) => /All titles/.test(t)).pop() };
    await p.choose('az');
    const sorted = { at: p.at(), things: p.grid().things };
    await p.filter('unseen');
    const failed = { at: p.at(), filters: p.grid().filters };
    await p.choose('added');
    await p.filter('unseen');
    const off = { at: p.at(), filters: p.grid().filters };
    const tab = p.press(p.doc.querySelectorAll('[data-grid-filter]')[1], { metaKey: true });
    await p.step(-1);
    const back = { at: p.at(), grid: p.grid() };
    await p.step(1);
    return { prevented, unseen, sorted, failed, off, tab, back, forward: { at: p.at(), filters: p.grid().filters } };
  },

  // The chosen filter stands in sight as the grid opens, where they scroll.
  async chosenInSight() {
    const own = Node.prototype.getBoundingClientRect;
    const went = [];
    const scrollTo = Node.prototype.scrollTo;
    Node.prototype.getBoundingClientRect = function () {
      if (this.classList.contains('watch-all__filters')) return { left: 0, right: 390, width: 390, top: 0, bottom: 44, height: 44 };
      const n = this.hasAttribute('data-grid-filter') ? this.parentNode.querySelectorAll('[data-grid-filter]').indexOf(this) : 0;
      return { left: n * 100, right: n * 100 + 90, width: 90, top: 0, bottom: 44, height: 44 };
    };
    Node.prototype.scrollTo = function (o) { if (this.classList.contains('watch-all__filters')) went.push([o.left, o.behavior]); };
    try {
      await load({ admin: true, url: '/?all=library&type=kept&sort=size', motion: true });
      return went;
    } finally { Node.prototype.getBoundingClientRect = own; Node.prototype.scrollTo = scrollTo; }
  },

  // A filter tabbed to off the screen is brought into it; one on it stays where it is.
  async tabbedInSight() {
    const own = Node.prototype.getBoundingClientRect;
    const scrollTo = Node.prototype.scrollTo;
    const went = [];
    Node.prototype.getBoundingClientRect = function () {
      if (this.classList.contains('watch-all__filters')) return { left: 0, right: 390, width: 390, top: 0, bottom: 44, height: 44 };
      const n = this.hasAttribute('data-grid-filter') ? this.parentNode.querySelectorAll('[data-grid-filter]').indexOf(this) : 0;
      return { left: n * 100, right: n * 100 + 90, width: 90, top: 0, bottom: 44, height: 44 };
    };
    Node.prototype.scrollTo = function (o) { if (this.classList.contains('watch-all__filters')) went.push([o.left, o.behavior]); };
    try {
      const p = await load({ admin: true, url: '/?all=library', motion: true });
      const chips = p.doc.querySelectorAll('.watch-all__filters [data-grid-filter]');
      const tab = (chip) => { for (let a = chip; a; a = a.parentNode) (a.listeners.focusin || []).forEach((fn) => fn({ target: chip })); };
      tab(chips[1]);
      const out = { near: went.length };
      tab(chips[4]);
      out.far = went;
      return out;
    } finally { Node.prototype.getBoundingClientRect = own; Node.prototype.scrollTo = scrollTo; }
  },

  // A filter of no titles is not offered, unless it is the one shown; the filters' ends fade as a row's do.
  async zeroFilters() {
    const offered = (p) => p.doc.querySelectorAll('.watch-all__filters [data-grid-filter]').filter((a) => !a.hidden).map((a) => a.getAttribute('data-grid-filter'));
    const followed = [];
    let refreshed = 0;
    const p = await load({ admin: true, url: '/?all=library', rows: { init() {}, followEdges: (n) => { followed.push(n.className); return () => refreshed++; } } });
    const out = { all: offered(p), followed };
    const evicted = () => ({ ...titles('evicted', [], null, 0), empty: { title: 'None', link: 'Show all titles', href: '/?all=library', filter: '' } });
    const q = await load({ admin: true, url: '/?all=library&type=evicted', routes: { '/api/watch/library/library/row?limit=60&type=evicted': evicted } });
    out.shown = offered(q);
    // Showing or hiding a filter is told to the fade at the ends, which a scroll or resize would not tell.
    const before = refreshed;
    await p.filter('kept');
    out.refreshed = refreshed > before;
    // Pressed again, it goes, and hands the focus to All.
    await q.filter('evicted');
    out.left = [offered(q), q.doc.activeElement.getAttribute('data-grid-filter')];
    return out;
  },

  // An empty filter leads back to All, and its link goes with it.
  async emptyFilter() {
    const none = () => ({ ...titles('unseen', [], null, 0), empty: { title: 'None', link: 'Show all titles', href: '/?all=library', filter: '' } });
    const p = await load({ routes: { '/api/watch/library/library/row?limit=60&type=unseen': none } });
    await p.open('movies');
    await p.filter('unseen');
    const link = p.doc.querySelector('.grid-empty__link');
    const says = link.textContent;
    link.focus();
    p.press(link);
    await p.settle();
    return { says, at: p.at(), things: p.grid().things, focus: p.doc.activeElement.getAttribute('data-grid-filter'), chip: p.doc.activeElement.classList.contains('fpill') };
  },

  // A filter or an order chosen while the posters still travel is taken; on the way back it is not.
  async whileItOpens() {
    const run = async (act) => {
      const p = await load({ motion: true });
      Node.prototype.animate = () => ({ cancel() {}, onfinish: null });
      try {
        await p.open('movies');
        const moving = p.ctx.MMWatch.grid.moving();
        await act(p);
        return { moving, at: p.at(), still: p.ctx.MMWatch.grid.moving(), things: p.grid() && p.grid().things.slice(0, 2) };
      } finally { delete Node.prototype.animate; }
    };
    return { filter: await run((p) => p.filter('unseen')), sort: await run((p) => p.choose('az')),
      leaving: await run(async (p) => { p.ctx.MMWatch.grid.rest(); p.ctx.MMWatch.grid.close(); await p.filter('unseen'); }) };
  },

  // An admin's link to an admin's filter and order, and the menu's own heading for those.
  async admins() {
    const p = await load({ admin: true, url: '/?all=library&type=kept&sort=size' });
    p.fire('scroll');
    await p.settle();
    const open = p.grid();
    return { things: open.things, sort: open.sort, filters: open.filters, labels: await p.choose('added') };
  },

  // Evicted is anyone's, and comes newest first whatever order was chosen: the order says so and does not open.
  async evicted() {
    const counts = { ...COUNTS, evicted: 2 };
    const got = () => ({ ...titles('evicted', [7, 8], null, 2), counts, fact: 'Evicted to make room.' });
    const p = await load({ url: '/?all=library&type=evicted&sort=az', routes: { '/api/watch/library/library/row?limit=60&type=evicted&sort=az': got } });
    p.fire('scroll');
    await p.settle();
    const open = p.grid();
    const button = p.doc.getElementById('watch-all-sort');
    click(p.doc, button);
    await p.settle();
    return { at: p.at(), things: open.things, sort: open.sort, filters: open.filters, disabled: button.getAttribute('aria-disabled'),
      opened: !p.doc.getElementById('watch-all-menu').hidden, fact: p.doc.querySelector('.watch-all__fact').textContent };
  },

  // Opened with its first page in hand, from what stands over the page.
  async handedOver() {
    const p = await load({ admin: true });
    p.ctx.MMWatch.expand.library('size', 'movies', { still: true, ready: titles('movies', [6, 5], null, 2) });
    const at = { at: p.at(), things: p.grid().things, calls: p.calls.filter((c) => /library/.test(c)).length };
    p.press(p.doc.querySelector('.watch-all__back'));
    await p.settle();
    return { ...at, back: p.at() };
  },

  // The first page that could not be had is asked for again, and says so where that fails.
  async firstPageFails() {
    const p = await load({ routes: { '/api/watch/library/library/row?limit=60&type=movies': () => { throw Object.assign(new Error('no'), { status: 500 }); } } });
    await p.open('movies');
    await p.settle();
    return { n: p.grid().things.filter((t) => t !== '(skel)').length, tail: p.grid().tail };
  },

  // A row that is all on the page is put in order there.
  async continued() {
    const p = await load();
    await p.open('continue');
    const first = p.grid();
    await p.choose('az');
    return { first, sorted: p.grid().things, at: p.at(), calls: p.calls.filter((c) => /library|limit/.test(c)) };
  },

  // Only films of a row of both: those on the page, and those of every later page.
  async filtered() {
    const p = await load();
    await p.open('trending');
    const all = p.grid();
    await p.choose('tv');
    return { all: all.things, count: all.count, tail: all.tail, tv: p.grid().things, at: p.at() };
  },

  // Every batch's picks in one list, newest first, with no dates; A to Z puts them in order.
  async picks() {
    const p = await load();
    await p.open('recommended');
    await p.settle();
    const open = p.grid();
    const labels = await p.choose('az');
    return { things: open.things, sort: open.sort, labels, az: p.grid().things, pill: p.grid().sort, at: p.at() };
  },

  // The server sends more than the grid shows: opened from the row, it still shows no more than a hundred.
  async picksCapped() {
    const many = range(1, 131).map(pick);
    const p = await load({ routes: { '/api/watch/recommended?flat=1': () => recommended('b3', many, null) } });
    await p.open('recommended');
    await p.settle();
    const things = p.grid().things;
    return { n: things.length, first: things[0], last: things[things.length - 1], twice: things.length - new Set(things).size };
  },

  // A pick taken out of the row before its grid opens: Undo puts it back in the grid too, where it
  // stands in the row.
  async pickBack() {
    const p = await load({ routes: { '/api/watch/recommended?flat=1': () => recommended('b3', [pick(1), pick(3), { ...pick(4), title: 'Apple' }], null) } });
    const row = p.row('recommended');
    const taken = row.querySelectorAll('.watch-card').find((c) => c.querySelector('.watch-card__title').textContent === 'P2');
    const kept = p.ctx.MMWatch.keep.fromRow(taken, row, false, '.watch-card__link');
    await p.open('recommended');
    await p.settle();
    const before = p.grid().things;
    kept.undo();
    await p.settle();
    return { before, after: p.grid().things };
  },

  // A to Z and back put the cards the grid holds in order, asking the server for nothing.
  async picksResorted() {
    const p = await load();
    await p.open('recommended');
    await p.settle();
    const asked = p.calls.length;
    await p.choose('az');
    const az = p.grid().things;
    await p.choose('added');
    return { az, latest: p.grid().things, asked: p.calls.slice(asked) };
  },

  // An order chosen while the rest of the picks is still on its way keeps all of them.
  async picksResortedWhileLoading() {
    let release = null;
    const later = new Promise((resolve) => { release = resolve; });
    const p = await load({ routes: { '/api/watch/recommended?flat=1': () => later } });
    await p.open('recommended');
    await p.settle();
    const before = p.grid().things.filter((t) => t !== '(skel)');
    const chosen = p.choose('az');
    release(recommended('b3', [pick(1), pick(2), pick(3), { ...pick(4), title: 'Apple' }], null));
    await chosen;
    await p.settle();
    return { before, after: p.grid().things };
  },

  // Undo of a pick taken out of the row while its grid is A to Z puts it where A to Z has it,
  // and Latest then where the row has it.
  async pickBackSorted() {
    const p = await load({ routes: {
      '/api/watch/recommended': () => recommended('b3', [pick(1), { ...pick(2), title: 'Zebra' }], 'b2'),
      '/api/watch/recommended?flat=1': () => recommended('b3', [pick(1), pick(3), { ...pick(4), title: 'Apple' }], null),
    } });
    const row = p.row('recommended');
    const taken = row.querySelectorAll('.watch-card').find((c) => c.querySelector('.watch-card__title').textContent === 'Zebra');
    const kept = p.ctx.MMWatch.keep.fromRow(taken, row, false, '.watch-card__link');
    await p.open('recommended');
    await p.settle();
    await p.choose('az');
    const before = p.grid().things;
    kept.undo();
    await p.settle();
    const after = p.grid().things;
    await p.choose('added');
    return { before, after, latest: p.grid().things };
  },

  // Two picks put back one after the other while A to Z: Latest has them as the row does.
  async picksBackSorted() {
    const named = (n, title) => ({ ...pick(n), title });
    const p = await load({ routes: {
      '/api/watch/recommended': () => recommended('b3', [pick(1), named(2, 'Mango'), named(3, 'Kiwi'), named(4, 'X')], 'b2'),
      '/api/watch/recommended?flat=1': () => recommended('b3', [pick(1), named(4, 'X')], null),
    } });
    const row = p.row('recommended');
    const out = (title) => p.ctx.MMWatch.keep.fromRow(row.querySelectorAll('.watch-card')
      .find((c) => c.querySelector('.watch-card__title').textContent === title), row, false, '.watch-card__link');
    const mango = out('Mango');
    const kiwi = out('Kiwi');
    await p.open('recommended');
    await p.settle();
    await p.choose('az');
    kiwi.undo();
    mango.undo();
    await p.settle();
    const az = p.grid().things;
    await p.choose('added');
    return { az, latest: p.grid().things };
  },

  // Best for you goes by the rank the server gives each pick; those without one follow, newest first.
  async picksBest() {
    const p = await load({ routes: { '/api/watch/recommended?flat=1': () => recommended('b3',
      [{ ...pick(1), fit: 3 }, pick(2), { ...pick(3), fit: 1 }, { ...pick(4), title: 'Apple', fit: 2 }, pick(5)], null) } });
    await p.open('recommended');
    await p.settle();
    const best = { things: p.grid().things, at: p.at() };
    await p.choose('added');
    const latest = { things: p.grid().things, at: p.at() };
    await p.choose('best');
    return { best, latest, again: { things: p.grid().things, at: p.at() } };
  },

  // Opened from the row, Best for you shows the row's picks by rank at once, and the rest among them once here.
  async picksBestFromRow() {
    let release = null;
    const later = new Promise((resolve) => { release = resolve; });
    const p = await load({ routes: {
      '/api/watch/recommended': () => recommended('b3', [{ ...pick(1), fit: 3 }, { ...pick(2), fit: 1 }], 'b2'),
      '/api/watch/recommended?flat=1': () => later,
    } });
    await p.open('recommended');
    const first = p.grid().things;
    release(recommended('b3', [{ ...pick(1), fit: 3 }, { ...pick(2), fit: 1 }, { ...pick(3), fit: 2 }, { ...pick(4), title: 'Apple' }], null));
    await p.settle();
    return { first, after: p.grid().things };
  },

  // A pick put back while the grid is Best for you goes where its rank has it.
  async pickBackBest() {
    const p = await load({ routes: {
      '/api/watch/recommended': () => recommended('b3', [{ ...pick(1), fit: 2 }, { ...pick(2), fit: 1 }], 'b2'),
      '/api/watch/recommended?flat=1': () => recommended('b3', [{ ...pick(1), fit: 2 }, { ...pick(3), fit: 3 }, { ...pick(4), title: 'Apple', fit: 4 }], null),
    } });
    const row = p.row('recommended');
    const taken = row.querySelectorAll('.watch-card').find((c) => c.querySelector('.watch-card__title').textContent === 'P2');
    const kept = p.ctx.MMWatch.keep.fromRow(taken, row, false, '.watch-card__link');
    await p.open('recommended');
    await p.settle();
    const before = p.grid().things;
    kept.undo();
    await p.settle();
    return { before, after: p.grid().things };
  },

  // A pick put back while the grid is Latest keeps its row place through A to Z and back.
  async pickBackLatest() {
    const p = await load({ routes: {
      '/api/watch/recommended': () => recommended('b3', [pick(1), { ...pick(2), title: 'Zebra' }], 'b2'),
      '/api/watch/recommended?flat=1': () => recommended('b3', [pick(1), pick(3), { ...pick(4), title: 'Apple' }], null),
    } });
    const row = p.row('recommended');
    const taken = row.querySelectorAll('.watch-card').find((c) => c.querySelector('.watch-card__title').textContent === 'Zebra');
    const kept = p.ctx.MMWatch.keep.fromRow(taken, row, false, '.watch-card__link');
    await p.open('recommended');
    await p.settle();
    await p.choose('added');
    kept.undo();
    await p.settle();
    await p.choose('az');
    const az = p.grid().things;
    await p.choose('added');
    return { az, latest: p.grid().things };
  },

  // A row that shows whole has a plain heading and opens by its address alone.
  async whole() {
    const p = await load();
    const link = p.row('later').querySelector('.row-open');
    const plain = { href: link.getAttribute('href'), label: link.getAttribute('aria-label'), cue: !link.querySelector('.row-open__cue').hidden };
    const prevented = await p.open('later');
    return { plain, prevented, at: p.at(), grid: p.grid() };
  },

  // Three screens of one row bring the offer; another row's scroll takes it away and starts the count again.
  async offered() {
    const p = await load();
    const seen = [];
    for (const left of [800, 1600, 2400]) { await p.scroll('movies', left); seen.push(p.offer('movies')); }
    const cue = (id) => p.link(id).querySelector('.row-open__cue');
    const text = cue('movies').textContent;
    const endless = cue('trending').textContent;
    const label = p.link('movies').getAttribute('aria-label');
    const ways = p.row('movies').querySelectorAll('[data-row-open]').length;
    await p.scroll('continue', 100);
    const taken = p.offer('movies');
    await p.scroll('movies', 1600);
    const again = p.offer('movies');
    await p.scroll('movies', 3200);
    const back = p.offer('movies');
    const prevented = p.press(cue('movies').querySelector('.row-open__word'));
    await p.settle();
    return { seen, text, endless, label, ways, taken, again, back, prevented, at: p.at(), title: p.grid().title, left: p.offer('movies') };
  },

  // The heading moves once for each row; the offer itself comes back without it.
  async calledOnce() {
    const p = await load({ motion: true });
    const deep = async (id) => { for (const left of [800, 1600, 2400]) await p.scroll(id, left); };
    const look = () => [p.offer('movies'), p.call('movies')];
    const seen = [];
    await deep('movies');
    seen.push(look());
    // What ends inside the heading is not the heading's own motion.
    p.animation('animationend', p.link('movies').querySelector('.row-open__word'));
    seen.push(look());
    p.animation('animationend', p.link('movies'));
    seen.push(look());
    await p.scroll('movies', 0);
    seen.push(look());
    await deep('movies');
    seen.push(look());
    await deep('popular_movies');
    return { seen, other: [p.offer('popular_movies'), p.call('popular_movies')] };
  },

  // Gone back to the row's start while its heading moves; a page hidden meanwhile; a grid opened meanwhile.
  async calledOff() {
    const deep = async () => { const p = await load({ motion: true }); for (const left of [800, 1600, 2400]) await p.scroll('movies', left); return p; };
    const look = (p) => [p.offer('movies'), p.call('movies')];
    const p = await deep();
    await p.scroll('movies', 0);
    const back = look(p);
    const q = await deep();
    q.animation('animationcancel', q.link('movies'));
    const hidden = look(q);
    const r = await deep();
    r.press(r.link('movies'));
    const pressed = r.call('movies');
    await r.step(-1);
    return { back, hidden, pressed, closed: look(r) };
  },

  // Under reduced motion no animation would end it.
  async calledStill() {
    const p = await load();
    for (const left of [800, 1600, 2400]) await p.scroll('movies', left);
    return [p.offer('movies'), p.call('movies')];
  },

  // How much of its swell a heading 200px wide (80 of them See all's) has: alone, beside something, over it, by the screen's edge.
  async room() {
    const swell = async (left, top, from = 40) => {
      const p = await load();
      p.ctx.getComputedStyle = () => ({ getPropertyValue: (n) => ({ '--row-swell': '.14', '--row-chip': '.18' })[n] || '' });
      const at = (node, rect) => { node.getBoundingClientRect = () => ({ height: 20, bottom: rect.top + 20, right: rect.left + rect.width, ...rect }); };
      const link = p.link('movies');
      Object.defineProperty(p.doc.documentElement, 'clientWidth', { value: VIEW_PX });
      let room = null;
      link.style.setProperty = (n, v) => { if (n === '--row-room') room = v; };
      at(link, { left: from, top: 100, width: 200 });
      at(link.querySelector('.row-open__cue'), { left: from + 120, top: 100, width: 80 });
      if (left) {
        const other = build(p.doc, ['button', {}, 'x']);
        at(other, { left, top, width: 50 });
        p.row('movies').querySelector('.watch-row__head').appendChild(other);
      }
      for (const x of [800, 1600, 2400]) await p.scroll('movies', x);
      return room === null ? 1 : room;
    };
    return { alone: await swell(), far: await swell(290, 100), near: await swell(252, 100), touching: await swell(240, 100), under: await swell(40, 124), edge: await swell(0, 0, VIEW_PX - 220) };
  },

  // However far its few cards are scrolled, a row that is all there offers nothing; cards that leave take it back.
  async offeredWhole() {
    const p = await load();
    for (const left of [800, 1600, 2400, 3200]) await p.scroll('later', left);
    const whole = p.offer('later');
    for (const left of [800, 1600, 2400]) await p.scroll('continue', left);
    const before = p.offer('continue');
    p.row('continue').querySelectorAll('.watch-card').slice(3).forEach((c) => c.remove());
    p.ctx.MMWatch.expand.row(p.row('continue'));
    return { whole, before, after: p.offer('continue') };
  },

  // A click that is for a new tab, or for a row nobody knows, is the browser's.
  async otherClicks() {
    const p = await load({ grids: { library: 'All titles' } });
    const link = p.row('movies').querySelector('.row-open');
    return { tab: p.press(link, { metaKey: true }), unknown: p.press(p.row('continue').querySelector('.row-open')), grid: p.grid(), at: p.at() };
  },

  // A shared link: the server's cards stay the same nodes, and it goes on from its cursor.
  async cold() {
    const p = await load({ url: '/?all=movies', server: [1, 2, 3], grid: { id: 'library', total: 5, next: 'k', counts: COUNTS, fact: null },
      routes: { '/api/watch/library/library/row?limit=60&type=movies&after=k': () => titles('movies', [4, 5], null, 5) }, early: true });
    const node = p.doc.querySelector('.watch-all .watch-card');
    await p.settle();
    const open = p.grid();
    const same = p.doc.querySelector('.watch-all .watch-card') === node;
    p.press(p.doc.querySelector('.watch-all__back'));
    await p.settle();
    return { open, same, at: p.at(), rows: !p.doc.getElementById('watch-browse').hidden, entries: p.tab.entries.length };
  },

  // A shared link to a row that loads after the page: asked for once.
  async coldLater() {
    const trending = await load({ url: '/?all=trending', server: [], grid: { id: 'trending', total: null, next: null } });
    await trending.settle();
    const picks = await load({ url: '/?all=recommended', server: [], grid: { id: 'recommended', total: null, next: null } });
    await picks.settle();
    let fail = true;
    const failed = await load({ url: '/?all=popular_movies', server: [], grid: { id: 'popular_movies', total: null, next: null },
      routes: { '/api/watch/discover': () => { if (fail) throw Object.assign(new Error('no'), { status: 502 }); return { rows: [{ id: 'popular_movies', items: [tmdb(7)], next_page: null }] }; } } });
    await failed.settle();
    const tail = failed.grid().tail;
    fail = false;
    failed.doc.querySelector('.grid-fail__retry').listeners.click.forEach((fn) => fn());
    await failed.settle();
    return { trending: trending.grid().things, asked: trending.calls.filter((c) => c === '/api/watch/discover').length,
      picks: picks.grid().things, sort: picks.grid().sort, tail, retried: failed.grid().things };
  },

  // What else takes the page closes the grid without showing the rows; Back opens it again.
  async leftFor() {
    const p = await load();
    const address = p.ctx.MMWatch.address;
    await p.open('movies');
    address.push('search', address.url({ q: 'x', all: null, sort: null }));
    const left = { grid: p.grid(), rows: !p.doc.getElementById('watch-browse').hidden };
    await p.step(-1);
    const back = { at: p.at(), title: p.grid().title };
    p.press(p.doc.querySelector('.watch-all__back'));
    await p.settle();
    return { left, back, browse: { at: p.at(), grid: p.grid(), rows: !p.doc.getElementById('watch-browse').hidden } };
  },

  // Both a search and a row in the address: the search has the page. An unknown row or order: none.
  async odd() {
    const at = async (url, more) => { const p = await load({ url, ...more }); return p.grid() && [p.grid().title, p.grid().sort]; };
    return { search: await at('/?all=movies&q=x'), adminsOrder: await at('/?all=library&sort=size'), adminsFilter: await at('/?all=library&type=kept'), genre: await at('/?genre=action&all=movies'),
      unknown: await at('/?all=films'), inherited: await at('/?all=constructor'), order: await at('/?all=continue&sort=newest') };
  },

  // A row's grid keeps nothing of what a category was narrowed to.
  async afterACategory() {
    const p = await load({ url: '/?genre=action&type=movie&where=library&decade=1990s' });
    await p.open('movies');
    return p.at();
  },

  // A row changes while the page is inert under a panel; one card is itself on its way out.
  async underAPanel() {
    const p = await load();
    const row = p.row('continue');
    p.doc.getElementById('watch-page').setAttribute('inert', '');
    row.querySelector('.watch-card').setAttribute('inert', '');
    p.ctx.MMWatch.expand.row(row);
    const link = row.querySelector('.row-open');
    return { href: link.getAttribute('href'), label: link.getAttribute('aria-label'), cue: !link.querySelector('.row-open__cue').hidden, offer: link.querySelector('.row-open__cue').textContent };
  },

  // A card kept or dismissed in the grid leaves it, and the row, and comes back to both.
  async taken() {
    const p = await load();
    await p.open('continue');
    const { keep } = p.ctx.MMWatch;
    const cards = () => p.doc.querySelectorAll('.watch-card').filter((c) => c.getAttribute('data-dismiss-ref') === 'movie-42');
    const took = cards().map((c) => keep.fromRow(c, c.closest('.watch-row'), c.getClientRects().length > 0, '[data-watch-more]'));
    const gone = { things: p.grid().things, count: p.grid().count, focus: took[1].focus.closest('.watch-card').querySelector('.watch-card__title').textContent, cards: cards().length };
    took.reverse().forEach((t) => t.undo());
    const back = { things: p.grid().things, count: p.grid().count, cards: cards().length };
    // Taken and filled again since, by a sort and by closing and opening: both ends still meet.
    const refilled = async (id, ref, meanwhile) => {
      const r = await load({ url: '/?all=' + id });
      const all = r.doc.querySelectorAll('.watch-card').filter((c) => c.querySelector('.watch-card__link').getAttribute('href').endsWith('/' + ref));
      const taken = all.map((c) => r.ctx.MMWatch.keep.fromRow(c, c.closest('.watch-row'), c.getClientRects().length > 0, '[data-watch-more]'));
      await meanwhile(r);
      const control = taken.reverse().map((t) => t.undo());
      return { things: r.grid().things, count: r.grid().count, focus: control.map((c) => c && r.doc.querySelector('.watch-all').contains(c)) };
    };
    const reopen = async (r) => { r.press(r.doc.querySelector('.watch-all__back')); await r.settle(); r.tab.entries[0].url = '/?all=later'; r.fire('popstate'); await r.settle(); };
    const sorted = await refilled('continue', 42, async (r) => { await r.choose('az'); });
    const reopened = await refilled('later', 51, reopen);
    return { sorted, reopened, gone, back };
  },
};

Object.assign(scenarios, {
  // Opened by its heading, left with so few cards that the row shows whole: the heading is no link to focus any more.
  async closedWhole() {
    const p = await load();
    await p.open('continue');
    for (const n of [41, 42, 43, 44, 45]) {
      p.doc.querySelectorAll('.watch-card').filter((c) => c.getAttribute('data-dismiss-ref') === 'movie-' + n)
        .forEach((c) => p.ctx.MMWatch.keep.fromRow(c, c.closest('.watch-row'), false, '[data-watch-more]'));
    }
    p.doc.activeElement.blur();
    p.press(p.doc.querySelector('.watch-all__back'));
    await p.settle();
    const on = p.doc.activeElement;
    return [on.className, p.row('continue').contains(on), on.getAttribute('href')];
  },

  // The page's own scrolls of the rows under a grid, or while one closes, are not the person's.
  async offerUnderGrid() {
    const p = await load();
    await p.open('movies');
    for (const left of [800, 1600, 2400, 3200]) await p.scroll('movies', left);
    await p.step(-1);
    await p.scroll('movies', 3300);
    const under = p.offer('movies');
    const q = await load();
    q.ctx.MMWatch.grid.moving = () => true;
    for (const left of [800, 1600, 2400, 3200]) await q.scroll('movies', left);
    return [under, q.offer('movies')];
  },

  // Left for a search and come back to by Back: shown at once, closing to where the rows were. From then on it moves again.
  async leftAndBack() {
    const p = await load();
    const address = p.ctx.MMWatch.address;
    const { grid } = p.ctx.MMWatch;
    const opened = [];
    const open = grid.open;
    grid.open = (o) => { opened.push([!!o.instant, !!o.again]); open(o); };
    await p.open('movies');
    address.push('search', address.url({ q: 'x', all: null, sort: null }));
    await p.step(-1);
    await p.step(-1);
    await p.step(1);
    address.push('search', address.url({ q: 'x', all: null, sort: null }));
    address.replace('search', address.url({ q: null }));
    await p.open('movies');
    await p.step(-1);
    await p.step(1);
    return opened;
  },
});

const name = process.argv[2];
if (!scenarios[name]) { console.error('unknown scenario ' + name); process.exit(2); }
scenarios[name]().then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
