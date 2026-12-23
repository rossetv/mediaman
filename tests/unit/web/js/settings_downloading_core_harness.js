// Runs Downloading's core (its read, what it sends, the open view's draft and the bar) and the
// pane's guard from settings.js against the small fake DOM, and prints one scenario's outcome as
// JSON. Usage: node settings_downloading_core_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

// The only markup the frame writes here: a view's own panel.
Object.defineProperty(Node.prototype, 'innerHTML', {
  set(html) {
    this.textContent = '';
    this.written = html;
    if (!/data-own-bar/.test(html)) return;
    this.appendChild(build(this.ownerDocument, ['section', { class: 'stx-sec' }, ['div', { 'data-downloading': '' }]]));
  },
});
Node.prototype.insertAdjacentHTML = () => {};

const READ = 'GET /api/engine/downloading';
const CLIENT = '/api/engine/clients/1';
const SAVE = 'PUT ' + CLIENT;
const NZBGET = 'settings/downloading/nzbget';
const read = (url) => ({ ok: true, problems: [], url });
const later = () => { let answer; const promise = new Promise((done) => { answer = done; }); return { promise, answer }; };

/* *known* is what the page was sent with, where it was sent with anything. */
async function page(answers = {}, known) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', {},
    ['div', { class: 'setg-pg', 'data-stx': '' }, ['div', { class: 'stx__body' },
      ['section', { class: 'stx-sec', 'data-sec': 'downloading', 'data-title': 'Downloading' },
        ['div', known ? { 'data-downloading': '', 'data-known': JSON.stringify(known) } : { 'data-downloading': '' }]]]],
    ['div', { id: 'setg-downloading-bar', class: 'stx-save', hidden: '' }, ['b', { class: 'sb-msg' }], ['span', { class: 'stx-save__note' }],
      ['button', { 'data-discard': '' }], ['button', { 'data-save': '' }]]]));
  const sent = [];
  const toasts = [];
  let quick = 0;
  const all = { [READ]: read('http://one.example'), ...answers };
  const call = (method) => (url, body) => {
    const key = method + ' ' + url;
    // The quick read beside the first one is not what these scenarios follow.
    if (url.endsWith('?known=true')) { quick += 1; return Promise.resolve({}); }
    sent.push(body === undefined ? key : [key, body]);
    const answer = typeof all[key] === 'function' ? all[key]() : all[key];
    if (answer && answer.then) return answer;
    return answer && answer.status >= 400 ? Promise.reject(answer) : Promise.resolve(answer);
  };
  const timers = new Map();
  let last = 0;
  // Runs what is waiting for its time, and says how long that was.
  const tick = async () => {
    const due = [...timers.values()];
    timers.clear();
    due.forEach(([fn]) => fn());
    await settle();
    return due.reduce((ms, [, wait]) => ms + wait, 0);
  };
  const ctx = {
    document: doc, console, Promise,
    CustomEvent: class { constructor(type) { this.type = type; } },
    setTimeout: (fn, ms) => { if (!ms) { fn(); return 0; } timers.set(++last, [fn, ms]); return last; },
    clearTimeout: (id) => { timers.delete(id); },
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame: (fn) => fn(),
    UIFeedback: { error: (m) => toasts.push(m), confirm: () => Promise.resolve(true) },
    MM: {
      api: { get: call('GET'), post: call('POST'), put: call('PUT'), messageOf: (e, words) => (e && e.message) || words },
      reauth: { run: (fn) => fn() },
      you: { shown: () => true, go() {}, up() {}, retitle() {} },
    },
  };
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance;
  vm.createContext(ctx);
  const load = (file) => vm.runInContext(fs.readFileSync(path.join(JS, 'settings', file), 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'core', 'dom.js'), 'utf8'), ctx);
  load('views.js');
  load('downloading/core.js');
  const D = ctx.MM.settings.downloading;
  const stepped = [];
  // A view as core.js asks for one: one field, NZBGet's address, saved by the bar.
  const view = {
    title: () => 'NZBGet',
    draw(v) {
      v.body.textContent = '';
      const field = v.body.appendChild(build(doc, ['input', {}]));
      field.value = D.data.url;
      field.addEventListener('input', D.edit(v, {
        read: () => field.value,
        save: (url) => D.act(() => ctx.MM.api.put(CLIENT, { url })).then(() => () => stepped.push('after the save')),
      }));
    },
    redraw(v) { if (!D.isDirty()) view.draw(v); },
  };
  D.register('home', { title: () => 'Downloading', draw() {}, waiting: () => (D.known ? 'what ' + D.known.url + ' was known' : 'the card, asking') });
  D.register('nzbget', view);
  D.init();
  const bar = doc.getElementById('setg-downloading-bar');
  const shown = async (to) => { doc.dispatchEvent({ type: 'mm:you-shown', detail: { group: 'settings', view: to } }); await settle(); };
  const input = () => doc.querySelector('input');
  return {
    D, ctx, sent, toasts, stepped, shown, input, tick,
    home: async () => { await shown('settings/downloading'); return [doc.querySelector('[data-downloading]').written, quick]; },
    open: () => shown(NZBGET),
    type: async (value) => { input().value = value; fire(doc, input(), 'input'); await settle(); },
    bar: () => (bar.classList.contains('on') ? [bar.querySelector('.sb-msg').textContent, bar.querySelector('.stx-save__note').textContent] : null),
    press: async (which) => { click(doc, bar.querySelector('[data-' + which + ']'), { detail: 1 }); await settle(); },
  };
}

// The guard settings.js gives the pane, over sections that say what they hold.
function guard(holds) {
  const doc = makeDocument();
  doc.readyState = 'complete';
  doc.body.appendChild(build(doc, ['div', { 'data-you-group': 'settings' }]));
  const thrown = [];
  let given = null;
  const section = (name) => ({ init() {}, isDirty: () => holds[name], discard: () => thrown.push(name), discardNow: () => thrown.push(name) });
  const ctx = {
    document: doc,
    MM: {
      settings: {
        savebar: section('general'), files: section('files'),
        downloading: { ...section('downloading'), loses: (to) => holds.downloading && to !== NZBGET },
      },
      you: { guard: (group, def) => { given = def; } },
    },
  };
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'settings.js'), 'utf8'), ctx);
  return (to) => {
    const asks = given.dirty(NZBGET, to);
    given.discard(to);
    return { asks, title: given.title(to), thrown: thrown.splice(0) };
  };
}

const scenarios = {
  // The first view while the full read is still out, and how often the quick one was asked for.
  async sentWithThePage() {
    const unanswered = () => ({ [READ]: () => later().promise });
    return {
      sent: await (await page(unanswered(), { url: 'http://sent.example', checking: true })).home(),
      not: await (await page(unanswered())).home(),
    };
  },

  async draftAndBar() {
    const p = await page();
    await p.open();
    const out = { clean: [p.bar(), p.D.isDirty()] };
    await p.type('http://two.example');
    out.typed = [p.bar(), p.D.loses('settings/general'), p.D.loses('settings/downloading'), p.D.loses(NZBGET)];
    await p.type('http://one.example');
    out.typedBack = [p.bar(), p.D.isDirty()];
    await p.type('http://two.example');
    await p.press('discard');
    out.discarded = [p.input().value, p.D.isDirty(), p.bar()];
    await p.type('http://two.example');
    await p.shown('settings/general');
    out.steppedAway = [p.D.isDirty(), p.bar()];
    return out;
  },

  async saves() {
    let reads = 0;
    const p = await page({
      [READ]: () => read(reads++ ? 'http://stored.example' : 'http://one.example'),
      [SAVE]: { ok: true, client: {} },
    });
    await p.open();
    await p.type('http://two.example');
    await p.press('save');
    return { sent: p.sent, shows: p.input().value, bar: p.bar(), dirty: p.D.isDirty(), stepped: p.stepped };
  },

  async refusedSave() {
    const p = await page({ [SAVE]: { status: 422, message: 'That address is not allowed.' } });
    await p.open();
    await p.type('http://two.example');
    await p.press('save');
    return { shows: p.input().value, bar: p.bar(), dirty: p.D.isDirty(), stepped: p.stepped };
  },

  async sessionEnded() {
    const p = await page({ [SAVE]: { status: 401, message: 'Not authenticated' } });
    await p.open();
    await p.type('http://two.example');
    await p.press('save');
    return p.bar();
  },

  async leftWhileSaving() {
    let refuse;
    const p = await page({ [SAVE]: () => new Promise((_, reject) => { refuse = reject; }) });
    await p.open();
    await p.type('http://two.example');
    await p.press('save');
    await p.shown('settings/general');
    refuse({ status: 500 });
    await settle();
    return { toasts: p.toasts.length, bar: p.bar() };
  },

  async answeredWhileTyping() {
    const p = await page({ 'POST /api/engine/downloading/check': read('http://three.example') });
    await p.open();
    await p.type('http://two.example');
    await p.D.act(() => p.ctx.MM.api.post('/api/engine/downloading/check', { what: 'nzbget' }));
    return { shows: p.input().value, read: p.D.data.url, bar: p.bar() };
  },

  async lateRead() {
    const slow = later();
    let reads = 0;
    const p = await page({
      [READ]: () => (reads++ ? slow.promise : read('http://one.example')),
      'POST /api/engine/downloading/check': read('http://new.example'),
    });
    await p.open();
    p.D.reload();
    await p.D.act(() => p.ctx.MM.api.post('/api/engine/downloading/check', { what: 'all' }));
    slow.answer(read('http://old.example'));
    await settle();
    return p.D.data.url;
  },

  async stillChecking() {
    const checking = { ok: true, problems: [{ code: 'folder_checking' }] };
    let answer = checking;
    const p = await page({ [READ]: () => answer });
    const asked = () => p.sent.filter((key) => key === READ).length;
    const ticks = async (n) => { let ms = 0; for (let i = 0; i < n; i++) ms += await p.tick(); return ms; };
    await p.shown('settings/downloading');
    await ticks(2);
    const out = { onShow: asked() };
    p.ctx.document.hidden = true;
    await ticks(3);
    out.hidden = asked();
    p.ctx.document.hidden = false;
    answer = read('http://one.example');
    p.ctx.document.dispatchEvent({ type: 'visibilitychange' });
    await ticks(3);
    out.answered = asked();
    answer = checking;
    await p.D.reload();
    const before = asked();
    out.waited = await ticks(100);
    out.again = asked() - before;
    return out;
  },

  async beforeTheFirstRead() {
    const slow = later();
    const p = await page({ [READ]: () => slow.promise });
    await p.shown('settings/downloading');
    const body = p.ctx.document.querySelector('[data-downloading]');
    const asking = body.written;
    slow.answer(Promise.reject({ status: 500 }));
    await settle();
    return { asking, failed: /load/.test(body.written) };
  },

  async guard() {
    const holds = { general: true, files: false, downloading: true };
    const ask = guard(holds);
    const within = ask('settings/users');
    const leaving = ask(null);
    holds.downloading = false;
    return { within, leaving, generalAlone: ask('settings/users').asks };
  },
};

scenarios[process.argv[2]]().then((got) => process.stdout.write(JSON.stringify(got)));
