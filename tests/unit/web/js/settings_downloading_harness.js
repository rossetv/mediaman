// Runs Settings, Downloading's first view (the card, its fix and a real download) on the real
// frame of views and the real fetch wrapper against the small fake DOM, and prints every
// scenario's outcome as one JSON object. Usage: node settings_downloading_harness.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const SCRIPTS = ['core/api.js', 'core/dom.js', 'settings/views.js'].concat(
  ['words', 'core', 'fix', 'run', 'home', 'connect', 'indexer'].map((n) => 'settings/downloading/' + n + '.js'),
);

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
      if (m[2] === 'input') node.value = node.getAttribute('value') || '';
      if (!m[4] && !/^(input|br|img)$/.test(m[2])) open.push(node);
    }
  }
}
Object.defineProperty(Node.prototype, 'innerHTML', { set(html) { this.textContent = ''; parse(this.ownerDocument, this, String(html)); } });
const quoted = (text) => String(text).replace(/[&<>"]/g, (c) => Object.keys(ENTITIES).find((e) => ENTITIES[e] === c));
function markup(node) {
  if (node.nodeType === 3) return quoted(node.textContent);
  const tag = node.tagName.toLowerCase();
  const attrs = node.getAttributeNames().map((k) => ` ${k}="${quoted(node.getAttribute(k))}"`).join('');
  return `<${tag}${attrs}>` + (tag === 'input' ? '' : node.childNodes.map(markup).join('') + `</${tag}>`);
}
Object.defineProperty(Node.prototype, 'outerHTML', { get() { return markup(this); } });
Node.prototype.setSelectionRange = function (start, end) { this.selectionStart = start; this.selectionEnd = end; };

const NOW = '2026-12-22T13:12:00+00:00';
const INDEXER = {
  id: 1, name: 'Example Indexer', base_url: 'https://indexer.example', api_path: '/api', priority: 10,
  rss_enabled: true, search_enabled: true, enabled: true, has_key: true, expires_on: '2027-11-03', expires_in: 316,
  daily_query_limit: 1000, daily_grab_limit: 100, state: 'ok', searched_at: '2026-12-22T13:04:00+00:00', read_at: '2026-12-22T12:58:00+00:00',
};
const CLIENT = {
  id: 1, url: 'http://nzbget.example:6789', username: 'mediaman', enabled: true, state: 'ok',
  answered_at: NOW, under_way: 0, can_add_categories: true,
};

function problem(code, more) {
  const about = /^nzbget/.test(code) ? 'nzbget' : /^indexer_/.test(code) ? 'indexer' : 'library';
  return Object.assign({
    code, level: 'stop', at: { nzbget: 'get', indexer: 'find', library: 'file' }[about], about,
    id: about === 'indexer' ? 1 : null, name: about === 'indexer' ? 'Example Indexer' : null, kinds: [], worked: true,
    since: null, until: null, what: null, path: null, days: null, text: 'Server words for ' + code + '.',
  }, more);
}

function body(problems, more) {
  const need = problems.filter((p) => p.level !== 'wait')[0];
  return Object.assign({
    ok: true, mode: 'on', state: !need ? 'ready' : need.level === 'warn' ? 'care' : need.level, now: NOW, today: '2026-12-22',
    email: true, problems, indexers: [INDEXER], nzbget: CLIENT, second: null,
    libraries: [{ kind: 'movie', folder: '/media/films', more: 0, state: 'ok' }], held: [], run: null,
    last_run: { at: NOW, ok: true }, suggest: { title: 'Harbour Lights', kind: 'tv' },
  }, more);
}

const STEPS = ['Find a small release', 'Send it to NZBGet', 'Download it', 'Import it into a test folder', 'Clean up'];
function testRun(done, more) {
  return Object.assign({
    run_id: 'r1', title: 'Harbour Lights', kind: 'tv', running: done < 5,
    steps: STEPS.map((name, i) => ({ name, state: i < done ? 'ok' : i === done ? 'running' : 'pending', text: '' })),
  }, more);
}

/* A Downloading page on *first*; `answer(method, url, body)` gives what each later request gets. */
async function page(first, answer = () => undefined) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { class: 'setg-pg', 'data-stx': '' },
    ['div', { class: 'stx__body' },
      ['section', { class: 'stx-sec', 'data-sec': 'downloading', 'data-title': 'Downloading' }, ['div', { 'data-downloading': '' }]]]]));
  doc.body.appendChild(build(doc, ['div', { id: 'setg-downloading-bar' }, ['button', { 'data-save': '' }], ['button', { 'data-discard': '' }]]));
  const seen = { requests: [], toasts: [], opened: [], asked: [] };
  const timers = [];
  const onWindow = {};
  let read = first;
  const ctx = {
    document: doc, console, URL, URLSearchParams,
    CustomEvent: class { constructor(type) { this.type = type; } },
    location: { pathname: '/', search: '', href: 'http://app.example/', origin: 'http://app.example' },
    innerWidth: 1200, removeEventListener() {},
    addEventListener: (type, fn) => { (onWindow[type] = onWindow[type] || []).push(fn); },
    setTimeout: (fn) => timers.push(fn), clearTimeout: (id) => { if (id) timers[id - 1] = null; },
    matchMedia: () => ({ matches: false }), requestAnimationFrame: (fn) => fn(),
    fetch: (url, opts) => {
      const sent = opts.body ? JSON.parse(opts.body) : null;
      seen.requests.push([opts.method, url].concat(sent ? [sent] : []));
      let got = answer(opts.method, url, sent);
      if (got === 'never') return new Promise(() => {});
      if (got === undefined) got = url === '/api/engine/downloading' ? read : { ok: true };
      // Whatever answered with the whole page is what a later read gives.
      const respond = (body) => {
        if (body.problems) read = body;
        const status = body.status || 200;
        return { ok: status < 400, status, redirected: false, json: () => Promise.resolve(body) };
      };
      return got.then ? got.then(respond) : Promise.resolve(respond(got));
    },
  };
  ctx.window = ctx;
  ctx.performance = ctx.performance || performance;
  doc.dispatchEvent = () => {};
  ctx.UIFeedback = {
    error: (m) => seen.toasts.push(m),
    toast: (m, how) => seen.toasts.push({ message: m, action: how.action }),
    confirm: () => Promise.resolve(true),
  };
  ctx.MM = {
    reauth: { run: (fn, words) => { seen.asked.push(words && words.title); return fn(); } },
    you: { go: (to) => seen.opened.push(to), retitle() {}, up() {}, shown: () => true },
    settings: {},
  };
  vm.createContext(ctx);
  SCRIPTS.forEach((s) => vm.runInContext(fs.readFileSync(path.join(JS, s), 'utf8'), ctx, { filename: s }));
  const D = ctx.MM.settings.downloading;
  D.init();
  const show = async (view) => { fire(doc, doc.body, 'mm:none'); (doc.listeners['mm:you-shown'] || []).forEach((fn) => fn({ detail: { group: 'settings', view } })); await settle(); };
  await show('settings/downloading');

  const $ = (s) => doc.querySelector(s);
  const all = (s) => doc.querySelectorAll(s);
  const card = () => $('[data-now]');
  const texts = (s) => Array.from(all(s)).map((n) => n.textContent);
  return {
    D, W: ctx.MM.settings.downloadingWords, doc, seen, show, $, all, card, texts,
    resize: (width) => { ctx.innerWidth = width; (onWindow.resize || []).forEach((fn) => fn({})); },
    title: () => card().querySelector('.dlg-now__t').textContent,
    async press(sel) { click(doc, $(sel)); await settle(); },
    async type(value) { const i = $('.dlg-fix .inp'); i.value = value; fire(doc, i, 'input'); },
    async submit(sel = '.dlg-fix') { fire(doc, $(sel), 'submit'); await settle(); },
    /* Runs what waits on a timer, once. */
    async tick() { timers.splice(0, timers.length, ...timers.map(() => null)).forEach((fn) => fn && fn()); await settle(); },
    waiting: () => timers.filter(Boolean).length,
    field: () => { const i = $('.dlg-fix .inp'); return i && { value: i.value, invalid: i.getAttribute('aria-invalid'), help: $('.dlg-fix .fld-sub').textContent }; },
    writes: () => seen.requests.filter((r) => r[0] !== 'GET'),
  };
}

const scenarios = {
  async words() {
    const p = await page(body([]));
    const said = (code, more) => { const w = p.W.problem(problem(code, more), body([])); return [w.title, w.text, w.todo || '', (w.acts || []).map((a) => a[0])]; };
    return {
      codes: p.W.codes, runCodes: p.W.runCodes,
      cannotFile: ['no_folder', 'not_unpacked', 'not_writable', 'not_filed', 'brand_new'].map((what) => said('cannot_file', { what, path: what === 'not_writable' ? '/shows' : null })),
      noSpace: said('nzbget_paused', { what: 'space' }),
    };
  },

  async verdicts() {
    const out = {};
    for (const [name, data] of Object.entries({
      unknown: body([problem('brand_new', { text: 'The disk is wearing out.' })]),
      unsaid: body([], { state: 'stop' }),
      several: body([problem('nzbget_down', { since: '2026-12-22T13:04:00+00:00' }),
        problem('indexer_key', { level: 'warn' }), problem('indexer_down', { level: 'wait' })]),
      waiting: body([problem('indexer_down', { level: 'wait' })]),
      failedRun: body([], { last_run: { at: '2026-12-18T09:00:00+00:00', ok: false } }),
      proven: body([], { last_run: null, proven_at: '2026-12-03T10:00:00+00:00' }),
      provenSince: body([], { last_run: { at: '2026-12-18T09:00:00+00:00', ok: false }, proven_at: '2026-12-20T10:00:00+00:00' }),
      warned: body([problem('indexer_expiring', { level: 'warn', days: 9 })]),
      undeletable: body([problem('may_not_delete', {
        level: 'warn', kinds: ['movie', 'tv'], path: '/media/films', folders: [['movie', '/media/films'], ['tv', '/media/tv']],
      })]),
    })) {
      const p = await page(data);
      out[name] = {
        title: p.title(), card: p.card().textContent, rows: p.texts('.dlg-also__t'),
        buttons: Array.from(p.all('[data-now] .btn')).map((b) => [b.textContent, b.getAttribute('class')]),
      };
    }
    return out;
  },

  // Until the first answer the groups are not known, so none is drawn to move later.
  async first() {
    const p = await page(body([]), () => 'never');
    return { groups: p.texts('.yo-group__head'), card: !!p.$('.dlg-now') };
  },

  // What needs no outside call is drawn while NZBGet is still being asked.
  async knownFirst() {
    const known = body([], { checking: true, libraries: [{ kind: 'movie', folder: '/media/films', more: 0, state: 'unknown' }] });
    const asked = (what) => page(body([]), (method, url) => (url === '/api/engine/downloading' ? 'never' : url.endsWith('?known=true') ? what : undefined));
    const p = await asked(known);
    const marks = Array.from(p.all('.dlg-mk > i')).map((i) => i.hasAttribute('hidden'));
    const held = Array.from(p.all('[data-act]')).map((b) => [b.textContent, b.getAttribute('aria-disabled')]);
    const off = await asked(Object.assign({}, known, { state: 'setup', nzbget: Object.assign({}, known.nzbget, { enabled: false }),
      problems: [problem('nzbget_off', { level: 'setup' })] }));
    return { groups: p.texts('.yo-group__head'), title: p.texts('.dlg-now__t')[0], rows: p.texts('.dlg-row'), marks,
      card: p.$('.dlg-now').textContent, held, off: { title: off.texts('.dlg-now__t')[0], card: off.$('.dlg-now').textContent } };
  },

  // The early card over what NZBGet was last heard to fail at, and what becomes of it.
  async knownStale() {
    const cases = {
      down: [[problem('nzbget_down')]],
      login: [[problem('nzbget_login', { what: 'wrong' })]],
      address: [[problem('nzbget_address', { what: 'refused' })]],
      paused: [[problem('nzbget_paused')]],
      news: [[problem('indexer_key', { level: 'warn' }), problem('nzbget_news_server')]],
      trial: [[problem('nzbget_down')], { state: 'trial' }],
      // A warning is told at once, and may have passed all the same.
      warned: [[problem('nzbget_renames', { level: 'warn' })], { state: 'care' }],
    };
    const shown = (p) => {
      const seen = (el) => !el.closest('[aria-hidden]');
      const list = (sel) => Array.from(p.all('.dlg-now ' + sel)).filter(seen);
      return {
        titles: list('.dlg-now__t').map((h) => h.textContent),
        buttons: list('.btn').map((b) => b.textContent),
        fields: list('.inp').length,
        rows: list('.dlg-also__t').map((r) => r.textContent),
        room: Array.from(p.all('.dlg-now [inert][aria-hidden] .dlg-now__t')).map((h) => h.textContent),
      };
    };
    const out = {};
    for (const [name, [problems, more]] of Object.entries(cases)) {
      let land;
      const later = new Promise((resolve) => { land = resolve; });
      const known = body(problems, Object.assign({ checking: true, libraries: [] }, more));
      const p = await page(body([]), (method, url) => (url === '/api/engine/downloading' ? later : url.endsWith('?known=true') ? known : undefined));
      const early = shown(p);
      Object.defineProperty(p.$('.dlg-now'), 'offsetHeight', { value: 300 });
      land(body([]));
      await settle();
      out[name] = { early, held: p.$('.dlg-now').style.minHeight || '' };
    }
    return out;
  },

  // The height held for a fault that has passed, and what lets it go.
  async heldLetGo() {
    const held = async () => {
      let land;
      const later = new Promise((resolve) => { land = resolve; });
      const known = body([problem('nzbget_down')], { checking: true, libraries: [] });
      const p = await page(body([]), (method, url) => (url === '/api/engine/downloading' ? later : url.endsWith('?known=true') ? known : undefined));
      Object.defineProperty(p.$('.dlg-now'), 'offsetHeight', { value: 300 });
      land(body([]));
      await settle();
      return p;
    };
    const height = (p) => p.card().style.minHeight || '';
    let p = await held();
    const out = { answered: height(p) };
    p.resize(1200);
    out.sameWidth = height(p);
    p.resize(390);
    out.narrower = height(p);
    p = await held();
    await p.show('settings/downloading/nzbget');
    await p.show('settings/downloading');
    out.backFromNzbget = height(p);
    p = await held();
    await p.show('settings/general');
    await p.show('settings/downloading');
    out.reopened = height(p);
    p = await held();
    p.D.data = body([problem('indexer_key', { level: 'warn' })]);
    p.D.run.changed();
    out.anotherCard = height(p);
    return out;
  },

  // What is typed into the early card's field while NZBGet is still being asked.
  async typedEarly() {
    const data = body([problem('indexer_key', { level: 'warn' })]);
    const early = async (full) => {
      let land;
      const later = new Promise((resolve) => { land = resolve; });
      const p = await page(data, (method, url) => (url === '/api/engine/downloading' ? later
        : url.endsWith('?known=true') ? Object.assign({}, data, { checking: true }) : undefined));
      const field = p.$('.dlg-fix .inp');
      field.focus();
      await p.type('half-a-ke');
      field.setSelectionRange(2, 4);
      return { p, land: async () => { land(full); await settle(); } };
    };
    const look = (p) => {
      const i = p.$('.dlg-fix .inp');
      return { value: i.value, focused: p.doc.activeElement === i, caret: [i.selectionStart, i.selectionEnd] };
    };

    const same = await early(data);
    const sent = { type: 'submit', defaultPrevented: false };
    fire(same.p.doc, same.p.$('.dlg-fix'), 'submit', { preventDefault() { sent.defaultPrevented = true; } });
    await same.p.show('settings/general');
    await same.p.show('settings/downloading');
    const back = same.p.$('.dlg-fix .inp').value;
    same.p.$('.dlg-fix .inp').focus();
    same.p.$('.dlg-fix .inp').setSelectionRange(2, 4);
    await same.land();

    const other = await early(body([problem('nzbget_password_unreadable'), problem('indexer_key', { level: 'warn' })]));
    await other.land();
    const elsewhere = { value: other.p.$('.dlg-fix .inp').value, focused: other.p.doc.activeElement.getAttribute('class') };
    other.p.D.data = data;
    other.p.D.run.changed();

    return { held: sent.defaultPrevented, back, landed: look(same.p), writes: same.p.writes(), elsewhere, returned: other.p.$('.dlg-fix .inp').value };
  },

  // The early card's address field, clicked and not typed into, as the full answer comes: with
  // the address known from the start, and with it known only then.
  async clickedAddress() {
    const data = body([problem('indexer_address', { level: 'warn' })]);
    const run = async (known) => {
      let land;
      const later = new Promise((resolve) => { land = resolve; });
      const p = await page(data, (method, url) => (url === '/api/engine/downloading' ? later
        : url.endsWith('?known=true') ? Object.assign({}, known, { checking: true }) : undefined));
      const field = p.$('.dlg-fix .inp');
      field.focus();
      const early = field.value;
      // Where a click in the field leaves the caret.
      field.setSelectionRange(early.length ? 3 : 0, early.length ? 3 : 0);
      land(data);
      await settle();
      const drawn = p.$('.dlg-fix .inp');
      return { early, value: drawn.value, caret: [drawn.selectionStart, drawn.selectionEnd] };
    };
    const unaddressed = Object.assign({}, data, { indexers: [Object.assign({}, INDEXER, { base_url: '' })] });
    return { known: await run(data), unknown: await run(unaddressed) };
  },

  // An address typed into the early card, and saved on the full one with no blur between.
  async typedAddress() {
    const data = body([problem('indexer_address', { level: 'warn' })]);
    let land;
    const later = new Promise((resolve) => { land = resolve; });
    const p = await page(data, (method, url) => (url === '/api/engine/downloading' ? later
      : url.endsWith('?known=true') ? Object.assign({}, data, { checking: true }) : undefined));
    await p.type('other.example');
    land(data);
    await settle();
    await p.submit();
    return p.writes().slice(0, 1).map((write) => write[2]);
  },

  // What each place of the first view draws in which colour: the card's lead, the marks and the rows.
  async colours() {
    const row = (more) => Object.assign({}, INDEXER, more);
    const two = [row({}), row({ id: 2, name: 'Other' })];
    const disks = ['movie', 'tv'].map((kind) => ({ kind, folder: '/media/' + kind, more: 0, state: 'folder_slow' }));
    const cases = {
      spentAndRunningOut: body([problem('indexer_used_up', { what: 'searches' }),
        problem('indexer_expiring', { level: 'warn', days: 9 })],
      { indexers: [row({ state: 'indexer_used_up', expires_in: 9 })] }),
      oneRefused: body([problem('indexer_key', { level: 'warn' })], { indexers: [two[0], two[1]].map((i) =>
        (i.id === 1 ? Object.assign({}, i, { state: 'indexer_key' }) : i)) }),
      disksSlow: body([problem('folder_slow', { kinds: ['movie', 'tv'], id: null })], { libraries: disks }),
      allOff: body([problem('indexers_off', { id: null })], { indexers: two.map((i) => Object.assign({}, i, { enabled: false, state: 'off' })) }),
      oneOff: body([], { indexers: [two[0], Object.assign({}, two[1], { enabled: false, state: 'off' })] }),
      nzbgetOff: body([problem('nzbget_off')], { nzbget: Object.assign({}, CLIENT, { enabled: false, state: 'nzbget_off' }) }),
      away: body([problem('library_away', { level: 'warn', kinds: ['movie'], path: '/media/movie', id: null,
        text: 'The library folder /media/movie isn’t connected.' })], { libraries: disks.map((d) =>
        Object.assign({}, d, { state: d.kind === 'movie' ? 'library_away' : 'ok' })) }),
    };
    const out = {};
    for (const [name, data] of Object.entries(cases)) {
      const p = await page(data);
      const lead = p.$('.dlg-lead');
      const tones = (group) => Array.from(p.all('[data-group="' + group + '"] .yo-row__sub'))
        .map((n) => [n.textContent, n.getAttribute('class').split(' ').pop().replace('dlg-t-', '')]);
      out[name] = {
        lead: lead && lead.getAttribute('class').split(' ').pop().replace('is-', ''),
        marks: Array.from(p.all('.dlg-route .dlg-mk')).map((n) => n.getAttribute('data-state')),
        find: tones('find'), get: tones('get'), file: tones('file'),
        title: p.title(), card: p.card().textContent,
      };
    }
    return out;
  },

  async emptyFolder() {
    const away = problem('library_away', { kinds: ['movie'], path: '/media/films', id: null, asks: { folder: 'films', page: 'settings/files/library-1' },
      text: 'The library folder /media/films is empty.' });
    const p = await page(body([away], { libraries: [{ kind: 'movie', folder: '/media/films', more: 0, state: 'library_away' }] }));
    const locked = await page(body([Object.assign({}, away, { asks: { ...away.asks, unwritable: true } })]));
    return { locked: locked.card().textContent, card: p.card().textContent, file: Array.from(p.all('[data-group="file"] .yo-row__sub')).map((n) => n.textContent),
      to: Array.from(p.card().querySelectorAll('[data-you-go]')).map((n) => n.getAttribute('data-you-go')) };
  },

  async key() {
    const refused = body([problem('indexer_key')]);
    let accept = false;
    const p = await page(refused, (method, url) => (/\/check$/.test(url) ? (accept ? body([]) : refused) : undefined));
    await p.type('wrong-key');
    await p.submit();
    const no = p.field();
    const sent = p.writes();
    accept = true;
    const input = p.$('.dlg-fix .inp');
    await p.type('right-key');
    await p.submit();
    return { no, sent, left: input.value, field: !!p.$('.dlg-fix'), title: p.title(), asked: p.seen.asked };
  },

  async unchecked() {
    const p = await page(body([problem('indexer_key')]), (method, url) => (/\/check$/.test(url)
      ? { ok: false, message: 'Too many tests.', status: 429 } : undefined));
    await p.type('a-new-key');
    await p.submit();
    return { field: p.field(), writes: p.writes().map((r) => r[0]) };
  },

  async reread() {
    const p = await page(body([problem('indexer_key')]));
    await p.type('half-typ');
    p.D.reload();
    await settle();
    return { field: p.field() };
  },

  async address() {
    const never = (more) => body([problem('indexer_never', more)], { indexers: [Object.assign({}, INDEXER, more && more.row)] });
    const pasted = await page(never(), (m, url) => (/\/check$/.test(url) ? body([]) : undefined));
    await pasted.type('https://other.example/nab/api?apikey=abc123');
    await pasted.submit();
    const behind = await page(never(), (m, url) => (/\/check$/.test(url) ? body([]) : undefined));
    await behind.type('https://home.example/indexer');
    await behind.submit();
    const bad = await page(never());
    await bad.type('https://indexer.example?t=caps');
    await bad.submit();
    return { pasted: pasted.writes()[0], behind: behind.writes()[0], bad: { writes: bad.writes(), field: bad.field() } };
  },

  async picked() {
    let done = 2;
    const finished = () => testRun(5, { seconds: 160 });
    const p = await page(body([], { run: testRun(2) }), (method, url) => (/test-run\/r1$/.test(url)
      ? { ok: true, run: done < 5 ? testRun(done) : finished() } : undefined));
    const running = { title: p.title(), busy: p.texts('.dlg-step.is-busy .dlg-step__n'), timers: p.waiting() };
    await p.show('settings/general');
    const away = p.waiting();
    done = 3;
    await p.show('settings/downloading');
    const back = p.texts('.dlg-step.is-busy .dlg-step__n');
    done = 5;
    const reads = p.seen.requests.filter((r) => r[1] === '/api/engine/downloading').length;
    await p.tick();
    return {
      running, away, back, end: p.title(), timers: p.waiting(),
      reread: p.seen.requests.filter((r) => r[1] === '/api/engine/downloading').length > reads,
    };
  },

  async start() {
    const p = await page(body([]), (method, url) => (method === 'POST' && /test-run$/.test(url)
      ? { ok: true, run: testRun(0), status: 202 } : undefined));
    await p.press('[data-act="test"]');
    const offered = p.$('#dlg-try-title').value;
    await p.submit('.dlg-try');
    return { offered, sent: p.writes()[0], title: p.title() };
  },

  async renew() {
    const row = Object.assign({}, INDEXER, { expires_on: '2028-02-29', expires_in: 9 });
    const due = body([problem('indexer_expiring', { level: 'warn', days: 9 })], { indexers: [row], today: '2028-02-20' });
    const p = await page(due, (method) => (method === 'PUT' ? { ok: true, indexer: {} } : undefined));
    await p.press('[data-act="renew:1"]');
    const toast = p.seen.toasts[0];
    // The pressed Undo goes with its toast, so the focus is nowhere.
    p.doc.activeElement = p.doc.body;
    toast.action.onClick();
    await settle();
    const focused = p.doc.activeElement.getAttribute('class');
    return { puts: p.writes(), said: toast.message, undo: toast.action.label, focused };
  },

  async throttled() {
    const p = await page(body([]), (method, url) => (/\/check$/.test(url)
      ? { ok: false, error: 'rate_limited', message: 'Too many tests.', status: 429 } : undefined));
    await p.press('[data-act="check:all"]');
    return { toasts: p.seen.toasts, title: p.title(), pressable: p.$('[data-act="check:all"]').getAttribute('aria-disabled') };
  },

  async refused() {
    const missing = body([problem('category_missing', { level: 'warn', kinds: ['tv'] })]);
    const paused = body([problem('nzbget_paused')]);
    let answer;
    let after = missing;
    let underWay;
    const p = await page(missing, (method, url) => {
      if (/\/categories$/.test(url)) {
        underWay = underWay || p.card().textContent;
        return { ok: false, error: answer, message: 'Server words.', status: 502 };
      }
      return url.indexOf('/api/engine/downloading') === 0 ? after : undefined;
    });
    const shown = () => ({
      title: p.title(), card: p.card().textContent, rows: p.texts('.dlg-also__t'),
      buttons: Array.from(p.all('[data-now] .btn')).map((b) => b.textContent),
    });
    const add = async (code, read) => {
      answer = code;
      after = read || missing;
      await p.press('[data-act="cats:tv"]');
      return shown();
    };
    const out = { busy: await add('nzbget_busy') };
    out.underWay = underWay;
    await p.show('settings/general');
    await p.show('settings/downloading');
    out.left = shown();
    out.byHand = await add('nzbget_refused');
    await p.press('[data-act="check:nzbget"]');
    out.paused = await add('nzbget_left_paused', paused);
    after = body([]);
    await p.press('[data-act="resume"]');
    out.resumed = shown();
    return out;
  },

  // NZBGet's own renaming, which loses a pack's episodes: switched off from the card, or by hand.
  async renaming() {
    const read = (can) => body([problem('nzbget_renames', { level: 'warn' }), problem('category_missing', { level: 'warn', kinds: ['tv'] })],
      { nzbget: Object.assign({}, CLIENT, { state: 'nzbget_renames', can_stop_renaming: can }) });
    let code = 'nzbget_busy';
    const p = await page(read(true), (method, url) => {
      if (!/\/stop-renaming$/.test(url)) return undefined;
      return code ? { ok: false, error: code, message: 'Server words.', status: 409 } : body([]);
    });
    const shown = (q) => ({
      title: q.title(), card: q.card().textContent, rows: q.texts('.dlg-also__t'),
      buttons: Array.from(q.all('[data-now] .btn')).map((b) => b.textContent),
    });
    const out = { offered: shown(p), byHand: shown(await page(read(false))) };
    await p.press('[data-act="stop-renaming"]');
    out.busy = shown(p);
    code = 'nzbget_old';
    await p.press('[data-act="stop-renaming"]');
    out.old = shown(p);
    out.line = p.W.nzbgetLine(read(true));
    const q = await page(read(true), (method, url) => (/\/stop-renaming$/.test(url) ? body([]) : undefined));
    await q.press('[data-act="stop-renaming"]');
    out.done = shown(q);
    out.sent = q.writes().map((r) => r.slice(0, 2));
    return out;
  },

  // A check the server did not get to: of everything, of one asked again, and after a field.
  async skipped() {
    const shown = (p) => ({ card: p.card().textContent, toasts: p.seen.toasts.map(String) });
    const all = await page(body([]), (method, url) => (/\/check$/.test(url) ? body([], { unchecked: ['nzbget'] }) : undefined));
    await all.press('[data-act="check:all"]');
    const down = body([problem('indexer_down')]);
    const until = problem('indexer_down', { until: '2026-12-22T14:00:00+00:00' });
    const site = await page(down, (method, url) => (/\/check$/.test(url)
      ? Object.assign({}, down, { unchecked: ['indexer-1'], failed: [until] }) : undefined));
    await site.press('[data-act="check:indexer:1"]');
    const fix = await page(body([problem('nzbget_login')]), (method, url) => (/\/check$/.test(url)
      ? body([], { unchecked: ['nzbget'] }) : undefined));
    await fix.type('new-password');
    await fix.submit();
    return { all: shown(all), site: shown(site), fix: shown(fix) };
  },

  async held() {
    const p = await page(body([], { held: [
      { kind: 'tv', title: 'Harbour Lights', episodes: ['S06E01', 'S06E04', 'S06E06', 'S06E09', 'S06E12'], reason: 'The disk was full' },
      { kind: 'movie', title: 'The Long Tide', episodes: [], reason: 'mediaman could not see the finished file' },
    ] }));
    return Array.from(p.all('.dlg-held')).map((a) => [a.getAttribute('href'), a.textContent]);
  },

  async refusedStart() {
    let asked = false;
    const failedRun = testRun(2, { running: false, code: 'news_server' });
    failedRun.steps[2].state = 'problem';
    const p = await page(body([], { run: testRun(2) }), (method, url) => {
      if (/test-run\/r1$/.test(url)) return { ok: true, run: failedRun };
      if (method === 'POST' && /test-run$/.test(url)) {
        asked = true;
        return { ok: false, error: 'not_ready', message: 'No download client is turned on.', status: 422 };
      }
      return undefined;
    });
    await p.tick();
    const before = { title: p.title(), steps: p.all('.dlg-step').length };
    await p.press('[data-act="test"]');
    await p.submit('.dlg-try');
    return { before, asked, steps: p.all('.dlg-step').length, help: p.$('.dlg-try .fld-sub').textContent };
  },

  async lost() {
    const p = await page(body([], { run: testRun(2) }), (method, url) => (/test-run\/r1$/.test(url)
      ? { ok: false, error: 'not_found', status: 404 } : undefined));
    await p.tick();
    return { title: p.title(), steps: p.all('.dlg-step').length, timers: p.waiting() };
  },

  async resume() {
    const paused = body([problem('nzbget_paused')]);
    const p = await page(paused, (method, url) => (/\/resume$/.test(url) ? paused : undefined));
    await p.press('[data-act="resume"]');
    const link = p.$('[data-now] a');
    return { card: p.card().textContent, link: link && link.getAttribute('href'), resume: !!p.$('[data-act="resume"]') };
  },
};

(async () => {
  const out = {};
  for (const [name, run] of Object.entries(scenarios)) out[name] = await run();
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { process.stderr.write(String(e && e.stack)); process.exit(1); });
