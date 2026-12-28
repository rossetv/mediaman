// Runs settings/integrations.js around the line by the AI switch against the fake DOM and
// prints the outcome of one scenario as JSON. Usage: node settings_ai_need_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build, click, settle } = require('./fake_dom');

const FILE = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/settings/integrations.js');

const NEEDS = ['p', {}, 'Needs an ', ['a', { href: '#intg-ai' }, 'OpenAI key'], '.'];
const REFUSED = ['p', {}, 'OpenAI refused the key. Check it under ', ['a', { href: '#intg-ai' }, 'Provider'], '.'];

// The page as served: *need* is what the server found the switch lacks ('', 'key' or 'refused').
async function load({ key = '', on = true, need = 'key', budget = '' } = {}) {
  const doc = makeDocument();
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  const add = (spec) => doc.body.appendChild(build(doc, spec));
  add(['input', { id: 'openai_api_key' }]).value = key;
  const sw = add(['span', { class: 'tog', role: 'switch', 'data-toggle': '', 'data-target': 'suggestions_enabled', 'aria-checked': String(on) }]);
  const input = add(['input', { id: 'suggestions_enabled' }]);
  input.value = String(on);
  // As toggles.js flips it, on its own element, before the click reaches the document.
  sw.addEventListener('click', () => {
    const now = sw.getAttribute('aria-checked') !== 'true';
    sw.setAttribute('aria-checked', String(now));
    input.value = String(now);
  });
  add(['div', { id: 'setg-ai-need', class: 'setg-row-sub ai-need' + (need ? ' is-open' : ''), 'data-need': need, 'data-budget': budget, 'data-spent': '100', 'data-resumes': '1 January' },
    ['div', {}, need === 'refused' ? REFUSED : need === 'budget' ? ['p', {}, 'This month’s AI spending is near its limit.'] : NEEDS]]);
  add(['input', { id: 'ai_monthly_budget' }]).value = '100';
  // AI's line in the section list, as served.
  const listed = add(['a', { class: 'stx-link', 'data-sec': 'ai' }, ['span', {
    class: 'stx-link__sub' + (budget ? ' is-warn' : ''), 'data-idle': 'Picks, search, spending',
  }, budget ? 'Monthly limit reached' : 'Picks, search, spending']]).querySelector('.stx-link__sub');
  const card = add(['div', { id: 'intg-ai', class: 'intg-card is-collapsed' },
    ['div', { class: 'intg-card-hd', 'data-intg-toggle': '' }, ['h3', {}, ['button', { id: 'ai-fold', class: 'intg-fold' }, 'AI']]]]);
  const p = { doc, sw, input, card };
  const ctx = {
    document: doc, console, Promise,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    setTimeout: () => 0, clearTimeout: () => {},
    matchMedia: () => ({ matches: false }),
    UIFeedback: { toast() {}, success() {}, error() {} },
    MM: { api: { poll: (fn) => fn,
      get: () => new Promise(() => {}),
      post: () => new Promise(() => {}),
      messageOf: (e, w) => w,
    } },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(FILE, 'utf8'), ctx);
  ctx.MM.settings.integrations.init();
  await settle();
  p.recheck = (keys, values) => ctx.MM.settings.integrations.recheck(keys, values);
  p.answered = (tone, label) => ctx.MM.settings.integrations.setConnStatus('ai', tone, label);
  p.look = () => {
    const line = doc.getElementById('setg-ai-need');
    return { open: line.classList.contains('is-open'), text: line.textContent.trim() };
  };
  p.listed = () => [listed.textContent, listed.classList.contains('is-warn')];
  return p;
}

const scenarios = {
  async budget() {
    const out = {};
    for (const budget of ['near', 'over']) {
      const p = await load({ key: '****', need: 'budget', budget });
      click(p.doc, p.sw);
      out[budget + 'Off'] = p.look();
      p.recheck(['scan_day'], { openai_api_key: '****', suggestions_enabled: 'false' });
      out[budget + 'Saved'] = p.look();
    }
    return out;
  },
  // The limit the page was drawn against raised and saved, then put back and saved.
  async raised() {
    const p = await load({ key: '****', need: 'budget', budget: 'over' });
    const save = (limit) => {
      p.recheck(['ai_monthly_budget'], { openai_api_key: '****', ai_monthly_budget: limit });
      return Object.assign(p.look(), { budget: p.doc.getElementById('setg-ai-need').getAttribute('data-budget'), listed: p.listed() });
    };
    return { raised: save('200'), back: save('100') };
  },
  // Limits saved on a page served with nothing warned: under, at and near what is spent.
  async lowered() {
    const p = await load({ key: '****', need: '' });
    const out = {};
    for (const limit of ['50', '100', '120', '126']) {
      p.recheck(['ai_monthly_budget'], { openai_api_key: '****', ai_monthly_budget: limit });
      out[limit] = [p.doc.getElementById('setg-ai-need').getAttribute('data-budget'), p.listed()[0]];
    }
    return out;
  },
  async flip() {
    const p = await load();
    click(p.doc, p.sw);
    const off = p.look();
    click(p.doc, p.sw);
    const on = p.look();
    p.doc.getElementById('openai_api_key').value = 'sk-typed';
    const keyed = p.look();
    // Discard puts the switch back as saved, then tells this script what is stored.
    p.sw.setAttribute('aria-checked', 'false');
    p.input.value = 'false';
    p.recheck([], { openai_api_key: '', suggestions_enabled: 'false' });
    return { off, on, keyed, discarded: p.look() };
  },
  async saved() {
    const p = await load();
    p.recheck(['openai_api_key'], { openai_api_key: 'sk-new', suggestions_enabled: 'true' });
    const out = { keySaved: p.look() };
    const r = await load({ key: '****', need: 'refused' });
    r.recheck(['scan_day'], { openai_api_key: '****', suggestions_enabled: 'true' });
    out.otherSave = r.look();
    r.recheck(['openai_api_key'], { openai_api_key: 'sk-new', suggestions_enabled: 'true' });
    out.newKey = r.look();
    r.recheck(['openai_api_key'], { openai_api_key: '', suggestions_enabled: 'true' });
    out.keyCleared = r.look();
    return out;
  },
  async tested() {
    // How the saved key's check answers, as the AI card's Test reports it.
    const at = async (tone, label) => {
      const p = await load({ key: '****', need: 'refused' });
      p.answered(tone, label);
      return p.look();
    };
    // The same refusal found on a page served with nothing wrong.
    const found = await load({ key: '****', need: '' });
    found.answered('refused', 'Key refused');
    return { passed: await at('ok', 'Connected'), failed: await at('refused', 'Key refused'), found: found.look() };
  },
};

scenarios[process.argv[2]]().then((out) => console.log(JSON.stringify(out)), (err) => { console.error(err.stack); process.exit(1); });
