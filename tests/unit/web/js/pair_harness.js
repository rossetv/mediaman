// Runs the real pair.js on the fake DOM and prints one scenario's outcome as JSON.
// Usage: node pair_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, settle } = require('./fake_dom.js');

const FILE = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/pair.js');
const DOM = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/core/dom.js');

let timerId = 0;
let held = null;
const cancelled = new Set();
const runHeld = () => { held.splice(0).forEach(([id, fn]) => { if (!cancelled.has(id)) fn(); }); };

function page(hash, answers, yes = true, owned = Promise.resolve({ tvs: [] }), opens = []) {
  const doc = makeDocument();
  const input = (id) => ['input', { id }];
  doc.body.appendChild(build(doc, ['main', {},
    ['form', { id: 'pair-form' }, ['p', { id: 'pair-ask' }], ['ol', { id: 'pair-steps' }],
      ['div', { id: 'pair-boxes' }, ['i', {}], ['i', {}], ['i', {}], ['i', {}], ['i', {}], ['i', {}], input('pair-code')],
      ['p', { id: 'pair-why' }, 'Only pair a TV you can see.'], ['button', { id: 'pair-agree' }]],
    ['form', { id: 'pair-match-form' },
      ['div', { id: 'pair-match-boxes' }, ['i', {}], ['i', {}], input('pair-match')],
      ['p', { id: 'pair-match-why' }], ['button', { id: 'pair-match-go' }], ['button', { id: 'pair-stop' }]],
    ['div', { id: 'pair-stopped' }, ['p', { id: 'pair-stopped-ok', tabindex: '-1' }]],
    ['form', { id: 'pair-name-form' }, ['p', { id: 'pair-ok', tabindex: '-1' }],
      ['button', { class: 'fpill' }, 'Living room'], ['button', { class: 'fpill' }, 'Bedroom TV'],
      input('pair-name'), ['p', { id: 'pair-name-why' }], ['button', { id: 'pair-save' }]],
    ['div', { id: 'pair-done' }, ['p', { id: 'pair-ready', tabindex: '-1' }], ['span', { id: 'pair-ready-name' }],
      ['ul', { id: 'pair-people' }], ['p', { id: 'pair-people-say' }]]]));
  const $ = (id) => doc.getElementById(id);
  ['pair-agree', 'pair-name-form', 'pair-done', 'pair-ask', 'pair-match-form', 'pair-stopped'].forEach((id) => { $(id).hidden = true; });
  ['pair-form', 'pair-steps'].forEach((id) => { $(id).hidden = false; });
  $('pair-code').value = $('pair-name').value = $('pair-match').value = '';
  const sent = [];
  const asked = [];
  const opened = [];
  // The first call about a link's code: not answered, at once, leaving the code typed in, unless a
  // scenario says how, so that the naming scenarios start from one press.
  const open = (body) => {
    opened.push(body.code);
    const next = opens.shift();
    if (!next) return { then: (ok, no) => no({ error: 'http_500' }) };
    if (next.then) return next;
    return next.error ? Promise.reject(next) : Promise.resolve(next);
  };
  const later = new Map();
  const answer = (url, body) => {
    if (url === '/api/tvs/pair/open') return open(body);
    sent.push([url, body]);
    const next = answers.shift();
    return next.error ? Promise.reject(next) : Promise.resolve(next);
  };
  const location = { hash, pathname: '/pair' };
  const replaced = [];
  const listeners = {};
  const ctx = vm.createContext({
    document: doc, location, history: { replaceState: (a, b, url) => { replaced.push(url); location.hash = ''; } },
    MM: { api: { get: () => (Array.isArray(owned) ? owned.shift() : owned), post: answer, patch: answer, messageOf: (e, d) => (e && e.words) || d } },
    UIFeedback: { confirm: (o) => { asked.push(o.body); return Promise.resolve(yes); } },
    setTimeout: (fn, ms) => {
      const id = ++timerId;
      // A code running out is minutes away: a scenario lets that time pass itself.
      if (ms > 1000) later.set(id, [fn, ms]);
      else if (held) held.push([id, fn]);
      else Promise.resolve().then(() => { if (!cancelled.has(id)) fn(); });
      return id;
    },
    clearTimeout: (id) => { cancelled.add(id); later.delete(id); },
    window: { addEventListener: (t, fn) => { listeners[t] = fn; } },
  });
  ctx.window.MM = ctx.MM;
  vm.runInContext(fs.readFileSync(DOM, 'utf8'), ctx);
  vm.runInContext(fs.readFileSync(FILE, 'utf8'), ctx);
  const fire = (id, type) => $(id).listeners[type].forEach((fn) => fn({ preventDefault() {} }));
  return {
    $, sent, opened, asked, replaced, fire, location,
    waits: () => [...later.values()].map(([, ms]) => ms),
    elapse: async () => { const due = [...later.values()]; later.clear(); due.forEach(([fn]) => fn()); await settle(); },
    number: async (text) => { $('pair-match').value = text; fire('pair-match', 'input'); await settle(); },
    press: async (id, type) => { fire(id, type); await settle(); },
    go: () => $('pair-match-go').getAttribute('aria-disabled'),
    agreeOff: () => $('pair-agree').getAttribute('aria-disabled'),
    bad: () => $('pair-boxes').classList.contains('is-bad'),
    scan(h) { location.hash = h; listeners.hashchange(); },
    type: async (text) => { $('pair-code').value = text; fire('pair-code', 'input'); await settle(); },
    say: () => [$('pair-why').className, $('pair-why').textContent],
    boxes: () => $('pair-boxes').querySelectorAll('i').map((b) => b.textContent).join(''),
    pills: () => doc.querySelectorAll('.fpill').map((b) => b.getAttribute('aria-pressed')),
    shown: () => ['pair-form', 'pair-match-form', 'pair-stopped', 'pair-name-form', 'pair-done'].filter((id) => !$(id).hidden),
    focused: () => doc.activeElement.id,
  };
}
const TV = { tv: { id: 7, name: 'TV' } };

const ASK = { match_needed: true, expires_in_s: 240 };
// An answer that waits until the scenario gives it.
function deferred() {
  let land;
  let fail;
  const promise = new Promise((resolve, reject) => { land = resolve; fail = reject; });
  return [promise, land, fail];
}
const linked = (answers, opens) => page('#482916', answers, true, undefined, opens);

const scenarios = {
  async slowLink() {
    const [wait, land] = deferred();
    const p = linked([], [wait]);
    const before = [p.shown(), p.go()];
    await p.number('47');
    before.push(p.go());
    await p.press('pair-match-form', 'submit');
    const early = p.sent.length;
    land(ASK);
    await settle();
    return { before, early, go: p.go(), left: p.$('pair-match').value, waits: p.waits(), opened: p.opened };
  },
  async link() {
    const [wait, land] = deferred();
    const p = linked([wait], [ASK]);
    await settle();
    const step = { shown: p.shown(), focused: p.focused(), go: p.go(), says: p.$('pair-match-why').textContent, waits: p.waits() };
    await p.number('a4');
    await p.press('pair-match-form', 'submit');
    const one = [p.$('pair-match').value, p.go(), p.sent.length];
    await p.number(' 4 71');
    const two = [p.$('pair-match').value, p.go(), p.sent.length];
    await p.press('pair-match-form', 'submit');
    await p.press('pair-match-form', 'submit');
    await p.press('pair-stop', 'click');
    await p.elapse();
    const sending = [p.$('pair-match-why').textContent, p.go(), p.shown(), p.sent.length];
    land(TV);
    await settle();
    return { step, one, two, sending, sent: p.sent, shown: p.shown(), left: p.$('pair-match').value };
  },
  async typedNumber() {
    const p = page('', [{ error: 'match_needed', data: { expires_in_s: 90 } }]);
    await p.type('482916');
    const step = [p.shown(), p.focused(), p.waits(), p.opened.length];
    await p.number('4');
    await p.elapse();
    return { step, shown: p.shown(), bad: p.bad(), says: p.say(), boxes: p.boxes(), focused: p.focused(), left: p.$('pair-match').value };
  },
  async numberRefused() {
    const out = {};
    for (const error of ['wrong_match', 'wrong_code', 'too_many_tries', 'too_many_tvs', 'network_error']) {
      const p = linked([{ error }], [ASK]);
      await settle();
      await p.number('47');
      await p.press('pair-match-form', 'submit');
      out[error] = { shown: p.shown(), bad: p.bad(), says: p.say(), left: p.$('pair-match').value, waits: p.waits() };
    }
    return out;
  },
  async stop() {
    const [wait] = deferred();
    const p = linked([wait], [ASK]);
    await settle();
    await p.number('4');
    await p.press('pair-stop', 'click');
    return { sent: p.sent, shown: p.shown(), focused: p.focused(), left: p.$('pair-match').value, waits: p.waits() };
  },
  async openUnanswered() {
    const p = linked([TV], [{ error: 'network_error', words: 'No answer' }]);
    await settle();
    const after = { shown: p.shown(), boxes: p.boxes(), off: p.agreeOff(), agree: !p.$('pair-agree').hidden, says: p.say() };
    await p.press('pair-form', 'submit');
    return { after, sent: p.sent };
  },
  async openRefused() {
    const out = [];
    for (const error of ['wrong_code', 'too_many_tries', 'too_many_tvs']) {
      const p = linked([], [{ error }]);
      await settle();
      out.push([p.shown(), p.bad(), p.say()[1], p.boxes()]);
    }
    return out;
  },
  async linkedAgain() {
    const out = [];
    for (const leave of ['step', 'stopped']) {
      const p = linked([{ ok: true }], [ASK]);
      await settle();
      await p.number('4');
      if (leave === 'stopped') await p.press('pair-stop', 'click');
      p.scan('#111222');
      await settle();
      out.push({ shown: p.shown(), boxes: p.boxes(), waits: p.waits(), left: p.$('pair-match').value, opened: p.opened });
    }
    // The answer about the link before comes late.
    const [wait, land] = deferred();
    const p = linked([], [wait]);
    p.scan('#111222');
    land(ASK);
    await settle();
    out.push({ shown: p.shown(), boxes: p.boxes() });
    return out;
  },
  async fromQr() {
    const p = page('#482916', [TV, { tv: { id: 7, name: 'Bedroom TV' } }]);
    await settle();
    const before = { sent: p.sent.length, boxes: p.boxes(), agree: !p.$('pair-agree').hidden, readOnly: p.$('pair-code').readOnly, replaced: p.replaced };
    p.fire('pair-form', 'submit');
    p.fire('pair-form', 'submit');
    await settle();
    const named = { shown: p.shown(), name: p.$('pair-name').value, pills: p.pills() };
    p.$('pair-name').value = ' Bedroom TV ';
    p.fire('pair-name-form', 'submit');
    await settle();
    return { before, named, sent: p.sent, shown: p.shown(), says: p.$('pair-ready-name').textContent, focused: p.focused() };
  },
  async typed() {
    const p = page('', [{ error: 'wrong_code' }, { error: 'too_many_tries' }, { error: 'too_many_tvs' }, { error: 'http_502', words: 'Away' }, TV]);
    await p.type('48a29');
    const early = p.sent.length;
    const out = [];
    for (const code of ['482 916', '111111', '222222', '333333']) { await p.type(code); out.push([p.sent[p.sent.length - 1][1].code, p.say(), p.$('pair-code').value]); }
    const view = { readOnly: p.$('pair-code').readOnly, ask: !p.$('pair-ask').hidden, agree: !p.$('pair-agree').hidden, steps: !p.$('pair-steps').hidden };
    p.fire('pair-form', 'submit');
    await settle();
    return { early, out, view, last: p.sent[p.sent.length - 1], shown: p.shown() };
  },
  // After a failed send the button stays; a code edited to fewer than six numbers is pressed.
  async shortPress() {
    const p = page('', [{ error: 'http_502', words: 'Away' }]);
    await p.type('482916');
    await p.type('4829');
    p.$('pair-agree').focus();
    p.fire('pair-form', 'submit');
    await settle();
    return { sent: p.sent.length, says: p.say(), focused: p.focused(), agree: !p.$('pair-agree').hidden };
  },
  // Refused, at the code and at the name, for a password the person must change first.
  async sentAway() {
    const refused = { error: 'http_403', status: 403, data: { detail: 'password_change_required', redirect: '/force-password-change' } };
    const p = page('', [refused]);
    await p.type('482916');
    const q = page('#482916', [TV, refused]);
    q.fire('pair-form', 'submit');
    await settle();
    q.$('pair-name').value = 'Den';
    q.fire('pair-name-form', 'submit');
    await settle();
    return { code: p.location.href || null, name: q.location.href || null };
  },
  async joined() {
    const avatars = { amy: '/api/avatars/2?v=ab' };
    const p = page('#482916', [{ tv: { id: 7, name: 'Living room', people: ['amy', 'bob'], avatars } }]);
    p.fire('pair-form', 'submit');
    await settle();
    const faces = p.$('pair-people').querySelectorAll('.avatar').map((a) => {
      const img = a.querySelector('img');
      return [a.querySelector('.avatar__letter').textContent, img ? img.getAttribute('src') : null, img ? img.hasAttribute('data-broken-on-error') : null];
    });
    return {
      asked: p.asked, sent: p.sent.map((s) => s[1]), shown: p.shown(), says: p.$('pair-ready-name').textContent,
      people: p.$('pair-people').querySelectorAll('li').map((li) => li.querySelectorAll('span').pop().textContent), listed: !p.$('pair-people').hidden,
      faces,
    };
  },
  async again() {
    const p = page('#482916', [{ tv: { id: 7, name: 'Den' } }, { error: 'x', words: 'Away' }]);
    p.fire('pair-form', 'submit');
    await settle();
    const name = p.$('pair-name').value;
    p.$('pair-name').value = '  ';
    p.fire('pair-name-form', 'submit');
    await settle();
    const empty = [p.sent.length, p.$('pair-name-why').textContent];
    p.$('pair-name').value = 'Den 2';
    p.fire('pair-name-form', 'submit');
    await settle();
    const failed = [p.shown(), p.$('pair-name-why').textContent];
    p.scan('#111222');
    return { name, empty, failed, scanned: [p.shown(), p.boxes(), p.sent.length] };
  },
  async twoTvs() {
    const mine = { tvs: [{ id: 3, name: 'Living room' }, { id: 4, name: 'Living room 2' }, { id: 7, name: 'TV' }] };
    const p = page('#482916', [TV], true, Promise.resolve(mine));
    p.fire('pair-form', 'submit');
    await settle();
    const first = [p.$('pair-name').value, p.$('pair-name-why').textContent];
    p.$('pair-name').value = 'Living room';
    p.$('pair-name').listeners.input.forEach((fn) => fn({}));
    const same = [p.$('pair-name-why').className, p.$('pair-name-why').textContent];
    p.$('pair-name').value = ' living room 2 ';
    p.$('pair-name').listeners.input.forEach((fn) => fn({}));
    const folded = p.$('pair-name-why').textContent;
    p.$('pair-name').value = 'Attic';
    p.$('pair-name').listeners.input.forEach((fn) => fn({}));
    return { first, same, folded, fresh: p.$('pair-name-why').textContent, shown: p.shown() };
  },
  async lateList() {
    let land;
    const late = new Promise((resolve) => { land = resolve; });
    const mine = { tvs: [{ id: 3, name: 'Living room' }, { id: 7, name: 'TV' }] };
    const untouched = page('#482916', [TV], true, late);
    untouched.fire('pair-form', 'submit');
    await settle();
    const before = [untouched.shown(), untouched.$('pair-name').value];
    land(mine);
    await settle();
    const after = untouched.$('pair-name').value;
    let land2;
    const late2 = new Promise((resolve) => { land2 = resolve; });
    const typed = page('#482916', [TV], true, late2);
    typed.fire('pair-form', 'submit');
    await settle();
    typed.$('pair-name').value = 'Living room';
    typed.$('pair-name').listeners.input.forEach((fn) => fn({}));
    land2(mine);
    await settle();
    return { before, after, typed: [typed.$('pair-name').value, typed.$('pair-name-why').textContent] };
  },
  async listDuringSave() {
    let land;
    const late = new Promise((resolve) => { land = resolve; });
    const p = page('#482916', [TV, { error: 'x', words: 'Away' }], true, late);
    p.fire('pair-form', 'submit');
    await settle();
    p.fire('pair-name-form', 'submit');
    land({ tvs: [{ id: 3, name: 'Living room' }] });
    await settle();
    return { sent: p.sent[1], name: p.$('pair-name').value, says: p.$('pair-name-why').textContent };
  },
  async secondPairing() {
    let land;
    const first = new Promise((resolve) => { land = resolve; });
    const second = Promise.resolve({ tvs: [{ id: 3, name: 'Den' }] });
    const p = page('#482916', [TV, { tv: { id: 8, name: 'TV' } }], true, [first, second]);
    p.fire('pair-form', 'submit');
    await settle();
    p.scan('#111222');
    p.fire('pair-form', 'submit');
    await settle();
    land({ tvs: [{ id: 3, name: 'Living room' }] });
    await settle();
    return { shown: p.shown(), name: p.$('pair-name').value };
  },
  async rewrite() {
    const p = page('#482916', [TV], true, Promise.resolve({ tvs: [{ id: 3, name: 'Living room' }] }));
    p.fire('pair-form', 'submit');
    await settle();
    const why = p.$('pair-name-why');
    const writes = [];
    let text = why.textContent;
    Object.defineProperty(why, 'textContent', { get: () => text, set: (v) => { writes.push(v); text = v; } });
    let spaced = null;
    for (const v of ['Living  room', 'living room ', 'Living room']) {
      p.$('pair-name').value = v;
      p.$('pair-name').listeners.input.forEach((fn) => fn({}));
      if (spaced === null) spaced = text;
    }
    return { writes, text, spaced };
  },
  async repeatedErrors() {
    const p = page('#482916', [TV, { error: 'x', words: 'Away' }, { error: 'x', words: 'Away' }], true);
    p.fire('pair-form', 'submit');
    await settle();
    const why = p.$('pair-name-why');
    const writes = [];
    let text = why.textContent;
    Object.defineProperty(why, 'textContent', { get: () => text, set: (v) => { writes.push(v); text = v; } });
    p.fire('pair-name-form', 'submit');
    await settle();
    p.fire('pair-name-form', 'submit');
    await settle();
    const failed = writes.slice();
    writes.length = 0;
    p.$('pair-name').value = '  ';
    p.fire('pair-name-form', 'submit');
    await settle();
    p.fire('pair-name-form', 'submit');
    await settle();
    return { failed, empty: writes };
  },
  async lateError() {
    held = [];
    const p = page('#482916', [TV, { error: 'x', words: 'Away' }, { error: 'x', words: 'Away' }, { tv: { id: 7, name: 'Den' } }], true);
    p.fire('pair-form', 'submit');
    await settle();
    p.fire('pair-name-form', 'submit');
    await settle();
    p.$('pair-name').value = 'Attic';
    p.$('pair-name').listeners.input.forEach((fn) => fn({}));
    runHeld();
    const typed = p.$('pair-name-why').textContent;
    p.fire('pair-name-form', 'submit');
    await settle();
    p.fire('pair-name-form', 'submit');
    await settle();
    runHeld();
    return { typed, saved: [p.shown(), p.$('pair-name-why').textContent] };
  },
  async badList() {
    const out = [];
    for (const answer of [{}, { tvs: null }, { tvs: [null, { id: 1 }] }, undefined]) {
      const p = page('#482916', [TV], true, Promise.resolve(answer));
      p.fire('pair-form', 'submit');
      await settle();
      out.push([p.shown(), p.$('pair-name').value]);
    }
    return out;
  },
  async rescan() {
    let land;
    const late = new Promise((resolve) => { land = resolve; });
    const p = page('#482916', [TV], true, late);
    p.fire('pair-form', 'submit');
    await settle();
    p.scan('#111222');
    land({ tvs: [{ id: 3, name: 'Living room' }] });
    await settle();
    return { shown: p.shown(), name: p.$('pair-name').value };
  },
  async noList() {
    const p = page('#482916', [TV], true, Promise.reject({ error: 'http_500' }));
    p.fire('pair-form', 'submit');
    await settle();
    return { name: p.$('pair-name').value, shown: p.shown() };
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)), (e) => { console.error(e); process.exit(1); });
