// Runs core/dom.js's tooSoon on a clock moved by hand, and prints as JSON whether each press was too soon.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument } = require('./fake_dom');

const DOM = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/core/dom.js');

function page() {
  const doc = makeDocument();
  const clock = { now: 5000 };
  const ctx = { document: doc, performance: { now: () => clock.now } };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(DOM, 'utf8'), ctx);
  const dom = ctx.MM.dom;
  const hear = (type, e) => (doc.listeners[type] || []).forEach((fn) => fn(e || {}));
  const button = (top) => {
    const b = doc.body.appendChild(dom.el('button', '', 'Go'));
    b.top = top;
    b.getBoundingClientRect = () => ({ top: b.top, left: 0 });
    return b;
  };
  return {
    clock, dom, button,
    // A press that begins *after* ms from now and lets go 60 ms later.
    tap(target, after) { clock.now += after; hear('pointerdown'); clock.now += 60; return dom.tooSoon({ target, detail: 1 }); },
    key(target, repeat) { hear('keydown', { repeat }); return dom.tooSoon({ target, detail: 0 }); },
    letGo() { hear('keyup'); },
  };
}

function drawn() {
  const at = (ms) => { const p = page(); const b = p.button(0); p.dom.placed(b.parentNode); return p.tap(b, ms); };
  const p = page();
  const b = p.button(0);
  const before = p.tap(b, 0);
  p.dom.placed(b);
  return { second: [0, 150, 390].map(at), meant: at(400), notPlaced: before, elsewhere: p.tap(p.button(0), 10) };
}

function slides() {
  const p = page();
  const [stays, comes] = [p.button(0), p.button(70)];
  const still = p.dom.moving();
  comes.top = 30;
  const midway = [p.tap(stays, 50), p.tap(comes, 50)];
  comes.top = 0;
  still();
  return { midway, after: [p.tap(stays, 100), p.tap(comes, 100)], later: p.tap(comes, 200), added: p.tap(p.button(0), 0) };
}

function keys() {
  const p = page();
  const b = p.button(0);
  p.dom.placed(b);
  const afresh = p.key(b, false);
  const held = p.key(b, true);
  p.clock.now += 5000;
  const heldLong = p.key(b, true);
  p.letGo();
  return { afresh, held, heldLong, again: p.key(b, false) };
}

/* A screen reader's click, with no pointer event of its own, long after the last press. */
function reader() {
  const p = page();
  const b = p.button(0);
  p.tap(b, 0);
  p.clock.now += 100;
  p.dom.placed(b);
  p.clock.now += 3000;
  return p.dom.tooSoon({ target: b, detail: 1 });
}

console.log(JSON.stringify({ drawn: drawn(), slides: slides(), keys: keys(), reader: reader() }));
