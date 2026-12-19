// Runs the real nav.js against the fake DOM and prints one scenario's outcome as JSON.
// Usage: node nav_harness.js <scenario>
'use strict';
// Days are told in the time zone the page is in: one fixed here, as the clock is.
process.env.TZ = 'UTC';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click } = require('./fake_dom.js');

Node.prototype.click = function () { click(this.ownerDocument, this); };

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
// The rule of downloading.js the page shares, which a stand-in for its feed keeps.
const realDownloading = (() => {
  const c = { document: { getElementById: () => null }, window: {} };
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), c);
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'downloading.js'), 'utf8'), c);
  return c.window.MM.downloading;
})();
const { importing, label, left } = realDownloading;

// The summary's overall of what still downloads, as the server makes it, where a scenario gives none:
// here an even mean of the listed, a viewer's own alone, with the time of the last to finish.
function withOverall(state, admin) {
  if (!state || !state.summary || 'downloading' in state.summary) return state;
  const down = (state.items || []).filter((i) => (admin || i.mine === true) && i.state === 'downloading' && !importing(i.state, i.percent));
  const times = down.map((i) => i.minutes_left);
  const overall = down.length ? {
    percent: Math.round(down.reduce((sum, i) => sum + (i.percent || 0), 0) / down.length),
    minutes_left: times.every((m) => typeof m === 'number') ? Math.max(...times) : null,
  } : null;
  return { ...state, summary: { ...state.summary, downloading: overall } };
}

function page(isPhone, downloading, reduced, pane, stored, who = 'robin', storage, menuless = false, extra = {}) {
  const doc = makeDocument();
  const button = ['button', { class: 'profile-btn', id: 'button', 'aria-expanded': 'false', 'aria-label': 'Profile menu, ' + who },
    ['span', { class: 'avatar' }, 'R'], ['span', { class: 'profile-btn-name' }, who]];
  const chip = ['span', { class: 'dl-chip-slot', id: 'slot' }, ['button', { class: 'dl-chip', id: 'chip', 'aria-expanded': 'false', tabindex: '-1' },
    ['span', { class: 'dl-chip__say', id: 'chip-say' }], ['span', { class: 'dl-chip__name', id: 'chip-name' }], ['span', { class: 'dl-chip__play', id: 'chip-play' }, 'Play']]];
  const item = (id, tag) => [tag, { id, role: 'menuitem', href: '/' + id, tabindex: '-1' }, id];
  // With the swell, the chip and the button sit in the island at the end.
  const end = extra.swell ? [['div', { class: 'nav-end', id: 'end' }, chip, button]] : [chip, button];
  doc.body.appendChild(build(doc, ['header', { id: 'top', class: 'nav-glass' }, ['a', { class: 'skip-link', id: 'skip', href: '#main-content' }, 'Skip'], ...end]));
  doc.body.appendChild(build(doc, ['div', { id: 'profile-menu' },
    ['div', { id: 'panel', class: 'profile-panel' }, ['div', { class: 'profile-handle', id: 'handle' }], ['div', { class: 'profile-who' }, ['span', { class: 'avatar' }, 'R']], ['button', { class: 'profile-close', id: 'close' }, ['svg', { id: 'close-icon' }]],
    ['div', { id: 'profile-menu-items' }, item('account', 'a'), item('settings', 'a'), ['form', { id: 'out-form', action: '/api/auth/logout', method: 'post' }, item('logout', 'button')]]]]));
  doc.body.appendChild(build(doc, ['div', extra.admin ? { id: 'dl-pop', 'data-admin': '' } : { id: 'dl-pop' }, ['div', { class: 'dl-pop__panel', id: 'pop-panel', tabindex: '-1' },
    ['button', { class: 'dl-pop__close', id: 'pop-close' }], ['div', { class: 'dl-pop__list', id: 'pop-list' }]]]));
  if (menuless) doc.getElementById('profile-menu').remove();
  doc.body.appendChild(build(doc, ['main', { id: 'main' }, ['div', { id: 'main-content', tabindex: '-1' }], ['button', { id: 'elsewhere' }, 'x'],
    ['div', { class: 'watch-all__head' }, ['a', { id: 'dl-back', href: '/' }, 'Back']], ['a', { id: 'dl-link', href: '/?dl=1', 'data-dl-open': '' }, 'Downloads']]));
  doc.body.appendChild(build(doc, ['div', { id: 'already-inert' }]));
  if (pane) doc.body.appendChild(build(doc, ['div', { id: 'you', hidden: '' }]));
  const $ = (id) => doc.getElementById(id);
  $('already-inert').inert = true;
  $('dl-pop').inert = true; // as the page draws it, closed
  const media = { matches: isPhone, on: [], addEventListener(t, fn) { this.on.push(fn); } };
  const store = { ...stored };
  const localStorage = storage || { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } };
  const replaced = [];
  const win = { listeners: {}, scrollY: extra.scrollY || 0, location: { hash: '', pathname: extra.pathname || '/', search: extra.search || '' }, history: { state: null, replaceState: (st, t, url) => replaced.push(url) }, localStorage, setTimeout: (fn) => fn(), clearTimeout: () => {}, matchMedia: (q) => (/reduced-motion/.test(q) ? { matches: !!reduced } : /forced-colors/.test(q) ? { matches: !!extra.forced } : media), added: {}, addEventListener(t, fn) { (win.added[t] = win.added[t] || []).push(fn); win.listeners[t] = (e) => win.added[t].slice().forEach((f) => f(e)); }, removeEventListener(t, fn) { const at = (win.added[t] || []).indexOf(fn); if (at !== -1) win.added[t].splice(at, 1); }, frames: [], requestAnimationFrame: (fn) => win.frames.push(fn), getComputedStyle: () => ({ borderTopLeftRadius: '999px' }) };
  win.MM = { dom: { icon: () => doc.createElement('svg') } };
  // The observers stand in by name: a test calls what they were handed, as the browser would.
  const observed = [];
  if (extra.swell) {
    win.ResizeObserver = function (fn) { observed.push(fn); this.observe = () => {}; };
    win.MutationObserver = function (fn) { observed.push(fn); this.observe = () => {}; };
  }
  if (downloading) {
    const subscribe = downloading.subscribe;
    win.MM.downloading = { importing, label, left, ...downloading };
    if (subscribe) win.MM.downloading.subscribe = (fn) => subscribe.call(downloading, (state) => fn(withOverall(state, extra.admin)));
  }
  // The panel's stand-in: what it was opened on, and whether it still is.
  const panel = { opened: [], closed: 0 };
  win.MM.dlPanel = { open: (list, admin) => panel.opened.push([list.id, admin]), close: () => { panel.closed += 1; } };
  if (pane) win.MM = { ...win.MM, you: pane };
  win.visualViewport = { height: 800, scale: 1, addEventListener(t, fn) { win.listeners['seen ' + t] = fn; } };
  const images = [];
  function Image() { images.push(this); }
  const clock = { now: 1000000 };
  class Clocked extends Date {
    static now() { return clock.now; }
  }
  const ctx = vm.createContext({ window: win, document: doc, Image, Date: Clocked });
  const icon = win.MM.dom.icon;
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  win.MM.dom.icon = icon;
  ['core/swell.js', 'modal-a11y.js', 'nav.js'].forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx));

  const fire = (type, target, extra) => {
    const e = {
      target, prevented: false, stopped: false,
      preventDefault() { e.prevented = true; }, stopPropagation() { e.stopped = true; }, ...extra,
    };
    (doc.listeners[type] || []).forEach((fn) => fn(e));
    return e;
  };
  return {
    $, win, media, fire, images, doc, clock, store, panel, replaced, observed,
    click: (id, extra) => click(doc, $(id), extra),
    key: (key) => fire('keydown', doc.activeElement, { key }),
    focused: () => doc.activeElement.id,
    inert: () => doc.body.children.filter((n) => n.inert).map((n) => n.id),
    scrolls: () => doc.body.style.overflow !== 'hidden',
    open: () => $('profile-menu').hasAttribute('open'),
    menuInert: () => $('profile-menu').inert,
    expanded: (id) => $(id).getAttribute('aria-expanded'),
  };
}

// What is ready, as the strip lists it: *n* titles, each with a key of its own.
const readyItems = (n) => Array.from({ length: n }, (_, i) => ({ key: 'radarr::r' + i, state: 'ready', playable: true, mine: true }));

// A page with the island's swell: the chip at 0-20 px, the profile button at 40-60, in an island
// 60 wide and 20 tall. state() runs the frames the swell asks for, as many as come, and says how many ran.
function swellRig({ phone = false, reduced = false, forced = false } = {}) {
  const p = page(phone, null, reduced, true, {}, 'robin', undefined, false, { swell: true, forced });
  const box = (left, width) => () => ({ top: 0, bottom: 20, height: 20, left, right: left + width, width });
  p.$('end').getBoundingClientRect = box(0, 60);
  p.$('chip').getBoundingClientRect = box(0, 20);
  p.$('button').getBoundingClientRect = box(40, 20);
  const blob = () => p.doc.querySelector('.swell__blob');
  const clock = { now: 0 };
  const settle = () => {
    let n = 0;
    while (p.win.frames.length && n < 500) { p.win.frames.shift()(clock.now += 1000 / 60); n++; }
    return n;
  };
  const state = () => {
    const frames = settle();
    return { swelled: p.$('end').classList.contains('is-swelled'), tall: Number(blob().getAttribute('height') || 0), frames };
  };
  const changed = () => { p.observed.forEach((fn) => fn([])); return state(); };
  // Its middle from the island's left, as the swell's layer draws both.
  const mid = () => Number(blob().getAttribute('x')) + Number(blob().getAttribute('width')) / 2 - Number(p.doc.querySelector('.swell__isle').getAttribute('x'));
  return { p, state, changed, mid, clock };
}

const scenarios = {
  // The focus comes into the bar, moves in it, and leaves it for the page, then for nothing.
  barFocus() {
    const p = page(false);
    const marked = () => p.doc.documentElement.classList.contains('is-bar-focus');
    const out = [];
    p.fire('focusin', p.$('button')); out.push(marked());
    p.fire('focusout', p.$('button'), { relatedTarget: p.$('skip') }); p.fire('focusin', p.$('skip')); out.push(marked());
    p.fire('focusout', p.$('skip'), { relatedTarget: p.$('elsewhere') }); out.push(marked());
    p.fire('focusin', p.$('elsewhere')); out.push(marked());
    p.fire('focusin', p.$('button')); p.fire('focusout', p.$('button'), { relatedTarget: null }); out.push(marked());
    // Downloading's head stays in sight as the page scrolls, as the bar does.
    p.fire('focusin', p.$('dl-back')); out.push(marked());
    return out;
  },
  // The skip link pressed again on the address it already led to: the browser moves the
  // focus but leaves the page where it was.
  skip() {
    const p = page(false);
    const scrolled = [];
    p.$('main-content').scrollIntoView = () => scrolled.push(1);
    let prevented = false;
    p.doc.addEventListener('click', (e) => { prevented = e.defaultPrevented; });
    const press = (extra) => {
      scrolled.length = 0;
      p.$('elsewhere').focus();
      p.click('skip', extra);
      return { prevented, scrolled: scrolled.length, focused: p.focused() };
    };
    const out = { first: press({}) };
    p.win.location.hash = '#main-content';
    out.again = press({});
    out.ctrl = press({ ctrlKey: true });
    out.middle = press({ button: 1 });
    p.win.location.hash = '#elsewhere';
    out.otherAddress = press({});
    return out;
  },
  avatar() {
    const p = page(false);
    const avatars = p.doc.querySelectorAll('.avatar');
    const shown = () => avatars.map((a) => { const img = a.querySelector('img'); return img && img.src; });
    p.fire('mm:avatar', p.doc, { detail: { url: '/old' } });
    p.fire('mm:avatar', p.doc, { detail: { url: '/new' } });
    const out = { loading: shown() };
    p.images.slice(0, 2).forEach((i) => i.onload()); out.stale = shown();
    p.images.slice(2).forEach((i) => i.onload()); out.shown = shown();
    out.initials = avatars.map((a) => a.textContent).join('');
    return out;
  },
  // A picture of ours is asked for at the size each place draws it; any other address is left as it is.
  avatarSizes() {
    const p = page(false);
    const asked = (url) => {
      p.images.length = 0;
      p.fire('mm:avatar', p.doc, { detail: { url } });
      return p.images.map((i) => i.src);
    };
    return { ours: asked('/api/avatars/1?v=x'), bare: asked('/api/avatars/1'), stock: asked('/static/avatars/avatar-01.svg') };
  },
  // How the focus goes back to a button in the bar: each way of closing, and the layout changing.
  focusBack() {
    const ways = {
      escape: (p) => p.key('Escape'), tab: (p) => p.key('Tab'), close: (p) => p.click('close'),
      button: (p) => p.click('button'), resize: (p) => { p.media.matches = false; p.media.on.forEach((fn) => fn()); },
    };
    return Object.fromEntries(Object.entries(ways).map(([name, way]) => {
      const p = page(true);
      p.click('button');
      const calls = [];
      const focus = p.$('button').focus;
      p.$('button').focus = function (how) { calls.push(Boolean(how && how.preventScroll)); focus.call(this, how); };
      way(p);
      return [name, calls];
    }));
  },
  toggle() {
    const p = page(false);
    p.click('button');
    const opened = { open: p.open(), expanded: p.expanded('button'), focused: p.focused(), inert: p.inert() };
    p.click('button');
    return { opened, closed: { open: p.open(), expanded: p.expanded('button'), focused: p.focused() } };
  },
  keys() {
    const p = page(false);
    p.$('button').focus();
    const trail = [];
    const press = (k) => { p.key(k); trail.push(p.focused()); };
    press('ArrowDown'); press('ArrowDown'); press('ArrowDown'); press('ArrowDown');
    press('ArrowUp'); press('Home'); press('End');
    const esc = p.key('Escape');
    return { trail, open: p.open(), focused: p.focused(), escStopped: esc.stopped };
  },
  // An Escape a layer over the menu has already taken, then one the menu hears first.
  escapeTaken() {
    const p = page(false);
    p.click('button');
    p.fire('keydown', p.doc.activeElement, { key: 'Escape', defaultPrevented: true });
    const taken = p.open();
    const own = p.key('Escape');
    return { taken, own: p.open(), marked: own.prevented };
  },
  upOpensAtTheEnd() {
    const p = page(false);
    p.$('button').focus();
    p.key('ArrowUp');
    return { focused: p.focused() };
  },
  space() {
    const p = page(false);
    p.click('button');
    let clicks = 0;
    p.$('account').click = () => { clicks += 1; };
    const e = p.key(' ');
    return { clicks, prevented: e.prevented };
  },
  tab() {
    const p = page(false);
    p.click('button');
    const e = p.key('Tab');
    return { open: p.open(), focused: p.focused(), prevented: e.prevented };
  },
  leaving() {
    const p = page(false);
    const after = {};
    p.click('button'); p.fire('pointerdown', p.$('elsewhere')); after.press = p.open();
    p.click('button'); p.fire('focusin', p.$('elsewhere')); after.focus = p.open();
    p.click('button'); p.fire('pointerdown', p.$('panel')); after.inside = p.open();
    p.win.listeners.pageshow({ persisted: true }); after.back = p.open();
    p.click('button'); p.click('settings'); after.link = p.open();
    return after;
  },
  sheet() {
    const p = page(true);
    p.click('button');
    const held = { inert: p.inert(), scrolls: p.scrolls(), focused: p.focused() };
    p.click('profile-menu');
    return { held, freed: { open: p.open(), inert: p.inert(), scrolls: p.scrolls(), focused: p.focused() } };
  },
  // A dialog opens over the sheet, which closes as the focus leaves it for the dialog.
  dialogOverSheet() {
    const p = page(true);
    p.click('button');
    const dialog = p.$('main').parentNode.appendChild(build(p.$('main').ownerDocument, ['div', { id: 'dialog' }, ['input', { id: 'password' }]]));
    p.win.MM.inertPage.hold(dialog);
    p.fire('focusin', p.$('password'));
    const over = { open: p.open(), inert: p.inert() };
    p.win.MM.inertPage.release(dialog);
    return { over, freed: p.inert() };
  },
  closeButton() {
    const p = page(true);
    p.click('button');
    p.click('close-icon');
    return { open: p.open(), inert: p.inert(), scrolls: p.scrolls(), focused: p.focused() };
  },
  // The CSS fade keeps a closed menu visible for a moment: only inert keeps it out of reach.
  fade() {
    const p = page(false);
    const fresh = p.menuInert();
    p.click('button');
    const opened = p.menuInert();
    p.click('button');
    const closed = { inert: p.menuInert(), focused: p.focused() };
    p.click('button');
    const reopened = { inert: p.menuInert(), focused: p.focused() };
    const sheet = page(true);
    sheet.click('button');
    sheet.click('close-icon');
    return { fresh, opened, closed, reopened, sheet: { inert: sheet.menuInert(), focused: sheet.focused() } };
  },
  resize() {
    const p = page(true);
    p.click('button');
    p.media.matches = false;
    p.media.on.forEach((fn) => fn());
    return { open: p.open(), inert: p.inert(), scrolls: p.scrolls(), focused: p.focused() };
  },
  // The second tap of a double tap falls on what came up under the finger.
  doubleTap() {
    const at = (isPhone, ms, extra) => {
      const p = page(isPhone);
      p.click('button');
      p.clock.now += ms;
      let prevented = null;
      p.doc.addEventListener('click', (e) => { prevented = e.defaultPrevented; });
      p.click('logout', extra);
      return prevented;
    };
    const p = page(true);
    p.click('button');
    p.clock.now += 200;
    p.click('profile-menu', { detail: 1 });
    return { quick: at(true, 300, { detail: 1 }), slow: at(true, 500, { detail: 1 }), key: at(true, 100, { detail: 0 }), desktop: at(false, 100, { detail: 1 }), open: p.open() };
  },
  // The handle drags the panel after the finger.
  drag() {
    // steps: [y, ms since the last step]; the finger lifts `lift` ms after the last one.
    const run = (steps, lift, reduced, lose) => {
      const p = page(true, null, reduced);
      p.click('button');
      const handle = p.$('handle');
      const panel = p.$('panel');
      const send = (type, y) => (handle.listeners[type] || []).forEach((fn) => fn({ type, pointerId: 1, button: 0, clientY: y }));
      send('pointerdown', 100);
      if (lose) { send('pointermove', 150); send('lostpointercapture', 150); return { open: p.open(), transform: p.$('panel').style.transform, after: (send('pointerup', 150), p.open()) }; }
      const follow = [];
      steps.forEach(([y, ms]) => { p.clock.now += ms; send('pointermove', y); follow.push(panel.style.transform); });
      p.clock.now += lift;
      send('pointerup', steps[steps.length - 1][0]);
      const out = { follow, open: p.open(), transform: panel.style.transform };
      const log = [];
      const style = panel.style;
      panel.style = new Proxy(style, { set(t, k, v) { log.push(k + '=' + v); t[k] = v; return true; } });
      Object.defineProperty(panel, 'offsetWidth', { get() { log.push('layout'); return 0; } });
      const set = p.$('profile-menu').setAttribute;
      p.$('profile-menu').setAttribute = function (k, v) { if (k === 'open') log.push('open'); return set.call(this, k, v); };
      p.click('button');
      out.reopened = { open: p.open(), transform: panel.style.transform, log };
      return out;
    };
    return {
      far: run([[130, 10], [220, 10]], 10, false),
      short: run([[110, 10], [140, 10]], 400, false),
      slow: run([[110, 300], [160, 300], [175, 300]], 50, false),
      upward: run([[60, 10]], 10, false),
      // a pause, then a short quick flick
      flick: run([[100, 600], [115, 40], [140, 44]], 0, false),
      still: run([[130, 10], [220, 10]], 10, true),
      // pulled far down slowly, then flicked back up
      lost: run([], 0, false, true),
      back: run([[150, 300], [220, 300], [185, 30]], 10, false),
      // a slow release past the distance still shuts
      slowFar: run([[150, 300], [220, 300], [215, 300]], 10, false),
    };
  },
  // On Watch the button opens the pane over it, and never the menu.
  onWatch() {
    const went = [];
    const p = page(false, null, false, { go: (to) => went.push(to) });
    p.click('button');
    p.$('button').focus();
    const arrow = p.key('ArrowDown');
    return { went, open: p.open(), arrowed: arrow.prevented, popup: p.$('button').getAttribute('aria-haspopup'), controls: p.$('button').getAttribute('aria-controls') };
  },
  // Only this person's own that are ready and not seen yet are counted: seen in Downloading, or with
  // its title opened.
  unseen() {
    let tell;
    const stored = { 'mm:ready-seen:robin': JSON.stringify(['radarr::1', 'radarr::gone']) };
    const p = page(false, { subscribe(fn) { tell = fn; } }, false, null, stored);
    const ready = (n) => ({ key: 'radarr::' + n, state: 'ready', playable: true, mine: true, ref: 'tmdb-movie-' + n, tmdb_ref: 'tmdb-movie-' + n, href: '/#title=tmdb-movie-' + n });
    const items = [ready(1), ready(2), ready(3), { key: 'radarr::4', state: 'ready', playable: false, mine: true },
      { key: 'radarr::5', state: 'downloading', mine: true }, { ...ready(6), mine: false }];
    const state = { summary: { total: 6, active: 1, waiting: 1, ready: 4, percent: 50 }, items };
    const look = () => ({
      name: p.$('button').getAttribute('aria-label'),
      menu: p.$('profile-ready').hasAttribute('hidden') ? null : p.$('profile-ready').textContent,
    });
    tell(state);
    const out = { first: look(), pruned: JSON.parse(p.store['mm:ready-seen:robin']) };
    p.win.location.hash = '#title=tmdb-movie-2';
    p.win.listeners.hashchange();
    out.opened = look();
    p.fire('mm:ready-shown', p.doc, { detail: { keys: ['radarr::3'] } });
    out.shown = look();
    out.kept = JSON.parse(p.store['mm:ready-seen:robin']).sort();
    // Somebody else signed in on this browser has seen none of it.
    let theirs;
    const r = page(false, { subscribe(fn) { theirs = fn; } }, false, null, p.store, 'sam');
    theirs(state);
    out.otherPerson = r.$('profile-ready').textContent;
    return out;
  },
  // A browser that refuses its storage still counts, and still forgets what was seen in this tab.
  noStorage() {
    let tell;
    const refuse = () => { throw new Error('SecurityError'); };
    const p = page(false, { subscribe(fn) { tell = fn; } }, false, null, {}, 'robin', { getItem: refuse, setItem: refuse });
    tell({ summary: { total: 2, active: 0, waiting: 0, ready: 2, percent: 100 }, items: readyItems(2) });
    const out = { first: p.$('profile-ready').textContent };
    p.fire('mm:ready-shown', p.doc, { detail: { keys: ['radarr::r0'] } });
    out.seen = p.$('profile-ready').textContent;
    return out;
  },
  // The menu's line of what is ready is passed over by the arrows while it is hidden.
  readyKeys() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } });
    p.click('button');
    const out = { hidden: p.focused() };
    p.click('button');
    tell({ summary: { total: 1, active: 0, waiting: 0, ready: 1, percent: 100 }, items: readyItems(1) });
    p.click('button');
    out.shown = p.focused();
    out.href = p.$('profile-ready').getAttribute('href');
    return out;
  },
  // The chip, as each answer leaves it: only this person's own count.
  chip() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } });
    const mine = (key, state, extra) => ({ key, state, mine: true, title: 'T' + key, href: '/#title=tmdb-movie-' + key, percent: 0, ...extra });
    const theirs = { key: 'x', state: 'downloading', percent: 70, mine: false, title: 'Theirs' };
    const at = (...items) => {
      tell({ summary: { total: items.length, active: 0, waiting: 0, ready: 0, percent: 0 }, items });
      const chip = p.$('chip');
      return {
        on: p.$('slot').classList.contains('is-on'),
        kind: ['dl', 'look', 'ready'].filter((k) => chip.classList.contains('is-' + k))[0] || null,
        label: chip.getAttribute('aria-label'),
        title: chip.getAttribute('title'),
        tab: chip.tabIndex,
        width: p.$('slot').style.width,
        fill: chip.style['--dl-p'],
      };
    };
    return {
      theirsOnly: at(theirs),
      one: at(theirs, mine('a', 'downloading', { percent: 40 })),
      two: at(mine('a', 'downloading', { percent: 40 }), mine('b', 'downloading', { percent: 60 })),
      importing: at(mine('a', 'almost_ready', { percent: 100 })),
      importingTwo: at(mine('a', 'almost_ready', { percent: 100 }), mine('b', 'downloading', { percent: 100 })),
      inAndQueued: at(mine('a', 'almost_ready', { percent: 100 }), mine('b', 'queued')),
      inAndQueuedTwo: at(mine('a', 'almost_ready', { percent: 100 }), mine('b', 'queued'), mine('c', 'queued')),
      finding: at(mine('a', 'finding_copy')),
      inAndFinding: at(mine('a', 'almost_ready', { percent: 100 }), mine('b', 'finding_copy'), mine('c', 'finding_copy')),
      halfIn: at(mine('a', 'almost_ready', { percent: 100 }), mine('b', 'downloading', { percent: 40 })),
      inAndStuck: at(mine('a', 'almost_ready', { percent: 100 }), mine('b', 'needs_attention')),
      downAndStuck: at(mine('a', 'downloading', { percent: 40 }), mine('b', 'needs_attention')),
      stuck: at(mine('b', 'needs_attention')),
      stuckTwo: at(mine('b', 'needs_attention'), mine('c', 'needs_attention')),
      queued: at(mine('a', 'queued')),
      looking: at(mine('c', 'searching')),
      both: at(mine('a', 'downloading', { percent: 40 }), mine('c', 'stuck')),
      bothMany: at(mine('a', 'downloading', { percent: 40 }), mine('c', 'stuck'), mine('d', 'searching')),
      readyOnly: at(mine('a', 'ready', { playable: true })),
      oldAnswer: at({ ...theirs, mine: undefined }),
    };
  },
  // The pill opens the panel on its list, and closes it as a menu closes.
  pop() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } });
    const items = [
      { key: 'a', state: 'downloading', percent: 40, minutes_left: 18, mine: true, title: 'Dune' },
      { key: 'x', state: 'downloading', percent: 70, mine: false, title: 'Theirs' },
    ];
    tell({ summary: { total: 2, active: 2, waiting: 0, ready: 0, percent: 55 }, items });
    const pop = p.$('dl-pop');
    const state = () => ({ open: pop.hasAttribute('open'), inert: pop.inert, expanded: p.$('chip').getAttribute('aria-expanded'), focused: p.doc.activeElement && (p.doc.activeElement.id || p.doc.activeElement.className) });
    p.click('chip');
    const out = { opened: state(), panel: p.panel.opened.slice() };
    p.key('Escape');
    out.escaped = { ...state(), panelClosed: p.panel.closed };
    p.click('chip');
    p.fire('pointerdown', p.$('elsewhere'));
    out.outside = state();
    p.click('chip');
    tell({ summary: { total: 1, active: 1, waiting: 0, ready: 0, percent: 70 }, items: [items[1]] });
    out.nothingMine = state();
    return out;
  },
  // A dialog opened from the panel, Abandon's, holds the panel inert while it is over it: a press,
  // the focus or Escape in it leaves the panel open under it.
  popCovered() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } }, false, null, {}, 'alex', undefined, false, { admin: true });
    tell({ summary: { total: 0, active: 0, waiting: 0, ready: 0, percent: 0 }, items: [] });
    p.click('chip');
    const open = () => p.$('dl-pop').hasAttribute('open');
    const dialog = p.$('elsewhere');
    p.$('dl-pop').inert = true; // as the dialog's hold leaves it
    p.fire('pointerdown', dialog);
    p.fire('focusin', dialog);
    const esc = p.fire('keydown', dialog, { key: 'Escape' });
    const out = { covered: open(), escapeLeftToTheDialog: !esc.prevented };
    p.$('dl-pop').inert = false; // the dialog is gone
    p.fire('pointerdown', dialog);
    out.after = open();
    return out;
  },
  // What the pill says beside its icon: overall, how far along, and the time of the last to finish.
  pillSay() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } });
    const mine = (key, state, extra) => ({ key, state, mine: true, title: 'T' + key, percent: 0, ...extra });
    const at = (...items) => {
      tell({ summary: { total: items.length, active: 0, waiting: 0, ready: 0, percent: 0 }, items });
      return p.$('chip-say').textContent;
    };
    // The summary's overall, of every download however many are listed, over what the listed say.
    tell({
      summary: { total: 2, active: 2, waiting: 0, ready: 0, percent: 50, downloading: { percent: 82, minutes_left: 40 } },
      items: [mine('a', 'downloading', { percent: 90, minutes_left: 5 }), mine('b', 'downloading', { percent: 10, minutes_left: 9 })],
    });
    const say = p.$('chip-say');
    const overall = { text: say.textContent, parts: say.childNodes.map((n) => [n.tagName.toLowerCase(), n.textContent]), label: p.$('chip').getAttribute('aria-label') };
    return {
      overall,
      one: at(mine('a', 'downloading', { percent: 64, minutes_left: 12 })),
      two: at(mine('a', 'downloading', { percent: 40, minutes_left: 12 }), mine('b', 'downloading', { percent: 60, minutes_left: 65 })),
      soon: at(mine('a', 'downloading', { percent: 98, minutes_left: 0 })),
      unknown: at(mine('a', 'downloading', { percent: 40, minutes_left: 12 }), mine('b', 'downloading', { percent: 60, minutes_left: null })),
      importing: at(mine('a', 'almost_ready', { percent: 100 })),
      looking: at(mine('a', 'searching')),
    };
  },
  // An admin's pill: always there, for everybody's downloads.
  admin() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } }, false, null, {}, 'alex', undefined, false, { admin: true });
    const at = (...items) => {
      tell({ summary: { total: items.length, active: 0, waiting: 0, ready: 0, percent: 0 }, items });
      const chip = p.$('chip');
      return { on: p.$('slot').classList.contains('is-on'), tab: chip.tabIndex, kind: ['dl', 'look', 'ready'].filter((k) => chip.classList.contains('is-' + k))[0] || null, label: chip.getAttribute('aria-label'), say: p.$('chip-say').textContent };
    };
    const theirs = { key: 'x', state: 'downloading', percent: 70, minutes_left: 5, mine: false, title: 'Theirs' };
    const out = { nothing: at(), theirs: at(theirs), two: at(theirs, { ...theirs, key: 'y', title: 'Other' }) };
    p.click('chip');
    out.panel = p.panel.opened.slice();
    return out;
  },
  // The red dot: one needs attention; a viewer's, only of their own.
  dot() {
    const run = (admin, items) => {
      let tell;
      const p = page(false, { subscribe(fn) { tell = fn; } }, false, null, {}, 'robin', undefined, false, { admin });
      tell({ summary: { total: items.length, active: 0, waiting: 0, ready: 0, percent: 0 }, items });
      return p.$('chip').classList.contains('is-alert');
    };
    const stuck = (mine) => ({ key: 's' + mine, state: 'needs_attention', mine, title: 'Stuck' });
    const going = { key: 'g', state: 'downloading', percent: 10, mine: true, title: 'Going' };
    return {
      viewerOwn: run(false, [going, stuck(true)]),
      viewerTheirs: run(false, [going, stuck(false)]),
      adminTheirs: run(true, [stuck(false)]),
      none: run(true, [going]),
    };
  },
  // Every link to Downloads opens the panel over the page, and Escape gives the link back its focus.
  dlOpen() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } });
    tell({ summary: { total: 0, active: 0, waiting: 0, ready: 0, percent: 0 }, items: [] });
    let prevented = null;
    p.doc.addEventListener('click', (e) => { prevented = e.defaultPrevented; });
    p.$('dl-link').focus();
    p.click('dl-link');
    const out = { prevented, open: p.$('dl-pop').hasAttribute('open'), panel: p.panel.opened.length };
    p.key('Escape');
    out.back = p.focused();
    p.click('dl-link', { metaKey: true });
    out.newTab = p.$('dl-pop').hasAttribute('open');
    return out;
  },
  // The old address of Downloads opens the panel as the page loads, and leaves the address clean.
  dlAddress() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } }, false, null, {}, 'robin', undefined, false, { search: '?view=list&dl=1' });
    // with nothing of theirs on its way, and so no pill, it stays open all the same
    tell({ summary: { total: 0, active: 0, waiting: 0, ready: 0, percent: 0 }, items: [] });
    const q = page(false, { subscribe() {} }, false, null, {}, 'robin', undefined, false, { search: '?dl=10' });
    return { open: p.$('dl-pop').hasAttribute('open'), address: p.replaced, other: q.$('dl-pop').hasAttribute('open') };
  },
  // The Profile pane's Downloads row shuts the pane, and the panel opens once it is gone.
  dlFromPane() {
    const pane = { closed: 0, close() { pane.closed += 1; return Promise.resolve(true); } };
    const p = page(false, null, false, pane, {}, 'robin', undefined, false, { admin: true });
    p.$('you').classList.add('is-open');
    p.click('dl-link');
    const out = { closed: pane.closed, openAtOnce: p.$('dl-pop').hasAttribute('open') };
    p.$('you').classList.remove('is-open');
    p.fire('mm:you-hidden', null);
    out.openAfter = p.$('dl-pop').hasAttribute('open');
    p.fire('mm:you-hidden', null);
    out.panels = p.panel.opened.length;
    return out;
  },
  // The pane asks first about unsaved changes. Kept (Keep editing), a later close with no press or
  // key opens no panel; let go (Discard), the panel opens once the pane is gone.
  async dlFromPaneAsked({ kept = true } = {}) {
    const pane = { close: () => Promise.resolve(!kept) };
    const p = page(false, null, false, pane, {}, 'robin', undefined, false, { admin: true });
    p.$('you').classList.add('is-open');
    p.click('dl-link');
    await null;
    p.$('you').classList.remove('is-open');
    p.fire('mm:you-hidden', null);
    return { open: p.$('dl-pop').hasAttribute('open') };
  },
  // A link out to a new tab leaves the panel open; one that goes on in this tab closes it.
  dlLinks() {
    const p = page(false, { subscribe() {} });
    const list = p.$('pop-list');
    list.appendChild(build(p.doc, ['a', { id: 'out', href: 'http://radarr.lan/movie/x', target: '_blank' }, 'View']));
    list.appendChild(build(p.doc, ['a', { id: 'here', href: '/' }, 'Open']));
    p.click('dl-link');
    p.click('out');
    const out = { afterOut: p.$('dl-pop').hasAttribute('open') };
    p.click('here');
    out.afterHere = p.$('dl-pop').hasAttribute('open');
    return out;
  },
  // /downloads opens the panel as the page loads, and the address becomes the page's own.
  dlPath() {
    const p = page(false, { subscribe() {} }, false, null, {}, 'robin', undefined, false, { pathname: '/downloads', search: '?view=list' });
    const q = page(false, { subscribe() {} }, false, null, {}, 'robin', undefined, false, { pathname: '/downloads-old' });
    return { open: p.$('dl-pop').hasAttribute('open'), address: p.replaced, other: q.$('dl-pop').hasAttribute('open') };
  },
  // One of this person's own seen on its way and now ready: the chip says so for a while, and a
  // toast offers to play it.
  readyMoment() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } });
    const timers = [];
    p.win.setTimeout = (fn, ms) => { timers.push({ fn, ms }); };
    const toasts = [];
    const dismissed = [];
    p.win.UIFeedback = {
      toast: (msg, opts) => {
        const node = build(p.doc, ['div', { class: 'ui-toast' }, ['span', { class: 'ui-toast__msg' }, msg], ['button', { class: 'ui-toast__action' }, opts.action.label]]);
        toasts.push({ msg, opts, node });
        return node;
      },
      dismiss: (node) => dismissed.push(node),
    };
    const went = [];
    p.win.location.assign = (url) => went.push(url);
    const film = (state, extra) => ({ key: 'a', state, mine: true, title: 'Dune', href: '/#title=tmdb-movie-1', percent: 90, playable: true, ...extra });
    const at = (...items) => tell({ summary: { total: items.length, active: 0, waiting: 0, ready: 0, percent: 0 }, items });
    const kind = () => ['dl', 'look', 'ready'].filter((k) => p.$('chip').classList.contains('is-' + k))[0] || null;
    const out = {};
    // ready already on the first answer: nothing to announce
    at(film('ready'));
    out.firstReady = { kind: kind(), toasts: toasts.length };
    // somebody else's that finishes says nothing
    at({ ...film('downloading'), key: 'x', mine: false });
    at({ ...film('ready'), key: 'x', mine: false });
    out.theirs = toasts.length;
    // Friday 20 November 2026 at noon, asked for on the Wednesday before
    p.clock.now = Date.UTC(2026, 10, 20, 12);
    const asked = { key: 'b', poster_url: '/api/watch/img/tmdb/w342/p.jpg', asked_at: '2026-11-18T09:30:00+00:00' };
    at(film('downloading', asked));
    at(film('ready', asked));
    out.moment = { kind: kind(), name: p.$('chip-name').textContent, label: p.$('chip').getAttribute('aria-label'), toast: toasts.map((t) => [t.msg, t.opts.action.label]) };
    p.click('chip-play');
    out.played = went.slice();
    out.popAfterPlay = p.$('dl-pop').hasAttribute('open');
    toasts[0].opts.action.onClick();
    out.toastPlayed = went.slice();
    const told = toasts[0].node;
    const poster = told.querySelector('.ui-toast__poster');
    out.toastDrawn = {
      poster: poster && poster.src,
      asked: told.querySelector('.ui-toast__sub').textContent,
      close: told.querySelector('.ui-toast__close').getAttribute('aria-label'),
      play: told.querySelector('.ui-toast__action').childNodes.map((n) => (n.nodeType === 1 ? n.tagName.toLowerCase() : n.textContent)),
    };
    told.querySelector('.ui-toast__close').click();
    out.closed = dismissed.length === 1 && dismissed[0] === told;
    timers.filter((t) => t.ms === 10000).forEach((t) => t.fn());
    out.after = { kind: kind(), on: p.$('slot').classList.contains('is-on') };
    return out;
  },
  // A link or poster with a tab or newline in it is refused, since a browser would strip the character.
  unsafeReady() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } });
    p.win.setTimeout = () => {};
    const toasts = [];
    p.win.UIFeedback = {
      toast: (msg, opts) => {
        const node = build(p.doc, ['div', { class: 'ui-toast' }, ['span', { class: 'ui-toast__msg' }, msg], ['button', { class: 'ui-toast__action' }, opts.action.label]]);
        toasts.push({ opts, node });
        return node;
      },
      dismiss() {},
    };
    const went = [];
    p.win.location.assign = (url) => went.push(url);
    const film = (state) => ({ key: 'a', state, mine: true, title: 'Dune', href: '/\t/evil.example/x', poster_url: '/\n/evil.example/p.jpg', percent: 90, playable: true });
    const at = (items) => tell({ summary: { total: items.length, active: 0, waiting: 0, ready: 0, percent: 0 }, items });
    at([film('downloading')]);
    at([film('ready')]);
    const poster = toasts[0].node.querySelector('.ui-toast__poster');
    toasts[0].opts.action.onClick();
    p.click('chip-play');
    return { poster: poster ? poster.src : null, went: went.slice() };
  },
  // A viewer's chip goes with the last of their downloads, and would take the open panel with it:
  // it stays while the panel is open and goes once the panel is closed.
  readyPanelOpen() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } });
    const timers = [];
    p.win.setTimeout = (fn, ms) => { timers.push({ fn, ms }); };
    p.win.UIFeedback = { toast: () => null };
    const film = (state) => ({ key: 'a', state, mine: true, title: 'Dune', href: '/#title=tmdb-movie-1', percent: 90, playable: true });
    const at = (...items) => tell({ summary: { total: items.length, active: 0, waiting: 0, ready: 0, percent: 0 }, items });
    const seen = () => ({ open: p.$('dl-pop').hasAttribute('open'), on: p.$('slot').classList.contains('is-on') });
    at(film('downloading'));
    at(film('ready'));
    p.click('chip');
    const out = { opened: seen() };
    timers.filter((t) => t.ms === 10000).forEach((t) => t.fn());
    out.timeUp = seen();
    p.key('Escape');
    out.closed = seen();
    return out;
  },
  // An admin's pill tells of everybody's downloads, but says Ready only of the admin's own.
  adminReady() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } }, false, null, {}, 'alex', undefined, false, { admin: true });
    p.win.setTimeout = () => {}; // the moment outlasts the scenario
    const toasts = [];
    p.win.UIFeedback = { toast: (msg) => { toasts.push(msg); return null; } };
    const film = (key, state, mine) => ({ key, state, mine, title: 'T' + key, href: '/#title=tmdb-movie-1', percent: 90, playable: true });
    const at = (...items) => tell({ summary: { total: items.length, active: 0, waiting: 0, ready: 0, percent: 0 }, items });
    const kind = () => ['dl', 'look', 'ready'].filter((k) => p.$('chip').classList.contains('is-' + k))[0] || null;
    at(film('x', 'downloading', false));
    at(film('x', 'ready', false));
    const theirs = { kind: kind(), toasts: toasts.length };
    at(film('x', 'ready', false), film('a', 'downloading', true));
    at(film('x', 'ready', false), film('a', 'ready', true));
    return { theirs, own: { kind: kind(), toasts: toasts.slice() } };
  },
  // The ready toast says by the day when they asked: in the page's time zone, as the clock reads.
  askedDays() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } });
    const said = [];
    p.win.UIFeedback = {
      toast: (msg) => {
        const node = build(p.doc, ['div', {}, ['span', { class: 'ui-toast__msg' }, msg]]);
        said.push(node);
        return node;
      },
    };
    p.clock.now = Date.UTC(2026, 10, 20, 0, 30); // just after midnight
    ['2026-11-20T00:10:00+00:00', '2026-11-19T23:50:00+00:00', '2026-11-16T12:00:00+00:00', '2026-11-13T12:00:00+00:00', null].forEach((at, n) => {
      const film = (state) => ({ key: 'k' + n, state, mine: true, title: 'T', href: '/', percent: 50, playable: true, asked_at: at });
      tell({ summary: { total: 1, active: 1, waiting: 0, ready: 0, percent: 0 }, items: [film('downloading')] });
      tell({ summary: { total: 1, active: 0, waiting: 0, ready: 1, percent: 0 }, items: [film('ready')] });
    });
    return said.map((node) => { const sub = node.querySelector('.ui-toast__sub'); return sub && sub.textContent; });
  },
  // The chip goes while it has the focus, or its list has: the focus goes on to the profile button.
  chipGoesWithFocus() {
    let tell;
    const p = page(false, { subscribe(fn) { tell = fn; } });
    const one = { key: 'a', state: 'downloading', percent: 40, mine: true, title: 'Dune', href: '/' };
    const none = { summary: { total: 0, active: 0, waiting: 0, ready: 0, percent: 0 }, items: [] };
    const some = { summary: { total: 1, active: 1, waiting: 0, ready: 0, percent: 40 }, items: [one] };
    tell(some);
    p.$('chip').focus();
    tell(none);
    const out = { fromChip: p.focused() };
    tell(some);
    p.click('chip');
    out.listOpen = p.$('dl-pop').hasAttribute('open');
    tell(none);
    out.fromList = p.focused();
    tell(some);
    p.$('elsewhere').focus();
    tell(none);
    out.elsewhere = p.focused();
    return out;
  },
  // On a phone the list is a sheet over an inert page: the chip going takes the sheet with it, and
  // the focus still reaches the profile button.
  chipGoesFromTheSheet() {
    let tell;
    const p = page(true, { subscribe(fn) { tell = fn; } });
    const own = Node.prototype.focus;
    // As a browser does: nothing in an inert part of the page takes the focus.
    Node.prototype.focus = function (o) { for (let n = this; n; n = n.parentNode) if (n.inert) return; own.call(this, o); };
    try {
      const one = { key: 'a', state: 'downloading', percent: 40, mine: true, title: 'Dune', href: '/' };
      tell({ summary: { total: 1, active: 1, waiting: 0, ready: 0, percent: 40 }, items: [one] });
      p.click('chip');
      const opened = { open: p.$('dl-pop').hasAttribute('open'), inert: p.inert().includes('main') };
      tell({ summary: { total: 0, active: 0, waiting: 0, ready: 0, percent: 0 }, items: [] });
      return { opened, open: p.$('dl-pop').hasAttribute('open'), pageInert: p.inert().includes('main'), focused: p.focused() };
    } finally {
      Node.prototype.focus = own;
    }
  },
  // Nothing tells of downloads: the rest of the bar works.
  noDownloads() {
    const p = page(false);
    p.click('button');
    return { open: p.open(), name: p.$('button').getAttribute('aria-label') };
  },
  // The brand takes an island of its own once the page has moved under the bar.
  scrolled() {
    const p = page(false);
    const at = (y) => { p.win.scrollY = y; p.win.listeners.scroll(); return p.$('top').classList.contains('is-scrolled'); };
    return { rest: p.$('top').classList.contains('is-scrolled'), down: at(300), nudged: at(3), back: at(0) };
  },
  // Log out from the menu: the POST at once, the page leaving, and the sign-in page once both are done.
  // *answer* is how the POST is answered: a fetch Response's fields, 'offline' or 'never'.
  async logOut({ answer = { type: 'opaqueredirect', status: 0 }, reduced = false, avatarAt = 10, playedFirst = false } = {}) {
    const p = page(false, null, reduced);
    const html = p.doc.documentElement;
    p.$('top').appendChild(build(p.doc, ['span', { class: 'profile-ava', id: 'ava' }]));
    p.$('ava').getBoundingClientRect = () => ({ top: avatarAt, bottom: avatarAt + 32, left: 340, right: 372, width: 32, height: 32 });
    p.$('panel').getBoundingClientRect = () => ({ top: 60, bottom: 460, left: 116, right: 372, width: 256, height: 400 });
    Object.assign(p.win, { innerWidth: 400, innerHeight: 800 });
    const timers = [];
    p.win.setTimeout = (fn, ms) => { timers.push({ fn, ms }); };
    const fire = (ms) => timers.filter((t) => t.ms === ms).forEach((t) => t.fn());
    const sent = [];
    let answered;
    p.win.fetch = (url, how) => {
      sent.push([url, how]);
      return new Promise((resolve, reject) => { answered = () => (answer === 'offline' ? reject(new TypeError('Failed to fetch')) : answer !== 'never' && resolve(answer)); });
    };
    const went = [];
    p.win.location.replace = (url) => went.push(url);
    const form = p.$('out-form');
    form.action = 'http://app.test/api/auth/logout';
    let submitted = 0;
    form.submit = () => { submitted += 1; };
    p.click('button');
    const before = timers.length;
    const submit = () => {
      const e = { prevented: false, preventDefault() { e.prevented = true; } };
      form.listeners.submit.forEach((fn) => fn(e));
      return e.prevented;
    };
    const out = { prevented: submit(), sent: sent.slice(), leaving: html.className.split(' ').filter(Boolean) };
    out.fold = ['--fx', '--fy', '--fs'].map((k) => p.$('panel').style[k]);
    submit();
    out.sentTwice = sent.length;
    const order = playedFirst ? ['played', 'answer'] : ['answer', 'played'];
    const leaveMs = Math.min(...timers.slice(before).map((t) => t.ms));
    out.leaveMs = leaveMs;
    out.steps = [];
    for (const step of order) {
      if (step === 'answer') { answered(); await new Promise((r) => setImmediate(r)); } else fire(leaveMs);
      out.steps.push([step, went.slice(), submitted]);
    }
    fire(2000);
    out.atLatest = [went.slice(), submitted];
    return out;
  },
  // Loaded where the browser put the page back, scrolled: the bar takes its glass at once, and
  // fades it only once the person moves the page themselves.
  restoredScroll() {
    const p = page(true, null, false, false, {}, 'robin', undefined, false, { scrollY: 600 });
    const bar = p.$('top');
    const marks = () => ['is-scrolled', 'is-still'].filter((c) => bar.classList.contains(c));
    const scroll = (y) => { p.win.scrollY = y; p.win.listeners.scroll({}); return marks(); };
    const out = { loaded: marks(), putBack: scroll(0) };
    scroll(600);
    p.win.listeners.wheel({});
    out.moved = marks();
    out.toTop = scroll(0);
    out.down = scroll(600);
    return out;
  },
  // Once the page is loaded and put back, a scroll that no press, touch or key began (the scrollbar
  // dragged, a jump the page makes) is the person's too: the glass fades from then on, and nothing
  // is listened for any longer.
  settledScroll() {
    const p = page(true, null, false, false, {}, 'robin', undefined, false, { scrollY: 600 });
    const bar = p.$('top');
    const marks = () => ['is-scrolled', 'is-still'].filter((c) => bar.classList.contains(c));
    const scroll = (y) => { p.win.scrollY = y; p.win.listeners.scroll({}); return marks(); };
    const heard = () => ['wheel', 'touchstart', 'pointerdown', 'load'].map((t) => (p.win.added[t] || []).length);
    const keys = (p.win.added.keydown || []).length;
    const out = { early: scroll(600) };
    p.win.listeners.load({});
    p.win.frames.splice(0).forEach((fn) => fn());
    out.dragged = scroll(0);
    out.heard = heard();
    out.keysLeft = keys - (p.win.added.keydown || []).length;
    out.down = scroll(600);
    // Moved by a press first, the same: nothing left listening.
    const q = page(true, null, false, false, {}, 'robin', undefined, false, { scrollY: 600 });
    q.win.listeners.pointerdown({});
    out.pressed = ['wheel', 'touchstart', 'pointerdown', 'load'].map((t) => (q.win.added[t] || []).length);
    return out;
  },
  // A sheet of the bar's over the whole of a phone's screen marks the page while it is open.
  sheetMarks({ phone = true } = {}) {
    let tell;
    const p = page(phone, { subscribe(fn) { tell = fn; } });
    tell({ summary: { total: 1, active: 1, waiting: 0, ready: 0, percent: 40 }, items: [{ key: 'a', state: 'downloading', percent: 40, mine: true, title: 'Dune' }] });
    const marked = () => p.doc.documentElement.classList.contains('has-nav-sheet');
    const out = { before: marked() };
    p.click('chip'); out.pop = marked();
    p.key('Escape'); out.popShut = marked();
    p.click('button'); out.menu = marked();
    p.key('Escape'); out.menuShut = marked();
    return out;
  },
  // The island's swell: what lights it, what holds it, and that its frames stop once it rests.
  swell(opts = {}) {
    const { p, state, changed } = swellRig(opts);
    const out = {};
    p.fire('pointerover', p.$('button'), { pointerType: 'touch', clientX: 50 });
    out.touch = state();
    p.fire('pointerover', p.$('button'), { pointerType: 'mouse', clientX: 50 });
    out.mouse = state();
    out.still = state();
    p.fire('pointerover', p.$('main'), { pointerType: 'mouse', clientX: 200 });
    out.left = state();
    p.$('chip').setAttribute('aria-expanded', 'true');
    out.open = changed();
    p.$('you').classList.add('is-open');
    out.underPane = changed();
    return out;
  },
  // The keyboard's focus swells the island round its item; a press's focus (no ring) does not.
  swellKeys(opts = {}) {
    const { p, state } = swellRig(opts);
    const ring = (id, on) => { const el = p.$(id); const own = el.matches; el.matches = (sel) => (sel === ':focus-visible' ? on : own.call(el, sel)); };
    ring('button', false);
    p.fire('focusin', p.$('button'));
    const pressed = state();
    p.fire('focusout', p.$('button'));
    state();
    ring('button', true);
    p.fire('focusin', p.$('button'));
    return { pressed, keyed: state() };
  },
  // A still mouse over the chip as its slot closes, or as it leaves the page: the panel open from the
  // profile button takes the swell, and the swell's middle says round which.
  swellGone({ how = 'closed' } = {}) {
    const { p, state, changed, mid } = swellRig();
    p.$('slot').classList.add('is-on');
    p.fire('pointerover', p.$('chip'), { pointerType: 'mouse', clientX: 10 });
    const onChip = { ...state(), mid: mid() };
    if (how === 'closed') p.$('slot').classList.remove('is-on');
    else p.$('slot').remove();
    p.$('button').setAttribute('aria-expanded', 'true');
    return { onChip, after: { ...changed(), mid: mid() } };
  },
  // The first frame of a move after the swell has rested a while steps as far as one after a frame.
  swellPause({ gap = 0 } = {}) {
    const { p, state, mid, clock } = swellRig();
    p.$('slot').classList.add('is-on');
    p.fire('pointerover', p.$('chip'), { pointerType: 'mouse', clientX: 10 });
    state();
    const from = mid();
    clock.now += gap;
    p.fire('pointerover', p.$('button'), { pointerType: 'mouse', clientX: 50 });
    p.win.frames.shift()(clock.now += 1000 / 60);
    return { moved: mid() - from };
  },
  // At frames *ms* apart: how many it takes to rest, and how far past its height it swells on the way.
  swellSteady({ ms = 1000 / 60 } = {}) {
    const { p, clock } = swellRig();
    p.fire('pointerover', p.$('button'), { pointerType: 'mouse', clientX: 50 });
    let frames = 0;
    let tallest = 0;
    while (p.win.frames.length && frames < 500) {
      p.win.frames.shift()(clock.now += ms);
      frames++;
      tallest = Math.max(tallest, Number(p.doc.querySelector('.swell__blob').getAttribute('height')));
    }
    return { frames, tallest, rest: Number(p.doc.querySelector('.swell__blob').getAttribute('height')) };
  },
  // Back to the page from the history after log-out: what it took away comes back; a fresh load is untouched.
  pageshow({ menuless = false } = {}) {
    const p = page(false, null, false, false, {}, 'robin', undefined, menuless);
    const html = p.doc.documentElement;
    const show = (persisted) => {
      html.classList.add('is-leaving', 'is-leaving-flat');
      p.win.listeners.pageshow({ persisted });
      return html.className.split(' ').filter(Boolean);
    };
    return { fresh: show(false), restored: show(true) };
  },
};

Promise.resolve(scenarios[process.argv[2]](JSON.parse(process.argv[3] || '{}'))).then((out) => process.stdout.write(JSON.stringify(out)));
