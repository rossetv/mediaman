// Runs the real ui-feedback.js against the fake DOM: whether Ctrl+Z presses a toast's Undo (pressed), and confirms asked
// together (stacked). Usage: node ui_feedback_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, fire } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
/* ui-feedback.js and the helper its confirm needs, in a page's context. */
const load = (ctx) => {
  if (typeof ctx.clearTimeout !== 'function') ctx.clearTimeout = () => {};
  ctx.ModalA11y = ctx.ModalA11y || { register() {}, onOpened() {}, onClosed() {} };
  ['core/dom.js', 'ui-feedback.js'].forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx));
};

/* *dialog*: one on the page, as { attrs, box: false for none, visibility }. */
function press({ dialog, own, other, confirm, key = {}, field } = {}) {
  const doc = makeDocument();
  let visibility = 'visible';
  let from = null;
  if (dialog) {
    const d = doc.body.appendChild(build(doc, ['div', { role: 'dialog', 'aria-modal': 'true', ...dialog.attrs }]));
    if (own) from = d;
    if (dialog.box === false) d.getClientRects = () => [];
    visibility = dialog.visibility || 'visible';
  }
  if (other) doc.body.appendChild(build(doc, ['div', { role: 'dialog', 'aria-modal': 'true' }]));
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout() {}, requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ display: 'flex', visibility, transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  if (confirm) ctx.UIFeedback.confirm({ title: 'Sure?' });
  let undone = 0;
  const toast = ctx.UIFeedback.toast('Kept', { dialog: from, action: { label: 'Undo', onClick: () => { undone += 1; } } });
  const button = toast.querySelector('.ui-toast__action');
  button.click = () => button.listeners.click.forEach((fn) => fn({}));
  const target = field ? doc.createElement(field) : doc.body;
  doc.listeners.keydown.forEach((fn) => fn({ key: 'z', ctrlKey: true, target, preventDefault() {}, ...key }));
  return undone === 1;
}

/* Two confirms asked at once; *close* says what closes first. What each answered, and how many are still open. */
async function stacked(close) {
  const doc = makeDocument();
  let now = 0; // each look at the clock is a second on, so no click comes too soon after a dialog opens
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout() {}, requestAnimationFrame() {}, Array, Math, performance: { now: () => (now += 1000) }, WeakMap, parseFloat, Promise,
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const answers = [null, null];
  [0, 1].forEach((i) => ctx.UIFeedback.confirm({ title: 'Sure?' }).then((yes) => { answers[i] = yes; }));
  const overlays = doc.querySelectorAll('.ui-confirm-overlay');
  const ids = new Set(overlays.map((o) => o.id)).size;
  if (close !== null) overlays[close].querySelectorAll('button')[1].listeners.click.forEach((fn) => fn({}));
  ctx.UIFeedback.dismissConfirm();
  await Promise.resolve();
  await Promise.resolve();
  return { ids, answers };
}

/* What names the dialog and what describes it, as text. */
function named() {
  const says = (opts) => {
    const { doc, ui } = page();
    ui.confirm(opts);
    const dialog = doc.querySelector('.ui-confirm-overlay');
    const text = (attr) => (dialog.hasAttribute(attr) ? doc.getElementById(dialog.getAttribute(attr)).textContent : null);
    return [text('aria-labelledby'), text('aria-describedby')];
  };
  return { body: says({ title: 'Delete it?', body: 'For good.' }), none: says({ title: 'Delete it?' }) };
}

/* The width of the page's scrollbar, held while a confirm is open. */
function bar() {
  const { doc, ui, win } = page();
  const root = doc.documentElement;
  Object.assign(root, { clientWidth: 1265, style: { setProperty(k, v) { this[k] = v; }, removeProperty(k) { delete this[k]; } } });
  win.innerWidth = 1280;
  ui.confirm({ title: 'Sure?' });
  const held = root.style['--page-bar'];
  ui.dismissConfirm();
  return { held, after: root.style['--page-bar'] || null };
}

/* Confirms over a history that steps only when told to: what Back answers, what a button leaves in
   the history, and whether a yes is answered before the history has stepped back. */
async function back() {
  const doc = makeDocument();
  const entries = [null];
  const timers = [];
  const listeners = [];
  let at = 0;
  let stepping = null;
  let now = 0;
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout(fn, ms) { if (!ms) timers.push(fn); }, clearTimeout() {}, requestAnimationFrame() {}, Array, Object, Math, performance: { now: () => (now += 1000) }, WeakMap, parseFloat, Promise,
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
    location: { pathname: '/', search: '', hash: '', href: '/' },
    addEventListener(type, fn) { if (type === 'popstate') listeners.push(fn); },
    history: {
      get state() { return entries[at]; },
      pushState(state) { entries.splice(++at, entries.length, state); },
      replaceState(state) { entries[at] = state; },
      go(by) { stepping = by; },
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const run = async () => { for (let i = 0; i < 4; i++) { timers.splice(0).forEach((fn) => fn()); await Promise.resolve(); } };
  const step = async (by) => { stepping = null; at += by; listeners.forEach((fn) => fn({ stopImmediatePropagation() {} })); await run(); };
  const ask = () => {
    const said = { answer: null };
    ctx.UIFeedback.confirm({ title: 'Sure?' }).then((yes) => { said.answer = yes; });
    return said;
  };
  const press = async (n) => { const o = doc.querySelectorAll('.ui-confirm-overlay').pop(); o.querySelectorAll('button')[n].listeners.click.forEach((fn) => fn({})); await run(); };
  const out = {};
  let said = ask();
  await step(-1);
  out.back = [said.answer, at];
  said = ask();
  await press(1);
  out.yesBeforeTheStep = said.answer;
  await step(stepping);
  out.yes = [said.answer, at];
  return out;
}

/* Whether a toast is still there as its time runs out, and once the pointer has left it. */
function underPointer(show, pointer) {
  const doc = makeDocument();
  const timers = []; // a toast's own time, not the short wait for its fade
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout(fn, ms) { if (ms >= 2000) timers.push(fn); }, requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: (q) => ({ matches: /hover/.test(q) && pointer }),
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const toast = show(ctx.UIFeedback);
  let over = true;
  toast.matches = (sel) => sel === ':hover' && over;
  const timeUp = () => { timers.splice(0).forEach((fn) => fn()); return !toast.classList.contains('is-leaving'); };
  const held = timeUp();
  over = false;
  return [held, timeUp()];
}
const held = () => ({
  error: underPointer((ui) => ui.error('No luck'), true),
  // a tap leaves :hover on the toast until the next one
  errorAfterATap: underPointer((ui) => ui.error('No luck'), false),
  plain: underPointer((ui) => ui.toast('Saved'), true),
});

/* An Undo marked out of use while mediaman is away: whether the message is still there as each of
   its times runs out, and how long each is. With *dismissed*, it is taken away meanwhile. */
function away(dismissed) {
  const doc = makeDocument();
  const timers = [];
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout(fn, ms) { if (ms >= 2000) timers.push([fn, ms]); }, requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const toast = ctx.UIFeedback.toast('Saved', { action: { label: 'Undo', onClick: () => {} } });
  const button = toast.querySelector('.ui-toast__action');
  const out = { waits: [], there: [] };
  const timeUp = () => {
    timers.splice(0).forEach(([fn, ms]) => { out.waits.push(ms); fn(); });
    out.there.push(!toast.classList.contains('is-leaving'));
  };
  button.setAttribute('data-offline', '');
  timeUp();
  if (dismissed) ctx.UIFeedback.dismiss(toast);
  timeUp();
  button.removeAttribute('data-offline');
  timeUp();
  timeUp();
  return out;
}

/* A toast held hidden while its time runs out, and one made while they are held: whether each is still there,
   and how long each waits once shown again. */
function waits() {
  const doc = makeDocument();
  const timers = [];
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout(fn, ms) { if (ms >= 2000) timers.push([fn, ms]); }, requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const ui = ctx.UIFeedback;
  const there = (t) => !t.classList.contains('is-leaving');
  const first = ui.toast('Saved');
  ui.hold(true);
  const late = ui.toast('Moved');
  timers.splice(0).forEach(([fn]) => fn());
  const out = { held: [there(first), there(late)], hidden: doc.getElementById('ui-toast-host').style.visibility };
  ui.hold(false);
  out.shown = doc.getElementById('ui-toast-host').style.visibility;
  out.waits = timers.map(([, ms]) => ms);
  timers.splice(0).forEach(([fn]) => fn());
  out.after = [there(first), there(late)];
  return out;
}

/* A toast hidden while held has its timer cancelled, so it cannot expire while hidden, and gets its
   full time again once shown. */
function heldTimers() {
  const doc = makeDocument();
  const timers = [];
  const cleared = [];
  let id = 0;
  const ctx = {
    document: doc, navigator: { platform: 'Linux' },
    setTimeout(fn, ms) { timers.push({ id: ++id, fn, ms }); return id; },
    clearTimeout(x) { cleared.push(x); },
    requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const ui = ctx.UIFeedback;
  const toast = ui.toast('Kept', { action: { label: 'Undo', onClick() {} } });
  const first = timers[timers.length - 1];
  ui.hold(true);
  const held = {
    cancelled: cleared.includes(first.id),
    running: timers.filter((t) => t.id > first.id).length,
    still: !toast.classList.contains('is-leaving'),
  };
  first.fn();
  held.stillAfter = !toast.classList.contains('is-leaving');
  ui.hold(false);
  const last = timers[timers.length - 1];
  return { held, waits: last.ms, resumed: last.id !== first.id && !cleared.includes(last.id) };
}

/* What a confirm answers to clicks, each [on, ms, detail]: on its main button, its Cancel, its title or its backdrop,
   *ms* after it opened, whatever the time of day is put to since, as click number *detail* of a run of clicks. null where they did nothing. */
const clicked = (on, ms, detail) => clicks([[on, ms, detail]]);
async function clicks(list) {
  const doc = makeDocument();
  let now = 1000;
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout() {}, requestAnimationFrame() {}, Array, Math, WeakMap, parseFloat, Promise,
    // the wall clock is put back as soon as the dialog is open
    performance: { now: () => now }, Date: { now: () => (now === 1000 ? 5000 : 0) },
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  let answer = null;
  // The press that asks begins a little before the dialog comes.
  now -= 60;
  fire(doc, doc.body, 'pointerdown');
  now += 60;
  ctx.UIFeedback.confirm({ title: 'Delete it?' }).then((yes) => { answer = yes; });
  const overlay = doc.querySelector('.ui-confirm-overlay');
  const [cancel, main] = overlay.querySelectorAll('button');
  const opened = now;
  list.forEach(([on, ms, detail]) => {
    const target = { main, cancel, backdrop: overlay, title: overlay.querySelector('.ui-confirm-title') }[on];
    now = opened + ms;
    if (detail) fire(doc, target, 'pointerdown');
    fire(doc, target, 'click', { detail });
  });
  await Promise.resolve();
  await Promise.resolve();
  return answer;
}
const stray = async () => ({
  // the second click of a double click on what asked
  doubleClick: [await clicked('main', 150, 2), await clicked('backdrop', 150, 2), await clicked('cancel', 150, 2)],
  // a second tap, which no browser numbers, or a slow click before the dialog could be read
  early: [await clicked('main', 250, 1), await clicked('backdrop', 250, 1), await clicked('cancel', 250, 1)],
  cancelKey: await clicked('cancel', 100, 0),
  meant: [await clicked('main', 400, 1), await clicked('backdrop', 400, 1), await clicked('cancel', 400, 1)],
  // a double click that began in it, on its words
  run: await clicks([['title', 1000, 1], ['main', 1200, 2]]),
  // a double or triple click on what asked, slow enough to outlast the first moments
  strayRun: [await clicks([['main', 200, 2], ['main', 400, 3]]), await clicks([['backdrop', 200, 2], ['backdrop', 400, 3]]), await clicks([['cancel', 200, 2], ['cancel', 400, 3]])],
  // Enter or Space on a button is a click numbered 0
  byKey: [await clicked('main', 400, 0), await clicked('cancel', 400, 0)],
});

const open = { attrs: {} };
const pressed = () => ({
  nothingOpen: press(),
  closedInside: press({ dialog: { attrs: {}, box: false } }),
  open: press({ dialog: open }),
  itsOwn: press({ dialog: open, own: true }),
  anotherOverItsOwn: press({ dialog: open, own: true, other: true }),
  confirmOverItsOwn: press({ dialog: open, own: true, confirm: true }),
  textFieldInItsOwn: press({ dialog: open, own: true, field: 'input' }),
  ariaHidden: press({ dialog: { attrs: { 'aria-hidden': 'true' } } }),
  invisible: press({ dialog: { attrs: {}, visibility: 'hidden' } }),
  notModal: press({ dialog: { attrs: { 'aria-modal': 'false' } } }),
  confirm: press({ confirm: true }),
  textField: press({ field: 'input' }),
  redo: press({ key: { shiftKey: true } }),
});

/* A page to show toasts on: *phone* is a narrow one. */
function page(phone) {
  const doc = makeDocument();
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout() {}, requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: (q) => ({ matches: /max-width/.test(q) && !!phone }),
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  return { doc, ui: ctx.UIFeedback, win: ctx };
}

/* A message closed by either of its buttons, reached from a button of the page's. */
function focusBack() {
  return ['.ui-toast__close', '.ui-toast__action'].map((button) => {
    const { doc, ui } = page();
    const was = doc.body.appendChild(build(doc, ['button', {}]));
    const toast = ui.toast('Near the limit', { action: { label: 'View', onClick() {} }, close() {} });
    const pressed = toast.querySelector(button);
    pressed.focus();
    fire(doc, pressed, 'focusin', { relatedTarget: was });
    fire(doc, pressed, 'click');
    return doc.activeElement === was;
  });
}

/* Toasts while something is full screen, and as that begins and ends. */
function fullscreen() {
  const { doc, ui } = page();
  const player = doc.body.appendChild(build(doc, ['div', { id: 'player' }]));
  const video = player.appendChild(build(doc, ['video', {}]));
  const home = () => { const p = doc.getElementById('ui-toast-host').parentNode; return p === doc.body ? 'body' : p.id; };
  const change = (name, el) => { doc[name] = el; (doc.listeners[name.replace('Element', 'change').toLowerCase()] || []).forEach((fn) => fn({})); };
  const out = {};
  change('fullscreenElement', player);
  ui.toast('Kept', { action: { label: 'Undo', onClick() {} } });
  out.shownIn = home();
  const undo = doc.querySelector('.ui-toast__action');
  undo.focus();
  change('fullscreenElement', null);
  out.after = home();
  out.focusKept = doc.activeElement === undo;
  change('webkitFullscreenElement', player);
  out.webkit = home();
  change('webkitFullscreenElement', null);
  /* A video alone shows nothing but itself. */
  change('fullscreenElement', video);
  out.video = home();
  out.hosts = doc.querySelectorAll('.ui-toast-host').length;
  return out;
}

/* A confirm asked while something is full screen, and one asked once that has ended. */
function confirmFullscreen() {
  const { doc, ui } = page();
  const player = doc.body.appendChild(build(doc, ['div', { id: 'player' }]));
  const where = () => { const o = doc.querySelector('.ui-confirm-overlay'); return o.parentNode === doc.body ? 'body' : o.parentNode.id; };
  doc.fullscreenElement = player;
  ui.confirm({ title: 'Replace this copy?' });
  const out = { full: where() };
  ui.dismissConfirm();
  doc.fullscreenElement = null;
  ui.confirm({ title: 'Replace this copy?' });
  out.after = doc.querySelectorAll('.ui-confirm-overlay').map((o) => (o.parentNode === doc.body ? 'body' : o.parentNode.id)).pop();
  return out;
}

/* The toasts still there after the ones named, an Undo among them where the name ends so. */
function stays(names, phone) {
  const { doc, ui } = page(phone);
  names.forEach((name) => {
    if (/Undo$/.test(name)) ui.toast(name, { action: { label: 'x', onClick() {} } });
    else if (/Error$/.test(name)) ui.error(name);
    else if (/Stays$/.test(name)) ui.toast(name, { stay: true });
    else ui.toast(name);
  });
  return doc.querySelectorAll('.ui-toast:not(.is-leaving)').map((t) => t.textContent.replace(/x$/, ''));
}
const onPhone = () => ({
  wide: stays(['a', 'b', 'c', 'd'], false),
  wideUndo: stays(['1 Undo', '2 Undo', '3 Undo', '4 Undo'], false),
  wideError: stays(['1 Undo', '2 Undo', '3 Undo', 'Error'], false),
  widePlain: stays(['1 Undo', '2 Undo', '3 Undo', 'a'], false),
  phone: stays(['a', 'b', 'c'], true),
  phoneUndo: stays(['1 Undo', '2 Undo', '3 Undo'], true),
  undoStays: stays(['1 Undo', 'a', 'b'], true),
  errorStays: stays(['1 Undo', 'Error', '2 Undo'], true),
  errorUndoUndo: stays(['Error', '1 Undo', '2 Undo'], true),
  undoErrorPlain: stays(['1 Undo', 'Error', 'a'], true),
  undoOverError: stays(['a', 'Error', '1 Undo', 'Other Error'], true),
  errorLast: stays(['Error', 'a', 'b'], true),
  errorOverUndo: stays(['Error', '1 Undo', 'a'], true),
});
const kept = () => ({
  phone: stays(['Stays', 'a', 'b', 'c'], true),
  phoneUndo: stays(['Stays', '1 Undo', '2 Undo'], true),
  wide: stays(['Stays', 'a', 'b', 'c', 'd'], false),
});
/* Which toasts' buttons are told with the shortcut, and which one Ctrl+Z presses, as each of *labels* has come in turn. */
function shortcut(labels) {
  const { doc, ui } = page();
  const pressed = [];
  labels.forEach((label) => {
    const button = ui.toast('t', { action: { label, onClick: () => pressed.push(label) } }).querySelector('.ui-toast__action');
    button.click = () => button.listeners.click.forEach((fn) => fn({}));
  });
  const told = doc.querySelectorAll('.ui-toast__action').map((b) => [b.getAttribute('aria-label') || b.textContent, b.getAttribute('aria-keyshortcuts')]);
  (doc.listeners.keydown || []).forEach((fn) => fn({ key: 'z', ctrlKey: true, target: doc.body, preventDefault() {} }));
  return { told, pressed };
}
const shortcuts = () => ({ other: shortcut(['Try again']), undoThenOther: shortcut(['Undo', 'Try again']), undos: shortcut(['Undo', 'Undo']) });
/* Of three stacked Undos, those on view that are told with the shortcut, at first and as the newest one of them each time is
   used, then goes by itself; and the same when an older one goes. */
function shortcutPassesOn() {
  const { doc, ui } = page();
  const toasts = ['a', 'b', 'c'].map((name) => ui.toast(name, { action: { label: 'Undo', onClick() {} } }));
  const told = () => doc.querySelectorAll('.ui-toast:not(.is-leaving) .ui-toast__action')
    .filter((b) => b.getAttribute('aria-keyshortcuts') && b.getAttribute('aria-label') === 'Undo (Ctrl+Z)').map((b) => b.parentNode.querySelector('.ui-toast__msg').textContent);
  const out = [told()];
  toasts[2].querySelector('.ui-toast__action').listeners.click.forEach((fn) => fn({}));
  out.push(told());
  ui.dismiss(toasts[0]);
  out.push(told());
  const last = ui.toast('d', { action: { label: 'Undo', onClick() {} } });
  ui.dismiss(last);
  out.push(told());
  return out;
}
/* How long a confirm asked with *leave* stays to fade, answered yes and answered no: the CSS gives a
   leaving one (data-leave) 220 ms after 80, the rest none here. */
function leaving() {
  const doc = makeDocument();
  let now = 0;
  const waits = [];
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout(fn, ms) { waits.push(ms); }, requestAnimationFrame() {}, Array, Math, WeakMap, parseFloat, Promise,
    performance: { now: () => (now += 1000) },
    getComputedStyle: (n) => (n.hasAttribute('data-leave') ? { transitionDuration: '0.22s', transitionDelay: '80ms' } : { transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const answer = (button) => {
    ctx.UIFeedback.confirm({ title: 'Log out?', leave: true });
    const overlay = doc.querySelector('.ui-confirm-overlay:not(.is-leaving)');
    waits.length = 0;
    overlay.querySelectorAll('button')[button].listeners.click.forEach((fn) => fn({}));
    return { marked: overlay.hasAttribute('data-leave'), staysMs: Math.max(...waits) };
  };
  return { yes: answer(1), no: answer(0) };
}
/* A stack of toasts with boxes of their own: what a pushed-out toast does to the page, and how the others move. */
function sliding({ reduced, budget } = {}) {
  const doc = makeDocument();
  const animations = [];
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout() {}, requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: (q) => ({ matches: /reduced/.test(q) ? !!reduced : false }),
    getComputedStyle: (n) => ({
      transitionDuration: '0s', transitionDelay: '0s', rowGap: '10px', maxHeight: budget || 'none', getPropertyValue: () => ' ease-x ',
      display: n.style.display || 'block',
    }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const ui = ctx.UIFeedback;
  const first = ui.toast('a');
  const host = doc.getElementById('ui-toast-host');
  doc.createElement('div').constructor.prototype.animate = function animate(frames, timing) {
    animations.push({ text: this.textContent, frames, timing });
    return { cancel() {} };
  };
  // Bottom anchored: each toast is 20 high with the newest lowest, so the others rise as one comes in.
  doc.createElement('div').constructor.prototype.getBoundingClientRect = function box() {
    const kids = this.parentNode && this.parentNode.id === 'ui-toast-host' ? this.parentNode.children : [];
    const flow = kids.filter((k) => !k.classList.contains('is-leaving'));
    const at = flow.indexOf(this);
    return { top: at < 0 ? 5 : (at - (flow.length - 1)) * 30, left: 4, width: 20, height: 20 };
  };
  const second = ui.toast('b');
  return { ui, doc, host, first, second, animations };
}
function slides() {
  const { ui, doc, first, second, animations } = sliding();
  // The older toast drops a slot when the newest comes in under it: it is not left to jump.
  const entry = animations.map((a) => [a.text, a.frames.translate, a.timing.duration, a.timing.easing]);
  animations.length = 0;
  ui.dismiss(second);
  return {
    entry,
    pinned: [second.style.position, second.style.left, second.style.width, second.style.margin],
    leaving: second.classList.contains('is-leaving'),
    kept: first.style.position || '',
    afterLeave: animations.map((a) => [a.text, a.frames.translate]),
    all: doc.querySelectorAll('.ui-toast').length,
  };
}
function slidesReduced() {
  const { ui, first, animations } = sliding({ reduced: true });
  ui.toast('c');
  ui.dismiss(first);
  return { moved: animations.length, pinned: first.style.position };
}
/* A toast pushed out to make room never has its display touched, and leaves the stack's flow at once. */
function pushedOut() {
  const { ui, doc, first, host } = sliding({ budget: '50px' });
  const make = ui.toast('c');
  const live = doc.querySelectorAll('.ui-toast:not(.is-leaving)').map((t) => t.textContent);
  const out = { live, leavingPinned: first.style.position, display: [first, make].map((t) => t.style.display || '') };
  return { ...out, host: host.style.display || '' };
}
/* A leaving toast in a bottom-anchored stack, whose host grows up as a toast comes and shrinks as one
   goes: where it stands on the page as it fades, then after another comes, then after another goes. */
function leavingStill({ reduced } = {}) {
  const { ui, doc, host, first, second } = sliding({ reduced });
  const flow = () => host.children.filter((k) => !k.classList.contains('is-leaving'));
  host.getBoundingClientRect = () => ({ top: -30 * flow().length, left: 0, width: 20, height: 30 * flow().length });
  doc.createElement('div').constructor.prototype.getBoundingClientRect = function box() {
    if (this.style.position === 'absolute') return { top: host.getBoundingClientRect().top + parseFloat(this.style.top), left: 4, width: 20, height: 20 };
    const at = flow().indexOf(this);
    return { top: -30 * (flow().length - at), left: 4, width: 20, height: 20 };
  };
  const third = ui.toast('c');
  const top = () => third.getBoundingClientRect().top;
  const was = top();
  ui.dismiss(third);
  const tops = [was, top()];
  ui.toast('d');
  tops.push(top());
  ui.dismiss(first);
  tops.push(top());
  return { tops, second: second.textContent };
}
/* The same message shown while it is still up: one toast, its time started again; a different message or an
   error beside it is its own. */
function same() {
  const doc = makeDocument();
  const timers = [];
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout(fn, ms) { timers.push(fn); }, requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const ui = ctx.UIFeedback;
  const live = () => Array.from(doc.getElementById('ui-toast-host').children).filter((c) => !c.classList.contains('is-leaving'));
  const first = ui.toast('Email saved.');
  const again = ui.toast('Email saved.');
  const out = { count: live().length, reused: again === first };
  timers.shift()(); // the first wait runs out, but the message was shown again since
  out.stillUp = live().length;
  timers.shift()();
  out.goneAtLast = live().length;
  ui.toast('Email saved.', { variant: 'error' });
  ui.toast('Email saved.');
  ui.toast('Moved');
  out.others = live().length;
  return out;
}

/* The same message shown again takes the new call's stay and time, and an error is said again to a screen reader. */
function sameAgain() {
  const doc = makeDocument();
  const timers = [];
  const frames = [];
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout(fn, ms) { timers.push([fn, ms]); }, requestAnimationFrame(fn) { frames.push(fn); }, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const ui = ctx.UIFeedback;
  const a = ui.toast('Saved');
  ui.toast('Saved', { stay: true, duration: 9000 });
  const out = { stay: a.classList.contains('ui-toast--stay'), wait: timers[timers.length - 1][1] };
  const e = ui.error('Nope');
  frames.length = 0;
  ui.error('Nope');
  out.emptied = e.textContent;
  frames.forEach((fn) => fn());
  out.said = e.textContent;
  return out;
}
/* An error shown three times in one tick, while the second is still emptied for the screen reader. */
function sameThrice() {
  const doc = makeDocument();
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout() {}, requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const ui = ctx.UIFeedback;
  const toasts = [ui.error('Nope'), ui.error('Nope'), ui.error('Nope')];
  return { count: doc.querySelectorAll('.ui-toast:not(.is-leaving)').length, same: toasts[0] === toasts[2] };
}
/* The same refusal asked twice a second apart differs only in its count, and is one toast. */
function countdown() {
  const doc = makeDocument();
  const frames = [];
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout() {}, requestAnimationFrame(fn) { frames.push(fn); }, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const first = ctx.UIFeedback.error('Too many changes. Try again in 48 seconds.');
  ctx.UIFeedback.error('Too many changes. Try again in 47 seconds.');
  frames.forEach((fn) => fn());
  return { count: doc.querySelectorAll('.ui-toast:not(.is-leaving)').length, said: first.textContent.replace('Too many changes. ', '') };
}
function numbered() {
  const doc = makeDocument();
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout() {}, requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  ctx.UIFeedback.error('Couldn’t delete 1917.');
  ctx.UIFeedback.error('Couldn’t delete 2012.');
  return { count: doc.querySelectorAll('.ui-toast:not(.is-leaving)').length };
}
/* How long messages of these lengths stay, and whether a click takes one away: with words picked out, then without. */
function read() {
  const doc = makeDocument();
  const timers = [];
  let picked = 'words';
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout(fn, ms) { timers.push(ms); }, requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    matchMedia: () => ({ matches: false }), getSelection: () => picked,
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const stays = [20, 200, 900].map((n) => { ctx.UIFeedback.toast('x'.repeat(n), { duration: 8000 }); return timers[timers.length - 1]; });
  const node = ctx.UIFeedback.toast('Saved');
  const gone = () => { (node.listeners.click || []).forEach((fn) => fn({})); return node.classList.contains('is-leaving'); };
  const kept = gone();
  picked = '';
  return { stays, kept, gone: gone() };
}
/* A sheet Back closes, opened under a toast the page holds hidden and shows again: where Back and
   the sheet's own button then leave the history, and whether the sheet closed. */
function sheetUnderToast() {
  const doc = makeDocument();
  const entries = [null];
  const popstate = [];
  let at = 0;
  let soon = [];
  const move = (by) => { at += by; popstate.forEach((fn) => fn({ stopImmediatePropagation() {} })); };
  const history = {
    get state() { return entries[at]; },
    pushState(state) { entries.splice(++at, entries.length, state); },
    replaceState(state) { entries[at] = state; },
    go(by) { soon.push(() => move(by)); },
  };
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, setTimeout(fn, ms) { if (!ms) soon.push(fn); }, requestAnimationFrame() {}, Array, Math, Date, performance, WeakMap, parseFloat, Promise,
    history, location: { href: '/film', pathname: '/film', search: '', hash: '' },
    addEventListener: (type, fn) => { if (type === 'popstate') popstate.push(fn); },
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ transitionDuration: '0s', transitionDelay: '0s' }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  load(ctx);
  const ui = ctx.UIFeedback;
  const run = () => { while (soon.length) soon.shift()(); };
  const sheet = () => {
    const it = { closed: false };
    it.giveUp = ui.onBack(() => { it.closed = true; });
    ui.hold(true);
    ui.hold(false);
    return it;
  };
  ui.toast('Saved');
  const first = sheet();
  move(-1);
  run();
  const byBack = { closed: first.closed, at };
  const second = sheet();
  second.giveUp();
  run();
  return { byBack, byButton: { at } };
}

const scenarios = { sheetUnderToast, read, numbered, countdown, same, sameAgain, sameThrice, slides, slidesReduced, pushedOut, leavingStill, leavingStillReduced: () => leavingStill({ reduced: true }), waits, heldTimers, away, awayDismissed: () => away(true), confirmFullscreen, leaving, pressed, shortcutPassesOn, shortcuts, named, bar, held, stray, fullscreen, onPhone, kept, back, focusBack, stacked: () => Promise.all([stacked(1), stacked(0), stacked(null)]) };
Promise.resolve(scenarios[process.argv[2]]()).then((out) => console.log(JSON.stringify(out)));
