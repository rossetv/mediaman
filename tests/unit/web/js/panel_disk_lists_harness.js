// Runs panel/disk_lists.js on the pane's markup, with the real watch/admin.js, against a made-up
// server. Usage: node panel_disk_lists_harness.js <scenario> <json>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { world, run, clone } = require('./panel_shared_world.js');
const { Node } = require('./fake_dom.js');

Node.prototype.click = function () { this.ownerDocument.clicked.push(this.getAttribute('href')); };

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const plain = (node) => (node ? node.textContent.replace(/\u00a0/g, ' ') : '');

/* *given*: the pane's markup, the place, and what the server answers: stats, line, evicted,
   heavy (by url part), question, routes by 'METHOD url' (an array is answered in turn). */
async function page(given) {
  const turns = {};
  const w = world({
    scripts: ['panel/controls.js', 'panel/disks.js'],
    routes: (method, url) => {
      const set = (given.routes || {})[method + ' ' + url];
      if (set !== undefined) {
        if (!Array.isArray(set)) return set;
        turns[url] = (turns[url] || 0) + 1;
        return set[Math.min(turns[url] - 1, set.length - 1)];
      }
      if (url === '/api/dashboard/stats') return given.stats;
      if (url.indexOf('/api/dashboard/reclaimable') === 0) return given.line;
      if (url === '/api/dashboard/evicted') return given.evicted;
      if (url.indexOf('/api/dashboard/heaviest') === 0) {
        const part = /part=(\w+)/.exec(url);
        return (given.heavy || {})[part ? part[1] : 'all'];
      }
      if (url.indexOf('/api/dashboard/delete-question') === 0) return given.question;
      if (url === '/api/downloads') return { items: given.downloads || [] };
      return null;
    },
  });
  const { ctx } = w;
  w.doc.clicked = [];
  w.menus = [];
  w.notes = [];
  w.undo = null;
  w.toasts = [];
  w.answers = [];
  Object.assign(ctx.MM.parts, {
    menu: (button, items, now, then) => { w.menus.push({ items, then }); },
    confirm: (o) => ctx.UIFeedback.confirm({ title: o.title, body: o.text, confirmLabel: o.ok, confirmVariant: o.danger ? 'danger' : 'primary' }),
    say: (text, o) => { if (o && o.error) w.errors.push(text); else { w.said.push(text); w.undo = (o && o.undo) || null; } },
    note: (o) => {
      const node = w.build(['div', { class: 'st-note' }, o.title]);
      const press = w.build(['button', {}, o.action.label]);
      press.addEventListener('click', () => o.action.onPress(press));
      node.appendChild(press);
      return node;
    },
  });
  ctx.MM.api.postForm = (url, body) => ctx.MM.api.post(url, body);
  ctx.MM.you = { shown: () => true, go() {} };
  ctx.MM.downloading = { label: { queued: 'Queued', searching: 'Searching', waiting_for_space: 'Waiting for room' } };
  ctx.UIFeedback = { confirm: (o) => { w.asked.push(o); return Promise.resolve(w.answers.length ? w.answers.shift() : true); } };
  const core = {
    el: (tag, cls, text) => ctx.MM.dom.el(tag, cls, text),
    toArray: (list) => Array.prototype.slice.call(list),
    byId: () => null,
    safePath: (url) => url,
    sayDeleted: (title) => w.toasts.push('Deleted ' + title),
    sayNotDeleted: (title, err) => w.toasts.push('Not deleted ' + title + ': ' + err.message),
    toast: (message) => w.toasts.push(message),
    toastQueuedAgainAsking: (name) => w.toasts.push('Queued ' + name),
  };
  ctx.MMWatch = { core, address: { name() {}, path: (to) => to } };
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/admin.js'), 'utf8'), ctx);
  given.markup.forEach((spec) => w.build(spec));
  vm.runInContext(fs.readFileSync(path.join(JS, 'panel/disk_lists.js'), 'utf8'), ctx);
  const name = { 'storage/reclaimable': 'reclaimable', 'storage/evicted': 'evicted', 'storage/films': 'movie',
    'storage/tv': 'tv', 'storage/other': 'other' }[given.place];
  w.section = w.doc.querySelector(`[data-dkl="${name}"]`);
  w.emit('mm:you-shown', { group: 'disk', path: given.place });
  await w.advance();
  w.q = (sel) => w.section.querySelector(sel);
  w.all = (sel) => w.section.querySelectorAll(sel);
  w.press = async (node) => { w.click(node); await w.advance(); };
  w.button = (words) => w.all('button').find((b) => plain(b) === words);
  w.rows = () => w.all('li').map(plain);
  w.posts = () => w.requests.filter((r) => r[0] === 'POST').map((r) => (r.length > 2 ? [r[1], r[2]] : [r[1]]));
  w.gets = (part) => w.sent('GET', part).map((r) => r[1]);
  return w;
}

const seen = (w) => ({
  head: plain(w.q('h3')), say: plain(w.q('p')), rows: w.rows(), text: plain(w.section),
  named: w.all('[data-changes]').map((n) => n.getAttribute('aria-label') || plain(n)),
});

const scenarios = {
  async drawn(given) {
    const w = await page(given);
    return { ...seen(w), gets: w.gets('/api/dashboard/') };
  },

  async cut(given) {
    const w = await page(given);
    await w.press(w.all('button').find((b) => plain(b) === 'Can go'));
    const cango = seen(w);
    await w.press(w.all('button').find((b) => plain(b) === 'Stays'));
    return { cango, stays: seen(w), asked: w.gets('heaviest') };
  },

  async keep(given) {
    const w = await page(given);
    await w.press(w.q('.dk-keep'));
    const { items, then } = w.menus[0];
    then(items[1].value);
    await w.advance();
    const said = w.said.slice();
    w.confirms = given.confirms !== false;
    if (w.undo) w.undo();
    await w.advance();
    return { items: items.map((i) => [i.value, !!i.changes]), said, posts: w.posts(), after: w.said.slice(), errors: w.errors };
  },

  // *identity*: how "Confirm it's you" ends where the server asks for it: 'yes', 'no', or 'refused' itself.
  async remove({ answers, identity, ...given }) {
    const w = await page(given);
    w.answers = answers || [];
    const { APIError } = w.ctx.MM.api;
    if (identity) {
      w.ctx.MM.reauth.run = (fn) => fn().catch((err) => {
        if (!err.data.reauth_required) throw err;
        if (identity === 'yes') return fn();
        throw identity === 'no' ? new APIError('reauth_cancelled', 'Cancelled', 0)
          : new APIError('too_many_requests', 'Too many tries.', 429);
      });
    }
    await w.press(w.q('.dk-del'));
    await w.advance(1000);
    return {
      asked: w.asked.map((a) => [a.title, a.body.replace(/\u00a0/g, ' '), a.confirmLabel, a.confirmVariant]),
      posts: w.posts(), rows: w.rows(), toasts: w.toasts, gets: w.gets('heaviest'),
      busy: w.all('.is-deleting').length,
    };
  },

  // The question is left unanswered: what the row says just before and at five seconds.
  async late(given) {
    const w = await page(given);
    await w.press(w.q('.dk-del'));
    await w.advance(4999);
    const early = w.rows();
    await w.advance(1);
    return { early, rows: w.rows(), asked: w.asked.length, posts: w.posts() };
  },

  // Three deletes end elsewhere, one straight after another.
  async ended(given) {
    const w = await page(given);
    const reads = () => w.gets('/api/dashboard/stats').length;
    const before = reads();
    for (let i = 0; i < 3; i++) {
      w.emit('mm:watch-admin', { phase: 'done', id: String(i) });
      await w.advance(10);
    }
    await w.advance(1000);
    return reads() - before;
  },

  // The list's and the figures' requests after each quiet wait.
  async polls(given) {
    const w = await page(given);
    const count = () => [w.gets('/api/dashboard/stats').length, w.gets('heaviest').length];
    const out = [count()];
    for (let i = 0; i < 2; i++) {
      await w.advance(15000);
      out.push(count());
    }
    return out;
  },

  // Deletes the first title from its button, which has the focus.
  async focus(given) {
    const w = await page(given);
    const button = w.q('.dk-del');
    button.focus();
    await w.press(button);
    await w.advance(1000);
    const at = w.doc.activeElement;
    return { key: at.getAttribute('data-f'), tag: at.tagName };
  },

  // One title asked for again, watched while it comes and for long after.
  async coming(given) {
    const w = await page(given);
    await w.press(w.q('.dk-go'));
    await w.advance(2000);
    const word = w.q('.dk-go') && plain(w.q('.dk-go'));
    const asked = () => w.gets('/api/watch/again').length;
    const over = async (ms) => { const before = asked(); await w.advance(ms); return asked() - before; };
    const soon = await over(30000);
    await w.advance(5 * 60 * 1000);
    const late = await over(30000);
    return { word, soon, late, rows: w.rows(), said: w.said };
  },

  async again(given) {
    const w = await page(given);
    const button = () => w.q('.dk-go');
    const words = [plain(button())];
    await w.press(button());
    words.push(plain(button()));
    await w.advance(2000);
    words.push(button() ? plain(button()) : null);
    await w.advance(1300);
    words.push(button() ? plain(button()) : null);
    const playable = button() ? [button().getAttribute('aria-disabled'), button().hasAttribute('data-changes')] : null;
    if (playable && playable[0] === 'false') await w.press(button());
    await w.advance(1400);
    return { words, playable, rows: w.rows(), posts: w.posts(), toasts: w.toasts, said: w.said, clicked: w.doc.clicked };
  },

  async retry(given) {
    const w = await page(given);
    const before = seen(w);
    const again = w.button('Try again');
    if (again) await w.press(again);
    await w.advance(3000);
    return { before: before.text, after: seen(w).text };
  },

  async hidden(given) {
    const w = await page(given);
    w.emit('mm:you-hidden', { group: 'disk' });
    const before = w.requests.length;
    await w.advance(60000);
    return { more: w.requests.length - before };
  },
};

run(scenarios);
