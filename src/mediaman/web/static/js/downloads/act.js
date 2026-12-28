/* The presses on a row of Downloads. Stop, Take back or Stop looking is sent at the press and the
 * row goes at once; what is said of it is what became of it, and its Undo asks again for just
 * what it stopped.
 *
 *   MM.downloads.stop(row, host)        *row* as GET /api/downloads/strip has it in `rows`
 *   MM.downloads.stopCopy(one)          one of its `quiet`: the copy alone ends
 *   MM.downloads.look(row, host, stops) looks for it now; *stops* as the last answer had them
 *   MM.downloads.another(row, host)     drops the copy that stopped and takes another
 *
 * *host* is the page: {failed(key, why, title), finished(row), busy(key, on), looked(key),
 * returned(key), refocus()}.
 * Needs core/api.js, downloading.js, say.js and ui-feedback.js. It is told to the page as
 * mediaman:poll:now, for all that shows the title to read again.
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

  /* A message about a press, said from inside the panel so that Ctrl+Z reaches its Undo; the Undo
     changes something, so it rests while mediaman does not answer. */
  function toast(words, action) {
    var node = window.UIFeedback.toast(words, { action: action, dialog: document.querySelector('#you .you__panel') || undefined });
    var undo = action && node && node.querySelector('.ui-toast__action');
    if (undo) undo.setAttribute('data-changes', '');
  }

  function address(row, press) { return '/api/downloads/' + encodeURIComponent(row.key) + '/' + press; }

  /* Asks for each of *bodies* on *url*, one after another. */
  function askAgain(row, url, bodies, host) {
    bodies.reduce(function (before, body) {
      return before.then(function () { return window.MM.api.post(url, body); });
    }, Promise.resolve()).then(function () {
      host.returned(row.key);
      toast((row.state === 'looking' || row.state === 'later' ? 'Looking for ' : 'Getting ') + row.title + ' again');
    }, function (err) {
      window.UIFeedback.error(row.title + ': ' + window.MM.api.messageOf(err, 'Couldn’t ask for it again.'));
    }).then(function () {
      changed();
      host.refocus();
    });
  }

  function undoOf(row, answer, host) {
    var id = /^(movie|tv)-(\d+)/.exec(row.key);
    if (answer.all || !(answer.again || []).length) return null;
    if (row.press === 'forget') {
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
    var ready = (row.ready || 0) + (answer.arrived || 0);
    if (row.kind === 'show' && ready) return ready === 1 ? 'Stopped. The one that is ready stays.' : 'Stopped. The ' + ready + ' that are ready stay.';
    if (row.press === 'forget') return 'You no longer ask for ' + row.title + '.';
    if (row.state === 'looking' || row.state === 'later') return 'No longer looking for ' + row.title + '.';
    return 'Stopped ' + row.title + '.';
  }

  /* *hidden* is what downloading.js takes it out by, *done* says what the answer came to. */
  function send(row, hidden, url, body, host, done) {
    window.MM.downloading.hide(hidden);
    window.MM.api.post(url, body).then(function (answer) {
      window.MM.downloading.settle(hidden, !answer.all);
      done(answer);
      changed();
    }, function (err) {
      if (err && err.error === 'importing') window.UIFeedback.error('Too late to stop ' + row.title + '. It is being put in place.');
      else host.failed(row.key, window.MM.api.messageOf(err, FAILED), row.title);
      window.MM.downloading.settle(hidden, false);
    });
  }

  D.stop = function (row, host) {
    var body = {};
    if (row.kind === 'show') {
      var coming = (row.eps || []).filter(function (e) { return e.state === 'arriving' || e.state === 'waiting'; });
      body = { seasons: row.seasons, episodes: coming.map(function (e) { return [e.season, e.n]; }) };
    }
    send(row, row.key, address(row, row.press), body, host, function (answer) {
      if (answer.all) {
        host.finished(row);
        window.UIFeedback.error('Too late to stop ' + row.title + '. It is already here.');
        return;
      }
      var undo = undoOf(row, answer, host);
      toast(said(row, answer), undo ? { label: 'Undo', onClick: undo } : undefined);
    });
  };

  D.stopCopy = function (one) {
    var body = {
      seasons: one.parts.map(function (p) { return p.season; }).filter(function (n, i, all) { return all.indexOf(n) === i; }),
      episodes: one.parts.map(function (p) { return [p.season, p.n]; })
    };
    // It stands at the panel's foot, with no tray to say a failure in.
    var foot = { failed: function (key, why) { window.UIFeedback.error(one.title + ': ' + why); } };
    send(one, 'quiet:' + one.key, address(one, 'stop'), body, foot, function () {
      toast('Stopped. The one you have stays.');
    });
  };

  D.another = function (row, host) {
    window.MM.api.post(address(row, 'another'), {}).then(function () {
      toast('Takes another copy of ' + row.title + '.');
      changed();
    }, function (err) {
      host.failed(row.key, window.MM.api.messageOf(err, FAILED), row.title);
    });
  };

  D.look = function (row, host, stops) {
    // No search would be made: that is said, and none is claimed.
    if (D.usedUp(stops)) {
      toast(D.usedUp(stops) + '. It goes on by itself.');
      return;
    }
    host.busy(row.key, true);
    window.MM.api.post(address(row, 'look'), {}).then(function (answer) {
      var spent = D.usedUp(answer.stops);
      // The title says itself that it is looked for; no search made, it is done with at once.
      if (spent) {
        host.busy(row.key, false);
        toast(spent + '. It goes on by itself.');
      } else host.looked(row.key);
      changed();
    }, function (err) {
      host.busy(row.key, false);
      host.failed(row.key, window.MM.api.messageOf(err, FAILED), row.title);
    });
  };
})();
