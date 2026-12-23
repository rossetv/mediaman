/**
 * settings/downloading/summary.js — how downloading stands, outside its own section: the entry in
 * the list of sections, and Overview's line. It says what the page's read says, in
 * the page's words (words.js), and reads again as the list or Overview is shown.
 *
 * Exposes:
 *   MM.settings.downloadingSummary.paint()   setup/overview.js calls it as its rows change
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var D = MM.settings.downloading;
  var W = MM.settings.downloadingWords;
  // May end by itself, at midnight, when a site's limit does or when a disk answers: said in
  // words of its own.
  var SOFT = ['indexer_used_up', 'indexer_limited', 'folder_slow'];
  var EXPIRY = ['indexer_expiring', 'indexer_expired'];

  var read = false; // whether this has asked for a read yet

  function soft(p) { return SOFT.indexOf(p.code) !== -1; }

  // What needs someone, the first to show first. A rehearsal downloads nothing, so nothing does.
  function needs(data) {
    if (data.state === 'trial') return [];
    // What stopped NZBGet when it was last heard may have passed: not said until it answers.
    var asking = data.checking && !!data.nzbget && data.nzbget.enabled !== false;
    return (data.problems || []).filter(function (p) {
      return p.level !== 'wait' && !(asking && p.about === 'nzbget' && p.level === 'stop');
    });
  }

  /* ── The entry in the list ── */

  function entryWords(p, data) {
    if (p.level === 'setup') return 'Not ready yet';
    var words = W.problem(p, data);
    if (p.about !== 'indexer' || soft(p) || EXPIRY.indexOf(p.code) !== -1) return words.nav;
    return p.level === 'stop' ? 'No indexer works' : 'An indexer needs a look';
  }

  function entry(data, all) {
    var link = document.querySelector('.stx-link[data-sec="downloading"]');
    if (!link) return;
    var p = all[0];
    var sub = link.querySelector('.stx-link__sub');
    // A full disk is no problem of the read's, so only what stops or is not set up outranks it.
    var full = data.state !== 'trial' && !(p && (p.level === 'stop' || p.level === 'setup')) &&
      (data.libraries || []).some(function (l) { return l.full; });
    sub.textContent = data.state === 'trial' ? 'Rehearsing' : full ? 'The disk is full'
      : p ? entryWords(p, data) : 'Indexers and NZBGet';
    sub.classList.toggle('is-bad', full || (!!p && p.level === 'stop'));
    var badge = link.querySelector('.stx-badge');
    if (badge) badge.remove();
    if (!p || p.level === 'setup') return;
    link.insertBefore(MM.dom.el('span', 'stx-badge', [String(all.length), MM.dom.el('span', 'sr-only', ' to look at')]),
      link.querySelector('.stx-link__chev'));
  }

  /* ── Overview ── */

  function line(data, all) {
    var row = document.querySelector('[data-ov-downloading]');
    if (!row) return;
    // What may not be deleted from has a row of its own, "Permission to delete".
    all = all.filter(function (x) { return x.code !== 'may_not_delete'; });
    var p = all[0];
    // Where the answer over Overview's rows already says something is wrong, or is still to
    // come, a second line would say it twice.
    var dot = document.querySelector('[data-ov-setup] .conn-dot');
    function tone(name) { return !!dot && dot.classList.contains(name); }
    var show = !!p && (!dot || tone('ok') || tone('checking'));
    // Decided as that answer is first drawn (setup/overview.js takes the mark off when the section
    // is come to again): coming in or going later, the line would move all under it.
    if (!row.hasAttribute('data-placed')) {
      row.hidden = !show;
      row.style.visibility = '';
      if (tone('ok') || tone('checking') || tone('warn') || tone('off')) row.setAttribute('data-placed', '');
    // One whose problem has passed keeps its room, unseen.
    } else if (!row.hidden) row.style.visibility = p ? '' : 'hidden';
    if (!p) return;
    var words = W.problem(p, data);
    var how = p.level === 'setup' ? 'Downloading isn’t ready yet'
      // Where the answer over the rows says nothing could be read ('lost'), nor was NZBGet.
      : p.level === 'warn' && tone('lost') ? 'Couldn’t check NZBGet'
      : p.level === 'warn' && data.checking ? 'Still checking NZBGet'
      : p.level === 'warn' && ['folder_checking', 'nzbget_news_unproven'].indexOf(p.code) === -1 ? 'Downloading works' : words.lead[1];
    var more = all.length > 1 ? ' · ' + (all.length - 1) + ' more to look at' : '';
    row.querySelector('.ov-alert__i').className = 'yo-row__ico ov-alert__i is-' + p.level;
    row.querySelector('[data-title]').textContent = words.title;
    row.querySelector('[data-sub]').textContent = how + more;
  }

  /* ── When ── */

  function paint() {
    var data = D.data || D.known;
    if (!data) return;
    var all = needs(data);
    entry(data, all);
    line(data, all);
  }

  function ask() {
    read = true;
    D.reload();
  }

  document.addEventListener('mm:downloading-read', paint);
  document.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    if (d.group !== 'settings') return;
    // Downloading reads for itself; elsewhere the entry beside it needs one read.
    if (d.view === 'settings' || d.view === 'settings/overview' ||
      (!read && d.view.indexOf('settings/downloading') !== 0)) ask();
  });

  MM.settings.downloadingSummary = { paint: paint };
})();
