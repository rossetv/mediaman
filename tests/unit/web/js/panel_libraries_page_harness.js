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
  sync, plexAway = false, mappings = [], nzbget = null, unseen = [], missing = [], answers = () => null, followNew = false,
  otherLibraries = [] } = {}) {
  const server = { said: [], own: clone(own), follow_new: followNew, qualities: { movie: LADDER, tv: LADDER },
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
      const own_answer = answers(method, url, body, { server, save });
      if (own_answer) return own_answer;
      if (url === '/api/engine/quality-files') {
        if (method === 'GET') return server;
        return fail ? fail : save(body);
      }
      if (url === '/api/engine/libraries') {
        // As the server offers them: the folder typed for a library before the one Plex has.
        const typed = (id) => (((stored || {}).disk_thresholds || {})[id] || {}).path;
        return { plex_available: !plexAway, libraries: [
          { plex_library_id: '1', title: 'Films', suggested_kind: 'movie', guess_path: typed('1') || '/media/films' },
          { plex_library_id: '2', title: 'TV', suggested_kind: 'tv', guess_kind: 'tv', guess_path: typed('2') || '/media/tv' }] };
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
      if (url === '/api/plex/libraries') return { libraries: clone(PLEX.concat(otherLibraries)) };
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

  // The Undo of a change, pressed once a later one has been made over it.
  async olderUndo(args) {
    const w = page(args);
    const box = await w.library('1');
    await w.choose(w.labelled(box, 'Language'), 'fr');
    const older = w.toasts.find((t) => t.undo);
    await w.choose(w.labelled(box, 'Language'), 'en');
    older.undo();
    await w.advance(1000);
    return { sent: w.saved(), said: w.toasts[w.toasts.length - 1].text };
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

  // A pair removed, and its name given another folder, as from another device, before the Undo.
  async removedPair() {
    const w = page({ mappings: PAIRS, nzbget: NZBGET });
    const box = await w.open('settings/libraries/paths');
    await w.press(w.labelled(box, 'Remove the folders, for /dl/tv'));
    w.server_files.mappings.push({ id: 9, client_id: NZBGET.id, remote_prefix: '/dl/tv/', local_prefix: '/data/shows', exists: true });
    w.toasts.find((t) => t.undo).undo();
    await w.advance(1000);
    return {
      sent: posts(w, '/api/engine/path-mappings'),
      said: w.toasts[w.toasts.length - 1].text,
      shown: box.querySelectorAll('input').map((i) => i.value),
    };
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

  // What on a library's page changes something and is not put out of use when mediaman is away.
  async offline() {
    const w = page({ roots: [root({ away: true })] });
    const box = await w.library('1');
    const missed = box.querySelectorAll('button, input, select').filter((n) => !n.classList.contains('gl-more') &&
      !n.hasAttribute('data-changes') && !n.closest('[data-changes]') && !n.hasAttribute('data-you-go') && !n.hasAttribute('data-path'));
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

const note = (box) => box.querySelectorAll('.gl-amber').filter((n) => n.getAttribute('role') === 'alert' && !n.hidden).map(text);
const on = (node) => node.getAttribute('aria-checked') === 'true';
const notes = (box) => box.querySelectorAll('.st-note').map(text);

/* ── Sizes ── */

scenarios.typedSize = async () => {
  const w = page({ profiles: [rules(7, { min_mb_per_min: null, max_mb_per_min: 100 })] });
  const box = await w.library('1');
  const out = {};
  for (const typed of ['lots', '0,5', '']) {
    const field = w.labelled(box, 'Largest file, in GB');
    w.fire(field, 'focus');
    field.value = typed;
    w.fire(field, 'input');
    await w.advance(1500);
    out[typed || 'cleared'] = { limit: w.server_files.profiles[0].max_mb_per_min, note: note(box) };
  }
  return out;
};

/* ── What the list and the page say of a folder ── */

scenarios.troubles = async () => {
  const faults = [{}, { exists: false, away: true }, { unmarked: true }, { away: true }, { free_bytes: 0 }, { deletable: 'no' }];
  const roots = faults.map((more, i) => root({ id: i + 1, path: '/media/f' + (i + 1), libraries: [String(i + 1)], ...more }));
  const w = page({ roots, libraries: faults.map((_, i) => entry(String(i + 1), 7, { root_folder_id: i + 1 })),
    stored: { plex_libraries: faults.map((_, i) => String(i + 1)), disk_thresholds: {} } });
  const box = await w.open('settings/libraries');
  return box.querySelectorAll('.lb-libs .gl-row').map((row) => text(row.querySelectorAll('small')[1]));
};

/* The notes of a library whose folders are *roots*; *press* is a button pressed on them. */
/* *served* is what the server says of the library's disks; *moved*, the folder it is found in once pressed. */
scenarios.folderNotes = async ({ roots, press, refused, served, moved }) => {
  const w = page({ roots: roots.map((more) => root(more)), libraries: [entry('1', 7, served)],
    answers: (method, url, body, { server }) => {
      if (!url.endsWith('/connected')) return null;
      if (moved) Object.assign(server.roots[0], { path: moved, exists: true, away: false });
      return refused ? { fail: 409, error: 'no', message: refused } : null;
    } });
  const box = await w.library('1');
  const said = notes(box);
  if (press) await w.press(button(box, press));
  return { said, connected: w.requests.filter((r) => r[0] === 'POST' && r[1].endsWith('/connected')).map((r) => r[1]),
    saved: w.saved(), errors: w.toasts.filter((t) => t.error).map((t) => t.text), toasts: w.toasts.map((t) => t.text), after: notes(box) };
};

/* What the lead of a library and the line under the list say: the server's figures of the library
   and the number of disks in use. */
scenarios.where = async ({ served, disks }) => {
  const w = page({ libraries: [entry('1', 7, served)], answers: (method, url) => (url === '/api/engine/libraries'
    ? { plex_available: true, libraries: [{ plex_library_id: '1', title: 'Films', suggested_kind: 'movie', titles: 2, size_bytes: 2 ** 40 }] }
    : url === '/api/dashboard/stats' ? { mode: 'on', notices: [], storage: { kinds: {}, disks: Array.from({ length: disks }, (_, i) =>
      ({ key: 'd' + i, path: '/disks/d' + i, folders: i ? [] : ['/media/films'], total_bytes: 4 * 2 ** 40, free_bytes: 2 ** 40, kinds: null })) } }
      : null) });
  const home = await w.open('settings/libraries');
  const under = text(home.querySelector('.gl-note'));
  const box = await w.library('1');
  const lead = box.querySelector('.gl-lead p');
  const link = lead.querySelector('[data-you-go]');
  return { under, lead: text(lead), link: link && link.getAttribute('data-you-go') };
};

/* A library that is not set up is ticked; *made*: the server finds it a folder as it saves;
   *typed*: a person says where it is. */
scenarios.ticked = async ({ made, typed }) => {
  const w = page({ libraries: [], stored: { plex_libraries: [], disk_thresholds: {} }, answers: (method, url, body, { server }) => {
    if (url === '/api/engine/libraries') {
      return { plex_available: true, libraries: [{ plex_library_id: '1', title: 'Films', suggested_kind: 'movie' }] };
    }
    if (method === 'PUT' && url === '/api/settings' && made) {
      server.libraries.push(entry('1', 7));
    }
    return null;
  } });
  const box = await w.library('1');
  const before = { quality: !!w.labelled(box, 'Quality'), notes: notes(box) };
  await w.press(w.labelled(box, 'Look after this library'));
  const asked = w.labelled(box, 'Where mediaman sees it');
  const lost = notes(box);
  if (typed) {
    asked.value = typed;
    w.fire(asked, 'input');
    await w.press(w.labelled(box, 'Save Where mediaman sees it'));
  }
  await w.leave();
  return { before, asked: !!asked, lost, after: { quality: !!w.labelled(box, 'Quality'), notes: notes(box) },
    saved: w.saved(), puts: w.sent('PUT', '/api/settings').map((r) => r[2].plex_libraries) };
};

/* Of a library that can be set up in a folder found for it, another is typed: one the server
   refuses, and then one it takes. */
scenarios.typedWrong = async ({ refused }) => {
  const w = page({ libraries: [], answers: (method, url, body) => (method === 'POST' && url.endsWith('/quality-files') &&
    body.libraries[0].new_folder === '/media' ? { fail: 400, error: 'wrong_folder', message: refused } : null) });
  const box = await w.library('2');
  const field = () => w.labelled(box, 'Where mediaman sees it');
  const type = async (path) => {
    field().value = path;
    w.fire(field(), 'input');
    await w.press(w.labelled(box, 'Save Where mediaman sees it'));
  };
  const offered = field().value;
  await type('/media');
  const errors = w.toasts.filter((t) => t.error).map((t) => t.text);
  const left = { field: field().value, notes: notes(box).length };
  await type('/srv/tv');
  return { offered, errors, left, sent: w.saved().map((s) => s.libraries[0].new_folder), after: !field() };
};

/* The page offers a set-up from a guess, and the server makes another as the library is ticked. */
scenarios.tickedOverOffer = async () => {
  const w = page({ libraries: [], stored: { plex_libraries: [], disk_thresholds: {} }, answers: (method, url, body, { server }) => {
    if (method === 'PUT' && url === '/api/settings') server.libraries.push(entry('2', 7, { kind: 'tv' }));
    return null;
  } });
  const box = await w.library('2');
  await w.press(w.labelled(box, 'Look after this library'));
  await w.choose(w.labelled(box, 'Language'), 'fr');
  return { saved: w.saved(), notes: notes(box) };
};

/* ── Titles with a quality of their own ── */

const HOTEL = { ref: 'tmdb-movie-9', kind: 'movie', name: 'Monsoon Hotel', year: 2019, library: '1' };
const MANAGE = '/api/watch/manage/tmdb-movie-9/profile';

async function hotelMenu(w, value) {
  const box = await w.open('settings/libraries');
  await w.press(box.querySelector('[data-ref="tmdb-movie-9"]'));
  w.menu.then(value);
  await w.advance(1000);
}

// A title with a change of its own laid over shared rules is given another step.
scenarios.overridden = async () => {
  const own = [{ ...HOTEL, profile_id: null, overrides: { dolby_vision_allowed: true } }];
  const w = page({ own });
  await hotelMenu(w, 'uhd');
  return { rules: w.saved()[0].profiles[0], given: posts(w, MANAGE) };
};

// Given back to its library and then, or not, given a quality of its own again before the Undo.
scenarios.takenBack = async ({ since }) => {
  const own = [{ ...HOTEL, profile_id: 8, overrides: { dolby_vision_allowed: true } }];
  const w = page({
    own, profiles: [rules(7), rules(8, { titles: ['Monsoon Hotel'], for_titles: true })],
    answers: (method, url, body, { server }) => {
      if (method === 'POST' && url === MANAGE) server.own = body.profile_id ? own : [];
      return null;
    },
  });
  await hotelMenu(w, 'library');
  const taken = posts(w, MANAGE);
  if (since) w.server_files.own = [{ ...HOTEL, profile_id: 7, overrides: null }];
  w.toasts.find((t) => t.undo).undo();
  await w.advance(1000);
  return { taken, undone: posts(w, MANAGE).slice(taken.length), said: w.toasts[w.toasts.length - 1].text };
};

scenarios.notGiven = async () => {
  const own = [{ ...HOTEL, profile_id: null, overrides: null }];
  const w = page({ own, answers: (method, url) => (url === MANAGE ? { fail: 409, error: 'taken', message: 'That title is gone.' } : null) });
  await hotelMenu(w, 'uhd');
  return { deleted: w.requests.filter((r) => r[0] === 'DELETE').map((r) => r[1]),
    errors: w.toasts.filter((t) => t.error).map((t) => t.text) };
};

// Given rules on another device since the page was read; *told*: the next read knows them.
scenarios.newerRules = async ({ told }) => {
  const w = page({ own: [{ ...HOTEL, profile_id: 8, overrides: null }] });
  await w.open('settings/libraries');
  if (told) w.server_files.profiles.push(rules(8, { dolby_vision_allowed: true }));
  const box = await w.open('settings/libraries/title-movie-9', 'settings/libraries/*');
  return { quality: !!w.labelled(box, 'Quality'), words: text(box), sent: w.saved().length };
};

/* ── Libraries ── */

scenarios.useItsOwn = async () => {
  const w = page({ libraries: [entry('1', 7), entry('2', 7)] });
  const box = await w.library('1');
  await w.press(button(box, 'Use its own'));
  return w.saved();
};

scenarios.useGuessed = async () => {
  const w = page({ libraries: [], stored: { plex_libraries: ['1', '2', '9'],
    disk_thresholds: { 1: { path: '/media/films' }, 2: { path: '/media/shows' }, 9: { path: '/media/nine' } } } });
  const box = await w.open('settings/libraries');
  await w.press(box.querySelectorAll('button').find((b) => text(b).startsWith('Use ')));
  return w.saved().flatMap((s) => s.libraries).map((l) => [l.plex_library_id, l.new_folder || l.root_folder_id]);
};

scenarios.otherType = async () => {
  const w = page({ otherLibraries: [{ id: '5', title: 'Music', folders: ['/media/music'] }], stored: { plex_libraries: ['1'], disk_thresholds: {} } });
  await w.open('settings/libraries');
  const box = await w.library('5');
  const offered = { quality: !!w.labelled(box, 'Quality') };
  await w.press(w.labelled(box, 'Look after this library'));
  return { ...offered, puts: w.sent('PUT', '/api/settings').map((r) => r[2]), saved: w.saved() };
};

scenarios.unchosen = async ({ followNew }) => {
  const w = page({ followNew, libraries: [] });
  const shows = await w.library('2');
  const episodes = w.labelled(shows, 'Episodes to get').value;
  await w.leave();
  const films = await w.library('1');
  return { episodes, films: on(w.labelled(films, 'Get films when they are added')) };
};

// A change made while the save that sets a library up has not been answered.
scenarios.whileSaving = async () => {
  let held = false;
  const w = page({ answers: (method, url, body, { save }) => {
    if (held || method !== 'POST' || url !== '/api/engine/quality-files') return null;
    held = true;
    return { hang: true, then: clone(save(body)) };
  } });
  const box = await w.library('2');
  await w.press(button(box, 'Set up'));
  await w.choose(w.labelled(box, 'Language'), 'fr');
  const out = w.saved().length;
  w.release();
  await w.advance(2000);
  return { out, second: w.saved()[1] };
};

/* ── The sync ── */

scenarios.synced = async ({ sync }) => {
  const w = page({ sync });
  const box = await w.open('settings/libraries');
  await w.press(button(box, 'Sync now'));
  return { button: w.waited[w.waited.length - 1].said, line: text(box.querySelector('[role="status"]')),
    toasts: w.toasts.map((t) => [t.text, t.error]) };
};

scenarios.storedInterval = async () => {
  const w = page({ stored: { plex_libraries: ['1'], disk_thresholds: {}, library_sync_interval: '45' } });
  const box = await w.open('settings/libraries');
  const select = w.labelled(box, 'Sync interval');
  return select.querySelectorAll('option').filter((o) => o.getAttribute('value') === select.value).map(text);
};

/* ── Copies not taken and Finished downloads ── */

const missed = (n, more) => ({ ref: 'tmdb-movie-' + n, title: 'Film ' + n, kind: 'movie', rule: 'hi', quality: 'Bluray-2160p',
  words: [], library: '1', next: 4, ...more });

async function notTakenView(missing, answers) {
  const w = page({ missing, answers });
  const box = await w.open('settings/libraries/not-taken');
  return { w, box, rows: () => box.querySelectorAll('.lb-missed'),
    groups: () => (box.querySelector('[data-groups]') || { querySelectorAll: () => [] }).querySelectorAll('.gl-row') };
}

scenarios.counted = async ({ count }) => {
  const t = await notTakenView(Array.from({ length: count }, (_, i) => missed(i + 1)));
  const search = t.w.labelled(t.box, 'Find a title');
  const out = { line: text(t.box.querySelector('[data-line]')), rows: t.rows().length, grouped: t.groups().length > 0, search: !!search };
  if (search) {
    await t.w.press(button(t.box, 'Show all ' + count));
    out.all = t.rows().length;
    search.value = 'film ' + count;
    t.w.fire(search, 'input');
    out.found = t.rows().map((r) => text(r.querySelector('.gl-row__t').childNodes[0]));
  }
  return out;
};

scenarios.ownQuality = async () => {
  const items = Array.from({ length: 9 }, (_, i) => missed(i + 1));
  items.push(missed(10, { rule: 'dv', library: null }), missed(11, { rule: 'terms', words: ['hindi', 'dubbed'], library: null }),
    missed(12, { rule: 'terms', words: ['hindi', 'dubbed'], library: null }));
  const t = await notTakenView(items, (method, url, body) => (url.endsWith('/allow') ? { undo: { ref: body.ref }, looking: true }
    : url.endsWith('/undo') ? { coming: true } : null));
  const groups = t.groups().map((g) => [text(g.querySelector('small')), g.getAttribute('data-you-go'), text(g.querySelector('.gl-row__v'))]);
  await t.w.press(button(t.box, 'Allow “hindi” and “dubbed”'));
  t.w.toasts.find((x) => x.undo).undo();
  await t.w.advance(1000);
  return { groups, words: posts(t.w, '/api/engine/turned-down/allow')[0].words, said: t.w.toasts.map((x) => x.text) };
};

// A saved pair that points nowhere is put right, then given another name in NZBGet.
scenarios.mendPair = async () => {
  let asks = 0;
  const mappings = [{ id: 3, client_id: 1, remote_prefix: '/dl/done', local_prefix: '/data/gone', exists: false }];
  const w = page({ mappings, nzbget: NZBGET, answers: (method, url) => (method === 'POST' && url === '/api/engine/path-mappings' && ++asks === 1
    ? { fail: 400, error: 'not_a_folder', message: 'x' } : null) });
  const box = await w.open('settings/libraries/paths');
  const save = async (label, value) => {
    const field = w.labelled(box, label);
    field.value = value;
    w.fire(field, 'input');
    await w.press(w.labelled(box, 'Save the folders, for /dl/done'));
    return note(box);
  };
  const writes = () => w.requests.filter((r) => r[1].startsWith('/api/engine/path-mappings') && r[0] !== 'GET').map((r) => r[0]);
  const relative = { note: await save('In mediaman, for /dl/done', 'data/done'), writes: writes() };
  const unfound = await save('In mediaman, for /dl/done', '/data/nowhere');
  const before = writes().length;
  await save('In mediaman, for /dl/done', '/data/done');
  await save('In NZBGet, for /dl/done', '/dl/finished');
  return { relative, unfound, writes: writes().slice(before) };
};

// The first view come to twice, with a title more missing the second time.
scenarios.countedAgain = async () => {
  const missing = [missed(1)];
  const w = page({ missing });
  const row = async () => text((await w.open('settings/libraries')).querySelector('[data-you-go="settings/libraries/not-taken"]'));
  const first = await row();
  await w.leave();
  missing.push(missed(2));
  return [first, await row()];
};

scenarios.noLibraries = async () => {
  const w = page({ libraries: [], stored: { plex_libraries: [], disk_thresholds: {} }, answers: (method, url) =>
    (url === '/api/engine/libraries' || url === '/api/plex/libraries' ? { plex_available: false, libraries: [] } : null) });
  const box = await w.open('settings/libraries');
  return button(box, 'Connect Plex').getAttribute('data-you-go');
};

// Each library's line, drawn from a read the server really answered with.
scenarios.served = async (read) => {
  const ids = read.libraries.map((l) => l.plex_library_id);
  const w = page({ profiles: read.profiles, libraries: read.libraries, roots: read.roots,
    stored: { plex_libraries: ids, disk_thresholds: {} } });
  await w.open('settings/libraries');
  return Object.fromEntries(ids.map((id) => [id, w.ctx.MM.panel.libraries.libs.trouble(id)]));
};

// A title whose read fails, then works on the second asking.
scenarios.retried = async () => {
  let asked = 0;
  const title = { ref: 'tmdb-movie-9', kind: 'movie', name: 'Monsoon Hotel', year: 2019, library: '1', profile_id: null, overrides: null };
  const w = page({ answers: (method, url) => {
    if (url !== '/api/engine/quality-files/titles/tmdb-movie-9') return null;
    return ++asked === 1 ? { fail: 500, error: 'x', message: 'x' } : { title };
  } });
  const box = await w.open('settings/libraries/title-movie-9', 'settings/libraries/*');
  const failed = text(box);
  await w.press(button(box, 'Try again'));
  return { failed, asked, quality: !!w.labelled(box, 'Quality') };
};

// A better quality picked for a library with *free* bytes left on its disk.
scenarios.roomFor = async ({ free }) => {
  const w = page({ profiles: [rules(7, { min_quality: 'DVD', cutoff_quality: 'WEBDL-1080p', max_quality: 'Bluray-1080p',
    upgrades_allowed: true, refused_terms: [], min_mb_per_min: null, max_mb_per_min: null })], roots: [root({ free_bytes: free })] });
  w.server_files.stock = [{ library: '1', own: null, kind: 'movie', quality: 'WEBDL-1080p', wanted: 100, minutes: 12000, bytes: 0 }];
  const box = await w.library('1');
  await w.press(w.labelled(box, 'Quality').querySelectorAll('.aio-seg-b').find((b) => text(b) === '4K'));
  const said = w.toasts.find((t) => t.undo);
  return said.text;
};

// Two libraries of one kind, each with titles of its own.
scenarios.twoFilms = async () => {
  const lib = (id, title, titles, keys) => ({ plex_library_id: id, title, suggested_kind: 'movie', titles,
    size_bytes: titles * 2 ** 30, posters: keys.map((k) => '/api/poster/' + k + '?w=300') });
  const w = page({ answers: (method, url) => (url === '/api/engine/libraries'
    ? { plex_available: true, libraries: [lib('1', 'Films', 26, ['11', '12']), lib('4', 'Documentaries', 1, ['41'])] }
    : url === '/api/plex/libraries' ? { libraries: [{ id: '1', title: 'Films', folders: [] }, { id: '4', title: 'Documentaries', folders: [] }] }
      : null), stored: { plex_libraries: ['1', '4'], disk_thresholds: {} } });
  const home = await w.open('settings/libraries');
  const srcs = (box) => box.querySelectorAll('img').map((i) => i.getAttribute('src'));
  const rows = home.querySelectorAll('[data-you-go^="settings/libraries/library-"]').map((b) => [text(b), srcs(b)]);
  const box = await w.library('4');
  return { rows, heading: text(box.querySelector('h3')), strip: srcs(box) };
};

// Choosing a title before anything is typed, a page at a time.
scenarios.choose = async () => {
  const film = (id, name) => ({ ref: 'tmdb-movie-' + id, kind: 'movie', name, year: 2020, library: '1', poster: '', profile_id: null, overrides: null });
  const w = page({ answers: (method, url) => {
    if (!url.startsWith('/api/engine/quality-files/titles?')) return null;
    return url.endsWith('offset=0') ? { titles: [film(1, 'Amber'), film(2, 'Basalt')], more: true }
      : { titles: [film(3, 'Cobalt')], more: false };
  } });
  w.ctx.MMWatch = { core: { standIn: (art, item) => art.setAttribute('data-stands-for', item.title) } };
  const box = await w.open('settings/libraries/choose');
  const stood = box.querySelectorAll('[data-stands-for]').map((n) => n.getAttribute('data-stands-for'));
  const names = () => box.querySelectorAll('[data-ref]').map((n) => n.getAttribute('data-ref'));
  const first = names();
  await w.press(button(box, 'Show more'));
  return { stood, first, then: names(), left: !!button(box, 'Show more'),
    asked: w.requests.filter((r) => r[1].startsWith('/api/engine/quality-files/titles?')).map((r) => r[1]) };
};

scenarios.episodeSize = async () => {
  const w = page({ profiles: [rules(7, { kind: 'tv' })], libraries: [entry('2', 7, { kind: 'tv' })], stored: { plex_libraries: ['2'] } });
  return text(await w.library('2'));
};

run(scenarios);
