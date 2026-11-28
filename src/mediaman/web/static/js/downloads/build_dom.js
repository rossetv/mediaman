/**
 * downloads/build_dom.js — the episode list of the emailed download page.
 *
 * Exposes:
 *   MM.downloads.buildDom.syncEpisodes(box, item)  the count in the episodes summary, and the rows
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.downloads = MM.downloads || {};

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function buildBar(cls, label) {
    var bar = el('div', cls);
    bar.setAttribute('role', 'progressbar');
    bar.setAttribute('aria-valuemin', '0');
    bar.setAttribute('aria-valuemax', '100');
    bar.setAttribute('aria-label', label || '');
    return bar;
  }

  /* Fill a bar to `percent`, and say so to a screen reader. */
  function setProgress(fill, percent) {
    fill.style.width = (percent || 0) + '%';
    fill.parentNode.setAttribute('aria-valuenow', String(percent || 0));
  }

  function buildEpisodeRow(ep) {
    var row = el('div', 'dl-ep-row' + (ep.is_pack_episode ? ' dl-ep-row-pack' : ''));
    row.setAttribute('data-ep', ep.label);
    row.appendChild(el('span', 'dl-ep-number', ep.label));
    row.appendChild(el('span', 'dl-ep-title', ep.title || ''));

    if (ep.is_pack_episode) {
      row.appendChild(el('span', 'dl-ep-status-pill downloading', 'In pack'));
      return row;
    }

    var miniBar = buildBar('dl-ep-mini-bar', ep.label);
    var miniFill = el('div', 'dl-ep-mini-fill');
    miniFill.setAttribute('data-v', 'ep-fill');
    miniBar.appendChild(miniFill);
    row.appendChild(miniBar);
    row.appendChild(el('span', 'dl-ep-status-pill'));
    patchEpisodeRow(row, ep);
    return row;
  }

  function patchEpisodeRow(row, ep) {
    MM.dom.setText(row.querySelector('.dl-ep-title'), ep.title || '');
    if (ep.is_pack_episode) return;
    var state = ep.state || 'searching';
    var fill = row.querySelector('[data-v="ep-fill"]');
    setProgress(fill, ep.progress);
    fill.className = 'dl-ep-mini-fill' + (state === 'ready' ? ' green' : '');
    var pill = row.querySelector('.dl-ep-status-pill');
    pill.className = 'dl-ep-status-pill ' + state;
    MM.dom.setText(pill, state === 'ready' ? 'Ready'
      : state === 'almost_ready' ? 'Importing'
      : state === 'downloading' ? (ep.progress || 0) + '%'
      : state === 'queued' ? 'Queued'
      : state === 'needs_attention' ? 'Needs attention' : 'Searching');
  }

  /* The list is rebuilt when the set of episodes has changed and patched
     otherwise, so it stays open as the person left it. */
  function syncEpisodes(box, item) {
    var episodes = item.episodes || [];
    var list = box.querySelector('[data-v="ep-list"]');
    MM.dom.setText(box.querySelector('[data-v="ep-toggle"]').querySelector('span'),
      episodes.length + ' episode' + (episodes.length !== 1 ? 's' : '') +
      (item.has_pack ? ' · pack download' : ''));

    var rows = list.querySelectorAll('[data-ep]');
    var same = rows.length === episodes.length && episodes.every(function (ep, i) {
      return rows[i].getAttribute('data-ep') === ep.label &&
        rows[i].classList.contains('dl-ep-row-pack') === !!ep.is_pack_episode;
    });
    if (same) {
      episodes.forEach(function (ep, i) { patchEpisodeRow(rows[i], ep); });
      return;
    }
    while (list.firstChild) list.removeChild(list.firstChild);
    episodes.forEach(function (ep) { list.appendChild(buildEpisodeRow(ep)); });
  }

  MM.downloads.buildDom = { syncEpisodes: syncEpisodes };
})();
