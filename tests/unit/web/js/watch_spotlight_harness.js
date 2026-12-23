// Runs Recommended's hero of top picks (watch/spotlight.js, on the real core/dom.js and watch/core.js)
// against the fake DOM and prints the outcome of one scenario as JSON. The fill of the strip's
// line is a CSS animation: the end of each of its rounds is fired here as the browser would fire it.
// Usage: node watch_spotlight_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, click, fire, settle } = require('./fake_dom');

Object.defineProperty(Node.prototype, 'hidden', {
  configurable: true,
  get() { return this.hasAttribute('hidden'); },
  set(v) { if (v) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); },
});

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

function pick(n, extra = {}) {
  return { pick_ref: 'pick-' + n, ref: 'pick-' + n, kind: 'movie', title: 'Pick ' + n, year: 2024, own: true,
    poster_url: '/api/watch/img/tmdb/w342/p' + n + '.jpg', backdrop_url: '/api/watch/img/tmdb/w1280/w' + n + '.jpg',
    reason: 'Because ' + n, trailer_key: 'dQw4w9WgXcQ', tmdb_ref: 'tmdb-movie-' + n, tmdb_id: n, ...extra };
}

/* A random of its own, the same every run for one seed; with none it leaves the picks in order. */
function seeded(seed) {
  let n = seed;
  return () => { n = (n * 1103515245 + 12345) % 2147483648; return n / 2147483648; };
}

/* A title's `now`: nothing of it wanted, unless *over* says otherwise. */
const nowOf = (over = {}) => ({ library_ref: null, tracked: false, follows: false, setup: '', outage: null, mail: 'on', mailed: false,
  item: null, copy: null, evicted: null, airs: null, seasons: [], ...over });
const way = (state, over = {}) => ({ state, percent: null, minutes: null, looking: state === 'searching', told: null, mine: true, can: [], ...over });

/* What the preview says of a pick: a film not in the library, or *opts.preview*. */
const previewOf = (opts) => opts.preview || { ref: 'pick-1', kind: 'movie', title: 'Pick 1', in_library: false, play: null, seasons: [],
  download: { request: { url: '/api/x' } }, now: nowOf(opts.now) };

function load(opts = {}) {
  const doc = makeDocument();
  doc.hidden = false;
  const observers = [];
  const watching = { observe: 0, disconnect: 0 };
  const sights = [];
  const asked = [];
  const toasts = [];
  const posts = [];
  const told = [];
  const ctx = {
    performance,
    document: Object.assign(doc, { dispatchEvent: (e) => { told.push(e.detail); (doc.listeners[e.type] || []).forEach((fn) => fn(e)); } }),
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } }, console, JSON, Array, Object, String, Promise,
    WeakMap, WeakSet, Date, Error, Map, Set, parseInt, parseFloat, encodeURIComponent,
    Math: Object.assign(Object.create(Math), { random: opts.seed ? seeded(opts.seed) : () => 0.999999 }),
    setTimeout: () => 0, clearTimeout: () => {},
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    matchMedia: (q) => ({ matches: !!opts.reduce && /reduce/.test(q), addEventListener() {}, removeEventListener() {} }),
    requestAnimationFrame: (fn) => fn(),
    MutationObserver: class { constructor(fn) { observers.push(fn); } observe() { watching.observe++; } disconnect() { watching.disconnect++; } },
    IntersectionObserver: class { constructor(fn) { sights.push(fn); } observe() {} disconnect() {} },
    MM: { api: { get: (url) => {
      asked.push(url);
      const read = /\/now$/.test(url);
      return Promise.resolve(JSON.parse(JSON.stringify(read ? nowOf(opts.after || { item: way('searching') }) : previewOf(opts))));
    },
      post: (url, body) => { posts.push([url, body]); return opts.post ? Promise.reject(opts.post) : Promise.resolve({ ok: true, ...opts.reply }); },
      messageOf: (e, f) => f } },
    UIFeedback: { toast: (m) => toasts.push(m) },
    addEventListener() {}, removeEventListener() {},
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  ['core/dom.js', 'downloads/say.js', 'title/words.js', 'watch/core.js', 'watch/spotlight.js'].forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx));
  const opened = [];
  ctx.MMWatch.detail = { open: (ref) => opened.push(ref) };
  const box = ctx.MMWatch.spotlight.node(opts.items || [pick(1), pick(2), pick(3)]);
  if (box) doc.body.appendChild(box);
  return { ctx, doc, box, observers, watching, sights, asked, opened, toasts, posts, told };
}

/* What the hero shows and says: the pick shown, whether it turns and is held, and its words. */
function state(p) {
  const tabs = p.box.querySelectorAll('.rec-spot__tab');
  const slides = p.box.querySelectorAll('.rec-spot__slide');
  const pause = p.box.querySelector('.rec-spot__pause');
  return {
    at: tabs.findIndex((t) => t.getAttribute('aria-selected') === 'true'),
    running: p.box.classList.contains('is-running'),
    held: p.box.classList.contains('is-held'),
    live: p.box.querySelector('.rec-spot__slides').getAttribute('aria-live'),
    pause: pause.hasAttribute('hidden') ? null : pause.getAttribute('aria-label'),
    shown: slides.filter((s) => s.classList.contains('is-on') && !s.inert).length,
    focusable: tabs.map((t) => t.tabIndex),
  };
}

/* The strip's line of the pick shown has filled. */
function filled(p) {
  const on = p.box.querySelector('.rec-spot__tab.is-on .rec-spot__fill');
  fire(p.doc, on, 'animationiteration');
}

const scenarios = {
  // Another film of the pick's name, kind and year leaves it be; the pick's own film under another
  // ref has the button read again, and so does its name where the event has no id.
  async namesakes() {
    const hero = async () => {
      const p = load({ items: [pick(1)] });
      const get = p.box.querySelector('.rec-spot__get');
      get.wake();
      await settle();
      const reads = p.asked.length;
      const send = (over) => p.doc.listeners['mm:title-changed'].forEach((fn) => fn({ detail:
        { download_state: 'in_library', title: 'Pick 1', kind: 'movie', year: 2024, ...over } }));
      return { get, send, follows: () => p.asked.length > reads };
    };
    let p = await hero();
    p.send({ ref: 'tmdb-movie-9' });
    const otherRef = p.follows();
    p.send({ ref: 'pick-7', tmdb_ref: 'tmdb-movie-9' });
    const otherPick = p.follows();
    p.send({ ref: 'movie-100', tmdb_ref: 'tmdb-movie-1', title: 'Renamed' });
    const same = p.follows();
    p = await hero();
    p.send({ ref: 'pick-7' });
    return { otherRef, otherPick, same, noId: p.follows() };
  },

  // What it tells the page of a title it queued.
  async tellsOfItsTitle() {
    const p = load({ items: [pick(1)] });
    const get = p.box.querySelector('.rec-spot__get');
    get.wake();
    await settle();
    fire(p.doc, get, 'click');
    await settle();
    return p.told.map((d) => d.tmdb_ref);
  },

  // What is on its way says how far it is and leads to Downloads; a press on it asks for nothing.
  async alreadyAsked() {
    const out = {};
    const stands = { queued: way('queued'), downloading: way('downloading', { percent: 34, minutes: 12 }), needs_attention: way('needs_attention', { why: 'no_space' }) };
    for (const [name, item] of Object.entries(stands)) {
      const p = load({ now: { item } });
      const get = p.box.querySelector('.rec-spot__get');
      get.wake();
      await settle();
      fire(p.doc, get, 'click');
      await settle();
      out[name] = [get.textContent, get.hasAttribute('data-dl-open'), p.posts.length];
    }
    return out;
  },

  // While setup lacks something: after a press, and on a page loaded anew.
  async setup() {
    const SAID = 'It can’t be searched for yet.';
    const kept = { setup: SAID, item: way('searching') };
    const say = (p) => {
      const slide = p.box.querySelector('.rec-spot__slide');
      const line = slide.querySelector('.rec-spot__line');
      return [slide.querySelector('.rec-spot__get').textContent, line && line.textContent];
    };
    const pressed = load({ reply: { setup: SAID }, after: kept });
    const get = pressed.box.querySelector('.rec-spot__get');
    get.wake();
    await settle();
    fire(pressed.doc, get, 'click');
    await settle();
    const again = load({ now: kept });
    again.box.querySelector('.rec-spot__get').wake();
    await settle();
    return { after: say(pressed), reloaded: say(again) };
  },

  // A whole new show is asked for with no season lists.
  async wholeShow() {
    const season = (number) => ({ number, status: 'not_asked', asked: false, askable: true, refusal: null, have: 0, out: 8, all: 8,
      stopped: 0, airs: null, evicted: null, part: null, coming: [] });
    const body = { media_type: 'tv', tmdb_id: 7, title: 'Brightwater' };
    const p = load({ preview: { ref: 'pick-1', kind: 'show', title: 'Brightwater', in_library: false, play: null,
      seasons: [{ number: 1, in_library: false }, { number: 2, in_library: false }],
      download: { request: { url: '/api/search/download', body } }, now: nowOf({ seasons: [season(1), season(2)] }) } });
    const get = p.box.querySelector('.rec-spot__get');
    get.wake();
    await settle();
    const label = get.textContent;
    fire(p.doc, get, 'click');
    await settle();
    return { label, sent: p.posts.map((x) => x[1]), after: get.textContent, reads: p.asked.length, told: p.told.map((d) => d.download_state) };
  },

  // The title's page tells of every step of a download: the pick is asked about only as it turns.
  async toldElsewhere() {
    const p = load();
    p.box.querySelector('.rec-spot__get').wake();
    await settle();
    for (const pct of [10, 20, 30]) {
      p.doc.dispatchEvent({ type: 'mm:title-changed', detail: { ref: 'pick-1', download_state: 'downloading', download_pct: pct } });
      await settle();
    }
    return p.asked.length;
  },

  async kept() {
    const p = load({ post: { status: 409, data: { setup: 'It can’t be searched for yet.' } } });
    const get = p.box.querySelector('.rec-spot__get');
    get.wake();
    await settle();
    fire(p.doc, get, 'click');
    await settle();
    return p.toasts;
  },

  async joined() {
    const p = load({ mail: 'on', reply: { joined: true, message: 'It is already on its way.' } });
    const get = p.box.querySelector('.rec-spot__get');
    get.wake();
    await settle();
    fire(p.doc, get, 'click');
    await settle();
    return p.toasts;
  },

  // It turns by itself, round and round.
  async turns() {
    const p = load();
    const out = [state(p)];
    for (let i = 0; i < 5; i++) {
      filled(p);
      out.push(state(p));
    }
    return out;
  },

  // A mouse on it, the focus in it, the page hidden or a menu open: it waits, and goes on after.
  async holds() {
    const p = load();
    const out = {};
    for (let i = 0; i < 3; i++) filled(p);
    fire(p.doc, p.box, 'pointerenter', { pointerType: 'mouse' });
    out.mouse = state(p).held;
    fire(p.doc, p.box, 'pointerleave', { pointerType: 'mouse' });
    out.mouseGone = state(p).held;
    out.goesOn = state(p).running;
    fire(p.doc, p.box, 'pointerenter', { pointerType: 'touch' });
    out.touch = state(p).held;
    const tab = p.box.querySelector('.rec-spot__tab');
    fire(p.doc, tab, 'focusin');
    out.focus = state(p).held;
    fire(p.doc, tab, 'focusout', { relatedTarget: p.box.querySelector('.rec-spot__pause') });
    out.focusWithin = state(p).held;
    fire(p.doc, tab, 'focusout', { relatedTarget: p.doc.body });
    out.focusGone = state(p).held;
    p.doc.hidden = true;
    (p.doc.listeners.visibilitychange || []).forEach((fn) => fn({}));
    out.hidden = state(p).held;
    p.doc.hidden = false;
    (p.doc.listeners.visibilitychange || []).forEach((fn) => fn({}));
    const menu = p.doc.body.appendChild(p.doc.createElement('button'));
    menu.setAttribute('aria-expanded', 'true');
    p.observers.forEach((fn) => fn([]));
    out.menu = state(p).held;
    menu.setAttribute('aria-expanded', 'false');
    p.observers.forEach((fn) => fn([]));
    out.menuShut = state(p);
    p.doc.documentElement.classList.add('has-ttl');
    p.observers.forEach((fn) => fn([]));
    out.title = state(p).held;
    return out;
  },

  // Choosing a pick shows it and turns on from there; acting on one leaves it turning. Only Pause
  // stops it, until Play.
  async takenOver() {
    const out = {};
    let p = load();
    click(p.doc, p.box.querySelectorAll('.rec-spot__tab')[2]);
    out.chose = state(p);
    filled(p);
    out.afterFill = state(p).at;
    // Chosen with a mouse: the focus the press leaves on the tab does not hold it once the mouse
    // has gone.
    p = load();
    const tab = p.box.querySelectorAll('.rec-spot__tab')[1];
    tab.matches = (sel) => sel !== ':focus-visible' && Object.getPrototypeOf(tab).matches.call(tab, sel);
    fire(p.doc, p.box, 'pointerenter', { pointerType: 'mouse' });
    fire(p.doc, tab, 'focusin');
    click(p.doc, tab);
    out.mouseChose = state(p);
    fire(p.doc, p.box, 'pointerleave', { pointerType: 'mouse' });
    out.mouseGone = state(p);
    p = load();
    click(p.doc, p.box.querySelector('.rec-spot__slide.is-on .rec-spot__trailer'));
    out.acted = [state(p).running, p.opened];
    p = load();
    click(p.doc, p.box.querySelector('.rec-spot__pause'));
    out.paused = state(p);
    filled(p);
    out.pausedFill = state(p).at;
    click(p.doc, p.box.querySelectorAll('.rec-spot__tab')[1]);
    out.pausedChose = state(p).running;
    click(p.doc, p.box.querySelector('.rec-spot__pause'));
    out.played = state(p);
    filled(p);
    out.playedFill = state(p).at;
    return out;
  },

  // The picks come in an order of their own on each load: every one once, the strip and the
  // count following the order shown.
  async shuffled() {
    const items = [1, 2, 3, 4, 5].map((n) => pick(n));
    const order = (seed) => {
      const p = load({ items, seed });
        const slides = p.box.querySelectorAll('.rec-spot__slide');
      const tabs = p.box.querySelectorAll('.rec-spot__tab');
      return {
        titles: slides.map((s) => s.querySelector('.rec-spot__title').textContent),
        labels: slides.map((s) => s.getAttribute('aria-label')),
        strip: tabs.map((t) => t.querySelector('.rec-spot__name').textContent),
        shown: p.box.querySelector('.rec-spot__slide.is-on .rec-spot__title').textContent,
      };
    };
    return [order(7), order(2024)];
  },

  // With motion to be reduced, it never turns by itself and offers no Pause.
  async reduced() {
    const p = load({ reduce: true });
    const before = state(p);
    for (let i = 0; i < 4; i++) filled(p);
    return [before, state(p)];
  },

  // The arrows move along the strip, round from either end, and the focus goes with them.
  async keys() {
    const p = load();
    const tablist = p.box.querySelector('[role="tablist"]');
    const out = [];
    for (const key of ['ArrowLeft', 'ArrowRight', 'Home', 'End', 'ArrowDown']) {
      const e = { key, defaultPrevented: false };
      fire(p.doc, p.doc.activeElement === p.doc.body ? tablist : p.doc.activeElement, 'keydown', e);
      out.push([key, state(p).at, p.doc.activeElement.id === p.box.querySelectorAll('.rec-spot__tab')[state(p).at].id]);
    }
    return { moves: out, running: state(p).running };
  },

  // A swipe across a pick goes to the next or the one before; a short or upward one, or one on
  // the strip, does not.
  async swipes() {
    const p = load();
    const reason = p.box.querySelector('.rec-spot__slide.is-on .rec-spot__reason');
    const swipe = (target, dx, dy) => {
      fire(p.doc, target, 'touchstart', { touches: [{ clientX: 200, clientY: 300 }] });
      fire(p.doc, target, 'touchend', { changedTouches: [{ clientX: 200 + dx, clientY: 300 + dy }] });
      return state(p).at;
    };
    return {
      left: swipe(reason, -80, 10),
      right: swipe(reason, 90, 0),
      again: swipe(reason, 90, 0),
      short: swipe(reason, -20, 0),
      up: swipe(reason, -60, -120),
      strip: swipe(p.box.querySelector('.rec-spot__tab'), -80, 0),
      running: state(p).running,
    };
  },

  // How it is named to a screen reader.
  async names() {
    const p = load();
    const slides = p.box.querySelectorAll('.rec-spot__slide');
    const tabs = p.box.querySelectorAll('.rec-spot__tab');
    return {
      role: p.box.getAttribute('aria-roledescription'),
      label: p.box.getAttribute('aria-label'),
      slides: slides.map((s) => [s.getAttribute('role'), s.getAttribute('aria-roledescription'), s.getAttribute('aria-label')]),
      controls: tabs.map((t) => p.doc.getElementById(t.getAttribute('aria-controls')) === slides[tabs.indexOf(t)]),
      count: p.box.querySelector('.rec-spot__slide.is-on .rec-spot__count').textContent,
      kicker: p.box.querySelector('.rec-spot__slide.is-on .rec-spot__kicker').textContent,
    };
  },

  // The first picture is asked for alone; once it has come the strip's small pictures follow,
  // and each other pick's own as it is next or chosen. A title's preview is asked for as its
  // pick is about to be shown.
  // Each strip picture stands in a box that has its title's tint, with or without a picture.
  async thumbs() {
    const p = load({ items: [pick(1), pick(2, { poster_url: '', backdrop_url: '' })] });
    return p.box.querySelectorAll('.rec-spot__thumb').map((t) => [t.hasAttribute('data-tint'), t.hasAttribute('data-noart')]);
  },

  async pictures() {
    const p = load({ items: [pick(1), pick(2), pick(3), pick(4)] });
    const srcs = () => p.box.querySelectorAll('.rec-spot__bg').map((i) => i.getAttribute('src'));
    const thumbs = () => p.box.querySelectorAll('.rec-spot__thumb img').map((i) => i.getAttribute('src'));
    const phone = () => p.box.querySelectorAll('.rec-spot__thumb source').map((s) => [s.getAttribute('media'), s.getAttribute('srcset'), s.getAttribute('sizes')]);
    const sets = () => p.box.querySelectorAll('.rec-spot__thumb img').map((i) => [i.getAttribute('srcset'), i.getAttribute('sizes')]);
    const posters = () => p.box.querySelectorAll('.rec-spot__poster img').map((i) => i.getAttribute('src'));
    const before = { bg: srcs(), thumbs: thumbs(), sets: sets(), phone: phone(), posters: posters() };
    fire(p.doc, p.box.querySelector('.rec-spot__bg'), 'load');
    await settle();
    const previews = p.asked.slice();
    const loaded = { bg: srcs(), thumbs: thumbs(), sets: sets(), phone: phone(), posters: posters() };
    filled(p);
    await settle();
    const turned = srcs();
    click(p.doc, p.box.querySelectorAll('.rec-spot__tab')[3]);
    return { before, loaded, turned, chosen: srcs(), previews, later: p.asked.slice(previews.length) };
  },

  // A click on Pause lands: what it shows is drawn anew only when it turns on or off, not when
  // the pointer pressing it holds the hero.
  async pauseClick() {
    const p = load();
    const pause = p.box.querySelector('.rec-spot__pause');
    const drawn = pause.childNodes[0];
    fire(p.doc, p.box, 'pointerenter', { pointerType: 'mouse' });
    fire(p.doc, pause, 'focusin');
    const kept = pause.childNodes[0] === drawn;
    click(p.doc, pause);
    return { kept, redrawn: pause.childNodes[0] !== drawn, label: pause.getAttribute('aria-label') };
  },

  // A swipe while a pick's control has the focus takes it to the same control of the next pick,
  // or to that pick's tab where it has none.
  async swipeFocus() {
    const plain = pick(2);
    delete plain.trailer_key;
    const p = load({ items: [pick(1), plain, pick(3)] });
    const on = () => p.box.querySelector('.rec-spot__slide.is-on');
    const swipe = () => {
      const target = p.doc.activeElement;
      fire(p.doc, target, 'touchstart', { touches: [{ clientX: 200, clientY: 300 }] });
      fire(p.doc, target, 'touchend', { changedTouches: [{ clientX: 100, clientY: 300 }] });
    };
    on().querySelector('.rec-spot__more').focus();
    swipe();
    const more = p.doc.activeElement === on().querySelector('.rec-spot__more');
    on().querySelector('.rec-spot__get').focus();
    swipe();
    const get = p.doc.activeElement === on().querySelector('.rec-spot__get');
    click(p.doc, p.box.querySelectorAll('.rec-spot__tab')[0]);
    on().querySelector('.rec-spot__trailer').focus();
    swipe();
    const tab = p.doc.activeElement === p.box.querySelectorAll('.rec-spot__tab')[1];
    return { more, get, tab, at: state(p).at };
  },

  // Scrolled until less than about a third of it is in view, it waits.
  async away() {
    const p = load();
    const seen = (ratio) => { p.sights.forEach((fn) => fn([{ isIntersecting: ratio > 0, intersectionRatio: ratio }])); return state(p).held; };
    return { part: seen(0.2), most: seen(0.8), gone: seen(0) };
  },

  // A touch or pen inside it holds it until it is scrolled out of view or the page is hidden; focus
  // left in the pick shown holds it too, so it is never lost to a turn.
  async touchHold() {
    const out = {};
    let p = load();
    const sight = (ratio) => p.sights.forEach((fn) => fn([{ intersectionRatio: ratio }]));
    const tab = p.box.querySelectorAll('.rec-spot__tab')[1];
    fire(p.doc, tab, 'pointerdown', { pointerType: 'touch' });
    out.tapped = state(p);
    sight(0.1);
    sight(0.9);
    out.backInView = state(p);
    fire(p.doc, tab, 'pointerdown', { pointerType: 'pen' });
    out.pen = state(p).held;
    p.doc.hidden = true;
    (p.doc.listeners.visibilitychange || []).forEach((fn) => fn({}));
    p.doc.hidden = false;
    (p.doc.listeners.visibilitychange || []).forEach((fn) => fn({}));
    out.afterHidden = state(p).held;
    fire(p.doc, p.box, 'pointerdown', { pointerType: 'mouse' });
    out.mouseDown = state(p).held;

    // Tapping Pause then Play leaves nothing holding it.
    p = load();
    const pause = p.box.querySelector('.rec-spot__pause');
    fire(p.doc, pause, 'pointerdown', { pointerType: 'touch' });
    click(p.doc, pause);
    fire(p.doc, pause, 'pointerdown', { pointerType: 'touch' });
    click(p.doc, pause);
    filled(p);
    out.replayed = state(p);

    p = load();
    const btn = p.box.querySelector('.rec-spot__slide.is-on .rec-spot__trailer');
    btn.matches = (sel) => sel !== ':focus-visible' && Object.getPrototypeOf(btn).matches.call(btn, sel);
    fire(p.doc, btn, 'focusin');
    out.slideFocus = state(p);
    fire(p.doc, btn, 'focusout', { relatedTarget: p.doc.body });
    out.slideFocusGone = state(p).held;
    return out;
  },

  // The watch on menus over the page is kept only while it turns by itself.
  async menuWatch() {
    const p = load();
    const out = { start: { ...p.watching } };
    click(p.doc, p.box.querySelector('.rec-spot__pause'));
    out.paused = { ...p.watching };
    const menu = p.doc.body.appendChild(p.doc.createElement('button'));
    menu.setAttribute('aria-expanded', 'true');
    click(p.doc, p.box.querySelector('.rec-spot__pause'));
    out.played = { ...p.watching };
    out.heldByMenu = state(p).held;
    out.reduced = { ...load({ reduce: true }).watching };
    return out;
  },

  // One pick: the hero alone, with no strip and no carousel.
  async single() {
    const p = load({ items: [pick(1), { pick_ref: 'bad ref', title: 'Bad' }] });
    return {
      strip: !!p.box.querySelector('.rec-spot__strip'),
      role: p.box.getAttribute('aria-roledescription'),
      labelledBy: p.doc.getElementById(p.box.getAttribute('aria-labelledby')).textContent,
      kicker: p.box.querySelector('.rec-spot__kicker').textContent,
      none: load({ items: [] }).box,
    };
  },
};

const name = process.argv[2];
if (!scenarios[name]) { console.error('unknown scenario ' + name); process.exit(2); }
scenarios[name]().then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
