/**
 * settings/sections.js — the section list and the section on show.
 *
 * The pane's address says what shows: `settings` is the list, `settings/<section>` one section,
 * and `settings/connections/<service>` the Connections section with that card open and focused.
 * On a wide screen the list stays beside the section, and the list alone shows Overview.
 *
 * Cross-module dependencies:
 *   MM.you (the pane: go, shown, and the mm:you-shown event, whose view is the path)
 *
 * Exposes:
 *   MM.settings.sections.init()
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var WIDE = '(min-width: 1000px)';
  var STEP_MS = 250; // a step between the pane's views (--dur-slow)
  var root = null;
  var path = 'settings';
  var opening = null; // the card a link to Email or AI names, opened as its section shows

  function shown() { return !MM.you || MM.you.shown('settings'); }
  function wide() { return !!(window.matchMedia && window.matchMedia(WIDE).matches); }
  function still() { return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches); }

  /* On a narrow screen a section is pushed over the list, and off it, as the pane pushes one view over
     another (watch/you.js): the section comes the full width from the right, opaque and on top, on
     the push curve, as the list slips a little way under it and fades. With reduced motion the
     stylesheet's fade alone is left. */
  function push(into) {
    var nav = root.querySelector('.stx__nav');
    var body = root.querySelector('.stx__body');
    if (still() || !nav || !body || !body.animate) return;
    var how = {
      duration: STEP_MS,
      easing: window.getComputedStyle(document.documentElement).getPropertyValue('--ease-push').trim() || 'ease-out'
    };
    var top = [{ transform: 'translateX(100%)', opacity: 1, backgroundColor: 'var(--s1)' },
      { transform: 'none', opacity: 1, backgroundColor: 'var(--s1)' }];
    var under = [{ transform: 'none', opacity: 1 }, { transform: 'translateX(-28%)', opacity: 0 }];
    body.animate(into ? top : top.slice().reverse(), how);
    nav.animate(into ? under : under.slice().reverse(), how);
  }

  // Sections that moved, so that their old addresses land where their settings are now.
  var MOVED = {
    general: 'connections', integrations: 'connections', newsletter: 'email', files: 'libraries', profiles: 'libraries',
    media: 'libraries', indexers: 'downloading', clients: 'downloading', engine: 'downloading'
  };
  // The cards of a section of their own; each other card is one of Connections'.
  var CARD_HOMES = { email: 'email', ai: 'ai', openai: 'ai', anthropic: 'ai' };

  function partsOf(to) {
    var parts = String(to || '').split('/');
    if (Object.prototype.hasOwnProperty.call(MOVED, parts[1])) parts[1] = MOVED[parts[1]];
    return parts[0] === 'settings' ? parts : null;
  }

  function addressed() {
    var address = window.MMWatch && window.MMWatch.address;
    var at = /[?&]you=([^&#]*)/.exec((address ? address.location() : window.location).search || '');
    if (!at) return '';
    try { return decodeURIComponent(at[1]); } catch (e) { return ''; }
  }

  /* The AI provider's old addresses and links. They lead to the bare AI section, so the address as
     it was loaded, or the link as pressed, is what says the card was asked for. */
  var TO_PROVIDER = /(#intg-|settings\/integrations\/)(ai|openai|anthropic)\b/;

  /* Brings a service's card into view and focuses it: true once the focus has landed. */
  function openCard(service) {
    var card = document.getElementById('intg-' + service);
    var fold = card && card.querySelector('.intg-fold');
    // AI's provider does not fold: the one chosen takes the focus.
    var target = fold || (card && card.querySelector('.ai2-prov[aria-checked="true"]'));
    if (!target) return false;
    if (fold && card.classList.contains('is-collapsed')) fold.click();
    // Only the section's own body is scrolled: scrolling the card into view would move the pane's views
    // sideways while a section is still being pushed in.
    var body = card.closest('.stx__body');
    if (body) {
      body.scrollTo({
        top: body.scrollTop + card.getBoundingClientRect().top - body.getBoundingClientRect().top,
        behavior: still() ? 'auto' : 'smooth'
      });
    }
    target.focus({ preventScroll: true });
    return document.activeElement === target;
  }

  /* *step*: shown as a step of the pane, not as the window's width changed. */
  function show(to, step) {
    var parts = partsOf(to);
    if (!root || !parts) return;
    var sec = parts[1] && root.querySelector('.stx-sec[data-sec="' + parts[1] + '"]') ? parts[1] : null;
    var was = path;
    path = sec ? parts.slice(0, 3).join('/') : 'settings';
    var two = wide();
    var on = sec || (two ? 'overview' : null);
    // A section pushed off the list keeps its words while it goes.
    var going = !on && step && root.classList.contains('is-in') && !still();
    // Only the list's own sections: a section's views over them are theirs to show (views.js).
    root.querySelectorAll('.stx-sec[data-sec]').forEach(function (el) {
      var mine = el.getAttribute('data-sec') === on;
      if (going && el.classList.contains('is-on')) {
        setTimeout(function () { if (path.split('/')[1] !== el.getAttribute('data-sec')) el.classList.remove('is-on'); }, STEP_MS);
        return;
      }
      if (mine && two && !el.classList.contains('is-on')) {
        el.classList.remove('is-arriving');
        void el.offsetWidth;
        el.classList.add('is-arriving');
      }
      if (mine && !el.classList.contains('is-on')) MM.dom.placed(el, 'mine');
      el.classList.toggle('is-on', mine);
    });
    root.querySelectorAll('.stx-link').forEach(function (a) {
      if (a.getAttribute('data-sec') === on) a.setAttribute('aria-current', 'true');
      else a.removeAttribute('aria-current');
    });
    var wasIn = root.classList.contains('is-in');
    root.classList.toggle('is-in', !!sec && !two);
    if (step && wasIn !== root.classList.contains('is-in')) push(!wasIn);
    var nav = root.querySelector('.stx__nav');
    var body = root.querySelector('.stx__body');
    if (nav) nav.inert = !!sec && !two;
    if (body) {
      body.inert = !sec && !two;
      if (sec && was.split('/')[1] !== sec) body.scrollTop = 0;
    }
    if (sec === 'connections' && parts[2] && path !== was) openCard(parts[2]);
    // Asked for before the pane is in view, the card takes no focus: the next step tries again.
    else if (opening && sec && (sec !== opening || openCard(sec))) opening = null;
    // Back on the list, the row that led to the section takes the focus.
    var back = !sec && !two && was !== 'settings' && root.querySelector('.stx-link[data-sec="' + was.split('/')[1] + '"]');
    if (back && !(nav && nav.contains(document.activeElement))) back.focus({ preventScroll: true });
  }

  function go(to) {
    // The pane tells of a step once it is taken: one it asks about first may not be.
    if (MM.you && MM.you.go) MM.you.go(to);
    else show(to);
  }

  // The list's rows, and the old in-page links to a section or a card, step within the pane.
  function onClick(e) {
    if (e.defaultPrevented || e.button) return;
    var a = e.target.closest && e.target.closest('a[href]');
    if (!a || !root.contains(a)) return;
    var href = a.getAttribute('href');
    var card = /^#intg-([\w-]+)$/.exec(href);
    var home = card && CARD_HOMES[card[1]];
    var to = a.classList.contains('stx-link') ? 'settings/' + a.getAttribute('data-sec')
      : /^#setg-[\w-]+$/.test(href) ? 'settings/' + href.slice(6)
      : home ? 'settings/' + home
      : card ? 'settings/connections' + (card[1] === 'docker' ? '' : '/' + card[1])
      : null;
    if (!to || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    if (home && path === to) return openCard(home);
    opening = home || null;
    go(to);
  }

  function init() {
    root = document.querySelector('.setg-pg[data-stx]');
    if (!root) return;
    root.addEventListener('click', onClick);
    var loaded = window.performance && window.performance.getEntriesByType('navigation')[0];
    if (loaded && TO_PROVIDER.test(loaded.name)) opening = 'ai';
    // Ahead of the pane, which takes a link anywhere on the page.
    document.addEventListener('click', function (e) {
      var a = e.target.closest && e.target.closest('a[href]');
      // Pressed inside AI itself, the link has nothing left to open on a later visit.
      if (a && TO_PROVIDER.test(a.getAttribute('href')) && !(path === 'settings/ai' && root.contains(a))) opening = 'ai';
    }, true);
    // The pane tells every step, Back and Forward too, with the path it shows.
    document.addEventListener('mm:you-shown', function (e) {
      var d = e.detail || {};
      if (d.group !== 'settings') return;
      var was = path;
      show(d.view, true);
      // Opened at a card's address, the card could take no focus before its view was shown.
      var service = path === was && path.split('/')[2];
      var card = service && document.getElementById('intg-' + service);
      if (card && !card.contains(document.activeElement)) openCard(service);
    });
    var mq = window.matchMedia && window.matchMedia(WIDE);
    if (mq && mq.addEventListener) mq.addEventListener('change', function () { if (shown()) show(path); });
    show(partsOf(addressed()) ? addressed() : 'settings');
  }

  MM.settings.sections = {
    init: init,
  };
})();
