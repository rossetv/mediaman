// Runs watch/card-tools.js against the fake DOM, opens a card's levels with the mouse, reads the name
// set over its buttons for a touch screen, resizes and shuts; then asks cover() which of three lines
// beside a level's name lie under it. Level "Not for me" stands from y 180 to 220; its name is 20px
// tall, 7px wide a letter, and ends at x 100. Prints, as JSON, what was read.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const { makeDocument, build, click } = require('./fake_dom');

const doc = makeDocument();
doc.mouse = true;
doc.body.appendChild(build(doc, ['article', { class: 'watch-card', 'data-tmdb-ref': 'tmdb-movie-10' },
  ['a', { class: 'watch-card__link' }, ['span', { class: 'watch-card__poster' }],
    ['span', { class: 'watch-card__title' }, 'Fieldwork']],
  ['div', { class: 'card-tools' }, ['button', { class: 'card-tool card-tool--thumb', 'data-card-rate': '' }]]]));
doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
let hidden = false; // the name's words, as a container query too narrow for them leaves them
const onWindow = {};
const ctx = {
  document: doc, console, JSON, Array, Object, String, Math, Promise, WeakMap, Error, parseFloat, parseInt, Number, Date,
  setTimeout: () => 0,
  clearTimeout() {},
  CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
  getComputedStyle: () => ({ getPropertyValue: () => '', display: 'block', opacity: '1', transform: 'none', visibility: hidden ? 'hidden' : 'visible' }),
  matchMedia: () => ({ matches: true }),
  requestAnimationFrame: (fn) => fn(),
  performance: { now: () => 1e6 },
  IntersectionObserver: class { observe() {} unobserve() {} disconnect() {} },
  MutationObserver: class { observe() {} disconnect() {} },
  MM: { api: { get: () => Promise.resolve({ ratings: {} }), put: () => Promise.resolve({}), delete: () => Promise.resolve({}) } },
  innerHeight: 900,
  innerWidth: 1280,
  addEventListener(t, fn) { (onWindow[t] = onWindow[t] || []).push(fn); },
  removeEventListener() {},
};
ctx.window = ctx;
vm.createContext(ctx);
['core/dom.js', 'watch/core.js', 'ratings.js', 'watch/card-tools.js']
  .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));

// The boxes of a text's words, which a range over it gives: where it stands, or as many as it has.
doc.createRange = () => {
  let node = null;
  return { selectNodeContents(n) { node = n; }, getClientRects: () => node.lines || [node.parentNode.getBoundingClientRect()] };
};
const card = doc.querySelector('.watch-card');
const band = (top, bottom) => () => ({ top, bottom, left: 0, right: 150, width: 150, height: bottom - top });

const thumb = card.querySelector('[data-card-rate]');
thumb.focus();
click(doc, thumb);
const out = { opened: card.classList.contains('is-lifted') };
const named = card.querySelector('.card-over__col').firstChild;
out.named = { cls: named.className, says: named.textContent, hidden: named.getAttribute('aria-hidden') };
(onWindow.resize || []).forEach((fn) => fn());

const levels = card.querySelectorAll('.rate__b');
levels.forEach((b, i) => { b.getBoundingClientRect = band(100 + i * 40, 140 + i * 40); });
const name = card.querySelector('.rate__name');
name.getBoundingClientRect = () => ({ top: 100, bottom: 260, left: 0, right: 100, width: 100, height: 160 });
const words = name.firstChild;
Object.defineProperty(words, 'offsetWidth', { get: () => words.textContent.length * 7 });
words.textContent = 'Not for me';

doc.listeners.keydown.forEach((fn) => fn({
  key: 'Escape', target: doc.activeElement, defaultPrevented: false,
  preventDefault() {}, stopPropagation() {}, stopImmediatePropagation() {},
}));
out.shut = !card.classList.contains('is-lifted');

// Lines beside "Not for me", whose name reaches from 190 to 210 and from x 30 to 100: one left of
// it, one that reaches under it, one above it, and one whose words under it are for a screen reader.
const lines = [[190, 0, 25], [190, 20, 40], [165, 0, 140], [190, 20, 40]].map(([top, left, right], i) => {
  const n = doc.createElement('p');
  n.id = 'line-' + i;
  // In a box as wide as the name and more, which is not what is covered.
  n.getBoundingClientRect = () => ({ top, bottom: top + 20, left: 0, right: 150 });
  const holder = i === 3 ? n.appendChild(doc.createElement('span')) : n;
  if (i === 3) holder.className = 'sr-only';
  holder.appendChild(doc.createTextNode('words')).lines = [{ top, bottom: top + 20, left, right }];
  return n;
});
const covered = () => {
  ctx.MMWatch.cardTools.cover(levels[2], words, lines);
  return lines.filter((n) => n.classList.contains('is-covered')).map((n) => n.id);
};
out.lines = covered();
hidden = true;
out.invisible = covered();
hidden = false;
words.getClientRects = () => [];
out.undrawn = covered();
process.stdout.write(JSON.stringify(out));
