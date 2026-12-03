// The TV app's title screen (static/js/tv/title.js) in tv_harness.js's fake TV: a title that has
// come into the library, the Keep of a show's seasons, a season that fails to load or answers late
// and a title mediaman cannot read. Usage: node --expose-internals tv_title_harness.js <scenario> [arg]
'use strict';
const { tv, ready, film, SCREENS, OK } = require('./tv_harness');

const DOWN = 40, LEFT = 37, RIGHT = 39;

const MOVIE = (more) => ({
  ok: true, ref: 'movie-101', kind: 'movie', in_library: true, library_ref: 'movie-101', title: 'Glass Orchard', year: 2024,
  runtime_min: 126, genres: ['Drama'], ratings: {}, play: { label: 'Resume', href: '/watch/play/101?resume=1', minutes_left: 42 },
  leaving: null, leaving_seasons: [], keep_allowed: false, seasons: [], more_seasons: [], episodes: [], seasons_request: null, download: null,
  cast: [{ person_id: 7, name: 'Ana Lund', character: 'June' }],
  ...more,
});
const EPISODE = (n) => ({ number: n, title: 'Episode ' + n, minutes: 50, thumb_url: null, key: 'e' + n, state: 'none', watched: false });
const SEASON = (n, selected) => ({ number: n, name: 'Season ' + n, episode_count: 2, key: 's' + n, selected, watched: false, in_library: true, status: 'held', askable: false });
const SHOW = (more) => MOVIE({
  ref: 'show-5', kind: 'show', library_ref: 'show-5', title: 'Severed', season_count: 2, play: { label: 'Play S1 E2', href: '/watch/play/e2' },
  seasons: [SEASON(1, true), SEASON(2, false)], episodes: [EPISODE(1), EPISODE(2)],
  ...more,
});

// The title `ref` opened over Home, with `answers` as the server's. `laid`: its cards have the
// width tv-title.css gives them, and 26 px to the next, as a TV lays them out.
async function titled(ref, answers, laid) {
  const t = tv({ kept: 'tok', app: { script: SCREENS } });
  t.answers.poll = () => ready({ play: null });
  t.answers['app/home'] = { rows: [] };
  Object.assign(t.answers, answers);
  t.run();
  await t.step(50);
  if (laid) {
    const make = t.appDoc.createElement;
    t.appDoc.createElement = (tag) => Object.defineProperties(make(tag), {
      offsetWidth: { get() { return /\bis-wide\b/.test(this.className) ? 420 : 0; } },
      offsetLeft: { get() { return this.parentNode ? this.parentNode.children.indexOf(this) * (this.offsetWidth + 26) : 0; } },
    });
  }
  t.win.TV.screen.push('title', { ref });
  await t.step(400);
  const doc = t.appDoc;
  const screen = () => doc.querySelectorAll('.tv-scr').filter((n) => !/is-out/.test(n.className)).pop();
  const all = (sel) => screen().querySelectorAll(sel).concat(doc.getElementById('tvx').querySelectorAll(sel));
  t.labels = (sel = '.tvt-btns .tvt-btn') => all(sel).map((b) => b.textContent);
  // Presses what says `text`, where there is one, as a remote does: the focus goes to it first.
  t.hit = (text, sel = '[data-f]') => all(sel).filter((n) => n.textContent.indexOf(text) >= 0).slice(0, 1).forEach((n) => {
    t.win.TV.focus.to(n);
    n.click();
  });
  t.note = () => doc.querySelector('.tvt-note').textContent;
  t.toast = () => doc.getElementById('tvx-toast').textContent;
  // What has the focus, and whether it is on the screen at all.
  t.focus = () => {
    const f = t.win.TV.focus.current();
    return { text: f && f.textContent, shown: Boolean(f && screen().contains(f)) };
  };
  return t;
}

const SCENARIOS = {
  // A title opened by its TMDB ref that has since come into the library opens as the library's.
  // `how` 'held' is a server that answers the TMDB ref with the library's title itself.
  async arrived(arg) {
    const [kind, how] = arg.split(':');
    const show = kind === 'show';
    const from = show ? 'tmdb-tv-55' : 'tmdb-movie-77', to = show ? 'show-5' : 'movie-101';
    const held = show ? SHOW() : MOVIE();
    const t = await titled(from, {
      [`app/title/${from}`]: how === 'held' ? held
        : { ...held, ref: from, library_ref: to, play: null, seasons: show ? [{ ...SEASON(1, false), key: null }] : [] },
      [`app/title/${to}`]: held,
      [`app/title/${to}/season/2`]: { ok: true, episodes: [EPISODE(1)] },
    });
    const out = { buttons: t.labels(), focus: t.focus(), tabs: t.labels('.tvt-tab') };
    if (out.tabs.length) {
      t.hit('Season 2', '.tvt-tab');
      await t.step(50);
    }
    t.fireWin('pagehide');
    out.asked = t.sent.map((c) => c.path).filter((p) => p.indexOf('app/title') === 0);
    out.kept = JSON.parse(t.store['mm-tv-route']).route.pop().args.ref;
    out.errors = t.errors;
    return out;
  },
  // A show whose second season, on screen, and first are leaving: Keep and its note are of the one
  // on screen; a second press while the first is asked sends nothing more. The third leaves not.
  async keepSeason() {
    const shown = SHOW({
      keep_allowed: true, seasons: [SEASON(1, false), SEASON(2, true), SEASON(3, false)],
      leaving_seasons: [{ season: 1, days: 5, keep_id: 'k1' }, { season: 2, days: 2, keep_id: 'k2' }],
    });
    const t = await titled('show-5', {
      'app/title/show-5': shown,
      'app/title/show-5/season/1': { ok: true, episodes: [EPISODE(1)] },
      'app/title/show-5/season/3': { ok: true, episodes: [EPISODE(1)] },
      'app/keep': [200, { ok: true, undo: true }, null, 3000],
      'app/unkeep': [200, { ok: true }, null, 3000],
    });
    const out = { before: { note: t.note(), buttons: t.labels() } };
    for (let i = 0; i < 2; i++) {
      t.hit('Keep season 2');
      await t.step(400);
      t.hit('30 days', '.tvx-btn');
      await t.step(400);
    }
    await t.step(3000);
    out.kept = { note: t.note(), buttons: t.labels(), said: t.toast(), focus: t.focus() };
    t.hit('Season 3', '.tvt-tab');
    await t.step(50);
    out.third = { note: t.note(), buttons: t.labels() };
    t.hit('Season 1', '.tvt-tab');
    await t.step(50);
    out.other = { note: t.note(), buttons: t.labels() };
    t.hit('Undo keep');
    t.hit('Undo keep');
    await t.step(3500);
    out.undone = { said: t.toast(), buttons: t.labels(), focus: t.focus() };
    out.keeps = t.paths('app/keep').map((c) => c.body);
    out.unkeeps = t.paths('app/unkeep').length;
    out.errors = t.errors;
    return out;
  },
  // Keep pressed and its days chosen, the person moves to Play before the save answers: the
  // answer leaves the focus on Play. Left on the pressed Keep, it goes to Undo.
  async keepMoved(how) {
    const t = await titled('show-5', {
      'app/title/show-5': SHOW({ keep_allowed: true, leaving_seasons: [{ season: 1, days: 5, keep_id: 'k1' }] }),
      'app/keep': [200, { ok: true, undo: true }, null, 1500],
    });
    t.hit('Keep season 1');
    await t.step(400);
    t.hit('30 days', '.tvx-btn');
    await t.step(400);
    if (how === 'moved') {
      t.key(LEFT);
      await t.step(50);
    }
    const out = { before: t.focus() };
    await t.step(2000);
    out.after = t.focus();
    out.buttons = t.labels();
    out.errors = t.errors;
    return out;
  },
  // The focus resting on a season's tab asks for the seasons beside it ahead; passing over a tab
  // asks for nothing, and one asked ahead is drawn without being asked again.
  async seasonAhead() {
    const t = await titled('show-5', {
      'app/title/show-5': SHOW({ season_count: 3, seasons: [SEASON(1, true), SEASON(2, false), SEASON(3, false)] }),
      'app/title/show-5/season/2': { ok: true, episodes: [EPISODE(1), EPISODE(2)] },
      'app/title/show-5/season/3': { ok: true, episodes: [EPISODE(1)] },
    });
    const asked = () => [2, 3].map((n) => t.paths('app/title/show-5/season/' + n).length);
    const out = { opened: asked() };
    t.win.TV.focus.to(t.appDoc.querySelectorAll('.tvt-tab')[0]);
    await t.step(400);
    out.rested = asked();
    t.key(RIGHT);
    await t.step(100);
    out.passing = asked();
    await t.step(400);
    out.moved = { asked: asked(), eps: t.labels('.is-eps .tvt-card .tvt-cap'), on: t.appDoc.querySelector('.tvt-tab.is-on').textContent };
    out.errors = t.errors;
    return out;
  },
  // A season asked ahead whose answer is still out when it is chosen: the answer that is out serves
  // (`how`: 'ok', or 'fail' for a first answer that fails, so that the choice asks again; 'away'
  // for the person going back to season 1 and onto an episode before the answer comes).
  async aheadChosen(how) {
    const t = await titled('show-5', {
      'app/title/show-5': SHOW({ season_count: 2 }),
    });
    let calls = 0;
    t.answers['app/title/show-5/season/2'] = () => (++calls === 1 && how === 'fail'
      ? [502, { ok: false, error: 'unreachable' }, null, 700]
      : [200, { ok: true, episodes: [EPISODE(1), EPISODE(2)] }, null, calls === 1 ? 700 : 50]);
    t.win.TV.focus.to(t.appDoc.querySelectorAll('.tvt-tab')[0]);
    await t.step(350);
    t.hit('Season 2', '.tvt-tab');
    await t.step(50);
    const out = { waiting: t.appDoc.querySelector('.is-eps .tvt-track').textContent, asked: t.paths('app/title/show-5/season/2').length };
    if (how === 'away') {
      t.hit('Season 1', '.tvt-tab');
      await t.step(50);
      t.win.TV.focus.to(t.appDoc.querySelectorAll('.is-eps .tvt-card')[1]);
    }
    await t.step(1000);
    out.eps = t.labels('.is-eps .tvt-card .tvt-cap');
    out.on = t.appDoc.querySelector('.tvt-tab.is-on').textContent;
    out.focus = t.focus();
    out.asked = t.paths('app/title/show-5/season/2').length;
    out.errors = t.errors;
    return out;
  },
  // A season that fails to load offers Try again in its row; pressed, it asks again.
  async seasonFails() {
    const t = await titled('show-5', {
      'app/title/show-5': SHOW(),
      'app/title/show-5/season/2': [502, { ok: false, error: 'plex_unreachable' }],
    });
    // The focus rests on the tab, as the remote leaves it.
    t.win.TV.focus.to(t.appDoc.querySelectorAll('.tvt-tab')[1]);
    await t.step(400);
    const eps = () => t.appDoc.querySelector('.is-eps .tvt-track');
    const out = { failed: { said: eps().textContent, focus: t.focus() } };
    t.key(DOWN);
    await t.step(50);
    out.down = t.focus();
    t.answers['app/title/show-5/season/2'] = [200, { ok: true, episodes: [EPISODE(1), EPISODE(2)] }, null, 500];
    t.key(OK);
    await t.step(50);
    out.asking = { said: eps().textContent, focus: t.focus() };
    await t.step(600);
    out.loaded = t.labels('.is-eps .tvt-card .tvt-cap');
    out.asked = t.paths('app/title/show-5/season/2').length;
    out.errors = t.errors;
    return out;
  },
  // A season asked for twice, its first answer in while the second is still out: what the second
  // answers (`how`, 'fail' or 'ok') leaves the episodes on screen, and the focus on the one it was.
  async lateSeason(how) {
    const t = await titled('show-5', {
      'app/title/show-5': SHOW(),
      'app/title/show-5/season/2': [200, { ok: true, episodes: [EPISODE(1), EPISODE(2)] }, null, 500],
    });
    t.hit('Season 2', '.tvt-tab');
    await t.step(50);
    t.hit('Season 1', '.tvt-tab');
    await t.step(50);
    t.answers['app/title/show-5/season/2'] = how === 'fail' ? [502, { ok: false, error: 'unreachable' }, null, 1500]
      : [200, { ok: true, episodes: [EPISODE(1), EPISODE(2)] }, null, 1500];
    t.hit('Season 2', '.tvt-tab');
    await t.step(600);
    t.win.TV.focus.to(t.appDoc.querySelectorAll('.is-eps .tvt-card')[1]);
    await t.step(1500);
    return {
      asked: t.paths('app/title/show-5/season/2').length,
      eps: t.labels('.is-eps .tvt-card .tvt-cap'), focus: t.focus(), errors: t.errors,
    };
  },
  // A season asked for twice whose first answer fails: the person moves onto its Try again, and
  // the second (`how`, 'ok' or 'fail') comes in later. The focus stays in the row, on screen.
  async seasonRace(how) {
    const t = await titled('show-5', {
      'app/title/show-5': SHOW(),
      'app/title/show-5/season/2': [502, { ok: false, error: 'unreachable' }, null, 300],
    });
    t.hit('Season 2', '.tvt-tab');
    await t.step(50);
    t.hit('Season 1', '.tvt-tab');
    await t.step(50);
    t.answers['app/title/show-5/season/2'] = how === 'fail' ? [502, { ok: false, error: 'unreachable' }, null, 1500]
      : [200, { ok: true, episodes: [EPISODE(1), EPISODE(2)] }, null, 1500];
    t.hit('Season 2', '.tvt-tab');
    await t.step(400);
    t.key(DOWN);
    await t.step(50);
    const out = { retry: t.focus() };
    await t.step(1500);
    out.after = t.focus();
    t.key(DOWN);
    await t.step(50);
    out.down = t.focus();
    out.asked = t.paths('app/title/show-5/season/2').length;
    out.errors = t.errors;
    return out;
  },
  // A film opened by its TMDB ref, said to be in the library, whose library title then fails: it
  // opens as the TMDB title, and is kept by that ref to look for the library's again.
  async jumpFails() {
    const t = await titled('tmdb-movie-77', {
      'app/title/tmdb-movie-77': { ...MOVIE(), ref: 'tmdb-movie-77', library_ref: 'movie-101', play: null },
      'app/title/movie-101': [404, { ok: false, error: 'not_found' }],
    });
    const out = { name: (t.appDoc.querySelector('.tvt-name') || {}).textContent || '', fail: t.appDoc.querySelectorAll('.tvt-fail').length };
    out.focus = t.focus();
    t.fireWin('pagehide');
    out.asked = t.sent.map((c) => c.path).filter((p) => p.indexOf('app/title') === 0);
    out.kept = JSON.parse(t.store['mm-tv-route']).route.pop().args.ref;
    out.errors = t.errors;
    return out;
  },
  // The row slid along to an episode, another season is chosen: its episodes are put in place at
  // once. Each move of the row is told with the transition it had as it was made.
  async seasonStill() {
    const t = await titled('show-5', {
      'app/title/show-5': SHOW({ episodes: [1, 2, 3, 4, 5].map(EPISODE) }),
      'app/title/show-5/season/2': { ok: true, episodes: [EPISODE(1), EPISODE(2)] },
    }, true);
    const track = t.appDoc.querySelector('.is-eps .tvt-track');
    const moves = [];
    let shown = track.style.transform;
    Object.defineProperty(track.style, 'transform', {
      get: () => shown,
      set: (how) => { shown = how; moves.push({ how, transition: track.style.transition || '' }); },
    });
    t.win.TV.focus.to(track.children[3]);
    await t.step(50);
    const slid = moves.length;
    t.hit('Season 2', '.tvt-tab');
    await t.step(400);
    return { slid, switched: moves.slice(slid), transition: track.style.transition || '', errors: t.errors };
  },
  // A library show Plex does not answer for: Try again, focused, reads it again (`how`: 'back'
  // for Plex answering by then, 'still' for it still not answering).
  async plexDown(how) {
    const down = SHOW({ play: null, plex_error: 'unreachable', seasons: [], episodes: [], cast: [] });
    const t = await titled('show-5', { 'app/title/show-5': down });
    const out = { buttons: t.labels(), note: t.note(), focus: t.focus() };
    t.answers['app/title/show-5'] = [200, how === 'back' ? SHOW() : down, null, 300];
    t.hit('Try again');
    await t.step(50);
    out.asking = t.note();
    // Pressed again while Plex is asked: nothing more is asked.
    t.key(OK);
    // Plex has answered by now, and the asking still shows.
    await t.step(450);
    out.held = { buttons: t.labels(), note: t.note(), focus: t.focus() };
    await t.step(800);
    out.after = { buttons: t.labels(), note: t.note(), focus: t.focus() };
    out.page = t.appDoc.querySelector('.tvt-page').className;
    out.asked = t.paths('app/title/show-5').length;
    out.errors = t.errors;
    return out;
  },
  // A library show Plex has no answer for that a second ask can change: `error` is its plex_error.
  async plexRefused(error) {
    const t = await titled('show-5', { 'app/title/show-5': SHOW({ play: null, plex_error: error, seasons: [], episodes: [], cast: [] }) });
    return { buttons: t.labels(), note: t.note(), errors: t.errors };
  },
  // A film with nothing under its buttons (`how` 'bare'), or with its cast ('cast').
  async bare(how) {
    const t = await titled('movie-101', { 'app/title/movie-101': MOVIE(how === 'bare' ? { cast: [] } : {}) });
    return { page: t.appDoc.querySelector('.tvt-page').className, focus: t.focus(), errors: t.errors };
  },
  // A play the server took, after which the TV plays nothing (`how` 'none'), or starts it
  // ('started'), or starts it before the server's answer is in and stops it soon after ('raced').
  async playUnstarted(how) {
    const raced = how === 'raced';
    const t = await titled('movie-101', {
      'app/title/movie-101': MOVIE(), play: raced ? [200, { ok: true, id: 1 }, null, 2500] : { ok: true, id: 1 },
    });
    if (raced) t.answers.poll = () => ready({ play: film() });
    t.hit('Resume');
    await t.step(50);
    if (how === 'started') t.answers.poll = () => ready({ play: film() });
    if (raced) {
      await t.step(4000);
      t.answers.poll = () => ready({ play: null });
    }
    await t.step(8500);
    const out = { said: t.toast() };
    t.hit('Resume');
    await t.step(50);
    out.plays = t.paths('play').length;
    out.errors = t.errors;
    return out;
  },
  // What a title that mediaman cannot read says: `how` is the status and error answered for `ref`.
  async troubled(how) {
    const [status, error, ref = 'movie-101'] = how.split(':');
    const t = await titled(ref, { [`app/title/${ref}`]: [Number(status), { ok: false, error }] });
    return { said: t.appDoc.querySelector('.tvt-fail p').textContent, focus: t.focus() };
  },
};

SCENARIOS[process.argv[2]](process.argv[3]).then((out) => process.stdout.write(JSON.stringify(out)),
  (e) => { console.error(e); process.exit(1); });
