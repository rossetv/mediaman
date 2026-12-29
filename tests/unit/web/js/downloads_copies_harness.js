// Runs the real downloads/copies.js against the fake DOM, with made-up answers for the two copies
// calls, and prints one scenario's outcome as JSON. Usage: node downloads_copies_harness.js <scenario>
'use strict';
process.env.TZ = 'UTC';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, click, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const NOW = Date.UTC(2026, 2, 5, 18);

class Clocked extends Date {
  constructor(...a) { if (a.length) super(...a); else super(NOW); }
  static now() { return NOW; }
}

const why = (code, text) => ({ code, text });
const why3 = (code, text, short) => ({ code, text, short });
const BIG = why3('size', 'larger than the maximum size', 'Too large');
const FOREIGN = why3('language', 'not in English', 'Wrong language');
const BROKEN = why3('failed_before', 'a download of it failed before', 'Failed before');
const copy = (n, over) => ({ id: 'c' + n, release: 'Copper.Orchard.2016.1080p.WEB-DL-GROUP' + n, picture: '1080p', source: 'web download',
  dolby_vision: false, size_bytes: 6871947674, age_days: 1210, languages: ['English'], indexer: 'Harbor', pack: false, episodes: [],
  ref: null, fits: true, why_not: [], waits_for_room: false, can_choose: true, ...over });
const not = (n, reasons, over) => copy(n, { fits: false, why_not: reasons, ...over });
const found = (copies, over) => ({ ok: true, season: null, episode: null, next_look: null, coming: [], unheard: [], left_out: 0, copies, ...over });
const film = { key: 'movie-7:better', kind: 'film', title: 'Copper Orchard', state: 'looking', copies: true };

class APIError extends Error {
  constructor(error, message, status, data) { super(message); Object.assign(this, { error, status, data: data || { message } }); }
}

function page() {
  const doc = makeDocument();
  const sent = { got: [], posted: [], chosen: [], backs: 0, toasts: [] };
  const server = { get: () => found([copy(1)]), post: () => ({ chosen: {}, items: [] }) };
  const win = {
    performance: { now: () => NOW }, addEventListener() {}, AbortController,
    setTimeout: (fn, ms) => { const t = setTimeout(fn, ms > 100 ? ms : 0); t.unref(); return t; }, clearTimeout,
    matchMedia: () => ({ matches: false }),
  };
  win.MM = { api: {
    get: async (url, options) => { sent.got.push({ url, keepalive: options.keepalive, signal: options.signal }); return server.get(); },
    post: async (url, body) => { sent.posted.push([url, JSON.parse(JSON.stringify(body))]); return server.post(); },
    messageOf: (err, fallback) => err.message || fallback,
  } };
  win.UIFeedback = { error: (m) => sent.toasts.push(m) };
  const ctx = vm.createContext({ window: win, document: doc, Date: Clocked, console, MM: win.MM });
  require('./fake_reach')(ctx);
  ['core/dom.js', 'downloads/say.js', 'downloads/copies.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  const box = doc.body.appendChild(doc.createElement('div'));
  const host = { box, back: () => { sent.backs += 1; }, wide() {}, chosen: (a) => sent.chosen.push(a) };
  const pane = win.MM.downloads.copies;
  const all = (s) => box.querySelectorAll(s);
  const words = (s) => all(s).map((n) => n.textContent);
  const byWords = (s, start) => all(s).filter((n) => n.textContent.startsWith(start))[0];
  const press = async (node) => { click(doc, node); await settle(); };
  return { doc, box, sent, server, pane, host, all, words, press, byWords,
    async open(row = film) { pane.open(row, host); await settle(); } };
}

const scenarios = {
  async looks() {
    const p = page();
    await p.open({ ...film, copies: false });
    const member = p.sent.got.length;
    await p.open({ key: 'tv-9', kind: 'show', title: 'Small Hours', season: 2, episode: 5, copies: true });
    let answer;
    p.server.get = () => new Promise((resolve) => { answer = resolve; });
    await p.open();
    const waiting = p.words('.cp-sum');
    p.pane.close();
    answer(found([copy(1)]));
    await settle();
    return { member, got: p.sent.got.map((g) => [g.url, g.keepalive]), waiting, dropped: p.sent.got[1].signal.aborted, drawn: p.all('.cp').length };
  },

  async list() {
    const p = page();
    const name = 'Copper.Orchard.2016.<img src=x>.' + 'x'.repeat(300);
    p.server.get = () => found([
      copy(1), copy(2, { ref: 'movie-7', pack: true }),
      not(3, [BIG], { release: name }), not(4, [BIG]), not(5, [BIG]), not(6, [BIG]), not(7, [BIG, FOREIGN]),
      not(8, [FOREIGN], { picture: '720p' }),
      not(9, [BROKEN], { can_choose: false }),
    ], { left_out: 3, unheard: [{ name: 'Beacon', why: 'no_answer' }] });
    await p.open();
    const ids = () => p.all('.cp').map((li) => li.getAttribute('data-id'));
    const best = (at) => at.all('.cp-best').filter((n) => !n.hidden).map((n) => n.textContent);
    const busy = page();
    busy.server.get = () => found([copy(1)], { coming: [{ ref: 'movie-1' }] });
    await busy.open();
    const none = page();
    none.server.get = () => found([not(1, [BIG])]);
    await none.open();
    const out = { best: best(p), bestElsewhere: [best(busy), best(none)], sum: p.words('.cp-sum'), notes: p.words('.cp-note'), pills: p.words('.fpill'), all: ids(),
      full: p.words('.cp__full')[2], elements: p.all('img').length,
      onWay: { get: !!p.all('.cp')[1].querySelector('.cp__get'), words: p.all('.cp')[1].querySelector('.cp__now').textContent } };
    await p.press(p.byWords('.fpill', 'Wrong language'));
    out.filtered = ids();
    await p.press(p.byWords('.fpill', 'All'));
    await p.press(p.all('.cp-dead')[0]);
    const dead = p.all('.cp').filter((li) => li.getAttribute('data-id') === 'c9')[0];
    out.dead = { button: !!dead.querySelector('.cp__get'), why: dead.querySelector('.cp__why').textContent };
    return out;
  },

  // Where no copy can be chosen, and where some can.
  async never() {
    const of = async (copies) => {
      const p = page();
      p.server.get = () => found(copies);
      await p.open();
      const ids = () => p.all('.cp').map((li) => li.getAttribute('data-id'));
      const out = { sum: p.words('.cp-sum')[0], shown: ids(), more: p.words('.cp-dead') };
      const pill = p.byWords('.fpill', 'Failed before');
      if (pill) { out.pills = p.words('.fpill'); await p.press(pill); out.filtered = ids(); }
      return out;
    };
    const dead = (n, reasons) => not(n, reasons || [BROKEN], { can_choose: false });
    const many = [1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => dead(n, n > 7 ? [BROKEN] : [BIG]));
    return { one: await of([dead(1)]), three: await of([dead(1), dead(2), dead(3)]), many: await of(many),
      mixed: await of([not(1, [BIG]), dead(2)]) };
  },

  // "Search again" beside the sum, and a list whose copy turned out to be gone.
  async again() {
    const p = page();
    const row = { key: 'tv-9', kind: 'show', title: 'Small Hours', season: null, seasons: [1, 2], copies: true, eps: [] };
    const got = () => p.sent.got.splice(0).map((g) => g.url.split('?')[1]);
    await p.open(row);
    const out = { opened: got() };
    p.server.get = () => found([copy(1), copy(2)]);
    await p.press(p.all('.cp-again')[0]);
    out.pressed = { got: got(), sum: p.words('.cp-sum'), focus: p.doc.activeElement.className };
    p.pane.close();
    await p.open(row);
    out.reopened = got();
    await p.press(p.byWords('.cp-seasons .fpill', 'Season 2'));
    await p.press(p.byWords('.cp-seasons .fpill', 'Season 1'));
    got();
    p.server.post = () => { throw new APIError('gone', 'Said of gone.', 409); };
    await p.press(p.all('.cp__get')[0]);
    await p.press(p.byWords('.cp-seasons .fpill', 'Season 2'));
    out.gone = got();
    p.server.get = () => found([]);
    await p.press(p.all('.cp-again')[0]);
    got();
    await p.press(p.all('.cp-none .btn')[0]);
    out.empty = got();
    return out;
  },

  // A season pack that would bring nothing.
  async nothingNew() {
    const p = page();
    const reason = why3('nothing_new', 'it holds nothing that is missing, and is no better than what is here', 'Nothing new');
    p.server.get = () => found([copy(1), not(2, [reason], { pack: true, can_choose: false })]);
    await p.open();
    const first = p.all('.cp').length;
    await p.press(p.all('.cp-dead')[0]);
    const pack = p.all('.cp').filter((li) => li.getAttribute('data-id') === 'c2')[0];
    return { first, never: pack.classList.contains('is-never'), why: pack.querySelector('.cp__why').textContent,
      button: !!pack.querySelector('.cp__get') };
  },

  // Two codes the home tells apart, two it words alike, and a reason with no short word.
  async labels() {
    const p = page();
    const small = why3('too_small', 'smaller than the minimum size', 'Too small');
    p.server.get = () => found([
      not(1, [BIG]), not(2, [BIG]), not(3, [BIG]), not(4, [small]), not(5, [small]),
      not(6, [why3('no_space', 'not enough free space', 'No room')]), not(7, [why3('no_room', 'no room can be made for it', 'No room')]),
      not(8, [why3(null, 'it is something new', '')]), copy(9),
    ]);
    await p.open();
    const pills = p.words('.fpill');
    await p.press(p.byWords('.fpill', 'Something new'));
    const unnamed = p.all('.cp').map((li) => li.getAttribute('data-id'));
    await p.press(p.byWords('.fpill', 'No room'));
    return { pills, unnamed, room: p.all('.cp').map((li) => li.getAttribute('data-id')) };
  },

  // What is on its way, and what waits for room.
  async coming() {
    const p = page();
    p.server.get = () => found([copy(1, { ref: 'a' }), copy(2, { ref: 'b', waits_for_room: true })], {
      coming: [{ release: 'x', ref: 'a', waits_for_room: false }, { release: 'y', ref: 'b', waits_for_room: true }],
    });
    await p.open();
    return p.words('.cp__now');
  },

  // A show waited for in several seasons: a button for each, and what was found is kept.
  async seasons() {
    const p = page();
    p.server.get = () => found([copy(p.sent.got.length)]);
    await p.open({ key: 'tv-9', kind: 'show', title: 'Small Hours', season: null, seasons: [0, 1, 2], copies: true,
      eps: [{ season: 0, n: 1, state: 'there' }, { season: 1, n: 3, state: 'missing' }, { season: 2, n: 1, state: 'missing' }, { season: 2, n: 2, state: 'missing' }] });
    const shows = () => ({
      on: p.all('.cp-seasons .fpill').filter((b) => b.getAttribute('aria-pressed') === 'true').map((b) => b.textContent),
      copy: p.all('.cp').map((li) => li.getAttribute('data-id')), head: p.all('.cp-head p').filter((n) => n.className !== 'cp-best').map((n) => n.textContent).filter(Boolean),
    });
    const out = { buttons: p.words('.cp-seasons .fpill'), first: shows() };
    await p.press(p.byWords('.cp-seasons .fpill', 'Season 2'));
    out.next = shows();
    await p.press(p.byWords('.cp-seasons .fpill', 'Season 1'));
    out.back = shows();
    out.got = p.sent.got.map((g) => g.url.split('?')[1]);
    await p.open({ key: 'tv-9', kind: 'show', title: 'Small Hours', season: 1, seasons: [1], copies: true });
    out.one = p.all('.cp-seasons').length;
    return out;
  },

  // Left for another season while it was still looking, it is not asked again on the way back.
  async stillLooking() {
    const p = page();
    const answers = [];
    p.server.get = () => new Promise((resolve) => { answers.push(resolve); });
    await p.open({ key: 'tv-9', kind: 'show', title: 'Small Hours', season: null, seasons: [1, 2], copies: true, eps: [] });
    await p.press(p.byWords('.cp-seasons .fpill', 'Season 2'));
    await p.press(p.byWords('.cp-seasons .fpill', 'Season 1'));
    answers[1](found([copy(2)]));
    await settle();
    const early = p.all('.cp').length;
    answers[0](found([copy(1)]));
    await settle();
    return { sent: p.sent.got.length, early, copy: p.all('.cp').map((li) => li.getAttribute('data-id')) };
  },

  // What the server says a copy brings and replaces, said above its press. Season 1: episode 1
  // is here, 2 to 6 are missing.
  async takes() {
    const eps = [1, 2, 3, 4, 5, 6].map((n) => ({ season: 1, n, state: n === 1 ? 'there' : 'missing' }));
    const of = (numbers) => numbers.map((n) => ({ season: 1, number: n }));
    const say = async (row, answer, over) => {
      const p = page();
      p.server.get = () => found([copy(1, over)], answer);
      await p.open(row);
      return p.words('.cp__does').filter((words) => /^It (also )?(replaces|brings)/.test(words));
    };
    const show = (takes, replaces, over) => say({ key: 'tv-9', kind: 'show', title: 'Small Hours', season: 1, seasons: [1], copies: true, eps },
      { kind: 'show', season: 1 }, { pack: true, takes: of(takes), replaces: of(replaces), ...over });
    const film_ = (replaces) => say(film, { kind: 'film' }, { takes: [], replaces });
    return {
      oneAndMore: await show([1, 2, 3, 4, 5, 6], [1]),
      allButNew: await show([2, 3, 4, 5, 6], []),
      some: await show([1, 2, 3], [1]),
      apart: await show([2, 4], []),
      twoAndMore: await show([1, 2, 3, 4, 5, 6, 7], [1, 7]),
      onlyOne: await show([1], [1], { pack: false }),
      onlySeveral: await show([1, 2, 3, 4, 5, 6, 7], [1, 2, 3, 4, 5, 6, 7]),
      coming: await show([], [], { ref: 'x' }),
      cannot: await show([1, 2], [1], { fits: false, can_choose: false }),
      filmHere: await film_(true),
      filmNot: await film_(false),
    };
  },

  async choose() {
    const p = page();
    p.server.get = () => found([copy(1)], { season: 2, episode: 5 });
    await p.open({ key: 'tv-9', kind: 'show', title: 'Small Hours', season: 2, episode: 5, copies: true });
    await p.press(p.all('.cp__row')[0]);
    const opened = { posted: p.sent.posted.length, expanded: p.all('.cp__row')[0].getAttribute('aria-expanded') };
    let answer;
    p.server.post = () => new Promise((resolve) => { answer = resolve; });
    await p.press(p.all('.cp__get')[0]);
    await p.press(p.all('.cp__get')[0]);
    answer({ chosen: { ref: 'tv-9' }, items: [] });
    await settle();
    return { opened, posted: p.sent.posted, chosen: p.sent.chosen, backs: p.sent.backs };
  },

  async refused() {
    const out = {};
    for (const [code, status, message] of [['search_again', 409], ['gone', 409], ['already_coming', 409], ['no_room', 409],
      ['cannot_choose', 409], ['removed', 409], ['unavailable', 503], ['too_many_requests', 429], ['engine_starting', 503],
      ['not_ready', 409, 'Not ready. Nothing changed. Try again later.'], ['network_error', 0]]) {
      const p = page();
      await p.open();
      p.server.post = () => { throw new APIError(code, message || 'Said of ' + code + '.', status); };
      await p.press(p.all('.cp__get')[0]);
      out[code] = { said: p.words('.cp__err')[0], presses: p.words('.cp__acts .btn'), backs: p.sent.backs };
    }
    return out;
  },

  async nothing() {
    const of = async (get) => {
      const p = page();
      p.server.get = get;
      await p.open();
      return { words: p.words('.cp-none h3').concat(p.words('.cp-none p')), press: p.words('.cp-none .btn') };
    };
    const no = (code, status, data) => () => { throw new APIError(code, 'Said of ' + code + '.', status, data); };
    return {
      none: await of(() => found([], { next_look: '2026-03-06T19:10:00+00:00' })),
      unheard: await of(() => found([], { unheard: [{ name: 'Beacon', why: 'day_used' }] })),
      spent: await of(no('day_used', 503, { again_at: '2026-03-06T02:00:00+00:00' })),
      silent: await of(no('no_answer', 503)),
      untracked: await of(no('not_tracked', 404)),
    };
  },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
