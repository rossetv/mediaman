// Runs the real player.js against a small stand-in for the page, hls.js, Safari's video element and
// the server, on a clock the scenario steps, and prints one scenario's outcome as JSON.
// Usage: node watch_player_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const settle = async () => { for (let i = 0; i < 40; i++) await Promise.resolve(); };

function makeClock() {
  let t = Date.UTC(2026, 0, 5, 12);
  let id = 0;
  const due = new Map();
  const add = (fn, ms, every, args) => { due.set(++id, { at: t + (ms || 0), fn, every, args }); return id; };
  return {
    now: () => t,
    setTimeout: (fn, ms, ...args) => add(fn, ms, null, args),
    setInterval: (fn, ms) => add(fn, ms, ms, []),
    clear: (n) => due.delete(n),
    async advance(ms) {
      await settle();
      const end = t + ms;
      for (;;) {
        const next = [...due.entries()].filter(([, d]) => d.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!next) break;
        const [n, d] = next;
        t = Math.max(t, d.at);
        if (d.every) d.at += d.every; else due.delete(n);
        d.fn(...d.args);
        await settle();
      }
      t = end;
      await settle();
    },
  };
}

class ClassList {
  constructor() { this.set = new Set(); }
  add(...c) { c.forEach((x) => this.set.add(x)); }
  remove(...c) { c.forEach((x) => this.set.delete(x)); }
  contains(c) { return this.set.has(c); }
  toggle(c, on) { if (on === undefined) on = !this.set.has(c); if (on) this.set.add(c); else this.set.delete(c); return on; }
}

// An element that has whatever a selector asks of it, so that the page's markup need not be built.
class El {
  constructor(doc, tag) {
    this.ownerDocument = doc;
    this.tagName = (tag || 'div').toUpperCase();
    this.attrs = {};
    this.listeners = {};
    this.children = [];
    this.found = {};
    this.classList = new ClassList();
    this.style = { setProperty() {}, removeProperty() {} };
    this.dataset = {};
    this.textContent = '';
    this.hidden = false;
    this.parentNode = null;
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  hasAttribute(k) { return k in this.attrs; }
  removeAttribute(k) { delete this.attrs[k]; }
  toggleAttribute(k, on) { if (on) this.attrs[k] = ''; else delete this.attrs[k]; }
  addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }
  removeEventListener(t, fn) { this.listeners[t] = (this.listeners[t] || []).filter((f) => f !== fn); }
  dispatch(t, extra) { (this.listeners[t] || []).slice().forEach((fn) => fn(Object.assign({ type: t, target: this, preventDefault() {}, stopPropagation() {} }, extra))); }
  dispatchEvent(e) { this.dispatch(e.type, e); return true; }
  appendChild(c) { this.children.push(c); c.parentNode = this; return c; }
  append(...cs) { cs.forEach((c) => { if (typeof c === 'object') this.appendChild(c); }); }
  prepend(c) { this.appendChild(c); }
  insertBefore(c) { return this.appendChild(c); }
  removeChild(c) { this.children = this.children.filter((x) => x !== c); return c; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  replaceChildren(...cs) { this.children = []; this.append(...cs); }
  querySelector(sel) {
    if (sel === 'source') return this.children.find((c) => c.tagName === 'SOURCE') || null;
    // One asked for in a given state is not there.
    if (sel.indexOf('=') !== -1 || sel.indexOf(':') !== -1) return null;
    if (!this.found[sel]) { this.found[sel] = new El(this.ownerDocument, 'div'); this.found[sel].parentNode = this; }
    return this.found[sel];
  }
  querySelectorAll(sel) { return sel === '[data-play-on]' ? [this.querySelector(sel)] : []; }
  closest() { return null; }
  contains() { return false; }
  matches() { return false; }
  focus() {}
  blur() {}
  click() { this.dispatch('click'); }
  getBoundingClientRect() { return { top: 0, bottom: 20, left: 0, right: 200, width: 200, height: 20 }; }
  getClientRects() { return [this.getBoundingClientRect()]; }
  get firstChild() { return this.children[0] || null; }
  get nextSibling() { const p = this.parentNode; return p ? p.children[p.children.indexOf(this) + 1] || null : null; }
  get lastChild() { return this.children[this.children.length - 1] || null; }
  get offsetWidth() { return 200; }
  get clientWidth() { return 200; }
}

// Safari's video element, with AirPlay.
class Video extends El {
  constructor(doc) {
    super(doc, 'video');
    this.currentTime = 0;
    this.duration = 3000;
    this.paused = true;
    this.ended = false;
    this.readyState = 0;
    this.volume = 1;
    this.muted = false;
    this.currentSrc = '';
    this.buffered = { length: 0, start() { return 0; }, end() { return 0; } };
    this.textTracks = [];
    this.webkitCurrentPlaybackTargetIsWireless = false;
  }
  play() { this.paused = false; return Promise.resolve(); }
  pause() { this.paused = true; }
  load() {}
  addTextTrack(kind, label) {
    const track = { kind, label, mode: 'disabled', cues: [], addCue(c) { this.cues.push(c); }, removeCue(c) { this.cues = this.cues.filter((x) => x !== c); } };
    this.textTracks.push(track);
    return track;
  }
}

function load(opts) {
  const clock = makeClock();
  const doc = {
    body: null, documentElement: null, activeElement: null, hidden: false, visibilityState: 'visible',
    fullscreenElement: null, listeners: {},
    createElement: (tag) => new El(doc, tag),
    createTextNode: (text) => ({ textContent: text }),
    createDocumentFragment: () => new El(doc, 'fragment'),
    getElementById: (id) => (id === 'player' ? root : null),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); },
    removeEventListener() {},
  };
  doc.body = new El(doc, 'body');
  doc.documentElement = new El(doc, 'html');
  const root = new El(doc, 'div');
  root.attrs['data-item'] = JSON.stringify({ rating_key: '101', title: 'Film', duration_s: 3000 });
  root.attrs['data-qualities'] = '[]';
  const video = new Video(doc);
  root.found['video.player-video'] = video;
  root.appendChild(video);

  // The server: each answer the scenario gives, by address, in turn; none yet hangs.
  const asked = [];
  const answers = {};
  const fetched = [];
  const fetchedAt = [];
  const fetchAnswers = [];
  const api = (method) => (url, body) => {
    asked.push({ method, url, body: body === undefined ? null : JSON.parse(JSON.stringify(body)) });
    const queue = answers[url.split('?')[0]] || answers[url.replace(/\/[^/]*\/stop$/, '/*/stop')];
    if (!queue || !queue.length) return new Promise(() => {});
    const next = queue.shift();
    return typeof next === 'function' ? next() : Promise.resolve(next);
  };

  const hlses = [];
  function Hls(config) { this.config = config; this.handlers = {}; this.destroyed = false; hlses.push(this); }
  Hls.isSupported = () => true;
  Hls.Events = { MEDIA_ATTACHING: 'mediaAttaching', ERROR: 'error', MANIFEST_PARSED: 'manifestParsed', FRAG_LOADED: 'fragLoaded', LEVEL_LOADED: 'levelLoaded', MEDIA_ATTACHED: 'mediaAttached', BUFFER_APPENDED: 'bufferAppended', FRAG_BUFFERED: 'fragBuffered' };
  Hls.ErrorTypes = { MEDIA_ERROR: 'mediaError', NETWORK_ERROR: 'networkError' };
  Hls.ErrorDetails = {};
  Hls.prototype.on = function (name, fn) { (this.handlers[name] = this.handlers[name] || []).push(fn); };
  Hls.prototype.off = function () {};
  Hls.prototype.loadSource = function (url) { this.url = url; };
  Hls.prototype.attachMedia = function (media) { this.media = media; (this.handlers.mediaAttaching || []).forEach((fn) => fn()); };
  Hls.prototype.detachMedia = function () {};
  Hls.prototype.destroy = function () { this.destroyed = true; };
  Hls.prototype.startLoad = function () {};
  Hls.prototype.stopLoad = function () {};
  Hls.prototype.recoverMediaError = function () {};
  Hls.prototype.swapAudioCodec = function () {};

  const store = {};
  const storage = { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }, removeItem: (k) => { delete store[k]; } };
  let host = null;
  const playOn = opts.playOn ? {
    ready(fn) { fn(true); }, open(b, h) { host = h; }, changed() {}, watched() {}, isOpen() { return false; },
    again() { return null; }, mayBeOnTv() { return false; }, onTv() { return Promise.resolve(null); }, cancel() {},
  } : undefined;

  const ctx = {
    document: doc, console, JSON, Array, Object, String, Number, Math, Promise, Infinity, NaN, isNaN, isFinite,
    parseFloat, parseInt, Error, TypeError, RegExp, Uint8Array, Set, Map, encodeURIComponent, decodeURIComponent,
    Date: class extends Date { constructor(...a) { if (a.length) super(...a); else super(clock.now()); } static now() { return clock.now(); } },
    setTimeout: clock.setTimeout, clearTimeout: clock.clear, setInterval: clock.setInterval, clearInterval: clock.clear,
    requestAnimationFrame: (fn) => clock.setTimeout(fn, 16), cancelAnimationFrame: clock.clear,
    performance: { now: () => clock.now() },
    matchMedia: () => ({ matches: false, addEventListener() {}, addListener() {} }),
    localStorage: storage, sessionStorage: storage,
    location: { href: 'https://mm.test/watch/play/101', origin: 'https://mm.test', pathname: '/watch/play/101', search: '', hash: '', assign() {}, replace() {} },
    history: { state: null, length: 1, replaceState() {}, pushState() {}, back() {} },
    navigator: { userAgent: 'Safari', mediaSession: null },
    crypto: { getRandomValues: (a) => a.fill(7) },
    listeners: {},
    addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); },
    removeEventListener() {},
    innerWidth: 1280, innerHeight: 800,
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    AbortController: class { constructor() { this.signal = { aborted: false }; } abort() { this.signal.aborted = true; } },
    WebKitPlaybackTargetAvailabilityEvent: function () {},
    VTTCue: function (start, end, text) { this.startTime = start; this.endTime = end; this.text = text; },
    fetch: (url) => {
      fetched.push(url);
      fetchedAt.push(clock.now());
      // The answers are the stream's; what else is fetched hangs.
      const next = url.indexOf('/api/watch/stream/') === 0 ? fetchAnswers.shift() : null;
      if (!next || next === 'hang') return new Promise(() => {});
      if (next === 'down') return Promise.reject(new TypeError('Failed to fetch'));
      return Promise.resolve({ status: next.status, ok: next.status < 400, text: () => Promise.resolve(next.body), json: () => Promise.resolve(JSON.parse(next.body)) });
    },
    Hls,
    MM: {
      api: { post: api('POST'), get: api('GET'), put: api('PUT'), delete: api('DELETE'), messageOf: () => '' },
      dom: { setIcon() {}, icon: () => new El(doc, 'svg') },
      // The page's own (watch/tracks.js): no chooser here, and nothing laid out to fade.
      tracks: { create: () => null, fadeEnds() {}, seekMarks() {} },
      playOn,
    },
    UIFeedback: { toast() {}, announce() {} },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  // The health check hangs.
  require('./fake_reach')(ctx, () => null);
  return { ctx, clock, video, root, asked, answers, fetched, fetchedAt, fetchAnswers, hlses, host: () => host,
    // In the order the page runs them: the player takes its words from another-copy.js.
    run() { ['watch/another-copy.js', 'player.js'].forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx)); } };
}

function started(data) {
  return Object.assign({ stream_id: 's1', playlist: '/api/watch/stream/s1/index.m3u8', airplay: '/api/cast/tk1/index.m3u8', quality: 'best', qualities: [] }, data);
}

const starts = (page) => page.asked.filter((a) => a.url === '/api/watch/stream');

const scenarios = {
  // An AirPlay TV is refused while mediaman restarts: the server is asked until it answers.
  async airplayRefused() {
    const page = load({});
    page.answers['/api/watch/stream'] = [started(), started({ stream_id: 's2', playlist: '/api/watch/stream/s2/index.m3u8' })];
    page.run();
    await page.clock.advance(10);
    page.video.currentSrc = 'https://mm.test/api/cast/tk1/index.m3u8';
    page.fetchAnswers.push('down', { status: 502, body: '<html>Bad gateway</html>' }, { status: 503, body: '{"ok":false,"error":"unavailable"}' },
      { status: 410, body: '{"ok":false,"error":"gone"}' });
    page.video.dispatch('error');
    await page.clock.advance(60000);
    return { asked: page.fetched.filter((u) => u === '/api/watch/stream/s1/index.m3u8').length, starts: starts(page).length };
  },

  // Any page of a proxy's in place of the server's answer is asked past, and so is an ask that
  // hangs.
  async airplayRefusedByProxies() {
    const page = load({});
    page.answers['/api/watch/stream'] = [started(), started({ stream_id: 's2', playlist: '/api/watch/stream/s2/index.m3u8' })];
    page.run();
    await page.clock.advance(10);
    page.video.currentSrc = 'https://mm.test/api/cast/tk1/index.m3u8';
    page.fetchAnswers.push({ status: 504, body: '<html>Gateway timeout</html>' }, { status: 520, body: 'error code: 520' }, 'hang',
      { status: 530, body: '' }, { status: 410, body: '{"ok":false,"error":"gone"}' });
    page.video.dispatch('error');
    await page.clock.advance(90000);
    return { asked: page.fetched.filter((u) => u === '/api/watch/stream/s1/index.m3u8').length, starts: starts(page).length };
  },

  // Where the server never answers, it is asked no longer than two minutes.
  async airplayNeverAnswered() {
    const page = load({});
    page.answers['/api/watch/stream'] = [started()];
    page.run();
    await page.clock.advance(10);
    page.video.currentSrc = 'https://mm.test/api/cast/tk1/index.m3u8';
    for (let i = 0; i < 200; i++) page.fetchAnswers.push('down');
    const from = page.clock.now();
    page.video.dispatch('error');
    await page.clock.advance(600000);
    const at = page.fetchedAt.filter((t, i) => page.fetched[i] === '/api/watch/stream/s1/index.m3u8').map((t) => t - from);
    return { asks: at.length, last: at[at.length - 1] };
  },

  // A Cast is asked for at once, while the stream here is still being stopped.
  async castWhileStopping() {
    const page = load({ playOn: true });
    page.answers['/api/watch/stream'] = [started()];
    page.answers['/api/cast/stream'] = [{ stream_id: 'c1', url: '/api/cast/tk9/index.m3u8', duration_s: 3000 }];
    page.run();
    await page.clock.advance(10);
    page.root.querySelector('[data-play-on]').click();
    const way = { id: 'cast', label: 'Living room', start: (o) => o.open() };
    page.host().startWay(way, () => {}).catch(() => {});
    await page.clock.advance(100);
    const before = page.asked.some((a) => a.url === '/api/cast/stream');
    await page.clock.advance(6000);
    return { castAskedBeforeStopEnded: before, castAsked: page.asked.filter((a) => a.url === '/api/cast/stream').length };
  },

  // A subtitle the page draws is burned in once an AirPlay TV is chosen.
  async airplaySubtitle() {
    const page = load({});
    page.answers['/api/watch/stream'] = [
      started({ subtitle: '31', subtitle_vtt: '/api/watch/stream/s1/subtitles/31.vtt', subtitle_tracks: [{ id: '31', label: 'English' }] }),
      started({ stream_id: 's2', playlist: '/api/watch/stream/s2/index.m3u8', airplay: '/api/cast/tk2/index.m3u8', subtitle: '31', subtitle_burned: true }),
    ];
    page.run();
    await page.clock.advance(10);
    page.video.webkitCurrentPlaybackTargetIsWireless = true;
    page.video.dispatch('webkitcurrentplaybacktargetiswirelesschanged');
    await page.clock.advance(100);
    return starts(page).map((a) => ({ text_subtitles: !!a.body.text_subtitles }));
  },

  // An AirPlay TV chosen while the stream here is still starting gets the subtitle burned in.
  async airplayChosenWhileStarting() {
    const page = load({});
    let answer;
    page.answers['/api/watch/stream'] = [
      () => new Promise((resolve) => { answer = resolve; }),
      started({ stream_id: 's2', playlist: '/api/watch/stream/s2/index.m3u8', airplay: '/api/cast/tk2/index.m3u8', subtitle: '31', subtitle_burned: true }),
    ];
    page.run();
    await page.clock.advance(10);
    page.video.webkitCurrentPlaybackTargetIsWireless = true;
    page.video.dispatch('webkitcurrentplaybacktargetiswirelesschanged');
    answer(started({ subtitle: '31', subtitle_vtt: '/api/watch/stream/s1/subtitles/31.vtt', subtitle_tracks: [{ id: '31', label: 'English' }] }));
    await page.clock.advance(100);
    return starts(page).map((a) => ({ text_subtitles: !!a.body.text_subtitles }));
  },
};

(async () => {
  const out = await scenarios[process.argv[2]]();
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
