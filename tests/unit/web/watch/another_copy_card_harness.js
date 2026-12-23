// Runs the real another-copy.js against the fake DOM, with a scripted server and a clock stepped by hand:
// what the card of another copy says, and what it asks the server, at each step of a swap.
// Usage: node another_copy_card_harness.js <scenario>; prints the scenario's observations as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, settle } = require('../js/fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

/* *gets*: what each ask of the server's state answers, in turn (the last for ever); 'down' is no answer.
   *post*: 'ok', 'down' (never reached), the status the server refused with, or what it answered. */
function page({ gets, post = 'ok' }) {
  const doc = makeDocument();
  doc.hidden = false;
  const host = doc.body.appendChild(doc.createElement('div'));
  const timers = [];
  const delays = [];
  const calls = { get: 0, post: 0 };
  doc.dispatchEvent = () => {};
  const readers = [];
  const ctx = {
    performance,
    document: doc, Promise, Array, Object, encodeURIComponent,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    setTimeout: (fn, ms) => { timers.push(fn); delays.push(ms); return timers.length; },
    clearTimeout: (id) => { timers[id - 1] = null; },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  ['core/dom.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  const fail = (status, error) => Object.assign(new Error(error), { status, error });
  // The header's strip, which the ready notice listens to.
  ctx.MM.downloading = { subscribe: (fn) => { readers.push(fn); return () => { readers.splice(readers.indexOf(fn), 1); }; } };
  ctx.MM.api = {
    // As the real one does on a page that stays: the poll asks when it comes due.
    poll: (ask) => () => ask(),
    get() {
      const one = gets[Math.min(calls.get++, gets.length - 1)];
      return one === 'down' ? Promise.reject(fail(0, 'network_error')) : Promise.resolve(one);
    },
    post() {
      calls.post++;
      if (post === 'ok') return Promise.resolve({});
      if (typeof post === 'object') return Promise.resolve(post);
      return Promise.reject(post === 'down' ? fail(0, 'network_error') : fail(post, 'refused'));
    },
    messageOf: (err, fallback) => fallback,
  };
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/another-copy.js'), 'utf8'), ctx);
  const seen = { back: 0, play: 0 };
  const card = {
    open: (o = {}) => ctx.MM.anotherCopy.open(host, { key: '42', onBack: () => { seen.back++; }, onPlay: () => { seen.play++; }, ...o }),
    follow: (key = '42', o = {}) => { const views = []; const ctl = ctx.MM.anotherCopy.follow(key, (v) => views.push(v), o); return { ctl, views }; },
    host,
    say: ctx.MM.anotherCopy.say,
    shown: () => host.children.length === 0 ? null : read(host.children[0]),
    button: (label) => host.querySelectorAll('button').find((b) => b.textContent === label).listeners.click[0],
    press: (label) => card.button(label)({}),
    // The next wait on the clock ends.
    tick: async () => { const fn = timers.find(Boolean); if (fn) { timers[timers.indexOf(fn)] = null; fn(); } await settle(); },
    waiting: () => timers.filter(Boolean).length,
    // How long the wait now set is.
    delay: () => delays[timers.findIndex(Boolean)],
    hide: async (hidden) => { doc.hidden = hidden; (doc.listeners.visibilitychange || []).forEach((f) => f()); await settle(); },
    calls, seen,
    strip: async (state) => { readers.slice().forEach((f) => f({ items: [{ key: 'movie-9', state }] })); await settle(); },
    listening: () => readers.length,
  };
  return card;
}

/* What a person reads: the title, the lines, the steps as [mode, text] and the buttons. */
function read(el) {
  const text = (sel) => el.querySelectorAll(sel).map((n) => n.textContent);
  return {
    title: text('.player-card-title')[0],
    lines: text('.player-card-line'),
    notes: text('.player-card-note'),
    steps: el.querySelectorAll('.copy-step').map((li) => [li.className.replace('copy-step is-', ''), li.textContent]),
    buttons: text('button'),
    error: text('.copy-error'),
  };
}

const idle = { step: null, reason: 'Its Dolby Vision 5 picture needs a Dolby Vision screen.', tried: false };
const at = (step) => ({ step, reason: null, tried: true });

const done = at('done');

const scenarios = {
  // The title comes in on the strip: the sheet asks then, not when its own wait ends, and once.
  async noticed() {
    const p = page({ gets: [at('downloading'), at('done')] });
    p.open();
    await settle();
    await p.strip('downloading');
    const before = p.calls.get;
    await p.strip('ready');
    const out = { asked: p.calls.get - before, title: p.shown().title, listening: p.listening() };
    await p.strip('ready');
    out.again = p.calls.get - before;
    return out;
  },
  // A card opened by a failed play, where the swap is done already: that copy did not play either, so
  // the offer is made again; the old done is not taken for the new swap, and a done that comes while
  // the card watches is the ready card.
  async failedAfterDone() {
    const p = page({ gets: [done, done, at('replacing'), done], post: at('looking') });
    p.open({ failed: true });
    await settle();
    const offered = p.shown();
    const waitingOffered = p.waiting();
    p.press('Get another copy');
    await settle();
    const pressed = p.shown();
    await p.tick();
    const replacing = p.shown().steps;
    await p.tick();
    return { offered, waitingOffered, posts: p.calls.post, pressed: pressed.title, replacing, ready: p.shown() };
  },
  // Not opened by a failed play, a done swap is the ready card as before.
  async doneNotFailed() {
    const p = page({ gets: [done] });
    p.open();
    await settle();
    return p.shown();
  },
  // The press at the limit is answered with it, and is said.
  async failedAtTheLimit() {
    const p = page({ gets: [done], post: at('limit') });
    p.open({ failed: true });
    await settle();
    p.press('Get another copy');
    await settle();
    return p.shown();
  },
  // A title whose swap is done and has had the most replacements, found by a failed play, opens on the
  // limit; the second swap finishing under the eyes of a card that watched it is still the ready card.
  async spentDone() {
    const spent = { step: 'done', reason: 'The new copy is in.', tried: true, spent: true };
    const p = page({ gets: [spent] });
    p.open({ failed: true });
    await settle();
    const opened = { ...p.shown(), waiting: p.waiting() };
    const q = page({ gets: [at('replacing'), spent] });
    q.open({ failed: true });
    await settle();
    await q.tick();
    return { opened, finished: q.shown() };
  },
  // What the offer promises: a copy without Dolby Vision for a file whose Dolby Vision is why it cannot
  // play, and only a different copy for any other.
  async offerNotes() {
    const out = {};
    for (const [name, reason] of [['dolby', 'Its Dolby Vision 5 picture needs a Dolby Vision screen.'], ['other', 'Plex can’t play this file.']]) {
      const p = page({ gets: [{ step: null, reason, tried: false }] });
      p.open();
      await settle();
      out[name] = p.shown().notes;
    }
    return out;
  },
  // A press of a follower with no card reaches the card of the same title, which was offering the swap.
  async pressElsewhere() {
    const p = page({ gets: [idle, idle, at('looking')], post: at('looking') });
    p.open();
    await settle();
    const before = p.shown().title;
    const f = p.follow();
    await settle();
    f.ctl.press();
    await settle();
    return { before, after: p.shown().title, buttons: p.shown().buttons };
  },
  // Looking and replacing are asked about every three seconds, a download every thirty.
  async cadence() {
    const p = page({ gets: [at('looking'), at('downloading'), at('replacing')] });
    p.open();
    await settle();
    const out = { looking: p.delay() };
    await p.tick();
    out.downloading = p.delay();
    await p.tick();
    out.replacing = p.delay();
    return out;
  },
  // A step that nobody is under any more is not left standing: the offer comes back.
  async stepGoneAway() {
    const p = page({ gets: [at('downloading'), idle] });
    p.open();
    await settle();
    const before = p.shown().title;
    await p.tick();
    return { before, shown: p.shown(), waiting: p.waiting() };
  },

  // The card asks nothing first: one press sends one request and the steps show at once.
  async press() {
    const p = page({ gets: [idle] });
    p.open();
    await settle();
    const before = p.shown();
    const press = p.button('Get another copy');
    press({});
    press({});
    await settle();
    return { before, calls: p.calls, after: p.shown(), waiting: p.waiting() };
  },
  // The reason the player gives is the one shown, over the server's.
  async reasonOfThePlayer() {
    const p = page({ gets: [idle] });
    p.open({ reason: 'Its picture needs a screen this browser lacks.' });
    await settle();
    return p.shown().lines;
  },
  // The steps follow the server to the end, where the new copy is offered to play; polling then stops.
  async toTheEnd() {
    const p = page({ gets: [at('looking'), at('downloading'), at('replacing'), at('done')] });
    const out = { steps: [] };
    p.open();
    await settle();
    out.steps.push(p.shown().steps);
    for (let i = 0; i < 3; i++) { await p.tick(); out.steps.push(p.shown().steps); }
    out.done = p.shown();
    out.waiting = p.waiting();
    p.press('Play');
    out.after = { shown: p.shown(), play: p.seen.play };
    return out;
  },
  // A swap that ends as done with a reason of the server's says that reason; one with none says the usual line.
  async doneWithReason() {
    const out = {};
    for (const [name, reason] of [['told', 'A different copy is in place now. Nothing was replaced.'], ['plain', null]]) {
      const p = page({ gets: [at('looking'), { step: 'done', reason, tried: true }] });
      p.open();
      await settle();
      await p.tick();
      out[name] = p.shown();
    }
    return out;
  },
  // A swap already under way shows its steps and the way out as the card opens, and presses nothing.
  async underWay() {
    const p = page({ gets: [at('downloading')] });
    p.open();
    await settle();
    p.press('Back');
    return { shown: p.shown(), posts: p.calls.post, back: p.seen.back, waiting: p.waiting() };
  },
  // The copy found waits for room, then downloads: each is said, and asked after as slowly.
  async waitsForRoom() {
    const waits = { ...at('downloading'), waits: true };
    const p = page({ gets: [waits, waits, at('downloading')] });
    p.open();
    await settle();
    const first = p.shown().steps;
    const waited = p.delay();
    await p.tick();
    await p.tick();
    // The same on a title's own page, where the file plays but poorly.
    const poor = page({ gets: [waits] }).say(waits, '', { poor: true });
    return { first, waited, then: p.shown().steps, after: p.delay(), poor };
  },
  async end() {
    const out = {};
    for (const step of ['waiting', 'retry', 'limit', 'not_in_arr']) {
      const p = page({ gets: [at(step)] });
      p.open();
      await settle();
      out[step] = { shown: p.shown(), waiting: p.waiting() };
    }
    return out;
  },
  // The wait for a copy, for a file whose Dolby Vision is why it cannot play, and for one that fails otherwise.
  async waitingWhy() {
    const out = {};
    for (const [name, reason] of [['dolby', 'Its Dolby Vision 5 picture needs a Dolby Vision screen.'], ['other', 'Its picture needs a screen this browser lacks.']]) {
      const p = page({ gets: [at('waiting')] });
      p.open({ reason });
      await settle();
      out[name] = p.shown().lines;
    }
    return out;
  },
  // The press's own answer says an end at once, with no wait for the next ask.
  async pressAnsweredAtOnce() {
    const p = page({ gets: [idle], post: at('limit') });
    p.open();
    await settle();
    p.press('Get another copy');
    await settle();
    return { shown: p.shown(), waiting: p.waiting() };
  },
  // Where the server says what went wrong, those are the words of the end, in place of the general ones.
  async endInTheServersWords() {
    const out = {};
    for (const step of ['retry', 'not_in_arr', 'waiting']) {
      const p = page({ gets: [{ step, reason: 'The server said so.', tried: true }] });
      p.open();
      await settle();
      out[step] = p.shown();
    }
    return out;
  },
  // A retry whose reason does not say where the old file is says that nothing was removed; one that does is
  // left as the server has it.
  async retryReasons() {
    const out = {};
    const reasons = { plain: 'The download failed. mediaman tries again every day.', old: 'The download failed. The old copy is still there. mediaman tries again every day.' };
    for (const [name, reason] of Object.entries(reasons)) {
      const p = page({ gets: [{ step: 'retry', reason, tried: true }] });
      p.open();
      await settle();
      out[name] = p.shown();
    }
    return out;
  },
  // A host that is a card already is drawn into, and gives the focus to itself.
  async bare() {
    const p = page({ gets: [idle] });
    p.host.className = 'player-card player-message';
    p.open({ bare: true });
    await settle();
    const card = p.host.children[0];
    return { class: card.className, buttons: p.shown().buttons };
  },
  // Followed with no card at all: what is said comes as the swap goes, once for each change.
  async follows() {
    const p = page({ gets: [idle, at('looking'), at('looking'), at('done')] });
    const f = p.follow();
    await settle();
    f.ctl.press();
    await settle();
    await p.tick();
    await p.tick();
    return f.views.map((v) => v.name);
  },
  // A card closed stops asking, and an answer that comes after it draws nothing.
  async closed() {
    const p = page({ gets: [at('looking'), at('done')] });
    const c = p.open();
    await settle();
    c.close();
    const waiting = p.waiting();
    await p.tick();
    return { shown: p.shown(), waiting, gets: p.calls.get };
  },
  // A page nobody looks at asks nothing, and asks at once when it is looked at again.
  async hidden() {
    const p = page({ gets: [at('looking'), at('downloading')] });
    p.open();
    await settle();
    await p.hide(true);
    const waitingHidden = p.waiting();
    await p.tick();
    const getsHidden = p.calls.get;
    const waitingAfter = p.waiting();
    await p.hide(false);
    return { waitingHidden, waitingAfter, getsHidden, gets: p.calls.get, steps: p.shown().steps.map((s) => s[0]) };
  },
  // A press the server refuses puts the offer back with what went wrong; one that never got there
  // does too, once the server says nothing is under way.
  async refused() {
    const p = page({ gets: [idle], post: 429 });
    p.open();
    await settle();
    p.press('Get another copy');
    await settle();
    return p.shown();
  },
  async lostPress() {
    const p = page({ gets: [idle, idle], post: 'down' });
    p.open();
    await settle();
    p.press('Get another copy');
    await settle();
    return p.shown();
  },
  async lostPressButUnderWay() {
    const p = page({ gets: [idle, at('downloading')], post: 'down' });
    p.open();
    await settle();
    p.press('Get another copy');
    await settle();
    await p.tick();
    return p.shown().steps.map((s) => s[0]);
  },
  // mediaman gave up on the copies that came: the offer says so, where a failed play has its own why.
  async gaveUp() {
    const p = page({ gets: [{ step: null, reason: 'No copy that came could be used.', tried: true, gave_up: true }] });
    p.open({ reason: 'Plex can’t play this file.', failed: true });
    await settle();
    return p.shown();
  },
  // A server that cannot be asked still lets the card offer the swap.
  async stateDown() {
    const p = page({ gets: ['down'] });
    p.open();
    await settle();
    return p.shown();
  },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)), (e) => { console.error(e); process.exit(1); });
