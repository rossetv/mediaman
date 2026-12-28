// Runs the whole Libraries page of the panel with the real MM.save, controls, places and disks
// against a made-up server. Usage: node panel_libraries_page_harness.js <scenario> [json]
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node } = require('./fake_dom.js');
const { world, run, clone } = require('./panel_shared_world.js');

Object.defineProperty(Node.prototype, 'options', { get() { return this.querySelectorAll('option'); } });

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const q = (name, tier) => ({ name, tier, mb_min: [6, 14] });
const LADDER = [q('SDTV', 1), q('DVD', 3), q('HDTV-720p', 6), q('WEBDL-720p', 8), q('Bluray-720p', 9), q('WEBDL-1080p', 10),
  q('Bluray-1080p', 11), q('Remux-1080p', 12), q('WEBDL-2160p', 14), q('Bluray-2160p', 15), q('Remux-2160p', 16)];

// Every finer rule set to something nobody gets by default.
const CUSTOM = {
  kind: 'movie', min_quality: 'DVD', cutoff_quality: 'WEBDL-1080p', max_quality: 'Remux-2160p', upgrades_allowed: false,
  upgrade_revisions: false, dolby_vision_allowed: false, preferred_language: 'de', prefer_original_language: false,
  refuse_without_preferred: true, refused_terms: ['hardsub', 'cam'], min_mb_per_min: 3.5, max_mb_per_min: 90,
};
const rules = (id, more) => ({ id, name: 'Rules ' + id, own_of: null, libraries: [], titles: [], for_titles: false, ...CUSTOM, ...more });
const entry = (id, profile_id, more) => ({ plex_library_id: id, kind: 'movie', profile_id, root_folder_id: 1,
  series_type_default: 'standard', monitor_new: 'all', takes_requests: true, ...more });
const root = (more) => ({ id: 1, kind: 'movie', path: '/media/films', exists: true, unmarked: false, away: false,
  total_bytes: 8 * 2 ** 40, free_bytes: 2 ** 40, deletable: 'yes', libraries: ['1'], titles: 4, ...more });

function page({ engine = 'on', profiles = [rules(7)], libraries = [entry('1', 7)], own = [], roots = [root()], stored, fail,
  sync, plexAway = false, mappings = [], nzbget = null, unseen = [], missing = [] } = {}) {
  const server = { said: [], own: clone(own), follow_new: false, qualities: { movie: LADDER, tv: LADDER },
    profiles: clone(profiles), libraries: clone(libraries), roots: clone(roots), found: [], stock: [], mappings: clone(mappings), client: null };
  let made = 100;
  function save(body) {
    const ids = {};
    body.profiles.forEach((change) => {
      const { key, for_library, ...fields } = change;
      if (!/^new-/.test(key)) return Object.assign(server.profiles.find((p) => String(p.id) === key), fields);
      ids[key] = ++made;
      return server.profiles.push(rules(made, fields));
    });
    body.libraries.forEach((change) => {
      const { plex_library_id, profile, ...fields } = change;
      let had = server.libraries.find((l) => l.plex_library_id === plex_library_id);
      if (!had) server.libraries.push(had = entry(plex_library_id, null));
      Object.assign(had, fields);
      if (profile !== undefined) had.profile_id = ids[profile] || Number(profile);
    });
    return server;
  }
  const PLEX = [{ id: '1', title: 'Films', folders: ['/media/films'] }, { id: '2', title: 'TV', folders: ['/media/tv'] }];
  const w = world({
    stored: stored || { plex_libraries: ['1'], disk_thresholds: { 1: { path: '/media/films' } } },
    routes: (method, url, body) => {
      if (url === '/api/engine/quality-files') {
        if (method === 'GET') return server;
        return fail ? fail : save(body);
      }
      if (url === '/api/engine/libraries') {
        return { plex_available: !plexAway, libraries: [{ plex_library_id: '1', title: 'Films', suggested_kind: 'movie' },
          { plex_library_id: '2', title: 'TV', suggested_kind: 'tv', guess_kind: 'tv', guess_path: '/media/tv' }] };
      }
      if (url.startsWith('/api/engine/quality-files/titles')) return { titles: server.own };
      if (url === '/api/engine/turned-down') return { items: missing };
      if (url === '/api/engine/turned-down/allow') return { undo: { ref: body.ref }, looking: true };
      if (url === '/api/engine/turned-down/undo') return { coming: false };
      if (url === '/api/engine/downloading') {
        return { nzbget, problems: unseen.map((p) => ({ code: 'folder_unseen', path: p })) };
      }
      if (url === '/api/engine/path-mappings') {
        if (method === 'GET') return { mappings: server.mappings };
        server.mappings = server.mappings.filter((m) => m.remote_prefix !== body.remote_prefix)
          .concat({ id: ++made, exists: true, ...body });
        return { mapping: {} };
      }
      if (url === '/api/plex/libraries') return { libraries: clone(PLEX) };
      if (url.startsWith('/api/settings/disk-usage')) return { total_bytes: 8 * 2 ** 40, free_bytes: 2 ** 40, deletable: {} };
      if (url.startsWith('/api/dashboard/heaviest')) return { items: [] };
      if (url === '/api/dashboard/would-go') return { known: true, count: 0, bytes: 0, titles: [], today: { count: 0 } };
      if (url === '/api/dashboard/stats') return { mode: 'on', storage: { disks: [], kinds: {} }, notices: [] };
      if (url === '/api/library/sync') return sync || { synced: 3, errors: 0 };
      return null;
    },
    scripts: ['core/quality-words.js', 'panel/controls.js', 'panel/save.js', 'panel/disks.js', 'panel/places.js'],
  });

  const doc = w.doc;
  w.ctx.MM.api['delete'] = (url) => {
    w.requests.push(['DELETE', url]);
    server.mappings = server.mappings.filter((m) => !url.endsWith('path-mappings/' + m.id));
    server.roots = server.roots.filter((r) => !url.endsWith('roots/' + r.id));
    return Promise.resolve({ ok: true });
  };
  const views = ['settings/libraries', 'settings/libraries/*', 'settings/libraries/choose', 'settings/libraries/paths',
    'settings/libraries/not-taken'];
  const group = w.build(['div', { 'data-you-group': 'libraries' }, ...(engine === 'on' ? views : views.slice(0, 1)).map((place) =>
    ['div', { class: 'you-view', 'data-view': place, 'data-engine': engine }, ['div', { class: 'stx__body' }, ['div', { 'data-files': '' }]]])]);

  const went = [];
  w.ctx.MM.you = { frame() {}, retitle() {}, go: (p) => went.push(p), up: () => went.push('up') };
  const toasts = [];
  w.ctx.MM.parts.say = (text, o) => toasts.push({ text, undo: o && o.undo, error: !!(o && o.error) });
  w.ctx.MM.parts.menu = (button, items, now, then) => { w.menu = { items, now, then }; };
  w.ctx.MM.parts.note = (o) => {
    const node = doc.createElement('div');
    node.setAttribute('class', 'st-note');
    node.textContent = o.title + ' ' + o.text;
    if (o.action) {
      const button = node.appendChild(doc.createElement('button'));
      button.textContent = o.action.label;
      if (o.action.changes) button.setAttribute('data-changes', '');
      button.addEventListener('click', () => o.action.onPress(button));
    }
    return node;
  };
  const sheet = w.ctx.MM.parts.sheet;
  w.ctx.MM.parts.sheet = (o, then) => sheet({ onClose() {}, ...o }, then);
  w.ctx.matchMedia = () => ({ matches: false });

  const scripts = ['core', ...(engine === 'on' ? ['effect', 'meter', 'rules', 'folders', 'titles', 'not_taken', 'paths'] : []), 'home'];
  scripts.forEach((n) => vm.runInContext(fs.readFileSync(path.join(JS, 'panel/libraries/' + n + '.js'), 'utf8'), w.ctx));

  w.server_files = server;
  w.went = went;
  w.toasts = toasts;
  w.view = (place) => group.querySelector('[data-view="' + place + '"]');
  w.open = async (at, view) => {
    w.emit('mm:you-shown', { group: 'libraries', path: at });
    await w.advance(50);
    return w.view(view || at).querySelector('[data-files]');
  };
  w.library = (id) => w.open('settings/libraries/library-' + id, 'settings/libraries/*');
  w.leave = async () => { w.emit('mm:you-hidden', { group: 'libraries' }); await w.advance(1000); };
  w.saved = () => w.sent('POST', '/api/engine/quality-files').map((r) => r[2]);
  w.labelled = (box, label) => box.querySelectorAll('[aria-label]').find((n) => n.getAttribute('aria-label') === label);
  w.choose = async (select, value) => { select.value = value; w.fire(select, 'change'); await w.advance(1000); };
  w.press = async (node) => { w.click(node); await w.advance(1000); };
  return w;
}

const text = (node) => node.textContent;
const button = (box, words) => box.querySelectorAll('button').find((b) => text(b) === words);
const posts = (w, url) => w.requests.filter((r) => r[0] === 'POST' && r[1] === url).map((r) => r[2]);
const PAIRS = [{ id: 1, client_id: 1, remote_prefix: '/dl/films', local_prefix: '/data/films', exists: true },
  { id: 2, client_id: 1, remote_prefix: '/dl/tv', local_prefix: '/data/tv', exists: true }];
const NZBGET = { id: 1, name: 'NZBGet' };

const scenarios = {
  async language(args) {
    const w = page(args);
    const box = await w.library('1');
    await w.choose(w.labelled(box, 'Language'), 'fr');
    const sent = w.saved();
    const undo = w.toasts.find((t) => t.undo);
    undo.undo();
    await w.advance(1000);
    return { sent, after: w.saved().slice(1), rules: w.server_files.profiles[0] };
  },

  async opening() {
    const w = page({ libraries: [entry('1', 7)] });
    await w.open('settings/libraries');
    await w.library('1');
    await w.library('2'); // not set up: a draft only
    await w.leave();
    const box = await w.library('1');
    await w.choose(w.labelled(box, 'Language'), 'fr');
    return { sent: w.saved(), puts: w.sent('PUT', '/api/settings').length };
  },

  async step({ profile, pick }) {
    const w = page({ profiles: [rules(7, profile)] });
    const box = await w.library('1');
    const seg = w.labelled(box, 'Quality');
    const on = seg.querySelectorAll('[aria-checked="true"]').map(text);
    const sub = text(box.querySelectorAll('.setg-row')[1].querySelector('.setg-row-sub'));
    if (pick) await w.press(seg.querySelectorAll('.aio-seg-b').find((b) => text(b) === pick));
    return { on, sub, sent: w.saved() };
  },

  // A smallest size above the largest, left unsaved, then another change.
  async left() {
    const w = page();
    let box = await w.library('1');
    const small = w.labelled(box, 'Smallest file, in GB');
    small.value = '500';
    w.fire(small, 'input');
    await w.advance(1000);
    const refused = w.saved().length;
    await w.leave();
    box = await w.library('1');
    await w.choose(w.labelled(box, 'Language'), 'fr');
    return { refused, sent: w.saved() };
  },

  // A folder nothing uses is forgotten, then added back.
  async forget() {
    const w = page({ roots: [root(), root({ id: 2, path: '/media/old', libraries: [], titles: 0 })] });
    const box = await w.library('1');
    await w.press(w.labelled(box, 'Put new ones in the same folder'));
    await w.press(w.labelled(box, 'Forget /media/old'));
    const deleted = w.requests.filter((r) => r[0] === 'DELETE').map((r) => r[1]);
    w.toasts.find((t) => t.undo).undo();
    await w.advance(1000);
    return { deleted, added: posts(w, '/api/engine/roots') };
  },

  async folderAgain({ more, press }) {
    const w = page({ roots: [root(more)] });
    const box = await w.library('1');
    await w.press(button(box, press));
    return { connected: posts(w, '/api/engine/roots/1/connected').length, saved: w.saved() };
  },

  async pairs() {
    const w = page({ mappings: PAIRS, nzbget: NZBGET });
    const box = await w.open('settings/libraries/paths');
    const field = (label) => w.labelled(box, label);
    const shown = box.querySelectorAll('input').map((i) => i.value);
    field('In mediaman, for /dl/films').value = '/data/movies';
    w.fire(field('In mediaman, for /dl/films'), 'input');
    await w.press(w.labelled(box, 'Save the folders, for /dl/films'));
    await w.press(w.labelled(box, 'Remove the folders, for /dl/tv'));
    const removed = w.requests.filter((r) => r[0] === 'DELETE').map((r) => r[1]);
    w.toasts.find((t) => t.undo).undo();
    await w.advance(1000);
    await w.press(button(box, 'Add a pair'));
    const focus = w.doc.activeElement.getAttribute('aria-label');
    const from = field('In NZBGet, for the new pair');
    const to = field('In mediaman, for the new pair');
    from.value = '/dl/anime';
    to.value = '/data/anime';
    w.fire(to, 'input');
    await w.press(w.labelled(box, 'Save the folders, for the new pair'));
    return { shown, removed, focus, sent: posts(w, '/api/engine/path-mappings') };
  },

  async unfound() {
    const w = page({ nzbget: NZBGET, unseen: ['/dl/complete'] });
    const home = await w.open('settings/libraries');
    const row = !!home.querySelector('[data-you-go="settings/libraries/paths"]');
    const box = await w.open('settings/libraries/paths');
    const to = w.labelled(box, 'In mediaman, for /dl/complete');
    to.value = '/data/complete';
    w.fire(to, 'input');
    await w.press(w.labelled(box, 'Save the folders, for /dl/complete'));
    return { row, sent: posts(w, '/api/engine/path-mappings') };
  },

  async notTaken() {
    const item = { ref: 'tmdb-movie-9', title: 'Monsoon Hotel', kind: 'movie', rule: 'hi', quality: 'Bluray-2160p',
      words: [], library: '1', next: 4 };
    const w = page({ missing: [item] });
    const home = await w.open('settings/libraries');
    const row = text(home.querySelector('[data-you-go="settings/libraries/not-taken"]'));
    const box = await w.open('settings/libraries/not-taken');
    await w.press(button(box, 'Allow 4K'));
    w.toasts.find((t) => t.undo).undo();
    await w.advance(1000);
    return { row, allowed: posts(w, '/api/engine/turned-down/allow'), undone: posts(w, '/api/engine/turned-down/undo') };
  },

  // Ten titles, and where the keyboard is after showing them all, after a read and in the search.
  async titles() {
    const own = Array.from({ length: 10 }, (_, i) => ({ ref: 'tmdb-movie-' + (i + 1), kind: 'movie', name: 'Film ' + (i + 1),
      year: 2000, library: '1', profile_id: 8, overrides: null }));
    const w = page({ own, profiles: [rules(7), rules(8)] });
    const box = await w.open('settings/libraries');
    const rows = () => box.querySelectorAll('[data-ref]');
    const first = rows().length;
    await w.press(button(box, 'Show all 10'));
    const all = rows().length;
    const after = w.doc.activeElement.getAttribute('data-ref');
    const ways = [rows()[0].getAttribute('data-you-from'), box.querySelector('.lb-libs .gl-row').getAttribute('data-you-go')];
    rows()[0].focus();
    w.server_files.own[0].name = 'Film renamed';
    await w.open('settings/libraries');
    const kept = w.doc.activeElement.getAttribute('data-ref');
    await w.leave();
    const search = await w.open('settings/libraries/choose');
    await w.advance(500);
    return { first, all, after, ways, kept, typing: w.doc.activeElement === search.querySelector('input') };
  },

  async refused() {
    const w = page({ fail: { fail: 400, error: 'bad', message: 'That rule is not possible.' } });
    const box = await w.library('1');
    const select = w.labelled(box, 'Language');
    await w.choose(select, 'fr');
    return { shown: select.value, toasts: w.toasts.map((t) => [t.text, t.error]) };
  },

  async setUp() {
    const w = page();
    const box = await w.library('2');
    const before = w.saved().length;
    await w.press(box.querySelectorAll('button').find((b) => text(b) === 'Set up'));
    return { before, sent: w.saved(), undo: w.toasts.some((t) => t.undo) };
  },

  async folder({ value }) {
    const w = page();
    const box = await w.library('1');
    await w.press(box.querySelectorAll('button').find((b) => text(b).startsWith('Folder/')));
    const sheet = w.sheets[0];
    sheet.input.value = value;
    const unsent = w.sent('PUT', '/api/settings').length;
    await sheet.submit();
    await w.advance(2000);
    return { unsent, open: sheet.open, puts: w.sent('PUT', '/api/settings').map((r) => r[2]) };
  },

  // What on a library's page changes something and is not put out of use when mediaman is away.
  async offline() {
    const w = page({ roots: [root({ away: true })] });
    const box = await w.library('1');
    const missed = box.querySelectorAll('button, input, select').filter((n) => !n.classList.contains('gl-more') &&
      !n.hasAttribute('data-changes') && !n.closest('[data-changes]') && !/^(Folder|Check again)/.test(text(n)) &&
      !n.hasAttribute('data-you-go') && !n.hasAttribute('data-path'));
    return missed.map((n) => n.tagName + ' ' + (n.getAttribute('aria-label') || text(n)));
  },

  async title() {
    const own = [{ ref: 'tmdb-movie-9', kind: 'movie', name: 'Monsoon Hotel', year: 2019, library: '1', profile_id: 8, overrides: null }];
    const w = page({ own, profiles: [rules(7), rules(8, { titles: ['Monsoon Hotel'], for_titles: true })] });
    const box = await w.open('settings/libraries');
    await w.open('settings/libraries/title-movie-9', 'settings/libraries/*');
    await w.leave();
    const unasked = w.saved().length;
    const again = await w.open('settings/libraries');
    await w.press(again.querySelector('[data-ref="tmdb-movie-9"]'));
    const items = w.menu.items.map((i) => i.label);
    w.menu.then('uhd');
    await w.advance(1000);
    return { unasked, items, sent: w.saved(), row: text(box.querySelector('[data-ref="tmdb-movie-9"]')) };
  },

  async off() {
    const w = page({ engine: 'off' });
    const box = await w.open('settings/libraries');
    return {
      asked: w.requests.filter((r) => r[1].startsWith('/api/engine')).length,
      titles: box.querySelectorAll('h3').map(text),
      switches: box.querySelectorAll('[role="switch"]').length,
    };
  },

  async interval() {
    const w = page();
    const box = await w.open('settings/libraries');
    await w.choose(w.labelled(box, 'Sync interval'), '60');
    return w.sent('PUT', '/api/settings').map((r) => r[2]);
  },

  async syncNow({ sync }) {
    const w = page({ sync });
    const box = await w.open('settings/libraries');
    await w.press(box.querySelectorAll('button').find((b) => text(b) === 'Sync now'));
    return { toasts: w.toasts.map((t) => t.text), line: text(box.querySelector('[role="status"]')) };
  },
};

run(scenarios);
