// Runs settings/ai_options.js over the AI section as the server renders it (given on stdin as
// [tag, attrs, ...children] arrays) against the fake DOM, and prints one scenario's outcome as JSON.
// Usage: node settings_ai_options_harness.js <scenario> < section.json
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire } = require('./fake_dom');

const FILE = path.resolve(__dirname, '../../../../src/mediaman/web/static/js/settings/ai_options.js');

function load(spec, estimate, openAtLoad) {
  const doc = makeDocument();
  doc.body.appendChild(build(doc, spec));
  doc.body.querySelectorAll('[hidden]').forEach((el) => { el.hidden = true; });
  doc.body.querySelectorAll('[disabled]').forEach((el) => { el.disabled = true; });
  doc.body.querySelectorAll('input').forEach((el) => { el.value = el.getAttribute('value') || ''; });
  doc.body.querySelectorAll('select').forEach((el) => {
    const chosen = el.querySelector('option[selected]') || el.querySelector('option');
    el.value = chosen ? chosen.getAttribute('value') : '';
  });
  if (openAtLoad) doc.getElementById('aio-more').open = true;
  const edits = [];
  doc.addEventListener('input', (e) => edits.push(e.target.id));
  Node.prototype.dispatchEvent = function (e) { fire(doc, this, e.type); };
  // What is saved: the page as served, until a scenario says a save changed it.
  const saved = {};
  doc.body.querySelectorAll('input[id]').forEach((el) => { saved[el.id] = el.value; });
  const ctx = {
    document: doc, console, JSON,
    setTimeout: () => 0, clearTimeout: () => {},
    matchMedia: () => ({ matches: true }),
    Event: class { constructor(type) { this.type = type; } },
    MM: { settings: { ai: { estimate: () => estimate || null }, savebar: { savedValue: (id) => saved[id] } } },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(FILE, 'utf8'), ctx);
  ctx.MM.settings.aiOptions.init();
  const $ = (id) => doc.getElementById(id);
  const stepper = (id) => {
    const box = $(id).closest('.aio-step');
    const reset = doc.querySelector('[data-aio-reset="' + id + '"]');
    return {
      value: $(id).value,
      unit: $(id + '-unit').textContent,
      less: !!box.querySelector('[data-aio-by="-1"]').disabled,
      more: !!box.querySelector('[data-aio-by="1"]').disabled,
      reset: reset.hidden ? '' : reset.textContent,
    };
  };
  const press = (id, by) => click(doc, $(id).closest('.aio-step').querySelector('[data-aio-by="' + by + '"]'));
  const type = (id, value) => { $(id).value = value; fire(doc, $(id), 'input'); };
  const key = (id, k) => fire(doc, $(id), 'keydown', { key: k });
  const words = (id) => $(id).textContent.replace(/\s+/g, ' ').trim();
  return { doc, $, stepper, press, type, key, words, edits, ctx, saved };
}

const scenarios = {
  // The buttons step to the end of the range and stop there, and Reset brings the default back.
  steps(spec) {
    const p = load(spec);
    const first = p.stepper('ai_picks_per_person');
    for (let i = 0; i < 28; i++) p.press('ai_picks_per_person', 1);
    const top = p.stepper('ai_picks_per_person');
    click(p.doc, p.doc.querySelector('[data-aio-reset="ai_picks_per_person"]'));
    return { first, top, back: p.stepper('ai_picks_per_person'), edits: p.edits.length, focused: p.doc.activeElement.id };
  },
  // The history's Reset follows it too.
  history(spec) {
    const p = load(spec);
    p.press('ai_history_titles', 1);
    return p.stepper('ai_history_titles');
  },
  // A number typed past the most is held there at once; one under the least, or none, once it is left.
  typed(spec) {
    const p = load(spec);
    p.type('ai_answer_titles', '99');
    const high = p.stepper('ai_answer_titles');
    p.type('ai_answer_titles', '3');
    const typing = p.stepper('ai_answer_titles');
    fire(p.doc, p.$('ai_answer_titles'), 'change');
    const low = p.stepper('ai_answer_titles');
    p.type('ai_answer_titles', '');
    p.key('ai_answer_titles', 'Enter');
    return { high, typing, low, none: p.stepper('ai_answer_titles') };
  },
  // The search limits emptied, one saved as 0 since the page was served.
  emptied(spec) {
    const p = load(spec);
    p.saved.ai_questions_per_day = '0';
    for (const id of ['ai_questions_per_day', 'ai_everyone_per_day']) {
      p.type(id, '');
      p.key(id, 'Enter');
    }
    return { questions: p.$('ai_questions_per_day').value, everyone: p.$('ai_everyone_per_day').value };
  },
  // A step from an emptied search limit, by the button and by the key.
  emptiedStep(spec) {
    const p = load(spec);
    p.type('ai_questions_per_day', '');
    p.press('ai_questions_per_day', 1);
    p.type('ai_everyone_per_day', '');
    p.key('ai_everyone_per_day', 'ArrowDown');
    return { questions: p.$('ai_questions_per_day').value, everyone: p.$('ai_everyone_per_day').value };
  },
  keys(spec) {
    const p = load(spec);
    const out = {};
    [['Home'], ['PageUp'], ['ArrowUp'], ['End'], ['ArrowDown'], ['PageDown']].forEach(([k]) => {
      p.key('ai_people_per_scan', k);
      out[k] = p.$('ai_people_per_scan').value;
    });
    return out;
  },
  // The unit follows the number: one, many, and off at none.
  units(spec) {
    const p = load(spec);
    p.type('ai_people_per_scan', '1');
    p.type('ai_refreshes_per_day', '1');
    const one = [p.stepper('ai_people_per_scan').unit, p.stepper('ai_refreshes_per_day').unit];
    p.type('ai_refreshes_per_day', '0');
    p.type('ai_phrases', '0');
    return { one, off: [p.stepper('ai_refreshes_per_day').unit, p.stepper('ai_phrases').unit] };
  },
  // The cost line as drawn on load.
  cost(spec) {
    const words = (more) => load(spec, { picks: 1.2, search: 0.4, picksMost: 3, searchMost: 6, ...more }).words('aio-cost');
    return { cost: words({}) };
  },
  // AI recommendations switched off shuts the picks, not search; on again opens them.
  off(spec) {
    const p = load(spec, { picks: 1.2, search: 0.4, picksMost: 3, searchMost: 6 });
    const picks = p.$('aio-picks');
    const was = { shut: picks.classList.contains('is-shut'), cost: p.words('aio-cost') };
    const sw = p.doc.querySelector('[data-target="suggestions_enabled"]');
    p.$('suggestions_enabled').value = 'false';
    click(p.doc, sw);
    const off = { shut: picks.classList.contains('is-shut'), inert: picks.inert, more: p.$('aio-picks-more').classList.contains('is-shut') && p.$('aio-picks-more').inert, searchShut: p.$('ai_answer_titles').closest('.aio-fold') !== null, cost: p.words('aio-cost') };
    p.$('suggestions_enabled').value = 'true';
    click(p.doc, sw);
    return { was, off, on: { shut: picks.classList.contains('is-shut'), inert: picks.inert } };
  },
  // How often new picks are made: a click or an arrow key chooses, and Discard is drawn.
  every(spec) {
    const p = load(spec);
    const seg = p.doc.querySelector('.aio-seg');
    const state = () => ({
      value: p.$('ai_picks_every_days').value,
      checked: seg.querySelectorAll('[aria-checked="true"]').map((b) => b.textContent),
      thumb: seg.style['--i'],
    });
    const first = state();
    click(p.doc, seg.querySelector('[data-aio-every="3"]'));
    const clicked = state();
    fire(p.doc, seg.querySelector('[data-aio-every="3"]'), 'keydown', { key: 'ArrowRight' });
    const keyed = Object.assign(state(), { focused: p.doc.activeElement.getAttribute('data-aio-every') });
    p.$('ai_picks_every_days').value = '1';
    p.ctx.MM.settings.aiOptions.sync();
    return { first, clicked, keyed, back: state(), edits: p.edits };
  },
  // A save refused for a number in a fold opens that one; one refused outside them opens neither.
  refused(spec) {
    const p = load(spec);
    const open = () => [!!p.$('aio-more').open, !!p.$('aio-more-search').open];
    const show = (id) => { p.ctx.MM.settings.aiOptions.showField(p.$(id)); return open(); };
    const outside = show('ai_picks_every_days');
    return { outside, search: show('ai_phrases'), picks: show('ai_picks_per_person') };
  },
  // A browser that brings back the fold as it was left, or a page served with it open: init shuts it.
  shutOnLoad(spec) {
    const p = load(spec, null, true);
    return { open: !!p.$('aio-more').open };
  },
  // Discard puts a value back without an event: the card is drawn again when told.
  sync(spec) {
    const p = load(spec);
    p.press('ai_phrases', 1);
    const changed = p.stepper('ai_phrases');
    p.$('ai_phrases').value = '6';
    p.ctx.MM.settings.aiOptions.sync();
    return { changed, back: p.stepper('ai_phrases') };
  },
};

const spec = JSON.parse(fs.readFileSync(0, 'utf8'));
console.log(JSON.stringify(scenarios[process.argv[2]](spec)));
