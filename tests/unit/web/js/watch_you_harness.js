// Runs the pane over Watch (watch/you.js) with the real address.js, modal-a11y.js and ui-feedback.js
// against the fake DOM and a fake history, and prints one scenario's outcome as JSON.
// Usage: node watch_you_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

// What is inert is so by its property here, as the attribute reflects it in a browser.
const baseClosest = Node.prototype.closest;
Node.prototype.closest = function (sel) {
  if (sel !== '[inert]') return baseClosest.call(this, sel);
  for (let a = this; a && a.nodeType === 1; a = a.parentNode) if (a.inert) return a;
  return null;
};
Node.prototype.removeChild = function (c) { c.remove(); return c; };
Object.defineProperty(Node.prototype, 'hidden', {
  get() { return this.hasAttribute('hidden'); },
  set(on) { this.toggleAttribute('hidden', !!on); },
});
// Each animation asked for, kept running until the scenario finishes it.
const animations = [];
Node.prototype.animate = function (frames, opts) {
  const a = { el: this, frames, opts, onfinish: null, cancelled: false, finish() { if (this.onfinish) this.onfinish(); }, cancel() { this.cancelled = true; } };
  animations.push(a);
  return a;
};

const view = (name, title, kids) => ['div', { class: 'you-view', 'data-view': name, 'data-title': title }, ...kids];
const pane = (name, scripts, views, styles = '') => ['div', { 'data-you-group': name, 'data-styles': styles, 'data-scripts': scripts }, ...views];
const PASSWORD_CSS = '/static/css/password.css?v=1';
const FRAGMENTS = {
  '/pane/profile': pane('profile', '/static/js/reauth.js?v=1 /static/js/account.js?v=1', [
    view('profile', 'Profile', [['button', { id: 'to-email', 'data-you-go': 'profile/password' }], ['a', { id: 'to-history', href: '/history?action=plays&bogus=1' }], ['button', { id: 'last' }],
      ['div', { id: 'inner', class: 'scroller' }, ['p', { id: 'deep' }]]]),
    view('profile/password', 'Password', [['input', { id: 'email' }], ['a', { id: 'out', href: '/help' }],
      ['form', { id: 'loose', method: 'post' }], ['form', { id: 'logout', method: 'post', action: '/api/auth/logout' }], ['div', { class: 'pf-foot' }]]),
    view('profile/notifications', 'Your emails', [['input', { id: 'weekly' }]]),
    view('profile/subtitles', 'Subtitles', [['button', { id: 'to-sublang', 'data-you-go': 'profile/subtitles/language' }]]),
    view('profile/subtitles/language', 'Subtitle language', [['button', { id: 'lang' }]])], PASSWORD_CSS),
  '/pane/activity': pane('activity', '/static/js/reauth.js?v=1 /static/js/history.js?v=1', [view('history', 'Activity', [])]),
  '/pane/tiles': pane('tiles', '', [view('settings', 'Settings', [['a', { id: 'tile-connections', 'data-tile': 'connections', href: '/?you=settings/connections' }]])]),
  '/pane/connections': pane('connections', '/static/js/panel/connections.js?v=1', [view('settings/connections', 'Connections', [['button', { id: 'field' }]])], PASSWORD_CSS),
  '/pane/ai': pane('ai', '', [view('settings/ai', 'AI', [['div', { class: 'stx__body', id: 'ai-body' }]])]),
  '/pane/libraries': pane('libraries', '', [view('settings/libraries', 'Libraries', []), view('settings/libraries/*', 'One library', [])]),
  '/pane/disk': pane('disk', '', ['storage', 'storage/reclaimable', 'storage/evicted', 'storage/add', 'storage/disk/*'].map((n) => view(n, { storage: 'Disk space', 'storage/reclaimable': 'Next to go', 'storage/evicted': 'Evicted', 'storage/add': 'Add a disk', 'storage/disk/*': 'Disk' }[n], []))),
  '/pane/downloads': pane('downloads', '', [view('downloads', 'Downloads', [['button', { id: 'to-order', 'data-you-go': 'downloads/order' }]]),
    view('downloads/indexer-*', 'Indexer', []), view('downloads/indexer-new', 'Add an indexer', []), view('downloads/copies/*', 'Other copies', []), view('downloads/order', 'Who goes first', [])]),
  '/pane/people': pane('people', '', [view('settings/users', 'People', []), view('settings/users/*', 'People', [])]),
};

function open(url, opts = {}) {
  // opts.tab is the tab of a page loaded again: the same history, everything else new.
  const tab = opts.tab || { entries: [{ url, state: null }], index: 0, calls: [] };
  const doc = makeDocument();
  doc.head = doc.documentElement.insertBefore(doc.createElement('head'), doc.body);
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).slice().forEach((fn) => fn(e));
  const timers = [];
  const idles = [];
  const winListeners = {};
  const clock = { now: 1000 };
  const fetched = [];
  const assets = [];
  const toasts = [];
  const told = [];
  const assigned = [];
  const reloads = []; // the address the page was at each time it asked to be loaded again
  const here = () => new URL(tab.entries[tab.index].url, 'http://mm');

  doc.body.appendChild(build(doc, ['header', { class: 'nav-glass', id: 'nav' }, ['button', { class: 'profile-btn', id: 'btn', 'aria-expanded': 'false' }]]));
  doc.body.appendChild(build(doc, ['main', { id: 'main-content' }, ['div', { id: 'watch-browse' },
    ['a', { id: 'open-settings', href: '/settings#setg-general' }], ['a', { id: 'card', href: '/#title=movie-1' }]]]));
  doc.body.appendChild(build(doc, ['div', Object.assign({ class: 'you', id: 'you', hidden: '' }, opts.viewer ? {} : { 'data-admin': '' }),
    ['div', { class: 'you__veil', id: 'veil', 'data-you-close': '' }],
    ['section', { class: 'you__panel', id: 'panel', role: 'dialog', tabindex: '-1' },
      ['div', { class: 'you__grab', id: 'grab' }],
      ['header', { class: 'you__bar', id: 'bar' },
        ['button', { class: 'you__back is-off', id: 'up', 'data-you-back': '' }, ['span', { class: 'you__back-label', id: 'up-label' }]],
        ['h2', { class: 'you__title', id: 'title', tabindex: '-1' }],
        ['button', { class: 'you__close', id: 'x', 'data-you-close': '' }]],
      ['div', { class: 'you__wait', id: 'wait' }],
      ['div', { class: 'you__views', id: 'views' }]]]));
  const $ = (id) => doc.getElementById(id);

  const media = (q) => ({
    get matches() { return /reduce/.test(q) ? !!opts.calm : !!opts.phone; },
    addEventListener: (t, fn) => { if (/max-width/.test(q)) phones.push(fn); },
  });
  const phones = [];
  // The window made a phone's or not, and what listens to its width told.
  const toPhone = (phone) => { opts.phone = phone; phones.forEach((fn) => fn({ matches: phone })); };
  const go = (by) => {
    const to = tab.index + by;
    if (to < 0 || to >= tab.entries.length || by === 0) return;
    tab.index = to;
    (winListeners.popstate || []).slice().forEach((fn) => fn({}));
  };
  const server = opts.server || (() => null);
  const fragments = Object.assign({}, FRAGMENTS, opts.fragments);
  // With opts.hold, every fragment waits until release() lets them all through.
  const held = [];
  const release = () => held.splice(0).forEach((fn) => fn());
  const ctx = {
    document: doc, console, JSON, URL, URLSearchParams, Object, Array, Math, Error, Infinity, Promise, WeakMap,
    navigator: { platform: 'Linux' },
    performance: { now: () => clock.now },
    requestAnimationFrame: (fn) => timers.push({ fn, ms: 0, on: true }),
    // The page is idle only when a scenario says so.
    requestIdleCallback: (fn) => { idles.push(fn); },
    setTimeout: (fn, ms) => { timers.push({ fn, ms, on: true }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].on = false; },
    addEventListener: (t, fn) => { (winListeners[t] = winListeners[t] || []).push(fn); },
    removeEventListener: (t, fn) => { winListeners[t] = (winListeners[t] || []).filter((f) => f !== fn); },
    scrollTo() {}, scrollY: 0, innerHeight: 900, innerWidth: 1200,
    getComputedStyle: (el) => ({ visibility: el.closest('[hidden]') ? 'hidden' : 'visible', transitionDuration: '0s', transitionDelay: '0s' }),
    matchMedia: media,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    Date: { now: () => clock.now },
    sessionStorage: { getItem: () => null, setItem() {} },
    fetch: (u) => {
      fetched.push(u);
      const page = u.split('?')[0];
      const said = server(page) || { status: 200 };
      const res = { status: said.status, redirected: !!said.to, url: 'http://mm' + (said.to || u), text: () => Promise.resolve(JSON.stringify(fragments[page])) };
      return opts.hold ? new Promise((r) => held.push(() => r(res))) : Promise.resolve(res);
    },
    history: {
      scrollRestoration: 'auto',
      get state() { const s = tab.entries[tab.index].state; return s === null ? null : JSON.parse(JSON.stringify(s)); },
      pushState(state, _t, u) {
        tab.calls.push('push ' + u);
        tab.entries = tab.entries.slice(0, tab.index + 1).concat({ url: u, state: JSON.parse(JSON.stringify(state)) });
        tab.index++;
      },
      replaceState(state, _t, u) { tab.entries[tab.index] = { url: u.replace(/^http:\/\/mm/, ''), state: JSON.parse(JSON.stringify(state)) }; },
      go(by) { tab.calls.push('go ' + by); setImmediate(() => go(by)); },
      back() { this.go(-1); },
    },
    location: {
      get pathname() { return here().pathname; },
      get search() { return here().search; },
      get hash() { return here().hash; },
      get href() { return here().href; },
      assign: (u) => assigned.push(u),
      reload: () => reloads.push(tab.entries[tab.index].url),
    },
  };
  ctx.window = ctx;
  // Where the browser has view transitions: what is named before and after each step, and its kind.
  const moves = [];
  if (opts.transitions) {
    const named = () => [doc.body, ...doc.body.querySelectorAll('*')].filter((n) => n.style.viewTransitionName)
      .map((n) => [n.style.viewTransitionName, n.getAttribute('data-tile') || n.getAttribute('class') || n.getAttribute('data-v')]);
    doc.startViewTransition = (update) => {
      const move = { kind: doc.documentElement.getAttribute('data-vt'), before: named() };
      moves.push(move);
      const drawn = update();
      if (drawn) drawn.then(() => { move.after = named(); }); else move.after = named();
      return { ready: Promise.resolve(), finished: Promise.resolve() };
    };
  }
  vm.createContext(ctx);
  require('./fake_reach')(ctx);
  // Each script added to the page loads a moment later; what was loaded by then is noted.
  const append = doc.head.appendChild.bind(doc.head);
  doc.head.appendChild = (el) => {
    append(el);
    if (el.rel === 'preload') { preloads.push([el.href, el.as, loaded.length]); return el; }
    assets.push(el.src || el.href);
    // A script named in opts.fails fails that many times as it is added.
    if (fails[el.src] > 0) { fails[el.src] -= 1; setImmediate(() => el.onerror()); return el; }
    setImmediate(() => { if (el.src) loaded.push(el.src); if (el.onload) el.onload(); });
    return el;
  };
  const fails = { ...opts.fails };
  const loaded = [];
  const preloads = []; // [href, as, how many scripts had loaded]
  ['core/api.js', 'core/dom.js', 'modal-a11y.js', 'ui-feedback.js', 'watch/core.js', 'watch/address.js', 'watch/you.js']
    .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  ctx.UIFeedback.error = (m) => toasts.push(m);
  // Where Chromecast is on: whether Google's script has been added to this page.
  if (opts.cast) ctx.MM.castSender = { touched: () => opts.cast.touched };
  ctx.MM.you.insert = (html) => {
    const node = build(doc, JSON.parse(html));
    node.querySelectorAll('.you-view').forEach((v) => { v.inert = true; });
    $('views').appendChild(node);
    return node;
  };
  ['mm:you-shown', 'mm:you-hidden'].forEach((t) => doc.addEventListener(t, (e) => told.push(t.slice(7) + ' ' + e.detail.group + ' ' + e.detail.view)));

  const event = (type, target, extra) => {
    const e = { type, target, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, ...extra };
    for (let a = target; a; a = a.parentNode) (a.listeners[type] || []).slice().forEach((fn) => fn(e));
    (doc.listeners[type] || []).slice().forEach((fn) => fn(e));
    (winListeners[type] || []).slice().forEach((fn) => fn(e));
    return e;
  };
  const late = () => { for (let n = 0; n < 5; n++) timers.filter((t) => t.on).forEach((t) => { t.on = false; t.fn(); }); };
  const api = {
    doc, tab, $, ctx, fetched, assets, loaded, preloads, toasts, told, assigned, reloads, timers, clock, winListeners, toPhone, release, animations, moves,
    label: () => $('up-label').textContent,
    idle: async () => { idles.splice(0).forEach((fn) => fn({ didTimeout: false, timeRemaining: () => 50 })); await api.settle(); },
    you: ctx.MM.you,
    at: () => tab.entries[tab.index].url,
    settle: async () => { for (let i = 0; i < 4; i++) { await settle(); late(); } },
    step: async (by) => { go(by); await api.settle(); },
    click: async (id, extra) => { click(doc, $(id), extra); await api.settle(); },
    key: async (key, extra) => { const e = event('keydown', doc.activeElement, { key, ...extra }); await api.settle(); return e; },
    event,
    upHidden: () => $('up').classList.contains('is-off'),
    // The sheet pulled down by its handle, far enough to close it.
    pull: async () => {
      const send = (type, y, t) => ($('grab').listeners[type] || []).forEach((fn) => fn({ type, pointerId: 1, button: 0, clientY: y, timeStamp: t, target: $('grab'), currentTarget: $('grab') }));
      send('pointerdown', 100, 0); send('pointermove', 400, 500); send('pointerup', 400, 600);
      await api.settle();
    },
    focused: () => { const a = doc.activeElement; return a.id || a.textContent || a.tagName; },
    title: () => $('title').textContent,
    // What stands where a group would, when it did not come; null where nothing does.
    lost: () => (doc.getElementById('you').classList.contains('is-lost') ? doc.querySelector('.you__lost').textContent : null),
    retry: async () => { click(doc, doc.querySelector('[data-you-retry]')); await api.settle(); },
    // The question on show, and its answer.
    asked: () => doc.querySelector('.ui-confirm-overlay:not(.is-leaving)'),
    answer: async (yes) => {
      const q = api.asked();
      clock.now += 1000;
      const btns = q.querySelectorAll('button');
      click(doc, btns[yes ? 1 : 0], { detail: 1 });
      await api.settle();
    },
  };
  ctx.MMWatch.address.start();
  return api;
}

/* The pane open on Profile's email, with what was typed in it not yet saved. */
async function dirtyEmail(opts) {
  const p = open('/', opts);
  const state = { dirty: true, discarded: 0 };
  p.you.guard('profile', {
    dirty: (from, to) => state.dirty && from === 'profile/password' && to !== 'profile/password',
    discard: () => { state.dirty = false; state.discarded++; },
    title: 'Discard what you typed?',
    body: 'Your email and password stay as they were.',
  });
  p.$('btn').focus();
  p.you.go('profile');
  await p.settle();
  await p.click('to-email');
  return { p, state };
}

const scenarios = {
  // Opened by the profile button (which Safari does not focus), the downloads button and the disk
  // meter: what each of the two buttons says while the pane is open, and once it is shut.
  async whoSaysOpen() {
    const p = open('/');
    const nav = p.doc.querySelector('#nav');
    nav.appendChild(build(p.doc, ['button', { class: 'dl-chip', id: 'chip', 'aria-expanded': 'false' }]));
    nav.appendChild(build(p.doc, ['button', { class: 'space-meter', id: 'meter' }]));
    const said = () => ['btn', 'chip'].map((id) => p.$(id).getAttribute('aria-expanded'));
    const out = {};
    for (const [place, opener] of [['profile'], ['downloads', 'chip'], ['disk', 'meter']]) {
      p.you.go(place === 'disk' ? 'storage' : place, opener ? { opener: p.$(opener) } : {});
      await p.settle();
      const open = said();
      p.you.close();
      await p.settle();
      out[place] = [open, said()];
    }
    return out;
  },

  // A filter in Activity is an entry of its own: the browser's Back from it tells the page again.
  async filterThenBack() {
    const p = open('/?you=history');
    await p.settle();
    p.ctx.MM.history.address.write({ q: 'dune' }, 'push');
    await p.settle();
    const told = p.told.length;
    await p.step(-1);
    return { told: p.told.slice(told), filter: p.ctx.MM.history.address.read().toString(), title: p.title() };
  },

  // A link to the pane's address, as a reload or a shared link: Back closes it and stays on Watch.
  async deepLinkBack() {
    const p = open('/?you=profile');
    await p.settle();
    const opened = { entries: p.tab.entries.map((e) => e.url), shown: p.you.shown('profile'), title: p.title(), focus: p.focused() };
    await p.step(-1);
    return { opened, at: p.at(), shown: p.you.shown('profile'), hidden: p.$('you').hasAttribute('hidden'), focus: p.focused(), told: p.told };
  },

  async backWhileDirty() {
    const { p, state } = await dirtyEmail();
    await p.step(-1);
    const asked = { at: p.at(), title: p.title(), q: p.asked() && p.asked().querySelector('.ui-confirm-title').textContent, focus: p.focused() };
    await p.answer(false);
    const kept = { at: p.at(), title: p.title(), discarded: state.discarded, focus: p.focused() };
    await p.step(-1);
    await p.answer(true);
    return { asked, kept, discarded: { at: p.at(), title: p.title(), discarded: state.discarded } };
  },

  // What close() answers: false when Keep editing keeps the pane, true once it goes, false when shut.
  async closeAnswers() {
    const { p } = await dirtyEmail();
    const kept = p.you.close();
    await p.answer(false);
    const discarded = p.you.close();
    await p.answer(true);
    const plain = open('/');
    plain.you.go('profile');
    await plain.settle();
    const clean = plain.you.close();
    await plain.settle();
    const shut = plain.you.close();
    return { kept: await kept, discarded: await discarded, clean: await clean, shut: await shut, at: p.at() };
  },

  async everyWayOut() {
    const { p, state } = await dirtyEmail({ phone: true });
    const ways = {
      close: () => p.click('x'),
      veil: () => p.click('veil'),
      escape: () => p.key('Escape'),
      up: () => p.click('up'),
      step: async () => { p.you.go('history'); await p.settle(); },
      link: () => p.click('out'),
      pull: () => p.pull(),
      back: () => p.step(-1),
    };
    const out = {};
    for (const name of Object.keys(ways)) {
      await ways[name]();
      out[name] = [!!p.asked(), p.at()];
      if (p.asked()) await p.answer(false);
    }
    const leave = p.event('beforeunload', p.doc.body, { returnValue: undefined });
    out.unload = [leave.defaultPrevented, leave.returnValue];
    state.dirty = false;
    out.clean = p.event('beforeunload', p.doc.body).defaultPrevented;
    out.assigned = p.assigned;
    return out;
  },

  async tabWraps() {
    const p = open('/');
    p.you.go('profile');
    await p.settle();
    const opened = p.focused();
    p.$('last').focus();
    await p.key('Tab');
    const after = p.focused();
    await p.key('Tab', { shiftKey: true });
    return { opened, after, back: p.focused(), page: [p.$('nav').inert, p.$('watch-browse').getAttribute('aria-hidden')] };
  },

  async focusReturns() {
    const p = open('/');
    p.$('open-settings').focus();
    await p.click('open-settings');
    const opened = [p.at(), p.title(), p.fetched.slice()];
    await p.key('Escape');
    const list = [p.at(), p.title()];
    await p.key('Escape');
    const fromLink = [p.at(), p.focused()];
    const q = open('/?you=history');
    await q.settle();
    await q.click('x');
    return { opened, list, fromLink, deep: [q.at(), q.focused()] };
  },

  oldHashes() {
    const at = (u, opts) => { const p = open(u, opts); return p.at(); };
    return {
      section: at('/?you=settings#setg-libraries'),
      card: at('/?you=settings#intg-openai'),
      plex: at('/?you=profile#plex'),
      unknown: at('/?you=nowhere&h=q%3Dx'),
      history: at('/?you=history&h=action%3Dplays'),
      viewer: at('/?you=settings&q=dune#setg-users', { viewer: true }),
    };
  },

  // An old page of the app loaded directly (a bookmark, a reload) opens the pane as a click does.
  oldPagesLoadedDirectly() {
    const at = (u, opts) => { const p = open(u, opts); return [p.at(), p.tab.entries[p.tab.index].url]; };
    return {
      card: at('/settings#intg-ai'),
      docker: at('/settings#intg-docker'),
      account: at('/account'),
      history: at('/history?action=plays'),
      viewer: at('/settings#setg-users', { viewer: true }),
    };
  },

  // Where each old address leads: as a page, as the pane's own address and as a hash.
  // Where the app's Back leads from a disk's page and from each step of adding one, loaded anew.
  async diskPlaces() {
    const out = {};
    for (const [name, url, steps] of [['disk', '/?you=storage/disk/3', 1], ['step', '/?you=storage/add/what', 2]]) {
      const p = open(url);
      await p.settle();
      const went = [[p.title(), p.label()]];
      for (let i = 0; i < steps; i++) {
        await p.click('up');
        went.push([p.title(), p.at()]);
      }
      out[name] = went;
    }
    const v = open('/?you=storage/add', { viewer: true });
    await v.settle();
    out.viewer = v.at();
    return out;
  },

  async movedAddresses(urls) {
    const out = {};
    for (const u of urls) {
      const p = open(u);
      await p.settle();
      out[u] = decodeURIComponent(p.at());
    }
    return out;
  },

  // The weekly email's old address lands on Email, and the bar says so.
  async oldWeekly() {
    const out = {};
    for (const u of ['/settings/newsletter', '/?you=settings/newsletter']) {
      const p = open(u);
      await p.settle();
      out[u] = [p.at(), p.tab.entries.length];
    }
    return out;
  },

  // A guard whose words and discard depend on where the step goes.
  async guardToldWhere() {
    const p = open('/');
    const thrown = [];
    p.you.guard('profile', { dirty: () => true, discard: (to) => thrown.push(to), title: (to) => 'Leave for ' + to + '?', body: '' });
    p.you.go('profile');
    await p.settle();
    p.you.go('profile/password');
    await p.settle();
    const asked = p.asked().querySelector('.ui-confirm-title').textContent;
    await p.answer(true);
    return { asked, thrown };
  },

  async loginRedirect() {
    const at = async (url) => {
      const p = open(url, { server: () => ({ status: 200, to: '/login' }) });
      await p.settle();
      return p.assigned;
    };
    return { plain: await at('/?you=settings/libraries'), hash: await at('/?you=settings/libraries&h=q%3Dx#title=movie-1') };
  },

  async didNotLoad() {
    const p = open('/', { server: (page) => (page === '/pane/activity' ? { status: 500 } : null) });
    p.you.go('history');
    await p.settle();
    const first = [p.at(), p.title(), p.lost()];
    const tries = () => p.fetched.filter((u) => u.startsWith('/pane/activity')).length;
    const asked = tries();
    await p.retry();
    return { first, asked, again: tries(), lost: p.lost() };
  },

  async viewerPlaces() {
    const own = open('/?you=settings', { viewer: true });
    await own.settle();
    const closed = open('/?you=settings/users', { viewer: true });
    await closed.settle();
    closed.you.go('storage');
    await closed.settle();
    await closed.click('open-settings');
    return { own: [own.title(), own.at()], closed: { at: closed.at(), fetched: closed.fetched, entries: closed.tab.entries.length } };
  },

  async assetsOnce() {
    const p = open('/');
    p.you.go('profile');
    await p.settle();
    await p.click('to-history');
    p.you.go('profile');
    await p.settle();
    p.you.go('history');
    await p.settle();
    return { fetched: p.fetched, assets: p.assets, loaded: p.loaded, at: p.at() };
  },

  async hideTimer() {
    const ms = async (calm) => {
      const p = open('/', { calm });
      p.you.go('profile');
      await p.settle();
      p.you.close();
      await settle();
      const hidden = p.$('you').hidden;
      const early = p.timers.some((t) => t.on && t.ms === 260);
      // The next frame, where the slide starts.
      p.timers.filter((t) => t.on && !t.ms).forEach((t) => { t.on = false; t.fn(); });
      return { waits: p.timers.filter((t) => t.on && t.ms > 0).map((t) => t.ms), hidden, early };
    };
    return { full: await ms(false), calm: await ms(true) };
  },


  async submits() {
    const { p } = await dirtyEmail();
    return { loose: p.event('submit', p.$('loose')).defaultPrevented, logout: p.event('submit', p.$('logout')).defaultPrevented };
  },

  async shownAndScroller() {
    const p = open('/');
    p.you.go('settings/ai');
    await p.settle();
    return {
      shown: [p.you.shown('ai'), p.you.shown('settings'), p.you.shown('profile')],
      scroller: p.you.scroller('settings/ai').getAttribute('id'),
      told: p.told,
      back: [p.upHidden(), p.label()],
    };
  },

  // The pane opened over a title's page closes it: the title's hash is not in the pane's address.
  async overATitle() {
    const p = open('/#title=movie-1');
    p.you.go('profile');
    await p.settle();
    return p.at();
  },
  // A view opened from a title's page: the bar names the title, and each way back leads to it.
  async fromATitle() {
    const view = 'settings/libraries/title-movie-1';
    const out = {};
    for (const phone of [false, true]) {
      const p = open('/', { phone });
      p.ctx.MMWatch.address.push(null, '/#title=movie-1');
      const at = p.at();
      const ways = { up: () => p.click('up'), escape: () => p.key('Escape'), view: () => p.you.up(), x: () => p.click('x') };
      for (const name of Object.keys(ways)) {
        p.you.go(view, { from: 'Quarry' });
        await p.settle();
        const label = p.label();
        await ways[name]();
        await p.settle();
        out[name + (phone ? ' phone' : '')] = [label, p.at() === at, p.you.shown('libraries'), p.tab.entries.length];
      }
      // Within the page it goes one view up, and Back still leads to the title.
      p.you.go(view, { from: 'Quarry' });
      await p.settle();
      p.you.up(true);
      await p.settle();
      const above = [p.at(), p.label()];
      await p.click('up');
      out['within' + (phone ? ' phone' : '')] = above.concat(p.at() === at);
    }
    return out;
  },
  // What is unsaved is asked about on the way back to the title too.
  async fromATitleUnsaved() {
    const p = open('/');
    p.ctx.MMWatch.address.push(null, '/#title=movie-1');
    const at = p.at();
    let dirty = true;
    p.you.guard('settings', { dirty: () => dirty, discard: () => { dirty = false; } });
    p.you.go('settings/libraries/title-movie-1', { from: 'Quarry' });
    await p.settle();
    await p.click('up');
    const asked = [!!p.asked(), p.at() === at];
    await p.answer(true);
    return { asked, back: p.at() === at };
  },
  // Opened from the sheet of a title's page on a phone, whose entry of the history it takes.
  async fromATitlesSheet() {
    const p = open('/');
    p.ctx.MMWatch.address.push(null, '/#title=movie-1');
    const at = p.at();
    p.ctx.history.pushState({ ...p.ctx.history.state, mmSheet: 1 }, '', at);
    p.you.go('settings/libraries/title-movie-1', { from: 'Quarry' });
    await p.settle();
    const entries = p.tab.entries.length;
    await p.click('up');
    // Loaded again with its sheet open, a page stands on that sheet's entry, and its next sheet counts on from it.
    const q = open('/');
    q.ctx.MMWatch.address.push(null, '/#title=movie-1');
    for (const n of [1, 2]) q.ctx.history.pushState({ ...q.ctx.history.state, mmSheet: n }, '', at);
    q.you.go('settings/libraries/title-movie-1', { from: 'Quarry' });
    await q.settle();
    await q.click('up');
    return { entries, back: p.at() === at, sheet: p.ctx.history.state.mmSheet || null, reloaded: [q.at() === at, q.ctx.history.state.mmSheet] };
  },
  // A press that starts in the panel and ends on the veil is a drag, not a way out; one on the veil is.
  async veilDrag() {
    const p = open('/');
    p.you.go('profile');
    await p.settle();
    p.event('pointerdown', p.$('title'));
    await p.click('veil');
    const dragged = [p.you.shown('profile'), p.at()];
    p.event('pointerdown', p.$('veil'));
    await p.click('veil');
    return { dragged, pressed: [p.you.shown('profile'), p.at()] };
  },

  // A tap on the pane on its way out is kept from the page behind; one on the profile button opens it again.
  async tapWhileClosing() {
    const p = open('/');
    p.you.go('profile');
    await p.settle();
    await p.click('x');
    const btn = p.$('btn');
    let reopened = 0;
    btn.click = () => { reopened++; };
    btn.getBoundingClientRect = () => ({ top: 10, bottom: 50, left: 1000, right: 1100, width: 100, height: 40 });
    const away = p.event('click', p.$('veil'), { clientX: 300, clientY: 300, button: 0 });
    const onPanel = p.event('click', p.$('panel'), { clientX: 1200, clientY: 300, button: 0 });
    const afterAway = reopened;
    const on = p.event('click', p.$('veil'), { clientX: 1050, clientY: 30, button: 0 });
    return { away: [away.defaultPrevented, afterAway], onPanel: onPanel.defaultPrevented, button: [on.defaultPrevented, reopened] };
  },

  // With nothing unsaved, as while a picture is sent, Up and the close button still work.
  // A view a step below another: Up and Escape go back to that one, not to the hub.
  async nestedProfile() {
    const p = open('/?you=profile/subtitles');
    await p.settle();
    await p.click('to-sublang');
    const deep = [p.at(), p.title(), p.upHidden()];
    await p.key('Escape');
    const escaped = [p.at(), p.title()];
    await p.click('to-sublang');
    await p.click('up');
    const upped = [p.at(), p.title()];
    await p.click('up');
    return { deep, escaped, upped, hub: [p.at(), p.title(), p.upHidden()] };
  },

  // Security's and Claude's views, and Devices & TVs, which is a row of Profile and of Security.
  async securityViews() {
    const account = ['div', { 'data-you-group': 'profile', 'data-styles': '', 'data-scripts': '' },
      view('profile', 'Profile', [['button', { id: 'to-security', 'data-you-go': 'profile/security' }], ['button', { id: 'to-devices', 'data-you-go': 'profile/devices' }]]),
      view('profile/security', 'Security', [['button', { id: 'from-security', 'data-you-go': 'profile/devices' }]]),
      view('profile/security/two-step', 'Authenticator app', []),
      view('profile/security/codes', 'Recovery codes', []),
      view('profile/claude', 'Connect Claude', []),
      view('profile/devices', 'Devices & TVs', [])];
    const fresh = async (url) => {
      const p = open(url, { fragments: { '/pane/profile': account } });
      await p.settle();
      return p;
    };
    const opened = {};
    for (const path of ['profile/security', 'profile/security/two-step', 'profile/security/codes', 'profile/claude']) {
      const p = await fresh('/?you=' + path);
      opened[path] = p.title();
    }
    const p = await fresh('/?you=profile');
    await p.click('to-security');
    await p.click('from-security');
    await p.click('up');
    const viaSecurity = [p.title()];
    await p.click('up');
    viaSecurity.push(p.title());
    await p.click('to-devices');
    await p.click('up');
    return { opened, viaSecurity, viaProfile: p.title() };
  },

  // The link to Your emails opens its own view, one step below Profile.
  async notificationsLink() {
    const p = open('/?you=profile/notifications');
    await p.settle();
    return { at: p.at(), title: p.title(), upHidden: p.upHidden() };
  },

  // The old Email address shows Your emails, and the address says so.
  async oldEmail() {
    const out = {};
    for (const u of ['/profile/email', '/?you=profile/email']) {
      const p = open(u);
      await p.settle();
      out[u] = [p.at(), p.title(), p.tab.entries.length];
    }
    return out;
  },

  async stillCloses() {
    const p = open('/');
    p.you.guard('profile', { dirty: () => false, discard() {} });
    p.you.go('profile/password');
    await p.settle();
    const ups = [p.upHidden(), !!p.$('up').disabled];
    await p.click('up');
    const upped = [p.at(), p.title(), !!p.asked()];
    p.you.go('profile/password');
    await p.settle();
    await p.click('x');
    return { ups, upped, closed: [p.at(), p.you.shown('profile'), !!p.asked(), !!p.$('x').disabled] };
  },

  // Closed by Back and opened again by Forward before History came: it is shown once, when it comes.
  async forwardWhileLoading() {
    const p = open('/', { hold: true });
    p.you.go('history');
    await p.settle();
    await p.step(-1);
    await p.step(1);
    const waiting = [p.at(), p.you.shown('history'), p.$('you').classList.contains('is-loading')];
    p.release();
    await p.settle();
    p.animations.forEach((a) => a.finish());
    return { waiting, came: [p.title(), p.$('you').classList.contains('is-loading')], told: p.told, fetched: p.fetched };
  },

  // The sheet pulled shut before History came stays shut when it comes.
  async pullWhileLoading() {
    const p = open('/', { hold: true, phone: true });
    p.you.go('history');
    await p.settle();
    await p.pull();
    const pulled = [p.at(), p.you.shown('history')];
    p.release();
    await p.settle();
    const on = p.doc.querySelector('.you-view.is-on');
    return { pulled, after: [p.at(), p.you.shown('history'), p.$('you').hasAttribute('hidden'), !!on], told: p.told };
  },

  // A group's scripts: fetched ahead, before any has run, and then run one after another.
  async scriptsAtOnce() {
    const scripts = ['/static/js/a.js', '/static/js/b.js', '/static/js/c.js'];
    const p = open('/', { fragments: { '/pane/profile': pane('profile', scripts.join(' '), [view('profile', 'Profile', [])]) } });
    p.you.go('profile');
    await p.settle();
    return { preloads: p.preloads, assets: p.assets, loaded: p.loaded, shown: p.you.shown('profile') };
  },

  // A file of Settings, or its fragment, that does not come once, opened by its address.
  async comesAtTheSecondAsking() {
    const at = '/?you=settings/connections';
    const run = async (opts) => {
      const p = open(at, opts);
      await p.settle();
      return { at: p.at(), shown: p.you.shown('connections'), lost: p.lost(), toasts: p.toasts };
    };
    let asked = 0;
    return {
      script: await run({ fails: { '/static/js/panel/connections.js?v=1': 1 } }),
      fragment: await run({ server: (page) => (page === '/pane/connections' && !asked++ ? { status: 500 } : null) }),
    };
  },

  // One that does not come twice: the pane stays where it was opened, and Try again brings it.
  async neverCameUntilTriedAgain() {
    const scripts = ['/static/js/a.js', '/static/js/b.js', '/static/js/c.js'];
    const p = open('/?you=settings/connections', { fails: { [scripts[1]]: 2 },
      fragments: { '/pane/connections': pane('connections', scripts.join(' '), [view('settings/connections', 'Connections', [])]) } });
    await p.settle();
    const failed = { at: p.at(), lost: p.lost(), loaded: p.loaded.slice(), shown: p.you.shown('connections'), toasts: p.toasts.slice() };
    await p.retry();
    return { failed, at: p.at(), lost: p.lost(), loaded: p.loaded, shown: p.you.shown('connections'), copies: p.doc.querySelectorAll('[data-you-group]').length };
  },

  // A fragment that names styles or scripts from anywhere but the app's own /static/ loads none of them.
  async foreignAssets() {
    const bad = ['//evil.test/x', 'https://evil.test/x', '/static//evil.test/x', '/staticky/x', 'javascript:x', '/static/\\evil.test'];
    const p = open('/', { fragments: { '/pane/profile': pane('profile', '/static/js/ok.js ' + bad.map((u) => u + '.js').join(' '), [view('profile', 'Profile', [])],
      bad.map((u) => u + '.css').join(' ') + ' /static/css/ok.css') } });
    p.you.go('profile');
    await p.settle();
    return { assets: p.assets, lost: p.lost() };
  },

  // History is asked for with only its own keys from h.
  async historyKeys() {
    const p = open('/?you=history&h=action%3Dplays%26pane%3D0%26evil%3D1');
    await p.settle();
    return p.fetched;
  },

  // Profile is fetched once the page is idle, and History and Settings once the hub is on show; each
  // fetched ahead is used, not fetched again, unless History's filters changed meanwhile.
  async prefetch() {
    const run = async (viewer) => {
      const p = open('/', { viewer });
      await p.settle();
      const before = p.fetched.slice();
      await p.idle();
      const idle = p.fetched.slice();
      p.you.go('profile');
      await p.settle();
      const opened = [p.title(), p.fetched.length];
      await p.idle();
      const hub = p.fetched.slice();
      await p.click('to-history');
      return { before, idle, opened, hub, filtered: p.fetched.slice(hub.length), title: p.title(), toasts: p.toasts };
    };
    return { admin: await run(false), viewer: await run(true) };
  },

  // What was fetched ahead, as the pointer came to the profile button, and did not come says nothing, and is asked for again when it is opened.
  async prefetchFails() {
    let down = true;
    const p = open('/', { server: (page) => (down && page === '/pane/profile' ? { status: 500 } : null) });
    p.event('pointerenter', p.$('btn'));
    await p.settle();
    const quiet = [p.toasts.slice(), p.you.shown('profile'), p.at()];
    down = false;
    p.you.go('profile');
    await p.settle();
    return { quiet, opened: [p.title(), p.fetched, p.toasts] };
  },

  // The pointer on the profile button, or a press on it, fetches Profile ahead.
  async prefetchOnButton() {
    const p = open('/');
    p.event('pointerenter', p.$('btn'));
    await p.settle();
    const hovered = p.fetched.slice();
    p.event('pointerdown', p.$('btn'));
    await p.settle();
    return { hovered, pressed: p.fetched };
  },

  // A step to a group still on its way slides the view on show out at once, so the wait shows in its place.
  async stepWhileLoading() {
    const p = open('/', { hold: true });
    p.you.go('profile');
    await p.settle();
    p.release();
    await p.settle();
    p.$('to-email').focus();
    p.you.go('history');
    await p.settle();
    const on = p.doc.querySelectorAll('.you-view.is-on').map((v) => v.getAttribute('data-view'));
    const hub = p.doc.querySelector('.you-view[data-view="profile"]');
    const waiting = { on, loading: p.$('you').classList.contains('is-loading'), focus: p.focused(), hubInert: hub.inert };
    p.release();
    await p.settle();
    const came = p.doc.querySelectorAll('.you-view.is-on').map((v) => v.getAttribute('data-view'));
    return { waiting, came, title: p.title() };
  },

  // Stepped to a group on its way, then back to a view that is in: the skeleton goes.
  async steppedAway() {
    const p = open('/', { hold: true });
    p.you.go('profile');
    await p.settle();
    p.release();
    await p.settle();
    p.you.go('history');
    await p.settle();
    const root = p.$('you');
    const waiting = [root.classList.contains('is-loading'), root.getAttribute('data-wait')];
    p.you.go('profile');
    await p.settle();
    return { waiting, after: [root.classList.contains('is-loading'), root.getAttribute('data-wait')], on: p.doc.querySelectorAll('.you-view.is-on').map((v) => v.getAttribute('data-view')) };
  },

  // The first open: the view fades in over the skeleton, which goes when the fade is done.
  async firstOpenFades() {
    const out = {};
    for (const calm of [false, true]) {
      const p = open('/', { hold: true, calm });
      p.you.go('profile');
      await p.settle();
      const root = p.$('you');
      const loading = () => root.classList.contains('is-loading');
      const before = loading();
      p.animations.length = 0;
      p.release();
      await p.settle();
      const view = p.doc.querySelector('.you-view[data-view="profile"]');
      const fades = p.animations.filter((a) => a.el === view && a.frames[0].opacity !== undefined);
      const during = [loading(), root.getAttribute('data-wait'), view.classList.contains('is-on')];
      const gone = p.animations.filter((a) => a.el === p.$('wait') && a.frames[0].opacity !== undefined);
      const goes = gone.map((a) => [a.frames.map((f) => f.opacity), a.opts.duration]);
      fades.forEach((a) => a.finish());
      out[calm ? 'calm' : 'full'] = { before, fade: fades.map((a) => [a.frames.map((f) => f.opacity), a.opts.duration]), goes, during, after: [loading(), root.getAttribute('data-wait')] };
    }
    return out;
  },

  // On a phone a pull down on the content, scrolled to its top, takes the sheet with it and closes it.
  async pullFromContent() {
    const touch = (p, type, target, y, x = 50) => p.event(type, target, { touches: type === 'touchend' ? [] : [{ clientX: x, clientY: y }], timeStamp: y });
    // *inner*: the finger on what scrolls inside the view, scrolled down from its top before the
    // touch or, with *later*, once the finger is down.
    const run = async (scrolled, way, inner, later) => {
      const p = open('/', { phone: true });
      p.you.go('profile');
      await p.settle();
      const view = p.doc.querySelector('.you-view[data-view="profile"]');
      view.scrollTop = scrolled;
      const at = p.$(inner || 'last');
      if (inner && !later) p.$('inner').scrollTop = 120;
      touch(p, 'touchstart', at, 100);
      if (inner && later) p.$('inner').scrollTop = 30;
      const moves = way === 'up' ? [80, 60] : way === 'side' ? [[110, 200], [120, 300]] : [140, 260, 400];
      const kept = moves.map((m) => (Array.isArray(m) ? touch(p, 'touchmove', at, m[0], m[1]) : touch(p, 'touchmove', at, m)).defaultPrevented);
      const moved = p.$('panel').style.transform || '';
      touch(p, 'touchend', at, 400);
      await p.settle();
      return { kept, moved, at: p.at() };
    };
    return { top: await run(0, 'down'), scrolled: await run(40, 'down'), up: await run(0, 'up'), side: await run(0, 'side'),
      inner: await run(0, 'down', 'deep'), innerStart: await run(0, 'down', 'deep', true) };
  },

  // Pulled up by its handle, the sheet gives a little and comes back.
  async rubberBand() {
    const p = open('/', { phone: true });
    p.you.go('profile');
    await p.settle();
    const send = (type, y) => (p.$('grab').listeners[type] || []).forEach((fn) => fn({ type, pointerId: 1, button: 0, clientY: y, timeStamp: 0, target: p.$('grab'), currentTarget: p.$('grab') }));
    send('pointerdown', 300);
    const up = [10, 100, 300, 3000].map((by) => { send('pointermove', 300 - by); return p.$('panel').style.transform; });
    send('pointerup', 200);
    await p.settle();
    return { up, after: [p.$('panel').style.transform, p.at()] };
  },

  // A disk's list opened by its address, then back three times: the disk, the tiles, the home. The
  // tiles have no Back button, so the third is Escape.
  async backFromAnAddress() {
    const p = open('/storage/evicted');
    await p.settle();
    const bar = () => [p.at(), p.title(), p.upHidden() ? null : p.label()];
    const steps = [bar()];
    for (let n = 0; n < 2; n++) {
      await p.click('up');
      steps.push(bar());
    }
    await p.key('Escape');
    return { steps, home: [p.at(), p.you.shown('settings')], entries: p.tab.entries.map((e) => e.url), index: p.tab.index };
  },

  // Back goes to the page come from, and said so; the browser's own does the same.
  async backToWhereFrom() {
    const out = {};
    for (const way of ['button', 'escape', 'browser']) {
      const p = open('/');
      p.you.go('downloads');
      await p.settle();
      p.you.go('storage');
      await p.settle();
      const said = p.label();
      if (way === 'button') await p.click('up');
      else if (way === 'escape') await p.key('Escape');
      else await p.step(-1);
      out[way] = [said, p.at(), p.label()];
    }
    return out;
  },

  // Loaded again two pages deep, Back keeps its name and where it goes; Close from three deep is home.
  async reloadedDeep() {
    const p = open('/');
    for (const to of ['downloads', 'storage', 'storage/evicted']) {
      p.you.go(to);
      await p.settle();
    }
    const q = open(null, { tab: p.tab });
    await q.settle();
    const loaded = [q.at(), q.title(), q.label()];
    await q.click('up');
    const back = [q.at(), q.title(), q.label()];
    q.you.go('storage/evicted');
    await q.settle();
    await q.click('x');
    return { loaded, back, closed: [q.at(), q.tab.index, q.you.shown('storage')] };
  },

  // A step past what is done with, after a reload three deep, and on a page reached by its address.
  async pastWhatIsDone() {
    const p = open('/');
    for (const to of ['settings', 'storage', 'storage/add', 'storage/disk/1']) {
      p.you.go(to);
      await p.settle();
    }
    const past = async (url, tab, then = []) => {
      const q = open(url, { tab });
      await q.settle();
      for (const to of then) {
        q.you.go(to);
        await q.settle();
      }
      q.you.go('storage', { replace: true, past: true });
      await q.settle();
      return [q.at(), q.label(), q.tab.index];
    };
    return {
      reloaded: await past(null, p.tab),
      byAddress: await past('/?you=storage/disk/1'),
      // Opened by its address at a page above, which the step is past as well.
      fromAbove: await past('/?you=storage/add', undefined, ['storage/disk/1']),
    };
  },

  async framesAndViews() {
    const p = open('/');
    p.you.frame('settings/users', { title: (at) => (at === 'settings/users/3' ? 'amy' : '') });
    const seen = [];
    const on = () => p.doc.querySelector('.you-view.is-on').getAttribute('data-view');
    for (const to of ['settings/users', 'settings/users/3', 'downloads/indexer-7', 'downloads/indexer-new', 'downloads/copies/movie-12:better', 'settings/libraries/library-2']) {
      p.you.go(to);
      await p.settle();
      seen.push([on(), p.title(), p.label()]);
    }
    return seen;
  },

  // Going where one is scrolls to the top and adds nothing.
  async samePlace() {
    const p = open('/');
    p.you.go('settings/ai');
    await p.settle();
    const scrolled = [];
    p.$('ai-body').scrollTo = (o) => scrolled.push(o.top);
    p.you.go('settings/ai');
    await p.settle();
    return { scrolled, entries: p.tab.entries.length };
  },

  // What a view asked to have kept is given back on coming back to it, also after a reload.
  async remembered() {
    let open_ = 'none';
    const got = [];
    const def = { read: () => open_, put: (v) => got.push(v) };
    const p = open('/');
    p.you.remember('downloads', def);
    p.you.go('downloads');
    await p.settle();
    open_ = 'archivist';
    p.you.go('storage');
    await p.settle();
    await p.click('up');
    const byBack = got.splice(0);
    open_ = 'later';
    p.you.go('storage');
    await p.settle();
    const q = open(null, { tab: p.tab });
    await q.settle();
    q.you.remember('downloads', def);
    await q.step(-1);
    return { byBack, afterReload: got };
  },

  // Each event says the pane, the whole place and whether it was reached by going back.
  async backFlag() {
    const p = open('/');
    const said = [];
    ['mm:you-shown', 'mm:you-hidden'].forEach((t) => p.doc.addEventListener(t, (e) => said.push([t.slice(7), e.detail.group, e.detail.path, e.detail.back])));
    p.you.go('downloads');
    await p.settle();
    p.you.go('storage');
    await p.settle();
    await p.click('up');
    await p.step(1);
    return said;
  },

  // A filtering of Activity is an entry, and Back still leads to where Activity came from.
  async filtered() {
    const p = open('/');
    p.you.go('downloads');
    await p.settle();
    p.you.go('history');
    await p.settle();
    p.ctx.MM.history.address.write({ action: 'plays' }, 'push');
    p.you.retitle();
    const said = p.label();
    await p.click('up');
    return { said, at: p.at() };
  },

  // A step that takes this entry's place with the page before it goes back to that one instead.
  async replacedByThePageBefore() {
    const p = open('/');
    p.you.go('downloads');
    await p.settle();
    p.you.go('downloads/order');
    await p.settle();
    p.you.go('downloads', { replace: true });
    await p.settle();
    return { at: p.at(), index: p.tab.index, back: p.label() };
  },

  // A tile grows into its page and shrinks back; reduced motion and a browser without them move nothing.
  async transitions() {
    const run = async (opts) => {
      const p = open('/', { transitions: true, ...opts });
      p.you.go('settings');
      await p.settle();
      p.$('tile-connections').getClientRects = () => [1];
      await p.click('tile-connections');
      await p.click('up');
      return p.moves;
    };
    const without = open('/');
    without.you.go('settings');
    await without.settle();
    without.animations.length = 0;
    await without.click('tile-connections');
    const fade = without.animations.filter((a) => a.el.getAttribute('data-view') === 'settings/connections').map((a) => a.opts.duration);
    return { full: await run({}), calm: await run({ calm: true }), fade };
  },

  // A page opened for the first time is pictured once it has drawn what travels to it, or in time.
  async firstDrawing() {
    const run = async (draws) => {
      const fragments = {
        '/pane/tiles': pane('tiles', '', [view('settings', 'Settings', [['a', { id: 'tile-disk', 'data-tile': 'disk', href: '/?you=storage' }, ['div', { id: 'from', 'data-v': 'disk-fig' }, '1 TB']]])]),
        '/pane/disk': pane('disk', '', [view('storage', 'Disk space', [['div', { id: 'to', 'data-v': 'disk-fig' }]])]),
      };
      const p = open('/', { transitions: true, fragments });
      p.you.go('settings');
      await p.settle();
      p.$('from').getClientRects = () => [1];
      await p.click('tile-disk');
      const early = !!p.moves[0].after;
      const fig = p.$('to');
      fig.getClientRects = () => [1];
      if (draws) fig.textContent = '1 TB'; else p.clock.now += 1000;
      await p.settle();
      return { early, pictured: (p.moves[0].after || []).map((named) => named[0]) };
    };
    return { drawn: await run(true), late: await run(false) };
  },

  // An open menu takes Escape first.
  async escapeTaken() {
    const p = open('/');
    p.you.go('downloads');
    await p.settle();
    p.$('to-order').addEventListener('keydown', (e) => e.preventDefault());
    p.$('to-order').focus();
    await p.key('Escape');
    const kept = [p.at(), p.you.shown('downloads')];
    p.$('title').focus();
    await p.key('Escape');
    await p.key('Escape');
    return { kept, gone: [p.at(), p.you.shown('downloads')] };
  },
};

// A view whose foot saves marks the page while it shows, so the toasts stand clear of the foot.
scenarios.formFoot = async () => {
  const p = open('/');
  const marked = () => p.doc.documentElement.classList.contains('has-you-form');
  p.you.go('profile');
  await p.settle();
  const hub = marked();
  await p.click('to-email');
  const form = marked();
  p.you.go('profile');
  await p.settle();
  const back = marked();
  await p.click('to-email');
  p.you.close();
  await p.settle();
  return { hub, form, back, closed: marked() };
};

// The page is marked while the pane is open, so what opens over it can stand over it.
scenarios.openMark = async () => {
  const p = open('/');
  const marked = () => p.doc.documentElement.classList.contains('has-you');
  const before = marked();
  p.you.go('profile');
  await p.settle();
  const shown = marked();
  p.you.close();
  await p.settle();
  return { before, shown, closed: marked() };
};

// A group on its way leaves no form on show, nor does one that fails to come.
scenarios.formFootWait = async () => {
  const p = open('/', { hold: true, server: (page) => (page === '/pane/activity' ? { status: 500 } : null) });
  const marked = () => p.doc.documentElement.classList.contains('has-you-form');
  p.you.go('profile/password');
  await p.settle();
  p.release();
  await p.settle();
  const form = marked();
  p.you.go('history');
  await p.settle();
  const waiting = marked();
  p.release();
  await p.settle();
  return { form, waiting, failed: marked(), title: p.title() };
};

// Open on a phone, the pane is a sheet over the whole screen and the page is marked for the bar
// under it; on a wider screen, or once it closes any way, it is not.
scenarios.navSheet = async () => {
  const marked = (p) => p.doc.documentElement.classList.contains('has-nav-sheet');
  const p = open('/', { phone: true });
  const out = { before: marked(p) };
  p.you.go('profile');
  await p.settle();
  out.open = marked(p);
  p.toPhone(false);
  out.widened = marked(p);
  p.toPhone(true);
  out.narrowed = marked(p);
  p.you.close();
  await p.settle();
  out.closed = marked(p);
  p.you.go('history');
  await p.settle();
  await p.step(-1);
  out.back = marked(p);
  const q = open('/', {});
  q.you.go('profile');
  await q.settle();
  out.wide = marked(q);
  return out;
};

// Stepped into a view by its row and back out by Back or by the browser's Back: the focus goes to the
// title, then back to the row, whatever was left focused by the step.
scenarios.backToRow = async () => {
  const into = async (p) => {
    p.you.go('profile');
    await p.settle();
    p.$('to-email').focus();
    await p.click('to-email');
    return p.focused();
  };
  const p = open('/');
  const stepped = await into(p);
  p.$('up').focus();
  await p.click('up');
  const byButton = [p.at(), p.focused()];
  const q = open('/');
  await into(q);
  await q.step(-1);
  return { stepped, byButton, byBrowser: [q.at(), q.focused()] };
};

// A tile covers the tiles on the step: the focus goes to the title, and back to the tile on the way back.
scenarios.fromATile = async () => {
  const p = open('/');
  p.you.go('settings');
  await p.settle();
  p.$('tile-connections').focus();
  await p.click('tile-connections');
  const there = [p.at(), p.focused()];
  await p.click('up');
  return { there, back: [p.at(), p.focused()] };
};

/* What a page shows of the pane: where the tab is, what was asked for, whether it is open. */
const seenAs = (p) => ({ at: p.at(), entries: p.tab.entries.length, open: p.$('you').classList.contains('is-open'), fetched: p.fetched.slice(), reloads: p.reloads.slice() });
/* The page loaded again, as a reload does: the same history, everything else new. */
async function again(p) {
  const q = open('/', { tab: p.tab, cast: { touched: false } });
  await q.settle();
  return q;
}

// The pane opened on a page Google's script has been on: by a press and by a link with filters.
scenarios.castPress = async () => {
  const out = {};
  for (const [way, run] of [['press', (p) => p.you.go('profile')], ['link', (p) => p.event('click', build(p.doc, ['a', { href: '/history?action=plays' }]), {})]]) {
    const p = open('/', { cast: { touched: true } });
    run(p);
    await p.settle();
    const left = seenAs(p);
    const q = await again(p);
    const there = Object.assign(seenAs(q), { title: q.title() });
    await q.step(-1);
    out[way] = { left, there, back: seenAs(q) };
  }
  return out;
};

// Opened from a title's page: its name and the way back to it.
scenarios.castFromATitle = async () => {
  const p = open('/#title=movie-1', { cast: { touched: true } });
  p.you.go('profile', { from: 'Quarry' });
  await p.settle();
  const q = await again(p);
  const label = q.label();
  await q.click('up');
  return { label, at: q.at(), open: q.$('you').classList.contains('is-open') };
};

// Forward onto the pane's entry, the script added since the pane was shut.
scenarios.castForward = async () => {
  const cast = { touched: false };
  const p = open('/', { cast });
  p.you.go('profile');
  await p.settle();
  await p.step(-1);
  cast.touched = true;
  p.fetched.splice(0);
  await p.step(1);
  const left = seenAs(p);
  const q = await again(p);
  return { left, there: seenAs(q) };
};

// Chromecast on, the script not on the page yet.
scenarios.castNotAdded = async () => {
  const p = open('/', { cast: { touched: false } });
  p.you.go('profile');
  await p.settle();
  return seenAs(p);
};

const name = process.argv[2];
if (!scenarios[name]) { console.error('unknown scenario ' + name); process.exit(2); }
Promise.resolve(scenarios[name](process.argv[3] && JSON.parse(process.argv[3]))).then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
