// Runs Settings > Email's script against the small fake DOM, at a fixed moment, and prints the
// outcome of one scenario as JSON.
// Usage: node settings_email_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

Node.prototype.replaceChildren = function (...kids) { this.textContent = ''; kids.forEach((k) => this.appendChild(k)); };
Node.prototype.scrollIntoView = () => {};

// Saturday 12 December 2026, noon UTC.
const NOW = Date.UTC(2026, 11, 12, 12);
class FixedDate extends Date {
  constructor(...args) { super(...(args.length ? args : [NOW])); }
  static now() { return NOW; }
}

const MAIL = ['mailgun_domain', 'mailgun_api_key', 'mailgun_from_address'];

async function page({ saved = {}, subscribers = { recipients: [], turned_off: [] }, users = [] } = {}) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, ['div', { class: 'setg-pg' },
    ['h3', { id: 'newsletter-next' }], ['p', { id: 'newsletter-lacks' }], ['div', { id: 'newsletter-goes' },
      ['div', { id: 'newsletter-summary' }], ['span', { id: 'newsletter-news' }]],
    ['div', { id: 'newsletter-people' }],
    ...MAIL.concat('base_url', 'mail_provider', 'scan_day', 'scan_time', 'scan_timezone').map((id) => ['input', { id }]),
  ]));
  const stored = Object.assign({
    mailgun_domain: 'mg.example.com', mailgun_api_key: 'k', mailgun_from_address: 'mail@example.com',
    base_url: 'https://media.example.com', mail_provider: 'mailgun',
    scan_day: 'mon', scan_time: '09:00', scan_timezone: 'UTC',
  }, saved);
  Object.keys(stored).forEach((id) => { doc.getElementById(id).value = stored[id]; });
  const told = [];
  doc.dispatchEvent = (e) => told.push(e.detail);
  const ctx = {
    document: doc, console, Promise, Intl, Date: FixedDate, setTimeout: () => 0, clearTimeout: () => {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    addEventListener: () => {}, matchMedia: () => ({ matches: true }), getComputedStyle: () => ({}),
    MM: { dom: {} },
    UIFeedback: {},
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  ['core/dom.js', 'settings/rows.js', 'settings/integrations.js', 'settings/newsletter.js'].forEach((f) => {
    vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx);
  });
  const state = { down: false };
  ctx.MM.api = {
    get: (u) => {
      if (state.down) return Promise.reject({ status: 500 });
      if (u === '/api/users') return Promise.resolve({ users });
      if (u === '/api/newsletter/last') return Promise.resolve({ last: null });
      return Promise.resolve(subscribers);
    },
    messageOf: (e, words) => words,
  };
  ctx.MM.settings.savebar = {
    savedValue: (id) => stored[id],
    isEdited: (el) => el.value !== stored[el.id],
  };
  const nl = ctx.MM.settings.newsletter;
  nl.follow(stored);
  const id = (x) => doc.getElementById(x);
  return {
    doc, nl, id, stored, told, state,
    start: async () => { nl.init(); await settle(); },
    head: () => id('newsletter-next').textContent,
    people: () => id('newsletter-people').querySelectorAll('li').map((li) => [
      li.querySelector('div').childNodes[0].textContent,
      li.querySelector('small').textContent,
      li.querySelector('em').textContent,
    ]),
  };
}

const user = (username, email) => ({ username, email });

const scenarios = {
  // Who gets it covers everyone: each recipient, who turned it off, who has no address and who
  // shares another's.
  async everyone() {
    const p = await page({
      users: [user('amy', 'amy@example.com'), user('bob', 'bob@example.com'),
        user('cy', null), user('dee', 'Amy@Example.com')],
      subscribers: {
        recipients: [{ username: 'amy', email: 'amy@example.com' }],
        turned_off: [{ username: 'bob', email: 'bob@example.com' }],
      },
    });
    await p.start();
    return { people: p.people(), count: p.nl.standing().people };
  },

  async peopleFail() {
    const p = await page({ users: [user('amy', null)] });
    p.state.down = true;
    await p.start();
    const box = p.id('newsletter-people');
    const failed = box.textContent;
    p.state.down = false;
    click(p.doc, box.querySelector('.setg-retry'));
    await settle();
    return { failed, retried: p.people() };
  },

  // The date follows what is saved, not what is being typed.
  async schedule() {
    const p = await page();
    await p.start();
    const out = { loaded: p.head(), standing: p.nl.standing() };
    p.id('scan_day').value = 'thu';
    p.nl.refresh({});
    out.typed = p.head();
    p.stored.scan_day = 'thu';
    p.nl.refresh({ scan_day: 'thu' });
    out.saved = p.head();
    out.told = p.told.map((s) => s.day);
    p.stored.scan_day = 'mon,thu';
    p.id('scan_day').value = 'mon,thu';
    p.nl.refresh({});
    out.several = p.head();
    return out;
  },

  async lacking() {
    const out = {};
    for (const [name, saved] of [['mail', { mailgun_api_key: '' }], ['address', { base_url: '' }]]) {
      const p = await page({ saved });
      await p.start();
      const link = p.id('newsletter-lacks').querySelector('a');
      out[name] = {
        head: p.head(), to: link.getAttribute('href'), say: link.textContent,
        goes: !p.id('newsletter-goes').hidden,
      };
    }
    return out;
  },
};

scenarios[process.argv[2]]().then(
  (out) => process.stdout.write(JSON.stringify(out)),
  (err) => { console.error(err); process.exit(1); }
);
