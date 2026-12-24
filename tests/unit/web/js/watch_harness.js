// Runs the real scripts under static/js/watch against a tiny fake DOM and prints the outcome of one
// scenario as JSON. Usage: node watch_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

const { Node, makeDocument, build, click, settle } = require('./fake_dom');


function load(opts = {}) {
  const doc = makeDocument();
  const timers = [];
  const ctx = {
    document: doc, console, JSON, Array, Object, String, Math, Promise, WeakMap, parseInt, parseFloat, Error,
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout: () => {},
    AbortController: class { abort() {} },
    getComputedStyle: () => ({ getPropertyValue: () => '', display: 'block' }),
    matchMedia: () => ({ matches: !opts.motion }),
    requestAnimationFrame: (fn) => fn(),
    innerHeight: 900,
    innerWidth: 1280,
    location: { pathname: '/watch/show/3000', search: '?season=1', reload() {} },
    history: { pushState() {} },
    MM: { api: { post: () => Promise.resolve({}), get: () => Promise.resolve({ items: [] }), messageOf: (_e, f) => f } },
    addEventListener() {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
  };
  doc.dispatchEvent = () => {};
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance;
  vm.createContext(ctx);
  return { ctx, doc, run: () => ['core/dom.js', 'watch/core.js', 'watch/keep.js', 'watch/marks.js', 'watch/search.js', 'watch.js']
    .forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx)) };
}

/* A page of two titles with a Keep each. */
function keepPage(doc) {
  const card = (id, title) => ['article', { class: 'watch-card' },
    ['a', { class: 'watch-card__link' }, ['span', { class: 'watch-card__poster' }, title]],
    ['button', { class: 'watch-keep', 'aria-label': 'Keep ' + title }, 'Keep']];
  return build(doc, ['div', { class: 'watch-page', id: 'watch-page' },
    ['div', { class: 'watch-rows' },
      ['section', { class: 'watch-row' },
        ['div', { class: 'watch-row__scroll' }, card('1100', 'Leaving Film'), card('1101', 'Northbound')]]],
  ]);
}

const scenarios = {
  // A card taken out of its row, with motion on.
  async cardExit() {
    const page = load({ motion: true });
    const tokens = { '--dur-fast': '150ms', '--dur': '200ms', '--dur-slow': '.25s' };
    page.ctx.getComputedStyle = () => ({ getPropertyValue: (n) => tokens[n] || '', display: 'block' });
    const anims = [];
    page.doc.body.appendChild(keepPage(page.doc));
    Node.prototype.animate = function (frames, timing) {
      const anim = { node: this, frames, timing, cancel() {} };
      anims.push(anim);
      return anim;
    };
    page.run();
    const card = page.doc.querySelector('.watch-card');
    page.ctx.MMWatch.keep.fromRow(card, card.closest('.watch-row'), true, '.watch-card__link');
    const exit = anims.find((a) => a.node === card);
    const at = (prop, test) => exit.frames.filter((f) => prop in f && test(f[prop])).map((f) => f.offset);
    return {
      duration: exit.timing.duration,
      // The last moment the slot is still fully open, and the first the card is gone.
      lastOpen: Math.max(...at('width', (v) => v !== '0px')),
      faded: Math.min(...at('opacity', (v) => v === 0)),
      pinned: card.children.map((c) => c.style.minWidth || ''),
    };
  },

  // What a block taller than nothing by its own rules is at the start and the end of its fold.
  async fold() {
    const page = load({ motion: true });
    page.ctx.getComputedStyle = () => ({ getPropertyValue: () => '', minHeight: '420px', paddingTop: '24px', paddingBottom: '44px', marginTop: '16px', marginBottom: '0px', rowGap: 'normal' });
    let frames = null;
    Node.prototype.animate = function (f) { frames = f; return { cancel() {} }; };
    const banner = page.doc.body.appendChild(build(page.doc, ['section', {}]));
    page.run();
    page.ctx.MMWatch.keep.foldAway(banner);
    const room = (f) => ['height', 'minHeight', 'paddingTop', 'paddingBottom', 'marginTop', 'marginBottom'].map((k) => parseFloat(f[k]));
    return frames.map(room);
  },

  // Where a row in a group that has no box of its own ends its fold, in a column of rows 30px apart.
  async foldInGroup() {
    const page = load({ motion: true });
    page.ctx.getComputedStyle = (n) => ({ getPropertyValue: () => '', ...(n.id === 'rows' ? { display: 'flex', rowGap: '30px' } : { display: n.id === 'group' ? 'contents' : 'block', rowGap: 'normal' }) });
    const ends = [];
    Node.prototype.animate = function (f) { ends.push([f[1].marginTop, f[1].marginBottom]); return { cancel() {} }; };
    page.doc.body.appendChild(build(page.doc, ['div', { id: 'rows' }, ['div', { id: 'group' }, ['section', { id: 'first' }], ['section', { id: 'next' }]]]));
    page.run();
    ['first', 'next'].forEach((id) => page.ctx.MMWatch.keep.foldAway(page.doc.getElementById(id)));
    return ends;
  },

  // The grid-stack fade: both nodes share one cell while it runs, then only the new one is left.
  async swap() {
    const page = load({ motion: true });
    const anims = [];
    Node.prototype.animate = function (frames, timing) {
      const anim = { node: this, frames, timing, cancel() {} };
      anims.push(anim);
      return anim;
    };
    page.run();
    const doc = page.doc;
    const host = build(doc, ['div', { id: 'host' }, ['p', { id: 'old' }, 'old']]);
    doc.body.appendChild(host);
    const oldNode = doc.getElementById('old');
    const fresh = build(doc, ['p', { id: 'new' }, 'new']);
    const done = page.ctx.MMWatch.core.swap(oldNode, fresh);
    const stacked = oldNode.parentNode === fresh.parentNode && oldNode.parentNode !== host;
    const cell = [oldNode.style.gridArea, fresh.style.gridArea];
    const faded = anims.map((a) => [a.node.id, a.frames[0].opacity, a.frames[1].opacity]);
    anims.find((a) => a.node === oldNode).onfinish();
    await done;
    return { stacked, cell, faded, after: host.children.map((c) => c.id), oldGone: !host.contains(oldNode) };
  },

  // Focus put in the new view while it fades in is still there once the fade has ended and it
  // has moved to where the old one was (a browser drops the focus of a node that moves).
  async swapFocus() {
    const page = load({ motion: true });
    const anims = [];
    Node.prototype.animate = function () { const a = { node: this, cancel() {} }; anims.push(a); return a; };
    const remove = Node.prototype.remove;
    Node.prototype.remove = function () {
      if (this.contains(this.ownerDocument.activeElement)) this.ownerDocument.activeElement = this.ownerDocument.body;
      remove.call(this);
    };
    page.run();
    const host = build(page.doc, ['div', { id: 'host' }, ['p', { id: 'old' }, 'old']]);
    page.doc.body.appendChild(host);
    const fresh = build(page.doc, ['p', { id: 'new' }, ['a', { id: 'go' }, 'Go']]);
    const done = page.ctx.MMWatch.core.swap(page.doc.getElementById('old'), fresh);
    page.doc.getElementById('go').focus();
    anims.find((a) => a.node !== fresh).onfinish();
    await done;
    return page.doc.activeElement.id;
  },

  // What has eased in, in the view that goes and in the one that comes, while both are moved into
  // the fade's cell and once the new one is moved out of it: what would ease in again.
  async swapEased() {
    const page = load({ motion: true });
    const anims = [];
    Node.prototype.animate = function () { const a = { node: this, cancel() {} }; anims.push(a); return a; };
    page.run();
    const doc = page.doc;
    const host = build(doc, ['div', {}, ['p', { id: 'old', class: 'fade-in' }, ['b', { class: 'fade-in' }, 'old']]]);
    doc.body.appendChild(host);
    const oldNode = doc.getElementById('old');
    const eased = (n) => [n].concat(n.descendants()).filter((x) => x.classList.contains('fade-in')).length;
    const before = eased(host);
    const fresh = build(doc, ['p', { class: 'fade-in' }, ['b', { class: 'fade-in' }, 'new']]);
    const done = page.ctx.MMWatch.core.swap(oldNode, fresh);
    const going = eased(oldNode);
    anims.find((a) => a.node === oldNode).onfinish();
    await done;
    return { before, going, left: eased(host) };
  },

  // A drop or a newer swap while a fade runs wins: the older fade's end never puts back a dropped
  // view, nor loses the newer one (whichever fade ends first).
  async swapInterrupted() {
    const page = load({ motion: true });
    const anims = [];
    Node.prototype.animate = function (frames) {
      const anim = { node: this, frames, cancel() {} };
      anims.push(anim);
      return anim;
    };
    page.run();
    const doc = page.doc;
    const swap = page.ctx.MMWatch.core.swap;
    const fadeOut = (node) => anims.find((a) => a.node === node && a.frames[0].opacity === 1).onfinish();
    const ids = (host) => host.descendants().filter((n) => /^v/.test(n.id)).map((n) => n.id);
    const stage = () => {
      const host = build(doc, ['div', { id: 'host' }, ['p', { id: 'v0' }, 'v0']]);
      doc.body.appendChild(host);
      return { host, v0: doc.getElementById('v0'), v1: build(doc, ['p', { id: 'v1' }, 'v1']), v2: build(doc, ['p', { id: 'v2' }, 'v2']) };
    };

    let t = stage();
    swap(t.v0, t.v1);
    t.v1.remove();
    fadeOut(t.v0);
    await settle();
    const dropped = ids(t.host);
    t.host.remove();

    const order = async (firstEnds) => {
      t = stage();
      swap(t.v0, t.v1);
      swap(t.v1, t.v2);
      const newerCell = t.v2.style.gridArea;
      const oneStack = t.v2.parentNode === t.v0.parentNode && t.v1.parentNode === t.v0.parentNode;
      const [a, b] = firstEnds === 'older' ? [t.v0, t.v1] : [t.v1, t.v0];
      fadeOut(a);
      await settle();
      const between = ids(t.host);
      fadeOut(b);
      await settle();
      const out = { newerCell, oneStack, between, after: ids(t.host), direct: t.v2.parentNode === t.host, cell: t.v2.style.gridArea || '' };
      t.host.remove();
      return out;
    };
    return { dropped, olderEndsFirst: await order('older'), newerEndsFirst: await order('newer') };
  },

  // A swap given the node still fading out (a caller that found it first) ends with one view, the
  // newest, in any order of fade ends; while it runs only the newest is not inert.
  async swapLeaving() {
    const page = load({ motion: true });
    const anims = [];
    Node.prototype.animate = function (frames) {
      const anim = { node: this, frames, cancel() { this.cancelled = true; } };
      anims.push(anim);
      return anim;
    };
    page.run();
    const doc = page.doc;
    const swap = page.ctx.MMWatch.core.swap;
    const ids = (host) => host.descendants().filter((n) => /^v/.test(n.id)).map((n) => n.id);
    const run = async (endFirst) => {
      anims.length = 0;
      const host = build(doc, ['div', { id: 'host' }, ['p', { id: 'v0' }, 'v0']]);
      doc.body.appendChild(host);
      const v = [doc.getElementById('v0'), build(doc, ['p', { id: 'v1' }, 'v1']), build(doc, ['p', { id: 'v2' }, 'v2']), build(doc, ['p', { id: 'v3' }, 'v3'])];
      let done = swap(v[0], v[1]);
      done = swap(v[0], v[2]);
      swap(v[0], v[3]);
      const during = { shown: v.filter((n) => !n.hasAttribute('inert') && host.contains(n)).map((n) => n.id), all: ids(host) };
      const outs = anims.filter((a) => a.frames[1].opacity === 0 && !a.cancelled);
      (endFirst === 'oldest' ? outs : outs.slice().reverse()).forEach((a) => a.onfinish && a.onfinish());
      await done;
      const out = { during, after: ids(host), direct: v[3].parentNode === host, inert: v.some((n) => n.hasAttribute('inert')) };
      host.remove();
      return out;
    };
    return { oldestEndsFirst: await run('oldest'), newestEndsFirst: await run('newest') };
  },

  // With reduced motion the swap is immediate and runs no animation.
  async swapReduced() {
    const page = load();
    let animated = false;
    Node.prototype.animate = function () { animated = true; return {}; };
    page.run();
    const doc = page.doc;
    const host = build(doc, ['div', { id: 'host' }, ['p', { id: 'old' }, 'old']]);
    doc.body.appendChild(host);
    await page.ctx.MMWatch.core.swap(doc.getElementById('old'), build(doc, ['p', { id: 'new' }, 'new']));
    return { after: host.children.map((c) => c.id), animated };
  },

  // FLIP: a node that moved slides from its old place; one that stayed is left alone.
  async flip() {
    const page = load({ motion: true });
    const anims = [];
    Node.prototype.animate = function (frames) { anims.push({ node: this, frames }); return { cancel: () => {} }; };
    page.run();
    const doc = page.doc;
    const a = build(doc, ['i', { id: 'a' }]);
    const b = build(doc, ['i', { id: 'b' }]);
    const at = { a: { left: 0, top: 0 }, b: { left: 50, top: 0 } };
    [a, b].forEach((n) => { n.getBoundingClientRect = () => at[n.id]; });
    const play = page.ctx.MMWatch.core.flip([a, b]);
    at.a = { left: 30, top: 10 };
    play();
    const moved = anims.map((x) => [x.node.id, x.frames[0].transform, x.frames[1].transform]);
    // Seen halfway, it is moved again.
    let way = { left: -15, top: -5 };
    const rest = { left: 30, top: 10 };
    Node.prototype.animate = function (frames) { anims.push({ node: this, frames }); return { cancel: () => { way = { left: 0, top: 0 }; } }; };
    a.getBoundingClientRect = () => ({ left: rest.left + way.left, top: rest.top + way.top });
    way = { left: 0, top: 0 };
    const begin = page.ctx.MMWatch.core.flip([a]);
    rest.left = 60;
    begin();
    way = { left: -15, top: -5 };
    const on = page.ctx.MMWatch.core.flip([a]);
    rest.left = 80;
    on();
    return { moved, again: anims[anims.length - 1].frames[0].transform };
  },

};

const name = process.argv[2];
if (!scenarios[name]) { console.error('unknown scenario ' + name); process.exit(2); }
scenarios[name]().then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
