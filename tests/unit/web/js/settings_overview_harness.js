// Runs Settings' Overview card (settings/overview.js) with the disks and the weekly email stood in
// for, and prints every scenario's outcome as JSON.
'use strict';
const { load } = require('./setup_dom');
const { Node } = require('./fake_dom');

const DISK = { key: 'films', path: 'Films', readable: true };
const trouble = { title: 'The Films disk is full', text: 'Too little can be evicted.', act: 'storage', disk: 'films' };

function open({ attrs = {}, troubles = [], near = false, disksRead = true, failed = false, configured = true, email, limit, spent } = {}) {
  let led;
  const disks = {
    init() {}, refresh() {}, repaint() {}, retry() {},
    lead: (key) => { led = key; },
    data: () => (failed ? null : { storage: { configured, disks: [DISK] } }),
    near: () => near,
    troubles: () => troubles,
  };
  const page = load([
    (win) => {
      const doc = win.document;
      const run = (name) => ['a', { 'data-run': name }, ['span', { class: 'yo-row__sub' }, 'Checking…'],
        ['span', { class: 'conn-dot' }], ['span', { class: 'btn-test', hidden: '' }]];
      const { build } = require('./fake_dom');
      doc.body.appendChild(build(doc, ['div', {},
        ['a', { class: 'stx-link', 'data-sec': 'overview' }, ['span', { class: 'stx-link__sub' }]],
        ['div', { id: 'ov-now', ...attrs }, ['p', { role: 'status' }], ['div', { 'data-ov-card': '' }]],
        run('email'), run('ai'), run('omdb'),
        ['div', { id: 'setg-ai-need', 'data-spent': String(spent || 0) }],
        ['a', { class: 'stx-link', 'data-sec': 'cleanup' }, ['span', { class: 'stx-link__sub' }]],
        ['span', { 'data-toggle': '', 'data-target': 'eviction_mode', 'aria-checked': 'true' }]]));
      win.MM.settings = { disks, newsletter: email && { standing: () => email },
        savebar: { savedValue: (id) => (id === 'ai_monthly_budget' ? limit : id === 'keep_free_gb' ? '20' : undefined) } };
    },
    'settings/overview.js',
  ]);
  const { doc, MM } = page;
  MM.settings.overview.init();
  if (disksRead) doc.listeners['mm:disks-read'].forEach((fn) => fn({}));
  const one = (s) => doc.querySelector(s);
  const text = (s) => (one(s) ? one(s).textContent : null);
  return {
    ...page,
    overview: MM.settings.overview,
    led: () => led || null,
    cleanup: () => text('.stx-link[data-sec="cleanup"] .stx-link__sub'),
    card: () => ({
      lead: text('.dlg-lead'),
      title: text('.dlg-now__t'),
      text: text('.dlg-now__txt p'),
      acts: doc.querySelectorAll('.dlg-acts .btn').map((b) => [b.textContent, b.getAttribute('data-space-open') || b.getAttribute('href')]),
      at: doc.querySelectorAll('.dlg-acts [data-space-disk]').map((b) => b.getAttribute('data-space-disk')),
      rows: doc.querySelectorAll('.dlg-also__t').map((t) => t.childNodes[0].textContent),
      tick: !!one('.dlg-mk use[href="#i-check"]'),
      line: [text('.stx-link__sub'), one('.stx-link__sub').className],
    }),
    run: (name) => {
      const row = one('[data-run="' + name + '"]');
      return [row.querySelector('.yo-row__sub').textContent, !row.querySelector('.btn-test').hidden];
    },
  };
}

const item = (title, tone = 'warn') => ({ tone, title });

const scenarios = {
  // Told in the wrong order, they stand in the order of their sources.
  order() {
    const t = open({ troubles: [trouble], attrs: { 'data-budget': 'near', 'data-ai-short': '$8 of $10' } });
    t.overview.paintService('email', 'err', 'Not answering');
    t.overview.say('downloading', [item('downloading')]);
    t.overview.say('answer', [item('answer')], {});
    t.overview.say('setup', [item('setup')]);
    return t.card();
  },
  unreadDisk() {
    return open({ troubles: [{ case: 'unread', title: 'The Films disk can’t be read', act: 'storage' }] }).card();
  },
  waitingLast() {
    const t = open({ troubles: [trouble] });
    t.overview.say('answer', [item('engine off', 'off')], {});
    t.overview.say('downloading', [item('checking', 'checking')]);
    return t.card();
  },
  allWell() {
    const t = open();
    t.overview.say('answer', [], {});
    return t.card();
  },
  disksUnread() {
    const t = open({ disksRead: false });
    t.overview.say('answer', [], {});
    return t.card();
  },
  disksFailed() {
    const t = open({ failed: true });
    t.overview.say('answer', [], {});
    return t.card();
  },
  keyGone() {
    const t = open({ attrs: { 'data-ai-refused': 'yes' } });
    t.overview.say('answer', [], {});
    t.overview.paintService('ai', 'off', 'Not set up');
    return t.card();
  },
  limitRaised() {
    const attrs = { 'data-budget': 'over', 'data-limit': '10' };
    return [open({ attrs, limit: '10' }), open({ attrs, limit: '20' })].map((t) => {
      t.overview.say('answer', [], {});
      return t.card().title;
    });
  },
  // Served with a limit of $10 and $8 of it spent, then another limit saved.
  limitSaved() {
    const attrs = { 'data-limit': '10', 'data-budget': 'near', 'data-ai-short': '$8.00 of $10',
      'data-ai-spent': '$8.00 of $10 this month', 'data-ai-name': 'Claude', 'data-resumes': '1 May' };
    return ['8', '20'].map((limit) => {
      const t = open({ attrs, limit, spent: 8 });
      t.overview.say('answer', [], {});
      t.overview.paintService('ai', 'ok', 'Connected');
      const dot = t.doc.querySelector('[data-run="ai"] .conn-dot');
      return [t.card().title, t.run('ai')[0], dot.classList.contains('warn')];
    });
  },
  nearlyFull() {
    const t = open({ near: true });
    t.overview.say('answer', [], {});
    return t.card();
  },
  cannotMakeRoom() {
    const t = open({ troubles: [trouble] });
    t.overview.say('answer', [], {});
    return t.card();
  },
  aiAsked() {
    const t = open();
    t.overview.say('answer', [], {});
    t.overview.paintService('ai', 'untested', 'Testing…');
    return t.card();
  },
  cleanupLine() {
    const waiting = open({ attrs: { 'data-waiting': 'yes' } });
    const first = waiting.cleanup();
    waiting.overview.say('setup', []);
    return [first, waiting.cleanup(), open({ configured: false }).cleanup()];
  },
  // The disk whose button the card has, with the disk first and with setup ahead of it.
  leading() {
    return [{}, { 'data-waiting': 'yes' }].map((attrs) => {
      const t = open({ troubles: [trouble], attrs });
      t.overview.say('answer', [], {});
      return t.led();
    });
  },
  aiAlone() {
    const t = open({ attrs: { 'data-ai-refused': 'yes', 'data-ai-name': 'Claude' } });
    t.overview.say('answer', [], {});
    return t.card();
  },
  plexTrouble() {
    const t = open({ attrs: { 'data-trouble': 'Plex may not delete.' } });
    t.overview.say('answer', [], {});
    return t.card();
  },
  // Nothing connected: setup is said from the first, and all is never well.
  unfinished() {
    const t = open({ attrs: { 'data-waiting': 'yes' } });
    t.overview.say('answer', [], {});
    return t.card();
  },
  keyboard() {
    const t = open({ troubles: [trouble] });
    t.overview.say('answer', [], {});
    const before = t.doc.querySelector('.dlg-acts .btn');
    before.focus();
    t.overview.say('services', []);
    const same = t.doc.querySelector('.dlg-acts .btn') === before;
    t.overview.paintService('email', 'err', 'Not answering');
    const at = t.doc.activeElement;
    return { same, kept: t.doc.body.contains(at) && at.textContent === before.textContent };
  },
  running() {
    const t = open({ email: { lacks: { to: '#intg-email', say: 'Set up email' } } });
    t.overview.paintService('omdb', 'off', 'Not set up');
    const lacking = { email: t.run('email'), omdb: t.run('omdb') };
    const u = open({ email: { lacks: null, day: 'Monday', date: '4 Jan', time: '09:00', people: 1 },
      attrs: { 'data-ai-name': 'Claude', 'data-ai-spent': '$3 of $10 this month' } });
    u.overview.paintService('ai', 'ok', 'Connected');
    return { ...lacking, sent: u.run('email'), ai: u.run('ai') };
  },
};

Node.prototype.replaceChildren = Node.prototype.replaceChildren || function (...kids) { this.textContent = ''; this.append(...kids); };
const out = {};
for (const [name, run] of Object.entries(scenarios)) {
  try { out[name] = run(); } catch (e) { out[name] = { broke: String(e.stack || e) }; }
}
process.stdout.write(JSON.stringify(out));
