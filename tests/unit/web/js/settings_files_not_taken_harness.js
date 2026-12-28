// Runs Copies not taken (settings/files/not_taken.js) over the real frame of views and prints one
// scenario's outcome as JSON.
// Usage: node settings_files_not_taken_harness.js <scenario> [count]
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const PATH = 'settings/libraries/not-taken';

/* The fake DOM builds no markup from text, and the view is drawn that way. */
const VOID = new Set(['input', 'br', 'img']);
const plain = (text) => text.replace(/&(amp|lt|gt|quot|#39);/g, (_, e) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" }[e]));
Object.defineProperty(Node.prototype, 'innerHTML', {
  set(html) {
    const doc = this.ownerDocument;
    const re = /<\/([\w-]+)>|<([\w-]+)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g;
    this.textContent = '';
    const open = [this];
    let m;
    while ((m = re.exec(html))) {
      const top = open[open.length - 1];
      if (m[1]) open.pop();
      else if (m[2]) {
        const el = doc.createElement(m[2]);
        (m[3].match(/[\w-]+(="[^"]*")?/g) || []).forEach((pair) => {
          const at = pair.indexOf('=');
          if (at < 0) el.setAttribute(pair, '');
          else el.setAttribute(pair.slice(0, at), plain(pair.slice(at + 2, -1)));
        });
        top.appendChild(el);
        if (!m[4] && !VOID.has(m[2])) open.push(el);
      } else top.appendChild(doc.createTextNode(plain(m[5])));
    }
  },
});
Object.defineProperty(Node.prototype, 'value', {
  get() { return this.typed || ''; },
  set(v) { this.typed = String(v); },
});

/* *count* films kept out by their library's highest quality, and one show by a refused word. */
function titles(count) {
  return Array.from({ length: count }, (_, n) => ({
    ref: 'tmdb-movie-' + (n + 1), title: 'Film ' + (n + 1), year: 2001, kind: 'movie', what: '', rule: 'hi',
    quality: 'WEBDL-2160p', words: [], library: '1', profile_id: null, looked: 5, next: 15, poster: null,
  }));
}

async function open(items, answers) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { class: 'setg-pg', 'data-stx': '' },
    ['div', { class: 'stx__body' }, ['section', { class: 'stx-sec', 'data-sec': 'libraries' }, ['div', { 'data-files': '' }]]]]));
  doc.body.appendChild(build(doc, ['div', { id: 'setg-libraries-bar' }]));
  const calls = [];
  const toasts = [];
  const errors = [];
  const answer = (key) => {
    const got = typeof answers[key] === 'function' ? answers[key]() : answers[key];
    return got instanceof Error ? Promise.reject(got) : Promise.resolve(got);
  };
  answers = Object.assign({ read: { items } }, answers);
  const ctx = {
    performance, document: doc, console, setTimeout: (f) => setImmediate(f), clearTimeout() {},
    matchMedia: () => ({ matches: true }), requestAnimationFrame: (f) => f(), addEventListener() {},
    UIFeedback: {
      toast: (message, how) => { const made = { message, action: how && how.action, gone: false }; toasts.push(made); return made; },
      dismiss: (made) => { made.gone = true; },
      error: (message) => errors.push(message),
    },
    MM: {
      api: {
        get: () => { calls.push('read'); return answer('read'); },
        post: (url, body) => { const what = url.split('/').pop(); calls.push([what, JSON.parse(JSON.stringify(body))]); return answer(what); },
        messageOf: (e, words) => e.message || words,
      },
      settings: {},
      you: {
        go: (to) => doc.listeners['mm:you-shown'].forEach((f) => f({ detail: { group: 'settings', view: to } })),
        retitle() {}, up() {},
      },
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const run = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx, { filename: file });
  run('core/dom.js');
  run('settings/views.js');
  const frame = ctx.MM.settings.views({ base: 'settings/libraries', name: 'libraries', attr: 'data-files', ids: ['library', 'title'], load: () => {} });
  const F = ctx.MM.settings.files = frame.page;
  Object.assign(F, {
    library: () => ({ profile_id: 1 }), profile: () => ({ min_quality: 'HDTV-720p', max_quality: 'Bluray-1080p' }),
    libraryName: () => 'Films',
  });
  F.register('home', { title: () => '', draw() {} });
  let refreshed = 0;
  F.reload = () => { refreshed += 1; return Promise.resolve(); };
  F.register('library', { title: () => '', draw() {} });
  run('settings/files/not_taken.js');
  frame.page.data = {};
  frame.init();
  ctx.MM.you.go(PATH);
  await settle();
  const top = () => doc.querySelectorAll('[data-files]').pop();
  const all = (selector) => top().querySelectorAll(selector);
  return {
    F, calls, toasts, errors, all, refreshed: () => refreshed,
    go: (to) => ctx.MM.you.go(to), views: () => doc.querySelectorAll('[data-files]').length, focus: () => doc.activeElement,
    text: (selector) => all(selector).map((n) => n.textContent),
    press: async (el) => { click(doc, el); await settle(); },
    type: async (words) => { const el = all('input')[0]; el.value = words; fire(doc, el, 'input'); await settle(); },
  };
}

const posted = (p) => p.calls.filter((c) => c !== 'read');
const shown = (p) => ({
  line: p.text('[data-line]')[0], rows: p.all('.space-item').length, search: p.all('input').length,
  all: p.all('[data-all]').length, groups: p.text('.dlg-row__n'),
});
const KEPT = { title: 'Film 1', looking: true, undo: { ref: 'tmdb-movie-1', made: 9 } };

const scenarios = {
  // A setting's row opens its ladder below this view.
  async ladder() {
    const p = await open(titles(10), {});
    const to = p.all('.dlg-row')[0].getAttribute('data-you-go');
    p.go(to);
    await settle();
    return { to, views: p.views() };
  },

  async messages() {
    const p = await open(titles(1), { allow: KEPT, undo: {} });
    const button = () => p.all('[data-allow]')[0];
    const showing = () => p.toasts.filter((t) => !t.gone).length;
    const out = [];
    for (let n = 0; n < 4; n += 1) {
      await p.press(button());
      out.push(showing());
    }
    return out;
  },

  // The list arrives with the keyboard on the heading.
  async focused() {
    let finish;
    const p = await open(titles(1), { read: () => new Promise((done) => { finish = done; }) });
    p.all('h2')[0].focus();
    finish({ items: titles(1) });
    await settle();
    return p.focus() === p.all('h2')[0];
  },

  async counted(count) {
    const p = await open(titles(Number(count)), {});
    const row = p.F.notTaken.row({ items: titles(Number(count)) });
    const out = { row: row && row.querySelector('.yo-row__sub').textContent, view: shown(p) };
    if (p.all('[data-all]').length) {
      await p.press(p.all('[data-all]')[0]);
      out.opened = p.all('.space-item').length;
      await p.type('film ' + count);
      out.found = p.text('.space-item__title');
    }
    return out;
  },

  async pressedTwice() {
    let finish;
    const p = await open(titles(2), { allow: () => new Promise((done) => { finish = done; }), undo: {} });
    const button = () => p.all('[data-allow="tmdb-movie-1"]')[0];
    const spoken = button().getAttribute('aria-label');
    await p.press(button());
    await p.press(button());
    finish(KEPT);
    await settle();
    const allowed = { said: p.toasts[0].message, button: button().textContent, line: shown(p).line, posts: posted(p) };
    p.toasts[0].action.onClick();
    await settle();
    return { spoken, allowed, back: { button: button().textContent, line: shown(p).line, posts: posted(p).slice(1), counted: p.refreshed() } };
  },

  async own() {
    const items = titles(10).map((t, n) => (n < 9 ? t : Object.assign(t, { rule: 'dv', library: null })));
    const p = await open(items, {});
    const several = items.map((t, n) => (n < 8 ? t : Object.assign({}, t, { rule: 'dv', library: null })));
    const q = await open(several, {});
    const rows = (page) => page.all('.dlg-row').map((row) => [row.querySelector('.yo-row__sub').textContent, row.getAttribute('data-you-go')]);
    return { one: rows(p)[1], several: rows(q)[1] };
  },

  async words() {
    const items = titles(1).map((t) => Object.assign(t, { rule: 'terms', words: ['hindi', 'dubbed'] }));
    const p = await open(items, { allow: KEPT });
    const button = () => p.all('[data-allow]')[0];
    const label = button().textContent;
    await p.press(button());
    return { label, sent: posted(p)[0][1].words };
  },

  async undone(coming) {
    const p = await open(titles(1), { allow: KEPT, undo: { coming: coming !== 'false', here: coming === 'here' } });
    const button = () => p.all('[data-allow]')[0];
    await p.press(button());
    await p.press(button());
    return p.toasts.slice(1).map((t) => t.message);
  },

  async refused() {
    const no = Object.assign(new Error('Film 1 isn’t missing any more.'), { status: 409 });
    let reads = 0;
    const p = await open(titles(1), { allow: no, read: () => ({ items: reads++ ? [] : titles(1) }) });
    await p.press(p.all('[data-allow]')[0]);
    return { errors: p.errors, reads, view: shown(p) };
  },
};

scenarios[process.argv[2]](process.argv[3]).then((out) => process.stdout.write(JSON.stringify(out)));
