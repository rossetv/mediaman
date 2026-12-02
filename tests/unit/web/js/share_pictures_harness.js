'use strict';
/* Runs share-pictures.js on a shared page's hero, its poster already loaded and its blurred copy
   still on its way, and prints what each is marked with before and after that copy loads. */
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const doc = makeDocument();
doc.body.appendChild(build(doc, ['section', { class: 'watch-banner share-hero' },
  ['span', { class: 'watch-banner__blank' }],
  ['img', { class: 'watch-banner__bg watch-banner__bg--art', id: 'art' }],
  ['img', { class: 'watch-banner__bg watch-banner__bg--fill', id: 'fill' }],
  ['img', { class: 'watch-banner__poster', id: 'poster' }]]));
const img = (id) => doc.getElementById(id);
img('art').complete = true;
img('art').naturalWidth = 1280;
img('poster').complete = true;
img('poster').naturalWidth = 500;
img('fill').complete = false;
img('fill').naturalWidth = 0;

const ctx = { document: doc, Array };
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(JS, 'share-pictures.js'), 'utf8'), ctx);

const marks = () => Object.fromEntries(['art', 'fill', 'poster'].map((id) => [id, img(id).getAttribute('data-shown')]));
const out = { atOnce: marks() };
(img('fill').listeners.load || []).forEach((fn) => fn({ target: img('fill') }));
out.loaded = marks();
process.stdout.write(JSON.stringify(out));
