// Runs the Watch page's address (watch/address.js) against a fake history and prints the outcome of one scenario as
// JSON. Usage: node watch_address_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const v8 = require('v8');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const { makeDocument, build, settle } = require('./fake_dom');

/* A browser tab: its history and its storage outlive a reload. */
function makeTab(url) {
  return { entries: [{ url, state: null }], index: 0, stored: {}, calls: [] };
}

/* Load the page in *tab* with the layers the Watch page has. */
function open(tab, opts = {}) {
  const doc = makeDocument();
  doc.title = 'Watch \u00B7 mediaman';
  if (tab.paned) doc.body.appendChild(Object.assign(doc.createElement('div'), { id: 'you' }));
  const listeners = {};
  const timers = [];
  const log = [];
  const observers = [];
  const frames = [];
  const win = { scrollY: 0, tallest: opts.tallest === undefined ? 100000 : opts.tallest };
  const here = () => new URL(tab.entries[tab.index].url, 'http://mm');
  const fire = (type, event) => (listeners[type] || []).slice().forEach((fn) => fn(event || {}));
  const scroll = (y) => {
    const was = win.scrollY;
    win.scrollY = Math.max(0, Math.min(win.tallest, y));
    if (win.scrollY !== was) fire('scroll');
  };
  const go = (by) => {
    const to = tab.index + by;
    if (to < 0 || to >= tab.entries.length || by === 0) return;
    tab.index = to;
    fire('popstate');
  };
  const ctx = {
    document: doc, console, JSON, URL, URLSearchParams, Object, Array, Math, Error, Infinity,
    setTimeout: (fn, ms) => { timers.push({ fn, ms, on: true }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].on = false; },
    addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); },
    removeEventListener: (t, fn) => { listeners[t] = (listeners[t] || []).filter((f) => f !== fn); },
    scrollTo: (o) => scroll(o.top),
    requestAnimationFrame: (fn) => frames.push(fn),
    innerHeight: 900,
    Date: { now: () => 0 },
    ResizeObserver: class { constructor(fn) { this.fn = fn; observers.push(this); } observe() {} disconnect() { this.off = true; } },
    sessionStorage: {
      getItem: (k) => { if (opts.noStorage) throw new Error('denied'); return k in tab.stored ? tab.stored[k] : null; },
      setItem: (k, v) => { if (opts.noStorage) throw new Error('denied'); tab.stored[k] = v; },
    },
    history: {
      scrollRestoration: 'auto',
      get state() { const s = tab.entries[tab.index].state; return s === null ? null : JSON.parse(JSON.stringify(s)); },
      pushState(state, _t, url) {
        tab.calls.push('push ' + url);
        tab.entries = tab.entries.slice(0, tab.index + 1).concat({ url, state: JSON.parse(JSON.stringify(state)) });
        tab.index++;
      },
      replaceState(state, _t, url) { tab.entries[tab.index] = { url, state: JSON.parse(JSON.stringify(state)) }; },
      go(by) { tab.calls.push('go ' + by); if (!tab.lost) setImmediate(() => go(by)); },
    },
    location: {
      get pathname() { return here().pathname; },
      get search() { return here().search; },
      get hash() { return here().hash; },
    },
  };
  // Too short for its scroll, the page moves at once.
  Object.defineProperty(ctx, 'scrollY', { get: () => (win.scrollY = Math.min(win.scrollY, win.tallest)) });
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance;
  vm.createContext(ctx);
  ['core/dom.js', 'watch/core.js', 'watch/address.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  const address = ctx.MMWatch.address;
  const keep = (keys) => (h) => { const q = keys.map((k) => h.params.get(k)).filter(Boolean).join(' '); return q || null; };
  const names = { title: () => 'Heat', shelf: (v) => (v === 'reclaimable' ? 'Reclaimable' : 'Shelf'), grid: () => null };
  const add = (name, depth, params, hash, read) => address.layer({ name, depth, params, hash, read, heading: names[name],
    open: (v, how) => { log.push('open ' + name + ' ' + v + ' ' + how); if (opts.fails === name) throw new Error('bad'); if (opts.onOpen) opts.onOpen(name, v, api); return opts.placed === name ? (scroll(opts.placeAt || 0), true) : undefined; },
    close: (how) => { log.push('close ' + name + ' ' + how); if (opts.fails === name) throw new Error('bad'); return opts.placed === name ? (scroll(opts.placeAt || 0), true) : undefined; } });
  const title = (h) => { const m = /^title=([a-z0-9-]+)$/.exec(h.hash); return m ? m[1] : null; };
  // Declared out of order on purpose: the depth decides.
  add('trailer', 60, [], false, (h) => (h.entry === 'trailer' && title(h) ? 'on' : null));
  add('title', 50, [], true, title);
  add('shelf', 40, [], true, (h) => { const m = /^shelf(?:-(reclaimable|evicted))?$/.exec(h.hash); return m ? m[1] || 'shelf' : null; });
  add('search', 30, ['q'], false, (h) => (h.params.get('view') === 'list' ? null : h.params.get('q') || null));
  add('explore', 20, ['genre', 'person', 'type', 'decade'], false, keep(['genre', 'person', 'type', 'decade']));
  add('grid', 10, ['all', 'sort'], false, (h) => (['movies', 'tv'].includes(h.params.get('all')) ? keep(['all', 'sort'])(h) : null));
  add('list', 5, ['view'], false, (h) => (h.params.get('view') === 'list' ? h.params.toString() : null));
  // A pane over the page, as the shell's: a deep link to it gets an entry under it, and it may hold a step back.
  if (opts.pane) {
    address.layer({ name: 'pane', depth: 45, params: ['you', 'h'], under: true,
      read: (h) => h.params.get('you'),
      open: (v, how) => { log.push('open pane ' + v + ' ' + how); },
      close: (how) => { log.push('close pane ' + how); },
      leave: (to) => { log.push('leave ' + to); return opts.pane.leave ? opts.pane.leave(to) : true; } });
  }
  const api = {
    doc, address, log, timers, fire, scroll, win, observers, tab, ctx,
    took: () => log.splice(0),
    at: () => tab.entries[tab.index].url,
    step: async (by) => { go(by); await settle(); },
    settle,
    frame: (n) => { for (let i = 0; i < (n || 1); i++) frames.splice(0).forEach((fn) => fn()); },
    late: (ms) => timers.filter((t) => t.on && !(t.ms > ms)).forEach((t) => { t.on = false; t.fn(); }),
  };
  if (!opts.unstarted) address.start();
  return api;
}

const title = (p, ref) => p.address.push('title', p.address.url({}, 'title=' + ref));
const trailer = (p) => p.address.push('trailer', p.address.url({}));
/* A title opened as the page's own openings are: after any step under way. */
const openTitle = (p, ref) => { if (p.address.still(() => openTitle(p, ref))) title(p, ref); };
const entries = (p) => p.tab.entries.slice(0, p.tab.index + 1).map((e) => e.url);
const grid = (p, id) => p.address.push('grid', p.address.url({ all: id, sort: null }));

/* A row of *id* with *width* px of cards, seen through 100. */
function rowOf(p, id, width) {
  const row = p.doc.body.appendChild(build(p.doc, ['section', { 'data-row-id': id }, ['div', { class: 'watch-row__scroll' }]]));
  const s = row.children[0];
  let left = 0;
  s.width = width;
  s.style = {};
  Object.defineProperty(s, 'clientWidth', { get: () => (s.away ? 0 : 100) });
  Object.defineProperty(s, 'scrollLeft', { get: () => left });
  s.scrollTo = (o) => {
    const was = left;
    left = Math.max(0, Math.min(s.width - 100, o.left));
    if (left === was) return;
    (p.doc.listeners.scroll || []).forEach((fn) => fn({ target: s }));
    (s.listeners.scroll || []).forEach((fn) => fn({ target: s }));
  };
  s.drag = (to) => {
    p.doc.listeners.wheel.forEach((fn) => fn({ type: 'wheel', target: s, deltaX: 9, deltaY: 1 }));
    s.scrollTo({ left: to });
  };
  return s;
}

/* A page of three rows left for the player, and loaded again at the same entry. */
function comeBack() {
  const tab = makeTab('/watch');
  let p = open(tab);
  ['movies', 'recent', 'later'].forEach((id) => rowOf(p, id, 2000).drag(1148));
  p.fire('pagehide');
  return open(tab, { unstarted: true });
}

// The row is held at 1148 and 100 px wide; a 50 px card stands at *at* along its content and is focused as the row is scrolled to 1200.
function focusedAt(at) {
  const p = comeBack();
  const s = rowOf(p, 'movies', 2000);
  const card = s.appendChild(build(p.doc, ['a', { 'data-title-ref': 'tmdb-movie-1' }]));
  s.getBoundingClientRect = () => ({ left: 0, right: 100, top: 0, bottom: 200, width: 100, height: 200 });
  card.getBoundingClientRect = () => ({ left: at - s.scrollLeft, right: at + 50 - s.scrollLeft, top: 0, bottom: 200, width: 50, height: 200 });
  p.address.start();
  p.frame(4);
  card.focus();
  s.scrollTo({ left: 1200 });
  p.frame(4);
  return { left: s.scrollLeft };
}

const scenarios = {
  async theTabNamesWhatIsOpenAndRestoresItsOwnTitle() {
    const p = open(makeTab('/watch'));
    const seen = [p.doc.title];
    grid(p, 'movies'); seen.push(p.doc.title);
    title(p, 'movie-1'); seen.push(p.doc.title);
    await p.step(-1); seen.push(p.doc.title);
    await p.step(-1); seen.push(p.doc.title);
    p.address.push('shelf', p.address.url({}, 'shelf-reclaimable')); seen.push(p.doc.title);
    await p.step(-1); seen.push(p.doc.title);
    return { seen };
  },

  async rowsComeBack() {
    const p = comeBack();
    const movies = rowOf(p, 'movies', 2000);
    const recent = rowOf(p, 'recent', 600);
    const hidden = rowOf(p, 'later', 2000);
    hidden.away = true;
    p.address.start();
    const first = [movies, recent, hidden].map((s) => s.scrollLeft);
    p.frame(4);
    recent.width = 2000; // its next pages are in
    hidden.away = false;
    p.observers.forEach((o) => { if (!o.off) o.fn(); });
    p.frame();
    const then = [movies, recent, hidden].map((s) => s.scrollLeft);
    movies.scrollTo({ left: 700 }); // Safari's own doing
    p.frame(4);
    const held = movies.scrollLeft;
    p.late(1000);
    movies.scrollTo({ left: 10 });
    p.observers.forEach((o) => { if (!o.off) o.fn(); });
    p.frame();
    const other = open(makeTab('/watch'), { unstarted: true });
    const fresh = rowOf(other, 'movies', 2000);
    other.address.start();
    return { first, then, held, own: movies.scrollLeft, fresh: fresh.scrollLeft };
  },

  // A row that loads after the page is put back once it is there; one the person scrolls is theirs.
  async rowsThatComeLate() {
    const p = comeBack();
    p.address.start();
    const movies = rowOf(p, 'movies', 600);
    const recent = rowOf(p, 'recent', 600);
    p.address.putRowsBack(p.doc);
    movies.drag(500);
    p.frame(4);
    movies.width = recent.width = 2000;
    p.observers.forEach((o) => { if (!o.off) o.fn(); });
    p.frame();
    return { movies: movies.scrollLeft, recent: recent.scrollLeft };
  },

  // Scroll that is still growing back is waited for as long as the page grows.
  async aSlowPageGrowsBack() {
    const tab = makeTab('/watch');
    let p = open(tab);
    p.scroll(5000);
    p.fire('pagehide');
    p = open(tab, { tallest: 900 });
    const on = () => p.timers.filter((t) => t.on);
    // What was running before the page grew has run out: nothing ends for it.
    const grow = (tall) => {
      p.frame(4);
      const old = on();
      p.win.tallest = tall;
      p.observers[0].fn();
      p.frame(4);
      const left = old.filter((t) => t.on).length;
      old.forEach((t) => { if (t.on) { t.on = false; t.fn(); } });
      return left;
    };
    const left = [2000, 4000].map(grow);
    grow(9000);
    const y = p.win.scrollY;
    p.late();
    const waits = on().length;
    // One that stops growing is let go.
    p = open(tab, { tallest: 900 });
    p.frame(4);
    p.observers[0].fn();
    p.frame(4);
    p.late(5000);
    p.win.tallest = 9000;
    if (!p.observers[0].off) p.observers[0].fn();
    p.frame();
    return { left, y, waits, stopped: p.win.scrollY };
  },

  // Safari moves the page as what it waits for takes the place of its skeleton; the person may too.
  async aPageMovedWhileItFills() {
    const come = () => {
      const tab = makeTab('/watch');
      let p = open(tab);
      p.scroll(2400);
      p.fire('pagehide');
      p = open(tab, { unstarted: true });
      const slot = p.doc.body.appendChild(build(p.doc, ['div', { id: 'watch-next', 'data-filling': '' }]));
      p.address.start();
      return { p, slot };
    };
    const { p, slot } = come();
    p.frame(4);
    p.late(1000);
    p.late(1000);
    p.scroll(1460);
    p.frame(4);
    const swapping = p.win.scrollY;
    slot.removeAttribute('data-filling');
    p.frame(4);
    p.scroll(1500);
    p.frame(4);
    const settled = p.win.scrollY;
    p.frame(4);
    p.late(1000);
    p.scroll(1600);
    const later = p.win.scrollY;
    const taken = ['wheel', 'touchstart', 'mousedown', 'keydown', 'click'].map((type) => {
      const q = come().p;
      q.fire(type);
      q.scroll(800);
      q.frame(4);
      return q.win.scrollY;
    });
    return { swapping, settled, later, taken, anchor: p.ctx.document.documentElement.style.overflowAnchor };
  },

  // What scrolls frame after frame is the person, whatever they scroll with; a page that never settles is let go.
  async aPageTheyScrollWithoutAnEvent() {
    const come = () => {
      const tab = makeTab('/watch');
      let p = open(tab);
      p.scroll(2400);
      p.fire('pagehide');
      p = open(tab, { unstarted: true });
      p.doc.body.appendChild(build(p.doc, ['div', { id: 'watch-next', 'data-filling': '' }]));
      p.address.start();
      p.frame(4);
      return p;
    };
    const p = come();
    [2300, 2100, 1800, 1500].forEach((y) => { p.scroll(y); p.frame(); });
    p.frame(4);
    const run = p.win.scrollY;
    p.fire('pagehide');
    const kept = open(p.tab).win.scrollY;
    const q = come();
    q.scroll(2300); q.frame(2); q.scroll(2350); q.frame(4);
    const shaken = q.win.scrollY;
    q.late(5000);
    q.scroll(700);
    q.frame(4);
    return { run, kept, shaken, bounded: q.win.scrollY };
  },

  // Safari scrolls a row nobody touched; a mouse or a finger passing over it on its way down the page is no touch.
  async aRowThatScrollsByItself() {
    const p = open(makeTab('/watch'), { unstarted: true });
    const s = rowOf(p, 'recommended', 2000);
    p.address.start();
    const snap = [s.style.scrollSnapType];
    s.scrollTo({ left: 492 });
    p.frame(4);
    const held = s.scrollLeft;
    p.late(1000);
    snap.push(s.style.scrollSnapType);
    const q = open(makeTab('/watch'), { unstarted: true });
    const other = rowOf(q, 'recommended', 2000);
    q.address.start();
    other.drag(60);
    snap.push(other.style.scrollSnapType);
    const say = (type, e) => (p.doc.listeners[type] || []).forEach((fn) => fn({ type, target: s, ...e }));
    say('wheel', { deltaX: 0, deltaY: 90 });
    say('touchstart', { touches: [{ clientX: 100, clientY: 400 }] });
    say('touchmove', { touches: [{ clientX: 104, clientY: 300 }] });
    s.scrollTo({ left: 492 });
    p.fire('pagehide');
    const back = open(p.tab, { unstarted: true });
    const again = rowOf(back, 'recommended', 2000);
    back.address.start();
    const own = [{ clientX: 40, clientY: 396 }];
    say('touchmove', { touches: own });
    s.scrollTo({ left: 164 });
    p.fire('pagehide');
    const last = open(p.tab, { unstarted: true });
    const theirs = rowOf(last, 'recommended', 2000);
    last.address.start();
    // An arrow's press, and the focus a key has just moved into the row.
    const taken = [['click', 0], ['focusin', 0], ['focusin', 9000]].map(([type, after]) => {
      const tab = makeTab('/watch');
      const x = open(tab, { unstarted: true });
      const r = rowOf(x, 'recommended', 2000);
      const arrow = r.parentNode.appendChild(build(x.doc, ['button', { class: 'watch-row__arrow' }]));
      x.address.start();
      const tell = (t, target) => (x.doc.listeners[t] || []).forEach((fn) => fn({ type: t, target }));
      if (type === 'focusin') tell('keydown', x.doc.body);
      x.ctx.Date.now = () => after;
      tell(type, type === 'click' ? arrow : r);
      r.scrollTo({ left: 300 });
      x.fire('pagehide');
      const y = open(tab, { unstarted: true });
      const kept = rowOf(y, 'recommended', 2000);
      y.address.start();
      return kept.scrollLeft;
    });
    return { held, snap, taken, alone: again.scrollLeft, theirs: theirs.scrollLeft };
  },

  // A screen reader or voice control moves the focus to a card far along a held row, with no key:
  // the row scrolled to it is the person's. With the focus left where it was, it is Safari's own.
  async aRowScrolledToAFocusedCard() {
    const run = (focus) => {
      const p = open(makeTab('/watch'), { unstarted: true });
      const s = rowOf(p, 'trending', 6000);
      const card = s.appendChild(build(p.doc, ['a', { 'data-title-ref': 'tmdb-movie-1' }]));
      // The card stands 5000 px along the row's content, wherever the row is scrolled.
      s.getBoundingClientRect = () => ({ left: 0, right: 100, top: 0, bottom: 200, width: 100, height: 200 });
      card.getBoundingClientRect = () => ({ left: 5000 - s.scrollLeft, right: 5050 - s.scrollLeft, top: 0, bottom: 200, width: 50, height: 200 });
      p.address.start();
      if (focus) card.focus();
      s.scrollTo({ left: 5000 });
      p.frame(4);
      return s.scrollLeft;
    };
    return { focused: run(true), alone: run(false) };
  },

  // A focused card that is mostly shown at the held place does not make the row the person's;
  // one that is mostly hidden there does, so the hold does not put the row back to where it barely peeks.
  async aRowScrolledWithAFocusedCardMostlyShown() {
    return focusedAt(1218);
  },

  async aRowScrolledWithAFocusedCardMostlyHidden() {
    return focusedAt(1228);
  },

  // A row put back when it grows, with nothing being followed, still leaves a focused card off the screen where it is.
  async aGrowingRowWithAFocusedCardOffTheScreen() {
    const p = comeBack();
    const s = rowOf(p, 'movies', 600);
    const card = s.appendChild(build(p.doc, ['a', { 'data-title-ref': 'tmdb-movie-1' }]));
    s.getBoundingClientRect = () => ({ left: 0, right: 100, top: 0, bottom: 200, width: 100, height: 200 });
    card.getBoundingClientRect = () => ({ left: 100 - s.scrollLeft, right: 150 - s.scrollLeft, top: 0, bottom: 200, width: 50, height: 200 });
    p.address.start();
    p.frame(4);
    card.focus();
    s.width = 2000;
    p.observers.forEach((o) => { if (!o.off) o.fn(); });
    p.frame(4);
    return { left: s.scrollLeft };
  },

  async aRowTheyScrollWithoutAnEvent() {
    const p = comeBack();
    const s = rowOf(p, 'movies', 2000);
    p.address.start();
    [1000, 800, 600].forEach((x) => { s.scrollTo({ left: x }); p.frame(); });
    p.frame(4);
    return { left: s.scrollLeft };
  },

  // Around a swap the page is put back to what the person saw, unless they scroll on.
  async aSwap() {
    const go = (opts, then) => {
      const p = open(makeTab('/watch'));
      const slot = p.doc.body.appendChild(build(p.doc, ['div', { id: 'watch-discover-slot' }, ['section', { 'data-row-id': 'trending' }]]));
      const row = p.doc.body.appendChild(build(p.doc, ['section', { 'data-row-id': 'movies' }]));
      const at = { row: opts.rowAt };
      row.getBoundingClientRect = () => ({ top: at.row - p.win.scrollY, bottom: at.row + 300 - p.win.scrollY, height: 300 });
      p.scroll(2000);
      p.address.hold(slot);
      at.row += opts.shifts || 0;
      p.scroll(1152);
      p.frame(4);
      if (then) then(p);
      return p.win.scrollY;
    };
    const top = open(makeTab('/watch'));
    top.address.hold(top.doc.body);
    top.scroll(90);
    top.frame(4);
    return {
      back: go({ rowAt: 9000 }),
      withTheRow: go({ rowAt: 2200, shifts: -60 }),
      theirs: go({ rowAt: 9000 }, (p) => { p.fire('wheel'); p.scroll(1700); p.frame(4); }),
      fromTheTop: top.win.scrollY,
    };
  },

  // A row off the screen is still waited for while there is more of it to load.
  async aRowOffTheScreen() {
    const p = comeBack();
    const movies = rowOf(p, 'movies', 600);
    movies.parentNode.setAttribute('data-row-more', '');
    p.address.start();
    p.late();
    p.frame(4);
    movies.width = 2000;
    p.observers.forEach((o) => { if (!o.off) o.fn(); });
    // Told of the new size, it reads the layout only in the frame after, not in the observer's own pass.
    const told = movies.scrollLeft;
    p.frame();
    return { told, left: movies.scrollLeft };
  },

  // A title opened from a card under one ref, its address moved to another; the page is loaded again over it.
  async focusAfterTheTitleOfALoadedPage() {
    const go = async (nodes) => {
      const tab = makeTab('/watch?genre=action');
      let p = open(tab);
      title(p, 'tmdb-movie-9');
      p.address.replace('title', p.address.url({}, 'title=movie-7'));
      p.fire('pagehide');
      p = open(tab);
      nodes.forEach((n) => p.doc.body.appendChild(build(p.doc, n)));
      p.address.close('title');
      await settle();
      return [p.at(), p.doc.activeElement.id || null];
    };
    const heading = ['h1', { id: 'heading', class: 'explore-title', tabindex: '-1' }];
    const shared = open(makeTab('/watch?genre=action#title=movie-7'));
    shared.doc.body.appendChild(build(shared.doc, heading));
    shared.address.close('title');
    return {
      card: await go([heading, ['a', { id: 'card', 'data-title-ref': 'tmdb-movie-9' }]]),
      heading: await go([heading, ['a', { id: 'other', 'data-title-ref': 'tmdb-movie-8' }]]),
      rows: await go([]),
      shared: shared.doc.activeElement.id,
    };
  },

  async playLinks() {
    const follow = (url, href, type) => {
      const p = open(makeTab(url));
      const a = p.doc.body.appendChild(build(p.doc, ['a', { href }]));
      p.doc.listeners[type].forEach((fn) => fn({ target: a }));
      const to = new URL(a.getAttribute('href'), 'http://mm');
      return [to.pathname, to.searchParams.get('resume'), to.searchParams.get('from')];
    };
    const old = '/watch/play/7?resume=1&from=%2Fwatch%23title%3Dmovie-7';
    return [
      follow('/watch?genre=action&decade=1990s#title=movie-7', old, 'click'),
      follow('/watch?q=a%26b', old, 'auxclick'),
      follow('/watch?all=movies#shelf', '/watch/play/7', 'contextmenu'),
      follow('/watch?all=movies', '/watch/movie/7', 'click'),
    ];
  },

  // Whatever opens closes a card's preview; a title's details grow out of it.
  async closesThePreview() {
    const p = open(makeTab('/watch'));
    let closed = 0;
    p.ctx.MMWatch.preview = { close() { closed++; } };
    const after = (name, url) => { p.address.push(name, url); return closed; };
    return [after('grid', '/watch?all=movies'), after('title', '/watch?all=movies#title=movie-1'), after(null, '/watch')];
  },

  async nestedBackAndForward() {
    const p = open(makeTab('/watch'));
    grid(p, 'movies'); title(p, 'movie-1'); trailer(p);
    const pushed = p.took();
    const top = p.address.top();
    const back = [];
    for (let i = 0; i < 3; i++) { await p.step(-1); back.push([p.at(), ...p.took()]); }
    const forward = [];
    for (let i = 0; i < 3; i++) { await p.step(1); forward.push([p.at(), ...p.took()]); }
    await p.step(-3);
    return { pushed, top, back, forward, all: p.took() };
  },

  async closeStepsPastWhatStandsOnIt() {
    const p = open(makeTab('/watch?q=x'));
    grid(p, 'movies'); title(p, 'movie-1'); trailer(p);
    p.took(); p.tab.calls.length = 0;
    p.address.close('title');
    await settle();
    return { calls: p.tab.calls, at: p.at(), log: p.took(), top: p.address.top() };
  },

  async sharedLink() {
    const p = open(makeTab('/watch?all=movies&sort=az#title=movie-1'));
    const opened = p.took();
    p.address.close('title');
    const title = [p.at(), ...p.took()];
    p.address.back('grid');
    return { opened, title, grid: [p.at(), ...p.took()], entries: p.tab.entries.length, calls: p.tab.calls };
  },

  async sharedTitleWithATrailerOverIt() {
    const p = open(makeTab('/watch#title=movie-1'));
    trailer(p); p.took();
    p.address.close('title');
    await settle();
    return { calls: p.tab.calls, at: p.at(), index: p.tab.index, log: p.took() };
  },

  async closingWhatWasNotPushedLeavesTheEntryUnder() {
    const p = open(makeTab('/watch'));
    grid(p, 'movies');
    p.address.replace('search', p.address.url({ q: 'amber' }));
    p.took(); p.tab.calls.length = 0;
    p.address.close('search');
    return { at: p.at(), calls: p.tab.calls, log: p.took(), top: p.address.top() };
  },

  async filtersReplaceAndViewsPush() {
    const p = open(makeTab('/watch'));
    p.address.push('explore', p.address.url({ genre: 'action' }));
    p.address.replace('explore', p.address.url({ type: 'movie' }));
    p.address.replace('explore', p.address.url({ decade: '1990' }));
    const entries = p.tab.entries.length;
    p.address.push('explore', p.address.url({ genre: null, type: null, decade: null, person: '7' }));
    const own = p.took();
    p.address.back('explore');
    await settle();
    const one = [p.at(), ...p.took()];
    await p.step(1);
    p.took();
    p.address.close('explore');
    await settle();
    return { entries, own, one, all: [p.at(), ...p.took()] };
  },

  async anotherViewClosesTheGrid() {
    const p = open(makeTab('/watch'));
    grid(p, 'movies');
    p.address.push('list', '/watch?view=list&q=a');
    const list = p.took();
    p.address.push(null, '/watch');
    return { list, rows: p.took() };
  },

  async reloadKeepsTheWayBack() {
    const tab = makeTab('/watch');
    let p = open(tab);
    p.scroll(700);
    grid(p, 'movies');
    p.scroll(1500);
    title(p, 'movie-1');
    p.fire('pagehide');
    p = open(tab);
    const opened = p.took();
    const scroll = p.win.scrollY;
    tab.calls.length = 0;
    p.address.close('grid');
    await settle();
    return { opened, scroll, calls: tab.calls, at: p.at(), log: p.took(), after: p.win.scrollY };
  },

  // A layer that moves on as a Forward opens it: the scroll of the entry left is nothing to put back.
  async aLayerMovesOnAsForwardOpensIt() {
    const p = open(makeTab('/watch'), { onOpen: (name, _v, api) => { if (name === 'explore' && api.moveOn) title(api, 'movie-1'); } });
    p.address.push('explore', p.address.url({ genre: 'action' }));
    p.scroll(300);
    await p.step(-1);
    p.moveOn = true;
    await p.step(1);
    return { at: p.at() };
  },

  async scrollAndFocusComeBack() {
    const p = open(makeTab('/watch'));
    const card = p.doc.body.appendChild(build(p.doc, ['a', { id: 'card' }]));
    p.scroll(900);
    card.focus();
    p.address.push('explore', p.address.url({ genre: 'action' }));
    p.doc.body.focus();
    p.scroll(300);
    await p.step(-1);
    const back = [p.win.scrollY, p.doc.activeElement.id];
    await p.step(1);
    return { back, forward: p.win.scrollY, restoration: p.ctx.history.scrollRestoration };
  },

  // What had the focus was a card's button, and the card is now a screen or more out of sight, with a mouse.
  async focusComesBackToAFarCard() {
    const p = open(makeTab('/watch'));
    p.doc.mouse = true;
    const card = p.doc.body.appendChild(build(p.doc, ['article', { class: 'watch-card' }, ['div', { class: 'card-tools' }, ['button', { class: 'card-tool card-tool--eye', id: 'eye' }]]]));
    card.querySelector('#eye').focus();
    p.address.push('explore', p.address.url({ genre: 'action' }));
    p.doc.body.focus();
    card.classList.add('is-far');
    await p.step(-1);
    return { focus: p.doc.activeElement.id || null };
  },

  async focusALayerPutSomewhereStays() {
    const p = open(makeTab('/watch'));
    const [card, other] = ['card', 'other'].map((id) => p.doc.body.appendChild(build(p.doc, ['a', { id }])));
    card.focus();
    p.address.push('explore', p.address.url({ genre: 'action' }));
    other.focus();
    await p.step(-1);
    return { focus: p.doc.activeElement.id };
  },

  async aLayerThatPlacesTheScroll() {
    const p = open(makeTab('/watch'), { placed: 'grid', placeAt: 640 });
    p.scroll(900);
    grid(p, 'movies');
    await p.step(-1);
    return { scroll: p.win.scrollY };
  },

  async aPageThatGrows() {
    const p = open(makeTab('/watch'));
    p.scroll(900);
    p.address.push('explore', p.address.url({ genre: 'action' }));
    const grow = async (then) => {
      p.win.tallest = 200;
      await p.step(-1);
      const short = p.win.scrollY;
      if (then) then();
      p.frame(4);
      p.win.tallest = 5000;
      p.observers.filter((o) => !o.off).forEach((o) => o.fn());
      p.frame();
      const at = p.win.scrollY;
      await p.step(1);
      return [short, at];
    };
    const left = await grow();
    const taken = await grow(() => { p.fire('wheel'); p.scroll(50); });
    return { left, taken };
  },

  async aStepThatNeverComes() {
    const p = open(makeTab('/watch'));
    title(p, 'movie-1');
    p.tab.lost = true;
    p.took();
    p.address.close('title');
    const before = p.at();
    p.late();
    return { before, at: p.at(), log: p.took() };
  },

  // What a close's *done* hears, and when: the title's value at each call.
  async closeSaysWhenDone() {
    const out = {};
    const watch = (p) => { const said = []; return [said, () => said.push(p.address.value('title'))]; };
    // A step that is made: once the title is shut.
    let p = open(makeTab('/watch'));
    title(p, 'movie-1');
    let [said, done] = watch(p);
    p.address.close('title', done);
    out.madeAtOnce = said.slice();
    await settle();
    out.made = said;
    // A step that never comes: once it is given up and the title shut without it.
    p = open(makeTab('/watch'));
    title(p, 'movie-1');
    p.tab.lost = true;
    [said, done] = watch(p);
    p.address.close('title', done);
    p.late();
    out.lost = said;
    // Waiting behind another step: once its own close is made, not the step before it.
    p = open(makeTab('/watch'));
    title(p, 'movie-1'); trailer(p);
    [said, done] = watch(p);
    p.address.back('trailer');
    p.address.close('title', done);
    await settle();
    out.waited = said;
    // Waiting behind a step that never comes: once that is given up, the title still open.
    p = open(makeTab('/watch'));
    title(p, 'movie-1'); trailer(p);
    p.tab.lost = true;
    [said, done] = watch(p);
    p.address.back('trailer');
    p.address.close('title', done);
    p.late();
    out.waitedLost = said;
    // Waiting, and put aside by a later ask: at once, the title still open.
    p = open(makeTab('/watch'));
    title(p, 'movie-1'); trailer(p);
    [said, done] = watch(p);
    p.address.back('trailer');
    p.address.close('title', done);
    p.address.back('trailer');
    out.putAside = said.slice();
    await settle();
    out.putAsideAfter = said;
    // Nothing to close: at once.
    p = open(makeTab('/watch'));
    [said, done] = watch(p);
    p.address.close('title', done);
    out.nothing = said;
    return out;
  },

  async twoClosesInARow() {
    const p = open(makeTab('/watch'));
    title(p, 'movie-1'); trailer(p);
    p.took();
    p.address.back('trailer');
    p.address.close('title');
    await settle();
    return { at: p.at(), index: p.tab.index, log: p.took() };
  },

  async aTitleOpenedWhileAnotherCloses() {
    const p = open(makeTab('/watch'));
    title(p, 'movie-1');
    p.took();
    p.address.close('title');
    openTitle(p, 'movie-2');
    await settle();
    return { entries: entries(p), log: p.took() };
  },

  async aPanelOpenedOverAClosingTitle() {
    const p = open(makeTab('/watch'));
    title(p, 'movie-1');
    p.address.close('title');
    const panel = () => { if (p.address.still(panel)) p.address.push('search', p.address.url({ q: 'x' })); };
    panel();
    await settle();
    const opened = entries(p);
    p.address.close('search');
    await settle();
    return { opened, closed: entries(p) };
  },

  async anOpeningWhileAStepThatNeverComes() {
    const p = open(makeTab('/watch'));
    title(p, 'movie-1');
    p.tab.lost = true;
    p.address.close('title');
    openTitle(p, 'movie-2');
    const before = p.at();
    p.late();
    return { before, at: p.at(), title: p.address.value('title') };
  },

  async twoClosesThenAnOpening() {
    const p = open(makeTab('/watch'));
    title(p, 'movie-1'); trailer(p);
    p.took();
    p.address.back('trailer');
    p.address.close('title');
    openTitle(p, 'movie-2');
    await settle();
    return { entries: entries(p), log: p.took() };
  },

  async twoBacksInARow() {
    const tab = makeTab('/downloads');
    tab.entries.push({ url: '/watch', state: null });
    tab.index = 1;
    const p = open(tab);
    grid(p, 'movies');
    p.address.back('grid');
    p.address.back('grid');
    await settle();
    await settle();
    return { at: p.at(), calls: tab.calls.filter((c) => /^go/.test(c)) };
  },

  async aFollowedLink() {
    const p = open(makeTab('/watch'));
    grid(p, 'movies');
    // The browser's own entry for a link in the page, with no state.
    p.tab.entries = p.tab.entries.slice(0, p.tab.index + 1).concat({ url: '/watch?all=movies#shelf-evicted', state: null });
    p.took();
    await p.step(1);
    const opened = p.took();
    p.address.close('shelf');
    const closed = [p.at(), ...p.took()];
    return { opened, closed };
  },

  async aLayerThatFails() {
    const p = open(makeTab('/watch?all=movies#title=movie-1'), { fails: 'grid' });
    let thrown = 0;
    p.timers.forEach((t) => { try { t.fn(); } catch (e) { thrown++; } });
    return { log: p.took(), thrown };
  },

  async aTitleUnderANewRef() {
    const p = open(makeTab('/watch'), { onOpen: (name, v, api) => {
      if (v === 'tmdb-movie-5') api.address.replace('title', api.address.url({}, 'title=movie-9'));
    } });
    title(p, 'tmdb-movie-5'); trailer(p);
    p.address.replace('title', p.address.url({}, 'title=movie-9'));
    const under = p.address.top();
    p.took();
    await p.step(-1);
    return { under, at: p.at(), value: p.address.value('title'), log: p.took() };
  },

  async samePushTwice() {
    const p = open(makeTab('/watch'));
    grid(p, 'movies'); grid(p, 'movies');
    return { entries: p.tab.entries.length };
  },

  async todaysLinks() {
    const start = (url) => { const p = open(makeTab(url)); return [p.at(), ...p.took()]; };
    const p = open(makeTab('/watch?row=recommended&q=a b#title=movie-1'));
    return {
      links: ['/watch', '/watch?q=amber', '/watch?view=list&sort=size_desc&q=amber', '/watch#title=movie-1', '/watch?all=nothing', '/watch#shelf-reclaimable'].map(start),
      url: [p.address.url({ row: null }), p.address.url({ q: null }, ''), p.address.url({}, 'shelf')],
    };
  },

  async beforeStart() {
    const p = open(makeTab('/watch#recommendation-7'), { unstarted: true });
    p.address.replace(null, p.address.url({}, 'title=rec-7'));
    const before = p.took();
    p.address.start();
    return { before, after: p.took() };
  },

  async noStorage() {
    const p = open(makeTab('/watch'), { noStorage: true });
    grid(p, 'movies');
    p.fire('pagehide');
    await p.step(-1);
    return { log: p.took() };
  },

  async typing() {
    const p = open(makeTab('/watch'));
    grid(p, 'movies');
    let writes = 0;
    const real = p.ctx.history.replaceState;
    p.ctx.history.replaceState = function (...a) { writes++; return real.apply(this, a); };
    for (const q of ['a', 'am', 'amb']) p.address.replace('search', p.address.url({ q }));
    return { writes, at: p.at() };
  },

  // What held the focus on a page that is drawn anew each time, round after round.
  async pagesThatGo() {
    const p = open(makeTab('/watch'));
    const held = [];
    const page = (params) => {
      const node = p.doc.body.appendChild(build(p.doc, ['a', {}]));
      node.focus();
      p.address.push('explore', p.address.url(params));
      node.remove();
      held.push(new WeakRef(node));
      p.doc.activeElement = p.doc.body;
    };
    for (let i = 0; i < 5; i++) {
      page({ genre: 'action', person: null });
      page({ genre: null, person: String(i) });
      await p.step(-1);
      await p.step(-1);
    }
    await p.step(1);
    await settle();
    v8.setFlagsFromString('--expose-gc');
    vm.runInNewContext('gc')();
    return { held: held.filter((r) => r.deref()).length };
  },

  // The same, on and on and never back: every entry stays, and what it had the focus on is gone.
  async pagesThatGoOn() {
    const p = open(makeTab('/watch'));
    const held = [];
    const page = (person) => {
      const node = p.doc.body.appendChild(build(p.doc, ['a', {}]));
      node.focus();
      p.address.push('explore', p.address.url({ person }));
      node.remove();
      held.push(new WeakRef(node));
      p.doc.activeElement = p.doc.body;
    };
    for (let i = 0; i < 5; i++) page(String(i));
    p.address.push('explore', p.address.url({ person: '9' }));
    await settle();
    v8.setFlagsFromString('--expose-gc');
    vm.runInNewContext('gc')();
    return { held: held.filter((r) => r.deref()).length };
  },

  // Going forward and back again and again leaves what is still under it known after a reload.
  async entriesThatGo() {
    const tab = makeTab('/watch');
    let p = open(tab);
    p.scroll(700);
    grid(p, 'movies');
    for (let i = 0; i < 60; i++) {
      p.address.push('explore', p.address.url({ genre: 'g' + i }));
      p.scroll(10);
      await p.step(-1);
    }
    p.fire('pagehide');
    p = open(tab);
    await p.step(-1);
    return { scroll: p.win.scrollY };
  },

  // A deep link to the pane: an entry of the page without it goes under, so Back closes it and stays.
  async paneDeepLinked() {
    const tab = makeTab('/?you=settings&x=1');
    const p = open(tab, { pane: {} });
    const opened = p.took();
    const entries = tab.entries.map((e) => e.url);
    await p.step(-1);
    const back = [p.at(), p.took()];
    tab.entries = [{ url: '/?you=profile', state: tab.entries[1].state }];
    tab.index = 0;
    const again = open(tab, { pane: {} });
    return { opened, entries, back, reloaded: tab.entries.length, still: again.took() };
  },

  // Back while the pane holds the step: the step is taken back, and made again only when let go.
  async paneHoldsBack() {
    const tab = makeTab('/');
    let answer;
    const p = open(tab, { pane: { leave: () => new Promise((r) => { answer = r; }) } });
    p.address.push('pane', '/?you=profile');
    p.address.push('pane', '/?you=settings');
    p.took();
    await p.step(-1);
    const asked = [p.at(), p.took(), tab.calls.slice(-1)[0]];
    answer(false);
    await p.settle();
    const kept = [p.at(), p.took()];
    await p.step(-2);
    const twice = [p.at(), p.took()];
    answer(true);
    await p.settle();
    return { asked, kept, twice, let: [p.at(), p.took(), tab.calls.slice(-1)[0]] };
  },

  // Closing the pane steps back past it at once, asking nothing on the way.
  async paneClosesWithoutAsking() {
    const tab = makeTab('/');
    const p = open(tab, { pane: { leave: () => new Promise(() => {}) } });
    p.address.push('pane', '/?you=profile');
    p.address.push('pane', '/?you=settings');
    p.took();
    p.address.close('pane');
    await p.settle();
    return { at: p.at(), log: p.took() };
  },

  // Back over a link the browser followed itself: its entry stands after those the page pushed.
  async focusUnderAFollowedLink() {
    const p = open(makeTab('/watch'));
    const card = p.doc.body.appendChild(build(p.doc, ['a', { id: 'card' }]));
    grid(p, 'movies');
    card.focus();
    title(p, 'movie-1');
    p.tab.entries = p.tab.entries.slice(0, p.tab.index + 1).concat({ url: '/watch?all=movies#shelf-evicted', state: null });
    await p.step(1);
    p.address.push('explore', '/watch?genre=action');
    p.doc.activeElement = p.doc.body;
    await p.step(-3);
    return { at: p.at(), focus: p.doc.activeElement.id || null };
  },

  /* ── Paths ── */

  // The server's own vectors: the bar names a title as the server's links do.
  async sharedVectors() {
    const vectors = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../../../fixtures/title_paths.json'), 'utf8'));
    const p = open(makeTab('/'));
    return {
      slugs: vectors.slugs.map(([text]) => p.address.slug(text)),
      paths: vectors.paths.map((v) => {
        const p = open(makeTab('/'));
        p.address.name(v.ref, v.title, v.year, v.kind);
        const at = '/#title=' + v.ref + (v.season ? '&season=' + v.season : '');
        return [p.address.path(at), p.address.plain(v.path) === at];
      }),
    };
  },

  // Each kind of path opens what its old address opened, and shows as it was typed.
  async typedPaths() {
    return ['/movie/her-2013-1', '/show/x-1/season-2', '/storage/evicted', '/search?q=heat', '/genre/action?type=movie',
      '/person/12-jane-doe', '/all/movies?sort=az', '/movie/1?all=movies', '/show/nope', '/person/9010-Silas-Thorne',
      '/person/9010-%C3%A9', '/genre/Drama'].map((at) => {
      const p = open(makeTab(at));
      return [at, p.took(), p.at(), p.address.location().search + p.address.location().hash];
    });
  },

  async paneAndPagePaths() {
    const p = open(makeTab('/'));
    return ['/downloads', '/library', '/history?user=4&page=2', '/settings/integrations/plex', '/account', '/profile?h=x']
      .map((at) => [at, p.address.plain(at), p.address.path(p.address.plain(at))]);
  },

  // With the pane on the page, each of its places is a path, and the disk's old addresses are its own.
  async panePlaces() {
    const p = open(Object.assign(makeTab('/'), { paned: true }));
    return ['/storage', '/storage/films', '/#storage', '/#storage-evicted', '/?dl=1', '/tvs/pair', '/settings/users/3',
      '/downloads/copies/movie-12:better', '/settings/libraries/not-taken/library-2', '/storage/activity']
      .map((at) => [at, p.address.path(p.address.plain(at))]);
  },

  // A malformed percent escape in a title's hash is not a title.
  async malformedHash() {
    const p = open(makeTab('/#title=%E0%A4%A'));
    return { at: p.at(), took: p.took() };
  },

  // An old ?/# link opens as before, then the bar shows its path, with no entry of its own.
  async oldLinks() {
    return ['/?all=movies#title=movie-1', '/#storage-reclaimable', '/?q=heat', '/?genre=action&type=movie', '/?you=history&h=user%3D4'].map((at) => {
      const p = open(makeTab(at), { pane: {} });
      return [p.took(), p.at(), p.tab.entries.length];
    });
  },

  // The number decides: a wrong name opens the title, and its name puts the bar right in place.
  async wrongName() {
    const p = open(makeTab('/movie/wrong-name-77'));
    const opened = p.took();
    p.address.name('movie-77', 'Amélie', 2001);
    const named = p.at();
    p.address.name('movie-78', 'Other', 1999);
    return { opened, named, other: p.at(), entries: p.tab.entries.length, calls: p.tab.calls };
  },

  // The id decides a person's path too: any name opens them, and theirs puts the bar right.
  async wrongPersonName() {
    const p = open(makeTab('/person/9010-Silas-Thorne'));
    const opened = p.took();
    p.address.name('person-9010', 'Silas Thorne');
    return { opened, named: p.at(), entries: p.tab.entries.length };
  },

  async pushAndBackByPath() {
    const p = open(makeTab('/'));
    grid(p, 'movies');
    p.address.name('movie-1', 'Heat', 1995);
    title(p, 'movie-1');
    const pushed = p.tab.calls.slice();
    p.took();
    await p.step(-1);
    const back = [p.at(), p.took()];
    await p.step(1);
    return { pushed, back, forward: [p.at(), p.took()] };
  },

  async playFromPath() {
    const p = open(makeTab('/show/severance-9#shelf'));
    const a = p.doc.body.appendChild(build(p.doc, ['a', { href: '/watch/play/7' }]));
    p.doc.listeners.click.forEach((fn) => fn({ target: a }));
    const grid = open(makeTab('/all/movies#shelf-evicted'));
    const b = grid.doc.body.appendChild(build(grid.doc, ['a', { href: '/watch/play/7' }]));
    grid.doc.listeners.click.forEach((fn) => fn({ target: b }));
    return [a.getAttribute('href'), b.getAttribute('href')];
  },
};

const name = process.argv[2];
if (!scenarios[name]) { console.error('unknown scenario ' + name); process.exit(2); }
scenarios[name]().then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
