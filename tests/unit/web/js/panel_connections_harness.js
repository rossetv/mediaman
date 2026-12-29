// Runs panel/connections.js over the pane as served, with the real MM.save, services and controls.
// Usage: node panel_connections_harness.js <scenario> <json: {html, stored, held, tests}>
'use strict';
const { load } = require('./setup_dom');
const { Node, settle, fire } = require('./fake_dom');

const [scenario, raw] = process.argv.slice(2);
const given = JSON.parse(raw);
const MASKED = ['plex_token', 'tmdb_read_token', 'omdb_api_key'];

async function open() {
  const server = { ...given.stored };
  const toasts = [], confirms = [], sheets = [];
  const feed = { state: null, subscribers: [] };
  const answers = {
    'GET /api/settings': () => Object.fromEntries(Object.entries(server).map(([k, v]) => [k, MASKED.includes(k) && v ? '****' : v])),
    'PUT /api/settings': (body) => { Object.assign(server, body); if (server.omdb_api_key === '__CLEAR__') server.omdb_api_key = ''; return { ok: true }; },
    'GET /api/panel/connections': () => ({ checked_at: null, plex_reached_at: null, trouble: null, failing: {}, ...given.held }),
  };
  for (const service of ['plex', 'tmdb', 'omdb']) {
    const how = (given.tests || {})[service];
    for (const url of ['', '?auto=1']) {
      answers['POST /api/settings/test/' + service + url] = () => (how ? { fail: how } : { ok: true });
    }
  }
  const page = load([
    (win) => {
      win.location = { pathname: '/', search: '' };
      win.CustomEvent = class { constructor(type, init) { this.type = type; this.detail = init.detail; } };
      win.document.dispatchEvent = (e) => (win.document.listeners[e.type] || []).slice().forEach((fn) => fn(e));
      win.document.documentElement.classList.add('has-you');
      win.MM.downloading = {
        subscribe: (fn) => feed.subscribers.push(fn),
        last: () => feed.state,
      };
      const you = win.document.createElement('div');
      you.setAttribute('id', 'you');
      you.innerHTML = given.html;
      win.document.body.appendChild(you);
      win.MM.parts = {
        say: (text, o) => toasts.push({ text, undo: !!(o && o.undo) }),
        confirm: (o) => { confirms.push(o.title); return Promise.resolve(true); },
        sheet: (o) => { sheets.push(o.title); return {}; },
        note: (o) => { const n = win.document.createElement('div'); n.textContent = o.title + '. ' + o.text; return n; },
        wait: () => () => {},
      };
    },
    'panel/save.js', 'panel/services.js', 'panel/controls.js', 'panel/connections.js',
  ], answers);
  const { doc, click } = page;
  const q = (s) => doc.body.querySelector(s);
  const show = async (path) => {
    fire(doc, doc.body, 'mm:you-shown', { detail: { group: 'connections', path, view: path } });
    for (let i = 0; i < 5; i++) await settle();
  };
  return {
    ...page, server, toasts, confirms, sheets, q, show,
    downloads: (outage) => {
      feed.state = { chip: outage ? { outage } : null };
      feed.subscribers.forEach((fn) => fn(feed.state));
    },
    text: (s) => q(s).textContent,
    press: async (node) => { click(doc, node); for (let i = 0; i < 5; i++) await settle(); },
    puts: () => page.calls.filter((c) => c[0] === 'PUT').map((c) => c[2]),
  };
}

const lead = (t) => ({
  title: t.text('#cn-t'), when: t.q('#cn-when').hidden ? '' : t.text('#cn-when'),
  again: !t.q('#cn-again').hidden,
});

// Every button and field under *root*, by name: those marked as changing something and the rest.
function controls(root) {
  const out = { changes: [], leads: [] };
  ['button', 'input', 'select', 'textarea'].forEach((tag) => root.querySelectorAll(tag).forEach((n) => {
    const data = ['data-newkey', 'data-forget', 'data-test-service'].filter((a) => n.getAttribute(a) !== null)[0];
    const name = data ? data + '=' + n.getAttribute(data)
      : n.getAttribute('id') || n.getAttribute('aria-controls') || n.getAttribute('aria-label') || n.getAttribute('name') || n.textContent;
    out[n.getAttribute('data-changes') === null ? 'leads' : 'changes'].push(name);
  }));
  out.changes.sort();
  out.leads.sort();
  return out;
}

const scenarios = {
  async controls() {
    const t = await open();
    await t.show('settings/connections');
    return controls(t.q('#you'));
  },
  async status() {
    const t = await open();
    await t.show('settings/connections');
    return {
      ...lead(t),
      plex: t.text('#cn-plex .sub'),
      subs: ['plex', 'tmdb', 'omdb'].map((s) => t.text('#cn-' + s + ' .sub')),
      omdb: { setUp: !t.q('#cn-set').hidden },
      trouble: t.text('#cn-trouble'),
      mail: t.text('#cn-mail'),
      leads: t.doc.body.querySelectorAll('[data-leads]').map((n) => n.textContent),
    };
  },
  async elsewhere() {
    const t = await open();
    await t.show('settings/connections');
    const read = () => ({
      ...lead(t),
      amber: t.q('#cn-t').classList.contains('gl-amber'),
      open: t.q('#cn-open').hidden ? '' : [t.text('#cn-open'), t.q('#cn-open').getAttribute('href')],
      rows: t.doc.body.querySelectorAll('[data-leads]').filter((n) => n.classList.contains('gl-amber')).map((n) => n.textContent),
    });
    const before = read();
    t.downloads('client');
    const down = read();
    t.downloads('');
    return { before, down, back: read() };
  },
  async address() {
    const t = await open();
    await t.show('settings/connections');
    const input = t.q('#cn-address input');
    input.value = 'https://mediaman.example.com';
    fire(t.doc, input, 'input');
    const unsaved = t.puts().length;
    await t.press(t.q('#cn-address button'));
    await t.tick();
    return { unsaved, puts: t.puts(), said: t.toasts.map((x) => x.text) };
  },
  async omdb() {
    const t = await open();
    await t.show('settings/connections');
    await t.press(t.q('[data-forget="omdb"]'));
    await t.tick();
    for (let i = 0; i < 5; i++) await settle();
    return { confirms: t.confirms, puts: t.puts(), said: t.toasts, setUp: !t.q('#cn-set').hidden };
  },
  async place() {
    const t = await open();
    await t.show('settings/connections/tmdb');
    return { open: t.doc.body.querySelectorAll('.intg-card:not(.is-collapsed)').map((n) => n.getAttribute('id')) };
  },
  async setUp() {
    const t = await open();
    await t.show('settings/connections');
    await t.press(t.q('#cn-omdb .intg-card-hd'));
    return { sheets: t.sheets };
  },
};

scenarios[scenario]().then((out) => { process.stdout.write(JSON.stringify(out)); }, (e) => { console.error(e.stack); process.exit(1); });
