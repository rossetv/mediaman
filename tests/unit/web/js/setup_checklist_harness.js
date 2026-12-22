// Runs the real setup-checklist.js on the fake DOM and prints what the card shows as JSON.
// Usage: node setup_checklist_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

const TILES = ['account', 'plex', 'libraries', 'apps', 'email', 'address'];

const PLEX = {
  server: 'Living room',
  libraries: [{ id: '1', type: 'movie', title: 'Films' }, { id: '2', type: 'show', title: 'TV' }, { id: '3', type: 'show', title: 'Anime' }],
};

async function run(answer, seen, plex, engine) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['a', { class: 'stx-link', 'data-sec': 'overview' },
    ['span', { class: 'stx-link__text' }, 'Overview'], ['svg', { class: 'stx-link__chev' }]]));
  doc.body.appendChild(build(doc, ['section', {
    'data-setup-checklist': '', hidden: '', 'data-on-user': 'amy', 'data-on-plex-url': 'http://192.168.1.10:32400',
    ...(engine ? { 'data-engine': '' } : {}),
    'data-on-libraries': '["1", "2"]', 'data-on-apps': engine ? 'NZBGet' : 'Radarr and Sonarr', 'data-on-email': 'Mailgun', 'data-on-address': '' },
    ['h3', { 'data-setup-title': '' }, 'Finish setting up'], ['p', { 'data-setup-count': '' }],
    ['progress', { 'data-setup-bar': '' }], ['ul', { 'data-setup-steps': '' }],
    ['div', { 'data-setup-tiles': '', hidden: '' },
      ...TILES.map((name) => ['span', { 'data-tile': name }, ['span', { class: 'glyph', 'data-mark': name }]])]]));
  const card = doc.querySelector('[data-setup-checklist]');
  const asked = [];
  const store = new Map(seen ? [['mm.setup.allSetSeen', '1']] : []);
  const ctx = vm.createContext({
    document: doc, URL,
    localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) },
    MM: { api: { get: (url) => {
      asked.push(url);
      const reply = url === '/api/plex/libraries' ? (plex || { libraries: [] }) : answer;
      return reply.error ? Promise.reject(reply) : Promise.resolve(reply);
    } } },
  });
  ctx.window = ctx;
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'settings/setup-checklist.js'), 'utf8'), ctx);
  await settle();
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
    asked, rows, hidden: shut(card), listHidden: shut(list),
    title: card.querySelector('[data-setup-title]').textContent,
    count: card.querySelector('[data-setup-count]').textContent, bar: [bar.value, bar.max],
    seen: store.has('mm.setup.allSetSeen'),
    badge: mark ? mark.textContent : null, badgeLabel: link.getAttribute('aria-label'),
  };
}

const steps = (...states) => ['account', 'plex', 'libraries', 'apps', 'email', 'address']
  .map((name, i) => ({ name, state: states[i] || 'done' }));

const scenarios = {
  partly: () => run({ ok: true, progress: { steps: steps('done', 'done', 'done', 'skipped', 'todo', 'todo'), next: 'email', finished: false } }, false, PLEX),
  plexDown: () => run({ ok: true, progress: { steps: steps('done', 'done', 'done', 'skipped', 'todo', 'todo'), next: 'email', finished: false } }, false, { error: true }),
  appsDone: () => run({ ok: true, progress: { steps: steps('done', 'todo', 'todo', 'done', 'done', 'todo'), next: 'plex', finished: false } }),
  finished: () => run({ ok: true, progress: { steps: steps(), next: null, finished: true } }),
  finishedSeen: () => run({ ok: true, progress: { steps: steps(), next: null, finished: true } }, true),
  undoneSeen: () => run({ ok: true, progress: { steps: steps('done', 'done', 'done', 'done', 'todo'), next: 'email', finished: true } }, true),
  engineTodo: () => run({ ok: true, progress: { steps: steps('done', 'done', 'done', 'todo'), next: 'apps', finished: false } }, false, PLEX, true),
  viewer: () => run({ ok: true, has_users: true }),
  failed: () => run({ error: true }),
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
