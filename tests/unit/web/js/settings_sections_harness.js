// Runs the settings page's library, overview and newsletter scripts against the
// small fake DOM and prints the outcome of one scenario as JSON.
// Usage: node settings_sections_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

Object.defineProperty(Node.prototype, 'dataset', {
  get() {
    const attr = (k) => 'data-' + k.replace(/[A-Z]/g, (c) => '-' + c.toLowerCase());
    return new Proxy({}, {
      get: (_, k) => { const v = this.getAttribute(attr(k)); return v === null ? undefined : v; },
      set: (_, k, v) => { this.setAttribute(attr(k), v); return true; },
    });
  },
});
Object.defineProperty(Node.prototype, 'type', {
  get() { return this.getAttribute('type') || ''; },
  set(v) { this.setAttribute('type', v); },
});
Node.prototype.replaceChildren = function (...kids) { this.textContent = ''; kids.forEach((k) => this.appendChild(k)); };

function page(markup, files) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { class: 'setg-pg' }, ...markup]));
  const ctx = {
    document: doc, console, Promise, setTimeout: () => 0, clearTimeout: () => {},
    addEventListener: () => {}, matchMedia: () => ({ matches: true }), getComputedStyle: () => ({}),
    MM: { dom: { focusStillIn: (el) => el.contains(doc.activeElement), inView: () => true } },
    UIFeedback: { confirm: () => Promise.resolve(true), success() {}, error() {}, toast() {} },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const focus = ctx.MM.dom;
  vm.runInContext(fs.readFileSync(path.join(JS, 'core', 'dom.js'), 'utf8'), ctx);
  Object.assign(ctx.MM.dom, focus);
  // Every section's notes come from settings/rows.js.
  new Set(['rows', ...files]).forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, 'settings', f + '.js'), 'utf8'), ctx));
  const id = (x) => doc.getElementById(x);
  const fire = (el, type, more) => (el.listeners[type] || []).forEach((f) => f(Object.assign({ target: el, preventDefault() {} }, more)));
  return { doc, ctx, id, fire, click: (el) => click(doc, el) };
}

const refused = (error, message, status) => Promise.reject({ error, message, status });

// The libraries section. `usage` answers a disk usage read by its path.
async function libraries(opts, usage, answer) {
  const p = page([
    ['div', { id: 'plex-library-pills' }, 'served hint'],
    ['span', { id: 'lib-pill-count' }],
    ['div', { id: 'disk-threshold-rows' }],
  ], ['disk_thresholds']);
  const dirty = [];
  p.ctx.MM.settings.savebar = { markDirty: () => dirty.push(1) };
  p.ctx.MM.api = {
    get: (u) => (u === '/api/plex/libraries'
      ? (answer ? answer() : Promise.resolve({ libraries: [{ id: 1, title: 'Films' }, { id: 2, title: 'Shows' }] }))
      : (usage || (() => Promise.resolve({ usage_pct: 90 })))(decodeURIComponent(u.split('path=')[1]))),
    messageOf: (e, words) => (e && e.message) || words,
  };
  const disk = p.ctx.MM.settings.diskThresholds;
  disk.init(Object.assign({ selectedLibs: ['1'], diskThresholds: {} }, opts));
  await settle();
  const card = (n) => p.doc.querySelector('.dt-card[data-lib-id="' + n + '"]');
  const input = (n, f) => card(n).querySelector('[data-field="' + f + '"]');
  return Object.assign(p, {
    disk, dirty, card, input,
    pill: (n) => p.doc.querySelector('.lib-pill[data-lib-id="' + n + '"]'),
    pills: () => p.id('plex-library-pills').textContent,
    rows: () => p.id('disk-threshold-rows').textContent,
    says: (n) => card(n).querySelector('[data-role="note"]').textContent,
    pct: (n) => card(n).querySelector('[data-role="pct"]').textContent,
    type: async (n, folder) => {
      input(n, 'path').value = folder; p.fire(input(n, 'path'), 'input'); p.fire(input(n, 'path'), 'blur');
      await settle();
    },
  });
}

const scenarios = {
  async pills() {
    const p = await libraries({});
    const look = (n) => [p.pill(n).tagName, p.pill(n).type, p.pill(n).getAttribute('aria-pressed')];
    const out = { before: [look(1), look(2)] };
    p.click(p.pill(2));
    p.click(p.pill(1));
    out.after = [look(1), look(2)];
    p.disk.restore({ libs: ['1'], disk: {} });
    out.restored = [look(1), look(2)];
    p.disk.show({ libs: ['2'], disk: {} });
    out.shown = [look(1), look(2)];
    return out;
  },

  // A read that comes back after the folder was changed says nothing about the new one.
  async lateRead() {
    const reads = {};
    const p = await libraries({ diskThresholds: { 1: { path: '/slow' } } },
      (folder) => new Promise((done) => { reads[folder] = done; }));
    await p.type(1, '/quick');
    reads['/quick']({ usage_pct: 10, used_bytes: 1, total_bytes: 10, free_bytes: 9 });
    await settle();
    reads['/slow']({ usage_pct: 99, used_bytes: 9, total_bytes: 10, free_bytes: 1 });
    await settle();
    return p.pct(1);
  },

  // What a card says for each answer to the read of its folder.
  async unreadDisk() {
    const says = async (error, message, status) => (await libraries({ diskThresholds: { 1: { path: '/a' } } },
      () => refused(error, message, status))).says(1);
    return {
      missing: await says('not_found', 'Folder not found.', 404),
      hidden: await says('not_allowed', 'This page may not read this folder.', 403),
      slow: await says('fetch_failed', 'Failed to read disk usage.', 400),
      lost: await says('network_error', 'No connection.', 0),
    };
  },

  async plexAnswers() {
    const look = async (answer) => { const p = await libraries({}, null, answer); return [p.pills(), p.rows()]; };
    return {
      notSetUp: await look(() => refused('plex_not_configured', 'x', 200)),
      failed: await look(() => refused('fetch_failed', 'x', 200)),
      none: await look(() => Promise.resolve({ libraries: [] })),
    };
  },

  async overview() {
    const p = page([
      ['div', { id: 'ov-scan-big' }], ['div', { id: 'ov-scan-when' }], ['div', { id: 'ov-scan-support' }],
      ['div', { id: 'ov-storage-big' }], ['div', { id: 'ov-storage-bar' }], ['div', { id: 'ov-storage-chips' }],
      ['div', { id: 'ov-storage-key' }], ['div', { id: 'ov-storage-note' }],
      ['select', { id: 'scan_day' }], ['input', { id: 'scan_time' }], ['select', { id: 'scan_timezone' }],
      ['div', { id: 'plex-library-pills' }], ['div', { id: 'disk-threshold-rows' }],
      ['script', { id: 'setg-bootstrap' }, JSON.stringify({
        scan_day: 'mon,thu', scan_time: '09:00', scan_timezone: 'Asia/Kolkata', disk_thresholds: {}, selected_libraries: ['1'],
      })],
    ], ['disk_thresholds', 'overview', 'general']);
    // Saturday 12 December 2026, 10:00 in London
    const NOW = Date.UTC(2026, 11, 12, 10, 0, 0);
    p.ctx.Date = class extends Date {
      constructor(...args) { super(...(args.length ? args : [NOW])); }
      static now() { return NOW; }
    };
    const edited = [];
    let savebar;
    p.ctx.MM.settings.savebar = { init: (o) => { savebar = o; }, isEdited: (el) => edited.includes(el.id), markDirty() {} };
    p.ctx.MM.api = {
      get: (u) => (u === '/api/settings/storage' ? Promise.resolve({ disks: 0 }) : Promise.resolve({ libraries: [] })),
      messageOf: (e, w) => w,
    };
    const set = (day, time, zone) => { p.id('scan_day').value = day; p.id('scan_time').value = time; p.id('scan_timezone').value = zone; };
    const scan = () => p.id('ov-scan-big').textContent + ' ' + p.id('ov-scan-when').textContent;
    const save = async (values) => {
      savebar.getPayload({ values, disk: { libs: [], disk: {} } }, { disk: { disk: {} } });
      savebar.refreshOverviewHero();
      await settle();
      return { scan: scan(), support: !p.id('ov-scan-support').hidden };
    };
    // what a browser put back over the served values
    set('fri', '01:00', 'UTC');
    p.ctx.MM.settings.general.init();
    await settle();
    const out = { loaded: { scan: scan() } };
    set('tue', '10:00', 'Europe/London');
    out.saved = await save({ scan_day: 'tue', scan_time: '10:00', scan_timezone: 'Europe/London' });
    // the day of the week it is already, once the time has gone, is next week's
    set('sat', '10:00', 'Europe/London');
    out.sameDay = await save({ scan_day: 'sat', scan_time: '10:00', scan_timezone: 'Europe/London' });
    set('sat', '10:01', 'Europe/London');
    out.laterToday = await save({ scan_day: 'sat', scan_time: '10:01', scan_timezone: 'Europe/London' });
    // changed again while its save is under way
    set('wed', '10:00', 'Europe/London');
    edited.push('scan_day');
    out.during = await save({ scan_day: 'sun', scan_time: '10:00', scan_timezone: 'Europe/London' });
    edited.length = 0;
    set('', '10:00', 'Europe/London');
    out.unscheduled = await save({ scan_day: '', scan_time: '10:00', scan_timezone: 'Europe/London' });
    set('tue', '10:00', 'Europe/London');
    out.rescheduled = await save({ scan_day: 'tue', scan_time: '10:00', scan_timezone: 'Europe/London' });
    return out;
  },

  async recipients() {
    const p = await newsletter();
    const { doc, boxes, ticks, add, remove, list, person } = p;
    const out = {};
    out.opened = ticks();
    await add(person(3));
    out.added = ticks();
    boxes()[1].checked = false;
    const held = boxes()[1];
    await add(person(4), () => held.focus());
    out.addedAfterAChoice = ticks();
    out.focusKept = doc.activeElement === held && doc.documentElement.contains(held);
    await remove(1);
    out.removed = ticks();
    await add(person(5, false));
    out.optedOut = ticks().length;
    await remove(2); await remove(3); await remove(4);
    out.none = list().textContent;
    await add(person(6));
    out.again = [ticks(), list().textContent.includes('No active')];
    return out;
  },

  // A list that cannot be read again after an add or a removal.
  async staleRecipients() {
    const p = await newsletter();
    const { boxes, ticks, add, remove, note, person, subscribers } = p;
    boxes()[1].checked = false;
    const out = {};
    p.fail(Infinity);
    await add(person(3));
    out.failed = { ticks: ticks(), note: note(), subscribers: subscribers(), errors: p.errors.slice() };
    p.fail(0);
    await add(person(4));
    out.recovered = { ticks: ticks(), note: note(), subscribers: subscribers() };
    p.fail(Infinity);
    await remove(4);
    out.failedAgain = { ticks: ticks().length, note: note() };
    p.fail(0);
    p.click(p.id('btn-send-newsletter'));
    p.click(p.id('btn-send-newsletter'));
    await settle();
    out.reopened = { ticks: ticks().length, note: note() };
    return out;
  },

  // The panel asks for the Base URL while it is empty, and Escape shuts the panel.
  async panelWords() {
    const p = await newsletter();
    const field = p.id('base_url');
    const note = () => p.id('newsletter-base-note').textContent;
    const out = { filled: note() };
    const toggle = async () => { p.click(p.id('btn-send-newsletter')); await settle(); };
    await toggle();
    field.value = '';
    await toggle();
    out.emptyOnOpen = note();
    out.noteClass = p.id('newsletter-base-note').querySelector('.fld-sub').className;
    field.value = 'https://media.example.com';
    p.fire(field, 'input');
    out.typed = note();
    field.value = ' ';
    p.fire(field, 'input');
    out.cleared = note();
    p.id('btn-send-newsletter').focus();
    p.id('btn-cancel-newsletter').focus();
    p.fire(p.id('newsletter-send-panel'), 'keydown', { key: 'Escape' });
    await settle();
    out.escape = { open: !p.id('newsletter-send-panel').hidden && p.ctx.MM.settings.rows.isOpen(p.id('newsletter-send-panel')),
      expanded: p.id('btn-send-newsletter').getAttribute('aria-expanded'), focused: p.doc.activeElement === p.id('btn-send-newsletter') };
    return out;
  },

  // Escape shuts the open panel from the button that opened it, but not while a send is under way.
  async escapeFromOpener() {
    const p = await newsletter();
    const opener = p.id('btn-send-newsletter');
    const panel = p.id('newsletter-send-panel');
    const look = () => ({
      open: p.ctx.MM.settings.rows.isOpen(panel),
      label: opener.textContent,
      expanded: opener.getAttribute('aria-expanded'),
      focused: p.doc.activeElement === opener,
    });
    const out = { before: look() };
    opener.focus();
    p.id('btn-confirm-newsletter').disabled = true;
    p.fire(opener, 'keydown', { key: 'Escape' });
    await settle();
    out.sending = look();
    p.id('btn-confirm-newsletter').disabled = false;
    p.fire(opener, 'keydown', { key: 'Enter' });
    await settle();
    out.otherKey = look();
    p.fire(opener, 'keydown', { key: 'Escape' });
    await settle();
    out.after = look();
    p.fire(opener, 'keydown', { key: 'Escape' });
    await settle();
    out.again = look();
    return out;
  },

  // The panel asks for what the chosen provider needs, and follows a change of provider.
  async providerNotes() {
    const p = await newsletter();
    const note = () => p.id('newsletter-base-note').textContent;
    const set = (id, v, type) => { p.id(id).value = v; p.fire(p.id(id), type || 'input'); };
    const out = {};
    p.ctx.MM.settings.savebar = { isEdited: () => false };
    out.mailgun = note();
    set('mail_provider', 'ses', 'change');
    out.sesEmpty = note();
    ['ses_region', 'ses_access_key_id', 'ses_secret_access_key'].forEach((id) => set(id, 'x'));
    out.sesNoFrom = note();
    set('ses_from_address', 'x');
    out.ses = note();
    set('mail_provider', 'smtp', 'change');
    out.smtpEmpty = note();
    set('smtp_host', 'x');
    set('smtp_from_address', 'x');
    out.smtp = note();
    set('mail_provider', '', 'change');
    out.unset = note();
    return out;
  },

  // A typed value of any field of the chosen provider waits for a save, and a field of another does not.
  async unsavedMail() {
    const p = await newsletter();
    const note = () => p.id('newsletter-base-note').textContent;
    const edited = new Set();
    p.ctx.MM.settings.savebar = { isEdited: (f) => edited.has(f.id) };
    p.id('mail_provider').value = 'smtp';
    p.fire(p.id('mail_provider'), 'change');
    p.id('smtp_host').value = 'x'; p.id('smtp_from_address').value = 'x';
    p.fire(p.id('smtp_host'), 'input');
    const out = { none: note() };
    for (const id of ['smtp_port', 'smtp_security', 'smtp_username', 'smtp_password', 'mailgun_domain']) {
      edited.clear(); edited.add(id);
      p.fire(p.id('smtp_host'), 'input');
      out[id] = note();
    }
    return out;
  },

  // The panel names everything missing, as the server does, and says a typed value waits for a save.
  async setupNotes() {
    const p = await newsletter();
    const note = () => p.id('newsletter-base-note').textContent;
    const set = (id, v) => { p.id(id).value = v; p.fire(p.id(id), 'input'); };
    const out = {};
    p.ctx.MM.settings.savebar = { isEdited: () => false };
    set('mailgun_api_key', '');
    out.noMail = note();
    set('base_url', '');
    out.nothing = note();
    set('base_url', 'ftp://x');
    out.mailAndFtp = note();
    set('mailgun_api_key', 'x');
    out.ftp = note();
    set('base_url', 'https://media.example.com');
    p.ctx.MM.settings.savebar.isEdited = (el) => el.id === 'base_url';
    set('base_url', 'https://media.example.org');
    out.unsaved = note();
    p.ctx.MM.settings.savebar.isEdited = () => false;
    set('base_url', 'https://media.example.net');
    out.saved = note();
    return out;
  },

  // The note is read again when a save finishes and when focus or a pointer returns to the panel.
  async noteRefresh() {
    const p = await newsletter();
    const note = () => p.id('newsletter-base-note').textContent;
    let edited = false;
    p.ctx.MM.settings.savebar = { isEdited: (el) => edited && el.id === 'base_url' };
    const typed = () => {
      edited = true;
      p.id('base_url').value = 'https://media.example.org';
      p.fire(p.id('base_url'), 'input');
      const said = note();
      edited = false;
      return said;
    };
    const out = {};
    const panel = p.id('newsletter-send-panel');
    out.typed = typed();
    out.stale = note();
    p.ctx.MM.settings.newsletter.settingsSaved();
    out.afterSave = note();
    typed();
    p.fire(panel, 'focusin');
    out.afterFocus = note();
    typed();
    p.fire(panel, 'pointerdown');
    out.afterPointer = note();
    return out;
  },

  // A send refused for the reason the note gives says it once, beside the button.
  async refusedOnce() {
    const p = await newsletter();
    const words = 'Set Base URL under General & Schedule first';
    p.id('base_url').value = '';
    p.ctx.MM.api.post = () => refused('base_url_missing', words, 400);
    p.ctx.MM.api.messageOf = (e) => e.message;
    p.ctx.MM.dom.stillAt = () => true;
    p.click(p.id('btn-send-newsletter'));
    await settle();
    p.click(p.id('btn-send-newsletter'));
    await settle();
    const before = p.id('newsletter-base-note').textContent;
    p.click(p.id('btn-confirm-newsletter'));
    await settle();
    const out = { before, note: p.id('newsletter-base-note').textContent, status: p.id('newsletter-send-status').textContent };
    p.fire(p.id('newsletter-send-panel'), 'focusin');
    out.noteAfterFocus = p.id('newsletter-base-note').textContent;
    p.id('base_url').value = 'ftp://x';
    p.fire(p.id('base_url'), 'input');
    out.changed = { note: p.id('newsletter-base-note').textContent, status: p.id('newsletter-send-status').textContent };
    return out;
  },

  // What the dialog says of removing someone who gets the newsletter, and of one who opted out.
  async removalWords() {
    const p = await newsletter([1]);
    await p.add(p.person(2, false));
    const said = [];
    p.ctx.UIFeedback.confirm = (o) => { said.push(o.body); return Promise.resolve(false); };
    await p.remove(1);
    await p.remove(2);
    return said;
  },

  // Users who get it, users who turned it off (shown, never picked) and guests, with a summary.
  async weeklyPeople() {
    const p = await newsletter([1], { users: [['amy', 'amy@example.com'], ['bob', 'bob@example.com']], off: [['cy', 'cy@example.com']] });
    const items = () => p.list().querySelectorAll('.recipient-item').map((i) => {
      const cb = i.querySelector('input');
      return [cb.value, cb.checked, cb.disabled, i.textContent.includes('Turned off')];
    });
    const out = { summary: p.id('newsletter-summary').textContent, heads: p.list().querySelectorAll('.recipient-group').map((h) => h.textContent), items: items() };
    p.click(p.list().querySelectorAll('button')[1]);
    out.none = items().map((i) => i[1]);
    p.click(p.list().querySelectorAll('button')[0]);
    out.all = items().map((i) => i[1]);
    return out;
  },

  // A count of nobody is said in words.
  async weeklyNoGuests() {
    const p = await newsletter([], { users: [['amy', 'amy@example.com']] });
    return p.id('newsletter-summary').textContent;
  },

  // A guest that is really a user's address is refused with a sentence pointing to the users above.
  async guestIsUser() {
    const p = await newsletter([1]);
    p.ctx.MM.api.postForm = () => Promise.reject({ error: 'is_user', status: 409, message: 'server words' });
    p.id('new-subscriber-email').value = 'amy@example.com';
    p.click(p.id('btn-add-subscriber'));
    await settle();
    return p.doc.querySelector('#new-subscriber-note').textContent;
  },

  // Where the focus goes when the recipient that has it is taken off the list.
  async recipientFocus() {
    const p = await newsletter([1, 2, 3]);
    const still = [];
    const focused = async (n) => {
      p.id('recipient-g-p' + n + '_example_com').focus();
      const ways = [];
      const focus = Node.prototype.focus;
      Node.prototype.focus = function (how) { ways.push(!!(how && how.preventScroll)); return focus.call(this, how); };
      await p.remove(n, true);
      Node.prototype.focus = focus;
      still.push(ways[ways.length - 1]);
      const active = p.doc.activeElement;
      return p.doc.documentElement.contains(active) ? active.id : 'nowhere';
    };
    const out = [await focused(2), await focused(3), await focused(1)];
    const q = await newsletter([1]);
    q.list().querySelector('button').focus();
    await q.remove(1, true);
    out.push(q.doc.documentElement.contains(q.doc.activeElement) ? q.doc.activeElement.id : 'nowhere');
    return { to: out, still };
  },

};

// The newsletter section with its recipients open.
async function newsletter(people, who = {}) {
    const p = page([
      ['div', { id: 'subscriber-list' }],
      ['input', { id: 'new-subscriber-email' }], ['button', { id: 'btn-add-subscriber' }, 'Add'],
      ['button', { id: 'btn-send-newsletter' }, 'Send now'], ['p', { id: 'newsletter-summary' }],
      ['div', { id: 'newsletter-send-panel', class: 'setg-fold' },
        ['div', { id: 'newsletter-recipient-list' }], ['div', { id: 'newsletter-recipient-note' }],
        ['div', { id: 'newsletter-base-note' }],
        ['button', { id: 'btn-cancel-newsletter' }, 'Cancel'],
        ['button', { id: 'btn-confirm-newsletter' }, 'Send newsletter'],
        ['span', { id: 'newsletter-send-status' }]],
      ['input', { id: 'base_url' }], ['select', { id: 'mail_provider' }], ['input', { id: 'mailgun_domain' }],
      ['input', { id: 'mailgun_api_key' }], ['input', { id: 'mailgun_from_address' }],
      ['input', { id: 'ses_region' }], ['input', { id: 'ses_access_key_id' }],
      ['input', { id: 'ses_secret_access_key' }], ['input', { id: 'ses_from_address' }],
      ['input', { id: 'smtp_host' }], ['input', { id: 'smtp_from_address' }],
      ['input', { id: 'smtp_port' }], ['select', { id: 'smtp_security' }], ['input', { id: 'smtp_username' }], ['input', { id: 'smtp_password' }],
    ], ['rows', 'integrations', 'newsletter']);
    p.id('base_url').value = 'https://media.example.com';
    ['mailgun_domain', 'mailgun_api_key', 'mailgun_from_address'].forEach((id) => { p.id(id).value = 'x'; });
    ['mail_provider', 'ses_region', 'ses_access_key_id', 'ses_secret_access_key', 'ses_from_address',
      'smtp_host', 'smtp_from_address'].forEach((id) => { p.id(id).value = ''; });
    let failing = 0;
    let subs = (people || [1, 2]).map((n) => ({ id: n, email: 'p' + n + '@example.com', active: true }));
    const errors = [];
    p.ctx.UIFeedback.error = (text) => errors.push(text);
    const person = (n, active) => ({ id: n, email: 'p' + n + '@example.com', active: active !== false });
    p.ctx.MM.api = {
      get: () => (failing-- > 0 ? refused('http_500', 'x', 500) : Promise.resolve({ subscribers: subs.slice(), recipients: (who.users || []).map(([username, email]) => ({ email, username }))
        .concat(subs.filter((x) => x.active).map((x) => ({ email: x.email, username: null }))),
        turned_off: (who.off || []).map(([username, email]) => ({ username, email })) })),
      postForm: () => Promise.resolve({}),
      delete: (u) => { subs = subs.filter((s) => '/api/subscribers/' + s.id !== u); return Promise.resolve({}); },
      messageOf: (e, w) => w,
    };
    Node.prototype.scrollIntoView = () => {};
    const panel = p.id('newsletter-send-panel');
    panel.hidden = true;
    p.ctx.MM.settings.newsletter.init();
    await settle();
    const boxes = () => p.id('newsletter-recipient-list').querySelectorAll('input');
    const ticks = () => boxes().map((b) => [b.value, b.checked]);
    const add = async (who, meanwhile) => {
      subs = subs.concat(who);
      p.id('new-subscriber-email').value = who.email;
      p.click(p.id('btn-add-subscriber'));
      if (meanwhile) meanwhile();
      await settle();
    };
    // `keepFocus`: the person has moved on to the recipients by the time the removal is done.
    const remove = async (n, keepFocus) => {
      const active = p.doc.activeElement;
      p.click(p.doc.querySelector('.sub-row[data-id="' + n + '"]').querySelector('.link-danger'));
      if (keepFocus) active.focus();
      await settle();
    };
    p.click(p.id('btn-send-newsletter'));
    await settle();
    return Object.assign(p, {
      boxes, ticks, add, remove, person, errors,
      list: () => p.id('newsletter-recipient-list'),
      note: () => p.id('newsletter-recipient-note').textContent,
      subscribers: () => p.doc.querySelectorAll('.sub-row').map((r) => r.querySelector('.em').textContent),
      fail: (n) => { failing = n; },
    });
}

scenarios[process.argv[2]](...process.argv.slice(3)).then(
  (out) => process.stdout.write(JSON.stringify(out)),
  (err) => { console.error(err); process.exit(1); }
);
