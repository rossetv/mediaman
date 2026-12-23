// Runs the real watch/space.js and watch/activity.js against the fake DOM and a made-up server,
// and prints one scenario's outcome as JSON. Usage: node watch_activity_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const MB = 1024 * 1024;
const NOW = 1795867200; // noon on a set day
// Times are written in one locale and zone, whatever the machine's.
const LOCALE = 'en-GB';
const ZONE = { timeZone: 'UTC' };

Object.defineProperty(Node.prototype, 'inert', {
  get() { return this.hasAttribute('inert'); },
  set(on) { if (on) this.setAttribute('inert', ''); else this.removeAttribute('inert'); },
});
// Every graph is 300 by 100 pixels, from the left of the page.
Object.defineProperty(Node.prototype, 'clientWidth', { get() { return 300; } });
Object.defineProperty(Node.prototype, 'clientHeight', { get() { return 100; } });
// A time label under a graph is 56 pixels wide, as "11:59:20" is.
Object.defineProperty(Node.prototype, 'offsetWidth', { get() { return this.className === 'act-x__t' ? 56 : 300; } });
Object.defineProperty(Node.prototype, 'offsetHeight', { get() { return 40; }, configurable: true });
Object.defineProperty(Node.prototype, 'offsetLeft', { get() { return 0; } });
Node.prototype.getBoundingClientRect = function () { return { top: 0, bottom: 100, left: 0, right: 300, width: 300, height: 100 }; };
Node.prototype.replaceChildren = function (...kids) { this.textContent = ''; kids.forEach((k) => this.appendChild(k)); };
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () { this.ownerDocument.activeElement = this; };
const classes = Object.getOwnPropertyDescriptor(Node.prototype, 'classList').get;
Object.defineProperty(Node.prototype, 'classList', {
  get() { return Object.assign(classes.call(this), { 0: this.className.split(/\s+/)[0] }); },
});

// Half the server's memory in use, Plex's share 6.25%: 1 GB of 16.
function point(at, down, cpu) {
  return { at, down, up: 2 * MB, dl: down, watch: 2 * MB, mm: 0.1 * MB, cpu, mem_pct: 50, plex_mem_pct: 6.25,
    apps: { plex: [10, null], nzbget: [3, 600 * MB], mediaman: [0.5, 140 * MB] } };
}

function live(over) {
  const pts = [];
  for (let i = 0; i < 31; i++) pts.push(point(NOW - 60 + i * 2, 100 * MB, 50));
  return {
    at: NOW, every: 2, sources: { plex: 'ok', nzbget: 'ok', docker: 'ok' }, cores: 10, mem_total: 16 * 1024 * MB,
    point: pts[pts.length - 1], live: pts, since: NOW - 40 * 86400,
    downloads: { rate: 100 * MB, left: 50 * 1024 * MB, count: 4, items: [
      { title: 'Iron Petal Academy · Season 1', state: 'downloading', done: 10 * 1024 * MB, size: 40 * 1024 * MB },
      { title: 'The Long Coast · Season 3', state: 'unpacking', done: 2 * 1024 * MB, size: 2 * 1024 * MB }] },
    sessions: [{ user: 'rosa', device: 'Living room TV', kind: 'tv', title: 'Kestrel Point', transcode: false, local: true, rate: 1.5 * MB }],
    work: { searching: {}, scanning: false, ai: null },
    ...over,
  };
}

function history(period) {
  const span = { '1h': 3600, '24h': 86400, '7d': 7 * 86400, '30d': 30 * 86400 }[period];
  const pts = [];
  for (let i = 0; i <= 100; i++) pts.push(point(NOW - span + span * i / 100, (i < 50 ? 10 : 200) * MB, i < 50 ? 20 : 80));
  return { period, now: NOW, since: NOW - 40 * 86400, points: pts };
}

// The [x, y] of each point of each stretch of a line's path.
function stretches(d) {
  return (d || '').split('M').filter(Boolean).map((s) => s.replace(/h\.01$/, '').split('L').map((q) => q.trim().split(/\s+/).map(Number)));
}
function shiftOf(transform) { const m = /translateX\((-?[\d.]+)px\)/.exec(transform || ''); return m ? Number(m[1]) : 0; }

// Live's minute after *n* answers: a point every two seconds, *at* moving the times off the even
// second, *down* giving each its rate in MB/s.
function minute(n, at, down) {
  const pts = [];
  for (let i = n; i < n + 31; i++) pts.push(point(NOW - 60 + i * 2 + at(i), down(i) * MB, 50));
  return { at: NOW + n * 2, live: pts, point: pts[30] };
}

function markup() {
  const pane = (id) => ['div', { class: 'space-pane', id: 'space-' + id, role: 'tabpanel' }];
  const tab = (id) => ['button', { class: 'space-tab', id: 'space-tab-' + id, 'data-space-tab': id }, id, ['span', { class: 'space-tab__count' }]];
  return [
    ['header', { id: 'nav' }],
    ['main', { id: 'main' }, ['button', { class: 'space-meter', 'data-space-open': 'storage', id: 'meter' }]],
    ['div', { class: 'space', id: 'space' },
      ['section', { class: 'space__panel', role: 'dialog' },
        ['div', { class: 'space__grab' }],
        ['div', { class: 'space__head' },
          ['div', { class: 'space__tabs' }, ['span', { class: 'space__ink' }], tab('storage'), tab('reclaimable'), tab('evicted'), tab('activity')],
          ['button', { class: 'space__close', 'data-space-close': '', id: 'close' }]],
        ['div', { class: 'space__panes' }, pane('storage'), pane('reclaimable'), pane('evicted'), pane('activity')],
        ['footer', { class: 'space__foot' }, ['p', { id: 'space-rule', class: 'space__rule' }, ['span', { class: 'space__rule-say' }]],
          ['div', { class: 'act-foot' }, ['p', { class: 'act-foot__live' }, ['span', { class: 'act-foot__say' }, 'Updated live']]]]],
      ['p', { id: 'space-live' }]],
  ];
}

// How far *zone* is ahead of UTC at *ms*, in seconds.
function offsetIn(zone, ms) {
  const parts = {};
  new Intl.DateTimeFormat('en-US', { timeZone: zone, hourCycle: 'h23', year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', second: 'numeric' })
    .formatToParts(new Date(ms)).forEach((x) => { parts[x.type] = Number(x.value); });
  return (Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second) - Math.floor(ms / 1000) * 1000) / 1000;
}

async function page(opts = {}) {
  const doc = makeDocument();
  const create = doc.createElement;
  const anims = [];
  const patch = (n) => {
    n.style.setProperty = (k, v) => { n.style[k] = v; };
    n.style.getPropertyValue = (k) => n.style[k] || '';
    n.animate = (frames, o) => { anims.push({ node: n, frames, o }); return { cancel() {}, set onfinish(fn) { fn(); } }; };
    return n;
  };
  doc.createElement = (t) => patch(create(t));
  doc.createElementNS = (_ns, t) => patch(create(t));
  doc.createDocumentFragment = () => create('fragment');
  markup().forEach((m) => doc.body.appendChild(build(doc, m)));
  doc.querySelectorAll('*').forEach(patch);
  const $ = (id) => doc.getElementById(id);
  $('space').hidden = true;
  const asked = [];
  let answer = live(opts.live);
  let refusal = null; // what /api/activity is refused with, while set
  let holding = null; // while set, /api/activity waits here for its answer
  const timers = [];
  let frames = 0;
  const clock = { now: 0 };
  const zone = opts.zone ? { timeZone: opts.zone } : ZONE;
  const ctx = {
    document: doc, console, JSON, Array, Object, String, Math, Promise, Number, isFinite, parseInt, parseFloat, Error, RegExp, encodeURIComponent,
    performance: { now: () => clock.now },
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].fn = null; },
    // Today is the made-up server's day.
    Date: class extends Date {
      constructor(...a) { super(...(a.length ? a : [(opts.now || NOW) * 1000])); }
      static now() { return (opts.now || NOW) * 1000; }
      toLocaleDateString(l, o) { return super.toLocaleDateString(l && l.length ? l : opts.locale || LOCALE, { ...zone, ...o }); }
      toLocaleTimeString(l, o) { return super.toLocaleTimeString(l && l.length ? l : opts.locale || LOCALE, { ...zone, ...o }); }
      toDateString() { return this.toISOString().slice(0, 10); }
      getTimezoneOffset() { return opts.zone ? -offsetIn(opts.zone, this.getTime()) / 60 : 0; }
      toLocaleString(l, o) { return super.toLocaleString(l && l.length ? l : opts.locale || LOCALE, { ...zone, ...o }); }
    },
    Intl: {
      DateTimeFormat: class extends Intl.DateTimeFormat {
        constructor(l, o) { super(l && l.length ? l : opts.locale || LOCALE, { ...zone, ...o }); }
      },
    },
    CustomEvent: class { constructor(type, init) { Object.assign(this, { type, ...init }); } },
    getComputedStyle: () => ({ getPropertyValue: () => '', transform: 'none' }),
    matchMedia: (q) => ({ matches: /reduce/.test(q) ? !opts.motion : false }),
    // Each frame is a second on, so what eases in one has eased.
    requestAnimationFrame: (fn) => { frames += 1; fn(1000 * frames); return frames; },
    cancelAnimationFrame() {},
    innerHeight: 900, innerWidth: 1440,
    location: { pathname: '/', search: '' },
    addEventListener() {},
    UIFeedback: { dismissConfirm() {} },
  };
  ctx.window = ctx;
  doc.dispatchEvent = (e) => { (doc.listeners[e.type] || []).forEach((fn) => fn(e)); };
  ctx.MM = { inertPage: { hold() {}, release() {} }, api: { poll: (fn) => fn, get: (url) => {
    asked.push(url);
    if (url === '/api/activity?known=true' && opts.known) return Promise.resolve(JSON.parse(JSON.stringify(opts.known)));
    if (url === '/api/activity' && holding) return new Promise((resolve, reject) => holding.push(() => (refusal ? reject(refusal) : resolve(JSON.parse(JSON.stringify(answer))))));
    if (url === '/api/activity') return refusal ? Promise.reject(refusal) : Promise.resolve(JSON.parse(JSON.stringify(answer)));
    const m = /period=(\w+)/.exec(url);
    if (m) return opts.history ? opts.history(m[1]) : Promise.resolve(history(m[1]));
    return Promise.reject(new Error('not here'));
  } } };
  vm.createContext(ctx);
  const run = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx);
  ['core/dom.js', 'watch/core.js'].forEach(run);
  let layer = null;
  ctx.MMWatch.address = { layer(def) { layer = def; }, url: (_p, h) => '#' + h, name() {}, path: (h) => h, push() {}, replace() {}, close() { layer.close('pop'); }, top: () => 'storage' };
  ctx.MMWatch.keep = { closeMenu() {}, joinPanel() {}, isBusy: () => false };
  ['watch/space.js', 'watch/activity.js'].forEach(run);
  await settle();
  const one = (sel) => doc.querySelector(sel);
  const p = {
    doc, ctx, $, one, asked, anims,
    frames: () => frames,
    clock,
    timers,
    set(over) { answer = live(over); },
    refuse(err) { refusal = err; },
    hold() { holding = []; },
    async answerHeld() { const held = holding; holding = null; held.forEach((go) => go()); await settle(); },
    async click(node) { click(doc, node); await settle(); },
    async open() { await p.click($('meter')); await p.click($('space-tab-activity')); },
    async tick() { timers.filter((t) => t.fn && t.ms === 2000).forEach((t) => { const fn = t.fn; t.fn = null; fn(); }); await settle(); },
    async key(key, target) {
      const e = { key, target: target || doc.activeElement, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
      for (let a = e.target; a; a = a.parentNode) (a.listeners.keydown || []).forEach((fn) => fn(e));
      (doc.listeners.keydown || []).forEach((fn) => fn(e));
      await settle();
    },
    async pointer(node, type, x) { (node.listeners[type] || []).forEach((fn) => fn({ type, clientX: x, pointerType: 'mouse' })); await settle(); },
    text: (sel) => (one(sel) ? one(sel).textContent : null),
  };
  return p;
}

const scenarios = {
  // Asked every two seconds while the tab is on show, and not once it is not.
  async polls() {
    const p = await page();
    const before = p.asked.filter((u) => u === '/api/activity').length;
    await p.open();
    const opened = p.asked.filter((u) => u === '/api/activity').length;
    await p.tick();
    const ticked = p.asked.filter((u) => u === '/api/activity').length;
    await p.click(p.$('space-tab-storage'));
    await p.tick();
    await p.tick();
    const away = p.asked.filter((u) => u === '/api/activity').length;
    const foot = { act: p.one('.act-foot').hidden, rule: p.$('space-rule').hidden };
    return { before, opened, ticked, away, foot, say: p.text('.act-say') };
  },

  async period() {
    const p = await page();
    await p.open();
    await p.click(p.one('#space-activity [data-period="24h"]'));
    return {
      asked: p.asked.filter((u) => u.includes('history')),
      checked: p.doc.querySelectorAll('#space-activity [data-period]').filter((b) => b.getAttribute('aria-checked') === 'true').map((b) => b.getAttribute('data-period')),
      note: p.text('#space-activity .act-h__note'),
      max: p.text('.act-scale--top'),
    };
  },

  async periodKeys() {
    const p = await page();
    await p.open();
    const live = p.one('#space-activity [data-period="live"]');
    live.focus();
    await p.key('ArrowRight');
    await p.key('ArrowLeft');
    await p.key('ArrowLeft');
    return { on: p.one('#space-activity [aria-checked="true"]').getAttribute('data-period'), focused: p.doc.activeElement.getAttribute('data-period') };
  },

  async grow() {
    const p = await page();
    await p.open();
    const wrap = p.one('#space-activity .act-net .act-grow');
    wrap.focus();
    await p.key('Enter');
    const grown = {
      layer: !!p.one('.act-big'),
      title: p.text('.act-big__title'),
      held: ['space__head', 'space__panes', 'space__foot'].map((c) => p.one('.' + c).inert),
      focused: p.doc.activeElement.className,
    };
    await p.key('Escape');
    return {
      grown,
      after: { layer: !!p.one('.act-big'), held: p.one('.space__panes').inert, open: !p.$('space').hidden && p.$('space').classList.contains('is-open'), focused: p.doc.activeElement === wrap },
    };
  },

  // The crosshair reads the values under the pointer: the history is 10 MB/s, then 200 MB/s.
  async crosshair() {
    const p = await page();
    await p.open();
    await p.click(p.one('#space-activity [data-period="1h"]'));
    const box = p.one('#space-activity .act-net .act-chart');
    await p.pointer(box, 'pointermove', 30);
    const early = { tip: p.one('#space-activity .act-tip').hidden, text: p.text('#space-activity .act-tip') };
    await p.pointer(box, 'pointermove', 290);
    const late = p.text('#space-activity .act-tip');
    await p.pointer(box, 'pointerleave', 290);
    return { early, late, gone: p.one('#space-activity .act-tip').hidden };
  },

  async down() {
    const p = await page({ live: { sources: { plex: 'ok', nzbget: 'down', docker: 'off' }, downloads: null } });
    await p.open();
    return {
      say: p.text('.act-say'),
      warn: p.one('.act-say').classList.contains('act-say--warn'),
      row: p.text('.act-row.act-c--dl .act-row__sub'),
      quiet: p.text('.act-quiet'),
    };
  },

  // What is known without asking a source is on show while the first answer is still out.
  async knownFirst() {
    const nothing = { at: NOW, down: null, up: null, dl: null, watch: null, mm: null, cpu: null, mem_pct: null, plex_mem_pct: null, apps: {} };
    const known = live({ sources: { plex: 'wait', nzbget: 'wait', docker: 'wait' }, point: nothing, live: [], downloads: null,
      sessions: [], cores: null, mem_total: null, work: { searching: {}, scanning: false, ai: null, care: null } });
    const p = await page({ known });
    p.hold();
    await p.open();
    const seen = () => ({
      say: p.text('.act-say'), downloads: p.text('.act-row.act-c--dl .act-row__sub'), watching: p.text('.act-row.act-c--plex .act-row__sub'),
      work: p.text('.act-works'), quiet: p.text('.act-quiet'), skeleton: !!p.one('#space-activity .space-skel'),
    });
    const first = seen();
    await p.answerHeld();
    return { first, then: seen() };
  },

  // The whole answer keeps failing after what is known was drawn.
  async knownThenLost() {
    const nothing = { at: NOW, down: null, up: null, dl: null, watch: null, mm: null, cpu: null, mem_pct: null, plex_mem_pct: null, apps: {} };
    const p = await page({ known: live({ sources: { plex: 'wait', nzbget: 'wait', docker: 'wait' }, point: nothing, live: [], downloads: null,
      sessions: [], cores: null, mem_total: null, work: { searching: {}, scanning: false, ai: null, care: null } }) });
    p.refuse(new Error('down'));
    await p.open();
    const lost = p.text('#space-activity');
    p.refuse(null);
    p.set({});
    await p.tick();
    return { lost, back: p.text('.act-say') };
  },

  async ownPlayer() {
    const own = { user: '', device: 'mediaman', kind: 'web', title: 'Heron Lake', transcode: false, local: true, rate: 0, own: true };
    const p = await page({ live: { sources: { plex: 'ok', nzbget: 'off', docker: 'ok' }, downloads: null, sessions: [own] } });
    await p.open();
    return { say: p.text('.act-say'), sub: p.text('.act-row.act-c--plex .act-row__sub'), list: p.text('.act-row.act-c--plex .act-sub') };
  },

  async plexDown() {
    const p = await page({ live: { sources: { plex: 'down', nzbget: 'ok', docker: 'ok' }, sessions: [] } });
    await p.open();
    return p.text('.act-say');
  },

  async reduced() {
    const p = await page();
    await p.open();
    const at = p.frames();
    p.set({ point: point(NOW + 2, 300 * MB, 90) });
    await p.tick();
    return { arriving: p.one('.act-body').classList.contains('is-arriving'), frames: p.frames() - at, down: p.text('.act-tile__n') };
  },

  async motion() {
    const p = await page({ motion: true });
    await p.open();
    const at = p.frames();
    p.set({ point: point(NOW + 2, 300 * MB, 90) });
    await p.tick();
    return { arriving: p.one('.act-body').classList.contains('is-arriving'), frames: p.frames() - at, down: p.text('.act-tile__n') };
  },

  // A paint that throws: the graphs say so, the console hears of it once, and the asking goes on.
  async paintThrows() {
    const p = await page();
    const logged = [];
    p.ctx.console = { error: (e) => logged.push(String(e)) };
    await p.open();
    const asked = () => p.asked.filter((u) => u === '/api/activity').length;
    const at = asked();
    const charts = () => p.doc.querySelectorAll('#space-activity .act-chart');
    const state = () => charts().map((c) => ({ broken: c.classList.contains('is-broken'), note: c.querySelector('.act-chart__empty').hidden ? null : c.querySelector('.act-chart__empty').textContent }));
    const labels = () => p.doc.querySelectorAll('#space-activity .act-grow').map((g) => g.getAttribute('aria-label'));
    p.set({ sessions: null });
    await p.tick();
    await p.tick();
    const broken = state();
    const brokenSaid = labels();
    p.set({ point: point(NOW + 6, 300 * MB, 90) });
    await p.tick();
    return { asked: asked() - at, logged: logged.length, broken, mended: state(), down: p.text('.act-tile__n'), brokenSaid, mendedSaid: labels() };
  },

  // A 401 before anything has come: the skeleton gives way to the signed-out line.
  async signedOutFirst() {
    const p = await page();
    p.refuse({ status: 401 });
    await p.open();
    return { skeleton: !!p.one('#space-activity .space-skel'), say: p.text('#space-activity .space-say'), foot: p.text('.act-foot__say') };
  },

  // A fetch that fails, before anything has come and after: the asking goes on, and mends.
  async askingGoesOn() {
    const p = await page();
    const asked = () => p.asked.filter((u) => u === '/api/activity').length;
    p.refuse(new Error('down'));
    await p.open();
    await p.tick();
    const before = { asked: asked(), say: p.text('#space-activity .space-say b') };
    p.refuse(null);
    await p.tick();
    const drawn = !!p.one('#space-activity .act-chart');
    p.refuse(new Error('down'));
    await p.tick();
    await p.tick();
    return { before, drawn, after: asked() - before.asked, foot: p.text('.act-foot__say') };
  },

  // The failure stays as it was, the same nodes, while the asking goes on failing.
  async failureKept() {
    const p = await page();
    p.refuse(new Error('down'));
    await p.open();
    await p.tick();
    const alert = p.one('#space-activity .space-say');
    await p.tick();
    await p.tick();
    return { same: p.one('#space-activity .space-say') === alert };
  },

  // Try again pressed on the failure notice: busy while it asks, then as it was if it fails again.
  async retryBusy() {
    const p = await page();
    p.refuse(new Error('down'));
    await p.open();
    await p.tick();
    const alert = p.one('#space-activity .space-say');
    const again = alert.querySelector('button');
    again.focus();
    const asked = () => p.asked.filter((u) => u === '/api/activity').length;
    p.hold();
    await p.click(again);
    const before = asked();
    await p.click(again); // a second press while it asks asks nothing more
    const busy = { busy: again.getAttribute('aria-busy'), disabled: again.getAttribute('aria-disabled'), more: asked() - before };
    await p.answerHeld();
    p.timers.filter((t) => t.fn && t.ms !== 2000).forEach((t) => { const fn = t.fn; t.fn = null; fn(); });
    return { busy, after: { busy: again.getAttribute('aria-busy'), disabled: again.getAttribute('aria-disabled') },
      sameAlert: p.one('#space-activity .space-say') === alert, sameButton: alert.querySelector('button') === again, focused: p.doc.activeElement === again };
  },

  // Try again pressed and answered: the notice goes, and the focus with what comes.
  async retryComes() {
    const p = await page();
    p.refuse(new Error('down'));
    await p.open();
    await p.tick();
    const again = p.one('#space-activity .space-say button');
    again.focus();
    p.refuse(null);
    await p.click(again);
    return { drawn: !!p.one('#space-activity .act-tiles'), focus: p.doc.activeElement.id };
  },

  // A 401 that MM.api handed back is the end of asking, said as signed out, not as a failure.
  async signedOut() {
    const p = await page();
    await p.open();
    p.refuse({ status: 401 });
    await p.tick();
    const asked = p.asked.filter((u) => u === '/api/activity').length;
    await p.tick();
    return {
      asked: p.asked.filter((u) => u === '/api/activity').length - asked,
      waiting: p.timers.filter((t) => t.fn && t.ms === 2000).length,
      foot: p.text('.act-foot__say'),
      graph: !!p.one('#space-activity .act-chart'),
    };
  },

  // A new figure is written once and eased in by a transform; nothing is written frame by frame.
  async roll() {
    const p = await page({ motion: true });
    await p.open();
    const tile = p.one('.act-tile__n');
    const texts = [];
    const raf = p.ctx.requestAnimationFrame;
    p.ctx.requestAnimationFrame = (fn) => raf((t) => { fn(t); texts.push(tile.textContent); });
    const was = p.anims.length;
    p.set({ point: point(NOW + 2, 300 * MB, 90) });
    await p.tick();
    const rise = p.anims.slice(was).filter((a) => a.node === tile).map((a) => a.frames[0].transform);
    const mid = p.anims.length;
    p.set({ point: point(NOW + 4, 300 * MB, 90) });
    await p.tick();
    const same = p.anims.slice(mid).filter((a) => a.node === tile).length;
    p.set({ point: point(NOW + 6, 50 * MB, 90) });
    await p.tick();
    const fall = p.anims.slice(mid).filter((a) => a.node === tile).map((a) => a.frames[0].transform);
    return { rise, same, fall, texts: [...new Set(texts)], down: tile.textContent };
  },

  // A bar's segments take their new share at once and are eased there by a transform alone.
  async barSlide() {
    const p = await page({ motion: true });
    // Each segment stands where its share of the 300 px bar puts it.
    const rect = Node.prototype.getBoundingClientRect;
    Node.prototype.getBoundingClientRect = function () {
      if (!/\bact-seg\b/.test(this.className)) return rect.call(this);
      const all = this.parentNode.children.map((c) => Number(c.style['--v']) || 0);
      const sum = all.reduce((a, b) => a + b, 0) || 1;
      const i = this.parentNode.children.indexOf(this);
      const left = 300 * all.slice(0, i).reduce((a, b) => a + b, 0) / sum;
      return { top: 0, bottom: 10, left, right: left + 300 * all[i] / sum, width: 300 * all[i] / sum, height: 10 };
    };
    await p.open();
    const bar = p.one('#space-activity .act-res .act-bar');
    const was = p.anims.length;
    p.set({ point: { ...point(NOW + 2, 100 * MB, 80), apps: { plex: [40, null], nzbget: [3, 600 * MB], mediaman: [0.5, 140 * MB] } } });
    await p.tick();
    const plex = bar.children[0];
    const slides = p.anims.slice(was).filter((a) => a.node.parentNode === bar);
    return {
      plex: slides.filter((a) => a.node === plex).map((a) => [a.frames[0].transform, a.frames[1].transform]),
      moved: slides.length,
      share: plex.style['--v'],
    };
  },

  // An answer on its way when the tab is hidden does not ask again.
  async hidden() {
    const p = await page();
    await p.open();
    p.timers.filter((t) => t.fn && t.ms === 2000).forEach((t) => { const fn = t.fn; t.fn = null; fn(); });
    p.doc.hidden = true;
    p.doc.dispatchEvent({ type: 'visibilitychange' });
    await settle();
    const at = p.asked.length;
    await p.tick();
    await p.tick();
    return { asked: p.asked.length - at };
  },

  // The crosshair stands on the slot under the pointer, and its tip turns back at the right.
  async slot() {
    const p = await page();
    await p.open();
    await p.click(p.one('#space-activity [data-period="1h"]'));
    const box = p.one('#space-activity .act-net .act-chart');
    const tip = p.one('#space-activity .act-net .act-tip');
    Object.defineProperty(tip, 'offsetWidth', { value: 80 });
    // 160 slots over 300 px: x 149 is slot 79, part way up from 10 to 200 MB/s.
    await p.pointer(box, 'pointermove', 149);
    const mid = { text: p.text('#space-activity .act-net .act-tip'), hair: p.one('#space-activity .act-net .act-hair').style.transform };
    await p.pointer(box, 'pointermove', 0);
    const left = tip.style.transform;
    await p.pointer(box, 'pointermove', 300);
    return { mid, left, right: tip.style.transform };
  },

  // A card taller than its graph is moved up only as far as the visible pane needs, and never above it.
  async tipFits() {
    const p = await page();
    await p.open();
    await p.click(p.one('#space-activity [data-period="1h"]'));
    const box = p.one('#space-activity .act-res .act-chart');
    const tip = p.one('#space-activity .act-res .act-tip');
    const pane = p.one('#space-activity');
    const rect = (top, bottom) => ({ top, bottom, left: 0, right: 300, width: 300, height: bottom - top });
    box.getBoundingClientRect = () => rect(300, 364);
    const at = async (paneTop, paneBottom, h) => {
      pane.getBoundingClientRect = () => rect(paneTop, paneBottom);
      Object.defineProperty(tip, 'offsetHeight', { value: h, configurable: true });
      await p.pointer(box, 'pointermove', 100);
      return tip.style.top;
    };
    return { roomy: await at(0, 800, 170), tight: await at(0, 400, 170), tall: await at(280, 400, 170) };
  },

  // Away from today, a 24 h tooltip says the day as well as the time.
  async day(locale) {
    const p = await page({ locale });
    await p.open();
    await p.click(p.one('#space-activity [data-period="24h"]'));
    const box = p.one('#space-activity .act-net .act-chart');
    await p.pointer(box, 'pointermove', 10); // 23 hours before noon: the day before
    const before = p.text('#space-activity .act-net .act-tip__when');
    await p.pointer(box, 'pointermove', 300);
    return { before, today: p.text('#space-activity .act-net .act-tip__when') };
  },

  // The day keeps the locale's own order and punctuation.
  async dayUs() { return scenarios.day('en-US'); },

  // With the server's size set, memory is in GB and the heading names the server.
  async sized() {
    const p = await page();
    await p.open();
    const card = p.doc.querySelectorAll('#space-activity .act-res')[1];
    const keys = card.querySelectorAll('.act-key').map((k) => [k.querySelector('.act-key__name').textContent, k.querySelector('.act-key__val').textContent]);
    card.querySelector('.act-grow').focus();
    await p.key('Enter');
    const ticks = p.doc.querySelectorAll('.act-big__tick').map((t) => t.textContent);
    return {
      note: p.doc.querySelectorAll('#space-activity .act-h__note')[1].textContent,
      tile: p.doc.querySelectorAll('#space-activity .act-tile__sub')[2].textContent,
      fig: card.querySelector('.act-res__n').textContent,
      keys, ticks,
    };
  },

  // Without it, the host and Plex are shares of the server, and nothing is turned into GB.
  async shares() {
    const p = await page({ live: { mem_total: null, cores: null } });
    await p.open();
    const card = p.doc.querySelectorAll('#space-activity .act-res')[1];
    return {
      note: p.doc.querySelectorAll('#space-activity .act-h__note')[1].textContent,
      tiles: p.doc.querySelectorAll('#space-activity .act-tile__sub').map((t) => t.textContent),
      fig: card.querySelector('.act-res__n').textContent,
      quiet: p.text('.act-quiet'),
      keys: card.querySelectorAll('.act-key').map((k) => [k.querySelector('.act-key__name').textContent, k.querySelector('.act-key__val').textContent]),
    };
  },

  // Plex answers but leaves out the host's CPU and its own, in the newest points.
  async unknown() {
    const pts = [];
    for (let i = 0; i < 31; i++) pts.push(point(NOW - 60 + i * 2, 100 * MB, 50));
    for (let i = 25; i < 31; i++) { pts[i].cpu = null; pts[i].apps.plex = [null, null]; }
    const p = await page({ live: { point: pts[30], live: pts } });
    await p.open();
    const card = p.doc.querySelectorAll('#space-activity .act-res')[0];
    const paths = p.doc.querySelectorAll('#space-activity .act-chart--stack path').map((x) => x.getAttribute('d'));
    return {
      say: p.text('.act-say'),
      tile: p.doc.querySelectorAll('#space-activity .act-tile__n')[1].textContent,
      fig: card.querySelector('.act-res__n').textContent,
      keys: card.querySelectorAll('.act-key').map((k) => [k.querySelector('.act-key__name').textContent, k.querySelector('.act-key__val').textContent]),
      nan: /NaN/.test(p.$('space-activity').textContent) || paths.some((d) => /NaN/.test(d)),
    };
  },

  async unpacking() {
    const p = await page();
    await p.open();
    const row = p.doc.querySelectorAll('.act-row.act-c--dl .act-sub')[1];
    return { sub: row.querySelector('small').textContent, cls: row.querySelector('.act-sub__val').className };
  },

  // The queue's "to go" and each download's time left, from the figures the write-up met.
  async queue() {
    const GIB = 1024 * MB;
    const item = (title, left) => ({ title, state: 'downloading', done: 10 * GIB - left, size: 10 * GIB });
    const rows = async (over) => {
      const p = await page({ live: over });
      await p.open();
      return {
        head: p.text('.act-row.act-c--dl .act-row__sub'),
        subs: p.doc.querySelectorAll('.act-row.act-c--dl .act-sub small').map((s) => s.textContent),
      };
    };
    // 1 MB/s: 7190 s, 3590 s, 3500 s, 7200 s, none and less than none left.
    const timed = await rows({ downloads: { rate: MB, left: 1992294400, count: 6, items: [
      item('a', 7190 * MB), item('b', 3590 * MB), item('c', 3500 * MB), item('d', 7200 * MB), item('e', 0), item('f', -MB)] } });
    const under = await rows({ downloads: { rate: MB, left: GIB - 1, count: 1, items: [] } });
    return { head: timed.head, subs: timed.subs, under: under.head };
  },

  // The row for the running searches: several titles, one, and a count with no names; then the
  // download moves on while a name stands under the pointer.
  async searching() {
    const names = [{ ref: 'tmdb-movie-11', title: 'Heron Lake' }, { ref: 'tmdb-tv-22', title: 'The Long Coast' },
      { ref: 'tmdb-movie-33', title: 'Kestrel Point' }];
    const work = (searching, titles) => ({ searching, searching_titles: titles, scanning: false, ai: null, care: [] });
    const rows = async (over) => {
      const p = await page({ live: { downloads: { rate: 0, left: 0, count: 0, items: [] }, work: over } });
      await p.open();
      const all = p.doc.querySelectorAll('#space-activity .act-work');
      return {
        first: all[0].textContent,
        links: all[0].querySelectorAll('a').map((a) => [a.textContent, a.getAttribute('data-title-ref'), a.getAttribute('href')]),
      };
    };
    const many = await rows(work({ movies: 4, shows: 3 }, names));
    const one = await rows(work({ shows: 1 }, [names[1]]));
    const unnamed = await rows(work({ movies: 2, shows: 1 }));

    const p = await page({ live: { work: work({ movies: 1 }, [names[0]]) } });
    await p.open();
    const link = p.one('#space-activity .act-work a');
    const row = link ? link.closest('.act-work') : p.one('#space-activity .act-work');
    let taken = 0;
    const remove = row.remove.bind(row);
    row.remove = () => { taken += 1; remove(); };
    const before = p.doc.querySelectorAll('#space-activity .act-work__state')[0].textContent;
    p.set({ work: work({ movies: 1 }, [names[0]]), downloads: { rate: 100 * MB, left: MB, count: 1,
      items: [{ title: 'Iron Petal Academy · Season 1', state: 'downloading', done: 30 * 1024 * MB, size: 40 * 1024 * MB }] } });
    await p.tick();
    const moved = [before, p.doc.querySelectorAll('#space-activity .act-work__state')[0].textContent];
    return { many, one, unnamed, moved, stayed: !!link && p.one('#space-activity .act-work a') === link && taken === 0 };
  },

  // A line that counts titles it does not name.
  async seeAll() {
    const care = [{ line: 'mediaman can’t tell if Heron Lake and 11 more fit', why: 'Going to a pooled disk', needs_you: false, more: ['See all 12', '/storage'] }];
    const p = await page({ live: { work: { searching: {}, scanning: false, ai: null, care } } });
    await p.open();
    const row = p.doc.querySelectorAll('#space-activity .act-work').find((li) => /can’t tell/.test(li.textContent));
    return row.querySelectorAll('a').map((a) => [a.textContent, a.getAttribute('href')]);
  },

  // A line with its reason, and two seasons of one show that say the same; then a third line comes.
  async alike() {
    const care = [{ line: 'Salt Road needs attention', needs_you: true }, { line: 'Salt Road needs attention', needs_you: true },
      { line: 'Heron Lake is waiting for space', why: 'Free some space', needs_you: true }, { line: 'Making room for Kestrel Point', why: 'Evicting titles', needs_you: false }];
    const work = (lines) => ({ searching: {}, scanning: false, ai: null, care: lines });
    const p = await page({ live: { downloads: { rate: 0, left: 0, count: 0, items: [] }, work: work(care) } });
    await p.open();
    const rows = () => p.doc.querySelectorAll('#space-activity .act-work').map((li) => [li.querySelector('b').textContent, (li.querySelector('small') || { textContent: '' }).textContent]);
    const first = rows();
    p.set({ downloads: { rate: 0, left: 0, count: 0, items: [] }, work: work(care.concat({ line: 'Eviction has stopped', needs_you: true })) });
    await p.tick();
    return { first, then: rows() };
  },

  // What the download engine says, under All and under Needs you, and back.
  async needsYou() {
    const care = [{ line: 'No indexer can be reached, so nothing new will download.', needs_you: true },
      { line: 'The download engine is starting. Try again in a minute.', needs_you: false }];
    const p = await page({ live: { work: { searching: {}, scanning: false, ai: null, care } } });
    await p.open();
    const rows = () => p.doc.querySelectorAll('#space-activity .act-work').map((li) => [li.querySelector('b').textContent, (li.querySelector('small') || { textContent: '' }).textContent]);
    const all = rows();
    await p.click(p.one('#space-activity [data-show="needs"]'));
    const needs = rows();
    const checked = p.one('#space-activity [data-show="needs"]').getAttribute('aria-checked');
    p.set({ work: { searching: {}, scanning: false, ai: null, care: [care[1]] } });
    await p.tick();
    const calm = rows();
    await p.key('ArrowLeft', p.one('#space-activity [data-show="needs"]'));
    return { all, needs, checked, calm, back: rows().length, focused: p.doc.activeElement.getAttribute('data-show') };
  },

  // The AI row's "Last asked", either side of the hour.
  async asked() {
    const out = {};
    for (const s of [3560, 3580, 5400]) {
      const p = await page({ live: { work: { searching: {}, scanning: false, ai: { running: false, at: NOW - s } } } });
      await p.open();
      out[s] = (/Last asked [^A-Z]*ago/.exec(p.$('space-activity').textContent) || [null])[0];
    }
    return out;
  },

  // mediaman's CPU key for a small share, and figures that round up to a whole one.
  async smallCpu() {
    const out = {};
    for (const v of [0.02, 0.06, 0.97, 0.5]) {
      const pts = [];
      for (let i = 0; i < 31; i++) { const x = point(NOW - 60 + i * 2, 100 * MB, 50); x.apps.mediaman = [v, 140 * MB]; pts.push(x); }
      const p = await page({ live: { point: pts[30], live: pts } });
      await p.open();
      const card = p.doc.querySelectorAll('#space-activity .act-res')[0];
      out[v] = card.querySelectorAll('.act-key').map((k) => [k.querySelector('.act-key__name').textContent, k.querySelector('.act-key__val').textContent]).find((k) => k[0] === 'mediaman')[1];
    }
    return out;
  },

  // Every scale the network graph can pick, read from the small graph and the grown one.
  async scales() {
    const seen = [];
    const peaks = [0, 0.03, 0.08, 0.2, 0.4, 0.8, 1.5, 4, 9, 20, 40, 80, 120, 160, 210, 260, 350, 420, 600, 850, 1200, 1700, 2500, 5000];
    for (const peak of peaks) {
      const pts = [];
      for (let i = 0; i < 31; i++) { const x = point(NOW - 60 + i * 2, peak * MB, 50); x.up = peak * MB; pts.push(x); }
      const p = await page({ live: { point: pts[30], live: pts } });
      await p.open();
      p.one('#space-activity .act-net .act-grow').focus();
      await p.key('Enter');
      seen.push({ top: p.text('.act-scale--top'), up: p.text('.act-scale--up'), ticks: p.doc.querySelectorAll('.act-big__tick').map((t) => t.textContent) });
    }
    return seen;
  },

  // The scale at the top of the CPU and memory graphs, for a quiet, a middling and a busy server.
  async stackScales() {
    const out = [];
    for (const [cpu, mem] of [[5, 10], [35, 30], [95, 90]]) {
      const pts = [];
      for (let i = 0; i < 31; i++) { const x = point(NOW - 60 + i * 2, 100 * MB, cpu); x.mem_pct = mem; pts.push(x); }
      const p = await page({ live: { point: pts[30], live: pts } });
      await p.open();
      out.push(p.doc.querySelectorAll('#space-activity .act-res').map((card) => card.querySelector('.act-scale--top').textContent));
    }
    return out;
  },

  // With Up not known, no Up scale is shown.
  async noUp() {
    const pts = [];
    for (let i = 0; i < 31; i++) { const x = point(NOW - 60 + i * 2, 100 * MB, 50); x.up = null; pts.push(x); }
    const p = await page({ live: { point: pts[30], live: pts } });
    await p.open();
    const small = !!p.one('.act-scale--up').hidden;
    p.one('#space-activity .act-net .act-grow').focus();
    await p.key('Enter');
    return { small, ticks: p.doc.querySelectorAll('.act-big__tick').map((t) => t.textContent) };
  },

  // Live moves on by one answer: each point keeps its place in the paths and the window slides.
  async steady() {
    const answer = (n) => minute(n, () => 0, (i) => 10 + (i * 7) % 40);
    const p = await page({ motion: true, live: answer(0) });
    await p.open();
    const g = p.one('#space-activity .act-net .act-slide');
    const d = () => p.one('#space-activity .act-net .act-ln--down').getAttribute('d');
    const before = stretches(d())[0];
    const at = shiftOf(g.style.transform);
    p.set(answer(1));
    await p.tick();
    const slide = p.anims.filter((a) => a.node === g).pop();
    return {
      before, after: stretches(d())[0], moved: shiftOf(g.style.transform) - at,
      slide: slide && slide.frames.map((f) => shiftOf(f.transform)), linear: slide && slide.o.easing,
    };
  },

  // With less motion the window steps on once an answer, without sliding.
  async stepped() {
    const answer = (n) => minute(n, () => 0, () => 10);
    const p = await page({ live: answer(0) });
    await p.open();
    const g = p.one('#space-activity .act-net .act-slide');
    const at = shiftOf(g.style.transform);
    p.set(answer(1));
    await p.tick();
    return { moved: shiftOf(g.style.transform) - at, slides: p.anims.filter((a) => a.node === g).length };
  },

  // A spike of 460 MB/s, its reading 0.7 s off the even second, as Live moves on past it.
  async scaleHolds() {
    const answer = (n) => minute(n, (i) => (i % 2 ? 0.7 : 0), (i) => (i === 3 ? 460 : 10));
    const p = await page({ live: answer(0) });
    await p.open();
    const tops = [p.text('.act-scale--top')];
    for (let n = 1; n <= 4; n++) { p.set(answer(n)); await p.tick(); tops.push(p.text('.act-scale--top')); }
    return tops;
  },

  // Readings at uneven times: the crosshair stands on the one nearest the pointer, and stays on
  // it as the window slides on.
  async hoverTime() {
    const answer = (n) => minute(n, (i) => (i % 3) * 0.5, (i) => 10 + i);
    const p = await page({ live: answer(0) });
    await p.open();
    const box = p.one('#space-activity .act-net .act-chart');
    const read = () => ({ when: p.text('#space-activity .act-net .act-tip__when'), tip: p.text('#space-activity .act-net .act-tip'),
      hair: p.one('#space-activity .act-net .act-hair').style.transform });
    // Reading 17 is at 25 s before noon, 175 px along; the pointer is a pixel past it.
    await p.pointer(box, 'pointermove', 176);
    const near = read();
    p.set(answer(1));
    await p.tick();
    return { near, after: read() };
  },

  async keys() {
    const p = await page();
    await p.open();
    const wrap = p.one('#space-activity .act-net .act-grow');
    wrap.focus();
    const when = () => p.text('#space-activity .act-net .act-tip__when');
    await p.key('ArrowLeft');
    await p.key('ArrowLeft');
    const back = when();
    await p.key('Home');
    const home = when();
    await p.key('End');
    return { back, home, end: when() };
  },

  // An hour with 20 readings missing after the 39th: the line breaks between the two readings
  // either side, and stays as drawn while the window slides on.
  async gap() {
    const p = await page({ history: (period) => {
      const h = history(period);
      h.points = h.points.filter((_, i) => i < 40 || i >= 60);
      return Promise.resolve(h);
    } });
    await p.open();
    await p.click(p.one('#space-activity [data-period="1h"]'));
    const g = p.one('#space-activity .act-net .act-slide');
    const d = () => p.one('#space-activity .act-net .act-ln--down').getAttribute('d');
    const shift = shiftOf(g.style.transform);
    const runs = stretches(d());
    const drawn = d();
    p.set({ at: NOW + 2 });
    await p.tick();
    return { runs: runs.length, ends: [runs[0].pop()[0] + shift, runs[1][0][0] + shift], same: d() === drawn };
  },

  // An hour whose newest bucket is still filling, at a rate far above the rest, then fetched
  // again once it is whole: it is never drawn while it fills, nor counted in the scale.
  async partial() {
    let whole = false;
    const p = await page({ history: (period) => {
      const h = history(period);
      h.step = 36;
      h.points[100].down = 150 * MB;
      if (whole) h.points.push({ ...point(NOW + 36, 5000 * MB, 50), partial: true });
      else Object.assign(h.points[100], { partial: true, down: 5000 * MB });
      return Promise.resolve(h);
    } });
    await p.open();
    await p.click(p.one('#space-activity [data-period="1h"]'));
    const line = () => stretches(p.one('#space-activity .act-net .act-ln--down').getAttribute('d'))[0];
    const first = { line: line(), top: p.text('.act-scale--top') };
    whole = true;
    const t = p.timers.filter((x) => x.fn && x.ms === 15000).pop();
    const fn = t.fn; t.fn = null; fn();
    await p.tick();
    const then = line();
    return { first: first.line.length, then: then.length, kept: JSON.stringify(then.slice(0, 100)) === JSON.stringify(first.line),
      tops: [first.top, p.text('.act-scale--top')], tails: p.doc.querySelectorAll('#space-activity .act-ln--tail').length };
  },

  // Live opened on 1 h while its history is on its way: the graph that comes is drawn at its
  // own scale at once, faded in, not stretched from the empty one.
  async firstDraw() {
    let answer;
    const p = await page({ motion: true, history: () => new Promise((ok) => { answer = ok; }) });
    await p.open();
    await p.click(p.one('#space-activity [data-period="1h"]'));
    const was = p.anims.length;
    answer(history('1h'));
    await settle();
    const made = p.anims.slice(was);
    return { stretches: made.filter((a) => /^matrix/.test(a.frames[0].transform || '')).length,
      fades: made.filter((a) => a.frames[0].opacity === 0).length / 2 };
  },

  // Live for 40 answers, two seconds of the clock apiece: the newest reading of each answer is
  // where the last slide left it when the next slide starts, even when the paths are laid out
  // again from a new anchor.
  async reanchor() {
    const answer = (n) => minute(n, () => 0, (i) => 10 + (i * 7) % 40);
    const p = await page({ motion: true, live: answer(0) });
    await p.open();
    const g = p.one('#space-activity .act-net .act-slide');
    const d = () => stretches(p.one('#space-activity .act-net .act-ln--down').getAttribute('d'))[0];
    const jumps = [];
    let before = null;
    for (let n = 1; n <= 40; n++) {
      const was = before;
      p.clock.now += 2000;
      p.set(answer(n));
      await p.tick();
      const slide = p.anims.filter((a) => a.node === g).pop();
      const line = d();
      const from = shiftOf(slide.frames[0].transform);
      const to = shiftOf(slide.frames[1].transform);
      if (was) jumps.push(Math.round((line[line.length - 2][0] + from - was) * 10) / 10);
      before = line[line.length - 1][0] + to;
    }
    return jumps.filter((j) => j !== 0);
  },

  // The times under 1 h and 24 h on either side of Dublin's clock changes.
  async clockChange() {
    const out = {};
    const days = { spring: 1806195600, autumn: 1824944400 }; // 01:00 UTC on each change
    for (const [name, at] of Object.entries(days)) {
      out[name] = {};
      for (const id of ['1h', '24h']) {
        const end = at + (id === '1h' ? 1800 : 6 * 3600);
        const p = await page({ zone: 'Europe/Dublin', now: end, live: { at: end } });
        await p.open();
        await p.click(p.one('#space-activity [data-period="' + id + '"]'));
        const track = p.one('#space-activity .act-net .act-x__track');
        out[name][id] = track.querySelectorAll('.act-x__t').map((t) => [t.textContent, Math.round(parseFloat(t.style.left) + shiftOf(track.style.transform))])
          .filter((t) => t[1] >= 0 && t[1] <= 300);
      }
    }
    return out;
  },

  // The day marks under the 30 day graph.
  async dayMarks() {
    const end = 1806195600;
    const p = await page({ zone: 'Europe/Dublin', now: end, live: { at: end } });
    await p.open();
    await p.click(p.one('#space-activity [data-period="30d"]'));
    return p.one('#space-activity .act-net .act-x__track').querySelectorAll('.act-x__t').map((t) => t.textContent);
  },

  // An hour with a single reading: it is drawn as a dot, with no scale while nothing else is.
  async lone() {
    const p = await page({ history: (period) => {
      const h = history(period);
      h.points = h.points.slice(50, 51);
      return Promise.resolve(h);
    } });
    await p.open();
    await p.click(p.one('#space-activity [data-period="1h"]'));
    const line = p.one('#space-activity .act-net .act-ln--down').getAttribute('d');
    return { line };
  },

  // History that began half an hour ago: the line starts at its first reading, and the graph
  // says from when beside it.
  async starts() {
    const p = await page({ live: { since: NOW - 1800 }, history: (period) => {
      const h = history(period);
      h.since = NOW - 1800;
      h.points = h.points.filter((x) => x.at >= NOW - 1800);
      return Promise.resolve(h);
    } });
    await p.open();
    await p.click(p.one('#space-activity [data-period="1h"]'));
    const g = p.one('#space-activity .act-net .act-slide');
    const first = stretches(p.one('#space-activity .act-net .act-ln--down').getAttribute('d'))[0][0][0] + shiftOf(g.style.transform);
    const note = p.one('#space-activity .act-net .act-chart__empty');
    return { first, note: note.hidden ? null : note.textContent, aside: note.classList.contains('is-aside') };
  },

  // A period on its way, then one that could not be had.
  async waits() {
    const pending = await page({ history: () => new Promise(() => {}) });
    await pending.open();
    await pending.click(pending.one('#space-activity [data-period="1h"]'));
    const failing = await page({ history: () => Promise.reject(new Error('down')) });
    await failing.open();
    await failing.click(failing.one('#space-activity [data-period="1h"]'));
    const note = (p) => { const n = p.one('#space-activity .act-net .act-chart__empty'); return n.hidden ? null : n.textContent; };
    return { loading: note(pending), failed: note(failing) };
  },

  // Another period comes in by one fade, never by moving the old graph into the new.
  async fade() {
    const p = await page({ motion: true });
    await p.open();
    const at = p.frames();
    const was = p.anims.length;
    await p.click(p.one('#space-activity [data-period="1h"]'));
    const fades = p.anims.slice(was).filter((a) => /act-slide/.test(a.node.className) && a.frames[0].opacity === 0).length;
    return { frames: p.frames() - at, fades };
  },

  async emptySaid() {
    const p = await page({ history: (period) => Promise.resolve({ ...history(period), points: [] }) });
    await p.open();
    await p.click(p.one('#space-activity [data-period="1h"]'));
    return p.one('#space-activity .act-net .act-grow').getAttribute('aria-label');
  },

  async summary() {
    const p = await page();
    await p.open();
    await p.click(p.one('#space-activity [data-period="1h"]'));
    return p.one('#space-activity .act-net .act-grow').getAttribute('aria-label');
  },

  // The times under the graph, and where they stand, for three periods.
  async ticks() {
    const p = await page();
    await p.open();
    const out = {};
    for (const id of ['live', '1h', '24h']) {
      await p.click(p.one('#space-activity [data-period="' + id + '"]'));
      const track = p.one('#space-activity .act-net .act-x__track');
      const shift = shiftOf(track.style.transform);
      out[id] = track.querySelectorAll('.act-x__t').map((t) => [t.textContent, Math.round(parseFloat(t.style.left) + shift)])
        .filter((t) => t[1] >= 0 && t[1] <= 300);
      out[id + 'Shown'] = track.querySelectorAll('.act-x__t').filter((t) => !t.classList.contains('is-out')).map((t) => t.textContent);
    }
    return out;
  },

  // The fade each time label has when it is measured, and once it is laid out.
  async labelFirstLook() {
    const p = await page({ motion: true });
    await p.open();
    const track = p.one('#space-activity .act-net .act-x__track');
    const measured = [];
    const append = track.append;
    track.append = (s) => {
      Object.defineProperty(s, 'offsetWidth', { get() { measured.push(s.style.transition); return 56; } });
      append.call(track, s);
    };
    await p.click(p.one('#space-activity [data-period="1h"]'));
    return { measured, after: [...new Set(track.querySelectorAll('.act-x__t').map((t) => t.style.transition))] };
  },

  // Live's 12:00:00 as answers come two seconds of the clock apart, and after the graph is made
  // 200 px wide: shown only while it is whole for all of the slide to come.
  async cutLabel() {
    const answer = (n) => minute(n, () => 0, () => 10);
    const p = await page({ motion: true, live: answer(0) });
    await p.open();
    const noon = () => {
      const t = p.one('#space-activity .act-net .act-x__track').querySelectorAll('.act-x__t').find((x) => x.textContent === '12:00:00');
      return t ? !t.classList.contains('is-out') : null;
    };
    const shown = [];
    for (let n = 1; n <= 4; n++) { p.clock.now += 2000; p.set(answer(n)); await p.tick(); shown.push(noon()); }
    const box = p.one('#space-activity .act-net .act-chart');
    Object.defineProperty(box, 'clientWidth', { get() { return 200; } });
    p.clock.now += 2000;
    p.set(answer(5));
    await p.tick();
    return { shown, wider: noon() };
  },

  // An answer 90 s on, then the same answer drawn again: the paths are laid out from the window
  // where it is, and the newest reading stays at the right edge.
  async sameEnd() {
    const answer = (n) => minute(n, () => 0, () => 10);
    const p = await page({ motion: true, live: answer(0) });
    await p.open();
    const g = p.one('#space-activity .act-net .act-slide');
    const edge = () => { const line = stretches(p.one('#space-activity .act-net .act-ln--down').getAttribute('d'))[0]; return line[line.length - 1][0] + shiftOf(g.style.transform); };
    p.clock.now += 2000;
    p.set(answer(45));
    await p.tick();
    const slid = edge();
    p.clock.now += 2000;
    await p.tick();
    return { slid, again: edge() };
  },

  // The grown CPU graph's name for a screen reader.
  async bigSaid() {
    const p = await page();
    await p.open();
    p.doc.querySelectorAll('#space-activity .act-res')[0].querySelector('.act-grow').focus();
    await p.key('Enter');
    return p.one('.act-big .act-chart').getAttribute('aria-label');
  },
};

(async () => {
  const name = process.argv[2];
  process.stdout.write(JSON.stringify(await scenarios[name]()));
})().catch((e) => { console.error(e.stack || e); process.exit(1); });
