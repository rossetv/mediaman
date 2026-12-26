// Runs the real profile-security.js over the ids of its template and prints what each scenario did
// as JSON. Usage: node profile_security_harness.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, fire, settle } = require('./fake_dom.js');

const WEB = path.resolve(__dirname, '../../../../src/mediaman/web');
const read = (file) => fs.readFileSync(path.join(WEB, file), 'utf8');
const template = read('templates/_profile_security.html');

const KEYS = [
  { public_id: 'mac', name: 'Mac', added: '2026-12-12T08:00:00+00:00', last_used: '2026-12-11T09:00:00+00:00', this_device: false, can_remove: true },
  { public_id: 'phone', name: '<b>Amy</b>', added: '2026-11-14T08:00:00+00:00', last_used: null, this_device: true, can_remove: false },
];
const ADMIN = { passkeys: KEYS, site: 'media.example.com', at_site: true, codes_left: 8, codes_saved: true, two_step: false, role: 'admin' };
const VIEWER = { passkeys: [], site: 'media.example.com', at_site: true, codes_left: 0, codes_saved: false, two_step: false, role: 'viewer' };

// The pane as the template and its macros give it, with the server answering from `answers`.
async function pane(data, opts = {}) {
  const doc = makeDocument();
  const element = doc.createElement('i').constructor.prototype;
  element.select = () => {};
  // Nothing under a hidden element takes the focus, as in a browser.
  element.focus = function () { if (!this.closest('[hidden]')) this.ownerDocument.activeElement = this; };
  Object.defineProperty(element, 'hidden', {
    configurable: true,
    get() { return this.hasAttribute('hidden'); },
    set(on) { this.toggleAttribute('hidden', !!on); },
  });
  const root = doc.body.appendChild(doc.createElement('div'));
  root.setAttribute('data-you-group', 'profile');
  const make = (parent, tag, attrs = {}) => {
    const el = parent.appendChild(doc.createElement(tag));
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
    return el;
  };
  make(root, 'h2', { class: 'yo-name', title: 'amy' });
  const row = make(root, 'button', { id: 'account-row-security' });
  make(row, 'span', { 'data-row-value': '' });
  const out = { calls: [], toasts: [], asked: [], went: [], what: [], backs: 0 };
  make(make(root, 'button', { id: 'account-row-devices' }), 'span', { 'data-row-value': '' }).textContent = '3 sign-ins';
  make(root, 'button', { 'data-you-back': '' }).click = () => { out.backs += 1; };
  for (const m of template.matchAll(/\bid="([\w-]+)"/g)) make(root, m[1] === 'sec-two-form' ? 'form' : 'div', { id: m[1] });
  const at = (id) => doc.getElementById(id);
  make(at('sec-add'), 'span', { 'data-add-label': '' });
  const boxes = make(root, 'div', { id: 'sec-code-boxes', class: 'pk-code' });
  for (let i = 0; i < 6; i++) make(boxes, 'i');
  const input = make(boxes, 'input', { id: 'sec-code' });
  input.value = '';
  const codes = make(at('sec-new-codes'), 'div', { id: 'sec-codes-list' });
  make(codes, 'ul', { class: 'pk-codes' });
  make(codes, 'button', { 'data-codes-copy': '' });
  make(codes, 'button', { 'data-codes-save': '' });

  const answers = { 'GET /api/account/security': data, ...opts.answers };
  const api = (method) => (url, body) => {
    const key = method + ' ' + url;
    if (method !== 'GET') out.calls.push(body ? key + ' ' + JSON.stringify(body) : key);
    const next = typeof answers[key] === 'function' ? answers[key]() : answers[key];
    if (next === undefined) return Promise.resolve({ ok: true });
    return next.error ? Promise.reject(next) : Promise.resolve(next);
  };
  const stored = opts.stored || {};
  const ctx = {
    document: doc, Promise, encodeURIComponent,
    setTimeout: () => 0, clearTimeout: () => {},
    localStorage: {
      getItem: (k) => (k in stored ? stored[k] : null),
      setItem: (k, v) => { stored[k] = v; },
      removeItem: (k) => { delete stored[k]; },
    },
    UIFeedback: {
      toast: (text) => out.toasts.push(text),
      error: (text) => out.toasts.push(text),
      confirm: (o) => { out.asked.push([o.title, o.body]); return Promise.resolve(true); },
    },
  };
  ctx.window = ctx;
  ctx.location = { pathname: '/', search: '?you=profile/security', hash: '' };
  ctx.Date = class extends Date { static now() { return Date.UTC(2026, 11, 12, 12); } };
  vm.createContext(ctx);
  vm.runInContext(read('static/js/core/dom.js'), ctx);
  ctx.MM.dom.placed = () => {};
  ctx.MM.api = {
    get: api('GET'), post: api('POST'), put: api('PUT'), delete: api('DELETE'),
    messageOf: (err, fallback) => err.message || fallback,
  };
  ctx.MM.passkey = { works: () => opts.works !== false, make: () => Promise.resolve({ id: 'cred' }) };
  ctx.MM.reauth = { run: (action, o) => { out.what.push(o.what); return action(); } };
  ctx.MM.you = { go: (to) => out.went.push(to) };
  ctx.MM.settings = { rows: { leave: (el, o) => { el.remove(); o.done(); } } };
  ctx.MM.qr = { svg: () => '' };
  vm.runInContext(read('static/js/passkey-parts.js'), ctx);
  vm.runInContext(read('static/js/profile-security.js'), ctx);
  await settle();

  const view = async (name) => {
    fire(doc, root, 'mm:you-shown', { detail: { group: 'profile', view: name } });
    await settle();
  };
  const press = async (el, type = 'click') => { fire(doc, el, type); await settle(); };
  await view('profile/security');
  const text = (id) => (at(id).hidden ? null : at(id).textContent);
  const rows = () => at('sec-keys').children.map((li) => ({
    name: li.querySelector('.me-lbl') && li.querySelector('.me-lbl').textContent,
    sub: li.querySelector('.me-sub') && li.querySelector('.me-sub').textContent,
    remove: !!li.querySelector('.btn--ghost'),
  }));
  return { doc, at, out, view, press, text, rows, input, stored, rowValue: () => row.textContent };
}

async function scenarios() {
  const out = {};

  let p = await pane(ADMIN);
  out.admin = {
    rows: p.rows(), hub: p.rowValue(), note: p.text('sec-keys-note'), two: p.at('sec-two').hidden,
    left: p.text('sec-codes-left'), devices: p.text('sec-devices'),
  };
  await p.press(p.at('sec-keys').children[1].querySelector('.btn--ghost'));
  out.removed = { asked: p.out.asked, calls: p.out.calls, what: p.out.what, toasts: p.out.toasts };

  p = await pane({ ...VIEWER, passkeys: [{ ...KEYS[0] }] });
  await p.press(p.at('sec-keys').children[0].querySelector('.btn--ghost'));
  out.viewerLast = p.out.asked[0][1];

  p = await pane(VIEWER);
  out.viewer = {
    hub: p.rowValue(), list: p.at('sec-keys').hidden, add: p.at('sec-add').textContent,
    addHidden: p.at('sec-add').hidden, two: p.at('sec-two').hidden, codes: p.at('sec-codes').hidden,
  };

  p = await pane({ ...ADMIN, site: null });
  out.noSite = {
    list: p.at('sec-keys').hidden, add: p.at('sec-add').hidden, note: p.text('sec-keys-note'),
    two: p.at('sec-two').hidden, hub: p.rowValue(),
  };
  p = await pane(ADMIN, { works: false });
  out.noPasskeys = { add: p.at('sec-add').hidden, note: p.text('sec-keys-note'), rows: p.rows().length };

  // At another address the browser may well have no passkeys at all, as over plain http.
  p = await pane({ ...ADMIN, origin: 'https://media.example.com', at_site: false }, { works: false });
  out.elsewhere = {
    add: p.at('sec-add').hidden, note: p.text('sec-keys-note'),
    link: p.at('sec-keys-note').querySelector('a').getAttribute('href'), rows: p.rows().length,
  };

  const MADE = { passkey: { public_id: 'mac', name: 'Mac' }, next: 'done' };
  for (const [name, finish] of [['cancelled', 'cancel'], ['saved', 'save']]) {
    p = await pane(ADMIN, {
      answers: { 'POST /api/account/passkeys/options': { id: 'c', publicKey: {} }, 'POST /api/account/passkeys': MADE },
    });
    await p.press(p.at('sec-add'));
    const form = p.at('sec-keys').querySelector('form');
    p.out.calls.length = 0;
    if (finish === 'cancel') await p.press(form.querySelector('.btn--ghost'));
    else {
      form.querySelector('.inp').value = '  Kitchen  ';
      await p.press(form, 'submit');
    }
    out[name] = { calls: p.out.calls, toasts: p.out.toasts, open: !!p.at('sec-keys').querySelector('form') };
  }

  const first = { ...VIEWER, passkeys: [] };
  p = await pane(first, {
    answers: {
      'POST /api/account/passkeys/options': { id: 'c', publicKey: {} },
      'POST /api/account/passkeys': () => { first.passkeys = [{ ...KEYS[0] }]; return MADE; },
    },
  });
  await p.press(p.at('sec-add'));
  out.firstFocused = p.doc.activeElement === p.at('sec-keys').querySelector('.inp');

  p = await pane(VIEWER, {
    answers: {
      'GET /api/account/security': () => ({ ...VIEWER }),
      'POST /api/account/two-step': { secret: 'ABCDEFGH', uri: 'otpauth://x' },
      'POST /api/account/two-step/confirm': { codes: ['AAAA-BBBB'] },
    },
  });
  for (let turn = 0; turn < 2; turn++) {
    await p.press(p.at('sec-two-tog'));
    await p.view('profile/security/two-step');
    out.typable = !p.input.readOnly && !p.input.disabled;
    p.input.value = '123456';
    await p.press(p.input, 'input');
    await p.view('profile/security');
    p.input.value = '';
  }

  const coded = {};
  const refusals = [
    { error: 'wrong_code' }, { error: 'locked', data: { minutes: 10 } }, { error: 'locked', data: { minutes: 1 } },
    { error: 'codes_needed', message: 'server words' }, { error: 'not_now' },
  ];
  for (const refusal of refusals) {
    p = await pane(VIEWER, {
      answers: {
        'POST /api/account/two-step': { secret: 'ABCDEFGH', uri: 'otpauth://x' },
        'POST /api/account/two-step/confirm': refusal,
      },
    });
    await p.press(p.at('sec-two-tog'));
    await p.view('profile/security/two-step');
    p.input.value = '123456';
    await p.press(p.input, 'input');
    coded[refusal.error + ((refusal.data || {}).minutes || '')] = { said: p.text('sec-said'), off: p.at('sec-turn-on').disabled === true };
  }
  out.refused = coded;

  out.codesRow = [];
  for (const [codes_left, codes_saved] of [[8, false], [8, true], [0, false], [0, true]]) {
    p = await pane({ ...ADMIN, codes_left, codes_saved });
    out.codesRow.push(p.text('sec-codes-left'));
  }

  const MAKE = 'POST /api/account/recovery-codes';
  let saved = true;
  p = await pane(ADMIN, {
    answers: {
      'GET /api/account/security': () => ({ ...ADMIN, codes_saved: saved }),
      [MAKE]: () => { saved = false; return { id: 'one', codes: ['AAAA-BBBB'] }; },
      [MAKE + '/saved']: () => { saved = true; return { ok: true }; },
    },
  });
  await p.press(p.at('account-new-codes'));
  await p.view('profile/security/codes');
  await p.view('profile/security');
  out.left = { left: p.text('sec-codes-left'), toasts: p.out.toasts.slice(), list: p.at('sec-codes-list').textContent };
  await p.press(p.at('account-new-codes'));
  await p.view('profile/security/codes');
  p.out.toasts.length = 0;
  await p.press(p.at('sec-codes-done'));
  await p.view('profile/security');
  out.kept = { left: p.text('sec-codes-left'), toasts: p.out.toasts, backs: p.out.backs, calls: p.out.calls.slice(-1) };

  p = await pane(ADMIN, {
    answers: { [MAKE]: { id: 'one', codes: ['AAAA-BBBB'] }, [MAKE + '/saved']: { error: 'codes_replaced' } },
  });
  await p.press(p.at('account-new-codes'));
  await p.view('profile/security/codes');
  await p.press(p.at('sec-codes-done'));
  await p.view('profile/security');
  out.replaced = { toasts: p.out.toasts, backs: p.out.backs, list: p.at('sec-codes-list').textContent };

  // The row is right even where mediaman can't be reached to be asked again.
  let reads = 0;
  p = await pane(ADMIN, {
    answers: {
      'GET /api/account/security': () => ((reads += 1) > 2 ? { error: 'offline' } : ADMIN),
      [MAKE]: { codes: ['AAAA-BBBB'] },
    },
  });
  out.unread = [];
  for (const done of [false, true]) {
    await p.press(p.at('account-new-codes'));
    await p.view('profile/security/codes');
    if (done) await p.press(p.at('sec-codes-done'));
    await p.view('profile/security');
    out.unread.push(p.text('sec-codes-left'));
  }

  p = await pane(ADMIN);
  await p.view('profile/security/codes');
  await p.view('profile/security/two-step');
  out.byAddress = p.out.went;
  return out;
}

scenarios().then((out) => process.stdout.write(JSON.stringify(out)));
