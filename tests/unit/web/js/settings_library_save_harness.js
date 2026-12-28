// Runs Libraries' one bar with the real general save bar, Libraries' core and the pane's leave
// guard against the small fake DOM and prints one scenario's outcome as JSON.
// Usage: node settings_library_save_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
Node.prototype.insertAdjacentHTML = () => {};
Node.prototype.scrollIntoView = () => {};

const RULES = { id: 7, name: 'Rules', kind: 'tv', max_quality: 'WEBDL-1080p', min_mb_per_min: null, max_mb_per_min: null,
  own_of: null, libraries: [], titles: [], for_titles: false };
const data = (max = 'WEBDL-1080p') => ({ ok: true, trial: false, profiles: [{ ...RULES, max_quality: max }],
  libraries: [], roots: [] });

const READ = 'GET /api/engine/quality-files';
const SAVE = 'POST /api/engine/quality-files';
const PUT = 'PUT /api/settings';

// A request that is answered when the scenario says.
function held() {
  let release;
  const promise = new Promise((r) => { release = r; });
  return { answer: () => promise, release };
}
const needsPassword = { status: 403, reauth_required: true };

// *confirm* answers the password dialog: resolves true where it is given, false where it is shut.
async function page(answers = {}, confirm = () => Promise.resolve(false)) {
  const doc = makeDocument();
  const section = (id, title, ...inside) => ['section', { class: 'stx-sec', 'data-sec': id, 'data-title': title }, ...inside];
  doc.body.appendChild(build(doc, ['div', { 'data-you-group': 'settings' },
    ['div', { class: 'setg-pg', 'data-stx': '' }, ['div', { class: 'stx__body' },
      section('libraries', 'Libraries', ['div', { 'data-files': '', 'data-own-bar': '' }],
        ['input', { id: 'library_sync_interval' }]),
      section('email', 'Email', ['input', { id: 'base_url' }], ['input', { id: 'smtp_password' }],
        ['button', { class: 'inp-reveal', 'data-reveal-target': 'smtp_password' }])]],
    ['div', { id: 'setg-savebar', class: 'stx-save' }, ['b', { class: 'sb-msg' }], ['span', { id: 'save-status' }],
      ['button', { id: 'btn-discard' }], ['button', { id: 'btn-save' }]],
    ['div', { id: 'setg-libraries-bar', class: 'stx-save stx-save--own', hidden: '' }, ['b', { class: 'sb-msg' }],
      ['span', { class: 'stx-save__note' }], ['button', { 'data-discard': '' }], ['button', { 'data-save': '' }]]]));
  const interval = doc.getElementById('library_sync_interval');
  const address = doc.getElementById('base_url');
  interval.value = interval.defaultValue = '30';
  address.value = address.defaultValue = '';
  const secret = doc.getElementById('smtp_password');
  secret.value = secret.defaultValue = '****';
  const bar = doc.getElementById('setg-libraries-bar');
  Object.defineProperty(bar, 'hidden', { get: () => bar.hasAttribute('hidden'), set: (v) => bar.toggleAttribute('hidden', !!v) });
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).slice().forEach((fn) => fn(e));
  const sent = [];
  const timers = [];
  const asked = [];
  const toasts = [];
  let guard = null;
  const all = { [READ]: data(), 'GET /api/engine/libraries': { libraries: [], plex_available: true },
    [PUT]: { status: 200 }, [SAVE]: data('Bluray-1080p'), ...answers };
  const ctx = {
    document: doc, console, URL, URLSearchParams,
    location: { pathname: '/', search: '', href: 'http://app.example/' },
    addEventListener() {},
    CustomEvent: class { constructor(type) { this.type = type; } },
    // A timer is its own function: one cleared is one that never runs.
    setTimeout: (fn, ms) => { if (ms) timers.push(fn); else fn(); return fn; },
    clearTimeout: (t) => { if (timers.includes(t)) timers.splice(timers.indexOf(t), 1); },
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    requestAnimationFrame: (fn) => fn(),
    MutationObserver: class { observe() {} disconnect() {} },
    fetch: (url, opts) => {
      const call = { method: opts.method, url };
      if (opts.body) call.body = JSON.parse(opts.body);
      sent.push(call);
      const got = all[opts.method + ' ' + url];
      return Promise.resolve(typeof got === 'function' ? got() : got).then((answer) => {
        const status = (answer && answer.status) || 200;
        return { ok: status < 400, status, redirected: false, json: () => Promise.resolve(answer) };
      });
    },
    UIFeedback: { toast: (message) => toasts.push(message), success() {}, error() {}, confirm: (q) => { asked.push(q.body); return Promise.resolve(true); } },
  };
  ctx.window = ctx;
  ctx.performance = performance;
  vm.createContext(ctx);
  require('./fake_reach')(ctx);
  const load = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx);
  load('core/api.js');
  load('core/dom.js');
  // As core/reauth.js: a refusal for want of the password asks for it, then asks the server again.
  ctx.MM.reauth = {
    running: () => true,
    run: (fn) => fn().catch((err) => {
      if (!(err.data && err.data.reauth_required)) throw err;
      return confirm().then((yes) => (yes ? fn() : Promise.reject({ error: 'reauth_cancelled' })));
    }),
  };
  ctx.MM.you = { shown: () => true, go() {}, up() {}, retitle() {}, guard: (_group, o) => { guard = o; } };
  ctx.MM.settings = {};
  load('settings/savebar.js');
  // The library pills, as far as the save bar asks them: which are looked after.
  let picked = [];
  const state = (libs) => ({ libs: libs.slice(), disk: {} });
  ctx.MM.settings.diskThresholds = {
    state: () => state(picked), changes: () => null, show: (s) => { picked = s.libs.slice(); },
    restore: (s) => { picked = s.libs.slice(); }, fromServer: (d) => state(d.plex_libraries || []),
    things: (s) => Object.fromEntries(s.libs.map((id) => ['lib:' + id, true])),
    rebase: (mine, onto, keep) => state(onto.libs.filter((id) => !keep('lib:' + id))
      .concat(mine.libs.filter((id) => keep('lib:' + id)))),
  };
  load('settings/views.js');
  load('settings/files/core.js');
  const F = ctx.MM.settings.files;
  F.register('home', { title: () => '', draw() {} });
  ctx.MM.settings.savebar.init({ getPayload: (now) => ({ ...now.values, plex_libraries: now.disk.libs }) });
  load('settings.js'); // starts Libraries and takes the leave guard
  const shown = async (view) => {
    doc.listeners['mm:you-shown'].forEach((fn) => fn({ detail: { group: 'settings', view } }));
    await settle();
  };
  await shown('settings/libraries');
  return {
    F, doc, asked, toasts, shown, interval, address, secret,
    pick: async () => { picked.push('2'); ctx.MM.settings.savebar.markDirty(); await settle(); },
    sent: () => sent.map((c) => c.method + ' ' + c.url),
    writes: () => sent.filter((c) => c.method !== 'GET').map((c) => [c.method, c.body]),
    // Forgets what has been sent so far.
    clear: () => { sent.length = 0; },
    type: async (field, value) => { field.value = value; fire(doc, field, 'input'); await settle(); },
    rules: async () => { F.profile(7).max_quality = 'Bluray-1080p'; F.changed(); await settle(); },
    press: async (sel = '[data-save]') => { click(doc, bar.querySelector(sel)); await settle(); },
    tick: async () => { for (let i = 0; i < 3; i++) { timers.splice(0).forEach((fn) => fn()); await settle(); } },
    said: () => [bar.querySelector('.sb-msg').textContent, bar.querySelector('.stx-save__note').textContent],
    up: () => bar.classList.contains('on') && !bar.classList.contains('is-saved'),
    leaving: () => guard.dirty('settings/libraries', 'home'),
    // Leaving Settings with Discard confirmed.
    leave: async () => { guard.discard('home'); await settle(); },
  };
}

// Both sides changed, Save pressed, and what was sent before it is forgotten.
async function saving(answers, confirm) {
  const p = await page(answers, confirm);
  await p.type(p.interval, '60');
  await p.rules();
  p.clear();
  await p.press();
  return p;
}

const left = (p) => ({ writes: p.writes().map((w) => w[0]), max: p.F.profile(7).max_quality,
  dirty: p.F.isDirty(), up: p.up(), toasts: p.toasts });

const refusedSecond = () => page({ [SAVE]: { status: 409, error: 'name_taken', message: 'That name is taken.' } });

// What a refused second save says of the first, after *change* made to the general settings.
async function saidAfter(change) {
  const p = await refusedSecond();
  await change(p);
  await p.rules();
  p.clear();
  await p.press();
  return { writes: p.writes().map((w) => w[0]), said: p.said() };
}

const scenarios = {
  librariesSent: () => saidAfter((p) => p.pick()),
  librariesAndIntervalSent: () => saidAfter(async (p) => { await p.pick(); await p.type(p.interval, '60'); }),
  // A mask typed over is put back, so the first save has nothing to send.
  maskPutBack: () => saidAfter((p) => p.type(p.secret, '*****')),

  async both() {
    const p = await page();
    await p.type(p.interval, '60');
    await p.rules();
    const before = p.said();
    p.clear();
    await p.press();
    await p.tick();
    return { before, writes: p.writes(), up: p.up(), after: p.said()[0] };
  },

  async onlyGeneral() {
    const p = await page();
    await p.type(p.interval, '60');
    p.clear();
    await p.press();
    await p.tick();
    return { sent: p.sent(), up: p.up() };
  },

  async onlyViews() {
    const p = await page();
    await p.rules();
    p.clear();
    await p.press();
    return p.writes().map((w) => w[0]);
  },

  async firstRefused() {
    const p = await page({ [PUT]: { status: 422, detail: [{ loc: ['body', 'library_sync_interval'], msg: 'x', text: 'Not that often.' }] } });
    await p.type(p.interval, '1');
    await p.rules();
    p.clear();
    await p.press();
    await p.tick();
    return { sent: p.sent(), said: p.said(), invalid: p.interval.getAttribute('aria-invalid'), up: p.up(),
      pending: p.F.pending(), max: p.F.profile(7).max_quality, dirty: p.F.isDirty() };
  },

  async secondFails() {
    let n = 0;
    const p = await page({ [SAVE]: () => (n++ ? data('Bluray-1080p') : { status: 409, error: 'name_taken', message: 'That name is taken.' }) });
    await p.type(p.interval, '60');
    await p.rules();
    p.clear();
    await p.press();
    // The general bar's own "saved" fades after the failure is said.
    await p.tick();
    const failed = { writes: p.writes().map((w) => w[0]), said: p.said(), up: p.up() };
    p.clear();
    await p.press();
    return { ...failed, again: p.writes().map((w) => w[0]), dirty: p.F.isDirty() };
  },

  async secondUnanswered() {
    const p = await page({ [SAVE]: () => Promise.reject(new TypeError('offline')) });
    await p.type(p.interval, '60');
    await p.rules();
    await p.press();
    await p.tick();
    return { said: p.said(), dirty: p.F.isDirty() };
  },

  // What the first request may have stored is asked for before anything more is sent.
  async firstUnanswered() {
    let n = 0;
    const p = await page({
      [PUT]: () => (n++ ? { status: 200 } : Promise.reject(new TypeError('offline'))),
      'GET /api/settings': { library_sync_interval: '30' },
    });
    await p.type(p.interval, '60');
    await p.rules();
    p.clear();
    await p.press();
    const first = { sent: p.sent(), up: p.up() };
    p.clear();
    await p.press();
    return { ...first, again: p.sent().filter((s) => !s.includes('/api/engine/libraries')), kept: p.interval.value };
  },

  async editedWhileSaving() {
    let release;
    const p = await page({ [PUT]: () => new Promise((r) => { release = r; }) });
    await p.type(p.interval, '60');
    await p.press();
    await p.type(p.interval, '120');
    release({ status: 200 });
    await settle();
    await p.tick();
    return { value: p.interval.value, up: p.up(), leaving: p.leaving(), writes: p.writes().length };
  },

  async unread() {
    const p = await page({ [READ]: { status: 500, error: 'server_error' } });
    await p.type(p.interval, '60');
    const before = p.up();
    p.clear();
    await p.press();
    await p.tick();
    return { before, writes: p.writes(), up: p.up() };
  },

  async discard() {
    const p = await page();
    await p.type(p.address, 'http://media.example');
    await p.type(p.interval, '60');
    await p.rules();
    await p.press('[data-discard]');
    await p.tick();
    return { asked: p.asked, address: p.address.value, interval: p.interval.value, max: p.F.profile(7).max_quality,
      up: p.up(), leaving: p.leaving(), writes: p.writes().length };
  },

  async leftWhileFirstOut() {
    const put = held();
    const p = await saving({ [PUT]: put.answer });
    await p.leave();
    put.release({ status: 200 });
    await settle();
    await p.tick();
    return left(p);
  },

  async leftWhilePasswordAsked() {
    const password = held();
    const p = await saving({ [SAVE]: needsPassword }, password.answer);
    await p.leave();
    password.release(true);
    await settle();
    await p.tick();
    return left(p);
  },

  async leftWhileCountingDown() {
    const p = await saving({ [SAVE]: { status: 429, error: 'rate_limited', retry_after: 2 } });
    await p.leave();
    await p.tick();
    return left(p);
  },

  async leftWhileSecondOut() {
    const post = held();
    const p = await saving({ [SAVE]: post.answer });
    await p.leave();
    post.release(data('Bluray-1080p'));
    await settle();
    await p.tick();
    return left(p);
  },

  // The bar's Discard pressed while a folder's own save is out, with a general change unsaved.
  async discardedWhileChoosingAgain() {
    const post = held();
    const p = await page({ [READ]: { ...data(), roots: [{ id: 1, path: '/media/tv' }],
      libraries: [{ plex_library_id: '2', kind: 'tv', profile_id: 7, root_folder_id: 1 }] }, [SAVE]: post.answer });
    await p.type(p.interval, '60');
    p.clear();
    p.F.chooseAgain('2');
    await p.press('[data-discard]');
    const interval = p.interval.value;
    post.release({ ...data(), roots: [] });
    await settle();
    await p.tick();
    return { interval, writes: p.writes().map((w) => w[0]), up: p.up() };
  },

  async leftWhileFirstPasswordAsked() {
    const password = held();
    const p = await saving({ [PUT]: needsPassword }, password.answer);
    await p.leave();
    password.release(true);
    await settle();
    await p.tick();
    return { ...left(p), interval: p.interval.value };
  },

  // The first save is refused after the Discard: for its address alone, or altogether.
  async leftWhileFirstRefused() {
    const out = {};
    const refusals = { address: { status: 400, error: 'invalid_url', detail: [{ loc: ['body', 'base_url'], msg: 'invalid URL' }] },
      whole: { status: 422, detail: [{ loc: ['body', 'library_sync_interval'], msg: 'x' }] } };
    for (const [name, refusal] of Object.entries(refusals)) {
      const put = held();
      const p = await page({ [PUT]: put.answer });
      await p.type(p.address, 'nowhere');
      await p.type(p.interval, '60');
      p.clear();
      await p.press();
      await p.leave();
      put.release(refusal);
      await settle();
      await p.tick();
      out[name] = { writes: p.writes().map((w) => w[0]), values: [p.address.value, p.interval.value], up: p.up() };
    }
    return out;
  },

  // The save nobody answered was stored; Save again, then leave while the server is still asked.
  async leftWhileAsking() {
    const read = held();
    const p = await page({ [PUT]: () => Promise.reject(new TypeError('offline')), 'GET /api/settings': read.answer });
    await p.type(p.interval, '60');
    await p.press();
    await p.press();
    await p.leave();
    read.release({ library_sync_interval: '60' });
    await settle();
    await p.tick();
    return { button: p.doc.getElementById('btn-save').textContent,
      up: p.doc.getElementById('setg-savebar').classList.contains('on'), writes: p.writes().length };
  },

  async discardNotAnswered() {
    const p = await page({ [PUT]: () => Promise.reject(new TypeError('offline')),
      'GET /api/settings': () => Promise.reject(new TypeError('offline')) });
    await p.type(p.interval, '60');
    await p.press();
    await p.press('[data-discard]');
    await p.tick();
    return { button: p.doc.getElementById('setg-libraries-bar').querySelector('[data-save]').textContent };
  },

  // A folder for new titles waits with the rules while the first save is partly refused.
  async partlyRefusedWithFolder() {
    let n = 0;
    const p = await page({ [PUT]: () => (n++ ? { status: 200 } : { status: 400, error: 'invalid_url',
      detail: [{ loc: ['body', 'base_url'], msg: 'invalid URL' }] }) });
    await p.type(p.address, 'nowhere');
    await p.type(p.interval, '60');
    p.F.draft.libraries.push({ plex_library_id: '2', kind: 'tv', profile_id: 7, new_folder: '/media/tv' });
    p.F.changed();
    await p.press();
    await p.tick();
    return p.said()[1];
  },

  async partlyRefused() {
    let n = 0;
    const p = await page({ [PUT]: () => (n++ ? { status: 200 } : { status: 400, error: 'invalid_url',
      detail: [{ loc: ['body', 'base_url'], msg: 'invalid URL' }] }) });
    await p.type(p.address, 'nowhere');
    await p.type(p.interval, '60');
    await p.rules();
    p.clear();
    await p.press();
    await p.tick();
    return { writes: p.writes(), said: p.said(), up: p.up(), dirty: p.F.isDirty(), pending: p.F.pending(),
      address: p.address.value };
  },

  async firstCancelled() {
    const p = await saving({ [PUT]: needsPassword });
    await p.tick();
    return { writes: p.writes().map((w) => w[0]), said: p.said(), up: p.up(), dirty: p.F.isDirty(),
      pending: p.F.pending(), interval: p.interval.value };
  },

  async secondCancelled() {
    const p = await saving({ [SAVE]: needsPassword });
    await p.tick();
    return { writes: p.writes().map((w) => w[0]), said: p.said(), up: p.up(), dirty: p.F.isDirty(),
      pending: p.F.pending() };
  },

  async leaving() {
    const p = await page();
    const clean = p.leaving();
    await p.type(p.interval, '60');
    const general = p.leaving();
    await p.type(p.interval, '30');
    await p.rules();
    return { clean, general, views: p.leaving() };
  },
};

scenarios[process.argv[2]]().then((out) => { process.stdout.write(JSON.stringify(out)); });
