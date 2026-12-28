// Runs a library's page, and the list of libraries, over the page's real scripts against the
// small fake DOM and prints one scenario's outcome as JSON.
// Usage: node settings_library_page_harness.js <scenario>
'use strict';
const { page, fire, settle } = require('./settings_files_lists_harness.js');

const RULES = {
  kind: 'movie', min_quality: 'SDTV', cutoff_quality: 'SDTV', max_quality: 'SDTV', upgrades_allowed: true,
  upgrade_revisions: true, dolby_vision_allowed: true, preferred_language: null, prefer_original_language: false,
  refuse_without_preferred: false, refused_terms: [], min_mb_per_min: null, max_mb_per_min: null,
  own_of: null, libraries: [], titles: [], for_titles: false,
};
const QUALITY = [{ name: 'SDTV', tier: 1, mb_min: [6, 14] }];
const root = (id, path, more) => ({ id, kind: 'movie', path, exists: true, total_bytes: 1e12, free_bytes: 5e11,
  deletable: 'yes', libraries: [String(id)], titles: 0, ...more });
const ruled = (id, root_folder_id) => ({ plex_library_id: id, kind: 'movie', profile_id: 7, root_folder_id, monitor_new: 'all' });

/* Five libraries: its folder is where the titles go; another one is; none is set; not set up; not
   looked after. */
const DATA = {
  profiles: [{ id: 7, name: 'R7', ...RULES }], qualities: { movie: QUALITY, tv: QUALITY }, stock: [], found: [],
  roots: [root(1, '/media/films'), root(2, '/media/kids'), root(5, '/media/old')],
  libraries: [ruled('1', 1), ruled('2', 2), ruled('3', null), ruled('5', 5)],
  mappings: [], client: null, own: [],
};
const PLEX = ['1', '2', '3', '4', '5'].map((id) => ({ plex_library_id: id, title: 'Library ' + id,
  guess_kind: 'movie', guess_path: id === '4' ? '/media/new' : null }));
const PATHS = { 1: { path: '/media/films/' }, 2: { path: '/media/films2' }, 4: { path: '/media/new' }, 5: { path: '/media/old' } };

/* The disks as settings/disks.js has read them; *trouble* names the folders it cannot make room on. */
function disks(holder, trouble = []) {
  const one = (path) => ({ path: path.replace(/\/+$/, ''), readable: true, free_bytes: 1, total_bytes: 100 });
  const read = {};
  return {
    of: (path) => path ? (read[path.split('/')[2]] = read[path.split('/')[2]] || one(path)) : null,
    trouble: (disk) => disk && trouble.includes(disk.path) ? { title: 'No room' } : null,
    data: () => ({}),
    bar: () => holder.doc.createElement('div'),
    size: (n) => n + ' B',
  };
}

async function open(view, more = {}) {
  const holder = {};
  const edits = { told: 0 };
  const setup = {
    looked: more.looked || ['1', '2', '3', '4'],
    thresholds: JSON.parse(JSON.stringify(more.thresholds || PATHS)),
    savebar: { markDirty: () => { edits.told += 1; }, names: () => [], tellPage() {} },
    disks: more.unread ? { of: () => null, trouble: () => null, data: () => null }
      : more.unknown ? { of: () => null, trouble: () => null, data: () => ({}) } : disks(holder, more.trouble),
  };
  const data = JSON.parse(JSON.stringify(DATA));
  if (more.full) data.roots[0].free_bytes = 1;
  // A library Plex could tell no folder of.
  const plex = PLEX.map((l) => (more.unguessed ? { ...l, guess_path: null } : l));
  const sent = [];
  const bar = more.sections || [];
  setup.savebar.names = () => (edits.told ? ['Libraries'] : bar);
  setup.savebar.save = () => { sent.push(setup.libs()); edits.told = 0;
    if (more.refused) return Promise.resolve({ ok: false, message: 'That folder is refused.' });
    stored = p.MM.settings.diskThresholds.state();
    return Promise.resolve({ ok: true, message: '', sent: ['plex_libraries'], sections: ['Libraries'] }); };
  // What Discard puts back.
  let stored = null;
  setup.savebar.discardNow = () => { p.libs.restore(stored); edits.told = 0; return Promise.resolve({ ok: true }); };
  let refusals = more.viewsRefused ? 1 : 0;
  const p = await page('settings/libraries', data, {
    // What is saved is read back.
    'GET /api/engine/quality-files': () => JSON.parse(JSON.stringify(data)),
    'POST /api/engine/quality-files': (body) => {
      if (refusals-- > 0) return Object.assign(new Error('refused'), { status: 400, data: {} });
      data.libraries = data.libraries.concat(body.libraries.filter((l) => !data.libraries.some((d) => d.plex_library_id === l.plex_library_id))
        .map((l) => ({ profile_id: 7, ...l })));
      return JSON.parse(JSON.stringify(data));
    },
    'GET /api/engine/libraries': { libraries: plex, plex_available: true },
    // Plex also has a music library, which the engine does not list.
    'GET /api/plex/libraries': { libraries: PLEX.map((l) => ({ id: l.plex_library_id, title: l.title, folders: [] }))
      .concat({ id: '6', title: 'Music', type: 'artist', folders: [] }) },
  }, true, undefined, setup);
  holder.doc = p.doc;
  // A page draws its disk's bar, which needs the document.
  await p.go(view);
  await settle();
  const libs = p.MM.settings.diskThresholds;
  setup.libs = () => Array.from(libs.state().libs);
  stored = libs.state();
  const at = () => p.top().querySelector('[data-field="path"]');
  return Object.assign(p, {
    edits,
    // Presses the bar's Save; what the two parts of it sent.
    save: async () => {
      sent.length = 0;
      p.calls.length = 0;
      await p.press(p.doc.getElementById('setg-libraries-bar').querySelector('[data-save]'));
      await settle();
      const post = p.calls.filter((c) => c[0] === 'POST')[0];
      return { general: sent.length, views: post ? post[2].libraries : null, errors: p.errors,
        said: p.doc.getElementById('setg-libraries-bar').querySelector('.stx-save__note').textContent };
    },
    libs,
    path: at,
    same: () => p.top().querySelector('[data-tog="same"]'),
    on: () => p.top().querySelector('[data-tog="same"]').getAttribute('aria-checked') === 'true',
    why: () => p.top().querySelector('[data-same-why]').textContent,
    titles: (id) => {
      const entry = p.F.library(id);
      return { root: entry.root_folder_id === undefined ? null : entry.root_folder_id, add: entry.new_folder || null };
    },
    type: async (text) => {
      at().value = text;
      fire(p.doc, at(), 'input');
      fire(p.doc, at(), 'change');
      await settle();
    },
  });
}

const scenarios = {
  async opened() {
    const out = {};
    for (const id of ['1', '2', '3', '4', '5']) {
      const p = await open('settings/libraries/library-' + id);
      out[id] = { on: p.on(), shown: p.path().value, edits: p.edits.told, dirty: p.F.isDirty(),
        stored: JSON.stringify(p.libs.changes(PATHS, p.libs.state().disk)),
        looked: p.top().querySelector('[data-tog="look"]').getAttribute('aria-checked'),
        writes: p.calls.length };
    }
    return out;
  },

  async switched() {
    const p = await open('settings/libraries/library-1');
    const before = p.titles('1');
    await p.press(p.same());
    const off = { on: p.on(), titles: p.titles('1'), dirty: p.F.isDirty() };
    const q = await open('settings/libraries/library-2');
    await q.press(q.same());
    const inside = await open('settings/libraries/library-2', { thresholds: { 2: { path: '/media/films/kids' } } });
    await inside.press(inside.same());
    const empty = await open('settings/libraries/library-3');
    await empty.press(empty.same());
    return { before, off, on: { on: q.on(), titles: q.titles('2') },
      refused: { on: inside.on(), titles: inside.titles('2'), why: inside.why() },
      empty: { on: empty.on(), titles: empty.titles('3'), why: empty.why() } };
  },

  async followed() {
    const p = await open('settings/libraries/library-1');
    const got = {};
    for (const [name, text] of [['other', '/media/films-b'], ['deeper', '/media/films-b/sub'], ['root', '/media/films']]) {
      await p.type(text);
      got[name] = { on: p.on(), titles: p.titles('1') };
    }
    await p.type('/media/kids/sub');
    got.refused = { on: p.on(), titles: p.titles('1'), why: p.why() };
    const q = await open('settings/libraries/library-1');
    await q.type('/media/other');
    await q.type('');
    got.emptied = { on: q.on(), titles: q.titles('1'), why: q.why(), stored: q.libs.folderOf('1') };
    return got;
  },

  async kept() {
    const p = await open('settings/libraries/library-2');
    await p.type('/media/elsewhere');
    await p.go('settings/libraries');
    await p.go('settings/libraries/library-1');
    const first = p.path().value;
    await p.go('settings/libraries');
    await p.go('settings/libraries/library-2');
    return { first, again: p.path().value, edits: p.edits.told > 0 };
  },

  async lookedAfter() {
    const p = await open('settings/libraries/library-1');
    const look = p.top().querySelector('[data-tog="look"]');
    await p.press(look);
    return { looked: Array.from(p.libs.state().libs), edits: p.edits.told > 0 };
  },

  async music() {
    const music = { thresholds: { 6: { path: '/media/music' } } };
    const list = await open('settings/libraries', music);
    const p = await open('settings/libraries/library-6', music);
    const look = p.top().querySelector('[data-tog="look"]');
    const got = { row: list.count('#stxf-lib-6'), shown: p.path().value, looked: look.getAttribute('aria-checked'), quality: p.count('.stxf-rules'),
      same: p.count('[data-tog="same"]'), edits: p.edits.told, dirty: p.F.isDirty() };
    await p.press(look);
    got.on = Array.from(p.libs.state().libs).includes('6');
    got.after = { edits: p.edits.told > 0, rules: p.F.isDirty() };
    return got;
  },

  async savedUntouched() {
    const view = 'settings/libraries/library-4';
    const toggled = async (more) => {
      const p = await open(view, more);
      await p.press(p.top().querySelector('[data-tog="look"]'));
      return p.save();
    };
    const offered = await open(view);
    return { toggled: await toggled(), unguessed: await toggled({ unguessed: true }), offered: await offered.save() };
  },

  async correctedPath() {
    const p = await open('settings/libraries/library-4');
    await p.type('/media/newer');
    return p.save();
  },

  async savedTwice() {
    const p = await open('settings/libraries/library-4');
    await p.press(p.top().querySelector('[data-tog="look"]'));
    await p.save();
    const bar = p.doc.getElementById('setg-libraries-bar').querySelector('.sb-msg').textContent;
    const again = await p.save();
    return { bar, general: again.general, views: again.views };
  },

  async leftOut() {
    const saved = async () => {
      const p = await open('settings/libraries/library-4');
      await p.press(p.top().querySelector('[data-tog="look"]'));
      await p.save();
      return p;
    };
    const p = await saved();
    const quiet = p.F.isDirty();
    await p.press(p.top().querySelector('[data-tog="get"]'));
    const q = await saved();
    await q.go('settings/libraries');
    await q.go('settings/libraries/library-1');
    await q.press(q.top().querySelector('[data-tog="get"]'));
    return { quiet, own: p.F.isDirty(), another: q.F.isDirty() };
  },

  async turnedOn() {
    const p = await open('settings/libraries/library-4', { looked: ['1', '2', '3'] });
    await p.press(p.top().querySelector('[data-tog="look"]'));
    await p.type('/media/newer');
    return p.save();
  },

  async turnedOnAndLeft() {
    const p = await open('settings/libraries/library-4', { looked: ['1', '2', '3'] });
    await p.press(p.top().querySelector('[data-tog="look"]'));
    await p.go('settings/libraries');
    return p.save();
  },

  async otherLibrarySaved() {
    const p = await open('settings/libraries/library-4');
    await p.go('settings/libraries');
    await p.go('settings/libraries/library-1');
    await p.press(p.top().querySelector('[data-tog="get"]'));
    return p.save();
  },

  async onThenOff() {
    const p = await open('settings/libraries/library-4', { looked: ['1', '2', '3'] });
    await p.press(p.top().querySelector('[data-tog="look"]'));
    await p.go('settings/libraries');
    await p.go('settings/libraries/library-4');
    await p.press(p.top().querySelector('[data-tog="look"]'));
    return p.save();
  },

  async discarded() {
    const p = await open('settings/libraries/library-4', { looked: ['1', '2', '3'] });
    await p.press(p.top().querySelector('[data-tog="look"]'));
    await p.press(p.doc.getElementById('setg-libraries-bar').querySelector('[data-discard]'));
    const quiet = p.F.isDirty();
    await p.go('settings/libraries');
    await p.go('settings/libraries/library-4');
    await p.go('settings/libraries');
    await p.go('settings/libraries/library-1');
    await p.press(p.top().querySelector('[data-tog="get"]'));
    return { quiet, views: (await p.save()).views };
  },

  async generalRefused() {
    const p = await open('settings/libraries/library-4', { looked: ['1', '2', '3'], refused: true });
    await p.press(p.top().querySelector('[data-tog="look"]'));
    const got = await p.save();
    return { views: got.views, dirty: p.F.isDirty() };
  },

  async viewsRefused() {
    const p = await open('settings/libraries/library-4', { looked: ['1', '2', '3'], viewsRefused: true });
    await p.press(p.top().querySelector('[data-tog="look"]'));
    await p.go('settings/libraries');
    await p.go('settings/libraries/library-1');
    await p.press(p.top().querySelector('[data-tog="get"]'));
    const first = await p.save();
    const dirty = p.F.isDirty();
    return { said: first.said, dirty, again: (await p.save()).views };
  },

  async savedWhileTyping() {
    const p = await open('settings/libraries/library-1');
    p.path().value = '/media/typed';
    fire(p.doc, p.path(), 'input');
    return p.save();
  },

  // A path typed inside another folder, saved along with something of the views.
  async refusedPathSaved() {
    const p = await open('settings/libraries/library-1');
    await p.press(p.top().querySelector('[data-tog="get"]'));
    await p.type('/media/kids/sub');
    await p.save();
    return { on: p.on(), why: p.why() };
  },

  async untidyPath() {
    const p = await open('settings/libraries/library-1', { thresholds: { 1: { path: '/media//./films' } } });
    return p.on();
  },

  // A library neither set up nor looked after, the path of its files corrected.
  async correctedLeftAlone() {
    const p = await open('settings/libraries/library-4', { looked: ['1', '2', '3'] });
    await p.type('/media/newer');
    const got = await p.save();
    return { views: got.views, on: p.on(), titles: p.titles('4'),
      bar: p.doc.getElementById('setg-libraries-bar').querySelector('.sb-msg').textContent, dirty: p.F.isDirty() };
  },

  // The switch is stored, the set-up refused and then discarded; other settings of Libraries stay unsaved.
  async refusedThenDiscarded() {
    const p = await open('settings/libraries/library-4', { looked: ['1', '2', '3'], viewsRefused: true, sections: ['Libraries'] });
    await p.press(p.top().querySelector('[data-tog="look"]'));
    await p.go('settings/libraries');
    await p.save();
    await p.press(p.doc.getElementById('setg-libraries-bar').querySelector('[data-discard]'));
    await p.go('settings/libraries/library-4');
    await p.go('settings/libraries');
    await p.go('settings/libraries/library-1');
    await p.press(p.top().querySelector('[data-tog="get"]'));
    return (await p.save()).views;
  },

  // Set up from the list after its page was left, then a later change discarded.
  async discardedAfterSetUp() {
    const p = await open('settings/libraries/library-4', { looked: ['1', '2', '3'] });
    await p.press(p.top().querySelector('[data-tog="look"]'));
    await p.go('settings/libraries');
    await p.save();
    const change = async () => {
      await p.go('settings/libraries/library-1');
      await p.press(p.top().querySelector('[data-tog="get"]'));
      await p.go('settings/libraries');
    };
    await change();
    await p.press(p.doc.getElementById('setg-libraries-bar').querySelector('[data-discard]'));
    await change();
    const got = await p.save();
    // Its own page again, and its path corrected: that goes with the next save.
    await p.go('settings/libraries/library-4');
    await p.type('/media/newer');
    return { views: got.views, errors: got.errors, corrected: (await p.save()).views };
  },

  // The path of a library left alone is corrected and saved, then it is turned on.
  async correctedThenTurnedOn() {
    const run = async (path) => {
      const p = await open('settings/libraries/library-4', { looked: ['1', '2', '3'] });
      await p.type(path);
      await p.save();
      await p.press(p.top().querySelector('[data-tog="look"]'));
      return (await p.save()).views.map((e) => e.new_folder);
    };
    return { fits: await run('/media/newer'), nested: await run('/media/films/sub') };
  },

  // A music library and one Plex no longer has, both with a path stored: what "Use …" sends.
  async useWithStrays() {
    const out = [];
    for (const looked of [['1', '2', '3'], ['1', '2', '3', '6', '9']]) {
      const p = await open('settings/libraries', { looked,
        thresholds: { ...PATHS, 6: { path: '/media/music' }, 9: { path: '/media/gone' } } });
      const button = p.top().querySelector('[data-accept]');
      const label = button.textContent;
      await p.press(button);
      await settle();
      const post = p.calls.filter((c) => c[0] === 'POST')[0];
      out.push({ label, sent: post[2].libraries.map((l) => l.plex_library_id) });
    }
    return out;
  },

  async full() {
    const read = async (more) => {
      const p = await open('settings/libraries', { full: true, ...more });
      return p.count('.stxf-warn');
    };
    return { unknown: await read({ unknown: true }), roomy: await read({}), unread: await read({ unread: true }) };
  },

  async listed() {
    const read = async (more) => {
      const p = await open('settings/libraries', more);
      const rows = p.top().querySelectorAll('[data-you-go]').filter((row) => row.id.indexOf('stxf-lib-') === 0);
      return { warned: p.count('.stxf-free.stxf-warn'), rows: rows.map((row) => row.textContent),
        second: rows.map((row) => { const sub = row.querySelector('.yo-row__sub'); return sub ? sub.textContent : ''; }) };
    };
    return { roomy: await read({}), stuck: await read({ trouble: ['/media/films'] }), unread: await read({ unread: true }) };
  },
};

scenarios[process.argv[2]]().then((got) => process.stdout.write(JSON.stringify(got))).catch((e) => {
  process.stderr.write(String(e && e.stack || e));
  process.exit(1);
});
