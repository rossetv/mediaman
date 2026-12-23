/* Cancel, on a row of Downloads. It is sent at the press and the row goes at once; what is said of
 * it is what became of it, and its Undo asks again for just what it stopped.
 *
 *   MM.downloads.cancel(row, host)   *row* as MM.downloading gives it
 *
 * *host* is the panel: {failed(key, why), refocus()}. Needs core/api.js, downloading.js and
 * ui-feedback.js. It is told to the page as mediaman:poll:now, for all that shows the title to
 * read again.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};
  // For a failure that came with no reason: a part of it may have been done.
  var FAILED = 'That didn’t go through, and no reason came back. The list shows how it is now.';

  function changed() {
    document.dispatchEvent(new CustomEvent('mediaman:poll:now', { detail: { by: 'panel' } }));
  }

  function seasonsOf(row) {
    return row.episodes.map(function (e) { return e[0]; }).filter(function (n, i, all) { return all.indexOf(n) === i; });
  }

  /* Asks for each of *bodies* on *url*, one after another. */
  function askAgain(row, url, bodies, host) {
    bodies.reduce(function (before, body) {
      return before.then(function () { return window.MM.api.post(url, body); });
    }, Promise.resolve()).then(function () {
      window.UIFeedback.toast('Getting ' + row.title + ' again');
    }, function (err) {
      window.UIFeedback.error(row.title + ': ' + window.MM.api.messageOf(err, 'Couldn’t ask for it again.'));
    }).then(function () {
      changed();
      host.refocus();
    });
  }

  function undoOf(row, answer, host) {
    var id = /^(movie|tv)-(\d+)/.exec(row.key);
    if (row.cancel === 'forget') {
      var ask = { media_type: id[1], tmdb_id: Number(id[2]), title: row.title };
      if (row.kind === 'show') ask.seasons = seasonsOf(row);
      return function () { askAgain(row, '/api/search/download', [ask], host); };
    }
    if (!(answer.again || []).length) return null;
    return function () {
      askAgain(row, '/api/watch/manage/tmdb-' + id[0] + '/wanted', answer.again.map(function (one) {
        return Object.assign({ wanted: true }, one);
      }), host);
    };
  }

  function said(row, answer) {
    if (answer.all) return row.title + ' is already here';
    if (answer.arrived) return row.title + ': ' + answer.arrived + ' arrived, the rest is cancelled';
    return row.title + ' is cancelled';
  }

  D.cancel = function (row, host) {
    var show = row.cancel === 'stop' && row.kind === 'show';
    window.MM.downloading.hide(row.key);
    window.MM.api.post('/api/downloads/' + encodeURIComponent(row.key) + '/' + row.cancel,
      show ? { seasons: seasonsOf(row), episodes: row.episodes } : {}).then(function (answer) {
      window.MM.downloading.settle(row.key, true);
      var undo = undoOf(row, answer, host);
      window.UIFeedback.toast(said(row, answer), undo ? { action: { label: 'Undo', onClick: undo } } : {});
      changed();
    }, function (err) {
      host.failed(row.key, window.MM.api.messageOf(err, FAILED));
      window.MM.downloading.settle(row.key, false);
    });
  };
})();
