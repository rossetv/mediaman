// Runs Recommended's row of top picks (watch/top-picks.js, on the real core/dom.js, watch/core.js
// and watch/spotlight.js) against the fake DOM and prints the outcome of one scenario as JSON.
// The row's width and its cards' are set here, as the browser would lay them out.
// Usage: node watch_top_picks_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const CARD_W = 200;
const GAP = 16;

function pick(n, extra = {}) {
  return { pick_ref: 'pick-' + n, ref: 'pick-' + n, kind: 'movie', title: 'Pick ' + n, year: 2024, own: true,
    poster_url: '/api/watch/img/tmdb/w342/p' + n + '.jpg', backdrop_url: '/api/watch/img/tmdb/w1280/w' + n + '.jpg',
    reason: 'Because ' + n, tmdb_ref: 'tmdb-movie-' + n, tmdb_id: n, ...extra };
}

function load(opts = {}) {
  const doc = makeDocument();
  const timers = [];
  const shown = [];
  const resized = [];
  const scrolls = new Set();
  const ctx = {
    document: Object.assign(doc, { dispatchEvent: () => {} }), CustomEvent: class {}, console, JSON, Array, Object, String, Promise,
    WeakMap, WeakSet, Date, Error, Map, Set, parseInt, parseFloat, encodeURIComponent, Math,
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].fn = null; },
    getComputedStyle: () => ({ getPropertyValue: () => '', paddingLeft: '0', paddingRight: '0', columnGap: GAP + 'px', flexBasis: CARD_W + 'px', display: 'block' }),
    matchMedia: (q) => ({ matches: /hover: hover/.test(q) ? !opts.touch : false, addEventListener() {}, removeEventListener() {} }),
    requestAnimationFrame: (fn) => fn(),
    MutationObserver: class { observe() {} disconnect() {} },
    ResizeObserver: class { constructor(fn) { resized.push(fn); } observe() {} disconnect() {} },
    innerHeight: 900, scrollX: 0, scrollY: 0,
    MM: { api: { get: () => Promise.resolve({ kind: 'movie', in_library: false, seasons: [], download: { request: { url: '/api/x' } },
        now: { setup: '', outage: null, item: null, copy: null, evicted: null, airs: null, seasons: [] } }),
      post: () => Promise.resolve({}), messageOf: (e, f) => f } },
    UIFeedback: { toast: () => {} },
    addEventListener: (type, fn) => { if (type === 'scroll') scrolls.add(fn); },
    removeEventListener: (type, fn) => { if (type === 'scroll') scrolls.delete(fn); },
  };
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance;
  doc.documentElement.clientWidth = 1400;
  vm.createContext(ctx);
  ['core/dom.js', 'downloads/say.js', 'title/words.js', 'watch/core.js', 'watch/spotlight.js'].forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx));
  // A card as browse.js draws one: its link, which the detail opens by its ref, over its poster.
  ctx.MMWatch.browse = { card: (item) => {
    const card = build(doc, ['article', { class: 'watch-card' },
      ['a', { class: 'watch-card__link', href: '/#title=' + item.pick_ref, 'data-title-ref': item.pick_ref, 'data-pick-ref': item.pick_ref },
        ['div', { class: 'watch-card__poster' }, ['img', { src: item.poster_url, loading: 'lazy' }]]]]);
    // Shown, a card grows from its basis to share what the row has left over.
    const w = opts.grown || CARD_W;
    card.getBoundingClientRect = () => ({ top: 100, bottom: 400, left: 0, right: w, width: w, height: 300 });
    return card;
  } };
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/top-picks.js'), 'utf8'), ctx);
  const box = ctx.MMWatch.topPicks.node(opts.items || [1, 2, 3, 4, 5, 6].map((n) => pick(n)),
    opts.plain ? undefined : { more: 'More picks', shown: (refs) => shown.push(refs) });
  const p = { ctx, doc, box, timers, shown, resized, scrolls };
  if (box) {
    doc.body.appendChild(box);
    p.scroller = box.querySelector('.watch-row__scroll');
    // The row laid out at *w* pixels wide, as its observer is told.
    p.width = (w) => { p.scroller.clientWidth = w; resized.forEach((fn) => fn([])); };
  }
  return p;
}
const open = load;

/* Run the timers set so far, as their time comes. */
function run(p) {
  const due = p.timers.splice(0);
  due.forEach((t) => t.fn && t.fn());
}

const refsOf = (p) => p.scroller.querySelectorAll('.watch-card__link').map((a) => a.getAttribute('data-pick-ref'));
const peek = (p) => p.doc.body.querySelector('.rec-peek');
const isOpen = (p) => !!peek(p) && peek(p).classList.contains('is-open');
const label = (n) => n && (n.getAttribute('aria-label') || n.textContent.trim());
// A focus by the keyboard.
Node.prototype.matches = ((was) => function (sel) {
  if (sel === ':focus-visible') return this.ownerDocument.activeElement === this && !!this.ownerDocument.keyboard;
  return was.call(this, sel);
})(Node.prototype.matches);

function focusKey(p, node) {
  p.doc.keyboard = true;
  node.focus();
  fire(p.doc, node, 'focusin');
}

function key(p, k) { fire(p.doc, p.doc.activeElement, 'keydown', { key: k }); }

const scenarios = {
  // As many as fit the width, recounted as it changes, never wrapped; nothing moves by itself.
  async fits() {
    const p = open();
    const at = (w) => { p.width(w); return refsOf(p); };
    const wide = at(1000);
    const narrow = at(450);
    const widest = at(2400);
    const timersSet = p.timers.filter((t) => t.fn).length;
    return { wide, narrow, widest, shown: p.shown, timersSet,
      ranks: p.box.querySelectorAll('.rec-rank').map((r) => r.textContent), top: p.box.querySelectorAll('.rec-rank--top').length,
      lazy: p.box.querySelectorAll('img[loading]').length, more: p.box.querySelector('.rec-top__more-title').textContent };
  },

  // Cards grown wider than their basis to fill the row: how many fit is still told by the basis,
  // so the row does not lose one each time it is laid out again.
  async grown() {
    const p = open({ grown: 290 });
    const first = (p.width(1000), refsOf(p));
    p.width(1000);
    return { first, again: refsOf(p) };
  },

  // Pointed at, after a breath, a card grows into its preview; leaving it closes it.
  async hover() {
    const p = open();
    p.width(1000);
    const link = p.scroller.querySelectorAll('.watch-card__link')[1];
    fire(p.doc, link, 'pointerover');
    const before = isOpen(p);
    const idle = p.scrolls.size;
    const wait = p.timers[p.timers.length - 1].ms;
    run(p);
    const box = peek(p);
    const out = {
      before, wait, open: isOpen(p), listening: [idle, p.scrolls.size],
      title: box.querySelector('.rec-peek__title').textContent,
      why: box.querySelector('.rec-peek__why').textContent,
      buttons: box.querySelector('.rec-peek__acts').children.map(label),
      art: box.querySelector('.rec-peek__pic > img').getAttribute('src'),
      rank: box.querySelector('.rec-rank').textContent,
    };
    fire(p.doc, link, 'pointerout', { relatedTarget: p.doc.body });
    run(p);
    out.left = isOpen(p);
    out.listening.push(p.scrolls.size);
    return out;
  },

  // Reached by the keyboard it grows; Down goes into its buttons, left and right between them,
  // Up comes back to the card, and Escape there closes it.
  async keys() {
    const p = open();
    p.width(1000);
    const link = p.scroller.querySelectorAll('.watch-card__link')[0];
    focusKey(p, link);
    run(p);
    const out = { open: isOpen(p) };
    key(p, 'ArrowDown');
    out.down = label(p.doc.activeElement);
    key(p, 'ArrowRight');
    out.right = label(p.doc.activeElement);
    key(p, 'ArrowLeft');
    out.left = label(p.doc.activeElement);
    key(p, 'ArrowUp');
    out.up = p.doc.activeElement === link;
    out.stillOpen = isOpen(p);
    key(p, 'Escape');
    out.escaped = isOpen(p);
    return out;
  },

  // Get pressed by the keyboard closes the preview: the focus goes back to its card, which stays shut.
  async getByKey() {
    const p = open();
    p.width(1000);
    const link = p.scroller.querySelectorAll('.watch-card__link')[0];
    focusKey(p, link);
    run(p);
    await settle();
    key(p, 'ArrowDown');
    const pressed = label(p.doc.activeElement);
    // A browser tells of each focus as it comes.
    link.focus = function () { Node.prototype.focus.call(this); fire(p.doc, this, 'focusin'); };
    click(p.doc, p.doc.activeElement);
    run(p);
    const at = p.doc.activeElement === link;
    run(p);
    await settle();
    return { pressed, at, open: isOpen(p) };
  },

  // On a touch screen nothing grows: a tap is the card's own, which opens the title.
  async touch() {
    const p = open({ touch: true });
    p.width(1000);
    const link = p.scroller.querySelectorAll('.watch-card__link')[0];
    fire(p.doc, link, 'pointerover');
    run(p);
    let opened = null;
    p.doc.addEventListener('click', (e) => { opened = e.target.closest('[data-title-ref]').getAttribute('data-title-ref'); });
    click(p.doc, link);
    return { open: isOpen(p), opened };
  },

  // The heading of what follows the row stands only while something follows it.
  async more() {
    const p = open();
    const more = p.box.querySelector('.rec-top__more');
    const seen = (left) => { p.box.setMore(left); return { hidden: !!more.hidden, count: more.querySelector('.rec-top__more-count').textContent }; };
    return { some: seen(3), none: seen(0), again: seen(2) };
  },

  // Only picks are taken; with none there is no row.
  async refs() {
    const some = open({ items: [pick(1), pick(2, { pick_ref: 'movie-9' }), pick(3, { pick_ref: 'pick-x' }), pick(4)] });
    some.width(1000);
    return { kept: refsOf(some), none: open({ items: [pick(1, { pick_ref: 'tmdb-movie-1' })] }).box };
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)), (err) => { console.error(err); process.exit(1); });
