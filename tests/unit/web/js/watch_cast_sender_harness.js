// Runs watch/cast-sender.js against a stand-in for Google's Cast script, a TV and a server whose
// answers the scenario gives, on a clock it steps, and prints one scenario's outcome as JSON.
// Usage: node watch_cast_sender_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const T0 = Date.UTC(2026, 0, 5, 12, 0, 0);
const RECORD = 'mediaman.watch.cast';
const settle = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };

// A clock that only the scenario moves.
function makeClock() {
  let t = T0;
  let id = 0;
  const due = new Map();
  const add = (fn, ms, every) => { due.set(++id, { at: t + (ms || 0), fn, every }); return id; };
  return {
    now: () => t,
    setTimeout: (fn, ms) => add(fn, ms, null),
    setInterval: (fn, ms) => add(fn, ms, ms),
    clear: (n) => due.delete(n),
    waiting: () => due.size,
    async advance(ms) {
      await settle();
      const end = t + ms;
      for (;;) {
        const next = [...due.entries()].filter(([, d]) => d.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!next) break;
        const [n, d] = next;
        t = Math.max(t, d.at);
        if (d.every) d.at += d.every; else due.delete(n);
        d.fn();
        await settle();
      }
      t = end;
      await settle();
    },
  };
}

// A TV with the default receiver, and what of it outlives a page.
function makeTv(clock) {
  return { clock, name: 'Living room', loads: [], media: [], level: 0.4, muted: false, fixed: false, sessionId: 'sess-1', ended: [], refuses: false, hangs: false, answers: true, calls: [] };
}

class Media {
  constructor(tv, request) {
    this.tv = tv;
    this.media = request.media;
    this.currentTime = request.currentTime;
    this.playerState = 'BUFFERING';
    this.idleReason = null;
    this.listeners = [];
    this.at = tv.clock.now();
  }
  addUpdateListener(fn) { this.listeners.push(fn); }
  removeUpdateListener(fn) { this.listeners = this.listeners.filter((f) => f !== fn); }
  getEstimatedTime() {
    const ran = this.playerState === 'PLAYING' ? (this.tv.clock.now() - this.at) / 1000 : 0;
    return Math.min(this.currentTime + ran, this.media.duration || Infinity);
  }
  // The TV says what it does; `alive` as the SDK gives it.
  say(state, extra, alive = true) {
    this.currentTime = this.getEstimatedTime();
    this.at = this.tv.clock.now();
    this.playerState = state;
    Object.assign(this, extra);
    this.listeners.slice().forEach((fn) => fn(alive));
  }
  _do(name, then, ok, fail) {
    this.tv.calls.push(name);
    if (this.tv.hangs) return;
    Promise.resolve().then(() => { if (this.tv.refuses) fail({ code: 'timeout' }); else { then(); ok(); } });
  }
  play(_, ok, fail) { this._do('play', () => this.say('PLAYING'), ok, fail); }
  stop(_, ok, fail) { this._do('stop', () => this.say('IDLE', { idleReason: 'CANCELLED' }), ok, fail); }
  pause(_, ok, fail) { this._do('pause', () => this.say('PAUSED'), ok, fail); }
  editTracksInfo(request, ok, fail) { this._do('tracks ' + request.activeTrackIds.join(','), () => {}, ok, fail); }
  seek(request, ok, fail) {
    this._do('seek ' + request.currentTime, () => { this.currentTime = request.currentTime; this.at = this.tv.clock.now(); this.say(this.playerState); }, ok, fail);
  }
}

class Emitter {
  constructor() { this.on = {}; }
  addEventListener(type, fn) { (this.on[type] = this.on[type] || []).push(fn); }
  removeEventListener(type, fn) { this.on[type] = (this.on[type] || []).filter((f) => f !== fn); }
  emit(type, e) { (this.on[type] || []).slice().forEach((fn) => fn(Object.assign({ type }, e))); }
}

// One page of the browser, with the script on it.
async function open(world, { player = false, playOn = true, sdk = 'good', chrome = true, secure = true, devices = true, joins = true, account = 'aa11',
  // The panel over Watch: on the page or not, opened as the page's scripts run, and those not yet all run.
  panel = false, opens = false, running = false,
  // Whether "Confirm it's you" stands, or is on its way (core/reauth.js).
  asking = false } = {}) {
  const { clock, tv, storage } = world;
  const mine = new Set();
  const own = (n) => { mine.add(n); return n; };
  const page = { registered: [], changes: 0, scripts: [], nodes: [], policies: [], fetched: [], posts: [], beacons: [], asked: [], listeners: {}, replies: {}, hidden: false, reloads: 0, sdk };

  class Session extends Emitter {
    constructor() { super(); this.status = 'connected'; }
    getSessionId() { return tv.sessionId; }
    getSessionObj() { return { status: this.status, media: tv.media }; }
    getMediaSession() { return tv.media.filter((m) => !m.idleReason)[0] || null; }
    getCastDevice() { return { friendlyName: tv.name, volume: { controlType: tv.fixed ? 'fixed' : 'attenuation' } }; }
    getVolume() { return tv.level; }
    isMute() { return tv.muted; }
    setVolume(v) { tv.calls.push('volume ' + v); tv.level = v; return Promise.resolve(); }
    setMute(m) { tv.calls.push('mute ' + m); tv.muted = m; return Promise.resolve(); }
    endSession(stop) { tv.ended.push(stop); context.over('stopped'); }
    loadMedia(request) {
      tv.loads.push({ url: request.media.contentId, type: request.media.contentType, at: request.currentTime, autoplay: request.autoplay, title: request.media.metadata.title, line: request.media.metadata.subtitle, keys: Object.keys(request).sort(), info: Object.keys(request.media).sort(), images: (request.media.metadata.images || []).map((i) => i.url), metadata: Object.assign({ kind: request.media.metadata.constructor.name }, request.media.metadata, { images: undefined }), tracks: request.media.tracks, active: request.activeTrackIds });
      if (tv.answers === 'late') return new Promise((resolve) => { tv.answer = resolve; });
      if (tv.answers === 'never') return new Promise(() => {});
      if (!tv.answers) return Promise.reject('load_media_failed');
      const m = new Media(tv, request);
      // The receiver lists the tracks a master playlist's groups hold as its own.
      if (tv.listed && /master\.m3u8$/.test(request.media.contentId)) m.media = Object.assign({}, m.media, { tracks: tv.listed });
      if (tv.forgetful) m.media = Object.assign({}, m.media, { customData: undefined });
      tv.media.forEach((old) => old.say('IDLE', { idleReason: 'INTERRUPTED' }));
      tv.media = [m];
      this.emit('mediasession', { mediaSession: m });
      return Promise.resolve();
    }
  }

  class Context extends Emitter {
    constructor() { super(); this.session = null; this.state = devices ? 'NOT_CONNECTED' : 'NO_DEVICES_AVAILABLE'; }
    setOptions(o) { page.options = o; page.setUps = (page.setUps || 0) + 1; if (joins && world.session) this.resume(); }
    getCastState() { return this.state; }
    getCurrentSession() { return this.session; }
    requestSession() {
      page.asked.push('picker');
      if (page.pick) return Promise.reject(page.pick);
      this.begin('SESSION_STARTED');
      return Promise.resolve(null);
    }
    begin(how) { this.session = world.session = new Session(); this.set('CONNECTED'); this.tell(how); }
    resume() { this.begin('SESSION_RESUMED'); }
    tell(state) { this.emit('sessionstatechanged', { session: this.session, sessionState: state }); }
    set(state) { this.state = state; this.emit('caststatechanged', { castState: state }); }
    over(status) {
      if (!this.session) return;
      this.session.status = status;
      this.state = 'NOT_CONNECTED';
      const s = this.session;
      this.emit('sessionstatechanged', { session: s, sessionState: 'SESSION_ENDED' });
      this.session = null;
      if (status === 'stopped') { world.session = null; tv.media = []; }
    }
  }
  const context = page.context = new Context();

  page.framework = null;
  const same = (...names) => Object.fromEntries(names.map((n) => [n, n]));
  function arrive() {
    ctx.cast = { framework: {
      CastContext: { getInstance: () => context },
      CastContextEventType: { CAST_STATE_CHANGED: 'caststatechanged', SESSION_STATE_CHANGED: 'sessionstatechanged' },
      SessionEventType: { VOLUME_CHANGED: 'volumechanged', MEDIA_SESSION: 'mediasession' },
      SessionState: same('SESSION_STARTED', 'SESSION_RESUMED', 'SESSION_ENDED'),
      CastState: same('NO_DEVICES_AVAILABLE', 'NOT_CONNECTED', 'CONNECTED'),
    } };
    ctx.chrome.cast = {
      AutoJoinPolicy: { ORIGIN_SCOPED: 'origin_scoped' }, ErrorCode: { CANCEL: 'cancel' },
      SessionStatus: { DISCONNECTED: 'disconnected', STOPPED: 'stopped' },
      Image: class { constructor(url) { this.url = url; } },
      isAvailable: true,
      requestSessionById: (id) => page.asked.push('session ' + id),
      media: {
        DEFAULT_MEDIA_RECEIVER_APP_ID: 'CC1AD845',
        PlayerState: same('IDLE', 'PLAYING', 'PAUSED', 'BUFFERING'),
        IdleReason: same('CANCELLED', 'INTERRUPTED', 'FINISHED', 'ERROR'),
        StreamType: { BUFFERED: 'BUFFERED' },
        MediaInfo: class { constructor(id, type) { this.contentId = id; this.contentType = type; } },
        TvShowMediaMetadata: class TvShowMediaMetadata {},
        MovieMediaMetadata: class MovieMediaMetadata {},
        LoadRequest: class { constructor(media) { this.media = media; } },
        Track: class { constructor(id, type) { this.trackId = id; this.type = type; } },
        TrackType: { TEXT: 'TEXT' },
        TextTrackType: { SUBTITLES: 'SUBTITLES' },
        EditTracksInfoRequest: class { constructor(ids) { this.activeTrackIds = ids; } },
        SeekRequest: class {},
      },
    };
    page.context = context;
    if (ctx.__onGCastApiAvailable) ctx.__onGCastApiAvailable(true);
  }

  page.arrive = arrive;

  // The panel's element, and who is told as it is hidden or shown.
  const you = { hidden: true };
  const watching = [];
  page.panel = async (open) => {
    you.hidden = !open;
    watching.forEach((fn) => fn([{ attributeName: 'hidden' }]));
    await settle();
  };
  // What the fields of the shut panel, of its sheets (`in`, on the body) and of the page still hold.
  page.fields = [];
  page.asking = asking;
  const doc = {
    querySelectorAll: (sel) => page.fields.filter((f) => sel.split(', ').some((s) => s.startsWith((f.in || '#you') + ' '))),
    body: { getAttribute: (n) => (n === 'data-cast-account' ? account : null) },
    hidden: false,
    getElementById: (id) => (id === 'player' && player ? {} : id === 'you' && panel ? you : null),
    createElement: () => ({ remove() { this.removed = true; } }),
    head: { appendChild: (s) => {
      page.scripts.push(s.src);
      page.held = page.fields.map((f) => f.value);
      page.policies.push(s.referrerPolicy);
      page.nodes.push(s);
      if (page.sdk === 'good') Promise.resolve().then(arrive);
      else if (page.sdk === 'blocked') Promise.resolve().then(() => s.onerror());
      else if (page.sdk === 'refuses') Promise.resolve().then(() => ctx.__onGCastApiAvailable(false));
    } },
    addEventListener: (type, fn) => { page.listeners[type] = fn; },
  };
  const ctx = {
    document: doc, AbortController, console, JSON, Array, Object, String, Number, Promise, Error, Math, Uint8Array, URL, Event, EventTarget, isSecureContext: secure,
    crypto: { getRandomValues: (a) => { world.pages += 1; a.fill(world.pages); return a; } },
    navigator: { presentation: {}, sendBeacon: (url, blob) => { page.beacons.push([url, blob.text]); return true; } },
    Blob: class { constructor(parts) { this.text = JSON.parse(parts[0]); } },
    location: { href: 'https://media.example/watch', reload: () => { page.reloads += 1; } },
    localStorage: { getItem: (k) => (k in storage ? storage[k] : null), setItem: (k, v) => { storage[k] = v; world.writes.push([k, v.length, v]); }, removeItem: (k) => { delete storage[k]; } },
    Date: class extends Date { static now() { return clock.now(); } },
    setTimeout: (fn, ms) => own(clock.setTimeout(fn, ms)), setInterval: (fn, ms) => own(clock.setInterval(fn, ms)), clearTimeout: clock.clear, clearInterval: clock.clear,
    addEventListener: (type, fn) => { page.listeners[type] = fn; },
    DOMParser: class { parseFromString(html) { const at = JSON.parse(html); return { getElementById: () => at && { getAttribute: (n) => (n in at ? at[n] : null) } }; } },
    fetch: (url) => {
      page.fetched.push(url);
      const at = (page.pages || {})[url];
      const answer = { ok: !!at, redirected: false, text: () => Promise.resolve(JSON.stringify(at || null)) };
      return page.pageWait ? page.pageWait.then(() => answer) : Promise.resolve(answer);
    },
    MM: { api: { post: (url, body, opts) => {
      page.posts.push([url, body]);
      if (page.hangs === url) return new Promise((_, reject) => { opts.signal.addEventListener('abort', () => reject(new Error('aborted'))); });
      const reply = page.replies[url];
      if (typeof reply === 'function') return reply(body);
      return reply ? Promise.reject(reply) : Promise.resolve({});
    } } },
  };
  if (chrome) ctx.chrome = {};
  ctx.MM.reauth = { asking: () => page.asking };
  if (playOn) ctx.MM.playOn = { register: (way) => page.registered.push(way), changed: () => { page.changes += 1; } };
  ctx.MutationObserver = class { constructor(fn) { this.fn = fn; } observe(node) { if (node === you) watching.push(this.fn); } };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/cast-sender.js'), 'utf8'), ctx);
  if (opens) you.hidden = false;
  page.ran = async () => {
    if (page.listeners.DOMContentLoaded) page.listeners.DOMContentLoaded();
    await settle();
  };
  if (!running) await page.ran();
  page.ctx = ctx;
  page.doc = doc;
  page.way = page.registered[0];
  page.sender = ctx.MM.castSender;
  // The page is left: it runs no more.
  page.close = () => {
    page.listeners.pagehide();
    mine.forEach(clock.clear);
    tv.media.forEach((m) => { m.listeners = []; });
    context.on = {};
    if (context.session) context.session.on = {};
  };
  await settle();
  return page;
}

const world = () => {
  const clock = makeClock();
  return { clock, tv: makeTv(clock), storage: {}, writes: [], pages: 0, session: null };
};
const TITLE = { rating_key: '101', title: 'Glass Orchard', subtitle: 'S1 · E4' };
const stream = (n, more) => Object.assign({ stream_id: 'st' + n, url: `/api/cast/ticket${n}/index.m3u8`, position_s: 100, duration_s: 3000, paused: false, title: TITLE }, more);
const what = (n, more) => ({ title: TITLE, position_s: 90, open: () => Promise.resolve(stream(n, more)) });

// A player's page that follows a play on the TV.
async function casting(w, more) {
  const page = await open(w, { player: true });
  page.way.look();
  await settle();
  const play = await page.way.start(what(1, more));
  page.events = [];
  page.gone = [];
  ['loadedmetadata', 'canplay', 'play', 'playing', 'pause', 'waiting', 'seeking', 'seeked', 'timeupdate', 'volumechange', 'ended', 'error']
    .forEach((type) => play.media.addEventListener(type, () => page.events.push(type)));
  play.onGone((why) => page.gone.push(why));
  w.tv.media[0].say(more && more.paused ? 'PAUSED' : 'PLAYING');
  await settle();
  page.play = play;
  page.take = () => page.events.splice(0);
  return page;
}
const places = (page) => page.posts.map(([url, body = {}]) => [url.replace('/api/watch/', ''), body.position_s, body.played_s]);
const refused = (promise) => promise.then(() => 'taken', (err) => ({ code: err.code, says: !!err.say }));

const scenarios = {
  async quiet() {
    const w = world();
    const page = await open(w, { player: true });
    const before = { scripts: page.scripts.slice(), there: page.way.available() };
    page.way.look();
    page.way.look();
    await settle();
    return { before, scripts: page.scripts, there: page.way.available(), changes: page.changes > 0, options: page.options };
  },
  // Once the page is idle, Google's script is there before the sheet opens.
  async idle() {
    const w = world();
    const page = await open(w, { player: true });
    const before = page.scripts.slice();
    await w.clock.advance(5000);
    return { before, scripts: page.scripts, there: page.way.available() };
  },
  // A script that failed once, and then comes.
  async retries() {
    const out = {};
    for (const sdk of ['blocked', 'refuses']) {
      const w = world();
      const page = await open(w, { player: true, sdk });
      page.way.look();
      await w.clock.advance(20000);
      page.sdk = 'good';
      page.way.look();
      await settle();
      out[sdk] = { there: page.way.available(), asked: page.scripts.length, policies: page.policies };
    }
    return out;
  },
  async unable() {
    const out = {};
    for (const [name, o] of [['notChrome', { chrome: false }], ['plainHttp', { secure: false }], ['noSheet', { playOn: false }]]) {
      const page = await open(world(), Object.assign({ player: true }, o));
      out[name] = { ways: page.registered.length, scripts: page.scripts };
    }
    return out;
  },
  async fails() {
    const out = {};
    for (const sdk of ['blocked', 'refuses', 'silent']) {
      const w = world();
      const page = await open(w, { player: true, sdk });
      const before = { looking: page.way.looking(), trouble: page.way.trouble() };
      page.way.look();
      await settle();
      await w.clock.advance(20000);
      const told = page.changes;
      const trouble = page.way.trouble();
      const started = refused(page.way.start(what(1)));
      await w.clock.advance(20000);
      const start = await started;
      out[sdk] = { before, told: told > 0, there: page.way.available(), looking: page.way.looking(), asks: page.way.asks(), trouble: trouble && trouble.title, start, open: w.tv.loads.length };
      page.sdk = 'good';
      page.way.look();
      if (sdk === 'silent') page.arrive();
      await settle();
      out[sdk].after = { there: page.way.available(), trouble: page.way.trouble(), asks: page.way.asks() };
    }
    const w = world();
    const none = await open(w, { player: true, devices: false });
    none.way.look();
    await settle();
    out.noTv = { there: none.way.available(), looking: none.way.looking() };
    await w.clock.advance(4000);
    out.searched = { there: none.way.available(), looking: none.way.looking() };
    none.way.look();
    out.again = none.way.looking();
    await w.clock.advance(4000);
    out.againOver = none.way.looking();
    none.context.set('NOT_CONNECTED');
    out.found = { there: none.way.available(), looking: none.way.looking() };
    return out;
  },
  // Google's script comes after it was given up, and where it is there already.
  async slowScript() {
    const w = world();
    const page = await open(w, { player: true, sdk: 'silent' });
    page.way.look();
    await w.clock.advance(20000);
    const gaveUp = page.way.trouble() !== null;
    page.way.look();
    const tags = page.scripts.length;
    page.arrive();
    await settle();
    page.arrive();
    page.way.look();
    const other = await open(world(), { player: true });
    other.arrive();
    other.way.look();
    await settle();
    return { gaveUp, setUps: page.setUps, tags, then: page.way.available(), after: page.scripts.length, trouble: page.way.trouble(), there: other.way.available(), asked: other.scripts };
  },
  async throws() {
    const w = world();
    const page = await casting(w);
    const boom = () => { throw new Error('boom'); };
    page.context.getCastState = boom;
    const way = { there: page.way.available(), looking: page.way.looking(), asks: page.way.asks() };
    page.play.leave();
    page.context.session.getCastDevice = boom;
    page.context.session.getVolume = boom;
    page.context.session.isMute = boom;
    page.context.getCurrentSession = boom;
    const now = page.sender.now();
    return { way, asks: page.way.asks(), name: page.play.name, now: now && [now.name, now.can_volume, now.volume, now.muted] };
  },
  // Another account's page, in the same browser.
  async account() {
    const w = world();
    const first = await casting(w);
    first.play.keep({ quality: 'low' });
    await w.clock.advance(10000);
    first.close();
    const stored = Object.assign({}, w.storage);
    const other = await open(w, { player: true, account: 'bb22' });
    const otherRoom = await open(w, { account: 'bb22' });
    await w.clock.advance(11000);
    const left = Object.keys(w.storage);
    Object.assign(w.storage, stored);
    const unknown = await open(w, { player: true, account: null });
    const seen = [other, unknown].map((p) => [p.way.again('101'), p.way.release('101'), p.sender.holds('101'), p.sender.now()]);
    const out = { seen, scripts: [other, otherRoom, unknown].map((p) => p.scripts.length), posts: otherRoom.posts, ended: w.tv.ended.slice(), left };
    // Nor is what is kept beside it read for another.
    w.storage[RECORD] = JSON.stringify(Object.assign(JSON.parse(stored[RECORD]), { account: 'bb22' }));
    out.kept = (await other.way.again('101')).stream.keep;
    return out;
  },
  async unmarked() {
    const w = world();
    const page = await open(w, { player: true, account: null });
    page.way.look();
    await settle();
    const play = await page.way.start(what(1));
    play.keep({ quality: 'low' });
    await w.clock.advance(12000);
    page.listeners.pagehide();
    return { plays: w.tv.loads.length, stored: Object.keys(w.storage) };
  },
  // The sign-in page is opened in another tab, with and without somebody signed in.
  async signIn() {
    const out = {};
    for (const kind of ['player', 'keeper']) {
      for (const [label, signedIn, search] of [['out', false, '?out=1'], ['in', true, '?out=1'], ['expired', false, '?next=%2F']]) {
        const w = world();
        const first = await casting(w);
        first.play.keep({ quality: 'low' });
        let page = first;
        if (kind === 'keeper') { first.close(); page = await open(w); await w.clock.advance(1000); }
        page.posts.length = 0;
        const before = Object.keys(w.storage).length;
        const local = { removeItem: (k) => { delete w.storage[k]; } };
        const document = { querySelector: (sel) => (sel === '.login-page[data-signed-in]' && signedIn ? {} : null) };
        vm.runInNewContext(fs.readFileSync(path.join(JS, 'signed-out.js'), 'utf8'), { window: { document, location: { search }, sessionStorage: local, localStorage: local } });
        if (Object.keys(w.storage).length !== before) page.listeners.storage({ key: RECORD, newValue: null });
        const posts = places(page);
        await w.clock.advance(6000);
        out[kind + ' ' + label] = { stored: Object.keys(w.storage).length, gone: first.gone, ended: w.tv.ended, posts, now: !!page.sender.now() };
      }
    }
    return out;
  },
  // A session that is joined and plays nothing of this page's.
  async joined() {
    const w = world();
    const page = await open(w, { player: true });
    page.way.look();
    await settle();
    page.context.begin('SESSION_RESUMED');
    const asks = [page.way.asks()];
    const play = await page.way.start(what(1));
    w.tv.media[0].say('PLAYING');
    asks.push(page.way.asks());
    const pickers = page.asked.length;
    await page.way.start(what(2));
    asks.push(page.way.asks());
    const second = page.asked.length;
    w.tv.media[0].say('IDLE', { idleReason: 'CANCELLED' });
    asks.push(page.way.asks());
    await page.way.start(what(3));
    return { asks, pickers, second, third: page.asked.length, name: play.name };
  },
  // A TV that is not found is not looked for by itself for ever.
  async misses() {
    const w = world();
    (await casting(w)).close();
    const loads = [];
    let last;
    for (let i = 0; i < 5; i++) {
      last = await open(w, { joins: false });
      await w.clock.advance(11000);
      last.listeners.visibilitychange();
      loads.push(last.scripts.length);
      last.close();
    }
    const kept = RECORD in w.storage;
    const player = await open(w, { player: true });
    const found = !!(await player.way.again('101'));
    player.close();
    const again = await open(w);
    return { loads, kept, found, again: again.scripts.length };
  },
  async starts() {
    const w = world();
    w.tv.forgetful = process.argv[3] === 'forgetful';
    const page = await casting(w);
    return { load: w.tv.loads[0], name: page.play.name, carriesOn: page.play.carriesOn, events: page.take(), stored: w.storage[RECORD], ready: page.play.media.readyState, posts: page.posts };
  },
  async closed() {
    const w = world();
    const page = await open(w, { player: true });
    page.way.look();
    await settle();
    let opened = 0;
    const w2 = { title: TITLE, open: () => { opened += 1; return Promise.reject(Object.assign(new Error('x'), { code: 'too_many_streams' })); } };
    page.pick = 'cancel';
    const cancelled = await refused(page.way.start(w2));
    page.pick = 'receiver_unavailable';
    const failed = await refused(page.way.start(w2));
    const before = opened;
    page.pick = null;
    const full = await refused(page.way.start(w2));
    return { cancelled, failed, before, full, opened, ended: w.tv.ended, loads: w.tv.loads.length, kept: RECORD in w.storage };
  },
  async refuses() {
    const out = {};
    for (const answers of [false, 'never']) {
      const w = world();
      const page = await open(w, { player: true });
      page.way.look();
      await settle();
      w.tv.answers = answers;
      const tried = refused(page.way.start(what(1)));
      await settle();
      await w.clock.advance(50000);
      out[String(answers)] = { tried: await tried, ended: w.tv.ended, kept: RECORD in w.storage, timers: w.clock.waiting() };
    }
    return out;
  },
  async controls() {
    const w = world();
    const page = await casting(w);
    const media = page.play.media;
    page.take();
    const out = {};
    media.pause();
    out.pausedAtOnce = { paused: media.paused, events: page.take() };
    await settle();
    out.pausedThen = { paused: media.paused, events: page.take() };
    const going = media.play();
    out.playedAtOnce = { paused: media.paused };
    await going;
    out.playedThen = page.take();
    media.currentTime = 500;
    out.seeking = { seeking: media.seeking, at: media.currentTime, events: page.take() };
    await settle();
    out.seeked = { seeking: media.seeking, at: media.currentTime, events: page.take() };
    media.currentTime = 9999;
    await settle();
    out.past = media.currentTime;
    media.volume = 0.5;
    media.volume = 0.6;
    out.volume = media.volume;
    await w.clock.advance(200);
    media.muted = true;
    out.muted = media.muted;
    out.calls = w.tv.calls;
    return out;
  },
  async stubborn() {
    const w = world();
    const page = await casting(w);
    const media = page.play.media;
    w.tv.refuses = true;
    page.take();
    media.pause();
    await settle();
    const pause = { paused: media.paused, events: page.take() };
    media.currentTime = 700;
    await settle();
    const seek = { seeking: media.seeking, at: media.currentTime };
    w.tv.refuses = false;
    w.tv.hangs = true;
    media.currentTime = 800;
    media.pause();
    await w.clock.advance(11000);
    return { pause, seek, hung: { seeking: media.seeking, paused: media.paused, far: media.currentTime < 200 } };
  },
  async remote() {
    const w = world();
    const page = await casting(w);
    page.take();
    w.tv.media[0].say('PAUSED');
    const paused = [page.play.media.paused, page.take()];
    w.tv.media[0].say('PLAYING');
    const on = [page.play.media.paused, page.take()];
    w.tv.media[0].say('BUFFERING');
    const waits = [page.play.media.readyState, page.take()];
    w.tv.media[0].say('PLAYING');
    const plays = [page.play.media.readyState, page.take()];
    w.tv.media[0].say('PLAYING');
    const twice = page.take();
    w.tv.level = 0.9;
    page.context.session.emit('volumechanged', {});
    const volume = [page.play.media.volume, page.take(), page.play.media.canVolume];
    w.tv.fixed = true;
    return { paused, on, waits, plays, twice, volume, fixed: page.play.media.canVolume };
  },
  async ticks() {
    const w = world();
    const page = await casting(w);
    page.take();
    await w.clock.advance(3000);
    const playing = { updates: page.take().filter((e) => e === 'timeupdate').length, at: page.play.media.currentTime };
    w.tv.media[0].say('PAUSED');
    page.take();
    await w.clock.advance(3000);
    return { playing, paused: page.take(), posts: page.posts };
  },
  // A quality change, then the next episode, on the same TV.
  async change() {
    const w = world();
    const page = await casting(w);
    await w.clock.advance(20000);
    page.take();
    const media = page.play.media;
    const loading = page.play.load(stream(2, { position_s: 118, paused: true }));
    const during = { at: media.currentTime, paused: media.paused, ready: media.readyState, events: page.take() };
    await loading;
    const taken = { at: media.currentTime, events: page.take() };
    w.tv.media[0].say('PAUSED');
    const next = { rating_key: '102', title: 'Glass Orchard', subtitle: 'S1 · E5' };
    await page.play.load(stream(3, { position_s: 0, title: next }));
    return { during, taken, gone: page.gone, loads: w.tv.loads.slice(1), key: JSON.parse(w.storage[RECORD]).key, sessions: page.asked, ended: w.tv.ended };
  },
  async hurried() {
    const w = world();
    const page = await casting(w);
    w.tv.answers = 'late';
    const first = refused(page.play.load(stream(2)));
    w.tv.answers = true;
    await page.play.load(stream(3));
    w.tv.answer();
    await w.clock.advance(50000);
    return { first: await first, stream: JSON.parse(w.storage[RECORD]).stream, gone: page.gone };
  },
  async ends() {
    const w = world();
    const page = await casting(w);
    page.take();
    w.tv.media[0].say('IDLE', { idleReason: 'FINISHED' });
    return { events: page.take(), at: page.play.media.currentTime, ended: page.play.media.ended, paused: page.play.media.paused, gone: page.gone };
  },
  // What the TV shows beside the picture, for a film, an episode with a name and one without a season.
  async metadata() {
    const out = {};
    for (const line of ['2021', 'S2 · E3 — A — b', 'S2 · E3 · A · b', 'E7']) {
      const w = world();
      await casting(w, { title: { rating_key: '5', title: 'Orchard', subtitle: line } });
      const load = w.tv.loads[0];
      out[line] = Object.assign({}, load.metadata, { images: load.images });
    }
    return out;
  },
  async errs() {
    const w = world();
    const page = await casting(w);
    await w.clock.advance(5000);
    page.take();
    w.tv.media[0].say('IDLE', { idleReason: 'ERROR' });
    const out = { events: page.take(), error: page.play.media.error, at: page.play.media.currentTime, gone: page.gone.slice() };
    await page.play.load(stream(2, { position_s: 105 }));
    return Object.assign(out, { after: page.play.media.error });
  },
  // A stream mediaman lost, as it restarted or after a long pause, with no player open: the TV
  // says so, or a save is refused as gone. It is opened again where it stood, once.
  async revives() {
    const out = {};
    const ways = {
      error: (w) => w.tv.media[0].say('IDLE', { idleReason: 'ERROR' }),
      gone: (w, page) => { page.replies['/api/watch/progress'] = (body) => (body.stream_id === 'st1' ? Promise.reject({ status: 410, error: 'gone' }) : Promise.resolve({})); },
    };
    for (const name of Object.keys(ways)) {
      const w = world();
      const page = await casting(w, { paused: true });
      page.play.keep({ quality: 'best' });
      page.play.leave();
      await w.clock.advance(1000);
      const asked = [];
      let down = 2;
      page.replies['/api/cast/stream'] = (body) => {
        asked.push([body.rating_key, body.quality]);
        // mediaman is still restarting for the first two asks.
        if (down-- > 0) return Promise.reject({ error: 'network_error', status: 0 });
        return Promise.resolve({ stream_id: 'st' + (asked.length + 1), url: '/api/cast/t' + asked.length + '/index.m3u8', duration_s: 3000 });
      };
      ways[name](w, page);
      // A paused TV's place is kept alive once a minute.
      await w.clock.advance(name === 'gone' ? 70000 : 11000);
      const load = w.tv.loads[w.tv.loads.length - 1];
      const now = page.sender.now();
      out[name] = { asked: asked.length, loads: w.tv.loads.length, at: load.at, autoplay: load.autoplay, now: now && [now.id, now.quality], ended: w.tv.ended.slice() };
      // Again at once: it is over this time.
      w.tv.media[0].say('IDLE', { idleReason: 'ERROR' });
      await w.clock.advance(1000);
      out[name].again = { asked: asked.length, now: page.sender.now(), ended: w.tv.ended };
    }
    // Stopped from another device: the server says so, and the TV is let go with nothing opened.
    for (const how of ['save', 'error']) {
      const s = world();
      const stopped = await casting(s);
      stopped.play.leave();
      await s.clock.advance(1000);
      let opened = 0;
      stopped.replies['/api/cast/stream'] = () => { opened += 1; return Promise.resolve({ stream_id: 'st9', url: '/api/cast/t9/index.m3u8', duration_s: 3000 }); };
      stopped.replies['/api/watch/progress'] = { status: 410, error: 'gone', data: { reason: 'stopped' } };
      if (how === 'error') s.tv.media[0].say('IDLE', { idleReason: 'ERROR' });
      await s.clock.advance(11000);
      out['stopped ' + how] = { opened, now: stopped.sender.now(), ended: s.tv.ended };
    }
    // mediaman that does not come back in time: it is let go.
    const w = world();
    const page = await casting(w);
    page.play.leave();
    await w.clock.advance(1000);
    let asks = 0;
    page.replies['/api/cast/stream'] = () => { asks += 1; return Promise.reject({ error: 'network_error', status: 0 }); };
    w.tv.media[0].say('IDLE', { idleReason: 'ERROR' });
    await w.clock.advance(120000);
    out.never = { asks, now: page.sender.now(), ended: w.tv.ended, timers: w.clock.waiting() };
    // What the server refuses outright is not asked again.
    const v = world();
    const refused = await casting(v);
    refused.play.leave();
    await v.clock.advance(1000);
    let tries = 0;
    refused.replies['/api/cast/stream'] = () => { tries += 1; return Promise.reject({ error: 'too_many_streams', status: 429 }); };
    v.tv.media[0].say('IDLE', { idleReason: 'ERROR' });
    await v.clock.advance(30000);
    out.refused = { tries, now: refused.sender.now(), ended: v.tv.ended };
    return out;
  },
  async over() {
    const out = {};
    const ways = {
      stopped: (w) => w.tv.media[0].say('IDLE', { idleReason: 'CANCELLED' }),
      another: (w) => w.tv.media[0].say('IDLE', { idleReason: 'INTERRUPTED' }),
      told: (w, page) => page.context.session.emit('mediasession', { mediaSession: { media: { customData: { stream: 'someone' } } } }),
      session: (w, page) => page.context.over('stopped'),
      silent: (w) => w.tv.media[0].say('PLAYING', {}, false),
    };
    for (const name of Object.keys(ways)) {
      const w = world();
      const page = await casting(w);
      await w.clock.advance(7000);
      page.take();
      ways[name](w, page);
      await w.clock.advance(1500);
      page.context.over('stopped');
      const calls = w.tv.calls.length;
      page.play.media.pause();
      out[name] = { gone: page.gone, at: Math.round(page.play.media.currentTime), kept: RECORD in w.storage, posts: page.posts, late: w.tv.calls.length - calls, timers: w.clock.waiting() };
    }
    return out;
  },
  async stop() {
    const w = world();
    const page = await casting(w);
    await w.clock.advance(4000);
    page.take();
    await page.play.stop();
    await page.play.stop();
    return { ended: w.tv.ended, gone: page.gone, events: page.take(), at: page.play.media.currentTime, kept: RECORD in w.storage, posts: page.posts, timers: w.clock.waiting() };
  },
  async lost() {
    const w = world();
    const page = await casting(w);
    await w.clock.advance(5000);
    page.take();
    const told = page.changes;
    page.context.over('disconnected');
    const lost = [page.play.lost, page.changes > told];
    const gone = { events: page.take(), at: page.play.media.currentTime, gone: page.gone.slice() };
    w.tv.level = 0.1;
    page.play.media.volume = 0.9;
    page.play.media.currentTime = 900;
    page.listeners.online();
    await w.clock.advance(30000);
    const still = { at: page.play.media.currentTime, asked: page.asked.slice(1), calls: w.tv.calls.slice() };
    page.take();
    page.context.resume();
    return { lost, after: page.play.lost, gone, still, back: { events: page.take(), at: page.play.media.currentTime, gone: page.gone } };
  },
  async lostForGood() {
    const w = world();
    const page = await casting(w);
    page.context.over('disconnected');
    await w.clock.advance(119000);
    const before = page.gone.slice();
    await w.clock.advance(2000);
    return { before, after: page.gone, kept: RECORD in w.storage };
  },
  async stopLost() {
    const w = world();
    const page = await casting(w);
    await w.clock.advance(5000);
    page.context.over('disconnected');
    await page.play.stop();
    return { ended: w.tv.ended, kept: RECORD in w.storage, timers: w.clock.waiting() };
  },
  async backToAnother() {
    const w = world();
    const page = await casting(w);
    page.context.over('disconnected');
    w.tv.media = [new Media(w.tv, { media: { customData: { stream: 'someone' } }, currentTime: 0 })];
    page.context.resume();
    return page.gone;
  },
  async reload() {
    const w = world();
    const first = await casting(w);
    first.play.keep({ quality: 'low', played_s: 40 });
    await w.clock.advance(10000);
    first.close();
    const stored = w.storage[RECORD];
    const second = await open(w, { player: true });
    const before = second.scripts.length;
    const found = await second.way.again();
    const media = found.play.media;
    await w.clock.advance(1000);
    media.pause();
    await settle();
    return { stored, before, scripts: second.scripts.length, stream: found.stream, name: found.play.name, at: media.currentTime, calls: w.tv.calls, posts: second.posts, beacons: first.beacons };
  },
  // A play taken up again names its tracks by the address the TV says it plays; where it says none, by nothing.
  async reloadedTracks() {
    const run = async (address) => {
      const w = world();
      const first = await casting(w);
      first.play.keep({ quality: 'low', given: { subtitle: '44', subtitle_tracks: [{ id: '44', label: 'English' }] } });
      await w.clock.advance(10000);
      first.close();
      const media = w.tv.media[0];
      const url = new URL('subtitles/44.vtt', media.media.contentId).href;
      media.media = Object.assign({}, media.media, { tracks: [{ trackId: 1, type: 'TEXT', trackContentId: url }] }, address ? {} : { contentId: undefined });
      const second = await open(w, { player: true });
      const found = await second.way.again();
      await w.clock.advance(1000);
      const calls = w.tv.calls.length;
      const retrack = found.play.retrack('off');
      await settle();
      found.play.leave();
      await w.clock.advance(20000);
      const card = second.sender.now();
      return { text: card.text_subtitles, burned: card.subtitle_burned, shown: !!retrack, calls: w.tv.calls.slice(calls) };
    };
    return { told: await run(true), untold: await run(false) };
  },
  async untilless() {
    const out = {};
    for (const [name, ago] of [['fresh', 10000], ['old', 6 * 3600 * 1000]]) {
      const w = world();
      const first = await casting(w);
      first.close();
      const rec = JSON.parse(w.storage[RECORD]);
      delete rec.until;
      w.storage[RECORD] = JSON.stringify(rec);
      await w.clock.advance(ago);
      const second = await open(w, { player: true });
      const found = await second.way.again();
      out[name] = found ? found.stream.stream_id : null;
    }
    return out;
  },
  async nothing() {
    const out = {};
    const page = await open(world(), { player: true });
    out.never = { found: page.way.again(), scripts: page.scripts };
    for (const [name, change] of [
      ['emptied', (w) => { w.tv.media[0].idleReason = 'CANCELLED'; }],
      ['another', (w) => { w.tv.media = [new Media(w.tv, { media: { customData: { stream: 'someone' } }, currentTime: 0 })]; }],
    ]) {
      const w = world();
      (await casting(w)).close();
      change(w);
      const p = await open(w, { player: true });
      const found = p.way.again();
      await w.clock.advance(11000);
      out[name] = { found: await found, kept: RECORD in w.storage, ended: w.tv.ended, posts: places(p) };
    }
    const w = world();
    (await casting(w)).close();
    await w.clock.advance(6 * 3600 * 1000 + 1);
    const late = await open(w, { player: true });
    out.old = { found: late.way.again(), scripts: late.scripts, holds: late.sender.holds('101') };
    // The server's answer says when its ticket ends.
    for (const [name, wait] of [['ticketLives', 500], ['ticketOver', 601]]) {
      const t = world();
      (await casting(t, { expires_in_s: 600 })).close();
      await t.clock.advance(wait * 1000);
      out[name] = (await open(t, { player: true })).way.again() !== null;
    }
    return out;
  },
  // The TV is not found in time, though it plays on; a page opened later finds it.
  async slow() {
    const w = world();
    (await casting(w)).close();
    const player = await open(w, { player: true, joins: false });
    const asked = refused(player.way.again('101'));
    await w.clock.advance(11000);
    const first = { answer: await asked, kept: RECORD in w.storage, ended: w.tv.ended };
    const blocked = await open(w, { player: true, sdk: 'silent' });
    const never = refused(blocked.way.again('101'));
    await w.clock.advance(16000);
    const second = { answer: await never, kept: RECORD in w.storage };
    const keeper = await open(w, { joins: false });
    await w.clock.advance(11000);
    const before = keeper.posts.length;
    keeper.context.resume();
    await w.clock.advance(1000);
    const late = { before, saves: keeper.posts.length };
    keeper.close();
    const next = await open(w, { player: true });
    return { first, second, late, found: !!(await next.way.again('101')) };
  },
  // The TV is joined and never says what it plays.
  async empty() {
    const w = world();
    const first = await casting(w);
    first.play.keep({ played_s: 50 });
    await w.clock.advance(12000);
    first.close();
    w.tv.media = [];
    const page = await open(w, { player: true, joins: false });
    const asked = refused(page.way.again('101'));
    // Joined only just in time.
    await w.clock.advance(9000);
    page.context.resume();
    await w.clock.advance(20000);
    return { found: await asked, kept: RECORD in w.storage, posts: places(page), ended: w.tv.ended };
  },
  // The TV that plays names it only some seconds after it was joined, or joined again.
  async saysLate() {
    const out = {};
    for (const player of [true, false]) {
      const w = world();
      (await casting(w)).close();
      const media = w.tv.media;
      w.tv.media = [];
      const page = await open(w, { player });
      const asked = player ? page.way.again('101') : null;
      await w.clock.advance(5000);
      const early = { ended: w.tv.ended.slice(), kept: RECORD in w.storage, posts: places(page) };
      w.tv.media = media;
      page.context.session.emit('mediasession', { mediaSession: media[0] });
      await w.clock.advance(1000);
      out[player ? 'player' : 'bar'] = { early, plays: player ? !!(await asked) : !!page.sender.now(), ended: w.tv.ended };
    }
    for (const how of ['back', 'another', 'never', 'lostAgain', 'silentLong']) {
      const w = world();
      const page = await casting(w);
      await w.clock.advance(5000);
      page.context.over('disconnected');
      const media = w.tv.media;
      w.tv.media = [];
      page.context.resume();
      await w.clock.advance(5000);
      const early = { gone: page.gone.slice(), lost: page.play.lost };
      const quiet = [page.play.quiet];
      w.tv.media = how === 'back' ? media : how === 'another' ? [new Media(w.tv, { media: { customData: { stream: 'someone' } }, currentTime: 0 })] : [];
      if (w.tv.media.length) page.context.session.emit('mediasession', { mediaSession: w.tv.media[0] });
      if (how === 'lostAgain') page.context.over('disconnected');
      quiet.push(page.play.quiet);
      if (how === 'never' || how === 'lostAgain') await w.clock.advance(125000);
      if (how === 'silentLong') await w.clock.advance(600000);
      const stops = places(page).filter((x) => /stop$/.test(x[0]));
      quiet.push(page.play.quiet);
      out[how] = { early, quiet, gone: page.gone, lost: page.play.lost, at: page.play.media.currentTime, ended: w.tv.ended, kept: RECORD in w.storage, stops };
    }
    return out;
  },
  // "Play here", whatever became of the TV.
  async released() {
    const w = world();
    const first = await casting(w);
    first.play.keep({ played_s: 50 });
    await w.clock.advance(12000);
    first.close();
    const page = await open(w, { player: true, joins: false });
    const asked = refused(page.way.again('101'));
    await w.clock.advance(11000);
    await asked;
    const none = page.way.release('999');
    const other = RECORD in w.storage;
    const place = page.way.release('101');
    const twice = page.way.release('101');
    const again = await open(w, { player: true });
    return { none, place, twice, other, kept: Object.keys(w.storage), found: again.way.again('101'), holds: again.sender.holds('101'), ended: w.tv.ended };
  },
  async releasedMeanwhile() {
    const w = world();
    (await casting(w)).close();
    const page = await open(w, { player: true, joins: false });
    const asked = page.way.again('101');
    await w.clock.advance(5000);
    page.way.release('101');
    page.context.resume();
    await settle();
    return { found: await asked, ended: w.tv.ended, kept: Object.keys(w.storage), posts: page.posts };
  },
  // The sign-in page was opened while it was looked for.
  async clearedMeanwhile() {
    const w = world();
    (await casting(w)).close();
    const page = await open(w, { player: true, joins: false });
    const asked = page.way.again('101');
    await w.clock.advance(5000);
    delete w.storage[RECORD];
    page.context.resume();
    await settle();
    return { found: await asked, ended: w.tv.ended, posts: page.posts };
  },
  // "Play here" in a second tab, while the first follows the TV.
  async releasedElsewhere() {
    const out = {};
    for (const kind of ['player', 'keeper']) {
      const w = world();
      const first = await casting(w);
      let page = first;
      if (kind === 'keeper') {
        first.close();
        page = await open(w);
      }
      await w.clock.advance(1000);
      page.posts.length = 0;
      const second = await open(w, { player: true });
      second.way.release('101');
      page.listeners.storage({ key: RECORD, newValue: w.writes[w.writes.length - 1][2] });
      await settle();
      out[kind] = { ended: w.tv.ended, gone: first.gone, posts: places(page), kept: Object.keys(w.storage) };
    }
    return out;
  },
  async elsewhere() {
    const w = world();
    await casting(w);
    const second = await open(w, { player: true });
    const same = await refused(Promise.resolve(second.way.again('101')));
    return { same, other: second.way.again('102'), scripts: second.scripts };
  },
  // A start called back and chosen again; `first` and `second` say how each ends.
  async chosenAgain() {
    const out = {};
    const run = async (name, go) => {
      const w = world();
      const page = await open(w, { player: true });
      page.way.look();
      await settle();
      const wait = () => { let d; const promise = new Promise((resolve, reject) => { d = { resolve, reject }; }); return Object.assign(d, { promise }); };
      const a = wait(); const b = wait();
      const one = refused(page.way.start({ title: TITLE, open: () => a.promise }));
      await settle();
      const two = refused(page.way.start({ title: TITLE, open: () => b.promise }));
      await settle();
      const no = Object.assign(new Error('x'), { code: 'superseded' });
      await go(a, b, no);
      await settle();
      out[name] = { pickers: page.asked.length, one: await one, two: await two, ended: w.tv.ended, loads: w.tv.loads.map((l) => l.url.split('/')[5]) };
    };
    await run('secondPlays', async (a, b, no) => { b.resolve(stream(2)); await settle(); a.reject(no); });
    await run('firstFailsEarly', async (a, b, no) => { a.reject(no); await settle(); b.resolve(stream(2)); });
    await run('bothFail', async (a, b, no) => { a.reject(no); await settle(); b.reject(no); });
    await run('firstLate', async (a, b) => { b.resolve(stream(2)); await settle(); a.resolve(stream(1)); });
    // The second press is called back in the browser's list, and so counts for nothing.
    const c = world();
    const p = await open(c, { player: true });
    p.way.look();
    await settle();
    p.way.start(what(1)).then(() => { out.kept = c.tv.loads.length; }, (err) => { out.kept = err.code; });
    p.pick = 'cancel';
    p.context.session = null;
    const back = refused(p.way.start(what(2)));
    p.context.session = c.session;
    out.back = await back;
    await settle();
    // The first is taken after all while the second waits, and the player stops it.
    for (const ends of ['plays', 'fails', 'alone']) {
      const w = world();
      const page = await open(w, { player: true });
      page.way.look();
      await settle();
      const play = await page.way.start(what(1));
      w.tv.media[0].say('PLAYING');
      let b;
      const two = ends !== 'alone' && refused(page.way.start({ title: TITLE, open: () => new Promise((resolve, reject) => { b = { resolve, reject }; }) }));
      await settle();
      await play.stop();
      await settle();
      const stopped = { ended: w.tv.ended.slice(), calls: w.tv.calls.slice() };
      if (ends === 'plays') b.resolve(stream(2));
      else if (ends === 'fails') b.reject(Object.assign(new Error('x'), { code: 'unreachable' }));
      out['stale ' + ends] = { stopped, two: await two, ended: w.tv.ended, loads: w.tv.loads.length };
    }
    // A TV found after "Play here" is not ended under a start that waits.
    const f = world();
    (await casting(f)).close();
    const q = await open(f, { player: true, joins: false });
    q.way.again('101');
    await settle();
    q.way.release('101');
    q.context.session = f.session;
    const on = refused(q.way.start({ title: TITLE, open: () => new Promise(() => {}) }));
    await settle();
    q.context.resume();
    await settle();
    out.found = f.tv.ended;
    // The TV that is taken from here by someone else is not ended by a start that fails later.
    const w = world();
    const page = await casting(w);
    w.tv.media[0].say('IDLE', { idleReason: 'INTERRUPTED' });
    const late = await refused(page.way.start({ title: TITLE, open: () => Promise.reject(Object.assign(new Error('x'), { code: 'replaced' })) }));
    out.taken = { late, ended: w.tv.ended };
    return out;
  },
  // What is kept is large, and is written when it changes; the place on every beat.
  async writes() {
    const w = world();
    const page = await casting(w);
    const big = { quality: 'low', markers: 'x'.repeat(5000), played_s: 0 };
    page.play.keep(big);
    w.writes.length = 0;
    await w.clock.advance(30000);
    const beats = { writes: w.writes.length, largest: Math.max(...w.writes.map((x) => x[1])) };
    const place = JSON.parse(w.storage[RECORD]).place;
    w.writes.length = 0;
    page.play.keep({ quality: 'best', markers: 'y' });
    const changed = w.writes.map((x) => x[0]);
    page.close();
    const second = await open(w, { player: true });
    const kept = (await second.way.again('101')).stream.keep;
    const held = Object.keys(w.storage).length;
    second.close();
    w.storage[RECORD + '.kept'] = JSON.stringify({ stream: 'st9', keep: { quality: 'low' } });
    const third = await open(w, { player: true });
    const others = (await third.way.again('101')).stream.keep;
    w.storage[RECORD + '.kept'] = JSON.stringify({ stream: 'st1', keep: {} });
    await (await third.way.again('101')).play.stop();
    return { beats, place, changed, kept, held, others, after: Object.keys(w.storage) };
  },
  // The session is joined a moment before the TV says what it plays.
  async mediaLater() {
    const w = world();
    (await casting(w)).close();
    const media = w.tv.media;
    w.tv.media = [];
    const page = await open(w, { player: true });
    const asked = page.way.again('101');
    await w.clock.advance(1000);
    w.tv.media = media;
    page.context.session.emit('mediasession', { mediaSession: media[0] });
    await settle();
    return !!(await asked);
  },
  // Another page has put something else on a TV while this one looked.
  async newer() {
    const w = world();
    (await casting(w)).close();
    const page = await open(w, { player: true });
    w.tv.media = [new Media(w.tv, { media: { customData: { stream: 'someone' } }, currentTime: 0 })];
    const asked = page.way.again('101');
    w.storage[RECORD] = JSON.stringify(Object.assign(JSON.parse(w.storage[RECORD]), { stream: 'st7' }));
    await w.clock.advance(1000);
    return { found: await asked, stream: JSON.parse(w.storage[RECORD]).stream };
  },
  async otherTitle() {
    const w = world();
    (await casting(w)).close();
    const page = await open(w, { player: true });
    const found = page.way.again('999');
    await w.clock.advance(2000);
    return { found, saves: places(page) };
  },
  // Played time is each title's own.
  async played() {
    const w = world();
    const page = await casting(w);
    const stored = () => { const rec = JSON.parse(w.storage[RECORD]); const kept = w.storage[RECORD + '.kept']; return [rec.key, Math.round(rec.played), kept ? JSON.parse(kept).keep : null]; };
    page.play.keep({ quality: 'low', played_s: 900 });
    await w.clock.advance(10000);
    const first = stored();
    await page.play.load(stream(2, { position_s: 110 }));
    w.tv.media[0].say('PLAYING');
    await w.clock.advance(10000);
    const quality = stored();
    await page.play.load(stream(3, { position_s: 0, title: { rating_key: '102', title: 'Glass Orchard', subtitle: 'S1 · E5' } }));
    const started = stored();
    w.tv.media[0].say('PLAYING');
    await w.clock.advance(10000);
    const next = stored();
    page.play.keep({ quality: 'low', played_s: 4 });
    const set = stored();
    page.play.keep({ quality: 'best' });
    const unsaid = stored();
    await w.clock.advance(5000);
    page.close();
    const after = await open(w);
    await w.clock.advance(1000);
    return { first, quality, started, next, set, unsaid, saved: places(after)[0] };
  },
  async twoTabs() {
    const w = world();
    const first = await casting(w);
    const second = await open(w, { player: true });
    const third = await open(w);
    const out = { found: second.way.again('102'), scripts: [second.scripts, third.scripts], holds: second.sender.holds(101), other: second.sender.holds('102') };
    // A page that only keeps the place makes way.
    first.close();
    const keeper = await open(w);
    await w.clock.advance(1000);
    const saves = keeper.posts.length;
    const player = await open(w, { player: true });
    const found = await player.way.again();
    keeper.listeners.storage({ key: RECORD, newValue: w.storage[RECORD] });
    await w.clock.advance(60000);
    return Object.assign(out, { followed: !!found, saves, after: keeper.posts.length, posts: player.posts, record: !!w.storage[RECORD] });
  },
  // A page is opened in another tab: somebody else's, the same person's, or nobody's.
  async signedInOver() {
    const out = {};
    for (const kind of ['player', 'keeper']) {
      for (const [who, account] of [['other', 'bb22'], ['same', 'aa11'], ['empty', ''], ['nobody', null]]) {
        const w = world();
        const first = await casting(w);
        first.play.keep({ quality: 'low' });
        let page = first;
        if (kind === 'keeper') { first.close(); page = await open(w); await w.clock.advance(1000); }
        page.posts.length = 0;
        const before = JSON.stringify(w.storage);
        await open(w, { account, joins: false });
        if (JSON.stringify(w.storage) !== before) page.listeners.storage({ key: RECORD, newValue: w.storage[RECORD] || null });
        const posts = places(page);
        await w.clock.advance(6000);
        out[kind + ' ' + who] = { stored: Object.keys(w.storage).length, gone: first.gone, ended: w.tv.ended, posts, now: !!page.sender.now() };
      }
    }
    return out;
  },
  // A page with no player, opened while the TV plays.
  async keeper() {
    const w = world();
    const player = await casting(w);
    player.play.keep({ played_s: 60 });
    player.close();
    const page = await open(w);
    const early = page.sender.now();
    await w.clock.advance(31000);
    const played = places(page);
    const now = page.sender.now();
    w.tv.media[0].say('PAUSED');
    await w.clock.advance(1000);
    const paused = places(page).slice(played.length);
    await w.clock.advance(130000);
    const kept = places(page).slice(played.length + paused.length);
    w.tv.media[0].say('PLAYING');
    await w.clock.advance(5000);
    page.listeners.pagehide();
    const beacon = page.beacons;
    w.tv.media[0].say('IDLE', { idleReason: 'FINISHED' });
    await settle();
    return { early, played, now, paused, kept, beacon, last: places(page).pop(), record: RECORD in w.storage, ended: w.tv.ended, nowhere: page.sender.now(), timers: w.clock.waiting() };
  },
  async pausedSeek() {
    const w = world();
    (await casting(w)).close();
    const page = await open(w);
    await w.clock.advance(1000);
    w.tv.media[0].say('PAUSED');
    await w.clock.advance(1000);
    const before = places(page).length;
    page.sender.seek(400);
    await w.clock.advance(2000);
    return places(page).slice(before);
  },
  async keeperControls() {
    const w = world();
    (await casting(w)).close();
    const page = await open(w);
    await w.clock.advance(1000);
    let told = 0;
    page.sender.on(() => { told += 1; });
    page.sender.toggle();
    await settle();
    const paused = page.sender.now().paused;
    page.sender.seek(400);
    await settle();
    await page.sender.stop();
    return { paused, calls: w.tv.calls, stop: page.posts.pop(), ended: w.tv.ended, told: told > 0, now: page.sender.now() };
  },
  async keeperLost() {
    const out = {};
    for (const how of ['player', 'keeper']) {
      const w = world();
      const player = await casting(w);
      let page = player;
      if (how === 'keeper') {
        player.close();
        page = await open(w);
        await w.clock.advance(1000);
      }
      page.context.over('disconnected');
      await settle();
      const before = page.posts.length;
      await (how === 'keeper' ? page.sender.stop() : page.play.stop());
      await settle();
      out[how] = { stops: page.posts.slice(before).map(([url]) => url), ended: w.tv.ended };
    }
    return out;
  },
  async keeperGone() {
    const out = {};
    for (const [name, refusal] of [['410', { status: 410, error: 'replaced' }], ['502', { status: 502 }]]) {
      const w = world();
      (await casting(w)).close();
      const page = await open(w);
      page.replies['/api/watch/progress'] = refusal;
      await w.clock.advance(1000);
      out[name] = { ended: w.tv.ended, record: RECORD in w.storage, now: page.sender.now() };
    }
    return out;
  },
  // What a page without a player may do with it.
  async bar() {
    const w = world();
    const page = await casting(w);
    const heard = [];
    let told = false;
    page.sender.on(() => { told = told || !!(page.sender.now() || {}).lost; });
    page.sender.on((over) => heard.push(over ? over.reason : (page.sender.now() || {}).state));
    const before = page.sender.now();
    page.play.keep({
      quality: 'low', subtitle: '44', played_s: 60, given: { subtitle: '44', subtitle_tracks: [{ id: '44', label: 'English' }] },
      markers: [{ kind: 'intro' }], chapters: [{ title: 'One' }], next: { rating_key: '102', label: 'S1 · E5 — Windfall' },
    });
    page.play.leave();
    const now = page.sender.now();
    const films = {};
    for (const line of ['2021', 'E7', 'S2 · E3 — A — b', 'S2 · E3 · A · b']) {
      const f = world();
      const q = await casting(f, { title: { rating_key: '5', title: 'T', subtitle: line } });
      q.play.leave();
      const n = q.sender.now();
      films[line] = [n.season, n.episode, n.episode_title];
    }
    w.tv.calls.length = 0;
    page.sender.play();
    page.sender.pause();
    await settle();
    page.sender.pause();
    await settle();
    const calls = w.tv.calls.splice(0);
    const state = page.sender.now().state;
    page.sender.toggle();
    page.sender.setVolume(0.7);
    page.sender.setMuted(true);
    await w.clock.advance(300);
    const said = [page.sender.now().volume, page.sender.now().muted];
    heard.length = 0;
    w.tv.media[0].say('BUFFERING');
    const buffering = [page.sender.now().state, heard.splice(0)];
    w.tv.media[0].say('PLAYING');
    heard.length = 0;
    page.context.over('disconnected');
    const lost = [page.sender.now().lost, heard.splice(0).length > 0, told];
    await w.clock.advance(121000);
    return { before, now, films, calls, state, after: w.tv.calls, said, buffering, lost, gone: heard.pop(), over: page.sender.over().reason, at: page.sender.over().position_s, followed: page.gone };
  },
  async stops() {
    const out = {};
    for (const how of ['kept', 'refused', 'never']) {
      const w = world();
      const page = await casting(w);
      page.play.leave();
      await w.clock.advance(3000);
      const url = '/api/watch/stream/st1/stop';
      if (how === 'refused') page.replies[url] = { status: 502 };
      if (how === 'never') page.hangs = url;
      let said = null;
      page.sender.stop().then((x) => { said = x; });
      await settle();
      const at = [said, page.sender.now()];
      await w.clock.advance(10000);
      out[how] = { at, said, ended: w.tv.ended, over: page.sender.over() };
    }
    return out;
  },
  // The next episode's stream is asked for while its page is still on its way, and one opened
  // for a page that never comes is stopped.
  async slowPage() {
    const out = {};
    for (const comes of [true, false]) {
      const w = world();
      const page = await casting(w);
      page.play.keep({ quality: 'best', next: { rating_key: '102', label: 'S1 · E5' } });
      page.play.leave();
      await w.clock.advance(10000);
      page.replies['/api/cast/stream'] = () => Promise.resolve({ stream_id: 'st2', url: '/api/cast/ticket2/index.m3u8', duration_s: 2000, markers: [], chapters: [] });
      page.pages = comes ? { '/watch/play/102': { 'data-item': JSON.stringify({ rating_key: '102', title: 'Glass Orchard', subtitle: 'S1 · E5' }), 'data-start-s': '0' } } : {};
      let arrive;
      page.pageWait = new Promise((resolve) => { arrive = resolve; });
      page.posts.length = 0;
      const going = refused(page.sender.start({ next: true }));
      await w.clock.advance(300);
      const asked = page.posts.map(([url]) => url);
      arrive();
      await settle();
      if (w.tv.media[1]) w.tv.media[1].say('PLAYING');
      out[comes ? 'comes' : 'never'] = { asked, answer: await going, stopped: page.posts.filter(([url]) => url.endsWith('/st2/stop')).length };
    }
    return out;
  },
  // Next pressed again before the page of the first press came: one stream is asked for.
  async rapidNext() {
    const w = world();
    const page = await casting(w);
    page.play.keep({ quality: 'best', next: { rating_key: '102', label: 'S1 · E5' } });
    page.play.leave();
    await w.clock.advance(10000);
    page.replies['/api/cast/stream'] = () => Promise.resolve({ stream_id: 'st2', url: '/api/cast/ticket2/index.m3u8', duration_s: 2000, markers: [], chapters: [] });
    page.pages = { '/watch/play/102': { 'data-item': JSON.stringify({ rating_key: '102', title: 'Glass Orchard', subtitle: 'S1 · E5' }), 'data-start-s': '0' } };
    let arrive;
    page.pageWait = new Promise((resolve) => { arrive = resolve; });
    page.posts.length = 0;
    const one = refused(page.sender.start({ next: true }));
    await w.clock.advance(100);
    const two = refused(page.sender.start({ next: true }));
    await w.clock.advance(2000);
    arrive();
    await settle();
    if (w.tv.media[1]) w.tv.media[1].say('PLAYING');
    return { asked: page.posts.filter(([url]) => url === '/api/cast/stream').length, one: await one, two: await two };
  },
  // Another stream of it, with no player.
  async other() {
    const out = {};
    const run = async (name, setup, change, more) => {
      const w = world();
      const page = await casting(w, more);
      page.play.keep({ quality: 'best', subtitle: 'off', next: { rating_key: '102', label: 'S1 · E5' }, previous: { rating_key: '100', season: 1, episode: 3, title: 'Seeds' }, chapters: [1] });
      page.play.leave();
      await w.clock.advance(10000);
      page.replies['/api/cast/stream'] = (body) => { page.opened = (page.opened || []).concat([body]); return Promise.resolve({ stream_id: 'st2', url: '/api/cast/ticket2/index.m3u8', duration_s: 2000, subtitle: null, subtitle_tracks: [{ id: '9', label: 'Polski' }], markers: [], chapters: [2], previous: body.rating_key === '100' ? null : { rating_key: '99', season: 1, episode: 2, title: 'Roots' } }); };
      page.pages = {
        '/watch/play/102': { 'data-item': JSON.stringify({ rating_key: '102', title: 'Glass Orchard', subtitle: 'S1 · E5 — Windfall' }), 'data-next': JSON.stringify({ href: '/watch/play/103?from=x', label: 'S1 · E6' }), 'data-start-s': '30' },
        '/watch/play/100': { 'data-item': JSON.stringify({ rating_key: '100', title: 'Glass Orchard', subtitle: 'S1 · E3 — Seeds' }), 'data-next': JSON.stringify({ href: '/watch/play/101', label: 'S1 · E4' }), 'data-start-s': '30' },
      };
      if (setup) setup(page, w);
      page.posts.length = 0;
      const going = refused(page.sender.start(change));
      const during = page.sender.now() && [page.sender.now().state, page.sender.now().id, page.sender.now().title];
      // An episode's stream is asked for once presses settle.
      await w.clock.advance(300);
      if (w.tv.media[0]) w.tv.media[0].say(more && more.paused ? 'PAUSED' : 'PLAYING');
      const answer = await going;
      const now = page.sender.now();
      out[name] = {
        during, answer, loads: w.tv.loads.slice(1).map((l) => [l.url.split('/')[5], l.at, l.autoplay, l.line]), opened: page.opened || [],
        now: now && [now.id, now.state, now.rating_key, now.quality, now.subtitle_id, now.chapters, now.next, now.subtitle_tracks.length], posts: places(page).filter((x) => x[0] !== 'progress'), ended: w.tv.ended,
        kept: w.storage[RECORD + '.kept'] ? JSON.parse(w.storage[RECORD + '.kept']).stream : null, busy: RECORD in w.storage && JSON.parse(w.storage[RECORD]).busy,
        previous: now && now.previous,
      };
      return { w, page };
    };
    await run('quality', null, { quality: 'low' });
    await run('paused', null, { subtitle: '9' }, { paused: true });
    await run('audio', null, { subtitle: 'off', audio: '5' });
    // No subtitle named: the person's own, though "off" was asked for the stream before.
    await run('ownSubtitle', null, { subtitle: null, audio: '5' });
    await run('previous', null, { previous: true });
    await run('nextAt', null, { next: true, position_s: 75 });
    const n = await run('next', null, { next: true });
    n.page.posts.length = 0;
    await n.w.clock.advance(11000);
    out.next.saves = n.page.posts.map(([, b]) => [b.stream_id, b.position_s, b.played_s]);
    const own = world();
    const p = await casting(own);
    p.play.keep({ subtitle: '44', next: { rating_key: '102', label: 'x' } });
    p.play.leave();
    p.pages = n.page.pages;
    p.replies['/api/cast/stream'] = (body) => { out.track = [body.rating_key, 'subtitle' in body]; return Promise.reject({ error: 'x' }); };
    const tracked = refused(p.sender.start({ next: true }));
    await own.clock.advance(300);
    await tracked;
    await run('noPage', (page) => { page.pages = {}; }, { next: true });
    await run('refused', (page) => { page.replies['/api/cast/stream'] = { error: 'rate_limited', status: 429 }; }, { quality: 'low' });
    // Refused, and the stream that played is gone with it: the old one is opened again.
    await run('gone', (page) => {
      const good = page.replies['/api/cast/stream'];
      page.replies['/api/cast/stream'] = (body) => (body.quality === 'low' ? Promise.reject({ error: 'unreachable', status: 502 }) : good(body));
      page.replies['/api/watch/progress'] = (body) => (body.stream_id === 'st1' ? Promise.reject({ status: 410 }) : Promise.resolve({}));
    }, { quality: 'low' });
    // The TV let go of the old stream while the new one was asked for, and that was refused.
    await run('fell', (page, w) => {
      const good = page.replies['/api/cast/stream'];
      page.replies['/api/cast/stream'] = (body) => {
        if (body.quality !== 'low') return good(body);
        w.tv.media[0].say('IDLE', { idleReason: 'ERROR' });
        return Promise.reject({ error: 'unreachable', status: 502 });
      };
    }, { quality: 'low' });
    await run('noTv', (page, w) => { w.tv.answers = false; }, { quality: 'low' });
    await run('noPrevious', (page) => { page.play.keep({ quality: 'best', subtitle: 'off', next: { rating_key: '102', label: 'S1 · E5' }, previous: null }); }, { previous: true });
    await run('lost', (page) => { page.context.over('disconnected'); }, { quality: 'low' });
    return out;
  },
  // Text subtitles go to the TV as tracks of their own, and are turned on or off there.
  async textTracks() {
    const w = world();
    const page = await casting(w);
    page.play.keep({ quality: 'best', subtitle: '31', given: { subtitle: '31' }, next: null });
    page.play.leave();
    await w.clock.advance(10000);
    const texts = ['33', '34'];
    page.replies['/api/cast/stream'] = (body) => Promise.resolve({
      stream_id: 'st2', url: '/api/cast/ticket2/index.m3u8', duration_s: 2000, subtitle: body.subtitle, subtitle_burned: !texts.includes(body.subtitle),
      subtitle_vtt: texts.includes(body.subtitle) ? '/api/cast/ticket2/subtitles/' + body.subtitle + '.vtt' : null, text_subtitles: texts,
      subtitle_tracks: [{ id: '31', label: 'English' }, { id: '33', label: 'English (SRT)', language: 'en' }, { id: '34', label: 'Polski (SRT)', language: 'pl' }],
      markers: [], chapters: [],
    });
    const step = async (change) => {
      page.posts.length = 0;
      w.tv.calls.length = 0;
      const loads = w.tv.loads.length;
      const answer = await refused(page.sender.start(change));
      if (w.tv.media[0] && w.tv.loads.length > loads) w.tv.media[0].say('PLAYING');
      await settle();
      const load = w.tv.loads.length > loads ? w.tv.loads[w.tv.loads.length - 1] : null;
      return {
        answer, asked: page.posts.filter(([url]) => url === '/api/cast/stream').map(([, b]) => [b.subtitle, b.text_tracks]),
        load: load && { tracks: (load.tracks || []).map((t) => [t.trackId, t.type, t.subtype, t.trackContentId, t.trackContentType, t.name, t.language]), active: load.active },
        calls: w.tv.calls.slice(), shown: page.sender.now().subtitle_id, state: page.sender.now().state,
      };
    };
    const out = {};
    // From a subtitle burned into the picture, the stream is started again.
    out.burnedToText = await step({ subtitle: '33' });
    out.textToText = await step({ subtitle: '34' });
    out.off = await step({ subtitle: 'off' });
    out.on = await step({ subtitle: '33' });
    // As the player asks, of the stream it put there.
    w.tv.calls.length = 0;
    await page.play.retrack('34');
    out.toPlayer = page.play.tracked();
    out.byPlayer = { calls: w.tv.calls.slice(), shown: page.sender.now().subtitle_id, text: page.sender.now().text_subtitles, burned: page.sender.now().subtitle_burned };
    out.notByPlayer = page.play.retrack('31');
    // One that is not a track of the TV's, such as a picture subtitle, starts another stream.
    out.notATrack = await step({ subtitle: '31' });
    out.toTrackAgain = await step({ subtitle: '34' });
    w.tv.refuses = true;
    out.refused = await step({ subtitle: '33' });
    return out;
  },
  // The player's own stream, whose group the TV does not list: it hears of the one burned instead.
  async groupUnlisted() {
    const w = world();
    const page = await casting(w);
    page.replies['/api/cast/stream'] = () => Promise.resolve({ stream_id: 'st3', url: '/api/cast/ticket3/index.m3u8', duration_s: 2000 });
    const stream = { stream_id: 'st2', url: '/api/cast/ticket2/index.m3u8', subtitle: '35', subtitle_vtt: '/x.vtt', text_subtitles: ['35'], text_subtitles_windowed: ['35'], title: { rating_key: '101', title: 'Glass Orchard' } };
    const done = page.play.load(stream);
    await settle();
    w.tv.media[0].say('PLAYING');
    await settle();
    w.tv.media[0].say('PLAYING');
    await done;
    return stream.stream_id;
  },
  // Subtitles read in windows come with the stream's master playlist, as a group the TV lists.
  async groupTracks() {
    const run = async (listed) => {
      const w = world();
      const page = await casting(w);
      page.play.keep({ quality: 'best', subtitle: '31', given: { subtitle: '31' }, next: null });
      page.play.leave();
      await w.clock.advance(10000);
      const ticket = (n) => '/api/cast/ticket' + n + '/';
      let n = 1;
      page.replies['/api/cast/stream'] = (body) => {
        n += 1;
        return Promise.resolve({
          stream_id: 'st' + n, url: ticket(n) + 'index.m3u8', duration_s: 2000,
          quality: body.quality, subtitle: body.subtitle, subtitle_burned: !body.text_tracks,
          subtitle_vtt: body.text_tracks ? ticket(n) + 'subtitles/' + body.subtitle + '.vtt' : null,
          text_subtitles: body.text_tracks ? ['35', '36'] : [], text_subtitles_windowed: body.text_tracks ? ['35'] : [],
          subtitle_tracks: [{ id: '35', label: 'English' }, { id: '36', label: 'Polski (SRT)' }], markers: [], chapters: [],
        });
      };
      w.tv.listed = listed && ((url) => [7, 8].map((id, i) => ({ trackId: id, type: 'TEXT', trackContentId: url + 'subtitles/' + ['35', '36'][i] + '.m3u8' })));
      const step = async (change) => {
        page.posts.length = 0;
        w.tv.calls.length = 0;
        const loads = w.tv.loads.length;
        if (listed) w.tv.listed = w.tv.listed.call ? w.tv.listed('https://media.example' + ticket(n + 1)) : w.tv.listed;
        const answer = await refused(page.sender.start(change));
        await settle();
        if (w.tv.media[0] && w.tv.loads.length > loads) w.tv.media[0].say('PLAYING');
        await settle();
        return {
          answer, asked: page.posts.filter(([url]) => url === '/api/cast/stream').map(([, b]) => [b.subtitle, b.text_tracks]),
          loads: w.tv.loads.slice(loads).map((l) => [l.url, (l.tracks || []).length]),
          stopped: page.posts.filter(([url]) => /\/stop$/.test(url)).map(([url]) => url.split('/')[4]),
          calls: w.tv.calls.slice(), shown: page.sender.now().subtitle_id, state: page.sender.now().state,
        };
      };
      return { on: await step({ subtitle: '35' }), other: await step({ subtitle: '36' }), off: await step({ subtitle: 'off' }) };
    };
    return { listed: await run(true), unlisted: await run(false) };
  },
  // A refused change whose old stream is opened again, and what the person does meanwhile.
  async reopening() {
    const out = {};
    for (const then of ['stop', 'stopEarly', 'change', 'changeEarly']) {
      const w = world();
      const page = await casting(w);
      page.play.keep({ quality: 'best' });
      page.play.leave();
      await w.clock.advance(1000);
      const wait = {};
      let n = 1;
      page.replies['/api/watch/progress'] = (body) => {
        if (body.stream_id !== 'st1') return Promise.resolve({});
        if (then === 'stopEarly') return new Promise((_, reject) => { wait.gone = () => reject({ status: 410 }); });
        return Promise.reject({ status: 410 });
      };
      page.replies['/api/cast/stream'] = (body) => {
        if (body.quality === 'low') return Promise.reject({ error: 'unreachable', status: 502 });
        n += 1;
        const data = { stream_id: 're' + n, url: '/api/cast/re' + n + '/index.m3u8', duration_s: 2000 };
        if (body.quality === 'best') return new Promise((resolve) => { wait.open = () => resolve(data); });
        return Promise.resolve(data);
      };
      if (then === 'change') w.tv.answers = 'late';
      const first = refused(page.sender.start({ quality: 'low' }));
      await settle();
      const opening = !!wait.open;
      if (then === 'stopEarly') { page.sender.stop(); wait.gone(); await settle(); }
      if (then === 'change') { wait.open(); await settle(); }
      page.posts.length = 0;
      let second = null;
      const heard = [];
      page.sender.on((over) => { if (over) heard.push(over.reason); });
      if (then === 'stop') page.sender.stop();
      else if (then !== 'stopEarly') {
        const answer = w.tv.answer;
        w.tv.answers = true;
        second = refused(page.sender.start({ quality: 'medium' }));
        await settle();
        w.tv.media[0].say('PLAYING');
        if (answer) answer();
      }
      await settle();
      if (then !== 'change' && wait.open) { wait.open(); await settle(); }
      const now = page.sender.now();
      out[then] = { opening, asked: n - 1, first: (await first).code, second: await second, stopped: page.posts.map((x) => x[0]).filter((u) => /stop$/.test(u)), ended: w.tv.ended, heard, now: now && [now.quality, now.state] };
    }
    return out;
  },
  // What waits at an episode's end outlives its page.
  async waits() {
    const out = {};
    const pages = (n) => ({ ['/watch/play/' + n]: { 'data-item': JSON.stringify({ rating_key: String(n), title: 'Glass Orchard', subtitle: 'S1 · E' + n }), 'data-next': JSON.stringify({ href: '/watch/play/' + (n + 1), label: 'S1 · E' + (n + 1) }), 'data-start-s': '0' } });
    let opened = 1;
    const ready = (page) => {
      page.pages = Object.assign({}, ...[102, 103, 104, 105, 106].map(pages));
      page.replies['/api/cast/stream'] = () => { opened += 1; return Promise.resolve({ stream_id: 'st' + opened, url: '/api/cast/t' + opened + '/index.m3u8', duration_s: 2000 }); };
      return page;
    };
    const atEnd = async (w, page) => { w.tv.media[0].say('IDLE', { idleReason: 'FINISHED' }); await settle(); return page; };
    const make = async () => {
      const w = world();
      const page = ready(await casting(w));
      page.play.keep({ quality: 'best', next: { rating_key: '102', label: 'S1 · E102' } });
      page.play.leave();
      await w.clock.advance(1000);
      return { w, page };
    };
    const look = (page) => { const n = page.sender.now(); return n && [n.state, n.upnext_in_s, n.still_in_s, n.rating_key, n.title]; };

    // To another page while it counts, and the next one begins there.
    let t = await make();
    await atEnd(t.w, t.page);
    await t.w.clock.advance(4000);
    t.page.close();
    let next = ready(await open(t.w));
    await t.w.clock.advance(500);
    const taken = look(next);
    const media = t.w.tv.media;
    await t.w.clock.advance(7000);
    t.w.tv.media[0].say('PLAYING');
    out.load = { taken, then: look(next), ended: t.w.tv.ended, posts: places(next).map((x) => x[0]).filter((x) => x !== 'progress'), auto: JSON.parse(t.w.storage[RECORD]).auto };

    // The receiver has cleared its list.
    t = await make();
    await atEnd(t.w, t.page);
    t.page.close();
    t.w.tv.media = [];
    next = ready(await open(t.w));
    await t.w.clock.advance(500);
    out.cleared = look(next);

    // A second tab, and back.
    t = await make();
    await atEnd(t.w, t.page);
    const second = ready(await open(t.w));
    await t.w.clock.advance(500);
    t.page.listeners.storage({ key: RECORD, newValue: t.w.storage[RECORD] });
    out.tab = { first: look(t.page), second: look(second), ended: t.w.tv.ended };
    t.page.listeners.visibilitychange();
    await t.w.clock.advance(500);
    second.listeners.storage({ key: RECORD, newValue: t.w.storage[RECORD] });
    out.back = { first: look(t.page), second: look(second), ended: t.w.tv.ended };
    await t.w.clock.advance(12000);
    out.back.loads = t.w.tv.loads.length;

    // Cancelled, still watching, and a count that ran out with no page.
    for (const kind of ['cancelled', 'still', 'old', 'asked']) {
      t = await make();
      if (kind === 'still' || kind === 'asked') await t.w.clock.advance(2 * 3600 * 1000);
      await atEnd(t.w, t.page);
      if (kind === 'cancelled') t.page.sender.cancel();
      t.page.close();
      if (kind === 'old') await t.w.clock.advance(120000);
      if (kind === 'asked') await t.w.clock.advance(700000);
      next = ready(await open(t.w));
      await t.w.clock.advance(1000);
      out[kind] = { now: look(next), ended: t.w.tv.ended, loads: t.w.tv.loads.length };
    }

    // The sitting is counted on across pages.
    t = await make();
    let page = t.page;
    for (let i = 0; i < 4; i++) {
      await atEnd(t.w, page);
      if (i === 3) break;
      await t.w.clock.advance(11000);
      t.w.tv.media[0].say('PLAYING');
      await t.w.clock.advance(1000);
      page.close();
      page = ready(await open(t.w));
      await t.w.clock.advance(1000);
    }
    out.sitting = look(page)[0];

    // It ended while no page was open.
    t = await make();
    t.page.close();
    t.w.tv.media[0].playerState = 'IDLE';
    t.w.tv.media[0].idleReason = 'FINISHED';
    next = ready(await open(t.w));
    await t.w.clock.advance(30000);
    out.away = { now: look(next), posts: places(next), ended: t.w.tv.ended };

    // Something else plays on the TV now.
    t = await make();
    await atEnd(t.w, t.page);
    t.page.close();
    t.w.tv.media = [new Media(t.w.tv, { media: { customData: { stream: 'someone' } }, currentTime: 0 })];
    next = await open(t.w);
    await t.w.clock.advance(1000);
    out.taken = { now: look(next), ended: t.w.tv.ended, record: RECORD in t.w.storage };

    // The receiver has cleared its list, and is heard of only after the question is over.
    t = await make();
    await t.w.clock.advance(2 * 3600 * 1000);
    await atEnd(t.w, t.page);
    t.page.close();
    t.w.tv.media = [];
    await t.w.clock.advance(700000);
    next = await open(t.w);
    await t.w.clock.advance(1000);
    out.askedSilent = { now: look(next), ended: t.w.tv.ended };

    // Or it plays somebody else's.
    t = await make();
    await atEnd(t.w, t.page);
    t.page.close();
    t.w.tv.media = [];
    next = ready(await open(t.w));
    await t.w.clock.advance(2000);
    const theirs = new Media(t.w.tv, { media: { customData: { stream: 'someone' } }, currentTime: 0 });
    t.w.tv.media = [theirs];
    next.context.session.emit('mediasession', { mediaSession: theirs });
    await t.w.clock.advance(12000);
    out.takenLate = { now: look(next), ended: t.w.tv.ended, loads: t.w.tv.loads.length };

    // The player's page is left at the end: while it counts, and while it does not.
    for (const kind of ['counts', 'waits', 'film']) {
      const w = world();
      const player = ready(await casting(w));
      if (kind !== 'film') player.play.keep({ quality: 'best', next: { rating_key: '102', label: 'S1 · E102' } });
      await w.clock.advance(1000);
      w.tv.media[0].say('IDLE', { idleReason: 'FINISHED' });
      if (kind === 'counts') player.play.counts(w.clock.now() + 10000);
      await w.clock.advance(4000);
      const open2 = JSON.parse(w.storage[RECORD]).wait;
      player.close();
      w.tv.media = [];
      const then = ready(await open(w));
      await w.clock.advance(500);
      const taken = look(then);
      await w.clock.advance(7000);
      out['left ' + kind] = { open: open2, taken, loads: w.tv.loads.length, ended: w.tv.ended, record: RECORD in w.storage };
    }

    // What waits is watched here, on a page that has it, and on one that could not join the TV.
    for (const joins of [true, false]) {
      t = await make();
      await atEnd(t.w, t.page);
      t.page.close();
      const here = ready(await open(t.w, { player: true, joins }));
      here.way.again('102');
      await t.w.clock.advance(1000);
      here.way.watched('103');
      const other = RECORD in t.w.storage;
      here.way.watched('102');
      out['watched ' + joins] = { other, record: RECORD in t.w.storage, now: look(here), ended: t.w.tv.ended };
    }

    // A start that is slow is one start, and a press on the first tab is heard by one that looks.
    t = await make();
    let asked = 0;
    t.page.replies['/api/cast/stream'] = () => { asked += 1; return new Promise(() => {}); };
    await atEnd(t.w, t.page);
    out.holds = t.page.sender.holds('101');
    await t.w.clock.advance(20000);
    out.slow = { asked, auto: JSON.parse(t.w.storage[RECORD]).auto };
    t = await make();
    await atEnd(t.w, t.page);
    const looking = await open(t.w, { joins: false });
    await t.w.clock.advance(1000);
    t.page.sender.cancel();
    const stored = JSON.parse(t.w.storage[RECORD]).wait;
    looking.context.resume();
    await t.w.clock.advance(1000);
    out.heard = { stored, now: look(looking).slice(0, 2) };

    // A player's page opens meanwhile.
    for (const key of ['101', '102', '999']) {
      t = await make();
      await atEnd(t.w, t.page);
      const player = ready(await open(t.w, { player: true }));
      const answer = player.way.again(key);
      t.page.listeners.storage({ key: RECORD, newValue: t.w.storage[RECORD] });
      await t.w.clock.advance(500);
      out['player ' + key] = { answer, first: t.page.sender.now() && look(t.page).slice(0, 2), here: look(player) && look(player).slice(0, 2), ended: t.w.tv.ended };
    }
    return out;
  },
  // Stop is pressed on a page that took the wait over; the server saves the end, or refuses.
  async stopsTakenOver() {
    const out = {};
    for (const kind of ['count', 'cancelled', 'still']) {
      for (const reply of ['saved', 'refused']) {
        const w = world();
        const page = await casting(w);
        page.play.keep({ quality: 'best', next: { rating_key: '102', label: 'S1 · E102' } });
        page.play.leave();
        await w.clock.advance(1000);
        if (kind === 'still') await w.clock.advance(2 * 3600 * 1000);
        w.tv.media[0].say('IDLE', { idleReason: 'FINISHED' });
        await settle();
        if (kind === 'cancelled') page.sender.cancel();
        page.close();
        const next = await open(w);
        if (reply === 'refused') next.replies['/api/watch/stream/st1/stop'] = { status: 502 };
        await w.clock.advance(500);
        const before = next.sender.now();
        const said = await next.sender.stop();
        out[kind + ' ' + reply] = { state: before && before.state, said: said.saved, at: said.position_s === before.position_s, ended: w.tv.ended, now: next.sender.now(), record: RECORD in w.storage };
      }
    }
    return out;
  },
  // A page that only looks, while the page that has it changes its stream or has just seen it end.
  async looksOnly() {
    const out = {};
    for (const kind of ['changing', 'idle', 'dead']) {
      const w = world();
      const page = await casting(w);
      page.play.keep({ quality: 'best' });
      page.play.leave();
      await w.clock.advance(1000);
      if (kind === 'changing') {
        page.replies['/api/cast/stream'] = () => new Promise(() => {});
        page.sender.start({ quality: 'low' });
        await settle();
      } else {
        w.tv.media[0].listeners = [];
        w.tv.media[0].say('IDLE', { idleReason: 'CANCELLED' });
      }
      if (kind === 'dead') await w.clock.advance(0);
      if (kind === 'dead') page.close();
      const other = await open(w);
      await w.clock.advance(4000);
      out[kind] = { now: !!other.sender.now(), ended: w.tv.ended, posts: places(other).map((x) => x[0]), record: RECORD in w.storage };
    }
    return out;
  },
  // A page was left as it changed its stream; the server takes the old one's saves, then ends it.
  async leftChangingInTime() {
    const out = {};
    for (const [name, first] of [['taken', null], ['outage', { status: 502 }]]) {
      const w = world();
      const page = await casting(w);
      page.play.keep({ quality: 'best' });
      page.play.leave();
      await w.clock.advance(1000);
      page.replies['/api/cast/stream'] = () => new Promise(() => {});
      page.sender.start({ quality: 'low' });
      await settle();
      page.close();
      const other = await open(w);
      other.replies['/api/watch/progress'] = first;
      await w.clock.advance(1000);
      let asked = 0;
      other.replies['/api/cast/stream'] = () => { asked += 1; return Promise.resolve({ stream_id: 'st9', url: '/api/cast/t9/index.m3u8', duration_s: 2000 }); };
      other.replies['/api/watch/progress'] = (body) => (body.stream_id === 'st1' ? Promise.reject({ status: 410, error: 'replaced' }) : Promise.resolve({}));
      await w.clock.advance(11000);
      out[name] = { asked, loads: w.tv.loads.length, ended: w.tv.ended };
    }
    return out;
  },
  // A page that is left as it puts another stream on the TV.
  async leftChanging() {
    const w = world();
    const page = await casting(w);
    page.play.keep({ quality: 'best', next: { rating_key: '102', label: 'x' } });
    page.play.leave();
    await w.clock.advance(1000);
    page.replies['/api/cast/stream'] = () => new Promise(() => {});
    page.sender.start({ quality: 'low' });
    await settle();
    page.close();
    const other = await open(w);
    const gone = (body) => (body.stream_id === 'st1' ? Promise.reject({ status: 410 }) : Promise.resolve({}));
    other.replies['/api/watch/progress'] = gone;
    const asked = [];
    other.replies['/api/cast/stream'] = (body) => { asked.push([body.rating_key, body.quality]); return Promise.resolve({ stream_id: 'st9', url: '/api/cast/t9/index.m3u8', duration_s: 2000 }); };
    await w.clock.advance(1000);
    w.tv.media[0].say('PLAYING');
    await w.clock.advance(1000);
    const now = other.sender.now();
    await w.clock.advance(11000);
    const going = !!other.sender.now();
    // Once: a stream that another start takes the place of later is over.
    other.replies['/api/watch/progress'] = { status: 410, error: 'replaced' };
    await w.clock.advance(11000);
    return { asked, now: now && [now.id, now.state, now.quality, now.next && now.next.rating_key], going, loads: w.tv.loads.length, after: other.sender.now(), ended: w.tv.ended };
  },
  async sdkFails() {
    const w = world();
    const page = await casting(w);
    page.play.leave();
    await w.clock.advance(3000);
    page.posts.length = 0;
    const boom = () => { throw new Error('boom'); };
    const ms = w.tv.media[0];
    ms.getEstimatedTime = boom;
    w.tv.hangs = true;
    page.sender.toggle();
    await settle();
    const now = page.sender.now();
    ms.removeUpdateListener = boom;
    page.context.session.removeEventListener = boom;
    const end = page.context.session.endSession;
    page.context.session.endSession = (stop) => { end.call(page.context.session, stop); boom(); };
    const said = await page.sender.stop();
    return { now: now && [now.position_s, now.paused], calls: w.tv.calls, said, ended: w.tv.ended, after: page.sender.now(), record: RECORD in w.storage };
  },
  async holds() {
    const w = world();
    const first = await casting(w);
    const out = { follows: [first.sender.holds('101'), first.sender.holds('102')] };
    const other = await open(w, { player: true });
    out.elsewhere = [other.sender.holds('101'), other.sender.holds(102)];
    first.close();
    out.left = other.sender.holds('101');
    const missed = await open(w, { joins: false });
    await w.clock.advance(11000);
    out.notFound = missed.sender.holds('101');
    missed.close();
    const keeper = await open(w);
    out.early = keeper.sender.holds('101');
    await w.clock.advance(1000);
    out.keeps = keeper.sender.holds('101');
    out.seen = other.sender.holds('101');
    keeper.ctx.document.hidden = true;
    await w.clock.advance(1000);
    const crashed = JSON.parse(w.storage[RECORD]);
    w.storage[RECORD] = JSON.stringify(Object.assign(crashed, { beat: w.clock.now() - 91000 }));
    out.crashed = other.sender.holds('101');
    return out;
  },
  async otherTwice() {
    const w = world();
    const page = await casting(w);
    page.play.keep({ quality: 'best' });
    page.play.leave();
    const answers = [];
    page.replies['/api/cast/stream'] = (body) => new Promise((resolve) => answers.push(() => resolve({ stream_id: 'q-' + body.quality, url: '/api/cast/' + body.quality + '/index.m3u8', duration_s: 10 })));
    const one = refused(page.sender.start({ quality: 'low' }));
    await settle();
    const two = refused(page.sender.start({ quality: 'medium' }));
    await settle();
    answers[1]();
    await settle();
    page.posts.length = 0;
    answers[0]();
    await settle();
    // The first stream's place is not saved while another is on its way.
    return { one: await one, two: await two, loads: w.tv.loads.slice(1).map((l) => l.url.split('/')[5]), stopped: page.posts.map((x) => x[0]), id: page.sender.now().id };
  },
  async savesMeanwhile() {
    const w = world();
    const page = await casting(w);
    page.play.keep({ quality: 'best' });
    page.play.leave();
    await w.clock.advance(1000);
    // One save is on its way as the change begins, and finds the old stream gone.
    let late;
    page.replies['/api/watch/progress'] = () => new Promise((_, reject) => { late = () => reject({ status: 410 }); });
    await w.clock.advance(10000);
    page.posts.length = 0;
    page.replies['/api/cast/stream'] = () => new Promise(() => {});
    const heard = [];
    page.sender.on(() => heard.push((page.sender.now() || {}).state));
    page.sender.start({ quality: 'low' });
    const told = heard.slice();
    late();
    await w.clock.advance(15000);
    const quiet = page.posts.map((x) => x[0]);
    w.tv.media[0].say('IDLE', { idleReason: 'ERROR' });
    await w.clock.advance(30000);
    return { told, quiet, posts: page.posts.map((x) => x[0]), state: page.sender.now().state, ended: w.tv.ended };
  },
  // The end of an episode with no player open.
  async upnext() {
    const out = {};
    const episode = (n, next) => ({ 'data-item': JSON.stringify({ rating_key: String(n), title: 'Glass Orchard', subtitle: 'S1 · E' + n }), 'data-next': JSON.stringify(next ? { href: '/watch/play/' + next, label: 'S1 · E' + next } : null), 'data-start-s': '0' });
    const make = async (autoplay, next = true) => {
      const w = world();
      if (autoplay === false) w.storage['mediaman.watch.autoplay'] = 'false';
      const page = await casting(w);
      page.play.keep({ quality: 'best', next: next ? { rating_key: '102', label: 'S1 · E102' } : null });
      page.play.leave();
      page.pages = {};
      for (let n = 102; n < 110; n++) page.pages['/watch/play/' + n] = episode(n, n + 1);
      let i = 1;
      page.replies['/api/cast/stream'] = () => { i += 1; return Promise.resolve({ stream_id: 'st' + i, url: '/api/cast/ticket' + i + '/index.m3u8', duration_s: 2000 }); };
      await w.clock.advance(1000);
      page.posts.length = 0;
      return { w, page, end: async () => { w.tv.media[0].say('IDLE', { idleReason: 'FINISHED' }); await settle(); } };
    };
    const look = (page) => { const n = page.sender.now(); return n && [n.state, n.upnext_in_s, n.still_in_s, n.rating_key]; };

    let t = await make();
    await t.end();
    const counted = look(t.page);
    const stopped = places(t.page);
    await t.w.clock.advance(6000);
    const later = look(t.page);
    const record = JSON.parse(t.w.storage[RECORD]).stream;
    await t.w.clock.advance(5000);
    t.w.tv.media[0].say('PLAYING');
    out.counted = { counted, stopped, later, record, then: look(t.page), ended: t.w.tv.ended, streams: places(t.page).length };

    // The moment the count runs out, the next episode's stream is asked for: no press to settle.
    t = await make();
    await t.end();
    out.askedAfter = null;
    for (let ms = 100; ms <= 11000 && out.askedAfter === null; ms += 100) {
      await t.w.clock.advance(100);
      if (t.page.posts.some(([url]) => url === '/api/cast/stream')) out.askedAfter = ms;
    }

    t = await make();
    await t.end();
    t.page.sender.cancel();
    const cancelled = look(t.page);
    await t.w.clock.advance(60000);
    out.cancelled = { cancelled, still: look(t.page), loads: t.w.tv.loads.length };
    t.page.sender.start({ next: true });
    await t.w.clock.advance(300);
    out.cancelled.pressed = t.w.tv.loads.length;

    t = await make();
    t.page.play.keep({ quality: 'best', next: { rating_key: '103', label: 'S1 · E103', missing: 'Episode 102 isn’t here.' } });
    await t.end();
    await t.w.clock.advance(60000);
    out.gap = { now: look(t.page), loads: t.w.tv.loads.length };

    t = await make();
    await t.end();
    t.page.sender.pause();
    await t.w.clock.advance(60000);
    out.paused = { now: look(t.page), loads: t.w.tv.loads.length };

    // Nothing here later, and an episode missing: as the player kept it, and as the next one's page says.
    const said = 'Episode 102 isn’t here.';
    t = await make(true, false);
    t.page.play.keep({ quality: 'best', next: null, missing: said });
    await t.end();
    out.gapAtEnd = [t.page.sender.over().reason, t.page.sender.over().missing];

    t = await make();
    t.page.pages = { '/watch/play/102': { 'data-item': JSON.stringify({ rating_key: '102', title: 'Glass Orchard', subtitle: 'S1 · E102' }), 'data-missing': said, 'data-start-s': '0' } };
    const going = t.page.sender.start({ next: true });
    await t.w.clock.advance(3000);
    await going;
    const next = t.w.tv.media[t.w.tv.media.length - 1];
    next.say('PLAYING');
    next.say('IDLE', { idleReason: 'FINISHED' });
    await settle();
    out.gapAfter = [t.page.sender.over().reason, t.page.sender.over().missing];

    t = await make(false);
    await t.end();
    await t.w.clock.advance(30000);
    out.off = look(t.page);
    out.stop = { said: await t.page.sender.stop(), posts: places(t.page), ended: t.w.tv.ended };

    t = await make(true, false);
    await t.end();
    out.film = { now: look(t.page), over: t.page.sender.over().reason, posts: places(t.page), ended: t.w.tv.ended };

    t = await make();
    const shown = [];
    for (let i = 0; i < 4; i++) {
      await t.end();
      shown.push(look(t.page)[0]);
      await t.w.clock.advance(11000);
      if (i < 3) t.w.tv.media[0].say('PLAYING');
    }
    const asked = look(t.page);
    await t.w.clock.advance(600000);
    out.asked = { shown, asked: asked.slice(0, 2), in: asked[2], stops: places(t.page).filter((x) => /stop$/.test(x[0])).length, loads: t.w.tv.loads.length, over: t.page.sender.over().reason, ended: t.w.tv.ended, record: RECORD in t.w.storage };

    t = await make();
    for (let i = 0; i < 4; i++) {
      await t.end();
      if (i === 3) break;
      await t.w.clock.advance(11000);
      t.w.tv.media[0].say('PLAYING');
      if (i === 1) t.page.sender.setVolume(0.2);
    }
    out.signs = look(t.page)[0];

    t = await make();
    await t.w.clock.advance(2 * 3600 * 1000);
    await t.end();
    out.long = look(t.page)[0];
    t = await make(false);
    await t.w.clock.advance(2 * 3600 * 1000);
    await t.end();
    out.longOff = look(t.page)[0];

    t = await make();
    t.page.pages = {};
    await t.end();
    await t.w.clock.advance(12000);
    out.failed = { now: look(t.page), ended: t.w.tv.ended };
    return out;
  },
  // Where the person skips intros and credits by themselves, with no player open.
  async skips() {
    const markers = [
      { kind: 'intro', start_s: 100, end_s: 200, final: false },
      { kind: 'credits', start_s: 2400, end_s: 2450, final: false },
      { kind: 'credits', start_s: 2700, end_s: 3000, final: true },
    ];
    const make = async (autoSkip) => {
      const w = world();
      const page = await casting(w);
      page.play.keep({ quality: 'best', next: null, auto_skip: autoSkip, markers: JSON.parse(JSON.stringify(markers)) });
      page.play.leave();
      await w.clock.advance(1000);
      return { w, page, at: async (s) => { w.tv.media[0].say('PLAYING', { currentTime: s }); await settle(); } };
    };
    const look = (t) => t.page.sender.now().skip_in_s;
    const seeks = (t) => t.w.tv.calls.filter((c) => /^seek/.test(c));
    const out = {};

    let t = await make(true);
    await t.at(100);
    await t.w.clock.advance(1000);
    out.intro = look(t);
    await t.w.clock.advance(2000);
    out.later = look(t);
    t.w.tv.media[0].say('PAUSED');
    await t.w.clock.advance(20000);
    out.paused = [look(t), seeks(t)];
    t.w.tv.media[0].say('PLAYING');
    await t.w.clock.advance(3000);
    out.skipped = [seeks(t), look(t)];
    await t.at(2400);
    await t.w.clock.advance(1000);
    out.credits = look(t);
    t.page.sender.keepSkip();
    await t.w.clock.advance(10000);
    out.kept = [look(t), seeks(t).length];
    await t.at(2700);
    await t.w.clock.advance(1000);
    out.last = look(t);

    t = await make(false);
    await t.at(100);
    await t.w.clock.advance(8000);
    out.off = [look(t), seeks(t)];
    return out;
  },
  // The player's page of another title leaves the play to the script.
  async left() {
    const w = world();
    (await casting(w)).close();
    const page = await open(w, { player: true });
    const found = await page.way.again();
    const before = page.posts.length;
    found.play.leave();
    await w.clock.advance(12000);
    return { key: found.stream.rating_key, before, saves: places(page), ended: w.tv.ended };
  },
  // Another title takes the TV from one the script kept.
  async replaces() {
    const w = world();
    (await casting(w)).close();
    const page = await open(w, { player: true });
    (await page.way.again()).play.leave();
    await w.clock.advance(1000);
    const next = { rating_key: '7', title: 'Locks', subtitle: '2024' };
    const play = await page.way.start({ title: next, open: () => Promise.resolve(stream(9, { title: next })) });
    await settle();
    return { pickers: page.asked, stop: page.posts.pop(), ended: w.tv.ended, title: w.tv.loads.pop().title, name: play.name, key: JSON.parse(w.storage[RECORD]).key };
  },
  // Played again from its start, and left before it plays there.
  async leftAnew() {
    const out = {};
    const leave = async (name, change, player) => {
      const w = world();
      const first = await casting(w, { position_s: 2990 });
      first.play.keep({ quality: 'auto', played_s: 2500 });
      await first.play.load(stream(2, { position_s: 0, saved_s: 3000 }));
      change(w.tv.media[0], w);
      await settle();
      first.close();
      const page = await open(w, { player });
      const found = player ? page.way.again() : null;
      await w.clock.advance(5000);
      out[name] = { posts: places(page), saved: found ? (await found).stream.saved_s : undefined };
      return { w, page };
    };
    const { w, page } = await leave('waits', () => {});
    w.tv.media[0].say('PLAYING');
    await w.clock.advance(12000);
    out.played = places(page).pop();
    // A TV that names nothing may play on yet, so a refused start is one it says failed.
    await leave('refused', (m) => { m.playerState = 'IDLE'; m.idleReason = 'ERROR'; });
    await leave('plays', (m) => m.say('PLAYING'));
    await leave('player', () => {}, true);
    // Played and paused with the TV's own remote while no page is open, or paused where it starts.
    for (const [name, at] of [['moved', 1200], ['still', 1]]) {
      // No page is told.
      const pause = (m) => { m.currentTime = at; m.playerState = 'PAUSED'; };
      const { page: later } = await leave(name, pause);
      await later.sender.stop();
      out[name].last = places(later).pop();
      await leave(name + 'Player', pause, true);
    }
    const other = await leave('changed', () => {});
    await other.page.sender.start({ quality: 'low' });
    other.page.sender.stop();
    out.changed = places(other.page).pop();
    return out;
  },
  async finishedAway() {
    const w = world();
    (await casting(w)).close();
    w.tv.media[0].playerState = 'IDLE';
    w.tv.media[0].idleReason = 'FINISHED';
    const page = await open(w);
    await w.clock.advance(1000);
    return { posts: places(page), record: RECORD in w.storage };
  },
};

/* A title plays on the TV, begun by a player's page that is left: the record of it stays. */
async function leftPlaying() {
  const w = world();
  (await casting(w)).close();
  return w;
}
const followed = (page) => !!page.sender.now();

// A page whose address opens the panel, and a title on a TV.
scenarios.panelLoaded = async () => {
  const w = await leftPlaying();
  const page = await open(w, { panel: true, opens: true, running: true });
  const early = page.scripts.length;
  await page.ran();
  page.listeners.visibilitychange();
  page.listeners.storage({ key: RECORD, newValue: w.storage[RECORD] });
  await w.clock.advance(30000);
  const open_ = { scripts: page.scripts.length, followed: followed(page), record: RECORD in w.storage };
  await page.panel(false);
  await w.clock.advance(1000);
  return { early, open: open_, shut: { scripts: page.scripts, followed: followed(page) } };
};

// The page's scripts have not all run: the panel may be about to open.
scenarios.panelNotYet = async () => {
  const w = await leftPlaying();
  const page = await open(w, { panel: true, running: true });
  const before = page.scripts.length;
  await page.ran();
  await w.clock.advance(1000);
  return { before, after: page.scripts.length, followed: followed(page) };
};

// Play on asked to look while the panel is open: nothing fails, and it looks once the panel is shut.
scenarios.panelLooks = async () => {
  const w = world();
  const page = await open(w, { panel: true, opens: true });
  page.way.look();
  await w.clock.advance(60000);
  const open_ = { scripts: page.scripts.length, trouble: page.way.trouble() };
  await page.panel(false);
  return { open: open_, shut: { scripts: page.scripts, there: page.way.available() } };
};

// The panel is shut with a password, a key shown as text, a code and a note left in it.
scenarios.panelFields = async () => {
  const page = await open(world(), { panel: true });
  page.fields = [['password', 'hunter2 hunter2'], ['text', 'abc123'], ['text', '123456'], ['textarea', 'a key'], ['checkbox', 'on'], ['radio', 'viewer'],
    ['password', 'a sheet key', '.gl-veil'], ['search', 'dune', '.watch-search']]
    .map(([type, value, where]) => ({ type, value, in: where }));
  const shut = page.fields.map((f) => f.value);
  page.way.look();
  await settle();
  return { shut, held: page.held };
};

// Whether the page says Google's script has been on it: before it is asked for, and after it comes or not.
scenarios.added = async () => {
  const out = {};
  for (const sdk of ['good', 'blocked', 'refuses']) {
    const page = await open(world(), { panel: true, sdk });
    const before = page.sender.touched();
    page.way.look();
    await settle();
    out[sdk] = [before, page.sender.touched(), page.way.available()];
  }
  return out;
};

// A password is asked for: left standing by the panel that is shut, or on a page with none.
scenarios.passwordAsked = async () => {
  const out = {};
  for (const [name, panel] of [['panelLeft', true], ['noPanel', false]]) {
    const w = await leftPlaying();
    const page = await open(w, { panel, opens: panel, asking: true });
    if (panel) await page.panel(false);
    page.listeners.visibilitychange();
    await w.clock.advance(30000);
    const stands = page.scripts.length;
    page.asking = false;
    await w.clock.advance(2000);
    out[name] = { stands, gone: page.scripts.length, followed: followed(page) };
  }
  return out;
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)), (err) => { console.error(err); process.exit(1); });
