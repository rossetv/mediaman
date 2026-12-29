/**
 * panel/downloading/summary.js — the one line over the indexers for what stops downloading and
 * has no row of its own: downloading did not start, no folders, Plex or TMDB.
 *
 *   D.summary(data) → {title, text, action} for MM.parts.note, or null
 */
(function () {
  'use strict';

  var D = MM.panel.downloading;
  var W = MM.settings.downloadingWords;
  // These have a row on the page, which says them.
  var ROWS = ['indexer', 'nzbget', 'library', 'folder'];

  function summary(data) {
    var problem = (data.problems || []).filter(function (p) {
      return p.level !== 'wait' && ROWS.indexOf(p.about) === -1;
    })[0];
    if (!problem) return null;
    var words = W.problem(problem, data);
    var go = words.acts.filter(function (act) { return act[0].indexOf('go:') === 0; })[0];
    return {
      title: words.title,
      text: words.brief && words.brief !== words.title ? words.brief : words.text,
      action: go ? { label: go[1], go: D.place(go[0].slice(3)) }
        : { label: 'Check again', changes: true, onPress: function (button) { D.check(button, { what: 'all' }); } }
    };
  }

  D.summary = summary;
})();
