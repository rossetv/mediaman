// Runs panel/email.js with the real MM.save, MM.controls and MM.panel.services, on the pane's own
// markup, against a made-up server. It is Saturday 12 December 2026, 10:00 UTC.
// Usage: node panel_email_harness.js <scenario> <json>
'use strict';
const { world, run, clone } = require('./panel_shared_world.js');

const STORED = {
  scan_day: 'mon', scan_time: '09:00', scan_timezone: 'UTC', base_url: 'https://mediaman.example.com',
  mail_provider: 'mailgun', mailgun_domain: 'mg.example.com', mailgun_api_key: 'x',
  mailgun_from_address: 'mediaman@mg.example.com',
};
const USERS = [
  { username: 'dee', email: 'amy@example.com' }, { username: 'amy', email: 'amy@example.com' },
  { username: 'bob', email: 'bob@example.com' }, { username: 'cy', email: null },
];
const SUBSCRIBERS = {
  recipients: [{ username: 'amy', email: 'amy@example.com' }],
  turned_off: [{ username: 'bob', email: 'bob@example.com' }],
};

async function page({ spec, stored = {}, answers = {}, how = {} }) {
  const routes = (method, url) => {
    if (how.down && how.down.test(url)) return { fail: 500, error: 'x', message: 'x' };
    const key = `${method} ${url.split('?')[0]}`;
    if (key in answers) return answers[key];
    if (key === 'GET /api/users') return { users: USERS };
    if (key === 'GET /api/subscribers') return SUBSCRIBERS;
    if (key === 'GET /api/newsletter/last') return { last: null };
    if (key === 'GET /api/newsletter/next') return { letter: null };
    return null;
  };
  const all = { ...STORED, ...stored };
  Object.keys(all).forEach((k) => { if (all[k] === null) delete all[k]; });
  const w = world({ stored: all, routes });
  w.drawn = [];
  // The fake DOM splits a selector at its commas, and a saved day may hold one.
  const { q } = w.ctx.MM.dom;
  w.ctx.MM.dom.q = (selector, within) => {
    const option = /^option\[value="(.*)"\]$/.exec(selector);
    return option ? within.children.find((o) => o.getAttribute('value') === option[1]) || null : q(selector, within);
  };
  w.ctx.Date.now = () => Date.parse('2026-12-12T10:00:00Z') + w.now();
  w.build(spec);
  const parts = w.ctx.MM.parts;
  parts.note = (o) => {
    const node = w.ctx.document.createElement('div');
    node.textContent = o.title;
    node.press = () => o.action.onPress(node);
    w.note = node;
    return node;
  };
  parts.sheet = (o, then) => {
    const el = w.ctx.document.createElement('form');
    (o.body || []).forEach((n) => el.appendChild(n));
    const s = { el, ok: w.ctx.document.createElement('button'), options: o, then };
    w.sheets.push(s);
    return s;
  };
  w.ctx.MM.panel = { letter: { draw: (host, html) => w.drawn.push([host.id, html]) } };
  const fs = require('fs');
  const vm = require('vm');
  const path = require('path');
  ['panel/save.js', 'panel/controls.js', 'panel/services.js', 'panel/email.js'].forEach((f) => {
    vm.runInContext(fs.readFileSync(path.resolve(__dirname, '../../../../src/mediaman/web/static/js', f), 'utf8'), w.ctx);
  });
  w.$ = (id) => w.ctx.document.getElementById(id);
  w.text = (id) => (w.$(id).hidden ? null : w.$(id).textContent);
  // Not by selector: the fake DOM splits one at its spaces.
  w.field = (label) => w.ctx.document.querySelectorAll('[aria-label]')
    .find((n) => n.getAttribute('aria-label') === label);
  w.show = async (path_ = 'settings/email') => {
    w.emit('mm:you-shown', { group: 'email', path: path_ });
    await w.advance(1000);
  };
  w.type = async (label, value) => {
    w.field(label).value = value;
    w.fire(w.field(label), 'input');
    await w.advance(1000);
  };
  w.press = async (node) => { w.click(node); await w.advance(1000); };
  w.change = async (id, value) => {
    w.$(id).value = value;
    w.fire(w.$(id), 'change');
    await w.advance(1500);
  };
  w.puts = () => w.sent('PUT', '/api/settings').map((r) => r[2]);
  await w.show();
  return w;
}

const scenarios = {
  async head(args) {
    const w = await page(args);
    return {
      when: w.text('em-when'), who: w.text('em-who'), lacks: w.$('em-lacks').hidden ? null
        : [w.$('em-lacks-to').textContent, w.$('em-lacks-to').getAttribute('href')],
      address: w.text('em-address'), fold: w.$('intg-email').querySelector('.intg-fold').textContent,
      open: !w.$('intg-email').classList.contains('is-collapsed'), sub: w.text('intg-sub-email'),
      made: w.$('intg-sub-email').querySelectorAll('img').length, last: w.$('em-last').textContent,
      // What each list of the schedule shows, where it offers it.
      chosen: ['em-day', 'em-zone'].map((id) => w.$(id).children
        .filter((o) => o.getAttribute('value') === w.$(id).value).map((o) => o.getAttribute('value'))),
    };
  },

  // The first read of the settings fails, and the page is opened again.
  async late(args) {
    const how = { down: /api\/settings$/ };
    const w = await page({ ...args, how, stored: { mailgun_api_key: null, mailgun_domain: null } });
    const open = () => !w.$('intg-email').classList.contains('is-collapsed');
    const before = open();
    how.down = null;
    await w.show();
    return { before, after: open() };
  },

  async people(args) {
    const how = { down: args.down ? /subscribers/ : null };
    const w = await page({ ...args, how });
    const list = () => w.$('em-ppl').children.map((li) => [li.textContent, li.classList.contains('is-off')]);
    const failed = w.note && w.note.textContent;
    if (how.down) {
      how.down = null;
      w.note.press();
      await w.advance();
    }
    return { failed, people: list(), who: w.text('em-who') };
  },

  async schedule(args) {
    const w = await page(args);
    await w.change('em-day', 'thu');
    const day = w.text('em-when');
    w.$('em-time').value = '10:30';
    w.fire(w.$('em-time'), 'change');
    await w.advance(500);
    const early = w.puts().length;
    await w.advance(1000);
    await w.change('em-zone', 'Europe/London');
    return { day, early, puts: w.puts(), said: w.said, when: w.text('em-when') };
  },

  async fields(args) {
    const w = await page({ ...args, stored: { mail_provider: 'mailgun' } });
    const radio = (p) => w.ctx.document.querySelector(`[data-prov="${p}"]`);
    await w.type('Mailgun domain', 'mg2.example.com');
    const typed = w.puts().length;
    await w.press(w.field('Save Mailgun domain'));
    await w.press(radio('ses'));
    const chosen = { puts: w.puts().length, note: w.text('em-still') };
    const fill = [['Amazon SES region', 'eu-west-1'], ['Amazon SES from address', 'bob@example.com'],
      ['Amazon SES access key ID', 'AKIAEXAMPLE'], ['Amazon SES secret access key', 'made-up']];
    for (const [label, value] of fill) {
      await w.type(label, value);
      await w.press(w.field(`Save ${label}`));
    }
    const completed = w.puts().slice(-1)[0];
    await w.press(radio('smtp'));
    for (const [label, value] of [['SMTP server', 'smtp.example.com'], ['SMTP port', '587'],
      ['SMTP from address', 'amy@example.com'], ['SMTP user name', 'amy'], ['SMTP password', 'made-up']]) {
      await w.type(label, value);
      await w.press(w.field(`Save ${label}`));
    }
    w.field('SMTP security').value = 'tls';
    w.fire(w.field('SMTP security'), 'change');
    await w.advance(1000);
    for (const [label, value] of [['Mailgun from address', 'amy@example.com'], ['Mailgun API key', 'made-up']]) {
      await w.press(radio('mailgun'));
      await w.type(label, value);
      await w.press(w.field(`Save ${label}`));
    }
    const sent = w.puts();
    await w.press(radio('ses'));
    return {
      typed, chosen, completed, keys: sent.flatMap((b) => Object.keys(b)),
      switched: w.puts().slice(-1)[0],
    };
  },

  // A provider's card: what is typed there, and the Save of one secret pressed.
  async secret(args) {
    const w = await page(args);
    if (args.provider) await w.press(w.ctx.document.querySelector(`[data-prov="${args.provider}"]`));
    for (const [label, value] of args.type) await w.type(label, value);
    const before = w.puts().length;
    await w.press(w.field(`Save ${args.save}`));
    const under = w.ctx.document.querySelector('.st-said');
    return {
      // The page's own checks of what is saved send no values.
      tests: w.sent('POST', '/api/settings/test/').map((r) => r[2]).filter(Boolean), puts: w.puts().slice(before),
      under: under ? under.textContent : '', held: w.field(args.save).value, said: w.said,
    };
  },

  async send(args) {
    const w = await page(args);
    await w.press(w.$('em-send'));
    const sheet = w.sheets[0];
    const boxes = sheet && sheet.el.querySelectorAll('input').map((b) => [b.value, b.checked, b.disabled]);
    if (sheet) sheet.then(sheet);
    await w.advance(20000);
    return {
      boxes, title: sheet && sheet.options.title, posts: w.sent('POST', '/api/newsletter/send').map((r) => r[2]),
      said: w.said, errors: w.errors, button: w.waited.slice(-1)[0] && w.waited.slice(-1)[0].said,
    };
  },

  // Select none and Select all of the dialog, and what each leaves ticked.
  async quick(args) {
    const w = await page(args);
    await w.press(w.$('em-send'));
    const sheet = w.sheets[0];
    const [all, none] = sheet.el.querySelectorAll('button');
    const look = () => ({ ticked: sheet.el.querySelectorAll('input').filter((b) => b.checked).map((b) => b.value), send: !sheet.ok.disabled });
    await w.press(none);
    const off = look();
    await w.press(all);
    return { none: off, all: look() };
  },

  async letter(args) {
    const w = await page(args);
    return {
      drawn: w.drawn.map((d) => d[0]), none: w.text('em-none'), box: w.$('em-letter').hidden,
      subject: w.$('em-subject').textContent, label: w.$('em-letter').getAttribute('aria-label'),
      posts: w.sent('POST', '/api/newsletter/').length,
    };
  },

  async changing(args) {
    const w = await page(args);
    const all = w.ctx.document.querySelectorAll('button, input, select');
    return {
      unmarked: all.filter((n) => !n.hasAttribute('data-changes'))
        .map((n) => n.getAttribute('aria-label') || n.textContent),
    };
  },
};

run(scenarios);
void clone;
