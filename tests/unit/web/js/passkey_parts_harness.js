// Runs the real passkey-parts.js on the fake DOM and prints the outcomes as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, settle } = require('./fake_dom.js');

const FILE = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/passkey-parts.js');

async function main() {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['main', {},
    ['div', { id: 'boxes', class: 'pk-code' }, ...Array.from({ length: 6 }, () => ['i', {}]), ['input', { id: 'code' }]],
    ['div', { id: 'codes' }, ['ul', { class: 'pk-codes' }],
      ['button', { 'data-codes-copy': '' }, 'Copy'], ['button', { 'data-codes-save': '' }, 'Download']]]));
  const $ = (id) => doc.getElementById(id);
  const input = $('code');
  input.value = '';
  const clipboard = [];
  const files = [];
  const window = {
    MM: { dom: { copyText: (text) => { clipboard.push(text); return Promise.resolve(); } } },
    Blob: class { constructor(parts) { this.text = parts.join(''); } },
    URL: { createObjectURL: (blob) => { files.push(blob.text); return 'blob:x'; }, revokeObjectURL: () => {} },
  };
  const later = [];
  // The fake DOM's elements have nothing to click.
  const create = doc.createElement.bind(doc);
  doc.createElement = (tag) => Object.assign(create(tag), { click() {} });
  vm.runInContext(fs.readFileSync(FILE, 'utf8'), vm.createContext({
    window, document: doc, clearTimeout: () => {}, setTimeout: (fn) => { later.push(fn); },
  }));

  const full = [];
  const boxes = window.MM.codes.boxes($('boxes'), { onFull: (digits) => full.push(digits) });
  const fire = (type, e = {}) => input.listeners[type].forEach((fn) => fn(e));
  const type = (text) => { input.value = text; fire('input'); };
  const cells = () => $('boxes').querySelectorAll('i').map((c) => c.textContent + (c.classList.contains('at') ? '<' : ''));
  const state = () => ({
    value: input.value, classes: $('boxes').className, invalid: input.getAttribute('aria-invalid'),
    readOnly: !!input.readOnly, disabled: !!input.disabled,
  });
  const out = {};

  type('1a2');
  out.typed = cells();
  fire('paste', { preventDefault() {}, clipboardData: { getData: () => '123 456' } });
  type('123456');
  out.full = full.slice();
  boxes.busy(true);
  type('999999');
  out.whileChecked = { ...state(), sent: full.length };
  boxes.bad();
  out.refused = { ...state(), focused: doc.activeElement === input, cells: cells() };
  type('1');
  out.next = state();
  type('123456');
  out.again = full.length;
  boxes.off(true);
  out.off = state();
  boxes.off(false);
  out.on = state();

  const codes = ['AAAA-BBBB', 'CCCC-DDDD'];
  window.MM.codes.show($('codes'), ['OLD0-OLD0'], { username: 'amy' });
  window.MM.codes.show($('codes'), codes, { username: 'amy' });
  out.listed = $('codes').querySelectorAll('li').map((li) => li.textContent);
  const copy = $('codes').querySelector('[data-codes-copy]');
  const save = $('codes').querySelector('[data-codes-save]');
  copy.onclick();
  await settle();
  save.onclick();
  out.said = [copy.textContent, save.textContent];
  later.splice(0).forEach((fn) => fn());
  out.after = [copy.textContent, save.textContent];
  out.clipboard = clipboard;
  out.files = files;

  console.log(JSON.stringify(out));
}

main();
