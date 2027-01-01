// Runs panel/disk_page.js in its holder against a made-up list of disks.
// Usage: node panel_disk_page_harness.js <scenario> <json>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { world, run } = require('./panel_shared_world.js');
const { Node } = require('./fake_dom.js');

Node.prototype.setSelectionRange = function (from, to) { this.selectionStart = from; this.selectionEnd = to; };

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const plain = (node) => (node ? node.textContent.replace(/\u00a0/g, ' ') : '');

/* *given*: the disk of the page, and the answer of each write by 'METHOD url'. */
async function page(given) {
  const w = world({
    scripts: ['panel/disks.js'],
    routes: (method, url) => {
      if (url === '/api/disks') {
        return { shared: true, disks: [given.disk].concat(given.beside || []), tiers: given.tiers || [], kept_first: !!given.kept_first };
      }
      if (url === '/api/dashboard/stats') return { mode: 'on', storage: { disks: given.readings || [] } };
      return (given.routes || {})[method + ' ' + url] || null;
    },
  });
  w.went = [];
  w.shared = [];
  w.ctx.MM.you = { shown: () => true, go: (place) => w.went.push(place), frame() {}, retitle() {} };
  w.ctx.MM.api.delete = (url) => { w.requests.push(['DELETE', url]); return Promise.resolve({ ok: true }); };
  w.ctx.MM.panel.diskAdd = { share: (id) => w.shared.push(id) };
  w.toSpace = 0;
  w.asked = [];
  w.ctx.MM.panel.diskActions = {
    stop() {}, gone() {},
    toSpace: () => { w.toSpace += 1; },
    question: (d) => ({
      title: 'Is ' + d.name + ' coming back?', text: 'It has been away.',
      actions: ['Coming back', 'Gone for good'].map((label) => ({ label, onPress: () => w.asked.push(label) })),
    }),
  };
  w.ctx.MM.parts.note = (o) => w.build(['div', { class: 'st-note' }, ['span', {}, o.title + ' ' + o.text]].concat(
    o.action.map((a) => ['button', {}, a.label])));
  // The page's clock stands at *given.now*, or is this machine's.
  w.at = (iso) => { w.ctx.Date = class extends Date { constructor(...a) { super(...(a.length ? a : [iso])); } }; };
  if (given.now) w.at(given.now);
  w.build(['div', { 'data-you-group': 'disk' }, ['div', { 'data-dk': 'disk' }]]);
  vm.runInContext(fs.readFileSync(path.join(JS, 'panel/disk_page.js'), 'utf8'), w.ctx);
  w.emit('mm:you-shown', { group: 'disk', path: 'storage/disk/' + given.disk.id });
  await w.advance();
  w.root = w.doc.querySelector('[data-dk="disk"]');
  w.button = (words) => w.root.querySelectorAll('button').find((b) => plain(b) === words);
  w.press = async (node) => { w.click(node); await w.advance(); };
  w.seen = () => ({
    text: plain(w.root), buttons: w.root.querySelectorAll('button').filter((b) => !b.hidden).map(plain),
    went: w.went, shared: w.shared, toSpace: w.toSpace, asked: w.asked,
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

  // The keyboard is on *press* when a newer reading has the page drawn again.
  async focused({ press, ...given }) {
    const w = await page(given);
    w.button(press).focus();
    given.disk.away.since = '2026-12-28T20:46:00+00:00';
    w.ctx.MM.panel.disks.again();
    await w.advance();
    return w.doc.activeElement === w.button(press);
  },

  // A newer reading says nothing new of this disk and another way for the titles.
  async retiered({ then, ...given }) {
    const w = await page(given);
    given.tiers = then;
    w.ctx.MM.panel.disks.again();
    await w.advance();
    return w.seen();
  },

  // A newer reading with nothing new in it comes at *later*.
  async overnight({ later, ...given }) {
    const w = await page(given);
    const before = w.seen().text;
    w.at(later);
    w.ctx.MM.panel.disks.again();
    await w.advance();
    return [before, w.seen().text];
  },

  // A newer reading comes while the name is being typed.
  async typing({ name, at, ...given }) {
    const w = await page(given);
    const input = w.root.querySelector('input');
    input.focus();
    input.value = name;
    w.fire(input, 'input');
    input.setSelectionRange(at, at);
    given.disk.free -= 1;
    w.ctx.MM.panel.disks.again();
    await w.advance();
    const now = w.root.querySelector('input');
    return { value: now.getAttribute('value'), caret: [now.selectionStart, now.selectionEnd], same: now === input };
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
