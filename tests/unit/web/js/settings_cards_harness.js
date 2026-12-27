// Runs Settings' integration-card scripts against the fake DOM and prints the outcome of one
// scenario as JSON. Usage: node settings_cards_harness.js <scenario> [json argument]
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, settle } = require('./fake_dom');

// The fake DOM's selectors read no digit in a tag name, and it has no removeChild.
const queryAll = Node.prototype.querySelectorAll;
Node.prototype.querySelectorAll = function (sel) {
  return sel === 'h3' ? this.descendants().filter((e) => e.tagName === 'H3') : queryAll.call(this, sel);
};
Node.prototype.removeChild = function (c) { c.remove(); return c; };
Node.prototype.click = function () { if (!this.disabled) click(this.ownerDocument, this); };

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/settings');

function load(files, extra) {
  const doc = makeDocument();
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  const p = { doc, said: [], timers: [], folds: [] };
  const say = (kind) => (m) => p.said.push([kind, m]);
  const ctx = {
    document: doc, console, Promise,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    setTimeout: (fn) => { p.timers.push(fn); return fn; },
    clearTimeout: () => {},
    matchMedia: () => ({ matches: false }),
    addEventListener: () => {},
    innerHeight: 800, scrollY: 0,
    UIFeedback: {
      // A toast that stays is asked where it lies: here, clear of every button.
      toast: (m, o) => {
        say(o && o.variant === 'error' ? 'error' : 'toast')(m);
        return { getBoundingClientRect: () => ({ top: 700, bottom: 830, left: 0, right: 390 }) };
      },
      success: say('success'), error: say('error'),
    },
    MM: {
      api: { poll: (fn) => fn, post: (u) => (p.post ? p.post(u) : Promise.resolve({})), get: () => Promise.resolve({}), messageOf: (e, w) => w },
      dom: { placed() {}, moving: () => () => {}, focusStillIn: () => false },
      you: { shown: () => true },
      settings: {
        rows: { open: (b) => p.folds.push(['open', b.id]), close: (b) => p.folds.push(['close', b.id]) },
        savebar: { isEdited: (el) => !!(extra && extra.edited && extra.edited.includes(el.id)) },
      },
    },
  };
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(JS, '../core/dom.js'), 'utf8'), ctx);
  ctx.MM.dom.focusStillIn = () => false;
  files.forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  p.ctx = ctx;
  return p;
}

// One card as the macro draws it: the title is the fold's button, Test sits beside it.
function card(doc, parent, service, title) {
  return parent.appendChild(build(doc, ['div', { class: 'intg-card is-collapsed', id: 'intg-' + service },
    ['div', { class: 'intg-card-hd', 'data-intg-toggle': '' },
      ['div', { class: 'glyph', 'aria-hidden': 'true' }, ['svg', { class: 'logo' }]],
      ['div', { class: 'hd-main' },
        ['div', { class: 'h-info' },
          ['h3', {}, ['button', { class: 'intg-fold', 'aria-expanded': 'false', 'aria-controls': 'intg-body-' + service }, title]],
          ['div', { class: 'sub' }, 'What it does']],
        ['div', { class: 'hd-actions' },
          ['span', { class: 'conn untested', 'data-conn': service },
            ['span', { class: 'conn-dot' }], ['span', { 'data-conn-label': '' }, 'Untested']],
          ['div', { class: 'hd-btns' },
            ['button', { class: 'btn-test', 'data-test-service': service, 'aria-label': 'Test ' + title }, 'Test'],
            ['svg', { class: 'intg-chev' }]]]]],
    ['div', { class: 'intg-card-bd', id: 'intg-body-' + service },
      ['input', { id: service + '_api_key', 'aria-label': title + ' API Key' }],
      ['button', { class: 'inp-reveal', 'data-reveal-target': service + '_api_key', 'aria-label': 'Show ' + title + ' API Key' }, 'Show']]]));
}

/* The section list's lines that speak of services, each with words of its own to keep. */
const LINES = { email: 'Weekly email', ai: 'Picks', connections: 'Web address' };
const lines = () => Object.keys(LINES).map((sec) => ['a', { class: 'stx-link', 'data-sec': sec },
  ['span', { class: 'stx-link__sub' }, LINES[sec]]]);
const sub = (page, sec) => page.querySelector('.stx-link[data-sec="' + sec + '"]').querySelector('.stx-link__sub').textContent;

const scenarios = {
  // What Sync now says for the reply the server gives.
  async sync(reply) {
    const p = load(['integrations.js']);
    const btn = p.doc.body.appendChild(build(p.doc, ['button', { id: 'btn-sync-library' }, 'Sync now']));
    p.post = (u) => (u === '/api/library/sync' ? Promise.resolve(reply) : Promise.resolve({}));
    p.ctx.MM.settings.integrations.init();
    click(p.doc, btn);
    await settle();
    const shown = btn.textContent;
    p.timers.splice(0).forEach((fn) => fn());
    return { shown, said: p.said, after: btn.textContent };
  },

  // The Test buttons' names, as drawn when a card holds no edits and when it does.
  async testNames() {
    const p = load(['integrations.js'], { edited: ['tmdb_api_key'] });
    const page = p.doc.body.appendChild(build(p.doc, ['div', { class: 'setg-pg' }]));
    card(p.doc, page, 'plex', 'Plex');
    card(p.doc, page, 'tmdb', 'TMDB');
    p.ctx.MM.settings.integrations.paintTests();
    const look = () => p.doc.querySelectorAll('[data-test-service]').map((b) => [b.textContent, b.getAttribute('aria-label')]);
    const painted = look();
    p.post = () => new Promise(() => {});
    p.ctx.MM.settings.integrations.init();
    click(p.doc, p.doc.querySelector('[data-test-service="plex"]'));
    const testing = look()[0];
    // An edit or a save while it works repaints every Test button.
    p.ctx.MM.settings.integrations.paintTests();
    return { painted, testing, repainted: look()[0] };
  },

  // What a passing Test press says beside Connected, for the reply the server gives.
  async passNote(reply) {
    const p = load(['integrations.js']);
    const page = p.doc.body.appendChild(build(p.doc, ['div', { class: 'setg-pg' }]));
    const c = card(p.doc, page, 'email', 'Email');
    p.post = () => Promise.resolve(reply);
    p.ctx.MM.settings.integrations.init();
    click(p.doc, p.doc.querySelector('[data-test-service="email"]'));
    await settle();
    return { pill: c.querySelector('[data-conn-label]').textContent, said: p.said };
  },

  // Each answer as the list says it in a word, and as the open card says all of it.
  async answers() {
    const p = load(['integrations.js']);
    const page = p.doc.body.appendChild(build(p.doc, ['div', { class: 'setg-pg' }]));
    const c = card(p.doc, page, 'plex', 'Plex');
    // The pill's word, and the line the open card shows above its fields (null when hidden).
    const said = () => {
      const why = c.querySelector('.intg-why');
      return [c.querySelector('[data-conn-label]').textContent,
        why && !why.hidden ? why.textContent : null];
    };
    const set = p.ctx.MM.settings.integrations.setConnStatus;
    const out = {};
    set('plex', 'err', 'The service refused the request: check the API key and the address.'); out.err = said();
    set('plex', 'warn', 'Rate limited'); out.warn = said();
    set('plex', 'ok', 'Connected'); out.ok = said();
    set('plex', 'off', 'Not set up'); out.off = said();
    set('plex', 'untested', 'Testing…'); out.testing = said();
    return out;
  },

  // How a row draws each answer: a dot named by its word, the word shown beside it only for a problem.
  async dots() {
    const p = load(['integrations.js']);
    const page = p.doc.body.appendChild(build(p.doc, ['div', { class: 'setg-pg' }]));
    const plex = card(p.doc, page, 'plex', 'Plex');
    const omdb = card(p.doc, page, 'omdb', 'OMDB');
    const look = (c) => {
      const pill = c.querySelector('[data-conn]');
      const dot = pill.querySelector('.conn-dot');
      const word = pill.querySelector('[data-conn-label]');
      return { shown: !pill.hidden, role: dot.getAttribute('role'), name: dot.getAttribute('aria-label'),
        tip: pill.getAttribute('title'), word: word.hidden ? null : word.textContent,
        quiet: pill.classList.contains('is-spare') };
    };
    const set = p.ctx.MM.settings.integrations.setConnStatus;
    const out = {};
    set('plex', 'ok', 'Connected'); out.ok = look(plex);
    set('plex', 'err', 'The service refused the request.'); out.err = look(plex);
    set('plex', 'refused', 'Key refused'); out.refused = look(plex);
    set('plex', 'warn', 'Rate limited'); out.warn = look(plex);
    set('plex', 'off', 'Not set up'); out.off = look(plex);
    set('plex', 'untested', 'Testing…'); out.testing = look(plex);
    set('omdb', 'off', 'Not set up'); out.optionalOff = look(omdb);
    set('omdb', 'ok', 'Connected'); out.optionalOk = look(omdb);
    return out;
  },

  // The overview's services, what the list would say of them, and its lines, after each service has
  // answered as `arg.tones` says, or as the page's own checks answer for the saved `arg.settings`.
  async overview(arg) {
    const p = load(['disks.js', 'overview.js', 'integrations.js']);
    const services = ['plex', 'email', 'ai', 'tmdb', 'omdb'];
    const grid = p.doc.body.appendChild(build(p.doc, ['div', { class: 'setg-pg' },
      ...lines(),
      ['ul', {}, ...services.map((s) => ['li', { 'data-ov-service': s },
        ['a', { class: 'ov-svc', href: '#intg-' + s },
          ['span', { class: 'glyph' }], ['span', { class: 'nm' }, s],
          ['span', { 'data-ov-word': '' }], ['span', { class: 'conn-dot' }]]])],
      ...services.map((s) => ['span', { class: 'conn untested', 'data-conn': s }])]));
    if (arg.settings) {
      Object.keys(arg.settings).forEach((id) => { p.doc.body.appendChild(build(p.doc, ['input', { id }])).value = arg.settings[id]; });
      p.ctx.MM.settings.integrations.init();
      p.timers.splice(0).forEach((fn) => fn());
      await settle();
    } else {
      const set = p.ctx.MM.settings.integrations.setConnStatus;
      Object.keys(arg.tones).forEach((s) => set(s, arg.tones[s], arg.tones[s] === 'ok' ? 'Connected' : 'Something went wrong'));
    }
    const tiles = {};
    grid.querySelectorAll('[data-ov-service]').forEach((li) => {
      const a = li.querySelector('a');
      const word = li.querySelector('[data-ov-word]');
      const dot = li.querySelector('.conn-dot');
      tiles[li.getAttribute('data-ov-service')] = li.hidden ? null : {
        href: a.getAttribute('href'), word: word.textContent, tone: li.getAttribute('data-tone'),
        dot: ['ok', 'warn', 'err', 'off'].filter((c) => dot.classList.contains(c)).join(' '),
      };
    });
    return {
      summary: p.ctx.MM.settings.integrations.summary().text,
      list: Object.fromEntries(Object.keys(LINES).map((sec) => [sec, sub(grid, sec)])),
      tiles,
    };
  },

  // The list's Connections line with Downloading's read in as well, and every card of the page
  // answered as `arg.tones` says.
  async besideDownloading(arg) {
    const p = load(['integrations.js']);
    const page = p.doc.body.appendChild(build(p.doc, ['div', { class: 'setg-pg' },
      ...lines()]));
    p.ctx.MM.settings.downloading = { data: { state: 'ready', problems: [], indexers: [], nzbget: null }, reload() {} };
    p.ctx.MM.settings.downloadingWords = { nzbgetLine: () => ['off', 'Off'], indexerLine: () => ['ok', 'Working'] };
    vm.runInContext(fs.readFileSync(path.join(JS, 'downloading/summary.js'), 'utf8'), p.ctx);
    (p.doc.listeners['mm:downloading-read'] || []).forEach((fn) => fn({}));
    const set = p.ctx.MM.settings.integrations.setConnStatus;
    Object.keys(arg).forEach((s) => set(s, arg[s], arg[s] === 'ok' ? 'Connected' : 'Something went wrong'));
    return sub(page, 'connections');
  },

  // The list's Connections line and its spoken name as each service answers in turn, then as
  // one is asked again.
  async oneChange() {
    const p = load(['integrations.js']);
    const page = p.doc.body.appendChild(build(p.doc, ['div', { class: 'setg-pg' },
      ...lines(),
      ...['plex', 'email', 'ai', 'tmdb', 'omdb'].map((s) => ['span', { class: 'conn untested', 'data-conn': s }])]));
    const link = page.querySelector('.stx-link[data-sec="connections"]');
    const seen = [];
    const set = (s, tone) => {
      p.ctx.MM.settings.integrations.setConnStatus(s, tone, tone === 'ok' ? 'Connected' : 'Something went wrong');
      seen.push([sub(page, 'connections').replace(/\u00a0/g, ' '), (link.getAttribute('aria-label') || '').replace(/\u00a0/g, ' ')]);
    };
    set('plex', 'err'); set('email', 'ok'); set('ai', 'ok'); set('tmdb', 'err'); set('omdb', 'ok');
    set('plex', 'untested');
    return seen;
  },

  // The open card's Save, as drawn for a card with edits and one without, and what pressing it does.
  async saveInCard() {
    const p = load(['toggles.js', 'integrations.js'], { edited: ['tmdb_api_key'] });
    const page = p.doc.body.appendChild(build(p.doc, ['div', { class: 'setg-pg' }]));
    card(p.doc, page, 'plex', 'Plex');
    const tmdb = card(p.doc, page, 'tmdb', 'TMDB');
    const bar = p.doc.body.appendChild(build(p.doc, ['button', { id: 'btn-save' }, 'Save']));
    const saved = [];
    p.ctx.MM.settings.savebar.save = (fromKeyboard) => { saved.push(fromKeyboard); };
    void bar;
    p.ctx.MM.settings.toggles.init();
    p.ctx.MM.settings.integrations.paintTests();
    const shown = (svc) => {
      const b = p.doc.querySelector('#intg-' + svc + ' .intg-save');
      return b && !b.hidden ? [b.textContent, b.parentNode.className, b.nextElementSibling && b.nextElementSibling.getAttribute('data-test-service')] : null;
    };
    const out = { plex: shown('plex'), tmdb: shown('tmdb') };
    const btn = tmdb.querySelector('.intg-save');
    btn.focus();
    click(p.doc, btn, { detail: 1 });
    click(p.doc, btn, { detail: 0 });
    out.saved = saved;
    // The save stored the edits: the card is clean, and the focus moves on to Test.
    p.ctx.MM.settings.savebar.isEdited = () => false;
    p.ctx.MM.settings.integrations.paintTests();
    out.after = shown('tmdb');
    out.focus = p.doc.activeElement.getAttribute('data-test-service');
    return out;
  },

  // A reveal button is named for its field, with the word it shows.
  async reveal() {
    const p = load(['toggles.js']);
    const page = p.doc.body.appendChild(build(p.doc, ['div', { class: 'setg-pg' }]));
    card(p.doc, page, 'plex', 'Plex');
    p.doc.getElementById('plex_api_key').type = 'password';
    p.ctx.MM.settings.toggles.init();
    const btn = p.doc.querySelector('.inp-reveal');
    const out = [];
    for (let i = 0; i < 2; i++) {
      click(p.doc, btn);
      out.push([btn.textContent, btn.getAttribute('aria-label'), p.doc.getElementById('plex_api_key').type]);
    }
    return out;
  },

  // The title's button and the rest of the header fold the card; Test and the answer do not.
  async fold() {
    const p = load(['toggles.js']);
    const page = p.doc.body.appendChild(build(p.doc, ['div', { class: 'setg-pg' }]));
    const c = card(p.doc, page, 'plex', 'Plex');
    p.ctx.MM.settings.toggles.init();
    const fold = c.querySelector('.intg-fold');
    const state = () => [!c.classList.contains('is-collapsed'), fold.getAttribute('aria-expanded')];
    const out = {};
    click(p.doc, fold); out.button = state();
    click(p.doc, c.querySelector('.sub')); out.header = state();
    click(p.doc, c.querySelector('.btn-test')); out.test = state();
    click(p.doc, c.querySelector('[data-conn-label]')); out.answer = state();
    click(p.doc, c.querySelector('.intg-chev')); out.chevron = state();
    out.folds = p.folds;
    return out;
  },
};

scenarios[process.argv[2]](process.argv[3] && JSON.parse(process.argv[3])).then((out) => console.log(JSON.stringify(out)));
