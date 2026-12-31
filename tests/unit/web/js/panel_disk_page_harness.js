// Runs panel/disk_page.js in its holder against a made-up list of disks.
// Usage: node panel_disk_page_harness.js <scenario> <json>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { world, run } = require('./panel_shared_world.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const plain = (node) => (node ? node.textContent.replace(/\u00a0/g, ' ') : '');

/* *given*: the disk of the page, and the answer of each write by 'METHOD url'. */
async function page(given) {
  const w = world({
    scripts: ['panel/disks.js'],
    routes: (method, url) => {
      if (url === '/api/disks') return { shared: true, disks: [given.disk] };
      if (url === '/api/dashboard/stats') return { mode: 'on', storage: { disks: [] } };
      return (given.routes || {})[method + ' ' + url] || null;
    },
  });
  w.went = [];
  w.shared = [];
  w.ctx.MM.you = { shown: () => true, go: (place) => w.went.push(place), frame() {}, retitle() {} };
  w.ctx.MM.api.delete = (url) => { w.requests.push(['DELETE', url]); return Promise.resolve({ ok: true }); };
  w.ctx.MM.panel.diskAdd = { share: (id) => w.shared.push(id) };
  w.ctx.MM.panel.diskActions = { stop() {}, gone() {} };
  w.build(['div', { 'data-you-group': 'disk' }, ['div', { 'data-dk': 'disk' }]]);
  vm.runInContext(fs.readFileSync(path.join(JS, 'panel/disk_page.js'), 'utf8'), w.ctx);
  w.emit('mm:you-shown', { group: 'disk', path: 'storage/disk/' + given.disk.id });
  await w.advance();
  w.root = w.doc.querySelector('[data-dk="disk"]');
  w.button = (words) => w.root.querySelectorAll('button').find((b) => plain(b) === words);
  w.press = async (node) => { w.click(node); await w.advance(); };
  w.seen = () => ({
    text: plain(w.root), buttons: w.root.querySelectorAll('button').filter((b) => !b.hidden).map(plain),
    went: w.went, shared: w.shared,
    writes: w.requests.filter((r) => r[0] !== 'GET').map((r) => [r[0], r[1], r[2]]),
  });
  return w;
}

const scenarios = {
  async look(given) { return (await page(given)).seen(); },

  async act({ press, ...given }) {
    const w = await page(given);
    await w.press(w.button(press));
    return w.seen();
  },

  async rename({ name, ...given }) {
    const w = await page(given);
    const input = w.root.querySelector('input');
    const before = w.seen();
    input.value = name;
    w.fire(input, 'input');
    w.fire(w.root.querySelector('form'), 'submit');
    await w.advance();
    return { before, ...w.seen() };
  },
};

run(scenarios);
