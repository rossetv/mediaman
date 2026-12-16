/**
 * settings/ai_options.js — the numbers of the AI features card in General.
 *
 * Responsibilities:
 *   - Each stepper (− value +): its buttons, its keys (arrows, Page Up / Down, Home / End), a typed
 *     number held to its min and max once it is left, its unit in words and its Reset to the default
 *   - How often new picks are made: daily, every 3 days or weekly, a choice of three held in #ai_picks_every_days
 *   - More settings, the fold every number sits in: it opens and shuts smoothly, and a save refused
 *     for a number in it opens it
 *   - The picks shut while AI recommendations is off; search stays, as it works without them
 *   - The line of when new picks are made, from that choice
 *   - The line of what a month of these settings costs, from MM.settings.ai.estimate()
 *
 * Every change of a number is an `input` event, as typing is, so the save bar and the AI card hear it.
 *
 * Cross-module dependencies:
 *   MM.settings.ai.estimate() (settings/ai.js) — a month's cost of picks and of search
 *   MM.dom.fold (core/dom.js) — opens and shuts More settings
 *
 * Exposes:
 *   MM.settings.aiOptions.init()
 *   MM.settings.aiOptions.sync() — savebar.js: the values were put back
 *   MM.settings.aiOptions.showField(field) — settings/ai.js: a field a save refused is brought into view
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var PAGE = 5;
  var root = null;
  var foldTimers = [];
  var openMore = null;

  function $(id) { return document.getElementById(id); }
  function reduced() { return window.matchMedia('(prefers-reduced-motion: reduce)').matches; }
  function fields() { return Array.prototype.slice.call(document.querySelectorAll('.aio-step-v')); }
  function bound(el, name) { return parseInt(el.getAttribute(name), 10); }
  function clamp(el, n) { return Math.min(bound(el, 'max'), Math.max(bound(el, 'min'), n)); }
  function numberOf(el) { var n = parseInt(el.value, 10); return isNaN(n) ? null : n; }

  /* The buttons at the ends of the range, the unit's words and the Reset, as the value stands. */
  function draw(el) {
    var n = numberOf(el);
    var step = el.closest('.aio-step');
    step.querySelector('[data-aio-by="-1"]').disabled = n !== null && n <= bound(el, 'min');
    step.querySelector('[data-aio-by="1"]').disabled = n !== null && n >= bound(el, 'max');
    var unit = $(el.id + '-unit');
    if (unit) {
      var off = unit.getAttribute('data-off');
      unit.textContent = off && n === 0 ? off : unit.getAttribute(n === 1 ? 'data-one' : 'data-many');
    }
    var reset = document.querySelector('[data-aio-reset="' + el.id + '"]');
    if (reset) reset.hidden = n === parseInt(el.getAttribute('data-default'), 10);
  }

  /* Sets *el* to *n*, held to its range, as typing would. */
  function set(el, n) {
    var next = clamp(el, n);
    var was = numberOf(el);
    if (String(next) === el.value) { draw(el); return; }
    el.value = String(next);
    if (was !== null && !reduced()) {
      el.style.setProperty('--aio-tick', next > was ? '6px' : '-6px');
      el.classList.remove('is-tick');
      void el.offsetWidth;
      el.classList.add('is-tick');
    }
    el.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function step(el, by) {
    var n = numberOf(el);
    set(el, (n === null ? parseInt(el.getAttribute('data-default'), 10) : n) + by);
  }

  /* A number typed outside its range, or none, becomes the nearest it may be once it is left. */
  function settle(el) {
    var n = numberOf(el);
    if (n === null) set(el, parseInt(el.getAttribute('data-default'), 10));
    else if (n !== clamp(el, n) || String(n) !== el.value) set(el, n);
  }

  function onKey(e) {
    var el = e.target;
    var keys = { ArrowUp: 1, ArrowDown: -1, PageUp: PAGE, PageDown: -PAGE };
    if (e.key in keys) { e.preventDefault(); step(el, keys[e.key]); return; }
    if (e.key === 'Home') { e.preventDefault(); set(el, bound(el, 'min')); return; }
    if (e.key === 'End') { e.preventDefault(); set(el, bound(el, 'max')); return; }
    if (e.key === 'Enter') settle(el);
  }

  /* ── The picks, above More settings and in it, shut while AI recommendations is off ── */
  function drawPicks() {
    var input = $('suggestions_enabled');
    if (!input) return;
    var on = input.value !== 'false';
    [$('aio-picks'), $('aio-picks-more')].forEach(function (group, i) {
      if (!group || group.classList.contains('is-shut') !== on) return;
      group.inert = !on;
      clearTimeout(foldTimers[i]);
      if (on) {
        group.classList.remove('is-gone');
        void group.offsetHeight;
        group.classList.remove('is-shut');
        return;
      }
      group.classList.add('is-shut');
      if (reduced()) { group.classList.add('is-gone'); return; }
      foldTimers[i] = setTimeout(function () { group.classList.add('is-gone'); }, 260);
    });
  }

  /* ── How often new picks are made: the choice and the line that says it ── */
  function everyDays() {
    var n = parseInt(($('ai_picks_every_days') || {}).value, 10);
    return n === 3 || n === 7 ? n : 1;
  }

  function drawEvery() {
    var seg = root.querySelector('.aio-seg');
    if (!seg) return;
    var buttons = Array.prototype.slice.call(seg.querySelectorAll('[data-aio-every]'));
    buttons.forEach(function (b, i) {
      var on = parseInt(b.getAttribute('data-aio-every'), 10) === everyDays();
      b.setAttribute('aria-checked', String(on));
      b.tabIndex = on ? 0 : -1;
      if (on) seg.style.setProperty('--i', i);
    });
  }

  function choose(days) {
    var el = $('ai_picks_every_days');
    if (!el || String(days) === el.value) return;
    el.value = String(days);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function bindEvery() {
    var seg = root.querySelector('.aio-seg');
    if (!seg) return;
    var all = Array.prototype.slice.call(seg.querySelectorAll('[data-aio-every]'));
    all.forEach(function (b, i) {
      b.addEventListener('click', function () { choose(b.getAttribute('data-aio-every')); });
      b.addEventListener('keydown', function (e) {
        var d = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? -1 : 0;
        if (e.key === 'Home') d = -i; else if (e.key === 'End') d = all.length - 1 - i;
        if (!d) return;
        e.preventDefault();
        var n = all[Math.max(0, Math.min(all.length - 1, i + d))];
        choose(n.getAttribute('data-aio-every'));
        n.focus();
      });
    });
  }

  function drawWhen() {
    var line = $('aio-when');
    var words = line && line.querySelector('span');
    if (!words) return;
    var every = everyDays();
    words.textContent = every === 7 ? 'New picks are made once a week for each person.'
      : 'New picks are made ' + (every === 1 ? 'each day' : 'every 3 days') +
        ' for anyone whose watching changed, and at least once a week.';
  }

  /* ── A month of these settings ── */
  function money(n) { return n < 0.005 ? 'under 1¢' : n < 10 ? '$' + n.toFixed(2) : '$' + Math.round(n); }

  function drawCost() {
    var line = $('aio-cost');
    var ai = MM.settings.ai;
    var cost = ai && ai.estimate ? ai.estimate() : null;
    if (!line) return;
    line.textContent = '';
    if (!cost) return;
    var picks = ($('suggestions_enabled') || {}).value !== 'false';
    var search = cost.searchMost > 0;
    function fig(n) { var b = document.createElement('b'); b.textContent = money(n); return b; }
    if (!picks && !search) { line.append('With these settings, nothing: picks and the AI in search are off.'); return; }
    if (picks && search) line.append('With these settings, about ', fig(cost.picks + cost.search), ' a month: ', money(cost.picks), ' for picks and ', money(cost.search), ' for search.');
    else if (picks) line.append('With these settings, about ', fig(cost.picks), ' a month for picks. The AI in search is off.');
    else line.append('With these settings, about ', fig(cost.search), ' a month for search.');
    var all = parseInt(root.getAttribute('data-people'), 10);
    var got = parseInt(root.getAttribute('data-picks-people'), 10);
    if (picks && got >= 0 && got < all) {
      var whom = 'who used mediaman in the last 14 days and have played at least 5 titles.';
      line.append(got ? ' Picks are priced for ' + got + ' of the ' + all + ' people: those ' + whom
        : ' No one gets picks yet: they go to people ' + whom);
    }
    var most = (picks ? cost.picksMost : 0) + (search ? cost.searchMost : 0);
    var more = document.createElement('span');
    more.className = 'aio-cost-most';
    var words = ' if everyone uses every daily question' + (picks ? ' and refresh' : '');
    // Claude's searches in a run have a cap; OpenAI's have none, so its most is a guess.
    if (!picks || !cost.web) more.textContent = ' At most ' + money(most) + words + '.';
    else if (cost.provider === 'anthropic') more.textContent = ' At most ' + money(most) + words + ', web searches included.';
    else more.textContent = ' At most about ' + money(most) + words + ', with 10 web searches a scan: OpenAI sets no limit on them.';
    line.append(more);
  }

  function drawAll() {
    fields().forEach(draw);
    drawPicks();
    drawEvery();
    drawWhen();
    drawCost();
  }

  function init() {
    root = $('aio');
    if (!root) return;
    fields().forEach(function (el) {
      var box = el.closest('.aio-step');
      box.querySelectorAll('[data-aio-by]').forEach(function (b) {
        b.addEventListener('click', function () { step(el, parseInt(b.getAttribute('data-aio-by'), 10)); });
      });
      el.addEventListener('keydown', onKey);
      el.addEventListener('change', function () { settle(el); });
      // A number past the most it may be is held there at once; one under the least may be the start of one typed.
      el.addEventListener('input', function () {
        var n = numberOf(el);
        if (n !== null && n > bound(el, 'max')) set(el, n);
        draw(el);
      });
      // Pressing a button keeps the focus where it was, as a field's own arrows do.
      box.addEventListener('mousedown', function (e) { if (e.target.closest('[data-aio-by]')) e.preventDefault(); });
    });
    document.querySelectorAll('[data-aio-reset]').forEach(function (b) {
      b.addEventListener('click', function () {
        var el = $(b.getAttribute('data-aio-reset'));
        set(el, parseInt(el.getAttribute('data-default'), 10));
        el.focus();
      });
    });
    bindEvery();
    var more = $('aio-more');
    // Served shut; shut again here, as a browser may bring back the state it was left in.
    if (more) more.open = false;
    if (more && MM.dom && MM.dom.fold) openMore = MM.dom.fold(more, $('aio-more-toggle'));
    // On the document, so the switch has flipped and the AI card drawn its rows by the time these are drawn.
    ['input', 'change'].forEach(function (type) {
      document.addEventListener(type, function (e) {
        var id = e.target && e.target.id;
        if (id === 'ai_picks_every_days') { drawEvery(); drawWhen(); }
        drawCost();
      });
    });
    ['click', 'keydown'].forEach(function (type) {
      document.addEventListener(type, function (e) {
        if (e.target && e.target.closest && e.target.closest('[data-target="suggestions_enabled"]')) { drawPicks(); drawCost(); }
        else if (e.target && e.target.closest && e.target.closest('.ai2-dlg, .ai2-prov, [data-target="openai_web_search_enabled"]')) drawCost();
      });
    });
    drawAll();
  }

  MM.settings.aiOptions = {
    init: init,
    sync: function () { if (root) drawAll(); },
    showField: function (field) {
      var more = field && field.closest && field.closest('#aio-more');
      if (!more) return;
      if (openMore) openMore(); else more.open = true;
    },
  };
})();
