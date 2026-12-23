// Home's pictures and its rows read again, in tv_harness.js's fake TV: the order its first pictures
// are asked for, the hero's picture decoded before it shows, its neighbours' fetched ahead, and
// Home read again while it is open. Usage: node --expose-internals tv_home_fresh_harness.js <scenario>
'use strict';
const { tv, ready, film } = require('./tv_harness');

const RIGHT = 39, LEFT = 37, UP = 38, DOWN = 40;
// Each move of a track, with the transition it had as it moved.
const spyMoves = (track, moves) => {
  let now = track.style.transform;
  Object.defineProperty(track.style, 'transform', { get: () => now, set(v) { now = v; moves.push([v, track.style.transition || '']); } });
};
const card = (ref, more) => ({ ref, rating_key: ref.replace(/\D/g, ''), title: 'Title ' + ref, year: 2024, kind: 'movie', poster: '/img/' + ref, backdrop: '/art/' + ref, progress: null, state: null, ...more,
  ...(more && more.state && { download: { group: 'way', kind: 'film', state: more.state === 'importing' ? 'almost_ready' : more.state } }) });
const cards = (prefix, n) => Array.from({ length: n }, (_, i) => card(prefix + (i + 1)));
const HOME = () => ({
  hero: card('c1'),
  rows: [
    { id: 'continue', title: 'Continue watching', items: cards('c', 3), after: null },
    { id: 'downloads', title: 'Downloads', items: [card('d1', { state: 'downloading' }), card('d2', { state: 'queued' })], after: null },
    { id: 'films', title: 'Films', items: cards('f', 12), after: null },
  ],
});

/* Home opened on a fake TV, each picture asked for logged in turn; `decodes`: its pictures have
   decode(), each answered by the test through t.decoded(). */
async function opened({ answer = HOME(), decodes = false, more = {} } = {}) {
  const t = tv({ kept: 'tok', app: { script: "TV.screen.add('title', { draw: function (el, args) { window.titleArgs = args; } });" } });
  const make = t.appDoc.createElement;
  t.asked = [];
  t.waits = [];
  t.appDoc.createElement = (tag) => {
    const node = make(tag);
    if (tag !== 'img') return node;
    let src = '';
    Object.defineProperty(node, 'src', { get: () => src, set(v) { src = v; t.asked.push(v); } });
    if (decodes) node.decode = () => ({ then(ok) { t.waits.push(ok); } });
    return node;
  };
  t.decoded = () => { const waits = t.waits; t.waits = []; waits.forEach((ok) => ok()); };
  t.answers.poll = () => ready({ play: t.now || null });
  t.answers['app/home'] = answer;
  Object.assign(t.answers, more);
  t.run();
  await t.step(50);
  t.find = (sel) => t.appDoc.querySelectorAll(sel);
  t.focused = () => { const f = t.win.TV.focus.current(); return f ? (f.mmCard ? f.mmCard.ref : f.textContent) : null; };
  t.heroTitle = () => t.find('.tvh-title').map((n) => n.textContent).pop();
  t.heads = () => t.find('.tvr-h').map((n) => n.textContent);
  t.homes = () => t.paths('app/home').length;
  t.go = async (...keys) => { for (const k of keys) { t.key(k); await t.step(40); } };
  // What Home says in place of its rows: the heading of its message, while one shows.
  t.said = () => t.find('.tvh-msg').filter((n) => !/is-off/.test(n.className)).map((n) => n.children[0].textContent);
  // The hero's picture comes, as a browser tells of it.
  t.heroCame = () => { const img = t.find('.tvh-back').pop(); img.onload(); };
  return t;
}

const SCENARIOS = {
  // The first Home asks for the hero's picture before any card's poster.
  async first() {
    const t = await opened();
    return { asked: t.asked.slice(0, 2) };
  },
  // The hero cross-fades only once its picture is decoded; a browser with no decode() as it loads.
  async decode() {
    const t = await opened({ decodes: true });
    const layers = () => t.find('.tvh-art').map((n) => n.className);
    t.heroCame();
    await t.step(100);
    const loaded = layers();
    t.decoded();
    await t.step(100);
    const old = await opened();
    old.heroCame();
    await old.step(100);
    return { loaded, decoded: layers(), old: old.find('.tvh-art').map((n) => n.className), errors: t.errors.concat(old.errors) };
  },
  // Once the hero's picture is in, the backdrop of the next card the focus is going to is fetched
  // ahead: to the right at first, to the left once it goes left.
  async ahead() {
    const t = await opened({ answer: { hero: null, rows: [{ id: 'films', title: 'Films', items: cards('f', 12), after: null }] } });
    const art = () => t.asked.filter((s) => /^\/art\//.test(s));
    const before = art();
    t.heroCame();
    await t.step(20);
    const rested = async (code, n) => {
      for (let i = 0; i < n; i += 1) { t.key(code); await t.step(40); }
      await t.step(400);
      t.heroCame();
      await t.step(400);
    };
    await rested(RIGHT, 5);
    await rested(LEFT, 2);
    return { before, after: art(), shown: t.find('.tvh-back').map((n) => n.src), errors: t.errors };
  },
  // A film ends and Home, read again, has nothing in it: the rows go and it says it is empty.
  async emptied() {
    const t = await opened();
    t.key(RIGHT);
    await t.step(50);
    t.now = film();
    await t.step(3000);
    t.answers['app/home'] = { hero: null, rows: [{ id: 'continue', title: 'Continue watching', items: [], after: null }] };
    t.now = null;
    await t.step(8000);
    const card = t.win.TV.focus.current();
    return {
      heads: t.heads(), said: t.said(), hero: t.heroTitle() || null,
      focusOnCard: Boolean(card && card.mmCard), focused: t.focused(), errors: t.errors,
    };
  },
  // Home open and left alone is read again every few minutes, its focus and unchanged cards kept;
  // never while someone is pressing keys, and at once as the TV comes back from standby.
  async idle() {
    const t = await opened();
    t.key(RIGHT);
    await t.step(50);
    const pictureOf = (ref) => t.find('.tvc').filter((c) => c.mmCard.ref === ref)[0].querySelector('img');
    const kept = pictureOf('c2');
    const first = t.homes();
    const next = HOME();
    next.rows[1].items[0] = card('d1', { state: 'importing' });
    next.rows[2].items.push(card('f13'));
    t.answers['app/home'] = next;
    await t.step(170 * 1000);
    const early = t.homes();
    await t.step(20 * 1000);
    const read = t.homes();
    // Keys pressed every 10 s hold the next read off past its time.
    for (let i = 0; i < 24; i += 1) { t.key(i % 2 ? RIGHT : LEFT); await t.step(10 * 1000); }
    const busy = t.homes();
    await t.step(40 * 1000);
    const still = t.homes();
    t.hide(true);
    await t.step(60 * 1000);
    t.hide(false);
    await t.step(50);
    const back = t.homes();
    return {
      first, early, read, busy, still, back, focused: t.focused(), same: pictureOf('c2') === kept,
      downloads: t.find('.tvr-trk')[1].children.map((c) => (c.querySelector('.tvc-st') || {}).textContent),
      films: t.find('.tvr-trk')[2].children.length, errors: t.errors,
    };
  },
  // Back on Home after a Get (`how`: 'listed' at once, 'late' only a moment later, 'never', 'first'
  // for the first download there is, 'busy' where the server cannot make the row) or with nothing
  // asked ('none'): the Downloads row's reads.
  async due(how) {
    const home = HOME();
    if (how === 'first') home.rows.splice(1, 1);
    const t = await opened({ answer: home });
    const row = 'app/row/downloads';
    const downloads = (got) => ({ items: (how === 'first' ? [] : HOME().rows[1].items).concat(got ? [card('tmdb-movie-9', { state: 'queued' })] : []), after: null });
    await t.go(...(how === 'first' ? [DOWN, RIGHT] : [RIGHT]));
    t.answers[row] = how === 'busy' ? { items: [], after: null, pending: true } : downloads(how === 'listed' || how === 'first');
    t.win.TV.screen.push('title', { ref: 'c2' });
    await t.step(100);
    if (how !== 'none') t.win.TV.homeDue(['tmdb-movie-9'], true);
    const under = t.paths(row).length;
    t.win.TV.screen.pop();
    await t.step(100);
    const atOnce = t.paths(row).length;
    if (how === 'late') t.answers[row] = downloads(true);
    await t.step(60 * 1000);
    return {
      under, atOnce, later: t.paths(row).length, homes: t.homes(), heads: t.heads(), focused: t.focused(),
      downloads: t.find('.tvr-trk')[1].children.map((c) => c.mmCard.ref), errors: t.errors,
    };
  },
  // An answer asked for before the newest one taken comes after it: `how` 'home' is app/home read
  // again, 'gone' one from when there was no Downloads row, 'row' the first read of that row, and
  // 'late' the row Home was sent pending, older than a Home that has none.
  async older(how) {
    const row = 'app/row/downloads';
    const got = card('tmdb-movie-9', { state: 'queued' });
    const items = (more) => HOME().rows[1].items.concat(more);
    const without = () => { const home = HOME(); home.rows.splice(1, 1); return home; };
    const withCard = () => { const home = HOME(); home.rows[1].items = items([got]); return home; };
    const reread = async () => { t.hide(true); await t.step(10); t.hide(false); await t.step(50); };
    let start = how === 'gone' ? without() : HOME();
    if (how === 'late') start.rows[1] = { id: 'downloads', title: 'Downloads', items: [], after: null, pending: true };
    const t = await opened({ answer: start, more: how === 'late' ? { [row]: [200, { items: items([]), after: null }, null, 8000] } : {} });
    if (how === 'home' || how === 'gone') {
      const old = how === 'gone' ? without() : HOME();
      old.rows[old.rows.length - 1].items = cards('f', 13);
      t.answers['app/home'] = [200, old, null, 8000];
      await reread();
      t.answers[row] = { items: items([got]), after: null };
      t.win.TV.homeDue([got.ref], true);
    } else if (how === 'row') {
      t.answers[row] = [200, { items: items([]), after: null }, null, 8000];
      t.win.TV.homeDue([got.ref], true);
      t.answers['app/home'] = withCard();
      await reread();
    } else {
      t.answers['app/home'] = without();
      await reread();
    }
    await t.step(100);
    const newer = t.heads();
    await t.step(10 * 1000);
    const at = t.heads().indexOf('Downloads');
    return {
      newer, heads: t.heads(), downloads: at < 0 ? [] : t.find('.tvr-trk')[at].children.map((c) => c.mmCard.ref),
      films: t.find('.tvr-trk')[t.heads().indexOf('Films')].children.length, errors: t.errors,
    };
  },
  // Home read again while mediaman cannot say all that is ready: the tab keeps its count.
  async countKept() {
    const t = await opened({ answer: { ...HOME(), ready: 2, ready_complete: true } });
    const count = () => t.find('.tva-n').map((n) => n.textContent).join();
    const out = { first: count() };
    const again = async (more) => {
      t.answers['app/home'] = { ...HOME(), ...more };
      t.now = film();
      await t.step(3000);
      t.now = null;
      await t.step(8000);
      return count();
    };
    out.unwhole = await again({ ready: 1, ready_complete: false });
    out.whole = await again({ ready: 1, ready_complete: true });
    return { ...out, homes: t.homes(), errors: t.errors };
  },
  // A row a pointer paged along stays where it was paged to as Home is read again.
  async paged() {
    const t = await opened();
    const films = () => t.find('.tvr-trk')[2];
    t.find('.tvr-pg-r')[2].click();
    await t.step(50);
    const was = films().style.transform;
    await t.step(200 * 1000);
    return { was, now: films().style.transform, homes: t.homes(), errors: t.errors };
  },
  // A card a pointer lies on, in a row it did not page, stays under it as Home is read again.
  async hovered() {
    const t = await opened();
    await t.go(DOWN, DOWN);
    const films = () => t.find('.tvr-trk')[2];
    const target = films().children[3];
    t.hover(t.appDoc.body, 900, 300);
    t.hover(target, 600, 400);
    await t.step(50);
    const was = films().style.transform;
    const focus = t.focused();
    const next = HOME();
    next.rows[2].items.push(card('f13'));
    t.answers['app/home'] = next;
    await t.step(200 * 1000);
    return { was, now: films().style.transform, focus, focused: t.focused(), homes: t.homes(), errors: t.errors };
  },
  // As hovered, with a new card at the row's front: the card under the pointer moves a place along.
  async hoveredFront() {
    const t = await opened();
    await t.go(DOWN, DOWN);
    const films = () => t.find('.tvr-trk')[2];
    t.hover(t.appDoc.body, 900, 300);
    t.hover(films().children[3], 600, 400);
    await t.step(50);
    const was = films().style.transform;
    const focus = t.focused();
    const next = HOME();
    next.rows[2].items = cards('n', 1).concat(next.rows[2].items);
    t.answers['app/home'] = next;
    await t.step(200 * 1000);
    const at = films().children.map((c) => c.mmCard.ref).indexOf(focus);
    return { was, now: films().style.transform, focus, focused: t.focused(), at, homes: t.homes(), errors: t.errors };
  },
  // A Home that came up empty is read again too, and shows the rows that have come since.
  async fromEmpty() {
    const t = await opened({ answer: { hero: null, rows: [] } });
    const said = t.said();
    t.answers['app/home'] = HOME();
    t.key(UP);
    await t.step(200 * 1000);
    return { said, heads: t.heads(), msg: t.find('.tvh-msg')[0].className, focused: t.focused(), errors: t.errors };
  },
  // A long row the focus went far along, read again: the cards fetched past its first page stay,
  // and the focus with them. `front`: three new cards came at the row's start.
  async deep(front) {
    const home = (first) => ({ hero: null, rows: [
      { id: 'continue', title: 'Continue watching', items: cards('c', 3), after: null },
      { id: 'films', title: 'Films', items: first, after: 'p2' },
    ] });
    const t = await opened({ answer: home(cards('f', 30)) });
    t.answers['app/row/films?after=p2'] = { items: cards('f', 60).slice(30), after: 'p3' };
    const films = () => t.find('.tvr-trk')[1];
    t.key(DOWN);
    await t.step(50);
    for (let i = 0; i < 32; i += 1) { t.key(RIGHT); await t.step(40); }
    const was = films().style.transform;
    const moves = [];
    spyMoves(films(), moves);
    const first = front ? cards('n', 3).concat(cards('f', 27)) : cards('f', 30);
    t.answers['app/home'] = home(first);
    await t.step(200 * 1000);
    const refs = films().children.map((c) => c.mmCard.ref);
    const out = { homes: t.homes(), focused: t.focused(), was, moves: moves.slice(), count: refs.length, unique: new Set(refs).size === refs.length };
    t.answers['app/row/films?after=p3'] = { items: [card('f61')], after: null };
    for (let i = 0; i < 30; i += 1) { t.key(RIGHT); await t.step(40); }
    // The next page is asked for from where the row had got to, and a key slides the row again.
    return { ...out, next: t.paths('app/row/films?after=p3').length, keyMove: moves[moves.length - 1], errors: t.errors };
  },
  // A row's next page still on its way as Home is read again, with a title of that page come to the
  // row's front: the late page is not added, and the row pages on from where Home now has it.
  async lateRowPage() {
    const home = (first, after) => ({ hero: null, rows: [
      { id: 'continue', title: 'Continue watching', items: cards('c', 3), after: null },
      { id: 'films', title: 'Films', items: first, after },
    ] });
    const t = await opened({ answer: home(cards('f', 12), 'p2') });
    // Answered after Home is read again, though well within the wait for an answer.
    t.answers['app/row/films?after=p2'] = [200, { items: cards('f', 24).slice(12), after: 'p3' }, null, 5000];
    const films = () => t.find('.tvr-trk')[1];
    await t.go(DOWN, ...Array(7).fill(RIGHT));
    const asked = t.paths('app/row/films?after=p2').length;
    t.answers['app/home'] = home([card('f13')].concat(cards('f', 11)), 'q2');
    t.answers['app/row/films?after=q2'] = { items: [card('f12')].concat(cards('f', 24).slice(13)), after: null };
    // Back from standby, Home is read at once.
    t.hide(true);
    t.hide(false);
    await t.step(6000);
    const refs = films().children.map((c) => c.mmCard.ref);
    await t.go(RIGHT);
    return {
      homes: t.homes(), asked, count: refs.length, unique: new Set(refs).size === refs.length,
      next: t.paths('app/row/films?after=q2').length, now: films().children.length, errors: t.errors,
    };
  },
  // A row's next page still on its way as Home is read again, with the focus on the row's last card:
  // the row asks again at once, from where Home now has it, with no key pressed.
  async lateAtEnd() {
    const home = (after) => ({ hero: null, rows: [
      { id: 'continue', title: 'Continue watching', items: cards('c', 3), after: null },
      { id: 'films', title: 'Films', items: cards('f', 12), after },
    ] });
    const t = await opened({ answer: home('p2') });
    t.answers['app/row/films?after=p2'] = [200, { items: cards('f', 24).slice(12), after: 'p3' }, null, 5000];
    const films = () => t.find('.tvr-trk')[1];
    await t.go(DOWN, ...Array(11).fill(RIGHT));
    t.answers['app/home'] = home('q2');
    t.answers['app/row/films?after=q2'] = { items: cards('f', 24).slice(12), after: null };
    t.hide(true);
    t.hide(false);
    await t.step(6000);
    return { homes: t.homes(), next: t.paths('app/row/films?after=q2').length, now: films().children.length, errors: t.errors };
  },
  // A row a pointer paged, with three new cards come at its start as Home is read again: the cards
  // that showed still show, and the focus with them.
  async pagedFront() {
    const answer = HOME();
    answer.rows[2].items = cards('f', 30);
    const t = await opened({ answer });
    const films = () => t.find('.tvr-trk')[2];
    t.find('.tvr-pg-r')[2].click();
    await t.step(50);
    const was = films().style.transform;
    const focused = t.focused();
    const moves = [];
    spyMoves(films(), moves);
    const next = HOME();
    next.rows[2].items = cards('n', 3).concat(cards('f', 30));
    t.answers['app/home'] = next;
    await t.step(200 * 1000);
    return { was, now: films().style.transform, moves, focusedBefore: focused, focused: t.focused(), homes: t.homes(), errors: t.errors };
  },
  // The focus on the films row as Home, read again, has rows above it come or go (`net`: one new
  // at the top, or the two above it gone): each move of the rows, with the transitions the rows
  // and every row had as it went.
  async rowsAbove(net) {
    const t = await opened();
    await t.go(DOWN, DOWN, RIGHT, RIGHT);
    const rows = t.find('.tvh-rows')[0];
    const moves = [];
    let now = rows.style.transform;
    Object.defineProperty(rows.style, 'transform', { get: () => now, set(v) {
      now = v;
      moves.push([v, rows.style.transition || '', t.find('.tvr').map((s) => s.style.transition || '')]);
    } });
    const next = HOME();
    if (net === 'added') next.rows.unshift({ id: 'fresh', title: 'Fresh', items: cards('n', 4), after: null });
    else next.rows.splice(0, 2);
    t.answers['app/home'] = next;
    await t.step(200 * 1000);
    return { homes: t.homes(), focused: t.focused(), heads: t.heads(), moves, after: [rows.style.transition || ''].concat(t.find('.tvr').map((s) => s.style.transition || '')), errors: t.errors };
  },
  // The focus on the downloads row as Home, read again, no longer has it: where it lands in the
  // films row under it, and each move of that row's track. `films`: the films row was left on
  // its sixth card, never visited, paged along by a pointer, or left and then paged.
  async rowGone(films) {
    const t = await opened();
    const track = () => t.find('.tvr-trk')[2];
    if (films === 'left' || films === 'leftPaged') await t.go(DOWN, DOWN, RIGHT, RIGHT, RIGHT, RIGHT, RIGHT, UP);
    else await t.go(DOWN);
    await t.go(RIGHT);
    if (films === 'paged' || films === 'leftPaged') { t.find('.tvr-pg-r')[2].click(); await t.step(50); }
    const was = t.focused();
    const row = track(), paged = row.style.transform;
    const moves = [];
    spyMoves(track(), moves);
    const next = HOME();
    next.rows.splice(1, 1);
    t.answers['app/home'] = next;
    await t.step(200 * 1000);
    return { homes: t.homes(), was, focused: t.focused(), moves, paged, now: row.style.transform, errors: t.errors };
  },
  // A card opened by OK: what its title page is given to show while it is asked for.
  async open() {
    const t = await opened();
    await t.go(DOWN, 13);
    await t.step(300);
    return { args: t.win.titleArgs || null, errors: t.errors };
  },
  // Home under another screen for long, then back on it with keys being pressed: not read again
  // until they stop for a while.
  async under() {
    const t = await opened();
    const first = t.homes();
    t.win.TV.screen.push('title', { ref: 'c1' });
    await t.step(7 * 60 * 1000);
    t.win.TV.screen.pop();
    await t.step(100);
    for (let i = 0; i < 8; i += 1) { t.key(i % 2 ? RIGHT : LEFT); await t.step(5000); }
    const busy = t.homes();
    await t.step(40 * 1000);
    return { first, busy, still: t.homes(), top: t.win.TV.screen.top(), errors: t.errors };
  },
  // The backdrops fetched ahead are fetched ahead again once Home is read again.
  async aheadAgain() {
    const t = await opened({ answer: { hero: null, rows: [{ id: 'films', title: 'Films', items: cards('f', 12), after: null }] } });
    const asked = (src) => t.asked.filter((s) => s === src).length;
    t.heroCame();
    const rested = async (code) => {
      t.key(code);
      await t.step(400);
      t.heroCame();
      await t.step(400);
    };
    await rested(RIGHT);
    await rested(LEFT);
    await rested(RIGHT);
    const before = asked('/art/f3');
    await t.step(200 * 1000);
    await rested(LEFT);
    await rested(RIGHT);
    return { before, after: asked('/art/f3'), homes: t.homes(), errors: t.errors };
  },
  // Home whose every row came late, and each late row then failed (or `empty`: came with no cards):
  // what it says, and what Try again asks.
  async lateFailed(how) {
    const row = how === 'empty' ? { items: [], after: null } : [502, { ok: false, error: 'unreachable' }];
    const t = await opened({ answer: { hero: null, rows: [
      { id: 'continue', title: 'Continue watching', items: [], after: null, pending: true },
      { id: 'films', title: 'Films', items: [], after: null, pending: true },
    ] }, more: { 'app/row/continue': row, 'app/row/films': row } });
    await t.step(50);
    const said = t.said();
    const focused = t.focused();
    const before = t.homes();
    t.answers['app/home'] = HOME();
    if (focused === 'Try again') { t.key(13); await t.step(100); }
    return { said, focused, again: t.homes() - before, heads: t.heads(), errors: t.errors };
  },
  // The focus rests on one card, then on another while the first card's picture is still on its way;
  // `order`: which picture comes first. The hero's text and the picture it shows, all along.
  async heroRace(order) {
    const t = await opened({ answer: { hero: null, rows: [{ id: 'films', title: 'Films', items: cards('f', 4), after: null }] } });
    t.heroCame();
    await t.step(400);
    const backs = () => t.find('.tvh-back');
    const of = (src) => backs().filter((n) => n.src === src)[0];
    const shown = () => t.find('.tvh-art').filter((n) => n.className === 'tvh-art').map((n) => (n.querySelector('.tvh-back') || { src: '' }).src);
    const looks = [];
    const look = () => looks.push(t.heroTitle() + ' ' + shown().join(','));
    t.key(RIGHT);
    await t.step(400);
    look();
    t.key(RIGHT);
    await t.step(400);
    look();
    const first = order === 'old' ? '/art/f2' : '/art/f3';
    of(first).onload();
    await t.step(50);
    look();
    of(first === '/art/f2' ? '/art/f3' : '/art/f2').onload();
    await t.step(1000);
    look();
    return { looks, layers: t.find('.tvh-art').length, errors: t.errors };
  },
};

SCENARIOS[process.argv[2]](process.argv[3]).then((out) => process.stdout.write(JSON.stringify(out)),
  (e) => { console.error(e); process.exit(1); });
