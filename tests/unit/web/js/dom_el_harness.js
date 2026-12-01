// Runs core/dom.js's MM.dom.el against the fake DOM and prints what each call built, as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const document = makeDocument();
const ctx = { document };
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
const el = ctx.MM.dom.el;

const shape = (n) => ({ text: n.textContent, kids: n.childNodes.length, attrs: n.attrs, cls: n.className || '' });
const b = el('b', '', 'kid');
process.stdout.write(JSON.stringify({
  zero: shape(el('span', 'n', 0)),
  falsy: [false, null, undefined, ''].map((c) => shape(el('span', '', c))),
  kids: shape(el('p', '', [false, 'a', null, 0, b, undefined, ''])),
  attrs: shape(el('a', '', null, { href: '/x', hidden: false, title: null, tabindex: 0, 'data-x': undefined })),
}));
