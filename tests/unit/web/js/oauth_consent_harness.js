// Runs the real oauth-consent.js on the fake DOM and prints the outcomes as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, settle } = require('./fake_dom.js');

const FILE = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/oauth-consent.js');

// answer: what /oauth/consent/options does; use: what the browser does with the question.
function page({ answer, use }) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['form', {},
    ['input', { name: 'req' }], ['input', { name: 'passkey' }],
    ['div', { id: 'allow-cancelled' }], ['div', { id: 'allow-down' }],
    ['button', { id: 'allow-passkey' }]]));
  const form = doc.querySelector('form');
  const button = doc.getElementById('allow-passkey');
  const req = form.querySelector('input[name="req"]');
  const field = form.querySelector('input[name="passkey"]');
  req.value = 'a b';
  field.value = '';
  button.form = form;
  const cancelled = doc.getElementById('allow-cancelled');
  const down = doc.getElementById('allow-down');
  cancelled.hidden = down.hidden = true;

  const asked = [];
  const sent = [];
  const gone = [];
  const shown = {};
  const submit = () => {
    const event = { prevented: false, stopped: false,
      preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; } };
    form.listeners.submit.forEach((fn) => fn(event));
    // What neither prevented nor stopped reaches submit-guard and is posted.
    if (!event.prevented && !event.stopped) sent.push(field.value);
    return { prevented: event.prevented, stopped: event.stopped };
  };
  form.requestSubmit = (from) => { shown.submitter = from === button; submit(); };
  const window = {
    MM: {
      api: { post: (url, body) => { asked.push([url, body.req]); return answer(); } },
      passkey: { use },
    },
    location: { assign: (url) => gone.push(url) },
    addEventListener: (type, fn) => { window[type] = fn; },
  };
  vm.runInContext(fs.readFileSync(FILE, 'utf8'), vm.createContext({ window, document: doc }));

  const state = () => ({
    asked: asked.slice(), sent: sent.slice(), gone: gone.slice(), field: field.value,
    busy: button.hasAttribute('data-busy'), cancelled: !cancelled.hidden, down: !down.hidden, ...shown,
  });
  return { submit, state, show: (persisted) => window.pageshow({ persisted }) };
}

const options = () => Promise.resolve({ id: 'c1', publicKey: { challenge: 'x' } });
const refuses = (error) => () => Promise.reject(error);

async function main() {
  const out = {};

  let p = page({ answer: options, use: (publicKey) => Promise.resolve({ signed: publicKey.challenge }) });
  out.press = p.submit();
  out.pressedAgain = p.submit();
  await settle();
  out.allowed = p.state();
  p.show(true);
  out.restored = p.state();

  p = page({ answer: options, use: refuses(new Error('failed')) });
  p.submit();
  await settle();
  out.putAway = p.state();
  p.submit();
  await settle();
  out.tried = p.state().asked.length;

  p = page({ answer: refuses(Object.assign(new Error('Network error'), { status: 0 })), use: options });
  p.submit();
  await settle();
  out.offline = p.state();

  out.moved = {};
  for (const status of [409, 410]) {
    p = page({ answer: refuses(Object.assign(new Error('gone'), { status })), use: options });
    p.submit();
    await settle();
    out.moved[status] = p.state();
  }

  console.log(JSON.stringify(out));
}

main();
