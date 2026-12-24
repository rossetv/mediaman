// Runs watch/hover-play.js against the fake DOM, a fake clock and fakes of MM.api, crypto and
// hls.js, and prints one scenario's outcome as JSON. Usage: node watch_hover_play_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/watch/hover-play.js');
const HREF = '/watch/play/41?resume=1&from=/';
const ANSWER = { playlist: '/api/watch/hover/x/index.m3u8', start_s: 600 };

const ranges = (list) => ({ length: list.length, start: (i) => list[i][0], end: (i) => list[i][1] });

/* A page with the row's [data-hls] element and two cards' pictures. *opts*: loaded (hls.js is
   there already), unsupported, playFails, noRow. */
function load(opts = {}) {
  const doc = makeDocument();
  const played = [];
  doc.createElement = ((make) => (tag) => {
    const n = make(tag);
    if (tag === 'video') {
      n.currentTime = 0;
      n.muted = false;
      n.paused = false;
      n.seeking = false;
      n.readyState = 4;
      n.buffered = ranges([]);
      n.play = () => { played.push(n.muted); return opts.playFails ? Promise.reject(new Error('NotAllowedError')) : Promise.resolve(); };
      n.pause = () => { n.paused = true; };
      n.load = () => {};
    }
    return n;
  })(doc.createElement);
  if (!opts.noRow) doc.body.appendChild(build(doc, ['section', { 'data-hls': '/static/hls.js?v=1', 'data-hls-worker': '/static/worker.js?v=2' }]));
  const media = doc.body.appendChild(build(doc, ['div', { id: 'media' }]));
  const other = doc.body.appendChild(build(doc, ['div', { id: 'other' }]));

  let clock = 0;
  let timers = [];
  let ids = 0;
  const posts = [];
  const hlses = [];
  const said = { playing: 0, gone: 0 };

  class Hls {
    static isSupported() { return !opts.unsupported; }
    constructor(config) { this.config = { nudgeOffset: 0.1, ...config }; this.on_ = {}; this.destroyed = 0; this.loadStopped = 0; hlses.push(this); }
    on(name, fn) { this.on_[name] = fn; }
    loadSource(url) { this.source = url; }
    attachMedia(video) { this.media = video; }
    stopLoad() { this.loadStopped += 1; }
    destroy() { this.destroyed += 1; }
    emit(name, data) { this.on_[name](name, data); }
  }
  Hls.Events = { ERROR: 'error', MANIFEST_PARSED: 'parsed' };

  let seed = 0;
  const ctx = {
    document: doc, console, AbortController, Uint8Array, Array, Promise, JSON, Number, isFinite, encodeURIComponent,
    crypto: { getRandomValues: (a) => { seed += 1; return a.map((_, i) => (seed * 31 + i * 7) % 256); } },
    setTimeout: (fn, ms) => { timers.push({ id: ++ids, at: clock + (ms || 0), fn }); return ids; },
    clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
    MM: {
      api: {
        post(url, body, options = {}) {
          const post = { url, body: body && { ...body }, keepalive: !!options.keepalive, stay: !!options.stay, signal: options.signal };
          posts.push(post);
          if (url !== '/api/watch/hover') return Promise.resolve({});
          return new Promise((resolve, reject) => { post.answer = resolve; post.refuse = reject; });
        },
      },
    },
    MMWatch: {},
  };
  ctx.window = ctx;
  if (opts.loaded) ctx.Hls = Hls;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(JS, 'utf8'), ctx, { filename: 'hover-play.js' });

  const scripts = () => doc.querySelectorAll('script');
  const starts = () => posts.filter((p) => p.url === '/api/watch/hover');
  const h = {
    ctx, doc, media, other, posts, hlses, said, played, scripts, starts,
    start: (over = {}, into = media) => ctx.MMWatch.hoverPlay.start(into, {
      href: HREF, cls: 'pv__frame', onPlaying: () => { said.playing += 1; }, onGone: () => { said.gone += 1; }, ...over,
    }),
    tick: async (ms) => {
      const end = clock + ms;
      await settle();
      for (;;) {
        const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0];
        if (!due) break;
        timers = timers.filter((t) => t !== due);
        clock = due.at;
        due.fn();
        await settle();
      }
      clock = end;
    },
    answer: async (n = 0, body = ANSWER) => { starts()[n].answer(body); await settle(); },
    refuse: async () => { starts()[0].refuse(new Error('http 429')); await settle(); },
    scriptCame: async () => { ctx.Hls = Hls; scripts()[0].onload(); await settle(); },
    video: () => media.querySelector('video'),
    fire: async (type, at, video = media.querySelector('video')) => {
      if (at !== undefined) video.currentTime = at;
      (video.listeners[type] || []).forEach((fn) => fn({ target: video }));
      await settle();
    },
    parsed: async () => { hlses[0].emit('parsed'); await settle(); },
    /* Up to a picture that moves. */
    moving: async () => {
      const stop = h.start();
      await h.answer();
      await h.scriptCame();
      await h.parsed();
      await h.fire('playing', 600);
      await h.fire('timeupdate', 600.3);
      return stop;
    },
    /* What is left after it ended. */
    left: () => ({
      gone: said.gone,
      videos: doc.querySelectorAll('video').length,
      stops: posts.filter((p) => p.url !== '/api/watch/hover').map((p) => [p.url === '/api/watch/hover/' + starts()[0].body.id + '/stop', p.keepalive]),
      destroyed: hlses.map((x) => x.destroyed),
    }),
  };
  return h;
}

const scenarios = {
  async freeze() {
    const h = load();
    const player = await h.moving();
    const video = h.video();
    player.freeze();
    const held = { inPlace: h.video() === video, paused: !!video.paused, loadStopped: h.hlses[0].loadStopped, ...h.left() };
    // Whatever comes late changes nothing.
    h.hlses[0].emit('error', { fatal: true });
    h.hlses[0].emit('error', { response: { code: 410 } });
    h.hlses[0].emit('parsed');
    await h.fire('ended');
    await h.tick(20000);
    const late = { inPlace: h.video() === video, played: h.played.length, ...h.left() };
    player.stop();
    player.stop();
    return { held, late, stopped: h.left() };
  },
  async freezeBeforeTheAnswer() {
    const h = load();
    const player = h.start();
    player.freeze();
    await h.answer();
    await h.scriptCame();
    await h.tick(20000);
    return { hls: h.hlses.length, aborted: h.starts()[0].signal.aborted, ...h.left() };
  },
  async asks() {
    const h = load();
    h.start();
    const next = load();
    next.start({ href: '/watch/play/7?from=/' });
    const post = h.starts()[0];
    return {
      url: post.url, id: post.body.id, key: post.body.rating_key, resume: post.body.resume, stay: post.stay,
      other: [next.starts()[0].body.rating_key, next.starts()[0].body.resume],
      /* hls.js is asked for before the start has answered. */
      scripts: h.scripts().map((s) => s.src),
    };
  },
  async badHref() {
    const out = [];
    for (const href of ['/watch#title=movie-1', '/watch/play/abc?resume=1', '/watch/play/41/x', '', 'https://elsewhere.example/watch/play/41']) {
      const h = load();
      h.start({ href });
      const early = h.said.gone;
      await h.tick(0);
      out.push([early, h.said.gone, h.posts.length, h.scripts().length]);
    }
    return out;
  },
  async badHrefStopped() {
    const h = load();
    h.start({ href: '/nowhere' }).stop();
    await h.tick(10000);
    return h.said.gone;
  },
  async video() {
    const h = load();
    h.start();
    await h.answer();
    await h.scriptCame();
    await h.parsed();
    const v = h.video();
    return {
      cls: v.className, muted: v.muted, played: h.played, controls: v.hasAttribute('controls'),
      attrs: ['muted', 'playsinline', 'tabindex', 'aria-hidden', 'disablepictureinpicture', 'disableremoteplayback'].map((a) => v.getAttribute(a)),
      source: h.hlses[0].source, attached: h.hlses[0].media === v, config: h.hlses[0].config,
    };
  },
  async playingOnce() {
    const h = load();
    h.start();
    await h.answer();
    await h.scriptCame();
    await h.parsed();
    const seen = [];
    await h.fire('timeupdate', 600.2);
    seen.push(h.said.playing);
    await h.fire('playing', 600);
    seen.push(h.said.playing);
    await h.fire('timeupdate', 600);
    seen.push(h.said.playing);
    await h.fire('timeupdate', 600.3);
    seen.push(h.said.playing);
    await h.fire('timeupdate', 600.6);
    await h.fire('playing', 600.6);
    seen.push(h.said.playing);
    return seen;
  },
  async mute() {
    const h = load();
    const first = await h.moving();
    const seen = [h.video().muted];
    first.mute(false);
    seen.push(h.video().muted);
    first.mute(true);
    seen.push(h.video().muted);
    first.mute(false);
    h.start({}, h.other);
    await h.answer(1);
    seen.push(h.other.querySelector('video').muted);
    return seen;
  },
  async muteEarly() {
    const h = load();
    h.start().mute(false);
    await h.answer();
    await h.scriptCame();
    return h.video().muted;
  },
  async stopBeforeAnswer() {
    const h = load();
    const player = h.start();
    player.stop();
    const now = h.left();
    const aborted = h.starts()[0].signal.aborted;
    await h.scriptCame();
    await h.answer();
    await h.tick(10000);
    return { now, aborted, after: h.left(), hls: h.hlses.length };
  },
  async stopWhileScriptLoads() {
    const h = load();
    const player = h.start();
    await h.answer();
    player.stop();
    await h.scriptCame();
    await h.tick(10000);
    return { ...h.left(), hls: h.hlses.length };
  },
  async stopTwice() {
    const h = load();
    const player = await h.moving();
    player.stop();
    player.stop();
    await h.tick(20000);
    return { ...h.left(), src: h.hlses[0].media.hasAttribute('src') };
  },
  async failures() {
    const fails = {
      refused: async (h) => { h.start(); await h.scriptCame(); await h.refuse(); },
      emptyAnswer: async (h) => { h.start(); await h.scriptCame(); await h.answer(0, {}); },
      script: async (h) => { h.start(); await h.answer(); h.scripts()[0].onerror(); await settle(); },
      scriptEmpty: async (h) => { h.start(); await h.answer(); h.scripts()[0].onload(); await settle(); },
      unsupported: async (h) => { h.start(); await h.answer(); await h.scriptCame(); },
      noRow: async (h) => { h.start(); await h.answer(); },
      fatal: async (h) => { await h.moving(); h.hlses[0].emit('error', { fatal: true }); h.hlses[0].emit('error', { fatal: true }); },
      play: async (h) => { h.start(); await h.answer(); await h.scriptCame(); await h.parsed(); },
      nothingAnswers: async (h) => { h.start(); await h.tick(8000); },
      noMovingPicture: async (h) => { h.start(); await h.answer(); await h.scriptCame(); await h.parsed(); await h.fire('playing', 600); await h.tick(8000); },
      stall: async (h) => { await h.moving(); await h.fire('waiting'); await h.tick(8000); },
    };
    const out = {};
    for (const [name, run] of Object.entries(fails)) {
      const h = load({ unsupported: name === 'unsupported', playFails: name === 'play', noRow: name === 'noRow' });
      await run(h);
      await h.tick(20000);
      out[name] = h.left();
    }
    return out;
  },
  async keepsGoing() {
    const h = load();
    await h.moving();
    for (let i = 1; i <= 5; i += 1) {
      await h.tick(7000);
      await h.fire('timeupdate', 600.3 + i);
    }
    await h.fire('waiting');
    await h.tick(7000);
    await h.fire('timeupdate', 607);
    await h.tick(7000);
    const gone = [h.said.gone];
    /* Time said again at the same place is no progress. */
    await h.fire('timeupdate', 607);
    await h.tick(1000);
    gone.push(h.said.gone);
    return gone;
  },
  async still() {
    const h = load();
    h.start();
    await h.answer();
    await h.scriptCame();
    await h.parsed();
    const video = h.video();
    video.buffered = ranges([[600, 612]]);
    await h.fire('playing', 600);
    const places = [];
    for (let i = 0; i < 4; i += 1) {
      await h.tick(1500);
      places.push(Number(video.currentTime.toFixed(1)));
      /* The step's own seek says the time again. */
      await h.fire('timeupdate');
    }
    const told = h.said.playing;
    await h.tick(2000);
    return { places, told, gone: h.said.gone };
  },
  async stillThenMoves() {
    const h = load();
    h.start();
    await h.answer();
    await h.scriptCame();
    await h.parsed();
    h.video().buffered = ranges([[600, 612]]);
    await h.fire('playing', 600);
    await h.tick(1500);
    /* A hair past where it was stepped to (600.1) is still the step. */
    await h.fire('timeupdate', 600.13);
    const hair = h.said.playing;
    await h.fire('timeupdate', 600.4);
    return [hair, h.said.playing];
  },
  async keepsMoving() {
    const h = load();
    await h.moving();
    const video = h.video();
    video.buffered = ranges([[600, 700]]);
    let steps = 0;
    for (let i = 1; i <= 8; i += 1) {
      const place = video.currentTime;
      await h.tick(1000);
      if (video.currentTime !== place) steps += 1;
      await h.fire('timeupdate', 600.3 + i);
    }
    return steps;
  },
  async leftStill() {
    const cases = {
      paused: (v) => { v.paused = true; },
      starved: (v) => { v.readyState = 2; },
      nothingPast: (v) => { v.buffered = ranges([[600, 601.5]]); },
      frozen: (v, player) => { player.freeze(); },
    };
    const out = {};
    for (const [name, make] of Object.entries(cases)) {
      const h = load();
      const player = h.start();
      await h.answer();
      await h.scriptCame();
      await h.parsed();
      const video = h.video();
      video.buffered = ranges([[600, 612]]);
      await h.fire('playing', 600);
      make(video, player);
      await h.tick(7000);
      out[name] = video.currentTime;
    }
    return out;
  },
  async endsAtOnce() {
    const h = load();
    await h.moving();
    await h.fire('ended');
    return h.left();
  },
  async segmentGone() {
    const h = load();
    await h.moving();
    h.hlses[0].emit('error', { fatal: false, response: { code: 410 } });
    h.hlses[0].emit('error', { fatal: false, response: { code: 410 } });
    await settle();
    return h.left();
  },
  async hlsNonFatal() {
    const h = load();
    await h.moving();
    h.hlses[0].emit('error', { fatal: false });
    await settle();
    return h.said.gone;
  },
  async second() {
    const h = load();
    await h.moving();
    h.start({}, h.other);
    const firstLeft = h.left();
    await h.answer(1);
    return { firstLeft, inFirst: h.media.querySelectorAll('video').length, inOther: h.other.querySelectorAll('video').length, scripts: h.scripts().length };
  },
  async secondWhileLoading() {
    const h = load();
    h.start();
    h.start({}, h.other);
    const scripts = h.scripts().length;
    await h.scriptCame();
    await h.answer(1);
    await h.answer(0);
    return { scripts, first: h.media.querySelectorAll('video').length, second: h.other.querySelectorAll('video').length, hls: h.hlses.length, gone: h.said.gone };
  },
  async scriptTriedAgain() {
    const h = load();
    h.start();
    h.scripts()[0].onerror();
    await settle();
    h.start();
    const scripts = h.scripts().length;
    await h.answer(1);
    await h.scriptCame();
    return { scripts, hls: h.hlses.length, gone: h.said.gone };
  },
  async loadedAlready() {
    const h = load({ loaded: true });
    h.start();
    await h.answer();
    return { scripts: h.scripts().length, hls: h.hlses.length };
  },
  async can() {
    const of = (h) => h.ctx.MMWatch.hoverPlay.can();
    const managed = load();
    managed.ctx.ManagedMediaSource = function () {};
    const media = load();
    media.ctx.MediaSource = function () {};
    /* Once hls.js has come it says, whatever the browser holds. */
    const said = load({ loaded: true, unsupported: true });
    said.ctx.MediaSource = function () {};
    return { neither: of(load()), managed: of(managed), media: of(media), hlsSaysNo: of(said) };
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)));
