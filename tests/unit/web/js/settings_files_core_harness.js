// Runs Libraries' core (its draft and save bar) with the real fetch wrapper
// against the small fake DOM and prints one scenario's outcome as JSON.
// Usage: node settings_files_core_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
Node.prototype.insertAdjacentHTML = () => {};

const RULES = { kind: 'tv', min_quality: 'HDTV-720p', cutoff_quality: 'WEBDL-1080p', max_quality: 'WEBDL-1080p',
  upgrades_allowed: true, refused_terms: ['remux'], own_of: null, libraries: [], titles: [], for_titles: false };
const rules = (id, more) => ({ id, name: 'Rules ' + id, ...RULES, ...more });
const entry = (id, profile_id) => ({ plex_library_id: id, kind: 'tv', profile_id, root_folder_id: 1,
  series_type_default: 'standard', monitor_new: 'all', takes_requests: id === '1' });
const answer = (more) => ({ ok: true, trial: false, profiles: [rules(7)], libraries: [entry('1', 7)], roots: [], ...more });

const READ = 'GET /api/engine/quality-files';
const SAVE = 'POST /api/engine/quality-files';

async function page(answers = {}) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', {},
    ['div', { class: 'setg-pg', 'data-stx': '' }, ['div', { class: 'stx__body' },
      ['section', { class: 'stx-sec', 'data-sec': 'libraries' }, ['div', { 'data-files': '' }]]]],
    ['div', { id: 'setg-libraries-bar', class: 'stx-save' }, ['b', { class: 'sb-msg' }], ['span', { class: 'stx-save__note' }],
      ['button', { 'data-discard': '' }], ['button', { 'data-save': '' }]]]));
  const sent = [];
  const timers = [];
  const toasts = [];
  const all = { [READ]: answer(), 'GET /api/engine/libraries': { libraries: [], plex_available: true }, ...answers };
  const ctx = {
    document: doc, console, URL, URLSearchParams,
    location: { pathname: '/', search: '', href: 'http://app.example/' },
    listeners: {},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    setTimeout: (fn) => timers.push(fn), clearTimeout() {},
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame: (fn) => fn(),
    fetch: (url, opts) => {
      const call = { method: opts.method, url, keepalive: !!opts.keepalive };
      if (opts.body) call.body = JSON.parse(opts.body);
      sent.push(call);
      const got = all[opts.method + ' ' + url];
      return Promise.resolve(typeof got === 'function' ? got() : got).then((data) => {
        const status = (data && data.status) || 200;
        return { ok: status < 400, status, redirected: false, json: () => Promise.resolve(data) };
      });
    },
    UIFeedback: {
      toast(message, opts) {
        const node = build(doc, ['div', { class: 'ui-toast' }]);
        toasts.push({ message, node, undo: opts && opts.action && opts.action.onClick });
        return node;
      },
      success(message) { toasts.push({ message }); },
      error(message) { toasts.push({ message }); },
    },
  };
  ctx.window = ctx;
  ctx.AbortController = AbortController;
  ctx.performance = ctx.performance || performance;
  vm.createContext(ctx);
  require('./fake_reach')(ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'core', 'api.js'), 'utf8'), ctx);
  ctx.MM.reauth = { running: () => true, run: (fn) => fn() };
  ctx.MM.you = { go() {}, up() {}, retitle() {} };
  ctx.MM.settings = {};
  // What files/core.js is built on, where it is a file of its own.
  ['core/dom.js', 'settings/views.js', 'settings/files/core.js'].map((f) => path.join(JS, f)).filter((f) => fs.existsSync(f))
    .forEach((f) => vm.runInContext(fs.readFileSync(f, 'utf8'), ctx));
  const F = ctx.MM.settings.files;
  F.register('home', { title: () => '', draw() {} });
  F.init();
  fire(doc, doc.body, 'mm:you-shown', {});
  // The pane's own event, with where it is.
  doc.listeners['mm:you-shown'].forEach((fn) => fn({ detail: { group: 'settings', view: 'settings/libraries' } }));
  await settle();
  const bar = doc.getElementById('setg-libraries-bar');
  return {
    F, sent, toasts, doc, ctx,
    saves: () => sent.filter((c) => c.method === 'POST').map((c) => c.body),
    said: () => [bar.querySelector('.sb-msg').textContent, bar.querySelector('.stx-save__note').textContent,
      bar.querySelector('[data-save]').textContent],
    up: () => bar.classList.contains('on') && !bar.classList.contains('is-saved'),
    press: async () => { click(doc, bar.querySelector('[data-save]')); await settle(); },
    tick: async () => { timers.splice(0).forEach((fn) => fn()); await settle(); },
  };
}

const copy = (value) => JSON.parse(JSON.stringify(value));
const writes = (p) => p.sent.filter((c) => c.method !== 'GET').map((c) => c.method + ' ' + c.url);
function newForTitle(p) {
  const id = p.F.addProfile({ kind: 'movie', name: 'Comet', max_quality: 'WEBDL-1080p', _title: { ref: 'tmdb-movie-1', name: 'Comet' } });
  p.F.profile(id).max_quality = 'Bluray-1080p';
}

const scenarios = {
  async onlyWhatChanged() {
    const p = await page({ [SAVE]: answer() });
    p.F.profile(7).max_quality = 'Bluray-1080p';
    const own = p.F.addProfile({ kind: 'tv', for_library: '2', max_quality: 'WEBDL-720p' });
    p.F.draft.libraries.push(entry('2', own));
    // A title's view opened and left as it was: not rules to make.
    p.F.addProfile({ kind: 'movie', name: 'Comet', _title: { ref: 'tmdb-movie-1', name: 'Comet' } });
    p.F.changed();
    const before = p.said();
    await p.press();
    return { before, body: copy(p.saves()[0]) };
  },

  async unchosen() {
    const p = await page({ [SAVE]: answer() });
    p.F.draft.libraries.push({ plex_library_id: '3', kind: 'anime', profile_id: 7, root_folder_id: 1 });
    await p.F.save();
    return copy(p.saves()[0].libraries[0]);
  },

  async editedWhileSaving() {
    let release;
    const stored = answer({ profiles: [rules(7, { max_quality: 'Bluray-1080p' }), rules(9, { name: 'Small' })] });
    let n = 0;
    const p = await page({ [SAVE]: () => (n++ ? stored : new Promise((r) => { release = r; })) });
    p.F.profile(7).max_quality = 'Bluray-1080p';
    const small = p.F.addProfile({ kind: 'tv', name: 'Small', max_quality: 'WEBDL-1080p' });
    p.F.changed();
    await p.press();
    // While the answer is on its way, both are changed again.
    p.F.profile(7).upgrades_allowed = false;
    p.F.profile(small).max_quality = 'WEBDL-720p';
    release(stored);
    await settle();
    const bar = p.said();
    await p.press();
    return { bar, second: copy(p.saves()[1]) };
  },

  async waits() {
    let n = 0;
    const p = await page({ [SAVE]: () => (n++ ? answer() : { ok: false, error: 'rate_limited', status: 429, retry_after: 2 }) });
    p.F.profile(7).max_quality = 'Bluray-1080p';
    let result = null;
    p.F.save().then((ok) => { result = ok; });
    await settle();
    const counting = p.said();
    p.F.profile(7).max_quality = 'Bluray-2160p';
    await p.tick();
    const before = p.saves().length;
    await p.tick();
    return { counting, before, result, last: p.saves()[1] && p.saves()[1].profiles[0].max_quality };
  },

  async saidOfFolders() {
    const p = await page({ [SAVE]: answer({ roots: [{ id: 1, path: '/media/tv', away: true }],
      said: ['The library folder /media/tv isn’t connected.', 'One sentence.', 'Another.'] }) });
    p.F.profile(7).max_quality = 'Bluray-1080p';
    await p.F.save();
    return p.toasts.map((t) => t.message);
  },

  // A folder that takes no writing is said on the first view, and can be tried again from there.
  async saidOfShutFolder() {
    const p = await page({ [SAVE]: answer({ roots: [{ id: 4, path: '/media/films', unmarked: true }],
      said: ['mediaman can’t write to the library folder /media/films, so nothing can be added to it.'] }),
    'POST /api/engine/roots/4/connected': { ok: true } });
    p.F.profile(7).max_quality = 'Bluray-1080p';
    await p.F.save();
    const said = p.toasts.splice(0);
    said[0].undo();
    await settle();
    return { said: said.length, sent: p.sent.filter((c) => c.method === 'POST').pop().url, then: p.toasts.map((t) => t.message) };
  },

  // Two titles' new rules are given to them: what each confirmation sends.
  async givenTogether() {
    const p = await page({ [SAVE]: answer({ profiles: [rules(7), rules(20, { kind: 'movie', name: 'Comet' }), rules(21, { kind: 'movie', name: 'Juniper' })] }),
      'POST /api/watch/manage/tmdb-movie-1/profile': { ok: true }, 'POST /api/watch/manage/tmdb-movie-2/profile': { ok: true } });
    const runs = [];
    p.ctx.MM.reauth.run = (fn) => {
      const before = p.saves().length;
      const out = fn();
      runs.push(p.saves().length - before);
      return out;
    };
    [['Comet', 1], ['Juniper', 2]].forEach(([name, n]) => {
      const id = p.F.addProfile({ kind: 'movie', name, max_quality: 'WEBDL-1080p', _title: { ref: 'tmdb-movie-' + n, name } });
      p.F.profile(id).max_quality = 'Bluray-1080p';
    });
    await p.F.save();
    return runs;
  },

  async cancelled() {
    const p = await page();
    p.ctx.MM.reauth.run = () => Promise.reject(Object.assign(new Error('Cancelled'), { error: 'reauth_cancelled', status: 0 }));
    p.F.profile(7).max_quality = 'Bluray-1080p';
    const result = await p.F.save();
    return { result, bar: p.said(), toasts: p.toasts.length };
  },

  async hangs() {
    const p = await page({ [SAVE]: () => new Promise(() => {}) });
    p.F.profile(7).max_quality = 'Bluray-1080p';
    p.F.save();
    await settle();
    const at = p.said();
    await p.tick();
    return { at, later: p.said() };
  },

  // A title's new rules are stored and the title does not get them: the next try takes another name.
  async titleNotGiven() {
    const MANAGE = 'POST /api/watch/manage/tmdb-movie-1/profile';
    let saves = 0;
    let tries = 0;
    const made = (names) => answer({ profiles: [rules(7)].concat(names.map((name, i) => rules(20 + i, { kind: 'movie', name }))) });
    const p = await page({
      [READ]: () => made(['Comet'].slice(0, saves)),
      [SAVE]: () => { saves += 1; return made(['Comet']); },
      [MANAGE]: () => (tries++ ? { ok: true } : { ok: false, error: 'engine_unavailable', status: 503, message: 'Still starting.' }),
    });
    const id = p.F.addProfile({ kind: 'movie', name: 'Comet', max_quality: 'WEBDL-1080p', _title: { ref: 'tmdb-movie-1', name: 'Comet' } });
    p.F.profile(id).max_quality = 'Bluray-1080p';
    const first = await p.F.save();
    const bar = p.said();
    const second = await p.F.save();
    return { first, bar, second, sets: p.saves().filter((b) => b.profiles).map((b) => b.profiles[0].key),
      given: p.saves().filter((b) => !b.profiles).map((b) => b.profile_id), dirty: p.F.isDirty() };
  },

  // Settings left with Discard confirmed while a title's new rules are being stored.
  async discardedWhileStoring() {
    let release;
    const stored = answer({ profiles: [rules(7), rules(20, { kind: 'movie', name: 'Comet' })] });
    const p = await page({ [SAVE]: () => new Promise((r) => { release = r; }),
      'DELETE /api/engine/quality-files/rules/20': { ok: true } });
    newForTitle(p);
    p.F.save();
    await settle();
    p.F.discard();
    release(stored);
    await settle();
    return { sent: writes(p), rules: p.F.draft.profiles.map((r) => r.id), dirty: p.F.isDirty() };
  },

  // The title did not get its rules, then the change is discarded; or it got them on the next try.
  async discardedAfterTitleNotGiven() {
    const out = {};
    for (const retried of [false, true]) {
      let tries = 0;
      const made = answer({ profiles: [rules(7), rules(20, { kind: 'movie', name: 'Comet' })] });
      let reads = 0;
      const p = await page({ [READ]: () => (reads++ ? made : answer()), [SAVE]: made,
        'POST /api/watch/manage/tmdb-movie-1/profile': () => (tries++ ? { ok: true } : { ok: false, status: 503 }),
        'DELETE /api/engine/quality-files/rules/20': { ok: true } });
      newForTitle(p);
      await p.F.save();
      if (retried) await p.F.save();
      p.F.discard();
      await settle();
      out[retried ? 'retried' : 'discarded'] = p.sent.filter((c) => c.method === 'DELETE').map((c) => c.url);
    }
    return out;
  },

  async refused() {
    const p = await page({ [SAVE]: { ok: false, error: 'name_taken', status: 409, message: 'There are already rules called “Small”.', at: { profile: '7' } } });
    const at = [];
    p.F.register('home', { title: () => '', draw() {}, refused: (v, where) => at.push(where) });
    // The view on show hears of it.
    p.F.profile(7).name = 'Small';
    const result = await p.F.save();
    return { result, bar: p.said(), at: copy(at), name: p.F.draft.profiles[0].name, up: p.up() };
  },

  async readAgain() {
    let n = 0;
    const p = await page({ [READ]: () => (n++ ? answer({ profiles: [rules(7, { min_quality: 'DVD' })] }) : answer()) });
    p.F.profile(7).max_quality = 'Bluray-1080p';
    await p.F.reload();
    const got = p.F.draft.profiles[0];
    return { min: got.min_quality, max: got.max_quality, unsaved: p.F.isDirty() };
  },

  // Someone else moved the library to other rules and another folder, and its old rules are gone.
  async changedElsewhere() {
    let n = 0;
    const theirs = answer({ profiles: [rules(9)], libraries: [{ ...entry('1', 9), root_folder_id: 7 }] });
    const p = await page({ [READ]: () => (n++ ? theirs : answer()), [SAVE]: theirs });
    p.F.library('1').monitor_new = 'future';
    await p.F.reload();
    const got = p.F.library('1');
    const shown = [got.profile_id, got.root_folder_id, got.monitor_new];
    await p.F.save();
    return { shown, sent: copy(p.saves()[0]) };
  },

  // Someone else deleted the rules this page gives a library, and forgot the folder it gives another.
  async goneMeanwhile() {
    const libraries = [entry('1', 7), entry('2', 7)];
    const after = answer({ libraries, roots: [{ id: 1 }] });
    const before = answer({ profiles: [rules(7), rules(9)], libraries, roots: [{ id: 1 }, { id: 2 }] });
    const gone = { ok: false, error: 'not_found', status: 404, message: 'These rules are gone.', at: { library: '1' } };
    let reads = 0;
    let saves = 0;
    const p = await page({ [READ]: () => (reads++ ? after : before), [SAVE]: () => (saves++ ? after : gone) });
    p.F.library('1').profile_id = 9;
    p.F.library('2').root_folder_id = 2;
    p.F.library('2').monitor_new = 'future';
    await p.F.save();
    const bar = p.said();
    await p.press();
    return { bar, sent: copy(p.saves()[1]) };
  },

  // All this page changed was in rules that are gone.
  async goneWithAllThatWasChanged() {
    const gone = { ok: false, error: 'not_found', status: 404, message: 'These rules are gone.', at: { profile: '9' } };
    let reads = 0;
    const p = await page({ [READ]: () => (reads++ ? answer() : answer({ profiles: [rules(7), rules(9)] })), [SAVE]: gone });
    p.F.profile(9).upgrades_allowed = false;
    await p.F.save();
    return { up: p.up(), unsaved: p.F.isDirty(), said: p.toasts.map((t) => t.message) };
  },

};

scenarios[process.argv[2]]().then((out) => { process.stdout.write(JSON.stringify(out)); });
