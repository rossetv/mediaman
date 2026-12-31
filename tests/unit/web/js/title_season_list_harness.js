// Runs title/seasons.js and title/episodes.js, with the real words.js, watch/core.js and
// core/dom.js, against the fake DOM and stand-ins for the title's page, its sheet and the shared
// menu, on the made-up answers of title_fixtures.json, and prints one scenario's outcome as JSON.
// Usage: node title_season_list_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const { Node, makeDocument, click, fire, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const FIXTURES = JSON.parse(fs.readFileSync(path.join(__dirname, 'title_fixtures.json'), 'utf8'));
const NOW = Date.parse('2026-12-22T15:00:00+00:00');
const copy = (x) => JSON.parse(JSON.stringify(x));

Object.defineProperty(Node.prototype, 'hidden', {
  get() { return this.hasAttribute('hidden'); },
  set(v) { if (v) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); },
});
Object.defineProperty(Node.prototype, 'lastChild', { get() { return this.childNodes[this.childNodes.length - 1] || null; } });
Node.prototype.scrollIntoView = function () { this.ownerDocument.scrolled = this; };

/* The page of a title, as the other scripts of it make it. *only* keeps those seasons alone, and
   *change* alters the fixture before it is first drawn. */
function setUp(name, { admin = false, facts = null, only = null, change = null } = {}) {
  const fixture = copy(FIXTURES.titles[name]);
  if (only) {
    ['seasons', 'more_seasons'].forEach((k) => { fixture.d[k] = (fixture.d[k] || []).filter((s) => only.includes(s.number)); });
    fixture.now.seasons = fixture.now.seasons.filter((s) => only.includes(s.number));
  }
  if (change) change(fixture);
  const document = makeDocument();
  const calls = { get: [], post: [], undo: [], ask: [], confirm: [], refreshed: 0, keep: [], remove: [], more: [], langs: [], menu: null };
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
  window.MM.title.go = { since: () => Promise.resolve({ arrived: 0, all: false }), cancelled: (n, came, again) => calls.undo.push(again) };
  window.MMWatch.admin = {
    keepShow: (...args) => { calls.keep.push(args.slice(0, 4)); return Promise.resolve({ ok: true }); },
    deleteSeasons: (...args) => { calls.remove.push(args.slice(0, 3)); return Promise.resolve({ ok: true }); },
  };
  window.MMWatch.keep = { menu: (node, opts) => { calls.menu = { node, opts }; } };
  // The sheet, as far as the list of seasons uses it: it paints its view in place.
  let view = null;
  let pane = null;
  window.MM.title.sheet = {
    show(v) { this.close(); view = v; pane = document.body.appendChild(document.createElement('div')); v.paint(pane); },
    render() { if (view) view.paint(pane); },
    close() {
      if (!view) return;
      const gone = view;
      view = null;
      pane.remove();
      if (gone.closed) gone.closed();
    },
    top: () => view,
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
  window.MM.title.more = { open: (item) => calls.more.push(item), langs: (item) => calls.langs.push(item) };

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
    click: (node) => click(document, node),
    key: (node, key) => fire(document, node, 'keydown', { key }),
    /* The name of the season on show, from its button or, of one season alone, its name. */
    shown: () => (host.querySelector('.sa-pick') || host.querySelector('.sh__name')).textContent,
    /* What stands over the episodes, and its press. */
    said: () => { const n = host.querySelector('.sl-strip__t'); return n ? n.textContent : null; },
    press: () => host.querySelector('.sl-strip button'),
    facts: () => host.querySelector('.sh__facts').textContent,
    kept: () => { const n = host.querySelector('.kept'); return n && n.textContent; },
    pane: () => pane,
    openList() { click(document, host.querySelector('.sa-pick')); return pane; },
    row: (n) => pane.querySelector('[data-k="s' + n + '"]'),
    /* A row of the list: how it stands, what is said under it, and its press. */
    listed(n) {
      const li = t.row(n);
      const sw = li.querySelectorAll('.sw')[1];
      const get = li.querySelector('.tl-get');
      return { name: li.querySelector('b').textContent, stands: sw.hidden ? '' : sw.textContent,
        under: li.querySelectorAll('small')[0].textContent, rest: li.querySelectorAll('small')[1].textContent,
        press: get ? get.textContent : null };
    },
    /* The menu under "...", filled as it opens, and a press of one of its items. */
    menu() {
      if (!host.querySelector('.sa-more')) return null;
      calls.menu.opts.fill(host.querySelector('.sa-more'));
      return calls.menu.node.children.filter((n) => n.hasAttribute('data-sa')).map((n) => n.textContent);
    },
    choose(act) {
      t.menu();
      calls.menu.opts.choose(host.querySelector('.sa-more'), calls.menu.node.querySelector('[data-sa="' + act + '"]'));
    },
    /* What has the focus, or null where a browser would drop it to the page. */
    focused() {
      const n = document.activeElement;
      const takes = n.isConnected && !n.closest('[hidden]') && (n.tagName === 'BUTTON' || n.hasAttribute('tabindex'));
      if (!takes) return null;
      return [n.className.split(' ')[0], n.getAttribute('role') === 'switch' ? n.getAttribute('aria-label') : n.textContent];
    },
    type(value) {
      const input = pane.querySelector('input');
      input.value = value;
      fire(document, input, 'input');
    },
    /* The episodes on show, each by number and what is said of it. */
    episodes() {
      const list = host.querySelector('.watch-episodes');
      return list && list.children.map((li) => {
        if (li.classList.contains('ep-miss')) {
          const tog = li.querySelector('.tog');
          return { n: Number(li.querySelector('.ep-miss__n').textContent), here: false, said: li.querySelector('small').textContent, on: tog ? tog.getAttribute('aria-checked') : null };
        }
        return { n: Number(li.querySelector('.watch-ep__num').textContent), here: true };
      });
    },
    async open(n, answer) {
      window.MM.title.seasons.open(n);
      await settle();
      if (answer) {
        const call = calls.get.filter((c) => c.url.endsWith('/season/' + n)).pop();
        call.resolve(copy(answer));
        await settle();
      }
    },
  };
  t.draw();
  return t;
}

const held = (n, watched = false) => ({ key: String(7000 + n), number: n, title: 'Part ' + n, href: '/watch/play/' + (7000 + n), watched, state: 'unwatched' });
const miss = (n, state = 'looking', wanted = true) => ({ number: n, title: 'Part ' + n, day: '2026-10-17', state, wanted });
const answer = (held_, missing) => ({ ok: true, key: '4403', watched: false, summary: '', year: 2026, episode_count: held_.length, episodes: held_, missing, words_pending: false });
const range = (a, b) => Array.from({ length: b - a + 1 }, (_, i) => a + i);
const FACTS = { engine: { quality: [], quality_page: null, seasons: [{ number: 3, wanted: true, id: '4403', keep: null }] } };
/* A season of which the first *seen* episodes are watched. */
const seenTo = (count, seen) => answer(range(1, count).map((n) => held(n, n <= seen)), []);
const playing = (n) => (fixture) => { fixture.d.play = { label: 'Play', href: '/watch/play/' + (7000 + n) }; };

const scenarios = {
  /* Which season shows, and what its button says of how many there are. */
  async which() {
    const pick = (opts, name = 'ttl_mixed') => setUp(name, opts).shown();
    const selected = (n) => (f) => { f.d.seasons.concat(f.d.more_seasons).forEach((s) => { s.selected = s.number === n; }); };
    const stays = setUp('ttl_mixed');
    selected(3)({ d: stays.state.d });
    stays.draw();
    return {
      firstHere: pick({}),
      plays: pick({ change: selected(3) }),
      none: pick({}, 'ttl_none_show'),
      one: pick({ only: [2] }),
      oneList: setUp('ttl_mixed', { only: [2] }).host.querySelectorAll('.sa-pick').length,
      withSpecials: pick({ only: [2, 0] }),
      specials: pick({ only: [2, 0], change: selected(0) }),
      stays: stays.shown(),
    };
  },

  /* What the bar says of a season that has a name of its own. */
  async ownName() {
    const facts = (name, only = [2]) => setUp('ttl_mixed', { only, change: (f) => {
      f.d.seasons.concat(f.d.more_seasons).forEach((s) => { if (s.number === 2) { s.name = name; s.selected = true; } });
    } }).facts();
    return {
      own: facts('The Long Winter'),
      numbered: facts('Season 2 The Long Winter'),
      asTitle: facts(setUp('ttl_mixed').state.d.title),
      plain: facts('Season 2'),
      listed: facts('The Long Winter', [1, 2]),
    };
  },

  /* A season whose episodes came with the title's answer is read from them at once. */
  async seeded() {
    const run = (admin) => {
      const t = setUp('ttl_mixed', { admin, change: (f) => {
        f.d.seasons.forEach((s) => { s.selected = s.number === 2; });
        f.d.episodes = [held(1, true), held(2)];
      } });
      return { asked: t.calls.get.length, more: t.host.querySelectorAll('.sa-more').length, facts: t.facts() };
    };
    return { viewer: run(false), admin: run(true) };
  },

  /* A season partly here counts all its episodes in the bar, not only those read. */
  async partlyCount() {
    const t = setUp('ttl_mixed');
    await t.open(13, answer([held(1), held(2)], []));
    return t.facts();
  },

  /* The list's rows: every season, how each stands, and the foot. */
  async list() {
    const t = setUp('ttl_mixed');
    t.openList();
    const rows = Object.fromEntries([1, 2, 7, 10, 11, 12, 13].map((n) => [n, t.listed(n)]));
    const order = t.pane().querySelector('.sa-all').children.map((li) => li.getAttribute('data-k'));
    return { rows, order, foot: t.pane().querySelector('.sl-sum').textContent,
      current: t.row(2).querySelector('button').getAttribute('aria-current') };
  },

  /* A tick is for watched alone: not for a season that is only here, nor one partly here. */
  async ticks() {
    const none = setUp('ttl_mixed');
    none.openList();
    const before = none.pane().querySelectorAll('.sw--watched').length;
    const t = setUp('ttl_mixed', { change: (f) => { f.d.seasons.forEach((s) => { s.watched = true; }); } });
    t.openList();
    return { before, here: t.listed(2).stands, partly: !!t.row(3).querySelector('.pie'), ticks: [2, 3, 13].map((n) => t.row(n).querySelectorAll('.sw--watched').length) };
  },

  /* The season Play starts in is "Next up" in the list, and its partly here words go under it. */
  async nextUp() {
    const t = setUp('ttl_mixed', { change: (f) => { f.d.more_seasons.concat(f.d.seasons).forEach((s) => { s.selected = s.number === 13; }); } });
    t.openList();
    return t.listed(13);
  },

  /* What a viewer sees of an admin's facts, and what an admin sees, of a season kept and not. */
  async keptSeen() {
    const facts = { engine: { quality: [], quality_page: null, seasons: [
      { number: 2, wanted: true, id: '4402', keep: { label: 'Kept for 30 days' } },
      { number: 3, wanted: true, id: '4403', keep: null }] } };
    const run = async (admin, whole) => {
      const t = setUp('ttl_mixed', { admin, facts: whole ? { ...facts, keep: { state: 'show_kept' } } : facts });
      await t.open(2, answer([held(1)], []));
      const two = { kept: t.kept(), menu: t.menu() };
      t.openList();
      two.inList = t.row(2).querySelector('.sw').hidden;
      await t.open(3, answer([held(1)], []));
      return { two, three: { kept: t.kept(), menu: t.menu() } };
    };
    return { viewer: await run(false), admin: await run(true), whole: await run(true, true), viewerWhole: await run(false, true) };
  },

  /* What the menu's presses do. */
  async menuPresses() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([held(1)], [miss(2)]));
    t.choose('keep');
    t.choose('delete');
    t.choose('langs');
    return { keep: t.calls.keep, remove: t.calls.remove, langs: t.calls.langs };
  },

  /* A season's Delete says it is asking the server, then that it is sent, and takes one press meanwhile. */
  async deleteWaits() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    let tell, done, asked = 0;
    t.window.MMWatch.admin.deleteSeasons = (...args) => {
      asked += 1;
      tell = args[5];
      tell('asking');
      return new Promise((resolve) => { done = resolve; });
    };
    await t.open(3, answer([held(1)], [miss(2)]));
    const look = () => [t.menu().pop(), t.host.querySelector('.sa-more').getAttribute('aria-busy')];
    t.choose('delete');
    const asking = look();
    t.choose('delete');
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
    const presses = [];
    let visit = 1, dropped = 0;
    t.window.MM.title.page.visit = () => visit;
    t.window.MMWatch.admin.deleteSeasons = (...args) => new Promise((done) => {
      presses.push({ done });
      args[5]('asking', () => { dropped += 1; });
    });
    await t.open(3, answer([held(1)], [miss(2)]));
    t.choose('delete');
    visit = 2;
    t.host.textContent = '';
    t.draw();
    await t.settle();
    await t.open(3, answer([held(1)], [miss(2)]));
    const back = t.menu().pop();
    t.choose('delete');
    presses[0].done({ ok: false });
    await t.settle();
    const out = { back, asked: presses.length, label: t.menu().pop(), dropped };
    t.state.ref = 'show-99';
    t.draw();
    out.another = dropped;
    return out;
  },

  /* The watched run before Next up folds into one row, fixed while the season is on show. */
  async fold() {
    const t = setUp('ttl_mixed', { change: playing(5) });
    await t.open(3, seenTo(8, 4));
    const row = () => t.host.querySelector('.ep-fold');
    const seen = () => ({ row: row() && row().firstChild.textContent, open: row() && row().getAttribute('aria-expanded'), list: t.episodes().map((e) => e.n) });
    const shut = seen();
    t.click(row());
    const opened = seen();
    const reread = async (data) => {
      fire(t.document, t.document.body, 'mm:watch-marked', { detail: { refs: ['show-1234'] } });
      t.calls.get[t.calls.get.length - 1].resolve(copy(data));
      await t.settle();
    };
    await reread(seenTo(8, 5));
    const marked = seen();
    await reread(seenTo(8, 3));
    const unmarked = seen();
    await reread(seenTo(8, 1));
    const gone = seen();
    return { shut, opened, marked, unmarked, gone };
  },

  /* Which seasons fold: three or more, watched from the start, in the season with Next up. */
  async folds() {
    const run = async (next, seen, count = 8) => {
      const t = setUp('ttl_mixed', { change: playing(next) });
      await t.open(3, seenTo(count, seen));
      const row = t.host.querySelector('.ep-fold');
      return { row: row && row.firstChild.textContent, first: t.episodes()[0].n, pills: t.host.querySelectorAll('.ep-range .fpill').map((b) => b.textContent) };
    };
    return {
      three: await run(4, 3),
      two: await run(3, 2),
      gap: await run(7, 4),
      elsewhere: await run(99, 4),
      long: await run(35, 34, 40),
      longer: await run(5, 4, 100),
    };
  },

  /* Play and an episode's row each say where the player's Back leads, and need not agree. */
  async nextByPlace() {
    const from = (n, path) => '/watch/play/' + (7000 + n) + '?from=' + encodeURIComponent(path);
    const play = (n) => ({ label: 'Play', href: from(n, '/show/x') });
    const data = (seen) => answer(range(1, 8).map((n) => ({ ...held(n, n <= seen), href: from(n, '/show/x?season=3') })), []);
    const t = setUp('ttl_mixed', { change: (f) => { f.d.play = play(5); } });
    await t.open(3, data(4));
    const seen = () => {
      const row = t.host.querySelector('.ep-fold');
      const next = t.host.querySelector('.watch-ep--next');
      return { fold: row && row.firstChild.textContent, next: next && next.querySelector('.watch-ep__num').textContent };
    };
    const first = seen();
    fire(t.document, t.document.body, 'mm:watch-marked', { detail: { refs: ['show-1234'] } });
    t.calls.get[t.calls.get.length - 1].resolve(data(5));
    await t.settle();
    // The title's answer, read again, names the one after.
    t.state.d.play = play(6);
    t.draw();
    return { first, marked: seen().next };
  },

  /* Shown again, a season's run is shut; come back to, the title keeps it as it was left. */
  async foldKept() {
    const t = setUp('ttl_mixed', { change: playing(5) });
    await t.open(3, seenTo(8, 4));
    t.click(t.host.querySelector('.ep-fold'));
    const was = t.seasons.kept();
    t.state.ref = 'another';
    t.draw();
    t.state.ref = was.ref;
    t.seasons.comeBack(was);
    t.draw();
    const back = { season: t.shown(), open: t.host.querySelector('.ep-fold').getAttribute('aria-expanded') };
    await t.open(2);
    await t.open(3);
    return { back, again: t.host.querySelector('.ep-fold').getAttribute('aria-expanded') };
  },

  /* The seasons here before and after, never one that is not. */
  async steps() {
    const t = setUp('ttl_mixed');
    const steps = () => t.host.querySelectorAll('.sl-step__b').map((b) => b.textContent);
    const two = steps();
    await t.open(13);
    const thirteen = steps();
    t.click(t.host.querySelectorAll('.sl-step__b')[1]);
    return { two, thirteen, then: t.shown(), focused: t.focused()[0] };
  },

  /* A press that is refused is said over the episodes; one the person turned down says nothing. Two
     seasons answer each for themselves. */
  async ask() {
    const t = setUp('ttl_mixed');
    await t.open(1);
    const offered = t.press().textContent;
    t.click(t.press());
    t.click(t.press());
    const busy = t.press().getAttribute('aria-busy');
    await t.open(15);
    t.click(t.press());
    const sent = t.calls.ask.map((c) => c.numbers);
    t.calls.ask[0].reject({ text: 'That is a lot of asking for one day.' });
    t.calls.ask[1].resolve({ cancelled: true });
    await t.settle();
    const fifteen = [t.said(), t.press().getAttribute('aria-busy')];
    await t.open(1);
    const refused = [t.said(), t.press().textContent];
    t.click(t.press());
    const again = { said: t.said(), sent: t.calls.ask[2].numbers };
    // What trying again cannot help offers no press.
    t.calls.ask[2].reject({ text: 'It was removed by an admin.', final: true });
    await t.settle();
    return { offered, busy, sent, fifteen, refused, again, final: [t.said(), t.press()] };
  },

  /* A press that takes away what was pressed, accepted or refused, leaves the focus in the section
     or the list. */
  async keepFocus() {
    const t = setUp('ttl_mixed');
    const asked = (s) => Object.assign(s, { status: 'asked', asked: true, askable: false, part: { state: 'searching', looking: true } });
    const press = async (n, refusal) => {
      await t.open(n);
      const button = t.press();
      button.focus();
      t.click(button);
      if (!refusal) asked(t.season(n));
      const call = t.calls.ask[t.calls.ask.length - 1];
      if (refusal) call.reject(refusal);
      else call.resolve({ ok: true });
      await t.settle();
      return t.focused();
    };
    const accepted = await press(1);
    const refused = await press(15, { text: 'No.' });
    const some = setUp('ttl_mixed');
    some.openList();
    const rest = some.pane().querySelector('.tl-rest');
    rest.focus();
    some.click(rest);
    [some.season(1), some.season(15)].forEach(asked);
    some.calls.ask[0].resolve({ ok: true });
    await some.settle();
    return { accepted, refused, rest: some.focused() };
  },

  /* The words of the press for many seasons, and what it sends: the whole show only where nobody
     follows it yet and nothing of it is here. */
  async all() {
    const press = (t) => {
      t.openList();
      const rest = t.pane().querySelector('.tl-rest');
      const words = rest.textContent;
      t.click(rest);
      return { words, sent: t.calls.ask[0].numbers };
    };
    const some = press(setUp('ttl_mixed'));
    const nothing = (f) => {
      f.d.in_library = false;
      f.d.seasons.forEach((s) => { s.key = null; });
      f.now.seasons.forEach((s) => Object.assign(s, { status: 'not_asked', asked: false, askable: true, have: 0, part: null }));
    };
    const none = press(setUp('ttl_many', { change: (f) => { nothing(f); f.now.tracked = false; } }));
    const half = press(setUp('ttl_mixed', { change: (f) => { Object.assign(f.now.seasons.find((s) => s.number === 15), { status: 'partly_held', have: 3 }); } }));
    const deleted = press(setUp('ttl_many', { change: (f) => { nothing(f); f.now.seasons.find((s) => s.number === 60).refusal = 'removed'; } }));
    return { some, none, half: half.words, deleted: { words: deleted.words, first: deleted.sent[0], last: deleted.sent[deleted.sent.length - 1] } };
  },

  /* What a press asks to have confirmed, and a switch off whose dialog is turned down. */
  async switchOffTurnedDown() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([held(1)], [miss(2)]));
    const tog = () => t.host.querySelector('.ep-miss .tog');
    t.click(tog());
    t.calls.post[0].reject({ error: 'reauth_cancelled', message: 'Cancelled' });
    await t.settle();
    const turnedDown = { on: tog().getAttribute('aria-checked'), said: t.host.textContent.includes('Cancelled') };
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
      const said = t.episodes().filter((e) => !e.here).map((e) => e.said);
      t.calls.post[t.calls.post.length - 1].resolve({ ok: true });
      await t.settle();
      t.document.activeElement = t.document.body;
      t.calls.undo[t.calls.undo.length - 1]();
      await t.settle();
      t.calls.post[t.calls.post.length - 1].resolve({ ok: true });
      await t.settle();
      return { said, focused: t.focused() };
    };
    const season = await off(t.press());
    // How the season stands over its episodes before the server answers: some of it here, then none.
    const over = async () => {
      t.click(t.press());
      const said = t.said();
      t.calls.post[t.calls.post.length - 1].reject({ message: 'Busy.' });
      await t.settle();
      return said;
    };
    t.season(3).part = { state: 'searching', looking: true, told: null };
    t.season(3).coming = [];
    t.draw();
    const rows = [await over()];
    Object.assign(t.season(3), { have: 0, status: 'asked' });
    t.draw();
    rows.push(await over());
    // Being put in its place, it can no longer be stopped.
    t.season(3).part = { state: 'almost_ready', percent: 100 };
    t.draw();
    rows.push(t.press() && t.press().textContent);
    Object.assign(t.season(3), { have: 6, status: 'partly_held' });
    t.draw();
    const episode = await off(t.host.querySelector('.ep-miss .tog'));
    return { season, rows, episode };
  },

  /* A season switched off, another shown meanwhile: how it stands once the server has answered, and
     once somebody asks for it again. */
  async letGo() {
    const facts = copy(FACTS);
    facts.engine.seasons = [{ number: 5, wanted: true, id: null, keep: null }];
    const t = setUp('ttl_mixed', { admin: true, facts });
    await t.open(5, answer([], [miss(1), miss(2)]));
    t.click(t.press());
    t.calls.post[0].resolve({ ok: true });
    await t.settle();
    await t.open(2);
    const read = (wanted) => { t.state.facts = copy(facts); t.state.facts.engine.seasons[0].wanted = wanted; t.draw(); };
    Object.assign(t.season(5), { status: 'not_asked', asked: false, askable: true, part: null, coming: [] });
    read(false);
    await t.open(5);
    const off = [t.said(), !!t.press()];
    Object.assign(t.season(5), { status: 'downloading', asked: true, askable: false, part: { state: 'downloading', percent: 40, minutes: 9 } });
    read(true);
    return { off, again: t.said() };
  },

  /* A press answered, and switched on again by somebody before it is read: what is read holds. */
  async readAgainst() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([held(1)], [miss(2)]));
    const on = () => (t.press() ? t.press().textContent : null);
    t.click(t.press());
    t.calls.post[0].resolve({ ok: true });
    await t.settle();
    const before = on();
    t.state.facts = copy(FACTS);
    t.draw();
    return [before, on()];
  },

  /* A season Plex lists and the downloader has no file of. */
  async heldByPlexAlone() {
    const t = setUp('ttl_mixed', { change: (f) => { Object.assign(f.now.seasons.find((s) => s.number === 2), { status: 'held', have: 0 }); } });
    await t.open(2, answer([held(1)], []));
    return { season: t.shown(), episodes: t.episodes().length };
  },

  /* What a viewer may press while the download program is paused, and while downloads are out. */
  async viewerWaits() {
    const t = setUp('ttl_mixed');
    t.openList();
    const presses = (outage) => { t.state.now.outage = outage; t.draw(); return [1, 10, 15].map((n) => !!t.row(n).querySelector('.tl-get')); };
    return { waiting: presses('waiting'), out: presses('unavailable') };
  },

  /* The seasons of a show the library does not hold count their episodes, with their year. */
  async away() {
    const t = setUp('ttl_none_show', { change: (f) => { f.d.more_seasons[0].air_date = '2024-03-01'; } });
    t.openList();
    return [t.listed(1).under, t.listed(2).under];
  },

  /* What was open of one title is handed back as another is about to be drawn. */
  async openOfAnotherTitle() {
    const t = setUp('ttl_mixed');
    t.state.ref = 'another';
    t.seasons.comeBack({ ref: 'the-one-left', current: 13, episodes: {} });
    t.draw();
    return t.shown();
  },

  /* An episode found by number in a season nothing of which is here. */
  async findAway() {
    const t = setUp('ttl_many');
    t.openList();
    t.type('250');
    t.click(t.pane().querySelector('.sl-found .sr__go'));
    await t.wait(20);
    t.calls.get[t.calls.get.length - 1].resolve(answer([], [miss(9, 'stopped'), miss(10, 'stopped')]));
    await t.settle();
    await t.wait(1000);
    const row = t.host.querySelector('[data-k="m10"]');
    return {
      season: t.shown(),
      scrolled: !!row && t.document.scrolled === row,
      focused: !!row && t.document.activeElement === row && row.hasAttribute('tabindex'),
      asked: t.calls.get.map((c) => c.url),
    };
  },

  /* A found episode: the list closes, its season shows, and it takes the focus. */
  async jump() {
    const t = setUp('ttl_many');
    t.openList();
    t.type('100');
    t.click(t.pane().querySelector('.sl-found .sr__go'));
    await t.settle();
    t.calls.get[t.calls.get.length - 1].resolve(answer(range(1, 20).map((n) => held(n)), []));
    await t.wait(1000);
    return {
      closed: !t.window.MM.title.sheet.top(),
      url: t.calls.get[t.calls.get.length - 1].url,
      focused: t.document.activeElement.getAttribute('href'),
      scrolled: t.document.scrolled.getAttribute('data-k'),
    };
  },

  /* A found episode inside the folded run opens the fold. */
  async jumpFolded() {
    const t = setUp('ttl_mixed', { change: playing(5) });
    await t.open(3, seenTo(8, 4));
    await t.open(2);
    t.openList();
    t.type('tide');
    await t.wait(300);
    t.calls.get[t.calls.get.length - 1].resolve({ items: [{ season: 3, episode: 2, title: 'The Long Tide' }] });
    await t.settle();
    t.click(t.pane().querySelector('.sl-found .sr__go'));
    await t.wait(1000);
    return { season: t.shown(), list: t.episodes().map((e) => e.n), focused: t.document.activeElement.getAttribute('href') };
  },

  /* A number finds the season of that number and the episode of the whole show; a name asks the
     server, and an answer to what is no longer typed is dropped. */
  async find() {
    const t = setUp('ttl_many');
    t.openList();
    const found = () => t.pane().querySelector('.sl-found');
    const hits = () => found().querySelectorAll('b').map((b) => b.textContent);
    const hidden = () => t.pane().querySelector('.sa-all').hidden;
    t.type('20');
    const number = { hits: hits(), under: found().querySelectorAll('small').map((s) => s.textContent), list: hidden() };
    const from = t.calls.get.length;
    t.type('tide');
    const waiting = found().textContent;
    await t.wait(300);
    t.type('lamp');
    await t.wait(300);
    const urls = t.calls.get.slice(from).map((c) => c.url);
    t.calls.get[from].resolve({ items: [{ season: 2, episode: 3, title: 'The Long Tide' }] });
    await t.settle();
    const late = hits();
    t.calls.get[from + 1].resolve({ items: [] });
    await t.settle();
    const nothing = found().textContent;
    t.type('');
    return { number, waiting, urls, late, nothing, after: { hits: hits(), list: hidden() } };
  },

  /* A season nothing of which is here, gone to: what a second Enter would press. */
  async jumpMissing() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(15);
    await t.wait(1000);
    return { focused: t.focused()[0], asked: t.calls.ask.length };
  },

  /* An episode's "..." carries the file for an admin. */
  async episodes() {
    const t = setUp('ttl_mixed');
    const from = t.calls.get.length;
    await t.open(3, answer([held(1), held(2), held(4)], [miss(3, 'stopped'), miss(5, 'later')]));
    const list = t.episodes();
    const asked = t.calls.get.slice(from).map((c) => c.url);
    const dots = t.host.querySelector('.watch-episodes .ep-more');
    t.click(dots);
    // An admin's page has the files.
    t.window.MM.title.manage = { file: (season, episode) => ({ sub: `file of ${season}/${episode}` }) };
    t.click(dots);
    return { list, asked, more: t.calls.more.map((i) => [i.key, i.episode.number, i.file ? i.file.sub : null]) };
  },

  /* The menu's languages stand for all the season's episodes here. */
  async languages() {
    const t = setUp('ttl_mixed', { admin: true });
    await t.open(3, answer([held(1), held(2)], []));
    t.choose('langs');
    const [item] = t.calls.langs;
    return { season: item.season, key: item.key, episode: item.episode.number };
  },

  /* Lost files: a viewer's press for one, twice over, then for all of them, refused and then back. */
  async lost() {
    const t = setUp('ttl_mixed');
    const toasts = [];
    t.window.UIFeedback = { toast: (message) => toasts.push(message) };
    const gone = (n) => ({ ...miss(n, 'lost'), again: true });
    await t.open(3, answer([held(1)], [gone(2), gone(3), miss(4, 'lost'), miss(5)]));
    const buttons = () => t.host.querySelector('.sl__in').querySelectorAll('.tl-get').filter((b) => !b.closest('.sl-strip'));
    const presses = () => buttons().map((b) => [b.textContent, b.getAttribute('aria-label'), b.getAttribute('aria-disabled')]);
    const line = t.host.querySelector('.st--lost').querySelector('p').textContent;
    const offered = presses();
    t.click(buttons()[1]);
    t.click(buttons()[1]);
    t.click(buttons()[0]);
    const busy = presses();
    const sent = t.calls.post.map((c) => [c.url, c.body]);
    const from = t.calls.get.length;
    t.calls.post[0].reject({ status: 409, message: 'The disk is away.' });
    await t.settle();
    const refused = t.said();
    t.calls.get[from].resolve(answer([held(1)], [gone(2), gone(3), miss(4, 'lost'), miss(5)]));
    await t.settle();
    t.click(buttons()[0]);
    const all = t.calls.post[1].body.episodes;
    t.calls.post[1].resolve({ ok: true, back: true, message: 'It is there again.' });
    await t.settle();
    const read = [t.calls.refreshed, t.calls.get.length - from];
    t.state.now.outage = 'unavailable';
    t.draw();
    return { line, offered, busy, sent, refused, all, toasts, read, cleared: t.said() !== refused, out: presses() };
  },

  /* Where the focus is once a press for a lost file took its own button away: of one, of all. */
  async lostFocus() {
    const t = setUp('ttl_mixed');
    t.window.UIFeedback = { toast() {} };
    const gone = (n) => ({ ...miss(n, 'lost'), again: true });
    await t.open(3, answer([held(1)], [gone(2), gone(3), gone(4)]));
    const press = async (sel, left) => {
      const button = t.host.querySelector(sel);
      button.focus();
      t.click(button);
      t.calls.post[t.calls.post.length - 1].resolve({ ok: true });
      await t.settle();
      t.calls.get[t.calls.get.length - 1].resolve(answer([held(1)], left));
      await t.settle();
      const at = t.document.activeElement;
      return { button: at.tagName === 'BUTTON' && !at.classList.contains('sa-pick'), at: at.getAttribute('data-episode') || at.className, takes: at.tagName === 'BUTTON' || at.hasAttribute('tabindex') };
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
    const row = () => t.host.querySelector('[data-episode="2"]');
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
    return { refreshed, said: t.said(), button: !!row().querySelector('.tl-get'), focused: t.document.activeElement === row() };
  },

  /* Of episodes switched off, one that is here still says why it does not play. */
  async heldOff() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([], [{ ...miss(1, 'unset', false), why: 'Plex isn’t set up' }, miss(2, 'looking', false)]));
    return t.episodes().map((e) => e.said);
  },

  /* A long season comes 25 at a time, starting at the part that plays next. */
  async parts() {
    const t = setUp('ttl_mixed', { change: playing(60) });
    await t.open(3, answer(range(1, 100).map((n) => held(n)), []));
    const first = t.episodes().map((e) => e.n);
    const pills = t.host.querySelector('.ep-range').children.map((b) => b.textContent);
    t.click(t.host.querySelector('.ep-range').children[3]);
    return { first: [first[0], first[first.length - 1], first.length], pills, then: t.episodes()[0].n };
  },

  /* A switch turned off is sent at the press: an answer read meanwhile does not turn it on again,
     Undo asks for that very episode again, and a refusal turns it on with its reason said. */
  async switchOff() {
    const t = setUp('ttl_mixed', { admin: true, facts: FACTS });
    await t.open(3, answer([held(1)], [miss(2), miss(3)]));
    const on = () => t.episodes().filter((e) => !e.here).map((e) => e.on);
    const press = () => t.click(t.host.querySelector('.ep-miss .tog'));
    press();
    const pressed = { on: on(), said: t.episodes()[1].said, sent: t.calls.post.map((c) => [c.url, c.body]) };
    // Read before the switch was answered, it does not know of it.
    t.season(3).have = 7;
    t.draw();
    t.calls.get[t.calls.get.length - 1].resolve(answer([held(1)], [miss(2), miss(3)]));
    await t.settle();
    const stale = on();
    t.calls.post[0].reject({ message: 'The download program is busy.' });
    await t.settle();
    const refused = { on: on(), said: t.said() };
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
    t.click(t.press());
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
    const tog = () => t.host.querySelector('.ep-miss .tog');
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
    const out = { over: t.said(), press: t.press().textContent, episodes: t.episodes().filter((e) => !e.here) };
    t.click(t.press());
    return { ...out, sent: t.calls.post[0].body };
  },

  /* A season nobody has asked for, shown to a viewer. */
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
    return { again, before, urls: [t.calls.get[0].url], episodes: t.episodes(), over: t.said(), get: t.press() && t.press().textContent };
  },

  /* Another title: what was refused of the last one is gone, its list, and late answers to it. */
  async another() {
    const t = setUp('ttl_mixed');
    await t.open(15);
    t.click(t.press());
    t.calls.ask[0].reject({ text: 'No.' });
    await t.settle();
    await t.open(1);
    t.click(t.press());
    t.openList();
    t.state.ref = 'show-99';
    t.draw();
    const closed = !t.window.MM.title.sheet.top();
    t.calls.ask[1].reject({ text: 'No.' });
    await t.settle();
    const shown = t.shown();
    await t.open(15);
    const fifteen = t.said();
    await t.open(1);
    return { closed, shown, said: [fifteen, t.said()] };
  },
};

/* A season whose episodes can't be played just now: its bar, its episodes and its press. */
scenarios.awaySeason = async () => {
  const again = { url: '/api/watch/title/tmdb-tv-601/again', body: { season: 1, episodes: [1, 2] } };
  const sent = [];
  const t = setUp('ttl_here_show', {
    change: (f) => {
      f.d.seasons[0].selected = true;
      f.d.episodes = [held(1), held(2)];
      Object.assign(f.now.seasons[0], { have: 2, out: 2, all: 2, away: [1, 2], again });
    },
  });
  t.window.MM.title.go.again = (page, what) => new Promise((resolve, reject) => sent.push({ what, resolve, reject }));
  const press = () => t.host.querySelector('.sa-anew');
  const out = {
    facts: t.facts(),
    label: press().getAttribute('aria-label'),
    strip: t.said(),
    first: t.host.querySelector('.sh__acts').children[0] === press(),
    links: t.host.querySelectorAll('.watch-ep').map((a) => a.getAttribute('href')),
    listed: (t.openList(), t.listed(1)),
  };
  t.click(press());
  out.busy = press().getAttribute('aria-busy');
  sent[0].reject({ text: 'No room.', final: false });
  await t.settle();
  out.refused = t.said();
  t.click(t.press());
  out.sent = sent.map((c) => c.what);
  return out;
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)), (err) => {
  process.stderr.write(String(err.stack || err));
  process.exit(1);
});
