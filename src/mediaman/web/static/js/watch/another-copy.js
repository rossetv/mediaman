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
 *   MM.anotherCopy.open(host, o)     the card that is the whole of asking: why the file cannot play
 *                                    and one button; on the press the swap's steps, which it
 *                                    follows by asking the server until it ends or the card is
 *                                    closed; and what the end came to. Returns {close()}.
 *                                    o: key, reason (else the server's), onBack(), onPlay() (the
 *                                    new copy is in: start it again)
 *
 * Requires: core/api.js, core/dom.js, ui-feedback.js.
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

  /* ---- the swap, followed ---- */

  var POLL_MS = 3000;
  var UNDER_WAY = { looking: 0, downloading: 1, replacing: 2 };
  var STEPS = ['Looking for a copy that plays', 'Downloading it', 'Replacing the old copy'];
  var LEAVE = 'You can leave this page — the copy keeps coming.';
  var OFFER_TITLE = 'This file can’t play here';
  var OFFER_NOTE = 'Get another copy replaces it with a version that plays everywhere. It takes a few minutes.';
  var UNPLAYABLE = 'Plex can’t convert it, and it can’t play on this device.';
  /* What each end says. Nothing was removed unless the new copy is in. *says* is where the server's
     own words for it, which name what went wrong, are said in place of the line and the note. */
  var ENDS = {
    waiting: { title: 'No other copy yet', line: 'No copy that plays here is available yet. Nothing was removed.', note: 'mediaman checks again daily and swaps it in when one appears.' },
    retry: { title: 'Couldn’t finish getting a copy', line: 'mediaman found a copy but couldn’t finish. The file you have is untouched.', note: 'mediaman tries again daily.', says: true },
    limit: { title: 'Swapped as often as allowed', line: 'This title has had its copy swapped as many times as mediaman allows. Nothing changed.' },
    not_in_arr: { title: 'This can’t be swapped', line: 'Radarr or Sonarr doesn’t have this title, so mediaman has nowhere to get another copy from. Nothing changed.', says: true },
  };
  var START_FAILED = 'Couldn’t start it. Nothing changed. Try again in a moment.';

  /* What is said of the server's answer *data*, whatever draws it: {name, kind, title, line,
     note}, with `at` (the step under way) for a run, and `label` for the offer, which says *why*
     the file cannot play where it is given. */
  function say(data, why) {
    var s = data && data.step;
    if (UNDER_WAY[s] !== undefined) {
      var at = UNDER_WAY[s];
      return { name: 'run-' + s, kind: 'run', at: at, title: 'Getting another copy', line: STEPS[at] + ' (' + (at + 1) + ' of ' + STEPS.length + ')', note: LEAVE };
    }
    if (s === 'done') {
      return { name: 'done', kind: 'end', done: true, title: 'Another copy is ready', line: 'The new copy is in. It plays here now.' };
    }
    if (ENDS[s]) {
      var e = ENDS[s];
      var told = e.says && data.reason;
      return { name: s, kind: 'end', title: e.title, line: told || e.line, note: told ? '' : e.note || '' };
    }
    return { name: 'offer', kind: 'offer', title: OFFER_TITLE, line: why || (data && data.reason) || UNPLAYABLE, note: OFFER_NOTE, label: data && data.tried ? 'Try again' : 'Get another copy' };
  }

  /* Asks the server where the swap of *key* is, as often as the swap goes on, and calls *on*(what
     is said of it, as say() gives it, and `error` where a press did not start it) as it changes.
     *o.reason* is why the file cannot play, in place of the server's. Returns {press(), close()}:
     the press starts the swap; a swap goes on without a closed follower. */
  function follow(key, on, o) {
    o = o || {};
    var url = URL + encodeURIComponent(key);
    var showing = null;
    var timer = null, polling = false, closed = false, ended = false;
    var asked = false, lostPost = false;

    function emit(data, error) {
      if (closed) return;
      var said = say(data, o.reason);
      // An error is said again where it is the same offer.
      if (said.name === showing && !error) return;
      showing = said.name;
      said.error = error || null;
      asked = said.kind !== 'offer';
      on(said);
    }

    function stop() {
      ended = true;
      if (timer) { clearTimeout(timer); timer = null; }
      document.removeEventListener('visibilitychange', onVisible);
    }

    function apply(data) {
      var s = data && data.step;
      if (UNDER_WAY[s] !== undefined || s === 'done' || ENDS[s]) {
        if (s === 'done' || ENDS[s]) stop();
        emit(data);
      } else if (!showing) {
        emit(data);
      } else if (lostPost) {
        // The press never reached the server: nothing is under way.
        lostPost = false;
        showing = null;
        emit(data, START_FAILED);
      }
    }

    function poll() {
      timer = null;
      if (closed || ended || polling) return;
      polling = true;
      var got = function (data) {
        polling = false;
        if (closed) return;
        // An answer that could not be read leaves the card as it is; the next one is asked for.
        if (data) apply(data); else if (!showing) emit(null);
        schedule();
      };
      MM.api.get(url).then(got, function () { got(null); });
    }

    function schedule() {
      // Nothing is under way while the offer shows: the press is what starts it.
      if (closed || ended || timer || polling || document.hidden || showing === 'offer') return;
      timer = setTimeout(poll, POLL_MS);
    }

    function onVisible() {
      if (document.hidden || closed || ended || polling) return;
      if (timer) { clearTimeout(timer); timer = null; }
      if (showing !== 'offer') poll();
    }

    function press() {
      if (asked || closed) return;
      asked = true;
      lostPost = false;
      showing = null;
      apply({ step: 'looking' });
      MM.api.post(url).then(function (data) {
        // The press's own answer may be an end already: no wait for the next ask to say so.
        if (!closed && data && data.step) apply(data);
      }, function (err) {
        if (closed) return;
        // No answer, or a server's trouble: the swap may be under way, and the server says so.
        if (!err || err.name === 'AbortError' || !(err.status >= 400 && err.status < 500)) { lostPost = true; return; }
        showing = null;
        emit(null, MM.api.messageOf(err, START_FAILED));
      });
      poll();
    }

    function close() {
      closed = true;
      stop();
    }

    document.addEventListener('visibilitychange', onVisible);
    poll();
    return { press: press, close: close };
  }

  /* ---- the card ---- */

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text) n.textContent = text;
    return n;
  }

  /* One row of the steps: *mode* is done, now or next. */
  function row(mode, text) {
    var li = el('li', 'copy-step is-' + mode);
    li.appendChild(mode === 'done' ? MM.dom.icon('i-check') : el('span', mode === 'now' ? 'copy-step-dot' : 'copy-step-hollow'));
    var t = el('div', 'copy-step-text');
    t.appendChild(el('span', '', text));
    if (mode === 'now') t.appendChild(el('div', 'copy-bar')).appendChild(el('i'));
    li.appendChild(t);
    if (mode === 'now') li.setAttribute('aria-current', 'step');
    return li;
  }

  function steps(at) {
    var list = el('ol', 'copy-steps');
    STEPS.forEach(function (text, i) { list.appendChild(row(i < at ? 'done' : i === at ? 'now' : 'next', text)); });
    return list;
  }

  /* Draws the card over *host* and follows the swap of *o.key*; a swap goes on without it. With
     *o.bare* the host is the card already: its own, hidden words are left as they are. */
  function open(host, o) {
    var card = null, ctl = null, closed = false;

    function draw(v) {
      if (closed) return;
      var fresh = !card;
      if (fresh) {
        card = el('div', 'copy-card' + (o.bare ? ' is-bare' : ' player-card player-message'));
        if (!o.bare) {
          card.setAttribute('role', 'group');
          card.setAttribute('aria-live', 'polite');
          card.setAttribute('aria-labelledby', 'copy-card-title');
          card.tabIndex = -1;
        }
        host.appendChild(card);
      }
      card.textContent = '';
      var head = el('p', 'player-card-title', v.title);
      head.id = 'copy-card-title';
      card.appendChild(head);
      var line = function (text) { return el('p', 'player-card-line player-card-line--full', text); };
      var note = function (text) { return text ? el('span', 'player-card-note', text) : null; };
      var acts = [['Back', function () { if (o.onBack) o.onBack(); }]];
      var parts;
      if (v.kind === 'run') {
        parts = [steps(v.at), note(v.note)];
      } else if (v.done) {
        var all = el('ol', 'copy-steps');
        STEPS.forEach(function (text) { all.appendChild(row('done', text)); });
        parts = [all, note(v.line)];
        acts.unshift(['Play', function () { close(); if (o.onPlay) o.onPlay(); }]);
      } else if (v.kind === 'offer') {
        parts = [line(v.line), note(v.note), v.error ? el('span', 'player-card-note copy-error', v.error) : null];
        acts.unshift([v.label, function () { ctl.press(); }]);
      } else {
        parts = [line(v.line), note(v.note)];
      }
      parts.forEach(function (p) { if (p) card.appendChild(p); });
      var bar = el('div', 'player-card-actions');
      acts.forEach(function (a, n) {
        var b = el('button', 'player-pill' + (n ? '' : ' player-pill--primary'), a[0]);
        b.type = 'button';
        b.addEventListener('click', a[1]);
        bar.appendChild(b);
      });
      card.appendChild(bar);
      // A press meant for the picture is not for a button of a card that came by itself.
      (o.bare ? host : card).focus();
    }

    function close() {
      closed = true;
      if (ctl) ctl.close();
      if (card) { card.remove(); card = null; }
    }

    ctl = follow(o.key, draw, { reason: o.reason });
    return { close: close };
  }

  MM.anotherCopy = {
    open: open,
    follow: follow,
    say: say,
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
