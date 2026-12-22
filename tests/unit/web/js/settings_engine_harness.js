// Runs the Quality profiles and Media management sections' scripts against the small fake DOM
// and prints one scenario's outcome as JSON. Usage: node settings_engine_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

Object.defineProperty(Node.prototype, 'dataset', {
  get() {
    return new Proxy({}, {
      get: (_, k) => { const v = this.getAttribute('data-' + k); return v === null ? undefined : v; },
      set: (_, k, v) => { this.setAttribute('data-' + k, v); return true; },
    });
  },
});
Node.prototype.replaceChildren = function (...kids) { this.textContent = ''; kids.forEach((k) => this.appendChild(k)); };

const PROFILE = {
  id: 1, name: 'HD for TV', kind: 'tv', min_quality: 'HDTV-720p', cutoff_quality: 'WEBDL-1080p',
  max_quality: 'Bluray-1080p', upgrades_allowed: true, upgrade_revisions: true, dolby_vision_allowed: true,
  preferred_language: null, prefer_original_language: false, refuse_without_preferred: false,
  refused_terms: [], min_mb_per_min: null, max_mb_per_min: null,
};
const EPISODE = {
  episode_id: 7, series_id: 3, series_title: 'Example Show', season_number: 1, episode_number: 2,
  title: 'Pilot', source_season: 1, source_episode: 3, has_file: false, reason: 'The source numbers it otherwise.',
};

async function page(answers) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { class: 'setg-pg' },
    ['div', { id: 'engm-profile-list' }], ['div', { id: 'engm-library-list' }],
    ['div', { id: 'engm-root-list' }], ['div', { id: 'engm-mapping-list' }],
    ['div', { id: 'engm-naming' }], ['div', { id: 'engm-review-list' }],
    ['div', { id: 'engm-others-card' }, ['div', { id: 'engm-others-list' }]]]));
  const heard = [];
  doc.addEventListener = (type, fn) => { if (type === 'mm:you-shown') heard.push(fn); };
  const calls = [];
  const call = (method) => (url, body) => {
    calls.push([method, url].concat(body === undefined ? [] : [body]));
    const answer = answers[method + ' ' + url];
    return typeof answer === 'function' ? answer() : Promise.resolve(answer);
  };
  const said = [];
  const reauthed = [];
  const ctx = {
    document: doc, console, Promise, setTimeout: (f, ms) => { if (!ms) f(); },
    matchMedia: () => ({ matches: true }),
    MM: {
      api: { get: call('GET'), post: call('POST'), put: call('PUT'), delete: call('DELETE'),
        messageOf: (e, words) => (e.data && e.data.message) || words },
      reauth: { run: (fn) => { reauthed.push(1); return answers.cancelReauth ? Promise.reject({ error: 'reauth_cancelled' }) : fn(); } },
      dom: { focusStillIn: () => false, icon: (name) => build(doc, ['svg', { class: name }]) },
      settings: { rows: { enter() {}, reveal() {}, isOpen: () => false,
        leave: (row, o) => { row.remove(); if (o && o.done) o.done(); } } },
    },
    UIFeedback: { success: (m) => said.push(m) },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const stubs = ctx.MM.dom;
  vm.runInContext(fs.readFileSync(path.join(JS, 'core', 'dom.js'), 'utf8'), ctx);
  Object.assign(ctx.MM.dom, stubs);
  const rowStubs = ctx.MM.settings.rows;
  vm.runInContext(fs.readFileSync(path.join(JS, 'settings', 'rows.js'), 'utf8'), ctx);
  Object.assign(ctx.MM.settings.rows, rowStubs);
  vm.runInContext(fs.readFileSync(path.join(JS, 'settings', 'engine_profiles.js'), 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'settings', 'engine_media.js'), 'utf8'), ctx);
  const within = (root, words) => root.querySelectorAll('button').find((b) => b.textContent === words || b.getAttribute('title') === words);
  return {
    doc, calls, said, reauthed, MM: ctx.MM, ctx,
    load: (file) => vm.runInContext(fs.readFileSync(path.join(JS, 'settings', file), 'utf8'), ctx),
    shown: async (view) => { heard.forEach((f) => f({ detail: { group: 'settings', view } })); await settle(); },
    press: async (root, words) => { click(doc, within(root, words)); await settle(); },
  };
}

async function openShow(p) {
  click(p.doc, p.doc.querySelector('#engm-review-list .engm-show-btn'));
  await settle();
}

const refused = (error, message) => () => Promise.reject({ error, data: { message } });

// WEBRip and WEBDL of a resolution share a tier, as the server ranks them.
const RANKS = { 'HDTV-720p': 0, 'WEBRip-1080p': 1, 'WEBDL-1080p': 1, 'Bluray-1080p': 2, 'Bluray-2160p': 3 };

const BASE = {
  'GET /api/engine/profiles': {
    profiles: [PROFILE],
    qualities: { movie: ['DVD', 'Bluray-1080p'], tv: ['HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p'] },
    quality_ranks: { movie: { DVD: 0, 'Bluray-1080p': 1 }, tv: RANKS },
  },
  'GET /api/engine/libraries': { libraries: [], plex_available: true },
  'GET /api/engine/roots': { roots: [] },
  'GET /api/engine/path-mappings': { mappings: [] },
  'GET /api/engine/clients': { clients: [] },
  'GET /api/engine/naming': { episode: { format: 'f', multi_episode: 'm', specials_folder: 'Specials', example: 'e' }, movie: { format: 'f', example: 'e' } },
};


const scenarios = {
  async clearExpiry() {
    const indexer = { id: 4, name: 'Example', base_url: 'https://indexer.example', api_path: '/api',
      categories: [], priority: 25, enabled: true, expires_on: '2028-01-03', expires_in: 100 };
    const p = await page({ 'GET /api/engine/indexers': { indexers: [indexer] } });
    ['indexer-list', 'btn-add-indexer', 'indexer-add-fold'].forEach((id) => {
      p.doc.body.appendChild(build(p.doc, ['div', { id }]));
    });
    p.MM.settings.rows.openInView = () => {};
    p.ctx.Event = function (type) { this.type = type; };
    Node.prototype.dispatchEvent = function (e) { fire(p.doc, this, e.type); };
    p.load('engine_indexers.js');
    await p.shown('settings/indexers');
    click(p.doc, p.doc.querySelector('.eng-edit'));
    const date = p.doc.querySelectorAll('input').find((i) => i.type === 'date');
    await p.press(p.doc.querySelector('.eng-date'), 'Clear');
    return { value: date.value, dateFocused: p.doc.activeElement === date,
      heldInForm: p.doc.activeElement === p.doc.querySelector('.eng-date') };
  },

  async bodies() {
    const p = await page({});
    const P = p.MM.settings.engineProfiles, M = p.MM.settings.engineMedia;
    const form = {
      name: '  HD  ', kind: 'tv', min_quality: 'HDTV-720p', cutoff_quality: 'WEBDL-1080p', max_quality: 'Bluray-1080p',
      upgrades_allowed: true, dolby_vision_allowed: false, preferred_language: '',
      refused_terms: ['cam', ' CAM ', '', 'hdcam'], min_mb_per_min: '', max_mb_per_min: '',
    };
    const profiles = [{ id: 1, kind: 'tv' }, { id: 2, kind: 'movie' }];
    const roots = [{ id: 5, kind: 'anime' }, { id: 6, kind: 'movie' }];
    return {
      added: P.profileBody(form, true),
      edited: P.profileBody(form, false),
      nameless: P.profileBody({ ...form, name: ' ' }, true),
      sizes: P.profileBody({ ...form, min_mb_per_min: '40', max_mb_per_min: '10' }, true),
      badSize: P.profileBody({ ...form, max_mb_per_min: '-1' }, true),
      minAboveMax: P.profileBody({ ...form, min_quality: 'Bluray-1080p', max_quality: 'HDTV-720p' }, true, RANKS),
      cutoffAbove: P.profileBody({ ...form, cutoff_quality: 'Bluray-2160p' }, true, RANKS),
      upgradesOff: P.profileBody({ ...form, upgrades_allowed: false, min_quality: 'Bluray-1080p', cutoff_quality: 'HDTV-720p', max_quality: 'Bluray-2160p' }, true, RANKS),
      sameTier: P.profileBody({ ...form, min_quality: 'WEBRip-1080p', cutoff_quality: 'WEBDL-1080p', max_quality: 'WEBDL-1080p' }, true, RANKS),
      oneTier: P.profileBody({ ...form, min_quality: 'WEBDL-1080p', cutoff_quality: 'WEBRip-1080p', max_quality: 'WEBRip-1080p' }, true, RANKS),
      chosen: [
        P.profileChoice({}, [{ id: 1 }, { id: 2, default: true }], null),
        P.profileChoice({ kind: 'tv' }, [{ id: 2, default: true }], null),
        P.profileChoice({}, [{ id: 3, default: true }], '2'),
        P.profileChoice({}, [{ id: 3, default: true }], ''),
      ],
      animeLib: P.libraryBody({ kind: 'anime', profile_id: '1', root_folder_id: '5', series_type_default: 'anime', monitor_new: 'future' }, profiles, roots),
      misfit: P.libraryBody({ kind: 'movie', profile_id: '1', root_folder_id: '5', series_type_default: 'anime', monitor_new: 'future' }, profiles, roots),
      acceptSource: M.acceptBody(EPISODE),
      acceptHere: M.acceptBody({ ...EPISODE, source_season: null, source_episode: null }),
      moveTo: M.acceptBody(EPISODE, '0', '4'),
      moveHalf: M.acceptBody(EPISODE, '2', ''),
      moveZero: M.acceptBody(EPISODE, '2', '0'),
    };
  },
  async refusedDelete() {
    const p = await page({ ...BASE, 'DELETE /api/engine/profiles/1': refused('in_use', 'A library or a title still uses this profile.') });
    await p.shown('settings/profiles');
    const li = p.doc.querySelector('.tv-li');
    await p.press(li, 'Delete');
    await p.press(li, 'Delete profile');
    return {
      asked: p.calls.map((c) => c.slice(0, 2).join(' ')),
      rows: p.doc.querySelectorAll('#engm-profile-list .tv-li').length,
      said: li.querySelector('.tv-sure .tv-err').textContent,
    };
  },
  async twoAsks() {
    const second = { ...PROFILE, id: 2, name: 'Other' };
    const p = await page({ ...BASE, 'GET /api/engine/profiles': { ...BASE['GET /api/engine/profiles'], profiles: [PROFILE, second] },
      'GET /api/engine/roots': { roots: [{ id: 5, kind: 'tv', path: '/data/tv', exists: true }, { id: 6, kind: 'movie', path: '/data/film', exists: true }] },
      'GET /api/engine/numbering-review': { episodes: [] } });
    await p.shown('settings/profiles');
    await p.shown('settings/media');
    const out = {};
    for (const [key, sel, words] of [['profiles', '#engm-profile-list .tv-li', 'Delete'], ['roots', '#engm-root-list .tv-li', 'Remove']]) {
      const [a, b] = p.doc.querySelectorAll(sel);
      await p.press(a, words);
      await p.press(b, words);
      out[key] = { all: p.doc.querySelectorAll('.tv-sure').length, inSecond: b.querySelectorAll('.tv-sure').length };
      await p.press(b, 'Cancel');
    }
    return out;
  },
  async librariesDown() {
    const p = await page({ ...BASE, 'GET /api/engine/libraries': () => Promise.reject({ error: 'x' }) });
    await p.shown('settings/profiles');
    return p.doc.querySelector('#engm-library-list').querySelectorAll('button').map((b) => b.textContent);
  },
  async library() {
    const lib = (title) => ({ plex_library_id: '1', title, type: 'show', settings: { kind: 'tv', profile_id: 1, root_folder_id: 5, monitor_new: 'future' } });
    const p = await page({ ...BASE, 'GET /api/engine/libraries': { libraries: [lib('TV'), lib('Kids shows')], plex_available: true },
      'GET /api/engine/roots': { roots: [{ id: 5, kind: 'tv', path: '/data/tv', exists: true }] } });
    await p.shown('settings/profiles');
    return p.doc.querySelectorAll('#engm-library-list .engm-sum').map((e) => e.textContent);
  },
  async refusedStart() {
    const p = await page({ 'POST /api/engine/test-run': (() => {
      let n = 0;
      return () => (n++ ? Promise.reject({ status: 422, error: 'not_ready', data: { error: 'not_ready', message: 'No download client is on.' } })
        : Promise.resolve({ run: { run_id: 'a', running: false, steps: [{ name: 'Find a release', state: 'ok', text: '' }] } }));
    })() });
    p.doc.body.appendChild(build(p.doc, ['form', { id: 'engine-test-form' },
      ['input', { id: 'engine-test-title' }], ['div', { 'data-eng-seg': 'kind' }, ['button', { class: 'eng-seg-b', 'data-value': 'tv', 'aria-checked': 'true' }]],
      ['div', { 'data-eng-seg': 'days' }, ['button', { class: 'eng-seg-b', 'data-value': '7', 'aria-checked': 'true' }]],
      ['button', { id: 'btn-engine-prev' }], ['button', { id: 'btn-engine-next' }],
      ['button', { id: 'btn-engine-test' }, 'Run test'], ['div', { id: 'engine-test-why' }], ['ol', { id: 'engine-test-steps', hidden: '' }]]));
    p.load('engine_test.js');
    const input = p.doc.getElementById('engine-test-title');
    input.value = 'Example Show';
    const steps = p.doc.getElementById('engine-test-steps');
    await p.press(p.doc, 'Run test');
    const before = steps.children.length;
    await p.press(p.doc, 'Run test');
    return { before, after: steps.children.length, hidden: steps.hidden, said: p.doc.getElementById('engine-test-why').textContent };
  },
  async heldDownloads() {
    const p = await page({ 'GET /api/engine/health': { problems: [], held: [
      { title: 'Example Show', episodes: ['S06E01', 'S06E04', 'S06E05', 'S06E06', 'S06E07'], reason: 'no room' },
      { title: 'Another Show', episodes: ['S01E01', 'S01E02'], reason: 'no room' },
      { title: 'Example Film', episodes: [], reason: 'no folder' }] },
      // The shadow check beside it is not what is looked at: it never answers.
      'GET /api/engine/shadow?days=7&page=1&per_page=20': () => new Promise(() => {}) });
    p.doc.body.appendChild(build(p.doc, ['form', { id: 'engine-test-form' },
      ['div', { 'data-eng-seg': 'kind' }], ['div', { 'data-eng-seg': 'days' }],
      ['div', { id: 'engine-health' }], ['div', { id: 'engine-arrs' }], ['div', { id: 'engine-verdicts' }], ['div', { id: 'engine-shadow' }],
      ['button', { id: 'btn-engine-prev' }], ['button', { id: 'btn-engine-next' }], ['button', { id: 'btn-engine-test' }]]));
    p.load('engine_test.js');
    await p.shown('settings/engine');
    const box = p.doc.getElementById('engine-health');
    return { lines: box.querySelectorAll('.eng-check-txt').map((e) => e.textContent), link: box.querySelector('a').getAttribute('href') };
  },
  async removeMapping() {
    const mapping = { id: 3, client_id: 1, remote_prefix: '/dl', local_prefix: '/data/dl' };
    const p = await page({ ...BASE, 'GET /api/engine/numbering-review': { episodes: [] }, 'GET /api/engine/path-mappings': { mappings: [mapping] }, 'DELETE /api/engine/path-mappings/3': { ok: true } });
    await p.shown('settings/media');
    const li = p.doc.querySelector('#engm-mapping-list .tv-li');
    await p.press(li, 'Remove');
    await p.press(li, 'Remove mapping');
    return { reauthed: p.reauthed.length, asked: p.calls.map((c) => c.slice(0, 2).join(' ')) };
  },
  async removeMappingCancelled() {
    const mapping = { id: 3, client_id: 1, remote_prefix: '/dl', local_prefix: '/data/dl' };
    const p = await page({ ...BASE, cancelReauth: true, 'GET /api/engine/numbering-review': { episodes: [] }, 'GET /api/engine/path-mappings': { mappings: [mapping] } });
    await p.shown('settings/media');
    const li = p.doc.querySelector('#engm-mapping-list .tv-li');
    await p.press(li, 'Remove');
    await p.press(li, 'Remove mapping');
    return {
      deleted: p.calls.some((c) => c[0] === 'DELETE'),
      rows: p.doc.querySelectorAll('#engm-mapping-list .tv-li').length,
      said: li.querySelector('.tv-sure .tv-err').textContent,
    };
  },
  async acceptSource() {
    const p = await page({ ...BASE, 'GET /api/engine/numbering-review': { episodes: [EPISODE] }, 'POST /api/engine/numbering-review/7/accept': { ok: true } });
    await p.shown('settings/media');
    await openShow(p);
    await p.press(p.doc.querySelector('#engm-review-list'), 'Use S01E03');
    return {
      posted: p.calls.filter((c) => c[0] === 'POST'),
      left: p.doc.querySelectorAll('#engm-review-list .engm-ep').length,
    };
  },
  async reviewReasons() {
    const named = { ...EPISODE, reason: 'The source numbers this filed episode S01E03.' };
    const silent = { ...EPISODE, episode_id: 8, reason: 'The sources number this episode differently.' };
    const p = await page({ ...BASE, 'GET /api/engine/numbering-review': { episodes: [named, silent] } });
    await p.shown('settings/media');
    await openShow(p);
    return p.doc.querySelectorAll('#engm-review-list .engm-reason').map((e) => e.textContent);
  },
  async reviewParts() {
    const episodes = [];
    for (let i = 1; i <= 25; i++) episodes.push({ ...EPISODE, episode_id: i, episode_number: i });
    const p = await page({ ...BASE, 'GET /api/engine/numbering-review': { episodes } });
    await p.shown('settings/media');
    const list = p.doc.querySelector('#engm-review-list');
    const folded = list.querySelectorAll('.engm-ep').length;
    await openShow(p);
    const first = list.querySelectorAll('.engm-ep').length;
    await p.press(list, 'Show 5 more');
    return { shows: list.querySelectorAll('.engm-show').length, folded, first, all: list.querySelectorAll('.engm-ep').length };
  },
  async keepAll() {
    const episodes = [EPISODE, { ...EPISODE, episode_id: 8, episode_number: 4 }];
    const p = await page({ ...BASE, 'GET /api/engine/numbering-review': { episodes },
      'POST /api/engine/numbering-review/series/3/keep': { kept: [7], left: 1 } });
    await p.shown('settings/media');
    const list = p.doc.querySelector('#engm-review-list');
    const folded = list.querySelectorAll('button').some((b) => b.textContent === 'Keep all as they are');
    await openShow(p);
    await p.press(list, 'Keep all as they are');
    return {
      folded,
      posted: p.calls.filter((c) => c[0] === 'POST'),
      rows: list.querySelectorAll('.engm-ep').length,
      said: list.querySelector('.engm-show-err').textContent,
    };
  },
  async mappingWords() {
    const p = await page({ ...BASE, 'GET /api/engine/numbering-review': { episodes: [] },
      'GET /api/engine/path-mappings': { mappings: [{ id: 3, client_id: 1, remote_prefix: '/dl', local_prefix: '/data/dl' }] },
      'DELETE /api/engine/path-mappings/3': { ok: true } });
    const seen = [];
    p.MM.reauth.run = (fn, words) => { seen.push(words); return fn(); };
    await p.shown('settings/media');
    const li = p.doc.querySelector('#engm-mapping-list .tv-li');
    await p.press(li, 'Remove');
    await p.press(li, 'Remove mapping');
    return { seen, icon: li.querySelector('.tv-ico svg').getAttribute('class') };
  },
  async keep() {
    const p = await page({ ...BASE, 'GET /api/engine/numbering-review': { episodes: [EPISODE] }, 'POST /api/engine/numbering-review/7/accept': { ok: true } });
    await p.shown('settings/media');
    await openShow(p);
    await p.press(p.doc.querySelector('#engm-review-list'), 'Keep');
    return { posted: p.calls.filter((c) => c[0] === 'POST') };
  },
  async otherShows() {
    const file = (id, asks) => ({ file_id: id, series_title: 'Example Show', season_number: 1, episode_number: id,
      title: 'Pilot', reason: 'This is Example Show (2024), not Example Show.', asks });
    const p = await page({ ...BASE, 'GET /api/engine/numbering-review': { episodes: [], others: [file(1, false), file(2, true)] },
      'POST /api/engine/other-shows/1': { ok: true }, 'POST /api/engine/other-shows/2': { ok: true } });
    await p.shown('settings/media');
    const list = p.doc.querySelector('#engm-others-list');
    const buttons = () => list.querySelectorAll('.engm-ep').map((li) => li.querySelectorAll('button').map((b) => b.textContent));
    const before = buttons();
    await p.press(list, 'Replace');
    const after = buttons();
    await p.press(list, 'Keep');
    return { before, after, left: list.querySelectorAll('.engm-ep').length, posted: p.calls.filter((c) => c[0] === 'POST') };
  },
  async takenNumber() {
    const p = await page({ ...BASE, 'GET /api/engine/numbering-review': { episodes: [EPISODE] },
      'POST /api/engine/numbering-review/7/accept': refused('numbering_taken', 'episode 9 already holds S1E3') });
    await p.shown('settings/media');
    const list = p.doc.querySelector('#engm-review-list');
    await openShow(p);
    await p.press(list, 'Use S01E03');
    return { rows: list.querySelectorAll('.engm-ep').length, said: list.querySelector('.engm-ep > .tv-err').textContent };
  },
};

scenarios[process.argv[2]]().then((out) => { process.stdout.write(JSON.stringify(out)); });
