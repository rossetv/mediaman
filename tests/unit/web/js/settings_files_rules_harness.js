// Runs Quality & Files' rules pages (what a change does, the range, setting a library up) under
// node, with no page drawn, and prints one scenario's outcome as JSON.
// Usage: node settings_files_rules_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const GIB = 1024 ** 3;

const quality = (name, tier, low, high) => ({ name, tier, mb_min: [low, high] });
const TV = [
  quality('SDTV', 1, 6, 14), quality('DVD', 3, 6, 14), quality('HDTV-720p', 6, 14, 32),
  quality('WEBRip-720p', 8, 14, 32), quality('WEBDL-720p', 8, 14, 32), quality('Bluray-720p', 9, 20, 45),
  quality('WEBRip-1080p', 10, 25, 75), quality('WEBDL-1080p', 10, 25, 75), quality('Bluray-1080p', 11, 30, 75),
  quality('Remux-1080p', 12, 160, 320), quality('WEBDL-2160p', 14, 100, 190), quality('Bluray-2160p', 15, 160, 400),
  quality('Remux-2160p', 16, 360, 800),
];
const MOVIE = [
  quality('WORKPRINT', 1, 6, 16), quality('CAM', 2, 6, 16), quality('DVDSCR', 6, 6, 16), quality('SDTV', 7, 6, 14),
  quality('HDTV-720p', 13, 14, 32), quality('Bluray-1080p', 18, 40, 125),
];

const RULES = {
  kind: 'tv', min_quality: 'HDTV-720p', cutoff_quality: 'Bluray-1080p', max_quality: 'Bluray-1080p',
  upgrades_allowed: true, upgrade_revisions: true, dolby_vision_allowed: true, preferred_language: null,
  prefer_original_language: false, refuse_without_preferred: false, refused_terms: [],
  min_mb_per_min: null, max_mb_per_min: null, own_of: null, libraries: [], titles: [], for_titles: false,
};
const HD720 = { cutoff_quality: 'WEBDL-720p', max_quality: 'WEBDL-720p' };
const UHD = { cutoff_quality: 'WEBDL-2160p', max_quality: 'WEBDL-2160p' };
const rules = (id, more) => ({ id, name: 'Rules ' + id, ...RULES, ...more });
const entry = (id, profile_id, more) => ({ plex_library_id: id, kind: 'tv', profile_id, root_folder_id: 1,
  series_type_default: 'standard', monitor_new: 'all', ...more });
// *episodes* of 45 minutes and *gib* each, as the read groups them.
const stock = (quality, episodes, gib, more) => ({ kind: 'tv', library: '1', own: null, quality,
  files: episodes, wanted: episodes, bytes: episodes * gib * GIB, minutes: episodes * 45, ...more });

let ctx;
function load() {
  ctx = { document: makeDocument(), console, matchMedia: () => ({ matches: false }), setTimeout: () => 0, addEventListener() {} };
  ctx.window = ctx;
  ctx.AbortController = AbortController;
  ctx.MM = { settings: {} };
  vm.createContext(ctx);
  ['core/later.js', 'settings/views.js'].concat(['core', 'effect', 'meter', 'rules', 'home', 'folders']
    .map((n) => 'settings/files/' + n + '.js')).map((f) => path.join(JS, f)).filter((f) => fs.existsSync(f))
    .forEach((f) => vm.runInContext(fs.readFileSync(f, 'utf8'), ctx));
  return ctx.MM.settings.files;
}

const F = load();
const E = F.effect;

// What saving *now* in place of *was* does to *rows*, as the page says it.
function change(was, now, rows, more) {
  const state = (list) => ({ profiles: list, libraries: [entry('1', 7), entry('2', 7)] });
  const result = E.work({ stock: rows, qualities: { tv: TV, movie: MOVIE },
    saved: state([rules(7, was), rules(9, HD720)]), draft: state([rules(7, now), rules(9, HD720)]), ...more });
  return { newly: result.newly, waiting: result.waiting, done: result.done, language: result.language,
    low: result.low, high: result.high, libraries: result.libraries, words: E.say(result, 'episode', null) };
}

const patched = (profile, patch) => Object.assign({}, profile, patch);

// The page's state after a read: two libraries Plex lists, none set up yet.
function unset() {
  const data = { qualities: { tv: TV, movie: MOVIE }, profiles: [rules(7, { name: '1080p TV', refused_terms: ['hardsub'] })],
    libraries: [], roots: [{ id: 3, kind: 'tv', path: '/media/tv' }], found: [], stock: [], doubts: { episodes: 0 } };
  F.data = data;
  F.plex = { plex_available: true, libraries: [
    { plex_library_id: '1', title: 'Shows', guess_kind: 'tv', guess_path: '/media/tv' },
    { plex_library_id: '2', title: 'Cartoons', guess_kind: 'anime', guess_path: '/media/cartoons' },
  ] };
  F.saved = { profiles: JSON.parse(JSON.stringify(data.profiles)), libraries: [] };
  F.draft = JSON.parse(JSON.stringify(F.saved));
}

const blocked = () => F.checks.map((check) => check()).filter(Boolean)[0] || null;

// Deleting and forgetting, with the confirm answered yes and what waits for its toast held.
function asked() {
  const seen = { body: '', errors: [], reads: 0 };
  F.up = () => {};
  F.reload = () => { seen.reads += 1; return Promise.resolve(); };
  ctx.UIFeedback = {
    confirm: (how) => { seen.body = how.body; return Promise.resolve(true); },
    error: (message) => { seen.errors.push(message); },
  };
  F.later = (message, what, undo) => new Promise((resolve, reject) => {
    seen.undo = () => { undo(); resolve(null); };
    seen.refuse = (status) => reject({ status, data: {} });
  });
  ctx.MM.api = { messageOf: (e, words) => words };
  return seen;
}
const settled = () => new Promise((r) => setImmediate(r));

// Small rules of library 2 and of one title in library 1, both libraries' files good under them.
function inUse() {
  unset();
  const small = rules(9, { ...HD720, name: 'Small', titles: [{ kind: 'tv', id: 4, name: 'Comet' }] });
  F.data.profiles = [rules(7), small];
  F.data.stock = [stock('WEBDL-720p', 10, 1, { library: '2' }), stock('WEBDL-720p', 5, 1, { own: 9 })];
  F.saved = JSON.parse(JSON.stringify({ profiles: F.data.profiles, libraries: [entry('1', 7), entry('2', 9)] }));
  F.draft = JSON.parse(JSON.stringify(F.saved));
}

const scenarios = {
  async deleteInUse() {
    inUse();
    const seen = asked();
    // Unsaved: the rules changed, and library 1 moved onto them.
    F.profile(9).max_quality = 'WEBDL-2160p';
    F.library('1').profile_id = 9;
    const now = () => [F.profile(9).max_quality, F.library('1').profile_id];
    F.rules.remove(F.profile(9));
    await settled();
    const meanwhile = now();
    seen.undo();
    await settled();
    return { body: seen.body, meanwhile, undone: now() };
  },
  // No file is on them, so nothing changes for one.
  async deleteWithNoFiles() {
    inUse();
    F.data.stock = [];
    const seen = asked();
    F.rules.remove(F.profile(9));
    await settled();
    return { body: seen.body };
  },
  async alreadyGone() {
    const run = async (start, status) => {
      inUse();
      const seen = asked();
      start();
      await settled();
      seen.refuse(status);
      await settled();
      return [seen.errors.length, seen.reads];
    };
    F.data = null;
    const forget = () => { F.data.roots = [{ id: 3, path: '/media/old' }]; F.folders.forget(3, () => {}); };
    return {
      rulesGone: await run(() => F.rules.remove(F.profile(9)), 404),
      folderGone: await run(forget, 404),
      folderHeld: await run(forget, 409),
    };
  },
  // 2,600 episodes of about 2.1 GiB, good enough at 720p, then the goal is raised.
  raisedGoal: () => {
    const rows = [stock('WEBDL-720p', 2600, 2.1)];
    return { fullHd: change(HD720, {}, rows), uhd: change(HD720, UHD, rows) };
  },
  sharedRules: () => change(HD720, {}, [
    stock('WEBDL-720p', 10, 1), stock('WEBDL-720p', 5, 1, { library: '2' }),
    stock('WEBDL-720p', 3, 1, { own: 9 }), stock(null, 4, 1),
  ]),
  stillWaiting: () => change({}, UHD, [stock('HDTV-720p', 100, 2)]),
  upgradesOff: () => ({
    off: change(HD720, { upgrades_allowed: false, min_quality: 'WEBDL-1080p' }, [stock('WEBDL-720p', 10, 1), stock('WEBDL-1080p', 10, 1)]),
    goodEnough: change({}, { upgrades_allowed: false }, [stock('HDTV-720p', 10, 1)]),
  }),
  refusedUntouched: () => {
    const untouched = { cutoff_quality: 'Remux-1080p', max_quality: 'Remux-1080p' };
    const rows = [stock('Bluray-1080p', 10, 3)];
    return { refused: change({}, { ...untouched, refused_terms: ['ReMux'] }, rows), allowed: change({}, untouched, rows) };
  },
  sizeLimit: () => change(HD720, { max_mb_per_min: 40 }, [stock('WEBDL-720p', 100, 1)]),
  languageSwap: () => {
    const rows = [stock('Bluray-1080p', 10, 3)];
    return {
      newly: change({}, { preferred_language: 'fr' }, rows),
      upgradesOn: change({ preferred_language: 'fr', upgrades_allowed: false }, { preferred_language: 'fr' }, rows),
    };
  },
  unknownBound: () => change({}, { cutoff_quality: 'Holo-8K' }, [stock('HDTV-720p', 10, 1)]),
  disks: () => {
    const root = (free, total) => ({ free_bytes: free, total_bytes: total });
    const result = { libraries: { 1: 5 * GIB, 2: 5 * GIB } };
    const roots = (a, b) => (id) => (id === '1' ? a : b);
    return {
      apart: E.short(result, roots(root(8 * GIB, 100), root(8 * GIB, 200)), '1'),
      oneDisk: E.short(result, roots(root(8 * GIB, 100), root(8 * GIB, 100)), '1'),
      unread: E.short(result, roots(root(null, null), root(8 * GIB, 100)), '1'),
      nothingMore: E.short({ libraries: { 1: -GIB } }, () => root(0, 100), '1'),
    };
  },
  quickChoice: () => {
    const film = rules(1, { kind: 'movie', min_quality: 'CAM', cutoff_quality: 'Bluray-1080p', max_quality: 'Bluray-1080p',
      refused_terms: ['remux', 'hardsub'] });
    const lowered = F.bars.move(film, MOVIE, 'cutoff_quality', 0);
    const web = rules(2, { min_quality: 'WEBRip-720p', cutoff_quality: 'WEBRip-1080p', max_quality: 'WEBRip-1080p' });
    return {
      hd: F.bars.pick(film, MOVIE, 'hd'),
      lowered,
      untouchedEnds: F.bars.move(web, TV, 'max_quality', F.bars.index(F.bars.of(TV), 'WEBDL-1080p')),
      raised: F.bars.move(web, TV, 'max_quality', F.bars.index(F.bars.of(TV), 'Bluray-1080p')),
    };
  },
  sizes: () => {
    const imported = 341.33333;
    return {
      shown: F.rules.shownGb(imported, 'movie'),
      retyped: F.rules.typedMb(F.rules.shownGb(imported, 'movie'), 'movie', imported),
      typed: F.rules.typedMb('41', 'movie', imported),
      episode: F.rules.typedMb('1,5', 'tv', null),
      cleared: F.rules.typedMb('', 'tv', imported),
    };
  },
  setUpAndLeave: () => {
    unset();
    F.libs.setUp('1');
    const dirty = F.isDirty();
    const rulesNow = F.profile(F.library('1').profile_id);
    const got = { dirty, terms: rulesNow.refused_terms, root: F.library('1').root_folder_id };
    F.libs.drop('1');
    F.libs.setUp('2');
    got.other = { folder: F.library('2').new_folder, kind: F.library('2').kind, ruled: F.profile(F.library('2').profile_id).kind };
    F.libs.drop('2');
    return Object.assign(got, { after: F.isDirty() });
  },
  typedFolder: () => {
    unset();
    const typed = (text, kind) => F.folders.typed(text, kind || 'tv');
    return {
      relative: typed('media/tv'), chosen: typed('/media/tv/'), fresh: typed('/media/kids'),
      inside: typed('/media/tv/kids'), around: typed('/media'), films: typed('/media/tv', 'movie'),
    };
  },
  firstUse: () => {
    unset();
    const listed = () => F.draft.profiles.filter(F.rules.named).map((p) => p.name);
    const before = listed();
    F.saved.libraries = [entry('1', 7), entry('2', 7)];
    F.draft.libraries = [];
    return { before, after: listed() };
  },
  // Two libraries, then the second takes the first's rules, and the first the second's.
  librarysRules: () => {
    const run = (saved, leave) => {
      unset();
      F.saved.profiles.push(rules(9, { name: 'Cartoons 2' }), rules(11, { name: 'Small', for_titles: true }),
        rules(13, { name: 'HD - 720p' }));
      F.saved.libraries = saved;
      F.draft = JSON.parse(JSON.stringify(F.saved));
      leave();
      return F.draft.profiles.filter(F.rules.named).map(F.rules.label);
    };
    const each = [entry('1', 7), entry('2', 9)];
    const got = { taken: run(each, () => F.rules.use('2', 7)), one: F.rules.label(F.profile(7)) };
    got.other = run(each, () => F.rules.use('1', 9));
    got.two = F.rules.label(F.profile(9));
    got.titles = run(each, () => { F.profile(7).titles = [{ id: 4, kind: 'tv', name: 'Larkfield' }]; });
    return got;
  },
  // Two libraries on the same rules; one page changes them and then takes its library off them.
  leftShared: () => {
    const run = (from, leave) => {
      unset();
      F.saved.libraries = [entry('1', 7), entry('2', 7)];
      F.draft = JSON.parse(JSON.stringify(F.saved));
      F.draft.profiles.push(rules(9));
      F.saved.profiles.push(rules(9));
      F.rules.edit(7, { max_quality: 'WEBDL-2160p' }, from);
      leave();
      return { left: F.profile(7).max_quality, has: F.profile(F.library('2').profile_id).max_quality };
    };
    return {
      copied: run('2', () => F.rules.useOwn('2')),
      switched: run('2', () => F.rules.use('2', 9)),
      othersEdit: run('1', () => F.rules.useOwn('2')),
      ownPage: run(null, () => F.rules.useOwn('2')),
    };
  },
  // What the page shows for a library nobody has chosen for.
  unchosen: () => {
    const of = (followNew) => {
      unset();
      F.data.follow_new = followNew;
      return [F.rules.follows({}, true), F.rules.follows({}, false), F.rules.follows({ monitor_new: 'all' }, true)];
    };
    return { before: of(false), after: of(true) };
  },
  // One library is set up and changed; the button sets up the other.
  alsoSaved: () => {
    unset();
    F.saved.libraries = [entry('1', 7)];
    F.draft = JSON.parse(JSON.stringify(F.saved));
    const quiet = F.libs.besides(['2']);
    F.library('1').monitor_new = 'none';
    F.libs.setUp('2');
    return { quiet, changed: F.libs.besides(['2']) };
  },
  blockedSaves: () => {
    unset();
    const got = {};
    F.addProfile({ ...RULES, name: '', for_titles: true, _blank: 'x' });
    got.unnamed = blocked();
    F.draft.profiles[1].name = '1080p TV';
    got.taken = blocked();
    F.draft.profiles[1].name = 'Small';
    F.draft.profiles[1].min_mb_per_min = 20;
    F.draft.profiles[1].max_mb_per_min = 10;
    got.sizes = blocked();
    F.draft.profiles.pop();
    F.libs.setUp('2');
    F.library('2').new_folder = null;
    got.noFolder = blocked();
    return got;
  },
};

Promise.resolve(scenarios[process.argv[2]]()).then((out) => process.stdout.write(JSON.stringify(out)));
