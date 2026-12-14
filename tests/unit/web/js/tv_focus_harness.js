// Up and Down in a wrapped row (static/js/tv/focus.js) with two chips equally near, and presses
// that come faster than frames.
// Usage: node tv_focus_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const SRC = path.join(__dirname, '../../../../src/mediaman/web/static/js/tv/focus.js');

function chip(name, left, top) {
  const node = {
    nodeType: 1, name, parentNode: null, classList: { add() {}, remove() {} },
    getAttribute: (a) => (a === 'data-f' ? '' : null),
    getBoundingClientRect: () => ({ left, top, width: 60, height: 30, right: left + 60, bottom: top + 30 }),
  };
  return node;
}

// Lines of chips: [{top, chips: [[name, left], ...]}]; the focus goes to `from`, then `dir` is pressed.
function press(lines, from, dir) {
  const all = [];
  const root = { nodeType: 1, parentNode: null, classList: { add() {}, remove() {} }, contains: () => true, querySelectorAll: (s) => (s === '.tv-row' ? [] : all) };
  lines.forEach((l) => l.chips.forEach(([name, left]) => { const c = chip(name, left, l.top); c.parentNode = root; all.push(c); }));
  const win = { requestAnimationFrame: (fn) => fn() };
  win.window = win;
  win.TV = { safe: (fn) => fn };
  vm.runInNewContext(fs.readFileSync(SRC, 'utf8'), win);
  win.TV.focus.row(root, {});
  win.TV.focus.scope([root]);
  win.TV.focus.to(all.find((c) => c.name === from));
  win.TV.focus.move(dir);
  return win.TV.focus.current().name;
}

// A row of chips A to F on one line, the focus on A, where frames are drawn only when told:
// `keys` pressed before the frame (a direction, one with * a held key's repeat, 'ok', or 'screen' for
// a change of screen), then the frame drawn. Where the focus is,
// and what OK pressed.
function beforeAFrame(keys) {
  const all = [];
  const root = { nodeType: 1, parentNode: null, classList: { add() {}, remove() {} }, contains: () => true, querySelectorAll: (s) => (s === '.tv-row' ? [] : all) };
  const clicked = [];
  'ABCDEF'.split('').forEach((name, i) => {
    const c = chip(name, i * 100, 0);
    c.parentNode = root;
    c.click = () => clicked.push(name);
    all.push(c);
  });
  const frames = [];
  const win = { requestAnimationFrame: (fn) => frames.push(fn) };
  win.window = win;
  win.TV = { safe: (fn) => fn };
  vm.runInNewContext(fs.readFileSync(SRC, 'utf8'), win);
  win.TV.focus.row(root, {});
  win.TV.focus.scope([root]);
  win.TV.focus.to(all[0]);
  keys.forEach((k) => {
    if (k === 'ok') win.TV.focus.ok();
    else if (k === 'screen') win.TV.focus.scope([root]);
    else win.TV.focus.press(k.replace('*', ''), k.endsWith('*'));
  });
  frames.splice(0).forEach((fn) => fn());
  return { at: win.TV.focus.current().name, clicked };
}

// Chip centres: S10 at 100, S11 at 200 on the line above; S13 centred at `x` below.
const above = (x) => [
  { top: 0, chips: [['S10', 70], ['S11', 170]] },
  { top: 50, chips: [['S13', x - 30]] },
];
const below = (x) => [
  { top: 0, chips: [['S13', x - 30]] },
  { top: 50, chips: [['S10', 70], ['S11', 170]] },
];

const scenarios = {
  upEqual: () => press(above(150), 'S13', 'up'),
  upSubPixel: () => press(above(150.4), 'S13', 'up'),
  downEqual: () => press(below(150), 'S13', 'down'),
  upClearlyRight: () => press(above(190), 'S13', 'up'),
  upClearlyLeft: () => press(above(110), 'S13', 'up'),
  threeRightsInAFrame: () => beforeAFrame(['right', 'right', 'right']),
  rightLeftRightInAFrame: () => beforeAFrame(['right', 'left', 'right', 'right']),
  okAfterTwoRightsInAFrame: () => beforeAFrame(['right', 'right', 'ok']),
  heldRightInAFrame: () => beforeAFrame(['right', 'right*', 'right*', 'right*', 'right*']),
  rightsAndARepeatInAFrame: () => beforeAFrame(['right', 'right*', 'right', 'right*', 'right']),
  rightsBeforeAScreenChange: () => beforeAFrame(['right', 'right', 'screen']),
};

process.stdout.write(JSON.stringify(scenarios[process.argv[2]]()));
