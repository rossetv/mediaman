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

// The motion tokens as the stylesheet declares them, read by the pane from the computed style.
const TOKENS = {};
fs.readFileSync(path.resolve(JS, '../css/_tokens.css'), 'utf8').replace(/(--ease-[\w-]+)\s*:\s*([^;]+);/g, (_m, k, v) => { TOKENS[k] = v.trim(); });

// The panel's width as the stylesheet sets it: the screen's on a phone, else 1100 px held or wider (Settings),
// 880 px wide (History), 440 px narrow; a view as wide as the panel it ends in, pinned to its right.
function layout(doc, opts) {
  const root = doc.getElementById('you');
  const has = (c) => root.classList.contains(c);
  const panelW = () => (opts.phone ? 402 : has('is-sizing') || has('is-wider') ? 1100 : has('is-wide') ? 880 : 440);
  Object.defineProperty(doc.getElementById('panel'), 'offsetWidth', { get: panelW });
  doc.getElementById('panel').getBoundingClientRect = () => ({ top: 12, left: 1428 - panelW(), width: panelW(), height: 876 });
  Object.defineProperty(Node.prototype, 'offsetLeft', {
    configurable: true,
    get() {
      if (!this.classList.contains('you-view')) return 0;
      const inner = panelW() - 2;
      return inner - (opts.phone ? inner : this.hasAttribute('data-wider') ? 1098 : this.hasAttribute('data-wide') ? 878 : 438);
    },
  });
}

const view = (name, title, kids, wide) => ['div', Object.assign({ class: 'you-view', 'data-view': name, 'data-title': title }, wide ? { ['data-' + wide]: '' } : {}), ...kids];
const FRAGMENTS = {
  '/account': ['div', { 'data-you-group': 'profile', 'data-styles': '/static/css/password.css?v=1', 'data-scripts': '/static/js/reauth.js?v=1 /static/js/account.js?v=1' },
    view('profile', 'Profile', [['button', { id: 'to-email', 'data-you-go': 'profile/password' }], ['a', { id: 'to-history', href: '/history?action=plays&bogus=1' }], ['button', { id: 'last' }],
      ['div', { id: 'inner', class: 'scroller' }, ['p', { id: 'deep' }]]]),
    view('profile/password', 'Password', [['input', { id: 'email' }], ['a', { id: 'out', href: '/downloads' }],
      ['form', { id: 'loose', method: 'post' }], ['form', { id: 'logout', method: 'post', action: '/api/auth/logout' }], ['div', { class: 'yo-foot' }]]),
    view('profile/notifications', 'Notification settings', [['input', { id: 'weekly' }]]),
    view('profile/subtitles', 'Subtitles', [['button', { id: 'to-sublang', 'data-you-go': 'profile/subtitles/language' }]]),
    view('profile/subtitles/language', 'Subtitle language', [['button', { id: 'lang' }]])],
  '/history': ['div', { 'data-you-group': 'history', 'data-styles': '', 'data-scripts': '/static/js/reauth.js?v=1 /static/js/history.js?v=1' }, view('history', 'Activity', [], 'wide')],
  '/settings': ['div', { 'data-you-group': 'settings', 'data-styles': '/static/css/password.css?v=1', 'data-scripts': '/static/js/settings.js?v=1' }, view('settings', 'Settings', [['button', { id: 'field' }],
    ['section', { class: 'stx-sec', 'data-sec': 'ai', 'data-title': 'AI' }],
    ['section', { class: 'stx-sec', 'data-sec': 'libraries', 'data-title': 'Libraries' }]], 'wider')],
};

function open(url, opts = {}) {
  const tab = { entries: [{ url, state: null }], index: 0, calls: [] };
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
  layout(doc, opts);

  const widths = [];
  const media = (q) => ({
    get matches() { return /reduce/.test(q) ? !!opts.calm : /min-width/.test(q) ? !!opts.wide : !!opts.phone; },
    addEventListener: (t, fn) => { if (/min-width/.test(q)) widths.push(fn); else if (/max-width/.test(q)) phones.push(fn); },
  });
  const phones = [];
  // The window made wide or narrow, and what listens to its width told.
  const resize = (wide) => { opts.wide = wide; widths.forEach((fn) => fn({ matches: wide })); };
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
    getComputedStyle: (el) => ({ visibility: el.closest('[hidden]') ? 'hidden' : 'visible', transitionDuration: '0s', transitionDelay: '0s', getPropertyValue: (k) => TOKENS[k] || '' }),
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
      replaceState(state, _t, u) { tab.entries[tab.index] = { url: u, state: JSON.parse(JSON.stringify(state)) }; },
      go(by) { tab.calls.push('go ' + by); setImmediate(() => go(by)); },
      back() { this.go(-1); },
    },
    location: {
      get pathname() { return here().pathname; },
      get search() { return here().search; },
      get hash() { return here().hash; },
      get href() { return here().href; },
      assign: (u) => assigned.push(u),
    },
  };
  ctx.window = ctx;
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
    doc, tab, $, ctx, fetched, assets, loaded, preloads, toasts, told, assigned, timers, clock, winListeners, resize, toPhone, release, animations,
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

  // Libraries: the pages it replaced, and the views below it.
  async filesPlaces() {
    const at = (u) => open(u).at();
    const out = {
      old: ['/settings/profiles', '/?you=settings/media', '/?you=settings#setg-profiles', '/settings#setg-media',
        '/settings/files/doubts', '/settings/files/turned', '/?you=settings/files/turned/library-2',
        '/?you=settings/files/new', '/?you=settings/files/rules-3'].map(at),
      kept: ['/?you=settings/files/library-2', '/?you=settings/files/paths',
        '/?you=settings/files/not-taken/library-2'].map(at),
      unknown: at('/?you=settings/files/nothing'),
    };
    for (const wide of [false, true]) {
      const p = open('/?you=settings', { wide });
      await p.settle();
      // The views name themselves (settings/views.js).
      p.ctx.MM.settings = { libraries: { title: (path) => 'View ' + path.split('/').pop() } };
      const bar = () => [p.at(), p.title(), p.$('up-label').textContent];
      const steps = [];
      for (const to of ['settings/libraries', 'settings/libraries/library-2']) {
        p.you.go(to);
        await p.settle();
        steps.push(bar());
      }
      await p.key('Escape');
      steps.push(bar());
      out[wide ? 'wide' : 'narrow'] = steps;
    }
    return out;
  },

  // Where each old address of Settings leads: as a page, as the pane's own address and as a hash.
  async movedAddresses() {
    const paths = ['general', 'integrations', 'integrations/docker', 'integrations/plex', 'integrations/tmdb',
      'integrations/omdb', 'integrations/email', 'newsletter', 'integrations/ai', 'integrations/openai',
      'integrations/anthropic', 'files', 'profiles', 'media', 'files/paths', 'files/choose', 'files/not-taken',
      'files/library-2', 'files/doubts', 'files/turned', 'files/new', 'files/rules-3'];
    const hashes = ['setg-general', 'setg-integrations', 'setg-files', 'setg-newsletter', 'intg-plex',
      'intg-email', 'intg-ai', 'intg-openai', 'intg-docker'];
    // A path with a number in it has no address of its own, only the query.
    const urls = [].concat(...paths.map((x) => (/[0-9]/.test(x) ? [] : ['/settings/' + x]).concat('/?you=settings/' + x)),
      hashes.map((h) => '/settings#' + h));
    const out = {};
    for (const u of urls) {
      const p = open(u);
      await p.settle();
      out[u] = decodeURIComponent(p.at()).replace('/?you=', '/');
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

  // Where the addresses of the sections Downloading replaced, and of its own views, lead.
  async downloadingAddresses() {
    const out = {};
    for (const u of ['/settings/indexers', '/settings/clients', '/?you=settings/engine', '/settings#setg-clients',
      '/settings/downloading/indexer-new', '/?you=settings/downloading/indexer-3', '/?you=settings/downloading/nothing',
      '/settings/overview/plex', '/?you=settings/overview/email']) {
      const p = open(u);
      await p.settle();
      out[u] = decodeURIComponent(p.at());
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
    const p = open('/', { server: (page) => (page === '/history' ? { status: 500 } : null) });
    p.you.go('history');
    await p.settle();
    const first = [p.at(), p.title(), p.lost()];
    const tries = () => p.fetched.filter((u) => u.startsWith('/history')).length;
    const asked = tries();
    await p.retry();
    return { first, asked, again: tries(), lost: p.lost() };
  },

  async viewerSettings() {
    const p = open('/?you=settings', { viewer: true });
    await p.settle();
    p.you.go('settings');
    await p.settle();
    await p.click('open-settings');
    return { at: p.at(), fetched: p.fetched, shown: p.you.shown('settings'), entries: p.tab.entries.length };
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
      return p.timers.filter((t) => t.on && t.ms > 0).map((t) => t.ms);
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
      shown: [p.you.shown('settings'), p.you.shown('profile')],
      scroller: p.you.scroller('settings/ai').getAttribute('data-view'),
      told: p.told,
      wide: p.$('you').classList.contains('is-wider'),
      up: [p.upHidden(), p.$('up-label').textContent],
    };
  },

  // A Settings section on a narrow pane, then on a wide one, and a section not in the fragment.
  async sectionTitle() {
    const bar = (p) => [p.title(), p.upHidden(), p.$('up-label').textContent];
    const p = open('/');
    p.you.go('settings/ai');
    await p.settle();
    const narrow = bar(p);
    p.resize(true);
    const widened = bar(p);
    p.resize(false);
    const narrowed = bar(p);
    p.you.go('settings/tvs');
    await p.settle();
    return { narrow, widened, narrowed, missing: bar(p) };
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
    for (const wide of [false, true]) {
      const p = open('/', { wide });
      p.ctx.MM.settings = { libraries: { title: (path) => 'View ' + path.split('/').pop() } };
      p.ctx.MMWatch.address.push(null, '/#title=movie-1');
      const at = p.at();
      const ways = { up: () => p.click('up'), escape: () => p.key('Escape'), view: () => p.you.up(), x: () => p.click('x') };
      for (const name of Object.keys(ways)) {
        p.you.go(view, { from: 'Quarry' });
        await p.settle();
        const label = p.$('up-label').textContent;
        await ways[name]();
        await p.settle();
        out[name + (wide ? ' wide' : '')] = [label, p.at() === at, p.you.shown('settings'), p.tab.entries.length];
      }
      // Within the section it goes one view up, and Back still leads to the title.
      p.you.go(view, { from: 'Quarry' });
      await p.settle();
      p.you.up(true);
      await p.settle();
      const above = [p.at(), p.$('up-label').textContent];
      await p.click('up');
      out['within' + (wide ? ' wide' : '')] = above.concat(p.at() === at);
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
      const p = open(url, { fragments: { '/account': account } });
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

  // The notification settings link opens its own view, one step below Profile.
  async notificationsLink() {
    const p = open('/?you=profile/notifications');
    await p.settle();
    return { at: p.at(), title: p.title(), upHidden: p.upHidden() };
  },

  // The old Email address shows Notification settings, and the address says so.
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
    const p = open('/', { fragments: { '/account': ['div', { 'data-you-group': 'profile', 'data-styles': '', 'data-scripts': scripts.join(' ') }, view('profile', 'Profile', [])] } });
    p.you.go('profile');
    await p.settle();
    return { preloads: p.preloads, assets: p.assets, loaded: p.loaded, shown: p.you.shown('profile') };
  },

  // A file of Settings, or its fragment, that does not come once, opened by its address.
  async comesAtTheSecondAsking() {
    const at = '/?you=settings/connections';
    const run = async (opts) => {
      const p = open(at, { wide: true, ...opts });
      await p.settle();
      return { at: p.at(), shown: p.you.shown('settings'), lost: p.lost(), toasts: p.toasts };
    };
    let asked = 0;
    return {
      script: await run({ fails: { '/static/js/settings.js?v=1': 1 } }),
      fragment: await run({ server: (page) => (page === '/settings' && !asked++ ? { status: 500 } : null) }),
    };
  },

  // One that does not come twice: the pane stays where it was opened, and Try again brings it.
  async neverCameUntilTriedAgain() {
    const scripts = ['/static/js/a.js', '/static/js/b.js', '/static/js/c.js'];
    const p = open('/?you=settings/connections', { wide: true, fails: { [scripts[1]]: 2 },
      fragments: { '/settings': ['div', { 'data-you-group': 'settings', 'data-styles': '', 'data-scripts': scripts.join(' ') }, view('settings', 'Settings', [], 'wider')] } });
    await p.settle();
    const failed = { at: p.at(), lost: p.lost(), loaded: p.loaded.slice(), shown: p.you.shown('settings'), toasts: p.toasts.slice() };
    await p.retry();
    return { failed, at: p.at(), lost: p.lost(), loaded: p.loaded, shown: p.you.shown('settings'), copies: p.doc.querySelectorAll('[data-you-group]').length };
  },

  // A fragment that names styles or scripts from anywhere but the app's own /static/ loads none of them.
  async foreignAssets() {
    const bad = ['//evil.test/x', 'https://evil.test/x', '/static//evil.test/x', '/staticky/x', 'javascript:x', '/static/\\evil.test'];
    const p = open('/', { fragments: { '/account': ['div', { 'data-you-group': 'profile', 'data-styles': bad.map((u) => u + '.css').join(' ') + ' /static/css/ok.css',
      'data-scripts': '/static/js/ok.js ' + bad.map((u) => u + '.js').join(' ') }, view('profile', 'Profile', [])] } });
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
    const p = open('/', { server: (page) => (down && page === '/account' ? { status: 500 } : null) });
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
    const waiting = { on, loading: p.$('you').classList.contains('is-loading'), focus: p.focused(), hubDir: hub.style['--dir'], hubInert: hub.inert };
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

  // A step moves the bar's title with the view: the old one leaves as the new one comes, both ways.
  async titleMoves() {
    const run = async (calm) => {
      const p = open('/', { calm });
      p.you.go('profile');
      await p.settle();
      p.animations.length = 0;
      await p.click('to-email');
      const ghost = p.$('bar').querySelector('.you__title.is-old');
      const of = (el) => p.animations.filter((a) => a.el === el).map((a) => a.frames.map((f) => [f.opacity, f.transform || 'none']));
      const when = (el) => p.animations.filter((a) => a.el === el).map((a) => [a.opts.delay || 0, a.opts.duration, a.opts.easing]);
      const step = { title: p.title(), ghost: ghost && [ghost.textContent, ghost.getAttribute('aria-hidden')], out: ghost && of(ghost), in: of(p.$('title')), label: of(p.$('up-label')),
        timing: { out: ghost && when(ghost), in: when(p.$('title')) } };
      p.animations.forEach((a) => a.finish());
      const left = p.$('bar').querySelectorAll('.is-old').length;
      p.animations.length = 0;
      await p.click('up');
      const back = p.$('bar').querySelector('.you__title.is-old');
      return { step, left, back: [p.title(), back && of(back), of(p.$('title'))] };
    };
    return { full: await run(false), calm: await run(true) };
  },
};

// A step between a narrow view and a wide one, out and back, and what moves while the panel changes width.
async function widthSteps(opts, to = 'history') {
  const p = open('/', opts);
  p.you.go('profile');
  await p.settle();
  p.animations.length = 0;
  if (to === 'history') await p.click('to-history');
  else p.you.go(to);
  await p.idle();
  const grab = (dir) => {
    const root = p.$('you');
    const frames = p.doc.querySelectorAll('.you__frame.is-on');
    const hub = p.doc.querySelector('.you-view[data-view="profile"]');
    const of = (el, prop) => p.animations.filter((a) => a.el === el && !a.cancelled && a.frames[0][prop] !== undefined).map((a) => a.frames.map((f) => f[prop]));
    const ease = p.animations.filter((a) => a.el === hub && a.frames[0].transform).map((a) => a.opts.easing);
    const out = {
      held: root.classList.contains('is-sizing'),
      frames: frames.length,
      edge: frames[0] ? of(frames[0].querySelector('.you__frame-edge'), 'transform') : [],
      fill: frames[0] ? of(frames[0].querySelector('.you__frame-fill'), 'transform') : [],
      shade: frames[0] ? of(frames[0].querySelector('.you__frame-shade'), 'transform') : [],
      fade: frames.map((f) => of(f, 'opacity')),
      hub: of(hub, 'transform'),
      hubShown: of(hub, 'opacity'),
      ease,
      up: of(p.$('up'), 'translate'),
      title: of(p.$('title'), 'translate'),
      old: of(p.$('bar').querySelector('.you__title.is-old'), 'translate'),
    };
    p.animations.forEach((a) => a.finish());
    out.after = [root.classList.contains('is-sizing'), p.animations.filter((a) => a.opts && a.opts.fill === 'forwards' && !a.cancelled && a.el.closest('.you__panel, .you__frame') && !a.el.classList.contains('is-old')).length];
    p.animations.length = 0;
    return out;
  };
  const first = grab();
  await p.step(-1);
  const back = grab();
  await p.step(1);
  const into = grab();
  return { first, back, into, at: p.at(), tokens: TOKENS };
}
scenarios.widthSteps = async () => ({ full: await widthSteps({}), calm: await widthSteps({ calm: true }), phone: await widthSteps({ phone: true }) });
scenarios.settingsSteps = async () => ({ full: await widthSteps({}, 'settings'), calm: await widthSteps({ calm: true }, 'settings') });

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
  const p = open('/', { hold: true, server: (page) => (page === '/history' ? { status: 500 } : null) });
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

// On a phone, a section of Settings covers the list whose link led to it, as the view's own script makes
// the list inert on the step: the focus goes to the title, not to the link it hid.
scenarios.sectionOnPhone = async () => {
  const p = open('/', { phone: true });
  p.doc.addEventListener('mm:you-shown', (e) => {
    const nav = p.$('stx-nav');
    if (nav) nav.inert = e.detail.view !== 'settings';
  });
  p.you.go('settings');
  await p.settle();
  const settings = p.doc.querySelector('.you-view[data-view="settings"]');
  settings.appendChild(build(p.doc, ['div', { id: 'stx-nav' }, ['a', { id: 'to-sec', href: '/?you=settings/connections' }]]));
  p.$('to-sec').focus();
  await p.click('to-sec');
  return { at: p.at(), focus: p.focused() };
};

const name = process.argv[2];
if (!scenarios[name]) { console.error('unknown scenario ' + name); process.exit(2); }
Promise.resolve(scenarios[name]()).then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
