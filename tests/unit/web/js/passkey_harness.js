// Runs the real passkey.js and passkey-here.js against a fake browser and prints the outcomes as JSON.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const STATIC = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const PASSKEY = fs.readFileSync(path.join(STATIC, 'core/passkey.js'), 'utf8');
const HERE = fs.readFileSync(path.join(STATIC, 'passkey-here.js'), 'utf8');

const bytes = (...n) => new Uint8Array(n).buffer;
const plain = (v) => (v instanceof ArrayBuffer || ArrayBuffer.isView(v) ? Array.from(new Uint8Array(v)) : v);
const show = (value) => JSON.parse(JSON.stringify(value, (k, v) => plain(v)));

function browser({ has = true, secure = true, get, create, conditional, agent = '', signedIn = false, note = null, touchPoints = 0 } = {}) {
  const store = new Map(note ? [['mm.passkey.next', note]] : []);
  const toasts = [];
  const went = [];
  const window = {
    isSecureContext: secure,
    atob, btoa, AbortController,
    sessionStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) },
    location: { assign: (url) => went.push(url) },
    UIFeedback: { toast: (text, opts) => toasts.push({ text, opts }) },
  };
  if (has) window.PublicKeyCredential = conditional === undefined ? {} : { isConditionalMediationAvailable: () => Promise.resolve(conditional) };
  const document = { documentElement: { className: '' }, getElementById: (id) => (signedIn && id === 'tv-mini' ? {} : null) };
  const navigator = { userAgent: agent, maxTouchPoints: touchPoints, credentials: { get, create } };
  const ctx = vm.createContext({ window, document, navigator, Uint8Array, Date, Promise, Error });
  ctx.PublicKeyCredential = window.PublicKeyCredential;
  vm.runInContext(HERE, ctx);
  vm.runInContext(PASSKEY, ctx);
  return { passkey: window.MM.passkey, document, toasts, went, store };
}

const made = () => ({
  id: 'AQID', rawId: bytes(1, 2, 3), type: 'public-key', authenticatorAttachment: 'platform',
  response: { clientDataJSON: bytes(251, 255), attestationObject: bytes(9), getTransports: () => ['internal'] },
  getClientExtensionResults: () => ({}),
});
const fail = (name) => () => Promise.reject(Object.assign(new Error('x'), { name }));
const failure = (promise) => promise.then(() => null, (e) => ({ message: e.message, exists: e.exists, timed: typeof e.ms === 'number' }));

async function main() {
  const out = {};

  let asked;
  const maker = browser({ create: (o) => { asked = o; return Promise.resolve(made()); } });
  const promise = maker.passkey.make({ challenge: '-_8', user: { id: 'AQI', name: 'amy' }, excludeCredentials: [{ type: 'public-key', id: 'BAU' }] });
  out.askedAtOnce = !!asked;
  out.made = await promise;
  out.askedFor = show(asked.publicKey);

  const user = browser({ get: (o) => { asked = o; return Promise.resolve({ ...made(), response: { signature: bytes(7), userHandle: null } }); } });
  out.used = await user.passkey.use({ challenge: 'AQ', allowCredentials: [{ type: 'public-key', id: 'BAU' }] });
  out.usedFor = show(asked.publicKey);

  out.refused = await failure(browser({ get: fail('NotAllowedError') }).passkey.use({ challenge: 'AQ' }));
  const options = { challenge: 'AQ', user: { id: 'AQ' } };
  out.held = await failure(browser({ create: fail('InvalidStateError') }).passkey.make(options));
  out.noBrowser = await failure(browser({ has: false }).passkey.make(options));

  // The offer waits until something else is asked for.
  let signal;
  let pressed = false;
  const waiting = browser({
    conditional: true,
    get: (o) => {
      if (o.mediation !== 'conditional') { pressed = signal.aborted; return Promise.resolve({ ...made(), response: {} }); }
      signal = o.signal;
      return new Promise((resolve, reject) => { signal.addEventListener('abort', () => reject(new Error('aborted'))); });
    },
  });
  const offered = waiting.passkey.offer({ challenge: 'AQ' });
  await new Promise((r) => setImmediate(r));
  await waiting.passkey.use({ challenge: 'AQ' });
  out.offerEndedBeforeUse = pressed;
  out.offerEnded = await offered;

  let started = 0;
  const late = browser({ conditional: true, get: () => { started++; return Promise.resolve(made()); } });
  const stopped = late.passkey.offer({ challenge: 'AQ' });
  late.passkey.stop();
  await stopped;
  out.startedAfterStop = started;
  out.noOffer = await browser({ conditional: false, get: () => { throw new Error('asked'); } }).passkey.offer({ challenge: 'AQ' });

  out.marked = [{}, { has: false }, { secure: false }].map((b) => {
    const b2 = browser(b);
    return [b2.document.documentElement.className.trim(), b2.passkey.works()];
  });

  out.devices = [
    'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)',
    'Mozilla/5.0 (Linux; Android 14)',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)',
    'Mozilla/5.0 (Windows NT 10.0)',
    'Mozilla/5.0 (X11; CrOS x86_64)',
  ].map((agent) => browser({ agent }).passkey.device());
  out.touchMac = browser({ agent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)', touchPoints: 5 }).passkey.device();

  const before = browser({ note: 'again' });
  out.keptOnTheWayIn = before.store.get('mm.passkey.next');
  const after = browser({ note: 'again', signedIn: true });
  out.again = after.toasts.map((t) => [t.text, t.opts.stay, typeof t.opts.close]);
  after.toasts[0].opts.action.onClick();
  out.opened = after.went;
  out.left = after.store.size;
  out.second = browser({ note: 'second', signedIn: true }).toasts.map((t) => t.text);
  const noted = browser();
  noted.passkey.sayNext('second');
  out.noted = noted.store.get('mm.passkey.next');

  console.log(JSON.stringify(out));
}

main();
