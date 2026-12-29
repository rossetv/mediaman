// Runs the real history.js against the fake DOM and prints one scenario's outcome as JSON.
// Usage: node history_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

process.env.TZ = 'Asia/Kolkata';

const { Node, makeDocument, build, click, settle } = require('./fake_dom.js');

Object.defineProperty(Node.prototype, 'lastElementChild', { get() { return this.children[this.children.length - 1] || null; } });
Object.defineProperty(Node.prototype, 'open', { get() { return this.hasAttribute('open'); } });

Node.prototype.value = '';

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const RealDate = Date;
const NOW = RealDate.UTC(2026, 10, 25, 12, 0);
class FixedDate extends RealDate {
  constructor(...a) { if (a.length) super(...a); else super(NOW); }
}

const at = (t) => ({ key: 'when', label: 'When', value: t.replace('T', ' ').replace('Z', ' UTC'), at: t, empty: false });
const whose = (i) => {
  const kind = !i.actor || /login.failed|opted_/.test(i.action) ? 'system' : i.avatar ? 'account' : 'former';
  return { kind, name: kind === 'system' ? 'mediaman' : i.actor, value: kind === 'former' ? '~former:' + i.actor : kind === 'system' ? '~mediaman' : i.actor };
};
const item = (id, more) => { const i = raw(id, more); return { who: whose(i), ...i }; };
const raw = (id, more) => ({
  id, action: 'downloaded', action_label: 'downloaded', line_title: 'Film ' + id, title: 'Film ' + id, summary: 'Added to downloads',
  is_security: false, created_at: '2026-11-24T20:15:03Z', actor: 'ana', avatar: '/a/1', ip: null,
  fields: [at('2026-11-24T20:15:03Z'), { key: 'who', label: 'Who', value: 'ana', empty: false }, { key: 'space', label: 'Space freed', value: 'Not recorded', empty: true },
    { key: 'record', label: 'Stored record', value: '<i>', empty: false }], ...more,
});
const PEOPLE = [{ value: 'ana', username: 'ana', kind: 'account', avatar: '/a/1' }, { value: 'bob', username: 'bob', kind: 'account', avatar: '/a/2' },
  { value: '~former:bob', username: 'bob', kind: 'former', avatar: null }, { value: '~mediaman', username: 'mediaman', kind: 'system', avatar: null }];
const page = (ids, next, total, n) => ({ page: n || 1, items: ids.map((i) => item(i)), next_cursor: next, total: total === undefined ? ids.length : total });

function open(opts) {
  opts = { search: '', items: [item(5), item(6)], cursor: null, total: 2, admin: true, filters: {}, shown: true, ...opts };
  const doc = makeDocument();
  doc.readyState = 'complete';
  const timers = [];
  const toasts = [];
  const copied = [];
  const steps = [];
  const own = [];
  const asked = [];
  const menus = [];
  const listeners = {};
  const win = {
    location: { href: 'http://mm.test/?you=history' },
    innerWidth: opts.width || 1280, innerHeight: 900, scrollY: 0, isSecureContext: true,
    matchMedia: () => ({ matches: !!opts.reduced }),
    setTimeout: (fn, ms) => { const t = { fn, ms }; timers.push(t); return t; },
    clearTimeout: (t) => { if (t) t.fn = () => {}; },
    requestAnimationFrame: (fn) => timers.push({ fn, ms: 16 }),
    getComputedStyle: (n) => ({ visibility: n.matches('.hx-x') && !n.parentNode.matches('.has-q') ? 'hidden' : 'visible', animationDuration: '0.2s', animationTimingFunction: 'ease', top: '52px' }),
    addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); },
    scrollTo() {}, AbortController,
  };
  /* The pane's place in the address is the shell's: the page writes none of its own. */
  win.history = {
    pushState: (_s, _t, url) => own.push('push ' + url),
    replaceState: (_s, _t, url) => own.push('replace ' + url),
  };
  win.window = win;
  win.performance = win.performance || performance;
  const ctx = {
    window: win, document: doc, URL, URLSearchParams, Date: FixedDate, Node,
    navigator: { clipboard: { writeText: (t) => { copied.push(t); return Promise.resolve(); } } },
  };
  vm.createContext(ctx);
  const group = doc.body.appendChild(build(doc, ['div', { 'data-you-group': 'history' }, ['div', { class: 'you-view', 'data-view': 'history', 'data-title': 'Activity' }]]));
  const view = group.firstElementChild;
  const root = view.appendChild(build(doc, ['div', { 'data-hist': '' },
    ['div', { class: 'ac-tools hx-tools' }, ['form', { class: 'ac-search' }, ['input', { class: 'ac-find' }], ['button', { class: 'ac-x' }]],
      ['div', { class: 'ac-chips hx-chips' }]],
    ['span', { class: 'ac-sum' }, ['span', {}], ['button', { 'data-hist-clear': '' }]],
    ['div', { class: 'hx-list', tabindex: '-1' }], ['div', { class: 'hx-more' }], ['span', { 'data-hist-said': '' }]]));
  view.appendChild(build(doc, ['script', { id: 'history-data' }, JSON.stringify({
    admin: opts.admin, me: 'ana', people: opts.people || PEOPLE,
    actions: opts.actions || [['kept', 'Kept'], ['plays', 'Plays']], filters: opts.filters, filterLabel: '',
    items: opts.items, cursor: opts.cursor, total: opts.total, page: opts.page || 1, openId: null,
  })]));
  group.appendChild(build(doc, ['div', { class: 'hx-veil' }]));
  group.appendChild(build(doc, ['div', { class: 'hx-menu' }]));
  /* The end of the list is far down, so nothing more is asked for until a test scrolls. */
  const more = root.querySelector('.hx-more');
  let far = true;
  more.getBoundingClientRect = () => ({ top: far ? 5000 : 500 });
  const scroller = doc.createElement('div');
  scroller.scrollTop = 0;
  scroller.getBoundingClientRect = () => ({ top: 60, bottom: 900 });
  scroller.scrollTo = () => {};
  let shown = opts.shown;
  let h = opts.search.replace(/^\?/, '');
  const address = {
    read: () => new URLSearchParams(h),
    write: (params, how) => {
      h = new URLSearchParams(params).toString();
      steps.push(how + ' /history' + (h ? '?' + h : ''));
    },
  };
  const url = () => 'http://mm.test/history' + (h ? '?' + h : '');
  vm.runInContext(fs.readFileSync(path.join(JS, 'core/dom.js'), 'utf8'), ctx);
  win.MM.api = {
    get: (url, o) => new Promise((resolve, reject) => (url.startsWith('/api/history/menu') ? menus : asked).push({ url, resolve, reject, signal: o && o.signal })),
  };
  let closed = 0;
  win.MM.you = {
    shown: (g) => shown && g === 'activity', scroller: (v) => (v === 'history' ? scroller : null),
    close: () => { closed += 1; return Promise.resolve(true); },
  };
  win.MM.parts = {
    say: (m, o) => toasts.push(o && o.error ? 'error: ' + m : m),
    note: (o) => {
      const node = build(doc, ['div', { class: 'st-note' }, o.title, o.text, ['button', { 'data-hist-retry': '' }, o.action.label]]);
      node.querySelector('button').addEventListener('click', () => o.action.onPress());
      return node;
    },
  };
  win.MM.history = { address };
  win.MMWatch = { core: { standIn: (box, item, src) => {
    box.setAttribute('data-tint', item.title);
    if (!src) box.setAttribute('data-noart', item.media_type || '');
  } } };
  const run = () => vm.runInContext(fs.readFileSync(path.join(JS, 'history.js'), 'utf8'), ctx);
  run();
  const q = (s) => doc.querySelector(s);
  const input = root.querySelector('input');
  const fire = (el, type, e) => (el.listeners[type] || []).forEach((fn) => fn({ target: el, preventDefault() {}, ...e }));
  return {
    doc, win, root, view, closed: () => closed, more, toasts, copied, steps, own, asked, menus, timers, q, input, fire, scroller, listeners, url, run,
    show: (on, again) => { shown = on; fire(doc, on ? 'mm:you-shown' : 'mm:you-hidden', { detail: { group: 'activity', view: 'history', again: !!again } }); },
    rows: () => root.querySelectorAll('.hist'),
    ids: () => root.querySelectorAll('.hist').map((r) => r.getAttribute('data-event')),
    tick: (max) => timers.splice(0).filter((t) => (t.ms <= (max || 1e9) ? (t.fn(), false) : true)).forEach((t) => timers.push(t)),
    type: (text) => { input.value = text; fire(input, 'input'); },
    resize: () => listeners.resize.forEach((fn) => fn()),
    scroll: () => { far = false; fire(scroller, 'scroll'); far = true; },
    back: (search) => { h = search.split('#')[0].replace(/^\?/, ''); fire(doc, 'mm:you-shown', { detail: { group: 'activity', view: 'history', back: true } }); },
    pick: (k, v) => {
      click(doc, root.querySelector(`[data-menu="${k}"]`));
      click(doc, q('.hx-menu').querySelector(`[data-v="${v}"]`));
    },
    line: (i) => root.querySelectorAll('.hx-l1')[i].textContent,
    press: (s) => click(doc, root.querySelector(s)),
  };
}

/* Events of the reader's 25 November, but where another day is named; the times are UTC. */
const on = (t, day) => [at(`${day || '2026-11-25'}T${t}:00Z`)];
const play = (id, who, t, more) => item(id, {
  action: 'play', action_label: 'finished', line_title: 'The Salt Road', summary: '', actor: who, plex_rating_key: '77', media_type: 'movie',
  year: 2023, runtime_text: '1 h 52 min', finished: true, episodes: [], fields: on(t), ...more,
});
const sec = (id, event, t, more) => item(id, {
  action: 'sec:' + event, action_label: 'security', line_title: event, summary: '', is_security: true, actor: 'bob', ip: '10.0.0.1', fields: on(t), ...more,
});
const deed = (id, action, t, title, more) => item(id, {
  action, action_label: action, line_title: title, summary: '', actor: '', media_type: 'movie', detail: 'keep_free:Films', fields: on(t), ...more,
});
const got = (id, t, title, more) => item(id, {
  action: 'came_in', action_label: 'came in', before: '', after: 'came in', line_title: title, summary: '', actor: '', media_type: 'movie', fields: on(t), ...more,
});
const GB = 1024 ** 3;
const MIXED = [
  play(1, 'ana', '11:50'),
  play(2, 'bob', '11:48'),
  // Sixteen minutes before the one it follows.
  play(3, 'cid', '11:32'),
  sec(4, 'logout', '11:20'),
  sec(5, 'login.success', '11:00', { ip: '10.0.0.2' }),
  sec(6, 'login.second_step', '10:59'),
  sec(7, 'login.success', '10:30'),
  sec(8, 'login.success', '10:20', { actor: 'ana' }),
  sec(9, 'login.failed', '10:10'),
  sec(10, 'login.failed', '10:05'),
  sec(11, 'login.code_failed', '10:00'),
  sec(12, 'login.failed', '09:55', { actor: 'nobody' }),
  sec(13, 'login.failed', '09:50', { actor: 'someone' }),
  sec(14, 'reauth.granted', '09:45'),
  sec(15, 'reauth.passkey', '09:40'),
  sec(16, 'passkey.added', '09:35'),
  sec(17, 'passkey.added', '09:30'),
  got(18, '09:20', 'Foxglove Summer'),
  deed(19, 'downloaded', '09:10', 'Foxglove Summer', { actor: 'ana', media_type: '' }),
  got(20, '09:05', 'Low Tide'),
  got(21, '09:04', 'Low Tide', { media_type: 'tv' }),
  deed(22, 'downloaded', '09:03', 'Low Tide', { actor: 'ana', media_type: '' }),
  got(23, '09:02', 'Twin', { tmdb_id: 1 }),
  got(24, '09:01', 'Twin', { tmdb_id: 2 }),
  deed(25, 'deleted', '09:00', 'Copper Lane', { space_bytes: 30 * GB }),
  deed(26, 'deleted', '08:59', 'The Long Coast', { space_bytes: 27 * GB + 0.92 * GB }),
  deed(27, 'evicted', '08:50', 'Dockside'),
  deed(28, 'evicted', '08:49', 'Windward', { detail: 'for:Brightwater' }),
  deed(29, 'snoozed', '08:40', 'Marble Parade', { actor: 'ana' }),
  deed(30, 'kept', '08:39', 'Paper Lanterns', { actor: 'ana' }),
  deed(31, 'kept_show', '08:38', 'Night Ferry', { actor: 'ana', media_type: 'tv' }),
  deed(32, 'unprotected', '08:30', 'Marble Parade', { actor: 'ana' }),
  deed(33, 'removed_show_keep', '08:29', 'Night Ferry', { actor: 'ana', media_type: 'tv' }),
  deed(34, 'delete_failed', '08:20', 'Copper Lane'),
  deed(35, 'delete_failed', '08:19', 'Copper Lane'),
  sec(36, 'logout', '11:00', { actor: 'bob', fields: on('11:00', '2026-11-23') }),
];
/* Each row of the list, with the events it holds. */
const told = (h) => h.root.querySelectorAll('.hx-card').flatMap((card) => card.children.map((r) => {
  const inner = r.querySelectorAll('.hist');
  const sub = r.querySelector('.hx-l2');
  return {
    ids: inner.length ? inner.map((x) => x.getAttribute('data-event')) : [r.getAttribute('data-event')],
    line: r.querySelector('.hx-l1').textContent, sub: sub ? sub.textContent : '',
    bad: !!r.querySelector('.ac-mark--warn'),
  };
}));

const scenarios = {
  outcomes: () => {
    const came = (action, before, after, summary) => ({ action, before, after, summary: summary || '', actor: '' });
    const rows = [
      came('came_in', '', 'came in', 'Season 1, episodes 1 to 3'),
      came('replaced', 'A new copy of', 'replaced the old one'),
      came('not_got', 'No working copy of', 'was found'),
      came('cancelled_yours', 'bob cancelled your request for', ''),
      { action_label: 'asked for another copy of', summary: '' },
      { action: 'download_cancelled', action_label: 'cancelled a new copy of', summary: '' },
    ].map((more, i) => item('e:' + i, { line_title: 'Film 1', ...more }));
    /* One to a list: all are of one title, so together they would share a row. */
    return rows.map((row) => {
      const r = open({ items: [row] }).rows()[0];
      const sub = r.querySelector('.hx-l2');
      return [r.querySelector('.hx-l1').textContent, sub ? sub.textContent : '', /hx-act--(\w+)/.exec(r.querySelector('.hx-act').getAttribute('class'))[1]];
    });
  },
  // Put away while an answer is on its way, where nothing has a place: no page follows it.
  putAway: async () => {
    const h = open({ cursor: 'a', total: 9 });
    h.show(false);
    h.show(true);
    h.show(false);
    h.more.getBoundingClientRect = () => ({ top: 0 });
    h.asked[0].resolve(page([7, 5], 'b', 9));
    await settle();
    const away = h.asked.map((a) => a.url);
    h.show(true);
    return { away, back: h.asked.slice(away.length).map((a) => a.url) };
  },
  // Typed and put away at once: nothing is searched for, and the field says what the list is of.
  typedAway: () => {
    const h = open();
    h.type('abc');
    h.show(false);
    h.tick();
    return [h.steps, h.asked.length, h.input.value];
  },
  // The list failed under a filter and comes back the same as it last was; one read meanwhile stays.
  freshenAfter: async () => {
    const h = open();
    h.pick('action', 'kept');
    h.asked.pop().reject(new Error('x'));
    await settle();
    const failed = h.ids().length;
    h.show(false);
    h.show(true);
    h.asked[h.asked.length - 1].resolve(page([5, 6]));
    await settle();
    const read = open();
    read.show(false);
    read.show(true);
    read.scroller.scrollTop = 350;
    read.asked[0].resolve(page([7, 5]));
    await settle();
    return { failed, back: h.ids(), read: read.ids() };
  },
  // The pane is shown again: what is newest now, the same or not, and where nothing is asked.
  freshen: async () => {
    const again = (opts, before) => {
      const h = open(opts);
      h.show(false);
      if (before) before(h);
      h.show(true);
      return h;
    };
    const same = again();
    const row = same.rows()[0];
    same.asked[0].resolve(page([5, 6]));
    await settle();
    const newer = again();
    newer.asked[0].resolve(page([7, 5]));
    await settle();
    const failed = again();
    failed.asked[0].reject(new Error('x'));
    await settle();
    return {
      asked: same.asked.map((a) => a.url), same: [same.ids(), same.rows()[0] === row], newer: newer.ids(),
      filtered: again({ search: '?action=kept', filters: { action: 'kept' } }).asked.map((a) => a.url),
      deep: again({}, (h) => { h.scroller.scrollTop = 900; }).asked.length,
      rowOpen: again({}, (h) => h.rows()[0].setAttribute('open', '')).asked.length,
      failed: { ids: failed.ids(), asks: failed.asked.length - 1 },
    };
  },
  // An event opened in a shared row: does the list ask again with the row open, and with it folded?
  freshenShared: () => {
    const again = (folded) => {
      const h = open({ items: [play(1, 'ana', '10:00'), play(2, 'bob', '09:50')] });
      const lot = h.root.querySelector('.hist--lot');
      click(h.doc, lot.querySelector('.hist-sum'));
      click(h.doc, lot.querySelectorAll('.hist')[0].querySelector('.hist-sum'));
      if (folded) click(h.doc, lot.querySelector('.hist-sum'));
      h.show(false);
      h.show(true);
      return { asks: h.asked.length, linked: h.url().includes('event=') };
    };
    return { open: again(false), folded: again(true) };
  },
  // A person's picture in a row loads as it nears the screen, off the main thread.
  avatarPicture: () => {
    const img = open().root.querySelector('.gl-face img');
    return { src: img.getAttribute('src'), loading: img.getAttribute('loading'), decoding: img.getAttribute('decoding') };
  },
  // A row's picture is asked for at three times the size it is drawn at; the filters draw none.
  avatarSizes: () => {
    const mine = '/api/avatars/1?v=ab';
    const h = open({ search: '?user=ana', filters: { user: 'ana' }, items: [item(5, { avatar: mine })], people: [{ ...PEOPLE[0], avatar: mine }, ...PEOPLE.slice(1)] });
    h.press('[data-menu="user"]');
    const srcs = (where) => where.querySelectorAll('img').map((i) => i.getAttribute('src'));
    return { row: srcs(h.root.querySelector('.ac-who')), chip: srcs(h.root.querySelector('[data-menu="user"]')), menu: srcs(h.q('.hx-menu')) };
  },
  toggle: () => {
    const h = open({});
    const first = h.rows()[0];
    const sum = first.querySelector('.hist-sum');
    const fold = sum.nextElementSibling;
    const state = () => ({ open: first.open, expanded: sum.getAttribute('aria-expanded'), inert: fold.inert, url: h.url() });
    click(h.doc, sum);
    const out = { opened: state() };
    click(h.doc, sum);
    return { ...out, folded: state(), steps: h.steps };
  },
  // Read again after mediaman had not answered: what was opened stays open and what is typed stays.
  again: async () => {
    const h = open({});
    click(h.doc, h.rows()[0].querySelector('.hist-sum'));
    h.input.value = 'half typed';
    h.show(true, true);
    h.asked[0].resolve(page([7, 5, 6]));
    await settle();
    return { ids: h.ids(), open: h.rows().filter((r) => r.open).map((r) => r.getAttribute('data-event')), typed: h.input.value };
  },
  // Each event leads to the page it is about, for a person who has that page.
  pages: () => {
    const rows = (admin) => {
      const sec = (id, event, actor) => item(id, { action: 'sec:' + event, is_security: true, actor: actor || 'ana', avatar: '/a/1', summary: '', line_title: 'L' });
      const dl = item(1, { action: 'downloaded' });
      const gone = item(2, { action: 'evicted', actor: null, avatar: null });
      const played = item(3, { action: 'play', episodes: [], media_type: 'movie', line_title: 'P' });
      const items = [dl, gone, played, sec(4, 'tv.paired'), sec(5, 'passkey.added'), sec(6, 'passkey.added', 'bob'), sec(7, 'user.created'), sec(8, 'settings.write'),
        { ...sec(9, 'user.asking'), person: 3 }];
      return items.map((i) => {
        const b = open({ admin, items: [i] }).root.querySelector('[data-you-go]');
        return b && b.getAttribute('data-you-go');
      });
    };
    return { admin: rows(true), viewer: rows(false) };
  },
  posters: () => {
    const h = open({ items: [item(1, { action: 'play', episodes: [], media_type: 'movie', line_title: 'P', poster: '/p/1' }),
      item(2, { action: 'deleted', media_type: 'tv', line_title: 'Q\u00a0\u00b7\u00a0Season 2', poster: '' }),
      item(3, { action: 'sec:logout', is_security: true, poster: '/p/3' })] });
    return h.root.querySelectorAll('.gl-poster').map((b) => [
      b.getAttribute('data-tint'), b.getAttribute('data-noart'), b.querySelector('img') && b.querySelector('img').getAttribute('src')]);
  },
  find: async () => {
    const h = open({ items: [], total: 0 });
    h.press('[data-hist-find]');
    await settle();
    return h.closed();
  },
  copy: async () => {
    const h = open({ search: '?event=5' });
    click(h.doc, h.rows()[0].querySelector('[data-hist-copy]'));
    await settle();
    return { copied: h.copied, toasts: h.toasts, open: h.rows()[0].open };
  },
  days: () => {
    const h = open({ items: [item(1, { fields: [at('2026-11-25T01:00:00Z')] }), item(2, { fields: [at('2026-11-24T20:15:03Z')] }),
      item(3, { fields: [at('2026-11-24T10:00:00Z')] }), item(4, { fields: [at('2025-01-02T10:00:00Z')] }), item(5, { created_at: 'soon', fields: [] })] });
    return { days: h.root.querySelectorAll('.hx-day').map((d) => d.getAttribute('data-day')), sizes: h.root.querySelectorAll('.hx-day').map((d) => d.querySelectorAll('.hist').length) };
  },
  endOfToday: () => {
    const h = open({ items: [item(1, { fields: [at('2026-11-25T01:00:00Z')] })], total: 1 });
    const back = open({ items: [item(1, { fields: [at('2026-11-24T10:00:00Z')] })], total: 1 });
    return [h.more.textContent, back.more.textContent];
  },
  more: async () => {
    const h = open({ cursor: 'c1', total: 4 });
    h.scroll();
    h.scroll();
    h.asked[0].resolve(page([6, 7, 8], null, null));
    await settle();
    h.scroll();
    return { asked: h.asked.map((a) => a.url), ids: h.ids(), end: h.more.textContent, said: h.q('[data-hist-said]').textContent };
  },
  moreFails: async () => {
    const h = open({ cursor: 'c1', total: 4 });
    h.scroll();
    h.asked[0].reject(new Error('no'));
    await settle();
    h.scroll();
    const failed = { text: h.more.textContent, asked: h.asked.length };
    h.press('.hx-fail [data-hist-more]');
    h.asked[1].resolve(page([7], null, null));
    await settle();
    return { failed, again: h.asked[1].url, ids: h.ids(), focus: h.doc.activeElement.closest('.hist').getAttribute('data-event') };
  },
  filterDuringMore: async () => {
    const h = open({ cursor: 'c1', total: 4 });
    h.scroll();
    h.pick('action', 'plays');
    h.scroll();
    h.asked[1].resolve(page([9], null));
    await settle();
    h.asked[0].resolve(page([7, 8], null, null));
    await settle();
    return { asked: h.asked.map((a) => a.url), ids: h.ids() };
  },
  typing: async () => {
    const h = open({});
    ['h', 'ha', 'har'].forEach(h.type);
    const before = h.asked.length;
    h.tick(200);
    const once = h.asked.map((a) => a.url);
    h.type('harbour');
    h.tick(200);
    h.asked[1].resolve(page([8], null));
    await settle();
    h.asked[0].resolve(page([1, 2, 3], null));
    await settle();
    return { before, once, ids: h.ids(), steps: h.steps };
  },
  back: async () => {
    const h = open({});
    h.pick('user', 'bob');
    const url = h.url();
    h.asked[0].resolve(page([8], null));
    await settle();
    const filtered = h.ids();
    h.back('');
    const askedBack = h.asked[h.asked.length - 1].url;
    h.asked[h.asked.length - 1].resolve(page([5, 6], null));
    await settle();
    return { url, askedFor: h.asked[0].url, filtered, askedBack, ids: h.ids(), chips: h.root.querySelectorAll('.is-set').length };
  },
  viewer: () => {
    const h = open({ admin: false, search: '?user=bob&date=today' });
    return { chips: h.root.querySelectorAll('[data-menu]').map((b) => b.getAttribute('data-menu')), asked: h.asked[0].url };
  },
  dates: () => ['today', 'yesterday', 'week', '2026-11-01..2026-11-03', '2026-02-31..', '..2026-11-03'].map((d) => {
    const h = open({ search: '?date=' + d });
    return h.asked.length ? Object.fromEntries(new URL('http://x' + h.asked[0].url).searchParams) : null;
  }),
  settingsPages: () => ['Plex url, Plex token', 'Openai api key', 'Plex url, Openai api key', 'Google cast enabled'].map((value) => {
    const h = open({ admin: true, items: [item(1, { action: 'sec:settings.write', is_security: true, actor: 'ana', summary: '', line_title: 'L', fields: [{ key: 'detail', label: 'Settings', value, empty: false }] })] });
    const b = h.root.querySelector('[data-you-go]');
    return b && b.getAttribute('data-you-go');
  }),
  lines: () => {
    const sec = (event, actor, avatar, more) => item(1, { action: 'sec:' + event, is_security: true, actor, avatar, summary: '', line_title: 'Label', ...more });
    const said = (label, value) => ({ key: 'detail', label, value, empty: false });
    const play = (more) => item(1, { action: 'play', media_type: 'tv', summary: 'S1E2', episodes: [{ label: 'S1E2 · Two', finished: true }], finished: true, line_title: 'Show', ...more });
    return [
      item(1), item(1, { action: 'deleted', actor: null, avatar: null }), item(1, { actor: 'old', avatar: null }),
      item(1, { actor: 'old@x.org', avatar: null }), sec('login.failed', 'hunter2', null), sec('login.failed', 'bob', null),
      sec('subscriber.opted_out', 'a@x.org', null), sec('subscriber.opted_in', 'a@x.org', null), sec('odd.event', 'ana', '/a/1'), sec('user.created', 'ana', '/a/1', { summary: 'eve (viewer)', fields: [said('New user', 'eve'), said('Role', 'Viewer')] }),
      sec('user.created', 'ana', '/a/1', { summary: 'root (admin)', fields: [said('New user', 'root'), said('Role', 'Admin')] }), sec('reauth.granted', 'ana', '/a/1'), sec('scan.cleared', 'ana', '/a/1'),
      sec('user.password_reset', 'ana', '/a/1', { summary: 'eve', fields: [said('User', 'eve')] }),
      item(1, { action: 're_downloaded' }),
      play(), play({ finished: false, media_type: 'movie', episodes: [], line_title: 'Film' }),
      play({ episodes: [{ label: 'S1E2', finished: true }, { label: 'S1E3', finished: true }] }),
      item(1, { action: 'never_heard_of', action_label: 'never heard of' }),
    ].map((i) => open({ items: [i] }).line(0));
  },
  titled: () => [
    ['tv.app.play', 'Copper Lane'], ['tv.app.request', 'Copper Lane'], ['mcp.play', 'Copper Lane'], ['tv.app.request', ''],
  ].map(([event, title]) => {
    const said = (label, value) => ({ key: 'detail', label, value, empty: !value });
    const h = open({ items: [item(1, { action: 'sec:' + event, is_security: true, actor: 'ana', avatar: '/a/1', summary: title + ' from Den', line_title: 'Label', fields: [said('Device', 'Den'), said('Title', title)] })] });
    return [h.line(0), (h.root.querySelector('.hx-l2') || {}).textContent || ''];
  }),
  signInEvents: () => ['reauth.failed', 'reauth.passkey', 'login.code_failed', 'passkey.added', 'passkey.removed', 'two_step.on', 'two_step.off',
    'codes.made', 'mcp.window_opened', 'mcp.connected', 'mcp.refused', 'user.sign_in_reset'].map((event) => {
    // The server's command signs in to nothing, so its lines are mediaman's own.
    const more = event === 'user.sign_in_reset' ? { actor: 'cli', summary: 'bob', fields: [{ key: 'detail', label: 'User', value: 'bob', empty: false }], who: { kind: 'system', name: 'mediaman' } } : {};
    const h = open({ items: [item(1, { action: 'sec:' + event, is_security: true, actor: 'ana', avatar: '/a/1', summary: '', line_title: 'Label', ...more })] });
    return [h.line(0), /hx-act--(\w+)/.exec(h.rows()[0].querySelector('.hx-act').getAttribute('class'))[1]];
  }),
  newest: async () => {
    const h = open({ search: '?event=5', page: 4 });
    const link = () => !!h.q('.hx-newest');
    const out = { deep: link() };
    h.pick('user', 'bob');
    out.filtered = link();
    h.asked[0].resolve(page([8], null));
    await settle();
    out.answered = link();
    h.back('?event=5');
    h.asked[h.asked.length - 1].resolve(page([5, 6], null, 100, 4));
    await settle();
    return { ...out, back: link() };
  },
  newestOfDates: async () => {
    const h = open({ search: '?date=week&event=5', page: 4 });
    h.asked[0].resolve(page([8], null));
    await settle();
    const hidden = !!h.q('.hx-newest');
    const d = open({ search: '?date=week&event=5' });
    d.asked[0].resolve(page([5], null, 60, 2));
    await settle();
    d.press('.hx-newest');
    return { hidden, steps: d.steps, asked: d.asked[d.asked.length - 1].url.replace(/\?.*/, '') + (/event|page/.test(d.asked[d.asked.length - 1].url) ? ' deep' : ''), own: d.own };
  },
  since: async () => {
    const h = open({ search: '?since=2026-11-01&until=2026-11-03&q=x', filters: { q: 'x', since: '2026-11-01', until: '2026-11-03' } });
    const out = { asked: h.asked.map((a) => a.url), ids: h.ids(), chip: h.q('[data-menu="date"]').textContent };
    h.pick('user', 'bob');
    out.next = h.asked[h.asked.length - 1].url;
    out.url = h.url();
    h.pick('date', '');
    out.cleared = h.asked[h.asked.length - 1].url;
    const bad = open({ search: '?since=soon', filters: { since: 'soon' } });
    return { ...out, bad: bad.q('[data-menu="date"]').textContent };
  },
  search_focus: async () => {
    const h = open({});
    const asked = [];
    h.input.focus = (o) => { asked.push(o && o.preventScroll === true); };
    h.fire(h.doc, 'keydown', { key: '/', target: h.doc.body });
    h.input.value = 'x';
    click(h.doc, h.q('.ac-x'));
    return { asked };
  },
  focus: async () => {
    const out = {};
    const only = async (key, sel) => {
      const h = open({});
      const b = h.rows()[0].querySelector(sel);
      click(h.doc, h.rows()[0].querySelector('.hist-sum'));
      b.focus();
      click(h.doc, b);
      h.asked[0].resolve(page([8], null));
      await settle();
      out[key] = h.doc.activeElement.isConnected && h.doc.activeElement.getAttribute('data-menu');
    };
    await only('title', '[data-title]');
    await only('user', '[data-user]');
    const h = open({ search: '?date=week' });
    const at = () => (h.doc.activeElement.isConnected ? h.doc.activeElement : h.doc.body);
    const retry = () => { const b = h.q('[data-hist-retry]'); b.focus(); click(h.doc, b); };
    h.asked[0].reject(new Error('no'));
    await settle();
    retry();
    out.waiting = at() === h.q('.hx-list');
    h.asked[1].reject(new Error('no'));
    await settle();
    out.again = at().hasAttribute('data-hist-retry');
    retry();
    h.asked[2].resolve(page([3], 'c', 30));
    await settle();
    out.loaded = at().closest('.hist') && at().closest('.hist').getAttribute('data-event');
    h.scroll();
    h.asked[h.asked.length - 1].reject(new Error('no'));
    await settle();
    const more = () => { const b = h.q('.hx-fail [data-hist-more]'); b.focus(); click(h.doc, b); };
    more();
    out.moreWaiting = h.more.contains(at());
    h.asked[h.asked.length - 1].reject(new Error('no'));
    await settle();
    out.moreAgain = h.more.contains(at());
    more();
    h.asked[h.asked.length - 1].resolve(page([], null));
    await settle();
    out.moreNone = at().closest('.hist') && at().closest('.hist').getAttribute('data-event');
    return out;
  },
  oddName: () => {
    const h = open({ search: '?user=constructor', filters: { user: 'constructor' }, items: [item(1, { action: 'sec:login.failed', is_security: true, actor: 'constructor', avatar: null })] });
    return { imgs: h.q('.hx-chips').querySelectorAll('img').length, line: h.line(0) };
  },
  titlesMore: async () => {
    const h = open({});
    const titled = (...t) => ({ options: t.map((v, i) => ({ value: v, label: v, count: 9 - i })), more: false });
    const menu = h.q('.hx-menu');
    const shown = () => menu.querySelectorAll('.hx-opt').filter((o) => !o.hidden).map((o) => o.getAttribute('data-v'));
    h.press('[data-menu="title"]');
    h.menus[0].resolve(titled('Low Tide', 'Aces', 'Tide Two'));
    await settle();
    const find = menu.querySelector('input');
    const type = (t) => { find.value = t; h.fire(find, 'input'); };
    type('aces');
    h.tick(200);
    h.menus[1].resolve(titled('Aces', 'Two Aces'));
    await settle();
    type('tide');
    const other = shown();
    type('');
    const cleared = shown();
    type('ace');
    const again = shown();
    const cross = menu.querySelector('.hx-x');
    click(h.doc, cross);
    const key = (k, target) => h.fire(menu, 'keydown', { key: k, target: target || h.doc.activeElement });
    const out = { other, cleared, again, crossed: find.value, kept: h.doc.activeElement === find };
    key('End');
    out.inField = h.doc.activeElement === find;
    key('ArrowDown');
    key('End');
    out.end = h.doc.activeElement.getAttribute('data-v');
    key('Home');
    out.home = h.doc.activeElement.getAttribute('data-v');
    return out;
  },
  menuKeysScroll: async () => {
    const h = open({});
    const menu = h.q('.hx-menu');
    h.press('[data-menu="title"]');
    h.menus[0].resolve({ options: ['A', 'B', 'C'].map((v) => ({ value: v, label: v, count: 1 })), more: false });
    await settle();
    const asked = [];
    menu.querySelectorAll('.hx-opt').forEach((o) => {
      const real = o.focus.bind(o);
      o.focus = (opts) => { asked.push(!!(opts && opts.preventScroll)); real(opts); };
    });
    const key = (k) => h.fire(menu, 'keydown', { key: k, target: h.doc.activeElement });
    key('ArrowDown');
    key('ArrowDown');
    key('End');
    key('Home');
    return { asked };
  },
  titlesRetry: async () => {
    const h = open({});
    const menu = h.q('.hx-menu');
    h.press('[data-menu="title"]');
    const fail = async () => { h.menus[h.menus.length - 1].reject(new Error('no')); await settle(); };
    await fail();
    const b = menu.querySelector('[data-titles-retry]');
    click(h.doc, b);
    const waiting = menu.contains(h.doc.activeElement);
    await fail();
    const again = h.doc.activeElement.hasAttribute('data-titles-retry');
    click(h.doc, h.doc.activeElement);
    h.menus[h.menus.length - 1].resolve({ options: [{ value: 'Aces', label: 'Aces', count: 1 }], more: false });
    await settle();
    return { waiting, again, asked: h.menus.length, focus: h.doc.activeElement.getAttribute('data-v'), left: !!menu.querySelector('[data-titles-retry]') };
  },
  lowScreen: () => {
    const h = open({});
    h.win.innerHeight = 390;
    h.press('[data-menu="user"]');
    const low = h.q('.hx-menu').style.maxHeight;
    h.press('[data-menu="user"]');
    h.win.innerHeight = 900;
    h.press('[data-menu="user"]');
    return { low, high: h.q('.hx-menu').style.maxHeight };
  },
  tabInEmpty: async () => {
    const h = open({});
    h.press('[data-menu="title"]');
    const menu = h.q('.hx-menu');
    const find = menu.querySelector('input');
    const tab = () => {
      find.focus();
      let held = false;
      h.fire(menu, 'keydown', { key: 'Tab', preventDefault() { held = true; } });
      return held && menu.contains(h.doc.activeElement);
    };
    const loading = tab();
    h.menus[0].resolve({ options: [], more: false });
    await settle();
    return { loading, empty: tab(), says: menu.querySelector('.hx-none').textContent };
  },
  hiddenName: async () => {
    const hidden = (id, n) => item(id, { actor: n, avatar: null, who: { value: '~former:' + n, name: '[hidden]', kind: 'former' } });
    const p = (n) => ({ value: '~former:' + n, username: '[hidden]', kind: 'former', avatar: null });
    PEOPLE.push(p('a@x.org'), p('b@x.org'));
    const h = open({ items: [hidden(1, 'a@x.org')] });
    const line = h.line(0);
    const acts = h.rows()[0].querySelectorAll('.ac-acts button').map((b) => b.textContent);
    h.press('[data-menu="user"]');
    h.menus[0].resolve({ options: [{ value: '~former:a@x.org', count: 3 }, { value: '~former:b@x.org', count: 8 }] });
    await settle();
    const rows = h.q('.hx-menu').querySelectorAll('.hx-opt').slice(-2).map((o) => o.querySelector('.n').textContent + ' ' + o.querySelector('small').textContent);
    click(h.doc, h.q('.hx-menu').querySelector('[data-v="~former:b@x.org"]'));
    const chip = h.q('[data-menu="user"]').textContent;
    h.back('?user=~former:gone@x.org');
    return { line, acts, rows, chip, typed: h.q('[data-menu="user"]').textContent };
  },
  outerSpace: () => {
    const h = open({});
    h.back('?title=%20%09Film%20');
    return h.asked[0].url;
  },
  resized: () => {
    const h = open({});
    h.press('[data-menu="user"]');
    const before = h.q('.hx-menu').style.maxHeight;
    h.win.innerHeight = 390;
    h.resize();
    const low = [h.q('.hx-menu').style.maxHeight, h.q('.hx-menu').classList.contains('on')];
    h.win.innerHeight = 900;
    h.resize();
    return { before, low, on: h.q('.hx-menu').classList.contains('on') };
  },
  titlesUnseen: async () => {
    const h = open({});
    const menu = h.q('.hx-menu');
    h.press('[data-menu="title"]');
    h.menus[0].resolve({ options: [{ value: 'Aces', label: 'Aces', count: 1 }], more: false });
    await settle();
    const find = menu.querySelector('input');
    const type = (t) => { find.value = t; h.fire(find, 'input'); };
    const rows = () => menu.querySelectorAll('.hx-opt-skel').length;
    type('ac');
    const matched = rows();
    type('tide');
    const waiting = rows();
    h.tick(200);
    h.menus[1].resolve({ options: [{ value: 'Low Tide', label: 'Low Tide', count: 1 }], more: false });
    await settle();
    const answered = rows();
    type('zz');
    h.tick(200);
    h.menus[2].reject(new Error('no'));
    await settle();
    return { matched, waiting, answered, failed: rows() };
  },
  tabEach: async () => {
    const h = open({});
    h.press('[data-menu="title"]');
    h.menus[0].resolve({ options: ['Aces', 'Low Tide'].map((t) => ({ value: t, label: t, count: 1 })), more: false });
    await settle();
    const menu = h.q('.hx-menu');
    const at = () => {
      const v = h.doc.activeElement.getAttribute('data-v');
      return v === '' ? 'All titles' : v || h.doc.activeElement.tagName + (h.doc.activeElement.getAttribute('aria-label') || '');
    };
    const walk = (shiftKey) => [1, 2, 3, 4, 5].map(() => {
      let held = false;
      h.fire(menu, 'keydown', { key: 'Tab', shiftKey, preventDefault() { held = true; } });
      return held ? at() : 'left';
    });
    return { from: at(), on: walk(false), back: walk(true) };
  },
  plays: () => {
    const tv = (more) => item(1, { action: 'play', media_type: 'tv', line_title: 'Show', episodes: [{ label: 'S1E2' }], summary: 'S1E2', year: 2020, ...more });
    const film = (more) => item(1, { action: 'play', media_type: 'movie', line_title: 'Film', episodes: [], summary: '', year: 2023, ...more });
    const part = { finished: false, summary: 'stopped at 1 h of 2 h', progress: { fraction: 0.5 }, fields: [{ key: 'progress', label: 'Progress', value: '1 h of 2 h' }] };
    const h = open({ items: [{ ...film(part), id: 'w:1' }, { ...film({ finished: true, runtime_text: '2 h' }), id: 'w:2' }, { ...tv({ finished: true, runtime_text: '46 min' }), id: 'w:3' },
      { ...tv({ finished: true, runtime_text: '46 min', episodes: [{}, {}], summary: 'S1E2 to E3' }), id: 'w:4' }] });
    return { subs: h.root.querySelectorAll('.hx-l2').map((l) => l.textContent), bars: h.root.querySelectorAll('.gl-bar i').map((b) => b.style.width) };
  },
  // What each line of an eviction says, the mark on its picture and whether it can be narrowed to its title.
  evictionLines: () => {
    const sys = { actor: null, avatar: null, is_security: false };
    let n = 20;
    const disk = (action, detail, more) => item(n++, { ...sys, action, media_item_id: '_disk:/media/tv', detail, ...more });
    const rows = [
      item(1, { ...sys, action: 'evicted', action_label: 'evicted', line_title: 'Dockside · Season 2', detail: 'for:Brightwater', summary: 'To make room for Brightwater\u00a0\u00b7\u00a011\u00a0GB freed' }),
      item(2, { ...sys, action: 'evicted_trial', line_title: 'Windward', detail: 'keep_free:/media/movies', summary: 'To keep 20\u00a0GB free on /media/movies\u00a0\u00b7\u00a020\u00a0GB would be freed' }),
      disk('eviction_stopped', 'no_rise', { line_title: '/media/tv', summary: 'Free space did not rise after a title was evicted' }),
      disk('eviction_waiting', 'for:Paper Lanterns', { line_title: 'Paper Lanterns', summary: 'Not enough can be evicted on /media/tv to make room for it' }),
      disk('eviction_waiting', 'keep_free:/media/tv', { line_title: '/media/tv', summary: 'Not enough can be evicted there to keep 20 GB free' }),
      disk('eviction_limit', 'for:Paper Lanterns', { line_title: '/media/tv', summary: 'Making room for Paper Lanterns waits until tomorrow, or until an admin allows more' }),
      disk('eviction_allowed', 'allowed:268435456000', { actor: 'ana', avatar: '/a/1', line_title: '250 GB more', summary: '' }),
      disk('eviction_resumed', 'check_again', { actor: 'ana', avatar: '/a/1', line_title: '/media/tv', summary: 'Eviction goes on there from the next pass' }),
      disk('room_asked', 'for:Brightwater', { actor: 'ana', avatar: '/a/1', line_title: 'Brightwater', summary: '' }),
      item(10, { action: 'evicted', action_label: 'evicted', actor: 'ana', avatar: '/a/1', line_title: 'Marble Parade', detail: 'for:Brightwater', summary: 'To make room for Brightwater' }),
      disk('eviction_resumed', 'trusted', { line_title: '/media/tv', summary: 'Eviction goes on there from the next pass' }),
      item(8, { ...sys, action: 'deletions_called_off', media_item_id: '_upgrade', detail: '15', line_title: '15 scheduled deletions', summary: 'Titles are now evicted only when a disk needs the room' }),
      item(9, { action: 're_downloaded', action_label: 're-downloaded', line_title: 'Copper Lane', summary: 'It was evicted on 9\u00a0December' }),
    ];
    const h = open({ items: rows, total: rows.length });
    return h.root.querySelectorAll('.hist').map((r) => ({
      line: r.querySelector('.hx-l1').textContent,
      sub: (r.querySelector('.hx-l2') || { textContent: '' }).textContent,
      mark: /hx-act--(\w+)/.exec(r.querySelector('.hx-act').className)[1],
      narrow: !!r.querySelector('[data-title]'),
    }));
  },
  // A deletion's size is the whole of its sub-line; the unit must never wrap away from the number.
  freedLine: () => open({ items: [item(1, { action: 'deleted', action_label: 'deleted', space_impact: '20.5 GB', summary: '20.5 GB' })] }).root.querySelectorAll('.hx-l2').map((l) => l.textContent),
  ownLine: () => open({ admin: false, items: [item(1), item(2, { action: 'sec:login.success', is_security: true, summary: '' })] }).root.querySelectorAll('.hx-l1').map((l) => l.textContent),
  marks: () => {
    const h = open({ search: '?q=FILM', filters: { q: 'FILM' }, items: [item(1, { line_title: '<b>a Film</b> & film' })] });
    return { marks: h.root.querySelectorAll('mark').map((m) => m.textContent), text: h.line(0) };
  },
  empty: () => {
    const h = open({ items: [], total: 0 });
    return { text: h.q('.hx-list').textContent, tools: h.q('.hx-tools').hidden };
  },
  noMatch: async () => {
    const h = open({ search: '?q=zan&action=kept', filters: { q: 'zan', action: 'kept' }, items: [], total: 0 });
    const text = h.q('.hx-list').textContent;
    h.press('.hx-list [data-hist-clear]');
    return { text, tools: h.q('.hx-tools').hidden, url: h.url(), asked: h.asked[h.asked.length - 1].url };
  },
  wrong: async () => {
    const h = open({ search: '?date=week' });
    const waiting = { busy: h.q('.hx-list').getAttribute('aria-busy'), skel: h.root.querySelectorAll('.hx-skel').length, rows: h.rows().length };
    h.asked[0].reject(new Error('no'));
    await settle();
    const text = h.q('.hx-list').textContent;
    h.press('[data-hist-retry]');
    h.asked[1].resolve(page([3], null));
    await settle();
    return { waiting, text, ids: h.ids() };
  },
  slow: async () => {
    const h = open({});
    h.pick('action', 'plays');
    const soon = h.rows().length;
    h.tick(600);
    const later = h.root.querySelectorAll('.hx-skel').length;
    return { soon, later };
  },
  count: async () => {
    const h = open({ search: '?action=kept', filters: { action: 'kept' }, total: 1340 });
    return [h.q('.ac-sum').firstChild.textContent, h.q('[data-hist-clear]').hidden];
  },
  countAll: async () => [1, 42].map((total) => open({ total }).q('.ac-sum').firstChild.textContent),
  wrongDates: () => {
    const h = open({});
    h.press('[data-menu="date"]');
    const form = h.q('.hx-menu form');
    const [a, b] = form.querySelectorAll('input');
    a.value = '2026-11-05';
    b.value = '2026-11-01';
    h.fire(form, 'submit');
    return { asked: h.asked.length, told: !form.querySelector('.hx-dates__e').hidden };
  },
  details: () => {
    const h = open({});
    const fields = h.rows()[0].querySelectorAll('.hist-field').map((f) => f.querySelector('dt').textContent + ': ' + f.querySelector('dd').textContent);
    return { fields, utc: h.rows()[0].querySelector('.hist-field dd').getAttribute('title') };
  },
  unreadableTime: () => {
    const h = open({ items: [item(1, { fields: [{ ...at('not a time'), value: 'stored as sent' }] })] });
    const dd = h.rows()[0].querySelector('.hist-field dd');
    return { text: dd.textContent, title: dd.getAttribute('title') };
  },
  who: () => {
    const h = open({ items: [item(1, { actor: 'bob', avatar: null }), item(2, { actor: null, avatar: null })] });
    const only = h.rows().map((r) => { const b = r.querySelector('[data-user]'); return b && b.getAttribute('data-user'); });
    h.press('[data-user]');
    const chip = h.q('[data-menu="user"]');
    const out = { only, url: h.url(), chip: chip.textContent };
    h.pick('user', '~mediaman');
    return { ...out, mediaman: h.q('[data-menu="user"]').textContent };
  },
  counts: async () => {
    const h = open({ search: '?q=x&action=kept', filters: { q: 'x', action: 'kept' } });
    h.press('[data-menu="user"]');
    const opts = () => h.q('.hx-menu').querySelectorAll('.hx-opt');
    const before = opts();
    const count = (o) => (o.querySelector('small') || { textContent: '' }).textContent;
    const names = before.map((o) => o.querySelector('.n').textContent);
    before[2].focus();
    h.menus[0].resolve({ options: PEOPLE.map((p, i) => ({ ...p, count: 1200 - i })) });
    await settle();
    const same = opts().every((o, i) => o === before[i]);
    const out = { asked: h.menus[0].url, names, same, counts: opts().map(count), focus: h.doc.activeElement === before[2] };
    h.press('[data-menu="user"]');
    h.press('[data-menu="user"]');
    h.press('[data-menu="user"]');
    h.press('[data-menu="user"]');
    h.menus[2].resolve({ options: [{ value: 'bob', count: 7 }] });
    await settle();
    h.menus[1].resolve({ options: [{ value: 'bob', count: 1 }] });
    await settle();
    return { ...out, late: opts().map(count) };
  },
  titles: async () => {
    const h = open({ search: '?user=bob', filters: { user: 'bob' } });
    const titled = (o) => ({ options: Object.keys(o).map((t) => ({ value: t, label: t, count: o[t] })), more: false });
    const menu = h.q('.hx-menu');
    const shown = () => menu.querySelectorAll('.hx-opt').filter((o) => !o.hidden).map((o) => o.getAttribute('data-v'));
    h.press('[data-menu="title"]');
    const waiting = menu.querySelectorAll('.hx-opt-skel').length;
    h.menus[0].resolve(titled({ 'Low Tide': 9, 'Aces': 4, 'Tide Two': 1 }));
    await settle();
    const all = shown();
    const find = menu.querySelector('input');
    find.value = 'tide';
    h.fire(find, 'input');
    const narrowed = shown();
    h.tick(200);
    find.value = 'zz';
    h.fire(find, 'input');
    const early = menu.querySelector('.hx-none').hidden;
    h.tick(200);
    h.menus[2].resolve(titled({}));
    await settle();
    h.menus[1].resolve(titled({ 'Low Tide': 9 }));
    await settle();
    return { waiting, all, narrowed, early, asked: h.menus.map((a) => a.url), last: shown(), none: !menu.querySelector('.hx-none').hidden };
  },
  titlesFail: async () => {
    const h = open({});
    h.press('[data-menu="title"]');
    h.menus[0].reject(new Error('no'));
    await settle();
    return h.q('.hx-menu').querySelector('.hx-none').textContent;
  },
  roundTrip: async () => {
    const h = open({});
    h.pick('user', 'bob');
    h.pick('action', 'plays');
    const pressed = () => h.root.querySelector('[data-menu="action"]').textContent;
    const out = { steps: h.steps.slice(), pressed: pressed() };
    h.back('?title=Low+Tide&date=week');
    out.askedBack = h.asked[h.asked.length - 1].url.replace(/&since=.*/, '');
    out.chips = h.root.querySelectorAll('.is-set').map((c) => c.getAttribute('data-menu'));
    out.pressedBack = pressed();
    out.own = h.own;
    return out;
  },
  eventRow: async () => {
    const listed = open({ search: '?event=6' });
    const shown = { asked: listed.asked.length, open: listed.rows().filter((r) => r.open).map((r) => r.getAttribute('data-event')) };
    const h = open({ search: '?event=7' });
    const asked = h.asked.map((a) => a.url);
    h.asked[0].resolve(page([6, 7, 8], null, 30, 2));
    await settle();
    return { shown, asked, open: h.rows().filter((r) => r.open).map((r) => r.getAttribute('data-event')), url: h.url(), own: h.own };
  },
  pagePastTheEnd: async () => {
    const h = open({ search: '?page=9', items: [], total: 150 });
    const asked = h.asked.map((a) => a.url);
    h.asked[0].resolve(page([6], null, 150, 6));
    await settle();
    return { asked, url: h.url(), own: h.own };
  },
  scroller: async () => {
    const h = open({ cursor: 'c1', total: 4 });
    const windowScroll = (h.listeners.scroll || []).length;
    h.scroller.scrollTop = 120;
    h.scroll();
    return { windowScroll, asked: h.asked.map((a) => a.url) };
  },
  slashShown: () => {
    const h = open({ shown: false });
    const focused = [];
    h.input.focus = () => focused.push(h.win.MM.you.shown('activity'));
    h.fire(h.doc, 'keydown', { key: '/', target: h.doc.body });
    h.show(true);
    h.fire(h.doc, 'keydown', { key: '/', target: h.doc.body });
    h.show(false);
    h.fire(h.doc, 'keydown', { key: '/', target: h.doc.body });
    return focused;
  },
  twice: () => {
    const h = open({ cursor: 'c1', total: 4 });
    h.run();
    h.scroll();
    return { asked: h.asked.length, rows: h.rows().length };
  },
  emptyTools: () => {
    const h = open({ items: [], total: 0 });
    const out = { tools: h.q('.hx-tools').hidden };
    h.back('?q=x');
    h.asked[0].resolve(page([], null, 0));
    return settle().then(() => ({ ...out, filtered: h.q('.hx-tools').hidden }));
  },
  sumPlace: async () => {
    const h = open({});
    const where = () => (h.q('.ac-sum').parentNode.matches('.hx-day__top') ? 'day' : h.q('.ac-sum').hidden ? 'hidden' : 'shown');
    const out = [where()];
    h.back('?q=x');
    h.tick(600);
    out.push(where());
    h.asked[0].resolve(page([8, 9], null, 2));
    await settle();
    out.push(where(), h.q('.hx-day__top').querySelectorAll('.ac-sum').length);
    h.back('?q=y');
    h.asked[h.asked.length - 1].resolve(page([], null, 0));
    await settle();
    out.push(where());
    return out;
  },
  record: () => {
    const h = open({});
    const dds = h.rows()[0].querySelectorAll('.hist-field dd');
    return dds.map((dd) => (dd.firstElementChild ? dd.firstElementChild.tagName + '.' + dd.firstElementChild.className : null));
  },
  dateButton: () => {
    const h = open({});
    h.press('[data-menu="date"]');
    const form = h.q('.hx-menu form');
    const [a] = form.querySelectorAll('input');
    const go = form.querySelector('button');
    const out = [go.className, a.className, !!go.disabled];
    a.value = '2026-11-05';
    h.fire(a, 'input');
    out.push(!!go.disabled);
    a.value = '';
    h.fire(a, 'input');
    out.push(!!go.disabled);
    return out;
  },
  lots: () => {
    const h = open({ items: MIXED, total: MIXED.length });
    return told(h);
  },
  // One episode finished by two people, one record with its name; then pairs apart by their season,
  // their episode, their show, or a name where no number is known.
  episodeNames: () => {
    const part = (season, episode, title) => ({ label: title || 'Episode', season, episode, title, finished: true });
    const pair = (n, a, b, key) => [[n, 'ana', a, 'k' + n], [n + 1, 'bob', b, key || 'k' + n]].map(([id, who, e, k]) =>
      play(id, who, '10:00', { media_type: 'tv', plex_rating_key: k, episodes: [e] }));
    const items = [].concat(pair(1, part(1, 3, null), part(1, 3, 'The Crossing')), pair(3, part(1, 3, null), part(2, 3, null)),
      pair(5, part(1, 3, null), part(1, 4, null)), pair(7, part(1, 3, null), part(1, 3, null), 'other'),
      pair(9, part(1, null, 'One'), part(1, null, 'Two')), pair(11, part(null, 3, 'One'), part(null, 3, 'Two')));
    return told(open({ items, total: items.length }));
  },
  // One episode on one row, its name only on the older record.
  episodeNamed: () => {
    const items = [['ana', 'S1E3', null], ['bob', 'S1E3 · The Crossing', 'The Crossing']].map(([who, label, title], i) =>
      play(i + 1, who, '10:00', { media_type: 'tv', episodes: [{ label, season: 1, episode: 3, title, finished: true }] }));
    return told(open({ items, total: items.length }));
  },
  // The same events a page of three at a time, the newest first.
  lotsPaged: async () => {
    const pages = [];
    for (let i = 0; i < MIXED.length; i += 3) pages.push(MIXED.slice(i, i + 3));
    const h = open({ items: pages[0], cursor: 'c1', total: MIXED.length });
    for (let i = 1; i < pages.length; i++) {
      h.press('[data-hist-more]');
      h.asked[h.asked.length - 1].resolve({ items: pages[i], next_cursor: i + 1 < pages.length ? 'c' + (i + 1) : null });
      await settle();
    }
    return told(h);
  },
  // An open row that a later page adds to: what is open in it stays open, and nothing is drawn anew.
  lotsOpen: async () => {
    const h = open({ items: [play(1, 'ana', '10:00'), play(2, 'bob', '09:50')], cursor: 'c1', total: 3 });
    const lot = h.root.querySelector('.hist--lot');
    const inner = lot.querySelectorAll('.hist')[0];
    click(h.doc, lot.querySelector('.hist-sum'));
    click(h.doc, inner.querySelector('.hist-sum'));
    h.press('[data-hist-more]');
    h.asked[0].resolve({ items: [play(3, 'cid', '09:40')], next_cursor: null });
    await settle();
    const now = h.root.querySelector('.hist--lot');
    return {
      same: now === lot, open: [now.open, inner.open], ids: now.querySelectorAll('.hist').map((r) => r.getAttribute('data-event')),
    };
  },
  // An address that names an event in a shared row opens the row, then the event.
  lotsAddress: () => {
    const h = open({ search: '?event=2', items: [play(1, 'ana', '10:00'), play(2, 'bob', '09:50')] });
    const lot = h.root.querySelector('.hist--lot');
    return { lot: lot.open, open: h.rows().filter((r) => r.open && r !== lot).map((r) => r.getAttribute('data-event')), url: h.url() };
  },
  // Filtered to one person, what they shared is a row of their own event.
  lotsFiltered: async () => {
    const h = open({ items: [play(1, 'ana', '10:00'), play(2, 'bob', '09:50')] });
    h.pick('user', 'bob');
    h.asked[0].resolve(page([], null, 1));
    await settle();
    h.back('?user=bob');
    h.back('?user=bob&q=x');
    h.asked[h.asked.length - 1].resolve({ page: 1, items: [play(2, 'bob', '09:50')], next_cursor: null, total: 1 });
    await settle();
    return told(h);
  },
  // Inside a shared row, an event's own buttons work as outside one.
  lotsButtons: async () => {
    const h = open({ items: [play(1, 'ana', '10:00'), play(2, 'bob', '09:50')] });
    const lot = h.root.querySelector('.hist--lot');
    const acts = lot.querySelectorAll('.ac-acts');
    click(h.doc, acts[acts.length - 1].querySelector('[data-hist-copy]'));
    await settle();
    click(h.doc, lot.querySelector('[data-title]'));
    return { copied: h.copied.map((c) => c.split('\n\n').length), url: h.url().split('/history')[1] };
  },
  // A request of a removed person whose name was an address, which no line says.
  lotsGone: () => told(open({
    items: [got(1, '09:20', 'Low Tide'),
      deed(2, 'downloaded', '09:10', 'Low Tide', { actor: 'old@x.org', who: { kind: 'former', name: 'old@x.org', value: '~former:old@x.org' } })],
  })),
  lotsNoTime: () => {
    const fields = [{ ...at('not a time'), value: 'stored as sent' }];
    return told(open({
      items: [sec(1, 'login.success', '10:00', { fields }), sec(2, 'login.success', '09:00', { fields }),
        sec(3, 'reauth.granted', '08:00', { fields }), sec(4, 'reauth.granted', '07:00', { fields })],
    }));
  },
  lotsViewer: () => told(open({
    admin: false, people: [], total: 4,
    items: [sec(1, 'login.failed', '10:00', { actor: 'ana' }), sec(2, 'login.failed', '09:00', { actor: 'ana' }),
      sec(3, 'login.success', '08:00', { actor: 'ana' }), sec(4, 'login.success', '07:00', { actor: 'ana' })],
  })),
  handTyped: () => ['?since=20261110', '?since=2026-11-12%2010:00', '?since=2026-02-30', '?until=2026-02-30T10:00', '?since=2026-11-01T24:00', '?since=2026-11-01'].map((search) => {
    const h = open({ search });
    return [h.q('[data-menu="date"]').textContent, h.asked.map((a) => a.url), h.url().split('/history')[1]];
  }),
};

Promise.resolve(scenarios[process.argv[2]]()).then((o) => console.log(JSON.stringify(o)));
