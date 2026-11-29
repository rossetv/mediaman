// Runs the real play-on.js against the fake DOM and a server that lives in this file, pairs a TV
// with its code and prints what has the focus then, and what a key in the name field sends.
// Usage: node play_on_pair_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, click, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

async function paired() {
  const doc = makeDocument();
  const create = doc.createElement;
  doc.createElement = (tag) => {
    const el = create(tag);
    if (tag === 'input') el.select = () => { el.selected = true; };
    if (tag === 'dialog') {
      el.showModal = () => { el.open = true; };
      el.close = () => { el.open = false; };
    }
    return el;
  };
  const calls = [];
  const tv = { id: 7, name: 'TV', kind: 'page', on: true, play: null };
  async function call(method, url, body) {
    calls.push([method, url, body || null]);
    if (url === '/api/tvs') return { tvs: tv.paired ? [tv] : [] };
    if (url === '/api/tvs/pair') { tv.paired = true; return { tv }; }
    return { tv };
  }
  const win = {
    location: { host: 'mediaman.test', pathname: '/watch', search: '', hash: '' },
    innerWidth: 1000, innerHeight: 800,
    addEventListener() {}, removeEventListener() {},
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    MM: {
      api: {
        get: (u) => call('GET', u), post: (u, b) => call('POST', u, b), patch: (u, b) => call('PATCH', u, b),
        delete: (u) => call('DELETE', u), messageOf: (e, f) => f,
      },
    },
  };
  // Time does not pass: the sheet's own polls and waits never come.
  const ctx = vm.createContext({
    window: win, document: doc, URL, Promise, AbortController,
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  });
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/play-on.js'), 'utf8'), ctx);
  const btn = doc.body.appendChild(doc.createElement('button'));
  win.MM.playOn.open(btn, { what: () => ({ rating_key: '9001', position_s: 0 }) });
  await settle();
  const $ = (sel) => doc.querySelector('.play-on ' + sel);
  click(doc, $('[data-key="pair"]'));
  await settle();
  const code = $('[data-key="code"]');
  code.value = '482916';
  code.listeners.input.forEach((fn) => fn({ target: code }));
  await settle();
  return { doc, $, calls };
}

const scenarios = {
  async focus() {
    const { doc } = await paired();
    const at = doc.activeElement;
    return { focus: at.getAttribute && at.getAttribute('data-key'), selected: !!at.selected, value: at.value };
  },
  // A key that ends a word still being put together (Japanese, Chinese) is not a press of Go.
  async composing() {
    const { $, calls } = await paired();
    const name = $('[data-key="name"]');
    const before = calls.length;
    const e = { key: 'Enter', isComposing: true, target: name, preventDefault() { this.prevented = true; }, stopPropagation() {} };
    (name.listeners.keydown || []).forEach((fn) => fn(e));
    await settle();
    return { sent: calls.slice(before).filter((c) => c[0] !== 'GET'), prevented: !!e.prevented };
  },
  async enter() {
    const { $, calls } = await paired();
    const name = $('[data-key="name"]');
    name.value = 'Den';
    name.listeners.input.forEach((fn) => fn({ target: name }));
    const before = calls.length;
    const e = { key: 'Enter', target: name, preventDefault() { this.prevented = true; }, stopPropagation() {} };
    (name.listeners.keydown || []).forEach((fn) => fn(e));
    await settle();
    return { sent: calls.slice(before).filter((c) => c[0] !== 'GET'), prevented: !!e.prevented };
  },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
