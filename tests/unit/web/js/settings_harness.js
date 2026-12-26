// Runs the real settings page scripts against a small fake DOM and prints the
// outcome of one scenario as JSON. Usage: node settings_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const { parts } = require('./password_form_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

// One compound selector: tag, #id, .class, [attr], [attr="value"].
function matchesCompound(el, sel) {
  const re = /^([a-zA-Z][\w-]*)?|#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:=(?:"([^"]*)"|([^\]]*)))?\]/g;
  let rest = sel;
  const tag = rest.match(/^[a-zA-Z][\w-]*/);
  if (tag) { if (el.tagName !== tag[0].toUpperCase()) return false; rest = rest.slice(tag[0].length); }
  let m;
  const part = /#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:=(?:"([^"]*)"|([^\]]*)))?\]|(:checked)/y;
  while (rest) {
    part.lastIndex = 0;
    m = part.exec(rest);
    if (!m) return false;
    if (m[1] && el.id !== m[1]) return false;
    if (m[2] && !el.classList.contains(m[2])) return false;
    if (m[6] && !el.checked) return false;
    if (m[3]) {
      const v = el.getAttribute(m[3]);
      const want = m[4] !== undefined ? m[4] : m[5];
      if (v === null || (want !== undefined && v !== want)) return false;
    }
    rest = rest.slice(m[0].length);
  }
  void re;
  return true;
}
function matches(el, selector) {
  return selector.split(',').some((one) => {
    const parts = one.trim().split(/\s+/);
    if (!matchesCompound(el, parts[parts.length - 1])) return false;
    let anc = el.parentNode;
    for (let i = parts.length - 2; i >= 0; i--) {
      while (anc && !matchesCompound(anc, parts[i])) anc = anc.parentNode;
      if (!anc) return false;
      anc = anc.parentNode;
    }
    return true;
  });
}

class El {
  constructor(tag, doc) {
    this.tagName = tag.toUpperCase(); this.doc = doc; this.children = []; this.parentNode = null;
    this.attrs = {}; this.style = { vars: {}, setProperty(k, v) { this.vars[k] = v; }, getPropertyValue(k) { return this.vars[k] || ''; } }; this.listeners = {}; this.dataset = {};
    this.className = ''; this._text = ''; this.id = ''; this.hidden = false; this.disabled = false;
    this.value = ''; this.defaultValue = ''; this.checked = false; this.type = '';
    this.offsetHeight = 40;
  }
  // On the prototype, as a browser has it, so a page script can stand in front of it.
  get value() { return this._value; }
  set value(v) { this._value = v; }
  get classList() {
    const el = this;
    const list = () => el.className.split(/\s+/).filter(Boolean);
    return {
      contains: (c) => list().includes(c),
      add: (...cs) => cs.forEach((c) => { if (!list().includes(c)) el.className = list().concat(c).join(' '); }),
      remove: (...cs) => { el.className = list().filter((x) => !cs.includes(x)).join(' '); },
      toggle: (c, force) => {
        const on = force === undefined ? !list().includes(c) : !!force;
        if (on) el.classList.add(c); else el.classList.remove(c);
        return on;
      },
    };
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === 'id') this.id = String(v);
  }
  getAttribute(k) {
    if (k === 'id') return this.id || null;
    if (k === 'type' && this.type) return this.type;
    if (k.startsWith('data-')) {
      const key = k.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase());
      if (key in this.dataset) return String(this.dataset[key]);
    }
    return k in this.attrs ? this.attrs[k] : null;
  }
  removeAttribute(k) { delete this.attrs[k]; }
  set textContent(t) { this.children.forEach((c) => { c.parentNode = null; }); this.children = []; this._text = String(t); }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(''); }
  replaceChildren(...kids) { this.textContent = ''; kids.forEach((k) => this.appendChild(k)); }
  appendChild(c) { return this.insertBefore(c, null); }
  insertBefore(c, ref) {
    if (c.parentNode) c.parentNode.children = c.parentNode.children.filter((x) => x !== c);
    c.parentNode = this;
    const i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(c); else this.children.splice(i, 0, c);
    return c;
  }
  removeChild(c) { this.children = this.children.filter((x) => x !== c); c.parentNode = null; return c; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  replaceWith(n) { const p = this.parentNode; p.insertBefore(n, this); this.remove(); }
  get firstChild() { return this.children[0] || null; }
  get nextSibling() { const p = this.parentNode; return p ? p.children[p.children.indexOf(this) + 1] || null : null; }
  get nextElementSibling() { return this.nextSibling; }
  get previousElementSibling() { const p = this.parentNode; return p ? p.children[p.children.indexOf(this) - 1] || null : null; }
  contains(o) { for (let n = o; n; n = n.parentNode) if (n === this) return true; return false; }
  closest(sel) { for (let n = this; n; n = n.parentNode) if (n.tagName && matches(n, sel)) return n; return null; }
  addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }
  removeEventListener(t, fn) { this.listeners[t] = (this.listeners[t] || []).filter((f) => f !== fn); }
  dispatchEvent(e) {
    if (!e.target) e.target = this;
    const top = this.doc.listeners[e.type] || [];
    top.filter((f) => this.doc.capturing.has(f)).forEach((f) => f(e));
    for (let n = this; n; n = n.parentNode) (n.listeners[e.type] || []).forEach((f) => f.call(n, e));
    top.filter((f) => !this.doc.capturing.has(f)).forEach((f) => f(e));
  }
  fire(t, extra) { this.dispatchEvent(Object.assign({ type: t, target: this, detail: 1, preventDefault() {}, stopPropagation() {} }, extra)); }
  focus(opts) { this.doc.activeElement = this; this.lastFocusOpts = opts; }
  // What was scrolled into view, and how. A test that scrolls gives an element its place.
  scrollIntoView(how) { this.doc.revealed.push([this.id || this.className, how.block, how.behavior || 'auto']); }
  getBoundingClientRect() { return this.place || { top: 300, bottom: 318 }; }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  querySelectorAll(sel) { return this.all().filter((e) => matches(e, sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  get firstElementChild() { return this.children[0] || null; }
  get lastElementChild() { return this.children[this.children.length - 1] || null; }
  select() {}
  reset() { this.all().forEach((e) => { if (e.tagName === 'INPUT') e.value = e.defaultValue; }); }
}

function build() {
  const timers = [];
  const docListeners = {};
  const htmlClasses = new Set();
  const doc = {
    activeElement: null,
    createElement: (t) => new El(t, doc),
    createElementNS: (ns, t) => new El(t, doc),
    createTextNode: (t) => { const e = new El('#text', doc); e._text = t; return e; },
    getElementById: (id) => body.all().find((e) => e.id === id) || null,
    querySelector: (s) => body.querySelector(s),
    querySelectorAll: (s) => body.querySelectorAll(s),
    listeners: docListeners,
    capturing: new Set(),
    revealed: [],
    documentElement: {
      clientHeight: 844,
      classes: htmlClasses,
      classList: {
        add: (c) => { htmlClasses.add(c); },
        toggle: (c, on) => { if (on) htmlClasses.add(c); else htmlClasses.delete(c); },
      },
      attrs: {},
      setAttribute(k, v) { this.attrs[k] = String(v); },
      removeAttribute(k) { delete this.attrs[k]; },
      hasAttribute(k) { return k in this.attrs; },
      style: { setProperty() {} },
    },
    dispatchEvent: (e) => { (docListeners[e.type] || []).forEach((fn) => fn(e)); },
    addEventListener: (t, fn, capture) => {
      (docListeners[t] = docListeners[t] || []).push(fn);
      if (capture) doc.capturing.add(fn);
    },
  };
  const body = new El('body', doc);
  doc.body = body;
  const ctx = {
    document: doc, console, JSON, Array, Object, String, Math, Promise, Set, TextEncoder, Event: class { constructor(t) { this.type = t; } },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    setTimeout: (fn, ms) => { const t = { fn, ms }; timers.push(t); return t; },
    requestAnimationFrame: (fn) => { const t = { fn, ms: 16 }; timers.push(t); return t; },
    clearTimeout: (t) => { if (timers.includes(t)) timers.splice(timers.indexOf(t), 1); }, MM: {}, UIFeedback: { confirm: () => Promise.resolve(true) },
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ scrollPaddingTop: '125px', scrollPaddingBottom: '72px' }),
    addEventListener: (t, fn) => { (docListeners['window:' + t] = docListeners['window:' + t] || []).push(fn); },
  };
  ctx.window = ctx;
  ctx.performance = performance;
  vm.createContext(ctx);
  const show = (view) => doc.dispatchEvent({ type: 'mm:you-shown', detail: { group: 'settings', view } });
  const load = (f) => {
    vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx);
    if (f !== 'settings/disk_thresholds.js') return;
    // The page is open at Libraries & Paths, unless the test says where.
    const libs = ctx.MM.settings.diskThresholds, init = libs.init;
    libs.init = (o) => { init(o); if (ctx.at !== null) show('settings/libraries'); };
  };
  const add = (tag, props, parent) => {
    const e = new El(tag, doc);
    Object.assign(e, props || {});
    // what the page was served with, unless the test says the browser put something else over it
    if (props && !('defaultValue' in props) && 'value' in props) e.defaultValue = props.value;
    if (props && !('defaultChecked' in props)) e.defaultChecked = e.checked;
    if (props && props.id) e.setAttribute('id', props.id);
    (parent || body).appendChild(e);
    return e;
  };
  const flush = async () => { for (let i = 0; i < 10; i++) await Promise.resolve(); };
  // Runs every timer due so far, and those they set in turn; a failed service's next test, a minute away, is not.
  const drain = () => { while (timers.length) { const t = timers.shift(); if (!(t.ms > 50000)) t.fn(); } };
  return { show, ctx, doc, body, load, add, timers, flush, drain, docListeners };
}

// Markup from [tag, attrs, ...children] arrays.
function plant(h, spec, parent) {
  const [tag, attrs, ...kids] = spec;
  const { class: className = '', ...rest } = attrs;
  const el = h.add(tag, { className }, parent);
  Object.entries(rest).forEach(([k, v]) => el.setAttribute(k, v));
  kids.forEach((kid) => { if (typeof kid === 'string') el.textContent = kid; else plant(h, kid, el); });
  return el;
}

const GOOD = 'Copper lantern 41';

// The form that adds a user, folded away, with its button. `load` the scripts it needs.
function userForm(h) {
  const add = h.doc.getElementById('btn-add-user') || h.add('button', { id: 'btn-add-user' });
  const fold = h.add('div', { id: 'add-user-fold', className: 'setg-fold is-shut', hidden: true });
  const stage = h.add('div', {}, fold);
  const form = plant(h, ['form', { id: 'add-user-form' }, ...parts({ user: 'new-username', fresh: 'new-user-password', submit: 'btn-submit-add-user', cancel: 'btn-cancel-add-user', result: 'create-user-result' })], stage);
  h.add('span', { id: 'add-user-live' });
  const $ = (id) => h.doc.getElementById(id);
  h.load('core/dom.js'); h.load('password-form.js');
  return {
    add, fold, form, name: $('new-username'), pw: $('new-user-password'), submit: $('btn-submit-add-user'), cancel: $('btn-cancel-add-user'),
    send: (name) => { $('new-username').value = name; $('new-user-password').value = GOOD; form.fire('submit'); },
    // the tick is drawn, and stands for a while
    async drawn() {
      for (const ms of [140, 230, 260]) { h.timers.filter((t) => t.ms === ms).forEach((t) => t.fn()); await h.flush(); }
    },
    stood: async () => { h.timers.splice(0).filter((t) => t.ms === 2000).forEach((t) => t.fn()); await h.flush(); },
  };
}

// The libraries part of the settings page, with a save bar and a server that answers as `reply` says.
async function openLibraries(answer, opts) {
  const h = build();
  const page = h.add('div', { className: 'setg-pg' });
  const pills = h.add('div', { id: 'plex-library-pills' }, page);
  const rows = h.add('div', { id: 'disk-threshold-rows' }, page);
  const field = h.add('input', { id: 'base_url', value: 'a', type: 'text' }, page);
  const days = {};
  ['keep_free_gb'].forEach((id) => { days[id] = h.add('input', { id, value: '14', type: 'number' }, page); });
  if (opts.secret) {
    // The secret's field as the server renders it.
    plant(h, opts.secret, page);
    const token = h.doc.getElementById('plex_token');
    token.type = token.getAttribute('type');
  } else {
    h.add('input', { id: 'plex_token', value: opts.noSecret ? '' : '****', type: 'password' }, page);
  }
  const plexUrl = h.add('input', { id: 'plex_url', value: 'http://plex', type: 'text' }, page);
  if (!opts.secret) h.add('button', { className: 'inp-reveal' }, page).setAttribute('data-reveal-target', 'plex_token');
  const bar = h.add('div', { id: 'setg-savebar' });
  const msg = h.add('span', { className: 'sb-msg', textContent: 'Unsaved changes' }, bar);
  const status = h.add('span', { id: 'save-status' }, bar);
  const discard = h.add('button', { id: 'btn-discard' }, bar);
  const save = h.add('button', { id: 'btn-save', textContent: 'Save Settings' }, bar);
  const p = { h, page, recent: [], saveBtn: save, discardBtn: discard, rows, field, days, bar, status, sent: [], toasts: [], said: [], reply: () => Promise.resolve({ status: 'saved' }), stored: () => Promise.reject({}) };
  h.ctx.MM.api = { poll: (fn) => fn,
    get: (u, o) => (u === '/api/plex/libraries' ? (p.recent.push(!!(o && o.recent)), answer()) : u === '/api/settings' ? p.stored() : u.indexOf('/api/settings/disk-usage?path=') === 0 && opts.usage ? opts.usage(new URLSearchParams(u.split('?')[1]).get('path'), new URLSearchParams(u.split('?')[1]).getAll('files')) : Promise.reject({})),
    put: (u, b) => { p.sent.push(JSON.parse(JSON.stringify(b))); return p.reply(b); },
    messageOf: (e, words) => words,
  };
  h.ctx.MM.reauth = { run: (f) => f() };
  h.ctx.UIFeedback.confirm = () => Promise.resolve(true);
  h.ctx.UIFeedback.toast = (m) => p.toasts.push(m);
  ['rows', 'disk_thresholds', 'savebar', 'general'].concat(opts.secret ? ['toggles'] : []).forEach((f) => h.load('settings/' + f + '.js'));
  const m = h.ctx.MM.settings;
  m.diskThresholds.init(opts);
  if (opts.secret) m.toggles.init();
  m.savebar.init({ getPayload: m.general.collectSettings });
  await h.flush();
  const card = (id) => rows.querySelector('[data-lib-id="' + id + '"]');
  const input = (id, f) => card(id).querySelector('[data-field="' + f + '"]');
  return Object.assign(p, {
    card, input, plexUrl, pillsEl: pills,
    on: () => bar.classList.contains('on'),
    says: () => ({ msg: msg.textContent, status: status.textContent, button: save.textContent, partial: bar.classList.contains('is-partial') }),
    type: (id, path) => { input(id, 'path').value = path; input(id, 'path').fire('input'); },
    edit: (v) => { field.value = v; field.fire('input'); },
    day: (v, id) => { const el = days[id || 'keep_free_gb']; el.value = v; el.fire('input'); },
    shows: (id) => card(id) && input(id, 'path').value,
    pills: () => pills.children.filter((c) => c.classList.contains('on')).map((c) => c.dataset.libId),
    pill: (id) => pills.querySelector('[data-lib-id="' + id + '"]').fire('click'),
    press: () => save.fire('click'),
    // every sentence about what was left as it was, from the bar and the toasts alike
    told: () => p.toasts.concat(p.said).join(),
    save: async () => {
      save.fire('click');
      await h.flush();
      if (status.textContent.includes('as it was stored') || status.textContent.includes('as they were stored')) p.said.push(status.textContent);
      h.drain(); await h.flush();
      return p.sent[p.sent.length - 1];
    },
    discard: async () => { discard.fire('click'); await h.flush(); },
  });
}
const plexLists = (...ids) => () => Promise.resolve({ libraries: ids.map((id) => ({ id, title: 'L' + id })) });

// What GET /api/subscribers answers: who gets the next weekly email, each a user named after
// their address, and who turned it off.
const people = (addresses, turnedOff = []) => ({
  recipients: addresses.map((email) => ({ email, username: email.split('@')[0] })),
  turned_off: turnedOff.map(([username, email]) => ({ username, email })),
});
const names = (list, cls) => list.children.filter((c) => c.classList.contains(cls));

// Opens a Team row's ⋯ menu and picks *action* from it, as a click does.
function choose(row, action) {
  row.querySelector('[data-user-action="more"]').fire('click');
  row.querySelector('.usr-menu [data-user-action="' + action + '"]').fire('click');
}

// Opens a Team row's role and picks *role* from it.
function pick(row, role) {
  const btn = row.querySelector('[data-user-action="role"]');
  btn.fire('click');
  btn.parentNode.querySelector('[data-user-action="' + role + '"]').fire('click');
}

function plexPage(refusal) {
  const h = build();
  h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
  const userList = h.add('div', { id: 'user-list' });
  const p = { h, sent: [], toasts: [], errors: [], say: { ok: true }, rows: () => names(userList, 'usr-row') };
  h.ctx.MM.reauth = { run: (f) => f() };
  p.unlink = async () => {
    choose(p.rows()[1], 'unlink');
    await h.flush();
  };
  h.ctx.MM.api = { poll: (fn) => fn,
    get: () => Promise.resolve({ current: 'ann', users: [
      { id: 1, username: 'ann', role: 'admin', plex_linked_at: '2026-10-01T12:00:00+00:00' },
      { id: 2, username: 'bob', role: 'viewer', plex_linked_at: '2026-11-12T12:00:00+00:00' },
      { id: 3, username: 'cat', role: 'viewer', plex_linked_at: null },
    ] }),
    delete: (u) => {
      p.sent.push(u);
      return refusal ? Promise.reject({ status: refusal }) : Promise.resolve({});
    },
    messageOf: () => 'why',
  };
  h.ctx.UIFeedback = { success: (m) => p.toasts.push(m), error: (m) => p.errors.push(m), confirm: () => Promise.resolve(p.say.ok) };
  h.ctx.MM.settings.users.init();
  return p;
}

// The Email card as the page serves it, with the scripts that keep it. `served` is what is saved.
async function mailPage(served, scrolls) {
  const h = build();
  const scroller = scrolls ? h.add('div', { className: 'stx__body' }) : null;
  const page = h.add('div', { className: 'setg-pg' }, scroller);
  const tile = (parent, label) => {
    const t = h.add('span', { className: 'glyph gy-mailgun' }, parent);
    t.setAttribute('data-mark-of', 'email');
    const use = h.add('use', {}, t);
    use.setAttribute('href', '#logo-mailgun');
    return use;
  };
  const overview = h.add('div', { className: 'ov-row' }, page);
  const overviewUse = tile(overview);
  const card = h.add('div', { className: 'intg-card', id: 'intg-email' }, page);
  const hd = h.add('div', { className: 'intg-card-hd' }, card);
  const cardUse = tile(hd);
  const pill = h.add('span', { className: 'conn err' }, hd);
  pill.setAttribute('data-conn', 'email');
  const bd = h.add('div', { className: 'intg-card-bd' }, card);
  const why = h.add('p', { className: 'intg-why' }, bd);
  const mail = served.mail_provider || 'mailgun';
  // As _components.html prov_cards draws them, over the hidden input a save sends.
  const group = h.add('div', { className: 'ai2-provs ai2-provs--3' }, h.add('div', { className: 'ai2-pick' }, bd));
  group.setAttribute('role', 'radiogroup');
  const cards = {};
  [['mailgun', 'Mailgun'], ['ses', 'Amazon SES'], ['smtp', 'SMTP']].forEach(([v, name]) => {
    const b = h.add('button', { className: 'ai2-prov' }, group);
    b.setAttribute('role', 'radio');
    b.setAttribute('data-prov', v);
    b.setAttribute('data-name', name);
    b.setAttribute('aria-checked', String(v === mail));
    h.add('span', { className: 'ai2-prov-st' }, b);
    cards[v] = b;
  });
  const choice = h.add('input', { id: 'mail_provider', type: 'hidden', value: mail, defaultValue: mail }, bd);
  const row = (provider, ...fields) => {
    const r = h.add('div', { className: 'fld-row' }, bd);
    r.setAttribute('data-shown-by', 'mail_provider');
    r.setAttribute('data-shown-for', provider);
    if (mail !== provider) r.hidden = true;
    fields.forEach((id) => {
      if (id === 'smtp_security') {
        const sel = h.add('select', { id, value: served[id] || 'starttls' }, r);
        ['starttls', 'tls'].forEach((v) => {
          const o = h.add('option', { value: v }, sel);
          if (v === sel.value) o.setAttribute('selected', '');
        });
        return;
      }
      const input = h.add('input', { id, value: served[id] || '', type: 'text' }, r);
      if (id === 'smtp_port') input.setAttribute('placeholder', '587');
    });
  };
  row('mailgun', 'mailgun_domain', 'mailgun_api_key', 'mailgun_from_address');
  row('ses', 'ses_region', 'ses_from_address');
  row('smtp', 'smtp_host', 'smtp_port');
  row('smtp', 'smtp_security', 'smtp_from_address');
  const test = h.add('button', { className: 'btn-test', textContent: 'Test' }, bd);
  test.setAttribute('data-test-service', 'email');
  const bar = h.add('div', { id: 'setg-savebar' });
  const save = h.add('button', { id: 'btn-save' }, bar);
  h.add('button', { id: 'btn-discard' }, bar);
  h.add('span', { id: 'save-status' }, bar);
  const sent = [];
  const posts = [];
  const toasts = [];
  const m = { h, card, why, pill, cardUse, overviewUse, scroller, test, posts, toasts, group, cards, fail: null };
  const never = () => new Promise(() => {});
  h.ctx.MM.api = { poll: (fn) => fn,
    get: never, post: (u) => { posts.push(u); return never(); }, messageOf: () => 'x',
    put: (u, b) => { sent.push(JSON.parse(JSON.stringify(b))); return m.fail ? Promise.reject({ status: 422, data: { detail: m.fail } }) : Promise.resolve({ status: 'saved' }); },
  };
  h.ctx.MM.reauth = { run: (f) => f() };
  h.ctx.UIFeedback.confirm = () => Promise.resolve(true);
  h.ctx.UIFeedback.toast = (t) => toasts.push(t);
  h.doc.documentElement.style = { setProperty() {} };
  h.ctx.ResizeObserver = function () { this.observe = () => {}; this.disconnect = () => {}; };
  ['core/dom.js', 'settings/rows.js', 'settings/providers.js', 'settings/integrations.js', 'settings/savebar.js', 'settings/general.js'].forEach((f) => h.load(f));
  h.ctx.MM.settings.integrations.init();
  h.ctx.MM.settings.savebar.init({ getPayload: h.ctx.MM.settings.general.collectSettings });
  const el = (id) => h.doc.getElementById(id);
  return Object.assign(m, {
    el, sent: () => Object.keys(sent[sent.length - 1] || {}),
    value: (id) => el(id).value,
    barOn: () => bar.classList.contains('on'),
    // the provider whose fields are on show
    shown: () => h.doc.querySelectorAll('[data-shown-for]').filter((r) => !r.hidden && !(r.parentNode && r.parentNode.hidden)).map((r) => r.getAttribute('data-shown-for')).filter((v, i, all) => all.indexOf(v) === i),
    choose: (v) => cards[v].fire('click'),
    // each card: chosen or not, in the tab order or not, and its name with its state
    look: () => Object.keys(cards).map((v) => [v, cards[v].getAttribute('aria-checked'), cards[v].tabIndex, cards[v].getAttribute('aria-label')]),
    type: (id, v) => { el(id).value = v; el(id).fire('input'); },
    save: async () => { save.fire('click'); await h.flush(); h.drain(); await h.flush(); },
    discard: async () => { el('btn-discard').fire('click'); await h.flush(); },
    status: () => el('save-status').textContent,
    sets: () => h.doc.querySelectorAll('.mail-set'),
  });
}

const scenarios = {
  // Sizes said by rows.bytes, for the byte counts given as a JSON list.
  async bytes() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js');
    return JSON.parse(process.argv[3]).map((n) => h.ctx.MM.settings.rows.bytes(n));
  },
  // The row goes only when its height has closed, and focus moves to the next row.
  async leave() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js');
    const list = h.add('div', { id: 'list' });
    const rows = ['a', 'b', 'c'].map((n) => {
      const r = h.add('div', { className: 'r' }, list);
      r.dataset.n = n;
      h.add('button', { className: 'link-danger' }, r);
      return r;
    });
    rows[1].children[0].focus();
    let done = 0;
    h.ctx.MM.settings.rows.leave(rows[1], { focusSelector: '.link-danger', done: () => { done += 1; } });
    rows[1].fire('transitionend', { propertyName: 'opacity' });
    const afterOpacity = { present: !!rows[1].parentNode, done };
    rows[1].fire('transitionend', { propertyName: 'height' });
    const focusOnNext = h.doc.activeElement === rows[2].children[0];
    const noScroll = !!(rows[2].children[0].lastFocusOpts && rows[2].children[0].lastFocusOpts.preventScroll);
    // a second row, left to the timeout fallback
    rows[2].children[0].focus();
    h.ctx.MM.settings.rows.leave(rows[2], { focusSelector: '.link-danger' });
    h.timers.forEach((t) => t.fn());
    return {
      afterOpacity, afterHeight: { present: !!rows[1].parentNode, done }, focusOnNext, noScroll,
      fallbackRemoved: !rows[2].parentNode, focusOnPrev: h.doc.activeElement === rows[0].children[0],
    };
  },

  // Discard puts back what was on the page at load, and what was last saved after a save.
  async savebar() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    const discard = h.add('button', { id: 'btn-discard' }, bar);
    const input = h.add('input', { id: 'plex_url', value: 'http://a', type: 'text' }, page);
    const box = h.add('input', { id: 'flag', type: 'checkbox', checked: true }, page);
    h.ctx.MM.api = { poll: (fn) => fn, put: () => Promise.resolve({ status: 'saved' }), messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    let confirmed = true;
    const askedFromDiscard = [];
    h.ctx.UIFeedback.confirm = () => { askedFromDiscard.push(h.doc.activeElement === discard); return Promise.resolve(confirmed); };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    const edit = (v, c) => { input.value = v; box.checked = c; input.fire('input'); };
    edit('http://b', false);
    const dirty = bar.classList.contains('on');
    discard.fire('click');
    await h.flush();
    const afterDiscard = { value: input.value, checked: box.checked, dirty: bar.classList.contains('on') };
    // save a new value, then edit again and discard: back to the saved value
    edit('http://c', true);
    save.fire('click');
    await h.flush();
    edit('http://d', false);
    discard.fire('click');
    await h.flush();
    const afterSaveDiscard = { value: input.value, flag: box.checked };
    // a refused dialog leaves the edits alone
    confirmed = false;
    edit('http://e', false);
    discard.fire('click');
    await h.flush();
    return { dirty, askedFromDiscard, afterDiscard, afterSaveDiscard, afterSave: { value: input.value === 'http://e' ? 'kept' : input.value, flag: box.checked } };
  },

  // The page is told the bar's height when it shows, and again each time the bar is resized.
  async saveBarHeight() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const input = h.add('input', { id: 'plex_url', value: 'http://a', type: 'text' }, page);
    h.ctx.MM.api = { poll: (fn) => fn };
    const told = [];
    h.doc.documentElement.style = { setProperty: (k, v) => told.push({ [k]: v }) };
    const resized = [];
    h.ctx.ResizeObserver = function (fn) { this.observe = (el) => { if (el === bar) resized.push(fn); }; this.disconnect = () => {}; };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    bar.offsetHeight = 61;
    input.value = 'http://b'; input.fire('input');
    // the caption wraps to more lines
    bar.offsetHeight = 258;
    resized.forEach((fn) => fn());
    return told;
  },

  // A refusal that wraps the bar to more lines eases its height; under reduced motion it does not.
  async saveBarEases() {
    const out = {};
    for (const calm of [false, true]) {
      const h = build();
      const page = h.add('div', { className: 'setg-pg' });
      const bar = h.add('div', { id: 'setg-savebar' });
      const input = h.add('input', { id: 'plex_url', value: 'http://a', type: 'text' }, page);
      h.ctx.MM.api = { poll: (fn) => fn };
      h.doc.documentElement.style = { setProperty() {} };
      const changed = [];
      h.ctx.MutationObserver = function (fn) { this.observe = () => changed.push(fn); };
      h.ctx.matchMedia = () => ({ matches: calm });
      h.ctx.getComputedStyle = () => ({ getPropertyValue: (k) => ({ '--dur': '.2s', '--ease-out': ' ease-out' })[k] });
      const eased = [];
      bar.animate = (frames, opts) => { const a = { frames, opts }; eased.push(a); return a; };
      h.load('settings/savebar.js');
      h.ctx.MM.settings.savebar.init({});
      bar.offsetHeight = 69;
      input.value = 'http://b'; input.fire('input');
      changed.forEach((fn) => fn());
      bar.offsetHeight = 79;
      changed.forEach((fn) => fn());
      // while that one runs, further changes do not start another
      bar.offsetHeight = 74;
      changed.forEach((fn) => fn());
      out[calm ? 'calm' : 'full'] = eased.map((a) => [a.frames.map((f) => f.height), a.opts.duration, a.opts.easing]);
    }
    return out;
  },

  // Edits held elsewhere on the Watch page still count once Settings has loaded, in either order.
  async unsavedTogether() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const input = h.add('input', { id: 'plex_url', value: 'http://a', type: 'text' }, page);
    h.add('div', { id: 'setg-savebar' });
    let elsewhere = false;
    let asked = 0;
    h.ctx.MM.api = { poll: (fn) => fn, hasUnsavedChanges: () => { asked += 1; return elsewhere; } };
    const start = () => { h.load('settings/savebar.js'); h.ctx.MM.settings.savebar.init({}); };
    const check = () => h.ctx.MM.api.hasUnsavedChanges();
    start();
    elsewhere = true;
    const elsewhereOnly = check();
    elsewhere = false;
    const neither = check();
    // Settings loaded a second time asks what was there before once, not twice.
    start();
    asked = 0;
    check();
    const askedOnce = asked === 1;
    // A part of the page that loads after Settings and wraps the check keeps Settings' edits.
    const settingsCheck = h.ctx.MM.api.hasUnsavedChanges;
    h.ctx.MM.api.hasUnsavedChanges = () => settingsCheck();
    input.value = 'http://b';
    input.fire('input');
    return { elsewhereOnly, neither, askedOnce, settingsOnly: check(), ownOnly: h.ctx.MM.settings.savebar.isDirty() };
  },

  // Settings loaded again in place of a copy left with edits: the copy that is gone holds nothing back.
  async unsavedAfterReload() {
    const h = build();
    let page = h.add('div', { className: 'setg-pg' });
    let input = h.add('input', { id: 'plex_url', value: 'http://a', type: 'text' }, page);
    let bar = h.add('div', { id: 'setg-savebar' });
    h.ctx.MM.api = { poll: (fn) => fn, hasUnsavedChanges: () => false };
    const start = () => { h.load('settings/savebar.js'); h.ctx.MM.settings.savebar.init({}); };
    start();
    input.value = 'http://b';
    input.fire('input');
    const dirtyFirst = h.ctx.MM.api.hasUnsavedChanges();
    page.remove();
    bar.remove();
    page = h.add('div', { className: 'setg-pg' });
    input = h.add('input', { id: 'plex_url', value: 'http://a', type: 'text' }, page);
    bar = h.add('div', { id: 'setg-savebar' });
    start();
    return { dirtyFirst, afterReload: h.ctx.MM.api.hasUnsavedChanges() };
  },

  // A refused save shows the field it refused, out from under the bar, and leaves the focus where it was.
  async refusedInView() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    h.add('button', { id: 'btn-discard' }, bar);
    h.add('span', { id: 'save-status' }, bar);
    const row = h.add('div', { className: 'setg-row' }, page);
    const input = h.add('input', { id: 'base_url', value: '', type: 'text' }, row);
    const detail = [{ loc: ['body', 'base_url'], msg: 'Value error, URL must include a host' }];
    h.ctx.MM.api = { poll: (fn) => fn, put: () => Promise.reject({ status: 422, data: { detail } }), messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.UIFeedback.confirm = () => Promise.resolve(true);
    // An 844px screen: the row sits clear of the 80px bar, which grows to 175px for the error and settles at 193px a frame on.
    let height = 80;
    bar.getBoundingClientRect = () => ({ top: 844 - height, bottom: 844 });
    row.place = { top: 700, bottom: 744 };
    h.ctx.scrollBy = (x, y) => { row.place = { top: row.place.top - y, bottom: row.place.bottom - y }; };
    h.doc.documentElement.style = { setProperty() {} };
    const resized = [];
    h.ctx.ResizeObserver = function (fn) { this.observe = () => resized.push(fn); this.disconnect = () => resized.splice(resized.indexOf(fn), 1); };
    h.doc.removeEventListener = () => {};
    const frame = (to) => { height = to; h.timers.splice(0).filter((t) => t.ms === 16).forEach((t) => t.fn()); resized.forEach((fn) => fn()); };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    input.value = 'http://'; input.fire('input');
    save.focus();
    save.fire('click');
    await h.flush();
    frame(175);
    frame(193);
    return {
      revealed: h.doc.revealed.map((r) => r[0]),
      focus: h.doc.activeElement && h.doc.activeElement.id,
      roomAboveBar: bar.getBoundingClientRect().top - row.place.bottom,
    };
  },

  // While the password is asked for the bar does not say it is saving; backing out leaves a Save that works.
  async reauthWait() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save', className: 'btn btn--primary' }, bar);
    h.add('button', { id: 'btn-discard' }, bar);
    const status = h.add('span', { id: 'save-status' }, bar);
    const input = h.add('input', { id: 'plex_url', value: 'old', type: 'text' }, page);
    const look = () => ({ text: save.textContent, disabled: save.disabled, status: status.textContent });
    const asked = [];
    h.ctx.MM.api = { poll: (fn) => fn, put: () => Promise.reject({ status: 403, data: { reauth_required: true } }), messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f, words) => f().catch((err) => { asked.push([look(), words]); throw { error: 'reauth_cancelled', err }; }) };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    input.value = 'new'; input.fire('input');
    save.fire('click');
    await h.flush();
    return { asked, cancelled: look(), again: save.classList.contains('btn--danger') };
  },

  // A refusal of fields is mended in the fields, so the button says Save and not Try again.
  async refusedButton() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save', className: 'btn btn--primary' }, bar);
    h.add('button', { id: 'btn-discard' }, bar);
    h.add('span', { id: 'save-status' }, bar);
    const row = h.add('div', { className: 'setg-row' }, page);
    const input = h.add('input', { id: 'min_age_days', value: '5', type: 'number' }, row);
    input.setAttribute('min', '1'); input.setAttribute('max', '365');
    let fail = { status: 500, data: {} };
    h.ctx.MM.api = { poll: (fn) => fn, put: () => Promise.reject(fail), messageOf: () => 'Could not reach the server.' };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    const look = () => ({ text: save.textContent, danger: save.classList.contains('btn--danger') });
    input.value = '0'; input.fire('input');
    save.fire('click');
    const outOfRange = look();
    input.value = '7'; input.fire('input');
    save.fire('click');
    await h.flush();
    return { outOfRange, serverFault: look() };
  },

  // The bar slides away and is hidden once that is over, not in one frame; a keyboard press is told from a pointer's.
  async barLeaves() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    h.add('button', { id: 'btn-save' }, bar);
    const discard = h.add('button', { id: 'btn-discard' }, bar);
    h.add('span', { id: 'save-status' }, bar);
    const input = h.add('input', { id: 'plex_url', value: 'old', type: 'text' }, page);
    h.ctx.UIFeedback.confirm = () => Promise.resolve(true);
    h.ctx.MM.api = { poll: (fn) => fn, put: () => Promise.resolve({ status: 'saved' }), messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    const look = () => ({ on: bar.classList.contains('on'), leaving: bar.classList.contains('is-leaving') });
    const edit = (v) => { input.value = v; input.fire('input'); };
    edit('new');
    const shown = look();
    discard.fire('click');
    await h.flush();
    const discarded = look();
    bar.fire('animationend', { target: bar });
    const gone = look();
    edit('again');
    const back = look();
    // discarded again and nothing ends the animation: the timer does
    discard.fire('click');
    await h.flush();
    h.drain();
    const timed = look();
    return { shown, discarded, gone, back, timed };
  },

  // Save from a button outside the bar returns the focus to the edit only for a key press: a touch would raise the keyboard.
  async saveFrom() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    h.add('button', { id: 'btn-save' }, bar);
    h.add('button', { id: 'btn-discard' }, bar);
    h.add('span', { id: 'save-status' }, bar);
    const input = h.add('input', { id: 'plex_url', value: 'old', type: 'text' }, page);
    h.ctx.MM.api = { poll: (fn) => fn, put: () => Promise.resolve({ status: 'saved' }), messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    const out = {};
    for (const [name, fromKeyboard] of [['pointer', false], ['keyboard', true]]) {
      input.value = name; input.fire('input');
      h.body.focus();
      h.ctx.MM.settings.savebar.save(fromKeyboard);
      await h.flush();
      h.drain();
      out[name] = h.doc.activeElement === input;
    }
    return out;
  },

  // The settings a save sends.
  async payloadKeys() {
    const h = build();
    h.load('settings/general.js');
    return Object.keys(h.ctx.MM.settings.general.collectSettings());
  },

  // An edit made while a save is under way, or just after it, is not in what was sent.
  async editDuringSave() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    const discard = h.add('button', { id: 'btn-discard' }, bar);
    const status = h.add('span', { id: 'save-status' }, bar);
    const input = h.add('input', { id: 'plex_url', value: 'old', type: 'text' }, page);
    let reply;
    h.ctx.MM.api = { poll: (fn) => fn, put: () => new Promise((done) => { reply = () => done({ status: 'saved' }); }), messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.UIFeedback.confirm = () => Promise.resolve(true);
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    const edit = (v) => { input.value = v; input.fire('input'); };
    const now = () => ({ on: bar.classList.contains('on'), button: save.textContent, disabled: save.disabled });
    edit('first');
    status.textContent = 'standing';
    save.focus();
    save.fire('click', { detail: 0 });
    const emptied = status.textContent === '';
    const discardWhileSending = discard.disabled;
    input.focus();
    edit('during');
    reply();
    await h.flush();
    const status1 = status.textContent;
    const partial = [bar.classList.contains('is-partial')];
    h.drain();
    const during = now();
    const keptPlace = h.doc.activeElement === input;
    discard.fire('click');
    await h.flush();
    const discarded = input.value;
    partial.push(bar.classList.contains('is-partial'));
    // the moment between the reply and the bar hiding
    edit('second');
    save.fire('click');
    reply();
    await h.flush();
    const said = save.textContent;
    edit('after');
    h.drain();
    const after = now();
    // with no edit the bar goes
    save.fire('click');
    reply();
    await h.flush();
    h.drain();
    return { partial, emptied, discardWhileSending, during, status: status1, keptPlace, discarded, said, after, quiet: now(), discardAfter: discard.disabled };
  },

  // After a failed save any edit, a switch included, puts the bar back to unsaved.
  async editAfterFailure() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save', className: 'btn btn--primary' }, bar);
    const status = h.add('span', { id: 'save-status' }, bar);
    const input = h.add('input', { id: 'plex_url', value: 'a', type: 'text' }, page);
    h.ctx.MM.api = { poll: (fn) => fn, put: () => Promise.reject({ status: 429, data: {} }), messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    const now = () => ({ button: save.textContent, primary: save.classList.contains('btn--primary'), error: bar.classList.contains('is-error'), status: status.textContent });
    const fail = async () => { save.fire('click'); await h.flush(); return now(); };
    const edit = (v) => { input.value = v; input.fire('input'); };
    edit('b');
    const failed = await fail();
    edit('c');
    const typed = now();
    await fail();
    h.ctx.MM.settings.savebar.markDirty();
    return { failed, typed, switched: now() };
  },

  // The bar shows only while something differs from what was saved.
  async putBack() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const pills = h.add('div', { id: 'plex-library-pills' }, page);
    const rows = h.add('div', { id: 'disk-threshold-rows' }, page);
    const input = h.add('input', { id: 'base_url', value: 'a', type: 'text' }, page);
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    let reply = () => Promise.resolve({ status: 'saved' });
    h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.resolve({ libraries: [{ id: 1, title: 'L1' }, { id: 2, title: 'L2' }] }), put: () => reply(), messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    ['rows', 'disk_thresholds', 'savebar', 'general'].forEach((f) => h.load('settings/' + f + '.js'));
    const m = h.ctx.MM.settings;
    m.diskThresholds.init({ selectedLibs: ['1', '2'], diskThresholds: { 1: { path: '/a', threshold: 80 } } });
    m.savebar.init({ getPayload: m.general.collectSettings });
    await h.flush();
    const on = () => bar.classList.contains('on');
    const out = { start: on() };
    const type = (el, v) => { el.value = v; el.fire('input'); return on(); };
    const pill = () => { pills.querySelector('[data-lib-id="1"]').fire('click'); return on(); };
    out.text = [type(input, 'ab'), type(input, 'a')];
    const path = rows.querySelector('[data-lib-id="1"]').querySelector('[data-field="path"]');
    out.path = [type(path, '/ab'), type(path, '/a')];
    out.pill = [pill(), pill()];
    // a failed save whose edit is put back
    reply = () => Promise.reject({ status: 422, data: {} });
    type(input, 'b');
    save.fire('click');
    await h.flush();
    out.failed = [on(), type(input, 'a'), bar.classList.contains('is-error')];
    // an edit made and unmade while a save is under way was saved as it stands
    let finish;
    reply = () => new Promise((r) => { finish = r; });
    type(input, 'b');
    save.fire('click');
    type(input, 'bc'); type(input, 'a'); type(input, 'b');
    out.whileSaving = on();
    finish({ status: 'saved' });
    await h.flush();
    out.saved = save.textContent;
    h.drain();
    out.after = on();
    return out;
  },

  // A save sends the settings that were changed and no others.
  async changedOnly() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    const input = (id, value, more) => h.add('input', Object.assign({ id, value, type: 'text' }, more), page);
    const url = input('base_url', 'http://a');
    input('plex_token', '****');
    const days = input('keep_free_gb', '14');
    const model = h.add('select', { id: 'openai_model', value: 'default' }, page);
    h.add('option', { value: 'default' }, model);
    h.add('option', { value: 'other' }, model);
    // a browser going back to the page puts back what was typed there, Chrome after the scripts have run
    const time = input('scan_time', '09:00');
    const toggle = h.add('span', { className: 'tog' }, page);
    toggle.setAttribute('data-toggle', ''); toggle.setAttribute('data-target', 'suggestions_enabled');
    const hidden = input('suggestions_enabled', 'true', { type: 'hidden' });
    const sent = [];
    h.ctx.MM.api = { poll: (fn) => fn, put: (u, b) => { sent.push(JSON.parse(JSON.stringify(b))); return Promise.resolve({ status: 'saved' }); }, messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    ['savebar', 'general', 'toggles'].forEach((f) => h.load('settings/' + f + '.js'));
    h.ctx.innerHeight = 800; h.ctx.scrollY = 0;
    h.ctx.MM.settings.toggles.init();
    hidden.defaultValue = hidden.value;
    h.ctx.MM.settings.savebar.init({ getPayload: h.ctx.MM.settings.general.collectSettings });
    time.value = '10:00';
    (h.docListeners['window:pageshow'] || []).forEach((f) => f());
    const out = { leftTyped: bar.classList.contains('on'), hidden: hidden.value };
    const press = async () => { save.fire('click'); await h.flush(); h.drain(); return sent[sent.length - 1]; };
    out.restored = await press();
    const edit = (el, v) => { el.value = v; el.fire('input'); };
    edit(days, '20');
    out.one = await press();
    edit(url, 'http://b'); edit(model, 'other');
    out.two = await press();
    edit(days, '30.5');
    out.fraction = await press();
    return out;
  },

  // A Scan time cleared and saved is refused in the bar, not sent: the server keeps the stored one for a blank.
  async blankScanTime() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save', textContent: 'Save Settings' }, bar);
    const status = h.add('span', { id: 'save-status' }, bar);
    const row = h.add('div', { className: 'setg-row' }, page);
    const time = h.add('input', { id: 'scan_time', value: '10:00', type: 'time', required: true }, row);
    time.setAttribute('required', '');
    time.setAttribute('aria-label', 'Scan time');
    const url = h.add('input', { id: 'base_url', value: 'http://a', type: 'text' }, page);
    const sent = [];
    h.ctx.MM.api = { poll: (fn) => fn, put: (u, b) => { sent.push(JSON.parse(JSON.stringify(b))); return Promise.resolve({ status: 'saved' }); }, messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    ['savebar', 'general'].forEach((f) => h.load('settings/' + f + '.js'));
    h.ctx.MM.settings.savebar.init({ getPayload: h.ctx.MM.settings.general.collectSettings });
    const edit = (el, v) => { el.value = v; el.fire('input'); };
    const press = async () => { save.fire('click'); await h.flush(); h.drain(); };
    edit(time, ''); edit(url, 'http://b');
    await press();
    const out = { refused: { sent: sent.length, status: status.textContent, error: bar.classList.contains('is-error'), button: save.textContent } };
    edit(time, '11:30');
    await press();
    out.fixed = sent[sent.length - 1];
    return out;
  },

  // A list that could not load says so as an error, and loads again from its Try again.
  async listRetry() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js'); h.load('settings/integrations.js'); h.load('settings/newsletter.js');
    const lists = { users: h.add('div', { id: 'user-list' }), summary: h.add('div', { id: 'newsletter-summary' }) };
    let down = true;
    const asked = [];
    h.ctx.MM.api = { poll: (fn) => fn,
      get: (u) => {
        asked.push(u);
        if (down) return Promise.reject({ status: 500 });
        return Promise.resolve(u === '/api/users'
          ? { current: 'ann', users: [{ id: 1, username: 'ann', role: 'admin' }] }
          : people(['a@x']));
      },
    };
    h.ctx.MM.settings.users.init();
    h.ctx.MM.settings.newsletter.init();
    await h.flush();
    const out = {};
    for (const [name, list] of Object.entries(lists)) {
      const line = list.children[0];
      const retry = line.querySelector('.setg-retry');
      out[name] = { cls: line.className, color: (line.style && line.style.color) || '', retry: retry && retry.textContent };
      asked.length = 0;
      down = false;
      retry.fire('click');
      await h.flush();
      out[name].asked = asked.slice();
      out[name].rows = name === 'summary' ? list.textContent : list.children.map((c) => c.className);
      out[name].focused = h.doc.activeElement === list;
      down = true;
    }
    return out;
  },

  // Plex set up by a save shows its libraries then, and a load that failed is tried again from its note.
  async plexLibrariesLater() {
    let answer = () => Promise.reject({ error: 'plex_not_configured' });
    let asked = 0;
    const p = await openLibraries(() => { asked += 1; return answer(); }, { selectedLibs: ['1'], diskThresholds: {} });
    const note = () => p.pillsEl.children.map((c) => c.textContent).join();
    const out = { first: { asked, note: note(), retry: !!p.pillsEl.querySelector('.setg-retry') } };
    answer = plexLists(1, 2);
    p.edit('http://elsewhere');
    await p.save();
    out.otherSaved = { asked, pills: p.pillsEl.querySelectorAll('[data-lib-id]').length };
    p.plexUrl.value = 'http://plex.lan'; p.plexUrl.fire('input');
    await p.save();
    await p.h.flush();
    out.plexSaved = { asked, pills: p.pillsEl.querySelectorAll('[data-lib-id]').map((b) => b.dataset.libId), rows: !!p.card('1') };
    answer = () => Promise.reject({ status: 502 });
    p.plexUrl.value = 'http://plex.gone'; p.plexUrl.fire('input');
    await p.save();
    await p.h.flush();
    const retry = p.pillsEl.querySelector('.setg-retry');
    out.failed = { asked, note: note(), retry: !!retry };
    answer = plexLists(3);
    retry.fire('click');
    await p.h.flush();
    out.retried = { asked, pills: p.pillsEl.querySelectorAll('[data-lib-id]').map((b) => b.dataset.libId) };
    out.tookARecentRead = p.recent;
    return out;
  },

  // The picture each person gets in the Team list.
  async avatars() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.resolve({ current: 'x', users: [
      { id: 1, username: 'x', role: 'admin', avatar_url: '/static/avatars/avatar-03.svg' },
      { id: 2, username: 'bob', role: 'viewer', avatar_url: '/api/avatars/2?v=ab' },
    ] }) };
    h.ctx.MM.settings.users.init();
    await h.flush();
    return names(userList, 'usr-row').map((r) => {
      const img = r.querySelector('img');
      return { src: img.src, alt: img.alt, hidden: img.parentNode.getAttribute('aria-hidden') };
    });
  },

  // Whose Plex account is linked, then one unlinked: the question declined, and answered.
  async plexLinks() {
    const p = plexPage();
    await p.h.flush();
    const states = p.rows().map((r) => {
      const el = r.querySelector('.usr-plex');
      const item = r.querySelector('[data-user-action="unlink"]');
      return el && { text: el.title, unlink: item && item.textContent };
    });
    const row = p.rows()[1];
    const there = () => Boolean(row.querySelector('.usr-plex'));
    p.say.ok = false;
    await p.unlink();
    const declined = { sent: p.sent.slice(), there: there() };
    p.say.ok = true;
    await p.unlink();
    p.h.drain();
    const offered = Boolean(row.querySelector('[data-user-action="unlink"]'));
    return { states, declined, sent: p.sent, gone: !there(), offered, toasts: p.toasts, focused: p.h.doc.activeElement.dataset.userAction };
  },

  async plexUnlinkRefused() {
    const p = plexPage(Number(process.argv[3]));
    await p.h.flush();
    const btn = p.rows()[1].querySelector('[data-user-action="more"]');
    await p.unlink();
    p.h.drain();
    const there = Boolean(p.rows()[1].querySelector('.usr-plex'));
    return { there, errors: p.errors, busy: there ? btn.getAttribute('aria-disabled') : null };
  },

  // New rows land where the server lists them.
  async insertOrder() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/integrations.js'); h.load('settings/newsletter.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    const adding = userForm(h);
    let users = [[1, 'ann'], [3, 'cat'], [5, 'eve']];
    h.ctx.MM.api = { poll: (fn) => fn,
      get: (u) => Promise.resolve(u === '/api/users'
        ? { current: 'ann', users: users.map(([id, username]) => ({ id, username, role: 'viewer' })) }
        : people([])),
      post: () => Promise.resolve({}),
      messageOf: () => 'x',
    };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.MM.settings.newsletter.init();
    h.ctx.MM.settings.users.init();
    await h.flush();
    users = [[1, 'ann'], [2, 'bob'], [3, 'cat'], [4, 'dan'], [5, 'eve']];
    adding.send('dan');
    await h.flush();
    // the new rows come in once the form has closed
    await adding.drawn();
    await adding.stood();
    h.drain();
    await h.flush();
    const role = userList.querySelector('[data-user-action="role"]');
    const roleName = { text: role.textContent, aria: role.getAttribute('aria-label') };
    // the rows already there keep the notes in their forms
    const hints = names(userList, 'usr-row').filter((r) => r.querySelector('form')).map((r) => r.querySelectorAll('.fld-sub').length);
    return { roleName, hints, userRows: names(userList, 'usr-row').map((r) => String(r.dataset.userId)) };
  },

  // The add user form that is sending ignores its own toggle and Cancel.
  async busyAddForm() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    h.add('div', { id: 'user-list' });
    const adding = userForm(h);
    h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.resolve({ current: 'me', users: [] }), post: () => new Promise(() => {}), messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.MM.settings.users.init();
    await h.flush();
    adding.add.fire('click');
    adding.send('casey');
    adding.name.value = 'typed';
    adding.add.fire('click');
    adding.cancel.fire('click');
    adding.form.fire('keydown', { key: 'Escape' });
    h.drain();
    return { hidden: adding.fold.hidden, value: adding.name.value };
  },

  // A new user's row comes in only once the add form has folded away.
  async addUserOrder() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    const adding = userForm(h);
    const btnAdd = adding.add;
    let users = [[1, 'ann']];
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve({ current: 'ann', users: users.map(([id, username]) => ({ id, username, role: 'viewer' })) }),
      post: () => Promise.resolve({}),
      messageOf: () => 'x',
    };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.MM.settings.users.init();
    await h.flush();
    btnAdd.fire('click');
    users = [[1, 'ann'], [2, 'bob']];
    adding.send('bob');
    await h.flush();
    const rowsNow = () => names(userList, 'usr-row').length;
    await adding.drawn();
    const afterCreate = { rows: rowsNow(), open: !adding.fold.hidden };
    btnAdd.scrollCalls = [];
    btnAdd.scrollIntoView = function (o) { this.scrollCalls.push(o); };
    await adding.stood();
    const scrollWhileClosing = btnAdd.scrollCalls.length;
    const whileClosing = { rows: rowsNow(), shut: adding.fold.classList.contains('is-shut'), hidden: adding.fold.hidden };
    adding.fold.fire('transitionend', { propertyName: 'grid-template-rows' });
    await h.flush();
    return {
      scrollWhileClosing, scrollAfterClose: btnAdd.scrollCalls,
      afterCreate, whileClosing, afterClose: { rows: rowsNow(), hidden: adding.fold.hidden, submitDisabled: adding.submit.getAttribute('aria-disabled') === 'true' },
      // handing focus back to the button must not scroll the page to it
      refocus: { onButton: h.doc.activeElement === btnAdd, preventScroll: !!(btnAdd.lastFocusOpts && btnAdd.lastFocusOpts.preventScroll) },
    };
  },

  // A message about what was typed goes once the person types again.
  async clearOnInput() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js'); h.load('settings/integrations.js'); h.load('settings/newsletter.js');
    h.add('div', { id: 'user-list' });
    const adding = userForm(h);
    const { add: btnAdd, form, name } = adding;
    const msg = h.doc.getElementById('new-username-why');
    const panel = h.add('div', { id: 'newsletter-send-panel', hidden: true });
    const recipients = h.add('div', { id: 'newsletter-recipient-list' }, panel);
    const confirm = h.add('button', { id: 'btn-confirm-newsletter' }, panel);
    const status = h.add('span', { id: 'newsletter-send-status' }, panel);
    const btnSend = h.add('button', { id: 'btn-send-newsletter' });
    h.ctx.MM.api = { poll: (fn) => fn,
      get: (u) => Promise.resolve(u === '/api/users'
        ? { current: 'ann', users: [] }
        : people(['a@x'])),
      messageOf: () => 'x',
    };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.MM.settings.users.init();
    h.ctx.MM.settings.newsletter.init();
    await h.flush();
    btnAdd.fire('click');
    name.value = 'ab';
    form.fire('submit');
    const shown = msg.textContent;
    name.value = 'abc';
    name.fire('input');
    btnSend.fire('click');
    await h.flush();
    const box = recipients.querySelector('input');
    box.checked = false;
    confirm.fire('click');
    const nlShown = status.textContent;
    box.checked = true;
    box.fire('change');
    return { shown, afterInput: msg.textContent, nlShown, afterChange: status.textContent };
  },

  // The Profile pane's password message goes once any field is edited, but not while the form is sending.
  async accountClearOnInput() {
    const h = build();
    const root = plant(h, ['div', { 'data-you-group': 'profile' }]);
    const form = plant(h, ['form', { id: 'account-password-form' }, ...parts({ old: 'account-old-password', fresh: 'account-new-password', submit: 'account-submit-password', result: 'account-password-result' })], root);
    h.add('button', { id: 'account-password-live' }, root);
    h.add('span', {}, h.add('div', { id: 'account-password-sub' }, root));
    const $ = (id) => h.doc.getElementById(id);
    const submit = $('account-submit-password');
    h.ctx.MM.api = { poll: (fn) => fn, post: () => new Promise(() => {}), messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.MM.you = { shown: (group) => group === 'profile', guard: () => {} };
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('password-form.js'); h.load('account.js');
    form.fire('submit');
    const why = $('account-old-password-why');
    const shown = why.textContent;
    $('account-old-password').value = 'a';
    $('account-old-password').fire('input');
    const afterInput = why.textContent;
    // a send under way keeps its message
    $('account-new-password').value = GOOD;
    form.fire('submit');
    $('account-old-password').fire('input');
    const whileSending = { text: submit.textContent, disabled: submit.getAttribute('aria-disabled') === 'true' };
    return { shown, afterInput, whileSending };
  },

  // A newsletter send under way ignores its own toggle and Cancel.
  async newsletterBusy() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/integrations.js'); h.load('settings/newsletter.js');
    const panel = h.add('div', { id: 'newsletter-send-panel', hidden: true });
    h.add('div', { id: 'newsletter-recipient-list' }, panel);
    const confirm = h.add('button', { id: 'btn-confirm-newsletter' }, panel);
    const cancel = h.add('button', { id: 'btn-cancel-newsletter' }, panel);
    h.add('span', { id: 'newsletter-send-status' }, panel);
    const toggle = h.add('button', { id: 'btn-send-newsletter' });
    toggle.textContent = 'Send now';
    let finish;
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve(people(['a@x'])),
      post: () => new Promise((r) => { finish = r; }),
      messageOf: () => 'x',
    };
    Object.assign(h.ctx.UIFeedback, { confirm: () => Promise.resolve(true), success() {}, error() {}, toast() {} });
    h.ctx.MM.settings.newsletter.init();
    await h.flush();
    toggle.fire('click');
    await h.flush();
    confirm.fire('click');
    await h.flush();
    toggle.fire('click');
    cancel.fire('click');
    h.drain();
    const whileSending = { hidden: panel.hidden, toggle: toggle.textContent, disabled: confirm.disabled };
    finish({ sent_to: 1 });
    await h.flush();
    cancel.fire('click');
    return { whileSending, afterwards: { toggle: toggle.textContent } };
  },

  // Send now opens the panel and shuts it again; Cancel inside is the panel's one dismiss.
  async newsletterToggle() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/integrations.js'); h.load('settings/newsletter.js');
    const panel = h.add('div', { id: 'newsletter-send-panel', hidden: true });
    h.add('div', { id: 'newsletter-recipient-list' }, panel);
    h.add('button', { id: 'btn-confirm-newsletter' }, panel);
    h.add('button', { id: 'btn-cancel-newsletter' }, panel);
    h.add('span', { id: 'newsletter-send-status' }, panel);
    const toggle = h.add('button', { id: 'btn-send-newsletter' });
    toggle.textContent = 'Send now';
    h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.resolve(people(['a@x'])), messageOf: () => 'x' };
    h.ctx.MM.settings.newsletter.init();
    await h.flush();
    const said = () => [toggle.textContent, toggle.getAttribute('aria-expanded')];
    toggle.fire('click');
    await h.flush();
    const open = said();
    toggle.fire('click');
    h.drain();
    return { open, shut: said() };
  },

  // The newsletter goes out only once a dialog naming how many people get it is confirmed.
  async newsletterConfirm() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/integrations.js'); h.load('settings/newsletter.js');
    const toggle = h.add('button', { id: 'btn-send-newsletter' });
    const panel = h.add('div', { id: 'newsletter-send-panel', hidden: true });
    const list = h.add('div', { id: 'newsletter-recipient-list' }, panel);
    const confirm = h.add('button', { id: 'btn-confirm-newsletter' }, panel);
    h.add('span', { id: 'newsletter-send-status' }, panel);
    const titles = [];
    const sent = [];
    let answer;
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve(people(['a@x', 'b@x', 'c@x'])),
      post: (u, b) => { sent.push(b.recipients); return Promise.resolve({ sent_to: b.recipients.length }); },
      messageOf: () => 'x',
    };
    Object.assign(h.ctx.UIFeedback, { success() {}, error() {}, toast() {} });
    h.ctx.UIFeedback.confirm = (o) => { titles.push(o.title); return new Promise((r) => { answer = r; }); };
    h.ctx.MM.settings.newsletter.init();
    await h.flush();
    toggle.fire('click');
    await h.flush();
    confirm.fire('click'); confirm.fire('click');
    await h.flush();
    const out = { asked: titles.slice(), sentBefore: sent.length };
    answer(false);
    await h.flush();
    out.declined = { sent: sent.length, disabled: confirm.disabled };
    list.querySelectorAll('input').slice(1).forEach((b) => { b.checked = false; });
    confirm.fire('click');
    answer(true);
    await h.flush();
    out.one = titles[titles.length - 1];
    // a second press asks again instead of sending twice
    confirm.fire('click');
    await h.flush();
    return Object.assign(out, { sent, asks: titles.length });
  },

  // A send the server runs in the background is followed to its end, which a toast then tells.
  async newsletterFollows() {
    const run = async (statuses, started = { ok: true, status: 'started', send_id: 's1' }, lasts = []) => {
      const h = build();
      h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/integrations.js'); h.load('settings/newsletter.js');
        const toggle = h.add('button', { id: 'btn-send-newsletter' });
      const panel = h.add('div', { id: 'newsletter-send-panel', hidden: true });
      h.add('div', { id: 'newsletter-recipient-list' }, panel);
      const confirm = h.add('button', { id: 'btn-confirm-newsletter', textContent: 'Send weekly email' }, panel);
      const status = h.add('span', { id: 'newsletter-send-status' }, panel);
      const line = h.add('span', { id: 'newsletter-last' }, panel);
      const said = { ok: [], err: [] };
      const reads = [];
      h.ctx.MM.api = { poll: (fn) => fn,
        get: (u) => {
          if (u === '/api/subscribers') return Promise.resolve(people(['a@x']));
          if (u === '/api/newsletter/last') {
            const last = lasts.length ? lasts.shift() : null;
            return last instanceof Error ? Promise.reject(last) : Promise.resolve({ last });
          }
          reads.push(u);
          const next = statuses.shift();
          return next instanceof Error ? Promise.reject(next) : Promise.resolve(next);
        },
        post: () => (started instanceof Error ? Promise.reject(started) : Promise.resolve(started)),
        messageOf: (e, words) => words,
      };
      Object.assign(h.ctx.UIFeedback, {
        confirm: () => Promise.resolve(true),
        success: (m) => said.ok.push(m),
        error: (m) => said.err.push(m),
        toast: (m) => said.ok.push(m),
      });
      h.ctx.MM.reach = { DOUBT: 'no answer' };
      h.ctx.MM.settings.newsletter.init();
      await h.flush();
      toggle.fire('click');
      await h.flush();
      const before = line.textContent;
      confirm.fire('click');
      await h.flush();
      const sending = { disabled: confirm.disabled, told: said.ok.length + said.err.length };
      for (let i = 0; i < 12 && h.timers.length; i++) {
        h.timers.splice(0).forEach((t) => { if (t.ms !== 2400) t.fn(); });
        await h.flush();
      }
      return {
        sending, said, before, after: line.textContent, reads: reads.length, urls: reads, disabled: confirm.disabled,
        shown: [status.textContent, confirm.textContent].concat(said.ok, said.err).join(' | '),
      };
    };
    const now = () => ({ at: new Date().toISOString(), to: 2 });
    const old = { at: '2020-03-06T18:02:00', to: 1 };
    return {
      line: await run([{ status: 'done', result: { ok: true, sent_to: 2 } }], undefined, [old, now()]),
      // the server restarted half way; the line is not answered at once
      halfSent: await run([{ status: 'idle' }], undefined, [old, new Error('down'), now()]),
      unanswered: await run([], Object.assign(new Error('no answer'), { status: 0 }), [old, now()]),
      sent: await run([{ status: 'running' }, { status: 'done', result: { ok: true, sent_to: 2 } }]),
      partly: await run([{ status: 'done', result: { ok: true, sent_to: 1, failed: 2 } }]),
      failed: await run([{ status: 'done', result: { ok: false, error: 'send_failed', message: 'Mail refused' } }]),
      shapeless: await run([{ status: 'done', result: { ok: true } }]),
      lost: await run([{ status: 'idle' }, { status: 'idle' }, { status: 'idle' }]),
      named: await run(
        [{ status: 'running' }, { status: 'done', result: { ok: true, sent_to: 2 } }],
        { ok: true, status: 'started', send_id: 'a b' },
      ),
    };
  },

  // The send panel and the add form say whether they are open, and the panel gives its focus back.
  async panelToggles() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/integrations.js'); h.load('settings/newsletter.js'); h.load('settings/users.js');
    h.add('div', { id: 'user-list' });
    const main = h.add('main', { id: 'main' });
    const toggle = h.add('button', { id: 'btn-send-newsletter' });
    const panel = h.add('div', { id: 'newsletter-send-panel', hidden: true });
    h.add('div', { id: 'newsletter-recipient-list' }, panel);
    const confirm = h.add('button', { id: 'btn-confirm-newsletter' }, panel);
    const cancel = h.add('button', { id: 'btn-cancel-newsletter' }, panel);
    h.add('span', { id: 'newsletter-send-status' }, panel);
    const { add } = userForm(h);
    let finish;
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve({ current: 'ann', users: [], ...people(['a@x']) }),
      post: () => new Promise((r) => { finish = r; }),
      messageOf: () => 'x',
    };
    Object.assign(h.ctx.UIFeedback, { confirm: () => Promise.resolve(true), success() {}, error() {}, toast() {} });
    h.ctx.MM.settings.newsletter.init();
    h.ctx.MM.settings.users.init();
    await h.flush();
    const said = (b) => [b.getAttribute('aria-expanded'), b.getAttribute('aria-controls')];
    const out = { shut: [said(toggle), said(add)] };
    add.fire('click'); toggle.fire('click');
    await h.flush();
    out.open = [said(toggle), said(add)];
    add.fire('click');
    // a click that focuses no button, then the browser drops the focus of a disabled one
    main.focus();
    confirm.fire('click');
    await h.flush();
    out.taken = h.doc.activeElement === confirm;
    h.doc.activeElement = h.body;
    finish({ sent_to: 1 });
    await h.flush();
    out.sentFocus = h.doc.activeElement === confirm;
    confirm.fire('click');
    await h.flush();
    main.focus();
    finish({ sent_to: 1 });
    await h.flush();
    out.movedOn = h.doc.activeElement === main;
    cancel.fire('click');
    out.cancelFocus = h.doc.activeElement === toggle;
    h.drain();
    out.shutAgain = [said(toggle), said(add)];
    return out;
  },

  // Clicks that focus no button, as in Safari, on the newsletter's buttons.
  async newsletterWithoutFocus() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/integrations.js'); h.load('settings/newsletter.js');
    const main = h.add('main', { id: 'main' });
    const toggle = h.add('button', { id: 'btn-send-newsletter' });
    const panel = h.add('div', { id: 'newsletter-send-panel', hidden: true });
    h.add('div', { id: 'newsletter-recipient-list' }, panel);
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve(people(['a@x', 'b@x'])), messageOf: () => 'x',
    };
    h.ctx.MM.settings.newsletter.init();
    await h.flush();
    const click = async (b) => { main.focus(); b.fire('click'); const at = h.doc.activeElement; await h.flush(); return at === b; };
    return { open: await click(toggle), close: await click(toggle) };
  },

  // A field the server refuses is named by its label, in a plain sentence.
  async fieldError() {
    const h = build();
    h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    const status = h.add('span', { id: 'save-status' }, bar);
    const url = h.add('input', { id: 'base_url', type: 'text' });
    url.setAttribute('aria-label', 'Web address');
    h.add('input', { id: 'min_age_days', type: 'number' }).setAttribute('aria-label', 'Minimum age in days');
    h.ctx.MM.api = { poll: (fn) => fn,
      put: () => Promise.reject({ status: 422, data: { detail: [
        { loc: ['body', 'base_url'], msg: "Value error, URL scheme must be http or https, got ''" },
        { loc: ['body', 'grace_days'], msg: 'Value error, Grace period must be between 1 and 365 days' },
        { loc: ['body', 'min_age_days'], msg: 'Value error, Minimum age must be between 1 and 365 days' },
        { loc: ['body', 'mystery_key'], msg: 'Extra inputs are not permitted' },
      ] } }),
      messageOf: () => 'x',
    };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    save.fire('click');
    await h.flush();
    return { text: status.textContent };
  },

  // Each field a save is refused for is marked with its reason beside it, until it is edited.
  async refusedMarks() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    h.add('span', { id: 'save-status' }, bar);
    const urlRow = h.add('div', { className: 'setg-row' }, page);
    const url = h.add('input', { id: 'base_url', type: 'text' }, urlRow);
    url.setAttribute('aria-label', 'Web address');
    const ageRow = h.add('div', { className: 'setg-row' }, page);
    const box = h.add('div', { className: 'thresh-field' }, ageRow);
    const age = h.add('input', { id: 'min_age_days', type: 'number', value: '30' }, box);
    age.setAttribute('aria-label', 'Minimum age in days');
    h.add('span', { className: 'unit', textContent: 'days' }, box);
    const sent = [];
    h.ctx.MM.api = { poll: (fn) => fn,
      put: (u, b) => { sent.push(b); return Promise.reject({ status: 422, data: { detail: [
        { loc: ['body', 'base_url'], msg: 'Value error, URL must include a host' },
        { loc: ['body', 'min_age_days'], msg: 'Value error, Minimum age must be between 1 and 365 days' },
      ] } }); },
      messageOf: () => 'x',
    };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    const state = (el) => {
      const reason = h.doc.getElementById(el.id + '-refused');
      return {
        invalid: el.getAttribute('aria-invalid'),
        reason: reason ? reason.textContent : null,
        reasonClass: reason ? reason.className : null,
        describedBy: el.getAttribute('aria-describedby'),
      };
    };
    url.value = 'http://'; url.fire('input');
    age.value = '0'; age.fire('input');
    save.focus();
    save.fire('click');
    await h.flush();
    const out = {
      url: state(url),
      age: state(age),
      // the reason goes on a line of its own at the foot of the row, not between the field and its unit
      ageReasonEndsRow: ageRow.lastElementChild.id,
      focus: h.doc.activeElement && h.doc.activeElement.id,
    };
    url.value = 'http://plex'; url.fire('input');
    out.afterEdit = { url: state(url), age: state(age) };
    // a fresh save starts with no field marked
    h.ctx.MM.api.put = () => new Promise(() => {});
    save.fire('click');
    await h.flush();
    out.afterNextSave = state(age);
    return out;
  },

  // A number outside its min or max is refused before anything is sent.
  async rangeChecked() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    const status = h.add('span', { id: 'save-status' }, bar);
    const grace = h.add('input', { id: 'grace_days', type: 'number', value: '14' }, page);
    grace.setAttribute('aria-label', 'Grace period in days');
    grace.setAttribute('min', '1'); grace.setAttribute('max', '90');
    const sent = [];
    h.ctx.MM.api = { poll: (fn) => fn, put: (u, b) => { sent.push(b); return Promise.resolve({ status: 'saved' }); }, messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({ getPayload: () => ({ grace_days: Number(grace.value) }) });
    grace.value = '200'; grace.fire('input');
    save.fire('click');
    await h.flush();
    const out = {
      sentHigh: sent.length,
      status: status.textContent,
      invalid: grace.getAttribute('aria-invalid'),
      focus: h.doc.activeElement === grace,
    };
    grace.value = '0'; grace.fire('input');
    save.fire('click');
    await h.flush();
    out.sentLow = sent.length;
    grace.value = '90'; grace.fire('input');
    save.fire('click');
    await h.flush();
    out.sentInRange = sent.map((b) => b.grace_days);
    out.invalidAfter = grace.getAttribute('aria-invalid');
    return out;
  },

  // A 403 that is no password re-check says this account is no admin now.
  async noAdmin() {
    const said = [];
    for (const data of [{ error: 'forbidden' }, { detail: 'Forbidden' }, {
      detail: 'password_change_required', message: 'You must change your password before continuing.',
    }]) {
      const h = build();
      const page = h.add('div', { className: 'setg-pg' });
      const bar = h.add('div', { id: 'setg-savebar' });
      const save = h.add('button', { id: 'btn-save' }, bar);
      const status = h.add('span', { id: 'save-status' }, bar);
      const field = h.add('input', { id: 'base_url', type: 'text' }, page);
      h.ctx.MM.api = { poll: (fn) => fn, put: () => Promise.reject({ status: 403, data }), messageOf: () => 'x' };
      h.ctx.MM.reauth = { run: (f) => f() };
      h.load('settings/savebar.js');
      h.ctx.MM.settings.savebar.init({});
      field.value = 'http://x'; field.fire('input');
      save.fire('click');
      await h.flush();
      said.push(status.textContent);
    }
    return { said };
  },

  // An admin resets another user's password and sees the temporary one once, in their row.
  async userReset() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    const sent = [];
    const errors = [];
    const copied = [];
    const reauthWords = [];
    let confirmed = true;
    let answer = () => Promise.resolve({ ok: true, password: 'Abcd-Efgh-2345-Jkmn' });
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve({ current: 'ann', users: [
        { id: 1, username: 'ann', role: 'admin' },
        { id: 2, username: 'bob', role: 'viewer' },
      ] }),
      post: (u) => { sent.push(u); return answer(); },
      messageOf: (e, words) => (e && e.message) || words,
    };
    h.ctx.MM.reauth = { run: (f, words) => { reauthWords.push(words && words.what); return f(); } };
    h.ctx.UIFeedback.confirm = () => Promise.resolve(confirmed);
    h.ctx.UIFeedback.success = () => {};
    h.ctx.UIFeedback.error = (m) => errors.push(m);
    h.ctx.navigator = { clipboard: { writeText: (t) => { copied.push(t); return Promise.resolve(); } } };
    h.ctx.isSecureContext = true;
    h.ctx.MM.settings.users.init();
    await h.flush();
    const [own, row] = names(userList, 'usr-row');
    const btn = row.querySelector('[data-user-action="more"]');
    const panel = row.querySelector('.usr-temp');
    const input = panel.querySelector('input');
    const open = () => h.ctx.MM.settings.rows.isOpen(panel);
    const out = { ownHasButton: !!own.querySelector('[data-user-action="reset"]'), shutAtFirst: !open() };

    confirmed = false;
    choose(row, 'reset');
    await h.flush();
    out.notConfirmed = { sent: sent.length, open: open() };

    confirmed = true;
    choose(row, 'reset');
    await h.flush();
    out.shown = {
      sent: sent.slice(),
      open: open(),
      value: input.value,
      readOnly: input.readOnly,
      focused: h.doc.activeElement === input,
      asked: reauthWords[0],
    };
    panel.querySelector('.btn--primary').fire('click');
    await h.flush();
    out.copied = copied;
    panel.querySelector('.btn--ghost').fire('click');
    h.drain();
    out.done = { open: open(), value: input.value, focused: h.doc.activeElement === btn };

    answer = () => Promise.reject({ status: 429, message: 'Too many changes. Try again in 1 minute.' });
    choose(row, 'reset');
    await h.flush();
    out.refused = { open: open(), errors: errors.slice(), label: btn.getAttribute('aria-label'), busy: btn.getAttribute('aria-disabled') };
    return out;
  },

  // A role change updates its row where it stands.
  async roleInPlace() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve({ current: 'ann', users: [{ id: 2, username: 'bob', role: 'viewer' }] }),
      patch: () => Promise.resolve({}),
      messageOf: () => 'x',
    };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.UIFeedback.success = () => {};
    h.ctx.MM.settings.users.init();
    await h.flush();
    const row = userList.querySelector('.usr-row');
    const btn = row.querySelector('[data-user-action="role"]');
    btn.focus();
    pick(row, 'admin');
    await h.flush();
    return {
      sameRow: userList.querySelector('.usr-row') === row,
      text: btn.textContent,
      admin: btn.classList.contains('is-admin'),
      checked: btn.parentNode.querySelectorAll('[aria-checked="true"]').map((i) => i.dataset.userAction),
      focused: h.doc.activeElement === btn,
      busy: btn.getAttribute('aria-disabled'),
    };
  },

  // Enter on the pill and Enter again, just after a role change, sends nothing more.
  async roleTwice() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    const sent = [];
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve({ current: 'ann', users: [{ id: 2, username: 'bob', role: 'viewer' }] }),
      patch: (u, b) => { sent.push(b.role); return Promise.resolve({}); },
      messageOf: () => 'x',
    };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.UIFeedback.success = () => {};
    h.ctx.MM.settings.users.init();
    await h.flush();
    const row = userList.querySelector('.usr-row');
    const btn = row.querySelector('[data-user-action="role"]');
    btn.focus();
    pick(row, 'admin');
    await h.flush();
    // a button's Enter is a click, on what has the focus
    h.doc.activeElement.fire('click');
    const focusedOn = h.doc.activeElement.dataset.userAction;
    h.doc.activeElement.fire('click');
    await h.flush(); h.drain();
    return { sent, focusedOn, text: btn.textContent, focused: h.doc.activeElement === btn };
  },

  // The role and ⋯ menus answer the arrow keys, Home, End, Escape and Tab.
  async menuKeys() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.resolve({ current: 'ann', users: [{ id: 2, username: 'bob', role: 'viewer' }] }) };
    h.ctx.MM.settings.users.init();
    await h.flush();
    const row = userList.querySelector('.usr-row');
    const at = () => h.doc.activeElement.dataset.userAction;
    const press = (key) => {
      let taken = false;
      h.doc.activeElement.fire('keydown', { key, preventDefault: () => { taken = true; } });
      return taken;
    };
    const out = {};
    for (const action of ['role', 'more']) {
      const btn = row.querySelector('[data-user-action="' + action + '"]');
      const open = () => btn.getAttribute('aria-expanded');
      btn.focus();
      btn.fire('click');
      const steps = [['open', at()]];
      for (const key of ['ArrowDown', 'ArrowDown', 'ArrowDown', 'ArrowUp', 'ArrowUp', 'Home', 'End']) {
        press(key);
        steps.push([key, at()]);
      }
      const escTaken = press('Escape');
      h.drain();
      const escape = { taken: escTaken, open: open(), onButton: h.doc.activeElement === btn };
      btn.fire('click');
      const tabTaken = press('Tab');
      h.drain();
      const tab = { taken: tabTaken, open: open(), onButton: h.doc.activeElement === btn };
      // from the button, the arrows open the menu on its first or its last choice
      press('ArrowUp');
      const fromUp = at();
      press('Escape'); h.drain();
      out[action] = { steps, escape, tab, fromUp };
    }
    return out;
  },

  // Each row says whose address it is and which emails they get, read-only.
  async userChips() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    const mail = (w, r, u) => ({ notify_weekly: w, notify_ready: r, notify_updates: u });
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve({ current: 'ann', users: [
        { id: 1, username: 'ann', role: 'admin', email: 'a@x.example', ...mail(true, true, false) },
        { id: 2, username: 'bob', role: 'viewer', email: 'b@x.example', ...mail(false, false, true) },
        { id: 3, username: 'cy', role: 'viewer', email: 'c@x.example', ...mail(true, false, false) },
        { id: 4, username: 'di', role: 'viewer', email: 'd@x.example', ...mail(false, false, false) },
        { id: 5, username: 'ed', role: 'viewer', email: null, ...mail(true, true, true) },
      ] }),
    };
    h.ctx.MM.settings.users.init();
    await h.flush();
    return names(userList, 'usr-row').map((r) => [
      r.querySelector('.usr-sub').textContent,
      r.querySelector('.usr-chips').children.map((c) => c.textContent),
      (r.querySelector('[data-user-action="email"]') || { textContent: '' }).textContent,
    ]);
  },

  // An admin changes someone's email in a form that folds open in their row.
  async userEmail() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    const sent = [];
    const errors = [];
    let answer = () => Promise.resolve({ email: 'new@x.example' });
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve({ current: 'ann', users: [
        { id: 1, username: 'ann', role: 'admin', email: 'ann@x.example' },
        { id: 2, username: 'bob', role: 'viewer', email: 'old@x.example', created_at: '2026-01-02T12:00:00' },
      ] }),
      patch: (u, b) => { sent.push([u, b.email]); return answer(); },
      messageOf: (e) => e.message,
    };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.UIFeedback.success = () => {};
    h.ctx.UIFeedback.error = (m) => errors.push(m);
    h.ctx.MM.settings.users.init();
    await h.flush();
    const [own, row] = names(userList, 'usr-row');
    const btn = row.querySelector('[data-user-action="more"]');
    const form = row.querySelector('form');
    const input = form.querySelector('input');
    const msg = form.querySelector('.inline-form-msg');
    const save = form.querySelector('[type="submit"]');
    const open = () => h.ctx.MM.settings.rows.isOpen(form);
    const sub = () => row.querySelector('.usr-sub').textContent;
    const out = { ownHasButton: !!own.querySelector('[data-user-action="email"]'), shutAtFirst: !open() };
    choose(row, 'email');
    out.opened = { open: open(), value: input.value, focused: h.doc.activeElement === input };

    // refused: what was typed stays, with why
    answer = () => Promise.reject({ error: 'email_taken', message: 'Another user has this address.' });
    input.value = ' ann@x.example '; input.fire('input');
    form.fire('submit');
    await h.flush();
    out.refused = { open: open(), value: input.value, msg: msg.textContent, focused: h.doc.activeElement === input, sub: sub() };
    input.fire('input');
    out.clearedOnInput = msg.textContent;

    // turned away at the password: nothing is said
    answer = () => Promise.reject({ error: 'reauth_cancelled', message: 'Cancelled' });
    form.fire('submit');
    await h.flush();
    out.cancelled = { open: open(), msg: msg.textContent };

    // while it is sent, a second submit or the button does nothing
    let done;
    answer = () => new Promise((r) => { done = r; });
    const before = sent.length;
    form.fire('submit'); form.fire('submit'); choose(row, 'email');
    out.sending = { sent: sent.length - before, open: open(), busy: save.getAttribute('aria-disabled') };
    done({ email: 'new@x.example' });
    await h.flush(); h.drain();
    out.saved = { open: open(), sub: sub(), focused: h.doc.activeElement === btn, sent: sent[sent.length - 1], busy: save.getAttribute('aria-disabled') };

    // a cancelled edit is forgotten
    choose(row, 'email');
    out.again = input.value;
    input.value = 'typo'; form.querySelector('[type="button"]').fire('click'); h.drain();
    choose(row, 'email');
    out.forgotten = input.value;
    // an empty field is refused: an address can be changed, never removed
    answer = () => Promise.reject({ error: 'email_required', message: 'An email address can be changed but not removed.' });
    input.value = '';
    form.fire('submit');
    await h.flush(); h.drain();
    out.removed = { sub: sub(), sent: sent[sent.length - 1], msg: msg.textContent, open: open() };
    return out;
  },

  // A click on Save focuses no button there, and the password dialog gives focus back to what had it.
  async userEmailSavedWithoutFocus() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    const main = h.add('main', { id: 'main' });
    const dialog = h.add('input', { id: 'dialog' });
    const adding = userForm(h);
    const { add, submit } = adding;
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve({ current: 'ann', users: [{ id: 2, username: 'bob', role: 'viewer', email: '' }] }),
      patch: () => Promise.resolve({ email: 'new@x.example' }),
      post: () => Promise.resolve({}),
      messageOf: () => 'x',
    };
    h.ctx.MM.reauth = { run: (f) => {
      const opener = h.doc.activeElement;
      dialog.focus();
      return f().then((r) => { opener.focus(); return r; });
    } };
    h.ctx.UIFeedback.success = () => {};
    h.ctx.MM.settings.users.init();
    await h.flush();
    const row = names(userList, 'usr-row')[0];
    const btn = row.querySelector('[data-user-action="more"]');
    choose(row, 'email');
    main.focus();
    row.querySelector('form').fire('submit');
    await h.flush();
    const out = { email: h.doc.activeElement === btn };
    const role = row.querySelector('[data-user-action="role"]');
    h.ctx.MM.api.patch = () => Promise.resolve({});
    main.focus();
    pick(row, 'admin');
    await h.flush(); h.drain();
    out.role = h.doc.activeElement === role;
    h.ctx.UIFeedback.confirm = () => Promise.resolve(true);
    h.ctx.MM.api.delete = () => Promise.resolve({});
    main.focus();
    choose(row, 'delete');
    await h.flush(); h.drain();
    out.delete = h.doc.activeElement === add;
    add.fire('click');
    main.focus();
    adding.send('casey');
    await h.flush();
    out.addUser = h.doc.activeElement === submit;
    return out;
  },

  // A user's role or deletion is sent once, from a control that keeps the focus, and cancelling the password leaves it there.
  async rowActions() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.resolve({ current: 'ann', users: [{ id: 2, username: 'bob', role: 'viewer' }] }), messageOf: () => 'x' };
    let cancel;
    let runs = 0;
    h.ctx.MM.reauth = { run: () => { runs += 1; return new Promise((_, no) => { cancel = () => no({ error: 'reauth_cancelled' }); }); } };
    h.ctx.UIFeedback.confirm = () => Promise.resolve(true);
    h.ctx.MM.settings.users.init();
    await h.flush();
    const row = userList.querySelector('.usr-row');
    const out = {};

    const role = row.querySelector('[data-user-action="role"]');
    role.focus();
    pick(row, 'admin');
    await h.flush();
    const busy = role.getAttribute('aria-disabled');
    // while the first is being saved, the role neither opens nor sends another
    pick(row, 'viewer');
    await h.flush();
    const meanwhile = { text: role.textContent, open: role.getAttribute('aria-expanded') };
    cancel();
    await h.flush();
    out.role = { dropped: role.disabled, busy, runs, meanwhile, again: role.getAttribute('aria-disabled'), text: role.textContent, focused: h.doc.activeElement === role };

    const more = row.querySelector('[data-user-action="more"]');
    const idle = more.getAttribute('aria-label');
    runs = 0;
    more.focus();
    choose(row, 'delete');
    await h.flush();
    // the browser takes the focus from a disabled button
    const deleting = { dropped: more.disabled, busy: more.getAttribute('aria-disabled'), label: more.getAttribute('aria-label') };
    choose(row, 'delete');
    await h.flush();
    cancel();
    await h.flush();
    out.delete = Object.assign(deleting, { runs, again: more.getAttribute('aria-disabled'), idle: more.getAttribute('aria-label') === idle, focused: h.doc.activeElement === more });
    return out;
  },

  // A role change that is refused or cancelled puts the row back to the role the user has.
  async roleRefused() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    let answer;
    const errors = [];
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve({ current: 'ann', users: [{ id: 2, username: 'bob', role: 'viewer' }] }),
      patch: () => answer(),
      messageOf: () => 'Too many changes.',
    };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.UIFeedback.error = (m) => errors.push(m);
    h.ctx.MM.settings.users.init();
    await h.flush();
    const row = userList.querySelector('.usr-row');
    const role = row.querySelector('[data-user-action="role"]');
    const look = () => ({ text: role.textContent, admin: role.classList.contains('is-admin'), errors: errors.slice() });
    const out = {};
    for (const [name, refusal] of [['refused', { status: 429 }], ['cancelled', { error: 'reauth_cancelled' }]]) {
      let refuse;
      answer = () => new Promise((_, no) => { refuse = () => no(refusal); });
      pick(row, 'admin');
      await h.flush();
      const during = look();
      refuse();
      await h.flush();
      out[name] = { during, after: look() };
    }
    return out;
  },

  async makeAdmin() {
    const out = {};
    for (const [claudes, answer] of [[1, true], [1, false], [0, true]]) {
      const h = build();
      h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
      const userList = h.add('div', { id: 'user-list' });
      const sent = [];
      const asked = [];
      h.ctx.MM.api = { poll: (fn) => fn,
        get: () => Promise.resolve({ current: 'ann', users: [{ id: 2, username: 'bob', role: 'viewer', claudes }] }),
        patch: (u, b) => { sent.push([u, b]); return Promise.resolve({}); },
        messageOf: () => 'x',
      };
      h.ctx.MM.reauth = { run: (f) => f() };
      h.ctx.UIFeedback.confirm = (o) => { asked.push([o.title, o.body, o.confirmLabel]); return Promise.resolve(answer); };
      h.ctx.UIFeedback.success = () => {};
      h.ctx.MM.settings.users.init();
      await h.flush();
      const row = userList.querySelector('.usr-row');
      pick(row, 'admin');
      await h.flush();
      out[claudes + '-' + answer] = { asked, sent, pill: row.querySelector('[data-user-action="role"]').textContent };
    }
    return out;
  },

  // What is confirmed when a user is deleted.
  async deleteWords() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.resolve({ current: 'ann', users: [{ id: 2, username: 'bob', role: 'viewer' }] }) };
    let words = null;
    h.ctx.MM.reauth = { run: (f, w) => { words = w || null; return new Promise(() => {}); } };
    h.ctx.UIFeedback.confirm = () => Promise.resolve(true);
    h.ctx.MM.settings.users.init();
    await h.flush();
    choose(userList.querySelector('.usr-row'), 'delete');
    await h.flush();
    return words;
  },

  // A click that focuses no button, as in Safari, shuts a form of the Team list.
  async shutWithoutFocus() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    const userList = h.add('div', { id: 'user-list' });
    const main = h.add('main', { id: 'main' });
    const { add, cancel: addCancel } = userForm(h);
    h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.resolve({ current: 'ann', users: [{ id: 2, username: 'bob', role: 'viewer', email: '' }] }) };
    h.ctx.MM.settings.users.init();
    await h.flush();
    const row = names(userList, 'usr-row')[0];
    const more = row.querySelector('[data-user-action="more"]');
    const cancel = row.querySelector('form').querySelector('[type="button"]');
    const shut = (opener, by) => {
      opener.fire('click');
      main.focus();
      by.fire('click');
      h.drain();
      return h.doc.activeElement === opener;
    };
    const shutEmail = (by) => {
      choose(row, 'email');
      main.focus();
      by();
      h.drain();
      return h.doc.activeElement === more;
    };
    return {
      emailCancel: shutEmail(() => cancel.fire('click')),
      emailAgain: shutEmail(() => choose(row, 'email')),
      addCancel: shut(add, addCancel),
      addAgain: shut(add, add),
    };
  },

  // Escape shuts the e-mail fold of a Team row and gives the focus back to its button.
  async emailEscape() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/users.js');
    h.add('div', { id: 'user-list' });
    h.add('main', { id: 'main' });
    userForm(h);
    h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.resolve({ current: 'ann', users: [{ id: 2, username: 'bob', role: 'viewer', email: '' }] }) };
    h.ctx.MM.settings.users.init();
    await h.flush();
    const row = names(h.doc.getElementById('user-list'), 'usr-row')[0];
    const opener = row.querySelector('[data-user-action="more"]');
    const form = row.querySelector('form');
    choose(row, 'email');
    h.drain();
    const opened = String(h.ctx.MM.settings.rows.isOpen(form));
    form.fire('keydown', { key: 'a' });
    // The sheet round Settings takes an Escape nothing else has: one step back.
    let taken = false;
    form.fire('keydown', { key: 'Escape', preventDefault: () => { taken = true; } });
    h.drain();
    return { opened, expanded: opener.getAttribute('aria-expanded'), focused: h.doc.activeElement === opener, taken };
  },

  // How many libraries are said to be selected, by what Plex answers.
  async libraryCount() {
    const count = async (answer) => {
      const h = build();
      h.load('settings/rows.js'); h.load('settings/disk_thresholds.js');
      h.add('div', { id: 'plex-library-pills' });
      h.add('div', { id: 'disk-threshold-rows' });
      const el = h.add('span', { id: 'lib-pill-count' });
      h.ctx.MM.api = { poll: (fn) => fn, get: answer };
      h.ctx.MM.settings.diskThresholds.init({ selectedLibs: ['1', '2', '9'] });
      await h.flush();
      return el.textContent;
    };
    const libs = (...ids) => () => Promise.resolve({ libraries: ids.map((id) => ({ id, title: 'L' + id })) });
    return { unreachable: await count(() => Promise.reject({})), none: await count(libs()), oneGone: await count(libs(1, 2, 3)) };
  },

  // A ticked library Plex does not list is a pill that can be unticked; Plex unreachable, none is.
  async goneLibrary() {
    const open = async (answer) => {
      const h = build();
      h.load('settings/rows.js'); h.load('settings/disk_thresholds.js');
      const pills = h.add('div', { id: 'plex-library-pills' });
      h.add('div', { id: 'disk-threshold-rows' });
      h.ctx.MM.api = { poll: (fn) => fn, get: answer };
      const libs = h.ctx.MM.settings.diskThresholds;
      libs.init({ selectedLibs: ['1', '9'] });
      await h.flush();
      return { pills, libs };
    };
    const read = (pills) => pills.querySelectorAll('.lib-pill').map((p) => [p.textContent, p.getAttribute('aria-pressed')]);
    const down = await open(() => Promise.reject({}));
    const up = await open(() => Promise.resolve({ libraries: [{ id: 1, title: 'Films' }] }));
    const out = { down: read(down.pills), kept: down.libs.state().libs, up: read(up.pills) };
    up.pills.querySelector('[data-lib-id="9"]').fire('click');
    return Object.assign(out, { unticked: read(up.pills), sent: up.libs.state().libs });
  },

  // A test reads the saved settings, which its button says while its card holds other values.
  async testWhileUnsaved() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    const discard = h.add('button', { id: 'btn-discard' }, bar);
    const cards = ['Plex', 'TMDB'].map((name) => {
      const card = h.add('div', { className: 'intg-card' }, page);
      h.add('h3', {}, card)._text = name;
      const btn = h.add('button', { className: 'btn-test' }, card);
      btn.setAttribute('data-test-service', name.toLowerCase());
      btn.textContent = 'Test';
      return { btn, input: h.add('input', { id: name.toLowerCase() + '_url', value: 'a', type: 'text' }, card) };
    });
    const [plex, tmdb] = cards;
    const toasts = [];
    h.ctx.MM.api = { poll: (fn) => fn, put: () => Promise.resolve({ status: 'saved' }), post: () => Promise.resolve({}), messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.MM.dom = { focusStillIn: () => false };
    h.ctx.UIFeedback = { toast: (m) => toasts.push(m), confirm: () => Promise.resolve(true) };
    h.load('settings/savebar.js'); h.load('settings/integrations.js');
    h.ctx.MM.settings.savebar.init({});
    h.ctx.MM.settings.integrations.init();
    h.drain(); await h.flush();
    const labels = () => cards.map((c) => c.btn.textContent);
    const edit = (v) => { plex.input.value = v; plex.input.fire('input'); };
    const out = { clean: labels() };
    tmdb.btn.fire('click'); await h.flush(); h.drain();
    out.quiet = toasts.length;
    edit('b');
    out.edited = labels();
    // the field left for the button reports a change while the press is under way
    plex.btn.children = [];
    const pressed = plex.btn.appendChild(h.doc.createTextNode('Test saved'));
    plex.btn._text = '';
    plex.input.fire('change');
    out.textKept = plex.btn.contains(pressed);
    plex.btn.fire('click'); await h.flush();
    out.told = toasts.slice();
    h.drain();
    out.afterTest = labels();
    edit('a');
    out.putBack = labels();
    edit('b');
    save.fire('click'); await h.flush();
    out.saved = labels();
    h.drain();
    edit('c');
    discard.fire('click'); await h.flush();
    out.discarded = labels();
    return out;
  },

  // The retry after the password dialog sends what the first try did, not what was chosen meanwhile.
  async retryAfterPassword() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const pills = h.add('div', { id: 'plex-library-pills' }, page);
    h.add('div', { id: 'disk-threshold-rows' }, page);
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    const discard = h.add('button', { id: 'btn-discard' }, bar);
    const sent = [];
    h.ctx.MM.api = { poll: (fn) => fn,
      get: () => Promise.resolve({ libraries: [1, 2, 3].map((id) => ({ id, title: 'L' + id })) }),
      put: (u, b) => { sent.push(Array.from(b.plex_libraries)); bases.push(Array.from(b.plex_libraries_base || [])); return sent.length === 1 ? Promise.reject({ status: 403 }) : Promise.resolve({ status: 'saved' }); },
      messageOf: () => 'x',
    };
    const bases = [];
    let accept;
    const password = new Promise((r) => { accept = r; });
    h.ctx.MM.reauth = { run: (f) => f().catch(() => password.then(f)) };
    h.ctx.UIFeedback.confirm = () => Promise.resolve(true);
    ['rows', 'disk_thresholds', 'savebar', 'general'].forEach((f) => h.load('settings/' + f + '.js'));
    const m = h.ctx.MM.settings;
    m.diskThresholds.init({ selectedLibs: ['1'], diskThresholds: {} });
    m.savebar.init({ getPayload: m.general.collectSettings });
    await h.flush();
    const pill = (id) => pills.querySelector('[data-lib-id="' + id + '"]').fire('click');
    pill(2);
    save.fire('click');
    await h.flush();
    pill(3);
    accept();
    await h.flush();
    const unsaved = bar.classList.contains('on');
    discard.fire('click');
    await h.flush();
    return { sent, bases, unsaved, discarded: Array.from(m.diskThresholds.state().libs) };
  },

  // Two libraries on one folder ask the disk once, and a folder asked again later is asked again.
  async diskUsageAsks() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    h.add('div', { id: 'plex-library-pills' }, page);
    h.add('div', { id: 'disk-threshold-rows' }, page);
    const asked = [];
    h.ctx.MM.api = { poll: (fn) => fn, messageOf: () => 'x',
      get: (u) => {
        if (u.indexOf('/api/plex/libraries') === 0) return Promise.resolve({ libraries: [1, 2, 3].map((id) => ({ id, title: 'L' + id })) });
        asked.push(u);
        return Promise.resolve({ total_bytes: 10, free_bytes: 5 });
      } };
    h.load('settings/rows.js'); h.load('settings/disk_thresholds.js');
    h.ctx.MM.settings.diskThresholds.init({ selectedLibs: ['1', '2', '3'], diskThresholds: { 1: { path: '/tv' }, 2: { path: '/tv' }, 3: { path: '/movies' } } });
    await h.flush();
    return { asked: asked.slice().sort() };
  },

  // A library's folder outlives every redraw of the rows, and only what the person cleared is sent as cleared.
  async diskRows() {
    const libs = () => Promise.resolve({ libraries: [1, 2, 3].map((id) => ({ id, title: 'L' + id })) });
    const open = async (answer, thresholds) => {
      const h = build();
      const page = h.add('div', { className: 'setg-pg' });
      h.add('div', { id: 'plex-library-pills' }, page);
      const rows = h.add('div', { id: 'disk-threshold-rows' }, page);
      const bar = h.add('div', { id: 'setg-savebar' });
      const save = h.add('button', { id: 'btn-save' }, bar);
      const discard = h.add('button', { id: 'btn-discard' }, bar);
      h.add('span', { id: 'lib-pill-count' });
      const sent = [];
      let reply = () => Promise.resolve({ status: 'saved' });
      h.ctx.MM.api = { poll: (fn) => fn,
        get: (u) => (u === '/api/plex/libraries' ? answer() : Promise.reject({})),
        put: (u, b) => { sent.push(b.disk_thresholds === undefined ? null : JSON.parse(JSON.stringify(b.disk_thresholds))); return reply(); },
        messageOf: () => 'x',
      };
      h.ctx.MM.reauth = { run: (f) => f() };
      h.ctx.UIFeedback.confirm = () => Promise.resolve(true);
      ['rows', 'disk_thresholds', 'savebar', 'general'].forEach((f) => h.load('settings/' + f + '.js'));
      const m = h.ctx.MM.settings;
      m.diskThresholds.init({ selectedLibs: ['1'], diskThresholds: thresholds || {} });
      m.savebar.init({ getPayload: m.general.collectSettings });
      const field = (id, f) => rows.querySelector('[data-lib-id="' + id + '"]').querySelector('[data-field="' + f + '"]');
      return {
        h, sent, rows, reply: (f) => { reply = f; },
        type: (id, path) => { field(id, 'path').value = path; field(id, 'path').fire('input'); },
        shows: (id) => field(id, 'path').value,
        pill: (id) => h.doc.getElementById('plex-library-pills').querySelector('[data-lib-id="' + id + '"]').fire('click'),
        save: async () => { save.fire('click'); await h.flush(); h.drain(); return sent[sent.length - 1]; },
        discard: async () => { discard.fire('click'); await h.flush(); },
      };
    };
    const out = {};
    let p = await open(libs, { 3: { path: '/c', threshold: 70 } });
    await p.h.flush();
    p.type(1, '/a');
    out.firstSave = await p.save();
    p.pill(2);
    out.afterAnotherPill = p.shows(1);
    out.afterAnotherPillSave = await p.save();
    p.type(2, '/b');
    p.pill(3);
    out.typedBeforeSaving = p.shows(2);
    p.pill(2);
    p.pill(2);
    out.selectedAgain = p.shows(2);
    p.pill(1);
    out.deselectedSave = await p.save();
    p.pill(1);
    out.restored = p.shows(1);
    p.type(1, '');
    out.clearedSave = await p.save();
    // Discard goes back to what was last saved, a library that was typed over included
    p.type(2, '/typed');
    p.pill(1);
    await p.discard();
    out.discarded = [p.shows(1), p.shows(2)];
    out.discardedSave = await p.save();
    // a refused save loses nothing, and the next one sends it
    p.type(2, '/new');
    p.reply(() => Promise.reject({ status: 500, data: {} }));
    await p.save();
    p.pill(1);
    out.afterFailure = p.shows(2);
    p.reply(() => Promise.resolve({ status: 'saved' }));
    out.afterFailureSave = await p.save();

    // Plex's list arrives late, and what cannot be read is left alone
    let arrive;
    p = await open(() => new Promise((r) => { arrive = r; }), { 1: { path: '/a', threshold: 80 }, 2: 'odd' });
    out.beforeListSave = await p.save();
    arrive(await libs());
    await p.h.flush();
    out.late = p.shows(1);
    p.pill(2);
    out.unreadableSave = await p.save();

    // Plex cannot be reached
    p = await open(() => Promise.reject({}), { 1: { path: '/a', threshold: 80 } });
    await p.h.flush();
    out.unreachableSave = await p.save();
    return out;
  },

  // A changed folder goes alone: the number an older entry holds is not sent back.
  async keptThreshold() {
    const p = await openLibraries(plexLists(1), { selectedLibs: ['1'], diskThresholds: { 1: { path: '/a', threshold: 80 } } });
    p.type(1, '/new');
    return (await p.save()).disk_thresholds;
  },

  // Cleanup's rows and their words follow its switches, and a save sends only what was changed.
  async cleanupRows() {
    const open = () => {
      const h = build();
      const page = h.add('div', { className: 'setg-pg' });
      const bar = h.add('div', { id: 'setg-savebar' });
      const save = h.add('button', { id: 'btn-save' }, bar);
      const rows = {};
      const row = (key) => {
        rows[key] = h.add('div', {}, page);
        rows[key].setAttribute('data-row', key);
        return rows[key];
      };
      const fields = {};
      const input = (id, value, type, parent) => {
        fields[id] = h.add('input', { id, value, type }, parent);
        fields[id].setAttribute('min', id === 'keep_free_gb' ? '1' : '10');
        fields[id].setAttribute('max', id === 'keep_free_gb' ? '1000' : '10000');
        if (type === 'number') fields[id].setAttribute('data-say-range', 'range of ' + id);
      };
      const words = [];
      const toggle = (target, parent, on, off) => {
        const node = h.add('span', { className: 'tog on' }, parent);
        node.setAttribute('data-toggle', ''); node.setAttribute('data-target', target);
        node.setAttribute('aria-checked', 'true');
        if (off) { node.setAttribute('data-on-value', on); node.setAttribute('data-off-value', off); }
        input(target, on, 'hidden', parent);
        ['while', 'unless'].forEach((when) => {
          const said = h.add('span', { textContent: target + ' ' + when }, parent);
          said.setAttribute('data-' + when, target);
          if (when === 'unless') said.setAttribute('data-away', '');
          words.push(said);
        });
        return node;
      };
      const togs = { mode: toggle('eviction_mode', page, 'on', 'off') };
      input('keep_free_gb', '20', 'number', row('keep_free_gb'));
      togs.recoverable = toggle('evict_only_recoverable', row('evict_only_recoverable'), 'true');
      togs.limit = toggle('daily_limit_on', row('daily_limit_on'), 'true');
      input('daily_limit_gb', '250', 'number', row('daily_limit_gb'));
      const sent = [];
      h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.reject({}), put: (u, b) => { sent.push(JSON.parse(JSON.stringify(b))); return Promise.resolve({ status: 'saved' }); }, messageOf: () => 'x' };
      h.ctx.MM.reauth = { run: (f) => f() };
      ['settings/savebar.js', 'settings/general.js', 'core/dom.js', 'settings/overview.js', 'settings/toggles.js'].forEach((f) => h.load(f));
      h.ctx.innerHeight = 800; h.ctx.scrollY = 0;
      h.ctx.MM.settings.toggles.init();
      h.ctx.MM.settings.savebar.init({ getPayload: h.ctx.MM.settings.general.collectSettings });
      return {
        togs,
        edit: (id, v) => { fields[id].value = v; fields[id].fire('input'); },
        value: (id) => fields[id].value,
        reason: (id) => { const node = h.doc.getElementById(id + '-refused'); return node && node.textContent; },
        shown: () => Object.keys(rows).filter((k) => !rows[k].hidden),
        said: () => words.filter((w) => w.getAttribute('data-away') === null).map((w) => w.textContent),
        press: async () => { save.fire('click'); await h.flush(); h.drain(); return sent.length ? sent[sent.length - 1] : null; },
      };
    };
    const out = {};
    let p = open();
    p.togs.mode.fire('click');
    out.off = { shown: p.shown(), said: p.said(), values: ['keep_free_gb', 'evict_only_recoverable', 'daily_limit_on', 'daily_limit_gb'].map(p.value), sent: await p.press() };
    p.togs.mode.fire('click');
    out.back = p.shown();
    p = open();
    p.togs.limit.fire('click');
    out.noLimit = { shown: p.shown(), said: p.said(), value: p.value('daily_limit_gb'), sent: await p.press() };
    p = open();
    p.togs.recoverable.fire('click');
    out.anyCopy = { said: p.said(), sent: await p.press() };
    // Typed, then hidden: the number is kept and still saved, as it was changed.
    p = open();
    p.edit('keep_free_gb', '30');
    p.edit('daily_limit_gb', '400');
    p.togs.mode.fire('click');
    out.typed = await p.press();
    // A number that can't be saved stays on show, where its reason can be read.
    p = open();
    p.edit('keep_free_gb', '5000');
    p.togs.mode.fire('click');
    out.wrong = p.shown();
    p = open();
    p.edit('keep_free_gb', '5000');
    p.edit('daily_limit_gb', '5');
    await p.press();
    out.ranges = [p.reason('keep_free_gb'), p.reason('daily_limit_gb')];
    return out;
  },

  // The side list's line follows the eviction switch as it is turned, and when Discard puts it back.
  async sideLine() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const input = h.add('input', { id: 'eviction_mode', value: 'on', type: 'hidden' }, page);
    const tog = h.add('span', { className: 'tog on' }, page);
    tog.setAttribute('data-toggle', ''); tog.setAttribute('data-target', 'eviction_mode');
    tog.setAttribute('data-on-value', 'on'); tog.setAttribute('data-off-value', 'off');
    tog.setAttribute('aria-checked', 'true');
    const item = h.add('a', { className: 'stx-link' });
    item.setAttribute('data-sec', 'cleanup');
    const line = h.add('span', { className: 'stx-link__sub' }, item);
    h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.reject({}) };
    h.ctx.MM.settings = { savebar: { markDirty: () => {} } };
    h.load('core/dom.js'); h.load('settings/overview.js'); h.load('settings/toggles.js');
    h.ctx.MM.settings.overview.init({ boot: {} });
    h.ctx.MM.settings.toggles.init();
    const out = { start: line.textContent };
    tog.fire('click');
    out.turnedOff = line.textContent;
    input.value = 'on';
    h.ctx.MM.settings.toggles.sync();
    out.discarded = line.textContent;
    return out;
  },

  // The one line of Cleanup's strip, for each state of the disks.
  async cleanupLines() {
    const G = 1 << 30;
    const least = Number(process.argv[3]);
    const disk = (n, over) => Object.assign({ key: 'd' + n, path: 'Disk ' + n, readable: true, state: 'ok', free_bytes: 45 * G, keep_free_bytes: 20 * G }, over);
    const draw = async ({ disks, notices, on = true, off = false, readable = true }) => {
      const h = build();
      ['set-now-bar', 'set-now-key', 'set-now-words'].forEach((id) => h.add('div', { id }));
      const box = h.add('div', { id: 'set-now' });
      if (off) box.setAttribute('data-downloads', 'off');
      const page = h.add('div', { className: 'setg-pg' });
      h.add('input', { id: 'eviction_mode', value: on ? 'on' : 'off', type: 'hidden' }, page);
      const tog = h.add('span', { className: on ? 'tog on' : 'tog' }, page);
      tog.setAttribute('data-toggle', ''); tog.setAttribute('data-target', 'eviction_mode');
      tog.setAttribute('data-on-value', 'on'); tog.setAttribute('data-off-value', 'off');
      tog.setAttribute('aria-checked', String(on));
      const storage = {
        configured: true, readable, would_be: false, total_bytes: 1000 * G, free_bytes: 45 * G,
        reclaimable_bytes: 300 * G, available_bytes: 325 * G, stays_bytes: 655 * G, disks: disks || [disk(1)],
        kinds: {},
      };
      h.ctx.MM.api = { poll: (fn) => fn, get: () => Promise.resolve({ mode: 'on', storage, notices: notices || [] }) };
      h.ctx.MM.settings = { savebar: { markDirty: () => {} } };
      h.load('core/dom.js'); h.load('settings/overview.js'); h.load('settings/toggles.js');
      h.ctx.MM.settings.overview.init({ boot: {} });
      h.ctx.MM.settings.toggles.init();
      await h.flush();
      const look = () => {
        const words = h.doc.getElementById('set-now-words');
        const open = words.children[0];
        return { line: words.textContent, opens: (open && open.getAttribute('data-space-open')) || null, idle: box.classList.contains('is-idle'), bar: !h.doc.getElementById('set-now-bar').hidden };
      };
      return { first: look(), turn: () => { tog.fire('click'); return look(); } };
    };
    const state = async (s) => (await draw(s)).first;
    const switched = await draw({ disks: [disk(2, { state: 'waiting' })] });
    return {
      well: await state({}),
      short: await state({ disks: [disk(1), disk(2, { state: 'waiting' })] }),
      two: await state({ disks: [disk(1, { state: 'stopped' }), disk(2, { state: 'waiting' })] }),
      // today's limit used up, with and without a download that needs more than is left of it
      limitIdle: await state({ disks: [disk(2, { state: 'limit' })], notices: [{ kind: 'limit', disk: 'd2', need_bytes: null }] }),
      limitWaits: await state({ disks: [disk(2, { state: 'limit' })], notices: [{ kind: 'limit', disk: 'd2', need_bytes: G }] }),
      // eviction off notes no wait: the disk under its reserve is the short one
      offShort: await state({ on: false, disks: [disk(2, { free_bytes: least - 1 })] }),
      // eviction off: short only where a download waits, or under what downloads always leave
      offWell: await state({ on: false, disks: [disk(2, { free_bytes: 5 * G })] }),
      offWaits: await state({ on: false, disks: [disk(2, { state: 'stopped' })], notices: [{ kind: 'stopped', disk: 'd2', waiting: ['A film'] }] }),
      offStopped: await state({ on: false, disks: [disk(2, { state: 'stopped' })], notices: [{ kind: 'stopped', disk: 'd2', waiting: [] }] }),
      offAtLeast: await state({ on: false, disks: [disk(2, { free_bytes: least })] }),
      downloadsOff: await state({ off: true, disks: [disk(2, { state: 'waiting' })] }),
      unread: await state({ off: true, disks: [disk(1, { state: 'waiting' }), disk(2, { readable: false })] }),
      none: await state({ readable: false, disks: [disk(2, { readable: false })] }),
      turnedOff: switched.turn(),
      turnedOn: switched.turn(),
    };
  },

  // Each library card says which libraries share its disk, from how the disks read.
  async sharedDisks() {
    const reading = (total, free) => Promise.resolve({ total_bytes: total, free_bytes: free, used_bytes: total - free, usage_pct: 50 });
    const usage = (path) => {
      if (path === '/gone') return Promise.reject({ error: 'not_found' });
      // /c is as big as the others but a very different amount is free: another disk
      return path === '/c' ? reading(1000, 100) : reading(1000, path === '/b' ? 500.4 : 500);
    };
    const p = await openLibraries(plexLists(1, 2, 3, 4), {
      selectedLibs: ['1', '2', '3', '4'], usage,
      diskThresholds: { 1: { path: '/a' }, 2: { path: '/b' }, 3: { path: '/c' } },
    });
    await p.h.flush();
    const note = (id) => p.card(id).querySelector('[data-role="note"]').textContent;
    const out = { notes: [1, 2, 3, 4].map(note) };
    p.type(1, '/gone');
    p.input(1, 'path').fire('blur');
    await p.h.flush();
    out.gone = note(1);
    out.afterGone = note(2);
    return out;
  },
  // A folder Plex does not keep the library in, or one mediaman may not delete in, is warned of.
  async folderWarnings() {
    const asked = [];
    // Under /srv mediaman may delete; /lnk is under a delete folder it refuses to use.
    const state = (f) => (f.indexOf('/srv') === 0 ? 'yes' : f.indexOf('/lnk') === 0 ? 'unusable' : 'no');
    const usage = (path, files) => {
      asked.push([path].concat(files));
      if (path === '/gone') return Promise.reject({ error: 'not_found' });
      if (files.length > 16) return Promise.reject({ error: 'too_many_folders' });
      const deletable = {};
      (files.length ? files : [path]).forEach((f) => { deletable[f] = state(f); });
      return Promise.resolve({ total_bytes: 1000, free_bytes: 500, used_bytes: 500, usage_pct: 50, deletable });
    };
    let films = ['/srv/films', '/srv/more films'];
    const libs = () => Promise.resolve({ libraries: [
      { id: '1', title: 'Anime', folders: ['/srv/media/anime/'] },
      { id: '2', title: 'Films', folders: films },
      { id: '3', title: 'Music' },
      { id: '4', title: 'Shows', folders: ['/srv/tv'] },
      { id: '5', title: 'Many', folders: Array.from({ length: 17 }, (_, i) => '/srv/many/' + i) },
    ] });
    const p = await openLibraries(libs, {
      selectedLibs: ['1', '2', '3', '4', '5'], usage,
      diskThresholds: { 1: { path: '/srv/media/anime' }, 2: { path: '/srv' }, 3: { path: '/srv/music' }, 4: { path: '/' }, 5: { path: '/srv/many' } },
    });
    await p.h.flush();
    const line = (id, role) => p.card(id).querySelector('[data-role="' + role + '"]');
    const warn = (id) => {
      const plex = line(id, 'warn'), del = line(id, 'warn-delete');
      const described = (p.input(id, 'path').getAttribute('aria-describedby') || '').split(' ');
      return { plex: plex.textContent, del: del.textContent, hidden: !!plex.hidden,
        described: described.includes(plex.id) && described.includes(del.id), status: del.getAttribute('role') };
    };
    const blur = async (id, path) => { p.type(id, path); p.input(id, 'path').fire('blur'); await p.h.flush(); };
    const out = { matching: warn(1), parent: warn(2), plexSaysNothing: warn(3), aboveTheRoot: warn(4) };
    out.askedAboveTheRoot = asked.filter((a) => a[0] === '/');
    const many = p.card(5);
    out.many = { sent: asked.filter((a) => a[0] === '/srv/many').map((a) => a.length - 1),
      note: many.querySelector('[data-role="note"]').classList.contains('is-bad'),
      pct: many.querySelector('[data-role="pct"]').textContent };
    p.type(1, '/media/anime');
    out.typed = warn(1);
    await blur(1, '/media/anime');
    out.read = warn(1);
    p.type(1, '/srv/media/anime/old');
    out.inside = warn(1).plex;
    out.spelled = ['/srv/media/./anime//', '/srv/x/../media/anime', '/srv//media/anime'].map((f) => { p.type(1, f); return warn(1).plex; });
    await blur(1, '/lnk/anime');
    out.unusable = warn(1).del;
    await blur(1, '/gone');
    out.missing = warn(1);
    p.type(1, '');
    out.empty = warn(1);
    films = ['/data/films'];
    await p.h.ctx.MM.settings.diskThresholds.loadLibraries();
    await p.h.flush();
    out.reloaded = warn(2).plex;
    return out;
  },

  // A library Plex keeps at a path of its own: its folder is judged by where mediaman has it.
  async folderPlexNamesItsOwnWay() {
    const asked = [];
    const usage = (path, files) => { asked.push(files); return Promise.resolve({ total_bytes: 1000, free_bytes: 500, used_bytes: 500, usage_pct: 50, deletable: {} }); };
    const p = await openLibraries(() => Promise.resolve({ libraries: [
      { id: '1', title: 'Films', folders: ['/Volumes/one/films'], folders_here: ['/media/films'] },
      { id: '2', title: 'Shows', folders: ['/Volumes/one/shows', '/Volumes/two/more'], folders_here: ['/media/shows', '/Volumes/two/more'] },
      { id: '3', title: 'Anime', folders: ['/Volumes/one/anime'], folders_here: ['/Volumes/one/anime'] },
    ] }), {
      selectedLibs: ['1', '2', '3'], usage,
      diskThresholds: { 1: { path: '/media/films' }, 2: { path: '/media/shows' }, 3: { path: '/media/anime' } },
    });
    await p.h.flush();
    const warn = (id) => p.card(id).querySelector('[data-role="warn"]').textContent;
    const out = { placed: warn(1), judged: asked[0], partly: warn(2), notPlaced: warn(3) };
    p.type(1, '/media/movies');
    out.anotherFolder = warn(1);
    const lost = { id: '1', title: 'Films', folders: ['/lib/films'], folders_here: ['/lib/films'], lost: true };
    const card = async (lib, path, refuse) => {
      const q = await openLibraries(() => Promise.resolve({ libraries: [lib] }), {
        selectedLibs: ['1'], diskThresholds: { 1: { path } },
        usage: () => (refuse ? Promise.reject({ error: refuse }) : usage(path, [])),
      });
      await q.h.flush();
      return q.card(1).querySelector('[data-role="warn"]').textContent;
    };
    out.lost = await card(Object.assign({ found_in: null }, lost), '/lib');
    out.foundElsewhere = await card(Object.assign({ found_in: '/media/films' }, lost), '/lib/films');
    out.typedAsPlexs = [];
    for (const refuse of ['not_found', 'not_allowed']) out.typedAsPlexs.push(await card(Object.assign({}, lost, { lost: undefined }), '/lib/films', refuse));
    return out;
  },

  // What is stored may be no object of libraries at all, and the page still edits and saves.
  async strayThresholds() {
    const out = {};
    for (const stray of ['odd', 5, true]) {
      const p = await openLibraries(plexLists(1), { selectedLibs: ['1'], diskThresholds: stray });
      p.type(1, '/a');
      p.edit('b');
      out[String(stray)] = await p.save();
    }
    return out;
  },

  // What is typed while a save is under way outlives the rows being drawn again for a pill.
  async pillDuringSave() {
    const p = await openLibraries(plexLists(1, 2), { selectedLibs: ['1'], diskThresholds: {} });
    let answer;
    p.reply = () => new Promise((r) => { answer = r; });
    p.edit('b');
    p.press();
    p.type(1, '/a', '80');
    p.pill(2);
    const shown = p.shows(1);
    answer({ status: 'saved' });
    await p.h.flush();
    const unsaved = p.on();
    p.reply = () => Promise.resolve({ status: 'saved' });
    return { shown, unsaved, next: await p.save() };
  },

  // Thresholds stored as no object: a refused save is shown, and the next one stores the folder.
  async mendThresholds() {
    const p = await openLibraries(plexLists(1), { selectedLibs: ['1'], diskThresholds: 'odd' });
    p.reply = () => Promise.reject({ status: 409, data: { error: 'x', message: 'why it was refused' } });
    p.type(1, '/a', '80');
    await p.save();
    const refused = { on: p.on(), says: p.status.textContent };
    p.reply = () => Promise.resolve({ status: 'saved' });
    return { refused, sent: await p.save(), on: p.on() };
  },

  // A path whose disk the server cannot read: the field is marked with the server's words, until edited.
  async unreadDiskPath() {
    const p = await openLibraries(plexLists(1), { selectedLibs: ['1'], diskThresholds: {} });
    const text = 'Couldn\u2019t read the disk at /gone. Check the path.';
    p.reply = () => Promise.reject({ status: 422, data: { error: 'disk_path_unreadable', message: text,
      detail: [{ loc: ['body', 'dt-path-1'], msg: 'disk could not be read', text }] } });
    p.type(1, '/gone', '80');
    await p.save();
    const path = p.input(1, 'path');
    const reason = () => { const r = p.h.doc.getElementById('dt-path-1-refused'); return r ? r.textContent : null; };
    const out = { says: p.status.textContent, invalid: path.getAttribute('aria-invalid'), reason: reason() };
    p.type(1, '/media', '80');
    out.afterEdit = { invalid: path.getAttribute('aria-invalid'), reason: reason() };
    return out;
  },

  // The server lays a save over what another page has stored since; this page then shows and keeps that too.
  async mergedReply() {
    const p = await openLibraries(plexLists(1, 2, 3, 4), {
      selectedLibs: ['1', '2'],
      diskThresholds: { 1: { path: '/a', threshold: 80 }, 2: { path: '/b', threshold: 70 } },
    });
    const stored = {
      status: 'saved', plex_libraries: ['1', '3'],
      disk_thresholds: { 1: { path: '/a', threshold: 60 }, 2: { path: '/b', threshold: 70 }, 3: { path: '/c', threshold: 50 } },
    };
    // nothing touched meanwhile
    p.pill(2);
    p.reply = () => Promise.resolve(stored);
    await p.save();
    const look = () => ({ pills: p.pills(), rows: [1, 2, 3, 4].map(p.shows), on: p.on() });
    const out = { quiet: look() };
    // the caret is in a field, a pill is clicked and another typed over while the next save is under way
    let answer;
    p.reply = () => new Promise((r) => { answer = r; });
    p.edit('b');
    p.press();
    const card = p.card(1);
    const path = p.input(1, 'path');
    path.focus();
    p.pill(4);
    p.type(1, '/typed ', '60');
    answer(Object.assign({}, stored, {
      plex_libraries: ['1', '2'],
      disk_thresholds: { 1: { path: '/a', threshold: 40 }, 2: { path: '/b', threshold: 70 } },
    }));
    await p.h.flush();
    out.busy = look();
    out.sameCard = p.card(1) === card && p.h.doc.activeElement === path;
    p.reply = () => Promise.resolve({ status: 'saved' });
    out.next = await p.save();
    p.pill(4);
    p.type(2, '/b ', '70');
    await p.discard();
    out.discarded = [p.pills(), p.shows(2)];
    return out;
  },

  // A save that failed may have been stored all the same, so what it sent stays unsaved until one is answered.
  async unanswered() {
    const out = { on: {} };
    const open = () => openLibraries(plexLists(1), { selectedLibs: ['1'], diskThresholds: {} });
    const failing = async (p, status) => { p.reply = () => Promise.reject({ status, data: {} }); await p.save(); p.reply = () => Promise.resolve({ status: 'saved' }); };
    for (const status of [undefined, 0, 503, 422]) {
      const p = await open();
      p.edit('b');
      await failing(p, status);
      p.edit('a');
      out.on[String(status)] = [p.on(), p.h.ctx.MM.settings.savebar.isEdited(p.field)];
    }
    const p = await open();
    p.stored = () => Promise.resolve({ base_url: 'b', plex_libraries: ['1'] });
    p.edit('b');
    await failing(p, 0);
    p.edit('a');
    out.says = [p.status.textContent, p.bar.classList.contains('is-partial')];
    // a refusal settles nothing
    await failing(p, 429);
    p.edit('a');
    out.refused = p.on();
    out.next = await p.save();
    out.answered = p.on();
    p.edit('c');
    p.edit('a');
    out.forgotten = p.on();
    return out;
  },

  // A save pressed after one with no answer: what each put-back or kept edit does, by what the server has.
  async undo() {
    const limit = (path) => ({ path, threshold: 80 });
    const start = async (opts, lost) => {
      const p = await openLibraries(plexLists(1, 2, 3, 4), Object.assign({ selectedLibs: ['4'], diskThresholds: {} }, opts));
      const set = (server) => { p.stored = () => Promise.resolve(Object.assign({ plex_libraries: ['4'], disk_thresholds: {} }, server)); };
      const lose = async () => { p.reply = () => Promise.reject({ status: 0 }); await p.save(); p.reply = () => Promise.resolve({ status: 'saved' }); p.sent.length = 0; };
      const look = () => ({ sent: p.sent.slice(), pills: p.pills().sort(), limit: p.shows(1), days: [p.days.keep_free_gb.value], url: p.field.value, told: p.told(), on: p.on() });
      lost(p);
      await lose();
      return Object.assign(p, { set, lose, look });
    };
    const run = async (opts, lost, back, server) => {
      const p = await start(opts, lost);
      back(p);
      p.set(server);
      await p.save();
      return p.look();
    };
    const day = (v) => (p) => p.day(v);
    const each = (...acts) => (p) => acts.forEach((f) => f(p));
    const pill = (id) => (p) => p.pill(id);
    const type = (path) => (p) => p.type(1, path);
    const out = {};

    // another page has set it since
    const one = { selectedLibs: ['1'] };
    out.otherLibrary = await run({ selectedLibs: ['3', '4'] }, pill(3), pill(3), {});
    out.otherPath = await run(one, type('/a'), type(''), { plex_libraries: ['1'], disk_thresholds: { 1: limit('/b') } });
    out.otherHigher = await run(Object.assign({ diskThresholds: { 1: limit('/a') } }, one), type('/c'), each(type('/a'), (p) => p.edit('b')), { plex_libraries: ['1'], disk_thresholds: { 1: limit('/d') } });
    out.otherDays = await run({}, day('30'), day('14'), { keep_free_gb: 3 });
    // also to a value that evicts more than the one put back
    out.otherLowerDays = await run({}, day('30'), day('14'), { keep_free_gb: 40 });
    out.otherAddress = await run({}, (p) => p.edit('b'), (p) => p.edit('a'), { base_url: 'c' });

    // the save never arrived
    const all = each(day('20'), (p) => p.edit('b'), pill(3), type('/b'));
    const back = each(day('14'), (p) => p.edit('a'), pill(3), type('/a'));
    const opts = { selectedLibs: ['1'], diskThresholds: { 1: limit('/a') } };
    out.notStored = await run(opts, all, back, { keep_free_gb: 14, base_url: 'a', plex_libraries: ['1'], disk_thresholds: { 1: limit('/a') } });

    // it did, and the undo lets no more be evicted
    out.undone = await run(opts, each(day('30'), (p) => p.edit('b'), pill(3), type('/b')), back, { keep_free_gb: 30, base_url: 'b', plex_libraries: ['1', '3', '4'], disk_thresholds: { 1: limit('/b') } });

    // it did, and the undo would let more be evicted
    const lower = each(day('5'), pill(3));
    const higher = each(day('14'), pill(3));
    out.lessRoom = await run({ selectedLibs: ['1', '3'], diskThresholds: { 1: limit('/a') } }, lower, higher, { keep_free_gb: 5, plex_libraries: ['1'], disk_thresholds: { 1: limit('/a') } });
    // a folder given back to a library lets its disk be evicted from again
    out.refolder = await run(opts, type(''), type('/a'), { plex_libraries: ['1'], disk_thresholds: { 1: limit('') } });

    // not put back: an ordinary edit, whatever the server has
    out.kept = await run(opts, all, () => {}, { keep_free_gb: 30, base_url: 'c', plex_libraries: ['1', '4'], disk_thresholds: { 1: limit('/c') } });

    // what the person changes of what was shown is an ordinary edit again
    let p = await start({ selectedLibs: ['3', '4'] }, pill(3));
    p.pill(3); p.set({});
    await p.save();
    p.pill(3);
    out.chosenAgain = await p.save();

    // and so is one to the value there was before, also after the rest was refused
    p = await start({}, day('30'));
    p.day('14'); p.edit('b'); p.set({ keep_free_gb: 40 });
    p.reply = () => Promise.reject({ status: 422, data: {} });
    await p.save();
    p.day('14'); p.edit('a');
    p.reply = () => Promise.resolve({ status: 'saved' });
    out.oldValueChosen = await p.save();

    // the server's value, in the form its field holds it
    out.held = await (async () => {
      const time = { set value(v) { this.v = v === '9:00' ? '' : v; }, get value() { return this.v; } };
      p = await start({}, (q) => {
        Object.defineProperty(q.field, 'value', Object.getOwnPropertyDescriptor(time, 'value'));
        q.edit('b');
      });
      p.edit('a'); p.set({ base_url: '9:00' });
      await p.save();
      return p.look();
    })();

    // an undo that is lost too is no less an undo
    p = await start({}, day('30'));
    p.day('14'); p.set({ keep_free_gb: 30 });
    await p.lose();
    p.set({ keep_free_gb: 40 });
    await p.save();
    out.undoLost = p.look();

    // the server cannot be asked
    p = await start({}, day('30'));
    p.day('14');
    p.stored = () => Promise.reject({ status: 0 });
    await p.save();
    out.unknown = Object.assign(p.look(), { error: p.bar.classList.contains('is-error'), says: p.status.textContent });

    // what is typed while it is asked waits for the next save
    p = await start(one, day('30'));
    let tell;
    p.day('14'); p.edit('b');
    p.stored = () => new Promise((r) => { tell = r; });
    p.press();
    p.type(1, '/mid '); p.edit('typing');
    tell({ keep_free_gb: 40, plex_libraries: ['1', '2'], disk_thresholds: {} });
    await p.h.flush();
    out.meanwhile = p.look();
    return out;
  },

  // Discard after a save that failed goes back to what the server has.
  async discardUnanswered() {
    const server = { base_url: 'a', plex_libraries: ['1'], disk_thresholds: {} };
    const open = async () => {
      const p = await openLibraries(plexLists(1, 2), { selectedLibs: ['1'], diskThresholds: {} });
      p.reply = () => Promise.reject({ status: 0 });
      p.edit('b');
      p.pill(2);
      p.type(1, '/a');
      await p.save();
      p.look = () => ({ on: p.on(), field: p.field.value, pills: p.pills(), limit: p.shows(1), toasts: p.toasts.length, puts: p.sent.length });
      return p;
    };
    const out = {};
    let p = await open();
    p.stored = () => Promise.resolve(server);
    await p.discard();
    out.notStored = p.look();
    p = await open();
    p.stored = () => Promise.resolve({ base_url: 'b', plex_libraries: ['1', '2'], disk_thresholds: { 1: { path: '/a', threshold: 80 } } });
    p.edit('typed');
    await p.discard();
    out.stored = p.look();
    out.told = p.toasts[0];
    p.edit('x'); p.edit('b');
    out.forgotten = p.on();
    p.edit('a');
    out.after = [p.on(), await p.save()];
    p = await open();
    await p.discard();
    out.unknown = p.look();
    out.error = p.bar.classList.contains('is-error');
    return out;
  },

  // The server tells no secret, so whether one was stored is said to be unknown.
  async unansweredSecret() {
    const open = async () => {
      const p = await openLibraries(plexLists(1), { selectedLibs: ['1'], diskThresholds: {} });
      p.stored = () => Promise.resolve({ plex_token: '****', plex_libraries: ['1'] });
      const token = p.page.querySelector('#plex_token');
      const type = (v) => { token.value = v; token.fire('input'); };
      p.reply = () => Promise.reject({ status: 0 });
      type('new');
      await p.save();
      p.reply = () => Promise.resolve({ status: 'saved' });
      return Object.assign(p, { token, type });
    };
    const out = {};
    let p = await open();
    p.type('****');
    const puts = p.sent.length;
    await p.save();
    out.putBack = [p.toasts.concat(p.said), p.sent.length - puts];
    p = await open();
    out.savedAgain = [(await p.save()), p.told()];
    p = await open();
    await p.discard();
    out.discarded = [p.token.value, p.toasts];
    p = await open();
    p.stored = () => Promise.resolve({});
    await p.discard();
    out.gone = [p.token.value, p.toasts.length];
    return out;
  },

  // What the bar says from a save's answer until it has gone.
  async savedWords() {
    const p = await openLibraries(plexLists(1), { selectedLibs: ['1'], diskThresholds: {} });
    p.edit('b');
    const out = { before: p.says().msg };
    p.press();
    await p.h.flush();
    out.saved = p.says();
    out.discardDisabled = p.discardBtn.disabled;
    p.edit('c');
    out.edited = p.says();
    p.press();
    await p.h.flush();
    p.h.drain();
    out.gone = [p.on(), p.says().msg, p.discardBtn.disabled];
    return out;
  },

  // A save whose undo was not sent: what the bar says of it.
  async keptWords() {
    const start = async () => {
      const p = await openLibraries(plexLists(1), { selectedLibs: ['1'], diskThresholds: {} });
      p.day('3');
      p.reply = () => Promise.reject({ status: 0 });
      await p.save();
      p.day('14');
      p.stored = () => Promise.resolve({ keep_free_gb: 30, plex_libraries: ['1'], disk_thresholds: {} });
      p.reply = () => Promise.resolve({ status: 'saved' });
      return p;
    };
    const out = {};
    let p = await start();
    p.press();
    await p.h.flush();
    out.kept = Object.assign(p.says(), { on: p.on(), told: p.toasts.length });
    p.h.drain();
    out.gone = [p.on(), p.bar.classList.contains('is-partial')];
    // beside an edit made while the save was under way
    p = await start();
    let answer;
    p.edit('b');
    p.reply = () => new Promise((r) => { answer = () => r({ status: 'saved' }); });
    p.press();
    await p.h.flush();
    p.edit('c');
    answer();
    await p.h.flush();
    out.edited = p.says().status;
    out.still = p.on();
    out.beside = p.toasts.length;
    p.edit('b');
    out.undone = { on: p.on(), status: p.says().status, told: p.toasts.slice() };
    // an edit made before the bar has gone
    p = await start();
    p.saveBtn.focus();
    p.saveBtn.fire('click', { detail: 0 });
    await p.h.flush();
    out.focusAtAnswer = p.h.doc.activeElement === p.days.keep_free_gb;
    p.edit('b');
    out.early = { on: p.on(), status: p.says().status, told: p.toasts.slice() };
    p.edit('c');
    out.earlyOnce = p.toasts.length;
    // the bar's going moves no focus, wherever that is by then, and is not said again
    p = await start();
    p.saveBtn.fire('click', { detail: 0 });
    await p.h.flush();
    p.h.doc.activeElement = p.h.body;
    p.h.timers.shift().fn();
    out.hidden = { on: p.on(), focus: p.h.doc.activeElement === p.h.body };
    p.edit('b');
    out.hidden.told = p.toasts.length;
    // and one that then fails
    p = await start();
    p.edit('b');
    p.reply = () => Promise.reject({ status: 422, data: {} });
    p.press();
    await p.h.flush();
    out.failed = { status: p.says().status, told: p.toasts };
    return out;
  },

  // An emptied secret field: nothing is removed until the person says so.
  async clearSecret() {
    const open = async (ok) => {
      const p = await openLibraries(plexLists(1), { selectedLibs: ['1'], diskThresholds: {} });
      const token = p.page.querySelector('#plex_token');
      token.setAttribute('aria-label', 'Plex Token');
      p.asked = [];
      p.bodies = [];
      const dialog = p.h.add('button', {});
      // as the real one, it gives the focus back to what had it, if that can take it
      p.h.ctx.UIFeedback.confirm = (o) => {
        p.asked.push(o.title);
        p.bodies.push(o.body);
        p.atAsk = { button: p.saveBtn.textContent, sent: p.sent.length };
        const opener = p.h.doc.activeElement;
        const gone = !opener || opener.disabled;
        dialog.focus();
        return Promise.resolve().then(() => { if (!gone) opener.focus(); return ok; });
      };
      const type = (v) => { token.value = v; token.fire('input'); };
      return Object.assign(p, { token, empty: type });
    };
    const out = {};
    let p = await open(true);
    p.empty('');
    await p.save();
    out.removed = { asked: p.asked, atAsk: p.atAsk, sent: p.sent.slice(), field: p.token.value, on: p.on() };
    // gone from what the page takes as saved too
    p.edit('b');
    await p.save();
    out.after = p.sent[1];
    p = await open(false);
    p.empty('');
    p.saveBtn.focus();
    p.saveBtn.fire('click', { detail: 0 });
    await p.h.flush();
    out.kept = { asked: p.asked.length, sent: p.sent.length, field: p.token.value, on: p.on(), disabled: p.saveBtn.disabled, focus: p.h.doc.activeElement === p.token };
    // the rest stays to be saved
    p = await open(false);
    p.edit('b');
    p.empty('');
    await p.save();
    out.keptRest = { sent: p.sent.slice(), field: p.token.value, url: p.field.value, on: p.on(), disabled: p.saveBtn.disabled };
    out.then = await p.save();
    // spaces are no secret
    p = await open(true);
    p.empty('   ');
    await p.save();
    out.spaces = { asked: p.asked.length, sent: p.sent.slice(), on: p.on() };
    // one typed and saved here, and then emptied
    p = await open(true);
    p.empty('new');
    await p.save();
    p.empty('');
    await p.save();
    out.typed = { asked: p.asked.length, sent: p.sent.slice() };
    // a removal whose answer was lost cannot be put back
    p = await open(true);
    p.empty('');
    p.reply = () => Promise.reject({ status: 0 });
    await p.save();
    p.reply = () => Promise.resolve({ status: 'saved' });
    p.stored = () => Promise.resolve({ plex_libraries: ['1'] });
    p.empty('****');
    p.sent.length = 0;
    await p.save();
    out.lost = { sent: p.sent.slice(), field: p.token.value, told: p.told() };

    // several in one save
    p = await open(true);
    const key = p.h.add('input', { id: 'omdb_api_key', value: '****', type: 'password' }, p.page);
    key.setAttribute('aria-label', 'OMDB API Key');
    p.h.add('button', { className: 'inp-reveal' }, p.page).setAttribute('data-reveal-target', 'omdb_api_key');
    key.value = 'mine'; key.fire('input');
    await p.save();
    key.value = ''; key.fire('input');
    p.empty('');
    await p.save();
    out.several = p.bodies[0];

    // nothing in the bar answers while the removal is being sent
    p = await open(true);
    let answer;
    p.reply = () => new Promise((r) => { answer = () => r({ status: 'saved' }); });
    p.empty('');
    p.press();
    await p.h.flush();
    out.removing = { sent: p.sent.length, save: p.saveBtn.disabled, discard: p.discardBtn.disabled, label: p.saveBtn.textContent };
    p.edit('typed');
    out.removing.labelAfterEdit = p.saveBtn.textContent;
    answer();
    await p.h.flush();

    // 'Keep it' once the server has shown that a lost removal was not stored
    const lose = async (...values) => {
      const q = await open(false);
      let ok = true;
      const ask = q.h.ctx.UIFeedback.confirm;
      q.h.ctx.UIFeedback.confirm = (o) => ask(o).then(() => ok);
      q.reply = () => Promise.reject({ status: 0 });
      q.stored = () => Promise.resolve({ plex_token: '****', plex_libraries: ['1'], disk_thresholds: {} });
      for (const v of values) { q.empty(v); await q.save(); }
      ok = false;
      q.sent.length = 0;
      await q.save();
      return { field: q.token.value, on: q.on(), sent: q.sent.length };
    };
    out.keptAfterLost = await lose('');
    out.keptAfterLostReplacement = await lose('new', '');
    return out;
  },

  // A secret field that holds the mask, or an edit made inside it.
  async secretMask() {
    const open = async (opts) => {
      const p = await openLibraries(plexLists(1), Object.assign({ selectedLibs: ['1'], diskThresholds: {} }, opts));
      const token = p.page.querySelector('#plex_token');
      token.setAttribute('aria-label', 'Plex Token');
      const type = (v) => { token.value = v; token.fire('input'); };
      return Object.assign(p, { token, type });
    };
    const out = { sent: {} };
    let p;
    for (const typed of ['***', '*****', '****x', ' ****x', 'x****']) {
      p = await open();
      p.type(typed);
      await p.save();
      out.sent[typed] = { sent: p.sent.slice(), field: p.token.value, on: p.on(), says: p.toasts.join() };
    }
    p = await open();
    p.edit('b');
    p.type('****x');
    await p.save();
    out.rest = { sent: p.sent.slice(), field: p.token.value, on: p.on(), says: p.toasts.join() };
    out.none = {};
    for (const typed of ['***', '****', 'x****']) {
      p = await open({ noSecret: true });
      p.type(typed);
      await p.save();
      out.none[typed] = { sent: p.sent.slice(), field: p.token.value, says: p.toasts.join() };
    }
    p = await open();
    p.type('a*b*');
    await p.save();
    out.real = p.sent.slice();
    return out;
  },

  // A saved secret's field as the server renders it (argv[3]): Saved, Replace, Show, Cancel and
  // Remove, and what a save sends of it. `typed` is what the input itself holds.
  async secretField() {
    const spec = JSON.parse(process.argv[3]);
    const open = () => openLibraries(plexLists(1), { selectedLibs: ['1'], diskThresholds: {}, secret: spec });
    const parts = (p) => {
      const q = (sel) => p.page.querySelector(sel);
      const token = q('#plex_token');
      return {
        token, replace: q('.inp-replace'), cancel: q('.inp-cancel'), remove: q('.inp-remove'), reveal: q('.inp-reveal'), undo: q('.inp-undo'),
        state: () => ({
          value: token.value, typed: token._value, type: token.type, on: p.on(),
          saved: q('.inp-secret').classList.contains('is-saved'),
          replacing: q('.inp-secret').classList.contains('is-replacing'),
        }),
        type: (v) => { token._value = v; token.fire('input'); },
        // What the stylesheet draws from: Show beside what is typed, the removed state, the placeholder.
        look: () => ({
          typing: q('.inp-secret').classList.contains('is-typed'),
          removed: q('.inp-secret').classList.contains('is-removed'),
          placeholder: token.getAttribute('placeholder'),
        }),
      };
    };
    const out = {};
    let p = await open();
    let f = parts(p);
    out.loaded = f.state();
    f.replace.fire('click');
    out.replacing = Object.assign(f.state(), { focused: p.h.doc.activeElement === f.token });
    f.type('new-secret');
    f.reveal.fire('click');
    out.shown = f.state();
    f.cancel.fire('click');
    out.cancelled = Object.assign(f.state(), { focused: p.h.doc.activeElement === f.replace });
    p.edit('b');
    await p.save();
    out.untouched = p.sent.slice();

    p = await open();
    f = parts(p);
    f.replace.fire('click');
    await p.save();
    out.emptyReplace = { sent: p.sent.slice(), state: f.state() };
    f.type('fresh');
    await p.save();
    out.replaced = { sent: p.sent.slice(), state: f.state() };

    p = await open();
    f = parts(p);
    f.replace.fire('click');
    f.type('fresh');
    await p.discard();
    out.discarded = f.state();

    p = await open();
    f = parts(p);
    f.remove.fire('click');
    out.removing = Object.assign(f.state(), f.look(), { focused: p.h.doc.activeElement === f.undo });
    await p.save();
    out.removed = { sent: p.sent.slice(), state: f.state(), look: f.look() };

    p = await open();
    f = parts(p);
    f.remove.fire('click');
    f.undo.fire('click');
    out.undone = Object.assign(f.state(), f.look(), { focused: p.h.doc.activeElement === f.replace });

    p = await open();
    f = parts(p);
    f.replace.fire('click');
    out.showing = { empty: f.look().typing };
    f.type('abc');
    f.reveal.fire('click');
    out.showing.typed = f.look().typing;
    f.type('');
    out.showing.cleared = { typing: f.look().typing, type: f.token.type };

    // A browser's autofill writes the input itself, past any script's setter.
    p = await open();
    f = parts(p);
    f.type('autofilled');
    out.autofilled = f.state();
    return out;
  },

  // A finished save tells the newsletter panel, so its note is read again.
  async savedTellsNewsletter() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    h.add('button', { id: 'btn-discard' }, bar);
    const field = h.add('input', { id: 'base_url', value: 'v', type: 'text' }, page);
    h.ctx.MM.api = { poll: (fn) => fn, put: () => Promise.resolve({ status: 'saved' }), post: () => Promise.resolve({}), get: () => Promise.resolve({}), messageOf: (e, words) => words };
    h.ctx.MM.reauth = { run: (fn) => fn() };
    h.ctx.MM.dom = { focusStillIn: () => false };
    h.ctx.UIFeedback = { toast() {}, confirm: () => Promise.resolve(true) };
    ['savebar', 'general'].forEach((n) => h.load('settings/' + n + '.js'));
    const m = h.ctx.MM.settings;
    let told = 0;
    m.newsletter = { settingsSaved: () => { told += 1; } };
    m.savebar.init({ getPayload: m.general.collectSettings });
    h.drain(); await h.flush();
    field.value = 'w'; field.fire('input');
    save.fire('click');
    await h.flush(); h.drain(); await h.flush();
    return { told };
  },

  // Which services are checked again after a save, and what their pills end up saying.
  async recheck() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    const discard = h.add('button', { id: 'btn-discard' }, bar);
    const f = {};
    ['plex_url', 'plex_token', 'omdb_api_key', 'tmdb_read_token', 'base_url'].forEach((id) => { f[id] = h.add('input', { id, value: 'v', type: 'text' }, page); });
    const pills = {};
    ['plex', 'omdb', 'tmdb'].forEach((s) => {
      pills[s] = h.add('span', { className: 'conn' }, page);
      pills[s].setAttribute('data-conn', s);
      h.add('span', {}, pills[s]).setAttribute('data-conn-label', '');
    });
    const btn = h.add('button', {}, page);
    btn.setAttribute('data-test-service', 'plex');
    let checks = [];
    let check = () => Promise.resolve({});
    let put = () => Promise.resolve({ status: 'saved' });
    h.ctx.MM.api = { poll: (fn) => fn,
      post: (u) => { checks.push(u.split('/').pop()); return check(); },
      put: () => put(),
      get: () => Promise.resolve({}),
      messageOf: (e, words) => words,
    };
    h.ctx.MM.reauth = { run: (fn) => fn() };
    h.ctx.MM.dom = { focusStillIn: () => false };
    h.ctx.UIFeedback = { toast() {}, confirm: () => Promise.resolve(true) };
    ['savebar', 'general', 'integrations'].forEach((n) => h.load('settings/' + n + '.js'));
    const m = h.ctx.MM.settings;
    m.savebar.init({ getPayload: m.general.collectSettings });
    m.integrations.init();
    h.drain(); await h.flush();
    const edit = (id, v) => { f[id].value = v; f[id].fire('input'); };
    const saveNow = async () => { checks = []; save.fire('click'); await h.flush(); h.drain(); await h.flush(); return checks.slice(); };
    const look = (s) => [pills[s].className.split(' ').pop(), pills[s].textContent];
    const out = { atLoad: checks };

    checks = [];
    btn.fire('click');
    await h.flush(); h.drain();
    out.pressed = checks;
    check = () => Promise.reject({ status: 502 });
    edit('omdb_api_key', 'wrong');
    edit('tmdb_read_token', 'other');
    out.written = [await saveNow(), look('plex'), look('omdb'), look('tmdb')];
    check = () => Promise.resolve({});
    edit('base_url', 'q');
    out.elsewhere = await saveNow();
    edit('omdb_api_key', '');
    out.emptied = [await saveNow(), look('omdb')];

    // a check of what was stored before answers after the new one
    const answers = [];
    check = () => new Promise((res, rej) => answers.push({ res, rej }));
    btn.fire('click');
    edit('plex_url', 'new');
    await saveNow();
    answers[1].res({});
    await h.flush();
    answers[0].rej({ status: 502 });
    await h.flush();
    out.late = [answers.length, look('plex'), btn.textContent];
    h.drain();

    // a save with no answer may have changed them; nothing is asked until that is known
    check = () => Promise.resolve({});
    put = () => Promise.reject({ status: 0 });
    edit('plex_url', 'lost');
    out.lost = [await saveNow()];
    put = () => Promise.resolve({ status: 'saved' });
    out.lost.push(await saveNow());
    put = () => Promise.reject({ status: 0 });
    edit('plex_url', 'again');
    await saveNow();
    checks = [];
    discard.fire('click');
    await h.flush(); h.drain(); await h.flush();
    out.discarded = checks;
    put = () => Promise.reject({ status: 422, data: {} });
    edit('plex_url', 'bad');
    out.refused = await saveNow();

    // a lost save that landed, then one that is refused, then nothing of it is kept
    const landed = async (undo) => {
      const was = f.plex_url.value === 'p1' ? 'p2' : 'p1';
      put = () => Promise.reject({ status: 0 });
      edit('plex_url', was);
      await saveNow();
      h.ctx.MM.api.get = () => Promise.resolve({ plex_url: was });
      put = () => Promise.reject({ status: 422, data: {} });
      edit('base_url', 'refused');
      await saveNow();
      checks = [];
      await undo();
      await h.flush(); h.drain(); await h.flush();
      return checks;
    };
    out.refusedThenDiscarded = await landed(() => discard.fire('click'));
    const base = f.base_url.value;
    out.refusedThenUndone = await landed(() => edit('base_url', base));

    // two checks of one service set up before either is made
    put = () => Promise.resolve({ status: 'saved' });
    checks = [];
    for (const v of ['t1', 't2']) { edit('plex_token', v); save.fire('click'); await h.flush(); }
    h.drain(); await h.flush();
    out.twice = checks;
    return out;
  },

  // What each form brings into view: itself once it has unfolded, then its status.
  async revealed() {
    const out = {};
    const start = async (calm) => {
      const h = build();
      if (calm) h.ctx.matchMedia = () => ({ matches: true });
      const page = {};
      const add = (tag, id, parent, more) => { page[id] = h.add(tag, Object.assign({ id }, more), parent); return page[id]; };
      add('input', 'elsewhere'); add('div', 'user-list');
      const adding = userForm(h);
      ['add', 'form', 'name', 'submit', 'pw'].forEach((k) => { page[adding[k].id] = adding[k]; });
      adding.pw.value = adding.pw.defaultValue = GOOD;
      add('button', 'btn-send-newsletter');
      const panel = add('div', 'newsletter-send-panel', null, { hidden: true });
      add('div', 'newsletter-recipient-list', panel); add('button', 'btn-confirm-newsletter', panel); add('span', 'newsletter-send-status', panel);
      const p = { h, page, answer: () => Promise.reject({ message: 'no', status: 400 }), subscribers: () => Promise.resolve(people(['a@x'])) };
      h.ctx.MM.api = { poll: (fn) => fn,
        get: (u) => (u === '/api/users' ? Promise.resolve({ current: 'ann', users: [{ id: 2, username: 'bob', role: 'viewer' }] }) : p.subscribers()),
        patch: () => p.answer(), post: () => p.answer(), messageOf: (e) => e.message,
      };
      h.ctx.MM.reauth = { run: (f) => f() };
      Object.assign(h.ctx.UIFeedback, { confirm: () => Promise.resolve(true), success: () => {}, error: () => {} });
      ['settings/rows.js', 'settings/users.js', 'settings/integrations.js', 'settings/newsletter.js'].forEach((f) => h.load(f));
      h.ctx.MM.settings.users.init(); h.ctx.MM.settings.newsletter.init();
      await h.flush();
      p.taken = () => h.doc.revealed.splice(0);
      p.open = (btn) => { btn.focus(); btn.fire('click'); };
      return p;
    };
    const step = async (p, act) => { act(); await p.h.flush(); return p.taken(); };

    for (const calm of [false, true]) {
      const p = await start(calm);
      const row = p.page['user-list'].children[0];
      const form = row.querySelector('form');
      const key = calm ? 'calm' : 'email';
      row.querySelector('[data-user-action="more"]').focus();
      choose(row, 'email');
      const unfolding = p.taken();
      p.h.drain();
      out[key] = { unfolding, open: p.taken(), refused: await step(p, () => form.fire('submit')) };
    }

    let p = await start();
    const $ = p.page;
    p.open($['btn-add-user']); p.h.drain();
    out.add = { open: p.taken(), tooShort: await step(p, () => $['add-user-form'].fire('submit')) };
    $['new-username'].value = 'casey';
    out.add.refused = await step(p, () => $['add-user-form'].fire('submit'));
    out.add.focus = $['new-username'].lastFocusOpts;

    // an answer that comes late, for a reader there, one who went to another field and one who scrolled on
    for (const [name, away] of [
      ['there', () => {}], ['around', (q) => { q.h.doc.activeElement = q.h.body; }], ['elsewhere', (q) => q.page.elsewhere.focus()],
      ['above', (q, id) => { q.page[id].place = { top: -300, bottom: -282 }; }],
      ['underTheBottomBar', (q, id) => { q.page[id].place = { top: 780, bottom: 798 }; }],
    ]) {
      let give;
      const late = () => new Promise((r) => { give = r; });
      const q = await start();
      q.open(q.page['btn-add-user']); q.h.drain();
      q.page['new-username'].value = 'casey';
      q.answer = late;
      q.page['add-user-form'].fire('submit');
      q.taken();
      away(q, 'btn-submit-add-user');
      give({});
      await q.h.flush();
      const created = q.taken().length;

      const n = await start();
      n.open(n.page['btn-send-newsletter']); await n.h.flush(); n.h.drain();
      const opened = n.taken();
      n.answer = late;
      const sent = [await step(n, () => { n.page['btn-confirm-newsletter'].focus(); n.page['btn-confirm-newsletter'].fire('click'); })];
      away(n, 'newsletter-send-status');
      give({ sent_to: 1, failed: 2 });
      await n.h.flush();
      sent.push(n.taken());

      // the list of recipients, which makes the panel taller
      const m = await start();
      m.subscribers = late;
      m.open(m.page['btn-send-newsletter']); m.h.drain();
      m.taken();
      away(m, 'newsletter-send-panel');
      give(people(['a@x']));
      await m.h.flush();
      out[name] = { created, sent: sent[1].length, listed: m.taken().length };
      if (name !== 'there') continue;
      out.newsletter = { opened, sending: sent[0] };
      n.page['newsletter-recipient-list'].querySelector('input').checked = false;
      out.newsletter.none = await step(n, () => n.page['btn-confirm-newsletter'].fire('click'));
    }
    return out;
  },

  // A throttled service is not counted as not connected.
  async rail() {
    const h = build();
    h.load('settings/integrations.js');
    const item = h.add('a', { className: 'stx-link' });
    item.setAttribute('data-sec', 'integrations');
    const pill = (svc) => { const p = h.add('span', { className: 'conn' }); p.setAttribute('data-conn', svc); return p; };
    pill('plex'); pill('tmdb');
    h.ctx.MM.api = { poll: (fn) => fn, post: (u) => Promise.reject(u.includes('/plex') ? { status: 429 } : { status: 502, error: 'x' }), messageOf: () => 'Connection failed' };
    ['plex_url', 'plex_token', 'tmdb_read_token'].forEach((id) => h.add('input', { id, value: 'v' }));
    h.ctx.MM.settings.integrations.init();
    h.timers.forEach((t) => t.fn());
    await h.flush();
    const badge = item.querySelector('.stx-badge');
    return { plex: h.doc.querySelector('[data-conn="plex"]').className, badge: badge ? badge.textContent : null };
  },

  // The list's Integrations line once the checks have answered: Plex down, or Plex up, and OMDb not set up.
  async listLine() {
    const out = {};
    for (const plex of ['down', 'up']) {
      const h = build();
      h.load('settings/integrations.js');
      const item = h.add('a', { className: 'stx-link' });
      item.setAttribute('data-sec', 'integrations');
      const line = h.add('span', { className: 'stx-link__sub', textContent: 'Plex, email, AI' }, item);
      ['plex', 'tmdb', 'omdb'].forEach((svc) => h.add('span', { className: 'conn untested' }).setAttribute('data-conn', svc));
      h.ctx.MM.api = { poll: (fn) => fn, post: (u) => (plex === 'down' && u.includes('/plex') ? Promise.reject({ status: 502 }) : Promise.resolve({})), messageOf: () => 'x' };
      ['plex_url', 'plex_token', 'tmdb_read_token'].forEach((id) => h.add('input', { id, value: 'v' }));
      h.add('input', { id: 'omdb_api_key', value: '' });
      h.ctx.MM.settings.integrations.init();
      h.timers.forEach((t) => t.fn());
      await h.flush();
      out[plex] = { text: line.textContent, bad: line.classList.contains('is-bad') };
    }
    return out;
  },

  // The page opens with how each service last answered, tests what is due one after another, and
  // tests again, while it is looked at, what failed.
  async keptThenTested() {
    const h = build();
    let now = 1e9;
    h.ctx.Date = { now: () => now };
    h.load('settings/integrations.js');
    const services = ['ai', 'omdb', 'tmdb', 'plex'];
    const pills = {};
    services.forEach((svc) => { pills[svc] = h.add('span', { className: 'conn' }); pills[svc].setAttribute('data-conn', svc); });
    ['openai_api_key', 'omdb_api_key', 'tmdb_read_token', 'plex_url', 'plex_token'].forEach((id) => h.add('input', { id, value: 'v' }));
    h.add('div', { id: 'ov-status' }).setAttribute('data-answers', JSON.stringify({
      openai: { ok: false, error: 'timeout', message: 'Slow.', days: 0, due: true },
      omdb: { ok: true, days: 0, due: false },
      tmdb: { ok: true, days: 2, due: true },
    }));
    const posts = [];
    h.ctx.MM.api = { poll: (fn) => fn, messageOf: (e, w) => w,
      post: (u) => new Promise((ok, no) => { posts.push({ service: /test\/(\w+)\?auto=1/.exec(u)[1], ok: () => ok({}), no: () => no({ error: 'timeout' }) }); }) };
    const titles = () => Object.fromEntries(services.map((svc) => [svc, pills[svc].getAttribute('title')]));
    const asked = () => posts.map((p) => p.service);
    h.ctx.MM.settings.integrations.init();
    const out = { first: titles() };
    h.drain();
    out.one = asked();
    for (const how of ['ok', 'ok', 'no']) { posts[posts.length - 1][how](); await h.flush(); }
    out.order = asked();
    out.then = titles();
    const next = h.timers.pop();
    now += next.ms;
    h.doc.hidden = true;
    next.fn();
    out.unseen = posts.length;
    h.doc.hidden = false;
    h.doc.dispatchEvent({ type: 'visibilitychange' });
    h.drain();
    out.again = asked().slice(3);
    posts[3].ok();
    await h.flush();
    out.healed = titles().ai;
    out.left = h.timers.length;
    return out;
  },

  // Plex's libraries and the disks are read once their section is on show, however it is come to.
  async librariesOnShow() {
    const h = build();
    h.ctx.at = null;
    h.add('div', { id: 'plex-library-pills' });
    h.add('div', { id: 'disk-threshold-rows' });
    const asked = [];
    h.ctx.MM.api = { poll: (fn) => fn, get: (u) => { asked.push(u); return Promise.resolve({ libraries: [] }); } };
    h.load('settings/rows.js'); h.load('settings/disk_thresholds.js');
    const libs = h.ctx.MM.settings.diskThresholds;
    libs.init({ selectedLibs: ['1'], diskThresholds: { 1: { path: '/tv' } } });
    const kept = libs.state();
    h.show('settings/overview');
    libs.loadLibraries();
    const before = asked.length;
    h.show('settings/libraries');
    h.show('settings/overview');
    h.show('settings/libraries');
    await h.flush();
    return { before, after: asked, kept, changes: libs.changes(kept.disk, libs.state().disk) };
  },

  // A service that answered but refused the key: its pill and the list say so, apart from one not answering.
  async refusedKey() {
    const h = build();
    h.load('settings/integrations.js');
    const item = h.add('a', { className: 'stx-link' });
    item.setAttribute('data-sec', 'integrations');
    const line = h.add('span', { className: 'stx-link__sub', textContent: 'Plex, email, AI' }, item);
    const pills = {};
    ['plex', 'tmdb', 'ai'].forEach((svc) => {
      const pill = h.add('span', { className: 'conn untested' });
      pill.setAttribute('data-conn', svc);
      const lbl = h.add('span', {}, pill);
      lbl.setAttribute('data-conn-label', '');
      pills[svc] = pill;
    });
    const fail = (code) => Promise.reject({ status: 200, error: code });
    h.ctx.MM.api = { poll: (fn) => fn,
      post: (u) => (u.includes('/plex') ? fail('connection_refused')
        : u.includes('/tmdb') ? fail('auth_failed')
        : fail('auth_failed: API key contains invalid characters')),
      messageOf: () => 'x',
    };
    ['plex_url', 'plex_token', 'tmdb_read_token', 'openai_api_key'].forEach((id) => h.add('input', { id, value: 'v' }));
    h.ctx.MM.settings.integrations.init();
    h.timers.forEach((t) => t.fn());
    await h.flush();
    const read = (svc) => ({ label: pills[svc].textContent, refused: pills[svc].classList.contains('is-refused'), err: pills[svc].classList.contains('err') });
    const badge = item.querySelector('.stx-badge');
    const first = { plex: read('plex'), tmdb: read('tmdb'), ai: read('ai'), line: line.textContent, badge: badge ? badge.textContent : null, aria: item.getAttribute('aria-label') };
    // A later check that cannot reach the service takes the refusal away.
    h.ctx.MM.settings.integrations.setConnStatus('tmdb', 'err', 'Down');
    return { first, after: read('tmdb') };
  },

  // A pressed Test that gets a 429 shows the warning tone and leaves the badge alone.
  async manualRateLimit() {
    const h = build();
    h.load('settings/integrations.js');
    const item = h.add('a', { className: 'stx-link' });
    item.setAttribute('data-sec', 'integrations');
    const pill = h.add('span', { className: 'conn' });
    pill.setAttribute('data-conn', 'plex');
    const lbl = h.add('span', {}, pill);
    lbl.setAttribute('data-conn-label', '');
    const btn = h.add('button', {});
    btn.setAttribute('data-test-service', 'plex');
    h.ctx.MM.api = { poll: (fn) => fn, post: () => Promise.reject({ status: 429 }), messageOf: () => 'Connection failed' };
    h.ctx.MM.dom = { focusStillIn: () => false };
    h.ctx.MM.settings.integrations.init();
    btn.fire('click');
    await h.flush();
    const badge = item.querySelector('.stx-badge');
    return { pill: pill.className, label: pill.textContent, badge: badge ? badge.textContent : null, button: btn.textContent };
  },

  // A panel opened into view stays a folding panel until the page has stopped scrolling to it,
  // then rests; a close begun meanwhile is not cut short.
  async openInViewRests() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js');
    const page = h.add('div', { className: 'setg-pg' });
    const panel = h.add('div', { id: 'p', className: 'setg-fold', hidden: true }, page);
    const rows = h.ctx.MM.settings.rows;
    h.ctx.scrollY = 0;
    const frame = (y) => {
      h.ctx.scrollY = y;
      h.timers.filter((t) => t.ms === 16).forEach((t) => { h.timers.splice(h.timers.indexOf(t), 1); t.fn(); });
    };
    const moving = () => panel.classList.contains('is-moving');
    rows.openInView(panel);
    panel.fire('transitionend', { propertyName: 'grid-template-rows' });
    const unfolded = { moving: moving(), scrolled: h.doc.revealed.slice() };
    [20, 60, 90].forEach(frame);
    const scrolling = moving();
    [90, 90, 90, 90].forEach(frame);
    const still = moving();
    rows.openInView(panel);
    panel.fire('transitionend', { propertyName: 'grid-template-rows' });
    rows.close(panel);
    [90, 90, 90, 90].forEach(frame);
    const closing = { moving: moving(), shut: panel.classList.contains('is-shut') };
    return { unfolded, scrolling, still, closing };
  },

  // What a pressed Test says to a screen reader: the service's name once.
  async announced() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const card = h.add('div', { className: 'intg-card' }, page);
    const title = h.add('h3', {}, card);
    title.textContent = 'Plex';
    const btn = h.add('button', {}, card);
    btn.setAttribute('data-test-service', 'plex');
    let answer = { status: 502 };
    h.ctx.MM.api = { poll: (fn) => fn,
      post: () => Promise.reject(answer),
      put: () => Promise.resolve({}),
      get: () => Promise.resolve({}),
      messageOf: (e, words) => e.message || words,
    };
    h.ctx.MM.dom = { focusStillIn: () => false };
    h.ctx.UIFeedback = { toast() {}, confirm: () => Promise.resolve(true) };
    h.load('settings/integrations.js');
    const m = h.ctx.MM.settings;
    const said = [];
    m.integrations.announce = (s, t) => said.push(t);
    m.integrations.init();
    h.drain(); await h.flush();
    const press = async (a) => { answer = a; said.length = 0; btn.fire('click'); await h.flush(); h.drain(); await h.flush(); return said.slice(); };
    title.textContent = '';
    const nameless = await press({ status: 502, message: 'Not reachable' });
    title.textContent = 'Plex';
    return {
      nameless,
      named: await press({ status: 502, message: 'Plex refused the token.' }),
      unnamed: await press({ status: 502, message: 'Couldn\'t reach the service.' }),
      inside: await press({ status: 502, message: 'No Plex server answered at this address.' }),
      longerWord: await press({ status: 502, message: 'Plexamp answered.' }),
    };
  },

  // Opening an integration card folds its body open instead of popping it.
  async integrationFold() {
    const h = build();
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/toggles.js');
    const page = h.add('div', { className: 'setg-pg' });
    const card = h.add('div', { className: 'intg-card is-collapsed' }, page);
    const hd = h.add('div', { className: 'intg-card-hd' }, card);
    hd.setAttribute('data-intg-toggle', '');
    const fold = h.add('button', { className: 'intg-fold' }, hd);
    fold.setAttribute('aria-controls', 'body1'); fold.setAttribute('aria-expanded', 'false');
    const body = h.add('div', { id: 'body1', className: 'intg-card-bd', hidden: true }, card);
    const field = h.add('div', { className: 'fld-row' }, body);
    h.ctx.addEventListener = () => {}; h.ctx.innerHeight = 800; h.ctx.scrollY = 0;
    h.ctx.MM.settings.toggles.init();
    hd.fire('click');
    const open = { hidden: body.hidden, shut: body.classList.contains('is-shut'), moving: body.classList.contains('is-moving') };
    body.fire('transitionend', { propertyName: 'grid-template-rows' });
    hd.fire('click');
    const closing = { hidden: body.hidden, shut: body.classList.contains('is-shut') };
    body.fire('transitionend', { propertyName: 'grid-template-rows' });
    return {
      fold: body.classList.contains('setg-fold'), wrapped: field.parentNode.className === 'setg-fold-inner' && field.parentNode.parentNode === body,
      open, closing, closed: { hidden: body.hidden, expanded: fold.getAttribute('aria-expanded') },
    };
  },
  // Overview's storage and Cleanup's Right now strip, from the figures the dashboard gives.
  async storageFigures() {
    // Figures are bytes only: the page writes the sizes itself, as the storage panel does. The server's
    // own strings are made unlike them to show they are not used.
    const G = 1 << 30;
    const kind = (size, reclaimable) => ({ size_bytes: size * G, size: 'server', reclaimable_bytes: reclaimable * G, reclaimable: 'server' });
    const figures = (over) => Object.assign({
      configured: true, readable: true, would_be: false,
      total_bytes: 1000 * G, total: 'server', free_bytes: 45 * G, free: 'server', above_keep_free_bytes: 5 * G,
      short_of_keep_free_bytes: 0, keep_free_bytes: 40 * G,
      disks: [{ free_bytes: 45 * G, keep_free_bytes: 40 * G, reclaimable_bytes: 300 * G }],
      reclaimable_bytes: 300 * G, reclaimable: 'server', available_bytes: 305 * G, available: 'server',
      stays_bytes: 655 * G, stays: 'server',
      kinds: {
        movie: kind(400, 200),
        tv: kind(200, 100),
        anime: kind(0, 0),
        other: kind(0, 0),
      },
    }, over);
    const asked = [];
    const draw = async (data) => {
      const h = build();
      ['ov-storage-bar', 'ov-storage-chips', 'ov-storage-big', 'ov-storage-sum', 'ov-storage-note', 'set-now-bar', 'set-now-key', 'set-now-words'].forEach((id) => h.add('div', { id }));
      h.add('div', { id: 'set-now' });
      h.add('div', { id: 'ov-storage-key' });
      ['ov-key-stays', 'ov-key-reclaimable-word', 'ov-key-reclaimable', 'ov-key-free'].forEach((id) => h.add('span', { id, textContent: '—' }));
      h.ctx.MM.api = { poll: (fn) => fn, get: (u, o) => { asked.push(o && o.recent ? u + ' (or a recent read)' : u); return data ? Promise.resolve(data) : Promise.reject({}); } };
      h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/overview.js');
      h.ctx.MM.settings.overview.init({ boot: {} });
      await h.flush();
      const $ = (id) => h.doc.getElementById(id);
      return {
        big: $('ov-storage-big').textContent,
        chips: $('ov-storage-chips').children.map((c) => c.textContent),
        segments: $('ov-storage-bar').children.map((c) => [c.className, c.style.flex]),
        key: ['ov-key-stays', 'ov-key-reclaimable-word', 'ov-key-reclaimable', 'ov-key-free'].map((id) => $(id).textContent),
        sum: $('ov-storage-sum').textContent,
        note: $('ov-storage-note').textContent,
        words: $('set-now-words').textContent,
        strip: $('set-now-bar').children.map((c) => [c.className, String(c.style.getPropertyValue('--v')), String(c.style.getPropertyValue('--part')), c.children.map((i) => i.className)]),
        nowKey: $('set-now-key').hidden ? null : $('set-now-key').children.map((c) => [c.children[0].className, c.textContent]),
        idle: $('set-now').classList.contains('is-idle'),
      };
    };
    const stats = (storage, mode) => ({ mode: mode || 'on', storage });
    return {
      on: await draw(stats(figures())),
      off: await draw(stats(figures({ would_be: true, available_bytes: 45 * (1 << 30) }), 'off')),
      other: await draw(stats(figures({ kinds: { ...figures().kinds, other: kind(145, 0) } }))),
      // eviction set on, and held up whatever it is set to
      held: await Promise.all(['downloads_off'].map((state) => draw(Object.assign(stats(figures()), { foot: { state } })))),
      // no library has a folder: the media folder's figures, with nothing reclaimable
      folder: await draw(stats(figures({ configured: false, would_be: true, reclaimable_bytes: 0, available_bytes: 45 * (1 << 30) }))),
      leaving: await draw(stats(figures({ leaving_bytes: 12 * (1 << 30), stays_bytes: 643 * (1 << 30) }))),
      // nothing reclaimable, and all of it free: a part with nothing in it is not drawn
      // one disk 15 GB under the 20 GB it keeps free: the sentence says so, and still adds up
      short: await draw(stats(figures({ free_bytes: 5 * (1 << 30), above_keep_free_bytes: 0, short_of_keep_free_bytes: 15 * (1 << 30), reclaimable_bytes: 40 * (1 << 30), available_bytes: 25 * (1 << 30), disks: [{ free_bytes: 5 * (1 << 30), keep_free_bytes: 20 * (1 << 30), reclaimable_bytes: 40 * (1 << 30) }] }))),
      noRoom: await draw(stats(figures({ reclaimable_bytes: 0, stays_bytes: 955 * (1 << 30), available_bytes: 5 * (1 << 30), disks: [{ free_bytes: 45 * (1 << 30), keep_free_bytes: 40 * (1 << 30), reclaimable_bytes: 0 }] }))),
      // A is 15 GB under its 20 GB mark with only 10 GB to reclaim, so it counts nothing; B counts 20 GB.
      underUncovered: await draw(stats(figures({
        free_bytes: 45 * (1 << 30), reclaimable_bytes: 10 * (1 << 30), available_bytes: 20 * (1 << 30), keep_free_bytes: 40 * (1 << 30),
        above_keep_free_bytes: 20 * (1 << 30), short_of_keep_free_bytes: 10 * (1 << 30),
        disks: [{ free_bytes: 5 * (1 << 30), keep_free_bytes: 20 * (1 << 30), reclaimable_bytes: 10 * (1 << 30) },
          { free_bytes: 40 * (1 << 30), keep_free_bytes: 20 * (1 << 30), reclaimable_bytes: 0 }],
      }))),
      // the same with nothing to reclaim on A
      underNothing: await draw(stats(figures({
        free_bytes: 45 * (1 << 30), reclaimable_bytes: 0, available_bytes: 20 * (1 << 30), keep_free_bytes: 40 * (1 << 30),
        above_keep_free_bytes: 20 * (1 << 30), short_of_keep_free_bytes: 0,
        disks: [{ free_bytes: 5 * (1 << 30), keep_free_bytes: 20 * (1 << 30), reclaimable_bytes: 0 },
          { free_bytes: 40 * (1 << 30), keep_free_bytes: 20 * (1 << 30), reclaimable_bytes: 0 }],
      }))),
      // two disks under their marks, each covered by what it can reclaim
      twoUnder: await draw(stats(figures({
        free_bytes: 15 * (1 << 30), reclaimable_bytes: 100 * (1 << 30), available_bytes: 75 * (1 << 30), keep_free_bytes: 40 * (1 << 30),
        above_keep_free_bytes: 0, short_of_keep_free_bytes: 25 * (1 << 30),
        disks: [{ free_bytes: 5 * (1 << 30), keep_free_bytes: 20 * (1 << 30), reclaimable_bytes: 50 * (1 << 30) },
          { free_bytes: 10 * (1 << 30), keep_free_bytes: 20 * (1 << 30), reclaimable_bytes: 50 * (1 << 30) }],
      }))),
      // three disks under their marks: the first cannot reclaim enough to cover its gap, the others can
      mixedUnder: await draw(stats(figures({
        free_bytes: 15 * (1 << 30), reclaimable_bytes: 70 * (1 << 30), available_bytes: 25 * (1 << 30), keep_free_bytes: 60 * (1 << 30),
        above_keep_free_bytes: 0, short_of_keep_free_bytes: 20 * (1 << 30),
        disks: [{ free_bytes: 5 * (1 << 30), keep_free_bytes: 20 * (1 << 30), reclaimable_bytes: 10 * (1 << 30) },
          { free_bytes: 5 * (1 << 30), keep_free_bytes: 20 * (1 << 30), reclaimable_bytes: 30 * (1 << 30) },
          { free_bytes: 5 * (1 << 30), keep_free_bytes: 20 * (1 << 30), reclaimable_bytes: 30 * (1 << 30) }],
      }))),
      // a disk that cannot be read has no free space to be under its mark with
      unreadableMark: await draw(stats(figures({
        free_bytes: 45 * (1 << 30), reclaimable_bytes: 0, available_bytes: 5 * (1 << 30), keep_free_bytes: 60 * (1 << 30),
        above_keep_free_bytes: 5 * (1 << 30), short_of_keep_free_bytes: 0,
        disks: [{ free_bytes: 45 * (1 << 30), keep_free_bytes: 40 * (1 << 30), reclaimable_bytes: 0, readable: true },
          { free_bytes: 0, keep_free_bytes: 20 * (1 << 30), reclaimable_bytes: 0, readable: false }],
      }))),
      // more than a thousand terabytes
      petabytes: await draw(stats(figures({ reclaimable_bytes: 0, stays_bytes: 0, free_bytes: 4644.53 * 1024 ** 4, available_bytes: 4644.53 * 1024 ** 4, keep_free_bytes: 0, disks: [] }))),
      allFree: await draw(stats(figures({ reclaimable_bytes: 0, stays_bytes: 0, free_bytes: 1000 * (1 << 30), available_bytes: 980 * (1 << 30) }))),
      none: await draw(stats({ configured: false, readable: false })),
      unreadable: await draw(stats({ configured: true, readable: false })),
      failed: await draw(null),
      asked: [...new Set(asked)],
    };
  },


  // Overview's figures and the strip follow the server until it has no newer ones to come.
  async storageFollows() {
    const h = build();
    ['ov-storage-chips', 'ov-storage-big', 'ov-storage-note', 'ov-storage-key', 'set-now-key', 'set-now-words',
      'ov-key-stays', 'ov-key-reclaimable-word', 'ov-key-reclaimable', 'ov-key-free', 'set-now-bar'].forEach((id) => h.add('div', { id }));
    const card = h.add('div', { className: 'ov-storage' });
    h.add('div', { id: 'ov-storage-bar', className: 'skel' }, card);
    const strip = h.add('div', { id: 'set-now', className: 'set-now is-loading' });
    let watching = null;
    h.ctx.IntersectionObserver = function (fn) { this.observe = () => { watching = fn; }; this.disconnect = () => { watching = null; }; };
    const G = 1 << 30;
    const kind = { size_bytes: 0, reclaimable_bytes: 0 };
    const says = (free, more) => ({ mode: 'on', ...more, storage: { configured: true, readable: true, total_bytes: 900 * G, free_bytes: free * G,
      available_bytes: free * G, stays_bytes: 0, reclaimable_bytes: 0, disks: [], kinds: { movie: kind, tv: kind, anime: kind, other: kind } } });
    const answers = [says(100, { reading: true, outdated: true }), null, says(200, { reading: true }), 500, says(300, {}), says(400, {})];
    const asked = [], out = [];
    h.ctx.MM.api = { poll: (fn) => fn, get: (u, o) => { asked.push(o && o.recent ? 'recent' : 'new'); const a = answers.shift(); return a && a !== 500 ? Promise.resolve(a) : Promise.reject({ status: a || 503 }); } };
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/overview.js');
    const look = async () => { await h.flush(); out.push([h.doc.getElementById('ov-storage-big').textContent, h.doc.getElementById('set-now-words').textContent.includes('can’t be read'),
      [card, strip].map((b) => b.classList.contains('is-outdated')), asked.length, h.timers.map((t) => t.ms)]); };
    const due = () => h.timers.splice(0).forEach((t) => t.fn());
    h.ctx.MM.settings.overview.init({ boot: {} });
    await look();
    due();
    watching([{ isIntersecting: false }, { isIntersecting: false }]);
    await h.flush();
    const unseen = asked.length;
    for (let i = 0; i < 4; i++) {
      if (!watching) due();
      watching([{ isIntersecting: false }, { isIntersecting: true }]);
      await look();
    }
    // a save asks anew, and nothing from before it asks beside it
    h.ctx.MM.settings.savebar = { isEdited: () => false };
    h.ctx.MM.settings.overview.refreshOverviewHero();
    await look();
    return { out, unseen, asked, watching: !!watching };
  },

  // The height each of the two drawings keeps once the figures of a fresh install are painted.
  async storageKeepsRoom() {
    const h = build();
    const card = h.add('div', { className: 'ov-storage' });
    ['ov-storage-chips', 'ov-storage-big', 'ov-storage-note', 'ov-storage-key', 'set-now-key', 'set-now-words',
      'ov-key-stays', 'ov-key-reclaimable-word', 'ov-key-reclaimable', 'ov-key-free', 'set-now-bar'].forEach((id) => h.add('div', { id }));
    h.add('div', { id: 'ov-storage-bar', className: 'skel' }, card);
    const strip = h.add('div', { id: 'set-now', className: 'set-now is-loading' });
    card.offsetHeight = 356;
    strip.offsetHeight = 113;
    h.ctx.MM.api = { get: () => Promise.resolve({ mode: 'on', storage: { configured: false, readable: false } }) };
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/overview.js');
    h.ctx.MM.settings.overview.init({ boot: {} });
    await h.flush();
    return [card.style.minHeight, strip.style.minHeight];
  },

  // No answer at first, then the figures once Try again is pressed.
  async storageTriedAgain() {
    const G = 1 << 30;
    const answers = [Promise.reject({ status: 500 }), { mode: 'on', storage: {
      configured: true, readable: true, would_be: false, total_bytes: 100 * G, free_bytes: 20 * G, disks: [],
      reclaimable_bytes: 0, available_bytes: 20 * G, stays_bytes: 80 * G,
      kinds: Object.fromEntries(['movie', 'tv', 'anime', 'other'].map((k) => [k, { size_bytes: 0, reclaimable_bytes: 0 }])),
    } }];
    const h = build();
    ['ov-storage-chips', 'ov-storage-big', 'ov-storage-note', 'ov-storage-key', 'set-now', 'set-now-key', 'set-now-words',
      'ov-key-stays', 'ov-key-reclaimable-word', 'ov-key-reclaimable', 'ov-key-free', 'ov-storage-bar', 'set-now-bar'].forEach((id) => h.add('div', { id }));
    h.ctx.MM.api = { get: () => Promise.resolve(answers.shift()) };
    h.load('core/dom.js'); h.load('settings/rows.js'); h.load('settings/overview.js');
    const $ = (id) => h.doc.getElementById(id);
    const look = () => [$('ov-storage-big').textContent, $('ov-storage-bar').hidden, $('set-now-words').textContent,
      ['ov-storage-bar', 'set-now-bar'].map((id) => $(id).classList.contains('skel')), h.timers.length];
    h.ctx.MM.settings.overview.init({ boot: {} });
    await h.flush();
    const failed = look();
    const cards = $('ov-storage-chips').children[0].children.map((c) => c.textContent);
    $('set-now-words').children[0].dispatchEvent({ type: 'click' });
    const asking = look();
    await h.flush();
    return { failed, cards, asking, came: look() };
  },

  // The Email card with Mailgun, Amazon SES and SMTP; `served` is what is saved.
  // Each provider's rows stand in their own place, and only the chosen one's is on show.
  async mailSwitch() {
    const out = {};
    const m = await mailPage({ mail_provider: 'mailgun', mailgun_domain: 'mg.example.com' });
    out.start = m.shown();
    // typing in SMTP, then choosing Amazon SES instead
    m.choose('smtp');
    out.smtpShown = m.shown();
    m.type('smtp_host', 'not a host!');
    m.type('smtp_port', '99999');
    out.dirtyWhileSmtp = m.barOn();
    m.choose('ses');
    out.hostLeft = m.value('smtp_host');
    out.portLeft = m.value('smtp_port');
    m.type('ses_region', 'eu-west-1');
    await m.save();
    out.sent = m.sent();
    out.afterSaveBarOn = m.barOn();
    // what was typed comes back, and counts again, when its provider is shown
    m.choose('smtp');
    out.smtpBack = m.value('smtp_host');
    out.smtpBackBarOn = m.barOn();
    m.choose('ses');
    out.leftAgainBarOn = m.barOn();
    // Discard puts back everything saved, what is held for a provider not shown too
    m.choose('smtp');
    m.type('smtp_host', 'other.example.com');
    m.choose('ses');
    m.type('ses_region', 'us-east-1');
    await m.discard();
    m.choose('smtp');
    out.discardedHost = m.value('smtp_host');
    return out;
  },

  // At the end of a list, a card that gets shorter does not scroll the list back from under the pointer.
  async mailScroll() {
    const m = await mailPage({ mail_provider: 'mailgun' }, true);
    const swap = m.h.doc.querySelector('.mail-swap');
    const box = m.scroller;
    box.style.paddingBottom = '';
    const height = { mailgun: 100, ses: 100, smtp: 200 };
    let raw = 0;
    const tall = () => height[m.shown()[0]];
    const room = () => 1000 + tall() + (parseFloat(box.style.paddingBottom) || 0) - 500;
    // reading the swap's height lays the page out, which holds a scroll to what the page can reach
    Object.defineProperty(swap, 'offsetHeight', { get: () => { raw = Math.min(raw, room()); return tall(); } });
    Object.defineProperty(box, 'scrollTop', { get: () => Math.min(raw, room()), set: (v) => { raw = v; } });
    Object.defineProperty(box, 'scrollHeight', { get: () => room() + 500 });
    Object.defineProperty(box, 'clientHeight', { get: () => 500 });
    m.group.getBoundingClientRect = () => ({ top: 800 - box.scrollTop, bottom: 830 - box.scrollTop });
    box.scrollTop = 1e6;
    m.choose('smtp');
    box.scrollTop = 1e6;
    const out = { end: box.scrollTop };
    m.choose('mailgun');
    out.after = box.scrollTop;
    out.held = box.style.paddingBottom;
    // the list's height has not yet settled when the scroll to the held place is told: that is no leaving it
    height.mailgun = 400;
    box.fire('scroll');
    out.heldWhileSettling = box.style.paddingBottom;
    height.mailgun = 100;
    // a small step up gives back that much room only; a step down keeps what is left
    box.scrollTop = 670;
    box.fire('scroll');
    out.afterStep = box.style.paddingBottom;
    box.scrollTop = 680;
    box.fire('scroll');
    out.afterDown = box.style.paddingBottom;
    box.scrollTop = 300;
    box.fire('scroll');
    out.released = box.style.paddingBottom;
    return out;
  },

  // What the card says about its saved provider is not said above another provider's fields.
  async mailSaved() {
    const m = await mailPage({ mail_provider: 'mailgun', mailgun_domain: 'mg.example.com', mailgun_api_key: '****' });
    const look = () => ({
      other: m.card.classList.contains('is-other-provider'),
      cardLogo: m.cardUse.getAttribute('href'),
      overviewLogo: m.overviewUse.getAttribute('href'),
    });
    const out = { saved: look() };
    m.choose('ses');
    out.ses = look();
    m.choose('mailgun');
    out.back = look();
    m.choose('ses');
    m.type('ses_region', 'eu-west-1');
    await m.save();
    out.afterSave = look();
    return out;
  },

  // The provider is chosen from its cards, by a click or the arrow keys, round at the ends; Discard puts the saved one back.
  async mailCards() {
    const m = await mailPage({ mail_provider: 'mailgun' });
    const now = () => ({ look: m.look().map((c) => c.slice(0, 3)), value: m.value('mail_provider'), shown: m.shown(), bar: m.barOn() });
    const out = { start: now() };
    m.cards.mailgun.fire('keydown', { key: 'ArrowLeft' });
    out.left = Object.assign(now(), { focus: m.h.doc.activeElement === m.cards.smtp });
    m.cards.smtp.fire('keydown', { key: 'ArrowRight' });
    out.right = m.value('mail_provider');
    m.cards.mailgun.fire('keydown', { key: 'ArrowDown' });
    out.down = m.value('mail_provider');
    m.cards.ses.fire('keydown', { key: 'Tab' });
    out.tab = m.value('mail_provider');
    out.held = ['altKey', 'shiftKey', 'ctrlKey', 'metaKey'].map((k) => {
      m.cards.ses.fire('keydown', { key: 'ArrowRight', [k]: true });
      return m.value('mail_provider');
    });
    m.choose('smtp');
    out.clicked = m.value('mail_provider');
    await m.discard();
    out.discarded = now();
    return out;
  },

  // Each card says what is known of its provider: the answer of its last check, else whether it is in use or set up.
  async mailStates() {
    const m = await mailPage({
      mail_provider: 'mailgun', mailgun_domain: 'mg.example.com', mailgun_api_key: '****',
      smtp_host: 'mail.example.com', smtp_from_address: 'a@example.com',
    });
    const said = () => m.look().map((c) => c[3]);
    const integrations = m.h.ctx.MM.settings.integrations;
    const out = { start: said() };
    integrations.setConnStatus('email', 'err', 'Mailgun did not answer.');
    out.down = said();
    // a Test of SMTP's fields, typed over the saved Mailgun's, answers for SMTP
    m.choose('smtp');
    integrations.setConnStatus('email', 'untested', 'Testing…');
    integrations.setConnStatus('email', 'ok', 'Connected', true);
    out.typed = said();
    // the answer of a Test is of the provider shown when it was pressed, though another is chosen before it comes
    let answer = null;
    m.h.ctx.MM.api.post = () => new Promise((resolve) => { answer = resolve; });
    m.type('smtp_host', 'other.example.com');
    m.test.fire('click');
    m.choose('ses');
    answer({});
    await m.h.flush();
    out.switched = said();
    return out;
  },

  // An answer is of the values it tested: an edit of them, or a Discard of the typed ones, takes it off the card and the header.
  async mailStale() {
    const m = await mailPage({ mail_provider: 'smtp', smtp_host: 'mail.example.com', smtp_from_address: 'a@example.com' });
    const said = () => m.look().map((c) => c[3]);
    const pill = () => ['ok', 'err', 'untested'].filter((c) => m.pill.classList.contains(c)).join();
    const integrations = m.h.ctx.MM.settings.integrations;
    let fail = false;
    m.h.ctx.MM.api.post = (u) => { m.posts.push(u); return u.indexOf('auto=1') !== -1 ? new Promise(() => {}) : fail ? Promise.reject({ status: 200, error: 'connection_refused' }) : Promise.resolve({}); };
    const test = async () => { m.test.fire('click'); await m.h.flush(); m.h.drain(); await m.h.flush(); };
    integrations.setConnStatus('email', 'ok', 'Connected');
    const out = { saved: said() };
    m.type('smtp_from_address', 'b@example.com');
    out.edited = said();
    m.type('smtp_from_address', 'a@example.com');
    out.unedited = said();
    m.type('smtp_host', 'other.test');
    fail = true;
    await test();
    out.typedDown = [said(), pill()];
    const auto = () => m.posts.filter((u) => u.indexOf('auto=1') !== -1).length;
    const asked = auto();
    await m.discard();
    m.h.drain();
    out.discarded = [said(), pill(), auto() - asked];
    // a typed Test of Amazon SES leaves SMTP's answer alone, and is gone with the typing
    fail = false;
    m.choose('ses');
    m.type('ses_region', 'eu-west-1');
    await test();
    out.sesTyped = said();
    await m.discard();
    out.sesDiscarded = said();
    integrations.setConnStatus('email', 'refused', 'The server refused the login.');
    out.refused = [said()[2], m.pill.getAttribute('title')];
    return out;
  },

  // A card with nothing set up has no answer to hide: it goes on saying so over another provider's fields.
  async mailFresh() {
    const m = await mailPage({});
    m.choose('smtp');
    return { other: m.card.classList.contains('is-other-provider') };
  },

  // The Email test reads the saved provider, so over another one's fields the button says to save first.
  async mailTestOther() {
    const m = await mailPage({ mail_provider: 'smtp', smtp_host: 'mail.example.com', smtp_from_address: 'a@example.com' });
    const look = () => [m.test.textContent, m.test.getAttribute('aria-disabled')];
    const out = { saved: look() };
    m.choose('ses');
    out.ses = look();
    m.posts.length = 0;
    m.test.fire('click');
    out.posted = m.posts.length;
    out.said = m.toasts;
    m.choose('smtp');
    out.back = look();
    return out;
  },

  // A provider's rows shut in the middle of coming in do not keep coming in.
  async mailEntering() {
    const m = await mailPage({ mail_provider: 'mailgun' });
    const entering = () => m.sets().filter((s) => s.classList.contains('is-entering')).map((s) => s.getAttribute('data-shown-for'));
    m.choose('smtp');
    const first = entering();
    m.choose('ses');
    const out = { first, second: entering() };
    m.choose('smtp');
    out.third = entering();
    return out;
  },

  // The port field suggests what its security choice means.
  async mailPort() {
    const m = await mailPage({ mail_provider: 'smtp', smtp_security: 'starttls' });
    const out = { starttls: m.el('smtp_port').getAttribute('placeholder') };
    m.el('smtp_security').value = 'tls';
    m.el('smtp_security').fire('change');
    out.tls = m.el('smtp_port').getAttribute('placeholder');
    m.el('smtp_security').value = 'starttls';
    m.el('smtp_security').fire('change');
    out.again = m.el('smtp_port').getAttribute('placeholder');
    return out;
  },

  // A refusal of a field of a provider that is not shown brings that provider up, with the field marked.
  async mailRefusedHidden() {
    const m = await mailPage({ mail_provider: 'mailgun' });
    m.fail = [{ loc: ['body', 'smtp_host'], msg: 'Value error, SMTP host must be a host name or an IP address' }];
    m.type('mailgun_domain', 'mg.example.com');
    // with no resize observer the refused row is scrolled to at once
    delete m.h.ctx.ResizeObserver;
    await m.save();
    return {
      revealed: m.h.doc.revealed.map((r) => r[0]),
      chosen: m.value('mail_provider'),
      shown: m.shown(),
      invalid: m.el('smtp_host').getAttribute('aria-invalid'),
      focus: m.h.doc.activeElement && m.h.doc.activeElement.id,
      status: m.status(),
    };
  },

  // Bringing up the refused provider keeps what was typed for the one left, as choosing it would.
  async mailRefusedKeepsTyping() {
    const m = await mailPage({ mail_provider: 'mailgun', mailgun_domain: 'mg.example.com' });
    m.fail = [{ loc: ['body', 'smtp_host'], msg: 'Value error, SMTP host must be a host name or an IP address' }];
    m.type('mailgun_domain', 'typed.example.com');
    m.type('smtp_host', 'not a host!');
    await m.save();
    return {
      chosen: m.value('mail_provider'),
      domain: m.value('mailgun_domain'),
      invalid: m.el('smtp_host').getAttribute('aria-invalid'),
    };
  },

  // What the server says is wrong with a field is said, in the field's own words.
  async fieldReasons() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save' }, bar);
    h.add('span', { id: 'save-status' }, bar);
    const keys = { smtp_port: 'SMTP port', ses_region: 'Amazon SES region', smtp_host: 'SMTP server', smtp_from_address: 'SMTP from address' };
    Object.entries(keys).forEach(([id, label]) => h.add('input', { id, value: '', type: 'text' }, page).setAttribute('aria-label', label));
    h.ctx.MM.api = { poll: (fn) => fn, messageOf: () => 'x' };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.ctx.UIFeedback.confirm = () => Promise.resolve(true);
    h.doc.documentElement.style = { setProperty() {} };
    h.load('settings/savebar.js');
    h.ctx.MM.settings.savebar.init({});
    const detail = [
      ['smtp_port', 'Value error, SMTP port must be a number from 1 to 65535'],
      ['ses_region', 'Value error, Amazon SES region must be an AWS region, such as eu-west-1'],
      ['smtp_host', 'Value error, SMTP host must be a host name or an IP address'],
      ['smtp_from_address', 'Value error, From address must be an email address'],
    ].map(([id, msg]) => ({ loc: ['body', id], msg }));
    const out = {};
    for (const d of detail) {
      h.ctx.MM.api = { poll: (fn) => fn, put: () => Promise.reject({ status: 422, data: { detail: [d] } }), messageOf: () => 'x' };
      const field = h.doc.getElementById(d.loc[1]);
      field.value = 'x'; field.fire('input');
      save.fire('click');
      await h.flush();
      out[d.loc[1]] = h.doc.getElementById('save-status').textContent;
    }
    return out;
  },

  // An address the server refuses holds back only itself: the rest is sent again without it and saved.
  async urlRefusedOthersSaved() {
    const h = build();
    const page = h.add('div', { className: 'setg-pg' });
    const bar = h.add('div', { id: 'setg-savebar' });
    const save = h.add('button', { id: 'btn-save', className: 'btn btn--primary' }, bar);
    h.add('button', { id: 'btn-discard' }, bar);
    const status = h.add('span', { id: 'save-status' }, bar);
    const plexRow = h.add('div', { className: 'setg-row' }, page);
    const plex = h.add('input', { id: 'plex_url', value: 'http://plex.old', type: 'text' }, plexRow);
    plex.setAttribute('aria-label', 'Plex URL');
    const nameRow = h.add('div', { className: 'setg-row' }, page);
    const name = h.add('input', { id: 'site_name', value: 'old', type: 'text' }, nameRow);
    const REASON = 'Plex URL can’t be used: its server can’t be found, or mediaman may not connect to it.';
    const sent = [];
    h.ctx.MM.api = { poll: (fn) => fn,
      put: (u, b) => {
        sent.push(Object.assign({}, b));
        if (b.plex_url === 'http://plex.bad') {
          return Promise.reject({ status: 400, data: { ok: false, error: 'ssrf_blocked', message: REASON,
            detail: [{ loc: ['body', 'plex_url'], msg: REASON, text: REASON }] } });
        }
        return Promise.resolve({ status: 'saved' });
      },
      messageOf: () => 'x',
    };
    h.ctx.MM.reauth = { run: (f) => f() };
    h.load('settings/savebar.js');
    const sb = h.ctx.MM.settings.savebar;
    sb.init({ getPayload: () => ({ plex_url: plex.value, site_name: name.value }) });
    const look = () => {
      const reason = h.doc.getElementById('plex_url-refused');
      return {
        plex: plex.value,
        invalid: plex.getAttribute('aria-invalid'),
        reason: reason ? reason.textContent : null,
        saved: { plex_url: sb.savedValue('plex_url'), site_name: sb.savedValue('site_name') },
        status: status.textContent,
        button: save.textContent,
        danger: save.classList.contains('btn--danger'),
        dirty: sb.isDirty(),
      };
    };
    plex.value = 'http://plex.bad'; plex.fire('input');
    name.value = 'new'; name.fire('input');
    save.fire('click');
    await h.flush();
    const mixed = { sent: sent.splice(0), after: look() };
    // the refused field mended on its own is all that is sent next
    plex.value = 'http://plex.good'; plex.fire('input');
    const mended = look().invalid;
    save.fire('click');
    await h.flush();
    const next = { sent: sent.splice(0), after: look() };
    // with nothing else to save, a refusal is shown as it always was, with one request
    plex.value = 'http://plex.bad'; plex.fire('input');
    save.fire('click');
    await h.flush();
    const alone = { sent: sent.splice(0), after: look() };
    return { mixed, mended, next, alone };
  },


};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
