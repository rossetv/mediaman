/**
 * settings/ai.js — the AI card in Integrations.
 *
 * Responsibilities:
 *   - The provider chosen: its card, its key's field, and #ai_provider, which a save sends once the
 *     provider chosen has a key saved or typed (the server refuses a switch to one with none)
 *   - Each provider's state on its card, the provider in use on the card's header
 *   - The key's button (Save key, Remove key, Test) and the line under it; Test asks the provider of the key shown
 *   - Each job's model and thinking effort, with an estimate of a month's cost, and the chooser of them
 *   - The fold of the limits and extras, and the line that sums it up
 *
 * Cross-module dependencies:
 *   MM.api, MM.inertPage (modal-a11y.js), window.UIFeedback
 *   MM.settings.providers (draw, bind) — the provider cards
 *   MM.settings.savebar (savedValue, isEdited, markDirty, save)
 *   MM.settings.integrations (setConnStatus, announce)
 *
 * Exposes:
 *   MM.settings.ai.init()
 *   MM.settings.ai.inUse() — the provider that answers now, as saved; '' with no key
 *   MM.settings.ai.name(provider)
 *   MM.settings.ai.conn(tone, label) — integrations.js: how the provider in use answered its check
 *   MM.settings.ai.saved(keys) — integrations.js: the settings a save has just stored
 *   MM.settings.ai.sync(all) — savebar.js: the values were put back; `all` for a Discard
 *   MM.settings.ai.showField(field) — savebar.js: a field a save refused is brought into view
 *   MM.settings.ai.monthly(model, job, effort, most) — the estimate of a month's cost, or its most
 *   MM.settings.ai.estimate() — ai_options.js: a month's cost of each job, as the card now stands
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var NAMES = { openai: 'OpenAI', anthropic: 'Claude' };
  var PROVIDERS = ['openai', 'anthropic'];
  var KEY_PAGE = {
    openai: 'https://platform.openai.com/api-keys',
    anthropic: 'https://console.anthropic.com/settings/keys',
  };
  var FIELDS = {
    openai: { picks: ['openai_model', 'ai_picks_effort'], search: ['openai_search_model', 'ai_search_effort'] },
    anthropic: { picks: ['anthropic_model', 'anthropic_picks_effort'], search: ['anthropic_search_model', 'anthropic_search_effort'] },
  };
  var JOBS = {
    picks: { label: 'Recommendations', use: 'makes the picks for each person, and the new and popular picks' },
    search: { label: 'Search', use: 'answers questions and suggests phrases in search' },
  };
  var LEVELS = ['none', 'low', 'medium', 'high', 'xhigh', 'max'];
  // `mult` is the output a level makes beside medium's, as measured on this server.
  var EFFORT = {
    none: { label: 'None', seg: 'None', hint: 'It answers at once, with no thinking first: the fastest and cheapest.', mult: 0.35 },
    low: { label: 'Low', seg: 'Low', hint: 'A little thinking first: fast and cheap.', mult: 0.6 },
    medium: { label: 'Medium', seg: 'Medium', hint: 'A balance of depth, speed and cost.', mult: 1 },
    high: { label: 'High', seg: 'High', hint: 'It thinks longer for better answers, and takes longer.', mult: 1.6 },
    xhigh: { label: 'Extra high', seg: 'Extra', hint: 'It thinks much longer: slower, and it costs more.', mult: 2.4 },
    max: { label: 'Max', seg: 'Max', hint: 'It thinks as long as it can: the slowest and the most costly.', mult: 3.5 },
  };
  /* One run of each job as measured on this server, at the job's default effort. A person's picks: the
     first call reads 10,700 tokens (its rules, their history, taste portrait and earlier picks, and 48
     candidates with their facts) and writes a model's picks_output with 30 asked for, thinking and all;
     the mix call, which always follows, reads 8,600 and writes about 0.38 of that; and one run in four
     asks again for a few reasons, 4,400 in and 0.03 out each time. About 1,200 of what is read is 50
     titles of history. The shared picks read 5,700 over their two calls. An answer in search reads 440
     tokens and writes 1,300 with 24 titles. A phrase writes about 40. */
  var MONTH = {
    picks: { tokensIn: 20400, historyIn: 1200, sharedIn: 5700, tokensOut: 4950, base: 'medium' },
    search: { tokensIn: 440, tokensOut: 1300, base: 'low' },
  };
  // What a run writes beside the first call's picks_output: the mix call and the odd second ask.
  var MIX_OUT = 0.4;
  var PHRASE_OUT = 40;
  /* With web search on, the shared picks of each scan search the web: Claude may search 10 times
     in a run, and a run usually takes about half. Each search costs a fee, the same with both
     providers, and the pages it finds are read as input. */
  var WEB = { searches: 5, most: 10, fee: 10 / 1000, readEach: 4000 };
  var WEEKS_A_MONTH = 52 / 12;
  /* A month of a person's use, as is usual: about 75 questions in search, the day's phrases, and new
     picks asked for every other time they may. At most, a person asks three times a day. */
  var QUESTIONS_A_MONTH = 75;
  var ASKS_EVERY_OTHER = 2;
  var TRIES_A_DAY = 3;
  // What the estimate takes for a setting the page does not hold.
  var USE = {
    ai_picks_per_person: 14, ai_people_per_scan: 10, ai_history_titles: 50, ai_answer_titles: 24, ai_phrases: 6,
    ai_questions_per_day: 20, ai_everyone_per_day: 100, ai_refreshes_per_day: 10, ai_refresh_every_days: 7,
    ai_picks_every_days: 1,
  };
  var CHECK = '<span class="ai2-radio" aria-hidden="true"><svg viewBox="0 0 12 12"><path d="M2.5 6.4 5 8.8 9.6 3.4"/></svg></span>';

  var data = { models: {}, refused: {} };
  var root = null;
  var shown = 'openai';      // the provider whose card is chosen, saved or not
  var written = null;        // what this module last put in #ai_provider
  var refused = {};          // the provider refused the key now saved
  var failed = {};           // why its last test failed, when it was not a refusal
  var tested = {};           // its test has just passed
  var busy = {};             // 'saving' or 'testing'
  var conn = 'untested';     // how the provider in use answered its check
  var fresh = '';            // the provider in use was given a new key by the last save
  var testedTimer = {};

  function $(id) { return document.getElementById(id); }
  function reduced() { return window.matchMedia('(prefers-reduced-motion: reduce)').matches; }
  function sb() { return MM.settings.savebar; }
  function input(p) { return $(p + '_api_key'); }

  function savedValue(id) {
    var v = sb() && sb().savedValue ? sb().savedValue(id) : undefined;
    if (v !== undefined) return v;
    var el = $(id);
    return el ? el.defaultValue : '';
  }
  function hasKey(p) { return !!String(savedValue(p + '_api_key') || '').trim(); }
  function savedProvider() { return savedValue('ai_provider') === 'anthropic' ? 'anthropic' : 'openai'; }
  function edited(el) { return !!el && !!sb() && sb().isEdited(el); }
  /* A key typed, not yet saved; an emptied field is a key to remove, not one typed. */
  function typedKey(p) { var el = input(p); return edited(el) && !!el.value.trim(); }
  function inUse() { var p = savedProvider(); return hasKey(p) ? p : ''; }

  function models(p) { return (data.models[p] && data.models[p].models) || []; }
  function model(p, id) { return models(p).filter(function (m) { return m.id === id; })[0] || null; }

  /* The level *m* takes nearest *level*; the lower of two as near, as the server clamps it. */
  function nearest(m, level) {
    if (!m || m.efforts.indexOf(level) !== -1 || LEVELS.indexOf(level) === -1) return level;
    var want = LEVELS.indexOf(level);
    return m.efforts.reduce(function (best, e) {
      return Math.abs(LEVELS.indexOf(e) - want) < Math.abs(LEVELS.indexOf(best) - want) ? e : best;
    });
  }

  function use(id) {
    var n = parseInt(($(id) || {}).value, 10);
    return isNaN(n) || n < 0 ? USE[id] : n;
  }
  function people() {
    var n = parseInt(($('aio') || { getAttribute: function () { return ''; } }).getAttribute('data-people'), 10);
    return n > 0 ? n : 1;
  }
  // Who picks are made for; everyone who can sign in on a page that does not say.
  function picksPeople() {
    var n = parseInt(($('aio') || { getAttribute: function () { return ''; } }).getAttribute('data-picks-people'), 10);
    return n >= 0 ? n : people();
  }
  // Who used mediaman lately; everyone who can sign in on a page that does not say.
  function activePeople() {
    var n = parseInt(($('aio') || { getAttribute: function () { return ''; } }).getAttribute('data-active-people'), 10);
    return n >= 0 ? n : people();
  }
  function webOn() { return ($('openai_web_search_enabled') || {}).value === 'true'; }
  function scansAMonth() {
    var day = $('scan_day');
    var days = day ? String(day.value).split(',').filter(function (d) { return d.trim(); }).length : 1;
    return days * WEEKS_A_MONTH;
  }

  /* An estimate in US dollars of a month of *job* on *m* at *effort*, with the settings on the page:
     as people usually use it, or with *most*, if everyone used every daily question and refresh.
     Picks: after each weekly email's scan, the new and popular ones, with the web searched if it
     is on; each person's own, for those picks are made for, as often as the page says, taking
     their watching to change in between, up to the people a day served; and those people ask for.
     Search: the questions and the day's phrases of each person active lately, or at most of
     everyone. */
  function monthly(m, job, effort, most) {
    var j = MONTH[job];
    var think = (EFFORT[effort] || EFFORT[j.base]).mult / EFFORT[j.base].mult;
    function cost(runs, tokensIn, tokensOut) { return runs * (tokensIn * m.input + tokensOut * think * m.output) / 1e6; }
    var month = 30;
    if (job === 'picks') {
      var asked = Math.min(60, Math.max(30, 2 * use('ai_picks_per_person')));
      var out = (m.picks_output || j.tokensOut) * (asked / 30 + MIX_OUT);
      var every = [1, 3, 7].indexOf(use('ai_picks_every_days')) === -1 ? USE.ai_picks_every_days : use('ai_picks_every_days');
      var made = Math.min(picksPeople() * month / every, use('ai_people_per_scan') * month);
      var own = j.tokensIn + j.historyIn * (use('ai_history_titles') / USE.ai_history_titles - 1);
      var asksMost = Math.min(use('ai_refreshes_per_day'), picksPeople() * TRIES_A_DAY) * month;
      var asks = most ? asksMost
        : Math.min(asksMost, picksPeople() * month / (ASKS_EVERY_OTHER * Math.max(1, use('ai_refresh_every_days'))));
      var searches = webOn() ? (most ? WEB.most : WEB.searches) : 0;
      var web = scansAMonth() * searches * (WEB.fee + WEB.readEach * m.input / 1e6);
      return cost(scansAMonth(), j.sharedIn, out) + web + cost(made + asks, own, out);
    }
    var everyone = use('ai_everyone_per_day');
    if (!use('ai_questions_per_day') || !everyone) return 0;
    // Someone who does not come by asks nothing; at most, everyone who can sign in does.
    var who = most ? people() : activePeople();
    var phrasesADay = use('ai_phrases') ? Math.min(who, everyone) : 0;
    var phrases = phrasesADay * month;
    var answersMost = Math.min(who * use('ai_questions_per_day'), everyone - phrasesADay) * month;
    var answers = most ? answersMost : Math.min(answersMost, who * QUESTIONS_A_MONTH);
    return cost(answers, j.tokensIn, j.tokensOut * use('ai_answer_titles') / USE.ai_answer_titles) +
      cost(phrases, j.tokensIn, PHRASE_OUT * (use('ai_phrases') + 2));
  }
  function money(n) {
    if (n < 0.005) return 'under 1¢';
    if (n < 10) return '$' + n.toFixed(2);
    return '$' + Math.round(n);
  }
  function aMonth(n) { return (n < 0.005 ? '' : 'about ') + money(n) + ' a month'; }
  /* A job's month as its row says it; search, which people may use far more, with its most. */
  function perMonth(job, m, effort) {
    var n = monthly(m, job, effort);
    if (job !== 'search') return aMonth(n);
    var top = monthly(m, job, effort, true);
    return top ? aMonth(n) + ', at most ' + money(top) : 'off';
  }
  function per(n) { return '$' + (n % 1 ? n.toFixed(2) : String(n)); }

  function link(p) {
    var a = document.createElement('a');
    a.href = KEY_PAGE[p];
    a.target = '_blank';
    a.rel = 'noopener';
    a.textContent = KEY_PAGE[p].replace(/^https:\/\//, '');
    return a;
  }
  function bold(text) { var b = document.createElement('b'); b.textContent = text; return b; }

  /* ── #ai_provider: the chosen provider once it can answer, else the one saved ── */
  function writeProvider() {
    var el = $('ai_provider');
    if (!el) return;
    var value = hasKey(shown) || typedKey(shown) ? shown : savedProvider();
    written = value;
    if (el.value === value) return;
    el.value = value;
    if (sb()) sb().markDirty();
  }

  /* ── The provider cards and the header ── */
  function stateOf(p) {
    if (!hasKey(p)) return { text: 'Needs a key', cls: 'is-off' };
    if (refused[p]) return { text: 'Key refused', cls: 'is-err' };
    if (p === inUse() && conn === 'err') return { text: 'Not answering', cls: 'is-err' };
    return { text: p === inUse() ? 'Connected · in use' : 'Connected', cls: '' };
  }

  function drawProviders() {
    MM.settings.providers.draw(root.querySelector('.ai2-provs'), shown, stateOf);
    var chip = $('ai-using');
    if (chip) {
      var using = inUse();
      chip.hidden = !using;
      chip.textContent = using ? NAMES[using] : '';
    }
  }

  /* ── The key of each provider: its button and the line under it ── */
  function drawKey(p) {
    var box = root.querySelector('[data-key-of="' + p + '"]');
    var el = input(p);
    if (!box || !el) return;
    var has = hasKey(p);
    var changed = edited(el);
    var typed = typedKey(p);
    var removing = has && changed && !el.value.trim();
    var using = inUse();

    var btn = box.querySelector('[data-ai-key-btn]');
    var kind, words, off = false;
    if (busy[p] === 'saving') { kind = 'btn btn--primary'; words = 'Saving…'; off = true; }
    else if (busy[p] === 'testing') { kind = 'btn-test'; words = 'Testing…'; off = true; }
    else if (removing) { kind = 'btn btn--primary'; words = 'Remove key'; }
    else if (changed || !has) { kind = 'btn btn--primary'; words = 'Save key'; off = !changed; }
    else { kind = 'btn-test'; words = 'Test'; }
    if (btn.className !== kind) btn.className = kind;
    // Safari drops a click on a button whose text is replaced mid-press.
    if (btn.textContent !== words) btn.textContent = words;
    if (off) btn.setAttribute('aria-disabled', 'true'); else btn.removeAttribute('aria-disabled');
    if (words === 'Test') btn.setAttribute('aria-label', 'Test the ' + NAMES[p] + ' key');
    else btn.removeAttribute('aria-label');

    var note;
    if (removing) {
      note = { cls: '', role: 'status', parts: [bold('The saved key is removed when you save.')] };
    } else if (has && !typed && refused[p]) {
      note = { cls: 'is-err', role: 'alert', parts: [NAMES[p] + ' refused this key. Paste a new one from ', link(p), '.'] };
    } else if (has && !typed && failed[p]) {
      note = { cls: 'is-err', role: 'alert', parts: [failed[p]] };
    } else if (!has && using && using !== p) {
      note = { cls: '', parts: [bold((typed ? 'Save the key' : 'Paste a key') + ' to switch to ' + NAMES[p] + '.'), ' ' + NAMES[using] + ' keeps answering until it is saved. Get one at ', link(p), '.'] };
    } else if (!has) {
      note = { cls: '', parts: [bold((typed ? 'Save the key' : 'Paste a key') + ' to turn the AI on.'), ' Get one at ', link(p), '.'] };
    } else if (tested[p] && !changed) {
      note = { cls: 'is-quiet is-ok', role: 'status', parts: ['The key works.'] };
    } else if (using !== p && savedProvider() !== p) {
      note = { cls: 'is-quiet', parts: ['Saved and ready. ' + NAMES[p] + ' takes over when you save.'] };
    } else {
      note = { cls: 'is-quiet', parts: ['Saved. Replace it with a new key from ', link(p), '.'] };
    }
    var line = box.querySelector('.ai2-note');
    var sig = note.cls + '|' + note.parts.map(function (x) { return typeof x === 'string' ? x : x.textContent; }).join('');
    if (line.getAttribute('data-sig') === sig) return;
    line.setAttribute('data-sig', sig);
    line.className = 'ai2-note' + (note.cls ? ' ' + note.cls : '');
    if (note.role) line.setAttribute('role', note.role); else line.removeAttribute('role');
    line.textContent = '';
    note.parts.forEach(function (x) { line.append(x); });
  }

  /* A change of provider crossfades the two keys, the box easing to the new one's height. */
  var swapTimer = null;
  function showKey(from) {
    var host = $('ai2-key');
    var old = from && host.querySelector('[data-key-of="' + from + '"]');
    var box = host.querySelector('[data-key-of="' + shown + '"]');
    clearTimeout(swapTimer);
    host.querySelectorAll('.ai2-key-in').forEach(function (b) { b.classList.remove('is-in', 'is-out'); });
    host.classList.remove('is-sizing');
    host.style.height = '';
    var swap = old && old !== box && !old.hidden && !reduced() && host.offsetParent !== null;
    var was = swap ? host.offsetHeight : 0;
    host.querySelectorAll('.ai2-key-in').forEach(function (b) { b.hidden = b !== box && !(swap && b === old); });
    if (!swap) return;
    old.classList.add('is-out');
    old.setAttribute('aria-hidden', 'true');
    box.classList.add('is-in');
    var now = box.offsetHeight;
    host.classList.add('is-sizing');
    host.style.height = was + 'px';
    void host.offsetHeight;
    host.style.height = now + 'px';
    swapTimer = setTimeout(function () {
      old.hidden = true;
      old.classList.remove('is-out');
      old.removeAttribute('aria-hidden');
      box.classList.remove('is-in');
      host.classList.remove('is-sizing');
      host.style.height = '';
    }, 280);
  }

  function choose(p, focus) {
    if (p === shown || NAMES[p] === undefined) return;
    var was = shown;
    shown = p;
    writeProvider();
    drawProviders();
    drawKey(p);
    showKey(was);
    drawRows(true);
    if (focus) root.querySelector('.ai2-prov[data-prov="' + p + '"]').focus();
  }

  /* ── Each job's row ── */
  function jobOf(p, job) {
    var f = FIELDS[p][job];
    var m = model(p, ($(f[0]) || {}).value);
    var effort = ($(f[1]) || {}).value;
    return { model: m, effort: nearest(m, effort) };
  }

  function drawRows(animate) {
    root.querySelectorAll('.ai2-row[data-job]').forEach(function (r) {
      var job = r.getAttribute('data-job');
      var j = jobOf(shown, job);
      var v = r.querySelector('[data-v]');
      var mo = r.querySelector('[data-m]');
      var level = EFFORT[j.effort] || EFFORT[MONTH[job].base];
      var name = j.model ? j.model.label : '';
      var cost = j.model ? perMonth(job, j.model, j.effort) : '';
      var was = v.textContent;
      v.textContent = '';
      v.appendChild(bold(name));
      v.appendChild(document.createElement('span')).textContent = ' · ' + level.label + ' thinking';
      mo.textContent = cost;
      r.setAttribute('aria-label', JOBS[job].label + ': ' + name + ', ' + level.label + ' thinking, ' + cost + '. Change');
      if (animate && was !== v.textContent && !reduced()) {
        [v, mo].forEach(function (n) { n.classList.remove('is-new'); void n.offsetWidth; n.classList.add('is-new'); });
      }
    });
  }

  /* ── The limits and extras ── */
  function drawMore() {
    var sum = $('ai2-more-sum');
    if (!sum) return;
    var web = ($('openai_web_search_enabled') || {}).value === 'true';
    sum.textContent = 'Web search ' + (web ? 'on' : 'off') + ' · ' + (($('ai_questions_per_day') || {}).value || '0') +
      ' questions a person · ' + (($('ai_everyone_per_day') || {}).value || '0') + ' calls a day';
  }

  var foldTimer = null;
  function fold(open) {
    var btn = $('ai2-more-btn');
    var more = $('ai2-more');
    if (!btn || !more || (btn.getAttribute('aria-expanded') === 'true') === open) return;
    btn.setAttribute('aria-expanded', String(open));
    clearTimeout(foldTimer);
    if (open) {
      more.classList.remove('is-gone');
      void more.offsetHeight;
      more.classList.remove('is-shut');
      return;
    }
    more.classList.add('is-shut');
    if (reduced()) { more.classList.add('is-gone'); return; }
    foldTimer = setTimeout(function () { more.classList.add('is-gone'); }, 260);
  }

  /* ── The key's button: Save key saves everything, as the bar's Save does; Test asks the provider ── */
  function watchSave(p) {
    var save = $('btn-save');
    function done() {
      if (busy[p] !== 'saving') return;
      busy[p] = '';
      drawKey(p);
    }
    if (!save || !save.disabled) { done(); return; }
    var seen = new MutationObserver(function () {
      if (save.disabled) return;
      seen.disconnect();
      done();
    });
    seen.observe(save, { attributes: true, attributeFilter: ['disabled'] });
  }

  function test(p) {
    var btn = root.querySelector('[data-key-of="' + p + '"] [data-ai-key-btn]');
    busy[p] = 'testing';
    failed[p] = '';
    tested[p] = false;
    drawKey(p);
    var integ = MM.settings.integrations;
    if (p === inUse() && integ) integ.setConnStatus('ai', 'untested', 'Testing…');
    MM.api.post('/api/settings/test/' + p).then(function () {
      refused[p] = false;
      tested[p] = true;
      if (p === inUse() && integ) integ.setConnStatus('ai', 'ok', 'Connected');
      if (integ) integ.announce('ai', NAMES[p] + ': the key works');
      clearTimeout(testedTimer[p]);
      testedTimer[p] = setTimeout(function () { tested[p] = false; drawKey(p); }, 4000);
    }, function (err) {
      var limited = !!err && err.status === 429;
      var refusedNow = !!err && typeof err.error === 'string' && /^auth_failed\b/.test(err.error);
      var label = limited ? 'Rate limited. Try again in a minute.' : MM.api.messageOf(err, NAMES[p] + ' did not answer.');
      refused[p] = refusedNow;
      failed[p] = refusedNow ? '' : label;
      if (p === inUse() && integ) integ.setConnStatus('ai', limited ? 'warn' : refusedNow ? 'refused' : 'err', label);
      if (integ) integ.announce('ai', refusedNow ? NAMES[p] + ' refused this key.' : label);
    }).then(function () {
      var focused = btn && document.activeElement === btn;
      busy[p] = '';
      drawProviders();
      drawKey(p);
      if (focused) btn.focus({ preventScroll: true });
    });
  }

  function onKeyButton(e) {
    var box = e.currentTarget.closest('[data-key-of]');
    var p = box.getAttribute('data-key-of');
    if (busy[p]) return;
    if (e.currentTarget.getAttribute('aria-disabled') === 'true') { input(p).focus(); return; }
    if (e.currentTarget.textContent === 'Test') { test(p); return; }
    busy[p] = 'saving';
    drawKey(p);
    if (sb()) sb().save(e.detail === 0);
    watchSave(p);
  }

  /* ── The chooser of a job's model and effort ── */
  var layer = null;
  var dlg = null;
  var ch = null; // { job, p, model, effort, asked, opener }

  function inDlg(sel) { return dlg.querySelector(sel); }

  function build() {
    layer = document.createElement('div');
    layer.className = 'ai2-chooser';
    layer.innerHTML =
      '<div class="ai2-veil"></div>' +
      '<div class="ai2-dlg" role="dialog" aria-modal="true" aria-labelledby="ai2-dlg-t" aria-describedby="ai2-dlg-d">' +
        '<span class="ai2-grab" aria-hidden="true"></span>' +
        '<header class="ai2-dlg-hd"><h3 id="ai2-dlg-t" tabindex="-1"></h3><p id="ai2-dlg-d"></p></header>' +
        '<div class="ai2-dlg-bd">' +
          '<div class="ai2-models" role="radiogroup" aria-label="Model, most capable first"></div>' +
          '<p class="ai2-fine">Prices are for a million tokens in and out. The monthly figure is an estimate from runs measured on this server.</p>' +
          '<div class="ai2-think">' +
            '<div class="ai2-think-hd" id="ai2-think-lbl">Thinking effort <span>How long it thinks before it answers</span></div>' +
            '<div class="ai2-seg" role="radiogroup" aria-labelledby="ai2-think-lbl"></div>' +
            '<p class="ai2-say" aria-live="polite"></p>' +
          '</div>' +
        '</div>' +
        '<footer class="ai2-dlg-ft"><button type="button" class="btn btn--ghost" data-cancel>Cancel</button>' +
        '<button type="button" class="btn btn--primary" data-done>Done</button></footer>' +
      '</div>';
    document.body.appendChild(layer);
    dlg = layer.querySelector('.ai2-dlg');
    layer.querySelector('.ai2-veil').addEventListener('click', function () { close(false); });
    inDlg('[data-cancel]').addEventListener('click', function () { close(false); });
    inDlg('[data-done]').addEventListener('click', function () { close(true); });
    dlg.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(false); return; }
      if (e.key === 'Enter' && !e.target.closest('[data-cancel]')) { e.preventDefault(); close(true); }
    });
  }

  /* Arrows move the choice along a radio group, as they do in the browser's own. */
  function arrows(group, pick, wrap) {
    var all = Array.prototype.slice.call(group.querySelectorAll('[role="radio"]'));
    all.forEach(function (b, i) {
      b.addEventListener('click', function () { pick(b); });
      b.addEventListener('keydown', function (e) {
        var d = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? -1 : 0;
        if (e.key === 'Home') d = -i; else if (e.key === 'End') d = all.length - 1 - i;
        if (!d) return;
        e.preventDefault();
        var n = wrap ? all[(i + d + all.length) % all.length] : all[Math.max(0, Math.min(all.length - 1, i + d))];
        pick(n);
        n.focus();
      });
    });
  }

  function drawModels() {
    var group = inDlg('.ai2-models');
    var job = ch.job;
    group.innerHTML = models(ch.p).map(function (m) {
      return '<button type="button" class="ai2-model" role="radio" aria-checked="false" tabindex="-1">' + CHECK +
        '<span class="ai2-model-n"></span><span class="ai2-model-b"></span>' +
        '<span class="ai2-model-c"></span><span class="ai2-model-p"></span></button>';
    }).join('');
    models(ch.p).forEach(function (m, i) {
      var b = group.children[i];
      b.setAttribute('data-id', m.id);
      var n = b.querySelector('.ai2-model-n');
      n.textContent = m.label;
      if (m.recommended_for.indexOf(job) !== -1) {
        var tag = document.createElement('span');
        tag.className = 'ai2-tag';
        tag.textContent = 'Recommended';
        n.appendChild(tag);
      }
      b.querySelector('.ai2-model-b').textContent = m.best_for;
      b.querySelector('.ai2-model-p').textContent = per(m.input) + ' in · ' + per(m.output) + ' out';
    });
    arrows(group, function (b) { pickModel(b.getAttribute('data-id')); }, true);
  }

  function drawSeg() {
    var seg = inDlg('.ai2-seg');
    var m = model(ch.p, ch.model);
    var efforts = m ? m.efforts : [];
    if (seg.getAttribute('data-key') !== efforts.join()) {
      seg.setAttribute('data-key', efforts.join());
      seg.style.setProperty('--n', efforts.length);
      seg.innerHTML = '<span class="ai2-seg-thumb" aria-hidden="true"></span>' + efforts.map(function () {
        return '<button type="button" class="ai2-seg-btn" role="radio" aria-checked="false" tabindex="-1"></button>';
      }).join('');
      efforts.forEach(function (e, i) {
        var b = seg.children[i + 1];
        b.setAttribute('data-effort', e);
        b.setAttribute('aria-label', EFFORT[e].label);
        b.textContent = EFFORT[e].seg;
      });
      arrows(seg, function (b) { pickEffort(b.getAttribute('data-effort')); }, false);
    }
    seg.style.setProperty('--i', efforts.indexOf(ch.effort));
    seg.querySelectorAll('.ai2-seg-btn').forEach(function (b) {
      var on = b.getAttribute('data-effort') === ch.effort;
      b.setAttribute('aria-checked', String(on));
      b.tabIndex = on ? 0 : -1;
    });
    var say = inDlg('.ai2-say');
    var n = m ? monthly(m, ch.job, ch.effort) : 0;
    say.textContent = '';
    say.appendChild(bold(EFFORT[ch.effort].label + '.'));
    say.append(' ' + EFFORT[ch.effort].hint + ' ' + (n < 0.005 ? 'Under 1¢ a month.' : 'About ' + money(n) + ' a month.'));
  }

  function markModels() {
    inDlg('.ai2-models').querySelectorAll('.ai2-model').forEach(function (b) {
      var m = model(ch.p, b.getAttribute('data-id'));
      var on = m.id === ch.model;
      b.setAttribute('aria-checked', String(on));
      b.tabIndex = on ? 0 : -1;
      var n = monthly(m, ch.job, nearest(m, ch.asked));
      b.querySelector('.ai2-model-c').textContent = (n < 0.005 ? '' : '~') + money(n) + ' / mo';
    });
  }

  function pickModel(id) {
    ch.model = id;
    ch.effort = nearest(model(ch.p, id), ch.asked);
    drawSeg();
    markModels();
  }
  function pickEffort(e) { ch.effort = e; ch.asked = e; drawSeg(); markModels(); }

  function open(job, opener) {
    if (!dlg) build();
    var j = jobOf(shown, job);
    if (!j.model) return;
    ch = { job: job, p: shown, model: j.model.id, effort: j.effort, asked: j.effort, opener: opener };
    $('ai2-dlg-t').textContent = JOBS[job].label;
    $('ai2-dlg-d').textContent = 'The ' + NAMES[shown] + ' model that ' + JOBS[job].use + '.';
    inDlg('.ai2-seg').removeAttribute('data-key');
    drawModels();
    drawSeg();
    markModels();
    inDlg('.ai2-dlg-bd').scrollTop = 0;
    if (MM.inertPage) MM.inertPage.hold(layer);
    layer.querySelector('.ai2-veil').classList.add('on');
    dlg.classList.add('on');
    var on = inDlg('.ai2-model[aria-checked="true"]');
    if (on) on.focus({ preventScroll: true });
  }

  function close(keep) {
    if (!ch) return;
    var c = ch;
    ch = null;
    layer.querySelector('.ai2-veil').classList.remove('on');
    dlg.classList.remove('on');
    if (MM.inertPage) MM.inertPage.release(layer);
    if (keep) {
      var f = FIELDS[c.p][c.job];
      var changed = $(f[0]).value !== c.model || $(f[1]).value !== c.effort;
      $(f[0]).value = c.model;
      $(f[1]).value = c.effort;
      if (changed) {
        drawRows(true);
        if (sb()) sb().markDirty();
      }
    }
    if (c.opener) c.opener.focus({ preventScroll: true });
  }

  /* ── Drawing it all ── */
  function draw() {
    drawProviders();
    PROVIDERS.forEach(drawKey);
    drawRows(false);
    drawMore();
  }

  function init() {
    root = $('ai2');
    if (!root) return;
    try { data = JSON.parse($('ai2-data').textContent); } catch (_e) { /* the card draws no models */ }
    PROVIDERS.forEach(function (p) { refused[p] = !!(data.refused && data.refused[p]); });
    shown = $('ai_provider').value === 'anthropic' ? 'anthropic' : 'openai';
    written = $('ai_provider').value;

    MM.settings.providers.bind(root.querySelector('.ai2-provs'), choose);
    PROVIDERS.forEach(function (p) {
      var el = input(p);
      if (!el) return;
      el.addEventListener('input', function () {
        tested[p] = false;
        failed[p] = '';
        writeProvider();
        drawKey(p);
      });
      el.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' && typedKey(p) && sb()) { e.preventDefault(); sb().save(false); }
      });
      var btn = root.querySelector('[data-key-of="' + p + '"] [data-ai-key-btn]');
      btn.addEventListener('click', onKeyButton);
    });
    root.querySelectorAll('.ai2-row[data-job]').forEach(function (r) {
      r.addEventListener('click', function () { open(r.getAttribute('data-job'), r); });
    });
    var more = $('ai2-more-btn');
    if (more) more.addEventListener('click', function () { fold(more.getAttribute('aria-expanded') !== 'true'); });
    ['ai_questions_per_day', 'ai_everyone_per_day'].forEach(function (id) {
      var n = $(id);
      if (n) n.addEventListener('input', drawMore);
    });
    // The estimate follows the numbers of the AI features card and the weekly email's days.
    ['input', 'change'].forEach(function (type) {
      document.addEventListener(type, function (e) {
        var id = e.target && e.target.id;
        if (id && (id in USE || id === 'scan_day')) drawRows(false);
      });
    });
    var web = $('ai-web');
    // After toggles.js, which flips the switch on its own element first.
    if (web) ['click', 'keydown'].forEach(function (type) { web.addEventListener(type, function () { drawMore(); drawRows(false); }); });
    draw();
  }

  MM.settings.ai = {
    init: init,
    inUse: inUse,
    name: function (p) { return NAMES[p] || ''; },
    monthly: monthly,

    estimate: function () {
      if (!root) return null;
      var picks = jobOf(shown, 'picks');
      var search = jobOf(shown, 'search');
      if (!picks.model || !search.model) return null;
      return {
        picks: monthly(picks.model, 'picks', picks.effort),
        search: monthly(search.model, 'search', search.effort),
        picksMost: monthly(picks.model, 'picks', picks.effort, true),
        searchMost: monthly(search.model, 'search', search.effort, true),
        provider: shown,
        web: webOn(),
      };
    },

    conn: function (tone, label) {
      conn = tone;
      var p = inUse();
      if (p && tone === 'refused') refused[p] = true;
      if (p && tone === 'ok') refused[p] = false;
      if (p) failed[p] = tone === 'err' || tone === 'warn' ? label || '' : '';
      if (p && fresh === p && tone !== 'untested') {
        if (tone === 'refused' && window.UIFeedback) window.UIFeedback.error(NAMES[p] + ' refused that key.');
        fresh = '';
      }
      if (root) { drawProviders(); if (p) drawKey(p); }
    },

    saved: function (keys) {
      if (!root) return;
      var was = written;
      PROVIDERS.forEach(function (p) {
        if (keys.indexOf(p + '_api_key') === -1) return;
        refused[p] = false;
        failed[p] = '';
        tested[p] = false;
        busy[p] = '';
        if (p === inUse()) fresh = p;
      });
      var now = inUse();
      if (keys.indexOf('ai_provider') !== -1 && now && window.UIFeedback) {
        window.UIFeedback.success('Saved. ' + NAMES[now] + ' now answers picks and search.');
      }
      if (was !== null) writeProvider();
      draw();
    },

    sync: function (all) {
      if (!root) return;
      var value = $('ai_provider').value === 'anthropic' ? 'anthropic' : 'openai';
      var from = shown;
      if (all || value !== written) shown = value;
      PROVIDERS.forEach(function (p) { if (busy[p] === 'saving') busy[p] = ''; });
      written = $('ai_provider').value;
      draw();
      if (from !== shown) showKey(from);
    },

    showField: function (field) {
      if (MM.settings.aiOptions) MM.settings.aiOptions.showField(field);
      if (!root || !field || !root.contains(field)) return;
      if (field.closest('#ai2-more')) fold(true);
      var box = field.closest('[data-key-of]');
      if (box) choose(box.getAttribute('data-key-of'));
    },
  };
})();
