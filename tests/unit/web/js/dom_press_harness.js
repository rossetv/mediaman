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

/* What a press opens is drawn 60 ms after that press began: the next, *ms* after the first. */
function drawn() {
  const second = (ms) => { const p = page(); const b = p.button(0); p.tap(b, 0); p.dom.placed(b.parentNode); return p.tap(b, ms - 60); };
  const itself = (ms) => { const p = page(); const b = p.button(0); p.clock.now += 5000; p.dom.placed(b); return p.tap(b, ms); };
  return { second: [100, 250, 390].map(second), next: [450, 600].map(second), itself: [150, 290, 310].map(itself) };
}

/* A list worked down: a row goes at a press, 100 ms for the server and 200 to close, and the next is pressed *gap* ms
   after the last, wherever it now is. *redraws* come between, and move nothing. */
function list(gap, redraws) {
  const p = page();
  const buttons = [0, 70, 140].map(p.button);
  const out = [p.tap(buttons[0], 0)];
  for (const n of [1, 2]) {
    p.clock.now += 40;
    const done = p.dom.moving();
    p.clock.now += 200;
    buttons.forEach((b) => { b.top -= 70; });
    done();
    for (let i = 0; redraws && i < 3; i += 1) p.dom.moving()();
    out.push(p.tap(buttons[n], gap - 300));
  }
  return out;
}

function slides() {
  const p = page();
  const [stays, comes] = [p.button(0), p.button(70)];
  p.clock.now += 5000;
  const still = p.dom.moving();
  comes.top = 60;
  const midway = [p.tap(stays, 10)];
  p.key(stays, false); // so that the next tap is no double one
  midway.push(p.tap(comes, 0));
  p.key(stays, false);
  comes.top = 5;
  midway.push(p.tap(comes, 40));
  comes.top = 0;
  still();
  return { midway, down: [350, 450, 600].map((gap) => list(gap, false)), redrawn: [350, 450].map((gap) => list(gap, true)) };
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
