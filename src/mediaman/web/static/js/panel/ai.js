/* The AI page of the panel: the admin's own picks and the month's spend, the settings of picks,
   search and spending, each job's model, the provider and its key, and what the provider is sent.
   Everything is saved as it is changed, and a provider or a key asks who is there.

   Needs core/api.js, core/dom.js, panel/save.js, panel/parts.js, panel/controls.js,
   panel/services.js and panel/ai_options.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;
  var opts = MM.panel.aiOptions;

  var NAMES = { openai: 'OpenAI', anthropic: 'Claude' };
  var PROVIDERS = ['openai', 'anthropic'];
  var KEY_PAGES = { openai: 'platform.openai.com/api-keys', anthropic: 'console.anthropic.com/settings/keys' };
  var FIELDS = {
    openai: { picks: ['openai_model', 'ai_picks_effort'], search: ['openai_search_model', 'ai_search_effort'] },
    anthropic: { picks: ['anthropic_model', 'anthropic_picks_effort'], search: ['anthropic_search_model', 'anthropic_search_effort'] },
  };
  var JOBS = ['picks', 'search'];
  var JOB_WORD = { picks: 'Picks', search: 'Search' };
  var LEVELS = ['none', 'low', 'medium', 'high', 'xhigh', 'max'];
  var EFFORT = {
    none: ['None', 'Answers at once, with no thinking first: the fastest and cheapest.'],
    low: ['Low', 'A little thinking first: fast and cheap.'],
    medium: ['Medium', 'A balance of depth, speed and cost.'],
    high: ['High', 'Thinks longer for better answers, and takes longer.'],
    xhigh: ['Extra high', 'Thinks much longer: slower, and it costs more.'],
    max: ['Max', 'Thinks as long as it can: the slowest and the most costly.'],
  };

  // What the provider is sent, so that nobody has to guess.
  var SENT = [
    ['Always', [
      'The titles each person played or marked as watched. That includes plays in Plex’s own apps once they link their Plex account.',
      'Their recent picks.',
      'The titles it suggested before, with their year, description and reason, to choose from.',
      'For each person’s picks, which of the titles they played led to each one it suggested.',
      'The Plex server owner’s stars in Plex, once they link their Plex account. No one else’s stars.',
      'When someone asks in search, their question. What they type that reads as a request is sent once they pause, unless their Ask AI as I type is off.',
      'When they ask for titles like one, its title and year.',
      'When they narrow an answer, their choice and the titles it already gave.',
    ]],
    ['Only for people with Use my history on, in their Profile', [
      'For picks, their searches, ratings and requests, and how their plays went: finished, watched again or stopped part way.',
      'For questions in search, and the daily phrases to try there, their searches, plays, and the titles they liked and disliked.',
    ]],
    ['Never', ['An account name.']],
  ];

  var KEYS = ['ai_provider', 'suggestions_enabled', 'openai_api_key', 'openai_model', 'openai_search_model',
    'anthropic_api_key', 'anthropic_model', 'anthropic_search_model', 'ai_picks_effort', 'ai_search_effort',
    'anthropic_picks_effort', 'anthropic_search_effort', 'ai_questions_per_day', 'ai_everyone_per_day',
    'ai_monthly_budget'];

  var catalogue = JSON.parse(D.getElementById('pai-models').textContent);
  var unsaved = {};
  PROVIDERS.forEach(function (p) {
    JOBS.forEach(function (job) {
      var def = catalogue[p].defaults[job];
      unsaved[FIELDS[p][job][0]] = def.model;
      unsaved[FIELDS[p][job][1]] = def.effort;
    });
  });
  MM.save.keys('ai', KEYS, unsaved);

  var values = null;
  var data = { picks: [], usage: {}, refused: {} };
  var pending = {}; // by key: saves of it under way, whose control is not to be redrawn
  var controls = null;
  var checked = {};
  var drawn = {};

  function $(id) { return D.getElementById(id); }
  function slot(name) { return MM.dom.q('[data-slot="' + name + '"]', $('pai')); }
  function off(node) { return node.getAttribute('aria-disabled') === 'true'; }

  function chosen() { return values.ai_provider === 'anthropic' ? 'anthropic' : 'openai'; }
  function hasKey(p) { return !!values[p + '_api_key']; }
  function other(p) { return p === 'openai' ? 'anthropic' : 'openai'; }
  function isOff(v) { return ['false', '0', 'off', 'no'].indexOf(String(v).toLowerCase()) !== -1; }
  function picksOn() { return !isOff(values.suggestions_enabled); }
  function searchOn() { return Number(values.ai_questions_per_day) > 0 && Number(values.ai_everyone_per_day) > 0; }

  function save(changes, said, control) {
    var keys = Object.keys(changes);
    keys.forEach(function (key) { pending[key] = (pending[key] || 0) + 1; });
    function done() {
      keys.forEach(function (key) { pending[key] -= 1; });
      return refresh();
    }
    return MM.save.put(changes, { said: said, control: control }).then(done, done);
  }

  /* ── Each job's model and thinking ── */

  function offered(p, id) { return catalogue[p].models.filter(function (m) { return m.id === id; })[0] || null; }

  /* The level *m* takes nearest *level*; the lower of two as near, as the server clamps it. */
  function nearest(m, level) {
    if (m.efforts.indexOf(level) !== -1 || LEVELS.indexOf(level) === -1) return level;
    var want = LEVELS.indexOf(level);
    return m.efforts.reduce(function (best, e) {
      return Math.abs(LEVELS.indexOf(e) - want) < Math.abs(LEVELS.indexOf(best) - want) ? e : best;
    });
  }

  function jobOf(p, job) {
    var fields = FIELDS[p][job];
    var id = values[fields[0]];
    if (p === 'openai' && job === 'search' && id === '' && data.search_follows_picks) return {
      model: jobOf(p, 'picks').model, effort: effortOf(p, job, jobOf(p, 'picks').model),
    };
    var m = offered(p, id) || offered(p, catalogue[p].defaults[job].model);
    return { model: m, effort: effortOf(p, job, m) };
  }

  function effortOf(p, job, m) {
    return nearest(m, values[FIELDS[p][job][1]] || catalogue[p].defaults[job].effort);
  }

  function counts() {
    var people = data.people > 0 ? data.people : 1;
    return {
      people: people,
      active: data.active_people >= 0 ? data.active_people : people,
      picks: data.picks_people >= 0 ? data.picks_people : people,
    };
  }

  function monthly(job, model, effort, most) {
    return opts.month(job, model, effort, values, counts(), most);
  }

  function price(n) { return '$' + (n % 1 ? n.toFixed(2) : String(n)); }

  function modelOptions(p, job) {
    var effort = jobOf(p, job).effort;
    return catalogue[p].models.map(function (m) {
      var n = monthly(job, m, nearest(m, effort));
      var cost = opts.aMonth(n);
      return {
        value: m.id, label: m.label,
        sub: (m.recommended_for.indexOf(job) === -1 ? '' : 'Recommended. ') + m.best_for + ' · ' +
          price(m.input) + ' in, ' + price(m.output) + ' out · ' + cost.charAt(0).toLowerCase() + cost.slice(1),
      };
    });
  }

  function effortOptions(m) {
    return m.efforts.map(function (e) { return { value: e, label: EFFORT[e][0], sub: EFFORT[e][1] }; });
  }

  // A select's options and the lines under them in its menu.
  function fill(control, options, value) {
    var subs = {};
    control.el.textContent = '';
    options.forEach(function (o) {
      subs[o.value] = o.sub;
      control.el.appendChild(el('option', null, o.label, { value: o.value }));
    });
    MM.parts.subs(control.el, subs);
    control.set(value);
  }

  function chooseModel(job, id) {
    var p = chosen();
    var m = offered(p, id);
    var changes = {};
    changes[FIELDS[p][job][0]] = id;
    changes[FIELDS[p][job][1]] = nearest(m, jobOf(p, job).effort);
    save(changes, JOB_WORD[job] + ' now uses ' + m.label);
  }

  function chooseEffort(job, effort) {
    var changes = {};
    changes[FIELDS[chosen()][job][1]] = effort;
    save(changes, JOB_WORD[job] + ' thinking is ' + EFFORT[effort][0].toLowerCase());
  }

  /* ── The controls, built once the settings are read ── */

  function build() {
    var c = {};
    c.picks = MM.controls.toggle({
      label: 'AI recommendations',
      onChange: function (on) {
        save({ suggestions_enabled: on }, 'AI recommendations are ' + (on ? 'on' : 'off'), c.picks);
      },
    });
    slot('suggestions_enabled').appendChild(c.picks.el);
    c.every = opts.picksEvery(slot('ai_picks_every_days'), save);

    c.numbers = {};
    [
      { key: 'ai_questions_per_day', label: 'Questions a person can ask', min: 0, max: 200, one: 'a day', many: 'a day' },
      { key: 'ai_picks_per_person', label: 'Picks for each person', min: 6, max: 40, one: 'pick', many: 'picks', def: 14 },
      { key: 'ai_people_per_scan', label: 'People each time', min: 1, max: 50, one: 'person', many: 'people', def: 10 },
      { key: 'ai_history_titles', label: 'Watch history sent', min: 20, max: 100, one: 'title', many: 'titles', def: 50 },
      { key: 'ai_refresh_every_days', label: 'Wait between refreshes', min: 1, max: 30, one: 'day', many: 'days', def: 7 },
      { key: 'ai_refreshes_per_day', label: 'Refreshes, everyone together', min: 0, max: 50, one: 'a day', many: 'a day', def: 10 },
      { key: 'ai_everyone_per_day', label: 'Calls, everyone together', min: 0, max: 500, step: 10, one: 'a day', many: 'a day', def: 100 },
      { key: 'ai_answer_titles', label: 'Titles in an answer', min: 8, max: 60, one: 'title', many: 'titles', def: 24 },
      { key: 'ai_phrases', label: 'Suggested phrases', min: 0, max: 12, one: 'phrase', many: 'phrases', def: 6 },
    ].forEach(function (spec) {
      c.numbers[spec.key] = opts.stepper(slot(spec.key), spec, save);
    });

    c.budget = MM.controls.number({
      label: 'Monthly limit in dollars', min: 0, max: 100000, value: 0,
      onChange: function (n) {
        save({ ai_monthly_budget: n }, n ? 'Monthly limit is $' + n : 'No monthly limit', c.budget);
      },
    });
    c.budget.el.insertBefore(el('span', 'unit', '$'), c.budget.el.firstChild);
    slot('ai_monthly_budget').appendChild(c.budget.el);

    c.jobs = {};
    JOBS.forEach(function (job) {
      var model = MM.controls.choice({
        label: JOB_WORD[job] + ' model', options: [], onChange: function (id) { chooseModel(job, id); },
      });
      var effort = MM.controls.choice({
        label: JOB_WORD[job] + ' thinking', options: [], onChange: function (e) { chooseEffort(job, e); },
      });
      slot(job).append(model.el, effort.el);
      c.jobs[job] = { model: model, effort: effort };
    });
    return c;
  }

  /* ── Drawing ── */

  function paintControls() {
    var p = chosen();
    if (!pending.suggestions_enabled) controls.picks.set(picksOn());
    if (!pending.ai_picks_every_days) controls.every.set(values.ai_picks_every_days);
    // A number being typed is left alone, so that reading anew does not wipe it.
    function typing(control) {
      var now = D.activeElement;
      return !!now && now.tagName === 'INPUT' && control.el.contains(now);
    }
    Object.keys(controls.numbers).forEach(function (key) {
      var number = controls.numbers[key];
      if (!pending[key] && !typing(number.control)) number.set(Number(values[key]));
    });
    if (!pending.ai_monthly_budget && !typing(controls.budget)) controls.budget.set(Number(values.ai_monthly_budget));
    JOBS.forEach(function (job) {
      var fields = FIELDS[p][job];
      if (pending[fields[0]] || pending[fields[1]]) return;
      var now = jobOf(p, job);
      fill(controls.jobs[job].model, modelOptions(p, job), now.model.id);
      fill(controls.jobs[job].effort, effortOptions(now.model), now.effort);
    });
  }

  function paintCosts() {
    var p = chosen();
    var picks = jobOf(p, 'picks');
    var search = jobOf(p, 'search');
    var who = counts();
    var some = who.picks >= who.people ? '' : who.picks
      ? ', for ' + who.picks + ' of ' + who.people + ' people' : '. No one gets picks yet';
    var onPicks = picksOn() ? monthly('picks', picks.model, picks.effort) : 0;
    var onSearch = searchOn() ? monthly('search', search.model, search.effort) : 0;
    $('pai-est1').textContent = picksOn() ? opts.aMonth(onPicks) + some : '';
    $('pai-est2').textContent = searchOn()
      ? opts.aMonth(onSearch) + ', at most ' + opts.money(monthly('search', search.model, search.effort, true))
      : 'Off';
    $('pai-est').textContent = opts.aMonth(onPicks + onSearch) + ' with these settings. ' +
      (Number(values.ai_monthly_budget) ? 'New work pauses at the limit.' : '0 means no limit.');
  }

  function paintPicks() {
    $('pai-k').textContent = !picksOn() ? 'Picks are off' : data.you ? 'Picked for ' + data.you + ' this week' : '';
    var three = $('pai-three');
    three.classList.toggle('is-off', !picksOn());
    var sig = JSON.stringify(data.picks);
    if (drawn.picks === sig) return;
    drawn.picks = sig;
    three.textContent = '';
    data.picks.forEach(function (pick) {
      var poster = el('span', 'gl-poster', pick.poster ? el('img', null, null, { src: pick.poster, alt: '' }) : null);
      three.appendChild(el('div', null, [poster, el('b', null, pick.title), pick.reason && el('small', null, pick.reason, { title: pick.reason })]));
    });
    if (data.you && !data.picks.length) {
      three.appendChild(el('p', 'ai-none', 'No picks yet. They are made from what you watch.'));
    }
  }

  function callsLine() {
    var used = Object.keys(data.usage).sort(function (a, b) { return data.usage[b].cost_usd - data.usage[a].cost_usd; });
    var calls = used.reduce(function (sum, p) { return sum + data.usage[p].calls; }, 0);
    if (!calls) return '';
    var said = calls + (calls === 1 ? ' call' : ' calls');
    if (used.length === 1) return said + ' to ' + (NAMES[used[0]] || used[0]);
    return said + ' · ' + used.map(function (p) { return (NAMES[p] || p) + ' ' + opts.money(data.usage[p].cost_usd); }).join(', ');
  }

  function paintSpend() {
    var cap = Number(values.ai_monthly_budget) || 0;
    var known = typeof data.spent === 'number';
    $('pai-spent').textContent = known ? '$' + data.spent.toFixed(2) : '';
    $('pai-of').textContent = cap ? 'of $' + cap : 'no limit';
    $('pai-bar').style.width = cap && known ? Math.min(100, data.spent / cap * 100) + '%' : '0';
    $('pai-calls').textContent = callsLine();
  }

  function refused(p) {
    var tone = MM.panel.services.state(p).tone;
    return tone === 'refused' || (tone === 'untested' && !!data.refused[p]);
  }

  function toLimit() {
    return {
      label: 'Change limit',
      onPress: function () {
        var input = MM.dom.q('input', controls.budget.el);
        input.scrollIntoView({ block: 'center' });
        input.focus({ preventScroll: true });
      },
    };
  }

  /* What is wrong with the AI, the one thing that matters most; null while all is well. */
  function wrong() {
    var p = chosen();
    var name = NAMES[p];
    if (!hasKey(p)) {
      return {
        title: 'AI is waiting for a key', text: 'Add ' + (p === 'openai' ? 'an ' : 'a ') + name + ' key to turn it on.',
        action: { label: 'Add key', changes: true, onPress: function () { askKey(p, false); } },
      };
    }
    if (refused(p)) {
      return {
        title: name + ' refused the key', text: 'Picks and search can’t use it.',
        action: { label: 'Replace key', changes: true, onPress: function () { askKey(p, false); } },
      };
    }
    var cap = Number(values.ai_monthly_budget) || 0;
    var used = cap ? data.spent / cap : 0;
    if (used >= 1) {
      return { title: 'Monthly limit reached', text: 'New picks and AI search stop until ' + data.resumes + '.', action: toLimit() };
    }
    var state = MM.panel.services.state(p);
    if (state.tone === 'err' || state.tone === 'warn') {
      return {
        title: state.tone === 'err' ? name + ' isn’t answering' : name + ' is rate limiting',
        text: state.message,
        action: { label: 'Test', changes: true, onPress: function (button) { test(button); } },
      };
    }
    return used && used >= data.warn_at ? { title: 'This month’s AI spending is near its limit', action: toLimit() } : null;
  }

  function paintStatus() {
    var p = chosen();
    var found = wrong();
    var sig = found ? found.title + '|' + found.text : '';
    if (drawn.wrong !== sig) {
      drawn.wrong = sig;
      var box = $('pai-wrong');
      box.textContent = '';
      if (found) box.appendChild(MM.parts.note(found));
    }
    $('pai-prov-name').textContent = NAMES[p];
    $('pai-keysay').textContent = hasKey(p) ? 'Saved' : 'None';
    $('pai-test').hidden = !hasKey(p);
    var key = $('pai-key');
    var words = hasKey(p) ? 'Change ' : 'Add key';
    // While it waits it holds the wait's words, which are not to be written over.
    if (!key.hasAttribute('aria-busy')) {
      if (key.firstChild.textContent !== words) key.firstChild.textContent = words;
      MM.dom.q('.ico', key).toggleAttribute('hidden', !hasKey(p) && !hasKey(other(p)));
    }
    $('pai-gets-name').textContent = 'What ' + NAMES[p] + ' gets';
  }

  function paint() {
    if (!values || !$('pai')) return;
    controls = controls || build();
    paintControls();
    paintCosts();
    paintPicks();
    paintSpend();
    paintStatus();
    var p = chosen();
    if (hasKey(p) && !checked[p]) {
      checked[p] = true;
      MM.panel.services.test(p, { auto: true });
    }
  }

  function refresh() {
    return MM.save.values().then(function (now) {
      values = now;
      paint();
    });
  }

  function read() {
    var overview = MM.api.get('/api/panel/ai').then(function (answer) { data = answer; }, function () {
      // The settings can still be drawn without the month's figures.
    });
    return overview.then(refresh, refresh);
  }

  /* ── The provider and its key ── */

  function askKey(p, switching) {
    var also = switching ? { ai_provider: p } : undefined;
    MM.panel.services.save(p, p + '_api_key', {
      title: NAMES[p] + ' API key',
      text: 'Get one at ' + KEY_PAGES[p] + '.',
      label: NAMES[p] + ' API key',
      also: also,
      said: switching ? NAMES[p] + ' makes the picks now' : 'Key saved',
    }).then(function (result) {
      if (result.saved) data.refused[p] = false;
      refresh();
    });
  }

  function standingWord(p) {
    if (!hasKey(p)) return 'Needs a key';
    if (refused(p)) return 'Key refused';
    var state = MM.panel.services.state(p);
    return state.tone === 'untested' ? 'Key saved' : state.word;
  }

  function providerMenu(button) {
    var items = PROVIDERS.map(function (p) {
      return { value: p, label: NAMES[p], sub: standingWord(p), changes: true };
    });
    MM.parts.menu(button, items, chosen(), function (p) {
      if (p === chosen()) return;
      if (!hasKey(p)) askKey(p, true);
      else save({ ai_provider: p }, NAMES[p] + ' makes the picks now');
    });
  }

  function keyMenu(button) {
    var p = chosen();
    var spare = other(p);
    if (!hasKey(p) && !hasKey(spare)) return askKey(p, false);
    var items = hasKey(p) ? [
      { value: 'new', label: 'Replace', icon: 'i-key', changes: true },
      { value: 'no', label: 'Remove', icon: 'i-trash', danger: true, changes: true },
    ] : [{ value: 'new', label: 'Add key', icon: 'i-key', changes: true }];
    if (hasKey(spare)) {
      items.push({ value: 'test-other', label: 'Test the ' + NAMES[spare] + ' key', icon: 'i-check', changes: true },
        { value: 'no-other', label: 'Remove the ' + NAMES[spare] + ' key', icon: 'i-trash', danger: true, changes: true });
    }
    MM.parts.menu(button, items, null, function (what) {
      if (what === 'new') return askKey(p, false);
      if (what === 'test-other') return testSpare(button, spare);
      removeKey(what === 'no' ? p : spare);
    });
  }

  // The page shows nothing of the provider not in use, so its answer is told.
  function testSpare(button, p) {
    var done = MM.parts.wait(button, 'Testing…');
    MM.panel.services.test(p, {}).then(function (answer) {
      done();
      if (answer.ok) data.refused[p] = false;
      paintStatus();
      var said = answer.ok ? 'The ' + NAMES[p] + ' key works.'
        : answer.tone === 'refused' ? NAMES[p] + ' refused its key.' : NAMES[p] + ': ' + answer.message;
      MM.parts.say(said, { error: !answer.ok });
    });
  }

  function removeKey(p) {
    MM.parts.confirm({
      title: 'Remove the ' + NAMES[p] + ' API key?',
      text: p === chosen() ? 'New AI picks and AI search stop for everybody until a key is saved again.'
        : NAMES[p] + ' isn’t in use. Choosing it again will ask for a key.',
      ok: 'Remove',
      danger: true,
    }).then(function (yes) {
      if (!yes) return;
      var changes = {};
      changes[p + '_api_key'] = '__CLEAR__';
      MM.save.put(changes, { said: 'Key removed', undo: false }).then(refresh);
    });
  }

  function test(button) {
    var p = chosen();
    MM.panel.services.test(p, { button: button }).then(function (answer) {
      if (answer.ok) data.refused[p] = false;
      paintStatus();
    });
  }

  function gets() {
    var body = SENT.reduce(function (out, group) {
      return out.concat(el('p', 'ai-gets-head', group[0]),
        el('ul', 'ai-gets', group[1].map(function (line) { return el('li', null, line); })));
    }, []);
    MM.parts.sheet({ title: 'What ' + NAMES[chosen()] + ' gets', body: body, no: 'Close', ok: null });
  }

  [['pai-prov', providerMenu], ['pai-key', keyMenu], ['pai-test', test], ['pai-gets', gets]].forEach(function (pair) {
    var button = $(pair[0]);
    button.addEventListener('click', function () {
      if (values && !off(button)) pair[1](button);
    });
  });

  D.addEventListener('mm:you-shown', function (e) { if (e.detail.group === 'ai') read(); });
  D.addEventListener('mm:saved', function () { if (controls) refresh(); });
  D.addEventListener('mm:service', function () { if (controls) paintStatus(); });
  if (MM.you && MM.you.shown('ai')) read();
})();
