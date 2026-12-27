// Runs the real Settings scripts as the pane loads them, after its fragment is in the page, against
// the fake DOM with the shell's API stubbed. Prints the outcome of one scenario as JSON.
// Usage: node settings_pane_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, settle } = require('./fake_dom');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

Node.prototype.click = function () { click(this.ownerDocument, this); };
// A browser can neither scroll to nor focus what is inside the pane's view until the pane shows it.
const hidden = (n) => !n.ownerDocument.live && !!n.closest('.you-view');
Node.prototype.scrollIntoView = function () { if (!hidden(this)) this.ownerDocument.revealed.push(this.id); };
// What was scrolled by hand: only the section's body, as scrolling a card into view would move the views.
Node.prototype.scrollTo = function () { if (!hidden(this)) this.ownerDocument.scrolled.push(this.className); };
Node.prototype.focus = function () { if (!hidden(this)) this.ownerDocument.activeElement = this; };
// Each animation asked for, by the element's class, its frames and its timing.
const animations = [];
Node.prototype.animate = function (frames, opts) { animations.push({ el: this.className, frames, opts }); return { cancel() {} }; };

const link = (sec) => ['li', {}, ['a', { class: 'stx-link', href: '/?you=settings/' + sec, 'data-sec': sec }, sec]];

// The fragment as the server sends it, cut down to what these scenarios touch.
function fragment() {
  return ['div', { 'data-you-group': 'settings' },
    ['div', { class: 'you-view', 'data-view': 'settings', 'data-title': 'Settings' },
      ['div', { class: 'setg-pg stx', 'data-stx': '' },
        ['nav', { class: 'stx__nav' }, ['ul', { class: 'stx-list' }, link('overview'), link('connections'), link('ai'), link('users')]],
        ['div', { class: 'stx__body' },
          ['section', { class: 'stx-sec', 'data-sec': 'overview', 'data-title': 'Overview' }, ['div', { class: 'setg-block', id: 'setg-overview' }]],
          ['section', { class: 'stx-sec', 'data-sec': 'connections', 'data-title': 'Connections' },
            ['div', { class: 'setg-block', id: 'setg-connections' },
              ['input', { id: 'base_url', type: 'text' }],
              ['p', {}, ['a', { href: '#intg-openai' }, 'OpenAI key']],
              ['div', { class: 'intg-card is-collapsed', id: 'intg-plex' },
                ['div', { class: 'intg-card-hd', 'data-intg-toggle': '' },
                  ['h3', {}, ['button', { class: 'intg-fold', 'aria-expanded': 'false', 'aria-controls': 'intg-body-plex' }, 'Plex']]],
                ['div', { class: 'intg-card-bd', id: 'intg-body-plex' }, ['input', { id: 'plex_url', type: 'text' }]]]]],
          ['section', { class: 'stx-sec', 'data-sec': 'ai', 'data-title': 'AI' },
            ['div', { class: 'setg-block', id: 'setg-ai' },
              ['div', { class: 'intg-card is-collapsed', id: 'intg-ai' },
                ['div', { class: 'intg-card-hd', 'data-intg-toggle': '' },
                  ['h3', {}, ['button', { class: 'intg-fold', 'aria-expanded': 'false', 'aria-controls': 'intg-body-ai' }, 'OpenAI']]],
                ['div', { class: 'intg-card-bd', id: 'intg-body-ai' }, ['input', { id: 'openai_model', type: 'text' }]]]]],
          ['section', { class: 'stx-sec', 'data-sec': 'users', 'data-title': 'Users & Access' }, ['div', { class: 'setg-block', id: 'setg-users' }]]]],
      ['div', { class: 'stx-save', id: 'setg-savebar' },
        ['b', { class: 'sb-msg' }, 'Unsaved changes'], ['span', { id: 'save-status' }],
        ['button', { id: 'btn-discard' }], ['button', { id: 'btn-save' }]]]];
}

function pane(opts) {
  opts = opts || {};
  const doc = makeDocument();
  doc.readyState = 'complete';
  doc.revealed = [];
  doc.scrolled = [];
  const p = { doc, gone: [], guards: {}, said: [], shown: 'settings', wide: !!opts.wide, widths: [], sent: [] };
  // Watch is the page under the pane: its search box is outside the fragment.
  doc.body.appendChild(build(doc, ['input', { id: 'search-input', type: 'search' }]));
  const location = { pathname: '/', search: '?you=' + (opts.at || 'settings'), hash: '', href: '' };
  location.href = location.pathname + location.search;
  const emit = (type, detail) => (doc.listeners[type] || []).forEach((fn) => fn({ type, detail }));
  const ctx = {
    document: doc, console, Promise, JSON, Object, Array, String, URLSearchParams,
    location,
    setTimeout: (fn) => { fn(); return 0; }, clearTimeout: () => {},
    requestAnimationFrame: (fn) => { fn(); return 0; },
    matchMedia: (q) => ({
      get matches() { return q.includes('min-width') ? p.wide : q.includes('reduce') ? !!opts.calm : false; },
      addEventListener: (type, fn) => { if (q.includes('min-width')) p.widths.push(fn); },
    }),
    addEventListener: () => {},
    getComputedStyle: () => ({ getPropertyValue: (k) => (k === '--ease-push' ? 'cubic-bezier(.32, .72, 0, 1)' : '') }),
    fetch: (url) => { p.sent.push(url); return Promise.resolve({ status: 401, ok: false, statusText: 'Unauthorized', json: () => Promise.resolve({}) }); },
    UIFeedback: { error: (m) => p.said.push(m), toast: () => {}, confirm: () => Promise.resolve(true) },
    MM: {
      you: {
        shown: (group) => p.shown === group,
        scroller: (view) => view,
        go: (to) => {
          p.gone.push(to);
          location.search = '?you=' + to;
          emit('mm:you-shown', { group: to.split('/')[0], view: to });
        },
        close: () => {},
        guard: (group, o) => { p.guards[group] = o; },
        insert: () => {},
      },
      reauth: { run: (f) => f() },
      dom: { placed() {}, moving: () => () => {}, fold: () => {} },
    },
  };
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance;
  vm.createContext(ctx);
  require('./fake_reach')(ctx);
  const load = (f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx);
  load('core/api.js');
  // Another part of Watch holding edits of its own, loaded before Settings.
  if (opts.elsewhere) ctx.MM.api.hasUnsavedChanges = () => true;
  doc.body.appendChild(build(doc, fragment()));
  ['settings/savebar.js', 'settings/toggles.js', 'settings/connections.js', 'settings/sections.js'].forEach(load);
  ctx.MM.settings.rows = { open: (b) => b.classList.add('is-open'), close: (b) => b.classList.remove('is-open') };
  load('settings.js');
  doc.live = true;
  emit('mm:you-shown', { group: 'settings', view: opts.at || 'settings' });
  const $ = (id) => doc.getElementById(id);
  const type = (el, value) => {
    el.value = value;
    (doc.listeners.input || []).forEach((fn) => fn({ type: 'input', target: el }));
  };
  const on = () => doc.querySelector('.stx-sec.is-on');
  return Object.assign(p, { ctx, $, type, on, location, emit });
}

const leaving = (guard) => ({
  toSection: guard.dirty('settings/connections', 'settings/ai'),
  toHistory: guard.dirty('settings/ai', 'history'),
  closed: guard.dirty('settings/ai', null),
});

const scenarios = {
  // A malformed percent escape in the pane's address names no section; the list shows instead.
  async malformedAddress() {
    const p = pane({ at: 'settings%ZZ', wide: true });
    return { on: p.on() ? p.on().getAttribute('data-sec') : null };
  },
  // The pane opened on a section, and nothing done in it.
  async opening() {
    const p = pane({ at: 'settings/connections' });
    await settle();
    return { sent: p.sent, unsaved: p.ctx.MM.api.hasUnsavedChanges() };
  },
  // Edits held elsewhere on Watch keep a redirect back but are no Settings edits to discard.
  async elsewhereUnsaved() {
    const p = pane({ at: 'settings/connections', elsewhere: true });
    return { unsaved: p.ctx.MM.api.hasUnsavedChanges(), leaving: leaving(p.guards.settings) };
  },
  // An edit in one section, then a step to another through the list.
  async acrossSections() {
    const p = pane({ at: 'settings/connections' });
    p.type(p.$('base_url'), 'http://new');
    click(p.doc, p.doc.querySelector('.stx-link[data-sec="ai"]'));
    await settle();
    return {
      gone: p.gone,
      on: p.on() && p.on().getAttribute('data-sec'),
      unsaved: p.ctx.MM.api.hasUnsavedChanges(),
      status: p.$('save-status').textContent,
      leaving: leaving(p.guards.settings),
    };
  },
  // Typing in Watch's search, with the Settings fragment loaded and its pane shut.
  async watchSearch() {
    const p = pane();
    p.shown = null;
    p.type(p.$('search-input'), 'alien');
    return {
      unsaved: p.ctx.MM.api.hasUnsavedChanges(),
      bar: p.$('setg-savebar').classList.contains('on'),
      leaving: leaving(p.guards.settings),
    };
  },
  // The pane opened at an integration's own address.
  async cardAddress() {
    const p = pane({ at: 'settings/connections/plex' });
    const card = p.$('intg-plex');
    return {
      on: p.on() && p.on().getAttribute('data-sec'),
      open: !card.classList.contains('is-collapsed'),
      focused: p.doc.activeElement === card.querySelector('.intg-fold'),
      revealed: p.doc.revealed,
      scrolled: p.doc.scrolled,
    };
  },
  // The old in-page link to the OpenAI card, pressed in Connections.
  async openaiLink() {
    const p = pane({ at: 'settings/connections' });
    let prevented = false;
    click(p.doc, p.doc.querySelector('a[href="#intg-openai"]'), {
      preventDefault() { this.defaultPrevented = true; prevented = true; },
    });
    await settle();
    const card = p.$('intg-ai');
    return {
      prevented,
      revealed: p.doc.revealed,
      scrolled: p.doc.scrolled,
      gone: p.gone,
      on: p.on() && p.on().getAttribute('data-sec'),
      open: !card.classList.contains('is-collapsed'),
      focused: p.doc.activeElement === card.querySelector('.intg-fold'),
    };
  },
  // Up from a section to the list: on a narrow screen the list comes back with the row that led
  // there focused; on a wide one the list never went, and Overview shows beside it.
  // The weekly email's old address lands on Email.
  async oldWeeklyAddress() {
    const p = pane({ at: 'settings/newsletter', wide: false });
    return p.on() && p.on().getAttribute('data-sec');
  },
  async upToList() {
    const out = {};
    for (const wide of [false, true]) {
      const p = pane({ at: 'settings/ai', wide });
      const inside = p.doc.querySelector('.setg-pg').classList.contains('is-in');
      p.emit('mm:you-shown', { group: 'settings', view: 'settings' });
      const a = p.doc.activeElement;
      out[wide ? 'wide' : 'narrow'] = {
        inside,
        after: p.doc.querySelector('.setg-pg').classList.contains('is-in'),
        on: p.on() && p.on().getAttribute('data-sec'),
        focused: a && a.getAttribute ? a.getAttribute('data-sec') : null,
      };
    }
    return out;
  },
  // A step from the list into a section and back up, on a narrow screen, a wide one, and with reduced motion.
  async sectionPush() {
    const run = (opts) => {
      const p = pane(opts);
      animations.length = 0;
      click(p.doc, p.doc.querySelector('.stx-link[data-sec="connections"]'));
      const into = animations.splice(0).map((a) => [a.el, a.frames.map((f) => [f.transform, f.opacity]), a.opts.duration, a.opts.easing]);
      p.emit('mm:you-shown', { group: 'settings', view: 'settings' });
      const back = animations.splice(0).map((a) => [a.el, a.frames.map((f) => [f.transform, f.opacity])]);
      p.wide = true;
      p.widths.forEach((fn) => fn({ matches: true }));
      p.wide = false;
      p.widths.forEach((fn) => fn({ matches: false }));
      return { into, back, resized: animations.splice(0).length };
    };
    return { narrow: run({}), wide: run({ wide: true }), calm: run({ calm: true }) };
  },
  // A section open on a narrow screen, then the window widened past the width the list sits beside.
  async widened() {
    const p = pane({ at: 'settings/ai' });
    const pg = p.doc.querySelector('.setg-pg');
    const nav = p.doc.querySelector('.stx__nav');
    const state = () => ({
      inside: pg.classList.contains('is-in'),
      listInert: !!nav.inert,
      on: p.on() && p.on().getAttribute('data-sec'),
      current: (p.doc.querySelector('.stx-link[aria-current]') || { getAttribute: () => null }).getAttribute('data-sec'),
    });
    const narrow = state();
    p.wide = true;
    p.widths.forEach((fn) => fn({ matches: true }));
    return { narrow, wide: state(), gone: p.gone };
  },
  // An edit, then the pane's own Discard, asked by its guard on the way out.
  async barMarked() {
    const p = pane({ at: 'settings/connections' });
    const bar = p.$('setg-savebar');
    const marks = () => ({ bar: bar.classList.contains('on'), page: p.doc.documentElement.className || '' });
    const before = marks();
    p.type(p.$('base_url'), 'http://new');
    const dirty = marks();
    p.guards.settings.discard();
    await settle();
    return { before, dirty, discarded: marks() };
  },
  // The page is told while the save bar is on show, so the toasts can stand clear of it.
  async barLifts() {
    const p = pane({ at: 'settings/connections' });
    const lifted = () => p.doc.documentElement.hasAttribute('data-save-bar');
    const out = { before: lifted() };
    p.type(p.$('base_url'), 'http://new');
    out.dirty = lifted();
    p.shown = 'history';
    p.emit('mm:you-hidden', { group: 'settings', view: 'settings/connections' });
    out.away = lifted();
    p.shown = 'settings';
    p.emit('mm:you-shown', { group: 'settings', view: 'settings/connections' });
    out.back = lifted();
    p.guards.settings.discard();
    await settle();
    out.discarded = lifted();
    return out;
  },
  // A request answered 401, with and without edits waiting.
  async expired() {
    const out = {};
    for (const edited of [true, false]) {
      const p = pane({ at: 'settings/connections' });
      if (edited) {
        p.type(p.$('base_url'), 'http://new');
        p.ctx.UIFeedback.confirm = () => Promise.resolve(false); // asked to leave, the person stays
      }
      p.ctx.MM.api.get('/api/settings').catch(() => {});
      await settle();
      out[edited ? 'edited' : 'clean'] = { href: p.location.href, said: p.said };
    }
    return out;
  },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
