// Runs panel/services.js with the real MM.save against a made-up server.
// Usage: node panel_services_harness.js <scenario> [json]
'use strict';
const { world, run, clone } = require('./panel_shared_world.js');

const STORED = {
  plex_url: 'http://plex:32400', plex_token: 'x', omdb_api_key: 'x',
  mail_provider: 'mailgun', mailgun_domain: 'mg.example.com', mailgun_api_key: 'x',
};
const KEYS = ['plex_url', 'plex_token', 'omdb_api_key', 'tmdb_read_token', 'mail_provider', 'smtp_host', 'smtp_password', 'smtp_from_address'];
const ANSWERS = {
  ok: null,
  refused: { fail: 200, error: 'auth_failed', message: 'The service rejected the credentials.' },
  down: { fail: 200, error: 'connection_refused', message: 'Couldn’t reach the service.' },
  limited: { fail: 429, error: 'too_many_requests', message: 'Too many tests.' },
  silent: { silent: true },
};

/* *how.now* names the answer the services give; a scenario changes it as it goes. */
function page({ stored = STORED, how = {} } = {}) {
  how.now = how.now || 'ok';
  const w = world({
    stored,
    routes: (method, url) => {
      if (url === '/api/settings' && method === 'GET') return how.unread ? ANSWERS.silent : null;
      return url.startsWith('/api/settings/test/') ? ANSWERS[how.now] : null;
    },
    scripts: ['panel/controls.js', 'panel/save.js', 'panel/services.js'],
  });
  w.how = how;
  w.services = w.ctx.MM.panel.services;
  w.ctx.MM.save.keys('test', KEYS);
  w.tests = () => w.sent('POST', '/api/settings/test/').map((r) => r.slice(1));
  w.ask = async (service, o) => {
    let answer;
    w.services.test(service, o).then((a) => { answer = a; });
    await w.advance();
    return answer;
  };
  return w;
}

const said = (input) => (input.parentNode.querySelector('.st-said') || {}).textContent || '';

const scenarios = {
  async typed({ how, confirms }) {
    const w = page({ how: { now: how } });
    w.confirms = confirms !== false;
    await w.ask('plex', { auto: true });
    const before = w.services.state('plex');
    w.requests.length = 0;
    const answer = await w.ask('plex', { typed: { plex_url: 'http://10.0.0.9:32400', plex_token: '  ' } });
    return { before, answer, after: w.services.state('plex'), tests: w.tests(), asked: w.reauths };
  },

  async saved({ how }) {
    const w = page({ how: { now: how } });
    const answer = await w.ask('plex');
    return { answer, state: w.services.state('plex'), tests: w.tests(), events: w.events };
  },

  // The settings themselves cannot be read, and later can.
  async unread() {
    const w = page({ how: { unread: true } });
    const out = {
      pressed: await w.ask('plex', { button: {} }),
      typed: await w.ask('plex', { button: {}, typed: { plex_url: 'http://10.0.0.9:32400' } }),
    };
    out.waiting = w.waited.filter((word) => !('said' in word)).length;
    out.state = w.services.state('plex');
    w.services.save('omdb', 'omdb_api_key', { title: 'New OMDb API key' });
    const sheet = w.sheets[0];
    sheet.input.value = 'new-key';
    sheet.submit();
    await w.advance();
    out.dialog = { open: sheet.open, readOnly: !!sheet.input.readOnly, said: sheet.el.querySelector('.st-said').textContent };
    out.own = await w.ask('plex', { auto: true });
    out.tests = w.tests().length;
    w.how.unread = false;
    await w.advance(60000);
    out.later = { state: w.services.state('plex').tone, tests: w.tests() };
    return out;
  },

  async unset() {
    const w = page();
    await w.ask('tmdb', { auto: true });
    return { state: w.services.state('tmdb'), tests: w.tests(), mail: ['mailgun', 'smtp'].map((p) => w.services.state(p)) };
  },

  // The page's own check, a clock that runs, and the minute of each request.
  async failing({ answers, minutes }) {
    const w = page();
    const at = [];
    let n = 0;
    const next = () => { w.how.now = answers[Math.min(n, answers.length - 1)]; n += 1; };
    next();
    await w.ask('plex', { auto: true });
    at.push(0);
    for (let minute = 1; minute <= minutes; minute++) {
      const had = w.tests().length;
      next();
      await w.advance(60000);
      if (w.tests().length > had) at.push(minute);
      else n -= 1;
    }
    return { at, state: w.services.state('plex'), urls: [...new Set(w.tests().map((r) => r[0]))] };
  },

  async closed() {
    const w = page({ how: { now: 'down' } });
    await w.ask('plex', { auto: true });
    w.doc.documentElement.classList.remove('has-you');
    await w.advance(3600000);
    const shut = w.tests().length;
    w.doc.documentElement.classList.add('has-you');
    w.emit('mm:you-shown');
    await w.advance();
    return { shut, shown: w.tests().length };
  },

  async afterSave() {
    const w = page({ how: { now: 'down' } });
    await w.ask('plex', { auto: true });
    await w.ask('omdb', { auto: true });
    w.requests.length = 0;
    w.how.now = 'ok';
    w.ctx.MM.save.put({ plex_url: 'http://10.0.0.9:32400' });
    await w.advance(1000);
    return { tests: w.tests(), plex: w.services.state('plex').tone, omdb: w.services.state('omdb').tone };
  },

  // A check of the old settings that answers after a newer one is not believed.
  async late() {
    let first = true;
    const w = world({
      stored: STORED,
      routes: (method, url) => {
        if (!url.startsWith('/api/settings/test/')) return null;
        if (!first) return null;
        first = false;
        return { hang: true, then: { ok: true } };
      },
      scripts: ['panel/save.js', 'panel/services.js'],
    });
    const services = w.ctx.MM.panel.services;
    services.test('plex');
    await w.advance();
    const release = w.release;
    w.ctx.MM.api.post = () => Promise.reject(Object.assign(new Error('x'), { status: 200, error: 'connection_refused' }));
    services.test('plex');
    await w.advance();
    release();
    await w.advance();
    return { tone: services.state('plex').tone };
  },

  async save({ how, confirms }) {
    const w = page({ how: { now: how } });
    w.confirms = confirms !== false;
    const box = w.build(['div', {}, ['input', { type: 'password' }]]);
    const input = box.querySelector('input');
    input.value = 'new-key';
    let result;
    w.services.save('omdb', { omdb_api_key: 'new-key' }, { input }).then((r) => { result = r; });
    await w.advance(1000);
    const after = { result, puts: w.sent('PUT', '/api/settings').map((r) => r[2]), said: said(input),
      marked: input.classList.contains('st-refused'), toasts: w.said };
    w.fire(input, 'input');
    return { ...after, edited: { said: said(input), marked: input.classList.contains('st-refused') } };
  },

  async dialog({ answers, giveUp }) {
    const w = page();
    let result;
    w.services.save('omdb', 'omdb_api_key', { title: 'New OMDb API key', text: 'Free, from omdbapi.com.' })
      .then((r) => { result = r; });
    const sheet = w.sheets[0];
    const eye = sheet.el.querySelector('.pwd-eye');
    w.click(eye);
    const shown = [sheet.input.getAttribute('type'), eye.getAttribute('aria-label')];
    w.click(eye);
    const steps = [];
    for (const how of answers) {
      w.how.now = how === 'empty' ? 'ok' : how;
      sheet.input.value = how === 'empty' ? '' : 'new-key';
      sheet.submit();
      if (giveUp) sheet.close();
      await w.advance(1000);
      steps.push({ open: sheet.open, said: sheet.el.querySelector('.st-said').textContent, puts: w.sent('PUT', '/api/settings').length, tests: w.tests().length });
    }
    if (sheet.open) sheet.close();
    await w.advance();
    return { steps, result, options: { title: sheet.options.title, ok: sheet.options.ok }, type: sheet.input.getAttribute('type'), shown };
  },

  // A key checked and saved by another route.
  async route({ fail }) {
    const w = page();
    const sent = [];
    const target = {
      name: 'Harbour Index',
      send: (value) => {
        sent.push(value);
        return fail ? Promise.reject(Object.assign(new Error('x'), { status: 200, error: 'auth_failed' })) : Promise.resolve({ ok: true });
      },
    };
    let result;
    w.services.save(target, 'api_key', { title: 'New API key' }).then((r) => { result = r; });
    const sheet = w.sheets[0];
    sheet.input.value = 'new-key';
    sheet.submit();
    await w.advance();
    return { sent, open: sheet.open, said: sheet.el.querySelector('.st-said').textContent, result: result || null };
  },

  // A pass that leaves something unchecked says so beside the card's Test, until the next answer.
  async note() {
    let answer = { ok: true, message: 'Sending shows only when the first email goes out.' };
    const w = world({
      stored: STORED,
      routes: (method, url) => (url.startsWith('/api/settings/test/') ? answer : null),
      scripts: ['panel/save.js', 'panel/services.js'],
    });
    const root = w.build(['div', { class: 'intg-card' }, ['div', { class: 'intg-card-bd' }, ['div', { class: 'setg-fold-inner' },
      ['div', { class: 'intg-acts' }, ['button', { 'data-test-service': '' }, 'Test']]]]]);
    w.ctx.MM.services = w.ctx.MM.panel.services;
    w.ctx.MM.services.card(root, { service: 'email' });
    await w.advance();
    const note = () => {
      const line = root.querySelector('.intg-said');
      const at = line && line.parentNode.children.indexOf(line);
      return line && !line.hidden ? [line.textContent, line.parentNode.children[at - 1].getAttribute('class')] : null;
    };
    const checked = note();
    answer = { fail: 200, error: 'auth_failed', message: 'The service rejected the credentials.' };
    w.click(root.querySelector('[data-test-service]'));
    await w.advance();
    return { checked, refused: note() };
  },

  async card({ how }) {
    const w = page({ stored: { ...STORED, smtp_host: '', smtp_from_address: '' } });
    const radio = (p, name) => ['button', { class: 'ai2-prov', 'data-prov': p, 'data-name': name }, ['span', { class: 'ai2-prov-st' }]];
    const root = w.build(['div', { class: 'intg-card is-collapsed' },
      ['div', { 'data-intg-toggle': '' }, ['button', { class: 'intg-fold' }, 'Email'],
        ['span', { class: 'conn', 'data-conn': '' }, ['span', { class: 'conn-dot' }], ['span', { 'data-conn-label': '' }]]],
      ['div', { class: 'intg-card-bd', hidden: '' }, ['div', { class: 'setg-fold-inner' },
        radio('mailgun', 'Mailgun'), radio('smtp', 'SMTP'), ['input', { id: 'smtp_host' }],
        ['button', { 'data-test-service': '' }, 'Test']]]]);
    let chosen = 'mailgun';
    const typed = {};
    w.services.card(root, {
      service: 'email',
      typed: () => typed,
      providers: { chosen: () => chosen, choose: (value) => { chosen = value; } },
    });
    await w.advance();
    const body = root.querySelector('.intg-card-bd');
    const seen = () => ({
      conn: root.querySelector('[data-conn]').className,
      word: root.querySelector('[data-conn-label]').textContent,
      why: (root.querySelector('.intg-why') || {}).hidden === false ? root.querySelector('.intg-why').textContent : '',
      radios: root.querySelectorAll('.ai2-prov').map((r) => r.getAttribute('aria-label') + (r.getAttribute('aria-checked') === 'true' ? ' *' : '')),
    });
    const out = { open: [], changes: root.querySelector('[data-test-service]').hasAttribute('data-changes') };
    w.click(root.querySelector('.intg-fold'));
    out.open.push(!body.hidden);
    w.click(root.querySelector('[data-conn]'));
    out.open.push(!body.hidden);
    w.click(root.querySelector('[data-intg-toggle]'));
    out.open.push(!body.hidden);
    out.before = seen();
    w.click(root.querySelectorAll('.ai2-prov')[1]);
    out.chosen = seen();
    Object.assign(typed, { mail_provider: 'smtp', smtp_host: 'mail.example.com' });
    out.own = clone(w.tests());
    w.requests.length = 0;
    w.how.now = how;
    w.click(root.querySelector('[data-test-service]'));
    await w.advance();
    out.tested = seen();
    out.posts = clone(w.tests());
    w.fire(root.querySelector('#smtp_host'), 'input');
    out.edited = seen();
    return out;
  },
};

run(scenarios);
