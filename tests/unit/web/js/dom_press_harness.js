// Runs core/dom.js's guard on a clock moved by hand, and prints as JSON which presses reached their button.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, fire } = require('./fake_dom');

const DOM = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/core/dom.js');

function page() {
  const doc = makeDocument();
  const clock = { now: 5000 };
  const ctx = { document: doc, performance: { now: () => clock.now } };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(DOM, 'utf8'), ctx);
  const dom = ctx.MM.dom;
  let heard = 0;
  const button = (top, name) => {
    const b = doc.body.appendChild(dom.el('button', '', name || 'Row at ' + top));
    b.top = top;
    b.getBoundingClientRect = () => ({ top: b.top, left: 0 });
    b.addEventListener('click', () => { heard += 1; });
    return b;
  };
  const press = (target, e) => { const was = heard; fire(doc, target, 'click', e); return heard > was; };
  return {
    clock, dom, button,
    pass: (ms) => { clock.now += ms; },
    // A press that begins *after* ms from now and lets go 60 ms later. Whether it reached its button.
    tap(target, after) { clock.now += after || 0; fire(doc, target, 'pointerdown'); clock.now += 60; return press(target, { detail: 1 }); },
    key(target, repeat) { fire(doc, target, 'keydown', { repeat }); return press(target, { detail: 0 }); },
    letGo(target) { fire(doc, target, 'keyup'); },
    click: (target) => press(target, { detail: 1 }),
  };
}

const scenarios = {
  /* What a press opens is drawn as it lets go: the next press begins *ms* after the first. */
  drawn() {
    const next = (ms) => { const p = page(); const b = p.button(0); p.tap(b); p.dom.placed(b.parentNode); return p.tap(b, ms - 60); };
    const itself = (ms) => { const p = page(); const b = p.button(0); p.dom.placed(b); return p.tap(b, ms); };
    const under = (() => { const p = page(); const b = p.button(0); p.tap(b); p.dom.placed(p.dom.qa('body')[0] || b.parentNode, true); return [p.tap(b, 200), p.tap(b, 450)]; })();
    return { under, next: [100, 250, 390, 450].map((ms) => next(ms)), itself: [150, 290, 310].map(itself), notDrawn: ((p) => p.tap(p.button(0)))(page()) };
  },
  /* A row goes at a press once the server answers, *late* ms after it, and the next slides to its place for 200 ms:
     pressed *after* ms from when it stopped. The one above never moved. */
  answered() {
    const next = (late, after, which) => {
      const p = page();
      const [above, row, below] = [p.button(0), p.button(70), p.button(140)];
      p.tap(row);
      p.pass(late);
      const still = p.dom.moving();
      p.pass(200);
      below.top = 70;
      still();
      return p.tap(which === 'above' ? above : below, after);
    };
    return { late: [100, 290, 310].map((ms) => next(1000, ms)), soon: [100, 310].map((ms) => next(20, ms)), above: next(1000, 50, 'above') };
  },
  /* As it slides, and as rows are drawn anew where they stood or elsewhere. */
  sliding() {
    const p = page();
    const [stays, comes] = [p.button(0), p.button(70)];
    const still = p.dom.moving();
    comes.top = 40;
    const midway = [p.tap(stays, 500), p.tap(comes, 500)];
    still();
    p.pass(5000);
    const again = p.dom.moving();
    [stays, comes].forEach((b) => b.remove());
    const [same, moved, fresh] = [p.button(0, 'Row at 0'), p.button(0, 'Row at 70'), p.button(210)];
    again();
    return { midway, anew: [same, moved, fresh].map((b) => { const got = p.click(b); return got; }) };
  },
  /* Drawn again with nothing moved, as by a poll, over and over since a row came. */
  polled() {
    const p = page();
    const b = p.button(70);
    p.tap(b);
    const still = p.dom.moving();
    b.top = 0;
    still();
    for (let i = 0; i < 5; i += 1) { p.pass(100); p.dom.moving()(); }
    return p.tap(b);
  },
  /* Enter opens it, held down or let go; then a tap after a key, and a held key on what has been there all along. */
  keys() {
    const p = page();
    const b = p.button(0);
    const opened = p.key(b, false);
    p.dom.placed(b);
    const held = [p.key(b, true), (p.pass(5000), p.key(b, true))];
    p.letGo(b);
    const other = p.button(70);
    const stepper = [p.key(other, false), p.key(other, true)];
    const q = page();
    const c = q.button(0);
    q.tap(c);
    const still = q.dom.moving();
    c.top = 70;
    q.key(c, false);
    still();
    return { opened, held, afresh: p.key(b, false), stepper, tapAfterKey: q.tap(c, 310) };
  },
  /* A screen reader's click, with no pointer event of its own, long after the last press. */
  reader() {
    const p = page();
    const b = p.button(0);
    p.tap(b);
    p.pass(100);
    p.dom.placed(b);
    p.pass(3000);
    return p.click(b);
  },
};

console.log(JSON.stringify(Object.fromEntries(Object.entries(scenarios).map(([name, run]) => [name, run()]))));
