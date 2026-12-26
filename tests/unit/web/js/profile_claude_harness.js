// Runs the real profile-claude.js against the fake DOM and prints one scenario's outcome as JSON.
// Usage: node profile_claude_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, settle, click, Node } = require('./fake_dom.js');

Node.prototype.click = function () { click(this.ownerDocument, this); };

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const START = Date.UTC(2026, 5, 1, 12);
// The server's clock is an hour ahead of this browser's.
const SKEW = 3600e3;
const ADDRESS = 'https://films.example.com/mcp';

function page({ address = ADDRESS, admin = false, running = false, given = true, hash = '' } = {}) {
  let now = START;
  const iso = (ms) => new Date(ms + SKEW).toISOString();
  const server = { open: running, ends: running ? now + 600e3 : null, connected: null, address };
  const state = () => ({
    open: server.open && server.ends > now, ends_at: server.ends && iso(server.ends), now: iso(now),
    connected: server.connected, address: server.address,
  });
  const doc = makeDocument();
  doc.readyState = 'complete';
  doc.body.appendChild(build(doc, ['button', { 'data-you-back': '' }]));
  doc.body.appendChild(build(doc, ['div', { 'data-you-group': 'profile' },
    ['div', { id: 'account-apps-list' },
      ['button', { id: 'account-row-claude', 'data-claude-row': '', ...(admin ? { 'data-admin': '' } : {}) },
        ['span', { class: 'yo-row__ico' }],
        ['span', { class: 'yo-row__label' }, ['span', { 'data-claude-name': '' }, 'Connect Claude'],
          ['span', { class: 'yo-row__sub', 'data-claude-sub': '' }, 'Ask Claude to find and play things here']],
        ['span', { class: 'yo-row__chev' }]]],
    ['div', { id: 'claude-window' }, ['span', { id: 'claude-left' }], ['b', { id: 'claude-head' }], ['span', { id: 'claude-line' }]],
    ['span', { id: 'claude-said' }],
    ['ol', { id: 'claude-steps' }, ['code', { id: 'claude-address' }], ['button', { id: 'claude-copy' }, 'Copy']],
    ['p', { id: 'claude-note' }],
    ['button', { id: 'claude-stop' }, 'Stop']]));
  const $ = (id) => doc.getElementById(id);
  const sent = [];
  const asked = [];
  const toasts = [];
  const went = [];
  const said = [];
  const shown = (view) => (doc.listeners['mm:you-shown'] || []).forEach((fn) => fn({ detail: { group: 'profile', view } }));
  const api = {
    get: () => Promise.resolve(state()),
    post: () => {
      sent.push('POST');
      Object.assign(server, { open: true, ends: now + 600e3, connected: null });
      return Promise.resolve(state());
    },
    delete: () => {
      sent.push('DELETE');
      Object.assign(server, { open: false, ends: null });
      return Promise.resolve(state());
    },
    poll: (ask) => ask,
    messageOf: (e, d) => d,
  };
  const reauth = {
    run: (fn, words) => {
      asked.push(words.what);
      return given ? fn() : Promise.reject({ error: 'reauth_cancelled' });
    },
  };
  const you = { go: (to, opts) => { went.push(opts && opts.replace ? to + ' (in its place)' : to); shown(to); } };
  doc.querySelector('[data-you-back]').addEventListener('click', () => { went.push('back'); shown('profile'); });
  const MM = { api, reauth, you };
  let interval = null;
  const timers = [];
  class FixedDate extends Date { static now() { return now; } }
  const ctx = vm.createContext({
    document: doc, MM, window: { MM, location: { hash } }, navigator: {},
    UIFeedback: { toast: (text) => toasts.push(text), error: (text) => toasts.push('error: ' + text) },
    Date: FixedDate,
    setTimeout: (fn) => timers.push(fn),
    setInterval: (fn) => { interval = fn; return 1; },
    clearInterval: () => { interval = null; },
  });
  ['core/dom.js', 'profile-claude.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));

  const row = () => doc.querySelector('[data-claude-row]');
  const flushTimers = () => {
    timers.splice(0).forEach((fn) => fn());
    const words = $('claude-said').textContent;
    if (words && said[said.length - 1] !== words) said.push(words);
  };
  async function rest() {
    await settle();
    flushTimers();
  }
  return {
    $, doc, server, sent, asked, toasts, went, said, shown, rest, row,
    async press(el) { click(doc, el); await rest(); },
    async show(view) { shown(view); await rest(); },
    // The seconds go by one at a time, as the pane's own timer counts them.
    async pass(seconds) {
      for (let i = 0; i < seconds; i += 1) {
        now += 1000;
        if (interval) interval();
        await rest();
      }
    },
    // The browser's clock alone moves on, as when a phone has slept.
    async sleep(seconds) { now += seconds * 1000; await this.pass(1); },
    view: () => ({
      left: $('claude-left').textContent,
      head: $('claude-head').textContent,
      over: $('claude-window').classList.contains('is-over'),
      steps: $('claude-steps').hidden === false,
      button: $('claude-stop').textContent,
      address: $('claude-address').textContent,
    }),
    line: () => row().textContent,
  };
}

const scenarios = {
  async pressStarts() {
    const p = page();
    await p.show('profile');
    await p.press(p.row());
    const view = p.view();
    await p.show('profile');
    return { sent: p.sent, asked: p.asked, went: p.went, view, said: p.said, line: p.line() };
  },
  async givenUp() {
    const p = page({ admin: true, given: false });
    await p.show('profile');
    await p.press(p.row());
    return { sent: p.sent, went: p.went, toasts: p.toasts, line: p.line() };
  },
  // A reload, a link and Back all show the view with no press.
  async byAddress() {
    const out = {};
    const reload = page();
    await reload.show('profile/claude');
    out.reload = { sent: reload.sent, asked: reload.asked, went: reload.went };
    const link = page();
    await link.show('profile');
    await link.show('profile/claude');
    out.link = { sent: link.sent, asked: link.asked, went: link.went };
    const back = page();
    await back.show('profile');
    await back.press(back.row());
    await back.show('profile');
    await back.pass(601);
    back.went.length = 0;
    await back.show('profile/claude');
    out.back = { posts: back.sent.length, went: back.went };
    const running = page({ running: true });
    await running.show('profile/claude');
    out.running = { sent: running.sent, went: running.went, view: running.view() };
    return out;
  },
  async counting() {
    const p = page();
    await p.show('profile');
    await p.press(p.row());
    await p.sleep(120);
    const slept = p.view().left;
    await p.show('profile');
    const line = p.line();
    await p.press(p.row());
    const again = { sent: p.sent.slice(), went: p.went.slice(-1)[0], left: p.view().left };
    await p.pass(478);
    return { slept, line, again, said: p.said, last: p.view().left };
  },
  async over() {
    const p = page();
    await p.show('profile');
    await p.press(p.row());
    await p.sleep(600);
    const over = p.view();
    await p.press(p.$('claude-stop'));
    return { over, said: p.said, sent: p.sent, asked: p.asked, again: p.view() };
  },
  async stop() {
    const p = page();
    await p.show('profile');
    await p.press(p.row());
    await p.press(p.$('claude-stop'));
    return { sent: p.sent, toasts: p.toasts, went: p.went, line: p.line() };
  },
  // Profile opened by a link to the row, then come back to.
  async linkedToRow() {
    const scrolled = [];
    const out = {};
    for (const [name, hash] of [['linked', '#account-row-claude'], ['plain', '']]) {
      const p = page({ hash });
      p.row().scrollIntoView = () => scrolled.push(name);
      await p.show('profile');
      await p.show('profile/password');
      await p.show('profile');
      out[name] = { sent: p.sent, focused: p.doc.activeElement === p.row() };
    }
    return { scrolled, ...out };
  },
  // Claude connects, and Stop is pressed before the page has asked again.
  async stopAfterConnected() {
    const p = page();
    await p.show('profile');
    await p.press(p.row());
    p.server.connected = 'abc';
    await p.press(p.$('claude-stop'));
    return { sent: p.sent, toasts: p.toasts, went: p.went };
  },
  async connected() {
    const p = page();
    await p.show('profile');
    await p.press(p.row());
    // Allowed, and Claude has not collected it yet: the time is spent and nothing is connected.
    p.server.open = false;
    await p.pass(6);
    const waiting = { went: p.went.slice(), view: p.view() };
    p.server.connected = 'abc';
    await p.pass(9);
    return { waiting, went: p.went, toasts: p.toasts };
  },
  async stoppedElsewhere() {
    const p = page();
    await p.show('profile');
    await p.press(p.row());
    Object.assign(p.server, { open: false, ends: null });
    await p.pass(6);
    return { went: p.went, toasts: p.toasts };
  },
  async noAddress() {
    const out = {};
    for (const admin of [true, false]) {
      const p = page({ address: null, admin });
      await p.show('profile');
      await p.press(p.row());
      const link = p.row().querySelector('a');
      out[admin ? 'admin' : 'viewer'] = {
        line: p.line(), link: link && link.getAttribute('href'), tag: p.row().tagName,
        sent: p.sent, asked: p.asked, went: p.went,
      };
    }
    return out;
  },
};

scenarios[process.argv[2]]().then((out) => process.stdout.write(JSON.stringify(out)));
