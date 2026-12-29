// Runs panel/people.js and panel/person.js with the real MM.save and controls against a made-up
// server. Usage: node panel_people_harness.js <scenario> [json]
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { build } = require('./fake_dom.js');
const { world, run, clone } = require('./panel_shared_world.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const HOSTILE = '<img src=x onerror=a()>';

const USERS = [
  { id: 1, username: 'amy', role: 'admin', avatar_url: '/static/a.svg', may_ask: true, plex_linked_at: null },
  { id: 2, username: 'bob', role: 'viewer', avatar_url: '/api/avatars/2?v=abc', may_ask: true, plex_linked_at: '2026-03-01T10:00:00+00:00' },
];
const PAGE = {
  id: 2, username: 'bob', avatar_url: '/api/avatars/2?v=abc', role: 'viewer', email: 'bob@example.com', created_at: '2026-03-02T10:00:00+00:00',
  watched: [{ title: 'Monsoon Hotel', poster_url: null, at: '2026-03-05T10:00:00+00:00' }],
  asked: [{ title: 'Night Ferry', kind: 'movie', state: 'ready', poster_url: '', mine: true, href: '/title/night-ferry' }],
  weekly: true, devices: 2, tvs: ['Living room'], claudes: 1,
};

/* *answers* maps "METHOD url" to what the server says, in place of the usual. */
function page({ users = USERS, person = {}, answers = {}, stored = { keep_signed_in: 'anywhere' }, yes = true } = {}) {
  const shown = { ...clone(PAGE), ...person };
  const known = clone(users);
  const w = world({
    stored,
    routes: (method, url, body) => {
      const [verb, at] = url.startsWith('PATCH ') || url.startsWith('DELETE ') ? url.split(' ') : [method, url];
      if (answers[verb + ' ' + at]) return answers[verb + ' ' + at];
      if (at === '/api/users' && verb === 'GET') return { users: clone(known), current: 'amy' };
      if (at === '/api/users' && verb === 'POST') known.push({ id: 3, username: body.username, role: body.role });
      if (at.startsWith('/api/history')) return { items: [{ title: 'Copper Moon', action_label: 'finished', created_at: '2026-03-05T10:00:00+00:00' }] };
      if (/\/page$/.test(at)) return clone(shown);
      if (at.endsWith('/reset-password')) return { password: 'maple-4821-river-0000' };
      if (at.endsWith('/email')) return { email: body.email };
      return null;
    },
  });
  const ctx = w.ctx;
  w.shown = shown;
  w.known = known;
  ctx.MM.api.patch = (url, body) => ctx.MM.api.post('PATCH ' + url, body);
  ctx.MM.api.delete = (url) => ctx.MM.api.post('DELETE ' + url, {});
  ctx.MM.dom.copyText = (text) => { w.copied = text; return Promise.resolve(); };
  w.frames = {};
  w.went = [];
  ctx.MM.you = {
    frame: (at, def) => { w.frames[at] = def; },
    retitle: () => {},
    go: (to) => w.went.push(to),
    up: () => w.went.push('up'),
  };
  w.answerYes = yes;
  ctx.MM.parts.note = (o) => w.ctx.MM.dom.el('div', 'st-note', o.title);
  ctx.MM.parts.sheet = (o, then) => {
    const el = w.doc.body.appendChild(build(w.doc, ['form', {}]));
    [].concat(o.body || []).forEach((node) => el.appendChild(node));
    el.querySelectorAll('input').forEach((i) => { if (i.value === undefined) i.value = ''; });
    const sheet = { options: o, el, open: true };
    sheet.close = () => { sheet.open = false; };
    sheet.submit = () => Promise.resolve(then ? then(sheet) : undefined).then((said) => { if (said !== false) sheet.close(); });
    w.sheets.push(sheet);
    return sheet;
  };
  ['downloads/say.js', 'panel/controls.js', 'panel/save.js', 'panel/people.js', 'panel/person.js']
    .forEach((f) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8'), ctx));

  const q = (name) => ['data-pp-list', name];
  const spec = ([attr, value]) => ['div', { [attr]: value }];
  w.build(['div', {}, spec(q('count')), spec(q('failed')), spec(q('list')), spec(q('keep-sub')),
    ['select', { 'data-pp-list': 'keep', 'data-changes': '' },
      ['option', { value: 'anywhere' }, 'Any network'], ['option', { value: 'same_network' }, 'Same network only'], ['option', { value: 'off' }, 'Off']],
    ['button', { 'data-pp-add': '', 'data-changes': '' }, 'Add a person'],
    ['div', { 'data-pp-one': '' }]]);
  w.$ = (s) => w.doc.body.querySelector(s);
  w.all = (s) => w.doc.body.querySelectorAll(s);
  w.open = async (where) => {
    w.emit('mm:you-shown', { group: 'people', path: where });
    await w.advance(1000);
  };
  w.one = () => w.$('[data-pp-one]');
  w.button = (key) => w.one().querySelector('[data-pp="' + key + '"]');
  w.press = async (node) => { w.click(node); await w.advance(1000); };
  w.writes = () => w.requests.filter((r) => r[0] !== 'GET').map((r) => (r[1].indexOf(' ') > 0 ? [...r[1].split(' '), r[2]] : r));
  w.changers = () => w.all('[data-changes]').length;
  return w;
}

const scenarios = {
  async list() {
    const w = page({ users: [USERS[0], { ...USERS[1], username: HOSTILE }] });
    await w.open('settings/users');
    const rows = w.all('a.gl-row');
    return {
      count: w.$('[data-pp-list="count"]').textContent,
      rows: rows.map((r) => r.textContent),
      hrefs: rows.map((r) => r.getAttribute('href')),
      made: w.$('[data-pp-list="list"]').querySelectorAll('img').map((i) => i.getAttribute('src')),
      asked: w.sent('GET', '/api/history').map((r) => r[1]),
      keep: w.$('[data-pp-list="keep-sub"]').textContent,
      title: w.frames['settings/users'].title('settings/users/2'),
    };
  },

  async keep({ confirm = true }) {
    const w = page();
    await w.open('settings/users');
    w.confirms = confirm;
    const select = w.$('select');
    select.value = 'off';
    w.fire(select, 'change');
    await w.advance(1000);
    return { writes: w.writes(), shows: select.value, sub: w.$('[data-pp-list="keep-sub"]').textContent, said: w.said, errors: w.errors, reauths: w.reauths };
  },

  async add({ name = 'riley', password = 'Copper lantern 41', answer, cancel = false }) {
    const w = page({ answers: answer ? { 'POST /api/users': answer } : {} });
    // the shared world's errors carry no list of the rules broken
    if (answer && answer.issues) {
      const api = w.ctx.MM.api;
      api.post = () => Promise.reject(new api.APIError(answer.error, 'No', answer.fail, answer.issues));
    }
    await w.open('settings/users');
    await w.press(w.$('[data-pp-add]'));
    const sheet = w.sheets[0];
    const [n, p] = [sheet.el.querySelector('input[type="text"]'), sheet.el.querySelector('input[type="password"]')];
    n.value = name;
    p.value = password;
    w.confirms = !cancel;
    sheet.submit();
    await w.advance(1000);
    const why = (id) => sheet.el.querySelector('#pp-why-' + id).textContent;
    return {
      writes: w.writes(), open: sheet.open, said: w.said,
      why: { name: why('name'), pass: why('pass'), rest: why('rest') },
      focused: w.doc.activeElement === n ? 'name' : w.doc.activeElement === p ? 'pass' : '',
      kept: p.value,
      rows: w.all('a.gl-row').map((r) => r.getAttribute('href')),
    };
  },

  // What the dialog found wrong at a field, before and after typing there.
  async retype() {
    const w = page();
    await w.open('settings/users');
    await w.press(w.$('[data-pp-add]'));
    const sheet = w.sheets[0];
    const out = [];
    for (const [type, id] of [['text', 'name'], ['password', 'pass']]) {
      const input = sheet.el.querySelector('input[type="' + type + '"]');
      sheet.el.querySelector('input[type="text"]').value = type === 'text' ? 'ri' : 'riley';
      sheet.el.querySelector('input[type="password"]').value = 'short';
      sheet.submit();
      await w.advance(1000);
      const look = () => [!!sheet.el.querySelector('#pp-why-' + id).textContent, input.getAttribute('aria-invalid')];
      const before = look();
      w.fire(input, 'input');
      out.push([before, look()]);
    }
    return out;
  },

  // A row taken out of a list: its fade ends first, then its height; a second one gets no event.
  async leave() {
    const w = page();
    vm.runInContext(fs.readFileSync(path.join(JS, 'settings/rows.js'), 'utf8'), w.ctx);
    w.ctx.MM.dom.reducedMotion = () => false;
    const list = w.build(['ul', {}, ...['amy', 'bob', 'cy'].map((n) => ['li', {}, ['button', { class: 'del' }, n]])]);
    const rows = list.children.slice();
    let done = 0;
    const focused = () => w.doc.activeElement.textContent;
    const out = {};
    rows[1].firstChild.focus();
    w.ctx.MM.settings.rows.leave(rows[1], { focusSelector: '.del', done: () => { done += 1; } });
    w.fire(rows[1], 'transitionend', { propertyName: 'opacity' });
    out.faded = [rows[1].isConnected, done];
    w.fire(rows[1], 'transitionend', { propertyName: 'height' });
    out.closed = [rows[1].isConnected, done, focused()];
    rows[2].firstChild.focus();
    w.ctx.MM.settings.rows.leave(rows[2], { focusSelector: '.del' });
    await w.advance(1000);
    out.silent = [rows[2].isConnected, focused()];
    return out;
  },

  async person({ person, users }) {
    const w = page({ person, users });
    await w.open('settings/users/2');
    return {
      words: w.one().textContent,
      links: w.one().querySelectorAll('a[href]').map((a) => a.getAttribute('href')),
      weekly: !!w.button('weekly'),
      marked: ['role', 'asks', 'weekly', 'email', 'reset', 'out', 'plex', 'remove']
        .filter((k) => w.button(k) && !w.button(k).hasAttribute('data-changes')),
      images: w.one().querySelectorAll('img').map((i) => i.getAttribute('src')),
    };
  },

  // Over a slow line: what the server held when asked is answered only later.
  async switchAfterUndo() {
    const w = page();
    w.ctx.MM.api.patch = (url, body) => { w.known[1].may_ask = body.allowed; return Promise.resolve({}); };
    w.ctx.MM.api.put = (url, body) => { w.shown.weekly = body.on; return Promise.resolve({}); };
    await w.open('settings/users/2');
    let back = null;
    w.ctx.MM.parts.say = (text, o) => { if (o && o.undo) back = o.undo; };
    await w.press(w.button('asks'));
    const get = w.ctx.MM.api.get;
    let arrive = () => {};
    w.ctx.MM.api.get = (url) => {
      const held = get(url);
      return /\/page$/.test(url) ? new Promise((resolve) => { arrive = () => resolve(held); }) : held;
    };
    back();
    await w.advance(1000);
    await w.press(w.button('weekly'));
    arrive();
    await w.advance(1000);
    return w.button('weekly').getAttribute('aria-checked');
  },

  // Switched off and on before the first answer, the first save, or both, turned down.
  async refusedSwitch({ key, both = false }) {
    const w = page();
    const writes = [];
    ['patch', 'put'].forEach((verb) => {
      w.ctx.MM.api[verb] = (url, body) => {
        writes.push(body);
        if (writes.length === 1 || both) return Promise.reject(new w.ctx.MM.api.APIError('invalid', 'No.', 422));
        return Promise.resolve({});
      };
    });
    await w.open('settings/users/2');
    let back = null;
    w.ctx.MM.parts.say = (text, o) => { if (o && o.undo) back = o.undo; };
    w.click(w.button(key));
    w.click(w.button(key));
    await w.advance(1000);
    return { writes: writes.length, undo: !!back, shows: w.button(key).getAttribute('aria-checked') };
  },

  async toggle({ key, undo = false, away = false, twice = false, answer }) {
    const answers = answer ? { [answer.at]: answer.said } : {};
    const w = page({ answers });
    // the server keeps what it is sent, as the next read of the person says
    const [patch, send] = [w.ctx.MM.api.patch, w.ctx.MM.api.put];
    w.ctx.MM.api.patch = (url, body) => patch(url, body).then((said) => { if (url.endsWith('/asking')) w.known[1].may_ask = body.allowed; return said; });
    w.ctx.MM.api.put = (url, body) => send(url, body).then((said) => { if (url.endsWith('/weekly')) w.shown.weekly = body.on; return said; });
    await w.open('settings/users/2');
    let back = null;
    w.ctx.MM.parts.say = (text, o) => {
      (o && o.error ? w.errors : w.said).push(text);
      if (o && o.undo && !(twice && back)) back = o.undo;
    };
    await w.press(w.button(key));
    if (twice) await w.press(w.button(key));
    const after = w.button(key).getAttribute('aria-checked');
    if (away) {
      await w.open('settings/users');
      await w.open('settings/users/2');
    }
    if (undo && back) { back(); await w.advance(1000); }
    return { words: w.one().textContent, writes: w.writes(), after, end: w.button(key).getAttribute('aria-checked'), said: w.said, errors: w.errors, asked: w.asked.length, reauths: w.reauths };
  },

  async act({ key, yes = true, person, answers, role }) {
    const w = page({ person, answers, yes });
    await w.open('settings/users/2');
    if (role) {
      const select = w.button('role');
      select.value = role;
      w.fire(select, 'change');
      await w.advance(1000);
    } else await w.press(w.button(key));
    const sheet = w.sheets[0];
    if (sheet && key === 'reset') await w.press(sheet.el.appendChild(build(w.doc, ['button', { 'data-no': '' }, 'Copy'])));
    return {
      writes: w.writes(), asked: w.asked, said: w.said, errors: w.errors, went: w.went, reauths: w.reauths,
      sheet: sheet ? { title: sheet.options.title, words: sheet.el.textContent, open: sheet.open } : null,
      copied: w.copied || '',
      role: w.button('role') ? w.button('role').value : null,
    };
  },

  async email({ address, answer }) {
    const w = page({ person: { email: null, weekly: null }, answers: answer ? { 'PATCH /api/users/2/email': answer } : {} });
    await w.open('settings/users/2');
    await w.press(w.button('weekly'));
    const sheet = w.sheets[0];
    const input = sheet.el.querySelector('input');
    input.value = address;
    sheet.submit();
    await w.advance(1000);
    return { writes: w.writes(), open: sheet.open, why: sheet.el.querySelector('#pp-why-email').textContent };
  },

  async gone() {
    const w = page({ users: [USERS[0]] });
    await w.open('settings/users/2');
    return { words: w.one().textContent };
  },

  async own() {
    const w = page({ person: { username: 'amy' }, users: [{ ...USERS[0], id: 2 }] });
    await w.open('settings/users/2');
    return { went: w.went };
  },
};

run(scenarios);
