// Runs title/seasons.js and title/episodes.js, with the real words.js, watch/core.js and
// core/dom.js, against the fake DOM and a stand-in for the title's page, on the made-up answers of
// title_fixtures.json, and prints one scenario's outcome as JSON.
// Usage: node title_season_list_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const { Node, makeDocument, click, fire, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const FIXTURES = JSON.parse(fs.readFileSync(path.join(__dirname, 'title_fixtures.json'), 'utf8'));
const NOW = Date.parse('2026-12-22T15:00:00+00:00');

Object.defineProperty(Node.prototype, 'hidden', {
  get() { return this.hasAttribute('hidden'); },
  set(v) { if (v) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); },
});
Object.defineProperty(Node.prototype, 'lastChild', { get() { return this.childNodes[this.childNodes.length - 1] || null; } });
Node.prototype.scrollIntoView = function () { this.ownerDocument.scrolled = this; };

/* The page of a title, as the other scripts of it make it. */
function setUp(name, { admin = false, facts = null } = {}) {
  const fixture = JSON.parse(JSON.stringify(FIXTURES.titles[name]));
  const document = makeDocument();
  const calls = { get: [], post: [], undo: [], ask: [], confirm: [], refreshed: 0, keep: [], remove: [], more: [] };
  const timers = [];
  let clock = 0;
  const window = {
    performance,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({}),
    location: { href: '' },
  };
  const context = vm.createContext({
    window, document,
    setTimeout: (fn, ms) => { timers.push({ fn, at: clock + (ms || 0) }); return timers[timers.length - 1]; },
    clearTimeout: (t) => { const i = timers.indexOf(t); if (i >= 0) timers.splice(i, 1); },
  });
  vm.runInContext(`Date.now = function () { return ${NOW}; };`, context);
  const run = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), context, { filename: file });
  Object.defineProperty(context, 'MM', { get: () => window.MM });
  run('core/dom.js');
  run('watch/core.js');
  // What Downloads says of what is on its way; the rest of it is the real one's.
  run('downloads/say.js');
  Object.assign(window.MM.downloads, {
    pill: (item) => ({ state: item.state, text: `${Math.floor(item.percent)}% · ${item.minutes} min left`, pct: item.percent, live: false, play: null }),
    why: (item) => item.why || 'It stopped',
    say: () => ({ when: 'Delayed', sub: 'An admin has to sort this one out.' }),
    facts: (item) => (item.told ? 'None taken.' : ''),
    outage: () => ({ title: 'Down', line: '' }),
    gb: (n) => `${Math.round(n / 1e9)} GB`,
  });
  run('title/words.js');
  run('title/seasons.js');
  run('title/episodes.js');

  const deferred = (list, entry) => {
    entry.promise = new Promise((resolve, reject) => { entry.resolve = resolve; entry.reject = reject; });
    list.push(entry);
    return entry.promise;
  };
  window.MM.api = {
    get: (url) => deferred(calls.get, { url }),
    post: (url, body) => deferred(calls.post, { url, body }),
    messageOf: (err, fallback) => (err && err.message) || fallback,
  };
  // The "Confirm it’s you" wrapper: it notes what it is asked for and sends at once.
  window.MM.reauth = { run: (send, words) => { calls.confirm.push(words.what); return send(); } };
  window.MM.title.go = { since: () => Promise.resolve({ arrived: 0, all: false }), cancelled: (name, came, again) => calls.undo.push(again) };
  window.MMWatch.admin = {
    keepShow: (...args) => { calls.keep.push(args.slice(0, 4)); return Promise.resolve({ ok: true }); },
    deleteSeasons: (...args) => { calls.remove.push(args.slice(0, 3)); return Promise.resolve({ ok: true }); },
  };
  const state = { ref: fixture.d.ref, d: fixture.d, now: fixture.now, facts };
  const host = document.body.appendChild(document.createElement('div'));
  window.MM.title.page = {
    ref: () => state.ref,
    data: () => state.d,
    now: () => state.now,
    facts: () => state.facts,
    admin,
    ask: (numbers) => deferred(calls.ask, { numbers: numbers && Array.from(numbers) }),
    refresh: () => { calls.refreshed += 1; },
  };
  window.MM.title.more = { open: (item) => calls.more.push(item) };

  const season = (n) => state.now.seasons.find((s) => s.number === n);
  const t = {
    document, window, host, calls, state, season,
    seasons: window.MM.title.seasons,
    draw: () => window.MM.title.seasons.draw(host),
    async settle() { await settle(); },
    /* Run what was put off for up to *ms*. */
    async wait(ms) {
      const until = clock + ms;
      for (;;) {
        const due = timers.filter((x) => x.at <= until).sort((a, b) => a.at - b.at)[0];
        if (!due) break;
        timers.splice(timers.indexOf(due), 1);
        clock = due.at;
        due.fn();
        await settle();
      }
      clock = until;
    },
    row: (n) => host.querySelector('#sl-' + n),
    head: (n) => host.querySelector('#sl-' + n).querySelector('.sl__open'),
    said: (n) => host.querySelector('#sl-' + n).querySelector('small').textContent,
    press: (n) => host.querySelector('#sl-' + n).querySelector('.tl-get'),
    click: (node) => click(document, node),
    key: (node, key) => fire(document, node, 'keydown', { key }),
    /* The row and words of what has the focus, or null where a browser would drop it to the page. */
    focused() {
      const n = document.activeElement;
      const takes = n.isConnected && !n.closest('[hidden]') && (n.tagName === 'BUTTON' || n.hasAttribute('tabindex'));
      if (!takes) return null;
      const li = n.closest('.sl__s');
      return [li && (li.id || 'run ' + li.getAttribute('data-run')), n.getAttribute('role') === 'switch' ? n.getAttribute('aria-label') : n.textContent];
    },
    type(value) {
      const input = host.querySelector('input');
      input.value = value;
      fire(document, input, 'input');
    },
    /* The episodes of an opened season, each by number and what is said of it. */
    episodes(n) {
      const list = host.querySelector('#sl-' + n).querySelector('.watch-episodes');
      return list && list.children.map((li) => {
        if (li.classList.contains('ep-miss')) {
          const tog = li.querySelector('.tog');
          return { n: Number(li.querySelector('.ep-miss__n').textContent), here: false, said: li.querySelector('small').textContent, on: tog ? tog.getAttribute('aria-checked') : null };
        }
        return { n: Number(li.querySelector('.watch-ep__num').textContent), here: true };
      });
    },
    async open(n, answer) {
      click(document, t.head(n));
      await settle();
      if (answer) {
        calls.get[calls.get.length - 1].resolve(JSON.parse(JSON.stringify(answer)));
        await settle();
      }
    },
  };
  t.draw();
  return t;
}

const held = (n) => ({ key: String(7000 + n), number: n, title: 'Part ' + n, href: '/watch/play/' + (7000 + n), watched: false, state: 'unwatched' });
const miss = (n, state = 'looking', wanted = true) => ({ number: n, title: 'Part ' + n, day: '2026-10-17', state, wanted });
const answer = (held_, missing) => ({ ok: true, key: '4403', watched: false, summary: '', year: 2026, episode_count: held_.length, episodes: held_, missing, words_pending: false });
const range = (a, b) => Array.from({ length: b - a + 1 }, (_, i) => a + i);
const FACTS = { engine: { quality: [], quality_page: null, seasons: [{ number: 3, wanted: true, id: '4403', keep: null }] } };

const scenarios = {
  /* Sixty seasons: how they fold, what a run opens to, and what a tile opens. */
  async fold() {
    const t = setUp('ttl_many');
    const rows = () => t.host.querySelector('.sl--all').children.map((li) => li.querySelector('b').textContent);
    const before = rows();
    const run = t.host.querySelector('[data-run]');
    const tilesShut = run.querySelectorAll('.sl-tile').length;
    t.click(run.querySelector('.sl__open'));
    const tiles = run.querySelectorAll('.sl-tile').map((b) => Number(b.textContent));
    t.click(run.querySelectorAll('.sl-tile')[1]);
    await t.settle();
    const under = run.querySelector('.sl--in').querySelector('b').textContent;
    const asked = t.calls.get.map((c) => c.url);
    t.key(run.querySelectorAll('.sl-tile')[1], 'ArrowRight');
    const focused = t.document.activeElement.textContent;
    // One of five waiting seasons arrives: two and two are left, too few to fold.
    Object.assign(t.season(26), { status: 'held', have: 8, part: null });
    t.draw();
    return { before, tilesShut, tiles, under, asked, focused, split: rows() };
  },

  /* A season an admin deleted, among those that were never here. */
  async foldRemoved() {
    const t = setUp('ttl_many');
    t.season(40).refusal = 'removed';
    t.draw();
    return t.host.querySelector('.sl--all').children.map((li) => li.querySelector('b').textContent).slice(4, 7);
  },

  /* A new `now` changes one season's words: nothing else is made anew, and the focus stays. */
  async redraw() {
    const t = setUp('ttl_mixed');
    const rows = () => t.host.querySelector('.sl--all').children.slice();
    const before = rows();
    t.head(3).focus();
    const focused = t.document.activeElement;
    const marks = () => rows().map((li) => li.querySelector('.gl'));
    const marksBefore = marks();
    t.season(4).part.percent = 80;
    t.season(4).part.minutes = 3;
    t.draw();
    const after = rows();
    return {
      sameRows: before.length === after.length && before.every((li, i) => li === after[i]),
      sameMarks: marks().every((m, i) => m === marksBefore[i]),
      focusKept: t.document.activeElement === focused,
      said: t.said(4),
    };
  },

  /* A press that is refused puts the row back and says why there; one the person turned down
     says nothing. Two seasons answer each for themselves. */
  async ask() {
    const t = setUp('ttl_mixed');
    t.click(t.press(1));
    t.click(t.press(1));
    t.click(t.press(15));
    const busy = [t.press(1).getAttribute('aria-busy'), t.press(15).getAttribute('aria-busy')];
    const sent = t.calls.ask.map((c) => c.numbers);
    const wasSaid = t.said(15);
    t.calls.ask[0].reject({ text: 'That is a lot of asking for one day.' });
    t.calls.ask[1].resolve({ cancelled: true });
    await t.settle();
    const refused = [t.said(1), t.said(15)];
    const back = [t.press(1).getAttribute('aria-busy'), t.press(15).getAttribute('aria-busy')];
    const offered = t.press(1).textContent;
    t.click(t.press(1));
    const again = { said: t.said(1), sent: t.calls.ask[2].numbers };
    // What trying again cannot help offers no press.
    t.calls.ask[2].reject({ text: 'It was removed by an admin.', final: true });
    await t.settle();
    return { busy, sent, wasSaid, refused, back, offered, again, final: [t.said(1), t.press(1)] };
  },

  /* A press that takes away what was pressed, accepted or refused, leaves the focus in the list. */
  async keepFocus() {
    const t = setUp('ttl_mixed');
    const press = async (button, seasons, answer) => {
      button.focus();
      t.click(button);
      seasons.forEach((s) => Object.assign(s, { status: 'asked', asked: true, askable: false, part: { state: 'searching', looking: true } }));
      const call = t.calls.ask[t.calls.ask.length - 1];
      if (answer) call.reject(answer);
      else call.resolve({ ok: true });
      await t.settle();
      return t.focused();
    };
    const accepted = await press(t.press(1), [t.season(1)]);
    const refused = await press(t.press(15), [], { text: 'No.' });
    const some = setUp('ttl_mixed');
    some.click(some.host.querySelector('.tl-rest'));
    some.host.querySelector('.tl-rest').focus();
    [some.season(1), some.season(15)].forEach((s) => Object.assign(s, { status: 'asked', asked: true, askable: false, part: { state: 'searching' } }));
    some.calls.ask[0].resolve({ ok: true });
    await some.settle();
    const many = setUp('ttl_many');
    const get = many.host.querySelector('[data-run="13"]').querySelector('.tl-get');
    get.focus();
    many.click(get);
    many.state.now.seasons.filter((s) => s.number >= 13 && s.number <= 22).forEach((s) => Object.assign(s, { status: 'asked', asked: true, askable: false, part: { state: 'searching' } }));
    many.calls.ask[0].resolve({ ok: true });
    await many.settle();
    return { accepted, refused, rest: some.focused(), run: many.focused() };
  },

  /* What a press asks to have confirmed, and a switch off whose dialog is turned down. */
  async switchOffTurnedDown() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([held(1)], [miss(2)]));
    const tog = () => t.row(3).querySelector('.ep-miss .tog');
    t.click(tog());
    t.calls.post[0].reject({ error: 'reauth_cancelled', message: 'Cancelled' });
    await t.settle();
    const turnedDown = { on: tog().getAttribute('aria-checked'), said: t.row(3).textContent.includes('Cancelled') };
    t.click(tog());
    t.calls.post[1].resolve({ ok: true });
    await t.settle();
    t.calls.undo[0]();
    await t.settle();
    return { turnedDown, confirm: t.calls.confirm, sent: t.calls.post.map((c) => c.body.wanted) };
  },

  /* A switch pressed off: its episodes say so at once, and Undo, which goes with its toast, leaves the focus on the switch. */
  async undo() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([held(1)], [miss(2), miss(3)]));
    const off = async (tog) => {
      t.click(tog);
      const said = t.episodes(3).filter((e) => !e.here).map((e) => e.said);
      t.calls.post[t.calls.post.length - 1].resolve({ ok: true });
      await t.settle();
      t.document.activeElement = t.document.body;
      t.calls.undo[t.calls.undo.length - 1]();
      await t.settle();
      t.calls.post[t.calls.post.length - 1].resolve({ ok: true });
      await t.settle();
      return { said, focused: t.focused() };
    };
    const season = await off(t.press(3));
    // How the season's own row stands before the server answers: some of it here, then none of it.
    const row = async (n) => {
      t.click(t.press(n));
      const said = t.said(n);
      t.calls.post[t.calls.post.length - 1].reject({ message: 'Busy.' });
      await t.settle();
      return said;
    };
    t.season(3).part = { state: 'searching', looking: true, told: null };
    t.season(3).coming = [];
    t.draw();
    const rows = [await row(3)];
    Object.assign(t.season(3), { have: 0, status: 'asked' });
    t.draw();
    rows.push(await row(3));
    // Being put in its place, it can no longer be stopped.
    t.season(3).part = { state: 'almost_ready', percent: 100 };
    t.draw();
    rows.push(t.press(3) && t.press(3).textContent);
    Object.assign(t.season(3), { have: 6, status: 'partly_held' });
    t.draw();
    const episode = await off(t.row(3).querySelector('.ep-miss .tog'));
    return { season, rows, episode };
  },

  /* A season switched off, its row shut again: how it stands once the server has answered, and once
     somebody asks for it again. */
  async letGo() {
    const facts = JSON.parse(JSON.stringify(FACTS));
    facts.engine.seasons = [{ number: 5, wanted: true, id: null, keep: null }];
    const t = setUp('ttl_mixed', { admin: true, facts });
    const row = () => [t.said(5), !!t.press(5)];
    await t.open(5, answer([], [miss(1), miss(2)]));
    t.click(t.press(5));
    t.calls.post[0].resolve({ ok: true });
    await t.settle();
    t.click(t.head(5));
    await t.wait(1000);
    const read = (wanted) => { t.state.facts = JSON.parse(JSON.stringify(facts)); t.state.facts.engine.seasons[0].wanted = wanted; t.draw(); };
    Object.assign(t.season(5), { status: 'not_asked', asked: false, askable: true, part: null, coming: [] });
    read(false);
    const off = row();
    Object.assign(t.season(5), { status: 'downloading', asked: true, askable: false, part: { state: 'downloading', percent: 40, minutes: 9 } });
    read(true);
    return { off, again: row() };
  },

  /* A press answered, and switched on again by somebody before it is read: what is read holds. */
  async readAgainst() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([held(1)], [miss(2)]));
    const on = () => t.press(3) && t.press(3).textContent;
    t.click(t.press(3));
    t.calls.post[0].resolve({ ok: true });
    await t.settle();
    const before = on();
    t.state.facts = JSON.parse(JSON.stringify(FACTS));
    t.draw();
    return [before, on()];
  },

  /* A season Plex lists and the downloader has no file of. */
  async heldByPlexAlone() {
    const t = setUp('ttl_mixed');
    Object.assign(t.season(2), { status: 'held', have: 0 });
    t.draw();
    const tag = t.head(2).tagName;
    await t.open(2, answer([held(1)], []));
    return { tag, episodes: t.episodes(2).length };
  },

  /* What a viewer may press while the download program is paused, and while downloads are out. */
  async viewerWaits() {
    const t = setUp('ttl_mixed');
    const presses = (outage) => { t.state.now.outage = outage; t.draw(); return [1, 10, 15].map((n) => !!t.press(n)); };
    return { waiting: presses('waiting'), out: presses('unavailable') };
  },

  /* The seasons of a show the library does not hold count their episodes, with their year. */
  async away() {
    const t = setUp('ttl_none_show');
    t.state.d.more_seasons[0].air_date = '2024-03-01';
    t.draw();
    return [t.said(1), t.said(2)];
  },

  /* What was open of one title is handed back as another is about to be drawn. */
  async openOfAnotherTitle() {
    const t = setUp('ttl_mixed');
    t.state.ref = 'another';
    t.seasons.comeBack({ ref: 'the-one-left', opened: { 3: true }, runsOpen: {}, picked: {}, episodes: {} });
    t.draw();
    return t.host.querySelectorAll('.sl__s').filter((li) => li.classList.contains('is-open')).map((li) => li.id);
  },

  /* An episode found by number in a season nothing of which is here. */
  async findAway() {
    const t = setUp('ttl_many');
    t.type('250');
    t.click(t.host.querySelector('.sl-found').querySelector('.sl__open'));
    await t.wait(300);
    t.calls.get[t.calls.get.length - 1].resolve(answer([], [miss(9, 'stopped'), miss(10, 'stopped')]));
    await t.settle();
    await t.wait(300);
    const row = t.row(13).querySelector('[data-k="m10"]');
    return {
      row: row && row.textContent,
      open: row && t.row(13).querySelector('.sl-fold').classList.contains('is-open'),
      scrolled: !!row && t.document.scrolled === row,
      focused: !!row && t.document.activeElement === row && row.hasAttribute('tabindex'),
      asked: t.calls.get.map((c) => c.url),
    };
  },

  /* "Get the other N" names its seasons; a whole show nobody follows yet names none. */
  async all() {
    const some = setUp('ttl_mixed');
    const rest = some.host.querySelector('.tl-rest');
    some.click(rest);
    const none = setUp('ttl_many');
    none.state.now.tracked = false;
    none.state.d.in_library = false;
    none.state.d.seasons.forEach((s) => { s.key = null; });
    none.state.now.seasons.forEach((s) => Object.assign(s, { status: 'not_asked', asked: false, askable: true, have: 0, part: null }));
    none.draw();
    const whole = none.host.querySelector('.tl-rest');
    const times = none.host.querySelectorAll('button').filter((b) => !b.hidden && b.textContent.startsWith('Get all 60')).length;
    none.click(whole);
    const half = setUp('ttl_mixed');
    Object.assign(half.season(15), { status: 'partly_held', have: 3 });
    half.draw();
    return {
      half: half.host.querySelector('.tl-rest').textContent,
      times,
      some: { words: rest.textContent, sent: some.calls.ask[0].numbers },
      none: { words: whole.textContent, sent: none.calls.ask[0].numbers },
    };
  },

  /* The same press where an admin deleted one of the seasons: of some here, then of none. */
  async allButDeleted() {
    const told = (t) => {
      const rest = t.host.querySelector('.tl-rest');
      const words = rest.textContent;
      t.click(rest);
      return { words, sent: t.calls.ask[0].numbers };
    };
    const some = setUp('ttl_mixed');
    some.state.now.seasons.push({ ...some.season(15), number: 16, refusal: 'removed' });
    some.state.d.more_seasons.push({ ...some.state.d.more_seasons[0], number: 16, name: 'Season 16' });
    some.draw();
    const none = setUp('ttl_many');
    none.state.d.in_library = false;
    none.state.d.seasons.forEach((s) => { s.key = null; });
    none.state.now.seasons.forEach((s) => Object.assign(s, { status: 'not_asked', asked: false, askable: true, have: 0, part: null }));
    none.season(60).refusal = 'removed';
    none.draw();
    const nobody = told(none);
    return { some: told(some), none: { words: nobody.words, first: nobody.sent[0], last: nobody.sent[nobody.sent.length - 1] } };
  },

  /* An opened season: held and missing episodes in order, and a viewer is given no switch. */
  async episodes() {
    const t = setUp('ttl_mixed');
    await t.open(3, answer([held(1), held(2), held(4)], [miss(3, 'stopped'), miss(5, 'later')]));
    const list = t.episodes(3);
    const asked = t.calls.get.map((c) => c.url);
    const dots = t.row(3).querySelector('.ep-more');
    t.click(dots);
    // An admin's page has the files.
    t.window.MM.title.manage = { file: (season, episode) => ({ sub: `file of ${season}/${episode}` }) };
    t.click(dots);
    t.click(t.head(3));
    await t.wait(1000);
    return { list, asked, more: t.calls.more.map((i) => [i.key, i.episode.number, i.file ? i.file.sub : null]), shut: t.episodes(3) };
  },

  /* Lost files: a viewer's press for one, twice over, then for all of them, refused and then back. */
  async lost() {
    const t = setUp('ttl_mixed');
    const toasts = [];
    t.window.UIFeedback = { toast: (message) => toasts.push(message) };
    const gone = (n) => ({ ...miss(n, 'lost'), again: true });
    await t.open(3, answer([held(1)], [gone(2), gone(3), miss(4, 'lost'), miss(5)]));
    const presses = () => t.row(3).querySelector('.sl__in').querySelectorAll('.tl-get').map((b) => [b.textContent, b.getAttribute('aria-label'), b.getAttribute('aria-disabled')]);
    const button = (i) => t.row(3).querySelector('.sl__in').querySelectorAll('.tl-get')[i];
    const line = t.row(3).querySelector('.st--lost').querySelector('p').textContent;
    const offered = presses();
    t.click(button(1));
    t.click(button(1));
    t.click(button(0));
    const busy = presses();
    const sent = t.calls.post.map((c) => [c.url, c.body]);
    t.calls.post[0].reject({ status: 409, message: 'The disk is away.' });
    await t.settle();
    const refused = t.said(3);
    t.calls.get[1].resolve(answer([held(1)], [gone(2), gone(3), miss(4, 'lost'), miss(5)]));
    await t.settle();
    t.click(button(0));
    const all = t.calls.post[1].body.episodes;
    t.calls.post[1].resolve({ ok: true, back: true, message: 'It is there again.' });
    await t.settle();
    const read = [t.calls.refreshed, t.calls.get.length];
    t.state.now.outage = 'unavailable';
    t.draw();
    return { line, offered, busy, sent, refused, all, toasts, read, cleared: t.said(3) !== refused, out: presses() };
  },

  /* Where the focus is once a press for a lost file took its own button away: of one, of all. */
  async lostFocus() {
    const t = setUp('ttl_mixed');
    t.window.UIFeedback = { toast() {} };
    const gone = (n) => ({ ...miss(n, 'lost'), again: true });
    await t.open(3, answer([held(1)], [gone(2), gone(3), gone(4)]));
    const press = async (sel, left) => {
      const button = t.row(3).querySelector(sel);
      button.focus();
      t.click(button);
      t.calls.post[t.calls.post.length - 1].resolve({ ok: true });
      await t.settle();
      t.calls.get[t.calls.get.length - 1].resolve(answer([held(1)], left));
      await t.settle();
      const at = t.document.activeElement;
      return { button: at.tagName === 'BUTTON' && !at.classList.contains('sl__open'), at: at.getAttribute('data-episode') || at.className, takes: at.tagName === 'BUTTON' || at.hasAttribute('tabindex') };
    };
    const one = await press('.ep-miss .tl-get', [miss(2), gone(3), gone(4)]);
    const all = await press('.st--lost .tl-get', [miss(2), miss(3), miss(4)]);
    return { one, all };
  },

  /* A press for a lost file refused, as it was stopped since: the page reads itself again. */
  async lostRefused() {
    const t = setUp('ttl_mixed');
    const gone = (n) => ({ ...miss(n, 'lost'), again: true });
    await t.open(3, answer([held(1)], [gone(2), gone(3)]));
    const row = () => t.row(3).querySelector('[data-episode="2"]');
    const button = row().querySelector('.tl-get');
    button.focus();
    t.click(button);
    t.calls.post[0].reject({ status: 409, message: 'It isn’t looked for any more.' });
    await t.settle();
    const refreshed = t.calls.refreshed;
    // What the page and the season then read.
    t.season(3).stopped = 1;
    t.draw();
    t.calls.get[t.calls.get.length - 1].resolve(answer([held(1)], [miss(2, 'stopped', false), gone(3)]));
    await t.settle();
    return { refreshed, said: t.said(3), button: !!row().querySelector('.tl-get'), focused: t.document.activeElement === row() };
  },

  /* Of episodes switched off, one that is here still says why it does not play. */
  async heldOff() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([], [{ ...miss(1, 'unset', false), why: 'Plex isn’t set up' }, miss(2, 'looking', false)]));
    return t.episodes(3).map((e) => e.said);
  },

  /* A long season comes 25 at a time, starting at the part that plays next. */
  async parts() {
    const t = setUp('ttl_mixed');
    t.state.d.play = { label: 'Play', href: '/watch/play/7060' };
    await t.open(3, answer(range(1, 100).map(held), []));
    const first = t.episodes(3).map((e) => e.n);
    const pills = t.row(3).querySelector('.ep-range').children.map((b) => b.textContent);
    t.click(t.row(3).querySelector('.ep-range').children[3]);
    return { first: [first[0], first[first.length - 1], first.length], pills, then: t.episodes(3).map((e) => e.n)[0] };
  },

  /* A switch turned off is sent at the press: an answer read meanwhile does not turn it on again,
     Undo asks for that very episode again, and a refusal turns it on with its reason in the row. */
  async switchOff() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([held(1)], [miss(2), miss(3)]));
    const on = () => t.episodes(3).filter((e) => !e.here).map((e) => e.on);
    const press = () => t.click(t.row(3).querySelector('.ep-miss .tog'));
    press();
    const pressed = { on: on(), said: t.episodes(3)[1].said, sent: t.calls.post.map((c) => [c.url, c.body]) };
    // Read before the switch was answered, it does not know of it.
    t.season(3).have = 7;
    t.draw();
    t.calls.get[t.calls.get.length - 1].resolve(answer([held(1)], [miss(2), miss(3)]));
    await t.settle();
    const stale = on();
    t.calls.post[0].reject({ message: 'The download program is busy.' });
    await t.settle();
    const refused = { on: on(), said: t.said(3) };
    press();
    t.calls.post[1].resolve({ ok: true });
    await t.settle();
    t.calls.undo[0]();
    await t.settle();
    return { pressed, stale, refused, undone: { on: on(), sent: t.calls.post[2].body } };
  },

  /* A season of which one episode alone was wanted: Undo asks for no more than that one. */
  async undoOfOne() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([held(1)], [miss(2), { ...miss(3), state: 'stopped', wanted: false }]));
    t.season(3).stopped = 1;
    t.click(t.press(3));
    t.calls.post[0].resolve({ ok: true });
    await t.settle();
    t.calls.undo[0]();
    await t.settle();
    return t.calls.post.map((c) => c.body);
  },

  /* On again before the off is answered: the on goes only after it. */
  async switchBack() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([held(1)], [miss(2)]));
    const tog = () => t.row(3).querySelector('.ep-miss .tog');
    t.click(tog());
    t.click(tog());
    await t.settle();
    const before = t.calls.post.length;
    t.calls.post[0].resolve({ ok: true });
    await t.settle();
    return { before, after: t.calls.post.map((c) => c.body), on: tog().getAttribute('aria-checked') };
  },

  /* A season one missing episode of which is wanted, and one of which has landed. */
  async oneWanted() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    Object.assign(t.season(3), { out: 10, stopped: 3, part: { state: 'searching', looking: true, told: null }, coming: [] });
    await t.open(3, answer([held(1)], [{ ...miss(2), state: 'landed' }, miss(3), { ...miss(4), state: 'stopped', wanted: false }]));
    const out = { row: t.said(3), press: t.press(3).textContent, episodes: t.episodes(3).filter((e) => !e.here) };
    t.click(t.press(3));
    return { ...out, sent: t.calls.post[0].body };
  },

  /* A season nobody has asked for, opened by a viewer: read only then. */
  async unasked() {
    const t = setUp('ttl_none_show');
    const before = t.calls.get.length;
    await t.open(1, { episodes: [], missing: [{ number: 1, title: 'Low Water', day: '2026-03-14', state: 'stopped' }] });
    const first = t.calls.get.length;
    // Asked for, what is said of each episode is read again.
    Object.assign(t.season(1), { asked: true, status: 'asked', askable: false, part: { state: 'searching', looking: true, told: null } });
    t.draw();
    const again = t.calls.get.length - first;
    Object.assign(t.season(1), { asked: false, status: 'not_asked', askable: true, part: null });
    t.draw();
    return { again, before, urls: [t.calls.get[0].url], episodes: t.episodes(1), band: t.row(1).querySelectorAll('.ttl__season-about').length, get: !!t.press(1) };
  },

  /* What an admin can do to a season. */
  async tools() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    t.season(3).part = null;
    await t.open(3, answer([held(1)], [miss(2)]));
    const buttons = () => t.row(3).querySelector('.st__acts').children.map((b) => b.textContent);
    const offered = buttons();
    const press = (label) => t.click(t.row(3).querySelector('.st__acts').children.find((b) => b.textContent === label));
    t.click(t.row(3).querySelector('.st__acts .ep-more'));
    press('Keep');
    press('Delete');
    t.state.facts = { engine: FACTS.engine, keep: { state: 'show_kept' } };
    t.draw();
    return { offered, more: t.calls.more, keep: t.calls.keep, remove: t.calls.remove, kept: buttons() };
  },

  /* A season's Delete says it is asking the server, then that it is sent, and takes one press meanwhile. */
  async deleteWaits() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    t.season(3).part = null;
    let tell, done, asked = 0;
    t.window.MMWatch.admin.deleteSeasons = (...args) => {
      asked += 1;
      tell = args[5];
      tell('asking');
      return new Promise((resolve) => { done = resolve; });
    };
    await t.open(3, answer([held(1)], [miss(2)]));
    const button = () => t.row(3).querySelector('.st__acts').children.find((b) => /Delet|Asking/.test(b.textContent));
    const look = () => [button().textContent, button().getAttribute('aria-busy')];
    t.click(button());
    const asking = look();
    t.click(button());
    tell(true);
    const sending = look();
    done({ ok: false });
    await t.settle();
    return { asking, sending, over: look(), asked };
  },

  /* The title is left while a season's Delete asks the server: opened again, it is pressed anew, and
     what the first press hears late changes nothing. Then another title is drawn. */
  async deleteLeft() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    t.season(3).part = null;
    const presses = [];
    let visit = 1, dropped = 0;
    t.window.MM.title.page.visit = () => visit;
    t.window.MMWatch.admin.deleteSeasons = (...args) => new Promise((done) => {
      presses.push({ done });
      args[5]('asking', () => { dropped += 1; });
    });
    await t.open(3, answer([held(1)], [miss(2)]));
    const button = () => t.row(3).querySelector('.st__acts').children.find((b) => /Delet|Asking/.test(b.textContent));
    t.click(button());
    visit = 2;
    t.host.textContent = '';
    t.draw();
    await t.settle();
    const back = button().textContent;
    t.click(button());
    presses[0].done({ ok: false });
    await t.settle();
    const out = { back, asked: presses.length, label: button().textContent, dropped };
    t.state.ref = 'show-99';
    t.draw();
    out.another = dropped;
    return out;
  },

  /* A number finds the season of that number and the episode of the whole show; a name asks the
     server, and an answer to what is no longer typed is dropped. */
  async find() {
    const t = setUp('ttl_many');
    const hits = () => t.host.querySelector('.sl-found').querySelectorAll('b').map((b) => b.textContent);
    t.type('20');
    const rest = t.host.querySelector('.tl-rest').hidden;
    const number = { rest, hits: hits(), under: t.host.querySelector('.sl-found').querySelectorAll('small').map((s) => s.textContent), list: t.host.querySelector('.sl--all').hidden };
    t.type('tide');
    const waiting = t.host.querySelector('.sl-found').textContent;
    await t.wait(300);
    t.type('lamp');
    await t.wait(300);
    const urls = t.calls.get.map((c) => c.url);
    t.calls.get[0].resolve({ items: [{ season: 2, episode: 3, title: 'The Long Tide' }] });
    await t.settle();
    const late = hits();
    t.calls.get[1].resolve({ items: [] });
    await t.settle();
    const nothing = t.host.querySelector('.sl-found').textContent;
    t.type('');
    return { number, waiting, urls, late, nothing, after: { hits: hits(), list: t.host.querySelector('.sl--all').hidden } };
  },

  /* Seasons and episodes that are not here, found: what a second Enter would press. */
  async jumpMissing() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    const at = () => { const a = t.document.activeElement; return [a.tagName, a.className.split(' ')[0]]; };
    t.seasons.open(15);
    await t.wait(1000);
    const season = at();
    const n = t.calls.ask.length;
    return { season, asked: n };
  },

  /* A found episode: its run unfolds, its season opens at its part, and it takes the focus. */
  async jump() {
    const t = setUp('ttl_many');
    t.type('100');
    t.click(t.host.querySelector('.sl-found').querySelector('.sl__open'));
    await t.settle();
    t.calls.get[t.calls.get.length - 1].resolve(answer(range(1, 20).map(held), []));
    await t.wait(1000);
    return {
      value: t.host.querySelector('input').value,
      url: t.calls.get[t.calls.get.length - 1].url,
      focused: t.document.activeElement.getAttribute('href'),
      scrolled: t.document.scrolled.getAttribute('data-k'),
    };
  },

  /* Another title: what was open or refused of the last one is gone, and late answers to it. */
  async another() {
    const t = setUp('ttl_mixed');
    await t.open(3);
    t.click(t.press(15));
    t.calls.ask[0].reject({ text: 'No.' });
    await t.settle();
    t.click(t.press(1));
    t.state.ref = 'show-99';
    t.draw();
    t.calls.ask[1].reject({ text: 'No.' });
    t.calls.get[0].resolve(answer([held(1)], []));
    await t.settle();
    return { open: t.head(3).getAttribute('aria-expanded'), said: [t.said(1), t.said(15)] };
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)), (err) => {
  process.stderr.write(String(err.stack || err));
  process.exit(1);
});
