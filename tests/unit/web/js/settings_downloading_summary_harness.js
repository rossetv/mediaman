// Runs what is said of downloading outside its section (the entry in the list and Overview's line)
// with the page's own read and words against the small fake DOM, and prints one scenario's
// outcome as JSON. Usage: node settings_downloading_summary_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

const problem = (code, level, about, more) => ({ code, level, about, at: 'get', id: null, name: null, kinds: [], worked: true,
  since: null, until: null, what: null, path: null, days: null, text: 'Something is wrong.', ...more });
const indexer = (id, state, more) => ({ id, name: 'Indexer ' + id, base_url: 'https://indexer.example', enabled: true, state,
  expires_on: null, expires_in: null, searched_at: null, until: null, ...more });
const client = (state) => ({ id: 1, url: 'http://nzbget.example:6789', enabled: true, state });
const read = (state, problems, more) => ({ ok: true, state, mode: 'on', now: '2026-01-10T12:00:00+00:00', problems,
  indexers: [indexer(1, 'ok')], nzbget: client('ok'), ...more });

const expiring = problem('indexer_expiring', 'warn', 'indexer', { at: 'find', id: 1, name: 'Indexer 1', days: 12 });
const down = problem('nzbget_down', 'stop', 'nzbget');
const refused = problem('indexer_key', 'stop', 'indexer', { at: 'find', id: 1, name: 'Indexer 1' });
const spent = problem('indexer_used_up', 'stop', 'indexer', { at: 'find', id: 1, name: 'Indexer 1', what: 'searches' });
const unconnected = problem('no_nzbget', 'setup', 'nzbget');
const flaky = problem('indexer_down', 'wait', 'indexer', { at: 'find', id: 2, name: 'Indexer 2' });

const dark = problem('indexers_off', 'stop', 'indexer', { at: 'find' });
const renames = problem('nzbget_renames', 'warn', 'nzbget');

const VERDICTS = {
  ready: read('ready', [flaky], { indexers: [indexer(1, 'ok'), indexer(2, 'indexer_down')] }),
  stopped: read('stop', [down, expiring], { nzbget: client('nzbget_down'), indexers: [indexer(1, 'indexer_expiring', { expires_in: 12 })] }),
  running_out: read('care', [expiring], { indexers: [indexer(1, 'indexer_expiring', { expires_in: 12 }), indexer(2, 'ok')] }),
  refused: read('stop', [refused], { indexers: [indexer(1, 'indexer_key')] }),
  used_up: read('stop', [spent], { indexers: [indexer(1, 'indexer_used_up')] }),
  setting_up: read('setup', [unconnected], { nzbget: null, indexers: [] }),
  all_off: read('stop', [dark], { indexers: [indexer(1, 'off', { enabled: false })] }),
};

// *about* is what the answer above downloading on Overview's card is about (setup/overview.js);
// *disks* stands in for settings/disks.js.
function page(answer, about, disks) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', {},
    ['a', { class: 'stx-link', 'data-sec': 'downloading' }, ['span', { class: 'stx-link__sub' }, 'Indexers and NZBGet'],
      ['svg', { class: 'stx-link__chev' }]]]));
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  const gets = [];
  let told = [], row = null, answered = about || {};
  const ctx = {
    document: doc, console, Promise, URL,
    CustomEvent: class { constructor(type) { this.type = type; } },
    matchMedia: () => ({ matches: false }),
    setTimeout: () => 0, clearTimeout() {},
    MM: {
      you: { shown: () => true },
      api: { get: (url) => { gets.push(url); const got = answer(); return got ? Promise.resolve(got) : Promise.reject({ status: 500 }); } },
      settings: {
        disks,
        overview: { answered: () => answered, say: (source, items) => { told = items; }, running: (name, state) => { row = state; } },
      },
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  ['core/dom.js', 'settings/views.js', 'settings/downloading/words.js', 'settings/downloading/core.js',
    'settings/downloading/summary.js'].forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx));
  return {
    gets,
    ctx,
    row: () => row,
    card: (p, data) => ctx.MM.settings.downloadingWords.problem(p, data).lead[0],
    open: async (view) => { doc.dispatchEvent({ type: 'mm:you-shown', detail: { group: 'settings', view } }); await settle(); },
    entry: () => {
      const sub = doc.querySelector('.stx-link__sub');
      const badge = doc.querySelector('.stx-badge');
      return [sub.textContent, sub.classList.contains('is-bad'), badge ? badge.textContent : null];
    },
    line: () => (told.length ? [told[0].title, told[0].text, told[0].tone, !!told[0].bad] : null),
  };
}

const scenarios = {
  async verdicts() {
    const out = {};
    for (const [name, data] of Object.entries(VERDICTS)) {
      const p = page(() => data);
      await p.open('settings');
      out[name] = { entry: p.entry(), line: p.line() };
    }
    return out;
  },

  // Where nothing can be downloaded, whatever the words: [the card's colour, whether the entry is
  // drawn as stopped, whether Overview's item is].
  async nothingDownloads() {
    const dead = (code, level, kinds) => problem(code, level, 'folder', { at: 'file', kinds });
    const cases = {
      mixed: read('stop', [dead('folder_missing', 'stop', ['movie']), dead('folder_slow', 'warn', ['tv'])]),
      slow: read('stop', [dead('folder_slow', 'stop', ['movie', 'tv'])]),
      used_up: VERDICTS.used_up,
    };
    const out = {};
    for (const [name, data] of Object.entries(cases)) {
      const p = page(() => data);
      await p.open('settings');
      out[name] = [p.card(data.problems[0], data), p.entry()[1], p.line()[3]];
    }
    return out;
  },

  // What may not be deleted from has a row of its own on Overview.
  async permission() {
    const may = problem('may_not_delete', 'warn', 'folder', { kinds: ['movie'], path: '/media/films' });
    const flaky = problem('nzbget_renames', 'warn', 'nzbget');
    const out = {};
    for (const [name, problems] of [['alone', [may]], ['beside', [may, flaky]]]) {
      const p = page(() => read('care', problems));
      await p.open('settings/overview');
      out[name] = p.line() && p.line()[1];
    }
    return out;
  },

  // What the answer above already says is not said a second time.
  async besideTheAnswer() {
    const cases = { same: [read('stop', [down]), { abouts: ['nzbget'] }], other: [VERDICTS.refused, { abouts: ['nzbget'] }],
      missing: [VERDICTS.setting_up, { abouts: ['missing'] }], unfinished: [VERDICTS.setting_up, { unfinished: true }],
      ready: [VERDICTS.stopped, {}] };
    const out = {};
    for (const [name, [data, about]] of Object.entries(cases)) {
      const p = page(() => data, about);
      await p.open('settings/overview');
      out[name] = !!p.line();
    }
    return out;
  },

  // The row of what runs.
  async runs() {
    const out = {};
    for (const name of ['ready', 'stopped', 'setting_up']) {
      const p = page(() => VERDICTS[name]);
      await p.open('settings/overview');
      out[name] = [p.row().sub, p.row().tone || null, !!p.row().setUp];
    }
    return out;
  },

  // A library's disk that is full, alone and beside a problem that stops more than it.
  async fullDisk() {
    const libraries = [{ kind: 'movie', folder: '/media/films', state: 'ok', full: true }];
    const out = {};
    for (const [name, data] of [['alone', read('ready', [], { libraries })],
      ['warned', read('care', [renames], { libraries })], ['stopped', read('stop', [down], { libraries })]]) {
      const p = page(() => data);
      await p.open('settings');
      out[name] = p.entry();
    }
    return out;
  },

  // A full disk that mediaman can make room on by itself, and one it cannot.
  async roomMade() {
    const libraries = [{ kind: 'movie', folder: '/media/films', state: 'ok', full: true }];
    const out = {};
    for (const [name, trouble] of [['makesRoom', null], ['cannot', { title: 'The Films disk is full' }]]) {
      const disks = { data: () => ({}), of: () => ({}), trouble: () => trouble };
      const p = page(() => read('ready', [], { libraries }), {}, disks);
      await p.open('settings');
      out[name] = p.entry()[0];
    }
    return out;
  },

  // A full disk the disks card has no row for.
  async unknownDisk() {
    const libraries = [{ kind: 'movie', folder: '/media/films', state: 'ok', full: true }];
    const p = page(() => read('ready', [], { libraries }), {}, { data: () => ({}), of: () => null, trouble: () => null });
    await p.open('settings/overview');
    return { entry: p.entry()[0], line: p.line() };
  },

  // A library that is away may show the disk under its empty mount point as full.
  async awayOnAFullDisk() {
    const libraries = [{ kind: 'movie', folder: '/media/films', state: 'folder_missing', full: true }];
    const p = page(() => read('ready', [], { libraries }));
    await p.open('settings');
    return p.entry();
  },

  // When it reads: as the list or Overview is shown, once from another section, never for
  // Downloading, which reads for itself.
  async reads() {
    const p = page(() => VERDICTS.ready);
    const counts = [];
    for (const view of ['settings/downloading', 'settings/general', 'settings/tvs', 'settings', 'settings/overview']) {
      await p.open(view);
      counts.push(p.gets.length);
    }
    return counts;
  },

  // What came with the page, before any read has answered.
  async sent() {
    const p = page(() => null);
    p.ctx.MM.settings.downloading.known = VERDICTS.stopped;
    p.ctx.MM.settings.downloadingSummary.paint();
    return { gets: p.gets, entry: p.entry(), line: p.line() };
  },

  // While NZBGet is asked, and once the answer above says nothing could be read.
  async lost() {
    const said = [];
    for (const about of [{}, { lost: true }]) {
      const p = page(() => null, about);
      p.ctx.MM.settings.downloading.known = { ...VERDICTS.running_out, checking: true };
      p.ctx.MM.settings.downloadingSummary.paint();
      said.push(p.line());
    }
    return { asking: said[0], lost: said[1] };
  },

  // What NZBGet was last heard to fail at is not said until it answers.
  async remembered() {
    const p = page(() => null);
    p.ctx.MM.settings.downloading.known = read('stop', [down], { nzbget: client('nzbget_down'), checking: true });
    p.ctx.MM.settings.downloadingSummary.paint();
    return { entry: p.entry(), line: p.line() };
  },

  // What is said where TMDB alone is missing, the same to a home that never asked for a title.
  async noTmdb() {
    const data = read('stop', []);
    return page(() => data).ctx.MM.settings.downloadingWords.problem(problem('no_tmdb', 'stop', 'tmdb'), data).text;
  },

  async unread() {
    const p = page(() => null);
    await p.open('settings');
    return { entry: p.entry(), line: p.line() };
  },
};

scenarios[process.argv[2]]().then((got) => process.stdout.write(JSON.stringify(got)));
