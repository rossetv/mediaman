/* Another copy of a title that cannot play where it was sent: one press has the download engine fetch a
 * copy that plays and swap it in, the old file kept until the new one is in. The server holds the
 * swap, so it goes on when the card is closed and the page left.
 *
 *   MM.anotherCopy.open(host, o)   the card: why the file cannot play and one button; on the press the
 *                                  swap's steps, which it follows by asking the server until it ends
 *                                  or the card is closed; and what the end came to. Returns {close()}.
 *                                  o: key, reason (else the server's), onBack(), onPlay() (the new copy
 *                                  is in: start it again), bare (the host is a card already), failed
 *                                  (the card is here because a play failed: a swap that is done already
 *                                  is the last copy, which did not play either, and is offered again)
 *   MM.anotherCopy.follow(key, on, o)  the same with no card: on(said) is called as the swap changes,
 *                                  said being say()'s; o.reason and o.failed as above, o.poor and
 *                                  o.admin as for say(). Returns {press(), close()}
 *   MM.anotherCopy.say(data, why, o)  what is said of the server's answer: {name, kind, title, line,
 *                                  note}, and `at`, `done`, `label`, as the kind has them. With o.poor
 *                                  the file plays but looks or sounds poor: the words say so (for an
 *                                  admin where o.admin), with `short` for a row, `steps` for a run and
 *                                  `again` where a done swap may be asked for once more
 *   MM.anotherCopy.steps(at, words)   the list of a run's steps, the one under way marked
 *   MM.anotherCopy.WRONG_TITLE     {title, line}: what is said of a file that no other copy mends, as Plex has
 *                                  it under another title. tv.js, which cannot load this page's scripts, has it too
 *
 * Requires: core/api.js, core/dom.js.
 */
(function (global) {
  'use strict';

  var MM = global.MM = global.MM || {};
  var URL = '/api/watch/another-copy/';

  /* ---- the swap, followed ---- */

  var POLL_MS = 3000;
  // A download takes minutes to hours, and nothing changes in it that a person waits on by the second.
  var DOWNLOAD_POLL_MS = 30000;
  var UNDER_WAY = { looking: 0, downloading: 1, replacing: 2 };
  var STEPS = ['Looking for a copy that plays', 'Downloading it', 'Replacing the old copy'];
  // The second of them while the copy found is not fetched yet for want of room.
  var WAITS = 'Waiting for room on the disk';
  var LEAVE = 'You can leave this page — the copy keeps coming.';
  var OFFER_TITLE = 'This file can’t play here';
  // Only a Dolby Vision 5 file has a rule for a copy that plays; any other is a different release, with no proof.
  var OFFER_NOTE = 'Get another copy fetches a different copy of this title. It takes a few minutes.';
  var OFFER_NOTE_DOLBY = 'Get another copy replaces it with a copy without Dolby Vision that plays here. It takes a few minutes.';
  var NOTHING_REMOVED = 'Nothing was removed.';
  // The server's own words for a retry that already say what became of the old file.
  var SAYS_OLD_FILE = /old copy is still there/;
  var UNPLAYABLE = 'Plex can’t convert it, and it can’t play on this device.';
  /* What each end says. Nothing was removed unless the new copy is in. *says* is where the server's
     own words for it, which name what went wrong, are said in place of the line and the note. */
  var ENDS = {
    waiting: { title: 'No other copy yet', line: 'No copy that plays here is available yet. Nothing was removed.', lineDolby: 'No copy without Dolby Vision is available yet. Nothing was removed.', note: 'mediaman checks again daily and swaps it in when one appears.' },
    retry: { title: 'Couldn’t finish getting a copy', line: 'mediaman found a copy but couldn’t finish. The file you have is untouched.', note: 'mediaman tries again daily.', says: true },
    limit: { title: 'Swapped as often as allowed', line: 'This title has had its copy swapped as many times as mediaman allows. Nothing changed.' },
    not_in_arr: { title: 'This can’t be swapped', line: 'mediaman has nowhere to get another copy of this title from. Nothing changed.', says: true },
  };
  var NOT_EITHER = 'The new copy didn’t play here either.';
  var START_FAILED = 'Couldn’t start it. Nothing changed. Try again in a moment.';

  /* Where the file plays, but poorly. */
  var POOR = {
    line: 'If it stops, stutters, or looks or sounds wrong, mediaman can get a different copy.',
    note: 'The one here stays until the new one is in.',
    steps: ['Look for a copy', 'Download it', 'Swap it in'],
    rows: ['Looking for another copy…', 'Another copy is coming', 'Swapping it in'],
    // The second of each while the copy found is not fetched yet for want of room.
    waitsStep: 'Wait for room on the disk',
    waitsRow: 'Another copy waits for room on the disk',
    leave: 'You can close this. The one here plays on until the new one is in.',
    twice: 'It has been replaced twice, which is the most it does by itself. ',
  };

  /* What is said of the server's answer *data*, whatever draws it: {name, kind, title, line,
     note}, with `at` (the step under way) for a run, and `label` for the offer, which says *why*
     the file cannot play where it is given. */
  function say(data, why, o) {
    var said = plain(data, why);
    return o && o.poor ? poorly(said, data, o.admin) : said;
  }

  function plain(data, why) {
    var s = data && data.step;
    if (UNDER_WAY[s] !== undefined) {
      var at = UNDER_WAY[s];
      var waits = s === 'downloading' && data.waits === true;
      return { name: 'run-' + (waits ? 'waiting' : s), kind: 'run', at: at, waits: waits, title: 'Getting another copy', line: (waits ? WAITS : STEPS[at]) + ' (' + (at + 1) + ' of ' + STEPS.length + ')', note: LEAVE };
    }
    if (s === 'done') {
      // The server's own words where it has them, as when the file was changed by someone else meanwhile.
      return { name: 'done', kind: 'end', done: true, title: 'Another copy is ready', line: data.reason || 'The new copy is in. It plays here now.' };
    }
    if (ENDS[s]) {
      var e = ENDS[s];
      var told = e.says && data.reason;
      var plain = e.lineDolby && /Dolby Vision/.test(why || '') ? e.lineDolby : e.line;
      // The server says the old copy is there only where it can see its file: the card says the rest.
      var note = told ? (s === 'retry' && !SAYS_OLD_FILE.test(told) ? NOTHING_REMOVED : '') : e.note || '';
      return { name: s, kind: 'end', title: e.title, line: told || plain, note: note };
    }
    var cause = why || (data && data.reason);
    // Why mediaman gave up on the copies comes before why the file cannot play.
    var line = data && data.gave_up ? data.reason : data && data.again ? NOT_EITHER : cause || UNPLAYABLE;
    return { name: 'offer', kind: 'offer', title: OFFER_TITLE, line: line, note: /Dolby Vision/.test(cause || '') ? OFFER_NOTE_DOLBY : OFFER_NOTE, label: data && data.tried ? 'Try again' : 'Get another copy' };
  }

  function poorly(v, data, admin) {
    var twice = POOR.twice + (admin ? 'Allow a refused copy, or change the quality it aims for.' : 'If it still won’t play, an admin needs to look at it.');
    if (v.kind === 'offer') {
      v.title = 'Another copy';
      v.line = POOR.line;
      v.note = POOR.note;
      v.label = v.short = 'Get another copy';
    } else if (v.kind === 'run') {
      v.steps = v.waits ? [POOR.steps[0], POOR.waitsStep, POOR.steps[2]] : POOR.steps;
      v.line = v.short = v.waits ? POOR.waitsRow : POOR.rows[v.at];
      v.note = POOR.leave;
    } else if (v.done) {
      v.title = 'The new copy is in';
      v.line = data.reason || 'Press play to try it.';
      v.note = data.spent ? twice : '';
      v.again = data.spent ? null : 'That one didn’t play either';
      v.short = 'Replaced. Press play to try it';
    } else if (v.name === 'limit') {
      v.line = twice;
      v.short = 'Replaced as often as it may be';
    } else if (v.name === 'waiting') {
      v.line = 'No other copy yet. Nothing was removed.';
      v.short = 'No other copy yet. It looks again every day';
    } else {
      v.short = v.name === 'retry' ? 'It couldn’t finish. It tries again daily' : v.title;
    }
    return v;
  }

  // The followers of each title, so that a press from one is heard by the rest at once.
  var live = {};

  /* Asks the server where the swap of *key* is, as often as the swap goes on, and calls *on*(what
     is said of it, as say() gives it, and `error` where a press did not start it) as it changes.
     *o.reason* is why the file cannot play, in place of the server's; *o.failed* that a play has
     failed, so that a swap done before the first answer is the copy that did not play. Returns {press(), close()}:
     the press starts the swap; a swap goes on without a closed follower. */
  function follow(key, on, o) {
    o = o || {};
    var url = URL + encodeURIComponent(key);
    var showing = null;
    var timer = null, polling = false, closed = false, ended = false;
    var asked = false, lostPost = false;
    // The server keeps a swap as done for ever: at a failed play, the first answer's done is old news.
    var heard = false, old = false, oldAtPress = false, posting = false, presses = 0;

    /* *quiet*: asked for before a press had its answer, so that a done it finds is still the old one. */
    function hear(data, quiet) {
      if (!data) return data;
      if (!heard) { heard = true; old = Boolean(o.failed) && data.step === 'done'; }
      else if (data.step && data.step !== 'done') old = false;
      if (data.step !== 'done' || !(old || quiet && oldAtPress)) return data;
      // The copy that did not play is the last the title may have where the server says so.
      return data.spent ? { step: 'limit' } : { step: null, reason: data.reason, again: true };
    }

    function emit(data, error) {
      if (closed) return;
      var said = say(data, o.reason, o);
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
      live[key] = (live[key] || []).filter(function (f) { return f !== me; });
    }

    /* A press of another follower of the title: asked again, where this one waited on the press. */
    function nudge() {
      if (closed || ended || polling) return;
      if (timer) { clearTimeout(timer); timer = null; }
      poll();
    }
    var me = { nudge: nudge };

    /* *quiet*: the answer was asked for before a press, or while one is on its way, and may not know of it. */
    function apply(data, quiet) {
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
      } else if (!quiet && showing !== 'offer') {
        // Nothing is under way after all: no step is left standing where the offer is the way on.
        showing = null;
        emit(data);
      }
    }

    function poll() {
      timer = null;
      if (closed || ended || polling) return;
      polling = true;
      var press0 = presses, early = posting;
      var got = function (data) {
        polling = false;
        if (closed || ended) return;
        // An answer that could not be read leaves the card as it is; the next one is asked for.
        var quiet = early || press0 !== presses || posting;
        if (data) apply(hear(data, quiet), quiet); else if (!showing) emit(null);
        schedule();
      };
      MM.api.get(url).then(got, function () { got(null); });
    }

    function schedule() {
      // Nothing is under way while the offer shows: the press is what starts it.
      if (closed || ended || timer || polling || document.hidden || showing === 'offer') return;
      timer = setTimeout(MM.api.poll(poll), showing === 'run-downloading' || showing === 'run-waiting' ? DOWNLOAD_POLL_MS : POLL_MS);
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
      posting = true;
      presses++;
      oldAtPress = old;
      MM.api.post(url).then(function (data) {
        posting = false;
        // The press's own answer may be an end already: no wait for the next ask to say so.
        heard = true;
        document.dispatchEvent(new CustomEvent('mediaman:poll:now', { detail: { by: 'copy' } }));
        if (data && data.step) (live[key] || []).slice().forEach(function (f) { if (f !== me) f.nudge(); });
        if (!closed && data && data.step) apply(hear(data));
      }, function (err) {
        posting = false;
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
    (live[key] = live[key] || []).push(me);
    poll();
    return { press: press, close: close };
  }

  /* ---- the card ---- */

  var el = global.MM.dom.el;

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

  function steps(at, words) {
    var list = el('ol', 'copy-steps');
    (words || STEPS).forEach(function (text, i) { list.appendChild(row(i < at ? 'done' : i === at ? 'now' : 'next', text)); });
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
        parts = [steps(v.at, v.waits ? [STEPS[0], WAITS, STEPS[2]] : null), note(v.note)];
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

    ctl = follow(o.key, draw, { reason: o.reason, failed: o.failed });
    return { close: close };
  }

  var WRONG_TITLE = {
    title: 'Wrong title in Plex',
    line: 'Plex has this file under the wrong title. ' + (document.body.hasAttribute('data-admin')
      ? 'Put it right in Plex with Fix Match.' : 'An admin can put it right in Plex with Fix Match.'),
  };

  MM.anotherCopy = { open: open, follow: follow, say: say, steps: steps, WRONG_TITLE: WRONG_TITLE };
})(window);
