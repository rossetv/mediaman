'use strict';
/* Runs core/reach.js and core/api.js over a clock stepped by hand and a server that is up, away or
   silent, and prints every scenario's outcome as JSON. */
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const reach = require('./fake_reach');

const JS = path.join(__dirname, '../../../../src/mediaman/web/static/js/core/');
const API = fs.readFileSync(JS + 'api.js', 'utf8');
const LATER = fs.readFileSync(JS + 'later.js', 'utf8');
const settle = async () => { for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r)); };

/* *server.how*: 'up', 'away' (a proxy says 502), 'cut' (the request fails), 'silent' (it hangs), or
   an answer, {status, body}. *server.only*: the one address it is so for; the others are up.
   *server.takes*: the ms an address takes to answer when up; *p.kept*: the writes sent to outlive
   the page. */
function page() {
  const p = { at: 1000000, sent: [], lights: 0, said: [], kept: [], server: { how: 'up', only: null, takes: {} } };
  let timers = [];
  let ids = 0;
  const heard = {};
  const listen = (type, fn) => (heard[type] = heard[type] || []).push(fn);
  const how = (url) => (p.server.only && p.server.only !== url ? 'up' : p.server.how);
  const answer = (status, body) => ({ status, ok: status < 400, redirected: false, statusText: '',
    json: () => (body === undefined ? Promise.reject(new SyntaxError('html')) : Promise.resolve(body)) });
  const window = {
    location: { href: 'http://x/', pathname: '/', search: '', hash: '' },
    navigator: { onLine: true },
    document: { hidden: false, addEventListener: listen },
    addEventListener: listen, removeEventListener() {},
    Date: { now: () => p.at },
    setTimeout: (fn, ms) => { timers.push({ id: ++ids, fn, due: p.at + ms }); return ids; },
    clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
    fetch: (url, o) => {
      p.sent.push([o.method, url, p.at]);
      if (o.keepalive) p.kept.push(url);
      const is = how(url);
      if (is === 'up' && p.server.takes[url]) {
        return new Promise((ok, no) => {
          window.setTimeout(() => ok(answer(200, {})), p.server.takes[url]);
          if (o.signal) o.signal.addEventListener('abort', () => no(Object.assign(new Error('aborted'), { name: 'AbortError' })));
        });
      }
      if (is === 'up') return Promise.resolve(answer(200, { n: p.sent.length }));
      if (is === 'away') return Promise.resolve(answer(502));
      if (is === 'cut') return Promise.reject(new TypeError('Failed to fetch'));
      if (is === 'silent') return new Promise((_ok, no) => o.signal && o.signal.addEventListener('abort', () => no(Object.assign(new Error('aborted'), { name: 'AbortError' }))));
      return Promise.resolve(answer(is.status, is.body));
    },
  };
  reach(window, () => { p.lights += 1; const is = how('/healthz'); return is === 'silent' ? null : is === 'up' || !!is.status; });
  vm.runInNewContext(API, window);
  p.window = window;
  p.reach = window.MM.reach;
  p.api = window.MM.api;
  p.reach.watch(() => p.said.push(p.reach.lost() ? p.reach.words().title : ''));
  p.pass = async (ms) => {
    const until = p.at + ms;
    await settle();
    for (;;) {
      const next = timers.filter((t) => t.due <= until).sort((a, b) => a.due - b.due || a.id - b.id)[0];
      if (!next) break;
      p.at = Math.max(p.at, next.due);
      window.clearTimeout(next.id);
      next.fn();
      await settle();
    }
    p.at = until;
  };
  // The machine sleeps: what was due meanwhile runs late, as it wakes.
  p.sleep = async (ms) => { p.at += ms; await p.pass(0); };
  p.hear = (type) => (heard[type] || []).forEach((fn) => fn({}));
  p.end = (promise) => {
    const e = { is: 'waits' };
    promise.then((data) => Object.assign(e, { is: 'came', n: data.n, at: p.at }), (err) => Object.assign(e, { is: 'failed', error: err.error || err.name, message: err.message, status: err.status }));
    return e;
  };
  return p;
}

/* core/later.js on *p*, with a toast that goes when *go()* is called. */
function withLater(p) {
  const w = p.window;
  let leave = null;
  const toast = { classList: { contains: () => true } };
  w.UIFeedback = { toast: () => toast, dismiss: () => leave(), success() {} };
  w.MutationObserver = class { constructor(fn) { leave = fn; } observe() {} disconnect() {} };
  w.document.visibilityState = 'visible';
  w.AbortController = AbortController;
  vm.runInNewContext(LATER, Object.assign(w, { MM: w.MM, AbortController }));
  return { go: () => leave(), change: () => p.end(w.MM.later('Gone.', { method: 'DELETE', url: '/w' })) };
}

/* A page in a silence, with a change whose toast has gone. */
async function heldChange() {
  const p = page();
  const later = withLater(p);
  p.server.how = 'away';
  p.end(p.api.get('/a', { hold: true }));
  await p.pass(5000);
  later.change();
  later.go();
  await p.pass(5000);
  const writes = () => p.sent.filter((s) => s[0] === 'DELETE').length;
  return { p, later, writes };
}

/* A page in a silence, what it posts, and *up()*: mediaman back, until its reads are answered. */
async function silence() {
  const p = page();
  p.server.how = 'away';
  const read = p.end(p.api.get('/a', { hold: true }));
  await p.pass(5000);
  const posts = () => p.sent.filter((s) => s[0] === 'POST').map((s) => s[1]);
  const up = async () => {
    p.server.how = 'up';
    for (let i = 0; i < 80 && read.is === 'waits'; i++) await p.pass(500);
    await p.pass(10);
  };
  return { p, posts, up };
}

const scenarios = {
  // A held write that is slow keeps no other address back.
  async heldWritesGoAtOnce() {
    const { p, posts, up } = await silence();
    p.server.takes['/one'] = 1e9;
    p.end(p.api.post('/one', {}));
    p.end(p.api.post('/two', {}));
    await up();
    const back = posts();
    await p.pass(3000);
    p.end(p.api.post('/three', {}));
    await p.pass(10);
    return { back, after: posts() };
  },
  async heldWritesToOneAddress() {
    const { p, posts, up } = await silence();
    p.server.takes['/w'] = 1e9;
    const ends = [p.end(p.api.post('/w', {})), p.end(p.api.post('/w', {}))];
    await up();
    await p.pass(20000);
    const early = posts().length;
    await p.pass(6000);
    return { early, then: posts().length, ends: ends.map((e) => e.is) };
  },
  async heldWritesGivenUp() {
    const { p, posts } = await silence();
    const stop = new AbortController();
    const first = p.end(p.api.post('/w', {}));
    const stopped = p.end(p.api.post('/w', {}, { signal: stop.signal }));
    const third = p.end(p.api.post('/w', {}));
    stop.abort();
    await settle();
    const aborted = stopped.error;
    for (let i = 0; i < 200 && !p.reach.lost(); i++) await p.pass(500);
    await p.pass(1);
    return { aborted, lost: [first.is, third.is], sent: posts().length };
  },
  // The machine sleeps on a held press: what it was pressed for is long past.
  async heldOverANight() {
    const { p, up } = await silence();
    const later = withLater(p);
    const write = p.end(p.api.post('/w', {}));
    later.change();
    later.go();
    await p.pass(1000);
    await p.sleep(10 * 3600000);
    p.hear('pagehide');
    await p.pass(10);
    const gone = p.sent.filter((s) => s[0] !== 'GET').length;
    await up();
    return { gone, sent: p.sent.filter((s) => s[0] !== 'GET').length, said: write.message };
  },
  // Still away: one held for the return, and one held again because the one before it got nothing.
  async heldWritesAsThePageGoesInASilence() {
    const out = {};
    for (const name of ['one', 'behind']) {
      const { p, posts, up } = await silence();
      p.end(p.api.post('/w', {}));
      if (name === 'behind') {
        p.server.takes['/w'] = 1e9;
        p.end(p.api.post('/w', {}));
        await up();
        p.server.how = 'away';
        p.end(p.api.get('/b', { hold: true }));
        await p.pass(26000);
      }
      const before = posts().length;
      p.hear('pagehide');
      await p.pass(10);
      const gone = posts().length - before;
      p.server.how = 'up';
      await p.pass(60000);
      out[name] = [before, gone, p.kept.length, posts().length - before];
    }
    return out;
  },
  // A hidden tab counts no silence, so mediaman is never called lost there.
  async heldWriteInAHiddenTab() {
    const { p, posts, up } = await silence();
    const write = p.end(p.api.post('/w', {}));
    p.window.document.hidden = true;
    p.hear('visibilitychange');
    await p.pass(121000);
    const then = { is: write.is, said: write.message };
    p.window.document.hidden = false;
    p.hear('visibilitychange');
    await up();
    return { then, sent: posts().length };
  },
  async queuedWritesAsThePageGoes() {
    const { p, posts, up } = await silence();
    p.server.takes['/w'] = 1e9;
    for (let i = 0; i < 3; i++) p.end(p.api.post('/w', {}));
    await up();
    const before = posts().length;
    p.hear('pagehide');
    await p.pass(10);
    const gone = posts().length;
    await p.pass(200000);
    return { before, gone, kept: p.kept.length, after: posts().length };
  },
  async late() {
    const out = {};
    for (const url of ['/a', '/api/plex/libraries?counts=1', '/api/setup/libraries', '/api/watch/languages/7/audio?language=fr']) {
      const p = page();
      p.server.how = 'silent';
      p.server.only = url;
      const read = p.end(p.api.get(url));
      await p.pass(40000);
      const early = p.sent.length;
      await p.pass(300000);
      out[url] = [early, p.sent.length, read.is];
    }
    return out;
  },
  async heldChangeAsThePageGoes() {
    const { p, writes } = await heldChange();
    const before = writes();
    p.hear('pagehide');
    await p.pass(100);
    const gone = writes();
    p.server.how = 'up';
    await p.pass(60000);
    return { before, gone, kept: p.kept, after: writes() };
  },
  async heldChangeAsTheTabHides() {
    const { p, later, writes } = await heldChange();
    p.window.document.visibilityState = 'hidden';
    p.hear('visibilitychange');
    p.window.MM.later.flush();
    const hidden = writes();
    p.server.how = 'up';
    await p.pass(60000);
    p.hear('pagehide');
    await p.pass(100);
    return { hidden, after: writes() };
  },
  // Gaps every few seconds, and reads that take longer than the time between them.
  async gapsOverASlowRead() {
    const out = {};
    for (const [name, lead] of [['young', 1000], ['old', 8000]]) {
      const p = page();
      p.server.takes['/slow'] = 15000;
      const read = p.end(p.api.get('/slow'));
      await p.pass(lead);
      for (let i = 0; i < 12; i++) {
        p.server.how = 'away';
        p.server.only = '/b?' + i;
        p.end(p.api.get('/b?' + i));
        await p.pass(10);
        p.server.only = null;
        p.server.how = 'up';
        await p.pass(4000);
      }
      out[name] = [p.sent.filter((s) => s[1] === '/slow').length, read.is];
    }
    return out;
  },
  async restart() {
    const p = page();
    p.server.how = 'away';
    const read = p.end(p.api.get('/a'));
    await p.pass(45000);
    const during = { read: read.is, asked: p.sent.length };
    p.server.how = 'up';
    const back = p.at;
    await p.pass(5000);
    return { during, read: read.is, soon: read.at - back <= 4500, asked: p.sent.length, said: p.said };
  },
  // Away for a minute, and then a proxy holds on to what it is asked.
  async slowRestart() {
    const p = page();
    p.server.how = 'away';
    p.end(p.api.get('/a'));
    await p.pass(60000);
    p.server.how = 'silent';
    await p.pass(20000);
    p.server.how = 'up';
    await p.pass(10000);
    return p.said;
  },
  async lost() {
    const p = page();
    p.server.how = 'cut';
    const read = p.end(p.api.get('/a'));
    const poll = p.end(p.api.get('/b', { hold: true }));
    await p.pass(80000);
    const before = { said: p.said.length, read: read.is };
    await p.pass(20000);
    const lost = { said: p.said[0], read, poll: poll.is };
    const lights = p.lights;
    await p.pass(200000);
    const early = p.lights - lights;
    await p.pass(100000);
    const slower = p.lights - lights - early;
    p.server.how = 'up';
    await p.pass(15000);
    return { before, lost, early, slower, poll: poll.is, after: p.reach.lost(), last: p.said.pop() };
  },
  // Eighty seconds of silence, then a night asleep: the first failure of the morning says nothing.
  async night() {
    const p = page();
    p.server.how = 'away';
    p.end(p.api.get('/a', { hold: true }));
    await p.pass(80000);
    await p.sleep(8 * 3600000);
    await p.pass(5000);
    const woken = p.said.length;
    await p.pass(100000);
    return { woken, later: p.reach.lost() };
  },
  async shownAgain() {
    const p = page();
    p.server.how = 'away';
    p.end(p.api.get('/a', { hold: true }));
    await p.pass(80000);
    p.window.document.hidden = true;
    p.hear('visibilitychange');
    const lights = p.lights;
    await p.pass(15000);
    const hidden = p.lights - lights;
    p.window.document.hidden = false;
    p.hear('visibilitychange');
    await p.pass(20000);
    return { hidden, said: p.said };
  },
  async hung() {
    const p = page();
    p.server.how = 'silent';
    p.server.only = '/a';
    const read = p.end(p.api.get('/a'));
    await p.pass(24000);
    const held = p.sent.length;
    p.server.how = 'up';
    await p.pass(3000);
    return { held, asked: p.sent.length, read: read.is };
  },
  // One read hangs on, and another finds mediaman away and back: the first is not waited out.
  async hungOverARestart() {
    const p = page();
    p.server.how = 'silent';
    const old = p.end(p.api.get('/a'));
    const write = p.end(p.api.post('/w', {}));
    await p.pass(5000);
    p.server.how = 'away';
    p.end(p.api.get('/b'));
    await p.pass(5000);
    p.server.how = 'up';
    await p.pass(4000);
    return { old: old.is, write: write.is, sent: p.sent.map((s) => s[1]).sort() };
  },
  // The others are answered, so it is not mediaman that is away: the page is not left waiting for good.
  async neverAnswered() {
    const p = page();
    p.server.how = 'silent';
    p.server.only = '/a';
    const read = p.end(p.api.get('/a', { hold: true }));
    await p.pass(200000);
    return { read: read.is, said: p.said };
  },
  async writeCut() {
    const out = {};
    for (const how of ['cut', 'away']) {
      const p = page();
      p.server.how = how;
      const write = p.end(p.api.post('/w', {}));
      await p.pass(10000);
      p.server.how = 'up';
      await p.pass(60000);
      out[how] = { write, doubt: write.message === p.reach.DOUBT, sent: p.sent.length };
    }
    return out;
  },
  async writeInTheGap() {
    const p = page();
    p.server.how = 'away';
    p.end(p.api.get('/a', { hold: true }));
    await p.pass(5000);
    const write = p.end(p.api.post('/w', {}));
    const moment = p.end(p.api.post('/api/watch/progress', {}));
    await p.pass(20000);
    const writes = () => p.sent.filter((s) => s[0] === 'POST').map((s) => s[1]);
    const during = { write: write.is, moment: moment.error, sent: writes() };
    p.server.how = 'up';
    await p.pass(10000);
    return { during, write: write.is, sent: writes() };
  },
  async writeWhileLost() {
    const p = page();
    p.server.how = 'away';
    p.end(p.api.get('/a', { hold: true }));
    await p.pass(100000);
    const write = p.end(p.api.post('/w', {}));
    await p.pass(1000);
    return { write, sent: p.sent.filter((s) => s[0] === 'POST').length };
  },
  async ownAnswers() {
    const out = {};
    for (const [status, body] of [[401, {}], [503, { error: 'busy' }], [500, undefined], [404, { error: 'gone' }]]) {
      const p = page();
      p.server.how = { status, body };
      const read = p.end(p.api.get('/a', { stay: true }));
      await p.pass(1000);
      out[status] = [read.is, read.status, p.sent.length, p.reach.gap()];
    }
    return out;
  },
  async offline() {
    const p = page();
    p.window.navigator.onLine = false;
    await p.pass(10000);
    const unasked = p.said.length;
    p.server.how = 'cut';
    const poll = p.end(p.api.get('/a', { hold: true }));
    await p.pass(2000);
    const blip = p.said.length;
    await p.pass(8000);
    const said = p.said[p.said.length - 1];
    p.window.navigator.onLine = true;
    p.server.how = 'up';
    p.hear('online');
    await p.pass(1000);
    return { unasked, blip, said, poll: poll.is, last: p.said.pop() };
  },
  async givenUp() {
    const p = page();
    p.server.how = 'away';
    const stop = new AbortController();
    const read = p.end(p.api.get('/a', { signal: stop.signal }));
    await p.pass(5000);
    stop.abort();
    await settle();
    p.server.how = 'up';
    await p.pass(5000);
    return { read: read.error, asked: p.sent.length };
  },
  // A page that asks every few seconds has not as many reads to send once mediaman is back.
  async polls() {
    const p = page();
    p.server.how = 'away';
    for (let i = 0; i < 10; i++) { p.end(p.api.get('/a')); await p.pass(4000); }
    const before = p.sent.length;
    p.server.how = 'up';
    await p.pass(5000);
    return p.sent.length - before;
  },
};

(async () => {
  const out = {};
  for (const [name, run] of Object.entries(scenarios)) out[name] = await run();
  process.stdout.write(JSON.stringify(out));
})().catch((err) => { process.stderr.write(String(err && err.stack || err)); process.exit(1); });
