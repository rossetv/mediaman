// Runs Quality & Files' first view, its finished downloads, its folder block and its rules card over its real core.js
// against the small fake DOM and prints one scenario's outcome as JSON.
// Usage: node settings_files_lists_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const SCRIPTS = ['core/reauth.js', 'core/later.js', 'settings/views.js', 'settings/files/core.js', 'settings/files/effect.js',
  'settings/files/meter.js', 'settings/files/rules.js', 'settings/files/home.js', 'settings/files/folders.js',
  'settings/files/paths.js'];

/* The fake DOM builds no markup from text, and the views are drawn that way. */
const VOID = new Set(['input', 'br', 'img', 'hr']);
const plain = (text) => text.replace(/&(amp|lt|gt|quot|#39);/g, (_, e) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" }[e]));
function parse(doc, html, into) {
  const re = /<\/([\w-]+)>|<([\w-]+)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g;
  const open = [into];
  let m;
  while ((m = re.exec(html))) {
    const top = open[open.length - 1];
    if (m[1]) open.pop();
    else if (m[2]) {
      const el = doc.createElement(m[2]);
      (m[3].match(/[\w-]+(="[^"]*")?/g) || []).forEach((pair) => {
        const at = pair.indexOf('=');
        if (at < 0) el.setAttribute(pair, '');
        else el.setAttribute(pair.slice(0, at), plain(pair.slice(at + 2, -1)));
      });
      top.appendChild(el);
      if (!m[4] && !VOID.has(m[2])) open.push(el);
    } else top.appendChild(doc.createTextNode(plain(m[5])));
  }
}
Object.defineProperty(Node.prototype, 'innerHTML', {
  set(html) { this.textContent = ''; parse(this.ownerDocument, html, this); },
});
Node.prototype.insertAdjacentHTML = function (_where, html) {
  const box = this.ownerDocument.createElement('div');
  parse(this.ownerDocument, html, box);
  box.childNodes.slice().reverse().forEach((n) => this.insertBefore(n, this.firstChild));
};
['hidden', 'disabled'].forEach((name) => Object.defineProperty(Node.prototype, name, {
  get() { return this.hasAttribute(name); },
  set(on) { this.toggleAttribute(name, on); },
}));
Object.defineProperty(Node.prototype, 'value', {
  get() { return this.typed === undefined ? this.getAttribute('value') || '' : this.typed; },
  set(v) { this.typed = String(v); },
});
const scrolled = []; // the class of each element brought into sight
Node.prototype.scrollIntoView = function () { scrolled.push(this.getAttribute('class') || this.tagName); };

class APIError extends Error {
  constructor(error, message, status, _issues, data) {
    super(message);
    Object.assign(this, { error, status, data });
  }
}

/* The pane with Quality & Files on *view*. *answers* are the server's, by "METHOD url". */
async function page(view, data, answers, realHome) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { class: 'setg-pg', 'data-stx': '' },
    ['a', { class: 'stx-link', 'data-sec': 'files' }, ['span', { class: 'stx-link__sub' }]],
    ['div', { class: 'stx__body' }, ['section', { class: 'stx-sec', 'data-sec': 'files' }, ['div', { 'data-files': '' }]]]]));
  doc.body.appendChild(build(doc, ['div', { id: 'setg-files-bar' }, ['b', { class: 'sb-msg' }],
    ['span', { class: 'stx-save__note' }], ['button', { 'data-discard': '' }], ['button', { 'data-save': '' }]]));
  const calls = [];
  const toasts = [];
  const errors = [];
  const dialogs = [];
  const onWindow = {};
  const timers = []; // the waits that have a length, which a scenario ends itself
  const all = Object.assign({
    'GET /api/engine/quality-files': Object.assign({ profiles: [], libraries: [], roots: [], mappings: [], client: null }, data),
    'GET /api/engine/libraries': { libraries: [], plex_available: true },
  }, answers);
  const call = (method) => (url, raw) => {
    // What waits for its toast is written out as it was pressed.
    const body = typeof raw === 'string' ? JSON.parse(raw) : raw;
    if (body !== undefined || method !== 'GET') calls.push([method, url].concat(body === undefined ? [] : [body]));
    const answer = all[method + ' ' + url];
    const got = typeof answer === 'function' ? answer(body) : answer || {};
    return got instanceof Error ? Promise.reject(got) : Promise.resolve(JSON.parse(JSON.stringify(got)));
  };
  const ctx = {
    performance,
    document: doc, console,
    setTimeout: (f, ms) => { if (!ms) setImmediate(f); else return timers.push({ f, ms }); },
    clearTimeout: (id) => { if (id) timers[id - 1] = null; },
    matchMedia: (query) => ({ matches: query.includes('reduced-motion') }),
    requestAnimationFrame: (f) => f(),
    addEventListener: (type, fn) => { (onWindow[type] = onWindow[type] || []).push(fn); },
    MutationObserver: class {
      constructor(fn) { this.fn = fn; }
      observe(node) { node.observer = this.fn; }
      disconnect() {}
    },
    fetch: (url, how) => {
      calls.push([how.method, url].concat(how.body ? [JSON.parse(how.body)] : [], 'keepalive'));
      return Promise.resolve({ ok: true, json: () => Promise.resolve(all[how.method + ' ' + url] || { ok: true, left: [] }) });
    },
    UIFeedback: {
      toast: (message, how) => {
        const node = doc.createElement('div');
        toasts.push({ message, node, action: how && how.action });
        return node;
      },
      success: (message) => { toasts.push({ message }); },
      error: (message) => { errors.push(message); },
      dismiss: (node) => { node.classList.add('is-leaving'); if (node.observer) node.observer(); },
      confirm: () => Promise.resolve(true),
    },
    MM: {
      api: { get: call('GET'), post: call('POST'), delete: call('DELETE'), APIError, poll: (ask) => ask,
        messageOf: (e, words) => (e.data && e.data.message) || words },
      settings: { rows: { bytes: (n) => n / 1e9 + ' GB' } },
      you: {
        go: (to) => doc.listeners['mm:you-shown'].forEach((f) => f({ detail: { group: 'settings', view: to } })),
        retitle() {}, up() {}, shown: () => true,
      },
    },
    MMWatch: { core: { tint: () => '2' } },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  ['core/dom.js', ...SCRIPTS].forEach((file) => {
    vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx, { filename: file });
  });
  // The password dialog is stood in for: what asks for it is what is looked at.
  ctx.MM.reauth.openModal = (how) => dialogs.push(how);
  const F = ctx.MM.settings.files;
  F.qualityName = (name) => ({ 'WEBDL-2160p': '4K streaming', SDTV: 'SD TV recording' }[name] || name);
  if (!realHome) F.register('home', { title: () => '', draw() {} });
  ['library', 'rules'].forEach((name) => F.register(name, { title: () => name, draw: (v) => { seen.opened.push([v.path, v.state]); } }));
  F.init();

  const top = () => doc.querySelectorAll('[data-files]').pop();
  const buttons = () => top().querySelectorAll('button');
  const seen = {
    doc, F, MM: ctx.MM, ctx, calls, toasts, errors, dialogs, onWindow, opened: [], top,
    waits: () => timers.filter(Boolean).map((t) => t.ms),
    waited: async () => { const last = timers.filter(Boolean).pop(); timers.fill(null); last.f(); await settle(); },
    go: async (to) => { ctx.MM.you.go(to); await settle(); },
    button: (words) => buttons().find((b) => b.textContent === words),
    press: async (el) => { click(doc, el); await settle(); },
    text: (selector) => top().querySelectorAll(selector).map((n) => n.textContent),
    count: (selector) => top().querySelectorAll(selector).length,
    undo: async () => { toasts[toasts.length - 1].action.onClick(); await settle(); },
    toastGoes: async () => { ctx.UIFeedback.dismiss(toasts[toasts.length - 1].node); await settle(); },
    leavePage: async () => { onWindow.pagehide.forEach((f) => f()); await settle(); },
    nav: () => doc.querySelector('.stx-link__sub').textContent,
  };
  await seen.go(view);
  return seen;
}

/* The folder of library 1 as its page has it, its warning at the top; returns what gives the block. */
function folderView(p) {
  let block;
  p.F.register('library', { title: () => '', redraw: (v, why) => block.sync(why), draw: (v) => {
    block = p.F.folderBlock('1', false);
    v.body.appendChild(block.el);
  } });
  return () => block;
}

/* ── The scenarios ── */

const scenarios = {
  async firstView() {
    const p = await page('settings/files', {}, {}, true);
    return { groups: p.text('h3'), nav: p.nav() };
  },

  // The folder note of each library, drawn from a read the server really answered with.
  async served() {
    const read = JSON.parse(process.argv[3]);
    const p = await page('settings/files', {}, { 'GET /api/engine/quality-files': read });
    return Object.fromEntries(read.libraries.map((l) => [l.plex_library_id,
      p.F.folderBlock(l.plex_library_id, false).el.querySelector('[data-state]').textContent]));
  },

  /* What is said of a library whose folder takes no writing, or whose disk is away. */
  async folderShut() {
    const root = { id: 4, kind: 'movie', path: '/media/films', exists: true, unmarked: true, deletable: 'no', free_bytes: null, libraries: ['1'] };
    const p = await page('settings/files', { libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: 4 }], roots: [root] });
    const out = { shut: p.F.libs.trouble('1'), nav: p.nav() };
    Object.assign(p.F.data.roots[0], { unmarked: false, away: true });
    out.away = p.F.libs.trouble('1');
    p.F.nav();
    out.awayNav = p.nav();
    return out;
  },

  // A folder whose disk is away: said, checked again, and chosen again from its note.
  async folderAway() {
    let away = true;
    let answers = 0;
    const films = () => ({ ok: true, profiles: [], mappings: [], client: null, found: [],
      libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: 4, monitor_new: 'all' }],
      roots: [{ id: 4, kind: 'movie', path: '/media/films', exists: true, away, unmarked: false, deletable: 'yes',
        free_bytes: 9e10, total_bytes: 1e11, libraries: ['1'], titles: 0 }] });
    const p = await page('settings/files', {}, {
      'GET /api/engine/quality-files': films,
      // Refused, then stored with the folder still away, then stored and back.
      'POST /api/engine/quality-files': () => {
        answers += 1;
        if (answers === 1) return new APIError('cannot_use', 'no', 409, null, { message: 'Refused.' });
        away = answers === 2;
        return Object.assign(films(), { said: away
          ? ['The library folder /media/films isn’t connected, so choose it in Settings.'] : ['New titles go there.'] });
      },
    });
    const block = folderView(p);
    await p.go('settings/files/library-1');
    const state = () => p.top().querySelector('[data-state]').textContent;
    const row = () => p.press(p.top().querySelector('.yo-pick-row'));
    const choose = () => p.press(p.top().querySelector('[data-choose]'));
    const open = () => p.top().querySelector('.stxf-pick').getAttribute('aria-expanded');
    const posts = () => p.calls.filter((c) => c[0] === 'POST');
    const bar = () => p.doc.getElementById('setg-files-bar').classList.contains('on');
    const said = () => ({ errors: p.errors.splice(0), told: p.toasts.splice(0).map((t) => t.message) });
    const out = { said: state(), room: p.text('[data-space]')[0] };
    await p.press(p.top().querySelector('[data-again]'));
    out.checked = p.errors.splice(0);
    await p.press(p.top().querySelector('.stxf-pick'));
    const opened = open();
    await row();
    out.ticked = { opened, shut: open(), posts: posts().length, bar: bar() };
    await choose();
    out.refused = said();
    await choose();
    out.still = Object.assign(said(), { state: state() });
    // Something else changed and not saved.
    p.F.library('1').monitor_new = 'future';
    p.F.changed();
    await choose();
    out.sent = posts().pop();
    out.posts = posts().length;
    out.back = Object.assign(said(), { state: state() });
    out.kept = { monitor: p.F.library('1').monitor_new, dirty: p.F.isDirty(), bar: bar() };
    out.focused = p.doc.activeElement === block().el.querySelector('.stxf-pick');
    return out;
  },

  // No folder to name once more: one that is gone, and one picked and not saved.
  async folderNoChoice() {
    const root = (id, path, more) => Object.assign({ id, kind: 'movie', path, exists: true, away: true, unmarked: false,
      deletable: 'yes', free_bytes: 9e10, total_bytes: 1e11, libraries: [], titles: 0 }, more);
    const p = await page('settings/files', { found: [], libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: 4 }],
      roots: [root(4, '/media/gone', { exists: false }), root(5, '/media/films')] }, {});
    folderView(p);
    await p.go('settings/files/library-1');
    const seen = () => ({ state: p.top().querySelector('[data-state]').textContent, choose: p.count('[data-choose]') });
    const gone = seen();
    await p.press(p.top().querySelectorAll('.yo-pick-row')[1]);
    return { gone, picked: seen() };
  },

  // A folder that takes no writing: picked, then tried again with each thing that can be found.
  async folderUnwritable() {
    let unmarked = true;
    let away = false;
    let tries = 0;
    let saved = 4;
    const root = (id, path, more) => Object.assign({ id, kind: 'movie', path, exists: true, away: false, unmarked: false,
      deletable: 'yes', free_bytes: 9e10, total_bytes: 1e11, libraries: [], titles: 0 }, more);
    const read = () => ({ ok: true, profiles: [], mappings: [], client: null, found: [],
      roots: [root(4, '/media/films'), root(5, '/media/shut', { unmarked, away })],
      libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: saved }] });
    const refusal = (message) => new APIError('cannot_use', 'no', 409, null, { message });
    const p = await page('settings/files', {}, {
      'GET /api/engine/quality-files': read,
      // Still shut, then gone away, then writable.
      'POST /api/engine/roots/5/connected': () => {
        tries += 1;
        if (tries === 1) return refusal('It can’t be written to.');
        if (tries === 2) { unmarked = false; away = true; return refusal('It isn’t connected.'); }
        unmarked = away = false;
        return { ok: true };
      },
    });
    const view = folderView(p);
    await p.go('settings/files/library-1');
    const state = () => p.top().querySelector('[data-state]').textContent;
    const retry = () => p.press(p.top().querySelector('[data-retry]'));
    const said = () => ({ errors: p.errors.splice(0), told: p.toasts.splice(0).map((t) => t.message) });
    scrolled.length = 0;
    await p.press(p.top().querySelectorAll('.yo-pick-row')[1]);
    await settle();
    const about = p.top().querySelector('[data-state]');
    const box = about.parentNode.childNodes;
    const out = { asked: state(), inSight: scrolled.splice(0),
      underTheRow: box.indexOf(about) === box.indexOf(p.top().querySelector('.stxf-pick')) + 1 };
    saved = 5;
    await retry();
    out.still = Object.assign(said(), { state: state() });
    await retry();
    out.away = Object.assign(said(), { state: state(), choose: p.count('[data-choose]') });
    unmarked = true;
    away = false;
    await p.F.reload();
    view().sync();
    await retry();
    out.tried = Object.assign(said(), { state: state() });
    scrolled.length = 0;
    unmarked = true;
    p.F.data = Object.assign(read(), { said: [] });
    view().sync('saved');
    out.saved = { state: state(), inSight: scrolled.splice(0) };
    return out;
  },

  // A saved folder that took no writing when chosen, with files recorded in it: trying again writes
  // nothing. Choosing it again is refused while it is still shut, and taken once mended.
  async folderMended() {
    let unmarked = true;
    let saves = 0;
    const read = () => ({ ok: true, profiles: [], mappings: [], client: null, found: [], said: [],
      libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: 5 }],
      roots: [{ id: 5, kind: 'movie', path: '/media/shut', exists: true, away: false, unmarked, deletable: 'yes',
        free_bytes: 9e10, total_bytes: 1e11, libraries: ['1'], titles: 2 }] });
    const p = await page('settings/files', {}, {
      'GET /api/engine/quality-files': read,
      'POST /api/engine/roots/5/connected': () => new APIError('cannot_use', 'no', 409, null, { message: 'It can’t be written to.' }),
      'POST /api/engine/quality-files': () => {
        saves += 1;
        unmarked = saves === 1;
        return Object.assign(read(), { said: unmarked ? ['It still can’t be written to.'] : [] });
      },
    });
    folderView(p);
    await p.go('settings/files/library-1');
    const posts = () => p.calls.filter((c) => c[0] === 'POST');
    const choose = () => p.press(p.top().querySelector('[data-choose]'));
    await p.press(p.top().querySelector('[data-retry]'));
    const out = { tried: { urls: posts().map((c) => c[1]), errors: p.errors.splice(0) } };
    await choose();
    out.shut = p.errors.splice(0);
    await choose();
    return Object.assign(out, { sent: posts().pop()[2].libraries, told: p.toasts.map((t) => t.message),
      state: p.top().querySelector('[data-state]').textContent });
  },

  /* ── The rules card ── */

  // A size that is no size: what becomes of the limit there was.
  async sizeTyped() {
    const profile = { id: 7, name: 'Films rules', kind: 'movie', min_quality: 'HDTV-720p', cutoff_quality: 'Bluray-1080p',
      max_quality: 'Bluray-1080p', upgrades_allowed: true, upgrade_revisions: true, dolby_vision_allowed: true,
      preferred_language: null, prefer_original_language: false, refuse_without_preferred: false, refused_terms: [],
      min_mb_per_min: null, max_mb_per_min: 100, titles: [], for_titles: true };
    const quality = (name, tier, low, high) => ({ name, tier, mb_min: [low, high] });
    const p = await page('settings/files', { profiles: [profile], stock: [],
      qualities: { movie: [quality('HDTV-720p', 1, 14, 32), quality('Bluray-1080p', 2, 40, 125)], tv: [] } }, {});
    p.F.register('library', { title: () => '', draw: (v) => v.body.appendChild(p.F.rulesCard({ pid: () => 7 }).el) });
    await p.go('settings/files/library-1');
    const input = p.top().querySelector('[data-size="max_mb_per_min"]');
    const err = p.top().querySelector('[data-sizeerr]');
    const type = (...texts) => {
      input.focus();
      fire(p.doc, input, 'focus');
      texts.forEach((text) => {
        input.value = text;
        fire(p.doc, input, 'input');
      });
      input.blur();
      fire(p.doc, input, 'blur');
      return { limit: p.F.profile(7).max_mb_per_min, shown: input.value, said: err.hidden ? '' : err.textContent };
    };
    return { letters: type('a', 'ab', 'abc'), slipped: type('4', '4x'), nothing: type('0'), half: type('0', '0.', '0.5'),
      cleared: type('') };
  },

  /* ── Finished downloads ── */

  /* ── Finished downloads ── */
  async folderAdd() {
    const look = (where) => 'GET /api/engine/folder?path=' + encodeURIComponent(where);
    const p = await page('settings/files', { libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: null }],
      found: [] }, {
      [look('/media/nowhere')]: { ok: true, found: false },
      [look('/media/asleep')]: { ok: true, found: null },
      [look('/media/films')]: { ok: true, found: true },
    });
    p.F.register('library', { title: () => '', draw: (v) => v.body.appendChild(p.F.folderBlock('1', true).el) });
    await p.go('settings/files/library-1');
    const input = p.top().querySelector('input');
    const add = async (where) => {
      input.value = where;
      fire(p.doc, p.top().querySelector('form'), 'submit');
      await settle();
      const err = p.top().querySelector('.stxf-err');
      return { said: err.hidden ? '' : err.textContent, chosen: p.F.library('1').new_folder || null };
    };
    return { nowhere: await add('/media/nowhere'), asleep: await add('/media/asleep'), dots: await add('/media/../films'),
      there: await add('/media/films/') };
  },

  // A disk that is still away, checked again from the library's page and from the downloads'.
  async checkAgain() {
    const away = { id: 1, kind: 'movie', path: '/media/films', exists: false, total_bytes: null, free_bytes: null,
      deletable: null, libraries: ['1'], titles: 0 };
    const mapping = { id: 3, client_id: 1, client: 'NZBGet', remote_prefix: '/downloads/done', local_prefix: '/data/done', exists: false };
    const p = await page('settings/files', { libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: 1 }],
      roots: [away], found: [], mappings: [mapping], client: { id: 1, name: 'NZBGet' } }, {});
    p.F.register('library', { title: () => '', draw: (v) => v.body.appendChild(p.F.folderBlock('1', false).el) });
    await p.go('settings/files/library-1');
    await p.press(p.top().querySelector('[data-again]'));
    const folder = p.errors.slice();
    await p.go('settings/files/paths');
    await p.press(p.top().querySelector('[data-again]'));
    return { folder, mapping: p.errors.slice(folder.length) };
  },

  async pathsRemove() {
    const mapping = { id: 3, client_id: 1, client: 'NZBGet', remote_prefix: '/downloads/done', local_prefix: '/data/done', exists: true };
    let goodFor = 0;
    const p = await page('settings/files/paths', { mappings: [mapping], client: { id: 1, name: 'NZBGet' } }, {
      'GET /api/account/plex': () => ({ password_good_for: goodFor }),
      'POST /api/auth/reauth': () => { goodFor = 300; return { expires_in_seconds: goodFor }; },
      'DELETE /api/engine/path-mappings/3': { ok: true },
    });
    const bin = () => p.top().querySelector('[data-x]');
    await p.press(bin());
    p.dialogs[0].onCancel();
    await settle();
    const cancelled = { rows: p.count('.stxl-map'), toasts: p.toasts.length };
    await p.press(bin());
    await p.dialogs[1].onSubmit('secret');
    await settle();
    const gone = { rows: p.count('.stxl-map'), deletes: p.calls.filter((c) => c[0] === 'DELETE').length };
    await p.undo();
    const back = p.count('.stxl-map');
    await p.press(bin());
    await p.leavePage();
    await p.toastGoes();
    return { cancelled, gone, back, asked: p.dialogs.length,
      deletes: p.calls.filter((c) => c[0] === 'DELETE'), mappings: p.F.data.mappings.length };
  },

  // The password was given a moment ago, for a folder just added.
  async pathsRemoveUnlocked() {
    const mapping = { id: 3, client_id: 1, client: 'NZBGet', remote_prefix: '/downloads/done', local_prefix: '/data/done', exists: true };
    const p = await page('settings/files/paths', { mappings: [mapping], client: { id: 1, name: 'NZBGet' } },
      { 'GET /api/account/plex': { password_good_for: 300 } });
    await p.press(p.top().querySelector('[data-x]'));
    return { asked: p.dialogs.length, rows: p.count('.stxl-map') };
  },

  // The server stops taking the password before its time is up.
  async pathsRemoveRefused() {
    const mapping = (id) => ({ id, client_id: 1, client: 'NZBGet', remote_prefix: '/downloads/done', local_prefix: '/data/done' + id, exists: true });
    const p = await page('settings/files/paths', { mappings: [mapping(3), mapping(4)], client: { id: 1, name: 'NZBGet' } }, {
      'POST /api/auth/reauth': { expires_in_seconds: 300 },
      'GET /api/account/plex': { password_good_for: 0 },
    });
    await p.press(p.top().querySelector('[data-x]'));
    await p.dialogs[0].onSubmit('secret');
    await settle();
    await p.press(p.top().querySelector('[data-x]'));
    return { asked: p.dialogs.length, rows: p.count('.stxl-map'), toasts: p.toasts.length };
  },

  async pathsAdd() {
    let n = 0;
    const p = await page('settings/files/paths', { client: { id: 1, name: 'NZBGet' } }, {
      'POST /api/engine/path-mappings': (body) => (n++ ? { ok: true, mapping: Object.assign({ id: 5 }, body) }
        : new APIError('not_a_folder', 'mediaman can’t find that folder.', 400)),
    });
    const inputs = p.top().querySelectorAll('input');
    const form = p.top().querySelector('form');
    const add = async (there, here) => {
      inputs[0].value = there;
      inputs[1].value = here;
      fire(p.doc, form, 'submit');
      await settle();
      const err = p.top().querySelector('.stxl-err');
      return { said: err.hidden ? '' : err.textContent, posts: p.calls.length, rows: p.count('.stxl-map') };
    };
    const relative = await add('/downloads/done', 'data/done');
    const missing = await add('/downloads/done', '/nowhere');
    const found = await add(' /downloads/done ', '/data/done');
    return { relative, missing, found, sent: p.calls[1][2], left: inputs[1].value };
  },

  // Added, though the folder could not be made.
  async pathsNote() {
    const p = await page('settings/files/paths', { client: { id: 1, name: 'NZBGet' } }, {
      'POST /api/engine/path-mappings': (body) => ({ ok: true, mapping: Object.assign({ id: 5 }, body), note: 'Not made.' }),
    });
    const inputs = p.top().querySelectorAll('input');
    inputs[0].value = '/downloads/done';
    inputs[1].value = '/data/done';
    fire(p.doc, p.top().querySelector('form'), 'submit');
    await settle();
    return { told: p.toasts.map((t) => t.message), found: p.F.data.mappings[0].exists };
  },

  async pathsNoClient() {
    const p = await page('settings/files/paths', {}, {});
    return { forms: p.count('form'), to: p.top().querySelector('[data-you-go]').getAttribute('data-you-go') };
  },
};

const scenario = scenarios[process.argv[2]];
scenario().then((got) => process.stdout.write(JSON.stringify(got))).catch((e) => {
  process.stderr.write(String(e && e.stack || e));
  process.exit(1);
});
