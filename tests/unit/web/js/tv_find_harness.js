// The TV app's Find (static/js/tv/search.js, keyboard.js) in tv_harness.js's fake TV: the list of
// what was asked for, what words find, ideas, a phone's words, and the news of what has come.
// Usage: node --expose-internals tv_find_harness.js <scenario> [argument]
'use strict';
const { tv, ready, film, SCREENS, OK, RIGHT, BACK } = require('./tv_harness');
const LEFT = 37, UP = 38, DOWN = 40;

const aCard = (title, more) => ({ ref: 'tmdb-movie-' + title, rating_key: null, title, year: 2024, kind: 'movie', poster: '/img/' + title, progress: null, state: null, download: null, ...more });
const held = (title, more) => aCard(title, { ref: 'movie-' + title, rating_key: title, ...more });
const NONE = { library: [], elsewhere: [] };
const LONE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?:^|[^\uD800-\uDBFF])[\uDC00-\uDFFF]/;

/* One of app/asked's cards, its download standing as `d` says; one of its ready ones. */
const asked = (title, d, more) => aCard(title, { key: 'movie-' + title, asked_state: 'downloading', release_date: null, ready_note: '',
  download: d && { key: 'movie-' + title, group: 'way', kind: 'film', title, percent: null, minutes: null, season: null, episode: null, ready: 0, of: 0, mine: true, play: null, ...d }, ...more });
const come = (title, more) => {
  const card = held(title, { key: 'movie-' + title, asked_state: 'ready', release_date: null, ready_note: '', arrival: title + ' 1', new_season: null, ...more });
  // The names it is said once each by, with the season to say it of.
  card.arrivals = card.arrivals || { [card.arrival]: card.new_season };
  return card;
};
const list = (more) => ({ ready: [], way: [], later: [], gone: [], outage: null, stops: [], setup: '', complete: true, ...more });
const HALF = { state: 'downloading', percent: 34, minutes: 12 };

/* The app on Home. `s` is the server's: s.asked is what app/asked and app/arrived tell. */
async function onHome(answers = {}, more = {}) {
  const t = tv({ kept: 'tok', app: { script: SCREENS + "TV.screen.add('title', { draw: function (el, args) { log.push('title ' + args.ref); rowOf(el, ['get']); } });" } });
  t.s = { asked: list(), play: null, search: false, text: null, viewer: { id: 1, name: 'maren' } };
  Object.assign(t.store, more.store);
  const { ai, ...rest } = answers;
  t.answers.poll = () => ready({ viewer: t.s.viewer, play: t.s.play, search_asked: t.s.search, search_text: t.s.search ? t.s.text || '' : null });
  t.answers['app/home'] = { rows: [] };
  t.answers.me = { ok: true, capabilities: { ai: Boolean(ai) } };
  t.answers['app/asked'] = () => t.s.asked;
  t.answers['app/arrived'] = () => ({ ready: t.s.asked.ready || [] });
  Object.assign(t.answers, rest);
  t.run();
  // The browser's focus is the app's document's, as in a page.
  Object.defineProperty(t.win.document, 'activeElement', { get: () => t.appDoc.activeElement, set(v) { t.appDoc.activeElement = v; }, configurable: true });
  await t.step(50);
  const $ = (sel) => t.appDoc.querySelector(sel), all = (sel) => [...t.appDoc.querySelectorAll(sel)];
  t.top = () => t.win.TV.screen.top();
  t.open = async () => { $('#tva-search').click(); await t.step(400); };
  t.go = async (...keys) => { for (const k of keys) { t.key(k); await t.step(20); } };
  t.field = () => $('.tv-search input');
  t.input = async (value) => { t.field().value = value; t.field().listeners.input.forEach((fn) => fn({})); await t.step(5); };
  t.searches = () => t.sent.filter((c) => c.path.indexOf('app/search') === 0).map((c) => c.path);
  t.rows = () => all('.tv-f-row');
  // Every line of the list as a person reads it, top to bottom.
  t.seen = () => $('.tv-f-list').children.map((n) => (n.classList.contains('tv-f-bone') ? '…' : n.classList.contains('tv-f-row')
    ? n.querySelector('b').textContent + (n.querySelector('.tv-f-end, .tv-f-play') ? ' [' + n.querySelector('.tv-f-end, .tv-f-play').textContent + ']' : '')
    : n.classList.contains('tv-f-empty') ? n.children[0].textContent : n.tagName === 'H2' ? '# ' + n.textContent : n.textContent));
  t.focused = () => { const f = t.win.TV.focus.current(); return !f ? null : f.tagName === 'INPUT' ? 'field' : f.id || (f.querySelector('b') || f).textContent; };
  t.up = () => -Number(($('.tv-f-list').style.transform.match(/-?[\d.]+/) || [0])[0]);
  // Where the focused row shows, in stage pixels under the list's top.
  t.shows = () => parseInt(t.win.TV.focus.current().style.top, 10) - t.up();
  t.toast = () => { const n = $('#tvx-toast'); return / on\b/.test(n.className) ? n.textContent : ''; };
  // What the line at the foot says over the next `ms`, each thing once.
  t.hears = async (ms) => { const said = new Set(); for (let i = 0; i < ms / 500; i += 1) { await t.step(500); if (t.toast()) said.add(t.toast()); } return [...said]; };
  t.phone = () => all('.tv-f-pill')[0];
  t.ask = () => all('.tv-f-pill')[1];
  t.pick = (title) => t.win.TV.focus.to(t.rows().find((r) => r.querySelector('b').textContent === title));
  return t;
}
async function onFind(answers, more = {}) {
  const t = await onHome(answers, more);
  if (more.asked) t.s.asked = list(more.asked);
  await t.open();
  return t;
}
const found = (q, near, far) => ({ ['app/search?q=' + q + '&only=library']: near, ['app/search?q=' + q]: far || near });
const slow = (data, ms) => [200, data, null, ms];

const scenarios = {
  // The list before a letter is typed, and the ways from the letters to it and back.
  async opens() {
    const t = await onHome();
    t.s.asked = list({ ready: [come('Lanterns')], way: [asked('Kites', HALF), asked('Post', { state: 'searching', told: 'none_found', sought: true, group: 'looking' })],
      later: [asked('Orbit', { state: 'coming', day: '2026-03-14', says: 'In cinemas from 14 March' })], gone: [asked('Moon', { state: 'given_up', sought: true, group: 'looking' })] });
    await t.go(UP, RIGHT, OK);
    await t.step(400);
    const out = { seen: t.seen(), focused: t.focused(), tabs: t.appDoc.querySelectorAll('.tva-tab').map((n) => n.getAttribute('data-f')) };
    const at = async (...keys) => { await t.go(...keys); return t.focused(); };
    out.left = await at(LEFT);
    out.edge = await at(RIGHT);
    out.back = await at(LEFT);
    out.right = await at(RIGHT, RIGHT, RIGHT, RIGHT, RIGHT, RIGHT);
    out.stays = await at(UP);
    out.again = [await at(DOWN), await at(LEFT), await at(RIGHT)];
    t.key(BACK);
    await t.step(400);
    return { ...out, home: t.top(), tab: t.focused(), reach: t.appDoc.querySelectorAll('.tva-tab').map((n) => n.getAttribute('data-f')), errors: t.errors };
  },
  // How each title stands: [under its name, its right edge, how much of its poster is dark].
  async stands() {
    const of = (cards) => cards.map((c, i) => ({ ...c, ref: 'tmdb-movie-' + i, key: 'movie-' + i, title: 'T' + i }));
    const cards = of([
      aCard('', {}), aCard('', { evicted: true }), aCard('', { release_date: '2026-03-14', comes: 'In cinemas from 14\u00a0Mar\u00a02026' }), aCard('', { release_date: '2026-03-14', at_home: true, comes: 'At home from 14\u00a0Mar\u00a02026' }), aCard('', { state: 'wanted' }), aCard('', { unplayed: 'Disk isn’t connected' }),
      asked('', HALF), asked('', { state: 'downloading', percent: 52 }), asked('', { state: 'downloading', percent: 9, minutes: 20, season: 4 }, { kind: 'show' }),
      asked('', { state: 'almost_ready' }), asked('', { state: 'queued' }), asked('', { state: 'waiting_for_space' }), asked('', { state: 'needs_attention', stuck: 'admin' }),
      asked('', { state: 'searching', looking: true }), asked('', { state: 'searching', told: 'none_found', sought: true, group: 'looking' }), asked('', { state: 'coming', day: '2026-03-14', says: 'At home from 14 March' }), asked('', { state: 'coming', says: 'Not out yet' }),
      aCard('', { release_date: '2026-03-14' }),
    ]);
    const t = await onFind(found('abc', { library: [held('Here')], elsewhere: cards }));
    await t.input('abc');
    await t.step(800);
    const read = () => t.rows().map((r) => {
      const end = r.querySelector('.tv-f-end'), veil = r.querySelector('.tv-veil');
      return [r.querySelectorAll('small span').map((n) => n.textContent).join(' · '), end ? end.textContent : '', veil ? 100 + Number(veil.style.transform.match(/-?[\d.]+/)[0]) : 0];
    });
    const usual = read();
    // The same with downloads out of reach.
    t.answers['app/search?q=abcd&only=library'] = t.answers['app/search?q=abcd'] = { library: [], elsewhere: cards.slice(0, 6).concat(cards[6], cards[10], cards[14], cards[15]), outage: 'unavailable' };
    await t.input('abcd');
    await t.step(800);
    return { usual, off: read(), heads: t.seen().filter((x) => x[0] === '#'), errors: t.errors };
  },
  // Asked for, not out yet, and with no row of Downloads: downloads are off.
  async unlisted() {
    const later = (title, comes) => asked(title, null, { asked_state: 'coming', release_date: '2026-03-14', comes });
    const t = await onFind({}, { asked: { later: [later('Home', 'At home from 14\u00a0Mar'), later('Cinema', 'In cinemas from 14\u00a0Mar'), later('Unsaid', null)], outage: 'unavailable' } });
    return t.seen();
  },
  // A show of which an episode can be watched while the rest is looked for.
  async partly() {
    const show = asked('Orchard', { kind: 'show', state: 'searching', looking: true, season: 1, ready: 1, of: 8, play: '4711' }, { kind: 'show' });
    const t = await onFind({}, { asked: { way: [show] } });
    return { seen: t.seen(), errors: t.errors };
  },
  // The letters type: the library is asked at each key, what lies beyond once typing rests on three.
  async types() {
    const t = await onFind({
      ...found('a', { library: [held('Alpha')], elsewhere: [] }), ...found('ab', { library: [held('Abba')], elsewhere: [] }),
      ...found('abc', { library: [held('Abc')], elsewhere: [] }, { library: [held('Abc')], elsewhere: [aCard('Abcde')] }),
    }, { asked: { way: [asked('Kites', HALF)] } });
    const out = {};
    t.key(OK); await t.step(100);
    out.one = t.seen();
    await t.go(RIGHT); t.key(OK); await t.step(100);
    out.two = t.seen().pop();
    await t.go(RIGHT); t.key(OK); await t.step(100);
    out.three = { value: t.field().value, shown: t.appDoc.querySelector('.tv-f-said').textContent, seen: t.seen(), searches: t.searches() };
    await t.step(700);
    out.rested = { seen: t.seen(), searches: t.searches().slice(3) };
    // Delete held takes one after another, and with none left the list of what was asked for is back.
    t.win.TV.focus.to(t.appDoc.querySelectorAll('.tv-k').find((k) => k.textContent === 'Delete'));
    t.key(OK);
    for (let i = 0; i < 4; i += 1) t.press(OK, { repeat: true });
    await t.step(50);
    return { ...out, cleared: { value: t.field().value, seen: t.seen() }, errors: t.errors };
  },
  // What the library also holds, and more from beyond, come late with the focus on a title that was
  // there: it stays under the focus, where it showed.
  async late() {
    const t = await onFind({
      ...found('sta', NONE, { library: [], elsewhere: [aCard('Star One'), aCard('Starling'), aCard('Stay')] }),
      ...found('star', NONE, slow({ library: ['A', 'B', 'C'].map((x) => held('Star ' + x)), elsewhere: [aCard('Star Zero'), aCard('Starling'), aCard('Star One')] }, 2000)),
    });
    await t.input('sta');
    await t.step(800);
    await t.input('star');
    await t.step(100);
    const waiting = t.seen();
    t.pick('Starling');
    await t.step(50);
    const was = t.shows();
    await t.step(3000);
    return { waiting, seen: t.seen(), focused: t.focused(), moved: t.shows() - was, errors: t.errors };
  },
  // Beyond the library cannot be reached: Try again keeps the focus while it asks, then gives it to what came.
  async failed(how) {
    const down = how === 'lost' ? [502, { ok: false }] : { library: [held('Abc')], elsewhere: [], elsewhere_failed: true };
    const t = await onFind(found('abc', how === 'lost' ? down : { library: [held('Abc')], elsewhere: [] }, down));
    await t.input('abc');
    await t.step(800);
    const said = t.seen();
    await t.go(LEFT);
    if (how !== 'lost') await t.go(DOWN);
    const on = t.win.TV.focus.current().textContent;
    t.answers['app/search?q=abc'] = slow({ library: [held('Abc')], elsewhere: [aCard('Abcde')] }, 500);
    t.key(OK);
    await t.step(100);
    const trying = t.win.TV.focus.current().textContent;
    await t.step(600);
    return { said, on, trying, seen: t.seen(), focused: t.focused(), errors: t.errors };
  },
  // What the list, then a search, say where neither is answered with `status`.
  async sorry(status) {
    // mediaman says what failed, or in bare words where it broke.
    const body = { 500: 'Internal Server Error', 502: { ok: false, error: 'internal' } };
    const down = [Number(status), body[status]];
    const t = await onFind({ ...found('abc', down, down), 'app/asked': down });
    const said = () => [...t.appDoc.querySelectorAll('.is-say')].map((n) => n.textContent).join();
    const list = said();
    await t.input('abc');
    await t.step(800);
    return { list, search: said(), errors: t.errors };
  },
  // The title under the focus arrives, a library title now and in another place: the focus stays on it.
  async lands(typed) {
    const kites = come('Kites');
    const t = await onFind(found('kit', NONE, { library: [], elsewhere: [aCard('Kitchen', { key: 'movie-Kitchen' }), aCard('Kites', { key: 'movie-Kites' })] }), { asked: { way: [asked('Post', { state: 'queued' }), asked('Kites', HALF)] } });
    if (typed) { await t.input('kit'); await t.step(800); }
    await t.go(LEFT, DOWN);
    const was = t.focused();
    t.s.asked = list({ ready: [kites], way: [asked('Post', { state: 'queued' })] });
    t.answers['app/search?q=kit'] = { library: [held('Kites', { key: 'movie-Kites' })], elsewhere: [aCard('Kitchen', { key: 'movie-Kitchen' })] };
    if (typed) { t.key(OK); await t.step(400); t.key(BACK); await t.step(1000); } else await t.step(12000);
    const node = t.win.TV.focus.current(), out = { was, now: t.focused(), says: node.querySelector('.tv-f-play') !== null, seen: t.seen() };
    t.key(OK);
    await t.step(100);
    return { ...out, plays: t.paths('play').length, errors: t.errors };
  },
  // OK twice, `gap` ms apart, as the list moves the focus or turns what the row does: the second
  // plays nothing; one a while later does.
  async doubled(how, gap) {
    const t = await onFind({ play: { ok: true }, ...(how === 'again' ? { 'app/asked': [502, { ok: false }] } : {}) });
    if (how !== 'again') {
      t.s.asked = how === 'turns' ? list({ way: [asked('Kites', HALF)] }) : list({ ready: [come('Foxes'), come('Kites')] });
      await t.step(31000);
    }
    await t.go(LEFT);
    const first = t.focused();
    if (how === 'again') {
      t.answers['app/asked'] = [200, list({ ready: [come('Kites')] }), null, 60];
      t.key(OK);
      await t.step(Number(gap));
    } else {
      t.s.asked = list({ ready: [come('Kites')] });
      const seen = () => t.seen().join();
      const before = seen();
      while (seen() === before) await t.step(20);
      await t.step(Number(gap) - 100);
    }
    const on = t.focused();
    t.key(OK);
    await t.step(30);
    const soon = t.paths('play').length;
    await t.step(400);
    t.key(OK);
    await t.step(30);
    return { first, on, soon, later: t.paths('play').length, top: t.top() };
  },
  // Quick OKs on Play: one play is asked for, and none of them reaches the film it starts; an OK
  // pressed by itself later does.
  async quick(times, gap) {
    const t = await onFind({}, { asked: { ready: [come('Kites')] } });
    t.answers.play = () => { t.s.play = film(); return { ok: true }; };
    await t.go(LEFT);
    let reached = 0;
    const own = t.win.document.onkeydown;
    t.win.document.onkeydown = (e) => { if (e.keyCode === OK) reached += 1; return own(e); };
    for (let i = 0; i < Number(times); i += 1) { t.key(OK); await t.step(Number(gap)); }
    await t.step(1500);
    const quick = { plays: t.paths('play').length, up: t.win.MMTV.mode() !== 'idle', reached };
    t.key(OK);
    await t.step(20);
    return { ...quick, later: reached - quick.reached };
  },
  // The title opened from a row leaves the list meanwhile: Back is on the row now in its place.
  async rowGone() {
    const t = await onFind({}, { asked: { way: [asked('Kites', HALF), asked('Post', { state: 'queued' }), asked('Moon', { state: 'queued' })] } });
    await t.go(LEFT, DOWN);
    // Asked just as the title opens, the list comes with its page over it.
    t.answers['app/asked'] = () => [200, t.s.asked, null, 600];
    t.s.asked = list({ way: [asked('Kites', HALF), asked('Moon', { state: 'queued' })] });
    const reads = t.paths('app/asked').length;
    while (t.paths('app/asked').length === reads) await t.step(20);
    t.key(OK);
    await t.step(1500);
    const under = t.top();
    t.key(BACK);
    const at = [];
    for (let i = 0; i < 20; i += 1) { await t.step(100); at.push(t.focused()); }
    return { under, at: [...new Set(at)].filter((x) => x !== 'get'), seen: t.seen(), errors: t.errors };
  },
  // Another person is chosen: nothing of the one before shows or is counted from the press on, an
  // answer asked for them says nothing, and the count keeps its room till theirs is known.
  async switched() {
    const t = await onHome();
    const badge = () => { const n = t.appDoc.querySelector('.tva-n'); return !n ? 'none' : n.classList.contains('is-out') ? 'room' : n.textContent; };
    t.s.asked = list({ ready: [come('Lanterns')] });
    await t.step(3000);
    await t.open();
    const first = { seen: t.seen(), count: badge() };
    t.answers.me = { ok: true, capabilities: {}, people: [{ id: 1, name: 'maren' }, { id: 2, name: 'ana' }], viewer: t.s.viewer };
    t.key(BACK);
    await t.step(400);
    // One asked for Maren still on its way as Ana is chosen, and the polls that say who watches slow.
    t.answers['app/arrived'] = () => [200, { ready: t.s.asked.ready }, null, 1500];
    t.hide(false);
    const ana = { id: 2, name: 'ana' };
    t.answers.viewer = () => { t.s.viewer = ana; t.s.asked = list({ way: [asked('Kites', HALF)] }); return [200, { ok: true, people: [{ id: 1, name: 'maren' }, ana], viewer: ana }, null, 300]; };
    const poll = t.answers.poll;
    t.answers.poll = () => { const who = t.s.viewer; return [200, { ...poll(), viewer: who }, null, 900]; };
    t.answers['app/home'] = () => [200, { rows: [], ready: 0 }, null, 1200];
    t.answers['app/asked'] = () => [200, t.s.asked, null, 800];
    t.win.TV.people.menu();
    await t.step(300);
    t.appDoc.querySelectorAll('.tvx [data-f]').find((n) => /ana$/.test(n.textContent)).click();
    // The menu goes, and then the choice is sent.
    await t.step(40);
    const count = [badge()];
    await t.step(400);
    count.push(badge());
    await t.open();
    const lists = [];
    for (let i = 0; i < 40; i += 1) { await t.step(100); lists.push(t.seen().join(' ')); count.push(badge()); }
    return { first, lists: [...new Set(lists)], count: [...new Set(count)], errors: t.errors };
  },
  // Nothing found, with and without the AI to ask.
  async nothing(ai) {
    const t = await onFind({ ai: ai === 'ai', ...found('zzz', NONE) });
    await t.input('zzz');
    await t.step(800);
    return { seen: t.seen(), more: t.appDoc.querySelector('.tv-f-empty p').textContent, ask: t.ask().getAttribute('hidden') !== null };
  },
  // A slow library says that it looks; its old finds for other letters are gone by then.
  async slowly() {
    const t = await onFind({ ...found('a', { library: [held('Alpha'), held('Abba')], elsewhere: [] }), 'app/search?q=ab&only=library': slow(NONE, 2000), 'app/search?q=ax&only=library': slow(NONE, 2000) });
    await t.input('a');
    await t.step(100);
    await t.input('ab');
    await t.step(50);
    const at = t.seen();
    await t.step(400);
    const fits = t.seen();
    await t.input('ax');
    await t.step(400);
    return { at, fits, none: t.seen() };
  },
  // A title found, opened and asked for: Back is on it, in the same search, saying how it stands now.
  async askedFor() {
    const t = await onFind(found('kit', NONE, { library: [], elsewhere: [aCard('Kitchen'), aCard('Kites')] }));
    await t.input('kit');
    await t.step(800);
    t.pick('Kites');
    t.key(OK);
    await t.step(400);
    const opened = t.win.log.slice(-1)[0];
    t.s.asked = list({ way: [asked('Kites', { state: 'searching', looking: true })] });
    t.key(BACK);
    await t.step(400);
    return { opened, top: t.top(), value: t.field().value, focused: t.focused(), seen: t.seen(), errors: t.errors };
  },
  // OK on what has come plays it here; with nothing to play it opens its page.
  async plays() {
    const t = await onFind({ play: { ok: true } }, { asked: { ready: [come('Lanterns'), come('Harbour', { rating_key: null })] } });
    await t.go(LEFT, OK);
    await t.step(50);
    const played = t.last('play').body;
    await t.go(DOWN, OK);
    await t.step(400);
    return { played, plays: t.paths('play').length, opened: t.win.log.slice(-1)[0] };
  },
  async refusedPlay(error) {
    const t = await onFind({ play: [422, { ok: false, error }] }, { asked: { ready: [come('Lanterns')] } });
    await t.go(LEFT, OK);
    await t.step(50);
    return { plays: t.paths('play').length, toast: t.toast() };
  },
  // What was asked for is read again while Find shows, sooner while something downloads, and never
  // under a title's page or a film; what arrives under the focus keeps it.
  async follows() {
    const t = await onFind({}, { asked: { way: [asked('Kites', HALF), asked('Post', { state: 'searching', looking: true })] } });
    const reads = () => t.paths('app/asked').length;
    const first = reads();
    await t.step(10500);
    const moving = reads() - first;
    t.win.TV.screen.push('title', { ref: 'x' });
    await t.step(400);
    const under = reads();
    await t.step(60000);
    const covered = reads() - under;
    t.key(BACK);
    await t.step(400);
    const back = reads() - under;
    await t.go(LEFT, DOWN);
    const was = { focused: t.focused(), at: t.shows() };
    t.s.asked = list({ ready: [come('Kites', { ref: 'tmdb-movie-Kites' })], way: [asked('Post', { state: 'searching', looking: true })] });
    await t.step(10500);
    const now = { focused: t.focused(), at: t.shows(), seen: t.seen() };
    const still = reads();
    await t.step(25000);
    return { moving, covered, back, was, now, slower: reads() - still, errors: t.errors };
  },
  // mediaman stops answering, or cannot name what is on its way: what it said last stands, with a word on it.
  async away(how) {
    const t = await onFind({}, { asked: { way: [asked('Kites', HALF)] } });
    if (how === 'lost') t.answers['app/asked'] = [502, { ok: false }];
    else if (how === 'full' || how === 'some') t.s.asked = list({ way: [asked('Post', { state: 'waiting_for_space' })].concat(how === 'some' ? [asked('Kites', HALF)] : []) });
    else t.s.asked = list({ ready: [come('Lanterns')], outage: 'unavailable', complete: false });
    await t.step(25000);
    return t.seen();
  },
  // Nothing at all answers for 45 s, as the list and then a search are asked for; then all does.
  async silent() {
    const t = await onHome();
    t.s.asked = list({ way: [asked('Kites', HALF)] });
    const was = { ...t.answers };
    Object.assign(t.answers, found('abc', null));
    Object.keys(t.answers).forEach((path) => { t.answers[path] = [502, null]; });
    await t.open();
    await t.step(20000);
    const out = { list: t.seen() };
    await t.input('abc');
    await t.step(25000);
    out.search = t.seen();
    Object.assign(t.answers, was, found('abc', { library: [held('Abc')], elsewhere: [] }));
    await t.step(5000);
    out.back = t.seen();
    await t.input('');
    await t.step(500);
    return { ...out, then: t.seen() };
  },
  // Six letters typed one by one while nothing at all answers: what is asked for as all does again,
  // and (`film`) with a film a phone started playing by then, until it ends.
  async silentTyping(film_) {
    const t = await onFind({});
    const was = { ...t.answers }, word = 'abcdef';
    const typed = [...word].map((c, i) => word.slice(0, i + 1));
    typed.forEach((q) => { was['app/search?q=' + q] = was['app/search?q=' + q + '&only=library'] = { library: [held('Abc')], elsewhere: [] }; });
    Object.keys(was).forEach((path) => { t.answers[path] = [502, null]; });
    for (const q of typed) { await t.input(q); await t.step(1500); }
    if (film_) t.s.play = film({ state: 'playing' });
    const from = t.sent.length, asked = () => t.sent.slice(from).filter((c) => c.path.indexOf('app/') === 0).map((c) => c.path);
    Object.assign(t.answers, was);
    await t.step(8000);
    const out = { searches: asked().filter((p) => /search/.test(p)), asked: asked().length, seen: t.seen() };
    if (film_) { t.s.play = null; await t.step(8000); out.after = t.seen(); }
    return out;
  },
  // It never came at all.
  async never() {
    const t = await onFind({ 'app/asked': [502, { ok: false }] });
    const seen = t.seen();
    t.answers['app/asked'] = list({ way: [asked('Kites', HALF)] });
    await t.go(LEFT, OK);
    await t.step(50);
    return { seen, after: t.seen(), focused: t.focused() };
  },
  // What has come is said once, and counted on the tab: as the app opens, as it lands, and never again.
  async news() {
    const t = await onHome();
    const tab = t.appDoc.getElementById('tva-search'), out = {};
    const count = () => { const n = tab.querySelector('.tva-n'); return n ? n.textContent : ''; };
    out.none = [count(), await t.hears(3000)];
    t.s.asked = list({ ready: [come('Lanterns')] });
    out.one = [count(), await t.hears(32000), count(), t.focused(), t.toast()];
    await t.step(6500);
    out.once = await t.hears(32000);
    t.s.asked = list({ ready: [come('Foxes'), come('Ferry'), come('Lanterns')] });
    out.more = [await t.hears(32000), count()];
    out.kept = JSON.parse(t.store['mm-tv-said-1']).length;
    return { ...out, errors: t.errors };
  },
  // Opened again another day, it says only what came since; somebody else is told on their own.
  async newsLater(who) {
    const t = await onHome({}, { store: { 'mm-tv-told-1': JSON.stringify(['Lanterns 1']) } });
    t.s.viewer = { id: Number(who), name: 'x' };
    t.s.asked = list({ ready: [come('Lanterns')] });
    await t.step(4000);
    return t.toast();
  },
  // Never over a film: it is said once the film is left.
  async newsFilm() {
    const t = await onHome();
    await t.step(3000);
    t.s.play = film();
    await t.step(1500);
    t.s.asked = list({ ready: [come('Lanterns')] });
    const before = t.paths('app/arrived').length;
    await t.step(70000);
    const during = { toast: t.toast(), asks: t.paths('app/arrived').length - before };
    t.s.play = null;
    await t.step(4000);
    return { during, after: t.toast(), errors: t.errors };
  },
  // The line, or "Look at your phone", is up as a film starts: it goes in
  // that moment, and does not come back over it.
  async lineOverFilm(which) {
    const t = await onFind({ 'search-ask': { ok: true } });
    const up = () => /is ready|Look at your phone/.test(t.toast());
    if (which === 'phone') { t.phone().click(); t.s.search = true; await t.step(1000); } else {
      t.key(BACK);
      await t.step(400);
      t.s.asked = list({ ready: [come('Lanterns')] });
      for (let i = 0; i < 80 && !up(); i += 1) await t.step(500);
    }
    const before = up();
    // One that a phone sends brings a line of its own in this one's place.
    t.s.play = film({ via: 'tv', by: 'maren' });
    const over = [];
    for (let i = 0; i < 100; i += 1) { await t.step(100); if (t.win.MMTV.mode() !== 'idle') over.push(up()); }
    return { before, played: over.length > 50, over: over.some(Boolean) };
  },
  // A season is named; the same arrival with more of it here is no news, a new one is.
  async newsSeason() {
    const t = await onHome();
    t.s.asked = list({ ready: [come('Harbour', { kind: 'show', key: 'tv-9', arrival: 'a', new_season: 4 })] });
    const out = { first: await t.hears(4000) };
    t.s.asked = list({ ready: [come('Harbour', { kind: 'show', key: 'tv-9', arrival: 'a', new_season: 4, ready_note: '3 of 8 episodes are ready' })] });
    await t.step(6500);
    out.same = await t.hears(32000);
    t.s.asked = list({ ready: [come('Harbour', { kind: 'show', key: 'tv-9', arrival: 'b', new_season: 0 })] });
    out.next = await t.hears(32000);
    await t.open();
    out.under = t.rows()[0].querySelectorAll('small span').map((n) => n.textContent);
    return { ...out, errors: t.errors };
  },
  // A season is said once, whichever landed last; what an older page told of stays told.
  async newsSeasons() {
    const t = await onHome({}, { store: { 'mm-tv-told-1': JSON.stringify(['tv-7:s1@a']) } });
    const show = (key, arrivals, more) => come(key, { kind: 'show', key, arrivals, ...more });
    const seven = { 'tv-7@a': null, 'tv-7:s1@a': 1, 'tv-7:s2@a': null };
    const old = show('tv-7', seven, { arrival: 'tv-7:s1@a' });
    const hear = async (...ready) => { t.s.asked = list({ ready }); const said = await t.hears(32000); await t.step(6500); return said; };
    const out = { older: await hear(old) };
    const second = show('tv-9', { 'tv-9@b': null, 'tv-9:s2@b': 2 }, { arrival: 'tv-9:s2@b', new_season: 2 });
    const both = show('tv-9', { 'tv-9@b': null, 'tv-9:s1@c': 1, 'tv-9:s2@b': 2 }, { arrival: 'tv-9:s2@b', new_season: 2 });
    out.second = await hear(second, old);
    out.first = await hear(both, old);
    out.gone = await hear(second, old);
    out.back = await hear(both, old);
    out.later = await hear(show('tv-7', { ...seven, 'tv-7:s3@d': 3 }, { arrival: 'tv-7:s3@d', new_season: 3 }), both);
    return { ...out, errors: t.errors };
  },
  // The tab's count while mediaman cannot say all that is ready: from the light check and from
  // Find's list, and then from an answer that is whole.
  async countUnwhole() {
    const both = [come('Harbour', { kind: 'show', key: 'tv-9' }), come('Lanterns')];
    const t = await onHome();
    const tab = t.appDoc.getElementById('tva-search');
    const count = () => { const n = tab.querySelector('.tva-n'); return n ? n.textContent : ''; };
    t.s.asked = list({ ready: both });
    await t.step(3000);
    const out = { whole: count() };
    const cut = { ready: [come('Lanterns')], ready_complete: false };
    t.answers['app/arrived'] = cut;
    await t.step(32000);
    out.checked = count();
    t.answers['app/asked'] = list({ ...cut, complete: false });
    await t.open();
    out.find = count();
    t.answers['app/arrived'] = { ready: [come('Lanterns')], ready_complete: true };
    await t.step(32000);
    out.played = count();
    return { ...out, errors: t.errors };
  },
  // While mediaman cannot say all that is ready, the shows on the screen stay.
  async keptReady() {
    const t = await onFind({}, { asked: { ready: [come('Harbour', { kind: 'show', key: 'tv-9' }), come('Lanterns')], way: [asked('Kites', HALF)] } });
    const read = async (more) => { t.s.asked = list(more); await t.step(70000); return t.seen(); };
    const cut = { complete: false, ready_complete: false };
    const out = { cut: await read({ ready: [come('Foxes'), come('Lanterns')], ...cut }) };
    out.moved = await read({ ready: [come('Lanterns')], way: [asked('Harbour', { state: 'queued' }, { kind: 'show', key: 'tv-9' })], ...cut });
    await read({ ready: [come('Harbour', { kind: 'show', key: 'tv-9' }), come('Lanterns')] });
    // With downloads off the list is never complete, though all that is ready is in it.
    out.played = await read({ ready: [come('Lanterns')], complete: false });
    return { ...out, errors: t.errors };
  },
  // Find opened while someone else is being chosen: nothing of whoever watched before is read.
  async switching() {
    const t = await onHome();
    t.s.asked = list({ ready: [come('Lanterns')] });
    t.win.TV.asked.change();
    const before = t.paths('app/asked').length;
    await t.open();
    await t.step(1000);
    const out = { during: t.seen(), asks: t.paths('app/asked').length - before };
    t.s.asked = list({ ready: [come('Foxes')] });
    t.s.viewer = { id: 2, name: 'x' };
    t.win.TV.asked.watch(2);
    await t.step(500);
    return { ...out, after: t.seen(), errors: t.errors };
  },
  // A film asked for has not come: another title is played all the same, the same one not again.
  async another() {
    const t = await onFind({}, { asked: { ready: [come('Foxes'), come('Kites')] } });
    const answers = [[200, { ok: true }, null, 2000]];
    t.answers.play = () => answers.shift() || { ok: true };
    const press = async () => { t.key(OK); await t.step(500); };
    await t.go(LEFT);
    await press();
    await t.go(DOWN);
    await t.step(500);
    await press();
    // Till mediaman has answered, no other is sent.
    const unanswered = t.paths('play').length;
    await t.step(2000);
    await press();
    await press();
    return { unanswered, plays: t.paths('play').map((c) => c.body.rating_key), errors: t.errors };
  },
  // A note takes the lines it is laid out on, and what stands under it starts right after them.
  async noteRoom(height) {
    const t = await onFind({}, { asked: { way: [asked('Post', { state: 'waiting_for_space' })] } });
    const note = t.appDoc.querySelector('.tv-f-note');
    Object.defineProperty(note, 'offsetHeight', { value: Number(height) });
    await t.step(31000);
    return parseInt(t.appDoc.querySelector('.tv-f-list h2').style.top, 10);
  },
  // The list on the screen shows it come; with words typed the line says it, and the focus stays.
  async newsOnFind(typed) {
    const t = await onFind(found('zzz', NONE));
    if (typed === 'typed') await t.input('zzz');
    const focused = t.focused();
    t.s.asked = list({ ready: [come('Lanterns')] });
    return { said: await t.hears(35000), seen: t.seen()[0], same: t.focused() === focused };
  },
  // Ideas: under what was found, the letters keep the focus, and one press goes to the first of them.
  async ideas() {
    const t = await onFind({ ai: true, ...found('space%20films', NONE, { library: [], elsewhere: [aCard('Space')] }),
      'app/ask': [202, { ok: true, status: 'running', run_id: 5 }], 'app/ask/5': { ok: true, status: 'done', owned: [held('Moon')], others: [aCard('Space'), aCard('<b>Solaris</b>')] } });
    const dim = [t.ask().classList.contains('is-dim')];
    t.win.TV.focus.to(t.ask());
    t.key(OK);
    await t.step(20);
    const early = t.toast();
    await t.input('space films');
    dim.push(t.ask().classList.contains('is-dim'));
    await t.step(800);
    t.key(OK);
    await t.step(20);
    const busy = { label: t.ask().textContent, seen: t.seen() };
    await t.step(2000);
    const out = { dim, early, busy, asked: t.last('app/ask').body, seen: t.seen(), focused: t.focused(), label: t.ask().textContent };
    await t.go(RIGHT);
    return { ...out, first: t.focused(), errors: t.errors };
  },
  // Each way asking fails says so in its own words, where the ideas would stand.
  async askFails(status, error, resumes) {
    const t = await onFind({ ai: true, ...found('space%20films', NONE), 'app/ask': Number(status) ? [Number(status), { ok: false, error, resumes }] : [0, null] });
    await t.input('space films');
    await t.step(700);
    t.win.TV.focus.to(t.ask());
    t.key(OK);
    await t.step(50);
    return { said: t.seen().pop(), label: t.ask().textContent };
  },
  async runFails(how) {
    const run = { failed: { status: 'failed' }, paused: { status: 'failed', error: 'paused', resumes: '1 January' }, endless: { status: 'running' }, empty: { status: 'done', owned: [], others: [] } }[how];
    const t = await onFind({ ai: true, ...found('space%20films', NONE), 'app/ask': [202, { ok: true, status: 'running', run_id: 5 }], 'app/ask/5': { ok: true, run_id: 5, ...run } });
    await t.input('space films');
    await t.step(700);
    t.win.TV.focus.to(t.ask());
    t.key(OK);
    await t.step(how === 'endless' ? 70000 : 2000);
    return { said: t.seen().pop(), label: t.ask().textContent };
  },
  // Letters typed while ideas are thought of drop them: a late answer shows nothing.
  async ideasDropped() {
    const t = await onFind({ ai: true, ...found('space', NONE), ...found('spaces', NONE), 'app/ask': slow({ ok: true, status: 'done', owned: [], others: [aCard('Solaris')] }, 1500) });
    await t.input('space');
    await t.step(700);
    t.ask().click();
    await t.input('spaces');
    await t.step(3000);
    return t.seen();
  },
  // The words asked of a phone: "Look at your phone" till one types, then Stop; Back stops asking first.
  async phone() {
    const t = await onFind({ 'search-ask': { ok: true }, ...found('ali', NONE) });
    t.phone().click();
    t.s.search = true;
    await t.step(50);
    const asked = { body: t.last('search-ask').body, label: t.phone().textContent, toast: t.toast() };
    await t.step(1100);
    t.s.text = 'ali';
    await t.step(1100);
    const typed = { value: t.field().value, searches: t.searches()[0], label: t.phone().textContent, toast: t.toast() };
    t.key(BACK);
    await t.step(100);
    const back = { top: t.top(), body: t.last('search-ask').body, label: t.phone().textContent };
    await t.step(700);
    t.key(BACK);
    await t.step(400);
    return { asked, typed, back, top: t.top(), errors: t.errors };
  },
  // No phone answers: once the ask runs out on the server, and not by a poll that was away as it was made.
  async phoneNone() {
    const t = await onFind({ 'search-ask': { ok: true } });
    t.phone().click();
    await t.step(1100);
    const stale = t.phone().textContent;
    t.s.search = true;
    await t.step(1100);
    t.s.search = false;
    await t.step(1100);
    return { stale, label: t.phone().textContent, toast: t.toast() };
  },
  // While phones are asked, words typed here go to them once typing rests; theirs are not sent back.
  async phoneTyped() {
    const t = await onFind({ 'search-ask': { ok: true } });
    t.phone().click();
    t.s.search = true;
    await t.step(1100);
    const sent = () => t.sent.filter((c) => c.path === 'search-ask' && c.body.typed).map((c) => c.body.text);
    await t.input('d');
    await t.input('du');
    await t.step(400);
    const mine = sent();
    t.s.text = 'dune';
    await t.step(1500);
    return { mine, field: t.field().value, after: sent() };
  },
  // A poll that left before the TV's words reached the server comes back with the words they replaced.
  async phoneOvertaken() {
    const t = await onFind({ 'search-ask': { ok: true } });
    t.phone().click();
    Object.assign(t.s, { search: true, text: '' });
    await t.step(1100);
    const poll = t.answers.poll;
    t.answers.poll = (call) => [200, poll(call), null, 900];
    t.answers['search-ask'] = (call) => { t.s.text = call.body.text; return [200, { ok: true }, null, 50]; };
    const polls = t.paths('poll').length;
    while (t.paths('poll').length === polls) await t.step(10);
    await t.input('dune');
    const seen = [];
    for (let i = 0; i < 40; i++) { await t.step(100); seen.push(t.field().value); }
    return [...new Set(seen)];
  },
  // Emoji cut in half by Delete, a phone or the 200 letters sent with the ask.
  async emoji() {
    const t = await onFind({ ...found('a', { library: [held('Alpha')], elsewhere: [] }), 'search-ask': { ok: true } });
    await t.input('a\u{1F600}');
    t.appDoc.querySelectorAll('.tv-k').find((k) => k.textContent === 'Delete').click();
    await t.step(50);
    const deleted = { value: t.field().value, seen: t.seen()[1] };
    await t.input('');
    await t.input('a\uD83D');
    const half = t.searches().pop();
    t.field().value = 'a'.repeat(199) + '\u{1F600}\u{1F600}';
    t.phone().click();
    await t.step(20);
    const text = t.last('search-ask').body.text;
    return { deleted, half, cut: [text.length, LONE.test(text)], errors: t.errors };
  },
  // The field takes the browser's focus only on OK, so that a TV's own keyboard and microphone open
  // then alone; Enter in it asks for everything at once, and an arrow lets it go.
  async field() {
    const t = await onFind(found('dune', NONE, { library: [], elsewhere: [aCard('Dune')] }));
    const f = t.field(), holds = () => t.appDoc.activeElement === f;
    await t.go(UP);
    const out = { on: t.focused(), mode: [f.getAttribute('type'), f.getAttribute('inputmode')], before: holds() };
    t.key(OK);
    await t.step(20);
    out.held = holds();
    await t.input('dune');
    t.press(OK, { target: f });
    await t.step(20);
    Object.assign(out, { let: holds(), searches: t.searches(), seen: t.seen() });
    t.key(OK);
    await t.go(DOWN);
    return { ...out, after: holds(), down: t.focused() };
  },
  // Keys of a keyboard plugged into the TV type where the on-screen ones do; Backspace takes a
  // letter while there is one, and then is Back.
  async physicalKeys() {
    const t = await onFind();
    const body = { tagName: 'BODY' };
    const hit = (keyCode, key, more = {}) => t.press(keyCode, { key, target: body, ...more });
    const typed = [hit(68, 'd'), hit(85, 'u'), hit(32, ' '), hit(55, '&', { shiftKey: true })];
    const out = { typed: t.field().value, prevented: typed.map((e) => Boolean(e.prevented)) };
    hit(8, 'Backspace');
    await t.step(400);
    out.taken = [t.top(), t.field().value];
    hit(67, 'c', { ctrlKey: true });
    out.ctrl = t.field().value;
    await t.input('');
    hit(8, 'Backspace');
    await t.step(400);
    return { ...out, left: t.top(), errors: t.errors };
  },
  // A film sent from a phone while Find is open: the player has the keyboard.
  async playerUp() {
    const t = await onFind();
    await t.input('dune');
    t.s.play = film();
    await t.step(2500);
    const body = { tagName: 'BODY' };
    t.press(32, { key: ' ', target: body });
    t.press(8, { key: 'Backspace', target: body });
    return { top: t.top(), up: t.win.MMTV.mode() !== 'idle', field: t.field().value };
  },
  // A long list goes up as the focus goes down it, and is still under a pointer that only points.
  async scrolls() {
    const many = Array.from({ length: 30 }, (_, i) => asked('T' + i, HALF));
    const t = await onFind({}, { asked: { way: many } });
    await t.go(LEFT);
    const out = { first: t.up() };
    await t.go(...Array(6).fill(DOWN));
    out.six = { focused: t.focused(), up: t.up(), shows: t.shows() };
    const box = t.rows()[9];
    t.hover(box, 1200, 700);
    t.hover(box, 1200, 720);
    out.pointed = { focused: t.focused(), up: t.up() };
    out.pictures = t.appDoc.querySelectorAll('.tv-f-row img').length;
    await t.go(...Array(40).fill(DOWN));
    out.last = { focused: t.focused(), shows: t.shows() };
    await t.go(LEFT);
    return { ...out, letters: t.up(), errors: t.errors };
  },
  // A title with no poster, or one that fails to load, stands in with the glyph of its kind.
  async noPicture() {
    const t = await onFind(found('dun', { library: [aCard('A', { poster: null }), aCard('B', { kind: 'show' }), aCard('C')], elsewhere: [] }));
    await t.input('dun');
    await t.step(50);
    const pics = t.appDoc.querySelectorAll('.tv-f-pic');
    pics[1].querySelector('img').onerror();
    return pics.map((p) => [p.classList.contains('is-none'), p.getAttribute('data-tint') !== null, p.getAttribute('data-tv') !== null]);
  },
  // Put back by a reload with words typed: the same words, their finds, and the focus on its row.
  async reloaded() {
    const answers = found('abc', { library: [], elsewhere: [] }, { library: [], elsewhere: [aCard('Abca'), aCard('Abcb')] });
    const t = await onFind(answers);
    await t.input('abc');
    await t.step(800);
    t.pick('Abcb');
    t.fireWin('pagehide');
    const route = JSON.parse(t.store['mm-tv-route']);
    // Each fake TV's clock starts anew.
    const next = await onHome(answers, { store: { 'mm-tv-route': JSON.stringify({ ...route, at: route.at - 5000 }) } });
    await next.step(800);
    return { top: next.top(), value: next.field().value, focused: next.focused(), errors: next.errors };
  },
};

scenarios[process.argv[2]](...process.argv.slice(3)).then((out) => {
  process.stdout.write(JSON.stringify(out));
}, (e) => { console.error(e); process.exit(1); });
