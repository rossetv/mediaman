// Runs the real tv-remote.js on its own template against the fake DOM, a TV that lives in this
// file and a clock that is stepped by hand, and prints one scenario's outcome as JSON.
// Usage: node tv_remote_harness.js <scenario>   (the rendered template on stdin)
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, click, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const TEMPLATE = fs.readFileSync(0, 'utf8');
const VOID = ['img', 'input', 'use', 'path', 'rect'];

function parse(doc, html, into) {
  const stack = [into];
  const re = /<!--[\s\S]*?-->|<\/([a-z0-9]+)>|<([a-z0-9]+)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/gi;
  let hit;
  while ((hit = re.exec(html))) {
    const top = stack[stack.length - 1];
    if (hit[1]) stack.pop();
    else if (hit[2]) {
      const el = doc.createElement(hit[2]);
      for (const [, k, v] of hit[3].matchAll(/([\w-]+)(?:="([^"]*)")?/g)) el.setAttribute(k, v || '');
      // Of an HTML element alone the property is the attribute; on an SVG one it does nothing.
      if (!['svg', 'use'].includes(hit[2])) {
        Object.defineProperty(el, 'hidden', { get: () => el.hasAttribute('hidden'), set: (on) => el.toggleAttribute('hidden', on) });
      }
      el.style.setProperty = (k, v) => { if (k === '--kbd') el.style[k] = v; };
      top.appendChild(el);
      if (!hit[4] && !VOID.includes(hit[2])) stack.push(el);
    } else if (hit[5] && hit[5].trim()) top.appendChild(doc.createTextNode(hit[5]));
  }
}

function aPlay(more) {
  return {
    play_id: 'p1', state: 'playing', title: 'Glass Orchard', year: 2022, season: 1, episode: 4,
    episode_title: 'The Grafting Knife', duration_s: 2880, markers: [], chapters: [], next: null,
    upnext_in_s: null, still_in_s: null, still_since_s: null, error: null, rating_key: '9001',
    position_s: 1200, quality: 'auto', subtitle_tracks: [{ id: '11', label: 'English' }], subtitle: null, ...more,
  };
}
function aTv(more) {
  return { id: 7, name: 'Living room', on: true, lost_s: null, acked: 0, volume: 0.4, muted: false, can_volume: true, play: aPlay(), last: null, ...more };
}

const AUDIO = [{ id: '61', label: 'English', language: 'en', language_name: 'English', channels: 6 }, { id: '62', label: 'Deutsch', language: 'de', language_name: 'Deutsch', channels: 2 }];

async function tracksOn(p) {
  await p.open();
  await p.openTracks();
  const label = p.$('[data-av-btn]').textContent;
  const foot = p.$('.player-av-foot').textContent;
  await p.press('[data-audio="62"]');
  await p.pass(400);
  return {
    label, foot,
    kept: p.api.calls.filter((c) => c.method !== 'GET' && /\/api\/watch\/tracks\//.test(c.url)).map((c) => [c.method, c.url, c.body]),
    sent: p.sent(), did: p.cast.did, toasts: p.toasts,
    order: p.api.calls.filter((c) => c.method !== 'GET').map((c) => c.method + ' ' + (/\/commands$/.test(c.url) ? 'command' : /\/api\/watch\/tracks\//.test(c.url) ? 'kept' : c.url)),
  };
}

function aCast(more) {
  return {
    id: 's1', name: 'Den', rating_key: '9001', title: 'Glass Orchard', subtitle: 'S1 · E4 — The Grafting Knife',
    season: 1, episode: 4, episode_title: 'The Grafting Knife', position_s: 1200, duration_s: 2880, paused: false, lost: false,
    state: 'playing', volume: 0.4, muted: false, can_volume: true, markers: [], chapters: [], quality: 'auto', subtitle_id: 'off',
    subtitle_tracks: [], next: null, upnext_in_s: null, still_in_s: null, ...more,
  };
}

async function page(opts = {}) {
  const doc = makeDocument();
  if (opts.player) parse(doc, '<div id="player"></div>', doc.body);
  parse(doc, TEMPLATE, doc.body);
  doc.hidden = false;
  let clock = 1e12;
  let timers = [];
  let ids = 0;
  const api = { tvs: [aTv()], calls: [], fail: null, commandId: 0, hold: null, answer: null, ...opts };
  class APIError extends Error {
    constructor(error, status, data) { super(error); this.error = error; this.status = status; this.data = data || {}; }
  }
  // As api.js builds one: code, message, status, issues, body.
  class RealAPIError extends Error {
    constructor(error, message, status, issues, data) { super(message); this.error = error; this.status = status; this.data = data || {}; }
  }
  const copy = (x) => JSON.parse(JSON.stringify(x));
  // The server's answer to a read, as fetch gives it; `api.away` is the page a read is sent on to.
  async function answer(url, o) {
    if (api.away) {
      api.calls.push({ method: 'GET', url, at: clock });
      return { ok: true, status: 200, redirected: true, url: 'http://testserver' + api.away, json: async () => { throw new SyntaxError('html'); } };
    }
    if (api.reject) throw api.reject;
    try {
      const data = await call('GET', url, null, o);
      return { ok: true, status: 200, redirected: false, url: 'http://testserver' + url, json: async () => data };
    } catch (err) {
      if (!(err instanceof APIError)) throw err;
      return { ok: false, status: err.status, redirected: false, url: 'http://testserver' + url, json: async () => ({ error: err.error, ...err.data }) };
    }
  }
  async function call(method, url, body, o) {
    api.calls.push({ method, url, body: body && copy(body), at: clock });
    if (api.hang) {
      await new Promise((_r, no) => {
        if (o && o.signal) o.signal.addEventListener('abort', () => no(Object.assign(new Error('aborted'), { name: 'AbortError' })));
      });
    }
    // What api.js makes of an answer whose body is cut off.
    if (api.empty) return {};
    if (url === '/api/account/playback') {
      if (api.loudHold) await new Promise((r) => { api.loudHold.push(r); });
      if (api.loudFail) throw new APIError('server_error', 500);
      return {};
    }
    if (api.fail) throw new APIError(...api.fail);
    if (method === 'POST' && api.hold) await new Promise((r) => { api.hold.push(r); });
    if (url.split('?')[0] === '/api/tvs') return { tvs: copy(api.tvs) };
    // A choice of tracks, kept: what then plays for the person.
    if (/^\/api\/watch\/tracks\//.test(url)) {
      // `keptFails` reads of it fail before one is answered.
      if (method === 'GET' && api.keptFails > 0) { api.keptFails -= 1; throw new APIError('server_error', 500); }
      if (method === 'GET') return { remembered: false, ...api.kept };
      return { audio: (body && body.audio) || null, subtitle: body && body.subtitle !== 'off' ? (body && body.subtitle) || null : null, remembered: method !== 'DELETE', ...api.plays };
    }
    if (url.startsWith('/api/watch/another-copy/')) {
      if (method === 'GET') return { on_its_way: !!api.copyComing, tried: !!api.copyTried };
      if (api.copyHold) await new Promise((r) => { api.copyHold.push(r); });
      const status = { network_error: 0, rate_limited: 429, no_other_copy: 404, not_in_arr: 404, not_set_up: 503 }[api.copyRefused];
      if (api.copyRefused) throw new APIError(api.copyRefused, status === undefined ? 409 : status, api.copyData);
      return { asked: 1 };
    }
    if (/^\/api\/(cast|watch)\//.test(url)) return { stream_id: 'c1', url: '/c1' };
    const tv = api.tvs.find((t) => url.startsWith('/api/tvs/' + t.id) && !(api.goneIds || []).includes(t.id));
    if (!tv) throw new APIError(api.gone ? api.gone.reason : 'not_found', api.gone ? 410 : 404, (api.gone && api.gone.data) || { last: api.gone && api.gone.last });
    if (method === 'GET') return { tv: copy(tv) };
    if (api.refuse) throw new APIError(api.refuse, 409, api.refusal);
    // Refusals for the next commands, one each, as a TV changing streams gives them.
    if (method === 'POST' && api.refuseNext && api.refuseNext.length) {
      const why = api.refuseNext.shift();
      if (api.then) api.then();
      throw new APIError(why, 409);
    }
    if (opts.sheet && /\/play$/.test(url)) {
      // As it begins there, it ends on the TV it was on.
      if (api.gives) Object.assign(api.tvs[0], { play: null, last: { ...aPlay(), reason: 'moved' } });
      tv.play = aPlay({ play_id: 'p8', state: 'starting' });
      return { tv: copy(tv) };
    }
    // A title started as any is: it plays from where it is asked to.
    if (/\/play$/.test(url)) {
      api.plays = (api.plays || 0) + 1;
      tv.play = aPlay({ play_id: 'started' + api.plays, rating_key: body.rating_key, position_s: body.position_s || 0, state: 'starting' });
      tv.last = null;
      return { tv: copy(tv) };
    }
    // A TV's Search takes a phone's words only while it asks for them.
    if (/\/search$/.test(url)) {
      if (!tv.search_asked) throw new APIError('not_asked', 409);
      tv.search_text = body.text;
      return { ok: true };
    }
    // A play that already levels as asked is not started again: the answer has no command.
    if (body.kind === 'loud' && api.alreadyLevels) {
      tv.play = { ...tv.play, reduce_loud: body.reduce_loud };
      return { id: null, tv: copy(tv) };
    }
    const id = ++api.commandId;
    // The next episode is a new play, unless the TV is made to keep the old one.
    if (body.kind === 'next' && tv.play && !api.keepsPlay) tv.play = aPlay({ ...tv.play, play_id: 'next' + id, rating_key: '9002', position_s: 0 });
    if (opts.sheet && body.kind === 'stop' && !tv.play) throw new APIError('not_playing', 409);
    if (body.kind === 'stop') {
      tv.last = { ...tv.play, reason: 'stopped' };
      tv.play = null;
    }
    return { id, tv: copy(tv) };
  }
  const toasts = [];
  const undos = []; // the Undo of each toast that offers one
  const actionLabels = []; // the label of each toast's action
  const toastKinds = []; // the variant of each toast
  const confirms = []; // what each question asked
  const pageState = {};
  // Whether each toast was said over the remote, which places it under the remote's title.
  const overRemote = [];
  // A step is made later, as a browser makes it.
  const history = {
    entries: [opts.state ? { ...opts.state } : { mm: { id: 'a' } }], index: 0,
    get state() { return history.entries[history.index]; },
    pushState(s) { history.entries.splice(history.index + 1); history.entries.push(copy(s)); history.index += 1; },
    replaceState(s) { history.entries[history.index] = copy(s); },
    go(by) {
      timers.push({ id: ++ids, at: clock + 5, fn() {
        if (by < 0 && history.index + by < 0 || history.index + by >= history.entries.length) return;
        history.index += by;
        let heard = true;
        win.listeners.popstate({ stopImmediatePropagation() { heard = false; } });
        if (heard) heardByPage.push(history.index);
      } });
    },
  };
  if (opts.reloadedAt) { history.entries.push(opts.reloadedAt); history.index = 1; }
  const heardByPage = [];
  const session = {};
  // The first remote ever opened says that the TV carries on; a page is one that has (`fresh`: not).
  const local = opts.fresh ? {} : { 'mm.tv.hinted': '1' };
  const win = {
    listeners: {}, history,
    location: { href: '', pathname: opts.pathname || '/watch', search: '?q=1', hash: '', replace(to) { history.entries[history.index] = null; win.location.href = to; } }, innerWidth: 1000, innerHeight: 800, navigator: { onLine: true },
    visualViewport: { height: 800, offsetTop: 0, listeners: {}, addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); } },
    sessionStorage: { getItem: (k) => session[k] || null, setItem: (k, v) => { session[k] = v; } },
    localStorage: { getItem: (k) => local[k] || null, setItem: (k, v) => { local[k] = v; }, removeItem: (k) => { delete local[k]; } },
    matchMedia: (q) => ({ matches: (!!opts.still && /reduced-motion/.test(q)) || (!!opts.mouse && /hover: hover/.test(q)) || (!!opts.coarse && /pointer: coarse/.test(q)) }),
    addEventListener(t, fn) { win.listeners[t] = fn; },
    UIFeedback: {
      toast: (t, o) => {
        toasts.push(t);
        toastKinds.push((o && o.variant) || 'info');
        overRemote.push(doc.documentElement.classList.contains('has-tv-rem'));
        if (o && o.action) { undos.push(o.action.onClick); actionLabels.push(o.action.label); }
      },
      error: (t) => toasts.push('! ' + t),
      confirm: (o) => {
        confirms.push(o);
        if (pageState.onConfirm) pageState.onConfirm();
        if (!pageState.confirmHeld) return Promise.resolve(pageState.confirmAnswer !== false);
        return new Promise((r) => { pageState.answer = r; });
      },
      dismissConfirm: () => { const was = !!pageState.answer; if (was) { pageState.answer(false); pageState.answer = null; } pageState.dismissed = (pageState.dismissed || 0) + 1; return was; },
    },
    ModalA11y: { register() {}, onOpened() {}, onClosed() {} },
    MM: { api: { APIError: RealAPIError, get: (u, o) => call('GET', u, null, o), post: (u, b) => call('POST', u, b), put: (u, b) => call('PUT', u, b), delete: (u) => call('DELETE', u, null), messageOf: (e, f) => f } },
  };
  // What cast-sender.js tells and does; the tab that follows the play is another with `away`.
  const cast = { now: null, over: null, did: [], away: false, saved: true, hold: null, refuse: null, change() {}, ...opts.cast };
  // It goes by itself.
  cast.end = (reason) => { cast.over = { ...cast.now, reason }; cast.now = null; cast.change(cast.over); };
  if (opts.cast) {
    const note = (...what) => { cast.did.push(what.length > 1 ? what : what[0]); };
    const paused = (on) => { if (cast.now.paused === on) return; note(on ? 'pause' : 'play'); Object.assign(cast.now, { paused: on, state: on ? 'paused' : 'playing' }); cast.change(null); };
    win.MM.castSender = {
      now: () => cast.now && { ...cast.now },
      over: () => cast.over,
      on(fn) { cast.change = fn; },
      play: () => paused(false),
      pause: () => paused(true),
      seek(s) { note('seek', Math.round(s)); cast.now.position_s = s; },
      setVolume(v) { note('volume', v); cast.now.volume = v; },
      setMuted(m) { note('mute', m); cast.now.muted = m; },
      cancel() { note('cancel'); cast.now.upnext_in_s = null; cast.change(null); },
      keepSkip() { note('keepSkip'); cast.now.skip_in_s = null; cast.change(null); },
      async start(what) {
        note('start', what);
        if (cast.hold) await cast.hold;
        if (cast.refuse) throw Object.assign(new Error(cast.refuse), { code: cast.refuse });
        Object.assign(cast.now, what.quality ? { quality: what.quality } : what.subtitle ? { subtitle_id: what.subtitle } : { id: 's2', episode: 5, state: 'playing', position_s: 0 });
      },
      async stop() {
        note('stop');
        const at = cast.now.position_s;
        cast.now = null;
        cast.change(null);
        if (cast.hold) await cast.hold;
        return { position_s: at, saved: cast.saved };
      },
      holds: () => cast.away,
    };
  }
  const $ = (sel) => doc.querySelector(sel);
  const pages = [];
  if (opts.sheet) {
    const create = doc.createElement;
    doc.createElement = (tag) => {
      const el = create(tag);
      if (tag === 'dialog') {
        el.showModal = () => { el.open = true; };
        el.close = () => { el.open = false; };
      }
      return el;
    };
    let href = '';
    Object.defineProperty(win.location, 'href', { get: () => href, set: (to) => { href = to; api.calls.push({ method: 'GO', url: to }); } });
    win.removeEventListener = () => {};
    win.crypto = { getRandomValues: (a) => a };
  }
  const ctx = vm.createContext({
    fetch: (url, o) => (/^\/api\/(tvs|watch\/tracks\/|watch\/another-copy\/)/.test(url) ? answer(url, o) : new Promise((yes) => pages.push(() => yes({ text: async () => '' })))),
    URL,
    DOMParser: class { parseFromString() { return { getElementById: () => ({ getAttribute: (k) => ({ 'data-item': '{"title":"Glass Orchard"}' }[k] || null) }) }; } },
    window: win, document: doc, AbortController,
    Date: class extends Date { constructor(...a) { super(...(a.length ? a : [clock])); } static now() { return clock; } },
    setTimeout: (fn, ms) => { timers.push({ id: ++ids, at: clock + ms, fn }); return ids; },
    clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
    clearInterval: (id) => { timers = timers.filter((t) => t.id !== id); },
    setInterval: (fn, ms) => { timers.push({ id: ++ids, at: clock + ms, fn, every: ms }); return ids; },
  });
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/another-copy.js'), 'utf8'), ctx);
  const seek = $('[data-seek]');
  seek.getBoundingClientRect = () => ({ left: 0, right: 1000, width: 1000, top: 0, bottom: 44 });
  seek.setPointerCapture = () => {};
  if (opts.sheet) vm.runInContext(fs.readFileSync(path.join(JS, 'watch/play-on.js'), 'utf8'), ctx);
  // Reads go through the real api.js over the fake fetch, as on the page.
  const apiWin = { location: { origin: 'http://testserver', href: 'http://testserver/watch', pathname: '/watch', search: '', hash: '' }, URL, console };
  apiWin.window = apiWin;
  apiWin.fetch = (url, o) => ctx.fetch(url, o);
  // Leaving, asking and its wait are the page's own.
  Object.defineProperty(apiWin.location, 'href', { get: () => 'http://testserver/watch', set: (to) => { win.location.href = to; } });
  Object.assign(apiWin, { UIFeedback: win.UIFeedback, setTimeout: ctx.setTimeout, clearTimeout: ctx.clearTimeout, addEventListener() {}, removeEventListener() {} });
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'core/api.js'), 'utf8'), apiWin);
  apiWin.MM.api.hasUnsavedChanges = () => !!(win.MM.api.hasUnsavedChanges && win.MM.api.hasUnsavedChanges());
  win.MM.api.get = apiWin.MM.api.get;
  win.MM.api.APIError = apiWin.MM.api.APIError;
  // The sign-in address is built from the page's own place.
  const pageApi = { location: win.location, URL, console };
  pageApi.window = pageApi;
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'core/api.js'), 'utf8'), pageApi);
  win.MM.api.loginUrl = pageApi.MM.api.loginUrl;
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/tracks.js'), 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'tv-remote.js'), 'utf8'), ctx);
  await settle();
  const p = {
    $, doc, win, api, pages, toasts, undos, overRemote, history, heardByPage, cast, confirms, actionLabels, toastKinds,
    set confirmAnswer(yes) { pageState.confirmAnswer = yes; },
    pageState,
    async step(by) { history.go(by); await p.pass(20); },
    trail: () => ({ at: history.index, entries: history.entries.length, open: p.isOpen(), menu: p.seen('[data-po]') }),
    seen: (sel) => !p.$(sel).hidden && !p.$(sel).classList.contains('is-leaving'),
    async pass(ms) {
      const end = clock + ms;
      for (;;) {
        const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0];
        if (!due) break;
        clock = Math.max(clock, due.at);
        if (due.every) due.at += due.every; else timers = timers.filter((t) => t !== due);
        due.fn();
        await settle();
      }
      clock = end;
    },
    async press(sel, how) { click(doc, $(sel), how); await settle(); },
    // A press of a pointer begins on the remote.
    down: () => ($('#tv-remote').listeners.pointerdown || []).forEach((fn) => fn({ pointerType: 'mouse' })),
    /* Audio & subtitles opened from the keyboard, and the row with *text* picked in it. */
    async openTracks() { click(doc, $('[data-av-btn]'), { detail: 0 }); await settle(); },
    async pickTrack(text) {
      if (!p.$('.player-av') || !p.seen('.player-av')) await p.openTracks();
      await p.pressText(text);
      await p.pass(400);
    },
    async pressText(text) { click(doc, doc.querySelectorAll('button').find((b) => b.textContent === text)); await settle(); },
    async on(sel, type, e) {
      $(sel).listeners[type].forEach((fn) => fn({ button: 0, pointerId: 1, pointerType: 'touch', preventDefault() {}, stopPropagation() {}, target: $(sel), ...e }));
      await settle();
    },
    key(sel, key) {
      const e = { key, target: $(sel), preventDefault() {}, stopPropagation() {} };
      $('#tv-remote').listeners.keydown.forEach((fn) => fn(e));
    },
    sent: () => api.calls.filter((c) => c.method === 'POST').map((c) => c.body),
    reads: () => api.calls.filter((c) => c.method === 'GET').map((c) => c.url),
    clock: (ms) => { const d = new Date(clock + ms); return ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2); },
    at: () => $('[data-elapsed]').textContent,
    bar: () => ({ shown: !$('#tv-mini').hidden && !$('#tv-mini').classList.contains('is-leaving'), says: $('[data-mini-say]').textContent }),
    card: () => ($('[data-card]').hidden || $('[data-card]').classList.contains('is-leaving') ? null : $('[data-card-title]').textContent),
    // The one line under the picture.
    line: () => $('[data-hint]').textContent,
    // The words of what can be pressed in the panel, in order.
    acts: () => doc.querySelectorAll('[data-card] button').filter((b) => !b.hidden).map((b) => b.textContent),
    // The quality the More menu has ticked, read with it opened and closed again.
    async quality() {
      await p.press('[data-menu="more"]');
      const on = p.$('[data-po-list] [aria-checked="true"] .player-menu-main');
      await p.press('[data-po-close]');
      await p.pass(200);
      return on ? on.textContent : null;
    },
    isOpen: () => !$('#tv-remote').hidden && !$('#tv-remote').classList.contains('is-leaving'),
    open: () => p.press('[data-open]'),
  };
  return p;
}

// A title with an intro and credits on a TV that does not skip them by itself, the remote open.
const INTRO = { kind: 'intro', start_s: 60, end_s: 150, final: false };
const CREDITS = { kind: 'credits', start_s: 2700, end_s: 2880, final: true };
const NEXT = { rating_key: '9002', season: 1, episode: 5, title: 'Windfall' };
async function skipping(play) {
  const p = await page({ tvs: [aTv({ play: aPlay({ markers: [INTRO, CREDITS], position_s: 70, subtitle_tracks: [], auto_skip: false, ...play }) })] });
  await p.open();
  await p.pass(100);
  p.skip = () => (p.$('[data-skip]').hidden || p.$('[data-skip]').classList.contains('is-leaving') ? null : p.$('[data-skip-text]').textContent);
  p.pressSkip = async () => {
    const shown = p.skip();
    await p.press('[data-skip]');
    await p.pass(400);
    return { shown, sent: p.sent() };
  };
  return p;
}
const SKIPS = {
  intro: async () => (await skipping({})).pressSkip(),
  // Its end a second away, it goes, as the player's own button does.
  async introEnds() {
    const p = await skipping({});
    p.api.tvs[0].play.position_s = 149.5;
    await p.pass(3000);
    return p.skip();
  },
  outside: async () => (await skipping({ position_s: 400 })).skip(),
  autoSkips: async () => (await skipping({ auto_skip: true })).skip(),
  lastCredits: async () => (await skipping({ position_s: 2710, next: NEXT })).pressSkip(),
  // Credits a scene may follow are skipped, not led on from, though a next episode is there.
  midCredits: async () => (await skipping({ position_s: 1210, markers: [INTRO, { kind: 'credits', start_s: 1200, end_s: 1260, final: false }, CREDITS], next: NEXT })).skip(),
  filmCredits: async () => (await skipping({ position_s: 2710, season: null, episode: null, episode_title: null })).pressSkip(),
};


/* Moves recorded rather than run: each element's animations, with their keyframes, and a way to end
   them all. The bar and the card stand where they would on a laptop; what is moved reads as
   half-way where it is asked mid-move. */
const BAR = { left: 340, top: 822, width: 760, height: 62 };
const CARD = { left: 450, top: 214, width: 540, height: 670 };
function moving(p) {
  const moves = [];
  const proto = Object.getPrototypeOf(p.$('#tv-remote'));
  proto.animate = function (frames, how) {
    const a = { el: this, frames, how, onfinish: null, cancelled: false, cancel() { a.cancelled = true; } };
    moves.push(a);
    return a;
  };
  const box = (r) => () => ({ ...r, right: r.left + r.width, bottom: r.top + r.height });
  p.$('#tv-mini').getBoundingClientRect = box(BAR);
  p.$('[data-sheet]').getBoundingClientRect = box(CARD);
  p.$('[data-sheet]').setPointerCapture = () => {};
  p.win.getComputedStyle = () => ({ getPropertyValue: (k) => ({ '--mini-lean': 'scale(1.016, 1.08)', '--mini-lean-part': 'scale(0.984, 0.926)' }[k] || ''), transform: 'matrix(0.5, 0, 0, 0.5, 10, 20)', opacity: '0.5', top: '300px' });
  const name = (el) => ['data-glass', 'data-veil', 'data-sheet', 'data-morph-art', 'data-title', 'data-mid', 'data-hero', 'id'].map((k) => el.hasAttribute(k) && (k === 'id' ? el.getAttribute('id') : k)).find(Boolean) || el.className;
  return {
    live: () => moves.filter((a) => !a.cancelled),
    of: (sel) => moves.filter((a) => !a.cancelled && a.el === p.$(sel)),
    moved: () => [...new Set(moves.filter((a) => !a.cancelled).map((a) => name(a.el)))],
    props: (el) => [...new Set(moves.filter((a) => !el || a.el === el).flatMap((a) => a.frames.flatMap(Object.keys)))].sort(),
    others: (el) => [...new Set(moves.filter((a) => a.el !== el).flatMap((a) => a.frames.flatMap(Object.keys)))].sort(),
    async end() { moves.filter((a) => !a.cancelled).forEach((a) => a.onfinish && a.onfinish()); await settle(); },
  };
}

const scenarios = {
  // A click with no press before it, as some screen readers send, acts once the card has settled.
  async unpressed() {
    const p = await page();
    await p.open();
    await p.pass(1000);
    await p.press('[data-stop]', { detail: 1 });
    return p.sent().map((b) => b.kind);
  },
  // A title too long for the bar's room does not travel into it, it comes and goes on the card.
  async longTitle() {
    const out = {};
    for (const [name, room] of [['short', 400], ['long', 60]]) {
      const p = await page();
      const mv = moving(p);
      p.$('[data-mini-title]').getBoundingClientRect = () => ({ left: 400, top: 830, width: room, height: 19, right: 400 + room, bottom: 849 });
      p.$('[data-title]').getBoundingClientRect = () => ({ left: 470, top: 460, width: 480, height: 27, right: 950, bottom: 487 });
      await p.open();
      out[name] = mv.of('[data-title]').map((a) => a.frames[0].transform).filter(Boolean);
    }
    return out;
  },
  // Closed with the mouse still on the bar, the bar swells again; with it gone, it does not.
  async rearmed() {
    const out = {};
    for (const [name, on] of [['still', true], ['gone', false]]) {
      const p = await page({ mouse: true });
      const mv = moving(p);
      p.doc.elementFromPoint = () => (on ? p.$('[data-open] .tv-mini__t') : p.doc.body);
      (p.doc.listeners.pointermove || []).forEach((fn) => fn({ pointerType: 'mouse', clientX: 500, clientY: 850 }));
      await p.on('[data-open]', 'pointerenter', { pointerType: 'mouse' });
      await p.open();
      await mv.end();
      await p.press('[data-close]');
      await mv.end();
      out[name] = mv.of('#tv-mini').map((a) => a.frames[1].transform);
    }
    return out;
  },
  // The stretches over the whole of each move, as parts of it: the glass is drawn before the bar
  // goes, the bar is back before the glass goes, and one title is always there.
  async spans(film) {
    const p = await page(film ? { tvs: [aTv({ play: aPlay({ season: null, episode: null, episode_title: null }) })] } : {});
    const mv = moving(p);
    const span = (sel, prop) => {
      const a = mv.of(sel).find((x) => prop in x.frames[0]);
      return [a.how.delay, a.how.delay + a.how.duration];
    };
    const spans = () => ({
      glass: span('[data-glass]', 'opacity'), grows: span('[data-glass]', 'height'), bar: span('#tv-mini', 'opacity'),
      title: span('[data-title]', 'opacity'), travels: span('[data-title]', 'transform'), barTravels: span('[data-mini-title]', 'transform'),
    });
    await p.open();
    const open = spans();
    await mv.end();
    await p.press('[data-close]');
    return { open, close: spans() };
  },
  // A press that began on the card before it settled does nothing, however late it ends; one begun
  // after acts, and a key at once.
  async doublePress() {
    const p = await page();
    await p.open();
    await p.pass(50);
    p.down();
    await p.pass(100);
    await p.press('[data-bring]', { detail: 2 });
    await p.press('[data-stop]', { detail: 2 });
    const early = p.sent().map((b) => b.kind);
    await p.pass(100);
    p.down();
    await p.press('[data-stop]', { detail: 1 });
    const late = p.sent().map((b) => b.kind);
    const q = await page();
    await q.open();
    await q.pass(1000);
    q.down();
    await q.press('[data-stop]', { detail: 1 });
    const k = await page();
    await k.open();
    await k.press('[data-stop]', { detail: 0 });
    return { early, late, at1s: q.sent().map((b) => b.kind), keyed: k.sent().map((b) => b.kind) };
  },
  // The second click of a slow double tap on the bar presses nothing on the card, nor closes it; a
  // second click well after it opened, or one on Minimise, still acts.
  async slowDoubleTap() {
    const p = await page();
    await p.open();
    await p.pass(400);
    p.down();
    await p.press('[data-stop]', { detail: 2 });
    p.down();
    await p.press('[data-veil]', { detail: 2, clientX: 100, clientY: 850 });
    const out = { early: p.sent().map((b) => b.kind), open: p.isOpen() };
    await p.pass(400);
    p.down();
    await p.press('[data-stop]', { detail: 2 });
    out.late = p.sent().map((b) => b.kind);
    const q = await page();
    await q.open();
    await q.pass(400);
    q.down();
    await q.press('[data-close]', { detail: 2 });
    out.minimised = !q.isOpen();
    return out;
  },
  // As it grows, a tap beside the card closes it, but not one where the bar stood.
  async tapBeside() {
    const out = {};
    for (const [name, x] of [['onBar', 400], ['beside', 100]]) {
      const p = await page();
      const mv = moving(p);
      await p.open();
      const growing = p.$('#tv-remote').classList.contains('is-growing');
      p.down();
      await p.press('[data-veil]', { detail: 1, clientX: x, clientY: 850 });
      out[name] = { growing, open: p.isOpen() };
      await mv.end();
      out[name].grown = !p.$('#tv-remote').classList.contains('is-growing');
    }
    return out;
  },
  // Closed as it opens, the parts are measured where they are laid out, with the opening stopped.
  async measuredStopped() {
    const p = await page();
    const mv = moving(p);
    const box = p.$('[data-sheet]').getBoundingClientRect;
    const live = [];
    p.$('[data-sheet]').getBoundingClientRect = () => { live.push(mv.live().length); return box(); };
    await p.open();
    await p.press('[data-close]');
    return live;
  },
  // Under a mouse the bar leans, and back; not under a finger, nor with less motion.
  async leans() {
    const out = {};
    for (const [name, opts, pointerType] of [['mouse', { mouse: true }, 'mouse'], ['finger', { mouse: true }, 'touch'], ['still', { mouse: true, still: true }, 'mouse'], ['noHover', {}, 'mouse']]) {
      const p = await page(opts);
      const mv = moving(p);
      await p.on('[data-open]', 'pointerenter', { pointerType });
      const to = mv.of('#tv-mini').map((a) => a.frames[1].transform);
      const words = mv.of('.tv-mini__t').map((a) => a.frames[1].transform);
      await p.on('[data-open]', 'pointerleave', { pointerType });
      out[name] = { to, words, back: mv.of('#tv-mini').map((a) => a.frames[1].transform) };
    }
    return out;
  },
  // Opened from the lean, the bar is held where it leaned until the card has shrunk back into it.
  async heldBar() {
    const p = await page({ mouse: true });
    const mv = moving(p);
    await p.on('[data-open]', 'pointerenter', { pointerType: 'mouse' });
    await p.open();
    const bar = p.$('#tv-mini');
    const out = { held: bar.style.transform, still: bar.style.transition, leaning: mv.of('#tv-mini').filter((a) => a.frames[1].transform).length };
    await mv.end();
    await p.press('[data-close]');
    out.closing = bar.style.transform;
    await mv.end();
    out.after = bar.style.transform;
    return out;
  },
  // The rest of the card comes in row by row once the glass is most of the way, and goes first.
  async rows() {
    const p = await page();
    const mv = moving(p);
    const at = (sel, prop) => { const a = mv.of(sel).find((x) => prop in x.frames[0]); return a && [a.how.delay, a.how.delay + a.how.duration]; };
    const order = ['[data-play]', '.player-av-btn', '[data-vol]', '[data-sess]', '.tv-rem__times', '[data-mid]', '[data-menu="more"]'];
    await p.open();
    const open = { grows: at('[data-glass]', 'height'), rows: order.map((sel) => at(sel, 'opacity')), drawn: mv.of('[data-play]').find((x) => 'opacity' in x.frames[0]).frames[1].opacity };
    await mv.end();
    await p.press('[data-close]');
    return { open, close: { grows: at('[data-glass]', 'height'), glass: at('[data-glass]', 'opacity'), rows: order.map((sel) => at(sel, 'opacity')) } };
  },
  // The card grows out of the bar: its glass from the bar's box, its picture, title and line from theirs.
  async grows() {
    const p = await page();
    const mv = moving(p);
    await p.open();
    const glass = p.$('[data-glass]');
    const box = (i) => Object.assign({}, ...mv.of('[data-glass]').filter((a) => !('opacity' in a.frames[0])).map((a) => a.frames[i]));
    return { from: box(0), to: box(1), moved: mv.moved(), glass: mv.props(glass), others: mv.others(glass), bar: mv.of('#tv-mini').map((a) => a.frames.map((f) => f.opacity)) };
  },
  // Closed, it shrinks back into the bar and is hidden only once that has ended; the bar has the focus.
  async shrinks() {
    const p = await page();
    const mv = moving(p);
    await p.open();
    await mv.end();
    await p.press('[data-close]');
    const to = Object.assign({}, ...mv.of('[data-glass]').filter((a) => !('opacity' in a.frames[0])).map((a) => a.frames[1]));
    const out = { to, shownMeanwhile: !p.$('#tv-remote').hidden, focus: p.doc.activeElement.hasAttribute('data-open') };
    await mv.end();
    out.hiddenAfter = p.$('#tv-remote').hidden;
    out.left = mv.live().length;
    return out;
  },
  // Closed as it opens, each part turns round from where it is.
  async turnsRound() {
    const p = await page();
    const mv = moving(p);
    await p.open();
    await p.press('[data-close]');
    const glass = mv.of('[data-glass]').find((a) => 'top' in a.frames[0]);
    return { from: glass.frames[0].top, to: glass.frames[1].top };
  },
  // With less motion asked for, the card only fades in.
  async growsCalm() {
    const p = await page({ still: true });
    const mv = moving(p);
    await p.open();
    return { moved: mv.moved(), props: mv.props() };
  },
  // Opened on the player, where there is no bar, the card rises from the foot of the window.
  async rises() {
    const p = await page({ player: true });
    const mv = moving(p);
    p.win.MM.tvRemote.open(p.api.tvs[0]);
    await settle();
    return { moved: mv.moved(), from: mv.of('[data-sheet]').map((a) => a.frames[0].transform).filter(Boolean) };
  },
  // A tap on the dimmed page beside the card closes it.
  async veil() {
    const p = await page();
    await p.open();
    await p.press('[data-veil]');
    await p.pass(400);
    return { open: p.isOpen(), focus: p.doc.activeElement.hasAttribute('data-open') };
  },
  // A sheet pulled down far enough by a finger closes, going on down from where it was let go; a
  // short pull springs back.
  async pulled() {
    const out = {};
    for (const by of [40, 160, 'mouse']) {
      const p = await page();
      const mv = moving(p);
      await p.open();
      await mv.end();
      await p.on('[data-sheet]', 'pointerdown', { clientY: 300, timeStamp: 0, pointerType: by === 'mouse' ? 'mouse' : 'touch' });
      const down = typeof by === 'number' ? by : 160;
      await p.on('[data-sheet]', 'pointermove', { clientY: 300 + down, timeStamp: 1000 });
      const held = p.$('[data-sheet]').style.transform || '';
      await p.on('[data-sheet]', 'pointerup', { type: 'pointerup', clientY: 300 + down, timeStamp: 1000 });
      out[by] = { held, open: p.isOpen(), from: mv.of('[data-sheet]').map((a) => a.frames[0].transform) };
    }
    return out;
  },
  async skip(name) { return SKIPS[name](); },
  async idle() {
    const p = await page({ tvs: [aTv({ play: null })] });
    await p.pass(120000);
    return { bar: p.bar().shown, reads: p.reads().length };
  },
  async player() {
    const p = await page({ player: true });
    await p.pass(60000);
    const out = { reads: p.reads().length };
    p.win.MM.tvRemote.open(p.api.tvs[0]);
    await settle();
    out.open = p.isOpen();
    out.bar = p.bar().shown;
    return out;
  },
  async polling() {
    const p = await page();
    const count = async (ms) => { const n = p.reads().length; await p.pass(ms); return p.reads().length - n; };
    const out = { bar: p.bar(), barMinute: await count(60000) };
    await p.open();
    out.openMinute = await count(60000);
    p.doc.hidden = true;
    p.doc.listeners.visibilitychange.forEach((fn) => fn());
    out.hiddenMinute = await count(60000);
    return out;
  },
  async drag() {
    const p = await page();
    await p.open();
    await p.on('[data-seek]', 'pointerdown', { clientX: 500 });
    await p.on('[data-seek]', 'pointermove', { clientX: 750 });
    await p.pass(4000);
    const out = { held: p.at(), sentWhileHeld: p.sent().length };
    await p.on('[data-seek]', 'pointerup', {});
    out.sent = p.sent();
    await p.pass(3000);
    out.beforeTheTvDid = p.at();
    Object.assign(p.api.tvs[0], { acked: 1 });
    p.api.tvs[0].play.position_s = 2161;
    await p.pass(1100);
    out.after = p.at();
    // Someone else seeks: this remote follows.
    p.api.tvs[0].play.position_s = 60;
    await p.pass(1100);
    out.other = p.at();
    return out;
  },
  async dragOver() {
    const p = await page();
    await p.open();
    await p.on('[data-seek]', 'pointerdown', { clientX: 900 });
    p.api.tvs[0].play = aPlay({ play_id: 'p2', episode: 5, position_s: 0 });
    await p.pass(1100);
    await p.on('[data-seek]', 'pointerup', {});
    return { sent: p.sent(), at: p.at() };
  },
  async cancelled() {
    const p = await page();
    await p.open();
    await p.on('[data-seek]', 'pointerdown', { clientX: 900 });
    await p.on('[data-seek]', 'pointercancel', {});
    return { sent: p.sent(), at: p.at() };
  },
  async arrows() {
    const p = await page();
    await p.open();
    for (let i = 0; i < 4; i++) p.key('[data-seek]', 'ArrowRight');
    const at = p.at();
    await p.pass(400);
    return { at, sent: p.sent() };
  },
  async volume() {
    const p = await page();
    await p.open();
    p.api.hold = [];
    for (const v of ['41', '50', '60', '70']) { p.$('[data-volume]').value = v; await p.on('[data-volume]', 'input', {}); }
    p.api.hold.shift()();
    await settle();
    await p.pass(300);
    p.api.hold.shift()();
    return { levels: p.sent().map((b) => b.level) };
  },
  async pause() {
    const p = await page();
    await p.press('[data-mini-play]');
    const out = { says: p.bar().says, sent: p.sent() };
    await p.pass(2000);
    Object.assign(p.api.tvs[0], { acked: 1 });
    p.api.tvs[0].play.state = 'paused';
    await p.pass(5000);
    out.back = p.$('[data-close]').getAttribute('aria-label');
    // Another phone presses play.
    p.api.tvs[0].play.state = 'playing';
    await p.pass(5000);
    out.other = p.bar().says;
    return out;
  },
  async anothers() {
    const p = await page();
    Object.assign(p.api.tvs[0].play, { by: 'maren', mine: false, paused_by: null });
    await p.pass(5000);
    const says = p.bar().says;
    await p.open();
    const out = { says, bring: p.$('[data-bring]').hidden, hint: p.$('[data-hint]').textContent, sub: p.$('[data-subtitle]').textContent };
    Object.assign(p.api.tvs[0].play, { state: 'paused', paused_by: 'maren' });
    await p.pass(5000);
    out.paused = p.bar().says;
    out.on = p.$('[data-hint]').textContent;
    await p.press('#tv-remote [data-stop]');
    await p.pass(1000);
    out.toasts = p.toasts;
    return out;
  },
  async refused() {
    const p = await page();
    p.api.refuse = 'tv_off';
    await p.press('[data-mini-play]');
    return { says: p.bar().says, toast: p.toasts.length };
  },
  /* A pause on the open remote refused as the TV changes streams: *why* once, or twice with
     `twice`; with *then* the TV meanwhile plays that. */
  async refusedAMoment(why, twice, then) {
    const p = await page();
    await p.open();
    p.api.refuseNext = twice === 'twice' ? [why, why] : [why];
    if (then) p.api.then = () => { Object.assign(p.api.tvs[0].play, JSON.parse(then)); };
    await p.press('[data-play]');
    const first = p.sent().length;
    await p.pass(2000);
    const out = { first, sent: p.sent().map((b) => b.play_id), hint: p.$('[data-hint]').textContent, toasts: p.toasts };
    await p.pass(6000);
    out.later = p.$('[data-hint]').textContent;
    return out;
  },
  async unheard() {
    const p = await page();
    await p.press('[data-mini-play]');
    await p.pass(21000);
    return p.bar().says;
  },
  async lost() {
    const p = await page();
    await p.open();
    Object.assign(p.api.tvs[0], { on: false, lost_s: 11 });
    await p.pass(1100);
    const retry = () => !p.$('[data-retry]').hidden;
    const out = { card: p.card(), line: p.line(), retry: retry(), dead: p.$('[data-play]').inert, closeLives: !p.$('[data-head]').inert };
    // The server's count goes on as the TV stays away.
    p.api.tvs[0].lost_s = 20;
    await p.pass(1100);
    out.later = { line: p.line(), retry: retry(), bar: p.bar().says };
    const n = p.reads().length;
    await p.press('[data-retry]');
    out.asked = p.reads().length - n;
    Object.assign(p.api.tvs[0], { on: true, lost_s: null });
    await p.pass(1100);
    out.back = { card: p.card(), line: p.line(), dead: p.$('[data-play]').inert };
    return out;
  },
  async lostForGood() {
    const p = await page();
    Object.assign(p.api.tvs[0], { on: false, play: null, last: { ...aPlay({ position_s: 1268 }), reason: 'lost' } });
    await p.pass(5100);
    const out = { bar: p.bar() };
    await p.press('[data-dismiss]');
    await p.pass(1000);
    out.dismissed = p.bar().shown;
    return out;
  },
  async dismissed() {
    const p = await page();
    Object.assign(p.api.tvs[0], { on: false, lost_s: 11 });
    await p.pass(5100);
    await p.press('[data-dismiss]');
    await p.pass(6000);
    const out = { shown: p.bar().shown };
    Object.assign(p.api.tvs[0], { on: true, lost_s: null });
    await p.pass(5100);
    out.back = p.bar().shown;
    return out;
  },
  async taken() {
    const p = await page();
    await p.open();
    p.api.tvs = [];
    p.api.gone = { reason: 'taken', last: aPlay({ position_s: 1268 }) };
    await p.pass(1100);
    const out = { card: p.card(), hint: p.$('[data-card-line]').textContent };
    const n = p.reads().length;
    await p.pass(60000);
    out.asksOn = p.reads().length - n;
    await p.pressText('Watch here');
    out.href = p.win.location.href;
    return out;
  },
  async stoppedElsewhere() {
    const p = await page();
    await p.open();
    Object.assign(p.api.tvs[0], { play: null, last: { ...aPlay({ position_s: 1268 }), reason: 'stopped' } });
    await p.pass(1100);
    // Said once the remote has gone.
    await p.pass(300);
    return { open: p.isOpen(), bar: p.bar().shown, toasts: p.toasts };
  },
  // The real sheet opened from a button low on a phone held sideways (874 by 402), as tall as it is.
  async sheetHeight() {
    const out = {};
    for (const tall of [360, 200]) {
      const p = await page({ sheet: true, coarse: true });
      Object.assign(p.win, { innerWidth: 874, innerHeight: 402 });
      const create = p.doc.createElement;
      p.doc.createElement = (tag) => {
        const el = create(tag);
        if (tag === 'dialog') Object.defineProperties(el, { scrollHeight: { get: () => tall }, offsetWidth: { get: () => 372 } });
        return el;
      };
      await p.open();
      const btn = p.$('#tv-remote [data-play-on]');
      btn.getBoundingClientRect = () => ({ left: 740, right: 788, top: 340, bottom: 384 });
      btn.getClientRects = () => [1];
      await p.press('#tv-remote [data-play-on]');
      const s = p.$('.play-on').style;
      out[tall] = { full: p.$('.play-on').classList.contains('is-full'), bottom: s.bottom || '', maxHeight: s.maxHeight || '' };
    }
    return out;
  },
  // The bar alone is shown as someone else, then nobody, stops the film.
  async stoppedByAnother() {
    const out = {};
    for (const by of ['maren', null]) {
      const p = await page();
      Object.assign(p.api.tvs[0], { play: null, last: { ...aPlay({ position_s: 1268 }), reason: 'stopped', stopped_by: by } });
      await p.pass(5100);
      await p.pass(15000);
      out[by || 'nobody'] = { bar: p.bar().shown, toasts: p.toasts };
    }
    return out;
  },
  // The other person stops their own film, with the bar alone and with the remote open.
  async stopsTheirOwn() {
    const out = {};
    for (const open of [false, true]) {
      const p = await page();
      Object.assign(p.api.tvs[0].play, { by: 'maren', mine: false });
      await p.pass(5100);
      if (open) await p.open();
      Object.assign(p.api.tvs[0], { play: null, last: { ...aPlay({ position_s: 1268 }), reason: 'stopped', stopped_by: 'maren', mine: false } });
      await p.pass(5100);
      out[open ? 'remote' : 'bar'] = { open: p.isOpen(), bar: p.bar().shown, toasts: p.toasts };
    }
    return out;
  },
  // The person is unpaired from the TV as something plays on it, with the bar alone and with the remote open.
  async unpaired() {
    const out = {};
    const told = {
      removed: { reason: 'removed', by: 'maren', tv: 'Living room', stopped: 'Glass Orchard' },
      left: { reason: 'left', by: null, tv: 'Living room', stopped: null },
    };
    for (const [why, open] of [['removed', false], ['removed', true], ['left', false]]) {
      const p = await page();
      await p.pass(5100);
      if (open) await p.open();
      p.api.tvs = [];
      p.api.gone = { reason: why, data: told[why] };
      await p.pass(open ? 1100 : 5100);
      const leaving = open ? p.$('#tv-remote').classList.contains('is-leaving') : p.$('#tv-mini').classList.contains('is-leaving');
      await p.pass(300);
      const hidden = open ? p.$('#tv-remote').hidden : p.$('#tv-mini').hidden;
      const reads = p.reads().length;
      await p.pass(30000);
      out[why + (open ? 'Open' : '')] = { leaving, hidden, toasts: p.toasts, over: p.overRemote, asksOn: p.reads().length - reads };
    }
    return out;
  },
  // Someone else starts their film over the person's own.
  async takenOver() {
    const out = {};
    for (const open of [false, true]) {
      const p = await page();
      await p.pass(5100);
      if (open) await p.open();
      p.api.tvs[0].play = aPlay({
        play_id: 'p2', state: 'starting', title: 'Dune', season: null, episode: null, mine: false, by: 'maren',
        started_by: 'maren', replaced: { title: 'Glass Orchard', place_kept: true },
      });
      await p.pass(5100);
      out[open ? 'remote' : 'bar'] = { toasts: p.toasts, over: p.overRemote, hint: p.$('[data-hint]').textContent };
    }
    const q = await page({ tvs: [aTv({ play: aPlay({ mine: false, by: 'maren', started_by: 'maren', replaced: { title: 'Glass Orchard' } }) })] });
    await q.pass(5100);
    out.loaded = q.toasts;
    return out;
  },
  // What the page says of the bar and the remote, for what makes room for them.
  async pageMarks() {
    const p = await page();
    const html = p.doc.documentElement.classList;
    const marks = () => ['has-tv-mini', 'is-tv-mini-leaving', 'has-tv-rem'].filter((c) => html.contains(c));
    const out = { shown: marks() };
    await p.open();
    out.open = marks();
    await p.press('[data-close]');
    out.closing = marks();
    await p.pass(1000);
    out.closed = marks();
    // Stopped by the TV's own remote: the bar goes at the next word of it.
    p.api.tvs[0].play = null;
    await p.pass(4100);
    out.stopping = marks();
    await p.pass(1000);
    out.stopped = marks();
    return out;
  },
  async stop() {
    const p = await page();
    await p.open();
    await p.pass(1000);
    await p.press('[data-stop]');
    await p.pass(1000);
    const out = { open: p.isOpen(), bar: p.bar().shown, toasts: p.toasts, sent: p.sent(), undo: p.undos.length };
    // Undo plays it again where it was, with what it played with.
    await p.undos[0]();
    await p.pass(1000);
    out.again = p.sent().slice(1);
    out.back = p.bar().shown;
    return out;
  },
  // A page whose player says the stop itself, as it asks for a press of Play: the remote says nothing of it.
  async stopSaidByPage() {
    const p = await page();
    const heard = [];
    let back = null;
    p.win.MM.tvStopped = (id, undo) => { heard.push(id); back = undo; return true; };
    await p.open();
    await p.pass(1000);
    await p.press('[data-stop]');
    await p.pass(1000);
    const out = { toasts: p.toasts, heard, open: p.isOpen(), undo: typeof back };
    // The page offers the Undo: it plays it on the TV again, as the remote's own does.
    const sent = p.sent().length;
    const tvAfter = back && (await back());
    await p.pass(1000);
    out.again = p.sent().slice(sent);
    out.told = !!tvAfter && tvAfter.id;
    return out;
  },
  // Undo of a stop, refused because the TV has been used since: it does not say something plays.
  async undoStopStale() {
    const p = await page();
    await p.open();
    await p.pass(1000);
    await p.press('[data-stop]');
    await p.pass(1000);
    p.api.refuse = 'stale';
    await p.undos[0]();
    await p.pass(1000);
    return { toasts: p.toasts.slice(1) };
  },
  async bring() {
    const p = await page();
    await p.open();
    await p.press('[data-bring]');
    return { sent: p.sent(), href: p.win.location.href, toasts: p.toasts };
  },
  async offline() {
    const p = await page();
    await p.open();
    p.api.fail = ['network_error', 0];
    p.win.navigator.onLine = false;
    await p.pass(1100);
    const out = { once: p.line() };
    await p.pass(3100);
    out.twice = p.line();
    p.api.fail = null;
    await p.pass(3100);
    out.back = p.line();
    return out;
  },
  async signedOut() {
    const p = await page();
    p.api.fail = ['http_401', 401];
    await p.pass(5100);
    const n = p.reads().length;
    await p.pass(60000);
    return p.reads().length - n;
  },
  // A read sent away while the page holds unsaved edits asks first: a no keeps the page, and the
  // remote asks the server no more; a yes leaves.
  async unsavedEdits() {
    const out = {};
    const cases = [['redirect', true, false], ['signedOut', true, false], ['signedOutLeave', true, true], ['signedOutSaved', false, false]];
    for (const [why, unsaved, leave] of cases) {
      const p = await page();
      const asked = [];
      p.win.UIFeedback.confirm = (o) => { asked.push(o.title); return Promise.resolve(leave); };
      await p.pass(5100);
      p.win.MM.api.hasUnsavedChanges = () => unsaved;
      if (why === 'redirect') p.api.away = '/force-password-change';
      else p.api.fail = ['http_401', 401];
      await p.pass(5100);
      await p.pass(1000);
      const href = p.win.location.href;
      const reads = p.reads().length;
      await p.pass(60000);
      out[why] = { href, asked, asksOn: p.reads().length - reads };
    }
    return out;
  },
  // A read that never reached the server says the connection is lost, not that the TV is.
  async phoneOffline() {
    const p = await page({ player: true });
    p.win.MM.api.messageOf = (e, f) => (e.error === 'network_error' ? e.message : f);
    p.api.reject = new TypeError('Failed to fetch');
    p.win.MM.tvRemote.open(7);
    await settle();
    return { toasts: p.toasts };
  },
  async upnext() {
    const p = await page();
    await p.open();
    const focus = p.doc.activeElement;
    p.api.tvs[0].play = aPlay({ state: 'upnext', upnext_in_s: 8, next: { season: 1, episode: 5, title: 'Windfall' } });
    await p.pass(1000);
    const out = { card: p.card(), line: p.$('[data-card-line]').textContent, focusKept: p.doc.activeElement === focus, status: p.$('[data-status]').textContent !== '',
      acts: [...p.$('[data-card-actions]').children].map((b) => [b.textContent, b.classList.contains('is-main')]) };
    p.api.hold = [];
    await p.pass(0);
    await p.pressText('Play now');
    await p.pressText('Play now');
    out.sent = p.sent();
    return out;
  },
  async still() {
    const p = await page();
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'still', still_since_s: 60, still_in_s: 540 });
    await p.pass(1100);
    const out = { card: p.card(), line: p.$('[data-card-line]').textContent, focus: p.doc.activeElement.textContent };
    await p.pressText('Continue');
    out.sent = p.sent();
    return out;
  },
  /* German audio from Audio & subtitles: on a TV, on a Chromecast, and refused by the TV. */
  async tracksTv() { return tracksOn(await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO }) })] })); },
  async tracksCast() { return tracksOn(await page({ tvs: [], cast: { now: aCast({ audio_id: '61', audio_tracks: AUDIO }) } })); },
  async tracksRefused() {
    const out = {};
    for (const why of ['track_unavailable', 'tv_off']) {
      const p = await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO }) })] });
      p.api.refuse = why;
      out[why] = await tracksOn(p);
    }
    // English subtitles the TV cannot play: put back is what was kept for them, as the server
    // gave it (audio alone, Off, English for the hard of hearing of which nothing shows here), or
    // nothing where that is not known.
    const choice = (more) => ({ rating_key: '8001', subtitle: null, subtitle_id: null, subtitle_lang: null, subtitle_forced: false, subtitle_hearing_impaired: false, ...more });
    const kinds = [
      ['audioKept', { remembered: true, remembered_subtitle_choice: choice() }],
      ['offKept', { remembered: true, remembered_subtitle_choice: choice({ subtitle: 'off' }) }],
      ['unknown', { remembered: null }],
      ['onKept', { remembered: true, remembered_subtitle_choice: choice({ subtitle: 'on', subtitle_id: '5', subtitle_lang: 'en', subtitle_hearing_impaired: true }) }],
    ];
    for (const [why, kept] of kinds) {
      const subtitles = [{ id: '11', label: 'English' }, { id: '12', label: 'Deutsch' }];
      const p = await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO, subtitle_tracks: subtitles, subtitle: null }) })] });
      p.api.kept = kept;
      p.api.refuse = 'track_unavailable';
      await p.open();
      await p.openTracks();
      await p.press('[data-subtitle="11"]');
      await p.pass(400);
      out[why] = p.api.calls.filter((c) => c.method !== 'GET' && /\/api\/watch\/tracks\//.test(c.url)).map((c) => [c.method, c.body]);
    }
    return out;
  },
  /* English subtitles from Audio & subtitles, on a TV. */
  async tracksSubtitleTv() {
    const subtitles = [{ id: '11', label: 'English' }, { id: '12', label: 'Deutsch' }];
    const p = await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO, subtitle_tracks: subtitles, subtitle: null }) })] });
    await p.open();
    await p.openTracks();
    await p.press('[data-subtitle="11"]');
    await p.pass(400);
    return {
      sent: p.sent(),
      order: p.api.calls.filter((c) => c.method !== 'GET').map((c) => c.method + ' ' + (/\/commands$/.test(c.url) ? 'command' : 'kept')),
      kept: p.api.calls.filter((c) => c.method === 'PUT').map((c) => c.body),
    };
  },
  /* German audio while English subtitles show, which the server says go on showing. */
  async tracksKeepSubtitle() {
    const p = await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO, subtitle: '11' }) })] });
    p.api.plays = { subtitle: '11' };
    return tracksOn(p);
  },
  /* German audio while English subtitles show, which the server says no longer show. */
  async tracksDropSubtitle() {
    return tracksOn(await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO, subtitle: '11' }) })] }));
  },
  /* What is said of signs and songs, back to the defaults and picked. */
  async saidSigns() {
    const p = await page();
    const state = { audio: '61', subtitle: '12', audio_tracks: AUDIO, subtitle_tracks: [{ id: '12', label: 'English', language: 'en', forced: true }], title: 'Glass Orchard' };
    return ['reset', 'subtitle'].map((what) => p.win.MM.tracks.said(what, state, false));
  },
  /* Reduce loud sounds in the remote's sheet: shown as stored, a press saves, a refusal puts it back. */
  async tracksLoud() {
    const sw = (p) => p.$('[data-av-loud]');
    const saved = (p) => p.api.calls.filter((c) => c.url === '/api/account/playback').map((c) => c.body);
    const out = {};
    const open = async (loud, fail) => {
      const p = await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO }) })] });
      p.api.kept = loud === undefined ? {} : { defaults: { audio_lang: null, subtitle_lang: null, reduce_loud: loud } };
      p.api.loudFail = fail;
      await p.open();
      await p.openTracks();
      await p.pass(50);
      return p;
    };
    let p = await open(undefined);
    out.absent = !sw(p);
    p = await open(false);
    out.initial = sw(p).getAttribute('aria-checked');
    out.sub = sw(p).textContent;
    await p.press('[data-av-loud]');
    await p.pass(6500);
    await p.openTracks();
    await p.pass(50);
    out.after = sw(p).getAttribute('aria-checked');
    out.saved = saved(p);
    p = await open(true);
    out.stored = sw(p).getAttribute('aria-checked');
    p = await open(false, true);
    await p.press('[data-av-loud]');
    await p.pass(800);
    await p.openTracks();
    await p.pass(50);
    out.failed = { on: sw(p).getAttribute('aria-checked'), toasts: p.toasts, saved: saved(p) };
    return out;
  },
  /* More of Reduce loud sounds: a Chromecast, a paired TV starting again, quick presses. */
  async tracksLoudMore() {
    const sw = (p) => p.$('[data-av-loud]');
    const saved = (p) => p.api.calls.filter((c) => c.url === '/api/account/playback').map((c) => c.body);
    const defaults = (loud) => ({ defaults: { audio_lang: null, subtitle_lang: null, reduce_loud: loud } });
    const open = async (page0, fail) => {
      page0.api.kept = defaults(false);
      page0.api.loudFail = fail;
      await page0.open();
      const asked = page0.reads().some((u) => /\/api\/watch\/tracks\//.test(u));
      await page0.openTracks();
      await page0.pass(50);
      return Object.assign(page0, { asked });
    };
    const out = {};
    const held = async (p) => { p.api.loudHold = []; };
    const release = async (p) => { p.api.loudHold.splice(0).forEach((r) => r()); p.api.loudHold = null; await p.pass(600); };
    let p = await open(await page({ tvs: [], cast: { now: aCast({ audio_id: '61', audio_tracks: AUDIO }) } }));
    await held(p);
    await p.press('[data-av-loud]');
    await p.press('[data-av-loud]');
    await release(p);
    out.cast = { did: p.cast.did, saved: saved(p) };
    p = await open(await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO }) })] }));
    out.askedBeforeSheet = p.asked;
    await held(p);
    await p.press('[data-av-loud]');
    await p.pass(10);
    out.starting = p.line();
    await p.press('[data-av-loud]');
    await release(p);
    out.tv = { line: p.line(), saved: saved(p) };
    p = await open(await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO }) })] }), true);
    await p.press('[data-av-loud]');
    await p.pass(800);
    await p.openTracks();
    await p.pass(50);
    out.failed = { on: sw(p).getAttribute('aria-checked'), toasts: p.toasts, saved: saved(p), line: p.line() };
    return out;
  },
  /* Reduce loud sounds pressed on a paired TV's remote: the sheet while it is saved, while the TV
     starts again and once its new play shows; pressed again where the TV never plays again; then
     a server that cannot level. */
  async tracksLoudSheet(which) {
    const sw = (p) => p.$('[data-av-loud]');
    const seen = (p) => ({ open: !!p.$('.player-av'), checked: sw(p) && sw(p).getAttribute('aria-checked'), busy: sw(p) && sw(p).getAttribute('aria-busy') });
    const saved = (p) => p.api.calls.filter((c) => c.url === '/api/account/playback').length;
    const out = {};
    let p;
    if (which !== 'unavailable') {
    p = await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO }) })] });
    p.api.kept = { defaults: { audio_lang: null, subtitle_lang: null, reduce_loud: false, loud_available: true } };
    await p.open();
    await p.openTracks();
    await p.pass(50);
    p.api.loudHold = [];
    await p.press('[data-av-loud]');
    await p.pass(10);
    out.saving = seen(p);
    p.api.loudHold.splice(0).forEach((r) => r());
    p.api.loudHold = null;
    await p.pass(600);
    out.starting = seen(p);
    p.api.tvs[0].play = aPlay({ play_id: 'p2', state: 'loading', audio: '61', audio_tracks: AUDIO });
    await p.pass(2500);
    out.loading = seen(p);
    p.api.tvs[0].play = aPlay({ play_id: 'p2', audio: '61', audio_tracks: AUDIO });
    await p.pass(2500);
    out.started = seen(p);
    out.said = p.toasts.slice();
    // Saved again, and the TV is slow: its new play loads for 8 s.
    await p.press('[data-av-loud]');
    await p.pass(600);
    p.api.tvs[0].play = aPlay({ play_id: 'p3', state: 'loading', audio: '61', audio_tracks: AUDIO });
    await p.pass(8000);
    out.slow = Object.assign(seen(p), { said: p.toasts.slice(out.said.length) });
    p.api.tvs[0].play = aPlay({ play_id: 'p3', audio: '61', audio_tracks: AUDIO });
    await p.pass(2500);
    out.slowStarted = Object.assign(seen(p), { said: p.toasts.slice(out.said.length) });
    out.said = p.toasts.slice();
    // Saved again, and the TV never plays again.
    await p.press('[data-av-loud]');
    await p.pass(600);
    out.waiting = seen(p);
    await p.pass(6000);
    out.late = Object.assign(seen(p), { said: p.toasts.slice(out.said.length) });
    }
    p = await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO }) })] });
    p.api.kept = { defaults: { audio_lang: null, subtitle_lang: null, reduce_loud: true, loud_available: false } };
    await p.open();
    await p.openTracks();
    await p.pass(50);
    await p.press('[data-av-loud]');
    await p.pass(600);
    out.unavailable = Object.assign(seen(p), { disabled: sw(p).getAttribute('aria-disabled'), sub: sw(p).querySelector('.player-av-sub').textContent, saved: saved(p) });
    return out;
  },
  /* Reduce loud sounds over natalya's play on a TV this remote steers, while the remote's own
     person has it on: hers is shown and named, a press changes hers through the TV, and a refusal
     puts the switch back. */
  async tracksLoudTheirs() {
    const sw = (p) => p.$('[data-av-loud]');
    const seen = (p) => sw(p) && { checked: sw(p).getAttribute('aria-checked'), busy: sw(p).getAttribute('aria-busy'), text: sw(p).textContent, label: (sw(p).querySelector('.player-av-tag') || {}).textContent };
    const sent = (p) => p.api.calls.filter((c) => /\/commands$/.test(c.url) && c.body.kind === 'loud').map((c) => c.body);
    const hers = (more) => aPlay({ audio: '61', audio_tracks: AUDIO, mine: false, by: 'natalya', reduce_loud: false, ...more });
    const open = async () => {
      const p = await page({ tvs: [aTv({ play: hers() })] });
      p.api.kept = { defaults: { audio_lang: null, subtitle_lang: null, reduce_loud: true, loud_available: true } };
      await p.open();
      await p.openTracks();
      await p.pass(50);
      return p;
    };
    const out = {};
    let p = await open();
    out.shown = seen(p);
    await p.press('[data-av-loud]');
    await p.pass(600);
    out.pressed = seen(p);
    out.sent = sent(p);
    out.ownSaved = p.api.calls.filter((c) => c.url === '/api/account/playback').length;
    p.api.tvs[0].play = hers({ play_id: 'p2', reduce_loud: true });
    await p.pass(2500);
    out.started = seen(p);
    out.toasts = p.toasts.slice();
    for (const why of ['stale', 'unreachable']) {
      p = await open();
      p.api.refuseNext = [why];
      await p.press('[data-av-loud]');
      await p.pass(600);
      out[why] = Object.assign(seen(p), { toasts: p.toasts.slice() });
    }
    // The TV already plays hers levelled, which the remote had not heard yet.
    p = await open();
    p.api.alreadyLevels = true;
    await p.press('[data-av-loud]');
    await p.pass(10000);
    out.already = Object.assign(seen(p), { toasts: p.toasts.slice() });
    return out;
  },
  /* The person's Reduce loud sounds asked for as a title plays, the first asks failing. */
  async tracksLoudAskedAgain() {
    const tracksReads = (p) => p.reads().filter((u) => /\/api\/watch\/tracks\//.test(u)).length;
    const out = {};
    let p = await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO }) })] });
    p.api.kept = { defaults: { audio_lang: null, subtitle_lang: null, reduce_loud: true } };
    p.api.keptFails = 1;
    await p.open();
    await p.pass(10000);
    out.asked = tracksReads(p);
    // Every ask from now fails: the sheet has what the second ask said.
    p.api.keptFails = 1e9;
    await p.openTracks();
    await p.pass(50);
    out.shown = p.$('[data-av-loud]') && p.$('[data-av-loud]').getAttribute('aria-checked');
    p = await page({ tvs: [aTv({ play: aPlay({ audio: '61', audio_tracks: AUDIO }) })] });
    p.api.keptFails = 1e9;
    await p.open();
    await p.pass(120000);
    out.givenUpAfter = tracksReads(p);
    return out;
  },
  /* Use my defaults, from the remote of a title with a choice kept for it. */
  async tracksDefaults() {
    const out = {};
    for (const cast of [false, true]) {
      const p = cast ? await page({ tvs: [], cast: { now: aCast({ audio_id: '62', audio_tracks: AUDIO }) } })
        : await page({ tvs: [aTv({ play: aPlay({ audio: '62', audio_tracks: AUDIO }) })] });
      p.api.kept = { remembered: true, defaults: { audio_lang: 'en', subtitle_lang: null } };
      p.api.plays = { audio: '61' };
      await p.open();
      await p.openTracks();
      await p.pass(50);
      const box = p.$('.player-av');
      out[cast ? 'cast' : 'tv'] = { tag: box.querySelector('[data-audio="61"]').textContent, foot: box.querySelector('.player-av-foot').textContent };
      await p.press('[data-av-reset]');
      await p.pass(400);
      Object.assign(out[cast ? 'cast' : 'tv'], {
        kept: p.api.calls.filter((c) => c.method !== 'GET' && /\/api\/watch\/tracks\//.test(c.url)).map((c) => [c.method, c.url]),
        sent: p.sent(), did: p.cast.did, toasts: p.toasts,
      });
    }
    return out;
  },
  /* Use my defaults over German audio and English subtitles kept for the title, which the TV
     cannot play. */
  async tracksDefaultsRefused() {
    const p = await page({ tvs: [aTv({ play: aPlay({ audio: '62', audio_tracks: AUDIO }) })] });
    const choice = { rating_key: '9001', subtitle: 'on', subtitle_id: '11', subtitle_lang: 'en', subtitle_forced: false, subtitle_hearing_impaired: false };
    p.api.kept = { remembered: true, remembered_subtitle_choice: choice, defaults: { audio_lang: 'en', subtitle_lang: null } };
    p.api.plays = { audio: '61' };
    p.api.refuse = 'track_unavailable';
    await p.open();
    await p.openTracks();
    await p.pass(50);
    await p.press('[data-av-reset]');
    await p.pass(400);
    return p.api.calls.filter((c) => c.method !== 'GET' && /\/api\/watch\/tracks\//.test(c.url)).map((c) => [c.method, c.body || null]);
  },
  async subtitles() {
    const p = await page();
    await p.open();
    await p.openTracks();
    // What the chooser stands over is out of reach, and stays so as the remote hears the TV again.
    const reach = () => ['[data-seek-row]', '[data-mid]', '[data-play]', '[data-head]', '[data-fwd30]'].map((sel) => p.$(sel).inert);
    const out = { focus: p.doc.activeElement.textContent, under: reach() };
    const reads = p.reads().length;
    await p.pass(1200);
    out.polled = { reads: p.reads().length > reads, under: reach() };
    p.key('.player-av', 'Escape');
    out.escape = { menu: p.seen('.player-av'), open: p.isOpen(), focus: p.doc.activeElement.hasAttribute('data-av-btn') ? 'subtitles' : null };
    out.after = reach();
    await p.pickTrack('English');
    out.sent = p.sent();
    return out;
  },
  async back() {
    const p = await page();
    await p.open();
    await p.press('[data-menu="more"]');
    const out = [p.trail()];
    await p.step(-1);
    out.push(p.trail());
    await p.step(-1);
    await p.pass(400);
    out.push(p.trail());
    return { out, page: p.heardByPage, mark: p.history.state.mm };
  },
  async closedOtherwise() {
    const p = await page();
    await p.open();
    await p.press('[data-menu="more"]');
    await p.pressText('Automatic' + 'Converted, smoother on weak Wi-Fi');
    await p.pass(20);
    const out = [p.trail()];
    await p.press('[data-menu="more"]');
    p.api.tvs[0].play = aPlay({ play_id: 'p2' });
    await p.pass(1200);
    out.push(p.trail());
    await p.press('[data-close]');
    await p.open(); // before the step back is made
    await p.pass(400);
    out.push(p.trail());
    await p.press('[data-close]');
    await p.pass(400);
    out.push(p.trail());
    return { out, page: p.heardByPage };
  },
  async forward() {
    const p = await page();
    await p.open();
    await p.step(-1);
    await p.pass(400);
    await p.step(1);
    await p.pass(400);
    const out = [p.trail()];
    await p.step(-1);
    await p.pass(400);
    Object.assign(p.api.tvs[0], { play: null });
    await p.step(1);
    await p.pass(400);
    out.push(p.trail());
    return { out, page: p.heardByPage };
  },
  async otherEntries() {
    const p = await page();
    await p.open();
    await p.step(-1);
    await p.pass(400);
    // The page goes on to an entry of its own, and back: that is the page's.
    p.history.pushState({ mm: { id: 'b' } });
    await p.step(-1);
    const own = p.heardByPage.slice();
    p.history.pushState({ mm: { id: 'c' } });
    await p.open();
    await p.step(-2); // past the remote's entry and the page's own
    await p.pass(400);
    return { own, both: p.heardByPage, trail: p.trail() };
  },
  async reloaded() {
    const state = { mm: { id: 'a' }, mmTv: { level: 1, id: 7, base: 'x' } };
    const p = await page({ state: { ...state, mmTv: { level: 0, base: 'x' } }, reloadedAt: state });
    await p.pass(2000);
    return { at: p.history.index, open: p.isOpen(), bar: p.bar().shown, page: p.heardByPage };
  },
  async hasty() {
    const p = await page();
    p.history.pushState({ mm: { id: 'b' } });
    await p.open();
    await p.press('[data-close]');
    await p.open();
    await p.press('[data-close]');
    await p.pass(2500);
    return { at: p.history.index, open: p.isOpen() };
  },
  async bringTrail() {
    const p = await page();
    await p.open();
    await p.press('[data-bring]');
    await p.pass(100);
    return { left: p.history.entries.length, replaced: p.history.entries[1] === null, href: p.win.location.href };
  },
  async stands() {
    const p = await page();
    await p.open();
    p.api.hold = [];
    Object.assign(p.api.tvs[0], { on: false, lost_s: null });
    await p.pass(1100);
    const at = p.at();
    await p.press('[data-play]');
    await p.press('[data-mini-play]');
    // Polls that come late give no newer place.
    p.api.fail = ['network_error', 0];
    await p.pass(2000);
    return { stands: p.at() === at, sent: p.sent().length, inert: p.$('[data-seek]').inert };
  },
  async hang() {
    const p = await page();
    await p.open();
    await p.pass(1100);
    p.api.hang = true;
    await p.pass(11500);
    const out = { card: p.card(), line: p.line() };
    const at = p.at();
    await p.pass(20000);
    out.stands = p.at() === at;
    p.api.hang = false;
    await p.pass(14000);
    out.back = p.line();
    return out;
  },
  async cutOff() {
    const p = await page();
    p.api.empty = true;
    await p.pass(6000);
    const out = [p.bar().shown];
    await p.open();
    await p.pass(5000);
    p.api.empty = false;
    await p.pass(5000);
    return { bar: out.concat(p.bar().shown), open: p.isOpen(), card: p.card() };
  },
  async atTheEnd() {
    const out = {};
    const next = { rating_key: '9002', season: 1, episode: 5, title: 'Windfall' };
    const cases = { still: ['still', 'still', next], lost: ['upnext', 'lost', next], none: ['ended', 'lost', null], unknown: ['still', 'still', { season: null, episode: null, title: null }], unseen: ['playing', 'lost', next] };
    for (const [name, [state, reason, following]] of Object.entries(cases)) {
      const p = await page();
      await p.open();
      const what = aPlay({ state, next: following, position_s: 2880 });
      p.api.tvs[0].play = what;
      await p.pass(1100);
      Object.assign(p.api.tvs[0], { play: null, last: { reason, rating_key: '9001', title: 'x', position_s: name === 'still' ? 2870 : 2880, duration_s: 2880 } });
      await p.pass(1100);
      const labels = p.acts();
      p.api.calls.length = 0;
      await p.pressText(labels[0]);
      out[name] = { labels, sent: p.sent(), open: p.isOpen() };
      if (labels.length > 1) { await p.pressText('Watch here'); out[name].href = p.win.location.href; }
    }
    return out;
  },
  async failed() {
    const out = {};
    for (const error of ['unplayable_dolby_vision_5', 'unreachable', 'cut_off', 'not_coming', 'tv']) {
      const p = await page();
      await p.open();
      p.api.tvs[0].play = aPlay({ state: 'failed', error });
      await p.pass(1100);
      out[error] = {
        title: p.card(),
        line: p.$('[data-card-line]').textContent,
        labels: p.acts(),
        bar: p.bar().says,
        status: p.line(),
      };
    }
    return out;
  },
  // A TV that cannot show a Dolby Vision 5 picture offers another copy on its card, asked about
  // first, and what came of it in its place.
  async anotherCopy() {
    const p = await page();
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'failed', error: 'unplayable_dolby_vision_5' });
    await p.pass(1100);
    const card = () => ({ title: p.$('[data-card-title]').textContent, line: p.$('[data-card-line]').textContent,
      note: p.$('[data-card-note]').hidden ? '' : p.$('[data-card-note]').textContent, labels: p.acts(),
      main: [...p.$('[data-card-actions]').children].filter((b) => b.classList.contains('is-main')).map((b) => b.textContent) });
    const asked = () => p.api.calls.filter((c) => c.method === 'POST' && c.url.startsWith('/api/watch/another-copy/')).length;
    const offered = card();
    p.confirmAnswer = false;
    await p.pressText('Get another copy');
    const declined = asked();
    p.confirmAnswer = true;
    await p.pressText('Get another copy');
    await settle();
    return { offered, declined, asked: asked(), confirm: p.confirms[p.confirms.length - 1], after: card(), toasts: p.toasts.length };
  },
  // What each answer to asking for another copy says on the card.
  async anotherCopyAnswers() {
    const out = {};
    for (const error of ['no_other_copy', 'removed_not_requested', 'rate_limited', 'not_dolby_vision', 'not_in_arr', 'not_set_up', 'dv_unknown']) {
      const p = await page();
      await p.open();
      p.api.tvs[0].play = aPlay({ state: 'failed', error: 'unplayable_dolby_vision_5' });
      await p.pass(1100);
      p.api.copyRefused = error;
      await p.pressText('Get another copy');
      await settle();
      out[error] = { title: p.$('[data-card-title]').textContent, line: p.$('[data-card-line]').textContent, labels: p.acts() };
    }
    return out;
  },
  // Refused for too many with the server's own words, as a spent daily cap says them.
  async anotherCopyDailyCap() {
    const p = await page();
    p.win.MM.api.messageOf = (e, f) => (e.data && e.data.message) || f;
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'failed', error: 'unplayable_dolby_vision_5' });
    await p.pass(1100);
    p.api.copyRefused = 'rate_limited';
    p.api.copyData = { message: 'You’ve reached today’s limit. Try again tomorrow.' };
    await p.pressText('Get another copy');
    await settle();
    return { title: p.$('[data-card-title]').textContent, line: p.$('[data-card-line]').textContent };
  },
  // Asked again, the same answer comes (`twice`, `removed`), the copy found there again is not
  // replaced (`cancelled`), or the question is put away (`declined`): the card's button is itself
  // again, with the focus.
  async anotherCopyAgain(how) {
    const p = await page();
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'failed', error: 'unplayable_dolby_vision_5' });
    await p.pass(1100);
    p.api.copyRefused = how === 'twice' || how === 'declined' ? 'rate_limited' : 'removed_not_requested';
    await p.pressText('Get another copy');
    await settle();
    const during = [];
    if (how === 'cancelled') {
      p.api.copyRefused = 'ask_first';
      p.confirmAnswer = false;
      p.pageState.onConfirm = () => during.push([...p.$('[data-card-actions]').children].filter((b) => !b.hidden).map((b) => [b.textContent, b.disabled]));
    }
    if (how === 'declined') p.confirmAnswer = false;
    const again = [...p.$('[data-card-actions]').children].filter((b) => b.textContent === 'Try again')[0];
    again.focus();
    click(p.doc, again);
    await settle();
    return { acts: [...p.$('[data-card-actions]').children].filter((b) => !b.hidden).map((b) => [b.textContent, b.disabled]),
      posts: p.api.calls.filter((c) => c.method === 'POST' && c.url.startsWith('/api/watch/another-copy/')).map((c) => c.body), confirms: p.confirms.length, during,
      focus: p.doc.activeElement.textContent };
  },
  // Asking: the card holds the focus, so that a second Enter presses nothing.
  async anotherCopyAskingFocus() {
    const p = await page();
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'failed', error: 'unplayable_dolby_vision_5' });
    await p.pass(1100);
    p.api.copyHold = [];
    await p.pressText('Get another copy');
    const at = p.doc.activeElement;
    const calls = p.api.calls.length;
    if (at && at.tagName === 'BUTTON') click(p.doc, at);
    await settle();
    const label = [...p.$('[data-card-actions]').children].map((b) => [b.textContent, b.disabled]);
    return { focus: at && at.hasAttribute('data-card'), pressed: p.api.calls.length - calls, label };
  },
  // A press refused, and asked about: the copy plays after all, which is played again.
  async anotherCopyToastPlays() {
    const q = await page();
    await q.open();
    q.api.tvs[0].play = aPlay({ state: 'failed', error: 'unreachable' });
    await q.pass(1100);
    q.api.refuse = 'unplayable_dolby_vision_5';
    await q.press('[data-card-actions] button');
    await settle();
    q.api.copyRefused = 'not_dolby_vision';
    q.undos[q.undos.length - 1]();
    await settle();
    const said = q.toasts[q.toasts.length - 1];
    const label = q.actionLabels[q.actionLabels.length - 1];
    q.api.refuse = null;
    q.api.calls.length = 0;
    q.undos[q.undos.length - 1]();
    await settle();
    return { said, label, sent: q.sent() };
  },
  // Back while the question is open: it is put away, and nothing is asked for.
  async anotherCopyBack() {
    const p = await page();
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'failed', error: 'unplayable_dolby_vision_5' });
    await p.pass(1100);
    p.pageState.confirmHeld = true;
    await p.pressText('Get another copy');
    await p.step(-1);
    await settle();
    return { dismissed: p.pageState.dismissed || 0, open: !!p.pageState.answer,
      asked: p.api.calls.filter((c) => c.method === 'POST' && c.url.startsWith('/api/watch/another-copy/')).length };
  },
  // The remote closed while another copy is asked for: what came of it is a toast.
  async anotherCopyClosed() {
    const p = await page();
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'failed', error: 'unplayable_dolby_vision_5' });
    await p.pass(1100);
    p.api.copyHold = [];
    await p.pressText('Get another copy');
    await p.press('[data-close]');
    await p.pass(400);
    p.api.copyRefused = 'no_other_copy';
    p.api.copyHold.splice(0).forEach((r) => r());
    await settle();
    return { toasts: p.toasts };
  },
  // Escape on the question asked in the sheet: back to the refusal, the sheet still open.
  async sheetQuestionEscape() {
    const q = await page({ sheet: true, tvs: [aTv(), aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null })] });
    await q.open();
    await q.press('#tv-remote [data-play-on]');
    q.api.refuse = 'unplayable_dolby_vision_5';
    await q.press('.play-on [data-key="tv-8"]');
    await q.pass(300); await settle();
    await q.press('.play-on [data-key="another"]');
    const node = q.$('.play-on');
    const e = { key: 'Escape', target: node, preventDefault() {}, stopPropagation() {} };
    (node.listeners.keydown || []).forEach((fn) => fn(e));
    await settle();
    return { open: !!q.$('.play-on') && q.$('.play-on').open !== false, offered: !!q.$('.play-on [data-key="another"]'), asking: !!q.$('.play-on [data-key="yes"]'),
      focus: q.doc.activeElement && q.doc.activeElement.getAttribute('data-key') };
  },
  // The sheet closed while it asks for a copy deleted already: the toast offers to try again.
  async sheetAnotherCopyClosedRetry() {
    const q = await page({ sheet: true, tvs: [aTv(), aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null })] });
    await q.open();
    await q.press('#tv-remote [data-play-on]');
    q.api.refuse = 'unplayable_dolby_vision_5';
    await q.press('.play-on [data-key="tv-8"]');
    await q.pass(300); await settle();
    q.api.copyHold = [];
    q.api.copyRefused = 'removed_not_requested';
    await q.press('.play-on [data-key="another"]');
    await q.press('.play-on [data-key="yes"]');
    q.win.MM.playOn.close();
    await q.pass(400);
    q.api.copyHold.splice(0).forEach((r) => r());
    await settle();
    const label = q.actionLabels[q.actionLabels.length - 1];
    q.api.copyHold = null;
    q.api.copyRefused = null;
    const before = q.api.calls.filter((c) => c.method === 'POST' && c.url.startsWith('/api/watch/another-copy/')).length;
    if (q.undos.length) q.undos[q.undos.length - 1]();
    await settle();
    const after = q.api.calls.filter((c) => c.method === 'POST' && c.url.startsWith('/api/watch/another-copy/'));
    return { label, asked: after.length - before, quiet: (after[after.length - 1] || {}).body || null, last: q.toasts[q.toasts.length - 1] };
  },
  // The sheet closed while it asks, and the copy is not deleted (`why`): Try again asks first.
  async sheetAnotherCopyClosedAsks(why) {
    const q = await page({ sheet: true, tvs: [aTv(), aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null })] });
    await q.open();
    await q.press('#tv-remote [data-play-on]');
    q.api.refuse = 'unplayable_dolby_vision_5';
    await q.press('.play-on [data-key="tv-8"]');
    await q.pass(300); await settle();
    q.api.copyHold = [];
    q.api.copyRefused = why;
    await q.press('.play-on [data-key="another"]');
    await q.press('.play-on [data-key="yes"]');
    q.win.MM.playOn.close();
    await q.pass(400);
    q.api.copyHold.splice(0).forEach((r) => r());
    await settle();
    q.api.copyHold = null;
    q.api.copyRefused = null;
    const posts = () => q.api.calls.filter((c) => c.method === 'POST' && c.url.startsWith('/api/watch/another-copy/')).length;
    const before = { posts: posts(), confirms: q.confirms.length };
    q.confirmAnswer = false;
    q.undos[q.undos.length - 1]();
    await settle();
    return { asked: q.confirms.length - before.confirms, posted: posts() - before.posts };
  },
  // The sheet closed while it asks: what came of it is a toast.
  async sheetAnotherCopyClosed() {
    const q = await page({ sheet: true, tvs: [aTv(), aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null })] });
    await q.open();
    await q.press('#tv-remote [data-play-on]');
    q.api.refuse = 'unplayable_dolby_vision_5';
    await q.press('.play-on [data-key="tv-8"]');
    await q.pass(300); await settle();
    q.api.copyHold = [];
    await q.press('.play-on [data-key="another"]');
    await q.press('.play-on [data-key="yes"]');
    q.win.MM.playOn.close();
    await q.pass(400);
    q.api.copyHold.splice(0).forEach((r) => r());
    await settle();
    return { toasts: q.toasts };
  },
  // One asked for before that never came: the card and the sheet offer to try again.
  async anotherCopyTried() {
    const p = await page();
    p.api.copyTried = true;
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'failed', error: 'unplayable_dolby_vision_5' });
    await p.pass(1100);
    await settle();
    await p.pass(1100);
    const card = p.acts();
    const q = await page({ sheet: true, tvs: [aTv(), aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null })] });
    q.api.copyTried = true;
    await q.open();
    await q.press('#tv-remote [data-play-on]');
    q.api.refuse = 'unplayable_dolby_vision_5';
    await q.press('.play-on [data-key="tv-8"]');
    await q.pass(300); await settle();
    return { card, sheet: (q.$('.play-on [data-key="another"]') || { textContent: '' }).textContent };
  },
  // One asked for already: the card and a refused press say so, and offer nothing to delete.
  async anotherCopyComing() {
    const p = await page();
    p.api.copyComing = true;
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'failed', error: 'unplayable_dolby_vision_5' });
    await p.pass(1100);
    await settle();
    const card = { title: p.$('[data-card-title]').textContent, labels: p.acts() };
    const q = await page();
    q.api.copyComing = true;
    await q.open();
    q.api.tvs[0].play = aPlay({ state: 'failed', error: 'unreachable' });
    await q.pass(1100);
    q.api.refuse = 'unplayable_dolby_vision_5';
    await q.press('[data-card-actions] button');
    await settle();
    return { card, toasts: q.toasts, actions: q.undos.length };
  },
  // A press the TV refused for a Dolby Vision 5 picture: a short toast whose Fix… asks first.
  async anotherCopyToast() {
    const q = await page();
    await q.open();
    q.api.tvs[0].play = aPlay({ state: 'failed', error: 'unreachable' });
    await q.pass(1100);
    q.api.refuse = 'unplayable_dolby_vision_5';
    await q.press('[data-card-actions] button');
    await settle();
    const refused = q.toasts.slice();
    q.api.copyRefused = 'removed_not_requested';
    q.undos[q.undos.length - 1]();
    await settle();
    return { refused, label: q.actionLabels[0], confirms: q.confirms.length,
      afterKind: q.toastKinds[q.toastKinds.length - 1], afterAction: q.actionLabels.length > 1 ? q.actionLabels[q.actionLabels.length - 1] : null,
      asked: q.api.calls.filter((c) => c.url.startsWith('/api/watch/another-copy/') && c.method === 'POST').length,
      after: q.toasts.slice(refused.length) };
  },
  // The sheet from the remote, laid over the foot of its card, beside the same sheet opened by
  // another page's button with a host of its own.
  async sheetAsDrawn() {
    const p = await page({ sheet: true });
    Object.assign(p.win, { innerWidth: 1440, innerHeight: 900 });
    const create = p.doc.createElement;
    p.doc.createElement = (tag) => {
      const el = create(tag);
      if (tag === 'dialog') Object.defineProperties(el, { scrollHeight: { get: () => 300 }, offsetWidth: { get: () => 360 } });
      return el;
    };
    p.win.MM.playOn.register({ id: 'cast', label: 'Chromecast', sub: 'TVs with Chromecast or Google Cast', icon: 'x', available: () => true, start: () => new Promise(() => {}) });
    await p.open();
    const btn = p.$('#tv-remote [data-play-on]');
    btn.getBoundingClientRect = () => ({ left: 660, right: 780, top: 60, bottom: 100 });
    btn.getClientRects = () => [1];
    const card = p.$('#tv-remote [data-sheet]');
    card.getBoundingClientRect = () => ({ left: 470, right: 970, top: 40, bottom: 760 });
    card.getClientRects = () => [1];
    const seen = () => {
      const sheet = p.$('.play-on');
      const foot = sheet.querySelector('.play-on__foot');
      return {
        rows: [...sheet.querySelectorAll('.play-on__row')].map((b) => [b.getAttribute('data-key'), b.querySelector('b').textContent, (b.querySelector('small') || { textContent: '' }).textContent]),
        foot: foot && foot.textContent,
        at: { left: sheet.style.left, top: sheet.style.top, bottom: sheet.style.bottom, maxHeight: sheet.style.maxHeight },
      };
    };
    await p.press('#tv-remote [data-play-on]');
    const remote = seen();
    p.win.MM.playOn.close();
    await p.pass(400);
    const other = p.doc.createElement('button');
    p.doc.body.appendChild(other);
    other.getBoundingClientRect = () => ({ left: 660, right: 780, top: 60, bottom: 100 });
    other.getClientRects = () => [1];
    p.win.MM.playOn.open(other, { what: () => ({ rating_key: '9001', position_s: 0 }), on: () => 'tv-7' });
    await settle();
    return { remote, other: seen() };
  },
  // The sheet while Chrome looks for a Chromecast, once none has answered, and drawn again.
  async sheetNoCast() {
    const p = await page({ sheet: true });
    let looking = true;
    p.win.MM.playOn.register({ id: 'cast', label: 'Chromecast', icon: 'x', available: () => false, looking: () => looking, start: () => new Promise(() => {}) });
    await p.open();
    await p.press('#tv-remote [data-play-on]');
    const line = () => { const s = p.$('.play-on [data-key="cast"]').querySelector('small'); return [s.textContent, s.className]; };
    const out = { looking: line() };
    looking = false;
    p.win.MM.playOn.changed();
    await settle();
    out.none = line();
    p.win.MM.playOn.changed();
    await settle();
    out.again = line();
    return out;
  },
  // The sheet: a TV that refused to start, for a file Plex cannot play and for an outage.
  async sheetRefused() {
    const out = {};
    for (const error of ['unplayable_dolby_vision_5', 'unreachable']) {
      const p = await page({ sheet: true, tvs: [aTv(), aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null })] });
      await p.open();
      await p.press('#tv-remote [data-play-on]');
      p.api.refuse = error;
      await p.press('.play-on [data-key="tv-8"]');
      await p.pass(300); await settle();
      out[error] = p.$('.play-on').textContent;
    }
    return out;
  },
  // Another copy pressed twice while the first is unanswered, then an answer that never came, on
  // the card and in the sheet.
  async anotherCopyHeld() {
    const p = await page();
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'failed', error: 'unplayable_dolby_vision_5' });
    await p.pass(1100);
    const asked = () => p.api.calls.filter((c) => c.method === 'POST' && c.url.startsWith('/api/watch/another-copy/')).length;
    const btn = () => [...p.$('[data-card-actions]').children].find((b) => /copy|Asking/.test(b.textContent));
    p.api.copyHold = [];
    await p.pressText('Get another copy');
    const held = [btn().textContent, btn().disabled];
    btn().disabled = false;
    await p.pressText('Asking…');
    const card = { asked: asked(), held };
    p.api.copyRefused = 'network_error';
    p.api.copyHold.splice(0).forEach((r) => r());
    await settle();
    Object.assign(card, { title: p.$('[data-card-title]').textContent, line: p.$('[data-card-line]').textContent, labels: p.acts(), toasts: p.toasts.length });
    return card;
  },
  async sheetAnotherCopyHeld() {
    const q = await page({ sheet: true, tvs: [aTv(), aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null })] });
    await q.open();
    await q.press('#tv-remote [data-play-on]');
    q.api.refuse = 'unplayable_dolby_vision_5';
    await q.press('.play-on [data-key="tv-8"]');
    await q.pass(300); await settle();
    q.api.copyHold = [];
    await q.press('.play-on [data-key="another"]');
    await q.press('.play-on [data-key="yes"]');
    const b = q.$('.play-on [data-key="another"]');
    const held = [b.textContent, b.disabled];
    b.disabled = false;
    await q.press('.play-on [data-key="another"]');
    const sheet = { asked: q.api.calls.filter((c) => c.method === 'POST' && c.url.startsWith('/api/watch/another-copy/')).length, held };
    q.api.copyRefused = 'network_error';
    q.api.copyHold.splice(0).forEach((r) => r());
    await settle();
    sheet.said = q.$('.play-on').textContent;
    return sheet;
  },
  // The sheet: a TV that refused a file whose Dolby Vision 5 picture cannot play, and another copy
  // asked for from there; or one asked for already.
  async sheetAnotherCopy(coming) {
    const p = await page({ sheet: true, tvs: [aTv(), aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null })] });
    p.api.copyComing = coming === 'coming';
    await p.open();
    await p.press('#tv-remote [data-play-on]');
    p.api.refuse = 'unplayable_dolby_vision_5';
    await p.press('.play-on [data-key="tv-8"]');
    await p.pass(300); await settle();
    const offered = !!p.$('.play-on [data-key="another"]');
    const refused = p.$('.play-on').textContent;
    let question = null;
    if (offered) {
      await p.press('.play-on [data-key="another"]');
      question = { text: p.$('.play-on__say').textContent, focus: p.doc.activeElement && p.doc.activeElement.getAttribute('data-key') };
      await p.press('.play-on [data-key="no"]');
      question.asked = p.api.calls.filter((c) => c.method === 'POST' && c.url.startsWith('/api/watch/another-copy/')).length;
      await p.press('.play-on [data-key="another"]');
      await p.press('.play-on [data-key="yes"]');
    }
    await settle();
    return {
      offered,
      refused,
      question,
      asked: p.api.calls.filter((c) => c.method === 'POST' && c.url.startsWith('/api/watch/another-copy/')).map((c) => c.url),
      said: p.$('.play-on').textContent,
      downloads: !!p.$('.play-on [data-key="downloads"]'),
    };
  },
  async midway() {
    const p = await page();
    await p.open();
    Object.assign(p.api.tvs[0], { play: null, last: { ...aPlay({ position_s: 1268 }), reason: 'lost' } });
    await p.pass(1100);
    await p.pressText('Resume on TV');
    return p.sent();
  },
  async lostOfTwo() {
    const p = await page({ tvs: [aTv(), aTv({ id: 8, name: 'Bedroom TV' })] });
    p.api.tvs.shift();
    p.api.gone = { reason: 'taken', last: aPlay({ position_s: 1268 }) };
    await p.pass(5100);
    const out = { says: [p.bar().says], other: !p.$('[data-other]').hidden && p.$('[data-other]').textContent };
    const n = p.reads().length;
    await p.pass(15500);
    out.asks = p.reads().length - n;
    await p.press('[data-other]');
    out.says.push(p.bar().says);
    await p.pass(6000);
    out.says.push(p.bar().says);
    return out;
  },
  async dismissedOfTwo() {
    const p = await page({ tvs: [aTv(), aTv({ id: 8, name: 'Bedroom TV', play: aPlay({ play_id: 'p8' }) })] });
    Object.assign(p.api.tvs[0], { on: false, lost_s: 11 });
    await p.pass(5100);
    await p.press('[data-dismiss]');
    await p.pass(100);
    const out = { live: p.bar().says };
    const q = await page();
    Object.assign(q.api.tvs[0], { on: false, lost_s: 11 });
    await q.pass(5100);
    await q.press('[data-dismiss]');
    Object.assign(q.api.tvs[0], { play: null, last: { ...aPlay(), reason: 'lost' } });
    q.api.tvs.push(aTv({ id: 8, name: 'Bedroom TV', play: aPlay({ play_id: 'p8' }) }));
    await q.pass(5100);
    out.ended = q.bar();
    return out;
  },
  async beganMeanwhile() {
    const p = await page();
    await p.open();
    p.api.tvs.push(aTv({ id: 8, name: 'Bedroom TV' }));
    Object.assign(p.api.tvs[0], { play: null, last: { ...aPlay(), reason: 'lost' } });
    await p.pass(1100);
    await p.press('[data-close]');
    return !p.$('[data-other]').hidden && p.$('[data-other]').textContent;
  },
  async anotherStarts() {
    const p = await page();
    Object.assign(p.api.tvs[0], { on: false, play: null, last: { ...aPlay(), reason: 'lost' } });
    await p.pass(5100);
    const out = { before: !p.$('[data-other]').hidden };
    p.api.tvs.push(aTv({ id: 8, name: 'Bedroom TV' }));
    p.doc.listeners.visibilitychange.forEach((fn) => fn());
    await settle();
    out.after = !p.$('[data-other]').hidden;
    return out;
  },
  async waiting() {
    const p = await page({ tvs: [aTv({ play: aPlay({ state: 'starting' }) })] });
    await p.open();
    const drawn = () => ['[data-mini-play]', '[data-play]'].map((sel) => p.$(sel).querySelectorAll('.ico, .player-btn-ring')
      .filter((n) => !n.hasAttribute('hidden')).map((n) => n.getAttribute('class')));
    const out = { waits: drawn() };
    p.api.tvs[0].play.state = 'playing';
    await p.pass(1100);
    out.plays = drawn();
    return out;
  },
  async leaves() {
    const out = {};
    for (const still of [false, true]) {
      const p = await page({ still });
      await p.open();
      const at = () => ['[data-po]', '[data-po-veil]', '[data-card]'].map((s) => (p.$(s).hidden ? 'gone' : p.seen(s) ? 'there' : 'leaving'));
      await p.press('[data-menu="more"]');
      await p.press('[data-po-close]');
      const menu = [at(), p.$('[data-po]').inert];
      await p.pass(200);
      menu.push(at());
      await p.press('[data-menu="more"]');
      await p.press('[data-po-close]');
      await p.press('[data-menu="more"]'); // again before it has gone
      await p.pass(200);
      menu.push(at()[0]);
      await p.press('[data-po-close]');
      await p.pass(200);
      p.api.tvs[0].play = aPlay({ state: 'still', still_since_s: 60, still_in_s: 540 });
      await p.pass(1100);
      const card = [at()];
      p.api.tvs[0].play = aPlay({ play_id: 'p2' });
      await p.pass(0);
      for (let i = 0; i < 100 && at()[2] === 'there'; i++) await p.pass(20);
      card.push(at(), p.$('[data-card]').inert);
      // Back before it has gone.
      p.api.tvs[0].play = aPlay({ state: 'still', still_since_s: 60, still_in_s: 540 });
      await p.pass(1500);
      card.push(at(), p.$('[data-card]').inert);
      out[still ? 'still' : 'moves'] = { menu, card };
    }
    return out;
  },
  async stillIcon() {
    const p = await page();
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'still', still_since_s: 60, still_in_s: 540 });
    await p.pass(1100);
    const out = [p.$('[data-play]').querySelector('use').getAttribute('href')];
    p.api.tvs[0].play = aPlay({ state: 'upnext', upnext_in_s: null });
    await p.pass(1100);
    return out.concat(p.$('[data-play]').querySelector('use').getAttribute('href'));
  },
  async takenOptions() {
    const chapters = [{ title: 'One', start_s: 0, end_s: 9 }, { title: 'Two', start_s: 100, end_s: 200 }];
    const p = await page({ tvs: [aTv({ play: aPlay({ chapters, quality: 'low', next: { season: 1, episode: 5, title: 'x', rating_key: '2' } }) })] });
    await p.open();
    const shown = async () => ['[data-menu="chapters"]', '[data-av]', '[data-next]'].map((s) => !p.$(s).hidden).concat(await p.quality(), p.$('[data-play]').querySelector('use').getAttribute('href'));
    const out = [await shown()];
    p.api.tvs = [];
    p.api.gone = { reason: 'taken', last: { reason: 'taken', rating_key: '9001', position_s: 1268, title: 'Glass Orchard', year: 2022, season: 1, episode: 4, episode_title: 'The Grafting Knife', duration_s: 2880 } };
    await p.pass(1100);
    out.push(await shown(), p.$('[data-card-line]').textContent);
    return out;
  },
  async endFocus() {
    const out = {};
    for (const from of ['playing', 'upnext', 'still', 'waits']) {
      const p = await page();
      await p.open();
      p.$('[data-play]').focus();
      if (from === 'upnext') p.api.tvs[0].play = aPlay({ state: 'upnext', upnext_in_s: 8, next: NEXT });
      if (from === 'still') p.api.tvs[0].play = aPlay({ state: 'still', still_since_s: 60, still_in_s: 540 });
      if (from === 'waits') p.api.tvs[0].play = aPlay({ state: 'upnext', upnext_in_s: null });
      await p.pass(1100);
      if (from === 'waits') p.$('#tv-remote').focus(); // where a browser's focus goes from what is out of reach
      p.api.tvs[0].play = aPlay({ state: 'ended' });
      await p.pass(1100);
      out[from] = p.doc.activeElement.textContent;
    }
    return out;
  },
  async upnextHint() {
    const out = [];
    for (const s of [8, null]) {
      const p = await page();
      await p.open();
      p.api.tvs[0].play = aPlay({ state: 'upnext', upnext_in_s: s, next: { season: 1, episode: 5, title: 'x' } });
      await p.pass(1100);
      out.push([p.$('[data-card-line]').textContent, p.$('[data-ctl]').contains(p.$('[data-card]'))]);
      p.api.tvs[0].play = aPlay({ state: 'still', still_since_s: 60, still_in_s: 540 });
      await p.pass(1100);
      out[out.length - 1].push(p.$('[data-ctl]').contains(p.$('[data-card]')));
    }
    return out;
  },
  async mouseClose() {
    const p = await page();
    await p.open();
    const out = [];
    // Safari gives a clicked button no focus: it is with the page, or what it was in.
    for (const at of [p.doc.body, p.$('#tv-remote')]) {
      p.doc.activeElement = at;
      await p.press('[data-close]');
      out.push(p.doc.activeElement.hasAttribute('data-open'));
      await p.pass(400);
      await p.open();
    }
    return out;
  },
  async ownUnpair() {
    const p = await page({ tvs: [aTv(), aTv({ id: 8, name: 'Bedroom TV' })] });
    p.api.tvs.shift();
    p.api.gone = { reason: 'unpaired', last: aPlay() };
    p.win.MM.tvRemote.drop(7);
    await p.pass(400);
    const out = [p.bar().says];
    p.win.MM.tvRemote.drop(99);
    out.push(p.bar().shown && p.bar().says);
    await p.pass(400);
    p.api.tvs = [];
    await p.pass(5100);
    out.push(p.bar().says); // another person's doing, which the bar says
    p.win.MM.tvRemote.drop('8');
    await p.pass(400);
    return out.concat(p.bar().shown, p.toasts.length);
  },
  async listedTaken() {
    const out = [];
    for (const open of [false, true]) {
      const p = await page({ tvs: [aTv()] });
      if (open) await p.open();
      p.api.tvs[0].play = null; // it stays listed, with nothing of theirs
      p.api.gone = { reason: 'taken', last: aPlay({ position_s: 1268 }) };
      p.api.goneIds = [7];
      await p.pass(5100);
      out.push(open ? p.card() : p.bar().says);
    }
    return out;
  },
  async pairedWords() {
    const out = {};
    for (const reason of ['taken', 'unpaired', 'signed_out', 'lost']) {
      const p = await page({ tvs: [aTv()] });
      await p.open();
      Object.assign(p.api.tvs[0], { play: null, last: { ...aPlay(), reason } });
      await p.pass(1100);
      out[reason] = p.card() + '. ' + p.$('[data-card-line]').textContent;
    }
    const p = await page({ tvs: [aTv()] });
    await p.open();
    Object.assign(p.api.tvs[0], { on: false, lost_s: 20 });
    await p.pass(1100);
    out.live = p.line();
    const q = await page({ tvs: [aTv()] });
    q.api.refuse = 'tv_off';
    await q.press('[data-mini-play]');
    out.off = q.toasts[0];
    return out;
  },
  async barOffline() {
    const p = await page();
    p.api.fail = ['network_error', 0];
    await p.pass(5100);
    const says = [p.bar().says];
    await p.pass(5100);
    says.push(p.bar().says);
    // Drawn, and of those which can be pressed.
    const buttons = () => ['[data-mini-play]', '[data-mini-back]', '[data-mini-fwd]', '[data-dismiss]'].filter((s) => !p.$(s).hidden && !p.$(s).disabled);
    const down = buttons();
    p.api.fail = null;
    await p.pass(5100);
    return { says, down, back: p.bar().says, up: buttons() };
  },
  async restarted() {
    const p = await page({ tvs: [aTv({ boot: 'a' })] });
    await p.open();
    p.api.tvs[0].play.position_s = 1268;
    await p.pass(1000);
    Object.assign(p.api.tvs[0], { play: null, boot: 'b' });
    await p.pass(1100);
    const card = [p.card(), p.$('[data-card-line]').textContent];
    click(p.doc, p.$('[data-card-actions]').querySelectorAll('button').find((b) => b.textContent === 'Continue watching'));
    await settle();
    const q = await page({ tvs: [aTv({ boot: 'a' })] });
    Object.assign(q.api.tvs[0], { play: null, boot: 'b' });
    await q.pass(5100);
    const out = { card, sent: p.sent(), bar: q.bar().shown, toasts: q.toasts };
    const same = await page({ tvs: [aTv({ boot: 'a' })] });
    Object.assign(same.api.tvs[0], { play: null });
    await same.pass(5100);
    const both = await page({ tvs: [aTv({ boot: 'a' })] });
    Object.assign(both.api.tvs[0], { play: null, boot: 'b', last: { ...aPlay(), reason: 'lost' } });
    await both.pass(5100);
    return { ...out, same: same.toasts, both: both.bar().says };
  },
  async openEnded() {
    const marked = (p) => p.doc.querySelectorAll('#tv-remote [data-modal-focus]').filter((n) => !n.hidden).map((n) => n.textContent.trim() || n.getAttribute('aria-label'));
    const p = await page({ tvs: [aTv({ play: aPlay({ state: 'ended' }) })] });
    await p.open();
    const out = [marked(p)];
    p.api.tvs[0].play = aPlay({ play_id: 'p2' });
    await p.pass(5100);
    return out.concat([marked(p)]);
  },
  async statusCleared() {
    const p = await page();
    await p.open();
    p.api.tvs[0].play = aPlay({ state: 'upnext', upnext_in_s: 8, next: NEXT });
    await p.pass(1100);
    const said = p.$('[data-status]').textContent !== '';
    p.api.tvs[0].play = aPlay({ play_id: 'p2' });
    await p.pass(1100);
    return { said, left: p.$('[data-status]').textContent };
  },
  // After the next-episode card, each card that follows leaves no word of its countdown behind.
  async statusFollows() {
    const out = {};
    for (const [name, play] of [['still', { state: 'still', still_since_s: 60, still_in_s: 540 }], ['failed', { state: 'failed', error: 'tv' }]]) {
      const p = await page();
      await p.open();
      p.api.tvs[0].play = aPlay({ state: 'upnext', upnext_in_s: 8, next: NEXT });
      await p.pass(1100);
      p.api.tvs[0].play = aPlay(play);
      await p.pass(1100);
      out[name] = { card: p.card(), status: p.$('[data-status]').textContent };
    }
    return out;
  },
  // The card's title carries its whole text where its lines cut it short.
  async titleWhole() {
    const p = await page({ tvs: [aTv({ play: aPlay({ title: 'A Very Long Title That Runs On and On Past Two Lines of the Card' }) })] });
    await p.open();
    return p.$('[data-title]').getAttribute('title');
  },
  async two() {
    const p = await page({ tvs: [aTv(), aTv({ id: 8, name: 'Bedroom TV' })] });
    const out = [p.bar().says];
    await p.press('[data-other]');
    out.push(p.bar().says);
    await p.press('[data-mini-play]');
    await p.pass(6000);
    return { says: out, to: p.api.calls.find((c) => c.method === 'POST').url, stays: p.bar().says };
  },
  // A Chromecast beside no TV of mediaman's, with all the sender knows of it, and with the least.
  async cast() {
    const full = aCast({ chapters: [{ title: 'The boat', start_s: 0 }, { title: 'The shore', start_s: 1500 }],
      subtitle_tracks: [{ id: '11', label: 'English' }], next: { rating_key: '9002', label: 'S1 · E5 — Windfall' } });
    const p = await page({ tvs: [], cast: { now: full } });
    const reads = p.reads().length;
    const out = { bar: p.bar(), title: p.$('[data-mini-title]').textContent };
    await p.pass(30000);
    out.asks = p.reads().length - reads;
    await p.open();
    const controls = ['[data-play]', '[data-back10]', '[data-seek-row]', '[data-bring]', '[data-stop]', '[data-volume]', '[data-mute]',
      '[data-menu="chapters"]', '[data-av]', '[data-menu="more"]', '[data-next]', '[data-vol]', '[data-prev]'];
    out.shown = controls.filter((c) => p.seen(c)).length;
    out.nextName = p.$('[data-next]').getAttribute('aria-label');
    // What the first remote ever opened says, of a series and of a film.
    for (const [name, what] of [['hint', full], ['filmHint', aCast({ season: null, episode: null })]]) {
      const f = await page({ tvs: [], cast: { now: what }, fresh: true });
      await f.open();
      out[name] = f.$('[data-hint]').textContent;
    }
    out.subtitle = p.$('[data-subtitle]').textContent;
    await p.press('[data-play]');
    out.paused = p.bar().says;
    Object.assign(p.cast.now, { paused: false, state: 'playing' });
    await p.pass(600);
    out.byItsOwnRemote = p.bar().says;
    await p.press('[data-fwd30]');
    await p.press('[data-fwd30]');
    await p.pass(400);
    out.at = p.at();
    p.cast.now.position_s = 1300;
    await p.pass(600);
    out.follows = p.at();
    p.$('[data-volume]').value = '70';
    await p.on('[data-volume]', 'change', {});
    await p.press('[data-mute]');
    await p.pickTrack('English');
    await p.press('[data-menu="more"]');
    await p.pressText('720p4 Mbps');
    out.quality = await p.quality();
    await p.press('[data-next]');
    await p.pass(600);
    out.next = p.$('[data-subtitle]').textContent;
    out.did = p.cast.did;
    out.sent = p.sent();
    const q = await page({ tvs: [], cast: { now: aCast({ can_volume: false, quality: null, season: null, episode: null }) } });
    await q.open();
    out.least = controls.filter((c) => !q.seen(c) || q.$(c).closest('[hidden]')).join();
    out.more = await q.quality();
    out.film = q.$('[data-hint]').textContent;
    return out;
  },
  // The TV's own remote was quicker: what was pressed holds already.
  async castRaced() {
    const p = await page({ tvs: [], cast: { now: aCast() } });
    Object.assign(p.cast.now, { paused: true, state: 'paused' });
    await p.press('[data-mini-play]');
    return { did: p.cast.did, says: p.bar().says };
  },
  async castRefused() {
    const p = await page({ tvs: [], cast: { now: aCast(), refuse: 'too_many_streams' } });
    await p.open();
    await p.press('[data-menu="more"]');
    await p.pressText('720p4 Mbps');
    return { toasts: p.toasts, on: p.bar().says, quality: await p.quality() };
  },
  // A Chromecast in an intro: Skip is offered, and its count with no player open is cancelled.
  async castSkip() {
    const p = await page({ tvs: [], cast: { now: aCast({ markers: [INTRO, CREDITS], position_s: 70 }) } });
    await p.open();
    await p.pass(100);
    const skip = () => (p.$('[data-skip]').hidden || p.$('[data-skip]').classList.contains('is-leaving') ? null : p.$('[data-skip-text]').textContent);
    const out = { offered: skip() };
    await p.press('[data-skip]');
    await p.pass(400);
    out.pressed = p.cast.did.slice();
    Object.assign(p.cast.now, { position_s: 72, skip_in_s: 4 });
    p.cast.change(null);
    await p.pass(100);
    out.counting = [skip(), p.$('[data-skip]').classList.contains('is-counting')];
    await p.press('[data-skip]');
    await p.pass(100);
    out.kept = [skip(), p.cast.did.slice(out.pressed.length)];
    return out;
  },
  async castUpnext() {
    const p = await page({ tvs: [], cast: { now: aCast() } });
    await p.open();
    Object.assign(p.cast.now, { state: 'upnext', upnext_in_s: 8, next: { rating_key: '9002', label: 'S1 · E5 — Windfall' } });
    p.cast.change(null);
    const out = { card: p.card(), line: p.$('[data-card-line]').textContent };
    await p.pressText('Not now');
    out.waits = p.card();
    await p.pressText('Next episode');
    await p.pass(600);
    out.playing = p.bar().says;
    Object.assign(p.cast.now, { state: 'still', still_in_s: 540 });
    p.cast.change(null);
    out.still = [p.card(), p.$('[data-card-line]').textContent.includes('in 9 minutes'), p.$('[data-card-line]').textContent.includes('paused at the end of The Grafting Knife')];
    out.did = p.cast.did;
    return out;
  },
  async castStop() {
    const p = await page({ tvs: [], cast: { now: aCast() } });
    await p.open();
    await p.pass(600);
    await p.press('[data-stop]');
    await p.pass(600);
    const q = await page({ tvs: [], cast: { now: aCast() } });
    await q.open();
    await q.press('[data-bring]');
    await q.pass(600);
    const r = await page({ tvs: [], cast: { now: aCast(), saved: false } });
    await r.open();
    await r.pass(600);
    await r.press('[data-stop]');
    await r.pass(600);
    return { bar: p.bar().shown, toasts: p.toasts, undos: p.undos.length, did: [p.cast.did, q.cast.did], href: q.win.location.href, said: q.toasts, unsaved: r.toasts };
  },
  // The server takes its time over the place, with another TV playing.
  async castStopSlow() {
    let go;
    const p = await page({ cast: { now: aCast(), hold: new Promise((r) => { go = r; }) } });
    await p.press('[data-other]');
    await p.open();
    await p.press('[data-stop]');
    await p.pass(3000);
    const out = { on: p.bar().says, dead: p.$('[data-stop]').disabled, open: p.isOpen() };
    await p.press('[data-stop]');
    go();
    await p.pass(600);
    await p.pass(300);
    return { ...out, after: [p.isOpen(), p.bar().says], sent: p.sent(), did: p.cast.did, toasts: p.toasts };
  },
  async castLost() {
    const p = await page({ tvs: [], cast: { now: aCast() } });
    await p.open();
    const acts = () => p.acts();
    const lost = (on) => { p.cast.now.lost = on; p.cast.change(null); };
    lost(true);
    const out = { card: p.card(), line: p.line(), retry: !p.$('[data-retry]').hidden, dead: p.$('[data-play]').inert, bar: [p.bar().says] };
    lost(false);
    out.back = p.card();
    out.bar.push(p.bar().says);
    lost(true);
    p.cast.now.position_s = 1268;
    p.cast.end('lost');
    await settle();
    out.over = [p.card(), p.$('[data-card-line]').textContent, acts()];
    // The page was hidden, or asleep, all the while.
    const h = await page({ tvs: [], cast: { now: aCast() } });
    h.doc.hidden = true;
    h.cast.end('lost');
    await h.pass(1000);
    out.hidden = h.bar();
    // Dismissed, back and lost again.
    const d = await page({ tvs: [], cast: { now: aCast() } });
    const turn = async (on) => { d.cast.now.lost = on; d.cast.change(null); await d.pass(300); };
    await turn(true);
    await d.press('[data-dismiss]');
    await d.pass(300);
    out.dismissed = [d.bar().shown];
    await turn(false);
    await turn(true);
    out.dismissed.push(d.bar().shown);
    return out;
  },
  // It ends by itself, something else plays there, or a tab of its own goes on with it.
  async castOver() {
    const over = async (reason, away) => {
      const p = await page({ tvs: [], cast: { now: aCast(), away } });
      await p.open();
      p.cast.end(reason);
      await p.pass(600);
      return { open: p.isOpen(), bar: p.bar().shown, toasts: p.toasts, card: p.card() };
    };
    return { ended: await over('ended'), stopped: await over('stopped'), taken: await over('taken'), elsewhere: await over('ended', true) };
  },
  // What begins later than the page, beside a TV, and with mediaman out of reach.
  async castBeside() {
    const late = await page({ tvs: [], cast: {} });
    const before = late.bar().shown;
    late.cast.now = aCast();
    late.cast.change(null);
    // It ends while the list of TVs is on its way.
    const left = await page({ cast: { now: aCast() } });
    await left.press('[data-other]');
    const held = [];
    const get = left.win.MM.api.get;
    left.win.MM.api.get = async (...a) => { const r = await get(...a); await new Promise((go) => held.push(go)); return r; };
    await left.pass(8000);
    left.cast.end('ended');
    held.forEach((go) => go());
    await settle();
    const ended = await page({ cast: { now: aCast() } });
    await ended.press('[data-other]');
    await ended.pass(1000);
    ended.cast.end('ended');
    await settle();
    // A TV's play ends under the open remote: what else plays has the bar, then and later.
    const after = [];
    for (const when of ['before', 'later']) {
      const t = await page({ cast: { now: when === 'before' ? aCast() : null } });
      await t.open();
      Object.assign(t.api.tvs[0], { play: null, last: { ...aPlay(), reason: 'stopped' } });
      await t.pass(1100);
      if (when === 'later') { t.cast.now = aCast(); t.cast.change(null); }
      await t.pass(600);
      after.push(t.bar().says);
      // The list of TVs does not come.
      const f = await page({ cast: { now: null } });
      await f.open();
      Object.assign(f.api.tvs[0], { play: null, last: { ...aPlay(), reason: 'stopped' } });
      const one = f.win.MM.api.get;
      f.win.MM.api.get = (u, o) => (u.split('?')[0] === '/api/tvs' ? Promise.reject(new Error('down')) : one(u, o));
      await f.pass(1100);
      f.cast.now = aCast();
      f.cast.change(null);
      await f.pass(600);
      after.push(f.bar().says);
    }
    const two = await page({ cast: { now: aCast() } });
    const says = [two.bar().says];
    await two.press('[data-other]');
    says.push(two.bar().says);
    two.api.fail = ['down', 502];
    await two.pass(20000);
    says.push(two.bar().says);
    await two.press('[data-mini-play]');
    return { late: [before, late.bar()], says, after: [left.bar().says, ended.bar().says, ...after], did: two.cast.did, alone: (await page({ tvs: [], cast: {} })).bar().shown };
  },
  // Play on from the remote: what its sheet is told, and what becomes of both TVs.
  async playOn() {
    const make = async (opts) => {
      const p = await page(opts);
      const sheet = { open: false, host: null, cancels: 0 };
      p.win.MM.playOn = { open: (b, host) => { sheet.open = true; sheet.host = host; }, isOpen: () => sheet.open, close: () => { sheet.open = false; }, cancel: () => { sheet.cancels += 1; } };
      await p.open();
      await p.press('#tv-remote [data-play-on]');
      return { p, sheet, host: sheet.host };
    };
    const a = await make();
    const b = a.p.$('#tv-remote [data-play-on]');
    const out = { shown: p_shown(b), on: a.host.on(), at: a.host.before({ id: 8 }), what: a.host.what() };
    function p_shown(n) { return [n.hidden, n.classList.contains('is-on')]; }
    // The TV it is on ends first; then the other has it.
    Object.assign(a.p.api.tvs[0], { play: null, last: { ...aPlay(), reason: 'moved' } });
    await a.p.pass(1100);
    out.between = [a.p.card(), a.p.isOpen()];
    const other = aTv({ id: 8, name: 'Bedroom TV', play: aPlay({ play_id: 'p9' }) });
    a.p.api.tvs.push(other);
    a.host.started(other);
    await settle();
    out.moved = a.p.bar().says;
    const f = await make();
    f.host.before({ id: 8 });
    Object.assign(f.p.api.tvs[0], { play: null });
    await f.p.pass(1100);
    f.host.failed();
    await settle();
    out.failed = [f.p.isOpen(), f.sheet.open];
    const g = await make();
    out.unpressed = g.host.what().asked_s;
    g.host.before({ id: 8 });
    g.host.failed();
    Object.assign(g.p.api.tvs[0], { play: null, last: { ...aPlay(), reason: 'stopped' } });
    await g.p.pass(1400);
    out.failedThenStopped = g.p.toasts.length;
    // Another that plays is not shown while one is moved.
    const m = await make({ cast: { now: aCast() } });
    m.host.before({ id: 8 });
    Object.assign(m.p.api.tvs[0], { play: null, last: { ...aPlay(), reason: 'moved' } });
    await m.p.pass(1100);
    m.p.cast.change(null);
    out.besideMove = m.p.bar().says;
    const none = await page();
    await none.open();
    out.without = none.$('#tv-remote [data-play-on]').hidden;
    const c = await make({ tvs: [], cast: { now: aCast({ subtitle_id: null, next: { rating_key: '9002', label: 'x' } }) } });
    out.cast = [c.host.on(), 'subtitle' in c.host.what()];
    c.p.api.tvs.push(other);
    c.host.started(other);
    await settle();
    out.fromCast = [c.p.cast.did, c.p.bar().says];
    const t = await make({ cast: { now: null } });
    t.p.cast.now = aCast();
    t.host.started({ id: 'cast', name: 'Den' });
    await settle();
    out.toCast = [t.p.bar().says, t.p.toasts];
    const h = await make();
    h.host.here();
    await h.p.pass(600);
    out.here = h.p.win.location.href;
    // Here after all, while another TV is starting: the old one plays still, or has given it up.
    out.calledOff = [];
    for (const given of [false, true]) {
      const o = await make();
      o.host.before({ id: 8 });
      if (given) Object.assign(o.p.api.tvs[0], { play: null, last: { ...aPlay(), reason: 'moved' } });
      await o.p.pass(1100);
      o.host.here();
      await o.p.pass(600);
      out.calledOff.push([o.sheet.cancels, o.p.sent().map((x) => x.kind).join(), o.p.win.location.href]);
    }
    // The next play's end is said again.
    const s = await make();
    s.host.before({ id: 8 });
    s.host.here();
    s.p.api.tvs.push(aTv({ id: 9, name: 'Den', play: aPlay({ play_id: 'p7' }) }));
    await s.p.pass(600);
    s.p.win.MM.tvRemote.open(9);
    await settle();
    Object.assign(s.p.api.tvs[1], { play: null, last: { ...aPlay(), reason: 'stopped' } });
    await s.p.pass(1400);
    out.said = s.p.toasts;
    const u = await make({ tvs: [aTv({ play: aPlay({ state: 'upnext', next: { rating_key: '9002', season: 1, episode: 5, title: 'x' } }) })] });
    u.host.before({ id: 8 });
    out.upnext = [u.host.what().rating_key, u.host.before({ id: 8 })];
    const shows = await make({ tvs: [aTv({ play: aPlay({ subtitle: '11' }) })] });
    out.subtitleShown = shows.host.what().subtitle;
    return out;
  },
  // The real sheet and the remote: here after all, while another TV is starting.
  async calledOff() {
    const paired = () => aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null });
    const begin = async (tv, opts) => {
      const p = await page({ sheet: true, tvs: [aTv()].concat(tv || []), ...opts });
      p.row = (key) => p.press('.play-on [data-key="' + key + '"]');
      p.did = () => p.api.calls.filter((c) => c.method !== 'GET').map((c) => (c.method === 'GO' ? 'go' : c.url.replace('/api/', '') + (c.body && c.body.kind ? ' ' + c.body.kind + ' ' + c.body.play_id : '')));
      await p.open();
      await p.press('#tv-remote [data-play-on]');
      if (tv) await p.row('tv-8');
      return p;
    };
    const out = {};

    const un = await begin(paired(), { hold: [] });
    await un.row('here');
    await un.pass(300); await settle();
    const button = un.$('#tv-remote [data-play-on]');
    out.waits = {
      did: un.did(), says: un.line(), ring: un.seen('[data-ring]'),
      dead: [un.$('[data-bring]').disabled, un.$('[data-stop]').disabled], focus: un.doc.activeElement === button, bar: un.bar().says,
    };
    await un.press('#tv-remote [data-play-on]');
    out.waits.sheets = un.doc.querySelectorAll('.play-on').length;
    un.api.hold.splice(0).forEach((yes) => yes());
    await settle();
    out.stopSent = un.did();
    const held = un.api.hold;
    un.api.hold = null;
    held.splice(0).forEach((yes) => yes());
    await un.pass(100); await settle();
    out.unanswered = un.did();

    const gave = await begin(paired(), { hold: [], gives: true });
    await gave.row('here');
    const gaveHeld = gave.api.hold;
    gave.api.hold = null;
    await gave.pass(1100); await settle();
    gaveHeld.forEach((yes) => yes());
    await gave.pass(1100); await settle();
    out.given = gave.did();

    const no = await begin(paired(), { hold: [] });
    await no.row('here');
    const noHeld = no.api.hold;
    no.api.hold = null;
    no.api.tvs.splice(1);
    noHeld.forEach((yes) => yes());
    await no.pass(100); await settle();
    out.refused = [no.did(), no.toasts];

    const slow = await begin(paired(), { hold: [] });
    await slow.row('here');
    await slow.pass(9900); await settle();
    out.limit = [slow.did()];
    slow.api.hold = null;
    await slow.pass(200); await settle();
    out.limit.push(slow.did());

    const castOn = async () => {
      const p = await begin(null, {});
      p.win.MM.playOn.register({ id: 'cast', label: 'Chromecast', icon: 'x', available: () => true, start: (what) => what.open().then(() => new Promise(() => {})) });
      await p.row('cast');
      await settle();
      await p.row('here');
      await p.pass(300); await settle();
      return p;
    };
    const cast = await castOn();
    out.cast = [cast.did()];
    cast.pages.forEach((yes) => yes());
    await cast.pass(100); await settle();
    out.cast.push(cast.did());

    // Until a TV is chosen in the browser's own list there is none to wait for.
    const list = await begin(null, {});
    list.win.MM.playOn.register({ id: 'cast', label: 'Chromecast', icon: 'x', available: () => true, start: () => new Promise(() => {}) });
    await list.row('cast');
    await list.row('here');
    await list.pass(100); await settle();
    out.unchosen = list.did();
    return out;
  },
  // The real sheet: what it asks before it takes a TV from someone, in the order it draws it.
  async takeOrder() {
    const begin = async () => {
      const p = await page({ sheet: true, tvs: [aTv(), aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null })] });
      p.row = (key) => p.press('.play-on [data-key="' + key + '"]');
      await p.open();
      await p.press('#tv-remote [data-play-on]');
      return p;
    };
    const keys = (p) => p.doc.querySelectorAll('.play-on button[data-key]').map((b) => b.getAttribute('data-key'))
      .filter((k) => k === 'take' || k === 'unsay');
    const busy = await begin();
    busy.api.refuse = 'in_use';
    await busy.row('tv-8');
    // The remote's sheet offers no pairing: another page's does.
    const pair = await page({ sheet: true, tvs: [aTv(), aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null })] });
    const btn = pair.doc.createElement('button');
    pair.doc.body.appendChild(btn);
    pair.win.MM.playOn.open(btn, { what: () => ({ rating_key: '9001', position_s: 0 }) });
    await settle();
    await pair.press('.play-on [data-key="pair"]');
    pair.api.fail = ['in_use', 409];
    const code = pair.$('.play-on [data-key="code"]');
    code.value = '123456';
    await pair.on('.play-on [data-key="code"]', 'input', {});
    await settle();
    return { busy: keys(busy), pair: keys(pair), focus: pair.doc.activeElement.getAttribute('data-key') };
  },
  // The sheet: what it asks before it plays over a film of someone the TV is paired with too.
  async takeNamed() {
    const p = await page({ sheet: true, tvs: [aTv(), aTv({ id: 8, kind: 'page', name: 'Bedroom', play: null })] });
    await p.open();
    await p.press('#tv-remote [data-play-on]');
    p.api.refuse = 'in_use';
    p.api.refusal = { error: 'in_use', playing: true, by: 'maren', title: 'Dune' };
    await p.press('.play-on [data-key="tv-8"]');
    const take = p.$('.play-on [data-key="take"]');
    return { said: p.$('.play-on').textContent, take: take.textContent, primary: take.className.includes('btn--primary') };
  },
  async paintsTitles() {
    const p = await page();
    const b = p.doc.createElement('button');
    b.setAttribute('data-play-on-key', '9001');
    const c = p.doc.createElement('button');
    c.setAttribute('data-play-on-key', '42');
    p.doc.body.appendChild(b);
    p.doc.body.appendChild(c);
    await p.pass(5100);
    const look = () => [b.classList.contains('is-on'), b.getAttribute('aria-label'), c.classList.contains('is-on'), p.win.MM.tvRemote.plays('9001')];
    const out = [look()];
    await p.open();
    p.api.tvs[0].play.state = 'ended';
    await p.pass(1100);
    return out.concat([look()]);
  },
  async noVolume() {
    const p = await page({ tvs: [aTv({ can_volume: false })] });
    await p.open();
    const out = { slider: !p.$('[data-vol]').hidden };
    await p.press('[data-menu="more"]');
    out.words = p.$('[data-po-note]').textContent.includes('Volume: this TV sets it with its own remote.');
    return out;
  },
  async opens() {
    const p = await page({ tvs: [aTv({ play: null })] });
    const playroom = aTv({ id: 9, name: 'Playroom', play: aPlay({ state: 'starting' }) });
    p.api.tvs.push(playroom);
    p.win.MM.tvRemote.open(playroom);
    await settle();
    const given = { open: p.isOpen(), on: p.$('[data-hint]').textContent };
    const q = await page();
    q.win.MM.tvRemote.open(7);
    await settle();
    return { given, byId: q.isOpen() };
  },
  // A read sent on to a page, a command refused for a password to change, and a session that has gone.
  async sentAway() {
    const out = {};
    for (const [why, still] of [['redirect', false], ['redirect', true], ['refused', false], ['signedOut', false], ['signedOutOddPath', false]]) {
      const p = await page(why === 'signedOutOddPath' ? { pathname: '//evil.example/watch' } : { still });
      await p.pass(5100);
      await p.open();
      if (why === 'redirect') p.api.away = '/force-password-change';
      if (/^signedOut/.test(why)) p.api.fail = ['http_401', 401];
      if (why === 'refused') {
        p.api.refuse = 'http_403';
        p.api.refusal = { detail: 'password_change_required', message: 'You must change your password before continuing.', redirect: '/force-password-change' };
        await p.press('[data-play]');
      } else await p.pass(1100);
      const leaving = p.$('#tv-remote').classList.contains('is-leaving');
      const before = p.win.location.href;
      await p.pass(300);
      const reads = p.reads().length;
      await p.pass(30000);
      out[why + (still ? 'Still' : '')] = { leaving, before, href: p.win.location.href, hidden: p.$('#tv-remote').hidden, toasts: p.toasts, asksOn: p.reads().length - reads };
    }
    return out;
  },
  // On the page a read is sent on to, the remote stays there and asks no more.
  async onTheWayPage() {
    const out = {};
    for (const [here, more] of [['/force-password-change', { away: '/force-password-change' }], ['/login', { fail: ['http_401', 401] }]]) {
      const p = await page({ pathname: here, ...more });
      await p.pass(30000);
      out[here] = { went: p.win.location.href, reads: p.reads().length };
    }
    return out;
  },
  // Opened again while it closes, onto a TV where nothing plays.
  async reopenedClosing() {
    const out = {};
    for (const still of [false, true]) {
      const p = await page({ still });
      await p.pass(5100);
      await p.open();
      await p.press('[data-close]');
      p.win.MM.tvRemote.open(aTv({ play: null }));
      await settle();
      const early = p.toasts.length;
      await p.pass(400);
      out[still ? 'still' : 'moves'] = { early, toasts: p.toasts, over: p.overRemote };
    }
    return out;
  },
};

/* ── typing a TV's search from the phone ── */

// Living room shows the app with nothing playing; Ana is chosen on it.
const browsing = (more) => aTv({ play: null, viewer: { id: 2, name: 'Ana' }, search_asked: false, ...more });

Object.assign(scenarios, {
  // The TV asks: the box comes by itself, says who watches, and sends the words once typing rests.
  async typeAsked() {
    const p = await page({ tvs: [browsing()] });
    const before = { box: p.seen('#tv-ask'), reads: p.reads().length };
    await p.pass(30000);
    const readsIdle = p.reads().length;
    p.api.tvs[0].search_asked = true;
    await p.pass(2000);
    const box = { shown: p.seen('#tv-ask'), title: p.$('[data-ask-title]').textContent, who: p.$('[data-ask-who]').textContent };
    const field = p.$('[data-ask-text]');
    for (const text of ['d', 'du', 'dun']) { field.value = text; await p.on('[data-ask-text]', 'input'); await p.pass(100); }
    const whileTyping = p.sent().length;
    await p.pass(300);
    const sent = p.api.calls.filter((c) => c.method === 'POST').map((c) => [c.url, c.body]);
    // It runs out on the TV: the box goes as the page next hears of it.
    p.api.tvs[0].search_asked = false;
    await p.pass(6000);
    return { before, readsIdle, box, whileTyping, sent, after: p.seen('#tv-ask'), toasts: p.toasts };
  },
  // The box opens on what was typed for the ask so far, which is not sent back.
  async typeSeeded() {
    const p = await page({ tvs: [browsing({ search_asked: true, search_text: 'the bl' })] });
    await p.pass(1000);
    return { value: p.$('[data-ask-text]').value, posts: p.api.calls.filter((c) => c.method === 'POST').length };
  },
  // Words typed on the TV itself show in the box; the phone's own words, once sent, stay.
  async typeFromTv() {
    const p = await page({ tvs: [browsing({ search_asked: true, search_text: 'du' })] });
    await p.pass(1000);
    p.api.tvs[0].search_text = 'dune';
    await p.pass(5000);
    const fromTv = p.$('[data-ask-text]').value;
    const field = p.$('[data-ask-text]');
    field.value = 'dune p';
    await p.on('[data-ask-text]', 'input');
    await p.pass(5000);
    const posts = p.api.calls.filter((c) => c.method === 'POST').map((c) => c.body.text);
    return { fromTv, mine: field.value, posts };
  },
  // A phone's keyboard covers the window's foot: the box stands above it, and goes back with it.
  async typeKeyboard() {
    const p = await page({ tvs: [browsing({ search_asked: true })] });
    const box = p.$('#tv-ask');
    const keyboard = (height, top) => {
      Object.assign(p.win.visualViewport, { height, offsetTop: top });
      (p.win.visualViewport.listeners.resize || []).forEach((fn) => fn());
      return [box.style['--kbd'], box.classList.contains('is-kbd')];
    };
    return { up: keyboard(500, 0), scrolled: keyboard(450, 50), down: keyboard(800, 0) };
  },
  // Words sent after the ask ran out close the box and say so.
  async typeLate() {
    const p = await page({ tvs: [browsing({ search_asked: true })] });
    p.api.tvs[0].search_asked = false;
    const field = p.$('[data-ask-text]');
    field.value = 'alien';
    await p.on('[data-ask-text]', 'input');
    await p.pass(300);
    return { shown: p.seen('#tv-ask'), toasts: p.toasts };
  },
  // With nobody chosen on any TV, nothing playing and nothing asked, the page asks once only.
  async typeIdle() {
    const p = await page({ tvs: [aTv({ play: null, viewer: null, search_asked: false })] });
    await p.pass(120000);
    return { box: p.seen('#tv-ask'), reads: p.reads().length };
  },
  // A TV in the app is watched for only while the page is seen: hidden, no reads; seen again, they come back.
  async typeHidden() {
    const p = await page({ tvs: [browsing()] });
    p.doc.hidden = true;
    p.doc.listeners.visibilitychange.forEach((fn) => fn());
    const was = p.reads().length;
    await p.pass(120000);
    const whileHidden = p.reads().length - was;
    p.doc.hidden = false;
    p.doc.listeners.visibilitychange.forEach((fn) => fn());
    await p.pass(30000);
    return { whileHidden, after: p.reads().length - was };
  },
  // A title someone else started from the TV says so on the remote.
  async startedOnTv() {
    const p = await page({ tvs: [aTv({ play: aPlay({ mine: false, by: 'Ana', started_by: 'Ana', via: 'tv' }) })] });
    await p.open();
    return p.$('[data-hint]').textContent;
  },
});

// The episodes either side, the skips' sum, the keys, and the first remote's word.
const BEFORE = { rating_key: '9000', season: 1, episode: 3, title: 'Seeds' };
Object.assign(scenarios, {
  // Previous and Next from the remote: each starts its episode, says which, and Undo goes back.
  async episodes() {
    const out = {};
    for (const [name, sel] of [['previous', '[data-prev]'], ['next', '[data-next]'], ['previousKey', 'P'], ['nextKey', 'N']]) {
      const p = await page({ tvs: [aTv({ play: aPlay({ previous: BEFORE, next: NEXT, subtitle: 'off', quality: 'low', autoplay: false }) })] });
      await p.open();
      await p.pass(1000);
      if (sel.length === 1) p.key('[data-seek]', sel); else await p.press(sel);
      await p.pass(1000);
      const posts = () => p.api.calls.filter((c) => c.method === 'POST').map((c) => [c.url, c.body]);
      out[name] = { posts: posts(), toasts: p.toasts };
      await p.undos[0]();
      await p.pass(1000);
      out[name].undone = posts().slice(1);
    }
    return out;
  },
  // A poll that starts after the step overtakes its answer: Undo still names the play the step started.
  async undoOvertaken() {
    const p = await page({ tvs: [aTv({ play: aPlay({ previous: BEFORE, next: NEXT }) })] });
    await p.open();
    await p.pass(1000);
    p.api.hold = [];
    await p.press('[data-next]');
    await p.pass(5000);
    const polled = p.api.calls.filter((c) => c.method === 'GET').length;
    p.api.hold.forEach((release) => release());
    p.api.hold = null;
    await p.pass(1000);
    const offered = p.undos.length;
    if (offered) await p.undos[0]();
    await p.pass(1000);
    return { offered, polled: polled > 1, undone: p.api.calls.filter((c) => c.method === 'POST').slice(1).map((c) => [c.url, c.body]) };
  },
  // A step whose answer shows the play it left is offered no Undo.
  async undoOfNothing() {
    const p = await page({ tvs: [aTv({ play: aPlay({ previous: BEFORE, next: NEXT }) })] });
    await p.open();
    await p.pass(1000);
    p.api.keepsPlay = true;
    await p.press('[data-next]');
    await p.pass(1000);
    return { toasts: p.toasts, undos: p.undos.length };
  },
  // What the transport offers of the episodes either side, as the play is a film, the first
  // episode, someone else's or one not steerable now.
  async episodeButtons() {
    const out = {};
    const plays = {
      both: aPlay({ previous: BEFORE, next: NEXT }),
      first: aPlay({ previous: null, next: NEXT }),
      film: aPlay({ season: null, episode: null, episode_title: null }),
      theirs: aPlay({ previous: BEFORE, next: NEXT, mine: false, by: 'maren' }),
      buffering: aPlay({ previous: BEFORE, next: NEXT, state: 'buffering' }),
    };
    for (const [name, play] of Object.entries(plays)) {
      const p = await page({ tvs: [aTv({ play })] });
      await p.open();
      const of = (sel) => [p.$(sel).classList.contains('is-away') ? 'away' : p.$(sel).inert ? 'dead' : 'live', p.$(sel).getAttribute('aria-label')];
      out[name] = { prev: of('[data-prev]'), next: of('[data-next]') };
      await p.press('[data-prev]');
      await p.pass(1000);
      out[name].sent = p.api.calls.filter((c) => c.method === 'POST').length;
    }
    return out;
  },
  // On a Chromecast the episode before is the sender's own to start, and Undo goes on to the one left.
  async castPrevious() {
    const p = await page({ tvs: [], cast: { now: aCast({ previous: BEFORE, next: { rating_key: '9002', label: 'S1 · E5 — Windfall' } }) } });
    await p.open();
    await p.pass(600);
    const label = p.$('[data-prev]').getAttribute('aria-label');
    await p.press('[data-prev]');
    await p.pass(600);
    const out = { label, did: p.cast.did.slice(), toasts: p.toasts, sent: p.sent() };
    await p.undos[0]();
    await p.pass(600);
    out.undone = p.cast.did.slice(out.did.length);
    return out;
  },
  // Undo of a step is for the play the step started: it names it, and where something else plays
  // by then, says so and starts nothing.
  async undoAfterChange() {
    const out = {};
    const p = await page({ tvs: [aTv({ play: aPlay({ previous: BEFORE, next: NEXT }) })] });
    await p.open();
    await p.pass(1000);
    await p.press('[data-next]');
    await p.pass(1000);
    p.api.refuse = 'stale';
    await p.undos[0]();
    await p.pass(1000);
    out.tv = p.toasts.slice(1);
    const c = await page({ tvs: [], cast: { now: aCast({ previous: BEFORE, next: NEXT }) } });
    await c.open();
    await c.pass(600);
    await c.press('[data-prev]');
    await c.pass(600);
    const did = c.cast.did.length;
    c.cast.now.rating_key = '777';
    c.cast.change(null);
    await c.pass(2000);
    await c.undos[0]();
    await c.pass(600);
    out.cast = { toasts: c.toasts.slice(1), started: c.cast.did.length - did };
    return out;
  },
  // Presses in a row add up, said over the bar, and start again after a rest.
  async skipSum() {
    const p = await page();
    await p.open();
    const sum = () => [p.$('[data-sum]').textContent, p.$('[data-sum]').classList.contains('is-on')];
    for (let i = 0; i < 3; i++) await p.press('[data-fwd30]');
    const out = { forward: sum() };
    await p.pass(2000);
    await p.press('[data-back10]');
    await p.press('[data-back10]');
    out.back = sum();
    await p.pass(2000);
    out.sent = p.sent().map((b) => b.position_s);
    return out;
  },
  // M mutes the TV, and ? opens More with the keys in it.
  async keys() {
    const p = await page({ mouse: true });
    await p.open();
    p.key('[data-seek]', 'm');
    await p.pass(400);
    const out = { sent: p.sent().map((b) => b.kind) };
    p.key('[data-seek]', '?');
    out.more = [p.seen('[data-po]'), p.$('[data-po-title]').textContent, !p.$('[data-po-keys]').hidden];
    return out;
  },
  // The first remote ever opened says that the TV carries on, for a while; the next does not.
  async hintOnce() {
    const p = await page({ fresh: true });
    await p.open();
    const out = { first: p.line() };
    await p.pass(7000);
    out.after = p.line();
    await p.press('[data-close]');
    await p.pass(1000);
    await p.open();
    out.again = p.line();
    return out;
  },
  // The bubble over a dragged bar says how far it moves, back or on.
  async dragBy() {
    const p = await page();
    await p.open();
    const by = () => p.$('[data-bubble-by]').textContent;
    await p.on('[data-seek]', 'pointerdown', { clientX: 500 });
    const out = [by()];
    await p.on('[data-seek]', 'pointermove', { clientX: 300 });
    out.push(by());
    return out;
  },
  // A finger drawn up the bar opens the remote; one on its buttons does not.
  async lift() {
    const out = {};
    for (const [name, target] of [['bar', '[data-open]'], ['button', '[data-mini-play]']]) {
      const p = await page();
      const bar = p.$('#tv-mini');
      const fire = (type, y) => (bar.listeners[type] || []).forEach((fn) => fn({ pointerType: 'touch', pointerId: 1, clientY: y, target: p.$(target) }));
      fire('pointerdown', 800);
      fire('pointermove', 790);
      const early = p.isOpen();
      fire('pointermove', 760);
      await settle();
      out[name] = [early, p.isOpen()];
    }
    return out;
  },
});

/* The rows of More's quality list: what each says, and whether it is ticked. */
async function qualityRows(opts) {
  const p = await page(opts);
  await p.open();
  await p.press('[data-menu="more"]');
  return p.doc.querySelectorAll('[data-po-list] [aria-checked]').map((row) => [row.textContent.trim(), row.getAttribute('aria-checked') === 'true']);
}

scenarios.qualities = async () => ({
  never: await qualityRows({ tvs: [aTv({ play: aPlay({ quality: undefined }) })] }),
  converted: await qualityRows({ tvs: [aTv({ play: aPlay({ quality: 'original', copied: null }) })] }),
  tooBig: await qualityRows({ tvs: [aTv({ play: aPlay({ quality: 'original', copied: null, original_why: 'too_big_to_level' }) })] }),
  cast: await qualityRows({ tvs: [], cast: { now: aCast({ quality: 'auto' }) } }),
});

/* The address each picture on the remote is asked at: the playing episode's and the next one's. */
scenarios.pictures = async () => {
  const src = (p, sel) => p.$(sel).src;
  const p = await page();
  await p.open();
  const out = { hero: src(p, '[data-art]'), mini: src(p, '[data-mini-art]') };
  p.api.tvs[0].play = aPlay({ state: 'upnext', upnext_in_s: 8, next: { rating_key: '9002', season: 1, episode: 5, title: 'Windfall' } });
  await p.pass(1000);
  out.next = src(p, '[data-card-pic]');
  const film = await page({ tvs: [aTv({ play: aPlay({ season: null, episode: null, episode_title: null }) })] });
  await film.open();
  out.film = src(film, '[data-art]');
  out.filmMini = src(film, '[data-mini-art]');
  return out;
};

scenarios[process.argv[2]](...process.argv.slice(3)).then((out) => console.log(JSON.stringify(out)));
