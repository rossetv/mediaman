/* MM.panel.aiOptions: the numbers of the AI page, how often new picks are made, and what a month
   of the settings costs.

   stepper(slot, spec, save) -> {control, set(value)}
       One number in *slot*, from min to max with its unit in words and, where the spec has a
       default, its "Reset to N". save(changes, said, control) saves it.
   picksEvery(slot, save) -> {set(value)}
   month(job, model, effort, settings, counts, most) -> US dollars
       An estimate of a month of *job* ('picks' or 'search') on *model* at *effort* with
       *settings*, for *counts* {people, active, picks}; with *most*, if everyone used every
       daily question and refresh.
   money(n), aMonth(n)

   Needs core/dom.js, panel/save.js and panel/controls.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var el = MM.dom.el;

  var KEYS = ['ai_picks_per_person', 'ai_people_per_scan', 'ai_refresh_every_days', 'ai_refreshes_per_day',
    'ai_picks_every_days', 'ai_history_titles', 'ai_answer_titles', 'ai_phrases'];
  MM.save.keys('ai-options', KEYS);

  var EVERY = [[1, 'Daily'], [3, 'Every 3 days'], [7, 'Weekly']];
  var SAID_EVERY = { 1: 'New picks daily', 3: 'New picks every 3 days', 7: 'New picks weekly' };
  // What a level of effort writes beside medium's, as measured on a running server.
  var EFFORT_MULT = { none: 0.35, low: 0.6, medium: 1, high: 1.6, xhigh: 2.4, max: 3.5 };
  /* One run of each job at its default effort: a person's picks read 20,400 tokens over the two
     calls (1,200 of them 50 titles of history) and write a model's picks_output; an answer in
     search reads 440 and writes 1,300 for 24 titles, a phrase about 40. */
  var MONTH = {
    picks: { tokensIn: 20400, historyIn: 1200, tokensOut: 4950, base: 'medium' },
    search: { tokensIn: 440, tokensOut: 1300, base: 'low' },
  };
  // What a run writes beside picks_output: the mix call and the odd second ask.
  var MIX_OUT = 0.4;
  var PHRASE_OUT = 40;
  // A month of a person's use, as is usual; at most, they ask for picks three times a day.
  var QUESTIONS_A_MONTH = 75;
  var ASKS_EVERY_OTHER = 2;
  var TRIES_A_DAY = 3;

  function month(job, m, effort, settings, counts, most) {
    var use = function (key) { return Number(settings[key]); };
    var j = MONTH[job];
    var think = (EFFORT_MULT[effort] || EFFORT_MULT[j.base]) / EFFORT_MULT[j.base];
    function cost(runs, tokensIn, tokensOut) { return runs * (tokensIn * m.input + tokensOut * think * m.output) / 1e6; }
    var days = 30;
    if (job === 'picks') {
      var asked = Math.min(60, Math.max(30, 2 * use('ai_picks_per_person')));
      var out = (m.picks_output || j.tokensOut) * (asked / 30 + MIX_OUT);
      var every = [1, 3, 7].indexOf(use('ai_picks_every_days')) === -1 ? 1 : use('ai_picks_every_days');
      var made = Math.min(counts.picks * days / every, use('ai_people_per_scan') * days);
      var own = j.tokensIn + j.historyIn * (use('ai_history_titles') / 50 - 1);
      var asksMost = Math.min(use('ai_refreshes_per_day'), counts.picks * TRIES_A_DAY) * days;
      var asks = most ? asksMost
        : Math.min(asksMost, counts.picks * days / (ASKS_EVERY_OTHER * Math.max(1, use('ai_refresh_every_days'))));
      return cost(made + asks, own, out);
    }
    var everyone = use('ai_everyone_per_day');
    if (!use('ai_questions_per_day') || !everyone) return 0;
    var who = most ? counts.people : counts.active;
    var phrasesADay = use('ai_phrases') ? Math.min(who, everyone) : 0;
    var answersMost = Math.min(who * use('ai_questions_per_day'), everyone - phrasesADay) * days;
    var answers = most ? answersMost : Math.min(answersMost, who * QUESTIONS_A_MONTH);
    return cost(answers, j.tokensIn, j.tokensOut * use('ai_answer_titles') / 24) +
      cost(phrasesADay * days, j.tokensIn, PHRASE_OUT * (use('ai_phrases') + 2));
  }

  function money(n) {
    if (n < 0.005) return 'under 1¢';
    return n < 10 ? '$' + n.toFixed(2) : '$' + Math.round(n);
  }

  function aMonth(n) { return (n < 0.005 ? 'Under 1¢' : 'About ' + money(n)) + ' a month'; }

  /* spec: {key, label, min, max, step, one, many, def} */
  function stepper(slot, spec, save) {
    var reset = null;
    var control = MM.controls.number({
      label: spec.label, value: spec.min, min: spec.min, max: spec.max, step: spec.step, stepper: true,
      unit: spec.many,
      onChange: function (n) { change(n); },
    });
    var unit = MM.dom.q('.aio-unit', control.el);

    function show(n) {
      unit.textContent = n === 1 ? spec.one : spec.many;
      if (reset) reset.hidden = n === spec.def;
    }
    function set(n) {
      control.set(n);
      show(n);
    }
    function change(n) {
      show(n);
      var changes = {};
      changes[spec.key] = n;
      save(changes, spec.label + ' is now ' + n, { el: control.el, set: set, rest: control.rest });
    }

    if (spec.def !== undefined) {
      reset = el('button', 'gl-link ai-reset', 'Reset to ' + spec.def, {
        type: 'button', 'data-changes': '', 'aria-label': 'Reset ' + spec.label.toLowerCase() + ' to ' + spec.def,
      });
      reset.hidden = true;
      reset.addEventListener('click', function () {
        if (reset.getAttribute('aria-disabled') === 'true') return;
        set(spec.def);
        change(spec.def);
      });
      slot.closest('.setg-row').querySelector('.setg-row-lbl').appendChild(reset);
    }
    slot.appendChild(control.el);
    return { control: control, set: set };
  }

  function picksEvery(slot, save) {
    var control = MM.controls.segments({
      label: 'New picks', value: 1, options: EVERY,
      onChange: function (days) { save({ ai_picks_every_days: days }, SAID_EVERY[days], control); },
    });
    slot.appendChild(control.el);
    return control;
  }

  MM.panel = MM.panel || {};
  MM.panel.aiOptions = { stepper: stepper, picksEvery: picksEvery, month: month, money: money, aMonth: aMonth };
})();
