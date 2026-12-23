/**
 * settings/setup-checklist.js — the "Finish setting up" card on Overview.
 *
 * Reads /api/setup/state and lists each setup step with its state. A step still to do, or
 * skipped, links to /setup/<step>?single=1, which sets it up on its own and comes back
 * (the download client, to Settings' Downloading, where the page has that section). An
 * indexer or a TMDB key that is missing has a row too, linking to its section. It is
 * read again as Overview is shown and as a download client or an indexer is saved or removed.
 * A step done says what is connected: from the card's data-on-* values, and from Plex for
 * the server's and the libraries' names. Overview's item in the section list carries the
 * count of steps still open. The card stays hidden for anyone the answer holds no progress
 * for. Once every step is done it says "All set" the first time it is shown in this browser,
 * and stays hidden after that.
 *
 * Loaded with the Settings pane, after the pane is in the page.
 *
 * Cross-module dependencies:
 *   MM.api  (core/api.js), MM.dom.el (core/dom.js)
 *
 * Exposes:
 *   MM.settings.setupChecklist.render(card, progress, plex)
 *   MM.settings.setupChecklist.mount()
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var ALL_SET_SEEN = 'mm.setup.allSetSeen';

  var STEPS = {
    account: ['Your account', 'Who signs in and looks after mediaman.'],
    plex: ['Plex', 'Where your films and shows are.'],
    libraries: ['Libraries', 'Which of them mediaman looks after.'],
    apps: ['Download client', 'NZBGet. Nothing can be downloaded without it.'],
    email: ['Email', 'The weekly email, and word that a download is ready.'],
    address: ['Web address', 'The address links in emails and on TVs point to.']
  };

  /* No step of setup asks for these: each has a row only while it is missing. */
  var GAPS = {
    indexer: ['Indexer', 'Nothing can be found to download until one is added.', '#setg-downloading', 'i-magnifying-glass'],
    indexer_off: ['Indexer', 'No indexer is switched on, so nothing can be found to download.', '#setg-downloading', 'i-magnifying-glass'],
    tmdb: ['TMDB key', 'No new film or show can be added until one is saved.', '#setg-integrations', 'i-film']
  };

  /* "All set" said in this page stays said however often the list is read again. */
  var saidAllSet = false;
  var reading = false;
  var plexNames = null;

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

  function list(names) {
    return names.length > 1 ? names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1] : names[0] || '';
  }

  function host(url) {
    try { return url ? new URL(url).hostname : ''; } catch (e) { return ''; }
  }

  /* What a done step has connected, in a few words; empty where it is not known. */
  function connected(card, name, plex) {
    var on = function (key) { return card.getAttribute('data-on-' + key) || ''; };
    if (name === 'account') return on('user') ? 'Signed in as ' + on('user') : '';
    if (name === 'plex') return [plex && plex.server, host(on('plex-url'))].filter(Boolean).join(' · ');
    if (name === 'libraries') {
      var ids = [];
      try { ids = JSON.parse(on('libraries') || '[]').map(String); } catch (e) { /* none known */ }
      var names = ((plex && plex.libraries) || []).filter(function (l) { return ids.indexOf(String(l.id)) >= 0; })
        .map(function (l) { return l.title; });
      return names.length ? list(names) : ids.length ? ids.length + (ids.length === 1 ? ' library' : ' libraries') : '';
    }
    if (name === 'apps') return 'NZBGet';
    if (name === 'email') return on('email') ? 'Sends with ' + on('email') : '';
    return on(name);
  }

  /* Overview's item in the section list: a count of the steps still open, gone when none is. */
  function badge(open) {
    var item = document.querySelector('.stx-link[data-sec="overview"]');
    if (!item) return;
    var mark = item.querySelector('.stx-badge');
    if (!open) {
      if (mark) mark.remove();
      item.removeAttribute('aria-label');
      return;
    }
    if (!mark) {
      mark = MM.dom.el('span', 'stx-badge');
      item.insertBefore(mark, item.querySelector('.stx-link__chev'));
    }
    mark.textContent = String(open);
    item.setAttribute('aria-label', 'Overview, ' + (open === 1 ? 'one setup step' : open + ' setup steps') + ' left');
  }

  // Overview's line on downloading is left out while this card says the same.
  function told() {
    if (MM.settings.downloadingSummary) MM.settings.downloadingSummary.paint();
  }

  function render(card, progress, plex) {
    var steps = ((progress && progress.steps) || []).filter(function (s) { return STEPS[s.name]; });
    var done = steps.filter(function (s) { return s.state === 'done'; }).length;
    if (steps.length) {
      (progress.missing || []).forEach(function (name) {
        if (GAPS[name]) steps.push({ name: name, state: 'todo' });
      });
    }
    var allSet = steps.length > 0 && done === steps.length;
    badge(steps.length - done);
    if (!steps.length || (allSet && !saidAllSet && stored())) {
      card.hidden = true;
      told();
      return;
    }
    // A step undone later brings the card back, and "All set" is said again once it is done.
    stored(allSet);
    saidAllSet = allSet;
    var el = MM.dom.el;
    var count = card.querySelector('[data-setup-count]');
    card.querySelector('[data-setup-title]').textContent = allSet ? 'All set' : 'Finish setting up';
    count.textContent = allSet ? 'Everything is connected. This card goes away next time.' : done + ' of ' + steps.length + ' done';
    var bar = card.querySelector('[data-setup-bar]');
    bar.max = steps.length;
    bar.value = done;
    bar.setAttribute('aria-label', done + ' of ' + steps.length + ' done');
    var rows = card.querySelector('[data-setup-steps]');
    rows.textContent = '';
    rows.hidden = allSet;
    steps.forEach(function (s) {
      var toClients = s.name === 'apps' && card.hasAttribute('data-clients');
      var gap = GAPS[s.name];
      var words = gap || STEPS[s.name];
      var ok = s.state === 'done';
      var end = ok
        ? el('span', 'setup-card-tick', [MM.dom.icon('i-check'), 'Done'])
        : el('a', 'btn btn--primary btn--sm', 'Set up',
            { href: gap ? gap[2] : toClients ? '#setg-downloading' : '/setup/' + s.name + '?single=1', 'aria-label': 'Set up ' + words[0] });
      var line = ok ? connected(card, s.name, plex) || words[1] : s.state === 'skipped' ? 'Skipped. ' + words[1] : words[1];
      rows.appendChild(el('li', 'setup-card-row' + (ok ? ' is-done' : ''), [
        gap ? el('span', 'glyph setup-card-plain', [MM.dom.icon(gap[3])], { 'aria-hidden': 'true' }) : tile(card, s.name),
        el('span', 'setup-card-text', [
          el('span', 'setup-card-name', words[0]),
          el('span', 'setup-card-why', line)
        ]),
        end
      ].filter(Boolean)));
    });
    card.hidden = false;
    told();
  }

  function mount() {
    var card = document.querySelector('[data-setup-checklist]');
    if (!card || reading) return;
    reading = true;
    MM.api.get('/api/setup/state').then(function (state) {
      reading = false;
      var progress = state && state.progress;
      render(card, progress, plexNames);
      var named = ((progress && progress.steps) || []).some(function (s) {
        return (s.name === 'plex' || s.name === 'libraries') && s.state === 'done';
      });
      // The server's and the libraries' names are Plex's: asked for only while the card shows them.
      if (plexNames || !named || card.hidden || card.querySelector('[data-setup-steps]').hidden) return;
      MM.api.get('/api/plex/libraries', { recent: true }).then(function (r) {
        if (!r || !Array.isArray(r.libraries) || !r.libraries.length) return;
        plexNames = r;
        render(card, progress, r);
      }, function () {});
    }, function () { reading = false; card.hidden = true; });
  }

  MM.settings.setupChecklist = { render: render, mount: mount };
  document.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    if (d.group === 'settings' && (d.view === 'settings' || d.view === 'settings/overview')) mount();
  });
  document.addEventListener('mm:records-changed', mount);
  mount();
})();
