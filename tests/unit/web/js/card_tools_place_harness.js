// Runs watch/card-tools.js against the fake DOM on a 390 x 844 screen whose top edge keeps 47px clear
// (a phone's safe area) and whose other edges keep 8px, as the levels' scroll-margin says. Each case
// puts a card's thumb at a given box, opens the levels and prints, as JSON, where they were placed
// (their top and left, from the inset set on them), the point they grow from, and whether they went
// into the top layer. The levels are 54px wide and 186px tall.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const { Node, makeDocument, build, click } = require('./fake_dom');

const EDGES = { scrollMarginTop: '47px', scrollMarginRight: '8px', scrollMarginBottom: '8px', scrollMarginLeft: '8px' };
const isLevels = (n) => n.classList && n.classList.contains('rate--lift');
const placed = (n) => {
  const m = /^(-?[\d.]+)px auto auto (-?[\d.]+)px$/.exec(n.style.inset || '');
  return m ? { top: Number(m[1]), left: Number(m[2]) } : null;
};
for (const [name, size] of [['offsetWidth', 54], ['offsetHeight', 186]]) {
  const own = Object.getOwnPropertyDescriptor(Node.prototype, name).get;
  Object.defineProperty(Node.prototype, name, { get() { return isLevels(this) ? size : own.call(this); } });
}
const box = Node.prototype.getBoundingClientRect;
Node.prototype.getBoundingClientRect = function () {
  if (isLevels(this)) {
    const at = placed(this) || { top: 500, left: 300 };
    return { top: at.top, left: at.left, right: at.left + 54, bottom: at.top + 186, width: 54, height: 186 };
  }
  return this.thumbBox || box.call(this);
};

let watch = null;
function open(thumbBox, { topLayer = true, moveTo, settleTo, removeCard } = {}) {
  const doc = makeDocument();
  doc.documentElement.clientWidth = 390;
  const row = build(doc, ['section', { class: 'watch-row' }]);
  doc.body.appendChild(row);
  row.appendChild(build(doc, ['article', { class: 'watch-card', 'data-tmdb-ref': 'tmdb-movie-10' },
    ['a', { class: 'watch-card__link' }, ['span', { class: 'watch-card__title' }, 'Fieldwork']],
    ['div', { class: 'card-tools' }, ['button', { class: 'card-tool card-tool--thumb', 'data-card-rate': '' }]]]));
  const ctx = {
    document: doc, console, JSON, Array, Object, String, Math, Promise, WeakMap, Error, parseFloat, parseInt, Number, Date,
    setTimeout: () => 0,
    clearTimeout() {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    getComputedStyle: (n) => Object.assign({ getPropertyValue: () => '', display: 'block', opacity: '1', transform: 'none', visibility: 'visible' }, isLevels(n) ? EDGES : {}),
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame: (fn) => fn(),
    performance: { now: () => 1e6 },
    IntersectionObserver: class { observe() {} unobserve() {} disconnect() {} },
    MutationObserver: class { constructor(fn) { watch = fn; } observe() {} disconnect() {} },
    MM: { api: { get: () => Promise.resolve({ ratings: {} }), put: () => Promise.resolve({}) } },
    innerHeight: 844,
    innerWidth: 390,
    addEventListener() {},
    removeEventListener() {},
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  ['core/dom.js', 'watch/core.js', 'ratings.js', 'watch/card-tools.js']
    .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  const thumb = doc.querySelector('[data-card-rate]');
  thumb.thumbBox = thumbBox;
  let shown = false;
  if (topLayer) Node.prototype.showPopover = function () { shown = true; };
  else delete Node.prototype.showPopover;
  click(doc, thumb);
  const levels = doc.querySelector('.rate--lift');
  if (moveTo) {
    thumb.thumbBox = moveTo;
    (doc.listeners.scroll || []).forEach((fn) => fn({ target: doc }));
  }
  if (settleTo) {
    thumb.thumbBox = settleTo;
    const card = doc.querySelector('.watch-card');
    (card.listeners.transitionend || []).forEach((fn) => fn({ target: card, propertyName: 'opacity' }));
    (card.listeners.transitionend || []).forEach((fn) => fn({ target: card, propertyName: 'transform' }));
  }
  if (removeCard) {
    doc.querySelector('.watch-card').remove();
    watch([]);
  }
  return {
    shut: thumb.getAttribute('aria-expanded') === 'false',
    rowLifted: row.classList.contains('has-lifted'),
    at: placed(levels), from: [levels.style['--ox'], levels.style['--oy']], topLayer: shown };
}

const thumbAt = (left, top) => ({ left, top, right: left + 30, bottom: top + 28, width: 30, height: 28 });

process.stdout.write(JSON.stringify({
  middle: open(thumbAt(281, 374)),
  nearTop: open(thumbAt(281, 154)),
  offLeft: open(thumbAt(-15, 374)),
  offRight: open(thumbAt(370, 374)),
  scrolled: open(thumbAt(281, 374), { moveTo: thumbAt(181, 474) }),
  scrolledAway: open(thumbAt(281, 374), { moveTo: thumbAt(281, -60) }),
  scrolledBelow: open(thumbAt(281, 374), { moveTo: thumbAt(281, 900) }),
  settled: open(thumbAt(281, 374), { settleTo: thumbAt(281, 371) }),
  removed: open(thumbAt(281, 374), { removeCard: true }),
  noTopLayer: open(thumbAt(281, 374), { topLayer: false }),
}));
