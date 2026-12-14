/**
 * settings/setup-checklist.js — the "Finish setting up" card on Overview.
 *
 * Reads /api/setup/state and lists each setup step with its state. A step still to do, or
 * skipped, links to /setup/<step>?single=1, which sets it up on its own and comes back.
 * The card stays hidden for anyone the answer holds no progress for. Once every step is done
 * it says "All set" the first time it is shown in this browser, and stays hidden after that.
 *
 * Loaded with the Settings pane, after the pane is in the page.
 *
 * Cross-module dependencies:
 *   MM.api  (core/api.js), MM.dom.el (core/dom.js)
 *
 * Exposes:
 *   MM.settings.setupChecklist.render(card, progress)
 *   MM.settings.setupChecklist.mount()
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var ALL_SET_SEEN = 'mm.setup.allSetSeen';

  var STEPS = {
    account: ['Admin account', 'Who signs in and looks after mediaman.'],
    plex: ['Plex', 'Where your films and shows are.'],
    libraries: ['Libraries', 'Which of them mediaman looks after.'],
    apps: ['Download apps', 'Radarr, Sonarr or NZBGet, to fetch what people ask for.'],
    email: ['Email', 'The weekly email, and word that a download is ready.'],
    address: ['Web address', 'The address links in emails and on TVs point to.']
  };

  function stored(write) {
    try {
      if (write === undefined) return window.localStorage.getItem(ALL_SET_SEEN) !== null;
      if (write) window.localStorage.setItem(ALL_SET_SEEN, '1');
      else window.localStorage.removeItem(ALL_SET_SEEN);
    } catch (e) { /* no storage: "All set" shows each time */ }
    return false;
  }

  function tile(card, name) {
    var holder = card.querySelector('[data-tile="' + name + '"]');
    var glyph = holder && holder.firstElementChild;
    return glyph ? glyph.cloneNode(true) : null;
  }

  function render(card, progress) {
    var steps = ((progress && progress.steps) || []).filter(function (s) { return STEPS[s.name]; });
    var done = steps.filter(function (s) { return s.state === 'done'; }).length;
    var allSet = steps.length > 0 && done === steps.length;
    if (!steps.length || (allSet && stored())) {
      card.hidden = true;
      return;
    }
    // A step undone later brings the card back, and "All set" is said again once it is done.
    stored(allSet);
    var el = MM.dom.el;
    var count = card.querySelector('[data-setup-count]');
    card.querySelector('[data-setup-title]').textContent = allSet ? 'All set' : 'Finish setting up';
    count.textContent = allSet ? 'Everything is connected. This card goes away next time.' : done + ' of ' + steps.length + ' done';
    var bar = card.querySelector('[data-setup-bar]');
    bar.max = steps.length;
    bar.value = done;
    bar.setAttribute('aria-label', done + ' of ' + steps.length + ' done');
    var list = card.querySelector('[data-setup-steps]');
    list.textContent = '';
    list.hidden = allSet;
    steps.forEach(function (s) {
      var words = STEPS[s.name];
      var ok = s.state === 'done';
      var end = ok
        ? el('span', 'setup-card-tick', [MM.dom.icon('i-check'), 'Done'])
        : el('a', 'btn btn--primary btn--sm', 'Set up',
            { href: '/setup/' + s.name + '?single=1', 'aria-label': 'Set up ' + words[0] });
      list.appendChild(el('li', 'setup-card-row' + (ok ? ' is-done' : ''), [
        tile(card, s.name),
        el('span', 'setup-card-text', [
          el('span', 'setup-card-name', words[0]),
          el('span', 'setup-card-why', s.state === 'skipped' ? 'Skipped. ' + words[1] : words[1])
        ]),
        end
      ].filter(Boolean)));
    });
    card.hidden = false;
  }

  function mount() {
    var card = document.querySelector('[data-setup-checklist]');
    if (!card) return;
    MM.api.get('/api/setup/state').then(function (state) {
      render(card, state && state.progress);
    }, function () { card.hidden = true; });
  }

  MM.settings.setupChecklist = { render: render, mount: mount };
  mount();
})();
