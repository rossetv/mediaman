// Runs the real play-on.js against the fake DOM and a server that lives in this file, pairs a TV
// with its code and prints what has the focus then, and what a key in the name field sends; or
// prints how the TVs are asked for before and after the sheet opens.
// Usage: node play_on_pair_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, click, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

async function loaded(extra, answer) {
  const doc = makeDocument();
  const create = doc.createElement;
  doc.createElement = (tag) => {
    const el = create(tag);
    if (tag === 'input') el.select = () => { el.selected = true; };
    if (tag === 'dialog') {
      el.showModal = () => { el.open = true; };
      el.close = () => { el.open = false; };
    }
    return el;
  };
  const calls = [];
  const tv = { id: 7, name: 'TV', kind: 'page', on: true, play: null };
  async function call(method, url, body) {
    calls.push([method, url, body || null]);
    const told = answer && answer(method, url, body);
    if (told) return told.refuse ? Promise.reject(told.refuse) : told;
    if (url.split('?')[0] === '/api/tvs') return { tvs: tv.paired ? [tv] : [] };
    if (url === '/api/tvs/pair') { tv.paired = true; return { tv }; }
    if (url === '/api/cast/stream') {
      return {
        stream_id: 'st1', url: '/api/cast/t/index.m3u8', duration_s: 60,
        subtitle: '35', subtitle_vtt: '/api/cast/t/subtitles/35.vtt', text_subtitles: ['35'], text_subtitles_windowed: ['35'],
      };
    }
    return { tv };
  }
  const win = {
    performance,
    location: { host: 'mediaman.test', pathname: '/watch', search: '', hash: '' },
    innerWidth: 1000, innerHeight: 800,
    addEventListener() {}, removeEventListener() {},
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    MM: {
      api: { poll: (fn) => fn,
        get: (u) => call('GET', u), post: (u, b) => call('POST', u, b), patch: (u, b) => call('PATCH', u, b),
        delete: (u) => call('DELETE', u), messageOf: (e, f) => f,
      },
    },
  };
  // Time does not pass: the sheet's own polls and waits never come.
  const ctx = vm.createContext({
    window: win, document: doc, URL, Promise, AbortController,
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    ...extra,
  });
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  ctx.CustomEvent = ctx.CustomEvent || class { constructor(type, init) { this.type = type; this.detail = init.detail; } };
  ctx.document.dispatchEvent = ctx.document.dispatchEvent || (() => {});
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/another-copy.js'), 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'watch/play-on.js'), 'utf8'), ctx);
  await settle();
  const open = async () => {
    const btn = doc.body.appendChild(doc.createElement('button'));
    win.MM.playOn.open(btn, { what: () => ({ rating_key: '9001', position_s: 0 }) });
    await settle();
  };
  return { win, doc, calls, open };
}

async function paired(answer, extra = {}) {
  const { doc, calls, open, win } = await loaded(extra, answer);
  await open();
  const $ = (sel) => doc.querySelector('.play-on ' + sel);
  click(doc, $('[data-key="pair"]'));
  await settle();
  const code = $('[data-key="code"]');
  code.value = '482916';
  code.listeners.input.forEach((fn) => fn({ target: code }));
  await settle();
  return { doc, $, calls, win };
}

const NEAR_ENOUGH = { refuse: { status: 409, error: 'match_needed', data: { expires_in_s: 240 } } };

/* A code typed for a TV on another network; `second` answers the number, where it is not to pair. */
async function atNumber(second, extra) {
  const timers = [];
  const out = await paired((method, url, body) => {
    if (url !== '/api/tvs/pair') return null;
    return body.match === undefined ? NEAR_ENOUGH : second || null;
  }, { setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, ...extra });
  const { $, doc } = out;
  const type = async (value) => {
    const input = $('[data-key="match"]');
    input.value = value;
    input.listeners.input.forEach((fn) => fn({ target: input }));
    await settle();
  };
  const press = async (key) => {
    click(doc, $('[data-key="' + key + '"]'));
    await settle();
  };
  return { ...out, timers, type, press };
}

/* What is sent for pairing, past the first code. */
const sentPairing = (calls) => calls.filter((c) => c[1].startsWith('/api/tvs/pair')).slice(1).map((c) => c.slice(1));

/* The six boxes and the line under them. */
function six($) {
  const why = $('.play-on__why');
  return { boxes: $('.play-on__code').querySelectorAll('i').length, said: why.textContent, red: why.classList.contains('is-bad') };
}

/* What a person reads under the TV's row, and the buttons there. */
function said($) {
  const box = $('.play-on__say');
  return box && { text: box.textContent, buttons: box.querySelectorAll('button').map((b) => b.textContent) };
}

const scenarios = {
  // The number step: two digits and no more, sent only by the press.
  async number() {
    const { $, doc, calls, type, press } = await atNumber();
    const go = () => $('[data-key="match-go"]').getAttribute('aria-disabled');
    const out = { text: $('.play-on__pair').textContent, focus: doc.activeElement.getAttribute('data-key') };
    await type('4');
    out.one = go();
    await press('match-go');
    await type('4x71');
    out.two = { disabled: go(), value: $('[data-key="match"]').value };
    out.unsent = sentPairing(calls);
    await press('match-go');
    out.sent = sentPairing(calls);
    out.named = !!$('[data-key="name"]');
    return out;
  },
  // What ends the number step without pairing: a wrong number, a code gone, and its time.
  async ended() {
    const out = {};
    for (const error of ['wrong_match', 'wrong_code']) {
      const { $, type, press } = await atNumber({ refuse: { status: 409, error } });
      await type('48');
      await press('match-go');
      out[error] = six($);
    }
    const { $, timers, calls } = await atNumber();
    timers.filter((t) => t.ms === 240000).forEach((t) => t.fn());
    await settle();
    out.time = { ...six($), sent: sentPairing(calls) };
    return out;
  },
  // Leaving the number step unpaired stops the code: by its own button, the arrow and closing.
  async left() {
    const out = {};
    for (const key of ['match-stop', 'back', 'close']) {
      const { $, calls, press } = await atNumber();
      await press(key);
      out[key] = { sent: sentPairing(calls) };
      if (key === 'match-stop') Object.assign(out[key], six($));
    }
    return out;
  },
  // A TV refused a file that cannot play: the swap is offered, a press starts it with nothing asked
  // first, its steps are said where the refusal was, and Play starts the title again at the end.
  async swap() {
    let state = { step: null, reason: null, tried: false };
    const { $, calls, doc } = await paired((method, url) => {
      if (url === '/api/tvs/7/play' && method === 'POST' && !state.on) return { refuse: { status: 422, error: 'unplayable_dolby_vision_5' } };
      if (url.startsWith('/api/watch/another-copy/')) return state;
      return null;
    });
    const name = $('[data-key="name"]');
    name.value = 'Den';
    name.listeners.input.forEach((fn) => fn({ target: name }));
    const enter = () => (name.listeners.keydown || []).forEach((fn) => fn({ key: 'Enter', target: name, preventDefault() {}, stopPropagation() {} }));
    enter();
    await settle();
    const out = { offered: said($) };
    state = { step: 'looking', reason: null, tried: true };
    click(doc, $('[data-key="another"]'));
    await settle();
    out.pressed = said($);
    out.posts = calls.filter((c) => c[0] === 'POST' && c[1].startsWith('/api/watch/another-copy/')).map((c) => c[1]);
    return out;
  },
  // A refusal of a title whose swap is done already offers another copy; it is not the new one.
  async swapAgain() {
    const { $, doc, calls } = await paired((method, url) => {
      if (url === '/api/tvs/7/play' && method === 'POST') return { refuse: { status: 422, error: 'unplayable_dolby_vision_5' } };
      if (url.startsWith('/api/watch/another-copy/')) return { step: 'done', reason: null, tried: true };
      return null;
    });
    const name = $('[data-key="name"]');
    name.value = 'Den';
    name.listeners.input.forEach((fn) => fn({ target: name }));
    (name.listeners.keydown || []).forEach((fn) => fn({ key: 'Enter', target: name, preventDefault() {}, stopPropagation() {} }));
    await settle();
    return { said: said($), posts: calls.filter((c) => c[0] === 'POST' && c[1].startsWith('/api/watch/another-copy/')).length };
  },
  // The swap's first answer is slow: no offer is drawn before it, and a title that cannot be swapped never shows one.
  async swapBeforeAnswer() {
    let answer;
    const first = new Promise((resolve) => { answer = resolve; });
    const { $, doc, calls } = await paired((method, url) => {
      if (url === '/api/tvs/7/play' && method === 'POST') return { refuse: { status: 422, error: 'unplayable_dolby_vision_5' } };
      if (url.startsWith('/api/watch/another-copy/')) return first;
      return null;
    });
    const name = $('[data-key="name"]');
    name.value = 'Den';
    name.listeners.input.forEach((fn) => fn({ target: name }));
    (name.listeners.keydown || []).forEach((fn) => fn({ key: 'Enter', target: name, preventDefault() {}, stopPropagation() {} }));
    await settle();
    const waiting = said($);
    answer({ step: 'not_in_arr', reason: null, tried: false });
    await settle();
    return { waiting, answered: said($) };
  },
  // A way started where no player is asks for its stream while the title's page is read, and
  // the stream of a page that never comes is stopped.
  async alone() {
    const out = {};
    for (const comes of [true, false]) {
      let arrive;
      const page = new Promise((resolve) => { arrive = resolve; });
      const player = { 'data-item': JSON.stringify({ rating_key: '9001', title: 'Film' }), 'data-start-s': '0' };
      const { win, doc, calls } = await loaded({
        fetch: () => page.then(() => ({ text: () => Promise.resolve(comes ? JSON.stringify(player) : 'null') })),
        DOMParser: class { parseFromString(html) { const at = JSON.parse(html); return { getElementById: () => at && { getAttribute: (n) => (n in at ? at[n] : null) } }; } },
      });
      win.crypto = { getRandomValues: (a) => a.fill(1) };
      win.location.origin = 'https://mediaman.test';
      win.MM.playOn.register({
        id: 'way', label: 'TV', icon: 'play-on-cast', available: () => true,
        start: (what) => what.open().then(() => ({ name: 'TV', keep() {}, leave() {}, stop: () => Promise.resolve() })),
      });
      const btn = doc.body.appendChild(doc.createElement('button'));
      win.MM.playOn.open(btn, { what: () => ({ rating_key: '9001', position_s: 0 }) });
      await settle();
      click(doc, doc.querySelector('.play-on [data-key="way"]'));
      await settle();
      const asked = calls.filter((c) => c[0] === 'POST').map((c) => c[1]);
      arrive();
      await settle();
      out[comes ? 'comes' : 'never'] = { asked, stopped: calls.filter((c) => c[1] === '/api/watch/stream/st1/stop').length };
    }
    return out;
  },
  // A Chromecast started where no player is takes the stream's text subtitles as tracks.
  async aloneTracks() {
    const out = {};
    for (const id of ['cast', 'airplay']) {
      const player = { 'data-item': JSON.stringify({ rating_key: '9001', title: 'Film' }), 'data-start-s': '0' };
      const { win, doc, calls } = await loaded({
        fetch: () => Promise.resolve({ text: () => Promise.resolve(JSON.stringify(player)) }),
        DOMParser: class { parseFromString(html) { const at = JSON.parse(html); return { getElementById: () => at && { getAttribute: (n) => (n in at ? at[n] : null) } }; } },
      });
      win.crypto = { getRandomValues: (a) => a.fill(1) };
      win.location.origin = 'https://mediaman.test';
      let opened = null;
      win.MM.playOn.register({
        id, label: 'TV', icon: 'play-on-cast', available: () => true,
        start: (what) => what.open().then((stream) => { opened = stream; return { name: 'TV', keep() {}, leave() {}, stop: () => Promise.resolve() }; }),
      });
      const btn = doc.body.appendChild(doc.createElement('button'));
      win.MM.playOn.open(btn, { what: () => ({ rating_key: '9001', position_s: 0, subtitle: '35' }) });
      await settle();
      click(doc, doc.querySelector('.play-on [data-key="' + id + '"]'));
      await settle();
      const asked = calls.filter((c) => c[1] === '/api/cast/stream').map((c) => c[2].text_tracks);
      out.bodies = (out.bodies || []).concat(calls.filter((c) => c[1] === '/api/cast/stream').map((c) => c[2]));
      out[id] = { asked, windowed: opened && opened.text_subtitles_windowed, vtt: opened && opened.subtitle_vtt };
    }
    return out;
  },
  // Only the open sheet tells the server a phone is near, so that it looks at the TVs more often.
  async asks() {
    const { win, calls, open } = await loaded();
    const gets = () => calls.filter((c) => c[0] === 'GET').map((c) => c[1]);
    win.MM.playOn.ready(() => {});
    await settle();
    const before = gets();
    await open();
    return { before, open: gets().slice(before.length) };
  },
  // A TV refuses the audio or subtitles chosen: said as either, not as subtitles alone.
  // An off TV last seen long ago: what its row says.
  async seenLongAgo() {
    const old = new Date(Date.now() - 60 * 864e5);
    const { doc, open } = await loaded({}, (method, url) => (url.split('?')[0] === '/api/tvs'
      ? { tvs: [{ id: 7, name: 'Den', kind: 'page', on: false, last_seen_at: old.toISOString() }] } : null));
    await open();
    return { said: doc.querySelectorAll('.play-on__row small').map((n) => n.textContent) };
  },
  async tracksRefused() {
    const { $ } = await paired((method, url) => (url === '/api/tvs/7/play' && method === 'POST' ? { refuse: { status: 409, error: 'track_unavailable' } } : null));
    const name = $('[data-key="name"]');
    name.value = 'Den';
    name.listeners.input.forEach((fn) => fn({ target: name }));
    (name.listeners.keydown || []).forEach((fn) => fn({ key: 'Enter', target: name, preventDefault() {}, stopPropagation() {} }));
    await settle();
    return said($);
  },
  // This device, chosen on a title's Play on while a TV is still starting it: the TV's start is
  // stopped once it answers, and the title plays here.
  async hereWhileStarting() {
    let answer;
    const { win, doc, calls } = await loaded({}, (method, url) => {
      if (url.split('?')[0] === '/api/tvs') return { tvs: [{ id: 7, name: 'TV', kind: 'page', on: true, play: null }] };
      if (url === '/api/tvs/7/play') return new Promise((resolve) => { answer = resolve; });
      return null;
    });
    const btn = doc.body.appendChild(win.MM.playOn.button('/watch/play/9001'));
    await settle();
    click(doc, btn);
    await settle();
    click(doc, doc.querySelector('.play-on [data-key="tv-7"]'));
    await settle();
    click(doc, doc.querySelector('.play-on [data-key="here"]'));
    await settle();
    const before = win.location.href || null;
    answer({ tv: { id: 7, name: 'TV', kind: 'page', on: true, play: { play_id: 'x1', rating_key: '9001', state: 'starting' } } });
    await settle();
    return { before, went: win.location.href || null, stopped: calls.filter((c) => c[1] === '/api/tvs/7/commands').map((c) => c[2]) };
  },
  // As above, with a TV that does not answer: it is said to be stopping at once, waited for a few
  // seconds, then told to stop whatever it has begun, and the title plays here.
  async hereWhileStartingSlow() {
    const timers = [];
    const toasts = [];
    let stopped;
    const { win, doc, calls } = await loaded({ setTimeout: (fn, ms) => timers.push({ fn, ms }) }, (method, url) => {
      if (url.split('?')[0] === '/api/tvs') return { tvs: [{ id: 7, name: 'TV', kind: 'page', on: true, play: null }] };
      if (url === '/api/tvs/7/play') return new Promise(() => {});
      if (url === '/api/tvs/7/commands') return new Promise((resolve) => { stopped = resolve; });
      return null;
    });
    win.UIFeedback = { toast: (t) => toasts.push(t), error: (t) => toasts.push(t) };
    const btn = doc.body.appendChild(win.MM.playOn.button('/watch/play/9001'));
    await settle();
    click(doc, btn);
    await settle();
    click(doc, doc.querySelector('.play-on [data-key="tv-7"]'));
    await settle();
    click(doc, doc.querySelector('.play-on [data-key="here"]'));
    await settle();
    const said = toasts.slice();
    const commands = () => calls.filter((c) => c[1] === '/api/tvs/7/commands').map((c) => c[2]);
    const before = { went: win.location.href || null, stopped: commands() };
    // The longest wait set so far is the one for the TV's answer; the wait for it to be called off is shorter.
    const capped = timers.filter((t) => t.ms <= 10000).map((t) => t.ms);
    timers.filter((t) => t.ms <= 10000).forEach((t) => t.fn());
    await settle();
    const asked = { went: win.location.href || null, stopped: commands() };
    if (stopped) stopped({ id: 1 });
    await settle();
    return { said, before, capped, asked, went: win.location.href || null };
  },
  async focus() {
    const { doc } = await paired();
    const at = doc.activeElement;
    return { focus: at.getAttribute && at.getAttribute('data-key'), selected: !!at.selected, value: at.value };
  },
  // A key that ends a word still being put together (Japanese, Chinese) is not a press of Go.
  async composing() {
    const { $, calls } = await paired();
    const name = $('[data-key="name"]');
    const before = calls.length;
    const e = { key: 'Enter', isComposing: true, target: name, preventDefault() { this.prevented = true; }, stopPropagation() {} };
    (name.listeners.keydown || []).forEach((fn) => fn(e));
    await settle();
    return { sent: calls.slice(before).filter((c) => c[0] !== 'GET'), prevented: !!e.prevented };
  },
  async enter() {
    const { $, calls } = await paired();
    const name = $('[data-key="name"]');
    name.value = 'Den';
    name.listeners.input.forEach((fn) => fn({ target: name }));
    const before = calls.length;
    const e = { key: 'Enter', target: name, preventDefault() { this.prevented = true; }, stopPropagation() {} };
    (name.listeners.keydown || []).forEach((fn) => fn(e));
    await settle();
    return { sent: calls.slice(before).filter((c) => c[0] !== 'GET'), prevented: !!e.prevented };
  },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
