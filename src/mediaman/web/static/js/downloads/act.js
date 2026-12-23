/* The presses on a row of Downloads. Cancel, or Stop looking, is sent at the press and the row goes
 * at once; what is said of it is what became of it, and its Undo asks again for just what it stopped.
 *
 *   MM.downloads.cancel(row, host)   *row* as MM.downloading gives it
 *   MM.downloads.look(row, host, stops)   looks for it now; *stops* as the last answer had them
 *
 * *host* is the panel: {failed(id, why), refocus()}. Needs core/api.js, downloading.js and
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
    if (row.seasons) return row.seasons;
    return row.episodes.map(function (e) { return e[0]; }).filter(function (n, i, all) { return all.indexOf(n) === i; });
  }

  /* Asks for each of *bodies* on *url*, one after another. */
  function askAgain(row, url, bodies, host) {
    bodies.reduce(function (before, body) {
      return before.then(function () { return window.MM.api.post(url, body); });
    }, Promise.resolve()).then(function () {
      window.UIFeedback.toast((row.seasons ? 'Looking for ' : 'Getting ') + row.title + ' again');
    }, function (err) {
      window.UIFeedback.error(row.title + ': ' + window.MM.api.messageOf(err, 'Couldn’t ask for it again.'));
    }).then(function () {
      changed();
      host.refocus();
    });
  }

  function undoOf(row, answer, host) {
    var id = /^(movie|tv)-(\d+)/.exec(row.key);
    if (!(answer.again || []).length) return null;
    if (row.cancel === 'forget') {
      var ask = Object.assign({ media_type: id[1], tmdb_id: Number(id[2]), title: row.title }, answer.again[0]);
      return function () { askAgain(row, '/api/search/download', [ask], host); };
    }
    return function () {
      askAgain(row, '/api/watch/manage/tmdb-' + id[0] + '/wanted', answer.again.map(function (one) {
        return Object.assign({ wanted: true }, one);
      }), host);
    };
  }

  function said(row, answer) {
    if (answer.all) return row.title + ' is already here';
    if (answer.arrived) return row.title + ': ' + answer.arrived + ' arrived, the rest is cancelled';
    return row.title + (row.seasons ? ' is no longer looked for' : ' is cancelled');
  }

  D.cancel = function (row, host) {
    window.MM.downloading.hide(row.id);
    window.MM.api.post('/api/downloads/' + encodeURIComponent(row.key) + '/' + row.cancel,
      row.kind === 'show' ? { seasons: seasonsOf(row), episodes: row.episodes || [] } : {}).then(function (answer) {
      window.MM.downloading.settle(row.id, true);
      var undo = undoOf(row, answer, host);
      window.UIFeedback.toast(said(row, answer), undo ? { action: { label: 'Undo', onClick: undo } } : {});
      changed();
    }, function (err) {
      host.failed(row.id, window.MM.api.messageOf(err, FAILED));
      window.MM.downloading.settle(row.id, false);
    });
  };

  D.look = function (row, host, stops) {
    // No search would be made: that is said, and none is claimed.
    if (D.usedUp(stops)) {
      window.UIFeedback.toast(D.usedUp(stops) + '. It goes on by itself.');
      return;
    }
    window.MM.downloading.look(row.id);
    window.MM.api.post('/api/downloads/' + encodeURIComponent(row.key) + '/look', {}).then(function (answer) {
      var spent = D.usedUp(answer.stops);
      window.MM.downloading.settle(row.id, !spent);
      if (spent) window.UIFeedback.toast(spent + '. It goes on by itself.');
      changed();
    }, function (err) {
      host.failed(row.id, window.MM.api.messageOf(err, FAILED));
      window.MM.downloading.settle(row.id, false);
    });
  };
})();
