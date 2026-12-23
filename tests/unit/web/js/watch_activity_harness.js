// Runs the real watch/space.js and watch/activity.js against the fake DOM and a made-up server,
// and prints one scenario's outcome as JSON. Usage: node watch_activity_harness.js <scenario>
'use strict';
process.env.TZ = 'UTC';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const MB = 1024 * 1024;
const GB = 1024 * MB;
const NOW = 1795867200; // noon on a set day

Object.defineProperty(Node.prototype, 'inert', {
  get() { return this.hasAttribute('inert'); },
  set(on) { if (on) this.setAttribute('inert', ''); else this.removeAttribute('inert'); },
});
Object.defineProperty(Node.prototype, 'hidden', {
  get() { return this.hasAttribute('hidden'); },
  set(on) { if (on) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); },
});
// A graph is 300 by 116 pixels, from the left of the page: 100 of them for its lines.
Object.defineProperty(Node.prototype, 'clientWidth', { get() { return 300; } });
Object.defineProperty(Node.prototype, 'clientHeight', { get() { return 116; } });
Object.defineProperty(Node.prototype, 'offsetLeft', { get() { return 0; } });
Object.defineProperty(Node.prototype, 'lastChild', { get() { return this.childNodes[this.childNodes.length - 1] || null; } });
// Lines stand 60 pixels one under another; all else is at the top.
Node.prototype.getBoundingClientRect = function () {
  const li = this.closest('.act-row');
  const top = li && li.parentNode ? li.parentNode.children.indexOf(li) * 60 : 0;
  return { top, bottom: top + 116, left: 0, right: 300, width: 300, height: 116 };
};
Node.prototype.replaceChildren = function (...kids) { this.textContent = ''; this.append(...kids.filter((k) => k !== '')); };
Node.prototype.scrollIntoView = function () {};
Node.prototype.click = function () { click(this.ownerDocument, this); };
// A node taken out with the keyboard in it loses the keyboard, as a browser has it.
const { remove } = Node.prototype;
Node.prototype.remove = function () {
  const doc = this.ownerDocument;
  if (this.contains(doc.activeElement)) doc.activeElement = doc.body;
  remove.call(this);
};

function point(at, over) {
  return { at,
    net: { total: 50 * MB, dl: 47 * MB, plex: 2 * MB, mm: MB },
    cpu: { total: 41, dl: 13, plex: 22, mm: 1, other: 5 },
    mem: { total: 60, dl: 5, plex: 11, mm: 1, other: 43 },
    why: { net: 'Mostly downloads', cpu: 'Mostly Plex', mem: 'Plenty free' }, ...over };
}

function answer(over = {}) {
  const at = over.at || NOW;
  const live = [];
  for (let i = 0; i < 30; i++) live.push(point(at - 60 + i * 2));
  live.push(point(at, over.point));
  const needs = over.needs || [];
  const n = needs.length;
  const verdict = n ? { title: n === 1 ? 'One thing needs you' : n + ' things need you', line: '', ok: false } : { title: 'All is well', line: '', ok: true };
  return { at, every: 2, since: NOW - 40 * 86400, sources: { plex: 'ok', nzbget: 'ok', docker: 'ok' }, cores: 8, mem_total: 16 * GB,
    live, why: { net: 'Mostly downloads', cpu: 'Plex, converting a video', mem: 'Plenty free' }, sessions: [], needs, now: [], verdict,
    settings: { now: '2026-11-28T12:00:00+00:00', indexers: [{ id: 3, name: 'ExampleIndexer', base_url: 'https://indexer.example', api_path: '/api' }], nzbget: { url: 'http://nzbget.example', username: 'admin' } },
    ...over, point: live[30] };
}

function history(period, now = NOW) {
  const [span, step] = { '1h': [3600, 30], '24h': [86400, 360], '7d': [7 * 86400, 3600], '30d': [30 * 86400, 10800] }[period];
  const points = [];
  for (let at = now - span; at < now; at += step) {
    // Nothing was recorded for a tenth of it, a little before its middle.
    const f = (at - now + span) / span;
    if (f < 0.35 || f > 0.45) points.push(point(at, { why: { net: 'Mostly downloads', cpu: 'Not busy', mem: 'Plenty free' }, cpu: { total: 9, dl: 0, plex: 3, mm: 1, other: 5 } }));
  }
  return { period, now, since: now - 40 * 86400, step, points };
}

const entry = (id, kind, title, over) => ({ id, kind, title, why: '', count: 1, names: [], button: null, to: null, ...over });
const go = (label) => ({ label, act: 'go' });
const stuck = entry('stuck', 'stuck', 'Salt Road is stuck', { why: 'The copy is locked.', button: go('See it'), to: 'downloads' });
const room = entry('disk:Films is full', 'disk', 'Films is full', { why: 'A Winter Post waits for 24 GB', button: go('Make room'), to: '/storage' });
const problem = (code, about, button, over) => entry(code, 'problem', null, { button, problems: [{ code, about, level: 'stop', at: 'find', text: '', ...over }] });
const down = problem('nzbget_down', 'nzbget', { label: 'Try again', act: 'retry' }, { since: '2026-11-28T09:12:00+00:00' });
const down1 = { ...down, id: 'down1' };
const paused = problem('nzbget_paused', 'nzbget', { label: 'Resume', act: 'resume' });
const many = (n) => Array.from({ length: n }, (_, i) => entry('disk:' + i, 'disk', 'Disk ' + i, { button: go('Check it'), to: '/storage' }));

function markup() {
  const pane = (id, more) => ['div', { class: 'space-pane', id: 'space-' + id, role: 'tabpanel', ...more }];
  const tab = (id) => ['button', { class: 'space-tab', id: 'space-tab-' + id, 'data-space-tab': id }, id, ['span', { class: 'space-tab__count' }]];
  return [
    ['main', { id: 'main' }, ['button', { class: 'space-meter', 'data-space-open': 'storage', id: 'meter' }], ['button', { class: 'dl-chip' }]],
    ['div', { class: 'space', id: 'space', hidden: '' },
      ['section', { class: 'space__panel', role: 'dialog' },
        ['div', { class: 'space__grab' }],
        ['div', { class: 'space__head' },
          ['div', { class: 'space__tabs' }, ['span', { class: 'space__ink' }], tab('storage'), tab('reclaimable'), tab('evicted'), tab('activity')],
          ['button', { class: 'space__close', 'data-space-close': '' }]],
        ['div', { class: 'space__panes' }, pane('storage'), pane('reclaimable'), pane('evicted'), pane('activity', { 'data-words': 'words.js' })],
        ['footer', { class: 'space__foot' }, ['p', { id: 'space-rule', class: 'space__rule' }, ['span', { class: 'space__rule-say' }]]]],
      ['p', { id: 'space-live' }]],
  ];
}

async function page(opts = {}) {
  const doc = makeDocument();
  const create = doc.createElement;
  const patch = (n) => { n.animate = () => ({ cancel() {}, set onfinish(fn) { fn(); } }); return n; };
  doc.createElement = (t) => patch(create(t));
  doc.createElementNS = (_ns, t) => patch(create(t));
  markup().forEach((m) => doc.body.appendChild(build(doc, m)));
  doc.head = doc.documentElement.appendChild(create('head'));
  doc.hidden = false;
  doc.readyState = 'complete';
  const $ = (id) => doc.getElementById(id);
  const clock = { now: NOW * 1000 };
  const timers = [];
  const asked = [];
  const posted = [];
  const strip = [];
  const server = { answer: answer(opts), refuse: null, past: (p) => Promise.resolve(history(p, clock.now / 1000)), post: null };
  const went = [];
  class Clocked extends Date {
    constructor(...a) { super(...(a.length ? a : [clock.now])); }
    static now() { return clock.now; }
  }
  const copy = (x) => JSON.parse(JSON.stringify(x));
  const ctx = {
    performance: { now: () => clock.now },
    document: doc, console, Date: Clocked, URL, AbortController, encodeURIComponent,
    setTimeout: (fn, ms) => { timers.push({ fn, at: clock.now + (ms || 0) }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].fn = null; },
    CustomEvent: class { constructor(type, init) { Object.assign(this, { type, ...init }); } },
    getComputedStyle: () => ({ getPropertyValue: () => '', transform: 'none' }),
    matchMedia: (q) => ({ matches: /reduce/.test(q) ? !opts.motion : false }),
    innerHeight: 900, innerWidth: 1440,
    location: { pathname: '/', search: '', hash: '', get href() { return 'http://mediaman.test/'; }, set href(to) { went.push(to); }, assign: (to) => went.push(to) },
    addEventListener() {},
    removeEventListener() {},
    UIFeedback: { dismissConfirm() {} },
  };
  // The window hears what the page does.
  ctx.addEventListener = (type, fn) => { if (/^(pointer|touch|drag)/.test(type)) doc.addEventListener(type, fn); };
  ctx.window = ctx;
  const told = [];
  doc.dispatchEvent = (e) => { told.push(e.type); (doc.listeners[e.type] || []).forEach((fn) => fn(e)); };
  /* What the server sends back; *given*: an answer, or {status, message} it refuses with (0: out of reach). */
  const reply = (given) => {
    if (given && given.status === 0) return Promise.reject(new TypeError('Failed to fetch'));
    const status = (given && given.status) || 200;
    return Promise.resolve({ ok: status < 400, status, redirected: false, url: '', json: () => Promise.resolve(copy(status < 400 ? given : { message: given.message })) });
  };
  ctx.fetch = (url, how) => {
    // One never answered ends only as it is let go.
    if (server.hangs && server.hangs.test(url)) {
      return new Promise((resolve, reject) => how.signal && how.signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' }))));
    }
    if (how.method === 'POST') { posted.push(how.body ? [url, JSON.parse(how.body)] : [url]); return server.post ? server.post().then(reply) : reply({ failed: [] }); }
    asked.push(url);
    if (server.refuse) return reply(server.refuse);
    const m = /period=(\w+)/.exec(url);
    if (m) return server.past(m[1]).then(reply, () => reply({ status: 500 }));
    if (url !== '/api/activity') return reply({ status: 500 });
    if (server.held) return new Promise((resolve) => server.held.push(() => resolve(reply(server.answer))));
    return reply(server.answer);
  };
  ctx.MM = { inertPage: { hold() {}, release() {} }, downloading: { subscribe: (fn) => strip.push(fn) } };
  vm.createContext(ctx);
  require('./fake_reach')(ctx, () => !(server.refuse && server.refuse.status === 0));
  const run = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx);
  ['core/api.js', 'core/dom.js', 'downloads/say.js', 'downloads/list.js', 'watch/core.js'].forEach(run);
  // The one script the page loads by itself: what Settings says of a problem.
  const headAppend = doc.head.append.bind(doc.head);
  doc.head.append = (s) => { headAppend(s); if (s.getAttribute('src') === 'words.js') { run('settings/downloading/words.js'); s.onload(); } };
  let layer = null;
  ctx.MMWatch.address = {
    layer(def) { layer = def; }, url: (_p, h) => '#' + h, name() {}, path: (h) => h, push() {}, replace() {},
    close(_name, done) { layer.close('pop'); if (done) done(); }, top: () => 'storage',
  };
  ctx.MMWatch.keep = { closeMenu() {}, joinPanel() {}, isBusy: () => false };
  ['watch/space.js', 'watch/activity.js'].forEach(run);
  await settle();

  const one = (sel) => doc.querySelector(sel);
  const p = {
    doc, ctx, $, one, asked, posted, server, told, went, strip, clock,
    count: (url) => asked.filter((u) => u === url).length,
    async straight(tab) { layer.open(tab, 'start'); await settle(); },
    async click(node) { click(doc, node); await settle(); },
    async open() { await p.click($('meter')); await p.click($('space-tab-activity')); },
    // Time goes by: every timer due by then runs, in its order.
    async pass(ms) {
      const until = clock.now + ms;
      for (;;) {
        const next = timers.filter((t) => t.fn && t.at <= until).sort((a, b) => a.at - b.at)[0];
        if (!next) break;
        clock.now = Math.max(clock.now, next.at);
        const fn = next.fn;
        next.fn = null;
        fn();
        await settle();
      }
      clock.now = until;
    },
    // The next answer, two seconds on.
    async next(over) { server.answer = answer({ ...opts, ...over, at: Math.round(clock.now / 1000) + 2 }); await p.pass(2000); },
    async key(key, target) { fire(doc, target || doc.activeElement, 'keydown', { key }); await settle(); },
    async pointer(node, type, x, how) { fire(doc, node, type, { clientX: x, pointerType: how || 'mouse' }); await settle(); },
    // The first list is of what needs an admin, the second of what goes on.
    lines: (n) => doc.querySelectorAll('.act-list')[n].querySelectorAll('.act-row').map((li) => {
      const row = li.children[0];
      const b = li.querySelector('.act-row__b') && li.querySelector('.btn');
      const said = { title: li.querySelector('b').textContent, why: li.querySelector('small').textContent };
      const to = b ? b.getAttribute('href') : row.getAttribute('href');
      if (to) said.to = to;
      if (b) said.button = b.textContent;
      if (b && b.getAttribute('aria-busy')) said.busy = true;
      if (li.querySelector('.act-row__v').textContent) said.value = li.querySelector('.act-row__v').textContent;
      return said;
    }),
    needs: () => p.lines(0),
    now: () => p.lines(1),
    title: () => one('.act-head h2').textContent,
    under: () => one('.act-head p').textContent,
    measure: (id) => one('[data-measure="' + id + '"]').closest('.act-m'),
    reads: (id) => [p.measure(id).querySelector('small').textContent, p.measure(id).querySelector('.act-m__v').textContent],
    parts: (id) => Object.fromEntries(p.measure(id).querySelectorAll('.act-keys li').map((li) => [li.querySelector('span').textContent, li.querySelector('b').textContent])),
    note: (id) => p.measure(id).querySelector('.act-note').textContent,
    graph: (id) => p.measure(id).querySelector('.act-graph'),
    drawn: (id, part) => p.measure(id).querySelector('.act-graph .act-area.act-k--' + part).getAttribute('d'),
  };
  return p;
}

const live = '/api/activity';
const hour = '/api/activity/history?period=1h';

const scenarios = {
  // Asked once as the panel opens on Storage, every two seconds on show, and not once left.
  async polls() {
    const p = await page({ needs: [stuck, room] });
    await p.click(p.$('meter'));
    await p.pass(10000);
    const tab = p.$('space-tab-activity');
    const before = { asked: p.count(live), count: tab.querySelector('.space-tab__count').textContent, label: tab.getAttribute('aria-label') };
    await p.click(tab);
    const opened = p.count(live);
    await p.pass(6000);
    const onShow = p.count(live) - opened;
    const foot = p.one('.space__foot').hidden;
    await p.click(p.$('space-tab-storage'));
    const left = p.count(live);
    await p.pass(10000);
    return { before, onShow, away: p.count(live) - left, foot: [foot, p.one('.space__foot').hidden] };
  },
  // Hidden it asks nothing; shown again it goes on in one round, whatever was still on its way.
  async hidden() {
    const p = await page();
    await p.open();
    p.server.held = [];
    await p.pass(2000);
    p.doc.hidden = true;
    p.doc.dispatchEvent({ type: 'visibilitychange' });
    const was = p.count(live);
    await p.pass(20000);
    const away = p.count(live) - was;
    p.doc.hidden = false;
    p.doc.dispatchEvent({ type: 'visibilitychange' });
    const held = p.server.held;
    p.server.held = null;
    held.forEach((give) => give());
    await settle();
    await p.pass(6000);
    return { away, back: p.count(live) - was };
  },
  async lines() {
    const p = await page({
      needs: [down, stuck, problem('indexer_down', 'indexer', go('Check it'), { id: 3, name: 'ExampleIndexer' }), room,
        entry('line:x', 'line', 'Something the engine says', { why: 'And more of it' })],
      sessions: [{ user: 'Mia', device: 'Living room TV', title: 'North Window', transcode: false, paused: false, local: true, own: false, poster: '/api/poster/1?w=100' },
        { user: 'Jo', device: 'iPhone', title: 'Small Fires · S2 E4', transcode: true, paused: false, local: false, own: false, poster: null },
        { user: '', device: '', title: 'Harbour Lights', transcode: false, paused: false, local: true, own: true, poster: null }],
      now: [entry('downloading', 'downloading', 'Downloading 4 titles', { why: 'A, B and 2 more', to: 'downloads', rate: 34 * MB, live: true }),
        entry('scan', 'scan', 'Scanning the library', { live: true })],
    });
    await p.open();
    return { title: p.title(), needs: p.needs(), now: p.now(), art: p.doc.querySelectorAll('.act-poster').map((a) => !!a.querySelector('img')) };
  },
  async few() {
    const p = await page({ needs: many(8) });
    await p.open();
    const more = p.one('.act-more');
    const out = { shown: p.needs().length, says: more.textContent };
    await p.click(more);
    await p.next();
    out.all = p.needs().length;
    out.then = more.textContent;
    await p.next({ needs: many(6) });
    return { ...out, six: p.needs().length, button: !more.hidden };
  },
  // The keyboard stays on its row over an answer, goes to the next when its line goes, then to the verdict.
  async focus() {
    const p = await page({ needs: [stuck, room] });
    await p.open();
    const at = () => { const a = p.doc.activeElement; return a.tagName === 'H2' ? 'verdict' : a.getAttribute('aria-label'); };
    const b = p.one('.act-row .btn');
    b.focus();
    await p.next({ needs: [{ ...down }, stuck, room] });
    const out = { same: p.doc.activeElement === b };
    await p.next({ needs: [room] });
    out.next = at();
    await p.next({ needs: [] });
    out.last = at();
    return out;
  },
  async tick() {
    const p = await page({ needs: [room] });
    await p.open();
    const look = () => ['is-ok', 'is-drawn'].map((c) => p.one('.act-head h2').classList.contains(c));
    const wrong = look();
    await p.next({ needs: [] });
    const mended = look();
    await p.next({ needs: [] });
    const after = look();
    const q = await page();
    await q.open();
    return { wrong, mended, after, title: p.title(), told: p.told.filter((t) => t === 'mediaman:poll:now').length,
      found: ['is-ok', 'is-drawn'].map((c) => q.one('.act-head h2').classList.contains(c)) };
  },
  // A press is said to be taken at once, and the line stays until the server has seen the change.
  async resume() {
    const p = await page({ needs: [paused, room] });
    await p.open();
    let answered;
    p.server.post = () => new Promise((resolve) => { answered = resolve; });
    await p.click(p.one('[data-press="resume"]'));
    const pressed = p.needs()[0];
    await p.click(p.one('[data-press="resume"]'));
    answered({});
    await settle();
    await p.next({ needs: [paused, room] });
    const waits = p.needs()[0];
    await p.next({ needs: [room] });
    return { posted: p.posted, pressed, waits, after: p.needs().length };
  },
  async stillPaused() {
    const p = await page({ needs: [paused] });
    await p.open();
    await p.click(p.one('[data-press="resume"]'));
    await p.pass(18000);
    const waits = p.needs()[0];
    await p.pass(6000);
    return { waits, then: p.needs()[0], heard: p.$('space-live').textContent };
  },
  async retry() {
    const p = await page({ needs: [down] });
    await p.open();
    p.server.post = () => Promise.resolve({ failed: [{ code: 'nzbget_down', about: 'nzbget', level: 'stop' }] });
    await p.click(p.one('[data-press="retry"]'));
    const still = p.needs()[0];
    p.server.post = () => Promise.resolve({ failed: [{ code: 'nzbget_login', about: 'nzbget', level: 'stop' }] });
    await p.click(p.one('[data-press="retry"]'));
    const other = p.needs()[0];
    p.server.post = () => Promise.resolve({ status: 429, message: 'Too many checks. Try again in a minute.' });
    await p.click(p.one('[data-press="retry"]'));
    const refused = p.needs()[0];
    await p.pass(40000);
    return { posted: p.posted[0], still, other, refused, later: p.needs()[0] };
  },
  async ways() {
    const p = await page({ needs: [room], now: [entry('downloading', 'downloading', 'Downloading A', { to: 'downloads' })] });
    const pressed = [];
    let back = null;
    p.ctx.MM.downloads.panel = { returnTo(fn) { back = fn; } };
    p.one('.dl-chip').addEventListener('click', () => pressed.push(p.$('space').inert));
    await p.open();
    await p.click(p.one('.act-row .btn'));
    const tab = p.$('space-tab-storage').getAttribute('aria-selected');
    await p.click(p.$('space-tab-activity'));
    const row = p.one('[data-dl-open]');
    // As WebKit: a press gives a link no focus.
    p.one('.space__panel').focus();
    await p.click(row);
    back(false);
    await settle();
    const again = { open: !p.$('space').inert, on: p.$('space-tab-activity').getAttribute('aria-selected'), focus: p.doc.activeElement === row };
    // To the search on the page: the panel does not come back over it.
    await p.click(row);
    back(true);
    await settle();
    return { tab, pressed, again, search: !p.$('space').inert };
  },
  async unknown() {
    const away = { total: null, dl: 12, plex: null, mm: 1, other: null };
    const p = await page({
      point: { cpu: away, mem: away }, sources: { plex: 'down', nzbget: 'ok', docker: 'ok' },
      why: { net: 'Mostly downloads', cpu: 'Plex isn’t answering', mem: 'Plex isn’t answering' },
      verdict: { title: 'Can’t see everything', line: 'Plex isn’t answering.', ok: false },
    });
    await p.open();
    await p.click(p.one('[data-measure="cpu"]'));
    return { title: p.title(), under: p.under(), cpu: p.reads('cpu'), parts: p.parts('cpu') };
  },
  // Without Docker downloads are in the rest: no part, no 0%, and nothing drawn for them.
  async apart() {
    const cut = { total: 41, dl: null, plex: 22, mm: 1, other: 18 };
    const p = await page({ point: { cpu: cut, mem: cut }, sources: { plex: 'ok', nzbget: 'ok', docker: 'off' }, mem_total: null });
    p.server.past = (name) => Promise.resolve({ ...history(name), points: history(name).points.map((x) => ({ ...x, cpu: cut })) });
    await p.open();
    await p.click(p.one('[data-measure="cpu"]'));
    const none = [!!p.drawn('cpu', 'dl'), !!p.drawn('cpu', 'plex')];
    const off = { parts: p.parts('cpu'), note: p.note('cpu'), to: p.one('.act-note a').getAttribute('href') };
    await p.next({ sources: { plex: 'ok', nzbget: 'ok', docker: 'down' } });
    return { ...off, drawn: none, down: { downloads: p.parts('cpu').Downloads, drawn: !!p.drawn('cpu', 'dl') } };
  },
  // One request for the three small pictures, and the open one's hour with it.
  async open() {
    const p = await page();
    await p.open();
    const sparks = p.doc.querySelectorAll('.act-spark__line').map((l) => (l.getAttribute('d').match(/M/g) || []).length);
    await p.click(p.one('[data-measure="mem"]'));
    for (let i = 0; i < 20; i++) await p.next();
    const out = { hour: p.count(hour), sparks, open: p.measure('mem').classList.contains('is-open'), note: p.note('mem'), area: (p.drawn('mem', 'plex').match(/M/g) || []).length };
    await p.click(p.measure('mem').querySelector('[data-period="7d"]'));
    out.week = p.count('/api/activity/history?period=7d');
    await p.click(p.one('[data-measure="net"]'));
    return { ...out, one: ['net', 'cpu', 'mem'].filter((m) => p.measure(m).classList.contains('is-open')),
      kept: p.measure('net').querySelector('[aria-checked="true"]').textContent };
  },
  // The line reads the moment under the finger or the keys, over an answer too, and then now again.
  async reads() {
    const p = await page();
    await p.open();
    await p.click(p.one('[data-measure="cpu"]'));
    const g = p.graph('cpu');
    const now = p.reads('cpu');
    await p.pointer(g, 'pointermove', 150);
    const middle = p.reads('cpu');
    await p.next({ point: { cpu: { total: 88, dl: 13, plex: 70, mm: 0, other: 5 } } });
    const held = p.reads('cpu');
    await p.pointer(g, 'pointermove', 120);
    const hole = p.reads('cpu');
    await p.pointer(g, 'pointerleave', 400);
    const after = p.reads('cpu')[1];
    g.focus();
    await p.key('Home');
    const first = { line: p.reads('cpu'), value: g.getAttribute('aria-valuetext'), at: g.getAttribute('aria-valuenow') };
    await p.key('End');
    const last = g.getAttribute('aria-valuetext');
    await p.pointer(g, 'pointerdown', 150, 'touch');
    const touched = p.reads('cpu');
    await p.pointer(g, 'pointerup', 150, 'touch');
    return { now, middle, held, hole, after, first, last, touched, lifted: p.reads('cpu')[1] };
  },
  async periodKeys() {
    const p = await page();
    await p.open();
    await p.click(p.one('[data-measure="cpu"]'));
    const on = () => p.measure('cpu').querySelector('[aria-checked="true"]');
    on().focus();
    await p.key('ArrowLeft');
    await p.key('ArrowLeft');
    return { on: on().textContent, focused: p.doc.activeElement === on() };
  },
  async pastFails() {
    const p = await page();
    p.server.past = () => Promise.reject(new Error('no'));
    await p.open();
    await p.click(p.one('[data-measure="cpu"]'));
    const failed = p.measure('cpu').querySelector('.act-graph__fail').textContent;
    p.server.past = (name) => Promise.resolve(history(name));
    await p.click(p.one('[data-press="past"]'));
    return { failed, line: p.reads('cpu')[1], gone: !p.one('.act-graph__fail'), drawn: !!p.drawn('cpu', 'plex') };
  },
  async lost() {
    const p = await page({ needs: [room] });
    await p.open();
    const state = () => ({ title: p.title(), under: p.under(), off: p.one('.act-body').inert, lines: p.needs().length, button: p.one('.act-again').hidden ? '' : p.one('.act-again').textContent });
    p.server.refuse = { status: 0 };
    await p.pass(47000);
    const once = p.title();
    await p.pass(74000);
    const away = state();
    p.server.refuse = null;
    await p.click(p.one('.act-again'));
    await p.pass(1000);
    return { once, away, count: p.$('space-tab-activity').querySelector('.space-tab__count').textContent, back: state() };
  },
  async neverCame() {
    const p = await page();
    p.server.refuse = { status: 0 };
    await p.open();
    const wait = !p.one('.act-skel').hidden;
    await p.pass(100000);
    const again = p.one('.act-again');
    const first = [p.title(), p.under(), p.one('.act-body').hidden, again.textContent];
    await p.click(again);
    const trying = again.textContent;
    await p.pass(700);
    return { wait, first, trying, then: again.textContent };
  },
  async signedOut() {
    const p = await page({ needs: [room] });
    await p.open();
    p.server.refuse = { status: 401 };
    await p.pass(2000);
    const was = p.count(live);
    // Nothing else the panel asks takes the page away under the person either.
    await p.pass(60000);
    const left = p.went.length;
    await p.click(p.one('.act-again'));
    return { title: p.title(), lines: !p.one('.act-body').hidden, asked: p.count(live) - was, left, went: p.went };
  },
  // One press refused as signed out says so, too.
  async pressSignedOut() {
    const p = await page({ needs: [paused] });
    await p.open();
    p.server.post = () => Promise.resolve({ status: 401 });
    await p.click(p.one('[data-press="resume"]'));
    return { title: p.title(), went: p.went };
  },
  // A server that takes the request and never answers is given up on, and asked again.
  async hangs() {
    const p = await page({ needs: [paused] });
    await p.open();
    p.server.hangs = /activity$/;
    await p.pass(240000);
    const away = { title: p.title(), under: p.under(), off: p.one('.act-body').inert, count: p.$('space-tab-activity').querySelector('.space-tab__count').textContent };
    p.server.hangs = null;
    await p.pass(30000);
    const back = { title: p.title(), off: p.one('.act-body').inert };
    p.server.hangs = /resume$/;
    await p.click(p.one('[data-press="resume"]'));
    const pressed = p.needs()[0].button;
    await p.pass(60000);
    return { away, back, pressed, then: p.needs()[0], past: null };
  },
  async pastHangs() {
    const p = await page();
    p.server.hangs = /history/;
    await p.open();
    await p.click(p.one('[data-measure="cpu"]'));
    await p.pass(120000);
    const fail = p.one('.act-graph__fail');
    return { said: fail && fail.textContent };
  },
  async whole() {
    const text = 'Two films were not found. Look for them in Plex, then bring them in again.';
    const about = { level: 'wait', text };
    const p = await page({ needs: [
      { ...problem('not_moved_over', 'folder', go('See why'), about), to: 'settings/downloading', whole: true },
      { ...problem('something_new', 'folder', go('Check it'), about), to: 'settings/downloading' }] });
    await p.open();
    return p.doc.querySelectorAll('.act-row').map((li) => [li.querySelector('small').textContent === text, li.classList.contains('is-whole')]);
  },
  async onHold() {
    const p = await page({ now: [entry('on_hold', 'on_hold', '4 titles are on hold', { why: 'A, B and 2 more', to: 'downloads' })] });
    await p.open();
    const icon = p.doc.querySelectorAll('.act-list')[1].querySelector('.act-sign');
    return { line: p.now()[0], sign: icon.querySelector('use').getAttribute('href'), live: icon.classList.contains('is-live') };
  },
  // Opened at Activity by its address, the other tabs' lists are asked for once one of them is.
  async straight() {
    const p = await page();
    const lists = () => p.asked.filter((u) => u.startsWith('/api/dashboard/reclaimable')).length;
    await p.straight('activity');
    await p.pass(20000);
    const on = lists();
    await p.click(p.$('space-tab-storage'));
    return { on, then: lists() };
  },
  // What comes while a finger or a button is down on it is drawn once that has lifted.
  async held() {
    const p = await page({ needs: [room] });
    await p.open();
    await p.click(p.one('[data-measure="cpu"]'));
    const out = {};
    for (const [how, down, up] of [['finger', 'touchstart', 'touchend'], ['mouse', 'pointerdown', 'pointerup']]) {
      const g = p.graph('cpu');
      const kind = how === 'finger' ? 'touch' : 'mouse';
      fire(p.doc, g, down, { pointerType: kind, buttons: 1, touches: [{}] });
      if (kind === 'touch') fire(p.doc, g, 'pointerdown', { pointerType: kind, buttons: 1, clientX: 150 });
      else fire(p.doc, g, 'pointermove', { pointerType: kind, buttons: 1, clientX: 150 });
      await p.next({ needs: [down1, room] });
      await p.next({ needs: [stuck, down1, room] });
      const still = p.needs().length;
      const line = p.reads('cpu')[0];
      fire(p.doc, g, up, { pointerType: kind, buttons: 0, clientX: 150, touches: [] });
      await p.pass(150);
      out[how] = { still, reads: line.startsWith('11:'), then: p.needs().length };
      await p.next({ needs: [room] });
    }
    return out;
  },
  // A finger whose lift the page never hears holds nothing up for ever.
  async neverLifted() {
    const out = {};
    const ways = {
      tab: async (p) => { await p.click(p.$('space-tab-storage')); await p.click(p.$('space-tab-activity')); },
      hidden: async (p) => { for (const h of [true, false]) { p.doc.hidden = h; p.doc.dispatchEvent({ type: 'visibilitychange' }); } await settle(); },
      dragged: async (p) => { fire(p.doc, p.one('.act-row .btn'), 'dragend', {}); await p.pass(150); },
    };
    for (const how of Object.keys(ways)) {
      const p = await page({ needs: [room] });
      await p.open();
      fire(p.doc, p.one('.act-row .btn'), 'pointerdown', { pointerType: 'mouse', buttons: 1 });
      await ways[how](p);
      await p.next({ needs: [stuck, room] });
      out[how] = p.needs().length;
    }
    return out;
  },
  // A press on its way as a line comes above is not one on the line that slid under it.
  async slid() {
    const p = await page({ needs: [paused] });
    await p.open();
    const tap = async () => {
      const b = p.one('[data-press="resume"]');
      fire(p.doc, b, 'pointerdown', { pointerType: 'mouse', buttons: 1 });
      fire(p.doc, b, 'pointerup', { pointerType: 'mouse', buttons: 0 });
      click(p.doc, b, { detail: 1 });
      await settle();
      return p.posted.length;
    };
    await p.next({ needs: [stuck, paused] });
    const early = await tap();
    await p.pass(1000);
    return { early, later: await tap() };
  },
  // The meter's dot goes by the header's own asking, and outlives the meter's figures being drawn again.
  async dot() {
    const p = await page();
    const meter = p.$('meter');
    const tell = (server) => { p.strip.forEach((fn) => fn({ chip: { server }, lost: false })); return [meter.classList.contains('has-need'), /something needs you/.test(meter.getAttribute('aria-label') || '')]; };
    return { yes: tell(true), unknown: tell(null), again: tell(true), no: tell(false) };
  },
};

(async () => {
  const name = process.argv[2];
  if (!scenarios[name]) throw new Error('no scenario ' + name);
  process.stdout.write(JSON.stringify(await scenarios[name]()));
})().catch((e) => { console.error(e); process.exit(1); });
