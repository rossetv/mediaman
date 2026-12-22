// Runs the real setup-checklist.js on the fake DOM and prints what the card shows as JSON.
// Usage: node setup_checklist_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

const TILES = ['account', 'plex', 'libraries', 'apps', 'email', 'address'];

const PLEX = {
  server: 'Living room',
  libraries: [{ id: '1', type: 'movie', title: 'Films' }, { id: '2', type: 'show', title: 'TV' }, { id: '3', type: 'show', title: 'Anime' }],
};

// `later` is what the server answers once something was set up, and `event` what the page tells then.
async function run(answer, seen, plex, clients, later, event) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['a', { class: 'stx-link', 'data-sec': 'overview' },
    ['span', { class: 'stx-link__text' }, 'Overview'], ['svg', { class: 'stx-link__chev' }]]));
  doc.body.appendChild(build(doc, ['section', {
    'data-setup-checklist': '', hidden: '', 'data-on-user': 'amy', 'data-on-plex-url': 'http://192.168.1.10:32400',
    ...(clients ? { 'data-clients': '' } : {}),
    'data-on-libraries': '["1", "2"]', 'data-on-email': 'Mailgun', 'data-on-address': '' },
    ['h3', { 'data-setup-title': '' }, 'Finish setting up'], ['p', { 'data-setup-count': '' }],
    ['progress', { 'data-setup-bar': '' }], ['ul', { 'data-setup-steps': '' }],
    ['div', { 'data-setup-tiles': '', hidden: '' },
      ...TILES.map((name) => ['span', { 'data-tile': name }, ['span', { class: 'glyph', 'data-mark': name }]])]]));
  const card = doc.querySelector('[data-setup-checklist]');
  const asked = [];
  // Whether the card was hidden each time it told Overview's line on downloading of itself.
  const told = [];
  let now = answer;
  const store = new Map(seen ? [['mm.setup.allSetSeen', '1']] : []);
  const ctx = vm.createContext({
    document: doc, URL,
    localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) },
    MM: { api: { get: (url) => {
      asked.push(url);
      const reply = url === '/api/plex/libraries' ? (plex || { libraries: [] }) : now;
      return reply.error ? Promise.reject(reply) : Promise.resolve(reply);
    } }, settings: { downloadingSummary: { paint: () => told.push(!!card.hidden) } } },
  });
  ctx.window = ctx;
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'settings/setup-checklist.js'), 'utf8'), ctx);
  await settle();
  if (event) {
    now = later;
    fire(doc, doc.body, event.type, { detail: event.detail });
    await settle();
  }
  const bar = card.querySelector('[data-setup-bar]');
  const list = card.querySelector('[data-setup-steps]');
  const rows = list.children.map((li) => ({
    text: li.querySelector('.setup-card-name').textContent,
    why: li.querySelector('.setup-card-why').textContent,
    tile: (li.querySelector('.glyph') || { getAttribute: () => null }).getAttribute('data-mark'),
    link: (li.querySelector('a') || { getAttribute: () => null }).getAttribute('href'),
    end: li.children[li.children.length - 1].textContent,
    done: li.className.includes('is-done'),
  }));
  const link = doc.querySelector('.stx-link');
  const mark = link.querySelector('.stx-badge');
  const shut = (n) => (n.hidden !== undefined ? !!n.hidden : n.hasAttribute('hidden'));
  return {
    asked, rows, hidden: shut(card), listHidden: shut(list), told,
    title: card.querySelector('[data-setup-title]').textContent,
    count: card.querySelector('[data-setup-count]').textContent, bar: [bar.value, bar.max],
    seen: store.has('mm.setup.allSetSeen'),
    badge: mark ? mark.textContent : null, badgeLabel: link.getAttribute('aria-label'),
  };
}

const steps = (...states) => ['account', 'plex', 'libraries', 'apps', 'email', 'address']
  .map((name, i) => ({ name, state: states[i] || 'done' }));

const todo = () => ({ ok: true, progress: { steps: steps('done', 'done', 'done', 'todo'), next: 'apps', finished: true } });
const finished = () => ({ ok: true, progress: { steps: steps(), next: null, finished: true } });

const scenarios = {
  partly: () => run({ ok: true, progress: { steps: steps('done', 'done', 'done', 'skipped', 'todo', 'todo'), next: 'email', finished: false } }, false, PLEX),
  plexDown: () => run({ ok: true, progress: { steps: steps('done', 'done', 'done', 'skipped', 'todo', 'todo'), next: 'email', finished: false } }, false, { error: true }),
  appsDone: () => run({ ok: true, progress: { steps: steps('done', 'todo', 'todo', 'done', 'done', 'todo'), next: 'plex', finished: false } }),
  finished: () => run({ ok: true, progress: { steps: steps(), next: null, finished: true } }),
  finishedSeen: () => run({ ok: true, progress: { steps: steps(), next: null, finished: true } }, true),
  undoneSeen: () => run({ ok: true, progress: { steps: steps('done', 'done', 'done', 'done', 'todo'), next: 'email', finished: true } }, true),
  clientsTodo: () => run({ ok: true, progress: { steps: steps('done', 'done', 'done', 'todo'), next: 'apps', finished: false } }, false, PLEX, true),
  clientSaved: () => run(todo(), false, PLEX, true, finished(), { type: 'mm:records-changed' }),
  overviewShown: () => run(todo(), false, PLEX, true, finished(), { type: 'mm:you-shown', detail: { group: 'settings', view: 'settings/overview' } }),
  otherShown: () => run(todo(), false, PLEX, true, finished(), { type: 'mm:you-shown', detail: { group: 'settings', view: 'settings/users' } }),
  allSetShownAgain: () => run(finished(), false, PLEX, true, finished(), { type: 'mm:you-shown', detail: { group: 'settings', view: 'settings' } }),
  gaps: () => run({ ok: true, progress: { steps: steps(), missing: ['indexer', 'tmdb'], next: null, finished: true } }, false, PLEX, true),
  viewer: () => run({ ok: true, has_users: true }),
  failed: () => run({ error: true }),
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
