'use strict';
/* Runs login.js, and login-step.js on the second step, against a fake DOM with the passkey's parts
   as login.html and login_step.html draw them. Usage: node login_step_harness.js <json options>;
   prints JSON. options: page "signin" | "passkey" | "code", href, noPasskeys, offline, press,
   refuse (the browser turns the passkey down), offered (the field's offer is taken), replies
   {url: [status, body, headers]}, digits (typed into the code field, then the form is sent),
   stored, unticked. */
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, click, fire, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const opts = JSON.parse(process.argv[2] || '{}');
const kind = opts.page || 'signin';

const line = (id, words, attrs) => ['div', { class: 'login-msg is-wait', id, role: 'alert', ...attrs }, ['svg', {}], ['span', {}, words]];
const hidden = [line('login-down', 'Couldn’t reach mediaman.'), line('login-passkey', 'Not through.'), line('login-limit', '')];
const pkButton = (id) => ['button', { class: 'login-btn', type: 'button', id }, ['span', { class: 'btn-label' }, 'Sign in with a passkey']];
const submit = (words) => ['button', { class: 'login-btn', type: 'submit' }, ['span', { class: 'btn-label' }, words]];

const bodies = {
  signin: [...hidden,
    ['div', { class: 'login-form', 'data-passkey': '' }, pkButton('signin-pk')],
    ['form', { class: 'login-form', method: 'post', 'data-submit-guard': '' },
      ['input', { id: 'username', type: 'text' }], ['div', { class: 'login-box' }, ['input', { id: 'password', type: 'password' }]],
      ['input', { id: 'remember', type: 'checkbox' }], submit('Sign in')]],
  passkey: [...hidden,
    ['div', { 'data-no-passkey': '' }, line('none', 'No passkeys here.')],
    ['div', { 'data-passkey': '' }, line('nearly', 'Nearly there.')],
    ['div', { class: 'login-form', 'data-passkey': '' }, pkButton('step-pk')],
    ['a', { 'data-next-link': '', href: 'https://mm.test/login' }],
    ['div', { class: 'pk-links' },
      ['form', { action: '/login/step' }, submit('Use a recovery code')],
      ['form', { action: '/login', id: 'step-back' }, submit('Back')]]],
  code: [...hidden,
    ['form', { class: 'login-form', method: 'post', action: '/login/code', 'data-submit-guard': '' },
      ['div', { class: 'pk-code', id: 'code-boxes' }, ['input', { id: 'code', maxlength: '6' }]], submit('Sign in')],
    ['div', { class: 'pk-links' }, ['form', { action: '/login', id: 'step-back' }, submit('Back')]]],
};

const doc = makeDocument();
doc.body.appendChild(build(doc, ['main', {},
  ['div', { class: 'login-page login-page--signin' },
    ['div', { class: 'mm-sky' }, ['i', {}], ['i', {}]],
    ['div', { class: 'login-card' }, ['div', { class: 'login-body' }, ...bodies[kind]]]]]));
doc.querySelectorAll('[data-passkey]').forEach((el) => { el.hidden = true; });
['login-down', 'login-passkey', 'login-limit'].forEach((id) => { doc.getElementById(id).hidden = true; });
const user = doc.getElementById('username');
const pass = doc.getElementById('password');
if (user) { user.value = ''; pass.value = ''; doc.getElementById('remember').checked = !opts.unticked; }
const codeInput = doc.getElementById('code');
if (codeInput) codeInput.value = '';
if (opts.noPasskeys) doc.documentElement.className = 'no-passkeys';

const url = new URL(opts.href || 'https://mm.test/login');
const store = new Map(Object.entries(opts.stored || {}));
const calls = [];
const assigned = [];
const used = [];
const listeners = {};
const timers = [];
const ctx = {
  document: doc, console, URLSearchParams, JSON, Date, Array, Promise, Math, Error,
  location: { search: url.search, pathname: url.pathname, hash: url.hash, assign: (to) => assigned.push(to) },
  history: { state: null, replaceState: () => {} },
  navigator: { onLine: !opts.offline },
  sessionStorage: {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
  },
  getComputedStyle: () => ({ transform: 'none' }),
  matchMedia: () => ({ matches: true }),
  setTimeout(fn, ms) { timers.push({ fn, ms }); return timers.length; },
  clearTimeout() {},
  requestAnimationFrame(fn) { fn(); },
  addEventListener(type, fn) { listeners[type] = fn; },
  fetch(to, init) {
    calls.push({ url: to, body: JSON.parse(init.body) });
    const [status, body, headers] = (opts.replies || {})[to] ||
      (to.endsWith('passkey') && to !== '/login/step/passkey' ? [200, { ok: true, next: '/pair' }] : [200, { id: 'c1', publicKey: { challenge: 'x' } }]);
    return Promise.resolve({
      ok: status < 400, status, headers: { get: (name) => (headers || {})[name] || null },
      json: () => Promise.resolve(body),
    });
  },
  MM: {
    passkey: {
      use(publicKey) { used.push(publicKey); return opts.refuse ? Promise.reject(new Error('failed')) : Promise.resolve({ id: 'cred' }); },
      offer: () => Promise.resolve(opts.offered ? { id: 'offered' } : null),
    },
    codes: { boxes: () => ({ busy() {}, clear() {} }) },
  },
};
ctx.window = ctx;
vm.createContext(ctx);
const files = kind === 'signin' ? ['login.js'] : ['login.js', 'login-step.js'];
files.forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));

const seen = (el) => !el || (!el.hidden && seen(el.parentNode));
const shown = (selector) => doc.querySelectorAll(selector).filter(seen).map((el) => el.id);

(async () => {
  (doc.listeners.DOMContentLoaded || []).forEach((fn) => fn());
  await settle();
  if (opts.press) {
    click(doc, doc.getElementById(kind === 'signin' ? 'signin-pk' : 'step-pk'));
    await settle();
  }
  let posted = null;
  if (opts.digits !== undefined) {
    codeInput.value = opts.digits;
    const form = codeInput.closest('form');
    const e = { target: form, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {} };
    form.listeners.submit.forEach((fn) => fn(e));
    posted = !e.defaultPrevented;
  }
  const quiet = doc.querySelector('.login-btn[type="submit"]');
  const next = doc.querySelectorAll('input').find((el) => el.getAttribute('name') === 'next');
  process.stdout.write(JSON.stringify({
    calls, assigned, posted,
    lines: shown('.login-msg'),
    parts: doc.querySelectorAll('[data-passkey]').map((el) => !el.hidden),
    none: doc.querySelectorAll('[data-no-passkey]').map((el) => !el.hidden),
    quiet: !!quiet && quiet.classList.contains('login-btn--quiet'),
    actions: doc.querySelectorAll('form').map((f) => f.getAttribute('action')),
    links: doc.querySelectorAll('[data-next-link]').map((a) => a.getAttribute('href')),
    next: next ? next.value : null,
    stored: Object.fromEntries(store),
    words: doc.getElementById('login-limit').textContent,
  }));
})();
