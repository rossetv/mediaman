// Search's edges (static/js/tv/search.js) in tv_harness.js's fake TV: words cut mid-emoji, the phone
// ask that a stale poll must not undo, each way asking the AI fails, and a failed film database.
// Usage: node --expose-internals tv_search_edges_harness.js <scenario> [argument]
'use strict';
const { tv, ready, film, SCREENS, OK, BACK } = require('./tv_harness');
const UP = 38;

const aCard = (title) => ({ ref: 'r-' + title, rating_key: null, title, year: 2024, kind: 'movie', poster: '/img/' + title, progress: null, state: null });
const LONE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?:^|[^\uD800-\uDBFF])[\uDC00-\uDFFF]/;
const NONE = { library: [], elsewhere: [] };

async function onSearch(answers = {}) {
  const t = tv({ kept: 'tok', app: { script: SCREENS } });
  t.answers.poll = () => ready({ search_asked: Boolean(t.asked), search_text: t.asked ? t.typed || '' : null });
  t.answers['app/home'] = { rows: [] };
  t.answers.me = { ok: true, capabilities: { ai: Boolean(answers.ai) } };
  delete answers.ai;
  Object.assign(t.answers, answers);
  t.run();
  Object.defineProperty(t.win.document, 'activeElement', { get: () => t.appDoc.activeElement, set(v) { t.appDoc.activeElement = v; }, configurable: true });
  await t.step(50);
  t.appDoc.getElementById('tva-search').click();
  await t.step(400);
  t.field = () => t.appDoc.querySelector('.tv-search input');
  t.searches = () => t.sent.filter((c) => c.path.indexOf('app/search') === 0).map((c) => c.path);
  // What shows: not what is fading out where it stood.
  t.text = (sel) => [...t.appDoc.querySelectorAll(sel)].filter((n) => !n.closest('.is-leaving')).map((n) => n.textContent);
  t.input = async (value) => { t.field().value = value; t.field().listeners.input.forEach((fn) => fn({})); await t.step(5); };
  t.note = () => { const n = t.appDoc.querySelector('.tv-s-note'); return n.getAttribute('hidden') === null ? n.textContent : ''; };
  t.noteState = () => { const n = t.appDoc.querySelector('.tv-s-note:not(.is-leaving)'); return { text: n.getAttribute('hidden') === null ? n.textContent : '', stale: n.classList.contains('is-stale') }; };
  t.stale = () => [...t.appDoc.querySelectorAll('.tv-sr:not(.is-leaving)')].map((n) => n.classList.contains('is-stale'));
  t.toast = () => { const n = t.appDoc.getElementById('tvx-toast'); return n ? n.textContent : null; };
  t.phone = () => t.appDoc.querySelector('.tv-s-btn');
  t.ask = () => t.appDoc.querySelector('.tv-ask');
  return t;
}

const scenarios = {
  // Up from each card of the first results row goes where Up from the first card goes.
  async upFromRow() {
    const cards = ['A', 'B', 'C'].map(aCard);
    const t = await onSearch({ 'app/search?q=zzz&only=library': { library: cards, elsewhere: [] }, 'app/search?q=zzz': { library: cards, elsewhere: [] } });
    await t.input('zzz');
    await t.step(800);
    const where = [];
    const row = t.appDoc.querySelectorAll('.tv-sr')[0].querySelectorAll('[data-f]');
    for (let i = 0; i < row.length; i += 1) {
      t.win.TV.focus.to(row[i]);
      t.key(UP);
      await t.step(20);
      where.push(t.win.TV.focus.current() === t.appDoc.getElementById('tva-search'));
    }
    return { cards: row.length, where };
  },
  // Delete takes a whole emoji, so that the library is asked of what is left.
  async deleteEmoji() {
    const t = await onSearch({ 'app/search?q=a&only=library': { library: [aCard('Alpha')], elsewhere: [] } });
    await t.input('a\u{1F600}');
    const before = t.searches();
    [...t.appDoc.querySelectorAll('.tv-k')].filter((k) => k.textContent === 'Delete')[0].click();
    await t.step(50);
    return { value: [...t.field().value].map((c) => c.codePointAt(0)), before, after: t.searches(), stale: t.stale(), cards: t.text('.tv-sc-t'), errors: t.errors };
  },
  // Words a phone or the microphone left with half an emoji still search.
  async loneHalf() {
    const t = await onSearch({ 'app/search?q=a&only=library': { library: [aCard('Alpha')], elsewhere: [] } });
    await t.input('a\uD83D');
    return { searches: t.searches(), stale: t.stale(), cards: t.text('.tv-sc-t'), errors: t.errors };
  },
  // The words sent with "Type on your phone" are cut to 200 without splitting an emoji.
  async cutEmoji() {
    const t = await onSearch({ 'search-ask': { ok: true, search_asked: true } });
    t.field().value = 'a'.repeat(199) + '\u{1F600}\u{1F600}';
    t.phone().click();
    await t.step(20);
    const text = t.last('search-ask').body.text;
    return { length: text.length, lone: LONE.test(text), whole: text === 'a'.repeat(199) };
  },
  // The ask is made, and a poll that was in flight says it is not yet asked.
  async phoneStale() {
    const t = await onSearch({ 'search-ask': { ok: true, search_asked: true } });
    t.phone().click();
    await t.step(20);
    const first = t.phone().textContent;
    // The poll in flight as the ask was made comes back with what it knew.
    t.asked = false;
    await t.step(1100);
    const stale = { label: t.phone().textContent, toast: t.toast() };
    t.asked = true;
    await t.step(1100);
    const asked = t.phone().textContent;
    // The ask runs out on the server.
    t.asked = false;
    await t.step(1100);
    return { first, stale, asked, ranOut: { label: t.phone().textContent, toast: t.toast() } };
  },
  // Stop is pressed and the server clears the ask while the stop is still on its way back: a poll
  // that lands in between sees no ask, and that is the stop finishing, not the ask running out.
  async phoneStop() {
    const t = await onSearch({ 'search-ask': { ok: true, search_asked: true } });
    t.phone().click();
    t.asked = true;
    await t.step(1100);
    t.answers['search-ask'] = (call) => {
      if (call.body.on !== false) return { ok: true };
      t.asked = false;
      return [200, { ok: true }, null, 1500];
    };
    t.phone().click();
    // A poll lands while the stop is still on its way back.
    await t.step(1100);
    const during = { label: t.phone().textContent, toast: t.toast() };
    await t.step(1500);
    return { during, stopped: { label: t.phone().textContent, toast: t.toast() } };
  },
  // While phones are asked, words typed here go to them once typing rests; a phone's words, brought
  // by the poll, are not sent back.
  async phoneTyped() {
    const t = await onSearch({ 'search-ask': { ok: true, search_asked: true } });
    t.phone().click();
    t.asked = true;
    await t.step(1100);
    const typed = () => t.sent.filter((c) => c.path === 'search-ask' && c.body.typed).map((c) => c.body.text);
    await t.input('d');
    await t.input('du');
    await t.step(400);
    const mine = typed();
    t.typed = 'dune';
    await t.step(1500);
    return { mine, field: t.field().value, after: typed() };
  },
  // A poll that left before the TV's words reached the server comes back after they were answered,
  // with the words they replaced: the field keeps the TV's own, and they are not searched again.
  async phoneOvertaken() {
    const t = await onSearch({ 'search-ask': { ok: true, search_asked: true } });
    t.phone().click();
    t.asked = true;
    t.typed = '';
    await t.step(1100);
    const poll = t.answers.poll;
    t.answers.poll = (call) => [200, poll(call), null, 900];
    t.answers['search-ask'] = (call) => { t.typed = call.body.text; return [200, { ok: true, search_asked: true }, null, 50]; };
    // Typed just as a poll leaves: the words go out, and are answered, while it is away.
    const polls = t.paths('poll').length;
    while (t.paths('poll').length === polls) await t.step(10);
    await t.input('dune');
    const searched = t.searches().length;
    const seen = [];
    for (let i = 0; i < 40; i++) { await t.step(100); seen.push(t.field().value); }
    return { seen: [...new Set(seen)], again: t.searches().slice(searched) };
  },
  // Each way asking fails says so in its own words.
  async askFails(status, error, resumes) {
    const t = await onSearch({ ai: true, 'app/search?q=space%20films&only=library': NONE, 'app/search?q=space%20films': NONE,
      'app/ask': Number(status) ? [Number(status), { ok: false, error, resumes }] : [500, null] });
    await t.input('space films');
    await t.step(700);
    t.win.TV.focus.to(t.ask());
    t.key(OK);
    await t.step(50);
    return { toast: t.toast(), label: t.ask().textContent, again: t.ask().classList.contains('is-busy') };
  },
  // A run that fails, or never finishes, says so too.
  async runFails(how) {
    const t = await onSearch({ ai: true, 'app/search?q=space%20films&only=library': NONE, 'app/search?q=space%20films': NONE,
      'app/ask': [202, { ok: true, status: 'running', run_id: 5 }],
      'app/ask/5': how === 'failed' ? { ok: true, status: 'failed', run_id: 5 } : how === 'paused' ? { ok: true, status: 'failed', run_id: 5, error: 'paused', resumes: '1 January' } : { ok: true, status: 'running', run_id: 5 } });
    await t.input('space films');
    await t.step(700);
    t.win.TV.focus.to(t.ask());
    t.key(OK);
    await t.step(how === 'failed' ? 2000 : 70000);
    return { toast: t.toast(), label: t.ask().textContent };
  },
  // Back stops an ask in flight, and its answer, if it comes, shows nothing.
  async askBack() {
    let done = false;
    const t = await onSearch({ ai: true, 'app/search?q=space%20films&only=library': NONE, 'app/search?q=space%20films': NONE,
      'app/ask': [202, { ok: true, status: 'running', run_id: 5 }],
      'app/ask/5': () => (done ? { ok: true, status: 'done', owned: [aCard('Moon')], others: [] } : { ok: true, status: 'running', run_id: 5 }) });
    await t.input('space films');
    await t.step(700);
    t.win.TV.focus.to(t.ask());
    t.key(OK);
    await t.step(2000);
    const during = { busy: t.ask().classList.contains('is-busy'), label: t.ask().textContent };
    t.key(BACK);
    await t.step(50);
    const polls = t.paths('app/ask/5').length;
    const after = { top: t.win.TV.screen.top(), busy: t.ask().classList.contains('is-busy'), label: t.ask().textContent, onAsk: t.win.TV.focus.current() === t.ask() };
    done = true;
    await t.step(4000);
    const pollsLater = t.paths('app/ask/5').length - polls;
    const shown = t.text('.tv-sr-h');
    // Asked again, it goes through.
    t.key(OK);
    await t.step(4000);
    return { during, after, pollsLater, shown, rows: t.text('.tv-sr-h'), asks: t.paths('app/ask').length, errors: t.errors };
  },
  // New words keep the last note, dimmed, till the answer replaces it: it never blinks out between keys.
  async noteHeld() {
    const t = await onSearch({
      'app/search?q=zzz&only=library': NONE, 'app/search?q=zzz': NONE,
      'app/search?q=zzzz&only=library': [200, NONE, null, 1000], 'app/search?q=zzzz': [200, NONE, null, 1000],
    });
    await t.input('zzz');
    await t.step(800);
    const first = t.noteState();
    await t.input('zzzz');
    await t.step(100);
    const waiting = t.noteState();
    await t.step(1500);
    return { first, waiting, answered: t.noteState(), ghosts: t.appDoc.querySelectorAll('.tv-s-note.is-leaving').length };
  },
  // The library's answer of nothing, with the whole one still to come, does not take the dimmed note away to bring it back.
  async noteBlink() {
    const t = await onSearch({
      'app/search?q=zzz&only=library': NONE, 'app/search?q=zzz': NONE,
      'app/search?q=zzzz&only=library': NONE, 'app/search?q=zzzz': [200, NONE, null, 1000],
    });
    await t.input('zzz');
    await t.step(800);
    await t.input('zzzz');
    await t.step(100);
    const near = t.noteState();
    const ghosts = t.appDoc.querySelectorAll('.tv-s-note.is-leaving').length;
    await t.step(1500);
    return { near, ghosts, answered: t.noteState() };
  },
  // A note the answer does not replace fades out where it stood, as a copy, so the rows keep their places.
  async noteFades() {
    const t = await onSearch({
      'app/search?q=zzz&only=library': NONE, 'app/search?q=zzz': NONE,
      'app/search?q=abc&only=library': { library: [aCard('Abc')], elsewhere: [] }, 'app/search?q=abc': { library: [aCard('Abc')], elsewhere: [] },
    });
    await t.input('zzz');
    await t.step(800);
    const nothing = t.noteState();
    // Laid out as one line each, as the results' children stand.
    const note = t.appDoc.querySelector('.tv-s-note');
    Object.defineProperty(note, 'offsetTop', { get() { return Array.from(this.parentNode.children).indexOf(this) * 40; } });
    const stood = note.offsetTop + 'px';
    await t.input('abc');
    await t.step(50);
    const ghost = t.appDoc.querySelector('.tv-s-note.is-leaving');
    const going = { note: t.noteState(), ghost: ghost && ghost.textContent, top: ghost && ghost.style.top };
    await t.step(300);
    return { nothing, going, stood, after: t.appDoc.querySelectorAll('.tv-s-note').length, errors: t.errors };
  },
  // Rows an answer replaces fade out where they stood, out of the focus's reach, and are gone after.
  async rowsFade() {
    const t = await onSearch({
      'app/search?q=abc&only=library': { library: [aCard('Abc')], elsewhere: [] }, 'app/search?q=abc': { library: [aCard('Abc')], elsewhere: [] },
      'app/search?q=abd&only=library': { library: [aCard('Abd')], elsewhere: [] }, 'app/search?q=abd': { library: [aCard('Abd')], elsewhere: [] },
    });
    await t.input('abc');
    await t.step(800);
    const old = t.appDoc.querySelector('.tv-sr');
    await t.input('abd');
    await t.step(30);
    const leaving = [...t.appDoc.querySelectorAll('.tv-sr.is-leaving')];
    const going = { count: leaving.length, reach: leaving.map((n) => n.querySelectorAll('[data-f]').length), shown: t.text('.tv-sc-t'), kept: old.parentNode !== null };
    await t.step(300);
    return { going, after: t.appDoc.querySelectorAll('.tv-sr').length, gone: old.parentNode === null, errors: t.errors };
  },
  // Keys of a keyboard plugged into the TV type where the on-screen ones do; arrows and Back keep their meanings.
  async physicalKeys() {
    const t = await onSearch({ 'app/search?q=dune%20%26&only=library': { library: [], elsewhere: [] } });
    const body = { tagName: 'BODY' };
    const hit = (keyCode, key, more = {}) => t.press(keyCode, { key, target: body, ...more });
    const typed = [hit(68, 'd'), hit(85, 'u'), hit(78, 'n'), hit(69, 'e'), hit(32, ' '), hit(55, '&', { shiftKey: true })];
    const afterTyping = t.field().value;
    const prevented = typed.map((e) => Boolean(e.prevented));
    hit(8, 'Backspace');
    const afterBackspace = t.field().value;
    const ctrl = hit(67, 'c', { ctrlKey: true });
    const arrow = hit(39, 'ArrowRight');
    const kept = t.field().value;
    // An on-screen key still types, once.
    [...t.appDoc.querySelectorAll('.tv-k')].filter((k) => k.textContent === 'Q')[0].click();
    const onScreen = t.field().value;
    // Backspace with nothing to delete is Back.
    t.field().value = '';
    t.field().listeners.input.forEach((fn) => fn({}));
    hit(8, 'Backspace');
    await t.step(400);
    return { afterTyping, prevented, afterBackspace, ctrlTyped: kept !== 'dune ', ctrlPrevented: Boolean(ctrl.prevented), arrow: kept, onScreen, left: t.win.TV.screen.top(), errors: t.errors };
  },
  // A film sent from a phone while Search is open: the player has the keyboard, so Space and Backspace are not taken.
  async playerUp() {
    const t = await onSearch();
    await t.input('dune');
    t.now = film();
    t.answers.poll = () => ready({ play: t.now });
    await t.step(2500);
    const body = { tagName: 'BODY' };
    t.press(32, { key: ' ', target: body });
    const afterSpace = t.field().value;
    t.press(8, { key: 'Backspace', target: body });
    t.press(8, { key: 'Backspace', target: body });
    return { top: t.win.TV.screen.top(), shown: t.win.MMTV.mode(), afterSpace, field: t.field().value, errors: t.errors };
  },
  // The film database failing is not "nothing found".
  async filmsDown(how) {
    const library = how === 'library' ? [aCard('Zed')] : [];
    const t = await onSearch({ 'app/search?q=zzz&only=library': { library, elsewhere: [] }, 'app/search?q=zzz': { library, elsewhere: [], elsewhere_failed: how !== 'fine' } });
    await t.input('zzz');
    await t.step(800);
    return { note: t.note(), rows: t.text('.tv-sr-h'), stale: t.stale() };
  },
};

scenarios[process.argv[2]](...process.argv.slice(3)).then((out) => {
  process.stdout.write(JSON.stringify(out));
}, (e) => { console.error(e); process.exit(1); });
