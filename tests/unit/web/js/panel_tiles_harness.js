// Runs the real tiles.js over the real dom.js, say.js and disks.js against the fake DOM, and prints
// what each scenario saw as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

// Enough of a parsed fragment for a part to be told apart and put in place of another.
Object.defineProperty(Node.prototype, 'outerHTML', {
  configurable: true,
  get() {
    if (this.nodeType === 3) return this._text;
    return '<' + this.tagName + JSON.stringify(this.attrs) + '>' + this.childNodes.map((c) => c.outerHTML).join('') + '</>';
  },
});
Object.defineProperty(Node.prototype, 'innerHTML', {
  configurable: true,
  get() { return this; },
  set(from) {
    this.childNodes.slice().forEach((c) => c.remove());
    from.childNodes.forEach((c) => this.appendChild(c.cloneNode(true)));
  },
});

const top = () => ['span', { class: 'bd-tile__top' }, ['b', {}, 'x'], ['span', { 'data-mark': '', hidden: '' }]];
const quiet = (name, line, extra) => ['a', Object.assign({ class: 'bd-quiet', 'data-tile': name, 'data-part': name }, extra),
  ['b', {}, name], ['span', { class: 'bd-line' }, line]];

function board(opts) {
  const tiles = [
    ['a', { class: 'bd-tile', 'data-tile': 'disk' }, top(), ['span', { 'data-v': 'disk-fig' }],
      ['span', {}, ['span', { 'data-v': 'disk-bar' }], ['span', { 'data-v': 'disk-key' }]]],
    ['a', { class: 'bd-tile', 'data-tile': 'downloads' }, top(), ['span', { class: 'bd-rows' }]],
    ['a', { class: 'bd-tile', 'data-tile': 'libraries' }, top(), ['span', { 'data-part': 'libraries' }, 'posters']],
  ];
  return ['div', { class: 'stx__body bd', 'data-engine': opts.engine || 'on', 'data-setup': String(opts.setup) },
    ['section', { class: 'stx-sec' }, ['nav', {}, ...tiles],
      ['nav', {}, quiet('email', 'Not set up'), quiet('connections', 'Everything answers', opts.plexSilent ? { 'data-plex-silent': '' } : {})]]];
}

function page(opts) {
  opts = Object.assign({ setup: 2 }, opts);
  const doc = makeDocument();
  const world = { rows: [], subscribers: [], lost: false, watchers: [], fetched: [], next: null, stats: opts.stats || { storage: { readable: false, configured: true, disks: [], kinds: {} } } };
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  const pane = build(doc, ['div', { 'data-you-group': 'tiles' }, board(opts)]);
  doc.body.appendChild(pane);
  const MM = {};
  const ctx = {
    document: doc, window: null, console, Array, Math, Date, Promise, Object, String, Number, JSON,
    setTimeout: () => 1, clearTimeout: () => {},
    CustomEvent: function (type, o) { this.type = type; this.detail = o.detail; },
    DOMParser: function () { this.parseFromString = () => ({ querySelector: () => world.next }); },
    localStorage: { getItem: () => null, setItem: () => {} },
  };
  ctx.window = ctx;
  ctx.window.MM = MM;
  ctx.fetch = (url) => {
    world.fetched.push(url);
    return Promise.resolve({ redirected: false, status: 200, text: () => Promise.resolve('') });
  };
  vm.createContext(ctx);
  const load = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx, { filename: file });
  load('core/dom.js');
  world.posted = [];
  MM.api = {
    get: (url) => Promise.resolve(url === '/api/panel/tiles/due' ? { due: opts.due || [] }
      : url === '/api/disks' ? opts.pool : world.stats),
    post: (url) => { world.posted.push(url); return Promise.resolve({ ok: true }); },
    poll: (fn) => fn,
  };
  MM.reach = { lost: () => world.lost, watch: (fn) => world.watchers.push(fn) };
  MM.parts = {
    note: (o) => build(doc, ['div', { class: 'st-note', 'data-go': o.action.href }, o.title]),
  };
  MM.downloading = {
    subscribe: (fn) => { world.subscribers.push(fn); if (world.state) fn(world.state); },
    last: () => world.state || null,
    now: () => {},
  };
  load('downloads/say.js');
  load('panel/disks.js');
  load('panel/tiles.js');

  const tile = (name) => pane.querySelector('[data-tile="' + name + '"]');
  return {
    doc, world, pane, tile,
    said(rows, chip, extra) {
      world.state = Object.assign({ rows, chip: chip || null, at: Date.parse('2026-12-14T21:50:00'), unread: false, lost: false }, extra);
      world.subscribers.forEach((fn) => fn(world.state));
    },
    shown(group) { (doc.listeners['mm:you-shown'] || []).forEach((fn) => fn({ detail: { group: group || 'tiles' } })); },
    text: (name) => tile(name).textContent,
    mark: (name) => { const m = tile(name).querySelector('[data-mark]'); return m.hidden ? '' : m.textContent; },
    line: (name) => tile(name).querySelector('.bd-line').textContent,
    rows: () => tile('downloads').querySelector('.bd-rows'),
  };
}

const film = { key: 'movie-1', title: 'The Weather House', kind: 'film', state: 'downloading', percent: 40, left: 720, poster_url: '/api/poster/1' };
const show = { key: 'tv-2', title: 'Thornfield Row', kind: 'show', season: 2, state: 'downloading', percent: 5, left: 2040, poster_url: '' };

async function downloads() {
  const p = page();
  p.said([], null, { unread: true });
  const unread = p.rows().textContent;
  p.said([]);
  const empty = p.rows().textContent;
  p.said([film, show]);
  const node = p.rows().querySelector('.gl-poster');
  const running = p.rows().textContent;
  const width = p.rows().querySelector('.gl-bar i').style.width;
  p.said([Object.assign({}, film, { percent: 50, left: 600 }), show]);
  const kept = p.rows().querySelector('.gl-poster') === node;
  const moved = p.rows().querySelector('.gl-bar i').style.width;
  p.said([film, show], { outage: 'client', stops: [] });
  const stopped = { words: p.rows().textContent, mark: p.mark('downloads'), line: p.line('connections'), bad: p.tile('connections').classList.contains('st-bad') };
  p.said([Object.assign({}, film, { failure: 'The copy was incomplete.' })]);
  const failed = { mark: p.mark('downloads'), line: p.line('connections') };
  p.said([Object.assign({}, film, { state: 'getting', failure: 'The copy was incomplete.' }), Object.assign({}, show, { state: 'getting', failure: 'No.' })]);
  failed.words = p.rows().textContent;
  return { unread, empty, running, width, kept, moved, stopped, failed };
}

async function setupLine() {
  const p = page({ setup: 2 });
  const note = () => p.pane.querySelector('.st-note');
  const two = { words: note().textContent, go: note().getAttribute('data-go') };
  p.world.next = build(p.doc, board({ setup: 0 }));
  p.shown();
  await settle();
  const gone = !note();
  p.world.next = build(p.doc, board({ setup: 1 }));
  p.shown();
  await settle();
  return { two, gone, one: note().textContent, fetched: p.world.fetched[0] };
}

async function reread() {
  const p = page({});
  const email = p.tile('email');
  const next = board({ setup: 2, plexSilent: true });
  next[2][3][2] = quiet('email', 'Mon 21 Dec, 09:00');
  p.world.next = build(p.doc, next);
  p.shown();
  await settle();
  return { email: p.line('email'), same: p.tile('email') === email, libraries: p.mark('libraries'), other: p.world.fetched.length };
}

async function checks() {
  const p = page({ due: ['plex', 'email'] });
  p.shown();
  p.shown();
  await settle();
  await settle();
  await settle();
  return { posted: p.world.posted };
}

async function offline() {
  const p = page({});
  p.said([]);
  p.world.lost = true;
  p.world.watchers.forEach((fn) => fn());
  const away = p.line('connections');
  p.world.lost = false;
  p.world.watchers.forEach((fn) => fn());
  return { away, back: p.line('connections') };
}

async function disks() {
  const TB = 1024 ** 4;
  const stats = {
    mode: 'on',
    notices: [],
    storage: {
      readable: true, configured: true, would_be: false, total_bytes: 16 * TB, free_bytes: 4 * TB, available_bytes: 12 * TB,
      kinds: {
        movie: { size_bytes: 4 * TB, reclaimable_bytes: 2 * TB, disks: ['/a'] },
        tv: { size_bytes: 7 * TB, reclaimable_bytes: 0, disks: ['/b'] },
        anime: { size_bytes: 0, reclaimable_bytes: 0, disks: [] },
        other: { size_bytes: TB },
      },
      disks: [{ key: '/a', path: 'Films', readable: false, folders: [] }, { key: '/b', path: 'TV', readable: true, folders: [], total_bytes: 8 * TB, free_bytes: TB }],
    },
  };
  const p = page({ stats });
  p.shown();
  await settle();
  const seg = (k) => p.tile('disk').querySelector('.space-seg--' + k);
  return {
    figure: p.tile('disk').querySelector('[data-v="disk-fig"]').textContent,
    mark: p.mark('disk'),
    part: seg('movie').style['--part'],
    anime: seg('anime').hidden,
    ends: [seg('movie').classList.contains('space-seg--first'), seg('free').classList.contains('space-seg--last')],
    label: p.tile('disk').querySelector('.space-bar').getAttribute('aria-label'),
  };
}

// What several disks have the tile say, one state after another.
async function pooled() {
  const TB = 1024 ** 4;
  const listed = (id, name, state, extra) => Object.assign({ id, name, state, away: null, emptying: null }, extra);
  const away = (more) => listed(2, 'Passport', 'away', { away: Object.assign({ asked: true, answer: null, restart: false }, more) });
  const stats = {
    mode: 'on',
    notices: [],
    storage: {
      readable: true, configured: true, would_be: false, total_bytes: 16 * TB, free_bytes: 4 * TB, available_bytes: 12 * TB,
      kinds: {}, disks: [{ key: '/a', id: 1, path: 'Media', readable: true, folders: [], total_bytes: 16 * TB, free_bytes: 4 * TB }],
    },
  };
  const states = {
    asked: [away(), listed(3, 'Archive', 'ok', { errors: true })],
    errors: [listed(3, 'Archive', 'ok', { errors: true }), listed(2, 'Passport', 'empty')],
    failing_empty: [listed(2, 'Passport', 'empty', { errors: true })],
    failing_moved: [listed(2, 'Passport', 'emptying', { errors: true, emptying: { rest_moved: true } })],
    failing_moving: [listed(2, 'Passport', 'emptying', { errors: true, emptying: { rest_moved: false } })],
    empty: [listed(2, 'Passport', 'empty')],
    quiet: [away({ answer: 'coming' })],
    moved: [listed(2, 'Passport', 'emptying', { emptying: { rest_moved: true } })],
  };
  const out = {};
  for (const [name, more] of Object.entries(states)) {
    const p = page({ stats, pool: { shared: true, disks: [listed(1, 'Media', 'ok'), ...more] } });
    p.shown();
    await settle();
    out[name] = { mark: p.mark('disk'), figure: p.tile('disk').querySelector('[data-v="disk-fig"]').textContent };
  }
  return out;
}

// The disk tile where there are no figures: none read, no disk set up, none that can be read.
async function noDisks() {
  const none = { configured: false, readable: false, disks: [], kinds: {} };
  const said = [];
  for (const stats of [{}, { storage: none }, { storage: Object.assign({}, none, { configured: true }) }]) {
    const p = page({ stats });
    p.shown();
    await settle();
    said.push(p.tile('disk').querySelector('[data-v="disk-fig"]').textContent);
  }
  return said;
}

(async () => {
  const out = {
    noDisks: await noDisks(),
    pooled: await pooled(),
    downloads: await downloads(),
    setup: await setupLine(),
    reread: await reread(),
    checks: await checks(),
    offline: await offline(),
    disks: await disks(),
  };
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e.stack); process.exit(1); });
