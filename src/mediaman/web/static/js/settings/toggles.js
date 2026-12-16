/**
 * settings/toggles.js — page-wide widget wiring.
 *
 * Responsibilities:
 *   - Toggle switches (`<span data-toggle>` mirrors to a hidden `<input>`)
 *   - Integration-card collapse/expand (`<[data-intg-toggle]>` headers, `.intg-fold` buttons)
 *   - Secret fields (`.inp-secret`): Saved, Replace, Remove, Undo, Cancel, and Show flipping type=password
 *   - The fold of what the AI recommendations send to the AI provider
 *
 * Cross-module dependencies:
 *   MM.settings.overview.paintSideLine — repaints the side list's line about the switches
 *   MM.dom.fold                     — opens and shuts that fold
 *   MM.settings.rows                — folds an integration card's body open and shut
 *   MM.settings.savebar.markDirty   — invoked when a toggle flips so the
 *                                     savebar appears.
 *
 * Exposes:
 *   MM.settings.toggles.init()
 *   MM.settings.toggles.sync()   — redraws switches and secret fields from their inputs
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  function markDirty() {
    if (MM.settings.savebar && MM.settings.savebar.markDirty) {
      MM.settings.savebar.markDirty();
    }
  }

  // A switch with `data-enables` leaves the field it names usable only while it is on.
  function enable(node, on) {
    var field = document.getElementById(node.getAttribute('data-enables'));
    if (field) field.disabled = !on;
  }

  // The side list's line about the switch follows it, as it is turned and as Discard puts it back.
  function paintSideLine() {
    if (MM.settings.overview && MM.settings.overview.paintSideLine) MM.settings.overview.paintSideLine();
  }

  function wireToggleSwitches() {
    function toggle(node) {
      if (node.getAttribute('aria-disabled') === 'true') return;
      var on = !node.classList.contains('on');
      node.classList.toggle('on', on);
      node.setAttribute('aria-checked', on ? 'true' : 'false');
      enable(node, on);
      var target = node.getAttribute('data-target');
      if (target) {
        var input = document.getElementById(target);
        if (input) {
          var onVal = node.getAttribute('data-on-value') || 'true';
          var offVal = node.getAttribute('data-off-value') || 'false';
          input.value = on ? onVal : offVal;
        }
      }
      markDirty();
      paintSideLine();
    }
    document.querySelectorAll('.setg-pg [data-toggle]').forEach(function (n) {
      n.addEventListener('click', function () { toggle(n); });
      n.addEventListener('keydown', function (e) {
        if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); toggle(n); }
      });
    });
  }

  // Safari puts an old value back in a hidden input on the way back to the page, but not the switch drawn from it.
  function readSwitches() {
    document.querySelectorAll('.setg-pg [data-toggle]').forEach(function (node) {
      var input = document.getElementById(node.getAttribute('data-target'));
      if (!input) return;
      input.value = node.classList.contains('on')
        ? node.getAttribute('data-on-value') || 'true'
        : node.getAttribute('data-off-value') || 'false';
    });
  }

  // Redraw each switch from its hidden input, after Discard puts the values back.
  // Each secret field's redraw, run after the save bar puts values back or saves them.
  var drawers = [];

  function sync() {
    drawers.forEach(function (draw) { draw(); });
    document.querySelectorAll('.setg-pg [data-toggle]').forEach(function (node) {
      var input = document.getElementById(node.getAttribute('data-target'));
      if (!input) return;
      var on = input.value === (node.getAttribute('data-on-value') || 'true');
      node.classList.toggle('on', on);
      node.setAttribute('aria-checked', on ? 'true' : 'false');
      enable(node, on);
    });
    paintSideLine();
  }

  function wireIntegrationCards() {
    function toggleIntg(hd) {
      var card = hd.closest('.intg-card');
      var btn = hd.querySelector('.intg-fold');
      if (!card || !btn) return;
      var body = document.getElementById(btn.getAttribute('aria-controls'));
      var expanded = card.classList.toggle('is-collapsed');
      var isOpen = !expanded;
      btn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
      if (body) {
        if (isOpen) MM.settings.rows.open(body); else MM.settings.rows.close(body);
      }
    }
    // Each body folds like the inline forms, which need an inner wrapper to fold into.
    document.querySelectorAll('.setg-pg .intg-card-bd').forEach(function (body) {
      var inner = document.createElement('div');
      inner.className = 'setg-fold-inner';
      while (body.firstChild) inner.appendChild(body.firstChild);
      // The list's rows carry only the answer; Test sits at the foot of the open card.
      var card = body.closest('.intg-card');
      var test = card && card.querySelector('.intg-card-hd [data-test-service]');
      if (test) {
        var acts = document.createElement('div');
        acts.className = 'intg-acts';
        acts.appendChild(test);
        inner.appendChild(acts);
      }
      body.appendChild(inner);
      body.classList.add('setg-fold');
    });
    // The fold's button takes Enter and Space itself; its click comes up through the header.
    document.querySelectorAll('.setg-pg [data-intg-toggle]').forEach(function (hd) {
      hd.addEventListener('click', function (e) {
        if (e.target.closest('.btn-test')) return;
        if (e.target.closest('.conn'))     return;
        toggleIntg(hd);
      });
    });
  }

  function wireSecretReveals() {
    document.querySelectorAll('.setg-pg .inp-reveal').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        var id = btn.getAttribute('data-reveal-target');
        var input = id ? document.getElementById(id) : btn.parentElement.querySelector('input');
        if (!input) return;
        var hidden = input.type === 'password';
        var word = hidden ? 'Hide' : 'Show';
        var name = input.getAttribute('aria-label');
        input.type = hidden ? 'text' : 'password';
        btn.textContent = word;
        if (name) btn.setAttribute('aria-label', word + ' ' + name);
      });
    });
  }

  // The server sends '****' for a stored secret and keeps the secret when it is sent back.
  var MASK = '****';

  function valueProperty(el) {
    for (var o = Object.getPrototypeOf(el); o; o = Object.getPrototypeOf(o)) {
      var own = Object.getOwnPropertyDescriptor(o, 'value');
      if (own && own.get) return own;
    }
    return null;
  }

  function wireSecret(wrap) {
    var input = wrap.querySelector('input');
    var reveal = wrap.querySelector('.inp-reveal');
    var replace = wrap.querySelector('.inp-replace');
    var field = input && valueProperty(input);
    if (!field) return;
    var undo = wrap.querySelector('.inp-undo');
    var served = wrap.classList.contains('is-saved');
    function typed() { return field.get.call(input); }
    // What was last saved, which the save bar knows once it is up.
    function stored() {
      var bar = MM.settings.savebar;
      var v = bar && bar.savedValue ? bar.savedValue(input.id) : undefined;
      return (v === undefined ? input.defaultValue : v) === MASK;
    }
    // Show stands only beside what is typed; a stored secret emptied stands as removed.
    function draw() {
      var text = typed();
      var kept = stored();
      if (!text) conceal();
      wrap.classList.toggle('is-typed', !!text);
      wrap.classList.toggle('is-removed', kept && !text && !wrap.classList.contains('is-saved'));
      input.setAttribute('placeholder', input.getAttribute(kept ? 'data-replace-placeholder' : 'data-placeholder') || '');
    }
    function conceal() {
      input.type = 'password';
      reveal.textContent = 'Show';
      var name = input.getAttribute('aria-label');
      if (name) reveal.setAttribute('aria-label', 'Show ' + name);
    }
    function swap() {
      wrap.classList.remove('is-swapped');
      void wrap.offsetWidth;
      wrap.classList.add('is-swapped');
    }
    function edited() { input.dispatchEvent(new Event('input', { bubbles: true })); }
    // Every script reads and writes the field by its value, as the save bar does: '****' while
    // the stored secret stands, so the mask itself never goes into the input.
    Object.defineProperty(input, 'value', {
      configurable: true,
      get: function () {
        var text = typed();
        return wrap.classList.contains('is-saved') && !text.trim() ? MASK : text;
      },
      set: function (v) {
        var text = String(v);
        if (text === MASK || text === '') {
          field.set.call(input, '');
          conceal();
          wrap.classList.toggle('is-saved', text === MASK);
          wrap.classList.remove('is-replacing');
          draw();
          return;
        }
        field.set.call(input, text);
        if (wrap.classList.contains('is-saved')) wrap.classList.add('is-replacing');
        draw();
      },
    });
    Object.defineProperty(input, 'defaultValue', {
      configurable: true,
      get: function () { return served ? MASK : ''; },
    });
    // A browser going back to the page may put back what was typed under the saved state.
    if (served) field.set.call(input, '');
    draw();
    drawers.push(draw);

    // Autofill writes the input past the setter: what it wrote is shown, as it is what a save sends.
    input.addEventListener('input', function () {
      if (typed() && wrap.classList.contains('is-saved')) wrap.classList.add('is-replacing');
      draw();
    });
    replace.addEventListener('click', function () {
      wrap.classList.add('is-replacing');
      swap();
      input.focus();
    });
    wrap.querySelector('.inp-cancel').addEventListener('click', function () {
      input.value = MASK;
      swap();
      edited();
      replace.focus();
    });
    wrap.querySelector('.inp-remove').addEventListener('click', function () {
      input.value = '';
      swap();
      edited();
      undo.focus();
    });
    undo.addEventListener('click', function () {
      input.value = MASK;
      swap();
      edited();
      replace.focus();
    });
  }

  function wireSecrets() {
    wireSecretReveals();
    document.querySelectorAll('.setg-pg .inp-secret').forEach(wireSecret);
  }

  function init() {
    wireToggleSwitches();
    readSwitches();
    window.addEventListener('pageshow', function () { if (!MM.you || MM.you.shown('settings')) readSwitches(); });
    wireIntegrationCards();
    wireSecrets();
    var more = document.getElementById('setg-ai-more');
    if (more) MM.dom.fold(more, document.getElementById('setg-ai-more-toggle'));
  }

  MM.settings.toggles = {
    init: init,
    sync: sync,
  };
})();
