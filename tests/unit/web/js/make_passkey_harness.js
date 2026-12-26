// Runs the real make-passkey.js on the fake DOM and prints what each scenario did, as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const FILE = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/make-passkey.js');

const button = (id) => ['button', { id }, ['span', { class: 'btn-label' }]];
const line = (id) => ['div', { id }, ['span', {}]];

function page(step, { answers = {}, second = step === 'make', browser = () => Promise.resolve({ id: 'c' }) } = {}) {
  const doc = makeDocument();
  const making = step !== 'codes';
  const screens = [];
  if (making) screens.push(['section', { 'data-screen': 'make' }, ['h1', {}], line('mkp-said'), button('mkp-make'), ['a', { 'data-signout': '' }]]);
  screens.push(['section', { 'data-screen': 'codes' }, ['h1', {}],
    ['div', { id: 'mkp-codes' }, ['ul', { class: 'pk-codes' }], ['button', {}], ['button', {}]],
    ['label', {}, ['input', { id: 'mkp-saved' }]], line('mkp-codes-said'), button('mkp-continue')]);
  if (second) {
    screens.push(['section', { 'data-screen': 'second' }, ['h1', {}], ['div', { id: 'mkp-name' }],
      line('mkp-second-said'), button('mkp-again'), ['button', { id: 'mkp-open' }]]);
  }
  doc.body.appendChild(build(doc, ['div', { id: 'mkp', 'data-step': step, 'data-next': '/pair', 'data-username': 'amy' }, ...screens]));
  const out = { saved: [], calls: [], went: [], next: [], shown: [] };
  const defaults = {
    '/api/account/passkeys/options': { id: 'x', publicKey: {} },
    '/api/account/passkeys': { passkey: { name: 'iPhone' }, next: 'codes' },
    '/api/account/recovery-codes': { id: 'one', codes: ['AAAA-BBBB'] },
    '/api/account/recovery-codes/saved': {},
    '/api/auth/logout': {},
  };
  const api = {
    post: (url, body) => {
      out.calls.push(url);
      if (url.endsWith('/saved')) out.saved.push(body.id);
      const queued = answers[url] && answers[url].shift();
      if (queued && queued.fail) return Promise.reject(queued.fail);
      return Promise.resolve(queued || defaults[url]);
    },
    messageOf: (err, fallback) => err.message || fallback,
  };
  const window = {
    MM: {
      api,
      passkey: { make: browser, sayNext: (which) => out.next.push(which) },
      codes: { show: (root, codes) => out.shown.push(codes) },
    },
    location: { hash: '#4Q', assign: (url) => out.went.push(url), reload: () => out.went.push('reload') },
    addEventListener: () => {},
  };
  vm.runInContext(fs.readFileSync(FILE, 'utf8'), vm.createContext({ window, document: doc }));
  const $ = (id) => doc.getElementById(id);
  const visible = () => doc.querySelectorAll('[data-screen]').filter((s) => !s.hidden).map((s) => s.getAttribute('data-screen'));
  return {
    out, $, visible,
    async press(id) { click(doc, $(id)); await settle(); },
    async signOut() { click(doc, doc.querySelector('[data-signout]')); await settle(); },
    async tick() { $('mkp-saved').checked = true; fire(doc, $('mkp-saved'), 'change'); await settle(); },
    said: (id) => ($(id).hidden ? '' : $(id).textContent),
  };
}

async function main() {
  const out = {};

  const first = page('make');
  await first.press('mkp-make');
  out.codes = { visible: first.visible(), shown: first.out.shown, name: first.$('mkp-name').textContent, continueOff: first.$('mkp-continue').disabled };
  await first.tick();
  out.ticked = first.$('mkp-continue').disabled;
  await first.press('mkp-continue');
  out.second = { visible: first.visible(), went: first.out.went.slice() };
  await first.press('mkp-again');
  out.added = { went: first.out.went, next: first.out.next };

  const notNow = page('make');
  await notNow.press('mkp-make');
  await notNow.tick();
  await notNow.press('mkp-continue');
  await notNow.press('mkp-open');
  out.notNow = { went: notNow.out.went, next: notNow.out.next };

  let tries = 0;
  const cancelled = page('make', { browser: () => (tries++ ? Promise.resolve({}) : Promise.reject(new Error('failed'))) });
  await cancelled.press('mkp-make');
  out.cancelled = { said: cancelled.said('mkp-said'), busy: cancelled.$('mkp-make').hasAttribute('data-busy') };
  await cancelled.press('mkp-make');
  out.retried = cancelled.visible();

  const here = page('make', { browser: () => Promise.reject(Object.assign(new Error('failed'), { exists: true })) });
  await here.press('mkp-make');
  out.exists = here.said('mkp-said');

  const down = page('make', { answers: { '/api/account/passkeys/options': [{ fail: { error: 'network_error', status: 0 } }] } });
  await down.press('mkp-make');
  out.down = down.said('mkp-said');

  const made = page('make', { answers: { '/api/account/passkeys/options': [{ fail: { error: 'already_made', status: 409 } }] } });
  await made.press('mkp-make');
  out.alreadyMade = made.out.went;

  const over = page('make', { answers: { '/api/account/passkeys/options': [{ fail: { error: 'not_authenticated', status: 401 } }] } });
  await over.press('mkp-make');
  out.sessionOver = over.out.went;

  const again = page('make-again', { answers: { '/api/account/passkeys': [{ passkey: { name: 'iPhone' }, next: 'done' }] } });
  await again.press('mkp-make');
  out.again = { went: again.out.went, next: again.out.next };

  // The server says codes, and that there are two passkeys already.
  const back = page('codes');
  await settle();
  await back.tick();
  await back.press('mkp-continue');
  out.atCodes = { went: back.out.went, calls: back.out.calls };

  const one = page('codes', { second: true });
  await settle();
  await one.tick();
  await one.press('mkp-continue');
  out.onlyOne = { visible: one.visible(), went: one.out.went.slice() };

  const swapped = page('codes', {
    answers: {
      '/api/account/recovery-codes': [null, { id: 'two', codes: ['CCCC-DDDD'] }],
      '/api/account/recovery-codes/saved': [{ fail: { error: 'codes_replaced', status: 409 } }],
    },
  });
  await settle();
  await swapped.tick();
  await swapped.press('mkp-continue');
  out.replaced = {
    said: swapped.said('mkp-codes-said'), shown: swapped.out.shown.slice(-1)[0],
    ticked: swapped.$('mkp-saved').checked, off: swapped.$('mkp-continue').disabled, went: swapped.out.went.slice(),
  };
  await swapped.tick();
  await swapped.press('mkp-continue');
  out.savedIds = swapped.out.saved;

  const lost = page('codes', { answers: { '/api/account/recovery-codes': [{ fail: { error: 'network_error', status: 0 } }] } });
  await settle();
  out.lost = { said: lost.said('mkp-codes-said'), label: lost.$('mkp-continue').textContent, off: lost.$('mkp-continue').disabled };
  await lost.press('mkp-continue');
  out.found = { said: lost.said('mkp-codes-said'), shown: lost.out.shown, off: lost.$('mkp-continue').disabled };

  const leaving = page('make');
  await leaving.signOut();
  out.signOut = { calls: leaving.out.calls, went: leaving.out.went };

  console.log(JSON.stringify(out));
}

main();
