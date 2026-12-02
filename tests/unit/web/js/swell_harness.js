// Runs the real core/swell.js against the fake DOM and prints one scenario's outcome as JSON.
// Usage: node swell_harness.js <scenario> [options as JSON]
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

// An island 300 wide and 40 tall at the page's left edge, with three items: 0-60, 100-260 (wider
// than its swell) and 260-300.
// `single`: the island alone is its one item, as a lone pill is.
function page({ reduced = false, single = false } = {}) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { id: 'bar' },
    ['div', { id: 'isle' }, ['button', { id: 'a' }], ['button', { id: 'b' }], ['button', { id: 'c' }]]]));
  const $ = (id) => doc.getElementById(id);
  const box = (left, width) => () => ({ top: 0, bottom: 40, height: 40, left, right: left + width, width });
  $('isle').getBoundingClientRect = box(0, 300);
  $('a').getBoundingClientRect = box(0, 60);
  $('b').getBoundingClientRect = box(100, 160);
  $('c').getBoundingClientRect = box(260, 40);
  const timers = [];
  const win = {
    frames: [],
    requestAnimationFrame: (fn) => win.frames.push(fn),
    setTimeout: (fn, ms) => timers.push({ fn, ms }),
    clearTimeout: () => {},
    matchMedia: (q) => ({ matches: /reduced-motion/.test(q) ? reduced : false }),
    getComputedStyle: () => ({ borderTopLeftRadius: '999px', backgroundColor: 'rgb(1, 2, 3)', borderLeftWidth: '0px' }),
  };
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'core/swell.js'), 'utf8'), { window: win, document: doc });
  const swell = win.MM.swell.attach($('isle'), single ? {} : { items: () => [$('a'), $('b'), $('c')] });
  let now = 0;
  const blob = () => doc.querySelector('.swell__blob');
  const isleX = () => Number(doc.querySelector('.swell__isle').getAttribute('x'));
  const state = () => ({
    on: $('isle').classList.contains('is-swelled'),
    mid: Number(blob().getAttribute('x') || 0) + Number(blob().getAttribute('width') || 0) / 2 - isleX(),
    tall: Number(blob().getAttribute('height') || 0),
    lean: Number(((blob().getAttribute('transform') || '').split(' ')[2]) || 0),
    left: Number(blob().getAttribute('x') || 0) - isleX(),
    right: Number(blob().getAttribute('x') || 0) + Number(blob().getAttribute('width') || 0) - isleX(),
    room: [doc.querySelector('.swell').style.width, doc.querySelector('.swell').style.height],
  });
  // One frame 1/60 s on, if one is asked for; what the swell is then.
  const frame = () => {
    const fn = win.frames.shift();
    if (fn) fn(now += 1000 / 60);
    return fn ? state() : null;
  };
  const frames = () => { const seen = []; let s; while (seen.length < 400 && (s = frame())) seen.push(s); return seen; };
  const fire = (type, target, extra) => (doc.listeners[type] || []).forEach((fn) => fn({ target, ...extra }));
  return { $, win, swell, state, frame, frames, fire, timers };
}

const scenarios = {
  // Where the swell stands for a pointer at every whole pixel across the island.
  aim() {
    const c = { window: { matchMedia: () => ({ matches: false }) }, document: makeDocument() };
    vm.runInNewContext(fs.readFileSync(path.join(JS, 'core/swell.js'), 'utf8'), c);
    const { aim, spot } = c.window.MM.swell;
    const spots = [spot(0, 60, 50), spot(100, 160, 50), spot(260, 40, 50)];
    const out = [];
    for (let p = -20; p <= 320; p++) out.push(aim(spots, p));
    return { at: out, spots };
  },
  // A mouse comes onto the first item, then moves to the middle of the last.
  move(opts) {
    const p = page(opts);
    p.fire('pointermove', p.$('a'), { pointerType: 'mouse', clientX: 30 });
    const rise = p.frames();
    p.fire('pointermove', p.$('c'), { pointerType: 'mouse', clientX: 280 });
    const flow = p.frames();
    // The same place again asks for no frame.
    p.fire('pointermove', p.$('c'), { pointerType: 'mouse', clientX: 280 });
    const again = p.win.frames.length;
    p.fire('pointerover', p.$('bar'), { pointerType: 'mouse', clientX: 400 });
    const sink = p.frames();
    return { rise, flow, again, sink, after: p.win.frames.length };
  },
  // A mouse comes onto a lone pill, then leaves it.
  pill() {
    const p = page({ single: true });
    p.fire('pointermove', p.$('isle'), { pointerType: 'mouse', clientX: 150 });
    const rise = p.frames();
    p.fire('pointerover', p.$('bar'), { pointerType: 'mouse', clientX: 400 });
    return { rise, sink: p.frames() };
  },
  // A mouse at rest on the first item flicks past the island's far end in a frame.
  flick() {
    const p = page();
    p.fire('pointermove', p.$('a'), { pointerType: 'mouse', clientX: 30 });
    p.frames();
    p.fire('pointermove', p.$('c'), { pointerType: 'mouse', clientX: 299 });
    const there = p.frames();
    p.fire('pointermove', p.$('a'), { pointerType: 'mouse', clientX: 1 });
    return { there, back: p.frames() };
  },
  // A mouse comes onto the wide middle item near its left end.
  wide() {
    const p = page();
    p.fire('pointermove', p.$('b'), { pointerType: 'mouse', clientX: 110 });
    return { rest: p.frames().pop() };
  },
  // The keyboard's focus on the first item, then on the last.
  keys() {
    const p = page();
    const [a, c] = [p.$('a'), p.$('c')];
    [a, c].forEach((el) => { const own = el.matches; el.matches = (sel) => sel === ':focus-visible' || own.call(el, sel); });
    p.fire('focusin', a);
    p.frames();
    p.fire('focusout', a);
    p.fire('focusin', c);
    return { flow: p.frames() };
  },
  // A finger presses the middle item: it lights, then sinks back once the pulse is over.
  press() {
    const p = page();
    p.fire('pointerdown', p.$('b'), { pointerType: 'touch' });
    const lit = p.frames();
    p.timers.forEach((t) => t.fn());
    return { lit, sink: p.frames(), wait: p.timers.map((t) => t.ms) };
  },
};

process.stdout.write(JSON.stringify(scenarios[process.argv[2]](JSON.parse(process.argv[3] || '{}'))));
