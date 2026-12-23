// Runs the real downloads/say.js over downloads_fixtures.json and prints what it says as JSON.
// Usage: node downloads_say_harness.js <scenario>
'use strict';
process.env.TZ = 'UTC';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const answers = JSON.parse(fs.readFileSync(path.join(__dirname, 'downloads_fixtures.json'), 'utf8'));
let NOW = Date.UTC(2026, 2, 5, 18);

class Clocked extends Date {
  constructor(...a) { if (a.length) super(...a); else super(NOW); }
  static now() { return NOW; }
}
// Alone, as the TV app loads it: none of the pages' other scripts, and no locale formats.
const ctx = vm.createContext({ window: {}, Date: Clocked });
const SOURCE = fs.readFileSync(path.join(JS, 'downloads/say.js'), 'utf8');
vm.runInContext('delete Object.assign; delete Date.prototype.toLocaleDateString; delete Date.prototype.toLocaleTimeString;', ctx);
require('./fake_reach')(ctx);
vm.runInContext(SOURCE, ctx);
const D = ctx.window.MM.downloads;

const find = (who, key) => answers[who].items.find((i) => i.key === key);
const all = (who, outage, setup) => Object.fromEntries(answers[who].items.map((i) => [i.key, {
  say: D.say(i, outage, setup), facts: D.facts(i, outage, setup), why: D.why(i), episodes: D.episodes(i), pill: D.pill(i, outage),
}]));

// What of the chip is over each moment that has something over it.
const CHIPS = {
  disk: { outage: 'paused', stops: ['nzbget_full'] },
  quota: { outage: '', stops: ['used_up 2026-01-06T02:00:00+00:00'] },
  away: { outage: 'unreached' },
  out: { outage: 'signedout' },
};

/* Every moment of downloads_rows.json as it is told, a line a row. */
function rows(who) {
  const made = JSON.parse(fs.readFileSync(path.join(__dirname, 'downloads_rows.json'), 'utf8'));
  NOW = Date.parse(made.now);
  return Object.fromEntries(Object.entries(made.moments).map(([name, moment]) => {
    const over = D.over(CHIPS[name]);
    return [name, moment[who].rows.map((row) => {
      const t = D.tell(row, over);
      return [t.big, t.short, t.said, t.line, t.time ? 'time' : '', t.bar ? (t.still ? 'still' : 'bar') : '', D.part(row), D.ready(row),
        row.state === 'looking' || row.state === 'later' ? D.why(row, who === 'admin') : ''].join('|');
    })];
  }));
}

const scenarios = {
  rowsAdmin: () => rows('admin'),
  rowsViewer: () => rows('member'),
  rowsEdge: () => {
    const made = JSON.parse(fs.readFileSync(path.join(__dirname, 'downloads_rows.json'), 'utf8'));
    NOW = Date.parse(made.now);
    const film = made.moments.one.admin.rows[0];
    const tell = (more, over) => { const t = D.tell(Object.assign({}, film, more), over); return [t.big, t.line, t.done]; };
    return {
      getting: tell({ state: 'getting' }),
      hold: tell({ state: 'hold', percent: 0 }),
      finished: tell({ state: 'ready' }),
      noTime: tell({ left: null }),
      long: tell({ left: 3599 }),
      filing: tell({ state: 'placing' }, D.over({ outage: 'filing' })),
      spentWhenOver: D.over({ stops: ['used_up 2026-01-05T02:00:00+00:00'] }),
      days: ['2026-01-09T09:00:00Z', '2026-01-20T09:00:00Z', '2026-01-05T18:00:00Z', null].map(D.when),
      numbers: [[1, 2, 3, 5], [7, 8], [4]].map(D.numbers),
    };
  },
  // node's own copy of acorn reads it as ES5.
  es5: () => {
    const acorn = require('internal/deps/acorn/acorn/dist/acorn');
    try { acorn.parse(SOURCE, { ecmaVersion: 5 }); return 'ES5'; } catch (e) { return e.message; }
  },
  admin: () => all('admin'),
  viewer: () => all('viewer'),
  client: () => all('admin', 'client'),
  unreached: () => all('admin', 'unreached'),
  setup: () => all('admin', null, 'Add an indexer in Settings and it starts looking.'),
  notesOf: () => {
    const [outage, stops, admin] = JSON.parse(process.argv[3]);
    return D.notes(outage, stops, admin, NOW).map((n) => ({ title: n.title, line: n.line, href: n.link && n.link.href }));
  },
  notes: () => {
    const notes = (outage, stops, admin) => D.notes(outage, stops, admin, NOW).map((n) => [n.title, n.line, n.link && n.link.href]);
    return {
      spent: notes('', ['indexer_key', 'indexer_down'], true),
      causes: Object.fromEntries(['no_nzbget', 'nzbget_off', 'nzbget_down', 'nzbget_address', 'nzbget_login', 'nzbget_never',
        'nzbget_password_unreadable', 'nzbget_no_history', 'nzbget_paused', 'nzbget_news_server', 'nzbget_no_news', 'not_started', 'no_indexer',
        'indexers_off', 'indexer_key', 'no_folders', 'category_missing', 'library_away', 'folder_missing', 'folder_slow', 'folder_unseen',
        'not_writable'].map((code) => [code, notes('', [code], true)[0]])),
      several: notes('client', ['nzbget_login', 'indexers_off', 'folder_missing'], true),
      viewer: notes('', ['indexers_off'], false),
      none: notes('', [], true),
      lost: notes('unreached', ['indexers_off'], true),
      engine: notes('engine', [], true),
    };
  },
  emptyFolder: () => {
    const film = { ...find('admin', 'movie-503'), asks: { folder: 'films', page: 'settings/files/library-1' } };
    const theirs = { ...find('viewer', 'movie-502'), stuck: 'disk', asks: { folder: 'anime', page: '' } };
    return {
      sub: D.say(film).sub, facts: D.facts(film), viewers: D.say(theirs).sub,
      unwritable: D.say({ ...film, asks: { ...film.asks, unwritable: true } }).sub,
      notes: D.notes('', ['library_empty'], true, NOW).map((n) => n.line),
    };
  },
  // One whose title plays, so that Play stands where the list says its state.
  playsAndWaits: () => [false, true].map((making) => D.say({ ...find('admin', 'movie-513'), making, copy: 'another', play: '/play', room: {} }).sub),
  // A show of several seasons, many episodes of which come one after another.
  busy: () => {
    const show = { ...find('admin', 'tv-601'), season: null, episode: null, ready: 0, of: 0, play: null, episodes: undefined, size: undefined,
      seasons: [{ n: 1, missing: 5 }, { n: 2, missing: 8 }], percent: 45, minutes: 4, left: 180, coming: 84, who: undefined };
    const says = (item, outage) => { const s = D.say(item, outage); return [s.when, s.sub, s.pct]; };
    return {
      way: says(show), plays: says({ ...show, play: '/p' }), facts: D.facts(show), pill: D.pill(show, null, { percent: true }).text,
      // Where Play stands, the word it takes the place of is in the line.
      nearly: ['almost_ready', 'queued', 'paused'].map((state) => says({ ...show, state, play: '/p' })),
      held: says({ ...show, play: '/p' }, 'client'),
      still: { say: says({ ...show, left: null }), facts: D.facts({ ...show, left: null }), pill: D.pill({ ...show, left: null }).text },
      stuck: ['Season 1, episode 2: The copy is locked.', ''].map((why) => D.why({ ...show, group: 'needs', stuck: 'other', part: 'Episode 2', why })),
      replaced: says({ ...show, seasons: [{ n: 1, replacing: 2 }], season: 1, state: 'stuck', group: 'looking', copy: 'another', told: 'none_taken', looking: false }),
      apart: D.episodes({ ...show, season: 1, episodes: [1, 2].map((n) => ({ n, name: '', state: 'moving', play: null })) }).note,
      last: says({ ...show, season: 1, episode: 5, left: 4, coming: 1, seasons: undefined }),
    };
  },
  filing: () => {
    const moving = { ...find('admin', 'movie-512'), minutes: null };
    return {
      say: D.say(moving, 'filing'), pill: D.pill(moving, 'filing', { percent: true }),
      notes: D.notes('filing', ['folder_missing', 'library_away'], true, NOW).map((n) => [n.title, n.line]),
      viewer: D.notes('filing', [], false, NOW).map((n) => [n.title, n.line]),
    };
  },
  failedCopy: () => {
    const item = { ...find('admin', 'movie-503'), state: 'searching', told: 'failed', sought: true, looking: false, group: 'looking' };
    return { say: D.say(item), facts: D.facts(item) };
  },
  usedUp: () => {
    const of = (stops, admin) => D.notes('', stops, admin, NOW).map((n) => [n.title, n.line, n.tone, !!n.link]);
    const until = 'used_up 2026-03-05T23:30:00+00:00';
    return {
      admin: of([until], true), viewer: of([until], false), unknown: [...of(['used_up'], true), ...of(['used_up'], false)],
      over: [true, false].flatMap((admin) => of(['used_up 2026-03-05T17:59:00+00:00'], admin)),
      beside: of(['folder_missing', until], true), full: of(['nzbget_full'], true),
    };
  },
  put_off: () => {
    const as = (who, told, sought) => {
      const item = { ...find(who, 'movie-503'), told, sought, looking: false, next_look: '2026-03-05T23:30:00+00:00' };
      return { pill: D.pill(item).text, facts: D.facts(item) };
    };
    const each = (who) => Object.fromEntries(['turn', 'daily_limit', 'unavailable', 'client_busy', 'unheard', 'not_fetched'].map((told) => [told, as(who, told, false)]));
    return { admin: each('admin'), viewer: each('viewer'), before: as('viewer', 'daily_limit', true).pill };
  },
  grouped: () => {
    const of = (stops, admin) => D.notes('', stops, admin, NOW).map((n) => [n.title, n.line, n.tone]);
    return {
      same: of(['no_folders', 'category_missing'], true),
      mixed: of(['indexers_off', 'folder_missing'], true),
      unset: of(['no_indexer'], true),
      viewer: of(['find'], false),
      outages: Object.fromEntries(['client', 'paused', 'news_server', 'engine', 'starting', 'unreached']
        .map((code) => [code, D.outage(code, true, NOW).tone])),
    };
  },
  // The rows of Downloads: one time each.
  arrivals: () => {
    const row = (more) => ({ kind: 'film', state: 'downloading', percent: 40, minutes: 75, season: null, episodes: [], copy: '', who: [], ...more });
    const show = { kind: 'show', season: 2, episodes: [[2, 4]] };
    return [[row()], [row({ minutes: null })], [row(show)], [row({ ...show, season: null, episodes: [[1, 1], [2, 1]] })], [row({ copy: 'another' })],
      [row({ ...show, copy: 'another' })], [row({ ...show, copy: 'better', episodes: [1, 2, 3, 4].map((n) => [2, n]) })],
      [row({ ...show, episodes: [[2, 1], [2, 2], [2, 5]] })], [row({ ...show, season: 0, episodes: [[0, 2]] })],
      [row(), 'client'], [row({ state: 'almost_ready', percent: 100 }), 'filing'], [row({ who: ['mia', 'sam', 'jo'] })]].map((a) => D.arrival(a[0], a[1] || ''));
  },
  made: () => {
    const show = find('admin', 'tv-601');
    const searching = find('admin', 'movie-503');
    return {
      // A film or episode in place that Plex does not list yet is never "Ready".
      arriving: D.say({ ...find('admin', 'movie-510'), arriving: true, play: null }),
      misfiled: ['film', 'show'].map((kind) => {
        const item = { ...find('viewer', 'movie-502'), kind, state: 'needs_attention', stuck: 'admin', told: 'misfiled', arriving: true, play: null };
        return { ...D.say(item), pill: D.pill(item).text };
      }),
      arrivingPill: D.pill({ ...find('admin', 'movie-510'), arriving: true, play: null }),
      several: D.episodes({ ...show, episodes: show.episodes.map((e) => (e.n === 5 ? { ...e, state: 'moving' } : e)) }),
      together: D.episodes({ ...show, episodes: show.episodes.map((e) => ({ ...e, state: 'moving', play: null })) }),
      // The episodes are of the season that lands first alone.
      seasons: (() => {
        const two = { ...show, season: null, seasons: [{ n: 1, missing: 5 }, { n: 2, missing: 8 }] };
        const as = (state) => ({ ...two, episodes: show.episodes.map((e) => ({ ...e, state: state(e), play: null })) });
        return {
          together: D.episodes(as(() => 'moving')),
          next: D.episodes(two).note,
          some: D.episodes(as((e) => (e.n < 4 ? 'ready' : 'waits'))).note,
          sub: D.say({ ...two, play: null }).sub,
        };
      })(),
      one: D.episodes({ ...show, episodes: show.episodes.slice(0, 1) }),
      long: D.say({ ...find('admin', 'movie-512'), minutes: 1285 }).when,
      short: D.say({ ...find('admin', 'movie-512'), minutes: 0 }).when,
      noTime: D.say({ ...find('admin', 'movie-512'), minutes: null, percent: null }),
      told: Object.fromEntries(['daily_limit', 'unavailable', 'none_found', 'library_away', 'unheard'].map((told) => [told, D.facts({ ...searching, told })])),
      turn: (() => {
        const item = { ...searching, looking: false, told: 'turn', group: 'way', sought: false };
        return { say: D.say(item), facts: D.facts(item), viewers: D.facts({ ...item, can: [] }) };
      })(),
      viewersDisk: D.say({ ...find('viewer', 'movie-502'), stuck: 'disk' }),
      viewerNoneTaken: D.facts({ ...find('viewer', 'movie-503'), told: 'none_taken' }),
      anothers: ['admin', 'viewer'].map((who) => D.facts({ ...find(who, 'movie-503'), told: 'anothers', next_look: null })),
      unsureRoom: D.facts({ ...searching, told: 'unsure_no_space', next_look: null }),
      nothing: D.pill(null),
      held: (() => {
        const item = { ...find('admin', 'movie-501'), percent: 38, size: { done: 1610612736, total: 4294967296 } };
        const viewers = { ...find('viewer', 'movie-501'), percent: 38 };
        return {
          say: D.say(item), facts: D.facts(item), pills: [D.pill(item).pct, D.pill({ ...item, state: 'paused', stuck: undefined }).pct], viewer: D.say(viewers), viewerFacts: D.facts(viewers),
          waiting: D.say({ ...find('admin', 'movie-513'), percent: 38 }),
          paused: D.say({ ...find('admin', 'movie-514'), state: 'paused', percent: 38 }, 'paused'),
        };
      })(),
      better: (() => {
        const item = { ...find('admin', 'movie-508:better'), state: 'needs_attention', stuck: 'other', why: 'The copy is locked.',
          percent: null, minutes: null, play: null, can: ['another', 'stop'] };
        return { say: D.say(item), why: D.why(item), facts: D.facts(item), pill: D.pill(item) };
      })(),
      percent: ['movie-512', 'movie-501', 'movie-503', 'tv-601', 'movie-508:better'].map((k) => D.pill(find('admin', k), null, { percent: true }).text),
      percentOnHold: D.pill(find('admin', 'movie-512'), 'client', { percent: true }).text,
      noPercent: D.pill({ ...find('admin', 'movie-512'), percent: null }, null, { percent: true }).text,
      outage: Object.fromEntries(['off', 'starting', 'engine', 'client', 'news_server', 'paused', 'unreached'].map((c) => [c, D.outage(c, true, NOW - 2 * 60000)])),
      viewerOutage: D.outage('unavailable', false, NOW),
    };
  },
};

process.stdout.write(JSON.stringify(scenarios[process.argv[2]]()));
