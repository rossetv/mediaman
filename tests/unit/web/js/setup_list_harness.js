// Runs the setup list's own scripts (state, door, leaving, the page) and prints what happened.
// Usage: node setup_list_harness.js state|door|page
'use strict';
const fs = require('fs');
const path = require('path');
const { load } = require('./setup_dom');

const FIXTURES = JSON.parse(fs.readFileSync(path.join(__dirname, 'setup_fixtures.json'), 'utf8'));
const STATE = FIXTURES.state;

const problem = (code, level, about, text) => ({ code, level, about, text: text || code });
const downloading = (problems, more) => ({ nzbget: { id: 1 }, indexers: [{ id: 1, name: 'Example Indexer' }], problems, ...more });

function state() {
  const { MM } = load(['settings/downloading/words.js', 'setup/state.js']);
  const of = (s, d, job, more) => MM.setup.partsOf(s, d, job || null, more);
  const out = { fixtures: {}, problems: [] };
  for (const [name, s] of Object.entries(STATE)) {
    if (!s.admin) continue;
    const parts = of(s, null);
    out.fixtures[name] = { missing: parts.missing, next: MM.setup.next(parts, s), library: [parts.library.state, parts.library.line] };
  }
  const ready = STATE.ready_for_a_title;
  for (const [code, level, about] of [
    ['nzbget_down', 'stop', 'nzbget'], ['category_missing', 'stop', 'library'], ['folder_unseen', 'stop', 'folder'], ['no_folders', 'setup', 'library'],
    ['category_missing', 'warn', 'library'], ['indexer_key', 'stop', 'indexer'], ['indexer_key', 'warn', 'indexer'],
    ['indexer_used_up', 'wait', 'indexer'], ['no_tmdb', 'setup', 'tmdb'],
  ]) {
    const parts = of(ready, downloading([problem(code, level, about)]));
    out.problems.push([code, level, parts.nzbget.ok, parts.indexer.ok]);
  }
  out.nothingSaved = of(ready, { nzbget: null, indexers: [], problems: [] }).missing;
  const waiting = STATE.tmdb_connected;
  const job = (kind, jobState, done, total) => ({ job: { kind, state: jobState, done, total }, elsewhere: null });
  out.jobs = [job('arr', 'applying', 640, 1326), job('plex', 'running', 1, 3), job('scan', 'running', 1, 3)]
    .map((j) => { const p = of(waiting, null, j).library; return [p.state, p.line]; });
  // Jobs that ended without bringing anything more: how the row reads, and whether it opens by itself.
  const partly = STATE.tmdb_connected;
  out.ended = ['cancelled', 'missing_roots', 'failed'].map((code) => {
    const parts = of(partly, downloading([problem('nzbget_down', 'stop', 'nzbget')]), { job: { kind: 'arr', state: 'failed', error: { code } }, elsewhere: null });
    return [parts.library.state, parts.library.line, MM.setup.next(parts, partly)];
  });
  out.cutShort = of(partly, null, { job: null, elsewhere: null, last: { cut_short: true } }).library.line;
  const partWay = { job: { kind: 'arr', state: 'failed', error: { code: 'cancelled', begun: true } }, elsewhere: null };
  out.stoppedPartWay = [partWay, { job: null, elsewhere: null, last: { stopped: true } }].map((j) => of(partly, null, j).library.line);
  // An import that broke off is no fault to mend once setup has finished.
  const after = { ...STATE.library_moved, library: { ...STATE.library_moved.library, open: false } };
  out.brokeOffAfterSetup = of(after, null, { job: { kind: 'arr', state: 'failed', error: { code: 'failed' } }, elsewhere: null }).library.state;
  out.tmdb = [{ ok: false, error: 'auth_failed: refused', message: 'Refused.' }, { ok: false, error: 'timeout', message: 'Slow.' }]
    .map((check) => { const p = of(waiting, null, null, { tmdb: check }).tmdb; return [p.state, p.ok]; });
  const keyed = { ...problem('indexer_key', 'stop', 'indexer', 'It is tried again later.'), id: 1, name: 'Example Indexer' };
  out.refusedKey = of(ready, downloading([keyed])).indexer.line;
  out.unasked = ['plex', 'tmdb'].map((name) => { const p = of(waiting, null)[name]; return [p.state, p.line]; });
  const plex = of(waiting, null, null, { libraries: FIXTURES.libraries.folder_not_seen }).plex;
  out.plex = [plex.title, plex.line];
  out.losses = {
    nothing: MM.setup.losses(of(STATE.nothing_connected, null), STATE.nothing_connected, null).length,
    moved: MM.setup.losses(of(STATE.ready_for_a_title, null), STATE.ready_for_a_title, null),
    ...Object.fromEntries(Object.entries({
      right: [],
      setting: [{ ...problem('category_missing', 'wait', 'library'), what: 'setting', kinds: ['tv'] }],
      refused: [{ ...problem('category_missing', 'stop', 'library', 'It may not.'), what: 'nzbget_login', kinds: ['tv'] }],
      news: [problem('nzbget_no_news', 'stop', 'nzbget')],
      silent: [problem('nzbget_never', 'stop', 'nzbget')],
    }).map(([name, problems]) => [name, MM.setup.losses(of(ready, downloading(problems)), ready, null)])),
    settingRow: (({ state, line, ok }) => [state, line, ok])(
      of(ready, downloading([{ ...problem('category_missing', 'wait', 'library', 'It is being set up.'), what: 'setting' }])).nzbget),
    none: MM.setup.losses(of(ready, { ...downloading([problem('no_nzbget', 'setup', 'nzbget')]), nzbget: null }), ready, null),
  };
  // A reading that found none of the files is still owed.
  const lost = { ...ready, library: { ...ready.library, state: 'reading', apps: [], unfound: 12 } };
  const lostParts = of(lost, null);
  out.lostFiles = { row: [lostParts.library.state, lostParts.library.line], heading: MM.setup.heading(lostParts, lost), next: MM.setup.next(lostParts, lost) };
  // A reading that owes nothing and brought in nothing: the files it looked for, or none to look for.
  out.readNothing = [3, 0].map((unfound) => {
    const s = { ...ready, library: { ...ready.library, state: 'plex', apps: [], unfound, held: false } };
    const p = of(s, null);
    return [p.library.state, p.library.line, MM.setup.heading(p, s)[0]];
  });
  const unheld = { ...ready, library: { ...ready.library, state: 'plex', apps: [], unfound: 0, held: false } };
  out.noneTaken = [
    { job: { kind: 'plex', state: 'done', summary: { skipped_total: 38, skipped_libraries: 0 } }, elsewhere: null },
    { job: null, elsewhere: null, last: { cut_short: false, left: 0, read: { skipped_total: 0, skipped_libraries: 1 } } },
  ].map((j) => of(unheld, null, j).library.line);
  const stopped = of(ready, null, { job: { kind: 'plex', state: 'failed', error: { code: 'plex_unread' } }, elsewhere: null });
  out.stoppedHeading = MM.setup.heading(stopped, ready)[0];
  // What finishing says of another app, by how the library question stands.
  const move = (library, job) => {
    const s = { ...STATE.tmdb_connected, library: { open: true, apps: [], unfound: 0, ...library } };
    return MM.setup.losses(of(s, null, job), s, job || null).filter((line) => line.includes('another app')).length;
  };
  out.moveLost = {
    unanswered: move({ state: 'ask' }),
    readFromPlex: move({ state: 'plex' }),
    readStillOwed: move({ state: 'reading' }),
    nothingBroughtIn: move({ state: 'empty' }),
    beingRead: move({ state: 'ask' }, { job: { kind: 'plex', state: 'running' }, elsewhere: null }),
    beingBroughtOver: move({ state: 'ask' }, { job: { kind: 'arr', state: 'applying' }, elsewhere: null }),
  };
  return out;
}

const tags = (doc, spec, parent) => {
  const [sel, ...kids] = spec;
  const [tag, ...classes] = sel.split('.');
  const [name, id] = tag.split('#');
  const node = doc.createElement(name || 'div');
  if (id) node.id = id;
  if (classes.length) node.className = classes.join(' ');
  parent.appendChild(node);
  kids.forEach((kid) => tags(doc, kid, node));
  return node;
};

async function door() {
  let answer = { fail: { error: 'wrong_code', status: 400, data: { error: 'wrong_code', tries_left: 4 } } };
  const page = load(['setup/ui.js', 'setup/door.js'], { 'POST /api/setup/code': () => answer });
  const { doc, MM, calls, fire } = page;
  tags(doc, ['div#fs-door', ['div.fs-card', ['div.fs-door__in']]], doc.body);
  MM.setup.door(STATE.nobody, () => {});
  const input = doc.querySelector('.fs-code__in');
  const type = async (value) => { input.value = value; fire(doc, input, 'input'); await page.settle(); };
  await type('k7qm-4x');
  const early = calls.length;
  await type('k7qm-4xwo');
  const said = doc.querySelector('.fs-code__say').textContent;
  await type('K7QM4XW0');
  const out = { early, sent: calls.map((c) => c[2].code), said, repeats: calls.length };
  answer = { fail: { error: 'too_many_tries', status: 429, data: { error: 'too_many_tries', retry_after: 2 } } };
  await type('AAAAAAAA');
  out.held = [input.disabled, doc.querySelector('.fs-code__say').textContent];
  await page.tick();
  await page.tick();
  out.freed = [input.disabled, input.value];
  answer = { fail: { error: 'closed', status: 403, data: { error: 'closed' } } };
  await type('BBBBBBBB');
  out.refused = [doc.querySelector('.err-title').textContent, doc.querySelector('.fs-card').classList.contains('err-card')];
  MM.setup.refused('cookie');
  await page.tick();
  out.cookie = [...doc.querySelectorAll('.err-msg')].map((n) => n.textContent).pop();
  return out;
}

/* The real MM.api over a fetch that answers from *server*, which remembers what it said of
   downloading until told to read it anew: for what each memory of reads changes. */
const realApi = (server) => [
  (win) => {
    win.fetch = (url, opts) => {
      let body = url === '/api/setup/state' ? server.state : {};
      if (url === '/api/engine/downloading') body = server.kept = server.kept || server.downloading;
      if (url === '/api/engine/downloading/reread') { server.kept = null; server.reread += 1; }
      return Promise.resolve({ ok: true, status: 200, redirected: false, json: () => Promise.resolve(body) });
    };
  },
  (win) => require('./fake_reach')(win),
  'core/api.js',
];

async function list(hash, real) {
  const server = { state: STATE.nothing_connected };
  if (real) Object.assign(server, real);
  const asked = [], told = [], went = [], bodies = {}, history = [{ state: null, hash }];
  let sure = false, at = 0;
  const location = { pathname: '/setup', get hash() { return history[at].hash; }, assign: (url) => went.push(url), replace: (url) => went.push(url) };
  const page = load([
    ...(real ? realApi(server) : []),
    'settings/downloading/words.js', 'setup/state.js', 'setup/ui.js',
    (win) => {
      const hashOf = (url) => (url.includes('#') ? url.slice(url.indexOf('#')) : '');
      win.location = location;
      win.history = {
        get state() { return history[at].state; },
        pushState: (s, _t, url) => { history.splice(at + 1, history.length, { state: s, hash: hashOf(url) }); at += 1; },
        replaceState: (s, _t, url) => { history[at] = { state: s, hash: hashOf(url) }; },
        back: () => { at -= 1; win.emit('popstate'); },
      };
      // The question takes the keyboard, and a button that was held off cannot be given it back.
      win.UIFeedback = { toast: (words) => told.push(words), confirm: (o) => { asked.push(o.body); win.document.activeElement = win.document.body; return Promise.resolve(sure); }, error: () => {} };
      for (const name of ['plex', 'tmdb', 'library', 'nzbget', 'indexer', 'title']) {
        win.MM.setup.part(name, { start: () => 'ask', stages: { ask: (body) => { bodies[name] = body; return { html: '<input class="inp" name="x">' }; } } });
      }
      const doc = win.document;
      tags(doc, ['div#fs-door', ['div.fs-card', ['div.fs-door__in']]], doc.body);
      tags(doc, ['div#fs-list', ['header.fs-top', ['h1.fs-h'], ['p.fs-lead']], ['section.fs-need'], ['section.fs-want', ['div.fs-want__in']], ['footer.fs-end', ['button']]], doc.body);
    },
    'setup/leave.js', 'setup/page.js',
  ], {
    'GET /api/setup/state': () => server.state,
    'GET /api/engine/downloading': { fail: { status: 404 } },
    'GET /api/setup/import': { job: null, elsewhere: null },
    'GET /api/setup/libraries': FIXTURES.libraries.found,
    'POST /api/settings/test/tmdb?auto=1': { ok: true },
    'POST /api/setup/finish': { ok: true, job: null },
  });
  await page.settle();
  const { doc, click, win } = page;
  const rows = () => Array.from(doc.querySelectorAll('.fs-item.is-open .fs-item__hd')).map((b) => b.getAttribute('aria-controls').slice(7));
  const row = (name) => doc.querySelector('[aria-controls="fs-row-' + name + '"]');
  const where = () => ({ open: rows(), hash: location.hash, entries: history.length, at });
  return { page, doc, server, asked, told, went, bodies, row, where, click: (node) => click(doc, node), yes: () => { sure = true; } };
}

// Back from NZBGet's own tab a moment after the list last asked about it.
async function back() {
  const p = await list('', { state: STATE.ready_for_a_title, reread: 0, downloading: downloading([problem('nzbget_down', 'stop', 'nzbget')]) });
  const line = () => p.row('nzbget').textContent;
  const before = line();
  const onOpening = p.server.reread;
  p.server.downloading = downloading([]);
  p.click(p.row('tmdb'));
  p.doc.listeners.visibilitychange.forEach((fn) => fn({}));
  await p.page.settle();
  return { before, after: line(), reread: [onOpening, p.server.reread] };
}

async function page() {
  const p = await list('');
  const heading = () => p.doc.querySelector('.fs-h').textContent;
  const focused = () => p.doc.activeElement.getAttribute('aria-controls') || p.doc.activeElement.getAttribute('name');
  const out = { first: p.where(), heading: heading() };
  p.click(p.row('tmdb'));
  out.opened = p.where();
  p.click(p.row('indexer'));
  out.another = p.where();
  p.click(p.row('indexer'));
  out.shut = p.where();

  p.click(p.row('plex'));
  p.server.state = STATE.plex_connected;
  p.bodies.plex.done('Connected');
  await p.page.settle();
  out.next = p.where();
  await p.page.tick();
  out.focus = focused();
  out.after = heading();

  const leave = p.doc.querySelector('.fs-end button');
  leave.focus();
  p.click(leave);
  await p.page.settle();
  out.kept = { asked: p.asked[0], posted: p.page.calls.filter((c) => c[1] === '/api/setup/finish').length, went: p.went.slice(), focusBack: p.doc.activeElement === leave };
  p.yes();
  p.click(leave);
  await p.page.settle();
  out.left = { posted: p.page.calls.filter((c) => c[1] === '/api/setup/finish').length, went: p.went.slice() };

  // What the first title asks for when something of its own row's needs putting right.
  const shown = await list('');
  shown.bodies.plex.ctx.show('indexer');
  await shown.page.settle();
  out.shown = { ...shown.where(), focus: shown.doc.activeElement.getAttribute('aria-controls') };

  const moved = await list('');
  moved.bodies.plex.done('Plex is connected');
  moved.bodies.plex.ctx.done('library', '3 titles came over.');
  await moved.page.settle();
  out.told = moved.told;

  const linked = await list('#indexer');
  out.linked = linked.where();
  linked.click(linked.row('indexer'));
  out.back = linked.where();
  return out;
}

const scenarios = { state, door, page, back };
(async () => {
  const name = process.argv[2];
  const out = await scenarios[name]();
  process.stdout.write(JSON.stringify(out));
})();
