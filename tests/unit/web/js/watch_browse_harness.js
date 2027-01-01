// Runs the Watch page's browse scripts (core, address, keep, search, rows-load, grid, expand, making, browse, watchnext, watch-rows) against the fake DOM and
// prints the outcome of one scenario as JSON. Usage: node watch_browse_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
// The rule of downloading.js the page shares.
const realDownloading = (() => {
  const c = { document: { getElementById: () => null, addEventListener() {} }, window: {} };
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), c);
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'downloading.js'), 'utf8'), c);
  return c.window.MM.downloading;
})();
const { importing, label, left } = realDownloading;
const { Node, makeDocument, build, click: fireClick, fire, settle } = require('./fake_dom');

let pressed = null; // the element clicked last
const click = (doc, target) => { pressed = target; fireClick(doc, target); };

const HOUR = 3600 * 1000;

function card(ref, extra = {}) {
  return { ref, kind: 'movie', title: 'Title ' + ref, year: 2024, poster_url: '/api/watch/img/tmdb/w342/a.jpg',
    rating: 7.1, in_library: false, library_ref: null, href: null, download_state: null, download_pct: null, ...extra };
}

const DISCOVER = {
  ok: true, tmdb_configured: true, stale: false,
  rows: [
    { id: 'trending', title: 'Trending this week', items: [
      card('tmdb-movie-1', { in_library: true, library_ref: 'movie-11', ref: 'movie-11', href: '/watch/movie/11' }),
      card('tmdb-movie-2', { download_state: 'queued' }),
      card('tmdb-tv-3', { kind: 'show', download_state: 'downloading', download_pct: 42 }),
      card('tmdb-movie-4', { title: '<img src=x onerror=alert(1)>' }),
      card('javascript:alert(1)'),
      card('tmdb-movie-5'),
    ] },
    // Rows the home no longer draws: the server may still send them.
    { id: 'popular_movies', title: 'Popular movies', items: [card('tmdb-movie-5')] },
    { id: 'popular_tv', title: 'Popular TV', items: [card('tmdb-tv-6', { kind: 'show' })] },
  ],
};

const BATCHES = [
  { id: '2026-11-21' },
  { id: '2026-11-14' },
];

function recommended(opts = {}) {
  const batches = opts.batches || BATCHES;
  const out = { ok: true, enabled: opts.enabled !== false, batch: opts.batch || (batches.length ? batches[0].id : null),
    batches: opts.enabled === false ? [] : batches,
    items: opts.items || [card('rec-7', { reason: 'Because' }), card('rec-8')] };
  if (opts.enabled === false) out.items = [];
  out.my_refresh = opts.mine || { available: false, reason: 'not_enough_plays', next_available_at: null, running: false };
  if (opts.admin) out.refresh = opts.refresh || { available: true, next_available_at: null, running: false };
  return out;
}

function apiError(status, data) {
  const err = new Error('http ' + status);
  err.status = status;
  err.data = data;
  return err;
}

/* Watch next as _watch_next.html sends it: the AI picks choice only while picks are on, Trending
   only with TMDB, and with neither no grid. */
function watchNext(opts) {
  const picks = opts.enabled !== false;
  const trending = opts.tmdb !== false;
  const line = ['div', { class: 'rec-line' }, ['p', { class: 'rec-line__text', role: 'status' }]];
  if (!picks && !trending) return opts.admin ? [['section', { class: 'wn', id: 'watch-next' }, line]] : [];
  const pill = (id, words, on) => ['button', { class: on ? 'fpill on' : 'fpill', 'data-wn-filter': id, 'aria-pressed': on ? 'true' : 'false' }, words];
  return [['section', { class: 'wn', id: 'watch-next', 'data-wn-who': 'ann' },
    ['div', { class: 'watch-row__head wn__head' },
      ['h2', { class: 'watch-row__title', id: 'watch-next-title' }, 'Watch next'],
      ['div', { class: 'wn__filter' }, pill('all', 'All', true), pill('movie', 'Movies'), pill('tv', 'TV'),
        ...(picks ? [pill('ai', 'AI picks')] : []), ...(trending ? [pill('trending', 'Trending')] : [])],
      ['a', { class: 'wn__act wn__see', hidden: '' }, ['span', {}]],
      ['div', { class: 'wn__tools' }]],
    line,
    ['div', { class: 'wn__invite' }],
    ['p', { class: 'wn__note', hidden: '' }],
    ['div', { class: 'wn__body watch-grid-host' },
      ['div', { class: 'watch-grid', id: 'watch-next-grid' }],
      ['div', { id: 'watch-next-tail' }],
      ['div', { id: 'watch-next-end' }],
      ['p', { id: 'watch-next-said' }]],
    ['button', { class: 'wn-top', id: 'watch-next-top', 'aria-hidden': 'true' }, 'Back to top']]];
}

/* A library row of the home: *kind*, where it goes on from (*next*) and its first cards: shows by
   number (*keys*), or films with a poster (*films*, each [number, src, srcset]). */
function libraryRow(library) {
  const { kind = 'tv', next, total, keys = [], films = [] } = library;
  const shows = keys.map((k) => ['article', { class: 'watch-card', 'data-mark': 'show/' + k },
    ['a', { class: 'watch-card__link', href: '/watch/show/' + k, 'data-title-ref': 'show-' + k },
      ['span', { class: 'watch-card__poster' }, ['span', { class: 'watch-card__title' }, 'Show ' + k]], ['span', { class: 'watch-card__sub' }, 'TV']]]);
  const movies = films.map(([n, src, srcset]) => ['article', { class: 'watch-card', 'data-mark': 'movie/' + n },
    ['a', { class: 'watch-card__link', href: '/watch/movie/' + n, 'data-title-ref': 'movie-' + n },
      ['span', { class: 'watch-card__poster' }, ['img', srcset ? { src, srcset } : { src }], ['span', { class: 'watch-card__title' }, 'Film ' + n]],
      ['span', { class: 'watch-card__sub' }, 'Movie']]]);
  return ['section', { class: 'watch-row', 'data-row-id': kind, ...(total ? { 'data-row-total': String(total) } : {}) },
    ['div', { class: 'watch-row__viewport', 'data-row-kind': kind, 'data-row-next': next },
      ['div', { class: 'watch-row__scroll', 'aria-label': kind }, ...shows, ...movies]]];
}

/* A lead with Up next at its foot, as _watch_hero.html draws it; one on its way out is inert. */
function lead({ upNext, out }) {
  return ['section', { class: 'watch-banner watch-lead', ...(out ? { inert: '' } : {}) }, ['div', { class: 'watch-lead__dock' },
    ...upNext.map((ref) => ['article', { class: 'watch-card watch-lead__th', 'data-lead-dismiss': ref }])]];
}

/* The Watch page, as the server sends it. */
function page(doc, opts) {
  const leaving = (id, title) => ['article', { class: 'watch-card', 'data-keep-id': id },
    ['a', { class: 'watch-card__link', href: '/watch/movie/' + id, 'data-title-ref': 'movie-' + id }, ['span', { class: 'watch-card__poster' }, title]]];
  doc.body.appendChild(build(doc, ['div', { class: 'watch-page', id: 'watch-page' },
    ['input', { id: 'watch-search' }],
    ['div', { id: 'watch-browse' }, ...(opts.leads || []).map(lead), ['div', { class: 'watch-rows' },
      ['section', { class: 'watch-row', 'data-watch-leaving-row': '' },
        ['div', { class: 'watch-row__viewport' },
          ['div', { class: 'watch-row__scroll' }, leaving('1100', 'Leaving Film'), leaving('1101', 'Northbound')]]],
      ...(opts.library ? [libraryRow(opts.library)] : [])], ...watchNext(opts)],
    ['div', { class: 'watch-keep-menu', id: 'watch-keep-menu', hidden: '' },
      ['button', { class: 'watch-keep-menu__item', 'data-days': '30' }, 'Keep 30 days']]]));
  doc.body.appendChild(build(doc, ['script', { id: 'watch-page-data' },
    JSON.stringify({ is_admin: !!opts.admin, tmdb_configured: opts.tmdb !== false, grids: opts.grids, taste_invite: opts.invite || null, ...opts.top })]));
}

/* *routes* maps a URL to a function returning a promise; calls are recorded, but for Watch next's
   own mix, which has nothing here. The page lands on AI picks (where they are on) unless *search*
   says otherwise. */
function load(opts = {}) {
  opts = { search: '?row=recommended', ...opts };
  const doc = makeDocument();
  page(doc, opts);
  const toasts = [];
  const timers = [];
  const beats = [];
  const calls = [];
  const replaced = [];
  const pushed = [];
  const moveTo = (url) => {
    const [, pathname, search, hash] = /^([^?#]*)(\?[^#]*)?(#.*)?$/.exec(url);
    Object.assign(ctx.location, { pathname, search: search || '', hash: hash || '' });
  };
  const scrolls = [];
  const routes = Object.assign({
    'GET /api/watch/discover': () => Promise.resolve(DISCOVER),
    'GET /api/watch/recommended': () => Promise.resolve(recommended(opts)),
  }, opts.routes || {});
  const asked = [];
  const bodies = [];
  const call = (method) => (url) => {
    asked.push(method + ' ' + url);
    // The page's first ask for the picks is the person's visit; it is answered as any other.
    url = url.replace(/\?visit=1$/, '');
    if (/^\/api\/watch\/next\?/.test(url)) return Promise.resolve({ items: [], end: true, personal: true });
    calls.push(method + ' ' + url);
    const fn = routes[method + ' ' + url];
    return fn ? fn() : Promise.reject(apiError(404, {}));
  };
  const ctx = {
    document: Object.assign(doc, { dispatchEvent: () => {}, removeEventListener: () => {} }), CustomEvent: class {}, console, JSON, Array, Object, String, Math: opts.random ? Object.assign(Object.create(Math), { random: opts.random }) : Math, Promise, WeakMap, WeakSet, Date, Error,
    parseInt, parseFloat, encodeURIComponent,
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: () => {},
    setInterval: (fn) => { beats.push(fn); return beats.length; },
    clearInterval: (id) => { beats[id - 1] = null; },
    getComputedStyle: () => ({ getPropertyValue: () => '', display: 'block', paddingLeft: '0', paddingRight: '0' }),
    // Reduced motion unless a scenario asks for motion: swaps are immediate.
    matchMedia: (q) => ({ matches: !(opts.motion && /reduce/.test(q)) && !/coarse/.test(q) }),
    requestAnimationFrame: (fn) => fn(),
    MutationObserver: class { observe() {} disconnect() {} },
    innerHeight: opts.innerHeight || 900,
    innerWidth: opts.innerWidth || 1280,
    location: { pathname: '/', href: '/', search: opts.search || '', hash: opts.hash || '' },
    history: { state: null, replaceState(state, _t, url) {
      this.state = state;
      if (url !== ctx.location.pathname + ctx.location.search + ctx.location.hash) replaced.push(url);
      moveTo(url);
    }, pushState(state, _t, url) { this.state = state; pushed.push(url); moveTo(url); } },
    URLSearchParams, Map, Set,
    scrollY: opts.scrollY || 0,
    scrollBy(o) { scrolls.push(o); },
    UIFeedback: { toast: (message, o) => toasts.push({ message, opts: o }) },
    MM: { api: { poll: (fn) => fn, get: call('GET'), post: call('POST'), put: (url, body) => { bodies.push(body); return call('PUT')(url); }, messageOf: (e, f) => (e && e.data && e.data.message) || f } },
    addEventListener() {},
    removeEventListener() {},
  };
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance;
  ctx.MM.downloading = { importing, label, left };
  const checkins = [];
  if (opts.checkin) ctx.MMTaste = { openCheckin: (o) => checkins.push({ from: o.from, opener: !!o.opener && o.opener === pressed }) };
  // The sign-in address as the real api.js builds it from the page's place.
  const pageApi = { location: ctx.location, URL, addEventListener() {} };
  pageApi.window = pageApi;
  require('./fake_reach')(pageApi);
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'core/api.js'), 'utf8'), pageApi);
  ctx.MM.api.loginUrl = pageApi.MM.api.loginUrl;
  vm.createContext(ctx);
  ['core/dom.js', 'watch/core.js', 'watch/address.js', 'watch/keep.js', 'watch/search.js', 'watch/rows-load.js', 'watch/grid.js', 'watch/expand.js', 'watch/making.js', 'watch/spotlight.js', 'watch/browse.js', 'watch/watchnext.js', 'watch/top-picks.js', 'watch-rows.js']
    .forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx));
  return { ctx, doc, toasts, timers, beats, calls, asked, bodies, routes, replaced, pushed, scrolls, checkins };
}

/* Run the timers due now (the poll), in order, once each. */
async function tick(p) {
  const due = p.timers.splice(0);
  due.forEach((t) => t.fn());
  await settle();
}

/* Watch next, where the picks and what goes with them stand. */
function rec(doc) {
  return doc.getElementById('watch-next');
}

/* Press one of Watch next's choices, and let what it asks for come. */
async function choose(p, filter) {
  click(p.doc, p.doc.querySelector('[data-wn-filter="' + filter + '"]'));
  for (let i = 0; i < 4; i += 1) await settle();
}

const noPicksNote = (p) => text(p.doc.querySelector('[data-no-picks] span'));

function text(node) { return node ? node.textContent.replace(/\s+/g, ' ').trim() : null; }

function badgeOf(doc, ref) {
  const link = doc.querySelectorAll('[data-title-ref]').find((a) => a.getAttribute('data-title-ref') === ref);
  return text(link && link.querySelector('.watch-badge--state'));
}

const CARD_PX = 160;
const VIEW_PX = 800;

/* Give every row a layout: things 160px apart in an 800px view. */
function layout() {
  const define = (name, get) => Object.defineProperty(Node.prototype, name, { configurable: true, get });
  define('clientWidth', () => VIEW_PX);
  define('scrollWidth', function () { return Math.max(VIEW_PX, this.children.length * CARD_PX); });
  define('offsetLeft', function () { return this.parentNode.children.indexOf(this) * CARD_PX; });
  Node.prototype.scrollLeft = 0;
  Node.prototype.scrollTo = function (o) { this.scrollLeft = o.left; };
}

/* 'library': the scroller of the home's library row; any other: Watch next's grid, which holds
   whatever is chosen. */
function scrollerOf(p, id) {
  return p.doc.querySelector(id === 'library' ? '[data-row-kind] .watch-row__scroll' : '#watch-next-grid');
}

async function scroll(scroller, left) {
  scroller.scrollLeft = left;
  const heard = scroller.listeners.scroll;
  // The grid has no scroll of its own: its later pages come by themselves here.
  if (heard) heard.forEach((fn) => fn());
  else for (let i = 0; i < 4; i += 1) await settle();
  await settle();
}

function refsOf(scroller) { return scroller.querySelectorAll('.watch-card__link').map((a) => a.getAttribute('data-title-ref')); }

function range(from, to) { return Array.from({ length: to - from }, (_, i) => from + i); }

/* The page with New in the library's row of the films *first* and the later *pages* by number:
   each {items, next_page}, or a function returning a promise. */
function loadPages(first, pages, extra = {}) {
  layout();
  const routes = {};
  const answer = (got) => ({ items: got.items, next: got.next_page === null ? null : 'p' + got.next_page, total: 100 });
  Object.keys(pages).forEach((n) => {
    const page = pages[n];
    routes['GET /api/watch/library/recent/row?after=p' + n + '&home=1'] = () => (typeof page === 'function' ? page() : Promise.resolve(page)).then(answer);
  });
  return load({ ...extra, library: { kind: 'recent', next: 'p2', films: first }, routes: { ...routes, ...extra.routes } });
}

function pageCalls(p) { return p.calls.filter((c) => /after=/.test(c)).map((c) => Number(/after=p([0-9]+)/.exec(c)[1])); }

/* Library films: as the row's later pages give them, and as its first cards stand in the page. */
const film = (n) => ({ kind: 'movie', title: 'Film ' + n, href: '/watch/movie/' + n, poster_url: '/api/watch/img/tmdb/w342/a.jpg',
  mark_kind: 'movie', mark_key: String(n) });
const movies = (...ids) => ids.map(film);
const drawn = (...ids) => ids.map((n) => [n, '/api/watch/img/tmdb/w342/a.jpg']);

const MINE = {
  ready: { available: true, reason: null, next_available_at: null, running: false },
  wait: { available: false, reason: 'wait', next_available_at: new Date(Date.now() + 6 * 24 * HOUR - 60000).toISOString(), running: false },
  few: { available: false, reason: 'not_enough_plays', next_available_at: null, running: false },
  noKey: { available: false, reason: 'not_configured', next_available_at: null, running: false },
  running: { available: false, reason: 'running', next_available_at: null, running: true },
};

const pick = (ref, over) => card(ref, { ai_pick: true, own: /^pick/.test(ref), pick_ref: ref, ...over });
const OWN_ITEMS = [pick('pick-1', { ref: 'movie-11', in_library: true, library_ref: 'movie-11' }), pick('pick-2'), pick('rec-7')];

function lineOf(p) {
  const button = rec(p.doc).querySelector('[data-own-refresh]');
  return { text: text(rec(p.doc).querySelector('.rec-line__text')), button: text(button), off: button && button.getAttribute('aria-disabled') === 'true' };
}

/* A menu of *n* choices on the shared menu, opened by a trigger low on a 390x844 phone. */
async function longMenuOf(n) {
  const p = load({ innerHeight: 844, innerWidth: 390 });
  await settle();
  const pill = build(p.doc, ['button', { 'data-long-menu': '', 'aria-haspopup': 'menu' }, 'Choose']);
  p.doc.body.appendChild(pill);
  pill.getBoundingClientRect = () => ({ top: 500, bottom: 534, left: 20, right: 120, width: 100, height: 34 });
  const menu = build(p.doc, ['div', { class: 'watch-keep-menu', role: 'menu', hidden: '' }]);
  p.doc.body.appendChild(menu);
  p.ctx.MMWatch.keep.menu(menu, {
    trigger: '[data-long-menu]',
    fill() {
      menu.textContent = '';
      for (let i = 0; i < n; i++) {
        menu.appendChild(build(p.doc, ['button', { class: 'watch-keep-menu__item', role: 'menuitemradio', tabindex: '-1' }, 'Choice ' + i]));
      }
    },
    choose() {},
  });
  return { p, pill, menu };
}

const scenarios = {
  // Pages shift (a title again) and one is all repeats: none twice.
  async pagesToTheEnd() {
    const p = loadPages(drawn(1, 2, 2), {
      2: { items: movies(2, 3), next_page: 3 },
      3: { items: movies(1, 3), next_page: 4 },
      4: { items: movies(4), next_page: null },
    });
    await settle();
    const scroller = scrollerOf(p, 'library');
    await scroll(scroller, 0);
    await scroll(scroller, 0);
    return { refs: refsOf(scroller), calls: pageCalls(p), things: scroller.children.length,
      next: scroller.parentNode.classList.contains('has-next'), more: scroller.parentNode.hasAttribute('data-row-more') };
  },

  // While a page is on its way: one request, placeholders, and Next stays at the very end.
  async pageOnItsWay() {
    let answer;
    const p = loadPages(drawn(...range(0, 20)), { 2: () => new Promise((resolve) => { answer = resolve; }) });
    await settle();
    const scroller = scrollerOf(p, 'library');
    const far = { calls: pageCalls(p).length };
    for (const left of [100, 700, 800, 1760]) await scroll(scroller, left);
    const waiting = { calls: pageCalls(p), things: scroller.children.length, busy: scroller.getAttribute('aria-busy'),
      hidden: scroller.querySelectorAll('.watch-card--skel').every((n) => n.getAttribute('aria-hidden') === 'true'),
      next: scroller.parentNode.classList.contains('has-next') };
    const left = scroller.scrollLeft;
    answer({ items: movies(...range(20, 40)), next_page: 3 });
    await settle();
    return { far, waiting, kept: scroller.scrollLeft === left, cards: refsOf(scroller).length, things: scroller.children.length,
      busy: scroller.getAttribute('aria-busy') };
  },

  // A row with plenty left to scroll asks for nothing.
  async pageNotNear() {
    const p = loadPages(drawn(...range(0, 40)), { 2: { items: [], next_page: null } });
    await settle();
    await scroll(scrollerOf(p, 'library'), 0);
    return pageCalls(p);
  },

  // Repeats for ever: the row gives up and is finished.
  async pagesOfRepeats() {
    const pages = {};
    range(2, 40).forEach((n) => { pages[n] = { items: movies(1), next_page: n + 1 }; });
    const p = loadPages(drawn(1), pages);
    await settle();
    const scroller = scrollerOf(p, 'library');
    await scroll(scroller, 0);
    for (let i = 0; i < 10; i++) await settle();
    return { calls: pageCalls(p).length, things: scroller.children.length, more: scroller.parentNode.hasAttribute('data-row-more') };
  },

  // A page that fails: Try again at the end of the row, by its button and by Next.
  async pageFailed() {
    let fail = true;
    const p = loadPages(drawn(1), {
      2: () => (fail ? Promise.reject(apiError(502, {})) : Promise.resolve({ items: movies(1, 2, 3), next_page: 3 })),
      3: () => Promise.reject(apiError(502, {})),
    });
    await settle();
    const scroller = scrollerOf(p, 'library');
    await scroll(scroller, 0);
    await scroll(scroller, 10);
    const tile = () => scroller.querySelector('.watch-row__more');
    const failed = { calls: pageCalls(p), things: scroller.children.length, text: text(tile()), toasts: p.toasts.length,
      next: scroller.parentNode.classList.contains('has-next') };
    const button = tile().querySelector('button');
    button.focus();
    button.listeners.click.forEach((fn) => { fn(); fn(); }); // pressed twice
    await settle();
    const still = { calls: pageCalls(p), toasts: p.toasts.map((t) => t.message), busy: button.getAttribute('aria-busy'),
      focus: p.doc.activeElement === button };
    fail = false;
    scroller.scrollLeft = scroller.scrollWidth - VIEW_PX;
    scroller.parentNode.querySelector('.watch-row__arrow--next').listeners.click.forEach((fn) => fn());
    await settle();
    return { failed, still, refs: refsOf(scroller), calls: pageCalls(p),
      focus: p.doc.activeElement.getAttribute('data-title-ref'), tiles: scroller.querySelectorAll('.watch-row__more').length };
  },

  // Asked too often: it waits longer each time, says nothing, and after a while offers Try again.
  async pageTooMany() {
    const p = loadPages(drawn(1), { 2: () => Promise.reject(apiError(429, {})) });
    await settle();
    const scroller = scrollerOf(p, 'library');
    await scroll(scroller, 0);
    const quiet = { tile: !!scroller.querySelector('.watch-row__more'), skel: scroller.querySelectorAll('.watch-card--skel').length };
    await scroll(scroller, 5);
    const calls = pageCalls(p).length;
    const waits = [];
    while (p.timers.length) {
      waits.push(p.timers[0].ms);
      await tick(p);
    }
    return { quiet, calls, waits, total: pageCalls(p).length, tile: !!scroller.querySelector('.watch-row__more'), toasts: p.toasts.length };
  },

  // Posters far off lose their picture and get it back near; the cards stay.
  // With argv[3] 'own', each a library poster, which has widths to choose from.
  async farPosters() {
    const own = process.argv[3] === 'own';
    const first = range(0, 100).map((n) => (own ? [n, '/api/poster/1?w=200', '/api/poster/1?w=200 1x, /api/poster/1?w=480 2x'] : drawn(n)[0]));
    const p = loadPages(first, { 2: { items: [], next_page: null } });
    await settle();
    const scroller = scrollerOf(p, 'library');
    const src = (i) => scroller.querySelectorAll('.watch-card')[i].querySelector('img').getAttribute(own ? 'srcset' : 'src');
    await scroll(scroller, 0);
    const atStart = [src(0), src(99)];
    await scroll(scroller, 99 * CARD_PX - VIEW_PX);
    const atEnd = [src(0), src(98)];
    await scroll(scroller, 0);
    return { atStart, atEnd, back: src(0), cards: scroller.querySelectorAll('.watch-card').length };
  },

  // A library poster is asked for at card size; TMDB's own are left as they come.
  async cardPosters() {
    const own = (ref, url) => card('tmdb-movie-' + ref, { poster_url: url });
    const items = [own('1', '/api/poster/1'), own('2', '/api/poster/2?w=200'), card('tmdb-movie-3')];
    const p = load({ routes: { 'GET /api/watch/discover': () => Promise.resolve({ rows: [{ id: 'trending', items }] }) } });
    await choose(p, 'trending');
    const scroller = scrollerOf(p, 'trending');
    return [...scroller.querySelectorAll('.watch-card')].map((c) => [c.querySelector('img').getAttribute('src'), c.querySelector('img').getAttribute('srcset')]);
  },

  // The picks go on to older batches from the one the row starts at, past one that is gone.
  async olderPicks() {
    layout();
    const older = (batch, start) => 'GET /api/watch/recommended?batch=' + batch + '&start=' + start;
    const batches = [...BATCHES, { id: '2026-11-07' }, { id: '2026-10-31' }];
    const p = load({ batches, routes: {
      'GET /api/watch/discover': () => Promise.resolve({ rows: [] }),
      'GET /api/watch/recommended': () => Promise.resolve({ ...recommended({ batches }), next_batch: '2026-11-14' }),
      [older('2026-11-14', '2026-11-21')]: () => Promise.resolve({ ...recommended({ batch: '2026-11-14', items: [card('rec-9'), card('rec-10', { title: 'Title rec-7' })] }), next_batch: '2026-11-07' }),
      [older('2026-11-07', '2026-11-21')]: () => Promise.reject(apiError(404, {})),
      [older('2026-10-31', '2026-11-21')]: () => Promise.resolve({ ...recommended({ batch: '2026-10-31', items: [card('rec-12'), card('rec-13', { title: 'Title rec-9' })] }), next_batch: null }),
    } });
    await settle();
    await scroll(scrollerOf(p, 'recommended'), 0);
    const first = { refs: refsOf(scrollerOf(p, 'recommended')), more: scrollerOf(p, 'recommended').parentNode.hasAttribute('data-row-more') };
    return first;
  },

  // The batch the row starts at is gone; the one it goes on to is not.
  async goneStart() {
    layout();
    const p = load({ batches: BATCHES, routes: {
      'GET /api/watch/discover': () => Promise.resolve({ rows: [] }),
      'GET /api/watch/recommended': () => Promise.resolve({ ...recommended(), next_batch: '2026-11-14' }),
      'GET /api/watch/recommended?batch=2026-11-14': () => Promise.resolve({ ...recommended({ batch: '2026-11-14', items: [card('rec-9')] }), next_batch: '2026-11-07' }),
      'GET /api/watch/recommended?batch=2026-11-07&start=2026-11-14': () => Promise.resolve({ ...recommended({ batch: '2026-11-07', items: [card('rec-10')] }), next_batch: null }),
    } });
    await settle();
    await scroll(scrollerOf(p, 'recommended'), 0);
    return refsOf(scrollerOf(p, 'recommended'));
  },

  // Every batch the row goes on to is gone, and the last is one the menu does not know.
  async goneBatches() {
    layout();
    const p = load({ batches: BATCHES, routes: {
      'GET /api/watch/discover': () => Promise.resolve({ rows: [] }),
      'GET /api/watch/recommended': () => Promise.resolve({ ...recommended(), next_batch: '2020-01-01' }),
    } });
    await settle();
    await scroll(scrollerOf(p, 'recommended'), 0);
    return { refs: refsOf(scrollerOf(p, 'recommended')), asked: p.calls.length };
  },

  // The row has no batch to start at, and the first older batch is gone: the same address is not asked twice.
  async goneWithoutStart() {
    layout();
    const p = load({ batches: BATCHES, routes: {
      'GET /api/watch/discover': () => Promise.resolve({ rows: [] }),
      'GET /api/watch/recommended': () => Promise.resolve({ ...recommended(), batch: null, next_batch: '2026-11-14' }),
    } });
    await settle();
    await scroll(scrollerOf(p, 'recommended'), 0);
    return p.calls.filter((c) => c.indexOf('batch=2026-11-14') > 0);
  },

  // Picks of one name, kind and year: another TMDB id is another title, the same or an unknown one is not.
  async picksOfOneName() {
    layout();
    const twin = (ref, id, extra) => pick(ref, { title: 'Twin', tmdb_id: id, ...extra });
    const p = load({ batches: BATCHES, routes: {
      'GET /api/watch/discover': () => Promise.resolve({ rows: [] }),
      'GET /api/watch/recommended': () => Promise.resolve({ ...recommended({ items: [twin('pick-1', 11), twin('rec-1', 12), twin('rec-2', 11, { title: 'Twin renamed' })] }), next_batch: '2026-11-14' }),
      'GET /api/watch/recommended?batch=2026-11-14&start=2026-11-21': () => Promise.resolve({ ...recommended({ batch: '2026-11-14',
        items: [twin('rec-3', 13), twin('rec-4', 12), twin('rec-5', null), twin('rec-6', 11, { kind: 'show' })] }), next_batch: null }),
    } });
    await settle();
    await scroll(scrollerOf(p, 'recommended'), 0);
    return refsOf(scrollerOf(p, 'recommended'));
  },

  // New picks arrive while an older batch is on its way: the grid starts again without it.
  async refreshedWhileLoading() {
    layout();
    let answer;
    let done = false;
    const p = load({ batches: BATCHES, routes: {
      'GET /api/watch/discover': () => Promise.resolve({ rows: [] }),
      'GET /api/watch/recommended': () => Promise.resolve(done ? recommended({ mine: MINE.wait, items: [pick('pick-30')] }) : { ...recommended({ mine: MINE.ready }), next_batch: '2026-11-14' }),
      'GET /api/watch/recommended?batch=2026-11-14&start=2026-11-21': () => new Promise((resolve) => { answer = resolve; }),
      'POST /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'started' }),
      'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'done' }),
    } });
    await settle();
    const old = refsOf(scrollerOf(p, 'recommended'));
    click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
    await settle();
    done = true;
    await tick(p);
    answer({ ...recommended({ batch: '2026-11-14', items: [card('rec-9')] }), next_batch: null });
    await settle();
    return { old, now: refsOf(scrollerOf(p, 'recommended')) };
  },

  // Titles that could not be had say so with Try again; pressed with the keyboard it brings them,
  // and the focus goes to the first.
  async failedThenTriedAgain() {
    const run = async (filter, url, ok) => {
      let fail = true;
      const p = load({ search: '', routes: { ['GET ' + url]: () => (fail ? Promise.reject(apiError(502, {})) : Promise.resolve(ok)) } });
      await choose(p, filter);
      const said = text(p.doc.querySelector('#watch-next-tail .grid-fail span'));
      const button = p.doc.querySelector('[data-wn-retry]');
      button.focus();
      fail = false;
      click(p.doc, button);
      for (let i = 0; i < 4; i += 1) await settle();
      return { said, left: p.doc.querySelectorAll('.grid-fail').length, focus: p.doc.activeElement.getAttribute('data-title-ref') };
    };
    return { trending: await run('trending', '/api/watch/discover', DISCOVER),
      ai: await run('ai', '/api/watch/recommended', recommended()) };
  },

  // Trending's cards: their refs, addresses, kinds and badges, and a title that looks like markup.
  async trendingCards() {
    const p = load({ admin: true });
    await choose(p, 'trending');
    const links = scrollerOf(p, 'trending').querySelectorAll('[data-title-ref]');
    return {
      refs: links.map((a) => a.getAttribute('data-title-ref')),
      hrefs: links.map((a) => a.getAttribute('href')),
      kinds: links.map((a) => [a.getAttribute('data-title-ref'), a.getAttribute('data-kind')]),
      badges: ['movie-11', 'tmdb-movie-2', 'tmdb-tv-3', 'tmdb-movie-4'].map((r) => badgeOf(p.doc, r)),
      hostileTitle: scrollerOf(p, 'trending').querySelectorAll('.watch-card__title')[3].querySelectorAll('*')
        .filter((n) => !n.classList.contains('watch-card__word') || n.children.length).length,
    };
  },

  // The line under the heading with each choice pressed.
  async lineByChoice() {
    const at = async (mine, opts = {}) => {
      const p = load({ mine, items: OWN_ITEMS, ...opts });
      for (let i = 0; i < 4; i += 1) await settle();
      const said = {};
      for (const filter of ['ai', 'all', 'movie', 'tv', 'trending']) {
        if (filter !== 'ai') await choose(p, filter);
        said[filter] = text(rec(p.doc).querySelector('.rec-line__text'));
      }
      return said;
    };
    return {
      plays: await at(MINE.ready),
      off: await at({ ...MINE.noKey, reason: 'off' }),
      paused: await at({ ...MINE.noKey, reason: 'paused', resumes: '1 January' }),
      noKeyViewer: await at(MINE.noKey),
      noKeyAdmin: await at(MINE.noKey, { admin: true }),
      busy: await at(MINE.running),
    };
  },

  // See all is there only under AI picks, with the count of them all, and under Trending.
  async seeAll() {
    const look = (p) => {
      const see = rec(p.doc).querySelector('.wn__see');
      return see.hasAttribute('hidden') ? null : [text(see), see.getAttribute('href'), see.getAttribute('data-row-open')];
    };
    const p = load({ routes: { 'GET /api/watch/recommended': () => Promise.resolve({ ...recommended(), total: 41 }) } });
    for (let i = 0; i < 4; i += 1) await settle();
    const ai = look(p);
    await choose(p, 'all');
    const all = look(p);
    await choose(p, 'trending');
    const trending = look(p);
    const none = load({ items: [], batches: [] });
    for (let i = 0; i < 4; i += 1) await settle();
    return { ai, all, trending, none: look(none) };
  },

  // /recommended lands with ?row=recommended: the marker leaves the address, keeping an old
  // #recommendation-<id>, and Watch next (970px down) comes up under the top bar.
  async landOnRecommended() {
    const rect = Node.prototype.getBoundingClientRect;
    Node.prototype.getBoundingClientRect = function () {
      return this.getAttribute('id') === 'watch-next'
        ? { top: 970, bottom: 1200, left: 0, right: 1280, width: 1280, height: 230 } : rect.call(this);
    };
    const run = async (opts) => {
      const p = load(opts);
      const replacedAtOnce = p.replaced.slice();
      await settle();
      return { replacedAtOnce, scrolls: p.scrolls };
    };
    return {
      landed: await run({ search: '?row=recommended', hash: '#recommendation-5' }),
      withMotion: await run({ search: '?view=rows&row=recommended', motion: true }),
      plain: await run({ search: '' }),
      picksOff: await run({ search: '?row=recommended', enabled: false }),
      alreadyScrolled: await run({ search: '?row=recommended', scrollY: 300 }),
    };
  },

  // A held title that is leaving says when, beside what else its badges say, and a Keep of it is known by its card.
  async leavingCards() {
    const items = [card('movie-11', { in_library: true, href: '/watch/movie/11', leaving_days: 2, keep_id: '11' }), card('tmdb-movie-2', { leaving_days: null, keep_id: null })];
    const p = load({ items, routes: { 'GET /api/watch/discover': () => Promise.resolve({ ...DISCOVER, rows: [{ ...DISCOVER.rows[0], items }] }) } });
    for (let i = 0; i < 4; i += 1) await settle();
    const seen = [];
    for (const filter of ['ai', 'trending']) {
      if (filter !== 'ai') await choose(p, filter);
      seen.push(scrollerOf(p, filter).querySelectorAll('.watch-card').map((c) => [
        c.getAttribute('data-keep-id'), text(c.querySelector('.watch-badge--leaving .watch-badge__short')), c.querySelectorAll('.watch-badge--leaving').length]));
    }
    return seen;
  },

  // A detail reports a new download state: every card of that title changes its badge.
  async titleChanged() {
    const p = load();
    await choose(p, 'trending');
    const send = (detail) => (p.doc.listeners['mm:title-changed'] || []).forEach((fn) => fn({ detail }));
    send({ ref: 'tmdb-movie-5', download_state: 'queued', download_pct: null });
    const queued = badgeOf(p.doc, 'tmdb-movie-5');
    send({ ref: 'tmdb-movie-5', download_state: 'queued', download_pct: null, download_says: { text: 'Not found yet', icon: 'i-magnifying-glass' } });
    const says = badgeOf(p.doc, 'tmdb-movie-5');
    send({ ref: 'tmdb-movie-5', download_state: 'downloading', download_pct: 42 });
    const downloading = badgeOf(p.doc, 'tmdb-movie-5');
    send({ ref: 'tmdb-movie-5', download_state: 'downloading', download_pct: 100 });
    const importing = badgeOf(p.doc, 'tmdb-movie-5');
    send({ ref: 'tmdb-movie-5', download_state: 'in_library', download_pct: null });
    return { queued, says, downloading, importing, inLibrary: badgeOf(p.doc, 'tmdb-movie-5') };
  },

  // A detail opened from a result reports its state: the pick of the same title, kind and year shows it too.
  async titleChangedOnAnotherRef() {
    const same = { title: 'Title tmdb-movie-5' };
    const p = load({ items: [card('rec-9', same), card('rec-10', { ...same, year: 1999 }), card('rec-11', { ...same, kind: 'show' })] });
    for (let i = 0; i < 4; i += 1) await settle();
    // The title itself stands elsewhere on the page: the grid holds no title twice.
    p.doc.querySelector('[data-watch-leaving-row] .watch-row__scroll').appendChild(p.ctx.MMWatch.browse.card(card('tmdb-movie-5')));
    const send = (detail) => (p.doc.listeners['mm:title-changed'] || []).forEach((fn) => fn({ detail }));
    send({ ref: 'tmdb-movie-5', download_state: 'queued', download_pct: null, title: same.title, kind: 'movie', year: 2024 });
    const at = () => ['tmdb-movie-5', 'rec-9', 'rec-10', 'rec-11'].map((ref) => badgeOf(p.doc, ref));
    const queued = at();
    send({ ref: 'tmdb-movie-5', download_state: 'downloading', download_pct: 42, title: same.title, kind: 'movie', year: 2024 });
    return { queued, downloading: at() };
  },

  // Two titles of one name, kind and year: a card follows the one of its own id, whatever its ref.
  async titleChangedOfANamesake() {
    const same = { title: 'Title tmdb-movie-5' };
    const p = load();
    await settle();
    const shelf = p.doc.querySelector('[data-watch-leaving-row] .watch-row__scroll');
    [card('tmdb-movie-6', same), card('movie-100', { ...same, tmdb_ref: 'tmdb-movie-6' }),
      card('movie-101', { title: 'Renamed', tmdb_ref: 'tmdb-movie-5' }), card('rec-9', { ...same, tmdb_ref: 'tmdb-movie-6' })]
      .forEach((item) => shelf.appendChild(p.ctx.MMWatch.browse.card(item)));
    const detail = { ref: 'rec-50', tmdb_ref: 'tmdb-movie-5', download_state: 'queued', download_pct: null,
      title: same.title, kind: 'movie', year: 2024 };
    (p.doc.listeners['mm:title-changed'] || []).forEach((fn) => fn({ detail }));
    return ['tmdb-movie-6', 'movie-100', 'movie-101', 'rec-9'].map((ref) => badgeOf(p.doc, ref));
  },

  // Recommendations switched off, with and without TMDB: an admin is told, with the way to
  // Settings; a viewer is told nothing and has no tool for picks.
  async recsOff() {
    const look = async (opts) => {
      const p = load({ enabled: false, checkin: true, ...opts });
      for (let i = 0; i < 4; i += 1) await settle();
      const line = rec(p.doc) && rec(p.doc).querySelector('.rec-line__text');
      const link = line && line.querySelector('a');
      return { said: text(line) || '', link: link && link.getAttribute('href'),
        tools: p.doc.querySelectorAll('.row-tool, [data-wn-taste]').length };
    };
    return {
      viewer: await look({}),
      admin: await look({ admin: true }),
      viewerNoTmdb: await look({ tmdb: false }),
      adminNoTmdb: await look({ admin: true, tmdb: false }),
    };
  },

  // No picks at all: what the first ones are, and for an admin the way to make them.
  async noPicks() {
    const at = async (opts) => {
      const p = load({ items: [], batches: [], ...opts });
      for (let i = 0; i < 4; i += 1) await settle();
      const go = rec(p.doc).querySelector('[data-no-picks] button');
      if (go) click(p.doc, go);
      return [noPicksNote(p), text(rec(p.doc).querySelector('.rec-line__text')), go && text(go), p.checkins];
    };
    return { viewer: await at({}), admin: await at({ admin: true }), noKey: await at({ admin: true, mine: MINE.noKey }),
      checkin: await at({ checkin: true }) };
  },

  // Someone mediaman does not know yet: with no picks the invitation stands over the titles, with
  // picks a strip does; someone whose picture moved gets the strip too.
  async invite() {
    const send = (doc, name, detail) => (doc.listeners[name] || []).forEach((fn) => fn({ detail }));
    const empty = load({ items: [], batches: [], invite: { state: 'unknown' }, checkin: true });
    await settle();
    const ci = rec(empty.doc);
    const button = ci.querySelector('[data-taste-checkin]');
    const words = [text(ci.querySelector('.rec-ci__title')), text(ci.querySelector('.rec-ci__text')),
      text(button), text(ci.querySelector('[data-taste-later]'))];
    click(empty.doc, button);
    const withPicks = load({ invite: { state: 'unknown' }, checkin: true });
    await settle();
    const card = rec(withPicks.doc).querySelectorAll('.rec-ci-card').length;
    const learning = rec(withPicks.doc).querySelector('.rec-strip');
    const learningSays = learning && [text(learning.querySelector('.rec-strip__words')), text(learning.querySelector('.rec-strip__go')),
      learning.querySelector('.rec-strip__x').getAttribute('aria-label'), learning.parentNode.className];
    const moved = load({ invite: { state: 'moved' }, checkin: true });
    await settle();
    const strip = rec(moved.doc).querySelectorAll('.rec-strip').length;
    send(moved.doc, 'mm:taste-seen', { state: null });
    const noTaste = load({ items: [], batches: [], invite: { state: 'unknown' } });
    await settle();
    const nothing = load({ items: [], batches: [], checkin: true });
    await settle();
    return {
      invitation: !!ci.querySelector('.rec-ci'),
      opened: empty.checkins,
      words, card, strip, learningSays,
      stripAfterSeen: rec(moved.doc).querySelectorAll('.rec-strip').length,
      withoutTaste: !!rec(noTaste.doc).querySelector('.rec-ci'),
      withoutInvite: !!rec(nothing.doc).querySelector('.rec-ci'),
    };
  },

  // Not now on the invitation: kept on the server, then the invitation goes, the focus moves on to
  // the chosen filter and the titles' place says there are no picks; one the server refused stays,
  // and says so.
  async inviteLater() {
    const at = async (answer) => {
      const p = load({ items: [], batches: [], invite: { state: 'unknown' }, checkin: true,
        routes: { 'PUT /api/account/taste/invite': answer } });
      await settle();
      const later = rec(p.doc).querySelector('[data-taste-later]');
      later.focus();
      click(p.doc, later);
      await settle();
      const active = p.doc.activeElement;
      return {
        label: text(later),
        put: p.calls.filter((c) => c.startsWith('PUT')),
        bodies: p.bodies,
        invitation: p.doc.querySelectorAll('.rec-ci').length,
        focus: active === p.doc.body ? 'body' : active.getAttribute('data-row-open') || active.id || active.className,
        toasts: p.toasts.map((t) => t.opts && t.opts.variant),
        opened: p.checkins.length,
        note: noPicksNote(p),
      };
    };
    return { ok: await at(() => Promise.resolve({ state: null, auto_open: false })), refused: await at(() => Promise.reject(apiError(500, {}))) };
  },

  // The strip under the row says what moved in the person's portrait, and its X puts it aside on the
  // server: the moved portrait as seen, the invitation to get to know them for a while.
  async strips() {
    const lanes = [
      { key: 'a', name: 'Slow-burn crime', share: 30, was_share: 34, new: false },
      { key: 'b', name: 'Grounded space science fiction', share: 22, was_share: 12, new: false },
      { key: 'c', name: 'Broad silly comedy', share: 9, was_share: null, new: true },
      { key: 'd', name: 'Period drama', share: 8, was_share: 8, new: false },
    ];
    const portrait = (over) => () => Promise.resolve({ portrait: { made_at: '2026-11-20T03:00:00+00:00', lanes, ...over } });
    const at = async (state, routes) => {
      const p = load({ invite: { state }, checkin: true, routes: {
        'PUT /api/account/taste/seen': () => Promise.resolve({}), 'PUT /api/account/taste/invite': () => Promise.resolve({}), ...routes } });
      await settle();
      const strip = rec(p.doc).querySelector('.rec-strip');
      const says = [text(strip.querySelector('.rec-strip__words')), text(strip.querySelector('.rec-strip__go'))];
      click(p.doc, strip.querySelector('.rec-strip__go'));
      const x = strip.querySelector('.rec-strip__x');
      click(p.doc, x);
      await settle();
      return { says, opened: p.checkins, put: p.calls.filter((c) => c.startsWith('PUT')), bodies: p.bodies,
        gone: !rec(p.doc).querySelector('.rec-strip') };
    };
    return {
      moved: await at('moved', { 'GET /api/account/taste/portrait': portrait() }),
      still: await at('moved', { 'GET /api/account/taste/portrait': portrait({ lanes: [lanes[3]] }) }),
      unread: await at('moved', { 'GET /api/account/taste/portrait': () => Promise.reject(apiError(500, {})) }),
      learning: await at('unknown', {}),
    };
  },

  // Answers that make picks, given from the invitation: it gives way at once to the picks being
  // made, which are asked for again, less often each time, until they come or it is time to stop.
  async making() {
    const send = (doc, name, detail) => (doc.listeners[name] || []).forEach((fn) => fn({ detail }));
    const at = async (comes) => {
      let asks = 0;
      const p = load({ items: [], batches: [], invite: { state: 'unknown' }, checkin: true, routes: {
        'GET /api/watch/recommended': () => {
          asks += 1;
          return Promise.resolve(asks > comes ? recommended({ items: [pick('pick-1'), pick('pick-2')] }) : recommended({ items: [], batches: [] }));
        } } });
      await settle();
      const before = asks;
      send(p.doc, 'mm:taste-changed', { answered: true, picks: true });
      await settle();
      const out = { invitation: p.doc.querySelectorAll('.rec-ci').length, working: !!rec(p.doc).querySelector('.rec-line .ai-label'),
        says: text(rec(p.doc).querySelector('.rec-line__text')), waits: [] };
      for (let i = 0; i < 40 && p.timers.length; i += 1) {
        const due = p.timers.splice(0);
        due.forEach((t) => out.waits.push(t.ms));
        due.forEach((t) => t.fn());
        await settle();
      }
      for (let i = 0; i < 4; i += 1) await settle();
      out.asked = asks - before;
      out.still = !!rec(p.doc).querySelector('.rec-line .ai-label');
      out.after = rec(p.doc).querySelectorAll('.watch-card').length;
      return out;
    };
    return { comes: await at(3), never: await at(Infinity) };
  },

  // Answers whose picks were held: the invitation gives way to where the picks stand, and a later
  // visit's row says the same, today, tomorrow or on a day.
  async heldAnswers() {
    const send = (doc, name, detail) => (doc.listeners[name] || []).forEach((fn) => fn({ detail }));
    const day = (days, h, m) => { const d = new Date(Date.now()); d.setDate(d.getDate() + days); d.setHours(h, m, 0, 0); return d.toISOString(); };
    const held = { reason: 'wait', until: day(1, 9, 0) };
    const p = load({ items: [], batches: [], invite: { state: 'unknown' }, checkin: true });
    await settle();
    send(p.doc, 'mm:taste-changed', { answered: true, picks: false, held });
    await settle();
    send(p.doc, 'mm:taste-seen', { state: null });
    for (let i = 0; i < 4; i += 1) await settle();
    const out = { invitation: p.doc.querySelectorAll('.rec-ci').length, says: noPicksNote(p),
      offers: rec(p.doc).querySelectorAll('[data-taste-checkin]').map(text) };
    const visit = async (h) => {
      const v = load({ items: [], batches: [], invite: { state: 'held', held: h }, checkin: true });
      for (let i = 0; i < 4; i += 1) await settle();
      return [v.doc.querySelectorAll('.rec-ci, .rec-strip').length, noPicksNote(v)];
    };
    out.today = await visit({ reason: 'wait', until: day(0, 23, 59) });
    out.tomorrow = await visit(held);
    out.later = await visit({ reason: 'daily_limit', until: day(3, 9, 0) });
    out.off = await visit({ reason: 'off', until: null });
    return out;
  },

  // Answers whose hold has passed with no picks made yet: the row makes them from those answers,
  // showing them being made, and asks for no new answers; held again, it says until when.
  async owedPicks() {
    const at = async (answer) => {
      let asks = 0;
      const p = load({ items: [], batches: [], invite: { state: 'owed' }, checkin: true, routes: {
        'POST /api/account/taste/picks': answer,
        'GET /api/watch/recommended': () => {
          asks += 1;
          return Promise.resolve(asks > 1 ? recommended({ items: [pick('pick-1')] }) : recommended({ items: [], batches: [] }));
        } } });
      for (let i = 0; i < 4; i += 1) await settle();
      const out = { posts: p.calls.filter((c) => c.startsWith('POST')),
        making: text(rec(p.doc).querySelector('.rec-line__text')),
        invitation: p.doc.querySelectorAll('.rec-ci, .rec-strip').length, offers: rec(p.doc).querySelectorAll('[data-taste-checkin]').length,
        says: noPicksNote(p) };
      p.timers.splice(0).forEach((t) => t.fn());
      for (let i = 0; i < 4; i += 1) await settle();
      out.after = rec(p.doc).querySelectorAll('.watch-card').length;
      return out;
    };
    return {
      made: await at(() => Promise.resolve({ picks: true, held: null })),
      held: await at(() => Promise.resolve({ picks: false, held: { reason: 'off', until: null } })),
    };
  },

  // The tools of the row and every Refresh in it.
  async tools() {
    const at = async (opts) => {
      const p = load({ mine: MINE.ready, ...opts });
      await settle();
      return [rec(p.doc).querySelectorAll('[aria-haspopup]').length, rec(p.doc).querySelectorAll('.row-tool--refresh').map(text),
        p.calls.filter((c) => /recommended\/refresh/.test(c))];
    };
    const running = { available: false, next_available_at: null, running: true };
    return [await at({}), await at({ admin: true }), await at({ admin: true, refresh: running })];
  },

  // A person's own picks, one of them in the library, before a shared one; then an older batch
  // that has one of the titles again under another number.
  async ownRow() {
    layout();
    const p = load({ mine: MINE.ready, batches: BATCHES, routes: {
      'GET /api/watch/discover': () => Promise.resolve({ rows: [] }),
      'GET /api/watch/recommended': () => Promise.resolve({ ...recommended({ mine: MINE.ready, items: OWN_ITEMS }), next_batch: '2026-11-14' }),
      'GET /api/watch/recommended?batch=2026-11-14&start=2026-11-21': () => Promise.resolve({ ...recommended({ batch: '2026-11-14',
        items: [pick('pick-30', { title: 'Title pick-2' }), pick('pick-31'), pick('javascript:1')] }), next_batch: null }),
    } });
    await settle();
    const scroller = scrollerOf(p, 'recommended');
    await scroll(scroller, 0);
    return { refs: refsOf(scroller), picks: scroller.querySelectorAll('.watch-card__link').map((a) => a.getAttribute('data-pick-ref')),
      marked: scroller.querySelectorAll('.wn-why--ai .wn-why__long').map(text), line: lineOf(p),
      updated: (p.doc.listeners['mm:title-changed'].forEach((fn) => fn({ detail: { ref: 'x', title: 'Title pick-2', kind: 'movie', year: 2024, download_state: 'queued' } })), badgeOf(p.doc, 'pick-2')) };
  },

  // The rewrite of the person's taste portrait: Recommended says so from its first paint (or once the
  // check-in is left), asks until it is made, then reads its picks again in place, once.
  async tasteUpdating() {
    const NEW_ITEMS = [pick('pick-40'), pick('pick-41')];
    const setup = (opts = {}) => {
      const s = { updating: opts.updating !== false, items: OWN_ITEMS, mine: MINE.ready, portrait: () => ({ ok: true, available: true, updating: s.updating, updating_by: 'person', held: null }) };
      const p = load({ routes: {
        'GET /api/watch/recommended': () => Promise.resolve({ ...recommended({ mine: s.mine, items: s.items }), taste_updating: s.updating }),
        'GET /api/account/taste/portrait': () => { s.asked += 1; const r = s.portrait(); return r instanceof Error ? Promise.reject(r) : Promise.resolve(r); },
        'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: s.mine.running ? 'running' : 'done' }),
      } });
      s.asked = 0;
      s.p = p;
      s.look = () => {
        const line = rec(p.doc).querySelector('.rec-line');
        const b = rec(p.doc).querySelector('[data-own-refresh]');
        return { text: text(line.querySelector('.rec-line__text')), flagged: line.classList.contains('is-taste'), reel: !!rec(p.doc).querySelector('.making-reel'),
          refresh: b && { off: b.getAttribute('aria-disabled') === 'true', label: b.getAttribute('aria-label'), title: b.getAttribute('title'), words: text(b) } };
      };
      s.refs = () => rec(p.doc).querySelectorAll('[data-title-ref]').map((a) => a.getAttribute('data-title-ref'));
      return s;
    };

    // Found being made when the page loads.
    const a = setup();
    await settle();
    const atLoad = { ...a.look(), asked: a.asked };
    await tick(a.p);
    // Pressed while it runs, Refresh asks for nothing: the picks would be made from the old portrait.
    click(a.p.doc, rec(a.p.doc).querySelector('[data-own-refresh]'));
    await settle();
    const pressed = { posts: a.p.calls.filter((c) => /^POST/.test(c)), toasts: a.p.toasts.length };
    const stillMaking = { ...a.look(), asked: a.asked };
    const row = rec(a.p.doc);
    a.updating = false;
    a.items = NEW_ITEMS;
    await tick(a.p);
    const landed = { ...a.look(), refs: a.refs(), asked: a.asked, sameRow: rec(a.p.doc) === row };
    await tick(a.p);
    await tick(a.p);
    const quiet = { asked: a.asked, timers: a.p.timers.length, recalls: a.p.calls.filter((c) => c === 'GET /api/watch/recommended').length };

    // Not being made when the page loads, then the check-in is left with a style changed.
    const b = setup({ updating: false });
    await settle();
    const idle = { ...b.look(), asked: b.asked, timers: b.p.timers.length };
    b.updating = true;
    (b.p.doc.listeners['mm:taste-changed'] || []).forEach((fn) => fn({ detail: null }));
    await settle();
    const left = { ...b.look(), timers: b.p.timers.length };

    // The picks follow the portrait: they are being made when it is done.
    const c = setup();
    await settle();
    c.updating = false;
    c.mine = MINE.running;
    await tick(c.p);
    const picks = { ...c.look(), button: text(rec(c.p.doc).querySelector('[data-own-refresh]')) };

    // Picks that begin a moment after the portrait is done are found by the second look.
    const d = setup();
    await settle();
    d.updating = false;
    await tick(d.p);
    d.mine = MINE.running;
    await tick(d.p);
    const late = d.look();
    return { atLoad, pressed, stillMaking, landed, quiet, idle, left, picks, late };
  },

  // The invitations to check in wait while the portrait they would walk through is replaced, and are back after.
  async tasteUpdatingStrips() {
    const at = async (state) => {
      let updating = true;
      const p = load({ invite: { state }, checkin: true, routes: {
        'GET /api/watch/recommended': () => Promise.resolve({ ...recommended({ mine: MINE.ready, items: OWN_ITEMS }), taste_updating: updating }),
        'GET /api/account/taste/portrait': () => Promise.resolve({ ok: true, available: true, updating, portrait: { made_at: '2026-12-01T10:00:00+00:00', lanes: [] } }),
      } });
      await settle();
      const strips = () => rec(p.doc).querySelectorAll('.rec-strip').map((n) => n.hidden === true);
      const during = strips();
      updating = false;
      await tick(p);
      return { during, after: strips() };
    };
    return { moved: await at('moved'), unknown: await at('unknown') };
  },

  // Nothing is said, and nothing asked, when the AI is off, a person's taste is not being made, or what is asked fails.
  async tasteUpdatingEnds() {
    const at = async (portrait, opts = {}) => {
      const p = load({ routes: {
        'GET /api/watch/recommended': () => Promise.resolve({ ...recommended({ mine: MINE.ready, items: OWN_ITEMS }), taste_updating: opts.flag !== false }),
        'GET /api/account/taste/portrait': () => { p.asked += 1; const r = portrait(); return r instanceof Error ? Promise.reject(r) : Promise.resolve(r); },
      } });
      p.asked = 0;
      await settle();
      const first = text(rec(p.doc).querySelector('.rec-line__text'));
      for (let i = 0; i < 300 && p.timers.length; i += 1) await tick(p);
      return { first, last: text(rec(p.doc).querySelector('.rec-line__text')), asked: p.asked, timers: p.timers.length, href: p.ctx.location.href, toasts: p.toasts.length };
    };
    return {
      forever: await at(() => ({ ok: true, available: true, updating: true })),
      off: await at(() => ({ ok: true, available: false, updating: true })),
      failing: await at(() => apiError(500, {})),
      loggedOut: await at(() => apiError(401, {})),
      notFlagged: await at(() => ({ ok: true, available: true, updating: true }), { flag: false }),
    };
  },

  // The way to What you like promises picks of one's own only where they can be made now.
  async tasteWords() {
    const at = async (mine, opts = {}) => {
      const p = load({ mine, checkin: true, ...opts });
      await settle();
      const taste = rec(p.doc).querySelector('.wn__taste');
      click(p.doc, taste);
      return { words: text(taste), checkins: p.checkins, icon: taste.querySelector('.wn__taste-ico use').getAttribute('href') };
    };
    return {
      ready: await at(MINE.ready),
      wait: await at(MINE.wait),
      busy: await at(MINE.running),
      own: await at(MINE.ready, { items: OWN_ITEMS }),
      few: await at(MINE.few),
      noKey: await at(MINE.noKey),
      off: await at({ ...MINE.noKey, reason: 'off' }),
      paused: await at({ ...MINE.noKey, reason: 'paused' }),
    };
  },

  // What the line under the heading says, and whether there is a Refresh, in each state.
  async ownStates() {
    const at = async (mine, opts = {}) => {
      const p = load({ mine, ...opts });
      await settle();
      const button = rec(p.doc).querySelector('[data-own-refresh]');
      if (button) click(p.doc, button);
      return { ...lineOf(p), toasts: p.toasts.map((t) => t.message), posts: p.calls.filter((c) => /^POST/.test(c)).length };
    };
    return {
      wait: await at(MINE.wait, { items: OWN_ITEMS }),
      limit: await at({ ...MINE.wait, reason: 'daily_limit', next_available_at: new Date(Date.now() + 5 * HOUR - 60000).toISOString() }),
      few: await at(MINE.few),
      noKeyViewer: await at(MINE.noKey),
      noKeyAdmin: await at(MINE.noKey, { admin: true }),
      noClaudeKeyAdmin: await at({ ...MINE.noKey, provider: 'Claude' }, { admin: true }),
      noTmdbAdmin: await at(MINE.noKey, { admin: true, tmdb: false }),
      noTmdbViewer: await at(MINE.noKey, { tmdb: false }),
      refused: await at({ ...MINE.noKey, reason: 'unavailable' }),
      paused: await at({ ...MINE.noKey, reason: 'paused', resumes: '1 January' }),
    };
  },

  // A person has theirs made: busy, then the new picks in place and a week's wait.
  async ownRefreshDone() {
    let done = false;
    const p = load({ routes: {
      'GET /api/watch/recommended': () => Promise.resolve(done ? recommended({ mine: MINE.wait, items: OWN_ITEMS }) : recommended({ mine: MINE.ready })),
      'POST /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'started' }),
      'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: done ? 'done' : 'running' }),
    } });
    await settle();
    const section = rec(p.doc);
    const before = lineOf(p);
    const button = section.querySelector('[data-own-refresh]');
    button.focus();
    click(p.doc, button);
    click(p.doc, button);
    await settle();
    const busy = { ...lineOf(p), spinning: button.classList.contains('is-busy') };
    await tick(p);
    done = true;
    await tick(p);
    return { before, busy, after: lineOf(p), sameRow: rec(p.doc) === section, focus: p.doc.activeElement === section.querySelector('[data-own-refresh]'),
      refs: section.querySelectorAll('[data-title-ref]').map((a) => a.getAttribute('data-title-ref')),
      posts: p.calls.filter((c) => /^POST/.test(c)), toasts: p.toasts.map((t) => t.message) };
  },

  // What is shown and what a screen reader is told, from the press to the end: made, not made, or made and going on.
  async ownMaking() {
    const at = async (ended, opts = {}) => {
      let done = false;
      const p = load({ routes: {
        'GET /api/watch/recommended': () => Promise.resolve({ ...recommended(done ? ended : { mine: MINE.ready }), few_ratings: opts.few }),
        'POST /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'started' }),
        'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: done ? opts.status || 'done' : 'running' }),
      } });
      await settle();
      const line = rec(p.doc).querySelector('.rec-line');
      const said = line.querySelector('.rec-line__text');
      const told = []; // what a polite region says as its words change
      const look = () => ({ shown: text(line.querySelectorAll('.making__words').pop()), status: said.textContent, heard: !said.classList.contains('sr-only'),
        live: said.getAttribute('aria-live'), role: said.getAttribute('role'), reel: !!rec(p.doc).querySelector('.making-reel'),
        twinkles: line.classList.contains('is-making') });
      const listen = () => { if (said.getAttribute('aria-live') !== 'off' && told[told.length - 1] !== said.textContent) told.push(said.textContent); };
      const before = look();
      click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
      await settle();
      const busy = look();
      listen();
      for (let i = 0; i < 4; i += 1) { p.beats.filter(Boolean).forEach((fn) => fn()); listen(); }
      const later = look();
      const starts = p.beats.length;
      done = true;
      const ends = p.timers.filter((t) => t.ms >= 3000); // the poll
      p.timers.length = 0;
      ends.forEach((t) => t.fn());
      await settle();
      const end = look();
      listen();
      const beating = p.beats.filter(Boolean).length;
      await tick(p);
      listen();
      return { before, busy, later, starts, end, beating, after: look(), told, toasts: p.toasts.map((t) => t.message) };
    };
    return {
      made: await at({ mine: MINE.wait, items: OWN_ITEMS }),
      failed: await at({ mine: MINE.ready }, { status: 'failed' }),
      again: await at({ mine: MINE.running, items: OWN_ITEMS }),
      few: (await at({ mine: MINE.wait, items: OWN_ITEMS }, { few: true })).busy.shown,
    };
  },

  // Made once, then pressed again at a server that fails: the second press has no happy end.
  async ownMakingThenBroken() {
    let presses = 0;
    const p = load({ routes: {
      'GET /api/watch/recommended': () => Promise.resolve(recommended({ mine: MINE.ready, items: presses ? OWN_ITEMS : undefined })),
      'POST /api/watch/picks/refresh': () => (presses++ ? Promise.reject(apiError(500, {})) : Promise.resolve({ ok: true, status: 'started' })),
      'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'done' }),
    } });
    await settle();
    const line = rec(p.doc).querySelector('.rec-line');
    const shown = () => text(line.querySelectorAll('.making__words').pop());
    click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
    await settle();
    await tick(p);
    const first = shown();
    click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
    const busy = { shown: shown(), heard: !line.querySelector('.rec-line__text').classList.contains('sr-only') };
    await settle();
    return { first, busy, second: shown(), heard: !line.querySelector('.rec-line__text').classList.contains('sr-only') };
  },

  // It made none: the picks stay as they were, and it says so and can be tried again.
  async ownRefreshFailed() {
    const p = load({ mine: MINE.ready, routes: {
      'POST /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'started' }),
      'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'failed' }),
    } });
    await settle();
    for (let i = 0; i < 4; i += 1) await settle();
    const first = scrollerOf(p, 'recommended').querySelector('.watch-card');
    click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
    await settle();
    await tick(p);
    const failed = { ...lineOf(p), variant: p.toasts[0].opts.variant };
    click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
    await settle();
    return { failed, sameCards: !!first && scrollerOf(p, 'recommended').querySelector('.watch-card') === first, again: lineOf(p) };
  },

  async ownRefreshOff() {
    const p = load({ mine: MINE.ready, routes: {
      'POST /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'started' }),
      'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'failed', error: 'unavailable' }),
    } });
    await settle();
    click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
    await settle();
    await tick(p);
    return { ...lineOf(p), toasts: p.toasts.map((t) => t.message) };
  },

  // The server refuses: what it says takes the button's place, or the button waits.
  async ownRefused() {
    const at = async (error, opts) => {
      const p = load({ mine: MINE.ready, routes: {
        'POST /api/watch/picks/refresh': () => Promise.reject(error),
        'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'running' }),
      } });
      await settle();
      const button = rec(p.doc).querySelector('[data-own-refresh]');
      button.focus();
      click(p.doc, button);
      await settle();
      return { ...lineOf(p), focus: p.doc.activeElement.className.split(' ')[0], toasts: p.toasts.length, href: p.ctx.location.href };
    };
    return {
      wait: await at(apiError(429, { error: 'wait', next_available_at: MINE.wait.next_available_at })),
      few: await at(apiError(409, { error: 'not_enough_plays', next_available_at: null })),
      running: await at(apiError(409, { error: 'running', next_available_at: null })),
      broken: await at(apiError(500, {})),
      out: await at(apiError(401, {})),
    };
  },

  // The session ran out while the picks are made.
  async ownLoggedOut() {
    const at = async (status) => {
      const p = load({ mine: MINE.ready, routes: {
        'POST /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'started' }),
        'GET /api/watch/picks/refresh': () => Promise.reject(apiError(status, {})),
      } });
      await settle();
      click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
      await settle();
      await tick(p);
      return [p.ctx.location.href, p.toasts.length, p.timers.length];
    };
    return [await at(401), await at(403)];
  },

  // Found being made when the page loads, by the scan or an earlier press: the end is followed, and
  // an old failure is not told as this one's when there are new picks.
  async ownRunningAtLoad() {
    const at = async (status, items, mine) => {
      let done = false;
      const p = load({ routes: {
        'GET /api/watch/recommended': () => Promise.resolve(done ? recommended({ mine, items }) : recommended({ mine: MINE.running, items: OWN_ITEMS })),
        'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status }),
      } });
      await settle();
      const busy = lineOf(p);
      done = true;
      await tick(p);
      return { busy: busy.text, after: lineOf(p).text, toasts: p.toasts.map((t) => t.message) };
    };
    return {
      made: await at('failed', [pick('pick-40')], MINE.ready),
      none: await at('idle', OWN_ITEMS, MINE.ready),
      failed: await at('failed', OWN_ITEMS, MINE.ready),
    };
  },

  // The refresh followed ends with another, another tab's or a scan's, already running: that is followed too.
  async ownRunningElsewhere() {
    let mine = MINE.ready;
    let items = OWN_ITEMS;
    let status = 'running';
    const statuses = (p) => p.calls.filter((c) => c === 'GET /api/watch/picks/refresh').length;
    const p = load({ routes: {
      'GET /api/watch/recommended': () => Promise.resolve(recommended({ mine, items })),
      'POST /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'started' }),
      'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status }),
    } });
    await settle();
    mine = MINE.running;
    click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
    await settle();
    const busy = lineOf(p);
    status = 'failed';
    await tick(p);
    const still = { ...lineOf(p), toasts: p.toasts.length };
    mine = MINE.wait;
    items = [pick('pick-40')];
    await tick(p);
    return { busy, still, polls: statuses(p), after: lineOf(p), toasts: p.toasts.map((t) => t.message) };
  },

  // Nobody can tell how it goes, or the new picks do not load: it can be tried again.
  async ownLost() {
    const at = async (lose) => {
      let lost = false;
      const p = load({ routes: {
        'GET /api/watch/recommended': () => (lost ? Promise.reject(apiError(502, {})) : Promise.resolve(recommended({ mine: MINE.running, items: OWN_ITEMS }))),
        'GET /api/watch/picks/refresh': () => (lose === 'status' ? Promise.reject(new Error('offline')) : Promise.resolve({ ok: true, status: 'done' })),
      } });
      await settle();
      lost = true;
      for (let i = 0; i < 20 && !p.toasts.length; i += 1) await tick(p);
      return { ...lineOf(p), toasts: p.toasts.length, timers: p.timers.length };
    };
    return { status: await at('status'), picks: await at('picks') };
  },

  // It made none, and meanwhile a newer batch of only shared picks is there.
  async ownFailedNewerBatch() {
    let done = false;
    const batches = [{ id: '2026-11-22' }, ...BATCHES];
    const at = async (shared) => {
      done = false;
      const p = load({ routes: {
        'GET /api/watch/recommended': () => Promise.resolve(done ? recommended({ mine: MINE.ready, batches, items: shared })
          : recommended({ mine: MINE.ready, items: OWN_ITEMS.filter((i) => i.own === (shared[0].pick_ref === 'rec-50')) })),
        'POST /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'started' }),
        'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'failed' }),
      } });
      await settle();
      click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
      await settle();
      done = true;
      await tick(p);
      return { ...lineOf(p), refs: refsOf(scrollerOf(p, 'recommended')), toasts: p.toasts.map((t) => t.message) };
    };
    return { hadOwn: await at([pick('rec-50')]), hadNone: await at([pick('rec-51')]) };
  },

  // It made none, and that was the day's last try; or the plays it needs are gone.
  async ownFailedLast() {
    const at = async (mine) => {
      let done = false;
      const p = load({ routes: {
        'GET /api/watch/recommended': () => Promise.resolve(recommended({ mine: done ? mine : MINE.ready, items: OWN_ITEMS })),
        'POST /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'started' }),
        'GET /api/watch/picks/refresh': () => Promise.resolve({ ok: true, status: 'failed' }),
      } });
      await settle();
      click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
      await settle();
      done = true;
      await tick(p);
      return { ...lineOf(p), toasts: p.toasts.map((t) => t.message) };
    };
    return {
      limit: await at({ ...MINE.wait, reason: 'daily_limit' }),
      few: await at(MINE.few),
      noKey: await at(MINE.noKey),
    };
  },

  // An admin turned new picks on request off: the line says so, with own picks and without.
  async ownOff() {
    const off = { available: false, reason: 'off', next_available_at: null, running: false };
    const own = load({ items: OWN_ITEMS, mine: off });
    const none = load({ items: [], mine: off });
    await settle();
    return { own: lineOf(own), none: lineOf(none) };
  },

  // The day's limit passes while the page is open: the clock of the button takes its line away too.
  async ownLimitPasses() {
    const p = load({ items: OWN_ITEMS, mine: { ...MINE.wait, reason: 'daily_limit', next_available_at: new Date(Date.now() + 60000).toISOString() } });
    await settle();
    const before = lineOf(p);
    const now = Date.now();
    p.ctx.Date.now = () => now + 61000;
    await tick(p);
    const out = { before, after: lineOf(p) };
    click(p.doc, rec(p.doc).querySelector('[data-own-refresh]'));
    await settle();
    return { ...out, posts: p.calls.filter((c) => /^POST/.test(c)).length };
  },

  // On a phone Refresh has fewer words.
  async ownNarrow() {
    const at = async (mine) => {
      const p = load({ mine });
      await settle();
      return p.doc.querySelector('[data-own-refresh] .row-tool__face').getAttribute('data-narrow');
    };
    return { ready: await at(MINE.ready), wait: await at(MINE.wait), busy: await at(MINE.running) };
  },

  // The session ran out before the rows loaded: off to the login page, not a "Couldn't load".
  async loggedOutOnLoad() {
    const p = load({ routes: {
      'GET /api/watch/discover': () => Promise.reject(apiError(401, {})),
      'GET /api/watch/recommended': () => Promise.reject(apiError(401, {})),
    } });
    for (let i = 0; i < 4; i += 1) await settle();
    return { href: p.ctx.location.href, failed: p.doc.querySelectorAll('.grid-fail').length };
  },

  // Seventeen choices on a 390x844 phone, the trigger low on the screen: the menu stays on the
  // screen, scrolls inside, and End brings the last choice into view.
  async longMenu() {
    const ITEM = 46;
    const PAD = 7;
    const { p, pill, menu } = await longMenuOf(17);
    const full = 17 * ITEM + 2 * PAD;
    menu.scrollTop = 0;
    Object.defineProperty(menu, 'offsetHeight', { get: () => (menu.style.maxHeight ? parseFloat(menu.style.maxHeight) : full) });
    const box = () => {
      const top = parseFloat(menu.style.top);
      return { top, bottom: top + menu.offsetHeight };
    };
    menu.getBoundingClientRect = () => ({ ...box(), left: 0, right: 200, width: 200, height: menu.offsetHeight });
    const rect = Node.prototype.getBoundingClientRect;
    Node.prototype.getBoundingClientRect = function () {
      if (this.parentNode !== menu) return rect.call(this);
      const top = box().top + PAD + menu.children.indexOf(this) * ITEM - menu.scrollTop;
      return { top, bottom: top + ITEM - 2, left: 0, right: 200, width: 200, height: ITEM - 2 };
    };
    click(p.doc, pill);
    const opened = box();
    const items = menu.querySelectorAll('.watch-keep-menu__item');
    (p.doc.listeners.keydown || []).forEach((fn) => fn({ key: 'End', preventDefault() {} }));
    const last = items[items.length - 1];
    return {
      full,
      top: opened.top,
      bottom: opened.bottom,
      capped: menu.style.maxHeight,
      lastFocused: p.doc.activeElement === last,
      lastTop: last.getBoundingClientRect().top,
      lastBottom: last.getBoundingClientRect().bottom,
      menuTop: box().top,
      menuBottom: box().bottom,
    };
  },

  // The same menu cut short: it ends halfway down a row, so that it plainly goes on.
  async longMenuCutMidRow() {
    const ITEM = 46;
    const PAD = 7;
    const { p, pill, menu } = await longMenuOf(17);
    const full = 17 * ITEM + 2 * PAD;
    Object.defineProperty(menu, 'offsetHeight', { get: () => (menu.style.maxHeight ? parseFloat(menu.style.maxHeight) : full) });
    menu.getBoundingClientRect = () => ({ top: parseFloat(menu.style.top), bottom: parseFloat(menu.style.top) + menu.offsetHeight, left: 0, right: 200, width: 200, height: menu.offsetHeight });
    // Without its rows measured, the menu takes all the room there is.
    click(p.doc, pill);
    const room = parseFloat(menu.style.maxHeight);
    click(p.doc, pill);
    menu.clientTop = 1;
    const row = (node) => (node.parentNode === menu ? menu.children.indexOf(node) : -1);
    Object.defineProperty(Node.prototype, 'offsetTop', { configurable: true, get() { return row(this) < 0 ? 0 : PAD + row(this) * ITEM; } });
    Object.defineProperty(Node.prototype, 'offsetHeight', { configurable: true, get() { return row(this) < 0 ? 0 : ITEM; } });
    click(p.doc, pill);
    return { room, cut: parseFloat(menu.style.maxHeight), ITEM, PAD, border: 1 };
  },

  // A library row goes on from where the page's own cards end.
  async libraryRow() {
    layout();
    const item = (key, over) => ({ kind: 'show', title: 'Show ' + key, subtitle: 'TV · 2 seasons', poster_url: '/api/poster/' + key, href: '/watch/show/' + key,
      watched: false, mark_kind: 'show', mark_key: String(key), leaving_days: null, keep_id: null, ...over });
    const url = (after) => 'GET /api/watch/library/tv/row?after=' + after;
    const p = load({ library: { next: 'a=1', keys: [1, 2] }, routes: {
      'GET /api/watch/discover': () => Promise.resolve({ rows: [] }),
      [url('a%3D1')]: () => Promise.resolve({ items: [item(2), item(3, { watched: true, keep_id: 'k', leaving_days: 2 })], next: 'b2' }),
      [url('b2')]: () => Promise.resolve({ items: [item(4)], next: null }),
    } });
    await settle();
    const scroller = p.doc.querySelector('[data-row-kind] .watch-row__scroll');
    await scroll(scroller, 0);
    await scroll(scroller, 0);
    const third = scroller.querySelectorAll('.watch-card')[2];
    return { refs: refsOf(scroller), calls: p.calls.filter((c) => /library/.test(c)), more: scroller.parentNode.hasAttribute('data-row-more'),
      third: [third.getAttribute('data-mark'), !!third.querySelector('.watch-badge--watched'), !!third.querySelector('.card-tool--eye'), !!third.querySelector('[data-watch-keep]')] };
  },

  // New in the library's row asks for what it goes on with as the home's own.
  async newRow() {
    const p = loadPages(drawn(1), { 2: { items: movies(2), next_page: null } });
    await settle();
    await scroll(scrollerOf(p, 'library'), 0);
    return p.calls.filter((c) => /library/.test(c));
  },

  // What the row's later pages are told the page shows at its top: Up next as it stands when the
  // page is asked for, or with none since it came, what came under Just added.
  async newRowSaysItsTop() {
    const asks = async (extra) => {
      const later = { 2: { items: movies(2), next_page: null } };
      const p = loadPages(drawn(1), later, extra);
      await settle();
      await scroll(scrollerOf(p, 'library'), 0);
      return p.calls.filter((c) => /library/.test(c));
    };
    const top = { up_next: ['movie-7', 'show-8'], just_added: false };
    return {
      justAdded: await asks({ top: { up_next: ['movie-7', 'movie-9'], just_added: true } }),
      // A lead on its way out, as after a Dismiss, is not read, so that a later page can hold
      // what was dismissed.
      dismissed: await asks({ top, leads: [{ upNext: ['movie-7', 'show-8'], out: true }, { upNext: ['movie-7'] }] }),
      none: await asks({ top }),
    };
  },

  // New in the library's grid starts from its own first page, not from the row's cards, as the row
  // leaves some titles out; its later pages and orders hold everything too.
  async libraryGrids() {
    const at = 'GET /api/watch/library/recent/row?after=';
    const p = load({ grids: { recent: 'Row' }, library: { kind: 'recent', next: 'p2', films: drawn(1, 2) }, routes: {
      [at + '&limit=60']: () => Promise.resolve({ items: movies(1, 2, 3), next: 'k', total: 3 }),
      [at + 'k&limit=60']: () => Promise.resolve({ items: [], next: null, total: 9 }),
      [at + '&limit=60&sort=az']: () => Promise.resolve({ items: [], next: 'z', total: 9 }) } });
    await settle();
    let made = null;
    p.ctx.MMWatch.grid.open = (o) => { made = o; };
    p.doc.body.appendChild(build(p.doc, ['div', {}, ['div', { class: 'watch-all__body' }], ['a', { href: '/?all=recent', 'data-row-open': 'recent' }, 'Row']]));
    p.doc.querySelector('.watch-all__body').toggleAttribute = () => {};
    click(p.doc, p.doc.querySelector('a[data-row-open="recent"]'));
    const start = [made.cards.length, made.next];
    const first = (await made.fetchPage('')).cards.map((c) => c.querySelector('[data-title-ref]').getAttribute('data-title-ref'));
    return { start, first, later: (await made.fetchPage('k')).total, az: (await made.sort.choose('az')).next };
  },

  // The first page read as See all is about to be pressed is what the grid opens with, unless it
  // has not come or a title changed since.
  async libraryGridAhead() {
    const at = 'GET /api/watch/library/recent/row?after=';
    async function press(before) {
      let answer = null;
      const p = load({ grids: { recent: 'Row' }, library: { kind: 'recent', next: 'p2', total: 9, films: drawn(1) }, routes: {
        [at + '&limit=60']: () => new Promise((go) => { answer = () => go({ items: movies(1, 2), next: 'k', total: 9 }); }),
        [at + 'k&limit=60']: () => Promise.resolve({ items: movies(3), next: null, total: 9 }) } });
      await settle();
      let made = null;
      p.ctx.MMWatch.grid.open = (o) => { made = o; };
      p.doc.body.appendChild(build(p.doc, ['div', {}, ['div', { class: 'watch-all__body' }], ['a', { href: '/?all=recent', 'data-row-open': 'recent' }, 'Row']]));
      p.doc.querySelector('.watch-all__body').toggleAttribute = () => {};
      const see = p.doc.querySelector('a[data-row-open="recent"]');
      const early = p.calls.filter((c) => /library/.test(c)).length;
      fire(p.doc, see, 'pointerover');
      fire(p.doc, see, 'pointerdown');
      await before(p, () => answer && answer());
      await settle();
      click(p.doc, see);
      const refs = made.cards.map((c) => c.querySelector('[data-title-ref]').getAttribute('data-title-ref'));
      const reads = p.calls.filter((c) => /library/.test(c)).length;
      const later = made.next ? (await made.fetchPage(made.next)).cards.length : 0;
      return { early, reads, refs, next: made.next, total: made.total, later };
    }
    return {
      inHand: await press((p, come) => come()),
      notCome: await press(() => {}),
      changed: await press((p, come) => { come(); (p.doc.listeners['mm:title-changed'] || []).forEach((fn) => fn({ detail: { ref: 'movie-2' } })); }),
    };
  },

  // Three picks, two new: the spotlight leads the top row, the rest follow by how well they fit,
  // and the grid under it keeps every pick.
  async spotlight() {
    const pick = (ref, extra) => card(ref, { pick_ref: ref, ai_pick: true, own: true, tmdb_ref: 'tmdb-movie-' + ref.slice(5), tmdb_id: Number(ref.slice(5)), ...extra });
    const items = [
      pick('pick-1', { new: true, fit: 3, reason: 'Quiet and strange, as you like them.' }),
      pick('pick-2', { new: true, fit: 2 }),
      pick('pick-3', { fit: 1 }),
      pick('pick-4'),
    ];
    const p = load({ grids: { recommended: 'Recommended for you' }, checkin: true,
      routes: { 'GET /api/watch/recommended': () => Promise.resolve({ ...recommended({ items }), spotlight: 'pick-2' }),
        'GET /api/watch/recommended?flat=1': () => Promise.resolve(recommended({ items })) } });
    for (let i = 0; i < 4; i += 1) await settle();
    const row = refsOf(scrollerOf(p, 'recommended'));
    const fresh = scrollerOf(p, 'recommended').querySelectorAll('.watch-card').map((c) => text(c.querySelector('.rec-new') || { textContent: '' }));
    let made = null;
    p.ctx.MMWatch.grid.open = (o) => { made = o; };
    p.doc.body.appendChild(build(p.doc, ['div', {}, ['div', { class: 'watch-all__body' }], ['a', { href: '/?all=recommended', 'data-row-open': 'recommended' }, 'Row']]));
    click(p.doc, p.doc.querySelector('[data-row-open="recommended"][href]'));
    await settle();
    const held = (await made.fetchPage('first')).cards;
    const top = made.lead.querySelector('.rec-top');
    const intro = made.lead.querySelector('.rec-intro');
    const taste = intro && intro.querySelector('button');
    if (taste) click(p.doc, taste);
    return {
      intro: intro && [text(intro.querySelector('.ai-label')), text(intro.querySelector('.rec-intro__text')), text(taste)],
      introOpens: p.checkins,
      visits: p.asked.filter((c) => /recommended\?visit=1$/.test(c)).length,
      row, fresh,
      grid: held.map((c) => c.querySelector('[data-pick-ref]')).filter(Boolean).map((l) => l.getAttribute('data-pick-ref')),
      top: top.querySelectorAll('.rec-top__card [data-pick-ref]').map((l) => l.getAttribute('data-pick-ref')),
      ranks: top.querySelectorAll('.rec-rank').map((r) => text(r)),
      first: top.querySelectorAll('.rec-rank--top').length,
      more: text(top.querySelector('.rec-top__more-title')),
      turns: top.querySelectorAll('[aria-roledescription="carousel"], .rec-spot__pause').length,
    };
  },

  // Recommended's grid opened with no picks says what the home's row says, with the check-in
  // only where the row offers it or the invitation stands.
  async gridNoPicks() {
    const at = async (opts) => {
      const p = load({ items: [], batches: [], grids: { recommended: 'Recommended for you' }, ...opts });
      await settle();
      let made = null;
      p.ctx.MMWatch.grid.open = (o) => { made = o; };
      p.doc.body.appendChild(build(p.doc, ['div', {}, ['div', { class: 'watch-all__body' }], ['a', { href: '/?all=recommended', 'data-row-open': 'recommended' }, 'Row']]));
      click(p.doc, p.doc.querySelector('[data-row-open="recommended"][href]'));
      await settle();
      await made.fetchPage('first');
      // The grid draws the check-in's button with the data-taste-checkin the page acts on.
      const go = build(p.doc, ['div', { class: 'grid-empty' }, ['button', { 'data-taste-checkin': '' }, made.empty.checkin || '']]);
      p.doc.body.appendChild(go);
      if (made.empty.checkin) click(p.doc, go.querySelector('button'));
      return [made.empty.title, made.empty.text, made.empty.checkin || null, p.checkins];
    };
    return {
      noTaste: await at({ mine: MINE.noKey }),
      noKey: await at({ mine: MINE.noKey, checkin: true }),
      few: await at({ mine: MINE.few, checkin: true }),
      invited: await at({ mine: MINE.noKey, checkin: true, invite: { state: 'unknown' } }),
    };
  },

  // Discover cards carry the mark of the library's title, else of TMDB's, whatever the server sends.
  async discoverMarks() {
    const p = load({ routes: { 'GET /api/watch/discover': () => Promise.resolve({ rows: [{ id: 'trending', items: [
      card('movie-11', { in_library: true, mark_kind: 'movie', mark_key: '11', watched: true }),
      card('tmdb-movie-2', { mark_kind: null, mark_key: null, watched: false }),
      card('tmdb-movie-4', { tmdb_ref: 'tmdb-movie-4', level: -2, mark_kind: null, mark_key: null, watched: true }),
      card('tmdb-movie-3', { mark_kind: 'movie', mark_key: '1/../x', tmdb_ref: 'tmdb-movie-3/x', watched: true })] }] }) } });
    await choose(p, 'trending');
    return scrollerOf(p, 'trending').querySelectorAll('.watch-card').map((c) => [c.getAttribute('data-mark'), !!c.querySelector('.watch-badge--watched'),
      c.querySelectorAll('.card-tool').map((b) => b.getAttribute('aria-label')), c.getAttribute('data-level'), !!c.querySelector('.watch-card__link .card-tool')]);
  },

  // A card that stands in no row: its buttons are one Tab stop.
  cardStop: async () => load().ctx.MMWatch.browse.card(card('movie-11', { in_library: true, mark_kind: 'movie', mark_key: '11', tmdb_ref: 'tmdb-movie-11' }))
    .querySelectorAll('.card-tool').map((b) => b.getAttribute('tabindex')),

  // The tint of each of the titles the test names, as the cards built here take it.
  tints: async () => JSON.parse(process.argv[3]).map((title) => load().ctx.MMWatch.core.tint(title)),

  // A title with no poster: no picture is asked for, and its box says its tint and kind.
  noArt: async () => [card('tmdb-movie-5', { title: 'Har Har Gange', poster_url: null }), card('tmdb-tv-6', { kind: 'show', title: 'Harry', poster_url: null }),
    card('tmdb-movie-7', { title: 'Brightwater' })].map((item) => {
    const poster = load().ctx.MMWatch.browse.card(item).querySelector('.watch-card__poster');
    return [!!poster.querySelector('img'), poster.hasAttribute('data-noart'), poster.getAttribute('data-tint'), poster.hasAttribute('data-tv')];
  }),

  // A pick has its thumb and eye whether the library holds it or not.
  async pickMore() {
    const p = load({ routes: {
      'GET /api/watch/recommended': () => Promise.resolve(recommended({ items: [pick('rec-1', { tmdb_ref: 'tmdb-tv-5' }), pick('pick-2', { ref: 'movie-11', in_library: true, mark_kind: 'movie', mark_key: '11', tmdb_ref: 'tmdb-movie-6' })] })),
      'GET /api/watch/discover': () => Promise.resolve({ rows: [{ id: 'trending', items: [card('tmdb-movie-2')] }] }) } });
    for (let i = 0; i < 4; i += 1) await settle();
    const look = (c) => [c.getAttribute('data-mark'), c.querySelectorAll('.card-tool').map((b) => b.getAttribute('aria-label')), c.querySelector('.watch-card__sub').children.map((n) => n.className)];
    const picks = scrollerOf(p, 'recommended').querySelectorAll('.watch-card').map(look);
    await choose(p, 'trending');
    return [...picks, look(scrollerOf(p, 'trending').querySelector('.watch-card'))];
  },

  // A long title under a poster: each word in a box of its own, so a line breaks only between words.
  async titleWords() {
    const items = [card('tmdb-movie-1', { title: 'Supercalifragilistic  Nights ' })];
    const discover = { ...DISCOVER, rows: [{ id: 'trending', title: 'Trending this week', items }] };
    const p = load({ routes: { 'GET /api/watch/discover': () => Promise.resolve(discover) } });
    await choose(p, 'trending');
    const title = scrollerOf(p, 'trending').querySelector('.watch-card__title');
    return { words: title.children.map((w) => [w.className, w.textContent]), text: title.textContent };
  },
  async scores() {
    const items = [
      card('tmdb-movie-1', { rt: 85, imdb: '7.8' }),
      card('tmdb-movie-2', { rt: 59, rating: 6.44 }),
      card('tmdb-movie-3', { rating: null }),
      card('tmdb-movie-4', { rt: '85%', rating: null }),
    ];
    const discover = { ...DISCOVER, rows: [{ id: 'trending', title: 'Trending this week', items }] };
    const p = load({ routes: { 'GET /api/watch/discover': () => Promise.resolve(discover) } });
    await choose(p, 'trending');
    // What stands under each poster, in order, and what each score says; null where none is known.
    return scrollerOf(p, 'trending').querySelectorAll('.watch-card').map((card) => {
      const scores = card.querySelector('.watch-card__scores');
      if (!scores) return card.classList.contains('has-scores') ? 'marked' : null;
      return {
        under: Array.from(card.querySelector('.watch-card__link').children).map((n) => n.className),
        marked: card.classList.contains('has-scores'),
        each: scores.querySelectorAll('.watch-score').map((s) => [s.className, s.querySelector('use').getAttribute('href'), text(s)]),
      };
    });
  },

};

const name = process.argv[2];
if (!scenarios[name]) { console.error('unknown scenario ' + name); process.exit(2); }
scenarios[name]().then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
