// What the setup page's scripts need of a browser, over fake_dom.js: markup read into nodes, a
// stand-in for MM.api, timers a test runs itself. `load(files, answers)` runs core/dom.js and the
// named files of static/js in one window; a function among the files is run in its turn, with the
// window, to set up what the next file finds.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom');
const { parse } = require('./tv_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

Object.defineProperty(Node.prototype, 'innerHTML', {
  set(html) { this.textContent = ''; parse(this.ownerDocument, html, this); },
});
Object.defineProperty(Node.prototype, 'dataset', {
  get() {
    return new Proxy({}, {
      get: (_, k) => { const v = this.getAttribute('data-' + k); return v === null ? undefined : v; },
      set: (_, k, v) => { this.setAttribute('data-' + k, v); return true; },
    });
  },
});
for (const name of ['value', 'type', 'title']) {
  Object.defineProperty(Node.prototype, name, {
    get() { return this.attrs[name] || ''; },
    set(v) { this.attrs[name] = String(v); },
  });
}
for (const name of ['hidden', 'disabled']) {
  Object.defineProperty(Node.prototype, name, {
    get() { return name in this.attrs; },
    set(v) { if (v) this.attrs[name] = ''; else delete this.attrs[name]; },
  });
}
Node.prototype.replaceChildren = function (...kids) { this.textContent = ''; this.append(...kids); };
Object.defineProperty(Node.prototype, 'lastElementChild', { get() { return this.children[this.children.length - 1] || null; } });
// Nothing is laid out here, so these have nothing to do.
for (const name of ['select', 'scrollIntoView']) Node.prototype[name] = Node.prototype[name] || (() => {});

/* answers: {'GET /api/…': value | (body) => value}; a value with `fail` is thrown as an APIError. */
function load(files, answers = {}) {
  const doc = makeDocument();
  const calls = [];
  const timers = [];
  const listeners = {};
  const call = (method) => (url, body) => {
    calls.push(body === undefined ? [method, url] : [method, url, body]);
    let answer = answers[method + ' ' + url];
    if (typeof answer === 'function') answer = answer(body);
    if (answer && answer.fail) return Promise.reject(answer.fail);
    return Promise.resolve(answer);
  };
  const win = {
    document: doc, console, Promise, URL, encodeURIComponent, JSON,
    navigator: {}, innerHeight: 900, isSecureContext: false,
    setTimeout: (fn, ms) => { const t = { fn, ms }; timers.push(t); return t; },
    clearTimeout: (t) => { const i = timers.indexOf(t); if (i > -1) timers.splice(i, 1); },
    requestAnimationFrame: (fn) => fn(),
    matchMedia: (query) => ({ matches: win.media[query] || false, addEventListener() {} }),
    media: { '(pointer: fine)': true },
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    removeEventListener() {},
    emit: (type, e) => (listeners[type] || []).forEach((fn) => fn(e || {})),
    MM: {
      api: {
        get: call('GET'), post: call('POST'), put: call('PUT'), delete: call('DELETE'),
        poll: (fn) => fn,
        messageOf: (e, words) => (e && e.message) || words,
      },
      reauth: { running: () => true, run: (fn) => fn() },
    },
  };
  win.window = win;
  win.performance = win.performance || performance;
  vm.createContext(win);
  for (const file of ['core/dom.js', ...files]) {
    if (typeof file === 'function') { file(win); continue; }
    vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), win, { filename: file });
  }
  // Runs the timers now waiting, as if their time had come.
  const tick = async () => { timers.splice(0).forEach((t) => t.fn()); await settle(); };
  return { win, doc, MM: win.MM, calls, timers, tick, build, click, fire, settle };
}

module.exports = { load };
