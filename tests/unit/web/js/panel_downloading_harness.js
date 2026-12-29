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
      const record = /^\/api\/engine\/(indexers|clients)\/(\d+)$/.exec(url);
      if (method === 'PUT' && record) {
        Object.assign(record[1] === 'clients' ? server.nzbget : server.indexers.find((i) => i.id === Number(record[2])), sent);
      }
      return { ok: true };
    },
  });
  w.held = server;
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
    note: (o) => { w.notes.push(o); return ctx.MM.dom.el('div', 'st-note', o.title); },
  });
  w.notes = [];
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

const problem = (code, about, more) => Object.assign(
  { code, level: 'stop', about, at: 'find', id: about === 'indexer' ? 1 : null, kinds: [], worked: true, text: '' }, more);
/* A page whose first indexer has *code* wrong with it. */
const broken = (code, more) => body({
  indexers: [indexer(1, 'Harbour Index', { state: code })], problems: [problem(code, 'indexer', more)],
});
const lead = (w) => (w.q('.gl-lead h3') || { textContent: '' }).textContent;
const fixField = (w) => w.q('.dl-fix input');
async function submitFix(w, value) {
  await w.type(fixField(w), value);
  w.fire(w.q('.dl-fix'), 'submit');
  await w.advance();
}
const posted = (w) => w.requests.filter((r) => r[0] !== 'GET');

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
      undo: w.says.filter((s) => s.undo).length, says: w.says.map((s) => s.text), text: w.asked[0].text,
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

  // A switch, or a list, changed twice before the first change is answered, and the last one undone.
  async twice({ of }) {
    const w = await page(of === 'list' ? 'downloads/nzbget' : 'downloads/indexer-1');
    const node = w.q(of === 'list' ? 'select' : '[data-f="enabled"]');
    const change = (value) => {
      if (of !== 'list') return w.click(node);
      node.value = value;
      w.fire(node, 'change');
    };
    change('100');
    change('-100');
    await w.advance();
    const sent = w.writes().length;
    w.says[w.says.length - 1].undo();
    await w.advance();
    return w.writes().slice(sent).map((r) => r[2]);
  },

  // The Undo of a change, pressed after a later one of the same value, or one of another.
  async olderUndo({ of, later }) {
    let refuse = false;
    const w = await page(of === 'category' ? 'downloads/library-tv' : 'downloads/nzbget', {
      answer: (method, url) => (method === 'PUT' && refuse ? { fail: 422, error: 'invalid', message: 'No.' } : null),
    });
    const change = async (first) => {
      if (of === 'category') {
        await w.type(field(w, 'cat'), first ? 'one' : 'two');
        await w.press(saveOf(w, 'cat'));
      } else {
        const list = w.q('select[data-f="priority_' + (later === 'other' && !first ? 'auto' : 'user') + '"]') ||
          w.all('select')[later === 'other' && !first ? 1 : 0];
        list.value = first ? '100' : '-100';
        w.fire(list, 'change');
        await w.advance();
      }
      return w.says[w.says.length - 1];
    };
    const older = await change(true);
    let newer = null;
    if (later === 'elsewhere') {
      w.held.nzbget[of === 'category' ? 'category_tv' : 'priority_user'] = of === 'category' ? 'three' : 0;
    } else {
      refuse = later === 'failed';
      newer = await change(false);
      refuse = false;
    }
    const sent = w.writes().length;
    if (later === 'undone') {
      newer.undo();
      await w.advance();
    }
    older.undo();
    await w.advance();
    return { writes: w.writes().slice(sent).map((r) => r[2]), said: w.says[w.says.length - 1].text };
  },

  // Changed twice before the first answer, the first save, or both, turned down.
  async refusedFirst({ of, both = false, none = false }) {
    let puts = 0;
    const places = { category: 'downloads/library-tv', list: 'downloads/nzbget' };
    const w = await page(places[of] || 'downloads/indexer-1', {
      answer: (method) => (method === 'PUT' && !none && (++puts === 1 || both) ? { fail: 422, error: 'invalid', message: 'No.' } : null),
    });
    const node = w.q({ switch: '[data-f="enabled"]', list: 'select', limit: '[data-f="daily_query_limit"]', category: '[data-f="cat"]' }[of]);
    const change = (n) => {
      if (of === 'switch') return w.click(node);
      node.value = { list: ['100', '-100'], limit: ['100', '200'], category: ['one', 'two'] }[of][n];
      if (of !== 'category') return w.fire(node, 'change');
      w.fire(node, 'input');
      w.click(saveOf(w, 'cat'));
    };
    change(0);
    change(1);
    await w.advance();
    const shows = of === 'switch' ? node.getAttribute('aria-checked') : node.value;
    const sent = w.writes().length;
    const said = w.says[w.says.length - 1];
    if (said && said.undo) {
      said.undo();
      await w.advance();
    }
    return { shows, undone: w.writes().slice(sent).map((r) => r[2]) };
  },

  async olderOrder() {
    const w = await page('downloads/order');
    const goesFirst = async (id) => {
      await w.press(w.q('[data-id="' + id + '"]'));
      w.menus[w.menus.length - 1].then('first');
      await w.advance();
      return w.says[w.says.length - 1];
    };
    const older = await goesFirst(2);
    await goesFirst(1);
    older.undo();
    await w.advance();
    return { writes: w.writes().length, said: w.says[w.says.length - 1].text };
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

  async fixkey({ how }) {
    let fixed = false;
    const w = await page('downloads/indexer-1', {
      data: broken('indexer_key'),
      answer: (method, url, sent, server) => {
        if (method === 'PUT') {
          if (how === 'refused') return refusal('key', 'That key is refused, so nothing was saved.');
          fixed = how === 'ok';
          return { indexer: { id: 1 }, checked: how === 'ok' };
        }
        if (method === 'GET' && url === '/api/engine/downloading' && fixed) return body();
        if (method === 'POST' && how === 'silent') return { silent: true };
        if (method === 'POST' && how === 'limited') return { fail: 429, error: 'rate_limited', message: 'Too many tests.' };
        return null;
      },
    });
    const input = fixField(w);
    await submitFix(w, 'made-up-key');
    return {
      sent: posted(w), said: saidAt(w), held: input.value, form: !!w.q('.dl-fix'), title: lead(w),
      toasts: w.says.map((s) => s.text),
    };
  },

  async fixaddress({ typed, what }) {
    const data = broken(what ? 'indexer_address' : 'indexer_never', { what });
    const w = await page('downloads/indexer-1', { data });
    await submitFix(w, typed);
    return { writes: w.writes(), said: saidAt(w) };
  },

  async mapping({ typed, refuse }) {
    const data = body({ problems: [problem('folder_unseen', 'library', { at: 'file', kinds: ['tv'], path: '/share/tv' })] });
    const w = await page('downloads/library-tv', {
      data,
      answer: (method, url) => (refuse && url === '/api/engine/path-mappings' && method === 'POST'
        ? { fail: 422, error: 'not_a_folder', message: 'No folder there.' } : null),
    });
    await submitFix(w, typed);
    return { sent: posted(w), said: saidAt(w), held: (fixField(w) || {}).value };
  },

  async early() {
    const full = broken('indexer_key', { level: 'warn' });
    const w = await page('downloads/indexer-1', {
      data: full,
      answer: (method, url) => {
        if (url.endsWith('?known=true')) return Object.assign(clone(full), { checking: true });
        return url === '/api/engine/downloading' ? { hang: true, then: full } : null;
      },
    });
    await w.type(fixField(w), 'half-a-ke');
    w.release();
    await w.advance();
    const kept = fixField(w).value;
    let held = false;
    w.fire(w.q('.dl-fix'), 'submit', { preventDefault() { held = true; } });
    await w.advance();
    return { kept, held };
  },

  async asking() {
    const w = await page('downloads/nzbget', {
      answer: (method, url) => {
        if (url.endsWith('?known=true')) return body({ checking: true });
        return url === '/api/engine/downloading' ? { hang: true, then: body() } : null;
      },
    });
    const early = lead(w);
    w.release();
    await w.advance();
    return [early, lead(w)];
  },

  async lost() {
    let up = false;
    const w = await page('downloads/nzbget', {
      answer: (method) => (method === 'GET' && !up ? { fail: 500, error: 'server_error', message: 'No.' } : null),
    });
    const failed = w.box.textContent;
    up = true;
    await w.press(w.q('[data-retry]'));
    return { failed, after: lead(w) };
  },

  async stale() {
    let held = false;
    const w = await page('downloads/indexer-1', {
      answer: (method, url) => (held && url === '/api/engine/downloading'
        ? { hang: true, then: body({ indexers: [indexer(1, 'Old Name')] }) } : null),
    });
    const D = w.ctx.MM.panel.downloading;
    held = true;
    D.reload();
    held = false;
    D.reload();
    await w.advance();
    w.release();
    await w.advance();
    return D.data.indexers[0].name;
  },

  async redraw() {
    let later = false;
    const w = await page('downloads/indexer-1', {
      answer: (method, url, sent, server) => { if (later) server.indexers[0].daily_query_limit = 9; return null; },
    });
    await w.type(field(w, 'name'), 'Half typ');
    later = true;
    await w.ctx.MM.panel.downloading.reload();
    await w.advance();
    return field(w, 'name').value;
  },

  async waiting() {
    const busy = body({ problems: [problem('folder_checking', 'library', { level: 'wait', at: 'file', kinds: ['tv'] })] });
    const w = await page('downloads/library-tv', { data: busy });
    const reads = () => w.requests.filter((r) => r[1] === '/api/engine/downloading').length;
    w.doc.hidden = true;
    let before = reads();
    await w.advance(60000);
    const hidden = reads() - before;
    w.doc.hidden = false;
    w.emit('visibilitychange');
    const early = w.box.textContent;
    await w.advance(120000);
    return { hidden, shown: reads() - before, early, late: w.box.textContent, again: !!w.button('Check again') };
  },

  async polls({ of }) {
    const problems = {
      nothing: [],
      away: [problem('library_away', 'library', { level: 'warn', kinds: ['tv'] })],
      setting_up: [problem('category_missing', 'library', { level: 'wait', what: 'setting', kinds: ['tv'] })],
    }[of];
    let over = false;
    const w = await page('downloads', {
      data: body({ problems }), answer: (method, url) => (over && url === '/api/engine/downloading' ? body() : null),
    });
    const reads = () => w.requests.filter((r) => r[1] === '/api/engine/downloading').length;
    const first = reads();
    await w.advance(60000);
    const asked = reads() - first;
    over = true;
    await w.advance(60000);
    const settled = reads();
    await w.advance(60000);
    return { asked, after: reads() - settled };
  },

  async test({ how }) {
    const w = await page('downloads/indexer-1', {
      answer: (method, url) => {
        if (!url.endsWith('/check')) return null;
        return how === 'skipped' ? body({ unchecked: ['indexer-1'] })
          : { fail: 429, error: 'rate_limited', message: 'Too many tests.' };
      },
    });
    await w.press(w.q('[data-act="test"]'));
    await w.press(w.q('[data-act="test"]'));
    const word = w.waited[0];
    return {
      ended: Object.prototype.hasOwnProperty.call(word, 'said'), word: word.said || '', toasts: w.says.map((s) => s.text),
      checks: w.requests.filter((r) => r[1].endsWith('/check')).length,
    };
  },

  async resume({ still }) {
    const data = body({ problems: [problem('nzbget_paused', 'nzbget', { at: 'get' })] });
    const w = await page('downloads/nzbget', {
      data,
      answer: (method, url) => (url.endsWith('/downloading/resume') && still ? clone(data) : null),
    });
    await w.press(w.q('[data-act="resume"]'));
    return { sent: posted(w), errors: w.says.filter((s) => s.error).map((s) => s.text) };
  },

  async eyes({ place }) {
    const w = await page(place, { data: body(place === 'downloads/nzbget' ? { nzbget: null } : {}) });
    const eye = w.q('.pwd-eye');
    const input = eye.parentNode.querySelector('input');
    w.click(eye);
    return { name: eye.getAttribute('aria-label'), input: input.getAttribute('data-f'), type: input.getAttribute('type') };
  },

  async date({ half }) {
    const data = body({ indexers: [indexer(1, 'Harbour Index', { expires_on: '2027-02-20', expires_in: 70 })] });
    const w = await page('downloads/indexer-1', { data });
    const input = field(w, 'exp');
    if (half) input.validity = { badInput: true };
    await w.type(input, '', 'change');
    return { writes: w.writes(), said: saidAt(w) };
  },

  async fields() {
    const w = await page('downloads/indexer-1');
    const save = async (f, value) => {
      await w.type(field(w, f), value);
      await w.press(saveOf(w, f));
    };
    await save('cats', 'films');
    await save('path', 'nab/api');
    const unsent = w.writes().length;
    await save('name', 'Renamed');
    await save('cats', '2000, 5000');
    await save('path', '/nab/api');
    await w.type(field(w, 'exp'), '2027-03-01', 'change');
    await w.type(field(w, 'daily_grab_limit'), '25', 'change');
    await save('name', '');
    return { unsent, bodies: w.writes().map((r) => r[2]) };
  },

  async addwhole() {
    const w = await page('downloads/indexer-new');
    await w.type(field(w, 'url'), 'https://index.example.com/nab/api?apikey=made-up-key');
    const split = ['url', 'key', 'path', 'name'].map((f) => field(w, f).value);
    await w.type(field(w, 'url'), 'https://lantern.example.com');
    const followed = field(w, 'name').value;
    await w.type(field(w, 'name'), 'Mine');
    await w.type(field(w, 'url'), 'https://beacon.example.com');
    const own = field(w, 'name').value;
    await w.type(field(w, 'exp'), '2027-03-01');
    await w.type(field(w, 'cats'), '2000,5000');
    w.fire(w.q('form'), 'submit');
    await w.advance();
    return { split, followed, own, post: w.writes()[0] };
  },

  async limits() {
    const out = {};
    for (const [name, more] of Object.entries({
      few: { daily_query_limit: 2 },
      few_no_releases: { daily_query_limit: 2, rss_enabled: false },
      enough: {},
      spent: { daily_query_limit: 1, used: { searches: 23, downloads: 0 } },
    })) {
      const w = await page('downloads/indexer-1', { data: body({ indexers: [indexer(1, 'Harbour Index', more)] }) });
      out[name] = w.box.textContent;
    }
    return out;
  },

  async headings() {
    const out = [];
    for (const code of ['indexer_used_up', 'indexer_key']) {
      out.push(lead(await page('downloads/indexer-1', { data: broken(code) })));
    }
    return out;
  },

  async refusedconnect() {
    const w = await page('downloads/nzbget', {
      data: body({ nzbget: null }),
      answer: (method, url) => (method === 'POST' && url === '/api/engine/clients'
        ? refusal('password', 'NZBGet refuses the login, so nothing was saved.') : null),
    });
    await w.type(field(w, 'url'), 'http://nzbget.example.com:6789');
    await w.type(field(w, 'key'), 'wrong');
    w.fire(w.q('form'), 'submit');
    await w.advance();
    const input = field(w, 'key');
    return { said: saidAt(w), wrong: input.getAttribute('aria-invalid'), held: input.value, gone: w.gone };
  },

  async changed({ lost }) {
    const w = await page('downloads/nzbget', { answer: (method) => (method === 'PUT' && lost ? { silent: true } : null) });
    await w.type(field(w, 'user'), 'other');
    await w.press(saveOf(w, 'user'));
    const user = w.writes()[0];
    await w.press(w.q('[data-act="password"]'));
    w.sheets[0].input.value = 'made-up-password';
    w.sheets[0].submit();
    await w.advance();
    return { user, password: w.writes()[1], toasts: w.says.map((s) => s.text) };
  },

  async proven() {
    const w = await page('downloads/nzbget', { data: body({ proven_at: '2026-12-03T10:00:00+00:00' }) });
    return w.box.textContent;
  },

  async ownfolder() {
    const data = body({
      libraries: [
        { kind: 'movie', folder: null, more: 0, state: 'no_folder' },
        Object.assign(library('tv'), { state: 'may_not_delete' }),
        { kind: 'anime', folder: null, more: 0, state: 'with_tv' },
      ],
      problems: [problem('may_not_delete', 'library', {
        level: 'warn', at: 'file', kinds: ['movie', 'tv'], path: '/media/movie', folders: [['movie', '/media/movie'], ['tv', '/media/tv']],
      })],
    });
    const out = {};
    for (const kind of ['movie', 'tv', 'anime']) {
      const w = await page('downloads/library-' + kind, { data });
      out[kind] = w.q('.gl-lead').textContent;
    }
    return out;
  },

  async answers() {
    const w = await page('downloads');
    const three = (more) => ({
      indexers: ['Beacon', 'Copper', 'Harbor'].map((name, n) => indexer(n + 1, name, more[n])),
    });
    return [
      three([{ priority: 1, enabled: false }, { priority: 2 }, { priority: 3 }]),
      three([{ priority: 2 }, { priority: 2 }, { priority: 1, enabled: false }]),
      three([{ enabled: false }, {}, { enabled: false }]),
      three([{ enabled: false }, { enabled: false }, { enabled: false }]),
    ].map((data) => w.ctx.MM.panel.downloading.order.answer(data));
  },

  async together() {
    const data = body({ indexers: [indexer(1, 'Harbour Index', { priority: 1 }), indexer(2, 'Northgate', { priority: 2 })] });
    const w = await page('downloads/order', { data });
    await w.press(w.q('[data-id="2"]'));
    w.menus[0].then('all');
    await w.advance();
    return w.writes();
  },

  async held() {
    let name = 'Northgate';
    const w = await page('downloads/order', {
      answer: (method, url, sent, server) => { if (server.indexers) server.indexers[1].name = name; return null; },
    });
    const board = w.q('#or');
    const event = (type, target) => (board.listeners[type] || []).forEach((fn) => fn({
      type, target, dataTransfer: { setData() {} }, preventDefault() {},
    }));
    const reload = async () => { await w.ctx.MM.panel.downloading.reload(); await w.advance(); return board.textContent; };
    event('dragstart', w.q('[data-id="2"]'));
    name = 'Renamed';
    const during = await reload();
    event('dragend', board);
    return { during, after: await reload() };
  },

  async over({ what, code }) {
    const w = await page('downloads', { data: body({ problems: [problem(code, 'folders', { level: 'setup', what })] }) });
    const { title, text, action } = w.notes[0];
    return { title, text, go: action.go };
  },
});
