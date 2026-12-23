// Runs Settings, Downloading's views of an indexer, NZBGet and a library on the real frame of views
// and the real fetch wrapper against the small fake DOM, and prints every scenario's outcome as one
// JSON object. Usage: node settings_downloading_views_harness.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const SCRIPTS = ['core/api.js', 'core/dom.js', 'settings/views.js'].concat(
  ['words', 'core', 'fix', 'order', 'home', 'connect', 'indexer', 'nzbget', 'library'].map((n) => 'settings/downloading/' + n + '.js'),
);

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
      if (node.hasAttribute('hidden')) node.hidden = true;
      open[open.length - 1].appendChild(node);
      if (!m[4] && !/^(input|br|img)$/.test(m[2])) open.push(node);
    }
  }
}
Object.defineProperty(Node.prototype, 'innerHTML', { set(html) { this.textContent = ''; parse(this.ownerDocument, this, String(html)); } });
/* The save button's spinner, put before its words. */
Node.prototype.insertAdjacentHTML = function (where, html) {
  const box = this.ownerDocument.createElement('div');
  parse(this.ownerDocument, box, html);
  box.childNodes.slice().reverse().forEach((n) => this.prepend(n));
};
/* The fake DOM reads no digit in a tag's name. */
const matches = Node.prototype.matches;
Node.prototype.matches = function (sel) { return sel === 'h2' ? this.tagName === 'H2' : matches.call(this, sel); };
/* A field's value: what was typed, else what its markup gave it. */
Object.defineProperty(Node.prototype, 'value', {
  get() {
    if (this.typed !== undefined) return this.typed;
    if (this.tagName !== 'SELECT') return this.getAttribute('value') || '';
    const options = this.querySelectorAll('option');
    return (options.filter((o) => o.hasAttribute('selected'))[0] || options[0]).getAttribute('value');
  },
  set(v) { this.typed = String(v); },
});

const NOW = '2026-12-22T13:12:00+00:00';
const INDEXER = {
  id: 1, name: 'Example', base_url: 'https://example.test', api_path: '/api', categories: [], priority: 30,
  rss_enabled: true, search_enabled: true, enabled: true, has_key: true, expires_on: '2027-01-03', expires_in: 12,
  daily_query_limit: 1000, daily_grab_limit: null, used: { searches: 412, downloads: 3 }, state: 'ok',
  searched_at: '2026-12-22T13:04:00+00:00', read_at: null,
};
const CLIENT = {
  id: 2, url: 'http://nzbget.test:6789', username: 'mediaman', enabled: true, has_password: true, priority_user: 50,
  priority_auto: 7, state: 'ok', history_days: 30, under_way: 0, can_add_categories: true,
};
const LIBRARY = { kind: 'tv', folder: '/media/tv', more: 0, category: 'mm-tv', own: false, dest_dir: '/media/tv/.mediaman-incoming/mm-tv', state: 'ok' };

function problem(code, more) {
  const about = /^nzbget/.test(code) ? 'nzbget' : /^indexer_/.test(code) ? 'indexer' : 'library';
  return Object.assign({
    code, level: 'stop', at: { nzbget: 'get', indexer: 'find', library: 'file' }[about], about,
    id: about === 'indexer' ? 1 : null, name: about === 'indexer' ? 'Example' : null, kinds: [], worked: false,
    since: null, until: null, what: null, path: null, days: null, text: 'Server words.',
  }, more);
}

function body(more) {
  return Object.assign({
    ok: true, mode: 'on', state: 'ready', now: NOW, today: '2026-12-22', email: true, problems: [], indexers: [INDEXER],
    nzbget: CLIENT, libraries: [LIBRARY],
  }, more);
}

/* The pane opened at *view*; `answer(method, url, body)` gives what each later request gets. */
async function page(view, first, answer = () => undefined) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { class: 'setg-pg', 'data-stx': '' },
    ['div', { class: 'stx__body' },
      ['section', { class: 'stx-sec', 'data-sec': 'downloading', 'data-title': 'Downloading' }, ['div', { 'data-downloading': '' }]]]]));
  doc.body.appendChild(build(doc, ['div', { id: 'setg-downloading-bar' }, ['b', { class: 'sb-msg' }], ['span', { class: 'stx-save__note' }],
    ['button', { 'data-discard': '' }], ['button', { 'data-save': '' }]]));
  const seen = { requests: [], toasts: [], steps: [], asked: [], confirms: [], outliving: [] };
  const onWindow = {};
  const timers = [];
  let read = first;
  let at = view;
  const ctx = {
    document: doc, console, URL, URLSearchParams, navigator: {},
    CustomEvent: class { constructor(type) { this.type = type; } },
    location: { pathname: '/', search: '', href: 'http://app.test/', origin: 'http://app.test' },
    addEventListener(type, fn) { (onWindow[type] = onWindow[type] || []).push(fn); }, removeEventListener() {},
    setTimeout: (fn) => timers.push(fn), clearTimeout: (id) => { if (id) timers[id - 1] = null; },
    matchMedia: () => ({ matches: false }), requestAnimationFrame: (fn) => fn(),
    fetch: (url, opts) => {
      const sent = opts.body ? JSON.parse(opts.body) : null;
      seen.requests.push([opts.method, url].concat(sent ? [sent] : []));
      if (opts.keepalive) seen.outliving.push(sent);
      let got = answer(opts.method, url, sent);
      if (got === 'never') return new Promise(() => {});
      if (got === undefined) got = url === '/api/engine/downloading' ? read : url === '/api/engine/path-mappings' ? { mappings: [] } : { ok: true };
      // Whatever answered with the whole page is what a later read gives.
      if (got.problems) read = got;
      const status = got.status || 200;
      return Promise.resolve({ ok: status < 400, status, redirected: false, json: () => Promise.resolve(got) });
    },
  };
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance;
  doc.dispatchEvent = () => {};
  ctx.UIFeedback = {
    error: (m) => seen.toasts.push(m),
    toast: (m, how) => seen.toasts.push({ message: m, action: how.action }),
    confirm: (how) => { seen.confirms.push(how.title + ' ' + how.body); return Promise.resolve(true); },
  };
  const shown = (to) => (doc.listeners['mm:you-shown'] || []).slice().forEach((fn) => fn({ detail: { group: 'settings', view: to } }));
  ctx.MM = {
    reauth: { run: (fn, words) => { seen.asked.push(words && words.title); return fn(); } },
    you: {
      go: (to, how) => { seen.steps.push((how && how.replace ? 'replace ' : 'go ') + to); at = to; shown(to); },
      up: () => { at = at.split('/').slice(0, -1).join('/'); seen.steps.push('up'); shown(at); },
      shown: () => true,
      retitle() {},
    },
    settings: {},
  };
  vm.createContext(ctx);
  require('./fake_reach')(ctx);
  SCRIPTS.forEach((s) => vm.runInContext(fs.readFileSync(path.join(JS, s), 'utf8'), ctx, { filename: s }));
  const D = ctx.MM.settings.downloading;
  D.init();
  shown(view);
  await settle();

  /* The view on show: the last panel there is. */
  const top = () => { const all = doc.querySelectorAll('[data-downloading]'); return all[all.length - 1]; };
  const $ = (s) => top().querySelector(s);
  const own = () => $('[data-own]');
  const field = (f) => $('[data-f="' + f + '"]') || {};
  const bar = () => doc.getElementById('setg-downloading-bar');
  return {
    D, W: ctx.MM.settings.downloadingWords, doc, seen, $, field, top, ctx,
    async leavePage() { (onWindow.pagehide || []).forEach((fn) => fn({})); await settle(); },
    async hidePage() { doc.hidden = true; (doc.listeners.visibilitychange || []).slice().forEach((fn) => fn({})); await settle(); },
    title: () => (own() ? own().querySelector('.dlg-now__t').textContent : null),
    own: () => (own() ? own().textContent : ''),
    text: () => top().textContent,
    async type(f, value, how = 'input') { const i = field(f); i.value = value; fire(doc, i, how); await settle(); },
    async press(sel) { click(doc, $(sel)); await settle(); },
    async save() { click(doc, bar().querySelector('[data-save]'), { detail: 1 }); await settle(); },
    async submit(sel) { fire(doc, $(sel), 'submit'); await settle(); },
    async read(data) { read = data; D.reload(); await settle(); },
    /* Runs what waits on a timer, once. */
    async tick() { timers.splice(0, timers.length, ...timers.map(() => null)).forEach((fn) => fn && fn()); await settle(); },
    bar: () => bar().textContent,
    note: () => bar().querySelector('.stx-save__note').textContent,
    focused: () => doc.activeElement.getAttribute('data-f') || doc.activeElement.getAttribute('data-you-go') || doc.activeElement.textContent,
    writes: () => seen.requests.filter((r) => r[0] !== 'GET'),
  };
}

const INDEXER_PAGE = 'settings/downloading/indexer-1';
const ADD = 'settings/downloading/indexer-new';
const NZBGET = 'settings/downloading/nzbget';
const TV = 'settings/downloading/library-tv';

const ORDER = 'settings/downloading/order';
const three = (a = 1, b = 2, c = 3) => [['Harbor', a], ['Beacon', b], ['Copper', c]]
  .map(([name, priority], i) => Object.assign({}, INDEXER, { id: i + 1, name, priority }));

/* The order page over three indexers; `how(levels, n)` answers the nth save, else it is taken. */
async function ordering(priorities, how = () => undefined) {
  let saves = 0;
  let rows = three(...priorities);
  const p = await page(ORDER, body({ indexers: rows }), (method, url, sent) => {
    if (method !== 'PUT') return url === '/api/engine/downloading' ? body({ indexers: rows }) : undefined;
    saves += 1;
    const got = how(sent.levels, saves);
    if (got) return got;
    rows = rows.map((r) => Object.assign({}, r, { priority: sent.levels.findIndex((l) => l.includes(r.id)) + 1 }));
    return { ok: true, levels: sent.levels };
  });
  const places = () => p.top().querySelectorAll('[data-card]').map((card) =>
    card.querySelectorAll('.dlgo-n').map((n) => n.textContent));
  const caps = () => p.top().querySelectorAll('.dlgo-cap').map((n) => n.textContent);
  const step = async (id, way) => {
    if (!p.$('[data-act="step:' + way + ':' + id + '"]')) await p.press('[data-act="row:' + id + '"]');
    await p.press('[data-act="step:' + way + ':' + id + '"]');
  };
  const said = () => p.$('[data-say]').textContent;
  const levels = () => p.writes().map((w) => w[2].levels);
  return { p, places, caps, step, said, levels, set: (r) => { rows = r; }, rows: () => rows };
}

const scenarios = {
  async orderPlaces() {
    const out = {};
    for (const [name, priorities] of [['level', [25, 25, 25]], ['alone', [10, 25, 40]], ['mixed', [1, 2, 2]]]) {
      const o = await ordering(priorities);
      out[name] = {
        places: o.places(), caps: o.caps(), hints: o.p.top().querySelectorAll('[data-place]').map((n) => n.textContent),
        all: !!o.p.$('[data-act="all"]'), line: o.p.$('.sub').textContent,
      };
    }
    const o = await ordering([10, 25, 40]);
    await o.p.press('[data-act="row:2"]');
    out.menu = o.p.top().querySelectorAll('.dlgo-step').map((n) => n.textContent);
    return out;
  },

  async orderSteps() {
    const o = await ordering([10, 25, 40]);
    await o.step(2, 'up');
    const joined = { places: o.places(), said: o.said() };
    const atOnce = o.levels().length;
    await o.step(2, 'down');
    await o.step(2, 'last');
    await o.p.tick();
    const quick = o.levels();
    await o.p.press('[data-act="all"]');
    await o.p.tick();
    const all = { places: o.places(), sent: o.levels().slice(-1)[0] };
    const undone = [];
    while (!o.p.$('[data-act="undo"]').hidden) {
      await o.p.press('[data-act="undo"]');
      undone.push(o.places());
    }
    await o.p.tick();
    return { joined, atOnce, quick, all, undone, last: o.levels().slice(-1)[0] };
  },

  async orderFailed() {
    const out = {};
    for (const status of [500, 409]) {
      const o = await ordering([10, 25, 40], () => ({ status, error: status === 409 ? 'indexers_changed' : 'x' }));
      await o.step(3, 'first');
      const before = o.places();
      if (status === 409) o.set(o.rows().slice(0, 2));
      await o.p.tick();
      out[status] = {
        before, after: o.places(), toasts: o.p.seen.toasts, undo: !o.p.$('[data-act="undo"]').hidden,
        reads: o.p.seen.requests.filter((r) => r[1] === '/api/engine/downloading').length,
      };
    }
    return out;
  },

  // The save took place and its answer was lost; an Undo fails; the server asks to wait.
  async orderUnsure() {
    const out = {};
    let fail;
    const o = await ordering([10, 25, 40], (levels) => {
      if (fail === 'lost') o.set(o.rows().map((r) => Object.assign({}, r, { priority: levels.findIndex((l) => l.includes(r.id)) + 1 })));
      return fail && { status: fail === 'busy' ? 429 : 500 };
    });
    const undo = () => !o.p.$('[data-act="undo"]').hidden;
    const after = () => ({ places: o.places(), toasts: o.p.seen.toasts.splice(0), undo: undo() });
    fail = 'lost';
    await o.step(3, 'first');
    await o.p.tick();
    out.lost = after();
    fail = null;
    await o.step(2, 'first');
    await o.p.tick();
    fail = 'down';
    await o.p.press('[data-act="undo"]');
    await o.p.tick();
    out.undoFailed = after();
    fail = null;
    await o.p.press('[data-act="undo"]');
    await o.p.tick();
    await o.p.press('[data-act="undo"]');
    await o.p.tick();
    out.undone = after();
    fail = 'busy';
    await o.step(3, 'first');
    await o.p.tick();
    out.busy = after();
    return out;
  },

  // Where the keyboard is after the pressed button has gone.
  async orderFocus() {
    const o = await ordering([10, 25, 40]);
    const at = () => {
      const el = o.p.doc.activeElement;
      return o.p.top().contains(el) && !el.hidden ? el.getAttribute('data-act') : null;
    };
    const use = async (sel) => { o.p.$(sel).focus(); await o.p.press(sel); };
    await use('[data-act="all"]');
    const all = at();
    await use('[data-act="undo"]');
    return { all, undone: at() };
  },

  // Left before the steps are sent, and read again while a row is held.
  async orderLeftAndHeld() {
    const left = await ordering([10, 25, 40]);
    await left.step(3, 'first');
    left.p.ctx.MM.you.up();
    await settle();
    const sent = left.levels();
    const o = await ordering([10, 25, 40]);
    const { p } = o;
    p.ctx.requestAnimationFrame = () => 1;
    p.ctx.cancelAnimationFrame = () => {};
    p.ctx.getComputedStyle = () => ({ overflowY: 'visible' });
    const row = p.$('[data-id="3"]');
    const grip = row.querySelector('.dlgo-grip');
    fire(p.doc, grip, 'pointerdown', { pointerType: 'touch', isPrimary: true, pointerId: 7, clientY: 100 });
    o.set(o.rows().map((r) => Object.assign({}, r, r.id === 1 ? { name: 'Harbor Two' } : {})));
    p.D.reload();
    await settle();
    const held = { same: p.$('[data-id="3"]') === row, places: o.places() };
    fire(p.doc, p.doc.body, 'pointercancel', { pointerId: 7 });
    await settle();
    return { sent, held, after: o.places(), writes: o.levels().length };
  },

  // The page reloaded, or put away, inside the wait that gathers quick steps.
  async orderPageGoes() {
    const out = {};
    for (const how of ['leavePage', 'hidePage']) {
      const o = await ordering([10, 25, 40]);
      await o.step(3, 'first');
      await o.p[how]();
      const sent = o.p.seen.outliving.map((s) => s.levels);
      await o.p.tick();
      out[how] = { sent, writes: o.levels().length };
    }
    // One save still unanswered, with a newer order waiting behind it.
    const o = await ordering([10, 25, 40], (levels, n) => (n === 1 ? 'never' : undefined));
    await o.step(3, 'first');
    await o.p.tick();
    await o.step(2, 'first');
    await o.p.leavePage();
    out.behind = o.p.seen.outliving.map((s) => s.levels);
    const idle = await ordering([10, 25, 40]);
    await idle.p.leavePage();
    out.idle = idle.levels().length;
    return out;
  },

  async orderSaid() {
    const o = await ordering([10, 25, 40]);
    const answer = (rows) => o.p.D.order.answer({ indexers: rows });
    const off = (rows, ...ids) => rows.map((r) => Object.assign({}, r, { enabled: !ids.includes(r.id) }));
    const out = {
      line: o.p.$('.sub').textContent,
      topOff: answer(off(three(10, 25, 25), 1)),
      topOffOfThree: answer(off(three(1, 2, 3), 1)),
      oneOn: answer(off(three(1, 2, 3), 1, 2)),
      noneOn: answer(off(three(1, 2, 3), 1, 2, 3)),
    };
    await o.p.press('[data-act="all"]');
    await o.p.press('[data-act="undo"]');
    out.undone = o.said();
    return out;
  },

  // The page under a held row scrolled by a second finger: the row held still does not move.
  async orderScrolledUnder() {
    const o = await ordering([10, 25, 40]);
    const { p } = o;
    p.ctx.requestAnimationFrame = () => 1;
    p.ctx.cancelAnimationFrame = () => {};
    p.ctx.getComputedStyle = () => ({ overflowY: 'visible' });
    const page = p.doc.scrollingElement = p.doc.createElement('div');
    page.scrollTop = 0;
    const row = p.$('[data-id="3"]');
    fire(p.doc, row.querySelector('.dlgo-grip'), 'pointerdown', { pointerType: 'touch', isPrimary: true, pointerId: 7, clientY: 100 });
    page.scrollTop = 30;
    fire(p.doc, p.doc.body, 'scroll');
    const under = row.style.transform;
    fire(p.doc, p.doc.body, 'pointercancel', { pointerId: 7 });
    page.scrollTop = 0;
    fire(p.doc, p.doc.body, 'scroll');
    return { under, after: p.$('[data-id="3"]').style.transform || '' };
  },

  // Left, and then neither the save nor the read that would say what is stored gets through.
  async orderLostAltogether() {
    let down = false;
    const rows = three(10, 10, 25);
    const p = await page('settings/downloading', body({ indexers: rows }), () => (down ? { status: 500 } : undefined));
    p.ctx.MM.you.go(ORDER);
    await settle();
    await p.press('[data-act="row:3"]');
    await p.press('[data-act="step:first:3"]');
    down = true;
    p.ctx.MM.you.up();
    await settle();
    return { sent: p.writes().length, after: p.doc.querySelector('[data-group="order"]').textContent };
  },

  // Discard on a phone, where a view's heading and its way back are not shown.
  async discardOnAPhone() {
    const p = await page(INDEXER_PAGE, body());
    const rects = Node.prototype.getClientRects;
    Node.prototype.getClientRects = function () {
      return this.tagName === 'H2' || this.hasAttribute('data-view-up') ? [] : rects.call(this);
    };
    // The lower a button, the further down the screen; the second stands nearest the save bar.
    p.ctx.innerHeight = 210;
    const buttons = p.top().querySelectorAll('button');
    buttons.forEach((b, i) => { b.getBoundingClientRect = () => ({ top: 100 * i + 56, bottom: 100 * (i + 1) }); });
    let how;
    buttons.forEach((b) => { b.focus = (options) => { how = options; p.doc.activeElement = b; }; });
    await p.type('name', 'Renamed');
    const discard = p.doc.getElementById('setg-downloading-bar').querySelector('[data-discard]');
    click(p.doc, discard);
    await settle();
    const at = p.doc.activeElement;
    const out = { inView: p.top().contains(at), shown: at.getClientRects().length > 0, tag: at.tagName, name: p.field('name').value,
      nearest: at === buttons[1], stays: !!(how && how.preventScroll) };
    Node.prototype.getClientRects = rects;
    return out;
  },

  async limit() {
    const p = await page(INDEXER_PAGE, body(), (method) => (method === 'PUT' ? { ok: true, indexer: {} } : undefined));
    const shownKey = { value: p.field('key').value, saved: !!p.$('.inp-secret.is-saved') };
    await p.type('lq', '500');
    const unsaved = p.bar();
    await p.save();
    return { shownKey, unsaved, writes: p.writes(), asked: p.seen.asked };
  },

  async everyField() {
    const p = await page(INDEXER_PAGE, body(), (method) => (method === 'PUT' ? { ok: true, indexer: {} } : undefined));
    for (const [f, value] of [['name', 'Renamed'], ['url', 'https://other.test'], ['key', 'new-key'], ['path', '/nab'],
      ['cats', '2000, 5000'], ['lq', '10'], ['lg', '20'], ['exp', '2028-01-03']]) await p.type(f, value);
    for (const key of ['search', 'rss', 'enabled']) await p.press('[data-tog="' + key + '"]');
    await p.save();
    return p.writes()[0];
  },

  // Saved from a view whose record another tab has removed: with the connection changed and not.
  async removedElsewhere() {
    const out = {};
    for (const [name, view, field, value] of [['name', INDEXER_PAGE, 'name', 'Renamed'],
      ['address', INDEXER_PAGE, 'url', 'https://other.test'], ['nzbget', NZBGET, 'url', 'http://other.test:6789']]) {
      let there = true;
      const p = await page(view, body(), (method, url) => {
        if (method === 'PUT') { there = false; return { status: 404, error: 'not_found', message: 'Not found.' }; }
        return !there && url === '/api/engine/downloading' ? body({ indexers: [], nzbget: null }) : undefined;
      });
      await p.type(field, value);
      await p.save();
      out[name] = {
        toasts: p.seen.toasts, bar: p.bar(), asked: p.seen.confirms, steps: p.seen.steps,
        dirty: p.D.loses('settings/general'),
      };
    }
    return out;
  },

  // A save that failed, pressed again: what the first try said is gone while the second is asked.
  async retried() {
    let tries = 0;
    const p = await page(INDEXER_PAGE, body(), (method) => {
      if (method !== 'PUT') return undefined;
      tries += 1;
      return tries === 1 ? { status: 500, error: 'x' } : 'never';
    });
    await p.type('name', 'Renamed');
    await p.save();
    const failed = p.note();
    await p.save();
    return { failed, again: p.note(), bar: p.bar() };
  },

  // A disk that is away is asked about again while the page is on show, and not while it is hidden.
  async leftOpen() {
    let back = false;
    const away = body({ problems: [problem('library_away', { level: 'warn', kinds: ['tv'], path: '/media/tv', text: 'Not there.' })],
      libraries: [Object.assign({}, LIBRARY, { state: 'library_away' })] });
    const p = await page(TV, away, (method, url) => (back && url === '/api/engine/downloading' ? body() : undefined));
    const reads = () => p.seen.requests.filter((r) => r[1] === '/api/engine/downloading').length;
    const first = reads();
    p.doc.hidden = true;
    await p.tick();
    const hidden = reads() - first;
    p.doc.hidden = false;
    (p.doc.listeners.visibilitychange || []).forEach((fn) => fn());
    back = true;
    await p.tick();
    const shown = reads() - first;
    const own = p.own();
    await p.tick();
    return { hidden, shown, own, after: reads() - first };
  },

  async headings() {
    const spent = problem('indexer_used_up', { what: 'searches' });
    const p = await page(INDEXER_PAGE, body({ problems: [spent], indexers: [Object.assign({}, INDEXER, { state: 'indexer_used_up' })] }));
    return p.title();
  },

  // The limit set below what was already used today.
  async lowered() {
    const spent = problem('indexer_used_up', { what: 'searches' });
    const row = Object.assign({}, INDEXER, { state: 'indexer_used_up', daily_query_limit: 1, used: { searches: 23, downloads: 0 } });
    const p = await page(INDEXER_PAGE, body({ problems: [spent], indexers: [row] }));
    return p.top().textContent;
  },

  // A folder still being checked is asked about for a minute, then left.
  async gaveUp() {
    const checking = body({
      problems: [problem('folder_checking', { level: 'warn', kinds: ['movie', 'tv'], path: '/media/films',
        folders: [['movie', '/media/films'], ['tv', '/media/tv']] })],
      libraries: [Object.assign({}, LIBRARY, { state: 'folder_checking' })],
    });
    const p = await page(TV, checking);
    const before = p.own();
    for (let i = 0; i < 20; i++) await p.tick();
    const reads = () => p.seen.requests.filter((r) => r[1] === '/api/engine/downloading').length;
    const stopped = { own: p.own(), reads: reads(), acts: Array.from(p.top().querySelectorAll('[data-own] [data-act]')).map((b) => b.textContent) };
    // A press on Check again starts the minute over.
    await p.press('[data-own] [data-act="check:all"]');
    await p.tick();
    // Away from a library's own page, every folder the problem speaks of.
    const whole = p.W.problem(checking.problems[0], { gaveUp: true }).text;
    return { before, stopped, whole, again: reads() - stopped.reads };
  },

  async since() {
    const out = {};
    const p = await page(INDEXER_PAGE, body());
    const W = p.W;
    for (const [name, at] of [['today', '2026-12-22T09:30:00+00:00'], ['earlier', '2026-12-20T09:30:00+00:00']]) {
      const down = problem('indexer_down', { id: 1, since: at, worked: true });
      const nz = problem('nzbget_down', { since: at, worked: true });
      const data = body({ problems: [down, nz] });
      out[name] = {
        indexer: W.problem(down, data).text,
        nzbget: W.nzbgetLine(Object.assign({}, data, { nzbget: Object.assign({}, CLIENT, { state: 'nzbget_down' }) }))[1],
      };
    }
    return out;
  },

  async dirty() {
    const p = await page(INDEXER_PAGE, body());
    const clean = p.D.loses('settings/general');
    await p.type('name', 'Renamed');
    const loses = p.D.loses('settings/general');
    await p.read(body({ indexers: [Object.assign({}, INDEXER, { used: { searches: 413, downloads: 3 } })] }));
    return { clean, loses, kept: p.field('name').value };
  },

  async refusedSave() {
    const p = await page(INDEXER_PAGE, body(), (method) => (method === 'PUT'
      ? { status: 422, detail: [{ loc: ['body', 'base_url'], msg: 'Value error, must not hold a user name or password' }] } : undefined));
    await p.type('url', 'https://u:pw@example.test');
    await p.save();
    return { bar: p.bar(), value: p.field('url').value, invalid: p.field('url').getAttribute('aria-invalid'), focused: p.focused(), text: p.text() };
  },

  async refusedName() {
    const p = await page(INDEXER_PAGE, body(), (method) => (method === 'PUT'
      ? { status: 422, detail: [{ loc: ['body', 'name'], msg: 'Value error, must be a name without line breaks' }] } : undefined));
    await p.type('name', 'Renamed');
    await p.save();
    return { focused: p.focused(), text: p.text() };
  },

  async wrongFields() {
    const p = await page(INDEXER_PAGE, body());
    await p.type('lg', 'many');
    await p.type('cats', 'films');
    await p.save();
    return { writes: p.writes(), focused: p.focused(), text: p.text() };
  },

  async clearDate() {
    const p = await page(INDEXER_PAGE, body(), (method) => (method === 'PUT' ? { ok: true, indexer: {} } : undefined));
    await p.press('[data-act="clear-date"]');
    const value = p.field('exp').value;
    await p.save();
    return { value, sent: p.writes()[0] };
  },

  async renew() {
    const due = body({ problems: [problem('indexer_expiring', { level: 'warn', days: 12 })] });
    const p = await page(INDEXER_PAGE, due, (method) => (method === 'PUT' ? { ok: true, indexer: {} } : undefined));
    const title = p.title();
    await p.type('name', 'Renamed');
    await p.press('[data-act="renew:1"]');
    const after = { date: p.field('exp').value, name: p.field('name').value };
    p.seen.toasts[0].action.onClick();
    await settle();
    await p.save();
    return { title, after, undone: p.field('exp').value, writes: p.writes() };
  },

  async add() {
    const added = body({ indexers: [INDEXER, Object.assign({}, INDEXER, { id: 4, name: 'Example 2' })] });
    const p = await page(ADD, body(), (method, url) => {
      if (method === 'POST' && url === '/api/engine/indexers') return { ok: true, indexer: { id: 4 }, status: 201 };
      return /\/check$/.test(url) ? added : undefined;
    });
    await p.type('url', 'https://example.test/nab/api?apikey=abc123');
    const parts = ['url', 'key', 'path'].map((f) => p.field(f).value);
    await p.submit('[data-add]');
    await p.tick();
    return { parts, post: p.writes()[0], steps: p.seen.steps, focused: p.focused() };
  },

  async addRefused() {
    const wrong = problem('indexer_key', { id: 4, name: 'Lantern' });
    const added = body({ indexers: [INDEXER, Object.assign({}, INDEXER, { id: 4, name: 'Lantern' })], problems: [wrong], failed: [wrong] });
    const p = await page(ADD, body(), (method, url) => {
      if (method === 'POST' && url === '/api/engine/indexers') return { ok: true, indexer: { id: 4 }, status: 201 };
      return /\/check$/.test(url) ? added : undefined;
    });
    await p.submit('[data-add]');
    const empty = { writes: p.writes().length, focused: p.focused() };
    await p.type('url', 'https://lantern.test');
    await p.type('key', 'wrong');
    await p.submit('[data-add]');
    // The view that was stepped from is taken out once it has slid away.
    await p.tick();
    return { empty, steps: p.seen.steps, title: p.title(), fix: !!p.$('.dlg-fix .inp') };
  },

  async remove() {
    const p = await page(INDEXER_PAGE, body(), (method) => (method === 'DELETE' ? { ok: true } : undefined));
    await p.press('[data-act="remove"]');
    return { confirm: p.seen.confirms[0], writes: p.writes(), steps: p.seen.steps };
  },

  async connect() {
    const run = async (problems) => {
      const p = await page(NZBGET, body({ nzbget: null }), (method, url) => {
        if (method === 'POST' && url === '/api/engine/clients') return { ok: true, client: { id: 2 }, status: 201 };
        return /\/check$/.test(url) ? body({ problems, failed: problems }) : undefined;
      });
      await p.type('url', 'nzbget.test:6789');
      await p.type('user', 'mediaman');
      await p.type('key', 'pw');
      await p.submit('[data-connect]');
      return { p, post: p.writes()[0], steps: p.seen.steps };
    };
    const good = await run([]);
    const bad = await run([problem('nzbget_login', { what: 'wrong' })]);
    return { post: good.post, good: good.steps, bad: bad.steps, title: bad.p.title(), fix: !!bad.p.$('.dlg-fix .inp') };
  },

  async settings() {
    const p = await page(NZBGET, body(), (method, url) => {
      if (method === 'PUT') return { ok: true, client: {} };
      return /\/check$/.test(url) ? body() : undefined;
    });
    const other = p.field('rest').value;
    await p.type('first', '100', 'change');
    await p.save();
    const order = p.writes();
    await p.type('key', 'new-pw');
    await p.save();
    return { other, order, password: p.writes().slice(order.length), left: p.field('key').value, asked: p.seen.asked };
  },

  // The name offered as the address is typed, until one is typed over it.
  async named() {
    const p = await page(ADD, body());
    const names = [];
    const typed = async (f, value) => { await p.type(f, value); names.push(p.field('name').value); };
    await typed('url', 'https://api.lantern.test');
    await typed('url', 'https://example.test');
    await typed('name', 'Mine');
    await typed('url', 'https://lantern.test');
    await typed('name', '');
    await typed('url', 'https://harbour.test');
    return names;
  },

  async unnamed() {
    const row = Object.assign({}, INDEXER, { name: 'Mine' });
    const p = await page(INDEXER_PAGE, body({ indexers: [row] }), (method) => (method === 'PUT' ? { ok: true, indexer: {} } : undefined));
    await p.type('name', '');
    await p.save();
    return p.writes();
  },

  async share() {
    const card = async (searches, downloads, rss) => {
      const text = (await page(INDEXER_PAGE, body({ indexers: [Object.assign({}, INDEXER,
        { daily_query_limit: searches, daily_grab_limit: downloads, rss_enabled: rss !== false })] }))).text();
      return (/As their site puts it\.((?: Half| With)[^.]*\.)?/.exec(text) || [])[1] || '';
    };
    return [await card(1000, null), await card(null, 50), await card(null, null),
      await card(1, null), await card(3, null), await card(3, null, false), await card(4, null)];
  },

  async removing() {
    const data = body({ nzbget: Object.assign({}, CLIENT, { under_way: 2 }) });
    const p = await page(NZBGET, data, (method) => (method === 'DELETE' ? { ok: true } : undefined));
    await p.press('[data-act="remove"]');
    return { confirm: p.seen.confirms[0], writes: p.writes(), steps: p.seen.steps };
  },

  async missing() {
    const gone = body({
      problems: [problem('category_missing', { kinds: ['tv'] })],
      libraries: [Object.assign({}, LIBRARY, { state: 'category_missing' })],
    });
    const p = await page(TV, gone, (method, url) => (/\/categories$/.test(url)
      ? { ok: false, error: 'nzbget_busy', message: 'NZBGet is downloading. Add it when that is done, or by hand.', status: 409 } : undefined));
    const before = p.own();
    const title = p.title();
    await p.press('[data-act="cats:tv"]');
    return { before, title, after: p.own(), sent: p.writes(), rows: p.text() };
  },

  async category() {
    const p = await page(TV, body(), (method, url) => {
      if (method === 'PUT') return { ok: true, client: {} };
      return /\/check$/.test(url) ? body() : undefined;
    });
    await p.type('cat', 'mm-tv');
    await p.save();
    const same = p.writes().length;
    await p.type('cat', '');
    await p.save();
    return { same, writes: p.writes() };
  },

  async refusals() {
    const gone = body({
      problems: [problem('category_missing', { level: 'warn', kinds: ['tv'] })],
      libraries: [Object.assign({}, LIBRARY, { state: 'category_missing' })],
    });
    const run = async (view, code, status) => {
      const p = await page(view, gone, (method, url) => (/\/categories$/.test(url)
        ? { ok: false, error: code, message: 'Server words for it. Do it by hand.', status } : undefined));
      const before = p.own();
      await p.press('[data-act="cats:tv"]');
      return { before, title: p.title(), own: p.own(), acts: Array.from(p.top().querySelectorAll('[data-own] .btn')).map((b) => b.textContent), p };
    };
    const out = {};
    for (const code of ['nzbget_old', 'nzbget_refused', 'nzbget_start_options', 'nzbget_busy', 'nzbget_unloaded', 'nzbget_unsure',
      'nzbget_left_paused', 'nzbget_new_code']) {
      const got = await run(TV, code, 409);
      out[code] = { title: got.title, own: got.own, acts: got.acts };
    }
    const second = await run(TV, 'nzbget_adding', 409);
    // The other press's answer arrives: the category is there.
    await second.p.read(body());
    out.adding = { own: second.own, acts: second.acts, after: second.p.title() };
    const post = await page(NZBGET, body({ problems: [problem('nzbget_paused', { what: 'post' })] }));
    out.post = { acts: Array.from(post.top().querySelectorAll('[data-own] .btn')).map((b) => b.textContent) };
    const nz = await run(NZBGET, 'nzbget_login', 409);
    out.onNzbget = { before: nz.before, own: nz.own, acts: nz.acts };
    await nz.p.press('[data-act="check:nzbget"]');
    out.onNzbget.after = nz.p.title();
    return out;
  },

  // On NZBGet's own page: its renaming is told, and a library with nowhere to file before it.
  async renaming() {
    const renames = problem('nzbget_renames', { level: 'warn' });
    const client = Object.assign({}, CLIENT, { state: 'nzbget_renames', can_stop_renaming: true });
    const p = await page(NZBGET, body({ problems: [renames], nzbget: client }), (method, url) => (/\/stop-renaming$/.test(url)
      ? { ok: false, error: 'nzbget_refused', message: 'A setting is written twice. Remove one of the two, or do it by hand.', status: 502 } : undefined));
    const out = { title: p.title() };
    await p.press('[data-act="stop-renaming"]');
    out.refused = p.own();
    const missing = problem('category_missing', { level: 'warn', kinds: ['tv'] });
    out.first = (await page(NZBGET, body({ problems: [missing, renames], nzbget: client }))).title();
    return out;
  },

  // A check the server did not get to: NZBGet, then an indexer that asked to be left alone.
  async skipped() {
    const read = (p) => ({
      card: p.doc.querySelector('[data-own]').textContent, toasts: p.seen.toasts.map(String),
    });
    const client = await page(NZBGET, body(), (m, url) => (/\/check$/.test(url) ? body({ unchecked: ['nzbget'] }) : undefined));
    await client.press('[data-own] [data-act="check:nzbget"]');
    const down = body({ problems: [problem('indexer_down')], indexers: [Object.assign({}, INDEXER, { state: 'indexer_down' })] });
    const until = problem('indexer_down', { until: '2026-12-22T14:00:00+00:00' });
    const site = await page('settings/downloading/indexer-1', down,
      (m, url) => (/\/check$/.test(url) ? Object.assign({}, down, { unchecked: ['indexer-1'], failed: [until] }) : undefined));
    await site.press('[data-own] [data-act="check:indexer:1"]');
    const login = body({ problems: [problem('nzbget_login', { what: 'wrong' })] });
    const fix = await page(NZBGET, login, (m, url) => (/\/check$/.test(url) ? body({ unchecked: ['nzbget'] }) : undefined));
    fix.$('.dlg-fix .inp').value = 'new-password';
    await fix.submit('.dlg-fix');
    return { client: read(client), site: read(site), fix: read(fix) };
  },

  async unfiled() {
    const films = Object.assign({}, LIBRARY, { kind: 'movie', folder: null, category: 'mm-movies', dest_dir: null, state: 'no_folder' });
    const anime = Object.assign({}, films, { kind: 'anime', state: 'with_tv' });
    const out = {};
    for (const kind of ['movie', 'anime']) {
      const p = await page('settings/downloading/library-' + kind, body({ libraries: [films, anime] }));
      out[kind] = { own: p.own(), category: !!p.$('[data-f="cat"]') };
    }
    return out;
  },

  // What a library's own page says of a problem that covers several libraries.
  async ownFolder() {
    const films = Object.assign({}, LIBRARY, { kind: 'movie', folder: '/media/films' });
    const folders = [['movie', '/media/films'], ['tv', '/media/tv']];
    const two = [films, LIBRARY];
    const undeletable = await page(TV, body({
      problems: [problem('may_not_delete', { level: 'warn', about: 'folder', kinds: ['movie', 'tv'], path: '/media/films', folders })],
      libraries: two,
    }));
    const unseen = await page(TV, body({
      problems: [problem('folder_unseen', {
        kinds: ['movie', 'tv'], path: '/incoming', folders: [['movie', '/incoming'], ['tv', '/share/tv']],
      })],
      libraries: two.map((l) => Object.assign({}, l, { state: 'folder_unseen' })),
    }));
    return { undeletable: undeletable.own(), unseen: unseen.own() };
  },

  async retry() {
    let failing = true;
    const p = await page('settings/downloading', body(),
      (method, url) => (failing && url === '/api/engine/downloading' ? { status: 500 } : undefined));
    await p.press('[data-view-retry]');
    const again = p.focused();
    failing = false;
    // A browser drops the focus of a button that goes; the fake does not.
    p.doc.activeElement = p.doc.body;
    await p.press('[data-view-retry]');
    return { again, loaded: p.focused() };
  },

  async wrongPassword() {
    const wrong = body({
      problems: [problem('nzbget_login', { what: 'wrong' })], nzbget: Object.assign({}, CLIENT, { state: 'nzbget_login' }),
    });
    const p = await page(NZBGET, body(), (method, url) => {
      if (method === 'PUT') return { ok: true, client: {} };
      return /\/check$/.test(url) ? wrong : undefined;
    });
    await p.type('key', 'wrong');
    // The password box gives the focus back to the Save button, which by then takes none.
    p.doc.activeElement = p.doc.body;
    await p.save();
    return { title: p.title(), focused: p.focused() };
  },

  async gone() {
    const p = await page('settings/downloading/indexer-9', body());
    await p.tick();
    return p.seen.steps;
  },
};

(async () => {
  const out = {};
  for (const [name, run] of Object.entries(scenarios)) out[name] = await run();
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { process.stderr.write(String(e && e.stack)); process.exit(1); });
