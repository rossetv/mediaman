// Runs the real Downloads panel over the real downloading.js against the fake DOM, on the made-up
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

function page({ name = 'one', who = 'admin', phone = false, more = {}, copies = false, reduced = false, drawn = null } = {}) {
  asABrowser();
  const doc = makeDocument();
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).slice().forEach((fn) => fn(e));
  let clock = Date.parse(MADE.now);
  const timers = [];
  class Clocked extends Date {
    constructor(...a) { if (a.length) super(...a); else super(clock); }
    static now() { return clock; }
  }
  const sent = { got: [], posted: [], toasts: [], undos: [], errors: [], copies: [] };
  const server = { rows: [], quiet: [], ...moment(name, who), items: [], chip: CHIPS[name] || {}, rate: 61000000, status: 200, post: () => ({}), ...more };
  const setTimeout = (fn, ms) => { timers.push({ fn, at: clock + (ms || 0) }); return timers.length; };
  const clearTimeout = (id) => { if (id) timers[id - 1] = null; };
  const popped = [];
  const entries = [null];
  const history = {
    get state() { return entries[entries.length - 1]; },
    pushState(s) { entries.push(copy(s)); },
    back() { history.go(-1); },
    go(n) { entries.splice(entries.length + n); setImmediate(() => popped.forEach((fn) => fn({ stopImmediatePropagation() {} }))); },
  };
  const win = {
    performance: { now: () => clock },
    matchMedia: (q) => ({ matches: q.includes('reduced-motion') ? reduced : phone && q.includes('max-width'), addEventListener() {} }),
    setTimeout, clearTimeout, history,
    addEventListener: (type, fn) => { if (type === 'popstate') popped.push(fn); },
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
  ['core/dom.js', 'downloading.js', 'downloads/say.js', 'downloads/list.js', 'downloads/act.js', 'downloads/panel.js']
    .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  if (copies) {
    win.MM.downloads.copies = {
      open: (row, host) => { sent.copies.push({ row, host }); host.wide(true); },
      close: () => sent.copies.push('closed'),
    };
  }
  const q = (s) => doc.body.querySelector(s);
  const text = (node, s) => { const n = node && node.querySelector(s); return n ? n.textContent : ''; };
  const p = {
    doc, server, sent, q, lose, history, panel: win.MM.downloads.panel,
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
    async open(key) {
      await p.advance(0);
      p.panel.open(null, who === 'admin', null, key);
      await p.advance(0);
      return p;
    },
    row: (key) => doc.body.querySelectorAll('.la').find((li) => li.getAttribute('data-key') === key),
    keys: (list = '.la-list') => doc.body.querySelectorAll(list + ' .la').map((li) => li.getAttribute('data-key')),
    openRows: () => doc.body.querySelectorAll('.la.is-open').map((li) => li.getAttribute('data-key')),
    async press(node) { click(doc, node); await settle(); },
    act: (key, act) => p.press(p.row(key).querySelector('[data-act="' + act + '"]')),
    buttons: (key) => p.row(key).querySelectorAll('.la__acts .btn').map((b) => b.textContent),
    told: (key) => {
      const r = p.row(key);
      return r && { title: text(r, '.la__title'), when: text(r, '.la__when'), sub: text(r, '.la__sub'), notes: r.querySelectorAll('.dl-note').map((n) => n.textContent) };
    },
    all: (s) => doc.body.querySelectorAll(s).map((n) => n.textContent),
  };
  return p;
}

const scenarios = {
  async moments() {
    const out = {};
    for (const name of Object.keys(MADE.moments)) {
      for (const who of ['admin', 'member']) {
        const p = await page({ name, who }).open();
        out[name + '/' + who] = {
          rows: p.keys().map((k) => { const t = p.told(k); return [t.title, t.when, t.sub].join('|'); }),
          open: p.openRows(),
          chevrons: p.doc.body.querySelectorAll('.la').filter((li) => li.querySelector('.la__chev')).map((li) => p.told(li.getAttribute('data-key')).title),
          heads: p.all('.yo-group__head'),
          notes: p.all('.dl-stop h3'),
          empty: p.all('.dl-none h3'),
          quiet: p.all('.dl-quiet__head'),
          speed: p.all('.dl-speed'),
          buttons: p.doc.body.querySelectorAll('.la.is-open .la__acts .btn').map((b) => b.textContent),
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
    const row = p.row('tv-201');
    const out = {
      tiles: row.querySelectorAll('.dl-ep').map((t) => t.className.replace('dl-ep is-', '') + (t.getAttribute('href') ? ' plays' : '')),
      notes: p.told('tv-201').notes, buttons: p.buttons('tv-201'),
      poster: row.querySelector('.la__pic').getAttribute('aria-label'), asked: p.sent.got.slice(-1)[0],
    };
    p.panel.close();
    await p.advance(60000);
    out.shut = p.sent.got.slice(-1)[0];
    const many = await page({ name: 'mixed' }).open();
    out.closed = many.openRows();
    await many.act('movie-101', 'row');
    await many.act('tv-201', 'row');
    out.one = many.openRows();
    await many.act('tv-201', 'row');
    out.none = many.openRows();
    out.atKey = (await page({ name: 'mixed' }).open('movie-102')).openRows();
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
    const p = await page({ more: { rows } }).open(lost.key);
    return rows.map((r) => [p.told(r.key).sub, ...p.told(r.key).notes]);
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
    const node = p.row(second);
    node.querySelector('[data-act="row"]').focus();
    const focused = p.doc.activeElement;
    const rows = p.server.rows;
    // The first finishes, the rest come back the other way round with one more.
    const done = rows.find((r) => r.key === first);
    p.server.rows = [{ ...done, key: 'movie-999', title: 'New One' }].concat(rows.filter((r) => r !== done).reverse());
    p.server.items = [landed(first, '/watch/play/5')];
    await p.advance(30000);
    const out = {
      before: [first, second, third], after: p.keys(), same: p.row(second) === node, focus: p.doc.activeElement === focused,
      done: [p.told(first).when, p.row(first).querySelector('.la__pic').getAttribute('href'), p.buttons(first)],
    };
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
      out.row = p.row(key) ? p.told(key).when : null;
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

  async fold() {
    const p = await page({ name: 'busy' }).open();
    const out = { rows: p.keys().length, more: p.q('.la-more__b').textContent };
    await p.press(p.q('.la-more__b'));
    out.all = p.keys().length;
    return out;
  },

  async look() {
    const p = await page({ name: 'looking' }).open('movie-102');
    let answer;
    p.server.post = () => new Promise((resolve) => { answer = resolve; });
    await p.act('movie-102', 'look');
    const button = () => p.row('movie-102').querySelector('[data-act="look"]');
    const out = { busy: button().textContent };
    await p.press(button());
    answer({ stops: [] });
    await settle();
    out.after = [button().textContent, p.sent.toasts, p.sent.posted.length];
    const spent = await page({ name: 'quota' }).open('movie-102');
    await spent.act('movie-102', 'look');
    out.spent = [spent.sent.toasts, spent.sent.posted.length];
    return out;
  },

  async copies() {
    const p = await page({ name: 'season', copies: true, more: {} }).open();
    p.server.rows[0].eps[8].state = 'missing';
    await p.advance(30000);
    await p.act('tv-201', 'copies');
    const root = p.q('.dlp');
    const { row, host } = p.sent.copies[0];
    const out = { asked: [row.key, row.season, row.episode], title: p.q('.you__title').textContent, wide: root.classList.contains('is-wide'), box: host.box.classList.contains('is-on') };
    fire(p.doc, p.doc.activeElement, 'keydown', { key: 'Escape' });
    await settle();
    out.back = [p.q('.you__title').textContent, root.classList.contains('is-wide'), p.panel.isOpen(), p.doc.activeElement.textContent, p.sent.copies[1]];
    await p.act('tv-201', 'copies');
    p.sent.copies[2].host.chosen({});
    p.sent.copies[2].host.back();
    await settle();
    out.chosen = [p.told('tv-201').when, p.q('.you__title').textContent];
    out.without = (await page({ name: 'season' }).open()).buttons('tv-201');
    return out;
  },

  // Shut by Back or by Escape: the focus is where it was, and with motion reduced nothing of the
  // pane is left to fade.
  async shut() {
    const out = {};
    for (const way of ['back', 'escape']) {
      const p = page({ reduced: true });
      const chip = p.doc.body.appendChild(p.doc.createElement('button'));
      await p.advance(0);
      chip.focus();
      p.panel.open(chip, true);
      await settle();
      if (way === 'back') p.history.back();
      else fire(p.doc, p.doc.activeElement, 'keydown', { key: 'Escape' });
      await settle();
      out[way] = [p.panel.isOpen(), p.q('.dlp').hidden, p.doc.activeElement === chip];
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
      const li = p.doc.body.querySelectorAll('.la');
      out.push(li.map((row) => {
        const key = row.getAttribute('data-key');
        const pic = row.querySelector('a.la__pic');
        const t = p.told(key);
        const tiles = row.querySelectorAll('.dl-ep').map((e) => e.getAttribute('href') || e.className);
        return { key, tiles, when: t.when, sub: t.sub, notes: t.notes, play: pic && pic.getAttribute('href'), said: p.q('.dlp__said').textContent };
      }));
    }
    return out;
  },

  // No read has answered: refused, then signed out, then answered at last.
  async refused() {
    const p = page({ more: { status: 429 } });
    p.panel.open(null, true);
    const stands = () => [p.all('.dl-main > .sr-only'), p.all('.dl-stop h3'), p.all('.dl-none h3'), p.keys()];
    await p.advance(0);
    const out = { once: stands() };
    await p.advance(60000);
    out.twice = stands();
    p.server.status = 200;
    await p.advance(60000);
    out.answered = stands();
    const gone = page({ more: { status: 401 } });
    gone.panel.open(null, true);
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
    first.panel.open(null, true);
    out.first = first.all('.dl-main > .sr-only');
    // A page drawn with the header's answer, which has no rows: nothing is known of what comes,
    // however long the first read takes to answer.
    const drawn = page({ drawn: { summary: { active: 1 }, items: [], chip: {} }, more: { status: 429 } });
    drawn.panel.open(null, true);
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
