// What panel/downloads.js says of the disk a title waits for, with made-up stand-ins for the rest.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const el = (tag, cls, content) => ({ content: [].concat(content || []) });
const words = (node) => (typeof node === 'string' ? node : node ? node.content.map(words).join(' ') : '');
const disk = { available_bytes: 30, free_bytes: 130, total_bytes: 4000 };
let options;
const listeners = {};
const MM = {
  dom: { el, icon: () => null },
  you: { remember() {} },
  panel: { disks: { read() {}, list: () => [disk], kinds: () => ['movie'], size: (n) => n + ' GB', bar: () => el() } },
  downloads: { panel: { show: (box, given) => { options = given; }, keep() {}, put() {} } },
};
const document = {
  querySelector: () => ({ querySelector: () => null }),
  getElementById: () => ({ hasAttribute: () => true }),
  addEventListener: (name, fn) => { listeners[name] = fn; },
};
vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../../../../src/mediaman/web/static/js/panel/downloads.js'), 'utf8'),
  { window: { MM }, document });
listeners['mm:you-shown']({ detail: { group: 'downloads', path: 'downloads' } });
process.stdout.write(JSON.stringify(words(options.room({ kind: 'film' }))));
