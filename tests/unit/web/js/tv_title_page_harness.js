// The TV app's title screen (static/js/tv/title.js) over the titles of title_fixtures.json, in
// tv_harness.js's fake TV: its one button, its season tiles and the panel of seasons, what it
// sends, and when it reads how the title stands again.
// Usage: node --expose-internals tv_title_page_harness.js <scenario> [arg]
'use strict';
const fs = require('fs');
const path = require('path');
const { tv, ready, film, SCREENS, OK, BACK } = require('./tv_harness');
const FIXTURES = JSON.parse(fs.readFileSync(path.join(__dirname, 'title_fixtures.json'), 'utf8'));

const UP = 38, DOWN = 40, LEFT = 37, RIGHT = 39;
const copy = (x) => JSON.parse(JSON.stringify(x));
const FACES = [{ person_id: 7, name: 'Ana Lund', character: 'June' }, { person_id: 8, name: 'Ansel Reed', character: 'Ferryman' }];
const EPISODE = (n) => ({ number: n, title: 'Episode name ' + n, minutes: 45, thumb_url: null, key: 'e' + n, state: 'none', watched: false });

const fixture = (name) => copy(FIXTURES.titles[name]);
// The address the title is opened by, as Home's cards give it.
const refOf = (d) => d.library_ref || d.tmdb_ref || d.ref;
// What app/title answers for a fixture.
const answerOf = (f) => ({ ...f.d, ok: true, now: f.now, cast: f.d.cast || [], episodes: f.d.episodes || [] });

// A show of `n` seasons nobody has, not followed yet.
function showOf(n) {
  const f = fixture('ttl_none_show');
  const numbers = Array.from({ length: n }, (_, i) => i + 1);
  f.d.more_seasons = numbers.map((i) => ({ number: i, name: 'Season ' + i, episode_count: 8, in_library: false, key: null }));
  f.now.seasons = numbers.map((i) => ({ ...copy(FIXTURES.titles.ttl_none_show.now.seasons[0]), number: i }));
  return f;
}

// The title of `f` opened over Home.
async function titled(f, { old = false } = {}) {
  const t = tv({ kept: 'tok', app: { script: SCREENS, old } });
  t.answers.poll = () => ready({ play: t.playing || null });
  t.answers['app/home'] = { rows: [] };
  t.ref = refOf(f.d);
  t.path = 'app/title/' + t.ref;
  t.answers[t.path] = () => [200, answerOf(f)];
  t.answers[t.path + '/now'] = () => [200, f.now];
  for (let n = 0; n <= 60; n++) {
    t.answers[t.path + '/season/' + n] = () => [200, { ok: true, episodes: [1, 2, 3].map(EPISODE), missing: f.missing || [] }];
  }
  t.run();
  await t.step(50);
  t.win.TV.screen.push('title', { ref: t.ref });
  await t.step(500);
  const doc = t.appDoc;
  const screen = () => doc.querySelectorAll('.tv-scr').filter((n) => !/is-out/.test(n.className)).pop();
  const over = () => doc.getElementById('tvx').querySelectorAll('.tvx-dim').filter((n) => !/is-out/.test(n.className)).pop();
  const text = (sel) => { const n = screen().querySelector(sel); return n ? n.textContent : null; };
  t.screen = screen;
  t.over = over;
  t.all = (sel) => screen().querySelectorAll(sel);
  t.button = () => screen().querySelector('.tvt-main');
  t.line = () => text('.tvt-note');
  t.look = () => ({
    button: t.button().textContent,
    line: t.line(),
    buttons: t.all('.tvt-btns [data-f]').map((b) => b.textContent),
  });
  t.tiles = () => t.all('.tvt-tile').map((n) => [n.querySelector('b').textContent, n.querySelector('small').textContent]);
  // Where the focus is: a zone of the screen, and what it says.
  t.at = () => {
    const at = t.win.TV.focus.current();
    if (!at) return ['none', ''];
    const zone = ['tvt-main', 'tvt-tile', 'tvt-k', 'tvx-btn', 'tva-back', 'tvt-btn'].find((c) => at.classList.contains(c));
    if (zone === 'tvt-tile') return ['tile', at.querySelector('b').textContent];
    if (zone === 'tvt-k') return ['row', at.querySelector('span').textContent];
    if (zone) return [zone.replace(/^tv[tax]-/, ''), at.textContent];
    const card = at.classList.contains('is-face') ? 'cast' : 'episode';
    const cap = at.querySelector('.tvt-cap');
    return [card, cap ? cap.textContent : at.className + ' ' + at.textContent];
  };
  t.press = async (key, wait = 40) => { t.key(key); await t.step(wait); };
  t.dialog = () => {
    const dim = over();
    const box = dim && dim.querySelector('.tvx-dlg');
    // The fake DOM finds no tag with a digit in it: the dialog's children are its title and words.
    return box && { title: box.children[0].textContent, text: box.children[1].textContent, buttons: box.querySelectorAll('.tvx-btn').map((b) => b.textContent) };
  };
  t.panel = () => {
    const dim = over();
    const box = dim && dim.querySelector('.tvt-pn');
    return box && {
      title: box.children[0].textContent,
      rows: box.querySelectorAll('.tvt-k').map((k) => k.querySelector('span').textContent),
      notes: box.querySelectorAll('.tvt-k').map((k) => k.querySelector('small').textContent),
      ticked: box.querySelectorAll('.tvt-k').filter((k) => k.getAttribute('aria-checked') === 'true').length,
      button: box.querySelector('.tvx-btn').textContent,
    };
  };
  t.toast = () => doc.getElementById('tvx-toast').textContent;
  t.sentTo = (path) => t.paths(path).map((c) => c.body);
  t.reads = () => t.paths(t.path + '/now').length;
  return t;
}

const SCENARIOS = {
  // The button and the line, and what the shared words make of the same answer for the web.
  // An admin's OK on the button of a title that needs them, stuck as *stuck* says.
  // OK on the tile of a season that a copy in doubt, or another trouble, holds up.
  async needsSeason(stuck, admin) {
    const f = fixture('ttl_coming_show');
    f.d.admin = admin === 'admin';
    f.now.item = null;
    const season = f.now.seasons.find((n) => n.number === 1);
    Object.assign(season, { status: 'asked', have: 0, part: { state: 'needs_attention', stuck, why: 'It is locked.', kept: { why: '', replaces: [], videos: 1 }, title: 'X' } });
    const t = await titled(f);
    await t.press(DOWN, 100);
    await t.press(OK, 100);
    return { at: t.at(), tiles: t.tiles(), toast: t.toast(), errors: t.errors };
  },
  async needs(name, stuck) {
    const f = fixture(name);
    f.d.admin = true;
    Object.assign(f.now.item, { stuck, kept: { why: '', replaces: [], videos: 1 } });
    const t = await titled(f);
    await t.press(OK, 100);
    return { button: t.look().button, toast: t.toast(), errors: t.errors };
  },

  // A film that is here, said from the sofa to be the wrong one. The server answers the press
  // at once and searches on: a copy is listed only once one was found, *found* seconds later.
  async wrong(found = 'found') {
    const f = fixture('ttl_here');
    let swap = { step: null, reason: null, tried: false };
    const t = await titled(f);
    t.answers['app/another-copy/501'] = () => [200, { ok: true, ...swap }];
    const gets = () => t.paths('app/another-copy/501').filter((c) => c.body === null || c.body === undefined).length;
    const out = { buttons: t.look().buttons, at: t.at() };
    const press = async () => {
      while (t.at()[1] !== out.buttons[out.buttons.length - 1]) await t.press(RIGHT);
      await t.press(OK, 100);
      out.dialog = t.dialog();
      swap = { step: 'looking', reason: 'Looking for a copy that plays.', tried: true };
      await t.press(OK, 100);
    };
    await press();
    out.said = t.toast();
    await t.step(8000);
    out.looking = { line: t.line(), buttons: t.look().buttons, at: t.at()[0] };
    // Out of sight, then left, it asks nothing; opened anew, the swap is taken up again.
    let before = gets();
    t.hide(true);
    await t.step(60000);
    out.hidden = gets() - before;
    t.hide(false);
    t.win.TV.screen.pop();
    await t.step(500);
    before = gets();
    await t.step(60000);
    out.left = gets() - before;
    t.win.TV.screen.push('title', { ref: t.ref });
    await t.step(1000);
    out.anew = { line: t.line(), buttons: t.look().buttons };
    if (found === 'found') {
      swap = { step: 'downloading', reason: null, tried: true };
      f.now = { ...f.now, copy: { ...fixture('ttl_coming').now.item, copy: 'another' } };
      await t.step(15000);
      out.coming = { line: t.line(), buttons: t.look().buttons };
      swap = { step: 'done', reason: 'The new copy is in.', tried: true };
      f.now = { ...f.now, copy: null };
    } else {
      swap = { step: 'waiting', reason: 'No other copy that plays was found yet. mediaman keeps looking.', tried: true };
    }
    await t.step(45000);
    out.end = t.look();
    before = gets();
    await t.step(120000);
    out.after = gets() - before;
    out.errors = t.errors;
    return out;
  },

  async words(name, who, outage) {
    const f = fixture(name);
    if (outage) f.now.outage = outage;
    if (who === 'lost') f.now.plex = { note: 'Its file is lost.', badge: 'B', request: { url: '/x', body: {} } };
    f.d.admin = who === 'admin';
    const t = await titled(f);
    const W = t.win.MM.title.words;
    const stand = W.stand(answerOf(f), copy(f.now), f.d.admin);
    const line = W.line(answerOf(f), copy(f.now), f.d.admin);
    return { ...t.look(), icon: /<path/.test((t.appDoc.querySelector('.tvt-main .tvt-ico') || {}).innerHTML), wants: stand.icon, at: t.at(), web: stand.text, webLine: line ? line.text : '', errors: t.errors };
  },
  // Get to Play: the film is asked for, downloads and arrives, the person watching it all.
  async getToPlay() {
    const f = fixture('ttl_none');
    const t = await titled(f);
    const button = t.button();
    const out = { steps: [] };
    const step = () => out.steps.push({ same: t.button() === button, focused: t.win.TV.focus.current() === button, ...t.look() });
    step();
    t.answers['app/request'] = () => {
      f.now = fixture('ttl_coming').now;
      f.now.library_ref = null;
      return [200, { ok: true, outcome: 'queued', message: 'On the way.' }];
    };
    await t.press(OK, 1000);
    out.asked = t.dialog();
    out.sent = t.sentTo('app/request');
    step();
    const here = fixture('ttl_here');
    const d = { ...here.d, ref: t.ref, library_ref: 'movie-4321' };
    t.answers[t.path] = () => [200, answerOf({ d, now: here.now })];
    t.answers['app/title/movie-4321'] = () => [200, answerOf({ d, now: here.now })];
    f.now = { ...f.now, library_ref: 'movie-4321', item: null };
    await t.step(11000);
    step();
    out.errors = t.errors;
    return out;
  },
  // Get pressed twice at once, then Stop: `how` is what the server says became of it.
  async stop(how) {
    const f = fixture('ttl_none');
    f.d.cast = FACES;
    const t = await titled(f);
    // What Home is told of each press that went through.
    const due = [];
    t.win.TV.homeDue = (refs, got) => due.push([refs.indexOf(t.ref) >= 0, got]);
    t.answers['app/request'] = () => {
      f.now = { ...fixture('ttl_coming').now, library_ref: null, stop: 'movie-501' };
      return [200, { ok: true, outcome: 'queued' }];
    };
    const out = {};
    await t.press(OK, 40);
    await t.press(OK, 1000);
    out.asked = t.sentTo('app/request').length;
    out.coming = [t.look().buttons, t.at()[0]];
    await t.press(RIGHT);
    out.on = t.at();
    await t.press(DOWN);
    await t.press(UP);
    out.back = t.at()[0];
    await t.press(RIGHT);
    t.answers['app/stop'] = () => {
      f.now = how === 'shared' ? { ...f.now, stop: null } : { ...fixture('ttl_none').now };
      return [200, { ok: true, outcome: how }];
    };
    await t.press(OK, 40);
    out.sent = t.sentTo('app/stop');
    out.said = t.toast();
    out.after = [t.look().buttons, t.at()[0]];
    await t.press(OK, 40);
    out.atOnce = t.sentTo('app/request').length;
    await t.step(600);
    await t.press(OK, 40);
    out.later = t.sentTo('app/request').length;
    out.due = due;
    out.errors = t.errors;
    return out;
  },
  // Stop on a show partly here, its season's episodes shown: they are read again.
  async stopEpisodes() {
    const f = fixture('ttl_mixed');
    f.now.stop = 'show-501';
    const looked = copy(FIXTURES.season.missing[0]);
    f.missing = [looked];
    const t = await titled(f);
    await t.press(DOWN, 400);
    t.win.TV.focus.to(t.all('.tvt-tile')[2]);
    await t.step(400);
    await t.press(UP, 400);
    await t.press(RIGHT, 400);
    const said = () => t.all('.is-eps .tvt-miss').map((n) => n.textContent);
    const card = () => t.all('.is-eps .tvt-card')[0];
    const row = () => t.screen().querySelector('.is-eps .tvt-track').parentNode.style.transform;
    const read = () => t.paths(t.path + '/season/3').length;
    const was = { said: said(), read: read(), card: card(), row: row() };
    t.answers['app/stop'] = () => {
      f.now = copy(f.now);
      f.now.stop = null;
      Object.assign(f.now.seasons.find((n) => n.number === 3), { asked: false, part: null, coming: [] });
      f.missing = [{ ...looked, state: 'stopped', wanted: false }];
      return [200, { ok: true, outcome: 'stopped' }];
    };
    const at = t.at();
    await t.press(OK, 1000);
    await t.step(60000);
    return {
      at, after: t.at(), said: [was.said, said()], reads: read() - was.read,
      same: card() === was.card, row: [was.row, row()], errors: t.errors,
    };
  },
  // Only the season that is not out yet has been asked for.
  async askedNotOut() {
    const f = fixture('ttl_none_show');
    Object.assign(f.now.seasons[2], { asked: true, askable: false, part: { state: 'coming', percent: null, minutes: null, looking: false, told: null, day: '2027-03-14', stuck: null } });
    f.now = { ...f.now, tracked: true, item: { ...fixture('ttl_coming_show').now.item, state: 'coming', percent: null, minutes: null, season: 3, day: '2027-03-14' } };
    const t = await titled(f);
    return { line: t.line(), buttons: t.look().buttons, tile: t.tiles()[2][1] };
  },
  // A download that says nothing of how long is left, as Home and Find say it too.
  async untimed() {
    const f = fixture('ttl_coming');
    Object.assign(f.now.item, { minutes: null });
    const t = await titled(f);
    return t.look().button;
  },
  // What a press on Get sends for a show of `arg` seasons: `whole` keeps every tick, `pick` takes
  // the second off, `tracked` is a show already followed.
  async ask(how) {
    const f = how === 'tracked' ? showOf(3) : fixture('ttl_none_show');
    if (how === 'tracked') f.now.tracked = true;
    const t = await titled(f);
    const out = { button: t.button().textContent };
    t.answers['app/request'] = { ok: true, outcome: 'queued' };
    await t.press(OK, 400);
    out.panel = t.panel();
    out.at = t.at();
    if (how === 'pick') {
      await t.press(DOWN);
      out.row = t.at();
      await t.press(OK);
      out.unticked = t.panel();
      await t.press(UP);
    }
    for (let i = 0; i < 3; i++) await t.press(DOWN);
    await t.press(OK, 100);
    out.sent = t.sentTo('app/request');
    out.errors = t.errors;
    return out;
  },
  // A show of `n` seasons: its tiles, what Get opens, and the walk to its button and back.
  async seasons(n) {
    const t = await titled(showOf(Number(n)));
    t.answers['app/request'] = { ok: true, outcome: 'queued' };
    const out = { tiles: t.tiles().length, first: t.at() };
    await t.press(OK, 400);
    out.sent = t.sentTo('app/request').length;
    out.dialog = t.dialog();
    out.panel = t.panel();
    out.at = t.at();
    if (out.panel) {
      for (let i = 0; i < Number(n); i++) await t.press(DOWN, 20);
      out.button = t.at();
      await t.press(UP);
      out.last = t.at();
      for (let i = 0; i < Number(n); i++) await t.press(UP, 20);
      out.top = t.at();
      await t.press(BACK, 400);
    }
    out.closed = t.at();
    await t.press(DOWN);
    for (let i = 0; i < Number(n) + 2; i++) await t.press(RIGHT, 20);
    out.end = t.at();
    await t.step(400);
    out.words = t.all('.tvt-none').map((x) => x.textContent);
    out.errors = t.errors;
    return out;
  },
  // Down from the button to the tiles, the episodes and the cast, and back; and the content under
  // the tiles as the focus goes along them.
  async walk() {
    const f = fixture('ttl_mixed');
    f.d.cast = FACES;
    f.missing = copy(FIXTURES.season.missing);
    const t = await titled(f);
    const out = { tiles: t.tiles(), walk: [t.at()], under: [] };
    const under = () => ({
      at: t.at(),
      words: t.all('.tvt-none').filter((n) => !n.hasAttribute('hidden')).map((n) => n.textContent)[0] || '',
      episodes: t.all('.is-eps .tvt-card').map((c) => c.querySelector('.tvt-cap').textContent + (c.querySelector('.tvt-miss') ? ' | ' + c.querySelector('.tvt-miss').textContent : '')),
    });
    for (const key of [DOWN, DOWN, DOWN, UP, UP, UP]) {
      await t.press(key, 400);
      out.walk.push(t.at());
    }
    await t.press(DOWN, 400);
    for (const key of [LEFT, LEFT, RIGHT, RIGHT, RIGHT, RIGHT]) {
      await t.press(key, 500);
      out.under.push(under());
    }
    out.errors = t.errors;
    return out;
  },
  // A season evicted on a day written out: its tile, and the line under it with the focus there.
  async evictedOn(said) {
    const f = fixture('ttl_mixed');
    f.now.seasons.find((s) => s.number === 1).evicted.said = said;
    const t = await titled(f);
    await t.press(DOWN, 400);
    for (let i = 0; i < 4; i += 1) await t.press(LEFT, 500);
    return { tile: new Map(t.tiles()).get('Season 1'), at: t.at(), line: t.all('.tvt-none').filter((n) => !n.hasAttribute('hidden')).map((n) => n.textContent)[0] || '', errors: t.errors };
  },
  // A season's tile whose words the page says at more length than it has room for, focused.
  async longSaid(what) {
    const f = fixture('ttl_mixed');
    const n = what === 'unlisted' ? 1 : 4;
    const season = f.now.seasons.find((s) => s.number === n);
    if (what === 'unlisted') Object.assign(season, { status: 'not_asked', asked: false, askable: false, refusal: 'not_listed', evicted: null, part: null });
    if (what === 'filing') { f.now.outage = 'filing'; Object.assign(season, { coming: [] }); }
    if (what === 'nearly') { season.part.state = 'almost_ready'; season.coming = [{ n: 10, percent: 100 }]; }
    const t = await titled(f);
    t.win.TV.focus.to(t.all('.tvt-tile').filter((b) => b.querySelector('b').textContent === 'Season ' + n)[0]);
    await t.step(600);
    return { tile: new Map(t.tiles()).get('Season ' + n), line: t.all('.tvt-none').filter((b) => !b.hasAttribute('hidden')).map((b) => b.textContent)[0] || '', errors: t.errors };
  },
  // A season an admin deleted, as an admin sees it with the focus on its tile.
  async removed() {
    const f = fixture('ttl_mixed');
    f.d.admin = true;
    Object.assign(f.now.seasons.find((n) => n.number === 1), { status: 'not_asked', asked: false, askable: true, refusal: 'removed', evicted: null, part: null });
    const t = await titled(f);
    t.win.TV.focus.to(t.all('.tvt-tile').filter((n) => n.querySelector('b').textContent === 'Season 1')[0]);
    await t.step(600);
    return t.all('.tvt-none').filter((n) => !n.hasAttribute('hidden')).map((n) => n.textContent)[0] || '';
  },
  // The panel of a show of three seasons, of which an admin deleted the first; then of a show with
  // that one alone to get.
  async deletedInPanel() {
    const f = showOf(3);
    f.now.tracked = true;
    f.now.seasons[0].refusal = 'removed';
    const t = await titled(f);
    t.answers['app/request'] = { ok: true, outcome: 'queued' };
    await t.press(OK, 400);
    const out = { panel: t.panel() };
    for (let i = 0; i < 3; i++) await t.press(DOWN);
    await t.press(OK, 100);
    out.sent = t.sentTo('app/request');
    const one = showOf(1);
    one.now.tracked = true;
    one.now.seasons[0].refusal = 'removed';
    const u = await titled(one);
    u.answers['app/request'] = { ok: true, outcome: 'queued' };
    out.button = u.button().textContent;
    await u.press(OK, 400);
    out.dialog = u.dialog();
    out.one = u.sentTo('app/request');
    out.errors = t.errors.concat(u.errors);
    return out;
  },
  // A viewer opens a show all of which an admin deleted; and how a season of several episodes reads
  // on its tile.
  async viewerDeleted() {
    const f = showOf(2);
    f.now.tracked = true;
    f.now.seasons.forEach((s) => { s.refusal = 'removed'; s.askable = false; });
    const t = await titled(f);
    const g = showOf(2);
    Object.assign(g.now.seasons[0], { status: 'asked', asked: true, part: { state: 'downloading', percent: 41, minutes: 12, looking: false, told: null, day: null, stuck: null },
      coming: [{ n: 1, percent: 41 }, { n: 2, percent: 12 }] });
    const u = await titled(g);
    return { button: t.button().textContent, line: t.look().line, tile: u.all('.tvt-tile')[0].querySelector('small').textContent, errors: t.errors.concat(u.errors) };
  },
  // A show all of which an admin deleted.
  async allDeleted() {
    const f = showOf(3);
    f.now.tracked = true;
    f.now.seasons.forEach((s) => { s.refusal = 'removed'; });
    const t = await titled(f);
    t.answers['app/request'] = { ok: true, outcome: 'queued' };
    const out = { button: t.button().textContent, tile: t.all('.tvt-tile')[0].querySelector('small').textContent };
    await t.press(OK, 400);
    out.dialog = t.dialog();
    out.sent = t.sentTo('app/request');
    out.errors = t.errors;
    return out;
  },
  // A title with nothing on its way, back from standby.
  async standby() {
    const t = await titled(fixture('ttl_none'));
    const before = t.reads();
    t.hide(true);
    t.hide(false);
    await t.step(100);
    return [before, t.reads()];
  },
  // OK on the tile of a season that is not here.
  async tileOk() {
    const t = await titled(fixture('ttl_mixed'));
    t.answers['app/request'] = { ok: true, outcome: 'queued' };
    const tile = t.all('.tvt-tile').filter((n) => n.querySelector('b').textContent === 'Season 1')[0];
    t.win.TV.focus.to(tile);
    await t.press(OK, 400);
    const out = { dialog: t.dialog(), sent: t.sentTo('app/request'), after: t.at() };
    out.errors = t.errors;
    return out;
  },
  // Old fields of the answer that say otherwise than `now`.
  async oldFields() {
    const f = fixture('ttl_none_show');
    f.d.download.state = 'downloading';
    f.d.download.pct = 40;
    f.d.more_seasons.forEach((s) => Object.assign(s, { status: 'downloading', asked: true, askable: false, refusal: 'leaving' }));
    f.d.evicted_note = 'Season 1 was evicted on 21 November to make room.';
    f.d.evicted_seasons = [{ season: 1, step: 'queued', pct: null }];
    Object.assign(f.d, { seasons_pending: true, show_tracked: true, download_again: true });
    const t = await titled(f);
    const out = { ...t.look(), tiles: t.tiles(), errors: t.errors };
    const film = fixture('ttl_none');
    film.d.download.state = 'searching';
    film.d.evicted = { step: 'downloading', pct: 40 };
    film.d.evicted_note = 'Evicted yesterday.';
    const u = await titled(film);
    out.film = u.look();
    return out;
  },
  // How often `now` is read: `how` names what stands, or what covers the screen.
  async reads(how) {
    const name = { nothing: 'ttl_none', searching: 'ttl_lost', off: 'ttl_off', starting: 'ttl_starting' }[how] || (how === 'plex' ? 'ttl_none' : 'ttl_coming');
    const f = fixture(name);
    f.d.cast = FACES;
    if (how === 'plex') f.now.plex = { note: 'N', badge: 'B' };
    if (how === 'nearly') f.now.item.state = 'almost_ready';
    if (how === 'full') f.now.item.percent = 100;
    const t = await titled(f);
    if (how === 'covered') {
      t.win.TV.screen.push('person', { id: 7, name: 'Ana Lund' });
      await t.step(400);
    }
    if (how === 'film') {
      t.win.MMTV.mode = () => 'play';
    }
    if (how === 'hidden') t.hide(true);
    const from = t.reads();
    await t.step(61000);
    const out = { reads: t.reads() - from, whole: t.paths(t.path).length };
    if (how === 'hidden') {
      t.hide(false);
      await t.step(100);
      out.shown = t.reads() - from;
    }
    if (how === 'left') {
      t.win.TV.screen.pop();
      await t.step(400);
      const gone = t.reads();
      await t.step(61000);
      out.after = t.reads() - gone;
    }
    out.errors = t.errors;
    return out;
  },
  // A title nobody can look for yet, as setup is not done.
  async setup() {
    const f = fixture('ttl_none');
    f.now.setup = 'Downloading is not set up yet. An admin has to finish it.';
    const t = await titled(f);
    const out = { before: t.look() };
    await t.press(OK, 400);
    out.dialog = t.dialog();
    out.toast = t.toast();
    out.sent = t.sentTo('app/request').length;
    f.now = { ...fixture('ttl_setup').now, setup: f.now.setup };
    const u = await titled(f);
    out.reload = u.look();
    out.errors = t.errors.concat(u.errors);
    return out;
  },
  // A press the server turns down.
  async refused() {
    const t = await titled(fixture('ttl_none'));
    t.answers['app/request'] = [502, { ok: false, error: 'no', message: 'mediaman said no', outcome: 'refused' }];
    await t.press(OK, 100);
    return { ...t.look(), at: t.at(), error: /\bis-err\b/.test(t.screen().querySelector('.tvt-note').className), errors: t.errors };
  },
  // mediaman's own crash, a 500 that says nothing, at a play and at a title's read.
  async crashed() {
    const t = await titled(fixture('ttl_here'));
    t.answers.play = [500, {}];
    await t.press(OK, 100);
    const play = t.toast();
    t.answers['app/title/movie-9'] = [500, {}];
    t.win.TV.screen.push('title', { ref: 'movie-9' });
    await t.step(500);
    return { play, read: t.screen().querySelector('.tvt-fail p').textContent, errors: t.errors };
  },
  // An evicted film comes back by Re-download.
  async back() {
    const f = fixture('ttl_evicted');
    const t = await titled(f);
    t.answers['app/redownload'] = { ok: true };
    const out = { button: t.button().textContent };
    await t.press(OK, 400);
    out.dialog = t.dialog();
    out.sent = { again: t.sentTo('app/redownload'), request: t.sentTo('app/request').length };
    out.errors = t.errors;
    return out;
  },
  // A film whose disk is away, got again at the TV.
  async awayFilm() {
    const f = fixture('ttl_here');
    const url = '/api/watch/title/tmdb-movie-501/again';
    f.now.plex = { note: 'Or you can get it again.', badge: 'Can’t be played right now', request: { url, body: {} } };
    const t = await titled(f);
    t.answers['app/title/tmdb-movie-501/again'] = () => {
      f.now = fixture('ttl_coming').now;
      return [200, { ok: true, message: 'Asked for it again' }];
    };
    const out = { before: t.look(), at: t.at() };
    await t.press(OK, 1000);
    out.after = t.look();
    out.sent = t.sentTo('app/title/tmdb-movie-501/again');
    out.other = t.sentTo('app/request').length + t.sentTo('play').length;
    out.errors = t.errors;
    return out;
  },
  // A show whose next episode is on a disk that is away, with one other season to ask for.
  async awayShow(what) {
    const f = fixture('ttl_here_show');
    f.d.play.href = '/watch/play/e2';
    const again = { url: '/api/watch/title/tmdb-tv-601/again', body: { season: 1, episodes: [2, 3] } };
    Object.assign(f.now.seasons[0], { away: [2, 3], again });
    f.now.seasons.push({ ...copy(FIXTURES.titles.ttl_none_show.now.seasons[0]), number: 3 });
    const t = await titled(f);
    t.answers['app/title/tmdb-tv-601/again'] = [200, { ok: true }];
    const out = { button: t.look().button, tiles: t.tiles() };
    if (what === 'button') {
      await t.press(OK, 1000);
      out.sent = t.sentTo('app/title/tmdb-tv-601/again');
    } else {
      await t.press(DOWN, 500);
      await t.press(DOWN, 500);
      const cards = t.all('.is-eps .tvt-card');
      out.away = cards.map((c) => c.classList.contains('is-away'));
      out.next = t.all('.tvt-next').length;
      for (let i = 0; i < 4 && t.at()[1] !== 'Episode name 2'; i++) await t.press(t.at()[1] === 'Episode name 1' ? RIGHT : LEFT, 300);
      await t.press(OK, 100);
      out.toast = t.toast();
    }
    out.asked = t.sentTo('app/request').length;
    out.played = t.sentTo('play').length;
    out.errors = t.errors;
    return out;
  },
  // A season being looked for, said under its tile.
  async finding() {
    const f = fixture('ttl_coming_show');
    f.now.item = null;
    const season = f.now.seasons.find((n) => n.number === 1);
    Object.assign(season, { status: 'asked', have: 0, part: { state: 'searching', looking: true, wait: 'finding', title: 'X' } });
    const t = await titled(f);
    await t.press(DOWN, 400);
    for (let i = 0; i < 4; i += 1) await t.press(LEFT, 500);
    return { said: t.all('.tvt-none').map((n) => n.textContent)[0], errors: t.errors };
  },
  // A film's place, kept from before it was evicted: `how` 'arrived' is one seen to come back, the
  // library's answer without the place; 'opened' one opened once back, the server saying it;
  // 'finished' one whose place is gone by the answer read after another film ends.
  async kept(how) {
    const gone = fixture('ttl_evicted');
    gone.now.evicted.kept_place = 2460;
    const d = { ...fixture('ttl_here').d, ref: 'movie-4321', library_ref: 'movie-4321', runtime_min: 104, play: { label: 'Play', href: '/watch/play/4321' } };
    const here = { d: how === 'arrived' ? d : { ...d, kept_place: 2460 }, now: fixture('ttl_here').now };
    const t = await titled(how === 'arrived' ? gone : here);
    if (how === 'arrived') {
      t.answers['app/redownload'] = () => {
        gone.now = { ...gone.now, evicted: { ...gone.now.evicted }, item: fixture('ttl_coming').now.item };
        return [200, { ok: true }];
      };
      await t.press(OK, 500);
      t.answers['app/title/movie-4321'] = answerOf(here);
      gone.now = { ...gone.now, library_ref: 'movie-4321', evicted: null, item: null };
      await t.step(11000);
    }
    if (how === 'finished') {
      t.answers[t.path] = answerOf({ d, now: here.now });
      t.playing = film();
      await t.step(3000);
      t.playing = null;
      await t.step(3000);
    }
    const out = t.look();
    t.answers.play = { ok: true, id: 1 };
    await t.press(OK);
    await t.step(9000);
    const over = t.all('.tvt-btns .tvt-btn').filter((b) => b.textContent === 'Start over')[0];
    if (over) over.click();
    await t.step(20);
    out.plays = t.sentTo('play').map((p) => p.position_s);
    out.errors = t.errors;
    return out;
  },
  // OK on Play, the film comes and is backed out of after `ms`, and OK again. `early` is one whose
  // film comes before mediaman has answered.
  async playAgain(ms, early) {
    const t = await titled(fixture('ttl_here'));
    t.answers.play = [200, { ok: true, id: 1 }, null, early ? 30000 : 0];
    await t.press(OK);
    t.playing = film();
    await t.step(1500);
    const mode = t.win.MMTV.mode();
    await t.step(Number(ms));
    t.playing = null;
    await t.press(BACK, 1500);
    const left = t.win.MMTV.mode();
    await t.press(OK);
    return { mode, left, plays: t.sentTo('play').length, errors: t.errors };
  },
  // Two presses while no film has come, and what is said when none does.
  async playNever() {
    const t = await titled(fixture('ttl_here'));
    t.answers.play = { ok: true, id: 1 };
    await t.press(OK, 1000);
    await t.press(OK, 1000);
    const plays = t.sentTo('play').length;
    await t.step(7000);
    const said = t.toast();
    await t.press(OK);
    return { plays, said, after: t.sentTo('play').length, errors: t.errors };
  },
  // A second press after a film that came and went, itself never answered by a film: at the first
  // press's 8 s nothing is said and the second still holds; at its own, the toast.
  async playLater(first) {
    const t = await titled(fixture('ttl_here'));
    let calls = 0;
    // `failing` is a first press whose refusal lands only after the second was pressed.
    t.answers.play = () => (first === 'failing' && !calls++ ? [500, { ok: false }, null, 5000] : [200, { ok: true, id: 1 }]);
    await t.press(OK);
    t.playing = film();
    await t.step(1500);
    t.playing = null;
    await t.press(BACK, 1500);
    await t.press(OK, 5500);
    const early = t.toast();
    await t.press(OK);
    const plays = t.sentTo('play').length;
    await t.step(3000);
    return { early, plays, said: t.toast(), errors: t.errors };
  },
  // A show's episode begun before it was evicted: the server says where each was left.
  async keptEpisode() {
    const f = fixture('ttl_here_show');
    f.d.play = { label: 'Resume S1 · E1', href: '/watch/play/e1?resume=1', kept_place: 900 };
    f.d.seasons[0].selected = true;
    f.d.episodes = [{ ...EPISODE(1), state: 'in_progress', minutes_left: 30, kept_place: 900 }];
    const t = await titled(f);
    t.answers.play = { ok: true, id: 1 };
    await t.press(OK);
    await t.step(9000);
    t.all('.is-eps .tvt-card')[0].click();
    await t.step(20);
    return { plays: t.sentTo('play').map((p) => p.position_s), errors: t.errors };
  },
  // Episodes that are held and do not play: what each card says, and what OK on it says.
  async unplayed() {
    const f = fixture('ttl_here_show');
    // As the server sends them: with why, of one that is held and does not play.
    const why = { unlisted: 'Not listed yet', unset: 'Plex isn’t set up', away: 'Disk isn’t connected', lost: 'File can’t be found', misfiled: 'Filed as another show' };
    f.missing = ['unlisted', 'unset', 'away', 'lost', 'misfiled', 'looking'].map((state, i) => ({ number: 4 + i, title: '', day: null, state, why: why[state] }));
    const t = await titled(f);
    await t.press(DOWN, 1000);
    const cards = t.all('.is-eps .tvt-card').filter((c) => c.classList.contains('is-miss'));
    const out = [];
    for (const card of cards) {
      card.click();
      await t.step(20);
      out.push([card.querySelector('.tvt-miss').textContent, t.toast()]);
    }
    return { out, buttons: cards.flatMap((c) => c.querySelectorAll('button').map((b) => b.textContent)), errors: t.errors };
  },
  // Down from a film's one button, a wide one, to its cast.
  async lone() {
    const f = fixture('ttl_none');
    f.d.cast = FACES;
    const t = await titled(f);
    t.button().box = { left: 96, top: 858, width: 392, height: 76 };
    t.all('.is-cast [data-f]').forEach((n, i) => { n.box = { left: 100 + i * 206, top: 1000, width: 140, height: 200 }; });
    await t.press(DOWN);
    return { at: t.at(), errors: t.errors };
  },
  // A Re-download turned down (`how` 'refused') or never answered ('offline').
  async againRefused(how) {
    const t = await titled(fixture('ttl_evicted'));
    t.answers['app/redownload'] = how === 'offline' ? [502, null] : [403, { ok: false, error: 'admins_only', message: 'Only an admin can bring this back.' }];
    await t.press(OK, 500);
    const out = { ...t.look(), at: t.at() };
    await t.step(61000);
    out.reads = t.reads();
    out.errors = t.errors;
    return out;
  },
  // A season evicted while its episodes are still on their way here.
  async goneWhileAsked() {
    const f = fixture('ttl_mixed');
    const t = await titled(f);
    t.answers[t.path + '/season/3'] = [200, { ok: true, episodes: [1, 2].map(EPISODE) }, null, 8000];
    await t.press(DOWN, 40);
    await t.press(RIGHT, 400);
    const gone = copy(f.now);
    Object.assign(gone.seasons.filter((s) => s.number === 3)[0], { status: 'not_asked', askable: true, asked: false, have: 0, part: null, coming: [] });
    f.now = gone;
    await t.step(9000);
    return { asked: t.paths(t.path + '/season/3').length, cards: t.all('.is-eps .tvt-card').length, at: t.at(), errors: t.errors };
  },
  // A film and a show on a TV without what came after 2016.
  async old() {
    const out = {};
    for (const name of ['ttl_coming', 'ttl_mixed']) {
      const t = await titled(fixture(name), { old: true });
      await t.press(OK, 400);
      await t.step(11000);
      out[name] = { ...t.look(), tiles: t.all('.tvt-tile').length, reads: t.reads(), errors: t.errors };
    }
    return out;
  },
};

SCENARIOS[process.argv[2]](...process.argv.slice(3)).then((out) => process.stdout.write(JSON.stringify(out)),
  (e) => { console.error(e); process.exit(1); });
