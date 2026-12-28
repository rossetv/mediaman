// Runs watch/core.js, keep.js, ratings.js, card-tools.js, marks.js, carry.js and preview.js against the fake DOM and a fake clock, and prints one
// scenario's outcome as JSON. Usage: node watch_preview_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
// The rule of downloading.js the page shares.
const realDownloading = (() => {
  const c = { document: { getElementById: () => null, addEventListener() {} }, window: {} };
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), c);
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'downloading.js'), 'utf8'), c);
  return c.window.MM.downloading;
})();
const { importing, label, left } = realDownloading;
const { Node, makeDocument, build, click, settle } = require('./fake_dom');

Object.defineProperty(Node.prototype, 'hidden', {
  get() { return this.hasAttribute('hidden'); },
  set(v) { if (v) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); },
});
Object.defineProperty(Node.prototype, 'value', {
  get() { return Number(this.getAttribute('value')); },
  set(v) { this.setAttribute('value', v); },
});
Node.prototype.replaceChildren = function (...kids) { this.textContent = ''; kids.forEach((k) => this.appendChild(k)); };
Node.prototype.click = function () { click(this.ownerDocument, this); };
Object.defineProperty(Node.prototype, 'naturalWidth', { get: () => 1280 });
Object.defineProperty(Node.prototype, 'naturalHeight', { get: () => 720 });

const YT = 'https://www.youtube-nocookie.com';
/* A title's `now`: nothing of it wanted, unless *over* says otherwise. */
const nowOf = (over = {}) => ({ library_ref: null, tracked: false, follows: false, setup: '', outage: null, mail: 'on', mailed: false,
  item: null, copy: null, evicted: null, airs: null, seasons: [], ...over });
/* What is on its way, of a title or of a season. */
const way = (state, over = {}) => ({ state, percent: null, minutes: null, looking: state === 'searching', told: null, mine: true, can: [], ...over });
const FILM = {
  ref: 'movie-1', kind: 'movie', title: 'Fieldwork', in_library: true, library_ref: 'movie-1', year: 2024,
  runtime_min: 116, certificate: '15', genres: ['Drama'], ratings: { imdb: '7.4', rt: '88%', tmdb: 7.1 }, overview: 'A field.',
  backdrop_url: '/img/b.jpg', trailer_key: 'AbCdEfGhIjK', reason: null, leaving: null, keep_allowed: false, seasons: [],
  play: { label: 'Play', href: '/watch/play/1', progress_pct: null, minutes_left: null }, download: null,
  now: nowOf({ library_ref: 'movie-1' }),
};
const OUTSIDE = {
  ...FILM, ref: 'tmdb-movie-9', title: 'Salt', in_library: false, library_ref: null, play: null,
  download: { request: { url: '/api/search/download', body: { media_type: 'movie', tmdb_id: 9, title: 'Salt' } } },
  now: nowOf(),
};
const season = (number, held) => ({ number, name: 'Season ' + number, in_library: held });
const seasonNow = (s) => ({ number: s.number, status: s.in_library ? 'held' : 'not_asked', asked: false, askable: !s.in_library, refusal: null,
  have: s.in_library ? 8 : 0, out: 8, all: 8, stopped: 0, airs: null, evicted: null, part: null, coming: [], ...s.now });
const showOf = (seasons, over) => ({
  ...OUTSIDE, ref: 'tmdb-tv-7', kind: 'show', title: 'Brightwater', season_count: seasons.length,
  seasons: seasons.map((s) => ({ number: s.number, in_library: s.in_library })),
  download: { request: { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 7, title: 'Brightwater' } } },
  now: nowOf({ seasons: seasons.map(seasonNow), ...over }),
});

function card(id, title, over = {}) {
  return ['article', { class: 'watch-card', id, ...(over.mark ? { 'data-mark': over.mark } : {}), ...(over.keep ? { 'data-keep-id': over.keep } : {}), ...(over.dismiss ? { 'data-dismiss-ref': over.dismiss } : {}) },
    ['a', { class: 'watch-card__link', href: over.href || '/watch#title=' + over.ref, ...(over.ref ? { 'data-title-ref': over.ref } : {}), ...(over.pick ? { 'data-pick-ref': over.pick, 'data-kind': 'movie' } : {}), ...(over.why ? { 'data-ai-why': over.why } : {}), ...(over.said ? { 'data-why': over.said[0], 'data-why-label': over.said[1], 'data-why-icon': over.said[2] } : {}) },
      ['span', { class: 'watch-card__poster' }, ['img', { src: '/api/poster/1' }], ['span', { class: 'watch-card__title' }, title],
        ...(over.leaving ? [['span', { class: 'watch-badge watch-badge--leaving' }, ['span', { class: 'watch-badge__long' }, over.leaving]]] : []),
        ...(over.pct ? [['progress', { class: 'watch-bar', value: String(over.pct) }]] : [])],
      ['span', { class: 'watch-card__sub' }, over.sub || 'Movie']],
    ['div', { class: 'card-tools' }, ['button', { class: 'card-tool' }]]];
}

const CARDS = [
  card('film', 'Fieldwork', { ref: 'movie-1', mark: 'movie/1' }),
  card('other', 'Orbit', { ref: 'movie-2', mark: 'movie/2' }),
  card('third', 'Third', { ref: 'movie-3' }),
  card('outside', 'Salt', { ref: 'tmdb-movie-9' }),
  card('show', 'Brightwater', { ref: 'tmdb-tv-7' }),
  card('pick', 'Pick', { ref: 'rec-5' }),
  card('season2', 'The Long Coast', { ref: 'show-2', keep: '202', sub: 'Season 2', leaving: 'Leaving in 9 days' }),
  card('season3', 'The Long Coast', { ref: 'show-2', keep: '203', sub: 'Season 3', leaving: 'Leaving in 3 days' }),
  card('keptSeason', 'The Long Coast', { ref: 'show-2', keep: '202', sub: 'Season 2' }),
  card('wholeShow', 'The Long Coast', { ref: 'show-2', sub: 'TV · 3 seasons' }),
  card('onAnother', 'The Long Coast', { href: '/watch/play/21', dismiss: 'show-2', sub: 'S1 · E4 · 23 min left' }),
  card('held', 'Held', { ref: 'movie-3', pick: 'rec-6' }),
  card('going', 'The Long Coast', { href: '/watch/play/22?resume=1', dismiss: 'show-2', mark: 'episode/22', pct: 40, sub: 'S2 · E4 · 23 min left' }),
  card('aiPick', 'Dockside', { ref: 'tmdb-movie-9', why: 'Tense and kind, as you like them.' }),
  card('trending', 'Harbourlight', { ref: 'tmdb-movie-11', said: ['One of the most watched titles on TMDB this week.', 'Trending', 'i-trend'] }),
  card('ownPick', 'Mine', { ref: 'pick-8' }),
];

/* A card at the lead's foot: with *play* one of Up next, which plays; else one newly added. */
function footCard(id, ref, title, line, over = {}) {
  return ['article', { class: 'watch-card watch-lead__th', id, ...(over.dismiss ? { 'data-lead-dismiss': over.dismiss } : {}) },
    ['a', { class: 'watch-lead__go', href: over.play || '/watch#title=' + ref, ...(over.play ? { 'data-play': over.play } : {}), 'data-title-ref': ref, 'data-kind': 'movie' },
      ['span', { class: 'watch-lead__pic' }, ['img', { src: '/api/poster/1?kind=art&w=640' }],
        ...(over.pct ? [['progress', { class: 'watch-bar', value: String(over.pct) }]] : [])],
      ['span', { class: 'watch-lead__text' }, ['b', {}, title], ['span', {}, line]]]];
}

const FILM_PLAYS = '/watch/play/1?resume=1&from=/';

/* A page at rest. *opts*: api (ref to its answer: data, a status or nothing yet), reduced, forced, coarse, saveData.
   The title's page is a stand-in, and so is the drawing of what is on its way to it. */
function load(opts = {}) {
  const doc = makeDocument();
  doc.createElement = ((make) => (tag) => { const n = make(tag); n.style.setProperty = (name, value) => { n.style[name] = value; }; return n; })(doc.createElement);
  doc.body.appendChild(build(doc, ['div', { id: 'watch-page' }, ['div', { id: 'watch-keep-menu', class: 'watch-keep-menu', hidden: '' }, ['button', { class: 'watch-keep-menu__item', 'data-days': '30' }, 'Keep 30 days']], ['input', { id: 'watch-search' }], ['div', { id: 'watch-browse' }, ['div', { class: 'watch-row__scroll' }, ...CARDS]]]));
  if (opts.pageData) doc.body.appendChild(build(doc, ['script', { id: 'watch-page-data' }, JSON.stringify(opts.pageData)]));
  const ttl = doc.body.appendChild(build(doc, ['div', { id: 'ttl', hidden: '' }, ['div', { class: 'ttl__hero' }, ['img', { class: 'ttl__art' }]]]));
  ttl.style.removeProperty = (name) => { delete ttl.style[name]; };
  ttl.scrollTop = 0;
  ttl.scrollHeight = 5000;
  ttl.clientHeight = 800;
  // A listener of the capture phase is kept apart: it has the event first.
  doc.addEventListener = ((on) => (type, fn, how) => on(how === true ? type + ' capture' : type, fn))(doc.addEventListener);
  doc.documentElement.clientWidth = 1280;
  doc.hidden = false;
  const fire = (target, type, e) => ((target.listeners || {})[type] || []).forEach((fn) => fn({ target, preventDefault() {}, ...e }));
  doc.dispatchEvent = (e) => { (doc.listeners[e.type] || []).forEach((fn) => fn(e)); };
  const winListeners = {};

  let clock = 1000;
  let timers = [];
  let ids = 0;
  const at = (ms, fn, every) => { timers.push({ id: ++ids, at: clock + ms, fn, every }); return ids; };
  const drop = (id) => { timers = timers.filter((t) => t.id !== id); };

  const gets = [];
  const nows = []; // the reads of a `now` by itself
  const aborted = [];
  const posts = [];
  const rates = [];
  const waiting = {};
  const toasts = [];
  const details = [];
  const origins = [];
  const steps = []; // what is asked of the title's page
  const places = []; // where what is on its way to it is drawn
  const answers = { 'movie-1': FILM, 'movie-2': { ...FILM, ref: 'movie-2', library_ref: 'movie-2', title: 'Orbit' }, 'movie-3': FILM, 'tmdb-movie-9': OUTSIDE, ...opts.api };
  const store = { ...opts.store };
  const api = {
    put(url, body) { rates.push([url, body.level]); if (opts.saving) return opts.saving; return opts.noRating ? Promise.reject(new Error('down')) : Promise.resolve({ media_type: 'movie', tmdb_id: 1 }); },
    get(url, o) {
      if (/ratings/.test(url)) return opts.reading || Promise.resolve({ ratings: { 'movie-1': { level: opts.level || null, rateable: !opts.unrateable } } });
      const at = /^\/api\/watch\/title\/(.+)\/now$/.exec(url);
      if (at) {
        nows.push(at[1]);
        if (opts.nowFails) return Promise.reject(Object.assign(new Error('http'), { status: 500 }));
        return Promise.resolve(JSON.parse(JSON.stringify(opts.after || nowOf({ item: way('searching') }))));
      }
      const ref = url.replace('/api/watch/preview/', '');
      gets.push(ref);
      const answer = answers[ref];
      return new Promise((resolve, reject) => {
        o.signal.addEventListener('abort', () => { aborted.push(ref); if (!opts.deaf) reject(Object.assign(new Error('aborted'), { name: 'AbortError' })); });
        if (typeof answer === 'number') reject(Object.assign(new Error('http'), { status: answer }));
        else if (answer) resolve(JSON.parse(JSON.stringify(answer)));
        else waiting[ref] = resolve;
      });
    },
    post(url, body) {
      posts.push([url, body]);
      return opts.post ? Promise.reject(Object.assign(new Error('http'), { status: opts.post, says: opts.says, data: opts.data || opts.setup && { setup: opts.setup } })) : Promise.resolve(opts.reply || { ok: true });
    },
    messageOf: (e, fallback) => (e && e.says) || fallback,
  };
  const watchers = new Set();
  const ctx = {
    document: doc, console, JSON, Array, Object, String, Math, Promise, WeakMap, WeakSet, Map, Set, Error, parseFloat, parseInt, AbortController, encodeURIComponent,
    MutationObserver: class { constructor(fn) { this.fn = fn; } observe() { watchers.add(this); } disconnect() { watchers.delete(this); } },
    Date: { now: () => clock },
    performance: { now: () => clock },
    setTimeout: (fn, ms) => at(ms || 0, fn),
    clearTimeout: drop,
    setInterval: (fn, ms) => at(ms, fn, ms),
    clearInterval: drop,
    requestAnimationFrame: (fn) => at(16, () => fn(clock)),
    cancelAnimationFrame: drop,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    PointerEvent: class { constructor(type, init) { Object.assign(this, init, { type }); } },
    getComputedStyle: () => ({ getPropertyValue: () => '', display: 'block', paddingTop: '0' }),
    matchMedia: (q) => ({ matches: /reduced-motion/.test(q) ? !!opts.reduced : /forced-colors/.test(q) ? !!opts.forced : !opts.coarse }),
    navigator: { connection: { saveData: !!opts.saveData } },
    localStorage: { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = v; }, removeItem: (k) => { delete store[k]; } },
    innerWidth: 1280, innerHeight: 820, scrollY: 0,
    location: { origin: 'https://mm.example' },
    addEventListener: (type, fn) => { (winListeners[type] = winListeners[type] || []).push(fn); },
    UIFeedback: { toast: (m) => toasts.push(m) },
    MM: { api },
    MMWatch: {},
  };
  ctx.window = ctx;
  ctx.MM.downloading = { importing, label, left };
  vm.createContext(ctx);
  if (opts.tvs) ctx.MM.playOn = { button(href, className) { const b = doc.createElement('button'); b.className = className; b.setAttribute('data-play-on', href); return b; } };
  ['core/dom.js', ...(opts.modals ? ['modal-a11y.js'] : []), 'downloads/say.js', 'title/words.js', 'watch/core.js', 'watch/spotlight.js', 'watch/keep.js', ...(opts.ratings ? ['ratings.js', 'watch/card-tools.js', 'watch/marks.js'] : []), ...(opts.grid ? ['watch/rows-load.js', 'watch/grid.js'] : []), 'watch/carry.js', 'watch/preview.js'].forEach((f) => {
    vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx, { filename: f });
    if (f === 'watch/core.js') {
      const html = doc.documentElement.classList;
      ctx.MMWatch.detail = {
        open: (ref, o) => { details.push(ref); origins.push(o); html.add('has-ttl'); },
        ahead: (ref) => { steps.push('ahead ' + ref); },
        draw: (ref, o) => { steps.push('draw ' + ref); origins.push(o); html.add('has-ttl'); return true; },
        openDrawn: () => { steps.push('open'); },
        undraw: () => { steps.push('undraw'); html.remove('has-ttl'); },
      };
    }
    // A busy page gives its first frame on the way late.
    if (f === 'watch/carry.js') ctx.MMWatch.carry.stage = () => { if (opts.stageThrows) throw new Error('staged'); return ({ draw: (place) => { if (!places.length) clock += opts.busy || 0; places.push(place); }, end: () => steps.push('end'), heroFoot: 500 }); };
  });

  doc.querySelector('.watch-row__scroll').appendChild(build(doc, footCard('resume', 'movie-1', 'Fieldwork', '1 h 10 min left', { play: FILM_PLAYS, pct: 40, dismiss: 'movie-1' })));
  doc.querySelector('.watch-row__scroll').appendChild(build(doc, footCard('next', 'movie-2', 'Orbit', 'Movie', { play: '/watch/play/2?from=/' })));
  doc.querySelector('.watch-row__scroll').appendChild(build(doc, footCard('fresh', 'movie-3', 'Third', 'Drama')));
  /* The small player (watch/hover-play.js), as far as the preview knows it. */
  const streams = [];
  ctx.MMWatch.hoverPlay = {
    can: () => !opts.noPlayer && !h.lacks,
    start(media, o) {
      const video = media.appendChild(doc.createElement('video'));
      video.className = o.cls;
      const s = { href: o.href, muted: true, stopped: false, playing: o.onPlaying, gone: () => { s.stopped = true; video.remove(); o.onGone(); } };
      streams.push(s);
      return { mute: (on) => { s.muted = on; }, freeze: () => { s.stopped = true; }, stop: () => { s.stopped = true; video.remove(); } };
    },
  };

  const h = {
    doc, ctx, ttl, streams, steps, places, gets, nows, aborted, posts, rates, waiting, toasts, details, origins, store, fire, answers,
    winFire: (type, e) => (winListeners[type] || []).forEach((fn) => fn(e || {})),
    /* Press *key*, from the document down to *target* and back up to the window. */
    key(key, target, over) {
      const e = { type: 'keydown', key, target, defaultPrevented: false, stopped: false, preventDefault() { e.defaultPrevented = true; }, stopPropagation() { e.stopped = true; }, ...over };
      const up = [];
      for (let a = target; a; a = a.parentNode) up.push(a.listeners.keydown);
      [doc.listeners['keydown capture'], ...up, doc.listeners.keydown, winListeners.keydown].forEach((fns) => { if (!e.stopped) (fns || []).forEach((fn) => fn(e)); });
      return e;
    },
    /* Let *ms* pass, timers and replies in their order. */
    async pass(ms) {
      const end = clock + ms;
      await settle();
      for (;;) {
        const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at || a.id - b.id)[0];
        if (!due) break;
        clock = Math.max(clock, due.at);
        if (due.every) due.at = clock + due.every; else drop(due.id);
        due.fn();
        await settle();
      }
      clock = Math.max(clock, end);
    },
    link: (id) => doc.querySelector('#' + id + ' .watch-card__link') || doc.querySelector('#' + id + ' .watch-lead__go'),
    x: 0,
    // On a card's picture, unless it is said to be on its caption.
    over(target, e) { h.x += 7; if (target.matches && target.matches('.watch-card__link, .watch-lead__go')) target = target.querySelector('.watch-card__poster') || target.querySelector('.watch-lead__pic'); fire(doc, 'pointermove', { target, pointerType: 'mouse', clientX: h.x, clientY: 5, buttons: 0, ...e }); },
    /* Two close moves, then stillness: the mouse comes to rest. */
    async rest(id, ms) { h.over(h.link(id)); h.over(h.link(id), { clientX: h.x - 6 }); await h.pass(ms === undefined ? 600 : ms); },
    /* What an observer of the page is told of a change made to it. */
    changed() { [...watchers].forEach((w) => w.fn([])); },
    watchers: () => watchers.size,
    timers: () => timers.length,
    away() { h.over(doc.body); },
    /* One wheel event over *target* (the preview), heard where it would be. Says whether the browser was kept from it. */
    wheel(dy, over = {}) {
      const target = over.target || h.pv();
      const e = { type: 'wheel', target, deltaX: 0, deltaY: dy, deltaMode: 0, timeStamp: clock, cancelable: true, prevented: false, preventDefault() { e.prevented = true; }, ...over };
      (winListeners.wheel || []).forEach((fn) => fn(e));
      for (let a = target; a; a = a.parentNode) (a.listeners.wheel || []).slice().forEach((fn) => fn(e));
      return e.prevented;
    },
    /* Events 12 ms apart, as a finger makes them. */
    async scroll(dys, over) { const out = []; for (const dy of dys) { out.push(h.wheel(dy, over)); await h.pass(12); } return out; },
    pv: () => doc.querySelectorAll('.pv').filter((n) => n.classList.contains('is-open') && !n.classList.contains('is-fading') && !n.classList.contains('is-handed'))[0],
    title: () => { const n = h.pv(); return n ? n.querySelector('.pv__title').textContent : null; },
    text: (sel) => { const n = h.pv() && h.pv().querySelector(sel); return n ? n.textContent : null; },
    frame: () => doc.querySelector('iframe'),
    message: (data, over) => h.winFire('message', { source: h.frame() && h.frame().contentWindow, origin: YT, data: JSON.stringify(data), ...over }),
  };
  return h;
}

/* A preview of the film with its trailer's frame on the page. */
async function trailer(opts) {
  const h = load(opts);
  await h.rest('film', 600);
  await h.pass(1250);
  const frame = h.frame();
  if (frame) {
    h.said = [];
    frame.contentWindow = { postMessage: (m, to) => h.said.push([JSON.parse(m).func || JSON.parse(m).event, to]) };
    frame.listeners.load.forEach((fn) => fn());
  }
  return h;
}

/* What the Rate button shows: its levels open or not, the thumb's side, and what is said. */
function rateLook(h) {
  const b = h.pv().querySelectorAll('button').filter((n) => n.getAttribute('aria-label') === 'Rate')[0];
  return [h.pv().querySelector('.rate--lift').classList.contains('is-open'), ['is-up', 'is-down'].filter((c) => b.classList.contains(c)).join(), h.text('.pv__said'), b.hidden];
}
function pressRate(h) { h.pv().querySelectorAll('button').filter((n) => n.getAttribute('aria-label') === 'Rate')[0].click(); }

/* The preview of a card at the lead's foot, stood grown. */
async function foot(id, opts) {
  const h = load(opts);
  await h.rest(id, 1200);
  return h;
}

/* A finger come down on a card's picture and held still, the preview stood grown if it opens. */
async function held(id, opts = {}) {
  const h = load({ coarse: true, ...opts });
  const pic = h.link(id).querySelector('.watch-lead__pic');
  h.pic = pic;
  h.fire(h.doc, 'pointerdown capture', { target: pic, pointerType: 'touch', isPrimary: true, pointerId: 3, clientX: 9, clientY: 9 });
  await h.pass(1500);
  return h;
}

const soundButton = (h) => h.pv().querySelector('.pv__trailerbtn');
const footLook = (h) => [h.pv().classList.contains('is-playing'), soundButton(h).getAttribute('aria-label')];

const scenarios = {
  async footNoPlayer() {
    const look = (h) => [h.title(), !!soundButton(h), h.streams.length, !!h.frame()];
    const h = await foot('resume', { noPlayer: true });
    /* Learnt only from the player that was asked. */
    const late = await foot('resume');
    late.lacks = true;
    late.streams[0].gone();
    return { at: look(h), late: look(late) };
  },
  async footPlays() {
    const h = await foot('resume');
    const first = h.pv().querySelector('.pv__first');
    const out = {
      title: h.title(), meta: h.pv().querySelectorAll('.pv__meta')[1].textContent, pct: h.pv().querySelector('.pv__progress').value,
      first: [first.textContent, first.getAttribute('href')], picture: h.pv().querySelector('.pv__picture').getAttribute('href'),
      streams: h.streams.map((s) => s.href), iframe: !!h.frame(), before: footLook(h),
    };
    h.streams[0].playing();
    out.playing = footLook(h);
    soundButton(h).click();
    out.on = [h.streams[0].muted, footLook(h)[1]];
    soundButton(h).click();
    out.off = h.streams[0].muted;
    await h.pass(10000);
    out.still = [h.streams.length, h.streams[0].stopped, !!h.frame()];
    const next = await foot('next');
    out.next = [next.pv().querySelector('.pv__first').textContent, next.pv().querySelectorAll('.pv__meta')[1].textContent];
    return out;
  },
  /* A card passed over, or left while it grows, begins no stream; nor does one already grown before it stands. */
  async footPassed() {
    const h = load();
    for (const id of ['resume', 'next', 'resume']) { h.over(h.link(id)); await h.pass(120); }
    h.away();
    await h.pass(1000);
    await h.rest('resume', 500);
    const grown = [h.title(), h.streams.length];
    h.away();
    await h.pass(1500);
    return { grown, after: h.streams.length };
  },
  async footNewlyAdded() {
    const h = await foot('fresh');
    await h.pass(1500);
    return { title: h.title(), streams: h.streams.length, iframe: !!h.frame(), first: h.pv().querySelector('.pv__first').textContent };
  },
  /* What a finger held on a card of the row gets, and what keeps the title from starting by itself. */
  async footFinger() {
    const h = await held('resume');
    const menuKeptOff = (pointerType) => {
      let kept = false;
      h.fire(h.doc, 'contextmenu', { target: h.pic, pointerType, preventDefault() { kept = true; } });
      return kept;
    };
    const out = {
      held: [h.title(), h.pv().classList.contains('pv--finger'), h.streams.map((s) => s.href), h.streams.every((s) => s.muted)],
      menuByFinger: menuKeptOff('touch'),
    };
    h.streams[0].playing();
    out.playing = footLook(h);
    soundButton(h).click();
    out.sound = footLook(h);
    h.fire(h.doc, 'pointerup capture', { target: h.pic, pointerType: 'touch', pointerId: 3 });
    h.fire(h.doc, 'pointerdown capture', { target: h.doc.body, pointerType: 'touch', isPrimary: true, pointerId: 4, clientX: 1, clientY: 1 });
    await h.pass(400);
    out.tapOutside = [h.title(), h.streams[0].stopped];
    out.menuByMouse = menuKeptOff('mouse');
    const fresh = await held('fresh');
    out.newlyAdded = [fresh.title(), fresh.streams.length, !!fresh.frame()];
    for (const [name, opts] of Object.entries({ reduced: { reduced: true }, saving: { saveData: true }, off: { store: { 'mm.watch.hover-trailers': 'off' } } })) {
      const q = await held('resume', opts);
      const own = q.streams.length;
      soundButton(q).click();
      out[name] = [q.title(), own, q.streams.length];
    }
    return out;
  },
  /* A finger that leaves before the hold is up, or takes the row with it. */
  async footFingerLet() {
    const out = {};
    for (const [name, leave] of Object.entries({
      tap: (h, pic) => h.fire(h.doc, 'pointerup capture', { target: pic, pointerType: 'touch', pointerId: 3 }),
      swipe: (h, pic) => h.fire(h.doc, 'pointermove', { target: pic, pointerType: 'touch', pointerId: 3, clientX: 60, clientY: 9 }),
      scroll: (h) => h.fire(h.doc, 'scroll', { target: h.doc.querySelector('.watch-row__scroll') }),
    })) {
      const h = load({ coarse: true });
      const pic = h.link('resume').querySelector('.watch-lead__pic');
      h.fire(h.doc, 'pointerdown capture', { target: pic, pointerType: 'touch', isPrimary: true, pointerId: 3, clientX: 9, clientY: 9 });
      await h.pass(100);
      leave(h, pic);
      await h.pass(2000);
      out[name] = [h.title(), h.streams.length];
    }
    return out;
  },
  /* With no preview to be had, a card of the row gets a tap, never a click that plays. */
  async footFingerNoPreview() {
    const h = load({ coarse: true, api: { 'movie-1': 500 } });
    const link = h.link('resume');
    const got = [];
    link.dispatchEvent = (e) => got.push([e.type, e.pointerType, !!e.bubbles, !!e.cancelable]);
    link.click = () => got.push(['click()']);
    h.fire(h.doc, 'pointerdown capture', { target: link.querySelector('.watch-lead__pic'), pointerType: 'touch', isPrimary: true, pointerId: 3, clientX: 9, clientY: 9 });
    await h.pass(2000);
    return [h.title(), got];
  },
  async footStops() {
    const run = async (how, opts) => {
      const h = await foot('resume', opts);
      h.streams[0].playing();
      how(h);
      await h.pass(250);
      return h.streams.every((s) => s.stopped);
    };
    const press = (sel) => (h) => h.pv().querySelector(sel).click();
    return {
      away: await run((h) => h.away()),
      hidden: await run((h) => { h.doc.hidden = true; h.fire(h.doc, 'visibilitychange', {}); }),
      pagehide: await run((h) => h.winFire('pagehide')),
      folding: await run((h) => { h.away(); h.ctx.MMWatch.preview.close(); h.winFire('pagehide'); }),
      resume: await run(press('.pv__first')),
      picture: await run(press('.pv__picture')),
      card: await run((h) => h.link('resume').click()),
      newTab: await run((h) => h.fire(h.doc, 'auxclick', { target: h.pv().querySelector('.pv__first'), button: 1 })),
      tv: await run(press('[data-play-on]'), { tvs: true }),
    };
  },
  /* What a press on the playing card leaves of it, and whether the server's stream has ended. */
  async footPressed() {
    const run = async (how, opts) => {
      const h = await foot('resume', opts);
      h.streams[0].playing();
      how(h);
      await h.pass(250);
      return [h.streams[0].stopped, h.pv().querySelectorAll('video').length, ...footLook(h)];
    };
    const press = (sel) => (h) => h.pv().querySelector(sel).click();
    const on = (type, over) => (h) => h.fire(h.doc, type, { target: h.pv().querySelector('.pv__first'), button: 0, ...over });
    return {
      resume: await run(press('.pv__first')),
      picture: await run(press('.pv__picture')),
      card: await run((h) => h.link('resume').click()),
      middle: await run(on('auxclick', { button: 1 })),
      newTab: await run(on('click', { metaKey: true })),
      // As a finger's tap that puts the card in the lead is: it plays nothing.
      heldBack: await run(on('click', { defaultPrevented: true })),
      tv: await run(press('[data-play-on]'), { tvs: true }),
    };
  },
  /* Leaving the page stops it there and then, also while it folds back. */
  async footHidesWhileFolding() {
    const h = await foot('resume');
    h.away();
    await h.pass(120);
    const folding = h.doc.querySelectorAll('.pv').length;
    h.winFire('pagehide');
    return [folding, h.streams[0].stopped];
  },
  /* A card on its way out has its stream a moment longer: leaving, or a full play, ends it too. */
  async footGoingOut() {
    const run = async (out, then) => {
      const h = await foot('resume');
      h.streams[0].playing();
      out(h);
      const early = h.streams[0].stopped;
      then(h);
      return [early, h.streams[0].stopped];
    };
    const fade = (h) => h.winFire('resize');
    const hand = (h) => { h.pv().querySelector('[data-preview-more]').click(); h.doc.querySelector('.pv-menu [data-act="details"]').click(); };
    const leave = (h) => h.winFire('pagehide');
    const play = (h) => h.link('resume').click();
    return {
      fadingLeft: await run(fade, leave),
      handedLeft: await run(hand, leave),
      fadingPlayed: await run(fade, play),
      handedPlayed: await run(hand, play),
    };
  },
  async footPlayPressedEarly() {
    const h = load();
    await h.rest('resume', 500);
    h.link('resume').click();
    await h.pass(2000);
    return h.streams.length;
  },
  async footGone() {
    const h = await foot('resume');
    h.streams[0].playing();
    h.streams[0].gone();
    await h.pass(5000);
    const out = { after: footLook(h), title: h.title(), iframe: !!h.frame(), tried: h.streams.length };
    soundButton(h).click();
    out.again = h.streams.length;
    h.away();
    await h.pass(1000);
    await h.rest('resume', 1200);
    out.nextHover = h.streams.length;
    // It fails before the reply is there, which draws the preview's buttons anew.
    const late = await foot('resume', { api: { 'movie-1': undefined } });
    late.streams[0].gone();
    late.waiting['movie-1'](FILM);
    await late.pass(500);
    out.late = [late.text('.pv__text'), late.streams.length];
    return out;
  },
  async footNotByItself() {
    const out = {};
    for (const [name, opts] of Object.entries({ reduced: { reduced: true }, saving: { saveData: true }, off: { store: { 'mm.watch.hover-trailers': 'off' } } })) {
      const h = await foot('resume', opts);
      const own = h.streams.length;
      soundButton(h).click();
      out[name] = [own, h.streams.length, !!h.frame()];
    }
    const h = await foot('resume');
    h.pv().querySelector('[data-preview-more]').click();
    h.doc.querySelector('.pv-menu [data-act="trailers"]').click();
    out.switched = [h.streams[0].stopped, h.store['mm.watch.hover-trailers']];
    return out;
  },
  async footDismiss() {
    const h = await foot('resume');
    const pressed = [];
    h.doc.body.addEventListener('click', (e) => { const b = e.target.closest('[data-watch-dismiss]'); if (b) pressed.push([b.getAttribute('data-watch-dismiss'), b.getAttribute('data-mark-name'), b.hasAttribute('data-up-next')]); });
    h.pv().querySelector('[data-preview-more]').click();
    const items = h.doc.querySelectorAll('.pv-menu [data-act]').map((b) => b.getAttribute('data-act'));
    const node = h.pv();
    h.doc.querySelector('.pv-menu [data-act="dismiss"]').click();
    /* Where it stands: its card is about to go, so there is none to fold into. */
    const faded = ['is-fading', 'is-open'].map((c) => node.classList.contains(c));
    await h.pass(500);
    return { items: items.filter((i) => i !== 'trailers'), pressed, faded, stopped: h.streams[0].stopped };
  },
  async footBusy() {
    const busy = (h) => soundButton(h).getAttribute('aria-busy') === 'true';
    const h = await foot('resume', { reduced: true });
    const out = { before: busy(h) };
    soundButton(h).click();
    out.pressed = busy(h);
    h.streams[0].playing();
    out.playing = busy(h);
    const failed = await foot('resume', { reduced: true });
    soundButton(failed).click();
    failed.streams[0].gone();
    out.failed = busy(failed);
    const own = await foot('resume');
    out.byItself = busy(own);
    soundButton(own).click();
    out.pressedWhileLoading = busy(own);
    const film = await trailer();
    soundButton(film).click();
    out.trailer = busy(film);
    return out;
  },
  /* Scrolled open: its stream goes along, and ends once the page has its own picture. */
  async footScrolled() {
    const h = await foot('resume');
    h.streams[0].playing();
    await h.scroll([40, 40, 40, 40]);
    for (let i = 0; i < 400 && !h.steps.includes('open'); i++) await h.pass(4);
    const moved = [h.steps.includes('open'), h.streams[0].stopped, h.origins[0].poster];
    h.fire(h.ttl.querySelector('.ttl__hero'), 'load');
    await h.pass(400);
    return { moved, after: h.streams[0].stopped };
  },
  async playOn() {
    const on = async (id, opts) => {
      const h = load(opts);
      await h.rest(id);
      const b = h.pv().querySelector('[data-play-on]');
      return b && [b.getAttribute('data-play-on'), b.getAttribute('tabindex')];
    };
    const h = load({ tvs: true });
    await h.rest('film');
    const dialog = h.doc.createElement('dialog');
    dialog.className = 'play-on';
    dialog.setAttribute('open', '');
    dialog.addEventListener('keydown', (ev) => ev.stopPropagation());
    h.doc.body.appendChild(dialog);
    const e = h.key('Escape', dialog);
    return { film: await on('film', { tvs: true }), next: await on('going', { tvs: true }), outside: await on('outside', { tvs: true }), without: await on('film', {}), underSheet: [e.defaultPrevented, h.title()] };
  },
  // The episode Play plays is another once the title is marked; a sheet that is open goes on with its own.
  async playOnMarked() {
    const h = load({ tvs: true });
    await h.rest('film');
    const on = () => h.pv().querySelectorAll('[data-play-on]').map((b) => b.getAttribute('data-play-on'));
    const mark = async (href) => {
      h.answers['movie-1'] = { ...FILM, play: { ...FILM.play, href } };
      h.doc.dispatchEvent(new h.ctx.CustomEvent('mm:watch-marked', { detail: { ref: 'movie-1', refs: ['movie-1'] } }));
      await h.pass(50);
      return on();
    };
    const same = h.pv().querySelector('[data-play-on]');
    const out = { unmoved: (await mark('/watch/play/1')) && h.pv().querySelector('[data-play-on]') === same };
    out.moved = await mark('/watch/play/2');
    h.pv().querySelector('[data-play-on]').setAttribute('aria-expanded', 'true');
    out.sheetOpen = await mark('/watch/play/3');
    return out;
  },
  // What is done in the sheet, and the remote over the preview.
  async playOnOver() {
    const out = {};
    for (const how of ['input', 'scroll']) {
      const h = load({ tvs: true });
      await h.rest('film');
      const dialog = h.doc.createElement('dialog');
      dialog.className = 'play-on';
      const field = dialog.appendChild(h.doc.createElement('input'));
      h.doc.body.appendChild(dialog);
      h.fire(h.doc, how, { target: how === 'input' ? field : dialog });
      await h.pass(50);
      out[how] = h.title();
    }
    const h = load({ tvs: true });
    await h.rest('film');
    const remote = h.doc.body.appendChild(h.doc.createElement('div'));
    remote.id = 'tv-remote';
    const e = h.key('Escape', remote);
    h.changed();
    await h.pass(50);
    return { ...out, escape: e.stopped, under: h.title() };
  },
  async rate() {
    const h = load({ ratings: true });
    await h.rest('film');
    const out = { first: rateLook(h), stops: h.pv().querySelectorAll('a, button').filter((n) => n.getAttribute('tabindex') !== '-1').length };
    pressRate(h);
    out.open = rateLook(h)[0];
    h.pv().querySelectorAll('.rate--lift .rate__b')[0].click();
    await h.pass(500);
    out.loved = rateLook(h);
    await h.pass(100);
    out.folded = rateLook(h)[0];
    pressRate(h);
    out.levels = h.pv().querySelectorAll('.rate__b').map((b) => b.getAttribute('aria-checked'));
    h.fire(h.pv().querySelector('.rate--lift'), 'mouseleave');
    await h.pass(300);
    h.fire(h.pv().querySelector('.rate--lift'), 'mouseenter');
    await h.pass(1000);
    out.back = rateLook(h)[0];
    h.fire(h.pv().querySelector('.rate--lift'), 'mouseleave');
    await h.pass(500);
    out.left = rateLook(h)[0];
    const rest = h.pv().querySelectorAll('button').filter((n) => n.getAttribute('aria-label') === 'Rate')[0];
    h.fire(rest, 'mouseenter');
    await h.pass(100);
    out.crossed = rateLook(h)[0];
    await h.pass(100);
    out.rested = rateLook(h)[0];
    pressRate(h); // which has just opened by itself
    out.own = rateLook(h)[0];
    h.pv().querySelectorAll('.rate__b')[2].click();
    await h.pass(50);
    return { ...out, after: rateLook(h), rates: h.rates, title: h.title() };
  },
  /* The levels opened again while the save is on its way. */
  async stripAgain() {
    const save = {};
    const h = load({ ratings: true, saving: new Promise((r) => { save.done = r; }) });
    await h.rest('film');
    pressRate(h);
    h.pv().querySelectorAll('.rate__b')[0].click();
    await h.pass(700);
    pressRate(h);
    save.done({ media_type: 'movie', tmdb_id: 1 });
    await h.pass(50);
    return [h.rates.length, rateLook(h)[0]];
  },
  /* What a title not in the library offers while its preview is on its way, where films cannot be downloaded. */
  async waitingWithoutRadarr() {
    const h = load({ pageData: { can_download: { movie: false, show: true } }, api: { 'tmdb-movie-9': undefined, 'tmdb-tv-7': undefined } });
    const offered = () => [...h.pv().querySelectorAll('.pv__waiting')].map((n) => n.textContent.trim());
    await h.rest('outside', 900);
    const film = offered();
    h.over(h.doc.body);
    await h.pass(900);
    await h.rest('show', 900);
    return { film, show: offered() };
  },
  /* The levels opened before the reply is there. */
  async stripEarly() {
    const h = load({ ratings: true, api: { 'movie-1': undefined } });
    await h.rest('film', 900);
    pressRate(h);
    h.waiting['movie-1'](FILM);
    await h.pass(50);
    return [h.text('.pv__text'), rateLook(h)[0]];
  },
  /* How many sets a page that has shown previews still paints. */
  async setsLeft() {
    const h = load({ ratings: true });
    let sets = 0;
    const mount = h.ctx.MM.ratings.mount;
    h.ctx.MM.ratings.mount = (ref, o) => { const set = mount(ref, o); const own = set.destroy; sets += 1; set.destroy = () => { sets -= 1; own(); }; return set; };
    await h.rest('film');
    const open = sets;
    h.away();
    await h.pass(1500);
    return [open, sets];
  },
  /* A pick whose card has no TMDB title, and a film the server says cannot be rated while its levels are open. */
  async cannotRate() {
    const pick = load({ ratings: true, api: { 'rec-5': FILM } });
    await pick.rest('pick', 900);
    const asked = {};
    const h = load({ ratings: true, reading: new Promise((r) => { asked.done = r; }) });
    await h.rest('film');
    pressRate(h);
    asked.done({ ratings: { 'movie-1': { level: null, rateable: false } } });
    await h.pass(50);
    h.away();
    await h.pass(1500);
    await h.rest('film');
    const rate = (p) => p.pv().querySelectorAll('button').filter((n) => n.getAttribute('aria-label') === 'Rate').length;
    return { pick: rate(pick), again: rate(h) };
  },
  async stripNotRateable() {
    const asked = {};
    const h = load({ ratings: true, reading: new Promise((r) => { asked.done = r; }) });
    await h.rest('film');
    pressRate(h);
    asked.done({ ratings: { 'movie-1': { level: null, rateable: false } } });
    await h.pass(50);
    const look = rateLook(h);
    return [look[0], look[3]];
  },
  async ratedBefore() {
    const h = load({ ratings: true, level: -1 });
    await h.rest('film');
    const none = load({ ratings: true, unrateable: true });
    await none.rest('film');
    return [rateLook(h), rateLook(none)[3]];
  },
  /* The save fails with the preview open, and after it has gone. */
  async rateFails() {
    const out = [];
    for (const away of [false, true]) {
      const h = load({ ratings: true, noRating: true });
      await h.rest('film');
      pressRate(h);
      h.pv().querySelectorAll('.rate__b')[0].click();
      if (away) h.winFire('pagehide');
      await settle();
      out.push([h.toasts.length, away ? null : rateLook(h).slice(1, 3)]);
    }
    return out;
  },
  /* The mouse on a card's caption, over its open levels, and on its picture once a level was given. */
  async offPicture() {
    const out = [];
    const on = async (change) => {
      const h = load();
      const card = h.doc.querySelector('#film');
      const at = change(card) || h.link('film');
      h.over(at);
      h.over(at, { clientX: h.x - 6 });
      await h.pass(900);
      out.push(h.title());
    };
    await on((card) => card.querySelector('.watch-card__sub'));
    await on((card) => card.querySelector('.card-tool'));
    await on((card) => card.classList.add('is-lifted'));
    await on((card) => card.classList.add('is-quiet'));
    await on(() => null);
    return out;
  },
  async passing() {
    const h = load();
    for (const id of ['film', 'other', 'third', 'outside']) { h.over(h.link(id)); await h.pass(120); }
    h.away();
    await h.pass(2000);
    return { gets: h.gets, open: h.title() };
  },
  async opens() {
    const h = load();
    await h.rest('film');
    const stops = h.pv().querySelectorAll('a, button').filter((n) => n.getAttribute('tabindex') !== '-1').length;
    return {
      gets: h.gets, title: h.title(), meta: h.pv().querySelectorAll('.pv__meta').map((n) => n.textContent), text: h.text('.pv__text'),
      play: h.pv().querySelector('.pv__first').getAttribute('href'), hiddenFromReaders: h.pv().getAttribute('aria-hidden'), stops,
    };
  },
  // On a window under 1000px wide the preview is at its narrowest, and still says the RT score.
  async opensNarrow() {
    const h = load();
    h.ctx.innerWidth = 900;
    await h.rest('film');
    return { w: h.pv().style.width, meta: h.pv().querySelector('.pv__meta').textContent };
  },
  async leftBeforeReply() {
    const h = load({ api: { 'movie-1': undefined }, deaf: true });
    await h.rest('film', 450);
    const asked = h.gets.slice();
    h.away();
    await h.pass(100);
    h.waiting['movie-1'](FILM);
    await h.pass(1000);
    const open = h.title();
    await h.rest('film', 900);
    return { asked, aborted: h.aborted.slice(0, 1), open, askedAgain: h.gets.length };
  },
  async slow() {
    const h = load({ api: { 'movie-1': undefined } });
    await h.rest('film', 700);
    const early = { title: h.title(), text: h.text('.pv__text'), skels: h.pv().querySelectorAll('.skel').length > 0 };
    const n = h.pv();
    h.waiting['movie-1'](FILM);
    await h.pass(50);
    return { early, same: h.pv() === n, text: h.text('.pv__text'), skels: h.pv().querySelectorAll('.skel').length };
  },
  async failed() {
    const h = load({ api: { 'movie-1': 502 } });
    await h.rest('film', 900);
    const open = h.title();
    h.away();
    await h.pass(1000);
    await h.rest('film', 900);
    const soon = h.gets.length;
    h.away();
    await h.pass(61000);
    await h.rest('film', 900);
    return { open, soon, later: h.gets.length };
  },
  async slowThenFailed() {
    const h = load({ api: { 'movie-1': undefined } });
    const get = h.ctx.MM.api.get;
    let fail;
    h.ctx.MM.api.get = () => new Promise((_r, reject) => { fail = reject; });
    await h.rest('film', 800);
    const before = h.title();
    fail(new Error('down'));
    await h.pass(1000);
    h.ctx.MM.api.get = get;
    return { before, after: h.title(), layers: h.doc.querySelectorAll('.pv').length };
  },
  async refused() {
    const h = load({ api: { 'movie-1': 429 } });
    await h.rest('film', 900);
    await h.rest('other', 900);
    const soon = h.gets.slice();
    h.away();
    await h.pass(61000);
    await h.rest('other', 900);
    return { soon, later: h.gets.slice() };
  },
  // A mark told by several refs, the library's not the first, while the preview is open.
  async markedByRefs() {
    const h = load();
    await h.rest('film');
    h.doc.dispatchEvent(new h.ctx.CustomEvent('mm:watch-marked', { detail: { ref: 'tmdb-movie-1', refs: ['tmdb-movie-1', 'movie-1'] } }));
    await h.pass(1000);
    return h.gets.length;
  },
  async cached() {
    const h = load();
    const again = async () => { h.away(); await h.pass(1000); await h.rest('film'); return h.gets.length; };
    await h.rest('film');
    const out = { first: h.gets.length, second: await again() };
    h.doc.dispatchEvent(new h.ctx.CustomEvent('mm:watch-marked', { detail: { ref: 'movie-1', refs: ['movie-1'] } }));
    out.marked = await again();
    h.doc.dispatchEvent(new h.ctx.CustomEvent('mm:title-changed', { detail: { ref: 'movie-1' } }));
    out.changed = await again();
    h.away();
    await h.pass(301000);
    await h.rest('film');
    out.stale = h.gets.length;
    return out;
  },
  async oneAtATime() {
    const h = load({ api: { 'movie-1': undefined } });
    await h.rest('film', 700);
    await h.rest('other', 900);
    h.waiting['movie-1'](FILM);
    await h.pass(100);
    return { gets: h.gets, aborted: h.aborted, title: h.title(), layers: h.doc.querySelectorAll('.pv').length };
  },
  async pressed() {
    const h = load({ api: { 'movie-1': undefined } });
    await h.rest('film', 450);
    h.fire(h.doc, 'pointerdown', { target: h.link('film') });
    h.waiting['movie-1'](FILM);
    await h.pass(1500);
    return { open: h.title(), aborted: h.aborted };
  },
  // A card of Recommended's top row grows into a preview of its own: this one stays shut, under
  // a mouse at rest and a finger held alike, and nothing is asked for it.
  async topPick() {
    const h = load();
    h.doc.querySelector('#ownPick').classList.add('rec-top__card');
    await h.rest('ownPick', 2000);
    const poster = h.link('ownPick').querySelector('.watch-card__poster');
    h.fire(h.doc, 'pointerdown capture', { target: poster, pointerType: 'touch', isPrimary: true, pointerId: 3, clientX: 9, clientY: 9 });
    await h.pass(2000);
    return { gets: h.gets, open: h.title() };
  },
  async touch() {
    const h = load();
    h.over(h.link('film'), { pointerType: 'touch' });
    h.over(h.link('film'), { pointerType: 'touch' });
    await h.pass(2000);
    const coarse = load({ coarse: true });
    await coarse.rest('film', 2000);
    return [h.gets, coarse.gets];
  },
  async scrolled() {
    const h = load();
    await h.rest('film');
    h.fire(h.doc, 'scroll', { target: h.doc });
    const open = h.title();
    h.over(h.link('other'));
    await h.pass(100);
    h.over(h.link('other'));
    await h.pass(1500);
    const tooSoon = h.title();
    await h.rest('other');
    return { open, tooSoon, later: h.title() };
  },
  async stillMouse() {
    const h = load();
    h.over(h.link('film'));
    h.away();
    await h.pass(1000);
    // A card moved under a mouse that has not.
    h.over(h.link('other'), { clientX: h.x });
    await h.pass(1500);
    return h.gets;
  },
  async keys() {
    const out = {};
    for (const key of ['Escape', 'Tab', 'a']) {
      const h = load();
      await h.rest('film');
      h.key(key, h.doc.body);
      out[key] = h.title();
    }
    return out;
  },
  async covered() {
    const h = load();
    const menu = h.doc.body.appendChild(build(h.doc, ['div', { class: 'watch-keep-menu is-open' }]));
    await h.rest('film', 900);
    menu.remove();
    const menuOpen = h.gets.slice();
    h.doc.documentElement.classList.add('has-ttl');
    await h.rest('film', 900);
    h.doc.documentElement.className = 'is-grid-moving';
    await h.rest('film', 900);
    return [menuOpen, h.gets];
  },
  /* A card of the detail's own, such as its collection's, with the detail open: its preview opens over
     the detail, Escape closes it before the detail, a scroll over it scrolls the detail but a pinch
     zooms, and none opens under the detail's own menu. */
  async inDetail() {
    const h = load();
    h.ttl.appendChild(build(h.doc, ['div', { class: 'watch-row__scroll' }, card('coll', 'Orbit', { ref: 'movie-2' })]));
    h.doc.documentElement.classList.add('has-ttl');
    await h.rest('coll');
    const over = !!h.pv() && h.pv().classList.contains('pv--ttl');
    const title = h.title();
    const scrolled = h.wheel(120);
    const top = h.ttl.scrollTop;
    h.ttl.scrollTop = 0;
    await h.pass(400);
    await h.rest('coll');
    const esc = h.key('Escape', h.ttl);
    const escClosed = h.title() === null;
    await h.pass(400);
    await h.rest('coll');
    const pinch = h.wheel(40, { ctrlKey: true });
    h.away();
    await h.pass(400);
    const menu = h.ttl.appendChild(build(h.doc, ['div', { id: 'title-sheet' }]));
    await h.rest('coll');
    const underMenu = h.title();
    menu.remove();
    return { title, over, scrolled, top, escClosed, escTaken: esc.stopped, pinch, underMenu };
  },
  /* Over a settled preview of a detail's own card, a scroll notch down opens that card as it does on a page;
     one up, or one before the preview has settled, scrolls the detail. */
  async inDetailWheel() {
    const out = {};
    for (const [name, wait, dy] of [['notch', 1100, 120], ['early', 600, 120], ['up', 1100, -120]]) {
      const h = load({ reduced: true });
      h.ttl.appendChild(build(h.doc, ['div', { class: 'watch-row__scroll' }, card('coll', 'Orbit', { ref: 'movie-2' })]));
      h.doc.documentElement.classList.add('has-ttl');
      h.ttl.scrollTop = 300;
      let opened = 0;
      h.link('coll').addEventListener('click', () => { opened++; });
      await h.rest('coll', wait);
      const kept = h.wheel(dy);
      await h.pass(50);
      out[name] = { kept, opened, top: h.ttl.scrollTop };
    }
    return out;
  },
  async hidden() {
    const h = await trailer();
    const before = !!h.frame();
    h.doc.hidden = true;
    h.fire(h.doc, 'visibilitychange', {});
    return { before, layers: h.doc.querySelectorAll('.pv').length, frame: !!h.frame() };
  },
  async follows() {
    const h = load({ api: { 'tmdb-movie-9': { ...FILM, ref: 'movie-1', library_ref: 'movie-1' } } });
    await h.rest('outside');
    return { gets: h.gets, play: h.pv().querySelector('.pv__first').getAttribute('href') };
  },
  async hostile() {
    const h = load({ api: { 'movie-1': { ...FILM, backdrop_url: 'https://evil.example/x.jpg', trailer_key: 'x" onload=', play: { label: 'Play', href: 'javascript:alert(1)' } },
      'tmdb-movie-9': { ...OUTSIDE, download: { ...OUTSIDE.download, request: { url: '//evil.example/', body: {} } } } } });
    await h.rest('film');
    await h.pass(3000);
    const out = { first: !!h.pv().querySelector('.pv__first'), trailer: !!h.pv().querySelector('.pv__trailerbtn'),
      pictures: h.pv().querySelectorAll('.pv__art').map((n) => n.getAttribute('src')) };
    const art = h.pv().querySelector('.pv__art');
    art.onerror();
    out.then = h.pv().querySelectorAll('img').map((n) => n.getAttribute('src')).filter((s) => /evil/.test(s));
    await h.rest('outside', 900);
    h.pv().querySelector('.pv__first').click();
    out.posts = h.posts;
    return out;
  },
  // The panel is at most 480 wide, so a big screen does not ask for a bigger backdrop.
  async artOnABigScreen() {
    const h = load();
    h.ctx.innerWidth = 1920;
    h.ctx.devicePixelRatio = 2;
    await h.rest('film');
    return h.pv().querySelectorAll('.pv__art').map((n) => n.getAttribute('src'));
  },
  // The banner's own title reuses the picture the banner already loaded.
  async artOfTheBanner() {
    const h = load();
    const banner = build(h.doc, ['img', { class: 'watch-banner__bg watch-banner__bg--art', src: '/api/poster/1?kind=art' }]);
    banner.currentSrc = '/api/poster/1?kind=art&w=1920';
    h.doc.body.appendChild(banner);
    await h.rest('film');
    return h.pv().querySelectorAll('.pv__art').map((n) => n.getAttribute('src'));
  },
  async trailerWaits() {
    const h = load();
    await h.rest('film', 600);
    await h.pass(900);
    const early = !!h.frame();
    await h.pass(400);
    return { early, src: h.frame().getAttribute('src'), sandbox: h.frame().getAttribute('sandbox'), shown: h.pv().classList.contains('is-playing') };
  },
  async trailerPlays() {
    const h = await trailer();
    h.message({ event: 'onStateChange', info: 1 }, { origin: 'https://evil.example' });
    h.message({ event: 'onStateChange', info: 1 }, { source: {} });
    const forged = h.pv().classList.contains('is-playing');
    h.message({ event: 'infoDelivery', info: { playerState: 1 } });
    const playing = h.pv().classList.contains('is-playing');
    const label = () => h.pv().querySelector('.pv__trailerbtn').getAttribute('aria-label');
    const before = label();
    h.pv().querySelector('.pv__trailerbtn').click();
    const on = label();
    await h.pass(6000);
    const stillThere = !!h.frame();
    h.message({ event: 'onStateChange', info: 0 });
    return { forged, playing, before, on, said: h.said, stillThere, ended: !h.frame() && !h.pv().classList.contains('is-playing') };
  },
  async trailerLeft() {
    const h = await trailer();
    h.away();
    await h.pass(150);
    const said = h.said.map((s) => s[0]);
    await h.pass(1000);
    return { said, frame: !!h.frame() };
  },
  async trailerBad() {
    const out = {};
    for (const [name, spoil] of [['error', (h) => h.message({ event: 'onError', info: 150 })], ['blocked', (h) => h.message({ event: 'onAutoplayBlocked' })], ['stuck', (h) => h.pass(4100)]]) {
      const h = await trailer();
      await spoil(h);
      const gone = !h.frame() && h.title() === 'Fieldwork';
      h.away();
      await h.pass(1000);
      await h.rest('film', 3000);
      out[name] = [gone, !!h.frame()];
    }
    return out;
  },
  async trailerNot() {
    const out = {};
    for (const [name, opts] of Object.entries({ plain: {}, reduced: { reduced: true }, saving: { saveData: true }, off: { store: { 'mm.watch.hover-trailers': 'off' } },
      none: { api: { 'movie-1': { ...FILM, trailer_key: null } } } })) {
      const h = load(opts);
      await h.rest('film', 600);
      await h.pass(3000);
      out[name] = !!h.frame();
    }
    return out;
  },
  async switchOff() {
    const h = await trailer();
    h.pv().querySelector('[data-preview-more]').click();
    h.doc.querySelector('.pv-menu [data-act="trailers"]').click();
    const off = { frame: !!h.frame(), kept: h.store['mm.watch.hover-trailers'] };
    h.away();
    await h.pass(1000);
    await h.rest('other', 600);
    await h.pass(3000);
    return { ...off, next: !!h.frame(), title: h.title() };
  },
  async download() {
    const h = load();
    const said = [];
    const films = [];
    h.doc.addEventListener('mm:title-changed', (e) => { said.push([e.detail.ref, e.detail.download_state]); films.push(e.detail.tmdb_ref); });
    await h.rest('outside');
    h.doc.getElementById('outside').setAttribute('data-tmdb-ref', 'tmdb-movie-9');
    const go = h.pv().querySelector('.pv__first');
    go.click();
    go.click();
    await h.pass(50);
    return { posts: h.posts, said, films, now: h.text('.pv__first') };
  },
  async downloadKept() {
    const h = load({ post: 409, setup: 'It can’t be searched for yet.' });
    await h.rest('outside');
    h.pv().querySelector('.pv__first').click();
    await h.pass(50);
    return h.toasts;
  },
  // Somebody else's ask has it on its way; and one refused for a reason a viewer may act on.
  async downloadSaid() {
    const film = { ...OUTSIDE, download: { ...OUTSIDE.download, mail: 'on' } };
    const cases = {
      joined: { reply: { ok: true, joined: true, message: '\u2018Salt\u2019 is already on its way.' } },
      refused: { post: 403, says: 'Only an admin can bring it back.' },
    };
    const out = {};
    for (const [name, opts] of Object.entries(cases)) {
      const h = load({ ...opts, api: { 'tmdb-movie-9': film } });
      await h.rest('outside');
      h.pv().querySelector('.pv__first').click();
      await h.pass(50);
      out[name] = h.toasts;
    }
    return out;
  },
  // A lost film on a card: its disk is away, then its file is there again. Nothing is on its way.
  async lostUnchanged() {
    const film = { ...OUTSIDE, now: nowOf({ plex: { note: 'Its file is lost.', badge: 'B', request: { url: '/again', body: {} } } }) };
    const cases = {
      away: { post: 409, data: { unchanged: true, message: 'The disk is away.' }, says: 'The disk is away.' },
      back: { reply: { ok: true, back: true, message: 'It is there again.' } },
    };
    const out = {};
    for (const [name, opts] of Object.entries(cases)) {
      const h = load({ ...opts, api: { 'tmdb-movie-9': film } });
      const told = [];
      h.doc.addEventListener('mm:title-changed', (e) => told.push(e.detail.download_state));
      await h.rest('outside');
      const go = h.pv().querySelector('.pv__first');
      const offered = go.textContent;
      go.click();
      await h.pass(50);
      out[name] = { offered, toasts: h.toasts, told, again: h.pv().querySelector('.pv__first').getAttribute('aria-disabled') !== 'true' };
    }
    return out;
  },
  async downloadFails() {
    const out = {};
    for (const status of [500, 409]) {
      const h = load({ post: status });
      await h.rest('outside');
      h.pv().querySelector('.pv__first').click();
      await h.pass(50);
      const label = h.text('.pv__first');
      const again = h.pv().querySelector('.pv__first').getAttribute('aria-disabled') !== 'true';
      out[status] = [label, again, h.toasts.length];
    }
    return out;
  },
  // What a failed download is told as, to a viewer, who is not told which service failed, and to an admin.
  async downloadFailsToast() {
    const out = {};
    for (const admin of [false, true]) {
      const h = load({ post: 500, says: 'Radarr is full.', ...(admin ? { pageData: { is_admin: true, can_download: { movie: true, show: true } } } : {}) });
      await h.rest('outside');
      h.pv().querySelector('.pv__first').click();
      await h.pass(50);
      out[admin ? 'admin' : 'viewer'] = h.toasts;
    }
    return out;
  },
  // A refusal that is final (a 4xx but 429) carries no try again; a viewer is not told which service refused it.
  async downloadFails4xx() {
    const out = {};
    const cases = { bare: [404, undefined], named: [404, 'The download service doesn’t know this show.'], again: [429, 'That request was just sent. Wait a moment before trying again.'] };
    for (const admin of [false, true]) {
      for (const [name, [post, says]] of Object.entries(cases)) {
        const h = load({ post, says, ...(admin ? { pageData: { is_admin: true, can_download: { movie: true, show: true } } } : {}) });
        await h.rest('outside');
        h.pv().querySelector('.pv__first').click();
        await h.pass(50);
        out[(admin ? 'admin ' : 'viewer ') + name] = h.toasts;
      }
    }
    return out;
  },
  /* The button and the line of a preview for each way a title can stand, for a viewer and an admin. */
  async standings() {
    const stands = {
      none: OUTSIDE,
      looking: { ...OUTSIDE, now: nowOf({ item: way('searching') }) },
      downloading: { ...OUTSIDE, now: nowOf({ item: way('downloading', { percent: 34.6, minutes: 12 }) }) },
      held: { ...FILM, ref: 'tmdb-movie-9', title: 'Salt' },
      stuck: { ...OUTSIDE, now: nowOf({ item: way('needs_attention') }) },
      partly: showOf([{ number: 1, in_library: true }, { number: 2, in_library: false }], { tracked: true }),
      off: { ...OUTSIDE, now: nowOf({ outage: 'off' }) },
    };
    const out = {};
    for (const admin of [false, true]) {
      for (const [name, data] of Object.entries(stands)) {
        const h = load({ pageData: { is_admin: admin }, api: { 'tmdb-movie-9': data, 'tmdb-tv-7': data } });
        await h.rest(data.ref === 'tmdb-tv-7' ? 'show' : 'outside', 1000);
        const first = h.pv().querySelector('.pv__first');
        out[(admin ? 'admin ' : '') + name] = [h.text('.pv__first'), h.text('.pv__line'), first && first.getAttribute('href')];
      }
    }
    return out;
  },
  /* While setup lacks something: said before a press, after it, and by a preview asked anew. */
  async setup() {
    const SAID = 'It can’t be searched for yet.';
    const kept = nowOf({ setup: SAID, item: way('searching') });
    const h = load({ reply: { setup: SAID }, after: kept });
    await h.rest('outside');
    h.pv().querySelector('.pv__first').click();
    await h.pass(50);
    const say = (x) => [x.text('.pv__first'), x.text('.pv__line')];
    const reloaded = load({ api: { 'tmdb-movie-9': { ...OUTSIDE, now: kept } } });
    await reloaded.rest('outside', 1000);
    return { after: say(h), reloaded: say(reloaded) };
  },
  /* What Get sends for a whole show, and for one season of it. */
  async asks() {
    const press = async (data, pick) => {
      const h = load({ api: { 'tmdb-tv-7': data } });
      await h.rest('show', 1000);
      const label = h.text(pick);
      h.pv().querySelector(pick).click();
      await h.pass(50);
      return [label, h.posts.map((p) => p[1])];
    };
    return {
      whole: await press(showOf([{ number: 1, in_library: false }, { number: 2, in_library: false }]), '.pv__first'),
      oneOfNew: await press(showOf([{ number: 1, in_library: true }, { number: 2, in_library: false }]), '.pv__first'),
      rest: await press(showOf([{ number: 1, in_library: true }, { number: 2, in_library: false }, { number: 3, in_library: false }], { tracked: true }), '.pv__first'),
      fromLine: await press(showOf([{ number: 1, in_library: true }, { number: 2, in_library: false }], { tracked: true }), '.pv__line .ttl-link'),
    };
  },
  async after() {
    const h = load();
    await h.rest('outside');
    h.pv().querySelector('.pv__first').click();
    await h.pass(20000);
    const open = [h.text('.pv__first'), h.nows.length];
    const shut = load();
    await shut.rest('outside');
    shut.pv().querySelector('.pv__first').click();
    shut.winFire('blur');
    shut.doc.hidden = true;
    shut.fire(shut.doc, 'visibilitychange', {});
    await shut.pass(20000);
    const lost = load({ nowFails: true });
    await lost.rest('outside');
    lost.pv().querySelector('.pv__first').click();
    await lost.pass(50);
    lost.pv().querySelector('.pv__first').click();
    await lost.pass(50);
    return { open, shut: shut.nows, lost: lost.posts.length };
  },
  /* The title page's sheet lies over the cards: no preview opens under it. */
  async underTheSheet() {
    const h = load();
    h.doc.body.appendChild(build(h.doc, ['div', { id: 'title-sheet' }]));
    await h.rest('film', 1000);
    return { gets: h.gets, open: !!h.pv() };
  },
  async going() {
    const h = load({ api: { 'show-2': undefined } });
    await h.rest('going', 900);
    const first = h.pv().querySelector('.pv__first');
    const out = { gets: h.gets, label: first.textContent, href: first.getAttribute('href') };
    h.waiting['show-2']({ ...FILM, kind: 'show', library_ref: 'show-2', title: 'The Long Coast', season_count: 3, play: { label: 'Resume S2 · E4', href: '/x' } });
    await h.pass(50);
    out.where = h.pv().querySelectorAll('.pv__meta')[1].textContent;
    const asked = [];
    h.doc.addEventListener('click', (e) => { ['data-mark-toggle', 'data-watch-dismiss', 'data-mark-name', 'aria-pressed'].forEach((a) => { if (e.target.hasAttribute(a) && !e.target.hasAttribute('data-preview-more')) asked.push([a, e.target.getAttribute(a)]); }); });
    const menu = () => h.pv().querySelector('[data-preview-more]').click();
    menu();
    out.menu = h.doc.querySelectorAll('.pv-menu .watch-keep-menu__item').map((n) => n.textContent);
    h.away();
    await h.pass(1000);
    out.pinned = h.title();
    h.doc.querySelector('.pv__eye').click();
    menu();
    h.doc.querySelector('.pv-menu [data-act="dismiss"]').click();
    out.asked = asked;
    out.closed = h.title();
    return out;
  },
  async like() {
    const h = load({ api: { 'show-2': { ...FILM, kind: 'show', library_ref: 'show-2', title: 'The Long Coast' } }, ratings: true });
    const asked = [];
    await h.rest('going', 900);
    const menu = () => { h.pv().querySelector('[data-preview-more]').click(); return h.doc.querySelectorAll('.pv-menu .watch-keep-menu__item').map((n) => n.textContent)[0]; };
    const out = { without: menu() };
    h.pv().querySelector('[data-preview-more]').click();
    h.ctx.MMWatch.search = { canLike: () => true, like: (...args) => asked.push(args) };
    out.first = menu();
    h.doc.querySelector('.pv-menu [data-act="like"]').click();
    return Object.assign(out, { asked, open: h.title() });
  },
  /* The menu hangs beside the preview, outside it: it is marked while its preview is over the search sheet. */
  async menuOverSearch() {
    const h = load();
    const grid = h.doc.querySelector('#watch-browse');
    const opened = async (id) => {
      await h.rest(id);
      h.pv().querySelector('[data-preview-more]').click();
      const menu = h.doc.querySelector('.pv-menu');
      const seen = [h.title(), !menu.hidden, !!menu.closest('.pv'), menu.classList.contains('pv-menu--over')];
      h.pv().querySelector('[data-preview-more]').click();
      h.away();
      await h.pass(1000);
      return seen;
    };
    grid.classList.add('watch-sheet');
    const over = await opened('film');
    grid.classList.remove('watch-sheet');
    return { over, page: await opened('other') };
  },
  /* The search sheet makes the page under it inert, as search.js does, the rows only hidden:
     the menu of a preview over it is still in reach, and so are the shared Keep menu and the preview.
     A dialog over the sheet takes the preview out of reach again. */
  async menuUnderSheet() {
    const h = load({ modals: true });
    const bar = h.doc.body.insertBefore(h.doc.createElement('header'), h.doc.body.firstChild);
    const grid = h.doc.querySelector('#watch-browse');
    grid.classList.add('watch-sheet');
    h.ctx.MM.inertPage.hold(bar, [grid], () => [h.doc.querySelector('.pv-layer')]);
    await h.rest('film');
    const more = h.pv().querySelector('[data-preview-more]');
    more.click();
    const inert = (n) => { for (let a = n; a; a = a.parentNode) if (a.inert) return true; return false; };
    const menu = h.doc.querySelector('.pv-menu');
    const out = { open: !menu.hidden, menu: inert(menu), keep: inert(h.doc.querySelector('#watch-keep-menu')), preview: inert(more) };
    const dialog = h.doc.body.appendChild(h.doc.createElement('div'));
    h.ctx.MM.inertPage.hold(dialog);
    out.underDialog = [inert(menu), inert(more)];
    h.ctx.MM.inertPage.release(dialog);
    out.dialogGone = [inert(menu), inert(more)];
    return out;
  },
  /* The menu opened again after it was left scrolled down, as the ticked trailers item had it:
     it starts at its top, where its first item is. */
  async menuOpensAtTop() {
    const h = load({ api: { 'movie-1': { ...FILM, keep_allowed: true, leaving: { keep_id: 5 } } } });
    await h.rest('film');
    const more = h.pv().querySelector('[data-preview-more]');
    more.click();
    const menu = h.doc.querySelector('.pv-menu');
    menu.scrollTop = 15;
    more.click();
    more.click();
    return [!menu.hidden, menu.scrollTop, h.doc.activeElement === menu.querySelector('.watch-keep-menu__item')];
  },
  async details() {
    const h = load({ api: { 'show-2': { ...FILM, kind: 'show', library_ref: 'show-2' } } });
    await h.rest('going', 900);
    h.pv().querySelector('[data-preview-more]').click();
    h.doc.querySelector('.pv-menu [data-act="details"]').click();
    return { opened: h.details, open: h.title() };
  },
  // A card with no poster: its preview stands in with the card's tint and kind until a wide picture comes.
  async standIn() {
    const h = load();
    const box = h.link('show').querySelector('.watch-card__poster');
    box.querySelector('img').remove();
    [['data-tint', '3'], ['data-tv', ''], ['data-noart', '']].forEach(([name, value]) => box.setAttribute(name, value));
    await h.rest('show');
    const pic = h.pv().querySelector('.pv__picture');
    return [pic.getAttribute('data-tint'), pic.hasAttribute('data-tv'), pic.hasAttribute('data-noart')];
  },
  async picture() {
    const h = load();
    await h.rest('film');
    let pressed = 0;
    h.link('film').addEventListener('click', () => { pressed += 1; });
    h.pv().querySelector('.pv__picture').click();
    h.pv().querySelector('.pv__text').click();
    const e = { target: h.pv().querySelector('.pv__picture'), button: 0, metaKey: true, preventDefault() { pressed = 'held'; } };
    h.pv().querySelector('.pv__shell').listeners.click.forEach((fn) => fn(e));
    return pressed;
  },
  async art() {
    const h = load();
    await h.rest('film');
    const srcs = [];
    for (;;) {
      const art = h.pv().querySelector('img.pv__art');
      if (!art) break;
      srcs.push(art.getAttribute('src'));
      art.onerror();
    }
    return { srcs, standIn: !!h.pv().querySelector('.pv__standin') };
  },
  async pick() {
    const reply = { ...OUTSIDE, ref: 'rec-5', reason: 'You finished Fieldwork.' };
    const h = load({ api: { 'rec-5': undefined } });
    await h.rest('pick', 800);
    const held = !!h.pv().querySelector('.pv__reason');
    h.waiting['rec-5'](reply);
    await h.pass(50);
    return { held, reason: h.text('.pv__reason') };
  },
  /* A person's own pick says why they will like it, not what the AI first wrote of it. */
  async ownPickWhy() {
    const reply = { ...OUTSIDE, ref: 'pick-8', reason: 'A crew on a station.', why: 'You loved Orbit, and this is as tense.' };
    const h = load({ api: { 'pick-8': reply } });
    await h.rest('ownPick', 800);
    return { reason: h.text('.pv__reason') };
  },
  /* A card Watch next shows for another reason says it in its own words, under its own label, not the AI's. */
  async otherWhy() {
    const h = load({ api: { 'tmdb-movie-11': { ...OUTSIDE, ref: 'tmdb-movie-11' } } });
    await h.rest('trending', 800);
    const box = h.pv().querySelector('.pv__reason');
    const said = { reason: h.text('.pv__reason'), ai: !!box.querySelector('.ai-label'), icon: box.querySelector('.pv__label use').getAttribute('href') };
    h.pv().querySelector('[data-preview-more]').click();
    h.doc.querySelector('.pv-menu [data-act="details"]').click();
    // The title's page marks a reason it is given as the AI's.
    return { ...said, given: h.origins[0].why };
  },
  /* A card the AI picked in a search: why, from the card, before the reply and after it, and on to its page. */
  async aiWhy() {
    const h = load({ api: { 'tmdb-movie-9': undefined } });
    await h.rest('aiPick', 800);
    const early = h.text('.pv__reason');
    h.waiting['tmdb-movie-9']({ ...OUTSIDE, ref: 'tmdb-movie-9' });
    await h.pass(50);
    const late = h.text('.pv__reason');
    h.pv().querySelector('[data-preview-more]').click();
    h.doc.querySelector('.pv-menu [data-act="details"]').click();
    return { early, late, why: h.origins[0].why };
  },
  /* The page moves on, with a preview open and with one about to. */
  async movedOn() {
    const h = load();
    await h.rest('film');
    const before = h.title();
    h.ctx.MMWatch.preview.close();
    const after = [h.title(), h.link('film').classList.contains('is-previewed'), h.doc.querySelector('.pv').classList.contains('is-fading')];
    await h.pass(1000);
    const layers = h.doc.querySelectorAll('.pv').length;
    h.over(h.link('third'));
    await h.pass(100);
    h.ctx.MMWatch.preview.close();
    await h.pass(1500);
    return { before, after, layers, gets: h.gets };
  },
  async heldPick() {
    const h = load({ api: { 'rec-6': { ...FILM, ref: 'movie-3', library_ref: 'movie-3', reason: 'You finished Fieldwork.' } } });
    await h.rest('held');
    const reason = h.text('.pv__reason');
    h.pv().querySelector('[data-preview-more]').click();
    h.doc.querySelector('.pv-menu [data-act="details"]').click();
    return { gets: h.gets, reason, opened: h.details, pick: h.origins[0].pick, kind: h.origins[0].kind };
  },
  /* Escape over a grid, from the page, from the search box and with a menu of the preview's open. */
  async escapeInGrid() {
    const out = {};
    for (const from of ['page', 'search', 'menu']) {
      const h = load({ grid: true });
      let backs = 0;
      let cleared = 0;
      const search = h.doc.querySelector('#watch-search');
      search.addEventListener('keydown', (e) => { if (e.key === 'Escape') { cleared++; e.preventDefault(); } });
      h.ctx.scrollTo = h.ctx.scrollBy = () => {};
      h.ctx.MMWatch.grid.open({ id: 'movies', title: 'Movies', cards: [build(h.doc, card('ingrid', 'In grid', { ref: 'movie-1' }))], next: null, instant: true, back: () => { backs++; } });
      h.doc.querySelector('.watch-all__head').getBoundingClientRect = () => ({ bottom: 0 });
      await h.rest('ingrid');
      if (from === 'menu') h.pv().querySelector('[data-preview-more]').click();
      const seen = [h.title()];
      const steps = from === 'menu' ? 3 : 2;
      for (let i = 0; i < steps; i++) {
        const e = h.key('Escape', from === 'search' ? search : h.doc.body);
        seen.push([h.title(), e.defaultPrevented, backs, cleared]);
        await h.pass(100);
      }
      out[from] = seen;
    }
    return out;
  },
  async escapeComposing() {
    const h = load();
    await h.rest('film');
    const e = h.key('Escape', h.doc.body, { isComposing: true });
    return [h.title(), e.defaultPrevented];
  },
  /* An Escape a layer over the preview has already taken, then one nobody has. */
  async escapeTaken() {
    const h = load();
    await h.rest('film');
    const taken = h.key('Escape', h.doc.body, { defaultPrevented: true });
    const out = [[h.title(), taken.stopped]];
    const free = h.key('Escape', h.doc.body);
    out.push([h.title(), free.defaultPrevented]);
    return out;
  },
  async layer() {
    const h = load();
    await h.rest('film');
    return [h.pv().parentNode.className, h.pv().parentNode.parentNode === h.doc.body];
  },
  /* The focus left in the preview by a menu, with the ways out of it: Escape, a scroll and a tab that is hidden. */
  async focusBack() {
    const out = {};
    for (const how of ['escape', 'scroll', 'hidden', 'menuOpen']) {
      const h = load({ api: { 'movie-1': { ...FILM, keep_allowed: true, leaving: { keep_id: 5 } } } });
      await h.rest('film');
      h.pv().querySelector('[data-preview-more]').focus();
      if (how === 'menuOpen') h.pv().querySelector('[data-preview-more]').click();
      if (how === 'escape') h.key('Escape', h.doc.body);
      if (how === 'scroll' || how === 'menuOpen') h.fire(h.doc, 'scroll', { target: h.doc });
      if (how === 'hidden') { h.doc.hidden = true; h.fire(h.doc, 'visibilitychange', {}); }
      out[how] = h.doc.activeElement === h.link('film');
    }
    return out;
  },
  async focusElsewhere() {
    const h = load();
    h.doc.querySelector('#watch-search').focus();
    await h.rest('film');
    h.key('Escape', h.doc.body);
    return h.doc.activeElement.id;
  },
  /* Its card goes: taken out, or hidden with the view it is in. */
  async cardGone() {
    const out = {};
    for (const how of ['removed', 'hidden', 'stays']) {
      const h = await trailer();
      const before = h.title();
      if (how === 'removed') h.doc.querySelector('#film').remove();
      if (how === 'hidden') h.link('film').getClientRects = () => [];
      h.changed();
      const n = h.doc.querySelector('.pv');
      out[how] = [before, h.title(), n.classList.contains('is-fading'), n.classList.contains('is-open')];
      await h.pass(1000);
      out[how].push(!!h.frame(), h.watchers());
    }
    return out;
  },
  /* Closed by a key once its card has gone, before the page's change is told. */
  async escapeAfterGone() {
    const h = load();
    await h.rest('film');
    const set = [];
    h.pv().style.setProperty = (name, value) => set.push(name);
    h.doc.querySelector('#film').remove();
    h.key('Escape', h.doc.body);
    return [h.doc.querySelector('.pv').classList.contains('is-fading'), set];
  },
  /* Each way the page closes it: what is left then, how it goes, and what is left in the end. */
  async waysOut() {
    const out = {};
    const ways = {
      back: (h) => h.winFire('popstate'),
      resize: (h) => h.winFire('resize'),
      typing: (h) => h.fire(h.doc, 'input', { target: h.doc.querySelector('#watch-search') }),
      mouseOut: (h) => h.fire(h.doc.documentElement, 'pointerleave', {}),
      drag: (h) => h.fire(h.doc, 'dragstart', {}),
      pagehide: (h) => h.winFire('pagehide'),
    };
    for (const how of Object.keys(ways)) {
      const h = await trailer();
      const before = h.title();
      ways[how](h);
      const n = h.doc.querySelector('.pv');
      const then = !n ? 'gone' : n.classList.contains('is-fading') ? 'fades' : n.classList.contains('is-open') ? 'stays' : 'folds';
      const lifted = h.link('film').classList.contains('is-previewed');
      await h.pass(400);
      out[how] = [before, then, lifted, h.doc.querySelectorAll('.pv').length, !!h.frame()];
      // Called off too while it is only about to open.
      const armed = load();
      armed.over(armed.link('film'));
      armed.over(armed.link('film'), { clientX: armed.x - 6 });
      await armed.pass(200);
      ways[how](armed);
      await armed.pass(1500);
      out[how].push(armed.gets.length);
    }
    return out;
  },
  /* The mouse leaves for a menu of the preview's that hangs past the window. */
  async mouseOutPinned() {
    const h = load();
    await h.rest('film');
    h.pv().querySelector('[data-preview-more]').click();
    h.fire(h.doc.documentElement, 'pointerleave', {});
    return h.title();
  },
  /* A press that opens the detail: on its own card, on another's. */
  async cardPressed() {
    const out = {};
    for (const id of ['film', 'other']) {
      const h = load();
      await h.rest('film');
      h.link(id).addEventListener('click', () => h.ctx.MMWatch.detail.open('x', {}));
      h.link(id).click();
      const n = h.doc.querySelector('.pv');
      const handed = n.classList.contains('is-handed');
      await h.pass(400);
      out[id] = [handed, h.title(), h.doc.querySelectorAll('.pv').length];
    }
    return out;
  },
  async reopened() {
    const h = load();
    await h.rest('film');
    const n = h.pv();
    h.away();
    await h.pass(150);
    const folding = [h.title(), n.classList.contains('is-open')];
    h.over(h.link('film'));
    const back = [h.pv() === n, h.link('film').classList.contains('is-previewed')];
    await h.pass(1000);
    return { folding, back, later: h.pv() === n && n.classList.contains('is-settled'), layers: h.doc.querySelectorAll('.pv').length, gets: h.gets.length };
  },
  /* Still on one card when the time is up, but crossing it fast; then at rest. */
  async crossingFast() {
    const h = load();
    h.over(h.link('film'));
    await h.pass(300);
    h.over(h.link('film'), { clientX: 100 });
    await h.pass(40);
    h.over(h.link('film'), { clientX: 180 });
    await h.pass(60);
    const fast = h.gets.length;
    await h.pass(1000);
    return { fast, atRest: h.title() };
  },
  async noRoom() {
    const at = (left, top, w, hgt) => ({ left, top, width: w, height: hgt, right: left + w, bottom: top + hgt });
    const out = {};
    const boxes = { whole: at(0, 100, 150, 225), mostlyLeft: at(-80, 100, 150, 225), mostlyRight: at(1210, 100, 150, 225), mostlyUnder: at(0, 720, 150, 225), justOver: at(-70, 100, 150, 225) };
    for (const [name, box] of Object.entries(boxes)) {
      const h = load();
      h.link('film').querySelector('.watch-card__poster').getBoundingClientRect = () => box;
      await h.rest('film', 900);
      out[name] = h.title();
    }
    const h = load();
    h.ctx.innerHeight = 30;
    h.link('film').querySelector('.watch-card__poster').getBoundingClientRect = () => at(0, 8, 10, 10);
    await h.rest('film', 900);
    out.tooTall = [h.title(), h.doc.querySelectorAll('.pv').length];
    return out;
  },
  async dialogWhileArmed() {
    const h = load();
    h.over(h.link('film'));
    h.over(h.link('film'), { clientX: h.x - 6 });
    await h.pass(200);
    h.doc.body.appendChild(build(h.doc, ['div', { class: 'modal-backdrop' }]));
    await h.pass(1500);
    return h.gets;
  },
  async focusKept() {
    const h = load();
    await h.rest('film');
    let held = false;
    h.pv().listeners.mousedown.forEach((fn) => fn({ preventDefault() { held = true; } }));
    return held;
  },
  /* What is left to run after each end of a trailer. */
  async trailerTimers() {
    const ends = {
      left: (h) => h.away(),
      switchedOff: (h) => { h.pv().querySelector('[data-preview-more]').click(); h.doc.querySelector('.pv-menu [data-act="trailers"]').click(); },
      ended: (h) => h.message({ event: 'onStateChange', info: 0 }),
      error: (h) => h.message({ event: 'onError', info: 150 }),
      hidden: (h) => { h.doc.hidden = true; h.fire(h.doc, 'visibilitychange', {}); },
    };
    const out = {};
    for (const [name, end] of Object.entries(ends)) {
      const h = await trailer();
      const running = h.timers();
      end(h);
      await h.pass(1000);
      out[name] = [running, h.timers()];
    }
    const h = load();
    await h.rest('film', 600);
    h.away();
    await h.pass(500);
    out.beforeItStarts = [h.timers(), !!h.frame()];
    return out;
  },
  /* A trailer's frame that loads after the preview stopped leaves nothing polling. */
  async trailerLoadAfterStop() {
    const h = load();
    await h.rest('film', 600);
    await h.pass(1250);
    const frame = h.frame();
    const started = h.timers();
    h.ctx.MMWatch.preview.close();
    await h.pass(1000);
    const stopped = h.timers();
    frame.listeners.load.forEach((fn) => fn());
    return { started, stopped, after: h.timers(), gone: !h.frame() };
  },
  /* The view changes under a mouse at rest, and the browser says where it is: nothing opens until it moves. */
  async viewChanged() {
    const out = {};
    const views = {
      fresh: async () => {},
      // The mouse was moved over the detail, which closes; or where the page did not see it.
      detail: async (h) => {
        h.doc.documentElement.classList.add('has-ttl');
        h.over(h.doc.body, { clientX: 500 });
        h.doc.documentElement.classList.remove('has-ttl');
      },
      back: async (h) => { h.over(h.doc.body, { clientX: 400 }); h.winFire('popstate'); },
      moved: async (h) => { h.over(h.doc.body, { clientX: 400 }); h.ctx.MMWatch.preview.close(); },
    };
    for (const name of Object.keys(views)) {
      const h = load();
      if (name !== 'fresh') h.over(h.doc.body);
      await views[name](h);
      await h.pass(1000);
      h.over(h.link('film'), { clientX: 500 });
      h.over(h.link('film'), { clientX: 500 });
      await h.pass(1500);
      const still = h.title();
      h.over(h.link('film'), { clientX: 501 });
      await h.pass(1500);
      out[name] = [still, h.title()];
    }
    return out;
  },
  /* Two seasons of one show leaving: each card that shows the show, what its preview offers and keeps. */
  async seasonsLeaving() {
    const reply = { ...FILM, ref: 'show-2', kind: 'show', library_ref: 'show-2', title: 'The Long Coast', keep_allowed: true, leaving: { days: 3, keep_id: '203', season: 3 },
      leaving_seasons: [{ days: 3, keep_id: '203', season: 3 }, { days: 9, keep_id: '202', season: 2 }] };
    const h = load({ api: { 'show-2': reply } });
    const out = {};
    for (const id of ['season2', 'season3', 'wholeShow', 'going', 'onAnother', 'keptSeason']) {
      await h.rest(id, 900);
      h.pv().querySelector('[data-preview-more]').click();
      const item = h.doc.querySelector('.pv-menu [data-act="keep"]');
      out[id] = [item && item.textContent, h.text('.pv__leaving')];
      h.key('Escape', h.doc.body);
      h.key('Escape', h.doc.body);
      h.away();
      await h.pass(1000);
    }
    return { ...out, gets: h.gets };
  },
  /* Over a grid, whose header stands under the nav: cards clear of it, half under it, and over the rows again. */
  async underGridHead() {
    const at = (top) => ({ left: 400, top, width: 150, height: 225, right: 550, bottom: top + 225 });
    const out = {};
    for (const [name, top] of Object.entries({ clear: 130, justOver: 60, mostlyUnder: -10 })) {
      const h = load({ grid: true });
      h.ctx.scrollTo = h.ctx.scrollBy = () => {};
      h.ctx.MMWatch.grid.open({ id: 'movies', title: 'Movies', cards: [build(h.doc, card('ingrid', 'In grid', { ref: 'movie-1' }))], next: null, instant: true, back: () => {} });
      h.doc.querySelector('.watch-all__head').getBoundingClientRect = () => ({ left: 0, top: 52, width: 1280, height: 64, right: 1280, bottom: 116 });
      h.link('ingrid').querySelector('.watch-card__poster').getBoundingClientRect = () => at(top);
      const size = Object.getOwnPropertyDescriptor(Node.prototype, 'offsetHeight');
      Object.defineProperty(Node.prototype, 'offsetHeight', { configurable: true, get: () => 400 });
      await h.rest('ingrid', 900);
      out[name] = h.pv() ? h.pv().style['--pv-to'] : null;
      Object.defineProperty(Node.prototype, 'offsetHeight', size);
    }
    return out;
  },
  /* Cards at the window's left and right edges. */
  async edges() {
    const out = {};
    for (const [name, left] of Object.entries({ left: 10, middle: 500, right: 1120 })) {
      const h = load();
      h.link('film').querySelector('.watch-card__poster').getBoundingClientRect = () => ({ left, top: 300, width: 150, height: 225, right: left + 150, bottom: 525 });
      await h.rest('film');
      out[name] = /translate\((-?\d+)px/.exec(h.pv().style['--pv-to'])[1];
    }
    return out;
  },
  /* What opens over the cards from the keyboard, with a trailer playing in a preview. */
  async keyboardCovers() {
    const out = {};
    const ways = {
      details: (h) => h.ctx.MMWatch.detail.open('movie-9', {}),
      dialog: (h) => h.doc.body.appendChild(build(h.doc, ['div', { class: 'modal-backdrop' }])),
      menu: (h) => h.doc.body.appendChild(build(h.doc, ['div', { class: 'watch-keep-menu is-open' }])),
      ownMenu: (h) => h.pv().querySelector('[data-preview-more]').click(),
      nothing: () => {},
    };
    for (const how of Object.keys(ways)) {
      const h = await trailer();
      ways[how](h);
      h.changed();
      await h.pass(500);
      out[how] = [h.title(), !!h.frame()];
    }
    return out;
  },
  /* A press on the card, told of by the page before the preview has heard it. */
  async pressedThenTold() {
    const h = load();
    await h.rest('film');
    h.link('film').addEventListener('click', () => { h.ctx.MMWatch.detail.open('movie-1', {}); h.changed(); });
    h.link('film').click();
    return h.doc.querySelector('.pv').classList.contains('is-handed');
  },
  /* An admin action that has started or failed has changed nothing. */
  async adminNotDone() {
    const h = load();
    await h.rest('film');
    for (const phase of ['busy', 'failed']) h.doc.dispatchEvent(new h.ctx.CustomEvent('mm:watch-admin', { detail: { phase, id: '', showRk: '1' } }));
    await h.pass(50);
    const asked = h.gets.length;
    h.doc.dispatchEvent(new h.ctx.CustomEvent('mm:watch-admin', { detail: { phase: 'done', id: '', showRk: '1' } }));
    await h.pass(50);
    return [asked, h.gets.length];
  },
  /* A mark while its title's preview is open, while its reply is on the way, and one that cannot be asked about. */
  async marked() {
    const going = { ...FILM, play: { label: 'Resume', href: '/watch/play/1?resume=1', progress_pct: 28, minutes_left: 83 } };
    const says = (h) => [h.text('.pv__first'), h.pv().querySelector('.pv__first').getAttribute('href'), h.pv().querySelectorAll('.pv__meta')[1].textContent, h.pv().querySelectorAll('.pv__progress').length];
    const mark = (h, ref) => h.doc.dispatchEvent(new h.ctx.CustomEvent('mm:watch-marked', { detail: { ref, refs: [ref] } }));
    const out = {};
    let h = load({ api: { 'movie-1': going } });
    const poster = h.link('film').querySelector('.watch-card__poster');
    const bar = poster.appendChild(build(h.doc, ['progress', { class: 'watch-bar', value: '28' }]));
    await h.rest('film');
    out.before = says(h);
    const n = h.pv();
    mark(h, 'movie-2');
    await h.pass(50);
    out.another = h.gets.length;
    h.answers['movie-1'] = FILM;
    bar.remove();
    mark(h, 'movie-1');
    await h.pass(50);
    out.marked = [...says(h), h.pv() === n, h.pv().querySelectorAll('.pv__art').length];
    h.answers['movie-1'] = going;
    poster.appendChild(bar);
    mark(h, 'movie-1');
    await h.pass(50);
    out.undone = says(h);
    h.answers['movie-1'] = 502;
    mark(h, 'movie-1');
    await h.pass(500);
    out.failed = h.title();
    h = load({ api: { 'movie-1': undefined } });
    await h.rest('film', 450);
    const first = h.waiting['movie-1'];
    h.answers['movie-1'] = FILM;
    mark(h, 'movie-1');
    first(going);
    await h.pass(1000);
    out.onItsWay = says(h);
    return out;
  },
  /* A title queued elsewhere while the reply about it is on the way. */
  /* What the preview says of a download as it goes, and once all of it is in. */
  async queuedOnItsWay() {
    const h = load({ api: { 'tmdb-movie-9': undefined } });
    await h.rest('outside', 450);
    const first = h.waiting['tmdb-movie-9'];
    h.answers['tmdb-movie-9'] = { ...OUTSIDE, now: nowOf({ item: way('queued') }) };
    h.doc.dispatchEvent(new h.ctx.CustomEvent('mm:title-changed', { detail: { ref: 'tmdb-movie-9', download_state: 'queued' } }));
    first(OUTSIDE);
    await h.pass(1000);
    return h.text('.pv__first');
  },
  /* The card is lifted when it closes: it folds to the card's box as it settles, not the lifted one. */
  async foldsToSettledCard() {
    const h = load();
    const poster = h.link('film').querySelector('.watch-card__poster');
    poster.getBoundingClientRect = () => ({ left: 100, top: 300, width: 154.5, height: 231.75, right: 254.5, bottom: 531.75 });
    Object.defineProperty(poster, 'offsetWidth', { value: 150 });
    Object.defineProperty(poster, 'offsetHeight', { value: 225 });
    await h.rest('film');
    const open = h.doc.querySelector('.pv');
    const opening = open.style['--pv-from'];
    h.fire(h.doc.documentElement, 'pointerleave', {});
    return { opening, closing: open.style['--pv-from'] };
  },
  /* Many titles rested on: the first is asked about again, the latest is still held. */
  async many() {
    const api = {};
    for (let i = 0; i < 120; i++) api['movie-' + (100 + i)] = FILM;
    const h = load({ api });
    const row = h.doc.querySelector('.watch-row__scroll');
    const visit = async (i) => { if (!h.doc.querySelector('#m' + i)) row.appendChild(build(h.doc, card('m' + i, 'M' + i, { ref: 'movie-' + (100 + i) }))); await h.rest('m' + i, 450); h.away(); await h.pass(400); };
    for (let i = 0; i < 120; i++) await visit(i);
    const asked = h.gets.length;
    await visit(119);
    const latest = h.gets.length - asked;
    await visit(0);
    return { asked, latest, first: h.gets.length - asked - latest };
  },
  /* A short push over the preview, let go of; then one that goes on. */
  async scrolledOpen() {
    const h = load();
    await h.rest('film', 1100);
    const kept = await h.scroll([8, 8, 8, 8]);
    const near = h.places[h.places.length - 1];
    const far = h.title();
    await h.pass(900);
    const back = { steps: h.steps.splice(0), kept: kept.every(Boolean), followed: near > 0 && near < 0.1, under: far, open: h.title(), hint: !!h.pv().querySelector('.pv__hint'), still: h.places[h.places.length - 1] };
    await h.scroll([30, 30, 30, 30, 30]);
    const asked = h.steps.slice();
    await h.pass(700);
    h.away();
    h.doc.documentElement.classList.remove('has-ttl');
    await h.pass(1500);
    await h.rest('other', 1100);
    return { back, early: asked, steps: h.steps, live: h.title(), hint: !!h.pv().querySelector('.pv__hint') };
  },
  /* How many px open it by itself: let go of, and with the hand still on its way. */
  async scrollOpens() {
    const out = {};
    for (const px of [139, 140]) {
      const h = load();
      await h.rest('film', 1100);
      h.wheel(px - 100);
      await h.pass(12);
      h.wheel(100);
      await h.pass(1500);
      out[px] = h.steps.includes('open');
    }
    const h = load();
    await h.rest('film', 1100);
    await h.scroll([70, 70]);
    for (let i = 0; i < 7; i++) { h.wheel(1); await h.pass(100); }
    return { ...out, byItself: h.steps.includes('open') };
  },
  /* A card drawn as a download's (.dw__link) opens and scrolls open as a poster does. */
  async downloadingCards() {
    const dw = (id, cls, ref) => ['article', { class: cls, id },
      ['a', { class: 'dw__link', href: ref ? '/#title=' + ref : '/?dl=1', ...(ref ? { 'data-title-ref': ref, 'data-kind': 'movie' } : { 'data-dl-open': '' }) },
        ['img', { class: 'dw__art', src: '/img/wide.jpg' }],
        ['span', { class: 'dw__text' }, ['span', { class: 'dw__title' }, 'Orbit'], ['span', { class: 'dw__line' }, ['strong'], ['span']]]]];
    const out = {};
    for (const [id, node] of [['row', dw('row', 'watch-card dw', 'movie-2')], ['noTitle', dw('noTitle', 'watch-card dw', '')]]) {
      const h = load();
      h.doc.querySelector('.watch-row__scroll').appendChild(build(h.doc, node));
      const on = h.doc.querySelector('#' + id + ' .dw__title');
      h.over(on);
      h.over(on, { clientX: h.x - 6 });
      await h.pass(1100);
      const title = h.title();
      if (title) {
        await h.scroll([70, 70]);
        for (let i = 0; i < 7; i++) { h.wheel(1); await h.pass(100); }
      }
      out[id] = { title, gets: h.gets, opened: h.steps.filter((s) => /^draw|^open/.test(s)) };
    }
    return out;
  },
  /* What says a scroll over it is not its own: each is let through, and draws nothing. */
  async pagesScroll() {
    const out = {};
    const at = async (name, before, over, wait = 1100) => {
      const h = load({ ratings: true });
      await h.rest('film', wait);
      if (before) await before(h);
      const kept = await h.scroll([20, 20, 20], over);
      out[name] = [kept.some(Boolean), h.steps.some((s) => /draw/.test(s))];
    };
    await at('up', null, { deltaY: -20 });
    await at('tooSoon', null, {}, 750);
    await at('zooming', null, { ctrlKey: true });
    await at('menuOpen', (h) => h.pv().querySelector('[data-preview-more]').setAttribute('aria-expanded', 'true'));
    await at('levelsOpen', pressRate);
    await at('under way', async (h) => { for (let i = 0; i < 12; i++) { h.wheel(10, { target: h.doc.body }); await h.pass(100); } });
    const h = load();
    await h.rest('film', 1100);
    out.beside = [h.wheel(40, { target: h.doc.body }), h.steps.some((s) => /draw/.test(s))];
    return out;
  },
  /* More sideways than down: the row goes with it, with no snapping to pull it back, and the preview goes. */
  async scrolledSideways() {
    const h = load();
    const row = h.doc.querySelector('.watch-row__scroll');
    Object.assign(row, { scrollLeft: 100, scrollWidth: 5000, clientWidth: 1000 });
    await h.rest('film', 1100);
    const kept = [];
    const snaps = [];
    for (let i = 0; i < 5; i++) {
      kept.push(h.wheel(1, { deltaX: 3 }));
      snaps.push(row.style.scrollSnapType);
      await h.pass(100);
    }
    const left = row.scrollLeft;
    const drawn = h.steps.some((s) => /draw/.test(s));
    h.fire(h.doc, 'scroll', { target: row });
    const open = h.title();
    // Gone, the row has the rest of the scroll itself, which is not snapped before its end.
    for (let i = 0; i < 4; i++) {
      h.wheel(1, { deltaX: 3, target: row });
      snaps.push(row.style.scrollSnapType);
      await h.pass(100);
      snaps.push(row.style.scrollSnapType);
    }
    await h.pass(400);
    return { left, kept: kept.every(Boolean), snaps: [...new Set(snaps)], after: row.style.scrollSnapType, drawn, open };
  },
  /* Quick notches sideways, the first over a preview and the rest over the cards it leaves: a card each,
     the row's snapping kept. */
  async notchedSideways() {
    const out = {};
    for (const [name, over] of [['px', { deltaX: 100 }], ['lines', { deltaX: 3, deltaMode: 1 }]]) {
      const h = load();
      const row = h.doc.querySelector('.watch-row__scroll');
      const asked = [];
      Object.assign(row, { scrollLeft: 0, scrollWidth: 5000, clientWidth: 1000, scrollTo: (o) => asked.push([o.left, o.behavior]) });
      row.children.forEach((n, i) => { n.offsetLeft = 24 + i * 164; });
      await h.rest('film', 1100);
      const card = row.children[2];
      const snaps = [];
      for (let i = 0; i < 4; i++) {
        h.wheel(0, { ...over, target: i ? card : h.pv() });
        snaps.push(row.style.scrollSnapType || '');
        await h.pass(120);
      }
      out[name] = { asked, snaps: [...new Set(snaps)] };
    }
    return out;
  },
  /* Small steps sideways over a preview, either way: once they stop, the row goes on to the card they were
     going to, never back. */
  async smallStepsOn() {
    const out = {};
    for (const [way, from, dx] of [['right', 100, 3], ['left', 400, -3]]) {
      const h = load();
      const row = h.doc.querySelector('.watch-row__scroll');
      const asked = [];
      Object.assign(row, { scrollLeft: from, scrollWidth: 5000, clientWidth: 1000, scrollTo: (o) => { asked.push([o.left, o.behavior]); } });
      row.children.forEach((n, i) => { n.offsetLeft = 24 + i * 164; });
      await h.rest('film', 1100);
      for (let i = 0; i < 5; i++) { h.wheel(0, { deltaX: dx }); await h.pass(12); }
      await h.pass(1000);
      out[way] = { left: row.scrollLeft, asked, snap: row.style.scrollSnapType };
    }
    return out;
  },
  /* Once it is open, what is left of the push, a push that speeds up again, and a fresh one. */
  async momentum() {
    const run = async (after) => {
      const h = load();
      await h.rest('film', 1100);
      await h.scroll([40, 40, 40, 40]);
      for (let d = 40; !h.steps.includes('open'); d *= 0.9) await h.scroll([d], { target: h.ttl });
      const kept = await after(h);
      await h.pass(800);
      return [Math.round(h.ttl.scrollTop), kept.every(Boolean), h.ttl.listeners.wheel.length];
    };
    const fall = async (h) => { const dys = []; for (let d = 20; d > 1; d *= 0.87) dys.push(d); return h.scroll(dys, { target: h.ttl }); };
    return {
      left: await run(fall),
      reads: (await run((h) => h.scroll(Array(60).fill(9), { target: h.ttl })))[0] > 100,
      fresh: await run(async (h) => { await fall(h); await h.pass(500); return h.scroll([30], { target: h.ttl }); }),
    };
  },
  /* A hard flick whose events a busy page hears as one after a pause: what is left of it after the
     page opens does not scroll it, as notches would. Notches of 53 px do read on. */
  async flickNotNotches() {
    const run = async (first, rest, gap) => {
      const h = load();
      await h.rest('film', 1100);
      h.wheel(first);
      await h.pass(100);
      for (const dy of rest) {
        h.wheel(dy, h.steps.includes('open') ? { target: h.ttl } : {});
        await h.pass(gap);
      }
      await h.pass(800);
      return Math.round(h.ttl.scrollTop);
    };
    const tail = []; for (let d = 80; d > 1; d *= 0.93) tail.push(Math.round(d));
    return { flick: await run(20, tail, 12), notches: (await run(53, [53, 53, 53, 53, 53, 53, 53, 53], 120)) > 0 };
  },
  /* Turned back on its way: by the hand, by Escape, and by what ends it at once. */
  async scrolledBack() {
    const out = {};
    const run = async (name, how, wait = 900) => {
      const h = load();
      await h.rest('film', 1100);
      await h.scroll([30, 30, 30, 30]);
      await how(h);
      if (wait) await h.pass(wait);
      out[name] = [h.steps.filter((s) => !/ahead/.test(s)).join(), h.title()];
    };
    await run('hand', (h) => h.scroll([-30, -30, -30, -30, -30]));
    await run('escape', (h) => { out.stopped = h.key('Escape', h.doc.body).stopped; return h.scroll([60, 60, 60]); });
    await run('back', (h) => h.winFire('popstate'), 0);
    await run('resize', (h) => h.winFire('resize'), 0);
    await run('hidden', (h) => { h.doc.hidden = true; h.fire(h.doc, 'visibilitychange'); }, 0);
    await run('card', (h) => { h.doc.querySelector('#film').remove(); h.changed(); }, 0);
    // Its own page's scroll and the mouse's leaving do not.
    await run('scroll', (h) => { h.fire(h.doc, 'scroll', { target: h.ttl }); h.fire(h.doc.documentElement, 'pointerleave'); return h.scroll([30]); });
    return out;
  },
  /* A press on its way takes it there, and presses nothing. */
  async pressedOnItsWay() {
    const h = load();
    await h.rest('film', 1100);
    await h.scroll([20]);
    h.doc.listeners['pointerdown capture'].forEach((fn) => fn({ button: 0, target: h.ttl }));
    const e = { target: h.ttl, detail: 1, prevented: false, stopped: false, preventDefault() { e.prevented = true; }, stopPropagation() { e.stopped = true; } };
    h.doc.listeners['click capture'].forEach((fn) => fn(e));
    await h.pass(700);
    const next = { ...e, prevented: false, preventDefault() { next.prevented = true; }, stopPropagation() {} };
    h.doc.listeners['click capture'].forEach((fn) => fn(next));
    return { open: h.steps.includes('open'), swallowed: e.prevented && e.stopped, next: next.prevented };
  },
  /* Less motion, and colours of the person's own: it opens as by a press, past the same distance. */
  async scrolledPlainly() {
    const out = [];
    for (const opts of [{ reduced: true }, { forced: true }]) {
      const h = load(opts);
      await h.rest('film', 1100);
      const kept = await h.scroll([45, 45, 45]);
      const short = h.details.length;
      await h.scroll([10]);
      out.push([kept.every(Boolean), short, h.details, h.steps.some((s) => /draw/.test(s))]);
    }
    return out;
  },
  /* A gentle scroll on a page busy at its first frame: it opens once, and never runs back on the way. */
  async busyPage() {
    const h = load({ busy: 600 });
    await h.rest('film', 1100);
    h.wheel(20);
    await h.pass(20);
    // What the hand did meanwhile is heard a little later.
    await h.pass(100);
    await h.scroll([20, 20, 20, 20, 20, 20, 20]);
    await h.pass(1500);
    return { steps: h.steps.filter((s) => !/ahead/.test(s)), back: h.places.some((at, i) => at < h.places[i - 1]) };
  },
  /* The stage throws once the page is drawn: it is undrawn and the page opens plainly, as by a press. */
  async stageThrows() {
    const h = load({ stageThrows: true });
    await h.rest('film', 1100);
    await h.scroll([45, 45, 45]);
    await h.pass(500);
    return { steps: h.steps.filter((s) => !/ahead/.test(s)), details: h.details, drawn: h.doc.documentElement.classList.contains('has-ttl') };
  },
  /* Less motion: a notched wheel opens it, at its first notch, however far apart the notches come. */
  async plainNotches() {
    const out = [];
    for (const [opts, over, gap] of [[{ reduced: true }, {}, 250], [{ forced: true }, {}, 400], [{ reduced: true }, { deltaMode: 1 }, 250]]) {
      const h = load(opts);
      await h.rest('film', 1100);
      const first = h.wheel(over.deltaMode ? 3 : 100, over);
      const opened = h.details.length;
      await h.pass(gap);
      out.push([first, opened]);
    }
    return out;
  },
  /* Opened plainly, the rest of the scroll that opened it is kept from the page; the next one is not. */
  async plainRest() {
    const out = [];
    for (const opts of [{ reduced: true }, { forced: true }]) {
      const h = load(opts);
      await h.rest('film', 1100);
      await h.scroll([50, 50, 50]);
      const rest = await h.scroll([40, 30, 20, 10], { target: h.ttl });
      await h.pass(600);
      const next = await h.scroll([30], { target: h.ttl });
      out.push([h.details.length, rest.every(Boolean), next.some(Boolean)]);
    }
    return out;
  },
  /* The trailer plays on over the page it became, with its sound, until the person goes on. */
  async trailerGoesOn() {
    const run = async (how) => {
      const h = await trailer();
      h.message({ event: 'onStateChange', info: 1 });
      h.pv().querySelector('.pv__trailerbtn').click();
      const frame = h.frame();
      const at = frame.parentNode;
      await h.scroll([40, 40, 40, 40]);
      await h.pass(3000);
      const on = { same: h.frame() === frame && frame.parentNode === at, film: h.ttl.classList.contains('is-film'), muted: h.said.some((s) => s[0] === 'mute') };
      how(h);
      const said = h.said.some((s) => s[0] === 'mute');
      await h.pass(400);
      return { on, after: [said, !!h.frame(), h.ttl.classList.contains('is-film')] };
    };
    const scrolled = await run((h) => { h.ttl.scrollTop = 20; h.fire(h.ttl, 'scroll'); });
    return {
      on: scrolled.on,
      scrolled: scrolled.after,
      pressed: (await run((h) => h.fire(h.ttl, 'pointerdown'))).after,
      keyed: (await run((h) => h.fire(h.ttl, 'click', { detail: 0 }))).after,
      ended: (await run((h) => h.message({ event: 'onStateChange', info: 0 }))).after,
      left: (await run((h) => h.ctx.MMWatch.preview.letGo())).after.slice(1),
    };
  },
  /* The page's picture, there before the page opened, comes over the preview's from nothing, a frame on. */
  async loadedPictureFades() {
    const h = load();
    h.ttl.querySelector('.ttl__art').classList.add('is-loaded');
    await h.rest('film', 1100);
    for (const dy of [40, 40, 40, 40]) { h.wheel(dy); await h.pass(12); }
    for (let i = 0; i < 400 && !h.steps.includes('open'); i++) await h.pass(4);
    const out = [h.steps.includes('open'), h.ttl.classList.contains('is-film'), h.ttl.classList.contains('is-melting')];
    await h.pass(60);
    return out.concat(h.ttl.classList.contains('is-melting'));
  },
  /* No trailer begins on the way, and one does after it is back. */
  async noTrailerOnTheWay() {
    const h = load();
    await h.rest('film', 1150);
    for (let i = 0; i < 12; i++) { h.wheel(i % 2 ? -20 : 20); await h.pass(100); }
    const during = !!h.frame();
    await h.pass(900);
    await h.pass(1300);
    // The reply comes on the way.
    const late = load({ api: { 'movie-1': undefined } });
    await late.rest('film', 1150);
    late.wheel(20);
    late.waiting['movie-1'](FILM);
    for (let i = 0; i < 15; i++) { late.wheel(i % 2 ? -20 : 20); await late.pass(100); }
    return [during, !!h.frame(), !!late.frame()];
  },
  /* Whose page is asked for before it is opened: a film's, once its preview stands open. */
  async askedAhead() {
    const out = {};
    const run = async (name, id, opts, wait = 1000) => { const h = load(opts); await h.rest(id, wait); out[name] = h.steps; };
    await run('film', 'film');
    await run('passing', 'film', {}, 450);
    await run('show', 'show', { api: { 'tmdb-tv-7': showOf([season(1, false)]) } });
    await run('saving', 'film', { saveData: true });
    return out;
  },
  /* A trailer that keeps changing state takes longer than one that is silent. */
  async trailerBuffers() {
    const h = await trailer();
    await h.pass(3000);
    h.message({ event: 'onStateChange', info: -1 });
    await h.pass(3000);
    h.message({ event: 'onStateChange', info: 3 });
    const told = !!h.frame();
    await h.pass(3000);
    // The same state said again is no sign of life.
    h.message({ event: 'infoDelivery', info: { playerState: 3 } });
    const still = !!h.frame();
    await h.pass(1100);
    return { told, still, silent: !!h.frame() };
  },
  /* The lines of the head a level's name lies over, while the title's details are on their way and
     once they are drawn under it. The head's lines stand 30px apart from y 100 and reach x 200;
     the levels are 30px apart from 95, and their names, 20px tall, from x 120 to 220. */
  async coveredHead() {
    const h = load({ ratings: true, api: { 'movie-1': undefined } });
    await h.rest('film');
    h.doc.createRange = () => {
      let node = null;
      return {
        selectNodeContents(n) { node = n; },
        getClientRects() {
          let line = node;
          while (line.parentNode && !line.parentNode.classList.contains('pv__head')) line = line.parentNode;
          const i = line.parentNode ? line.parentNode.childNodes.indexOf(line) : -1;
          return i < 0 ? [] : [{ top: 100 + i * 30, bottom: 120 + i * 30, left: 0, right: 200 }];
        },
      };
    };
    pressRate(h);
    const levels = h.pv().querySelectorAll('.rate--lift .rate__b');
    levels.forEach((b, i) => { b.getBoundingClientRect = () => ({ top: 95 + i * 30, bottom: 125 + i * 30, left: 230, right: 270 }); });
    const name = h.pv().querySelector('.rate__name');
    name.getBoundingClientRect = () => ({ top: 95, bottom: 215, left: 0, right: 220 });
    Object.defineProperty(name.firstChild, 'offsetWidth', { value: 100 });
    // The head, then its lines by place.
    const covered = () => {
      const head = h.pv().querySelector('.pv__head');
      return [head, ...head.childNodes].map((n, i) => n.classList.contains('is-covered') && (i ? i - 1 : 'head')).filter((i) => i !== false);
    };
    const point = (i) => h.fire(levels[i], 'pointerenter', { pointerType: 'mouse' });
    point(0);
    const out = { first: covered() };
    h.waiting['movie-1'](JSON.parse(JSON.stringify(FILM)));
    await h.pass(50);
    out.drawn = covered();
    out.title = h.title();
    point(1);
    out.second = covered();
    point(3);
    out.none = covered();
    return out;
  },
};

scenarios[process.argv[2]]().then((out) => { process.stdout.write(JSON.stringify(out)); }, (err) => {
  console.error(err);
  process.exit(1);
});
