// Runs the real downloads panel and chip over the real downloading.js against the fake DOM and prints
// one scenario's outcome as JSON. Usage: node downloads_list_harness.js <scenario>
'use strict';
process.env.TZ = 'UTC';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

/* What a browser does that the fake DOM leaves out. */
let dressed = false;
function asABrowser() {
  if (dressed) return;
  dressed = true;
  const drop = (n) => {
    const doc = n.ownerDocument;
    if (doc.activeElement && n.contains(doc.activeElement)) doc.activeElement = doc.body;
  };
  const { insertBefore, remove } = Node.prototype;
  // A node moved or removed with the keyboard in it loses the keyboard.
  Node.prototype.insertBefore = function (c, ref) { if (c.parentNode) drop(c); return insertBefore.call(this, c, ref); };
  Node.prototype.remove = function () { if (this.parentNode) drop(this); remove.call(this); };
  const { get, set } = Object.getOwnPropertyDescriptor(Node.prototype, 'textContent');
  Object.defineProperty(Node.prototype, 'textContent', { get, set(t) { this.childNodes.forEach((c) => { if (c.nodeType !== 3) drop(c); }); set.call(this, t); } });
  Object.defineProperty(Node.prototype, 'lastElementChild', { get() { return this.children[this.children.length - 1] || null; } });
  Node.prototype.scrollTo = function () {};
  Node.prototype.scrollIntoView = function () {};
  // Rows stand one under another, as a list lays them.
  Node.prototype.getBoundingClientRect = function () {
    if (this.className === 'dlp__body') return { top: 0, bottom: 4000, left: 0, right: 400, width: 400, height: 4000 };
    const at = this.parentNode ? this.parentNode.children.indexOf(this) : 0;
    return { top: at * 80, bottom: at * 80 + 80, left: 0, right: 400, width: 400, height: 80 };
  };
  Node.prototype.animate = function (frames) {
    this.ownerDocument.animated.push({ key: this.getAttribute('data-k'), frames });
    const run = {};
    setImmediate(() => { if (run.onfinish) run.onfinish(); });
    return run;
  };
}

const film = (n, over) => ({ key: 'movie-' + n, kind: 'film', title: 'Film ' + n, href: '/title/film-' + n, poster_url: '/api/poster/' + n,
  state: 'downloading', percent: 40, minutes: 12, season: null, episodes: [], copy: '', who: [], cancel: 'stop', ...over });
const show = (over) => film(9, { key: 'tv-9', kind: 'show', title: 'Small Hours', season: 1, episodes: [[1, 1], [1, 2], [1, 3], [1, 4]], ...over });

const looked = (n, over) => ({ id: 'movie-' + n + ':looked', key: 'movie-' + n, kind: 'film', title: 'Film ' + n, href: '/title/film-' + n, poster_url: '/api/poster/' + n,
  seasons: [], since: '2026-03-03T10:00:00+00:00', who: [], looking: false, sought: true, told: 'none_found', asks: null, next_look: '2026-03-06T00:00:00+00:00', look: true, cancel: 'stop', ...over });

function page({ phone = false, admin = true, arriving = [film(1)], looked = [], chip = {} } = {}) {
  asABrowser();
  const doc = makeDocument();
  doc.animated = [];
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).slice().forEach((fn) => fn(e));
  const button = (cls, kids) => {
    const b = doc.createElement('button');
    b.className = cls;
    kids.forEach(([tag, name]) => { const n = b.appendChild(doc.createElement(tag)); n.className = name; if (name === 'dl-chip__say') n.appendChild(doc.createElement('span')); });
    return doc.body.appendChild(b);
  };
  const dl = button('dl-chip', [['circle', 'dl-chip__fill'], ['span', 'dl-chip__say']]);
  if (admin) dl.setAttribute('data-admin', '');
  button('profile-btn', []);

  let clock = Date.UTC(2026, 2, 5, 18);
  const timers = [];
  class Clocked extends Date {
    constructor(...a) { if (a.length) super(...a); else super(clock); }
    static now() { return clock; }
  }
  const sent = { got: 0, posted: [], toasts: [], undos: [], errors: [] };
  const server = { arriving, looked, setup: '', chip, rate: 0, status: 200, post: () => ({}) };
  const copy = (x) => JSON.parse(JSON.stringify(x));
  const setTimeout = (fn, ms) => { timers.push({ fn, at: clock + (ms || 0), ms }); return timers.length; };
  const clearTimeout = (id) => { if (id) timers[id - 1] = null; };
  const win = {
    performance: { now: () => clock },
    matchMedia: (q) => ({ matches: phone && q.includes('max-width'), addEventListener() {} }),
    setTimeout, clearTimeout, addEventListener() {}, history: { state: null },
    location: { pathname: '/', search: '', assign() {} },
  };
  win.MM = {
    api: {
      poll: (fn) => fn,
      messageOf: (err, fallback) => err.message || fallback,
      get: async () => {
        sent.got += 1;
        const status = server.status;
        const body = copy({ summary: { active: 0 }, items: [], own: [], arriving: server.arriving, looked: server.looked, setup: server.setup, rate: server.rate, chip: { outage: null, stops: [], ...server.chip } });
        if (server.held) await new Promise((go) => { server.held.push(go); });
        if (status !== 200) throw Object.assign(new Error('no'), { status });
        return body;
      },
      post: async (url, body) => { sent.posted.push([url, copy(body)]); return copy(await server.post(url, body)); },
    },
    inertPage: { hold() {}, release() {} },
  };
  win.UIFeedback = {
    toast: (m, o) => { sent.toasts.push(m); if (o && o.action) sent.undos.push(o.action.onClick); },
    error: (m) => sent.errors.push(m),
  };
  const ctx = vm.createContext({
    window: win, document: doc, Date: Clocked, Promise, console, setTimeout, clearTimeout, MM: win.MM,
    AbortController: class { constructor() { this.signal = { aborted: false }; } abort() { this.signal.aborted = true; } },
    CustomEvent: class { constructor(type, o) { this.type = type; Object.assign(this, o); } },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
  });
  const lose = require('./fake_reach')(ctx);
  ['core/dom.js', 'downloading.js', 'downloads/say.js', 'downloads/list.js', 'downloads/act.js', 'downloads/panel.js', 'downloads/chip.js']
    .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  const q = (s) => doc.body.querySelector(s);
  const words = (node, s) => { const n = node.querySelector(s); return n && !n.hidden ? n.textContent : ''; };
  const p = {
    doc, dl, server, sent, q, lose, panel: win.MM.downloads.panel,
    async advance(ms) {
      const until = clock + ms;
      for (;;) {
        const due = timers.map((t, i) => [t, i]).filter(([t]) => t && t.at <= until).sort((a, b) => a[0].at - b[0].at)[0];
        if (!due) break;
        const [t, i] = due;
        timers[i] = null;
        clock = t.at;
        t.fn();
        await settle();
      }
      clock = until;
    },
    async start() { await p.advance(0); return p; },
    async open() { click(doc, dl); await settle(); },
    async press(id, act) { click(doc, p.row(id).querySelector('[data-act="' + act + '"]')); await settle(); },
    cancel: (id) => p.press(id, 'cancel'),
    row: (key) => q('[data-k="' + key + '"]'),
    keys: () => doc.body.querySelectorAll('.dlp__list > li').map((li) => li.getAttribute('data-k')),
    told: (key) => {
      const r = p.row(key);
      return r && { name: words(r, '.dlp-row__name'), when: words(r, '.dlp-row__when'), sub: words(r, '.dlp-row__sub'), error: words(r, '.dlp-error'),
        fill: r.querySelector('.dlp-row__art').style['--fill'], cancel: !r.querySelector('.dlp-cancel').hidden };
    },
    chip: () => ({ word: dl.classList.contains('has-say') ? words(dl, '.dl-chip__say') : '', label: dl.getAttribute('aria-label'),
      ring: dl.querySelector('.dl-chip__fill').style['--dl-p'], going: dl.classList.contains('is-going'), stopped: dl.hasAttribute('data-stopped') }),
    outage: () => words(doc.body, '.dlp-outage'),
  };
  return p;
}

const scenarios = {
  async rows() {
    const p = await page({ arriving: [film(1, { who: ['mia'] }), show({ minutes: 0, percent: 7 }), film(2, { state: 'queued', percent: 0, minutes: null }),
      film(3, { state: 'almost_ready', percent: 100, minutes: null, cancel: '', copy: 'better' })] }).start();
    await p.open();
    return { rows: p.keys().map(p.told), chip: p.chip() };
  },

  // What is still looked for stands under what arrives, and the chip tells nothing of it.
  async still() {
    const of = async (rows, more = {}) => {
      const p = await page({ arriving: [film(1)], looked: rows, ...more }).start();
      p.server.setup = more.setup || '';
      await p.advance(5000);
      await p.open();
      return p;
    };
    const says = (p, id) => {
      const shows = (act) => !p.row(id).querySelector('[data-act="' + act + '"]').hidden;
      const { when, sub, fill } = p.told(id);
      return { when, sub, fill, look: shows('look'), stop: shows('cancel') };
    };
    const as = async (over, more) => says(await of([looked(5, over)], more), 'movie-5:looked');
    const many = await of([looked(5), looked(6)]);
    const none = await page({ arriving: [], looked: [looked(5)] }).start();
    await none.open();
    return {
      keys: many.keys(), chip: many.chip(), alone: none.keys(), quiet: none.chip(),
      found: await as({}),
      never: await as({ sought: false, told: 'turn', next_look: null }),
      spent: await as({ sought: false, told: 'daily_limit' }),
      past: await as({ next_look: '2026-03-05T17:00:00+00:00' }),
      looking: await as({ looking: true }),
      room: await as({ told: 'no_space' }),
      others: await as({ told: 'anothers' }),
      show: await as({ kind: 'show', seasons: [2, 3], who: ['mia'] }),
      viewer: await as({ told: 'anothers', look: false, cancel: 'forget' }, { admin: false }),
      setup: await as({}, { setup: 'Add an indexer in Settings and it starts looking.' }),
    };
  },

  async lookNow() {
    const p = await page({ arriving: [], looked: [looked(5)] }).start();
    await p.open();
    let answer;
    p.server.post = () => new Promise((resolve) => { answer = resolve; });
    await p.press('movie-5:looked', 'look');
    const row = p.row('movie-5:looked');
    const out = { atOnce: p.told('movie-5:looked').when, again: !row.querySelector('[data-act="look"]').hidden };
    p.server.looked = [looked(5, { looking: true, look: false })];
    answer({ stops: [] });
    await settle();
    await p.advance(1000);
    out.after = p.told('movie-5:looked').when;
    out.sent = p.sent.posted;
    // The searches turn out to be used up, or are known to be.
    const until = 'used_up 2026-03-06T00:00:00+00:00';
    const late = await page({ arriving: [], looked: [looked(5)] }).start();
    await late.open();
    late.server.post = () => ({ stops: [until] });
    await late.press('movie-5:looked', 'look');
    out.late = [late.sent.toasts, late.told('movie-5:looked').when];
    const spent = await page({ arriving: [], looked: [looked(5)], chip: { stops: [until] } }).start();
    await spent.open();
    await spent.press('movie-5:looked', 'look');
    out.spent = [spent.sent.toasts, spent.sent.posted, spent.told('movie-5:looked').when];
    return out;
  },

  async stopLooking() {
    const p = await page({ arriving: [film(1)], looked: [looked(5), looked(6), looked(7)] }).start();
    await p.open();
    p.server.post = () => ({ again: [{}] });
    p.server.looked = [looked(5), looked(7)];
    await p.press('movie-6:looked', 'cancel');
    const out = { atOnce: p.keys(), said: p.sent.toasts.slice() };
    p.sent.undos[0]();
    await settle();
    p.server.looked = [looked(6), looked(5), looked(7)];
    await p.advance(5000);
    return { ...out, back: p.keys(), toasts: p.sent.toasts, sent: p.sent.posted };
  },

  // What the server says next is on the chip and in the open panel at once, by the one read.
  async oneRead() {
    const p = await page({ arriving: [] }).start();
    await p.open();
    const out = { empty: p.keys(), chip: p.chip(), got: p.sent.got };
    p.server.arriving = [film(1)];
    await p.advance(30000);
    out.after = { keys: p.keys(), word: p.chip().word };
    out.reads = p.sent.got - out.got;
    return out;
  },

  // A row keeps its place while the panel is open, whatever comes first in a later answer.
  async places() {
    const p = await page({ arriving: [film(1), film(2), film(3)] }).start();
    await p.open();
    const node = p.row('movie-2');
    p.server.arriving = [film(4), film(3), film(2)];
    await p.advance(5000);
    const out = { keys: p.keys(), same: p.row('movie-2') === node };
    p.server.arriving = [film(4), film(3)];
    await p.advance(5000);
    out.less = p.keys();
    p.server.arriving = [film(4), film(3), film(2)];
    await p.advance(5000);
    out.back = p.keys();
    p.panel.close(true);
    await p.open();
    out.again = p.keys();
    return out;
  },

  async cancel() {
    const p = await page({ arriving: [film(1), show()] }).start();
    await p.open();
    // An answer that was on its way as Cancel was pressed still has the row.
    p.server.held = [];
    await p.advance(5000);
    const stale = p.server.held;
    p.server.held = null;
    let answer;
    p.server.post = () => new Promise((resolve) => { answer = resolve; });
    await p.cancel('tv-9');
    const out = { atOnce: { keys: p.keys(), chip: p.chip().word }, posted: p.sent.posted.slice() };
    answer({ arrived: 2, all: false, again: [{ season: 1, episodes: [3, 4] }] });
    stale.forEach((go) => go());
    await settle();
    out.stale = p.keys();
    out.said = p.sent.toasts.slice();
    p.server.arriving = [film(1)];
    p.server.post = () => ({});
    p.sent.undos[0]();
    await settle();
    out.again = p.sent.posted.slice(1);
    p.server.arriving = [film(1), show()];
    await p.advance(2000);
    out.back = p.keys();
    return out;
  },

  async cancelSaid() {
    const run = async (row, answer) => {
      const p = await page({ arriving: [row] }).start();
      await p.open();
      p.server.post = () => answer;
      await p.cancel(row.key);
      if (p.sent.undos[0]) p.sent.undos[0]();
      await settle();
      return { said: p.sent.toasts[0], again: p.sent.posted.slice(1) };
    };
    return {
      film: await run(film(1), { arrived: 0, all: false, again: [{}] }),
      here: await run(film(1), { arrived: 1, all: true, again: [] }),
      copy: await run(film(1, { copy: 'another' }), { arrived: 0, all: false, again: [] }),
      viewer: await run(show({ cancel: 'forget' }), { again: [{ search_seasons: [1] }] }),
      twice: await run(film(1), {}),
    };
  },

  async refused() {
    const p = await page({ arriving: [film(1)] }).start();
    await p.open();
    p.server.post = () => Promise.reject(new Error('Try again.'));
    await p.cancel('movie-1');
    const out = { row: p.told('movie-1'), errors: p.sent.errors.slice() };
    p.panel.close(true);
    await p.open();
    let refuse;
    p.server.post = () => new Promise((_, reject) => { refuse = reject; });
    await p.cancel('movie-1');
    p.panel.close(true);
    refuse(new Error('Try again.'));
    await settle();
    out.shut = p.sent.errors;
    return out;
  },

  async outage() {
    const p = await page({ arriving: [film(1, { minutes: null })], chip: { outage: 'client' } }).start();
    await p.open();
    const out = { client: { said: p.outage(), row: p.told('movie-1').when, chip: p.chip() } };
    const before = p.sent.got;
    click(p.doc, p.q('[data-act="reach"]'));
    await p.advance(1000);
    out.asked = p.sent.got - before;
    p.server.chip = { stops: ['no_indexer'] };
    p.server.arriving = [];
    await p.advance(5000);
    out.unset = { said: p.outage(), keys: p.keys(), stopped: p.chip().stopped };
    p.server.chip = {};
    p.server.arriving = [film(1)];
    await p.advance(30000);
    p.server.status = 500;
    await p.advance(5000);
    out.once = p.outage();
    await p.advance(10000);
    out.broken = { said: p.outage(), keys: p.keys(), word: p.chip().word };
    p.server.status = 200;
    await p.advance(20000);
    p.lose(true);
    out.lost = { said: p.outage(), keys: p.keys(), word: p.chip().word };
    p.lose(false);
    await settle();
    out.back = { said: p.outage(), keys: p.keys() };
    return out;
  },

  // The keyboard: Tab goes on to Undo, and a row that goes gives it to the panel.
  async keyboard() {
    const p = await page({ arriving: [film(1), film(2)] }).start();
    await p.open();
    p.row('movie-1').querySelector('[data-act="cancel"]').focus();
    p.server.post = () => new Promise(() => {});
    await p.cancel('movie-1');
    const at = () => p.doc.activeElement;
    const out = { gone: at().className };
    const host = p.doc.body.appendChild(p.doc.createElement('div'));
    host.id = 'ui-toast-host';
    const toast = host.appendChild(p.doc.createElement('div'));
    toast.className = 'ui-toast';
    const undo = toast.appendChild(p.doc.createElement('button'));
    const tab = (shiftKey) => fire(p.doc, at(), 'keydown', { key: 'Tab', shiftKey });
    tab(true);
    out.undo = at() === undo;
    tab(false);
    out.round = at().className;
    fire(p.doc, at(), 'keydown', { key: 'Escape' });
    out.shut = { open: p.panel.isOpen(), chip: at() === p.dl };
    return out;
  },

  // What Cancel sends for one row, and then its Undo, once the server answered as given.
  async undo() {
    const [row, answer] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page(row.seasons ? { arriving: [], looked: [row] } : { arriving: [row] }).start();
    await p.open();
    p.server.post = () => answer;
    await p.cancel(row.id || row.key);
    if (p.sent.undos[0]) p.sent.undos[0]();
    await settle();
    return p.sent.posted;
  },

  async loading() {
    const p = page();
    await p.open();
    const out = { before: p.keys() };
    p.lose(true);
    await settle();
    out.lost = p.keys();
    return out;
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)));
