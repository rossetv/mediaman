// Runs the real watch/manage.js against the fake DOM with a scripted server: what a title's Manage
// dialog shows, and what it asks the server, as an admin uses it.
// Usage: node manage_harness.js <scenario>; prints the scenario's observations as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, click, settle } = require('../js/fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

const SHOW = {
  title: 'Harbour Lights', kind: 'tv', profile_id: null,
  profiles: [{ id: 4, name: 'Shows HD' }],
  seasons: [
    { number: 1, wanted: true, evicted: false, episodes: [
      { number: 1, title: 'The Lamp Room', air_date: '2026-02-01', wanted: true, has_file: true, quality: 'WEBDL-1080p' },
      { number: 2, title: '', air_date: '2026-02-08', wanted: true, has_file: false, quality: '' },
    ] },
    { number: 2, wanted: false, evicted: true, episodes: [
      { number: 1, title: 'Low Tide', air_date: '2026-02-15', wanted: false, has_file: false, quality: '' },
    ] },
  ],
  files: [{ name: 'Harbour.Lights.S01E01.mkv', quality: 'WEBDL-1080p', size: '1.2 GB' }],
  blocked: [
    { id: 7, release: 'Harbour.Lights.S01.720p-x', indexer: 'Indexer A', reason: 'broken', at: '2026-03-01T10:00:00+00:00' },
    { id: 8, release: 'Harbour.Lights.S01.1080p-y', indexer: '', reason: '', at: '2026-03-02T10:00:00+00:00' },
  ],
};

/* *get*: what reading the title answers, or {status, message} for a refusal; a list answers in
   turn and then keeps giving its last.
   *post*: what each write answers, in turn, or {status, message} for a refusal. */
function page({ get = SHOW, posts = [], frame = true } = {}) {
  const doc = makeDocument();
  if (frame) {
    doc.body.appendChild(build(doc, ['div', { id: 'manage-overlay', class: 'keep-dialog-overlay' },
      ['div', { class: 'keep-dialog mg' },
        ['h3', { id: 'manage-title' }, 'Manage downloads'],
        ['p', { 'data-mg': 'name' }],
        ['div', { 'data-mg': 'body' }],
        ['p', { 'data-mg': 'status' }],
        ['div', { class: 'keep-dialog-actions' },
          ['button', { 'data-mg': 'search' }, 'Search now'],
          ['button', { 'data-action': 'close-manage' }, 'Close']]]]));
  }
  const reads = Array.isArray(get) ? get.slice() : [get];
  const seen = { gets: [], posts: [], toasts: [], opened: 0 };
  const refuse = (r) => Object.assign(new Error(r.message || 'refused'), r);
  const ctx = {
    document: doc, Promise, Array, Object, Number, String, Date, encodeURIComponent,
    setTimeout: (fn) => { fn(); return 1; },
    MM: {
      api: {
        get(url) {
          seen.gets.push(url);
          const answer = reads.length > 1 ? reads.shift() : reads[0];
          return answer.status ? Promise.reject(refuse(answer)) : Promise.resolve(answer);
        },
        post(url, body) {
          seen.posts.push([url, body]);
          const answer = posts.length ? posts.shift() : SHOW;
          if (answer.then) return answer;
          return answer.status ? Promise.reject(refuse(answer)) : Promise.resolve(answer);
        },
      },
      modal: { setupDetail: () => ({ open() { seen.opened++; }, close() {} }) },
    },
    UIFeedback: { toast: (text, opts) => seen.toasts.push([text, (opts && opts.variant) || null]) },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  ctx.MM.dom.holdPage = () => () => {};
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/manage.js'), 'utf8'), ctx);
  const api = ctx.MMWatch.manage;
  const root = () => doc.getElementById('manage-overlay');
  const q = (sel) => root().querySelectorAll(sel);
  const byKey = (key) => root().querySelector(`[data-mg-key="${key}"]`);
  return {
    doc, api, seen, q, byKey,
    open: async (ref = 'show-500') => { api.open(ref); await settle(); },
    press: async (key) => { click(doc, byKey(key)); await settle(); },
    read: () => ({
      name: root().querySelector('[data-mg="name"]').textContent,
      heads: q('.mg__head').map((n) => n.textContent),
      seasons: q('.mg__season').map((s) => ({
        name: s.querySelector('.keep-season-name').textContent,
        sub: s.querySelector('.mg__sub').textContent,
        on: s.querySelector('.mg__row .tog') ? s.querySelector('.mg__row .tog').getAttribute('aria-checked') : null,
        buttons: s.querySelectorAll('.mg__row button').map((b) => b.textContent),
        episodes: s.querySelector('.mg__eps') ? {
          hidden: !!s.querySelector('.mg__eps').hidden,
          states: s.querySelectorAll('.mg__ep-state').map((n) => n.textContent),
        } : null,
      })),
      blocked: q('[aria-labelledby="mg-blocked"] .mg__file').map((n) => n.textContent),
      notes: q('.keep-season-note').map((n) => n.textContent),
      buttons: q('[data-mg="body"] button').map((b) => b.textContent),
      search: !root().querySelector('[data-mg="search"]').hidden,
      focus: doc.activeElement.getAttribute ? doc.activeElement.getAttribute('data-mg-key') : null,
    }),
  };
}

const scenarios = {
  async buttons() {
    const without = page({ frame: false });
    const with_ = page();
    return {
      noFrame: without.api.button('show-500'),
      notATitle: with_.api.button('rec-1'),
      library: with_.api.button('show-500').textContent,
      catalog: with_.api.button('tmdb-tv-601') !== null,
    };
  },
  async draws() {
    const p = page();
    await p.open();
    return { gets: p.seen.gets, opened: p.seen.opened, shown: p.read() };
  },
  async episode() {
    const after = JSON.parse(JSON.stringify(SHOW));
    after.seasons[0].episodes[1].wanted = false;
    const p = page({ posts: [after] });
    await p.open();
    await p.press('eps-1');
    p.byKey('ep-1-2').focus();
    await p.press('ep-1-2');
    return { posts: p.seen.posts, shown: p.read() };
  },
  async refused() {
    const p = page({ posts: [{ status: 500, message: 'Couldn’t save that.' }] });
    await p.open();
    await p.press('season-1');
    return { toasts: p.seen.toasts, shown: p.read(), gets: p.seen.gets.length, held: p.byKey('season-1').getAttribute('aria-disabled') };
  },
  async outOfDate() {
    const now = JSON.parse(JSON.stringify(SHOW));
    now.seasons[0].wanted = false;
    const p = page({ get: [SHOW, now], posts: [{ status: 409, message: 'That season was deleted to free space.' }] });
    await p.open();
    await p.press('season-1');
    return { toasts: p.seen.toasts, shown: p.read(), gets: p.seen.gets.length };
  },
  async longShow() {
    const long = JSON.parse(JSON.stringify(SHOW));
    long.seasons[0].episodes = Array.from({ length: 1200 }, (_, i) => (
      { number: i + 1, title: 'Part ' + (i + 1), air_date: '2026-02-01', wanted: true, has_file: false, quality: '' }));
    const p = page({ get: long });
    await p.open();
    const closed = p.q('.mg__eps .mg__ep').length;
    await p.press('eps-1');
    const opened = p.q('.mg__eps .mg__ep').length;
    await p.press('eps-1');
    await p.press('eps-1');
    return { closed, opened, reopened: p.q('.mg__eps .mg__ep').length, shown: p.read() };
  },
  async oneAtATime() {
    let release;
    const waiting = new Promise((r) => { release = r; });
    const p = page({ posts: [waiting] });
    await p.open();
    await p.press('season-1');
    await p.press('season-1');
    await p.press('unblock-7');
    const during = p.seen.posts.length;
    release(SHOW);
    await settle();
    await p.press('unblock-7');
    return { during, after: p.seen.posts.length };
  },
  async unblock() {
    const p = page();
    await p.open();
    await p.press('unblock-8');
    await p.press('unblock-all');
    return p.seen.posts;
  },
  async missing() {
    const gone = page({ get: { status: 404 } });
    await gone.open();
    const starting = page({ get: { status: 503, message: 'The download engine is starting. Try again in a minute.' } });
    await starting.open();
    return { gone: gone.read(), starting: starting.read() };
  },
  async search() {
    const p = page({ posts: [{ searching: false }, { searching: true }] });
    await p.open();
    click(p.doc, p.doc.getElementById('manage-overlay').querySelector('[data-mg="search"]'));
    await settle();
    click(p.doc, p.doc.getElementById('manage-overlay').querySelector('[data-mg="search"]'));
    await settle();
    return { posts: p.seen.posts.map((x) => x[0]), toasts: p.seen.toasts };
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out === undefined ? null : out)));
