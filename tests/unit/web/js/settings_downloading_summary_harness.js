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

function page(answer, answered) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', {},
    ['a', { class: 'stx-link', 'data-sec': 'downloading' }, ['span', { class: 'stx-link__sub' }, 'Indexers and NZBGet'],
      ['svg', { class: 'stx-link__chev' }]],
    ['a', { 'data-ov-downloading': '', hidden: '' }, ['span', { class: 'ov-alert__i' }], ['span', { 'data-title': '' }],
      ['span', { 'data-sub': '' }]],
    ['div', { 'data-ov-setup': '' }, ['span', { class: 'conn-dot' }]]]));
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  /* The answer over Overview's rows: its dot says whether something is already told there. */
  if (answered !== undefined) doc.querySelector('.conn-dot').className = 'conn-dot ' + answered;
  else doc.querySelector('[data-ov-setup]').remove();
  const gets = [];
  const ctx = {
    document: doc, console, Promise, URL,
    CustomEvent: class { constructor(type) { this.type = type; } },
    matchMedia: () => ({ matches: false }),
    setTimeout: () => 0, clearTimeout() {},
    MM: {
      you: { shown: () => true },
      api: { get: (url) => { gets.push(url); const got = answer(); return got ? Promise.resolve(got) : Promise.reject({ status: 500 }); } },
      settings: {},
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  ['core/dom.js', 'settings/views.js', 'settings/downloading/words.js', 'settings/downloading/core.js',
    'settings/downloading/summary.js'].forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx));
  const row = doc.querySelector('[data-ov-downloading]');
  row.hidden = true;
  return {
    gets,
    ctx,
    dot: (tone) => { doc.querySelector('.conn-dot').className = 'conn-dot ' + tone; },
    reopen: () => row.removeAttribute('data-placed'),
    // Whether the line still takes its room, and whether it is seen.
    kept: () => [row.hidden, row.style.visibility || ''],
    card: (p, data) => ctx.MM.settings.downloadingWords.problem(p, data).lead[0],
    open: async (view) => { doc.dispatchEvent({ type: 'mm:you-shown', detail: { group: 'settings', view } }); await settle(); },
    entry: () => {
      const sub = doc.querySelector('.stx-link__sub');
      const badge = doc.querySelector('.stx-badge');
      return [sub.textContent, sub.classList.contains('is-bad'), badge ? badge.textContent : null];
    },
    line: () => (row.hidden ? null
      : [row.querySelector('[data-title]').textContent, row.querySelector('[data-sub]').textContent,
        row.querySelector('.ov-alert__i').className.split(' ').pop()]),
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
  // drawn as stopped, the line's mark].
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
      out[name] = [p.card(data.problems[0], data), p.entry()[1], p.line()[2]];
    }
    return out;
  },

  // What may not be deleted from has a row of its own on Overview.
  async permission() {
    const may = problem('may_not_delete', 'warn', 'folder', { kinds: ['movie'], path: '/media/films' });
    const flaky = problem('nzbget_renames', 'warn', 'nzbget');
    const out = {};
    for (const [name, problems] of [['alone', [may]], ['beside', [may, flaky]]]) {
      const p = page(() => read('care', problems), 'ok');
      await p.open('settings/overview');
      out[name] = p.line() && p.line()[1];
    }
    return out;
  },

  // Overview's line under the answer over its rows.
  async besideTheAnswer() {
    const out = {};
    for (const [name, answered] of [['saysAFault', 'off'], ['warns', 'warn'], ['ready', 'ok'], ['looking', '']]) {
      const p = page(() => VERDICTS.stopped, answered);
      await p.open('settings/overview');
      out[name] = !!p.line();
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

  // A library that is away may show the disk under its empty mount point as full.
  async awayOnAFullDisk() {
    const libraries = [{ kind: 'movie', folder: '/media/films', state: 'folder_missing', full: true }];
    const p = page(() => read('ready', [], { libraries }));
    await p.open('settings');
    return p.entry();
  },

  // Overview's line beside a full disk.
  async fullDiskLine() {
    const libraries = [{ kind: 'movie', folder: '/media/films', state: 'ok', full: true }];
    const out = {};
    for (const [name, data] of [['warned', read('care', [renames], { libraries })],
      ['stopped', read('stop', [down], { libraries })]]) {
      const p = page(() => data, 'ok');
      await p.open('settings/overview');
      out[name] = p.line()[1];
    }
    return out;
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
    const p = page(() => null, 'ok');
    p.ctx.MM.settings.downloading.known = VERDICTS.stopped;
    p.ctx.MM.settings.downloadingSummary.paint();
    return { gets: p.gets, entry: p.entry(), line: p.line() };
  },

  // The line as it is first decided, and as what is read afterwards changes it.
  async decided() {
    const p = page(() => null, 'checking');
    const D = p.ctx.MM.settings.downloading;
    const paint = () => p.ctx.MM.settings.downloadingSummary.paint();
    D.known = { ...VERDICTS.running_out, checking: true };
    paint();
    const first = p.line();
    p.dot('warn');
    D.data = VERDICTS.stopped;
    paint();
    const faulted = p.line();
    const q = page(() => null, 'checking');
    const E = q.ctx.MM.settings.downloading;
    E.known = { ...VERDICTS.ready, checking: true };
    q.ctx.MM.settings.downloadingSummary.paint();
    q.dot('ok');
    E.data = VERDICTS.running_out;
    q.ctx.MM.settings.downloadingSummary.paint();
    const late = q.line();
    q.reopen();
    q.ctx.MM.settings.downloadingSummary.paint();
    return { first, faulted, late, again: q.line() };
  },

  // A line on show while NZBGet is asked, once the answer over the rows says nothing could be read.
  async lost() {
    const p = page(() => null, 'checking');
    p.ctx.MM.settings.downloading.known = { ...VERDICTS.running_out, checking: true };
    p.ctx.MM.settings.downloadingSummary.paint();
    const asking = p.line();
    p.dot('warn lost');
    p.ctx.MM.settings.downloadingSummary.paint();
    return { asking, lost: p.line() };
  },

  // What NZBGet was last heard to fail at, and a warning of it that has passed since.
  async remembered() {
    const p = page(() => null, 'checking');
    const D = p.ctx.MM.settings.downloading;
    D.known = read('stop', [down], { nzbget: client('nzbget_down'), checking: true });
    p.ctx.MM.settings.downloadingSummary.paint();
    const stale = { entry: p.entry(), line: p.line() };
    const q = page(() => null, 'checking');
    const E = q.ctx.MM.settings.downloading;
    E.known = read('care', [renames], { checking: true });
    q.ctx.MM.settings.downloadingSummary.paint();
    const warned = q.line();
    q.dot('ok');
    E.data = read('ready', []);
    q.ctx.MM.settings.downloadingSummary.paint();
    return { stale, warned, kept: q.kept() };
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
