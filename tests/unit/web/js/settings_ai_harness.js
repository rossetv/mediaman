// Runs settings/ai.js over the AI section as the server renders it (given on stdin as
// [tag, attrs, ...children] arrays) against the fake DOM, and prints one scenario's outcome
// as JSON. Usage: node settings_ai_harness.js <scenario> < section.json
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, click, fire } = require('./fake_dom');

const DIR = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/settings');

// *given* puts other head counts on the section's #aio, and other saved numbers in its fields.
function load(spec, given = {}) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, spec));
  const saveBtn = doc.body.appendChild(build(doc, ['button', { id: 'btn-save' }, 'Save']));
  // As the page gives it: an input's value is what was saved until it is typed over.
  doc.body.querySelectorAll('[hidden]').forEach((el) => { el.hidden = true; });
  doc.body.querySelectorAll('input').forEach((el) => {
    // A saved secret is read as '****', as settings/toggles.js has its field.
    el.value = el.closest('.inp-secret.is-saved') ? '****' : el.getAttribute('value') || '';
    el.defaultValue = el.value;
  });
  Object.entries(given.counts || {}).forEach(([name, n]) => doc.getElementById('aio').setAttribute('data-' + name, String(n)));
  Object.entries(given.values || {}).forEach(([id, n]) => { doc.getElementById(id).value = n; });
  const saved = {};
  doc.body.querySelectorAll('input[id]').forEach((el) => { saved[el.id] = el.value; });
  const savebar = {
    dirty: 0,
    saves: [],
    savedValue: (id) => saved[id],
    isEdited: (el) => el.value !== saved[el.id],
    markDirty() { this.dirty += 1; },
    // As the bar's Save does, it stays off while the server is asked.
    save(fromKeyboard) { this.saves.push(fromKeyboard); saveBtn.disabled = true; },
  };
  const ctx = {
    document: doc, console, JSON,
    setTimeout: () => 0, clearTimeout: () => {},
    matchMedia: () => ({ matches: true }),
    MutationObserver: class { observe() {} disconnect() {} },
    MM: { settings: { savebar } },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  ['providers.js', 'ai.js'].forEach((f) => vm.runInContext(fs.readFileSync(path.join(DIR, f), 'utf8'), ctx));
  ctx.MM.settings.ai.init();
  const $ = (id) => doc.getElementById(id);
  const type = (id, value) => { $(id).value = value; fire(doc, $(id), 'input'); };
  const key = (p) => {
    const box = doc.querySelector('[data-key-of="' + p + '"]');
    const btn = box.querySelector('[data-ai-key-btn]');
    return {
      shown: !box.hidden,
      button: btn.textContent,
      off: btn.getAttribute('aria-disabled') === 'true',
      note: box.querySelector('.ai2-note').textContent,
      noteRole: box.querySelector('.ai2-note').getAttribute('role'),
    };
  };
  const rows = () => {
    const out = {};
    doc.querySelectorAll('.ai2-row[data-job]').forEach((r) => {
      out[r.getAttribute('data-job')] = [r.querySelector('[data-v]').textContent, r.querySelector('[data-m]').textContent];
    });
    return out;
  };
  const provider = (p) => doc.querySelector('.ai2-prov[data-prov="' + p + '"]');
  return { doc, $, type, key, rows, provider, savebar, saved, ctx, ai: ctx.MM.settings.ai };
}

const scenarios = {
  // The picks' row with AI recommendations switched off and on again, as toggles.js flips it.
  switched(spec) {
    const p = load(spec);
    const press = (value) => {
      p.$('suggestions_enabled').value = value;
      click(p.doc, p.doc.querySelector('[data-target="suggestions_enabled"]'));
      return p.rows().picks;
    };
    return { off: press('false'), on: press('true') };
  },
  // The estimate with the numbers of the AI features card beside the card, as typed one after another.
  estimate(spec) {
    const before = load(spec).rows();
    const p = load(spec, { counts: { people: 3, 'picks-people': 3, 'active-people': 3 } });
    p.type('ai_picks_per_person', '20');
    p.type('ai_history_titles', '100');
    p.type('ai_questions_per_day', '0');
    const more = p.rows();
    p.type('ai_refreshes_per_day', '0');
    const noAsking = p.rows().picks[1];
    p.type('ai_picks_every_days', '7');
    const weekly = p.rows().picks[1];
    p.type('ai_questions_per_day', '20');
    p.type('ai_phrases', '0');
    p.type('ai_answer_titles', '30');
    return { before, more, noAsking, weekly, search: p.rows().search[1], estimate: p.ai.estimate() };
  },
  // The estimate of a month at the most of each number, for many people, beside the same at the old most.
  most(spec) {
    const p = load(spec, {
      counts: { people: 60, 'picks-people': 60, 'active-people': 60 },
      values: {
        ai_picks_per_person: '20', ai_people_per_scan: '25', ai_refreshes_per_day: '30',
        ai_answer_titles: '30', ai_phrases: '10',
      },
    });
    const before = p.ai.estimate();
    p.type('ai_picks_per_person', '40');
    const picks = p.ai.estimate();
    [['ai_people_per_scan', '50'], ['ai_refreshes_per_day', '50'], ['ai_answer_titles', '60'],
      ['ai_phrases', '12']].forEach(([id, n]) => p.type(id, n));
    return { before, picks, most: p.ai.estimate() };
  },
  // Three people can sign in, of whom picks are made for three, then one.
  people(spec) {
    const p = load(spec, { counts: { people: 3, 'picks-people': 3 } });
    const all = p.ai.estimate();
    p.$('aio').setAttribute('data-picks-people', '1');
    return { all, one: p.ai.estimate() };
  },
  // Three people can sign in, all active, then one, then none: search as usual is for them alone.
  active(spec) {
    const p = load(spec, { counts: { people: 3, 'active-people': 3 } });
    const all = p.ai.estimate();
    p.$('aio').setAttribute('data-active-people', '1');
    const one = p.ai.estimate();
    p.$('aio').setAttribute('data-active-people', '0');
    p.type('ai_questions_per_day', p.$('ai_questions_per_day').value);
    return { all, one, none: p.ai.estimate(), row: p.rows().search[1] };
  },
  // OpenAI answers with its saved key; Claude is chosen with none, then given one, then not.
  switching(spec) {
    const p = load(spec);
    const first = { provider: p.$('ai_provider').value, openai: p.key('openai'), rows: p.rows() };
    click(p.doc, p.provider('anthropic'));
    const chosen = { provider: p.$('ai_provider').value, anthropic: p.key('anthropic'), openai: p.key('openai'), dirty: p.savebar.dirty, rows: p.rows() };
    p.type('anthropic_api_key', 'sk-ant-typed');
    const typed = { provider: p.$('ai_provider').value, anthropic: p.key('anthropic'), dirty: p.savebar.dirty };
    p.type('anthropic_api_key', '');
    const emptied = { provider: p.$('ai_provider').value, anthropic: p.key('anthropic') };
    click(p.doc, p.provider('openai'));
    return { first, chosen, typed, emptied, back: { provider: p.$('ai_provider').value, openai: p.key('openai') } };
  },
  // No key is saved for either.
  none(spec) {
    const p = load(spec);
    return { provider: p.$('ai_provider').value, openai: p.key('openai') };
  },
  // The check of the provider in use fails, then passes: the reason is said under its key.
  checked(spec) {
    const p = load(spec);
    p.ai.conn('err', 'OpenAI did not answer in time.');
    const failed = { note: p.key('openai').note, state: p.provider('openai').getAttribute('aria-label') };
    p.ai.conn('ok', 'Connected');
    return { failed, passed: p.key('openai').note };
  },
  // The first card as the check of the saved key answers.
  now(spec) {
    const p = load(spec);
    const read = () => ['lead', 'title'].map((n) => p.doc.querySelector('[data-now="' + n + '"]').textContent);
    const waiting = read();
    p.ai.conn('ok', 'Connected');
    const ok = read();
    p.ai.conn('err', 'OpenAI did not answer in time.');
    const down = read();
    p.ai.conn('refused', 'Key refused');
    const say = p.doc.querySelector('[data-now="say"]');
    const to = say.querySelector('a');
    return { waiting, ok, down, refused: read(), why: say.textContent, to: to && (to.href || to.getAttribute('href')) };
  },
  // The month's spending redrawn after other limits are saved; integrations.js writes the budget.
  limit(spec) {
    const p = load(spec);
    const box = p.doc.querySelector('.ai-spent');
    const save = (limit, budget) => {
      p.saved.ai_monthly_budget = limit;
      p.$('setg-ai-need').setAttribute('data-budget', budget);
      p.ai.saved(['ai_monthly_budget']);
      const bar = box.querySelector('.ai2-budget-bar');
      return {
        line: box.querySelector('p').textContent, hidden: !!box.hidden, classes: box.className,
        bar: bar.hidden ? null : [bar.getAttribute('aria-valuenow'), bar.querySelector('i').style.width],
        lead: p.doc.querySelector('[data-now="lead"]').textContent,
      };
    };
    p.ai.conn('ok', 'Connected');
    return { under: save('10', 'over'), above: save('200', ''), none: save('0', '') };
  },
  // The first card once the key passes, with the picks and search both off.
  off(spec) {
    const p = load(['div', {}, spec,
      ['input', { id: 'suggestions_enabled', value: 'false' }],
      ['input', { id: 'ai_questions_per_day', value: '0' }]]);
    p.ai.conn('ok', 'Connected');
    return ['lead', 'say'].map((n) => p.doc.querySelector('[data-now="' + n + '"]').textContent);
  },
  // A link to Spending, as integrations.js writes it, takes the person to the limit.
  linked(spec) {
    const p = load(spec);
    const a = p.doc.querySelector('[data-now="say"]').appendChild(build(p.doc, ['a', { href: '#ai-spending' }, 'Spending']));
    let prevented = false;
    click(p.doc, a, { button: 0, preventDefault() { prevented = true; this.defaultPrevented = true; } });
    return { spending: p.doc.activeElement.id, prevented };
  },
  // The page loaded at the provider's old address, then a link to it pressed elsewhere on the page:
  // settings/sections.js takes the person to the provider chosen.
  provider(spec) {
    const run = (loadedAt, press) => {
      const p = load(['div', { class: 'setg-pg', 'data-stx': '' },
        ['div', { class: 'stx__body' }, ['section', { class: 'stx-sec', 'data-sec': 'ai' }, spec]]]);
      const scrolled = [];
      p.doc.querySelector('.stx__body').scrollTo = () => scrolled.push(true);
      const ctx = p.ctx;
      ctx.location = { search: '?you=settings/ai' };
      ctx.performance = { getEntriesByType: () => [{ name: loadedAt }] };
      ctx.MM.dom = { placed() {} };
      vm.runInContext(fs.readFileSync(path.join(DIR, 'sections.js'), 'utf8'), ctx);
      ctx.MM.settings.sections.init();
      if (press) {
        click(p.doc, p.doc.body.appendChild(build(p.doc, ['a', { href: press }, 'AI'])));
        p.doc.listeners['mm:you-shown'].forEach((fn) => fn({ detail: { group: 'settings', view: 'settings/ai' } }));
      }
      return [p.doc.activeElement && p.doc.activeElement.getAttribute('data-prov'), scrolled.length];
    };
    const again = () => {
      const p = load(['div', { class: 'setg-pg', 'data-stx': '' },
        ['div', { class: 'stx__body' }, ['section', { class: 'stx-sec', 'data-sec': 'ai' }, spec]]]);
      const scrolled = [];
      p.doc.querySelector('.stx__body').scrollTo = () => scrolled.push(true);
      p.ctx.location = { search: '?you=settings/ai' };
      p.ctx.performance = { getEntriesByType: () => [{ name: 'http://host/' }] };
      p.ctx.MM.dom = { placed() {} };
      vm.runInContext(fs.readFileSync(path.join(DIR, 'sections.js'), 'utf8'), p.ctx);
      p.ctx.MM.settings.sections.init();
      click(p.doc, p.$('setg-ai').appendChild(build(p.doc, ['a', { href: '#intg-ai' }, 'Provider'])));
      const pressed = scrolled.length;
      ['settings', 'settings/ai'].forEach((view) => p.doc.listeners['mm:you-shown']
        .forEach((fn) => fn({ detail: { group: 'settings', view } })));
      return scrolled.length - pressed;
    };
    return {
      again: again(),
      plain: run('http://host/?you=settings/ai'),
      oldAddress: run('http://host/settings#intg-ai'),
      link: run('http://host/', '/settings#intg-ai'),
    };
  },
  // The saved key is pressed to be tested, and typing over it makes the button save instead.
  keyButton(spec) {
    const p = load(spec);
    p.type('openai_api_key', 'sk-new');
    const typed = p.key('openai');
    click(p.doc, p.doc.querySelector('[data-key-of="openai"] [data-ai-key-btn]'), { detail: 1 });
    return { typed, saving: p.key('openai'), saves: p.savebar.saves };
  },
  // The saved key is removed, as its field's Remove leaves it, put back by Undo, then removed and saved.
  removing(spec) {
    const p = load(spec);
    p.type('openai_api_key', '');
    const removing = p.key('openai');
    p.type('openai_api_key', '****');
    const undone = p.key('openai');
    p.type('openai_api_key', '');
    click(p.doc, p.doc.querySelector('[data-key-of="openai"] [data-ai-key-btn]'), { detail: 1 });
    return { removing, undone, saves: p.savebar.saves };
  },
};

const spec = JSON.parse(fs.readFileSync(0, 'utf8'));
console.log(JSON.stringify(scenarios[process.argv[2]](spec)));
