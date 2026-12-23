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
  const frames = [];
  const ctx = { document: doc, performance: { now: () => clock.now }, requestAnimationFrame: (fn) => { frames.push(fn); } };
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
    doc, clock, dom, button,
    pass: (ms) => { clock.now += ms; },
    // *ms* later the browser draws the next frame.
    frame(ms) { clock.now += ms; frames.splice(0).forEach((fn) => fn()); },
    // A press that begins *after* ms from now and lets go 60 ms later. Whether it reached its button.
    tap(target, after, detail = 1) { clock.now += after || 0; fire(doc, target, 'pointerdown'); clock.now += 60; return press(target, { detail }); },
    // Enter on *target*: whether it reached it, by the click a browser makes of a key nobody stopped.
    key(target, repeat, key = 'Enter') {
      let stopped = false;
      fire(doc, target, 'keydown', { key, repeat, preventDefault() { stopped = true; } });
      return !stopped && press(target, { detail: 0 });
    },
    letGo(target) { fire(doc, target, 'keyup'); },
    click: (target) => press(target, { detail: 1 }),
    byScript: (target) => press(target, { detail: 0 }),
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
  /* A list drawn again as the panel it is in still rises: a button of the panel beside it, and one of the list. */
  boxed() {
    const p = page();
    const close = p.button(0);
    const list = p.doc.body.appendChild(p.doc.createElement('div'));
    const row = list.appendChild(p.button(70));
    const still = p.dom.moving(undefined, list);
    close.top = -40;
    row.top = 30;
    still();
    return [p.tap(close, 100), p.key(row, false), p.tap(row, 0)];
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
  /* Enter opens it, held down or let go; then a tap after a key, a held key on a row that never moved, and on a stepper. */
  keys() {
    const p = page();
    const b = p.button(0);
    const opened = p.key(b, false);
    p.dom.placed(b);
    const held = [p.key(b, true), (p.pass(5000), p.key(b, true))];
    p.letGo(b);
    const row = p.button(70);
    const above = p.button(140);
    const rows = [p.key(row, false), p.key(row, true), p.key(above, true), (p.letGo(row), p.key(above, false))];
    p.letGo(above);
    const step = p.button(210);
    step.setAttribute('data-repeats', '');
    const stepper = [p.key(step, false), p.key(step, true), p.key(step, true), p.key(above, true)];
    p.letGo(step);
    const field = p.doc.body.appendChild(p.doc.createElement('textarea'));
    field.addEventListener('click', () => {});
    const typed = (() => { const seen = []; field.addEventListener('keydown', () => seen.push(1)); p.key(field, false); p.key(field, true); p.key(field, true, ' '); return seen.length; })();
    const q = page();
    const c = q.button(0);
    q.tap(c);
    const still = q.dom.moving();
    c.top = 70;
    q.key(c, false);
    still();
    return { opened, held, afresh: p.key(b, false), rows, stepper, typed, tapAfterKey: q.tap(c, 310) };
  },
  /* A question asked by a click: the second click of a double click, *gap* ms after the first, and one of its own. */
  question() {
    const second = (gap, detail) => { const p = page(); const b = p.button(0); p.tap(b); p.dom.placed(b.parentNode, 'question'); return p.tap(b, gap - 60, detail); };
    return { doubled: [407, 461, 600].map((gap) => second(gap, 2)), own: second(461, 1) };
  },
  /* Three taps 190 ms apart and one more: the third is no sooner heard than the second. */
  triple() {
    const p = page();
    const b = p.button(0);
    p.tap(b);
    p.dom.placed(b);
    return [130, 130, 130].map((gap) => p.tap(b, gap));
  },
  /* A button that settles for good, which the first of a run of taps brought under the finger:
     *taps* in all, *gap* ms apart, and one more 700 ms after the last. */
  settles() {
    const brought = (name, final = true) => {
      const p = page();
      const [gone, next] = [p.button(70), p.button(140, name)];
      if (final) next.setAttribute('data-final', '');
      p.tap(gone);
      const still = p.dom.moving();
      gone.remove();
      next.top = 70;
      still();
      return { p, next };
    };
    const run = (gap, taps, final) => {
      const { p, next } = brought('Keep', final);
      const during = [...Array(taps - 1)].map(() => p.tap(next, gap - 60));
      return { during, after: p.tap(next, 640) };
    };
    const key = (() => { const { p, next } = brought('Keep'); return p.key(next, false); })();
    // Drawn anew under the finger with the very name of the one that went.
    const anew = (() => {
      const p = page();
      const old = p.button(70, 'Keep 1 file');
      old.setAttribute('data-final', '');
      p.tap(old);
      const still = p.dom.moving();
      old.remove();
      const fresh = p.button(70, 'Keep 1 file');
      fresh.setAttribute('data-final', '');
      still();
      return p.tap(fresh, 390);
    })();
    // One that stayed where it was takes its tap as any other.
    const stayed = (() => {
      const p = page();
      const [a, b] = [p.button(0), p.button(70)];
      b.setAttribute('data-final', '');
      p.tap(a);
      return p.tap(b, 90);
    })();
    return { four: run(150, 4), three: run(250, 3), between: run(200, 3), ordinary: run(150, 4, false), key, anew, stayed };
  },
  /* Taps every 350 ms on what the first of them opened. */
  steady() {
    const p = page();
    const b = p.button(0);
    p.tap(b);
    p.dom.placed(b);
    return [1, 2, 3, 4].map(() => p.tap(b, 290));
  },
  /* A view scrolled once and then held where it is for twenty slow frames: a press while it is held, one as it is let
     go, one soon after the scroll, and one soon after the button jumps again late on. */
  held() {
    const scrolled = () => {
      const p = page();
      const b = p.button(200);
      const still = p.dom.moving();
      b.top = 70;
      p.frame(16);
      return { p, b, still };
    };
    const hold = (s, frames) => { for (let i = 0; i < frames; i += 1) s.p.frame(70); return s; };
    const midway = (() => { const s = hold(scrolled(), 6); return s.p.tap(s.b, 100); })();
    const letGo = (() => { const s = hold(scrolled(), 20); s.still(); return s.p.tap(s.b, 0); })();
    const soon = (() => { const s = scrolled(); s.p.frame(40); return s.p.tap(s.b, 60); })();
    const again = (() => { const s = hold(scrolled(), 10); s.b.top = 250; s.p.frame(16); s.b.top = 70; s.p.frame(16); hold(s, 2); s.still(); return s.p.tap(s.b, 0); })();
    return [midway, letGo, soon, again];
  },
  /* A row unfolded, which slides those below for 340 ms: a button of one pressed, and a row that only unfolds. */
  unfolded() {
    const go = (how, opener, gap) => {
      const p = page();
      const [row, below] = [p.button(0), p.button(70)];
      if (opener) below.setAttribute('aria-expanded', 'false');
      p.tap(row);
      const still = p.dom.moving(how);
      below.top = 170;
      if (gap > 400) { p.pass(340); still(); }
      return p.tap(below, gap > 400 ? gap - 400 : gap - 60);
    };
    return { mine: [250, 450, 600].map((gap) => go('mine', false, gap)), answer: go(undefined, false, 600), opener: go(undefined, true, 450) };
  },
  /* Enter held until it repeats, and let go where the page does not hear it: then a click with no press behind it, as a
     screen reader or the page's own click() makes, and the same while the key is still down. */
  releaseUnheard() {
    const p = page();
    const b = p.button(0);
    p.key(b, false);
    const repeated = p.key(b, true);
    const other = p.button(70);
    return { repeated, click: p.byScript(other), later: (p.pass(60000), p.byScript(b)) };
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
