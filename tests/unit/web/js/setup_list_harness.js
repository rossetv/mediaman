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
  const { MM } = load(['setup/state.js']);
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
    ['category_missing', 'warn', 'library'], ['nzbget_second', 'wait', 'nzbget'], ['indexer_key', 'stop', 'indexer'], ['indexer_key', 'warn', 'indexer'],
    ['indexer_used_up', 'wait', 'indexer'], ['no_tmdb', 'setup', 'tmdb'],
  ]) {
    const parts = of(ready, downloading([problem(code, level, about)]));
    out.problems.push([code, level, parts.nzbget.ok, parts.indexer.ok]);
  }
  out.nothingSaved = of(ready, { nzbget: null, indexers: [], problems: [] }).missing;
  const waiting = STATE.tmdb_connected;
  const job = (kind, jobState, done, total) => ({ job: { kind, state: jobState, done, total }, elsewhere: null });
  out.jobs = [job('arr', 'running', 640, 1326), job('arr', 'ready'), job('plex', 'running', 1, 3), job('scan', 'running', 1, 3)]
    .map((j) => { const p = of(waiting, null, j).library; return [p.state, p.line]; });
  // Jobs that ended without bringing anything more: how the row reads, and whether it opens by itself.
  const partly = STATE.library_partly;
  out.ended = ['cancelled', 'expired', 'failed'].map((code) => {
    const parts = of(partly, downloading([problem('nzbget_down', 'stop', 'nzbget')]), { job: { kind: 'arr', state: 'failed', error: { code } }, elsewhere: null });
    return [parts.library.state, parts.library.line, MM.setup.next(parts, partly)];
  });
  out.tmdb = [{ ok: false, error: 'auth_failed: refused', message: 'Refused.' }, { ok: false, error: 'timeout', message: 'Slow.' }]
    .map((check) => { const p = of(waiting, null, null, { tmdb: check }).tmdb; return [p.state, p.ok]; });
  const plex = of(waiting, null, null, { libraries: FIXTURES.libraries.folder_not_seen }).plex;
  out.plex = [plex.title, plex.line];
  out.losses = {
    nothing: MM.setup.losses(of(STATE.nothing_connected, null), STATE.nothing_connected, null).length,
    saved: MM.setup.losses(of(STATE.library_old_apps_saved, null), STATE.library_old_apps_saved, null),
    moved: MM.setup.losses(of(STATE.ready_for_a_title, null), STATE.ready_for_a_title, null),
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
  return out;
}

async function list(hash) {
  const server = { state: STATE.nothing_connected };
  const asked = [], went = [], bodies = {}, history = [{ state: null, hash }];
  let sure = false, at = 0;
  const location = { pathname: '/setup', get hash() { return history[at].hash; }, assign: (url) => went.push(url), replace: (url) => went.push(url) };
  const page = load([
    'setup/state.js', 'setup/ui.js',
    (win) => {
      const hashOf = (url) => (url.includes('#') ? url.slice(url.indexOf('#')) : '');
      win.location = location;
      win.history = {
        get state() { return history[at].state; },
        pushState: (s, _t, url) => { history.splice(at + 1, history.length, { state: s, hash: hashOf(url) }); at += 1; },
        replaceState: (s, _t, url) => { history[at] = { state: s, hash: hashOf(url) }; },
        back: () => { at -= 1; win.emit('popstate'); },
      };
      win.UIFeedback = { confirm: (o) => { asked.push(o.body); return Promise.resolve(sure); }, error: () => {} };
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
  return { page, doc, server, asked, went, bodies, row, where, click: (node) => click(doc, node), yes: () => { sure = true; } };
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
  p.click(leave);
  await p.page.settle();
  out.kept = { asked: p.asked[0], posted: p.page.calls.filter((c) => c[1] === '/api/setup/finish').length, went: p.went.slice() };
  p.yes();
  p.click(leave);
  await p.page.settle();
  out.left = { posted: p.page.calls.filter((c) => c[1] === '/api/setup/finish').length, went: p.went.slice() };

  const linked = await list('#indexer');
  out.linked = linked.where();
  linked.click(linked.row('indexer'));
  out.back = linked.where();
  return out;
}

const scenarios = { state, door, page };
(async () => {
  const name = process.argv[2];
  const out = await scenarios[name]();
  process.stdout.write(JSON.stringify(out));
})();
