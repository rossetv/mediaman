// Runs the real dl-panel.js against the fake DOM and prints one scenario's outcome as JSON.
// Usage: node dl_panel_harness.js <scenario>
'use strict';
// Days are told in the time zone the page is in: one fixed here, as the clock is.
process.env.TZ = 'UTC';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, click, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const realDownloading = (() => {
  const c = { document: { getElementById: () => null }, window: {} };
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), c);
  vm.runInNewContext(fs.readFileSync(path.join(JS, 'downloading.js'), 'utf8'), c);
  return c.window.MM.downloading;
})();
const { importing, label, left } = realDownloading;
// Monday 30 November 2026 at noon.
const NOW = Date.UTC(2026, 10, 30, 12);

function page({ answers = {}, strip = null, abandon = false, nav = false } = {}) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { class: 'dl-pop__panel', id: 'panel' }, ['div', { class: 'dl-pop__list', id: 'list' }]]));
  // The panel reads ahead only on a page that has it: one signed in.
  if (nav) doc.body.appendChild(build(doc, ['div', { id: 'dl-pop' }]));
  const asked = [];
  const posted = [];
  const heard = []; // who listens to the pill's answers
  const toasts = [];
  // Timers wait to be run by hand; keys on the window are heard as the page hears them.
  const timers = [];
  const winListeners = {};
  const win = {
    setTimeout: (fn) => timers.push(fn),
    clearTimeout: (id) => { if (id) timers[id - 1] = null; },
    addEventListener: (t, fn) => { (winListeners[t] = winListeners[t] || []).push(fn); },
  };
  win.MM = {
    dom: { icon: () => doc.createElement('svg') },
    downloading: { importing, label, left, last: () => strip, subscribe: (fn) => { heard.push(fn); } },
    api: { poll: (fn) => fn,
      // An answer may be worked out at the time it is asked for, or held back as a promise.
      get: (url) => {
        asked.push(url);
        if (!(url in answers)) return new Promise(() => {});
        const answer = typeof answers[url] === 'function' ? answers[url]() : answers[url];
        return answer instanceof Error ? Promise.reject(answer) : Promise.resolve(answer);
      },
      post: (url, body) => { posted.push([url, body]); return Promise.resolve({ ok: true }); },
      messageOf: (e, f) => f,
    },
  };
  if (abandon) win.MM.dlAbandon = { open: (b) => posted.push(['abandon', b.getAttribute('data-dl-id')]) };
  win.UIFeedback = { toast: (m) => toasts.push(m), error: (m) => toasts.push(m) };
  // The clock stands still unless a scenario moves it on, with later(ms).
  let clock = NOW;
  class Clocked extends Date {
    constructor(...a) { if (a.length) super(...a); else super(clock); }
    static now() { return clock; }
  }
  const ctx = vm.createContext({ window: win, document: doc, Date: Clocked, JSON, Promise });
  const icon = win.MM.dom.icon;
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  win.MM.dom.icon = icon;
  // The real labels and wording, with what the strip says and who hears it still the test's.
  const stub = win.MM.downloading;
  vm.runInContext(fs.readFileSync(path.join(JS, 'downloading.js'), 'utf8'), ctx);
  Object.assign(win.MM.downloading, { last: stub.last, subscribe: stub.subscribe });
  vm.runInContext(fs.readFileSync(path.join(JS, 'dl-panel.js'), 'utf8'), ctx);
  const list = doc.getElementById('list');
  const text = (n, sel) => { const x = n.querySelector(sel); return x ? x.textContent : null; };
  const groups = () => list.querySelectorAll('.dl-pop__group').map((g) => ({
    head: g.querySelector('.dl-pop__label').textContent,
    rows: g.querySelectorAll('.dl-pop__row').map((r) => ({
      top: text(r, '.dl-pop__top'),
      line: text(r, '.dl-pop__line'),
      hint: text(r, '.dl-pop__hint'),
      who: text(r, '.dl-pop__who'),
      href: r.querySelector('.dl-pop__item').getAttribute('href'),
      poster: r.querySelector('img') ? r.querySelector('img').src : null,
      acts: r.querySelectorAll('.dl-pop__act').map((b) => b.getAttribute('aria-label')),
      play: r.querySelector('.dl-pop__act.is-play') ? r.querySelector('.dl-pop__act.is-play').getAttribute('href') : null,
      noart: r.querySelector('.dl-pop__poster').hasAttribute('data-noart'),
      tv: r.querySelector('.dl-pop__poster').hasAttribute('data-tv'),
      tone: r.querySelector('.dl-pop__line') ? r.querySelector('.dl-pop__line').getAttribute('class') : null,
    })),
    when: g.querySelectorAll('.dl-pop__when').map((w) => w.textContent),
  }));
  const fire = (on, type, extra) => {
    const e = { type, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, ...extra };
    ((on === win ? winListeners : on === doc ? doc.listeners : on.listeners)[type] || []).forEach((fn) => fn(e));
    return e;
  };
  const pending = () => timers.filter(Boolean).length;
  const tick = () => timers.forEach((fn, i) => { timers[i] = null; if (fn) fn(); });
  // The pill's next answer, told to whoever listens.
  const hear = (next) => { strip = next; heard.forEach((fn) => fn(next)); };
  const later = (ms) => { clock += ms; };
  return { doc, win, list, asked, posted, toasts, groups, fire, tick, pending, hear, later, open: (admin) => win.MM.dlPanel.open(list, admin), words: () => list.textContent };
}

const item = (id, state, extra) => ({ id, title: 'T' + id, state, progress: 0, minutes_left: null, size_done: '', size_total: '', title_ref: 'tmdb-movie-' + id, poster_url: '/api/watch/img/tmdb/w342/' + id + '.jpg', ...extra });
const PAGE = {
  hero: item('1', 'downloading', { progress: 64, minutes_left: 12, size_done: '2.8 GB', size_total: '4.4 GB', mine: false, asked_by: ['sam'] }),
  queue: [
    item('2', 'downloading', { progress: 31, minutes_left: 0, size_done: '600 MB', size_total: '1.9 GB', mine: true, asked_by: [], episodes: [{ label: 'S01E06' }] }),
    item('3', 'almost_ready', { progress: 100, mine: false, asked_by: [], episodes: [{ label: 'S02E01' }, { label: 'S02E02' }, { label: 'S02E03' }] }),
    item('4', 'needs_attention', { mine: false, asked_by: ['sam', 'maya', 'jo'], attention: 'Stalled: no progress for 6 hours', attention_hint: 'Fix it in Radarr: Activity → Queue', stopped: 'mediaman stopped trying', arr_id: 9 }),
    item('5', 'searching', { mine: true, asked_by: [], search_hint: 'Searched 3x · next attempt in ~4h', abandon_visible: true, title_ref: null, href: '//evil.test/x', poster_url: 'https://evil.test/p.jpg' }),
    item('6', 'queued', { mine: false, asked_by: [], size_done: '0 B', size_total: '6.1 GB' }),
  ],
  upcoming: [],
  outage: '',
  rate: 19293798,
};
const COMING = { items: [
  { title: 'Brightwater', kind: 'tv', date: '2026-12-01T21:00:00Z', season: 1, episode: 7, href: '/#title=tmdb-tv-8', poster_url: '', mine: false, asked_by: ['maya'] },
  { title: 'Orchard Road', kind: 'movie', date: '2026-12-04', season: null, episode: null, href: '/#title=tmdb-movie-9', poster_url: '', mine: true, asked_by: [] },
  { title: 'Kite Season', kind: 'movie', date: '2026-12-18', season: null, episode: null, href: '/watch/movie/3', poster_url: '', mine: false, asked_by: [] },
] };

const scenarios = {
  async admin() {
    const p = page({ answers: { '/api/downloads': PAGE, '/api/downloads/coming-up': COMING }, abandon: true });
    p.open(true);
    await settle();
    return { groups: p.groups(), asked: p.asked };
  },
  // A browser strips tabs and newlines from an address, so links and pictures with them are refused.
  async unsafeHrefs() {
    const bad = (id, extra) => item(id, 'downloading', { mine: true, asked_by: [], title_ref: null, href: '/\t/evil.example/x', poster_url: '/\n/evil.example/p.jpg', ...extra });
    const answer = { hero: null, queue: [
      bad('1'),
      item('2', 'downloading', { mine: true, asked_by: [], title_ref: null, href: '/\r/evil.example/x', poster_url: '/api/poster/2?w=100' }),
    ], upcoming: [], outage: '' };
    const coming = { items: [{ title: 'Soon', kind: 'movie', date: '2026-12-04', season: null, episode: null, href: '/\t/evil.example/soon', poster_url: '/\n/evil.example/soon.jpg', mine: true, asked_by: [] }] };
    const p = page({ answers: { '/api/downloads': answer, '/api/downloads/coming-up': coming } });
    p.open(true);
    await settle();
    return p.groups().flatMap((g) => g.rows).map((r) => [r.top, r.href, r.poster]);
  },
  // A download that waits for room, or has room made for it: amber, no bar, no fault; the disk only to an admin.
  async space() {
    const answer = { hero: null, queue: [
      item('1', 'almost_ready', { space: 'waiting', state_label: 'Waiting for space', attention_hint: 'Needs 38 GB on /media/movies. Nothing there is reclaimable.', mine: true, asked_by: [] }),
      item('2', 'almost_ready', { space: 'making_room', state_label: 'Making room', attention_hint: 'Evicting older titles from /media/tv, 51 GB', episodes: [{ label: 'S02E01' }, { label: 'S02E02' }], mine: true, asked_by: [] }),
      item('3', 'almost_ready', { progress: 100, mine: true, asked_by: [] }),
    ], upcoming: [], outage: '' };
    const out = {};
    for (const admin of [true, false]) {
      const p = page({ answers: { '/api/downloads': answer, '/api/downloads/coming-up': { items: [] } } });
      p.open(admin);
      await settle();
      const rows = p.list.querySelectorAll('.dl-pop__group')[0].querySelectorAll('.dl-pop__row');
      out[admin ? 'admin' : 'viewer'] = { rows: p.groups()[0].rows, bars: rows.map((r) => !!r.querySelector('.dl-pop__bar')) };
    }
    return out;
  },
  async viewer() {
    const mine = { ...PAGE, rate: undefined, hero: { ...PAGE.hero, asked_by: undefined }, queue: PAGE.queue.map((i) => ({ ...i, asked_by: undefined, attention: '', attention_hint: '', stopped: '', mine: i.id === '4' ? true : i.mine })) };
    const p = page({ answers: { '/api/downloads': mine, '/api/downloads/coming-up': { items: [COMING.items[1]] } }, abandon: true });
    p.open(false);
    await settle();
    return { groups: p.groups() };
  },
  async empty() {
    const out = {};
    for (const admin of [true, false]) {
      const p = page({ answers: { '/api/downloads': { hero: null, queue: [], upcoming: [], outage: '' }, '/api/downloads/coming-up': { items: [] } } });
      p.open(admin);
      await settle();
      out[admin ? 'admin' : 'viewer'] = { words: p.words(), groups: p.groups().length };
    }
    return out;
  },
  // Before the panel's own answer: only the titles the pill says are ready.
  async first() {
    const strip = { items: [
      { key: 'a', title: 'Dune', state: 'downloading', percent: 40, minutes_left: 18, mine: true, ref: 'tmdb-movie-1', href: '/?dl=1' },
      { key: 'b', title: 'Done', state: 'ready', mine: true },
      { key: 'c', title: 'Theirs', state: 'downloading', percent: 70, mine: false },
    ] };
    const p = page({ strip });
    p.open(false);
    await settle();
    return { groups: p.groups(), asked: p.asked };
  },
  // Closed and opened again before the new answer is in, the panel draws the last answer.
  async reopen() {
    const strip = { items: [{ key: 'a', title: 'Dune', state: 'downloading', percent: 40, mine: true, ref: 'tmdb-movie-1', href: '/?dl=1' }] };
    const answers = { '/api/downloads': { hero: item('1', 'downloading', { mine: true }), queue: [], upcoming: [], outage: '' }, '/api/downloads/coming-up': { items: [] } };
    const p = page({ strip, answers });
    p.open(false);
    await settle();
    const first = p.groups().map((g) => g.rows.map((r) => r.top));
    p.win.MM.dlPanel.close();
    delete answers['/api/downloads'];
    delete answers['/api/downloads/coming-up'];
    p.open(false);
    await settle();
    return { first, again: p.groups().map((g) => g.rows.map((r) => r.top)) };
  },
  // The panel's own answer's small poster.
  async small() {
    const sized = { poster_url: '/api/poster/9?w=360', small_poster_url: '/api/poster/9?w=100' };
    const strip = { items: [{ key: 'a', title: 'Dune', state: 'downloading', percent: 40, mine: true, ref: 'tmdb-movie-1', ...sized }] };
    const answer = { hero: item('1', 'downloading', { mine: true, ...sized }), queue: [
      item('5', 'searching', { mine: true, abandon_visible: true, title_ref: null, small_poster_url: '/api/watch/img/tmdb/w185/5.jpg' }),
      item('6', 'queued', { mine: true }),
    ], upcoming: [], outage: '' };
    // Its first asking fails, so the pill's word stands in until the next one is answered.
    let down = true;
    const p = page({ strip, answers: { '/api/downloads': () => (down ? new Error('down') : answer), '/api/downloads/coming-up': { items: [] } }, abandon: true });
    p.open(true);
    const posters = () => p.groups().flatMap((g) => g.rows.map((r) => r.poster));
    await settle();
    const before = posters();
    down = false;
    p.tick();
    await settle();
    return { before, after: posters(), abandon: p.list.querySelector('[data-act="abandon"]').getAttribute('data-poster') };
  },
  async tryAgain() {
    // Once the press is taken the next answer is slow, so the row says what the page itself knows.
    let tried = false;
    const answers = { '/api/downloads': () => (tried ? new Promise(() => {}) : PAGE), '/api/downloads/coming-up': { items: [] } };
    const p = page({ answers, abandon: true });
    const post = p.win.MM.api.post;
    p.win.MM.api.post = (url, body) => { tried = true; return post(url, body); };
    p.open(true);
    await settle();
    const again = () => p.list.querySelector('[data-act="again"]');
    click(p.doc, p.list.querySelector('[data-act="abandon"]'));
    click(p.doc, again());
    // Safari moves the focus to the panel as a button is pressed, unless the press is held off it.
    const held = p.fire(again(), 'mousedown', { target: again() }).defaultPrevented;
    const asked = { posted: p.posted.slice(), label: again().getAttribute('aria-label'), focused: p.doc.activeElement === again(), held };
    click(p.doc, again());
    await settle();
    const row = p.groups().find((g) => g.head.startsWith('Needs attention')).rows[0];
    const focused = p.doc.activeElement.getAttribute('class');
    return { asked, posted: p.posted, toasts: p.toasts, row, focused };
  },
  // The engine's row says it is looking while the press is on its way, shows a refusal and
  // offers the button again; a title searched for says how its try for another copy stands.
  async engineTryAgain() {
    const stuck = item('engine:t1', 'needs_attention', { asked_by: [], stopped: 'Waits for you' });
    const looked = item('engine:search-movie-2', 'searching', { asked_by: [], other_copy: 'looking' });
    const none = item('engine:search-movie-3', 'searching', { asked_by: [], other_copy: 'No other copy found yet' });
    const kept = item('engine:replace-movie-4', 'searching', { asked_by: [], other_copy: 'No other copy found yet', other_copy_hint: 'The file you have is kept' });
    const answers = { '/api/downloads': { hero: null, queue: [stuck, looked, none, kept], upcoming: [], outage: '' }, '/api/downloads/coming-up': { items: [] } };
    const p = page({ answers });
    let refuse;
    p.win.MM.api.post = (url, body) => { p.posted.push([url, body]); return new Promise((_, r) => { refuse = r; }); };
    p.open(true);
    await settle();
    const row = () => p.groups().find((g) => g.head.startsWith('Needs attention')).rows[0];
    const again = () => p.list.querySelector('[data-act="again"]');
    click(p.doc, again());
    click(p.doc, again());
    const sent = row();
    refuse(new Error('no'));
    await settle();
    const waiting = p.groups().find((g) => g.head.startsWith('Waiting')).rows.map((r) => [r.line, r.hint]);
    return { sent, refused: row(), toasts: p.toasts, waiting };
  },
  // A try for another copy that is over stands apart from what waits, until it is cleared.
  async finished() {
    const waits = item('6', 'queued', { mine: false, asked_by: [] });
    const over = item('engine:replace-movie-4', 'searching', { asked_by: [], finished: true, other_copy: 'No better copy was found', other_copy_hint: 'The file you have stays' });
    let queue = [waits, over];
    const p = page({ answers: { '/api/downloads': () => ({ hero: null, queue, upcoming: [], outage: '' }), '/api/downloads/coming-up': { items: [] } } });
    p.win.MM.api.post = (url, body) => { p.posted.push([url, body]); queue = [waits]; return Promise.resolve({}); };
    p.open(true);
    await settle();
    const groups = p.groups();
    click(p.doc, p.list.querySelector('[data-act="clear"]'));
    await settle();
    return { groups, posted: p.posted, after: p.groups().map((g) => g.head) };
  },
  // A failed download kept for its video stands apart from what needs attention, with Remove alone.
  async kept() {
    const waits = item('6', 'queued', { mine: false, asked_by: [] });
    let kept = [item('engine:t1', 'needs_attention', { kept: true, attention: 'mediaman couldn’t place the video', stopped: 'Removing it deletes the video' })];
    const p = page({ answers: { '/api/downloads': () => ({ hero: null, queue: [waits], kept, upcoming: [], outage: '' }), '/api/downloads/coming-up': { items: [] } } });
    p.win.MM.api.post = (url, body) => { p.posted.push([url, body]); kept = []; return Promise.resolve({ ok: true }); };
    p.open(true);
    await settle();
    const groups = p.groups();
    click(p.doc, p.list.querySelector('[data-act="again"]'));
    click(p.doc, p.list.querySelector('[data-act="again"]'));
    await settle();
    return { groups, posted: p.posted, toasts: p.toasts, after: p.groups().map((g) => g.head) };
  },
  // The page's own mark outlasts an answer asked for before the press, but not the next one.
  async tryAgainNotTaken() {
    let held = null;
    const answers = { '/api/downloads': () => (held ? held.promise : PAGE), '/api/downloads/coming-up': { items: [] } };
    const p = page({ answers });
    p.open(true);
    await settle();
    const stuck = () => p.groups().find((g) => g.head.startsWith('Needs attention')).rows[0];
    let resolve;
    held = { promise: new Promise((r) => { resolve = r; }) };
    p.tick();
    const again = () => p.list.querySelector('[data-act="again"]');
    click(p.doc, again());
    click(p.doc, again());
    await settle();
    const marked = stuck();
    held = null;
    resolve(PAGE);
    await settle();
    const olderAnswer = stuck();
    p.tick();
    await settle();
    return { marked, olderAnswer, nextAnswer: stuck() };
  },
  // A Try again that is asked about is let go by Escape, without closing the panel, or by a press elsewhere.
  async tryAgainLetGo() {
    const p = page({ answers: { '/api/downloads': PAGE, '/api/downloads/coming-up': { items: [] } } });
    p.open(true);
    await settle();
    const again = () => p.list.querySelector('[data-act="again"]');
    const label = () => again().getAttribute('aria-label');
    click(p.doc, again());
    const escape = p.fire(p.win, 'keydown', { key: 'Escape' });
    const afterEscape = { label: label(), taken: escape.defaultPrevented, focused: p.doc.activeElement === again() };
    const idleEscape = p.fire(p.win, 'keydown', { key: 'Escape' }).defaultPrevented;
    click(p.doc, again());
    p.fire(p.doc, 'pointerdown', { target: p.list });
    return { afterEscape, idleEscape, afterPress: label(), posted: p.posted };
  },
  // An item that needs attention is never offered Abandon, which stops a search.
  async attentionAbandon() {
    const answer = { hero: null, queue: [item('7', 'needs_attention', { attention: 'Import failed', abandon_visible: true, arr_id: 3 })], upcoming: [], outage: '' };
    const p = page({ answers: { '/api/downloads': answer, '/api/downloads/coming-up': { items: [] } }, abandon: true });
    p.open(true);
    await settle();
    return p.groups()[0].rows[0].acts;
  },
  // One held for want of room, waited for or not, may be swapped for another copy or stopped.
  async heldForRoom() {
    const held = (id, state, extra) => item(id, state, { held_for_room: true, mine: true, asked_by: [], stopped: '', ...extra });
    const answer = { hero: null, queue: [
      held('7', 'needs_attention', { attention: 'There’s no room on the disk for it', stopped: 'It’s added by itself once there is room' }),
      held('8', 'almost_ready', { space: 'waiting' }),
    ], upcoming: [], outage: '' };
    const read = async (admin) => {
      const p = page({ answers: { '/api/downloads': answer, '/api/downloads/coming-up': { items: [] } }, abandon: true });
      p.open(admin);
      await settle();
      return p.groups().flatMap((g) => g.rows).map((r) => ({ line: r.line, hint: r.hint, acts: r.acts }));
    };
    return { admin: await read(true), viewer: await read(false) };
  },
  // While the tab is hidden the panel stops asking; shown again, it asks at once.
  async hidden() {
    const p = page({ answers: { '/api/downloads': PAGE, '/api/downloads/coming-up': { items: [] } } });
    p.open(true);
    await settle();
    const open = { asks: p.asked.filter((u) => u === '/api/downloads').length, pending: p.pending() };
    p.doc.hidden = true;
    p.fire(p.doc, 'visibilitychange');
    const hiding = p.pending();
    p.tick();
    await settle();
    const whileHidden = p.asked.filter((u) => u === '/api/downloads').length;
    p.doc.hidden = false;
    p.fire(p.doc, 'visibilitychange');
    await settle();
    return { open, hiding, whileHidden, shown: p.asked.filter((u) => u === '/api/downloads').length, pending: p.pending() };
  },
  // An answer that comes in while the tab is hidden asks for no other.
  async hiddenAnswer() {
    const p = page({ answers: { '/api/downloads': PAGE, '/api/downloads/coming-up': { items: [] } } });
    p.doc.hidden = true;
    p.open(true);
    await settle();
    return p.pending();
  },
  // Downloads the panel cannot vouch for: its own asking failed, or a service did not answer.
  async unknown() {
    const out = {};
    for (const [name, answer] of [['failed', new Error('down')], ['outage', { hero: null, queue: [], upcoming: [], outage: 'Radarr can’t be reached' }]]) {
      const p = page({ answers: { '/api/downloads': answer, '/api/downloads/coming-up': { items: [] } } });
      p.open(true);
      await settle();
      out[name] = p.words();
    }
    return out;
  },
  // The same failure on the first asking and on a later poll, for an admin and a viewer.
  async failureByRole() {
    const out = {};
    for (const admin of [true, false]) {
      let down = true;
      const p = page({ answers: { '/api/downloads': () => (down ? new Error('down') : { hero: null, queue: [], upcoming: [], outage: '' }), '/api/downloads/coming-up': { items: [] } } });
      p.open(admin);
      await settle();
      const first = p.words();
      down = false;
      p.tick();
      await settle();
      down = true;
      p.tick();
      await settle();
      out[admin ? 'admin' : 'viewer'] = { first, later: p.words() };
    }
    return out;
  },
  // Done downloads the pill says are ready, beside the panel's own answer, which lists none.
  async ready() {
    const strip = { items: [
      { key: 'r1', title: 'Glass Harbour', state: 'ready', playable: true, line: '', mine: true, ref: 'tmdb-movie-7', href: '/watch/movie/7', poster_url: '/api/poster/7' },
      { key: 'r2', title: 'Low Tide', state: 'ready', playable: false, line: 'In your library soon', mine: true, ref: 'tmdb-movie-8', href: '/watch/movie/8' },
      { key: 'r3', title: 'Theirs', state: 'ready', playable: true, line: '', mine: false, ref: 'tmdb-movie-9', href: '/watch/movie/9' },
      { key: 'r4', title: 'Elsewhere', state: 'ready', playable: true, line: '', mine: true, ref: 'tmdb-movie-6', href: '//evil.test/x' },
      { key: 'r5', title: 'Quiet Show', state: 'ready', playable: true, kind: 'show', line: '', mine: true, ref: 'tmdb-tv-5', href: '/watch/show/5' },
    ] };
    const out = {};
    for (const admin of [true, false]) {
      const p = page({ strip, answers: { '/api/downloads': { hero: null, queue: [], upcoming: [], outage: '' }, '/api/downloads/coming-up': { items: [] } } });
      p.open(admin);
      await settle();
      out[admin ? 'admin' : 'viewer'] = { groups: p.groups(), words: p.words() };
    }
    return out;
  },
  // The pill hears of a ready title after the panel's own answer is drawn: it is drawn then.
  async readyLater() {
    const p = page({ answers: { '/api/downloads': { hero: null, queue: [], upcoming: [], outage: '' }, '/api/downloads/coming-up': { items: [] } } });
    p.open(true);
    await settle();
    p.hear({ items: [{ key: 'r1', title: 'Glass Harbour', state: 'ready', mine: true, ref: 'tmdb-movie-7', href: '/watch/movie/7' }] });
    return p.groups().map((g) => g.head);
  },
  // A poll that fails after good answers: the panel says it cannot check, and keeps what it last knew.
  async laterFailure() {
    const out = {};
    for (const [name, first] of [['empty', { hero: null, queue: [], upcoming: [], outage: '' }], ['listed', PAGE]]) {
      let down = false;
      const p = page({ answers: { '/api/downloads': () => (down ? new Error('down') : first), '/api/downloads/coming-up': { items: [] } } });
      p.open(true);
      await settle();
      down = true;
      p.tick();
      await settle();
      out[name] = { words: p.words(), heads: p.groups().map((g) => g.head) };
    }
    return out;
  },
  // Shut, the panel reads its answers ahead as the pill hears of downloads, and opens drawn from them.
  async ahead() {
    const strip = { items: [{ key: 'a', title: 'T5', state: 'searching', mine: false }] };
    const answer = { hero: null, queue: [item('5', 'searching', { mine: false, asked_by: ['sam'], abandon_visible: true, search_hint: 'Searched 20× · next attempt in ~5h' })], upcoming: [], outage: '' };
    const answers = { '/api/downloads': answer, '/api/downloads/coming-up': COMING };
    const p = page({ strip, nav: true, abandon: true, answers });
    const asked = () => p.asked.splice(0);
    p.hear(strip);
    await settle();
    const first = asked();
    p.hear(strip);
    await settle();
    const same = asked();
    p.hear({ items: [{ key: 'a', title: 'T5', state: 'downloading', percent: 3, mine: false }] });
    await settle();
    const changed = asked();
    p.hear(strip);
    await settle();
    asked();
    // Its own asking is never answered: what it is drawn from is what was read ahead.
    delete answers['/api/downloads'];
    delete answers['/api/downloads/coming-up'];
    p.open(true);
    const opened = p.groups();
    asked();
    p.hear({ items: [] });
    await settle();
    return { first, same, changed, opened, whileOpen: asked() };
  },
  // Shut: a held answer older than a minute is read again on the pill's next word, and one read
  // a while ago is read again as the pointer comes to the pill; a failed read waits a while.
  async aheadAgain() {
    const strip = { items: [{ key: 'a', title: 'T5', state: 'searching', mine: false }] };
    let down = false;
    const answers = { '/api/downloads': () => (down ? new Error('down') : { hero: null, queue: [], upcoming: [], outage: '' }), '/api/downloads/coming-up': COMING };
    const p = page({ strip, nav: true, answers });
    p.doc.body.appendChild(build(p.doc, ['button', { class: 'dl-chip', id: 'chip' }]));
    const chip = p.doc.getElementById('chip');
    const reads = () => p.asked.splice(0).filter((u) => u === '/api/downloads').length;
    p.hear(strip);
    await settle();
    reads();
    p.later(30000);
    p.hear(strip);
    await settle();
    const fresh = reads();
    p.later(31000);
    p.hear(strip);
    await settle();
    const stale = reads();
    p.later(1000);
    p.fire(p.doc, 'pointerover', { target: chip });
    await settle();
    const hoveredSoon = reads();
    p.later(5000);
    p.fire(p.doc, 'pointerover', { target: chip });
    await settle();
    const hovered = reads();
    p.later(5000);
    p.fire(p.doc, 'focusin', { target: chip });
    await settle();
    const focused = reads();
    down = true;
    p.later(61000);
    p.hear(strip);
    await settle();
    const failed = reads();
    p.hear(strip);
    p.later(1000);
    p.hear(strip);
    await settle();
    const soonAfter = reads();
    p.later(60000);
    p.hear(strip);
    await settle();
    const muchLater = reads();
    return { fresh, stale, hoveredSoon, hovered, focused, failed, soonAfter, muchLater };
  },
  async outage() {
    const p = page({ answers: { '/api/downloads': { hero: null, queue: [], upcoming: [], outage: 'Downloads aren’t available right now' } } });
    p.open(true);
    await settle();
    return p.list.querySelector('.dl-pop__note').textContent;
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)));
