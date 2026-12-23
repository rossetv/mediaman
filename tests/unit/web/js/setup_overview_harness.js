// Drives Settings' Overview of setup (setup/overview.js) through setup/state.js and ui.js, with the
// parts that have their own files stood in for, and prints what happened as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const { load } = require('./setup_dom');

const { state: STATE } = JSON.parse(fs.readFileSync(path.join(__dirname, 'setup_fixtures.json'), 'utf8'));
const nzbget = (problems) => ({ nzbget: { id: 1 }, indexers: [{ id: 1, name: 'Example Indexer' }], problems });
const down = (code, about) => ({ code, level: 'stop', about, text: code });
const made = (more) => ({ ...STATE.ready_for_a_title, finished: true, delete: { state: 'ok', line: null }, email: null, address: null, hidden: [], ...more });

function words() {
  const { MM } = load(['settings/downloading/words.js', 'setup/state.js', 'setup/ui.js', 'setup/overview.js']);
  const heard = { libraries: { libraries: [] }, tmdb: { ok: true } };
  const answer = (s, d, more) => MM.setup.overview.answer(MM.setup.partsOf(s, d || null, null, { ...heard, ...more }), s);
  const plexAway = { libraries: { error: 'plex_unread' } };
  return {
    ready: answer(made(), nzbget([])),
    nothing: answer(STATE.nothing_connected, null),
    noDownloads: answer(made({ progress: { missing: ['indexer'] } }), { nzbget: { id: 1 }, indexers: [], problems: [] }),
    plexAway: answer(made(), nzbget([]), plexAway),
    plexRefuses: answer(made(), nzbget([]), { libraries: { error: 'plex_refused' } }),
    plexAsked: answer(made(), nzbget([]), { libraries: null }),
    nzbgetAway: answer(made(), nzbget([down('nzbget_down', 'nzbget')])),
    indexerDown: answer(made(), nzbget([{ ...down('indexer_down', 'indexer'), id: 1, name: 'Example Indexer', until: '2026-01-01T17:52:00' }])),
    nzbgetOff: answer(made(), { ...nzbget([down('nzbget_off', 'nzbget')]), nzbget: { id: 1, enabled: false } }),
    nzbgetPaused: answer(made(), nzbget([down('nzbget_paused', 'nzbget')])),
    diskAway: answer(made(), nzbget([{ code: 'folder_missing', level: 'stop', about: 'folder', what: 'away', kinds: ['movie'], text: 'x' }])),
    lost: answer(made({ library: { state: 'reading', open: true, apps: [], unfound: 2 } }), nzbget([])),
  };
}

/* The Overview on a page, against made-up answers. With *sent*, the page came with the state and
   with what was *sent.known* of downloading; *sent.unread*, no read of the state has answered. */
async function open(over = {}, d = nzbget([]), answers = {}, sent = null) {
  const server = { state: made(over), downloading: d, fails: false };
  const bodies = {}, toasts = [];
  const page = load([
    'settings/downloading/words.js', 'setup/state.js', 'setup/ui.js',
    (win) => {
      win.UIFeedback = {
        toast: (said, o) => {
          const node = win.document.createElement('div');
          node.innerHTML = o && o.action ? '<button class="ui-toast__action">Undo</button>' : '';
          win.document.body.appendChild(node);
          toasts.push({ said, node, ...o });
          return node;
        },
        error: () => {},
      };
      for (const name of ['plex', 'tmdb', 'library', 'nzbget', 'indexer']) {
        win.MM.setup.part(name, { start: () => 'ask', stages: { ask: (body) => { bodies[name] = body; return { html: '' }; } } });
      }
    },
    'setup/overview.js',
  ], {
    'GET /api/setup/state': () => (sent && sent.unread ? new Promise(() => {})
      : server.fails ? { fail: { status: 500 } } : { ...server.state }),
    'GET /api/engine/downloading': () => server.downloading,
    'GET /api/setup/import': { job: null, elsewhere: null },
    'GET /api/setup/libraries': { libraries: [], server: 'Attic Box' },
    'POST /api/settings/test/tmdb?auto=1': { ok: true },
    'PUT /api/settings': (body) => {
      if (body.overview_hidden) server.state = { ...server.state, hidden: body.overview_hidden };
      if (body.base_url) server.state = { ...server.state, address: body.base_url };
      return { ok: true };
    },
    ...answers,
  });
  const { doc, MM, click, fire, settle } = page;
  const root = doc.createElement('div');
  root.setAttribute('data-ov-setup', '');
  if (sent) {
    root.setAttribute('data-state', JSON.stringify(server.state));
    MM.settings = { ...MM.settings, downloading: { known: { ...sent.known, checking: true } } };
    if (sent.well) root.setAttribute('data-downloads-well', '');
    server.fails = !!sent.fails;
  }
  doc.body.appendChild(root);
  const kept = (sent && sent.kept) || { plex: { ok: true, name: 'Attic Box', libraries: [] }, tmdb: { ok: true } };
  const heard = [];
  MM.settings = { ...MM.settings, integrations: { kept: () => kept, answered: (service, answer) => heard.push([service, answer]) } };
  MM.setup.overview.mount(root);
  /* As the pane tells it once its scripts have run. */
  const drawnAtOnce = said({ q: (s) => root.querySelector(s), root, row: (n) => root.querySelector('[aria-controls="fs-row-' + n + '"]'), card: () => [] });
  fire(doc, doc.body, 'mm:you-shown', { detail: { group: 'settings', view: 'settings/overview' } });
  await settle();
  const q = (s) => root.querySelector(s);
  const card = (name) => Array.from(root.querySelectorAll('[data-card="' + name + '"] button.fs-item__hd')).map((b) => b.getAttribute('aria-controls').slice(7));
  const shown = () => Array.from(root.querySelectorAll('[data-card]')).filter((c) => !c.hidden).map((c) => c.getAttribute('data-card'));
  return {
    server, doc, root, bodies, heard, drawnAtOnce, toasts, q, card, shown, settle, MM,
    calls: page.calls, tick: page.tick, timers: () => page.timers.filter((x) => x.ms === 60000),
    row: (name) => q('[aria-controls="fs-row-' + name + '"]'),
    openRows: () => Array.from(root.querySelectorAll('.fs-item.is-open .fs-item__hd')).map((b) => b.getAttribute('aria-controls').slice(7)),
    press: async (node) => { click(doc, node); await settle(); },
    submit: async (name) => { fire(doc, q('#fs-row-' + name + ' form'), 'submit'); await settle(); },
    away: () => fire(doc, doc.body, 'mm:you-hidden', { detail: { group: 'settings' } }),
    emit: async (view) => { fire(doc, doc.body, 'mm:you-shown', { detail: { group: 'settings', view } }); await settle(); },
    puts: () => page.calls.filter((c) => c[0] === 'PUT').map((c) => c[2]),
  };
}

async function cards() {
  const full = await open();
  const bare = await open({ plex: { state: 'none' }, tmdb: false, progress: { missing: ['indexer', 'client'] } }, { nzbget: null, indexers: [], problems: [] });
  const off = await open({ mode: 'off', email: 'mediaman@home.example', address: 'http://192.168.1.20:8282' }, null);
  const of = (t) => ({ shown: t.shown(), left: t.card('left'), on: t.card('on'), more: t.card('more') });
  // A finished install that never read its library, and can no longer; and one with a library still to read.
  const closed = await open({ library: { state: 'ask', open: false, apps: [], came: 0 } });
  const unread = await open({ library: { state: 'plex', open: true, apps: [], held: true, unread: 1 } });
  return { warned: await warnedOf(), full: of(full), bare: of(bare), off: { ...of(off), says: off.q('[data-card="left"]').textContent },
    closed: of(closed), unread: { ...of(unread), line: unread.q('[aria-controls="fs-row-library"] .fs-item__s').textContent } };
}

/* What Downloading warns of, and what passes by itself, beside parts that are connected. */
async function warnedOf() {
  const about = (code, level, more) => ({ ...down(code, 'nzbget'), level, ...more });
  const of = async (problems) => { const t = await open({}, nzbget(problems)); return said(t); };
  return {
    warn: await of([about('folder_slow', 'warn', { about: 'folder' })]),
    passes: await of([about('nzbget_busy', 'wait', { text: 'NZBGet is busy' })]),
    ownRow: await of([about('may_not_delete', 'warn', { about: 'folder' })]),
  };
}

async function putOff() {
  const t = await open({ delete: { state: 'some', line: 'MEDIAMAN_DELETE_ROOTS: /media/films' } });
  await t.press(t.row('delete'));
  const line = t.q('#fs-row-delete code').textContent;
  const hide = t.q('#fs-row-delete [data-hide]');
  hide.focus();
  await t.press(hide);
  const gone = t.card('more');
  const onUndo = t.doc.activeElement === t.toasts[0].node.querySelector('button');
  /* As the toast does: it goes, then does what it was asked. */
  t.toasts[0].node.remove();
  t.doc.body.focus();
  await t.toasts[0].action.onClick();
  await t.settle();
  return { line, gone, back: t.card('more'), sent: t.puts(), onUndo, onRow: t.doc.activeElement === t.row('delete') };
}

async function webAddress() {
  const t = await open();
  await t.press(t.row('address'));
  const field = t.q('#fs-row-address [name="url"]');
  field.value = 'mediaman.example';
  await t.submit('address');
  const refused = { invalid: field.getAttribute('aria-invalid'), sent: t.puts().length };
  field.value = 'http://mediaman.example';
  await t.submit('address');
  return { refused, sent: t.puts(), more: t.card('more'), open: t.openRows() };
}

async function done() {
  const t = await open();
  await t.press(t.row('nzbget'));
  /* The pressed button was held off, and lost the keyboard. */
  t.doc.body.focus();
  t.bodies.nzbget.done('NZBGet is connected');
  await t.settle();
  const onRow = t.doc.activeElement === t.row('nzbget');
  /* A row that goes once it is done leaves the keyboard on one that stays. */
  await t.press(t.row('address'));
  t.q('#fs-row-address [name="url"]').value = 'http://mediaman.example';
  t.q('#fs-row-address [name="url"]').focus();
  await t.submit('address');
  const at = t.doc.activeElement;
  return { onRow, gone: !t.row('address'), kept: t.root.contains(at) && at.className === 'fs-item__hd' };
}

async function unfinished() {
  const t = await open({ finished: false });
  return { answer: t.q('.ov-answer').hidden, dot: t.q('.conn-dot').className };
}

/* Back from another tab, where NZBGet was put right: the server says so once it reads it anew. */
async function back() {
  const d = nzbget([down('nzbget_down', 'nzbget')]);
  const t = await open({}, d, { 'POST /api/engine/downloading/reread': () => { d.problems = []; return { ok: true }; } });
  const left = t.card('left');
  t.doc.listeners.visibilitychange.forEach((fn) => fn({}));
  await t.settle();
  return { left, then: t.card('left') };
}

async function addressed() {
  const t = await open();
  await t.emit('settings/overview/email');
  const first = t.openRows();
  const link = t.q('#fs-row-email a').getAttribute('href');
  await t.emit('settings/overview/nzbget');
  return { first, link, then: t.openRows() };
}

/* NZBGet was well a while ago: before it answers now, and as it then turns out to be down. */
async function lastWell() {
  let answer;
  const t = await open({}, new Promise((done) => { answer = done; }), {}, { known: nzbget([]), well: true });
  const first = said(t);
  answer(nzbget([down('nzbget_down', 'nzbget')]));
  await t.settle();
  return { first, then: said(t) };
}

const nzbgetDown = () => nzbget([down('nzbget_down', 'nzbget')]);
const NEVER = new Promise(() => {});

/* What is said, and where NZBGet's row stands and what it shows. */
function said(t) {
  const retry = t.q('.ov-answer button');
  const row = t.row('nzbget');
  return {
    answer: t.q('[data-answer]').textContent,
    retry: retry && !retry.hidden ? retry.textContent : null,
    left: t.card('left'), on: t.card('on'),
    line: row && row.querySelector('.fs-item__s').textContent,
    mark: row && ['ok', 'now', 'bad', 'wait'].filter((s) => row.querySelector('.fs-mark.is-' + s)).join(''),
    ticks: t.root.querySelectorAll('.fs-mark.is-ok').length,
    blank: t.root.querySelectorAll('.fs-mark.is-wait').length,
    arrows: t.root.querySelectorAll('[data-card="on"] .fs-item__c').length,
  };
}

async function sentWithThePage() {
  const t = await open({}, NEVER, {}, { known: nzbget([]), unread: true });
  return { shown: t.shown(), more: t.card('more'), ...said(t) };
}

async function healthy() {
  const t = await open({}, nzbget([]), {}, { known: nzbget([]) });
  return said(t);
}

async function knownFault() {
  const t = await open({}, NEVER, {}, { known: nzbgetDown(), unread: true });
  return said(t);
}

async function learned() {
  const t = await open({}, nzbgetDown(), {}, { known: nzbget([]) });
  const open_ = said(t);
  t.away();
  await t.emit('settings/overview');
  return { then: open_, again: said(t) };
}

/* The same, where the database too has something against downloading. */
async function knownFaultBesideFolders() {
  const folders = { code: 'no_folders', level: 'setup', about: 'library', text: 'x' };
  const t = await open({}, NEVER, {}, { known: nzbget([down('nzbget_down', 'nzbget'), folders]), unread: true });
  return said(t);
}

/* A fault kept from before, where downloading then cannot be read. */
async function knownFaultUnread() {
  const t = await open({}, { fail: { status: 500 } }, {}, { known: nzbgetDown() });
  return said(t);
}

async function recovered() {
  const t = await open({}, nzbget([]), {}, { known: nzbgetDown() });
  return said(t);
}

async function stillDown() {
  const t = await open({}, nzbgetDown(), {}, { known: nzbgetDown() });
  return said(t);
}

async function pressedUnanswered() {
  let answer;
  const t = await open({}, new Promise((done) => { answer = done; }), {}, { known: nzbget([]) });
  await t.press(t.row('nzbget'));
  const before = t.openRows();
  answer(nzbget([]));
  await t.settle();
  return { before, after: t.openRows() };
}

async function stateUnread() {
  const t = await open({}, nzbget([]), {}, { known: nzbget([]), fails: true });
  const failed = said(t);
  t.server.fails = false;
  await t.press(t.q('.ov-answer button'));
  return { failed, again: said(t) };
}

async function downloadingUnread() {
  const t = await open({}, { fail: { status: 500 } }, {}, { known: nzbget([]) });
  /* The mark downloading's own line reads to say the same. */
  return { ...said(t), marked: t.q('.conn-dot').classList.contains('lost') };
}

/* A fault that ends while the page stays open, and one it is not looked at meanwhile. */
async function stayedOpen() {
  const d = nzbget([down('nzbget_down', 'nzbget')]);
  const t = await open({}, d, {}, { known: nzbget([]) });
  const reads = () => t.calls.filter((c) => c[1] === '/api/setup/state').length;
  const out = { bad: said(t).answer, armed: t.timers().length };
  t.doc.hidden = true;
  await t.tick();
  out.unseen = reads();
  t.doc.hidden = false;
  t.doc.listeners.visibilitychange.forEach((fn) => fn({}));
  await t.settle();
  const before = reads();
  d.problems = [];
  await t.tick();
  return { ...out, more: reads() - before, then: said(t).answer, left: t.timers().length };
}

const markOf = (t, name) => [t.row(name).querySelector('.fs-item__s').textContent,
  ['ok', 'now', 'bad', 'wait'].filter((s) => t.row(name).querySelector('.fs-mark.is-' + s)).join('')];

/* Plex and TMDB as they were kept, and as they answer now. */
async function keptAnswers() {
  const libraries = [{ name: 'Films', on: true, seen: true }];
  const never = { 'GET /api/setup/libraries': NEVER, 'POST /api/settings/test/tmdb?auto=1': NEVER };
  const of = async (kept, answers) => { const t = await open({}, nzbget([]), answers, { known: nzbget([]), kept }); return t; };
  const two = (t) => [markOf(t, 'plex'), markOf(t, 'tmdb')];
  const old = await of({ plex: { ok: true, name: 'Attic Box', libraries, days: 3 }, tmdb: { ok: true, days: 1 } }, never);
  const none = await of({}, never);
  const reads = none.calls.filter((c) => c[1] === '/api/setup/state').length;
  const refused = await of({}, { ...never, 'GET /api/setup/libraries': { fail: { status: 502, error: 'plex_refused' } } });
  const heals = await of({ tmdb: { ok: false, error: 'timeout', message: 'Slow.' } }, never);
  const failing = markOf(heals, 'tmdb');
  heals.doc.listeners['mm:service-answered'].forEach((fn) => fn({ detail: { service: 'tmdb', answer: { ok: true } } }));
  return { old: two(old), none: two(none), reads, refused: [markOf(refused, 'plex'), refused.heard], heals: [failing, markOf(heals, 'tmdb')] };
}

/* The requests for Plex and TMDB get no answer from either: mediaman itself is away, or turns them down. */
async function notAsked() {
  const lost = { fail: { status: 0, error: 'network_error', data: {} } };
  const limited = { fail: { status: 429, error: 'too_many_requests', data: { ok: false, error: 'too_many_requests' } } };
  const answers = { 'GET /api/setup/libraries': lost, 'POST /api/settings/test/tmdb?auto=1': limited };
  const two = (t) => [markOf(t, 'plex'), markOf(t, 'tmdb')];
  const asks = (t) => t.calls.filter((c) => c[1] === '/api/settings/test/tmdb?auto=1').length;
  const none = await open({}, nzbget([]), answers, { known: nzbget([]), kept: {} });
  const first = { rows: two(none), answer: none.q('[data-answer]').textContent, heard: none.heard.length, asks: asks(none) };
  await none.tick();
  const kept = await open({}, nzbget([]), answers, { known: nzbget([]) });
  const before = two(kept);
  kept.doc.listeners['mm:service-answered'].forEach((fn) => fn({ detail: { service: 'plex', answer: { ok: false, status: 0, error: 'network_error' } } }));
  return { ...first, again: asks(none), kept: before, pressed: two(kept) };
}

const scenarios = { notAsked, lastWell, stayedOpen, keptAnswers, knownFaultUnread, knownFaultBesideFolders, recovered, stillDown, sentWithThePage, healthy, knownFault, learned, pressedUnanswered, stateUnread, downloadingUnread, words: async () => words(), cards, putOff, done, webAddress, unfinished, addressed, back };
(async () => {
  const out = {};
  /* One that breaks says so under its own name and leaves the others to run. */
  for (const [name, run] of Object.entries(scenarios)) out[name] = await run().catch((e) => ({ broke: String((e && e.stack) || e) }));
  process.stdout.write(JSON.stringify(out));
})();
