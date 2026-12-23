// Runs Quality & Files' pages (its views, parts and bar) with the real save bar against the small
// fake DOM and prints one scenario's outcome as JSON. Usage: node settings_views_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

/* Enough of innerHTML for what the views write: tags, attributes and text. */
const ENTITIES = { '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#39;': "'" };
const plain = (text) => text.replace(/&(amp|lt|gt|quot|#39);/g, (e) => ENTITIES[e]);

function parse(doc, into, html) {
  const open = [into];
  const re = /<\/([\w-]+)>|<([\w-]+)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g;
  let m;
  while ((m = re.exec(html))) {
    if (m[1]) open.pop();
    else if (m[5]) open[open.length - 1].appendChild(doc.createTextNode(plain(m[5])));
    else {
      const node = doc.createElement(m[2]);
      (m[3].match(/[\w-]+(?:="[^"]*")?/g) || []).forEach((a) => {
        const [, k, v] = /^([\w-]+)(?:="([^"]*)")?$/.exec(a);
        node.setAttribute(k, plain(v || ''));
      });
      open[open.length - 1].appendChild(node);
      if (!m[4] && !/^(input|br|img)$/.test(m[2])) open.push(node);
    }
  }
}
Object.defineProperty(Node.prototype, 'innerHTML', { set(html) { this.textContent = ''; parse(this.ownerDocument, this, String(html)); } });
Node.prototype.insertAdjacentHTML = function (_where, html) {
  const box = this.ownerDocument.createElement('div');
  parse(this.ownerDocument, box, html);
  box.childNodes.slice().reverse().forEach((n) => this.prepend(n));
};

const RULES = { id: 7, name: 'Rules', kind: 'tv', max_quality: 'WEBDL-1080p', own_of: null, libraries: [], titles: [], for_titles: false };
const DATA = { ok: true, trial: false, profiles: [RULES], libraries: [], roots: [], doubts: { episodes: 0 } };

async function page(answers = {}, { sections = false } = {}) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { 'data-you-group': 'settings' },
    ['div', { class: 'setg-pg', 'data-stx': '' },
      ['div', { class: 'stx__nav' }, ['a', { class: 'stx-link', 'data-sec': 'files' }, ['span', { class: 'stx-link__sub' }]]],
      ['div', { class: 'stx__body' },
        ['section', { class: 'stx-sec', 'data-sec': 'general' }, ['input', { id: 'base_url' }]],
        ['section', { class: 'stx-sec', 'data-sec': 'files', 'data-title': 'Quality & Files' }, ['div', { 'data-files': '', 'data-own-bar': '' }]]]],
    ['div', { id: 'setg-savebar', class: 'stx-save' }, ['b', { class: 'sb-msg' }], ['span', { id: 'save-status' }],
      ['button', { id: 'btn-discard' }], ['button', { id: 'btn-save' }]],
    ['div', { id: 'setg-files-bar', class: 'stx-save stx-save--own', hidden: '' }, ['b', { class: 'sb-msg' }], ['span', { class: 'stx-save__note' }],
      ['button', { 'data-discard': '' }], ['button', { 'data-save': '' }]]]));
  const general = doc.getElementById('base_url');
  general.value = general.defaultValue = '';
  const bar = doc.getElementById('setg-files-bar');
  const savebar = doc.getElementById('setg-savebar');
  bar.hidden = true;
  savebar.hidden = false;
  // The fake DOM's `hidden` is a property; a selector reads the attribute.
  Object.defineProperty(bar, 'hidden', { get: () => bar.hasAttribute('hidden'), set: (v) => bar.toggleAttribute('hidden', !!v) });
  const gets = [];
  const went = [];
  const all = { '/api/engine/quality-files': DATA, '/api/engine/libraries': { libraries: [], plex_available: true }, ...answers };
  const ctx = {
    document: doc, console, URL, URLSearchParams,
    location: { pathname: '/', search: '', href: 'http://app.example/' },
    addEventListener() {},
    setTimeout: (fn, ms) => { if (!ms) fn(); return 0; }, clearTimeout() {},
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    requestAnimationFrame: (fn) => fn(),
    MutationObserver: class { observe() {} disconnect() {} },
    fetch: (url, opts) => {
      gets.push(opts.method + ' ' + url);
      const got = all[url];
      const data = typeof got === 'function' ? got() : got;
      const status = data.status || 200;
      return Promise.resolve({ ok: status < 400, status, redirected: false, json: () => Promise.resolve(data) });
    },
    UIFeedback: { toast() {}, success() {}, confirm: () => Promise.resolve(true) },
  };
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance;
  vm.createContext(ctx);
  require('./fake_reach')(ctx);
  const load = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx);
  load('core/api.js');
  load('core/dom.js');
  ctx.MM.reauth = { run: (fn) => fn() };
  ctx.MM.you = { shown: () => true, go: (p, o) => went.push(o && o.replace ? [p, 'replace'] : [p]), up: () => went.push(['up']), retitle() {} };
  ctx.MM.settings = {};
  load('settings/savebar.js');
  // What files/core.js is built on, where it is a file of its own.
  ['core/later.js', 'settings/views.js'].filter((f) => fs.existsSync(path.join(JS, f))).forEach(load);
  load('settings/files/core.js');
  const F = ctx.MM.settings.files;
  const drawn = [];
  const view = (name, extra) => ({
    title: (v) => name + (v.arg ? ' ' + v.arg : ''),
    draw: (v) => { drawn.push('draw ' + name); v.body.innerHTML = F.head(v) + '<input class="field">'; },
    redraw: (v, why) => drawn.push('redraw ' + name + ' ' + why),
    gone: () => drawn.push('gone ' + name),
    ...extra,
  });
  F.register('home', view('home'));
  F.register('library', view('library', { exists: (v) => v.arg !== '9' }));
  F.register('turned', view('turned'));
  ctx.MM.settings.savebar.init();
  // The section list, where a scenario wants it: it places what the views are drawn in.
  if (sections) {
    load('settings/sections.js');
    ctx.MM.settings.sections.init();
  }
  F.init();
  const stx = doc.querySelector('.setg-pg');
  const panels = () => stx.querySelectorAll('.stx__body').map((p) => ({
    under: p.classList.contains('is-under'), inert: !!p.inert,
    heading: (p.querySelector('[tabindex="-1"]') || { textContent: '' }).textContent,
    up: (p.querySelector('.stx-up') || { textContent: '' }).textContent,
  }));
  return {
    F, doc, ctx, gets, went, drawn, panels,
    bars: () => ({ files: !bar.hidden, general: !savebar.hidden && savebar.classList.contains('on'), told: doc.documentElement.hasAttribute('data-save-bar') }),
    type: async (field, value) => { field.value = value; fire(doc, field, 'input'); await settle(); },
    general,
    shown: async (view_) => { (doc.listeners['mm:you-shown'] || []).forEach((fn) => fn({ detail: { group: 'settings', view: view_ } })); await settle(); },
    press: async (sel) => { click(doc, stx.querySelector(sel)); await settle(); },
  };
}

const scenarios = {
  async opensAndComesBack() {
    const p = await page();
    await p.shown('settings/files');
    await p.shown('settings/files/library-2');
    const deeper = p.panels();
    await p.press('.stx__body--view .stx-up');
    await p.shown('settings/files');
    return { deeper, back: p.panels(), drawn: p.drawn, went: p.went, reads: p.gets.length };
  },

  async backToAViewOverAView() {
    const p = await page({}, { sections: true });
    await p.shown('settings/files');
    await p.shown('settings/files/turned');
    await p.shown('settings/files/turned/library-2');
    await p.shown('settings/files/turned');
    const top = p.doc.querySelectorAll('.stx__body--view')[0];
    return { on: top.querySelector('.stx-sec').classList.contains('is-on'), under: top.classList.contains('is-under') };
  },

  async reloadedDeep() {
    const p = await page();
    await p.shown('settings/files/turned/library-2');
    const three = p.panels();
    await p.shown('settings/general');
    return { three, after: p.panels(), bars: p.bars() };
  },

  async nowhere() {
    const p = await page();
    await p.shown('settings/files/library-9');
    await p.shown('settings/files');
    await p.shown('settings/files/nothing');
    return p.went;
  },

  async failsThenReads() {
    let n = 0;
    const p = await page({ '/api/engine/quality-files': () => (n++ ? DATA : { ok: false, status: 500 }) });
    await p.shown('settings/files');
    const body = p.doc.querySelector('[data-files]');
    const failed = body.textContent;
    await p.press('.setg-retry');
    return { failed, then: p.drawn, title: p.F.title('settings/files') };
  },

  async bars() {
    const p = await page();
    await p.shown('settings/files');
    await p.type(p.doc.querySelector('[data-files] .field'), 'x');
    await p.shown('settings/general');
    const typedInAView = p.bars();
    await p.type(p.general, 'http://media.example');
    await p.shown('settings/files');
    const onFiles = p.bars();
    p.F.profile(7).max_quality = 'Bluray-1080p';
    p.F.changed();
    const changed = p.bars();
    await p.shown('settings/general');
    return { typedInAView, onFiles, changed, left: p.bars() };
  },

  async parts() {
    const p = await page();
    const F = p.F;
    const box = p.doc.body.appendChild(p.doc.createElement('div'));
    box.innerHTML = F.row('Name', 'Sub', F.tog('up', true, 'Keep "looking"')) +
      F.seg('kind', [['tv', 'TV'], ['anime', 'Anime']], 'none', 'Kind') + F.foldHtml('in', false, 'data-f');
    const tog = box.querySelector('[data-tog]');
    const seg = box.querySelector('[data-seg]');
    const fold = box.querySelector('[data-f]');
    const heard = [];
    F.wireTog(tog, (on) => heard.push(on));
    F.wireSeg(seg, (v) => heard.push(v));
    const none = seg.hasAttribute('data-none');
    fire(p.doc, tog, 'keydown', { key: ' ' });
    click(p.doc, seg.querySelectorAll('.aio-seg-b')[1]);
    F.fold(fold, true, true);
    return {
      heard, none, lit: seg.querySelectorAll('.aio-seg-b').map((b) => b.getAttribute('aria-checked')),
      tog: tog.getAttribute('aria-checked'), label: tog.getAttribute('aria-label'),
      row: box.querySelector('.setg-row-sub').textContent, open: !fold.classList.contains('is-shut'),
    };
  },
};

scenarios[process.argv[2]]().then((out) => { process.stdout.write(JSON.stringify(out)); });
