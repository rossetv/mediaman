// Runs watch/core.js, watch/address.js, watch/keep.js, watch/cast.js and watch/detail.js against the fake DOM, with the real
// _watch_detail.html as the overlay, and prints one scenario's outcome as JSON.
// Usage: node watch_detail_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const v8 = require('v8');

const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom');

// The words the page shares for a download in each state.
const SHARED = (() => {
  const c = { document: { getElementById: () => null, addEventListener() {} }, window: {} };
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../../../../src/mediaman/web/static/js/core/dom.js'), 'utf8'), c);
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../../../../src/mediaman/web/static/js/downloading.js'), 'utf8'), c);
  return c.window.MM.downloading;
})();
const { label } = SHARED;

const WEB = path.resolve(__dirname, '../../../../src/mediaman/web');
const JS = path.join(WEB, 'static/js');

/* What the fake DOM leaves out and the overlay needs. */
Object.defineProperty(Node.prototype, 'hidden', {
  get() { return this.hasAttribute('hidden'); },
  set(v) { if (v) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); },
});
/* Listeners taken in the capture phase, for presses that run them as a browser does (press). */
const capturing = new WeakSet();
const addListener = Node.prototype.addEventListener;
Node.prototype.addEventListener = function (t, fn, o) {
  if (o === true || (o && o.capture)) capturing.add(fn);
  addListener.call(this, t, fn);
};
Node.prototype.removeEventListener = function (t, fn) {
  this.listeners[t] = (this.listeners[t] || []).filter((f) => f !== fn);
};
Node.prototype.scrollIntoView = function () {};
// What is hidden has no box, as in a browser.
const rects = Node.prototype.getClientRects;
Node.prototype.getClientRects = function () { return this.closest && this.closest('[hidden]') ? [] : rects.call(this); };
Object.defineProperty(Node.prototype, 'lastElementChild', { get() { return this.children[this.children.length - 1] || null; } });
Object.defineProperty(Node.prototype, 'lastChild', { get() { return this.childNodes[this.childNodes.length - 1] || null; } });
Node.prototype.toggleAttribute = function (k, on) { if (on) this.setAttribute(k, ''); else this.removeAttribute(k); };
Node.prototype.scrollTo = function (o) { this.scrolledTo = o; };
Node.prototype.select = function () { this.selected = true; };
Node.prototype.focus = function (o) { this.ownerDocument.activeElement = this; this.ownerDocument.focusOpts = o; };
Object.defineProperty(Node.prototype, 'id', {
  get() { return this.attrs.id || ''; },
  set(v) { this.attrs.id = String(v); },
});

/* The template's markup as fake-DOM nodes: tags, attributes and text only. */
function parseTemplate(doc, html) {
  html = html.replace(/\{#[\s\S]*?#\}|\{\{.*?\}\}|\{%.*?%\}/g, '');
  const top = doc.createElement('div');
  const stack = [top];
  const re = /<\/([a-z0-9]+)\s*>|<([a-z0-9]+)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*>|([^<]+)/gi;
  let m;
  while ((m = re.exec(html))) {
    if (m[1]) { stack.pop(); continue; }
    if (m[4]) {
      if (m[4].trim()) stack[stack.length - 1].appendChild(doc.createTextNode(m[4].trim()));
      continue;
    }
    const node = doc.createElement(m[2]);
    (m[3].match(/[\w-]+(?:="[^"]*")?/g) || []).forEach((a) => {
      const eq = a.indexOf('=');
      if (eq < 0) node.setAttribute(a, ''); else node.setAttribute(a.slice(0, eq), a.slice(eq + 2, -1));
    });
    stack[stack.length - 1].appendChild(node);
    if (!/^(img|input|br|hr)$/i.test(m[2])) stack.push(node);
  }
  return top.children[0];
}

/* ── Titles the fake API knows ── */

function base(over) {
  return Object.assign({
    ok: true, kind: 'movie', in_library: false, library_ref: null, title: 'Meridian', year: 2026,
    year_end: null, runtime_min: 139, season_count: null, genres: ['Drama'], certificate: '12A',
    tagline: null, overview: 'A survey crew maps a drifting station.', backdrop_url: '/api/watch/img/tmdb/w1280/a.jpg',
    poster_url: null, director: null, ratings: { imdb: '7.9', rt: '88%', tmdb: 7.7, metascore: null },
    cast: [{ name: 'Mara Ellison', character: 'Ines', profile_url: null }], trailer_key: null, reason: null,
    play: null, leaving: null, keep_allowed: false, leaving_seasons: [], seasons: [], episodes: [], download: null, tmdb_configured: true,
    now: nowOf({ library_ref: (over && over.library_ref) || null }),
  }, over);
}

/* How a title stands, as its answer says: nothing on its way unless a scenario says. */
function nowOf(over) {
  return Object.assign({ ok: true, library_ref: null, tracked: false, follows: false, setup: '', outage: null, mail: null,
    mailed: false, item: null, copy: null, evicted: null, airs: null, seasons: [] }, over);
}

const MOVIE_DL = base({
  ref: 'tmdb-movie-77', trailer_key: 'abcdefghijk',
  download: { state: null, service: 'radarr', tmdb_id: 77,
    request: { url: '/api/search/download', body: { media_type: 'movie', tmdb_id: 77, title: 'Meridian' } } },
});

const REC_DL = base({
  ref: 'rec-5', ai_pick: true, reason: 'You watched two slow mysteries.',
  download: { state: null, service: 'radarr', tmdb_id: 78, request: { url: '/api/recommended/5/download' } },
});
const OWN_PICK = base({
  ref: 'pick-9', ai_pick: true, reason: 'A slow mystery by the sea.', because_of: ['Salt', '<b>Harbour</b>'],
  download: { state: null, service: 'radarr', tmdb_id: 79, notify: false, request: { url: '/api/watch/picks/9/download' } },
});

function tvSeasons(held) {
  return [1, 2, 3].map((n) => ({ number: n, name: 'Season ' + n, episode_count: 8, in_library: held.includes(n), selected: false }));
}

const TV_DL = base({
  ref: 'tmdb-tv-90', kind: 'show', title: 'Hollow Pines', season_count: 3, seasons: tvSeasons([3]),
  download: { state: null, service: 'sonarr', tmdb_id: 90,
    request: { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 90, title: 'Hollow Pines' } } },
});

const LIB_SHOW = base({
  ref: 'show-300', kind: 'show', in_library: true, library_ref: 'show-300', title: 'Brightwater',
  play: { label: 'Resume S2 · E4', href: '/watch/play/41', progress_pct: 38, minutes_left: 32 },
  seasons: [{ number: 1, name: 'Season 1', episode_count: 2, in_library: true, selected: false },
    { number: 2, name: 'Season 2', episode_count: 2, in_library: true, selected: true }],
  episodes: [{ number: 1, title: 'Two One', minutes: 50, thumb_url: '/api/watch/thumb/21', state: 'watched', progress_pct: null, minutes_left: null, href: '/watch/play/21' }],
  keep_allowed: true, leaving: { days: 3, keep_id: '3010', season: 1 }, leaving_seasons: [{ days: 3, keep_id: '3010', season: 1 }],
  now: nowOf({ library_ref: 'show-300', tracked: true, seasons: [1, 2].map((n) => ({ number: n, status: 'held', asked: true,
    askable: false, refusal: null, have: 2, out: 2, all: 2, stopped: 0, airs: null, evicted: null, part: null, coming: [] })) }),
});

const LIB_MOVIE = base({
  ref: 'movie-120', in_library: true, library_ref: 'movie-120', title: 'Glass Harbour',
  play: { label: 'Play', href: '/watch/play/120', progress_pct: null, minutes_left: null },
  keep_allowed: true, leaving: { days: 3, keep_id: '120' },
  director: 'Ada Rimmington', tagline: 'Some secrets are worth keeping.',
  ratings: { imdb: '7.6', rt: '91%', tmdb: 7.4, metascore: '74' },
});

/* A picture the browser finished with; a wide-art image judged unfit is marked first, as
   broken-poster.js does it. */
function settlePicture(img, how) {
  if (how !== 'wide') img.setAttribute('data-broken', '');
  const heard = how === 'failed' ? img.onerror : img.onload;
  if (heard) heard(); // none on a picture only standing in
}
function hero(p) {
  const look = (name) => { const n = p.q('[data-ttl-part="' + name + '"]'); return n.hidden ? null : n.getAttribute('src'); };
  return { art: look('art'), fill: look('fill'), poster: look('poster'),
    loaded: p.q('[data-ttl-part="art"]').classList.contains('is-loaded') };
}

const FACTS = {
  ok: true, size: '16.2 GB', size_bytes: 1, added: '2026-02-04T10:00:00+00:00', last_watched: null,
  deletion: { execute_at: '2026-11-27T10:00:00+00:00', days: 3 }, keep: { state: 'none', label: 'Not kept' },
  actions: { keep_wrapper: { id: '120', is_tv: false, show_rk: '', has_rk: false, show_title: 'Glass Harbour' },
    delete: { kind: 'movie', id: '120', title: 'Glass Harbour' } },
};

class APIError extends Error {
  constructor(status, error, message) { super(message || error); this.status = status; this.error = error; this.data = message ? { message } : {}; }
}

/* A film on its way, as `now` lists it. */
const onItsWay = (state) => ({ state, group: 'way', kind: 'film', percent: state === 'downloading' ? 10 : null, minutes: null,
  looking: state === 'searching', told: null, mine: true, can: [], play: null });

/* ── The page ── */

function load(opts = {}) {
  const doc = makeDocument();
  const docAdd = doc.addEventListener;
  doc.addEventListener = (t, fn, o) => {
    if (o === true || (o && o.capture)) capturing.add(fn);
    docAdd(t, fn, o);
  };
  const toasts = [];
  const timers = [];
  const gets = [];
  const aheads = [];
  const posts = [];
  const answers = []; // to the ratings sent, not answered yet
  const events = [];
  const history = [];
  const routes = Object.assign({}, opts.routes);
  const posted = opts.posted || {};
  const popstate = () => {
    let stopped = false;
    const e = { stopImmediatePropagation() { stopped = true; } };
    for (const fn of (winListeners.popstate || []).slice()) if (!stopped) fn(e);
  };
  const loc = { origin: 'https://mediaman.test', pathname: '/', search: '', hash: opts.hash || '' };
  const explored = [];
  const waited = []; // whether a title waited under each Explore page as it closed
  const winListeners = {};
  const entries = (opts.before || []).concat({ state: opts.state || null, pathname: '/', search: '', hash: loc.hash });
  let at = entries.length - 1;

  function setUrl(url) {
    const u = new URL(url, loc.origin + loc.pathname + loc.search + loc.hash);
    loc.pathname = u.pathname;
    loc.search = u.search;
    loc.hash = u.hash;
  }
  const url = () => loc.pathname + loc.search + loc.hash;
  // The address as the layers read it: the bar shows it as a path (watch/address.js, tested on its own).
  const read = (to) => (ctx.MMWatch && ctx.MMWatch.address ? ctx.MMWatch.address.plain(to) : to);
  const entry = (state) => ({ state, pathname: loc.pathname, search: loc.search, hash: loc.hash });

  const card = (ref, title) => ['article', { class: 'watch-card', 'data-keep-id': '' },
    ['a', { class: 'watch-card__link', href: '/watch/movie/1', 'data-title-ref': ref },
      ['span', { class: 'watch-card__poster' }, ['span', { class: 'watch-card__title' }, title]]],
    ['button', { class: 'card-tool', 'aria-label': 'Rate ' + title }]];

  const page = build(doc, ['div', { class: 'watch-page', id: 'watch-page' },
    ['input', { id: 'watch-search' }],
    ['div', { class: 'watch-rows' }, card('tmdb-movie-77', 'Meridian'), card('show-300', 'Brightwater')],
    ['section', { class: 'watch-row' }, ['div', { class: 'watch-row__scroll' }, ...(opts.films || []).map((id) => card('movie-' + id, 'Film ' + id))]],
    ['div', { id: 'watch-detail' }],
    ['div', { class: 'watch-keep-menu', id: 'watch-keep-menu', role: 'menu', hidden: '' },
      ['button', { class: 'watch-keep-menu__item', 'data-days': '7' }, '7 days']]]);
  doc.body.appendChild(page);
  doc.body.appendChild(build(doc, ['script', { id: 'watch-page-data' }, JSON.stringify({ is_admin: !!opts.admin })]));
  doc.getElementById('watch-detail').appendChild(
    parseTemplate(doc, fs.readFileSync(path.join(WEB, 'templates/_watch_detail.html'), 'utf8')));
  /* Pictures load as they are asked for, unless the scenario settles them itself. */
  if (opts.pictures !== 'pending') {
    ['art', 'fill', 'poster'].map((name) => doc.getElementById('ttl').querySelector('[data-ttl-part="' + name + '"]')).forEach((img) => {
      const set = img.setAttribute.bind(img);
      img.setAttribute = (k, v) => { set(k, v); if (k === 'src') settlePicture(img, opts.pictures || 'wide'); };
    });
  }
  doc.dispatchEvent = (e) => {
    if (e.type === 'mm:title-changed') events.push(e.detail);
    (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  };

  /* The page's clock: real unless the scenario steps it. */
  const clock = { now: Date.UTC(2026, 10, 24, 12) };
  class FakeDate extends Date { static now() { return clock.now; } }
  const ctx = {
    performance: opts.clock ? { now: () => clock.now } : performance,
    document: doc, console, JSON, Array, Object, String, Number, Math, Promise, WeakMap, Error, isNaN,
    Date: opts.clock ? FakeDate : Date,
    parseInt, parseFloat, encodeURIComponent, decodeURIComponent,
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].fn = null; },
    AbortController: class { constructor() { this.signal = {}; } abort() { this.signal.aborted = true; } },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    getComputedStyle: () => ({ getPropertyValue: () => '', display: 'block' }),
    // A wide, tall screen unless the scenario says it is narrow, or short as a phone on its side.
    matchMedia: (q) => ({ matches: q.split(',').some((either) => either.split(' and ').every((f) =>
      /min-width/.test(f) ? !opts.narrow : /max-width/.test(f) ? !!opts.narrow : /min-height/.test(f) ? !opts.short
        : /max-height/.test(f) ? !!opts.short : /reduced-motion/.test(f) ? !!opts.still : false)) }),
    requestAnimationFrame: (fn) => fn(),
    innerHeight: 900,
    innerWidth: opts.width || 1280,
    devicePixelRatio: opts.ratio || 1,
    location: loc,
    history: {
      state: opts.state || null,
      pushState(state, _t, to) { history.push(['push', read(to)]); this.state = state; setUrl(to); entries.splice(++at); entries[at] = entry(state); },
      replaceState(state, _t, to) {
        if (to !== undefined && to !== url()) { history.push(['replace', read(to)]); setUrl(to); }
        this.state = state;
        entries[at] = entry(state);
      },
      back() { this.go(-1); },
      go(by) {
        history.push(['go', by]);
        at += by;
        this.state = entries[at].state;
        loc.pathname = entries[at].pathname || '/';
        loc.search = entries[at].search;
        loc.hash = entries[at].hash;
        popstate();
      },
    },
    navigator: { clipboard: opts.clipboard === false ? undefined : { writeText: () => (opts.clipboardFails ? Promise.reject(new Error('denied')) : Promise.resolve()) } },
    prompt: () => { throw new Error('window.prompt must not be used'); },
    UIFeedback: { toast: (message, o) => toasts.push({ message, o }) },
    MM: { downloading: { label, last: () => null, subscribe() {} }, api: { poll: (fn) => fn,
      APIError,
      get: (url, o) => {
        // Asked ahead or not, a title is the same title.
        if (/\?ahead=1$/.test(url)) aheads.push(url);
        url = url.replace(/\?ahead=1$/, '');
        gets.push(url);
        const r = routes[url];
        if (r instanceof Error) return Promise.reject(r);
        if (typeof r === 'function') return r(o);
        return r ? Promise.resolve(JSON.parse(JSON.stringify(r))) : Promise.reject(new APIError(404, 'not_found'));
      },
      put: (url, body) => {
        posts.push({ url, body });
        return new Promise((resolve) => { answers.push(resolve); });
      },
      post: (url, body) => {
        posts.push({ url, body });
        const r = posted[url];
        if (r instanceof Error) return Promise.reject(r);
        if (typeof r === 'function') return r();
        return Promise.resolve(r || { ok: true });
      },
      messageOf: (e, f) => (e && e.data && e.data.message) || f,
    } },
    addEventListener: (t, fn, capture) => { (winListeners[t] = winListeners[t] || [])[capture === true ? 'unshift' : 'push'](fn); },
    removeEventListener: (t, fn) => { winListeners[t] = (winListeners[t] || []).filter((f) => f !== fn); },
    URLSearchParams,
    scrollY: 0,
    scrollTo: () => {},
    sessionStorage: { getItem: () => null, setItem: () => {} },
  };
  ctx.window = ctx;
  ctx.MMWatch = {};
  if (opts.adminApi) ctx.MMWatch.admin = opts.adminApi;
  vm.createContext(ctx);
  require('./fake_reach')(ctx);
  /* A stand-in for Explore: the pages of a person and of a genre, in the address. */
  const explore = () => {
    const address = ctx.MMWatch.address;
    const open = (params) => {
      address.push('explore', address.url(Object.assign({ person: null, genre: null }, params), ''));
      explored.push(params);
    };
    address.layer({ name: 'explore', depth: 20, params: ['person', 'genre'],
      read: (here) => here.params.get('person') || here.params.get('genre'), open: () => {}, close: () => { waited.push(ctx.MMWatch.detail.waiting()); } });
    ctx.MMWatch.explore = { openPerson: (who) => open({ person: who.person_id }), openGenre: (id) => open({ genre: id }),
      person: () => new Promise(() => {}) };
  };
  /* The More sheet and the admin's card have tests of their own: stand-ins say what they were given. */
  const mounted = { opened: [], drawn: 0 };
  ctx.MM.title = {
    more: {
      line: (film) => { const b = doc.createElement('button'); b.textContent = 'Languages of ' + film.key; return b; },
      open: (item) => mounted.opened.push(item),
    },
    manage: { draw: (host) => { mounted.drawn++; host.hidden = ctx.MM.title.page.facts() === null; } },
  };
  // As title/manage.js has the open title read again after a delete made from it.
  doc.addEventListener('mm:watch-admin', (e) => {
    if (e.detail.phase === 'done' && ctx.MM.title.page && ctx.MM.title.page.ref()) ctx.MM.title.page.refresh();
  });
  const run = () => {
    ['core/dom.js', 'modal-a11y.js'].concat(opts.thumbs ? 'ratings.js' : [], 'watch/core.js', 'watch/address.js', 'watch/keep.js', 'watch/cast.js', opts.collection ? 'watch/collection.js' : [], opts.playOn ? ['watch/another-copy.js', 'watch/play-on.js'] : [], 'downloads/say.js', 'title/words.js', 'title/now.js', 'title/go.js', 'title/sheet.js').concat(opts.manage ? ['watch/admin.js', 'core/quality-words.js', 'title/manage.js'] : [], 'title/episodes.js', 'title/seasons.js', opts.lead ? 'watch/lead.js' : [], 'watch/detail.js')
      .forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx));
    explore();
    ctx.MMWatch.address.start();
  };
  const ttl = () => doc.getElementById('ttl');
  const q = (sel) => ttl().querySelector(sel);
  const text = (sel) => { const n = q(sel); return n ? n.textContent.trim() : null; };
  /* Run the timers due now (the next poll, the Copied reset). */
  const tick = () => { const due = timers.splice(0); due.forEach((t) => t.fn && t.fn()); };
  const key = (k, extra) => {
    const e = Object.assign({ key: k, target: doc.activeElement, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } }, extra);
    (doc.listeners.keydown || []).concat(winListeners.keydown || []).forEach((fn) => fn(e));
    return e;
  };
  const fireWindow = (type) => (winListeners[type] || []).slice().forEach((fn) => fn({}));
  const message = (e) => (winListeners.message || []).forEach((fn) => fn(e));
  return { mounted, answers, message, ctx, doc, toasts, timers, gets, aheads, posts, events, history, entries, explored, waited, get loc() { return ctx.MMWatch.address.location(); }, routes, clock, run, ttl, q, text, tick, key, popstate, fireWindow };
}

function primary(p) {
  const n = p.q('[data-ttl-part="actions"] [data-ttl-act="primary"]');
  return n && !n.hasAttribute('hidden') ? { text: n.textContent.trim(), cls: n.className, disabled: n.getAttribute('aria-disabled') === 'true' } : null;
}

/* What the button of the season on show says. */
const shownSeason = (p) => p.text('.sa-pick');

async function openCard(p, ref) {
  click(p.doc, p.doc.querySelector('[data-title-ref="' + ref + '"]'));
  await settle();
}

const ASK = { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 90, title: 'Hollow Pines' } };

/* A season only TMDB knows, in a state. */
function one(number, status, over) {
  return Object.assign({ number, name: 'Season ' + number, episode_count: 8, in_library: false, selected: false, key: null, watched: false,
    status, asked: false, askable: false, refusal: null }, over);
}

/* A show Sonarr has, with seasons in every state. */
function asked(ref, download) {
  return Object.assign({}, TV_DL, { ref, show_tracked: true, seasons_request: ASK, seasons_pending: false, more_seasons: [],
    download: Object.assign({}, TV_DL.download, download),
    seasons: [one(1, 'downloading', { asked: true }), one(2, 'queued', { asked: true }), one(3, 'partly_held', { askable: true }), one(4, 'not_asked', { askable: true })] });
}

/* What a preview says of *data*. */
function previewOf(data, over) {
  const keys = ['ref', 'kind', 'in_library', 'library_ref', 'title', 'year', 'runtime_min', 'season_count', 'genres', 'certificate', 'tagline', 'overview',
    'backdrop_url', 'ratings', 'trailer_key', 'reason', 'play', 'leaving', 'leaving_seasons', 'keep_allowed', 'download', 'now'];
  return Object.assign(Object.fromEntries(keys.map((k) => [k, data[k]])), { seasons: [] }, over);
}

/* A film on the way from its card: the page, its card's link, and what it has been drawn with. */
function carried(opts = {}) {
  const data = opts.data || LIB_MOVIE;
  const p = load({ films: ['120'], clock: true, ...opts, routes: { ['/api/watch/title/' + data.ref]: data, ...opts.routes } });
  p.run();
  p.detail = p.ctx.MMWatch.detail;
  p.link = p.doc.querySelector('[data-title-ref="' + data.ref + '"]');
  p.draw = () => p.detail.draw(data.ref, { origin: p.link, title: data.title, kind: data.kind, preview: previewOf(data, opts.preview), poster: null, watched: false });
  p.look = () => ({ hidden: p.ttl().hidden, locked: p.doc.documentElement.classList.contains('has-ttl'), hash: p.loc.hash, pushes: p.history.length,
    focus: p.doc.activeElement === p.q('#ttl-title'), inert: p.doc.getElementById('watch-search').inert, title: p.text('#ttl-title'), words: p.text('.ttl__overview') });
  return p;
}

const scenarios = {
  // Drawn at the first of a scroll, taken back, drawn again and opened, then closed.
  async drawnThenOpened() {
    const p = carried();
    p.draw();
    const drawn = p.look();
    p.detail.undraw();
    const back = { ...p.look(), empty: p.q('[data-ttl-part="body"]').children.length };
    p.key('Escape');
    const untouched = p.history.length;
    p.draw();
    p.detail.openDrawn();
    await settle();
    const open = { ...p.look(), busy: p.ttl().getAttribute('aria-busy') };
    const gets = p.gets.filter((u) => /title\/movie-120$/.test(u)).length;
    p.key('Escape');
    return { drawn, back, untouched, open, gets, closed: [p.ttl().classList.contains('is-leaving'), p.doc.activeElement === p.link] };
  },

  // Its whole page has come before it is drawn: it is drawn with it, and asks for the rest once open.
  async drawnInFull() {
    const full = Object.assign({}, LIB_MOVIE, { ratings_pending: true });
    const p = carried({ data: full });
    p.detail.ahead('movie-120');
    await settle();
    p.draw();
    const drawn = { director: p.text('.ttl__credit'), cast: p.ttl().querySelectorAll('.ttl-cast__item').length, gets: p.gets.length };
    const face = p.q('.ttl-cast__item');
    p.detail.openDrawn();
    await settle();
    return { drawn, kept: p.q('.ttl-cast__item') === face, gets: p.gets };
  },

  // The page has other words than the preview it was read by, and a longer wait: they stay as they were.
  async wordsGoOn() {
    const late = {};
    const data = Object.assign({}, LIB_MOVIE, { overview: 'What Plex says.' });
    const p = carried({ data, preview: { overview: 'What was read.' }, routes: { '/api/watch/title/movie-120': () => new Promise((r) => { late.come = () => r(data); }) } });
    p.draw();
    p.detail.openDrawn();
    await settle();
    const before = { words: p.text('.ttl__overview'), play: primary(p).text, skels: p.ttl().querySelectorAll('.ttl__credit .skel').length, busy: p.ttl().getAttribute('aria-busy') };
    late.come();
    await settle();
    const after = { words: p.text('.ttl__overview'), director: p.text('.ttl__credit'), busy: p.ttl().getAttribute('aria-busy'),
      faded: p.ttl().querySelectorAll('.ttl__main .fade-in').map((n) => n.className.split(' ')[0]), swapped: p.q('.ttl__overview').classList.contains('is-swapping-in') };
    return { before, after };
  },

  // The title's page cannot be had: what its preview said stays, and a second try brings the rest.
  async drawnThenFailed() {
    let down = true;
    const p = carried({ routes: { '/api/watch/title/movie-120': () => (down ? Promise.reject(new APIError(502, 'x')) : Promise.resolve(LIB_MOVIE)) } });
    p.draw();
    p.detail.openDrawn();
    await settle();
    const failed = { line: p.text('.ttl__failed-line'), words: p.text('.ttl__overview'), play: primary(p).text, skels: p.q('.ttl__main').querySelectorAll('.skel').length };
    down = false;
    click(p.doc, p.q('.ttl__failed-actions').children[0]);
    await settle();
    return { failed, then: { line: p.text('.ttl__failed-line'), director: p.text('.ttl__credit') } };
  },

  // Marked or queued elsewhere while it is drawn from what was asked ahead: it opens as the server says now.
  // Its own download state, told to the page as it is drawn, asks nothing again.
  async changedWhileDrawn() {
    const out = {};
    for (const name of ['mm:watch-marked', 'mm:title-changed']) {
      let watched = false;
      const p = carried({ routes: { '/api/watch/title/movie-120': () => Promise.resolve(Object.assign({}, LIB_MOVIE, { mark_kind: 'movie', mark_key: '120', watched })) } });
      p.detail.ahead('movie-120');
      await settle();
      p.draw();
      watched = true;
      p.doc.dispatchEvent({ type: name, detail: { ref: 'movie-120', download_state: 'queued' } });
      p.detail.openDrawn();
      await settle();
      out[name] = p.q('[data-ttl-act="mark"]').getAttribute('aria-pressed');
    }
    const p = carried({ data: Object.assign({}, MOVIE_DL, { download: Object.assign({}, MOVIE_DL.download, { state: 'downloading', pct: 40 }) }) });
    p.detail.ahead('tmdb-movie-77');
    await settle();
    p.draw();
    p.detail.openDrawn();
    await settle();
    out.own = p.gets.filter((u) => /title\/tmdb-movie-77$/.test(u)).length;
    return out;
  },

  // What was asked for ahead is refused (its own limit) after the title has been opened on it: the title
  // is asked for again, plainly, and opens, with no failure shown meanwhile.
  async aheadRefusedOnOpen() {
    const waits = [];
    const p = carried({ routes: { '/api/watch/title/movie-120': () => new Promise((resolve, reject) => { waits.push({ resolve, reject }); }) } });
    p.detail.ahead('movie-120');
    p.detail.open('movie-120', {});
    await settle();
    waits[0].reject(new APIError(429, 'too_many_requests'));
    await settle();
    const meanwhile = { asked: waits.length, failed: !!p.q('.ttl__failed') };
    if (waits[1]) waits[1].resolve(LIB_MOVIE);
    await settle();
    return { meanwhile, director: p.text('.ttl__credit'), failed: !!p.q('.ttl__failed') };
  },

  // Refused what it asked ahead, the page asks ahead no more for a minute; what is opened is still asked for.
  async aheadBacksOff() {
    const p = carried({ routes: { '/api/watch/title/movie-1': new APIError(429, 'too_many_requests'),
      '/api/watch/title/movie-2': Object.assign({}, LIB_MOVIE, { ref: 'movie-2', library_ref: 'movie-2' }) } });
    p.detail.ahead('movie-1');
    await settle();
    p.clock.now += 59000;
    p.detail.ahead('movie-2');
    const meanwhile = p.aheads.length;
    p.draw();
    p.detail.undraw();
    await settle();
    const drawn = p.gets.filter((u) => u === '/api/watch/title/movie-120').length;
    p.clock.now += 2000;
    p.detail.ahead('movie-2');
    return { meanwhile, drawn, after: p.aheads.slice(1) };
  },

  // A title that is not there is not asked for again when it is opened.
  async aheadNotFoundOnOpen() {
    const p = carried({ routes: { '/api/watch/title/movie-120': new APIError(404, 'not_found') } });
    p.detail.ahead('movie-120');
    p.detail.open('movie-120', {});
    await settle();
    return { asked: p.gets.length, failed: !!p.q('.ttl__failed') };
  },

  // Only what a preview asks for on the chance it is opened says so to the server, which limits it apart.
  async aheadMarked() {
    const p = carried();
    p.detail.ahead('movie-120');
    const hovered = p.aheads.slice();
    p.clock.now += 61000;
    p.draw();
    p.detail.undraw();
    await settle();
    return { hovered, drawn: p.aheads.length };
  },

  // Drawn from its preview alone and taken back: work for the page held meanwhile runs, and later work runs at once.
  async pageWorkAfterUndraw() {
    const p = carried();
    const ran = [];
    p.draw();
    p.detail.underTitle(() => ran.push('held'));
    p.detail.undraw();
    p.tick();
    p.detail.underTitle(() => ran.push('later'));
    p.tick();
    return { ran };
  },

  // What is asked for before it is opened: once, one at a time, few a minute, and not once it has gone stale.
  async askedAhead() {
    const never = {};
    const routes = {};
    for (let i = 1; i <= 30; i++) routes['/api/watch/title/movie-' + i] = Object.assign({}, LIB_MOVIE, { ref: 'movie-' + i, library_ref: 'movie-' + i });
    routes['/api/watch/title/movie-900'] = () => new Promise(() => {});
    const p = carried({ routes });
    const asked = () => p.gets.filter((u) => /^\/api\/watch\/title\/movie-\d+$/.test(u)).map((u) => u.split('-')[1]);
    p.detail.ahead('movie-900');
    p.detail.ahead('movie-1');
    const oneAtATime = asked();
    p.clock.now += 61000;
    p.gets.length = 0;
    p.detail.ahead('movie-1');
    await settle();
    p.detail.ahead('movie-1');
    p.detail.open('movie-1', {});
    await settle();
    const once = asked();
    p.gets.length = 0;
    p.clock.now += 61000;
    for (let i = 2; i <= 30; i++) { p.detail.ahead('movie-' + i); await settle(); }
    const most = asked().length;
    p.gets.length = 0;
    p.clock.now += 61000;
    p.detail.ahead('movie-2');
    await settle();
    p.doc.dispatchEvent({ type: 'mm:watch-marked', detail: { ref: 'movie-2', refs: ['movie-2'] } });
    p.detail.ahead('movie-2');
    return { oneAtATime, once, most, changed: asked() };
  },

  // An Up next card: a link that plays, which only a finger opens here.
  async playCard() {
    const p = load({ lead: true, routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
    p.run();
    const link = p.doc.body.appendChild(build(p.doc, ['a', { href: '/watch/play/1', 'data-play': '/watch/play/1', 'data-title-ref': 'tmdb-movie-77' }, 'Meridian']));
    const press = (extra) => { click(p.doc, link, extra); return !p.ttl().hidden; };
    const followed = [press({ pointerType: 'mouse', detail: 1 }), press({ pointerType: '', detail: 0 })];
    const touched = press({ pointerType: 'touch', detail: 1 });
    return { followed, touched };
  },

  async openFromCard() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
    p.run();
    const link = p.doc.querySelector('[data-title-ref="tmdb-movie-77"]');
    const e = { target: link, button: 0, metaKey: true, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
    (p.doc.listeners.click || []).forEach((fn) => fn(e));
    click(p.doc, p.doc.querySelector('.watch-card .card-tool'));
    const afterModifiers = { hidden: p.ttl().hidden, gets: p.gets.length };
    click(p.doc, link);
    const loading = { hidden: p.ttl().hidden, title: p.text('#ttl-title'), busy: p.ttl().getAttribute('aria-busy'),
      focus: p.doc.activeElement === p.q('#ttl-title'), locked: p.doc.documentElement.classList.contains('has-ttl'),
      hash: p.loc.hash, history: p.history.slice() };
    await settle();
    const hero = p.q('.ttl__hero');
    return { afterModifiers, loading, loaded: { busy: p.ttl().getAttribute('aria-busy'), meta: p.text('[data-ttl-part="meta"]'), primary: primary(p),
      tint: hero.getAttribute('data-tint'), tv: hero.hasAttribute('data-tv') } };
  },

  // A title with no picture anywhere: its hero gives up the skeleton for its short, tinted head.
  async openWithNoPicture() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': { ...MOVIE_DL, backdrop_url: null, poster_url: null } } });
    p.run();
    click(p.doc, p.doc.querySelector('[data-title-ref="tmdb-movie-77"]'));
    await settle();
    return { skeleton: !p.q('[data-ttl-part="hero-skel"]').hidden, short: p.ttl().classList.contains('is-short') };
  },

  // A pick's card opens and closes over rows held in the page's own parts: what the document is
  // asked for on the way, and what holds the cards meanwhile.
  async opensOverManyCards() {
    const p = load({ films: [1, 2, 3] });
    const browse = p.doc.createElement('div');
    browse.setAttribute('id', 'watch-browse');
    const page = p.doc.getElementById('watch-page');
    page.insertBefore(browse, page.firstChild);
    page.querySelectorAll('.watch-rows, .watch-row').forEach((n) => browse.appendChild(n));
    const pick = p.doc.querySelector('[data-title-ref="show-300"]');
    pick.setAttribute('data-title-ref', 'pick-5');
    pick.setAttribute('data-kind', 'show');
    p.run();
    const asked = [];
    const all = p.doc.querySelectorAll.bind(p.doc);
    p.doc.querySelectorAll = (sel) => { asked.push(sel); return all(sel); };
    // As an address opens it: no card is its origin, so its kind and where the focus goes are looked for.
    p.ctx.MMWatch.detail.open('pick-5');
    const open = { kind: p.text('[data-ttl-part="kind"]'), inert: browse.inert, hidden: browse.getAttribute('aria-hidden') };
    await settle();
    p.key('Escape');
    const closed = { inert: browse.inert, hidden: browse.getAttribute('aria-hidden') };
    return { open, closed, sweeps: asked.filter((sel) => /\[data-title-ref\](?!=)|\.watch-card(?![_-])/.test(sel)) };
  },

  async backCloses() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    click(p.doc, p.q('.ttl__close'));
    const link = p.doc.querySelector('[data-title-ref="tmdb-movie-77"]');
    const out = { history: p.history.slice(), leaving: p.ttl().classList.contains('is-leaving'), focusOnCard: p.doc.activeElement === link };
    p.tick();
    out.hidden = p.ttl().hidden;
    out.unlocked = !p.doc.documentElement.classList.contains('has-ttl');
    return out;
  },

  // Opened from a card of the search sheet (its preview's Details), then closed once the sheet has shut.
  async sheetCardCloses() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
    p.run();
    const sheet = p.doc.body.appendChild(build(p.doc, ['div', { class: 'watch-sheet is-on' },
      ['a', { class: 'watch-card__link', href: '/watch/movie/1', 'data-title-ref': 'tmdb-movie-77' }, 'Meridian']]));
    p.ctx.MMWatch.detail.open('tmdb-movie-77', { origin: sheet.firstChild, title: 'Meridian' });
    await settle();
    sheet.classList.remove('is-on');
    p.key('Escape');
    return p.doc.activeElement.id;
  },

  // A title closed, opened again with Forward, then closed with Escape.
  async forwardThenEscape() {
    const p = load({ routes: { '/api/watch/title/show-300': LIB_SHOW } });
    p.run();
    await openCard(p, 'show-300');
    p.key('Escape');
    p.tick();
    p.doc.activeElement = p.doc.body;
    p.ctx.history.go(1);
    await settle();
    p.key('Escape');
    return { closed: p.ttl().classList.contains('is-leaving'), focus: p.doc.activeElement.getAttribute('data-title-ref') };
  },

  // Close pressed twice before the browser's popstate comes, then what the second press of a
  // double click on it hits: a card's link, at once and after the sheet has gone.
  async doubleClose() {
    const p = load({ clock: true, routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
    p.run();
    const go = p.ctx.history.go;
    let backs = 0;
    p.ctx.history.go = function () { backs++; };
    await openCard(p, 'tmdb-movie-77');
    fire(p.doc, p.q('.ttl__close'), 'pointerdown');
    click(p.doc, p.q('.ttl__close'));
    click(p.doc, p.q('.ttl__close'));
    go.call(p.ctx.history, -1);
    const press = (detail) => {
      fire(p.doc, p.doc.body, 'pointerdown');
      const e = { target: p.doc.querySelector('[data-title-ref="show-300"]'), button: 0, detail, defaultPrevented: false, stopped: false,
        preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; } };
      (p.doc.listeners.click || []).forEach((fn) => fn(e));
      return { open: p.loc.hash !== '', prevented: e.defaultPrevented, stopped: e.stopped };
    };
    p.clock.now += 250;
    const second = press(2);
    p.clock.now += 2000;
    const later = press(1);
    return { backs, second, later };
  },

  // From a title to a person of it, to one of their titles, to a person of that, and all the way
  // back: what shows, where it stands and what was asked for.
  async peopleAndBack() {
    const cast = (id) => [{ name: 'Mara Ellison', character: 'Ines', profile_url: null, person_id: id }];
    const first = Object.assign({}, MOVIE_DL, { cast: cast(9001) });
    const second = Object.assign({}, LIB_SHOW, { cast: cast(9002) });
    let overview = 'As it was.';
    const p = load({ routes: {
      '/api/watch/title/tmdb-movie-77': () => Promise.resolve(Object.assign({}, first, { overview })),
      '/api/watch/title/show-300': second } });
    p.run();
    const look = () => ({ at: p.loc.search + p.loc.hash, open: !p.ttl().hidden && !/is-(aside|leaving)/.test(p.ttl().className),
      title: p.text('#ttl-title'), scroll: p.ttl().scrollTop, focus: p.doc.activeElement.getAttribute('data-ttl-act'),
      busy: p.ttl().getAttribute('aria-busy'), overview: p.text('.ttl__overview') });
    const press = () => click(p.doc, p.q('.ttl-cast__item'));
    await openCard(p, 'tmdb-movie-77');
    p.ttl().scrollTop = 420;
    press();
    const out = { person: look(), aside: p.ttl().classList.contains('is-aside'),
      unlocked: !p.doc.documentElement.classList.contains('has-ttl'), who: p.explored.slice() };
    p.tick();
    out.hidden = p.ttl().hidden;
    await openCard(p, 'show-300');
    press();
    p.tick();
    p.gets.length = 0;
    overview = 'As it is now.';
    p.ctx.history.back();
    out.second = look();
    p.ctx.history.back();
    p.tick();
    out.personAgain = look();
    p.ctx.history.back();
    out.first = look();
    await settle();
    out.upToDate = look();
    out.gets = p.gets.slice();
    p.key('Escape');
    p.tick();
    out.closed = { open: !p.ttl().hidden, at: p.loc.search + p.loc.hash };
    return out;
  },

  // A title opened from inside another, and Back to that one.
  async titleOnTitle() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL, '/api/watch/title/show-300': LIB_SHOW } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    p.ttl().scrollTop = 420;
    p.ctx.MMWatch.detail.open('show-300');
    await settle();
    const second = { title: p.text('#ttl-title'), scroll: p.ttl().scrollTop };
    p.ctx.history.back();
    return { second, first: { title: p.text('#ttl-title'), scroll: p.ttl().scrollTop, hidden: p.ttl().hidden, play: p.text('.watch-btn--play') } };
  },

  // A season chosen, another show looked at, and Back: once read through, once still being read.
  async otherShowBetween() {
    const run = async (slow) => {
      const one = { key: '301', episodes: [{ ...LIB_SHOW.episodes[0], title: 'One One' }] };
      let answer = null;
      const season = () => (slow && !answer ? new Promise((resolve) => { answer = () => resolve(one); }) : Promise.resolve(one));
      const p = load({ routes: { '/api/watch/title/show-300': LIB_SHOW, '/api/watch/title/show-300/season/1': season,
        '/api/watch/title/show-400': { ...LIB_SHOW, ref: 'show-400', library_ref: 'show-400', title: 'Saltmarsh' } } });
      p.run();
      await openCard(p, 'show-300');
      p.ctx.MM.title.seasons.open(1);
      await settle();
      p.ctx.MMWatch.detail.open('show-400');
      await settle();
      if (answer) answer();
      await settle();
      p.gets.length = 0;
      p.ctx.history.back();
      const atOnce = { title: p.text('#ttl-title'), season: shownSeason(p), shown: p.text('.ttl__seasons').includes('One One') };
      await settle();
      return { atOnce, then: p.text('.ttl__seasons').includes('One One'), reread: p.gets.includes('/api/watch/title/show-300/season/1') };
    };
    return { read: await run(false), reading: await run(true) };
  },

  // Back from a person opened from a title leads to the title; from one opened anywhere else, to nothing of it.
  async waitingUnder() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, {
      cast: [{ name: 'Mara Ellison', character: null, profile_url: null, person_id: 9001 }] }) } });
    p.run();
    p.ctx.MMWatch.explore.openPerson({ person_id: 9002 });
    p.ctx.history.back();
    await openCard(p, 'tmdb-movie-77');
    click(p.doc, p.q('.ttl-cast__item'));
    p.tick();
    p.ctx.history.back();
    return p.waited;
  },

  // Back before the sheet has finished stepping aside.
  async backMidway() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, {
      cast: [{ name: 'Mara Ellison', character: null, profile_url: null, person_id: 9001 }] }) } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    click(p.doc, p.q('.ttl-cast__item'));
    p.ctx.history.back();
    p.tick();
    return { hidden: p.ttl().hidden, aside: p.ttl().classList.contains('is-aside'), title: p.text('#ttl-title'),
      cast: p.text('.ttl-cast__name'), locked: p.doc.documentElement.classList.contains('has-ttl') };
  },

  // Genres: those Explore has are links to it, a press with a modifier is the browser's.
  async genreLinks() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, {
      genres: ['Drama', 'Sci-Fi & Fantasy', 'Noir'], genre_refs: [{ name: 'Drama', genre: 'drama' }, { name: 'Sci-Fi & Fantasy', genre: 'science-fiction' }] }) } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    const links = p.ttl().querySelectorAll('.ttl__genre');
    const e = { target: links[0], button: 0, metaKey: true, preventDefault() { this.defaultPrevented = true; } };
    links[0].listeners.click.forEach((fn) => fn(e));
    const modified = { prevented: !!e.defaultPrevented, explored: p.explored.slice() };
    click(p.doc, links[1]);
    p.tick();
    const gone = p.ttl().hidden;
    p.ctx.history.back();
    return { meta: p.text('[data-ttl-part="meta"]'), hrefs: links.map((a) => a.getAttribute('href')), modified, explored: p.explored, gone,
      focus: p.doc.activeElement.getAttribute('data-ttl-act'), at: p.loc.search + p.loc.hash };
  },

  // Escape with a person's card open.
  async escapeAndTheCard() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, {
      cast: [{ name: 'Mara Ellison', character: null, profile_url: null, person_id: 9001 }] }) } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    p.q('.cast-card').style.setProperty = () => {};
    p.ttl().listeners.pointermove.forEach((fn) => fn({ target: p.q('.ttl-cast__item'), pointerType: 'mouse' }));
    p.tick();
    const look = () => ({ card: p.q('.cast-card').classList.contains('is-open'), title: !p.ttl().classList.contains('is-leaving') });
    const out = [look()];
    p.key('Escape');
    out.push(look());
    p.key('Escape');
    out.push(look());
    return out;
  },

  async directLink() {
    const p = load({ hash: '#title=movie-120', routes: { '/api/watch/title/movie-120': LIB_MOVIE } });
    p.run();
    await settle();
    const opened = { hidden: p.ttl().hidden, gets: p.gets.slice() };
    p.key('Escape');
    return { opened, history: p.history.slice(), hash: p.loc.hash };
  },

  // Closed after the address alone opened it: which of the title's cards has the focus, where the
  // first is on its way out, the next is not shown and the one after is below the screen; and a TMDB
  // title that the library holds.
  async directLinkFocus() {
    const p = load({ hash: '#title=show-300', routes: { '/api/watch/title/show-300': LIB_SHOW } });
    const rows = p.doc.querySelector('.watch-rows');
    const first = rows.querySelector('[data-title-ref="show-300"]');
    first.closest('.watch-card').classList.add('is-leaving');
    const unseen = rows.appendChild(build(p.doc, ['a', { 'data-title-ref': 'show-300', id: 'unseen' }]));
    unseen.getClientRects = () => [];
    const below = rows.appendChild(build(p.doc, ['a', { 'data-title-ref': 'show-300', id: 'below' }]));
    below.getBoundingClientRect = () => ({ top: 2400, bottom: 2420, left: 0, right: 20, width: 20, height: 20 });
    rows.appendChild(build(p.doc, ['a', { 'data-title-ref': 'show-300', id: 'shown' }]));
    p.run();
    await settle();
    p.key('Escape');
    const t = load({ hash: '#title=tmdb-movie-77', routes: {
      '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, { library_ref: 'movie-120' }), '/api/watch/title/movie-120': LIB_MOVIE } });
    t.run();
    await settle();
    t.key('Escape');
    return { library: p.doc.activeElement.id, scanned: t.doc.activeElement.getAttribute('data-title-ref') };
  },

  // A person's own pick: what it says, its download, and what the admin is offered.
  async ownPick() {
    let asked = 0;
    const emailed = Object.assign({}, OWN_PICK, { download: Object.assign({}, OWN_PICK.download, { state: 'queued', mail: 'on' }) });
    const p = load({ admin: true, hash: '#title=pick-9', routes: { '/api/watch/title/pick-9': () => Promise.resolve(asked++ ? emailed : OWN_PICK) } });
    p.run();
    await settle();
    const out = { label: p.text('.ttl__reason .ai-label'), icon: !!p.q('.ttl__reason .ai-label .ico'), reason: p.text('.ttl__reason'), because: p.text('.ttl__because'),
      share: !!p.q('[data-ttl-act="share"]') };
    click(p.doc, p.q('.ttl-go'));
    p.q('.ttl-go').listeners.click.forEach((fn) => fn({}));
    await settle();
    return Object.assign(out, { posts: p.posts.map((x) => x.url), under: p.text('[data-ttl-part="under"]') });
  },

  // Why a pick suits the person, as the server says it.
  async pickWhy() {
    const open = async (ref, data) => {
      const p = load({ hash: '#title=' + ref, routes: { ['/api/watch/title/' + ref]: data } });
      p.run();
      await settle();
      return { head: p.text('.ttl__reason-head'), box: p.text('.ttl__reason'), because: p.text('.ttl__because') };
    };
    return {
      own: await open('pick-9', Object.assign({}, OWN_PICK, { why: 'You loved Salt, and this is the same slow sea.' })),
    };
  },

  // What a pick's box says with less to say: no reason, and one title behind it.
  async pickWithLess() {
    const open = async (over) => {
      const p = load({ hash: '#title=pick-9', routes: { '/api/watch/title/pick-9': Object.assign({}, OWN_PICK, over) } });
      p.run();
      await settle();
      return p.text('.ttl__reason');
    };
    return { label: await open({ reason: null, because_of: [] }), one: await open({ reason: null, because_of: ['Salt'] }) };
  },

  // A pick the library holds, opened from its card under the library's ref: before why is known,
  // once it is, opened again by Forward and by a reload, and when why cannot be had.
  async pickInLibrary() {
    let known;
    const routes = { '/api/watch/title/movie-120': LIB_MOVIE, '/api/watch/title/pick-9': () => new Promise((resolve, reject) => { known = { resolve, reject }; }) };
    const p = load({ routes });
    p.run();
    const link = p.doc.querySelector('[data-title-ref="show-300"]');
    link.setAttribute('data-title-ref', 'movie-120');
    link.setAttribute('data-pick-ref', 'pick-9');
    click(p.doc, link);
    await settle();
    const held = !!p.q('.ttl__actions .watch-btn--play');
    p.tick();
    await settle();
    const late = { play: !!p.q('.ttl__actions .watch-btn--play'), box: p.text('.ttl__reason'), busy: p.q('.ttl__reason').getAttribute('aria-busy') };
    known.resolve(OWN_PICK);
    await settle();
    const then = { box: p.text('.ttl__reason'), busy: p.q('.ttl__reason').getAttribute('aria-busy') };
    p.key('Escape');
    p.tick();
    p.ctx.history.go(1);
    await settle();
    const forward = p.text('.ttl__because');
    const q = load({ hash: '#title=movie-120', state: p.ctx.history.state, routes: Object.assign({}, routes, { '/api/watch/title/pick-9': OWN_PICK }) });
    q.run();
    await settle();
    const r = load({ routes });
    r.run();
    const plain = r.doc.querySelector('[data-title-ref="show-300"]');
    plain.setAttribute('data-title-ref', 'movie-120');
    click(r.doc, plain);
    await settle();
    const f = load({ hash: '#title=movie-120', state: p.ctx.history.state, routes });
    f.run();
    await settle();
    known.reject(new APIError(404, 'not_found'));
    await settle();
    return { held, late, then, forward, reloaded: q.text('.ttl__because'), refused: f.text('.ttl__reason'), notAPick: r.text('.ttl__reason') };
  },

  // A card the AI picked in a search says why on the title's page, from what the card carries.
  async aiWhy() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
    p.run();
    const link = p.doc.querySelector('[data-title-ref="tmdb-movie-77"]');
    link.setAttribute('data-ai-why', 'Slow and strange, as you like them.');
    click(p.doc, link);
    await settle();
    const r = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
    r.run();
    click(r.doc, r.doc.querySelector('[data-title-ref="tmdb-movie-77"]'));
    await settle();
    return { why: p.text('.ttl__reason'), plain: !!r.q('.ttl__reason') };
  },

  async oldRecommendationLink() {
    const plain = Object.assign({}, MOVIE_DL, { ref: 'rec-5' });
    const p = load({ admin: true, hash: '#recommendation-5', routes: { '/api/watch/title/rec-5': plain } });
    p.run();
    await settle();
    return { history: p.history.slice(), gets: p.gets.slice(), why: !!p.q('.ttl__reason'), share: !!p.q('[data-ttl-act="share"]') };
  },

  // A pick's ref says nothing of its kind: the card that opens it does, and a cold link knows none.
  async recKind() {
    const pick = Object.assign({}, REC_DL, { kind: 'show' });
    const p = load({ routes: { '/api/watch/title/rec-5': pick } });
    p.run();
    p.doc.querySelector('.watch-rows').appendChild(build(p.doc,
      ['a', { class: 'watch-card__link', href: '/#title=rec-5', 'data-title-ref': 'rec-5', 'data-kind': 'show' }, 'Pick']));
    click(p.doc, p.doc.querySelector('[data-title-ref="rec-5"]'));
    const fromCard = p.text('[data-ttl-part="kind"]');
    await settle();
    const cold = load({ hash: '#title=rec-5', routes: { '/api/watch/title/rec-5': pick } });
    cold.run();
    const fromColdLink = cold.text('[data-ttl-part="kind"]');
    await settle();
    return { fromCard, fromColdLink, loaded: cold.text('[data-ttl-part="kind"]') };
  },

  // Scrolled down inside one title, closed, then another opened (and one opened over another).
  async opensAtTop() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL, '/api/watch/title/show-300': LIB_SHOW } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    p.ttl().scrollTop = 62;
    click(p.doc, p.q('.ttl__close'));
    p.tick();
    await openCard(p, 'show-300');
    const afterClose = p.ttl().scrollTop;
    p.ttl().scrollTop = 140;
    p.ctx.MMWatch.detail.open('tmdb-movie-77', {});
    return { afterClose, overAnother: p.ttl().scrollTop };
  },

  async libraryMatchSwitches() {
    const p = load({ routes: {
      '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, { in_library: true, library_ref: 'movie-120' }),
      '/api/watch/title/movie-120': LIB_MOVIE,
    } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    return { gets: p.gets.slice(), hash: p.loc.hash, primary: primary(p) };
  },

  async escapeOrder() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    click(p.doc, p.q('[data-ttl-act="trailer"]'));
    const frame = p.q('.ttl__player iframe');
    const trailer = p.q('[data-ttl-act="trailer"]');
    const closeName = () => { const x = p.q('.ttl__close'); return [x.getAttribute('aria-label'), x.getAttribute('title') || null]; };
    const playing = {
      trailer: p.ttl().classList.contains('is-trailer'),
      faces: trailer.children.map((n) => n.textContent.trim()), usable: !trailer.hasAttribute('inert') && !trailer.disabled,
      close: closeName(), focus: p.doc.activeElement === p.q('.ttl__close'),
      src: frame.getAttribute('src'), sandbox: frame.getAttribute('sandbox'),
      allow: frame.getAttribute('allow'), referrer: frame.getAttribute('referrerpolicy'),
    };
    p.key('Escape');
    p.tick();
    const afterFirst = { trailer: p.ttl().classList.contains('is-trailer'), frame: !!p.q('.ttl__player iframe'),
      open: !p.ttl().classList.contains('is-leaving'), close: closeName(),
      focus: p.doc.activeElement === trailer };
    p.key('Escape');
    return { playing, afterFirst, closedSecond: p.ttl().classList.contains('is-leaving') };
  },

  // The browser's Back and Forward, the Trailer button, Close, a press outside and a reload while a trailer plays, in
  // a title opened from a card or from a link: what is on show and where the address stands.
  async trailerHistory() {
    const routes = { '/api/watch/title/tmdb-movie-77': MOVIE_DL };
    const look = (p) => ({ open: !p.ttl().hidden && !p.ttl().classList.contains('is-leaving'), trailer: p.ttl().classList.contains('is-trailer'), hash: p.loc.hash });
    const playing = async (opts) => {
      const p = load(Object.assign({ routes }, opts));
      p.run();
      if (opts && opts.hash) await settle(); else await openCard(p, 'tmdb-movie-77');
      click(p.doc, p.q('[data-ttl-act="trailer"]'));
      return p;
    };
    const out = {};
    let p = await playing();
    p.ctx.history.back();
    out.back = look(p);
    p.ctx.history.go(1);
    out.forward = look(p);
    p.ctx.history.back();
    p.ctx.history.back();
    out.backTwice = look(p);
    p = await playing();
    const go = p.ctx.history.go;
    let backs = 0;
    p.ctx.history.go = () => { backs++; };
    click(p.doc, p.q('[data-ttl-act="trailer"]'));
    click(p.doc, p.q('[data-ttl-act="trailer"]'));
    out.button = { asked: backs };
    go.call(p.ctx.history, -1);
    Object.assign(out.button, look(p));
    for (const [name, opts] of Object.entries({ close: {}, closeLink: { hash: '#title=tmdb-movie-77' } })) {
      p = await playing(opts);
      out[name] = ['.ttl__close', '.ttl__close'].map((sel) => { click(p.doc, p.q(sel)); return look(p); });
    }
    p = await playing();
    out.outside = [1, 2].map(() => { click(p.doc, p.q('.ttl__scrim')); return look(p); });
    // The second of two quick taps, on what the first has turned into something else.
    const twice = (sel) => [1, 2].map(() => {
      p.clock.now += 200;
      fire(p.doc, p.q(sel), 'pointerdown');
      click(p.doc, p.q(sel), { detail: 1 });
      return look(p);
    });
    p = await playing({ clock: true });
    out.doubleClick = twice('.ttl__close');
    p = load({ clock: true, routes });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    p.clock.now += 5000;
    out.trailerTwice = twice('[data-ttl-act="trailer"]')[1];
    p.clock.now += 5000;
    out.stopTwice = twice('[data-ttl-act="trailer"]')[1];
    const last = (await playing()).entries;
    p = load({ routes, hash: '#title=tmdb-movie-77', state: last[2].state, before: last.slice(0, 2) });
    p.run();
    await settle();
    out.reload = look(p);
    p.ctx.history.back();
    out.reloadBack = look(p);
    return out;
  },

  // What the player's frame says, and from where; the trailer goes back to the artwork only when
  // the frame itself says it has ended, and focus is moved only from what went with it.
  async trailerEnds() {
    const origin = 'https://www.youtube-nocookie.com';
    const run = async (make, focus) => {
      const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
      p.run();
      await openCard(p, 'tmdb-movie-77');
      click(p.doc, p.q('[data-ttl-act="trailer"]'));
      const frame = p.q('.ttl__player iframe');
      const sent = [];
      frame.contentWindow = { postMessage: (data, to) => sent.push([JSON.parse(data).event, JSON.parse(data).func, to]) };
      (frame.listeners.load || []).forEach((fn) => fn({}));
      if (focus) p.q(focus).focus();
      p.message(Object.assign({ origin, source: frame.contentWindow }, make));
      return { playing: p.ttl().classList.contains('is-trailer'), sent, focus: p.doc.activeElement.getAttribute('data-ttl-act') };
    };
    const data = (d) => ({ data: JSON.stringify(d) });
    return {
      ended: await run(data({ event: 'onStateChange', info: 0 })),
      endedInfo: await run(data({ event: 'infoDelivery', info: { playerState: 0 } }), '[data-ttl-act="primary"]'),
      endedOnTitle: await run(data({ event: 'onStateChange', info: 0 }), '.ttl__title'),
      paused: await run(data({ event: 'onStateChange', info: 2 })),
      otherOrigin: await run(Object.assign(data({ event: 'onStateChange', info: 0 }), { origin: 'https://evil.example' })),
      otherFrame: await run(Object.assign(data({ event: 'onStateChange', info: 0 }), { source: {} })),
      junk: await run({ data: '{' }),
    };
  },

  // A player that never answers, or says it cannot play, goes back to the artwork and says so; one that answers plays on.
  async trailerStuck() {
    const origin = 'https://www.youtube-nocookie.com';
    const run = async (then, how = {}) => {
      const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
      p.run();
      await openCard(p, 'tmdb-movie-77');
      click(p.doc, p.q('[data-ttl-act="trailer"]'));
      const frame = p.q('.ttl__player iframe');
      let listening = 0;
      frame.contentWindow = { postMessage: (m) => { if (JSON.parse(m).event === 'listening') listening++; } };
      const say = (d) => p.message({ origin, source: frame.contentWindow, data: JSON.stringify(d) });
      const due = (ms) => p.timers.filter((t) => t.fn && t.ms === ms).forEach((t) => { const fn = t.fn; t.fn = null; fn(); });
      // A slow connection: the player's own wait has passed before its frame has even loaded.
      if (how.slow) due(8000);
      if (how.never) due(12000);
      else (frame.listeners.load || []).forEach((fn) => fn({}));
      const loaded = p.ttl().classList.contains('is-trailer');
      then(p, say);
      due(250);
      const asked = listening;
      due(8000);
      const out = { playing: p.ttl().classList.contains('is-trailer'), told: p.toasts.map((t) => t.message),
        focus: p.doc.activeElement.getAttribute('data-ttl-act'), asked };
      return how.slow ? { loaded, ...out } : out;
    };
    return {
      silent: await run(() => {}),
      heard: await run((p, say) => say({ event: 'onReady' })),
      refused: await run((p, say) => say({ event: 'onError', info: 150 })),
      stopped: await run((p) => p.key('Escape')),
      slowThenHeard: await run((p, say) => say({ event: 'onReady' }), { slow: true }),
      slowThenSilent: await run(() => {}, { slow: true }),
      neverLoads: await run(() => {}, { never: true }),
    };
  },

  // Over the trailer's area while its frame loads and its player has not yet spoken; gone once it plays or gives way.
  async trailerLoadingMark() {
    const origin = 'https://www.youtube-nocookie.com';
    const run = async (then, loads = true) => {
      const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
      p.run();
      await openCard(p, 'tmdb-movie-77');
      click(p.doc, p.q('[data-ttl-act="trailer"]'));
      const frame = p.q('.ttl__player iframe');
      frame.contentWindow = { postMessage: () => {} };
      const say = (d) => p.message({ origin, source: frame.contentWindow, data: JSON.stringify(d) });
      const due = (ms) => p.timers.filter((t) => t.fn && t.ms === ms).forEach((t) => { const fn = t.fn; t.fn = null; fn(); });
      const mark = () => {
        const m = p.q('.ttl__player .ttl__wait');
        return m ? { text: m.textContent, role: m.getAttribute('role'), spinner: !!p.q('.ttl__wait .btn-spinner') } : null;
      };
      const pressed = mark();
      if (loads) (frame.listeners.load || []).forEach((fn) => fn({}));
      const loaded = mark();
      then({ p, say, due });
      return { pressed, loaded, after: mark(), playing: p.ttl().classList.contains('is-trailer') };
    };
    return {
      heard: await run(({ say }) => say({ event: 'onReady' })),
      refused: await run(({ say }) => say({ event: 'onError', info: 150 })),
      silent: await run(({ due }) => { due(8000); }),
      never: await run(({ due }) => { due(12000); }, false),
      closed: await run(({ p }) => p.key('Escape')),
      waiting: await run(() => {}),
    };
  },

  async trailerInView() {
    const run = async (still) => {
      const p = load({ still, routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
      p.run();
      await openCard(p, 'tmdb-movie-77');
      click(p.doc, p.q('[data-ttl-act="trailer"]'));
      return p.ttl().scrolledTo;
    };
    return { moving: await run(false), still: await run(true) };
  },

  // How the head's height eases as its trailer comes and goes: each ease, whether it was cut
  // short, and where the head stood when it was closed halfway through opening.
  async trailerHeight() {
    const out = {};
    for (const [name, steps] of Object.entries({
      openAndClose: ['press', 'end', 'press', 'end'], closedHalfway: ['press', 'press'], anotherTitle: ['press', 'another'],
      still: ['press', 'press'],
    })) {
      const p = load({ still: name === 'still', routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL, '/api/watch/title/movie-120': LIB_MOVIE } });
      p.run();
      await openCard(p, 'tmdb-movie-77');
      const eases = [];
      let easing = null;
      const head = p.q('.ttl__hero');
      Object.defineProperty(head, 'offsetHeight', { get: () => (easing ? 400 : p.ttl().classList.contains('is-trailer') ? 552 : 234) });
      head.animate = (frames, o) => {
        const ease = { from: frames[0].minHeight, to: frames[1].minHeight, ms: o.duration, cut: false };
        easing = ease;
        eases.push(ease);
        return { cancel() { if (easing === ease) { easing = null; ease.cut = true; } } };
      };
      steps.forEach((step) => {
        if (step === 'press') click(p.doc, p.q('[data-ttl-act="trailer"]'));
        else if (step === 'end') easing = null;
        else p.ctx.MMWatch.detail.open('movie-120', {});
      });
      out[name] = eases;
    }
    return out;
  },

  // A download ends while its trailer plays: the title goes on under its library ref, and Back, then
  // Close, go out of it one step at a time without loading it again.
  async scannedDuringTrailer() {
    let now = nowOf({ item: onItsWay('downloading') });
    let title = Object.assign({}, MOVIE_DL, { now });
    const library = Object.assign({}, LIB_MOVIE, { trailer_key: 'abcdefghijk' });
    const p = load({ routes: {
      '/api/watch/title/tmdb-movie-77': () => Promise.resolve(JSON.parse(JSON.stringify(title))),
      '/api/watch/title/movie-120': library,
      '/api/watch/title/tmdb-movie-77/now': () => Promise.resolve(JSON.parse(JSON.stringify(now))),
    } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    click(p.doc, p.q('[data-ttl-act="trailer"]'));
    // Its player answers, as one that plays does.
    const frame = p.q('.ttl__player iframe');
    frame.contentWindow = { postMessage: () => {} };
    p.message({ origin: 'https://www.youtube-nocookie.com', source: frame.contentWindow, data: JSON.stringify({ event: 'onReady' }) });
    now = nowOf({ library_ref: 'movie-120' });
    title = Object.assign({}, MOVIE_DL, { in_library: true, library_ref: 'movie-120', download: null, now });
    p.tick();
    await settle();
    const loaded = { hash: p.loc.hash, gets: p.gets.length };
    p.ctx.history.back();
    await settle();
    const afterBack = { hash: p.loc.hash, trailer: p.ttl().classList.contains('is-trailer'), busy: p.ttl().getAttribute('aria-busy'), again: p.gets.length - loaded.gets };
    p.key('Escape');
    return { loaded: loaded.hash, afterBack, closed: p.ttl().classList.contains('is-leaving'), end: p.loc.hash };
  },

  // What a title's page learns of it, watched elsewhere since its card was drawn, its cards are brought up to: not from its preview alone.
  async arrivalPaints() {
    const watched = Object.assign({}, LIB_MOVIE, { watched: true, mark_kind: 'movie', mark_key: '120' });
    const p = carried({ data: watched });
    const painted = [];
    p.ctx.MMWatch.marks = { paint: (mark, w) => painted.push([mark, w]) };
    p.draw();
    p.tick();
    const drawn = painted.slice();
    p.detail.openDrawn();
    await settle();
    p.tick();
    return { drawn, opened: painted };
  },

  // A mark made on the title: it is read again, Play moves on, and what was pressed stays where it was.
  async marks() {
    let seen = false;
    const show = () => Object.assign({}, LIB_SHOW, { mark_kind: 'show', mark_key: '300', watched: seen,
      play: { label: seen ? 'Play S2 · E1' : 'Play S1 · E1', href: '/watch/play/11' } });
    const p = load({ routes: { '/api/watch/title/show-300': () => Promise.resolve(JSON.parse(JSON.stringify(show()))),
      '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
    p.run();
    const painted = [];
    p.ctx.MMWatch.marks = { paint: (mark, watched) => painted.push([mark, watched]) };
    await openCard(p, 'show-300');
    const mark = () => p.q('[data-ttl-act="mark"]');
    const was = mark();
    const opened = [was.getAttribute('data-mark-toggle'), was.getAttribute('aria-pressed')];
    was.focus();
    seen = true;
    const gets = p.gets.length;
    const say = (ref) => p.doc.dispatchEvent({ type: 'mm:watch-marked', detail: { ref: 'tmdb-tv-9', refs: ['tmdb-tv-9', ref] } });
    say('show-9');
    const otherTitle = p.gets.length - gets;
    painted.length = 0;
    say('show-300');
    await settle();
    const after = { pressed: mark().getAttribute('aria-pressed'), play: primary(p).text, same: mark() === was,
      focus: p.doc.activeElement === mark(), painted };
    p.detail = p.ctx.MMWatch.detail;
    p.detail.open('tmdb-movie-77', {});
    await settle();
    return { opened, otherTitle, after, outside: p.ttl().querySelectorAll('[data-mark-toggle]').length };
  },

  // A mark's tip stays away after a press while the pointer is on it, though the page is drawn again
  // under it and it loses the focus; it comes back once the pointer leaves. Pressed from the keys, the focus leaving is enough.
  async saidUntilLeft() {
    const p = load({ routes: { '/api/watch/title/show-300': Object.assign({}, LIB_SHOW, { mark_kind: 'show', mark_key: '300', watched: false }) } });
    p.run();
    p.ctx.MMWatch.marks = { paint: () => {} };
    await openCard(p, 'show-300');
    const b = p.q('[data-ttl-act="mark"]');
    const send = (type) => (b.listeners[type] || []).forEach((fn) => fn({ type, target: b }));
    const said = () => b.classList.contains('is-said');
    send('mouseenter');
    click(p.doc, b);
    send('blur');
    const blurred = said();
    send('mouseleave');
    const left = said();
    click(p.doc, b);
    send('blur');
    return { blurred, left, keys: said() };
  },

  // A mark still drawing itself when the title's new state comes: the page is drawn anew only once it is drawn.
  async marksWaitForTheirDrawing() {
    let seen = false;
    const show = () => Object.assign({}, LIB_SHOW, { mark_kind: 'show', mark_key: '300', watched: seen,
      play: { label: seen ? 'Play S2 · E1' : 'Play S1 · E1', href: '/watch/play/11' },
      seasons: LIB_SHOW.seasons.map((x) => Object.assign({}, x, { key: '30' + x.number })),
      episodes: [{ number: 1, key: '11', title: 'Ep 11', minutes: 45, state: 'none', watched: seen, href: '/watch/play/11' }] });
    const season = () => Promise.resolve({ ok: true, key: '301', watched: seen, episodes: show().episodes });
    const p = load({ routes: { '/api/watch/title/show-300': () => Promise.resolve(JSON.parse(JSON.stringify(show()))),
      '/api/watch/title/show-300/season/1': season, '/api/watch/title/show-300/season/2': season } });
    p.run();
    p.ctx.MMWatch.marks = { paint: () => {} };
    await openCard(p, 'show-300');
    let drawn;
    const drawing = { finished: new Promise((resolve) => { drawn = resolve; }) };
    p.q('[data-ttl-act="mark"]').getAnimations = () => [drawing];
    seen = true;
    p.doc.dispatchEvent({ type: 'mm:watch-marked', detail: { ref: 'show-300', refs: ['show-300'] } });
    await settle();
    const waiting = primary(p).text;
    drawn();
    await settle();
    return { waiting, after: primary(p).text, ep: p.q('[data-mark-toggle="episode/11"]').getAttribute('aria-pressed') };
  },

  async noTrailerKey() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, { trailer_key: null }) } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    return { trailer: !!p.q('[data-ttl-act="trailer"]'), primary: primary(p).text };
  },

  async keepMenuEscapeFirst() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    // keep.js handles Escape for its open menu first and marks the event handled.
    const e = p.key('Escape', { defaultPrevented: true });
    return { open: !p.ttl().hidden && !p.ttl().classList.contains('is-leaving'), handled: e.defaultPrevented };
  },

  async loadFails() {
    let fail = true;
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': () => (fail ? Promise.reject(new APIError(502, 'tmdb_request_failed')) : Promise.resolve(MOVIE_DL)) } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    const failed = { line: p.text('.ttl__failed-line'), buttons: p.ttl().querySelectorAll('.ttl__failed button').map((b) => b.textContent.trim()) };
    fail = false;
    click(p.doc, p.ttl().querySelectorAll('.ttl__failed button')[0]);
    await settle();
    return { failed, retried: primary(p) };
  },

  async loadNotFound() {
    const p = load({});
    p.run();
    await openCard(p, 'show-300');
    return p.ttl().querySelectorAll('.ttl__failed button').map((b) => b.textContent.trim());
  },

  async downloadJoined() {
    const film = Object.assign({}, MOVIE_DL, { download: Object.assign({}, MOVIE_DL.download, { mail: 'on' }) });
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': film },
      posted: { '/api/search/download': { ok: true, joined: true, message: 'Meridian is already on its way.' } } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    return p.toasts.map((t) => t.message);
  },

  // A first answer before Radarr had: the page asks once more a little later, and draws what that says,
  // unless the person has moved on or pressed Download meanwhile.
  async radarrLate() {
    const ref = 'tmdb-movie-77';
    async function run(how) {
      const answers = [];
      let held = null;
      const p = load({ routes: {
        ['/api/watch/title/' + ref]: () => {
          const first = !answers.length;
          const dl = first && how !== 'answered' ? { state: null, answered: false } : { state: how === 'pressed' ? null : 'queued', answered: true };
          const data = Object.assign({}, MOVIE_DL, { download: Object.assign({}, MOVIE_DL.download, dl),
            now: nowOf({ item: dl.state ? onItsWay(dl.state) : null }) });
          answers.push(dl);
          if (!first && how === 'moved') return new Promise((resolve) => { held = () => resolve(data); });
          return Promise.resolve(JSON.parse(JSON.stringify(data)));
        },
        '/api/watch/title/show-300': LIB_SHOW,
      } });
      p.run();
      await openCard(p, ref);
      p.q('[data-ttl-act="primary"]').focus();
      const later = () => p.timers.filter((t) => t.fn && t.ms === 2000);
      const waits = later().length;
      if (how === 'pressed') {
        click(p.doc, p.q('[data-ttl-act="primary"]'));
        await settle();
      }
      later().forEach((t) => { const fn = t.fn; t.fn = null; fn(); });
      await settle();
      if (how === 'moved') {
        await openCard(p, 'show-300');
        if (held) held();
        await settle();
      }
      later().forEach((t) => { const fn = t.fn; t.fn = null; fn(); });
      await settle();
      const asked = p.gets.filter((g) => g === '/api/watch/title/' + ref).length;
      return { waits, asked, primary: primary(p).text, focus: p.doc.activeElement.getAttribute('data-ttl-act'),
        told: p.events.filter((e) => e.ref === ref && e.download_state === 'queued').length };
    }
    return { late: await run('late'), answered: await run('answered'), moved: await run('moved'), pressed: await run('pressed') };
  },

  // While the title loads, the kicker already says what kind it is.
  async loadingKind() {
    const pending = () => new Promise(() => {});
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': pending, '/api/watch/title/show-300': pending } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-movie-77', { title: 'Meridian' });
    const movie = p.text('[data-ttl-part="kind"]');
    p.ctx.MMWatch.detail.open('show-300', { title: 'Brightwater' });
    return { movie, show: p.text('[data-ttl-part="kind"]') };
  },

  async collectionPlace() {
    const out = {};
    const parts = (p) => p.q('[data-ttl-part="body"]').children.map((n) => n.className.split(' ')[0]);
    for (const [name, title] of [['film', Object.assign({}, MOVIE_DL, { in_collection: true })], ['lone', Object.assign({}, MOVIE_DL, { in_collection: false })], ['show', LIB_SHOW]]) {
      const url = '/api/watch/title/' + title.ref;
      let answer;
      const p = load({ collection: true, routes: { [url]: () => new Promise((resolve) => { answer = resolve; }), [url + '/collection']: () => new Promise(() => {}) } });
      p.run();
      p.ctx.MMWatch.detail.open(title.ref, { title: title.title });
      const loading = parts(p);
      answer(title);
      await settle();
      out[name] = { loading, drawn: parts(p).filter((c) => c !== 'ttl__collsec' || !p.q('.ttl__collsec').hidden) };
    }
    return out;
  },

  async showDirector() {
    const p = load({ routes: { '/api/watch/title/tmdb-tv-90': Object.assign({}, TV_DL, { director: 'Ada Rimmington' }) } });
    p.run();
    p.ctx.MMWatch.detail.open('tmdb-tv-90', {});
    await settle();
    return { credit: p.text('.ttl__credit') };
  },

  // Radarr refused the request itself: the reason, with no Try again, as pressing again would be refused again.
  async downloadRefused() {
    const refused = new APIError(502, 'arr_failed', "Radarr didn't take it.");
    refused.data.retry = false;
    const p = load({ admin: true, routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL }, posted: { '/api/search/download': refused } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    return { text: p.text('.ttl__error'), retry: !!p.q('[data-ttl-act="retry"]') };
  },

  // A viewer whose add is refused for good is told so, and is offered no try again.
  async downloadRefusedForViewer() {
    const refused = new APIError(502, 'arr_failed', "Radarr didn't take it.");
    refused.data.retry = false;
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL }, posted: { '/api/search/download': refused } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    return { text: p.text('.ttl__error'), retry: !!p.q('[data-ttl-act="retry"]') };
  },

  // A viewer is told the title was not added and to try later, not which service failed.
  async downloadFailsForViewer() {
    const p = load({
      routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL },
      posted: { '/api/search/download': new APIError(502, 'arr_failed', "Radarr didn't take it.") },
    });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    click(p.doc, p.q('[data-ttl-act="primary"]'));
    await settle();
    return p.text('.ttl__error');
  },

  // A pick's ref says nothing of which title it is: what the page tells of it does.
  async eventOfAPickNamesItsTitle() {
    const item = { state: 'searching', group: 'way', looking: true, told: null, mine: true, can: [] };
    const p = load({ routes: { '/api/watch/title/rec-5': Object.assign({}, REC_DL, { tmdb_ref: 'tmdb-movie-78', now: nowOf({ item }) }) } });
    p.run();
    p.ctx.MMWatch.detail.open('rec-5', {});
    await settle();
    return p.events.map((e) => [e.ref, e.tmdb_ref]);
  },

  // Opening a title tells its cards what its reply says, even where this page knew nothing: gone from
  // the Arr, or in the library under another ref; an Arr that did not answer says nothing.
  async openedTellsCards() {
    const open = async (data) => {
      const p = load({ routes: { '/api/watch/title/rec-5': data, '/api/watch/title/movie-120': LIB_MOVIE } });
      p.run();
      p.ctx.MMWatch.detail.open('rec-5', {});
      await settle();
      return p.events.map((e) => [e.ref, e.download_state, e.title]);
    };
    const dl = (answered) => Object.assign({}, REC_DL, { download: Object.assign({}, REC_DL.download, { answered }) });
    return {
      gone: await open(dl(true)),
      noAnswer: await open(dl(false)),
      inLibrary: await open(Object.assign({}, REC_DL, { in_library: true, library_ref: 'movie-120', download: null })),
    };
  },

  // A title whose file is here and does not play: its cards are told that, not that it can be got.
  async aHeldFileTellsCards() {
    const p = load({ routes: { '/api/watch/title/rec-5': Object.assign({}, REC_DL, { now: nowOf({ plex: { note: 'N', badge: 'Needs you' } }) }) } });
    p.run();
    p.ctx.MMWatch.detail.open('rec-5', {});
    await settle();
    return p.events.map((e) => [e.download_state, e.download_says.text]);
  },

  // A film not out yet: its cards name its day in the badge's few words, not the button's.
  async aFilmNotOutTellsCards() {
    const item = { state: 'coming', group: 'way', mine: true, can: [] };
    const now = nowOf({ item, airs: '2031-01-15', at_home: true, comes: 'At home from 15\u00a0Jan\u00a02031', comes_short: 'Home 15\u00a0Jan\u00a02031' });
    const p = load({ routes: { '/api/watch/title/rec-5': Object.assign({}, REC_DL, { now }) } });
    p.run();
    p.ctx.MMWatch.detail.open('rec-5', {});
    await settle();
    return p.events.map((e) => e.download_says.text);
  },

  // Titles there is nothing to press for: a film with no way to download it, and library titles
  // Plex cannot give.
  async nothingToPress() {
    const gone = (err, title) => Object.assign({}, title, { play: null, plex_error: err, mark_kind: title.kind === 'show' ? 'show' : 'movie', mark_key: '120' });
    const p = load({ routes: {
      '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, { download: null }),
      '/api/watch/title/movie-120': gone('unreachable', LIB_MOVIE),
      '/api/watch/title/movie-121': gone('gone', Object.assign({}, LIB_MOVIE, { ref: 'movie-121', library_ref: 'movie-121' })),
      '/api/watch/title/show-300': gone('unreachable', LIB_SHOW),
    } });
    p.run();
    const open = async (ref) => {
      p.ctx.MMWatch.detail.open(ref, {});
      await settle();
      return { primary: primary(p), under: p.text('[data-ttl-part="under"]'), mark: !!p.q('[data-ttl-act="mark"]'),
        statuses: p.ttl().querySelectorAll('[data-ttl-part="under"] .ttl__status, [data-ttl-part="under"] .ttl__note').map((n) => [n.className, !!n.querySelector('.ico'), n.textContent]) };
    };
    return { film: await open('tmdb-movie-77'), unreachable: await open('movie-120'), gone: await open('movie-121'), show: await open('show-300') };
  },

  // What stands for a title while it loads: for an admin the facts card, and how far it was watched as its card says.
  async loadingPlaces() {
    const pending = () => new Promise(() => {});
    const onTrending = (admin, inLibrary) => {
      const p = load({ admin, adminApi: {}, routes: { '/api/watch/title/tmdb-movie-77': pending } });
      const link = p.doc.querySelector('[data-title-ref="tmdb-movie-77"]');
      if (inLibrary) link.setAttribute('data-in-library', '');
      p.run();
      click(p.doc, link);
      return [p.q('.ttl__lead').querySelectorAll('aside').length, p.q('.ttl__actions').children.length];
    };
    const run = (ref, admin, begun) => {
      const p = load({ admin, adminApi: {}, routes: { ['/api/watch/title/' + ref]: pending } });
      const card = p.doc.querySelector('.watch-card');
      if (begun) card.appendChild(build(p.doc, ['progress', { class: 'watch-bar' }]));
      p.run();
      p.ctx.MMWatch.detail.open(ref, { title: 'X', origin: card });
      return [p.q('.ttl__lead').querySelectorAll('aside').length, p.q('.ttl__lead').querySelectorAll('.ttl__progress').length];
    };
    return { admin: run('movie-120', true, true), viewer: run('movie-120', false, false), elsewhere: run('tmdb-movie-77', true, true),
      trending: [onTrending(true, true), onTrending(true, false), onTrending(false, true)] };
  },

  // Play on a TV, beside Play: with TVs to choose, with none of mediaman's to ask, and of no such page.
  async playOn() {
    const open = async (title, o) => {
      const ref = title.ref;
      const p = load({ routes: { ['/api/watch/title/' + ref]: title, '/api/tvs': { tvs: [] } }, ...o });
      p.run();
      p.ctx.MMWatch.detail.open(ref, {});
      await settle();
      const b = p.q('[data-ttl-act="play-on"]');
      return { p, says: b && { label: b.getAttribute('aria-label'), hidden: b.hidden, afterPlay: [...p.q('.ttl__actions').children].filter((n) => !n.hidden)[1] === b }, wide: p.q('.ttl__actions').classList.contains('has-play-on') };
    };
    const film = { ...LIB_MOVIE, play: { label: 'Play', href: '/watch/play/120', progress_pct: null, minutes_left: null } };
    const shown = await open(film, { playOn: true });
    shown.p.q('[data-ttl-act="play-on"]').focus();
    shown.p.doc.dispatchEvent(new shown.p.ctx.CustomEvent('mm:watch-marked', { detail: { refs: [film.ref] } }));
    shown.p.doc.dispatchEvent({ type: 'mm:title-changed', detail: { ref: film.ref, download_state: null, download_pct: null } });
    await settle();
    const now = shown.p.q('[data-ttl-act="play-on"]');
    // Its disk away: as it is opened, and gone and back while it is open.
    const plex = { note: 'n', badge: 'Can’t be played right now' };
    const away = { ...film, now: { ...film.now, plex } };
    const opened = await open(away, { playOn: true });
    const open_ = await open(film, { playOn: true });
    const page = open_.p.ctx.MM.title.page;
    const has = () => Boolean(open_.p.q('[data-ttl-act="play-on"]'));
    const stands = page.now().plex;
    page.now().plex = plex;
    page.changed();
    const left = has();
    page.now().plex = stands;
    page.changed();
    return {
      away: [opened.says || null, opened.wide, left, has(), open_.p.q('.ttl__actions').classList.contains('has-play-on')],
      shown: shown.says,
      redrawn: shown.p.doc.activeElement === now,
      wide: [shown.wide, shown.p.q('.ttl__actions').classList.contains('has-play-on'), (await open(film, {})).wide],
      noTvs: (await open(film, { playOn: true, routes: { ['/api/watch/title/' + film.ref]: film } })).says,
      notHeld: (await open(MOVIE_DL, { playOn: true })).says,
      without: (await open(film, {})).says,
    };
  },

  async viewerNoAdmin() {
    const p = load({ routes: { '/api/watch/title/movie-120': LIB_MOVIE, '/api/watch/admin/title/movie-120': FACTS } });
    p.run();
    p.ctx.MMWatch.detail.open('movie-120', {});
    await settle();
    return { gets: p.gets, facts: !!p.q('.ttl-facts') };
  },

  // What stands where before and after a title arrives.
  async arrival() {
    const run = async (over) => {
      const p = load({ routes: { '/api/watch/title/movie-120': Object.assign({}, LIB_MOVIE, over) } });
      p.run();
      p.ctx.MMWatch.detail.open('movie-120', {});
      const look = () => ({ tagline: p.q('[data-ttl-part="tagline"]').hidden ? 'none' : 'held', first: p.q('.ttl__main').children[0].className.split(' ')[0] });
      const bar = () => p.q('[data-ttl-part="tagline"]').querySelectorAll('.ttl__tagline-skel').length;
      const loading = look();
      const bars = [bar()];
      await settle();
      return { loading, loaded: look(), bars: bars.concat(bar()), leaving: p.text('[data-ttl-part="under"] .ttl__leaving') };
    };
    return { tagline: await run({}), without: await run({ tagline: null }) };
  },

  /* Ratings that are still to come: what came with the title keeps its place, and another title's page is let be.
     Their line is held for them, with nothing drawn for a rating the title may not have. */
  async lateRatings() {
    const asked = '/api/watch/title/movie-120/ratings';
    const page = async (ratings) => {
      const answers = [];
      const p = load({ routes: { '/api/watch/title/movie-120': { ...LIB_MOVIE, ratings, ratings_pending: true, cast: [{ name: 'Mara Ellison', character: 'Ines', profile_url: null, person_id: 9001 }] },
        '/api/watch/title/tmdb-movie-77': { ...MOVIE_DL, ratings: { imdb: '5.0', rt: null, tmdb: null, metascore: null }, ratings_pending: false },
        [asked]: (o) => new Promise((resolve, reject) => { answers.push({ resolve, reject, signal: (o && o.signal) || {} }); }) } });
      p.run();
      p.ctx.MMWatch.detail.open('movie-120', {});
      await settle();
      const texts = (nodes) => nodes.map((n) => n.textContent);
      return { p, answers, look: () => ({ shown: texts(p.ttl().querySelectorAll('[data-rating]')), line: !!p.q('[data-ttl-part="ratings"]'),
        held: !!p.q('.ttl__ratings-wait'), waiting: p.q('.ttl__ratings-wait') ? texts(p.q('.ttl__ratings-wait').children) : [] }) };
    };
    const early = { imdb: null, rt: null, tmdb: 7.4, metascore: null };
    const came = await page(early);
    const out = { before: came.look(), asked: came.p.gets.filter((g) => g === asked).length };
    came.answers[0].resolve({ ok: true, ratings: { imdb: '8.3', rt: '91%', tmdb: 7.4, metascore: null } });
    await settle();
    out.after = came.look();
    const none = await page(early);
    none.answers[0].reject(new APIError(502, 'x'));
    await settle();
    out.failed = none.look();
    const empty = await page({ ...early, tmdb: null });
    out.held = empty.look();
    empty.answers[0].resolve({ ok: true, ratings: {} });
    await settle();
    out.empty = empty.look();
    const old = await page({ ...early, imdb: '8.1' });
    old.answers[0].resolve({ ok: true, ratings: { imdb: '8.2', rt: null, tmdb: 7.4, metascore: '70' } });
    await settle();
    out.renewed = old.look().shown;
    const brief = old.p.q('[data-rating="metascore"] .ttl-rating__brief');
    out.brief = [brief.getAttribute('data-brief'), brief.getAttribute('aria-hidden')];
    const moved = await page(early);
    moved.p.ctx.MMWatch.detail.open('tmdb-movie-77', {});
    await settle();
    out.dropped = [moved.answers[0].signal.aborted === true];
    moved.answers[0].resolve({ ok: true, ratings: { imdb: '8.3', rt: null, tmdb: 7.4, metascore: null } });
    await settle();
    out.moved = moved.p.text('.ttl__ratings');
    out.others = moved.p.gets.filter((g) => /ratings$/.test(g));
    const shut = await page(early);
    click(shut.p.doc, shut.p.q('.ttl-cast__item'));
    shut.p.tick();
    out.dropped.push(shut.answers[0].signal.aborted === true);
    shut.answers[0].reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
    shut.p.ctx.history.back();
    await settle();
    out.again = [shut.answers.length, shut.look().held];
    return out;
  },

  async safePath() {
    const p = load({});
    p.run();
    const inputs = ['/watch/movie/1', '//evil.example', '/\\evil.example', '/\t/evil.example', '/\n/evil.example',
      '/\r/evil.example', '/watch\t/x', 'https://evil.example/'];
    return inputs.map((v) => [v, p.ctx.MMWatch.core.safePath(v)]);
  },

  async pictureOnAPhone() {
    const p = load({ narrow: true, pictures: 'pending', routes: { '/api/watch/title/movie-120': LIB_MOVIE } });
    p.run();
    p.ctx.MMWatch.detail.open('movie-120', {});
    await settle();
    return hero(p).art;
  },

  async pictureOnABigScreen() {
    const out = {};
    for (const [name, opts] of Object.entries({ wide: { width: 1920 }, sharp: { width: 1280, ratio: 2 }, plain: {} })) {
      const p = load({ ...opts, pictures: 'pending', routes: { '/api/watch/title/movie-120': LIB_MOVIE } });
      p.run();
      p.ctx.MMWatch.detail.open('movie-120', {});
      await settle();
      out[name] = hero(p).art;
    }
    return out;
  },

  async pictures() {
    const film = Object.assign({}, LIB_MOVIE, { poster_url: '/api/poster/120' });
    const out = {};
    for (const [name, steps] of Object.entries({
      plex: ['wide'], tmdb: ['failed', 'wide'], poster: ['failed', 'failed'],
      unfit: ['narrow', 'wide'], unfitBoth: ['narrow', 'narrow'],
    })) {
      const p = load({ pictures: 'pending', routes: { '/api/watch/title/movie-120': film } });
      p.run();
      p.ctx.MMWatch.detail.open('movie-120', {});
      await settle();
      const art = p.q('[data-ttl-part="art"]');
      const first = hero(p);
      steps.forEach((how) => settlePicture(art, how));
      out[name] = { first, end: hero(p) };
    }
    return out;
  },

  // When the buttons come and whether the head is short, for a title whose pictures all fail
  // before the wait is over, after it, or show.
  async headHeight() {
    const out = {};
    for (const [name, steps] of Object.entries({
      none: ['failed', 'failed'], slow: ['wait', 'failed', 'failed'], wide: ['wide'],
    })) {
      const p = load({ pictures: 'pending', routes: { '/api/watch/title/movie-120': Object.assign({}, LIB_MOVIE, { poster_url: null }) } });
      p.run();
      p.ctx.MMWatch.detail.open('movie-120', {});
      await settle();
      const look = () => ({ buttons: !!primary(p), short: p.ttl().classList.contains('is-short'), late: p.ttl().classList.contains('is-late') });
      const looks = [look()];
      steps.forEach((how) => {
        if (how === 'wait') p.timers.filter((t) => t.fn && t.ms === 400).forEach((t) => t.fn());
        else settlePicture(p.q('[data-ttl-part="art"]'), how);
        looks.push(look());
      });
      out[name] = looks;
    }
    const gone = load({ routes: {} });
    gone.run();
    gone.ctx.MMWatch.detail.open('movie-120', {});
    await settle();
    out.failed = gone.ttl().classList.contains('is-short');
    return out;
  },

  async picturesOutsideTheLibrary() {
    const out = {};
    for (const [name, over] of Object.entries({
      backdrop: {}, posterOnly: { backdrop_url: null, poster_url: '/api/watch/img/tmdb/w500/p.jpg' }, none: { backdrop_url: null },
    })) {
      const p = load({ routes: { '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, over) } });
      p.run();
      await openCard(p, 'tmdb-movie-77');
      out[name] = hero(p);
    }
    return out;
  },

  // Scrolled until the title's text is about to go under Close's bar, then past it, and back.
  async scrolledPastHead() {
    const p = load({ routes: { '/api/watch/title/show-300': LIB_SHOW } });
    p.run();
    await openCard(p, 'show-300');
    const root = p.ttl();
    p.q('.ttl__bar').getBoundingClientRect = () => ({ top: 0, bottom: 56 });
    p.q('.ttl__head').getBoundingClientRect = () => ({ top: 100 - root.scrollTop, bottom: 200 - root.scrollTop });
    return [0, 43, 44, 600, 10].map((at) => {
      root.scrollTop = at;
      (root.listeners.scroll || []).forEach((fn) => fn({ target: root }));
      return root.classList.contains('is-past');
    });
  },

  // The window turned while the sheet stands scrolled: where the title's text is moves with it.
  async turnedPastHead() {
    const p = load({ routes: { '/api/watch/title/show-300': LIB_SHOW } });
    p.run();
    await openCard(p, 'show-300');
    let top = 100;
    p.q('.ttl__bar').getBoundingClientRect = () => ({ top: 0, bottom: 56 });
    p.q('.ttl__head').getBoundingClientRect = () => ({ top: top - p.ttl().scrollTop, bottom: 0 });
    p.ttl().scrollTop = 60;
    return [100, 400, 100].map((at) => {
      top = at;
      p.fireWindow('resize');
      return p.ttl().classList.contains('is-past');
    });
  },

  // The window turns while a closed title is on its way out.
  async turnedWhileLeaving() {
    const p = load({ routes: { '/api/watch/title/show-300': LIB_SHOW } });
    p.run();
    await openCard(p, 'show-300');
    p.q('.ttl__bar').getBoundingClientRect = () => ({ top: 0, bottom: 56 });
    p.q('.ttl__head').getBoundingClientRect = () => ({ top: 0, bottom: 0 });
    p.key('Escape');
    p.ttl().scrollTop = 60;
    p.fireWindow('resize');
    return p.ttl().classList.contains('is-past');
  },

  // Opened by a link that names a season: the one on show and its episodes.
  async openOnSeason() {
    const run = async (href, season, seasons) => {
      const p = load({ routes: { '/api/watch/title/show-300': seasons ? { ...LIB_SHOW, seasons } : LIB_SHOW, '/api/watch/title/show-300/season/1': season } });
      const link = p.doc.body.appendChild(build(p.doc, ['a', { 'data-title-ref': 'show-300', 'data-title-at': 'episodes', href }, 'Episodes']));
      p.run();
      click(p.doc, link);
      await settle();
      return { on: shownSeason(p), first: p.q('.ttl__seasons').textContent.includes('One One'),
        asked: p.gets.filter((c) => c.includes('/season/')).length };
    };
    const one = { key: '301', episodes: [{ ...LIB_SHOW.episodes[0], title: 'One One' }] };
    return { named: await run('/watch/show/300?season=1', one), own: await run('/watch/show/300?season=2', one),
      none: await run('/watch/show/300', one), gone: await run('/watch/show/300?season=9', one), failed: await run('/watch/show/300?season=1', new APIError(503, 'x')),
      path: await run('/show/brightwater-300/season-1', one), slug: await run('/show/season-1', one) };
  },

  // Opened by an address that names a season, as a show's address of before leads to it.
  async openOnSeasonByAddress() {
    const one = { key: '301', episodes: [{ ...LIB_SHOW.episodes[0], title: 'One One' }] };
    const p = load({ hash: '#title=show-300&season=1', routes: { '/api/watch/title/show-300': LIB_SHOW, '/api/watch/title/show-300/season/1': one } });
    p.run();
    await settle();
    return { open: !p.ttl().hidden, title: p.gets[0],
      on: shownSeason(p), first: p.q('.ttl__seasons').textContent.includes('One One') };
  },

  // Opened by a link to its episodes: where it is scrolled and what has the focus once it has come;
  // then where the person scrolled it while it loaded, and a film's, which has none.
  async openAtEpisodes() {
    const run = async (ref, data, scrolled) => {
      let answer = null;
      const p = load({ routes: { ['/api/watch/title/' + ref]: () => new Promise((resolve) => { answer = () => resolve(JSON.parse(JSON.stringify(data))); }) } });
      const link = p.doc.body.appendChild(build(p.doc, ['a', { 'data-title-ref': ref, 'data-title': 'It', 'data-title-at': 'episodes', href: '/watch/show/300' }, 'Episodes']));
      p.run();
      Object.defineProperty(Node.prototype, 'offsetTop', { configurable: true, get() { return this.classList.contains('ttl__seasons') ? 900 : this.classList.contains('ttl__sheet') ? 40 : 0; } });
      Object.defineProperty(p.q('.ttl__bar'), 'offsetHeight', { value: 56 });
      click(p.doc, link);
      p.ttl().scrollTop = scrolled;
      answer();
      await settle();
      const a = p.doc.activeElement;
      return { to: p.ttl().scrolledTo ? p.ttl().scrolledTo.top : null, focus: a.textContent, hash: p.loc.hash };
    };
    return { show: await run('show-300', LIB_SHOW, 0), scrolled: await run('show-300', LIB_SHOW, 200), film: await run('movie-120', LIB_MOVIE, 0) };
  },

  async focusTrap() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    const close = p.q('.ttl__close');
    const buttons = p.ttl().querySelectorAll('button').filter((b) => !b.closest('[hidden]'));
    const last = buttons[buttons.length - 1];
    last.focus();
    const fwd = p.key('Tab', { shiftKey: false });
    const wrappedToFirst = p.doc.activeElement === close;
    const back = p.key('Tab', { shiftKey: true });
    const wrappedToLast = p.doc.activeElement === last;
    const outside = p.doc.getElementById('watch-search');
    const behind = () => { for (let n = outside; n; n = n.parentNode) if (n.inert) return true; return false; };
    const held = behind();
    (p.doc.listeners.focusin || []).forEach((fn) => fn({ target: outside }));
    const pulledBack = p.doc.activeElement === p.q('#ttl-title');
    p.key('Escape');
    await settle();
    return { held, freed: !behind(), wrappedToFirst, prevented: [fwd.defaultPrevented, back.defaultPrevented], wrappedToLast, pulledBack };
  },

  // Titles opened from cards of pages that are gone by the time the next one is opened.
  async cardsThatGo() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL, '/api/watch/title/show-300': LIB_SHOW } });
    p.run();
    const held = [];
    const open = async (ref) => {
      const page = p.doc.body.appendChild(build(p.doc, ['a', { 'data-title-ref': ref }, 'A card']));
      held.push(new WeakRef(page));
      click(p.doc, page);
      await settle();
      click(p.doc, p.q('[data-ttl-close]'));
      p.tick();
      page.remove();
      p.doc.activeElement = p.doc.body;
    };
    for (let i = 0; i < 3; i++) {
      await open('tmdb-movie-77');
      await open('show-300');
    }
    await openCard(p, 'tmdb-movie-77');
    await settle();
    v8.setFlagsFromString('--expose-gc');
    vm.runInNewContext('gc')();
    return { held: held.filter((r) => r.deref()).length };
  },

  // A person's card open in the strip when the title goes: for another, or closed.
  async cardOfAPersonGoes() {
    const cast = [{ name: 'Mara Ellison', character: null, profile_url: null, person_id: 9001 }];
    const out = {};
    for (const how of ['title', 'closed']) {
      const p = load({ routes: { '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, { cast }), '/api/watch/title/show-300': () => new Promise(() => {}) } });
      p.run();
      await openCard(p, 'tmdb-movie-77');
      p.q('.cast-card').style.setProperty = () => {};
      p.ttl().listeners.pointermove.forEach((fn) => fn({ target: p.q('.ttl-cast__item'), pointerType: 'mouse' }));
      p.tick();
      const look = () => p.q('.cast-card').classList.contains('is-open');
      const was = look();
      if (how === 'title') p.ctx.MMWatch.detail.open('show-300');
      else p.ctx.MMWatch.detail.close();
      await settle();
      out[how] = [was, look()];
    }
    return out;
  },

  // The director leads to the page of their titles, and Back finds the focus on them; one TMDB gives no id for is words.
  async directorLink() {
    const p = load({ routes: { '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, { director: 'Ada Rimmington', director_id: 9008 }) } });
    p.run();
    await openCard(p, 'tmdb-movie-77');
    const link = p.q('.ttl__credit a');
    const out = { text: p.text('.ttl__credit'), href: link && link.getAttribute('href') };
    const e = { target: link, button: 0, ctrlKey: true, preventDefault() { this.defaultPrevented = true; } };
    link.listeners.click.forEach((fn) => fn(e));
    out.modified = !!e.defaultPrevented;
    click(p.doc, link);
    out.explored = p.explored.slice();
    p.tick();
    p.ctx.history.back();
    out.focus = p.doc.activeElement.getAttribute('data-ttl-act');
    const q = load({ routes: { '/api/watch/title/tmdb-movie-77': Object.assign({}, MOVIE_DL, { director: 'Ada Rimmington', director_id: null }) } });
    q.run();
    await openCard(q, 'tmdb-movie-77');
    out.plain = [q.text('.ttl__credit'), !!q.q('.ttl__credit a')];
    return out;
  },
};

// The set of thumbs: the request held, then its answer; and what the page is when the answer comes.
scenarios.thumbs = async () => {
  const URL = '/api/watch/ratings?refs=';
  const asked = [];
  const p = load({ thumbs: true, routes: {
    '/api/watch/title/movie-120': LIB_MOVIE, '/api/watch/title/show-300': LIB_SHOW,
    [URL + 'movie-120']: () => new Promise((resolve) => asked.push(resolve)),
    [URL + 'show-300']: { ok: true, ratings: { 'show-300': { level: null, rateable: true } } },
    '/api/watch/title/tmdb-movie-77': MOVIE_DL,
  } });
  p.run();
  const open = async (ref) => { p.ctx.MMWatch.detail.open(ref, { push: true }); await settle(); };
  const due = async (ms) => { p.timers.filter((t) => t.fn && t.ms === ms).forEach((t) => { const fn = t.fn; t.fn = null; fn(); }); await settle(); };
  const set = () => p.q('.ttl__main .rate');
  const on = () => set().querySelectorAll('button').map((b) => b.getAttribute('aria-pressed'));
  await open('movie-120');
  const out = { skel: !!p.q('.ttl__rate-skel') };
  await due(0);
  out.waits = !!p.q('.ttl__overview');
  asked[0]({ ok: true, ratings: { 'movie-120': { level: 1, rateable: true } } });
  await settle();
  out.order = p.q('.ttl__main').children.map((n) => n.className.split(' ')[0]);
  out.rated = on();
  const b = set().querySelectorAll('button')[3];
  b.focus();
  click(p.doc, b);
  out.pressed = [on(), p.posts.slice()];
  // Drawn again, as when an episode is marked: the same thumb keeps the focus.
  p.doc.dispatchEvent({ type: 'mm:watch-marked', detail: { ref: 'movie-120', refs: ['movie-120'] } });
  await settle();
  out.redrawn = [set().querySelectorAll('button')[3] !== b, p.doc.activeElement === set().querySelectorAll('button')[3], on()];
  const left = set().querySelectorAll('button');
  await open('show-300');
  await due(0);
  out.next = on();
  click(p.doc, left[0]); // a set no longer on show is not painted
  out.old = left[0].getAttribute('aria-pressed');
  p.ctx.history.back();
  await settle();
  out.back = on();
  const last = set().querySelectorAll('button');
  p.key('Escape');
  p.tick();
  p.ctx.MM.ratings.set('movie-120', 1);
  out.closed = last.map((n) => n.getAttribute('aria-pressed'));
  return out;
};

// The focus goes from a title's page to the bar of what plays on a TV, then behind the page.
scenarios.tvBar = async () => {
  const p = load({ routes: { '/api/watch/title/movie-120': LIB_MOVIE } });
  p.doc.body.append(build(p.doc, ['section', { id: 'tv-mini' }, ['button', { id: 'tv-pause' }, 'Pause']]));
  p.run();
  p.ctx.MMWatch.detail.open('movie-120', { push: true });
  await settle();
  const go = (n) => { n.focus(); (p.doc.listeners.focusin || []).forEach((fn) => fn({ target: n })); };
  go(p.doc.getElementById('tv-pause'));
  const out = { bar: p.doc.activeElement.id };
  go(p.doc.querySelector('[data-title-ref]'));
  out.behind = p.doc.activeElement.id;
  go(p.doc.getElementById('tv-pause'));
  p.key('Escape');
  out.closed = p.ttl().classList.contains('is-leaving');
  return out;
};

// What finds more like a title comes to be known after the title opened; then one that is no one's, and one by its TMDB id.
scenarios.like = async () => {
  let named = LIB_MOVIE.title;
  const p = load({ routes: { '/api/watch/title/movie-120': () => Promise.resolve(Object.assign({}, LIB_MOVIE, { title: named, poster_url: '/api/watch/poster/120' })), '/api/watch/title/rec-3': Object.assign({}, MOVIE_DL, { ref: 'rec-3' }),
    '/api/watch/title/tmdb-movie-77': MOVIE_DL,
    '/api/watch/title/rec-4': Object.assign({}, MOVIE_DL, { ref: 'rec-4', tmdb_ref: 'tmdb-movie-78', download: null }) } });
  p.run();
  const b = () => p.q('[data-ttl-act="like"]');
  const acts = () => p.q('[data-ttl-part="actions"]').children.filter((n) => !n.hidden).map((n) => n.getAttribute('data-ttl-act')).slice(0, 2);
  const open = async (ref) => { p.ctx.MMWatch.detail.open(ref, { push: true }); await settle(); };
  await open('movie-120');
  const asked = [];
  const out = { before: !!b() };
  let on = true;
  p.ctx.MMWatch.search = { canLike: (ref) => on && /^(movie|show|tmdb-movie|tmdb-tv)-/.test(ref), like: (...args) => asked.push(args) };
  p.q('[data-ttl-act="primary"]').focus();
  p.doc.listeners['mm:search-assist'].forEach((fn) => fn({}));
  out.acts = acts();
  out.focus = p.doc.activeElement.getAttribute('data-ttl-act');
  // Renamed since it opened: the title it was opened as is not the one asked about.
  named = 'Glass Harbour: Restored';
  p.doc.dispatchEvent({ type: 'mm:watch-marked', detail: { ref: 'movie-120', refs: ['movie-120'] } });
  await settle();
  click(p.doc, b());
  await open('rec-3');
  if (b()) click(p.doc, b());
  await open('tmdb-movie-77');
  click(p.doc, b());
  out.asked = asked.slice();
  // A pick with nothing to download, where Radarr is not set up, is still known by its TMDB id.
  await open('rec-4');
  if (b()) click(p.doc, b());
  out.undownloadable = asked.slice(out.asked.length).map((a) => a[0]);
  on = false;
  p.doc.listeners['mm:search-assist'].forEach((fn) => fn({}));
  out.off = !!b();
  return out;
};

// What holds the thumbs' place while a title loads, of the library and not, for an admin and not.
scenarios.thumbsWait = async () => {
  const look = (admin, ref) => {
    const p = load({ admin, thumbs: true, routes: {} });
    p.run();
    p.ctx.MMWatch.detail.open(ref, {});
    return { columns: p.ttl().classList.contains('ttl--admin'), buttons: p.q('.ttl__actions').children.length };
  };
  return { admin: look(true, 'movie-120'), viewer: look(false, 'movie-120'), tmdb: look(true, 'tmdb-movie-77') };
};

// A title's page asks for its rating each time it loads, so one changed in another tab is the one shown.
scenarios.ratedElsewhere = async () => {
  let level = 1;
  const p = load({ thumbs: true, routes: { '/api/watch/title/movie-120': LIB_MOVIE,
    '/api/watch/ratings?refs=movie-120': () => Promise.resolve({ ok: true, ratings: { 'movie-120': { level, rateable: true } } }) } });
  p.run();
  const due = async () => { p.timers.filter((t) => t.fn && t.ms === 0).forEach((t) => { const fn = t.fn; t.fn = null; fn(); }); await settle(); };
  const asked = () => p.gets.filter((g) => /ratings\?refs=/.test(g)).length;
  const open = async () => { p.ctx.MMWatch.detail.open('movie-120', { push: true }); await settle(); await due(); };
  await open();
  const first = [asked(), p.ctx.MM.ratings.get('movie-120')];
  p.key('Escape');
  p.tick();
  level = -2;
  await open();
  return { first, again: [asked(), p.ctx.MM.ratings.get('movie-120')] };
};

// *rateable* unknown: the answer comes after the wait is over.
scenarios.thumbsNone = async () => {
  const none = { ok: true, ratings: { 'movie-120': { level: null, rateable: false } } };
  const asked = [];
  const p = load({ thumbs: true, routes: { '/api/watch/title/movie-120': LIB_MOVIE,
    '/api/watch/ratings?refs=movie-120': () => new Promise((resolve) => asked.push(resolve)) } });
  p.run();
  const due = async (ms) => { p.timers.filter((t) => t.fn && t.ms === ms).forEach((t) => { const fn = t.fn; t.fn = null; fn(); }); await settle(); };
  const open = async () => { p.ctx.MMWatch.detail.open('movie-120', { push: true }); await settle(); };
  await open();
  await due(0);
  const out = { before: !!p.q('.ttl__overview') };
  await due(400);
  out.late = [!!p.q('.ttl__overview'), !!p.q('.ttl__main .rate')];
  asked[0](none);
  await settle();
  out.told = p.q('.ttl__main .rate').hidden;
  p.key('Escape');
  p.tick();
  await open();
  await due(400);
  out.again = [!!p.q('.ttl__overview'), !!p.q('.ttl__main .rate')];
  return out;
};

// On a phone the sheet at its top is pulled down by its handle or its content: far enough, or
// flicked, it closes through the address from where it was let go; else it goes back.
scenarios.pullToClose = async () => {
  const run = async (o) => {
    const p = load({ narrow: !o.wide, routes: { '/api/watch/title/show-300': LIB_SHOW } });
    p.run();
    await openCard(p, 'show-300');
    const root = p.ttl();
    const sheet = p.q('.ttl__sheet');
    root.scrollTop = o.scrolled || 0;
    let kept = null;
    let moved;
    if (o.grab) {
      const grab = p.q('.ttl__grab');
      const send = (type, y, t) => (grab.listeners[type] || []).forEach((fn) => fn({ type, pointerId: 1, button: 0, clientY: 100 + y, timeStamp: t, target: grab, currentTarget: grab }));
      send('pointerdown', 0, 0);
      (o.path || []).forEach((m) => send('pointermove', m[0], m[1]));
      send('pointermove', o.grab[0], o.grab[1]);
      moved = sheet.style.transform;
      send('pointerup', o.grab[0], o.grab[1] + (o.rest || 0));
    } else {
      const at = p.q('.ttl__head');
      const touch = (type, y) => {
        const e = { type, target: at, touches: type === 'touchend' ? [] : [{ clientX: 50, clientY: y }], timeStamp: y,
          defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
        (root.listeners[type] || []).forEach((fn) => fn(e));
        return e.defaultPrevented;
      };
      touch('touchstart', 100);
      kept = [140, 260, 400].map((y) => touch('touchmove', y));
      moved = sheet.style.transform;
      touch('touchend', 400);
    }
    const left = sheet.style.transform;
    const pace = sheet.style['--pull-ms'] || '';
    const ease = sheet.style['--pull-ease'] || '';
    await settle();
    const out = { kept, moved, left, pace, ease, open: p.loc.hash !== '', leaving: root.classList.contains('is-leaving') };
    p.tick();
    out.after = sheet.style.transform;
    return out;
  };
  return {
    content: await run({}),
    scrolled: await run({ scrolled: 40 }),
    short: await run({ grab: [60, 600] }),
    flick: await run({ grab: [60, 50] }),
    far: await run({ grab: [300, 900] }),
    slowThenFlick: await run({ path: [[10, 400], [20, 800], [30, 1200], [40, 1260]], grab: [90, 1300] }),
    stopped: await run({ path: [[10, 400], [20, 800], [30, 1200], [40, 1260]], grab: [90, 1300], rest: 300 }),
    wide: await run({ grab: [300, 900], wide: true }),
    grabScrolled: await run({ grab: [300, 900], scrolled: 40 }),
  };
};

// Back with the Delete question open over a title takes the question away and leaves the title
// and its entry; the next Back closes the title.
scenarios.backOnConfirm = async () => {
  const p = load({ admin: true, routes: { '/api/watch/title/show-300': LIB_SHOW } });
  p.run();
  p.ctx.performance = { now: () => 0 };
  p.ctx.getComputedStyle = () => ({ getPropertyValue: () => '', display: 'block', transitionDuration: '0s', transitionDelay: '0s' });
  vm.runInContext(fs.readFileSync(path.join(JS, 'ui-feedback.js'), 'utf8'), p.ctx);
  await openCard(p, 'show-300');
  let answer = null;
  p.ctx.UIFeedback.confirm({ title: 'Delete Brightwater?' }).then((yes) => { answer = yes; });
  p.ctx.history.back();
  await settle();
  const first = { answer, asking: !!p.doc.querySelector('.ui-confirm-overlay:not(.is-leaving)'), hash: p.loc.hash,
    open: !p.ttl().hidden && !p.ttl().classList.contains('is-leaving') };
  p.ctx.history.back();
  await settle();
  return { first, second: { hash: p.loc.hash, leaving: p.ttl().classList.contains('is-leaving') } };
};

// Opened from elsewhere on the page (a preview's Details, a search result) with what its opener knows.
scenarios.openWithWhatIsKnown = async () => {
  const p = load({ routes: {
    '/api/watch/title/tmdb-movie-77': MOVIE_DL,
    '/api/watch/title/show-300': LIB_SHOW,
    '/api/watch/title/show-300/season/1': { ok: true, key: '301', watched: false, episodes: [] },
  } });
  p.run();
  p.ctx.MMWatch.detail.open('tmdb-movie-77', { why: 'A slow mystery at sea.' });
  await settle();
  const why = p.text('.ttl__reason');
  p.ctx.MMWatch.detail.close();
  p.tick();
  p.ctx.MMWatch.detail.open('show-300', { season: 1, atEpisodes: true });
  await settle();
  p.tick();
  await settle();
  return { why, season: p.gets.includes('/api/watch/title/show-300/season/1'), toEpisodes: !!p.ttl().scrolledTo };
};

// Sixty titles opened one from another: the oldest are let go, the latest still come back as left.
scenarios.keptAreCapped = async () => {
  const routes = {};
  for (let n = 1; n <= 60; n += 1) routes['/api/watch/title/movie-' + n] = Object.assign({}, LIB_MOVIE, { ref: 'movie-' + n, library_ref: 'movie-' + n, title: 'Film ' + n });
  const p = load({ routes });
  p.run();
  for (let n = 1; n <= 60; n += 1) {
    p.ctx.MMWatch.detail.open('movie-' + n);
    await settle();
  }
  const waits = (n) => { p.ctx.location.pathname = '/'; p.ctx.location.hash = '#title=movie-' + n; return p.ctx.MMWatch.detail.waiting(); };
  return { first: waits(1), ninth: waits(9), tenth: waits(10), fiftyNinth: waits(59) };
};

// A title opened over one still loading: what that one asked for is called off.
scenarios.openCallsOffTheLast = async () => {
  let signal = null;
  const p = load({ routes: {
    '/api/watch/title/tmdb-movie-77': (o) => { signal = o && o.signal; return new Promise(() => {}); },
    '/api/watch/title/show-300': LIB_SHOW,
  } });
  p.run();
  await openCard(p, 'tmdb-movie-77');
  p.ctx.MMWatch.detail.open('show-300');
  await settle();
  return { asked: !!signal, aborted: !!(signal && signal.aborted) };
};

// A title left during its trailer for another, and Back: it comes back without the trailer.
scenarios.backToATrailerLeft = async () => {
  const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL, '/api/watch/title/show-300': LIB_SHOW } });
  p.run();
  await openCard(p, 'tmdb-movie-77');
  click(p.doc, p.q('[data-ttl-act="trailer"]'));
  const playing = p.ttl().classList.contains('is-trailer');
  p.ctx.MMWatch.detail.open('show-300');
  await settle();
  p.ctx.history.back();
  await settle();
  return { playing, title: p.text('#ttl-title'), trailer: p.ttl().classList.contains('is-trailer'), frame: !!p.q('.ttl__player iframe'), hash: p.loc.hash };
};

// One title opened from another in the open sheet, then Back: each time the one left stays under
// the new one as it fades in, then goes; closing takes it at once.
scenarios.crossFadeBetweenTitles = async () => {
  const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL, '/api/watch/title/show-300': LIB_SHOW } });
  const fades = [];
  Node.prototype.animate = function (frames, o) {
    const a = { node: this, frames, duration: o && o.duration, onfinish: null, cancel() {} };
    fades.push(a);
    return a;
  };
  try {
    p.run();
    await openCard(p, 'tmdb-movie-77');
    p.ttl().scrollTop = 420;
    fades.length = 0;
    const look = () => {
      const g = p.doc.querySelector('.ttl--ghost');
      return g && { title: g.querySelector('.ttl__title').textContent, scroll: g.scrollTop, before: g.nextSibling === p.ttl(),
        hidden: g.getAttribute('aria-hidden'), inert: g.inert, ids: g.querySelectorAll('[id]').length + (g.id ? 1 : 0),
        sheetFades: fades.some((a) => a.node === p.q('.ttl__sheet') && a.frames[0].opacity === 0) };
    };
    const finish = () => fades.filter((a) => a.onfinish).forEach((a) => a.onfinish());
    p.ctx.MMWatch.detail.open('show-300');
    const forward = look();
    await settle();
    finish();
    const afterForward = !!p.doc.querySelector('.ttl--ghost');
    p.ctx.history.back();
    const back = look();
    p.ctx.MMWatch.detail.close();
    return { forward, afterForward, back, afterClose: !!p.doc.querySelector('.ttl--ghost') };
  } finally {
    delete Node.prototype.animate;
  }
};

// Titles opened one over another mid-fade, then closed mid-fade: each fade-in of the sheet is
// called off as the one after it starts or the sheet closes, and the copy left under the next
// title shows neither the trailer nor the admin's look of the one it is a copy of.
scenarios.crossFadeCalledOff = async () => {
  const p = load({ admin: true, routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL, '/api/watch/title/show-300': LIB_SHOW, '/api/watch/title/movie-120': LIB_MOVIE } });
  const anims = [];
  Node.prototype.animate = function (frames, o) {
    const a = { node: this, frames, duration: o && o.duration, onfinish: null, cancelled: false, cancel() { this.cancelled = true; } };
    anims.push(a);
    return a;
  };
  try {
    p.run();
    await openCard(p, 'tmdb-movie-77');
    click(p.doc, p.q('[data-ttl-act="trailer"]'));
    p.ttl().classList.add('ttl--admin');
    const sheetFades = () => anims.filter((a) => a.node === p.q('.ttl__sheet') && a.frames[0].opacity === 0);
    p.ctx.MMWatch.detail.open('show-300');
    const g = p.doc.querySelector('.ttl--ghost');
    const copy = { trailer: g.classList.contains('is-trailer'), admin: g.classList.contains('ttl--admin') };
    await settle();
    const first = sheetFades()[0];
    p.ctx.MMWatch.detail.open('movie-120');
    await settle();
    const second = sheetFades()[1];
    p.ctx.MMWatch.detail.close();
    return { copy, firstOff: first.cancelled, secondOff: second.cancelled };
  } finally {
    delete Node.prototype.animate;
  }
};

/* A page where the sheet can grow out of a card: each card's poster has its own box, the sheet
   sits at 150,40, 980 wide and 1500 tall, and animations are recorded, as is what they are at. */
function growing(opts = {}) {
  const p = load({ routes: { '/api/watch/title/tmdb-movie-77': MOVIE_DL, '/api/watch/title/show-300': LIB_SHOW }, ...opts });
  const anims = [];
  const boxes = { 'tmdb-movie-77': { left: 100, top: 500, width: 120, height: 180 }, 'show-300': { left: 260, top: 500, width: 120, height: 180 } };
  p.anims = anims;
  p.boxes = boxes;
  p.ctx.CSS = { supports: () => true };
  const pictureOf = (n) => n.classList.contains('watch-card__poster') || n.classList.contains('watch-lead__pic');
  p.ctx.getComputedStyle = (n) => ({ getPropertyValue: () => '', display: 'block', borderTopLeftRadius: pictureOf(n) ? '8px' : '12px',
    transform: 'matrix(0.5, 0, 0, 0.5, 10, 20)', clipPath: 'inset(1px 2px 3px 4px)', opacity: '0.6' });
  Node.prototype.animate = function (frames, o) {
    const a = { node: this, frames, o, onfinish: null, cancelled: false, cancel() { this.cancelled = true; } };
    anims.push(a);
    return a;
  };
  Node.prototype.getBoundingClientRect = function () {
    const link = this.parentNode && this.parentNode.getAttribute && this.parentNode.getAttribute('data-title-ref');
    const b = pictureOf(this) && boxes[link];
    if (b) return { ...b, right: b.left + b.width, bottom: b.top + b.height };
    const s = p.sheet;
    if (this.classList.contains('ttl__sheet')) return { ...s, right: s.left + s.width, bottom: s.top + s.height };
    return { top: 0, bottom: 20, left: 0, right: 20, width: 20, height: 20 };
  };
  p.sheet = { left: 150, top: 40, width: 980, height: 1500 };
  // What is under a point, topmost first: the overlay, then what a scenario puts there.
  p.under = [];
  p.doc.elementsFromPoint = () => [p.ttl()].concat(p.under);
  p.moves = () => anims.filter((a) => a.node === p.q('.ttl__sheet') && a.frames.some((f) => f.transform !== undefined));
  p.end = () => { delete Node.prototype.animate; delete Node.prototype.getBoundingClientRect; };
  p.run();
  return p;
}

// Opened from a card in sight: the sheet grows out of the card's poster, and closed it shrinks back into it.
scenarios.growsFromItsCard = async () => {
  const p = growing();
  try {
    await openCard(p, 'tmdb-movie-77');
    const grow = p.moves()[0];
    const growing = { growing: p.ttl().classList.contains('is-growing'), first: grow.frames[0], last: grow.frames[grow.frames.length - 1].transform,
      duration: grow.o.duration, focus: p.doc.activeElement === p.q('#ttl-title') };
    grow.onfinish();
    const grown = { growing: p.ttl().classList.contains('is-growing'), cancelled: grow.cancelled };
    p.ctx.history.back();
    await settle();
    const shrink = p.moves()[1];
    const card = p.doc.querySelector('[data-title-ref="tmdb-movie-77"]');
    const closing = { shrinking: p.ttl().classList.contains('is-shrinking'), last: shrink.frames[shrink.frames.length - 1], fill: shrink.o.fill,
      duration: shrink.o.duration, focus: p.doc.activeElement === card, hidden: p.ttl().hidden };
    shrink.onfinish();
    return { growing, grown, closing, shut: p.ttl().hidden };
  } finally {
    p.end();
  }
};

// Where nothing can grow: reduced motion, a title opened with no card, a card gone from sight by the time
// it closes. Each fades as before, with no sheet moved by script.
scenarios.growFallsBack = async () => {
  const out = {};
  let p = growing({ still: true });
  try {
    await openCard(p, 'tmdb-movie-77');
    p.ctx.history.back();
    await settle();
    out.still = { moved: p.moves().length, leaving: p.ttl().classList.contains('is-leaving') };
  } finally { p.end(); }
  p = growing();
  try {
    p.ctx.MMWatch.detail.open('tmdb-movie-77');
    await settle();
    out.noCard = { moved: p.moves().length, entering: p.ttl().classList.contains('is-entering') };
  } finally { p.end(); }
  p = growing();
  try {
    await openCard(p, 'tmdb-movie-77');
    p.moves()[0].onfinish();
    p.boxes['tmdb-movie-77'].top = 2000;
    p.ctx.history.back();
    await settle();
    out.offScreen = { moved: p.moves().length, leaving: p.ttl().classList.contains('is-leaving'), shrinking: p.ttl().classList.contains('is-shrinking') };
  } finally { p.end(); }
  return out;
};

// A second card pressed while the first title grows opens the second, grown from its own card; Back
// while a title grows turns it round from where it has got to.
scenarios.growInterrupted = async () => {
  let p = growing();
  const out = {};
  try {
    await openCard(p, 'tmdb-movie-77');
    const first = p.moves()[0];
    await openCard(p, 'show-300');
    const second = p.moves()[1];
    // The first, as it had got to, fades out under the second.
    const ghost = p.doc.querySelector('.ttl--ghost');
    const copy = ghost && ghost.querySelector('.ttl__sheet');
    const away = ghost && p.anims.find((a) => a.node === ghost);
    out.swapped = { title: p.text('#ttl-title'), firstOff: first.cancelled,
      ghost: ghost && { transform: copy.style.transform, clip: copy.style.clipPath, to: away && away.frames[away.frames.length - 1].opacity, ms: away && away.o.duration },
      from: second && second.frames[0].transform, growing: p.ttl().classList.contains('is-growing') };
    if (away) away.onfinish();
    out.swapped.gone = !p.doc.querySelector('.ttl--ghost');
  } finally { p.end(); }
  p = growing();
  try {
    await openCard(p, 'tmdb-movie-77');
    const grow = p.moves()[0];
    p.ctx.history.back();
    await settle();
    const back = p.moves()[1];
    out.back = { growOff: grow.cancelled, from: back && back.frames[0], fades: p.anims.filter((a) => a.frames[0].opacity !== undefined).pop().frames[0].opacity,
      shrinking: p.ttl().classList.contains('is-shrinking'), growing: p.ttl().classList.contains('is-growing') };
  } finally { p.end(); }
  return out;
};

/* A click at *x*,*y* on *target* as a browser runs it: the listeners that capture from the document down,
   then those that bubble back up, until one stops it. */
function press(p, target, x = 300, y = 590, over = {}) {
  const e = { type: 'click', target, button: 0, detail: 1, clientX: x, clientY: y, defaultPrevented: false, stopped: false,
    preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; }, ...over };
  const up = [];
  for (let a = target; a && a !== p.doc; a = a.parentNode) up.push(a);
  const run = (listeners, capture) => {
    (listeners.click || []).filter((fn) => capturing.has(fn) === capture).forEach((fn) => { if (!e.stopped) fn(e); });
  };
  [p.doc].concat(up.slice().reverse()).forEach((n) => run(n.listeners, true));
  up.concat(p.doc).forEach((n) => run(n.listeners, false));
  return e;
}

// While a title grows or shrinks, a press on a card in sight opens that card's title, grown from it; any other
// press, on the moving page or beside it, does nothing; once it has settled, its own buttons answer.
scenarios.pressWhileGrowing = async () => {
  const out = {};
  let p = growing();
  try {
    await openCard(p, 'tmdb-movie-77');
    p.under = [p.doc.querySelector('[data-title-ref="show-300"] .watch-card__poster')];
    const e = press(p, p.ttl());
    await settle();
    const regrow = p.moves()[1];
    out.card = { title: p.text('#ttl-title'), at: p.loc.hash, prevented: e.defaultPrevented, from: regrow && regrow.frames[0].transform };
  } finally { p.end(); }
  p = growing();
  try {
    await openCard(p, 'tmdb-movie-77');
    p.under = [p.doc.querySelector('.card-tool')];
    const keepMenu = p.doc.getElementById('watch-keep-menu');
    press(p, p.ttl());
    press(p, p.q('[data-ttl-close]'));
    press(p, p.q('.ttl__close'));
    await settle();
    out.elsewhere = { title: p.text('#ttl-title'), open: !p.ttl().hidden && !p.ttl().classList.contains('is-leaving'), at: p.loc.hash, menu: !keepMenu.hidden };
    p.moves()[0].onfinish();
    press(p, p.q('.ttl__close'));
    await settle();
    out.settled = { leaving: p.ttl().classList.contains('is-leaving') };
  } finally { p.end(); }
  p = growing();
  try {
    await openCard(p, 'tmdb-movie-77');
    p.moves()[0].onfinish();
    p.ctx.history.back();
    await settle();
    p.under = [p.doc.querySelector('[data-title-ref="show-300"] .watch-card__poster')];
    press(p, p.ttl());
    await settle();
    const regrow = p.moves()[2];
    out.shrinking = { title: p.text('#ttl-title'), hidden: p.ttl().hidden, from: regrow && regrow.frames[0].transform };
  } finally { p.end(); }
  return out;
};

// The sheet's glass is whole early in the grow and its words come only once it is, so they never lie over the
// page's own; going back, its words go first and the glass last.
scenarios.growWordsAfterGlass = async () => {
  const p = growing();
  try {
    await openCard(p, 'tmdb-movie-77');
    const sheet = p.q('.ttl__sheet');
    const parts = ['.ttl__bar', '.ttl__head', '.ttl__body'].map((s) => p.q(s));
    const fades = (from) => p.anims.slice(from).filter((a) => a.frames[0].opacity !== undefined);
    // When each is whole, or gone: the end of its last change.
    const at = (a) => {
      const f = a.frames;
      const last = f.findIndex((x, i) => i > 0 && f.slice(i).every((y) => y.opacity === f[f.length - 1].opacity));
      return (a.o.delay || 0) + a.o.duration * (f[last].offset ?? (last === f.length - 1 ? 1 : 0));
    };
    const glass = fades(0).find((a) => a.node === sheet);
    const words = fades(0).filter((a) => parts.includes(a.node));
    const grow = { glassWhole: at(glass), words: words.length, wordsHidden: words.map((a) => a.frames[0].opacity),
      wordsStart: Math.min(...words.map((a) => (a.o.delay || 0))) };
    if (glass.onfinish) glass.onfinish();
    grow.solid = p.ttl().classList.contains('is-solid');
    p.moves()[0].onfinish();
    const before = p.anims.length;
    p.ctx.history.back();
    await settle();
    const gone = fades(before).filter((a) => parts.includes(a.node));
    const fade = fades(before).find((a) => a.node === sheet);
    const held = fade.frames.filter((f) => Number(f.opacity) > 0).pop();
    return { grow, shrink: { words: gone.length, wordsGone: Math.max(...gone.map(at)), glassFrom: (held.offset ?? 0) * fade.o.duration } };
  } finally { p.end(); }
};

// The sheet's cut is set by the screen, not by the sheet as tall as it was at the start: a short sheet still
// loading grows to its full cut, and one scrolled deep shrinks from what is on the screen alone.
scenarios.growCutByTheScreen = async () => {
  const out = {};
  let p = growing();
  try {
    p.sheet.height = 300;
    await openCard(p, 'tmdb-movie-77');
    const grow = p.moves()[0];
    out.grown = grow.frames[grow.frames.length - 1].clipPath;
  } finally { p.end(); }
  p = growing();
  try {
    await openCard(p, 'tmdb-movie-77');
    p.moves()[0].onfinish();
    p.sheet.top = -181;
    p.ctx.history.back();
    await settle();
    const shrink = p.moves()[1];
    out.shrink = shrink.frames[0];
  } finally { p.end(); }
  return out;
};

// A title that steps aside for another page goes as it always did: it never shrinks into its card.
scenarios.growAsideStepsBack = async () => {
  const p = growing();
  try {
    await openCard(p, 'tmdb-movie-77');
    p.moves()[0].onfinish();
    p.ctx.MMWatch.explore.openPerson({ person_id: 9002 });
    await settle();
    return { moved: p.moves().length, aside: p.ttl().classList.contains('is-aside'), shrinking: p.ttl().classList.contains('is-shrinking') };
  } finally { p.end(); }
};

// A title opened from inside another, with no card of its own, fades as it closes: it does not shrink into the
// card the first came from, though the focus goes back to that card.
scenarios.growNotIntoAnothersCard = async () => {
  const p = growing();
  try {
    await openCard(p, 'tmdb-movie-77');
    p.moves()[0].onfinish();
    p.ctx.MMWatch.detail.open('show-300');
    await settle();
    click(p.doc, p.q('.ttl__close'));
    await settle();
    return { moved: p.moves().length, leaving: p.ttl().classList.contains('is-leaving'), shrinking: p.ttl().classList.contains('is-shrinking'),
      focus: p.doc.activeElement === p.doc.querySelector('[data-title-ref="tmdb-movie-77"]') };
  } finally { p.end(); }
};

// A title slow to come grows with its card's poster in the hero, which stays till a picture of its own is in.
scenarios.growWithTheCardsPoster = async () => {
  let answer;
  const p = growing({ routes: { '/api/watch/title/tmdb-movie-77': () => new Promise((r) => { answer = r; }) } });
  try {
    const img = build(p.doc, ['img', { src: '/api/poster/77?w=300' }]);
    Object.assign(img, { complete: true, naturalWidth: 300 });
    p.doc.querySelector('[data-title-ref="tmdb-movie-77"] .watch-card__poster').appendChild(img);
    await openCard(p, 'tmdb-movie-77');
    const growing = hero(p);
    answer(JSON.parse(JSON.stringify(MOVIE_DL)));
    await settle();
    return { growing, skel: p.q('[data-ttl-part="hero-skel"]').hidden, come: hero(p) };
  } finally { p.end(); }
};

// The card's poster loading late, once the title's own picture is asked for, does not settle the hero:
// the title's buttons wait for its own picture still.
scenarios.growStandInLoadsLate = async () => {
  let answer;
  const p = growing({ pictures: 'pending', routes: { '/api/watch/title/tmdb-movie-77': () => new Promise((r) => { answer = r; }) } });
  try {
    const img = build(p.doc, ['img', { src: '/api/poster/77?w=300' }]);
    Object.assign(img, { complete: true, naturalWidth: 300 });
    p.doc.querySelector('[data-title-ref="tmdb-movie-77"] .watch-card__poster').appendChild(img);
    await openCard(p, 'tmdb-movie-77');
    const fill = p.q('[data-ttl-part="fill"]');
    const poster = p.q('[data-ttl-part="poster"]');
    answer(JSON.parse(JSON.stringify(MOVIE_DL)));
    await settle();
    [fill, poster].forEach((img) => img.onload && img.onload());
    await settle();
    const waiting = primary(p);
    settlePicture(p.q('[data-ttl-part="art"]'), 'wide');
    await settle();
    return { waiting, come: primary(p) && primary(p).text };
  } finally { p.end(); }
};

/* The page of growing() with Meridian's card swapped for one at the lead's foot that plays. */
function atTheFoot(opts) {
  const p = growing({ lead: true, ...opts });
  p.doc.querySelector('[data-title-ref="tmdb-movie-77"]').closest('.watch-card').remove();
  p.foot = p.doc.querySelector('.watch-rows').appendChild(build(p.doc, ['article', { class: 'watch-card watch-lead__th' },
    ['a', { class: 'watch-lead__go', href: '/watch/play/1', 'data-play': '/watch/play/1', 'data-title-ref': 'tmdb-movie-77' },
      ['span', { class: 'watch-lead__pic' }, ['img', { src: '/api/poster/77?kind=art&w=640' }]]]])).querySelector('a');
  Object.assign(p.foot.querySelector('img'), { complete: true, naturalWidth: 640 });
  return p;
}

// Opened by a finger from a card at the lead's foot: it grows out of that card's picture, which stands where
// the title's wide one comes, and closed it shrinks back into it.
scenarios.growsFromTheFoot = async () => {
  let answer;
  const p = atTheFoot({ pictures: 'pending', routes: { '/api/watch/title/tmdb-movie-77': () => new Promise((r) => { answer = r; }) } });
  try {
    click(p.doc, p.foot, { pointerType: 'touch', detail: 1 });
    await settle();
    const grow = p.moves()[0];
    const growing = grow && grow.frames[0].transform;
    const standing = hero(p);
    answer(JSON.parse(JSON.stringify({ ...MOVIE_DL, backdrop_url: '/img/wide.jpg' })));
    await settle();
    const coming = hero(p);
    grow.onfinish();
    p.ctx.history.back();
    await settle();
    const shrink = p.moves()[1];
    return { growing, standing, coming, shrinking: shrink && shrink.frames[shrink.frames.length - 1].transform };
  } finally { p.end(); }
};

// While a title is still on the move, a press on a card that plays does what it does at rest.
scenarios.footPressedWhileGrowing = async () => {
  const out = {};
  Node.prototype.click = function () { click(this.ownerDocument, this, { detail: 0 }); };
  try {
    for (const pointerType of ['mouse', 'touch']) {
      const p = atTheFoot();
      try {
        await openCard(p, 'show-300');
        const followed = [];
        p.doc.addEventListener('click', (e) => { if (e.target === p.foot && !e.defaultPrevented) followed.push(e.target.getAttribute('href').split('?')[0]); });
        p.under = [p.foot.querySelector('.watch-lead__pic')];
        p.doc.listeners.pointerdown.forEach((fn) => fn({ pointerType, target: p.ttl() }));
        press(p, p.ttl(), 300, 590, { pointerType });
        await settle();
        out[pointerType] = { followed, title: p.text('#ttl-title') };
      } finally { p.end(); }
    }
  } finally { delete Node.prototype.click; }
  return out;
};

// A click that asks for a new tab or window asks for it of a moving page too.
scenarios.modifiedPressWhileGrowing = async () => {
  const out = {};
  for (const key of ['metaKey', 'ctrlKey', 'shiftKey']) {
    const p = atTheFoot();
    try {
      await openCard(p, 'show-300');
      const opened = [];
      let followed = 0;
      p.ctx.open = (...args) => opened.push(args);
      p.foot.click = () => { followed += 1; };
      p.under = [p.foot.querySelector('.watch-lead__pic')];
      press(p, p.ttl(), 300, 590, { [key]: true, pointerType: 'mouse', detail: 1 });
      await settle();
      out[key] = { opened, followed, title: p.text('#ttl-title') };
    } finally { p.end(); }
  }
  return out;
};

// A search suggestion row, a strip of words, is no card to grow out of: its title fades in and out as before.
scenarios.growNotFromARow = async () => {
  const p = growing();
  try {
    const row = build(p.doc, ['button', { class: 'watch-suggestion', 'data-title-ref': 'show-300' }, ['span', { class: 'watch-suggestion__text' }, 'Brightwater']]);
    p.doc.querySelector('.watch-rows').appendChild(row);
    click(p.doc, row);
    await settle();
    return { moved: p.moves().length, entering: p.ttl().classList.contains('is-entering') };
  } finally { p.end(); }
};

scenarios[process.argv[2]]().then((out) => {
  process.stdout.write(JSON.stringify(out));
}).catch((err) => {
  process.stderr.write(String(err && err.stack || err));
  process.exit(1);
});
