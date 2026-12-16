// Runs core/dom.js's fold over a <details> whose summary carries a swapping label, and prints
// what the label read after each press as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, click, fire } = require('./fake_dom');

const FILE = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/core/dom.js');

function load(reduced, openAtStart) {
  const doc = makeDocument();
  const label = ['span', { 'data-shut-label': 'More settings', 'data-open-label': 'Fewer settings' }, openAtStart ? 'Fewer settings' : 'More settings'];
  doc.body.appendChild(build(doc, ['details', { id: 'd', class: 'fold-more' }, ['summary', { id: 's' }, label]]));
  const details = doc.getElementById('d');
  details.open = openAtStart;
  let finish = null;
  details.animate = () => { const a = { cancel() {} }; finish = () => a.onfinish(); return a; };
  const ctx = {
    document: doc, console, parseFloat, window: null,
    matchMedia: () => ({ matches: reduced }),
    getComputedStyle: () => ({ getPropertyValue: () => '0.1' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(FILE, 'utf8'), ctx);
  const openNow = ctx.MM.dom.fold(details, doc.getElementById('s'));
  const words = () => doc.getElementById('s').textContent;
  return { doc, details, words, openNow, finish: () => finish() };
}

const scenarios = {
  // Animated: the label changes at the press, while the fold is still moving.
  pressed() {
    const p = load(false, false);
    click(p.doc, p.doc.getElementById('s'));
    const opening = p.words();
    p.finish();
    click(p.doc, p.doc.getElementById('s'));
    const shutting = p.words();
    const stillOpen = p.details.open;
    p.finish();
    return { opening, shutting, stillOpen, shut: p.words(), open: p.details.open };
  },
  // Reduced motion: the browser opens it, and the label follows the press all the same.
  reduced() {
    const p = load(true, false);
    click(p.doc, p.doc.getElementById('s'));
    const opening = p.words();
    p.details.open = true;
    click(p.doc, p.doc.getElementById('s'));
    return { opening, shutting: p.words() };
  },
  // Opened by script (a refused save), it reads as open.
  script() {
    const p = load(false, false);
    p.details.open = true;
    fire(p.doc, p.details, 'toggle');
    return { words: p.words() };
  },
  // A save refused while the fold is closing: it ends open, with the open label, once the animation ends.
  refusedWhileShutting() {
    const p = load(false, true);
    click(p.doc, p.doc.getElementById('s'));
    const shutting = p.words();
    p.openNow();
    p.finish();
    return { shutting, open: p.details.open, words: p.words(), shutCls: p.details.classList.contains('is-shutting') };
  },
};

console.log(JSON.stringify(scenarios[process.argv[2]]()));
