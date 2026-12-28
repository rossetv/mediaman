// Runs the real account.js against the fake DOM and prints one scenario's outcome as JSON.
// Usage: node account_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, settle, Node } = require('./fake_dom.js');
const { parts, prepare } = require('./password_form_dom.js');

prepare(Node);

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const OLD = 'the-old-Password-1';
const NEW = 'Copper lantern 41';
const NOW = Date.UTC(2026, 5, 1, 12);
const at = (hours) => new Date(NOW + hours * 3600e3).toISOString();
let ids = 0;
const session = (expires, more) => ({ public_id: 'id' + (ids += 1), created_at: at(-48), last_used_at: at(-1), expires_at: at(expires), ...more });

// A focused control that is disabled loses the focus, as in a browser.
Object.defineProperty(Node.prototype, 'disabled', {
  get() { return Boolean(this._disabled); },
  set(on) {
    this._disabled = on;
    if (on && this.ownerDocument.activeElement === this) this.blur();
  },
});

// What was scrolled into view, and how; and of that, what was outside the pane's root.
const revealed = [];
const revealedNodes = [];
Node.prototype.scrollIntoView = function (how) { revealed.push([this.id, how && how.block]); revealedNodes.push(this.closest('#root') ? '' : this.id || this.className); };

// On screen, between the page's bars, unless a scenario says otherwise.
Node.prototype.getBoundingClientRect = () => ({ top: 300, bottom: 320 });

// `ai` adds the AI section, `tvs` the lists of TVs of a role, and `yes` answers a question.
// `tiles` puts the hub's tiles of a role: History's for everyone, Settings' for an admin.
// Done, as the server says it of a new password too.
const DONE = { ok: true, signed_out: 0, unpaired: [] };

function page(api, { ai = false, yes = true, tvs = '', changed = '', tiles = '', apps = false, scripts = ['password-form.js'], email = 'was@example.com' } = {}) {
  const doc = makeDocument();
  doc.readyState = 'complete';
  doc.documentElement.clientHeight = 600;
  const value = ['span', { 'data-row-value': '' }];
  doc.body.appendChild(build(doc, ['div', { 'data-you-group': 'profile', id: 'root' },
    ['button', { id: 'account-row-email', 'data-you-go': 'profile/notifications' }, value], ['span', { id: 'account-head-email' }],
    ['button', { id: 'account-open-password', 'data-you-go': 'profile/password' }, value],
    ['button', { id: 'account-row-devices', 'data-you-go': 'profile/devices' }, value],
    ['form', { id: 'account-logout' }, ['button', { type: 'submit' }, 'Sign out']],
    ['main', { id: 'main-content' },
      ['div', { id: 'account-password-sub' }, ...(changed ? [['time', { id: 'account-password-changed', datetime: changed }, 'long ago']] : []), ['span', {}, 'It signs out the others.']],
      ['div', { id: 'stage' },
        ['form', { id: 'account-password-form' }, ...parts({ old: 'account-old-password', fresh: 'account-new-password', submit: 'account-submit-password',
          result: 'account-password-result', words: 'Save new password' })]],
      ['span', { id: 'account-password-live' }],
      ['form', { id: 'account-email-form' },
        ['input', { id: 'account-email' }], ['span', { id: 'account-email-result' }], ['div', { id: 'account-email-sub', 'data-live': '' }, 'Where your emails go.'],
        ['div', { id: 'account-email-pending', hidden: '' }, ['b', { id: 'account-email-pending-to' }],
          ['button', { id: 'account-email-resend', type: 'button' }, 'Resend'], ['button', { id: 'account-email-cancel', type: 'button' }, 'Cancel']],
        ['div', { id: 'account-notify' }, ...['weekly', 'ready', 'updates'].map((key) => ['button', { class: 'tog on', 'data-notify': key, 'aria-checked': 'true' }])],
        ['p', { id: 'account-notify-why' }, 'Each one saves as you switch it.'],
        ['span', { id: 'account-notify-saved' }, ['span', {}]],
        ['button', { id: 'account-submit-email', type: 'submit' }, 'Save']],
      ['ul', { id: 'account-sessions' }, ['li', {}, 'Loading']],
      ['div', {},
        ['button', { id: 'account-revoke-others' }], ['span', { id: 'account-revoke-why', hidden: '' }], ['span', { id: 'account-revoke-result' }]]]]));
  const root = doc.getElementById('root');
  if (ai) {
    root.appendChild(build(doc, ['section', { id: 'account-ai' }, ['button', { id: 'account-history', class: 'tog' }], ['button', { id: 'account-auto', class: 'tog', 'aria-checked': 'false' }], ['button', { id: 'account-tonight', class: 'tog', 'aria-checked': 'false' }], ['button', { id: 'account-clear-searches' }, 'Clear']]));
    doc.getElementById('account-ai').hidden = true;
  }
  if (tiles) {
    root.appendChild(build(doc, ['span', { id: 'account-tile-history', class: 'yo-tile__sub', 'data-me': 'amy' }, 'What was played']));
    if (tiles === 'admin') root.appendChild(build(doc, ['span', { id: 'account-tile-settings', class: 'yo-tile__sub' }, 'Libraries and more']));
  }
  if (apps) {
    root.appendChild(build(doc, ['section', { id: 'account-apps' },
      ['div', { id: 'account-apps-list' }, ['button', { 'data-claude-row': '' }, ['span', { 'data-claude-name': '' }, 'Connect Claude']]],
      ['p', { class: 'yo-apps__note' }, 'Revoking cuts a connection at once.']]));
    doc.querySelector('.yo-apps__note').hidden = true;
  }
  if (tvs) {
    root.appendChild(build(doc, ['section', { id: 'account-tvs', 'data-me': 'amy' }, ['ul', { class: 'dev-list' }]]));
    doc.getElementById('account-tvs').hidden = true;
  }
  if (tvs === 'admin') {
    root.appendChild(build(doc, ['section', { id: 'account-tvs-all' }, ['ul', { class: 'dev-list' }]]));
    doc.getElementById('account-tvs-all').hidden = true;
  }
  const $ = (id) => doc.getElementById(id);
  let resets = 0;
  $('account-password-form').reset = () => { resets += 1; ['old', 'new'].forEach((f) => { $('account-' + f + '-password').value = ''; }); };
  $('account-email').value = $('account-email').defaultValue = email;
  if (!email) doc.querySelectorAll('[data-notify]').forEach((b) => { b.disabled = true; b.classList.remove('on'); b.setAttribute('aria-checked', 'false'); });
  ['old', 'new'].forEach((f) => { $('account-' + f + '-password').value = ''; });
  // The shell's pane, as watch/you.js gives it.
  const you = { went: [], guards: [], shown: () => true, go: (to) => you.went.push(to), close: () => you.went.push('close'), guard: (group, how) => you.guards.push([group, how]), scroller: () => null };
  const MM = { api: { messageOf: (e, d) => (e instanceof Error && e.message) || d, ...api }, reauth: { run: (f, words) => { asked.push(words); return f(); } }, you };
  const dropped = [];
  MM.tvRemote = { drop: (id) => dropped.push(id), listed: () => null };
  const asked = [];
  const toasts = [];
  const UIFeedback = { toast: (text) => toasts.push(text), error: (text) => toasts.push('error: ' + text), confirm: (words) => { asked.push(words); return Promise.resolve(yes); } };
  const timers = [];
  const setTimeout = (fn) => timers.push(fn);
  class FixedDate extends Date { static now() { return NOW; } }
  // A top bar of 64px and a bottom bar of 72px.
  const getComputedStyle = () => ({ scrollPaddingTop: '64px', scrollPaddingBottom: '72px' });
  const told = [];
  const session = { 'mm.watch.ask': 'a question', other: 'x' };
  doc.dispatchEvent = (e) => { told.push(e.type); };
  const ctx = vm.createContext({ document: doc, MM, UIFeedback, setTimeout, clearTimeout() {}, TextEncoder, window: page.window = { MM, performance, fetch: () => Promise.resolve({ ok: false }), innerWidth: 390, resized: [], scrolled: [], scrollTo() { this.scrolled.push('scrollTo'); }, scrollBy() { this.scrolled.push('scrollBy'); }, scroll() { this.scrolled.push('scroll'); }, get scrollY() { this.scrolled.push('scrollY'); return 0; }, addEventListener(type, fn) { if (type === 'resize') this.resized.push(fn); }, matchMedia: () => ({ matches: true }), sessionStorage: { removeItem: (k) => { delete session[k]; } } }, Date: FixedDate, Event, getComputedStyle });
  const run = (f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx);
  page.ctx = ctx;
  ['core/dom.js', 'settings/rows.js', ...scripts, 'account.js'].forEach(run);
  return {
    $, dropped, you, root, doc, run,
    guard: () => you.guards[0][1], told, rows_: () => MM.settings.rows, asked, toasts, session,
    wait: () => timers.splice(0).forEach((fn) => fn()),
    resets: () => resets,
    key: (id, key) => $(id).listeners.keydown.forEach((fn) => fn({ key })),
    button: (n) => $('account-sessions').children[n].querySelector('button'),
    // a timer, and what it sets going, until nothing is left
    async rest() {
      for (let i = 0; i < 8; i += 1) { timers.splice(0).forEach((fn) => fn()); await settle(); }
    },
    fill: (old, fresh) => { $('account-old-password').value = old; $('account-new-password').value = fresh; },
    fire: (id, type) => $(id).listeners[type].forEach((fn) => fn({ target: $(id), preventDefault() {}, stopPropagation() {} })),
    type(id, value) { $(id).value = value; $('account-password-form').listeners.input.forEach((fn) => fn({ target: $(id) })); },
    says: () => ['account-old-password-why', 'account-new-password-why', 'account-password-result'].filter((id) => $(id).textContent),
    line: () => $('account-password-sub').lastElementChild.textContent,
    sub: () => $('account-password-sub').children.filter((n) => !n.hidden).map((n) => n.textContent).join(' '),
    shown: (view, again = false) => (doc.listeners['mm:you-shown'] || []).forEach((fn) => fn({ detail: { group: view.split('/')[0], view, again } })),
    focused: () => doc.activeElement.id || 'body',
    active: () => doc.activeElement,
    press: (id) => {
      const button = $(id);
      button.focus();
      (button.disabled ? [] : button.listeners.click || []).forEach((fn) => fn({ preventDefault() {} }));
    },
    rows: () => $('account-sessions').children.map((li) => li.textContent),
    say: (id) => [$(id).className, $(id).textContent],
  };
}


const tvOf = (id, name, more) => ({ id, name, on: false, paired_at: '2026-03-12T09:00:00Z', last_seen_at: at(-30), ...more });
// The TV lists' answers by address; the rest of the page gets none.
const tvApi = (mine, all, more) => ({
  get: (url) => (url === '/api/tvs' ? Promise.resolve({ tvs: mine }) : url === '/api/tvs/all' ? Promise.resolve({ tvs: all }) : Promise.resolve({ sessions: [] })),
  ...more,
});
const tvRows = (p, id = 'account-tvs') => p.$(id).querySelector('.dev-list').children;
const buttonOf = (row, words) => row.querySelectorAll('button').find((b) => b.textContent === words);
const push = (button) => button.listeners.click.forEach((fn) => fn({}));

const scenarios = {
  async tvs() {
    const p = page(tvApi([tvOf(1, 'Living room', { on: true }), tvOf(2, '<b>Den'), tvOf(3, 'New', { last_seen_at: at(-400) })], []), { tvs: 'viewer' });
    await settle();
    const none = page(tvApi([], []), { tvs: 'viewer' });
    await settle();
    return { hidden: p.$('account-tvs').hidden, rows: tvRows(p).map((r) => r.querySelector('.me-txt').children.map((c) => c.textContent)), none: none.$('account-tvs').hidden };
  },
  async tvsOfAll() {
    const all = [tvOf(1, 'Mine', { owner: 'amy', kind: 'page' }), tvOf(2, 'Theirs', { owner: 'bob', kind: 'page' })];
    const p = page(tvApi([tvOf(1, 'Mine')], all), { tvs: 'admin', yes: false });
    await settle();
    push(buttonOf(tvRows(p, 'account-tvs-all')[0], 'Unpair'));
    await settle();
    return { rows: tvRows(p, 'account-tvs-all').map((r) => r.textContent), asked: p.asked, left: tvRows(p, 'account-tvs-all').length };
  },
  async tvRename() {
    const sent = [];
    let answer = () => Promise.reject({ error: 'x' });
    const p = page(tvApi([tvOf(1, 'TV')], [], { patch: (url, body) => { sent.push([url, body]); return answer(body); } }), { tvs: 'viewer' });
    await settle();
    Node.prototype.select = () => {};
    const row = tvRows(p)[0];
    push(buttonOf(row, 'Rename'));
    const form = row.querySelector('form');
    const input = row.querySelector('input');
    const drawn = form.childNodes.map((n) => n.textContent || n.tagName.toLowerCase());
    const submit = () => form.listeners.submit.forEach((fn) => fn({ preventDefault() {} }));
    input.value = '  ';
    submit();
    const empty = [sent.length, input.getAttribute('aria-invalid')];
    input.value = ' Den ';
    submit();
    submit();
    await settle();
    const failed = [sent.length, p.toasts.splice(0), Boolean(row.querySelector('form'))];
    answer = (body) => Promise.resolve({ tv: { id: 1, name: body.name } });
    submit();
    await settle();
    return { drawn, empty, failed, sent: sent[1], name: row.querySelector('.me-lbl').textContent, label: buttonOf(row, 'Rename').getAttribute('aria-label'), toasts: p.toasts };
  },
  async tvLeave() {
    const sent = [];
    const p = page(tvApi([tvOf(1, 'Den', { people: ['amy', 'bob'] })], [], { delete: (url) => { sent.push(url); return Promise.resolve(DONE); } }), { tvs: 'viewer' });
    await settle();
    const row = tvRows(p)[0];
    const words = row.querySelectorAll('button').map((b) => [b.textContent, b.getAttribute('aria-label')]);
    push(row.querySelectorAll('button')[1]);
    await settle();
    p.wait();
    return { words, sent, toasts: p.toasts, asked: p.asked.map((a) => a.title) };
  },
  // One's own TV is asked about first, and a no sends nothing.
  async tvOwnNo() {
    const sent = [];
    const p = page(tvApi([tvOf(1, 'Den'), tvOf(2, 'Loft', { people: ['amy', 'bob'] })], [], { delete: (url) => { sent.push(url); return Promise.resolve(DONE); } }), { tvs: 'viewer', yes: false });
    await settle();
    push(buttonOf(tvRows(p)[0], 'Unpair'));
    await settle();
    push(buttonOf(tvRows(p)[1], 'Leave'));
    await settle();
    return { sent, asked: p.asked.map((a) => [a.title, a.confirmLabel]), rows: tvRows(p).length };
  },
  // Left as one's own film plays on it, and as another's does.
  async tvLeavePlaying() {
    const out = {};
    for (const mine of [true, false]) {
      const order = [];
      const api = tvApi([tvOf(1, 'Den', { people: ['amy', 'bob'] })], [], { delete: (url) => { order.push('DELETE ' + url); return Promise.resolve(DONE); } });
      const list = api.get;
      api.get = (url) => {
        if (url !== '/api/tvs/1') return list(url);
        order.push('GET ' + url);
        return Promise.resolve({ tv: { id: 1, play: { title: 'Dune', state: 'playing', mine } } });
      };
      const p = page(api, { tvs: 'viewer' });
      await settle();
      push(buttonOf(tvRows(p)[0], 'Leave'));
      await settle();
      p.wait();
      out[mine ? 'mine' : 'theirs'] = { order, toasts: p.toasts };
    }
    return out;
  },
  async tvUnpair() {
    const sent = [];
    let answer = () => Promise.reject({ status: 500 });
    const p = page(tvApi([tvOf(1, 'A'), tvOf(2, 'B')], [], { delete: (url) => { sent.push(url); return answer(); } }), { tvs: 'viewer' });
    await settle();
    const look = [buttonOf(tvRows(p)[0], 'Unpair').className, buttonOf(tvRows(p)[0], 'Rename').className];
    const press = async () => {
      push(buttonOf(tvRows(p)[0], 'Unpair'));
      await settle();
      p.wait();
    };
    await press();
    const failed = [tvRows(p).length, p.toasts.splice(0)];
    const kept = p.dropped.length;
    answer = () => Promise.resolve(DONE);
    await press();
    const one = [tvRows(p).length, p.$('account-tvs').hidden, p.toasts.splice(0)];
    // already unpaired by someone else
    answer = () => Promise.reject({ status: 404 });
    await press();
    return { look, failed, one, sent, last: [tvRows(p).length, p.$('account-tvs').hidden], asked: p.asked.map((a) => [a.title, a.confirmLabel]), kept, dropped: p.dropped };
  },
  async sessions() {
    const here = session(9, { current: true });
    let list = [session(5), here, session(-1)];
    let posts = 0;
    const p = page({
      get: () => Promise.resolve({ sessions: list }),
      post: () => { posts += 1; list = [{ ...here, public_id: 'fresh' }]; return Promise.resolve(DONE); },
    });
    await settle();
    const first = { rows: p.rows().length, disabled: p.$('account-revoke-others').disabled, text: p.rows()[1], why: !p.$('account-revoke-why').hidden };
    p.press('account-revoke-others');
    p.press('account-revoke-others');
    const whileSending = p.focused();
    await settle();
    return { first, posts, whileSending, after: { rows: p.rows().length, disabled: p.$('account-revoke-others').disabled, focused: p.focused(), say: p.say('account-revoke-result'), why: !p.$('account-revoke-why').hidden } };
  },
  // The apps connected by Claude are listed above the Connect row, and each can be revoked, to leave it alone.
  async connections() {
    const made = (id, name, last) => ({ public_id: id, display_name: name, created_at: at(-24 * 20), last_used_at: last });
    let list = [made('a', 'Claude on iPhone', at(-2)), made('b', 'Claude on the web', null)];
    const sent = [];
    let answer = () => Promise.reject({ error: 'boom' });
    const p = page({
      get: (url) => Promise.resolve(url === '/api/account/connections' ? { connections: list } : { sessions: [] }),
      delete: (url) => { sent.push(url); return answer(); },
    }, { apps: true });
    await settle();
    const listEl = p.$('account-apps-list');
    const text = () => listEl.children.map((r) => r.textContent);
    const why = () => !p.doc.querySelector('.yo-apps__note').hidden;
    const first = text();
    const noted = why();
    const label = listEl.children[0].querySelector('button').getAttribute('aria-label');
    const press = async (n) => { push(listEl.children[n].querySelector('button')); await p.rest(); };
    await press(0);
    const refused = { rows: text().length, toasts: p.toasts.splice(0) };
    answer = () => Promise.resolve(DONE);
    await press(0);
    const one = { rows: text().length, toasts: p.toasts.splice(0) };
    await press(0);
    return { first, noted, label, sent, words: p.asked.find((a) => a.what), question: p.asked[0].title, refused, one, last: text(), notedLast: why() };
  },
  // Nothing is cut off where the question is turned down.
  async connectionsNo() {
    const sent = [];
    const list = [{ public_id: 'a', display_name: 'Claude on iPhone', created_at: at(-24), last_used_at: null }];
    const p = page({
      get: (url) => Promise.resolve(url === '/api/account/connections' ? { connections: list } : { sessions: [] }),
      delete: (url) => { sent.push(url); return Promise.resolve(DONE); },
    }, { apps: true, yes: false });
    await settle();
    push(p.$('account-apps-list').children[0].querySelector('button'));
    await p.rest();
    return { sent, rows: p.$('account-apps-list').children.length };
  },
  // Mediaman answering again reads the lists anew and leaves the field being typed in alone.
  async answeredAgain() {
    const urls = [];
    const p = page({ get: (url) => { urls.push(url); return url === '/api/tvs' ? Promise.resolve({ tvs: [] }) : Promise.resolve({ sessions: [], connections: [] }); } }, { tvs: 'viewer', apps: true });
    await settle();
    p.shown('profile');
    p.$('account-open-password').focus();
    urls.length = 0;
    p.shown('profile/password', true);
    await settle();
    return { urls, focused: p.focused() };
  },
  // Mediaman answering again brings the address and the one waiting up to date, not what is typed.
  async emailAgain() {
    const look = async (typed) => {
      const p = page({ get: () => Promise.resolve({ sessions: [], connections: [] }) });
      page.ctx.DOMParser = class {
        parseFromString() {
          const doc = makeDocument();
          doc.body.append(
            build(doc, ['input', { id: 'account-email', value: 'new@example.com' }]),
            build(doc, ['div', { id: 'account-email-pending' }, ['b', { id: 'account-email-pending-to' }, 'next@example.com']]));
          return doc;
        }
      };
      page.window.fetch = () => Promise.resolve({ ok: true, redirected: false, text: () => Promise.resolve('<div></div>') });
      await settle();
      p.shown('profile/notifications');
      if (typed) p.$('account-email').value = typed;
      p.shown('profile/notifications', true);
      await settle();
      return [p.$('account-email').value, !p.$('account-email-pending').hidden, p.$('account-email-pending-to').textContent, p.$('account-head-email').textContent];
    };
    return { untouched: await look(''), typed: await look('half@example') };
  },
  // The sign-ins and the TVs are read again each time the Devices view is shown.
  async devicesShown() {
    const urls = [];
    const p = page({ get: (url) => { urls.push(url); return url === '/api/tvs' ? Promise.resolve({ tvs: [] }) : Promise.resolve({ sessions: [session(9, { current: true })] }); } }, { tvs: 'viewer' });
    await settle();
    const first = urls.length;
    p.shown('profile');
    await settle();
    const hub = urls.length;
    p.shown('profile/devices');
    await settle();
    return { first, hub, devices: urls.slice(hub) };
  },
  // Opened straight on Devices, the lists read as the script started are not read a second time.
  async devicesFirst() {
    const urls = [];
    const p = page({ get: (url) => { urls.push(url); return url === '/api/tvs' ? Promise.resolve({ tvs: [] }) : Promise.resolve({ sessions: [session(9, { current: true })] }); } }, { tvs: 'viewer' });
    await settle();
    const started = urls.length;
    p.shown('profile/devices');
    await settle();
    const first = urls.length - started;
    p.shown('profile');
    p.shown('profile/devices');
    await settle();
    return { first, again: urls.length - started - first };
  },
  async thisDevice() {
    const p = page({ get: () => Promise.resolve({ sessions: [session(9), session(5, { current: true, device_label: 'Chrome on macOS' }), session(5, { created_at: '2025-11-02T20:20:00Z', device_label: '<b>Safari on iPhone' })] }) });
    await settle();
    return p.rows();
  },
  // each row's dates, as the blocks they stack in
  async dateBlocks() {
    const p = page({ get: () => Promise.resolve({ sessions: [session(9, { current: true, device_label: 'Chrome on macOS' }), session(5, { device_label: 'Safari on iPhone' })] }) });
    await settle();
    return p.$('account-sessions').children.map((li) => li.querySelector('.me-sub').children.map((d) => d.tagName));
  },
  async remembered() {
    const p = page({ get: () => Promise.resolve({ sessions: [session(9, { current: true, remembered: true }), session(5, { device_label: 'Safari on iPhone' })] }) });
    await settle();
    return p.rows();
  },
  // one device signed out: refused first, then gone
  async signOutOne() {
    const list = [session(9, { current: true }), session(5, { device_label: 'Safari on iPhone', public_id: 'a/b' }), session(6)];
    const sent = [];
    let answer = () => Promise.reject(Object.assign(new Error('No luck')));
    const p = page({ get: () => Promise.resolve({ sessions: list }), delete: (url) => { sent.push(url); return answer(); } });
    await settle();
    const own = p.button(0);
    const label = p.button(1).getAttribute('aria-label');
    const push = async () => {
      const button = p.button(1);
      button.focus();
      for (let i = 0; i < 2; i += 1) button.listeners.click.forEach((fn) => fn({}));
      await null; // the question's answer
      const busy = [button.textContent, button.style.width, button.getAttribute('aria-label')];
      await settle();
      return busy;
    };
    const busy = await push();
    const labelAfter = p.button(1).getAttribute('aria-label');
    const refused = { rows: p.rows().length, says: p.button(1).textContent, toasts: p.toasts.splice(0), focusKept: p.$('account-sessions').children[1].contains(p.active()) };
    answer = () => Promise.reject({ error: 'reauth_cancelled' });
    await push();
    const cancelled = { rows: p.rows().length, toasts: p.toasts.splice(0) };
    answer = () => Promise.resolve(DONE);
    await push();
    const gone = { rows: p.rows().length, toasts: p.toasts.splice(0), onNext: p.button(1) === p.active(), why: !p.$('account-revoke-why').hidden };
    p.toasts.length = 0;
    await push();
    return { own: Boolean(own), label, labelAfter, busy, sent, words: [p.asked[0], p.asked.find((a) => a.what)], refused, cancelled, gone, last: { rows: p.rows().length, focused: p.focused(), disabled: p.$('account-revoke-others').disabled, why: !p.$('account-revoke-why').hidden } };
  },
  // both ways of signing other devices out, with the question turned down
  async signOutNo() {
    const sent = [];
    const note = (url) => { sent.push(url); return Promise.resolve(DONE); };
    const p = page({ get: () => Promise.resolve({ sessions: [session(9, { current: true }), session(5)] }), delete: note, post: note }, { yes: false });
    await settle();
    p.button(1).listeners.click.forEach((fn) => fn({}));
    await settle();
    p.press('account-revoke-others');
    await settle();
    return { sent, asked: p.asked.map((a) => a.title), rows: p.rows().length };
  },
  // the first list, asked before a new password, is answered after the one asked since
  async lateList() {
    const gives = [];
    const here = session(9, { current: true });
    const p = page({ get: () => new Promise((give, fail) => gives.push({ give, fail })), post: () => Promise.resolve(DONE) });
    p.fill(OLD, NEW);
    p.fire('account-password-form', 'submit');
    await settle();
    await p.rest();
    gives[1].give({ sessions: [here] });
    await settle();
    gives[0].give({ sessions: [here, session(5), session(5)] });
    await settle();
    return p.rows().length;
  },
  // a list asked before a device was signed out still holds it
  async listBeforeSignOut() {
    const gives = [];
    const here = session(9, { current: true });
    const other = session(5);
    const p = page({
      get: () => new Promise((give) => gives.push(give)),
      post: () => Promise.resolve(DONE), delete: () => Promise.resolve(DONE),
    });
    gives[0]({ sessions: [here, other, session(5)] });
    await settle();
    p.press('account-revoke-others');
    await settle();
    p.button(1).listeners.click.forEach((fn) => fn({}));
    await settle();
    gives[1]({ sessions: [here, other] });
    await settle();
    return p.rows().length;
  },
  // what is typed in the email and password views, and what the pane's guard is told of it
  async guard() {
    const p = page({ get: () => Promise.resolve({ sessions: [] }) });
    await settle();
    const [group, how] = p.you.guards[0];
    const dirty = () => [['profile/notifications', 'profile'], ['profile/notifications', null], ['profile/notifications', 'profile/notifications'], ['profile/password', 'profile'], ['profile', 'history']]
      .map(([from, to]) => how.dirty(from, to));
    const typeEmail = (value) => { p.$('account-email').value = value; p.fire('account-email-form', 'input'); };
    const out = { group, title: how.title, body: how.body, guards: p.you.guards.length, clean: dirty() };
    typeEmail(' was@example.com ');
    out.sameEmail = dirty();
    typeEmail('new@example.com');
    out.email = dirty();
    how.discard();
    out.emailDiscarded = [p.$('account-email').value, p.$('account-submit-email').disabled, dirty()];
    p.type('account-old-password', 'x');
    out.old = dirty();
    p.type('account-old-password', '');
    p.type('account-new-password', 'y');
    out.fresh = dirty();
    how.discard();
    out.passwordDiscarded = [p.$('account-old-password').value, p.$('account-new-password').value, dirty()];
    return out;
  },
  // the hub's tiles: the latest event, and for an admin how the services stood when Settings last checked them
  async tiles() {
    const clock = (iso) => new Date(iso).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    const event = (who, hours, more) => ({ who: { name: who }, fields: [{ key: 'when' }, { key: 'when', at: at(hours) }], line_title: 'Interstellar', ...more });
    const signIn = (who, hours) => event(who, hours, { action: 'sec:login.success', is_security: true, line_title: 'Signed in', action_label: 'security' });
    // `conn` is Settings' pills as its own checks left them ([service, tone]), or null where Settings never loaded.
    async function hub(items, conn, role = 'admin', missing = []) {
      const asked = [];
      const p = page({
        get: (url) => {
          asked.push(url);
          if (url === '/api/setup/state' && !missing) return Promise.reject(new Error('down'));
          if (url === '/api/setup/state') return Promise.resolve({ ok: true, progress: { missing } });
          return Promise.resolve(url.indexOf('/api/history') === 0 ? { items } : { sessions: [] });
        },
        post: (url) => { asked.push(url); return Promise.resolve(DONE); },
      }, { tiles: role });
      (conn || []).forEach(([service, tone]) => {
        p.doc.body.appendChild(build(p.doc, ['span', { class: 'conn ' + tone, 'data-conn': service }, ['span', { 'data-conn-label': '' }, tone]]));
      });
      await p.rest();
      p.shown('profile');
      await p.rest();
      const first = asked.filter((u) => u !== '/api/users/sessions');
      p.shown('profile');
      await p.rest();
      const tile = (id) => p.$(id) && [p.$(id).textContent, p.$(id).classList.contains('is-bad')];
      return { history: tile('account-tile-history'), settings: tile('account-tile-settings'), asked: first, again: asked.length > first.length + 1 };
    }
    return {
      play: [await hub([signIn('amy', -1), event('marlowe', -2, { action: 'play', finished: true, action_label: 'finished' })], null),
        'marlowe finished Interstellar\u00a0\u00b7\u00a0' + clock(at(-2))],
      down: await hub([], [['plex', 'err'], ['openai', 'err'], ['sonarr', 'warn'], ['radarr', 'off']]),
      oneDown: await hub([signIn('amy', -1)], [['plex', 'ok'], ['sonarr', 'err'], ['sonarr', 'err']]),
      refused: await hub([], [['plex', 'err'], ['sonarr', 'err is-refused'], ['openai', 'err is-refused'], ['radarr', 'ok']]),
      oneRefused: await hub([], [['plex', 'ok'], ['openai', 'err is-refused']]),
      fine: await hub([event('amy', -30, { action: 'downloaded', action_label: 'downloaded', line_title: 'Weapons' })], [['plex', 'ok'], ['sonarr', 'ok'], ['radarr', 'off']]),
      lacking: await hub([], [['plex', 'ok']], 'admin', ['indexer']),
      stateDown: await hub([], [['plex', 'err']], 'admin', null),
      limited: await hub([], [['plex', 'ok'], ['sonarr', 'warn']]),
      testing: await hub([], [['plex', 'ok'], ['sonarr', 'untested']]),
      none: await hub([], [['plex', 'off'], ['sonarr', 'off']]),
      noVerb: await hub([event('mediaman', -2, { action: 'delete_failed', action_label: 'delete failed', line_title: 'Big Hero 6' })], null, 'viewer'),
      own: [await hub([signIn('amy', -1), signIn('rosa', -3)], null, 'viewer'), clock(at(-1))],
      someone: await hub([signIn('rosa', -3)], null, 'viewer'),
      day: new Date(at(-30)).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' }).replace(' ', '\u00a0'),
    };
  },
  // Save waits for what the rules ask; pressed before, it says what is missing
  async passwordHold() {
    const p = page({ get: () => Promise.resolve({ sessions: [] }), post: () => new Promise(() => {}) });
    await settle();
    const held = () => p.$('account-submit-password').getAttribute('aria-disabled') === 'true';
    const out = { empty: held() };
    p.fire('account-password-form', 'submit');
    out.pressed = p.says().map((id) => p.$(id).textContent);
    p.type('account-old-password', OLD);
    p.type('account-new-password', 'short');
    out.weak = held();
    p.type('account-new-password', OLD);
    out.same = held();
    p.type('account-new-password', NEW);
    out.ready = held();
    p.type('account-old-password', '');
    out.noOld = held();
    p.type('account-old-password', OLD);
    p.fire('account-password-form', 'submit');
    await settle();
    out.sending = held();
    return out;
  },
  // opening the view puts the cursor in its first field; the hub takes nothing
  async passwordFocus() {
    const p = page({ get: () => Promise.resolve({ sessions: [] }) });
    await settle();
    p.$('account-open-password').focus();
    p.shown('profile');
    const hub = p.focused();
    p.shown('profile/password');
    return [hub, p.focused()];
  },
  async passwordRule() {
    const p = page({ get: () => Promise.resolve({ sessions: [] }) });
    await settle();
    const says = () => p.$('account-password-form').querySelector('.pwd-rule-w').textContent + p.$('account-password-form').querySelector('.pwd-rule-n').textContent;
    const out = [says()];
    p.type('account-new-password', 'abc');
    out.push(says());
    p.type('account-new-password', '');
    out.push(says());
    p.type('account-new-password', 'abcd');
    p.guard().discard();
    out.push(says());
    return out;
  },
  // when it was changed last, in the view and on the hub's row
  async passwordChanged() {
    const out = [];
    for (const changed of ['', '2026-03-14T09:26:53+00:00', '2025-03-14T09:26:53+00:00']) {
      const p = page({ get: () => Promise.resolve({ sessions: [] }) }, { changed });
      await settle();
      out.push([p.sub(), p.$('account-open-password').textContent]);
    }
    return out;
  },
  // what the note under the form says of so many other sign-ins and TVs; null lists did not load
  async devicesLine() {
    const says = async (others, tvs) => {
      const list = (n, make) => (n === null ? () => Promise.reject(new Error('x')) : () => Promise.resolve(make(n)));
      const answers = { '/api/users/sessions': list(others, (n) => ({ sessions: [session(9, { current: true })].concat(Array.from({ length: n }, () => session(5))) })), '/api/tvs': list(tvs, (n) => ({ tvs: Array.from({ length: n }, (_x, i) => tvOf(i + 1, 'TV')) })) };
      const p = page({ get: (url) => answers[url]() }, { tvs: 'viewer' });
      await settle();
      return p.line();
    };
    return [await says(0, 0), await says(1, 0), await says(2, 1), await says(0, 3), await says(null, 1), await says(1, null)];
  },
  // what is drawn and said once it is saved, and what the note keeps of it
  async passwordDone() {
    const out = [];
    for (const [others, tvs, answer] of [[2, 1, { signed_out: 2, unpaired: ['<b>Den'] }], [0, 0, { signed_out: 0, unpaired: [] }], [7, 3, { signed_out: 7, unpaired: ['a', 'b', 'c'] }]]) {
      const api = tvApi(Array.from({ length: tvs }, (_x, i) => tvOf(i + 1, 'TV')), [], { post: () => Promise.resolve(answer) });
      const signIns = [session(9, { current: true, device_label: 'Safari on macOS' })].concat(Array.from({ length: others }, () => session(5, { device_label: 'Safari on iPhone' })));
      const get = (url) => (url === '/api/users/sessions' ? Promise.resolve({ sessions: signIns }) : api.get(url));
      const p = page({ ...api, get }, { tvs: 'viewer', changed: '2026-03-14T09:26:53+00:00' });
      await settle();
      p.fill(OLD, NEW);
      p.fire('account-password-form', 'submit');
      await settle();
      const done = p.$('stage').querySelector('.pwd-done');
      const row = done.querySelector('.pwd-dev-row');
      const during = { says: done.querySelector('.pwd-done-s').textContent, live: p.$('account-password-live').textContent, sub: p.$('account-password-sub').children[0].textContent, hub: p.$('account-open-password').textContent, icons: row ? row.querySelectorAll('use').map((u) => u.getAttribute('href').slice(3)).join(' ') : '', more: row && row.querySelector('.pwd-dev-n') ? row.querySelector('.pwd-dev-n').textContent : '' };
      await p.rest();
      out.push({ ...during, after: p.$('account-password-sub').textContent, faded: p.$('account-password-sub').children.filter((n) => n.tagName === 'SPAN' && !n.classList.contains('is-fresh')).map((n) => n.textContent), left: Boolean(p.$('stage').querySelector('.pwd-done')) });
    }
    return out;
  },
  async emailSave() {
    const p = page({ get: () => Promise.resolve({ sessions: [] }), patch: () => { throw new Error('sent'); } });
    await settle();
    const type = (value) => { p.$('account-email').value = value; p.fire('account-email-form', 'input'); return !p.$('account-submit-email').disabled; };
    const out = [!p.$('account-submit-email').disabled, type('new@example.com'), type(' was@example.com '), type('new')];
    p.fire('account-email-form', 'submit');
    const bad = [p.say('account-email-result'), p.$('account-email').getAttribute('aria-invalid'), p.focused()];
    p.guard().discard();
    return { out, bad, undone: [p.$('account-email').value, !p.$('account-submit-email').disabled, p.say('account-email-result')[1]] };
  },
  async onlySession() {
    const p = page({ get: () => Promise.resolve({ sessions: [session(9)] }) });
    await settle();
    return { disabled: p.$('account-revoke-others').disabled, why: !p.$('account-revoke-why').hidden };
  },
  async sessionsFail() {
    const p = page({ get: () => Promise.reject(new Error('x')), post: () => Promise.reject(new Error('No luck')) });
    await settle();
    const first = { rows: p.rows(), disabled: p.$('account-revoke-others').disabled };
    p.press('account-revoke-others');
    await settle();
    return { first, after: { focused: p.focused(), disabled: p.$('account-revoke-others').disabled, say: p.say('account-revoke-result') } };
  },
  async password() {
    let list = [session(5), session(9)];
    const sent = [];
    const p = page({
      get: () => Promise.resolve({ sessions: list }),
      post: (_url, body) => { sent.push(body); list = [session(9)]; return Promise.resolve(DONE); },
    });
    await settle();
    p.fill(OLD, NEW);
    p.$('account-submit-password').focus();
    p.fire('account-password-form', 'submit');
    p.fire('account-password-form', 'submit');
    const whileSending = p.focused();
    p.type('account-new-password', NEW);
    // leaving the view meanwhile empties nothing on its way
    p.guard().discard();
    const working = [p.$('account-password-form').querySelector('.pwd-said').textContent, p.$('account-submit-password').textContent, p.$('account-new-password').value];
    const revealedSending = revealed.splice(0);
    await settle();
    p.guard().discard();
    const drawn = Boolean(p.$('stage').querySelector('.pwd-done'));
    await p.rest();
    const out = { sent, whileSending, working, drawn, asked: p.asked, went: p.you.went, focused: p.focused(), rows: p.rows().length, toasts: p.toasts, back: !p.$('stage').querySelector('.pwd-done'), resets: p.resets(), left: [p.$('account-old-password').value, p.$('account-new-password').value], says: p.$('account-submit-password').textContent };
    revealed.splice(0);
    p.fill('x', 'short');
    p.fire('account-password-form', 'submit');
    out.revealedRefusal = revealed.splice(0);
    p.type('account-new-password', 'shorter');
    return { ...out, revealedSending, revealedEmptied: revealed.splice(0) };
  },
  // what is typed is out of the page once it is saved, and the form is whole again after
  async passwordForgotten() {
    const p = page({ get: () => Promise.resolve({ sessions: [] }), post: () => Promise.resolve(DONE) });
    await settle();
    p.fill(OLD, NEW);
    p.fire('account-password-form', 'submit');
    await settle();
    const left = [p.$('account-old-password').value, p.$('account-new-password').value];
    await p.rest();
    const form = p.$('account-password-form');
    return { left, state: [Boolean(p.$('stage').querySelector('.pwd-done')), form.inert, form.getAttribute('aria-busy')] };
  },
  // the pane's guard discards as the tick is drawn
  async passwordDiscardedAsItIsDrawn() {
    const p = page({ get: () => Promise.resolve({ sessions: [] }), post: () => Promise.resolve(DONE) });
    await settle();
    p.fill(OLD, NEW);
    p.fire('account-password-form', 'submit');
    await settle();
    p.guard().discard();
    await p.rest();
    const form = p.$('account-password-form');
    return [p.resets(), form.inert, form.getAttribute('aria-busy'), p.$('account-old-password').readOnly];
  },
  // the view holds the form ready to type in, and nothing listens to the window's size
  async passwordView() {
    const p = page({ get: () => Promise.resolve({ sessions: [] }) }, { changed: '2026-03-14T09:26:53+00:00' });
    await settle();
    p.type('account-old-password', 'x');
    return { ready: !p.$('account-submit-password').disabled && !p.$('account-old-password').readOnly, resized: page.window.resized.length };
  },
  // the form's script did not load: the rest of the pane stands
  async passwordWithout() {
    const p = page({ get: () => Promise.resolve({ sessions: [session(9)] }) }, { scripts: [] });
    await settle();
    p.$('account-email').value = 'new@example.com';
    p.fire('account-email-form', 'input');
    return { submit: p.$('account-submit-password').disabled, rows: p.rows().length, email: !p.$('account-submit-email').disabled, dirty: p.guard().dirty('profile/password', 'profile') };
  },
  // one who went to another field while it was drawn keeps their place
  async passwordLeft() {
    const p = page({ get: () => Promise.resolve({ sessions: [] }), post: () => Promise.resolve(DONE) });
    await settle();
    p.fill(OLD, NEW);
    p.fire('account-password-form', 'submit');
    await settle();
    p.$('account-email').focus();
    await p.rest();
    return [p.focused(), Boolean(p.$('stage').querySelector('.pwd-done'))];
  },
  // for each form, what an answer brings into view when the reader is still there (with the keyboard on what is around
  // the button too, as Safari leaves a clicked one), has scrolled its status out of view or under a bar, or has the keyboard in something else
  async lateAnswer() {
    const ids = { email: 'account-submit-email', password: 'account-submit-password', sessions: 'account-revoke-others' };
    const results = { email: 'account-email-result', password: 'account-password-result', sessions: 'account-revoke-result' };
    const late = async (which, refused, { top = 300, focus } = {}) => {
      let give;
      const pending = () => new Promise((resolve, reject) => { give = refused ? () => reject(Object.assign(new Error('No'), { error: 'wrong_password' })) : () => resolve(DONE); });
      const p = page({ get: () => Promise.resolve({ sessions: [session(5), session(9)] }), patch: pending, post: pending });
      await settle();
      p.$('account-email').value = 'vic@example.com';
      p.fire('account-email-form', 'input');
      revealed.splice(0);
      p.fill(OLD, NEW);
      if (which === 'sessions') { p.press(ids.sessions); await null; }
      else { p.$(ids[which]).focus(); p.fire('account-' + which + '-form', 'submit'); }
      const onPress = revealed.splice(0).map(([id]) => id).join() === ids[which];
      p.$(which === 'sessions' ? results[which] : ids[which]).getBoundingClientRect = () => ({ top, bottom: top + 20 });
      if (focus === 'around') p.$('main-content').focus();
      else if (focus) p.$(which === 'email' ? 'account-old-password' : 'account-email').focus();
      give();
      await settle();
      await p.rest();
      const field = refused && { email: 'account-email', password: 'account-old-password' }[which];
      const shown = field ? [field, which === 'email' ? results[which] : field + '-why'].join() : results[which];
      const answered = revealed.splice(0).map(([id]) => id).join();
      const moved = answered === '' ? false : answered === shown || answered;
      return [onPress, moved, refused ? (field && p.focused() === field) || false : p.focused(), Boolean(p.$(field === 'account-old-password' ? field + '-why' : results[which]).textContent) || p.toasts.length > 0 || Boolean(p.$('account-password-live').textContent)];
    };
    const each = async (which, refused) => ({
      there: await late(which, refused),
      around: await late(which, refused, { focus: 'around' }),
      below: await late(which, refused, { top: 700 }),
      above: await late(which, refused, { top: -300 }),
      underTheBottomBar: await late(which, refused, { top: 540 }),
      underTheTopBar: await late(which, refused, { top: 20 }),
      elsewhere: await late(which, refused, { focus: 'elsewhere' }),
    });
    return {
      email: await each('email'), password: await each('password'), sessions: await each('sessions'),
      sessionsRefused: await each('sessions', true),
      emailRefused: await each('email', true), passwordRefused: await each('password', true),
    };
  },
  // where each refusal of a new password is said, and where the cursor goes
  async passwordRefusals() {
    const refuse = async (fill, error, { again } = {}) => {
      const p = page({ get: () => Promise.resolve({ sessions: [] }), post: () => Promise.reject(error) });
      await settle();
      p.fill(fill.old, fill.new);
      p.$('account-submit-password').focus();
      if (again) {
        p.fire('account-password-form', 'submit');
        await settle();
        p.$('account-old-password').value = '';
      }
      revealed.splice(0);
      p.fire('account-password-form', 'submit');
      await settle();
      const said = p.says();
      const red = p.$('account-password-form').querySelectorAll('.pwd-rule').filter((r) => r.classList.contains('is-bad')).map((r) => r.getAttribute('data-rule'));
      const out = { said, red, words: said.map((id) => p.$(id).textContent).join(), focused: p.focused(), kept: p.$('account-new-password').value === fill.new, busy: p.$('account-password-form').getAttribute('aria-busy'), last: revealed.splice(0).slice(-2).map(([id]) => id) };
      p.type('account-old-password', 'typed');
      p.type('account-new-password', 'typed');
      return { ...out, typed: p.says() };
    };
    const failure = (error, issues, rules) => Object.assign(new Error('No'), { error, issues, data: { rules } });
    const good = { old: OLD, new: NEW };
    return {
      old: await refuse({ ...good, old: '' }), new: await refuse({ ...good, new: 'short' }), known: await refuse({ old: NEW, new: NEW }),
      wrong: await refuse(good, failure('wrong_password')),
      weak: await refuse(good, failure('weak_password', ['a digit'], ['common'])),
      same: await refuse(good, failure('same_password', undefined, ['same'])),
      limit: await refuse(good, failure('too_many_requests')),
      unknown: await refuse(good, failure('forbidden')),
      cancelled: await refuse(good, failure('reauth_cancelled')),
      // the status still says the limit, and the field was emptied by what fires no input event
      afterLimit: await refuse(good, failure('too_many_requests'), { again: true }),
    };
  },
  // how the focus goes to the list of sign-ins once the others are signed out
  async focusOnTheList() {
    let list = [session(5), session(9)];
    const p = page({
      get: () => Promise.resolve({ sessions: list }),
      post: () => { list = [session(9)]; return Promise.resolve(DONE); },
    });
    await settle();
    let how = null;
    p.$('account-sessions').focus = (opts) => { how = opts || {}; };
    p.press('account-revoke-others');
    await settle();
    return how;
  },
  async toldOfPassword() {
    const out = [];
    for (const refused of [false, true]) {
      const p = page({ get: () => Promise.resolve({ sessions: [] }), patch: () => (refused ? Promise.reject(new Error('no')) : Promise.resolve({})) });
      await settle();
      p.$('account-email').value = 'vic@example.com';
      p.fire('account-email-form', 'submit');
      const during = p.told.length;
      await settle();
      out.push([during, p.told]);
    }
    return out;
  },
  // someone with no email who sends the field empty is asked for one, not told it cannot be removed
  // Safari leaves the focus on the panel round the form when Save is pressed: it ends in the field.
  // Nowhere, or on another element round the form, stays where it is.
  async emailPressedWithoutFocus() {
    const out = {};
    for (const where of ['panel', 'body', 'main', 'other']) {
      const p = page({ get: () => Promise.resolve({ sessions: [] }), patch: () => Promise.resolve(DONE) });
      const main = p.$('main-content');
      const panel = main.parentNode.insertBefore(main.ownerDocument.createElement('section'), main);
      panel.className = 'you__panel';
      panel.setAttribute('tabindex', '-1');
      panel.appendChild(main);
      const other = p.$('account-sessions');
      other.setAttribute('tabindex', '-1');
      ({ panel, body: null, main, other })[where]?.focus();
      p.$('account-email').value = 'new@example.com';
      p.fire('account-email-form', 'submit');
      await settle();
      const kept = p.focused();
      p.$('account-email').value = 'was@example.com';
      p.fire('account-email-form', 'input');
      out[where] = [kept, p.focused()];
    }
    return out;
  },
  async emailNeverSet() {
    const sent = [];
    const p = page({ get: () => Promise.resolve({ sessions: [] }), patch: (url, body) => { sent.push(body); return Promise.resolve(DONE); } }, { email: '' });
    p.$('account-email').value = '  ';
    p.fire('account-email-form', 'submit');
    await settle();
    return { sent, said: p.say('account-email-result') };
  },
  async email() {
    const sent = [];
    let answer = () => Promise.resolve(DONE);
    const p = page({
      get: () => Promise.resolve({ sessions: [] }),
      patch: (url, body) => { sent.push([url, body]); return answer(); },
    });
    const focus = [];
    const save = async (value) => {
      p.$('account-email').value = value;
      p.$('account-submit-email').focus();
      p.fire('account-email-form', 'submit');
      p.fire('account-email-form', 'submit');
      focus.push(p.focused());
      await settle();
      focus.push(p.focused());
      return p.say('account-email-result').concat(p.toasts.splice(0), p.$('account-submit-email').disabled);
    };
    const saved = await save(' vic@example.com ');
    p.fire('account-email-form', 'input');
    const typed = p.say('account-email-result')[1];
    const removed = await save('');
    answer = () => Promise.reject(new Error('Not an email address'));
    const refused = await save('nope@example.com');
    answer = () => Promise.reject({ error: 'reauth_cancelled' });
    const cancelled = await save('later@example.com');
    return { sent, focus, saved, typed, removed, refused, cancelled };
  },
  // the switch as first drawn, pressed twice at once, refused, and with its answer lost
  async history() {
    const stored = { enabled: true, available: true };
    const sent = [];
    let put = (body) => { stored.enabled = body.enabled; return Promise.resolve({}); };
    let get = () => Promise.resolve({ ...stored });
    const p = page({
      get: (url) => (url === '/api/search/assist/history' ? get() : Promise.resolve({ sessions: [] })),
      put: (url, body) => { sent.push([url, body.enabled]); return put(body); },
    }, { ai: true });
    const hiddenAtFirst = p.$('account-ai').hidden;
    await settle();
    const state = () => [p.$('account-history').getAttribute('aria-checked'), p.$('account-history').classList.contains('on')];
    const push = async () => {
      p.press('account-history');
      p.press('account-history');
      const during = state();
      await settle();
      return { during, after: state(), toasts: p.toasts.splice(0), focused: p.focused(), busy: p.$('account-history').getAttribute('aria-disabled') };
    };
    const first = { hiddenAtFirst, hidden: p.$('account-ai').hidden, state: state() };
    const off = await push();
    const good = put;
    put = () => Promise.reject(new Error('No luck'));
    const refused = await push();
    get = () => Promise.reject(new Error('gone'));
    const offline = await push();
    get = () => Promise.resolve({ ...stored });
    put = (body) => { good(body); return Promise.reject(new Error('lost')); };
    const lost = await push();
    return { first, off, refused, offline, lost, sent };
  },
  // Ask AI as I type: pressed and saved, then pressed and refused
  async autoAsk() {
    const sent = [];
    let put = () => Promise.resolve({});
    const p = page({
      get: (url) => Promise.resolve(url === '/api/search/assist/history' ? { enabled: true, available: true } : { sessions: [] }),
      put: (url, body) => { sent.push([url, body]); return put(); },
    }, { ai: true });
    let loads = 0;
    page.window.MMWatch = { ask: { load: () => { loads += 1; } } };
    await settle();
    const state = () => [p.$('account-auto').getAttribute('aria-checked'), p.$('account-auto').classList.contains('on')];
    const push = async () => {
      p.press('account-auto');
      p.press('account-auto');
      const during = state();
      await settle();
      return { during, after: state(), loads, toasts: p.toasts.splice(0), busy: p.$('account-auto').getAttribute('aria-disabled') };
    };
    const on = await push();
    put = () => Promise.reject(new Error('No luck'));
    const refused = await push();
    return { on, refused, sent };
  },
  // Show Tonight in search: drawn as the account says, then pressed and saved
  async tonightSwitch() {
    const sent = [];
    const p = page({
      get: (url) => Promise.resolve(url === '/api/search/assist/history' ? { enabled: true, available: true, tonight: false } : { sessions: [] }),
      put: (url, body) => { sent.push([url, body]); return Promise.resolve({}); },
    }, { ai: true });
    let loads = 0;
    page.window.MMWatch = { ask: { load: () => { loads += 1; } } };
    await settle();
    const state = () => p.$('account-tonight').getAttribute('aria-checked');
    const drawn = state();
    p.press('account-tonight');
    await settle();
    return { drawn, after: state(), sent, loads };
  },
  async historyHidden() {
    const hidden = async (get) => {
      const p = page({ get: (url) => (url === '/api/search/assist/history' ? get() : Promise.resolve({ sessions: [] })) }, { ai: true });
      await settle();
      return p.$('account-ai').hidden;
    };
    return [await hidden(() => Promise.resolve({ enabled: true, available: false })), await hidden(() => Promise.reject(new Error('x')))];
  },
  async clearSearches() {
    const run = async (yes, answer) => {
      const sent = [];
      const p = page({
        get: (url) => Promise.resolve(url === '/api/search/assist/history' ? { enabled: true, available: true } : { sessions: [] }),
        delete: (url) => { sent.push(url); return answer(); },
      }, { ai: true, yes });
      await settle();
      p.press('account-clear-searches');
      await settle();
      return { asked: p.asked.length, sent, left: Object.keys(p.session), toasts: p.toasts, says: p.$('account-clear-searches').textContent, busy: p.$('account-clear-searches').getAttribute('aria-disabled') };
    };
    return {
      no: await run(false, () => Promise.resolve({})),
      yes: await run(true, () => Promise.resolve({})),
      failed: await run(true, () => Promise.reject(new Error('No luck'))),
    };
  },
  // the hub's rows say what their views hold
  async hub() {
    const signIns = [session(9, { current: true }), session(5)];
    const p = page({ ...tvApi([tvOf(1, 'TV')], []), get: (url) => (url === '/api/users/sessions' ? Promise.resolve({ sessions: signIns }) : tvApi([tvOf(1, 'TV')], []).get(url)), patch: () => Promise.resolve({}) }, { tvs: 'viewer' });
    await settle();
    const out = { devices: p.$('account-row-devices').textContent };
    const save = async (value) => {
      p.$('account-email').value = value;
      p.fire('account-email-form', 'submit');
      await settle();
      return [p.$('account-row-email').textContent, p.$('account-head-email').textContent, p.$('account-head-email').hidden];
    };
    out.saved = await save('vic@example.com');
    out.removed = await save('');
    return out;
  },
  // Sign out is asked first, and only a yes sends the form: by nav.js's log-out, which folds the pane away
  async logout() {
    const run = async (yes, leaving = false) => {
      const p = page({ get: () => Promise.resolve({ sessions: [] }) }, { yes });
      await settle();
      if (leaving) p.doc.documentElement.classList.add('is-leaving');
      const pane = p.doc.body.appendChild(build(p.doc, ['div', { class: 'you__panel', id: 'pane' }]));
      pane.appendChild(p.root);
      const form = p.$('account-logout');
      let sent = 0;
      const folded = [];
      form.submit = () => { sent += 1; };
      page.window.MM.logOut = (what, panel) => { if (what === form) sent += 1; folded.push(panel && panel.id); };
      let stopped = false;
      form.listeners.submit.forEach((fn) => fn({ preventDefault() { stopped = true; } }));
      await settle();
      return { stopped, sent, folded, asked: p.asked.map((a) => a.title), leave: p.asked.map((a) => a.leave) };
    };
    return { no: await run(false), yes: await run(true), leaving: await run(true, true) };
  },
  // the script run again once its fragment is in, as the pane loads it, wires nothing twice
  async again() {
    let asked = 0;
    const p = page({ get: () => { asked += 1; return Promise.resolve({ sessions: [] }); } });
    await settle();
    p.run('account.js');
    await settle();
    return { asked, guards: p.you.guards.length, mounted: p.root.getAttribute('data-mounted') };
  },
  // every save and refusal of the pane scrolls within its view, never the window
  async noWindowScroll() {
    let list = [session(5), session(9)];
    let fail = false;
    const p = page({
      get: () => Promise.resolve({ sessions: list }),
      post: (url) => { if (fail) return Promise.reject(Object.assign(new Error('No'), { error: 'wrong_password' })); list = [session(9)]; return Promise.resolve(DONE); },
      patch: () => (fail ? Promise.reject(new Error('No')) : Promise.resolve({})),
      delete: () => Promise.resolve({}),
    });
    await settle();
    let opened = 0;
    p.rows_().openInView = () => { opened += 1; };
    revealedNodes.splice(0);
    for (const refused of [false, true]) {
      fail = refused;
      p.$('account-email').value = refused ? 'nope' : 'vic@example.com';
      p.$('account-submit-email').focus();
      p.fire('account-email-form', 'submit');
      p.fill(OLD, NEW);
      p.$('account-submit-password').focus();
      p.fire('account-password-form', 'submit');
      await p.rest();
    }
    p.press('account-revoke-others');
    await p.rest();
    const outside = revealedNodes.filter(Boolean);
    return { window: page.window.scrolled, opened, revealed: revealedNodes.length, outside };
  },

  // a switch moves at once, is saved on its own, takes the server's answer, and goes back where it was when refused
  async notifySwitches() {
    const sent = [];
    let answer = (body) => Promise.resolve({ ok: true, weekly: false, ready: true, updates: true, email: 'was@example.com', ...body });
    const p = page({ get: () => Promise.resolve({ sessions: [] }), patch: (url, body) => { sent.push([url, body]); return answer(body); } });
    await settle();
    const sw = (key) => p.doc.querySelector('[data-notify="' + key + '"]');
    const state = () => ['weekly', 'ready', 'updates'].map((k) => sw(k).getAttribute('aria-checked')).join() + ' | ' + p.$('account-row-email').textContent;
    const start = state();
    sw('weekly').listeners.click.forEach((fn) => fn({}));
    const before = [sw('weekly').getAttribute('aria-checked'), sw('weekly').getAttribute('aria-disabled'), p.$('account-row-email').textContent];
    sw('weekly').listeners.click.forEach((fn) => fn({}));
    await settle();
    const done = [state(), p.$('account-notify-saved').classList.contains('is-shown'), p.$('account-notify-saved').lastElementChild.textContent, sw('weekly').getAttribute('aria-disabled')];
    answer = () => Promise.reject(new Error('The mail server did not answer.'));
    sw('ready').listeners.click.forEach((fn) => fn({}));
    const optimistic = sw('ready').getAttribute('aria-checked');
    await settle();
    return { start, sent, before, done, optimistic, refused: [state(), p.toasts] };
  },
  // Two switches pressed before either answer: an older answer arriving last does not undo the newer one.
  async notifyOutOfOrder() {
    const pending = [];
    const p = page({
      get: () => Promise.resolve({ sessions: [] }),
      patch: (url, body) => new Promise((resolve) => pending.push({ body, resolve })),
    });
    await settle();
    const sw = (key) => p.doc.querySelector('[data-notify="' + key + '"]');
    const state = () => ['weekly', 'ready', 'updates'].map((k) => sw(k).getAttribute('aria-checked')).join() + ' | ' + p.$('account-row-email').textContent;
    sw('weekly').listeners.click.forEach((fn) => fn({}));
    sw('ready').listeners.click.forEach((fn) => fn({}));
    const busy = [sw('weekly').getAttribute('aria-disabled'), sw('ready').getAttribute('aria-disabled')];
    pending[1].resolve({ ok: true, weekly: true, ready: false, updates: true, email: 'was@example.com' });
    await settle();
    const newer = state();
    pending[0].resolve({ ok: true, weekly: false, ready: true, updates: true, email: 'was@example.com' });
    await settle();
    return {
      busy, newer, after: state(),
      free: [sw('weekly').getAttribute('aria-disabled'), sw('ready').getAttribute('aria-disabled')],
      saved: [p.$('account-notify-saved').classList.contains('is-shown'), p.$('account-notify-saved').lastElementChild.textContent],
    };
  },
  // no address: the switches are off and cannot be pressed; the first address saved turns them on with the server's choices
  async notifyFirstEmail() {
    const sent = [];
    const p = page({
      get: (url) => Promise.resolve(url === '/api/users/me/notifications' ? { weekly: true, ready: true, updates: false, email: 'vic@example.com' } : { sessions: [] }),
      patch: (url, body) => { sent.push([url, body]); return Promise.resolve(DONE); },
    }, { email: '' });
    await settle();
    const sw = (key) => p.doc.querySelector('[data-notify="' + key + '"]');
    const off = sw('weekly').disabled;
    p.$('account-email').value = 'vic@example.com';
    p.fire('account-email-form', 'submit');
    await settle();
    return {
      off, sent: sent.map((x) => x[0]), toasts: p.toasts,
      on: [sw('weekly').disabled, sw('weekly').getAttribute('aria-checked'), sw('updates').getAttribute('aria-checked'), p.$('account-row-email').textContent, p.$('account-notify-why').textContent, p.$('account-email-sub').textContent],
    };
  },
  // a new address that waits for its link leaves the one in use, and can be sent again or dropped
  async emailPending() {
    const sent = [];
    const p = page({
      get: () => Promise.resolve({ sessions: [] }),
      patch: (url, body) => { sent.push(['patch', url, body.email]); return Promise.resolve({ ok: true, pending: body.email }); },
      post: (url) => { sent.push(['post', url]); return Promise.resolve({ ok: true, pending: 'new@example.com' }); },
      delete: (url) => { sent.push(['delete', url]); return Promise.resolve(DONE); },
    });
    await settle();
    const row = () => [p.$('account-email-pending').hidden, p.$('account-email-pending-to').textContent];
    p.$('account-email').value = 'new@example.com';
    p.fire('account-email-form', 'input');
    p.fire('account-email-form', 'submit');
    await settle();
    const asked = { field: p.$('account-email').value, head: p.$('account-head-email').textContent, row: row(), save: p.$('account-submit-email').disabled, toast: p.toasts.slice(-1)[0] };
    p.press('account-email-resend');
    await settle();
    const resent = { row: row(), toast: p.toasts.slice(-1)[0] };
    p.press('account-email-cancel');
    await settle();
    return { asked, resent, cancelled: { row: row(), focused: p.focused(), toast: p.toasts.slice(-1)[0] }, sent };
  },
  // the pane was made with no web address; one is saved in Settings, and the pane is shown again
  async webAddressSaved() {
    const p = page({ get: () => Promise.resolve({ sessions: [] }) }, { email: '' });
    const sub = p.$('account-email-sub');
    sub.textContent = 'No email can be saved until mediaman has a web address.';
    sub.removeAttribute('data-live');
    p.$('account-notify-why').setAttribute('data-no-address', '');
    let saved = false;
    let reads = 0;
    page.window.fetch = () => { reads += 1; return Promise.resolve({ ok: true, redirected: false, text: () => Promise.resolve('') }); };
    page.ctx.DOMParser = class {
      parseFromString() {
        const doc = makeDocument();
        doc.body.append(
          build(doc, ['div', { id: 'account-email-sub', ...(saved ? { 'data-live': '' } : {}) }, saved ? 'Add the address you want these sent to.' : 'Still none.']),
          build(doc, ['p', { id: 'account-notify-why', ...(saved ? {} : { 'data-no-address': '' }) }]));
        return doc;
      }
    };
    const look = () => [sub.textContent, p.$('account-notify-why').textContent, p.$('account-row-email').textContent, reads];
    await settle();
    p.shown('profile/notifications');
    p.shown('profile/notifications');
    await settle();
    const before = look();
    saved = true;
    p.shown('profile/notifications');
    await settle();
    const after = look();
    p.shown('profile');
    await settle();
    return { before, after, reads };
  },
  // changing an address keeps the switches as they were
  async notifyChangedEmail() {
    const p = page({ get: () => Promise.resolve({ sessions: [] }), patch: () => Promise.resolve(DONE) });
    await settle();
    p.$('account-email').value = 'other@example.com';
    p.fire('account-email-form', 'submit');
    await settle();
    return [p.doc.querySelectorAll('[data-notify]').map((b) => b.getAttribute('aria-checked')), p.$('account-row-email').textContent, p.toasts];
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)));
