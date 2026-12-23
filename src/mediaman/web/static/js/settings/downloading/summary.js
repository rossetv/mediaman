/**
 * settings/downloading/summary.js — how downloading stands, outside its own section: the entry in
 * the list of sections, and Overview's line and two tiles. It says what the page's read says, in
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
  var TONES = { ok: 'ok', care: 'warn', bad: 'err', off: 'off' };

  var read = false; // whether this has asked for a read yet

  function soft(p) { return SOFT.indexOf(p.code) !== -1; }

  // What needs someone, the first to show first. A rehearsal downloads nothing, so nothing does.
  function needs(data) {
    if (data.state === 'trial') return [];
    return (data.problems || []).filter(function (p) { return p.level !== 'wait'; });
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
    sub.textContent = data.state === 'trial' ? 'Rehearsing' : p ? entryWords(p, data) : 'Indexers and NZBGet';
    sub.classList.toggle('is-bad', !!p && p.level === 'stop');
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
    row.hidden = !p || (!!dot && !dot.classList.contains('ok'));
    if (!p) return;
    var words = W.problem(p, data);
    var how = p.level === 'setup' ? 'Downloading isn’t ready yet'
      : p.level === 'warn' && ['folder_checking', 'nzbget_news_unproven'].indexOf(p.code) === -1 ? 'Downloading works' : words.lead[1];
    var more = all.length > 1 ? ' · ' + (all.length - 1) + ' more to look at' : '';
    row.querySelector('.ov-alert__i').className = 'yo-row__ico ov-alert__i is-' + p.level;
    row.querySelector('[data-title]').textContent = words.title;
    row.querySelector('[data-sub]').textContent = how + more;
  }

  /* The Indexers tile: the worst of the indexers that need someone, as [tone, word]. */
  function indexers(data, all) {
    var rows = data.indexers || [];
    if (!rows.length) return ['off', 'None yet'];
    if (all.some(function (p) { return p.code === 'indexers_off'; })) return ['bad', 'Switched off'];
    var ids = all.filter(function (p) { return p.about === 'indexer'; }).map(function (p) { return p.id; });
    var lines = rows.filter(function (row) { return ids.indexOf(row.id) !== -1; })
      .map(function (row) { return W.indexerLine(row, data); });
    var worst = lines.filter(function (l) { return l[0] === 'bad'; })[0] || lines[0];
    if (!worst || (worst[0] !== 'bad' && worst[0] !== 'care')) return ['ok', 'Working'];
    if (rows.length === 1) return [worst[0], worst[2] || worst[1].split(/[.,]/)[0]];
    return [worst[0], lines.length + ' of ' + rows.length + (lines.length === 1 ? ' needs a look' : ' need a look')];
  }

  function tile(service, name, tone, word) {
    MM.settings.integrations.stand(service, name, tone, word);
  }

  function tiles(data, all) {
    var client = data.nzbget ? W.nzbgetLine(data) : ['off', 'Not connected'];
    tile('nzbget', 'NZBGet', TONES[client[0]], client[0] === 'ok' ? 'Connected' : client[2] || client[1].replace(/ since .*/, ''));
    var found = indexers(data, all);
    tile('indexers', (data.indexers || []).length === 1 ? 'Indexer' : 'Indexers', TONES[found[0]], found[1]);
  }

  /* ── When ── */

  function paint() {
    var data = D.data;
    if (!data) return;
    var all = needs(data);
    entry(data, all);
    line(data, all);
    tiles(data, all);
  }

  function ask() {
    read = true;
    D.reload();
  }

  // Counted while it is being asked, so the line above the tiles does not speak without them.
  if (document.querySelector('[data-ov-service="nzbget"]')) {
    tile('nzbget', 'NZBGet', 'untested', '');
    tile('indexers', 'Indexers', 'untested', '');
  }

  document.addEventListener('mm:downloading-read', function () {
    if (D.data) { paint(); return; }
    // With no answer there is nothing to count, and the line says what the checks said.
    tile('nzbget', 'NZBGet', null, '');
    tile('indexers', 'Indexers', null, '');
  });
  document.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    if (d.group !== 'settings') return;
    // Downloading reads for itself; elsewhere the entry beside it needs one read.
    if (d.view === 'settings' || d.view === 'settings/overview' ||
      (!read && d.view.indexOf('settings/downloading') !== 0)) ask();
  });

  MM.settings.downloadingSummary = { paint: paint };
})();
