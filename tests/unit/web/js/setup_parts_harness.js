// Drives the Plex, TMDB and library parts of setup (js/setup/) as a person would, against made-up
// answers, and prints what each saw as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const { load } = require('./setup_dom');

const fixtures = JSON.parse(fs.readFileSync(path.join(__dirname, 'setup_fixtures.json'), 'utf8'));

const FILES = ['setup/ui.js', 'setup/plex.js', 'setup/tmdb.js', 'setup/library.js', 'setup/nzbget.js'];
const copy = (o) => JSON.parse(JSON.stringify(o));
const refusal = (error, message, extra) => ({ fail: { error, message, status: 400, data: { message, ...extra }, ...extra } });

/* A paste, or a key, as a browser takes it: over the selection, or at the end with none. */
function enter(t, field, text, inputType = 'insertFromPaste') {
  if (field.readOnly) return;
  field.focus();
  if (inputType === 'insertFromPaste') t.page.fire(t.page.doc, field, 'paste');
  const [from, to] = field.selected || [field.value.length, field.value.length];
  field.value = field.value.slice(0, from) + text + field.value.slice(to);
  field.selected = null;
  t.page.fire(t.page.doc, field, 'input', { inputType, data: inputType === 'insertText' ? text.slice(-1) : null });
}

/* The field, told what of it `select()` picks out. */
function selectable(field) {
  field.select = () => { field.selected = [0, field.value.length]; };
  return field;
}

/* Answers in turn, the last one for ever after. */
function inTurn(...answers) {
  return () => {
    const next = answers.length > 1 ? answers.shift() : answers[0];
    return next && next.fail ? { then: (ok, no) => no(next.fail) } : copy(next);
  };
}

/* One part's row, open, on a page whose reads answer as `answers` says. */
async function open(part, o = {}) {
  const state = copy(fixtures.state[o.state || 'plex_connected']);
  Object.assign(state, o.over || {});
  const answers = {
    'GET /api/setup/state': () => copy(state),
    'GET /api/setup/import': () => copy(o.job === undefined ? { job: null, elsewhere: null } : o.job),
    ...o.answers,
  };
  const page = load(FILES, answers);
  const { MM, doc, click, fire, settle } = page;
  const ctx = MM.setup.context('setup');
  const done = [];
  ctx.done = (name, note) => done.push([name, note === undefined ? null : note]);
  await ctx.reload();
  await settle();
  const row = new MM.setup.Row({ name: part, onPress() {} });
  doc.body.appendChild(row.el);
  row.open(ctx, o.open || {});
  await settle();
  const form = () => row.body.box.lastElementChild;
  const q = (s) => form().querySelector(s);
  const all = (s) => form().querySelectorAll(s);
  const t = {
    page, ctx, row, done, state, form, q, all,
    stage: () => row.body.stage,
    words: () => form().textContent,
    sent: (method, url) => page.calls.filter((c) => c[0] === method && c[1] === url).map((c) => (c.length > 2 ? copy(c[2]) : null)),
    async press(selector) { click(doc, q(selector)); await settle(); },
    async submit() { fire(doc, form(), 'submit'); await settle(); },
    async type(name, value, event = 'input') { const i = q('[name="' + name + '"]'); i.value = value; fire(doc, i, event); await settle(); },
    async tick() { await page.tick(); await settle(); },
    value: (name) => q('[name="' + name + '"]').value,
    help: (name) => q('[data-field="' + name + '"] .fs-help').textContent,
    invalid: (name) => q('[name="' + name + '"]').getAttribute('aria-invalid') === 'true',
  };
  return t;
}

function fakeTab() {
  const tab = { closed: false, sent: [], close() { tab.closed = true; } };
  tab.document = {
    documentElement: { style: {} },
    body: { style: {}, appendChild() {} },
    createElement: () => ({ click() { tab.sent.push(this.href); } }),
  };
  return tab;
}

const SERVERS = [{ n: 0, name: 'Attic Box', version: '1.41.0.8992-8463ad060' }, { n: 1, name: 'Shed Server', version: null }];
const signIn = (state, extra) => ({ id: 's1', state, servers: SERVERS, server: null, version: null, reason: null, tried: null, ...extra });
const libraries = (name) => fixtures.libraries[name];

/* The library part with a finished job of `kind` and what it came to. */
function cameTo(kind, state, summary, answers, jobState = 'done') {
  const sum = { series: 0, movies: 0, wanted: 0, skipped_total: 0, skipped_why: null, ...summary };
  return open('library', {
    state,
    answers,
    job: { job: { id: 'j1', kind, state: jobState, phase: '', done: 0, total: 0, summary: sum, error: null }, elsewhere: null },
  });
}
const asked = (state, error, more) => ({ job: { id: 'j1', kind: 'arr', state, phase: '', done: 0, total: 0, summary: null, error, ...more }, elsewhere: null });
/* The folders at `paths`, of the series app, or of one said as [path, app]. */
const lostFolders = (...paths) => asked('failed', {
  code: 'missing_roots', message: 'Not here.',
  folders: paths.map((p) => (Array.isArray(p) ? { path: p[0], app: p[1] } : { path: p, app: 'sonarr' })),
}, { held: true });
const never = { skipped_total: 0, skipped_why: null, partial_total: 0 };

const scenarios = {
  // NZBGet's row opened on what was told of downloading without asking NZBGet.
  async nzbgetUnasked() {
    const t = await open('nzbget', { answers: { 'GET /api/engine/downloading': { checking: true, nzbget: { id: 1 }, indexers: [], problems: [] } } });
    return t.stage();
  },

  async twoServers() {
    const t = await open('plex', {
      state: 'nothing_connected',
      answers: {
        'POST /api/setup/plex/pin': { id: 's1', url: 'https://app.plex.tv/auth#x', expires_in: 900 },
        'GET /api/setup/plex/pin/s1': inTurn(signIn('choose'), signIn('choose', { reason: 'unreachable', tried: 'Shed Server' }), signIn('ok', { server: 'Attic Box' })),
        'POST /api/setup/plex/pin/s1/server': inTurn(signIn('testing')),
        'GET /api/setup/libraries?counts=1': libraries('found'),
      },
    });
    const tab = fakeTab();
    const opened = [];
    t.page.win.open = () => { opened.push(t.page.calls.length); return tab; };
    const before = t.page.calls.length;
    await t.submit();
    await t.tick();
    const choose = { stage: t.stage(), picks: t.all('.fs-pick').map((p) => p.textContent) };
    await t.press('[data-server="1"]');
    await t.tick();
    const refused = { stage: t.stage(), said: t.q('.fs-msg b').textContent, picks: t.all('.fs-pick').filter((p) => !p.disabled).length };
    await t.press('[data-server="0"]');
    await t.tick();
    await t.tick();
    return { openedBeforeAsking: opened[0] === before, sentTo: tab.sent, choose, refused, chosen: t.sent('POST', '/api/setup/plex/pin/s1/server'), after: t.stage() };
  },

  async blocked() {
    const t = await open('plex', { state: 'nothing_connected', answers: { 'POST /api/setup/plex/pin': { id: 's1', url: 'https://app.plex.tv/auth#x' } } });
    t.page.win.open = () => null;
    await t.submit();
    return { stage: t.stage(), words: t.words() };
  },

  async byAddress() {
    const t = await open('plex', {
      state: 'nothing_connected',
      open: { stage: 'hand' },
      answers: {
        'POST /api/settings/test/plex': inTurn(refusal('auth_failed', 'Plex refused the token.'), { ok: true, name: 'Attic Box' }),
        'PUT /api/settings': { ok: true },
        'GET /api/setup/libraries?counts=1': libraries('found'),
      },
    });
    await t.type('addr', '192.168.1.20:32400');
    await t.type('tok', 'not-the-token');
    await t.submit();
    const refused = { invalid: t.invalid('tok'), address: t.value('addr'), saves: t.sent('PUT', '/api/settings').length };
    await t.type('tok', 'the-token');
    const field = t.q('[name="tok"]');
    await t.submit();
    return { refused, saved: t.sent('PUT', '/api/settings'), tokenLeft: field.value, stage: t.stage() };
  },

  async secondTry() {
    const t = await open('plex', {
      state: 'nothing_connected',
      open: { stage: 'hand' },
      answers: { 'POST /api/settings/test/plex': inTurn(refusal('connection_refused', 'No.'), refusal('auth_failed', 'No.')) },
    });
    await t.type('addr', '192.168.1.20:3240');
    await t.type('tok', 'not-the-token');
    await t.submit();
    const first = [t.invalid('addr'), t.invalid('tok')];
    await t.submit();
    return { first, then: [t.invalid('addr'), t.invalid('tok')], address: t.help('addr') };
  },

  async lostFolder() {
    const t = await open('plex', {
      state: 'plex_no_folders',
      answers: {
        'GET /api/setup/libraries?counts=1': libraries('folder_not_seen'),
        'POST /api/setup/libraries': libraries('saved_reading'),
      },
    });
    const cartoons = t.all('.fs-lib')[2].querySelector('.tog');
    t.page.fire(t.page.doc, cartoons, 'keydown', { key: ' ' });
    const lead = t.q('[data-takes]').textContent;
    const kind = t.all('.fs-lib')[1].querySelector('select');
    kind.value = 'anime';
    t.page.fire(t.page.doc, kind, 'change');
    const changed = t.q('[data-takes]').textContent;
    await t.submit();
    const refused = { invalid: t.invalid('at2'), sent: t.sent('POST', '/api/setup/libraries').length };
    await t.type('at2', '/media/telly');
    await t.submit();
    return { lead, changed, off: cartoons.getAttribute('aria-checked'), refused, sent: t.sent('POST', '/api/setup/libraries'), done: t.done };
  },

  // What there is to know of the folders chosen is said as they are saved, and nothing is asked.
  async saidOfFolders() {
    const save = async (said) => {
      const t = await open('plex', {
        state: 'plex_no_folders',
        answers: {
          'GET /api/setup/libraries?counts=1': libraries('found'),
          'POST /api/setup/libraries': { ...libraries('saved_reading'), said },
        },
      });
      const told = [];
      t.page.win.UIFeedback = { toast: (words) => told.push(words) };
      await t.submit();
      return { t, told };
    };
    const empty = await save(['Your library folders are empty now.']);
    const faulty = await save(['The library folder /media/films isn’t connected.']);
    const stays = { told: faulty.told, done: faulty.t.done.length, shown: faulty.t.q('.fs-msg span').textContent };
    await faulty.t.press('[data-continue]');
    return { empty: { told: empty.told, done: empty.t.done.length }, faulty: { ...stays, after: faulty.t.done.length } };
  },

  async overlap() {
    const t = await open('plex', {
      state: 'plex_no_folders',
      answers: {
        'GET /api/setup/libraries?counts=1': libraries('folder_not_seen'),
        'POST /api/setup/libraries': refusal('overlap', 'This folder is inside another library’s folder, or holds it.', { at: '1' }),
      },
    });
    await t.type('at2', '/media/telly');
    await t.submit();
    return { field: t.value('at1'), why: t.help('at1'), invalid: t.invalid('at1'), typed: t.value('at2'), done: t.done };
  },

  async namesAreWords() {
    const got = copy(libraries('found'));
    got.libraries[0].name = '<img src=x>';
    const t = await open('plex', { answers: { 'GET /api/setup/libraries?counts=1': got } });
    return { images: t.all('img').length, name: t.q('.fs-lib__n').textContent };
  },

  async pastedToken() {
    const token = 'eyJ' + 'a'.repeat(200);
    const t = await open('tmdb', { answers: { 'POST /api/settings/test/tmdb': { ok: true }, 'PUT /api/settings': { ok: true } } });
    await t.type('tok', '0123456789abcdef0123456789abcdef');
    await t.tick();
    const short = { why: t.help('tok'), checks: t.sent('POST', '/api/settings/test/tmdb').length };
    await t.type('tok', '');
    const field = t.q('[name="tok"]');
    await t.type('tok', token);
    await t.tick();
    const checked = t.sent('POST', '/api/settings/test/tmdb');
    const saved = t.sent('PUT', '/api/settings');
    await t.tick();
    return { token, short, checked, saved, left: field.value, done: t.done };
  },

  async refusedToken() {
    const t = await open('tmdb', { answers: { 'POST /api/settings/test/tmdb': refusal('auth_failed', 'The service rejected the credentials.') } });
    const token = 'eyJ' + 'b'.repeat(100);
    await t.type('tok', token);
    await t.tick();
    return { kept: t.value('tok') === token, invalid: t.invalid('tok'), saves: t.sent('PUT', '/api/settings').length, done: t.done };
  },

  // One token pasted over a refused one, all of one length, told as a paste or as nothing at all.
  async pastedOver() {
    const t = await open('tmdb', { answers: { 'POST /api/settings/test/tmdb': refusal('auth_failed', 'The service rejected the credentials.') } });
    const field = selectable(t.q('[name="tok"]'));
    const paste = async (letter, extra) => {
      enter(t, field, 'eyJ' + letter.repeat(100), extra && extra.inputType);
      await t.tick();
      return t.sent('POST', '/api/settings/test/tmdb').length;
    };
    return { first: await paste('b'), over: await paste('c', { inputType: 'insertFromPaste' }), untold: await paste('d'),
      again: await paste('d', { inputType: 'insertFromPaste' }), typed: await paste('e', { inputType: 'insertText', data: 'e' }) };
  },

  // Something entered while the first token is being checked, whose answer is late: refused,
  // taken, or taken and the save of it under way.
  async pastedWhileChecking() {
    const old = 'eyJ' + 'o'.repeat(100), token = 'eyJ' + 'n'.repeat(100);
    const run = async (late, during, text = token, inputType) => {
      let answer;
      const held = new Promise((ok, no) => { answer = late === 'refused' ? () => no(refusal('auth_failed', 'Rejected.').fail) : () => ok({ ok: true }); });
      const t = await open('tmdb', { answers: {
        'POST /api/settings/test/tmdb': (body) => (during === 'test' && body.tmdb_read_token === old ? held : { ok: true }),
        'PUT /api/settings': (body) => (during === 'save' && body.tmdb_read_token === old ? held : { ok: true }),
      } });
      const field = selectable(t.q('[name="tok"]'));
      enter(t, field, old);
      await t.tick();
      const read = t.sent('GET', '/api/setup/state').length;
      enter(t, field, text, inputType);
      await t.tick();
      answer();
      await t.tick();
      await t.tick();
      const sent = (method, url) => t.sent(method, url).map((b) => ({ [old]: 'old', [token]: 'new' })[b.tmdb_read_token]);
      return { checked: sent('POST', '/api/settings/test/tmdb'), saved: sent('PUT', '/api/settings'),
        invalid: t.invalid('tok'), said: t.help('tok'), left: field.value, done: t.done.length,
        reread: t.sent('GET', '/api/setup/state').length > read };
    };
    return { refused: await run('refused', 'test'), taken: await run('taken', 'test'), saving: await run('taken', 'save'),
      twice: await run('taken', 'test', old), key: await run('taken', 'test', 'x', 'insertText') };
  },

  // While a token is checked a click drops the selection, then another is pasted; or a key slips
  // over the selected token and TMDB refuses it.
  async touchedWhileChecking() {
    const old = 'eyJ' + 'o'.repeat(100), token = 'eyJ' + 'n'.repeat(100);
    const run = async (act) => {
      let refuse;
      const held = new Promise((ok, no) => { refuse = () => no(refusal('auth_failed', 'Rejected.').fail); });
      const t = await open('tmdb', { answers: {
        'POST /api/settings/test/tmdb': (body) => (body.tmdb_read_token === old ? held : { ok: true }),
        'PUT /api/settings': { ok: true },
      } });
      const field = selectable(t.q('[name="tok"]'));
      enter(t, field, old);
      await t.tick();
      await act(t, field);
      refuse();
      await t.tick();
      await t.tick();
      const named = (b) => ({ [old]: 'old', [token]: 'new' })[b.tmdb_read_token] || b.tmdb_read_token;
      return { checked: t.sent('POST', '/api/settings/test/tmdb').map(named), left: named({ tmdb_read_token: field.value }) };
    };
    return {
      clicked: await run(async (t, field) => { field.selected = null; enter(t, field, token); await t.tick(); }),
      key: await run(async (t, field) => { enter(t, field, 'x', 'insertText'); await t.tick(); }),
      corrected: await run(async (t, field) => { enter(t, field, token, 'insertText'); await t.tick(); }),
    };
  },

  async typedToken() {
    const t = await open('tmdb', { answers: { 'POST /api/settings/test/tmdb': { ok: true }, 'PUT /api/settings': { ok: true } } });
    const token = 'eyJ' + 'c'.repeat(60);
    for (let i = 1; i <= token.length; i += 1) {
      await t.type('tok', token.slice(0, i));
      await t.tick();
    }
    const typing = t.sent('POST', '/api/settings/test/tmdb').length;
    await t.submit();
    return { typing, entered: t.sent('POST', '/api/settings/test/tmdb').length };
  },

  async whereItOpens() {
    const job = (kind, state, error) => ({ job: { id: 'j1', kind, state, phase: '', done: 0, total: 0, summary: {}, error: error || null }, elsewhere: null });
    const table = {
      connecting: ['tmdb_connected', job('arr', 'running')],
      folderNotFound: ['tmdb_connected', job('arr', 'failed', { code: 'missing_roots', message: 'Not here.', folders: [{ path: '/tv', app: 'sonarr' }] })],
      moving: ['tmdb_connected', job('arr', 'applying')],
      moved: ['library_moved', job('arr', 'done')],
      adopting: ['library_reading', job('plex', 'running')],
      cancelledHalfway: ['tmdb_connected', job('arr', 'failed', { code: 'cancelled', message: 'Stopped.' })],
      aDayLaterMoved: ['library_moved'],
      readStillOwed: ['overview_read_still_owed'],
      empty: ['library_empty'],
      onlyAScan: ['tmdb_connected', job('scan', 'running')],
      elsewhere: ['tmdb_connected', { job: null, elsewhere: { kind: 'arr', state: 'applying' } }],
      moveClosed: ['overview_two_left', undefined, { library: { state: 'ask', open: false, apps: [], read: true } }],
    };
    const seen = {};
    for (const [name, [state, answer, over]] of Object.entries(table)) {
      const t = await open('library', { state, job: answer, over });
      seen[name] = t.stage();
    }
    return seen;
  },

  /* A key that is refused, put right and tried again, and what is left once all has come. */
  async refusedKey() {
    const job = { job: null, elsewhere: null };
    const t = await open('library', {
      state: 'tmdb_connected',
      over: { library: { state: 'ask', open: true, apps: ['sonarr', 'radarr'], unfound: 0, unread: 0 } },
      job,
      open: { stage: 'form' },
      answers: {
        'POST /api/setup/import/app': () => {
          job.job = asked('running', null).job;
          return { id: 'j1' };
        },
      },
    });
    const stored = [];
    for (const name of ['localStorage', 'sessionStorage']) t.page.win[name] = { setItem: (k, v) => stored.push(v), getItem: () => null };
    await t.type('url0', '192.168.1.20:8000/settings/general');
    await t.type('key0', 'key-one');
    await t.type('url1', '192.168.1.20:8001');
    await t.type('key1', 'key-two');
    await t.submit();
    const started = { sent: t.sent('POST', '/api/setup/import/app'), stage: t.stage() };
    Object.assign(job.job, { state: 'failed', error: { code: 'not_identified', message: 'That key was refused. Copy it again.', at: 1, field: 'key' } });
    await t.tick();
    await t.tick();
    const typed = () => ['url0', 'key0', 'url1', 'key1'].map((name) => t.value(name));
    const refused = { stage: t.stage(), typed: typed(), why: t.help('key1'), invalid: [t.invalid('key0'), t.invalid('key1')] };
    await t.type('key1', 'key-three');
    await t.submit();
    Object.assign(job.job, { state: 'done', error: null, summary: { series: 2, movies: 3, wanted: 0, ...never, skipped_total: 1 } });
    await t.tick();
    await t.tick();
    const some = { stage: t.stage(), keyLeft: '' };
    /* What stayed is brought over again with what was typed. */
    await t.press('[data-bring]');
    some.keyLeft = t.value('key1');
    await t.submit();
    Object.assign(job.job, { state: 'done', error: null, summary: { series: 2, movies: 3, wanted: 0, ...never } });
    await t.tick();
    await t.tick();
    const came = t.done.length > 0;
    t.row.shut();
    t.row.open(t.ctx, { stage: 'form' });
    await t.page.settle();
    return { started, refused, some, came, after: typed(), stored };
  },
  async lostRoot() {
    const t = await open('library', {
      state: 'tmdb_connected',
      job: lostFolders('/srv/tv'),
      answers: { 'POST /api/setup/import/j1/map': { id: 'j1' } },
    });
    const url = '/api/setup/import/j1/map';
    const lost = { stage: t.stage(), example: t.q('[name="map0"]').getAttribute('placeholder'), asked: t.all('input').length, words: t.words() };
    await t.submit();
    const lookedAgain = t.sent('POST', url);
    t.row.body.go('folders');
    await t.type('map0', 'media/telly');
    await t.submit();
    const relative = { invalid: t.invalid('map0'), sent: t.sent('POST', url).length };
    await t.type('map0', '/media/telly');
    await t.submit();
    return { lost, lookedAgain, relative, sent: t.sent('POST', url).pop() };
  },
  /* Two apps whose folders have one name, one of them on Windows too. */
  async sameName() {
    const t = await open('library', {
      state: 'tmdb_connected',
      job: lostFolders(['/media', 'sonarr'], ['/media', 'radarr'], ['D:\\Films', 'radarr']),
      answers: { 'POST /api/setup/import/j1/map': { id: 'j1' } },
    });
    const lines = t.all('.fs-line__t').map((l) => [l.querySelector('code').textContent, l.querySelector('small').textContent]);
    const examples = t.all('input').map((i) => i.getAttribute('placeholder'));
    await t.type('map0', '/lib/shows');
    await t.type('map1', '/lib/films');
    await t.type('map2', '/lib/more');
    await t.submit();
    return { lines, examples, sent: t.sent('POST', '/api/setup/import/j1/map').pop() };
  },
  async refusedFolder() {
    const job = lostFolders('/movies', '/tv');
    const t = await open('library', {
      state: 'tmdb_connected',
      job,
      answers: {
        'POST /api/setup/import/j1/map': () => {
          job.job = asked('running', null).job;
          return { id: 'j1' };
        },
      },
    });
    await t.type('map0', '/media/films');
    await t.type('map1', '/media/telly');
    await t.submit();
    const during = t.stage();
    job.job = lostFolders('/tv').job;
    await t.tick();
    await t.tick();
    return { during, stage: t.stage(), typed: t.value('map0'), invalid: t.invalid('map0'), fields: t.all('input').length };
  },
  async stopped() {
    const job = asked('applying', null, { phase: 'Adding titles', done: 412, total: 1326 });
    const t = await open('library', {
      state: 'tmdb_connected',
      job,
      answers: { 'POST /api/setup/import/j1/cancel': null },
    });
    const at = t.q('[data-n]').textContent;
    await t.press('[data-stop]');
    await t.tick();
    const waiting = t.stage();
    Object.assign(job.job, { state: 'failed', error: { code: 'cancelled', message: 'Stopped.', begun: true } });
    await t.tick();
    await t.tick();
    const words = t.words();
    const later = await open('library', { state: 'tmdb_connected', job: { job: null, elsewhere: null, last: { cut_short: false, stopped: true, moved: never } } });
    const hangs = await open('library', { state: 'tmdb_connected', job: asked('running', null), answers: { 'POST /api/setup/import/j1/cancel': null } });
    await hangs.press('[data-stop]');
    return { at, cancels: t.sent('POST', '/api/setup/import/j1/cancel').length, waiting, stage: t.stage(), words, later: later.words(), whileItHangs: hangs.stage() };
  },

  /* mediaman was started again while the page watched, and the page opened after it. */
  async restarted() {
    const job = asked('applying', null, { phase: 'Adding titles', done: 1, total: 9 });
    const t = await open('library', { state: 'tmdb_connected', job });
    job.job = null;
    await t.tick();
    await t.tick();
    const later = await open('library', { state: 'tmdb_connected', job: { job: null, elsewhere: null, last: { cut_short: true, moved: never } } });
    const over = { library: { ...copy(fixtures.state.library_moved.library), open: true, unfound: 0, unread: 0 } };
    const left = await open('library', { state: 'library_moved', over, job: { job: null, elsewhere: null, last: { cut_short: false, moved: { skipped_total: 3, skipped_why: 'no_tmdb', partial_total: 2 } } } });
    const plain = await open('library', { state: 'tmdb_connected' });
    return { watched: [t.stage(), t.words()], later: later.words(), left: left.words(), again: left.all('[data-bring]').map((b) => b.textContent), plain: plain.words() };
  },
  async leftBehind() {
    const summary = {
      series: 86, movies: 1239, wanted: 0, skipped_total: 3, skipped_why: null, partial_total: 0,
    };
    const t = await open('library', {
      state: 'library_one_app',
      job: { job: { id: 'j1', kind: 'arr', state: 'done', phase: '', done: 0, total: 0, summary, error: null }, elsewhere: null },
    });
    return { title: t.q('.fs-h2').textContent, words: t.words(), other: t.all('[data-bring]').map((b) => b.textContent) };
  },

  async brokeOff() {
    const message = 'The series app could not be reached (ConnectionError) after 3 tries. What was adopted before this is kept, each title whole; run it again to adopt the rest.';
    const t = await open('library', {
      state: 'tmdb_connected',
      job: { job: { id: 'j1', kind: 'arr', state: 'failed', phase: '', done: 0, total: 0, summary: null, error: { code: 'unreachable', message } }, elsewhere: null },
    });
    return { head: t.q('.fs-msg b').textContent, said: t.q('.fs-msg span').textContent };
  },

  async heldKeys() {
    const message = 'The move is not finished: a file is missing.';
    const job = { job: { id: 'j1', kind: 'arr', state: 'failed', phase: '', done: 0, total: 0, summary: null, held: true, error: { code: 'failed', message } }, elsewhere: null };
    const t = await open('library', {
      state: 'tmdb_connected',
      job,
      answers: {
        'POST /api/setup/import/j1/map': () => {
          job.job = { ...job.job, state: 'running', error: null, held: undefined };
          return { id: 'j1' };
        },
      },
    });
    await t.submit();
    return { sent: t.sent('POST', '/api/setup/import/j1/map'), started: t.sent('POST', '/api/setup/import/app').length, stage: t.stage(), keyFields: t.all('input').length };
  },

  async moreToCome() {
    const buttons = async (state, extra) => {
      const library = { ...copy(fixtures.state[state].library), open: true, ...extra };
      const t = await open('library', { state, over: { library } });
      return t.all('button').map((b) => b.textContent.trim()).filter(Boolean);
    };
    return {
      unfound: await buttons('library_from_plex', { unfound: 3 }),
      unfoundAfterAMove: await buttons('overview_two_left', { unfound: 3 }),
    };
  },

  async otherServer() {
    const got = { ...libraries('found'), other_server: true };
    const t = await open('plex', { state: 'plex_no_libraries', answers: { 'GET /api/setup/libraries?counts=1': got } });
    return t.words();
  },

  /* What the password box is told at a press that only looks, or only signs in. */
  async askedFor() {
    const asked = {};
    const record = (t, name) => { t.page.MM.reauth.run = (request, words) => { asked[name] = words || null; return request(); }; };
    const move = await open('library', { state: 'tmdb_connected', answers: { 'POST /api/setup/import/app': { id: 'j1' } } });
    await move.press('[data-bring]');
    await move.type('url0', '192.168.1.20:8989');
    await move.type('key0', 'made-up');
    record(move, 'bring');
    await move.submit();
    const plex = await open('plex', { state: 'nothing_connected', answers: { 'POST /api/setup/plex/pin': { id: 's1', url: 'https://app.plex.tv/auth#x' } } });
    record(plex, 'signIn');
    plex.page.win.open = () => fakeTab();
    await plex.submit();
    return asked;
  },

  async noOldApps() {
    const t = await open('library', { state: 'tmdb_connected', answers: { 'POST /api/setup/import/plex': { id: 'j1' } } });
    await t.press('[data-read]');
    return { sent: t.sent('POST', '/api/setup/import/plex'), done: t.done };
  },

  async stillOwed() {
    /* The first press is refused; the second is never answered. */
    let presses = 0;
    const t = await cameTo('plex', 'overview_read_still_owed', { series: 86, owed_total: 2, skipped_total: 1 }, {
      'POST /api/setup/import/plex': () => (presses++ ? new Promise(() => {}) : refusal('no_plex', 'Plex is not connected.')),
    });
    const seen = { button: t.q('[type="submit"]').textContent };
    await t.submit();
    seen.refused = t.q('[data-bad]').textContent;
    await t.submit();
    const button = t.q('[type="submit"]');
    return { ...seen, sent: t.sent('POST', '/api/setup/import/plex').length, working: [button.textContent, button.disabled] };
  },

  async oneOfEach() {
    const t = await cameTo('plex', 'overview_read_still_owed', { owed_total: 1 });
    /* The same library once the job is forgotten, as after a restart. */
    const later = await open('library', { state: 'overview_read_still_owed' });
    return { words: t.words(), later: later.words() };
  },

  /* A move of series of which all, some or none came. */
  async whatStayed() {
    const lost = (n) => ({ skipped_total: n, skipped_why: 'match' });
    const out = {};
    for (const [name, more] of [['nothing', { series: 0, ...lost(5) }], ['some', { series: 3, ...lost(2) }], ['all', { series: 5 }]]) {
      const after = await cameTo('arr', 'library_one_app', more);
      out[name] = { title: after.q('.fs-h2').textContent, after: after.words() };
    }
    const none = await cameTo('arr', 'tmdb_connected', {});
    await none.press('.btn--primary');
    out.otherAddress = none.stage();
    return out;
  },
  /* What a reading of Plex is told to have taken in, left out and still to read. */
  async plexRead() {
    const out = {};
    const read = async (name, summary, state = 'library_from_plex', held = true) => {
      const job = { job: { id: 'j1', kind: 'plex', state: 'done', phase: '', done: 0, total: 0, error: null, summary: { series: 0, movies: 0, skipped_total: 0, skipped_why: null, skipped_libraries: 0, owed_total: 0, ...summary } }, elsewhere: null };
      const t = await open('library', { state, job, over: { library: { ...fixtures.state[state].library, held, unfound: 0, unread: 0 } } });
      out[name] = t.words();
    };
    const lost = (n) => ({ skipped_total: n, skipped_why: 'match' });
    await read('all', { movies: 28, series: 2 });
    await read('some', { movies: 28, ...lost(10) });
    await read('everything', lost(10), 'library_from_plex', false);
    await read('library', { movies: 3, skipped_total: 1, skipped_why: 'files', skipped_libraries: 1 });
    await read('owed', { movies: 28, owed_total: 1 }, 'overview_read_still_owed');
    await read('noneRead', { owed_total: 1 }, 'overview_read_still_owed', false);
    return out;
  },

  async focusOfALongResult() {
    const t = await cameTo('arr', 'library_one_app', { series: 9, partial_total: 8 });
    t.row.body.focus();
    return { on: t.page.doc.activeElement.textContent };
  },

  async typedAndLeft() {
    const reopen = async (t) => { t.row.shut(); t.row.open(t.ctx, {}); await t.page.settle(); };
    const p = await open('plex', { state: 'nothing_connected' });
    await p.press('[data-go="hand"]');
    await p.type('addr', '192.168.1.20:32400');
    await p.type('tok', 'made-up');
    await reopen(p);
    await p.press('[data-go="hand"]');

    const m = await open('tmdb', {});
    await m.type('tok', 'eyJshort');
    await reopen(m);

    const l = await open('library', { state: 'tmdb_connected' });
    await l.press('[data-bring]');
    await l.type('url0', '192.168.1.20:8989');
    await l.type('key0', 'made-up');
    await reopen(l);
    await l.press('[data-bring]');
    return {
      plex: [p.value('addr'), p.value('tok')],
      tmdb: m.value('tok'),
      library: [l.value('url0'), l.value('key0')],
    };
  },

  async filesNotFound() {
    const over = { library: { state: 'reading', open: true, apps: [], unfound: 3, read: true, more: [] } };
    const later = await open('library', { state: 'library_reading', over });
    const now = await open('library', {
      state: 'library_reading',
      over,
      job: { job: { id: 'j1', kind: 'plex', state: 'done', phase: '', done: 1, total: 1, summary: { owed_total: 1, skipped_total: 0, skipped_libraries: 0 }, error: null }, elsewhere: null },
    });
    return { later: later.words(), now: now.words() };
  },

  async moveEnded() {
    const out = {};
    const summary = (more) => ({ series: 86, movies: 1240, wanted: 0, skipped_total: 0, skipped_why: null, partial_total: 0, ...more });
    for (const [name, more, apps] of [['clean', { wanted: 2 }], ['leftBehind', { skipped_total: 1 }], ['partly', { partial_total: 1 }], ['oneApp', {}, ['radarr']], ['filmsAfterSeries', { series: 0 }, ['radarr', 'sonarr']], ['nothingThere', { series: 0, movies: 0 }]]) {
      const job = { job: { id: 'j1', kind: 'arr', state: 'applying', phase: '', done: 0, total: 0, summary: null, error: null }, elsewhere: null };
      const library = { ...fixtures.state.library_moved.library, more: [], unfound: 0, unread: 0, open: true };
      if (apps) library.apps = apps;
      const t = await open('library', { state: 'library_moved', over: { library, finished: false }, job });
      Object.assign(job.job, { state: 'done', summary: summary(more) });
      await t.ctx.reload();
      await t.tick();
      await t.tick();
      const focused = t.page.doc.activeElement.textContent;
      out[name] = { done: t.done.slice(), stage: t.stage(), words: t.words(), focused: t.done.length ? null : focused };
      if (!t.done.length) {
        await t.press('[data-continue]');
        out[name].then = t.done;
      }
    }
    return out;
  },

  async switchedOn() {
    const out = {};
    for (const state of ['library_from_plex', 'library_moved']) {
      const library = { ...fixtures.state[state].library, held: true, unread: 1, unfound: 0, more: [] };
      const t = await open('library', { state, over: { library, finished: true }, answers: { 'POST /api/setup/import/plex': { id: 'j1' } } });
      const button = t.q('[type="submit"]');
      out[state] = { words: t.words(), button: button && button.textContent };
      await t.submit();
      out[state].sent = t.sent('POST', '/api/setup/import/plex').length;
    }
    return out;
  },

  async readNothing() {
    const seen = async (unfound) => {
      const over = { library: { state: 'plex', open: true, apps: [], unfound, held: false, read: true, more: [] } };
      const t = await open('library', { state: 'library_from_plex', over });
      return { words: t.words(), warns: t.all('.fs-msg').length, main: t.q('.btn--primary').textContent };
    };
    const over = { library: { state: 'plex', open: true, apps: [], unfound: 0, held: false, read: true, more: [] } };
    const last = { cut_short: false, moved: never, read: { skipped_total: 38, skipped_libraries: 0 } };
    const later = await open('library', { state: 'library_from_plex', over, job: { job: null, elsewhere: null, last } });
    return { empty: await seen(0), filesNotHere: await seen(3), noneTaken: later.words() };
  },
  async typedFolders() {
    const reopen = async (t) => { t.row.shut(); t.row.open(t.ctx, {}); await t.page.settle(); };
    const p = await open('plex', {
      state: 'plex_no_folders',
      answers: {
        'GET /api/setup/libraries?counts=1': libraries('folder_not_seen'),
        'POST /api/setup/libraries': refusal('overlap', 'This folder is inside another library’s folder.', { at: '1' }),
      },
    });
    await p.type('at2', '/media/telly');
    /* A field the page adds only once the server refuses its folder. */
    await p.submit();
    await p.type('at1', '/media/movies');
    await reopen(p);

    const job = lostFolders('/tv');
    const a = await open('library', { state: 'tmdb_connected', job });
    await a.type('map0', '/media/telly');
    await reopen(a);
    return { plex: [p.value('at1'), p.value('at2')], arr: a.value('map0') };
  },

  async plexNotReady() {
    const t = await open('library', { state: 'plex_no_folders' });
    return { disabled: t.q('[data-read]').disabled, words: t.q('[data-read]').textContent };
  },
};

(async () => {
  const out = {};
  /* One that breaks says so under its own name and leaves the others to run. */
  for (const [name, run] of Object.entries(scenarios)) out[name] = await run().catch((e) => ({ broke: String(e) }));
  process.stdout.write(JSON.stringify(out));
})();
