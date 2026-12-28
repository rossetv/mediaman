// Runs the Downloads page's scripts of indexers, order, NZBGet and folders on the panel's shared
// world, one scenario a run, and prints what it gives. Usage: node <this> <scenario> [json]
'use strict';
const { world, run, clone } = require('./panel_shared_world.js');
const { Node, settle } = require('./fake_dom.js');

const SCRIPTS = ['panel/save.js', 'panel/controls.js', 'panel/services.js', 'settings/downloading/words.js',
  'settings/downloading/connect.js'].concat(
  ['core', 'summary', 'fix', 'order', 'home', 'indexer', 'nzbget', 'library'].map((n) => 'panel/downloading/' + n + '.js'));

/* Enough of innerHTML for what the views write: tags, attributes and text. */
const ENTITIES = { '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#39;': "'" };
const plain = (text) => text.replace(/&(amp|lt|gt|quot|#39);/g, (e) => ENTITIES[e]);
function parse(doc, into, html) {
  const open = [into];
  const re = /<\/([\w-]+)>|<([\w-]+)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g;
  let m;
  while ((m = re.exec(html))) {
    if (m[1]) open.pop();
    else if (m[5]) open[open.length - 1].appendChild(doc.createTextNode(plain(m[5])));
    else {
      const node = doc.createElement(m[2]);
      (m[3].match(/[\w-]+(?:="[^"]*")?/g) || []).forEach((a) => {
        const [, k, v] = /^([\w-]+)(?:="([^"]*)")?$/.exec(a);
        node.setAttribute(k, plain(v || ''));
      });
      open[open.length - 1].appendChild(node);
      if (!m[4] && !/^(input|br|img)$/.test(m[2])) open.push(node);
    }
  }
}
Object.defineProperty(Node.prototype, 'innerHTML', { set(html) { this.textContent = ''; parse(this.ownerDocument, this, String(html)); } });
/* A field's value: what was typed, else what its markup gave it. */
Object.defineProperty(Node.prototype, 'value', {
  get() { return this.typed !== undefined ? this.typed : this.getAttribute('value') || ''; },
  set(v) { this.typed = String(v); },
});

const NOW = '2026-12-12T13:12:00+00:00';
const indexer = (id, name, more) => Object.assign({
  id, name, base_url: 'https://' + name.toLowerCase().replace(/\s/g, '-') + '.example.com', api_path: '/api', categories: [],
  priority: 25, rss_enabled: true, search_enabled: true, enabled: true, has_key: true, expires_on: null, expires_in: null,
  daily_query_limit: 500, daily_grab_limit: null, used: { searches: 57, downloads: 3 }, state: 'ok',
  searched_at: '2026-12-12T13:04:00+00:00', read_at: null,
}, more);
const CLIENT = {
  id: 2, url: 'http://nzbget.example.com:6789', username: 'mediaman', enabled: true, has_password: true,
  priority_user: 50, priority_auto: 0, category_movie: '', category_tv: '', category_anime: '', state: 'ok',
  history_days: 30, under_way: 2,
};
const library = (kind) => ({
  kind, folder: '/media/' + kind, more: 0, category: 'mm-' + kind, dest_dir: '/media/' + kind + '/.in', state: 'ok',
});
function body(more) {
  return Object.assign({
    ok: true, state: 'ready', now: NOW, today: '2026-12-12', email: true, problems: [],
    indexers: [indexer(1, 'Harbour Index'), indexer(2, 'Northgate', { expires_on: '2027-02-20', expires_in: 70 })],
    nzbget: CLIENT, libraries: [library('movie'), library('tv'), library('anime')],
  }, more);
}

const PLACES = ['downloads/indexer-*', 'downloads/indexer-new', 'downloads/order', 'downloads/nzbget',
  'downloads/library-movie', 'downloads/library-tv', 'downloads/library-anime'];

/* *answer(method, url, body, w)* overrides what the server gives. */
async function page(place, { data = body(), answer = () => null, mappings = [] } = {}) {
  const server = clone(data);
  const w = world({
    scripts: [],
    routes: (method, url, sent) => {
      const given = answer(method, url, sent, server);
      if (given) return given;
      if (method === 'GET' && url.startsWith('/api/engine/downloading')) return server;
      if (method === 'GET' && url === '/api/engine/path-mappings') return { mappings };
      if (url.endsWith('/downloading/check')) return server;
      if (url === '/api/engine/indexers/order') {
        sent.levels.forEach((ids, n) => ids.forEach((id) => { server.indexers.find((i) => i.id === id).priority = n + 1; }));
      }
      return { ok: true };
    },
  });
  const { ctx, doc } = w;
  ctx.MM.api.delete = (url) => ctx.MM.api.put(url, 'DELETE');
  w.says = [];
  w.menus = [];
  w.gone = [];
  w.copied = [];
  Object.assign(ctx.MM.parts, {
    say: (text, o) => w.says.push({ text, undo: o && o.undo, error: !!(o && o.error) }),
    menu: (button, items, now, then) => w.menus.push({ items, then }),
    more: () => ({ set() {} }),
    note: (o) => ctx.MM.dom.el('div', 'st-note', o.title),
  });
  ctx.MM.you = {
    shown: () => true, retitle() {}, frame() {}, go: (path) => w.gone.push(path), up: () => w.gone.push('up'),
  };
  ctx.MM.dom.copyText = (text) => { w.copied.push(text); return Promise.resolve(); };

  const pane = w.build(['div', { 'data-you-group': 'downloads' },
    ['div', { class: 'you-view', 'data-view': 'downloads' }, ['div', { class: 'setg-pg' }, ['div', { 'data-dl-settings': '' }]]]]
    .concat(PLACES.map((p) => ['div', { class: 'you-view', 'data-view': p }])));
  const fs = require('fs');
  const vm = require('vm');
  const path = require('path');
  SCRIPTS.forEach((file) => vm.runInContext(
    fs.readFileSync(path.resolve(__dirname, '../../../../src/mediaman/web/static/js', file), 'utf8'), ctx));
  w.emit('mm:you-shown', { group: 'downloads', path: place });
  await w.advance();

  const box = pane.querySelector('.you-view[data-view="' + place + '"]') ||
    pane.querySelector('.you-view[data-view="downloads/indexer-*"]');
  w.box = box;
  w.q = (sel) => box.querySelector(sel);
  w.all = (sel) => box.querySelectorAll(sel);
  w.button = (words) => box.querySelectorAll('button').find((b) => b.textContent === words);
  w.writes = () => w.requests.filter((r) => r[0] !== 'GET' && !r[1].endsWith('/check'));
  w.type = async (node, value, kind = 'input') => {
    node.value = value;
    w.fire(node, kind);
    await w.advance(900);
  };
  w.press = async (node) => { w.click(node); await w.advance(); };
  return w;
}

const texts = (list) => list.map((n) => n.textContent);
const field = (w, f) => w.q('[data-f="' + f + '"]');
const saveOf = (w, f) => field(w, f).parentNode.querySelector('button');
const saidAt = (w) => texts(w.all('.st-said')).join('');
const changes = (w) => w.all('button').concat(w.all('input')).filter((n) => !n.hasAttribute('data-changes'))
  .map((n) => n.textContent || n.getAttribute('data-f') || n.getAttribute('class'));

const refusal = (name, message) => ({ fail: 422, error: 'not_working', message, data: { field: name, message } });

run({
  async words() {
    const w = await page('downloads');
    return w.ctx.MM.settings.downloadingWords.codes;
  },

  async checking() {
    const busy = body({ problems: [{ code: 'folder_checking', level: 'wait', about: 'library', at: 'file', id: null, kinds: ['tv'], text: '' }] });
    const w = await page('downloads', { data: busy });
    const reads = () => w.requests.filter((r) => r[1] === '/api/engine/downloading').length;
    const first = reads();
    await w.advance(9000);
    const asked = reads() - first;
    await w.advance(120000);
    const all = reads() - first;
    await w.advance(120000);
    return { asked, all, later: reads() - first };
  },

  async gone() {
    const w = await page('downloads/indexer-9');
    await w.advance(10);
    return w.gone;
  },

  async renew() {
    const data = body({
      today: '2028-02-01',
      indexers: [indexer(1, 'Harbour Index', { state: 'indexer_expiring', expires_on: '2028-02-29', expires_in: 28 })],
      problems: [{ code: 'indexer_expiring', level: 'warn', about: 'indexer', at: 'find', id: 1, days: 28, kinds: [], text: '' }],
    });
    const w = await page('downloads/indexer-1', { data });
    await w.press(w.q('[data-act="renew:1"]'));
    w.says[w.says.length - 1].undo();
    await w.advance();
    return w.writes();
  },

  async home({ many }) {
    const data = body(many ? { indexers: [1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => indexer(n, 'Index ' + n)) } : {});
    const w = await page('downloads', { data });
    const out = {
      heads: texts(w.all('.yo-group__head')),
      rows: w.all('[data-you-go]').map((b) => [b.getAttribute('data-you-go'), b.textContent]),
      changes: changes(w).length,
      unmarked: w.all('[data-act]').filter((b) => !b.hasAttribute('data-changes')).map((b) => b.getAttribute('data-act')),
    };
    await w.press(w.q('[data-act="check:all"]'));
    out.checked = w.requests.filter((r) => r[1].endsWith('/check'));
    if (many) {
      await w.press(w.q('[data-act="all"]'));
      out.after = w.all('[data-you-go]').length;
    }
    return out;
  },

  async trouble() {
    const data = body({
      nzbget: null,
      problems: [{ code: 'no_folders', level: 'setup', about: 'folders', at: 'file', id: null, kinds: [], text: '' }],
      indexers: [indexer(1, 'Harbour Index', { state: 'indexer_key' })],
    });
    data.problems.push({ code: 'indexer_key', level: 'stop', about: 'indexer', at: 'find', id: 1, kinds: [], text: '' });
    const w = await page('downloads', { data });
    return {
      note: texts(w.all('.st-note')),
      rows: w.all('[data-you-go]').map((b) => [b.getAttribute('data-you-go'), b.textContent]),
    };
  },

  async indexer() {
    const w = await page('downloads/indexer-1');
    const out = { unmarked: changes(w).filter((t) => t !== 'More'), title: w.q('h3').textContent };
    await w.press(w.q('[data-f="enabled"]'));
    out.switched = w.writes();
    const said = w.says[w.says.length - 1];
    said.undo();
    await w.advance();
    out.undone = w.writes().slice(1);
    return out;
  },

  async limit({ value }) {
    const w = await page('downloads/indexer-1');
    await w.type(field(w, 'daily_query_limit'), value, 'change');
    return { writes: w.writes(), said: saidAt(w) };
  },

  async address({ refuse, typed }) {
    const w = await page('downloads/indexer-1', {
      answer: (method) => (method === 'PUT' && refuse ? refusal('address', 'There is no site called that, so nothing was changed.') : null),
    });
    await w.type(field(w, 'url'), typed);
    const before = w.writes().length;
    await w.press(saveOf(w, 'url'));
    return { before, writes: w.writes(), said: saidAt(w), held: field(w, 'url').value };
  },

  async key({ answer: how }) {
    const w = await page('downloads/indexer-1', {
      answer: (method) => {
        if (method !== 'PUT') return null;
        if (how === 'refused') return refusal('key', 'Harbour Index refuses your key, so nothing was changed.');
        return how === 'lost' ? { silent: true } : null;
      },
    });
    await w.press(w.q('[data-act="key"]'));
    const sheet = w.sheets[0];
    sheet.input.value = 'made-up-key';
    sheet.submit();
    await w.advance();
    return {
      title: sheet.options.title, open: sheet.open, writes: w.writes(),
      said: texts(sheet.el.querySelectorAll('.st-said')).join(''), says: w.says.map((s) => s.text),
    };
  },

  async remove({ yes, of }) {
    const w = await page(of === 'nzbget' ? 'downloads/nzbget' : 'downloads/indexer-1');
    w.answerYes = yes;
    await w.press(w.q('[data-act="remove"]'));
    return {
      asked: w.asked.map((a) => [a.title, a.ok, a.danger]), writes: w.writes(), gone: w.gone,
      undo: w.says.filter((s) => s.undo).length, says: w.says.map((s) => s.text),
    };
  },

  async add({ url, key, refuse }) {
    const w = await page('downloads/indexer-new', {
      answer: (method, at, sent, server) => {
        if (method !== 'POST' || at !== '/api/engine/indexers') return null;
        if (refuse) return refusal('key', 'That key is refused, so nothing was saved.');
        server.indexers.push(indexer(3, sent.name));
        return { indexer: { id: 3 }, ok: true };
      },
    });
    const form = w.q('form');
    await w.type(field(w, 'url'), url);
    await w.type(field(w, 'key'), key);
    w.fire(form, 'submit');
    await w.advance();
    return { name: field(w, 'name').value, writes: w.writes(), said: saidAt(w), gone: w.gone, says: w.says.map((s) => s.text) };
  },

  async order({ how, refuse }) {
    const w = await page('downloads/order', {
      answer: (method) => (method === 'PUT' && refuse ? { fail: 409, error: 'stale', message: 'The indexers have changed.' } : null),
    });
    const out = { unmarked: w.all('[data-id]').filter((b) => !b.hasAttribute('data-changes')).length };
    await w.press(w.q('[data-id="2"]'));
    out.menu = w.menus[0].items.map((i) => i.label);
    w.menus[0].then(how);
    await w.advance();
    out.writes = w.writes();
    out.titles = texts(w.all('.gl-title'));
    const said = w.says[w.says.length - 1];
    if (said.undo) {
      said.undo();
      await w.advance();
      out.undone = w.writes().slice(1);
    }
    return out;
  },

  async drag({ resting }) {
    const w = await page('downloads/order', { data: body() });
    const row = w.q('[data-id="2"]');
    if (resting) row.setAttribute('aria-disabled', 'true');
    let stopped = false;
    const board = w.q('#or');
    const data = { setData() {}, };
    const event = (type, target) => (board.listeners[type] || []).forEach((fn) => fn({
      type, target, dataTransfer: data, preventDefault: () => { stopped = stopped || type === 'dragstart'; },
    }));
    event('dragstart', row);
    event('drop', w.q('[data-to="first"]'));
    await w.advance();
    return { stopped, writes: w.writes() };
  },

  async nzbget() {
    const w = await page('downloads/nzbget');
    const out = { unmarked: changes(w).filter((t) => t !== 'More'), title: w.q('h3').textContent };
    const select = w.q('select');
    select.value = '100';
    w.fire(select, 'change');
    await w.advance();
    out.priority = w.writes();
    const from = field(w, 'from');
    await w.type(from, '/downloads');
    await w.type(field(w, 'to'), '/media/downloads');
    await w.press(w.q('[data-f="save-folders"]'));
    out.folders = w.writes().slice(1);
    await w.press(w.q('[data-act="password"]'));
    out.password = w.sheets[0].options.title;
    return out;
  },

  async connect({ url }) {
    const w = await page('downloads/nzbget', {
      data: body({ nzbget: null }),
      answer: (method, at, sent, server) => {
        if (method !== 'POST' || at !== '/api/engine/clients') return null;
        server.nzbget = CLIENT;
        return { client: { id: 2 }, ok: true };
      },
    });
    await w.type(field(w, 'url'), url);
    w.fire(w.q('form'), 'submit');
    await w.advance();
    return { writes: w.writes(), said: saidAt(w), gone: w.gone };
  },

  async library() {
    const w = await page('downloads/library-tv');
    const out = { unmarked: changes(w).filter((t) => t !== 'More' && t !== 'Copy' && t !== 'Change') };
    await w.press(w.all('button').filter((b) => b.textContent === 'Copy')[0]);
    out.copied = w.copied;
    await w.type(field(w, 'cat'), 'mine');
    out.before = w.writes().length;
    await w.press(saveOf(w, 'cat'));
    out.writes = w.writes();
    await settle();
    return out;
  },
});
