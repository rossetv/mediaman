// Runs the header's control (downloads/chip.js), the home page's row (watch/asked.js) and the
// Downloads panel side by side against the fake DOM, over the made-up answers of
// downloads_rows.json, and prints one scenario's outcome as JSON.
// Usage: node downloads_header_harness.js <scenario>
'use strict';
process.env.TZ = 'UTC';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const SAMPLE = require('./downloads_rows.json');

/* What a browser does that the fake DOM leaves out. */
Node.prototype.scrollTo = function () {};
Node.prototype.scrollIntoView = function () {};
Node.prototype.animate = function () {
  const run = {};
  setImmediate(() => { if (run.onfinish) run.onfinish(); });
  return run;
};
Object.defineProperty(Node.prototype, 'lastElementChild', { get() { return this.children[this.children.length - 1] || null; } });
Object.defineProperty(Node.prototype, 'hidden', {
  get() { return this.hasAttribute('hidden'); },
  set(v) { if (v) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); },
});

// What is over all of it in the moments that have something over them.
const OVER = {
  disk: { chip: { outage: 'no_space', stops: ['no_space'] } },
  quota: { chip: { outage: null, stops: ['used_up 2026-01-06T02:00:00+00:00'] } },
  away: { lost: true },
  out: { lost: true, signedOut: true },
};

function load(who, items) {
  const doc = makeDocument();
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).slice().forEach((fn) => fn(e));
  const chip = doc.body.appendChild(build(doc, ['button', { class: 'dl-chip', 'aria-label': 'Downloads' },
    ['span', { class: 'dl-chip__mark' }, ['circle', { class: 'dl-chip__fill' }], ['svg', { class: 'ico' }]],
    ['span', { class: 'dl-chip__say' }, ['span', {}]], ['span', { class: 'dl-chip__n' }]]));
  if (who === 'admin') chip.setAttribute('data-admin', '');
  doc.body.appendChild(build(doc, ['button', { class: 'profile-btn' }]));
  doc.body.appendChild(build(doc, ['div', { id: 'you' }]));
  doc.body.appendChild(build(doc, ['div', { class: 'watch-rows' }, ['div', { id: 'watch-asked', hidden: '' }]]));

  const clock = { now: Date.parse(SAMPLE.now), timers: [] };
  const toasts = [];
  const readers = [];
  let last = null;
  const window = {
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    addEventListener() {}, history: { state: null }, performance: { now: () => clock.now },
    location: { pathname: '/', search: '', assign() {} },
    UIFeedback: { toast: (words) => toasts.push(words), error() {} },
    MMWatch: {},
  };
  window.MM = {
    api: { poll: (fn) => fn, get: () => Promise.resolve({ items, complete: true }) },
    inertPage: { hold() {}, release() {} },
    downloading: {
      subscribe: (fn) => { readers.push(fn); if (last) fn(last); return () => {}; },
      last: () => last, now() {}, hide() {}, look() {}, settle() {}, panel() {},
      importing: () => false, label: {},
    },
  };
  const ctx = vm.createContext({
    window, document: doc, MM: window.MM, MMWatch: window.MMWatch, console, Promise,
    Date: class extends Date {
      constructor(...a) { if (a.length) super(...a); else super(clock.now); }
      static now() { return clock.now; }
    },
    setTimeout: (fn, ms) => clock.timers.push({ fn, at: clock.now + (ms || 0) }),
    clearTimeout: (id) => { if (clock.timers[id - 1]) clock.timers[id - 1].fn = () => {}; },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    matchMedia: window.matchMedia,
  });
  // The pane's shell: where the chip's press asked to go.
  const went = [];
  window.MM.you = { go: (to) => went.push(to), shown: () => went.length > 0 };
  const lose = require('./fake_reach')(ctx);
  const run = (f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx);
  ['watch/day.js', 'core/dom.js', 'downloads/say.js', 'downloads/move.js', 'downloads/list.js', 'downloads/act.js', 'downloads/panel.js', 'downloads/chip.js', 'watch/core.js'].forEach(run);
  const watch = window.MMWatch;
  watch.browse = { card: (i) => build(doc, ['article', { class: 'watch-card' }, ['a', { class: 'watch-card__link', href: i.href },
    ['span', { class: 'watch-card__poster' }], ['span', { class: 'watch-card__sub' }, 'Movie']]]) };
  watch.expand = { head: (id, title) => build(doc, ['div', {}, ['h2', {}, title]]), row() {}, source() {} };
  watch.marks = { continues: () => false };
  watch.address = { putRowsBack() {} };
  watch.keep = { growIn() {}, foldAway: (n) => n.remove(), fromRow: (card) => { card.remove(); return { focus: null }; } };
  run('watch/asked.js');

  const text = (node) => (node ? node.textContent : '');
  return {
    doc, chip, toasts, lose, panel: window.MM.downloads.panel,
    async tell(state) {
      last = Object.assign({ summary: {}, items: [], own: [], rows: [], quiet: [], chip: null, setup: '', lost: false, at: clock.now }, state);
      readers.forEach((fn) => fn(last));
      await settle();
    },
    async pass(ms) {
      clock.now += ms;
      clock.timers.filter((t) => t.at <= clock.now).forEach((t) => { const fn = t.fn; t.fn = () => {}; t.at = Infinity; fn(); });
      await settle();
    },
    // The press, and Downloads as it then stands, drawn by the same list.
    async open() {
      click(doc, chip);
      const box = doc.body.appendChild(doc.createElement('div'));
      window.MM.downloads.panel.show(box, { admin: who === 'admin' });
      await settle();
    },
    went,
    header: () => ({
      mode: ['on', 'ready', 'stopped', 'off'].filter((m) => chip.classList.contains('is-' + m)).join(' '),
      word: chip.classList.contains('has-say') ? text(chip.querySelector('.dl-chip__say').firstElementChild) : '',
      n: chip.querySelector('.dl-chip__n').textContent,
      label: chip.getAttribute('aria-label'),
    }),
    // Each card's line, by key.
    cards: () => Object.fromEntries(doc.body.querySelectorAll('.watch-card').map((c) => [c.getAttribute('data-asked'),
      text(c.querySelector('.asked-state__text'))])),
    // Each poster's time, or state, by key, with those folded away unfolded; of one looked for, none.
    async rows() {
      const more = doc.body.querySelector('[data-act="all"]');
      if (more) { click(doc, more); await settle(); }
      return Object.fromEntries(doc.body.querySelectorAll('li.sh').map((li) => {
        const when = li.querySelector('.sh__word');
        const seen = when.querySelector('[aria-hidden]');
        const said = when.childNodes.filter((n) => n.tagName !== 'SMALL').map(text).join('');
        return [li.getAttribute('data-row'), seen ? text(seen) : said.replace('Looks again: ', '')];
      }));
    },
  };
}

async function moment(name, who) {
  const answer = SAMPLE.moments[name][who];
  const items = answer.rows.filter((r) => r.mine).map((r) => ({ key: r.key, title: r.title, href: r.href, state: 'downloading' }));
  const p = load(who, items);
  const over = OVER[name] || {};
  const state = { rows: over.signedOut ? [] : answer.rows, quiet: answer.quiet || [] };
  // mediaman is lost, or wants a sign-in, after it has answered once.
  if (over.lost) await p.tell(state);
  if (name === 'away') p.lose(true);
  await p.tell(Object.assign(state, over));
  const header = p.header();
  const cards = p.cards();
  await p.open();
  return { went: p.went, header, cards, rows: await p.rows(), states: answer.rows.map((r) => [r.key, r.state, r.title]) };
}

const scenarios = {
  async moments() {
    const out = {};
    for (const name of Object.keys(SAMPLE.moments)) {
      for (const who of ['admin', 'member']) out[name + ' ' + who] = await moment(name, who);
    }
    return out;
  },
  // A show of theirs comes with only some of its episodes, and nothing more is coming.
  async partly_ready() {
    const p = load('admin', []);
    const item = (state) => ({ key: 'a', tmdb_ref: 'tmdb-tv-7', title: 'Small Hours', mine: true, state, href: '/title/a' });
    await p.tell({ items: [item('downloading')] });
    await p.tell({ items: [item('ready')], own: [{ key: 'tv-7', ready: 3, of: 6, play: '/watch/play/7' }] });
    return { header: p.header(), toasts: p.toasts };
  },
  // One of this person's own comes while the panel is shut, and another while it is open.
  async ready() {
    const p = load('admin', []);
    const rows = SAMPLE.moments.one.admin.rows;
    const item = (key, state) => ({ key, title: 'Film ' + key, mine: true, state, href: '/title/' + key });
    await p.tell({ rows, items: [item('a', 'downloading'), item('b', 'downloading')] });
    await p.tell({ rows: [], items: [item('a', 'ready'), item('b', 'downloading')] });
    const shut = p.header();
    await p.pass(6000);
    const after = p.header();
    await p.open();
    await p.tell({ rows: [], items: [item('a', 'ready'), item('b', 'ready')] });
    return { shut, after, open: p.header(), toasts: p.toasts };
  },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)));
