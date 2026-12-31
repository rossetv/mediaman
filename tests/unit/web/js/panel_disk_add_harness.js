// Runs panel/disk_add.js in its holder against a made-up server.
// Usage: node panel_disk_add_harness.js <scenario> <json>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { world, run } = require('./panel_shared_world.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const plain = (node) => (node ? node.textContent.replace(/\u00a0/g, ' ') : '');

/* *given*: the candidates, the disks being set up, the answer of /setup and the refusal of a
   post. */
async function page(given) {
  const w = world({
    scripts: ['panel/disks.js'],
    routes: (method, url) => {
      if (url === '/api/disks/candidates') return given.candidates;
      if (method === 'GET' && url === '/api/disks') return { disks: [], adding: given.adding || [] };
      if (url === '/api/dashboard/stats') return { storage: { disks: [] } };
      if (method === 'GET' && url.endsWith('/setup')) return given.setup;
      if (method === 'POST' && url === '/api/disks') return given.refusal || { id: 9 };
      return null;
    },
  });
  const kept = { ...(given.session || {}) };
  w.ctx.sessionStorage = {
    getItem: (k) => (k in kept ? kept[k] : null),
    setItem: (k, v) => { kept[k] = String(v); },
    removeItem: (k) => { delete kept[k]; },
  };
  w.ctx.MM.api.delete = (url) => {
    w.requests.push(['DELETE', url]);
    return Promise.resolve({ ok: true });
  };
  w.went = [];
  w.ctx.MM.you = { shown: () => true, go: (place) => w.went.push(place) };
  w.toSpace = 0;
  w.ctx.MM.panel.diskActions = { toSpace: () => { w.toSpace += 1; } };
  w.ctx.MM.parts.note = (o) => w.build(['div', { class: 'st-note' }, ['span', { class: 'st-note__t' }, o.title + ' ' + o.text]]);
  w.build(['div', { 'data-you-group': 'disk' }, ['div', { 'data-dk': 'add' }]]);
  vm.runInContext(fs.readFileSync(path.join(JS, 'panel/disk_add.js'), 'utf8'), w.ctx);
  w.show = async (place) => {
    w.emit('mm:you-shown', { group: 'disk', path: place });
    await w.advance();
  };
  w.root = w.doc.querySelector('[data-dk="add"]');
  w.button = (words) => w.root.querySelectorAll('button').find((b) => plain(b) === words);
  w.press = async (node) => { w.click(node); await w.advance(); };
  w.seen = () => ({
    text: plain(w.root), buttons: w.root.querySelectorAll('button').map(plain),
    went: w.went, toSpace: w.toSpace, posts: w.requests.filter((r) => r[0] === 'POST').map((r) => [r[1], r[2]]),
  });
  return w;
}

/* The disk of the first row picked, and step 2 shown. */
async function picked(given) {
  const w = await page(given);
  await w.show('storage/add');
  await w.press(w.root.querySelectorAll('button')[0]);
  await w.show('storage/add/what');
  return w;
}

const scenarios = {
  async list(given) {
    const w = await page(given);
    await w.show('storage/add');
    return w.seen();
  },

  async add({ name, ...given }) {
    const w = await picked(given);
    const input = w.root.querySelector('input');
    input.value = name;
    w.fire(input, 'input');
    await w.press(w.button('Add this disk'));
    return w.seen();
  },

  async run(given) {
    const w = await picked(given);
    await w.press(w.button('Add this disk'));
    await w.advance(2000);
    return { asked: w.sent('GET', '/setup').length, ...w.seen() };
  },

  async fail({ plex, ...given }) {
    const w = await picked(given);
    await w.press(w.button('Add this disk'));
    const seen = w.seen();
    const input = w.root.querySelector('input');
    input.value = plex;
    w.fire(input, 'input');
    await w.press(w.button('Try again'));
    return { before: seen, ...w.seen() };
  },

  async refused(given) {
    const w = await picked(given);
    const before = w.seen();
    const reads = () => w.sent('GET', '/candidates').length;
    const read = reads();
    await w.press(w.button('Look again'));
    return { before, again: reads() - read, ...w.seen() };
  },

  // Done on the ready page.
  async done(given) {
    const w = await page(given);
    await w.show('storage/add/ready');
    await w.press(w.button('Done'));
    return w.seen();
  },

  // A page loaded again while a disk is being set up.
  async reload(given) {
    const w = await page(given);
    await w.show('storage/add/what');
    return w.seen();
  },

  // The disk being set up is not added after all, where the page offers that.
  async drop(given) {
    const w = await page(given);
    await w.show('storage/add/what');
    const seen = w.seen();
    const button = w.button('Don’t add it');
    if (button) await w.press(button);
    return { before: seen, said: w.said, deleted: w.sent('DELETE', '').map((r) => r[1]), ...w.seen() };
  },

  async share(given) {
    const w = await page(given);
    w.ctx.MM.panel.diskAdd.share(3);
    await w.show('storage/add/what');
    await w.press(w.button('Use it for everything'));
    return w.seen();
  },
};

run(scenarios);
