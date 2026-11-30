/* Another copy of a title whose Dolby Vision Profile 5 picture cannot play where it was sent:
 * Radarr or Sonarr deletes the copy there and downloads one without Dolby Vision in its place.
 *
 *   MM.anotherCopy.why(where)        what is said of the picture: where is "on Living Room",
 *                                    "in this browser"
 *   MM.anotherCopy.NOTE              the muted line under it: what the button does
 *   MM.anotherCopy.state(key)        a promise of {coming, tried}: whether one asked for is on
 *                                    its way, and whether one was asked for that is not; neither
 *                                    where that cannot be told
 *   MM.anotherCopy.question(title)   {title, body, yes, no} of what the person is asked first
 *   MM.anotherCopy.ask(key, title, started, how)  asks the person, unless how.answered yes
 *                                    already where the question could not be laid over, or the
 *                                    copy is how.deleted already, then the server, calling
 *                                    started() once they said yes: a promise of null where they
 *                                    said no or one is being asked for already, else of what came
 *                                    of it, {title, line, coming, retry}; how.waits() is called
 *                                    where a copy found there again is asked about after that
 *   MM.anotherCopy.DOWNLOADS         where what downloads is shown
 *   MM.anotherCopy.COMING            {title, line, coming} of one asked for before
 *
 * Requires: core/api.js, ui-feedback.js.
 */
(function (global) {
  'use strict';

  var MM = global.MM = global.MM || {};
  var URL = '/api/watch/another-copy/';
  var COMING = 'Another copy is on its way';
  var FAILED = 'Couldn’t get another copy';
  /* What each answer says; `retry` where asking again may help, `deleted` where the copy is gone
     already, so that asking again asks nothing first, and `playAgain` where the copy plays. */
  var SAID = {
    ok: { title: COMING, line: 'This copy was deleted. One without Dolby Vision downloads in its place and shows under Downloads.', coming: true },
    already_asked: { title: COMING, line: 'It shows under Downloads once it’s in.', coming: true },
    no_other_copy: { title: 'No other copy found right now', line: 'Nothing changed. Radarr or Sonarr may find one later.', retry: true },
    unreachable: { title: FAILED, line: 'mediaman couldn’t reach Radarr or Sonarr. Nothing changed.', retry: true },
    not_removed: { title: FAILED, line: 'Radarr or Sonarr couldn’t delete this copy, so nothing changed.', retry: true },
    removed_not_requested: { title: 'The old copy is deleted. The new one wasn’t requested.', line: 'Try again to ask Radarr or Sonarr for it.', retry: true, deleted: true },
    rate_limited: { title: FAILED, line: 'Too many tries. Wait a minute, then try again.', retry: true },
    not_dolby_vision: { title: 'Nothing to swap', line: 'Plex sees no Dolby Vision in this copy, so there’s nothing to swap.', playAgain: true },
    ask_first: { title: 'A copy is there again', line: 'Radarr or Sonarr has a file for it now. Try again to be asked before it is replaced.', retry: true },
    dv_unknown: { title: FAILED, line: 'Radarr or Sonarr can’t tell yet whether this copy is Dolby Vision. Try again after it has scanned the file. Nothing changed.', retry: true },
    not_in_arr: { title: FAILED, line: 'Radarr or Sonarr doesn’t manage this title, so mediaman can’t swap it. Nothing changed.' },
    not_set_up: { title: FAILED, line: 'Radarr or Sonarr isn’t set up. Ask an admin.' },
  };
  /* No answer, or none of the server's: the copy may have been deleted and another asked for. */
  var LOST = { title: 'No answer came back', line: 'The copy may still be on its way: look under Downloads in a moment.', coming: true };

  var asking = {};

  function question(title) {
    return {
      title: 'Replace this copy?',
      body: 'This copy of ' + (title || 'this title') + ' is deleted now. One without Dolby Vision downloads in its place and shows under Downloads.',
      yes: 'Replace copy',
      no: 'Cancel',
    };
  }

  function said(err) {
    if (err && err.status === 429) return Object.assign({}, SAID.rate_limited, { line: MM.api.messageOf(err, SAID.rate_limited.line) });
    if (err && SAID[err.error]) return SAID[err.error];
    if (!err || err.name === 'AbortError' || err.error === 'network_error' || !(err.status >= 400 && err.status < 500)) return LOST;
    return { title: FAILED, line: MM.api.messageOf(err, 'Nothing changed. Try again in a moment.'), retry: true };
  }

  MM.anotherCopy = {
    NOTE: 'Get another copy deletes this copy and downloads one without Dolby Vision.',
    DOWNLOADS: '/?dl=1',
    /* That one is on its way, as said where it was asked for before. */
    COMING: SAID.already_asked,
    why: function (where) {
      return 'Its Dolby Vision picture can’t play ' + where + ', and Plex can’t convert it.';
    },
    state: function (key) {
      return MM.api.get(URL + encodeURIComponent(key)).then(function (data) {
        return { coming: !!(data && data.on_its_way), tried: !!(data && data.tried) };
      }, function () { return { coming: false, tried: false }; });
    },
    question: question,
    ask: function (key, title, started, how) {
      if (asking[key]) return Promise.resolve(null);
      asking[key] = true;
      how = how || {};
      var confirm = function () {
        var q = question(title);
        return global.UIFeedback.confirm({
          title: q.title, body: q.body, confirmLabel: q.yes, confirmVariant: 'danger', cancelLabel: q.no,
        });
      };
      var post = function (body) {
        return MM.api.post(URL + encodeURIComponent(key), body).then(function () { return SAID.ok; });
      };
      var yes = how.answered || how.deleted ? Promise.resolve(true) : confirm();
      return yes.then(function (yes) {
        if (!yes) return null;
        if (started) started();
        if (!how.deleted) return post().then(null, said);
        // The copy deleted already, there is nothing to delete; a copy found there meanwhile is
        // asked about first, where the question can be laid over what asked.
        return post({ nothing_to_delete: true }).then(null, function (err) {
          if (!err || err.error !== 'ask_first') return said(err);
          if (how.answered) return SAID.ask_first;
          // What *started* said of asking goes while the person is asked.
          if (how.waits) how.waits();
          return confirm().then(function (again) {
            if (!again) return null;
            if (started) started();
            return post().then(null, said);
          });
        });
      }).then(function (out) {
        delete asking[key];
        return out;
      }, function () {
        delete asking[key];
        return null;
      });
    },
  };
})(window);
