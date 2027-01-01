// Runs panel/disk.js on its pane's markup against a made-up server.
// Usage: node panel_disk_harness.js <scenario> <json>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { world, run, clone } = require('./panel_shared_world.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const plain = (node) => (node ? node.textContent.replace(/\u00a0/g, ' ') : '');

/* *given*: the pane's markup as specs, the settings, the answers of the stats one after another,
   of would-go by the number asked, and *routes* by 'METHOD url'. */
async function page(given) {
  let reads = 0;
  let held = null;
  const w = world({
    stored: given.stored,
    scripts: ['panel/save.js', 'panel/controls.js', 'panel/disks.js'],
    routes: (method, url, body) => {
      if (url === '/api/dashboard/stats') {
        const now = given.stats[Math.min(reads++, given.stats.length - 1)];
        return given.late ? { hang: true, then: now } : now;
      }
      if (url === '/api/disks') return given.latePool ? { hang: true, then: given.pool } : given.pool || null;
      if (url === '/api/dashboard/would-go') {
        const v = body.values.keep_free_gb;
        if (given.slow !== undefined && given.slow === v) return { hang: true, then: given.would[v] };
        return given.would[v] || given.would.any;
      }
      if (url.indexOf('/api/dashboard/reclaimable') === 0) return given.line;
      if (url === '/api/setup/state') return { delete: given.permission || null, mode: given.downloads };
      return (given.routes || {})[method + ' ' + url] || null;
    },
  });
  const { ctx } = w;
  w.menus = [];
  w.undo = null;
  Object.assign(ctx.MM.parts, {
    menu: (button, items, now, then) => { w.menus.push({ items, then }); },
    more: () => ({ set() {} }),
    say: (text, o) => { if (o && o.error) w.errors.push(text); else { w.said.push(text); w.undo = (o && o.undo) || null; } },
    note: (o) => {
      const node = w.build(['div', { class: 'st-note' }, o.title + ' ' + (o.text || '')]);
      [].concat(o.action || []).forEach((action) => {
        const press = w.build(['button', {}, action.label]);
        press.addEventListener('click', () => action.onPress(press));
        node.appendChild(press);
      });
      return node;
    },
    // The question is kept, and answered by *w.confirms*.
    sheet: (o, then) => { w.sheet = { ...o, yes: () => then() }; },
  });
  w.went = [];
  w.copied = [];
  ctx.MM.you = { shown: () => true, go: (place) => w.went.push(place) };
  ctx.MM.dom.copyText = (text) => { w.copied.push(text); return Promise.resolve(); };
  ctx.MM.api.postForm = (url, body) => ctx.MM.api.post(url, body);
  ctx.matchMedia = () => ({ matches: true });
  Object.assign(w.kept, given.kept);
  given.markup.forEach((spec) => w.build(spec));
  vm.runInContext(fs.readFileSync(path.join(JS, 'panel/disk.js'), 'utf8'), ctx);
  w.emit('mm:you-shown', { group: 'disk', path: 'storage' });
  await w.advance();
  const q = (name) => w.doc.querySelector(`[data-dk="${name}"]`);
  w.q = q;
  w.type = async (v, ms = 400) => {
    q('field').value = String(v);
    w.fire(q('field'), 'input');
    await w.advance(ms);
  };
  w.submit = async () => { w.fire(q('keep'), 'submit'); await w.advance(1000); };
  w.press = async (node) => { w.click(node); await w.advance(); };
  w.button = (words) => w.doc.querySelectorAll('button').concat(w.doc.querySelectorAll('a'))
    .find((b) => plain(b) === words);
  w.shown = () => ({
    would: plain(q('would')), save: q('save').hidden ? null : plain(q('save')),
    note: plain(q('note')), lines: plain(q('lines')), disks: plain(q('disks')),
  });
  w.puts = () => w.sent('PUT', '/api/settings').map((r) => r[2]);
  w.held = held;
  return w;
}

const scenarios = {
  async typing(given) {
    const w = await page(given);
    await w.type(30, 100);
    await w.type(40, 399);
    const early = w.sent('POST', 'would-go').length;
    await w.advance(1);
    return { early, asks: w.sent('POST', 'would-go').map((r) => r[2]), ...w.shown() };
  },

  async over(given) {
    const w = await page(given);
    await w.type(5000);
    return w.shown();
  },

  // The answer for the first number comes after that for the second.
  async stale(given) {
    const w = await page({ ...given, slow: 30 });
    await w.type(30);
    const release = w.release;
    await w.type(40);
    release();
    await w.advance();
    return w.shown();
  },

  async save({ answered, ...given }) {
    const w = await page(given);
    w.answerYes = false;
    await w.type(40, answered ? 400 : 100);
    await w.submit();
    return { asked: w.asked, puts: w.puts(), said: w.said, field: String(w.q('field').value) };
  },

  /* The answer for the number typed grows old in one *way*, more goes by *then*, and Save is pressed. */
  async old({ way, then, ...given }) {
    const w = await page(given);
    const keep = async () => {
      await w.press(w.doc.querySelector('.dk-keep'));
      w.menus[0].then('30 days');
      await w.advance();
    };
    if (way === 'undo') await keep();
    await w.type(40);
    const first = w.shown().save;
    given.would.any = then;
    if (way === 'switch') {
      await w.press(w.doc.querySelectorAll('button.tog').find((b) => b.getAttribute('aria-label') === 'Only evict what can be downloaded again'));
      await w.advance(300);
    } else if (way === 'library') {
      w.ctx.MM.save.keys('test', ['plex_libraries']);
      w.ctx.MM.save.put({ plex_libraries: ['1'] });
      await w.advance(300);
    } else if (way === 'answers again') {
      w.emit('mm:you-shown', { group: 'disk', path: 'storage', again: true });
      await w.advance();
    } else if (way === 'keep') await keep();
    else if (way === 'undo') {
      w.undo();
      await w.advance();
    } else if (way === 'allow') await w.press(w.button('Allow 250 GB more today'));
    else if (way === 'read') await w.advance(15000);
    const between = w.shown();
    await w.advance(400);
    const label = w.shown().save;
    w.asked.length = 0;
    w.answerYes = false;
    await w.submit();
    return { first, between: [between.save, between.would], label, asked: w.asked.map((a) => a.title),
      saved: w.puts().some((p) => 'keep_free_gb' in p) };
  },

  // An amount typed and not saved, once the page is left and opened again.
  async left(given) {
    const w = await page(given);
    await w.type(40);
    w.emit('mm:you-hidden', { group: 'disk' });
    await w.advance(1000);
    w.emit('mm:you-shown', { group: 'disk', path: 'storage' });
    await w.advance(1000);
    return { field: String(w.q('field').value), ...w.shown(), puts: w.puts() };
  },

  async switch_on({ yes, ...given }) {
    const w = await page(given);
    w.answerYes = yes;
    const toggle = w.doc.querySelectorAll('button.tog')[0];
    await w.press(toggle);
    await w.advance(1000);
    return { asked: w.asked.length, puts: w.puts(), on: toggle.getAttribute('aria-checked'),
      keepRow: w.q('keep-row').hidden };
  },

  async look_again(given) {
    const w = await page(given);
    const before = w.shown();
    await w.press(w.button('Look again'));
    await w.advance(10000);
    return { before, after: w.shown(), waited: w.waited.length, events: w.events.length };
  },

  async act({ press, confirms = true, ...given }) {
    const w = await page(given);
    w.confirms = confirms;
    const before = w.shown();
    if (press) await w.press(w.button(press));
    return { before, posts: w.requests.filter((r) => r[0] === 'POST'), said: w.said, errors: w.errors };
  },

  // The notices and lines as they stand, their links, and where the notice's button leads.
  async wrong({ press, ...given }) {
    const w = await page(given);
    const before = w.shown();
    const links = w.q('lines').querySelectorAll('a').map((a) => [plain(a), a.getAttribute('href')]);
    const lines = w.q('lines').querySelectorAll('p').map(plain);
    const asks = w.sent('GET', '/api/dashboard/stats').length;
    if (press) await w.press(w.button(press));
    return { ...before, lines, links, went: w.went, again: w.sent('GET', '/api/dashboard/stats').length - asks };
  },

  // How many times the disks are read in each two seconds once the first quiet wait has passed.
  async poll(given) {
    const w = await page(given);
    const reads = () => w.sent('GET', '/api/dashboard/stats').length;
    await w.advance(15000);
    const steps = [];
    for (let i = 0; i < 3; i++) {
      const before = reads();
      await w.advance(2000);
      steps.push(reads() - before);
    }
    return steps;
  },

  async switches(given) {
    const w = await page(given);
    return {
      evict: w.doc.querySelectorAll('button.tog')[0].getAttribute('aria-checked'),
      hidden: ['keep-row', 'only-on', 'limit-row'].filter((name) => w.q(name).hidden),
    };
  },

  async permit(given) {
    const w = await page(given);
    const how = () => w.doc.querySelector('.dk-how');
    const folded = how().hidden;
    await w.press(w.button('Show how'));
    const open = !how().hidden;
    if (given.copy) await w.press(w.button('Copy'));
    return { folded, open, line: plain(how().querySelector('code')), copied: w.copied, how: plain(how().querySelector('p')) };
  },

  async keep(given) {
    const w = await page(given);
    await w.press(w.doc.querySelector('.dk-keep'));
    const { items, then } = w.menus[0];
    then(items[1].value);
    await w.advance();
    const said = w.said.slice();
    w.confirms = given.confirms !== false;
    if (w.undo) w.undo();
    await w.advance();
    return { after: w.said, items: items.map((i) => [i.value, !!i.changes]), said, errors: w.errors,
      posts: w.requests.filter((r) => r[0] === 'POST').map((r) => [r[1], r[2]]) };
  },

  // What a page with several disks says, with the cards, the notes and the lines.
  async pooled(given) {
    const w = await page(given);
    if (given.late || given.latePool) { w.release(); await w.advance(); }
    const cards = w.q('disks').children.map((c) => ({
      href: c.getAttribute('href'), cls: c.getAttribute('class'),
      name: plain(c.querySelector('b')), av: plain(c.querySelector('.dk-av')),
      line: plain(c.querySelector('.dk-was')),
      speed: plain(c.querySelectorAll('.dk-speed span')[0]), keeps: plain(c.querySelectorAll('.dk-speed span')[1]),
      bar: c.querySelector('.dk-bar') && c.querySelector('.dk-bar').getAttribute('aria-label'),
    }));
    return {
      cards, way: w.q('way').hidden ? null : plain(w.q('way')), fig:plain(w.q('fig')), say: plain(w.q('say')), sub: plain(w.q('sub-evict')),
      would: plain(w.q('would')), last: plain(w.q('last')), add: !w.q('add-disk').hidden, note: plain(w.q('note')),
      buttons: w.q('note').querySelectorAll('button').map(plain), lines: plain(w.q('lines')),
    };
  },

  // A finished page above Disk space is done with.
  async done(given) {
    const w = await page(given);
    const went = [];
    w.ctx.MM.you.go = (place, opts) => went.push([place, opts]);
    w.ctx.MM.panel.diskActions.toSpace();
    return went;
  },

  // A question answered by the keyboard goes: what has the focus then.
  async comingBack({ then, ...given }) {
    const w = await page(given);
    const press = w.button('Coming back');
    press.focus();
    given.pool = then;
    await w.press(press);
    await w.advance(1000);
    const at = w.doc.activeElement;
    return at !== w.doc.body && w.doc.body.contains(at) ? plain(at) : 'body';
  },

  // A press on the question or the note, and what the server was sent.
  async answer({ press, yes, ...given }) {
    const w = await page(given);
    await w.press(w.button(press));
    const sheet = !w.sheet ? null : { title: w.sheet.title, text: w.sheet.text.replace(/\u00a0/g, ' '), ok: w.sheet.ok, danger: !!w.sheet.danger };
    if (yes) await w.sheet.yes();
    await w.advance();
    return { sheet, errors: w.errors, posts: w.requests.filter((r) => r[0] === 'POST').map((r) => r.slice(1)) };
  },

  async changes(given) {
    const w = await page(given);
    await w.type(40);
    return w.doc.querySelectorAll('[data-changes]').map((n) => n.getAttribute('aria-label') || plain(n));
  },

  async drawn(given) {
    const w = await page(given);
    return {
      fig: plain(w.q('fig')), key: plain(w.q('key')), next: plain(w.q('row')), all: plain(w.q('all')),
      say: plain(w.q('say')), last: plain(w.q('last')), perm: plain(w.q('perm')), ...w.shown(),
    };
  },
};

run(scenarios);
