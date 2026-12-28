// Runs static/js/watch/search.js against the fake DOM and prints the outcome of one scenario as JSON.
// Usage: node watch_search_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/watch');
// The rule of downloading.js the page shares, which a stand-in for its feed keeps.
const realDownloading = (() => {
  const c = { document: { getElementById: () => null, addEventListener() {} }, window: {} };
  vm.runInNewContext(fs.readFileSync(path.join(JS, '../core/dom.js'), 'utf8'), c);
  vm.runInNewContext(fs.readFileSync(path.join(JS, '../downloading.js'), 'utf8'), c);
  return c.window.MM.downloading;
})();
const { importing, label } = realDownloading;
const { Node, makeDocument, build, click, settle } = require('./fake_dom');

const LIB = { ref: 'movie-1', title: 'Orchard Keepers', href: '/watch/movie/1', subtitle: 'Movie', keep_id: '7', leaving_days: 3 }; // what an older server sent, which no card shows
const TM = { ref: 'tmdb-movie-9', kind: 'movie', title: 'Orchard Road', year: 2020, href: null, download_state: 'queued' };
// Put first of what the library found, it is the best match, so that the others stay cards.
const TOP = { ref: 'movie-100', title: 'Zeta Front', href: '/watch/movie/100', subtitle: 'Movie' };
const TM_TOO = { ...TM, ref: 'tmdb-movie-8', title: 'Orchard Way' };

const GENRES = [
  { id: 'action', name: 'Action', aliases: ['martial arts'], types: ['movie', 'tv'], poster_urls: ['/api/watch/img/tmdb/a.jpg'] },
  { id: 'science-fiction', name: 'Science Fiction', aliases: ['sci-fi', 'scifi'], types: ['movie', 'tv'], poster_urls: [] },
  { id: 'horror', name: 'Horror', aliases: ['scary'], types: ['movie'], poster_urls: [] },
  { id: 'news', name: 'News', aliases: [], types: ['tv'], poster_urls: [] },
];
const DECADES = ['2020s', '2010s', '1990s'];

Node.prototype.scrollIntoView = function () {};
Node.prototype.getAnimations = function () { return []; };
Node.prototype.click = function () { click(this.ownerDocument, this); };

/* A page with the Watch search shell; every request waits until the scenario answers it. The categories are there at once, unless the scenario answers them too (null). */
function load(data, opened = '', at = null, categories = { tmdb_configured: true, genres: GENRES, decades: DECADES }, { still = true, width = 1280, observed = [], every = () => 0, stored = {}, session = {}, assist = null, visualViewport, set = {}, downloading = null, gridWaits = false, assistWaits = false, mutated = [] } = {}) {
  const doc = makeDocument();
  const timers = [];
  const calls = [];
  const events = [];
  const on = {};
  const urls = [];
  const grids = [];
  const gone = []; // where the page was sent
  const tab = { entries: [{ url: at || '/' + (opened ? '?q=' + opened : ''), state: null }], index: 0 };
  const here = () => new URL(tab.entries[tab.index].url, 'http://mm');
  const fire = (type, e) => (on[type] || []).slice().forEach((fn) => fn(e || {}));
  const go = (by) => {
    if (!tab.entries[tab.index + by]) return;
    tab.index += by;
    fire('popstate');
  };
  doc.dispatchEvent = (e) => { events.push({ type: e.type, q: e.detail.q }); (doc.listeners[e.type] || []).forEach((fn) => fn(e)); };
  const ctx = {
    document: doc, performance, console, JSON, Array, Object, String, Math, Promise, Error, Infinity, URLSearchParams, parseFloat,
    setTimeout: (fn, ms) => { if (!ms) { setImmediate(fn); return -1; } timers.push({ fn, ms, on: true }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].on = false; },
    setInterval: (fn) => every(fn),
    clearInterval: () => {},
    AbortController: class { constructor() { this.signal = {}; } abort() { this.aborted = true; } },
    Image: class {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    getComputedStyle: () => ({ getPropertyValue: () => '', display: 'block', opacity: '1' }),
    matchMedia: (q) => {
      const min = /min-width: ([\d.]+)/.exec(q);
      const max = /max-width: ([\d.]+)/.exec(q);
      return {
        get matches() { return min || max ? (!min || ctx.innerWidth >= +min[1]) && (!max || ctx.innerWidth <= +max[1]) : !/coarse/.test(q) && still; },
        addEventListener: (_t, fn) => { (on.width = on.width || []).push(fn); },
      };
    },
    innerWidth: width,
    visualViewport,
    requestAnimationFrame: (fn) => fn(),
    MutationObserver: class { constructor(fn) { mutated.push(fn); } observe(node) { (mutated.nodes = mutated.nodes || []).push(node); } disconnect() {} },
    ResizeObserver: class { constructor(fn) { this.fn = fn; } observe(node) { observed.push(this.fn); (observed.nodes = observed.nodes || []).push(node); } disconnect() {} },
    innerHeight: 800,
    categories,
    scrollY: 0,
    scrollTo: (o) => { ctx.scrollY = o.top; },
    sessionStorage: { getItem: (k) => (k in session ? session[k] : null), setItem: (k, v) => { session[k] = v; }, removeItem: (k) => { delete session[k]; } },
    Date,
    localStorage: { getItem: (k) => (k in stored ? stored[k] : null), setItem: (k, v) => { stored[k] = v; }, removeItem: (k) => { delete stored[k]; } },
    location: {
      get pathname() { return here().pathname; },
      get search() { return here().search; },
      get hash() { return here().hash; },
      replace: (to) => { gone.push(to); },
    },
    history: {
      get state() { return tab.entries[tab.index].state; },
      pushState(state, _t, url) {
        tab.entries = tab.entries.slice(0, tab.index + 1).concat({ url, state });
        tab.index++;
      },
      replaceState(state, _t, url = tab.entries[tab.index].url) { tab.entries[tab.index] = { url, state }; urls.push(url); },
      go: (by) => setImmediate(() => go(by)),
    },
    addEventListener: (t, fn) => { (on[t] = on[t] || []).push(fn); },
    removeEventListener() {},
    MM: {
      api: {
        get: (url) => (url === '/api/watch/explore' && ctx.categories ? Promise.resolve(ctx.categories)
          : url === '/api/users/me/notifications' ? Promise.resolve(ctx.notifications || { mail: 'on' })
          : url === '/api/search/assist' && !assistWaits ? Promise.resolve({ ...assist })
          : new Promise((resolve, reject) => { calls.push({ url, resolve, reject }); })),
        post: (url, body, opts) => new Promise((resolve, reject) => { calls.push({ method: 'POST', url, body, opts, resolve, reject }); }),
        delete: (url, opts) => new Promise((resolve, reject) => { calls.push({ method: 'DELETE', url, opts, resolve, reject }); }),
        put: (url, body) => new Promise((resolve, reject) => { calls.push({ method: 'PUT', url, body, resolve, reject }); }),
        messageOf: (_e, fallback) => fallback,
      },
    },
  };
  ctx.MM.downloading = Object.assign(downloading || {}, { importing, label });
  ctx.window = ctx;
  vm.createContext(ctx);
  doc.body.appendChild(build(doc, ['header', { class: 'nav-glass wbar' },
    ['a', { class: 'brand', id: 'brand', href: '/' }],
    ['div', { class: 'watch-search' },
      ['span', { id: 'watch-search-token', hidden: '' }],
      ['span', { class: 'watch-search__field' }, ['span', { id: 'watch-search-hint', class: 'watch-search__ph' }, 'Search films and shows'],
        ['input', { id: 'watch-search', class: 'watch-search__input', value: opened, role: 'combobox', 'aria-autocomplete': 'list', 'aria-expanded': 'false', 'aria-controls': 'watch-sheet' }]],
      ['button', { id: 'watch-search-ai', class: 'watch-search__ai', type: 'button', tabindex: '-1', 'aria-hidden': 'true' }, ['span', {}, 'Ask AI']],
      ['span', { id: 'watch-search-ai-hint', class: 'sr-only' }, 'AI search: Return asks AI for titles that fit'],
      ['button', { id: 'watch-search-clear', 'aria-label': 'Clear search' }]],
    ['div', { id: 'watch-sheet' }],
    ['span', { id: 'watch-search-status' }],
    ['p', { id: 'watch-search-mode', class: 'sr-only', role: 'status' }],
    ['div', { class: 'nav-end', id: 'end' },
      ['button', { class: 'space-meter', id: 'meter' }],
      ['button', { class: 'dl-chip', id: 'chip' }],
      ['button', { class: 'profile-btn', id: 'profile' }]]]));
  doc.body.appendChild(build(doc, ['div', { id: 'watch-page' },
    ['div', { id: 'watch-veil' }],
    ['div', { id: 'watch-browse' }],
    ['section', { id: 'watch-results' }],
    ['script', { id: 'watch-page-data' }, JSON.stringify(data)]]));
  const $ = (id) => doc.getElementById(id);
  doc.querySelector('.wbar').style.setProperty = (name, value) => { set[name] = value; };
  // The server opens on the results when the address has a search; otherwise the rows are on view.
  $('watch-results').hidden = !opened && !/genre=|person=/.test(at || '');
  $('watch-browse').hidden = !$('watch-results').hidden;
  $('watch-search-token').hidden = true;
  const input = $('watch-search');
  input.value = opened;
  ['focus', 'blur'].forEach((type) => {
    const plain = Node.prototype[type];
    input[type] = (opts) => {
      const was = doc.activeElement === input;
      if (type === 'focus') (input.focusOpts = input.focusOpts || []).push(opts);
      plain.call(input);
      if (was !== (type === 'focus')) (input.listeners[type] || []).forEach((fn) => fn({}));
    };
  });
  input.select = () => {};
  ['../core/dom.js', '../modal-a11y.js', 'core.js', 'address.js', 'keep.js', 'search.js', ...(assist ? ['ask.js', 'tonight.js'] : []), 'explore.js', ...(downloading ? ['../downloads/say.js', '../downloads/list.js', 'downloading.js'] : [])]
    .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  // Stands in for the grid: it keeps what it was given, and asks for its first page as the real one does.
  ctx.MMWatch.grid = {
    list(host, opts) {
      const g = { opts, set: [], stopped: false, busy: 0, titles: [], tail: doc.createElement('div') };
      const cards = host.appendChild(doc.createElement('div'));
      const add = (got) => {
        g.titles = got.cards.map((c) => c.textContent);
        g.next = got.next;
        g.tail.textContent = cards.textContent = '';
        got.cards.forEach((c) => cards.appendChild(c));
      };
      // As the grid's loader does: it shows a failure and its Try again, but one for being asked too much only a placeholder.
      const load = () => opts.fetchPage(1).then(add, (err) => {
        g.failed = err.status || true;
        if (err.status === 429 || g.tail.children.length) return;
        const again = doc.createElement('button');
        again.className = 'grid-fail__retry';
        again.addEventListener('click', load);
        g.tail.appendChild(build(doc, ['div', { class: 'grid-fail' }, ['span', {}, 'Couldn’t load the titles.']])).appendChild(again);
      });
      host.appendChild(g.tail);
      // One that stands below the fold waits to be scrolled to.
      if (!gridWaits) load();
      grids.push(g);
      return {
        tail: g.tail,
        set: (content, how) => {
          g.set.push([content.cards.length, content.next, how.move]);
          if (content.cards.length) { add(content); return; }
          g.tail.textContent = '';
          opts = { ...opts, fetchPage: content.fetchPage };
          load();
        },
        busy: () => { g.busy++; },
        stop: () => { g.stopped = true; },
      };
    },
  };
  ctx.MMWatch.search.init();
  ctx.MMWatch.address.start();
  return {
    mutate: () => mutated.forEach((fn) => fn([])),
    gone, session,
    ctx, doc, input, calls, events, urls, timers, tab, grids, $, fire,
    results: $('watch-results'), browse: $('watch-browse'), status: $('watch-search-status'), sheet: $('watch-sheet'),
    url: () => tab.entries[tab.index].url,
    shown: () => [$('watch-browse'), $('watch-results')].filter((n) => !n.hidden).map((n) => n.id.slice(6)).join(),
    type(value) {
      input.value = value;
      input.listeners.input.forEach((fn) => fn({}));
    },
    // Type and let the debounce fire.
    async search(value) {
      this.type(value);
      this.wait();
      await settle();
    },
    // What is still waiting for its time.
    wait(most = Infinity) { timers.filter((t) => t.on && t.ms <= most).forEach((t) => { t.on = false; t.fn(); }); },
    async back() { go(-1); await settle(); },
    key(key, more) {
      const e = { key, target: input, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...more };
      input.listeners.keydown.forEach((fn) => fn(e));
      return e.defaultPrevented;
    },
    press: (node) => doc.querySelector('.watch-search').listeners.mousedown.forEach((fn) => fn({ target: node || input, preventDefault() {} })),
    async answer(urlPart, payload) {
      calls.filter((c) => c.url.includes(urlPart) && !c.done).forEach((c) => { c.done = true; c.resolve(payload); });
      await settle();
    },
    titles(sel) { return doc.querySelectorAll(sel).map((c) => c.querySelector('.watch-card__title').textContent); },
    heads: () => doc.querySelectorAll('.results-group__title').map((h) => h.textContent),
    // Without those kept off the screen: skeletons stand with no heading over them.
    shownHeads: () => doc.querySelectorAll('.results-group__head').filter((h) => !h.hidden).map((h) => h.querySelector('.results-group__title').textContent),
    suggested: () => doc.querySelectorAll('.watch-suggestion').map((n) => n.querySelector('.watch-suggestion__text').children.map((c) => c.textContent).join(' | ')),
    line: () => { const n = doc.querySelector('.watch-results__line'); return n && n.textContent; },
  };
}

/* A page whose categories are in. */
// Not one of the two that lead to the library and to Downloads.
const isTry = (n) => n.parentNode.getAttribute('aria-label') !== 'Your library';
async function ready(...args) {
  const p = load(...args);
  await settle();
  return p;
}

const MARA = { person_id: 9001, name: 'Mara Ellison', job: 'Actor', profile_url: '/api/watch/img/tmdb/w185/p.jpg', known_for: ['Salt'] };
const ADMIN = { is_admin: true, view: 'rows', tmdb_configured: true, settings_tmdb_href: '/settings#setg-integrations' };
const VIEWER = { is_admin: false, view: 'rows', tmdb_configured: false, settings_tmdb_href: '/settings#setg-integrations' };
const VIEWER_WITH_TMDB = { ...VIEWER, tmdb_configured: true };

const scenarios = {
  // The library group is on the page before TMDB answers; TMDB then fills its own place.
  async libraryFirst() {
    const p = load(ADMIN);
    await p.search('orchard');
    const out = { debounce: p.timers[0].ms, urls: p.calls.map((c) => c.url) };
    await p.answer('/api/watch/search?', { items: [TOP, LIB] });
    out.afterLibrary = {
      heads: p.heads(),
      libraryRefs: p.doc.querySelectorAll('.watch-card [data-title-ref]').map((c) => c.getAttribute('data-title-ref')),
      skeleton: p.doc.querySelectorAll('.watch-card--skel').length > 0,
      shown: p.results.hidden === false && p.browse.hidden === true,
    };
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    const tm = p.doc.querySelectorAll('.watch-card').filter((c) => c.querySelector('[data-title-ref="tmdb-movie-9"]'))[0];
    out.afterTmdb = {
      heads: p.heads(),
      counts: p.doc.querySelectorAll('.results-group__count').map((c) => c.textContent),
      skeleton: p.doc.querySelectorAll('.watch-card--skel').length > 0,
      href: tm.querySelector('a').href,
      badge: tm.querySelector('.watch-badge--queued') !== null,
      sub: tm.querySelector('.watch-card__sub').textContent,
      status: p.status.textContent,
    };
    return out;
  },

  // Cards that would be read in the same words.
  async twoOfAName() {
    const p = load(ADMIN);
    const film = (ref, more) => ({ ...TM, ref, title: 'Orchard Road', download_state: null, ...more });
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [
      film('tmdb-movie-1', { language: 'en' }),
      film('tmdb-movie-2', { language: 'fr', original_title: 'La Route' }),
      film('tmdb-movie-3', { language: 'en', title: 'Orchard Wall' }),
      film('tmdb-movie-4', { title: 'Orchard Gate' }),
      film('tmdb-movie-5', { title: 'Orchard Gate' }),
    ] });
    const said = (selector) => p.doc.querySelectorAll(selector).map((n) => n.querySelectorAll('.sr-only').map((s) => s.textContent).filter((t) => t.startsWith(', ')).join(''));
    return { cards: said('.watch-card__link') };
  },

  // More titles match than the answer holds; a category named in full adds its own.
  async someOfMany() {
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP, LIB, { ...LIB, ref: 'movie-2', title: 'Orchard Two' }], total: 297, totals: { movie: 297, show: 0 } });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    const count = () => p.doc.querySelector('.results-group__count').textContent;
    const out = { count: count(), status: p.status.textContent };
    await p.search('orchard');
    out.again = count();
    const a = await ready(ADMIN);
    await a.search('action');
    await a.answer('/api/watch/search?', { items: [{ ...LIB, title: 'Action One' }], total: 297, totals: { movie: 297, show: 0 } });
    await a.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    await a.answer('/api/watch/explore?', { items: ['Action Two', 'Held'].map((title, i) => ({ ...TM, ref: 'tmdb-movie-' + i, title, in_library: true, library_ref: 'movie-8' + i })) });
    out.category = a.doc.querySelector('.results-group__count').textContent;
    return out;
  },

  // What critics scored each found title, over its poster before its name; nothing where none is known.
  // A long title on a found poster, from the library and from TMDB: a box for each word.
  async titleWords() {
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP, { ...LIB, title: 'Orchard Supercalifragilistic' }], total: 2 });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [{ ...TM, title: 'Supercalifragilistic Road' }] });
    return p.doc.querySelectorAll('.watch-card__title').map((t) => t.children.map((w) => [w.className, w.textContent]));
  },
  async scores() {
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP, { ...LIB, rt: 91, imdb: '8.1' }, { ...LIB, ref: 'movie-2', title: 'Orchard Two' }], total: 3 });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [{ ...TM, rt: 40, rating: 6.25 }] });
    // What stands under each poster, in order, and what each score says; null where none is known.
    return p.doc.querySelectorAll('.watch-card').map((card) => {
      const scores = card.querySelector('.watch-card__scores');
      if (!scores) return card.classList.contains('has-scores') ? 'marked' : null;
      return [
        Array.from(card.querySelector('.watch-card__link').children).map((n) => n.className).filter((c) => c !== 'sr-only'),
        scores.querySelectorAll('.watch-score').map((s) => s.textContent),
      ];
    });
  },

  // A title Watch cannot open: what an admin can do of it, and how it stands after that.
  async unheld() {
    const card = (more) => ({
      ref: null, key: 'id:900', title: 'Orchard Elsewhere', href: null, subtitle: 'Movie', admin: { id: '900', title: 'Orchard Elsewhere', kept: false, ...more },
    });
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP, LIB, card(), { ...card(), key: 'id:901', title: 'Orchard Other' }], total: 3 });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    const of = (key) => p.doc.querySelectorAll('.watch-card').filter((c) => c.getAttribute('data-key') === key)[0];
    const emit = (detail) => p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { id: '900', showRk: '', ...detail } }));
    const asked = () => p.calls.filter((c) => c.url.startsWith('/api/watch/search?')).length;
    const more = () => of('id:900').querySelector('[data-watch-more]');
    const working = () => [of('id:900').classList.contains('is-working'), more().getAttribute('aria-disabled'), of('id:901').classList.contains('is-working')];
    const link = of('id:900').querySelector('.watch-card__link');
    const out = {
      titles: p.titles('.watch-card'), best: p.doc.querySelector('.results-top__title').textContent,
      href: link.getAttribute('href'), ref: link.getAttribute('data-title-ref'), tabIndex: link.tabIndex,
      more: more().getAttribute('aria-label'), id: JSON.parse(of('id:900').getAttribute('data-admin')).id,
      libraryHasNone: p.doc.querySelector('.watch-card [data-title-ref="movie-1"]').closest('.watch-card').querySelector('[data-watch-more]') === null,
    };
    emit({ phase: 'busy', action: 'keep' });
    out.busy = working();
    emit({ phase: 'failed', action: 'keep' });
    out.failed = [...working(), asked()];
    more().focus();
    emit({ phase: 'done', action: 'keep' });
    out.done = [...working(), asked()];
    await p.answer('/api/watch/search?', { items: [TOP, LIB, card({ kept: true }), { ...card(), key: 'id:901', title: 'Orchard Other' }], total: 3 });
    out.kept = [JSON.parse(of('id:900').getAttribute('data-admin')).kept, p.doc.activeElement === more(), p.heads()];
    emit({ phase: 'done', action: 'delete' });
    await p.answer('/api/watch/search?', { items: [TOP, LIB, { ...card(), key: 'id:901', title: 'Orchard Other' }], total: 2 });
    out.gone = [p.titles('.watch-card'), p.doc.activeElement === of('id:901').querySelector('[data-watch-more]')];
    const before = asked();
    emit({ id: '1', phase: 'done', action: 'keep' });
    out.other = asked() - before;
    return out;
  },

  // Where the focus goes once a title Watch cannot open is read again: after an Undo from its toast, and after it is deleted.
  async unheldFocus() {
    const card = { ref: null, key: 'id:900', title: 'Orchard Elsewhere', href: null, subtitle: 'Movie', admin: { id: '900', title: 'Orchard Elsewhere', kept: false } };
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP, LIB, card], total: 2 });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    const of = (key) => p.doc.querySelectorAll('.watch-card').filter((c) => c.getAttribute('data-key') === key)[0];
    const emit = (action) => p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { id: '900', showRk: '', phase: 'done', action } }));
    const focused = () => { const at = p.doc.activeElement.isConnected && p.doc.activeElement.closest('.watch-card'); return at ? at.querySelector('.watch-card__title').textContent : null; };
    const toast = p.doc.body.appendChild(build(p.doc, ['div', { class: 'ui-toast ui-toast--undo is-leaving' }, ['button', { class: 'ui-toast__action' }, 'Undo']]));
    toast.querySelector('button').focus();
    emit('unkeep');
    await p.answer('/api/watch/search?', { items: [TOP, LIB, card], total: 2 });
    const out = { afterUndo: focused() };
    toast.remove();
    of('id:900').querySelector('[data-watch-more]').focus();
    emit('delete');
    await p.answer('/api/watch/search?', { items: [TOP, LIB], total: 1 });
    out.afterDelete = [p.titles('.watch-card'), focused()];
    return out;
  },

  // The only title a search found is deleted.
  async onlyCardDeleted() {
    const card = { ref: null, key: 'id:900', title: 'Orchard Elsewhere', href: null, subtitle: 'Movie', admin: { id: '900', title: 'Orchard Elsewhere', kept: false } };
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [card], total: 1 });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    const more = p.doc.querySelector('.watch-card [data-watch-more]');
    more.focus();
    p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { id: '900', showRk: '', phase: 'done', action: 'delete' } }));
    await p.answer('/api/watch/search?', { items: [], total: 0 });
    const at = p.doc.activeElement;
    return { cards: p.titles('.watch-card'), focused: at.isConnected ? at.id || at.tagName : 'nowhere' };
  },

  // A reply for an older query never reaches the page.
  async staleReply() {
    const p = load(ADMIN);
    await p.search('ab');
    const first = p.calls.slice();
    await p.search('abc');
    const second = p.calls.filter((c) => !first.includes(c));
    // the newer answers first, the older one limps in after
    second.forEach((c) => { c.done = true; c.resolve(c.url.includes('/tmdb') ? { tmdb_configured: true, items: [] } : { items: [TOP, { ...LIB, title: 'New' }] }); });
    await settle();
    first.forEach((c) => c.resolve({ items: [TOP, { ...LIB, title: 'Old' }], tmdb_configured: true }));
    await settle();
    const out = { afterOlder: p.titles('.watch-card') };

    // Typing down to one letter: the two-letter reply that is still out is dropped.
    const q = load(ADMIN);
    await q.search('ab');
    const slow = q.calls.slice();
    await q.search('a');
    out.shortCalls = q.calls.filter((c) => !slow.includes(c)).map((c) => c.url);
    await q.answer('/api/watch/search?q=a', { items: [TOP, { ...LIB, title: 'Short' }] });
    q.calls.filter((c) => c.url === '/api/watch/search/tmdb?q=a').forEach((c) => c.resolve({ tmdb_configured: true, items: [] }));
    slow.forEach((c) => c.resolve({ items: [TOP, { ...LIB, title: 'Stale' }], tmdb_configured: true }));
    await settle();
    out.afterShort = { titles: q.titles('.watch-card'), heads: q.heads() };
    return out;
  },

  // Only TMDB fails: the library stays, the second group retries on its own.
  async tmdbFailed() {
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP, LIB] });
    p.calls.filter((c) => c.url.includes('/tmdb'))[0].reject(new Error('502'));
    await settle();
    const out = { heads: p.heads(), libraryCards: p.titles('.watch-card'), alert: p.doc.querySelectorAll('[role="alert"]').length };
    const before = p.calls.length;
    click(p.doc, p.doc.querySelector('.watch-results__retry'));
    await settle();
    out.retryUrls = p.calls.slice(before).map((c) => c.url);
    out.retrying = p.doc.querySelectorAll('.watch-card--skel').length > 0;
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    out.after = { heads: p.heads(), titles: p.titles('.watch-card') };
    return out;
  },

  // "Nothing found" only when both groups are empty.
  async nothing() {
    const both = load(ADMIN);
    await both.search('zzqx');
    await both.answer('/api/watch/search?', { items: [] });
    const pending = both.line();
    await both.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    const onlyTmdb = load(ADMIN);
    await onlyTmdb.search('orchard');
    await onlyTmdb.answer('/api/watch/search?', { items: [] });
    await onlyTmdb.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM, TM_TOO] });
    return {
      whileWaiting: pending,
      line: both.line(),
      help: both.doc.querySelector('.watch-results__hint').textContent !== '',
      status: both.status.textContent,
      tmdbOnly: { line: onlyTmdb.line(), heads: onlyTmdb.heads() },
    };
  },

  // Nothing has the words as typed: what they may have meant is asked for after a pause, once.
  async meant() {
    const p = load(ADMIN);
    const guesses = (q) => q.calls.filter((c) => c.url.includes('guess=1')).length;
    await p.search('orchrd');
    await p.answer('/api/watch/search?', { items: [] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    const atOnce = guesses(p);
    p.wait();
    await settle();
    const asked = guesses(p);
    await p.answer('guess=1', { guesses: ['Orchard Road', 'Orchard'] });
    const line = p.doc.querySelector('.watch-results__hint').textContent;
    const offered = p.results.querySelectorAll('.watch-try');
    const names = offered.map((n) => n.textContent);
    const status = p.status.textContent;
    offered[0].listeners.click.forEach((fn) => fn({}));
    await settle();
    const found = load(ADMIN);
    await found.search('orchard');
    await found.answer('/api/watch/search?', { items: [LIB] });
    await found.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    found.wait();
    await settle();
    return { atOnce, asked, line, names, status, typed: p.input.value, whenFound: guesses(found) };
  },

  // TMDB not set up: no request for it, a hint under the library, and the viewer never reads "TMDB".
  async notConfigured() {
    const out = {};
    for (const [name, data] of [['admin', { ...ADMIN, tmdb_configured: false }], ['viewer', VIEWER]]) {
      const p = load(data);
      await p.search('orchard');
      await p.answer('/api/watch/search?', { items: [LIB] });
      const hint = p.doc.querySelector('.results-hint');
      const link = hint.querySelector('a');
      out[name] = { calls: p.calls.length, text: hint.textContent, href: link && link.href };
    }
    // No match either: the same hint stands under the empty state, so nobody wonders why nothing outside was searched.
    for (const [name, data] of [['admin', { ...ADMIN, tmdb_configured: false }], ['viewer', VIEWER]]) {
      const none = load(data);
      await none.search('zzqx');
      await none.answer('/api/watch/search?', { items: [] });
      const hint = none.doc.querySelector('.results-hint');
      const link = hint && hint.querySelector('a');
      out.empty = out.empty || {};
      out.empty[name] = {
        line: none.line(),
        text: hint && hint.textContent, href: link && link.href,
      };
    }
    // The reply may say it too, even when the page thought it was set up.
    const late = load(ADMIN);
    await late.search('orchard');
    await late.answer('/api/watch/search?', { items: [LIB] });
    await late.answer('/api/watch/search/tmdb', { tmdb_configured: false, items: [] });
    out.fromReply = late.doc.querySelector('.results-hint') !== null;
    return out;
  },

  // Cards from either builder put the ref on the link, which can take focus back when the detail closes.
  async cardLink() {
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP, LIB] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    const marked = p.doc.querySelectorAll('.watch-card [data-title-ref]');
    return {
      tags: marked.map((n) => n.tagName),
      refs: marked.map((n) => n.getAttribute('data-title-ref')),
      onArticle: p.doc.querySelectorAll('article').filter((n) => n.hasAttribute('data-title-ref')).length,
    };
  },

  // A retry rebuilds the group that held the button: focus goes to the new group's heading, or to the new Try again.
  async retryFocus() {
    const out = {};
    const active = (p) => p.doc.activeElement.className + '|' + p.doc.activeElement.textContent;
    const tmdb = load(ADMIN);
    await tmdb.search('orchard');
    await tmdb.answer('/api/watch/search?', { items: [TOP, LIB] });
    tmdb.calls.filter((c) => c.url.includes('/tmdb'))[0].reject(new Error('502'));
    await settle();
    const retry = tmdb.doc.querySelector('.watch-results__retry');
    retry.focus();
    const moved = [];
    const plainFocus = Node.prototype.focus;
    Node.prototype.focus = function (o) { moved.push(o); return plainFocus.call(this, o); };
    click(tmdb.doc, retry);
    await settle();
    out.whileLoading = tmdb.doc.activeElement === retry;
    await tmdb.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    out.tmdbOk = active(tmdb);
    out.tmdbOkInGroup = tmdb.doc.querySelectorAll('.results-group__head')[1].contains(tmdb.doc.activeElement);
    out.headingFocusable = tmdb.doc.activeElement.tabIndex;
    Node.prototype.focus = plainFocus;
    out.heldPage = moved.slice(-1)[0];

    const again = load(ADMIN);
    await again.search('orchard');
    await again.answer('/api/watch/search?', { items: [TOP, LIB] });
    again.calls.filter((c) => c.url.includes('/tmdb'))[0].reject(new Error('502'));
    await settle();
    const first = again.doc.querySelector('.watch-results__retry');
    first.focus();
    click(again.doc, first);
    await settle();
    again.calls.filter((c) => c.url.includes('/tmdb')).pop().reject(new Error('502'));
    await settle();
    const second = again.doc.querySelector('.watch-results__retry');
    out.failedAgain = second !== first && again.doc.activeElement === second;

    const lib = load(ADMIN);
    await lib.search('orchard');
    lib.calls.filter((c) => c.url.includes('/tmdb'))[0].resolve({ tmdb_configured: true, items: [TM] });
    lib.calls.filter((c) => !c.url.includes('/tmdb'))[0].reject(new Error('502'));
    await settle();
    const lr = lib.doc.querySelector('.watch-results__retry');
    lr.focus();
    click(lib.doc, lr);
    await settle();
    await lib.answer('/api/watch/search?', { items: [TOP, LIB] });
    out.library = active(lib);
    return out;
  },

  // Both searches failing is one line and one Try again that runs both again.
  async bothFailed() {
    const p = load(ADMIN);
    await p.search('orchard');
    p.calls.forEach((c) => c.reject(new Error('502')));
    await settle();
    const msg = p.doc.querySelector('.results-fail');
    const out = {
      text: msg.textContent, alerts: p.doc.querySelectorAll('[role="alert"]').length,
      groups: p.heads().length, status: p.status.textContent,
      buttons: p.doc.querySelectorAll('button').filter((b) => b.textContent === 'Try again').length,
    };
    const before = p.calls.length;
    const retry = msg.querySelector('button');
    retry.focus();
    click(p.doc, retry);
    await settle();
    out.retryUrls = p.calls.slice(before).map((c) => c.url);
    out.focus = p.doc.activeElement === p.input;
    out.heldPage = p.input.focusOpts.slice(-1)[0];
    return out;
  },

  // No library match and TMDB down: the status and a line above the TMDB error say the library has nothing.
  async libraryEmptyTmdbFailed() {
    const p = load(ADMIN);
    await p.search('zephyrine');
    await p.answer('/api/watch/search?', { items: [] });
    const waiting = p.doc.querySelector('.results-none');
    p.calls.filter((c) => c.url.includes('/tmdb'))[0].reject(new Error('502'));
    await settle();
    const none = p.doc.querySelector('.results-none');
    const body = p.doc.querySelector('.results-body').children.filter((n) => !n.classList.contains('results-ghosts'));
    return {
      waiting: waiting === null,
      status: p.status.textContent,
      line: none && none.textContent,
      above: body[0].contains(none) && body[1].contains(p.doc.querySelector('[role="alert"]')),
      heads: p.heads(),
      alerts: p.doc.querySelectorAll('[role="alert"]').length,
    };
  },

  // The rows fade and shrink behind the results, which are there at once; clearing half-way brings them back.
  async viewFade() {
    const out = {};
    const p = await ready(ADMIN);
    const finish = withMotion(p);
    try {
      const state = () => [p.shown(), p.browse.classList.contains('is-off')];
      p.type('orchard');
      out.during = state();
      p.timers.filter((t) => t.on && t.ms === 150).forEach((t) => { t.on = false; t.fn(); });
      out.after = state();
      p.type('');
      await settle();
      out.leaving = state();
      p.timers.filter((t) => t.on && t.ms === 140).forEach((t) => { t.on = false; t.fn(); });
      out.back = state();
      // Cleared before the rows are gone: nothing hides them later.
      p.type('orchard');
      p.type('');
      p.wait();
      await settle();
      p.wait();
      out.quick = state();
      finish();
      await settle();
      out.left = p.doc.querySelectorAll('.results-page').length;
    } finally {
      delete Node.prototype.animate;
    }
    const still = await ready(ADMIN);
    still.type('orchard');
    out.reduced = [still.shown(), still.browse.classList.contains('is-off')];
    return out;
  },

  // A page closed under a title coming back keeps the rows away until what they wait for is done; without motion they are back at once.
  async rowsWaitToComeBack() {
    const opened = async (motion) => {
      const p = await ready(ADMIN);
      const finish = motion ? withMotion(p) : null;
      const stage = p.ctx.MMWatch.search.stage;
      stage.open(p.doc.createElement('div'), 'Mara Ellison', { icon: p.doc.createElement('span'), name: 'Mara Ellison' }, true);
      let done;
      stage.close(new Promise((ok) => { done = ok; }));
      return { p, finish, done };
    };
    const out = {};
    const moving = await opened(true);
    try {
      await settle();
      out.waiting = [moving.p.shown(), moving.p.browse.classList.contains('is-off')];
      moving.done();
      await settle();
      out.landed = [moving.p.shown(), moving.p.browse.classList.contains('is-off')];
    } finally {
      delete Node.prototype.animate;
    }
    const still = await opened(false);
    out.reduced = still.p.shown();
    return out;
  },

  // Whatever order the queries and replies come in, and however fast, the end is one clean view.
  async settledAfterFade() {
    const page = async () => {
      const p = load(ADMIN);
      await p.search('orchard');
      await p.answer('/api/watch/search?', { items: [TOP, LIB] });
      await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
      return p;
    };
    const view = (p) => ({
      best: (p.doc.querySelector('.results-top__title') || {}).textContent, heads: p.heads(), titles: p.titles('.watch-card'), skeleton: p.doc.querySelectorAll('.watch-card--skel').length, pages: p.doc.querySelectorAll('.results-page').length,
      leaving: p.doc.querySelectorAll('.results-ghosts').reduce((n, g) => n + g.children.length, 0), line: p.line(),
    });
    const out = {};
    const a = await page();
    const finish = withMotion(a);
    try {
      // Nothing matches while the old results are still fading out.
      await a.search('zzqx');
      await a.answer('/api/watch/search?', { items: [] });
      await a.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
      finish();
      await settle();
      out.nothing = view(a);
    } finally {
      delete Node.prototype.animate;
    }
    const b = await page();
    const end = withMotion(b);
    try {
      // The next query lands before the last one's posters are in place.
      await b.search('tallow');
      await b.answer('/api/watch/search?', { items: [TOP, { ...LIB, ref: 'movie-2', title: 'Tallow' }] });
      await b.search('harrow');
      await b.answer('/api/watch/search?', { items: [TOP, { ...LIB, ref: 'movie-3', title: 'Harrow' }] });
      await b.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
      out.midway = b.doc.querySelectorAll('.results-ghosts').some((g) => g.querySelectorAll('[data-title-ref]').length > 0);
      end();
      await settle();
      out.chained = view(b);
    } finally {
      delete Node.prototype.animate;
    }
    return out;
  },

  // Results that leave, or cross the page, as pictures: each keeps its thumb's mask, under an id
  // of its own on the page.
  async ghostMasks() {
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP, LIB] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    const cards = p.doc.querySelectorAll('.watch-card');
    cards.forEach((card, i) => {
      const svg = card.appendChild(p.doc.createElementNS('http://www.w3.org/2000/svg', 'svg'));
      svg.appendChild(p.doc.createElementNS('http://www.w3.org/2000/svg', 'mask')).setAttribute('id', 'th-cut-' + (i + 1));
      svg.appendChild(p.doc.createElementNS('http://www.w3.org/2000/svg', 'g')).setAttribute('mask', 'url(#th-cut-' + (i + 1) + ')');
    });
    // The library's card stays and crosses the page; TMDB's goes.
    const stays = cards.find((c) => c.textContent.includes(LIB.title));
    let measured = 0;
    stays.getBoundingClientRect = () => (measured++ ? { top: 0, bottom: 300, left: 3000, right: 3200, width: 200, height: 300 } : { top: 0, bottom: 300, left: 0, right: 200, width: 200, height: 300 });
    const finish = withMotion(p);
    try {
      await p.search('orchar');
      await p.answer('/api/watch/search?', { items: [TOP, LIB] });
      await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
      const ids = p.doc.querySelectorAll('mask').map((m) => m.getAttribute('id'));
      const out = p.doc.querySelectorAll('.results-ghosts').flatMap((g) => g.children).map((ghost) => {
        const masks = ghost.querySelectorAll('mask').map((m) => m.getAttribute('id'));
        const used = ghost.querySelectorAll('[mask]').map((g) => g.getAttribute('mask'));
        return { masks, used, own: used.every((u) => masks.some((id) => u === 'url(#' + id + ')')) };
      });
      finish();
      return { ghosts: out, unique: new Set(ids).size === ids.length && ids.every(Boolean) };
    } finally {
      delete Node.prototype.animate;
    }
  },

  // A query under two letters asks the library only; two letters ask TMDB too.
  async short() {
    const p = load(ADMIN);
    await p.search('M');
    await p.answer('/api/watch/search?', { items: [TOP] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [{ ...TM, title: 'M' }] });
    return { urls: p.calls.map((c) => c.url), best: p.doc.querySelector('.results-top__title').textContent, titles: p.titles('.watch-card') };
  },

  // Clearing goes back to the rows, keeps focus in the field and takes ?q= off the address.
  async clear() {
    const p = load(ADMIN, '', '/?foo=1#title=movie-2');
    await p.search('orchard');
    const withQ = p.url();
    await p.answer('/api/watch/search?', { items: [LIB] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    click(p.doc, p.$('watch-search-clear'));
    await settle();
    return {
      withQ, url: p.url(), index: p.tab.index, value: p.input.value, focus: p.doc.activeElement === p.input,
      browse: p.browse.hidden === false, results: p.results.hidden, status: p.status.textContent,
      groups: p.heads().length, length: p.tab.entries.length,
    };
  },

  // A search is one entry whatever is typed in it: Back is the rows where they were left, Forward the search again.
  async searchEntry() {
    const p = await ready(ADMIN);
    p.ctx.scrollY = 700;
    p.fire('scroll');
    p.type('o');
    const out = { typed: [p.url(), p.tab.entries.length, p.ctx.scrollY] };
    await p.search('orchard');
    await p.search('orchard road');
    out.more = [p.url(), p.tab.entries.length];
    await p.back();
    out.back = [p.url(), p.input.value, p.shown(), p.ctx.scrollY];
    p.ctx.history.go(1);
    await settle();
    out.forward = [p.url(), p.input.value, p.shown(), p.calls.filter((c) => c.url.includes('search?')).pop().url];
    // A link to a search was typed over nothing.
    const linked = load(ADMIN, 'orchard');
    await linked.search('lantern');
    linked.type('');
    await settle();
    out.linked = [linked.url(), linked.tab.entries.length];
    // Nor was what the browser put back in the field.
    const restored = load(ADMIN);
    restored.input.value = 'orchard';
    restored.ctx.MMWatch.search.init();
    await settle();
    out.restored = [restored.url(), restored.tab.entries.length];
    return out;
  },

  // Emptied and typed in again before the step back was made: what was typed last is searched for, in its own entry.
  async emptiedAndTyped() {
    const p = await ready(ADMIN);
    await p.search('orchard');
    p.type('');
    p.type('lantern');
    p.key('Enter');
    await settle();
    await settle();
    return [p.url(), p.input.value, p.shown(), p.tab.entries.length, p.calls.filter((c) => c.url.includes('search?')).map((c) => c.url.split('=')[1])];
  },

  // The same over a category's page, which takes the field when the step lands.
  async emptiedAndTypedOnCategory() {
    const p = await ready(ADMIN, '', '/?genre=action');
    await p.search('orchard');
    p.type('');
    p.type('lantern');
    await settle();
    await settle();
    return [p.url(), p.input.value, p.shown(), p.$('watch-search-token').hidden];
  },

  // Enter searches at once, and on a phone puts the keyboard away.
  async enter() {
    const out = {};
    for (const [name, coarse] of [['phone', true], ['desk', false]]) {
      const p = load(ADMIN);
      p.ctx.matchMedia = (q) => ({ matches: q.includes('coarse') ? coarse : false });
      p.input.focus();
      p.type('orchard');
      let prevented = false;
      p.input.listeners.keydown.forEach((fn) => fn({ key: 'Enter', preventDefault() { prevented = true; } }));
      await settle();
      out[name] = { urls: p.calls.map((c) => c.url), prevented, focus: p.doc.activeElement === p.input };
    }
    return out;
  },

  // An Enter that ends a composition, or one held down, does not search again.
  async enterNotAsked() {
    const p = load(ADMIN);
    p.type('orchard');
    for (const held of [{ isComposing: true }, { repeat: true }]) {
      p.input.listeners.keydown.forEach((fn) => fn({ key: 'Enter', preventDefault() {}, ...held }));
    }
    await settle();
    return p.calls.length;
  },

  // An evicted title's card in All titles is drawn as any title's: no drained picture, no Evicted
  // mark and no button of its own; on its way back it has the badge any download has.
  async evictedCard() {
    const p = load(VIEWER);
    const card = (extra) => p.ctx.MMWatch.search.card({ key: 'evicted:70', kind: 'movie', title: 'Tallow Hill', subtitle: 'Movie · 2019',
      href: '/movie/tallow-hill-tmdb5', ref: 'tmdb-movie-5', tmdb_ref: 'tmdb-movie-5', poster_url: '/api/poster/70', in_library: false, ...extra });
    const look = (c) => ({
      classes: c.className, sub: c.querySelector('.watch-card__sub').textContent,
      badges: c.querySelectorAll('.watch-badge').map((b) => b.textContent),
      buttons: c.querySelectorAll('button').map((b) => b.className), imgs: c.querySelectorAll('img').length,
    });
    return {
      resting: look(card({ download_state: null, download_pct: null })),
      coming: look(card({ download_state: 'downloading', download_pct: 40 })),
      queued: look(card({ download_state: 'queued', download_pct: null })),
    };
  },

  // A library result carries its mark and its eye; one outside the library neither.
  async marks() {
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP, { ...LIB, watched: true, mark_kind: 'movie', mark_key: '1' }] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    return p.doc.querySelectorAll('.watch-card').map((c) => [c.getAttribute('data-mark'), !!c.querySelector('.watch-badge--watched'),
      c.querySelectorAll('.card-tool--eye').length]);
  },

  // A search in the address opens on the results: the rows never show, and a skeleton holds the place.
  async openedOnResults() {
    const p = load(ADMIN, 'orchard');
    const out = {
      urls: p.calls.map((c) => c.url),
      before: { results: p.results.hidden, browse: p.browse.hidden, skeleton: p.doc.querySelectorAll('.watch-card--skel').length > 0 },
      clear: p.doc.querySelector('.watch-search').classList.contains('has-value'),
    };
    // Its skeleton holds the place once the library is too late to wait for.
    p.wait(1000);
    out.waited = p.doc.querySelectorAll('.watch-card--skel').length > 0;
    await p.answer('/api/watch/search?', { items: [TOP, LIB] });
    out.after = { results: p.results.hidden, browse: p.browse.hidden, titles: p.doc.querySelectorAll('.watch-card__title').map((t) => t.textContent) };
    // Clearing goes back to the rows.
    click(p.doc, p.$('watch-search-clear'));
    await settle();
    out.cleared = { results: p.results.hidden, browse: p.browse.hidden };
    // Nothing found removes the skeleton too.
    const none = load(ADMIN, 'zzqx');
    await none.answer('/api/watch/search?', { items: [] });
    await none.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    out.none = { skeleton: none.doc.querySelectorAll('.watch-card--skel').length, line: none.line() };
    return out;
  },

  // A download's badge says what the percentage is for a reader of the page, and a part-owned show counts as in the library.
  async stateBadges() {
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP] });
    await p.answer('/api/watch/search/tmdb', {
      tmdb_configured: true,
      items: [
        { ...TM, ref: 'tmdb-movie-1', title: 'One', download_state: 'downloading', download_pct: 95 },
        { ...TM, ref: 'tmdb-movie-2', title: 'Two', download_state: 'downloading' },
        { ...TM, ref: 'tmdb-movie-3', title: 'Three', download_state: 'downloading', download_pct: 100 },
      ],
    });
    const badges = p.doc.querySelectorAll('.watch-badge--state');
    return {
      texts: badges.map((b) => b.textContent),
      said: badges.map((b) => b.querySelectorAll('.sr-only').map((n) => n.textContent)),
      owned: p.ctx.MMWatch.search.tmdbCard({ ...TM, in_library: true, download_state: 'in_library' }).querySelector('.watch-badge--state').className,
      shared: (() => {
        const own = p.ctx.MM.downloading.importing;
        p.ctx.MM.downloading.importing = (state, pct) => state === 'downloading' && pct >= 90;
        const text = p.ctx.MMWatch.search.tmdbCard({ ...TM, download_state: 'downloading', download_pct: 95 }).querySelector('.watch-badge--state').textContent;
        p.ctx.MM.downloading.importing = own;
        return text;
      })(),
      held: [34, null].map((pct) => p.ctx.MMWatch.search.tmdbCard({ ...TM, download_state: 'downloading', download_pct: pct, download_says: { text: 'On hold', icon: 'i-arrow-down' } }).querySelector('.watch-badge--state').textContent),
      room: p.ctx.MMWatch.search.tmdbCard({ ...TM, download_state: 'waiting_for_space' }).querySelector('.watch-badge--state').textContent,
      stuck: ((b) => b && [b.textContent, b.className])(p.ctx.MMWatch.search.tmdbCard({ ...TM, download_state: 'needs_attention', download_pct: 100 }).querySelector('.watch-badge--state')),
    };
  },

  // What Radarr has, or Sonarr has some of, has nothing to download, also before Plex has it.
  async heldByArr() {
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP], total: 1 });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: ['in_library', 'partial', null].map((state, i) => (
      { ...TM, ref: 'tmdb-movie-' + i, title: String(state), in_library: false, library_ref: null, download_state: state })) });
    const badge = (item) => p.ctx.MMWatch.search.tmdbCard({ ...TM, ...item }).querySelector('.watch-badge--in');
    return { heads: p.heads(), titles: p.titles('.watch-card'), counts: p.doc.querySelectorAll('.results-group__count').map((n) => n.textContent),
      badge: badge({ download_state: 'partial' }).textContent };
  },

  // A poster both searches found is the same node before and after, so it never blinks; one whose state changed is drawn anew.
  async kept() {
    const p = load(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP, LIB] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    const card = (ref) => p.doc.querySelectorAll('.watch-card').filter((c) => c.querySelector('[data-title-ref="' + ref + '"]'))[0];
    const before = [card('movie-1'), card('tmdb-movie-9')];
    await p.search('orchard r');
    const out = { waiting: card('movie-1') === before[0], dimmed: p.doc.querySelector('.results-page').getAttribute('aria-busy') };
    await p.answer('/api/watch/search?', { items: [TOP, { ...LIB, ref: 'movie-4', title: 'Orchard Rise' }, LIB] });
    // A moment for TMDB to answer too, the results there were stay as they were.
    out.held = p.titles('.watch-card');
    p.wait(300);
    await settle();
    // TMDB has not answered: what it said before and still fits stays.
    out.early = [p.titles('.watch-card'), card('tmdb-movie-9') === before[1]];
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [{ ...TM, download_state: 'downloading', download_pct: 4 }] });
    out.same = card('movie-1') === before[0];
    out.redrawn = card('tmdb-movie-9').querySelector('.watch-badge--state').textContent;
    out.titles = p.titles('.watch-card');
    return out;
  },

  // Categories are suggested on the keystroke itself; people and titles as soon as the server names them.
  async suggestions() {
    const p = await ready(ADMIN);
    const folk = () => p.doc.querySelectorAll('.results-person').map((n) => n.querySelector('.results-person__text').children.map((c) => c.textContent).join(' | '));
    p.type('act');
    const out = { atOnce: p.suggested(), calls: p.calls.length, expanded: p.input.getAttribute('aria-expanded') };
    await p.search('mar');
    await p.answer('/api/watch/search?', { items: [{ ...LIB, ref: 'movie-8', title: 'Marrow' }] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [], people: [MARA] });
    out.named = [folk(), p.doc.querySelector('.results-top__title').textContent];
    out.status = p.status.textContent;
    p.type('mara');
    out.known = folk();
    // A phrase that asks for a kind and an order.
    p.type('best action movies');
    out.phrase = p.suggested();
    // Other words for a category, but not from their first letters.
    p.type('scary');
    out.alias = p.suggested();
    p.type('mart');
    out.begun = p.suggested()[0];
    return out;
  },

  // What is typed begins a word of a name already known however either is spelled.
  async foldedSuggestions() {
    const pairs = [['Amélie', 'ame'], ['Amelie', 'Amé'], ['The Handmaid’s Tale', 'handmaids'], ['The Amazing Spider-Man', 'spiderman'],
      ['Spiderman Returns', 'spider-man'], ['WALL·E', 'wall-e'], ['Law & Order', 'law and'], ['Law and Order', 'law & o'],
      ['S.W.A.T.', 'swat'], ['Se7en!', 'se7en!'], ['Anthill', 'hill'], ['O’Hara', 'hara'], ['Salt', '!!'], ['Smørrebrød', 'smorr'], ['Straße', 'strasse'], ['Xʼs Own™', 'xs own']];
    const out = [];
    for (const [name, q] of pairs) {
      const p = await ready(ADMIN);
      await p.search('zz');
      await p.answer('/api/watch/search?', { items: [] });
      await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [], people: [{ ...MARA, name }] });
      p.type(q);
      out.push(p.doc.querySelectorAll('.results-person b').map((n) => n.textContent).includes(name));
    }
    return out;
  },

  // TMDB found what the library holds, which its own search may not have: it stands once, among what is held, with its Keep.
  async heldByTmdb() {
    const p = await ready(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [TOP, LIB] });
    const held = { ...LIB, ref: 'movie-2', title: 'Le Verger', href: '/watch/movie/2', keep_id: '2' };
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM], held: [held] });
    const out = { heads: p.heads(), titles: p.titles('.watch-card'), counts: p.doc.querySelectorAll('.results-group__count').map((n) => n.textContent),
      status: p.status.textContent };
    const q = await ready(ADMIN);
    await q.search('amelie');
    await q.answer('/api/watch/search?', { items: [], total: 0 });
    await q.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [], held: [{ ...held, title: 'Amélie' }] });
    const best = () => q.doc.querySelector('.results-top__title').textContent;
    out.alone = [q.heads(), q.line(), q.doc.querySelector('.results-top__details').getAttribute('href'), best()];
    // Asked again, it stays until the answers are in.
    await q.search('amelie');
    out.again = best();
    // More were found than are shown, and this one with them.
    const r = await ready(ADMIN);
    await r.search('orchard');
    await r.answer('/api/watch/search?', { items: [TOP, LIB], total: 80, totals: { movie: 80, show: 0 } });
    await r.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [], held: [held] });
    out.many = r.doc.querySelector('.results-group__count').textContent;
    return out;
  },

  // Without motion nothing flashes: the first results wait for the library, then stand in place.
  async firstDrawWaits() {
    const out = {};
    let p = load(ADMIN, '', null, undefined, { width: 390 });
    p.type('mara');
    p.wait(200);
    await settle();
    out.still = [p.doc.querySelectorAll('.watch-card--skel').length, p.heads()];
    await p.answer('/api/watch/search?', { items: [TOP, { ...LIB, title: 'Mara Rises' }] });
    p.wait(300);
    await settle();
    out.stillAnswered = [p.heads(), p.doc.querySelectorAll('.watch-card__title').map((t) => t.textContent)];
    // A library too slow to wait for gives way to its skeleton.
    p = load(ADMIN, '', null, undefined, { width: 390 });
    p.type('mara');
    p.wait(200);
    await settle();
    p.wait(1000);
    await settle();
    out.stillSlow = p.doc.querySelectorAll('.watch-card--skel').length > 0;
    return out;
  },

  // On a page the address opened, TMDB answering first with people to suggest still waits for the
  // library, a moment at most, so its heading is never drawn for a frame below the library's skeleton.
  async firstWaitsForLibrary() {
    const skeletons = () => p.doc.querySelectorAll('.watch-card--skel').length;
    let p = await ready(ADMIN, 'mara');
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM], people: [MARA] });
    const out = { early: [p.doc.querySelector('.results-page') === null, skeletons()] };
    await p.answer('/api/watch/search?', { items: [TOP, { ...LIB, title: 'Mara Rises' }] });
    out.early.push(p.heads(), skeletons());
    // A library most of a second late is still waited for.
    p = await ready(ADMIN, 'mara');
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM], people: [MARA] });
    p.wait(700);
    await settle();
    out.late = [p.doc.querySelector('.results-page') === null, skeletons()];
    await p.answer('/api/watch/search?', { items: [TOP, { ...LIB, title: 'Mara Rises' }] });
    out.late.push(p.heads(), skeletons());
    // Past a second the results are drawn, the library's skeleton holding its place.
    p = await ready(ADMIN, 'mara');
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM], people: [MARA] });
    p.wait(1000);
    await settle();
    out.slow = [p.heads(), skeletons() > 0];
    return out;
  },

  // The library's answer replaces its skeleton under the TMDB heading, which then stands higher and
  // glides there, on a search the address opened whose library was too late to wait for.
  async libraryLandingGlidesHeading() {
    const slid = (opened) => async () => {
      const p = await ready(ADMIN, 'mara', null, undefined, { width: 390 });
      p.wait(1000);
      await settle();
      const group = p.doc.querySelector('.results-group--tmdb .results-group__head');
      group.getBoundingClientRect = () => {
        const top = p.doc.querySelector('.results-group--lib') ? 641 : 420;
        return { top, bottom: top + 20, left: 0, right: 200, width: 200, height: 20 };
      };
      const slides = [];
      withMotion(p);
      Node.prototype.animate = function (frames) {
        if (/translate\(/.test(frames[0].transform || '')) slides.push(this);
        return { playState: 'running', cancel() {} };
      };
      await p.answer('/api/watch/search?', { items: [{ ...LIB, title: 'Mara' }] });
      return slides.includes(group);
    };
    try {
      return { opened: await slid(true)() };
    } finally {
      delete Node.prototype.animate;
    }
  },

  // A typed search for a title the library has not: until the library answers only skeletons stand,
  // never a heading over nothing, and what TMDB found arrives under its own heading.
  async typedSearchOutsideTheLibrary() {
    const skeletons = () => p.doc.querySelectorAll('.watch-card--skel').length;
    const out = {};
    for (const first of ['tmdb', 'lib']) {
      var p = load(ADMIN, '', null, undefined, { width: 390 });
      const finish = withMotion(p);
      try {
        p.type('tallow');
        p.wait(200);
        await settle();
        finish();
        const seen = [[p.shownHeads(), skeletons() > 0]];
        const answer = {
          tmdb: () => p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM, TM_TOO] }),
          lib: () => p.answer('/api/watch/search?', { items: [] }),
        };
        await answer[first]();
        finish();
        seen.push([p.shownHeads(), skeletons() > 0]);
        await answer[first === 'tmdb' ? 'lib' : 'tmdb']();
        finish();
        seen.push([p.shownHeads(), skeletons() > 0]);
        out[first] = seen;
      } finally {
        delete Node.prototype.animate;
      }
    }
    return out;
  },

  // A typed search where both sections have titles: the library's heads them and TMDB's stands below,
  // each arriving once, whichever answers first.
  async typedSearchBothSections() {
    const skeletons = () => p.doc.querySelectorAll('.watch-card--skel').length;
    const out = {};
    for (const first of ['tmdb', 'lib']) {
      var p = load(ADMIN, '', null, undefined, { width: 390 });
      const finish = withMotion(p);
      try {
        p.type('mara');
        p.wait(200);
        await settle();
        finish();
        const answer = {
          tmdb: () => p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] }),
          lib: () => p.answer('/api/watch/search?', { items: [TOP, { ...LIB, title: 'Mara Rises' }] }),
        };
        await answer[first]();
        finish();
        const seen = [[p.shownHeads(), skeletons() > 0]];
        await answer[first === 'tmdb' ? 'lib' : 'tmdb']();
        finish();
        seen.push([p.shownHeads(), skeletons() > 0, p.doc.querySelectorAll('.watch-card--skel').length]);
        out[first] = seen;
      } finally {
        delete Node.prototype.animate;
      }
    }
    return out;
  },

  // A library that never answers does not hold the outside results back: after a second they are drawn
  // in place, and the library's section, when it comes, arrives above them.
  async typedLibraryHangs() {
    const skeletons = () => p.doc.querySelectorAll('.watch-card--skel').length;
    var p = load(ADMIN, '', null, undefined, { width: 390 });
    p.type('mara');
    p.wait(200);
    await settle();
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    const out = { held: [p.heads(), skeletons() > 0] };
    p.wait(1000);
    await settle();
    out.capped = [p.heads(), skeletons() > 0];
    await p.answer('/api/watch/search?', { items: [TOP, { ...LIB, title: 'Mara Rises' }] });
    out.late = [p.heads(), skeletons() > 0];
    return out;
  },

  // A typed search that finds nothing says so once: the second the library had to answer in, passing
  // after it has, draws nothing again.
  async nothingSaidOnce() {
    const p = await ready(ADMIN);
    p.type('quizzical');
    p.wait(200);
    await settle();
    await p.answer('/api/watch/search?', { items: [] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    const said = p.doc.querySelector('.results-empty');
    p.wait();
    await settle();
    return { said: !!said, kept: p.doc.querySelector('.results-empty') === said, count: p.doc.querySelectorAll('.results-empty').length };
  },

  // "No matches" comes in once the results it replaces have faded, never over them.
  async nothingAfterTheResultsGo() {
    const p = await ready(ADMIN);
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [LIB] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    withMotion(p);
    const seen = [];
    Node.prototype.animate = function (frames, opts) {
      const a = { playState: 'running', cancel() {} };
      seen.push({ node: this, opts: opts || {}, a });
      return a;
    };
    try {
      p.type('quizzical');
      p.wait(200);
      await settle();
      await p.answer('/api/watch/search?', { items: [] });
      await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
      const fade = seen.filter((s) => s.node.classList.contains('is-leaving')).map((s) => s.opts.duration);
      const rise = seen.filter((s) => s.node.classList.contains('results-page--none')).map((s) => [s.opts.delay || 0, s.opts.fill]);
      return { fade, rise };
    } finally {
      delete Node.prototype.animate;
    }
  },

  // Results going out: what still moves inside them is held where it shows, a transition that never
  // ends is left alone, and a browser that cannot list them still takes the results away.
  async leavingHoldsWhatMoves() {
    const out = {};
    for (const listed of [true, false]) {
      const p = await ready(ADMIN);
      await p.search('orchard');
      await p.answer('/api/watch/search?', { items: [LIB] });
      await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
      const finish = withMotion(p);
      const held = [];
      const step = (end, name) => ({
        effect: { getComputedTiming: () => ({ endTime: end }) },
        commitStyles() { held.push(['kept', name]); },
        cancel() { held.push(['stopped', name]); },
      });
      if (listed) {
        Node.prototype.getAnimations = function (o) {
          return o && o.subtree ? [step(220, 'rise'), step(Infinity, 'shimmer')] : [];
        };
      }
      else delete Node.prototype.getAnimations;
      try {
        p.type('quizzical');
        p.wait(200);
        await settle();
        await p.answer('/api/watch/search?', { items: [] });
        await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
        const leaving = p.doc.querySelector('.is-leaving');
        finish();
        out[listed ? 'listed' : 'unlisted'] = {
          held,
          left: !!leaving,
          gone: !p.doc.querySelector('.is-leaving'),
        };
      } finally {
        Node.prototype.getAnimations = function () { return []; };
        delete Node.prototype.animate;
      }
    }
    return out;
  },

  // Cards that glide to new places: neighbours that swap would pass through each other, so they leave
  // and arrive in place; a row that moves along together slides.
  async glideSwapAndShift() {
    const p = await ready(ADMIN);
    const glide = p.ctx.MMWatch.search.glide;
    const out = {};
    for (const [name, before, after, moved] of [
      ['swap', ['a', 'b', 'c'], ['a', 'c', 'b'], { b: 2, c: 1 }],
      ['shift', ['a', 'b', 'c'], ['x', 'a', 'b', 'c'], { x: 0, a: 1, b: 2, c: 3 }],
    ]) {
      delete Node.prototype.animate;
      p.ctx.matchMedia = () => ({ matches: true });
      const host = p.doc.body.appendChild(p.doc.createElement('div'));
      const root = host.appendChild(p.doc.createElement('div'));
      const col = {};
      before.forEach((k, i) => { col[k] = i; });
      const row = (key) => ({
        key, sig: key,
        make: () => {
          const n = p.doc.createElement('article');
          n.className = 'watch-card';
          n.textContent = key;
          n.getBoundingClientRect = () => ({ left: col[key] * 165, right: col[key] * 165 + 150, top: 0, bottom: 260, width: 150, height: 260 });
          return n;
        },
      });
      glide(root, before.map(row));
      withMotion(p);
      const seen = [];
      Node.prototype.animate = function (frames, opts) {
        seen.push({ key: this.textContent, frames, opts: opts || {}, ghost: !!this.closest('.results-ghosts') });
        return { playState: 'running', cancel() {} };
      };
      glide(root, after.map(row), () => Object.assign(col, moved));
      const dx = (s) => Math.abs(parseFloat((/translate\((-?[\d.]+)px/.exec(s.frames[0].transform || '') || [0, 0])[1]));
      out[name] = {
        slid: seen.filter((s) => !s.ghost && dx(s) > 100).map((s) => s.key).sort(),
        left: host.querySelector('.results-ghosts').children.map((g) => g.textContent).sort(),
        // An arrival waits for the copy fading where it lands.
        waits: seen.filter((s) => !s.ghost && s.frames[0].opacity === 0).map((s) => [s.key, s.opts.delay > 0]).sort(),
      };
    }
    delete Node.prototype.animate;
    return out;
  },

  // A card that slides into the place of one that goes: the copy fading there goes the faster, before
  // their words meet; one nothing passes over fades at its own pace.
  async glideOverAFadingCopy() {
    const p = await ready(ADMIN);
    const glide = p.ctx.MMWatch.search.glide;
    const root = p.doc.body.appendChild(p.doc.createElement('div')).appendChild(p.doc.createElement('div'));
    const col = { a: 0, b: 1, c: 2, z: 4 };
    const row = (key) => ({
      key, sig: key,
      make: () => {
        const n = p.doc.createElement('article');
        n.className = 'watch-card';
        n.textContent = key;
        n.getBoundingClientRect = () => ({ left: col[key] * 165, right: col[key] * 165 + 150, top: 0, bottom: 260, width: 150, height: 260 });
        return n;
      },
    });
    glide(root, ['a', 'b', 'c', 'z'].map(row));
    withMotion(p);
    const fades = {};
    Node.prototype.animate = function (frames) {
      const a = { playState: 'running', playbackRate: 1, cancel() {} };
      if (frames[1] && frames[1].opacity === 0) fades[this.textContent] = a;
      return a;
    };
    try {
      glide(root, [row('b'), row('c')], () => Object.assign(col, { b: 0, c: 1 }));
      return { a: fades.a.playbackRate > 1, z: fades.z.playbackRate > 1 };
    } finally {
      delete Node.prototype.animate;
    }
  },

  // Results dimmed while they wait: a card taken out of them fades from as dim as it shows, never
  // brighter; what arrives comes as one set, in order, waiting as a whole where any of it must.
  async glideDimmedAndOneSet() {
    const p = await ready(ADMIN);
    const glide = p.ctx.MMWatch.search.glide;
    const root = p.doc.body.appendChild(p.doc.createElement('div')).appendChild(p.doc.createElement('div'));
    const col = { a: 0, b: 1 };
    const row = (key) => ({
      key, sig: key,
      make: () => {
        const n = p.doc.createElement('article');
        n.className = 'watch-card';
        n.textContent = key;
        n.getBoundingClientRect = () => ({ left: col[key] * 165, right: col[key] * 165 + 150, top: 0, bottom: 260, width: 150, height: 260 });
        return n;
      },
    });
    glide(root, [row('a'), row('b')]);
    withMotion(p);
    const look = p.ctx.getComputedStyle;
    p.ctx.getComputedStyle = (n) => (n === root ? { ...look(n), opacity: '0.5' } : look(n));
    const seen = [];
    Node.prototype.animate = function (frames, opts) {
      seen.push({ key: this.textContent, frames, opts: opts || {} });
      return { playState: 'running', cancel() {} };
    };
    try {
      // b goes from its place; c lands there, d and e where nothing was.
      Object.assign(col, { c: 1, d: 2, e: 3 });
      glide(root, [row('a'), row('c'), row('d'), row('e')]);
      const fade = seen.find((s) => s.key === 'b');
      const rise = seen.filter((s) => s.frames[0].opacity === 0).map((s) => [s.key, s.opts.delay]);
      return { from: fade.frames[0].opacity, rise };
    } finally {
      delete Node.prototype.animate;
      p.ctx.getComputedStyle = look;
    }
  },

  // A skeleton rises only once the answer it stands for is late, and drawn again before then, as
  // when the other answer comes, it still waits.
  async glideLateStaysLate() {
    const p = await ready(ADMIN);
    const glide = p.ctx.MMWatch.search.glide;
    const root = p.doc.body.appendChild(p.doc.createElement('div')).appendChild(p.doc.createElement('div'));
    const row = { key: 's', make: () => { const n = p.doc.createElement('div'); n.className = 'watch-card watch-card--skel'; return n; }, late: true };
    withMotion(p);
    const seen = [];
    Node.prototype.animate = function (frames, opts) {
      seen.push({ frames, opts: opts || {} });
      return { playState: 'running', cancel() {} };
    };
    try {
      glide(root, [row]);
      const first = seen.map((s) => s.opts.delay || 0);
      glide(root, [row]);
      return { first, again: seen.length - first.length };
    } finally {
      delete Node.prototype.animate;
    }
  },

  // A card gone and back in the next step, as when two answers land together, stays where it was:
  // it does not fade out and rise again.
  async glideGoneAndBack() {
    const p = await ready(ADMIN);
    const glide = p.ctx.MMWatch.search.glide;
    const root = p.doc.body.appendChild(p.doc.createElement('div')).appendChild(p.doc.createElement('div'));
    const col = { a: 0, g: 1 };
    const row = (key) => ({
      key, sig: key,
      make: () => {
        const n = p.doc.createElement('article');
        n.className = 'watch-card';
        n.textContent = key;
        n.getBoundingClientRect = () => ({ left: col[key] * 165, right: col[key] * 165 + 150, top: 0, bottom: 260, width: 150, height: 260 });
        return n;
      },
    });
    glide(root, [row('a'), row('g')]);
    withMotion(p);
    const rose = [];
    Node.prototype.animate = function (frames) {
      if (/translateY/.test(frames[0].transform || '')) rose.push(this.textContent);
      return { playState: 'running', cancel() {} };
    };
    try {
      glide(root, [row('a')]);
      glide(root, [row('a'), row('g')]);
      return { rose, left: root.parentNode.querySelector('.results-ghosts').children.length, shown: root.children.map((n) => n.textContent) };
    } finally {
      delete Node.prototype.animate;
    }
  },

  // A heading whose card arrives with TMDB's answer stands where it is: it does not glide while the card appears in place.
  async headingStaysWithItsArrivingCard() {
    const item = (key, title) => ({ key, title, kind: 'movie', state: 'queued', percent: 0, ref: null, href: '/downloads', poster_url: '' });
    let tell = null;
    const strip = { items: [item('a', 'Mara Rises')] };
    const p = await ready(ADMIN, '', null, undefined, { width: 390, downloading: { last: () => strip, subscribe(fn) { tell = fn; } } });
    await p.search('mara');
    await p.answer('/api/watch/search?', { items: [] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    const head = p.doc.querySelector('.results-downloads .results-group__head');
    let measured = 0;
    head.getBoundingClientRect = () => (measured++ ? { top: 420, bottom: 440, left: 0, right: 200, width: 200, height: 20 } : { top: 438, bottom: 458, left: 0, right: 200, width: 200, height: 20 });
    const slides = [];
    withMotion(p);
    Node.prototype.animate = function (frames) {
      if (/translate\(/.test(frames[0].transform || '')) slides.push(this);
      return { playState: 'running', cancel() {} };
    };
    try {
      strip.items = [item('b', 'Mara Falls'), ...strip.items];
      tell();
      return { measured: measured > 0, slid: slides.includes(head) };
    } finally {
      delete Node.prototype.animate;
    }
  },

  // "popular action movies" lists the category's own titles with whatever matched, each once.
  async phraseResults() {
    const p = await ready(ADMIN);
    await p.search('popular action movies');
    const out = { urls: p.calls.map((c) => c.url) };
    await p.answer('/api/watch/search?', { items: [LIB] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    out.waiting = p.doc.querySelector('.watch-search').classList.contains('is-pending');
    await p.answer('/api/watch/explore?', { items: [
      { ...TM, ref: 'tmdb-movie-1', title: 'Orchard Keepers', in_library: true, library_ref: 'movie-1' },
      { ...TM, ref: 'tmdb-movie-2', title: 'Held', in_library: true, library_ref: 'movie-2', keep_id: '8', leaving_days: 3 },
      { ...TM, ref: 'tmdb-movie-4', title: 'Staying', in_library: true, library_ref: 'movie-4', keep_id: null, leaving_days: null },
      { ...TM, ref: 'tmdb-movie-3', title: 'Not held', download_state: null },
    ] });
    out.titles = p.titles('.watch-card');
    out.counts = p.doc.querySelectorAll('.results-group__count').map((c) => c.textContent);
    out.status = p.status.textContent;
    // Nothing matched by name and the list failed: that is a failure, not an empty answer.
    const q = await ready(ADMIN);
    await q.search('action');
    await q.answer('/api/watch/search?', { items: [] });
    await q.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    q.calls.filter((c) => c.url.includes('explore'))[0].reject(new Error('502'));
    await settle();
    out.failed = [q.doc.querySelectorAll('.results-fail').length, q.line()];
    return out;
  },

  // Arrows move one highlight; Esc drops it, then the text, then the sheet; Enter opens what is highlighted.
  async keys() {
    const p = await ready(ADMIN);
    const marked = () => p.doc.querySelectorAll('.is-picked').map((n) => n.id + '=' + n.getAttribute('aria-selected'));
    p.press();
    p.input.focus();
    await settle();
    const hidden = () => [p.browse.inert, p.browse.getAttribute('aria-hidden')];
    const out = { open: [p.sheet.classList.contains('is-on'), p.sheet.inert, ...hidden(), p.input.getAttribute('aria-expanded')] };
    p.key('ArrowDown');
    out.tile = [marked(), p.input.getAttribute('aria-activedescendant')];
    p.key('Escape');
    out.dropped = [marked(), p.sheet.classList.contains('is-on')];
    p.key('Escape');
    out.closed = [p.sheet.classList.contains('is-on'), ...hidden(), p.doc.activeElement === p.input];
    p.input.focus();
    out.script = p.sheet.classList.contains('is-on'); // focus put here by a script opens nothing
    const box = p.doc.querySelector('.watch-search');
    out.left = [box.classList.contains('is-open'), p.key('Escape'), p.doc.activeElement === p.input, box.classList.contains('is-open')];
    await p.search('act');
    p.key('ArrowDown');
    out.row = marked();
    p.key('ArrowUp');
    out.none = marked();
    p.key('Escape');
    await settle();
    out.cleared = [p.input.value, p.shown(), p.doc.activeElement === p.input];
    await p.search('act');
    p.key('ArrowDown');
    p.doc.querySelector('.is-picked').click = function () { click(p.doc, this); };
    p.key('Enter');
    await settle();
    out.opened = p.url();
    return out;
  },

  // "/" goes to the field, but not from another field, with a modifier, behind a dialog or while the page is out of reach.
  async slash() {
    const p = await ready(ADMIN);
    const press = (more, from) => {
      p.input.blur();
      if (from) from.focus();
      const e = { key: '/', defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...more };
      p.doc.listeners.keydown.forEach((fn) => fn(e));
      return p.doc.activeElement === p.input;
    };
    const other = p.doc.body.appendChild(p.doc.createElement('textarea'));
    const out = { plain: press({}), sheet: p.sheet.classList.contains('is-on'), modified: press({ metaKey: true }), field: press({}, other) };
    const dialog = p.doc.body.appendChild(p.doc.createElement('div'));
    dialog.setAttribute('aria-modal', 'true');
    out.dialog = press({});
    dialog.remove();
    p.doc.querySelector('.wbar').setAttribute('inert', '');
    out.inert = press({});
    return out;
  },

  // Nothing to browse without TMDB: the field opens no sheet and suggests no category.
  async noSheet() {
    const p = await ready({ ...ADMIN, tmdb_configured: false });
    p.press();
    p.input.focus();
    const out = { sheet: p.sheet.classList.contains('is-on') };
    p.type('action');
    out.suggested = p.suggested();
    return out;
  },

  // A category opened from a search: Back is the search again, and forward of it nothing is lost.
  async categoryAndBack() {
    const p = await ready(ADMIN);
    await p.search('action');
    await p.answer('/api/watch/search?', { items: [LIB] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    await p.answer('/api/watch/explore?', { items: [] });
    click(p.doc, p.doc.querySelector('.watch-suggestion--category'));
    await settle();
    const token = () => { const t = p.$('watch-search-token'); return t.hidden ? null : t.textContent; };
    const out = {
      url: p.url(), entries: p.tab.entries.length, value: p.input.value, token: token(), shown: p.shown(),
      title: p.doc.querySelector('.explore-title').textContent, cards: p.heads(),
    };
    await p.back();
    out.back = { url: p.url(), value: p.input.value, token: token(), titles: p.titles('.watch-card'), explore: p.doc.querySelector('.explore') !== null, stopped: p.grids[0].stopped };
    return out;
  },

  // Typing on a category's page searches in a new entry, so Back returns to the category; the cross goes to the rows.
  async typeOnCategory() {
    const p = await ready(ADMIN, '', '/?genre=action&sort=newest');
    const out = { first: [p.url(), p.grids.length, p.calls.map((c) => c.url), p.shown()] };
    p.type('o');
    out.typed = [p.url(), p.tab.entries.length, p.doc.querySelector('.explore') !== null, p.$('watch-search-token').hidden];
    await p.search('orchard');
    out.more = [p.url(), p.tab.entries.length];
    await p.back();
    out.back = [p.url(), p.input.value, p.doc.querySelector('.explore') !== null, p.$('watch-search-token').hidden];
    click(p.doc, p.$('watch-search-clear'));
    await settle();
    out.cleared = [p.url(), p.shown(), p.$('watch-search-token').hidden];
    return out;
  },

  // The filters change the address in place and ask for the first page in the new order; the last one pressed wins.
  async filters() {
    const p = await ready(ADMIN, '', '/?genre=action');
    const said = () => p.doc.querySelector('.explore-facts').textContent;
    const choose = (v) => click(p.doc, p.doc.querySelectorAll('.explore-seg__item').filter((b) => b.getAttribute('data-value') === v)[0]);
    const out = { before: said() };
    const page = (title, total) => ({ tmdb_configured: true, genre: GENRES[0], items: [{ ...TM, title }], total, next_page: 2 });
    await p.answer('explore?genre=action', page('One', 1280));
    out.loaded = [said(), p.grids[0].titles.length, p.grids[0].next];
    choose('movie');
    choose('top_rated');
    out.asked = p.calls.slice(1).map((c) => c.url);
    out.address = [p.url(), p.tab.entries.length];
    const [first, second] = p.calls.slice(1);
    second.resolve(page('Two', 7));
    await settle();
    first.resolve(page('Late', 9));
    await settle();
    out.set = p.grids[0].set;
    out.said = said();
    out.pressed = p.doc.querySelectorAll('.explore-seg__item').filter((b) => b.getAttribute('aria-pressed') === 'true').map((b) => b.textContent);
    // A failure is the grid's to show, with its way to try again.
    choose('newest');
    p.calls[3].reject(new Error('502'));
    await settle();
    out.failed = p.grids[0].set[1];
    // The same choice again asks for nothing.
    choose('newest');
    out.again = p.calls.length;
    return out;
  },

  // Films and TV in one order go on from where each stands; one kind alone, and Popular, by the page's number.
  async orderedPages() {
    const out = [];
    for (const [q, over] of [['&sort=newest', { next_after: '1-5,1-9', next_page: null }], ['&type=movie&sort=newest', { next_after: null, next_page: 2 }], ['', { next_after: null, next_page: 2 }]]) {
      const p = await ready(ADMIN, '', '/?genre=action' + q);
      await p.answer('explore?genre=action', { tmdb_configured: true, genre: GENRES[0], items: [TM], total: 40, ...over });
      const first = p.calls[0].url;
      p.grids[0].opts.fetchPage(p.grids[0].next);
      out.push([first, p.calls[p.calls.length - 1].url].map((u) => u.replace('/api/watch/explore?genre=action', '')));
    }
    return out;
  },

  // A place in the list that is no longer read: the list is asked for anew, as it was chosen.
  async stalePlace() {
    const p = await ready(ADMIN, '', '/?genre=action&sort=newest&decade=2010s');
    const page = { tmdb_configured: true, genre: GENRES[0], items: [TM], total: 40, next_after: '1-5,1-9', next_page: null };
    await p.answer('explore?genre=action', page);
    p.grids[0].opts.fetchPage('1-5,1-9').catch(() => {});
    p.calls.pop().reject(Object.assign(new Error('400'), { status: 400 }));
    await settle();
    const asked = p.calls[p.calls.length - 1].url;
    await p.answer('explore?genre=action', { ...page, next_after: '2,2' });
    const { grids } = p;
    return { asked, url: p.url(), years: p.doc.querySelector('.explore-years__select').value, set: grids[0].set, next: grids[0].next };
  },

  // Only films or only TV: there is no kind to choose, and one in the address that it has not is not asked for.
  async oneKind() {
    const p = await ready(ADMIN);
    p.press();
    await settle();
    click(p.doc, p.$('watch-option-genre-horror'));
    await settle();
    const type = p.doc.querySelectorAll('.explore-seg').filter((n) => n.getAttribute('aria-label') === 'Type')[0];
    const out = { hidden: type.hidden === true, says: p.doc.querySelector('.explore-facts').textContent, url: p.calls[0].url };
    const linked = await ready(ADMIN, '', '/?genre=horror&type=tv');
    out.linked = [linked.url(), linked.calls[linked.calls.length - 1].url];
    return out;
  },

  // A person: what the library holds under its own heading, then the rest, whatever page they come on.
  async person() {
    const p = await ready(ADMIN, '', '/?person=9001');
    const item = (n, held) => ({ ...TM, ref: 'tmdb-movie-' + n, title: 'T' + n, in_library: held });
    await p.answer('/api/watch/person/9001', { tmdb_configured: true, person: { ...MARA, photo_url: '/api/watch/img/tmdb/w342/p.jpg' }, items: [item(1, true), item(2, true)], total: 5, in_library: 3, next_page: 2 });
    const out = {
      title: p.doc.querySelector('.explore-title').textContent, facts: p.doc.querySelector('.explore-facts').textContent,
      token: p.doc.querySelector('.watch-search__name').textContent, letters: p.doc.querySelector('.explore-photo').children.map((n) => n.textContent || n.tagName), first: p.grids[0].titles, status: p.status.textContent,
      photo: p.doc.querySelector('.explore-photo img').src,
    };
    const more = p.grids[0].opts.fetchPage(2);
    await p.answer('person/9001?page=2', { tmdb_configured: true, person: MARA, items: [item(3, true), item(4, false), item(5, false)], total: 5, in_library: 3, next_page: null });
    out.second = (await more).cards.map((c) => c.textContent);
    // Who they are is in memory; what they are in is not, for its cards say what is so now.
    const known = await p.ctx.MMWatch.explore.person('9001');
    out.kept = [p.calls.length, Object.keys(known).sort()];
    p.ctx.MMWatch.address.push(null, '/');
    p.ctx.MMWatch.explore.openPerson(MARA, null);
    out.again = p.calls.slice(2).map((c) => c.url);
    await p.answer('/api/watch/person/9001', { tmdb_configured: true, person: MARA, items: [{ ...item(1, true), download_state: null }], total: 1, in_library: 1, next_page: null });
    out.now = p.grids[1].titles;
    // Come back to by the address alone, it says who from the start.
    await p.back();
    await p.ctx.history.go(1);
    await settle();
    out.back = p.doc.querySelector('.explore-title').textContent;
    return out;
  },

  // What only Radarr or Sonarr has stands with the library's, under its heading and not under Not in your library.
  async personHeldByArr() {
    const p = await ready(ADMIN, '', '/?person=9001');
    const item = (n, state) => ({ ...TM, ref: 'tmdb-movie-' + n, title: 'T' + n, in_library: false, download_state: state });
    await p.answer('/api/watch/person/9001', { tmdb_configured: true, person: MARA, items: [item(1, 'in_library'), item(2, 'partial'), item(3, null)], total: 3, in_library: 2, next_page: null });
    return p.grids[0].titles;
  },

  // What is said of a person: its room held, then their own, and nothing where there is none.
  async personAbout() {
    const said = (p) => ({
      born: p.doc.querySelector('.explore-born').textContent, bio: p.doc.querySelector('.explore-bio').textContent,
      known: p.doc.querySelectorAll('.explore-known a').map((a) => [a.getAttribute('data-title-ref'), a.querySelector('.watch-card__title').textContent]),
      hidden: ['born', 'story', 'known'].map((k) => p.doc.querySelector('.explore-' + k).hidden === true),
      skeletons: p.doc.querySelectorAll('.explore-head .skel').length,
    });
    const more = (p) => p.doc.querySelector('.explore-more');
    const told = { ...MARA, birthday: '1950-02-01', deathday: '2019-11-02', age: 69, biography: 'A long life.' };
    const known = [{ ...TM, library_ref: 'movie-1', title: 'Salt' }, { ...TM, title: 'Road' }];
    const reply = (person, known_for) => ({ tmdb_configured: true, person, known_for, items: [TM], total: 1, in_library: 0, next_page: null });
    const out = {};
    const p = await ready(ADMIN, '', '/?person=9001');
    out.waiting = said(p);
    const bio = p.doc.querySelector('.explore-bio');
    bio.clientHeight = 69;
    bio.scrollHeight = 140;
    await p.answer('/api/watch/person/9001', reply(told, known));
    out.told = said(p);
    const button = () => [more(p).textContent, more(p).getAttribute('aria-expanded'), more(p).hidden === true, bio.classList.contains('is-whole')];
    out.more = [button()];
    click(p.doc, more(p));
    out.more.push(button());
    click(p.doc, more(p));
    out.more.push(button());
    // Known by now, it is there at once.
    p.ctx.MMWatch.address.push(null, '/');
    p.ctx.MMWatch.explore.openPerson(MARA, null);
    out.again = said(p);
    const short = await ready(ADMIN, '', '/?person=9001');
    await short.answer('/api/watch/person/9001', reply(told, known));
    out.short = more(short).hidden === true;
    const bare = await ready(ADMIN, '', '/?person=9001');
    await bare.answer('/api/watch/person/9001', reply({ ...MARA, birthday: null, deathday: null, age: null, biography: '' }, []));
    out.bare = said(bare);
    const failed = await ready(ADMIN, '', '/?person=9001');
    failed.calls[0].reject(new Error('502'));
    await settle();
    out.failed = said(failed);
    click(failed.doc, failed.doc.querySelector('.grid-fail__retry'));
    await failed.answer('/api/watch/person/9001', reply(told, known));
    out.retried = said(failed);
    return out;
  },

  // What they are known for is a row of the Watch page's own cards, in the heading of who they are, and it comes though their titles below it wait.
  async personKnownRow() {
    const p = await ready(ADMIN, '', '/?person=9001', undefined, { gridWaits: true });
    const known = [{ ...TM, library_ref: 'movie-1', title: 'Salt' }, { ...TM, title: 'Road' }];
    await p.answer('/api/watch/person/9001', { tmdb_configured: true, person: MARA, known_for: known, items: [TM], total: 1, in_library: 0, next_page: null });
    const row = p.doc.querySelector('.explore-known');
    return {
      title: p.doc.querySelector('.explore-title').textContent,
      inHead: !!row.closest('.explore-head'),
      beforeTitles: row.parentNode.nextSibling === p.doc.querySelector('.explore-grid'),
      cards: p.doc.querySelectorAll('.explore-known a').filter((a) => a.classList.contains('watch-card__link') && a.parentNode.classList.contains('watch-card') && a.parentNode.parentNode.classList.contains('watch-row__scroll')).map((a) => a.getAttribute('data-title-ref')),
      grid: p.grids[0].titles.length,
    };
  },

  // Their titles wait below the fold and who they are cannot be had: the page says so at once, without a scroll.
  async personEarlyFails() {
    const page = async (err) => {
      const p = await ready(ADMIN, '', '/?person=9001', undefined, { gridWaits: true });
      p.calls[0].reject(err);
      await settle();
      return { title: p.doc.querySelector('.explore-title').textContent, skeletons: p.doc.querySelectorAll('.explore-head .skel, .explore-known .skel').length,
        known: p.doc.querySelector('.explore-known').hidden === true, stopped: p.grids[0].stopped };
    };
    return { failed: await page(Object.assign(new Error('502'), { status: 502 })), gone: await page(Object.assign(new Error('404'), { status: 404 })) };
  },

  // One person's first answer arrives, or fails, once another's page is open: the open one is not told of it.
  async personEarlyStale() {
    const out = {};
    for (const how of ['answer', 'fail']) {
      const p = await ready(ADMIN, '', '/?person=9001', undefined, { gridWaits: true });
      p.ctx.MMWatch.address.push(null, '/');
      p.ctx.MMWatch.explore.openPerson({ person_id: 9002, name: 'Tomas Adeyemi', profile_url: null }, null);
      await settle();
      const first = p.calls.filter((c) => c.url.endsWith('/person/9001'))[0];
      if (how === 'answer') first.resolve({ tmdb_configured: true, person: MARA, known_for: [{ ...TM, title: 'Salt' }], items: [TM], total: 1, in_library: 0, next_page: null });
      else first.reject(Object.assign(new Error('404'), { status: 404 }));
      await settle();
      out[how] = { title: p.doc.querySelector('.explore-title').textContent, facts: p.doc.querySelector('.explore-facts').textContent,
        known: p.doc.querySelectorAll('.explore-known a').length, bio: p.doc.querySelectorAll('.explore-bio .skel').length > 0,
        token: p.doc.querySelector('.watch-search__name').textContent, said: p.status.textContent.includes('Mara') };
    }
    return out;
  },

  // Nobody's titles are counted where there are none.
  async personBare() {
    const p = await ready(ADMIN, '', '/?person=9001');
    await p.answer('/api/watch/person/9001', { tmdb_configured: true, person: MARA, known_for: [], items: [], total: 0, in_library: 0, next_page: null });
    return p.doc.querySelector('.explore-facts').textContent;
  },

  // Every category has its own drawing and no picture, whatever posters came with it.
  async categoryTiles() {
    const genre = (id, name, urls) => ({ ...GENRES[0], id, name, poster_urls: urls });
    const p = load(ADMIN, '', null, { tmdb_configured: true, genres: [genre('action', 'Action', ['/api/watch/img/tmdb/a.jpg']), genre('war', 'War', []), genre('made-up', 'Made up', [])], decades: [], people: [] });
    await settle();
    p.press();
    await settle();
    return p.sheet.querySelectorAll('.watch-tile').map((n) => [n.textContent, n.querySelectorAll('img').length, n.children[0].getAttribute('class'),
      n.querySelector('path') && n.querySelector('path').getAttribute('d')]);
  },

  // Less: cut short only once what stands below has closed over the text, unless More is pressed first.
  async storyCloses() {
    const p = await ready(ADMIN, '', '/?person=9001');
    const bio = p.doc.querySelector('.explore-bio');
    bio.clientHeight = 69;
    bio.scrollHeight = 140;
    await p.answer('/api/watch/person/9001', { tmdb_configured: true, person: { ...MARA, biography: 'A long life.' }, known_for: [], items: [TM], total: 1, in_library: 0, next_page: null });
    const finish = withMotion(p);
    const press = () => click(p.doc, p.doc.querySelector('.explore-more'));
    const look = () => [bio.classList.contains('is-whole'), bio.classList.contains('is-closing')];
    try {
      press();
      const out = [look()];
      press();
      out.push(look());
      press();
      out.push(look());
      press();
      finish();
      out.push(look());
      return out;
    } finally {
      delete Node.prototype.animate;
    }
  },

  // People and no titles: they lead, and that no title matches is a line of text.
  async peopleLead() {
    const find = async (p, q, people, items) => {
      await p.search(q);
      await p.answer('/api/watch/search?', { items: [] });
      await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items, people });
    };
    const look = (p) => ({ leads: p.doc.querySelector('.results-people').classList.contains('is-alone'), empty: p.doc.querySelectorAll('.results-empty').length,
      none: p.doc.querySelectorAll('.results-none').map((n) => n.textContent), people: p.doc.querySelectorAll('.results-person').length,
      pills: p.doc.querySelectorAll('.watch-suggestion').map((n) => n.className.match(/--(\w+)/)[1]) });
    const p = await ready(ADMIN);
    const out = {};
    await find(p, 'mara', [MARA], []);
    out.person = look(p);
    await find(p, 'ma', [MARA], [{ ...TM, title: 'Man' }]);
    out.both = look(p);
    await find(p, 'hor', [{ ...MARA, name: 'Horace Pell' }], []);
    out.mixed = look(p);
    await find(p, 'sci', [], []);
    out.category = look(p);
    // Typed on, they stay while the answers are on their way, and go for a title.
    await find(p, 'mara', [MARA], []);
    await p.search('mara e');
    out.asked = look(p);
    await p.answer('/api/watch/search?', { items: [] });
    out.half = look(p);
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [], people: [MARA] });
    out.still = look(p);
    await p.search('mara el');
    await p.answer('/api/watch/search?', { items: [{ ...LIB, title: 'Mara Elm' }] });
    p.wait(300);
    await settle();
    out.title = look(p);
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [], people: [] });
    await find(p, 'mara', [MARA], []);
    await p.search('zz');
    await p.answer('/api/watch/search?', { items: [] });
    p.wait(300);
    await settle();
    out.nobody = look(p);
    return out;
  },

  // A title comes once, a page of repeats leads on to the next, and one found in the library late stands without a heading of its own.
  async personPages() {
    const p = await ready(ADMIN, '', '/?person=9001');
    const item = (n, held) => ({ ...TM, ref: 'tmdb-movie-' + n, title: 'T' + n, in_library: held, download_state: null });
    const page = (n, items, next) => p.answer('person/9001' + (n > 1 ? '?page=' + n : ''), { tmdb_configured: true, person: MARA, items, total: 6, in_library: 2, next_page: next });
    await page(1, [item(1, true), item(2, false)], 2);
    const more = p.grids[0].opts.fetchPage(2);
    await page(2, [item(2, false), item(1, true)], 3);
    await page(3, [item(3, false), item(2, false), item(4, true)], 4);
    const got = await more;
    // Kept in memory, pages 2 and 3 are not asked for again; the last is empty and says it is the end.
    const last = p.grids[0].opts.fetchPage(4);
    await page(4, [], null);
    return { first: p.grids[0].titles, cards: got.cards.map((c) => c.textContent), next: got.next, calls: p.calls.length, last: [(await last).cards.length, (await last).next] };
  },

  // The empty search leads to all of the library and to Downloads, which claims no download.
  async libraryBlock() {
    let tell = null;
    const strip = { items: [], summary: { total: 5 } };
    const downloading = { last: () => strip, subscribe(fn) { tell = fn; } };
    const held = { ...ADMIN, grids: { library: 'All titles' }, library_total: 36 };
    const p = await ready(held, '', undefined, undefined, { downloading });
    const opened = [];
    p.ctx.MMWatch.expand = { library: (...a) => opened.push(a) };
    p.press();
    await settle();
    const block = () => p.sheet.querySelectorAll('[role=group]').filter((n) => n.getAttribute('aria-label') === 'Your library')[0];
    const look = () => block().querySelectorAll('.watch-option').map((n) => [n.textContent, n.getAttribute('href'), n.hasAttribute('data-dl-open')]);
    const titles = p.sheet.querySelectorAll('.watch-sheet__title').map((n) => n.textContent);
    const out = { look: look(), column: block().closest('.watch-sheet__col').classList.contains('watch-sheet__col--own') };
    const calls = p.calls.length;
    strip.summary = { total: 0 };
    tell();
    out.later = look()[1][0];
    click(p.doc, p.$('watch-option-library'));
    await settle();
    out.opened = [opened, p.sheet.classList.contains('is-on'), p.calls.length - calls];
    p.press();
    await settle();
    const words = () => { const n = p.$('watch-option-library'); return n && n.textContent; };
    const total = (n) => { (p.doc.listeners['mm:watch-total'] || []).forEach((fn) => fn({ detail: { total: n } })); return words(); };
    out.changed = [total(1), total(0)];
    total(2);
    click(p.doc, p.$('watch-veil'));
    await settle();
    p.press();
    await settle();
    out.changed.push(words());
    // An empty library has nothing to lead to.
    const bare = await ready({ ...ADMIN, grids: { library: 'All titles' }, library_total: 0 }, '', undefined, undefined, { downloading });
    bare.press();
    await settle();
    out.bare = bare.$('watch-option-library') === null && bare.$('watch-option-downloads').textContent;
    return out;
  },

  // The small posters in the results ask the smallest TMDB size and load as they near the screen.
  async miniPictures() {
    const poster = (url) => ({ key: 'r::1', title: 'The Órchard Gate', kind: 'movie', state: 'downloading', percent: 42, minutes_left: 14, ref: TM.ref, href: '/#title=' + TM.ref, poster_url: url });
    const strip = { items: [poster('/api/watch/img/tmdb/w342/f.jpg'), { ...poster('/api/poster/7'), key: 'r::2' }, { ...poster('/api/watch/img/tmdb/w185/g.jpg'), key: 'r::3' }].map((i) => ({ listed: null, ...i })) };
    const p = load(ADMIN, '', null, undefined, { downloading: { last: () => strip, subscribe() {} } });
    p.type('orchard');
    return p.results.querySelectorAll('.results-dl .watch-mini img').map((i) => ({ src: i.src, loading: i.loading, decoding: i.decoding }));
  },

  // The photo at the top of a person's page is in view at once, so it is never lazy.
  async faceAttrs() {
    const p = await ready(ADMIN, '', '/');
    p.ctx.MMWatch.explore.openPerson(MARA, null);
    await settle();
    const i = p.doc.querySelector('.explore-photo img');
    const out = { src: i.src, loading: i.loading, decoding: i.decoding };
    await p.answer('/api/watch/person/9001', { tmdb_configured: true, person: { ...MARA, photo_url: '/api/watch/img/tmdb/w342/p.jpg' }, items: [], total: 0, in_library: 0, next_page: null });
    out.sharpLoading = p.doc.querySelector('.explore-photo img').loading;
    return out;
  },

  // A face drawn anywhere else than at the top of a person's page stays lazy.
  async faceElsewhere() {
    const p = await ready(ADMIN, '', '/');
    const f = p.ctx.MMWatch.search.stage.face('/api/watch/img/tmdb/w185/p.jpg', 'Mara Ellison');
    return { loading: f.querySelector('img').loading };
  },

  // What is downloading leads what was found, from what the page knows already.
  async downloading() {
    const items = [
      { key: 'r::1', title: 'The Órchard Gate', kind: 'movie', state: 'downloading', percent: 42, minutes_left: 14, ref: TM.ref, href: '/#title=' + TM.ref, poster_url: '' },
      { key: 's::2', title: 'Salt', kind: 'show', state: 'queued', percent: 0, ref: null, href: '/downloads', poster_url: '' },
    ];
    let tell = null;
    const strip = { items };
    const p = load(ADMIN, '', null, undefined, { downloading: { last: () => strip, subscribe(fn) { tell = fn; } } });
    const look = () => p.results.querySelectorAll('.results-dl').map((n) => [n.querySelector('b').textContent, n.querySelector('small').textContent, n.getAttribute('data-title-ref'), n.getAttribute('href')]);
    p.type('orchard');
    const out = { typed: look(), calls: p.calls.length };
    await p.search('orchard');
    out.asked = p.calls.map((c) => c.url);
    await p.answer('/api/watch/search?', { items: [TOP, LIB] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
    out.heads = p.heads();
    out.status = p.status.textContent;
    strip.items = [{ ...items[0], percent: 50 }, items[1]];
    tell();
    out.later = look()[0][1];
    strip.items = [{ ...items[0], percent: 100, minutes_left: 0 }, items[1]];
    tell();
    out.allIn = look()[0][1];
    strip.items = [items[1]];
    tell();
    out.done = [look(), p.heads()];
    await p.search('salt');
    await p.answer('/api/watch/search?', { items: [] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    out.alone = [look(), p.heads(), /No (title )?match/.test(p.results.textContent)];
    strip.items = [];
    tell();
    out.gone = [look(), /No match/.test(p.results.textContent)];
    out.calls = [out.calls, p.calls.length];
    return out;
  },

  // Each title stands under what is true of it, in the words Downloads has for it.
  async downloadingStands() {
    const item = (n, title, state, listed, more) => ({ key: 'r::' + n, title, kind: 'movie', state, percent: 0, ref: null, href: '/?dl=1', poster_url: '', listed: listed && { key: 'movie-' + n, kind: 'film', can: [], ...listed }, ...more });
    const items = [
      item(1, 'Orchard Coming In', 'downloading', { group: 'way', state: 'downloading', percent: 42, minutes: 14 }, { percent: 42, minutes_left: 14 }),
      item(2, 'Orchard Wanted', 'stuck', { group: 'looking', state: 'searching', looking: false, told: 'none_found', sought: true }, { looking: false, line: 'last tried 15h ago' }),
      item(3, 'Orchard Sought', 'searching', { group: 'way', state: 'searching', looking: true }),
      item(4, 'Orchard Waiting', 'searching', { group: 'way', state: 'waiting_for_space', room: {} }),
      item(5, 'Orchard Held', 'queued', { group: 'way', state: 'paused' }),
      item(6, 'Orchard Broke', 'searching', { group: 'looking', state: 'searching', looking: false, told: 'failed', sought: true }),
      item(7, 'Orchard Unmade', 'searching', { group: 'coming', state: 'coming', day: '2099-03-10' }),
      item(8, 'Orchard Done', 'ready', null, { percent: 100, line: '' }),
      item(9, 'Orchard Stopped', 'needs_attention', { group: 'way', state: 'needs_attention', stuck: 'other', why: 'The disk refused it.' }),
      item(11, 'Orchard Nearly', 'almost_ready', { group: 'way', state: 'almost_ready' }),
      item(12, 'Orchard Unfiled', 'almost_ready', { group: 'way', state: 'almost_ready', outage: 'filing' }),
      item(13, 'Orchard Still Coming', 'downloading', { group: 'way', state: 'downloading', percent: 42, minutes: 14, outage: 'filing' }),
      item(14, 'Orchard Halted', 'almost_ready', { group: 'way', state: 'almost_ready', outage: 'paused' }),
      // In place, and only for Plex to list.
      item(15, 'Orchard Unlisted', 'ready', { group: 'way', state: 'almost_ready', arriving: true }, { line: 'In your library soon' }),
      // Two downloads of a show of which Downloads' own row is not told.
      ...['r::16', 'r::16#1'].map((key) => item(16, 'Orchard Row', 'almost_ready', null, { key, kind: 'show', tmdb_ref: 'tmdb-tv-16' })),
      // A second download of the first title: Downloads has one row of it.
      item(1, 'Orchard Coming In', 'queued', { group: 'way', state: 'downloading', percent: 42, minutes: 14 }, { key: 'r::10' }),
    ];
    let tell = null;
    const strip = { items };
    const p = load(ADMIN, '', null, undefined, { downloading: { last: () => strip, subscribe(fn) { tell = fn; } } });
    const look = () => p.results.querySelectorAll('.results-group__title, .results-dl')
      .map((n) => (n.classList.contains('results-dl') ? [n.querySelector('b').textContent, n.querySelector('small').textContent] : n.textContent));
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    const out = { shown: look(), status: p.status.textContent };
    strip.items = [{ ...items[0], listed: { ...items[0].listed, outage: 'client' } }];
    tell();
    out.held = look();
    return out;
  },

  // What critics scored a title downloading, over its name, as the page knows it; nothing where none is known.
  async downloadingScores() {
    const strip = { items: [
      { key: 'r::1', title: 'The Órchard Gate', kind: 'movie', state: 'downloading', percent: 42, ref: TM.ref, href: '/#title=' + TM.ref, poster_url: '', rt: 88, imdb: '7.4' },
      { key: 'r::2', title: 'Orchard Two', kind: 'movie', state: 'queued', percent: 0, ref: null, href: '/?dl=1', poster_url: '' },
    ].map((i) => ({ listed: null, ...i })) };
    let tell = null;
    const p = load(ADMIN, '', null, undefined, { downloading: { last: () => strip, subscribe(fn) { tell = fn; } } });
    const look = () => p.results.querySelectorAll('.results-dl').map((n) => {
      const scores = n.querySelector('.watch-card__scores');
      return scores && [scores.nextSibling.tagName, scores.querySelectorAll('.watch-score').map((s) => s.textContent)];
    });
    p.type('orchard');
    const out = { typed: look() };
    await p.search('orchard');
    await p.answer('/api/watch/search?', { items: [] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    strip.items = [{ ...strip.items[0], rt: 52 }, strip.items[1]];
    tell();
    out.later = look();
    return out;
  },

  // Esc and the page's Back leave the way Back does.
  async leaveCategory() {
    const out = {};
    const esc = (p, prevented) => p.fire('keydown', { key: 'Escape', defaultPrevented: !!prevented, preventDefault() {} });
    const linked = await ready(ADMIN, '', '/?genre=action&type=tv');
    esc(linked, true); // a menu's own
    out.menus = linked.url();
    esc(linked);
    await settle();
    out.linked = [linked.url(), linked.tab.entries.length, linked.shown(), linked.grids[0].stopped];
    const opened = await ready(ADMIN);
    opened.press();
    await settle();
    click(opened.doc, opened.$('watch-option-genre-action'));
    await settle();
    const at = [opened.url(), opened.tab.index];
    click(opened.doc, opened.doc.querySelector('.explore-back'));
    await settle();
    out.opened = [at, opened.url(), opened.tab.index, opened.shown()];
    return out;
  },

  // What was typed, read as a category.
  async phrases() {
    const p = await ready(ADMIN);
    const read = (text) => { const r = p.ctx.MMWatch.explore.parse(text); return [r.genres.map((g) => g.id).join(), r.exact, r.type, r.sort, r.decade]; };
    return ['popular action movies', 'sci-fi', 'sci fi shows', 'newest 90s horror', 'action films from the 2010s', 'tv', 'new', 'horror series', 'zzqx', 'a']
      .map(read);
  },

  // A search that runs before the categories are in does not say there is nothing, and lists the category once they are.
  async lateCategories() {
    const p = load(ADMIN, 'popular action movies', null, null);
    await p.answer('/api/watch/search?', { items: [] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    const out = { waiting: [p.line(), p.doc.querySelector('.watch-search').classList.contains('is-pending')], status: [p.status.textContent] };
    const all = { tmdb_configured: true, genres: GENRES, decades: DECADES };
    const asked = p.calls.filter((c) => c.url === '/api/watch/explore')[0];
    asked.done = true;
    asked.resolve(all);
    await settle();
    out.asked = p.calls.filter((c) => c.url.includes('explore?')).map((c) => c.url);
    out.suggested = p.suggested()[0];
    out.status.push(p.status.textContent);
    await p.answer('/api/watch/explore?', { items: [{ ...TM, title: 'Held' }] });
    out.titles = p.titles('.watch-card');
    out.status.push(p.status.textContent);
    // Typed and not yet searched for: suggested as they come in.
    const q = load(ADMIN, '', null, null);
    q.type('act');
    out.early = q.suggested();
    q.calls.filter((c) => c.url === '/api/watch/explore')[0].resolve(all);
    await settle();
    out.typed = q.suggested().length;
    // They cannot be had: the search ends without them.
    const r = load(ADMIN, 'action', null, null);
    await r.answer('/api/watch/search?', { items: [] });
    await r.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    r.calls.filter((c) => c.url === '/api/watch/explore').forEach((c) => c.reject(new Error('502')));
    await settle();
    out.without = [r.line(), r.doc.querySelector('.watch-search').classList.contains('is-pending'), r.doc.querySelectorAll('.results-fail').length];
    return out;
  },

  // Links to what is not there, to a decade that is not listed, and to a person who cannot be had just now.
  async badLinks() {
    const error = (status) => Object.assign(new Error(String(status)), { status });
    const open = async (at, status, categories) => {
      const p = await ready(ADMIN, '', at, categories);
      if (status) {
        p.calls.filter((c) => /explore\?|person/.test(c.url)).forEach((c) => c.reject(error(status)));
        await settle();
      }
      return p;
    };
    const look = (p) => ({ title: p.doc.querySelector('.explore-title').textContent, pill: p.$('watch-search-token').textContent,
      stopped: p.grids[0].stopped, filters: p.doc.querySelectorAll('.explore-filters').length, outline: p.doc.querySelector('.explore').classList.contains('is-unknown'),
      back: p.doc.querySelectorAll('.explore .grid-empty__link').length, status: p.status.textContent });
    const nope = await open('/?genre=nope', 404);
    const out = { genre: look(nope) };
    click(nope.doc, nope.doc.querySelector('.grid-empty__link'));
    await settle();
    out.away = [nope.url(), nope.shown()];
    out.focus = [nope.doc.activeElement.id];
    const touch = await open('/?genre=nope', 404);
    touch.doc.body.appendChild(build(touch.doc, ['main', { id: 'main-content', tabindex: '-1' }]));
    const media = touch.ctx.matchMedia;
    touch.ctx.matchMedia = (q) => (/coarse/.test(q) ? { matches: true } : media(q));
    click(touch.doc, touch.doc.querySelector('.grid-empty__link'));
    await settle();
    out.focus.push(touch.doc.activeElement.id);
    out.person = look(await open('/?person=999999', 404));
    out.failed = look(await open('/?person=9001', 502));
    const broken = await open('/?genre=action', 502);
    out.broken = look(broken);
    const decade = await open('/?genre=action&decade=1910s');
    out.decade = [decade.url(), decade.calls.map((c) => c.url)];
    const late = load(ADMIN, '', '/?genre=action&decade=1910s', null);
    await settle();
    late.calls.filter((c) => c.url === '/api/watch/explore').forEach((c) => c.reject(error(502)));
    await settle();
    late.calls.filter((c) => c.url.includes('explore?'))[0].reject(error(400));
    await settle();
    out.late = [late.url(), late.calls.map((c) => c.url)];
    const listed = await open('/?genre=action&decade=1990s');
    out.listed = [listed.url(), listed.calls.length];
    return out;
  },

  // A card's preview does not stay over the sheet.
  async sheetOverPreview() {
    const p = await ready(ADMIN);
    let closed = 0;
    p.ctx.MMWatch.preview = { close() { closed++; } };
    p.doc.listeners.keydown.forEach((fn) => fn({ key: '/', preventDefault() {} }));
    return [closed, p.sheet.classList.contains('is-on')];
  },

  // Keys that belong to a composition: Safari's ends one with keyCode 229 and isComposing false.
  async composing() {
    const out = [];
    for (const own of [{ isComposing: true }, { keyCode: 229 }]) {
      const p = await ready(ADMIN);
      p.input.focus();
      await p.search('act');
      p.calls.length = 0;
      p.key('ArrowDown', own);
      const moved = p.doc.querySelectorAll('.is-picked').length;
      const held = [p.key('Escape', own), p.key('Enter', own)];
      await settle();
      out.push([moved, held, p.input.value, p.calls.length]);
      const c = await ready(ADMIN, '', '/?genre=action');
      c.fire('keydown', { key: 'Escape', preventDefault() {}, ...own });
      await settle();
      out.push(c.url());
    }
    return out;
  },

  // Any year chosen before the categories arrive stays chosen once they do.
  async anyYear() {
    const p = load(ADMIN, '', '/?genre=action&decade=1990s', null);
    const select = p.doc.querySelector('.explore-years__select');
    select.value = '';
    select.listeners.change.forEach((fn) => fn({}));
    p.calls.filter((c) => c.url === '/api/watch/explore').forEach((c) => c.resolve({ genres: GENRES, decades: DECADES }));
    await settle();
    return [select.value, p.url(), select.children.length];
  },

  // What the field says of its list: whether one shows, and which.
  async combobox() {
    const p = await ready(ADMIN);
    const said = () => [p.input.getAttribute('aria-expanded'), p.input.getAttribute('aria-controls'), !!p.$(p.input.getAttribute('aria-controls'))];
    const out = {};
    p.press();
    out.sheet = said();
    await p.search('act');
    out.suggestions = said();
    click(p.doc, p.doc.querySelector('.watch-suggestion--category'));
    await settle();
    out.category = said();
    await p.search('zzqx');
    await p.answer('/api/watch/search?', { items: [] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    out.nothing = said();
    // Titles found and no category named: no list.
    const q = await ready(ADMIN);
    await q.search('orchard');
    await q.answer('/api/watch/search?', { items: [LIB] });
    await q.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    out.titles = [q.input.getAttribute('aria-expanded'), q.input.getAttribute('aria-controls')];
    return out;
  },

  // What loads on a category's and a person's page is said, after what the page is.
  async spoken() {
    const p = await ready(ADMIN, '', '/?genre=action');
    await p.answer('explore?genre=action', { tmdb_configured: true, genre: GENRES[0], items: [TM], total: 5, next_page: 2 });
    p.grids[0].opts.say('1 loaded.');
    const out = [p.status.textContent];
    p.grids[0].opts.fetchPage(2);
    p.grids[0].opts.say('1 more loaded.');
    out.push(p.status.textContent);
    const q = await ready(ADMIN, '', '/?person=9001');
    await q.answer('person/9001', { tmdb_configured: true, person: MARA, items: [TM], total: 1, in_library: 0, next_page: null });
    q.grids[0].opts.say('1 loaded.');
    out.push(q.status.textContent);
    return out;
  },

  // A search typed over an open grid, then emptied: back in the grid's own entry, the bar still in use.
  async emptiedOverGrid() {
    const out = [];
    for (const how of ['cross', 'typed', 'escape']) {
      const p = await ready(ADMIN, '', '/?all=movies&sort=az');
      const { address } = p.ctx.MMWatch;
      let shown = 0;
      const title = p.doc.body.appendChild(p.doc.createElement('h1'));
      address.layer({ name: 'grid', depth: 10, params: ['all', 'sort'], read: (h) => (h.params.get('q') || h.params.get('genre') ? null : h.params.get('all')),
        open: () => { shown++; p.browse.hidden = true; title.focus(); }, close: () => {} });
      p.ctx.scrollY = 120;
      p.input.focus();
      await p.search('orchard');
      p.ctx.scrollY = 0;
      p.input.focus();
      if (how === 'typed') p.type('');
      else if (how === 'cross') click(p.doc, p.$('watch-search-clear'));
      else p.key('Escape');
      await settle();
      out.push([p.url(), p.tab.index, shown, p.input.value, p.doc.activeElement === p.input, p.ctx.scrollY, p.sheet.classList.contains('is-on')]);
    }
    return out;
  },

  // The step back from an emptied search is never made: a later Back leaves the focus where it was put since.
  async emptiedStepLost() {
    const p = await ready(ADMIN, '', '/?all=movies');
    p.ctx.MMWatch.address.layer({ name: 'grid', depth: 10, params: ['all', 'sort'], read: (h) => (h.params.get('q') ? null : h.params.get('all')), open: () => {}, close: () => {} });
    const other = p.doc.body.appendChild(p.doc.createElement('button'));
    p.input.focus();
    await p.search('orchard');
    const { go } = p.ctx.history;
    p.ctx.history.go = () => {};
    p.type('');
    p.wait(9000);
    p.ctx.history.go = go;
    other.focus();
    await p.back();
    const out = { url: p.url(), other: p.doc.activeElement === other, next: [] };
    // What is typed after one, or while one is still awaited, is searched for.
    for (const soon of [true, false]) {
      const q = await ready(ADMIN);
      await q.search('orchard');
      q.ctx.history.go = () => {};
      q.type('');
      if (!soon) q.wait(9000);
      q.type('lantern');
      q.key('Enter');
      await settle();
      out.next.push([q.url(), q.shown(), q.calls.filter((c) => c.url.includes('search?')).pop().url]);
    }
    return out;
  },

  // The step back from an emptied search takes long, and something is typed before it is made.
  async emptiedStepLate() {
    const out = [];
    for (const asked of [false, true]) {
      const p = await ready(ADMIN, '', '/?all=movies');
      p.ctx.MMWatch.address.layer({ name: 'grid', depth: 10, params: ['all', 'sort'], read: (h) => (h.params.get('q') ? null : h.params.get('all')), open: () => {}, close: () => {} });
      await p.search('orchard');
      const { go } = p.ctx.history;
      p.ctx.history.go = () => {};
      p.type('');
      p.wait(9000);
      p.type('lantern');
      if (asked) p.key('Enter');
      p.ctx.history.go = go;
      await p.back();
      p.wait(9000);
      await settle();
      out.push([p.input.value, p.url(), p.shown(), p.calls.filter((c) => c.url.includes('search?')).pop().url]);
    }
    return out;
  },

  // The step back from an emptied search is never made, and the person goes Back long after.
  async emptiedLongAgo() {
    const p = await ready(ADMIN, '', '/?all=movies');
    p.ctx.MMWatch.address.layer({ name: 'grid', depth: 10, params: ['all', 'sort'], read: (h) => (h.params.get('q') ? null : h.params.get('all')), open: () => {}, close: () => {} });
    await p.search('orchard');
    const { go } = p.ctx.history;
    p.ctx.history.go = () => {};
    p.type('');
    p.wait(9000);
    p.type('lantern');
    p.key('Enter');
    await settle();
    p.wait(10000);
    p.ctx.history.go = go;
    await p.back();
    p.wait(9000);
    await settle();
    return [p.url(), p.input.value, p.shown()];
  },

  // The search is emptied again while the step back of the first time is still to come.
  async emptiedTwice() {
    const out = [];
    for (const late of [false, true]) {
      const p = await ready(ADMIN, '', '/?all=movies');
      p.ctx.MMWatch.address.layer({ name: 'grid', depth: 10, params: ['all', 'sort'], read: (h) => (h.params.get('q') ? null : h.params.get('all')), open: () => {}, close: () => {} });
      await p.search('orchard');
      const { go } = p.ctx.history;
      let asked = 0;
      p.ctx.history.go = () => { asked++; };
      p.type('');
      if (late) p.wait(9000);
      p.type('lantern');
      p.type('');
      if (late) p.wait(9000);
      p.ctx.history.go = (by) => { asked++; go(by); };
      await p.back();
      p.wait(9000);
      await settle();
      out.push([asked, p.url(), p.input.value, p.shown()]);
    }
    return out;
  },

  // The step back from an emptied search is lost, and a category is opened before it is given up.
  async emptiedThenCategory() {
    const p = await ready(ADMIN);
    await p.search('orchard');
    p.ctx.history.go = () => {};
    p.type('');
    p.ctx.MMWatch.explore.openGenre('action', {}, null);
    p.type('lantern');
    p.key('Enter');
    await settle();
    return [p.url(), p.shown(), p.calls.filter((c) => c.url.includes('search?')).pop().url];
  },

  // The categories come in while the arrows stand on one of the first sheet's options: their place is held, and so is the highlight's.
  async redrawnUnderTheHighlight() {
    const p = load(ADMIN, '', null, null);
    p.press();
    p.input.focus();
    p.key('ArrowUp'); // the last there is
    const held = () => ['.watch-tile--skel', '.watch-person--skel', '.watch-tries'].map((s) => p.sheet.querySelectorAll(s).length);
    const before = [p.input.getAttribute('aria-activedescendant'), p.sheet.querySelectorAll('.watch-sheet__title').map((n) => n.textContent), held()];
    await p.answer('/api/watch/explore', { tmdb_configured: true, genres: GENRES, decades: DECADES });
    const picked = p.doc.querySelector('.is-picked');
    const after = [p.input.getAttribute('aria-activedescendant'), picked && p.sheet.contains(picked), held()];
    p.key('Enter');
    const entered = p.input.value;
    // They could not be had: nothing is held open for them.
    const q = load(ADMIN, '', null, null);
    q.press();
    q.calls.filter((c) => c.url === '/api/watch/explore').forEach((c) => c.reject(new Error('502')));
    await settle();
    return { before, after, entered, failed: q.sheet.querySelector('.watch-sheet__col--more').children.map((n) => n.className) };
  },

  // Categories that could not be had say so in their place, and Try again asks for them once more.
  async categoriesRetried() {
    const p = load(ADMIN, '', null, null);
    p.press();
    p.input.focus();
    p.calls.filter((c) => c.url === '/api/watch/explore').forEach((c) => c.reject(new Error('502')));
    await settle();
    const fail = p.sheet.querySelector('.results-fail');
    const retry = fail && fail.querySelector('button');
    const out = { line: fail && fail.children[0].textContent, option: retry && retry.getAttribute('role'), alert: fail && fail.getAttribute('role') };
    // Drawn again, as when the library empties under it and the sheet opens anew: the same line,
    // not a new one said again.
    p.doc.dispatchEvent({ type: 'mm:watch-total', detail: { total: 0 } });
    p.key('Escape');
    p.key('ArrowDown');
    p.calls.filter((c) => c.url === '/api/watch/explore' && !c.done).forEach((c) => { c.done = true; c.reject(new Error('502')); });
    await settle();
    out.kept = [p.sheet.classList.contains('is-on'), p.sheet.querySelector('.results-fail') === fail, fail.getAttribute('role')];
    // Under the chips, which the first arrow down lands on.
    p.$('watch-option-try-0').getBoundingClientRect = () => ({ top: 0, left: 0, width: 200, height: 40 });
    retry.getBoundingClientRect = () => ({ top: 100, left: 0, width: 200, height: 40 });
    p.key('ArrowDown');
    p.key('ArrowDown');
    out.reached = p.doc.querySelector('.is-picked') === retry;
    p.key('Enter');
    out.waiting = [p.sheet.querySelectorAll('.results-fail').length, p.sheet.querySelectorAll('.watch-tile--skel').length > 0];
    await p.answer('/api/watch/explore', { tmdb_configured: true, genres: GENRES, decades: DECADES });
    out.tiles = p.sheet.querySelectorAll('.watch-tile:not(.watch-tile--skel)').length > 0;
    return out;
  },

  // What the sheet holds a place for, from one visit to the next of one browser, then what it shows.
  async placeHeldForPeople() {
    const stored = {};
    const visit = async (reply) => {
      const p = load(ADMIN, '', null, null, { stored });
      p.press();
      p.input.focus();
      const titles = () => p.sheet.querySelectorAll('.watch-sheet__title').map((n) => n.textContent).includes('People in your library');
      const waiting = titles();
      if (reply) await p.answer('/api/watch/explore', { tmdb_configured: true, genres: GENRES, decades: DECADES, ...reply });
      else { p.calls.filter((c) => c.url === '/api/watch/explore').forEach((c) => c.reject(new Error('502'))); await settle(); }
      return [waiting, titles()];
    };
    const none = { people: [], library: { ready: true } };
    const some = { people: [{ person_id: 1, name: 'Mara', titles: 3 }], library: { ready: true } };
    const out = [];
    for (const reply of [null, { people: [], library: { ready: false } }, none, some, none, none]) out.push(await visit(reply));
    return out;
  },

  // The categories themselves could not be had: what was typed may name one, so it is not said to match nothing.
  async categoriesFailed() {
    const answerBoth = async (p, people) => {
      await p.answer('/api/watch/search?', { items: [] });
      await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [], people });
    };
    const fail = async (p) => {
      p.calls.filter((c) => c.url === '/api/watch/explore' && !c.done).forEach((c) => { c.done = true; c.reject(new Error('502')); });
      await settle();
    };
    const text = (p) => { const n = p.doc.querySelector('.results-fail span'); return n && n.textContent; };
    const p = load(ADMIN, '', null, null);
    await fail(p);
    await p.search('action');
    await answerBoth(p);
    await fail(p);
    const out = { text: text(p), line: p.line(), status: p.status.textContent };
    const retry = p.doc.querySelector('.results-fail button');
    if (!retry) return out;
    click(p.doc, retry);
    await settle();
    await answerBoth(p);
    await p.answer('/api/watch/explore', { tmdb_configured: true, genres: GENRES, decades: DECADES });
    out.asked = p.calls[p.calls.length - 1].url;
    await p.answer('explore?genre=action', { items: [TM] });
    out.titles = p.titles('.watch-card');
    // Somebody it does name stays on the page.
    const who = load(ADMIN, '', null, null);
    await fail(who);
    await who.search('mara');
    await answerBoth(who, [MARA]);
    await fail(who);
    out.person = [text(who), who.doc.querySelectorAll('.results-person').length];
    // One letter names no category.
    const one = load(ADMIN, '', null, null);
    await fail(one);
    await one.search('z');
    await answerBoth(one);
    await fail(one);
    out.one = [text(one), one.line()];
    return out;
  },

  // A link is opened before the categories are in: nothing that could move is on the page until it is known what stands there.
  async drawnOnceKnown() {
    const cats = (ready) => ({ tmdb_configured: true, genres: GENRES, decades: DECADES, library: { ready }, people: [] });
    const reply = (ready) => ({ tmdb_configured: true, genre: GENRES[0], items: [TM], total: 12, next_page: null, library: { ready } });
    const seen = (p) => ['.explore-filters', '.explore-grid'].map((s) => !p.doc.querySelector(s).classList.contains('is-unknown'));
    const note = (p) => { const n = p.doc.querySelector('.explore-gathering'); return n && !n.classList.contains('is-unknown'); };
    const known = async (p, payload) => { p.calls.filter((c) => c.url === '/api/watch/explore')[0].resolve(payload); await settle(); };
    const out = {};
    const p = load(ADMIN, '', '/?genre=action', null);
    out.order = p.doc.querySelector('.explore-filters').children.map((n) => n.getAttribute('aria-label') || 'Years');
    out.any = [seen(p)];
    await known(p, cats(false));
    out.any.push(seen(p));

    const facts = p.doc.querySelector('.explore-facts');
    out.room = [facts.textContent, facts.getAttribute('data-room')];
    // Drawn without it, the choice of where does not push the years aside later.
    const where = () => p.doc.querySelectorAll('.explore-seg').filter((n) => n.getAttribute('aria-label') === 'Where')[0];
    out.late = [where().hidden];
    await p.answer('explore?genre=action', reply(true));
    out.late.push(where().hidden);

    const held = load(ADMIN, '', '/?genre=action&where=library', null);
    out.library = [seen(held)];
    await known(held, cats(false));
    out.library.push(seen(held), note(held));
    // The first page says otherwise: the line goes and its place stays.
    await held.answer('where=library', reply(true));
    out.library.push(note(held));

    // The first page alone is enough to know; a later word does not push the grid down.
    const page = load(ADMIN, '', '/?genre=action&where=library', null);
    await page.answer('where=library', reply(true));
    out.page = [seen(page)];
    await known(page, cats(false));
    out.page.push(note(page), page.doc.querySelectorAll('.explore-seg').filter((n) => n.getAttribute('aria-label') === 'Where')[0].hidden);

    const failed = load(ADMIN, '', '/?genre=action&where=library', null);
    failed.calls.forEach((c) => c.reject(new Error('502')));
    await settle();
    out.failed = seen(failed);
    return out;
  },

  // A person who could not be had is asked for anew by the next try.
  async personAgain() {
    const p = await ready(ADMIN, '', '/?person=9001');
    p.calls[0].reject(new Error('502'));
    await settle();
    const again = p.grids[0].opts.fetchPage(1).catch(() => ({ cards: [] }));
    await p.answer('person/9001', { tmdb_configured: true, person: MARA, items: [TM], total: 1, in_library: 0, next_page: null });
    return [p.calls.length, (await again).cards.length > 0, p.doc.querySelector('.explore-title').textContent];
  },

  // Anywhere or in the library: in the address like the other choices, offered once the library is known, and what a link to it
  // says before.
  async where() {
    const cats = (ready) => ({ tmdb_configured: true, genres: GENRES, decades: DECADES, library: { ready, known: 40, total: 42 }, people: [] });
    const seg = (p) => p.doc.querySelectorAll('.explore-seg').filter((n) => n.getAttribute('aria-label') === 'Where')[0];
    const choose = (p, v) => click(p.doc, p.doc.querySelectorAll('.explore-seg__item').filter((b) => b.getAttribute('data-value') === v)[0]);
    const reply = (over) => ({ tmdb_configured: true, genre: GENRES[0], items: [TM], total: 12, next_page: null, library: { ready: true, titles: 12 }, ...over });
    const p = await ready(ADMIN, '', '/?genre=action', cats(true));
    const out = { shown: !seg(p).hidden && !seg(p).classList.contains('is-unknown') };
    choose(p, 'library');
    out.asked = p.calls[p.calls.length - 1].url;
    out.address = [p.url(), p.tab.entries.length];
    const held = () => p.doc.querySelector('.explore-grid').classList.contains('is-held');
    out.held = [held()];
    await p.answer('where=library', reply({ where: 'library' }));
    out.held.push(held());
    out.said = p.doc.querySelector('.explore-facts').textContent;
    choose(p, 'anywhere');
    out.anywhere = [p.calls[p.calls.length - 1].url, p.url()];
    const linked = await ready(ADMIN, '', '/?genre=action&where=library', cats(true));
    out.heldLinked = linked.doc.querySelector('.explore-grid').classList.contains('is-held');
    out.linked = [linked.calls[0].url, seg(linked).querySelectorAll('[aria-pressed="true"]').map((b) => b.textContent)];
    out.bogus = (await ready(ADMIN, '', '/?genre=action&where=moon', cats(true))).calls[0].url;
    const unready = await ready(ADMIN, '', '/?genre=action', cats(false));
    await unready.answer('explore?genre=action', reply({ library: { ready: false, titles: 0 } }));
    out.hidden = [seg(unready).hidden, unready.doc.querySelectorAll('.explore-gathering').length];
    const early = await ready(ADMIN, '', '/?genre=action&where=library', cats(false));
    await early.answer('where=library', reply({ where: 'library', library: { ready: false, titles: 3 } }));
    const note = early.doc.querySelector('.explore-gathering');
    out.early = [seg(early).hidden, !!note];
    click(early.doc, note.querySelector('button'));
    await settle();
    out.out = [early.url(), early.calls[early.calls.length - 1].url, early.doc.querySelector('.explore-gathering') === null || early.doc.querySelector('.explore-gathering').hidden];
    // Another search leaves it behind.
    p.type('o');
    const left = await ready(ADMIN, '', '/?genre=action&where=library', cats(true));
    left.type('o');
    out.left = left.url();
    return out;
  },

  // The people the library has most of: in the sheet, and those often in a category beside it when it is suggested alone.
  async libraryPeople() {
    const who = (n, titles) => ({ person_id: 9000 + n, name: 'Person ' + n, profile_url: null, titles });
    const people = [1, 2, 3, 4, 5, 6, 7].map((n) => who(n, 9 - n));
    const genres = [{ ...GENRES[0], actors: [who(1, 4), who(2, 3), who(3, 2)] }, { ...GENRES[1], actors: [] }];
    const p = await ready(ADMIN, '', null, { tmdb_configured: true, genres, decades: DECADES, people, library: { ready: true } });
    p.press();
    await settle();
    const tiles = () => p.sheet.querySelectorAll('.watch-person').map((n) => n.children[1].textContent);
    const out = { sheet: tiles(), heads: p.sheet.querySelectorAll('.watch-sheet__title').map((n) => n.textContent),
      first: p.sheet.querySelector('.watch-person').textContent, option: p.sheet.querySelector('.watch-person').getAttribute('role') };
    click(p.doc, p.$('watch-option-person-9001'));
    await settle();
    out.opened = [p.url(), p.doc.querySelector('.explore-title').textContent];
    const q = await ready(ADMIN, '', null, { tmdb_configured: true, genres, decades: DECADES, people, library: { ready: true } });
    q.type('action');
    out.alone = q.suggested();
    q.type('sci-fi');
    out.none = q.suggested().length;
    q.type('action');
    click(q.doc, q.doc.querySelectorAll('.watch-suggestion--person')[0]);
    await settle();
    out.actor = [q.url(), q.doc.querySelector('.explore-title').textContent];
    const bare = await ready(ADMIN);
    bare.press();
    await settle();
    out.bareTiles = bare.sheet.querySelectorAll('.watch-tiles').map((n) => [n.getAttribute('aria-label'), n.children.map((b) => b.id.slice(19))]);
    out.bare = bare.sheet.querySelectorAll('.watch-sheet__title').map((n) => n.textContent);
    return out;
  },

  // Tab out of the field: the rows take it, though the sheet had put them out of reach.
  async tabOut() {
    const out = [];
    for (const shift of [false, true]) {
      const p = await ready({ ...VIEWER, tmdb_configured: true });
      p.press();
      p.input.focus();
      const before = [p.browse.inert, p.browse.getAttribute('aria-hidden')];
      const held = p.key('Tab', { shiftKey: shift });
      out.push([before, held, [p.browse.inert, p.browse.getAttribute('aria-hidden')], p.sheet.classList.contains('is-on')]);
    }
    return out;
  },

  // A category opened while the rows are still fading behind what was typed: they go all the same.
  async pageDuringFade() {
    const p = await ready(ADMIN);
    const finish = withMotion(p);
    try {
      p.type('action');
      click(p.doc, p.doc.querySelector('.watch-suggestion--category'));
      p.timers.filter((t) => t.on && t.ms === 150).forEach((t) => { t.on = false; t.fn(); });
      const out = [p.shown(), p.browse.classList.contains('is-off')];
      finish();
      return out;
    } finally {
      delete Node.prototype.animate;
    }
  },

  // A search typed over a category or a person, then emptied: their page again, the bar still in use.
  async emptiedOverPage() {
    const out = [];
    for (const [at, how] of [['/?genre=action&sort=newest', 'cross'], ['/?genre=action&sort=newest', 'typed'], ['/?person=9001', 'escape']]) {
      const p = await ready(ADMIN, '', at);
      p.input.focus();
      await p.search('orchard');
      if (how === 'typed') p.type('');
      else if (how === 'cross') click(p.doc, p.$('watch-search-clear'));
      else p.key('Escape');
      await settle();
      out.push([p.url(), p.tab.index, p.grids.length, p.doc.querySelector('.explore') !== null, p.doc.activeElement === p.input]);
    }
    return out;
  },

  // Letters on their way to a word are waited for; the word itself is searched for as any other.
  async composition() {
    const step = (p, value, isComposing) => { p.input.value = value; p.input.listeners.input.forEach((fn) => fn({ isComposing })); };
    const waits = (p) => p.timers.filter((t) => t.on && t.ms !== 1000).map((t) => t.ms);
    const p = await ready(ADMIN);
    step(p, 'n', true);
    step(p, '日', true);
    const out = { during: waits(p), calls: p.calls.length };
    p.input.listeners.compositionend.forEach((fn) => fn({}));
    out.ended = waits(p);
    p.wait();
    await settle();
    out.asked = p.calls.map((c) => c.url);
    // A phone composes every word: a pause in one searches.
    const q = await ready(ADMIN);
    step(q, 'orch', true);
    q.wait();
    await settle();
    out.paused = q.calls.length;
    // Over once it was searched for, and once a category has taken its place: nothing more.
    q.input.listeners.compositionend.forEach((fn) => fn({}));
    out.searched = waits(q).length;
    step(q, 'action', true);
    click(q.doc, q.doc.querySelector('.watch-suggestion--category'));
    await settle();
    q.input.listeners.compositionend.forEach((fn) => fn({}));
    await settle();
    out.page = [q.url(), q.$('watch-search-token').hidden];
    return out;
  },

  // Behind the open sheet the page holds still, and the cross shuts it: the field is empty, and what it holds stays.
  async sheetHolds() {
    const p = await ready(ADMIN);
    const html = p.doc.documentElement;
    const cross = p.$('watch-search-clear');
    const state = () => [html.classList.contains('has-sheet'), p.sheet.classList.contains('is-on'), cross.getAttribute('aria-label')];
    const out = [state()];
    p.press();
    p.input.focus();
    out.push(state());
    click(p.doc, cross);
    await settle();
    out.push(state().concat(p.doc.activeElement === p.input));
    // Opened again by typing and emptying: as any other time.
    p.press();
    p.input.focus();
    p.type('a');
    out.push(state());
    click(p.doc, cross);
    await settle();
    out.push(state());
    return out;
  },

  // A menu opened from a preview over the sheet takes the focus from the field: the sheet stays
  // under it, in reach. Dropped from there with nowhere to go, the focus comes back to the field
  // (with a finger, the sheet goes instead); gone to anything else, the sheet goes.
  async sheetUnderPreviewMenu() {
    const run = async (coarse, away) => {
      const p = await ready(ADMIN);
      const media = p.ctx.matchMedia;
      p.ctx.matchMedia = (q) => (/coarse/.test(q) ? { matches: coarse } : media(q));
      const layer = p.doc.body.appendChild(build(p.doc, ['div', { class: 'pv-layer' },
        ['div', { class: 'watch-keep-menu pv-menu' }, ['button', { class: 'watch-keep-menu__item' }, 'Keep']]]));
      const other = p.doc.body.appendChild(build(p.doc, ['button', {}, 'Elsewhere']));
      const item = layer.querySelector('.watch-keep-menu__item');
      const inert = (n) => { for (let a = n; a; a = a.parentNode) if (a.inert) return true; return false; };
      const on = () => [p.doc.documentElement.classList.contains('has-sheet'), p.sheet.classList.contains('is-on'), p.doc.activeElement === p.input];
      p.press();
      p.input.focus();
      item.focus();
      p.input.listeners.blur.forEach((fn) => fn({}));
      await settle();
      const out = { menu: on().concat(inert(item)) };
      if (away) other.focus(); else p.doc.body.focus();
      (p.doc.listeners.focusout || []).forEach((fn) => fn({ target: item }));
      await settle();
      out.after = on();
      return out;
    };
    return { nowhere: await run(false, false), finger: await run(true, false), elsewhere: await run(false, true) };
  },

  // As Safari has it: the pressed Keep item takes no focus, the field has it back, then hands it to
  // the preview's Keep button, which the Keep takes away. The sheet stays, the focus back in the field.
  async sheetAfterSafariKeep() {
    const p = await ready(ADMIN);
    const layer = p.doc.body.appendChild(build(p.doc, ['div', { class: 'pv-layer' }, ['button', { class: 'pv__keep' }, 'Keep']]));
    const keep = layer.querySelector('.pv__keep');
    p.press();
    p.input.focus();
    keep.focus();
    p.input.listeners.blur.forEach((fn) => fn({ relatedTarget: keep }));
    keep.remove();
    p.doc.body.focus();
    await settle();
    return [p.doc.documentElement.classList.contains('has-sheet'), p.sheet.classList.contains('is-on'), p.doc.activeElement === p.input];
  },

  // With a finger, as WebKit has it: the pressed Keep item hands the focus back to the preview's Keep
  // button, which the Keep takes away. The sheet stays, the focus on the sheet and not the field (that
  // would raise the keyboard). A press outside, the focus dropped from the preview, still closes it.
  async sheetAfterTouchKeep() {
    const run = async (outside) => {
      const p = await ready(ADMIN);
      const media = p.ctx.matchMedia;
      p.ctx.matchMedia = (q) => (/coarse/.test(q) ? { matches: true } : media(q));
      const layer = p.doc.body.appendChild(build(p.doc, ['div', { class: 'pv-layer' },
        ['button', { class: 'pv__keep' }, 'Keep'],
        ['div', { class: 'watch-keep-menu pv-menu' }, ['button', { class: 'watch-keep-menu__item' }, '7 days']]]));
      const other = p.doc.body.appendChild(build(p.doc, ['div', {}, 'Elsewhere']));
      const keep = layer.querySelector('.pv__keep');
      const item = layer.querySelector('.watch-keep-menu__item');
      const focusout = (target) => (p.doc.listeners.focusout || []).forEach((fn) => fn({ target }));
      p.press();
      p.input.focus();
      item.focus();
      p.input.listeners.blur.forEach((fn) => fn({ relatedTarget: item }));
      await settle();
      (p.doc.listeners.pointerdown || []).forEach((fn) => fn({ target: outside ? other : item }));
      if (!outside) {
        keep.focus();
        focusout(item);
        keep.remove();
      }
      p.doc.body.focus();
      focusout(outside ? item : keep);
      await settle();
      return [p.doc.documentElement.classList.contains('has-sheet'), p.sheet.classList.contains('is-on'),
        p.doc.activeElement === p.input, p.doc.activeElement === p.sheet];
    };
    return { keep: await run(false), outside: await run(true) };
  },

  // The field's words change by fading the old ones out, then the new ones in; words changed again
  // before they were seen are never faded out as if they had been.
  async hintSwap() {
    const moving = [];
    Node.prototype.animate = function (frames, opts) {
      const a = { node: this, from: frames[0].opacity, opts, playState: 'running', currentTime: 0, cancel() { this.playState = 'idle'; } };
      moving.push(a);
      return a;
    };
    const out = {};
    try {
      let tick = null;
      const p = load(ADMIN, '', null, undefined, { still: false, every: (fn) => { tick = fn; return 1; } });
      await settle();
      const hint = () => p.$('watch-search-hint').textContent;
      const old = () => p.doc.querySelectorAll('.watch-search__ph.is-old').map((n) => n.textContent);
      const coming = () => moving.filter((a) => a.node === p.$('watch-search-hint') && a.playState === 'running');
      tick();
      out.first = { hint: hint(), old: old(), coming: coming().length };
      tick();
      out.again = { hint: hint(), old: old(), coming: coming().length };
      // Under way: the old words have gone and the new ones are half in.
      moving.forEach((a) => { if (a.node.classList.contains('is-old') && a.onfinish) a.onfinish(); });
      coming().forEach((a) => { a.currentTime = 200; });
      tick();
      out.later = { hint: hint(), old: old(), coming: coming().length };
    } finally {
      delete Node.prototype.animate;
    }
    Node.prototype.animate = function () { moving.push(this); return { playState: 'running', cancel() {} }; };
    try {
      moving.length = 0;
      const still = load(ADMIN);
      await settle();
      still.press();
      still.input.focus();
      await settle();
      out.reduced = { hint: still.$('watch-search-hint').textContent, old: still.doc.querySelectorAll('.is-old').length, moved: moving.length };
    } finally {
      delete Node.prototype.animate;
    }
    // A phone's field pressed open: its words wait unseen till it has grown (the CSS holds them
    // back while it is focused), and change unseen. The press alone: the browser focuses the field
    // only after it.
    Node.prototype.animate = function () { moving.push(this); return { playState: 'running', cancel() {} }; };
    try {
      moving.length = 0;
      const phone = load(ADMIN, '', null, undefined, { still: false, width: 390 });
      await settle();
      const look = phone.ctx.getComputedStyle;
      const growing = () => phone.doc.querySelector('.watch-search').classList.contains('is-focus');
      phone.ctx.getComputedStyle = (node) => (node === phone.$('watch-search-hint') && growing() ? { ...look(node), opacity: '0' } : look(node));
      phone.press();
      await settle();
      out.unseen = { hint: phone.$('watch-search-hint').textContent, old: phone.doc.querySelectorAll('.is-old').length, moved: moving.length };
    } finally {
      delete Node.prototype.animate;
    }
    return out;
  },

  // Only words that fit the field stand in it: the label, or one word of it, and the examples that fit.
  async hintFits() {
    const out = {};
    const width = { chars: 18 };
    const page = (data) => {
      let tick = null;
      Object.defineProperties(Node.prototype, {
        clientWidth: { configurable: true, get() { return width.chars; } },
        scrollWidth: { configurable: true, get() { return Math.max(width.chars, this.textContent.length); } },
      });
      const p = load(data, '', null, undefined, { still: false, every: (fn) => { tick = fn; return 1; } });
      return { p, tick: () => tick && tick(), hint: () => p.$('watch-search-hint').textContent };
    };
    try {
      const narrow = page(ADMIN);
      out.narrow = [narrow.hint()];
      width.chars = 40;
      narrow.p.fire('resize');
      out.narrow.push(narrow.hint());
      width.chars = 24;
      const rows = page(ADMIN);
      out.rows = [rows.hint()];
      for (let i = 0; i < 4; i++) { rows.tick(); out.rows.push(rows.hint()); }
    } finally {
      delete Node.prototype.clientWidth;
      delete Node.prototype.scrollWidth;
    }
    return out;
  },

  // TMDB is asked too much: said at once, asked again by itself or by a press, and never twice for one answer.
  async tooMany() {
    const busy = () => Object.assign(new Error('429'), { status: 429 });
    const out = {};
    const says = (p) => { const n = p.doc.querySelector('.grid-fail span'); return n && n.textContent; };
    const waits = (p) => p.timers.filter((t) => t.on).map((t) => t.ms);
    const last = async (p, err) => { p.calls[p.calls.length - 1].reject(err); await settle(); };
    const reply = { tmdb_configured: true, genre: GENRES[0], person: MARA, items: [TM, { ...TM, ref: 'tmdb-movie-10' }], total: 2, in_library: 0, next_page: null };
    for (const at of ['genre=action', 'person=9001']) {
      const p = await ready(ADMIN, '', '/?' + at);
      await last(p, busy());
      const got = out[at] = { first: [says(p), waits(p), p.calls.length] };
      p.wait();
      await last(p, busy());
      got.second = [says(p), waits(p), p.calls.length, p.grids.length];
      // Pressed while it waits: asked once.
      const again = p.doc.querySelector('.grid-fail__retry');
      again.focus();
      click(p.doc, again);
      got.pressed = [waits(p), p.calls.length];
      await last(p, busy());
      p.wait();
      p.calls[p.calls.length - 1].resolve(reply);
      await settle();
      got.done = [says(p), waits(p), p.grids[0].set.length, p.doc.querySelectorAll('.is-unknown').length];
      got.focus = p.doc.activeElement.className;
      // Left while it waits: not asked for any more.
      const left = await ready(ADMIN, '', '/?' + at);
      await last(left, busy());
      left.type('o');
      got.left = waits(left).filter((ms) => ms !== 200);
    }
    const f = await ready(ADMIN, '', '/?genre=action');
    await f.answer('explore?genre=action', reply);
    const choose = (v) => click(f.doc, f.doc.querySelectorAll('.explore-seg__item').filter((b) => b.getAttribute('data-value') === v)[0]);
    choose('movie');
    await last(f, busy());
    out.filter = [says(f), f.calls.length, waits(f)];
    choose('tv');
    out.changed = waits(f);
    await last(f, new Error('502'));
    out.broken = [says(f), f.calls.length, waits(f)];
    // It ends some time.
    const e = await ready(ADMIN, '', '/?genre=action');
    for (let i = 0; i < 6; i++) { await last(e, busy()); out.ended = [says(e), waits(e)]; e.wait(); await settle(); }
    out.times = e.calls.length;
    return out;
  },
};

function scrollTo(p, y) { p.ctx.scrollY = y; p.fire('scroll'); }

// Scrolled either way, over the rows or over See all, with the sheet or without.
scenarios.barStays = async () => {
  const out = [];
  for (const width of [768, 390]) {
    const p = await ready(ADMIN, '', null, undefined, { width });
    const bar = p.doc.querySelector('.wbar');
    const as = () => bar.className + ' ' + bar.children.map((n) => n.id || 'search');
    const first = as();
    const to = () => { [300, 298, 200, 600, 40, 0].forEach((y) => { scrollTo(p, y); out.push(as() === first); }); };
    to();
    p.$('watch-page').appendChild(build(p.doc, ['section', { id: 'watch-all' }]));
    p.mutate();
    to();
    p.press();
    to();
  }
  return out;
};
scenarios.barOrder = async () => {
  const kids = (p) => p.doc.querySelector('.wbar').children.map((n) => n.id || 'search').filter((id) => id !== 'watch-search-status' && id !== 'watch-search-mode');
  const out = [1280, 768, 390].map((width) => kids(load(ADMIN, '', null, undefined, { width })));
  const p = load(ADMIN, '', null, undefined, { width: 390 });
  p.input.focus();
  p.ctx.innerWidth = 1280;
  p.fire('width');
  return { out, back: kids(p), focused: p.doc.activeElement === p.input };
};
// A keyboard shortens what is seen of the page and can push it down.
scenarios.barSeen = async () => {
  const on = {};
  const seen = { height: 844, offsetTop: 0, addEventListener: (type, fn) => { on[type] = fn; } };
  const set = {};
  await ready(ADMIN, '', null, undefined, { width: 390, visualViewport: seen, set });
  const first = { ...set };
  seen.height = 500.4; on.resize();
  seen.offsetTop = 120.2; on.scroll();
  return { first, typing: { ...set } };
};
scenarios.barCovers = async () => {
  const p = await ready(ADMIN, '', null, undefined, { width: 768 });
  p.doc.querySelector('.wbar').getBoundingClientRect = () => ({ top: 0, bottom: 52 });
  p.ctx.getComputedStyle = () => ({ display: 'flex', paddingBottom: '0px', getPropertyValue: () => '' });
  return [0, 400].map((y) => { scrollTo(p, y); return p.ctx.MMWatch.core.clearArea().top; });
};
// Between the brand and the meter, whatever size their words are.
async function between(width) {
  const observed = [];
  const p = await ready(ADMIN, '', null, undefined, { width, observed });
  const bar = p.doc.querySelector('.wbar');
  const set = {};
  bar.style.setProperty = (name, value) => { set[name] = value; };
  const at = (end, meter) => {
    Object.defineProperty(p.$('brand'), 'offsetLeft', { value: 150, configurable: true });
    Object.defineProperty(p.$('brand'), 'offsetWidth', { value: end - 150, configurable: true });
    Object.defineProperty(p.$('end'), 'offsetLeft', { value: meter, configurable: true });
    observed.forEach((fn) => fn());
    return [set['--l'], set['--r'], bar.classList.contains('is-tight')];
  };
  const out = [at(310, 880), at(520, 640)];
  // The room the meter's words leave does not bring them back.
  out.push(at(520, 800));
  at(310, 880);
  p.fire('resize');
  out.push([bar.classList.contains('is-tight')]);
  return out;
}
// The bar's padding moves the islands (the safe-area insets arrive late): it is watched.
scenarios.barPaddingWatched = async () => {
  const observed = [];
  const p = await ready(ADMIN, '', null, undefined, { width: 874, observed });
  return observed.nodes.includes(p.doc.querySelector('.wbar'));
};
// The meter's room changes inside an island that may not, and the Downloads control beside it says when it takes it.
scenarios.meterRoomWatched = async () => {
  const observed = [];
  const mutated = [];
  const p = await ready(ADMIN, '', null, undefined, { width: 390, observed, mutated });
  return [observed.nodes.includes(p.$('meter')), (mutated.nodes || []).includes(p.$('chip'))];
};
// The field is drawn only once its room is measured, and from the first measuring on.
scenarios.barFit = async () => {
  const p = load(ADMIN, '', null, undefined, { width: 1280, observed: [] });
  return p.doc.querySelector('.wbar').classList.contains('is-fit');
};
scenarios.barBetween = async () => ({ wide: await between(1280), tablet: await between(768) });
// On a phone a figure cut short would say another one.
scenarios.barCutFigure = async () => {
  const at = (needs, has, alone = needs) => {
    const observed = [];
    const p = load(ADMIN, '', null, undefined, { width: 320, observed });
    const free = p.$('meter').appendChild(build(p.doc, ['span', { class: 'space-meter__free' }, '278 GB']));
    const bar = p.doc.querySelector('.wbar');
    Object.defineProperty(free, 'scrollWidth', { get: () => (bar.classList.contains('is-snug') ? alone : needs) });
    Object.defineProperty(free, 'clientWidth', { value: has });
    observed.forEach((fn) => fn());
    return ['is-snug', 'is-tight'].map((name) => bar.classList.contains(name));
  };
  return { fits: at(90, 90), figureFits: at(90, 60, 58), neither: at(90, 20, 58) };
};
// What the meter's words need, as the page is turned and as they change.
scenarios.barRefits = async () => {
  const start = (width) => {
    const observed = [];
    const p = load(ADMIN, '', null, undefined, { width, observed });
    const at = { needs: 90, has: 90 };
    const free = p.$('meter').appendChild(build(p.doc, ['span', { class: 'space-meter__free' }, '278 GB']));
    Object.defineProperty(free, 'scrollWidth', { get: () => at.needs });
    Object.defineProperty(free, 'clientWidth', { get: () => at.has });
    Object.defineProperty(p.$('brand'), 'offsetWidth', { value: 100 });
    Object.defineProperty(p.$('end'), 'offsetLeft', { value: 600 });
    const look = () => ['is-snug', 'is-tight'].map((name) => p.doc.querySelector('.wbar').classList.contains(name));
    observed.forEach((fn) => fn());
    return { p, at, look };
  };
  const turned = start(844);
  const out = { wide: turned.look() };
  // WebKit tells of the new size before it says the page is a phone's.
  turned.at.has = 20;
  turned.p.fire('resize');
  turned.p.ctx.innerWidth = 390;
  turned.p.fire('width');
  out.upright = turned.look();
  turned.at.has = 90;
  turned.p.fire('resize');
  turned.p.ctx.innerWidth = 844;
  turned.p.fire('width');
  out.sideways = turned.look();
  const words = start(320);
  words.at.needs = 120;
  words.p.mutate();
  out.grown = words.look();
  words.at.needs = 80;
  words.p.mutate();
  out.shorter = words.look();
  return out;
};
// Escape in an empty field, on a desk and on a phone, over a category's page (its name in the field
// keeps the sheet off) and over the rows with the sheet on: each press, whether the field took it,
// where the focus is, and whether the field and the sheet are open. Then a letter on the phone.
scenarios.escapeInEmptyField = async () => {
  const out = {};
  for (const [name, width, at] of [['deskPage', 1280, '/?genre=action&sort=newest'], ['phonePage', 390, '/?genre=action&sort=newest'], ['deskSheet', 1280, null], ['phoneSheet', 390, null]]) {
    const p = await ready(ADMIN, '', at, undefined, { width });
    const box = p.doc.querySelector('.watch-search');
    if (!at) p.press();
    p.input.focus();
    await settle();
    const seen = () => [p.doc.activeElement === p.input, box.classList.contains('is-focus'), p.sheet.classList.contains('is-on')];
    const before = seen();
    const first = [p.key('Escape'), ...seen()];
    const second = [p.key('Escape'), ...seen()];
    p.key('a');
    out[name] = { before, first, second, typed: seen() };
  }
  return out;
};
// "/" finds the field where the page stands, unless the bar has gone with it.
scenarios.slashKeepsThePlace = async () => {
  const at = async (top) => {
    const p = await ready(ADMIN);
    p.ctx.scrollY = 400;
    p.doc.querySelector('.watch-search').getBoundingClientRect = () => ({ top, right: 0, left: 0 });
    p.doc.listeners.keydown.forEach((fn) => fn({ key: '/', preventDefault() {} }));
    return [p.ctx.scrollY, p.doc.activeElement === p.input];
  };
  return { sticky: await at(6), gone: await at(-380) };
};

// Motion on: every move runs until finish() ends it.
function withMotion(p) {
  const live = [];
  p.ctx.matchMedia = () => ({ matches: false });
  Node.prototype.animate = function () { const a = { playState: 'running', cancel() {} }; live.push(a); return a; };
  return () => live.splice(0).forEach((a) => a.onfinish && a.onfinish());
}

// ── Ask AI ──

// While the month's cap is spent, the hint says answers are paused, not that Return asks.
scenarios.askPausedHint = async () => {
  const p = await asking({ resumes: '1 January' });
  p.type(Q);
  return p.field().mode;
};

const ASSIST = { account: 'a1', available: true, tonight: true, history: true, records: true, recent: ['heist', 'tessera'], personal: true, phrases: ['a heist that goes wrong, gently', 'more by Ilse'], left: 20, auto: true };
const Q = 'a gentle heist films';
const HELD = { ref: 'tmdb-movie-1', library_ref: 'movie-1', in_library: true, kind: 'movie', title: 'Nine Locks', year: 2021, minutes: 104, reason: 'The vault opens first time.', href: '/watch/movie/1', play_href: '/watch/play/1', poster_url: '/api/poster/1', download_state: null };
const OTHER = { ref: 'tmdb-movie-2', library_ref: null, in_library: false, kind: 'movie', title: '<b>Thunder</b>', year: 2023, minutes: 60, reason: '<img src=x onerror=alert(1)>', href: 'javascript:alert(1)', play_href: null, poster_url: '//evil.test/p.jpg', download_state: null };
const ANSWER = { status: 'done', owned: [HELD], others: [OTHER], chips: ['Funnier', 'Newer'], instead: [] };

/* A page with an AI. *more* changes what it knows. */
async function asking(more, opts, opened, at) {
  const { view, page, ...rest } = opts || {};
  const assist = { ...ASSIST, ...more };
  const p = load({ ...ADMIN, ...page, view: view || 'rows' }, opened, at, undefined, { assist, ...rest });
  await settle();
  p.assist = assist;
  // What the AI said: the field's own mode is read out apart, and checked through p.field().
  p.said = () => p.doc.querySelectorAll('.sr-only').filter((n) => n.getAttribute('role') === 'status' && n.id !== 'watch-search-mode').map((n) => n.textContent).join();
  // The field as the AI's: its ring, the pill and what is said of it.
  p.field = () => {
    const pill = p.$('watch-search-ai');
    return {
      ai: p.doc.querySelector('.watch-search').classList.contains('is-ai'),
      tab: pill.tabIndex, hidden: pill.getAttribute('aria-hidden'),
      described: p.input.getAttribute('aria-describedby'), mode: p.$('watch-search-mode').textContent,
    };
  };
  // Return would ask: the row that asks, or the field turned the AI's.
  p.offered = () => p.head() !== null || p.field().ai;
  p.fail = async (urlPart, error, data, status = 429) => {
    p.calls.filter((c) => c.url.includes(urlPart) && !c.done).forEach((c) => { c.done = true; c.reject({ error, status, data: data || {} }); });
    await settle();
  };
  p.reply = async (method, urlPart, payload) => {
    p.calls.filter((c) => (c.method || 'GET') === method && c.url.includes(urlPart) && !c.done).forEach((c) => { c.done = true; c.resolve(payload); });
    await settle();
  };
  p.sent = (urlPart) => p.calls.filter((c) => c.url.includes(urlPart)).map((c) => [c.method || 'GET', c.url.replace('/api/search/assist', ''), c.body]);
  p.ask = async (q) => { p.type(q); p.key('Enter'); await settle(); };
  // The heading of the answer's place, or the one line said in its stead: what it is, then the line under it.
  p.head = () => {
    const n = p.doc.querySelector('.ask__row, .ask__off');
    if (!n || n.closest('.ask').hidden !== false) return null;
    if (n.classList.contains('ask__off')) return n.querySelector('.ask__off-words').children.map((c) => c.textContent).join(' | ');
    return [n.querySelector('.ask__title'), n.querySelector('.ask__line')].map((c) => c.textContent).join(' | ');
  };
  p.kicker = () => { const n = p.doc.querySelector('.ask__kicker'); return n && n.textContent; };
  p.cards = () => p.doc.querySelectorAll('.ask .watch-card__title').map((n) => n.textContent);
  p.card = (ref) => p.doc.querySelectorAll('.ask .watch-card__link').find((n) => n.getAttribute('data-title-ref') === ref);
  p.poll = async (payload) => { p.wait(1200); await settle(); await p.reply('GET', '/runs/', payload); };
  return p;
}

scenarios.askOffered = async () => {
  const p = await asking();
  const out = {};
  p.type('two words'); out.two = [p.head(), p.field()];
  p.type(Q); out.three = [p.head(), p.field()];
  p.wait(); await settle();
  out.searched = p.calls.map((c) => c.url.split('?')[0]);
  p.type('two words'); out.less = [p.head(), p.field()];
  // Of "like <title>" the AI is asked as its own row, and the field stays as it is.
  p.type('something like nine locks'); out.like = p.field().ai;
  const without = await asking({ available: false });
  without.type(Q); out.without = [without.head(), without.field().ai];
  // Return asks, and so does the pill.
  const r = await asking();
  r.type(Q); r.key('Enter'); await settle();
  out.enter = r.sent('/ask').map((c) => c[2].q);
  const b = await asking();
  b.type(Q); click(b.doc, b.$('watch-search-ai')); await settle();
  out.pill = b.sent('/ask').map((c) => c[2].q);
  return out;
};

scenarios.askStatusWithNoMatches = async () => {
  const p = await asking();
  const status = () => [p.$('watch-search-status').textContent, p.said()];
  await p.ask(Q);
  await p.answer('/api/watch/search?', { items: [] });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
  const out = { sent: status() };
  await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
  await p.poll(ANSWER);
  out.answered = status();
  return out;
};

scenarios.askAnswered = async () => {
  const p = await asking();
  await p.ask(Q);
  const out = { sent: p.sent('/ask'), search: p.calls.filter((c) => c.url.includes('/watch/search?')).length, thinking: p.head(), busy: p.doc.querySelector('.ask').getAttribute('aria-busy') };
  await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
  await p.poll({ status: 'running', run_id: 7 });
  await p.poll(ANSWER);
  out.head = p.head();
  const links = p.doc.querySelectorAll('.ask .watch-card__link');
  out.titles = links.map((n) => [n.querySelector('.watch-card__title').textContent, n.querySelector('.watch-card__sub').textContent, n.getAttribute('data-ai-why')]);
  out.markup = links.map((n) => n.querySelector('.watch-card__title').children.filter((c) => !c.classList.contains('watch-card__spark') && (!c.classList.contains('watch-card__word') || c.children.length)).length);
  out.links = links.map((n) => [n.getAttribute('data-title-ref'), n.href, n.querySelectorAll('img').length]);
  out.marked = links.map((n) => n.querySelector('.watch-card__spark') ? n.querySelectorAll('.sr-only').map((s) => s.textContent) : []);
  out.said = p.said();
  out.recorded = p.sent('/searches');
  p.key('Enter'); await settle();
  out.asksAgain = p.sent('/ask').length;
  return out;
};

scenarios.askNewer = async () => {
  const p = await asking();
  await p.ask(Q);
  await p.ask('much newer heist films');
  const out = { waitsForOld: p.sent('/ask').length };
  // The old one's run is only now known: it is stopped before the new one is asked.
  await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
  out.stopped = p.sent('/runs/');
  await p.reply('DELETE', '/runs/7', {});
  out.asked = p.sent('/ask').map((c) => c[2].q);
  await p.fail('/ask', 'stopping', {}, 409);
  out.stopping = p.head();
  p.wait(1500); await settle();
  await p.reply('POST', '/ask', { status: 'running', run_id: 8 });
  await p.poll(ANSWER);
  out.head = p.head();
  // Back at the old question it is offered again, not answered by the other's titles.
  p.type(Q); out.old = [p.head(), p.cards().length, p.field().ai];
  return out;
};

scenarios.askStop = async () => {
  const p = await asking();
  await p.ask(Q);
  await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
  click(p.doc, p.doc.querySelector('.ask__stop')); await settle();
  const out = { sent: p.sent('/runs/7'), head: p.head() };
  p.wait(); await settle();
  out.polls = p.sent('/runs/').filter((c) => c[0] === 'GET').length;
  // Stopped before the server has said which run it is.
  const early = await asking();
  await early.ask(Q);
  click(early.doc, early.doc.querySelector('.ask__stop')); await settle();
  await early.reply('POST', '/ask', { status: 'running', run_id: 9 });
  out.early = [early.head(), early.sent('/runs/9').map((c) => c[0])];
  const late = await asking();
  await late.ask(Q);
  click(late.doc, late.doc.querySelector('.ask__stop')); await settle();
  await late.reply('POST', '/ask', ANSWER);
  out.late = late.head();
  return out;
};

scenarios.askSurvives = async () => {
  const p = await asking();
  await p.ask(Q);
  await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
  click(p.doc, p.$('watch-search-clear')); await settle(); await settle();
  const out = { closed: [p.input.value, p.head()] };
  await p.poll(ANSWER);
  out.still = p.head();
  p.type(Q);
  out.again = [p.head(), p.sent('/ask').length];
  // Esc stops what is thinking first, and only then clears.
  const e = await asking();
  await e.ask(Q);
  await e.reply('POST', '/ask', { status: 'running', run_id: 7 });
  e.key('Escape'); await settle();
  out.esc = [e.input.value, e.head(), e.sent('/runs/7').map((c) => c[0])];
  e.key('Escape'); await settle();
  out.esc.push(e.input.value);
  return out;
};

scenarios.askReloaded = async () => {
  const session = {};
  const at = '/?q=' + Q.replace(/ /g, '+');
  const before = await asking({}, { session });
  await before.ask(Q);
  await before.reply('POST', '/ask', { status: 'running', run_id: 7 });
  const p = await asking({}, { session }, Q, at);
  const out = { mine: p.sent('/ask').map((c) => c[2].q), recorded: p.sent('/searches').length };
  const other = await asking({}, {}, Q, at);
  out.link = [other.sent('/ask').length, other.head(), other.field().ai];
  // One left going by the page before gives way; one of another tab is not touched.
  const left = await asking({}, { session });
  await left.ask('newer heist films altogether');
  await left.fail('/ask', 'running', { run_id: 7 }, 409);
  out.left = left.sent('/runs/').map((c) => c[0] + c[1]);
  const tab = await asking();
  await tab.ask(Q);
  await tab.fail('/ask', 'running', { run_id: 8 }, 409);
  out.tab = [tab.sent('/runs/').length, tab.head(), tab.doc.querySelector('.ask__off .chip').textContent];
  click(tab.doc, tab.doc.querySelector('.ask__off .chip')); await settle();
  await tab.reply('DELETE', '/runs/8', {});
  out.taken = tab.sent('/ask').length;
  return out;
};

// "Stop it and ask this", while the other question is being stopped.
scenarios.askTakeover = async () => {
  const taking = async () => {
    const p = await asking();
    await p.ask(Q);
    await p.fail('/ask', 'running', { run_id: 8 }, 409);
    click(p.doc, p.doc.querySelector('.ask__off .chip')); await settle();
    return p;
  };
  const asked = (p) => p.sent('/ask').map((c) => c[2].q);
  const stopped = await taking();
  click(stopped.doc, stopped.doc.querySelector('.ask__stop')); await settle();
  const out = { stop: stopped.head() };
  await stopped.reply('DELETE', '/runs/8', {});
  out.stopped = [asked(stopped), stopped.head()];
  const twice = await taking();
  click(twice.doc, twice.doc.querySelector('.ask__stop')); await settle();
  twice.key('Enter'); await settle();
  await twice.reply('DELETE', '/runs/8', {});
  out.twice = asked(twice).length;
  // Another is asked meanwhile: the stop is answered before it is sent, or long after.
  const other = async (late) => {
    const p = await taking();
    await p.ask('much newer heist films');
    if (late) { p.wait(8000); await settle(); }
    else await p.reply('DELETE', '/runs/8', {});
    await p.reply('POST', '/ask', { status: 'running', run_id: 9 });
    if (late) await p.reply('DELETE', '/runs/8', {});
    return [asked(p), p.head(), p.sent('/runs/9').map((c) => c[0])];
  };
  out.other = [await other(false), await other(true)];
  return out;
};

// Asked again, or another asked, straight after Stop.
scenarios.askAfterStop = async () => {
  const after = async (next, order) => {
    const p = await asking();
    await p.ask(Q);
    const run = () => p.reply('POST', '/ask', { status: 'running', run_id: 7 });
    if (order !== 'unknown') await run();
    click(p.doc, p.doc.querySelector('.ask__stop')); await settle();
    await p.ask(next);
    const waits = [p.sent('/ask').length];
    if (order === 'unknown') await run();
    waits.push(p.sent('/ask').length);
    if (order === 'hung') { p.wait(8000); await settle(); }
    else await p.reply('DELETE', '/runs/7', {});
    waits.push(p.sent('/ask').length);
    await p.reply('POST', '/ask', { status: 'running', run_id: 8 });
    if (order === 'hung') await p.reply('DELETE', '/runs/7', {});
    await p.poll(ANSWER);
    return [waits, p.head(), p.sent('/runs/').filter((c) => c[0] === 'DELETE').map((c) => c[1])];
  };
  return {
    same: [await after(Q, 'known'), await after(Q, 'unknown'), await after(Q, 'hung')],
    other: [await after('much newer heist films', 'known'), await after('much newer heist films', 'unknown')],
  };
};

// The next person in the same tab.
scenarios.askNextPerson = async () => {
  const session = {};
  const at = '/?q=' + Q.replace(/ /g, '+');
  const amy = await asking({}, { session });
  amy.ctx.MMWatch.search.like('movie-1', 'Nine Locks', ''); await settle();
  await amy.reply('POST', '/like', ANSWER);
  await amy.ask(Q);
  await amy.reply('POST', '/ask', { status: 'running', run_id: 7 });
  const carl = await asking({ account: 'c3' }, { session: { ...session } });
  await carl.ask('heist films of his own');
  await carl.fail('/ask', 'running', { run_id: 7 }, 409);
  const bob = await asking({ account: 'b2' }, { session }, Q, at);
  const out = { asked: bob.sent('/ask').length, recorded: bob.sent('/searches').length, head: bob.head(), field: bob.field().ai };
  const like = await asking({ account: 'b2' }, { session }, '', '/?like=movie-1');
  out.like = [like.sent('/like').length, like.url()];
  await bob.ask('heist films of his own');
  out.runs = carl.sent('/runs/').length;
  const held = JSON.stringify(session);
  out.kept = held.includes(Q) || held.includes('Nine Locks');
  // Signed out.
  const gone = { 'mm.watch.ask': 'x', other: 'y' };
  vm.runInNewContext(fs.readFileSync(path.join(JS, '../signed-out.js'), 'utf8'), { window: { sessionStorage: { removeItem: (k) => { delete gone[k]; } } } });
  out.signedOut = Object.keys(gone);
  return out;
};

scenarios.askNoTitle = async () => {
  const p = await asking();
  await p.search(Q);
  await p.answer('/api/watch/search?', { items: [] });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
  const out = { status: p.status.textContent };
  await p.ask(Q);
  await p.answer('/api/watch/search?', { items: [] });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
  out.asked = p.status.textContent;
  return out;
};

scenarios.askFocus = async () => {
  const p = await asking();
  await p.ask(Q);
  await p.reply('POST', '/ask', ANSWER);
  p.card(OTHER.ref).focus();
  p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:title-changed', { detail: { ref: OTHER.ref, download_state: 'queued', download_pct: null } }));
  await settle();
  const active = p.doc.activeElement;
  return { ref: active.getAttribute('data-title-ref'), there: p.doc.body.contains(active), badge: active.querySelector('.watch-badge--state').textContent };
};

scenarios.askForgotten = async () => {
  const session = {};
  const p = await asking({}, { session });
  await p.ask(Q);
  await p.reply('POST', '/ask', ANSWER);
  p.key('Escape'); await settle();
  p.press(); await settle();
  click(p.doc, p.doc.getElementById('watch-option-clear-recent')); await settle();
  await p.reply('DELETE', '/searches', {});
  p.type(Q);
  const out = { head: p.head(), field: p.field().ai, kept: JSON.stringify(session).includes(Q) };
  const next = await asking({}, { session }, Q, '/?q=' + Q.replace(/ /g, '+'));
  out.asked = next.sent('/ask').length;
  return out;
};

// Back brings the page as it was left, while the searches were cleared on another.
scenarios.askRestored = async () => {
  const session = {};
  const p = await asking({}, { session });
  await p.ask(Q);
  await p.reply('POST', '/ask', ANSWER);
  Object.assign(p.assist, { recent: [], personal: false, phrases: [] });
  delete session['mm.watch.ask'];
  p.fire('pageshow', { persisted: true }); await settle();
  const out = { head: p.head() };
  p.key('Escape'); await settle();
  p.press(); await settle();
  out.tries = p.sheet.querySelectorAll('.watch-try').filter(isTry).map((n) => n.textContent);
  // Another person's now.
  const other = await asking({}, { session: {} });
  await other.ask(Q);
  await other.reply('POST', '/ask', ANSWER);
  other.assist.account = 'b2';
  other.fire('pageshow', { persisted: true }); await settle();
  out.other = [other.gone, other.head()];
  // A page shown for the first time asks nothing twice.
  const first = await asking();
  await first.ask(Q);
  await first.reply('POST', '/ask', ANSWER);
  first.fire('pageshow', { persisted: false }); await settle();
  out.first = first.head();
  return out;
};

// Another person signs in in another tab while this page stands open.
scenarios.askOtherTab = async () => {
  const open = async () => {
    const session = {};
    const p = await asking({}, { session }, '', '/?view=rows');
    await p.ask(Q);
    await p.reply('POST', '/ask', ANSWER);
    p.assist.account = 'b2';
    p.assist.recent = [];
    return p;
  };
  const left = (p) => [p.gone, p.input.value, JSON.stringify(p.session).includes(Q)];
  const seen = await open();
  seen.doc.visibilityState = 'hidden';
  (seen.doc.listeners.visibilitychange || []).forEach((fn) => fn({})); await settle();
  const out = { hidden: seen.gone.slice() };
  seen.doc.visibilityState = 'visible';
  (seen.doc.listeners.visibilitychange || []).forEach((fn) => fn({})); await settle();
  out.visible = left(seen);
  const focused = await open();
  focused.fire('focus'); await settle();
  out.focused = left(focused);
  const opened = await open();
  opened.key('Escape'); await settle();
  opened.press(); await settle();
  out.opened = left(opened);
  out.sheet = opened.sheet.querySelectorAll('.watch-recent .watch-try').length;
  // The server says so first.
  const refused = async (act) => {
    const p = await open();
    const before = p.calls.length;
    await act(p);
    const sent = p.calls.slice(before).filter((c) => c.url.includes('assist/'));
    const asked = sent.map((c) => [c.method, c.url.replace('/api/search/assist', ''), c.opts && c.opts.headers]);
    sent.forEach((c) => c.reject({ error: 'other_account', status: 409, data: {} }));
    await settle();
    return [asked, left(p)];
  };
  out.record = await refused(async (p) => { p.input.value = 'a word'; p.key('Enter'); await settle(); });
  out.ask = await refused((p) => p.ask('another few heist films'));
  out.like = await refused(async (p) => { p.ctx.MMWatch.search.like('movie-1', 'Nine Locks', ''); await settle(); });
  const same = await asking();
  same.fire('focus'); await settle();
  out.same = same.gone;
  return out;
};

// Words that came with the address are nobody's of this page.
scenarios.askArrived = async () => {
  const said = (p) => p.sent('/searches').filter((c) => c[0] === 'POST').map((c) => c[2].q);
  const follow = async (p) => {
    await p.answer('/api/watch/search?', { items: [TOP, LIB] });
    click(p.doc, p.doc.querySelector('.watch-card__link')); await settle();
  };
  const p = await asking({}, {}, 'orchard', '/?q=orchard');
  await follow(p);
  const out = { arrived: said(p) };
  await p.search('salt');
  await follow(p);
  out.typed = said(p);
  const entered = await asking({}, {}, 'orchard', '/?q=orchard');
  entered.key('Enter'); await settle();
  out.entered = said(entered);
  return out;
};

scenarios.askPicked = async () => {
  const said = (p) => p.sent('/searches').filter((c) => c[0] === 'POST').map((c) => c[2].q);
  const pick = async (words) => {
    const p = await asking();
    await p.search(words);
    await p.answer('/api/watch/search?', { items: [TOP, LIB] });
    click(p.doc, p.doc.querySelector('.watch-card__link')); await settle();
    return said(p);
  };
  return { start: await pick('orch'), middle: await pick('keep'), within: await pick('rchard'), other: await pick('salt') };
};

scenarios.askLibrary = async () => {
  const p = await asking({}, {}, '', '/?all=library');
  const out = { can: p.ctx.MMWatch.search.canLike('movie-1') };
  p.ctx.MMWatch.search.like('movie-1', 'Nine Locks', ''); await settle();
  out.page = [p.url(), p.head(), p.shown()];
  return out;
};

scenarios.askStatus = async () => {
  const p = await asking();
  await p.ask(Q);
  const said = p.doc.querySelectorAll('.sr-only').filter((n) => n.getAttribute('role') === 'status');
  return { text: said.map((n) => n.textContent), busy: said.map((n) => !!n.closest('[aria-busy]')) };
};

// Whether Return on a new wish asks the AI for it.
async function returnAsks(p) {
  const before = p.sent('/ask').length;
  p.type(Q + ' too'); p.key('Enter'); await settle();
  return p.sent('/ask').length > before;
}

scenarios.askRefused = async () => {
  const say = async (error, data, status) => {
    const p = await asking();
    await p.ask(Q);
    await p.fail('/ask', error, data, status);
    const again = p.doc.querySelector('.ask__off .chip');
    const head = p.head();
    return { head, again: again && again.textContent, offered: await returnAsks(p) };
  };
  const p = await asking();
  await p.ask(Q);
  await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
  await p.poll({ status: 'failed', run_id: 7 });
  const failed = p.head();
  click(p.doc, p.doc.querySelector('.ask__off .chip')); await settle();
  const local = new Date(); local.setHours(24, 0, 0, 0);
  return {
    limit: await say('limit', { limit: 12, resets_at: local.toISOString() }),
    one: await say('limit', { limit: 1 }),
    noNumber: await say('limit', {}),
    zero: await say('limit', { limit: 0 }),
    everyone: await say('limit_everyone', { limit: 40, resets_at: local.toISOString() }),
    everyoneZero: await say('limit_everyone', { limit: 0 }),
    unavailable: await say('unavailable', {}, 409),
    busy: await say('busy', {}),
    quick: await say('too_many_requests', {}),
    tmdb: await say('tmdb_request_failed', {}, 502),
    failed, retried: p.sent('/ask').length,
  };
};

scenarios.askNothing = async () => {
  const p = await asking();
  await p.ask(Q);
  await p.reply('POST', '/ask', { status: 'done', owned: [], others: [], chips: [], instead: ['a western musical film'] });
  const out = { head: p.head(), note: p.doc.querySelector('.ask__off-words span').textContent };
  click(p.doc, p.doc.querySelector('.refine .chip')); await settle();
  out.asked = [p.input.value, p.sent('/ask').map((c) => c[2].q)];
  return out;
};

scenarios.askOutcomes = async () => {
  const run = async (end) => {
    const p = await asking();
    await p.ask(Q);
    await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
    await p.poll(end);
    const again = p.doc.querySelector('.ask__off .chip');
    const out = { head: p.head(), again: again && again.textContent, kept: p.input.value };
    out.offered = await returnAsks(p);
    return out;
  };
  return {
    refused: await run({ status: 'failed', run_id: 7, error: 'unavailable' }),
    failed: await run({ status: 'failed', run_id: 7 }),
    empty: await run({ status: 'done', owned: [], others: [], chips: [], instead: [] }),
  };
};

scenarios.askNarrow = async () => {
  const p = await asking();
  const chip = (text) => p.doc.querySelectorAll('.chip').find((b) => b.getAttribute('data-chip') === text);
  const now = () => [p.head().split(' | ')[1], p.cards(), p.doc.querySelectorAll('.refine .chip').filter((b) => b.getAttribute('aria-pressed') === 'true').map((b) => b.textContent)];
  await p.ask(Q);
  await p.reply('POST', '/ask', ANSWER);
  const out = {};
  click(p.doc, chip('Funnier')); await settle();
  out.sent = p.sent('/ask')[1][2];
  out.narrowing = now();
  await p.reply('POST', '/ask', { ...ANSWER, owned: [] });
  out.narrowed = now();
  click(p.doc, chip('Funnier')); await settle();
  out.back = [now(), p.sent('/ask').length];
  click(p.doc, chip('Funnier')); await settle();
  await p.fail('/ask', 'limit', { limit: 5 });
  out.refused = [now(), p.doc.querySelector('.ask__note').textContent.split('.')[0]];
  click(p.doc, chip('Newer')); await settle();
  await p.reply('POST', '/ask', { ...ANSWER, owned: [], others: [] });
  out.none = [now(), p.doc.querySelector('.ask__none').textContent];
  return out;
};

scenarios.askDownload = async () => {
  const p = await asking();
  await p.ask(Q);
  await p.reply('POST', '/ask', ANSWER);
  const badges = () => p.doc.querySelectorAll('.ask .watch-card').map((n) => n.querySelectorAll('.watch-badge--state').map((b) => b.textContent));
  const out = { before: badges() };
  const sent = p.calls.length;
  p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:title-changed', { detail: { ref: OTHER.ref, download_state: 'queued', download_pct: null } }));
  await settle();
  out.queued = badges();
  out.calls = p.calls.slice(sent).map((c) => [c.method || 'GET', c.url]);
  return out;
};

scenarios.askPanel = async () => {
  const p = await asking();
  p.press(); await settle();
  const titles = () => p.sheet.querySelectorAll('.watch-sheet__title').map((n) => n.textContent);
  const tries = () => p.sheet.querySelectorAll('.watch-try').filter(isTry).map((n) => [n.textContent, n.getAttribute('role'), n.classList.contains('watch-try--ai')]);
  const out = { titles: titles(), tries: tries(), hint: p.$('watch-search-hint').textContent };
  click(p.doc, p.sheet.querySelector('.watch-try--ai')); await settle();
  out.asked = [p.input.value, p.sent('/ask').map((c) => c[2].q)];
  const r = await asking();
  r.press(); await settle();
  click(r.doc, r.sheet.querySelector('.watch-recent .watch-try')); await settle();
  out.recent = [r.input.value, r.sent('/ask').length];
  const c = await asking();
  c.press(); await settle();
  click(c.doc, c.doc.getElementById('watch-option-clear-recent')); await settle();
  await c.fail('/searches', 'network_error', {}, 0);
  out.notCleared = c.sheet.querySelectorAll('.watch-recent .watch-try').length;
  click(c.doc, c.doc.getElementById('watch-option-clear-recent')); await settle();
  await c.reply('DELETE', '/searches', {});
  c.wait(); await settle();
  out.cleared = c.sheet.querySelectorAll('.watch-try').filter(isTry).map((n) => n.textContent);
  out.clearedTitle = c.sheet.querySelector('.watch-sheet__col--more').querySelector('.watch-sheet__title').textContent;
  const stranger = await asking({ personal: false, recent: [], phrases: ['popular action movies'] });
  stranger.press(); await settle();
  out.stranger = stranger.sheet.querySelectorAll('.watch-try').filter(isTry).map((n) => [n.textContent, n.classList.contains('watch-try--ai')]);
  const off = await asking({ available: false, tonight: false });
  off.press(); await settle();
  out.off = [off.sheet.querySelector('.tn'), off.sheet.querySelectorAll('.watch-sheet__title').map((n) => n.textContent)];
  // Tonight asks nothing of the model: TMDB alone is enough for it.
  const noAi = await asking({ available: false, why: 'no_key' });
  noAi.press(); await settle();
  out.noAi = [noAi.sheet.querySelector('.tn') !== null, noAi.sheet.querySelectorAll('.watch-sheet__title').map((n) => n.textContent)];
  return out;
};

// Known only once the sheet is open: nothing moves under the pointer, and the next opening has it.
scenarios.askLate = async () => {
  const p = load(ADMIN, '', null, undefined, { assist: ASSIST });
  p.press(); await settle();
  const out = { open: p.sheet.querySelector('.tn') === null };
  p.key('Escape');
  p.press(); await settle();
  out.next = p.sheet.querySelector('.tn') !== null;
  return out;
};

scenarios.askRecorded = async () => {
  const p = await asking();
  const said = () => p.sent('/searches').filter((c) => c[0] === 'POST').map((c) => c[2].q);
  await p.search('orchard');
  const out = { typed: said() };
  p.key('Enter'); await settle();
  p.key('Enter'); await settle();
  out.entered = said();
  await p.reply('POST', '/searches', { recorded: true });
  await p.search('salt');
  await p.answer('/api/watch/search?', { items: [TOP, LIB] });
  click(p.doc, p.doc.querySelector('.watch-card__link')); await settle();
  out.opened = said();
  await p.reply('POST', '/searches', { recorded: true });
  p.type(''); p.press(); await settle();
  out.recent = p.sheet.querySelectorAll('.watch-recent .watch-try').map((n) => n.textContent);
  const off = await asking({ records: false });
  off.type('orchard'); off.key('Enter'); await settle();
  out.off = off.sent('/searches').length;
  return out;
};

// A longer search begun by a shorter one made minutes before takes its place in Recent at once; one
// made long after the shorter is a search of its own.
scenarios.askFolds = async () => {
  const p = await asking();
  let clock = Date.UTC(2026, 5, 1, 12);
  p.ctx.Date = class extends Date { static now() { return clock; } };
  const kept = async (q) => { p.type(q); p.key('Enter'); await settle(); await p.reply('POST', '/searches', { recorded: true }); };
  const recent = async () => {
    p.type(''); p.press(); await settle();
    const shown = p.sheet.querySelectorAll('.watch-recent .watch-try').map((n) => n.textContent);
    p.key('Escape'); await settle();
    return shown;
  };
  await kept('star');
  clock += 60 * 1000;
  await kept('star wars');
  const out = { soon: await recent() };
  await kept('sea');
  clock += 11 * 60 * 1000;
  await kept('sea salt');
  out.late = await recent();
  return out;
};

scenarios.tonight = async () => {
  const item = (n, more) => ({ ref: 'movie-' + n, kind: 'movie', title: 'Film ' + n, year: 2020, minutes: 100, season: null, episode: null, left: false, genre: 'Drama', reason: 'why', poster_url: '/api/poster/' + n, href: '/watch/movie/' + n, in_library: true, tmdb_ref: 'tmdb-movie-' + n, ...more });
  const away = (n, more) => ({ ref: 'tmdb-movie-' + n, kind: 'movie', title: 'Away ' + n, year: 2021, minutes: 95, in_library: false, library_ref: null, href: null, poster_url: '/img/' + n, can_download: false, ...more });
  const p = await asking();
  const followed = [];
  p.ctx.MMWatch.rows = { followEdges: (box) => followed.push(box.className) };
  p.press(); await settle();
  const out = {};
  p.key('ArrowDown');
  out.first = p.input.getAttribute('aria-activedescendant');
  const times = () => p.sheet.querySelectorAll('.tn__seg button').map((b) => [b.getAttribute('role'), b.getAttribute('aria-checked')].join());
  click(p.doc, p.sheet.querySelectorAll('.tn__seg button')[1]);
  click(p.doc, p.sheet.querySelectorAll('.tn__seg button')[3]);
  out.times = times();
  out.short = p.sheet.querySelectorAll('.tn__seg button').map((b) => b.getAttribute('data-short'));
  out.names = p.sheet.querySelectorAll('.tn__seg button').map((b) => b.textContent);
  const library = () => p.sent('/tonight?').map((c) => c[1]);
  const elsewhere = () => p.sent('/tonight/elsewhere').map((c) => c[1]);
  out.sent = [library(), elsewhere()];
  // The answers to the time pressed before are not shown; what is not in the library comes first here, and goes under.
  const [slowAway, nowAway] = p.calls.filter((c) => c.url.includes('/tonight/elsewhere'));
  nowAway.resolve({ items: [away(1, { can_download: true }), away(2, { kind: 'show', ref: 'tmdb-tv-2', minutes: 22 })] });
  slowAway.resolve({ items: [away(9)] });
  await settle();
  const [slow, now] = p.calls.filter((c) => c.url.includes('/tonight?'));
  now.resolve({ items: [item(1), item(2, { kind: 'show', season: 7, episode: 4, minutes: 43, href: '//evil.test' }), item(3, { kind: 'show', season: 2, episode: 3, minutes: 20, left: true })], total: 13, more: true, next: 3, checked: true, shortest: null });
  await settle();
  slow.resolve({ items: [item(9)], total: 1, more: false, shortest: null });
  await settle();
  const cards = (i) => {
    const part = p.sheet.querySelectorAll('.tn__part')[i];
    return part ? part.querySelectorAll('.watch-card__link').map((a) => [a.querySelector('.watch-card__title').textContent, a.href, a.querySelector('.watch-card__sub').textContent, a.getAttribute('role')]) : null;
  };
  const foot = () => [p.sheet.querySelector('.tn__foot').querySelector('span').textContent, p.sheet.querySelector('.tn__foot').querySelector('.txt').hidden ? null : p.sheet.querySelector('.tn__foot').querySelector('.txt').textContent];
  out.followed = followed;
  out.groups = p.sheet.querySelectorAll('.tn__group').map((g) => g.textContent);
  out.ready = cards(0);
  out.away = cards(1);
  out.tools = p.sheet.querySelectorAll('.tn .card-tool').length;
  out.foot = foot();
  const opened = [];
  p.ctx.MMWatch.detail = { open: (ref) => opened.push(ref) };
  click(p.doc, p.sheet.querySelector('.tn .watch-card__link'));
  out.opened = [opened, p.sheet.inert];
  const answer = async (payload) => { await p.answer('/tonight?', payload); };
  click(p.doc, p.sheet.querySelector('.tn__foot').querySelector('.txt'));
  out.more = [library().pop(), elsewhere().length];
  await answer({ items: [item(4), item(5)], total: 13, more: false, shortest: null });
  out.back = [foot(), cards(1).length];
  click(p.doc, p.sheet.querySelectorAll('.tn__seg button')[2]);
  // What is not in the library for the time before stays, dimmed, till its own comes.
  out.keptAway = [(cards(1) || []).length, p.sheet.querySelectorAll('.tn [aria-busy="true"]').length];
  await answer({ items: [item(1)], total: 1, more: false, checked: true, shortest: null });
  await p.fail('/tonight/elsewhere', 'tmdb_request_failed', {}, 502);
  out.few = [foot(), cards(0).length, cards(1), p.sheet.querySelectorAll('[role="alert"]').length];
  // Where some running times were not looked up, it is not said that only these fit.
  click(p.doc, p.sheet.querySelectorAll('.tn__seg button')[3]);
  await answer({ items: [item(1)], total: 1, more: false, checked: false, shortest: null });
  out.unchecked = foot();
  click(p.doc, p.sheet.querySelectorAll('.tn__seg button')[1]);
  await answer({ items: [], total: 0, more: false, shortest: item(4, { minutes: 88 }) });
  out.none = [p.sheet.querySelector('.tn__none').textContent];
  click(p.doc, p.sheet.querySelector('.tn__none').querySelector('.chip'));
  out.way = library().pop();
  click(p.doc, p.sheet.querySelectorAll('.tn__seg button')[4]);
  out.evening = library().pop();
  await p.fail('/tonight?', 'network_error', {}, 0);
  out.failed = p.sheet.querySelector('.tn__none').textContent;
  // A time asked again after the not-in-library row failed asks for that row again.
  const q = await asking();
  q.press(); await settle();
  click(q.doc, q.sheet.querySelectorAll('.tn__seg button')[1]);
  await q.fail('/tonight/elsewhere', 'network_error', {}, 0);
  await q.fail('/tonight?', 'network_error', {}, 0);
  const before = q.sent('/tonight/elsewhere').length;
  click(q.doc, q.sheet.querySelector('.tn__none').querySelector('.chip'));
  out.retried = [before, q.sent('/tonight/elsewhere').length];
  return out;
};

scenarios.tonightHidden = async () => {
  const stored = {};
  const p = await asking(undefined, { stored });
  p.press(); await settle();
  const shown = (q) => ({
    card: !!q.sheet.querySelector('.tn'),
    note: (q.sheet.querySelector('.tn-note') || {}).textContent || null,
    picked: q.input.getAttribute('aria-activedescendant'),
    active: q.doc.activeElement && q.doc.activeElement.id,
  });
  const out = {};
  const close = p.sheet.querySelector('.tn__x');
  out.button = [close.getAttribute('aria-label'), close.getAttribute('role')];
  // An arrow down from the field lands on a recent search, never on Hide.
  p.key('ArrowDown');
  out.first = p.input.getAttribute('aria-activedescendant');
  p.key('Escape');
  close.focus();
  // What the account was told to keep, in order.
  const saved = (q) => q.calls.filter((c) => c.method === 'PUT').map((c) => [c.url, c.body]);
  click(p.doc, close);
  await settle();
  out.hidden = [shown(p), saved(p)];
  click(p.doc, p.sheet.querySelector('.tn-note .txt'));
  await settle();
  out.undone = [shown(p), saved(p)];
  click(p.doc, p.sheet.querySelector('.tn__x'));
  await settle();
  // The sheet closed and opened again: nothing stands where it was.
  p.key('Escape');
  p.key('Escape');
  p.press(); await settle();
  out.reopened = shown(p);
  // Another device of the account, which says it is hidden.
  const q = await asking({ tonight_hidden: true }, { stored });
  q.press(); await settle();
  out.reloaded = shown(q);
  // The Profile's switch brings it back: the search asks again what the account says.
  q.key('Escape');
  q.assist.tonight_hidden = false;
  await q.ctx.MMWatch.ask.load();
  q.press(); await settle();
  out.switchedBack = shown(q).card;
  return out;
};

/* The picture in the search field's token: its poster's address and the icon's symbol, null for none. */
function tokenFace(p) {
  const face = p.$('watch-search-token').querySelector('.watch-face');
  const img = face.querySelector('img');
  const use = face.querySelector('.ico use');
  return [img ? img.getAttribute('src') || img.src : null, use ? use.getAttribute('href') : null];
}

scenarios.like = async () => {
  const p = await asking();
  const search = p.ctx.MMWatch.search;
  const out = { can: [search.canLike('movie-1'), search.canLike('tmdb-tv-5'), search.canLike('rec-5'), search.canLike('')] };
  search.like('movie-1', 'Nine Locks', '/api/poster/1'); await settle();
  out.sent = p.sent('/like').map((c) => c[2]);
  out.page = [p.url(), p.$('watch-search-token').textContent, p.head(), p.shown()];
  out.face = tokenFace(p);
  out.faceLoading = p.$('watch-search-token').querySelector('.watch-face img').loading || '';
  // Marked broken as broken-poster.js does, the poster no longer matches the rule that hides the sparkle.
  const img = p.$('watch-search-token').querySelector('.watch-face img');
  const poster = () => img.matches('img:not([data-broken])');
  out.posterHides = [poster()];
  img.setAttribute('data-broken', '');
  out.posterHides.push(poster());
  await p.reply('POST', '/like', ANSWER);
  out.answer = p.head();
  await p.back();
  out.back = [p.url(), p.shown(), p.$('watch-search-token').hidden];
  // Only what was asked for in this tab is asked for by the address.
  const linked = await asking({}, {}, '', '/?like=movie-1');
  out.linked = [linked.sent('/like').length, linked.url(), linked.shown()];
  const session = {};
  const before = await asking({}, { session });
  before.ctx.MMWatch.search.like('movie-1', 'Nine Locks', '/api/poster/1'); await settle();
  before.ctx.MMWatch.search.like('tmdb-tv-5', 'Dockside', ''); await settle();
  out.noPoster = tokenFace(before);
  await before.ask(Q);
  // A title's page, though others were asked since.
  const again = await asking({}, { session }, '', '/?like=movie-1');
  out.again = [again.sent('/like').map((c) => c[2].ref), again.head(), again.$('watch-search-token').textContent];
  out.againFace = tokenFace(again);
  const none = await asking({ available: false });
  out.none = none.ctx.MMWatch.search.canLike('movie-1');
  return out;
};

scenarios.askNoDownload = async () => {
  const SHOW = { ...OTHER, ref: 'tmdb-tv-3', kind: 'show', title: 'Dockside' };
  const note = async (others) => {
    const p = await asking({}, { page: { can_download: { movie: false, show: true } } });
    await p.ask(Q);
    await p.reply('POST', '/ask', { ...ANSWER, others });
    return [p.doc.querySelectorAll('.ask .watch-card').map((n) => n.querySelectorAll('.watch-badge--state').map((b) => b.textContent).join()), p.head().split(' | ')[1]];
  };
  return { films: await note([OTHER]), shows: await note([OTHER, SHOW]) };
};

// ── Asked on its own ──

// The intent rules, as the field reads what is typed. *exact*: a title has all of its words.
scenarios.intentTable = async () => {
  const p = await asking();
  const ai = p.ctx.MMWatch.ask;
  const read = (q, exact) => { const it = ai.intent(q, exact); return [q, it.wish, it.ready]; };
  // *found*: the titles the search found, which what is typed may begin or name with a year.
  const among = (q, found) => read(q, ai.titled(q, found.map((title) => ({ title }))));
  return {
    asks: [
      read('similar to 90 day fiance'), read('netflix originals'), read('feel good pixar movies'),
      read('something like Severance but funnier'), read('80s horror'), read('what should I watch tonight?'),
      read('a24 films'), read('korean thrillers'), read('bleak nordic noir, slow burn'), read('in the mood for love', true),
      among('korean thrillers', ['Korean Odyssey']), among('80s horror', ['Horror Express']),
    ],
    plain: [
      read('dune'), read('alone'), read('the bear'), read('breaking bad'), read('the dark knight', true),
      read('feel good', true), read('the originals', true), read('netflix'), read('pixar'), read('everything everywhere all at once'),
      among('the dark kni', ['The Dark Knight']), among('family gu', ['Family Guy']), among('dune 2021', ['Dune']),
      among('spy kids 2', ['Spy Kids']), among('amelie 2001', ['Amélie']),
      read('short circuit'), read('modern family'), read('spy kids 2'), read('quick change'), read('romantic comedy'),
    ],
    waits: [read('shows like'), read('movies with'), read('netflix originals with')],
    long: [read('a heist about a crew that robs a bank'), read('an old house where nobody lives anymore', true)],
  };
};

const SEARCHED = async (p, items = [], tmdb = []) => {
  await p.answer('/api/watch/search?', { items, total: items.length });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: tmdb });
};

// A wish is asked once the person pauses 700 ms and the search for it is in; once; never recorded for it.
scenarios.autoAsk = async () => {
  const p = await asking();
  const asks = () => p.sent('/ask').map((c) => c[2]);
  p.type('feel good pixar'); p.wait(200); await settle();
  p.type('feel good pixar movies'); p.wait(200); await settle();
  const out = { typing: asks().length, pause: p.timers.filter((t) => t.on && t.ms !== 1000).map((t) => t.ms).sort((a, b) => a - b) };
  p.wait(700); await settle();
  out.beforeSearch = asks().length;
  await SEARCHED(p);
  out.asked = asks();
  out.head = p.head();
  out.recorded = p.sent('/searches').length;
  await p.reply('POST', '/ask', ANSWER);
  // Back on the same words after another pause, an answered wish is not asked again.
  p.type('feel good pixar movi'); p.wait(); await settle(); await SEARCHED(p);
  p.type('feel good pixar movies'); p.wait(); await settle(); await SEARCHED(p);
  out.again = asks().length;
  return out;
};

// A newer wish that settles stops the run of the one before.
scenarios.autoNewer = async () => {
  const p = await asking();
  await p.search('netflix originals'); await SEARCHED(p);
  await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
  await p.search('korean thrillers'); await SEARCHED(p);
  const out = { stopped: p.sent('/runs/7').filter((c) => c[0] === 'DELETE').length };
  await p.reply('DELETE', '/runs/7', {});
  out.asked = p.sent('/ask').map((c) => c[2].q);
  return out;
};

// A title the search found with all of the words is opened, not asked of the AI; a strong cue asks over it.
scenarios.autoExact = async () => {
  // *preview*: what the title's preview says of it, the source of its own Play.
  const run = async (q, title, more = {}, tmdb = false, preview = { stand: { mode: 'play', text: 'Play', href: '/watch/play/5?from=%2F%23title%3Dmovie-5' } }) => {
    const p = withAsking(await asking());
    await p.search(q);
    const found = { ref: 'movie-5', title, href: '/watch/movie/5', subtitle: 'Movie · 2008', ...more };
    await (tmdb ? SEARCHED(p, [], [found]) : SEARCHED(p, [found]));
    const previews = p.calls.filter((c) => c.url.startsWith('/api/watch/preview/')).map((c) => c.url);
    if (preview) await p.answer('/api/watch/preview/', preview);
    else p.calls.filter((c) => c.url.startsWith('/api/watch/preview/')).forEach((c) => c.reject(new Error('502')));
    await settle();
    const top = p.doc.querySelector('.results-top');
    const go = top && top.querySelector('.watch-btn--play');
    return {
      asked: p.sent('/ask').length, head: p.head(), top: top && top.querySelector('.results-top__title').textContent,
      tops: p.doc.querySelectorAll('.results-top').length,
      sent: p.sent('/ask').map((c) => c[2]), because: aiPlace(p).because, go: go && go.textContent,
      href: go && go.getAttribute('href'), ref: top && top.getAttribute('data-result-ref'),
      details: top && top.querySelector('.results-top__details').getAttribute('data-title-ref'), previews,
    };
  };
  return {
    plain: await run('the dark knight', 'The Dark Knight'),
    strong: await run('in the mood for love', 'In the Mood for Love', { tmdb_ref: 'tmdb-movie-843' }),
    // Found outside the library: it is downloaded, not played, and named by its TMDB id.
    elsewhere: await run('in the mood for love', 'In the Mood for Love', { ref: 'tmdb-movie-843', href: null, kind: 'movie', tmdb_id: 843, subtitle: 'Movie · 2000' }, true, { stand: { mode: 'get', text: 'Get this film' } }),
    // Held, but Plex cannot play it now, or its preview cannot be had: Details alone.
    unplayable: await run('in the mood for love', 'In the Mood for Love', { tmdb_ref: 'tmdb-movie-843' }, false, { stand: { mode: 'none' } }),
    unknown: await run('in the mood for love', 'In the Mood for Love', { tmdb_ref: 'tmdb-movie-843' }, false, null),
    // Begun, or named with its year: a title, not a wish.
    begun: await run('the dark kni', 'The Dark Knight'),
    year: await run('dune 2021', 'Dune'),
  };
};

// It waits for Return where the person switched it off, or few answers are left; with none left it says so.
scenarios.autoHeld = async () => {
  const run = async (more) => {
    const p = await asking(more);
    await p.search('netflix originals'); await SEARCHED(p);
    const out = { asked: p.sent('/ask').length, head: p.head(), pill: p.field().tab };
    p.key('Enter'); await settle();
    out.enter = p.sent('/ask').map((c) => !!c[2].auto);
    return out;
  };
  return { off: await run({ auto: false }), low: await run({ left: 3 }), none: await run({ left: 0 }), plenty: await run({ left: 4 }) };
};

// Switched off on another device: the server's refusal is quiet, and Return still asks.
scenarios.autoRefused = async () => {
  const run = async (error, data) => {
    const p = await asking();
    await p.search('netflix originals'); await SEARCHED(p);
    await p.fail('/ask', error, data, 409);
    const out = { head: p.head() };
    // Paused on again, it is not asked on its own.
    await p.search('netflix originals'); await SEARCHED(p);
    p.key('Enter'); await settle();
    out.asked = p.sent('/ask').map((c) => !!c[2].auto);
    return out;
  };
  return { off: await run('auto_off', {}), low: await run('auto_low', {}), running: await run('running', { run_id: 99 }) };
};

// A plain query: the pill after the groups asks the AI, as the field's pill does; Return searches.
scenarios.askPlain = async () => {
  const p = await asking();
  const offers = (at) => at.doc.querySelectorAll('.results-ask').map((n) => n.textContent);
  await p.search('salt and ember'); await SEARCHED(p, [{ ref: 'movie-6', title: 'Salt and Ember Road', href: '/watch/movie/6', subtitle: 'Movie' }]);
  const rows = offers(p);
  const pill = p.$('watch-search-ai');
  const out = { rows, head: p.head(), pill: [pill.getAttribute('aria-hidden'), p.doc.querySelector('.watch-search').classList.contains('is-ai-plain')] };
  p.key('Enter'); await settle();
  out.enter = p.sent('/ask').length;
  click(p.doc, p.doc.querySelector('.results-ask')); await settle();
  out.asked = [p.sent('/ask').map((c) => c[2]), p.sent('/searches').map((c) => c[2].q), p.head()];
  out.rowsAfter = offers(p).length;
  const one = await asking();
  await one.search('dune'); await SEARCHED(one, [{ ref: 'movie-7', title: 'Dune', href: '/watch/movie/7', subtitle: 'Movie' }]);
  out.oneWord = offers(one).length;
  click(one.doc, one.doc.querySelector('.results-ask')); await settle();
  out.oneAsked = one.sent('/ask').map((c) => c[2]);
  return out;
};

// The pill: "Ask AI ↵" for a wish, "Thinking" while it is answered, gone once it is.
scenarios.pill = async () => {
  const p = await asking();
  const pill = p.$('watch-search-ai');
  const now = () => [pill.textContent, pill.getAttribute('aria-hidden'), pill.classList.contains('is-thinking'), p.doc.querySelector('.watch-search').classList.contains('is-ai'), pill.getAttribute('aria-label')];
  p.type(Q);
  const out = { wish: now() };
  p.key('Enter'); await settle();
  out.thinking = now();
  await p.reply('POST', '/ask', ANSWER);
  out.done = now();
  return out;
};

// The page reads top match, the AI's answer, then the titles that only have the words; the keys go the same way.
scenarios.order = async () => {
  const p = await asking();
  const q = 'in the mood for love';
  p.type(q); p.key('Enter'); await settle();
  await SEARCHED(p, [{ ref: 'movie-5', title: 'In the Mood for Love', href: '/watch/movie/5', subtitle: 'Movie · 2000' }, { ref: 'movie-8', title: 'Love Actually', href: '/watch/movie/8', subtitle: 'Movie · 2003' }]);
  await p.reply('POST', '/ask', ANSWER);
  const main = p.doc.querySelector('.results-page');
  const out = { column: main.children.map((n) => n.className.split(' ')[0] + (n.hidden ? ':hidden' : '')) };
  // Laid out one under the other, in the order of the page.
  const plain = Node.prototype.getBoundingClientRect;
  Node.prototype.getBoundingClientRect = function () {
    const top = p.doc.body.descendants().indexOf(this) * 100;
    return { top, bottom: top + 20, left: 0, right: 20, width: 20, height: 20 };
  };
  const keys = [];
  for (let i = 0; i < 8; i++) {
    p.key('ArrowDown');
    const on = p.doc.querySelector('.is-picked');
    keys.push(on ? on.className.split(' ')[0] + ':' + (on.getAttribute('data-title-ref') || on.getAttribute('data-chip')) : null);
  }
  Node.prototype.getBoundingClientRect = plain;
  out.keys = keys;
  return out;
};

// An answer for a viewer says how many answers are left today; Different picks asks again; a chip is a search acted on.
scenarios.answerWays = async () => {
  const p = await asking({ left: 7 }, { page: { is_admin: false } });
  await p.ask(Q);
  p.calls.filter((c) => c.url.includes('/searches')).forEach((c) => { c.done = true; c.resolve({ recorded: true }); });
  await p.reply('POST', '/ask', ANSWER);
  const out = { line: p.head().split(' | ')[1], chips: p.doc.querySelectorAll('.ask .refine .chip').map((b) => b.textContent) };
  const grid = p.doc.querySelector('.watch-grid.ask__grid');
  const other = () => p.doc.querySelectorAll('.ask .chip--again')[0];
  click(p.doc, other()); await settle();
  out.again = p.sent('/ask').map((c) => c[2]);
  const host = p.doc.querySelector('.ask');
  const now = () => ({
    chips: p.doc.querySelectorAll('.ask .refine .chip').length, pressed: other().getAttribute('aria-pressed'), disabled: !!other().disabled,
    dim: host.classList.contains('is-refining'), cards: p.cards().length, outlines: host.querySelectorAll('.watch-card--skel').length,
    sameGrid: p.doc.querySelector('.watch-grid.ask__grid') === grid, kicker: p.kicker(),
  });
  out.busy = now();
  await p.reply('POST', '/ask', { ...ANSWER, owned: [], others: [OTHER] });
  out.after = now();
  return out;
};

// Answers left: one is spent as a run that is not kept starts, and each reply says how many are left.
scenarios.answersLeft = async () => {
  const p = await asking({ left: 10 }, { page: { is_admin: false } });
  const left = () => p.ctx.MMWatch.ask.state().left;
  await p.ask(Q);
  await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
  const out = { started: left() };
  await p.poll({ status: 'running', run_id: 7, left: 8 });
  out.polled = left();
  await p.poll({ ...ANSWER, left: 7 });
  out.line = p.head().split(' | ')[1];
  // One kept from before costs nothing.
  const kept = await asking({ left: 10 });
  await kept.ask(Q);
  await kept.reply('POST', '/ask', ANSWER);
  out.kept = kept.ctx.MMWatch.ask.state().left;
  return out;
};

// A question the page asked on its own is asked again on its own as the page comes back, as the rules have it.
scenarios.autoRestored = async () => {
  const run = async (more) => {
    const session = { 'mm.watch.ask': JSON.stringify({ who: 'a1', q: 'netflix originals', auto: true }) };
    const p = await asking(more, { session }, 'netflix originals', '/?q=netflix+originals');
    return p.sent('/ask').map((c) => !!c[2].auto);
  };
  return { plenty: await run({}), low: await run({ left: 3 }), off: await run({ auto: false }) };
};

// What is typed before the page knows of the AI is asked once it does.
scenarios.autoLate = async () => {
  const p = await asking({}, { assistWaits: true });
  await p.search('netflix originals'); p.wait(); await settle(); await SEARCHED(p);
  const out = { before: p.sent('/ask').length };
  await p.answer('/api/search/assist', p.assist);
  out.after = p.sent('/ask').map((c) => c[2]);
  return out;
};

// Over the titles that only have the words, one group of them needs no heading of its own.
scenarios.oneGroup = async () => {
  const run = async (lib, tmdb) => {
    const p = await asking();
    await p.ask(Q);
    await SEARCHED(p, lib, tmdb);
    await p.reply('POST', '/ask', ANSWER);
    const ordinary = p.doc.querySelector('.ordinary');
    return {
      line: ordinary.hidden ? null : ordinary.textContent,
      heads: p.doc.querySelectorAll('.results-group__head').filter((h) => !h.hidden).map((h) => h.querySelector('.results-group__title').textContent),
    };
  };
  return { one: await run([TOP, LIB]), two: await run([TOP, LIB], [TM]) };
};

// ── Titles like one a search names ──

const LIKE_Q = 'similar to 90 days fiance';
const NAMED = { ref: 'tmdb-tv-70', library_ref: null, title: '90 Day Fiancé', kind: 'show', year: 2014, poster_url: '/api/watch/img/tmdb/w342/f.jpg' };
const BLIND = { ref: 'tmdb-tv-71', library_ref: null, in_library: false, kind: 'show', title: 'Love Is Blind', year: 2020, href: null, poster_url: null, download_state: null };
const SIGHT = { ...BLIND, ref: 'tmdb-tv-72', title: 'Married at First Sight' };

/* What the AI's place shows: its head, the titles in it (* for an AI pick, with why), its outlines and its ways on. */
function aiPlace(p) {
  const host = p.doc.querySelector('.ask');
  const off = p.doc.querySelector('.ask__off');
  return {
    kicker: p.kicker(),
    head: p.head(),
    because: (p.doc.querySelector('.ask__because b') || {}).textContent || null,
    face: !!p.doc.querySelector('.ask__because img'),
    cards: p.doc.querySelectorAll('.ask .watch-card__link').map((n) => (n.querySelector('.watch-card__spark') ? '*' : '') + n.querySelector('.watch-card__title').textContent + (n.getAttribute('data-ai-why') ? ' (' + n.getAttribute('data-ai-why') + ')' : '')),
    outlines: p.doc.querySelectorAll('.ask .watch-card--skel').length,
    ways: p.doc.querySelectorAll('.ask__ways .chip, .ask__off .ask__link').map((n) => n.textContent + (n.href ? ' -> ' + n.href : '')),
    link: (off && off.querySelector('.ask__link') || {}).href || null,
    shown: !!host && !host.hidden,
  };
}

/* Pictures with no poster stand in with their title's tint and kind: a download's mini, the result
   cards, and the poster beside "Because you like". */
const standIn = (n) => [n.getAttribute('data-tint') !== null, n.hasAttribute('data-noart'), n.hasAttribute('data-tv')];
scenarios.standIns = async () => {
  const strip = { items: [{ key: 's::2', title: 'Salt Orchard', kind: 'show', state: 'queued', percent: 0, ref: null, href: '/downloads', poster_url: '', listed: null }] };
  const p = load(ADMIN, '', null, undefined, { downloading: { last: () => strip, subscribe() {} } });
  p.type('orchard');
  const mini = p.results.querySelectorAll('.results-dl .watch-mini').map(standIn);
  await p.search('orchard');
  await p.answer('/api/watch/search?', { items: [LIB] });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
  const cards = p.results.querySelectorAll('.watch-card__poster').map(standIn);
  const q = await asking();
  await q.search(LIKE_Q);
  await q.answer('/api/watch/similar', { tmdb_configured: true, title: { ...NAMED, poster_url: null }, items: [BLIND] });
  return { mini, cards, because: standIn(q.doc.querySelector('.ask__because-pic')) };
};

// The poster beside "Because you like" is a thumbnail: a library one is asked for small.
scenarios.becausePicture = async () => {
  const p = await asking();
  await p.search(LIKE_Q);
  await p.answer('/api/watch/similar', { tmdb_configured: true, title: { ...NAMED, ref: 'show-5', library_ref: 'show-5', poster_url: '/api/poster/5' }, items: [BLIND] });
  const img = p.doc.querySelector('.ask__because-pic img');
  return img.getAttribute('src') || img.src;
};

scenarios.similar = async () => {
  const p = await asking();
  await p.search(LIKE_Q);
  const out = { asked: p.calls.map((c) => c.url).filter((u) => /similar|watch\/search/.test(u)) };
  await p.answer('/api/watch/similar', { tmdb_configured: true, title: NAMED, items: [BLIND, SIGHT] });
  out.waiting = aiPlace(p);
  p.key('Enter'); await settle();
  out.sent = p.sent('/ask').map((c) => c[2]);
  out.thinking = aiPlace(p);
  await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
  await p.poll({ status: 'running', run_id: 7, stage: 'choosing' });
  out.choosing = p.head();
  await p.poll({ status: 'running', run_id: 7, stage: 'checking' });
  out.checking = p.head();
  const named = { ...BLIND, ref: NAMED.ref, title: NAMED.title, reason: 'It is the one you named.' };
  await p.poll({ ...ANSWER, heading: 'Reality romance worth your time', others: [{ ...SIGHT, reason: 'The same leap of faith.' }, named, OTHER] });
  out.answered = aiPlace(p);
  out.foot = p.doc.querySelector('.ask__foot').textContent;
  return out;
};

// Asked before the title it names is found, it waits for it and is asked once, with it; found in the library alone, it is asked in words.
scenarios.similarWaits = async () => {
  const run = async (reply) => {
    const p = await asking();
    p.type(LIKE_Q); p.key('Enter'); await settle();
    const early = p.sent('/ask').length;
    await reply(p);
    return [early, p.sent('/ask').map((c) => c[2])];
  };
  return {
    found: await run((p) => p.answer('/api/watch/similar', { tmdb_configured: true, title: NAMED, items: [] })),
    held: await run((p) => p.answer('/api/watch/similar', { tmdb_configured: true, title: { ...NAMED, ref: 'show-5', library_ref: 'show-5', tmdb_id: 70 }, items: [] })),
    heldUnknown: await run((p) => p.answer('/api/watch/similar', { tmdb_configured: true, title: { ...NAMED, ref: 'show-5', library_ref: 'show-5', tmdb_id: null }, items: [] })),
    failed: await run((p) => p.fail('/api/watch/similar', 'tmdb_request_failed', {}, 502)),
  };
};

// A title that is not named by anything is the AI's answer alone, as any question is.
scenarios.similarUnnamed = async () => {
  const p = await asking();
  await p.search('similar to zzz qqq');
  await p.answer('/api/watch/similar', { tmdb_configured: true, title: null, items: [] });
  const out = { waiting: aiPlace(p) };
  p.key('Enter'); await settle();
  out.sent = p.sent('/ask').map((c) => c[2]);
  await p.reply('POST', '/ask', ANSWER);
  out.answered = aiPlace(p);
  return out;
};

// Without the AI: an admin is told what it needs under a wish, a viewer nothing, and Return asks nothing.
scenarios.similarNoAi = async () => {
  const run = async (admin, why, provider) => {
    const p = await asking({ available: false, why, provider }, { page: { is_admin: admin } });
    await p.search(LIKE_Q);
    await p.answer('/api/watch/similar', { tmdb_configured: true, title: NAMED, items: [BLIND] });
    const out = aiPlace(p);
    out.enter = (p.key('Enter'), await settle(), p.sent('/ask').length);
    return out;
  };
  return {
    admin: await run(true, 'refused'), noKey: await run(true, 'no_key'), off: await run(true, 'off'), viewer: await run(false, 'no_key'),
    claudeRefused: await run(true, 'refused', 'Claude'), claudeNoKey: await run(true, 'no_key', 'Claude'),
  };
};

// While the AI looks, the plain search does not say that no title has the words; once it is done and there is none, it does.
scenarios.pendingQuiet = async () => {
  const run = async (answer, narrowed) => {
    const p = await asking();
    await p.ask(Q);
    await p.answer('/api/watch/search?', { items: [] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    // The note is found by its words, and it counts as said only if neither it nor anything above it is hidden.
    const said = () => {
      const all = [];
      const walk = (n) => n.children.forEach((c) => { all.push(c); walk(c); });
      walk(p.doc.documentElement || p.doc.body);
      const n = all.find((c) => c.childNodes.some((t) => t.nodeType === 3 && t.textContent === 'No title has these words in its name.'));
      for (let a = n; a && a.nodeType === 1; a = a.parentNode) if (a.hidden) return false;
      return !!n && n.textContent;
    };
    const out = { thinking: said() };
    await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
    await p.poll(answer);
    out.answered = said();
    if (narrowed) {
      click(p.doc, p.doc.querySelectorAll('.chip').find((b) => b.getAttribute('data-chip') === 'Funnier')); await settle();
      await p.reply('POST', '/ask', narrowed);
      out.answered = said();
    }
    return out;
  };
  return {
    thinking: (await run(ANSWER)).thinking,
    // A chip answer that found no titles: the note still stands.
    empty: (await run(ANSWER, { ...ANSWER, owned: [], others: [] })).answered,
    // Under titles, a note that none has the words reads as nothing found.
    titled: (await run(ANSWER)).answered,
  };
};

// What went wrong, each with a way on: the AI off, a key refused, an answer that did not come, and nothing found.
scenarios.similarErrors = async () => {
  const end = async (admin, how) => {
    const p = await asking({}, { page: { is_admin: admin } });
    await p.search(LIKE_Q);
    await p.answer('/api/watch/similar', { tmdb_configured: true, title: NAMED, items: [BLIND] });
    p.key('Enter'); await settle();
    await how(p);
    const out = aiPlace(p);
    out.search = p.doc.querySelectorAll('.ask__ways .chip').find((b) => /Search for/.test(b.textContent));
    if (out.search) {
      click(p.doc, out.search); await settle();
      out.search = p.input.value;
    }
    return out;
  };
  const refusedKey = async (p) => {
    await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
    await p.poll({ status: 'failed', run_id: 7, error: 'unavailable', why: 'refused' });
  };
  return {
    keyAdmin: await end(true, refusedKey),
    keyViewer: await end(false, refusedKey),
    offAdmin: await end(true, (p) => p.fail('/ask', 'unavailable', { why: 'no_key' }, 409)),
    paused: await end(false, (p) => p.fail('/ask', 'paused', { resumes: '1 January' }, 409)),
    late: await end(true, async (p) => {
      await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
      for (let i = 0; i < 5; i++) { p.wait(1200); await settle(); await p.fail('/runs/7', 'network', {}, 0); }
    }),
    nothing: await end(true, (p) => p.reply('POST', '/ask', { status: 'done', owned: [], others: [], chips: [], instead: ['a reality dating show'] })),
  };
};

// The answer lands where the outlines stood: the cards checked so far stay the same nodes, in their places.
scenarios.answerKeeps = async () => {
  const p = await asking();
  await p.ask(Q);
  const grid = () => p.doc.querySelector('.watch-grid.ask__grid').children.map((n) => (n.classList.contains('watch-card--skel') ? 'outline' : 'card'));
  const out = { thinking: grid() };
  await p.reply('POST', '/ask', { status: 'running', run_id: 7 });
  await p.poll({ status: 'running', run_id: 7, owned: [HELD], others: [] });
  out.checking = grid();
  const before = p.card('movie-1');
  await p.poll({ ...ANSWER, others: [{ ...SIGHT, reason: 'The same leap of faith.' }, OTHER] });
  out.answered = grid();
  out.kept = p.card('movie-1') === before && p.doc.querySelector('.watch-grid.ask__grid').children[0] === before.closest('.watch-card');
  out.cards = aiPlace(p).cards;
  return out;
};

// One downloaded and on its way to the library is ready to watch, and stands with the library's.
scenarios.heldByDownload = async () => {
  const p = await asking();
  await p.ask(Q);
  await p.reply('POST', '/ask', { ...ANSWER, owned: [], others: [BLIND, { ...SIGHT, download_state: 'in_library' }] });
  const out = aiPlace(p);
  out.badges = p.doc.querySelectorAll('.ask .watch-card').map((n) => n.querySelectorAll('.watch-badge--state').map((b) => b.textContent).join());
  out.line = p.head().split(' | ')[1];
  return out;
};

// An AI pick the library has says what a library card says of it, its leaving with it.
scenarios.aiShowMeta = async () => {
  const p = await asking();
  await p.ask(Q);
  const SHOW = { ...HELD, ref: 'tmdb-tv-1', library_ref: 'show-1', kind: 'show', title: 'Bramble', season_count: 2, href: '/watch/show/1' };
  const LEAVER = { ...HELD, ref: 'tmdb-movie-3', library_ref: 'movie-3', title: 'Salt and Ember', keep_id: '9', leaving_days: 2, href: '/watch/movie/3' };
  await p.reply('POST', '/ask', { ...ANSWER, owned: [SHOW, LEAVER], others: [] });
  const leaving = p.card('movie-3').closest('.watch-card');
  return {
    sub: p.doc.querySelector('.ask .watch-card__sub').textContent,
    leaver: { badges: leaving.querySelectorAll('.watch-badge').map((n) => n.className.split(' ').pop()) },
  };
};

// Only "similar to", "more like" and "something like" name a title; a bare "like …" is searched for as it is.
scenarios.likeWords = async () => {
  const asked = async (q) => {
    const p = await asking();
    await p.search(q);
    return p.calls.map((c) => decodeURIComponent(c.url)).filter((u) => /watch\/similar|watch\/search/.test(u));
  };
  return { bare: await asked('like crazy'), similar: await asked('similar to harrow lane'), something: await asked('something like crazy') };
};

// Of "similar to …", TMDB is asked for the title alone, and the whole sentence's search failing leaves what the title's found.
scenarios.similarSentence = async () => {
  const p = await asking();
  await p.search('similar to harrow lane');
  const tmdb = p.calls.map((c) => decodeURIComponent(c.url)).filter((u) => u.includes('/search/tmdb'));
  p.calls.filter((c) => decodeURIComponent(c.url) === '/api/watch/search?q=similar to harrow lane')[0].reject(new Error('429'));
  await settle();
  await p.answer('/api/watch/search?q=harrow', { items: [TOP, LIB], total: 1 });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
  const grid = p.doc.querySelector('.results-page');
  return {
    tmdb,
    heads: p.heads(),
    titles: grid.querySelectorAll('.watch-card__title').map((n) => n.textContent),
    failed: p.doc.querySelectorAll('.results-fail, [role="alert"]').length,
  };
};

// Where the AI is set up and fails, what it would have been asked tells an admin why, not to check its spelling.
scenarios.offSaid = async () => {
  const run = async (who, why, page, q, items = []) => {
    const p = await asking({ available: false, why }, { page: { is_admin: who === 'admin', ...page } });
    await p.search(q);
    await p.answer('/api/watch/search?', { items, total: items.length });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    const none = p.doc.querySelector('.results-page--none');
    return {
      note: p.head(),
      link: (p.doc.querySelector('.ask__off .ask__link') || {}).href || null,
      none: none && !none.hidden ? none.textContent : null,
      searched: p.calls.map((c) => decodeURIComponent(c.url)).filter((u) => /watch\/search\?/.test(u)),
      setups: p.doc.querySelectorAll('a').filter((a) => /Set up TMDB/.test(a.textContent) && !a.closest('[hidden]')).length,
    };
  };
  const q = 'gentle comedies for a sunny day';
  return {
    noKey: await run('admin', 'no_key', {}, q),
    off: await run('admin', 'off', {}, q),
    refused: await run('admin', 'refused', {}, q),
    viewer: await run('viewer', null, {}, q),
    noTmdb: await run('admin', 'no_tmdb', { tmdb_configured: false }, 'similar to harrow lane'),
    noTmdbFound: await run('admin', 'no_tmdb', { tmdb_configured: false }, 'similar to harrow lane', [LIB]),
  };
};

// Return on a title whose whole name was typed opens it, though the words could be asked of the AI.
scenarios.exactReturn = async () => {
  const p = await asking();
  await p.search('salt and ember');
  await p.answer('/api/watch/search?', { items: [{ ref: 'movie-5', title: 'Salt and Ember', href: '/watch/movie/5', subtitle: 'Movie · 2021' }], total: 1 });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
  const opened = [];
  const found = p.doc.querySelector('.results-top__details');
  if (found) found.addEventListener('click', () => opened.push(found.getAttribute('data-title-ref')));
  p.key('Enter'); await settle();
  return { opened, asked: p.sent('/ask').length };
};

// The arrow keys reach the titles of an answer as they reach a search's suggestions.
scenarios.arrowCards = async () => {
  const p = await asking();
  await p.ask(Q);
  await p.reply('POST', '/ask', ANSWER);
  await p.answer('/api/watch/search?', { items: [], total: 0 });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
  const moved = p.key('ArrowDown');
  const on = p.doc.querySelector('.ask .is-picked');
  return { moved, on: on && on.getAttribute('data-title-ref'), active: !!on && p.input.getAttribute('aria-activedescendant') === on.id };
};

// The veil behind the open sheet stays to be pressed, though the page under it is hidden.
scenarios.veilPressed = async () => {
  const p = await ready(ADMIN);
  p.press();
  p.input.focus();
  await settle();
  const veil = p.$('watch-veil');
  return { open: p.sheet.classList.contains('is-on'), inert: !!veil.inert, hidden: veil.getAttribute('aria-hidden') };
};

// ── For one person: their suggestions and their categories in their order ──

const ALL_GENRES = ['action', 'comedy', 'thriller', 'science-fiction', 'drama', 'horror', 'family', 'crime', 'romance', 'fantasy', 'animation', 'documentary', 'anime', 'mystery', 'war']
  .map((id) => ({ id, name: id.charAt(0).toUpperCase() + id.slice(1), aliases: [], types: ['movie', 'tv'], poster_urls: [] }));
Object.assign(ALL_GENRES.find((g) => g.id === 'science-fiction'), { name: 'Science Fiction', short: 'Sci-fi' });
const TASTE = {
  personal: true,
  order: ['comedy', 'anime', 'science-fiction', 'fantasy', 'animation', 'family', 'action', 'thriller', 'drama', 'crime', 'romance', 'documentary', 'mystery', 'war', 'horror'],
  favourites: ['comedy', 'anime'],
  chips: [
    { kind: 'genre', genre: 'comedy', type: 'movie', sort: 'popular', text: 'Feel-good comedies' },
    { kind: 'genre', genre: 'science-fiction', type: 'tv', sort: 'top_rated', text: 'Top-rated sci-fi series' },
    { kind: 'person', person_id: 77, name: 'Ines Varga', text: 'With Ines Varga', profile_url: '/api/watch/img/tmdb/w185/i.jpg' },
    { kind: 'genre', genre: 'comedy', type: 'all', sort: 'newest', text: 'New comedies' },
  ],
  like: { ref: 'tmdb-tv-60625', name: 'Rick and Morty', text: 'More like Rick and Morty', poster_url: '/api/poster/60625' },
};
const NEWBIE = { personal: false, order: TASTE.order.slice().reverse(), favourites: [], chips: [], like: null };

/* The sheet opened for a person whose page carries *taste*. */
async function sheetFor(taste, more) {
  const p = load({ ...ADMIN, taste }, '', null, { tmdb_configured: true, genres: ALL_GENRES, decades: DECADES }, more === null ? {} : { assist: { ...ASSIST, ...more } });
  await settle();
  p.press(); await settle();
  // Tonight is known only once the sheet has been open.
  p.key('Escape'); p.press(); await settle();
  const tiles = p.sheet.querySelectorAll('.watch-tile');
  return {
    p,
    // The parts in the order they stand, and the line under one where there is one.
    heads: p.sheet.querySelectorAll('.watch-sheet__col').flatMap((c) => c.children).map((n) => (n.querySelector('.tn') ? 'Tonight'
      : n.classList.contains('watch-sheet__title') || n.classList.contains('watch-sheet__hint') ? n.textContent
        : n.querySelector('.watch-sheet__title') ? n.querySelector('.watch-sheet__title').textContent : null)).filter(Boolean),
    forYou: p.sheet.querySelectorAll('.watch-try--for, .watch-try--ai').map((n) => [n.textContent, n.classList.contains('watch-try--ai'), n.getAttribute('role')]),
    order: tiles.map((n) => n.id.replace('watch-option-genre-', '')),
    tiles: Object.fromEntries(p.sheet.querySelectorAll('.watch-tile').map((n) => [n.id.replace('watch-option-genre-', ''), [n.querySelector('b').textContent, n.getAttribute('aria-label')]])),
    favs: p.sheet.querySelectorAll('.watch-tile--fav').map((n) => [n.id.replace('watch-option-genre-', ''), n.querySelector('small').textContent, n.getAttribute('aria-label')]),
    hint: (p.sheet.querySelector('.watch-sheet__hint') || {}).textContent || null,
    tries: p.sheet.querySelectorAll('.watch-try').filter((n) => n.parentNode.getAttribute('aria-label') === 'Try').map((n) => [n.textContent, n.classList.contains('watch-try--ai')]),
  };
}

scenarios.forYou = async () => {
  const withAi = await sheetFor(TASTE, {});
  const noKey = await sheetFor(TASTE, { available: false });
  const { p } = withAi;
  // A category of theirs opens on what they play of it, sorted as the chip says.
  click(p.doc, p.sheet.querySelectorAll('.watch-try--for')[2]); await settle();
  const opened = p.url();
  const q = (await sheetFor(TASTE, {})).p;
  click(q.doc, q.sheet.querySelectorAll('.watch-try--for').find((n) => n.textContent.endsWith('With Ines Varga'))); await settle();
  const r = (await sheetFor(TASTE, {})).p;
  click(r.doc, r.sheet.querySelectorAll('.watch-try--for').find((n) => n.textContent.startsWith('More like'))); await settle();
  const strip = ({ p: _p, ...rest }) => rest;
  return { withAi: strip(withAi), noKey: strip(noKey), opened, person: q.url(), like: [r.url(), r.calls.filter((c) => c.url.includes('/like')).map((c) => c.body)], likeFace: tokenFace(r) };
};

scenarios.shortFav = async () => {
  const { p } = await sheetFor({ ...TASTE, favourites: ['science-fiction', 'comedy'] }, {});
  const tile = (id) => p.sheet.querySelector('#watch-option-genre-' + id).getAttribute('aria-label');
  return { fav: tile('science-fiction'), plainFav: tile('comedy') };
};

scenarios.forYouNewbie = async () => {
  const strip = ({ p: _p, ...rest }) => rest;
  return { newbie: strip(await sheetFor(NEWBIE, {})), off: strip(await sheetFor(null, {})) };
};

// The words typed read as a request, and no title has them.
scenarios.aiNoTitle = async () => {
  const out = {};
  for (const [name, coarse] of [['desk', false], ['phone', true]]) {
    const p = await asking();
    if (coarse) p.ctx.matchMedia = (q) => ({ matches: q.includes('coarse'), addEventListener() {} });
    p.type(Q);
    const waiting = p.head();
    p.wait(); await settle();
    await p.answer('/api/watch/search?', { items: [] });
    await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
    out[name] = [p.doc.querySelectorAll('.results-none').map((n) => n.textContent), waiting, p.sent('/ask').map((c) => c[2].auto)];
  }
  return out;
};

// What the browser tab says while a search or a "like" page is open, and after the words change.
scenarios.tabNames = async () => {
  const p = await asking({}, {});
  await p.search('har');
  const out = { search: p.doc.title };
  await p.search('harbour');
  out.typed = p.doc.title;
  const like = await asking({}, {});
  like.ctx.MMWatch.search.like('movie-1', 'Nine Locks', ''); await settle();
  out.like = like.doc.title;
  return out;
};

/* The best match and the two groups. */

// Stands in for watch/spotlight.js: how a title stands is what its preview says it is.
function withAsking(p) {
  p.ctx.MMWatch.asking = {
    stand: (d) => d.stand,
    dress: (b, own, stand, text) => { b.className = 'btn ' + own; b.textContent = text; },
    send: () => Promise.resolve({ asked: false }),
    read: () => Promise.resolve(),
  };
  return p;
}

const previewsOf = (p) => p.calls.filter((c) => c.url.startsWith('/api/watch/preview/')).map((c) => c.url);
const panelOf = (p) => {
  const n = p.doc.querySelector('.results-top');
  return n && {
    ref: n.getAttribute('data-result-ref'),
    label: n.querySelector('.results-top__label').textContent,
    title: n.querySelector('.results-top__title').textContent,
    facts: n.querySelector('.results-top__facts').textContent,
    buttons: n.querySelector('.results-top__actions').children.map((b) => [b.tagName, b.getAttribute('href'), b.textContent]),
  };
};

async function found(p, items, outside, totals) {
  await p.search('orchard');
  await p.answer('/api/watch/search?', { items, total: totals ? totals.movie + totals.show : items.length, totals });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: outside });
}

const libFilm = (n) => ({ ref: 'movie-' + n, title: 'Orchard ' + n, href: '/#title=movie-' + n, subtitle: 'Movie' });

scenarios.bestMatch = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  p.type('orchard');
  const typing = previewsOf(p);
  await found(p, [libFilm(1), libFilm(2)], [TM]);
  const waiting = panelOf(p);
  await p.answer('/api/watch/preview/movie-1', { stand: { mode: 'play', text: 'Play', href: '/watch/play/1' } });
  const answered = panelOf(p);
  await p.search('orchard');
  await p.answer('/api/watch/search?', { items: [libFilm(1), libFilm(2)] });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
  return {
    typing, waiting, answered, asked: previewsOf(p),
    cards: p.doc.querySelectorAll('.results-group .watch-card__link').map((a) => a.getAttribute('data-title-ref')),
    heads: p.heads(),
    panels: p.doc.querySelectorAll('.results-top').length,
    // What detail.js opens a title by: on Details, and on nothing else of the panel.
    carriers: [p.doc.querySelector('.results-top').hasAttribute('data-title-ref'),
      p.doc.querySelector('.results-top').querySelectorAll('[data-title-ref]').map((n) => n.classList.contains('results-top__details'))],
  };
};

scenarios.bestMatchNeverUnheld = async () => {
  const p = withAsking(await ready(ADMIN));
  const unheld = { key: 'id:900', title: 'Orchard', kind: 'movie', ref: null, admin: { id: '900' } };
  await found(p, [unheld, libFilm(2)], []);
  return panelOf(p);
};

scenarios.bestMatchDownload = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  let sent = 0;
  let data = null;
  const asking = p.ctx.MMWatch.asking;
  asking.dress = (b) => { const face = b.appendChild(p.doc.createElement('span')); face.className = 'ttl-go__face'; };
  asking.send = () => { sent++; return Promise.resolve({ asked: true }); };
  asking.read = (d) => { d.stand = { mode: 'way' }; d.now = { item: { state: 'queued' } }; return Promise.resolve(); };
  await found(p, [], [{ ...TM, download_state: null }]);
  data = { stand: { mode: 'get' }, now: {} };
  await p.answer('/api/watch/preview/tmdb-movie-9', data);
  const before = panelOf(p).buttons.map((b) => b[2]);
  click(p.doc, p.doc.querySelector('.results-top__actions .watch-btn--play'));
  await settle();
  const first = p.doc.querySelector('.results-top__actions').children[0];
  return { before, sent, after: panelOf(p).buttons.map((b) => b[2]), disabled: first.getAttribute('aria-disabled') };
};

scenarios.bestMatchRefused = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  await found(p, [{ ...libFilm(1), subtitle: 'Movie · 2014' }], []);
  p.calls.filter((c) => c.url.startsWith('/api/watch/preview/')).forEach((c) => c.reject({ status: 429 }));
  await settle();
  return panelOf(p);
};

scenarios.filtered = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  await found(p, [libFilm(1), libFilm(2)], [TM, { ...TM, ref: 'tmdb-tv-5', kind: 'show', title: 'Orchard Show' }], { movie: 2, show: 0 });
  const counts = () => p.doc.querySelectorAll('.results-filter__count').map((n) => n.textContent);
  const shown = () => p.doc.querySelectorAll('.results-group .watch-card__link').map((a) => a.getAttribute('data-title-ref'));
  const before = p.calls.length;
  const out = { all: counts(), heads: p.heads() };
  p.doc.querySelector('[data-value="tv"]').click();
  await settle();
  out.tv = shown();
  out.tvPanel = panelOf(p).ref;
  out.asked = p.calls.slice(before).map((c) => c.url);
  await p.search('orchards');
  await p.answer('/api/watch/search?', { items: [libFilm(1)] });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
  out.newWords = p.doc.querySelector('[aria-pressed="true"]').getAttribute('data-value');
  return out;
};

scenarios.theRest = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  const sixty = Array.from({ length: 60 }, (_, i) => libFilm(i + 1));
  await found(p, sixty, [], { movie: 62, show: 0 });
  const count = () => p.doc.querySelector('.results-group__count').textContent;
  const out = { count: count() };
  p.doc.querySelector('.results-group__all').click();
  await settle();
  out.asked = p.calls.filter((c) => c.url.includes('offset=')).map((c) => c.url);
  await p.answer('offset=60', { items: [libFilm(61), libFilm(62)], total: 62 });
  out.cards = p.doc.querySelectorAll('.results-group .watch-card').length;
  out.after = count();
  return out;
};

scenarios.dropped = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  await found(p, [libFilm(1), libFilm(2), libFilm(3)], [], { movie: 3, show: 0 });
  const card = p.doc.querySelectorAll('.results-group .watch-card')[0];
  const to = p.ctx.MMWatch.search.drop(card);
  const out = { focus: to && to.getAttribute('data-title-ref'), count: p.doc.querySelector('.results-group__count').textContent };
  p.ctx.MMWatch.search.drop(p.doc.querySelector('.results-top'));
  out.panel = panelOf(p).ref;
  return out;
};

// The open sheet's two columns: what each holds, in the order it is read.
scenarios.sheetColumns = async () => {
  const rows = [{ state: 'downloading' }, { state: 'looking' }, { state: 'later' }];
  const downloading = { last: () => ({ items: [], rows }), subscribe() {} };
  const p = await asking(undefined, { page: { grids: { library: 'All titles' }, library_total: 36 }, downloading });
  p.ctx.MM.downloading = downloading;
  p.press(); await settle();
  const cols = p.sheet.querySelectorAll('.watch-sheet__col');
  const heads = (col) => col.querySelectorAll('.watch-sheet__title').map((n) => n.textContent);
  const out = { heads: cols.map(heads), tiles: cols[1].querySelectorAll('.watch-tile').map((n) => n.id.slice(19)) };
  out.rows = ['library', 'downloads'].map((key) => [p.$('watch-option-' + key).getAttribute('aria-label'), p.$('watch-option-' + key).querySelector('small').textContent]);
  p.key('ArrowDown');
  out.first = p.input.getAttribute('aria-activedescendant');
  return out;
};

// Nothing searched for yet, where history is kept and where it is not.
scenarios.sheetNoRecent = async () => {
  const read = async (more) => {
    const p = await asking(more);
    p.press(); await settle();
    const none = p.sheet.querySelector('.watch-recent--none');
    return [none && none.textContent, p.sheet.querySelector('.watch-sheet__col').children.length];
  };
  return { kept: await read({ recent: [] }), off: await read({ recent: [], records: false }) };
};

// The arrows stand on the best match's first button while it still loads; the preview comes.
scenarios.pickedWhileLoading = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  await found(p, [libFilm(1), libFilm(2)], [TM]);
  p.key('ArrowDown');
  const stands = () => {
    const first = p.doc.querySelector('.results-top__actions').children[0];
    return [first.textContent, p.input.getAttribute('aria-activedescendant') === first.id, first.classList.contains('is-picked')];
  };
  const out = { waiting: stands() };
  await p.answer('/api/watch/preview/movie-1', { stand: { mode: 'play', text: 'Play', href: '/watch/play/1' } });
  out.answered = stands();
  p.doc.querySelector('[data-value="movie"]').click();
  await settle();
  out.redrawn = stands();
  let pressed = 0;
  p.doc.querySelector('.results-top__actions').children[0].addEventListener('click', () => { pressed++; });
  p.key('Enter');
  out.pressed = pressed;
  return out;
};

// Up from the field goes to the last thing on the page.
scenarios.lastStop = async () => {
  const p = withAsking(await asking());
  await found(p, [libFilm(1), libFilm(2)], [TM]);
  p.key('ArrowUp');
  const on = p.$(p.input.getAttribute('aria-activedescendant'));
  return [on.getAttribute('data-q'), on.classList.contains('results-ask')];
};

// Movies asks for its own pages first; All then gets a page it holds already.
scenarios.pageOfHeld = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  const films = (from) => Array.from({ length: 60 }, (_, i) => libFilm(from + i));
  await found(p, films(1), [], { movie: 120, show: 60 });
  p.doc.querySelector('[data-value="movie"]').click();
  await settle();
  await p.answer('type=movie', { items: films(61) });
  p.doc.querySelector('[data-value="all"]').click();
  await settle();
  p.doc.querySelector('.results-group__all').click();
  await settle();
  const pages = () => p.calls.filter((c) => c.url.includes('offset=') && !c.url.includes('type=')).map((c) => Number(/offset=(\d+)/.exec(c.url)[1]));
  await p.answer('offset=60', { items: films(61) });
  const onward = pages();
  await p.answer('offset=120', { items: [] });
  return { onward, asked: pages() };
};

// The words change while the best match's preview is on its way, and it fails.
scenarios.previewLostLate = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  await found(p, [libFilm(1)], []);
  await p.search('orchards');
  await p.answer('/api/watch/search?', { items: [libFilm(1)] });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
  p.calls.filter((c) => c.url.startsWith('/api/watch/preview/')).forEach((c) => c.reject({ status: 502 }));
  await settle();
  return { asked: previewsOf(p).length, buttons: panelOf(p).buttons.map((b) => b[2]) };
};

// The only match is downloading: it is the best match, so nothing is said to be missing.
scenarios.onlyMatchComing = async () => {
  const strip = { items: [{ key: 'r::1', title: TM.title, kind: 'movie', state: 'downloading', percent: 42, ref: TM.ref, href: '/#title=' + TM.ref, poster_url: '' }] };
  const p = withAsking(await ready(VIEWER_WITH_TMDB, '', undefined, undefined, { downloading: { last: () => strip, subscribe() {} } }));
  await found(p, [], [TM]);
  await settle();
  return { panel: panelOf(p).ref, saysNone: /No (title )?match/.test(p.results.textContent) };
};

// The best match is downloading, and the poll moves on while it is on screen.
scenarios.bestMatchPercent = async () => {
  const strip = (percent) => ({ items: [{ key: 'r::1', title: TM.title, kind: 'movie', state: 'downloading', percent, ref: TM.ref, href: '/#title=' + TM.ref, poster_url: '' }] });
  let now = strip(42);
  let hear = () => {};
  const downloading = { last: () => now, subscribe(fn) { hear = fn; } };
  const p = withAsking(await ready(VIEWER_WITH_TMDB, '', undefined, undefined, { downloading }));
  const reads = [];
  const asking = p.ctx.MMWatch.asking;
  asking.dress = (b) => { b.appendChild(p.doc.createElement('span')).className = 'ttl-go__face'; };
  asking.read = (d) => new Promise((resolve) => { reads.push((pct) => { d.stand = { mode: 'way', pct }; resolve(); }); });
  await found(p, [], [TM]);
  await p.answer('/api/watch/preview/tmdb-movie-9', { stand: { mode: 'way', pct: 42 }, now: { item: { state: 'downloading' } } });
  const button = () => p.doc.querySelector('.results-top__actions').children[0];
  const poll = async (percent) => { now = strip(percent); hear(); await settle(); };
  button().focus();
  await poll(42);
  const out = { same: reads.length };
  await poll(50);
  await poll(60);
  out.inFlight = reads.length;
  reads[0](50);
  await settle();
  out.read = [button().textContent, p.doc.activeElement === button()];
  await poll(60);
  reads[1](60);
  await settle();
  await poll(60);
  out.after = [reads.length, button().textContent, previewsOf(p).length];
  return out;
};

const goes = (p) => panelOf(p).buttons[0][1];
const playAt = (n) => ({ stand: { mode: 'play', text: 'Play', href: '/watch/play/' + n } });
const previewCalls = (p) => p.calls.filter((c) => c.url.startsWith('/api/watch/preview/'));

// The same best match on three searches in one tab; the second's preview is answered last.
scenarios.previewEachSearch = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  const search = () => found(p, [libFilm(1)], []);
  await search();
  await p.answer('/api/watch/preview/movie-1', playAt(1));
  await search();
  const out = { asked: previewCalls(p).length, meanwhile: goes(p) };
  await search();
  previewCalls(p)[2].resolve(playAt(3));
  previewCalls(p)[1].resolve(playAt(2));
  await settle();
  out.after = goes(p);
  return out;
};

// Marked while a preview is on its way, then again after: each time the panel asks anew.
scenarios.previewAfterMark = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  const mark = async () => {
    p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-marked', { detail: { ref: 'movie-1', refs: ['movie-1'] } }));
    await settle();
  };
  await found(p, [libFilm(1)], []);
  await mark();
  previewCalls(p)[1].resolve(playAt(2));
  previewCalls(p)[0].resolve(playAt(1));
  await settle();
  const out = { late: goes(p) };
  await mark();
  previewCalls(p)[2].resolve(playAt(3));
  await settle();
  out.again = goes(p);
  return out;
};

// An admin's change on a card while the best match stands, then one after which it is not to be had.
scenarios.previewAfterAdmin = async () => {
  const p = withAsking(await ready(ADMIN));
  const admin = async (phase) => {
    p.doc.dispatchEvent(new p.ctx.CustomEvent('mm:watch-admin', { detail: { id: '900', showRk: '', phase, action: 'keep' } }));
    await settle();
  };
  const buttons = () => panelOf(p).buttons.map((b) => b[2]);
  await found(p, [libFilm(1)], []);
  await p.answer('/api/watch/preview/movie-1', playAt(1));
  await admin('busy');
  const out = { busy: previewCalls(p).length };
  await admin('done');
  out.meanwhile = [previewCalls(p).length, buttons(), goes(p)];
  previewCalls(p)[1].resolve(playAt(2));
  await settle();
  out.after = goes(p);
  await admin('done');
  previewCalls(p)[2].reject({ status: 404 });
  await settle();
  out.lost = buttons();
  return out;
};

// The offer to ask the AI, from before an answer to after it.
scenarios.askAfterResults = async () => {
  const p = await asking();
  const offered = () => {
    const row = p.doc.querySelector('.results-askrow');
    return !!row && !row.hidden && !!row.querySelector('.results-ask');
  };
  await p.search('salt and ember');
  const out = { none: offered() };
  await p.answer('/api/watch/search?', { items: [] });
  out.waiting = offered();
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [TM] });
  out.answered = offered();
  p.type('salt and embers');
  out.typing = offered();
  return out;
};

// A row measured while a card slides in from the right: the slide widens what scrolls, and
// leaves where the cards are laid out. Then the window narrows and widens.
scenarios.showAllWhileSliding = async () => {
  const p = withAsking(await ready(VIEWER_WITH_TMDB));
  const { Node } = require('./fake_dom');
  let room = 1100;
  const cardsBefore = (n) => n.parentNode.children.indexOf(n);
  const look = p.ctx.getComputedStyle;
  p.ctx.getComputedStyle = (n) => ({ ...look(n), paddingLeft: '40px', paddingRight: '40px' });
  Object.defineProperties(Node.prototype, {
    clientWidth: { configurable: true, get: () => room },
    scrollWidth: { configurable: true, get: () => room + 300 },
    offsetLeft: { configurable: true, get() { return 40 + 160 * cardsBefore(this); } },
    offsetWidth: { configurable: true, get: () => 150 },
  });
  await found(p, Array.from({ length: 7 }, (_, i) => libFilm(i + 1)), []);
  const link = () => !p.doc.querySelector('.results-group__all').hidden;
  const out = { fits: link() };
  for (const [key, width] of [['narrowed', 600], ['widened', 1100]]) {
    room = width;
    p.fire('resize');
    out[key] = link();
  }
  return out;
};

// The answer's place under a category's pill.
scenarios.askUnderPills = async () => {
  const p = withAsking(await asking());
  await p.search('thriller films');
  await p.answer('/api/watch/search?', { items: [libFilm(1)] });
  await p.answer('/api/watch/search/tmdb', { tmdb_configured: true, items: [] });
  return p.doc.querySelector('.results-page--results').children.map((n) => n.className.split(' ')[0]).filter((c) => c !== 'results-ghosts').slice(0, 5);
};

const name = process.argv[2];
if (!scenarios[name]) { console.error('unknown scenario ' + name); process.exit(2); }
scenarios[name]().then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
