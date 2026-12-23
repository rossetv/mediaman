// Runs the real tv.js against a fake TV browser, with a clock it steps, and prints one scenario's
// outcome as JSON. Usage: node --expose-internals tv_harness.js <scenario> [argument]
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const WEB = path.resolve(__dirname, '../../../../src/mediaman/web/static');
const SOURCE = fs.readFileSync(path.join(WEB, 'js/tv.js'), 'utf8');
const template = (name) => fs.readFileSync(path.join(WEB, '../templates', name), 'utf8');
// What the stage holds as the page is opened.
const STAGE = template('tv.html').match(/<main id="s">(.*?)<\/main>/s)[1]
  .replace(/\{% include "([^"]+)" %\}/g, (all, name) => template(name)).replace(/\{#.*?#\}/gs, '');
// The TV app's own markup, as tv.html has it, and its files in the order the page's bundle joins them.
const APP_MARKUP = template('tv.html').match(/<div id="tva".*?(?=\n\s*<script)/s)[0]
  .replace(/\{% include "([^"]+)" %\}/g, (all, name) => template(name)).replace(/\{#.*?#\}/gs, '');
// The classes the page's root opens with.
const ROOT_CLASS = (template('tv.html').match(/<html[^>]* class="([^"]*)"/) || ['', ''])[1];
const APP_FILES = fs.readFileSync(path.join(WEB, '../bundles.py'), 'utf8').match(/js\/tv\/[\w-]+\.js/g);
const { parse, appDocument } = require('./tv_dom');

// `full`: the browser has the Fullscreen API and goes full screen a moment after it is asked;
// 'refuse' is one that rejects the request, 'webkit' one with only the prefixed API and
// 'webkitOld' one with only the older prefixed API, whose S is a capital. `version`: of the
// scripts the page was loaded with; `base`: the address it is told to show.
// `app`: the TV app's files run too, after tv.js, but for `app.omit`, then `app.script` (a test's own screens).
// `can`: what canPlayType answers of each type, where it is not 'maybe' of all.
// `cues`: the browser can draw text tracks over the video, as one of Chrome's.
function tv({ kept = null, plays = true, full = false, version, base = 'https://mediaman.example', app = null, can = null, cues = false, media = null } = {}) {
  const order = [];
  let time = 1e12;
  let timers = [];
  let ids = 0;
  const later = (fn, ms, every) => { timers.push({ id: ids += 1, at: time + (ms || 0), fn, every }); return ids; };
  const store = kept ? { 'mm-tv': kept } : {};
  const errors = [];
  const sent = [];
  const answers = {};
  const nodes = {};
  // Once `traceOn()`, what is done to each node drawn after, in turn: its classes, its styles, and
  // each read of its layout.
  const trace = [];
  let tracing = false;
  // Each class a node was given, in turn.
  const classed = (node) => {
    let now = '';
    node.classes = [];
    Object.defineProperty(node, 'className', { get: () => now, set(v) { now = v; node.classes.push(v); if (node.traced) trace.push(node.id + ' class ' + v); } });
    return node;
  };
  const traced = (node) => {
    if (!tracing) return node;
    const style = {};
    node.traced = true;
    node.style = new Proxy(style, { set(o, k, v) { o[k] = v; trace.push(node.id + ' ' + String(k) + ' ' + v); return true; } });
    Object.defineProperty(node, 'offsetWidth', { get() { trace.push(node.id + ' read'); return 0; } });
    return node;
  };
  const element = () => ({
    innerHTML: '', className: '', style: {}, attrs: {}, children: [], on: {},
    setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] === undefined ? null : this.attrs[k]; },
    removeAttribute(k) { delete this.attrs[k]; if (k === 'id') this.id = ''; if (k === 'src') this.gone = true; },
    addEventListener(k, fn) { (this.on[k] = this.on[k] || []).push(fn); },
    appendChild(n) { this.children.push(n); return n; },
    insertBefore(n) { this.children.unshift(n); return n; },
    getElementsByTagName: () => [],
  });
  const video = Object.assign(element(), {
    paused: true, ended: false, volume: 1, muted: false, seeking: false, duration: 2880, videoWidth: 0, videoHeight: 0, calls: [], refuse: false,
    canPlayType: (type) => (can ? can(type) : plays ? 'maybe' : ''),
    // Its picture is gone as it is loaded anew, and its size is known again with its metadata.
    load() { this.paused = true; this.time = 0; this.videoWidth = this.videoHeight = 0; },
    // `refuse`: true refuses every play() before a key; 'sound' only one with sound, as most browsers do.
    play() { this.calls.push('play'); order.push('play'); if (this.refuse && !(this.refuse === 'sound' && this.muted)) return Promise.reject(Object.assign(new Error('no'), { name: 'NotAllowedError' })); this.paused = false; return undefined; },
    pause() { this.calls.push('pause'); this.paused = true; },
    fire(type) { if (type === 'loadedmetadata') Object.assign(this, { videoWidth: 1920, videoHeight: 800 }); (this.on[type] || []).forEach((fn) => fn({})); },
  });
  // A seek lands `land` seconds off, and the event that tells of it comes a moment later.
  video.sets = [];
  video.time = 0;
  Object.defineProperty(video, 'currentTime', {
    get() { return this.time; },
    // `early`: so many seeks a browser refuses, as some do before they can play.
    set(v) { if (this.early > 0) { this.early -= 1; throw new Error('too early'); } this.sets.push(v); if (this.inert) return; if (this.slow) { this.seeking = true; later(() => { this.seeking = false; this.time = v + this.slow; }, 300); return; } this.time = v + (this.land || 0); if (this.land) later(() => this.fire('seeked'), 3); },
  });
  Object.defineProperty(video, 'src', { get() { return this.attrs.src; }, set(v) { this.attrs.src = v; } });
  if (cues) {
    video.tracks = [];
    video.addTextTrack = (kind, label, language) => {
      const track = { kind, label, language, mode: 'hidden', cues: [], activeCues: [] };
      track.addCue = (cue) => { track.cues.push(cue); };
      track.removeCue = (cue) => { track.cues = track.cues.filter((c) => c !== cue); };
      video.tracks.push(track);
      return track;
    };
  }
  nodes.v = video;
  nodes.s = element();
  // The skip note's place, over every page drawn on the stage.
  nodes.k = element();
  nodes.sk = Object.assign(element(), { id: 'sk' });
  // The wait's pill, beside the note, and the film's last picture, held under the stage.
  nodes.nw = classed(element());
  nodes.fr = Object.assign(classed(element()), { getContext: () => ({ drawImage() {} }) });
  // The page before: what was drawn on the stage, moved with the nodes it had.
  nodes.o = Object.assign(element(), {
    held: [],
    appendChild(page) { this.innerHTML = page.html; this.held = page.nodes; drawn(''); },
    getElementsByTagName() { return this.held; },
  });
  let html = '', draws = 0;
  const drawn = (text) => {
    html = text;
    draws += 1;
    Object.keys(nodes).forEach((id) => { if (!FIXED.includes(id)) delete nodes[id]; });
  };
  Object.defineProperty(nodes.s, 'innerHTML', { get: () => html, set: drawn });
  // The stage with what the page wrote into its line of who watches the film.
  const whole = () => html.replace('id="wh"></div>', () => 'id="wh">' + ((nodes.wh && nodes.wh.innerHTML) || '') + '</div>');
  // The pictures drawn on the stage, each with what the page set on it.
  let pictures = [];
  nodes.s.getElementsByTagName = (tag) => {
    if (tag !== 'img') return [];
    pictures = (whole().match(/<img [^>]*>/g) || []).map((markup) => ({ src: markup.match(/src="([^"]*)"/)[1].replace(/&#38;/g, '&'), className: '' }));
    return pictures;
  };
  Object.defineProperty(nodes.s, 'firstChild', {
    get: () => (html ? { html: whole(), nodes: Object.keys(nodes).filter((id) => !FIXED.includes(id)).map((id) => nodes[id]) } : null),
  });
  const body = Object.assign(element(), { attrs: { 'data-base': base, 'data-hls': '/hls.js' } });
  if (version) body.attrs['data-v'] = version;
  const reloads = [];
  const appDoc = app ? appDocument((e) => document.onclick && document.onclick(e)) : null;
  if (appDoc) parse(appDoc, APP_MARKUP, appDoc.body);
  if (appDoc) appDoc.documentElement.className = ROOT_CLASS;
  // What is drawn on the page is found by its id while it is drawn.
  const document = {
    body, createElement: (tag) => (appDoc ? appDoc.createElement(tag) : element()), on: {}, opts: {},
    addEventListener(k, fn, opts) { (this.on[k] = this.on[k] || []).push(fn); if (/wheel/.test(k)) this.opts[k] = opts; },
    // Only a key made by the page: the browser's own are sent by `press` and `key`.
    dispatchEvent(e) {
      made.push(e.key);
      let stopped = false;
      e.stopPropagation = () => { stopped = true; };
      e.preventDefault = () => {};
      (this.on[e.type] || []).forEach((fn) => fn(e));
      if (!stopped && this['on' + e.type]) this['on' + e.type](e);
    },
    querySelector(selector) {
      if (selector === '.mid') return { outerHTML: STAGE };
      if (selector === '.brand') return { outerHTML: STAGE.match(/<div class="brand">.*?<\/div>/s)[0] };
      return null;
    },
    getElementById(id) {
      if (FIXED.includes(id)) return nodes[id];
      if (appDoc && !nodes.s.innerHTML.includes('id="' + id + '"')) return appDoc.getElementById(id);
      if (!nodes.s.innerHTML.includes('id="' + id + '"')) return null;
      return (nodes[id] = nodes[id] || traced(Object.assign(classed(element()), { id, nodeType: 1, focus() { if (document.activeElement === this) return; document.activeElement = this; (document.on.focus || []).forEach((fn) => fn({ target: this })); } })));
    },
  };
  const fullAsks = [], made = [];
  const prefixed = full === 'webkit' || full === 'webkitOld';
  const changed = () => (document.on[prefixed ? 'webkitfullscreenchange' : 'fullscreenchange'] || []).forEach((fn) => fn({}));
  const inFull = { webkit: 'webkitFullscreenElement', webkitOld: 'webkitCurrentFullScreenElement' }[full] || 'fullscreenElement';
  const ask = { webkit: 'webkitRequestFullscreen', webkitOld: 'webkitRequestFullScreen' }[full] || 'requestFullscreen';
  document.documentElement = appDoc ? appDoc.documentElement : element();
  if (full) {
    if (!prefixed) document.fullscreenEnabled = true;
    document[inFull] = null;
    document.documentElement[ask] = function () {
      fullAsks.push(this === document.documentElement ? 'root' : 'other');
      order.push('full');
      if (full === 'refuse') return { then(ok, no) { later(() => no(new Error('no')), 10); } };
      later(() => { document[inFull] = this; changed(); }, 50);
      return { then() {} };
    };
  }
  class XMLHttpRequest {
    open(method, url, async) { Object.assign(this, { method, url, async, headers: {} }); }
    setRequestHeader(k, v) { this.headers[k] = v; }
    getResponseHeader() { return this.retry || null; }
    abort() {}
    send(text) {
      const call = { path: this.url.replace('/api/tv/device/', ''), token: this.headers['X-TV-Token'], body: text === undefined ? null : JSON.parse(text), method: this.method };
      sent.push(call);
      // A subtitle's windows are answered by `answers.vtt`, as text.
      const vtt = /\.vtt(\?|$)/.test(call.path);
      // A playlist and a segment are answered as they are given, as text too.
      const raw = vtt || /\.(m3u8|ts)(\?|$)/.test(call.path);
      const give = vtt ? answers.vtt : answers[call.path];
      const answer = typeof give === 'function' ? give(call) : give;
      if (answer === undefined) return;
      later(() => {
        const [status, data, retry] = Array.isArray(answer) ? answer : [200, answer];
        Object.assign(this, { readyState: 4, status, retry, responseText: data === null ? '' : raw ? data : JSON.stringify(data) });
        this.onreadystatechange();
      }, (Array.isArray(answer) && answer[3]) || 1);
    }
  }
  let skew = 0;
  class FixedDate extends Date { static now() { return time + skew; } }
  const localStorage = { getItem: (k) => (k in store ? store[k] : null), setItem(k, v) { store[k] = v; }, removeItem(k) { delete store[k]; } };
  const ctx = {
    VTTCue: cues ? class VTTCue { constructor(startTime, endTime, text) { Object.assign(this, { startTime, endTime, text }); } } : undefined,
    document, XMLHttpRequest, localStorage, Date: FixedDate, location: { protocol: 'https:', host: 'x', reload() { reloads.push(time); } },
    setTimeout: (fn, ms) => later(fn, ms), clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
    setInterval: (fn, ms) => later(fn, ms, ms), unescape, encodeURIComponent, innerWidth: 1920, innerHeight: 1080,
  };
  ctx.window = ctx;
  // `media`: whether each media query matches, where the browser has matchMedia.
  if (media) ctx.matchMedia = (query) => ({ matches: media(query) });
  ctx.KeyboardEvent = class { constructor(type, init) { Object.assign(this, init, { type }); } };
  // The browser the app needs: history that answers back() with popstate, frames, window events.
  const hist = { entries: [null], at: 0, backs: 0 };
  const winOn = {};
  const fireWin = (type, e) => (winOn[type] || []).slice().forEach((fn) => fn(e || {}));
  if (app) {
    ctx.history = {
      get state() { return hist.entries[hist.at]; },
      pushState(state) { hist.entries.length = hist.at + 1; hist.entries.push(state); hist.at += 1; },
      back() { hist.backs += 1; if (hist.at > 0) later(() => { hist.at -= 1; fireWin('popstate', { state: hist.entries[hist.at] }); }, 5); },
    };
    ctx.addEventListener = (type, fn) => { (winOn[type] = winOn[type] || []).push(fn); };
    ctx.requestAnimationFrame = (fn) => later(fn, 16);
    ctx.console = { error: (e) => errors.push('app: ' + (e && e.message || e)), log() {} };
  }
  // A key as a browser sends it: the app's listeners on the way down first, then tv.js's.
  const press = (code, more = {}) => {
    let stopped = false;
    const e = { keyCode: code, preventDefault() { this.prevented = true; }, stopPropagation() { stopped = true; }, ...more };
    (document.on.keydown || []).forEach((fn) => fn(e));
    if (!stopped) document.onkeydown(e);
    return e;
  };
  return {
    sent, answers, video, store, fullAsks, made, order, reloads, trace,
    traceOn() { tracing = true; },
    leaveFull() { document[inFull] = null; changed(); },
    // The TV goes to standby, or comes back from it.
    hide(hidden) { document.hidden = hidden; (document.on.visibilitychange || []).forEach((fn) => fn({})); },
    ov: () => (document.getElementById('ov') || {}).className,
    // `late`: the page's DOMContentLoaded waits for parsed(), as on a TV whose first poll is in before it.
    run({ late = false } = {}) {
      const context = vm.createContext(ctx);
      vm.runInContext(SOURCE, context);
      if (!app) vm.runInContext(fs.readFileSync(path.join(WEB, 'js/tv/adapt.js'), 'utf8'), context, { filename: 'js/tv/adapt.js' });
      if (app) {
        APP_FILES.filter((f) => f !== app.omit).forEach((f) => vm.runInContext(fs.readFileSync(path.join(WEB, f), 'utf8'), context, { filename: f }));
        if (app.script) vm.runInContext(app.script, context);
        if (!late) this.parsed();
      }
      return this;
    },
    parsed() { (document.on.DOMContentLoaded || []).forEach((fn) => fn({})); },
    appDoc, hist, errors, win: ctx, press, fireWin,
    // A pointer's move over a node, at x, y.
    hover(node, x, y = 0, more = {}) {
      const e = { target: node, clientX: x, clientY: y, ...more };
      (document.on.mousemove || []).forEach((fn) => fn(e));
      document.onmousemove(e);
    },
    wheelApp(deltaY, more) { (document.on.wheel || []).forEach((fn) => fn({ deltaY, preventDefault() {}, ...more })); },
    qr: (text) => ctx.window.MMTv.qr(text),
    // Steps the clock, and lets what was promised come.
    async step(ms) {
      const until = time + ms;
      for (;;) {
        await Promise.resolve();
        const due = timers.filter((t) => t.at <= until).sort((a, b) => a.at - b.at || a.id - b.id)[0];
        if (!due) break;
        const from = time;
        time = Math.max(time, due.at);
        if (!video.paused && video.attrs.src && !video.stuck) video.time += (time - from) / 1000;
        if (due.every) due.at = time + due.every; else timers = timers.filter((t) => t !== due);
        // As in a browser, what throws ends itself alone.
        try { due.fn(); } catch (e) { errors.push(e.message); }
      }
      if (!video.paused && video.attrs.src && !video.stuck) video.time += (until - time) / 1000;
      time = until;
      return this;
    },
    jump(ms) { skew += ms; },
    style: (id) => (document.getElementById(id) || {}).style,
    node: (id) => document.getElementById(id),
    held: () => (document.activeElement || {}).id,
    point: (id, x) => document.onmousemove({ target: { nodeType: 3, parentNode: document.getElementById(id) }, clientX: x, clientY: 0 }),
    click: (id) => document.onclick({ target: document.getElementById(id) }),
    clickPage: () => document.onclick({ target: body }),
    left: () => nodes.o.innerHTML,
    leaving: () => nodes.o.held.map((n) => [n.id, n.style]),
    entering: () => nodes.s.className,
    wheel: () => document.onwheel && document.onwheel({}),
    // A key reaches what listens for it on the way down first.
    key(code) {
      if (appDoc) return press(code);
      const e = { keyCode: code, preventDefault() {} };
      (document.on.keydown || []).forEach((fn) => fn(e));
      return document.onkeydown(e);
    },
    // A browser clicks the button that has the focus as Space is let go, if its press was not prevented.
    space(repeats = 0) {
      const at = document.activeElement;
      let clicks = false;
      for (let i = 0; i <= repeats; i += 1) document.onkeydown({ keyCode: 32, repeat: i > 0, preventDefault() { clicks = true; } });
      if (!clicks && at) document.onclick({ target: at });
    },
    // A press of a pointer that brings its own move, held for `ms`.
    async tap(id, x, ms = 0) {
      const target = document.getElementById(id);
      document.onmousemove({ target, clientX: x, clientY: 0 });
      if (document.onmousedown) document.onmousedown({ target });
      await this.step(ms);
      document.onclick({ target });
    },
    look: () => body.className,
    html: () => whole(),
    // How many times the stage has been drawn whole.
    draws: () => draws,
    pictures: () => pictures,
    says: () => whole().replace(/<wbr>/g, '').replace(/<svg[^>]* aria-label="([^"]*)"[^>]*>/g, '$1').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim(),
    text: (id) => document.getElementById(id).innerHTML,
    paths: (p) => sent.filter((c) => c.path === p),
    last: (p) => sent.filter((c) => c.path === p).pop(),
  };
}

// What the TV last told the server it decodes: polls tell it only as it changes.
const toldLast = (t) => t.paths('poll').filter((c) => c.body.decodes).pop().body.decodes;
const ready = (more) => ({ ok: true, state: 'ready', id: 1, name: 'Living room', owner: 'maren', play: null, commands: [], poll_ms: 1000, ...more });
const film = (more) => ({
  play_id: 'p1', by: 'maren', state: 'loading', url: '/api/cast/t/index.m3u8', title: 'Glass Orchard', year: 2024, season: 1, episode: 4, episode_title: 'The Knife',
  art_url: '/api/tv/device/art/p1', duration_s: 2880, start_s: 100, played_s: 50, markers: [], chapters: [], next: null, upnext_in_s: null, still_in_s: null, error: null, ...more,
});
const GONE = [404, { ok: false, error: 'not_found' }];
const OK = 13, LEFT = 37, RIGHT = 39, BACK = 10009;
const FIXED = ['v', 's', 'o', 'k', 'sk', 'nw', 'fr'];

// Started, then playing for `ms`.
async function playing(more, ms = 600, media = null) {
  const t = tv({ kept: 'old', media });
  t.answers.poll = () => ready({ play: t.now });
  t.now = film(more);
  t.run();
  await t.step(50);
  t.video.fire('loadedmetadata');
  t.video.fire('playing');
  await t.step(ms);
  return t;
}

// A title with an intro and credits, which the TV is to skip, started at `start_s` and playing for `ms`.
const INTRO = { kind: 'intro', start_s: 60, end_s: 150, final: false };
const NEXT = { rating_key: '502', season: 1, episode: 5, title: 'Windfall' };
async function skipping(more, ms, media = null) {
  const t = await playing({ start_s: 50, played_s: 0, auto_skip: true, markers: [INTRO, { kind: 'credits', start_s: 2700, end_s: 2880, final: true }], ...more }, 0, media);
  // The note's count goes in a span of its own, as the browser parses it.
  const span = { textContent: '' };
  const sk = t.node('sk');
  t.bar = { style: {} };
  sk.getElementsByTagName = (tag) => (tag === 'span' && sk.innerHTML.includes('<span') ? [span] : tag === 'i' && sk.innerHTML.includes('<i') ? [t.bar] : []);
  t.count = span;
  // Each text the note is given, as a reader of the status would hear it come.
  t.written = [];
  let shown = '';
  Object.defineProperty(sk, 'innerHTML', { get: () => shown, set(v) { shown = v; t.written.push(v); } });
  await t.step(ms);
  return t;
}
const at = (t) => Math.round(t.video.time);
// The bubble's run of steps, in seconds: "+10 s", "−1:30".
const runOf = (t) => {
  const said = t.text('tipd'), sign = said[0] === '−' ? -1 : 1, body = said.slice(1);
  return sign * (body.endsWith(' s') ? Number(body.slice(0, -2)) : body.split(':').reduce((a, b) => a * 60 + Number(b), 0));
};
const note = (t) => ({
  shown: t.node('sk').className === 'sk on',
  text: t.node('sk').innerHTML.replace(/<span class="sr">.*?<\/span>/, '').replace(/<span[^>]*><\/span>/, t.count.textContent).replace(/<[^>]+>/g, ''),
});
// What a screen reader is given of a note: none of what is aria-hidden.
const spoken = (html) => html.replace(/<span aria-hidden="true">.*?<\/span>/g, '').replace(/<[^>]+>/g, '');
const counts = (t) => t.written.filter((w) => w.includes('Skipping'));
const jumped = (t) => t.video.sets.filter((s) => s > 100);
// Commands the TV is given with each answer from now on.
const told = (t, commands) => { t.answers.poll = () => ready({ play: t.now, commands }); };

const SKIPS = {
  // The page has the note's place, over every page drawn on the stage.
  async page() { return /<div id="k"><div class="sk" id="sk" role="status"><\/div>/.test(template('tv.html')); },
  async beforeIntro() { const t = await skipping({}, 5000); return { sets: t.video.sets.filter((s) => s > 100) }; },
  // Into the intro: a beat of it, then a count on screen, then the jump.
  async counts() {
    const t = await skipping({}, 12000);
    const landed = { sets: t.video.sets.filter((s) => s > 100).length, note: note(t).shown };
    await t.step(2500);
    const counting = { at: at(t), note: note(t), sets: t.video.sets.filter((s) => s > 100).length };
    return { landed, counting };
  },
  // Back during the count keeps the intro playing.
  async kept() {
    const t = await skipping({}, 15000);
    const counting = note(t).shown;
    t.key(BACK);
    const hidden = !note(t).shown;
    await t.step(10000);
    return { counting, hidden, at: at(t), sets: t.video.sets.filter((s) => s > 100) };
  },
  // As the TV plays through an intro to its skip, it reads nothing of the stream itself: the
  // player alone fetches it. `off`: the TV leaves the intro to the person.
  async warmed(off) {
    const t = await skipping({ auto_skip: !off }, 0);
    const reads = () => t.sent.filter((c) => c.path.startsWith('/api/cast/')).map((c) => c.path);
    await t.step(24000);
    return { reads: reads(), jumped: jumped(t).length };
  },
  // The jump lands where the stream has nothing yet. `how`: 'tv', the TV's own skip; 'phone', the
  // phone's Skip, with the TV leaving intros to the person; 'calm', the TV's skip under reduced
  // motion; 'seek', the phone's seek elsewhere.
  async landing(how) {
    const calm = how === 'calm' ? (q) => /prefers-reduced-motion: reduce/.test(q) : null;
    const t = await skipping({ auto_skip: how === 'tv' || how === 'calm' }, 15000, calm);
    if (how === 'phone' || how === 'seek') told(t, [{ id: 1, kind: 'seek', position_s: how === 'phone' ? 150 : 300 }]);
    const frame = () => t.node('fr').className;
    const pill = () => ({ frame: frame(), pill: t.node('nw').className, words: /Waiting for the network/.test(t.text('nw')) });
    // From the moment the picture starts to dip, to the jump.
    let dipped = null, waited = 0;
    for (let i = 0; i < 1600 && !jumped(t).length; i += 1) {
      if (!dipped && frame()) dipped = { frame: frame(), jumped: 0 };
      else if (dipped) waited += 10;
      await t.step(10);
    }
    if (!dipped) dipped = { frame: frame(), jumped: jumped(t).length };
    t.video.seeking = true;
    t.video.stuck = true;
    await t.step(3000);
    const quiet = pill();
    await t.step(4000);
    const late = pill();
    t.video.seeking = false;
    t.video.stuck = false;
    await t.step(600);
    const back = frame();
    await t.step(1500);
    return { dipped, waited, quiet, late, back, played: pill() };
  },
  // A seek asked as the picture fades to black ahead of the skip's jump: `how`, 'tv' by the
  // remote's Left, 'phone' by a seek command to 30 s.
  async seekInDip(how) {
    const t = await skipping({}, 0);
    for (let i = 0; i < 2000 && t.node('fr').className !== 'fr-dark'; i += 1) await t.step(10);
    const dark = t.node('fr').className;
    if (how === 'tv') t.key(LEFT);
    else told(t, [{ id: 1, kind: 'seek', position_s: 30 }]);
    await t.step(how === 'phone' ? 1500 : 600);
    return { dark, sets: t.video.sets.slice(-2), errors: t.errors };
  },
  async intro() {
    const t = await skipping({}, 19000);
    const out = { at: at(t), note: note(t) };
    await t.step(3000);
    return { ...out, later: note(t).shown };
  },
  async off() { return { at: at(await skipping({ auto_skip: false }, 15000)) }; },
  async noMarks() { return { at: at(await skipping({ markers: [] }, 15000)) }; },
  // Taken back into the intro once it was skipped, it plays.
  async back() {
    const t = await skipping({}, 19000);
    t.video.time = 70;
    await t.step(5000);
    return { at: at(t) };
  },
  // 4 s into the last credits, the next episode's card comes over them as they play on.
  async credits() {
    const t = await skipping({ start_s: 2690, next: NEXT }, 13500);
    const before = { says: t.says(), playing: !t.video.paused };
    await t.step(1000);
    return {
      before: before.says, says: t.says(), held: t.held(), playing: before.playing && !t.video.paused,
      jumped: t.video.sets.filter((s) => s > 2700), note: note(t).shown, asked: t.paths('ask').map((c) => c.body.what),
    };
  },
  // Its countdown run out, the episode ends where it is, and mediaman, told so, goes on at once.
  async creditsRunOut() {
    const t = await skipping({ start_s: 2690, next: NEXT }, 25000);
    const ended = t.last('poll').body.report;
    const out = { jumped: t.video.sets.filter((s) => s > 2700), paused: t.video.paused, ended };
    t.now = { ...t.now, state: 'upnext', upnext_in_s: 0, url: null };
    t.answers.ask = { ok: true };
    const drawn = [];
    for (let i = 0; i < 8; i += 1) { await t.step(250); drawn.push(t.says()); }
    return { ...out, asked: t.paths('ask').map((c) => c.body.what), cardAgain: drawn.some((d) => /Next episode in/.test(d)) };
  },
  // Watch credits, by OK on it or by Back, keeps them playing to the end, the card gone for good.
  async watchCredits(how) {
    const t = await skipping({ start_s: 2690, next: NEXT }, 15000);
    t.key(how === 'back' ? BACK : OK);
    const gone = !/Watch credits/.test(t.says());
    await t.step(20000);
    return { gone, again: /Watch credits/.test(t.says()), at: at(t), paused: t.video.paused, ended: t.paths('poll').some((c) => c.body.report && c.body.report.state === 'ended'), asked: t.paths('ask').length };
  },
  // Where nothing follows by itself, the card waits for Play now over the credits.
  async creditsNoAutoplay() {
    const t = await skipping({ start_s: 2690, next: NEXT, autoplay: false }, 30000);
    const out = { says: t.says(), held: t.held(), at: at(t), paused: t.video.paused };
    t.key(OK);
    return { ...out, asked: t.paths('ask').map((c) => c.body.what) };
  },
  // A pause takes the card away; it comes again, counting afresh, as the credits play on.
  async creditsPaused() {
    const t = await skipping({ start_s: 2690, next: NEXT }, 20000);
    t.video.pause();
    t.video.fire('pause');
    await t.step(20000);
    const card = /Watch credits/.test(t.says());
    t.video.play();
    t.video.fire('play');
    await t.step(1000);
    return { paused: card, again: t.says(), ended: t.paths('poll').some((c) => c.body.report && c.body.report.state === 'ended') };
  },
  async midCredits() {
    const t = await skipping({ start_s: 1190, markers: [{ kind: 'credits', start_s: 1200, end_s: 1260, final: false }] }, 20500);
    return { at: at(t), note: note(t) };
  },
  // Resumed inside the intro, the TV still skips it.
  async resumedInIntro() {
    const t = await skipping({ start_s: 70 }, 10000);
    return { at: at(t), note: note(t) };
  },
  // A person who seeks into an intro the TV has not skipped watches it.
  async seekedIn() {
    const t = await skipping({ start_s: 200 }, 3000);
    told(t, [{ id: 1, kind: 'seek', position_s: 80 }]);
    await t.step(8000);
    return { at: at(t), note: note(t).shown };
  },
  // The next play skips the same intro again.
  async nextPlay() {
    const t = await skipping({}, 19000);
    t.now = { ...t.now, play_id: 'p2', start_s: 50 };
    await t.step(1500);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(19000);
    return { at: at(t) };
  },
  // Sent on by the remote while a browser is slow to move there, it is not skipped from where it was.
  async slowToMove() {
    const t = await skipping({ markers: [{ kind: 'intro', start_s: 54.5, end_s: 150, final: false }] }, 3000);
    t.video.early = 2;
    told(t, [{ id: 1, kind: 'seek', position_s: 300 }]);
    await t.step(8000);
    return { at: at(t) };
  },
  // Within an intro's last second, as on the remote, there is nothing to skip.
  async lastSecond() {
    const t = await skipping({ start_s: 149.4 }, 3000);
    return { sets: t.video.sets.filter((s) => s === 150), note: note(t).shown };
  },
  // A film's credits, and a last episode's, play: there is nothing after them to go on to.
  async filmCredits() {
    const t = await skipping({ start_s: 2690 }, 15000);
    return { at: at(t), note: note(t).shown };
  },
  async lastEpisode() { return { at: at(await skipping({ start_s: 2690, next: { season: null, episode: null, title: null } }, 15000)) }; },
  // Credits Plex does not mark as the last, but that run to the end, are the last.
  async creditsToTheEnd() {
    const markers = [{ kind: 'credits', start_s: 2700, end_s: 2880, final: false }];
    const on = await skipping({ start_s: 2690, markers, next: NEXT }, 16000);
    const off = await skipping({ start_s: 2690, markers }, 15000);
    return { card: /Watch credits/.test(on.says()), note: note(on).shown, plays: at(off), offCard: /Watch credits/.test(off.says()) };
  },
  // The count is said once, as it comes, and its ticking number is not read out.
  async spoken() {
    const t = await skipping({}, 21000);
    return { said: counts(t).map(spoken), hidden: counts(t).map((w) => /in <span aria-hidden="true"><\/span>/.test(w)) };
  },
  // A bar drains under the count, over the whole of it.
  async drains() {
    const t = await skipping({}, 14000);
    return { duration: t.bar.style.animationDuration, delay: parseFloat(t.bar.style.animationDelay) };
  },
  // The last credits play 4 s before the card comes: where it comes.
  async lastHeld() {
    const t = await skipping({ start_s: 2690, next: NEXT }, 8000);
    let from = null;
    for (let i = 0; i < 40 && from === null; i += 1) {
      const was = t.video.time;
      await t.step(250);
      if (/Watch credits/.test(t.says())) from = was;
    }
    return from;
  },
  // OK during the count, the controls hidden, keeps the intro playing as Back does; outside one, it only brings up the controls.
  async okKeeps() {
    const before = await skipping({}, 8000);
    before.key(OK);
    const t = await skipping({}, 15000);
    const counting = note(t).shown;
    t.key(OK);
    const hidden = !note(t).shown;
    await t.step(10000);
    return { before: jumped(before), counting, hidden, at: at(t), sets: jumped(t) };
  },
  // An intro too short for the whole count counts what fits; one with no room for a count is jumped past at once.
  async shortIntro() {
    const t = await skipping({ markers: [{ kind: 'intro', start_s: 60, end_s: 68, final: false }] }, 20000);
    const tiny = await skipping({ markers: [{ kind: 'intro', start_s: 60, end_s: 63, final: false }] }, 14000);
    const past = (x) => x.video.sets.filter((s) => s > 50);
    return { said: counts(t).map(spoken), jumped: past(t), tiny: { jumped: past(tiny), at: at(tiny), counted: counts(tiny).length } };
  },
  // A count ends with what takes the TV out of it: a seek out, a step of 10 s within, another play.
  async stale() {
    const out = {};
    let t = await skipping({}, 15000);
    told(t, [{ id: 1, kind: 'seek', position_s: 200 }]);
    await t.step(1500);
    out.seekOut = note(t).shown;
    t = await skipping({}, 15000);
    t.key(412); // the remote's own key back 10 s, still in the intro
    out.stepped = note(t).shown;
    t = await skipping({}, 15000);
    t.now = { ...t.now, play_id: 'p2', start_s: 50 };
    await t.step(1100);
    out.played = note(t).shown;
    // Back as the note goes is no Back to its count: the next play skips the same intro.
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    t.key(BACK);
    await t.step(19000);
    out.nextSkips = at(t);
    return out;
  },
  async paused() {
    const t = await skipping({}, 3000);
    t.video.pause();
    t.video.fire('pause');
    t.video.time = 70;
    await t.step(5000);
    return { at: at(t) };
  },
};

const MINUTE = 60000;

// a page nothing is done at, up to `short` of when it dims
async function left(name, short) {
  const t = name === 'pause' || name === 'ended' || name === 'err' ? await playing() : tv({ kept: ['code', 'conn', 'press'].includes(name) ? null : 'old', plays: name !== 'old' });
  if (name === 'code') {
    t.answers.code = () => ({ ok: true, code: '482916', token: 'fresh', expires_in_s: 300 });
    t.answers.poll = { ok: true, state: 'pairing', expires_in_s: 290, poll_ms: 2000 };
    t.run();
  } else if (name === 'idle') { t.answers.poll = ready({ poll_ms: 2000 }); t.run(); }
  else if (name === 'unpair') { t.answers.poll = ready({ poll_ms: 2000 }); t.run(); await t.step(100); t.key(RIGHT); t.key(OK); t.key(RIGHT); }
  else if (name === 'conn') {
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.answers.poll = ready({ poll_ms: 2000 });
    t.run();
    await t.step(2500);
  } else if (name === 'press') {
    t.answers.code = () => ({ ok: true, code: '111111', token: 'tok', expires_in_s: 300 });
    t.answers.poll = { ok: true, state: 'pairing', expires_in_s: 1, poll_ms: 60000 };
    t.run();
    await t.step(100 * MINUTE);
  } else if (name === 'old') t.run();
  else if (name === 'out') { t.answers.poll = GONE; t.run(); }
  else if (name === 'pause') { t.key(OK); t.video.fire('pause'); }
  else { t.now = film({ state: name === 'err' ? 'failed' : 'ended', error: 'tv', url: null }); await t.step(1000); }
  await t.step((name === 'pause' ? 5 : 10) * MINUTE - short);
  return t;
}

/* ── the TV app over tv.js ── */

// A test's own screens: Home with two rows of cards, its second card opening a detail screen.
const SCREENS = `
  var log = window.log = [];
  function rowOf(el, labels, opts) {
    var r = document.createElement('div');
    el.appendChild(r);
    TV.focus.row(r, opts);
    labels.forEach(function (label, i) {
      var b = document.createElement('button');
      b.setAttribute('data-f', '');
      b.id = label;
      b.box = { left: i * 300, top: 0, width: 240, height: 360 };
      b.onclick = function () { log.push('ok ' + label); };
      r.appendChild(b);
    });
  }
  TV.screen.add('home', { draw: function (el) {
    log.push('home');
    TV.api.get('app/home');
    rowOf(el, ['h1', 'h2', 'h3']);
    rowOf(el, ['k1', 'k2', 'k3']);
    document.getElementById('h2').onclick = function () { TV.screen.push('detail', { ref: 'r9' }); };
  } });
  TV.screen.add('detail', { draw: function (el, args) { log.push('detail ' + args.ref); rowOf(el, ['d1', 'd2']); } });
`;
const COLD = "TV.people = { cold: function () { log.push('cold'); TV.screen.root('home'); } };";
const UP = 38, DOWN = 40;

function app({ script = '', kept = 'tok', full = false } = {}) {
  const t = tv({ kept, full, app: { script: SCREENS + script } });
  t.answers.poll = () => ready({ play: t.now || null });
  t.answers['app/home'] = { rows: [] };
  t.up = () => t.appDoc.getElementById('tva').className === 'tva on';
  t.top = () => t.win.TV.screen.top();
  t.focused = () => { const f = t.win.TV.focus.current(); return f && f.id; };
  t.log = () => t.win.log;
  return t;
}
// Opened, and on Home.
async function opened(more) {
  const t = app(more).run();
  await t.step(50);
  return t;
}

const APP = {
  // tv.js polls before the app does anything; the app covers its idle screen once the poll is in.
  async opens() {
    const t = app().run();
    const before = { up: t.up(), sent: t.sent.map((c) => c.path) };
    await t.step(50);
    return { before, up: t.up(), hidesTv: t.appDoc.documentElement.className, top: t.top(), focused: t.focused(), sent: t.sent.map((c) => c.path) };
  },
  // The first poll in before the page has loaded: what shows until the app can open.
  async pollBeforeParsed(home) {
    const t = home === 'none' ? tv({ kept: 'tok', app: { script: '', omit: 'js/tv/home.js' } }) : app();
    if (home === 'none') t.answers.poll = ready();
    t.run({ late: true });
    await t.step(50);
    const before = { up: t.appDoc.getElementById('tva').className === 'tva on', said: t.says() };
    t.parsed();
    await t.step(0);
    return { before, up: t.appDoc.getElementById('tva').className === 'tva on', said: t.says() };
  },
  // A screen file that is missing leaves tv.js's idle screen as it is.
  async noHome() {
    const t = tv({ kept: 'tok', app: { script: '', omit: 'js/tv/home.js' } });
    t.answers.poll = ready();
    t.run();
    await t.step(50);
    return { up: t.appDoc.getElementById('tva').className, said: t.says() };
  },
  // A film to pick up after a restart is picked up first: no question of who watches before then.
  async coldOrder() {
    const t = app({ script: COLD });
    t.store['mm-tv-resume'] = JSON.stringify({ ticket: 'ticket-p1', id: 'p1', boot: 'a', title: 'Glass Orchard', paused: false });
    t.answers.poll = () => ready({ boot: 'b', play: t.now || null, resume: t.now ? 'ticket-p1b' : null });
    t.answers.ask = () => { t.now = film(); return { ok: true }; };
    t.run();
    await t.step(1500);
    const during = { up: t.up(), log: t.log().slice() };
    t.now = null;
    await t.step(2000);
    const sent = t.sent.map((c) => c.path);
    return { during, up: t.up(), log: t.log(), askBeforeHome: sent.indexOf('ask') < sent.indexOf('app/home'), firstSent: sent[0] };
  },
  // An app that keeps throwing gives the TV back to tv.js, which never stopped polling.
  async broken() {
    const t = await opened({ script: "TV.screen.add('home', { draw: function () {}, key: function () { throw new Error('bad'); } });" +
      "MMTV.onPoll(function () { throw new Error('worse'); }); MMTV.onPlayStart(function () { throw new Error('worst'); });" });
    t.key(DOWN);
    t.key(DOWN);
    await t.step(10);
    const twice = { up: t.up(), codes: t.paths('code').length };
    t.key(DOWN);
    await t.step(10);
    const polls = t.paths('poll').length;
    t.key(OK);
    await t.step(3000);
    const out = { twice, up: t.up(), codes: t.paths('code').length, pollsGoOn: t.paths('poll').length > polls };
    // A file that throws as a film comes does not keep the film from loading.
    t.now = film();
    await t.step(1500);
    out.loads = Boolean(t.video.attrs.src);
    return out;
  },
  // A browser below the floor keeps today's screens.
  async floor() {
    const t = app();
    delete t.win.history;
    t.run();
    await t.step(50);
    t.key(OK);
    await t.step(100);
    return { up: t.up(), codes: t.paths('code').length, errors: t.errors };
  },
  async focus() {
    const t = await opened();
    const at = [t.focused()];
    for (const k of [RIGHT, DOWN, RIGHT, UP, UP]) { t.key(k); await t.step(20); at.push(t.focused()); }
    t.key(DOWN);
    await t.step(20);
    // A key held down: three presses inside one frame move once.
    t.key(RIGHT); t.key(RIGHT); t.key(RIGHT);
    await t.step(20);
    at.push(t.focused());
    return at;
  },
  async pointer() {
    const t = await opened();
    const node = (id) => t.appDoc.getElementById(id);
    t.hover(t.appDoc.body, 400, 100);
    t.hover(node('h3'), 100, 100);
    const hovered = t.focused();
    t.key(LEFT);
    await t.step(20);
    // The page moved under a pointer that lay still.
    t.hover(node('h3'), 100, 100);
    const still = t.focused();
    t.hover(node('h3'), 130, 100);
    const moved = t.focused();
    t.wheelApp(120);
    await t.step(20);
    const wheeled = t.focused();
    t.wheelApp(120);
    await t.step(20);
    t.wheelApp(-120);
    await t.step(20);
    const flung = t.focused();
    await t.step(300);
    t.wheelApp(-120);
    await t.step(20);
    return { hovered, still, moved, wheeled, flung, after: t.focused() };
  },
  // A TV browser's link mode sends Left and Right as sideways wheel turns: Chromium gives one
  // deltaX alone, with wheelDelta its wheelDeltaX; an old one only the mousewheel's wheelDeltaX.
  async wheelSideways() {
    const t = await opened();
    const at = [t.focused()];
    const turns = [
      { deltaY: 0, deltaX: 100, wheelDelta: -120 },
      { deltaY: 0, deltaX: -100, wheelDelta: 120 },
      { deltaY: undefined, wheelDeltaX: -120, wheelDeltaY: 0, wheelDelta: -120 },
      { deltaY: 3, deltaX: 100, wheelDelta: -120 },
      { deltaY: 100, deltaX: 4, wheelDelta: -120 },
    ];
    // At a remote's pace: a press each 200 ms, each one a move.
    for (const turn of turns) {
      t.wheelApp(turn.deltaY, turn);
      await t.step(200);
      at.push(t.focused());
    }
    return at;
  },
  async back() {
    const t = await opened();
    const out = {};
    t.key(RIGHT);
    await t.step(20);
    t.key(OK);
    await t.step(20);
    out.pushed = { top: t.top(), entries: t.hist.at, log: t.log().slice() };
    t.key(BACK);
    out.pressed = { top: t.top(), backs: t.hist.backs };
    await t.step(150);
    out.popped = { top: t.top(), entries: t.hist.at, focused: t.focused() };
    t.key(461);
    await t.step(150);
    const dialog = t.appDoc.querySelector('.tvx-dlg');
    out.asked = { top: t.top(), dialog: dialog && dialog.textContent, entries: t.hist.at, focused: t.win.TV.focus.current().textContent };
    t.key(BACK);
    await t.step(400);
    out.stayed = { dialog: Boolean(t.appDoc.querySelector('.tvx-dlg')), entries: t.hist.at, focused: t.focused(), up: t.up() };
    t.key(BACK);
    await t.step(150);
    t.key(RIGHT);
    await t.step(20);
    t.key(OK);
    await t.step(400);
    out.left = { up: t.up(), html: t.appDoc.documentElement.className, said: t.says() };
    out.errors = t.errors;
    return out;
  },
  // Restarted mid-browse: the page reloads, and opens again where it was if that was under a minute ago.
  async restore(age) {
    const first = await opened();
    first.key(RIGHT);
    await first.step(20);
    first.key(OK);
    await first.step(20);
    first.key(RIGHT);
    await first.step(20);
    first.fireWin('pagehide');
    const marker = JSON.parse(first.store['mm-tv-route']);
    const t = app({ script: COLD });
    t.store['mm-tv-route'] = JSON.stringify({ ...marker, at: 1e12 - Number(age) });
    t.run();
    await t.step(50);
    return { marker: { route: marker.route, f: marker.f }, top: t.top(), focused: t.focused(), entries: t.hist.at, log: t.log(), kept: t.store['mm-tv-route'] || null };
  },
  // A phone's film takes the TV over the app, and the app is where it was as the film ends.
  async takeover() {
    const t = await opened();
    t.key(RIGHT);
    await t.step(20);
    t.key(OK);
    await t.step(20);
    t.key(RIGHT);
    await t.step(20);
    t.now = film();
    await t.step(1500);
    const playing = { up: t.up(), shown: t.win.MMTV.mode() };
    t.now = null;
    await t.step(1500);
    return { playing, up: t.up(), top: t.top(), focused: t.focused(), errors: t.errors };
  },
  async keys() {
    const keyOf = (e) => t.win.TV.keyOf(e);
    const t = await opened();
    return [
      { keyCode: 461, key: 'Unidentified' }, { keyCode: 0, key: 'GoBack' }, { keyCode: 10009 }, { keyCode: 179 },
      { keyCode: 0, key: 'MediaPlayPause' }, { keyCode: 403 }, { keyCode: 65, key: 'a' },
    ].map(keyOf);
  },
  // In a field, delete and Escape edit it and Enter sends it; the remote's Back still goes back.
  async typing() {
    const t = await opened();
    const field = t.appDoc.createElement('input');
    const used = (code) => { const e = t.press(code, { target: field }); return Boolean(e.prevented); };
    const out = { del: used(8), esc: used(27), enter: used(13), backs: t.hist.backs };
    out.back = used(10009);
    out.backsAfter = t.hist.backs;
    return out;
  },
  async api() {
    const t = await opened({ script: "TV.people = { gone: function (why) { log.push('gone ' + why); } };" });
    const home = t.last('app/home');
    t.answers['app/title/x'] = [404, { ok: false, error: 'not_found' }];
    t.answers['app/keep'] = [409, { ok: false, error: 'viewer_gone' }];
    const got = [];
    t.win.TV.api.get('app/title/x', (status) => got.push(status));
    t.win.TV.api.post('app/keep', { ref: 'r1' }, (status, body) => got.push([status, body.error]));
    await t.step(3000);
    return { home: { method: home.method, token: home.token }, got, keep: t.last('app/keep').body, log: t.log(), token: t.store['mm-tv'], polled: t.last('poll').token };
  },
  // node's own copy of acorn reads every file of the app as ES5.
  async es5() {
    const acorn = require('internal/deps/acorn/acorn/dist/acorn');
    const out = {};
    for (const f of fs.readdirSync(path.join(WEB, 'js/tv'))) {
      try { acorn.parse(fs.readFileSync(path.join(WEB, 'js/tv', f), 'utf8'), { ecmaVersion: 5 }); out[f] = 'ES5'; } catch (e) { out[f] = e.message; }
    }
    return out;
  },
  files: async () => APP_FILES,
  // A screen pushed fades in only after the one under has faded: their words never show through each other.
  async fade() {
    const t = await opened();
    const shelf = () => t.appDoc.getElementById('tva-screens').children.map((n) => n.className);
    t.key(RIGHT);
    await t.step(20);
    t.key(OK);
    const pushing = shelf();
    await t.step(300);
    return { pushing, after: shelf() };
  },
  // OK pressed twice on a card: the second, on what the pushed screen focuses, a moment later, is not
  // taken; one after that is. The same where the screen's content comes as it is ready.
  async doubleOk() {
    const t = await opened({ script: "TV.screen.add('slow', { draw: function (el) { window.slowEl = el; } });" });
    t.appDoc.getElementById('h3').onclick = () => t.win.TV.screen.push('slow');
    t.key(RIGHT);
    await t.step(20);
    t.key(OK);
    await t.step(150);
    t.key(OK);
    const soon = { top: t.top(), log: t.log().slice() };
    await t.step(300);
    t.key(OK);
    const later = t.log().slice();
    t.key(BACK);
    await t.step(300);
    t.key(RIGHT);
    await t.step(20);
    t.key(OK);
    await t.step(100);
    t.win.rowOf(t.win.slowEl, ['s1', 's2']);
    t.win.TV.screen.ready(t.win.slowEl);
    await t.step(100);
    t.key(OK);
    const ready = { focused: t.focused(), log: t.log().slice() };
    await t.step(300);
    t.key(OK);
    return { soon, later, ready, last: t.log().slice(), errors: t.errors };
  },
  // The wheel's listeners say they are not passive where the browser knows the word, so that a step
  // never also scrolls; an older browser is given the boolean it knows.
  async wheelActive(old) {
    const t = app();
    if (!old) {
      const add = t.win.addEventListener;
      t.win.addEventListener = (type, fn, opts) => { if (opts && typeof opts === 'object') void opts.passive; add(type, fn); };
    }
    t.run();
    await t.step(50);
    return t.win.document.opts;
  },
  // A second OK while a pushed screen loads presses nothing; the focus comes once the screen is ready.
  async loading() {
    const t = await opened({ script: "TV.screen.add('slow', { draw: function (el) { window.slowEl = el; } });" });
    t.appDoc.getElementById('h3').onclick = () => t.win.TV.screen.push('slow');
    t.key(RIGHT);
    await t.step(20);
    t.key(RIGHT);
    await t.step(20);
    t.key(OK);
    await t.step(20);
    t.key(OK);
    await t.step(400);
    const during = { top: t.top(), backs: t.hist.backs, dialog: t.appDoc.querySelectorAll('.tvx-dlg').length, focused: t.focused() };
    t.win.rowOf(t.win.slowEl, ['s1', 's2']);
    t.win.TV.screen.ready(t.win.slowEl);
    return { during, ready: t.focused(), errors: t.errors };
  },
  // The page goes while Who's watching is up: nothing is kept, so the next opens cold.
  async keepWho() {
    const t = peopleApp().run();
    await t.step(50);
    const top = t.top();
    t.fireWin('pagehide');
    return { top, kept: t.store['mm-tv-route'] || null };
  },
  // A route that ends on Who's watching, as an older page kept it, opens on the picker with its faces.
  async restoreWho(people) {
    const t = peopleApp({ who: people === 'one' ? [AMY] : [AMY, BOB] });
    t.store['mm-tv-route'] = JSON.stringify({ route: [{ name: 'who', args: { cold: true } }], f: -1, at: 1e12 - 1000 });
    t.run();
    await t.step(1100);
    return { top: t.top(), picks: t.picks(), focused: t.focused() !== null, errors: t.errors };
  },
  // A reload onto Home after the person watching was removed: Home's 409 brings the picker, saying who left.
  async restoreGone() {
    const t = peopleApp({ who: [BOB, CY], viewer: null });
    t.answers['app/home'] = [409, { ok: false, error: 'no_viewer' }];
    t.store['mm-tv-route'] = JSON.stringify({ route: [{ name: 'home', args: {} }], f: -1, at: 1e12 - 1000 });
    t.run();
    await t.step(1100);
    return { top: t.top(), picks: t.picks(), focused: t.focused() !== null, errors: t.errors };
  },
};

/* ── the title and person screens (static/js/tv/title.js, person.js) ── */

const MOVIE = (more) => ({
  ok: true, ref: 'movie-101', kind: 'movie', in_library: true, library_ref: 'movie-101', title: 'Glass <b>Orchard</b>', year: 2024,
  runtime_min: 126, genres: ['Drama'], certificate: '15', overview: 'A long walk.', backdrop_url: '/api/tv/device/img/1/plex/101?k=a',
  ratings: {}, play: { label: 'Resume', href: '/watch/play/101?resume=1', progress_pct: 40, minutes_left: 42 },
  leaving: null, leaving_seasons: [], keep_allowed: false, seasons: [], more_seasons: [], episodes: [], seasons_request: null, download: null,
  cast: [{ person_id: 7, name: 'Ana Lund', character: 'June', profile_url: '/api/tv/device/img/1/tmdb-w185/a.jpg?k=b' }, { person_id: 0, name: 'Nobody' }],
  ...more,
});
const EPISODE = (n, more) => ({ number: n, title: 'Episode ' + n, minutes: 50, thumb_url: null, key: 'e' + n, state: 'none', watched: false, progress_pct: null, minutes_left: null, ...more });
const SHOW = (more) => MOVIE({
  ref: 'show-5', kind: 'show', library_ref: 'show-5', title: 'Severed', season_count: 2,
  play: { label: 'Play S1 E2', href: '/watch/play/e2?from=x' },
  seasons: [
    { number: 1, name: 'Season 1', episode_count: 3, key: 's1', selected: true, watched: false, in_library: true, status: 'held', askable: false },
    { number: 2, name: 'Season 2', episode_count: 2, key: 's2', selected: false, watched: false, in_library: true, status: 'held', askable: false },
  ],
  more_seasons: [{ number: 3, name: 'Season 3', episode_count: 8, key: null, in_library: false, status: 'not_asked', askable: true },
    { number: 4, name: 'Season 4', episode_count: 8, key: null, in_library: false, status: 'not_asked', askable: true }],
  episodes: [EPISODE(1, { watched: true, state: 'watched' }), EPISODE(2), EPISODE(3)],
  seasons_request: { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 55, title: 'Severed' } },
  ...more,
});

// The title opened over Home with `data` as app/title's answer.
async function titled(data, ref = 'movie-101') {
  const t = await opened();
  t.answers['app/title/' + ref] = data;
  t.win.TV.screen.push('title', { ref });
  // Past the moment an OK on what it focuses is taken for the press that opened it.
  await t.step(400);
  const doc = t.appDoc;
  // What is drawn on the screen at the top, or over it.
  const all = (sel) => {
    const screens = doc.querySelectorAll('.tv-scr').filter((n) => !/is-out/.test(n.className));
    return screens[screens.length - 1].querySelectorAll(sel).concat(doc.getElementById('tvx').querySelectorAll(sel));
  };
  t.labels = (sel = '.tvt-btns .tvt-btn') => all(sel).map((b) => b.textContent);
  t.hit = (text, sel = '[data-f]') => { const b = all(sel).filter((n) => n.textContent.indexOf(text) >= 0)[0]; b.click(); return b; };
  t.toast = () => doc.getElementById('tvx-toast').textContent;
  t.dialog = () => { const d = doc.querySelector('.tvx-dim:not(.is-out)'); return d && d.textContent; };
  t.bodies = (p) => t.paths(p).map((c) => c.body);
  return t;
}

Object.assign(APP, {
  async titleFilm() {
    const t = await titled(MOVIE());
    const name = t.appDoc.querySelector('.tvt-name');
    const out = { name: name.textContent, markup: name.children.length, buttons: t.labels(), focused: t.win.TV.focus.current().textContent };
    t.answers.play = { ok: true, id: 1 };
    t.key(OK);
    await t.step(20);
    await t.step(9000);
    t.hit('Start over');
    await t.step(20);
    out.plays = t.bodies('play');
    return out;
  },
  async titleBusy(how) {
    // The button pressed, then, after a bar, whoever watches it with bob.
    const [choice, together] = how.split('|');
    const t = await titled(MOVIE());
    t.answers.play = (call) => (call.body.confirm ? { ok: true, id: 2 } : [409, { ok: false, error: 'in_use', playing: true, by: 'bob', title: 'Dune', together: together ? together.split(',') : [] }]);
    t.hit('Resume');
    await t.step(20);
    const asked = t.dialog();
    t.hit(choice, '.tvx-btn');
    await t.step(50);
    return { asked, plays: t.bodies('play'), dialog: t.dialog() };
  },
  async titlePlayFails(how) {
    const [status, error] = how.split(':');
    const t = await titled(MOVIE());
    t.answers.play = [Number(status), { ok: false, error }];
    t.hit('Resume');
    await t.step(20);
    const said = t.toast();
    await t.step(30000);
    return { said, plays: t.paths('play').length };
  },
  async titleShow() {
    const t = await titled(SHOW(), 'show-5');
    const doc = t.appDoc;
    const eps = () => doc.querySelectorAll('.is-eps .tvt-card').map((c) => c.querySelector('.tvt-cap').textContent);
    const out = {
      buttons: t.labels(), tabs: t.labels('.tvt-tab'), on: doc.querySelector('.tvt-tab.is-on').textContent,
      next: doc.querySelector('.tvt-next').parentNode.parentNode.querySelector('.tvt-cap').textContent, eps: eps(),
    };
    t.answers['app/title/show-5/season/2'] = { ok: true, episodes: [EPISODE(1, { key: 'f1', state: 'in_progress', progress_pct: 30, minutes_left: 20 }), EPISODE(2, { key: 'f2' })] };
    t.key(DOWN);
    await t.step(20);
    t.key(RIGHT);
    await t.step(100);
    out.early = t.paths('app/title/show-5/season/2').length;
    await t.step(400);
    out.later = { asked: t.paths('app/title/show-5/season/2').length, eps: eps(), on: doc.querySelector('.tvt-tab.is-on').textContent };
    t.answers.play = { ok: true, id: 1 };
    t.hit('Episode 1', '.tvt-card');
    await t.step(9000);
    t.hit('Episode 2', '.tvt-card');
    await t.step(20);
    out.plays = t.bodies('play');
    return out;
  },
  async titleRequest(status) {
    const no = (code, message, outcome, more) => [code, { ok: false, error: message, message, outcome, ...more }];
    const answer = {
      200: { ok: true, message: 'mediaman took it.', outcome: 'queued' }, 409: no(409, 'It has already been added', 'already_asked'),
      none: { ok: true, message: 'Season 3 is already on its way.', outcome: 'already_asked' },
      downloading: no(409, 'It has already been added', 'already_downloading'), repeat: no(429, 'Duplicate request', 'already_asked', { duplicate: true }),
      429: no(429, 'Too many download requests — slow down', 'over_quota'), 502: no(502, 'mediaman said no', 'refused', { retry: false }), 0: [502, null],
    }[status];
    const t = await titled(MOVIE({ in_library: false, library_ref: null, play: null, cast: [], download: { state: null, tmdb_id: 77, request: { url: '/api/recommended/3/download' } } }));
    t.answers['app/request'] = answer;
    const before = t.labels();
    t.hit('Request');
    await t.step(20);
    const asked = t.dialog();
    t.hit('Request', '.tvx-btn');
    await t.step(50);
    const focused = t.win.TV.focus.current();
    return { before, asked, bodies: t.bodies('app/request'), said: t.toast(), after: t.labels('.tvt-btns .tvt-btn, .tvt-btns .tvt-state'), focused: focused && focused.textContent };
  },
  // A show of 24 seasons, laid out as a TV would: the focused tab's row slides to keep it whole.
  async titleTabs() {
    const many = [];
    for (let n = 1; n <= 24; n++) many.push({ number: n, name: 'Season ' + n, episode_count: 2, key: 's' + n, selected: n === 1, in_library: true, status: 'held', askable: false });
    const t = await titled(SHOW({ seasons: many, more_seasons: [] }), 'show-5');
    const tabs = t.appDoc.querySelectorAll('.tvt-tab');
    tabs.forEach((tab, i) => Object.defineProperties(tab, { offsetLeft: { value: i * 200 }, offsetWidth: { value: 188 } }));
    const out = {};
    for (const at of [1, 12, 23]) {
      t.win.TV.focus.to(tabs[at]);
      const x = Number((/translateX\((-?\d+)px\)/.exec(tabs[0].parentNode.parentNode.style.transform || '') || [0, 0])[1]);
      out[at] = [tabs[at].offsetLeft + x, tabs[at].offsetLeft + tabs[at].offsetWidth + x];
    }
    return out;
  },
  // Every season unticked: the ask is dimmed and asks for nothing.
  async titleSeasonsNone() {
    const t = await titled(SHOW(), 'show-5');
    t.hit('Download seasons');
    await t.step(20);
    t.hit('Season 3', '.tvt-chip');
    t.hit('Season 4', '.tvt-chip');
    const ask = t.appDoc.getElementById('tvx').querySelectorAll('.tvx-btn')[0];
    const out = { label: ask.textContent, off: /\bis-off\b/.test(ask.className), disabled: ask.getAttribute('aria-disabled') };
    ask.click();
    await t.step(50);
    out.sent = t.paths('app/request').length;
    out.open = Boolean(t.dialog());
    t.hit('Season 3', '.tvt-chip');
    out.after = { label: ask.textContent, off: /\bis-off\b/.test(ask.className) };
    return out;
  },
  async titleDownloading(pct = '40.4') {
    const t = await titled(MOVIE({ in_library: false, play: null, download: { state: 'downloading', pct: Number(pct), tmdb_id: 77 } }));
    return t.labels('.tvt-btns .tvt-btn, .tvt-btns .tvt-state');
  },
  // A library show with a season on its way: on its tab where it has one, under the title where not.
  async titleSeasonComing() {
    const s = SHOW();
    s.seasons[1].status = 'downloading';
    const tabbed = await titled(s, 'show-5');
    const tabs = tabbed.labels('.tvt-tab');
    const quiet = tabbed.appDoc.querySelector('.tvt-note').textContent;
    const u = SHOW();
    u.more_seasons[0].status = 'importing';
    const untabbed = await titled(u, 'show-5');
    return { tabs, quiet, note: untabbed.appDoc.querySelector('.tvt-note').textContent, buttons: untabbed.labels('.tvt-btns .tvt-btn') };
  },
  async titleSeasons() {
    const t = await titled(SHOW(), 'show-5');
    t.answers['app/request'] = { ok: true };
    t.hit('Download seasons');
    await t.step(20);
    const chips = t.labels('.tvt-chip');
    const ask = t.labels('.tvx-btn')[0];
    t.hit('Season 3', '.tvt-chip');
    const one = t.labels('.tvx-btn')[0];
    t.hit('Ask for', '.tvx-btn');
    await t.step(50);
    return { chips, ask, one, bodies: t.bodies('app/request'), after: t.labels('.tvt-btns .tvt-btn, .tvt-btns .tvt-state') };
  },
  async titleCast() {
    const t = await titled(MOVIE());
    const faces = t.labels('.is-cast .tvt-card .tvt-cap');
    t.answers['app/person/7'] = { ok: true, tmdb_configured: true, total: 3, person: { name: 'Ana Lund', job: 'Acting', birthday: '1990-02-01' },
      items: [{ ref: 'tmdb-movie-9', title: 'Far', year: 2019, in_library: false }, { ref: 'tmdb-movie-8', library_ref: 'movie-8', title: 'Near', year: 2021, in_library: true }] };
    t.hit('Ana Lund', '.tvt-card');
    await t.step(400);
    const person = { top: t.top(), heads: t.labels('.tvt-h'), cards: t.labels('.tvt-card .tvt-cap'), focused: t.win.TV.focus.current().textContent };
    t.answers['app/title/movie-8'] = MOVIE({ ref: 'movie-8', title: 'Near' });
    t.key(OK);
    await t.step(50);
    return { faces, person, top: t.top(), asked: t.sent.map((c) => c.path).filter((p) => /^app\/(person|title)/.test(p)) };
  },
  async titleFails() {
    const t = await titled([404, { ok: false, error: 'not_found' }]);
    const out = { said: t.appDoc.querySelector('.tvt-fail').textContent, focused: t.win.TV.focus.current().textContent };
    t.answers['app/title/movie-101'] = MOVIE();
    t.key(OK);
    await t.step(50);
    out.after = { asked: t.paths('app/title/movie-101').length, buttons: t.labels() };
    return out;
  },
});

/* ── the player's controls, its Audio & subtitles panel and a phone's take-over (test_tv_player*.py) ── */

const TRACKS = {
  audio_tracks: [{ id: '1', label: 'English', language: 'en', channels: 6, selected: true }, { id: '2', label: 'French', language: 'fr', channels: 2, selected: false }],
  subtitle_tracks: [{ id: '31', label: 'English', language: 'en', hearing_impaired: true, selected: false }],
  audio: '1', subtitle: null,
};
// A film playing on a TV whose app is open, the poll carrying its track lists and who is watching.
async function inApp(more = {}, viewer = { id: 1, name: 'maren' }, cues = false) {
  const t = tv({ kept: 'tok', app: { script: SCREENS }, cues });
  t.answers.poll = () => ready({ viewer, play: t.now });
  t.answers['app/home'] = { rows: [] };
  t.now = film({ ...TRACKS, ...more });
  t.run();
  await t.step(50);
  t.video.fire('loadedmetadata');
  t.video.fire('playing');
  await t.step(600);
  t.panel = () => t.node('k').children.filter((n) => /^tk( |$)/.test(n.className || '') && !/is-out/.test(n.className)).pop() || null;
  t.options = () => t.panel().querySelectorAll('.tk-o').map((o) => o.className + ' ' + o.textContent);
  t.buttons = () => [...t.html().matchAll(/id="b\d">(.*?)<\/button>/g)].map((m) => m[1].replace(/<[^>]+>/g, '').replace(/&amp;/g, '&'));
  return t;
}
// What plays is found one Plex cannot play, as the next poll says.
async function cannotPlay(t, error) {
  t.now = film({ ...TRACKS, rating_key: '101', state: 'failed', error, url: null });
  await t.step(1100);
}
// The panel opened from the controls: right twice from Pause, then OK.
async function panelOpen(more, viewer, cues) {
  const t = await inApp(more, viewer, cues);
  t.press(RIGHT); t.press(RIGHT); t.press(OK);
  return t;
}

// A motion remote held still: up to 5 px either way, all the time.
const DRIFT = [0, 1, 3, 5, 2, 4, 0, -2, -5, -3, -1, -4];

const PLAYER = {
  async controls() {
    const full = await inApp({ next: NEXT });
    const bare = await inApp({}, null);
    return { full: full.buttons(), bare: bare.buttons() };
  },
  // Down to French, OK: the change goes to the server for this play, and the panel goes.
  async pick() {
    const t = await panelOpen();
    t.answers.tracks = { ok: true, id: 5 };
    const opened = t.options();
    t.press(DOWN);
    const moved = t.options();
    const polls = t.paths('poll').length;
    t.press(OK);
    await t.step(600);
    return { opened, moved, sent: t.paths('tracks').map((c) => c.body), gone: t.panel() === null, polled: t.paths('poll').length > polls, ov: t.ov() };
  },
  // Right past the subtitles to the quality, down to Automatic, OK. `how`: 'converted', an
  // original the TV could not take as it is; 'bare', a film with no tracks to choose.
  // The quality rows of a play that adapts: what each says, and the class of its second line.
  async adaptRows(how) {
    const adapt = (from, step) => ({ from, step, run: 'r1', ladder: [], file_kbps: null, original_ok: true, hevc: false });
    const more = how === 'auto' ? { quality: 'auto', adapt: adapt('auto', '1080p-5000') }
      : how === 'original' ? { quality: 'original', copied: null, adapt: adapt('original', 'medium') }
      : how === 'originalFailed' ? { quality: 'original', copied: null, original_why: 'cannot_level', adapt: adapt('original', 'original') }
      : how === 'originalFailedSlow' ? { quality: 'original', copied: null, original_why: 'cannot_level', adapt: adapt('original', 'medium') }
      : how === 'picked' ? { quality: 'best', adapt: null }
      : { quality: 'auto' };
    const t = await inApp(more);
    t.press(RIGHT); t.press(RIGHT); t.press(OK);
    return { rows: t.options().slice(-7), now: t.panel().querySelectorAll('.tk-now').map((n) => n.textContent) };
  },
  async pickQuality(how) {
    const more = how === 'converted' ? { quality: 'original', copied: null } : how === 'unlevelled' ? { quality: 'original', copied: null, original_why: 'cannot_level' } : how === 'bare' ? { audio_tracks: [], subtitle_tracks: [], quality: 'low' } : { quality: 'original', copied: 'h264' };
    const t = await inApp(more);
    const offered = t.buttons();
    t.press(RIGHT); t.press(RIGHT); t.press(OK);
    t.answers.tracks = { ok: true, id: 7 };
    const wide = t.panel().className;
    const opened = t.options().slice(-7);
    for (let i = 0; i < 3; i += 1) t.press(RIGHT);
    t.press(how === 'bare' ? UP : DOWN);
    const moved = t.options().slice(-7);
    t.press(OK);
    await t.step(600);
    return { offered, wide, opened, moved, sent: t.paths('tracks').map((c) => c.body), gone: t.panel() === null };
  },
  // A film that cannot play here: the swap offered with one button and nothing asked first, its steps
  // as the server has them, and Play at the end. With 'nobody', no person is chosen on the TV; with
  // 'plain', Plex says no more of why it cannot play the file.
  async anotherCopy(how) {
    const error = how === 'plain' ? 'unplayable' : 'unplayable_dolby_vision_5';
    const viewer = how === 'nobody' ? null : { id: 1, name: 'maren' };
    const t = await inApp({}, viewer);
    t.answers.ask = { ok: true };
    let swap = { step: null, reason: null, tried: false };
    t.answers['app/another-copy/101'] = (call) => (call.method === 'POST' ? { ok: true, step: 'looking', reason: null, tried: true } : swap);
    await cannotPlay(t, error);
    const page = () => ({ says: t.says().replace(/^mediaman /, ''), buttons: t.buttons(), held: t.buttons()[Number((t.held() || 'b-1').slice(1))] || null });
    const offered = page();
    if (how === 'nobody') return { offered };
    const posts = () => t.paths('app/another-copy/101').filter((c) => c.method === 'POST').map((c) => c.body);
    t.press(OK);
    swap = { step: 'looking', reason: null, tried: true };
    await t.step(50);
    const pressed = { page: page(), posts: posts() };
    swap = { step: 'downloading', reason: null, tried: true };
    await t.step(3100);
    const downloading = page();
    swap = { step: 'done', reason: null, tried: true };
    await t.step(30100);
    const done = page();
    const gets = () => t.paths('app/another-copy/101').filter((c) => c.method === 'GET').length;
    const before = gets();
    await t.step(10000);
    const polledAfter = gets() - before;
    t.press(OK);
    await t.step(50);
    return { offered, pressed, downloading, done, polledAfter, again: t.last('ask') && t.last('ask').body.what };
  },
  // A film whose swap is done already, and still cannot play: the swap is offered again with one press;
  // the done the server still holds is not the new swap's end, and the done that follows the steps is.
  async anotherCopyAgain() {
    const t = await inApp({}, { id: 1, name: 'maren' });
    t.answers.ask = { ok: true };
    let swap = { step: 'done', reason: null, tried: true };
    t.answers['app/another-copy/101'] = (call) => (call.method === 'POST' ? { ok: true, step: 'looking', reason: null, tried: true } : swap);
    await cannotPlay(t, 'unplayable_dolby_vision_5');
    const page = () => ({ says: t.says().replace(/^mediaman /, ''), buttons: t.buttons() });
    const offered = page();
    const gets = () => t.paths('app/another-copy/101').filter((c) => c.method === 'GET').length;
    const before = gets();
    await t.step(10000);
    const polled = gets() - before;
    t.press(OK);
    await t.step(50);
    const pressed = page();
    swap = { step: 'replacing', reason: null, tried: true };
    await t.step(3100);
    const replacing = page();
    swap = { step: 'done', reason: null, tried: true };
    await t.step(3100);
    return { offered, polled, pressed, replacing, ready: page() };
  },
  // A film whose original was converted for this TV, or one that never was, then fails to open on the TV
  // (the error a TV reports of a picture it cannot decode): the swap is offered only after the conversion.
  async anotherCopyAfterConversion(left) {
    const t = await inApp(left === 'left' ? { quality: 'original', original_why: 'browser_cannot_play' } : {}, { id: 1, name: 'maren' });
    t.answers['app/another-copy/101'] = { ok: true, step: null, reason: null, tried: false };
    await cannotPlay(t, 'tv');
    return { says: t.says().replace(/^mediaman /, ''), buttons: t.buttons() };
  },
  // An original that failed here played converted; a later play of the title is the original
  // copied again, which plays past its first moments and then fails: told as before, no swap.
  async anotherCopyAfterFellBack() {
    const t = await inApp({ rating_key: '101', copied: 'hevc-mp4', quality: 'original' }, { id: 1, name: 'maren' });
    t.answers['app/another-copy/101'] = { ok: true, step: null, reason: null, tried: false };
    t.video.error = { code: 3 };
    t.video.fire('error');
    await t.step(1500);
    t.video.error = null;
    t.now = film({ ...TRACKS, play_id: 'p2', rating_key: '101', copied: null, quality: 'original', original_why: 'browser_cannot_play', original_failed: 'hevc-mp4' });
    await t.step(1100);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(1500);
    t.now = film({ ...TRACKS, play_id: 'p3', rating_key: '101', copied: 'hevc-mp4', quality: 'original' });
    await t.step(1100);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(40000);
    t.now = film({ ...TRACKS, play_id: 'p3', rating_key: '101', copied: 'hevc-mp4', quality: 'original', state: 'failed', error: 'tv', url: null });
    await t.step(1100);
    return { says: t.says().replace(/^mediaman /, ''), buttons: t.buttons() };
  },
  // The server converted the film at the start and the TV never opens that stream: the swap is offered
  // at once, as on the phone, as when the page is opened on a play that has already failed.
  async anotherCopyServerConverted(why) {
    const t = tv({ kept: 'tok', app: { script: SCREENS }, cues: false });
    t.answers.poll = () => ready({ viewer: { id: 1, name: 'maren' }, play: t.now });
    t.answers['app/home'] = { rows: [] };
    t.answers['app/another-copy/101'] = { ok: true, step: null, reason: null, tried: false };
    t.now = film({ ...TRACKS, rating_key: '101', state: 'failed', error: 'tv', url: null, quality: 'original', original_why: why });
    t.run();
    await t.step(1100);
    t.buttons = () => [...t.html().matchAll(/id="b\d">(.*?)<\/button>/g)].map((m) => m[1].replace(/<[^>]+>/g, ''));
    return { says: t.says().replace(/^mediaman /, ''), buttons: t.buttons() };
  },
  // The first answer of the swap is slow, and says the title cannot be swapped at all: no offer before it.
  async anotherCopyBeforeAnswer() {
    const t = await inApp({}, { id: 1, name: 'maren' });
    t.answers['app/another-copy/101'] = [200, { ok: true, step: 'not_in_arr', reason: null, tried: false }, null, 3000];
    await cannotPlay(t, 'unplayable_dolby_vision_5');
    const waiting = { says: t.says().replace(/^mediaman /, ''), buttons: t.buttons() };
    await t.step(3500);
    return { waiting, answered: { says: t.says().replace(/^mediaman /, ''), buttons: t.buttons() } };
  },
  // How often the TV asks: a download only every thirty seconds, none while its page is hidden, at once
  // as it shows again; and a step the server no longer has gives the offer back.
  async anotherCopyPolling() {
    const t = await inApp({}, { id: 1, name: 'maren' });
    t.answers.ask = { ok: true };
    let swap = { step: null, reason: null, tried: false };
    t.answers['app/another-copy/101'] = (call) => (call.method === 'POST' ? { ok: true, step: 'looking', reason: null, tried: true } : swap);
    await cannotPlay(t, 'unplayable_dolby_vision_5');
    const gets = () => t.paths('app/another-copy/101').filter((c) => c.method === 'GET').length;
    t.press(OK);
    swap = { step: 'downloading', reason: null, tried: true };
    await t.step(3100);
    const out = {};
    let mark = gets();
    await t.step(20000);
    out.within20s = gets() - mark;
    await t.step(11000);
    out.within31s = gets() - mark;
    t.hide(true);
    mark = gets();
    await t.step(100000);
    out.hidden = gets() - mark;
    t.hide(false);
    await t.step(50);
    out.shown = gets() - mark;
    swap = { step: null, reason: null, tried: false };
    await t.step(30100);
    out.gone = { says: t.says().replace(/^mediaman /, ''), buttons: t.buttons() };
    return out;
  },
  // What each end says, where the swap is found so as the page opens: nothing is asked of the server
  // but the state, and only the way back is offered; the server's own words are said where it has them.
  async anotherCopyEnds(step) {
    const t = await inApp();
    const reasons = { not_in_arr: 'The server said so.', retry: 'The server said so.', 'retry-old': 'The server said so. The old copy is still there.' };
    t.answers['app/another-copy/101'] = { ok: true, step: step.split('-')[0], reason: reasons[step] || null, tried: true };
    await cannotPlay(t, step.endsWith('-dolby') ? 'unplayable_dolby_vision_5' : 'unplayable');
    const gets = () => t.paths('app/another-copy/101').length;
    const before = gets();
    await t.step(10000);
    return { says: t.says().replace(/^mediaman /, ''), buttons: t.buttons(), asked: gets() - before, posts: t.paths('app/another-copy/101').filter((c) => c.method === 'POST').length };
  },
  // A person stopped the copy's download: the swap is offered again, as one tried before.
  async anotherCopyStopped() {
    const t = await inApp({}, { id: 1, name: 'maren' });
    t.answers['app/another-copy/101'] = { ok: true, step: null, reason: 'The download was stopped.', tried: true };
    await cannotPlay(t, 'unplayable');
    return { buttons: t.buttons() };
  },
  // mediaman gave up on the copies that came: the offer says so.
  async anotherCopyGaveUp() {
    const t = await inApp({}, { id: 1, name: 'maren' });
    t.answers['app/another-copy/101'] = { ok: true, step: null, reason: 'No copy that came could be used.', tried: true, gave_up: true };
    await cannotPlay(t, 'unplayable');
    return { says: t.says(), buttons: t.buttons() };
  },
  // A film whose swap is done and has had the most replacements, and still cannot play: it opens on the limit.
  async anotherCopyAtLimit() {
    const t = await inApp({}, { id: 1, name: 'maren' });
    t.answers['app/another-copy/101'] = { ok: true, step: 'done', spent: true, reason: 'The new copy is in.', tried: true };
    await cannotPlay(t, 'unplayable_dolby_vision_5');
    return { says: t.says().replace(/^mediaman /, ''), buttons: t.buttons() };
  },
  // A swap the server ends as done with its own words, where the file was changed by someone else meanwhile.
  async anotherCopyDoneWhy() {
    const t = await inApp({}, { id: 1, name: 'maren' });
    t.answers['app/another-copy/101'] = (call) => (call.method === 'POST' ? { ok: true, step: 'looking', reason: null, tried: true }
      : { ok: true, step: t.swapDone ? 'done' : null, reason: t.swapDone ? 'A different copy is in place now. Nothing was replaced.' : null, tried: true });
    await cannotPlay(t, 'unplayable_dolby_vision_5');
    t.press(OK);
    t.swapDone = true;
    await t.step(3100);
    return { says: t.says().replace(/^mediaman /, ''), buttons: t.buttons() };
  },
  // A press that gets no answer, with nothing under way after all: the offer comes back, said not to have started.
  async anotherCopyLost() {
    const t = await inApp();
    t.answers['app/another-copy/101'] = (call) => (call.method === 'POST' ? [504, null] : { ok: true, step: null, reason: null, tried: false });
    await cannotPlay(t, 'unplayable_dolby_vision_5');
    t.press(OK);
    await t.step(3500);
    return { says: t.says().replace(/^mediaman /, ''), buttons: t.buttons() };
  },
  // The copy found waits for room, then downloads.
  async anotherCopyWaits() {
    const t = await inApp();
    let waits = true;
    t.answers['app/another-copy/101'] = () => ({ ok: true, step: 'downloading', reason: null, tried: true, waits });
    await cannotPlay(t, 'unplayable_dolby_vision_5');
    await t.step(3500);
    const waiting = t.says();
    waits = false;
    // Said with the answer that tells it, and not with whatever draws the page next.
    const asked = () => t.paths('app/another-copy/101').length;
    const before = asked();
    for (let ms = 0; ms < 31000 && asked() === before; ms += 20) await t.step(20);
    return { waiting, then: t.says() };
  },
  // Back with the swap under way stops this play and asks the server no more; the swap goes on there.
  async anotherCopyLeave() {
    const t = await inApp();
    t.answers.ask = { ok: true };
    t.answers['app/another-copy/101'] = (call) => ({ ok: true, step: 'downloading', reason: null, tried: true });
    await cannotPlay(t, 'unplayable_dolby_vision_5');
    t.press(OK);
    await t.step(3500);
    const under = t.says();
    t.press(BACK);
    await t.step(100);
    const stop = t.last('ask') && t.last('ask').body.what;
    t.now = null;
    await t.step(2000);
    const gets = () => t.paths('app/another-copy/101').filter((c) => c.method === 'GET').length;
    const before = gets();
    await t.step(12000);
    return { under, stop, asked: gets() - before, errors: t.errors };
  },
  // Right to the subtitles, down past Off: the subtitles are sent as such.
  async pickSubtitles() {
    const t = await panelOpen();
    t.answers.tracks = { ok: true, id: 6 };
    t.press(RIGHT); t.press(DOWN); t.press(OK);
    await t.step(50);
    return t.paths('tracks').map((c) => c.body);
  },
  // A text subtitle the TV draws and an image one; `how`: 'cues', on a TV that draws text tracks.
  async subtitleSides(how) {
    const t = await panelOpen({
      subtitle_tracks: [{ id: '31', label: 'English', language: 'en' }, { id: '32', label: 'English', language: 'en', forced: true }],
      text_subtitles: how === 'cues' ? ['31'] : [],
    }, undefined, how === 'cues');
    return t.panel().querySelectorAll('.tk-col-subtitle .tk-n small').map((n) => n.textContent);
  },
  async refused() {
    const t = await panelOpen();
    t.answers.tracks = [409, { ok: false, error: 'track_unavailable' }];
    t.press(DOWN); t.press(OK);
    await t.step(50);
    return { open: t.panel() !== null, said: t.panel().querySelector('.tk-k').textContent };
  },
  // Plex refuses French and the server plays English on as play p3. `closed`: the panel went, as
  // the picture starting again closes it, before the answer came.
  async keptOld(closed) {
    const t = await panelOpen();
    t.answers.tracks = [409, { ok: false, error: 'track_unavailable', kept: true, play_id: 'p3' }];
    t.press(DOWN);
    t.press(OK);
    if (closed) {
      t.press(BACK);
      await t.step(50);
      return { open: t.panel() !== null, toast: t.node('tvx-toast').textContent };
    }
    await t.step(50);
    const out = { said: t.panel().querySelector('.tk-k').textContent, options: t.options() };
    t.answers.tracks = { ok: true, id: 7 };
    t.press(OK);
    await t.step(50);
    out.sent = t.paths('tracks').map((c) => c.body);
    return out;
  },
  async whose() {
    const said = (t) => t.panel().querySelector('.tk-k').textContent;
    const other = await panelOpen({ by: 'tobias' });
    const own = await panelOpen({ season: null, episode: null, episode_title: null });
    const episode = await panelOpen({}, { id: 1, name: 'maren', display_name: 'Maren K' });
    return { other: said(other), own: said(own), episode: said(episode) };
  },
  // While the panel is open the controls under it are gone; they are back once it closes.
  async under() {
    const t = await panelOpen();
    const open = t.ov();
    t.press(BACK);
    await t.step(50);
    return { open, closed: t.ov() };
  },
  // A Back key the page took, which the browser turns into history.back() as well, is one Back.
  async backOnce() {
    const t = await inApp();
    const before = t.ov();
    const e = t.press(BACK);
    t.win.history.back();
    await t.step(50);
    return { before, after: t.ov(), prevented: Boolean(e.prevented) };
  },
  // While a film is up there is history to go back in, before and after a browser's Back.
  async entries() {
    const t = await inApp();
    const playing = t.hist.at;
    t.win.history.back();
    await t.step(2000);
    return { playing, after: t.hist.at, still: !t.video.paused };
  },
  // Back closes the panel and nothing else; a browser's own Back, as webOS sends it, too.
  async back(how) {
    const t = await panelOpen();
    if (how === 'popstate') t.fireWin('popstate'); else t.press(BACK);
    await t.step(50);
    return { gone: t.panel() === null, sent: t.paths('tracks').length, ov: t.ov(), held: t.held() };
  },
  async keys() {
    const t = await inApp({ next: NEXT });
    t.answers.ask = { ok: true };
    const from = t.video.time;
    t.press(227);
    const back = from - t.video.sets[t.video.sets.length - 1];
    t.press(0, { key: 'MediaTrackNext' });
    await t.step(10);
    return { back: Math.round(back), asked: t.paths('ask').map((c) => c.body.what) };
  },
  async popstate() {
    const t = await inApp();
    const before = t.ov();
    t.fireWin('popstate');
    return { before, after: t.ov(), playing: !t.video.paused };
  },
  // A run of steps on with Forward 10, then a step back with Back 10 a while after: the bubble over
  // the bar as each run ends, and once it has gone.
  async seekBubble() {
    const t = await playing();
    const bubble = () => ({ ov: t.ov(), to: t.text('tipt'), run: t.text('tipd') });
    const from = t.text('el');
    t.key(RIGHT);
    for (let i = 0; i < 5; i += 1) t.key(OK);
    const on = bubble();
    // A longer run, with the film playing on between its steps.
    await t.step(1000);
    for (let i = 0; i < 12; i += 1) { t.key(OK); await t.step(400); }
    const long = t.text('tipd');
    await t.step(1000);
    const gone = t.ov();
    t.key(LEFT);
    t.key(LEFT);
    t.key(OK);
    return { from, on, long, gone, back: bubble() };
  },
  // OK on Pause, then on Play: the controls drawn anew, and all that is done to them, in turn.
  async pauseCarries() {
    const t = await playing();
    t.key(RIGHT);
    t.key(LEFT);
    const before = { pr: t.style('pr').transform, kn: t.style('kn').transform };
    t.traceOn();
    t.key(OK);
    const paused = t.trace.splice(0);
    t.key(OK);
    return { before, paused, played: t.trace.splice(0) };
  },
  // The bubble's pointer near either end of the bar, the bubble 240 px wide.
  async bubbleEnds() {
    const t = await playing({ start_s: 0, played_s: 0 }, 0);
    const out = {};
    const place = () => ({ tip: t.style('tip').transform, bubble: t.style('tipb').marginLeft, tail: t.style('tipa').marginLeft });
    t.key(RIGHT);
    t.key(LEFT);
    t.node('tipb').offsetWidth = 240;
    t.key(LEFT);
    t.key(OK);
    out.start = place();
    t.video.time = 2870;
    t.key(RIGHT);
    t.key(RIGHT);
    t.key(OK);
    out.end = place();
    return out;
  },
  // The bar's lighter stretch: how far the browser holds the film from where it plays.
  async buffered() {
    const t = await playing();
    const out = {};
    t.video.buffered = { length: 2, start: (i) => [0, 90][i], end: (i) => [40, 432][i] };
    await t.step(500);
    out.held = t.style('bf').transform;
    out.left = t.text('re');
    t.video.buffered = { length: 1, start: () => 600, end: () => 700 };
    await t.step(500);
    out.elsewhere = t.style('bf').transform;
    return out;
  },
  // A click on the bar goes to that place in the film.
  async seek() {
    const t = await playing();
    t.node('sb').getBoundingClientRect = () => ({ left: 110, width: 1700 });
    t.win.document.onclick({ target: { nodeType: 1, parentNode: t.node('sb') }, clientX: 110 + 1700 * 0.25 });
    return { to: t.video.sets[t.video.sets.length - 1], playing: !t.video.paused };
  },
  // A phone's film comes while the app is open on a screen: a toast says whose, the app's screens
  // leave the page while it plays, and the TV is back on the same screen once it ends.
  async takeover(via) {
    const t = app().run();
    await t.step(50);
    t.win.TV.screen.push('detail', { ref: 'r9' });
    await t.step(300);
    const focused = t.focused();
    const toast = t.appDoc.getElementById('tvx-toast');
    t.now = film({ by: 'tobias', title: 'Dune <Part Two>', via });
    await t.step(1100);
    const during = { toast: toast.className, said: toast.innerHTML, page: t.appDoc.documentElement.className, up: t.up() };
    t.now = null;
    await t.step(1100);
    return { during, page: t.appDoc.documentElement.className, up: t.up(), top: t.top(), focused, refocused: t.focused() };
  },
  // A film comes over the app: how long the app, gone, stays in the page to fade out over it.
  async appFadesOut() {
    const t = app().run();
    await t.step(50);
    const tva = t.appDoc.querySelector('.tva');
    t.now = film();
    let off = null;
    for (let at = 0; at < 3000; at += 10) {
      await t.step(10);
      if (off === null && !tva.classList.contains('on')) off = at;
      if (off !== null && t.appDoc.documentElement.className.indexOf('tv-page') >= 0) return { kept: at - off };
    }
    return { kept: null };
  },
};

/* ── the TV app's Home (static/js/tv/home.js and rows.js) ── */

const PLAY = 415;
const cardOf = (ref, more) => ({ ref, rating_key: ref.replace(/\D/g, '') || null, title: 'Title ' + ref, year: 2024, kind: 'movie', poster: '/img/' + ref, progress: null, state: null, ...more });
const cardsOf = (prefix, n) => Array.from({ length: n }, (_, i) => cardOf(prefix + (i + 1)));
const HOME_ROWS = () => ({
  hero: cardOf('c1', { progress: 0.4 }),
  rows: [
    { id: 'continue', title: 'Continue watching', items: [cardOf('c1', { progress: 0.4 }), cardOf('c2', { progress: 0.75 })], after: null },
    { id: 'broken', title: 'Broken', items: 'no' },
    { id: 'nothing', title: 'Nothing', items: [] },
    { id: 'downloading', title: 'Downloading', items: [cardOf('d1', { rating_key: null, state: 'downloading' })], after: null },
    { id: 'films', title: 'Films', items: cardsOf('f', 30), after: null },
  ],
});

// The real Home, after the poll, with app/home answered as `answer` (a function is asked each time).
async function homeOpened({ answer = HOME_ROWS(), script = '', more = {} } = {}) {
  const t = tv({ kept: 'tok', app: { script: "var log = window.log = []; TV.screen.add('title', { draw: function (el, args) { log.push('title ' + args.ref); } });" + script } });
  t.answers.poll = () => ready({ play: t.now || null });
  t.answers['app/home'] = answer;
  Object.assign(t.answers, more);
  t.run();
  await t.step(50);
  t.focusedRef = () => { const f = t.win.TV.focus.current(); return f && (f.mmCard ? f.mmCard.ref : f.textContent); };
  t.find = (sel) => t.appDoc.querySelectorAll(sel);
  t.text = (sel) => t.find(sel).map((n) => n.textContent);
  t.heroTitle = () => t.text('.tvh-title').pop();
  t.cardsIn = (n) => t.find('.tvr-trk')[n].children;
  return t;
}

const HOME = {
  // The page tells mediaman once, a while after it loads, how long its first poll and Home took.
  async check() {
    const t = await homeOpened({ more: { check: { ok: true } } });
    const early = t.paths('check').length;
    await t.step(25000);
    await t.step(120000);
    return { early, sent: t.paths('check').map((c) => c.body) };
  },
  // Rows that are well formed are drawn, the rest left out; the focus comes to the first card.
  async drawn() {
    const t = await homeOpened();
    const cont = t.cardsIn(0);
    const pic = t.cardsIn(2)[0].querySelector('.tvc-pic');
    pic.querySelector('img').onerror();
    return {
      heads: t.text('.tvr-h'), focused: t.focusedRef(), hero: t.heroTitle(), kick: t.text('.tvh-kick'),
      wide: cont.map((c) => c.classList.contains('tvc-w')), progress: cont.map((c) => c.querySelector('.tvc-bar i').style.width),
      downloading: t.text('.tvc-dl .tvc-st'),
      broken: { img: Boolean(pic.querySelector('img')), words: pic.querySelector('.tvc-ph').textContent },
      errors: t.errors,
    };
  },
  // A title watched together says with whom on its card and in the hero: the face the TV has of
  // the first of them, and the words alone where it has none or the picture fails.
  async together() {
    const answer = HOME_ROWS();
    answer.hero = cardOf('c1', { progress: 0.4, together: { label: 'With noa', names: ['noa'] } });
    answer.rows[0].items = [answer.hero, cardOf('c2', { progress: 0.75, together: { label: 'With Zed +1', names: ['Zed', 'noa'] } })];
    const t = await homeOpened({ answer, script: "TV.people = { avatarOf: function (n) { return n === 'noa' ? '/a/noa.png' : null; } };" });
    const mark = (n) => (n ? { text: n.textContent, face: n.querySelector('img') ? n.querySelector('img').src : null, plain: n.classList.contains('is-plain') } : null);
    const more = (n) => (n.querySelector('.tvc-more') ? n.querySelector('.tvc-more').textContent : null);
    const cont = t.cardsIn(0);
    const out = {
      cards: cont.map((c) => mark(c.querySelector('.tvc-with'))),
      labels: cont.map((c) => c.getAttribute('aria-label')),
      hero: mark(t.find('.tvh-with')[0]), kick: t.text('.tvh-kick'),
      marks: t.find('.tvc-with').length,
      more: t.find('.tvc-with').map(more),
    };
    const broke = t.find('.tvc-with')[0]; if (broke && broke.querySelector('img')) broke.querySelector('img').onerror();
    out.broken = mark(t.find('.tvc-with')[0]);
    // Home read again with another person watching it: the card says so, where it stands.
    let section = cont[0];
    while (section && !(section.mmRow && section.mmRow.track)) section = section.parentNode;
    t.win.TV.rows.update(section, { ...answer.rows[0], items: [cardOf('c1', { progress: 0.4, together: { label: 'With Zed', names: ['Zed'] } }), answer.rows[0].items[1]] });
    out.renewed = { same: t.cardsIn(0)[0] === cont[0], mark: mark(t.cardsIn(0)[0].querySelector('.tvc-with')) };
    out.errors = t.errors;
    return out;
  },
  // The hero waits for the focus to rest before it changes.
  async hero() {
    const t = await homeOpened();
    t.key(RIGHT);
    await t.step(100);
    const soon = t.heroTitle();
    t.key(DOWN);
    await t.step(100);
    const passing = t.heroTitle();
    await t.step(400);
    const rested = t.heroTitle();
    await t.step(1000);
    return { soon, passing, rested, kick: t.text('.tvh-kick').pop(), layers: t.find('.tvh-art').length };
  },
  // OK opens the card's title; Play on a card in the library plays it here, asking first over someone else's film.
  async press() {
    const t = await homeOpened();
    // Polls far apart, so that one asked for at once is told from the next in turn.
    t.answers.poll = () => ready({ poll_ms: 30000 });
    await t.step(1100);
    t.answers.play = (call) => (call.body.confirm ? { ok: true, id: 7 } : [409, { ok: false, error: 'in_use', playing: true, by: 'bob', title: 'Dune' }]);
    t.key(RIGHT);
    await t.step(20);
    t.key(PLAY);
    await t.step(20);
    const dialog = t.text('.tvx-dlg')[0];
    const polls = t.paths('poll').length;
    // Cancel has the focus: Play this is a step along.
    t.key(RIGHT);
    await t.step(20);
    t.key(OK);
    await t.step(600);
    const plays = t.paths('play').map((c) => c.body);
    const polledAtOnce = t.paths('poll').length > polls;
    t.key(DOWN);
    await t.step(20);
    t.key(PLAY);
    await t.step(20);
    const downloading = t.paths('play').length;
    t.key(OK);
    await t.step(400);
    return { dialog, plays, polledAtOnce, downloading, log: t.win.log, errors: t.errors };
  },
  // Only the cards near the focus hold a picture, and more of a row comes as the focus nears its end.
  async live() {
    const t = await homeOpened({ answer: { rows: [{ id: 'films', title: 'Films', items: cardsOf('f', 30), after: 'c1' }] } });
    t.answers['app/row/films?after=c1'] = { items: cardsOf('g', 5), after: null };
    const pictured = () => t.cardsIn(0).map((c, i) => (c.querySelector('img') ? i : -1)).filter((i) => i >= 0);
    const first = pictured();
    for (let i = 0; i < 12; i += 1) { t.key(RIGHT); await t.step(20); }
    const moved = pictured();
    const before = t.paths('app/row/films?after=c1').length;
    for (let i = 0; i < 12; i += 1) { t.key(RIGHT); await t.step(20); }
    await t.step(20);
    return { first, moved: [moved[0], moved[moved.length - 1]], before, asked: t.paths('app/row/films?after=c1').length, cards: t.cardsIn(0).length };
  },
  // A row down: the rows that come into sight hold their pictures in the press's frame, and the
  // row two away is woken only once the slide is over.
  async wakeAfterSlide() {
    const rows = ['a', 'b', 'c', 'd', 'e'].map((id) => ({ id, title: id, items: cardsOf(id, 4) }));
    const t = await homeOpened({ answer: { rows } });
    const pictured = () => rows.map((r, i) => t.cardsIn(i).some((c) => c.querySelector('img')));
    const opened = pictured();
    t.key(DOWN);
    await t.step(20);
    const pressed = pictured();
    await t.step(300);
    return { opened, pressed, slid: pictured() };
  },
  // A Home that did not load says so and tries again; an empty library says what to do.
  async states() {
    let tries = 0;
    const t = await homeOpened({ answer: () => (tries++ ? { rows: [] } : [500, { ok: false }]) });
    const failed = { said: t.text('.tvh-msg')[0], focused: t.focusedRef() };
    t.key(OK);
    await t.step(50);
    return { failed, empty: t.text('.tvh-msg')[0], errors: t.errors };
  },
  // From a lower row Back comes to the first row; then it asks to leave.
  async back() {
    const t = await homeOpened();
    t.key(RIGHT);
    await t.step(20);
    t.key(DOWN);
    await t.step(20);
    t.key(DOWN);
    await t.step(20);
    const low = t.focusedRef();
    t.key(BACK);
    await t.step(150);
    const out = { low, back: t.focusedRef(), dialog: t.find('.tvx-dlg').length, top: t.win.TV.screen.top() };
    t.key(BACK);
    await t.step(150);
    out.then = t.find('.tvx-dlg').length;
    return out;
  },
  // A Home slower than the TV waits says so, after trying once more with the skeleton still up.
  async slow() {
    const t = await homeOpened({ answer: () => undefined });
    await t.step(15100);
    const retrying = { tries: t.paths('app/home').length, sk: t.find('.tvh-sk').length, said: t.find('.tvh-msg h2').length };
    await t.step(16000);
    const failed = { tries: t.paths('app/home').length, said: t.text('.tvh-msg')[0], focused: t.focusedRef() };
    let tries = 0;
    const later = await homeOpened({ answer: () => (tries++ ? HOME_ROWS() : undefined) });
    await later.step(15100);
    return { retrying, failed, drawn: later.text('.tvr-h') };
  },
  // A row the server marks pending is fetched from app/row and put in its place; the focus stays.
  async late() {
    const pending = { id: 'next', title: 'Watch next', items: [], after: null, pending: true };
    const more = { 'app/row/next': { items: cardsOf('n', 2), after: null } };
    const t = await homeOpened({ more, answer: { hero: null, rows: [HOME_ROWS().rows[0], pending, { id: 'films', title: 'Films', items: cardsOf('f', 3), after: null }] } });
    const out = { asked: t.paths('app/row/next').length, heads: t.text('.tvr-h'), focused: t.focusedRef(), hero: t.heroTitle() };
    t.key(DOWN);
    await t.step(20);
    out.below = t.focusedRef();
    // With every row late, the skeleton stays until one comes, and the focus goes to it.
    const all = await homeOpened({ more, answer: { hero: null, rows: [pending] } });
    out.alone = { heads: all.text('.tvr-h'), focused: all.focusedRef(), sk: all.find('.tvh-sk').length };
    return out;
  },
  // Up from the first row, and the bar while Home loads, land on the Home tab: OK there never asks to leave.
  async bar() {
    const loading = await homeOpened({ answer: () => undefined });
    const out = { loading: loading.focusedRef() };
    const t = await homeOpened();
    t.key(UP);
    await t.step(20);
    out.up = t.focusedRef();
    t.key(OK);
    await t.step(50);
    out.dialog = t.find('.tvx-dlg').length;
    return out;
  },
  // The Home tab, pressed with Home scrolled down, comes back to the first row.
  async tab() {
    const t = await homeOpened();
    t.key(DOWN);
    await t.step(20);
    t.key(DOWN);
    await t.step(20);
    t.hover(t.appDoc.body, 900, 300);
    t.hover(t.appDoc.getElementById('tva-home'), 500, 40);
    t.key(OK);
    await t.step(50);
    return { focused: t.focusedRef(), deep: t.find('.tvh')[0].className };
  },
  // The hero shows the card's backdrop across the screen; its poster where that does not load.
  async backdrop() {
    const answer = { rows: [{ id: 'films', title: 'Films', items: [cardOf('f1', { backdrop: '/art/f1' }), cardOf('f2', { backdrop: '/art/f2' })], after: null }] };
    const t = await homeOpened({ answer });
    const pics = () => t.find('.tvh-art img').map((n) => n.className + ' ' + n.src);
    const first = pics();
    t.key(RIGHT);
    await t.step(400);
    t.find('.tvh-back').pop().onerror();
    return { first, fallback: pics().slice(-1) };
  },
  // A person picked while Home is slow: the bar's Home tab meanwhile, where OK asks nothing; then the first row.
  async picked(press) {
    let tries = 0;
    const who = { ok: true, id: 1, name: 'Living room', people: [AMY, BOB], viewer: null, capabilities: {} };
    const t = await homeOpened({ answer: () => (tries++ ? HOME_ROWS() : undefined), more: {
      poll: () => ready({ people: ['amy', 'bob'], avatars: {}, viewer: tries ? { id: 1, name: 'amy' } : null, play: null }),
      me: who, viewer: { ...who, viewer: { id: 1, name: 'amy' } },
    } });
    const asked = t.find('.tvp-pick').length;
    t.key(OK);
    await t.step(50);
    const out = { asked, top: t.win.TV.screen.top(), waiting: t.focusedRef() };
    if (press) { t.key(OK); await t.step(50); }
    out.dialog = t.find('.tvx-dlg').length;
    await t.step(15100);
    out.came = t.focusedRef();
    return out;
  },
  // Ten minutes with no key dims Home and drifts it each minute; the first key only wakes it.
  async rest() {
    const t = await homeOpened();
    const looks = () => t.appDoc.documentElement.className.split(' ').filter((c) => /^tv-(rest|d\d)$/.test(c)).join(' ');
    await t.step(599000);
    const before = looks();
    await t.step(2000);
    const dimmed = looks();
    await t.step(60000);
    const drifted = looks();
    t.key(RIGHT);
    await t.step(20);
    const woke = { look: looks(), focused: t.focusedRef() };
    t.key(RIGHT);
    await t.step(20);
    return { before, dimmed, drifted, woke, moved: t.focusedRef() };
  },
};

const scenarios = {
  async app(name, arg) { return APP[name](arg); },
  async player(name, arg) { return PLAYER[name](arg); },
  async skip(name, arg) { return SKIPS[name](arg); },
  // A play whose stream could not level its sound, as the polls say it, and for how long.
  // `can`: 'no' where the server cannot level at all.
  async loudBroken(state, can) {
    const t = await skipping({ loud: null }, 2000);
    const said = () => t.written.filter((w) => w.includes('isn’t working')).length;
    const whileNull = said();
    const available = can !== 'no';
    t.now = film({ loud: state, loud_available: available });
    await t.step(1500);
    const first = note(t);
    await t.step(20000);
    const polled = said();
    t.now = film({ loud: 'on', loud_available: available });
    await t.step(1500);
    t.now = film({ loud: state, loud_available: available });
    await t.step(1500);
    return { whileNull, first, polled, again: said() };
  },
  // How long that note stays: looked at 4.5 s and 6.5 s after it came.
  async loudKept() {
    const t = await skipping({ loud: null }, 2000);
    t.now = film({ loud: 'failed' });
    let waited = 0;
    while (!note(t).shown && waited < 3000) { await t.step(100); waited += 100; }
    const came = note(t).shown;
    await t.step(4500);
    const later = note(t).shown;
    await t.step(2000);
    return { came, later, after: note(t).shown };
  },

  async rests(name) {
    const t = await left(name, 2000);
    const before = t.look();
    await t.step(4000);
    const looks = [];
    for (let i = 0; i < 5; i += 1) { looks.push(t.look()); await t.step(MINUTE); }
    return { before, looks };
  },
  async neverRests(name) {
    const t = await playing({ duration_s: 9000 });
    t.video.duration = 9000;
    if (name !== 'play') t.now = film({ state: name, url: null });
    const looks = [];
    for (let i = 0; i < 50; i += 1) {
      await t.step(MINUTE / 2);
      if (t.look()) looks.push(t.says());
    }
    return { looks, says: t.says() };
  },
  async wakes(by) {
    const t = await left(by === 'command' || by === 'plays' ? 'pause' : by === 'closed' ? 'ended' : 'idle', -2000);
    const dimmed = t.look();
    if (by === 'key') t.key(RIGHT);
    else if (by === 'pointer') { t.point('b1', 300); t.point('b1', 5); }
    else if (by === 'click') t.click('none');
    else if (by === 'wheel') t.wheel();
    else if (by === 'command') t.answers.poll = () => ready({ play: t.now, commands: [{ id: 8, kind: 'volume', level: 0.5 }] });
    else if (by === 'plays') t.answers.poll = () => ready({ play: t.now, commands: [{ id: 8, kind: 'play' }] });
    else if (by === 'closed') t.now = null;
    else t.answers.poll = () => ready({ play: film({ state: 'starting', url: null }) });
    if (!['key', 'pointer', 'click', 'wheel'].includes(by)) await t.step(2500);
    const woken = t.look();
    if (by === 'film') return { dimmed, woken };
    await t.step(4 * MINUTE);
    return { dimmed, woken, later: t.look() };
  },
  // the words that move bring a pointer that lies still to another place on them
  async pointerLiesStill() {
    const t = await left('idle', 1000);
    t.point('b1', 5);
    await t.step(10 * MINUTE + 1000);
    const dimmed = t.look();
    t.point('b1', 5);
    return [dimmed, t.look()];
  },
  // `admin`: the person chosen on the TV is one.
  async failsWith(arg) {
    const [error, admin] = arg.split(':');
    const t = await playing();
    t.answers.poll = () => ready({ play: t.now, viewer: { id: 1, name: 'amy' }, admin: Boolean(admin) });
    t.now = film({ state: 'failed', error, url: null });
    await t.step(1000);
    return t.says();
  },
  async failsAgain() {
    const t = await left('err', -2000);
    const dimmed = t.look();
    t.now = film({ play_id: 'p2', state: 'failed', error: 'tv', url: null });
    await t.step(1200);
    return [dimmed, t.look()];
  },
  async wakesWith(what) {
    const name = what === 'code' ? 'code' : what === 'pausedClick' ? 'pause' : what;
    const t = await left(name, -2000);
    t.answers.ask = { ok: true };
    t.answers.code = { ok: true, code: '111111', token: 'newer', expires_in_s: 300 };
    const asked = () => [t.paths('code').length, t.paths('ask').length];
    const before = asked();
    t.video.calls.length = 0;
    if (what === 'idle') t.click('b0');
    else if (what === 'pausedClick') t.click('b1');
    else t.key(OK);
    await t.step(100);
    const first = [asked().join() !== before.join(), t.video.calls.slice()];
    t.key(OK);
    await t.step(100);
    return { first, then: asked().join() !== before.join(), awake: t.look() };
  },
  // the same press twice on a dimmed page: what it did the first time, and the second
  async pressesTwice(page, how) {
    const t = await left(page, -2000);
    t.answers.ask = { ok: true };
    t.answers.code = { ok: true, code: '111111', token: 'newer', expires_in_s: 300 };
    const button = page === 'unpair' || page === 'pause' ? 'b1' : 'b0';
    const press = () => (how === 'key' ? t.key(OK) : how === 'space' ? t.space() : how === 'heldSpace' ? t.space(3) : t.tap(button, 5, how === 'heldTap' ? 900 : 0));
    const state = () => [t.sent.filter((c) => c.path !== 'poll').length, page === 'pause' ? '' : t.says().replace(/[0-9:]+/g, '')].join();
    const dimmed = t.look();
    const before = state();
    t.video.calls.length = 0;
    await press();
    const first = state() !== before;
    const calls = t.video.calls.slice();
    const woken = t.look();
    await t.step(50);
    await press();
    return { dimmed, woken, first, calls, then: state() !== before };
  },
  async pointsThenClicks() {
    const t = await left('ended', -2000);
    t.answers.ask = { ok: true };
    t.point('b0', 300);
    t.point('b0', 5);
    await t.step(1500);
    t.click('b0');
    return t.paths('ask').length;
  },
  // A click at a film's picture does what the play button does, unless it lands on a control.
  async taps(where) {
    const t = where === 'starting' ? tv({ kept: 'old' }) : await playing();
    if (where === 'starting') {
      t.answers.poll = () => ready({ play: film() });
      t.run();
      await t.step(50);
    }
    t.answers.ask = { ok: true };
    if (where === 'hidden') await t.step(10 * 1000);
    if (where === 'paused') { t.video.fire('pause'); t.now = film({ paused: true }); await t.step(100); }
    if (where === 'buffering') { t.video.stuck = true; for (let i = 0; i < 60 && !t.says().includes('Waiting for the network'); i += 1) await t.step(100); }
    const hiddenBefore = t.ov() === 'ov hide';
    t.video.calls.length = 0;
    const before = t.sent.length;
    if (where === 'button') t.click('b1');
    else if (where === 'note') t.click('sk');
    else t.clickPage();
    await t.step(100);
    return { calls: t.video.calls.slice(), sent: t.sent.slice(before).map((c) => c.path), hiddenBefore, shows: t.ov() };
  },
  async pairs() {
    const t = tv();
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.answers.poll = { ok: true, state: 'pairing', expires_in_s: 290, poll_ms: 2000 };
    t.run();
    await t.step(3000);
    const shown = t.says();
    const picture = (t.html().match(/<div class="qr"[^>]*><svg[^>]*>/) || [''])[0];
    const left = t.text('cd');
    const before = { ...t.store };
    t.answers.poll = ready({ name: '<b>Den</b>', owner: 'a&b' });
    await t.step(3000);
    return { shown, picture, left, before, asked: t.paths('code').map((c) => c.token), polled: t.last('poll').token, after: t.store, said: t.html() };
  },
  async codesStop() {
    const t = tv();
    t.answers.code = () => ({ ok: true, code: '111111', token: 'tok', expires_in_s: 300 });
    t.answers.poll = { ok: true, state: 'pairing', expires_in_s: 1, poll_ms: 60000 };
    t.run();
    await t.step(100 * 60000);
    const asked = t.paths('code').length;
    const said = t.says();
    t.key(OK); // for the light
    t.key(OK);
    await t.step(1000);
    return { asked, said, after: t.paths('code').length, now: t.says() };
  },
  async codeRanOut() {
    const t = tv();
    t.answers.code = () => ({ ok: true, code: '111111', token: 'tok', expires_in_s: 300 });
    t.answers.poll = { ok: true, state: 'pairing', expires_in_s: 1, poll_ms: 2000 };
    t.run();
    await t.step(301500);
    return { asked: t.paths('code').length, left: t.text('cd') };
  },
  async tooManyCodes() {
    const t = tv();
    t.answers.code = [429, { ok: false, error: 'rate_limited' }, '240'];
    t.run();
    await t.step(1000);
    const first = t.says();
    await t.step(199000);
    const said = t.says();
    const asked = t.paths('code').length;
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    await t.step(50000);
    return { first, said, asked, now: t.says() };
  },
  async unpairedElsewhere() {
    const t = await playing();
    t.answers.poll = GONE;
    await t.step(3000);
    return { said: t.says(), src: t.video.attrs.src || null, store: t.store };
  },
  async takenOver() {
    const t = await playing();
    t.now = null;
    await t.step(1500);
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'pairing', expires_in_s: 200, poll_ms: 2000 } : ready({ play: t.now }));
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.key(OK);
    await t.step(500);
    const shown = t.says();
    t.now = film({ play_id: 'p2' });
    await t.step(4000);
    t.video.fire('playing');
    const over = t.video.attrs.src;
    t.answers.poll = (c) => (c.token === 'fresh' ? ready({ owner: 'tobias', name: 'TV' }) : GONE);
    await t.step(3000);
    const said = t.says();
    const src = t.video.attrs.src || null;
    await t.step(5000);
    return { shown, over, said, src, store: t.store, then: t.says() };
  },
  async joined() {
    const t = await playing();
    const both = { people: ['maren', 'tobias'] };
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'pairing', expires_in_s: 200, poll_ms: 2000 } : ready({ play: t.now, ...both }));
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.key(OK);
    await t.step(500);
    const src = t.video.attrs.src;
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'joined', poll_ms: 2000 } : ready({ play: t.now, ...both }));
    await t.step(3000);
    const fresh = t.paths('poll').filter((c) => c.token === 'fresh').length;
    await t.step(10000);
    const after = t.paths('poll').filter((c) => c.token === 'fresh').length;
    const u = tv({ kept: 'old' });
    u.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'joined', poll_ms: 2000 } : ready(both));
    u.run();
    await u.step(1500);
    u.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    u.key(OK);
    await u.step(3000);
    return { src, kept: t.video.attrs.src, store: t.store, more: after - fresh, idle: u.says(), polled: u.last('poll').token };
  },
  // The TV is maren's; tobias, paired with it too, starts a film on it.
  async starter() {
    const t = tv({ kept: 'old' });
    const both = { owner: 'maren', people: ['maren', 'tobias'], avatars: { tobias: '/static/avatars/avatar-03.svg' } };
    t.answers.poll = () => ready({ ...both, play: film({ by: 'tobias' }) });
    t.run();
    await t.step(300);
    const u = tv({ kept: 'old' });
    u.answers.poll = () => ready({ ...both, play: film({ by: undefined }) });
    u.run();
    await u.step(300);
    return { says: t.says(), pictures: t.pictures().map((p) => p.src), nameless: u.says() };
  },
  // A film several watch together is theirs as one: as it starts, and over its picture.
  async watchedBy() {
    const faces = { tobias: '/static/avatars/avatar-03.svg', maren: '/static/avatars/avatar-05.svg' };
    const started = async (together, later) => {
      const t = tv({ kept: 'old' });
      t.answers.poll = () => ready({ people: ['maren', 'tobias', 'ines', 'ola'], avatars: faces, play: film({ by: 'tobias', together, ...(later ? { state: 'starting', url: null } : {}) }) });
      t.run();
      await t.step(300);
      const drawn = t.draws();
      // Whoever says they watch it too while the film is still on its way.
      if (later) { together = later; await t.step(2500); }
      return { says: t.says(), pictures: t.pictures().map((p) => p.src), faces: (t.html().match(/class="av av--s"/g) || []).length, html: t.html(), drawn: t.draws() - drawn };
    };
    // The line under the title, where it says anyone.
    const line = (t) => { const m = t.html().match(/<div class="who wg" id="wh">(.*?)<\/div>/); return m && m[1] ? m[0] : null; };
    const over = async (together) => {
      const t = await playing({ by: 'tobias', together });
      t.answers.poll = () => ready({ people: ['maren', 'tobias', 'ines'], avatars: faces, play: t.now });
      await t.step(2500);
      return t;
    };
    const two = await over(['maren']);
    const out = { two: await started(['maren']), four: await started(['maren', 'ines', 'ola']), line: line(two), alone: line(await over([])) };
    out.six = await started(['maren', 'ines', 'ola', 'ada', 'bo']);
    out.odd = (await started(['<b>&']))['html'];
    out.joined = await started([], ['maren']);
    // Whoever joins while it plays is named with the rest, and whoever pauses it is still named alone.
    const later = await over([]);
    later.now = film({ ...later.now, together: ['maren', 'ines'] });
    await later.step(2500);
    out.later = line(later);
    // The last of them gone while the controls show: the line goes before it is emptied.
    const wh = later.node('wh');
    later.now = film({ ...later.now, together: [] });
    const going = async () => { for (let i = 0; i < 60; i += 1) { await later.step(50); if (/is-gone/.test(wh.className)) return true; } return false; };
    out.going = [await going(), line(later) === out.later];
    await later.step(250);
    out.gone = [wh.className, line(later)];
    // One who comes after it has gone is said as the first was, and stays said.
    later.now = film({ ...later.now, together: ['ines'] });
    const back = () => /tobias and ines<\/div>$/.test(line(later) || '');
    for (let i = 0; i < 60 && !back(); i += 1) await later.step(50);
    const cls = wh.className;
    await later.step(400);
    out.back = [cls, back()];
    two.video.fire('pause');
    two.now = film({ ...two.now, state: 'paused', paused_by: 'tobias' });
    await two.step(2500);
    out.paused = { line: line(two), by: (two.html().match(/<span class="by">.*?<\/span>[^<]*<\/span>/) || [null])[0] };
    return out;
  },
  // Someone says on their phone that they watch what plays too: the TV says so once, as it happens.
  async watchingToo() {
    const t = app();
    // One of them has a picture; the others their letter.
    t.answers.poll = () => ready({ play: t.now || null, people: ['tobias', 'maren', 'ines', 'ola'], avatars: { maren: '/static/avatars/avatar-05.svg' } });
    t.run();
    await t.step(50);
    const toast = t.appDoc.getElementById('tvx-toast');
    const said = [];
    // What the toast holds: the words, and before them the faces, each by its letter, its picture
    // where it has one, and whether it was shown already.
    const read = () => {
      const card = toast.children[0];
      if (!card) return toast.textContent || '';
      const faces = card.children[0].children.map((f) => f.getAttribute('data-l') +
        (f.children[0] ? ' ' + f.children[0].src : '') + (/ was$/.test(f.className) ? ' (was)' : ''));
      return { faces, say: card.children[1].innerHTML, card: card.className };
    };
    const next = async (more) => {
      t.now = film({ by: 'tobias', via: 'tv', ...more });
      toast.textContent = '';
      await t.step(2200);
      said.push(read());
    };
    // One watched together from the start is not news.
    await next({ together: ['maren'] });
    await next({ together: ['maren', 'ines <i>'] });
    await next({ together: ['maren', 'ines <i>'] });
    await next({ together: [] });
    await next({ together: ['maren', 'ines', 'ola', 'ada'] });
    // Another play, though the same people watch it, is not news either.
    await next({ play_id: 'p2', together: ['maren', 'ines', 'ola', 'ada', 'bea'] });
    // One who comes while the last is still being told is told with them, landing beside the face
    // that shows already; and it is said over the film, at the top, where no subtitle is.
    t.now = film({ by: 'tobias', via: 'tv', play_id: 'p3', together: [] });
    await t.step(2200);
    t.now = film({ ...t.now, together: ['maren'] });
    await t.step(1100);
    said.push(toast.className);
    t.now = film({ ...t.now, together: ['maren', 'ines'] });
    await t.step(1100);
    said.push(read(), toast.className);
    await t.step(4200);
    said.push(toast.className);
    // Nor one who joins as it loads, whom its own page names with the rest: then or after.
    const mode = t.win.MMTV.mode;
    t.win.MMTV.mode = () => 'load';
    await next({ play_id: 'p3', together: ['maren', 'ines', 'bo'] });
    t.win.MMTV.mode = mode;
    await next({ play_id: 'p3', together: ['maren', 'ines', 'bo'] });
    // What is said next in plain words takes the toast whole.
    t.win.TV.toast('Plain words');
    said.push(read(), toast.className);
    return said;
  },
  // mediaman was updated while the page was open: it loads itself anew once nothing plays, and
  // once only for a version, should what loads be the page as it was.
  async renewed() {
    const t = tv({ kept: 'old', version: 'aaa' });
    t.now = film();
    t.answers.poll = () => ready({ v: 'bbb', play: t.now });
    t.run();
    await t.step(3000);
    const playing = t.reloads.length;
    t.now = null;
    await t.step(3000);
    const idle = t.reloads.length;
    const u = tv({ kept: 'old', version: 'aaa' });
    u.store['mm-tv-version'] = 'bbb';
    u.answers.poll = () => ready({ v: 'bbb' });
    u.run();
    await u.step(3000);
    const same = tv({ kept: 'old', version: 'bbb' });
    same.answers.poll = () => ready({ v: 'bbb' });
    same.run();
    await same.step(3000);
    return { playing, idle, kept: t.store['mm-tv-version'], again: u.reloads.length, current: same.reloads.length };
  },
  // tobias, paired with maren's TV too, starts a film on it and then pairs it anew: the TV is
  // still his, whether it was told it lost its token first or not.
  async reclaimed(how) {
    const t = tv({ kept: 'old' });
    const both = { people: ['maren', 'tobias'] };
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'pairing', expires_in_s: 200, poll_ms: 2000 } : ready({ ...both, play: t.now }));
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.run();
    await t.step(1500);
    t.key(OK);
    await t.step(500);
    t.now = film({ by: 'tobias' });
    let started = '';
    for (let i = 0; i < 30 && !started; i += 1) {
      await t.step(50);
      if (t.says().includes('starting it')) started = t.says();
    }
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(1000);
    const his = ready({ owner: 'tobias', name: 'TV', people: ['tobias'] });
    if (how === 'refused') {
      t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'pairing', expires_in_s: 200, poll_ms: 2000 } : GONE);
      await t.step(2500);
    }
    t.answers.poll = (c) => (c.token === 'fresh' ? his : how === 'refused' ? GONE : ready({ ...both, play: t.now }));
    let said = '';
    for (let i = 0; i < 40 && !said; i += 1) {
      await t.step(100);
      if (/Someone else|Connected to/.test(t.says())) said = t.says();
    }
    return { started, said };
  },
  // Many people paired with one TV, as it is ready and as it was just paired.
  async crowd(n) {
    const people = ['maren', 'tobias', 'juniper', 'oskar', 'ines', 'kofi', 'lena', 'mats', 'noor'].slice(0, Number(n));
    const t = tv({ kept: 'old' });
    t.answers.poll = (c) => (c.token === 'fresh' ? ready({ people }) : ready({ people, poll_ms: 2000 }));
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.run();
    await t.step(1500);
    const idle = t.html();
    t.key(OK);
    let conn = '';
    for (let i = 0; i < 60 && !conn; i += 1) {
      await t.step(100);
      if (t.says().includes('so films can start with sound')) conn = t.html();
    }
    return { idle, conn };
  },
  // The stream fails once as it starts and plays at the next try.
  async faltersAtStart() {
    const t = tv({ kept: 'old' });
    t.answers.poll = () => ready({ play: t.now });
    t.now = film();
    t.run();
    await t.step(50);
    const seen = [];
    t.video.fire('error');
    for (let i = 0; i < 12; i += 1) { await t.step(100); seen.push(t.says()); }
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    return { seen, now: t.says() };
  },
  async faces() {
    const t = tv({ kept: 'old' });
    const photo = '/api/tv/device/avatar/1/2?v=ab&k=cd';
    t.answers.poll = () => ready({ people: ['maren', 'tobias'], avatars: { maren: photo } });
    t.run();
    await t.step(1500);
    const pictures = t.pictures();
    const before = pictures.map((p) => [p.src, p.className]);
    pictures[0].onerror.call(pictures[0]);
    return { before, after: pictures[0].className, html: t.html(), says: t.says() };
  },
  async shared() {
    const t = tv({ kept: 'old' });
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'pairing', expires_in_s: 290, poll_ms: 2000 } : ready({ people: ['maren'], poll_ms: 2000 }));
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.run();
    await t.step(1500);
    t.key(OK);
    await t.step(1000);
    const code = t.says();
    const paused = async (people) => {
      const p = await playing();
      p.answers.poll = () => ready({ play: p.now, people, avatars: { maren: '/static/avatars/avatar-05.svg' } });
      p.video.fire('pause');
      p.now = film({ state: 'paused', paused_by: 'maren' });
      await p.step(2500);
      return { says: p.says(), pictures: p.pictures().map((x) => x.src), chip: (p.html().match(/<div class="pz" id="pz">.*?<\/div><\/div>/) || [''])[0] };
    };
    const alone = await paused(['maren']);
    const both = await paused(['maren', 'tobias']);
    return { code, alone: alone.says, both: both.says, pictured: both.pictures, chips: [alone.chip, both.chip] };
  },
  // The code for a second person, then that person joins, then OK goes on to the page it was on.
  async joinFades() {
    const t = tv({ kept: 'old' });
    let state = 'pairing';
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state, expires_in_s: 290, poll_ms: 2000 } : ready({ people: state === 'joined' ? ['maren', 'tobias'] : ['maren'], poll_ms: 2000 }));
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.run();
    await t.step(1500);
    t.key(OK);
    await t.step(1000);
    const code = t.says().includes('482 916');
    state = 'joined';
    for (let i = 0; i < 40 && !t.says().includes('can play here'); i += 1) await t.step(100);
    const join = { says: t.says().includes('maren and tobias can play here'), entering: t.entering(), left: t.left().includes('482 916') };
    t.key(OK);
    await t.step(50);
    const back = { entering: t.entering(), left: t.left().includes('can play here') };
    await t.step(1000);
    state = 'pairing';
    t.key(OK);
    await t.step(50);
    return { code, join, back, again: { code: t.says().includes('482 916'), entering: t.entering(), left: t.left().includes('is ready') } };
  },
  // A paired TV shows a code to pair another person, and Back is pressed: the code is let go of
  // and ended on the server, and the TV no longer asks after it.
  async anotherPersonBack() {
    const t = tv({ kept: 'old' });
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'pairing', expires_in_s: 290, poll_ms: 2000 } : ready());
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.answers['code/drop'] = { ok: true };
    t.run();
    await t.step(1500);
    t.key(OK);
    await t.step(3000);
    const shown = t.says().includes('482 916');
    const polledBefore = t.sent.filter((c) => c.path === 'poll' && c.token === 'fresh').length;
    t.key(BACK);
    const from = t.sent.length;
    await t.step(10000);
    const after = t.sent.slice(from);
    return {
      shown, polledBefore, code: t.says().includes('482 916'),
      dropped: t.paths('code/drop').map((c) => c.token),
      polledAfter: after.filter((c) => c.path === 'poll' && c.token === 'fresh').length,
    };
  },
  // The same, with Back pressed before the code has come: the TV stays on its idle page, and the
  // code that comes late is ended on the server and not asked after.
  // `then`: 'unpair', Unpair this TV is pressed after Back, still before the code comes.
  async anotherPersonBackEarly(then) {
    const t = tv({ kept: 'old' });
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'pairing', expires_in_s: 290, poll_ms: 2000 } : ready());
    t.answers.code = [200, { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 }, 0, 2000];
    t.answers['code/drop'] = { ok: true };
    t.run();
    await t.step(1500);
    t.key(OK);
    await t.step(300);
    t.key(BACK);
    if (then === 'unpair') {
      await t.step(100);
      t.key(RIGHT);
      t.key(OK);
    }
    await t.step(10000);
    return {
      code: t.says().includes('482 916'), idle: t.says().includes(then === 'unpair' ? 'Unpair this TV?' : 'is ready'),
      dropped: t.paths('code/drop').map((c) => c.token),
      polled: t.sent.filter((c) => c.path === 'poll' && c.token === 'fresh').length,
    };
  },
  async unpairedWithACodeShown() {
    const t = tv({ kept: 'old' });
    t.answers.poll = ready();
    t.run();
    await t.step(1500);
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.key(OK);
    await t.step(500);
    const showing = t.says();
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'pairing', expires_in_s: 200, poll_ms: 2000 } : GONE);
    await t.step(6000);
    const said = t.says();
    t.answers.poll = ready({ owner: 'tobias' });
    await t.step(3000);
    const late = t.says();
    const u = tv({ kept: 'old' });
    u.answers.poll = ready();
    u.run();
    await u.step(1500);
    u.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    u.key(OK);
    await u.step(500);
    u.key(RIGHT); u.key(OK);
    u.answers.poll = GONE;
    await u.step(6000);
    return { showing, said, late, gone: u.says(), store: u.store };
  },
  async loads() {
    const t = tv({ kept: 'old' });
    t.answers.poll = () => ready({ play: film() });
    // Nothing moves until it plays.
    t.video.stuck = true;
    t.run();
    await t.step(50);
    const first = t.says();
    t.video.fire('loadedmetadata');
    await t.step(1500);
    const at = t.video.currentTime;
    const loading = t.last('poll').body.report;
    t.video.stuck = false;
    t.video.fire('playing');
    await t.step(4000);
    return { first, at: Math.round(at), src: t.video.src, loading: loading.state, report: t.last('poll').body.report, calls: t.video.calls, polls: t.sent.length };
  },
  async openedAgain() {
    const t = await playing();
    await t.step(20000);
    const at = Math.floor(t.video.currentTime);
    const u = tv({ kept: 'old' });
    Object.assign(u.store, t.store);
    u.answers.poll = () => ready({ play: film() });
    u.run();
    await u.step(50);
    u.video.fire('loadedmetadata');
    // Where it was put, as it may play on a moment from there before its length is known.
    const behind = at - u.video.sets[0];
    const other = tv({ kept: 'old' });
    Object.assign(other.store, t.store);
    other.answers.poll = () => ready({ play: film({ play_id: 'p9' }) });
    other.run();
    await other.step(50);
    other.video.fire('loadedmetadata');
    t.answers.poll = GONE;
    await t.step(3000);
    return { behind, other: other.video.sets[0], store: t.store };
  },
  async stopsWhileAway() {
    const t = await playing();
    t.answers.ask = undefined;
    t.answers.poll = undefined;
    t.key(413);
    const at = t.video.currentTime;
    const first = { paused: t.video.paused, said: t.says() };
    await t.step(12000);
    const then = t.says();
    t.key(413);
    const asks = t.paths('ask').map((c) => c.body.what);
    t.key(415);
    await t.step(600);
    return { first, still: t.video.currentTime - at < 1, then, asks, plays: !t.video.paused, last: t.says() };
  },
  // mediaman answers, and refuses: the TV says why, and never that it could not reach Plex.
  async refusals() {
    const upnext = film({ state: 'upnext', url: null, upnext_in_s: 9, next: { season: 1, episode: 5, title: 'Windfall' } });
    const t = await playing();
    t.answers.poll = () => ready({ play: upnext });
    await t.step(1100);
    t.answers.ask = [409, { ok: false, error: 'no_next' }];
    t.key(RIGHT); t.key(OK);
    await t.step(100);
    const next = t.says();
    const u = await playing();
    u.answers.poll = () => ready({ play: film({ state: 'ended', url: null }) });
    await u.step(1100);
    u.answers.ask = [409, { ok: false, error: 'not_playing' }];
    u.key(OK);
    await u.step(100);
    const again = u.says();
    const v = await playing();
    v.answers.ask = [429, { ok: false, error: 'rate_limited' }];
    v.answers.poll = undefined;
    v.key(413);
    await v.step(100);
    return { next, again, stop: v.says() };
  },
  // The countdown runs out and the next episode cannot start: the card says so, and tries again.
  async autoFails() {
    const t = await playing();
    let left = 3;
    t.answers.poll = () => ready({ play: film({ state: 'upnext', url: null, upnext_in_s: (left = Math.max(0, left - 1)), next: { season: 1, episode: 5, title: 'Windfall' } }) });
    t.answers.ask = [502, { ok: false, error: 'unreachable' }];
    await t.step(4000);
    const failed = t.says();
    await t.step(5500);
    return { failed, retried: t.says(), asks: t.paths('ask').length };
  },
  // The address to type breaks only after a dot or a slash.
  async longAddress() {
    const t = tv({ base: 'https://mediaman.vilmar-family-home.duckdns.org:8443' });
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.answers.poll = { ok: true, state: 'pairing', expires_in_s: 290, poll_ms: 2000 };
    t.run();
    await t.step(3000);
    return (t.html().match(/<div class="addr[^"]*">(.*?)<\/div>/) || [])[1];
  },
  // The title keeps clear of a skip note while the note is up, and has the room back after.
  async noteRoom() {
    const t = await skipping({}, 12000);
    t.key(UP);
    await t.step(2500);
    const counting = { note: note(t).shown, top: t.node('tp').className };
    t.key(BACK);
    return { counting, after: t.node('tp').className };
  },
  // The wait for a code after too many counts down as it goes.
  async slowCounts() {
    const t = tv();
    t.answers.code = [429, { ok: false, error: 'rate_limited' }, '125'];
    t.run();
    await t.step(1000);
    const first = t.says();
    await t.step(71000);
    const later = t.says();
    await t.step(40000);
    return { first, later, last: t.says() };
  },
  async noInlineStyle() {
    const play = film({ art_url: '/api/tv/device/art/a"b', chapters: [{ start_s: 720 }], markers: [{ start_s: 60, end_s: 144 }] });
    const t = await playing({ ...play });
    const over = [t.html(), ['m0', 'm1', 'm2'].map((id) => t.style(id).left)];
    const out = [];
    for (const state of ['starting', 'upnext', 'still', 'ended']) {
      t.now = { ...play, play_id: state, state, url: null };
      await t.step(1200);
      out.push([t.html(), t.style('pic').backgroundImage]);
    }
    t.now = { ...t.now, art_url: '/api/tv/device/art/other' };
    await t.step(1200);
    return { over, out, other: t.style('pic').backgroundImage };
  },
  async artAtTheScreensWidth() {
    const t = await playing({ art_url: '/api/tv/device/art/a' });
    t.win.TV = { api: { width: () => 1280 } };
    t.now = { ...t.now, play_id: 'again', state: 'starting', url: null, art_url: '/api/tv/device/art/b' };
    await t.step(1200);
    const plain = t.style('pic').backgroundImage;
    t.now = { ...t.now, art_url: '/api/tv/device/art/c?k=1' };
    await t.step(1200);
    return { plain, queried: t.style('pic').backgroundImage };
  },
  async landsOff() {
    const t = tv({ kept: 'old' });
    t.video.land = 5;
    t.answers.poll = () => ready({ play: film() });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(9000);
    const sets = t.video.sets.length;
    return { sets, state: t.last('poll').body.report.state, at: t.last('poll').body.report.position_s > 105 };
  },
  // a browser that ignores a seek until it plays; it starts paused, or plays at once, and may take
  // a moment more after it has begun
  async inertUntilItPlays(how) {
    const t = tv({ kept: 'old' });
    t.video.inert = true;
    t.answers.poll = () => ready({ play: film({ start_s: 1200, paused: how === 'paused' }) });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('canplay');
    await t.step(how === 'paused' ? 12000 : 3000);
    if (how === 'paused') t.key(OK);
    if (how !== 'slow') t.video.inert = false;
    t.video.fire('playing');
    await t.step(1200);
    t.video.inert = false;
    await t.step(3000);
    return { at: t.paths('poll').map((c) => c.body.report).filter(Boolean).map((b) => b.position_s), kept: t.store['mm-tv-place'] || '', time: t.video.currentTime };
  },
  // a browser that takes a while to seek, lands off, and says it plays only meanwhile
  async playsWhileItSeeks(off) {
    const t = tv({ kept: 'old' });
    t.video.slow = Number(off);
    t.answers.poll = () => ready({ play: film({ start_s: 1200 }) });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    await t.step(100);
    t.video.fire('playing');
    await t.step(9000);
    return { report: t.last('poll').body.report, said: t.says(), sets: t.video.sets.length, reported: t.paths('poll').map((c) => c.body.report).filter(Boolean).map((b) => b.position_s) };
  },
  // mediaman goes away over a film and answers again: as another, or as the same with nothing on
  async restarts(how) {
    const t = await playing();
    let boot = 'a';
    t.now = film({ title: '<b>Orchard', state: how === 'over' ? 'upnext' : 'playing', url: how === 'over' ? null : film().url });
    t.answers.poll = () => ready({ play: t.now, boot });
    await t.step(1500);
    t.answers.poll = [502, null];
    await t.step(3000);
    t.answers.poll = () => ready({ play: t.now, boot });
    if (how !== 'same') boot = 'b';
    t.now = how === 'goes on' ? film({ play_id: 'p2' }) : null;
    await t.step(2500);
    const said = t.says();
    const src = t.video.attrs.src || null;
    const html = t.html();
    if (how === 'key') t.key(LEFT);
    if (how === 'press') t.click('b0');
    const pressed = t.says();
    const stays = how === 'key' || how === 'press' ? 1000 : 4000;
    await t.step(stays);
    const still = t.says();
    await t.step(8000);
    return { said, src, pressed, still, then: t.says(), raw: html.includes('<b>Orchard') };
  },
  // A film that was lost goes on by itself: after a restart, paused, after the network dropped out,
  // refused, or not after a stop with nothing gone wrong. `flaky`: the first asks after a restart
  // meet a proxy's error and a lost answer; `flakyNetwork`, the same after the network dropped out.
  async resumes(how) {
    const t = await playing();
    let boot = 'a';
    const network = how === 'network' || how === 'flakyNetwork';
    const answer = () => ready({ play: t.now, boot, resume: t.now ? 'ticket-' + t.now.play_id : null });
    t.now = film({ state: 'playing' });
    t.answers.poll = answer;
    await t.step(1500);
    if (how === 'paused') { t.video.pause(); t.video.fire('pause'); }
    await t.step(1500);
    if (how !== 'stopped') t.answers.poll = [502, null];
    await t.step(network ? 9000 : 3000);
    const at = t.video.currentTime;
    if (!network && how !== 'stopped') boot = 'b';
    t.now = null;
    t.answers.ask = how === 'refused' ? [409, { ok: false, error: 'not_playing' }] : { ok: true };
    const flaky = [[502, null], [0, null], { ok: true }];
    if (how === 'flaky' || how === 'flakyNetwork') t.answers.ask = () => flaky.shift();
    t.answers.poll = answer;
    await t.step(how.startsWith('flaky') ? 4500 : 2500);
    const said = t.says();
    const held = t.node('fr').className;
    const asks = t.paths('ask').map((c) => c.body);
    if (asks.length && how !== 'refused') t.now = film({ play_id: 'p2', state: 'loading', start_s: asks[0].position_s, paused: asks[0].paused });
    await t.step(1500);
    t.video.fire('loadedmetadata');
    await t.step(500);
    const out = { asks, at, said, held, then: t.says(), src: t.video.attrs.src || null, put: t.video.sets.pop(), playing: !t.video.paused };
    t.video.fire('playing');
    await t.step(500);
    return { ...out, freed: t.node('fr').className, pill: t.node('nw').className, now: t.says() };
  },
  // mediaman comes back from an update with new scripts while a film played: the page picks the
  // film up first, and loads the new scripts only once nothing plays.
  async resumesUpdated() {
    const t = tv({ kept: 'old', version: 'aaa' });
    let boot = 'a', v = 'aaa';
    t.now = film({ state: 'playing' });
    t.answers.poll = () => ready({ play: t.now, boot, v, resume: t.now ? 'ticket-' + t.now.play_id : null });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(3000);
    const poll = t.answers.poll;
    t.answers.poll = [502, null];
    await t.step(3000);
    boot = 'b'; v = 'bbb';
    t.now = null;
    t.answers.ask = { ok: true };
    t.answers.poll = poll;
    await t.step(2500);
    const asks = t.paths('ask').length, during = t.reloads.length;
    t.now = film({ play_id: 'p2', state: 'playing' });
    await t.step(3000);
    const playing = t.reloads.length;
    t.now = null;
    await t.step(3000);
    return { asks, during, playing, idle: t.reloads.length };
  },
  // A page opened again while mediaman was away goes on from the place it kept.
  async resumesReopened(how) {
    const t = tv({ kept: 'old' });
    t.store['mm-tv-resume'] = JSON.stringify({ ticket: 'ticket-p1', id: 'p1', boot: 'a', title: 'Glass Orchard', paused: true });
    t.store['mm-tv-place'] = 'p1 1500';
    t.answers.poll = () => ready({ boot: 'b' });
    // A ticket that ran out while the page was closed.
    t.answers.ask = how === 'expired' ? [409, { ok: false, error: 'not_playing' }] : { ok: true };
    t.run();
    await t.step(1500);
    return { asks: t.paths('ask').map((c) => c.body), said: t.says(), kept: t.store['mm-tv-resume'] || null };
  },
  // The TV goes to standby while its film plays, the film goes to a phone meanwhile, and the TV wakes.
  // `answering`: mediaman goes on answering while the page is put away, as a TV's browser may poll on.
  async standby(how) {
    const t = await playing();
    t.now = film({ state: 'playing' });
    t.answers.poll = () => ready({ play: t.now, boot: 'a', resume: t.now ? 'ticket-p1' : null });
    await t.step(1500);
    const before = Boolean(t.store['mm-tv-resume']);
    t.hide(true);
    if (how !== 'answering') t.answers.poll = [502, null];
    await t.step(12000);
    if (how === 'answering') return { before, kept: t.store['mm-tv-resume'] || null };
    t.now = null;
    t.answers.poll = () => ready({ play: null, boot: 'a' });
    t.answers.ask = { ok: true };
    t.hide(false);
    await t.step(3000);
    return { before, asks: t.paths('ask').length, kept: t.store['mm-tv-resume'] || null, said: t.says() };
  },
  // a page opened after the restart knew of no film, and one that shows nothing has nothing to say
  async restartsIdle() {
    const t = tv({ kept: 'old' });
    let boot = 'a';
    t.answers.poll = () => ready({ boot });
    t.run();
    await t.step(1500);
    boot = 'b';
    await t.step(4000);
    return t.says();
  },
  async pages() {
    const t = await playing();
    const out = { toPlay: [t.left().includes('is starting it') || t.entering(), t.leaving().some((n) => n[0])] };
    await t.step(1000);
    out.cleared = t.left();
    t.key(OK);
    out.paused = [t.left(), t.entering()];
    t.key(OK);
    t.now = film({ state: 'upnext', url: null, upnext_in_s: 9, next: { season: 1, episode: 5, title: 'Windfall' } });
    await t.step(1020);
    const at = t.entering();
    let left = t.left();
    t.now = null;
    for (let i = 0; i < 12 && !t.says().includes('is ready'); i += 1) await t.step(100);
    left = t.left();
    out.idle = [at, t.entering(), left.includes('Windfall'), t.leaving().some((n) => n[0])];
    t.answers.poll = ready({ name: 'Den' });
    await t.step(3500);
    out.renamed = [t.says().includes('Den is ready'), t.left(), t.entering()];
    return out;
  },
  // the controls of a film as its page leaves
  // The controls of a film paused while they were away come back in from where they went.
  async pausedWhileHidden() {
    const t = await playing();
    await t.step(4500);
    const before = t.ov();
    t.answers.poll = () => ready({ play: t.now, commands: [{ id: 8, kind: 'pause' }] });
    for (let i = 0; i < 20 && !t.says().includes('Paused'); i += 1) await t.step(100);
    const classes = t.node('ov').classes, paused = t.says().includes('Paused');
    t.key(OK);
    const line = (t.node('bt').children[0] || {}).className;
    return { before, classes, paused, line, said: t.says().includes('Paused') };
  },
  // Each status a film goes through, and the page after it, as the page before gives way to it.
  async everyChangeFades() {
    const t = await playing();
    const seen = [];
    const next = async (name, words, gone) => {
      const there = () => (gone ? !t.says().includes(words) : t.says().includes(words));
      for (let i = 0; i < 60 && !there(); i += 1) await t.step(100);
      seen.push([name, there(), t.entering(), t.left() !== '']);
    };
    t.video.stuck = true;
    await next('waiting', 'Waiting for the network');
    t.video.stuck = false;
    await next('playing', 'Waiting for the network', true);
    t.now = film({ state: 'upnext', url: null, upnext_in_s: 9, next: { season: 1, episode: 5, title: 'Windfall' } });
    await next('next episode', 'Windfall');
    t.now = film({ state: 'ended', url: null });
    await next('ended', 'the end');
    t.now = film({ state: 'failed', url: null, error: 'tv' });
    await next('error', 'play here');
    t.now = film({ state: 'still', url: null, still_in_s: 120 });
    await next('still watching', 'still watching');
    t.now = null;
    await next('ready', 'is ready');
    return seen;
  },
  async barLeaves() {
    const t = await playing({ chapters: [{ start_s: 720 }, { start_s: 1440 }] });
    t.now = film({ chapters: t.now.chapters, state: 'upnext', url: null });
    for (let i = 0; i < 12 && !t.left(); i += 1) await t.step(100);
    const styles = t.leaving().map((n) => n[1]);
    return { moved: styles.map((x) => x.transform).filter(Boolean), left: styles.map((x) => x.left).filter(Boolean), ids: t.leaving().filter((n) => n[0]).length };
  },
  async pointer() {
    const t = tv({ kept: 'old' });
    t.answers.poll = ready();
    t.run();
    await t.step(50);
    const look = () => [t.node('b0').className, t.node('b1').className, t.held()];
    const first = look();
    // Where the pointer is first told of is only where it lies; from there it travels.
    t.point('b1', 300);
    t.point('b1', 5);
    const over = look();
    // the page moves under a pointer that lies still
    t.key(LEFT);
    t.point('b1', 5);
    const still = look();
    t.point('b1', 6);
    t.click('b1');
    const asks = t.says();
    t.key(RIGHT);
    const keyed = t.held();
    t.node('b0').focus();
    const tabbed = look();
    t.key(OK);
    return { first, over, still, asks, keyed, tabbed, kept: t.says() };
  },
  async usedCodeSeenLate(what) {
    const t = tv();
    const codes = [{ code: '482916', token: 'fresh' }, { code: '111111', token: 'newer' }, { code: '222222', token: 'third' }];
    t.answers.code = () => ({ ok: true, expires_in_s: 300, ...codes.shift() });
    t.answers.poll = { ok: true, state: 'pairing', expires_in_s: 290, poll_ms: 2000 };
    t.run();
    await t.step(1000);
    t.key(OK);
    await t.step(500);
    t.key(OK);
    await t.step(60000);
    const polled = () => ['fresh', 'newer', 'third'].map((k) => t.paths('poll').filter((c) => c.token === k).length);
    const count = polled();
    if (what === 'gone') t.answers.poll = (c) => (c.token === 'third' ? { ok: true, state: 'pairing', poll_ms: 2000 } : GONE);
    else t.answers.poll = (c) => (c.token === 'fresh' ? ready() : { ok: true, state: 'pairing', poll_ms: 2000 });
    await t.step(3000);
    const said = t.says();
    const then = polled();
    await t.step(10000);
    return { count, said, quiet: polled()[0] === then[0] && polled()[1] === then[1], store: t.store['mm-tv'] || null };
  },
  async shortSeek() {
    const t = await playing();
    const at = t.video.currentTime;
    t.answers.poll = () => ready({ play: t.now, commands: [{ id: 8, kind: 'seek', position_s: at - 1.5 }] });
    t.video.sets.length = 0;
    await t.step(1800);
    return [t.video.sets[0] - at, t.last('poll').body.ack];
  },
  async clockBack() {
    const t = await playing();
    t.answers.ask = { ok: true };
    t.jump(-3600e3);
    const polls = t.paths('poll').length;
    t.key(OK);
    await t.step(3000);
    const told = t.paths('poll').length - polls;
    t.key(OK);
    await t.step(600);
    t.video.stuck = true;
    await t.step(4000);
    const state = t.last('poll').body.report.state;
    t.answers.poll = () => ready({ play: film({ state: 'upnext', url: null, upnext_in_s: 2 }) });
    await t.step(1100);
    t.answers.poll = undefined;
    t.jump(-3600e3);
    await t.step(4000);
    return { told, state, asks: t.paths('ask').map((c) => c.body.what) };
  },
  async badCommand() {
    const t = await playing();
    let n = 0;
    Object.defineProperty(t.video, 'volume', { get: () => 1, set() { n += 1; throw new TypeError('no'); } });
    t.answers.poll = () => ready({ play: t.now, commands: [{ id: 8, kind: 'volume' }, { id: 9, kind: 'pause' }] });
    await t.step(1100);
    const polls = t.paths('poll').length;
    await t.step(5000);
    return { more: t.paths('poll').length > polls, times: n, paused: t.video.paused, ack: t.last('poll').body.ack };
  },
  async brokenPlay() {
    const t = await playing();
    t.video.load = () => { throw new Error('no'); };
    t.now = film({ play_id: 'p2' });
    await t.step(1100);
    const polls = t.paths('poll').length;
    await t.step(5000);
    return t.paths('poll').length > polls;
  },
  async usedCodeAndNewCode() {
    const t = tv({ kept: 'old' });
    t.answers.poll = ready();
    t.run();
    await t.step(1500);
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.key(OK);
    await t.step(200);
    // Someone enters the code: the old token is refused before the new one is asked.
    t.answers.poll = (c) => (c.token === 'fresh' ? ready({ owner: 'tobias' }) : GONE);
    t.answers.code = { ok: true, code: '111111', token: 'newer', expires_in_s: 300 };
    t.key(OK);
    await t.step(1500);
    return { said: t.says(), store: t.store, asked: t.paths('code').length };
  },
  // How long the page before stays once the next takes its place: `ms` after the swap.
  async leaves(ms) {
    const t = await playing();
    t.now = film({ state: 'ended', url: null });
    for (let i = 0; i < 3000 && !t.left(); i += 1) await t.step(1);
    const swapped = t.left() !== '';
    await t.step(Number(ms));
    return { swapped, there: t.left() !== '' };
  },
  // The ticket kept on the TV, as mediaman hands it a fresh one with each answer.
  async ticketKeptFresh() {
    const t = await playing();
    let n = 0;
    t.answers.poll = () => { n += 1; return ready({ play: t.now, boot: 'a', resume: 'ticket-' + n }); };
    await t.step(20000);
    return { given: n, kept: JSON.parse(t.store['mm-tv-resume']).ticket };
  },
  // The pages a film starts under and ends on, as drawn.
  async artPages() {
    const t = tv({ kept: 'old' });
    t.now = film({ state: 'loading' });
    t.answers.poll = () => ready({ play: t.now });
    // Nothing moves until it plays.
    t.video.stuck = true;
    t.run();
    await t.step(1500);
    const starting = t.html();
    t.now = film({ state: 'ended', url: null });
    await t.step(1500);
    return { starting, ended: t.html() };
  },
  async bootWaits() {
    const t = tv({ kept: 'old' });
    t.run();
    const boot = t.html();
    t.answers.poll = ready({ play: film() });
    await t.step(10000);
    return { boot, later: t.html() };
  },
  // The code for another person shown, a film comes, and this TV is unpaired while it plays: the
  // film ends on a page that waits on the code, which takes no press.
  async unpairedUnderFilm() {
    const t = tv({ kept: 'old' });
    t.now = null;
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'pairing', expires_in_s: 290, poll_ms: 2000 } : ready({ play: t.now }));
    t.run();
    await t.step(1500);
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.key(OK);
    await t.step(500);
    t.answers['code/drop'] = { ok: true };
    t.now = film();
    await t.step(1500);
    t.answers.poll = (c) => (c.token === 'fresh' ? undefined : GONE);
    await t.step(1500);
    const said = t.says();
    t.key(OK);
    await t.step(200);
    return { said, asked: t.paths('code').length };
  },
  // The code for another person shown, a film comes and goes, and then this TV is unpaired.
  async codeUnderFilm() {
    const t = tv({ kept: 'old' });
    t.now = null;
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'pairing', expires_in_s: 290, poll_ms: 2000 } : ready({ play: t.now }));
    t.run();
    await t.step(1500);
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.key(OK);
    await t.step(500);
    // A film comes over the code, which stays good while it plays, and then goes, leaving the TV on
    // its idle page.
    t.answers['code/drop'] = { ok: true };
    t.now = film();
    await t.step(1500);
    const during = t.paths('code/drop').length;
    t.now = null;
    await t.step(1500);
    const dropped = t.paths('code/drop').map((c) => c.token);
    t.answers.poll = (c) => (c.token === 'fresh' ? undefined : GONE);
    await t.step(1500);
    const said = t.says();
    t.key(OK);
    await t.step(200);
    return { said, asked: t.paths('code').length, during, dropped };
  },
  // a browser that loads nothing, or no more than what it must, before it plays
  async pausedWithNothingLoaded(events) {
    const t = tv({ kept: 'old' });
    t.answers.poll = () => ready({ play: film({ paused: true }) });
    t.run();
    await t.step(50);
    if (events === 'metadata') t.video.fire('loadedmetadata');
    await t.step(events === 'metadata' ? 1500 : 8000);
    const report = t.last('poll').body.report;
    const src = t.video.sets.length;
    let loads = 0;
    const load = t.video.load;
    t.video.load = function () { loads += 1; load.call(this); };
    await t.step(100000);
    const late = t.last('poll').body.report.state;
    t.key(OK);
    await t.step(100);
    return { state: report.state, at: report.position_s, loads, late, plays: !t.video.paused, src };
  },
  async commands() {
    const t = await playing();
    const cs = [{ id: 8, kind: 'pause' }, { id: 9, kind: 'seek', position_s: 900 }, { id: 10, kind: 'volume', level: 0.3 }, { id: 11, kind: 'mute', muted: true }];
    t.answers.poll = () => ready({ play: t.now, commands: cs });
    await t.step(1200);
    const once = t.video.calls.slice();
    const was = { time: t.video.currentTime, volume: t.video.volume, muted: t.video.muted };
    t.video.time = 950;
    await t.step(3000);
    return { once, again: t.video.calls, was, time: t.video.currentTime, ack: t.last('poll').body.ack, state: t.last('poll').body.report.state };
  },
  async pausedStaysPaused() {
    const t = await playing();
    t.key(OK);
    t.video.fire('pause');
    t.now = film({ state: 'paused' });
    await t.step(2500);
    t.video.calls.length = 0;
    t.now = film({ play_id: 'p2', start_s: 120, url: '/api/cast/u/index.m3u8', state: 'loading', paused: true });
    await t.step(2500);
    t.video.fire('loadedmetadata');
    t.video.fire('canplay');
    await t.step(1500);
    const kept = { src: t.video.src, calls: t.video.calls.slice(), state: t.last('poll').body.report.state };
    t.now = film({ play_id: 'p2', start_s: 120, url: '/api/cast/u/index.m3u8', state: 'paused', paused: true });
    await t.step(1500);
    t.now = film({ play_id: 'p3', state: 'loading', paused: false });
    await t.step(2500);
    return { kept, anew: t.video.calls };
  },
  async needsKey() {
    const t = tv({ kept: 'old' });
    t.video.refuse = true;
    t.answers.poll = () => ready({ play: film() });
    t.run();
    await t.step(2500);
    const said = t.says();
    const state = t.last('poll').body.report.state;
    t.video.refuse = false;
    t.key(OK);
    t.video.fire('playing');
    await t.step(1500);
    return { said, state, now: t.last('poll').body.report.state };
  },
  // Each press acts as ever, and the first also asks, quietly, for full screen; polls never ask.
  async fullByKey() {
    const t = tv({ kept: 'old', full: true });
    t.answers.poll = () => ready({ poll_ms: 1000, commands: t.commands || [] });
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.run();
    await t.step(100);
    const before = t.fullAsks.length;
    t.commands = [{ id: 3, kind: 'volume', level: 0.5 }];
    await t.step(5000);
    const polled = t.fullAsks.length;
    t.key(OK);
    const first = { asks: t.fullAsks.slice() };
    await t.step(100);
    first.said = t.says();
    t.key(RIGHT);
    await t.step(100);
    return { before, polled, first, asks: t.fullAsks.length };
  },
  // A remote that points sends a click at OK, and no key: a click on a button or on the page asks.
  async fullByClick(where) {
    const t = tv({ kept: 'old', full: true });
    t.answers.poll = () => ready({ poll_ms: 2000 });
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.run();
    await t.step(100);
    const said = t.says();
    if (where === 'button') t.click('b0'); else t.clickPage();
    const asks = t.fullAsks.slice();
    await t.step(100);
    t.clickPage();
    return { said, asks, then: t.says(), after: t.fullAsks.length };
  },
  // A film starts by itself, with nothing on the page that asks for a press.
  async fullUnasked() {
    const t = tv({ kept: 'old', full: true });
    t.answers.poll = () => ready({ play: film() });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(6000);
    return { calls: t.video.calls, paused: t.video.paused, asks: t.fullAsks.length, said: t.says() };
  },
  // A refused request is not made again for a minute.
  async fullRefused() {
    const t = tv({ kept: 'old', full: 'refuse' });
    t.answers.poll = () => ready({ poll_ms: 2000 });
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.run();
    await t.step(100);
    t.key(OK);
    await t.step(100);
    const refused = { asks: t.fullAsks.length, said: t.says() };
    await t.step(30000);
    t.key(RIGHT);
    const soon = t.fullAsks.length;
    await t.step(40000);
    t.key(RIGHT);
    return { refused, soon, asks: t.fullAsks.length };
  },
  async fullWebkit(kind) {
    const t = tv({ kept: 'old', full: kind });
    t.answers.poll = () => ready({ poll_ms: 2000 });
    t.run();
    await t.step(100);
    t.key(RIGHT);
    await t.step(100);
    t.key(LEFT);
    const inFull = t.fullAsks.length;
    t.leaveFull();
    t.key(RIGHT);
    return { inFull, asks: t.fullAsks.slice() };
  },
  // An arrow is the first press of a film that has hidden its controls.
  async fullFirstArrow() {
    const t = tv({ kept: 'old', full: true });
    t.answers.poll = () => ready({ play: film() });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(5000);
    const before = t.ov();
    t.key(RIGHT);
    return { before, ov: t.ov(), asks: t.fullAsks.length };
  },
  // The pages whose one button is harmless: the first OK asks for full screen and acts too.
  async fullThenAct(page) {
    const t = tv({ kept: page === 'conn' ? null : 'old', full: true });
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    if (page === 'conn') t.answers.poll = ready({ poll_ms: 2000 });
    else { t.now = film(); t.answers.poll = () => ready({ play: t.now, boot: t.now ? 'a' : 'b', poll_ms: 1000 }); }
    t.run();
    await t.step(page === 'conn' ? 2500 : 50);
    if (page !== 'conn') {
      t.video.fire('loadedmetadata'); t.video.fire('playing');
      await t.step(600);
      t.now = null;
      await t.step(1500);
    }
    const said = t.says();
    t.key(OK);
    return { said, asks: t.fullAsks.length, then: t.says() };
  },
  async fullAndBack() {
    const t = tv({ kept: 'old', full: true });
    t.answers.poll = () => ready({ poll_ms: 2000 });
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.run();
    await t.step(100);
    t.key(OK);
    await t.step(100);
    const code = t.says();
    t.leaveFull();
    t.key(BACK);
    return { code, back: t.says(), asks: t.fullAsks.length };
  },
  // A browser that keeps Escape for leaving full screen tells the page nothing else.
  async fullLeftAlone(backFirst) {
    const t = tv({ kept: 'old', full: true });
    t.answers.poll = () => ready({ poll_ms: 2000 });
    t.run();
    await t.step(100);
    t.key(OK);
    await t.step(100);
    if (backFirst) t.key(BACK);
    t.leaveFull();
    await t.step(500);
    return { made: t.made.slice() };
  },
  // A field that has the focus keeps Escape for itself, and so does leaving full screen from it.
  async fullLeftTyping() {
    const t = tv({ kept: 'old', full: true });
    t.answers.poll = () => ready({ poll_ms: 2000 });
    t.run();
    await t.step(100);
    t.win.document.activeElement = { tagName: 'INPUT' };
    t.leaveFull();
    await t.step(500);
    return { made: t.made.slice() };
  },
  // A TV put away, with its page hidden, takes it out of full screen: no Back is meant.
  async fullLeftHidden() {
    const t = tv({ kept: 'old', full: true });
    t.answers.poll = () => ready({ poll_ms: 2000 });
    t.run();
    await t.step(100);
    t.hide(true);
    t.leaveFull();
    await t.step(500);
    return { made: t.made.slice() };
  },
  async fullFirstOk(blocked) {
    const t = tv({ kept: 'old', full: true });
    t.answers.poll = () => ready({ play: film() });
    t.video.refuse = Boolean(blocked);
    t.run();
    await t.step(50);
    if (!blocked) { t.video.fire('loadedmetadata'); t.video.fire('playing'); }
    await t.step(600);
    t.video.refuse = false;
    const said = t.says();
    t.video.calls.length = 0;
    t.order.length = 0;
    t.key(OK);
    return { said, order: t.order.slice(), calls: t.video.calls, asks: t.fullAsks.length, then: t.says() };
  },
  async keys() {
    const t = await playing();
    await t.step(5000);
    const hidden = t.text.call(null, 'el') !== null && t.html().includes('id="ov"');
    t.video.calls.length = 0;
    t.key(OK);
    const wakes = t.video.calls.slice();
    t.key(OK);
    const pauses = t.video.calls.slice();
    const at = t.video.currentTime;
    t.key(LEFT);
    t.key(OK);
    const back = Math.round(at - t.video.currentTime);
    t.answers.ask = { ok: true };
    const stoppedAt = t.video.currentTime;
    t.key(RIGHT); t.key(RIGHT); t.key(RIGHT); t.key(OK);
    await t.step(2000);
    return { hidden, wakes, pauses, back, stoppedAt, ask: t.last('ask').body, active: t.paths('poll').some((c) => c.body.active) };
  },
  // A Stop to a mediaman rolled back to before a Stop said where it stopped, which refuses what
  // it does not know: it is asked again without that, and the film stops.
  // The controls up as the film falters, long enough for the wait's pill, then plays on: the
  // opacity of the controls' title, which stands where the pill comes, at each.
  async waitOverTitle() {
    const t = await playing();
    await t.step(5000);
    t.key(UP);
    await t.step(300);
    const shown = (t.style('tp') || {}).opacity || '';
    t.video.stuck = true;
    await t.step(4000);
    const waiting = { pill: t.node('nw').className, words: t.text('nw') };
    t.video.stuck = false;
    // The film moves on: the controls are drawn again as the pill fades.
    await t.step(500);
    const fading = { pill: t.node('nw').className, title: (t.style('tp') || {}).opacity || '' };
    await t.step(1000);
    return { shown, waiting, fading, after: (t.style('tp') || {}).opacity || '' };
  },
  async stopRolledBack() {
    const t = await playing();
    await t.step(5000);
    t.answers.ask = (call) => (call.body.report ? [422, { ok: false, error: 'invalid' }] : { ok: true });
    t.key(OK);
    t.key(RIGHT); t.key(RIGHT); t.key(RIGHT); t.key(OK);
    await t.step(2000);
    return { asks: t.paths('ask').map((c) => Object.keys(c.body).sort()), says: t.says() };
  },
  async upnext() {
    const t = await playing();
    t.video.time = 2879;
    t.video.ended = true;
    t.video.fire('ended');
    await t.step(1200);
    const reported = t.last('poll').body.report;
    let left = 10;
    t.answers.poll = () => ready({ play: film({ state: 'upnext', url: null, upnext_in_s: (left = Math.max(0, left - 1)), next: { season: 1, episode: 5, title: 'Windfall' } }) });
    await t.step(2200);
    const said = t.says() + '|' + t.text('inn');
    t.answers.ask = [409, { ok: false, error: 'no_next' }];
    await t.step(11000);
    return { reported: [reported.state, reported.position_s], said, asks: t.paths('ask').map((c) => c.body) };
  },
  // The countdown to the next episode, answered by `how`: nothing, OK, Back, or OK on Play now.
  async upnextKeys(how) {
    const t = await playing();
    let left = 10;
    t.answers.poll = () => ready({ play: film({ state: 'upnext', url: null, upnext_in_s: (left = Math.max(0, left - 1)), next: { season: 1, episode: 5, title: 'Windfall' } }) });
    const written = [];
    await t.step(1100);
    const line = t.node('in');
    let html = line.innerHTML;
    Object.defineProperty(line, 'innerHTML', { get: () => html, set(v) { html = v; written.push(v); } });
    await t.step(2000);
    const out = { focused: t.held(), line: t.says(), drain: (t.style('ndr') || {}).animationDuration, count: t.text('inn') };
    t.answers.ask = { ok: true };
    if (how === 'ok') t.key(OK);
    if (how === 'back') t.key(BACK);
    if (how === 'right') { t.key(RIGHT); t.key(OK); }
    await t.step(how === 'wait' ? 11000 : 100);
    return Object.assign(out, { written: written.length, asks: t.paths('ask').map((c) => c.body.what) });
  },
  // Pause on the countdown: what is said then, long after, and what Play or OK asks.
  async pausedCount(how) {
    const t = await playing();
    t.now = film({ state: 'upnext', url: null, upnext_in_s: 9, next: NEXT });
    await t.step(1100);
    t.answers.ask = { ok: true };
    t.key(how === 'playPause' ? 179 : 19);
    // mediaman may still tell of a countdown for a poll or two.
    await t.step(15000);
    const held = { says: t.says(), focused: t.held() };
    t.key(how === 'ok' ? OK : how === 'playPause' ? 179 : 415);
    await t.step(100);
    return { held, asks: t.paths('ask').map((c) => c.body.what) };
  },
  async stopOn(state) {
    const t = await playing();
    t.now = film({ state, url: null, upnext_in_s: state === 'upnext' ? 9 : null, next: NEXT });
    await t.step(1100);
    t.answers.ask = { ok: true };
    t.key(413);
    await t.step(100);
    return t.paths('ask').map((c) => c.body.what);
  },
  // Pause before the film's stream is ready, then Play or not.
  async pausedLoading(then) {
    const t = tv({ kept: 'old' });
    t.answers.poll = () => ready({ play: t.now });
    t.now = film({ state: 'loading' });
    t.run();
    await t.step(50);
    t.key(19);
    if (then === 'play') t.key(415);
    await t.step(100);
    t.video.fire('loadedmetadata');
    await t.step(1000);
    return { paused: t.video.paused, says: t.says(), report: t.last('poll').body.report.state };
  },
  // Pause after Play now, before the next episode's play has come.
  async pausedBeforeItComes() {
    const t = await playing();
    t.now = film({ state: 'upnext', url: null, upnext_in_s: 9, next: NEXT });
    await t.step(1100);
    t.answers.ask = { ok: true };
    t.key(415);
    t.key(19);
    t.now = film({ play_id: 'p2', rating_key: '502', state: 'loading', start_s: 0 });
    await t.step(1100);
    t.video.fire('loadedmetadata');
    await t.step(6000);
    return { paused: t.video.paused, says: t.says() };
  },
  // An episode missing before the next: at the end, with and without one later.
  async gap(state) {
    const t = await playing();
    t.now = film({ state, url: null, missing: 'Episode 4 isn’t here.', next: state === 'upnext' ? NEXT : null });
    await t.step(30000);
    return { says: t.says(), focused: t.held(), asks: t.paths('ask').length };
  },
  async gapCredits() {
    const t = await skipping({ start_s: 2690, next: NEXT, missing: 'Episode 4 isn’t here.' }, 40000);
    return { says: t.says(), jumped: t.video.sets.filter((s) => s > 2700), asks: t.paths('ask').length, paused: t.video.paused };
  },
  async noCountdown() {
    const t = await playing();
    t.now = film({ state: 'upnext', url: null, next: { season: null, episode: null, title: null } });
    await t.step(30000);
    const said = t.says();
    t.answers.ask = { ok: true };
    t.key(OK); t.key(OK);
    await t.step(500);
    return { said, asks: t.paths('ask').map((c) => c.body) };
  },
  async still() {
    const t = await playing();
    t.now = film({ state: 'still', url: null, still_in_s: 540 });
    await t.step(1500);
    const said = t.says();
    t.answers.ask = { ok: true };
    t.key(OK);
    await t.step(100);
    return { said, ask: t.last('ask').body.what };
  },
  async goneTwice() {
    const t = await playing();
    let n = 1;
    t.answers.ask = { ok: true };
    t.answers.poll = () => ready({ play: film({ play_id: 'p' + n, state: 'failed', error: 'gone', url: null }) });
    for (let i = 0; i < 4; i += 1) { await t.step(2500); n += 1; }
    await t.step(2500);
    const byItself = t.paths('ask').length;
    const said = t.says();
    t.key(OK);
    await t.step(100);
    return { byItself, said, ask: t.last('ask').body };
  },
  async goneWhilePaused() {
    const t = await playing();
    t.answers.ask = { ok: true };
    t.key(OK);
    t.video.fire('pause');
    t.now = film({ state: 'failed', error: 'gone', url: null });
    await t.step(2500);
    const byItself = t.last('ask').body;
    t.now = film({ play_id: 'p2', url: '/api/cast/u/index.m3u8', state: 'loading', paused: true });
    t.video.calls.length = 0;
    await t.step(2500);
    t.video.fire('loadedmetadata');
    t.video.fire('canplay');
    await t.step(1500);
    const held = t.video.calls.slice();
    t.key(OK);
    await t.step(100);
    return { byItself, held, pressed: t.video.calls };
  },
  // Its picture fails to decode, and no converted copy is to be had.
  async tries() {
    const t = await playing();
    t.video.error = { code: 3 };
    t.video.fire('error');
    const shown = t.says();
    await t.step(1500);
    t.video.fire('loadedmetadata');
    const at = Math.round(t.video.currentTime);
    const early = t.last('poll').body.report.state;
    t.video.fire('error');
    await t.step(1500);
    t.video.fire('error');
    await t.step(1500);
    const late = t.last('poll').body.report.state;
    t.now = film({ state: 'failed', error: 'tv', url: null });
    await t.step(2500);
    const said = t.says();
    t.answers.ask = [429, { ok: false, error: 'too_many_streams' }];
    t.key(OK);
    await t.step(600);
    return { shown, at, early, late, said, ask: t.last('ask').body.what, then: t.says() };
  },
  async stopsShort() {
    const t = await playing();
    t.video.time = 2879;
    t.video.stuck = true;
    await t.step(8000);
    return t.last('poll').body.report.state;
  },
  async stalls() {
    const t = await playing();
    t.video.stuck = true;
    await t.step(4000);
    const state = t.last('poll').body.report.state;
    const said = t.says();
    t.video.stuck = false;
    await t.step(2500);
    return { state, said, after: t.last('poll').body.report.state };
  },
  // An original that waits on the network until its stream fails, as Plex stops answering: the
  // browser pauses it and says its format failed (4), and each stream loaded again fails too.
  // `how` is what the server answers as it is asked to start it again; 'plain' a converted film;
  // 'down', Plex out of reach for a while, the play left as it was.
  // A film the TV plays itself that Plex stopped sending, started again by itself: the new
  // stream's first segment fails too, which such a player says as it says a format it cannot play.
  async nativeCut() {
    const t = tv({ kept: 'old', can: HEVC_TV });
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = { ok: true };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    t.video.stuck = true;
    await t.step(4000);
    const fail = () => { t.video.error = { code: 4 }; t.video.paused = true; t.video.fire('pause'); t.video.fire('error'); };
    for (let i = 0; i < 3; i += 1) {
      t.video.error = null;
      t.video.fire('loadedmetadata');
      fail();
      await t.step(1500);
    }
    t.now = film({ play_id: 'p2', copied: 'hevc-mp4', start_s: 100 });
    await t.step(1500);
    t.video.error = null;
    t.video.fire('loadedmetadata');
    fail();
    await t.step(1500);
    const reports = t.paths('poll').map((c) => c.body.report).filter(Boolean);
    return { errors: reports.map((r) => r.error).filter(Boolean), kept: t.store['mm-tv-failed'] || null, says: t.says() };
  },
  // As nativeCut, but its restart plays a moment before Plex fails it again: what it says then.
  async nativeCutBlip() {
    const t = tv({ kept: 'old', can: HEVC_TV });
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = { ok: true };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    t.video.stuck = true;
    await t.step(4000);
    const fail = () => { t.video.error = { code: 4 }; t.video.paused = true; t.video.fire('pause'); t.video.fire('error'); };
    for (let i = 0; i < 3; i += 1) {
      t.video.error = null;
      t.video.fire('loadedmetadata');
      fail();
      await t.step(1500);
    }
    t.now = film({ play_id: 'p2', copied: 'hevc-mp4', start_s: 100 });
    await t.step(1500);
    t.video.error = null;
    t.video.stuck = false;
    t.video.paused = false;
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(1000);
    t.video.stuck = true;
    await t.step(4000);
    return { says: t.says(), pill: t.text('nw'), top: (t.style('tp') || {}).opacity };
  },
  // A film the TV plays itself whose stream Plex stops sending: each load of it fails a moment
  // after it is described, through the TV's restarts by itself. The pill, every 40 ms.
  async cutSteady() {
    const t = tv({ kept: 'old', can: HEVC_TV });
    let plays = 1;
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = () => { t.now = film({ play_id: 'p' + (plays += 1), copied: 'hevc-mp4', start_s: 100 }); return { ok: true }; };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    t.video.stuck = true;
    await t.step(4000);
    const fail = () => { t.video.error = { code: 4 }; t.video.paused = true; t.video.fire('pause'); t.video.fire('error'); };
    fail();
    const seen = [], pages = new Set();
    let at = 0;
    // Twelve seconds: before the TV gives up on it.
    for (let i = 0; i < 300; i += 1) {
      // Each load plays what it holds for a moment, then stops at the segment Plex fails.
      if (at % 2000 === 0) { t.video.error = null; t.video.stuck = t.video.paused = false; t.video.fire('loadedmetadata'); t.video.fire('playing'); }
      if (at % 2000 === 480) t.video.stuck = true;
      if (at % 2000 === 1000) fail();
      await t.step(40);
      at += 40;
      seen.push(t.node('nw').className);
      if (seen.length > 1 && seen[0] === 'nw on') pages.add(t.win.MMTV.mode());
    }
    const first = seen.indexOf('nw on');
    const offs = seen.slice(first).filter((c, i, all) => i > 0 && c !== 'nw on' && all[i - 1] === 'nw on').length;
    return { first, offs, asks: t.paths('ask').length, says: t.says(), pages: [...pages] };
  },
  // As cutSteady, but the third restart plays on: the picture and the pill as it does, every 40 ms.
  async cutRecovers() {
    const t = tv({ kept: 'old', can: HEVC_TV });
    let plays = 1;
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = () => { t.now = film({ play_id: 'p' + (plays += 1), copied: 'hevc-mp4', start_s: 100 }); return { ok: true }; };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    t.video.stuck = true;
    await t.step(4000);
    const fail = () => { t.video.error = { code: 4 }; t.video.paused = true; t.video.fire('pause'); t.video.fire('error'); };
    fail();
    const load = () => { t.video.error = null; t.video.stuck = t.video.paused = false; t.video.fire('loadedmetadata'); t.video.fire('playing'); };
    for (let i = 0; i < 2; i += 1) {
      load();
      await t.step(480);
      t.video.stuck = true;
      await t.step(520);
      fail();
      await t.step(1000);
    }
    load();
    const seen = [];
    for (let i = 0; i < 200; i += 1) {
      await t.step(40);
      seen.push({ at: i * 40, pill: t.node('nw').className, frame: t.node('fr').className });
    }
    // Its plays of a moment before count towards the five seconds that free the film of the pill.
    const flowing = seen.filter((s) => s.at >= 1500 && s.at < 3500);
    return {
      frozen: flowing.filter((s) => s.frame === 'on').length,
      pill: [...new Set(flowing.map((s) => s.pill))],
      after: seen[seen.length - 1],
    };
  },
  // A film Plex stopped sending whose stream comes to nothing past the long wait's minute, so its
  // Stop shows; then it plays on, and OK is pressed within the pill's last seconds.
  async cutLongRecovers(after) {
    const t = tv({ kept: 'old', can: HEVC_TV });
    let plays = 1;
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = () => { t.now = film({ play_id: 'p' + (plays += 1), copied: 'hevc-mp4', start_s: 100 }); return { ok: true }; };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    t.video.stuck = true;
    await t.step(4000);
    const fail = () => { t.video.error = { code: 4 }; t.video.paused = true; t.video.fire('pause'); t.video.fire('error'); };
    fail();
    const load = () => { t.video.error = null; t.video.stuck = t.video.paused = false; t.video.fire('loadedmetadata'); t.video.fire('playing'); };
    // The stream loaded anew comes to nothing past the minute that darkens the wait.
    await t.step(63000);
    const long = t.html().includes('>Stop</button>');
    load();
    // Past the two seconds that hold the long wait's page through a start again that fails.
    await t.step(Number(after) || 3000);
    t.key(OK);
    await t.step(1000);
    return {
      long, asks: t.paths('ask').map((c) => c.body.what), src: t.video.attrs.src || null,
      paused: t.video.paused, stop: t.html().includes('>Stop</button>'), screen: t.win.MMTV.mode(), pill: t.node('nw').className,
    };
  },
  // mediaman itself goes: the film's next segment fails, and then its polls, for 20 s; then it
  // comes back and the film plays on. What the pill says throughout, every 200 ms.
  async outage() {
    const t = tv({ kept: 'old', can: HEVC_TV });
    t.answers.poll = () => ready({ play: t.now });
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(5000);
    t.video.stuck = true;
    await t.step(2000);
    t.video.error = { code: 2 };
    t.video.fire('error');
    t.answers.poll = [502, null];
    const said = new Set();
    const look = () => { if (t.node('nw').className === 'nw on') said.add(t.node('nw').innerHTML.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()); };
    for (let i = 0; i < 100; i += 1) { await t.step(200); look(); }
    const during = [...said];
    said.clear();
    t.answers.poll = () => ready({ play: t.now });
    await t.step(3000);
    t.video.error = null;
    t.video.stuck = t.video.paused = false;
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    for (let i = 0; i < 30; i += 1) { await t.step(200); look(); }
    return { during, after: [...said] };
  },
  // A stream that fails while the TV still holds half a minute of it: where the picture goes on to.
  async breakAhead() {
    const t = tv({ kept: 'old', can: HEVC_TV });
    t.answers.poll = () => ready({ play: t.now });
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(5000);
    t.answers.poll = [502, null];
    const from = t.video.currentTime, end = from + 10;
    t.video.buffered = { length: 1, start: () => 0, end: () => end };
    t.video.error = { code: 2 };
    t.video.fire('error');
    // It plays what it holds, as a browser does, and stops where that ends.
    for (let i = 0; i < 70; i += 1) {
      await t.step(200);
      if (t.video.time >= end) { t.video.time = end; t.video.stuck = true; }
    }
    const stopped = t.video.currentTime;
    // mediaman back, the stream is loaded anew from where the picture stopped.
    t.video.stuck = false;
    t.answers.poll = () => ready({ play: t.now });
    await t.step(4000);
    return {
      ran: Math.round(stopped - from),
      from: Math.round(t.video.sets[t.video.sets.length - 1] || 0), stopped: Math.round(stopped),
    };
  },
  // Plex fails every segment of the film, each start again too, for over three minutes; the
  // server keeps a play the TV says failed as failed. What shows at one minute, and at three.
  async plexDownLong() {
    const t = tv({ kept: 'old', can: HEVC_TV });
    let plays = 1;
    t.answers.poll = () => {
      const last = t.last('poll');
      const error = last && last.body.report && last.body.report.error;
      if (error) t.now = { ...t.now, state: 'failed', error, url: null };
      return ready({ play: t.now });
    };
    const asked = [];
    t.answers.ask = () => {
      asked.push(t.win.Date.now());
      t.now = film({ play_id: 'p' + (plays += 1), copied: 'hevc-mp4', start_s: 100 });
      return { ok: true };
    };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    t.video.stuck = true;
    await t.step(4000);
    const fail = () => { t.video.error = { code: 4 }; t.video.paused = true; t.video.fire('pause'); t.video.fire('error'); };
    const words = new Set();
    const said = {};
    // Each load of it fails at once, as Plex answers a segment with an error.
    for (let at = 0; at <= 186000; at += 500) {
      if (at % 1000 === 0) { t.video.error = null; t.video.fire('loadedmetadata'); }
      else fail();
      await t.step(500);
      if (at >= 4000 && t.node('nw').className === 'nw on') words.add(t.node('nw').innerHTML.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim());
      if (at === 60000) said.minute = t.says();
      if (at === 170000) said.late = t.says();
    }
    said.end = t.says();
    const gaps = asked.slice(1).map((at, i) => at - asked[i]);
    return { said, words: [...words], ended: t.html().includes('>Try again</button>'), gaps };
  },
  // A film Plex stopped sending, started again by the server as a play with no stream yet, and
  // stopped from the long wait's page: where mediaman is told it got to.
  async cutStop() {
    const t = tv({ kept: 'old', can: HEVC_TV });
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = { ok: true };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    t.video.stuck = true;
    await t.step(4000);
    const at = t.video.currentTime;
    t.video.error = { code: 4 };
    t.video.paused = true;
    t.video.fire('pause');
    t.video.fire('error');
    await t.step(1500);
    t.now = film({ play_id: 'p2', copied: 'hevc-mp4', start_s: at, url: null, state: 'starting' });
    await t.step(63000);
    const long = t.html().includes('>Stop</button>');
    // The page beneath, a title, reads itself again as the film ends: after mediaman has it stopped.
    const ended = [];
    t.win.MMTV.onPlayEnd(() => ended.push(t.paths('ask').filter((c) => c.body.what === 'stop').length));
    t.answers.ask = () => { t.now = null; return { ok: true }; };
    t.key(OK);
    await t.step(4000);
    const told = [...t.paths('poll'), ...t.paths('ask')].map((c) => c.body.report).filter((r) => r && r.play_id === 'p2' && r.state !== 'loading');
    return { long, at: Math.round(at), told: told.map((r) => [r.state, Math.round(r.position_s)]), ended };
  },
  async waitFails(how) {
    const t = tv({ kept: 'old', can: HEVC_TV });
    t.answers.poll = () => ready({ play: t.now });
    const copied = how === 'plain' ? null : 'hevc-mp4';
    t.now = film({ copied });
    t.answers.ask = how === 'unreachable' || how === 'down' ? [502, { ok: false, error: 'unreachable' }] : { ok: true };
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    t.video.stuck = true;
    await t.step(4000);
    const fail = () => { t.video.error = { code: 4 }; t.video.paused = true; t.video.fire('pause'); t.video.fire('error'); };
    fail();
    await t.step(1500);
    const reported = t.last('poll').body.report.state;
    for (let i = 0; i < 2; i += 1) {
      t.video.error = null;
      t.video.fire('loadedmetadata');
      fail();
      await t.step(1500);
    }
    const waiting = t.says();
    const asked = asks(t);
    const reports = () => t.paths('poll').map((c) => c.body.report && c.body.report.state).filter(Boolean);
    if (how === 'down') {
      await t.step(2500);
      const down = t.says();
      await t.step(45000);
      const again = asks(t).length;
      t.answers.ask = { ok: true };
      // A little past the 45 s without a picture that is the next break, from the last ask.
      await t.step(46000);
      const back = asks(t).length;
      t.now = film({ play_id: 'p2', copied, start_s: 100.6 });
      await t.step(2500);
      return { down, again, back, says: t.says(), reports: reports(), src: t.video.attrs.src || null };
    }
    if (how === 'unreachable') t.now = film({ copied, state: 'failed', error: 'unreachable', url: null });
    else {
      t.now = film({ play_id: 'p2', copied, start_s: t.last('poll').body.report.position_s });
    }
    await t.step(2500);
    return {
      reported, waiting, asked, kept: t.store['mm-tv-failed'] || null, says: t.says(),
      reports: t.paths('poll').map((c) => c.body.report && c.body.report.state).filter(Boolean),
      src: t.video.attrs.src || null, start: t.now.start_s,
    };
  },
  // A film hls.js plays, whose stream fails as it plays on from what it holds: Plex is gone. With
  // `how` 'again', the server starts it anew each time and each new stream fails too; with
  // 'decode', the failure is hls.js's of decoding the original's picture; 'converted', of decoding
  // a converted stream, which has no other to give way to.
  async hlsFails(how) {
    const t = tv({ kept: 'old', can: (type) => (/mpegurl/i.test(type) ? '' : 'probably') });
    const made = [];
    class Hls {
      constructor(config) { this.config = config; this.on_ = {}; made.push(this); }
      on(e, fn) { this.on_[e] = fn; }
      loadSource() {}
      attachMedia(v) { v.attrs.src = 'blob:hls'; later(() => this.on_.parsed && this.on_.parsed('parsed', {})); }
      destroy() {}
      recoverMediaError() {}
      swapAudioCodec() {}
      fail(type) { this.on_.error('error', { fatal: true, type }); }
    }
    const later = (fn) => t.win.setTimeout(fn, 10);
    Hls.Events = { ERROR: 'error', MANIFEST_PARSED: 'parsed' };
    Hls.ErrorTypes = { MEDIA_ERROR: 'media', NETWORK_ERROR: 'network' };
    t.win.Hls = Hls;
    t.win.MediaSource = { isTypeSupported: () => true };
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = how === 'down' ? [502, { ok: false, error: 'unreachable' }] : { ok: true };
    t.now = film({ copied: how === 'converted' ? null : 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(5000);
    const moving = t.last('poll').body.report.state;
    const type = how === 'decode' || how === 'converted' ? 'media' : 'network';
    // Its buffer runs out after the first failure. A converted stream is mended twice, then loaded
    // anew, on each of its three loads.
    const fails = async () => {
      for (let i = 0; i < (how === 'converted' ? 9 : 3); i += 1) { made[made.length - 1].fail(type); t.video.stuck = true; await t.step(1500); }
    };
    await fails();
    if (how === 'again') {
      for (const id of ['p2', 'p3']) {
        t.now = film({ play_id: id, copied: 'hevc-mp4' });
        await t.step(1500);
        await fails();
      }
      // Plex's, it is tried again for three minutes before it is given up on.
      await t.step(180000);
      // As the server keeps it: why the TV said it gave up, else that it could not play it.
      t.now = { ...t.now, state: 'failed', error: t.last('poll').body.report.error || 'tv', url: null };
      await t.step(1500);
    }
    if (how === 'down') await t.step(1000);
    if (how === 'converted') {
      t.now = { ...t.now, state: 'failed', error: 'tv', url: null };
      await t.step(1500);
    }
    return {
      moving, asks: asks(t), says: t.says(), kept: t.store['mm-tv-failed'] || null,
      reports: [...new Set(t.paths('poll').map((c) => c.body.report && c.body.report.state).filter(Boolean))],
    };
  },
  // A film that played until Plex stopped sending it. hls.js gives up on a segment only after
  // some 35 s of its own retries, and each start again by itself is a new play: what it says as
  // it waits, and where it stands three minutes on.
  // mediaman restarts as the film plays: its stream breaks, and the next poll is answered by the
  // new run, which goes on with it. What the pill says, every 200 ms for 10 s.
  // Plex out of reach entirely: a film that played, or one that never did (`how` 'never'), is
  // kept failed by the server as unreachable, each try again failing the same. What it says while
  // it tries by itself, and once it has stopped trying.
  async plexUnreachable(how) {
    const t = tv({ kept: 'old', can: HEVC_TV });
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = [502, { ok: false, error: 'unreachable' }];
    t.answers.play = [502, { ok: false, error: 'unreachable' }];
    t.now = film({ copied: 'hevc-mp4' });
    t.video.stuck = how === 'never';
    t.run();
    await t.step(50);
    if (how !== 'never') {
      t.video.fire('loadedmetadata');
      t.video.fire('playing');
      await t.step(5000);
    }
    t.now = film({ copied: 'hevc-mp4', state: 'failed', error: 'unreachable', url: null });
    await t.step(10000);
    const trying = t.says();
    await t.step(240000);
    return { trying, over: t.says() };
  },
  // Past the long wait's minute, a start again plays a second of what it holds and fails again:
  // whether the long wait's page, with its Stop, stays the whole time, every 40 ms.
  async longBlip() {
    const t = tv({ kept: 'old', can: HEVC_TV });
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = { ok: true };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    t.video.stuck = true;
    await t.step(4000);
    const fail = () => { t.video.error = { code: 4 }; t.video.paused = true; t.video.fire('pause'); t.video.fire('error'); };
    fail();
    await t.step(63000);
    const before = t.html().includes('>Stop</button>');
    let gone = 0;
    t.video.error = null;
    t.video.stuck = t.video.paused = false;
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    for (let i = 0; i < 100; i += 1) {
      if (i === 25) t.video.stuck = true;
      if (i === 40) fail();
      await t.step(40);
      if (!t.html().includes('>Stop</button>')) gone += 1;
    }
    return { before, gone };
  },
  async restartBlip() {
    const t = tv({ kept: 'old', can: HEVC_TV });
    let run = 'b1';
    t.answers.poll = () => ready({ play: t.now, boot: run });
    t.answers.ask = { ok: true };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(5000);
    t.video.stuck = true;
    await t.step(2000);
    run = 'b2';
    t.video.error = { code: 2 };
    t.video.fire('error');
    const said = new Set();
    for (let i = 0; i < 50; i += 1) {
      if (i === 10) { t.video.error = null; t.video.stuck = t.video.paused = false; t.video.fire('loadedmetadata'); t.video.fire('playing'); }
      await t.step(200);
      if (t.node('nw').className === 'nw on') said.add(t.node('nw').innerHTML.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim());
    }
    return { said: [...said] };
  },
  // Plex stops sending a film that played, and each stream of it, by hls.js, breaks only after half
  // a minute of its own retries: when the TV asks for it again over three minutes.
  async slowBreaks() {
    const t = tv({ kept: 'old', can: (type) => (/mpegurl/i.test(type) ? '' : 'probably') });
    const made = [];
    class Hls {
      constructor() { this.on_ = {}; made.push(this); }
      on(e, fn) { this.on_[e] = fn; }
      loadSource() {}
      attachMedia(v) { v.attrs.src = 'blob:hls'; t.win.setTimeout(() => this.on_.parsed && this.on_.parsed('parsed', {}), 10); }
      destroy() {}
      fail() { this.on_.error('error', { fatal: true, type: 'network' }); }
    }
    Hls.Events = { ERROR: 'error', MANIFEST_PARSED: 'parsed' };
    Hls.ErrorTypes = { MEDIA_ERROR: 'media', NETWORK_ERROR: 'network' };
    t.win.Hls = Hls;
    t.win.MediaSource = { isTypeSupported: () => true };
    let plays = 1;
    const asked = [];
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = () => {
      asked.push(t.win.Date.now());
      t.now = film({ play_id: 'p' + (plays += 1), copied: 'hevc-mp4' });
      return { ok: true };
    };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(5000);
    t.video.stuck = true;
    const from = t.win.Date.now();
    for (let at = 0; at < 170000; at += 30000) {
      made[made.length - 1].fail();
      await t.step(30000);
    }
    return { asked: asked.map((at) => Math.round((at - from) / 1000)) };
  },
  async hlsCut() {
    const t = tv({ kept: 'old', can: (type) => (/mpegurl/i.test(type) ? '' : 'probably') });
    const made = [];
    class Hls {
      constructor() { this.on_ = {}; made.push(this); }
      on(e, fn) { this.on_[e] = fn; }
      loadSource() {}
      attachMedia(v) { v.attrs.src = 'blob:hls'; t.win.setTimeout(() => this.on_.parsed && this.on_.parsed('parsed', {}), 10); }
      destroy() {}
      // A segment mediaman answers 502, as it does one Plex fails.
      fail() { this.on_.error('error', { fatal: true, type: 'network', response: { code: 502 } }); }
    }
    Hls.Events = { ERROR: 'error', MANIFEST_PARSED: 'parsed' };
    Hls.ErrorTypes = { MEDIA_ERROR: 'media', NETWORK_ERROR: 'network' };
    t.win.Hls = Hls;
    t.win.MediaSource = { isTypeSupported: () => true };
    let plays = 1;
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = () => {
      t.now = film({ play_id: 'p' + (plays += 1), copied: 'hevc-mp4' });
      return { ok: true };
    };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(5000);
    const failing = async (ms) => {
      made[made.length - 1].fail();
      t.video.stuck = true;
      await t.step(ms);
    };
    await failing(20000);
    const early = t.says();
    await t.step(15000);
    await failing(35000);
    // The third failure has it started again, as a new play that has not played yet.
    await failing(20000);
    const restarted = t.says();
    await t.step(15000);
    await failing(35000);
    await failing(35000);
    // Three minutes from the first failure.
    await failing(10000);
    const report = t.last('poll').body.report;
    t.now = { ...t.now, state: 'failed', error: report.error || 'tv', url: null };
    await t.step(1500);
    const late = t.says(), html = t.html();
    // Try again, pressed, into a stream Plex still does not send.
    t.key(OK);
    await t.step(1500);
    await failing(36000);
    await failing(36000);
    const retried = t.says();
    return { early, restarted, error: report.error || null, late, html, retried, blamed: t.last('poll').body.report.error || null };
  },
  // A film whose stream drops `blips` times, each a network error it recovers from by loading the
  // stream anew, and plays on for `gap` seconds between them; the server echoes back what the TV
  // said it had played. Returns what the TV asked of the server, what it says, and how often it
  // loaded the stream anew.
  async blips(blips, gap) {
    const t = tv({ kept: 'old' });
    t.answers.poll = () => {
      const last = t.last('poll');
      const played = last && last.body.report ? last.body.report.played_s : t.now.played_s;
      return ready({ play: { ...t.now, played_s: played } });
    };
    t.answers.ask = { ok: true };
    t.now = film();
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(5000);
    let reloads = 0;
    for (let i = 0; i < Number(blips); i += 1) {
      const src = t.video.attrs.src;
      t.video.error = { code: 2 };
      t.video.fire('error');
      t.video.error = null;
      await t.step(1500);
      if (t.video.attrs.src && t.video.attrs.src !== src) reloads += 1;
      if (t.video.gone) { t.video.gone = false; reloads += 1; }
      t.video.fire('loadedmetadata');
      t.video.fire('playing');
      await t.step(Number(gap) * 1000);
    }
    return { asks: asks(t).map((a) => a.what), says: t.says(), reloads };
  },
  // The player's controls up, the ring moved onto Stop, and then the server says there is a next
  // episode: the ring stays on Stop, and OK on it stops what plays.
  async lateNext() {
    const t = await playing({}, 3000);
    const label = () => { const m = t.html().match(new RegExp('id="' + t.held() + '">(.*?)</button>')); return m && m[1].replace(/<[^>]+>/g, ''); };
    t.key(RIGHT);
    for (let i = 0; i < 8; i += 1) t.key(RIGHT);
    await t.step(100);
    const before = label();
    t.now = { ...t.now, next: NEXT };
    await t.step(1500);
    const after = label();
    t.key(OK);
    await t.step(1500);
    return { before, after, asks: asks(t).map((a) => a.what) };
  },
  // Whether the page says the player's controls are up, for a toast to sit above them: as a key
  // brings them, once they have gone by themselves, with the tracks panel over them, and after.
  async controlsUp() {
    const t = await playing({}, 3000);
    const up = () => /(^| )tv-ctl( |$)/.test(t.win.document.documentElement.className);
    const going = () => /(^| )tv-ctl-out( |$)/.test(t.win.document.documentElement.className);
    t.key(RIGHT);
    await t.step(100);
    const woken = up();
    // As they go by themselves the page says so for as long as they take, and no longer.
    const went = [going()];
    for (let i = 0; i < 80 && up(); i += 1) await t.step(50);
    went.push(going());
    await t.step(250);
    went.push(going());
    await t.step(100);
    went.push(going());
    await t.step(1500);
    const gone = up();
    t.key(RIGHT);
    await t.step(100);
    const again = up();
    t.now = null;
    await t.step(1500);
    return { woken, went, gone, again, wokenAgain: going(), ended: up() };
  },
  // A picture that freezes with no error, and freezes again each time its stream is loaded anew
  // and comes, as where a browser cannot play it on from some point; Plex answers throughout.
  // `what`: 'original', or 'converted'.
  async freezes(what) {
    const t = tv({ kept: 'old', can: HEVC_TV });
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = { ok: true };
    t.now = film({ copied: what === 'original' ? 'hevc-mp4' : null });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(3000);
    t.video.stuck = true;
    const from = t.paths('poll').length;
    let erredAt = null;
    for (let s = 0; s < 400 && !erredAt && !asks(t).length; s += 1) {
      const src = t.video.attrs.src;
      await t.step(1000);
      // Each stream loaded anew comes, and stops where the last did.
      if (t.video.attrs.src && t.video.attrs.src !== src) t.video.fire('loadedmetadata');
      if (t.video.gone) { t.video.gone = false; t.video.fire('loadedmetadata'); }
      if (t.paths('poll').slice(from).some((c) => c.body.report && c.body.report.state === 'error')) erredAt = s;
    }
    if (erredAt !== null) {
      t.now = { ...t.now, state: 'failed', error: 'tv', url: null };
      await t.step(1500);
    }
    // What the TV goes on telling the server it decodes, for the next play.
    await t.step(2000);
    const told = toldLast(t).failed;
    return { asks: asks(t), erredAt, says: t.says(), kept: t.store['mm-tv-failed'] || null, told };
  },
  // An original whose picture fails to decode once it has shown frames, or as it froze.
  async decodeLate(when) {
    const t = tv({ kept: 'old', can: HEVC_TV });
    t.answers.poll = () => ready({ play: t.now });
    t.answers.ask = { ok: true };
    t.now = film({ copied: 'hevc-mp4' });
    t.run();
    await t.step(50);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    t.video.getVideoPlaybackQuality = () => ({ totalVideoFrames: 120 });
    await t.step(3000);
    if (when === 'frozen') { t.video.stuck = true; await t.step(3000); }
    t.video.error = { code: 3 };
    t.video.fire('error');
    await t.step(1500);
    await t.step(2000);
    return { asks: asks(t), kept: t.store['mm-tv-failed'] || null, told: toldLast(t).failed };
  },
  // A film that stops for `ms`, then plays on: what the wait shows at each moment of it.
  async waits(ms) {
    const t = await playing();
    const look = () => ({
      pill: t.node('nw').className, says: t.node('nw').innerHTML.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim(),
      dim: t.html().includes('id="wl"') ? t.node('wl').className || 'wl' : null, frame: t.node('fr').className, ov: t.ov() || null,
    });
    const seen = {};
    // A long wait is a network that is gone: mediaman is not heard from, and the stream given up
    // on along the way is loaded again only once it is.
    const gone = Number(ms) > 30000;
    if (gone) t.answers.poll = [502, null];
    t.video.stuck = true;
    await t.step(2500);
    seen.early = { ...look(), screen: t.says() };
    await t.step(1500);
    seen.pill = look();
    if (Number(ms) > 30000) { await t.step(26000); seen.mid = look(); }
    if (Number(ms) > 4000) { await t.step(Number(ms) - (seen.mid ? 30000 : 4000)); seen.long = look(); }
    // What the wait leaves behind as the film comes back, fading where it was.
    let left = '';
    const watch = async (step) => { for (let i = 0; i < step / 100; i += 1) { await t.step(100); left = left || t.left(); } };
    if (gone) {
      t.answers.poll = () => ready({ play: t.now });
      await watch(3000);
      t.video.fire('loadedmetadata');
      t.video.fire('playing');
      left = left || t.left();
    }
    t.video.stuck = false;
    await watch(600);
    seen.back = { ...look(), left };
    await t.step(3000);
    seen.after = look();
    return seen;
  },
  // The line under a long wait, as mediaman's address answers with an error of its own, or as
  // nothing at all is reached.
  async waitLine(how) {
    const t = await playing();
    t.answers.poll = how === 'proxy' ? [502, null] : [0, null];
    t.video.stuck = true;
    await t.step(15000);
    return t.node('nw').innerHTML.replace(/<[^>]+>/g, ' ').replace(/&rsquo;/g, '’').replace(/\s+/g, ' ').trim();
  },
  // A film stopped through a long wait, by `how`: OK on its Stop, a pointer's click, or Back. As
  // mediaman answers again it still holds the film, or (`restart`) restarted meanwhile.
  async waitStop(how, then) {
    const t = await playing({}, 0);
    t.answers.poll = () => ready({ play: t.now, resume: 'ticket', boot: 'b1' });
    await t.step(20000);
    t.answers.poll = [0, null];
    t.answers.ask = { ok: true };
    t.video.stuck = true;
    await t.step(30000);
    const early = { html: t.html(), back: (t.key(BACK), t.says()) };
    await t.step(36000);
    const long = { html: t.html(), held: t.held(), hidden: t.html().includes('aria-hidden') };
    if (how === 'click') t.click('b0'); else t.key(how === 'back' ? BACK : OK);
    await t.step(100);
    const stopped = { says: t.says(), src: t.video.getAttribute('src'), place: t.store['mm-tv-place'] || null };
    const polls = t.paths('poll').length;
    if (then === 'restart') t.answers.poll = ready({ boot: 'b2' });
    else t.answers.poll = () => (t.paths('ask').length ? ready({ boot: 'b1' }) : ready({ play: t.now, boot: 'b1' }));
    await t.step(5000);
    const reports = t.paths('poll').slice(polls).map((c) => c.body.report || null).filter(Boolean);
    return {
      early, long, stopped,
      reports, asks: t.paths('ask').map((c) => c.body), after: t.says(), src: t.video.getAttribute('src'),
    };
  },
  async lost() {
    const t = await playing();
    t.answers.poll = [502, null];
    await t.step(15000);
    const whilePlaying = t.says();
    t.video.stuck = true;
    await t.step(4000);
    const stuck = t.says();
    const u = tv({ kept: 'old' });
    u.answers.poll = ready();
    u.run();
    await u.step(1500);
    u.answers.poll = [503, { ok: false }];
    await u.step(15000);
    const idle = u.says();
    u.answers.poll = ready();
    await u.step(4000);
    return { whilePlaying, stuck, idle, kept: u.store, back: u.says() };
  },
  // mediaman restarts between two polls, none of them failing: the polls from the first answer
  // from its new run on, and whether each said what the TV decodes.
  async newRun() {
    const t = await playing();
    const answer = t.answers.poll;
    let boot = 'a';
    t.answers.poll = (call) => ({ ...answer(call), boot });
    await t.step(5000);
    boot = 'b';
    const from = t.sent.length;
    while (t.sent.length === from) await t.step(100);
    await t.step(700);
    return t.sent.slice(from).filter((c) => c.path === 'poll').map((c) => 'decodes' in c.body);
  },
  // mediaman is rolled back to a version whose poll refuses what this page newly sends.
  async rolledBack() {
    const t = await playing();
    const answer = t.answers.poll;
    t.answers.poll = (call) => ('held' in call.body ? [422, { detail: 'Invalid body' }] : answer(call));
    const from = t.sent.length;
    await t.step(15000);
    const polls = t.sent.slice(from).filter((c) => c.path === 'poll');
    const refused = polls.filter((c) => 'held' in c.body).length;
    return { refused, answered: polls.length - refused, playing: !t.video.paused, says: t.says() };
  },
  // One poll is refused for a reason of its own, and mediaman answers again after it.
  async refusedOnce() {
    const t = await playing();
    const answer = t.answers.poll;
    let refuse = true;
    t.answers.poll = (call) => (refuse ? ((refuse = false), [422, { detail: 'Invalid body' }]) : answer(call));
    const from = t.sent.length;
    await t.step(15000);
    const polls = t.sent.slice(from).filter((c) => c.path === 'poll');
    return { polls: polls.length, held: polls.slice(1).every((c) => 'held' in c.body) };
  },
  async unpairs() {
    const t = tv({ kept: 'old' });
    t.answers.poll = ready();
    t.answers.unpair = { ok: true };
    t.run();
    await t.step(1500);
    t.key(RIGHT); t.key(OK);
    const asks = t.says();
    const before = t.paths('unpair').length;
    t.key(RIGHT); t.key(OK);
    await t.step(3000);
    const polls = t.paths('poll').length;
    await t.step(10000);
    return { asks, before, sent: t.paths('unpair').map((c) => c.token), said: t.says(), store: t.store, quiet: t.paths('poll').length === polls };
  },
  async escapes() {
    const bad = '<img src=x onerror=a>"';
    const out = [];
    for (const state of ['loading', 'upnext', 'still', 'ended', 'failed']) {
      const t = tv({ kept: 'old' });
      const play = film({ title: bad, episode_title: bad, art_url: '/x");</div>' + bad, state, error: 'tv', url: null, next: { season: 1, episode: 5, title: bad } });
      t.answers.poll = ready({ owner: bad, name: bad, play });
      t.run();
      await t.step(50);
      out.push(t.html());
    }
    const t = tv({ kept: 'old' });
    t.answers.poll = ready({ owner: bad, name: bad });
    t.run();
    await t.step(50);
    out.push(t.html());
    t.key(RIGHT); t.key(OK);
    out.push(t.html());
    return out;
  },
  async cannotPlay() {
    const t = tv({ plays: false });
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.run();
    await t.step(1000);
    const said = t.says();
    const sent = t.sent.length;
    t.key(OK);
    await t.step(500);
    return { said, sent, then: t.says() };
  },
  async qr(text) {
    const t = tv({ kept: 'x' }).run();
    const rows = t.qr(text);
    return rows && rows.map((r) => r.join(''));
  },
  // node's own copy of acorn reads tv.js, and the hls.js the TV page loads, as ES5
  async es5(hls) {
    const acorn = require('internal/deps/acorn/acorn/dist/acorn');
    const out = {};
    for (const f of ['js/tv.js', hls]) {
      try { acorn.parse(fs.readFileSync(path.join(WEB, f), 'utf8'), { ecmaVersion: 5 }); out[f] = 'ES5'; } catch (e) { out[f] = e.message; }
    }
    try { acorn.parse('let x = 1', { ecmaVersion: 5 }); out.let = 'ES5'; } catch (e) { out.let = 'refused'; }
    return out;
  },
};

/* ── the TV app's Search (static/js/tv/search.js, keyboard.js) ── */

const aCard = (title, more) => ({ ref: 'r-' + title, rating_key: null, title, year: 2024, kind: 'movie', poster: '/img/' + title, progress: null, state: null, ...more });

// On Search, opened from its tab; what a phone typed comes on the poll from t.asked and t.typed.
async function onSearch(answers = {}) {
  const t = app();
  t.answers.poll = () => ready({ viewer: t.viewer || null, search_asked: Boolean(t.asked), search_text: t.asked ? t.typed || '' : null });
  t.answers.me = { ok: true, capabilities: { ai: false } };
  Object.assign(t.answers, answers);
  t.run();
  // The browser's focus is the app's document's, as in a page.
  Object.defineProperty(t.win.document, 'activeElement', { get: () => t.appDoc.activeElement, set(v) { t.appDoc.activeElement = v; }, configurable: true });
  await t.step(50);
  t.appDoc.getElementById('tva-search').click();
  await t.step(400);
  t.field = () => t.appDoc.querySelector('.tv-search input');
  t.searches = () => t.sent.filter((c) => c.path.indexOf('app/search') === 0).map((c) => c.path);
  // What shows: not what is fading out where it stood.
  t.text = (sel) => [...t.appDoc.querySelectorAll(sel)].filter((n) => !n.closest('.is-leaving')).map((n) => n.textContent);
  t.go = async (...keys) => { for (const k of keys) { t.key(k); await t.step(20); } };
  t.input = async (value) => { t.field().value = value; t.field().listeners.input.forEach((fn) => fn({})); await t.step(5); };
  t.focusedText = () => { const f = t.win.TV.focus.current(); return f && (f.tagName === 'INPUT' ? 'field' : (f.querySelector('.tv-sc-t') || f).textContent); };
  t.note = () => { const n = t.appDoc.querySelector('.tv-s-note'); return n.getAttribute('hidden') === null ? n.textContent : ''; };
  t.stale = () => [...t.appDoc.querySelectorAll('.tv-sr:not(.is-leaving)')].map((n) => n.classList.contains('is-stale'));
  return t;
}
const slow = (data, ms) => [200, data, null, ms];
const AI = {
  me: { ok: true, capabilities: { ai: true } },
  'app/search?q=space%20films&only=library': { library: [], elsewhere: [] },
  'app/search?q=space%20films': { library: [], elsewhere: [] },
};

const SEARCH = {
  // The tab opens Search on its field, which takes the browser's focus only on OK.
  async opens() {
    const t = await onSearch();
    const f = t.field();
    const shelf = t.appDoc.getElementById('tva-screens').children;
    const out = { tab: t.appDoc.getElementById('tva-search').getAttribute('hidden'), top: t.top(), shown: shelf[shelf.length - 1].className, onField: t.win.TV.focus.current() === f,
      inputmode: f.getAttribute('inputmode'), type: f.getAttribute('type'), heldBefore: t.appDoc.activeElement === f };
    t.key(OK);
    await t.step(20);
    out.heldAfter = t.appDoc.activeElement === f;
    await t.go(DOWN);
    out.letGo = t.appDoc.activeElement !== f;
    out.focused = t.win.TV.focus.current().textContent;
    return out;
  },
  // The keyboard types: the library is asked at each key, TMDB once typing rests on three characters.
  async keyboard() {
    const t = await onSearch({
      'app/search?q=a&only=library': { library: [aCard('Alpha')], elsewhere: [] },
      'app/search?q=ab&only=library': { library: [aCard('Abba')], elsewhere: [] },
      'app/search?q=abc&only=library': { library: [aCard('Abc')], elsewhere: [] },
      'app/search?q=abc': { library: [aCard('Abc')], elsewhere: [aCard('Abcde'), aCard('Abcdef')] },
    });
    await t.go(DOWN);
    t.key(OK); await t.step(100);
    await t.go(RIGHT);
    t.key(OK); await t.step(100);
    await t.go(RIGHT);
    t.key(OK); await t.step(100);
    const typed = { value: t.field().value, searches: t.searches() };
    await t.step(600);
    const out = { typed, searches: t.searches(), rows: t.text('.tv-sr-h'), cards: t.text('.tv-sc-t') };
    // Right off the end of the keys goes to the results, and left comes back to the key it left.
    await t.go(RIGHT, RIGHT, RIGHT, RIGHT);
    out.crossed = t.win.TV.focus.current().className;
    await t.go(LEFT);
    out.back = t.win.TV.focus.current().textContent;
    // Delete, then Clear.
    // Down to the last line (its first key, as the fake page has no layout), then Delete.
    await t.go(DOWN, DOWN, DOWN, DOWN, DOWN, DOWN, RIGHT);
    t.key(OK); await t.step(20);
    out.deleted = t.field().value;
    await t.go(RIGHT);
    t.key(OK); await t.step(20);
    out.cleared = { value: t.field().value, rows: t.text('.tv-sr-h') };
    out.errors = t.errors;
    return out;
  },
  // Words dictated into the field search as they come; Enter asks TMDB at once and lets the field go.
  async dictated() {
    const t = await onSearch({ 'app/search?q=dune&only=library': { library: [], elsewhere: [] }, 'app/search?q=dune': { library: [], elsewhere: [aCard('Dune')] } });
    t.key(OK);
    await t.step(20);
    await t.input('dune');
    const before = t.searches();
    t.press(OK, { target: t.field() });
    await t.step(20);
    return { before, after: t.searches(), held: t.appDoc.activeElement === t.field(), cards: t.text('.tv-sc-t') };
  },
  // "Type on your phone": the TV asks, a phone's words show as they come, and it stops as Search goes.
  async phone() {
    const t = await onSearch({ 'search-ask': { ok: true, search_asked: true }, 'app/search?q=ali&only=library': { library: [], elsewhere: [] } });
    const phone = t.appDoc.querySelector('.tv-s-btn');
    phone.click();
    await t.step(20);
    const asked = { body: t.last('search-ask').body, label: phone.textContent };
    t.asked = true;
    t.typed = 'ali';
    await t.step(1100);
    const typed = { value: t.field().value, searches: t.searches() };
    // It runs out on the server: the TV stops saying it asks.
    t.asked = false;
    await t.step(1100);
    const ranOut = phone.textContent;
    phone.click();
    await t.step(20);
    t.key(BACK);
    await t.step(400);
    return { asked, typed, ranOut, top: t.top(), stopped: t.last('search-ask').body };
  },
  // The AI row shows where this TV may ask, and its answer, made in a run, comes as a row.
  async ai() {
    const t = await onSearch({
      me: { ok: true, capabilities: { ai: true } },
      'app/search?q=space%20films&only=library': { library: [], elsewhere: [] },
      'app/search?q=space%20films': { library: [], elsewhere: [] },
      'app/ask': [202, { ok: true, status: 'running', run_id: 5 }],
      'app/ask/5': { ok: true, status: 'done', owned: [aCard('Moon')], others: [aCard('<b>Solaris</b>')] },
    });
    const hidden = t.appDoc.querySelector('.tv-ask').getAttribute('hidden') !== null;
    await t.input('space films');
    const ask = t.appDoc.querySelector('.tv-ask');
    const shown = { hidden: ask.getAttribute('hidden') !== null, words: ask.textContent };
    // Nothing was found for the words, which the AI's answer, once come, takes the place of.
    await t.step(700);
    const nothing = t.note();
    t.win.TV.focus.to(ask);
    t.key(OK);
    await t.step(20);
    const busy = { focused: ask.classList.contains('is-f'), busy: ask.classList.contains('is-busy'), words: ask.textContent };
    await t.step(2000);
    return { hidden, shown, nothing, busy, note: t.note(), asked: t.last('app/ask').body, rows: t.text('.tv-sr-h'), cards: t.text('.tv-sc-t'), errors: t.errors };
  },
  // The words cut below Ask's length hide it, and the focus on it goes to what is left.
  async askHides() {
    const t = await onSearch({ ...AI, 'app/search?q=sp&only=library': { library: [], elsewhere: [] } });
    await t.input('space films');
    t.win.TV.focus.to(t.appDoc.querySelector('.tv-ask'));
    await t.input('sp');
    await t.step(50);
    return { hidden: t.appDoc.querySelector('.tv-ask').getAttribute('hidden') !== null, focused: t.focusedText() };
  },
  // "Type on your phone" keeps what the TV typed till a phone types, and says so on the right.
  async phoneKeeps() {
    const t = await onSearch({ 'app/search?q=dun&only=library': { library: [], elsewhere: [] } });
    // As the server does: the phones start from the words the TV sent with its ask.
    t.answers['search-ask'] = (call) => { t.typed = call.body.text || ''; return { ok: true, search_asked: call.body.on }; };
    await t.input('dun');
    // What stands above the results, shown or not: none of it may come or go.
    const above = () => t.appDoc.querySelector('.tv-s-results').children.map((n) => n.className + (n.getAttribute('hidden') === null ? '' : ' hidden'));
    await t.step(1100);
    const before = above();
    t.appDoc.querySelector('.tv-s-btn').click();
    await t.step(20);
    t.asked = true;
    await t.step(1100);
    const kept = t.field().value;
    return { sent: t.last('search-ask').body, kept, still: JSON.stringify(above()) === JSON.stringify(before), hint: t.appDoc.querySelector('.tv-s-hint').textContent };
  },
  // New cards for the row the focus is in keep it on its card, where the card is still there.
  async keepsFocus() {
    const t = await onSearch({
      'app/search?q=abc&only=library': { library: [aCard('Abc'), aCard('Abd'), aCard('Abe')], elsewhere: [] },
      'app/search?q=abc': { library: [aCard('Abz'), aCard('Abc'), aCard('Abd')], elsewhere: [aCard('Far')] },
    });
    await t.input('abc');
    const cards = t.appDoc.querySelectorAll('.tv-sc');
    t.win.TV.focus.to(cards[1]);
    await t.step(700);
    return { focused: t.focusedText(), rows: t.text('.tv-sr-h') };
  },
  // Words changed: what was found for the old ones is dimmed and opens nothing, the outside row goes
  // under three characters, and a slow answer says "Searching…".
  async stale() {
    const t = await onSearch({
      'app/search?q=abc&only=library': { library: [aCard('Abc')], elsewhere: [] },
      'app/search?q=abc': { library: [aCard('Abc')], elsewhere: [aCard('Abcde')] },
      'app/search?q=abcd&only=library': slow({ library: [aCard('Abcd')], elsewhere: [] }, 2000),
      'app/search?q=abcd': slow({ library: [aCard('Abcd')], elsewhere: [] }, 2000),
      'app/search?q=ab&only=library': slow({ library: [aCard('Ab')], elsewhere: [] }, 2000),
    });
    await t.input('abc');
    await t.step(700);
    const before = { rows: t.text('.tv-sr-h'), stale: t.stale() };
    await t.input('abcd');
    await t.step(400);
    const slowly = { note: t.note(), stale: t.stale() };
    t.win.TV.focus.to(t.appDoc.querySelector('.tv-sc'));
    t.key(OK);
    await t.step(50);
    const opened = t.top();
    await t.input('ab');
    const short = t.text('.tv-sr-h');
    await t.step(2500);
    return { before, slowly, opened, short, after: { rows: t.text('.tv-sr-h'), stale: t.stale(), note: t.note(), cards: t.text('.tv-sc-t') } };
  },
  // The library's answer, come after the whole one, does not take back "Nothing found".
  async lateNear() {
    const t = await onSearch({
      'app/search?q=zzz&only=library': slow({ library: [], elsewhere: [] }, 1000),
      'app/search?q=zzz': { library: [], elsewhere: [] },
    });
    await t.input('zzz');
    await t.step(700);
    const first = t.note();
    await t.step(500);
    return { first, after: t.note() };
  },
  // Back from the results comes to the field with the words; Search opened again is on the last search.
  async backKeeps() {
    const t = await onSearch({
      'app/search?q=abc&only=library': { library: [aCard('Abc')], elsewhere: [] },
      'app/search?q=abc': { library: [aCard('Abc')], elsewhere: [aCard('Abcde')] },
    });
    t.viewer = { id: 4, name: 'Amy' };
    await t.step(1100);
    await t.input('abc');
    await t.step(700);
    t.win.TV.focus.to(t.appDoc.querySelector('.tv-sc'));
    t.key(BACK);
    await t.step(150);
    const first = { top: t.top(), focused: t.focusedText(), value: t.field().value };
    t.key(BACK);
    await t.step(400);
    const left = t.top();
    t.appDoc.getElementById('tva-search').click();
    await t.step(5);
    const again = { value: t.field().value, rows: t.text('.tv-sr-h') };
    t.key(BACK);
    await t.step(400);
    // Someone else watching opens Search empty.
    t.viewer = { id: 5, name: 'Bob' };
    await t.step(1100);
    t.appDoc.getElementById('tva-search').click();
    await t.step(5);
    return { first, left, again, other: t.field().value };
  },
  // A row brought up under the top bar takes the rows above it away, rather than show them cut off.
  async lifts() {
    const t = await onSearch({
      'app/search?q=abc&only=library': { library: [aCard('Abc')], elsewhere: [] },
      'app/search?q=abc': { library: [aCard('Abc')], elsewhere: [aCard('Abcde')] },
    });
    await t.input('abc');
    await t.step(700);
    const [first, second] = t.appDoc.querySelectorAll('.tv-sr');
    const place = (n, top) => Object.defineProperties(n, { offsetTop: { value: top }, offsetHeight: { value: 540 } });
    place(first, 40);
    place(second, 600);
    t.win.TV.focus.to(second.querySelector('[data-f]'));
    const past = () => [first, second].map((n) => n.classList.contains('is-past'));
    const lifted = past();
    t.win.TV.focus.to(first.querySelector('[data-f]'));
    return { lifted, back: past() };
  },
};
scenarios.search = (name, arg) => SEARCH[name](arg);
/* ── the TV app's people: Who's watching, the avatar menu, Settings, leaving the app ── */

const AMY = { id: 1, name: 'amy', avatar: '/api/tv/device/avatar/1/k1' };
const BOB = { id: 2, name: 'bob', avatar: null };
const CY = { id: 3, name: 'cy', avatar: null };

// The TV's people as the server has them: the poll names them, `me` and `viewer` give their ids.
function peopleApp({ who = [AMY, BOB], viewer = AMY, store = {}, script = '' } = {}) {
  const t = app({ script });
  Object.assign(t.store, store);
  t.who = who;
  t.viewer = viewer;
  const view = () => (t.viewer ? { id: t.viewer.id, name: t.viewer.name } : null);
  const me = () => ({ ok: true, id: 1, name: 'Living room', people: t.who, viewer: view(), capabilities: {} });
  t.answers.poll = () => ready({ people: t.who.map((p) => p.name), avatars: {}, viewer: view(), play: t.now || null });
  t.answers.me = me;
  t.answers.viewer = (call) => {
    const chosen = t.who.filter((p) => p.id === call.body.user_id)[0];
    if (!chosen) return [409, { ok: false, error: 'viewer_gone' }];
    t.viewer = chosen;
    return me();
  };
  t.picks = () => t.appDoc.querySelectorAll('.tvp-pick').map((n) => n.textContent);
  t.menu = () => t.appDoc.querySelectorAll('.tvp-item').map((n) => n.textContent);
  t.hint = () => t.appDoc.querySelector('.tvp-in').className;
  return t;
}

const PEOPLE = {
  // Two people: the picker, on the face picked last on this TV; OK watches as them and opens Home.
  async cold() {
    const t = peopleApp({ store: { 'mm-tv-who': '2' } }).run();
    await t.step(50);
    const asked = { top: t.top(), picks: t.picks(), focused: t.win.TV.focus.current().textContent, sent: t.sent.map((c) => c.path) };
    t.key(OK);
    await t.step(50);
    return { asked, top: t.top(), chose: t.last('viewer').body, kept: t.store['mm-tv-who'], me: t.appDoc.getElementById('tva-me').textContent };
  },
  // One person: straight to Home; picked by the TV where nobody is chosen yet.
  async one(chosen) {
    const t = peopleApp({ who: [AMY], viewer: chosen === 'chosen' ? AMY : null }).run();
    await t.step(50);
    const asks = t.sent.map((c) => c.path).filter((p) => p === 'viewer' || p === 'app/home');
    return { top: t.top(), log: t.log(), chose: (t.last('viewer') || {}).body || null, focused: t.focused(), asks };
  },
  // One person, nobody chosen, and the first poll in before the page has loaded: picked before Home.
  async oneLate() {
    const t = peopleApp({ who: [AMY], viewer: null }).run({ late: true });
    await t.step(50);
    t.parsed();
    await t.step(50);
    const asks = t.sent.map((c) => c.path).filter((p) => p === 'viewer' || p === 'app/home');
    return { top: t.top(), chose: (t.last('viewer') || {}).body || null, asks, errors: t.errors };
  },
  // One person, nobody chosen, and mediaman slow to take them: what shows until Home comes.
  async oneSlow(late) {
    const t = peopleApp({ who: [AMY], viewer: null });
    const choose = t.answers.viewer;
    t.answers.viewer = (call) => [200, choose(call), null, 400];
    t.run({ late: late === 'late' });
    if (late === 'late') { await t.step(50); t.parsed(); }
    await t.step(100);
    const shows = () => {
      const screens = t.appDoc.getElementById('tva-screens');
      return { up: t.up(), top: t.top() || null, splash: screens.querySelectorAll('.tv-scr').some((n) => /class="spin/.test(n.innerHTML || '')), bar: !/tv-wait/.test(t.appDoc.documentElement.className) };
    };
    const during = shows();
    await t.step(600);
    return { during, after: shows() };
  },
  // One person, nobody chosen, and mediaman failing to take them: what shows, and Try again.
  async oneFails() {
    const t = peopleApp({ who: [AMY], viewer: null });
    const choose = t.answers.viewer;
    t.answers.viewer = [500, { ok: false }];
    t.run();
    await t.step(100);
    const screen = t.appDoc.getElementById('tva-screens');
    const shown = {
      top: t.top(), said: screen.textContent, focused: t.win.TV.focus.current().textContent,
      toast: t.appDoc.getElementById('tvx-toast').textContent, asks: t.paths('app/home').length,
    };
    t.answers.viewer = choose;
    t.key(OK);
    await t.step(100);
    return { shown, top: t.top(), chose: t.paths('viewer').map((c) => c.body), errors: t.errors };
  },
  // Back on the profile error asks to leave, as on Home and the picker.
  async unpickedBack() {
    const t = peopleApp({ who: [AMY], viewer: null });
    t.answers.viewer = [500, { ok: false }];
    t.run();
    await t.step(100);
    const top = t.top();
    t.key(BACK);
    await t.step(150);
    const dialog = t.appDoc.querySelector('.tvx-dlg');
    return { top, dialog: dialog && dialog.textContent };
  },
  // Try again pressed while another choice of the one person is still asked, which then fails.
  async unpickedOverlap() {
    const t = peopleApp({ who: [AMY], viewer: null });
    t.answers.viewer = [500, { ok: false }];
    t.run();
    await t.step(100);
    t.answers.viewer = () => [500, { ok: false }, null, 400];
    t.win.TV.people.gone();
    await t.step(50);
    t.key(OK);
    await t.step(20);
    const during = t.top();
    await t.step(600);
    return { during, top: t.top(), focused: (t.win.TV.focus.current() || {}).textContent || null, errors: t.errors };
  },
  // A reload within a minute while the splash waited for the first screen: a cold open.
  async waitReload(who) {
    const t = peopleApp({ who: who === 'one' ? [AMY] : [AMY, BOB], viewer: who === 'one' ? null : AMY });
    t.store['mm-tv-route'] = JSON.stringify({ route: [{ name: 'wait', args: {} }], f: -1, at: 1e12 - 1000 });
    t.run();
    await t.step(100);
    return { top: t.top(), errors: t.errors };
  },
  // A reload within a minute of that failure: the one person is chosen again, not the failure shown.
  async unpickedReload() {
    const t = peopleApp({ who: [AMY], viewer: null });
    t.store['mm-tv-route'] = JSON.stringify({ route: [{ name: 'unpicked', args: {} }], f: -1, at: 1e12 - 1000 });
    t.run();
    await t.step(100);
    return { top: t.top(), chose: t.paths('viewer').map((c) => c.body), errors: t.errors };
  },
  // A TV that went straight to Home last time asks for Home as it first polls, and once.
  async early(hinted) {
    const t = peopleApp({ who: [AMY], store: hinted ? { 'mm-tv-one': '1' } : {} });
    const answer = t.answers.poll;
    t.answers.poll = (call) => [200, answer(call), null, 300];
    t.run();
    await t.step(100);
    const before = t.sent.map((c) => c.path);
    await t.step(600);
    return { before, top: t.top(), homes: t.paths('app/home').length, hint: t.store['mm-tv-one'] || null };
  },
  // A reload within a minute opens where it was, with no question of who watches.
  async reload() {
    const t = peopleApp();
    t.store['mm-tv-route'] = JSON.stringify({ route: [{ name: 'home', args: {} }], f: -1, at: 1e12 - 1000 });
    t.run();
    await t.step(50);
    return { top: t.top(), picks: t.picks() };
  },
  // The chosen person left the TV from their phone: the app asks again, or picks the one left.
  async gone(left) {
    const t = peopleApp({ who: left === 'one' ? [AMY, BOB] : [AMY, BOB, CY] }).run();
    await t.step(50);
    t.key(OK);
    await t.step(50);
    t.who = t.who.filter((p) => p.id !== 1);
    t.viewer = null;
    t.answers['app/title/x'] = [409, { ok: false, error: 'viewer_gone' }];
    t.win.TV.api.get('app/title/x', () => {});
    t.win.TV.api.get('app/title/x', () => {});
    await t.step(50);
    return { top: t.top(), picks: t.picks(), chose: t.paths('viewer').map((c) => c.body.user_id), mes: t.paths('me').length };
  },
  // A phone pairs while the picker is up: the new face joins it.
  async joins() {
    const t = peopleApp().run();
    await t.step(50);
    const before = t.picks();
    t.who = [AMY, BOB, CY];
    await t.step(1100);
    return { before, after: t.picks() };
  },
  // The avatar opens the menu: the others, then Settings, Leave and Unpair; a face switches person.
  async menu() {
    const t = peopleApp({ who: [AMY, BOB, CY] }).run();
    await t.step(50);
    t.key(OK);
    await t.step(50);
    t.appDoc.getElementById('tva-me').click();
    await t.step(50);
    const items = t.menu();
    const focused = t.win.TV.focus.current().textContent;
    t.key(DOWN);
    await t.step(50);
    t.key(OK);
    await t.step(300);
    return { items, focused, chose: t.last('viewer').body, top: t.top(), menu: t.menu(), toast: t.appDoc.getElementById('tvx-toast').innerHTML };
  },
  // Leave is kept across a reload, and Up on the remote-only screen brings the app back.
  async leave() {
    const first = peopleApp({ who: [AMY] }).run();
    await first.step(50);
    first.appDoc.getElementById('tva-me').click();
    await first.step(50);
    first.appDoc.querySelectorAll('.tvp-item').filter((n) => n.textContent === 'Leave the app')[0].click();
    await first.step(300);
    const left = { up: first.up(), kept: first.store['mm-tv-left'], hint: first.hint() };
    const t = peopleApp({ who: [AMY], store: { 'mm-tv-left': '1' } }).run();
    await t.step(50);
    const reloaded = { up: t.up(), hint: t.hint(), said: t.says() };
    await t.step(9000);
    const faded = t.hint();
    t.key(RIGHT);
    const woken = t.hint();
    t.key(UP);
    await t.step(50);
    return { left, reloaded, faded, woken, up: t.up(), top: t.top(), kept: t.store['mm-tv-left'] || null };
  },
  // On the remote-only screen after Leave, the faded hint comes back for a pointer that travels, not one that drifts.
  async hintDrift() {
    const t = peopleApp({ who: [AMY], store: { 'mm-tv-left': '1' } }).run();
    await t.step(50);
    await t.step(9000);
    const faded = t.hint(), body = t.appDoc.body;
    const seen = new Set();
    t.hover(body, 900, 500);
    for (let i = 0; i < 300; i++) { t.hover(body, 900 + DRIFT[i % DRIFT.length], 500 + DRIFT[(i + 3) % DRIFT.length]); seen.add(t.hint()); await t.step(100); }
    t.hover(body, 960, 500);
    return { faded, drifted: [...seen], moved: t.hint() };
  },
  // Settings from the avatar menu takes the focus onto its own first item; Back brings it to the avatar.
  async settingsFocus() {
    const t = peopleApp({ who: [AMY] });
    t.answers.settings = { ok: true, auto_skip: true, reduce_loud: false };
    t.run();
    await t.step(50);
    const avatar = t.appDoc.getElementById('tva-me');
    t.win.TV.focus.to(avatar);
    avatar.click();
    await t.step(50);
    t.appDoc.querySelectorAll('.tvp-item').filter((n) => n.textContent === 'Settings')[0].click();
    await t.step(300);
    const f = t.win.TV.focus.current();
    const pushed = { top: t.top(), inSettings: Boolean(f && t.appDoc.querySelector('.tvs').contains(f)) };
    t.key(BACK);
    await t.step(300);
    return { pushed, back: { top: t.top(), focused: t.focused() } };
  },
  // Settings reads the person's switches, and a switch the server refused turns back.
  async settings() {
    const t = peopleApp({ who: [AMY] });
    t.answers.settings = (call) => (call.body.reduce_loud ? [502, { ok: false, error: 'unreachable' }] : { ok: true, auto_skip: true, reduce_loud: false, hdr_surround: true, ...call.body });
    t.run();
    await t.step(50);
    t.win.TV.screen.push('settings');
    await t.step(50);
    const switches = () => t.appDoc.querySelectorAll('.tvs-switch').map((n) => n.getAttribute('aria-checked'));
    const read = { top: t.top(), body: t.last('settings').body, switches: switches(), said: t.appDoc.querySelector('.tvs').textContent };
    const [skip, loud] = t.appDoc.querySelectorAll('.tvs-switch');
    skip.click();
    await t.step(50);
    const skipped = { body: t.last('settings').body, switches: switches() };
    loud.click();
    await t.step(50);
    return { read, skipped, loud: { body: t.last('settings').body, switches: switches(), toast: t.appDoc.getElementById('tvx-toast').textContent } };
  },

  /* Settings on a server that cannot reduce loud sounds, for a person who has it on; then a press of it. */
  async settingsLoudUnavailable() {
    const t = peopleApp({ who: [AMY] });
    t.answers.settings = (call) => ({ ok: true, auto_skip: true, reduce_loud: true, loud_available: false, ...call.body });
    t.run();
    await t.step(50);
    t.win.TV.screen.push('settings');
    await t.step(50);
    const loud = t.appDoc.querySelectorAll('.tvs-switch')[1];
    const sent = t.sent.filter((c) => c.path === 'settings').length;
    loud.click();
    await t.step(50);
    return {
      checked: loud.getAttribute('aria-checked'),
      disabled: loud.getAttribute('aria-disabled'),
      note: loud.querySelector('.tvs-note').textContent,
      sent: t.sent.filter((c) => c.path === 'settings').length - sent,
    };
  },
  /* The TV's own switch for HDR and surround, under This TV, pressed off. */
  async settingsHdrSurround() {
    const t = peopleApp({ who: [AMY] });
    t.answers.settings = (call) => ({ ok: true, auto_skip: true, reduce_loud: false, loud_available: true, hdr_surround: true, ...call.body });
    t.run();
    await t.step(50);
    t.win.TV.screen.push('settings');
    await t.step(50);
    const parts = Array.from(t.appDoc.querySelectorAll('.tvs-part'));
    const tvPart = parts.filter((p) => p.querySelector('.tvs-h').textContent === 'This TV')[0];
    const node = tvPart.querySelector('.tvs-switch');
    const was = node.getAttribute('aria-checked');
    node.click();
    await t.step(50);
    const sent = t.sent.filter((c) => c.path === 'settings');
    return { label: node.querySelector('.tvs-label').textContent, was, now: node.getAttribute('aria-checked'), body: sent[sent.length - 1].body };
  },
};
scenarios.people =(name, arg) => PEOPLE[name](arg);
scenarios.home = (name, arg) => HOME[name](arg);

/* ── HANDOVER: restarts, reloads and coming back to the same screen and card (test_tv_handover*.py) ── */

const HANDOVER_HOME = () => ({
  hero: cardOf('movie-101', { progress: 0.4 }),
  rows: [
    { id: 'continue', title: 'Continue watching', items: [cardOf('movie-101', { progress: 0.4 }), cardOf('movie-102', { progress: 0.1 })], after: null },
    { id: 'movies', title: 'Films', items: ['103', '104', '105', '106'].map((k) => cardOf('movie-' + k)), after: null },
  ],
});
const PHONE = 'tobias';

// One mediaman for the real app: its run (boot) and version, its people, what plays, and the resume
// state it keeps of each play, which a ticket picks up as it was: title, place, tracks and `via`.
function handover({ who = [AMY], viewer = AMY, store = {}, version = 'aaa', script = '' } = {}) {
  const t = tv({ kept: 'tok', version, app: { script: 'var toasts = window.toasts = []; var toast = TV.toast; TV.toast = function (w, h) { toasts.push(w); toast(w, h); };' + script } });
  Object.assign(t.store, store);
  const s = { boot: 'a', v: version, play: null, n: 0, who, viewer, asked: false, home: HANDOVER_HOME(), kept: {} };
  const view = () => (s.viewer ? { id: s.viewer.id, name: s.viewer.name } : null);
  const me = () => ({ ok: true, id: 1, name: 'Living room', people: s.who, viewer: view(), capabilities: {} });
  const ticket = (p) => { s.kept['ticket-' + p.play_id] = p; return 'ticket-' + p.play_id; };
  s.start = (more) => { s.n += 1; s.play = film({ play_id: 'p' + s.n, ...TRACKS, ...more }); return s.play; };
  // mediaman restarts: nothing plays, and the TV picks up what did with its ticket.
  s.restart = () => { s.boot += 'b'; s.play = null; };
  // As mediaman does, what the TV holds is left out while it stands: its ticket, its people, and
  // what of the play does not change as it plays.
  s.tickets = 0;
  s.full = 0;
  const LIVE = ['play_id', 'state', 'played_s', 'paused', 'paused_by', 'upnext_in_s', 'still_in_s', 'error', 'unchanged', 'loud'];
  t.answers.poll = (call) => {
    const held = (call.body && call.body.held) || {};
    const kept = (name, mark) => call.body && call.body.held && held[name] === mark;
    const resume = s.play ? 'mark-' + s.play.play_id + '-' + s.boot : '';
    const me = { name: 'Living room', people: s.who.map((p) => p.name), avatars: {}, viewer: view() };
    const marks = { resume, me: JSON.stringify(me) };
    const answer = ready({ boot: s.boot, v: s.v, search_asked: s.asked, play: s.play, held: marks });
    if (!kept('resume', resume)) { answer.resume = s.play ? ticket(s.play) : null; s.tickets += 1; }
    if (kept('me', marks.me)) { delete answer.name; delete answer.people; delete answer.avatars; delete answer.viewer; } else Object.assign(answer, me);
    if (s.play) {
      const live = {}, lasting = {};
      Object.keys(s.play).forEach((k) => { (LIVE.includes(k) ? live : lasting)[k] = s.play[k]; });
      marks.play = JSON.stringify(lasting);
      answer.play = kept('play', marks.play) ? live : (s.full += 1, { ...s.play });
    }
    return answer;
  };
  t.answers.me = me;
  t.answers.viewer = (call) => { s.viewer = s.who.filter((p) => p.id === call.body.user_id)[0]; return me(); };
  t.answers['app/home'] = () => s.home;
  t.answers['app/title/movie-101'] = () => MOVIE();
  t.answers.play = (call) => {
    s.start({ title: 'Glass Orchard', season: null, episode: null, episode_title: null, by: s.viewer.name, via: 'tv', subtitle: '31', rating_key: call.body.rating_key });
    return { ok: true, id: s.n };
  };
  t.answers.tracks = (call) => {
    const was = s.play;
    s.start({ ...was, play_id: undefined, start_s: Math.round(t.video.time), ...call.body });
    s.play.play_id = 'p' + s.n;
    return { ok: true, id: s.n };
  };
  t.answers.ask = (call) => {
    const was = s.kept[call.body.ticket];
    if (call.body.what !== 'resume' || !was) return [409, { ok: false, error: 'stale' }];
    s.start({ ...was, start_s: call.body.position_s, played_s: was.played_s });
    s.play.play_id = 'p' + s.n;
    return { ok: true };
  };
  t.s = s;
  t.up = () => t.appDoc.getElementById('tva').className === 'tva on';
  t.top = () => t.win.TV.screen.top();
  t.focusedIs = () => { const f = t.win.TV.focus.current(); return f ? (f.mmCard ? f.mmCard.ref : f.textContent) : null; };
  t.toasts = () => t.win.toasts;
  t.win.location.reload = () => { t.reloads.push(t.store['mm-tv-route'] || null); };
  // A film that has come with a poll, loaded and playing.
  t.plays = async () => { await t.step(1100); t.video.fire('loadedmetadata'); t.video.fire('playing'); await t.step(600); };
  t.keys = async (...codes) => { for (const c of codes) { t.key(c); await t.step(30); } };
  return t;
}
// The same TV's page loaded anew, with what the page before it kept.
function reloaded(first, more = {}) {
  const t = handover({ ...more, store: { ...first.store } });
  // Its clock goes on from the page before's, a second later.
  t.jump(first.win.Date.now() + 1000 - t.win.Date.now());
  Object.assign(t.s, { boot: first.s.boot, v: first.s.v, home: first.s.home, who: first.s.who, viewer: first.s.viewer });
  return t;
}

const HANDOVER = {
  // Picked on the TV, its audio changed in the player: a restart picks up the same play where it
  // was, with its tracks and as the TV's own; it ends back on the title's button it was played from.
  async restartMidPlay() {
    const t = handover().run();
    await t.step(50);
    await t.keys(OK);
    // A whole second more than a press needs, so that where the film got to rounds as before.
    await t.step(1050);
    const button = t.focusedIs();
    await t.keys(OK);
    await t.plays();
    t.press(RIGHT); t.press(RIGHT); t.press(OK);
    t.press(DOWN); t.press(OK);
    await t.plays();
    await t.step(3000);
    const at = Math.round(t.video.time);
    const polls = t.paths('poll').length, tickets = t.s.tickets, full = t.s.full;
    t.s.restart();
    await t.step(1100);
    const asked = t.last('ask').body;
    await t.plays();
    const resumed = t.s.play;
    // It plays on with its controls away: a first key brings them.
    t.press(UP);
    t.press(RIGHT); t.press(RIGHT); t.press(OK);
    const panel = t.node('k').children.filter((n) => /^tk( |$)/.test(n.className || '') && !/is-out/.test(n.className)).pop();
    const on = panel ? panel.querySelectorAll('.tk-o.on').map((o) => o.textContent) : [];
    t.press(BACK);
    await t.step(50);
    const loaded = t.video.attrs.src;
    t.s.play = null;
    await t.step(1100);
    return {
      played: t.paths('play').map((c) => c.body.rating_key), tracks: t.paths('tracks').map((c) => c.body), at, asked, polls, tickets, full,
      resumed: { title: resumed.title, via: resumed.via, audio: resumed.audio, subtitle: resumed.subtitle, start: resumed.start_s, loaded: Boolean(loaded) },
      on, toasts: t.toasts(), back: { up: t.up(), top: t.top(), button, focused: t.focusedIs() }, errors: t.errors,
    };
  },
  // A page from before the app, its film lost to an update, loads as the app: the film is picked up
  // first, the app shows only once it ends.
  async oldPage() {
    const lost = film({ play_id: 'p1', via: 'phone', by: PHONE, state: 'playing' });
    const t = handover({ version: 'bbb', store: { 'mm-tv-resume': JSON.stringify({ ticket: 'ticket-p1', id: 'p1', boot: 'old', title: lost.title, paused: false }) } });
    t.s.kept['ticket-p1'] = lost;
    t.run();
    await t.step(50);
    const first = t.sent.map((c) => c.path);
    await t.plays();
    const during = { up: t.up(), playing: !t.video.paused, top: t.top() };
    t.s.play = null;
    await t.step(1100);
    return { first, during, up: t.up(), top: t.top(), focused: t.focusedIs(), reloads: t.reloads.length, toasts: t.toasts(), errors: t.errors };
  },
  // Several people and a film to pick up: Who's watching waits until the film ends or stops, and
  // then shows only where nobody is chosen.
  async coldPicker(chosen) {
    const lost = film({ play_id: 'p1', via: 'tv', by: 'amy', state: 'playing' });
    const t = handover({ who: [AMY, BOB], viewer: chosen === 'chosen' ? AMY : null, store: { 'mm-tv-resume': JSON.stringify({ ticket: 'ticket-p1', id: 'p1', boot: 'old', title: lost.title, paused: false }) } });
    t.s.kept['ticket-p1'] = lost;
    t.run();
    const seen = [];
    for (let i = 0; i < 30; i += 1) {
      await t.step(100);
      if (i === 15) { t.video.fire('loadedmetadata'); t.video.fire('playing'); }
      seen.push((t.up() ? 'up ' : '') + (t.top() || '-'));
    }
    const sent = t.sent.map((c) => c.path);
    t.s.play = null;
    await t.step(1100);
    return { seen: [...new Set(seen)], asked: sent.indexOf('ask') >= 0, beforeMe: sent.indexOf('me') < 0 || sent.indexOf('ask') < sent.indexOf('me'), up: t.up(), top: t.top(), picks: t.appDoc.querySelectorAll('.tvp-pick').length };
  },
  // A new version reloads the page only once the app is idle; `how` is what is going on.
  async version(how) {
    const t = handover({ script: "TV.screen.add('search', { draw: function (el) { var f = document.createElement('input'); f.value = 'dun'; el.appendChild(f); TV.focus.row(el); } });" }).run();
    await t.step(50);
    await t.keys(OK);
    await t.step(400);
    if (how === 'search') t.win.TV.screen.push('search');
    if (how === 'menu') t.win.TV.people.menu();
    if (how === 'phone') t.s.asked = true;
    if (how === 'playing') { await t.keys(OK); await t.plays(); }
    // On tv.js's own idle screen, the app left, its keys count as the app's do.
    if (how === 'left') t.win.TV.leave();
    t.s.v = 'bbb';
    await t.step(20000);
    if (how === 'key' || how === 'left') await t.keys(RIGHT);
    const early = t.reloads.length;
    await t.step(25000);
    const later = t.reloads.length;
    await t.step(15000);
    return { early, later, last: t.reloads.length, marker: t.reloads[0] ? JSON.parse(t.reloads[0]) : null };
  },
  // Reloaded idle on a title, on its second button: the page opens on that title and, once the title
  // has come, on that button again.
  async returnTitle() {
    const first = handover().run();
    await first.step(50);
    await first.keys(OK);
    await first.step(50);
    await first.keys(RIGHT);
    const was = first.focusedIs();
    first.s.v = 'bbb';
    await first.step(40000);
    const t = reloaded(first, { version: 'bbb' });
    t.run();
    await t.step(50);
    return { was, reloads: first.reloads.length, top: t.top(), focused: t.focusedIs(), entries: t.hist.at, reloadsAgain: t.reloads.length };
  },
  // Reloaded idle on Home, on a card of its second row: Home opens on that card once its rows have
  // come, found by what it is where Continue watching gained a card meanwhile.
  async returnHome(changed) {
    const first = handover().run();
    await first.step(50);
    await first.keys(DOWN, RIGHT, RIGHT);
    const was = first.focusedIs();
    first.s.v = 'bbb';
    await first.step(40000);
    if (changed) first.s.home.rows[1].items.unshift(cardOf('movie-107'));
    const t = reloaded(first, { version: 'bbb' });
    t.run();
    await t.step(50);
    return { was, top: t.top(), focused: t.focusedIs(), moved: t.appDoc.querySelector('.tvh-rows').style.transform };
  },
  // A film played from a card of Home ends: Home's rows are read again where they are, the focus on
  // the same card; where its card left Continue watching, on the one now in its place.
  async afterFilm(which) {
    const t = handover().run();
    await t.step(50);
    if (which === 'films') await t.keys(DOWN, RIGHT);
    const card = t.win.TV.focus.current();
    const ref = card.mmCard.ref;
    await t.keys(PLAY);
    await t.plays();
    const during = t.up();
    t.s.home = HANDOVER_HOME();
    if (which === 'films') t.s.home.rows[0].items.unshift(cardOf(ref, { progress: 0.3 }));
    else t.s.home.rows[0].items.shift();
    t.s.home.rows[0].items.push(cardOf('movie-108', { progress: 0.9 }));
    // Plex was slow: the row came late, empty and pending.
    if (which === 'late') t.s.home.rows[0] = { id: 'continue', title: 'Continue watching', items: [], after: null, pending: true };
    t.s.play = null;
    await t.step(8000);
    const rows = t.appDoc.querySelectorAll('.tvr-trk').map((trk) => trk.children.map((c) => c.mmCard.ref + (c.mmCard.progress ? ' ' + c.mmCard.progress : '')));
    const bars = t.appDoc.querySelectorAll('.tvr-trk')[0].querySelectorAll('.tvc-bar i').map((i) => i.style.width);
    return { ref, during, up: t.up(), focused: t.focusedIs(), same: t.win.TV.focus.current() === card, rows, bars, homes: t.paths('app/home').length, errors: t.errors };
  },
  // A phone's film over the app is told once: not again as it changes its tracks, goes to the next
  // episode, or is picked up after a restart; a film the TV started is never told.
  async toasts() {
    const t = handover().run();
    await t.step(50);
    const said = [];
    const mark = () => said.push(t.toasts().length);
    t.s.start({ by: PHONE, via: 'phone' });
    await t.plays(); mark();
    t.s.start({ ...t.s.play, play_id: undefined, audio: '2', by: PHONE, via: 'phone' }); t.s.play.play_id = 'p' + t.s.n;
    await t.plays(); mark();
    t.s.start({ by: PHONE, via: 'phone', episode: 5 });
    await t.plays(); mark();
    await t.step(3000);
    t.s.restart();
    await t.step(1100);
    await t.plays(); mark();
    t.s.play = null;
    await t.step(1100);
    await t.keys(OK);
    await t.step(50);
    await t.keys(OK);
    await t.plays(); mark();
    t.s.start({ by: PHONE, via: 'phone', title: 'Dune' });
    await t.plays(); mark();
    return { said, words: t.toasts() };
  },
};
scenarios.handover = (name, arg) => HANDOVER[name](arg);

/* ── Back on webOS, the pop, a title still on its way, and who is watching ── */

Object.assign(APP, {
  // webOS turns its Back key into history.back() as well: one press is one level, and a press a
  // second later is a press again.
  async backOnce() {
    const t = await opened();
    t.key(RIGHT);
    await t.step(20);
    t.key(OK);
    await t.step(300);
    const webosBack = () => { t.key(461); t.win.history.back(); };
    webosBack();
    await t.step(50);
    const dialog = () => t.appDoc.querySelectorAll('.tvx-dlg').length;
    const once = { top: t.top(), entries: t.hist.at, dialog: dialog(), focused: t.focused() };
    await t.step(1100);
    webosBack();
    await t.step(50);
    return { once, again: { top: t.top(), dialog: dialog() }, errors: t.errors };
  },
  // Popped: the screen under stays unseen until the one going has faded.
  async popFade() {
    const t = await opened();
    const shelf = () => t.appDoc.getElementById('tva-screens').children.map((n) => n.className);
    t.key(RIGHT);
    await t.step(20);
    t.key(OK);
    await t.step(300);
    t.key(BACK);
    await t.step(10);
    const tab = () => t.appDoc.getElementById('tva-home').className;
    const popping = { shelf: shelf(), home: tab() };
    await t.step(150);
    return { popping, home: tab() };
  },
  // A show whose seasons are all still downloading, with nothing to play or ask for.
  async titleComing(status = 'downloading') {
    const t = await titled(SHOW({ play: null, episodes: [], more_seasons: [],
      seasons: [{ number: 1, name: 'Season 1', episode_count: 8, key: null, in_library: false, status, askable: false }] }), 'show-5');
    const f = t.win.TV.focus.current();
    return { focused: f && f.className.replace(/ is-f$/, ''), text: f && f.textContent };
  },
});

Object.assign(PEOPLE, {
  // The page reloads on Settings: who is signed in is drawn as `me` answers.
  async settingsReload(count) {
    const t = peopleApp({ who: count === 'one' ? [AMY] : [AMY, BOB] });
    t.answers.settings = { ok: true, auto_skip: true, reduce_loud: false };
    t.store['mm-tv-route'] = JSON.stringify({ route: [{ name: 'home', args: {} }, { name: 'settings', args: {} }], f: -1, at: 1e12 - 1000 });
    t.run();
    await t.step(50);
    const swap = t.appDoc.querySelectorAll('.tvs-btn').filter((n) => n.textContent === 'Switch person')[0];
    return {
      top: t.top(), name: t.appDoc.querySelector('.tvs-who-n').textContent, faces: t.appDoc.querySelectorAll('.tvs-who .tvp-av').length,
      playback: t.appDoc.querySelectorAll('.tvs-h').map((n) => n.textContent)[1], swap: swap.getAttribute('hidden') === null,
      // The name in the heading, in an element of its own.
      own: t.appDoc.querySelectorAll('.tvs-h')[1].querySelectorAll('.tvs-h-n').map((n) => n.textContent),
    };
  },
  // Settings, opened by a reload, keeps Switch person under the focus until `me` says who is here,
  // and a switch flipped under the focus keeps its ring.
  async settingsKeys() {
    const t = peopleApp();
    t.answers.settings = { ok: true, auto_skip: true, reduce_loud: false };
    t.store['mm-tv-route'] = JSON.stringify({ route: [{ name: 'home', args: {} }, { name: 'settings', args: {} }], f: -1, at: 1e12 - 1000 });
    const me = t.answers.me;
    t.answers.me = () => [200, me(), null, 200];
    t.run();
    await t.step(100);
    const first = t.win.TV.focus.current();
    await t.step(200);
    const skip = t.appDoc.querySelectorAll('.tvs-switch')[0];
    t.win.TV.focus.to(skip);
    skip.click();
    await t.step(50);
    return { first: first && first.textContent, ringed: skip.className.split(' ').indexOf('is-f') >= 0 };
  },
  // Someone else is chosen on another screen: Settings, asking `me`, shows them in the top bar too.
  async chosenElsewhere() {
    const t = peopleApp().run();
    await t.step(50);
    t.key(OK);
    await t.step(50);
    const before = t.appDoc.getElementById('tva-me').textContent;
    t.viewer = BOB;
    t.win.TV.screen.push('settings', {});
    await t.step(50);
    return { before, after: t.appDoc.getElementById('tva-me').textContent };
  },
  // Switch person from Settings, after a phone chose someone else: the picker starts on who is
  // watching, and the face picked fills the top bar.
  async switchFromSettings() {
    const t = peopleApp({ store: { 'mm-tv-who': '2' } });
    t.answers.settings = { ok: true, auto_skip: true, reduce_loud: false };
    t.run();
    await t.step(50);
    t.key(OK);
    await t.step(50);
    t.viewer = AMY;
    t.win.TV.screen.push('settings', {});
    await t.step(400);
    t.appDoc.querySelectorAll('.tvs-btn').filter((n) => n.textContent === 'Switch person')[0].click();
    await t.step(400);
    const started = t.win.TV.focus.current().textContent;
    t.key(RIGHT);
    await t.step(50);
    t.key(OK);
    await t.step(400);
    const me = t.appDoc.getElementById('tva-me');
    return { started, top: t.top(), me: me.textContent, label: me.getAttribute('aria-label') };
  },
  // The person watching is removed and two are left: the face picked then fills the top bar.
  async pickedAfterRemoval() {
    const t = peopleApp({ who: [AMY, BOB, CY], store: { 'mm-tv-who': '1' } }).run();
    await t.step(50);
    t.key(OK);
    await t.step(50);
    t.who = [BOB, CY];
    t.viewer = null;
    await t.step(1100);
    const top = t.top();
    await t.step(400);
    t.key(OK);
    await t.step(400);
    return { top, after: t.top(), me: t.appDoc.getElementById('tva-me').textContent };
  },
  // While the picker asks who is watching, the top bar shows nobody's face.
  async anon() {
    const t = peopleApp().run();
    // Empty, the button draws a head and shoulders (tv-app.css's .tva-me:empty).
    const me = () => { const n = t.appDoc.getElementById('tva-me'); return { anon: n.childNodes.length === 0, text: n.textContent }; };
    await t.step(50);
    const asked = me();
    t.key(OK);
    await t.step(50);
    const chosen = me();
    t.win.TV.screen.push('who', {});
    await t.step(50);
    return { asked, chosen, again: me() };
  },
  // The person watching is removed: the toast says so, and who watches now where the TV chose.
  async removed(left) {
    const t = peopleApp({ who: left === 'one' ? [AMY, BOB] : [AMY, BOB, CY], store: { 'mm-tv-who': '1' } }).run();
    await t.step(50);
    t.key(OK);
    await t.step(50);
    t.who = t.who.filter((p) => p.id !== 1);
    t.viewer = null;
    await t.step(1100);
    return { top: t.top(), toast: t.appDoc.getElementById('tvx-toast').innerHTML };
  },
});


/* ── Back and Episodes in the player, its cards and its panel (test_tv_player.py) ── */

const buttonsOf = (t) => [...t.html().matchAll(/id="b\d">(.*?)<\/button>/g)].map((m) => m[1].replace(/<[^>]+>/g, '').replace(/&amp;/g, '&'));
// The app open on its fake screens, with a title screen of its own, and a film that has come and plays.
async function appFilm(t, more) {
  t.now = film(more);
  await t.step(1100);
  t.video.fire('loadedmetadata');
  t.video.fire('playing');
  await t.step(600);
}
const TITLE_SCREEN = "TV.screen.add('title', { draw: function (el, args) { log.push('title ' + args.ref); rowOf(el, ['t1', 't2']); } });";
Object.assign(PLAYER, {
  // Played from a screen of the app: Back takes the controls away, Back again stops the film, and
  // once it has gone the app is on that screen and card again. `how` 'quick': the second press soon
  // after, from a browser that marks no repeats; 'marked': from one that marks every press as fresh.
  async backFromScreen(how) {
    const t = app().run();
    t.answers.ask = { ok: true };
    await t.step(50);
    t.win.TV.screen.push('detail', { ref: 'r9' });
    await t.step(300);
    t.press(RIGHT);
    await t.step(50);
    const focused = t.focused();
    await appFilm(t, { via: 'tv' });
    const before = t.ov();
    const flag = how === 'marked' ? { repeat: false } : {};
    t.press(BACK, flag);
    const hid = { ov: t.ov(), asked: t.paths('ask').length };
    // A second press, not the first one's repeat.
    await t.step({ quick: 150, marked: 150 }[how] || 300);
    t.press(BACK, flag);
    await t.step(10);
    const asked = t.paths('ask').map((c) => c.body.what);
    t.now = null;
    await t.step(1100);
    return { before, hid, asked, up: t.up(), top: t.top(), focused, refocused: t.focused() };
  },
  // A phone's film over the remote-only screen, the app left: Back stops it and the app opens on Home.
  async backFromNowhere() {
    const t = app().run();
    t.answers.ask = { ok: true };
    await t.step(50);
    t.win.TV.screen.push('detail', { ref: 'r9' });
    await t.step(300);
    t.win.TV.leave();
    await t.step(50);
    const left = t.up();
    await appFilm(t, { via: 'phone', by: 'tobias' });
    t.press(BACK);
    await t.step(300);
    t.press(BACK);
    await t.step(10);
    const asked = t.paths('ask').map((c) => c.body.what);
    t.now = null;
    await t.step(1100);
    return { left, asked, up: t.up(), top: t.top() };
  },
  // The app's Back, which tv.js's own keys never see, and the leave of full screen that came with it
  // are one press, whichever the browser tells of first.
  async fullLeftAppBack(keyFirst) {
    const t = await opened({ full: true });
    if (keyFirst) { t.press(BACK); await t.step(80); }
    t.leaveFull();
    if (!keyFirst) { await t.step(80); t.press(BACK); }
    await t.step(500);
    return { made: t.made.slice() };
  },
  // A film over the app with its controls away: a leave of full screen with no key brings them, and
  // stops nothing.
  async fullLeftPlaying() {
    const t = app({ full: true }).run();
    t.answers.ask = { ok: true };
    await t.step(50);
    await appFilm(t);
    await t.step(5000);
    const hidden = t.ov();
    t.leaveFull();
    await t.step(500);
    return { hidden, shown: t.ov(), asked: t.paths('ask').map((c) => c.body.what), made: t.made.slice() };
  },
  // A TV with no app: Back with the controls away brings them, and stops nothing.
  async backNoApp() {
    const t = await playing();
    t.answers.ask = { ok: true };
    await t.step(5000);
    const hidden = t.ov();
    t.key(BACK);
    await t.step(10);
    return { hidden, shown: t.ov(), asked: t.paths('ask').length };
  },
  // Episodes: played from the show's title screen, or named by the play, or a film, which has none.
  async episodes(how) {
    const t = app({ script: TITLE_SCREEN }).run();
    t.answers.ask = { ok: true };
    await t.step(50);
    if (how === 'title') t.win.TV.screen.push('title', { ref: 'show-5' });
    await t.step(300);
    const more = how === 'film' ? { via: 'tv', season: null, episode: null, episode_title: null } : how === 'ref' ? { via: 'phone', show_ref: 'show-5' } : { via: 'tv' };
    await appFilm(t, more);
    const buttons = buttonsOf(t);
    const at = buttons.indexOf('Episodes');
    if (at < 0) return { buttons };
    for (let i = 1; i < at; i += 1) t.press(RIGHT);
    t.press(OK);
    await t.step(10);
    const asked = t.paths('ask').map((c) => c.body.what);
    t.now = null;
    await t.step(1100);
    return { buttons, asked, up: t.up(), top: t.top(), titles: t.log().filter((l) => l.indexOf('title') === 0) };
  },
  // Back over "Are you still watching?" is Continue.
  async stillBack() {
    const t = await playing({ state: 'still', still_in_s: 120 });
    t.answers.ask = { ok: true };
    const shown = t.says();
    t.key(BACK);
    await t.step(10);
    return { shown, asked: t.paths('ask').map((c) => c.body.what) };
  },
  // A seek into the credits that end the episode offers the next one, with no countdown; a seek
  // out of them takes the card away.
  async seekCredits() {
    const t = await playing({ next: NEXT, markers: [{ kind: 'credits', start_s: 2700, end_s: 2880, final: true }] });
    told(t, [{ id: 1, kind: 'seek', position_s: 2750 }]);
    await t.step(1200);
    const card = { says: t.says(), focused: t.held(), counts: t.html().includes('id="inn"') };
    told(t, [{ id: 2, kind: 'seek', position_s: 1000 }]);
    await t.step(1200);
    return { card, after: t.says() };
  },
  async trackNames() {
    const t = await panelOpen({
      audio_tracks: [{ id: '1', label: 'Track 1', language_name: 'Japanese', channels: 6, selected: true }, { id: '2', label: 'Track 2', language_name: null, channels: 2 },
        { id: '3', label: 'Français (AC3 Stereo)', language_name: 'French', channels: 2 }],
      audio: '1',
    });
    return t.options().slice(0, 3);
  },
  // Plex refuses French: the picture starts again as the server tries it and goes back to English
  // (p2, then p3), and the refusal comes after; the panel stays open throughout and says so.
  async keptAcrossRestart() {
    const t = await panelOpen();
    t.answers.tracks = [409, { ok: false, error: 'track_unavailable', kept: true, play_id: 'p3' }, null, 2500];
    t.press(DOWN); t.press(OK);
    t.now = film({ ...TRACKS, play_id: 'p2' });
    await t.step(1100);
    const during = t.panel() !== null;
    t.now = film({ ...TRACKS, play_id: 'p3' });
    await t.step(1500);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    const panel = t.panel();
    const out = { during, open: panel !== null, said: panel ? panel.querySelector('.tk-k').textContent : null, toast: t.node('tvx-toast').className };
    // Another film, from a phone, is not that restart: the panel goes.
    t.now = film({ ...TRACKS, play_id: 'p9', by: 'tobias', via: 'phone' });
    await t.step(1100);
    out.other = t.panel() !== null;
    return out;
  },
  // A list longer than the panel shows fades where it goes on.
  async fades() {
    const subtitle_tracks = Array.from({ length: 8 }, (_, i) => ({ id: String(40 + i), label: 'Language ' + i, selected: false }));
    const t = await panelOpen({ subtitle_tracks });
    const view = () => t.panel().querySelectorAll('.tk-view')[1].className;
    t.press(RIGHT);
    const top = view();
    for (let i = 0; i < 4; i += 1) t.press(DOWN);
    const mid = view();
    for (let i = 0; i < 6; i += 1) t.press(DOWN);
    return { top, mid, end: view() };
  },
  // A browser that scrolls to what takes the focus, preventScroll or not, is put back.
  async focusScroll() {
    const t = await panelOpen();
    t.panel().querySelectorAll('.tk-view').forEach((v) => { v.scrollTop = 0; });
    t.panel().querySelectorAll('.tk-o').forEach((o) => {
      o.focus = function () { for (let v = this; v; v = v.parentNode) if (/tk-view/.test(v.className || '')) v.scrollTop = 96; };
    });
    t.press(DOWN);
    return t.panel().querySelectorAll('.tk-view').map((v) => v.scrollTop);
  },
  // A pointer held over the fifth option a long subtitle list shows, for 30 s, lying still or
  // drifting a pixel or three: what is under it is found from where the list lies at each moment,
  // as a browser finds it. A click there, refused, leaves it where it is too.
  async pickerHeld(how) {
    const subtitle_tracks = Array.from({ length: 12 }, (_, i) => ({ id: String(40 + i), label: 'Language ' + i, selected: false }));
    const t = await panelOpen({ subtitle_tracks });
    const box = t.panel(), list = box.querySelectorAll('.tk-list')[1], options = list.children;
    const shift = () => -Number((list.style.transform.match(/-?[\d.]+/) || [0])[0]);
    // The view's top at 300; an option is 96 px tall, 104 with the space under it.
    const hit = (y) => {
      const r = Math.floor((y - 300 + shift()) / 104);
      return y - 300 + shift() - r * 104 < 96 ? options[r] || list : list;
    };
    const move = (y) => box.onmousemove({ target: hit(y), clientX: 1200 + (y % 3), clientY: y });
    const lit = () => options.findIndex((o) => / f( |$)/.test(o.className));
    move(350);
    const y = 300 + 4 * 104 + 40;
    move(y);
    if (how === 'click') {
      t.answers.tracks = [409, { ok: false, error: 'track_unavailable' }];
      hit(y).click();
      await t.step(100);
    }
    // Keys take the focus on down the list, and the list with it, under a pointer left where it was.
    if (how === 'keyed') { t.press(DOWN); t.press(DOWN); await t.step(100); }
    const was = lit(), seen = new Set([was]), shifts = new Set([shift()]);
    for (let i = 0; i < 300; i++) {
      move(how === 'still' ? y : y + DRIFT[i % DRIFT.length]);
      seen.add(lit());
      shifts.add(shift());
      await t.step(100);
    }
    return { was, lit: [...seen], shifts: [...shifts], errors: t.errors };
  },
  // The controls of a film that plays, a key having moved their focus off what a pointer lies on,
  // which drifts there for 30 s: the focus stays, and the controls go as with nobody there.
  async controlsHeld() {
    const t = await playing();
    const lit = () => [0, 1, 2, 3].filter((n) => t.node('b' + n) && / f( |$)/.test(t.node('b' + n).className));
    t.point('b1', 300);
    t.point('b1', 5);
    const over = lit();
    t.key(LEFT);
    const keyed = lit(), seen = new Set([String(keyed)]);
    for (let i = 0; i < 300; i++) {
      t.point('b1', 5 + DRIFT[i % DRIFT.length]);
      seen.add(String(lit()));
      await t.step(100);
    }
    return { over, keyed, seen: [...seen], ov: t.ov() };
  },
  // Another person paired from the app's Settings: the TV's keys were pressed already.
  async pairedInApp() {
    const t = app().run();
    t.answers.code = { ok: true, code: '482916', token: 'fresh', expires_in_s: 300 };
    t.answers.poll = (c) => (c.token === 'fresh' ? { ok: true, state: 'joined' } : ready({ people: ['maren', 'tobias'] }));
    await t.step(50);
    t.win.MMTV.tell('pair');
    let said = '';
    for (let i = 0; i < 60 && !said; i += 1) {
      await t.step(100);
      if (t.says().includes('can play here')) said = t.says();
    }
    return said;
  },
  // Unpaired from the app: the remote-only screen under it never shows through the fade.
  async unpairInApp() {
    const t = app().run();
    t.answers.unpair = { ok: true };
    await t.step(50);
    t.win.MMTV.tell('unpair');
    const leaving = t.left();
    t.press(RIGHT); t.press(OK);
    await t.step(50);
    return { leaving, said: t.says() };
  },
});

/* ── tracks Plex refused, the cards' play keys, the panel's columns and names, a late listener (test_tv_player.py) ── */

const PLAY_PAUSE = 10252;
Object.assign(PLAYER, {
  // The error for tracks Plex refused offers the usual ones; OK asks for the play again.
  async usualTracks() {
    const t = await playing();
    t.answers.ask = { ok: true };
    t.now = film({ state: 'failed', error: 'track_unavailable', url: null });
    await t.step(1000);
    const said = t.says();
    const buttons = buttonsOf(t);
    t.key(OK);
    await t.step(50);
    return { said, buttons, asked: t.paths('ask').map((c) => c.body.what) };
  },
  // Play, or Play/Pause, on the next episode's card and on Are you still watching.
  async playKeyOn(card) {
    const out = {};
    for (const [name, code] of [['play', PLAY], ['both', PLAY_PAUSE]]) {
      const t = await playing();
      t.answers.ask = { ok: true };
      t.now = card === 'next' ? film({ state: 'upnext', url: null, upnext_in_s: 9, next: { season: 1, episode: 5, title: 'Windfall' } })
        : film({ state: 'still', url: null, still_in_s: 120 });
      await t.step(1000);
      t.key(code);
      await t.step(50);
      // The one key that plays and pauses holds a countdown first: pressed again, it goes on.
      if (card === 'next' && name === 'both') {
        await t.step(1000);
        t.key(code);
        await t.step(50);
      }
      out[name] = t.paths('ask').map((c) => c.body.what);
    }
    return out;
  },
  // Eight subtitles, Off ticked: down the column, then left to the audio.
  async columnLeft() {
    const subtitle_tracks = ['en', 'fr', 'de', 'es', 'it', 'pt', 'nl', 'sv'].map((l, i) => ({ id: String(40 + i), label: l, language: l }));
    const t = await panelOpen({ subtitle_tracks });
    const shifts = () => t.panel().querySelectorAll('.tk-list').map((l) => l.style.transform || '');
    t.press(RIGHT);
    for (let i = 0; i < 7; i += 1) t.press(DOWN);
    const down = shifts();
    t.press(LEFT);
    return { down, left: shifts() };
  },
  // A subtitle Plex gives no name, whose language the server names in English.
  async unnamed() {
    const t = await panelOpen({ subtitle_tracks: [{ id: '31', label: 'Track 3', language: 'de', language_name: 'German' }, { id: '32', label: 'Español', language: 'es', language_name: 'Español' }] });
    return t.options();
  },
  // Subtitles as Plex names them, with their format; one of a language nobody knows the name of.
  async subtitleNames() {
    const t = await panelOpen({ subtitle_tracks: [{ id: '41', label: 'French (SRT)', language: 'fr', language_name: 'French' },
      { id: '42', label: 'English SDH (PGS)', language: 'en', language_name: 'English', hearing_impaired: true },
      { id: '43', label: 'Unknown (ASS)', language: null, language_name: null }] });
    return t.options();
  },
  // Subtitles of one language: two in one format, one in another.
  async subtitleTwins() {
    const en = (id, label, codec) => ({ id, label, codec, language: 'en', language_name: 'English' });
    const t = await panelOpen({ subtitle_tracks: [en('51', 'English (SRT)', 'srt'), en('52', 'English (PGS)', 'pgs'),
      en('53', 'English (SRT)', 'srt'), { id: '54', label: 'French (SRT)', language: 'fr', language_name: 'French' }] });
    return t.panel().querySelectorAll('.tk-col-subtitle .tk-n').map((n) => n.textContent);
  },
  // A file of the app that listens after the first poll has been taken in.
  async lateListener() {
    const t = await playing();
    const heard = [];
    t.win.MMTV.onPoll((got) => heard.push(got.name));
    await t.step(10);
    return heard;
  },
});

/* A title with a cast of twenty laid out as a TV would, pushed over Home: the cast's strip. */
async function castTitle(t) {
  // Cards as tv-title.css draws them: their width, and 26 px to the next.
  const WIDE = { face: 180, wide: 420, poster: 236 };
  const make = t.appDoc.createElement;
  t.appDoc.createElement = (tag) => Object.defineProperties(make(tag), {
    offsetWidth: { get() { const m = /\bis-(face|wide|poster)\b/.exec(this.className); return m ? WIDE[m[1]] : 0; } },
    offsetLeft: { get() { return this.parentNode ? this.parentNode.children.indexOf(this) * (this.offsetWidth + 26) : 0; } },
  });
  const cast = Array.from({ length: 20 }, (_, i) => ({ person_id: i + 1, name: 'Person ' + (i + 1), character: 'Role', profile_url: '/img/p' + i }));
  t.answers['app/title/movie-101'] = MOVIE({ cast });
  t.win.TV.screen.push('title', { ref: 'movie-101' });
  await t.step(400);
  return t.appDoc.querySelector('.is-cast .tvt-strip');
}

/* ── a pointer in the TV app: pointer mode, Back, the tip, a row's arrows and the screen's edges ── */

const pointing = (t) => t.appDoc.documentElement.classList.contains('tv-ptr');
const POINTER = {
  // The first move told of is only where the pointer is; a real move turns pointer mode on, an
  // arrow off; after it, a drift from where the pointer lay at the key is nothing, real travel is.
  async mode() {
    const t = await opened();
    const node = (id) => t.appDoc.getElementById(id);
    const was = t.focused();
    t.hover(node('h3'), 100, 500);
    const first = { on: pointing(t), focused: t.focused(), was };
    t.hover(node('h2'), 400, 500);
    const moved = { on: pointing(t), focused: t.focused() };
    t.key(LEFT);
    await t.step(20);
    const keyed = { on: pointing(t), still: t.appDoc.documentElement.classList.contains('tv-still'), focused: t.focused() };
    t.hover(node('h3'), 405, 503);
    const drifted = { on: pointing(t), focused: t.focused() };
    t.hover(node('h3'), 430, 500);
    return { first, moved, keyed, drifted, again: { on: pointing(t), focused: t.focused() }, errors: t.errors };
  },
  // A film a phone started plays under a pointer at rest mid-screen; then it moves, is left, and a key is pressed.
  async film() {
    const t = await opened();
    const body = t.appDoc.body, hides = () => t.appDoc.documentElement.classList.contains('tv-still');
    const move = (x, y) => t.hover(body, x, y);
    move(900, 500);
    t.now = film();
    await t.step(1100);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(1000);
    const out = { app: t.up(), rests: hides() };
    // The browser tells of a move as something new lies under it, and as its bars go for full screen.
    move(900, 500);
    t.win.onresize();
    move(900, 600);
    out.untouched = hides();
    // Small steps add up to a move, though the browser tells of its place again between them.
    move(912, 600);
    move(912, 600);
    move(924, 600);
    out.moved = hides();
    await t.step(2900);
    out.soon = hides();
    await t.step(200);
    out.left = hides();
    move(1000, 600);
    out.again = hides();
    t.key(RIGHT);
    out.keyed = hides();
    return { ...out, errors: t.errors };
  },
  // A set moves its own pointer a little at each arrow; then arrows are pressed with it at rest.
  async arrowSteps() {
    const t = await opened();
    const hides = () => t.appDoc.documentElement.classList.contains('tv-still');
    const move = (x) => t.hover(t.appDoc.body, x, 500);
    move(900);
    t.key(RIGHT);
    move(912);
    t.key(RIGHT);
    move(924);
    const added = hides();
    t.key(RIGHT);
    move(936);
    t.key(RIGHT);
    t.key(RIGHT);
    move(948);
    return { added, rested: hides(), errors: t.errors };
  },
  // A pointer that shows is adjusted a little at a time, then only drifts, as far as a held remote does.
  async nudges() {
    const t = await opened();
    const hides = () => t.appDoc.documentElement.classList.contains('tv-still');
    const move = (x) => t.hover(t.appDoc.body, x, 500);
    move(900);
    move(930);
    for (const x of [944, 930, 944]) { await t.step(2000); move(x); }
    const adjusted = hides();
    for (const x of [934, 943, 935, 944]) { await t.step(1000); move(x); }
    const drifted = hides();
    move(958);
    return { adjusted, drifted, after: hides(), errors: t.errors };
  },
  // A set that gives one place on the screen for every move.
  async oneScreenPlace() {
    const t = await opened();
    const move = (x) => t.hover(t.appDoc.body, x, 500, { screenX: 5, screenY: 5 });
    move(900);
    move(940);
    return { hides: t.appDoc.documentElement.classList.contains('tv-still'), errors: t.errors };
  },
  // The browser's bars go with no move to tell of it: the next drift is a bar's height from the last.
  async bars(key) {
    const t = await opened();
    const hides = () => t.appDoc.documentElement.classList.contains('tv-still');
    const move = (x, y) => t.hover(t.appDoc.body, x, y);
    move(900, 500);
    t.win.onresize();
    if (key) t.key(RIGHT);
    move(901, 400);
    const drifted = hides();
    move(940, 400);
    return { drifted, moved: hides(), errors: t.errors };
  },
  // Back is hidden from a pointer on the first level, where it would ask to leave; a click on it goes back.
  async back() {
    const t = await opened();
    const bar = () => t.appDoc.getElementById('tva-bar').className;
    const home = bar();
    t.appDoc.getElementById('h2').click();
    await t.step(300);
    const pushed = { top: t.top(), bar: bar() };
    t.appDoc.getElementById('tva-back').click();
    await t.step(300);
    return { home, pushed, back: { top: t.top(), bar: bar() }, errors: t.errors };
  },
  // The tip comes on the first real move, in words for the TV where its browser says which; once.
  async tip(agent) {
    const t = app();
    if (agent) t.win.navigator = { userAgent: agent };
    t.run();
    await t.step(50);
    const tip = () => t.appDoc.querySelectorAll('.tvx-tip').map((n) => [n.className, n.textContent]);
    const body = t.appDoc.body;
    t.hover(body, 10, 500);
    const before = tip();
    t.hover(body, 40, 500);
    const shown = tip();
    t.appDoc.querySelector('.tvx-tip-x').click();
    await t.step(300);
    const dismissed = tip();
    t.key(LEFT);
    await t.step(20);
    t.hover(body, 100, 500);
    t.hover(body, 140, 500);
    return { before, shown, dismissed, again: tip(), kept: t.store['mm-tv-tip'] };
  },
  // The tip goes with a click anywhere, with the app going under a film, and does not come in a film.
  async tipGoes(how) {
    const t = await opened();
    const tips = () => t.appDoc.querySelectorAll('.tvx-tip').length;
    t.hover(t.appDoc.body, 10, 500);
    t.hover(t.appDoc.body, 40, 500);
    const shown = tips();
    if (how === 'click' || how === 'early') {
      if (how === 'click') await t.step(3100);
      (t.win.document.on.mousedown || []).forEach((fn) => fn({ target: t.appDoc.getElementById('h3') }));
    } else if (how === 'toast') {
      t.win.TV.toast('Added to your list');
    } else if (how === 'film') {
      t.now = film();
      await t.step(1500);
    } else {
      await t.step(3100);
      t.appDoc.getElementById('h2').click();
    }
    await t.step(300);
    return { shown, left: tips(), errors: t.errors };
  },
  // An arrow key puts the tip away.
  async tipKey() {
    const t = await opened();
    t.hover(t.appDoc.body, 10, 500);
    t.hover(t.appDoc.body, 40, 500);
    t.key(RIGHT);
    await t.step(300);
    return t.appDoc.querySelectorAll('.tvx-tip').length;
  },
  // A card a pointer moves over takes the focus and the row stays still; its arrows page it,
  // rested on or clicked, with pictures where it has paged to.
  async rows() {
    const t = await homeOpened();
    const films = t.find('.tvr')[2];
    const trk = films.querySelector('.tvr-trk');
    const cards = trk.children;
    const at = () => ({ x: trk.style.transform, sides: ['can-l', 'can-r'].filter((c) => films.classList.contains(c)) });
    const start = at();
    t.hover(cards[3], 900, 600);
    t.hover(cards[2], 700, 600);
    const hovered = { focused: t.focusedRef(), ...at() };
    const right = films.querySelector('.tvr-pg-r');
    t.hover(right, 1900, 600);
    await t.step(300);
    const soon = at().x;
    await t.step(150);
    const rested = { ...at(), focused: t.focusedRef() };
    await t.step(700);
    const twice = { ...at(), lit: cards[14].querySelectorAll('.tvc-pic').length };
    t.hover(cards[13], 1000, 600);
    await t.step(1000);
    const off = { focused: t.focusedRef(), x: at().x };
    films.querySelector('.tvr-pg-l').click();
    return { start, hovered, soon, rested, twice, off, clicked: at(), errors: t.errors };
  },
  // A pointer held over a card cut at a row's end, in the stage's margin, for 30 s, lying still or
  // drifting a pixel or three as a motion remote does: what is under it is found from where the
  // cards lie at each moment, as a browser finds it, and each moment is told of as a browser's
  // mousemove after a layout change is; or drifting over what an arrow paged under it, or after
  // keys moved the focus. Home's row, a title's episodes, its season tabs and Search's results,
  // which lie from 700 across.
  async heldAtEdge(spec) {
    const [where, how] = spec.split(':');
    let t, track, at, from = 96;
    const shifted = () => -Number((track.style.transform.match(/-?[\d.]+/) || [0])[0]);
    if (where === 'home') {
      t = await homeOpened();
      track = t.find('.tvr')[2].querySelector('.tvr-trk');
      at = shifted;
    } else if (where === 'search') {
      const library = Array.from({ length: 12 }, (_, i) => aCard('T' + (i + 1)));
      t = await onSearch({ 'app/search?q=dun&only=library': { library, elsewhere: [] }, 'app/search?q=dun': { library, elsewhere: [] } });
      await t.input('dun');
      await t.step(1500);
      track = t.appDoc.querySelector('.tv-sr-track');
      at = shifted;
      from = 700;
    } else {
      const eps = [];
      for (let n = 1; n <= 14; n++) eps.push(EPISODE(n));
      const seasons = [];
      for (let n = 1; n <= 6; n++) seasons.push({ number: n, name: 'Season ' + n, episode_count: 14, key: 's' + n, selected: n === 1, watched: false, in_library: true, status: 'held', askable: false });
      t = await titled(SHOW({ episodes: eps, seasons, more_seasons: [] }), 'show-5');
      track = t.appDoc.querySelector(where === 'tabs' ? '.tvt-tabs' : '.is-eps .tvt-track');
      const [size, width] = where === 'tabs' ? [500, 460] : [446, 420];
      track.children.forEach((c, i) => Object.defineProperties(c, { offsetLeft: { value: i * size }, offsetWidth: { value: width } }));
      at = () => track.mmPager.x;
    }
    const cards = track.children;
    const step = where === 'home' ? 268 : 264;
    const left = (c) => (where === 'home' || where === 'search' ? cards.indexOf(c) * step : c.offsetLeft);
    const width = (c) => (where === 'home' || where === 'search' ? 240 : c.offsetWidth);
    // The stage's 96 px margin shows what lies past either end of a row.
    const hit = (x) => cards.find((c) => x - from + at() >= left(c) && x - from + at() < left(c) + width(c)) || track;
    t.win.document.elementFromPoint = (x) => hit(x);
    const focused = () => { const f = t.win.TV.focus.current(); return f && (f.mmCard ? f.mmCard.ref : f.textContent); };
    // Moved along by keys, so that cards are cut at both ends.
    t.win.TV.focus.to(cards[where === 'search' ? 4 : 2]);
    await t.step(1500);
    const start = at();
    // Paged, nearer the stage, as what slides under the pointer would otherwise sit across a gap.
    const end = how === 'paged' ? 1840 : 1880, start2 = where === 'search' ? 740 : 40;
    const cut = [hit(end) !== track, hit(start2) !== track];
    const held = async (x) => {
      t.hover(hit(600), 600, 300);
      t.hover(hit(x), x, 300);
      if (how === 'paged') {
        let holder = track;
        while (!holder.querySelector('.tvr-pg-r')) holder = holder.parentNode;
        holder.querySelector(x > 960 ? '.tvr-pg-r' : '.tvr-pg-l').click();
        await t.step(100);
      }
      if (how === 'keyed') {
        t.key(x > 960 ? LEFT : RIGHT);
        await t.step(100);
        t.key(x > 960 ? LEFT : RIGHT);
        await t.step(1500);
      }
      const was = focused(), seen = new Set([was]), xs = new Set([at()]);
      for (let i = 0; i < 300; i++) {
        const nx = how !== 'still' ? x + DRIFT[i % DRIFT.length] : x, ny = how !== 'still' ? 300 + DRIFT[(i + 3) % DRIFT.length] : 300;
        t.hover(hit(nx), nx, ny);
        seen.add(focused());
        xs.add(at());
        await t.step(100);
      }
      return { was, focus: [...seen], xs: [...xs] };
    };
    const right = await held(end);
    const leftEnd = await held(start2);
    return { start, cut, right, left: leftEnd, errors: t.errors };
  },
  // A pointer resting at the foot of a screen that scrolls, drifting all the while: it scrolls a
  // few times for the move that took it there, then no more.
  async edgeDrift() {
    const t = await opened({ script: "TV.screen.add('ticker', { draw: function (el) { rowOf(el, ['x1', 'x2']); }, scroll: function (dir) { log.push('scroll ' + dir); return true; } });" });
    t.win.TV.screen.push('ticker', {});
    await t.step(300);
    const body = t.appDoc.body;
    t.hover(body, 900, 500);
    t.hover(body, 900, 1070);
    for (let i = 0; i < 300; i++) { t.hover(body, 900 + DRIFT[i % DRIFT.length], 1070 + DRIFT[(i + 3) % DRIFT.length]); await t.step(100); }
    return { scrolls: t.log().filter((l) => /^scroll/.test(l)).length, errors: t.errors };
  },
  // A pointer resting on a long row's arrow, drifting all the while: it pages a few times, then no more.
  async arrowDrift() {
    const t = await homeOpened({ answer: { hero: cardOf('f1'), rows: [{ id: 'films', title: 'Films', items: cardsOf('f', 80), after: null }] } });
    const films = t.find('.tvr')[0];
    const trk = films.querySelector('.tvr-trk');
    const right = films.querySelector('.tvr-pg-r');
    t.hover(trk.children[2], 700, 600);
    t.hover(right, 1900, 600);
    const xs = new Set([trk.style.transform]);
    for (let i = 0; i < 300; i++) { t.hover(right, 1900 + DRIFT[i % DRIFT.length], 600 + DRIFT[(i + 3) % DRIFT.length]); await t.step(100); xs.add(trk.style.transform); }
    return { pages: xs.size - 1, errors: t.errors };
  },
  // Home under a pointer that drifts for eleven minutes, never pressed: it rests as if nobody were there.
  async homeDrift() {
    const t = await homeOpened();
    const body = t.appDoc.body;
    t.hover(body, 900, 500);
    t.hover(body, 900, 600);
    for (let i = 0; i < 660; i++) { t.hover(body, 900 + DRIFT[i % DRIFT.length], 600 + DRIFT[(i + 3) % DRIFT.length]); await t.step(1000); }
    return { resting: /tv-rest/.test(t.appDoc.documentElement.className), errors: t.errors };
  },
  // A pointer resting at the foot brings Home's next row up, and at the top takes it back, the focus where it was.
  async edges() {
    const t = await homeOpened();
    const deep = () => t.find('.tvh')[0].className;
    const body = t.appDoc.body;
    t.hover(body, 900, 1000);
    t.hover(body, 900, 1070);
    await t.step(300);
    const soon = deep();
    await t.step(150);
    const down = { deep: deep(), focused: t.focusedRef() };
    t.hover(body, 900, 500);
    await t.step(2000);
    const still = deep();
    t.hover(body, 900, 5);
    await t.step(450);
    return { soon, down, still, up: deep(), focused: t.focusedRef(), errors: t.errors };
  },
  // The cast row of a title, laid out as a TV would, under a pointer that never lies quite still:
  // it does not slide under the pointer, and its arrows page it as Home's rows do.
  async titleRow() {
    const t = await opened();
    const strip = await castTitle(t);
    const cards = strip.querySelector('.tvt-track').children;
    const focused = () => { const f = t.win.TV.focus.current(); return f && f.querySelector('.tvt-cap').textContent; };
    const at = () => ({ x: strip.querySelector('.tvt-slide').style.transform, sides: ['can-l', 'can-r'].filter((c) => strip.classList.contains(c)), focused: focused() });
    t.hover(cards[3], 900, 600);
    t.hover(cards[2], 700, 600);
    const hovered = at();
    const right = strip.querySelector('.tvr-pg-r');
    const drift = async (ms) => { for (let i = 0; i < ms / 100; i += 1) { t.hover(right, 1900 + (i % 2), 600); await t.step(100); } };
    await drift(500);
    const paged = at();
    await drift(2500);
    const end = { ...at(), lit: cards[19].querySelectorAll('img').length };
    strip.querySelector('.tvr-pg-l').click();
    return { hovered, paged, end, clicked: at(), errors: t.errors };
  },
  // A pointer resting at the foot of a screen that scrolls stops scrolling it once it has hidden.
  async edgeHides() {
    const t = await opened({ script: "TV.screen.add('ticker', { draw: function (el) { rowOf(el, ['x1', 'x2']); }, scroll: function (dir) { log.push('scroll ' + dir); return true; } });" });
    t.win.TV.screen.push('ticker', {});
    await t.step(300);
    const body = t.appDoc.body;
    t.hover(body, 900, 500);
    t.hover(body, 900, 1070);
    await t.step(2900);
    const shown = t.log().filter((l) => /^scroll/.test(l)).length;
    await t.step(6000);
    return { shown, later: t.log().filter((l) => /^scroll/.test(l)).length, hidden: t.appDoc.documentElement.classList.contains('tv-still') };
  },
  // Over a panel or dialog, a pointer resting at the foot moves nothing in it.
  async edgeLayer() {
    const t = await opened({ script: "window.menu = function () { var el = document.createElement('div'); rowOf(el, ['m1', 'm2', 'm3'], { vertical: true }); TV.layer(el, {}); };" });
    t.win.menu();
    await t.step(300);
    const before = t.focused();
    const body = t.appDoc.body;
    t.hover(body, 900, 500);
    t.hover(body, 900, 1070);
    await t.step(2500);
    return { before, after: t.focused(), errors: t.errors };
  },
  // Back pressed with the pointer resting on a row's arrow: the row behind the dialog Back opens
  // pages no further, even as the pointer drifts on that arrow, nor does a screen Back closed.
  async restBehind() {
    const t = await homeOpened();
    const films = t.find('.tvr')[2];
    const trk = films.querySelector('.tvr-trk');
    const right = films.querySelector('.tvr-pg-r');
    t.hover(trk.children[2], 700, 600);
    t.hover(right, 1900, 600);
    await t.step(450);
    const paged = trk.style.transform;
    t.key(BACK);
    await t.step(3000);
    const behind = trk.style.transform;
    t.hover(right, 1901, 600);
    await t.step(3000);
    return { paged, dialog: t.find('.tvx-dlg').length, behind, drifted: trk.style.transform, errors: t.errors };
  },
  // From a lower row, Back takes Home to its first row: a row rested on there pages no further.
  async restHomeBack() {
    const t = await homeOpened();
    t.key(DOWN);
    await t.step(50);
    t.key(DOWN);
    await t.step(50);
    const films = t.find('.tvr')[2];
    const trk = films.querySelector('.tvr-trk');
    const right = films.querySelector('.tvr-pg-r');
    t.hover(right, 1860, 600);
    t.hover(right, 1900, 600);
    await t.step(450);
    const paged = trk.style.transform;
    t.key(BACK);
    await t.step(3000);
    return { paged, deep: t.find('.tvh')[0].className, focused: t.focusedRef(), x: trk.style.transform, errors: t.errors };
  },
  async restPopped() {
    const t = await opened();
    const strip = await castTitle(t);
    const x = () => strip.querySelector('.tvt-slide').style.transform;
    const right = strip.querySelector('.tvr-pg-r');
    t.hover(right, 1860, 600);
    t.hover(right, 1900, 600);
    await t.step(450);
    const paged = x();
    t.key(BACK);
    await t.step(3000);
    return { paged, top: t.top(), x: x(), errors: t.errors };
  },
  // Home's rows laid out across the stage: a rest at the foot that takes the focused row out of
  // sight brings the focus to the row scrolled to, on the card nearest across; the next arrow goes on from there.
  async edgeFocus() {
    const t = await homeOpened({ answer: { hero: cardOf('c1'), rows: [
      { id: 'continue', title: 'Continue watching', items: [cardOf('c1', { progress: 0.4 }), cardOf('c2', { progress: 0.5 })], after: null },
      { id: 'films', title: 'Films', items: cardsOf('f', 30), after: null },
      { id: 'shows', title: 'Shows', items: cardsOf('s', 20), after: null },
    ] } });
    [[0, 420, 448], [1, 240, 268], [2, 240, 268]].forEach(([row, width, step]) => {
      t.cardsIn(row).forEach((card, i) => { card.box = { left: 96 + i * step, top: 0, width, height: 300 }; });
    });
    const body = t.appDoc.body;
    t.hover(t.cardsIn(0)[1], 670, 800);
    t.hover(t.cardsIn(0)[1], 700, 800);
    const before = t.focusedRef();
    t.hover(body, 900, 1070);
    await t.step(450);
    const rested = { deep: t.find('.tvh')[0].className, focused: t.focusedRef() };
    t.hover(body, 900, 500);
    await t.step(3500);
    t.key(RIGHT);
    await t.step(300);
    return { before, rested, keyed: { deep: t.find('.tvh')[0].className, focused: t.focusedRef() }, errors: t.errors };
  },
  // A dialog closed under a pointer gives the focus back to its card with no slide of its row or of Home.
  async dialogBack() {
    const t = await homeOpened();
    const films = t.find('.tvr')[2];
    const trk = films.querySelector('.tvr-trk');
    t.hover(trk.children[5], 870, 700);
    t.hover(trk.children[5], 900, 700);
    const before = { focused: t.focusedRef(), x: trk.style.transform, deep: t.find('.tvh')[0].className };
    t.win.TV.dialog({ title: 'Sure?', buttons: [{ label: 'Stay' }] });
    await t.step(50);
    t.find('.tvx-btn')[0].click();
    await t.step(300);
    return { before, after: { focused: t.focusedRef(), x: trk.style.transform, deep: t.find('.tvh')[0].className }, errors: t.errors };
  },
  // A pointer resting at the top of a screen with no scroll of its own walks the focus up to the
  // top bar, then stops trying, though it drifts a pixel at a time.
  async edgeStops() {
    const t = await opened();
    t.win.TV.screen.push('detail', { ref: 'r9' });
    await t.step(300);
    const focus = t.win.TV.focus;
    let tries = 0;
    const press = focus.press, move = focus.move;
    focus.press = (d) => { tries += 1; press(d); };
    focus.move = (d) => { tries += 1; move(d); };
    const body = t.appDoc.body;
    t.hover(body, 900, 500);
    for (let i = 0; i < 25; i += 1) { t.hover(body, 900 + (i % 2), 5); await t.step(100); }
    return { focused: t.focused(), tries, errors: t.errors };
  },
};
scenarios.appPointer = (name, arg) => POINTER[name](arg);

// Picked up after a restart that lost a change of its subtitles: the TV says so once the film plays,
// and once only, though it starts playing again.
scenarios.lostChange = async (kind = 'subtitles') => {
  const t = tv({ kept: 'old' });
  t.answers.poll = () => ready({ play: t.now });
  t.now = film({ unchanged: kind });
  const sk = t.node('sk');
  const written = [];
  let shown = '';
  Object.defineProperty(sk, 'innerHTML', { get: () => shown, set(v) { shown = v; written.push(v); } });
  t.run();
  await t.step(50);
  const before = shown;
  t.video.fire('loadedmetadata');
  t.video.fire('playing');
  await t.step(600);
  const said = shown;
  t.video.fire('playing');
  await t.step(600);
  return { before, shown: said, again: written.filter((w) => w.includes('changed')).length };
};

/* ── edges, and what each screen shows where something is missing ── */

Object.assign(APP, {
  // A direction held at a row's end: twenty presses nudge by 12 px once, not twenty times over.
  async nudgeHeld() {
    const t = await opened();
    t.win.getComputedStyle = (el) => ({ transform: el.style.transform || 'matrix(1.06, 0, 0, 1.06, 0, 0)', transitionDuration: '0.2s' });
    const look = () => t.appDoc.getElementById('h1').style.transform;
    for (let i = 0; i < 20; i++) { t.key(LEFT); await t.step(20); }
    const held = look();
    await t.step(200);
    return { held, after: look() };
  },
  // At a row's start, and past the last row, the focused item nudges that way and back, over its own
  // look; with no transition of its transform (reduced motion, `calm`: none at all, or `colour`: a
  // fade of its colour alone) it stays still.
  async nudge(calm) {
    const t = await opened();
    const moves = calm === 'colour' ? { transitionProperty: 'color', transitionDuration: '0.15s' }
      : { transitionProperty: 'transform, color', transitionDuration: calm ? '0s' : '0.2s, 0.2s' };
    t.win.getComputedStyle = () => Object.assign({ transform: 'matrix(1.06, 0, 0, 1.06, 0, 0)' }, moves);
    const look = (id) => t.appDoc.getElementById(id).style.transform;
    t.key(LEFT);
    await t.step(20);
    const left = { focused: t.focused(), look: look('h1') };
    await t.step(200);
    const after = look('h1');
    t.key(DOWN);
    await t.step(20);
    t.key(DOWN);
    await t.step(20);
    return { left, after, down: { focused: t.focused(), look: look('k1') }, errors: t.errors };
  },
  // A show of one season: no tab to choose it, its heading over the episodes, and Down from the
  // buttons lands on an episode.
  async titleOneSeason() {
    const one = SHOW().seasons.slice(0, 1);
    const t = await titled(SHOW({ seasons: one, season_count: 1 }), 'show-5');
    t.key(DOWN);
    await t.step(20);
    return { tabs: t.labels('.tvt-tab'), heading: t.labels('.is-eps .tvt-h'), focused: t.win.TV.focus.current().textContent };
  },
  // A season changed to while its episodes load: the words stand at the row's start, its arrows gone,
  // and the tabs page under a pointer as a row of cards does.
  async titleSeasonLoads() {
    const eps = [];
    for (let n = 1; n <= 10; n++) eps.push(EPISODE(n));
    const t = await titled(SHOW({ episodes: eps }), 'show-5');
    const doc = t.appDoc;
    const track = doc.querySelector('.is-eps .tvt-track');
    track.children.forEach((c, i) => Object.defineProperties(c, { offsetLeft: { value: i * 446 }, offsetWidth: { value: 420 } }));
    t.win.TV.focus.to(track.children[7]);
    const slid = track.mmPager.x;
    t.answers['app/title/show-5/season/2'] = slow({ ok: true, episodes: [EPISODE(1)] }, 5000);
    t.win.TV.focus.to(doc.querySelectorAll('.tvt-tab')[1]);
    await t.step(400);
    const strip = track.parentNode.parentNode;
    return {
      slid: slid > 0, loading: track.textContent, x: track.mmPager.x, look: track.parentNode.style.transform,
      arrows: /can-[lr]/.test(strip.className), tabArrows: doc.querySelectorAll('.is-tabs .tvr-pg').length,
    };
  },
  // The tabs paged by a pointer leave the season chosen; a click on one chooses it.
  async titleTabsPaged() {
    const t = await titled(SHOW(), 'show-5');
    const doc = t.appDoc;
    const tabs = doc.querySelectorAll('.tvt-tab');
    tabs.forEach((tab, i) => Object.defineProperties(tab, { offsetLeft: { value: i * 1000 }, offsetWidth: { value: 900 } }));
    const on = () => doc.querySelector('.tvt-tab.is-on').textContent;
    t.win.TV.focus.to(tabs[0]);
    await t.step(1000);
    const before = on();
    doc.querySelector('.is-tabs .tvr-pg-r').click();
    await t.step(1500);
    const paged = { on: on(), x: tabs[0].parentNode.mmPager.x, focused: t.win.TV.focus.current().textContent };
    t.hover(tabs[1], 500, 400);
    await t.step(1500);
    const hovered = on();
    tabs[1].click();
    await t.step(300);
    return { before, paged, hovered, clicked: on(), errors: t.errors };
  },
  // A show with no art: its backdrop and its episodes' stills stand in tinted by the show's title,
  // with the show glyph; a film's poster card by its own title.
  async titleNoArt() {
    const t = await titled(SHOW({ title: 'Harimogu Harry', backdrop_url: null, poster_url: null, episodes: [EPISODE(1)] }), 'show-5');
    const pic = (n) => [n.classList.contains('is-none'), n.getAttribute('data-tint'), n.getAttribute('data-tv') !== null];
    const art = pic(t.appDoc.querySelector('.tvt-art'));
    const blank = t.appDoc.querySelector('.tvt-head .tvt-blank');
    const poster = blank && pic(blank);
    const episodes = t.appDoc.querySelectorAll('.is-eps .tvt-pic').map(pic);
    t.answers['app/person/7'] = { ok: true, tmdb_configured: true, total: 1, person: { name: 'Ana Lund' },
      items: [{ ref: 'movie-9', title: 'Har Har Gange', kind: 'movie', poster_url: null, in_library: true }] };
    t.win.TV.screen.push('person', { id: 7, name: 'Ana Lund' });
    await t.step(400);
    return { art, poster, episodes, films: t.appDoc.querySelectorAll('.tvt-card.is-poster .tvt-pic').map(pic) };
  },
  // Episodes with no picture: the words in its place are not said again under it.
  async titleNoPicture() {
    const t = await titled(SHOW({ episodes: [EPISODE(1), EPISODE(2, { title: null }), EPISODE(3, { thumb_url: '/api/tv/device/img/1/e3?k=a' })] }), 'show-5');
    return t.appDoc.querySelectorAll('.is-eps .tvt-card').map((c) => ({
      none: c.querySelector('.tvt-pic').classList.contains('is-none'),
      lines: c.querySelectorAll('.tvt-cap, .tvt-sub').map((n) => [n.textContent, n.classList.contains('is-same')]),
    }));
  },
  // A title scrolled down to its cast: the page is deep, under one veil.
  async titleVeiled() {
    const t = await titled(MOVIE());
    Object.defineProperties(t.appDoc.querySelector('.is-cast'), { offsetTop: { value: 900 }, offsetHeight: { value: 300 } });
    t.win.TV.focus.to(t.appDoc.querySelector('.is-cast .tvt-card'));
    const screens = t.appDoc.querySelectorAll('.tv-scr');
    const top = screens[screens.length - 1];
    return { veils: top.querySelectorAll('.tvt-veil').length, deep: top.querySelector('.tvt-page').classList.contains('is-deep') };
  },
  // A person's age goes in brackets after the year they were born.
  async personBorn() {
    const t = await opened();
    t.answers['app/person/7'] = { ok: true, tmdb_configured: true, total: 0, person: { name: 'Ana Lund', job: 'Acting', birthday: '1958-02-01', age: 68 }, items: [] };
    t.win.TV.screen.push('person', { id: 7, name: 'Ana Lund' });
    await t.step(400);
    return t.appDoc.querySelectorAll('.tvt-meta').map((n) => n.textContent);
  },
});
Object.assign(PEOPLE, {
  // Settings' two columns: Down at the foot of one stays there, Left and Right cross to the row level
  // with the focus, and Up from the top of the right one goes to the top bar.
  async settingsColumns() {
    const t = peopleApp();
    t.answers.settings = { ok: true, auto_skip: true, reduce_loud: false };
    t.run();
    await t.step(50);
    t.win.TV.screen.push('settings');
    await t.step(300);
    const doc = t.appDoc;
    const named = (text) => doc.querySelectorAll('[data-f]').filter((n) => n.textContent.indexOf(text) === 0)[0];
    const place = (text, top) => { named(text).parentNode.box = { left: 0, top, width: 800, height: 90 }; };
    place('Switch person', 390); place('Skip intros', 588); place('Reduce loud', 716); place('Pair another', 468); place('Leave the app', 638);
    const now = () => { const f = t.win.TV.focus.current(); return f && f.textContent; };
    const go = async (k) => { t.key(k); await t.step(20); return now(); };
    t.win.TV.focus.to(named('Reduce loud'));
    const out = { down: await go(DOWN), right: await go(RIGHT), next: await go(RIGHT), end: await go(RIGHT), left: await go(LEFT), cross: await go(LEFT) };
    t.win.TV.focus.to(named('Pair another'));
    out.up = await go(UP);
    // Down from either of the right column's foot buttons goes to the left column's row below.
    t.win.TV.focus.to(named('Leave the app'));
    out.below = await go(DOWN);
    t.win.TV.focus.to(named('Unpair this'));
    out.belowUnpair = await go(DOWN);
    return out;
  },
  // Laid out as on a TV, Unpair's centre lies nearest the wide switch above it and the left column's
  // last row: coming into its row lands on Leave, and Left then Right comes back.
  async settingsSafe() {
    const t = peopleApp();
    t.answers.settings = { ok: true, auto_skip: true, reduce_loud: false, hdr_surround: true };
    t.run();
    await t.step(50);
    t.win.TV.screen.push('settings');
    await t.step(300);
    const doc = t.appDoc;
    const named = (text) => doc.querySelectorAll('[data-f]').filter((n) => n.textContent.indexOf(text) === 0)[0];
    const box = (text, left, top, width) => { const n = named(text); n.parentNode.box = { left, top, width: 800, height: 90 }; n.box = { left, top, width, height: 76 }; };
    box('Switch person', 100, 390, 300); box('Skip intros', 100, 588, 800); box('Reduce loud', 100, 716, 800);
    box('Pair another', 1000, 468, 400); box('HDR and surround', 1000, 655, 800); box('Leave the app', 1000, 716, 300); box('Unpair this', 1320, 716, 330);
    const now = () => { const f = t.win.TV.focus.current(); return f && f.textContent; };
    const go = async (k) => { t.key(k); await t.step(20); return now(); };
    t.win.TV.focus.to(named('HDR and surround'));
    const down = await go(DOWN);
    t.win.TV.focus.to(named('Reduce loud'));
    const right = await go(RIGHT);
    const back = await go(LEFT);
    t.win.TV.focus.to(named('HDR and surround'));
    const left = await go(LEFT);
    const again = await go(RIGHT);
    return { down, right, back, left, again };
  },
  // Cold, with two people: Up on the picker leaves the focus on the faces, and the top bar's tabs
  // and avatar wait; OK picks the face.
  async whoAlone() {
    const t = peopleApp({ store: { 'mm-tv-who': '2' } }).run();
    await t.step(50);
    t.key(UP);
    await t.step(20);
    const up = { focused: t.win.TV.focus.current().textContent, bar: t.appDoc.getElementById('tva-bar').className };
    t.key(OK);
    await t.step(50);
    return { up, top: t.top(), chose: (t.last('viewer') || {}).body || null, bar: t.appDoc.getElementById('tva-bar').className };
  },
});
Object.assign(HOME, {
  // A card with no poster, or one that fails to load: the title stands in its place, and its caption goes.
  async noPicture() {
    const answer = HOME_ROWS();
    answer.rows[4].items[0].poster = null;
    const t = await homeOpened({ answer });
    const [bare, broken, whole] = t.cardsIn(2);
    broken.querySelector('img').onerror();
    return [bare, broken, whole].map((c) => c.querySelector('.tvc-pic').classList.contains('is-none'));
  },
});
Object.assign(HOME, {
  // Cards with no art, or whose picture fails: their box takes the tint of their title, and a show's
  // the show glyph; a card whose picture loads is tinted too, for the day it fails.
  async noArt() {
    const answer = { rows: [{ id: 'films', title: 'Films', after: null, items: [
      cardOf('f1', { title: 'Har Har Gange', poster: null }),
      cardOf('f2', { title: 'Harry', kind: 'show', poster: null }),
      cardOf('f3', { title: 'Brightwater' }),
      cardOf('f4', { title: 'Har Har Gange' }),
    ] }] };
    const t = await homeOpened({ answer });
    const cards = t.cardsIn(0);
    cards[3].querySelector('img').onerror();
    return cards.slice(0, 4).map((c) => {
      const pic = c.querySelector('.tvc-pic');
      return [pic.classList.contains('is-none'), pic.getAttribute('data-tint'), pic.getAttribute('data-tv') !== null];
    });
  },
  // A hero with neither backdrop nor poster, or whose pictures both fail, is a wash in its title's
  // tint with a stand-in where the poster goes; one with a picture has none.
  async heroNoArt() {
    const answer = { rows: [{ id: 'films', title: 'Films', after: null, items: [
      cardOf('f1', { title: 'Harimogu Harry', kind: 'show', poster: null, backdrop: null }),
      cardOf('f2', { title: 'Brightwater', backdrop: '/art/f2', poster: '/img/f2' }),
      cardOf('f3', { title: 'Har Har Gange', backdrop: '/art/f3', poster: '/img/f3' }),
    ] }] };
    const t = await homeOpened({ answer });
    await t.step(400);
    const top = () => {
      const layer = t.find('.tvh-art').filter((n) => !/is-old/.test(n.className)).pop();
      const blank = layer.querySelector('.tvh-blank');
      return { tint: layer.getAttribute('data-noart') !== null ? layer.getAttribute('data-tint') : null,
        blank: blank ? [blank.getAttribute('data-tint'), blank.getAttribute('data-tv') !== null] : null };
    };
    const bare = top();
    t.key(RIGHT);
    await t.step(400);
    const pictured = top();
    t.key(RIGHT);
    await t.step(400);
    t.find('.tvh-back').pop().onerror();
    t.find('.tvh-poster').filter((n) => n.tagName === 'IMG').pop().onerror();
    await t.step(400);
    return { bare, pictured, broken: top() };
  },
});
Object.assign(SEARCH, {
  // A result with no poster, or one that fails to load: the title stands in its place alone.
  async noPicture() {
    const t = await onSearch({ 'app/search?q=dune&only=library': { library: [], elsewhere: [] },
      'app/search?q=dune': { library: [], elsewhere: [aCard('Dune', { poster: null }), aCard('Dune Two', { kind: 'show' }), aCard('Dune Three')] } });
    t.key(OK);
    await t.step(20);
    await t.input('dune');
    t.press(OK, { target: t.field() });
    await t.step(600);
    const cards = t.appDoc.querySelectorAll('.tv-sc');
    cards[1].querySelector('img').onerror();
    const pic = (c) => c.querySelector('.tv-sc-pic');
    return cards.map((c) => [pic(c).classList.contains('is-none'), pic(c).getAttribute('data-tint') !== null, pic(c).getAttribute('data-tv') !== null]);
  },
});
Object.assign(scenarios, {
  // Silent until a key, then the phone says unmute (the note goes), and a next film that starts silent says it again.
  async hushedNotes() {
    const t = tv({ kept: 'old' });
    t.video.refuse = 'sound';
    t.answers.poll = () => ready({ play: film() });
    t.run();
    await t.step(2500);
    const shown = () => t.node('sk').className;
    const first = shown();
    // Another note took the place and faded, leaving the film silent with nothing said.
    t.node('sk').className = 'sk';
    // A browser answers play() with a promise.
    const plain = t.video.play;
    t.video.play = function () { return plain.call(this) || Promise.resolve(); };
    t.answers.poll = () => ready({ play: film({ play_id: 'p2', url: '/api/cast/u/index.m3u8' }) });
    await t.step(2500);
    await t.step(1500);
    const next = { note: shown(), text: t.node('sk').innerHTML.replace(/<[^>]+>/g, '') };
    t.answers.poll = () => ready({ play: film({ play_id: 'p2', url: '/api/cast/u/index.m3u8' }), commands: [{ id: 21, kind: 'mute', muted: false }] });
    await t.step(1500);
    const afterMute = { muted: t.video.muted, note: shown() };
    return { first, next, afterMute };
  },
  // A browser that starts a film only silent before a key: it plays so, says how to have sound, and
  // the next key brings it back as it does its own work.
  async soundAtKey() {
    const t = tv({ kept: 'old' });
    t.video.refuse = 'sound';
    t.answers.poll = () => ready({ play: film() });
    t.run();
    await t.step(2500);
    const before = { muted: t.video.muted, state: t.last('poll').body.report.state, note: t.node('sk').innerHTML.replace(/<[^>]+>/g, ''), said: t.says() };
    t.video.refuse = false;
    t.key(RIGHT);
    await t.step(50);
    return { before, muted: t.video.muted, note: t.node('sk').className };
  },
  // Steps back or on pressed in a run, or held, grow; one after a pause is 10 s again.
  async strides() {
    const t = await playing({ duration_s: 9000, start_s: 4000 });
    t.video.duration = 9000;
    // How far each press moved where the film goes, as the bubble adds up the run.
    const steps = async (n, press) => {
      const out = [];
      let sum = 0;
      for (let i = 0; i < n; i++) {
        press(i);
        const now = runOf(t);
        out.push(now - (i ? sum : 0));
        sum = now;
        await t.step(100);
      }
      return out;
    };
    const run = await steps(9, () => t.key(417));
    await t.step(1500);
    const again = await steps(1, () => t.key(417));
    await t.step(1500);
    // OK held on Back 10, the first button.
    for (let i = 0; i < 6; i++) t.key(LEFT);
    await t.step(1500);
    const held = await steps(4, (i) => t.win.document.onkeydown({ keyCode: OK, repeat: i > 0, preventDefault() {} }));
    return { run, again, held };
  },
});

// A TV whose own player plays HLS, H.264 up to level 4.2 and HEVC in MP4, and nothing else.
const HEVC_TV = (type) => (/mpegurl/i.test(type) || /"(avc1\.64002A|hvc1\.1\.6\.L120\.90)"/.test(type) && /^video\/mp4/.test(type) ? 'probably' : '');

// One that also plays HEVC Main 10, as LG's webOS does.
const MAIN10_TV = (type) => (/"hvc1\.2\.4\.L120\.90"/.test(type) && /^video\/mp4/.test(type) ? 'probably' : HEVC_TV(type));

async function copied(more = {}, store = {}, opts = {}) {
  const t = tv({ kept: 'old', can: HEVC_TV, ...opts });
  Object.assign(t.store, store);
  t.answers.poll = () => ready({ play: t.now });
  t.answers.ask = { ok: true };
  t.now = film({ copied: 'hevc-mp4', ...more });
  t.run();
  await t.step(50);
  return t;
}
const asks = (t) => t.paths('ask').map((c) => c.body);

const DAY = 24 * 3600 * 1000;
scenarios.copies = async (name, arg, more) => ({
  // A TV that plays through hls.js, whose MediaSource takes HEVC in MP4: before hls.js has come,
  // and once hls.js of `version` has.
  async hlsHevc(version) {
    const t = tv({ kept: 'old', can: () => '' });
    t.win.MediaSource = { isTypeSupported: (type) => /^video\/mp4; codecs="(avc1\.|hvc1\.1\.6\.L120\.90)/.test(type) };
    t.answers.poll = () => ready({ play: null });
    t.run();
    await t.step(50);
    const before = toldLast(t).hevc_ts;
    t.win.Hls = { version };
    await t.step(5000);
    return { before, after: toldLast(t).hevc_ts };
  },
  async told() {
    const t = await copied({}, { 'mm-tv-failed': 'h264-4k@' + (1e12 - DAY) + ' hevc@' + (1e12 - 8 * DAY) });
    return t.paths('poll')[0].body.decodes;
  },
  // What it says of HDR: a browser that knows the query (`sdr`, `hdr`), or one too old for it, of
  // Main 10 or not (`old`, `old8`); then the HDR copy it was given does not decode.
  async hdr(how) {
    const known = { sdr: '(dynamic-range: standard)', hdr: '(dynamic-range: high)' }[how];
    const t = await copied({ copied: 'hevc-10-hdr-mp4' }, {}, {
      can: how === 'old8' ? HEVC_TV : MAIN10_TV,
      media: (query) => query === known || (how === 'hdr' && query === '(dynamic-range: standard)'),
    });
    const told = t.paths('poll')[0].body.decodes.hdr;
    t.video.error = { code: 3 };
    t.video.fire('error');
    await t.step(1500);
    return { told, failed: asks(t).map((a) => a.decodes.failed) };
  },
  // The video errors before it has shown anything: of decoding (3), or of the network (2).
  async error(code, when) {
    const t = await copied();
    if (when === 'described') t.video.fire('loadedmetadata');
    t.video.error = { code: Number(code) };
    t.video.fire('error');
    await t.step(1500);
    const first = asks(t);
    t.video.fire('error');
    await t.step(1500);
    return { first, kept: t.store['mm-tv-failed'] || null, after: asks(t).length, failed: toldLast(t).failed };
  },
  // Its sound plays on, with no picture; or a picture, which clears the sort kept as failing.
  async noPicture(what) {
    const t = await copied(what === 'converted' ? { copied: null } : {}, { 'mm-tv-failed': 'hevc-mp4@' + (1e12 - DAY) });
    t.video.fire('playing');
    if (what === 'picture') t.video.videoWidth = 1920;
    await t.step(12000);
    return { asks: asks(t), kept: t.store['mm-tv-failed'] || '' };
  },
  // A browser that says it decodes Dolby sound: natively (`own`), or through hls.js (`hls`).
  async sound(how) {
    const dolby = (type) => (/^audio\/mp4; codecs="(ec-3|ac-3)"$/.test(type) ? 'probably' : HEVC_TV(type));
    const t = await copied({}, {}, { can: how === 'none' ? HEVC_TV : dolby });
    const told = t.paths('poll')[0].body.decodes;
    return { ac3: told.ac3, eac3: told.eac3, eac3_fmp4: told.eac3_fmp4 };
  },
  // A TV whose browser decodes Dolby sound, whose settings turn HDR and surround `on` or off.
  async switched(on) {
    const dolby = (type) => (/^audio\/mp4; codecs="(ec-3|ac-3)"$/.test(type) ? 'probably' : HEVC_TV(type));
    const t = tv({ kept: 'old', can: dolby, media: (query) => query === '(dynamic-range: high)' });
    t.answers.poll = () => ready({ hdr_surround: on === 'on' });
    t.run();
    await t.step(3000);
    const told = t.paths('poll').map((c) => c.body.decodes).filter(Boolean);
    const last = told[told.length - 1];
    return { first: told[0].eac3, hdr: last.hdr, ac3: last.ac3, eac3: last.eac3, eac3_fmp4: last.eac3_fmp4 };
  },
  // A Dolby copy plays its picture, and its sound decodes `bytes` (none: a browser with no count).
  // `proven`: this TV's count was seen rising on an earlier play. `old`: it was kept as proven, and
  // its sound kept as stereo, by a version that took sound converted to AAC for proof.
  async silent(bytes, proven) {
    const dolby = (type) => (/^audio\/mp4; codecs="(ec-3|ac-3)"$/.test(type) ? 'probably' : HEVC_TV(type));
    const kept = { proven: { 'mm-tv-counts2': '1' }, old: { 'mm-tv-counts': '1', 'mm-tv-failed': 'surround@' + (1e12 - DAY) + ' hevc@' + (1e12 - DAY) } };
    const t = await copied({}, kept[proven] || {}, { can: dolby });
    if (bytes !== 'none') t.video.webkitAudioDecodedByteCount = Number(bytes);
    t.video.videoWidth = 1920;
    t.video.fire('playing');
    await t.step(12000);
    const first = asks(t);
    // The stream restarted in stereo loads again, and goes on as silent.
    t.video.fire('playing');
    await t.step(12000);
    return { first, after: asks(t).length, kept: t.store['mm-tv-failed'] || null, counts: t.store['mm-tv-counts2'] || null, oldCounts: t.store['mm-tv-counts'] || null, told: toldLast(t), firstTold: t.paths('poll')[0].body.decodes };
  },
  // A count seen rising on a play of `channels` channels of sound: does this TV keep it as proven?
  // `sent`: the codec the server says it sends as the file holds it; 'old' leaves it unsaid.
  async counted(channels, sent = 'eac3') {
    const dolby = (type) => (/^audio\/mp4; codecs="(ec-3|ac-3)"$/.test(type) ? 'probably' : HEVC_TV(type));
    const more = { audio_tracks: [{ id: '1', label: 'English', language: 'en', channels: Number(channels), selected: true }] };
    if (sent !== 'old') more.sound_copied = sent === 'none' ? null : sent;
    const t = await copied(more, {}, { can: dolby });
    t.video.webkitAudioDecodedByteCount = 4096;
    t.video.videoWidth = 1920;
    t.video.fire('playing');
    await t.step(12000);
    return { counts: t.store['mm-tv-counts2'] || null };
  },
  // Segments come and nothing plays, as where the browser waits for a key: no fault of the sort.
  async buffered() {
    const t = await copied();
    t.video.stuck = true;
    t.video.buffered = { length: 1, end: () => 200 };
    await t.step(12000);
    return { asks: asks(t), kept: t.store['mm-tv-failed'] || null };
  },
  // Which polls tell what the TV decodes: from the start, after a failed poll, after a restart
  // of mediaman, and after a sort fails here.
  async once() {
    const t = await copied({ copied: null }, {}, { kept: 'tok' });
    const told = async (ms, from = t.paths('poll').length) => { await t.step(ms); return t.paths('poll').slice(from).map((c) => Boolean(c.body.decodes)); };
    const start = await told(3000, 0);
    t.answers.poll = [502, { ok: false }];
    await t.step(1500);
    t.answers.poll = () => ready({ play: t.now, boot: t.boot });
    const failed = await told(3000);
    t.boot = 'b';
    const restarted = await told(3000);
    t.now = film({ copied: 'hevc-mp4', play_id: 'p2' });
    await t.step(1500);
    t.video.error = { code: 3 };
    t.video.fire('error');
    const sort = await told(3000);
    return { start, failed, restarted, sort, last: t.paths('poll').filter((c) => c.body.decodes).pop().body.decodes.failed };
  },
  // Original was picked for this TV: the poll says to forget a sort (`sort`) or every sort.
  async forget(how) {
    const t = await copied({}, { 'mm-tv-failed': 'hevc-mp4@' + (1e12 - DAY) + ' h264@' + (1e12 - DAY) });
    const before = toldLast(t).failed;
    t.answers.poll = () => ready({ play: t.now, forget_failed: how === 'sort' ? 'hevc-mp4' : true });
    await t.step(1500);
    t.answers.poll = () => ready({ play: t.now });
    const polled = t.paths('poll').length;
    await t.step(3500);
    const after = t.paths('poll').slice(polled).map((c) => [c.body.decodes ? c.body.decodes.failed : null, Boolean(c.body.forgot)]);
    return { before, after, kept: t.store['mm-tv-failed'] || null };
  },
  // An original that stalls again and again plays converted, for this play alone.
  async stalls() {
    const t = await copied();
    t.video.videoWidth = 1920;
    t.video.fire('playing');
    await t.step(3000);
    for (let i = 0; i < 3; i += 1) {
      t.video.stuck = true;
      await t.step(2500);
      t.video.stuck = false;
      await t.step(1500);
    }
    return { asks: asks(t), kept: t.store['mm-tv-failed'] || null };
  },
  // Waits that follow a seek, or that come a long play apart, are not stalls of the original.
  async stallsNotCounted(how) {
    const t = await copied();
    t.video.videoWidth = 1920;
    t.video.fire('playing');
    await t.step(3000);
    for (let i = 0; i < 3; i += 1) {
      if (how === 'seeks') t.video.time += 30;
      t.video.stuck = true;
      await t.step(2500);
      t.video.stuck = false;
      await t.step(how === 'apart' ? 70000 : 1500);
    }
    return { asks: asks(t) };
  },
  // What a play says as it plays converted: by the server (`why`), or of a hand-picked quality.
  async said(how) {
    const t = await copied(how.startsWith('why:') ? { copied: null, quality: 'original', original_why: how.slice(4) } : how === 'hand' ? { copied: null, quality: '1080p', original_why: 'browser_cannot_play' } : how === 'original' ? { copied: 'hevc-mp4' } : { copied: null, quality: 'original', original_why: 'start_failed', played_quality: how === 'named' ? '720p-3000' : undefined });
    t.video.videoWidth = 1920;
    t.video.fire('playing');
    await t.step(1000);
    const sk = t.node('sk');
    return { shown: sk.className === 'sk on', text: sk.innerHTML.replace(/<[^>]+>/g, '') };
  },
  // An original that fails to decode here is asked for again, and the server answers with a new
  // play, converted, that it knows did not play (`same`: the same play, kept by an older server).
  async fellBack(id) {
    const t = await copied({ copied: 'hevc-mp4', quality: 'original' });
    t.video.fire('loadedmetadata');
    t.video.error = { code: 3 };
    t.video.fire('error');
    await t.step(1500);
    const asked = asks(t).map((a) => a.what);
    t.video.error = null;
    t.now = film({ play_id: id === 'same' ? 'p1' : 'p2', state: 'loading', copied: null, quality: 'original', original_why: 'browser_cannot_play', original_failed: 'hevc-mp4', played_quality: '1080p-8000' });
    await t.step(3000);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(1500);
    const sk = t.node('sk');
    return { asked, shown: sk.className === 'sk on', text: sk.innerHTML.replace(/<[^>]+>/g, '') };
  },
  // After the converted play that took the place of an original that failed here (`copy`), or
  // that the server failed to start (`start`), a later play of the same title (an audio change, a
  // resume) comes converted too, with the server's answer as before.
  async fellBackLater(how) {
    const start = how === 'start';
    const t = await copied(start ? { copied: null, quality: 'original', original_why: 'start_failed', played_quality: '1080p-8000' } : { copied: 'hevc-mp4', quality: 'original' });
    if (!start) {
      t.video.fire('loadedmetadata');
      t.video.error = { code: 3 };
      t.video.fire('error');
      await t.step(1500);
      t.video.error = null;
    }
    const converted = start
      ? { state: 'loading', copied: null, quality: 'original', original_why: 'start_failed', played_quality: '1080p-8000' }
      : { state: 'loading', copied: null, quality: 'original', original_why: 'browser_cannot_play', original_failed: 'hevc-mp4', played_quality: '1080p-8000' };
    const plays = async (id) => {
      if (id) t.now = film(Object.assign({ play_id: id }, converted));
      await t.step(3000);
      t.video.fire('loadedmetadata');
      t.video.fire('playing');
      await t.step(1500);
      return t.node('sk').className === 'sk on';
    };
    const first = await plays(start ? null : 'p2');
    await t.step(30000);
    const gone = t.node('sk').className !== 'sk on';
    return { first, gone, later: await plays('p3') };
  },
  // Two titles the server failed to start, played in turn: each says so on its first play only.
  async startFailedInTurn() {
    const failed = { copied: null, quality: 'original', original_why: 'start_failed', played_quality: '1080p-8000' };
    const t = await copied({ ...failed, rating_key: 'a' });
    const plays = async (more) => {
      if (more) t.now = film({ ...failed, ...more });
      await t.step(3000);
      t.video.fire('loadedmetadata');
      t.video.fire('playing');
      await t.step(1500);
      const shown = t.node('sk').className === 'sk on';
      await t.step(30000);
      return shown;
    };
    return [await plays(null), await plays({ play_id: 'p2', rating_key: 'b' }), await plays({ play_id: 'p3', rating_key: 'a' })];
  },
  // The converted play that answers an original's failure errors before it starts, and the play
  // asked for in its place is the one that plays.
  async fellBackRetried() {
    const t = await copied({ copied: 'hevc-mp4', quality: 'original' });
    t.video.fire('loadedmetadata');
    t.video.error = { code: 3 };
    t.video.fire('error');
    await t.step(1500);
    const converted = { state: 'loading', copied: null, quality: 'original', original_why: 'browser_cannot_play', original_failed: 'hevc-mp4', played_quality: '1080p-8000' };
    t.video.stuck = true;
    t.now = film(Object.assign({ play_id: 'p2' }, converted));
    await t.step(3000);
    t.video.fire('error');
    await t.step(1500);
    t.video.error = null;
    t.now = film(Object.assign({ play_id: 'p3' }, converted));
    await t.step(3000);
    t.video.stuck = false;
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(1500);
    const sk = t.node('sk');
    return { shown: sk.className === 'sk on', text: sk.innerHTML.replace(/<[^>]+>/g, '') };
  },
  // A converted play that errors is loaded again, as before.
  async convertedError() {
    const t = await copied({ copied: null });
    t.video.error = { code: 3 };
    t.video.fire('error');
    await t.step(1500);
    return { asks: asks(t), kept: t.store['mm-tv-failed'] || null };
  },
})[name](arg, more);

/* ── a play's recoveries: Plex out of reach, an ask that outlasts the proxy, a stream started at
   its place, one starved mid-play, a slow seek, hls.js fetched ahead, a restart picked up by the
   server (test_tv_playback_js.py) ── */

const FAST_FORWARD = 417;
const PLAYBACK = {
  // Plex can't be reached: the TV asks again by itself, further apart each time, for about three
  // minutes, each try failing as a new play. `how` 'key': someone presses a key after the first try;
  // 'other': then another title is started from a phone, and Plex is still out of reach; 'phone':
  // the other title comes while a try is waiting for its answer.
  async unreachable(how) {
    const t = await playing();
    const from = t.win.Date.now();
    const times = [];
    let n = 1;
    t.answers.ask = () => {
      times.push(Math.round((t.win.Date.now() - from) / 1000));
      n += 1;
      // 'phone': the first try is still waiting for its answer when another title is started.
      if (!(how === 'phone' && n === 2)) t.now = film({ play_id: 'p' + n, rating_key: t.now.rating_key, state: 'failed', error: 'unreachable', url: null });
      return [502, { ok: false, error: 'unreachable' }];
    };
    t.now = film({ state: 'failed', error: 'unreachable', url: null });
    await t.step(3000);
    const trying = t.says();
    if (how === 'key' || how === 'other') {
      await t.step(5000);
      t.key(LEFT);
    }
    if (how === 'phone') {
      await t.step(3000);
      t.now = film({ play_id: 'q1', rating_key: '777', title: 'Low Tide', state: 'failed', error: 'unreachable', url: null });
    }
    if (how === 'other') {
      await t.step(10000);
      t.now = film({ play_id: 'q1', rating_key: '777', title: 'Low Tide', state: 'failed', error: 'unreachable', url: null });
    }
    await t.step(240000);
    return { trying, times, asks: t.paths('ask').map((c) => c.body.what), then: t.says() };
  },
  // The last try asked by itself, as the server would: it answers the ask after 100 ms, Plex out of
  // reach with 502 and a start that never came with 200, the new play made as it answers; a poll
  // takes a second. What it says as the ask waits, once it is answered, and once its play has come.
  // `how` 'none': the last ask is answered 502 with no new play made; 'silent': it is never answered.
  // Then what it says 90 s after that ask, and how long after it the card gave up.
  async lastTry(error, how) {
    const t = await playing();
    const last = error === 'unreachable' ? 6 : 3;
    let n = 1;
    const failed = () => film({ play_id: 'p' + n, rating_key: t.now.rating_key, state: 'failed', error, url: null });
    t.answers.poll = () => [200, ready({ play: t.now }), undefined, 1000];
    t.answers.ask = () => {
      n += 1;
      if (how && n > last) return how === 'none' ? [502, { ok: false, error: 'unreachable' }, undefined, 100] : undefined;
      t.win.setTimeout(() => { t.now = failed(); }, 100);
      return [error === 'unreachable' ? 502 : 200, error === 'unreachable' ? { ok: false, error } : { ok: true }, undefined, 100];
    };
    t.now = film({ state: 'failed', error, url: null });
    while (t.paths('ask').length < last) await t.step(50);
    if (how) {
      const from = t.win.Date.now();
      let at90 = '';
      while (!/Try again in a moment/.test(t.says()) && t.win.Date.now() - from < 150000) {
        await t.step(250);
        if (!at90 && t.win.Date.now() - from >= 90000) at90 = t.says();
      }
      return { asks: t.paths('ask').length, at90, gaveUp: (t.win.Date.now() - from) / 1000, then: t.says() };
    }
    await t.step(50);
    const asking = t.says();
    await t.step(200);
    const answered = t.says();
    await t.step(5000);
    return { asks: t.paths('ask').length, asking, answered, then: t.says() };
  },
  // Try again asked, and no answer comes: given up on before a proxy's 100 s would cut it.
  async askUnanswered() {
    const t = await playing();
    t.now = film({ state: 'failed', error: 'tv', url: null });
    await t.step(1000);
    t.key(OK);
    await t.step(90000);
    const waiting = t.says();
    await t.step(6000);
    return { asked: t.paths('ask').map((c) => c.body.what), waiting, then: t.says() };
  },
  // A film to go on from 1200 s: the place is given before the browser fetches anything, natively
  // or as hls.js's start; and again as its stream is loaded anew after an error.
  async startsAtPlace(how) {
    const hlsOnly = how === 'hls';
    const t = tv({ kept: 'old', can: hlsOnly ? (type) => (/mpegurl/i.test(type) ? '' : 'probably') : null });
    const made = [];
    if (hlsOnly) {
      class Hls { constructor(config) { made.push(config); } on() {} loadSource() {} attachMedia() {} destroy() {} }
      Hls.Events = { ERROR: 'error', MANIFEST_PARSED: 'parsed' };
      Hls.ErrorTypes = { MEDIA_ERROR: 'media', NETWORK_ERROR: 'network' };
      t.win.Hls = Hls;
      t.win.MediaSource = { isTypeSupported: () => true };
    }
    t.answers.poll = () => ready({ play: t.now });
    t.now = film({ start_s: 1200 });
    t.run();
    await t.step(50);
    const first = { src: t.video.attrs.src || null, sets: t.video.sets.slice(), start: made.map((c) => c.startPosition) };
    if (hlsOnly) return { first };
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(3000);
    const place = t.video.time;
    t.video.sets.length = 0;
    t.video.error = { code: 2 };
    t.video.fire('error');
    await t.step(1100);
    return { first, again: t.video.sets.map((s) => Math.round(s - place)), src: t.video.attrs.src || null };
  },
  // A native stream that freezes mid-play with nothing more in hand (`held` 'none') is loaded anew,
  // the same ticket at the same place, well before it is given up on; one with more in hand ('ahead')
  // is not, nor one still seeking into what Plex has not made yet ('seeking').
  async starvedReload(held) {
    const t = await playing({ start_s: 300 }, 3000);
    const loads = [];
    const load = t.video.load;
    t.video.load = function () { if (this.attrs.src) loads.push(t.win.Date.now()); return load.call(this); };
    const at = t.video.time;
    const frozeAt = t.win.Date.now();
    t.video.stuck = true;
    t.video.seeking = held === 'seeking';
    t.video.buffered = { length: 1, start: () => 0, end: () => at + (held === 'ahead' ? 30 : 0.5) };
    await t.step(12000);
    const out = {
      loads: loads.map((l) => Math.round((l - frozeAt) / 1000)), src: t.video.attrs.src || null,
      put: Math.round((t.video.sets[t.video.sets.length - 1] || 0) - at), asks: t.paths('ask').length,
    };
    // Loaded anew, it starts and freezes again: no more loads till the break given up on as before.
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(30000);
    return { ...out, later: loads.length };
  },
  // A seek the browser takes a while over shows the wait's pill within a second, the controls kept.
  async slowSeek() {
    const t = await playing({}, 3000);
    t.video.inert = true;
    t.press(FAST_FORWARD);
    t.video.seeking = true;
    await t.step(1100);
    const during = { pill: t.node('nw').className, ov: t.ov(), title: t.node('tp').style.visibility };
    t.video.seeking = false;
    t.video.inert = false;
    t.video.time = t.video.sets[t.video.sets.length - 1];
    await t.step(1000);
    return { during, after: t.node('nw').className, title: t.node('tp').style.visibility };
  },
  // A TV with no HLS of its own fetches hls.js once Home has settled, and a film started meanwhile
  // waits for that same script rather than fetching it again. `how` 'native': a TV that plays HLS itself.
  async hlsAhead(how) {
    const t = tv({ kept: 'old', can: how === 'native' ? null : (type) => (/mpegurl/i.test(type) ? '' : 'probably') });
    t.win.MediaSource = { isTypeSupported: () => true };
    t.answers.poll = () => ready({ play: t.now });
    t.now = null;
    t.run();
    const scripts = () => t.win.document.body.children.filter((n) => n.src === '/hls.js');
    await t.step(1000);
    const early = scripts().length;
    await t.step(6000);
    const soon = scripts().length;
    if (how === 'native') return { early, soon };
    t.now = film();
    await t.step(1100);
    const made = [];
    class Hls { constructor(config) { made.push(config); } on() {} loadSource() {} attachMedia() {} destroy() {} }
    Hls.Events = { ERROR: 'error', MANIFEST_PARSED: 'parsed' };
    Hls.ErrorTypes = { MEDIA_ERROR: 'media', NETWORK_ERROR: 'network' };
    t.win.Hls = Hls;
    scripts()[0].onload();
    return { early, soon, playing: scripts().length, start: made.map((c) => c.startPosition) };
  },
  // hls.js's script came, and no hls.js with it (a proxy's page in its place): the next film
  // fetches it again rather than waiting on it.
  async hlsEmpty() {
    const t = tv({ kept: 'old', can: (type) => (/mpegurl/i.test(type) ? '' : 'probably') });
    t.win.MediaSource = { isTypeSupported: () => true };
    t.answers.poll = () => ready({ play: t.now });
    t.now = film();
    t.run();
    const scripts = () => t.win.document.body.children.filter((n) => n.src === '/hls.js');
    await t.step(1100);
    const first = scripts().length;
    scripts()[0].onload();
    t.now = film({ play_id: 'p2' });
    await t.step(1100);
    return { first, then: scripts().length };
  },
  // mediaman restarts under a film played from the app and, back, has started it again by itself:
  // its first poll carries the new play, which the TV plays from its place with nothing pressed.
  async serverResumes() {
    const t = handover().run();
    await t.step(50);
    await t.keys(OK);
    await t.step(1050);
    await t.keys(OK);
    await t.plays();
    await t.step(3000);
    const at = Math.round(t.video.time);
    const poll = t.answers.poll;
    t.answers.poll = [502, null];
    t.video.stuck = true;
    await t.step(3000);
    // As mediaman starts it: a new play and stream, loading from the place, nothing played yet.
    const { play_id: _old, ...was } = t.s.play;
    t.s.boot += 'b';
    t.s.start({ ...was, state: 'loading', url: '/api/cast/t2/index.m3u8', start_s: at, played_s: 0, paused: false, unchanged: null });
    t.answers.poll = poll;
    t.video.stuck = false;
    t.video.calls.length = 0;
    await t.step(3000);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(600);
    return {
      at, asks: t.paths('ask').length, loaded: Boolean(t.video.attrs.src), put: Math.round(t.video.sets[t.video.sets.length - 1]),
      played: t.video.calls.includes('play'), playing: !t.video.paused, report: t.last('poll').body.report,
      up: t.up(), asksPress: /restarted|Press OK/.test(t.says()), errors: t.errors,
    };
  },
};
scenarios.playback = (name, arg, more) => PLAYBACK[name](arg, more);

/* ── an automatic stream's quality following the connection (static/js/tv/adapt.js) ── */
const LADDER = [['best', 8000], ['1080p-5000', 5000], ['medium', 4000], ['720p-2000', 2000], ['low', 1500]].map(([id, kbps]) => ({ id, label: id, height: 1080, kbps }));
const ADAPT = { from: 'auto', step: 'best', run: 'r1', ladder: LADDER, file_kbps: 20000, original_ok: false, hevc: false };
const steps = (t) => t.paths('step').map((c) => c.body);
const ADAPTING = {
  // A stream that stops with nothing held is the connection's: `adapt` null is a hand-picked quality.
  async stall(adapt) {
    const t = await playing({ adapt: adapt === 'null' ? null : ADAPT }, 3000);
    t.answers.step = { ok: true };
    t.video.stuck = true;
    await t.step(9000);
    return { steps: steps(t), asks: asks(t) };
  },
  // `how`: 'seek' (the place jumped), 'held' (the TV holds seconds ahead, so it is a decode stall), 'speed'.
  async copyStalls(how) {
    const t = await copied({ adapt: { ...ADAPT, step: 'original', from: 'original' } });
    t.answers.step = { ok: true };
    t.video.videoWidth = 1920;
    t.video.fire('playing');
    await t.step(3000);
    if (how === 'held') t.video.buffered = { length: 1, start: () => 0, end: () => t.video.time + 60 };
    for (let i = 0; i < 3; i += 1) {
      if (how === 'seek') t.video.time += 30;
      t.video.stuck = true;
      await t.step(2500);
      t.video.stuck = false;
      await t.step(1500);
    }
    return { steps: steps(t), asks: asks(t).map((a) => a.what) };
  },
  // The picture freezes for a second in every three, never long enough to be called a stall.
  async stutter(adapt) {
    const t = await playing({ adapt: adapt === 'null' ? null : ADAPT }, 3000);
    t.answers.step = { ok: true };
    for (let i = 0; i < 20; i += 1) {
      t.video.stuck = true;
      await t.step(1000);
      t.video.stuck = false;
      await t.step(2000);
    }
    return { steps: steps(t) };
  },
  // The stream that stalls for want of speed is also errored: it is the mending's, not the connection's.
  async stallErrored() {
    const t = await playing({ adapt: ADAPT }, 3000);
    t.answers.step = { ok: true };
    t.video.error = { code: 3 };
    t.video.stuck = true;
    await t.step(9000);
    return { steps: steps(t) };
  },
  async hevc(how) {
    const t = await playing({ adapt: { ...ADAPT, hevc: true } }, 1000);
    t.answers.step = { ok: true };
    if (how === 'blank') t.video.videoWidth = 0;
    if (how === 'error') { t.video.error = { code: 4 }; t.video.fire('error'); }
    await t.step(12000);
    return { steps: steps(t) };
  },
  // An HEVC stream the TV cannot show, and mediaman's answer to being told: where the ordinary mending
  // of a broken stream then goes.
  async hevcAnswered(how) {
    const t = await playing({ adapt: { ...ADAPT, hevc: true } }, 1000);
    if (how !== 'none') t.answers.step = how === 'ok' ? { ok: true } : [Number(how), { ok: false }];
    t.answers.ask = { ok: true };
    t.video.error = { code: 3 };
    t.video.fire('error');
    await t.step(how === 'none' ? 96000 : 12000);
    return { steps: steps(t), asks: asks(t).map((a) => a.what), mended: t.video.calls.includes('pause') };
  },
  // `how`: 'media' (hls.js fatal media error), 'picked' (hand-picked, no picture), 'tick' (the tick sees
  // the error before its event), 'event' (the error event comes first). nohevc is refused.
  async hevcRefused(how) {
    if (how === 'media') {
      const t = tv({ kept: 'old', can: (type) => (/mpegurl/i.test(type) ? '' : 'probably') });
      let h = null;
      class Hls {
        constructor(config) { this.config = config; this.on_ = {}; h = this; }
        on(e, fn) { this.on_[e] = fn; }
        loadSource() {}
        attachMedia(v) { v.attrs.src = 'blob:hls'; t.win.setTimeout(() => this.on_.parsed && this.on_.parsed('parsed', {}), 10); }
        destroy() {}
        recoverMediaError() { t.video.calls.push('recover'); }
        swapAudioCodec() {}
      }
      Hls.Events = { ERROR: 'error', MANIFEST_PARSED: 'parsed' };
      Hls.ErrorTypes = { MEDIA_ERROR: 'media', NETWORK_ERROR: 'network' };
      t.win.Hls = Hls;
      t.win.MediaSource = { isTypeSupported: () => true };
      t.answers.poll = () => ready({ play: t.now });
      t.answers.step = [409, { ok: false }];
      t.answers.ask = { ok: true };
      t.now = film({ adapt: { ...ADAPT, hevc: true } });
      t.run();
      await t.step(50);
      t.video.fire('loadedmetadata');
      t.video.fire('playing');
      await t.step(1000);
      h.on_.error('error', { fatal: true, type: 'media' });
      await t.step(3000);
      return { steps: steps(t), mended: t.video.calls.includes('recover') };
    }
    if (how === 'picked') {
      const t = await playing({ quality: 'best', adapt: null, hevc: true }, 1000);
      t.answers.step = [409, { ok: false }];
      t.answers.ask = { ok: true };
      t.video.videoWidth = 0;
      await t.step(12000);
      return { steps: steps(t), mended: t.video.calls.filter((c) => c === 'pause').length };
    }
    const t = await playing({ adapt: { ...ADAPT, hevc: true } }, 1000);
    t.answers.step = [409, { ok: false }];
    t.answers.ask = { ok: true };
    t.video.error = { code: 3 };
    if (how === 'event') t.video.fire('error');
    await t.step(3000);
    return { steps: steps(t), mended: t.video.calls.filter((c) => c === 'pause').length };
  },
  // A hand-picked quality's HEVC stream is sent back too.
  async hevcPicked() {
    const t = await playing({ quality: 'best', adapt: null, hevc: true }, 1000);
    t.answers.step = { ok: true };
    t.video.error = { code: 4 };
    t.video.fire('error');
    await t.step(12000);
    return { steps: steps(t) };
  },
};
Object.assign(ADAPTING, {
  // A stall the server answers `how` ('503', '429', 'silent': not as mediaman, 'not_adapting'): the steps asked
  // for over four minutes of it.
  async stepRefused(how) {
    const t = await playing({ adapt: ADAPT }, 3000);
    t.answers.step = {
      503: [503, { ok: false }], 429: [429, { ok: false }], silent: [200, null], not_adapting: [409, { ok: false, error: 'not_adapting' }],
    }[how];
    t.video.stuck = true;
    await t.step(240000);
    return { steps: steps(t).map((s) => s.what) };
  },
  // A climb on trial that plays clean, so that the TV tells mediaman it is proven; mediaman answers `how`.
  async proven(how) {
    const t = await playing({ adapt: { ...ADAPT, step: 'medium' } }, 3000);
    t.answers.step = { ok: true };
    await t.step(310000);
    const up = steps(t).length;
    t.answers.step = { 503: [503, { ok: false }], 409: [409, { ok: false, error: 'bad_step' }], ok: { ok: true } }[how];
    t.now = film({ play_id: 'p2', adapt: { ...ADAPT, step: '1080p-5000' } });
    await t.step(1500);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await t.step(200000);
    return { up, steps: steps(t).slice(up).map((s) => s.what) };
  },
  // What is on the screen, and the controls' state, every 100 ms from the step being asked for until
  // five seconds after the new play plays. `how`: 'up' (an automatic climb), 'bare' (one whose new play comes with no `adapt`), 'other' (the play that comes is of another run: one picked
  // on a phone as the step went), 'nohevc' (an HEVC stream with no
  // picture), 'slow' (a stream that takes over fifteen seconds), 'picked' (the same restart not asked for by
  // the TV, as a quality picked on a phone brings).
  async restartShows(how) {
    const t = await playing({ adapt: { ...ADAPT, step: 'medium', hevc: how === 'nohevc' } }, 7000);
    t.answers.step = [200, { ok: true }, undefined, 1500];
    const seen = [];
    const sample = async (ms) => {
      for (let i = 0; i < ms / 100; i += 1) { await t.step(100); seen.push({ says: t.says(), ov: t.ov() }); }
    };
    if (how === 'nohevc') {
      t.video.error = { code: 4 };
      t.video.fire('error');
    } else if (how !== 'picked') {
      await t.step(290000);
      const before = steps(t).length;
      for (let i = 0; i < 400 && steps(t).length === before; i += 1) await t.step(100);
    }
    await sample(1200);
    t.video.error = null;
    // As mediaman's first poll may give it: its `adapt` not there yet.
    const adapt = how === 'bare' ? undefined : { ...ADAPT, run: how === 'other' ? 'r2' : 'r1', step: how === 'picked' || how === 'nohevc' ? 'medium' : '1080p-5000' };
    t.now = film({ play_id: 'p2', adapt });
    if (how === 'picked') t.answers.step = undefined;
    await sample(how === 'slow' ? 17000 : 2500);
    t.video.fire('loadedmetadata');
    t.video.fire('playing');
    await sample(5000);
    // The controls' own words are in the page while they are put away; they are not seen.
    const texts = [...new Set(seen.map((s) => (/ hide/.test(s.ov || '') ? '' : s.says)))];
    return { texts, steps: steps(t).map((s) => s.what), picture: t.node('fr').classes };
  },
});
scenarios.adapting = (name, arg) => ADAPTING[name](arg);

Object.assign(PLAYER, {
  // Back held down in the player: one Back, its repeats ignored, whether the browser marks them
  // (`how` 'flag'), or marks them all as fresh presses ('false'), or not at all.
  async backHeld(how) {
    const t = await inApp();
    t.answers.ask = { ok: true };
    const before = t.ov();
    t.press(BACK);
    for (let i = 0; i < 8; i += 1) { await t.step(50); t.press(BACK, how === 'flag' ? { repeat: true } : how === 'false' ? { repeat: false } : {}); }
    await t.step(100);
    return { before, after: t.ov(), asked: t.paths('ask').map((c) => c.body.what), playing: !t.video.paused };
  },
  // With the controls away, Left and Right step back and on at once and bring the controls with the
  // seek's bubble; held, they step a few times a second; once let go, the arrows move the focus again.
  async arrowsHidden() {
    const t = await inApp();
    await t.step(4500);
    const hidden = t.ov();
    const from = t.video.time;
    const focus = t.held();
    t.press(RIGHT);
    const first = { step: Math.round(t.video.sets[t.video.sets.length - 1] - from), ov: t.ov(), focus: t.held() };
    const sets = t.video.sets.length;
    // Where the run goes, after each repeat.
    const all = [runOf(t)];
    for (let i = 0; i < 20; i += 1) { await t.step(50); t.press(RIGHT, { repeat: true }); if (runOf(t) !== all[all.length - 1]) all.push(runOf(t)); }
    const held = { steps: all.length - 1, seeks: t.video.sets.length - sets, focus: t.held(), sizes: [...new Set(all.slice(1).map((s, i) => s - all[i]))] };
    await t.step(1000);
    held.went = Math.round(t.video.sets[t.video.sets.length - 1] - from);
    held.run = all[all.length - 1];
    const before = t.video.sets.length;
    t.press(LEFT);
    const shown = { seeks: t.video.sets.length - before, focus: t.held() };
    t.press(LEFT);
    return { hidden, focus, first, held, shown, back: Math.round(t.video.sets[t.video.sets.length - 1] - t.video.time) };
  },
});

/* ── asking before stopping a film, and the focus as a film ends ── */

/* The dialog up: its heading, its words, its buttons and the one focused. */
const dialogOf = (t) => {
  const box = t.appDoc.querySelector('.tvx-dlg');
  if (!box) return null;
  const focused = t.win.TV.focus.current();
  return {
    title: box.children[0].textContent, text: box.children[1].tagName === 'P' ? box.children[1].textContent : '',
    buttons: box.querySelectorAll('.tvx-btn').map((b) => b.textContent), focused: focused && focused.textContent,
  };
};
const IN_USE = [409, { ok: false, error: 'in_use', playing: true, by: 'bob', title: 'Dune' }];

Object.assign(APP, {
  // Play pressed over someone else's film, from a card on Home and from a title: what each asks.
  async busyDialogs() {
    const home = await homeOpened();
    home.answers.play = IN_USE;
    home.key(RIGHT);
    await home.step(20);
    home.key(PLAY);
    await home.step(20);
    const title = await titled(MOVIE());
    title.answers.play = IN_USE;
    title.hit('Resume');
    await title.step(20);
    return { home: dialogOf(home), title: dialogOf(title), errors: home.errors.concat(title.errors) };
  },
  // A film played from a show's title ends, and the title, read again, gains a Start over button
  // before everything else: the focus stays on what it was on, an episode or a button.
  async titleAfterPlay(on) {
    const t = await titled(SHOW(), 'show-5');
    const shown = (sel, text) => t.appDoc.querySelectorAll(sel).filter((n) => n.textContent.indexOf(text) >= 0).pop();
    const target = on === 'button' ? shown('.tvt-btn', 'Download seasons') : shown('.tvt-card', 'Episode 3');
    t.win.TV.focus.to(target);
    t.now = film();
    await t.step(3000);
    t.answers['app/title/show-5'] = SHOW({ play: { label: 'Resume S1 E2', href: '/watch/play/e2?resume=1', minutes_left: 20 } });
    t.now = null;
    await t.step(3000);
    const f = t.win.TV.focus.current();
    return { reads: t.paths('app/title/show-5').length, buttons: t.labels(), focused: f && f.textContent, errors: t.errors };
  },
});

Object.assign(HANDOVER, {
  // A first film played from a card of Films ends, and Continue watching comes above it: Home, as it
  // shows again, has its rows as they are now and moves no more; the focus on the card played.
  // `how`: 'late', mediaman knows where the film got to only half a second after the TV hears it
  // ended; 'slow', each read of Home after the film answers only once Home has shown without it.
  // Each look Home showed (where the focused row stood, and the rows shown), the frames it was kept
  // out of sight, and the transition left on it.
  async settledAfterFilm(how) {
    const t = handover();
    const stale = { hero: null, rows: [HANDOVER_HOME().rows[1]] };
    t.s.home = stale;
    t.run();
    await t.step(50);
    await t.keys(RIGHT);
    const ref = t.focusedIs();
    await t.keys(PLAY);
    await t.plays();
    const fresh = HANDOVER_HOME();
    fresh.rows[0].items.unshift(cardOf(ref, { progress: 0.3 }));
    let endedAt = null;
    const poll = t.answers.poll;
    t.answers.poll = (call) => {
      if (endedAt === null && !t.s.play) endedAt = t.win.Date.now();
      return poll(call);
    };
    t.answers['app/home'] = () => {
      if (endedAt === null) return fresh;
      if (how === 'late' && t.win.Date.now() - endedAt < 500) return stale;
      return how === 'slow' ? [200, fresh, null, 1100] : fresh;
    };
    t.s.play = null;
    const box = t.appDoc.querySelector('.tvh');
    const seen = [];
    let veiled = 0;
    for (let i = 0; i < 160; i += 1) {
      await t.step(50);
      if (!t.up()) continue;
      if (box.style.opacity === '0') { veiled += 1; continue; }
      // Where the focused card's row stands on the stage, and the rows that show.
      const rows = t.appDoc.querySelector('.tvh-rows'), all = t.appDoc.querySelectorAll('.tvr');
      const now = t.win.TV.focus.current();
      let y = parseFloat((rows.style.transform.match(/-?[\d.]+/) || ['0'])[0]);
      for (let k = 0; k < all.length && !all[k].contains(now); k += 1) y += t.win.TV.rows.height(all[k]);
      const shows = all.filter((n) => !/is-past/.test(n.className)).map((n) => n.querySelector('.tvr-h').textContent).join('|');
      const look = y + ' ' + shows;
      if (seen[seen.length - 1] !== look) seen.push(look);
    }
    const heads = t.appDoc.querySelectorAll('.tvr-h').map((n) => n.textContent);
    const settled = { focused: t.focusedIs(), top: t.top(), transition: box.style.transition || '' };
    // Up from there: the row that came above shows.
    await t.keys(UP);
    await t.step(500);
    const upShows = t.appDoc.querySelectorAll('.tvr').filter((n) => !/is-past/.test(n.className)).map((n) => n.querySelector('.tvr-h').textContent);
    return { ref, seen, veiled, heads, upShows, upFocused: t.focusedIs(), ...settled, errors: t.errors };
  },
});

module.exports = { tv, ready, film, SCREENS, OK, RIGHT, BACK };

if (require.main === module) {
  scenarios[process.argv[2]](...process.argv.slice(3)).then((out) => {
    process.stdout.write(JSON.stringify(out));
  }, (e) => { console.error(e); process.exit(1); });
}
