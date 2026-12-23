// Runs an admin's list of a title's page and its sheet (js/title/manage.js, sheet.js) with the real
// confirm, password prompt and admin actions, over fake_dom.js and a made-up server and page, and prints
// one scenario's outcome as JSON. Usage: node title_manage_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const { Node, makeDocument, click, fire, settle } = require('./fake_dom.js');

Node.prototype.removeChild = function (c) { c.remove(); return c; };
Node.prototype.scrollIntoView = function () {};
Node.prototype.replaceChildren = function (...cs) { this.textContent = ''; this.append(...cs); };

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const FIXTURES = JSON.parse(fs.readFileSync(path.join(__dirname, 'title_fixtures.json'), 'utf8'));
const NOW = Date.parse('2026-12-22T15:00:00Z');
const copy = (x) => JSON.parse(JSON.stringify(x));

const FOREVER = { action: 'protected_forever', execute_at: null, kept_at: '2026-12-01T10:00:00+00:00', days: null, label: 'Kept forever' };
const TWENTY_DAYS = { action: 'snoozed', execute_at: '2027-01-11T10:00:00+00:00', kept_at: '2026-12-12T10:00:00+00:00', days: 20, label: 'Kept for 20 more days' };
const season = (number, keep) => ({ number, wanted: true, id: String(4400 + number), bytes: number * 10 * 1073741824, keep: keep || null });

/* Harbour Lights with seasons 1 to 4, the last one kept. */
function showFacts(seasons) {
  const f = copy(FIXTURES.card);
  delete f.ok;
  f.engine.seasons = seasons || [season(1), season(2), season(3), season(4, FOREVER)];
  return f;
}
function filmFacts() {
  const f = showFacts([]);
  f.size = '9.0 GB';
  f.size_bytes = 9 * 1073741824;
  f.actions = {
    keep_wrapper: { id: '501', is_tv: false, show_rk: '', has_rk: false, show_title: 'Quarry', keep: null, seasons: null, has_keeps: false },
    delete: { kind: 'movie', id: '501', title: 'Quarry' },
  };
  f.engine.files = 1;
  return f;
}

/* Asked for, and not in the library: no scan knows it. */
function filmToCome() {
  const f = filmFacts();
  Object.assign(f, { size: null, size_bytes: null, keep: null, cleanup: null, actions: {} });
  f.engine.files = 0;
  return f;
}

function load(state, facts) {
  const doc = makeDocument();
  let at = 1000;
  const timers = [];
  const calls = [];
  const replies = {}; // "POST /url": a list of [status, body], the last one kept, or a function giving one
  // What is said: the messages, then why a delete was refused, written under where it was pressed.
  const toasts = () => doc.querySelectorAll('.ui-toast').filter((t) => !t.classList.contains('is-leaving')).map((t) => (t.querySelector('.ui-toast__msg') || t).textContent)
    .concat([...new Set(doc.querySelectorAll('.adm-why').map((n) => n.textContent))]);
  const page = {
    refreshed: 0, d: copy(FIXTURES.titles[state].d), n: copy(FIXTURES.titles[state].now), f: facts,
    ref() { return this.d.ref; }, data() { return this.d; }, now() { return this.n; }, facts() { return this.f; },
    changed() { ctx.MM.title.manage.draw(host); ctx.MM.title.sheet.render(); },
    refresh() { this.refreshed += 1; },
    opened: 1, visit() { return this.opened; }, // null once the title is closed
  };
  const win = {
    document: doc, innerWidth: 1440, innerHeight: 900, listeners: {},
    addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }, removeEventListener() {},
    history: { state: null, pushState() {}, go() {} },
    matchMedia: () => ({ matches: false }), getComputedStyle: () => ({ visibility: 'visible', transitionDuration: '0s', transitionDelay: '0s', getPropertyValue: () => '' }),
    location: { pathname: '/show/harbour-lights-1234', origin: 'http://t', href: 'http://t/' },
    performance: { now: () => at }, requestAnimationFrame: (fn) => ctx.setTimeout(fn, 16),
    setTimeout: (fn, ms) => { timers.push({ fn, due: at + (ms || 0) }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].fn = null; },
    CustomEvent: class { constructor(type, o) { this.type = type; Object.assign(this, o); } },
    navigator: { platform: 'Linux' },
    fetch: (url, opts) => {
      const name = opts.method + ' ' + url;
      calls.push([name, opts.body ? (opts.body[0] === '{' ? JSON.parse(opts.body) : opts.body) : null]);
      // The title's facts read anew are those the page holds, unless a scenario says otherwise.
      const facts = name === 'GET /api/watch/admin/title/' + encodeURIComponent(page.d.ref) && page.f;
      const list = replies[name] || [[200, facts || { ok: true }]];
      // A reply may be a promise of one, for a server that is slow.
      return Promise.resolve(list.length > 1 ? list.shift() : list[0]).then(([status, body]) => {
        if (!status) return Promise.reject(new TypeError('gone'));
        return { ok: status < 400, status, json: () => Promise.resolve(copy(body)) };
      });
    },
  };
  win.window = win;
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  class Clock extends Date { constructor(...a) { if (a.length) super(...a); else super(NOW); } static now() { return NOW; } }
  const ctx = win;
  win.MMWatch = { core: { el: null, toArray: (l) => Array.from(l), byId: (id) => doc.getElementById(id), fadeIn() {}, reduceMotion: () => false } };
  const names = ['window', 'document', 'innerWidth', 'innerHeight', 'performance', 'requestAnimationFrame', 'setTimeout', 'clearTimeout', 'CustomEvent', 'navigator', 'fetch', 'getComputedStyle', 'location', 'Date', 'UIFeedback'];
  const run = (f) => new Function(...names, 'MM', fs.readFileSync(path.join(JS, f), 'utf8'))(...names.map((n) => (n === 'Date' ? Clock : win[n])), win.MM);
  run('core/dom.js');
  win.MMWatch.core.el = win.MM.dom.el;
  require('./fake_reach')(Object.assign(Object.create(win), { window: win, setTimeout: win.setTimeout }));
  ['core/api.js', 'core/modal.js', 'modal-a11y.js', 'ui-feedback.js', 'core/reauth.js', 'watch/core.js', 'watch/admin.js'].forEach(run);
  const late = [];
  win.MM.later = (message, what, undo) => new Promise((resolve) => { late.push({ message, what, undo, resolve }); });
  win.MM.title = { page };
  doc.body.appendChild(win.MM.dom.el('h2', '', 'Harbour Lights', { id: 'ttl-title', tabindex: '-1' }));
  const host = doc.body.appendChild(doc.createElement('aside'));
  ['title/sheet.js', 'title/manage.js'].forEach(run);
  win.MM.title.manage.draw(host);

  const p = {
    doc, page, host, calls, replies, toasts, late, win,
    writes: () => calls.filter((c) => !c[0].startsWith('GET')),
    // Lets *ms* go by, and what was due in it happen.
    async wait(ms) {
      await settle();
      at += ms;
      for (const t of timers.slice()) if (t.fn && t.due <= at) { const fn = t.fn; t.fn = null; fn(); }
      await settle();
    },
    row: (key, scope) => (scope || host).querySelector('[data-k="' + key + '"]'),
    sheet: () => doc.querySelector('#title-sheet'),
    async press(node) { node.focus(); click(doc, node); await p.wait(400); },
    async key(key) { fire(doc, doc.activeElement, 'keydown', { key }); await p.wait(400); },
    async tick(key) {
      const box = p.row(key, p.sheet());
      box.checked = !box.hasAttribute('checked');
      fire(doc, box, 'change');
      await settle();
    },
    confirm: () => doc.querySelectorAll('.ui-confirm-overlay').filter((o) => !o.classList.contains('is-leaving'))[0] || null,
    question: () => { const c = p.confirm(); return c && [c.querySelector('.ui-confirm-title').textContent, c.querySelector('.ui-confirm-body').textContent]; },
    async answer(yes) { await p.press(p.confirm().querySelectorAll('button')[yes ? 1 : 0]); },
    password: () => doc.querySelector('.reauth-backdrop:not(.is-closing)'),
    focus: () => doc.activeElement.getAttribute('data-k') || doc.activeElement.id || doc.activeElement.textContent || doc.activeElement.tagName,
  };
  return p;
}

const DEL = (id) => 'POST /api/media/' + id + '/delete';
const show = (seasons) => load('ttl_here_show', showFacts(seasons));
const film = () => load('ttl_here', filmFacts());

/* The delete view with seasons 1 and 3 ticked, and Delete pressed. */
async function twoAsked(p) {
  await p.press(p.row('delete'));
  await p.tick('season-4401');
  await p.tick('season-4403');
  await p.press(p.row('go', p.sheet()));
}

const scenarios = {
  async deleteSome() {
    const p = show();
    p.replies[DEL('4401')] = [[200, { ok: true, message: '2 seasons of Harbour Lights deleted' }]];
    await p.press(p.row('delete'));
    const kept = p.row('season-4404', p.sheet());
    await p.tick('all');
    const all = p.doc.querySelectorAll('.tk input').filter((b) => b.hasAttribute('checked')).map((b) => b.getAttribute('data-k'));
    await p.tick('season-4402');
    const go = p.row('go', p.sheet()).textContent;
    await p.press(p.row('go', p.sheet()));
    const question = p.question();
    const focus = p.focus();
    const before = p.writes().length;
    await p.answer(true);
    return { kept: kept.hasAttribute('disabled'), all, go, question, focus, before, sent: p.writes(), toasts: p.toasts(), open: !!p.sheet(), refreshed: p.page.refreshed };
  },
  async sizes() {
    const size = show().win.MMWatch.admin.sizeOf;
    const MB = 1048576;
    return [350 * MB, 1023.9 * MB, 2.63 * 1024 * MB, 26 * 1024 * MB, 124.4 * 1024 * MB, 1300 * 1024 * MB].map((n) => [size(n), size(n, true)]);
  },
  async everyOneNamed() {
    const p = show();
    const out = [];
    for (const numbers of [[0], [0, 1, 2], [4, 1, 2, 3, 0], [9, 1, 2, 3, 5]]) {
      p.page.f = showFacts([0, 1, 2, 3, 4, 5, 9].map((n) => season(n)));
      p.win.MMWatch.admin.deleteSeasons('1234', 'Harbour Lights', numbers.map((n) => ({ id: String(4400 + n), number: n })), p.row('delete'));
      await p.wait(400);
      out.push(p.question()[0]);
      await p.answer(false);
    }
    return { out, sent: p.writes() };
  },
  async doublePress() {
    const p = show();
    await p.press(p.row('delete'));
    await p.tick('season-4401');
    const go = p.row('go', p.sheet());
    click(p.doc, go);
    click(p.doc, go);
    await p.wait(100);
    const asked = p.doc.querySelectorAll('.ui-confirm-overlay').length;
    const yes = p.confirm().querySelectorAll('button')[1];
    click(p.doc, yes, { detail: 1 });
    await p.wait(100);
    const early = p.writes().length;
    await p.wait(200);
    click(p.doc, yes);
    click(p.doc, yes);
    await p.wait(10);
    return { asked, early, sent: p.writes().length };
  },
  /* A row pressed twice over: what its view brings under the finger is not chosen, and a moment later is. */
  async twiceOnARow() {
    const p = show();
    p.replies['GET /api/show/1234/seasons'] = [[200, { show_kept: null, seasons: [{ id: '4401', season_number: 1, kept: false, keep: null }] }]];
    const thirty = () => p.row('pick-30', p.sheet());
    click(p.doc, p.row('keep'));
    await p.wait(200);
    click(p.doc, thirty(), { detail: 1 });
    await p.wait(300);
    const early = p.writes().length;
    click(p.doc, thirty(), { detail: 1 });
    await p.wait(10);
    return { early, sent: p.writes().length };
  },
  async cancel() {
    const p = show();
    await twoAsked(p);
    await p.answer(false);
    return { sent: p.writes(), open: !!p.sheet(), focus: p.focus(), go: p.row('go', p.sheet()).textContent };
  },
  async password() {
    const out = {};
    for (const typed of [true, false]) {
      const p = show();
      p.replies[DEL('4401')] = [[403, { ok: false, error: 'reauth_required', reauth_required: true }], [200, { ok: true, message: 'Gone' }]];
      await twoAsked(p);
      await p.answer(true);
      const box = p.password();
      if (typed) box.querySelector('input').value = 'made-up';
      await p.press(box.querySelectorAll('button')[typed ? 1 : 0]);
      out[typed ? 'typed' : 'cancelled'] = { deletes: p.writes().filter((c) => c[0] === DEL('4401')).map((c) => c[1]), toasts: p.toasts(), focus: p.focus() };
    }
    return out;
  },
  async playing() {
    const out = {};
    for (const yes of [true, false]) {
      const p = show();
      p.replies[DEL('4401')] = [[409, { ok: false, error: 'playing', playing: true, message: 'Harbour Lights is playing now. Delete it anyway?' }], [200, { ok: true, message: 'Gone' }]];
      await twoAsked(p);
      await p.answer(true);
      const question = p.question();
      const focus = p.focus();
      await p.answer(yes);
      out[yes ? 'yes' : 'no'] = { question, focus, sent: p.writes().map((c) => c[1]), toasts: p.toasts() };
    }
    return out;
  },
  async halfway() {
    const p = show();
    p.replies[DEL('4401')] = [[409, { ok: false, error: 'delete_unconfirmed', message: 'Season 3: Nothing was deleted; 1 file is still on disk: b.mkv (Permission denied). Press Delete again.', deleted: ['4401'] }]];
    await twoAsked(p);
    await p.answer(true);
    return { toasts: p.toasts(), refreshed: p.page.refreshed, open: !!p.sheet(), sent: p.writes().length };
  },
  /* What is refused of one season from its own row, of two, and of a film; and what was gone already. */
  async refused() {
    const out = {};
    const no = (error, message) => [[409, { ok: false, error, message }]];
    const one = (p) => p.win.MMWatch.admin.deleteSeasons('1234', 'Harbour Lights', [{ id: '4401', number: 1 }], p.row('delete'));
    for (const [name, reply] of [['season', no('delete_unconfirmed', '1 of 2 files were deleted; 1 file is still on disk: b.mkv. Press Delete again.')], ['gone', no('already_deleted', 'It is already deleted.')]]) {
      const p = show();
      p.replies[DEL('4401')] = reply;
      const answered = one(p);
      await p.wait(400);
      await p.answer(true);
      out[name] = { answer: await answered, toasts: p.toasts(), refreshed: p.page.refreshed };
      const two = show();
      two.replies[DEL('4401')] = reply;
      await twoAsked(two);
      await two.answer(true);
      out[name + 'OfTwo'] = { toasts: two.toasts(), refreshed: two.page.refreshed };
      const f = film();
      f.replies[DEL('501')] = reply;
      await f.press(f.row('delete'));
      await f.answer(true);
      out[name + 'Film'] = { toasts: f.toasts(), refreshed: f.page.refreshed };
    }
    return out;
  },
  /* All of it, and all but a season that is kept. */
  async wholeShow() {
    const out = [];
    for (const seasons of [[season(1), season(2)], [season(1), season(2), season(3, FOREVER)]]) {
      const p = show(seasons);
      await p.press(p.row('delete'));
      await p.tick('all');
      await p.press(p.row('go', p.sheet()));
      await p.answer(true);
      out.push(p.writes().map(([, body]) => [body.seasons, body.whole_show]));
    }
    return out;
  },
  /* What the question says of what stays and what is fetched no more, from what the server answers
     as it is asked: *more* the seasons with more to come, *stays* those it would follow on. */
  async stopsFetching() {
    const facts = ({ more = [], stays = [], announced = false, arrived = false }) => {
      const third = announced ? [{ ...season(3), id: null, bytes: null }] : arrived ? [season(3)] : [];
      const f = showFacts([season(1), season(2)].concat(third));
      f.engine.seasons.forEach((s) => { s.more = more.includes(s.number); });
      if (stays) f.engine.stays = stays;
      else delete f.engine.stays;
      return f;
    };
    const set = ({ follows = false, drawn, answer, ...how }) => {
      const p = show();
      p.page.f = facts(how);
      p.page.n.follows = follows;
      // What the server says as the question is asked, where the page holds something older.
      if (answer) p.replies['GET /api/watch/admin/title/' + encodeURIComponent(p.page.d.ref)] = answer;
      return p;
    };
    const asked = async (how, key = 'all') => {
      const p = set(how);
      await p.press(p.row('delete'));
      await p.tick(key);
      const label = p.row('go', p.sheet()).textContent;
      await p.press(p.row('go', p.sheet()));
      const question = p.question()[1];
      await p.answer(true);
      return { label, question, sent: p.writes().map(([, body]) => body.whole_show || false), told: p.writes().map(([, body]) => body.ends_following || false) };
    };
    /* The server refuses the first yes: season 3 was asked for while the question stood. */
    const since = set({ follows: true });
    since.replies['GET /api/watch/admin/title/' + encodeURIComponent(since.page.d.ref)] = [[200, facts({})], [200, facts({ stays: [3] })]];
    since.replies[DEL('4401')] = [[409, { ok: false, error: 'plan_changed', message: 'Changed' }], [200, { ok: true, message: 'Gone' }]];
    since.replies['GET /api/show/1234/seasons'] = [[200, { show_kept: null, seasons: [1, 2].map((n) => ({ id: String(4400 + n), season_number: n, kept: false, file_size_bytes: season(n).bytes })) }]];
    await since.press(since.row('delete'));
    await since.tick('all');
    await since.press(since.row('go', since.sheet()));
    const first = since.question()[1];
    await since.answer(true);
    const again = since.question()[1];
    await since.answer(true);
    // As the season's own Delete in the list of episodes asks.
    const list = set({ more: [2] });
    list.win.MMWatch.admin.deleteSeasons('1234', 'Harbour Lights', [{ id: '4402', number: 2 }], list.row('delete'));
    await list.wait(400);
    return {
      followed: await asked({ follows: true }),
      notFollowed: await asked({}),
      airingAll: await asked({ more: [2] }),
      airingOne: await asked({ follows: true, more: [2] }, 'season-4402'),
      finishedOne: await asked({ follows: true, more: [2] }, 'season-4401'),
      announced: await asked({ announced: true, more: [3] }),
      staysSinceDrawn: await asked({ follows: true, answer: [[200, facts({ stays: [3] })]] }),
      cannotSay: await asked({ follows: true, stays: null }),
      unanswered: await asked({ follows: true, answer: [[500, { ok: false }]] }),
      arrivedSinceDrawn: await asked({ follows: true, answer: [[200, facts({ arrived: true })]] }),
      askedSince: { first, again, told: since.writes().map(([, body]) => body.ends_following || false) },
      list: list.question()[1],
    };
  },
  /* All that is here ticked, with a season downloading, one looked for and one only announced. */
  async stillComing() {
    const p = show([season(1), season(2)]);
    p.page.f.engine.stays = [3, 4];
    p.page.n.follows = true;
    await p.press(p.row('delete'));
    const all = p.sheet().querySelector('.tk--all').textContent;
    await p.tick('all');
    const go = p.row('go', p.sheet()).textContent;
    await p.press(p.row('go', p.sheet()));
    const question = p.question()[1];
    await p.answer(true);
    return { all, go, question, sent: p.writes().map(([, body]) => body.whole_show) };
  },
  /* The server is slow to say what it holds: meanwhile Delete is pressed again, and then the title
     is closed, another is opened, the sheet is shut, or nothing happens. */
  async slowAsk() {
    const out = {};
    const then = {
      stays: () => {},
      closed: (p) => { p.page.opened = null; },
      another: (p) => { p.page.opened = 2; },
      sheetShut: (p) => p.win.MM.title.sheet.close(),
    };
    for (const [name, happens] of Object.entries(then)) {
      const p = show();
      const facts = 'GET /api/watch/admin/title/' + encodeURIComponent(p.page.d.ref);
      let answer;
      p.replies[facts] = [new Promise((resolve) => { answer = resolve; })];
      await twoAsked(p);
      const go = p.row('go', p.sheet());
      const busy = [go.textContent, go.getAttribute('aria-busy'), go.getAttribute('aria-disabled')];
      await p.press(go);
      // Another way in to the same delete.
      p.win.MMWatch.admin.deleteSeasons('1234', 'Harbour Lights', [{ id: '4401', number: 1 }], p.row('delete'));
      await p.wait(10);
      const asked = p.calls.filter((c) => c[0] === facts).length;
      const toasts = p.toasts();
      happens(p);
      answer([200, p.page.f]);
      await p.wait(400);
      const after = p.sheet() && !p.sheet().classList.contains('is-leaving') && p.row('go', p.sheet());
      out[name] = { busy, asked, toasts, question: !!p.confirm(), after: after ? after.textContent : null, sent: p.writes() };
    }
    return out;
  },
  /* The sheet is shut while the server is asked, opened again and pressed, the first answer still out. */
  async askedAnew() {
    const p = show();
    const facts = 'GET /api/watch/admin/title/' + encodeURIComponent(p.page.d.ref);
    let answer;
    p.replies[facts] = [new Promise((resolve) => { answer = resolve; })];
    await twoAsked(p);
    p.win.MM.title.sheet.close();
    await p.wait(400);
    await twoAsked(p);
    const busy = p.row('go', p.sheet()).textContent;
    answer([200, p.page.f]);
    await p.wait(400);
    return { busy, asked: p.calls.filter((c) => c[0] === facts).length, questions: p.doc.querySelectorAll('.ui-confirm-overlay').length };
  },
  /* A season's own Delete is pressed and the server is slow: meanwhile the sheet asks for it, and the
     season list of the library grid; then the title is left and opened again, and it is pressed anew. */
  async heldElsewhere() {
    const p = show();
    const facts = 'GET /api/watch/admin/title/' + encodeURIComponent(p.page.d.ref);
    let answer;
    p.replies[facts] = [new Promise((resolve) => { answer = resolve; })];
    const del = () => p.win.MMWatch.admin.deleteSeasons('1234', 'Harbour Lights', [{ id: '4401', number: 1 }], p.row('delete'));
    const asks = () => p.calls.filter((c) => c[0] === facts).length;
    del();
    await p.wait(10);
    await twoAsked(p);
    const sheet = { toasts: p.toasts(), go: p.row('go', p.sheet()).textContent, asked: asks() };
    p.win.MM.title.sheet.close();
    await p.wait(400);
    p.doc.querySelectorAll('.ui-toast').forEach((t) => t.remove());
    p.win.MMWatch.admin.confirmDelete('4401', 'Harbour Lights', { kind: 'season' });
    await p.wait(10);
    const grid = { toasts: p.toasts(), question: !!p.confirm() };
    p.page.opened = 2;
    del();
    await p.wait(10);
    const again = asks();
    answer([200, p.page.f]);
    await p.wait(400);
    return { sheet, grid, again, questions: p.doc.querySelectorAll('.ui-confirm-overlay').length };
  },
  /* Seasons changed under the question, and the title is closed while they are asked about again. */
  async seasonsChangedOnceClosed() {
    const p = show();
    p.replies[DEL('4401')] = [[409, { ok: false, error: 'plan_changed', message: 'Changed' }]];
    p.replies['GET /api/show/1234/seasons'] = [[200, { show_title: 'Harbour Lights', show_kept: null, seasons: [1, 3].map((n) => ({ id: String(4400 + n), season_number: n, kept: false, keep: null, file_size_bytes: 1 })) }]];
    let answer;
    p.replies['GET /api/watch/admin/title/' + encodeURIComponent(p.page.d.ref)] = [[200, p.page.f], new Promise((resolve) => { answer = resolve; })];
    await twoAsked(p);
    await p.answer(true);
    p.page.opened = null;
    p.win.MM.title.sheet.close();
    answer([200, p.page.f]);
    await p.wait(400);
    return { question: !!p.confirm(), sent: p.writes().length, toasts: p.toasts() };
  },
  /* A film changed under the question, and the title is closed while it is read again. */
  async filmChangedOnceClosed() {
    const p = film();
    p.replies[DEL('501')] = [[409, { ok: false, error: 'plan_changed', message: 'Changed' }]];
    let answer;
    p.replies['GET /api/watch/admin/title/movie-501'] = [new Promise((resolve) => { answer = resolve; })];
    await p.press(p.row('delete'));
    await p.answer(true);
    p.page.opened = null;
    answer([200, filmFacts()]);
    await p.wait(400);
    return { question: !!p.confirm(), sent: p.writes().length, toasts: p.toasts() };
  },
  /* All that is listed ticked, with one season in that the list lacks and one still to come. */
  async hereAlready() {
    const out = {};
    for (const [name, stays, here] of [['both', [3, 4], [3]], ['two', [3, 4], [3, 4]]]) {
      const p = show([season(1), season(2)]);
      Object.assign(p.page.f.engine, { stays, here });
      await p.press(p.row('delete'));
      const all = p.sheet().querySelector('.tk--all').textContent;
      await p.tick('all');
      const go = p.row('go', p.sheet()).textContent;
      await p.press(p.row('go', p.sheet()));
      out[name] = { all, go, question: p.question()[1] };
    }
    return out;
  },
  async noAnswer() {
    const p = show();
    p.replies[DEL('4401')] = [[0]];
    await twoAsked(p);
    await p.answer(true);
    return { toasts: p.toasts(), refreshed: p.page.refreshed, sent: p.writes().length };
  },
  async libraryChanged() {
    const out = {};
    const seasons = (three) => ({ show_title: 'Harbour Lights', show_kept: null, seasons: [
      { id: '4401', season_number: 1, kept: false, keep: null, file_size_bytes: 10 * 1073741824 }, { id: '4403', season_number: 3, kept: false, keep: null, file_size_bytes: 50 * 1073741824, ...three }] });
    const reads = { bigger: [200, seasons()], kept: [200, seasons({ kept: true, keep: FOREVER })], another: [200, seasons({ season_number: 2 })], unread: [500, { ok: false }] };
    for (const name of Object.keys(reads)) {
      const p = show();
      p.replies[DEL('4401')] = [[409, { ok: false, error: 'plan_changed', message: 'This changed since it was shown' }], [200, { ok: true, message: 'Gone' }]];
      p.replies['GET /api/show/1234/seasons'] = [reads[name]];
      await twoAsked(p);
      await p.answer(true);
      const o = out[name] = { asked: p.question(), focus: p.focus(), sent: p.writes().length, toasts: p.toasts(), refreshed: p.page.refreshed };
      if (!p.confirm()) continue;
      await p.answer(true);
      Object.assign(o, { shown: p.writes().map((c) => c[1].shown['4403']), after: p.toasts() });
    }
    return out;
  },
  async shownIsWhatWasAsked() {
    const p = show();
    p.replies[DEL('4401')] = [[409, { ok: false, error: 'playing', playing: true, message: 'Playing' }], [200, { ok: true, message: 'Gone' }]];
    await twoAsked(p);
    // Read again while the question is open: what is sent is still what it said.
    p.page.f = showFacts([season(1), season(2), { ...season(3), bytes: 99 }]);
    p.page.changed();
    await p.answer(true);
    await p.answer(true);
    return p.writes().map((c) => c[1].shown);
  },
  async filmChanged() {
    const p = film();
    p.replies[DEL('501')] = [[409, { ok: false, error: 'plan_changed', message: 'Changed' }], [200, { ok: true, message: 'Gone' }]];
    p.replies['GET /api/watch/admin/title/movie-501'] = [[200, { ...filmFacts(), size_bytes: 40 * 1073741824 }]];
    await p.press(p.row('delete'));
    await p.answer(true);
    const again = p.question();
    const before = p.writes().length;
    await p.answer(true);
    return { again, before, shown: p.writes().map((c) => c[1].shown['501']), toasts: p.toasts() };
  },
  async oneSeasonFromTheOldList() {
    const p = show();
    p.replies['GET /api/show/1234/seasons'] = [[200, { show_title: 'Harbour Lights', show_kept: null, seasons: [{ id: '4401', season_number: 1, title: 'Season 1', kept: false, keep: null, file_size: '10 GB', file_size_bytes: 10737418240 }] }]];
    p.win.MMWatch.admin.pickSeasonDelete('1234', 'Harbour Lights', 1);
    await p.wait(1);
    await p.press(p.doc.querySelector('#season-delete-list button'));
    await p.answer(true);
    return p.writes();
  },
  async beforeItIsRead() {
    const p = show();
    p.page.f = undefined;
    const out = await p.win.MMWatch.admin.deleteSeasons('1234', 'Harbour Lights', [{ id: '4401', number: 1 }], p.row('delete'));
    return { out, asked: p.question(), sent: p.writes() };
  },
  async nothingToManage() {
    const p = load('ttl_starting', { ...filmToCome(), engine: null });
    const starting = p.host.hidden;
    p.page.f = undefined;
    p.page.changed();
    const reading = p.host.hidden;
    p.page.f = filmToCome();
    p.page.changed();
    return { starting, reading, known: p.host.hidden };
  },
  // The facts are waited for, then cannot be read: a phone's one row stands throughout.
  async phoneRow() {
    const p = load('ttl_here_show', undefined);
    const one = () => p.host.querySelector('.adm-one');
    const waiting = !!one() && one().tagName;
    p.page.f = false;
    p.page.changed();
    click(p.doc, one());
    return { waiting, unread: one().textContent, tried: p.page.refreshed };
  },
  // Look for what is missing, where all that is waited for is already coming.
  async lookComing() {
    const p = load('ttl_here_show', showFacts());
    Object.assign(p.page.n.seasons[1], { have: 3, part: { state: 'downloading', percent: 40, looking: false } });
    p.page.changed();
    click(p.doc, p.row('look'));
    const atOnce = p.row('look').textContent;
    await settle();
    return { atOnce, sent: p.writes().length, after: p.row('look').textContent };
  },
  async notTracked() {
    const p = film();
    Object.assign(p.page.f.engine, { files: 0, refused: 0, library_profile: 'Not set', profiles: [] });
    p.page.changed();
    const texts = p.host.querySelectorAll('.adm-card .adm-row').map((r) => r.tagName + ' ' + r.textContent);
    await p.press(p.row('quality'));
    return { texts, sum: p.host.querySelector('.adm-one').textContent, pick: p.row('pick-null', p.sheet()).textContent };
  },
  async changedUnderTheQuestion() {
    const out = {};
    const changes = {
      kept: (p) => { p.page.f = showFacts([season(1), season(2), season(3, FOREVER)]); },
      renumbered: (p) => { p.page.f = showFacts([season(1), { ...season(2), id: '4403' }, { ...season(3), id: '4402' }]); },
      gone: (p) => { p.page.f = showFacts([season(1), season(2)]); },
      showKept: (p) => { p.page.f.keep = { state: 'show_kept', label: 'Kept forever' }; },
      another: (p) => { p.page.d.ref = 'movie-501'; p.page.f = filmFacts(); },
      added: (p) => { p.page.f = showFacts([season(1), season(2), season(3), season(5)]); },
    };
    for (const name of Object.keys(changes)) {
      const p = show();
      await twoAsked(p);
      changes[name](p);
      if (name !== 'another') p.page.changed();
      await p.answer(true);
      out[name] = p.writes();
    }
    return out;
  },
  async ticksFollowTheSeason() {
    const p = show([season(1), season(2)]);
    await p.press(p.row('delete'));
    await p.tick('all');
    p.page.f = showFacts([season(1, FOREVER), { ...season(2), id: '4409' }]);
    p.page.changed();
    return { go: p.row('go', p.sheet()).textContent, dead: p.row('go', p.sheet()).getAttribute('aria-disabled') };
  },
  async film() {
    const p = film();
    p.replies[DEL('501')] = [[200, { ok: true, message: 'Deleted ‘Quarry’; its files were removed' }]];
    await p.press(p.row('delete'));
    const question = p.question();
    const focus = p.focus();
    await p.answer(true);
    return { question, focus, sent: p.writes(), toasts: p.toasts() };
  },
  async keptIsNotDeleted() {
    const p = film();
    p.page.f.keep = { state: 'forever', label: 'Kept forever' };
    p.page.f.actions.keep_wrapper.keep = FOREVER;
    p.page.f.actions.delete = null;
    p.page.changed();
    await p.press(p.row('delete'));
    const out = { asked: p.question(), title: p.sheet().querySelector('.tl-sheet__name').textContent };
    const off = show();
    off.page.f.engine = null;
    off.page.changed();
    await off.press(off.row('delete'));
    return { ...out, off: [off.question(), !!off.sheet(), off.row('delete').textContent] };
  },
  async stopKeepingAShow() {
    const out = {};
    const seasons = [{ id: '4401', season_number: 1, kept: true, keep: FOREVER }, { id: '4402', season_number: 2, kept: true, keep: TWENTY_DAYS }, { id: '4403', season_number: 3, kept: false, keep: null }];
    for (const how of ['no', 'yes', 'changed']) {
      const p = show();
      p.page.f.keep = { state: 'show_kept', label: 'Kept forever' };
      p.page.changed();
      p.replies['GET /api/show/1234/seasons'] = [[200, { show_title: 'Harbour Lights', show_kept: FOREVER, seasons }]];
      if (how === 'changed') p.replies['POST /api/show/1234/remove'] = [[409, { ok: false, error: 'keep_changed', message: 'This keep was changed meanwhile, so it was left as it is.' }]];
      await p.press(p.row('delete'));
      const pick = p.row('pick-0', p.sheet());
      click(p.doc, pick);
      click(p.doc, pick);
      await p.wait(400);
      const question = p.question();
      const focus = p.focus();
      await p.answer(how !== 'no');
      out[how] = { question, focus, sent: p.writes(), toasts: p.toasts(), open: !!p.sheet(), refreshed: p.page.refreshed };
    }
    return out;
  },
  async keepAShow() {
    const p = show();
    p.replies['GET /api/show/1234/seasons'] = [[200, { show_kept: null, seasons: [
      { id: '4401', season_number: 1, kept: false, keep: null }, { id: '4402', season_number: 2, kept: true, keep: TWENTY_DAYS }, { id: '4404', season_number: 4, kept: true, keep: FOREVER }] }]];
    await p.press(p.row('keep'));
    await p.press(p.row('pick-30', p.sheet()));
    return { sent: p.writes(), asked: p.question(), open: !!p.sheet() };
  },
  async keepASeason() {
    const p = show();
    p.win.MM.title.manage.keep(4, p.row('files')).then((out) => { p.out = out; });
    await p.wait(1);
    const title = p.sheet().querySelector('.tl-sheet__name').textContent;
    await p.press(p.row('pick-0', p.sheet()));
    const undone = p.toasts();
    await p.press(p.doc.querySelector('.ui-toast__action'));
    const whole = show();
    whole.page.f.keep = { state: 'show_kept', label: 'Kept forever' };
    whole.win.MM.title.manage.keep(4, whole.row('files')).then((out) => { whole.out = out; });
    await whole.key('Escape');
    return { title, sent: p.writes(), undone, out: p.out, focus: whole.focus(), whole: whole.out };
  },
  async wholeShowKeptAskedForASeason() {
    const p = show();
    p.page.f.keep = { state: 'show_kept', label: 'Kept forever' };
    p.win.MM.title.manage.keep(4, p.row('files'));
    return p.sheet().querySelector('.tl-sheet__name').textContent;
  },
  async undoIsNoShorter() {
    const p = film();
    p.page.f.keep = { state: 'kept', label: 'Kept for 20 more days' };
    p.page.f.actions.keep_wrapper.keep = TWENTY_DAYS;
    p.page.changed();
    await p.press(p.row('keep'));
    await p.press(p.row('pick-0', p.sheet()));
    const said = p.toasts();
    await p.press(p.doc.querySelector('.ui-toast__action'));
    return { said, sent: p.writes() };
  },
  async quality() {
    const p = show();
    const answer = (id) => { const f = showFacts(); f.engine.profile_id = id; f.engine.profiles.push({ id: 3, name: '4K', upgrades: false }); return [200, f]; };
    p.page.f.engine.profiles.push({ id: 3, name: '4K', upgrades: false });
    const url = 'POST /api/watch/manage/show-1234/profile';
    p.replies[url] = [answer(3), answer(null)];
    await p.press(p.row('quality'));
    await p.press(p.row('pick-3', p.sheet()));
    const set = p.row('quality').textContent;
    const undo = p.doc.querySelector('.ui-toast__action');
    p.page.d.ref = 'movie-501'; // another title is opened before Undo is pressed
    p.page.f = filmFacts();
    await p.press(undo);
    const refused = show();
    refused.page.f.engine.profiles.push({ id: 3, name: '4K', upgrades: false });
    refused.replies[url] = [[503, { ok: false, message: 'The download engine is starting.' }]];
    await refused.press(refused.row('quality'));
    await refused.press(refused.row('pick-3', refused.sheet()));
    return { set, sent: p.writes(), other: p.page.f.engine.profile_id, back: refused.row('quality').textContent, toasts: refused.toasts() };
  },
  /* Undo of a quality, whose toast takes the pressed button with it. */
  async qualityUndoFocus() {
    const p = show();
    p.page.f.engine.profiles.push({ id: 3, name: '4K', upgrades: false });
    p.replies['POST /api/watch/manage/show-1234/profile'] = [[200, showFacts()], [200, showFacts()]];
    await p.press(p.row('quality'));
    await p.press(p.row('pick-3', p.sheet()));
    p.doc.activeElement = p.doc.body;
    await p.press(p.doc.querySelector('.ui-toast__action'));
    return p.focus();
  },
  /* What the sheet's button reads behind each question, and between them. */
  async deletingBehind() {
    const p = show();
    const go = () => p.row('go', p.sheet()).textContent.split(' · ')[0];
    p.replies[DEL('4401')] = [[409, { ok: false, error: 'plan_changed', message: 'Changed' }], [200, { ok: true, message: 'Gone' }]];
    p.replies['GET /api/show/1234/seasons'] = [[200, { show_title: 'Harbour Lights', show_kept: null, seasons: [
      { id: '4401', season_number: 1, kept: false, keep: null, file_size_bytes: 1 }, { id: '4403', season_number: 3, kept: false, keep: null, file_size_bytes: 2 }] }]];
    await twoAsked(p);
    p.page.changed();
    const first = go();
    await p.answer(true);
    p.page.changed();
    return { first, again: go(), asked: !!p.question() };
  },
  async allow() {
    const p = show();
    const one = FIXTURES.refused.items[0];
    p.replies['GET /api/watch/manage/show-1234/refused'] = [[200, { items: [one, { ...one, id: 18, season: null, episodes: [], release: 'Harbour.Lights.1080p-EXAMPLE' }, { ...one, id: 19, episodes: [], quality: '' }] }]];
    await p.press(p.row('refused'));
    const names = p.sheet().querySelectorAll('.rf__t b').map((b) => b.textContent);
    const unknown = p.row('refused-19', p.sheet()).querySelector('small').textContent;
    await p.press(p.row('allow-17', p.sheet()));
    const left = p.sheet().querySelectorAll('.rf__t b').length;
    await p.press(p.row('allow-all', p.sheet()));
    return { names, unknown, left, focus: p.focus(), sent: p.writes().map((c) => c[1]), text: p.sheet().querySelector('.tl-view').textContent };
  },
  async look() {
    const p = load('ttl_lost', filmToCome());
    p.replies['POST /api/watch/manage/tmdb-movie-501/search'] = [[200, { ok: true, searching: false }]];
    const key = p.page.ref();
    p.replies['POST /api/watch/manage/' + key + '/search'] = [[200, { ok: true, searching: false }]];
    const rows = p.host.querySelectorAll('.adm-card [data-k]').map((b) => b.getAttribute('data-k'));
    click(p.doc, p.row('look'));
    const looking = p.row('look').textContent;
    click(p.doc, p.row('look'));
    await settle();
    return { rows, looking, sent: p.writes().length, said: p.row('look').textContent, refreshed: p.page.refreshed };
  },
  async stopLooking() {
    const p = load('ttl_lost', filmToCome());
    click(p.doc, p.row('fetch'));
    const off = p.row('fetch').getAttribute('aria-checked');
    click(p.doc, p.row('fetch'));
    const late = p.late.map((l) => l.what);
    p.doc.activeElement = p.doc.body;
    p.late[0].undo();
    return { focus: p.focus(), off, late, undone: p.row('fetch').getAttribute('aria-checked'), sent: p.writes() };
  },
  async files() {
    const p = show();
    p.replies['GET /api/watch/manage/show-1234/files?season=3'] = [[200, FIXTURES.files]];
    await p.press(p.row('files'));
    const seasons = p.sheet().querySelectorAll('.adm-row').length;
    await p.press(p.row('files-3', p.sheet()));
    const list = p.sheet().querySelector('.adm-row').textContent;
    await p.press(p.row('file-0', p.sheet()));
    const facts = p.sheet().querySelectorAll('dd').map((d) => d.textContent);
    const raw = p.sheet().querySelector('code').textContent;
    const more = p.win.MM.title.manage;
    const one = more.file(3, 7);
    void one.sub;
    await settle();
    return { seasons, list, facts, raw, none: [more.file(9, 1), more.file(3, 8).sub], sub: one.sub, asked: p.calls.length };
  },
  async sheet() {
    const p = show();
    const from = p.row('files');
    await p.press(from);
    const opened = [p.focus(), p.sheet().querySelectorAll('.play-on__back').length];
    await p.press(p.row('files-2', p.sheet()));
    const deeper = [p.focus(), p.sheet().querySelector('.play-on__back').getAttribute('aria-label')];
    await p.press(p.sheet().querySelector('.play-on__back'));
    const back = p.focus();
    // What opened it is drawn anew while it is open.
    p.page.f.size = '61 GB';
    p.page.changed();
    await p.key('Escape');
    return { opened, deeper, back, open: !!p.sheet(), focus: p.focus(), same: p.doc.activeElement === from, there: p.doc.body.contains(p.doc.activeElement) };
  },
  async redraw() {
    const p = show();
    p.row('refused').focus();
    p.page.f.engine.refused = 2;
    p.page.changed();
    const kept = [p.focus(), p.doc.activeElement.textContent];
    p.page.f.engine.refused = 0;
    p.page.changed();
    return { kept, gone: p.focus() };
  },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)), (e) => { console.error(e.stack || e); process.exitCode = 1; });
