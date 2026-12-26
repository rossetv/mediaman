// Runs the real shared modal and re-authenticate scripts against a tiny
// fake DOM and prints the outcome of one scenario as JSON. Usage: node downloads_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = process.env.DL_JS_DIR || path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

class El {
  constructor(tag, doc) {
    this.tagName = tag.toUpperCase(); this.doc = doc; this.children = [];
    this.parentNode = null; this.attrs = {}; this.style = {}; this.listeners = {};
    this.className = ''; this._text = ''; this.id = ''; this.dataset = {};
  }
  get classList() {
    const el = this;
    const list = () => el.className.split(/\s+/).filter(Boolean);
    return {
      contains: (c) => list().includes(c),
      add: (c) => { if (!list().includes(c)) el.className = list().concat(c).join(' '); },
      remove: (c) => { el.className = list().filter((x) => x !== c).join(' '); },
      toggle: (c, force) => {
        const on = force === undefined ? !list().includes(c) : !!force;
        if (on) el.classList.add(c); else el.classList.remove(c);
        return on;
      },
    };
  }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === 'id') this.id = String(v); }
  toggleAttribute(k, on) { if (on) this.attrs[k] = ''; else delete this.attrs[k]; return on; }
  getAttribute(k) {
    if (k === 'id') return this.id || null;
    if (k.startsWith('data-') && !(k in this.attrs)) {
      const key = k.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase());
      return key in this.dataset ? this.dataset[key] : null;
    }
    return k in this.attrs ? this.attrs[k] : null;
  }
  hasAttribute(k) { return this.getAttribute(k) !== null; }
  set textContent(t) { this.children = []; this._text = String(t); }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(''); }
  set src(v) { this.attrs.src = v; }
  get src() { return this.attrs.src; }
  removeAttribute(k) { delete this.attrs[k]; }
  focus() { this.doc.activeElement = this; }
  get isConnected() { for (let a = this; a; a = a.parentNode) if (a === this.doc.root) return true; return false; }
  getClientRects() { return this.hidden ? [] : [{}]; }
  contains(n) { for (let a = n; a; a = a.parentNode) if (a === this) return true; return false; }
  cloneNode() {
    const copy = new El(this.tagName, this.doc);
    copy.attrs = { ...this.attrs }; copy.className = this.className; copy._text = this._text; copy.hidden = this.hidden;
    this.children.forEach((c) => copy.appendChild(c.cloneNode()));
    return copy;
  }
  replaceChildren() { this.children = []; }
  appendChild(c) { if (c.parentNode) c.parentNode.removeChild(c); c.parentNode = this; this.children.push(c); return c; }
  insertBefore(c, ref) {
    if (c.parentNode) c.parentNode.removeChild(c);
    c.parentNode = this;
    const i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(c); else this.children.splice(i, 0, c);
    return c;
  }
  removeChild(c) { this.children = this.children.filter((x) => x !== c); c.parentNode = null; return c; }
  after(c) { const p = this.parentNode; const i = p.children.indexOf(this); c.parentNode = p; p.children.splice(i + 1, 0, c); }
  get firstChild() { return this.children[0] || null; }
  get firstElementChild() { return this.children[0] || null; }
  addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }
  removeEventListener(t, fn) { this.listeners[t] = (this.listeners[t] || []).filter((f) => f !== fn); }
  // what the browser sends when a transition or animation on this element ends
  emit(t, extra) { (this.listeners[t] || []).slice().forEach((f) => f({ target: this, ...extra })); }
  closest(sel) { let e = this; while (e && e.matches) { if (e.matches(sel)) return e; e = e.parentNode; } return null; }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  matches(sel) {
    let m;
    if ((m = sel.match(/^\.([\w-]+)$/))) return this.classList.contains(m[1]);
    if ((m = sel.match(/^\[([\w-]+)(?:="([^"]*)")?\]$/))) {
      const v = this.getAttribute(m[1]);
      return v !== null && (m[2] === undefined || v === m[2]);
    }
    return this.tagName === sel.toUpperCase();
  }
  querySelectorAll(sel) { return this.all().filter((e) => e.matches(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

function build(pollGet) {
  const listeners = {};
  const doc = {
    hidden: false, documentElement: { clientWidth: 1280, classList: { add() {}, remove() {} } },
    createElement: (t) => new El(t, doc),
    createElementNS: (ns, t) => new El(t, doc),
    createTextNode: (t) => { const e = new El('#text', doc); e._text = t; return e; },
    addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); },
    removeEventListener: (t, fn) => { listeners[t] = (listeners[t] || []).filter((f) => f !== fn); },
    getElementById: (id) => root.all().find((e) => e.id === id) || null,
  };
  const root = new El('div', doc);
  Object.assign(doc, { root, body: root, querySelector: (sel) => root.querySelector(sel), querySelectorAll: (sel) => root.querySelectorAll(sel) });
  const ctx = {
    document: doc, console, JSON, Array, Object, String, Math, Promise, AbortController,
    setTimeout: (fn) => { fn.tid = ++ctx.timerSeq; ctx.timers.push(fn); return fn.tid; },
    clearTimeout: (id) => { ctx.timers = ctx.timers.filter((f) => f.tid !== id); }, timerSeq: 0, CustomEvent: class {},
    timers: [], MM: {}, MM_API: pollGet, reduce: false,
    matchMedia: () => ({ matches: ctx.reduce }),
  };
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance; ctx.MM.api = { get: pollGet };
  vm.createContext(ctx);
  const load = (f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx);
  return { ctx, doc, root, load, listeners, fire: (t, e) => (listeners[t] || []).forEach((f) => f({ preventDefault() {}, ...e })) };
}

const scenarios = {};

// the shared modal: a backdrop plays its exit before it hides
function modalRig(opts) {
  const h = build(() => Promise.resolve({}));
  h.load('core/modal.js');
  const a11y = [];
  h.ctx.ModalA11y = { register() {}, onOpened: () => a11y.push('opened'), onClosed: () => a11y.push('closed') };
  const backdrop = new El('div', h.doc); backdrop.className = 'modal-backdrop'; backdrop.id = 'm';
  const sheet = new El('div', h.doc); sheet.className = 'modal-sheet'; backdrop.appendChild(sheet);
  backdrop.hidden = true;
  const m = h.ctx.MM.modal.setupDetail(backdrop, { manageBodyOverflow: false, ...opts });
  const look = () => ({ hidden: !!backdrop.hidden, closing: backdrop.classList.contains('is-closing'), aria: backdrop.getAttribute('aria-hidden') });
  return { h, backdrop, sheet, m, look, a11y };
}

scenarios.modal = async function () {
  const r = modalRig();
  const initial = r.look();
  r.m.open();
  const opened = r.look();
  r.m.close();
  const closing = r.look();
  const a11yAtClose = r.a11y.slice();
  r.sheet.emit('animationend', { target: r.sheet });
  const sheetEnd = r.look();
  r.backdrop.emit('animationend');
  const closed = r.look();
  // the fallback timer ends the exit when no animationend arrives
  r.m.open(); r.m.close();
  r.h.ctx.timers.forEach((f) => f());
  const afterTimer = r.look();
  // a dialog that is not a .modal-backdrop hides at once
  const plain = new El('div', r.h.doc); plain.className = 'delete-modal-overlay';
  const pm = r.h.ctx.MM.modal.setupDetail(plain, { manageBodyOverflow: false, useModalA11y: false, activeClass: 'is-visible' });
  pm.open(); pm.close();
  return { initial, opened, closing, a11yAtClose, sheetEnd, closed, afterTimer, plainShown: plain.classList.contains('is-visible') };
};

// reopening while the exit plays cancels it: shown, no leftover timer, a late animationend is harmless
scenarios.modalReopen = async function () {
  const r = modalRig();
  r.m.open(); r.m.close();
  r.m.open();
  const reopened = { ...r.look(), timers: r.h.ctx.timers.length, listeners: (r.backdrop.listeners.animationend || []).length };
  r.backdrop.emit('animationend');
  const afterLateEnd = r.look();
  // a second close after the reopen still exits normally
  r.m.close();
  const closingAgain = r.look();
  r.backdrop.emit('animationend');
  return { reopened, afterLateEnd, closingAgain, closed: r.look() };
};

// under reduced motion the dialog hides at once, with no exit and no timer
scenarios.modalReduced = async function () {
  const r = modalRig();
  r.h.ctx.reduce = true;
  r.m.open();
  const opened = r.look().hidden;
  r.m.close();
  return { opened, ...r.look(), timers: r.h.ctx.timers.length };
};

// the Watch admin dialogs (.keep-dialog-overlay, shown by the `active` class) leave through the same exit
scenarios.modalKeepOverlay = async function () {
  const mk = () => {
    const h = build(() => Promise.resolve({}));
    h.load('core/modal.js');
    const root = new El('div', h.doc); root.className = 'keep-dialog-overlay wl-dialog';
    const m = h.ctx.MM.modal.setupDetail(root, { manageBodyOverflow: false, useModalA11y: false, activeClass: 'active' });
    const look = () => ({ active: root.classList.contains('active'), closing: root.classList.contains('is-closing') });
    return { h, root, m, look };
  };
  const r = mk();
  r.m.open();
  const opened = r.look();
  r.m.close();
  const closing = r.look();
  r.root.emit('animationend');
  const closed = r.look();
  r.m.open(); r.m.close();
  r.m.open();
  const reopened = { ...r.look(), timers: r.h.ctx.timers.length };
  const q = mk();
  q.h.ctx.reduce = true;
  q.m.open(); q.m.close();
  return { opened, closing, closed, reopened, reduced: { ...q.look(), timers: q.h.ctx.timers.length } };
};

// Escape closes a modal that has no ModalA11y every time it is opened, not just the first
scenarios.modalEscape = async function () {
  const h = build(() => Promise.resolve({}));
  h.load('core/modal.js');
  const backdrop = new El('div', h.doc); backdrop.className = 'modal-backdrop';
  backdrop.hidden = true;
  const m = h.ctx.MM.modal.setupDetail(backdrop, { manageBodyOverflow: false, useModalA11y: false });
  const esc = () => h.fire('keydown', { key: 'Escape' });
  const hidden = () => backdrop.getAttribute('aria-hidden');
  m.open(); m.close();
  h.ctx.reduce = true;
  m.open(); esc();
  const secondOpen = hidden();
  m.open(); esc();
  const thirdOpen = hidden();
  // a closed modal holds no listener, so reopening never stacks them
  m.open(); m.open();
  return { secondOpen, thirdOpen, listeners: (h.listeners.keydown || []).length };
};

// the re-authenticate dialog leaves through the shared fade, and Cancel still cancels
scenarios.reauth = async function () {
  const h = build(() => Promise.resolve({}));
  const body = new El('div', h.doc);
  h.doc.body = body;
  h.doc.querySelectorAll = (sel) => body.querySelectorAll(sel);
  const orig = h.doc.createElement;
  h.doc.createElement = (t) => { const e = orig(t); e.remove = () => { if (e.parentNode) e.parentNode.removeChild(e); }; e.focus = () => {}; return e; };
  h.doc.querySelectorAll = () => [];
  h.load('core/modal.js');
  h.load('core/dom.js');
  h.load('core/reauth.js');
  // the dialog stands once the server has said which proof is due
  h.ctx.MM.api.post = () => Promise.resolve({ method: 'password' });
  const flush = () => new Promise((r) => setImmediate(r));
  let cancelled = 0;
  h.ctx.MM.reauth.openModal({ onSubmit: () => Promise.resolve({ ok: true }), onCancel: () => { cancelled++; } });
  await flush();
  const backdrop = body.children[0];
  const cancel = backdrop.querySelectorAll('button')[0];
  const opened = { hidden: !!backdrop.hidden, closing: backdrop.classList.contains('is-closing') };
  cancel.emit('click');
  const closing = { attached: backdrop.parentNode === body, closing: backdrop.classList.contains('is-closing'), cancelled };
  backdrop.emit('animationend', { animationName: 'modal-backdrop-out' });
  h.ctx.timers.splice(0).forEach((f) => f());
  const gone = body.children.length;
  // Escape closes it too
  h.ctx.MM.reauth.openModal({ onSubmit: () => Promise.resolve({ ok: true }), onCancel: () => { cancelled++; } });
  await flush();
  h.fire('keydown', { key: 'Escape' });
  return { opened, closing, gone, cancelledAfterEsc: cancelled };
};

// run() with the reauth dialog: the guarded request answers 403 reauth_required the first time
function reauthRig() {
  const h = build(() => Promise.resolve({}));
  const body = new El('div', h.doc);
  h.doc.body = body;
  const orig = h.doc.createElement;
  h.doc.createElement = (t) => { const e = orig(t); e.remove = () => { if (e.parentNode) e.parentNode.removeChild(e); }; e.focus = () => {}; return e; };
  h.doc.querySelectorAll = (sel) => body.querySelectorAll(sel);
  const posts = [];
  h.ctx.MM.api = {
    APIError: class { constructor(code) { this.name = 'APIError'; this.code = code; } },
    post: (url) => (url === '/api/auth/touch/options'
      ? Promise.resolve({ method: 'password' })
      : new Promise((resolve) => posts.push(resolve))),
    messageOf: () => 'failed',
  };
  h.load('core/modal.js');
  h.load('core/dom.js');
  h.load('core/reauth.js');
  const calls = { n: 0 };
  const guarded = () => {
    calls.n++;
    if (calls.n > 1) return Promise.resolve('done');
    return Promise.reject({ name: 'APIError', status: 403, data: { reauth_required: true } });
  };
  const flush = () => new Promise((r) => setImmediate(r));
  const outcome = (p) => { const o = {}; p.then((v) => { o.value = v; }, (e) => { o.code = e.code; }); return o; };
  const submit = (backdrop) => {
    backdrop.querySelector('input').value = 'pw';
    backdrop.querySelector('input').emit('keydown', { key: 'Enter' });
  };
  return { h, body, posts, calls, guarded, flush, outcome, submit };
}

// closing the dialog while the password is being checked must not run the guarded request
scenarios.reauthCancelDuringCheck = async function () {
  const r = reauthRig();
  const out = r.outcome(r.h.ctx.MM.reauth.run(r.guarded));
  await r.flush();
  r.submit(r.body.children[0]);
  r.h.fire('keydown', { key: 'Escape' });
  r.posts[0]({});
  await r.flush();
  return { calls: r.calls.n, code: out.code ?? null, value: out.value ?? null };
};

// a second reauth closes the first dialog, which counts as its cancel
scenarios.reauthSecond = async function () {
  const r = reauthRig();
  const first = r.outcome(r.h.ctx.MM.reauth.run(r.guarded));
  await r.flush();
  const again = () => Promise.reject({ name: 'APIError', status: 403, data: { reauth_required: true } });
  const second = r.outcome(r.h.ctx.MM.reauth.run(again));
  await r.flush();
  return { first: first.code ?? null, second: second.code ?? null, dialogs: r.body.querySelectorAll('.reauth-backdrop').filter((b) => !b.classList.contains('is-closing')).length };
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
