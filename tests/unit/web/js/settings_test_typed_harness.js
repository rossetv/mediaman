// Runs settings/integrations.js against the fake DOM and prints, as JSON, what a Test sends
// and shows for a card holding values not saved. Usage: node settings_test_typed_harness.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, click, settle } = require('./fake_dom');

const FILE = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/settings/integrations.js');

function field(id) { return ['input', { id }]; }

// *saved* is what the server holds; a field whose value differs from it is an edit.
// *answer* is how a typed test's request ends: 'ok', 'fail', 'cancel' (the password dialog shut) or
// 'held' (it waits until `fail` is called) or '429'. *auto*, given the minute, says how the page's own
// test ends: 'ok', 'fail' or '429'.
async function load({ saved, shown, answer = 'ok', auto = () => 'ok' }) {
  const doc = makeDocument();
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  const card = (service, name, ids) => doc.body.appendChild(build(doc,
    ['div', { id: 'intg-' + service, class: 'intg-card' },
      ['div', { class: 'intg-card-hd' }, ['h3', {}, name],
        ['span', { class: 'conn', 'data-conn': service }, ['span', { 'data-conn-label': '' }]]],
      ['div', { class: 'intg-card-bd' }, ...ids.map(field)],
      ['div', { class: 'intg-acts' }, ['button', { class: 'btn-test', 'data-test-service': service }, 'Test']]]));
  card('plex', 'Plex', ['plex_url', 'plex_token']);
  card('omdb', 'OMDb', ['omdb_api_key']);
  card('email', 'Mailgun', ['mailgun_domain', 'mailgun_api_key', 'mailgun_from_address', 'smtp_host', 'smtp_port', 'smtp_from_address', 'smtp_password']);
  const select = doc.body.querySelector('#intg-email .intg-card-bd').appendChild(build(doc, ['input', { id: 'mail_provider', type: 'hidden' }]));
  doc.querySelectorAll('input, select').forEach((el) => { el.value = ''; });
  Object.keys(shown).forEach((id) => { doc.getElementById(id).value = shown[id]; });
  if (!('mail_provider' in shown)) select.value = saved.mail_provider || 'mailgun';
  Object.keys(saved).forEach((id) => {
    const el = doc.getElementById(id);
    if (el && !(id in shown)) el.value = saved[id];
  });
  const announced = doc.body.querySelector('#intg-email').appendChild(build(doc, ['span', { 'data-conn-announce': '' }]));
  const posts = [];
  const toasts = [];
  const asked = [];
  let fail;
  let now = 0;
  let timers = [];
  let ids = 0;
  const autos = [];
  const limited = () => Object.assign(new Error('x'), { status: 429, error: 'too_many_requests', message: 'Too many.' });
  const refused = () => Object.assign(new Error('x'), { status: 200, error: 'connection_refused', message: 'Can’t reach it.' });
  const ctx = {
    document: doc, console, Promise,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    // Only what is due at once runs; the rest waits for `pass` to reach it.
    setTimeout: (fn, ms) => { if (!ms) { fn(); return 0; } timers.push({ id: ++ids, fn, at: now + ms }); return ids; },
    clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
    Date: class extends Date { static now() { return now; } },
    matchMedia: () => ({ matches: false }),
    UIFeedback: { toast: (m) => toasts.push(m), success() {}, error() {} },
    MM: {
      api: { poll: (fn) => fn,
        get: () => new Promise(() => {}),
        post: (url, body) => {
          posts.push(body === undefined ? [url] : [url, body]);
          if (url.indexOf('auto=1') !== -1) {
            autos.push(now / 60000);
            const how = auto(now / 60000);
            if (how === 'ok') return Promise.resolve({ ok: true });
            return Promise.reject(how === '429' ? limited() : refused());
          }
          if (answer === 'ok') return Promise.resolve({ ok: true });
          if (answer === '429') return Promise.reject(limited());
          if (answer === 'held') return new Promise((resolve, reject) => { fail = () => reject(refused()); });
          return Promise.reject(refused());
        },
        messageOf: (e, w) => (e && e.message) || w,
      },
      dom: { focusStillIn: () => false },
      reauth: {
        run: (fn, words) => {
          asked.push(words.what);
          if (answer === 'cancel') return Promise.reject(Object.assign(new Error('x'), { error: 'reauth_cancelled' }));
          return fn();
        },
      },
      settings: {
        savebar: {
          isEdited: (el) => el.value !== (saved[el.id] === undefined ? '' : saved[el.id]),
          savedValue: (id) => saved[id],
        },
      },
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(FILE, 'utf8'), ctx);
  ctx.MM.settings.integrations.init();
  await settle();
  posts.length = 0;
  const press = async (service) => {
    const btn = doc.querySelector('[data-test-service="' + service + '"]');
    ctx.MM.settings.integrations.paintTests();
    const label = btn.textContent;
    click(doc, btn);
    await settle();
    return { label, after: btn.textContent, disabled: btn.disabled };
  };
  const pill = (service) => doc.querySelector('[data-conn="' + service + '"]').className;
  // What another read of the service showed, as Overview tells it.
  const passed = (service) => ctx.MM.settings.integrations.answered(service, { ok: true });
  // Lets *minutes* go by with Settings open, and comes back to the tab on the hour.
  const pass = async (minutes) => {
    for (let i = 0; i < minutes; i++) {
      now += 60000;
      const due = timers.filter((t) => t.at <= now);
      timers = timers.filter((t) => t.at > now);
      due.forEach((t) => t.fn());
      if (now % 3600000 === 0) doc.dispatchEvent({ type: 'visibilitychange' });
      await settle();
    }
  };
  // As Discard does: the fields go back to what is saved, and the script is told what is stored.
  const discard = async () => {
    doc.querySelectorAll('input').forEach((el) => { if (el.id) el.value = saved[el.id] === undefined ? '' : saved[el.id]; });
    posts.length = 0;
    ctx.MM.settings.integrations.recheck([], saved);
    await settle();
  };
  return { press, posts, toasts, asked, pill, passed, announced, autos, pass, discard, fail: async () => { fail(); await settle(); } };
}

const PLEX = { plex_url: 'http://10.0.0.5:32400', plex_token: '****' };

async function main() {
  const out = {};

  // Nothing saved, both Plex fields typed: the test sends them.
  let p = await load({ saved: {}, shown: { plex_url: 'http://10.0.0.9:32400', plex_token: 'typed' } });
  out.typed = { button: await p.press('plex'), posts: p.posts, toasts: p.toasts, pill: p.pill('plex') };

  // Nothing edited: the test sends nothing, the saved settings are tested.
  p = await load({ saved: PLEX, shown: {} });
  out.clean = { button: await p.press('plex'), posts: p.posts, asked: p.asked };

  // A new address with the saved token: the password dialog shut leaves the saved answer.
  p = await load({ saved: PLEX, shown: { plex_url: 'http://10.0.0.9:32400' }, answer: 'cancel' });
  out.cancelled = { button: await p.press('plex'), posts: p.posts, asked: p.asked, pill: p.pill('plex') };

  // Another mail provider shown than saved: it is tested, with its own fields alone.
  p = await load({
    saved: { mail_provider: 'mailgun', mailgun_domain: 'mg.example.com', mailgun_api_key: '****', mailgun_from_address: 'm@example.com' },
    shown: { mail_provider: 'smtp', smtp_host: 'mail.example.com', smtp_from_address: 'a@example.com', smtp_password: '  ' },
    answer: 'fail',
  });
  out.otherMail = { button: await p.press('email'), posts: p.posts, toasts: p.toasts, asked: p.asked, announced: p.announced.textContent };

  // Another read answers while a pressed test runs, after it has failed typed values, and with none.
  for (const [name, shown] of [['whileTyped', { plex_url: 'http://10.0.0.9:32400' }], ['whileSaved', {}]]) {
    p = await load({ saved: PLEX, shown, answer: 'held' });
    await p.press('plex');
    p.passed('plex');
    await p.fail();
    out[name] = p.pill('plex');
  }
  p = await load({ saved: PLEX, shown: { plex_url: 'http://10.0.0.9:32400' }, answer: 'fail' });
  await p.press('plex');
  p.passed('plex');
  out.afterTyped = p.pill('plex');

  p = await load({ saved: PLEX, shown: {}, answer: 'fail' });
  await p.press('plex');
  p.passed('plex');
  out.afterSaved = p.pill('plex');

  p = await load({ saved: PLEX, shown: {}, auto: () => 'fail' });
  await p.pass(40);
  out.failing = p.autos;

  p = await load({ saved: PLEX, shown: {}, auto: (minute) => (minute === 8 ? 'ok' : 'fail') });
  await p.pass(63);
  out.mended = p.autos;

  p = await load({ saved: PLEX, shown: {}, auto: (minute) => (minute ? '429' : 'fail') });
  await p.pass(3);
  out.limitedFailing = p.pill('plex');

  p = await load({ saved: PLEX, shown: {}, auto: (minute) => (minute ? '429' : 'ok') });
  await p.pass(60);
  out.limitedHealthy = { autos: p.autos, pill: p.pill('plex') };

  // A refused typed key, discarded after its answer and while the answer is awaited.
  for (const [name, answer] of [['discarded', 'fail'], ['discardedHeld', 'held']]) {
    p = await load({ saved: { omdb_api_key: '****' }, shown: { omdb_api_key: 'typed' }, answer });
    await p.press('omdb');
    await p.discard();
    if (answer === 'held') await p.fail();
    out[name] = { posts: p.posts, pill: p.pill('omdb') };
  }

  p = await load({ saved: PLEX, shown: {}, answer: '429' });
  await p.press('plex');
  out.limitedPress = p.pill('plex');

  return out;
}

main().then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
