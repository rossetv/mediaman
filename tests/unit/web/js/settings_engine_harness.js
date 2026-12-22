// Runs the Indexers and Engine sections' scripts against the small fake DOM and prints one
// scenario's outcome as JSON. Usage: node settings_engine_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

Object.defineProperty(Node.prototype, 'dataset', {
  get() {
    return new Proxy({}, {
      get: (_, k) => { const v = this.getAttribute('data-' + k); return v === null ? undefined : v; },
      set: (_, k, v) => { this.setAttribute('data-' + k, v); return true; },
    });
  },
});
Node.prototype.replaceChildren = function (...kids) { this.textContent = ''; kids.forEach((k) => this.appendChild(k)); };

async function page(answers) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { class: 'setg-pg' }]));
  const heard = [];
  doc.addEventListener = (type, fn) => { if (type === 'mm:you-shown') heard.push(fn); };
  const calls = [];
  const call = (method) => (url, body) => {
    calls.push([method, url].concat(body === undefined ? [] : [body]));
    const answer = answers[method + ' ' + url];
    return typeof answer === 'function' ? answer() : Promise.resolve(answer);
  };
  const ctx = {
    document: doc, console, Promise, setTimeout: (f, ms) => { if (!ms) f(); },
    matchMedia: () => ({ matches: true }),
    MM: {
      api: { get: call('GET'), post: call('POST'), put: call('PUT'), delete: call('DELETE'),
        messageOf: (e, words) => (e.data && e.data.message) || words },
      reauth: { run: (fn) => fn() },
      dom: { focusStillIn: () => false, icon: (name) => build(doc, ['svg', { class: name }]) },
      settings: { rows: { enter() {}, reveal() {}, isOpen: () => false,
        leave: (row, o) => { row.remove(); if (o && o.done) o.done(); } } },
    },
    UIFeedback: { success() {} },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const stubs = ctx.MM.dom;
  vm.runInContext(fs.readFileSync(path.join(JS, 'core', 'dom.js'), 'utf8'), ctx);
  Object.assign(ctx.MM.dom, stubs);
  const rowStubs = ctx.MM.settings.rows;
  vm.runInContext(fs.readFileSync(path.join(JS, 'settings', 'rows.js'), 'utf8'), ctx);
  Object.assign(ctx.MM.settings.rows, rowStubs);
  const within = (root, words) => root.querySelectorAll('button').find((b) => b.textContent === words || b.getAttribute('title') === words);
  return {
    doc, calls, MM: ctx.MM, ctx,
    load: (file) => vm.runInContext(fs.readFileSync(path.join(JS, 'settings', file), 'utf8'), ctx),
    shown: async (view) => { heard.forEach((f) => f({ detail: { group: 'settings', view } })); await settle(); },
    press: async (root, words) => { click(doc, within(root, words)); await settle(); },
  };
}

const scenarios = {
  async clearExpiry() {
    const indexer = { id: 4, name: 'Example', base_url: 'https://indexer.example', api_path: '/api',
      categories: [], priority: 25, enabled: true, expires_on: '2028-01-03', expires_in: 100 };
    const p = await page({ 'GET /api/engine/indexers': { indexers: [indexer] } });
    ['indexer-list', 'btn-add-indexer', 'indexer-add-fold'].forEach((id) => {
      p.doc.body.appendChild(build(p.doc, ['div', { id }]));
    });
    p.MM.settings.rows.openInView = () => {};
    p.ctx.Event = function (type) { this.type = type; };
    Node.prototype.dispatchEvent = function (e) { fire(p.doc, this, e.type); };
    p.load('engine_indexers.js');
    await p.shown('settings/indexers');
    click(p.doc, p.doc.querySelector('.eng-edit'));
    const date = p.doc.querySelectorAll('input').find((i) => i.type === 'date');
    await p.press(p.doc.querySelector('.eng-date'), 'Clear');
    return { value: date.value, dateFocused: p.doc.activeElement === date,
      heldInForm: p.doc.activeElement === p.doc.querySelector('.eng-date') };
  },

  async refusedStart() {
    const p = await page({ 'POST /api/engine/test-run': (() => {
      let n = 0;
      return () => (n++ ? Promise.reject({ status: 422, error: 'not_ready', data: { error: 'not_ready', message: 'No download client is on.' } })
        : Promise.resolve({ run: { run_id: 'a', running: false, steps: [{ name: 'Find a release', state: 'ok', text: '' }] } }));
    })() });
    p.doc.body.appendChild(build(p.doc, ['form', { id: 'engine-test-form' },
      ['input', { id: 'engine-test-title' }], ['div', { 'data-eng-seg': 'kind' }, ['button', { class: 'eng-seg-b', 'data-value': 'tv', 'aria-checked': 'true' }]],
      ['div', { 'data-eng-seg': 'days' }, ['button', { class: 'eng-seg-b', 'data-value': '7', 'aria-checked': 'true' }]],
      ['button', { id: 'btn-engine-prev' }], ['button', { id: 'btn-engine-next' }],
      ['button', { id: 'btn-engine-test' }, 'Run test'], ['div', { id: 'engine-test-why' }], ['ol', { id: 'engine-test-steps', hidden: '' }]]));
    p.load('engine_test.js');
    const input = p.doc.getElementById('engine-test-title');
    input.value = 'Example Show';
    const steps = p.doc.getElementById('engine-test-steps');
    await p.press(p.doc, 'Run test');
    const before = steps.children.length;
    await p.press(p.doc, 'Run test');
    return { before, after: steps.children.length, hidden: steps.hidden, said: p.doc.getElementById('engine-test-why').textContent };
  },
  async heldDownloads() {
    const p = await page({ 'GET /api/engine/health': { problems: [], held: [
      { title: 'Example Show', episodes: ['S06E01', 'S06E04', 'S06E05', 'S06E06', 'S06E07'], reason: 'no room' },
      { title: 'Another Show', episodes: ['S01E01', 'S01E02'], reason: 'no room' },
      { title: 'Example Film', episodes: [], reason: 'no folder' }] },
      // The shadow check beside it is not what is looked at: it never answers.
      'GET /api/engine/shadow?days=7&page=1&per_page=20': () => new Promise(() => {}) });
    p.doc.body.appendChild(build(p.doc, ['form', { id: 'engine-test-form' },
      ['div', { 'data-eng-seg': 'kind' }], ['div', { 'data-eng-seg': 'days' }],
      ['div', { id: 'engine-health' }], ['div', { id: 'engine-arrs' }], ['div', { id: 'engine-verdicts' }], ['div', { id: 'engine-shadow' }],
      ['button', { id: 'btn-engine-prev' }], ['button', { id: 'btn-engine-next' }], ['button', { id: 'btn-engine-test' }]]));
    p.load('engine_test.js');
    await p.shown('settings/engine');
    const box = p.doc.getElementById('engine-health');
    return { lines: box.querySelectorAll('.eng-check-txt').map((e) => e.textContent), link: box.querySelector('a').getAttribute('href') };
  },
};

scenarios[process.argv[2]]().then((out) => { process.stdout.write(JSON.stringify(out)); });
