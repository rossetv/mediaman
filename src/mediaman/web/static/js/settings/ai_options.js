/**
 * settings/ai_options.js — the numbers of the AI section of Settings.
 *
 * Responsibilities:
 *   - Each stepper (− value +): its buttons, its keys (arrows, Page Up / Down, Home / End), a typed
 *     number held to its min and max once it is left, its unit in words and, where it has one, its Reset
 *   - How often new picks are made: daily, every 3 days or weekly, a choice of three held in #ai_picks_every_days
 *   - More for picks and More for search: they open and shut smoothly, and a save refused for a number
 *     in one opens it
 *   - The picks' settings shut while AI recommendations is off; search stays, as it works without them
 *   - What a month of these settings costs, from MM.settings.ai.estimate()
 *
 * Every change of a number is an `input` event, as typing is, so the save bar and the AI card hear it.
 *
 * Cross-module dependencies:
 *   MM.settings.ai.estimate() (settings/ai.js) — a month's cost of picks and of search
 *   MM.dom.fold (core/dom.js) — opens and shuts the two folds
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
  var foldTimer = null;
  var openers = {};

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

  /* The default a Reset offers; a number with no Reset goes back to what is saved. */
  function emptied(el) {
    var sb = MM.settings.savebar;
    var saved = document.querySelector('[data-aio-reset="' + el.id + '"]') ? NaN
      : parseInt(sb && sb.savedValue ? sb.savedValue(el.id) : el.defaultValue, 10);
    return isNaN(saved) ? parseInt(el.getAttribute('data-default'), 10) : saved;
  }

  /* A number typed outside its range becomes the nearest it may be once it is left. */
  function settle(el) {
    var n = numberOf(el);
    if (n === null) set(el, emptied(el));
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

  /* ── The picks' settings, shut while AI recommendations is off ── */
  function drawPicks() {
    var input = $('suggestions_enabled');
    if (!input) return;
    var on = input.value !== 'false';
    var groups = Array.prototype.slice.call(root.querySelectorAll('.aio-fold'));
    if (!groups.length || groups[0].classList.contains('is-shut') !== on) return;
    function each(fn) { groups.forEach(fn); }
    each(function (g) { g.inert = !on; });
    clearTimeout(foldTimer);
    if (on) {
      each(function (g) { g.classList.remove('is-gone'); });
      void groups[0].offsetHeight;
      each(function (g) { g.classList.remove('is-shut'); });
      return;
    }
    each(function (g) { g.classList.add('is-shut'); });
    function gone() { each(function (g) { g.classList.add('is-gone'); }); }
    if (reduced()) { gone(); return; }
    foldTimer = setTimeout(gone, 260);
  }

  /* ── How often new picks are made ── */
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
    function put(cls, text) {
      var el = document.createElement('div');
      el.className = cls;
      el.textContent = text;
      line.append(el);
      return el;
    }
    var total = (picks ? cost.picks : 0) + (search ? cost.search : 0);
    put('setg-row-lbl', picks || search ? 'With these settings, about ' + money(total) + ' a month'
      : 'With these settings, nothing');
    if (!picks && !search) { put('setg-row-sub', 'Picks and the AI in search are off.'); return; }
    var sub = put('setg-row-sub', picks && search ? money(cost.picks) + ' for picks and ' + money(cost.search) + ' for search.'
      : picks ? 'For picks. The AI in search is off.' : 'For search.');
    var all = parseInt(root.getAttribute('data-people'), 10);
    var got = parseInt(root.getAttribute('data-picks-people'), 10);
    if (picks && got >= 0 && got < all) {
      var whom = 'who used mediaman in the last 14 days and have played at least 5 titles.';
      sub.append(got ? ' Picks are priced for ' + got + ' of the ' + all + ' people: those ' + whom
        : ' No one gets picks yet: they go to people ' + whom);
    }
    var most = (picks ? cost.picksMost : 0) + (search ? cost.searchMost : 0);
    sub.append(' At most ' + money(most) + ' if everyone uses every daily question' + (picks ? ' and refresh' : '') + '.');
  }

  function drawAll() {
    fields().forEach(draw);
    drawPicks();
    drawEvery();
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
    ['aio-more', 'aio-more-search'].forEach(function (id) {
      var more = $(id);
      if (!more) return;
      // Served shut; shut again here, as a browser may bring back the state it was left in.
      more.open = false;
      if (MM.dom && MM.dom.fold) openers[id] = MM.dom.fold(more, more.querySelector('summary'));
    });
    // On the document, so the switch has flipped and the AI card drawn its rows by the time these are drawn.
    ['input', 'change'].forEach(function (type) {
      document.addEventListener(type, function (e) {
        var id = e.target && e.target.id;
        if (id === 'ai_picks_every_days') drawEvery();
        drawCost();
      });
    });
    ['click', 'keydown'].forEach(function (type) {
      document.addEventListener(type, function (e) {
        if (e.target && e.target.closest && e.target.closest('[data-target="suggestions_enabled"]')) { drawPicks(); drawCost(); }
        else if (e.target && e.target.closest && e.target.closest('.ai2-dlg, .ai2-prov')) drawCost();
      });
    });
    drawAll();
  }

  MM.settings.aiOptions = {
    init: init,
    sync: function () { if (root) drawAll(); },
    showField: function (field) {
      var more = field && field.closest && field.closest('.aio-more');
      if (!more) return;
      if (openers[more.id]) openers[more.id](); else more.open = true;
    },
  };
})();
