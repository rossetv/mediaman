// Runs watch/core.js and carry.js against the fake DOM: a staging that throws part-way must leave the page as it was.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const { Node, makeDocument, build } = require('./fake_dom');

function load() {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { id: 'ttl' },
    ['div', { class: 'ttl__dim' }],
    ['div', { class: 'ttl__sheet' },
      ['div', { class: 'ttl__hero' }],
      ['h1', { class: 'ttl__title' }, 'Fieldwork One'],
      ['p', { class: 'ttl__meta' }, '2024']]]));
  const card = doc.body.appendChild(build(doc, ['div', { class: 'pv' },
    ['div', { class: 'pv__body' }, ['h3', { class: 'pv__title' }, 'Fieldwork One'], ['p', { class: 'pv__meta' }, '2024'],
      ['button', { class: 'pv__round' }, ['svg', {}, ['mask', { id: 'th-cut-1' }], ['g', { mask: 'url(#th-cut-1)' }]]]]]));
  const ctx = { document: doc, performance: { now: () => 0 }, getComputedStyle: () => ({ opacity: '1' }), innerHeight: 800, MMWatch: {} };
  ctx.window = ctx;
  vm.createContext(ctx);
  ['core/dom.js', 'watch/core.js', 'watch/carry.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  doc.querySelectorAll('.ttl__sheet, .ttl__dim').forEach((n) => { n.style.removeProperty = (k) => { n.style[k] = ''; }; });
  const body = card.querySelector('.pv__body');
  const p = { body, n: card, hint: null, media: card, shell: card };
  return { doc, ctx, p, card, body };
}

const scenarios = {
  // The throw comes after the page was changed: the words under the title are split, the sheet holds a copy.
  async throwsAfterStaging() {
    const h = load();
    const root = h.doc.getElementById('ttl');
    const title = root.querySelector('.ttl__title');
    h.body.getBoundingClientRect = () => { throw new Error('staged'); };
    let threw = false;
    try { h.ctx.MMWatch.carry.stage(h.p); } catch (e) { threw = e.message === 'staged'; }
    const left = (sel) => root.querySelectorAll(sel).length + h.doc.querySelectorAll(sel).length;
    return {
      threw, carried: root.classList.contains('is-carried'), cardCarried: h.card.classList.contains('is-carried'),
      ghost: left('.cry-ghost'), plate: left('.cry-plate'), shade: left('.cry-shade'), title: title.textContent, words: title.querySelectorAll('.cry-word').length,
    };
  },

  // The admin's card beside the text comes with the page, and the card's line goes.
  async adminCard() {
    const h = load();
    const at = { left: 0, top: 0, right: 100, bottom: 20, width: 100, height: 20 };
    Node.prototype.getBoundingClientRect = () => at;
    Node.prototype.getClientRects = () => [at];
    const sheet = h.doc.querySelector('.ttl__sheet');
    const aside = sheet.appendChild(build(h.doc, ['div', { class: 'ttl__head' }, ['div', { class: 'ttl__lead' }, ['aside']]])).querySelector('aside');
    h.body.appendChild(build(h.doc, ['p', { class: 'pv__line' }, 'Not looking yet']));
    Object.defineProperty(sheet.querySelector('.ttl__hero'), 'firstChild', { get: () => null });
    const stage = h.ctx.MMWatch.carry.stage(h.p);
    stage.draw(0);
    const line = h.doc.querySelector('.cry-ghost .pv__line');
    return { aside: /translate\(40px/.test(aside.style.transform), line: line.style.opacity !== undefined && line.classList.contains('cry-move') };
  },

  // The words carried over in the sheet hold a copy of the preview's thumb: its mask is its own.
  async ghostMask() {
    const h = load();
    const sheet = h.doc.querySelector('.ttl__sheet');
    const add = sheet.appendChild.bind(sheet);
    let seen = null;
    sheet.appendChild = (n) => {
      const out = add(n);
      if (n.classList.contains('cry-ghost')) {
        seen = { ids: h.doc.querySelectorAll('mask').map((m) => m.getAttribute('id')), ref: n.querySelector('[mask]').getAttribute('mask'), own: n.querySelector('mask').getAttribute('id') };
      }
      return out;
    };
    h.body.getBoundingClientRect = () => { throw new Error('staged'); };
    try { h.ctx.MMWatch.carry.stage(h.p); } catch (e) { /* only what was staged is looked at */ }
    return seen;
  },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
