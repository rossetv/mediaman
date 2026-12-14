/**
 * settings/setup-checklist.js — the "Finish setting up" card on Overview.
 *
 * Reads /api/setup/state and lists each setup step with its state. A step still to do, or
 * skipped, links to /setup/<step>?single=1, which sets it up on its own and comes back.
 * The card stays hidden for anyone the answer holds no progress for, and once every step is done.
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

  var STEPS = {
    account: ['Admin account', 'Who signs in and looks after mediaman.'],
    plex: ['Plex', 'Where your films and shows are.'],
    libraries: ['Libraries', 'Which of them mediaman looks after.'],
    apps: ['Download apps', 'Radarr, Sonarr or NZBGet, to fetch what people ask for.'],
    email: ['Email', 'The weekly email, and word that a download is ready.'],
    address: ['Web address', 'The address links in emails and on TVs point to.']
  };

  function render(card, progress) {
    var steps = ((progress && progress.steps) || []).filter(function (s) { return STEPS[s.name]; });
    var done = steps.filter(function (s) { return s.state === 'done'; }).length;
    if (!steps.length || done === steps.length) {
      card.hidden = true;
      return;
    }
    var el = MM.dom.el;
    var count = card.querySelector('[data-setup-count]');
    count.textContent = done + ' of ' + steps.length + ' done';
    var bar = card.querySelector('[data-setup-bar]');
    bar.max = steps.length;
    bar.value = done;
    bar.setAttribute('aria-label', count.textContent);
    var list = card.querySelector('[data-setup-steps]');
    list.textContent = '';
    steps.forEach(function (s) {
      var words = STEPS[s.name];
      var ok = s.state === 'done';
      var end = ok
        ? el('span', 'setup-card-tick', 'Done')
        : el('a', 'btn btn--secondary btn--sm', s.state === 'skipped' ? 'Set up' : 'Continue',
            { href: '/setup/' + s.name + '?single=1', 'aria-label': (s.state === 'skipped' ? 'Set up ' : 'Continue ') + words[0] });
      list.appendChild(el('li', 'setup-card-row' + (ok ? ' is-done' : ''), [
        el('span', 'setup-card-dot', null, { 'aria-hidden': 'true' }),
        el('span', 'setup-card-text', [
          el('span', 'setup-card-name', words[0]),
          el('span', 'setup-card-why', s.state === 'skipped' ? 'Skipped. ' + words[1] : words[1])
        ]),
        end
      ]));
    });
    card.hidden = false;
  }

  function mount() {
    var card = document.querySelector('[data-setup-checklist]');
    if (!card || card.hasAttribute('data-mounted')) return !!card;
    card.setAttribute('data-mounted', '');
    MM.api.get('/api/setup/state').then(function (state) {
      render(card, state && state.progress);
    }, function () { card.hidden = true; });
    return true;
  }

  MM.settings.setupChecklist = { render: render, mount: mount };

  // Settings is inserted into the page after it loads, so wait for the card to arrive.
  if (!mount() && window.MutationObserver) {
    var watching = new MutationObserver(function () {
      if (mount()) watching.disconnect();
    });
    watching.observe(document.documentElement, { childList: true, subtree: true });
  }
})();
