// Drives setup's NZBGet and indexer parts (setup/nzbget.js, setup/indexer.js) through setup/ui.js,
// with stand-ins for what saves, checks and words them, and prints what happened as JSON.
'use strict';
const { load } = require('./setup_dom');

const FIRST = { key: 'movie-501', kind: 'movie', title: 'Harbour Lights', year: 2019, poster_url: null };
const nzbget = (more) => ({ id: 1, url: 'http://192.168.1.20:6789', username: 'nzbget', has_password: true, ...more });
const problem = (code, more) => ({ code, level: 'stop', about: 'nzbget', id: null, kinds: [], path: null, ...more });
const NEWS = problem('nzbget_no_news');
const HISTORY = problem('nzbget_no_history');
const CATEGORY = problem('category_missing', { about: 'library', kinds: ['tv'], level: 'warn' });
const UNSEEN = problem('folder_unseen', { about: 'folder', kinds: ['movie'], path: '/data/films' });
const LIBRARIES = [{ kind: 'tv', category: 'mm-tv', dest_dir: '/media/telly/.mediaman-incoming/mm-tv', state: 'category_missing' }];
const downloading = (problems, more) => ({ problems, nzbget: nzbget(), indexers: [], libraries: LIBRARIES, ...more });

async function open(name, data, answers = {}, stubs = {}) {
  const state = { admin: true, mode: 'on', plex: { state: 'none' }, tmdb: false, library: { state: 'ask', open: true }, progress: { missing: [] }, first: FIRST };
  const world = { data };
  const page = load(['setup/state.js', 'setup/ui.js', 'setup/nzbget.js', 'setup/indexer.js', 'setup/title.js'], {
    'GET /api/setup/state': () => state,
    'GET /api/engine/downloading': () => world.data,
    'GET /api/setup/import': { job: null },
    'POST /api/downloads/movie-501/look': {},
    ...answers,
  });
  const { MM, win, doc } = page;
  win.location = { hostname: '192.168.1.20' };
  MM.settings = {
    downloadingWords: {
      KINDS: { movie: 'Films', tv: 'TV' },
      host: (url) => url.replace(/^https?:\/\//, ''),
      indexerLine: (row) => row.line,
      problem: (p) => ({
        title: 'title of ' + p.code, text: 'text of ' + p.code, todo: '',
        form: p.code === 'folder_unseen' ? { label: 'What mediaman calls ' + p.path, help: '', confirm: {}, again: 'Still not that folder.' } : null,
      }),
    },
    downloadingConnect: {
      split: (address) => {
        const m = /^(https?:\/\/[^/?]+)(\/[^?]*)?\?apikey=(\w+)$/.exec(address);
        return m ? { base_url: m[1], api_path: m[2] || '', api_key: m[3] } : null;
      },
      ...stubs,
    },
  };
  const toasts = [];
  win.UIFeedback = { confirm: () => Promise.resolve(world.confirm), toast: (words) => toasts.push(words), error: () => {} };

  const ctx = MM.setup.context('setup');
  ctx.state = state;
  ctx.downloading = data;
  const notes = [];
  ctx.done = (part, note) => notes.push(note);
  const row = new MM.setup.Row({ name, onPress() {} });
  doc.body.appendChild(row.el);
  row.open(ctx, {});

  const q = (s) => row.el.querySelector(s);
  const all = (s) => row.el.querySelectorAll(s);
  const t = {
    ...page, world, state, ctx, row, notes, toasts, q, all,
    stage: () => row.body.stage,
    field: (n) => q('[name="' + n + '"]'),
    help: (n) => q('[data-field="' + n + '"] .fs-help').textContent,
    press: async (s) => { page.click(doc, q(s)); await page.settle(); },
    submit: async () => { page.fire(doc, q('form'), 'submit'); await page.settle(); },
    // Lets every timer the stage set run, one after another.
    run: async () => { for (let i = 0; i < 8; i++) await page.tick(); },
    checks: () => all('.fs-checks > li').map((li) => li.className.replace('is-', '')),
    words: () => all('.fs-acts button').map((b) => b.textContent),
    sent: (method) => page.calls.filter((c) => c[0] === method).map((c) => c.slice(1)),
  };
  return t;
}

async function fourChecks() {
  const t = await open('nzbget', downloading([NEWS, HISTORY, CATEGORY]));
  const alone = await open('nzbget', downloading([CATEGORY]));
  return {
    stage: t.stage(), checks: t.checks(),
    fixes: t.all('.fs-fix').map((f) => f.textContent),
    copies: alone.all('[data-copy]').map((b) => b.getAttribute('data-copy')),
  };
}

// mediaman adds the categories by itself: the part waits for that, then for what is put right, unpressed.
async function setItUp() {
  const going = problem('category_missing', { about: 'library', kinds: ['tv'], level: 'wait', what: 'setting' });
  const refused = { ...CATEGORY, level: 'stop', what: 'nzbget_refused' };
  // Opened while it goes on, the check is sent at once.
  const t = await open('nzbget', downloading([going]), { 'POST /api/engine/downloading/check': downloading([going]) });
  await t.run();
  const last = t.all('.fs-checks > li')[3];
  const out = { during: [t.stage(), t.checks(), t.notes.length], row: last.textContent };
  t.world.data = downloading([refused]);
  await t.run();
  out.refused = [t.stage(), t.checks(), t.words()];
  t.world.data = downloading([], { nzbget: nzbget({ set: 'Added it.' }) });
  await t.run();
  await t.run();
  const busy = await open('nzbget', downloading([{ ...going, what: 'nzbget_busy' }]));
  return { ...out, posts: t.sent('POST'), notes: t.notes, busy: [busy.stage(), busy.all('.fs-fix').map((f) => f.textContent)] };
}

async function refusedLogin() {
  const t = await open('nzbget', downloading([problem('nzbget_login', { what: 'wrong' })]));
  const out = { checks: t.checks(), acts: t.words() };
  await t.press('[data-go="ask"]');
  return { ...out, under: t.help('password'), secret: t.field('password').value };
}

async function saveThatFails() {
  const asked = [];
  const after = downloading([], { nzbget: nzbget({ id: 7 }) });
  const t = await open('nzbget', downloading([], { nzbget: null }), {}, {
    nzbget: (typed, data) => {
      asked.push({ ...typed, client: data.nzbget && data.nzbget.id });
      return Promise.resolve({ data: after, id: 7, field: 'password', text: 'NZBGet refuses the login.', checked: true });
    },
  });
  t.world.data = after;
  const prefilled = [t.field('url').value, t.field('username').value];
  await t.submit();
  const bare = { asked: asked.length, under: t.help('password') };
  t.field('password').value = 'made-up';
  await t.submit();
  const out = { prefilled, bare, stage: t.stage(), secret: t.field('password').value, url: t.field('url').value, under: t.help('password') };
  await t.submit();
  return { ...out, asked };
}

// NZBGet does not have our folder: a person is asked the name it has for it.
async function blind() {
  const asks = { ...CATEGORY, level: 'stop', what: 'nzbget_blind', path: '/media/films' };
  const t = await open('nzbget', downloading([asks]), {
    'POST /api/engine/path-mappings': {}, 'POST /api/engine/downloading/check': () => t.world.data,
  });
  const label = t.q('[data-field="path"]').textContent;
  t.field('path').value = '/data/films';
  await t.submit();
  await t.run();
  return { label, acts: t.words(), post: t.sent('POST')[0], under: t.help('path'), copies: t.all('[data-copy]').length };
}

async function otherNames() {
  const lacking = [UNSEEN, problem('nzbget_paused'), problem('nzbget_renames', { level: 'warn', what: 'nzbget_refused' })];
  const lacks = (await open('nzbget', downloading(lacking))).words()[0];
  const t = await open('nzbget', downloading([UNSEEN]), {
    'POST /api/engine/path-mappings': {},
    'POST /api/engine/downloading/check': () => t.world.data,
  });
  t.field('path').value = 'films';
  await t.submit();
  const bare = t.help('path');
  const acts = t.words();
  t.field('path').value = '/media/films';
  await t.submit();
  await t.run();
  return { lacks, bare, acts, posts: t.sent('POST'), under: t.help('path'), notes: t.notes };
}

const saved = (more) => ({ id: 3, name: 'Example', base_url: 'https://indexer.example', api_path: '/api', enabled: true, has_key: true, line: ['ok', ''], ...more });

async function pasted() {
  const asked = [];
  const after = downloading([], { indexers: [saved()] });
  const t = await open('indexer', downloading([]), {}, {
    indexer: (typed) => {
      asked.push(typed);
      return Promise.resolve({ data: after, id: 3, field: null, text: '', checked: true });
    },
  });
  t.world.data = after;
  const address = t.field('address');
  address.value = 'https://indexer.example/newznab?apikey=abc123';
  t.fire(t.doc, address, 'input', { inputType: 'insertFromPaste' });
  const fields = [address.value, t.field('key').value];
  await t.submit();
  return { fields, asked, notes: t.notes, posts: t.sent('POST'), taken: t.field('key').value };
}

async function refusedKey() {
  const row = saved({ line: ['bad', 'Refuses your key'] });
  const after = downloading([problem('indexer_key', { about: 'indexer', id: 3 })], { indexers: [row] });
  const t = await open('indexer', downloading([]), {}, {
    indexer: () => Promise.resolve({ data: after, id: 3, field: 'key', text: 'It refuses your key.', checked: true }),
  });
  t.world.data = after;
  t.field('address').value = 'https://indexer.example';
  t.field('key').value = 'wrong';
  await t.submit();
  const out = { stage: t.stage(), address: t.field('address').value, key: t.field('key').value, under: t.help('key') };
  // Opened again another day, the broken one is what the row shows.
  const again = await open('indexer', after);
  return { ...out, reopened: again.stage(), reopenedUnder: again.help('key'), posts: t.sent('POST') };
}

async function silentIndexer() {
  const row = saved({ line: ['bad', 'Nothing answers'] });
  const after = downloading([problem('indexer_never', { about: 'indexer', id: 3 })], { indexers: [row] });
  const t = await open('indexer', downloading([]), {}, {
    indexer: () => Promise.resolve({ data: after, id: 3, field: 'address', text: 'Nothing answers there.', checked: true }),
  });
  t.world.data = after;
  t.field('address').value = 'https://indexer.example';
  t.field('key').value = 'k';
  t.field('key').focus();
  await t.submit();
  return t.doc.activeElement.getAttribute('name');
}

async function refusedPath() {
  const t = await open('indexer', downloading([]), {}, {
    indexer: () => Promise.resolve({ data: downloading([]), id: null, field: 'path', text: 'Nothing at that path.', needsPath: true, checked: false }),
  });
  t.field('address').value = 'https://indexer.example/newznab?apikey=abc123';
  t.fire(t.doc, t.field('address'), 'input', { inputType: 'insertFromPaste' });
  await t.submit();
  return { values: ['address', 'key', 'path'].map((n) => t.field(n) && t.field(n).value), under: t.field('path') && t.help('path') };
}

async function removal() {
  const data = downloading([], { indexers: [saved(), saved({ id: 4, name: 'Second' })] });
  const t = await open('indexer', data, { 'DELETE /api/engine/indexers/3': () => { t.world.data = downloading([], { indexers: [saved({ id: 4, name: 'Second' })] }); return {}; } });
  t.world.confirm = false;
  await t.press('[data-remove="3"]');
  const kept = t.sent('DELETE').length;
  t.world.confirm = true;
  await t.press('[data-remove="3"]');
  return { kept, deleted: t.sent('DELETE'), left: t.all('.fs-line').length, toasts: t.toasts };
}

const reopen = async (t) => { t.row.shut(); t.row.open(t.ctx, {}); await t.settle(); };

async function typedAndLeft() {
  const after = downloading([], { indexers: [saved()] });
  const asked = [];
  const n = await open('nzbget', downloading([], { nzbget: null }), {}, {
    nzbget: () => Promise.resolve({ data: downloading([]), id: 7, field: null, text: '', checked: true }),
  });
  const type = (t, name, value) => { t.field(name).value = value; t.fire(t.doc, t.field(name), 'input'); };
  type(n, 'url', 'http://nas.example:6789');
  type(n, 'password', 'made-up');
  await reopen(n);
  const client = [n.field('url').value, n.field('username').value, n.field('password').value];

  const i = await open('indexer', downloading([]), {}, {
    indexer: (typed) => { asked.push(typed); return Promise.resolve({ data: after, id: 3, field: null, text: '', checked: true }); },
  });
  i.field('address').value = 'https://indexer.example/newznab?apikey=abc123';
  i.fire(i.doc, i.field('address'), 'input', { inputType: 'insertFromPaste' });
  await reopen(i);
  const indexer = [i.field('address').value, i.field('key').value];
  i.world.data = after;
  await i.submit();
  // Saved now, so the form to add another starts empty.
  await reopen(i);
  await i.press('[data-go="ask"]');
  const next = [i.field('address').value, i.field('key').value];
  // Cancel throws away what was typed.
  i.field('address').value = 'https://other.example';
  i.fire(i.doc, i.field('address'), 'input');
  await i.press('[data-go="done"]');
  await i.press('[data-go="ask"]');
  return { client, indexer, asked, next, cancelled: i.field('address').value };
}

async function typedFolder() {
  const t = await open('nzbget', downloading([UNSEEN]));
  t.field('path').value = '/media/films';
  t.fire(t.doc, t.field('path'), 'input');
  await reopen(t);
  return t.field('path').value;
}

// Neither a news server that fails nor one never entered is a fault of the sign-in.
async function newsFaults() {
  const out = {};
  for (const code of ['nzbget_news_server', 'nzbget_no_news']) {
    const t = await open('nzbget', downloading([problem(code)]));
    out[code] = t.checks();
  }
  // Only the next download proves a news server, so the part is connected meanwhile.
  const unproven = await open('nzbget', downloading([NEWS]), { 'POST /api/engine/downloading/check': () => unproven.world.data });
  unproven.world.data = downloading([problem('nzbget_news_unproven', { level: 'warn' })]);
  await unproven.press('[data-go="checking"]');
  await unproven.run();
  out.unproven = unproven.notes;
  const moved = await open('nzbget', downloading([problem('folder_missing', { about: 'folder', kinds: ['tv'] })]));
  return { ...out, folder: moved.words() };
}

// NZBGet is well, and there is no folder yet to file into: the way on is the Plex row.
async function noFolders() {
  const out = {};
  for (const what of ['plex', 'libraries']) {
    const t = await open('nzbget', downloading([problem('no_folders', { about: 'library', level: 'setup', what })]));
    const shown = [];
    t.ctx.show = (name) => shown.push(name);
    const acts = t.words();
    await t.press('[data-plex]');
    out[what] = { acts, shown };
  }
  return out;
}

// What the part's row says while its check is out, and once it has ended badly.
async function checking() {
  let end;
  const later = () => new Promise((resolve, reject) => { end = { resolve, reject }; });
  const said = (t, name) => {
    const p = t.MM.setup.partsOf(t.state, t.ctx.downloading, null, { busy: t.ctx.busy })[name];
    return [p.state, p.line];
  };

  const n = await open('nzbget', downloading([NEWS]), { 'POST /api/engine/downloading/check': later });
  await n.press('[data-go="checking"]');
  const nzb = [said(n, 'nzbget')];
  end.reject({ error: 'network_error' });
  await n.settle();
  await n.run();
  nzb.push(said(n, 'nzbget'));

  const i = await open('indexer', downloading([]), {}, { indexer: later });
  i.field('address').value = 'https://indexer.example';
  i.field('key').value = 'wrong';
  await i.submit();
  const search = [said(i, 'indexer')];
  end.resolve({ data: downloading([]), id: null, field: 'key', text: 'It refuses your key.', checked: true });
  await i.settle();
  search.push(said(i, 'indexer'));
  await i.submit();
  end.reject({ error: 'network_error' });
  await i.settle();
  search.push(said(i, 'indexer'));
  return { nzb, search };
}

(async () => {
  const out = {};
  for (const run of [fourChecks, setItUp, refusedLogin, saveThatFails, otherNames, blind, pasted, refusedKey, silentIndexer, refusedPath, removal, typedAndLeft, typedFolder, noFolders, newsFaults, checking]) {
    out[run.name] = await run();
  }
  process.stdout.write(JSON.stringify(out));
})();
