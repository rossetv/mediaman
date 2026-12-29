// Runs the real core/reauth.js against a tiny fake DOM and prints the outcome of
// one scenario as JSON. Usage: node reauth_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

class El {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.children = []; this.parentNode = null;
    this.attrs = {}; this.style = {}; this.listeners = {}; this.className = ''; this._text = ''; this.value = '';
    this.hidden = false; this.disabled = false;
  }
  get classList() {
    const el = this;
    const list = () => el.className.split(/\s+/).filter(Boolean);
    return {
      contains: (c) => list().includes(c),
      add: (c) => { if (!list().includes(c)) el.className = list().concat(c).join(' '); },
      remove: (c) => { el.className = list().filter((x) => x !== c).join(' '); },
    };
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  set textContent(t) { this.children = []; this._text = String(t); }
  get textContent() { return this._text; }
  appendChild(c) { c.parentNode = this; this.children.push(c); return c; }
  addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }
  emit(t, extra) { for (let el = this; el; el = el.parentNode) (el.listeners[t] || []).forEach((f) => f({ target: this, ...extra })); }
  focus() { doc.activeElement = this; }
  blur() { if (doc.activeElement === this) doc.activeElement = doc.body; }
  select() {}
  remove() {}
  submit() { submitted.push(this.method + ' ' + this.action); }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  contains(el) { return el === this || this.all().includes(el); }
  querySelector(sel) { return this.all().find((e) => e.className.split(/\s+/).includes(sel.slice(1))) || null; }
}

const timers = [];
const submitted = [];
const closers = [];
const doc = {
  body: new El('body'),
  documentElement: new El('html'),
  createElement: (t) => new El(t),
  querySelectorAll: () => [],
  activeElement: null,
  listeners: {},
  addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); },
  removeEventListener(t, fn) { this.listeners[t] = (this.listeners[t] || []).filter((f) => f !== fn); },
};
// A key event as the document sees it first; true when what the key would do was stopped.
const key = (type, e) => {
  let stopped = false;
  (doc.listeners[type] || []).forEach((fn) => fn({ preventDefault() { stopped = true; }, ...e }));
  return stopped;
};
class APIError extends Error {
  constructor(error, message, status, issues, data) {
    super(message); Object.assign(this, { name: 'APIError', error, status, issues, data });
  }
}
const REFUSED = { name: 'APIError', status: 403, data: { reauth_required: true } };
const PASSKEY = { method: 'passkey', device: 'Mac', id: 'c1', publicKey: { challenge: 'x' } };
// What the server says is due, what it was sent, and the answers waiting for it
let due = { method: 'password', device: 'Mac' };
const posted = [];
const answers = {};
let canUse = true;
const sheets = []; // the device's sheets asked for: {yes(credential), no(ms)}
const post = (url, body) => {
  if (url === '/api/auth/touch/options') return Promise.resolve(due);
  posted.push(body ? url + ' ' + JSON.stringify(body) : url);
  return answers[url] ? answers[url]() : Promise.resolve({});
};
const ctx = {
  document: doc, Promise, TypeError,
  setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
  clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].fn = () => {}; },
  MM: { api: { APIError, post, messageOf: (e, fallback) => (e && e.message) || fallback },
    passkey: {
      works: () => canUse,
      device: () => 'iPhone',
      use: () => new Promise((yes, no) => { sheets.push({ yes, no: (ms) => no(Object.assign(new Error('failed'), { ms })) }); }),
    },
    modal: { setupDetail: (_el, o) => { closers.push(o.onClose); return { open() {}, close() { o.onClose(); } }; } } },
};
ctx.window = ctx;
ctx.performance = ctx.performance || performance;
vm.createContext(ctx);
['core/dom.js', 'core/reauth.js'].forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx));

const flush = () => new Promise((r) => setImmediate(r));

const top = () => doc.body.children[doc.body.children.length - 1].children[0];
const tags = (sheet, tag) => sheet.all().filter((e) => e.tagName === tag);
// A dialog stands once the server has said which proof is due.
async function ask(opts) { ctx.MM.reauth.openModal(opts || {}); await flush(); return top(); }

async function open(result) {
  const sheet = await ask({ onSubmit: () => Promise.resolve(result) });
  const msg = sheet.querySelector('.reauth-msg');
  const input = sheet.querySelector('.inp');
  const submit = async (pw) => { input.value = pw; input.emit('keydown', { key: 'Enter' }); await flush(); };
  const shown = () => ({ text: msg.textContent, on: msg.classList.contains('is-shown') });
  return { sheet, msg, submit, shown };
}

// The real core/api.js over a server that wants a password before any write; confirm() gives it.
function refusing() {
  const server = { sent: [], proven: false, other: false };
  ctx.fetch = (url, opts) => {
    let status = 200;
    let body = { ok: true };
    if (url === '/api/auth/touch/options') body = due;
    else if (url === '/api/auth/reauth') { server.proven = true; posted.push(url); }
    else {
      server.sent.push(opts.method + ' ' + url);
      if (!server.proven) {
        status = 403;
        body = server.other ? { error: 'forbidden' } : { error: 'reauth_required', reauth_required: true };
      }
    }
    return Promise.resolve({ status, ok: status < 400, url, redirected: false, statusText: '', json: () => Promise.resolve(body) });
  };
  Object.assign(ctx, { addEventListener() {}, removeEventListener() {}, URL });
  require('./fake_reach')(ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/api.js'), 'utf8'), ctx);
  server.settle = async () => { for (let i = 0; i < 6; i++) await flush(); };
  server.confirm = () => {
    top().querySelector('.inp').value = 'pw';
    top().querySelector('.btn--primary').emit('click');
  };
  return server;
}

const scenarios = {
  // Escape while the dialog is open, and once it was cancelled or the password was taken: whether
  // what the dialog was opened over (the pane over Watch) is told it was already taken
  async escape() {
    const cancelled = await open({ ok: true });
    const open1 = key('keydown', { key: 'Escape' });
    cancelled.sheet.querySelector('.btn--ghost').emit('click');
    const afterCancel = key('keydown', { key: 'Escape' });
    const accepted = await open({ ok: true });
    const open2 = key('keydown', { key: 'Escape' });
    await accepted.submit('pw');
    return { whileOpen: [open1, open2], afterCancel, afterPassword: key('keydown', { key: 'Escape' }) };
  },
  // whether a password is being asked for, before the dialog stands, while it does and once shut
  async asking() {
    const seen = [ctx.MM.reauth.asking()];
    ctx.MM.reauth.openModal({});
    seen.push(ctx.MM.reauth.asking());
    await flush();
    const input = top().querySelector('.inp');
    input.value = 'pw';
    seen.push(ctx.MM.reauth.asking());
    top().querySelector('.btn--ghost').emit('click');
    return { seen, shut: [ctx.MM.reauth.asking(), input.value] };
  },
  // the width of the page's scrollbar is held while the dialog is open
  async bar() {
    const root = doc.documentElement;
    Object.assign(root, { clientWidth: 1265, style: { setProperty(k, v) { this[k] = v; }, removeProperty(k) { delete this[k]; } } });
    ctx.innerWidth = 1280;
    await open({ ok: true });
    const held = root.style['--page-bar'];
    doc.body.children[doc.body.children.length - 1].children[0].querySelector('.btn--ghost').emit('click');
    return { held, after: root.style['--page-bar'] || null };
  },
  // opened with the keyboard on nothing, as after a click in Safari: where it is once the dialog has closed
  async letGo() {
    doc.activeElement = doc.body;
    const input = (await open({ ok: true })).sheet.querySelector('.inp');
    timers.forEach((t) => t.fn());
    const had = doc.activeElement === input;
    closers[closers.length - 1]();
    return { had, kept: doc.activeElement === input };
  },
  // the text of what names the dialog and of what describes it
  async named() {
    const { sheet } = await open({ ok: true });
    const text = (attr) => (sheet.all().find((e) => e.id && e.id === sheet.attrs[attr]) || {}).textContent || null;
    return { name: text('aria-labelledby'), about: text('aria-describedby') };
  },
  // Enter held down after a refusal: how often the password was sent, and after a new press
  async heldAfterRefusal() {
    let sent = 0;
    const input = (await ask({ onSubmit: () => { sent += 1; return Promise.resolve({ ok: false, error: 'No' }); } })).querySelector('.inp');
    input.value = 'pw';
    input.emit('keydown', { key: 'Enter' });
    await flush();
    input.emit('keydown', { key: 'Enter', repeat: true });
    input.emit('keydown', { key: 'Enter', repeat: true });
    await flush();
    const held = sent;
    input.emit('keydown', { key: 'Enter' });
    await flush();
    return { held, pressedAgain: sent };
  },
  // after the dialog was closed and another opened: its password is refused, is accepted, or it is closed once more
  async lateAnswer() {
    const late = async (answer) => {
      const asker = new El('button');
      doc.activeElement = asker;
      let give;
      let cancels = 0;
      const first = await ask({ onSubmit: () => new Promise((resolve) => { give = resolve; }), onCancel: () => { cancels += 1; } });
      const input = first.querySelector('.inp');
      input.value = 'pw';
      input.emit('keydown', { key: 'Enter' });
      const close = closers[closers.length - 1];
      close();
      const second = (await open({ ok: true })).sheet.querySelector('.inp');
      second.focus();
      if (answer) give(answer); else close();
      await flush();
      return { keyboardStays: doc.activeElement === second, cancels, said: first.querySelector('.reauth-msg').textContent };
    };
    return { refused: await late({ ok: false, error: 'No' }), accepted: await late({ ok: true }), closedAgain: await late(null) };
  },
  // what the dialog says and offers for each proof the server names
  async words() {
    const out = {};
    const cases = [['passkey', true], ['either', true], ['password', true], ['either', false], ['passkey', false], ['make', true]];
    for (const [method, works] of cases) {
      due = { ...PASSKEY, method };
      canUse = works;
      const sheet = await ask({ what: 'delete bob' });
      out[method + (works ? '' : ':none')] = {
        title: sheet.querySelector('.reauth-title').textContent,
        desc: sheet.querySelector('.reauth-desc').textContent,
        buttons: tags(sheet, 'BUTTON').map((b) => b.textContent),
        field: !sheet.querySelector('.reauth-field').hidden,
        main: tags(sheet, 'BUTTON').filter((b) => b.classList.contains('btn--primary')).length,
      };
    }
    due = { method: 'password' };
    canUse = true;
    out.unnamed = (await ask()).querySelector('.reauth-desc').textContent;
    return out;
  },
  // the saved address's name against the page's: at another one no passkey is asked of the device
  async address() {
    const out = {};
    for (const [method, host] of [['passkey', 'box.lan'], ['either', 'box.lan'], ['passkey', 'media.example.com']]) {
      due = { ...PASSKEY, method, publicKey: { challenge: 'x', rpId: 'media.example.com' } };
      ctx.location = { hostname: host };
      sheets.length = 0;
      const sheet = await ask({ what: 'delete bob' });
      out[method + '@' + host] = {
        desc: sheet.querySelector('.reauth-desc').textContent,
        buttons: tags(sheet, 'BUTTON').map((b) => b.textContent),
        asked: sheets.length,
      };
    }
    return out;
  },
  // the sheet the dialog asks for by itself, and one asked for by the button, each refused at once or later
  async refusals() {
    due = PASSKEY;
    const tryAfter = async (ms, press) => {
      sheets.length = 0;
      const sheet = await ask();
      const main = sheet.querySelector('.btn--primary');
      if (press) { sheets[0].no(0); await flush(); main.emit('click'); }
      sheets[sheets.length - 1].no(ms);
      await flush();
      return sheet.querySelector('.reauth-msg').textContent;
    };
    return { atOnce: await tryAfter(100), later: await tryAfter(900), pressed: await tryAfter(100, true) };
  },
  // a passkey that goes through: what is sent, and how often the asker's request runs
  async touched() {
    due = PASSKEY;
    let runs = 0;
    const ran = ctx.MM.reauth.run(() => { runs += 1; return runs === 1 ? Promise.reject(REFUSED) : Promise.resolve('done'); }, { what: 'delete bob' });
    await flush();
    const asked = sheets.length;
    top().querySelector('.btn--primary').emit('click'); // a second press while the sheet is up
    const again = sheets.length;
    sheets[0].yes({ id: 'k' });
    return { result: await ran, asked, again, runs, posted };
  },
  // the server turns a touch down, and another is made
  async turnedDown() {
    due = PASSKEY;
    let refusals = 1;
    answers['/api/auth/touch'] = () => (refusals-- ? Promise.reject({ message: 'That passkey didn’t work' }) : Promise.resolve({}));
    let runs = 0;
    const ran = ctx.MM.reauth.run(() => { runs += 1; return runs === 1 ? Promise.reject(REFUSED) : Promise.resolve('done'); });
    await flush();
    const sheet = top();
    sheets[0].yes({ id: 'k' });
    due = { ...PASSKEY, id: 'c2' };
    await flush();
    const said = sheet.querySelector('.reauth-msg').textContent;
    sheet.querySelector('.btn--primary').emit('click');
    sheets[1].yes({ id: 'k' });
    return { said, result: await ran, posted };
  },
  // cancelled while the device's sheet is up, which then answers
  async lateTouch() {
    due = PASSKEY;
    let runs = 0;
    const ran = ctx.MM.reauth.run(() => { runs += 1; return Promise.reject(REFUSED); }).catch((e) => e.error);
    await flush();
    top().querySelector('.btn--ghost').emit('click');
    sheets[0].yes({ id: 'k' });
    await flush();
    return { result: await ran, runs, posted };
  },
  // a viewer goes over from the passkey to the password, and the sheet is refused after that
  async instead() {
    due = { ...PASSKEY, method: 'either' };
    let runs = 0;
    const ran = ctx.MM.reauth.run(() => { runs += 1; return runs === 1 ? Promise.reject(REFUSED) : Promise.resolve('done'); }, { what: 'turn on two-step' });
    await flush();
    const sheet = top();
    sheet.querySelector('.pk-other').children[0].emit('click');
    sheets[0].no(2000);
    await flush();
    const shown = {
      desc: sheet.querySelector('.reauth-desc').textContent,
      field: !sheet.querySelector('.reauth-field').hidden,
      said: sheet.querySelector('.reauth-msg').textContent,
      main: sheet.querySelector('.btn--primary').textContent,
    };
    sheet.querySelector('.inp').value = 'pw';
    sheet.querySelector('.btn--primary').emit('click');
    return { shown, result: await ran, posted };
  },
  // core/api.js's own writes, over a server that refuses each until the proof is taken
  async unwrapped() {
    const server = refusing();
    const both = Promise.all([ctx.MM.api.post('/api/keep', { n: 1 }), ctx.MM.api.delete('/api/thing')]);
    await server.settle();
    const dialogs = doc.body.children.length;
    server.confirm();
    await server.settle();
    return { results: (await both).map((r) => r.ok), dialogs, sent: server.sent, asked: posted };
  },
  async givenUp() {
    const server = refusing();
    const out = ctx.MM.api.post('/api/keep').catch((e) => e.error);
    await server.settle();
    top().querySelector('.btn--ghost').emit('click');
    return { error: await out, sent: server.sent };
  },
  // what never opens the dialog: a read, a call the page makes by itself, and a refusal of another kind
  async unasked() {
    const server = refusing();
    const got = (p) => p.then(() => 'ok', (e) => e.status);
    const out = {
      read: await got(ctx.MM.api.get('/api/thing')),
      itself: await got(ctx.MM.api.post('/api/keep', undefined, { ask: false })),
    };
    server.other = true;
    out.other = await got(ctx.MM.api.post('/api/keep'));
    return { ...out, dialogs: doc.body.children.length, sent: server.sent };
  },
  // a write inside run() is asked about once, in run's words
  async wrapped() {
    const server = refusing();
    const ran = ctx.MM.reauth.run(() => ctx.MM.api.post('/api/keep'), { what: 'keep it' });
    await server.settle();
    const out = { dialogs: doc.body.children.length, desc: top().querySelector('.reauth-desc').textContent };
    server.confirm();
    await server.settle();
    return { ...out, result: (await ran).ok, sent: server.sent };
  },
  // an admin with no passkey here presses Sign in again
  async signsOut() {
    due = { method: 'make', device: 'Mac' };
    (await ask()).querySelector('.btn--primary').emit('click');
    return submitted;
  },
  // Cancel hands focus back to the control that asked for the password
  async focusReturn() {
    const asker = new El('button');
    doc.activeElement = asker;
    await open({ ok: true });
    doc.activeElement = doc.body.children[doc.body.children.length - 1];
    const cancel = doc.activeElement.children[0].querySelector('.btn--ghost');
    cancel.emit('click');
    return { restored: doc.activeElement === asker };
  },
  // asked by a button that was disabled meanwhile, as a save's is, and Cancel pressed with the keyboard:
  // whether the focus is left on Cancel, which goes with the dialog, or let go for the asker to take back
  async cancelLetGo() {
    doc.activeElement = doc.body;
    const cancel = (await open({ ok: true })).sheet.querySelector('.btn--ghost');
    cancel.focus();
    cancel.emit('click');
    return { onBody: doc.activeElement === doc.body };
  },
  // a refusal and an empty password both fade the message in
  async error() {
    const wrong = await open({ ok: false, error: 'Password is incorrect' });
    const before = wrong.shown();
    await wrong.submit('wrong');
    const failed = wrong.shown();
    await wrong.submit('');
    return { before, failed, required: wrong.shown() };
  },
  // Enter pressed again while the password is being checked, and as the dialog goes: how often each request went
  async again() {
    const asked = [];
    answers['/api/auth/reauth'] = () => new Promise((resolve) => { asked.push(resolve); });
    let runs = 0;
    const ran = ctx.MM.reauth.run(() => {
      runs += 1;
      return runs === 1 ? Promise.reject({ name: 'APIError', status: 403, data: { reauth_required: true } }) : Promise.resolve('done');
    });
    await flush();
    const sheet = doc.body.children[doc.body.children.length - 1].children[0];
    const input = sheet.querySelector('.inp');
    input.value = 'pw';
    const press = () => input.emit('keydown', { key: 'Enter' });
    press();
    press();
    press();
    asked.forEach((resolve) => resolve({}));
    await ran;
    await flush();
    input.value = 'pw';
    press();
    return { passwords: asked.length, runs };
  },
  // the next try fades the message out first and empties it only once it has gone
  async retry() {
    const d = await open({ ok: false, error: 'Password is incorrect' });
    await d.submit('wrong');
    timers.length = 0;
    await d.submit('again');
    const failedAgain = d.shown();
    const slow = await open(new Promise(() => {}));
    slow.msg.textContent = 'Password is incorrect';
    slow.msg.classList.add('is-shown');
    await slow.submit('x');
    const fading = slow.shown();
    timers.forEach((t) => t.fn());
    return { failedAgain, fading, emptied: slow.shown() };
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)));
