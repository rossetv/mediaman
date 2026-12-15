/**
 * settings/providers.js — the provider cards of the AI and Email cards (_components.html prov_cards).
 *
 * Responsibilities:
 *   - Each card's look of being chosen, its place in the tab order, and its state: a dot and a word
 *   - Choosing by a click, and by the arrow keys from one card to the next, round at the ends
 *
 * Exposes:
 *   MM.settings.providers.draw(group, chosen, stateOf) — stateOf(value) gives { text, cls }
 *   MM.settings.providers.bind(group, choose) — choose(value, focus) is the card's module's own
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var STEP = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 };

  function cards(group) { return Array.prototype.slice.call(group.querySelectorAll('.ai2-prov')); }

  MM.settings.providers = {
    draw: function (group, chosen, stateOf) {
      cards(group).forEach(function (b) {
        var p = b.getAttribute('data-prov');
        var on = p === chosen;
        b.setAttribute('aria-checked', String(on));
        b.tabIndex = on ? 0 : -1;
        var st = stateOf(p);
        var el = b.querySelector('.ai2-prov-st');
        el.className = 'ai2-prov-st' + (st.cls ? ' ' + st.cls : '');
        if (el.textContent !== st.text) {
          el.textContent = '';
          el.appendChild(document.createElement('i'));
          el.appendChild(document.createElement('span')).textContent = st.text;
        }
        b.setAttribute('aria-label', b.getAttribute('data-name') + ': ' + st.text.replace(' · ', ', '));
      });
    },

    bind: function (group, choose) {
      var all = cards(group);
      all.forEach(function (b, i) {
        b.addEventListener('click', function () { choose(b.getAttribute('data-prov')); });
        b.addEventListener('keydown', function (e) {
          var step = STEP[e.key];
          if (!step || e.altKey || e.shiftKey || e.ctrlKey || e.metaKey) return;
          e.preventDefault();
          choose(all[(i + step + all.length) % all.length].getAttribute('data-prov'), true);
        });
      });
    },
  };
})();
