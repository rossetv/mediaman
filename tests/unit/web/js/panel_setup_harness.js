// Drives panel/setup.js through setup/state.js and ui.js and the real MM.save, with the parts that
// have files of their own stood in for.
// Usage: node panel_setup_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const { load } = require('./setup_dom');
const { Node, settle, fire } = require('./fake_dom');

// As a browser does, and fake_dom does not: a node taken out of its place loses the keyboard, one
// that is only moved too.
const take = Node.prototype.remove;
Node.prototype.remove = function () {
  const doc = this.ownerDocument;
  if (this.parentNode && this.contains(doc.activeElement)) doc.activeElement = doc.body;
  take.call(this);
};

const { state: STATE } = JSON.parse(fs.readFileSync(path.join(__dirname, 'setup_fixtures.json'), 'utf8'));
const made = (more) => ({ ...STATE.ready_for_a_title, finished: true, delete: { state: 'ok', line: null }, email: null, address: null, hidden: [], ...more });
const WELL = { nzbget: { id: 1 }, indexers: [{ id: 1, name: 'Example Indexer' }], problems: [] };

async function open(over = {}, downloading = WELL, settings = {}, answers = {}) {
  const server = { state: made(over), downloading, fails: false, settings: { overview_hidden: [], base_url: '', ...settings } };
  const toasts = [], notes = [], went = [], bodies = {};
  const page = load([
    (win) => {
      win.location = { pathname: '/', search: '' };
      win.CustomEvent = class { constructor(type, init) { this.type = type; this.detail = init.detail; } };
      win.document.dispatchEvent = (e) => (win.document.listeners[e.type] || []).slice().forEach((fn) => fn(e));
      const root = win.document.createElement('div');
      root.setAttribute('id', 'you');
      root.innerHTML = '<div class="you-view" data-view="settings/setup"><div id="su-page"><div id="su"></div></div></div>' +
        '<div class="you-view" data-view="settings/setup/*"></div>';
      win.document.body.appendChild(root);
      win.MM.you = { go: (to) => went.push(to) };
      win.MM.parts = {
        say: (text, o) => toasts.push({ text, undo: o && o.undo }),
        note: (o) => { notes.push(o.title); const n = win.document.createElement('div'); return n; },
        confirm: () => Promise.resolve(true),
      };
    },
    'settings/downloading/words.js', 'setup/state.js', 'setup/ui.js',
    (win) => {
      for (const name of ['plex', 'tmdb', 'library', 'nzbget', 'indexer']) {
        win.MM.setup.part(name, { start: () => 'ask', stages: { ask: (body) => { bodies[name] = body; return { html: '' }; } } });
      }
    },
    'panel/save.js', 'panel/setup.js',
  ], {
    'GET /api/setup/state': () => (server.fails ? { fail: { status: 500 } } : { ...server.state }),
    'GET /api/engine/downloading': () => server.downloading,
    'GET /api/setup/import': { job: null, elsewhere: null },
    'GET /api/setup/libraries': { libraries: [], server: 'Attic Box' },
    'POST /api/settings/test/tmdb?auto=1': { ok: true },
    'GET /api/settings': () => ({ ...server.settings }),
    'PUT /api/settings': (body) => {
      Object.assign(server.settings, body);
      if (body.overview_hidden) server.state = { ...server.state, hidden: body.overview_hidden };
      if (body.base_url) server.state = { ...server.state, address: body.base_url };
      return { ok: true };
    },
    ...answers,
  });
  const { doc, click } = page;
  const q = (s) => doc.body.querySelector(s);
  const wait = async () => { for (let i = 0; i < 6; i++) await settle(); };
  const show = async (p) => { fire(doc, doc.body, 'mm:you-shown', { detail: { group: 'setup', path: p, view: p } }); await wait(); };
  await show('settings/setup');
  return {
    ...page, server, toasts, notes, went, bodies, q, show, wait,
    /* A run of the timers now waiting, as if their minute had passed. */
    later: async () => { await page.tick(); await wait(); },
    asked: (url) => page.calls.filter((c) => c[1] === url).length,
    minutes: () => page.timers.filter((t) => t.ms === 60000).length,
    /* The tab is looked at again. */
    looked: async () => { doc.listeners.visibilitychange.forEach((fn) => fn({})); await wait(); },
    keyboard: () => (doc.activeElement.getAttribute('aria-controls') || doc.activeElement.tagName).replace('fs-row-', ''),
    said: () => [q('.gl-lead h3') ? q('.gl-lead h3').textContent : '', q('.gl-lead button') ? q('.gl-lead button').textContent : ''],
    group: (name) => {
      const card = q('[data-card="' + name + '"]');
      return !card || card.hidden ? [] : card.querySelectorAll('button.fs-item__hd').map((b) => b.getAttribute('aria-controls').slice(7));
    },
    open: () => doc.body.querySelectorAll('.fs-item.is-open .fs-item__hd').map((b) => b.getAttribute('aria-controls').slice(7)),
    row: (name) => q('[aria-controls="fs-row-' + name + '"]'),
    press: async (node) => { click(doc, node); await wait(); },
    puts: () => page.calls.filter((c) => c[0] === 'PUT').map((c) => c[2]),
    extras: () => doc.body.querySelectorAll('[data-extras] a').map((a) => a.getAttribute('href')),
  };
}

// Every button and field under *root*, by name: those marked as changing something and the rest.
function controls(root) {
  const out = { changes: [], leads: [] };
  ['button', 'input', 'select', 'textarea'].forEach((tag) => root.querySelectorAll(tag).forEach((n) => {
    const data = ['data-newkey', 'data-forget', 'data-test-service'].filter((a) => n.getAttribute(a) !== null)[0];
    const name = data ? data + '=' + n.getAttribute(data)
      : n.getAttribute('name') || n.getAttribute('aria-label') || n.textContent;
    out[n.getAttribute('data-changes') === null ? 'leads' : 'changes'].push(name);
  }));
  out.changes.sort();
  out.leads.sort();
  return out;
}

const scenarios = {
  // With each of the rows that are this page's alone open in turn.
  async controls() {
    const t = await open({ delete: { state: 'some', line: 'MEDIAMAN_DELETE_ROOTS: /media/films' } });
    const out = {};
    for (const name of ['email', 'address', 'delete']) {
      await t.press(t.row(name));
      out[name] = controls(t.q('#fs-row-' + name));
    }
    return out;
  },
  async groups() {
    const bare = await open({ plex: { state: 'none' }, tmdb: false, progress: { missing: ['indexer', 'client'] } }, { nzbget: null, indexers: [], problems: [] });
    const off = await open({ mode: 'off', email: 'mediaman@example.com', address: 'https://mediaman.example.com' }, null);
    const done = await open({ email: 'mediaman@example.com', address: 'https://mediaman.example.com' }, WELL,
      { eviction_mode: 'on', disk_thresholds: { 1: { path: '/media/films' } } });
    return {
      bare: { left: bare.group('left'), more: bare.group('more'), notes: bare.notes, extras: bare.extras() },
      off: { left: off.group('left'), says: off.q('[data-card="left"]').textContent },
      done: { left: done.group('left'), more: done.group('more'), head: done.q('.gl-lead h3').textContent, extras: done.extras(), notes: done.notes },
      unfinished: (await open({ finished: false })).notes,
    };
  },
  async putOff() {
    const t = await open({ delete: { state: 'some', line: 'MEDIAMAN_DELETE_ROOTS: /media/films' } });
    await t.press(t.row('delete'));
    const line = t.q('#fs-row-delete code').textContent;
    const lead = t.q('#fs-row-delete').textContent;
    await t.press(t.q('#fs-row-delete [data-hide]'));
    await t.tick();
    await t.wait();
    const gone = t.group('more');
    const said = t.toasts.map((x) => x.text);
    await t.toasts[0].undo();
    await t.wait();
    return { line, lead, gone, said, back: t.group('more'), puts: t.puts() };
  },
  // How many rows stand as still to do in *given*, the state and downloading as served.
  async count() {
    const given = JSON.parse(process.argv[3]);
    const t = await open(given.state, given.downloading);
    return t.group('left').length + t.group('more').length;
  },
  // TMDB, NZBGet and the indexer are saved and fail.
  async failing() {
    const down = { ...WELL, problems: [
      { code: 'nzbget_down', level: 'stop', about: 'nzbget', text: 'x' },
      { code: 'indexer_key', level: 'stop', about: 'indexer', text: 'y', id: 1, name: 'Example Indexer' },
    ] };
    const library = { ...STATE.ready_for_a_title.library, unread: 0 };
    const t = await open({ library }, down, {}, { 'POST /api/settings/test/tmdb?auto=1': { ok: false, error: 'auth_failed', message: 'TMDB refused the key' } });
    return { state: t.server.state, left: t.group('left'), mend: t.group('mend'), more: t.group('more') };
  },
  async address() {
    const t = await open();
    await t.press(t.row('address'));
    const field = t.q('#fs-row-address [name="url"]');
    const submit = async () => { fire(t.doc, t.q('#fs-row-address form'), 'submit'); await t.wait(); await t.tick(); await t.wait(); };
    field.value = 'mediaman.example.com';
    await submit();
    const refused = { invalid: field.getAttribute('aria-invalid'), sent: t.puts().length };
    field.value = 'https://mediaman.example.com';
    await submit();
    return { refused, puts: t.puts(), more: t.group('more') };
  },
  async addressed() {
    const t = await open({ progress: { missing: ['client'] } }, { nzbget: null, indexers: [{ id: 1, name: 'Example Indexer' }], problems: [] });
    await t.show('settings/setup/email');
    const first = t.open();
    const link = t.q('#fs-row-email a').getAttribute('href');
    await t.show('settings/setup/indexer');
    await t.tick();
    await t.wait();
    await t.tick();
    return { first, link, went: t.went };
  },
  // A fault that ends while the page stays open, and one it is not looked at meanwhile.
  async stayedOpen() {
    const down = { ...WELL, problems: [{ code: 'nzbget_down', level: 'stop', about: 'nzbget', text: 'x' }] };
    const t = await open({}, down);
    const reads = () => t.asked('/api/setup/state');
    const failing = () => t.row('nzbget').querySelector('.fs-item__s').classList.contains('is-bad');
    const bad = { mend: t.group('mend'), said: failing(), armed: t.minutes() };
    t.doc.hidden = true;
    const before = reads();
    await t.later();
    const unseen = reads() - before;
    t.doc.hidden = false;
    await t.looked();
    t.server.downloading = WELL;
    const seen = reads();
    await t.later();
    return { bad, unseen, more: reads() - seen, then: failing(), armed: t.minutes() };
  },
  // TMDB's check gets no answer.
  async notAsked() {
    const t = await open({}, WELL, {}, { 'POST /api/settings/test/tmdb?auto=1': { fail: { status: 429 } } });
    const asks = () => t.asked('/api/settings/test/tmdb?auto=1');
    const first = asks();
    await t.later();
    return { first, again: asks() - first };
  },
  // The keyboard on a row that a new read moves up a group, and on one that it takes away.
  async keyboard() {
    const t = await open();
    t.row('email').focus();
    t.server.state = { ...t.server.state, plex: { state: 'none' } };
    await t.looked();
    const moved = { left: t.group('left'), at: t.keyboard() };
    t.row('plex').focus();
    t.server.state = { ...t.server.state, plex: made().plex };
    await t.looked();
    return { moved, gone: { shown: !!t.row('plex'), at: t.keyboard() } };
  },
  async unread() {
    const t = await open();
    const well = t.said();
    t.server.fails = true;
    await t.looked();
    const state = t.said();
    t.server.fails = false;
    await t.press(t.q('.gl-lead button'));
    const again = t.said();
    t.server.downloading = { fail: { status: 500 } };
    await t.looked();
    const downloading = t.said();
    const never = await open({}, WELL, {}, { 'GET /api/setup/state': { fail: { status: 500 } } });
    return { well, state, again, downloading, never: never.said() };
  },
};

scenarios[process.argv[2]]().then((out) => { process.stdout.write(JSON.stringify(out)); }, (e) => { console.error(e.stack); process.exit(1); });
