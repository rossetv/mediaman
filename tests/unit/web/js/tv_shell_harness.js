// The TV app's top bar and pointer tip (static/js/tv/shell.js), in tv_harness.js's fake TV.
'use strict';
const { tv, ready, film, SCREENS, OK, RIGHT, BACK } = require('./tv_harness');

const UP = 38, DOWN = 40, LEFT = 37;

const TICKER = "TV.screen.add('ticker', { draw: function (el) { rowOf(el, ['x1', 'x2']); }, scroll: function (dir) { log.push('scroll ' + dir); return true; } });";

// A TV's page opened, as one after another on the same TV share `kept` (its local storage) and
// `session` (its session storage, where the browser has one).
async function opened({ kept: stored = null, session = null, script = '', setup = null } = {}) {
  const t = tv({ kept: 'tok', app: { script: SCREENS + script } });
  if (setup) setup(t);
  if (stored) Object.assign(t.store, stored);
  if (session) t.win.sessionStorage = session;
  t.answers.poll = () => ready({ play: t.now || null });
  t.answers['app/home'] = { rows: [] };
  t.answers.me = { ok: true, capabilities: { ai: false } };
  t.answers['app/search?q=abc&only=library'] = { library: [], elsewhere: [] };
  t.answers['app/search?q=abc'] = { library: [], elsewhere: [] };
  t.run();
  // The browser's focus is the app's document's, as in a page.
  Object.defineProperty(t.win.document, 'activeElement', { get: () => t.appDoc.activeElement, set(v) { t.appDoc.activeElement = v; }, configurable: true });
  await t.step(50);
  t.go = async (...keys) => { for (const k of keys) { t.key(k); await t.step(20); } };
  t.focused = () => { const f = t.win.TV.focus.current(); return f && f.id; };
  t.up = () => t.appDoc.getElementById('tva').className === 'tva on';
  return t;
}

const scenarios = {
  // Search opened from its tab by the remote, left with a Back key, with or without letters typed:
  // the focus comes back to the tab, drawn as focused, and Down goes on to Home.
  async backFromSearch(code, typed) {
    const t = await opened();
    await t.go(UP, RIGHT, OK);
    await t.step(400);
    const field = t.appDoc.querySelector('.tv-search input');
    if (typed) {
      field.value = 'abc';
      field.listeners.input.forEach((fn) => fn({}));
      await t.step(700);
    }
    const onSearch = t.win.TV.screen.top();
    for (let i = 0; i < 3 && t.win.TV.screen.top() !== 'home'; i += 1) {
      t.key(Number(code));
      await t.step(400);
    }
    const tab = t.appDoc.getElementById('tva-search');
    const back = { top: t.win.TV.screen.top(), focused: t.focused(), drawn: tab.classList.contains('is-f'), lit: tab.classList.contains('is-on') };
    await t.go(DOWN);
    return { onSearch, back, down: t.focused(), errors: t.errors };
  },
  // A click that opens a screen while the tip is new leaves it up; once read, the next screen puts it away.
  async tipCarried() {
    const t = await opened();
    const tips = () => t.appDoc.querySelectorAll('.tvx-tip').length;
    t.hover(t.appDoc.body, 10, 500);
    t.hover(t.appDoc.body, 40, 500);
    const shown = tips();
    t.appDoc.getElementById('h2').click();
    await t.step(300);
    const early = { top: t.win.TV.screen.top(), tips: tips() };
    await t.step(3000);
    t.key(BACK);
    await t.step(400);
    return { shown, early, later: { top: t.win.TV.screen.top(), tips: tips() }, errors: t.errors };
  },
};

const sessionOf = () => {
  const data = {};
  return { getItem: (k) => (k in data ? data[k] : null), setItem(k, v) { data[k] = String(v); }, removeItem(k) { delete data[k]; } };
};
const tips = (t) => t.appDoc.querySelectorAll('.tvx-tip').length;
const scrolls = (t) => t.win.log.filter((l) => /^scroll/.test(l)).length;
const boom = (t) => { try { t.win.TV.safe(() => { throw new Error('boom'); })(); } catch (e) { return false; } return true; };

scenarios.tipColdOpens = async () => {
  const seen = [];
  // A toast puts the tip away before it is read: it comes again as the TV is opened anew.
  let t = await opened();
  t.hover(t.appDoc.body, 10, 500);
  t.hover(t.appDoc.body, 40, 500);
  seen.push(tips(t));
  t.win.TV.toast('Added to your list');
  await t.step(300);
  seen.push(tips(t));
  // Read through to its end, it comes no more: not at the next open, nor after an arrow key.
  t = await opened({ kept: t.store });
  t.hover(t.appDoc.body, 10, 500);
  t.hover(t.appDoc.body, 40, 500);
  await t.step(4000);
  seen.push(tips(t));
  t = await opened({ kept: t.store });
  t.hover(t.appDoc.body, 10, 500);
  t.hover(t.appDoc.body, 40, 500);
  seen.push(tips(t));
  t.key(RIGHT);
  await t.step(300);
  t = await opened({ kept: t.store });
  t.hover(t.appDoc.body, 10, 500);
  t.hover(t.appDoc.body, 40, 500);
  seen.push(tips(t));
  return { seen };
};

// A TV in link mode sends its arrows as turns of the wheel: neither they nor an arrow key bring the
// tip, which tells how to leave a pointer mode the TV is not in. A real move of the pointer does.
// `old`: the TV had the earlier tip, and the arrows after it, kept as done.
scenarios.longToast = async () => {
  const t = await opened();
  t.win.TV.toast('It can’t be searched for yet: no indexer is set up (Settings > Indexers) and no download client is set up (Settings > Download clients).');
  await t.step(6000);
  return t.appDoc.querySelector('.tvx-toast').className;
};

scenarios.tipWheel = async (old) => {
  const t = await opened({ kept: old ? { 'mm-tv-arrows': '1' } : null });
  const seen = [];
  t.key(RIGHT);
  await t.step(300);
  seen.push(tips(t));
  t.wheelApp(0, { deltaX: 120 });
  await t.step(300);
  seen.push(tips(t));
  t.wheelApp(120);
  await t.step(300);
  seen.push(tips(t));
  t.hover(t.appDoc.body, 10, 500);
  t.hover(t.appDoc.body, 40, 500);
  await t.step(50);
  seen.push(tips(t));
  return { seen, errors: t.errors };
};

scenarios.restPaging = async () => {
  const t = await opened({ script: TICKER });
  t.win.TV.screen.push('ticker', {});
  await t.step(300);
  const body = t.appDoc.body;
  t.hover(body, 900, 500);
  t.hover(body, 900, 1070);
  await t.step(300);
  const early = scrolls(t);
  await t.step(150);
  const first = scrolls(t);
  await t.step(1000);
  const second = scrolls(t);
  await t.step(1450);
  const shown = scrolls(t);
  await t.step(8000);
  return { early, first, second, shown, later: scrolls(t), errors: t.errors };
};

// `gap`: ms between the held key's repeats, or between two presses of a double tap.
scenarios.heldBack = async (how, gap = '30') => {
  const t = await opened();
  t.win.TV.screen.push('detail', { ref: 'a' });
  await t.step(300);
  t.win.TV.screen.push('detail', { ref: 'b' });
  await t.step(300);
  const first = t.press(BACK);
  for (let i = 0; i < (how === 'twice' ? 1 : 4); i += 1) {
    await t.step(Number(gap));
    t.press(BACK, how === 'repeat' ? { repeat: true } : {});
  }
  await t.step(500);
  const held = t.win.TV.screen.top() === 'detail' && t.hist.at;
  const after = [t.win.TV.screen.top(), t.hist.at];
  t.press(BACK);
  await t.step(500);
  return { prevented: first.prevented, held, after, then: t.hist.at, top: t.win.TV.screen.top(), errors: t.errors };
};

// Back as a TV that sends keyups but never says a keydown is a repeat: `held`, down for its first
// repeat 450 ms on, then a repeat every 70 ms, and up; `twice`, two taps `gap` ms apart, each let go.
scenarios.backUps = async (how, gap = '200') => {
  const t = await opened();
  const up = (code = BACK) => (t.win.document.on.keyup || []).forEach((fn) => fn({ keyCode: code }));
  // Keys pressed and let go before, Back out of a screen among them.
  t.press(RIGHT);
  up(RIGHT);
  t.win.TV.screen.push('detail', { ref: 'z' });
  await t.step(300);
  t.press(BACK);
  up();
  await t.step(1000);
  t.win.TV.screen.push('detail', { ref: 'a' });
  await t.step(300);
  t.win.TV.screen.push('detail', { ref: 'b' });
  await t.step(300);
  t.press(BACK);
  if (how === 'held') {
    await t.step(450);
    for (let i = 0; i < 5; i += 1) { t.press(BACK); await t.step(70); }
  } else {
    await t.step(60);
    up();
    await t.step(Number(gap) - 60);
    t.press(BACK);
  }
  await t.step(60);
  up();
  await t.step(500);
  const after = [t.win.TV.screen.top(), t.hist.at];
  t.press(BACK);
  up();
  await t.step(500);
  return { after, then: [t.win.TV.screen.top(), t.hist.at], errors: t.errors };
};

// Back as a browser whose first keyup comes before its keydown: two taps `gap` ms apart.
scenarios.earlyUp = async (gap) => {
  const t = await opened();
  const up = () => (t.win.document.on.keyup || []).forEach((fn) => fn({ keyCode: BACK }));
  t.win.TV.screen.push('detail', { ref: 'a' });
  await t.step(300);
  t.win.TV.screen.push('detail', { ref: 'b' });
  await t.step(300);
  up();
  await t.step(150);
  t.press(BACK);
  await t.step(Number(gap));
  t.press(BACK);
  up();
  await t.step(500);
  return { after: [t.win.TV.screen.top(), t.hist.at], errors: t.errors };
};

// Back as a TV that sends keyups for the arrows but none for Back: two taps `gap` ms apart.
scenarios.arrowUps = async (gap) => {
  const t = await opened();
  t.press(RIGHT);
  (t.win.document.on.keyup || []).forEach((fn) => fn({ keyCode: RIGHT }));
  t.win.TV.screen.push('detail', { ref: 'a' });
  await t.step(300);
  t.win.TV.screen.push('detail', { ref: 'b' });
  await t.step(300);
  t.press(BACK);
  await t.step(Number(gap));
  t.press(BACK);
  await t.step(500);
  return { after: [t.win.TV.screen.top(), t.hist.at], errors: t.errors };
};

scenarios.errorBurst = async (how) => {
  const session = sessionOf();
  const t = await opened({ session });
  const out = {};
  if (how === 'spread') {
    for (let i = 0; i < 4; i += 1) { boom(t); await t.step(40000); }
  } else if (how === 'film') {
    t.now = film();
    await t.step(1500);
    for (let i = 0; i < 3; i += 1) boom(t);
    out.hidden = !t.up();
    await t.step(10000);
    out.during = t.reloads.length;
    t.now = null;
    await t.step(10000);
  } else {
    for (let i = 0; i < 3; i += 1) boom(t);
    out.hidden = !t.up();
    await t.step(5000);
  }
  out.up = t.appDoc.getElementById('tva').className === 'tva on';
  out.reloads = t.reloads.length;
  out.crashes = session.getItem('mm-tv-crashes');
  return out;
};

// The page, hit again and again, is reloaded only a couple of times and then stays as the plain page.
scenarios.errorLoop = async () => {
  const session = sessionOf();
  const reloads = [];
  for (let i = 0; i < 4; i += 1) {
    const t = await opened({ session });
    for (let j = 0; j < 3; j += 1) boom(t);
    await t.step(5000);
    reloads.push(t.reloads.length);
  }
  return { reloads };
};

scenarios.errorNoSession = async () => {
  const t = await opened();
  for (let i = 0; i < 3; i += 1) boom(t);
  await t.step(5000);
  return { hidden: t.appDoc.getElementById('tva').className, reloads: t.reloads.length };
};

// The app put away while someone is pressing keys, moving a pointer or turning its wheel, or a
// phone is asked to type: the page waits for them to stop before it reloads.
scenarios.errorBusy = async (how) => {
  const session = sessionOf();
  const t = await opened({ session });
  const out = {};
  if (how === 'phone') t.answers.poll = () => ready({ search_asked: true });
  else t.key(RIGHT);
  await t.step(2000);
  for (let i = 0; i < 3; i += 1) boom(t);
  // Keys go on, now to tv.js's own screen.
  for (let i = 0; i < 4; i += 1) {
    await t.step(10000);
    if (how === 'keys') t.key(RIGHT);
    else if (how === 'pointer') t.hover(t.appDoc.body, 100 + i * 50, 500);
    else if (how === 'wheel') t.wheelApp(120);
  }
  out.during = t.reloads.length;
  if (how === 'phone') t.answers.poll = () => ready();
  await t.step(31000);
  out.reloads = t.reloads.length;
  return out;
};

// A title page's rows as they line up: wide episodes over narrower faces, all from the same left
// edge. Down from the first episode, and from the second.
const STACK = `TV.screen.add('stack', { draw: function (el) {
  [[['e1', 96, 420], ['e2', 544, 420]], [['p1', 96, 140], ['p2', 302, 140], ['p3', 508, 140]]].forEach(function (items) {
    var r = document.createElement('div');
    el.appendChild(r);
    TV.focus.row(r, { column: true });
    items.forEach(function (it) {
      var b = document.createElement('button');
      b.setAttribute('data-f', '');
      b.id = it[0];
      b.box = { left: it[1], top: 0, width: it[2], height: 200 };
      r.appendChild(b);
    });
  });
} });`;
scenarios.firstDown = async () => {
  const t = await opened({ script: STACK });
  t.win.TV.screen.push('stack');
  await t.step(300);
  const at = [t.focused()];
  await t.go(DOWN);
  at.push(t.focused());
  await t.go(UP, RIGHT, DOWN);
  at.push(t.focused());
  return { at, errors: t.errors };
};

// Search's field, a line of keys under it and Space and Delete under them, as they line up. Down
// from the field, then from the third key to Space, then Up from Space.
const BOARD = `TV.screen.add('board', { draw: function (el) {
  [[['field', 96, 700]], [96, 228, 360, 492, 624, 756].map(function (x, i) { return ['k' + (i + 1), x, 116]; }),
    [['space', 96, 372], ['delete', 480, 244]]].forEach(function (items) {
    var r = document.createElement('div');
    el.appendChild(r);
    TV.focus.row(r, { column: true });
    items.forEach(function (it) {
      var b = document.createElement('button');
      b.setAttribute('data-f', '');
      b.id = it[0];
      b.box = { left: it[1], top: 0, width: it[2], height: 80 };
      r.appendChild(b);
    });
  });
} });`;
scenarios.wideFirst = async () => {
  const t = await opened({ script: BOARD });
  t.win.TV.screen.push('board');
  await t.step(300);
  const at = [t.focused()];
  for (const key of [DOWN, DOWN, UP]) { await t.go(key); at.push(t.focused()); }
  return { at, errors: t.errors };
};

// The seasons dialog: chips wrapping onto three lines, Ask and Cancel under them.
const CHIPS = `TV.screen.add('chips', { draw: function (el) {
  [[['s1', 96, 0], ['s2', 216, 0], ['s3', 336, 0], ['s4', 456, 0], ['s5', 96, 100], ['s6', 216, 100]], [['s7', 96, 200], ['s8', 216, 200]],
    [['ask', 140, 300, 300], ['cancel', 450, 300, 100]]].forEach(function (items) {
    var r = document.createElement('div');
    el.appendChild(r);
    TV.focus.row(r, { column: true });
    items.forEach(function (it) {
      var b = document.createElement('button');
      b.setAttribute('data-f', '');
      b.id = it[0];
      b.box = { left: it[1], top: it[2], width: it[3] || 100, height: 80 };
      r.appendChild(b);
    });
  });
} });`;
scenarios.upIntoWrapped = async () => {
  const t = await opened({ script: CHIPS });
  t.win.TV.screen.push('chips');
  await t.step(300);
  const at = [];
  for (const id of ['ask', 'cancel']) {
    t.win.TV.focus.to(t.appDoc.getElementById(id));
    await t.go(UP);
    at.push(t.focused());
  }
  return { at, errors: t.errors };
};

// Down and Up by the chips' lines, from the first line to the buttons and back.
scenarios.chipLines = async () => {
  const t = await opened({ script: CHIPS });
  t.win.TV.screen.push('chips');
  await t.step(300);
  const at = [];
  t.win.TV.focus.to(t.appDoc.getElementById('s4'));
  for (const key of [DOWN, DOWN, DOWN, UP, UP, UP, UP]) { await t.go(key); at.push(t.focused()); }
  t.win.TV.focus.to(t.appDoc.getElementById('cancel'));
  await t.go(UP);
  at.push(t.focused());
  return { at, errors: t.errors };
};

// As chipLines, but the focused chip's rect is lifted 2 px each way, as the focus scale does.
scenarios.liftedChips = async () => {
  const t = await opened({ script: CHIPS });
  t.win.TV.screen.push('chips');
  await t.step(300);
  t.appDoc.querySelectorAll('button').forEach((b) => {
    const plain = b.getBoundingClientRect;
    b.getBoundingClientRect = function () {
      const r = plain.call(this);
      if (!this.classList.contains('is-f')) return r;
      return { left: r.left - 2, top: r.top - 2, width: r.width + 4, height: r.height + 4, right: r.right + 2, bottom: r.bottom + 2 };
    };
  });
  const at = [];
  t.win.TV.focus.to(t.appDoc.getElementById('s2'));
  for (const key of [DOWN, DOWN, DOWN, UP, UP]) { await t.go(key); at.push(t.focused()); }
  return { at, errors: t.errors };
};

// Back pressed while the screen under is still fading out from a push: each look it is given from then.
scenarios.backWhileGoing = async () => {
  const t = await opened();
  await t.go(RIGHT);
  t.key(OK);
  await t.step(20);
  const home = t.appDoc.getElementById('tva-screens').children[0];
  const was = home.className;
  const looks = [];
  let now = home.className;
  Object.defineProperty(home, 'className', { get: () => now, set(v) { now = v; looks.push(v); } });
  t.key(BACK);
  await t.step(400);
  return { was, looks, top: t.win.TV.screen.top(), focused: t.focused(), errors: t.errors };
};

// The focus on the tabs, drawn by one shape that flows: up into the bar onto Home, right to Search,
// down out of the bar. A MutationObserver told of each change once the key is handled, as a
// browser's is; a computed style that reads what was last set, as one at rest does. `calm`: reduced
// motion, where nothing has a transition.
scenarios.tabGlide = async (calm) => {
  const told = [];
  const t = await opened({
    setup(t) {
      t.win.MutationObserver = function (fn) { told.push(fn); this.observe = () => {}; };
      t.win.getComputedStyle = (el) => {
        const m = /translate\((-?[\d.]+)px,(-?[\d.]+)px\) scale\(([\d.]+),([\d.]+)\)/.exec(el.style.transform || '');
        return { transform: m ? `matrix(${m[3]}, 0, 0, ${m[4]}, ${m[1]}, ${m[2]})` : 'none', transitionDuration: calm ? '0s' : '0.34s' };
      };
    },
  });
  const boxes = { 'tva-home': [8, 146], 'tva-search': [160, 170] };
  Object.keys(boxes).forEach((id) => Object.defineProperties(t.appDoc.getElementById(id), {
    offsetLeft: { value: boxes[id][0] }, offsetTop: { value: 8 }, offsetWidth: { value: boxes[id][1] }, offsetHeight: { value: 60 },
  }));
  const shape = t.appDoc.querySelector('.tva-glide');
  const parts = shape.children;
  // Every place each part is set to, and the width it has then.
  const sets = parts.map(() => []);
  parts.forEach((part, i) => {
    Object.defineProperties(part, { offsetWidth: { get: () => parseFloat(part.style.width) || 0 }, offsetHeight: { get: () => parseFloat(part.style.height) || 0 } });
    let now = '';
    Object.defineProperty(part.style, 'transform', { get: () => now, set(v) { now = v; sets[i].push(part.style.width + ' ' + v); } });
  });
  const press = async (key) => { t.key(key); await t.step(20); told.forEach((fn) => fn([])); };
  const seen = [];
  for (const key of [UP, RIGHT, DOWN]) {
    sets.forEach((s) => { s.length = 0; });
    await press(key);
    seen.push({ focused: t.focused(), shape: shape.className, sets: sets.map((s) => s.slice()) });
  }
  return { seen, tabs: t.appDoc.querySelector('.tva-tabs').className, errors: t.errors };
};

scenarios[process.argv[2]](...process.argv.slice(3)).then((out) => {
  process.stdout.write(JSON.stringify(out));
}, (e) => { console.error(e); process.exit(1); });
