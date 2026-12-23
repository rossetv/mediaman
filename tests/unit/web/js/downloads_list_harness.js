// Runs the real downloads panel (say.js, list.js, act.js, panel.js) against the fake DOM and prints
// one scenario's outcome as JSON. Usage: node downloads_list_harness.js <scenario>
'use strict';
process.env.TZ = 'UTC';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const answers = JSON.parse(fs.readFileSync(path.join(__dirname, 'downloads_fixtures.json'), 'utf8'));

/* What a browser does that the fake DOM leaves out. */
let dressed = false;
function asABrowser() {
  if (dressed) return;
  dressed = true;
  const drop = (n) => {
    const doc = n.ownerDocument;
    if (doc.activeElement && n.contains(doc.activeElement)) doc.activeElement = doc.body;
  };
  const { insertBefore, remove } = Node.prototype;
  // A node moved or removed with the keyboard in it loses the keyboard.
  Node.prototype.insertBefore = function (c, ref) { if (c.parentNode) drop(c); return insertBefore.call(this, c, ref); };
  Node.prototype.remove = function () { if (this.parentNode) drop(this); remove.call(this); };
  const { get, set } = Object.getOwnPropertyDescriptor(Node.prototype, 'textContent');
  Object.defineProperty(Node.prototype, 'textContent', { get, set(t) { this.childNodes.forEach((c) => { if (c.nodeType !== 3) drop(c); }); set.call(this, t); } });
  Object.defineProperty(Node.prototype, 'lastElementChild', { get() { return this.children[this.children.length - 1] || null; } });
  Node.prototype.scrollTo = function () {};
  Node.prototype.scrollIntoView = function () {};
  // Rows stand one under another, as a list lays them.
  Node.prototype.getBoundingClientRect = function () {
    if (this.className === 'dlp__body') return { top: 0, bottom: 4000, left: 0, right: 400, width: 400, height: 4000 };
    const at = this.parentNode ? this.parentNode.children.indexOf(this) : 0;
    return { top: at * 80, bottom: at * 80 + 80, left: 0, right: 400, width: 400, height: 80 };
  };
  Node.prototype.animate = function (frames) {
    this.ownerDocument.animated.push({ key: this.getAttribute('data-k'), frames });
    const run = {};
    setImmediate(() => { if (run.onfinish) run.onfinish(); });
    return run;
  };
}

function page({ phone = false, answer = answers.admin } = {}) {
  asABrowser();
  const doc = makeDocument();
  doc.animated = [];
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).slice().forEach((fn) => fn(e));
  const chip = doc.createElement('button');
  doc.body.appendChild(chip);

  let clock = Date.UTC(2026, 2, 5, 18);
  const timers = [];
  class Clocked extends Date {
    constructor(...a) { if (a.length) super(...a); else super(clock); }
    static now() { return clock; }
  }
  const sent = { got: [], posted: [], toasts: [], errors: [], undos: [], later: [], confirms: [], held: [], now: 0 };
  const server = { answer, refuse: null, post: null, room: null };
  const copy = (x) => JSON.parse(JSON.stringify(x));
  const win = {
    performance: { now: () => clock },
    matchMedia: (q) => ({ matches: phone && q.includes('max-width'), addEventListener() {} }),
    setTimeout: (fn, ms) => { timers.push({ fn, at: clock + ms, ms }); return timers.length; },
    clearTimeout: (id) => { if (id) timers[id - 1] = null; },
    addEventListener() {},
    history: { state: null },
    location: { assign: (to) => sent.got.push('assign ' + to) },
  };
  const refusal = (r) => Object.assign(new Error(r.message), r);
  win.MM = {
    api: {
      poll: (fn) => fn,
      messageOf: (err, fallback) => err.message || fallback,
      get: (url) => {
        sent.got.push(url);
        if (url.endsWith('/room')) return server.room instanceof Error ? Promise.reject(server.room) : Promise.resolve(copy(server.room));
        if (server.refuse) return Promise.reject(refusal(server.refuse));
        // An answer may be held back, and let through by hand.
        if (server.wait) return new Promise((resolve) => { const a = copy(server.answer); sent.held.push(() => resolve(a)); });
        return Promise.resolve(copy(server.answer));
      },
      post: (url, body) => {
        sent.posted.push([url, body]);
        return server.post ? server.post(url, body) : Promise.resolve(copy(server.answer));
      },
    },
    reauth: { run: (fn) => fn() },
    inertPage: { hold() {}, release() {} },
    downloading: { now() { sent.now += 1; } },
    later: (message, what, undo) => new Promise((resolve, reject) => {
      sent.later.push({
        message,
        what,
        undo: () => { undo(); resolve(null); },
        go: () => win.MM.api.post(what.url, what.body).then(resolve, reject),
      });
    }),
  };
  win.UIFeedback = {
    toast: (m, o) => { sent.toasts.push(m); if (o && o.action) sent.undos.push(o.action.onClick); },
    error: (m) => sent.errors.push(m),
    confirm: (words) => new Promise((resolve) => {
      const card = doc.createElement('div');
      card.className = 'ui-confirm-card';
      const actions = card.appendChild(doc.createElement('div'));
      actions.className = 'ui-confirm-actions';
      actions.appendChild(doc.createElement('button'));
      const yes = actions.appendChild(doc.createElement('button'));
      doc.body.appendChild(card);
      sent.confirms.push({ words, card, yes, answer: (ok) => { card.remove(); resolve(ok); } });
    }),
  };

  const ctx = vm.createContext({
    window: win, document: doc, Date: Clocked, Promise, CustomEvent: class { constructor(type, o) { this.type = type; Object.assign(this, o); } },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
  });
  ['core/dom.js', 'downloads/say.js', 'downloads/list.js', 'downloads/act.js', 'downloads/panel.js']
    .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));
  const panel = win.MM.downloads.panel;

  const q = (s) => doc.body.querySelector(s);
  const qa = (s) => doc.body.querySelectorAll(s);
  const row = (key) => q('[data-k="' + key + '"]');
  const words = (node, s) => { const n = node.querySelector(s); return n && !n.hidden ? n.textContent : ''; };
  const p = {
    doc, win, chip, server, sent, panel, q, qa, row,
    async open(admin = true) { panel.open(chip, admin); await settle(); },
    async press(node) { click(doc, node); await settle(); },
    // With a finger, where a click alone is a key's.
    async tap(key, name) { const b = row(key).querySelector('[data-act="' + name + '"]'); fire(doc, b, 'pointerdown'); click(doc, b, { detail: 1 }); await settle(); },
    async act(key, name) { await p.press(row(key).querySelector('[data-act="' + name + '"]')); },
    async advance(ms) {
      const until = clock + ms;
      for (;;) {
        const due = timers.map((t, i) => [t, i]).filter(([t]) => t && t.at <= until).sort((a, b) => a[0].at - b[0].at)[0];
        if (!due) break;
        const [t, i] = due;
        timers[i] = null;
        clock = t.at;
        t.fn();
        await settle();
      }
      clock = until;
    },
    // The waits of the reads, not the short ones of the screen.
    due: () => timers.filter((t) => t && t.ms >= 1000).map((t) => t.at - clock),
    keys: () => qa('.dlp__list > li').map((li) => li.getAttribute('data-k')),
    heads: () => qa('.dlp-head, .dlp-more').map((h) => h.textContent),
    told: (key) => {
      const r = row(key);
      if (!r) return null;
      return {
        name: words(r, '.dlp-row__name'), sub: words(r, '.dlp-row__sub'), when: words(r, '.dlp-row__when'),
        why: words(r, '.dlp-row__why'), file: words(r, '.dlp-row__file'),
        play: r.querySelector('.dlp-play') ? r.querySelector('.dlp-play').getAttribute('href') : null,
        help: r.querySelectorAll('.dlp-row__help [data-act]').map((b) => b.textContent),
        inside: r.querySelectorAll('.dlp-row__in [data-act]').map((b) => b.textContent),
        busy: r.querySelectorAll('[aria-busy="true"]').map((b) => b.textContent),
        errors: r.querySelectorAll('.dlp-error').map((b) => b.textContent),
      };
    },
    outage: () => { const o = q('.dlp-outage'); return o ? o.textContent : null; },
  };
  return p;
}

const without = (answer, key) => ({ ...answer, items: answer.items.filter((i) => i.key !== key) });
const changed = (answer, key, more) => ({ ...answer, items: answer.items.map((i) => (i.key === key ? { ...i, ...more } : i)) });

const scenarios = {
  async emptyFolder() {
    const p = page({ answer: changed(answers.admin, 'movie-503', { asks: { folder: 'films', page: 'settings/files/library-1' } }) });
    await p.open();
    const link = p.row('movie-503').querySelector('.dlp-row__help a');
    const shown = !p.row('movie-503').querySelector('.dlp-row__help').hidden;
    await p.act('movie-503', 'fold');
    const said = p.row('movie-503').textContent.split('folder is empty').length - 1;
    return { shown, link: link && link.getAttribute('href'), said };
  },

  /* What is pressed here is told to the page, and what the page was pressed for is read here. */
  async oneMoment() {
    const p = page();
    const heard = [];
    p.doc.addEventListener('mediaman:poll:now', (e) => heard.push(e.detail.by));
    const reads = () => p.sent.got.length;
    const press = async (by) => { const was = reads(); p.doc.dispatchEvent({ type: 'mediaman:poll:now', detail: { by } }); await settle(); return reads() - was; };
    const shut = await press('title');
    await p.open();
    const open = await press('title');
    heard.length = 0;
    const was = reads();
    await p.act('movie-512', 'fold');
    await p.act('movie-512', 'stop');
    return { shut, open, sent: heard, readAgain: reads() - was };
  },

  async admin() {
    // Two more on the way, so that group is cut short.
    const queued = answers.admin.items.find((i) => i.key === 'movie-514');
    const at = answers.admin.items.indexOf(queued) + 1;
    const items = [...answers.admin.items];
    items.splice(at, 0, { ...queued, key: 'movie-601' }, { ...queued, key: 'movie-602' });
    const p = page({ answer: { ...answers.admin, items } });
    await p.open();
    const out = {
      title: p.q('.dlp__title').textContent, rate: p.q('.dlp__rate').textContent, expanded: p.chip.getAttribute('aria-expanded'),
      heads: p.heads(), keys: p.keys(), rows: {},
    };
    ['movie-501', 'movie-502', 'tv-602', 'tv-601', 'movie-510'].forEach((k) => { out.rows[k] = p.told(k); });
    await p.press(p.q('[data-g="way"]'));
    out.allWay = p.keys().filter((k) => !k.startsWith('head-'));
    await p.press(p.q('[data-g="back"]'));
    out.back = p.keys().slice(p.keys().indexOf('more-back') + 1);
    await p.act('tv-601', 'fold');
    out.open = {
      expanded: p.row('tv-601').querySelector('.dlp-row__main').getAttribute('aria-expanded'),
      ready: p.row('tv-601').querySelectorAll('a.dlp-ep').map((a) => a.getAttribute('href')),
      episodes: p.row('tv-601').querySelectorAll('.dlp-ep').length,
      inside: p.told('tv-601').inside,
    };
    await p.act('movie-512', 'fold');
    out.oneOpen = p.qa('.dlp-row.is-open').map((r) => r.getAttribute('data-k'));
    return out;
  },

  async viewer() {
    const p = page({ answer: answers.viewer });
    await p.open(false);
    const every = [];
    for (const item of answers.viewer.items) {
      if (!p.row(item.key)) await p.press(p.q('[data-g="' + item.group + '"]'));
      await p.act(item.key, 'fold');
      every.push(p.told(item.key));
    }
    return { title: p.q('.dlp__title').textContent, rate: p.q('.dlp__rate').textContent, heads: p.heads(), every, all: p.q('.dlp__list').textContent };
  },

  async reread() {
    const p = page();
    await p.open();
    await p.act('movie-512', 'fold');
    const row = p.row('movie-512');
    const main = row.querySelector('.dlp-row__main');
    main.focus();
    p.doc.animated.length = 0;
    // The film arrives: it leaves "On the way" for "Ready to watch".
    const item = answers.admin.items.find((i) => i.key === 'movie-512');
    const arrived = { ...item, group: 'ready', state: 'ready', percent: 100, minutes: null, play: '/watch/play/9?resume=1', at: '2026-03-05T18:00:00+00:00' };
    const rest = answers.admin.items.filter((i) => i.key !== 'movie-512');
    const at = rest.findIndex((i) => i.group === 'ready');
    p.server.answer = { ...answers.admin, items: [...rest.slice(0, at), arrived, ...rest.slice(at)] };
    await p.advance(5000);
    const keys = p.keys();
    return {
      same: p.row('movie-512') === row,
      focus: p.doc.activeElement === main,
      open: row.classList.contains('is-open'),
      section: keys.slice(0, keys.indexOf('movie-512')).filter((k) => k.startsWith('head-')).pop(),
      told: p.told('movie-512'),
      slid: p.doc.animated.some((a) => a.key === 'movie-512'),
    };
  },

  async gone() {
    const p = page();
    await p.open();
    p.row('movie-512').querySelector('.dlp-row__main').focus();
    p.server.answer = without(answers.admin, 'movie-512');
    await p.advance(5000);
    return { row: p.told('movie-512'), focus: p.doc.activeElement.className };
  },

  async press() {
    const p = page();
    await p.open();
    let answer;
    p.server.post = () => new Promise((resolve, reject) => { answer = { resolve, reject }; });
    const button = p.row('movie-501').querySelector('[data-act="another"]');
    button.focus();
    await p.press(button);
    const busy = p.told('movie-501');
    await p.press(p.row('movie-501').querySelector('[data-act="another"]'));
    const posted = p.sent.posted.slice();
    answer.reject(Object.assign(new Error('The indexers did not answer.'), { error: 'failed', status: 502 }));
    await settle();
    const refused = p.told('movie-501');
    const focus = p.doc.activeElement.getAttribute('data-act');
    await p.act('movie-501', 'another');
    answer.resolve(changed(answers.admin, 'movie-501', { group: 'way', state: 'searching', told: 'another', stuck: undefined, why: undefined, looking: true, can: ['stop'] }));
    await settle();
    const after = p.told('movie-501');
    return { busy, posted, refused, focus, after, next: p.due() };
  },

  async stale() {
    const p = page();
    await p.open();
    // A read is out when a press is answered: what it brings is older than the press.
    p.server.wait = true;
    await p.advance(5000);
    p.server.wait = false;
    p.server.post = () => Promise.resolve(changed(answers.admin, 'tv-602', { group: 'way', state: 'downloading', minutes: 7, stuck: undefined }));
    await p.act('tv-602', 'resume');
    const answered = p.told('tv-602');
    p.server.answer = changed(answers.admin, 'tv-602', { group: 'way', state: 'downloading', minutes: 6, stuck: undefined });
    p.sent.held[0]();
    await settle();
    return { answered, after: p.told('tv-602') };
  },

  async cancelled() {
    const p = page();
    await p.open();
    p.server.answer = without(answers.admin, 'movie-512');
    await p.act('movie-512', 'fold');
    await p.act('movie-512', 'stop');
    const out = { row: p.told('movie-512'), posted: p.sent.posted.slice(), said: p.sent.toasts.slice(), now: p.sent.now };
    p.sent.undos[0]();
    await settle();
    out.again = p.sent.posted.slice(1);
    return out;
  },

  // A show cancelled as its first two of four episodes came in, then one whose every episode had.
  async cancelledLate() {
    const episode = (n, state) => ({ n, name: '', state, play: null });
    const show = { ...answers.admin.items.find((i) => i.key === 'tv-601'), season: 1, seasons: undefined, copy: undefined, ready: 1,
      episodes: [episode(1, 'ready'), episode(2, 'moving'), episode(3, 'moving'), episode(4, 'moving'), episode(5, 'waits')] };
    const after = (states) => ({ ...answers.admin, items: [{ ...show, state: 'ready', group: 'ready', can: [], episodes: states.map((s, i) => episode(i + 1, s)) }] });
    const run = async (states) => {
      const p = page({ answer: { ...answers.admin, items: [show] } });
      await p.open();
      p.server.answer = after(states);
      await p.act('tv-601', 'fold');
      await p.act('tv-601', 'stop');
      if (p.sent.undos[0]) p.sent.undos[0]();
      await settle();
      return { said: p.sent.toasts[0], again: p.sent.posted.slice(1) };
    };
    const film = page();
    await film.open();
    film.server.post = () => Promise.reject(Object.assign(new Error('It is being imported.'), { error: 'importing', status: 409 }));
    film.server.answer = changed(answers.admin, 'movie-512', { state: 'almost_ready', can: [] });
    await film.act('movie-512', 'fold');
    await film.act('movie-512', 'stop');
    return { some: await run(['ready', 'ready', 'moving', 'waits', 'waits']), all: await run(['ready', 'ready', 'ready', 'ready', 'ready']),
      film: film.sent.toasts, undos: film.sent.undos.length };
  },

  async clear() {
    const p = page();
    await p.open();
    await p.press(p.q('[data-g="back"]'));
    await p.act('movie-507:tried', 'fold');
    await p.act('movie-507:tried', 'clear');
    return { url: p.sent.later[0].what.url, said: p.sent.later[0].message, posted: p.sent.posted.length };
  },

  async closedRefusal() {
    const p = page();
    await p.open();
    await p.act('movie-512', 'fold');
    let refuse;
    p.server.post = () => new Promise((_, reject) => { refuse = () => reject(Object.assign(new Error('Try again.'), { error: 'failed', status: 502 })); });
    await p.act('movie-512', 'stop');
    p.panel.close(true);
    refuse();
    await settle();
    return { errors: p.sent.errors };
  },

  // Stop and Remove refused or lost with the panel open, whatever of it is in sight.
  async toldRefusal() {
    const p = page();
    await p.open();
    await p.act('movie-512', 'fold');
    p.server.post = () => Promise.reject(Object.assign(new Error('Could not reach mediaman.'), { status: 0 }));
    await p.act('movie-512', 'stop');
    const back = !!p.told('movie-512');
    await p.press(p.q('[data-g="back"]'));
    await p.act('kept:ab12', 'fold');
    await p.act('kept:ab12', 'remove');
    p.sent.confirms[0].answer(true);
    await settle();
    return { back, kept: !!p.told('kept:ab12'), errors: p.sent.errors };
  },

  // The keyboard while a message with Undo is up.
  async undoKeys() {
    const p = page();
    await p.open();
    await p.act('movie-512', 'fold');
    await p.act('movie-512', 'stop');
    const host = p.doc.body.appendChild(p.doc.createElement('div'));
    host.id = 'ui-toast-host';
    const toast = host.appendChild(p.doc.createElement('div'));
    toast.className = 'ui-toast';
    const undo = toast.appendChild(p.doc.createElement('button'));
    const at = () => p.doc.activeElement;
    const tab = (shiftKey) => fire(p.doc, at(), 'keydown', { key: 'Tab', shiftKey });
    p.q('.dlp__title').focus();
    tab(true);
    const back = at() === undo;
    tab(false);
    const round = at().className;
    tab(true);
    // Pressed, the message goes with the focus on its button.
    p.sent.undos[0]();
    toast.className = 'ui-toast is-leaving';
    await settle();
    return { back, round, row: p.row('movie-512').contains(at()), act: at().getAttribute('data-act') };
  },

  // What the keyboard goes back to as the panel shuts.
  async focusBack() {
    const p = page();
    const link = p.doc.body.appendChild(p.doc.createElement('a'));
    p.panel.open(p.chip, true, link);
    await settle();
    p.panel.close(true);
    const shown = p.doc.activeElement === link;
    p.panel.open(p.chip, true, link);
    await settle();
    link.getClientRects = () => [];
    p.panel.close(true);
    const gone = p.doc.activeElement === p.chip;
    // Over a sheet the chip is out of reach: the focus goes back where it was.
    const sheet = p.doc.body.appendChild(p.doc.createElement('section'));
    sheet.focus();
    p.chip.setAttribute('inert', '');
    p.panel.open(p.chip, true);
    await settle();
    p.panel.close(true);
    return { shown, gone, under: p.doc.activeElement === sheet };
  },

  // On a phone, opened over a sheet that has the bar solid, the panel leaves it so.
  async overSheet() {
    const p = page({ phone: true });
    const root = p.doc.documentElement;
    root.classList.add('has-nav-sheet');
    await p.open();
    p.panel.close(true);
    return { sheet: root.classList.contains('has-nav-sheet') };
  },

  async forget() {
    const p = page({ answer: answers.viewer });
    await p.open(false);
    await p.act('movie-503', 'fold');
    p.server.answer = without(answers.viewer, 'movie-503');
    await p.act('movie-503', 'forget');
    const row = p.told('movie-503');
    p.sent.undos[0]();
    await settle();
    return { said: p.sent.toasts[0], posted: p.sent.posted, row };
  },

  async seasons() {
    const p = page();
    await p.open();
    await p.act('tv-605', 'fold');
    await p.act('tv-605', 'stop');
    const dialog = p.sent.confirms[0];
    const boxes = dialog.card.querySelectorAll('input');
    const names = dialog.card.querySelectorAll('label').map((l) => l.textContent);
    boxes.forEach((b) => { b.checked = false; });
    fire(p.doc, boxes[0], 'change');
    const none = dialog.yes.disabled;
    boxes[0].checked = true;
    boxes[1].checked = true;
    fire(p.doc, boxes[0], 'change');
    const some = dialog.yes.disabled;
    let answer;
    p.server.post = () => new Promise((resolve) => { answer = () => resolve(answers.admin); });
    dialog.answer(true);
    await settle();
    const meanwhile = p.told('tv-605');
    answer();
    await settle();
    return {
      title: dialog.words.title, names, none, some,
      said: p.sent.toasts[0], body: p.sent.posted[0][1],
      meanwhile,
    };
  },

  // The one row for all the folders of past downloads.
  async past(change) {
    const p = page();
    p.server.answer.items.push({
      key: 'past:c0ffee', group: 'back', state: 'kept', kind: 'film', title: '7 old downloads', href: '', poster_url: '',
      percent: null, minutes: null, season: null, episode: null, ready: 0, of: 0, play: null, mine: false,
      can: ['remove'], size: { done: null, total: 85899345920 }, folders: 7, holds: ['Old.Show.S01', 'Old.Show.S02'],
    });
    Object.assign(p.server.answer.items[p.server.answer.items.length - 1], JSON.parse(change || '{}'));
    await p.open();
    const head = p.q('[data-g="back"]').textContent;
    await p.press(p.q('[data-g="back"]'));
    await p.act('past:c0ffee', 'fold');
    const row = Object.assign(p.told('past:c0ffee'), { facts: p.row('past:c0ffee').querySelector('.dlp-row__in').textContent });
    await p.act('past:c0ffee', 'remove');
    const asked = p.sent.confirms[0].words;
    p.server.post = () => Promise.reject(Object.assign(new Error('Look again.'), { status: 409, error: 'changed', data: {} }));
    const read = p.sent.got.length;
    p.sent.confirms[0].answer(true);
    await settle();
    return { head, row, asked, posted: p.sent.posted, reread: p.sent.got.length > read };
  },

  // A held copy is asked about while another part of the show is paused.
  async pausedAndHeld() {
    const kept = { download: 'ref-1', file: 'a.mkv', videos: 1, bytes: 1, why: 'x', replaces: [], more: 0, found: false, evicts: false, pick: '' };
    const p = page({ answer: changed(answers.admin, 'tv-602', { stuck: 'doubt', why: '', kept, can: ['resume', 'stop', 'use', 'remove'] }) });
    await p.open();
    await p.act('tv-602', 'fold');
    const acts = p.row('tv-602').querySelectorAll('button[data-act]').map((b) => b.getAttribute('data-act'));
    const resume = p.row('tv-602').querySelector('[data-act="resume"]');
    resume.focus();
    await p.act('tv-602', 'resume');
    const at = p.doc.activeElement;
    return { acts, posted: p.sent.posted.map((x) => x[0]), open: p.row('tv-602').classList.contains('is-open'),
      focus: at.getAttribute('data-act'), inRow: p.row('tv-602').contains(at) };
  },

  // Seven leftovers of one title in one row.
  async leftovers() {
    const p = page({ answer: changed(answers.admin, 'kept:ab12', { size: { done: null, total: 0 }, leftovers: 7 }) });
    await p.open();
    const head = p.q('[data-g="back"]').textContent;
    await p.press(p.q('[data-g="back"]'));
    await p.act('kept:ab12', 'fold');
    const press = p.row('kept:ab12').querySelector('[data-act="remove"]').textContent;
    await p.act('kept:ab12', 'remove');
    return { head, press, asked: p.sent.confirms[0].words };
  },

  async remove() {
    const p = page();
    await p.open();
    await p.press(p.q('[data-g="back"]'));
    await p.act('kept:ab12', 'fold');
    await p.act('kept:ab12', 'remove');
    const asked = p.sent.confirms[0].words;
    const before = p.sent.posted.length;
    p.sent.confirms[0].answer(false);
    await settle();
    const no = p.sent.posted.length;
    await p.act('kept:ab12', 'remove');
    p.sent.confirms[1].answer(true);
    await settle();
    return { asked, before, no, posted: p.sent.posted };
  },

  /* Copies that are another show's: all it has already in one answer, and one it lacks sent there. */
  async others() {
    const kept = { download: 'ref-1', file: 'A.mkv', videos: 1, bytes: 1073741824, why: 'its name says Ember Coast (1998)', replaces: [], more: 77, found: false, evicts: false, pick: '' };
    const downloads = Array.from({ length: 77 }, (_, i) => 'ref-' + (i + 2));
    const asks = (more, ...can) => changed(answers.admin, 'movie-502', { title: 'Ember Coast (2021)', stuck: 'doubt', why: '', room: undefined, can: ['stop', 'use', 'remove', ...can], kept: { ...kept, ...more } });
    const others = { show: 'Ember Coast (1998)', downloads, bytes: 17179869184 };
    const said = (x) => x.q('.dlp [role="status"].sr-only').textContent;
    const p = page({ answer: asks({ others }, 'clear_others') });
    await p.open();
    const out = { help: p.told('movie-502').help, says: p.row('movie-502').querySelector('.dlp-fact').textContent };
    out.about = p.q('#' + p.row('movie-502').querySelector('[data-act="clear_others"]').getAttribute('aria-describedby')).textContent;
    await p.act('movie-502', 'clear_others');
    out.asked = p.sent.confirms[0].words;
    p.sent.confirms[0].answer(false);
    await settle();
    out.no = p.sent.posted.length;
    await p.act('movie-502', 'clear_others');
    const after = asks({ more: 0 });
    p.server.answer = { ...after, removed: 76, stay: 1 };
    p.sent.confirms[1].answer(true);
    await settle();
    out.sent = [p.sent.posted.length, p.sent.posted[0][0], p.sent.posted[0][1].downloads.length];
    out.said = said(p);
    out.after = p.told('movie-502').help;

    p.server.answer = asks({ more: 2, others: { ...others, downloads: ['ref-2', 'ref-3'] } }, 'clear_others');
    await p.advance(31000);
    out.two = p.told('movie-502').help;

    const give = async (evicts) => {
      const q = page({ answer: asks({ more: 0, give: { show: 'Ember Coast (1998)', evicts } }, 'give') });
      await q.open();
      const help = q.told('movie-502').help;
      const why = q.told('movie-502').why;
      await q.act('movie-502', 'give');
      const first = q.sent.posted.length;
      const words = q.sent.confirms.map((c) => c.words.body);
      if (words.length) { q.sent.confirms[0].answer(true); await settle(); }
      return { help, why, first, words, sent: q.sent.posted[0], said: said(q) };
    };
    out.give = await give(false);
    out.giveRoom = await give(true);
    return out;
  },

  /* A copy that may be another title's: what the row asks, and what each answer sends. */
  async kept() {
    const kept = { download: 'ref-1', file: 'A.Winter.Post.mkv', videos: 1, bytes: 3221225472, why: 'its name says A Winter Post (1998)', replaces: [], more: 1, found: false, evicts: false, pick: '' };
    const asks = (more) => changed(answers.admin, 'movie-502', { title: 'A Winter Post (2021)', stuck: 'doubt', why: '', room: undefined, can: ['look', 'stop', 'use', 'remove'], kept: { ...kept, ...more } });
    const said = (x) => x.q('.dlp [role="status"].sr-only').textContent;
    const p = page({ answer: asks({}) });
    await p.open();
    await p.act('movie-502', 'fold');
    const out = { asked: p.told('movie-502') };
    const button = (act) => p.row('movie-502').querySelector('[data-act="' + act + '"]');
    out.about = button('use').getAttribute('aria-describedby').split(' ').map((id) => p.q('#' + id).textContent);
    // While the answer is on its way the other one cannot be given.
    let answer;
    p.server.post = () => new Promise((resolve) => { answer = resolve; });
    await p.act('movie-502', 'use');
    out.meanwhile = [button('use').disabled, button('remove').disabled];
    p.server.post = null;
    answer(p.server.answer);
    await settle();
    out.said = said(p);
    out.used = p.sent.posted.slice();
    await p.act('movie-502', 'remove');
    out.remove = p.sent.confirms[0].words.body;
    p.sent.confirms[0].answer(true);
    await settle();
    out.removed = p.sent.posted[p.sent.posted.length - 1];
    // The one of the next to last has been answered for.
    p.server.answer = asks({ more: 0 });
    await p.advance(31000);
    out.second = p.told('movie-502').file;

    // A refusal is said where the finger is, and one that never came goes once an answer does.
    p.server.post = () => Promise.reject(Object.assign(new Error('Couldn’t reach mediaman.'), { status: 0 }));
    await p.advance(400);
    await p.act('movie-502', 'use');
    out.lost = [p.told('movie-502').errors, p.sent.errors.slice()];
    await p.advance(31000);
    out.back = p.told('movie-502').errors;
    p.server.post = null;
    await p.act('movie-502', 'stop');
    out.stopped = p.sent.toasts[0];

    // The answer to a press asks about the next one, where the finger still is.
    const n = page({ answer: asks({ more: 1 }) });
    await n.open();
    n.server.answer = asks({ download: 'ref-2', file: 'B.mkv', more: 0 });
    n.row('movie-502').querySelector('[data-act="use"]').focus();
    await n.act('movie-502', 'use');
    out.onFold = n.doc.activeElement.getAttribute('data-act');
    await n.tap('movie-502', 'use');
    out.soon = n.sent.posted.map((x) => x[1].download);
    await n.advance(700);
    await n.tap('movie-502', 'use');
    out.later = n.sent.posted.map((x) => x[1].download);

    const q = page({ answer: asks({ replaces: [12], more: 0 }) });
    await q.open();
    out.replaces = q.told('movie-502').why;
    await q.act('movie-502', 'use');
    out.before = q.sent.posted.length;
    out.confirm = q.sent.confirms[0].words;
    q.sent.confirms[0].answer(true);
    await settle();
    out.replaced = q.sent.posted[0];

    const s = page({ answer: asks({ replaces: [12], more: 0, stops_pick: true, pick: 'A.Winter.Post.2160p-GRP' }) });
    await s.open();
    await s.act('movie-502', 'use');
    out.stopsPick = s.sent.confirms[0].words.body;

    const o = page({ answer: asks({ found: true, more: 0, evicts: false }) });
    await o.open();
    const why = o.told('movie-502').why;
    o.server.post = () => Promise.resolve({ ...asks({ found: true, more: 0 }), waits: true });
    await o.act('movie-502', 'use');
    out.noEviction = { why, asked: o.sent.confirms.length, posted: o.sent.posted, said: said(o) };

    // One that is downloaded goes in, or waits for room: the answer to the yes says which.
    out.goesIn = [];
    for (const waits of [false, true]) {
      const g = page({ answer: asks({ more: 0 }) });
      await g.open();
      g.server.post = () => Promise.resolve({ ...asks({ more: 0 }), waits });
      await g.act('movie-502', 'use');
      out.goesIn.push(said(g));
    }

    // A picked copy waits for room while another is asked about.
    const both = asks({ more: 0 });
    both.items.find((i) => i.key === 'movie-502').can = ['room', 'look', 'stop', 'use', 'remove'];
    const m = page({ answer: both });
    m.server.room = { ok: true, plan: 'aaaa', disk: 'Films', need: 8589934592, frees: 1, titles: [
      { id: '1', title: 'Marble Parade', season: null, bytes: 1, poster_url: '', watched_at: null, copy: 'found' },
    ] };
    await m.open();
    await m.act('movie-502', 'fold');
    const { help, inside } = m.told('movie-502');
    await m.act('movie-502', 'room');
    out.both = { help, inside, got: m.sent.got.slice(-1)[0], plan: m.told('movie-502').help };
    out.both.words = m.row('movie-502').querySelector('.dlp-plan .dlp-fact').textContent;
    const uses = () => m.sent.posted.filter((x) => x[0].endsWith('/use')).length;
    out.both.taps = [];
    for (const press of ['room-no', 'make']) {
      if (!m.row('movie-502').querySelector('[data-act="' + press + '"]')) await m.act('movie-502', 'room');
      await m.advance(1000);
      m.row('movie-502').querySelector('[data-act="' + press + '"]').focus();
      await m.tap('movie-502', press);
      const before = uses();
      const focus = m.doc.activeElement.getAttribute('data-act');
      await m.tap('movie-502', 'use');
      const doubled = uses() - before;
      await m.advance(1000);
      await m.tap('movie-502', 'use');
      out.both.taps.push({ focus, doubled, meant: uses() - before });
      await m.advance(1000);
    }

    out.ends = [];
    for (const more of [{ found: true, evicts: true }, { found: true }, {}]) {
      const e = page({ answer: asks({ ...more, more: 0, stops_pick: true, pick: 'A.Winter.Post.2160p-GRP' }) });
      await e.open();
      const why = e.told('movie-502').why;
      await e.act('movie-502', 'use');
      const asked = e.sent.confirms.map((c) => c.words);
      out.ends.push({ why, posted: e.sent.posted.length, title: asked.length && asked[0].title, body: asked.length && asked[0].body });
    }

    const fell = asks({ more: 0 });
    Object.assign(fell.items.find((i) => i.key === 'movie-502'), { room: { disk: 'Films', need: 1, said: 'plex' } });
    const u = page({ answer: fell });
    await u.open();
    out.short = { why: u.told('movie-502').why };
    u.server.post = () => Promise.reject(Object.assign(new Error('Try again later.'), { error: 'unavailable', status: 503 }));
    await u.act('movie-502', 'use');
    out.short.refused = u.told('movie-502').why;

    out.costs = [];
    for (const replaces of [[], [12]]) {
      const d = page({ answer: asks({ replaces, more: 0, evicts: true }) });
      await d.open();
      const why = d.told('movie-502').why;
      await d.act('movie-502', 'use');
      const { title, body } = d.sent.confirms[0].words;
      const before = d.sent.posted.length;
      d.sent.confirms[0].answer(true);
      await settle();
      out.costs.push({ why, title, body, before, posted: d.sent.posted[0][1], said: said(d) });
    }

    const v = page({ answer: asks({ more: 0 }) });
    await v.open();
    v.server.post = () => {
      v.server.answer = asks({ more: 0, evicts: true });
      return Promise.reject(Object.assign(new Error('Titles may be removed now. Look again.'), { error: 'changed', status: 409, data: {} }));
    };
    await v.act('movie-502', 'use');
    await settle();
    const changedWhy = v.told('movie-502').why;
    await v.advance(600);
    await v.act('movie-502', 'use');
    out.changed = { why: changedWhy, first: v.sent.posted[0][1], asked: v.sent.confirms.map((c) => c.words.title), sent: v.sent.posted.length };

    // What the room is for, beside a question: a picked copy, a new one, a season said yes to.
    out.rooms = [];
    const picked = { pick: 'A.Winter.Post.2160p-GRP', stops_pick: true };
    for (const [more, roomFor] of [[picked], [{}], [{}, 'Season 2']]) {
      const answer = asks({ more: 0, ...more });
      Object.assign(answer.items.find((i) => i.key === 'movie-502'), { can: ['room', 'stop', 'use', 'remove'], room: { disk: 'Films', need: 1, said: 'plex' }, room_for: roomFor });
      const t = page({ answer });
      t.server.room = { ok: true, plan: 'aaaa', disk: 'Films', need: 8589934592, frees: 1, titles: [
        { id: '1', title: 'Marble Parade', season: null, bytes: 1, poster_url: '', watched_at: null, copy: 'found' },
      ] };
      await t.open();
      const why = t.told('movie-502').why;
      await t.act('movie-502', 'fold');
      const button = t.told('movie-502').inside[0];
      await t.act('movie-502', 'room');
      const row = t.row('movie-502');
      out.rooms.push({ why, button, words: row.querySelector('.dlp-plan .dlp-fact').textContent, label: row.querySelector('.dlp-ask').getAttribute('aria-label') });
    }

    const r = page({ answer: asks({ videos: 0 }) });
    r.server.answer.items.find((i) => i.key === 'movie-502').can = ['stop', 'remove'];
    await r.open();
    out.unplaced = r.told('movie-502');

    const f = page({ answer: asks({ found: true, more: 0, evicts: true }) });
    await f.open();
    await f.act('movie-502', 'fold');
    out.found = f.told('movie-502').why;
    out.facts = f.row('movie-502').querySelector('.dlp-row__in').textContent;
    await f.act('movie-502', 'remove');
    out.refused = { posted: f.sent.posted.slice(), asked: f.sent.confirms.length, said: said(f) };
    await f.act('movie-502', 'use');
    out.room = f.sent.confirms[0].words;
    f.sent.confirms[0].answer(true);
    await settle();
    out.picked = f.sent.posted[f.sent.posted.length - 1];
    return out;
  },

  async room() {
    const p = page();
    await p.open();
    const plan = { ok: true, plan: 'aaaa', disk: 'Films', need: 25769803776, frees: 27917287424, titles: [
      { id: '1', title: 'Marble Parade', season: null, bytes: 11811160064, poster_url: '/api/poster/1', watched_at: '2025-11-14T20:10:00+00:00', copy: 'found' },
      { id: '2', title: 'The Yellow Letters', season: 2, bytes: 9663676416, poster_url: '', watched_at: null, copy: 'unchecked' },
    ] };
    p.server.room = plan;
    const ask = p.row('movie-502').querySelector('[data-act="room"]');
    ask.focus();
    await p.press(ask);
    const shown = p.row('movie-502').querySelector('.dlp-plan').textContent;
    const help = p.told('movie-502').help;
    const focus = p.doc.activeElement.className;
    // A tap just after the question comes answers it in no way.
    await p.tap('movie-502', 'make');
    await p.tap('movie-502', 'room-no');
    await p.advance(299);
    await p.tap('movie-502', 'make');
    const posted = p.sent.posted.length;
    const stands = p.told('movie-502').help;
    await p.advance(1000);
    p.server.post = () => Promise.reject(Object.assign(new Error('The list changed. Look again before removing.'), {
      error: 'changed', status: 409, data: { room: { ...plan, plan: 'bbbb', titles: plan.titles.slice(0, 1) } },
    }));
    await p.act('movie-502', 'make');
    const afterChange = { help: p.told('movie-502').help, errors: p.told('movie-502').errors };
    // The list changed under the finger: the same goes for the new one.
    await p.tap('movie-502', 'make');
    const postedAfterChange = p.sent.posted.length;
    await p.advance(600);
    p.server.post = () => Promise.resolve(changed(answers.admin, 'movie-502', { group: 'way', state: 'waiting_for_space', stuck: undefined, making: true, room: { disk: 'Films', need: 100, togo: 9663676416, share: 0 }, can: ['stop'] }));
    await p.act('movie-502', 'make');
    return { got: p.sent.got.filter((u) => u.endsWith('/room')), shown, help, focus, stands, posted, afterChange, postedAfterChange, sent: p.sent.posted, after: p.told('movie-502') };
  },

  /* What would go is on the page as the title comes to ask about a copy instead. */
  async roomThenKept() {
    const p = page();
    await p.open();
    p.server.room = { ok: true, plan: 'aaaa', disk: 'Films', need: 1, frees: 1, titles: [
      { id: '1', title: 'Marble Parade', season: null, bytes: 1, poster_url: '', watched_at: null, copy: 'found' },
    ] };
    await p.act('movie-502', 'room');
    const before = p.told('movie-502').help;
    const kept = { download: 'ref-1', file: 'A.mkv', videos: 1, bytes: 1, why: 'x', replaces: [], more: 0, found: false };
    p.server.answer = changed(answers.admin, 'movie-502', { stuck: 'doubt', why: '', room: undefined, can: ['stop', 'use', 'remove'], kept });
    await p.advance(31000);
    return { before, after: p.told('movie-502').help };
  },

  async roomWords() {
    const p = page();
    await p.open();
    const ask = async (titles, more) => {
      p.server.room = { ok: true, plan: 'p' + JSON.stringify([titles, more]).length, need: 8589934592, frees: 9663676416, titles, ...more };
      await p.act('movie-502', 'room');
      const out = [p.row('movie-502').querySelector('.dlp-fact').textContent, p.told('movie-502').help[1]];
      await p.advance(600);
      await p.act('movie-502', 'room-no');
      return out;
    };
    const film = { id: '1', title: 'Marble Parade', season: null, bytes: 1, poster_url: '', watched_at: null, copy: 'found' };
    const season = { ...film, id: '2', title: 'Salt Road', season: 2 };
    const out = {
      film: await ask([film]), films: await ask([film, film, film]), season: await ask([season]),
      mixed: await ask([film, season]), better: await ask([film], { stops: ['Glass Orchard'] }),
    };
    // Refused while it still says how the last press ended: one of the two is told.
    const said = changed(answers.admin, 'movie-502', { room: { disk: 'Films', need: 1, said: 'plex' } });
    p.server.answer = said;
    await p.advance(30000);
    out.ended = p.told('movie-502').why;
    p.server.room = new Error('Plex didn’t answer.');
    await p.act('movie-502', 'room');
    out.again = { why: p.told('movie-502').why, errors: p.told('movie-502').errors };
    return out;
  },

  async poll() {
    const p = page();
    const reads = () => p.sent.got.length;
    p.panel.prefetch();
    await settle();
    p.panel.prefetch();
    await settle();
    const shut = reads();
    await p.open();
    const busy = p.due();
    p.server.answer = { ...answers.admin, items: answers.admin.items.filter((i) => ['movie-501', 'movie-503'].includes(i.key)) };
    await p.advance(5000);
    const quiet = p.due();
    // The rows have just moved, and take no press until they are still.
    await p.advance(400);
    await p.act('movie-503', 'fold');
    const looking = changed(p.server.answer, 'movie-503', { looking: true });
    p.server.post = () => Promise.resolve(looking);
    p.server.answer = looking;
    await p.act('movie-503', 'look');
    const hurried = p.due();
    const button = p.told('movie-503').busy;
    p.server.answer = changed(looking, 'movie-503', { looking: false });
    await p.advance(2000);
    const after = p.due();
    p.panel.close(false);
    const n = reads();
    await p.advance(120000);
    return { shut, busy, quiet, hurried, button, toasts: p.sent.toasts, after, whileShut: reads() - n };
  },

  async outage() {
    const p = page();
    await p.open();
    p.server.answer = { ...answers.admin, outage: 'engine', items: [] };
    await p.advance(5000);
    const engine = { said: p.outage(), rows: p.qa('.dlp-row').length, when: p.told('movie-512').when, rate: p.q('.dlp__rate').textContent };
    p.server.refuse = { status: 0, message: 'no' };
    await p.advance(5000);
    const once = p.outage();
    await p.advance(5000);
    const unreached = { said: p.outage(), play: p.qa('.dlp-play').length, rows: p.qa('.dlp-row').length };
    p.server.refuse = null;
    p.server.answer = answers.admin;
    await p.press(p.q('[data-act="reach"]'));
    return { engine, once, unreached, back: { said: p.outage(), play: p.qa('.dlp-play').length > 0 } };
  },

  async stops() {
    const p = page();
    await p.open();
    const notes = () => p.qa('.dlp-outage').map((n) => n.textContent);
    const red = () => p.qa('.dlp-outage').map((n) => n.classList.contains('is-bad'));
    const rows = p.qa('.dlp-row').length;
    p.server.answer = { ...answers.admin, stops: ['indexers_off', 'folder_missing'] };
    await p.advance(5000);
    const said = notes();
    const marked = red();
    const held = p.told('movie-512').when;
    const kept = p.qa('.dlp-row').length === rows;
    p.server.answer = { ...answers.admin, stops: ['indexers_off'], items: [] };
    await p.advance(5000);
    const bare = { notes: notes().length, empty: !!p.q('.dlp-empty') };
    p.server.answer = answers.admin;
    // With nothing listed it asks less often.
    await p.advance(60000);
    return { said, marked, held, kept, bare, after: notes() };
  },

  async viewerOutage() {
    const p = page({ answer: answers.viewer });
    await p.open(false);
    const rows = p.qa('.dlp-row').length;
    p.server.answer = { ...answers.viewer, outage: 'unavailable', items: [] };
    await p.advance(5000);
    return { rows, after: p.qa('.dlp-row').length, said: p.outage() };
  },

  async again() {
    const p = page();
    await p.open();
    p.q('.dlp__body').scrollTop = 400;
    p.panel.close(true);
    await p.open();
    return { top: p.q('.dlp__body').scrollTop };
  },

  // Rows an admin has to act on, wherever the answer puts them, and one still being unpacked.
  async held() {
    const find = (key) => answers.admin.items.find((i) => i.key === key);
    const copy = { ...find('movie-508:better'), state: 'needs_attention', stuck: 'other', why: 'The copy is locked.',
      percent: null, minutes: null, play: null, can: ['another', 'stop'] };
    const room = { ...find('movie-503'), group: 'needs', state: 'needs_attention', stuck: 'room', told: 'no_space', why: '', can: ['look', 'stop'] };
    const unpacking = { ...find('movie-511'), can: ['stop'] };
    const p = page({ answer: { ...answers.admin, items: [room, unpacking, copy] } });
    await p.open();
    const out = { keys: p.keys(), heads: p.heads(), copy: p.told(copy.key), room: p.told(room.key) };
    await p.act(unpacking.key, 'fold');
    out.unpacking = p.told(unpacking.key).inside;
    // While it searches, the route says so only by no longer offering the look.
    const searching = { ...answers.admin, items: [{ ...room, can: ['stop'] }, unpacking, copy] };
    p.server.post = () => Promise.resolve(JSON.parse(JSON.stringify(searching)));
    p.server.answer = searching;
    await p.act(room.key, 'look');
    await p.advance(2000);
    out.next = p.due();
    out.posted = p.sent.posted;
    return out;
  },

  // A stuck row whose press sends it past the rows its new group shows, and one that goes to the fold.
  async followed() {
    const find = (key) => answers.admin.items.find((i) => i.key === key);
    const locked = { ...find('movie-508:better'), state: 'needs_attention', stuck: 'other', why: 'The copy is locked.', can: ['another', 'stop'] };
    // Two more on the way, so that group is cut short.
    const more = ['movie-601', 'movie-602'].map((key) => ({ ...find('movie-514'), key }));
    const start = { ...answers.admin, items: answers.admin.items.flatMap((i) => (i.key === locked.key ? [locked] : i.key === 'movie-514' ? [i, ...more] : [i])) };
    const p = page({ answer: start });
    await p.open();
    const seen = [];
    const scroll = Node.prototype.scrollIntoView;
    Node.prototype.scrollIntoView = function () { seen.push(this.getAttribute('data-k')); };
    const way = start.items.filter((i) => i.group === 'way').length;
    const press = async (key, act, more) => {
      const rest = start.items.filter((i) => i.key !== key);
      const at = more.group === 'way' ? rest.map((i) => i.group).lastIndexOf('way') + 1 : rest.length;
      p.server.answer = { ...start, items: [...rest.slice(0, at), { ...find(key), ...more }, ...rest.slice(at)] };
      const button = p.row(key).querySelector('[data-act="' + act + '"]');
      button.focus();
      await p.press(button);
      await p.advance(400);
      return { row: !!p.row(key), focus: !!p.row(key) && p.row(key).contains(p.doc.activeElement), heads: p.heads(), seen: seen.splice(0) };
    };
    const out = { way };
    out.resumed = await press('tv-602', 'resume', { group: 'way', state: 'downloading', stuck: undefined, can: ['stop'] });
    await p.press(p.q('[data-g="way"]'));
    await p.press(p.q('[data-g="way"]'));
    out.fewer = !!p.row('tv-602');
    out.copy = await press(locked.key, 'another', { group: 'back', state: 'searching', stuck: undefined, why: undefined, told: 'another', looking: true, can: ['stop'] });
    Node.prototype.scrollIntoView = scroll;
    return out;
  },

  // The body Stop sends for one row, given as an argument; with a second, only those seasons stay ticked.
  async stopBody() {
    const item = JSON.parse(process.argv[3]);
    const keep = JSON.parse(process.argv[4]);
    const p = page({ answer: { ok: true, admin: true, outage: null, setup: '', rate: 0, items: [item] } });
    await p.open();
    if (!p.row(item.key)) await p.press(p.q('[data-g="back"]'));
    await p.act(item.key, 'fold');
    await p.act(item.key, 'stop');
    const dialog = p.sent.confirms[0];
    if (dialog) {
      if (keep.length) dialog.card.querySelectorAll('input').forEach((b) => { b.checked = keep.includes(Number(b.getAttribute('value'))); });
      dialog.answer(true);
      await settle();
    }
    return p.sent.posted[0][1];
  },

  // What Stop's dialog says beside each season of one row, given as an argument.
  async stopLines() {
    const item = JSON.parse(process.argv[3]);
    const p = page({ answer: { ok: true, admin: true, outage: null, setup: '', rate: 0, items: [item] } });
    await p.open();
    if (!p.row(item.key)) await p.press(p.q('[data-g="back"]'));
    await p.act(item.key, 'fold');
    await p.act(item.key, 'stop');
    return p.sent.confirms[0].card.querySelectorAll('.keep-all-note').map((n) => n.textContent);
  },

  // What an opened row, given as an argument, says of each of its seasons.
  async seasonLines() {
    const item = JSON.parse(process.argv[3]);
    const p = page({ answer: { ok: true, admin: true, outage: null, setup: '', rate: 0, items: [item] } });
    await p.open();
    await p.act(item.key, 'fold');
    return p.row(item.key).querySelectorAll('.dlp-seasons li').map((li) => li.textContent);
  },

  async first() {
    const p = page();
    p.server.wait = true;
    p.panel.open(p.chip, true);
    const loading = p.qa('.dlp-skel').length;
    p.server.answer = { ...answers.admin, items: [] };
    p.sent.held[0]();
    p.server.wait = false;
    await settle();
    // The held answer was taken before the server's was changed, so read once more.
    await p.advance(30000);
    return { loading, empty: p.q('.dlp-empty') ? p.q('.dlp-empty').textContent : null };
  },

  async ways() {
    const out = {};
    for (const phone of [false, true]) {
      const p = page({ phone });
      await p.open();
      const opened = { focus: p.doc.activeElement.className, body: p.doc.body.style.overflow || '' };
      fire(p.doc, p.doc.body, 'keydown', { key: 'Escape' });
      opened.afterEscape = { open: p.panel.isOpen(), chip: p.doc.activeElement === p.chip, expanded: p.chip.getAttribute('aria-expanded'), body: p.doc.body.style.overflow || '' };
      await p.open();
      fire(p.doc, p.q('.dlp-row__main'), 'pointerdown');
      opened.inside = p.panel.isOpen();
      fire(p.doc, p.chip, 'pointerdown');
      opened.onChip = p.panel.isOpen();
      p.doc.activeElement = p.doc.body;
      fire(p.doc, p.doc.body, 'pointerdown');
      opened.outside = { open: p.panel.isOpen(), focus: p.doc.activeElement === p.chip };
      await p.open();
      // A dialog over the panel, a season picker say, holds it inert: what is pressed is the dialog's.
      p.q('#dlp').inert = true;
      fire(p.doc, p.doc.body, 'keydown', { key: 'Escape' });
      fire(p.doc, p.doc.body, 'pointerdown');
      opened.covered = p.panel.isOpen();
      p.q('#dlp').inert = false;
      await p.press(p.q('.dlp-play'));
      opened.played = p.panel.isOpen();
      out[phone ? 'phone' : 'desk'] = opened;
    }
    return out;
  },
};

scenarios[process.argv[2]](...process.argv.slice(3)).then((out) => process.stdout.write(JSON.stringify(out)));
