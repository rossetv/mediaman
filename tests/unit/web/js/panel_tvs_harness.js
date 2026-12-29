// Runs panel/tvs.js and panel/pair.js with the real parts, controls, MM.save, dialogs and messages
// against a fake DOM and a made-up server. Usage: node panel_tvs_harness.js <scenario> [json]
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const FILES = ['core/api.js', 'core/dom.js', 'core/modal.js', 'modal-a11y.js', 'ui-feedback.js',
  'panel/parts.js', 'panel/controls.js', 'panel/save.js', 'panel/pair.js', 'panel/tvs.js'];
const NOW = Date.UTC(2026, 2, 10, 12);
const DAY = 864e5;

Node.prototype.replaceChildren = function (...kids) {
  this.childNodes.slice().forEach((c) => c.remove());
  this.append(...kids);
};
Object.defineProperty(Node.prototype, 'value', {
  configurable: true,
  get() { return this._value === undefined ? (this.getAttribute('value') || '') : this._value; },
  set(v) { this._value = String(v); },
});

const clone = (x) => JSON.parse(JSON.stringify(x));

const LIVING = {
  id: 1, kind: 'page', name: 'Living room', owner: 'amy', people: ['amy', 'bob'], on: true, playing: true,
  last_seen_at: new Date(NOW).toISOString(),
};
const BEDROOM = {
  id: 2, kind: 'page', name: 'Bedroom', owner: 'amy', people: ['amy'], on: false, playing: false,
  last_seen_at: new Date(NOW - DAY).toISOString(),
};

/* routes(method, url, body) gives the data, or {fail: status, error, data}, or {hang: promise}. */
async function page({ admin = true, me = 'amy', tvs = [LIVING, BEDROOM], routes = () => null, path: at = 'tvs', show = true } = {}) {
  const doc = makeDocument();
  doc.documentElement.classList.add('has-you');
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  const you = doc.body.appendChild(build(doc, ['div', { id: 'you' }, ['div', { class: 'you__panel' }]]));
  const cast = admin ? [['div', { class: 'setg-row' }, ['div', { 'data-tv-cast': '' }]]] : [];
  you.firstChild.appendChild(build(doc, ['div',
    { 'data-you-group': 'tvs', 'data-admin': String(admin), 'data-user': me, 'data-address': 'mediaman.example.com/tv' },
    ['div', { 'data-tv-wall': '' }],
    ['button', { type: 'button', 'data-tv-pair': '', 'data-changes': '' }, 'Pair'], ...cast]));

  let timers = [];
  let ids = 0;
  let clock = 0;
  const w = { doc, requests: [], reauths: [], went: [], dropped: [], server: { tvs: clone(tvs), settings: { google_cast_enabled: false } } };
  const ctx = {
    document: doc, navigator: { platform: 'Linux' }, console, URL, URLSearchParams, AbortController,
    location: { pathname: '/', search: '', href: 'http://app.example/' },
    performance: { now: () => (clock += 1000) },
    addEventListener() {}, removeEventListener() {},
    setTimeout: (fn, ms) => { timers.push({ id: ++ids, at: clock + (ms || 0), fn }); return ids; },
    clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
    requestAnimationFrame() {},
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ display: 'flex', visibility: 'visible', transitionDuration: '0s', transitionDelay: '0s', getPropertyValue: () => '' }),
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    Date: class extends Date { constructor(...a) { super(...(a.length ? a : [NOW])); } static now() { return NOW; } },
    innerWidth: 1800, innerHeight: 945,
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const load = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx);
  FILES.slice(0, 2).forEach(load);
  const { APIError } = ctx.MM.api;

  function reply(method, url, body) {
    w.requests.push(body === undefined ? [method, url] : [method, url, clone(body)]);
    const answer = routes(method, url, body, w);
    if (answer && answer.hang) return answer.hang;
    if (answer && answer.fail !== undefined) {
      return Promise.reject(new APIError(answer.error, answer.error, answer.fail, null, answer.data || answer));
    }
    if (answer) return Promise.resolve(clone(answer));
    if (method === 'GET' && url.startsWith('/api/tvs')) return Promise.resolve({ tvs: clone(w.server.tvs) });
    if (method === 'GET' && url === '/api/settings') return Promise.resolve(clone(w.server.settings));
    // Kept as the server keeps a name: its runs of blanks one.
    if (method === 'PATCH') w.server.tvs.find((t) => url === '/api/tvs/' + t.id).name = body.name.trim().split(/\s+/).join(' ');
    if (method === 'PUT') { Object.assign(w.server.settings, body); return Promise.resolve({ ok: true }); }
    return Promise.resolve({ ok: true });
  }
  ['get', 'post', 'put', 'patch', 'delete'].forEach((m) => { ctx.MM.api[m] = (url, body) => reply(m.toUpperCase(), url, m === 'get' || m === 'delete' ? undefined : body); });
  ctx.MM.reauth = { run: (fn, o) => { w.reauths.push(o.what); return fn(); } };
  ctx.MM.you = { go: (p, o) => w.went.push([p, o.replace]) };
  ctx.MM.tvRemote = { drop: (id) => w.dropped.push(id) };
  FILES.slice(2).forEach(load);

  w.advance = async (ms = 0) => {
    const end = clock + ms;
    await settle();
    for (;;) {
      const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!due) break;
      timers = timers.filter((t) => t !== due);
      clock = Math.max(clock, due.at);
      due.fn();
      await settle();
    }
  };
  const emit = (type, detail) => doc.dispatchEvent({ type, detail });
  w.shown = async (detail = {}) => { emit('mm:you-shown', { group: 'tvs', path: 'tvs', ...detail }); await w.advance(1); };
  w.hidden = async () => { emit('mm:you-hidden', { group: 'tvs', path: 'tvs' }); await w.advance(1); };
  w.all = (sel) => doc.querySelectorAll(sel);
  w.cards = () => w.all('.tv-one').map((c) => ({
    name: c.querySelector('.tv-name').textContent,
    label: c.querySelector('.tv-name').getAttribute('aria-label'),
    status: c.querySelector('small').textContent,
    lit: c.querySelector('.tv-glass').textContent,
    who: c.querySelector('.tv-who').getAttribute('aria-label'),
  }));
  w.press = async (node) => { click(doc, node); await w.advance(1); };
  // The dialog that is open: the last one drawn that is still on.
  w.sheet = () => w.all('.gl-veil').filter((v) => v.classList.contains('is-on')).pop() || null;
  w.words = () => w.sheet() && w.sheet().querySelector('p') && w.sheet().querySelector('p').textContent;
  w.submit = async () => { fire(doc, w.sheet().querySelector('form'), 'submit'); await w.advance(1); };
  w.cancel = async () => w.press(w.sheet().querySelector('[data-no]'));
  w.type = async (text) => {
    for (const [i, c] of [...text].entries()) {
      const f = w.sheet().querySelectorAll('.tv-code input')[i];
      f.value = c;
      fire(doc, f, 'input');
    }
    await w.advance(1);
  };
  w.menu = async (n) => {
    await w.press(w.all('.tv-name')[n]);
    return w.all('.gl-menu').pop().querySelectorAll('.gl-menu__item').map((x) => x.textContent);
  };
  w.pick = async (label) => w.press(w.all('.gl-menu').pop().querySelectorAll('.gl-menu__item').find((b) => b.textContent === label));
  w.toasts = () => w.all('.ui-toast').map((t) => t.textContent);
  w.action = async (label) => w.press(w.all('.ui-toast__action').filter((b) => b.textContent === label).pop());
  w.sent = (method) => w.requests.filter((r) => r[0] === method).map((r) => r.slice(1));
  // Everything the page holds that a person or a script could read: its words and its attributes.
  w.everything = () => {
    const attrs = [doc.body, ...doc.body.descendants()].map((n) => Object.values(n.attrs).join(' '));
    return doc.body.textContent + ' ' + attrs.join(' ');
  };
  if (show) await w.shown({ path: at });
  return w;
}

const fail = (status, error, data) => ({ fail: status, error, data });

const scenarios = {
  /* ── the list ── */
  async faces() {
    const w = await page({ tvs: [{ ...LIVING, avatars: { amy: '/api/avatars/1?v=a', bob: '/api/avatars/2?v=b' } }] });
    return w.all('.tv-who img').map((i) => i.getAttribute('src'));
  },
  async wall() {
    const tvs = [LIVING, BEDROOM,
      { ...BEDROOM, id: 3, name: 'Den', on: true, last_seen_at: null },
      { ...BEDROOM, id: 4, name: 'Attic', last_seen_at: new Date(NOW - 40 * DAY).toISOString() },
      { ...BEDROOM, id: 5, name: 'Shed', last_seen_at: null }];
    const w = await page({ tvs });
    return { cards: w.cards(), asked: w.sent('GET').map((r) => r[0]) };
  },
  async titles() {
    const tvs = [{ id: 1, kind: 'page', name: 'Living room', people: ['bob'], on: true, play: { title: 'Monsoon Hotel', rating_key: '77' }, last: { title: 'Copper Moon' } }];
    const w = await page({ admin: false, me: 'bob', tvs });
    return { cards: w.cards(), asked: w.sent('GET').map((r) => r[0]), seen: /Monsoon|Copper|77/.test(w.everything()) };
  },
  async empty() { return (await page({ tvs: [] })).all('[data-tv-wall]')[0].textContent; },
  async unloaded() {
    let up = false;
    const w = await page({ routes: (m, url) => (!up && url === '/api/tvs/all' ? fail(500, 'x') : null) });
    const before = w.all('.st-note')[0].textContent;
    up = true;
    await w.press(w.all('.st-note .gl-btn')[0]);
    return { before, after: w.cards().length };
  },
  async reread() {
    const w = await page({ tvs: [LIVING], show: false });
    const asked = () => w.sent('GET').filter((r) => r[0] === '/api/tvs/all').length;
    const started = w.requests.length;
    await w.shown({ group: 'people', path: 'settings/users' });
    const elsewhere = asked();
    await w.shown();
    w.server.tvs = [LIVING, BEDROOM];
    await w.shown({ again: true });
    return { started, elsewhere, asked: asked(), names: w.cards().map((c) => c.name) };
  },

  /* ── menus and unpairing ── */
  async menus() {
    const admin = await page();
    const out = { shared: await admin.menu(0), alone: await admin.menu(1) };
    const viewer = await page({ admin: false, me: 'bob', tvs: [{ ...LIVING, people: ['amy', 'bob'] }] });
    out.viewer = await viewer.menu(0);
    return out;
  },
  async unpair({ n, label, admin = true, me = 'amy' }) {
    const w = await page({ admin, me });
    await w.menu(n);
    await w.pick(label);
    const asked = { title: w.sheet().getAttribute('aria-label'), words: w.words(), deleted: w.sent('DELETE').length };
    await w.submit();
    return {
      asked, deleted: w.sent('DELETE').map((r) => r[0]), reauths: w.reauths, open: !!w.sheet(),
      cards: w.cards().map((c) => [c.name, c.who]), toasts: w.toasts(), undo: w.all('.ui-toast__action').length, dropped: w.dropped,
    };
  },
  async unpairRefused({ error, status }) {
    const w = await page({ routes: (m) => (m === 'DELETE' ? fail(status, error) : null) });
    await w.menu(1);
    await w.pick('Unpair');
    await w.submit();
    return { open: !!w.sheet(), cards: w.cards().length, toasts: w.toasts() };
  },
  async unpairKept() {
    const w = await page();
    await w.menu(1);
    await w.pick('Unpair');
    await w.cancel();
    return { deleted: w.sent('DELETE').length, cards: w.cards().length };
  },

  /* ── names ── */
  async rename() {
    const w = await page();
    await w.menu(1);
    await w.pick('Rename');
    const input = w.sheet().querySelector('input');
    const before = input.value;
    input.value = 'Guest room';
    await w.submit();
    const out = { before, after: w.cards()[1].name, toasts: w.toasts(), open: !!w.sheet() };
    await w.action('Undo');
    out.undone = w.cards()[1].name;
    out.patched = w.sent('PATCH');
    return out;
  },
  // Renamed twice, or once with doubled blanks, and the first Undo pressed.
  async olderRename({ names }) {
    const w = await page();
    for (const name of names) {
      await w.menu(1);
      await w.pick('Rename');
      w.sheet().querySelector('input').value = name;
      await w.submit();
    }
    await w.press(w.all('.ui-toast__action').filter((b) => b.textContent === 'Undo')[0]);
    return { name: w.cards()[1].name, patched: w.sent('PATCH').length, toasts: w.toasts() };
  },
  async renameRefused() {
    const w = await page({ routes: (m) => (m === 'PATCH' ? fail(422, 'x', { detail: [{ msg: 'no' }] }) : null) });
    await w.menu(1);
    await w.pick('Rename');
    w.sheet().querySelector('input').value = '***';
    await w.submit();
    return { open: !!w.sheet(), typed: w.sheet().querySelector('input').value, name: w.cards()[1].name, toasts: w.toasts() };
  },

  /* ── Chromecast ── */
  async cast() {
    const w = await page();
    const tog = () => w.all('[data-tv-cast] .tog')[0];
    const before = [tog().getAttribute('aria-checked'), tog().getAttribute('aria-disabled')];
    await w.press(tog());
    await w.advance(400);
    return { before, sent: w.sent('PUT'), reauths: w.reauths, toasts: w.toasts() };
  },
  async castStored() {
    const w = await page({ show: false });
    w.server.settings.google_cast_enabled = 'true';
    await w.shown();
    return w.all('[data-tv-cast] .tog')[0].getAttribute('aria-checked');
  },
  async viewerCast() {
    const w = await page({ admin: false, me: 'bob' });
    return { switches: w.all('.tog').length, asked: w.sent('GET').map((r) => r[0]) };
  },

  async marks() {
    const w = await page();
    const mine = (sel) => w.all(sel).map((n) => n.hasAttribute('data-changes'));
    const out = { names: mine('.tv-name'), pair: mine('[data-tv-pair]'), cast: mine('.tog') };
    await w.menu(0);
    out.menu = mine('.gl-menu__item');
    await w.pick('Unpair for everyone');
    out.unpair = mine('.gl-sheet .gl-btn--delete');
    await w.cancel();
    await w.press(w.all('[data-tv-pair]')[0]);
    out.digits = mine('.tv-code input');
    out.next = mine('.gl-sheet .gl-btn--main');
    return out;
  },

  /* ── pairing ── */
  async paired({ people = ['amy'] } = {}) {
    const tv = { id: 9, name: 'TV', people };
    const w = await page({
      routes: (m, url, body, self) => {
        if (url === '/api/tvs/pair/open') return { match_needed: true, expires_in_s: 200 };
        if (url !== '/api/tvs/pair') return null;
        self.server.tvs.push({ ...BEDROOM, id: 9, name: 'TV', on: true, people });
        return { tv };
      },
    });
    await w.press(w.all('[data-tv-pair]')[0]);
    const ok = () => w.sheet().querySelector('.gl-btn--main');
    const out = { first: [w.words(), w.all('.tv-code input').length, ok().textContent, !!ok().disabled] };
    await w.type('123456');
    out.full = !!ok().disabled;
    await w.submit();
    out.second = [w.words(), w.all('.tv-code input').length, ok().textContent, !!ok().disabled];
    await w.type('42');
    await w.submit();
    out.posted = w.sent('POST');
    out.open = !!w.sheet();
    out.cards = w.cards().map((c) => c.name);
    out.toasts = w.toasts();
    if (people.length > 1) return out;
    w.server.tvs.find((t) => t.id === 9).on = true;
    await w.advance(5000);
    out.later = w.cards().pop().status;
    await w.action('Name it');
    w.sheet().querySelector('input').value = 'Kitchen';
    await w.submit();
    out.patched = w.sent('PATCH');
    out.named = w.toasts();
    return out;
  },
  async refused({ step, error, status }) {
    const w = await page({
      routes: (m, url) => {
        if (url === '/api/tvs/pair/open') return step === 1 ? fail(status, error) : { match_needed: true, expires_in_s: 200 };
        return url === '/api/tvs/pair' ? fail(status, error) : null;
      },
    });
    await w.press(w.all('[data-tv-pair]')[0]);
    await w.type('123456');
    await w.submit();
    if (step === 2) {
      await w.type('42');
      await w.submit();
    }
    return {
      open: !!w.sheet(), said: w.sheet().querySelector('.st-said').textContent,
      boxes: w.sheet().querySelectorAll('.tv-code input').map((f) => f.value),
      stopped: w.sent('POST').filter((r) => r[0] === '/api/tvs/pair/stop').length,
    };
  },
  async lost({ there }) {
    const w = await page({
      routes: (m, url, body, self) => {
        if (url === '/api/tvs/pair/open') return { match_needed: true, expires_in_s: 200 };
        if (url !== '/api/tvs/pair') return null;
        if (there) self.server.tvs.push({ ...BEDROOM, id: 9, name: 'TV' });
        return fail(0, 'network_error');
      },
    });
    await w.press(w.all('[data-tv-pair]')[0]);
    await w.type('123456');
    await w.submit();
    await w.type('42');
    await w.submit();
    return { open: !!w.sheet(), toasts: w.toasts(), boxes: w.sheet() ? w.sheet().querySelectorAll('.tv-code input').length : 0 };
  },
  async closed({ when }) {
    let answer;
    const hang = new Promise((resolve) => { answer = resolve; });
    const w = await page({
      routes: (m, url) => {
        if (url === '/api/tvs/pair/open') return when === 'asking' ? { hang } : { match_needed: true, expires_in_s: 200 };
        return null;
      },
    });
    await w.press(w.all('[data-tv-pair]')[0]);
    if (when !== 'before') {
      await w.type('123456');
      await w.submit();
    }
    if (when === 'leaving') await w.hidden();
    else await w.cancel();
    if (when === 'asking') {
      answer({ match_needed: true, expires_in_s: 200 });
      await w.advance(1);
    }
    return { open: !!w.sheet(), stopped: w.sent('POST').filter((r) => r[0] === '/api/tvs/pair/stop') };
  },
  async ranOut() {
    const w = await page({ routes: (m, url) => (url === '/api/tvs/pair/open' ? { match_needed: true, expires_in_s: 200 } : null) });
    await w.press(w.all('[data-tv-pair]')[0]);
    await w.type('123456');
    await w.submit();
    await w.advance(200000);
    return { boxes: w.all('.tv-code input').length, said: w.all('.st-said')[0].textContent, stopped: w.sent('POST').length };
  },
  async address() {
    const w = await page({ path: 'tvs/pair' });
    const sheet = () => w.sheet() && w.sheet().getAttribute('aria-label');
    // The step to the page itself is under way: a dialog opened now would be closed by it.
    const out = { went: w.went, before: sheet() };
    await w.shown();
    out.after = sheet();
    return out;
  },
};

scenarios[process.argv[2]](JSON.parse(process.argv[3] || '{}'))
  .then((out) => console.log(JSON.stringify(out)));
