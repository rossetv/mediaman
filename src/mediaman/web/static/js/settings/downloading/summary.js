/**
 * settings/downloading/summary.js — how downloading stands, outside its own section: the entry in
 * the list of sections, and Overview's card and row. It says what the page's read says, in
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

  // What needs someone, the first to show first.
  function needs(data) {
    // What stopped NZBGet when it was last heard may have passed: not said until it answers.
    var asking = data.checking && !!data.nzbget && data.nzbget.enabled !== false;
    return (data.problems || []).filter(function (p) {
      return p.level !== 'wait' && !(asking && p.about === 'nzbget' && p.level === 'stop');
    });
  }

  // A full disk is no problem of the read's, so only what stops or is not set up outranks it. One
  // that mediaman can make room on by itself (settings/disks.js) is not said to be full.
  function saysFull(p, data) {
    if (p && (p.level === 'stop' || p.level === 'setup')) return false;
    var disks = MM.settings.disks;
    return (data.libraries || []).some(function (library) {
      if (!W.diskFull(library)) return false;
      var disk = disks && disks.data() ? disks.of(library.folder) : null;
      return !disk || !!disks.trouble(disk);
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
    var full = saysFull(p, data);
    sub.textContent = full ? 'The disk is full' : p ? entryWords(p, data) : 'Indexers and NZBGet';
    sub.classList.toggle('is-bad', full || (!!p && p.level === 'stop'));
    var badge = link.querySelector('.stx-badge');
    if (badge) badge.remove();
    if (!p || p.level === 'setup') return;
    link.insertBefore(MM.dom.el('span', 'stx-badge', [String(all.length), MM.dom.el('span', 'sr-only', ' to look at')]),
      link.querySelector('.stx-link__chev'));
  }

  /* ── Overview ── */

  // A full disk that holds no looked-after library's folder has no row among the disks, so it is
  // said here.
  function unknownFull(data) {
    var disks = MM.settings.disks;
    if (!disks || !disks.data()) return [];
    return (data.libraries || []).filter(function (library) {
      return W.diskFull(library) && !disks.of(library.folder);
    }).slice(0, 1).map(function (library) {
      return { tone: 'warn', bad: true, title: 'The disk is full', text: 'There is no room for new downloads in ' + library.folder + '.',
        to: '#setg-downloading', acts: [{ label: 'Open Downloading', href: '#setg-downloading', primary: true }] };
    });
  }

  // What the card of Overview says of downloading, or nothing: one thing, and not one that its
  // answer above already says.
  function said(data, all) {
    var overview = MM.settings.overview;
    var answer = overview.answered();
    // What may not be deleted from has a row of its own, "Permission to delete".
    all = all.filter(function (x) { return x.code !== 'may_not_delete'; });
    var told = all.filter(function (x) {
      var abouts = answer.abouts || [];
      if (abouts.indexOf(x.about) > -1) return false;
      var setting = x.level === 'setup' || ['tmdb', 'nzbget', 'indexer'].indexOf(x.about) !== -1;
      if (abouts.indexOf('missing') > -1 && setting) return false;
      return !(answer.unfinished && x.level === 'setup');
    });
    var p = told[0];
    var out = unknownFull(data);
    if (!p) return out;
    var words = W.problem(p, data);
    var how = p.level === 'setup' ? 'Downloading isn’t ready yet'
      // Where nothing could be read ('lost'), nor was NZBGet.
      : p.level === 'warn' && answer.lost ? 'Couldn’t check NZBGet'
      : p.level === 'warn' && data.checking ? 'Still checking NZBGet'
      : p.level === 'warn' && ['folder_checking', 'nzbget_news_unproven'].indexOf(p.code) === -1 ? 'Downloading works' : words.lead[1];
    var more = told.length > 1 ? ' · ' + (told.length - 1) + ' more to look at' : '';
    return out.concat([{ tone: p.level === 'setup' ? 'off' : 'warn', bad: p.level === 'stop', title: words.title, text: how + more,
      to: '#setg-downloading', acts: [{ label: 'Open Downloading', href: '#setg-downloading', primary: true }] }]);
  }

  function running(data) {
    var levels = (data.problems || []).filter(function (p) {
      return p.code !== 'may_not_delete';
    }).map(function (p) { return p.level; });
    if (levels.indexOf('setup') !== -1) return { sub: 'Not set up', setUp: true };
    var n = (data.indexers || []).filter(function (x) { return x.enabled !== false; }).length;
    var parts = (data.nzbget ? ['NZBGet'] : []).concat(n ? [n + (n === 1 ? ' indexer' : ' indexers')] : []);
    return {
      sub: parts.join(' and ') || 'Not set up',
      tone: levels.indexOf('stop') !== -1 || levels.indexOf('warn') !== -1 ? 'warn' : data.checking ? 'off' : 'ok',
    };
  }

  /* ── When ── */

  function paint() {
    var data = D.data || D.known;
    if (!data) return;
    var all = needs(data);
    entry(data, all);
    if (!MM.settings.overview) return;
    MM.settings.overview.running('downloading', running(data));
    MM.settings.overview.say('downloading', said(data, all));
  }

  function ask() {
    read = true;
    D.reload();
  }

  document.addEventListener('mm:downloading-read', paint);
  document.addEventListener('mm:disks-read', paint);
  document.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    if (d.group !== 'settings') return;
    // Downloading reads for itself; elsewhere the entry beside it needs one read.
    if (d.view === 'settings' || d.view === 'settings/overview' ||
      (!read && d.view.indexOf('settings/downloading') !== 0)) ask();
  });

  MM.settings.downloadingSummary = { paint: paint };
})();
