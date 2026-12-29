// Runs panel/save.js with the real MM.api errors against a made-up server and a clock it moves,
// and prints one scenario's outcome as JSON. Usage: node panel_save_harness.js <scenario> [json]
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const clone = (x) => JSON.parse(JSON.stringify(x));

const TITLES = ['Monsoon Hotel', 'Neon Pastoral', 'Snowblind'];
const ANSWERS = {
  two: { known: true, count: 2, ids: ['1', '2'], bytes: 3 * 2 ** 30, titles: TITLES.slice(0, 2).map((title) => ({ title })), today: { count: 1 } },
  estimate: { known: true, about: true, count: 13, ids: Array.from({ length: 13 }, (_, i) => String(i + 1)), bytes: 130 * 2 ** 30, titles: TITLES.map((title) => ({ title })), today: { count: 13 } },
  many: { known: true, count: 5, ids: ['1', '2', '3', '4', '5'], bytes: 61 * 2 ** 30, titles: TITLES.map((title) => ({ title })), today: { count: 3 } },
  // As many as two, and no bigger, with another title in the place of one.
  others: { known: true, count: 2, ids: ['1', '3'], bytes: 3 * 2 ** 30, titles: [TITLES[0], TITLES[2]].map((title) => ({ title })), today: { count: 1 } },
  // The titles of two, grown.
  bigger: { known: true, count: 2, ids: ['1', '2'], bytes: 90 * 2 ** 30, titles: TITLES.slice(0, 2).map((title) => ({ title })), today: { count: 1 } },
  none: { known: true, count: 0, bytes: 0, titles: [], today: { count: 0 } },
  unknown: { known: false, count: 0, bytes: 0, titles: [], today: { count: 0 } },
  // Each says nothing would go, in a shape that cannot be trusted to mean it.
  malformed: { known: true, titles: [] },
  'no figure for today': { known: true, count: 0, bytes: 0, titles: [] },
  'more today than at all': { known: true, count: 0, bytes: 0, titles: [], today: { count: 1 } },
  'a count and no names': { known: true, count: 3, bytes: 9, titles: [], today: { count: 0 } },
  'titles it does not tell apart': { known: true, count: 1, bytes: 9, titles: [{ title: 'Snowblind' }], today: { count: 0 } },
  'names and a count of none': { known: true, count: 0, bytes: 9, titles: [{ title: 'Snowblind' }], today: { count: 0 } },
  'no size': { known: true, count: 0, titles: [], today: { count: 0 } },
  'known in words': { known: 'true', count: 0, bytes: 0, titles: [], today: { count: 0 } },
  nothing: null,
};

function world(stored = {}) {
  const doc = makeDocument();
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  doc.documentElement.classList.add('has-you');

  let now = 0;
  let timers = [];
  let ids = 0;
  const w = {
    doc,
    server: clone(stored),
    // How the next requests go; a list is used up one at a time.
    put: [], get: [], wouldGo: 'none', answerYes: true, confirms: true,
    requests: [], said: [], errors: [], asked: [], saved: [], logged: [],
  };

  const ctx = {
    document: doc, URL, URLSearchParams, AbortController,
    console: { error: (m) => w.logged.push(m), warn() {}, log() {} },
    location: { pathname: '/', search: '', href: 'http://app.example/' },
    addEventListener: (type, fn) => { (ctx.listeners[type] = ctx.listeners[type] || []).push(fn); },
    listeners: {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    setTimeout: (fn, ms) => { timers.push({ id: ++ids, at: now + (ms || 0), fn }); return ids; },
    clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const load = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx);
  load('core/api.js');
  const { APIError } = ctx.MM.api;
  const refusal = (status, data = {}) => new APIError(data.error, data.message, status, null, data);
  const silence = () => new APIError('network_error', 'mediaman didn’t answer.', 0);

  const masked = () => {
    const out = clone(w.server);
    ['plex_token', 'smtp_password', 'openai_api_key'].forEach((k) => { if (out[k]) out[k] = '****'; });
    return out;
  };

  function store(body) {
    Object.keys(body).forEach((key) => {
      const value = body[key];
      if (key === 'plex_libraries_base') return;
      if (key === 'plex_libraries') {
        const base = body.plex_libraries_base || [];
        const kept = (w.server.plex_libraries || []).filter((id) => value.includes(id) || !base.includes(id));
        w.server.plex_libraries = kept.concat(value.filter((id) => !base.includes(id) && !kept.includes(id)));
      } else if (key === 'disk_thresholds') {
        const merged = { ...w.server.disk_thresholds, ...value };
        Object.keys(merged).forEach((lib) => { if (!merged[lib].path) delete merged[lib]; });
        w.server.disk_thresholds = merged;
      } else if (value === '__CLEAR__') delete w.server[key];
      else w.server[key] = value;
    });
  }

  ctx.MM.api.get = (url) => {
    w.requests.push(['GET', url]);
    const how = w.get.shift();
    if (how === 'silent') return Promise.reject(silence());
    if (how === 'error') return Promise.reject(refusal(500));
    return Promise.resolve(masked());
  };
  ctx.MM.api.put = (url, body) => {
    w.requests.push(['PUT', url, clone(body)]);
    const how = w.put.shift() || 'ok';
    const saved = () => {
      store(body);
      return { ok: true, plex_libraries: w.server.plex_libraries || [], disk_thresholds: w.server.disk_thresholds || {} };
    };
    if (how === 'ok') return Promise.resolve(saved());
    if (how === 'hold') return new Promise((resolve, reject) => { w.release = (no) => (no ? reject(refusal(422)) : resolve(saved())); });
    if (how === 'lostStored') { store(body); return Promise.reject(silence()); }
    if (how === 'lostNot') return Promise.reject(silence());
    if (how === 'reauth') return Promise.reject(refusal(403, { reauth_required: true }));
    return Promise.reject(refusal(how.status, how.data));
  };
  ctx.MM.api.post = (url, body) => {
    w.requests.push(['POST', url, clone(body)]);
    if (w.wouldGo === 'fail') return Promise.reject(refusal(500));
    if (w.wouldGo === 'late') return new Promise(() => {});
    // A list is used up one at a time, and its last stands.
    const answer = !Array.isArray(w.wouldGo) ? w.wouldGo : w.wouldGo.length > 1 ? w.wouldGo.shift() : w.wouldGo[0];
    if (answer === 'fail') return Promise.reject(refusal(500));
    return Promise.resolve(clone(typeof answer === 'string' ? ANSWERS[answer] : answer));
  };
  ctx.MM.reauth = {
    run: (fn) => fn().catch((err) => {
      if (!err.data.reauth_required) throw err;
      if (!w.confirms) throw new APIError('reauth_cancelled', 'Cancelled', 0);
      return fn();
    }),
  };
  ctx.MM.parts = {
    say: (text, opts) => (opts.error ? w.errors.push(text) : w.said.push({ text, undo: opts.undo })),
    confirm: (words) => { w.asked.push(words); return Promise.resolve(w.answerYes); },
  };
  doc.listeners['mm:saved'] = [(e) => w.saved.push(e.detail.keys)];
  load('panel/save.js');
  w.save = ctx.MM.save;
  w.ctx = ctx;

  /* Moves the clock, running what comes due and letting promises settle between. */
  w.advance = async (ms = 0) => {
    const end = now + ms;
    await settle();
    for (;;) {
      const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!due) break;
      timers = timers.filter((t) => t !== due);
      now = due.at;
      due.fn();
      await settle();
    }
    now = end;
  };
  w.puts = () => w.requests.filter((r) => r[0] === 'PUT').map((r) => r[2]);
  w.control = () => {
    const c = { values: [], resting: [] };
    c.set = (v) => c.values.push(clone(v));
    c.rest = (on) => c.resting.push(on);
    return c;
  };
  w.keys = async (names) => {
    w.save.keys('test', names);
    await w.save.values();
  };
  /* put(), then the clock until it has answered or gives a would-go time to be late. */
  w.run = async (values, options, ms = 2000) => {
    let result = null;
    w.save.put(values, options).then((r) => { result = r; });
    await w.advance(ms);
    return result;
  };
  w.undo = async (ms = 2000) => {
    const last = w.said[w.said.length - 1];
    last.undo();
    await w.advance(ms);
  };
  return w;
}

/* Each change that lets more be evicted: what is stored before it, and the values that make it. */
const KINDS = {
  'eviction on': [{ eviction_mode: 'off' }, { eviction_mode: 'on' }],
  'more to keep free': [{ keep_free_gb: 100 }, { keep_free_gb: 400 }],
  'a higher limit': [{ daily_limit_gb: 100 }, { daily_limit_gb: 400 }],
  'the limit off': [{ daily_limit_on: true }, { daily_limit_on: 'false' }],
  'unrecoverable too': [{ evict_only_recoverable: true }, { evict_only_recoverable: 'false' }],
  'a library ticked': [{ plex_libraries: ['1'] }, { plex_libraries: ['1', '2'] }],
  'a folder set': [{ disk_thresholds: {} }, { disk_thresholds: { 1: { path: '/media/a' } } }],
  'a folder changed': [{ disk_thresholds: { 1: { path: '/media/a' } } }, { disk_thresholds: { 1: { path: '/media/b' } } }],
};

/* Each change that asks for less and may still let a title go that stopped the line. */
const LESS = {
  'less to keep free': [{ keep_free_gb: 100 }, { keep_free_gb: 20 }],
  'only what comes back': [{ evict_only_recoverable: false }, { evict_only_recoverable: 'true' }],
  'a library unticked': [{ plex_libraries: ['1', '2'] }, { plex_libraries: ['1'] }],
  'a folder cleared': [{ disk_thresholds: { 1: { path: '/media/a' } } }, { disk_thresholds: { 1: { path: '' } } }],
};

// The value that takes a change back again.
function reverse(before, change) {
  const [key] = Object.keys(change);
  if (key === 'disk_thresholds') return { [key]: { 1: before[key][1] || { path: '' } } };
  return { [key]: before[key] };
}

const scenarios = {
  /* One change that evicts, by put, through or the Undo of either, with would-go answering *answer*. */
  async gate({ kind, way, answer, yes }) {
    const [before, change] = KINDS[kind] || LESS[kind];
    const undo = way.startsWith('undo');
    const byThrough = way.endsWith('through');
    const w = world(undo ? { ...before, ...change } : before);
    await w.keys(Object.keys(change));
    const control = w.control();
    const sent = [];
    const through = (from, to) => w.save.through({
      send: async () => sent.push(undo ? 'first' : 'sent'), back: async () => sent.push('sent'),
      revert: () => sent.push('reverted'), evicts: { from, to },
    });
    const answering = () => {
      w.wouldGo = answer;
      w.answerYes = yes;
    };
    if (undo) {
      // The first change is saved without a question; its Undo is the one asked about.
      w.wouldGo = 'none';
      if (byThrough) through({ ...before, ...change }, reverse(before, change));
      else w.save.put(reverse(before, change), { control });
      await w.advance(1000);
      if (w.asked.length || w.errors.length) return { lowering: 'asked or failed' };
      w.requests.length = 0;
      answering();
      w.said[0].undo();
    } else {
      answering();
      if (byThrough) through(before, change);
      else w.save.put(change, { control });
    }
    const count = () => w.puts().length + sent.filter((x) => x === 'sent').length;
    await w.advance(7000);
    const early = { asked: w.asked.length, sent: count() };
    await w.advance(3000);
    return {
      early,
      asked: w.asked.length,
      sent: count(),
      posted: w.requests.filter((r) => r[0] === 'POST').map((r) => r[2].values),
      stored: w.server,
      shown: control.values[control.values.length - 1],
      resting: control.resting,
      reverted: sent.includes('reverted'),
      body: w.asked[0] && w.asked[0].text,
    };
  },

  /* The real core/api.js and core/reauth.js over a server that refuses the first *refusals* saves for
     want of a password; it is given *proofs* times, and then "Confirm it's you" is cancelled. */
  async realReauth({ answers, refusals, proofs, yes }) {
    const w = world({ keep_free_gb: 100 });
    const { ctx, doc } = w;
    const out = { asked: [], puts: 0, dialogs: 0, errors: w.errors };
    ctx.fetch = (url, opts) => {
      let status = 200;
      let body = { ok: true };
      if (url === '/api/auth/touch/options') body = { method: 'password' };
      else if (url === '/api/dashboard/would-go') body = ANSWERS[answers.shift()];
      else if (url === '/api/settings' && opts.method === 'GET') body = w.server;
      else if (url === '/api/settings') {
        out.puts += 1;
        if (out.puts > refusals) Object.assign(w.server, JSON.parse(opts.body));
        else {
          status = 403;
          body = { error: 'reauth_required', reauth_required: true };
        }
      }
      return Promise.resolve({ status, ok: status < 400, url, redirected: false, statusText: '', json: () => Promise.resolve(clone(body)) });
    };
    ctx.removeEventListener = () => {};
    require('./fake_reach')(ctx);
    ['core/api.js', 'core/dom.js', 'core/reauth.js', 'panel/save.js'].forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx));
    ctx.MM.modal = { setupDetail: (_el, o) => ({ open() {}, close() { o.onClose(); } }) };
    ctx.MM.parts.confirm = (words) => { out.asked.push(words.title); return Promise.resolve(!!yes.shift()); };
    w.save = ctx.MM.save;
    await w.keys(['keep_free_gb']);
    let result = null;
    w.save.put({ keep_free_gb: 400 }).then((r) => { result = r; });
    for (let i = 0; i < 10 && !result; i++) {
      await w.advance(1000);
      const sheet = doc.querySelector('.reauth-sheet');
      if (!sheet) continue;
      out.dialogs += 1;
      sheet.querySelector('.inp').value = 'pw';
      const press = sheet.querySelector(out.dialogs > proofs ? '.btn--ghost' : '.btn--primary');
      fire(doc, press, 'click');
    }
    return { ...out, result, stored: w.server.keep_free_gb };
  },

  /* A change that can make nothing go asks nothing of anybody. */
  async lessNeverAsks() {
    const w = world({ eviction_mode: 'on', daily_limit_gb: 500, daily_limit_on: false });
    await w.keys(['eviction_mode', 'daily_limit_gb', 'daily_limit_on']);
    w.wouldGo = 'fail';
    for (const change of [{ eviction_mode: 'off' }, { daily_limit_gb: 100 }, { daily_limit_on: 'true' }]) {
      await w.run(change);
    }
    return { asked: w.asked.length, posts: w.requests.filter((r) => r[0] === 'POST').length, puts: w.puts().length };
  },

  async question({ answer }) {
    const w = world({ keep_free_gb: 100 });
    await w.keys(['keep_free_gb']);
    w.wouldGo = answer;
    await w.run({ keep_free_gb: 400 });
    return w.asked[0];
  },

  /* The page has shown *answer*, and the server says *now* as Save is pressed, *over* it where that is given,
     and *shown* over what the page showed. */
  async seen({ answer, now = 'two', over, shown }) {
    const w = world({ keep_free_gb: 100 });
    await w.keys(['keep_free_gb']);
    w.wouldGo = over ? { ...ANSWERS[now], ...over } : now;
    w.answerYes = false;
    await w.run({ keep_free_gb: 400 }, { seen: { ...ANSWERS[answer], ...shown } }, 0);
    return { asked: w.asked.length, stored: w.server.keep_free_gb };
  },

  /* A yes given late: the question, or "Confirm it's you", stood open while more came to go. */
  async lateYes({ answers, reauth, yes = [true] }) {
    const w = world({ keep_free_gb: 100 });
    await w.keys(['keep_free_gb']);
    w.wouldGo = answers;
    if (reauth) w.put = ['reauth'];
    w.ctx.MM.parts.confirm = (words) => { w.asked.push(words.title); return Promise.resolve(!!yes.shift()); };
    const control = w.control();
    const busy = [];
    const { post } = w.ctx.MM.api;
    w.ctx.MM.api.post = (...args) => { busy.push(control.resting[control.resting.length - 1]); return post(...args); };
    await w.run({ keep_free_gb: 400 }, { control });
    return { asked: w.asked, stored: w.server.keep_free_gb, shown: control.values.pop(), errors: w.errors, busy, resting: control.resting.pop() };
  },

  /* Another tab saved since the page read: what evicts is judged by what the server holds now. */
  async staleRead() {
    const w = world({ keep_free_gb: 100, eviction_mode: 'on' });
    await w.keys(['keep_free_gb']);
    w.server.keep_free_gb = 20;
    w.wouldGo = 'two';
    w.answerYes = false;
    await w.run({ keep_free_gb: 50 });
    return { asked: w.asked.length, stored: w.server.keep_free_gb };
  },

  /* Another device saved since the save that offers Undo. */
  async undoAfterAnother() {
    const w = world({ scan_day: 'mon' });
    await w.keys(['scan_day']);
    const control = w.control();
    await w.run({ scan_day: 'tue' }, { control });
    w.server.scan_day = 'fri';
    await w.undo();
    return { stored: w.server.scan_day, shown: control.values[control.values.length - 1], puts: w.puts().length, last: w.said[w.said.length - 1].text };
  },

  /* Two messages' Undos pressed one upon the other. */
  async quickUndos() {
    const w = world({ scan_day: 'mon', scan_time: '09:00' });
    await w.keys(['scan_day', 'scan_time']);
    await w.run({ scan_day: 'tue' });
    await w.run({ scan_time: '10:00' });
    w.said.slice().forEach((s) => s.undo());
    await w.advance(2000);
    return { stored: w.server, errors: w.errors };
  },

  async unreadTerms() {
    const w = world();
    await w.keys([]);
    w.answerYes = false;
    const sent = [];
    w.save.through({ send: async () => sent.push('send'), evicts: { from: {}, to: { folder: 'x' } } });
    await w.advance();
    return { asked: w.asked.length, sent };
  },

  /* A save that is refused, lost or turned down, by put. */
  async refusal({ put, get, confirms }) {
    const w = world({ scan_day: 'mon' });
    await w.keys(['scan_day']);
    w.put = put ? [put] : [];
    w.get = get || [];
    w.confirms = confirms !== false;
    const control = w.control();
    const result = await w.run({ scan_day: 'tue' }, { control, said: 'Weekly email goes on Tuesday' }, 300);
    const waiting = { shown: control.values.slice(), resting: control.resting.slice() };
    await w.advance(30000);
    return { result, waiting, shown: control.values, resting: control.resting, errors: w.errors, said: w.said.map((s) => s.text), stored: w.server.scan_day, puts: w.puts().length };
  },

  async lostThenAnswered({ put }) {
    const w = world({ scan_day: 'mon' });
    await w.keys(['scan_day']);
    w.put = [put];
    w.get = ['silent', 'error', 'silent'];
    const control = w.control();
    w.save.put({ scan_day: 'tue' }, { control, said: 'Tuesday' });
    await w.advance(300);
    const waiting = { shown: control.values.slice(), resting: control.resting.slice(), said: w.said.length, errors: w.errors.length };
    await w.advance(60000);
    return { waiting, shown: control.values, resting: control.resting, said: w.said.map((s) => s.text), errors: w.errors, values: (await w.save.values()).scan_day };
  },

  async secret({ before, put, value }) {
    const w = world(before ? { smtp_password: before } : {});
    await w.keys(['smtp_password']);
    w.put = put ? [put] : [];
    const control = w.control();
    const result = await w.run({ smtp_password: value }, { control, said: 'Password saved' });
    return { result, errors: w.errors, said: w.said.map((s) => s.text), undo: w.said.map((s) => !!s.undo), shown: control.values, puts: w.puts(), values: (await w.save.values()).smtp_password };
  },

  async keptSecrets({ keys }) {
    const w = world();
    await w.keys(keys);
    for (const key of keys) {
      await w.run({ [key]: '****' });
      await w.run({ [key]: '' });
    }
    return w.puts();
  },

  async unnamed() {
    const w = world({ scan_day: 'mon' });
    await w.keys(['scan_day']);
    const control = w.control();
    const result = await w.run({ scan_day: 'tue', scan_time: '10:00' }, { control });
    return { result, puts: w.puts(), errors: w.errors.length, logged: w.logged, shown: control.values };
  },

  async steppers() {
    const w = world({ daily_limit_gb: 500, scan_day: 'mon', scan_time: '09:00', google_cast_enabled: false });
    await w.keys(['daily_limit_gb', 'scan_day', 'scan_time', 'google_cast_enabled']);
    const out = {};
    const control = w.control();
    // Ten presses, each inside the time a number is still being pressed.
    for (let i = 1; i <= 10; i++) {
      w.save.put({ daily_limit_gb: 500 - i * 10 }, { control });
      await w.advance(700);
    }
    out.before = w.puts().length;
    await w.advance(100);
    out.stepper = w.puts();
    w.requests.length = 0;
    w.save.put({ scan_day: 'tue' });
    await w.advance(200);
    w.save.put({ scan_time: '10:00' });
    await w.advance(300);
    out.together = w.puts();
    w.requests.length = 0;
    w.save.put({ google_cast_enabled: 'true' });
    await w.advance(100);
    w.save.put({ google_cast_enabled: 'false' });
    await w.advance(1000);
    out.flicked = w.puts();
    w.requests.length = 0;
    const el = w.doc.body.appendChild(build(w.doc, ['div', {}, ['input', {}]]));
    const other = w.doc.body.appendChild(w.doc.createElement('button'));
    const field = w.control();
    field.el = el;
    w.save.put({ daily_limit_gb: 700 }, { control: field, seen: undefined });
    fire(w.doc, el.firstChild, 'focusout', { relatedTarget: other });
    await w.advance(0);
    out.left = w.puts().length;
    return out;
  },

  /* A second change made while the first is out: it waits its turn, and the first's refusal leaves its control alone. */
  async oneAfterAnother({ refuse }) {
    const w = world({ scan_day: 'mon' });
    await w.keys(['scan_day']);
    w.put = ['hold'];
    const control = w.control();
    w.save.put({ scan_day: 'tue' }, { control });
    await w.advance(300);
    w.save.put({ scan_day: 'wed' }, { control });
    await w.advance(300);
    const out = { whileOut: w.puts().length };
    w.release(refuse);
    await w.advance();
    out.puts = w.puts().map((p) => p.scan_day);
    out.shown = control.values;
    out.stored = w.server.scan_day;
    return out;
  },

  async undo() {
    const w = world({ scan_day: 'mon' });
    await w.keys(['scan_day', 'scan_time']);
    const control = w.control();
    await w.run({ scan_day: 'tue' }, { control, said: 'Tuesday' });
    await w.run({ scan_day: 'wed' }, { control, said: 'Wednesday' });
    await w.undo();
    const out = { stored: w.server.scan_day, shown: control.values[control.values.length - 1], last: w.said[w.said.length - 1] };
    // Never saved: Undo puts back what the server went by.
    await w.run({ scan_time: '10:00' });
    await w.undo();
    out.neverSaved = w.server.scan_time;
    await w.run({ scan_day: 'fri' }, { said: 'Friday' });
    const old = w.said[w.said.length - 1];
    await w.run({ scan_day: 'sat' });
    old.undo();
    await w.advance(2000);
    out.changedSince = w.server.scan_day;
    await w.run({ scan_day: 'sun' }, { undo: false });
    out.without = !!w.said[w.said.length - 1].undo;
    return out;
  },

  async undoRefused({ put }) {
    const w = world({ scan_day: 'mon' });
    await w.keys(['scan_day']);
    const control = w.control();
    await w.run({ scan_day: 'tue' }, { control });
    w.put = [put];
    w.confirms = false;
    await w.undo(30000);
    return { stored: w.server.scan_day, shown: control.values[control.values.length - 1], errors: w.errors.length };
  },

  async libraries() {
    const w = world({ plex_libraries: ['1'] });
    await w.keys(['plex_libraries']);
    w.server.plex_libraries = ['1', '9'];
    await w.run({ plex_libraries: ['1', '2'] });
    const out = { sent: w.puts()[0], stored: w.server.plex_libraries.slice() };
    await w.undo();
    out.undone = w.server.plex_libraries;
    return out;
  },

  async through({ fail, ask }) {
    const w = world();
    await w.keys([]);
    const calls = [];
    const how = {
      send: async () => { calls.push('send'); if (fail) throw new w.ctx.MM.api.APIError(fail.error, fail.message, fail.status, null, fail); },
      back: async () => calls.push('back'),
      revert: () => calls.push('revert'),
      said: 'Saved for bob',
    };
    if (ask !== undefined) how.ask = async () => ask;
    let result;
    w.save.through(how).then((r) => { result = r; });
    await w.advance();
    if (w.said.length) await w.undo();
    return { calls, result, errors: w.errors, said: w.said.map((s) => s.text) };
  },

  async reread() {
    const w = world({ scan_day: 'mon' });
    await w.keys(['scan_day']);
    w.server.scan_day = 'fri';
    // A step to another page of the panel reads nothing again; closing it does.
    w.doc.dispatchEvent({ type: 'mm:you-hidden' });
    await w.advance();
    const stepped = (await w.save.values()).scan_day;
    w.doc.documentElement.classList.remove('has-you');
    w.doc.dispatchEvent({ type: 'mm:you-hidden' });
    await w.advance();
    return { stepped, reopened: (await w.save.values()).scan_day };
  },

  /* mediaman answers again while a change of the libraries is not sent yet, then is out. */
  async answersAgain() {
    const w = world({ scan_day: 'mon', plex_libraries: ['1'] });
    await w.keys(['scan_day', 'plex_libraries']);
    w.server.scan_day = 'fri';
    w.server.plex_libraries = ['1', '9'];
    const shown = (again) => w.doc.dispatchEvent({ type: 'mm:you-shown', detail: { again } });
    shown(false);
    const stepped = (await w.save.values()).scan_day;
    w.put = ['hold'];
    w.save.put({ plex_libraries: ['1', '2'] });
    shown(true);
    let read = null;
    w.save.values().then((v) => { read = v; });
    await w.advance(1000);
    w.release();
    await w.advance(1000);
    return { stepped, day: read && read.scan_day, libraries: read && read.plex_libraries, stored: w.server.plex_libraries, puts: w.puts().length };
  },

  async defaults() {
    const w = world();
    return w.save.values();
  },
};

scenarios[process.argv[2]](JSON.parse(process.argv[3] || '{}')).then((out) => { process.stdout.write(JSON.stringify(out === undefined ? null : out)); });
