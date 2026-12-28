// Runs Libraries' first view, its titles, its finished downloads, its folder block and its rules card over its real
// core.js
// against the small fake DOM and prints one scenario's outcome as JSON.
// Usage: node settings_files_lists_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const SCRIPTS = ['core/reauth.js','core/quality-words.js', 'settings/views.js', 'settings/files/core.js', 'settings/files/effect.js',
  'settings/files/meter.js', 'settings/files/rules.js', 'settings/files/home.js', 'settings/files/folders.js',
  'settings/files/paths.js', 'settings/files/titles.js', 'settings/disk_thresholds.js'];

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
Object.defineProperty(Node.prototype, 'dataset', {
  get() { return this.data || (this.data = {}); },
});
const scrolled = []; // the class of each element brought into sight
Node.prototype.scrollIntoView = function () { scrolled.push(this.getAttribute('class') || this.tagName); };

class APIError extends Error {
  constructor(error, message, status, _issues, data) {
    super(message);
    Object.assign(this, { error, status, data });
  }
}

/* The server is the test that runs this: each request goes to it as a line, its answer comes back as one. */
const waiting = [];
let lines = null;
function server(method, url, body) {
  if (!lines) {
    lines = require('readline').createInterface({ input: process.stdin, terminal: false });
    lines.on('line', (line) => waiting.shift()(JSON.parse(line)));
  }
  return new Promise((resolve, reject) => {
    waiting.push((got) => {
      if (got.status < 400) resolve(got.body);
      else reject(new APIError(got.body.error, got.body.message, got.status, null, got.body));
    });
    process.stdout.write('?' + JSON.stringify({ method, url, body }) + '\n');
  });
}

/* The pane with Libraries on *view*. *answers* are the server's, by "METHOD url"; *real*
   keeps the views as they are, and with *ask* the requests go to *ask* instead. *setup* says
   which libraries are looked after (by default all the answers name), their folders, the disks
   read and how often the save bar was told of an edit. */
async function page(view, data, answers, real, ask, setup = {}) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { class: 'setg-pg', 'data-stx': '' },
    ['a', { class: 'stx-link', 'data-sec': 'libraries' }, ['span', { class: 'stx-link__sub' }]],
    ['div', { class: 'stx__body' }, ['section', { class: 'stx-sec', 'data-sec': 'libraries' }, ['div', { 'data-files': '' }]]]]));
  doc.body.appendChild(build(doc, ['div', { id: 'setg-libraries-bar' }, ['b', { class: 'sb-msg' }],
    ['span', { class: 'stx-save__note' }], ['button', { 'data-discard': '' }], ['button', { 'data-save': '' }]]));
  const calls = [];
  const toasts = [];
  const errors = [];
  const dialogs = [];
  const onWindow = {};
  const timers = []; // the waits that have a length, which a scenario ends itself
  const all = Object.assign({
    'GET /api/engine/quality-files': Object.assign({ profiles: [], libraries: [], roots: [], mappings: [], client: null, own: [] }, data),
    'GET /api/engine/libraries': { libraries: [], plex_available: true },
  }, answers);
  const call = (method) => (url, body, how) => {
    // A delete takes no body: its options come second.
    if (method === 'DELETE') { how = body; body = undefined; }
    // The list of Plex's libraries is asked for with options, which is no write.
    if ((body !== undefined && url !== '/api/plex/libraries') || method !== 'GET') calls.push([method, url].concat(body === undefined ? [] : [body], how && how.keepalive ? 'keepalive' : []));
    if (ask) return ask(method, url, body);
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
      api: { get: call('GET'), post: call('POST'), delete: call('DELETE'), APIError, poll: (run) => run,
        messageOf: (e, words) => (e.data && e.data.message) || words },
      settings: { rows: { bytes: (n) => n / 1e9 + ' GB' } },
      you: {
        go: (to) => doc.listeners['mm:you-shown'].forEach((f) => f({ detail: { group: 'settings', view: to } })),
        retitle() {}, up: () => ctx.MM.you.go('settings/libraries'), shown: () => true,
      },
    },
    MMWatch: { core: { tint: () => '2' } },
  };
  ctx.window = ctx;
  ctx.AbortController = AbortController;
  vm.createContext(ctx);
  ['core/dom.js', ...SCRIPTS].forEach((file) => {
    vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx, { filename: file });
  });
  // The password dialog is stood in for: what asks for it is what is looked at.
  ctx.MM.reauth.openModal = (how) => dialogs.push(how);
  const F = ctx.MM.settings.files;
  F.qualityName = (name) => ({ 'WEBDL-2160p': '4K streaming', SDTV: 'SD TV recording' }[name] || name);
  if (!real) {
    F.register('home', { title: () => '', draw() {} });
    F.register('library', { title: () => 'library', draw() {} });
  }
  F.init();
  const named = [].concat((data || {}).libraries || [], ((answers || {})['GET /api/engine/libraries'] || {}).libraries || [])
    .map((l) => String(l.plex_library_id));
  if (setup.disks) ctx.MM.settings.disks = setup.disks;
  if (setup.savebar) ctx.MM.settings.savebar = setup.savebar;
  ctx.MM.settings.diskThresholds.init({
    selectedLibs: setup.looked || (ask ? ['1', '2'] : [...new Set(named)]),
    diskThresholds: setup.thresholds || {},
  });

  const top = () => doc.querySelectorAll('[data-files]').filter((n) => !n.closest('.stx__body').inert).pop();
  const buttons = () => top().querySelectorAll('button');
  const seen = {
    doc, F, MM: ctx.MM, ctx, calls, toasts, errors, dialogs, onWindow, top,
    waits: () => timers.filter(Boolean).map((t) => t.ms),
    waited: async () => { const last = timers.filter(Boolean).pop(); timers.fill(null); last.f(); await settle(); },
    go: async (to) => { ctx.MM.you.go(to); await settle(); },
    button: (words) => buttons().find((b) => b.textContent === words),
    press: async (el) => { click(doc, el); await settle(); },
    text: (selector) => top().querySelectorAll(selector).map((n) => n.textContent),
    count: (selector) => top().querySelectorAll(selector).length,
    undo: async () => { toasts[toasts.length - 1].action.onClick(); await settle(); },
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

/* Until nothing is asked of the real server any more, and what the last answer set off has run. */
function quiet() {
  return async () => {
    for (let calm = 0; calm < 3; calm = waiting.length ? 0 : calm + 1) {
      await settle();
      await new Promise((done) => setTimeout(done, 2));
    }
  };
}

/* ── The scenarios ── */

const scenarios = {
  async firstView() {
    const p = await page('settings/libraries', {}, {}, true);
    return { line: p.text('.sub'), groups: p.text('h3'), nav: p.nav(),
      connect: p.button('Connect Plex').getAttribute('data-you-go'), asSection: p.MM.settings.libraries === p.F };
  },

  // The folder note of each library, drawn from a read the server really answered with.
  async served() {
    const read = JSON.parse(process.argv[3]);
    const p = await page('settings/libraries', {}, { 'GET /api/engine/quality-files': read });
    return Object.fromEntries(read.libraries.map((l) => [l.plex_library_id,
      p.F.folderBlock(l.plex_library_id, false).el.querySelector('[data-state]').textContent]));
  },

  /* What is said of a library whose folder takes no writing, or whose disk is away. */
  async folderShut() {
    const root = { id: 4, kind: 'movie', path: '/media/films', exists: true, unmarked: true, deletable: 'no', free_bytes: null, libraries: ['1'] };
    const p = await page('settings/libraries', { libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: 4 }], roots: [root] });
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
    const p = await page('settings/libraries', {}, {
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
    await p.go('settings/libraries/library-1');
    const state = () => p.top().querySelector('[data-state]').textContent;
    const row = () => p.press(p.top().querySelector('.yo-pick-row'));
    const choose = () => p.press(p.top().querySelector('[data-choose]'));
    const open = () => p.top().querySelector('.stxf-pick').getAttribute('aria-expanded');
    const posts = () => p.calls.filter((c) => c[0] === 'POST');
    const bar = () => p.doc.getElementById('setg-libraries-bar').classList.contains('on');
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
  // Forgetting an unused folder: given up at the dialog, then confirmed and undone; then one that is gone.
  async folderForget() {
    const root = (id, path, more) => Object.assign({ id, kind: 'movie', path, exists: true, away: false, unmarked: false,
      deletable: 'yes', free_bytes: 9e10, total_bytes: 1e11, libraries: [], titles: 0 }, more);
    let roots = [root(4, '/media/films'), root(5, '/media/old'), root(6, '/media/gone', { exists: false })];
    const forgetting = (id) => () => {
      roots = roots.filter((r) => r.id !== id);
      return { ok: true };
    };
    const p = await page('settings/libraries', {}, {
      'GET /api/engine/quality-files': () => ({ profiles: [], mappings: [], client: null, own: [], found: [], roots,
        libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: 4 }] }),
      'DELETE /api/engine/roots/5': forgetting(5),
      'DELETE /api/engine/roots/6': forgetting(6),
    });
    folderView(p);
    await p.go('settings/libraries/library-1');
    // The dialog is held: the request is made only once it is confirmed.
    p.MM.reauth.run = (request, how) => new Promise((resolve, reject) => {
      p.dialogs.push({ what: how.what,
        confirm: () => request().then(resolve, reject),
        cancel: () => reject(new APIError('reauth_cancelled', 'Cancelled', 0, null, {})) });
    });
    const bin = (id) => p.top().querySelector('[data-forget="' + id + '"]');
    const seen = () => ({ sent: p.calls.splice(0), told: p.toasts.map((t) => [t.message, !!t.action]), errors: p.errors.slice(),
      listed: !!bin(5) });

    await p.press(bin(5));
    const pressed = Object.assign(seen(), { asked: p.dialogs.map((d) => d.what) });
    p.dialogs.pop().cancel();
    await settle();
    const givenUp = seen();
    await p.press(bin(5));
    p.dialogs.pop().confirm();
    await settle();
    const confirmed = seen();
    await p.undo();
    p.dialogs.pop().confirm();
    await settle();
    const undone = p.calls.splice(0);
    p.toasts.splice(0);
    await p.press(bin(6));
    p.dialogs.pop().confirm();
    await settle();
    return { pressed, givenUp, confirmed, undone, gone: seen() };
  },

  async folderNoChoice() {
    const root = (id, path, more) => Object.assign({ id, kind: 'movie', path, exists: true, away: true, unmarked: false,
      deletable: 'yes', free_bytes: 9e10, total_bytes: 1e11, libraries: [], titles: 0 }, more);
    const p = await page('settings/libraries', { found: [], libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: 4 }],
      roots: [root(4, '/media/gone', { exists: false }), root(5, '/media/films')] }, {});
    folderView(p);
    await p.go('settings/libraries/library-1');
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
    const p = await page('settings/libraries', {}, {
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
    await p.go('settings/libraries/library-1');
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
    const p = await page('settings/libraries', {}, {
      'GET /api/engine/quality-files': read,
      'POST /api/engine/roots/5/connected': () => new APIError('cannot_use', 'no', 409, null, { message: 'It can’t be written to.' }),
      'POST /api/engine/quality-files': () => {
        saves += 1;
        unmarked = saves === 1;
        return Object.assign(read(), { said: unmarked ? ['It still can’t be written to.'] : [] });
      },
    });
    folderView(p);
    await p.go('settings/libraries/library-1');
    const posts = () => p.calls.filter((c) => c[0] === 'POST');
    const choose = () => p.press(p.top().querySelector('[data-choose]'));
    await p.press(p.top().querySelector('[data-retry]'));
    const out = { tried: { urls: posts().map((c) => c[1]), errors: p.errors.splice(0) } };
    await choose();
    out.shut = p.toasts.splice(0).map((t) => [t.message, t.action.label]);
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
    const p = await page('settings/libraries', { profiles: [profile], stock: [],
      qualities: { movie: [quality('HDTV-720p', 1, 14, 32), quality('Bluray-1080p', 2, 40, 125)], tv: [] } }, {});
    p.F.register('library', { title: () => '', draw: (v) => v.body.appendChild(p.F.rulesCard({ pid: () => 7 }).el) });
    await p.go('settings/libraries/library-1');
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

  async folderAdd() {
    const look = (where) => 'GET /api/engine/folder?path=' + encodeURIComponent(where);
    const p = await page('settings/libraries', { libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: null }],
      found: [] }, {
      [look('/media/nowhere')]: { ok: true, found: false },
      [look('/media/asleep')]: { ok: true, found: null },
      [look('/media/films')]: { ok: true, found: true },
    });
    p.F.register('library', { title: () => '', draw: (v) => v.body.appendChild(p.F.folderBlock('1', true).el) });
    await p.go('settings/libraries/library-1');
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

  // A disk that is still away, checked again from the library's page.
  async checkAgain() {
    const away = { id: 1, kind: 'movie', path: '/media/films', exists: false, total_bytes: null, free_bytes: null,
      deletable: null, libraries: ['1'], titles: 0 };
    const p = await page('settings/libraries', { libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: 1 }],
      roots: [away], found: [] }, {});
    p.F.register('library', { title: () => '', draw: (v) => v.body.appendChild(p.F.folderBlock('1', false).el) });
    await p.go('settings/libraries/library-1');
    await p.press(p.top().querySelector('[data-again]'));
    return p.errors;
  },

  /* ── Finished downloads ── */

  // The row is on the first view only while the folder cannot be found, by either sign of it.
  async finishedRow() {
    const lost = { id: 3, client_id: 1, remote_prefix: '/downloads/done', local_prefix: '/data/done', exists: false };
    const of = async (mappings, problems) => {
      const p = await page('settings/libraries', { mappings }, { 'GET /api/engine/downloading': { nzbget: { id: 1 }, problems } }, true);
      return p.count('.stxf-mend');
    };
    return {
      fine: await of([Object.assign({}, lost, { exists: true })], []),
      entry: await of([lost], []),
      unseen: await of([], [{ code: 'folder_unseen', path: '/downloads/done' }]),
      other: await of([], [{ code: 'not_writable', path: '/media/tv' }]),
    };
  },

  // The one field: a saved entry whose folder is gone is replaced by what is typed.
  async finishedMend() {
    const lost = { id: 3, client_id: 1, remote_prefix: '/downloads/done', local_prefix: '/data/gone', exists: false };
    let read = () => ({ profiles: [], libraries: [], roots: [], own: [], mappings: [lost] });
    const p = await page('settings/libraries', {}, {
      'GET /api/engine/quality-files': () => read(),
      'GET /api/engine/downloading': { nzbget: { id: 1 }, problems: [] },
      'POST /api/engine/path-mappings': (body) => {
        read = () => ({ profiles: [], libraries: [], roots: [], own: [], mappings: [Object.assign({ id: 5, exists: false }, body)] });
        return { ok: true, mapping: {}, note: 'Not made.' };
      },
    });
    await p.go('settings/libraries/paths');
    const field = () => p.top().querySelector('input');
    const out = { label: p.text('.fld-lbl')[0], filled: field().value };
    const submit = async (words) => {
      field().value = words;
      fire(p.doc, p.top().querySelector('form'), 'submit');
      await settle();
    };
    await submit('data/done');
    out.relative = { posts: p.calls.length, said: p.text('.stxl-err')[0] };
    const run = p.MM.reauth.run;
    p.MM.reauth.run = () => Promise.reject(new APIError('reauth_cancelled', 'Cancelled', 0));
    await submit('/data/done');
    out.cancelled = { said: p.toasts.length + p.errors.length, shown: p.top().querySelector('.stxl-err').hidden };
    p.MM.reauth.run = run;
    p.calls.length = 0;
    await submit(' /data/done ');
    out.calls = p.calls;
    out.errors = p.errors;
    out.good = p.toasts.length;
    return out;
  },

  // What NZBGet finishes in and mediaman cannot see is asked for, with nothing saved before.
  async finishedUnseen() {
    const p = await page('settings/libraries/paths', {}, {
      'GET /api/engine/downloading': { nzbget: { id: 1 }, problems: [{ code: 'folder_unseen', path: '/nzb/done' }] },
    });
    return { fields: p.count('input'), label: p.text('.fld-lbl')[0] };
  },

  // A saved entry can be read, and nothing is asked of a person when all is found.
  async finishedSaved() {
    const p = await page('settings/libraries/paths', { mappings: [{ id: 3, client_id: 1, remote_prefix: '/downloads/done', local_prefix: '/data/done', exists: true }] }, {});
    return { fields: p.count('input'), words: p.top().textContent };
  },

  // The number of titles missing is asked for again with each new read, an Undo's among them.
  async countedAgain() {
    let asked = 0;
    const p = await page('settings/libraries', {}, { 'GET /api/engine/turned-down': () => { asked += 1; return { items: [] }; } }, true);
    const first = asked;
    await p.F.reload();
    await settle();
    return [first, asked];
  },

  /* ── Titles with their own quality ── */

  async titleRows() {
    const rules = { id: 9, name: 'Secret name', kind: 'movie', min_quality: 'SDTV', cutoff_quality: 'SDTV', max_quality: 'SDTV',
      upgrades_allowed: true, refused_terms: [], libraries: [], titles: [] };
    const of = async (n) => {
      const own = Array.from({ length: n }, (_, i) => ({ ref: 'tmdb-movie-' + i, kind: 'movie', name: 'Title ' + i, library: '1', profile_id: 9, poster: '' }));
      const p = await page('settings/libraries', { own, profiles: [rules], libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 9 }],
        qualities: { movie: [{ name: 'SDTV', tier: 1, mb_min: [6, 14] }], tv: [] }, stock: [] }, {}, true);
      const rows = () => p.count('.stxf-title');
      const before = rows();
      const all = p.top().querySelector('[data-all]');
      if (all) await p.press(all);
      return { before, more: !!all, after: rows(), choose: p.count('[data-you-go="settings/libraries/choose"]'), named: p.top().textContent.includes('Secret name') };
    };
    return { none: await of(0), many: await of(10) };
  },

  /* The whole page over a real server: every view is opened and left, then one thing is changed. */
  async stored() {
    const change = process.argv[3];
    const p = await page('settings/libraries', {}, {}, true, server);
    const idle = quiet();
    const go = async (view) => { await p.go(view); await idle(); };
    const press = async (el) => { await p.press(el); await idle(); };
    await idle();
    const at = async (view) => { await go('settings/libraries/' + view); await go('settings/libraries'); };
    const views = p.F.data.libraries.map((l) => 'library-' + l.plex_library_id)
      .concat(p.F.data.own.map((t) => 'title-' + t.ref.slice(5)), ['paths', 'choose']);
    for (const view of views) await at(view);
    // A title that follows its library, found by the search and then opened.
    await go('settings/libraries/choose');
    const input = p.top().querySelector('input');
    input.value = 'follows';
    fire(p.doc, input, 'input');
    await p.waited();
    await idle();
    await press(p.top().querySelector('[data-found-at]'));
    const chosen = p.top().querySelectorAll('[data-tog]').length;
    await go('settings/libraries');
    const bar = () => p.doc.getElementById('setg-libraries-bar').classList.contains('on');
    const out = { views: views.length, chosen, unsaved: bar() || p.F.isDirty() };
    if (change) {
      await go('settings/libraries/' + change);
      await press(p.top().querySelector('[data-tog="dolby_vision_allowed"]'));
      await press(p.doc.getElementById('setg-libraries-bar').querySelector('[data-save]'));
      await go('settings/libraries');
      out.left = p.F.isDirty();
    }
    out.errors = p.errors;
    return out;
  },

  /* A title that differs by its overrides alone, over a real server: looked at, then as asked. */
  async swapped() {
    const what = process.argv[3];
    const p = await page('settings/libraries', {}, {}, true, server);
    const idle = quiet();
    await idle();
    const rows = p.text('.stxf-title').length;
    await p.go('settings/libraries/title-movie-4');
    await idle();
    const dv = () => p.top().querySelector('[data-tog="dolby_vision_allowed"]');
    const out = { rows, on: dv().getAttribute('aria-checked') };
    if (what === 'on') {
      await p.press(dv());
      await p.press(p.doc.getElementById('setg-libraries-bar').querySelector('[data-save]'));
    } else if (what) {
      await p.press(p.top().querySelector('[data-same-as]'));
      await idle();
      if (what === 'undo') await p.undo();
    }
    await idle();
    out.errors = p.errors;
    return out;
  },

  /* The pane opened at a title's own address, as its page and a reload do; with "pick" the choice it stands at is pressed. */
  async byAddress() {
    const [at, pick] = process.argv[3].split(' ');
    const p = await page('settings/libraries/' + at, {}, {}, true, server);
    const idle = quiet();
    await idle();
    const on = () => (p.top().querySelector('[data-seg="pick"] [aria-checked="true"]') || {}).textContent;
    const out = { heading: p.top().querySelector('h2').textContent, on: on(), says: p.text('p.stxf-foot').filter(Boolean), dirty: p.F.isDirty() };
    if (pick) {
      await p.press(p.top().querySelector('[data-seg="pick"] [aria-checked="true"]'));
      out.pressed = p.F.isDirty();
      await p.press(p.doc.getElementById('setg-libraries-bar').querySelector('[data-save]'));
      await idle();
      Object.assign(out, { left: p.F.isDirty(), after: p.text('p.stxf-foot').filter(Boolean), errors: p.errors });
    }
    return out;
  },

  /* The same address while the server does not answer, then tried again. */
  async byAddressRetried() {
    let down = true;
    const p = await page('settings/libraries/title-movie-1', { profiles: [], qualities: { movie: [{ name: 'SDTV', tier: 1, mb_min: [6, 14] }], tv: [] }, stock: [] },
      { 'GET /api/engine/quality-files/titles/tmdb-movie-1': () => (down ? new APIError('gone', 'gone', 503)
        : { title: { ref: 'tmdb-movie-1', kind: 'movie', name: 'Comet', library: '1', profile_id: null } }) }, true);
    const lost = p.text('b')[0];
    down = false;
    await p.press(p.top().querySelector('[data-view-retry]'));
    await settle();
    return { lost, heading: p.top().querySelector('h2').textContent };
  },

  /* A save whose set is stored and then not given to the title, pressed again. */
  async retried() {
    const p = await page('settings/libraries', {}, {}, true, server);
    const idle = quiet();
    await idle();
    await p.go('settings/libraries/title-movie-2');
    await idle();
    const save = async () => { await p.press(p.doc.getElementById('setg-libraries-bar').querySelector('[data-save]')); await idle(); };
    await p.press(p.top().querySelector('[data-tog="dolby_vision_allowed"]'));
    await save();
    const unsaved = p.F.isDirty();
    await save();
    return { unsaved, left: p.F.isDirty() };
  },

  /* A title given a set since the page was read: "read" says whether reading again tells of it. */
  async newerSet() {
    const told = process.argv[3] === 'told';
    const rules = (id) => ({ id, name: 'R' + id, kind: 'movie', min_quality: 'SDTV', cutoff_quality: 'SDTV', max_quality: 'SDTV',
      upgrades_allowed: true, upgrade_revisions: true, dolby_vision_allowed: true, preferred_language: null, prefer_original_language: false,
      refuse_without_preferred: false, refused_terms: [], min_mb_per_min: null, max_mb_per_min: null, libraries: [], titles: [] });
    let reads = 0;
    const p = await page('settings/libraries', {}, { 'GET /api/engine/quality-files': () => ({ roots: [], stock: [], mappings: [], client: null,
      own: [{ ref: 'tmdb-movie-1', kind: 'movie', name: 'Comet', library: '1', profile_id: 9 }],
      libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7 }], qualities: { movie: [{ name: 'SDTV', tier: 1, mb_min: [6, 14] }], tv: [] },
      profiles: told && (reads += 1) > 1 ? [rules(7), Object.assign(rules(9), { dolby_vision_allowed: false })] : [rules(7)] }) }, true);
    await p.go('settings/libraries/title-movie-1');
    const dv = p.top().querySelector('[data-tog="dolby_vision_allowed"]');
    return { ladder: p.count('[data-tog="dolby_vision_allowed"]'), on: dv && dv.getAttribute('aria-checked'), unread: p.top().textContent.includes('couldn’t be read'),
      unsaved: p.F.isDirty(), sent: p.calls.filter((c) => c[0] === 'POST').length };
  },

  // Titles whose bounds are their library's, let through by another setting.
  async ownLines() {
    const rules = (id, more) => Object.assign({ id, name: 'R' + id, kind: 'movie', min_quality: 'SDTV', cutoff_quality: 'SDTV',
      max_quality: 'SDTV', upgrades_allowed: true, refused_terms: ['dubbed'], dolby_vision_allowed: true, min_mb_per_min: null,
      max_mb_per_min: 100, refuse_without_preferred: false, libraries: [], titles: [] }, more);
    const sets = [rules(7), rules(8, { refused_terms: [] }), rules(9, { dolby_vision_allowed: false }), rules(10, { max_mb_per_min: null })];
    const own = [8, 9, 10].map((id) => ({ ref: 'tmdb-movie-' + id, kind: 'movie', name: 'Title ' + id, library: '1', profile_id: id }));
    const p = await page('settings/libraries', { own, profiles: sets, libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7 }],
      qualities: { movie: [{ name: 'SDTV', tier: 1, mb_min: [6, 14] }], tv: [] }, stock: [] }, {}, true);
    return p.text('.stxf-title small').map((words) => words.slice(words.indexOf(',') + 1).trim());
  },

  // A saved folder that is not there, in the finished downloads view.
  async savedGone() {
    const p = await page('settings/libraries/paths', { mappings: [{ id: 1, client_id: 1, remote_prefix: '/nzb/done',
      local_prefix: '/media/gone', exists: false }] }, {}, true);
    return p.text('p.stxf-foot');
  },

  // A title picked from the search: the view that takes its place has the keyboard.
  async chosenHeading() {
    const rules = { id: 7, name: 'R7', kind: 'movie', min_quality: 'SDTV', cutoff_quality: 'SDTV', max_quality: 'SDTV',
      upgrades_allowed: true, upgrade_revisions: true, dolby_vision_allowed: true, preferred_language: null, prefer_original_language: false,
      refuse_without_preferred: false, refused_terms: [], min_mb_per_min: null, max_mb_per_min: null, libraries: [], titles: [] };
    const p = await page('settings/libraries/choose', { profiles: [rules], libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7 }],
      qualities: { movie: [{ name: 'SDTV', tier: 1, mb_min: [6, 14] }], tv: [] }, stock: [] },
    { 'GET /api/engine/quality-files/titles?q=comet': { titles: [{ ref: 'tmdb-movie-1', kind: 'movie', name: 'Comet', library: '1', profile_id: null }] } }, true);
    p.ctx.matchMedia = () => ({ matches: true });
    const input = p.top().querySelector('input');
    input.value = 'comet';
    fire(p.doc, input, 'input');
    await p.waited();
    await p.press(p.top().querySelector('[data-found-at]'));
    await p.go('settings/libraries/title-movie-1');
    const at = p.doc.activeElement;
    return at === p.top().querySelector('h2') && at.textContent;
  },

  async titleTakeBackGivenUp() {
    const rules = (id) => ({ id, name: 'R' + id, kind: 'movie', min_quality: 'SDTV', cutoff_quality: 'SDTV', max_quality: 'SDTV',
      upgrades_allowed: true, upgrade_revisions: true, dolby_vision_allowed: true, preferred_language: null, prefer_original_language: false,
      refuse_without_preferred: false, refused_terms: [], min_mb_per_min: null, max_mb_per_min: null, libraries: [], titles: [] });
    const p = await page('settings/libraries', { own: [{ ref: 'tmdb-movie-1', kind: 'movie', name: 'Comet', library: '1', profile_id: 9 }],
      profiles: [rules(7), Object.assign(rules(9), { titles: [{ kind: 'movie', id: 1 }] })], stock: [], roots: [],
      libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7 }], qualities: { movie: [{ name: 'SDTV', tier: 1, mb_min: [6, 14] }], tv: [] } },
    { 'GET /api/engine/libraries': { libraries: [{ plex_library_id: '1', title: 'Films' }], plex_available: true } });
    await p.go('settings/libraries/title-movie-1');
    const asked = [];
    p.MM.reauth.run = (request, how) => {
      asked.push(how.what);
      return Promise.reject(new APIError('reauth_cancelled', 'Cancelled', 0, null, {}));
    };
    p.calls.length = 0;
    await p.press(p.top().querySelector('[data-same-as]'));
    const button = p.top().querySelector('[data-same-as]');
    return { asked, said: p.toasts.length + p.errors.length, sent: p.calls.length,
      button: { there: !!button, held: !!(button && button.disabled) }, dirty: p.F.isDirty() };
  },

  // Back to what the library gets, and Undo of it.
  async titleTakenBack() {
    const rules = (id) => ({ id, name: 'R' + id, kind: 'movie', min_quality: 'SDTV', cutoff_quality: 'SDTV', max_quality: 'SDTV',
      upgrades_allowed: true, upgrade_revisions: true, dolby_vision_allowed: true, preferred_language: null, prefer_original_language: false,
      refuse_without_preferred: false, refused_terms: [], min_mb_per_min: null, max_mb_per_min: null, libraries: [], titles: [] });
    const p = await page('settings/libraries', { own: [{ ref: 'tmdb-movie-1', kind: 'movie', name: 'Comet', library: '1', profile_id: 9 }],
      profiles: [rules(7), Object.assign(rules(9), { titles: [{ kind: 'movie', id: 1 }] })], stock: [], roots: [],
      libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7 }], qualities: { movie: [{ name: 'SDTV', tier: 1, mb_min: [6, 14] }], tv: [] } },
    { 'POST /api/watch/manage/tmdb-movie-1/profile': { ok: true }, 'GET /api/engine/libraries': { libraries: [{ plex_library_id: '1', title: 'Films' }], plex_available: true } });
    await p.go('settings/libraries/title-movie-1');
    const press = p.top().querySelector('[data-same-as]');
    const words = press.textContent;
    await p.press(press);
    const told = p.toasts.map((t) => t.message);
    await p.undo();
    return { words, told, sent: p.calls.filter((c) => c[0] === 'POST').map((c) => c.slice(1)) };
  },
};

module.exports = { page, fire, settle };

if (require.main === module) {
  // After the requests of a scenario over the real server, its outcome is a line of its own kind.
  scenarios[process.argv[2]]().then((got) => {
    process.stdout.write((['stored', 'swapped', 'retried', 'byAddress'].includes(process.argv[2]) ? '=' : '') + JSON.stringify(got));
    if (lines) lines.close();
  }).catch((e) => {
    process.stderr.write(String(e && e.stack || e));
    process.exit(1);
  });
}
