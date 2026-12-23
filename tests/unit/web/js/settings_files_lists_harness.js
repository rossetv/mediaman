// Runs Quality & Files' three list views, its folder block and its rules card over its real core.js
// against the small fake DOM and prints one scenario's outcome as JSON.
// Usage: node settings_files_lists_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const SCRIPTS = ['core/reauth.js', 'core/later.js', 'settings/views.js', 'settings/files/core.js', 'settings/files/effect.js',
  'settings/files/meter.js', 'settings/files/rules.js', 'settings/files/home.js', 'settings/files/folders.js', 'settings/files/mixed.js', 'settings/files/doubts.js', 'settings/files/turned.js',
  'settings/files/paths.js'];
const SETTLE = '/api/engine/numbering-review/settle';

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
Node.prototype.scrollIntoView = function () {};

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
    'GET /api/engine/quality-files': Object.assign({ profiles: [], libraries: [], roots: [], mappings: [], client: null,
      doubts: { episodes: 0, shows: [], show_count: 0 }, turned_down: 0 }, data),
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
        toasts.push({ message, node, action: how.action });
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
    doc, F, MM: ctx.MM, ctx, calls, toasts, errors, dialogs, onWindow, opened: [], top, feedback: ctx.UIFeedback,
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

/* ── Episodes to check ── */

let nextId = 0;
function episode(series, show, season, number, more) {
  nextId += 1;
  return Object.assign({ episode_id: nextId, series_id: series, series_title: show, season_number: season,
    episode_number: number, title: 'Part ' + number, source_season: null, source_episode: null, has_file: true,
    reason: 'the source numbers this filed episode S01E01' }, more);
}
const later = (series, show, season, number) => episode(series, show, season, number,
  { source_season: season, source_episode: number + 1 });

const two = () => [later(1, 'Harbour Lights', 2, 5), later(1, 'Harbour Lights', 2, 6), episode(2, 'Tidewater', 1, 4)];

function doubts(episodes, settled) {
  return page('settings/files/doubts', {}, {
    'GET /api/engine/numbering-review': { episodes },
    ['POST ' + SETTLE]: settled || { ok: true, settled: 2, left: [] },
  });
}

/* Harbour Lights takes the guide's numbers. */
async function takeGuides(p) {
  const card = p.top().querySelector('[data-show="1"]');
  await p.press(card.querySelector('[data-seg="all"]').querySelectorAll('button')[1]);
  await p.press(card.querySelector('[data-done]'));
}

const shows = (p) => p.text('.stxl-show__t b');
const guideSwitch = (p) => p.top().querySelector('[data-show="1"]').querySelector('[data-seg="all"]');

/* What Harbour Lights' switch for all shows, and what its Done then sends. */
async function doneAsShown(p) {
  const shown = guideSwitch(p).querySelectorAll('[aria-checked="true"]').map((b) => b.textContent);
  await p.press(p.top().querySelector('[data-show="1"]').querySelector('[data-done]'));
  await p.toastGoes();
  return { shown, sent: p.calls[p.calls.length - 1][2].shows[0].answers };
}

/* ── A show of two ── */

function aQuestion(more) {
  return Object.assign({
    file_id: 812, shown: 'digest', series_id: 31, title: 'Harbour Lights (2005)', other: 'Harbour Lights (2024)', other_in_library: false,
    state: 'asks', reading: null, reason: 'Some files here are Harbour Lights (2024).', files: 51, ours: 24, theirs: 24, untold: 3, kept: 0, replacing: 0,
    seasons: [{ season: 1, name: 'Season 1', files: 13, ours: 9, theirs: 3, untold: 1, kept: 0, replacing: 0, ours_which: '1–9', theirs_which: '10–12', untold_which: '13', why: [] }],
    move: { files: 22, bytes: 41e9, adds_show: true, copies: 0, stays: [{ reason: 'no_episode', files: 2, text: 'The other show has no such episode.' }] },
    replace: { theirs: { files: 24, downloads: 24, bytes: 18e9 }, untold: { files: 1, downloads: 1, bytes: 8e8 }, may_remove: true },
    keep: { files: 25 },
  }, more);
}

function aMove(state, more) {
  return Object.assign({
    id: 4, series_id: 31, title: 'Harbour Lights (2005)', other: 'Harbour Lights (2024)', state, waiting: null,
    files: 22, moved: 9, left: 1, to_go: 12, left_files: [], stuck: [], bare: [], lacks: null, presses: state === 'stopped' ? ['go_on', 'move_back', 'close'] : ['stop'],
  }, more);
}

/* To check, with only what *now* gives of the shows' questions and moves. */
function mixedPage(now, answers) {
  const doubts = { episodes: 0, shows: [], show_count: 0, other_files: 1, files_to_check: 0 };
  return page('settings/files/doubts', { doubts }, Object.assign({
    'GET /api/engine/numbering-review': () => Object.assign({ episodes: [], others: [], shows: [], moves: [] }, now()),
  }, answers));
}

const answers = (p) => p.top().querySelectorAll('[data-mix] button[data-answer], [data-mix] button[data-press]').map((b) => b.textContent);

/* ── The scenarios ── */

const scenarios = {
  async otherShows() {
    const file = (id, asks) => ({ file_id: id, series_title: 'Example Show', season_number: 1, episode_number: id, episodes: 1, title_id: 1, shown: 'digest-' + id,
      title: 'Pilot', reason: 'This is Example Show (2024), not Example Show.', asks });
    let held = [file(1, false), file(2, true)]; // what the server has, which a read gives
    const p = await page('settings/files/doubts', { doubts: { episodes: 0, shows: [], show_count: 0, other_files: 2, files_to_check: 1 } }, {
      'GET /api/engine/numbering-review': () => ({ episodes: [], others: held }),
      'POST /api/engine/other-shows/1': () => { held = held.filter((x) => x.file_id !== 1); return new APIError('not_found', 'This file was dealt with already.', 404); },
      'POST /api/engine/other-shows/2': () => ({ ok: true, reason: 'Looking for the right one.', looked_for: true, others: (held = [file(1, false), file(2, false)]) }),
    });
    const buttons = () => p.top().querySelectorAll('.stxl-file').map((li) => li.querySelectorAll('button').map((b) => b.textContent));
    const before = { buttons: buttons(), nav: p.nav(), settled: p.count('.stxl-done') };
    await p.press(p.button('Replace'));
    const after = { buttons: buttons(), nav: p.nav() };
    await p.press(p.button('Keep'));
    return { before, after, left: buttons().length, posted: p.calls, errors: p.errors };
  },

  async otherFilms() {
    const row = (more) => ({ file_id: 1, title: null, reason: 'This may be another film.', asks: true, ...more });
    const show = row({ series_title: 'Example Show', season_number: null, episode_number: null, episodes: 12, title_id: 1, shown: 'twelve', which: 'Season 1: 1–12' });
    const film = row({ film: true, title_id: 1, shown: 'one', series_title: 'Lantern (2019)', season_number: null, episode_number: null });
    const p = await page('settings/files/doubts', { doubts: { episodes: 0, shows: [], show_count: 0, other_files: 2, files_to_check: 2 } }, {
      'GET /api/engine/numbering-review': { episodes: [], others: [show, film] },
      'POST /api/engine/other-films/1': { ok: true, others: [show] },
      'POST /api/engine/other-shows/1': new APIError('changed', '', 409, null, { message: 'The list had changed.' }),
    });
    const rows = () => p.top().querySelectorAll('.stxl-file');
    const names = rows().map((li) => li.querySelector('.stxl-ep__n').textContent);
    const nav = p.nav(), buttons = rows()[0].querySelectorAll('button').map((b) => b.textContent);
    await p.press(rows()[1].querySelectorAll('button')[0]);
    const kept = rows().length;
    await p.press(rows()[0].querySelectorAll('button')[1]);
    return { names, nav, buttons, kept,  left: rows().map((li) => li.querySelector('.stxl-ep__n').textContent), posted: p.calls, errors: p.errors };
  },

  /* Each press, by a keyboard: which file has the focus after it, or what else has. */
  async otherFocus() {
    const row = (id, more) => ({ file_id: id, title_id: id, film: true, series_title: 'Film ' + id, episodes: 1, shown: 's' + id, title: null, reason: 'May be another.', asks: true, ...more });
    let fails = true;
    const say = 'This film isn’t wanted, so the right one isn’t looked for.';
    let rows = Array.from({ length: 25 }, (_, i) => row(i + 1));
    const kept = (id) => () => ({ ok: true, reason: '', looked_for: false, others: (rows = rows.filter((x) => x.file_id !== id)) });
    const replaced = () => ({ ok: true, reason: say, looked_for: false, others: (rows = rows.map((x) => (x.file_id === 2 ? row(2, { asks: false, reason: say }) : x))) });
    const p = await page('settings/files/doubts', { doubts: { episodes: 0, shows: [], show_count: 0, other_files: 25, files_to_check: 25 } }, {
      'GET /api/engine/numbering-review': { episodes: [], others: rows },
      'POST /api/engine/other-films/1': kept(1),
      'POST /api/engine/other-films/2': () => (fails ? new APIError('unreachable', '', 500) : replaced()),
      'POST /api/engine/other-films/25': kept(25),
    });
    const line = (id) => p.top().querySelector('[data-file="other-films/' + id + '"]');
    const at = () => {
      const el = p.doc.activeElement;
      const file = el.closest('[data-file]');
      return [el.tagName.toLowerCase(), file ? file.getAttribute('data-file') : el.textContent];
    };
    const press = async (id, kind) => {
      const button = line(id).querySelector('[data-settle="' + kind + '"]');
      button.focus();
      await p.press(button);
      return at();
    };
    const out = { heading: p.text('h2') };
    out.kept = await press(1, 'keep');
    out.failed = await press(2, 'replace');
    out.failedSays = line(2).querySelector('.stxl-err').textContent;
    fails = false;
    out.replaced = await press(2, 'replace');
    out.said = [line(2).querySelector('small').textContent, p.toasts[p.toasts.length - 1].message];
    const more = p.button('Show 12 more');
    more.focus();
    await p.press(more);
    out.more = at();
    out.last = await press(25, 'keep');
    return out;
  },

  /* Only files that are being replaced: no question waits. */
  async onlyReplaced() {
    const show = { file_id: 1, title_id: 1, series_title: 'Example Show', season_number: 1, episode_number: 1, episodes: 1, shown: 's', title: null, reason: 'Looking for the right one.', asks: false };
    const waits = { episodes: 0, shows: [], show_count: 0, other_files: 1, files_to_check: 0 };
    const p = await page('settings/files/doubts', { doubts: waits }, { 'GET /api/engine/numbering-review': { episodes: [], others: [show] } });
    const out = { headings: p.text('h2').concat(p.text('h3')), nav: p.nav() };
    p.F.data.doubts = { ...waits, episodes: 1, shows: ['Tidewater'], show_count: 1 };
    await p.go('settings/files');
    await p.go('settings/files/doubts');
    out.withEpisodes = p.text('h2');
    return out;
  },

  /* What is said of a library whose empty folder waits for a yes, and in the list of sections. */
  async emptyFolder() {
    const root = { id: 4, kind: 'movie', path: '/media/films', exists: true, asks: true, deletable: 'no', free_bytes: null, libraries: ['1'] };
    const libraries = [{ plex_library_id: '1', kind: 'movie', profile_id: 7, root_folder_id: 4 }, { plex_library_id: '3', kind: 'anime', profile_id: 7, root_folder_id: 5 }];
    const p = await page('settings/files', { libraries, roots: [root, { ...root, id: 5, kind: 'tv', path: '/media/anime', libraries: ['3'] }] });
    const out = { row: p.F.libs.trouble('1'), anime: p.F.libs.trouble('3'), nav: p.nav() };
    p.F.data.roots[0].unmarked = true;
    out.unmarked = p.F.libs.trouble('1');
    return out;
  },

  /* The rows of the first view that lead to what waits, and where each opens. */
  async homeRows() {
    const film = { file_id: 1, title_id: 1, film: true, series_title: 'Lantern (2019)', episodes: 1, shown: 's', title: null, reason: 'May be another.', asks: true };
    const read = { 'GET /api/engine/numbering-review': { episodes: [episode(2, 'Tidewater', 1, 4)], others: [film] } };
    const waits = { episodes: 1, shows: ['Tidewater'], show_count: 1, other_files: 1, files_to_check: 1 };
    const out = {};
    for (const [name, more] of Object.entries({ asks: {}, replaced: { files_to_check: 0 } })) {
      const p = await page('settings/files', { doubts: { ...waits, ...more } }, read, true);
      const rows = p.top().querySelectorAll('.stxf-top button');
      out[name] = rows.map((b) => [b.querySelector('.stxf-name').textContent, b.querySelector('.yo-row__ico').classList.contains('stxf-ico--ask')]);
      if (name === 'asks') {
        await p.press(rows[1]);
        out.opensAt = p.doc.activeElement.textContent;
        out.backTo = p.doc.querySelectorAll('[data-you-from="settings/files/doubts"], [data-you-go="settings/files/doubts"]').map((b) => b.querySelector('.stxf-name').textContent);
      }
    }
    return out;
  },

  async bothKinds() {
    const film = { file_id: 1, title_id: 1, film: true, series_title: 'Lantern (2019)', episodes: 1, shown: 's', title: null, reason: 'May be another.', asks: true };
    const p = await page('settings/files/doubts', { doubts: { episodes: 1, shows: ['Tidewater'], show_count: 1, other_files: 1, files_to_check: 1 } }, {
      'GET /api/engine/numbering-review': { episodes: [episode(2, 'Tidewater', 1, 4)], others: [film] },
      'POST /api/engine/other-films/1': { ok: true, reason: '', looked_for: false, others: [] },
    });
    const before = { heading: p.text('h2'), nav: p.nav(), files: p.text('h3') };
    await p.press(p.top().querySelector('[data-settle="keep"]'));
    return { before, after: { heading: p.text('h2'), nav: p.nav() } };
  },

  async doubtsSend() {
    const p = await doubts(two());
    const facts = p.text('small')[0];
    await takeGuides(p);
    const before = { calls: p.calls.slice(), shows: shows(p), nav: p.nav() };
    await p.toastGoes();
    await p.leavePage();
    return { facts, before, toast: p.toasts[0].message, sent: p.calls.slice(1) };
  },

  async doubtsUndo() {
    const p = await doubts(two());
    await takeGuides(p);
    await p.undo();
    await p.toastGoes();
    await p.leavePage();
    return { shows: shows(p), nav: p.nav(), calls: p.calls.map((c) => c[2].check) };
  },

  async doubtsLeave() {
    const p = await doubts(two());
    await takeGuides(p);
    await p.leavePage();
    await p.toastGoes();
    return { sent: p.calls.filter((c) => !c[2].check).map((c) => [c[2].shows[0].series_id, c[3]]) };
  },

  async doubtsCameBack() {
    const p = await doubts(two());
    await p.press(guideSwitch(p).querySelectorAll('button')[1]);
    await p.go('settings/files');
    await p.go('settings/files/doubts');
    return doneAsShown(p);
  },

  async doubtsUndoneChoice() {
    const p = await doubts(two());
    await takeGuides(p);
    await p.undo();
    return doneAsShown(p);
  },

  async doubtsReopened() {
    const p = await doubts(two());
    await takeGuides(p);
    await p.go('settings/files');
    await p.go('settings/files/doubts');
    return { shows: shows(p) };
  },

  async doubtsTaken() {
    const list = two();
    const p = await doubts(list, { ok: true, settled: 0,
      left: [{ series_id: 1, episode_id: list[0].episode_id, error: 'taken', number: [2, 6], by: 'Low Water' }] });
    await takeGuides(p);
    return { shows: shows(p), said: p.text('.stxl-err').filter(Boolean), toasts: p.toasts.length, posts: p.calls.length };
  },

  async doubtsRefusedLate() {
    const list = two();
    let n = 0;
    let reads = 0;
    const p = await page('settings/files/doubts', {}, {
      // The clash left the whole show, so the server holds what it held.
      'GET /api/engine/numbering-review': () => { reads += 1; return { episodes: list }; },
      ['POST ' + SETTLE]: () => (n++ ? { ok: true, settled: 0,
        left: [{ series_id: 1, episode_id: list[1].episode_id, error: 'taken', number: [2, 7], by: 'another episode' }] }
        : { ok: true, settled: 2, left: [] }),
    });
    await takeGuides(p);
    await p.toastGoes();
    return { shows: shows(p), episodes: p.text('.stxl-show__t small')[0], rows: p.count('li'),
      said: p.text('.stxl-err').filter(Boolean), toldToo: p.errors.length, reads };
  },

  async doubtsNotHeard() {
    let n = 0;
    const p = await doubts(two(), () => (n++ ? new APIError('network_error', 'gone', 0) : { ok: true, settled: 2, left: [] }));
    await takeGuides(p);
    await p.toastGoes();
    return { shows: shows(p), errors: p.errors.length };
  },

  async doubtsOwnNumber() {
    const p = await doubts(two());
    const card = p.top().querySelector('[data-show="2"]');
    const other = card.querySelector('[data-seg="ep"]').querySelectorAll('button').pop();
    await p.press(other);
    await p.press(card.querySelector('[data-done]'));
    const empty = { said: p.text('.stxl-err').filter(Boolean), posts: p.calls.length };
    const input = card.querySelectorAll('input')[1];
    input.value = '9x';
    fire(p.doc, input, 'input');
    await p.press(card.querySelector('[data-done]'));
    await p.toastGoes();
    return { empty, answers: p.calls[p.calls.length - 1][2].shows[0].answers.map((a) => [a.season_number, a.episode_number]),
      toast: p.toasts[0].message };
  },

  async doubtsReasons() {
    const raw = [
      'the source gave this number to another episode, which no longer has it',
      'the source listed an episode at this number that the stored numbering could not place',
      'a_reason_from_a_newer_server',
    ];
    const p = await doubts(raw.map((reason, i) => episode(i + 1, 'Show ' + i, 1, 1, { reason }))
      .concat([episode(4, 'Tidewater', 1, 4, { taken_by: 'Slack <Tide>' })])
      .concat([
        'a new episode the stored numbering cannot place',
        'the source lists a new episode at this number that the stored numbering cannot place',
      ].map((reason, i) => episode(i + 5, 'New ' + i, 1, 1, { reason }))));
    const words = p.text('.stxl-show__t small');
    return { words, raw: raw.filter((r) => p.top().textContent.includes(r)) };
  },

  async doubtsMany() {
    const list = [];
    for (let show = 1; show <= 3; show++) {
      for (let n = 1; n <= 40; n++) list.push(episode(show, 'Show ' + show, 1, n));
    }
    const p = await doubts(list);
    const shut = p.count('li');
    await p.press(p.top().querySelector('button.stxl-show__hd'));
    const opened = p.count('li');
    await p.press(p.button('Show 12 more'));
    return { shut, opened, more: p.count('li') };
  },

  async doubtsKeepAll() {
    const list = [];
    for (let show = 1; show <= 2; show++) {
      for (let n = 1; n <= 15; n++) list.push(episode(show, 'Show ' + show, 1, n));
    }
    const held = list[3].episode_id;
    const p = await doubts(list, (body) => ({ ok: true, settled: 29, left: body.check
      ? [{ series_id: 1, episode_id: held, error: 'taken', number: [1, 4], by: 'Low Water' }] : [] }));
    await p.press(p.button('Keep every number as it is'));
    const left = { shows: shows(p), said: p.text('.stxl-err').filter(Boolean), nav: p.nav() };
    await p.toastGoes();
    const sent = p.calls[p.calls.length - 1][2].shows.flatMap((s) => s.answers);
    return { left, toast: p.toasts[0].message, sent: sent.length, held: sent.some((a) => a.episode_id === held) };
  },

  async doubtsNone() {
    const p = await doubts([]);
    return { said: p.text('.tv-empty') };
  },

  /* ── Turned down ── */

  async turned() {
    const item = (more) => Object.assign({ at: new Date().toISOString(), kind: 'movie', title: 'The Glass Orchard', year: 2019,
      season: null, episode: null, quality: 'WEBDL-2160p', size_bytes: 19e9, release: 'The.Glass.Orchard.2019.2160p.WEB-DL',
      library: '1', profile_id: null, rule: 'hi', word: null }, more);
    const p = await page('settings/files/turned', {
      libraries: [{ plex_library_id: '1', kind: 'movie', profile_id: 7 }],
      profiles: [{ id: 7, name: 'Films rules' }, { id: 9, name: 'Small files' }],
    }, {
      'GET /api/engine/libraries': { plex_available: true, libraries: [{ plex_library_id: '1', title: 'Films' }] },
      'GET /api/engine/turned-down': { items: [
        item({}),
        item({ kind: 'tv', title: 'Lantern Street', year: null, season: 3, episode: 12, quality: 'SDTV', size_bytes: 0,
          library: null, profile_id: 9, rule: 'terms', word: 'hardsub' }),
        item({ rule: 'a_new_rule' }),
        item({ library: null, profile_id: 7, rule: 'lo' }),
      ] },
    });
    const rows = p.text('.yo-row__label');
    await p.press(p.top().querySelectorAll('button[data-rules]')[1]);
    return { rows, opened: p.opened, raw: p.doc.body.textContent.includes('2160p.WEB-DL') };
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

  /* A show's one question: which answers it offers, what each would do, and what is sent. */
  async mixedMove() {
    let answered = false;
    const p = await mixedPage(() => (answered ? { shows: [], moves: [aMove('moving')] } : { shows: [aQuestion()] }), {
      'POST /api/engine/mixed-shows/812': () => { answered = true; return { ok: true, others: [], shows: [], moves: [aMove('moving')] }; },
    });
    const offered = answers(p);
    const nav = p.nav();
    p.top().querySelector('[data-answer="move"]').focus();
    await p.press(p.top().querySelector('[data-answer="move"]'));
    return {
      offered, nav, posted: p.calls, buttons: answers(p), status: p.text('.stxl-show__t small'), waits: p.waits(),
      focus: p.doc.activeElement.getAttribute('data-mix'), after: p.nav(),
    };
  },

  async mixedReplace() {
    const p = await mixedPage(() => ({ shows: [aQuestion()] }), {
      'POST /api/engine/mixed-shows/812': { ok: true, others: [], shows: [], moves: [] },
    });
    const asked = [];
    let yes = false;
    p.feedback.confirm = (how) => { asked.push(how); return Promise.resolve(yes); };
    await p.press(p.top().querySelector('[data-k="replace"]'));
    const backedOut = p.calls.length;
    yes = true;
    await p.press(p.top().querySelector('[data-k="replace"]'));
    return { backedOut, title: asked[0].title, said: asked[0].body, sent: p.calls[p.calls.length - 1][2], left: p.count('[data-mix]'), done: p.count('.stxl-done') };
  },

  async mixedLeftOut() {
    const none = aQuestion({
      other: null, move: null, untold: 0,
      replace: { theirs: { files: 2, downloads: 0, bytes: 0 }, untold: { files: 0, downloads: 0, bytes: 0 }, may_remove: false },
      keep: { files: 0 },
    });
    const doubtfulOnly = aQuestion({
      file_id: 813, series_id: 32, move: null,
      theirs: 0,
      replace: { theirs: { files: 0, downloads: 0, bytes: 0 }, untold: { files: 1, downloads: 1, bytes: 0 }, may_remove: false },
    });
    const reading = aQuestion({ file_id: 814, series_id: 33, state: 'reading', reading: { read: 4, of: 9 }, seasons: [], move: null, replace: null, keep: null });
    const p = await mixedPage(() => ({ shows: [none, doubtfulOnly, reading] }), {});
    const cards = p.top().querySelectorAll('[data-mix]');
    return {
      offered: cards.map((c) => c.querySelectorAll('[data-answer]').map((b) => b.getAttribute('data-answer') + ' ' + (b.getAttribute('data-of') || ''))),
      words: cards.map((c) => c.textContent),
      waits: p.waits(),
    };
  },

  /* None of the other show's files is of a wanted episode; one doubtful file is. */
  async mixedUnwanted() {
    const p = await mixedPage(() => ({ shows: [aQuestion({
      replace: { theirs: { files: 24, downloads: 0, bytes: 0 }, untold: { files: 1, downloads: 1, bytes: 8e8 }, may_remove: true },
    })] }), {});
    return p.top().querySelectorAll('[data-answer]').map((b) => b.getAttribute('data-answer') + ' ' + (b.getAttribute('data-of') || ''));
  },

  /* What each answer, and Close, says of taking it back. */
  async mixedUndo() {
    const p = await mixedPage(() => ({
      shows: [aQuestion()],
      moves: [aMove('moved', { presses: ['move_back', 'get_missing', 'close'] }), aMove('stopped', { id: 5 }), aMove('moving', { id: 6 })],
    }), {});
    const [moved, stopped, moving, question] = p.top().querySelectorAll('[data-mix]');
    return {
      moved: moved.textContent, stopped: stopped.textContent, moving: moving.textContent,
      answers: question.querySelectorAll('.stxl-ans').map((a) => a.textContent),
      untold: question.querySelector('.stxl-untold').textContent,
    };
  },

  async mixedGetMissing() {
    const lacks = { episodes: 200, which: 'Season 1: 10–12', not_wanted: 179, bytes: 154e9 };
    const p = await mixedPage(() => ({ moves: [aMove('moved', { lacks, presses: ['move_back', 'get_missing', 'close'] })] }), {
      'POST /api/engine/show-moves/4': { ok: true, others: [], shows: [], moves: [] },
    });
    const asked = [];
    let yes = false;
    p.feedback.confirm = (how) => { asked.push(how); return Promise.resolve(yes); };
    await p.press(p.top().querySelector('[data-press="get_missing"]'));
    const backedOut = p.calls.length;
    yes = true;
    await p.press(p.top().querySelector('[data-press="get_missing"]'));
    return { backedOut, title: asked[0].title, said: asked[0].body, sent: p.calls };
  },

  /* 15 files can't be told, of which something speaks against 7; 23 seasons, one of them the specials. */
  async mixedNumbers() {
    const season = (n) => ({ season: n, name: n ? 'Season ' + n : 'Specials', files: 2, ours: 1, theirs: 0, untold: 1, kept: 0, replacing: 0,
      ours_which: '1', theirs_which: '', untold_which: '2', why: [] });
    const p = await mixedPage(() => ({ shows: [aQuestion({
      untold: 15, seasons: Array.from({ length: 23 }, (_, i) => season((i + 1) % 23)),
      replace: { theirs: { files: 24, downloads: 24, bytes: 18e9 }, untold: { files: 7, downloads: 7, bytes: 8e8 }, may_remove: true },
    })] }), {});
    const card = p.top().querySelector('[data-mix]');
    return {
      counts: card.querySelector('.stxl-count').textContent, untold: card.querySelector('.stxl-untold').textContent,
      move: card.querySelector('.stxl-ans').textContent, fold: card.querySelector('[data-open="seasons"]').textContent,
      words: card.textContent,
    };
  },

  /* Someone else answered first, and nothing else is asked about files: the episodes stay as they were. */
  async mixedAnsweredElsewhere() {
    let there = true;
    const p = await page('settings/files/doubts', { doubts: { episodes: 1, shows: ['Tidewater'], show_count: 1, other_files: 1, files_to_check: 1 } }, {
      'GET /api/engine/numbering-review': () => ({ episodes: [episode(2, 'Tidewater', 1, 4)], others: [], moves: [], shows: there ? [aQuestion()] : [] }),
      'POST /api/engine/mixed-shows/812': () => { there = false; return new APIError('not_found', '', 404, null, { message: 'Dealt with already.' }); },
    });
    const before = p.top().querySelector('[data-show="2"]');
    const keep = p.top().querySelector('[data-answer="keep"]');
    keep.focus();
    await p.press(keep);
    const after = p.top().querySelector('[data-show="2"]');
    return { drawnAnew: before !== after, focusThere: p.doc.activeElement === after, left: p.count('[data-mix]'), toasts: p.errors };
  },

  /* The two shows hold each other's same episodes: no file can move, and the server says why. */
  async mixedSwapped() {
    const swapped = aQuestion({
      move: { files: 0, bytes: 0, adds_show: false, copies: 0, stays: [{ reason: 'has_file', files: 24, text: 'Harbour Lights (2024) has a file of this episode already.' }] },
    });
    const p = await mixedPage(() => ({ shows: [swapped] }), {});
    return { offered: answers(p), words: p.top().querySelector('[data-mix]').textContent };
  },

  /* Refused as the files had changed: said on the card, which is read anew and answers by it. */
  async mixedChanged() {
    let shown = 'first';
    let refuse = true;
    const p = await mixedPage(() => ({ shows: [aQuestion({ shown })] }), {
      'POST /api/engine/mixed-shows/812': () => {
        if (!refuse) return { ok: true, others: [], shows: [], moves: [] };
        refuse = false;
        shown = 'second';
        return new APIError('changed', '', 409, null, { message: 'Other files than were shown; nothing was done.' });
      },
    });
    await p.press(p.top().querySelector('[data-answer="keep"]'));
    const said = p.text('[role="alert"]');
    await p.press(p.top().querySelector('[data-answer="keep"]'));
    return { said, toasts: p.errors, sent: p.calls.filter((c) => c[0] === 'POST').map((c) => c[2].shown) };
  },

  async mixedGone() {
    let there = true;
    const p = await mixedPage(() => ({ shows: there ? [aQuestion()] : [] }), {
      'POST /api/engine/mixed-shows/812': () => { there = false; return new APIError('not_found', '', 404, null, { message: 'Dealt with already.' }); },
    });
    await p.press(p.top().querySelector('[data-answer="keep"]'));
    return { toasts: p.errors, left: p.count('[data-mix]'), done: p.count('.stxl-done') };
  },

  /* A read while a season is open and a button has the focus. */
  async mixedReadAgain() {
    let moved = 9;
    let state = 'moving';
    const p = await mixedPage(() => ({ shows: [aQuestion({ series_id: 44, file_id: 900, reason: moved + ' looked at.' })], moves: [aMove(state, { moved, to_go: 21 - moved })] }), {
      'POST /api/engine/show-moves/4': () => { state = 'stopped'; return { ok: true, others: [], shows: [], moves: [aMove(state)] }; },
    });
    const card = () => p.top().querySelectorAll('[data-mix]')[1];
    await p.press(card().querySelector('[data-open="s1"]'));
    const stop = () => p.top().querySelector('[data-press="stop"]');
    stop().focus();
    moved = 12;
    await p.waited();
    const read = {
      progress: p.top().querySelector('progress').getAttribute('value'),
      open: card().querySelector('[data-open="s1"]').getAttribute('aria-expanded'),
      focus: p.doc.activeElement.getAttribute('data-press'),
      waits: p.waits(),
    };
    await p.press(stop());
    return { read, sent: p.calls[p.calls.length - 1], presses: p.top().querySelectorAll('[data-press]').map((b) => b.getAttribute('data-press')), waits: p.waits() };
  },

  async mixedStuck() {
    const text = 'It can’t be moved now: the other disk has too little room. mediaman tries again.';
    const p = await mixedPage(() => ({ moves: [aMove('moving', {
      moved: 20, left: 0, to_go: 2, waiting: { reason: 'room', text },
      stuck: ['Season 2: 7', 'Season 2: 8'].map((which) => ({ which, reason: 'room', text })), bare: ['Season 1: 11'],
    })] }), {});
    return { words: p.top().querySelector('[data-mix]').textContent, text };
  },

  /* A video that is over there, whose subtitles are not, has its own heading. */
  async mixedTrailing() {
    const beside = 'Subtitles or pictures can’t follow yet: permission denied. mediaman tries again.';
    const room = 'It can’t be moved now: the other disk has too little room. mediaman tries again.';
    const p = await mixedPage(() => ({ moves: [aMove('moving', {
      stuck: [{ which: 'Season 7: 1', reason: 'trailing', text: beside }, { which: 'Season 2: 7', reason: 'room', text: room }],
    })] }), {});
    return p.top().querySelectorAll('.stxl-left').map((n) => [n.querySelector('b').textContent, n.querySelector('small').textContent]);
  },

  /* Keep on the row of files being replaced takes that back: the card is read anew. */
  async mixedTakenBack() {
    const takeBack = async (cardBefore) => {
      let back = false;
      const row = { file_id: 901, title_id: 31, series_title: 'Harbour Lights (2005)', season_number: null, episode_number: null, episodes: 24, shown: 's',
        title: null, which: 'Season 1: 1–24', reason: 'Looking for the right ones.', asks: false };
      const p = await mixedPage(() => (back ? { shows: [aQuestion()] } : { others: [row], shows: cardBefore ? [aQuestion({ theirs: 0, replacing: 24 })] : [] }), {
        'POST /api/engine/other-shows/901': () => { back = true; return { ok: true, reason: '', looked_for: false, others: [] }; },
      });
      const button = p.top().querySelector('[data-settle="keep"]');
      button.focus();
      await p.press(button);
      return { card: p.top().querySelector('.stxl-count').textContent, said: p.toasts.map((t) => t.message), focus: p.doc.activeElement.getAttribute('data-mix') };
    };
    return { there: await takeBack(true), gone: await takeBack(false) };
  },

  /* Keep on the card of the only question, with a number in doubt above it. */
  async mixedKeptLast() {
    let kept = false;
    const p = await mixedPage(() => ({ episodes: [episode(2, 'Tidewater', 1, 4)], shows: kept ? [] : [aQuestion()] }), {
      'POST /api/engine/mixed-shows/812': () => { kept = true; return { ok: true, others: [], shows: [], moves: [] }; },
    });
    const button = p.top().querySelector('[data-k="keep"]');
    button.focus();
    const brought = [];
    const usual = Node.prototype.scrollIntoView;
    Node.prototype.scrollIntoView = function () { brought.push(this.getAttribute('data-show')); };
    await p.press(button);
    Node.prototype.scrollIntoView = usual;
    const on = p.doc.activeElement.getAttribute('data-show');
    return { on, inView: brought.includes(on) };
  },

  /* Keep on the only row under episodes to check: the card landed on is held in sight, though it
     is in sight at once, as the cards above it may yet grow and push it out. */
  async rowLandsHeld() {
    let rows = [{ file_id: 7, title_id: 31, film: true, series_title: 'Lantern (2019)', episodes: 1, shown: 's', title: null, reason: 'May be another.', asks: true }];
    const p = await page('settings/files/doubts', { doubts: { episodes: 1, shows: [], show_count: 1, other_files: 1, files_to_check: 1 } }, {
      'GET /api/engine/numbering-review': { episodes: [episode(2, 'Tidewater', 1, 4)], others: rows },
      'POST /api/engine/other-films/7': () => ({ ok: true, reason: '', looked_for: false, others: (rows = []) }),
    });
    const button = p.top().querySelector('[data-settle="keep"]');
    button.focus();
    const usual = { rect: Node.prototype.getBoundingClientRect, into: Node.prototype.scrollIntoView };
    const brought = [];
    Node.prototype.getBoundingClientRect = () => ({ top: 100, bottom: 140, height: 40, left: 0, right: 20, width: 20 });
    Node.prototype.scrollIntoView = function () { brought.push(this.getAttribute('data-show')); };
    await p.press(button);
    Node.prototype.getBoundingClientRect = usual.rect;
    Node.prototype.scrollIntoView = usual.into;
    const on = p.doc.activeElement.getAttribute('data-show');
    return { on, held: brought.includes(on) };
  },

  /* Keep on the only film's row, with a question about a show that has the film's number. */
  async filmLanding() {
    let rows = [{ file_id: 7, title_id: 31, film: true, series_title: 'Lantern (2019)', episodes: 1, shown: 's', title: null, reason: 'May be another.', asks: true }];
    const other = aQuestion({ series_id: 44, file_id: 900 });
    const p = await mixedPage(() => ({ others: rows, shows: [aQuestion(), other] }), {
      'POST /api/engine/other-films/7': () => ({ ok: true, reason: '', looked_for: false, others: (rows = []) }),
    });
    const button = p.top().querySelector('[data-settle="keep"]');
    button.focus();
    await p.press(button);
    return p.doc.activeElement.getAttribute('data-mix');
  },

  /* The second tap of a double tap, where the first brought another button under the finger. */
  async secondTaps() {
    // A tap as a browser tells of it: down, then the click that counts itself.
    const tap = async (p, el) => { fire(p.doc, el, 'pointerdown'); click(p.doc, el, { detail: 1 }); await settle(); };
    const usual = Node.prototype.getBoundingClientRect;
    const rect = (top) => ({ top, bottom: top + 40, height: 40, left: 0, right: 20, width: 20 });
    const clocked = (p) => { const clock = { now: 5000 }; p.ctx.performance = { now: () => clock.now }; return clock; };

    // Keep on the first of three rows: the next slides up into its place.
    const film = (id) => ({ file_id: id, title_id: id, film: true, series_title: 'Film ' + id, episodes: 1, shown: 's' + id, title: null, reason: 'May be another.', asks: true });
    let rows = [film(1), film(2), film(3)];
    const kept = (id) => () => ({ ok: true, reason: '', looked_for: false, others: (rows = rows.filter((x) => x.file_id !== id)) });
    let p = await page('settings/files/doubts', { doubts: { episodes: 0, shows: [], show_count: 0, other_files: 3, files_to_check: 3 } }, {
      'GET /api/engine/numbering-review': { episodes: [], others: rows },
      'POST /api/engine/other-films/1': kept(1), 'POST /api/engine/other-films/2': kept(2), 'POST /api/engine/other-films/3': kept(3),
    });
    let clock = clocked(p);
    const lines = () => p.top().querySelectorAll('[data-file]');
    Node.prototype.getBoundingClientRect = function () {
      const li = this.closest('[data-file]');
      return rect(li ? 100 + 80 * lines().indexOf(li) : 0);
    };
    const keep = (at) => lines()[at].querySelector('[data-settle="keep"]');
    await tap(p, keep(0));
    const on = p.doc.activeElement.tagName.toLowerCase();
    clock.now += 150;
    await tap(p, keep(0));
    const atOnce = p.calls.length;
    clock.now += 1000;
    await tap(p, keep(0));
    const row = { on, atOnce, later: p.calls.length };

    // Move on the question: its move's card, with Stop, takes its place.
    let moved = false;
    p = await mixedPage(() => (moved ? { moves: [aMove('moving')] } : { shows: [aQuestion()] }), {
      'POST /api/engine/mixed-shows/812': () => { moved = true; return { ok: true, others: [], shows: [], moves: [aMove('moving')] }; },
      // The stand-in leaves each button where it is, to be tapped again.
      'POST /api/engine/show-moves/4': { ok: true, others: [], shows: [], moves: [aMove('moving')] },
    });
    clock = clocked(p);
    Node.prototype.getBoundingClientRect = () => rect(100);
    await tap(p, p.top().querySelector('[data-answer="move"]'));
    clock.now += 150;
    await tap(p, p.top().querySelector('[data-press="stop"]'));
    const card = { atOnce: p.calls.length };
    clock.now += 1000;
    await tap(p, p.top().querySelector('[data-press="stop"]'));
    card.later = p.calls.length;

    // Keep on the only row of a show's files: its question comes back under the finger.
    let back = false;
    const show = { file_id: 901, title_id: 31, series_title: 'Harbour Lights (2005)', season_number: null, episode_number: null, episodes: 24, shown: 's',
      title: null, which: 'Season 1: 1–24', reason: 'Looking for the right ones.', asks: false };
    p = await mixedPage(() => (back ? { shows: [aQuestion()] } : { others: [show] }), {
      'POST /api/engine/other-shows/901': () => { back = true; return { ok: true, reason: '', looked_for: false, others: [] }; },
      'POST /api/engine/mixed-shows/812': () => ({ ok: true, others: [], shows: [aQuestion()], moves: [] }),
    });
    clock = clocked(p);
    await tap(p, p.top().querySelector('[data-settle="keep"]'));
    clock.now += 150;
    await tap(p, p.top().querySelector('[data-k="keep"]'));
    const question = { atOnce: p.calls.length };
    clock.now += 1000;
    await tap(p, p.top().querySelector('[data-k="keep"]'));
    question.later = p.calls.length;

    // Show more: the first of the new rows comes where that button was.
    const many = Array.from({ length: 14 }, (_, i) => film(i + 1));
    p = await page('settings/files/doubts', { doubts: { episodes: 0, shows: [], show_count: 0, other_files: 14, files_to_check: 14 } }, {
      'GET /api/engine/numbering-review': { episodes: [], others: many },
      'POST /api/engine/other-films/13': { ok: true, others: many },
    });
    clock = clocked(p);
    Node.prototype.getBoundingClientRect = () => rect(100);
    await tap(p, p.button('Show 2 more'));
    clock.now += 150;
    await tap(p, keep(12));
    const more = { atOnce: p.calls.length };
    clock.now += 1000;
    await tap(p, keep(12));
    more.later = p.calls.length;

    // A press refused because the list had changed: it is drawn anew, another row in the first's place.
    let held = [film(1), film(2)];
    p = await page('settings/files/doubts', { doubts: { episodes: 0, shows: [], show_count: 0, other_files: 2, files_to_check: 2 } }, {
      'GET /api/engine/numbering-review': () => ({ episodes: [], others: held }),
      'POST /api/engine/other-films/1': () => { held = [film(2)]; return new APIError('changed', '', 409, null, { message: 'The list had changed.' }); },
      'POST /api/engine/other-films/2': () => ({ ok: true, others: held }),
    });
    clock = clocked(p);
    Node.prototype.getBoundingClientRect = function () {
      const li = this.closest('[data-file]');
      return rect(li ? 100 + 80 * lines().indexOf(li) : 0);
    };
    await tap(p, keep(0));
    clock.now += 150;
    await tap(p, keep(0));
    const changed = { atOnce: p.calls.length };
    clock.now += 1000;
    await tap(p, keep(0));
    changed.later = p.calls.length;

    Node.prototype.getBoundingClientRect = usual;
    return { row, card, question, more, changed };
  },

  /* A card adds up to the show's files: those of another question have a line of their own. */
  async mixedElsewhere() {
    const season = { season: 1, name: 'Season 1', files: 5, ours: 0, theirs: 0, untold: 1, kept: 0, replacing: 0, elsewhere: 4,
      ours_which: '', theirs_which: '', untold_which: '1', why: [] };
    const p = await mixedPage(() => ({ shows: [aQuestion({ files: 5, ours: 0, theirs: 0, untold: 1, elsewhere: 4, seasons: [season] })] }));
    const card = p.top().querySelector('[data-mix]');
    return { counts: card.querySelectorAll('li').map((li) => li.textContent), card: card.textContent };
  },

  /* Keep on a card settles it for good: three quick taps on the last of two settle one of them. */
  async quickTaps() {
    const run = async (gap, taps) => {
    let left = [aQuestion(), aQuestion({ series_id: 44, file_id: 900, title: 'Copper Tide (1998)' })];
    const kept = (id) => () => ({ ok: true, others: [], shows: (left = left.filter((q) => q.file_id !== id)), moves: [] });
    const p = await mixedPage(() => ({ shows: left }), {
      'POST /api/engine/mixed-shows/900': kept(900), 'POST /api/engine/mixed-shows/812': kept(812),
    });
    const clock = { now: 5000 };
    p.ctx.performance = { now: () => clock.now };
    // The cards stand on the foot of the view: with the last gone, the one above comes down to its place.
    const usual = Node.prototype.getBoundingClientRect;
    Node.prototype.getBoundingClientRect = function () {
      const cards = [...p.top().querySelectorAll('[data-mix]')];
      const at = cards.indexOf(this.closest('[data-mix]'));
      const top = at < 0 ? 0 : 500 - 100 * (cards.length - at);
      return { top, bottom: top + 40, height: 40, left: 0, right: 20, width: 20 };
    };
    const posts = () => p.calls.filter((c) => c[0] === 'POST').length;
    const tap = async () => {
      const keep = p.top().querySelectorAll('[data-k="keep"]').pop();
      if (!keep) return;
      fire(p.doc, keep, 'pointerdown');
      click(p.doc, keep, { detail: 1 });
      await settle();
    };
    await tap();
    for (let i = 1; i < taps; i += 1) {
      clock.now += gap;
      await tap();
    }
    const atOnce = posts();
    clock.now += 700;
    await tap();
    Node.prototype.getBoundingClientRect = usual;
    return { atOnce, later: posts() };
    };
    return { three: await run(150, 3), four: await run(150, 4), slower: await run(250, 3) };
  },

  /* After Move, where on the screen the move's card is, as the question stood in a view scrolled to 900. */
  async mixedMoveSpot() {
    const spot = async (questionTop) => {
      let answered = false;
      const p = await mixedPage(() => (answered ? { moves: [aMove('moving')] } : { shows: [aQuestion()] }), {
        'POST /api/engine/mixed-shows/812': () => { answered = true; return { ok: true, others: [], shows: [], moves: [aMove('moving')] }; },
      });
      const scroller = p.top().closest('.stx__body');
      const usual = Node.prototype.getBoundingClientRect;
      const rect = (top, height) => ({ top, bottom: top + height, height, left: 0, right: 20, width: 20 });
      scroller.scrollTop = 900;
      // Once the question has gone there is only 100 left to scroll by.
      Object.assign(scroller, { scrollHeight: 1800, clientHeight: 800 });
      // The question is tall; the move's card is drawn at 1300 down the content, far from it.
      Node.prototype.getBoundingClientRect = function () {
        const key = this.getAttribute('data-mix') || '';
        if (key === 'm|4') return rect(1300 - scroller.scrollTop, 200);
        return key ? rect(questionTop, 900) : rect(0, 800);
      };
      // A tap on an iPhone leaves the focus where it was: not on the button.
      await p.press(p.top().querySelector('[data-answer="move"]'));
      Node.prototype.getBoundingClientRect = usual;
      return { card: 1300 - scroller.scrollTop, scroll: scroller.scrollTop, room: p.top().querySelector('[data-others]').style.paddingBottom || '' };
    };
    return { inSight: await spot(120), beganAbove: await spot(-300), scrolledPast: await spot(-1000) };
  },

  /* The row a person is on stays put where the card above it grows as it is read anew. */
  async rowStays() {
    let kept = false;
    const row = (id) => ({ file_id: id, title_id: 31, series_title: 'Harbour Lights (2005)', season_number: 1, episode_number: id - 900, episodes: 1, shown: 's' + id,
      title: null, reason: 'Looking for the right one.', asks: false });
    const p = await mixedPage(() => ({ others: kept ? [row(902), row(903)] : [row(901), row(902), row(903)], shows: [aQuestion(kept ? { replacing: 2 } : { replacing: 3 })] }), {
      'POST /api/engine/other-shows/901': () => { kept = true; return { ok: true, reason: '', looked_for: false, others: [row(902), row(903)] }; },
    });
    const scroller = p.top().closest('.stx__body');
    const usual = Node.prototype.getBoundingClientRect;
    const rect = (top, height) => ({ top, bottom: top + height, height, left: 0, right: 20, width: 20 });
    scroller.scrollTop = 900;
    // The card is in sight above the rows, and 160 taller once it offers more.
    const grown = () => (p.top().querySelector('.stxl-count').textContent.includes('Being replaced2') ? 160 : 0);
    Node.prototype.getBoundingClientRect = function () {
      if (this.getAttribute('data-mix')) return rect(1000 - scroller.scrollTop, 300 + grown());
      const file = this.getAttribute('data-file');
      if (file) return rect(1300 + grown() + (file.endsWith('903') ? 60 : 0) - scroller.scrollTop, 60);
      return rect(0, 800);
    };
    const button = p.top().querySelector('[data-settle="keep"]');
    button.focus();
    await p.press(button);
    const on = p.doc.activeElement;
    const got = { on: on.getAttribute('data-file'), top: on.getBoundingClientRect().top };
    Node.prototype.getBoundingClientRect = usual;
    return got;
  },

  /* Only some of the other show's episodes are wanted. */
  async mixedPartial() {
    const p = await mixedPage(() => ({ shows: [aQuestion({
      replace: { theirs: { files: 24, downloads: 14, bytes: 9e9 }, untold: { files: 0, downloads: 0, bytes: 0 }, may_remove: false },
    })] }), {
      'POST /api/engine/mixed-shows/812': { ok: true, others: [], shows: [], moves: [] },
    });
    const asked = [];
    p.feedback.confirm = (how) => { asked.push(how); return Promise.resolve(true); };
    const replace = p.top().querySelector('[data-k="replace"]');
    const before = { button: replace.textContent, words: replace.closest('.stxl-ans').textContent };
    await p.press(replace);
    return Object.assign(before, { title: asked[0].title, said: asked[0].body, confirm: asked[0].confirmLabel, toast: p.toasts.map((t) => t.message) });
  },

  /* Files that are filed under another number where they go, said before Move is pressed. */
  async mixedGoesIn() {
    const q = aQuestion();
    q.seasons[0].goes_in_as = [{ which: '10', as: 'episode 4' }, { which: '11 and 12', as: 'episodes 1 and 2 of Season 2' }];
    const p = await mixedPage(() => ({ shows: [q, aQuestion({ series_id: 32, file_id: 813 })] }), {});
    const [renumbered, plain] = p.top().querySelectorAll('[data-mix]');
    const read = (card) => ({
      move: card.querySelector('.stxl-ans').textContent,
      line: card.querySelector('[data-open="s1"]').textContent,
      season: card.querySelector('.stxl-season').textContent,
    });
    return { renumbered: read(renumbered), plain: read(plain) };
  },

  /* Nothing is surely the other show's: the doubtful files are answered by their own row alone. */
  async mixedDoubtfulOnly() {
    const p = await mixedPage(() => ({ shows: [aQuestion({
      theirs: 0, move: null,
      replace: { theirs: { files: 0, downloads: 0, bytes: 0 }, untold: { files: 3, downloads: 3, bytes: 3e9 }, may_remove: false },
      keep: { files: 3 },
    })] }), {
      'POST /api/engine/mixed-shows/812': { ok: true, others: [], shows: [], moves: [] },
    });
    const asked = [];
    p.feedback.confirm = (how) => { asked.push(how); return Promise.resolve(true); };
    const offered = p.top().querySelectorAll('[data-answer]').map((b) => b.getAttribute('data-answer') + ' ' + b.getAttribute('data-of'));
    await p.press(p.top().querySelector('[data-k="replace-untold"]'));
    return { offered, title: asked[0].title, sent: p.calls[p.calls.length - 1][2] };
  },

  /* The files of a show in languages nobody asked for: the first yes is backed out of. */
  async dubs() {
    const row = (more) => ({ file_id: 5, title_id: 31, series_title: 'Harbour Lights (2005)', season_number: null, episode_number: null, episodes: 25, shown: 'digest',
      title: null, which: 'Season 1: 1–25', reason: 'These 25 files are in Danish.', asks: true, dubbed: { files: 25, downloads: 24, bytes: 30e9 }, ...more });
    let rows = [row(), row({ file_id: 6, title_id: 32, dubbed: { files: 1, downloads: 0, bytes: 0 }, episodes: 1, season_number: 1, episode_number: 2, which: '' })];
    const p = await mixedPage(() => ({ others: rows }), {
      'POST /api/engine/other-shows/5': (body) => ({ ok: true, reason: '', looked_for: true, others: (rows = body.replace ? [row({ asks: false, episodes: 24 }), rows[1]] : [row(), rows[1]]) }),
      'POST /api/engine/other-shows/6': () => ({ ok: true, reason: '', looked_for: false, others: (rows = rows.slice(0, 1)) }),
    });
    const asked = [];
    let yes = false;
    p.feedback.confirm = (how) => { asked.push(how); return Promise.resolve(yes); };
    const lines = () => p.top().querySelectorAll('.stxl-file');
    const buttons = () => lines().map((li) => li.querySelectorAll('button').map((b) => b.textContent));
    const out = { buttons: buttons(), headings: p.text('h2').concat(p.text('h3')) };
    const replace = () => p.press(lines()[0].querySelector('[data-settle="replace"]'));
    await replace();
    out.backedOut = p.calls.length;
    yes = true;
    await replace();
    out.asked = asked[1];
    out.sent = p.calls[0];
    out.replacing = buttons()[0];
    await p.press(lines()[0].querySelector('[data-settle="keep"]'));
    await p.press(lines()[1].querySelector('[data-settle="keep"]'));
    out.confirms = asked.length;
    out.said = p.toasts.map((t) => t.message);
    return out;
  },

  async mixedMoved() {
    const lacks = { episodes: 22, which: 'Season 1: 10–12; Season 2: 1–19', not_wanted: 22, bytes: 16.5e9 };
    const left = ['Season 2: 4', 'Season 2: 9'].map((which) => ({ which, reason: 'no_episode', text: 'The other show has no such episode.' }));
    const p = await mixedPage(() => ({ moves: [aMove('moved', { moved: 20, left: 2, to_go: 0, left_files: left, lacks, presses: ['move_back', 'get_missing', 'close'] })] }), {});
    return {
      presses: p.top().querySelectorAll('[data-press]').map((b) => b.getAttribute('data-press')),
      words: p.top().querySelector('[data-mix]').textContent, waits: p.waits(), nav: p.nav(),
    };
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
