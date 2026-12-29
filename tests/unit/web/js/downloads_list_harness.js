// Runs the real Downloads page over the real downloading.js against the fake DOM, on the made-up
// answers of downloads_rows.json, and prints one scenario's outcome as JSON.
// Usage: node downloads_list_harness.js <scenario>
'use strict';
process.env.TZ = 'UTC';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const MADE = JSON.parse(fs.readFileSync(path.join(__dirname, 'downloads_rows.json'), 'utf8'));
const copy = (x) => JSON.parse(JSON.stringify(x));
const moment = (name, who = 'admin') => copy(MADE.moments[name][who]);
// What of the chip is over the moments that have something over them.
/* An item of the strip for a title that can be watched, as the route gives it. */
const landed = (key, play) => ({ key: 'engine::' + key.split('-')[1], tmdb_ref: 'tmdb-' + key, state: 'ready', listed: { key, state: 'ready', play, ready: 0, of: 0 } });
const CHIPS = {
  disk: { outage: 'paused', stops: ['nzbget_full'] },
  quota: { outage: '', stops: ['used_up 2026-01-06T02:00:00+00:00'] },
};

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
  Node.prototype.scrollIntoView = function () {};
  Node.prototype.animate = function () {
    const run = {};
    setImmediate(() => { if (run.onfinish) run.onfinish(); });
    return run;
  };
}

function page({ name = 'one', who = 'admin', phone = false, more = {}, copies = false, reduced = false, drawn = null, room = null } = {}) {
  asABrowser();
  const doc = makeDocument();
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).slice().forEach((fn) => fn(e));
  let clock = Date.parse(MADE.now);
  const timers = [];
  class Clocked extends Date {
    constructor(...a) { if (a.length) super(...a); else super(clock); }
    static now() { return clock; }
  }
  const sent = { got: [], posted: [], toasts: [], undos: [], errors: [], copies: [], held: 0 };
  const server = { rows: [], quiet: [], ...moment(name, who), items: [], chip: CHIPS[name] || {}, rate: 61000000, status: 200, post: () => ({}), ...more };
  const setTimeout = (fn, ms) => { timers.push({ fn, at: clock + (ms || 0) }); return timers.length; };
  const clearTimeout = (id) => { if (id) timers[id - 1] = null; };
  const win = {
    performance: { now: () => clock },
    matchMedia: (q) => ({ matches: q.includes('reduced-motion') ? reduced : phone && q.includes('max-width'), addEventListener() {} }),
    setTimeout, clearTimeout, addEventListener() {},
    location: { href: '/', pathname: '/', search: '', assign() {} },
  };
  doc.readyState = 'complete';
  win.MM = {
    api: {
      poll: (fn) => fn,
      messageOf: (err, fallback) => err.message || fallback,
      get: async (url) => {
        sent.got.push(url);
        const body = copy({ summary: { active: 0 }, items: server.items, own: [], rows: server.rows, quiet: server.quiet, rate: server.rate, chip: { outage: '', stops: [], ...server.chip } });
        if (server.status !== 200) throw Object.assign(new Error('no'), { status: server.status });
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
  // What a page is drawn with stands on it before any script runs.
  if (drawn) {
    const data = doc.body.appendChild(doc.createElement('script'));
    data.id = 'watch-page-data';
    data.textContent = JSON.stringify({ downloading: drawn });
  }
  ['core/dom.js', 'downloading.js', 'downloads/say.js', 'downloads/move.js', 'downloads/list.js', 'downloads/act.js', 'downloads/panel.js']
    .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  // How often the presses were held back, as a title that goes does.
  const moving = win.MM.dom.moving;
  win.MM.dom.moving = (...args) => { sent.held += 1; return moving(...args); };
  if (copies) win.MM.downloads.copies = {};
  // The pane's own box: its script hands it to the page.
  const box = doc.body.appendChild(doc.createElement('div'));
  box.className = 'dl-main';
  const panel = {
    open: (title) => win.MM.downloads.panel.show(box, { admin: who === 'admin', copies, room, title }),
    close: () => win.MM.downloads.panel.hide(true),
    leave: () => win.MM.downloads.panel.hide(false),
  };
  const q = (s) => doc.body.querySelector(s);
  const text = (node, s) => { const n = node && node.querySelector(s); return n ? n.textContent : ''; };
  // What the word under a poster says, apart from how many of a show are ready.
  const word = (node) => (node ? node.childNodes.filter((n) => n.tagName !== 'SMALL').map((n) => n.textContent).join('') : '');
  const live = (s) => doc.body.querySelectorAll(s).filter((n) => !n._gone);
  const of = (s, key) => live(s).find((n) => n.getAttribute('data-row') === key);
  const p = {
    doc, win, server, sent, q, lose, panel, list: win.MM.downloads.panel,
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
    // The first answer is in before the panel opens, as on a page that drew its header.
    async open() {
      await p.advance(0);
      p.panel.open();
      await p.advance(0);
      return p;
    },
    // A title's poster, and its tray while that is open.
    tile: (key) => of('.sh', key),
    tray: (key) => of('.tr', key),
    keys: (group) => live('.sh').filter((li) => !group || li.parentNode.getAttribute('data-key') === group).map((li) => li.getAttribute('data-row')),
    openRows: () => live('.sh.is-open').map((li) => li.getAttribute('data-row')),
    trays: () => live('.tr').map((t) => t.getAttribute('data-row')),
    async press(node) { click(doc, node); await settle(); },
    // The poster itself for 'row', else a button of the title's tray.
    act: (key, act) => p.press((act === 'row' ? p.tile(key) : p.tray(key)).querySelector('[data-act="' + act + '"]')),
    buttons: (key) => p.tray(key).querySelectorAll('.tr__act').map((b) => b.textContent),
    main: (key) => p.tray(key).querySelectorAll('.tr__act').filter((b) => /is-do|is-play/.test(b.className)).map((b) => b.textContent),
    told: (key) => {
      const tile = p.tile(key);
      const tray = p.tray(key);
      return tile && {
        title: text(tile, '.sh__title'), when: word(tile.querySelector('.sh__word')), ready: text(tile, '.sh__word small'),
        sub: [text(tray, '.tr__title > span'), text(tray, '.tr__sub')].filter(Boolean).join(' · '), say: text(tray, '.tr__say'), notes: tray ? tray.querySelectorAll('.dl-note').filter((n) => !n.classList.contains('tr__sub')).map((n) => n.textContent) : [],
      };
    },
    // Each heading with what stands at its right, and the titles under it.
    groups: () => live('.sh-grid').map((ul) => {
      const head = ul.previousElementSibling;
      return [head.querySelector('span').textContent, text(head, 'small'), ul.querySelectorAll('.sh').map((li) => li.getAttribute('data-row'))];
    }),
    // What the posters and the tray of each line stand like, in the order they are read.
    order: (group) => live('.sh-grid').find((ul) => ul.getAttribute('data-key') === group).children
      .filter((n) => !n._gone).map((n) => (n.classList.contains('tr') ? 'tray:' : '') + n.getAttribute('data-row')),
    all: (s) => live(s).map((n) => n.textContent),
  };
  return p;
}

const scenarios = {
  async moments() {
    const out = {};
    for (const name of Object.keys(MADE.moments)) {
      for (const who of ['admin', 'member']) {
        const p = await page({ name, who }).open();
        const open = p.openRows();
        out[name + '/' + who] = {
          rows: p.keys().map((k) => { const t = p.told(k); return [t.title, t.when].join('|'); }),
          groups: p.groups().map(([words, right]) => [words, right]),
          open,
          notes: p.all('.dl-stop h3'),
          empty: p.all('.dl-none h3'),
          quiet: p.all('.dl-quiet__head'),
          speed: p.all('.dl-speed').concat(p.all('.dl-head small').filter((t) => t !== 'Looks again')),
          buttons: open.length ? p.buttons(open[0]) : [],
        };
      }
    }
    return out;
  },

  // What a season's time is of, where not all of it comes by then.
  async whole() {
    const told = async (change) => {
      const answer = moment('season');
      change(answer.rows[0]);
      const notes = (await page({ name: 'season', more: answer }).open()).told('tv-201').notes;
      return notes[notes.length - 1].split(' · ')[0];
    };
    const states = (row, from, state) => row.eps.slice(from).forEach((e) => { e.state = state; });
    return {
      all: await told(() => {}),
      missing: await told((row) => { row.not_all = true; states(row, 6, 'missing'); }),
      inLine: await told((row) => { row.not_all = true; states(row, 6, 'waiting'); }),
      later: await told((row) => { row.not_all = true; }),
    };
  },

  async inside() {
    const p = await page({ name: 'season' }).open();
    const row = p.tray('tv-201');
    const out = {
      tiles: row.querySelectorAll('.dl-ep').map((t) => t.className.replace('dl-ep is-', '') + (t.getAttribute('href') ? ' plays' : '')),
      notes: p.told('tv-201').notes, buttons: p.buttons('tv-201'),
      poster: p.tile('tv-201').querySelector('.sh__play').getAttribute('aria-label'), asked: p.sent.got.slice(-1)[0],
    };
    p.panel.close();
    await p.advance(60000);
    out.shut = p.sent.got.slice(-1)[0];
    const many = await page({ name: 'mixed' }).open();
    out.arrived = many.openRows();
    await many.act('movie-101', 'row');
    await many.act('tv-201', 'row');
    out.one = many.openRows();
    await many.act('tv-201', 'row');
    out.none = many.openRows();
    return out;
  },

  // What the row says of a copy an admin chose, where it takes another's place and where it was lost.
  async hand() {
    const row = moment('one').rows[0];
    const lost = moment('broken').rows[0];
    const rows = [
      { ...row, hand: true, why: 'person_copy' },
      { ...lost, hand_broken: false, hand_unfetched: true },
    ];
    const p = await page({ more: { rows } }).open();
    const out = [];
    for (const r of rows) {
      if (!p.tray(r.key)) await p.act(r.key, 'row');
      out.push([p.told(r.key).say, ...p.told(r.key).notes]);
    }
    return out;
  },

  // With nothing coming, the panel is still read for while it is looked at.
  async pace() {
    const p = await page({ name: 'empty' }).open();
    const reads = async () => { const n = p.sent.got.length; await p.advance(20000); return p.sent.got.length - n; };
    const out = { open: await reads() };
    p.panel.close();
    await p.advance(60000);
    out.shut = await reads();
    return out;
  },

  async kept() {
    const p = await page({ name: 'three' }).open();
    const [first, second, third] = p.keys();
    await p.act(second, 'row');
    const node = p.tile(second);
    node.querySelector('[data-act="row"]').focus();
    const focused = p.doc.activeElement;
    const rows = p.server.rows;
    // The first finishes, the rest come back the other way round with one more.
    const done = rows.find((r) => r.key === first);
    p.server.rows = [{ ...done, key: 'movie-999', title: 'New One' }].concat(rows.filter((r) => r !== done).reverse());
    p.server.items = [landed(first, '/watch/play/5')];
    await p.advance(30000);
    const out = {
      before: [first, second, third], after: p.keys(), same: p.tile(second) === node, focus: p.doc.activeElement === focused,
      open: p.trays(), done: [p.told(first).when, p.tile(first).querySelector('.sh__play').getAttribute('href')],
    };
    await p.act(first, 'row');
    out.done.push(p.buttons(first), p.main(first));
    p.panel.close();
    await p.open();
    out.again = p.keys();
    return out;
  },

  async stop() {
    const press = async (name, key, answer, opts = {}) => {
      const p = await page({ name, ...opts }).open(key);
      let answered;
      p.server.post = () => new Promise((resolve, reject) => { answered = [resolve, reject]; });
      await p.act(key, 'stop');
      const out = { atOnce: p.keys().includes(key) };
      const stopped = p.server.rows.filter((r) => r.key === key);
      if (answer.error) answered[1](Object.assign(new Error('no'), answer));
      else {
        if (!answer.all) p.server.rows = p.server.rows.filter((r) => r.key !== key);
        else { p.server.rows = []; p.server.items = [landed(key, '/watch/play/5')]; }
        // A show stopped with episodes that play is told as ready: it did not finish.
        if (opts.readyAfter) p.server.items = [landed(key, '/watch/play/5')];
        answered[0](answer);
      }
      await settle();
      await p.advance(2000);
      out.said = p.sent.toasts.concat(p.sent.errors);
      out.row = p.tile(key) ? p.told(key).when : null;
      out.posted = p.sent.posted[0];
      if (p.sent.undos[0]) {
        p.server.post = () => ({});
        p.server.rows = p.server.rows.concat(stopped);
        p.sent.undos[0]();
        await settle();
        await p.advance(2000);
        out.again = p.sent.posted.slice(1);
        out.back = p.openRows();
      }
      return out;
    };
    return {
      film: await press('one', 'movie-101', { again: [{}], arrived: 0, all: false }),
      season: await press('season', 'tv-201', { again: [{ season: 1, episodes: [4] }], arrived: 1, all: false }, { readyAfter: true }),
      member: await press('one', 'movie-101', { again: [{}] }, { who: 'member' }),
      late: await press('one', 'movie-101', { again: [], arrived: 0, all: true }),
      importing: await press('one', 'movie-101', { error: 'importing' }),
    };
  },

  async quiet() {
    const made = moment('fix').quiet[0];
    const p = await page({ name: 'fix', more: { quiet: [{ ...made, key: 'tv-202:copy' }] } }).open();
    const out = { closed: p.q('.dl-quiet__head').getAttribute('aria-expanded') };
    await p.press(p.q('.dl-quiet__head'));
    out.lines = p.all('.dl-quiet__row p');
    await p.press(p.q('.dl-quiet__row .yo-mini'));
    out.posted = p.sent.posted[0];
    out.said = p.sent.toasts;
    return out;
  },

  // The tray that stays for a line's next show takes none of the last one's bars along.
  async swap() {
    const [rows] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ more: { rows } }).open();
    const [first, second] = rows.map((r) => r.key);
    const drawn = (key) => [...p.tray(key).querySelectorAll('progress'), ...p.tray(key).querySelectorAll('.tr-ring__fill')];
    const before = drawn(first);
    await p.act(second, 'row');
    return { drawn: before.length, kept: drawn(second).filter((n) => before.includes(n)).length };
  },

  async refusedCopy() {
    const made = moment('fix').quiet[0];
    const p = await page({ name: 'fix', more: { quiet: [{ ...made, key: 'tv-202:copy' }] } }).open();
    p.server.post = () => { throw new Error('NZBGet said no.'); };
    await p.press(p.q('.dl-quiet__head'));
    await p.press(p.q('.dl-quiet__row .yo-mini'));
    return p.sent.errors;
  },

  async watched() {
    const made = moment('fix').quiet[0];
    const p = await page({ name: 'fix', more: { quiet: [{ ...made, step: 'watched' }] } }).open();
    return { head: p.all('.dl-quiet__head'), rows: p.all('.dl-quiet__row p') };
  },

  async fold() {
    const p = await page({ name: 'busy' }).open();
    const out = { rows: p.keys().length, more: p.q('.la-more__b').textContent };
    await p.press(p.q('.la-more__b'));
    out.all = p.keys().length;
    return out;
  },

  async look() {
    const p = await page({ name: 'looking' }).open();
    if (!p.tray('movie-102')) await p.act('movie-102', 'row');
    let answer;
    p.server.post = () => new Promise((resolve) => { answer = resolve; });
    await p.act('movie-102', 'look');
    const button = () => p.tray('movie-102').querySelector('[data-act="look"]');
    const out = { busy: button().textContent };
    await p.press(button());
    answer({ stops: [] });
    await settle();
    out.answered = button().textContent;
    await p.advance(30000);
    out.after = [button().textContent, p.sent.toasts, p.sent.posted.length];
    const spent = await page({ name: 'quota' }).open();
    if (!spent.tray('movie-102')) await spent.act('movie-102', 'row');
    await spent.act('movie-102', 'look');
    out.spent = [spent.sent.toasts, spent.sent.posted.length];
    return out;
  },

  // Other copies is a place of the panel: the tray's button leads there, where it may be had.
  async copies() {
    const p = await page({ name: 'season', copies: true }).open();
    const button = p.tray('tv-201').querySelector('[data-act="copies"]');
    const out = { to: button.getAttribute('data-you-go'), words: button.textContent };
    const without = await page({ name: 'season' }).open();
    out.without = without.buttons('tv-201');
    p.list.chosen('tv-201');
    out.chosen = p.told('tv-201').when;
    return out;
  },

  // What was opened and unfolded is there again for who comes back, and gone once the panel is shut.
  // Which title stands opened on arriving, once closed, and by its address.
  async arrive() {
    const rows = JSON.parse(process.argv[3]);
    const more = { rows, quiet: [] };
    const p = await page({ more }).open();
    const out = { first: p.openRows(), order: p.keys(), art: p.tile(rows[0].key).querySelectorAll('[data-v]').map((n) => n.getAttribute('data-v')) };
    await p.act(out.first[0], 'row');
    await p.advance(60000);
    p.panel.leave();
    await p.open();
    out.closed = p.openRows();
    p.panel.close();
    await p.open();
    out.afresh = p.openRows();
    const named = page({ more });
    await named.advance(0);
    named.panel.open(rows[1].key);
    await named.advance(0);
    out.named = named.openRows();
    out.none = (await page({ more: { rows: [], quiet: [] } }).open()).openRows();
    return out;
  },

  // Find something of an empty page: the pane closes, moves the keyboard, and only then is the
  // search field to take it.
  async find() {
    const p = await page({ more: { rows: [], quiet: [] } }).open();
    const field = p.doc.body.appendChild(p.doc.createElement('input'));
    field.className = 'watch-search__input';
    p.win.MM.you = { close: () => Promise.resolve(true) };
    await p.press(p.q('.dl-none [data-act="search"]'));
    p.doc.activeElement = p.doc.body; // the pane, gone, puts the keyboard elsewhere
    await p.advance(1000);
    return p.doc.activeElement === field;
  },

  async kept_open() {
    const p = await page({ name: 'three' }).open();
    const [, second] = p.keys();
    await p.act(second, 'row');
    const value = p.list.keep();
    p.panel.close();
    await p.open();
    const out = { afresh: p.trays() };
    p.list.put(value);
    out.put = p.trays();
    p.panel.leave();
    await p.open();
    out.left = p.trays();
    return out;
  },

  // Where the tray stands, at four across and at three, and what another press does with it.
  async tray() {
    const [rows, phone] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ more: { rows }, phone }).open();
    // The first stands open on arriving.
    await p.act('movie-1', 'row');
    const out = { closed: p.trays(), orders: [] };
    const node = () => p.q('.tr');
    for (const key of ['movie-1', 'movie-2', 'movie-7', 'movie-8']) {
      const before = node();
      await p.act(key, 'row');
      out.orders.push({ key, order: p.order('come'), trays: p.trays(), same: node() === before, expanded: p.tile(key).querySelector('.sh__b').getAttribute('aria-expanded'), controls: p.tile(key).querySelector('.sh__b').getAttribute('aria-controls') });
    }
    const held = p.sent.held;
    await p.act('movie-8', 'row');
    out.shut = [p.trays(), p.tile('movie-8').querySelector('.sh__b').getAttribute('aria-controls')];
    out.held = p.sent.held - held;
    // A title that is gone is another matter.
    p.server.rows = p.server.rows.filter((r) => r.key !== 'movie-2');
    await p.advance(30000);
    out.gone = p.sent.held - held;
    return out;
  },

  // A poll moves the open title: down a line, then to another group.
  async moves() {
    const [rows] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ more: { rows }, copies: true }).open();
    await p.act('movie-2', 'row');
    p.tray('movie-2').querySelector('[data-act="stop"]').focus();
    const at = () => ({ order: p.order('come'), focus: p.doc.activeElement.textContent, inTray: !!p.doc.activeElement.closest('.tr') });
    // Looked for, then downloading.
    const sought = p.server.rows.find((r) => r.key === 'movie-9');
    await p.act('movie-9', 'row');
    p.tray('movie-9').querySelector('[data-act="stop"]').focus();
    Object.assign(sought, { state: 'downloading', percent: 5, left: 900, none: '', next_look: null });
    await p.advance(30000);
    return { moved: at(), openRows: p.openRows() };
  },

  // What comes above is held still, so that the page does not shift under the person.
  async stays() {
    const [rows] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ more: { rows } }).open();
    await p.act('movie-3', 'row');
    const box = p.q('.dl-main');
    box.scrollTop = 100;
    box.getBoundingClientRect = () => ({ top: 0, bottom: 600 });
    let push = 0;
    Node.prototype.getBoundingClientRect = function () {
      return { top: (this.getAttribute && this.getAttribute('data-row') === 'movie-3' ? 200 : 0) + push, bottom: 260 + push, left: 0, right: 20, width: 20, height: 20 };
    };
    const before = box.scrollTop;
    p.server.rows = p.server.rows.concat({ ...rows[0], key: 'movie-77', title: 'Late One' });
    // The new poster pushes what is under it down by a line.
    const insert = Node.prototype.insertBefore;
    Node.prototype.insertBefore = function (c, ref) { if (this.isConnected && c.nodeType === 1 && c.getAttribute('data-row') === 'movie-77') push = 150; return insert.call(this, c, ref); };
    await p.advance(30000);
    return { before, after: box.scrollTop };
  },

  // An opened tray that reaches under the foot is scrolled up to, its poster staying in sight.
  async brought() {
    const [rows] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ more: { rows } }).open();
    const box = p.q('.dl-main');
    const by = [];
    box.scrollBy = (o) => by.push(o.top);
    const tops = { view: { top: 0, bottom: 600 }, tray: { top: 500, bottom: 700 }, tile: { top: 300, bottom: 480 } };
    box.getBoundingClientRect = () => tops.view;
    Node.prototype.getBoundingClientRect = function () { return this.classList.contains('tr') ? tops.tray : tops.tile; };
    const press = async (key, next) => { Object.assign(tops, next); await p.act(key, 'row'); await p.advance(1000); };
    await p.act('movie-1', 'row'); // open on arriving: shut it first
    by.length = 0;
    await press('movie-1', {});
    // Too tall for the view: no further than keeps the poster in it.
    await press('movie-5', { tray: { top: 500, bottom: 1400 } });
    // The poster above the view, as after another tray closed over it.
    await press('movie-2', { tray: { top: 100, bottom: 300 }, tile: { top: -50, bottom: 130 } });
    return by;
  },

  // One season at a time, the earliest that lacks an episode first, and what is said of the missing.
  async seasons() {
    const [rows, who] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ who, more: { rows } }).open();
    const tray = () => p.tray(rows[0].key);
    const shown = () => ({
      pills: tray().querySelectorAll('.dl-seasons .fpill').map((b) => [b.textContent, b.getAttribute('aria-pressed')]),
      episodes: tray().querySelectorAll('.dl-ep').length, note: tray().querySelectorAll('.dl-note').map((n) => n.textContent).filter((t) => /^Episode/.test(t)),
    });
    const out = { first: shown() };
    const other = tray().querySelectorAll('.dl-seasons .fpill')[0];
    if (other) {
      await p.press(other);
      await p.advance(30000);
      out.other = shown();
      out.sameNode = tray().querySelectorAll('.dl-seasons .fpill')[0] === other;
      p.panel.close();
      await p.open();
      out.again = shown();
    }
    return out;
  },

  // The route's own answers as a title lands, one after another into an open panel.
  async lands() {
    const [who, ...answers] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ who, more: answers[0] }).open();
    const out = [];
    for (const answer of answers) {
      Object.assign(p.server, answer);
      await p.advance(30000);
      out.push(p.keys().map((key) => {
        const pic = p.tile(key).querySelector('.sh__play');
        const t = p.told(key);
        const tray = p.tray(key);
        const tiles = tray ? tray.querySelectorAll('.dl-ep').map((e) => e.getAttribute('href') || e.className) : [];
        return { key, tiles, when: t.when, sub: t.sub, notes: t.notes, play: pic && pic.getAttribute('href'), said: p.q('.dl-said').textContent };
      }));
    }
    return out;
  },

  // Every title's buttons and which is the main one, on the made-up rows given.
  async presses() {
    const [who, rows] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ who, more: { rows }, copies: true }).open();
    const out = {};
    for (const key of p.keys()) {
      if (!p.tray(key)) await p.act(key, 'row');
      out[key] = { buttons: p.buttons(key), main: p.main(key) };
    }
    out.groups = p.groups();
    return out;
  },

  // A double tap on a poster of a later line: the second tap comes down on the new tray's Stop.
  async double() {
    const [rows] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ more: { rows } }).open();
    await p.act('movie-1', 'row');
    await p.advance(2000);
    const tap = async (node, detail) => {
      fire(p.doc, node, 'pointerdown');
      click(p.doc, node, { detail });
      await settle();
    };
    await tap(p.tile('movie-5').querySelector('[data-act="row"]'), 1);
    await p.advance(150);
    await tap(p.tray('movie-5').querySelector('[data-act="stop"]'), 2);
    const out = { double: p.sent.posted.length };
    await p.advance(2000);
    if (p.tray('movie-5')) await tap(p.tray('movie-5').querySelector('[data-act="stop"]'), 1);
    out.later = p.sent.posted.length;
    return out;
  },

  // A tray folding shut stays where it was, and the lines after it are not taken out and put back.
  async closing() {
    const [rows] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ more: { rows } }).open();
    await p.act('movie-1', 'row');
    Node.prototype.animate = () => ({});
    const moved = [];
    const insert = Node.prototype.insertBefore;
    Node.prototype.insertBefore = function (c, ref) { if (c.nodeType === 1 && c.isConnected) moved.push(c.getAttribute('data-row')); return insert.call(this, c, ref); };
    await p.act('movie-1', 'row');
    const grid = p.q('.sh-grid').children.map((n) => (n.classList.contains('tr') ? 'tray:' : '') + n.getAttribute('data-row'));
    return { grid, moved: moved.filter(Boolean) };
  },

  // A press that fails: its title's tray says why, also where the press had shut it.
  async failed() {
    const p = await page({ name: 'one' }).open();
    const [key] = p.keys();
    p.server.post = () => { throw Object.assign(new Error('NZBGet didn’t answer.'), {}); };
    await p.act(key, 'stop');
    await p.advance(2000);
    const error = () => (p.tray(key) ? p.all('.tr .dl-error') : null);
    const out = { open: p.trays(), error: error(), toasted: p.sent.errors.slice() };
    p.server.post = () => new Promise(() => {});
    await p.act(key, 'stop');
    await p.advance(2000);
    out.next = p.all('.tr .dl-error');
    return out;
  },

  // Looked for by a press, and nothing found.
  // Refused after another poster was opened.
  async failedElsewhere() {
    const p = await page({ name: 'three' }).open();
    const [second, first] = p.keys();
    await p.act(first, 'row');
    await p.advance(2000);
    let refuse;
    p.server.post = () => new Promise((resolve, reject) => { refuse = reject; });
    await p.act(first, 'stop');
    await p.act(second, 'row');
    refuse(new Error('NZBGet said no.'));
    await settle();
    return { title: p.server.rows.find((r) => r.key === first).title, open: p.trays(), second, said: p.sent.errors };
  },

  // The bars that stand in a poster's button.
  async posterBars() {
    const p = await page({ name: 'three' }).open();
    return p.doc.body.querySelectorAll('.sh__b progress').map((b) => b.getAttribute('aria-hidden'));
  },

  async nothing() {
    const [rows, answer] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ more: { rows } }).open();
    const [key] = p.keys();
    const told = () => [p.told(key).when, p.told(key).say];
    let done;
    p.server.post = () => new Promise((resolve) => { done = resolve; });
    await p.act(key, 'look');
    const out = { busy: told() };
    p.server.rows = [Object.assign({}, p.server.rows[0], answer)];
    done({ stops: [] });
    await settle();
    await p.advance(30000);
    out.after = told();
    out.toasts = p.sent.toasts;
    return out;
  },

  // Pressed, then mediaman looks: what stands from the press until the lists say otherwise.
  async looks() {
    const [before, during, nothing, found, unsent] = process.argv.slice(3).map((a) => JSON.parse(a));
    const start = async () => {
      const p = await page({ more: { rows: [before] }, copies: true }).open();
      const [key] = p.keys();
      p.server.post = () => ({ stops: [] });
      const stands = () => ({ groups: p.groups().map(([words, , keys]) => [words, keys]), tiles: p.buttons(key), when: p.told(key).when });
      const read = async (row) => { p.server.rows = [row]; await p.advance(30000); return stands(); };
      return { p, key, stands, read };
    };
    const { p, key, stands, read } = await start();
    const out = { before: stands(), main: p.main(key) };
    await p.act(key, 'look');
    out.answered = stands();
    out.looking = await read(during);
    out.still = await read(during);
    const look = p.tray(key).querySelector('[data-act="look"]');
    out.held = [p.main(key), look.getAttribute('aria-disabled')];
    await p.press(look);
    out.posted = p.sent.posted.length;
    out.nothing = await read(nothing);
    // Done with: found being looked for again, by itself, it says so.
    out.later = await read(during);
    const success = await start();
    await success.p.act(success.key, 'look');
    await success.read(during);
    out.found = await success.read(found);
    const queued = await start();
    await queued.p.act(queued.key, 'look');
    await queued.read(during);
    out.waiting = await queued.read(unsent);
    // The list is ahead of the press's answer.
    const slow = await start();
    slow.p.server.post = () => new Promise(() => {});
    await slow.p.act(slow.key, 'look');
    out.unanswered = await slow.read(during);
    // Stopped meanwhile, and refused: the title is back as the list has it.
    const stopped = await start();
    await stopped.p.act(stopped.key, 'look');
    await stopped.read(during);
    stopped.p.server.post = () => Promise.reject(Object.assign(new Error('no'), { message: 'Not now.' }));
    await stopped.p.act(stopped.key, 'stop');
    out.stopped = [stopped.p.sent.posted[1][0], stopped.stands()];
    // The list cannot be read: nothing is left busy.
    const failing = await start();
    await failing.p.act(failing.key, 'look');
    failing.p.server.status = 500;
    await failing.p.advance(120000);
    out.unread = failing.stands();
    // Refused, the reason is said at once and the button is back.
    const refused = await start();
    refused.p.server.post = () => Promise.reject(Object.assign(new Error('no'), { message: 'Not now.' }));
    await refused.p.act(refused.key, 'look');
    out.refused = [await refused.read(during), refused.p.tray(refused.key).querySelector('.tr__error').textContent];
    return out;
  },

  // What the tray of each given row shows.
  async states() {
    const [who, rows] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ who, more: { rows } }).open();
    const out = {};
    for (const key of p.keys()) {
      if (!p.tray(key)) await p.act(key, 'row');
      const tray = p.tray(key);
      const tile = p.tile(key);
      const pill = tile.querySelector('.sh__step');
      out[key] = {
        pill: pill ? pill.textContent : '',
        steps: tray.querySelectorAll('.tr-step').map((s) => [s.className.replace('tr-step is-', ''), s.textContent]),
        said: tray.querySelectorAll('.tr__say').map((s) => s.textContent),
        tiles: tray.querySelectorAll('.dl-ep').map((t) => t.className.replace('dl-ep is-', '') + (t.querySelector('progress') ? ' ' + t.querySelector('progress').getAttribute('value') : '')),
        agenda: tray.querySelectorAll('.tr-now > div').map((d) => d.childNodes.map((n) => n.textContent).join('|')),
        notes: p.told(key).notes,
      };
    }
    return out;
  },

  // A title that goes is drawn while it fades, and leaves nothing behind.
  async goes() {
    const [rows] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ more: { rows } }).open();
    await p.act('movie-1', 'row');
    p.server.rows = p.server.rows.slice(1);
    await p.advance(30000);
    return { titles: p.q('.dl-main').querySelectorAll('.sh').length, trays: p.q('.dl-main').querySelectorAll('.tr').length };
  },

  // No read has answered: refused, then signed out, then answered at last.
  async refused() {
    const p = page({ more: { status: 429 } });
    p.panel.open();
    const stands = () => [p.all('.dl-main > .sr-only'), p.all('.dl-stop h3'), p.all('.dl-none h3'), p.keys()];
    await p.advance(0);
    const out = { once: stands() };
    await p.advance(60000);
    out.twice = stands();
    p.server.status = 200;
    await p.advance(60000);
    out.answered = stands();
    const gone = page({ more: { status: 401 } });
    gone.panel.open();
    await gone.advance(2000);
    out.signedOut = [gone.all('.dl-none h3'), gone.all('.dl-main > .sr-only')];
    return out;
  },

  async unreached() {
    const p = await page({ name: 'one' }).open();
    p.lose(true);
    await settle();
    const out = { lost: [p.all('.dl-stop h3'), p.keys()] };
    p.lose(false);
    await settle();
    // It answers, but not this: twice in a row.
    p.server.status = 500;
    await p.advance(60000);
    out.broken = [p.all('.dl-stop h3'), p.told('movie-101').when];
    p.server.status = 401;
    await p.advance(30000);
    out.signedOut = [p.all('.dl-none h3'), p.keys()];
    const first = page();
    first.panel.open();
    out.first = first.all('.dl-main > .sr-only');
    // A page drawn with the header's answer, which has no rows: nothing is known of what comes,
    // however long the first read takes to answer.
    const drawn = page({ drawn: { summary: { active: 1 }, items: [], chip: {} }, more: { status: 429 } });
    drawn.panel.open();
    await drawn.advance(2000);
    out.drawn = [drawn.all('.dl-main > .sr-only'), drawn.all('.dl-none h3')];
    return out;
  },

  // What Stop sends for one row, and then its Undo, once the server answered as given.
  async undo() {
    const [row, answer] = process.argv.slice(3).map((a) => JSON.parse(a));
    const p = await page({ who: row.press === 'forget' ? 'member' : 'admin', more: { rows: [row], quiet: [] } }).open(row.key);
    p.server.post = () => answer;
    await p.act(row.key, 'stop');
    if (p.sent.undos[0]) p.sent.undos[0]();
    await settle();
    return p.sent.posted;
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)));
