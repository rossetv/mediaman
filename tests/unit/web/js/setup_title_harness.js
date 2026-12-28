// Drives setup's first title (setup/title.js) through setup/ui.js, with a stand-in for the words
// of Downloads, and prints what happened as JSON.
'use strict';
const { load } = require('./setup_dom');

const YEAR = new Date().getFullYear();
const card = (ref, more) => ({ ref: 'tmdb-' + ref, kind: ref.startsWith('tv') ? 'show' : 'movie', title: ref, year: 2019, poster_url: '/p.jpg', in_library: false, download_state: null, ...more });
const ROWS = [
  { id: 'trending', items: [card('movie-1')] },
  { id: 'popular_movies', items: [card('movie-2', { year: YEAR }), card('movie-3', { in_library: true }), card('movie-4', { download_state: 'queued' }), card('movie-5')] },
  { id: 'popular_tv', items: [card('tv-6'), card('tv-7')] },
];
const FIRST = { key: 'movie-501', kind: 'movie', title: 'Harbour Lights', year: 2019, poster_url: null };
const item = (more) => ({ key: 'movie-501', group: 'way', state: 'searching', kind: 'film', percent: null, can: [], play: null, ...more });
const listed = (items, more) => ({ items, outage: null, setup: '', ...more });

async function open(state, answers = {}) {
  const world = {
    state: { admin: true, mode: 'on', plex: { state: 'none' }, tmdb: true, kinds: ['movie', 'tv'], first: null, library: { read: true }, progress: { missing: [] }, ...state },
    downloads: listed([]),
  };
  const page = load(['setup/state.js', 'setup/ui.js', 'setup/title.js'], {
    'GET /api/setup/state': () => ({ ...world.state }),
    'GET /api/engine/downloading': null,
    'GET /api/setup/import': { job: null },
    'GET /api/watch/discover': { rows: ROWS },
    'GET /api/downloads': () => world.downloads,
    'POST /api/settings/test/tmdb?auto=1': { ok: true },
    ...answers,
  });
  const { MM, doc, win } = page;
  MM.downloads = {
    say: () => ({ sub: 'sub' }),
    why: () => 'why it stopped',
    facts: (i) => 'facts of ' + i.state,
    pill: (i) => ({ text: i.percent + '% · 9 min left' }),
    outage: (code) => ({ title: 'outage ' + code, line: 'because ' + code }),
  };
  const ctx = MM.setup.context('setup');
  ctx.state = world.state;
  const finished = [];
  ctx.finish = (to) => finished.push(to);
  const shownRows = [];
  ctx.show = (name) => shownRows.push(name);
  const row = new MM.setup.Row({ name: 'title', onPress() {} });
  doc.body.appendChild(row.el);
  row.open(ctx, {});
  await page.settle();

  const q = (s) => row.el.querySelector(s);
  const all = (s) => row.el.querySelectorAll(s);
  const t = {
    ...page, world, ctx, row, finished, shownRows, q, all,
    stage: () => row.body.stage,
    press: async (s) => { page.click(doc, q(s)); await page.settle(); },
    reload: async () => { await ctx.reload(); await page.settle(); },
    shows: () => ({
      say: q('.fs-first__say').textContent,
      points: all('.fs-track li').map((li) => li.className.replace('is-', '')),
      acts: all('.fs-acts button').map((b) => b.textContent),
    }),
    cards: () => all('[data-i]').map((b) => b.getAttribute('aria-label')),
    sent: () => page.calls.filter((c) => c[0] === 'POST' && !c[1].startsWith('/api/settings/')).map((c) => c.slice(1)),
    win,
  };
  return t;
}

async function suggestions() {
  const both = await open({});
  const films = await open({ kinds: ['movie'] });
  return { both: both.cards(), films: films.cards() };
}

async function searched() {
  const t = await open({}, {
    'GET /api/watch/search/tmdb?q=light&every_held=1': { items: [card('movie-8'), card('movie-9', { download_state: 'queued' })], held: [{ ref: 'movie-44', kind: 'movie', title: 'Held', year: 2001 }] },
  });
  t.q('[name="q"]').value = 'light';
  t.fire(t.doc, t.q('[name="q"]'), 'input');
  await t.tick();
  return {
    cards: t.cards(), disabled: t.all('[data-i]').map((b) => b.disabled),
    under: t.all('[data-i]').map((b) => Array.from(b.children).map((n) => n.className)),
    captions: t.all('.watch-card__sub').map((n) => n.textContent),
  };
}

// TMDB goes away between one search and the next.
async function searchUnanswered() {
  const t = await open({}, {
    'GET /api/watch/search/tmdb?q=zzz&every_held=1': { items: [], held: [] },
    'GET /api/watch/search/tmdb?q=light&every_held=1': { fail: { message: 'mediaman didn’t answer. Try again.' } },
  });
  const search = async (term) => {
    t.q('[name="q"]').value = term;
    t.fire(t.doc, t.q('[name="q"]'), 'input');
    await t.tick();
    return { found: t.q('.fs-titles').textContent, said: t.q('.fs-bad').textContent };
  };
  return { first: await search('zzz'), then: await search('light') };
}

async function pickedEarly() {
  const t = await open({ progress: { missing: ['indexer', 'client'] } }, { 'POST /api/search/download': { ok: true } });
  await t.press('[data-i="1"]');
  const out = { posts: t.sent(), stage: t.stage(), early: t.shows() };
  // The last part is connected: the server's hold is over.
  t.world.state.first = { ...FIRST, key: 'tv-6', kind: 'tv' };
  t.world.state.progress = { missing: [] };
  t.world.downloads = listed([item({ key: 'tv-6', state: 'downloading', percent: 38 })]);
  await t.reload();
  return { ...out, after: t.shows() };
}

// The login is saved and refused: NZBGet is as much to be connected as the indexer never entered.
async function refusedLogin() {
  const t = await open({ first: FIRST, progress: { missing: ['indexer'] } }, {
    'GET /api/engine/downloading': { nzbget: { id: 1 }, indexers: [], problems: [{ code: 'nzbget_login', level: 'stop', about: 'nzbget' }] },
  });
  await t.reload();
  return t.shows().say;
}

async function watched() {
  const t = await open({ first: FIRST });
  const at = async (downloads) => {
    t.world.downloads = downloads;
    await t.tick();
    return t.shows();
  };
  const out = { stage: t.stage() };
  out.arriving = await at(listed([item({ state: 'almost_ready', arriving: true })]));
  out.none = await at(listed([item({ told: 'none_found', sought: true })]));
  await at(listed([item({ state: 'downloading', percent: 38 })]));
  out.away = await at(listed([], { outage: 'engine' }));
  out.off = await at(listed([], { outage: 'client' }));
  await t.press('[data-fix]');
  out.shownRows = t.shownRows;
  out.ready = await at(listed([item({ state: 'ready', play: '/watch/play/9' })]));
  await t.press('[data-watch]');
  out.finished = t.finished;
  out.first = t.ctx.first;
  return out;
}

async function failed() {
  const t = await open({ first: FIRST }, {
    'POST /api/downloads/movie-501/another': () => listed([item({ state: 'searching', looking: true })]),
    'POST /api/downloads/movie-501/forget': () => { t.world.state.first = null; return {}; },
  });
  t.world.downloads = listed([item({ stuck: 'other', state: 'needs_attention', can: ['another', 'stop'] })]);
  await t.tick();
  const out = { before: t.shows() };
  await t.press('[data-again]');
  out.again = t.shows();
  await t.press('[data-other]');
  return { ...out, stage: t.stage(), posts: t.sent() };
}

async function nothingArrives() {
  const t = await open({ first: FIRST });
  let now = 0;
  t.win.Date = class extends Date { static now() { return now; } };
  t.world.downloads = listed([item({ state: 'downloading', percent: 0 })]);
  const seen = [];
  for (const at of [1000, 1000 + 179000, 1000 + 180000]) {
    now = at;
    await t.tick();
    seen.push(!!t.q('.fs-tell'));
  }
  return seen;
}

// The read that follows saving the libraries was lost, as a restart loses it.
async function scanLost() {
  const t = await open({ library: { read: false }, plex: { state: 'ok' } }, { 'POST /api/setup/import/plex/scan': { id: 'j1' } });
  await t.reload();
  const started = t.calls.filter((c) => c[1] === '/api/setup/import/plex/scan').length;
  // A read that needs the password again is asked for by a button instead.
  const refused = await open({ library: { read: false }, plex: { state: 'ok' } }, { 'POST /api/setup/import/plex/scan': { fail: { error: 'reauth_required', status: 403 } } });
  const post = refused.win.MM.api.post;
  const byItself = [];
  refused.win.MM.api.post = (url, body, options) => {
    if (url.endsWith('/scan')) byItself.push(options || null);
    return post(url, body, options);
  };
  await refused.reload();
  // A move that still holds its keys, or is at work, is not to be taken over.
  const moving = [];
  for (const job of [{ kind: 'arr', state: 'running' }, { kind: 'arr', state: 'failed', held: true }]) {
    const w = await open({ library: { read: false }, plex: { state: 'ok' } }, { 'GET /api/setup/import': { job }, 'POST /api/setup/import/plex/scan': { id: 'j1' } });
    await w.reload();
    moving.push(w.calls.filter((c) => c[1] === '/api/setup/import/plex/scan').length);
  }
  // The press that asks again: the password box says what it is for, a failure is said, one
  // library is not counted and the keyboard stays with what the button started.
  let answer = { fail: { error: 'reauth_required', status: 403 } };
  let job = null;
  const asked = [];
  const pressed = await open({ library: { read: false }, plex: { state: 'ok' } }, {
    'POST /api/setup/import/plex/scan': () => answer,
    'GET /api/setup/import': () => ({ job }),
  });
  pressed.win.MM.reauth.run = (fn, words) => { asked.push(words || null); return fn(); };
  await pressed.reload();
  answer = { fail: { error: 'boom', message: 'Plex didn’t answer.', status: 502 } };
  await pressed.press('[data-scan]');
  const said = pressed.q('[data-bad]') && pressed.q('[data-bad]').textContent;
  answer = { id: 'j1' };
  job = { kind: 'scan', state: 'running', done: 0, total: 1 };
  pressed.q('[data-scan]').focus();
  await pressed.press('[data-scan]');
  const slot = pressed.q('[data-bar]');
  const press = {
    words: asked[0], said, cleared: pressed.q('[data-bad]') && pressed.q('[data-bad]').textContent,
    kept: slot.contains(pressed.doc.activeElement), shown: slot.textContent,
  };
  return {
    press, moving, started, button: refused.q('[data-scan]') && refused.q('[data-scan]').textContent,
    byItself, lead: refused.q('.fs-lead') && refused.q('.fs-lead').textContent,
  };
}

async function notYet() {
  const unread = await open({ library: { read: false } });
  const before = unread.stage();
  unread.world.state.library = { read: true };
  await unread.reload();
  return {
    unread: before, read: unread.stage(),
  };
}

(async () => {
  const out = {};
  for (const run of [suggestions, searched, searchUnanswered, scanLost, refusedLogin, pickedEarly, watched, failed, nothingArrives, notYet]) {
    out[run.name] = await run();
  }
  process.stdout.write(JSON.stringify(out));
})();
