// Runs title/sheet.js with the real modal-a11y.js over the fake DOM: where the focus goes when a
// redraw takes away what a confirm was opened from, on the page and in the sheet.
// Usage: node title_sheet_harness.js; prints one outcome as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

async function run(inSheet) {
  const document = makeDocument();
  const context = {
    document, performance, Array, Object, Math, WeakMap, Map, Set,
    setTimeout: () => 0, clearTimeout: () => {}, requestAnimationFrame: () => 0,
    addEventListener() {}, removeEventListener() {}, innerWidth: 1440, innerHeight: 900,
    history: { state: null, pushState() {}, replaceState() {}, back() {} },
    matchMedia: () => ({ matches: false }), getComputedStyle: () => ({ visibility: 'visible' }),
    MMWatch: { core: { reduceMotion: () => true } },
  };
  context.window = context;
  vm.createContext(context);
  for (const file of ['core/dom.js', 'modal-a11y.js', 'title/sheet.js']) {
    vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), context, { filename: file });
  }
  const { MM, ModalA11y } = context;
  context.MMWatch = { core: { clearErrors() {} } };
  const heading = document.body.appendChild(MM.dom.el('h2', '', 'Harbour Lights', { id: 'ttl-title', tabindex: '-1' }));
  const opener = document.body.appendChild(MM.dom.el('button', '', 'Manage'));
  const page = document.body.appendChild(document.createElement('aside'));
  let there = true;
  const draw = (node) => { if (there) node.appendChild(MM.dom.el('button', '', 'Delete', { type: 'button', 'data-k': 'delete' })); };
  let button;
  let redraw;
  if (inSheet) {
    MM.title.sheet.show({ id: 'files', title: () => 'On disk', draw }, opener);
    button = document.querySelector('[data-k="delete"]');
    redraw = () => MM.title.sheet.render();
  } else {
    MM.title.sheet.redraw(page, draw);
    button = page.querySelector('[data-k="delete"]');
    redraw = () => MM.title.sheet.redraw(page, draw);
  }
  button.focus();
  const confirm = document.body.appendChild(MM.dom.el('div', '', MM.dom.el('button', '', 'Cancel'), { id: 'confirm' }));
  ModalA11y.register('confirm', () => {});
  ModalA11y.onOpened('confirm');
  confirm.querySelector('button').focus();
  there = false;
  redraw();
  confirm.remove();
  ModalA11y.onClosed('confirm');
  await settle();
  const to = document.activeElement;
  return to === heading ? 'the title' : to.isConnected ? to.textContent : 'nothing';
}

Promise.all([run(false), run(true)]).then(([page, sheet]) => process.stdout.write(JSON.stringify({ page, sheet })), (err) => {
  process.stderr.write(String(err.stack || err));
  process.exit(1);
});
