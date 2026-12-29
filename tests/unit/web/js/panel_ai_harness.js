// Runs panel/ai.js and ai_options.js, with the real MM.save, controls and services, over the
// pane's own markup, which comes as JSON on the command line.
// Usage: node panel_ai_harness.js <scenario> <json>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { world, run } = require('./panel_shared_world.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const OVERVIEW = {
  you: 'amy',
  picks: [
    { title: 'Monsoon Hotel', reason: 'Because you finished Low Tide', poster: '/api/watch/img/tmdb/w342/a.jpg' },
    { title: 'Moth Season', reason: 'Slow and strange', poster: null },
  ],
  spent: 3.1, usage: { openai: { calls: 412, cost_usd: 3.1 } }, warn_at: 0.8, resumes: '1 January',
  refused: { openai: false, anthropic: false }, search_follows_picks: false,
  people: 1, active_people: 1, picks_people: 1,
};
const STORED = { openai_api_key: 'x', ai_provider: 'openai', ai_monthly_budget: 10 };

async function page({ markup, stored = STORED, overview = {}, test = null, confirms = true }) {
  const w = world({
    stored,
    routes: (method, url) => {
      if (url === '/api/panel/ai') return { ...OVERVIEW, ...overview };
      if (url.startsWith('/api/settings/test/')) return w.test;
      return null;
    },
    scripts: [],
  });
  w.confirms = confirms;
  w.test = test;
  w.menus = [];
  w.ctx.MM.parts.menu = (at, items, now, then) => w.menus.push({ at, items, now, then });
  w.ctx.MM.parts.note = (o) => {
    const node = w.doc.createElement('div');
    node.textContent = [o.title, o.text || '', o.action ? o.action.label : ''].join('|');
    node.action = o.action;
    return node;
  };
  w.build(markup);
  ['panel/save.js', 'panel/controls.js', 'panel/services.js', 'panel/ai_options.js', 'panel/ai.js']
    .forEach((file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), w.ctx));
  w.$ = (id) => w.doc.getElementById(id);
  w.q = (selector) => w.doc.querySelector(selector);
  w.emit('mm:you-shown', { group: 'ai' });
  await w.advance();
  w.slot = (name) => w.q('[data-slot="' + name + '"]');
  w.puts = () => w.sent('PUT', '/api/settings').map((r) => r[2]);
  w.press = async (node, ms = 1000) => { w.click(node); await w.advance(ms); };
  w.pick = async (button, value) => {
    w.click(button);
    const menu = w.menus[w.menus.length - 1];
    menu.then(value);
    await w.advance(1000);
  };
  w.choose = async (select, value) => { select.value = value; w.fire(select, 'change'); await w.advance(1000); };
  w.selects = (job) => w.slot(job).querySelectorAll('select');
  return w;
}

const text = (w, id) => w.$(id).textContent;
const top = (w) => ({
  title: text(w, 'pai-k'), dimmed: w.$('pai-three').classList.contains('is-off'),
  picks: w.$('pai-three').querySelectorAll('b').map((b) => b.textContent),
  spent: text(w, 'pai-spent'), of: text(w, 'pai-of'), bar: w.$('pai-bar').style.width, calls: text(w, 'pai-calls'),
});
const costs = (w) => ({ picks: text(w, 'pai-est1'), search: text(w, 'pai-est2'), limit: text(w, 'pai-est') });
const note = (w) => text(w, 'pai-wrong');

const scenarios = {
  async drawn(a) {
    const w = await page(a);
    const value = (job) => w.selects(job).map((s) => s.value);
    return {
      top: top(w), costs: costs(w), note: note(w), prov: text(w, 'pai-prov-name'), keysay: text(w, 'pai-keysay'),
      gets: text(w, 'pai-gets-name'), picksModel: value('picks'), searchModel: value('search'),
      numbers: Object.fromEntries(['ai_questions_per_day', 'ai_picks_per_person', 'ai_people_per_scan', 'ai_history_titles',
        'ai_refresh_every_days', 'ai_refreshes_per_day', 'ai_everyone_per_day', 'ai_answer_titles', 'ai_phrases', 'ai_monthly_budget']
        .map((key) => [key, Number(w.slot(key).querySelector('input').value)])),
      every: w.slot('ai_picks_every_days').querySelectorAll('button')
        .filter((b) => b.getAttribute('aria-checked') === 'true').map((b) => b.textContent),
      testHidden: w.$('pai-test').hidden, keyButton: text(w, 'pai-key'),
      unmarked: w.q('#pai').querySelectorAll('button, input, select')
        .filter((n) => !n.hasAttribute('data-changes')).map((n) => n.getAttribute('id') || n.getAttribute('class')),
      marked: w.q('#pai').querySelectorAll('[data-changes]').length,
    };
  },

  // The provider's menu, one entry picked, and what a dialog for its key then does.
  async provider(a) {
    const w = await page(a);
    await w.pick(w.$('pai-prov'), 'anthropic');
    const sheet = w.sheets[w.sheets.length - 1];
    const menu = w.menus[w.menus.length - 1].items.map((i) => [i.label, i.sub]);
    let asked = null;
    if (sheet) {
      asked = { title: sheet.options.title, text: sheet.options.text };
      sheet.input.value = 'sk-ant-new';
      sheet.submit();
      await w.advance(1000);
    }
    return { menu, asked, puts: w.puts(), tried: w.sent('POST', '/api/settings/test/anthropic').map((r) => r[2]).filter(Boolean),
      reauths: w.reauths, prov: text(w, 'pai-prov-name'), said: w.said };
  },

  async models(a) {
    const w = await page(a);
    const [model, effort] = w.selects('picks');
    await w.choose(model, 'gpt-6-luna');
    await w.choose(effort, 'high');
    const [search] = w.selects('search');
    await w.choose(search, 'gpt-6-luna');
    return { puts: w.puts(), said: w.said, picks: w.selects('picks').map((s) => s.value) };
  },

  async numbers(a) {
    const w = await page(a);
    const more = (name) => w.slot(name).querySelectorAll('button')[1];
    await w.press(more('ai_questions_per_day'));
    await w.press(more('ai_picks_per_person'));
    const reset = w.q('[data-label="ai_picks_per_person"]').querySelector('button');
    const shown = !reset.hidden;
    await w.press(reset);
    const toggle = w.slot('suggestions_enabled').querySelector('button');
    await w.press(toggle);
    const every = w.slot('ai_picks_every_days').querySelectorAll('button')[2];
    await w.press(every);
    const budget = w.slot('ai_monthly_budget').querySelector('input');
    budget.value = '35';
    w.fire(budget, 'change');
    await w.advance(1000);
    return { puts: w.puts(), shown, hidden: reset.hidden, said: w.said, top: top(w), costs: costs(w) };
  },

  async estimate(a) {
    const w = await page(a);
    return costs(w);
  },

  async key({ yes = true, ...a }) {
    const w = await page(a);
    w.answerYes = yes;
    await w.pick(w.$('pai-key'), 'no');
    return { asked: w.asked, puts: w.puts(), said: w.said, keysay: text(w, 'pai-keysay'), note: note(w) };
  },

  // The key row's menu, and one press in it.
  async other({ press, yes = true, fails = false, ...a }) {
    const w = await page(a);
    w.answerYes = yes;
    w.test = fails ? { fail: 200, error: 'auth_failed', message: 'The service rejected the credentials.' } : null;
    const asked = () => w.sent('POST', '/api/settings/test/').map((r) => r[1]);
    const before = asked().length;
    const button = w.$('pai-key');
    await w.press(button);
    const menu = w.menus[w.menus.length - 1];
    const items = menu ? menu.items.map((i) => i.label) : null;
    if (press) {
      menu.then(press);
      await w.advance(1000);
    }
    return {
      items, tested: asked().slice(before), asked: w.asked, puts: w.puts(), said: w.said, errors: w.errors,
      prov: text(w, 'pai-prov-name'), key: button.textContent, chevron: !button.querySelector('.ico').hasAttribute('hidden'),
    };
  },

  async typing(a) {
    const w = await page(a);
    const budget = w.slot('ai_monthly_budget').querySelector('input');
    budget.focus();
    budget.value = '3';
    w.emit('mm:you-shown', { group: 'ai', again: true });
    await w.advance(1000);
    return { value: budget.value, puts: w.puts() };
  },


  async note(a) {
    const w = await page(a);
    return note(w);
  },

  // The line before and after the provider answers *then* to a press of *press*: the line's own
  // button, the Test beside the key, or a new key typed into the dialog.
  async again({ press, then, ...a }) {
    const w = await page(a);
    const before = note(w);
    const asked = w.sent('POST', '/api/settings/test/').length;
    w.test = then;
    if (press === 'line') {
      const { action } = w.$('pai-wrong').firstChild;
      action.onPress(w.$('pai-test'));
      await w.advance(1000);
    } else if (press === 'test') await w.press(w.$('pai-test'));
    else {
      await w.pick(w.$('pai-key'), 'new');
      const sheet = w.sheets[w.sheets.length - 1];
      sheet.input.value = 'sk-new';
      sheet.submit();
      await w.advance(1000);
    }
    return { before, after: note(w), asked: w.sent('POST', '/api/settings/test/').length - asked };
  },
};

run(scenarios);
