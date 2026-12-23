/* What plays on the person's TV: the small bar on every page and the remote it opens
 * (_tv_remote.html; the server's side is routes/tv.py).
 *
 *   MM.tvRemote.open(tv)   opens the remote; tv is a TV as the API gives it, or its id.
 *   MM.tvRemote.plays(key) whether a TV plays that title, as last heard.
 *   MM.tvRemote.drop(id)   lets go, without a word, of a TV the person has just unpaired.
 *   MM.tvRemote.listed()   the list of TVs as asked for a moment ago, or null.
 *
 * Every page asks once what plays. While something does, the bar asks every few seconds and the
 * open remote every second; both far less while the page is hidden, and not at all when nothing
 * plays. Nothing here is the truth: the TV, another tab and another phone act too. What the person
 * has just set is shown until the TV has carried it out, then the TV's own word is again.
 *
 * A Chromecast that this browser plays on, and that no player follows, is one of the TVs here: it is
 * heard of and steered by watch/cast-sender.js, where the page has it, and not by the server.
 *
 * While one of the person's TVs has Search ask its phones for the words, a box shows over the bar:
 * what is typed there goes to POST /api/tvs/<id>/search and shows on the TV as it is typed. While a
 * TV shows the app (someone is chosen on it), the page asks now and then, to see such an ask come.
 *
 * Audio & subtitles is the player's own chooser (watch/tracks.js): a pick is kept for the title
 * (PUT /api/watch/tracks/<key>), then the TV starts the picture again where it is, with it. Its
 * Reduce loud sounds is the person's own (PUT /api/account/playback); over someone else's play on
 * a TV it is theirs, which the TV changes and starts their play again with (command `loud`).
 *
 * The episode before starts as any title does, POST /api/tvs/<id>/play from its beginning, with the
 * quality, autoplay and subtitles Off that the next episode keeps. A step to another episode and a
 * stop are each offered back for a few seconds (Undo): the title that played starts again where it was.
 *
 * Requires: core/api.js, core/dom.js, modal-a11y.js, ui-feedback.js, watch/tracks.js.
 */
(function (global) {
  'use strict';

  var MM = global.MM;
  var mini = document.getElementById('tv-mini');
  var askBox = document.getElementById('tv-ask');
  var root = document.getElementById('tv-remote');
  if (!mini || !root) return;

  // The player fills the screen with controls of its own: the remote opens over it, the bar does not.
  var hasBar = !document.getElementById('player');

  var LIST = '/api/tvs';
  var OPEN_MS = 1000;
  var BAR_MS = 5000;
  var HIDDEN_MS = 30000;
  var RETRY_MS = 3000;
  var LIMITED_MS = 10000;
  var TICK_MS = 500;
  var GAP_MS = 200; // between two commands, so that a dragged volume is not a hundred
  var KEY_SEEK_MS = 300; // after the last press of an arrow
  var HOLD_MS = 15000; // that what the person set is shown without a word of the TV
  var ANSWER_MS = 10000;
  var CALL_OFF_MS = 10000; // that a TV which was starting is waited for
  var RESTART_HOLD_MS = 12000; // that a TV is shown carrying on through a restart of mediaman, before it is said
  var RESUME_MS = 1800000; // that the server starts a play lost in a restart again (RESUME_WINDOW_SECONDS)
  var STEP_MS = 1000;
  var EXIT_MS = 250;
  var LEAVE_MS = 150; // --dur-fast
  var BACK_S = 10;
  var FWD_S = 30;
  var SUM_MS = 700; // after the last of presses in a row, that the next starts a sum of its own
  var LOST_LINE_S = 15; // that a TV no longer heard is said to be reconnected to, before it is said not to answer
  var HINTED = 'mm.tv.hinted';
  var HINT_MS = 6000; // that the first remote says the TV carries on
  var WITH_MS = 9000; // that the line asks whom it is watched with, from the last press on it
  var WITH_HELD_MS = 2000; // and on, while the pointer or the keyboard is in it
  var WITH_KEPT_MS = 4000; // that a press on it stands for what the server has not said yet
  var WITH_GLIDE_MS = 250; // that its words and buttons take to where a change of its words puts them
  var WITH_OUT_MS = 100; // that words another sentence takes the place of fade out in
  var WITH_IN_MS = 150; // and that sentence fades in, once they are gone
  var WITH_LINE_PX = 24; // taller than which its words are on two lines
  var WITH_TWICE_MS = 400; // within which a second press on one of its buttons is the first one's bounce
  var WITH_ASKED = 'mm-tv-with'; // what this page asked it of by itself already
  var WITH_ASKED_MAX = 12;
  var FAILS = 2; // polls in a row before it is said
  /* Cuts in the bar for chapters stay at least this many pixels apart, and from its ends; a chapter
     this near the edge of an intro or the credits is cut on that edge. */
  var GAP_APART_PX = 8;
  var DISMISSED = 'mm.tv.dismissed';
  var ASKED_MS = 5000; // while a TV asks for words, to see the ask end
  var APP_MS = 1500; // while a TV shows the app, so that its ask shows here as it comes
  var TYPE_MS = 250; // typing at rest, before the words go to the TV
  var CAST = 'cast';

  /* A Chromecast is never sent the original: mediaman cannot know what it plays. The last word is
     the Quality pill's. */
  var QUALITIES = [
    ['original', 'Original', 'As it is, where the TV plays it', 'Original'],
    ['auto', 'Automatic', 'Converted, smoother on weak Wi-Fi', 'Auto'],
    ['best', '1080p', '8 Mbps', '1080p'],
    ['1080p-5000', '1080p', '5 Mbps', '1080p'],
    ['medium', '720p', '4 Mbps', '720p'],
    ['720p-2000', '720p', '2 Mbps', '720p'],
    ['low', '480p', '1.5 Mbps', '480p'],
  ];
  /* The row a play's automatic step plays on, which a hand-picked quality never has. */
  function stepRow(what) {
    var step = what.adapt && what.adapt.step;
    return QUALITIES.filter(function (q) { return q[0] === step && step !== 'original' && step !== 'auto'; })[0];
  }
  /* What the Original row says, by why the server did not send the picture as it is. */
  var ROW_WHY = {
    dolby_vision: 'Dolby Vision 5 · this TV can’t show it',
    browser_cannot_play: 'This TV can’t show its picture',
    too_big_to_level: 'Too big to level: turn off Reduce loud sounds',
    cannot_level: 'Can’t level its sound: turn off Reduce loud sounds',
    image_subtitles: 'Not with these subtitles: turn them off',
    subtitle_unreadable: 'Not with these subtitles: turn them off',
    plex_converts: 'Plex converts this file',
    start_failed: 'Didn’t play on this TV · try again',
  };
  var ROW_NOT_PLAYED = 'Didn’t play on this TV';
  /* Why the server did not start the original, where something fell back: not a setting the person holds. */
  var FELL_BACK = { start_failed: 1, dolby_vision: 1, browser_cannot_play: 1, plex_converts: 1 };
  var NOT_EITHER = 'The original didn’t play on the TV, and neither did a converted copy.';
  var FAILED = {
    gone: 'The stream ended.',
    tv: 'The TV couldn’t open the picture.',
    cut_off: 'mediaman couldn’t get the rest of it from Plex.',
    not_coming: 'mediaman couldn’t get it from Plex.',
    unreachable: 'mediaman couldn’t reach Plex.',
    not_found: 'It is no longer in the library.',
    too_many_streams: 'You’re watching on three screens, the most at once.',
    track_unavailable: 'Plex can’t play the audio or subtitles chosen.',
    rate_limited: 'Too many tries. Wait a minute.',
    not_set_up: 'Plex isn’t set up.',
    another_title: MM.anotherCopy.WRONG_TITLE.line,
    unplayable: 'Plex can’t play this file.',
    unplayable_dolby_vision_5: 'Its Dolby Vision picture can’t play on the TV, and Plex can’t convert it.',
  };
  // What no try can mend: no Try again is offered for it.
  var FOR_GOOD = { another_title: 1, unplayable: 1, unplayable_dolby_vision_5: 1 };
  var REFUSED = {
    tv_off: 'The TV isn’t answering. Check it still shows mediaman.',
    in_use: 'Someone else is watching on that TV.',
    stale: 'Something else plays on the TV now.',
    stale_after: 'Something else has played on the TV since.',
    not_playing: 'Nothing is playing on the TV now.',
    no_next: 'There is no next episode.',
    too_many_streams: 'You’re watching on three screens, the most at once. Stop one, then try again.',
    rate_limited: 'Too many tries. Wait a minute.',
    unreachable: 'mediaman couldn’t reach Plex. Try again in a moment.',
    track_unavailable: 'Plex can’t play the audio or subtitles chosen.',
    not_found: 'It is no longer in the library.',
    not_set_up: 'Plex isn’t set up.',
    another_title: MM.anotherCopy.WRONG_TITLE.line,
    unplayable: 'This file can’t play here. Plex can’t play this file.',
    unplayable_dolby_vision_5: 'Its Dolby Vision picture can’t play on the TV, and Plex can’t convert it.',
  };
  var STILL_S = 600; // that a question waits
  // Why a TV is no longer the person's, as a 410 says.
  var UNPAIRED = ['removed', 'left', 'account'];
  // A later press won: what the person sees is already that.
  var SILENT = ['superseded', 'replaced'];
  // What a TV going from one stream to the next answers for a moment: a press is sent once more.
  var PASSING = ['stale', 'not_playing'];
  var AGAIN_MS = 1500;
  var NOTE_MS = 6000; // that a press the TV refused is said on the card

  function $(sel) { return root.querySelector(sel); }
  function m(sel) { return mini.querySelector(sel); }
  var els = {
    title: $('[data-title]'), subtitle: $('[data-subtitle]'), hint: $('[data-hint]'), say: $('[data-say]'),
    sayIco: $('[data-say-ico]'), retry: $('[data-retry]'),
    who: $('[data-who]'), withRow: $('[data-with]'),
    ring: $('[data-ring]'), mid: $('[data-mid]'), bottom: $('[data-bottom]'), top: $('[data-head]'), ctl: $('[data-ctl]'),
    seekRow: $('[data-seek-row]'), seek: $('[data-seek]'), played: $('[data-played]'), thumb: $('[data-thumb]'),
    marks: $('[data-marks]'), hover: $('[data-seek-hover]'), bubble: $('[data-bubble]'), sum: $('[data-sum]'),
    bubbleTitle: $('[data-bubble-title]'), bubbleTime: $('[data-bubble-time]'), bubbleBy: $('[data-bubble-by]'),
    elapsed: $('[data-elapsed]'), remaining: $('[data-remaining]'),
    play: $('[data-play]'), mute: $('[data-mute]'), volume: $('[data-volume]'), vol: $('[data-vol]'),
    prev: $('[data-prev]'), next: $('[data-next]'), chapters: $('[data-menu="chapters"]'), more: $('[data-menu="more"]'),
    quality: $('[data-menu="quality"]'), qualityName: $('[data-quality-name]'),
    bring: $('[data-bring]'), bringIco: $('[data-bring-ico]'), bringText: $('[data-bring-text]'),
    playOn: $('[data-play-on]'), chipDot: $('[data-chip-dot]'), chipIco: $('[data-chip-ico]'), chipName: $('[data-chip-name]'), chipWhose: $('[data-chip-whose]'),
    stop: $('[data-stop]'), sess: $('[data-sess]'), card: $('[data-card]'), keysEp: $('[data-keys-ep]'),
    cardTitle: $('[data-card-title]'), cardLine: $('[data-card-line]'), cardNote: $('[data-card-note]'), cardActions: $('[data-card-actions]'), cardLink: $('[data-card-link]'),
    cardNext: $('[data-card-next]'), cardPic: $('[data-card-pic]'), cardWhat: $('[data-card-what]'), cardWhen: $('[data-card-when]'),
    status: $('[data-status]'), po: $('[data-po]'), poTitle: $('[data-po-title]'),
    poBody: $('[data-po-body]'), poList: $('[data-po-list]'), poNote: $('[data-po-note]'), poGroup: $('[data-po-group]'), poKeys: $('[data-po-keys]'), poKeysHead: $('[data-po-keys-head]'),
    skip: $('[data-skip]'), skipText: $('[data-skip-text]'),
    sheet: $('[data-sheet]'), glass: $('[data-glass]'), veil: $('[data-veil]'), hero: $('[data-hero]'), art: $('[data-morph-art]'),
  };
  var live = MM.dom.qa('[data-live]', root);
  var arts = MM.dom.qa('[data-art]', root);

  var tv = null; // the TV shown, as last heard
  var others = []; // the person's TVs with something playing
  var heardAt = 0; // when the request of that was sent
  var place = { s: 0, at: 0 }; // where it plays, and when that was so
  var wants = {}; // what the person set that the TV has not carried out: kind -> {value, id, until}
  var gone = null; // how the play ended that was shown: {reason, last, tv}
  var seen = null; // the play last shown, {play_id, rating_key, ...}
  var counted = null; // the play whose countdown the card showed
  var restarted = null; // mediaman was heard to have restarted under the play shown: {id, at}, of its TV
  var stopLater = null; // a Stop pressed before the TV picked up a play lost in a restart: {id, key, until}
  var starting = {}; // by TV: whether a press that starts a stream is not answered yet
  var leaving = null; // a stop of this page under way: what it is for
  var fails = 0;
  var offline = false;
  var isOpen = false;
  var letGo = null;
  var drag = null; // {play, t} while a finger or the mouse holds the seek bar
  var keySeek = null;
  var menuOpen = null; // {kind, from}
  var cardKey = null;
  var asks = false; // whether the card is one to be answered, with all else out of reach
  var timer = null;
  var asking = false; // a poll under way
  var note = null; // a press the TV refused, as said on the card: {text, until}
  var ended = false; // signed out, or not let in: nothing more is asked
  var me = mini.getAttribute('data-me') || '';
  var dismissed = '';
  try { dismissed = global.sessionStorage.getItem(DISMISSED) || ''; } catch (e) { /* no storage */ }

  function now() { return Date.now(); }
  function isHidden() { return !!document.hidden; }
  function fmt(s) {
    s = Math.max(0, Math.floor(s || 0));
    var h = Math.floor(s / 3600);
    var min = Math.floor(s / 60) % 60;
    var sec = s % 60;
    return (h ? h + ':' + (min < 10 ? '0' : '') : '') + min + ':' + (sec < 10 ? '0' : '') + sec;
  }
  function episode(p) { return p && p.season != null && p.episode != null; }
  function code(p, between) { return 'S' + p.season + (between || ' ') + 'E' + p.episode; }
  function play() { return tv && tv.play; }
  function about() { return play() || (gone && gone.last) || seen; }
  var sender = null; // of the Chromecast
  function kind() { var t = tv || (gone && gone.tv); return t ? t.kind : ''; }
  function isCast() { return kind() === CAST; }
  // A Chromecast is steered without mediaman.
  function isOff() { return offline && !isCast(); }
  function name() { return (tv && tv.name) || (gone && gone.tv.name) || 'the TV'; }
  // A stream that stopped or never came is not the TV failing to play: said as its card says it.
  /* Refused for the title and not for the TV, so it would be refused on this device too. */
  function wrongTitle(p) { return !!p && p.state === 'failed' && p.error === 'another_title'; }
  function failedSay(p, n, other) {
    return p.error === 'cut_off' ? 'Stopped coming to ' + n : p.error === 'not_coming' ? 'Didn’t start on ' + n : other + n;
  }
  function duration() { var p = about(); return (p && p.duration_s) || 0; }
  // By the attribute: an SVG icon has no such property.
  function setHidden(el, off) { if (el.hasAttribute('hidden') !== off) el.toggleAttribute('hidden', off); }
  /* What opens in the remote goes as it came: out of reach at once, then out of sight. */
  var leaves = new Map(); // what is on its way out, and its timer
  function enter(el) {
    clearTimeout(leaves.get(el));
    leaves.delete(el);
    el.classList.remove('is-leaving');
    el.inert = false;
    el.hidden = false;
  }
  function leave(el) {
    if (el.hidden || leaves.has(el)) return;
    el.inert = true;
    if (global.matchMedia('(prefers-reduced-motion: reduce)').matches) { el.hidden = true; return; }
    el.classList.add('is-leaving');
    leaves.set(el, setTimeout(function () {
      leaves.delete(el);
      el.classList.remove('is-leaving');
      el.hidden = true;
    }, LEAVE_MS));
  }
  function attr(el, key, value) { if (el.getAttribute(key) !== value) el.setAttribute(key, value); }
  /* *undo*, where given, is offered on the toast as Undo. */
  function say(text, undo) {
    if (undo) global.UIFeedback.toast(text, { action: { label: 'Undo', onClick: undo } });
    else global.UIFeedback.toast(text);
  }
  /* Over the remote a toast stands under its title (_tv_remote.css): one said as it closes is
     shown once it has gone, where it stays. */
  var afterClose = [];
  function sayClosing(text, undo) {
    if (!isOpen) { sayGone(text, undo); return; }
    afterClose.push([text, undo]);
    close();
  }
  function sayGone(text, undo) {
    if (exit) afterClose.push([text, undo]);
    else say(text, undo);
  }
  function sayHeld() { afterClose.splice(0).forEach(function (x) { say(x[0], x[1]); }); }

  /* ── what the person set, until the TV has ── */

  function want(kind, value) { wants[kind] = { value: value, id: null, until: now() + HOLD_MS }; }
  function wanted(kind) {
    var w = wants[kind];
    if (!w) return null;
    if (now() > w.until || (w.id !== null && tv && tv.acked >= w.id)) {
      delete wants[kind];
      return null;
    }
    return w;
  }
  function shown(kind, real) { var w = wanted(kind); return w ? w.value : real; }

  function position() {
    if (drag) return drag.t;
    var w = wanted('seek');
    if (w) return w.value;
    var p = play();
    if (!p) return gone && gone.last ? gone.last.position_s || 0 : 0;
    var t = place.s;
    // What was heard of a TV that no longer answers does not run on.
    if (p.state === 'playing' && tv.on && shown('state', 'play') === 'play') t += Math.min(now() - place.at, ANSWER_MS) / 1000;
    var d = duration();
    return Math.max(0, d ? Math.min(d, t) : t);
  }

  /* ── hearing from the server ── */

  /* How long ago mediaman restarted under what the TV shown played; Infinity where it has not. */
  function sinceRestart() { return restarted ? now() - restarted.at : Infinity; }
  function holdsRestart() { return sinceRestart() < RESTART_HOLD_MS; }
  function waitsToStop() { return !!stopLater && now() < stopLater.until; }

  function hear(heard, sentAt) {
    if (sentAt < heardAt) return; // an answer overtaken by a later one
    heardAt = sentAt;
    var before = play();
    var boot = tv && tv.boot;
    var was = position();
    tv = heard;
    var p = tv.play;
    // Another TV shown has nothing of the restart to wait for.
    if (restarted && restarted.id !== tv.id) restarted = null;
    if (stopLater && !waitsToStop()) stopLater = null;
    if (p && stopLater && stopLater.id === tv.id) {
      var stopped = stopLater;
      stopLater = null;
      // The play the person stopped, picked up again: stopped once more, and never shown.
      if (p.rating_key === stopped.key && p.mine !== false && !starting[tv.id]) {
        tv.play = null;
        post({ kind: 'stop', play_id: p.play_id }).then(null, function () { tick(); });
        return;
      }
    }
    // The TV plays on through a restart of mediaman and soon picks itself up: shown so meanwhile.
    if (before && !p && !tv.last && (tv.boot !== boot || sinceRestart() < Infinity)) {
      if (sinceRestart() === Infinity) restarted = { id: tv.id, at: now() };
      if (holdsRestart()) { tv.play = before; return; }
    }
    if (!before || !p || before.play_id !== p.play_id) {
      wants = {};
      withSet = Object.create(null);
      line = [];
      endDrag(false);
      dropKeySeek();
      closeMenu();
    }
    if (p) {
      if (p.replaced && before && before.play_id !== p.play_id) say(tookOver(p) + ' on ' + name() + '. ' + keptIn(p.replaced));
      gone = null;
      if (sinceRestart() < Infinity) restarted = null;
      seen = p;
      place = { s: p.position_s || 0, at: now() };
      // What is waited for elsewhere is not counted on from the answer's own clock.
      if (p.upnext_in_s != null) p.upnextAt = now() + p.upnext_in_s * 1000;
    } else if (before && !tv.last && sinceRestart() < Infinity) {
      over('restarted', Object.assign({}, seen, { position_s: was }));
    } else if (before) {
      over(tv.last ? tv.last.reason : '', tv.last);
    }
    if (loudStart) heardStart(p);
  }

  /* What was shown plays no more. */
  function over(reason, last) {
    var mine = leaving;
    leaving = null;
    // The last word of a play has its place and title; its options are as they were last seen.
    var same = last && seen && seen.rating_key === last.rating_key;
    var was = { reason: reason, last: same ? Object.assign({}, seen, last) : last || seen, tv: tv };
    if (mine || handing) return;
    if (reason === 'restarted' && !isOpen) {
      say('mediaman restarted. ' + keptIn(last));
      return;
    }
    // Someone else's stop is said even with only the bar shown; one's own only where the remote is open.
    var what = was.last || {};
    var stopper = reason === 'stopped' && last && last.stopped_by !== me && last.stopped_by;
    var theirs = what.mine === false;
    if (reason === 'stopped' && (isOpen || stopper)) {
      if (!stopper) {
        if (!saidByPage(was.tv && was.tv.id)) sayClosing(place_kept('Stopped.', last, theirs && !what.joined ? what.by : null));
        else if (isOpen) close();
      } else if (theirs) sayClosing(stopper + ' stopped ' + (what.title || 'it') + '. ' + (what.by && what.by !== stopper ? what.by + '’s' : 'Their') + ' place is kept.');
      else sayClosing(place_kept(stopper + ' stopped ' + (what.title || 'it') + ' on ' + name() + '.', last));
    } else if (reason && reason !== 'stopped' && (isOpen || reason !== 'moved' && !(seen && seen.play_id === dismissed))) {
      gone = was;
    } else if (isOpen) {
      sayClosing('Nothing is playing on ' + name() + ' now.');
    }
  }

  function keptIn(what) { return 'Your place in ' + what.title + ' is kept.'; }
  function tookOver(p) { return (p.started_by || p.by) + ' started ' + p.title; }
  function unpaired(d) {
    var at = d.tv || name();
    var first = d.reason === 'removed' ? (d.by ? d.by + ' unpaired you from ' : 'You were unpaired from ') + at + '.'
      : d.reason === 'left' ? 'You left ' + at + '.' : 'You’re no longer paired with ' + at + '.';
    return d.stopped ? first + ' ' + d.stopped + ' stopped; your place is saved.' : first;
  }
  // `whose` names the person a film of someone else's was started by.
  /* The page's player hears of its TV's stop at once, and says it itself while it asks for a
     press of Play (MM.tvStopped, true then): one note, not two, which offers *back*, the Undo. */
  function saidByPage(id, back) { return !!global.MM.tvStopped && global.MM.tvStopped(id, back || null) === true; }

  function place_kept(before, last, whose) {
    var place = whose ? ' ' + whose + '’s place' : ' Your place';
    if (last && last.saved === false) return before + place + ' couldn’t be saved.';
    return last && last.position_s ? before + place + ' is saved at ' + fmt(last.position_s) + '.' : before;
  }

  /* The TV is no longer the person's: 410 says why while it is fresh, 404 says nothing. */
  function lostTv(err) {
    var before = play();
    if (tv) tv.play = null;
    wants = {};
    endDrag(false);
    closeMenu();
    if (!before && !isOpen) { tv = null; return; }
    var d = err.data || {};
    if (err.status === 410 && UNPAIRED.indexOf(d.reason || err.error) !== -1) {
      var id = tv.id;
      var told = unpaired(Object.assign({ reason: err.error }, d));
      leaving = null;
      gone = null;
      tv = null;
      others = others.filter(function (t) { return t.id !== id; });
      sayClosing(told);
      return;
    }
    if (err.status === 410) over(err.error, err.data && err.data.last);
    else over('', null);
    if (!gone) tv = null;
  }

  function isGone(err) { return err.status === 404 && err.error === 'not_found' || err.status === 410 && err.error !== 'replaced'; }

  /* A page the server sends the person on to: api.js only tells of it (`stay`), so the remote
     goes first. The sign-in leads back here. */
  var SENT_TO = ['/login', '/force-password-change'];
  function holdsEdits() { return !!(MM.api.hasUnsavedChanges && MM.api.hasUnsavedChanges()); }
  function away(to) {
    var was = isOpen;
    ended = true;
    clearTimeout(timer);
    // The person chose to keep the edits leaving would lose (api.js asked): the page stays.
    if (holdsEdits()) return new Promise(function () {});
    close();
    if (to === '/login') to = MM.api.loginUrl();
    settled(function () { setTimeout(function () { global.location.href = to; }, was ? SHRINK_MS : 0); });
    return new Promise(function () {});
  }
  function sentTo(err) { return notHere(err && err.data && SENT_TO.indexOf(err.data.redirect) !== -1 ? err.data.redirect : ''); }
  // On the very page it is sent to, going there would only load it again, to be sent on again.
  function notHere(to) { return to === global.location.pathname ? '' : to; }

  /* An answer cut off in its body comes as an empty one. Where the page holds edits, api.js
     asks before leaving, as for any read. */
  function get(path, key) {
    var stopper = new AbortController();
    var late = setTimeout(function () { stopper.abort(); }, ANSWER_MS);
    return MM.api.get(LIST + path, { signal: stopper.signal, stay: !holdsEdits() }).then(function (data) {
      clearTimeout(late);
      if (!data[key]) throw new Error('no answer');
      return data[key];
    }, function (err) {
      clearTimeout(late);
      var to = sentTo(err) || notHere(err && err.status === 401 ? '/login' : '');
      if (to) return away(to);
      throw err;
    });
  }
  function getOne(id) { return id === CAST ? getCast() : get('/' + encodeURIComponent(id), 'tv'); }

  /* ── the Chromecast ── */

  /* As the server would tell of it, or null. */
  function castTv() {
    listen();
    var c = sender && sender.now();
    if (!c) return null;
    return {
      id: CAST, kind: CAST, name: c.name || 'Chromecast', on: !c.lost, lost_s: c.lost ? 0 : null, acked: 0,
      volume: c.volume, muted: c.muted, can_volume: c.can_volume,
      play: {
        play_id: CAST + '-' + c.id, state: c.state, rating_key: c.rating_key, title: c.title,
        season: c.season, episode: c.episode, episode_title: c.episode_title,
        position_s: c.position_s, duration_s: c.duration_s, markers: c.markers, chapters: c.chapters,
        quality: c.quality, subtitle: c.subtitle_id, subtitle_tracks: c.subtitle_tracks,
        audio: c.audio_id, audio_tracks: c.audio_tracks, next: c.next, previous: c.previous || null,
        upnext_in_s: c.upnext_in_s, still_in_s: c.still_in_s,
        still_since_s: c.still_in_s == null ? null : STILL_S - c.still_in_s,
        // Its screen shows nothing of mediaman's: a count to a skip is the card's.
        auto_skip: false, skip_in_s: c.skip_in_s,
      },
    };
  }

  function getCast() {
    var heard = castTv();
    return heard ? Promise.resolve(heard) : Promise.reject(castOver());
  }

  /* As the server would refuse. */
  function castOver() {
    var was = sender && sender.over();
    var reason = was ? was.reason : '';
    // Only what was lost, or taken, is kept on the bar: of the rest there is nothing to choose.
    var last = { rating_key: was && was.rating_key, title: was && was.title, position_s: was && was.position_s, duration_s: was && was.duration_s, missing: was && was.missing };
    // An end before a missing episode is said; any other goes without a word.
    var error = reason !== 'ended' ? reason : was.missing ? 'gap' : '';
    return { status: 410, error: error, data: { last: was && reason !== 'stopped' ? Object.assign({}, seen, last) : null } };
  }

  function withCast(all) { return all.concat(castTv() || []); }

  function hearCast() {
    var heard = castTv();
    others = withCast(others.filter(function (t) { return t.id !== CAST; }));
    if (heard && heard.on && heard.play.play_id === dismissed) dismissed = '';
    if (heard && tv && tv.id === CAST) {
      hear(heard, now());
    } else if (heard && !play() && !gone && !handing) {
      tv = null;
      heardAt = 0;
      hear(heard, now());
    } else if (!heard && tv && tv.id === CAST && play() && !leaving) {
      // Followed from another tab of this browser now.
      if (sender.holds(play().rating_key)) { drop(CAST); return; }
      lostTv(castOver());
      tick(); // another TV may play
    }
    render();
  }

  function steerCast(body) {
    if (body.kind === 'seek') sender.seek(body.position_s);
    else if (body.kind === 'volume') sender.setVolume(body.level);
    else if (body.kind === 'mute') sender.setMuted(body.muted);
    else sender[body.kind]();
  }

  function postCast(body) {
    if (body.kind === 'cancel') return Promise.resolve(sender.cancel());
    if (body.kind === 'pause') return Promise.resolve(sender.pause());
    if (body.kind === 'stop') {
      var p = play();
      return sender.stop().then(function (at) {
        if (tv && tv.id === CAST) tv.play = null;
        return { tv: { last: Object.assign({}, p, at) } };
      });
    }
    var what = body.kind === 'quality' ? { quality: body.quality } : body.kind === 'subtitles' ? { subtitle: body.subtitle }
      : body.kind === 'previous' ? { previous: true } : { next: true };
    if (body.audio) what.audio = body.audio;
    if (typeof body.position_s === 'number') what.position_s = body.position_s;
    return sender.start(what).then(function () {
      hearCast();
      return {};
    }, function (err) {
      throw Object.assign(err, { error: err.code });
    });
  }

  function listen() {
    if (sender || !MM.castSender) return;
    sender = MM.castSender;
    sender.on(hearCast);
  }
  listen();

  function askOne() {
    var id = tv.id;
    var at = now();
    return getOne(id).then(function (heard) {
      if (tv && tv.id === id) hear(heard, at);
    }, function (err) {
      if (!isGone(err)) throw err;
      // A Chromecast is gone from the press of Stop on, while its place is being saved.
      if (tv && tv.id === id && !(id === CAST && leaving)) lostTv(err);
    });
  }

  /* Whether what is shown is a lost play the person has dismissed. */
  function putAway() { return !isOpen && isLost() && play().play_id === dismissed; }

  var lately = null; // the list as last asked for: {at, tvs}
  /* It, asked a moment ago or being asked, so that a page loading does not ask twice; else null. */
  function listed() {
    return lately && now() - lately.at < BAR_MS ? lately.tvs.then(function (tvs) { return { tvs: tvs }; }) : null;
  }

  function askAll() {
    var at = now();
    lately = { at: at, tvs: get('', 'tvs') };
    // One that failed is nobody's to share: the page asks for itself.
    lately.tvs.catch(function () { lately = null; });
    return lately.tvs.then(function (all) {
      heardAsks(all, at);
      all = withCast(all);
      others = all.filter(function (t) { return t.play; });
      var mine = tv && all.filter(function (t) { return t.id === tv.id; })[0];
      // The list does not say why a play it no longer holds ended: the TV is asked.
      if (play() && !(mine && (mine.play || mine.last))) return askOne();
      if (play() || (mine && mine.play)) hear(mine, at);
      if (handing || gone || play() && !(putAway() && others.some(function (t) { return t.on && t.id !== tv.id; }))) return;
      tv = null;
      var next = others.filter(function (t) { return t.on; })[0] || others[0];
      heardAt = 0;
      if (next) hear(next, at);
    });
  }

  /* ── typing a TV's search ── */

  var asker = null; // the TV whose Search asks for words, as last heard
  var inApp = false; // whether one of the person's TVs shows the app
  var askShut = null; // the TV whose ask the person closed, till it asks anew
  var typeTimer = null;
  var typeSending = false;
  var typeSent = null; // the words the TV was last given, or was last heard to hold
  var typeDoneAt = 0; // when the last words sent were answered
  var typeLost = false; // the last words sent did not reach the TV: they stay in the box

  /* `at`: when the list was asked for. */
  function heardAsks(all, at) {
    var asking = all.filter(function (t) { return t.search_asked && t.kind !== CAST; });
    inApp = all.some(function (t) { return t.on && !!t.viewer && !t.play; });
    if (askShut !== null && !asking.some(function (t) { return t.id === askShut; })) askShut = null;
    asking = asking.filter(function (t) { return t.id !== askShut; });
    var was = asker;
    asker = (was && asking.filter(function (t) { return t.id === was.id; })[0]) || asking[0] || null;
    // A new ask opens on the words typed for it so far.
    if (!was || !asker || was.id !== asker.id) {
      typeSent = asker ? asker.search_text || '' : null;
      typeLost = false;
      if (askText) askText.value = typeSent || '';
    } else if (askText && !typeSending && !typeLost && at > typeDoneAt && askText.value.slice(0, 200) === typeSent) {
      // Words typed on the TV itself show here, unless this phone has words of its own still to send;
      // a list asked for before the last words were answered may not hold them yet.
      typeSent = asker.search_text || '';
      askText.value = typeSent;
    }
    renderAsk();
  }

  var askText = askBox && askBox.querySelector('[data-ask-text]');
  function renderAsk() {
    if (!askBox || !hasBar) return;
    setHidden(askBox, !asker);
    if (!asker) return;
    MM.dom.setText(askBox.querySelector('[data-ask-title]'), 'Search on ' + asker.name);
    var who = asker.viewer && asker.viewer.name;
    MM.dom.setText(askBox.querySelector('[data-ask-who]'), !who ? '' : (who === me ? 'You’re' : who + ' is') + ' watching on ' + asker.name);
  }

  /* A phone's keyboard covers the window's foot, not the page's: the box stands above it. */
  function fitAsk() {
    var seen = window.visualViewport;
    if (!askBox || !seen) return;
    var covered = Math.max(0, Math.round(window.innerHeight - seen.height - seen.offsetTop));
    askBox.style.setProperty('--kbd', covered + 'px');
    askBox.classList.toggle('is-kbd', covered > 0);
  }
  if (askBox && window.visualViewport) {
    ['resize', 'scroll'].forEach(function (type) { window.visualViewport.addEventListener(type, fitAsk); });
  }

  /* The words go to the TV once typing rests, one request at a time, the newest last. */
  function sendWords() {
    if (typeSending || !asker || !askText) return;
    var text = askText.value.slice(0, 200);
    if (text === typeSent) return;
    var id = asker.id;
    var told = asker.name;
    typeSending = true;
    MM.api.post(LIST + '/' + encodeURIComponent(id) + '/search', { text: text }).then(function () {
      typeSent = text;
      typeLost = false;
    }, function (err) {
      if (err && (err.status === 409 || err.status === 404)) {
        if (asker && asker.id === id) { asker = null; renderAsk(); }
        say(told + ' is no longer asking for a search.');
      } else {
        // Sent again with the next change, not at once.
        typeSent = text;
        typeLost = true;
        say('That didn’t reach ' + told + '. Try again.');
      }
    }).then(function () {
      typeSending = false;
      typeDoneAt = now();
      if (asker && asker.id === id && askText.value.slice(0, 200) !== typeSent) sendWords();
    });
  }

  if (askBox && askText) {
    askText.addEventListener('input', function () {
      clearTimeout(typeTimer);
      typeTimer = setTimeout(sendWords, TYPE_MS);
    });
    askText.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter') return;
      clearTimeout(typeTimer);
      sendWords();
      askText.blur();
    });
    askBox.querySelector('[data-ask-close]').addEventListener('click', function () {
      if (!asker) return;
      askShut = asker.id;
      asker = null;
      renderAsk();
    });
  }

  function tick() {
    clearTimeout(timer);
    timer = null;
    if (asking || ended || !(isOpen || hasBar)) return;
    asking = true;
    (isOpen && tv && !gone ? askOne().then(function () { return (gone || hasBar && !play()) && askAll(); }) : askAll()).then(function () {
      fails = 0;
      offline = false;
      return 0;
    }, function (err) {
      if (err.status === 401 || err.status === 403) { ended = true; return 0; }
      // Seconds without a word are not one lost request.
      fails += err.name === 'AbortError' ? FAILS : 1;
      if (fails >= FAILS && err.error !== 'rate_limited' && err.status !== 429) offline = true;
      return err.status === 429 ? LIMITED_MS : RETRY_MS;
    }).then(function (wait) {
      asking = false;
      render();
      schedule(wait);
    });
  }

  function schedule(wait) {
    clearTimeout(timer);
    timer = null;
    if (asking || ended) return;
    if (!(isOpen || hasBar)) return;
    // A TV whose play mediaman lost in a restart is watched for picking it up again.
    var resuming = sinceRestart() < RESUME_MS || waitsToStop();
    var idle = !play() && !resuming && !(gone && elsewhere().length) || isCast() && !elsewhere().length;
    // Nothing plays: a TV's ask or its app is watched for only while the page is seen.
    if (idle && (!(hasBar && (asker || inApp)) || isHidden())) return;
    var every = idle ? (asker ? ASKED_MS : APP_MS) : isOpen && (!gone || resuming) ? OPEN_MS : BAR_MS;
    timer = setTimeout(MM.api.poll(tick), isHidden() ? HIDDEN_MS : Math.max(every, wait || 0));
  }

  /* ── commands ── */

  var line = []; // steering not sent yet, the newest of a kind
  var sending = false;

  function post(body) {
    var id = tv.id;
    var at = now();
    if (id === CAST) return postCast(body);
    var stopper = new AbortController();
    var late = setTimeout(function () { stopper.abort(); }, body.kind === 'next' || body.kind === 'again' || body.kind === 'quality' || body.kind === 'subtitles' || body.kind === 'loud' ? 110000 : ANSWER_MS);
    return MM.api.post(LIST + '/' + encodeURIComponent(id) + '/commands', body, { signal: stopper.signal }).then(function (data) {
      clearTimeout(late);
      if (data.tv && tv && tv.id === id) hear(data.tv, at);
      return data;
    }, function (err) {
      clearTimeout(late);
      throw err;
    });
  }

  function refusal(err) {
    return err.name === 'AbortError' ? 'mediaman didn’t answer. Try again.'
      : REFUSED[err.error] || MM.api.messageOf(err, 'That didn’t work. Try again.');
  }

  /* *key*, where given, is the title the press was for: one whose picture cannot play is offered
     another copy. */
  function refuse(err, key) {
    if (sentTo(err)) { away(sentTo(err)); return; }
    if (heldThrough(err)) { tick(); return; }
    if (isGone(err)) { lostTv(err); render(); return; }
    if (key && /^unplayable/.test(err.error || '')) refusedCopy(key, err.error);
    else if (SILENT.indexOf(err.error) === -1) global.UIFeedback.error(refusal(err));
    tick();
  }

  /* ── another copy of a file that cannot play ── */

  var swap = null; // {key, reason, said, aside, ctl}: the swap of the title that cannot play, as the server has it
  function closeSwap() {
    if (swap) swap.ctl.close();
    swap = null;
  }
  function startSwap(key, code, aside, on) {
    closeSwap();
    var s = swap = { key: key, said: null, aside: aside, reason: code === 'tv' ? NOT_EITHER : FAILED[code] || FAILED.unplayable };
    s.ctl = MM.anotherCopy.follow(key, function (v) { if (swap === s) on(s, v); }, { reason: s.reason, failed: true });
    return s;
  }
  function titleOf(p) { return p ? (episode(p) ? p.title + ' ' + code(p) : p.title) : ''; }
  /* The card of a play that failed where Plex cannot play the file: the swap offered, its steps as
     the server has them, and what it came to. */
  function copyCard(p, n, here) {
    var c = swap && swap.key === p.rating_key && !swap.aside ? swap
      : startSwap(p.rating_key, p.error, false, function (s, v) { s.said = v; render(); });
    // Nothing is offered before the server has said whether the title can be swapped at all.
    if (!c.said) return { copy: true, ask: true, key: 'copy' + p.rating_key + 'wait', title: 'This can’t play on ' + n, line: 'Checking this title…', acts: [here] };
    var v = c.said;
    var card = { copy: true, ask: true, key: 'copy' + p.rating_key + v.name + (v.error || '') + (v.label || ''), title: v.title, line: v.line, note: v.note, acts: [here] };
    if (v.kind === 'offer') {
      card.title = 'This can’t play on ' + n;
      card.line = v.line + (v.error ? ' ' + v.error : '') + ' Your place is kept.';
      card.acts = [[v.label, c.ctl.press], here];
    } else if (v.done) {
      card.acts = [['Play', function () { closeSwap(); start({ kind: 'again' }); }], here];
    }
    return card;
  }
  /* A press refused for the title *key*, with no card of its own to say so: a toast offers the
     swap, and says its steps and what it came to. */
  function refusedCopy(key, error) {
    var p = about();
    var title = p && p.rating_key === key ? titleOf(p) : 'This title';
    var told = false;
    startSwap(key, error, true, function (s, v) {
      if (v.kind === 'offer') {
        if (v.error) global.UIFeedback.toast(v.error, { variant: 'error' });
        else global.UIFeedback.toast(title + ' can’t play on ' + name() + '.', { variant: 'error', action: { label: 'Get another copy', onClick: s.ctl.press } });
      } else if (v.kind === 'run') {
        if (!told) say('Getting another copy of ' + title + '. ' + v.note);
        told = true;
      } else {
        global.UIFeedback.toast(v.title + '. ' + v.line, v.done ? { action: { label: 'Play', onClick: function () { start({ kind: 'again' }); } } } : {});
        closeSwap();
      }
    });
  }

  /* A press refused while a play is held through a restart was of the play mediaman lost: the hold
     goes on, as the TV soon picks it up. Only a TV no longer the person's is news then. */
  function heldThrough(err) {
    var d = err.data || {};
    var unpaired = err.status === 410 && UNPAIRED.indexOf(d.reason || err.error) !== -1;
    return holdsRestart() && !unpaired && (err.status === 410 || PASSING.indexOf(err.error) !== -1);
  }

  /* A press the TV refused: said on the open card, under what plays, else as any refusal. */
  function refuseSteer(err) {
    if (!isOpen || sentTo(err) || isGone(err) || heldThrough(err) || SILENT.indexOf(err.error) !== -1) { refuse(err); return; }
    note = { text: refusal(err), until: now() + NOTE_MS };
    tick();
  }

  function later(ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); }

  /* Sent one at a time and in order: of what waits, only the newest of its kind. */
  function steer(kind, body, value) {
    var p = play();
    if (!p) return;
    if (isCast()) {
      delete wants[kind];
      steerCast(body);
      hearCast();
      return;
    }
    body.play_id = p.play_id;
    want(kind, value);
    var item = { kind: kind, body: body, want: wants[kind], tv: tv.id, title: p.rating_key };
    line = line.filter(function (x) { return x.kind !== kind; });
    line.push(item);
    render();
    pump();
  }

  function pump() {
    if (sending || !line.length) return;
    var item = line.shift();
    if (!tv || tv.id !== item.tv) { pump(); return; }
    sending = true;
    // A newer one of the kind is on its way: it speaks for both.
    function newer() { return line.some(function (x) { return x.kind === item.kind; }); }
    post(item.body).catch(function (err) {
      if (err.status !== 409 || PASSING.indexOf(err.error) === -1) throw err;
      return later(AGAIN_MS).then(askOne).then(function () {
        // Sent again only to the same title, steerable now: on another, the press meant nothing.
        var p = play();
        if (newer() || !p || p.rating_key !== item.title || !canSteer()) throw err;
        item.body.play_id = p.play_id;
        return post(item.body);
      }, function () { throw err; });
    }).then(function (data) {
      item.want.id = data.id;
      note = null;
    }, function (err) {
      if (wants[item.kind] === item.want) delete wants[item.kind];
      if (!newer()) refuseSteer(err);
    }).then(function () {
      render();
      setTimeout(function () { sending = false; pump(); }, GAP_MS);
    });
  }

  /* What starts a stream, and may take long: the steering goes on meanwhile. *then* once it has. */
  function start(body, then) {
    var p = play();
    if (!p || busy() || coming) return;
    var id = tv.id;
    body.play_id = p.play_id;
    var key = body.kind === 'next' ? null : p.rating_key;
    starting[id] = true;
    render();
    post(body).then(function (data) { if (then) then(data); }, function (err) { refuse(err, key); }).then(function () {
      delete starting[id];
      render();
      schedule();
    });
  }

  function playAgain() {
    var on = gone && onward(gone.last);
    if (!on || busy()) return;
    var id = tv.id;
    var body = playBody(gone.last, on.rating_key, on.position_s);
    var asked = now();
    starting[id] = true;
    render();
    /* The TV may have picked up a play lost in a restart since it was last heard: asked first, and
       followed if it plays. An `after` cannot guard it, as the restart forgot the play that ended. */
    var fresh = gone.reason === 'restarted' ? getOne(id) : Promise.resolve(null);
    fresh.then(function (heard) {
      if (heard && heard.play) { if (tv && tv.id === id) hear(heard, asked); return; }
      var at = now();
      return MM.api.post(LIST + '/' + encodeURIComponent(id) + '/play', body)
        .then(function (data) { if (tv && tv.id === id) hear(data.tv, at); });
    }).then(null, function (err) { refuse(err, on.rating_key); })
      .then(function () {
        delete starting[id];
        render();
        schedule();
      });
  }

  /* What the TV is asked to play keeps what plays: its quality, whether the next episode starts by
     itself, and subtitles Off where they are off; else the server picks the person's own. */
  function playBody(p, key, at) {
    var body = { rating_key: String(key), position_s: at, autoplay: p.autoplay != null ? !!p.autoplay : autoplays() };
    // Without one the TV plays what this person last chose on it.
    if (p.quality) body.quality = p.quality;
    if (p.subtitle === 'off') body.subtitle = 'off';
    return body;
  }

  /* The episode after (*by* 1) or before (-1) the one that plays, from its start; the one left is
     offered back. Another's film goes on as theirs, so the one before it is not started over it. */
  function stepTo(by) {
    var p = play();
    var to = p && (by > 0 ? p.next : p.previous);
    if (!to || !to.rating_key || !canSteer() || by < 0 && p.mine === false) return;
    var was = { id: tv.id, key: p.rating_key, at: position(), p: p };
    var said = (by > 0 ? 'Next: ' : 'Previous: ') + (to.season != null ? code(to) + (to.title ? ' · ' + to.title : '') : to.label || to.title || '');
    function offered(data) {
      // Undo is for the play this step started, and no other: the step's own answer names it.
      var cast = was.id === CAST;
      var started = cast ? play() : data && data.tv && data.tv.play;
      var over = started && started.play_id !== p.play_id ? started.play_id : null;
      var key = started ? started.rating_key : null;
      if (!cast && !over) return;
      say(said, function () {
        if (!cast) { giveBack(was, over); return; }
        // A Chromecast goes back a step: the episode left knows its place.
        var current = tv && tv.id === CAST ? play() : null;
        if (current && current.rating_key === key) start({ kind: by > 0 ? 'previous' : 'next', position_s: was.at });
        else if (current) global.UIFeedback.error(REFUSED.stale);
      });
    }
    if (by > 0 || isCast()) start({ kind: by > 0 ? 'next' : 'previous' }, offered);
    else playOn(playBody(p, to.rating_key, 0), offered);
  }

  /* Starts what *body* names on the TV shown, as any title starts; *then* once it does. */
  function playOn(body, then) {
    var id = tv.id;
    var at = now();
    starting[id] = true;
    render();
    MM.api.post(LIST + '/' + encodeURIComponent(id) + '/play', body).then(function (data) {
      if (tv && tv.id === id && data.tv) hear(data.tv, at);
      if (then) then(data);
    }, function (err) { refuse(err, body.rating_key); }).then(function () {
      delete starting[id];
      render();
      schedule();
    });
  }

  /* What was left plays again where it was, {id, key, at, p}, on the TV it played on; with *over*,
     only while that play is still the one on it, and with *after*, only while nothing has started
     on it since that play ended. */
  function giveBack(was, over, after) {
    var at = now();
    var body = playBody(was.p, was.key, was.at);
    if (over) body.over = over;
    if (after) body.after = after;
    // What the TV is then, or nothing where it did not take it.
    return MM.api.post(LIST + '/' + encodeURIComponent(was.id) + '/play', body).then(function (data) {
      if (!data.tv) return null;
      if (!tv || tv.id !== was.id) { tv = null; heardAt = 0; gone = null; }
      hear(data.tv, at);
      render();
      tick();
      return data.tv;
    }, function (err) {
      // An undo of a stop that finds the TV used since: nothing may be playing now.
      refuse(after && err.error === 'stale' ? { error: 'stale_after' } : err);
    });
  }

  function stop(then) {
    var p = play();
    if (!p || leaving || coming) return;
    var was = { name: name(), ended: p.state === 'ended' || p.state === 'upnext', play: p, id: tv.id, at: position() };
    leaving = was;
    line = [];
    render();
    function done(last) {
      leaving = null;
      if (then) { then(last || p); return; }
      // Only one's own, on a paired TV, is offered back: a Chromecast has let go of its session.
      var back = !was.ended && was.id !== CAST && p.mine !== false && !(stopLater && stopLater.id === was.id)
        ? function () { return giveBack({ id: was.id, key: p.rating_key, at: last && last.position_s != null ? last.position_s : was.at, p: p }, null, p.play_id); }
        : null;
      if (!was.ended && saidByPage(was.id, back)) { if (isOpen) close(); }
      else sayClosing(was.ended ? 'Nothing plays on ' + was.name + ' now.' : place_kept('Stopped.', last, p.mine === false && !p.joined ? p.by : null), back);
      render();
      tick();
    }
    post({ kind: 'stop', play_id: p.play_id }).then(function (data) {
      done(data.tv && data.tv.last);
    }, function (err) {
      leaving = null;
      // Nothing plays yet as the TV picks itself up after a restart: the server keeps it from going
      // on, and until the hold ends the page stops and hides a pick-up it hears of before that.
      if (err.error === 'not_playing' && holdsRestart() && tv && tv.id === was.id) {
        stopLater = { id: was.id, key: p.rating_key, until: restarted.at + RESTART_HOLD_MS };
        restarted = null;
        tv.play = null;
      }
      // Something else plays: nothing was stopped, and what plays is shown.
      if (err.error === 'stale') tick();
      else if (err.error === 'not_playing') done(null);
      else refuse(err);
      render();
    });
  }

  function watchHere(what) {
    var to = '/watch/play/' + encodeURIComponent(what.rating_key) + '?resume=1';
    // In the place of the remote's own entry, or Back from the player would lead to the remote.
    settled(function () {
      if (level()) global.location.replace(to);
      else global.location.href = to;
    });
  }
  /* What goes on from a play: the title at its place or, past its end, what follows it, if anything. */
  function onward(what) {
    if (!what || !what.rating_key) return null;
    var same = seen && seen.rating_key === what.rating_key;
    var d = what.duration_s || 0;
    var over = same && ['ended', 'upnext', 'still'].indexOf(seen.state) !== -1 || d && what.position_s >= d - 1;
    if (!over) return { rating_key: what.rating_key, position_s: what.position_s || 0 };
    var next = same && seen.next;
    return next && next.rating_key ? { rating_key: next.rating_key, position_s: 0, next: true } : null;
  }
  function bring() {
    function go(what) { watchHere(onward(what) || what); }
    if (play()) stop(go);
    else if (gone && gone.last) go(gone.last);
  }

  /* Where it plays, or goes on from where it was: another TV, or here. */
  var handing = false; // a TV is asked for what plays on this one, which ends it here
  var coming = false; // it comes here once the TV that was starting is stopped
  var choosing = false; // Play on is open over the remote
  function choose() {
    if (coming) return;
    var from = tv;
    var pressed = 0;
    function what() { return onward(about()) || { rating_key: about().rating_key, position_s: 0 }; }
    MM.playOn.open(els.playOn, {
      what: function () {
        var p = about();
        return Object.assign({ quality: p.quality || undefined, autoplay: autoplays(), asked_s: pressed ? Math.max(0, now() - pressed) / 1000 : 0 },
          // With none showing the server picks the person's own: "off" would hide the next episodes' signs and songs.
          p.subtitle ? { subtitle: p.subtitle } : {},
          { rating_key: what().rating_key, position_s: what().position_s });
      },
      on: function () { return !play() || ['ended', 'failed'].indexOf(play().state) !== -1 ? null : isCast() ? CAST : 'tv-' + tv.id; },
      title: function () { return titleOf(about()); },
      self: function () {
        var phone = device();
        return {
          name: 'This ' + phone, icon: phone === 'phone' ? 'i-phone' : 'i-laptop',
          sub: what().next ? 'Goes on here' : 'Goes on from ' + fmt(position()) + ' here',
        };
      },
      foot: 'Your place moves with it. The TV you leave stops.',
      // On the remote, out of its pill, as the remote's other cards.
      into: root,
      grow: function (node) {
        choosing = true;
        reach();
        var wide = Math.min(global.innerWidth - 24, Math.max(els.playOn.getBoundingClientRect().width, 340));
        growCard(els.playOn, node, { width: wide, down: true, shut: function () { MM.playOn.close(); } });
        return function (gone) {
          choosing = false;
          reach();
          shrinkCard(gone);
        };
      },
      before: function () {
        pressed = now();
        var at = what().next ? 0 : position();
        handing = true;
        return at;
      },
      failed: function () {
        handing = false;
        if (isOpen && !play() && !gone) { sayClosing('Nothing is playing on ' + name() + ' now.'); tick(); }
      },
      started: function (t) {
        handing = false;
        open(t.id === CAST ? CAST : t);
        if (from && from.id === CAST && t.id !== CAST) sender.stop();
      },
      here: function () {
        coming = true;
        render();
        // Away from this page its stop would never be sent.
        Promise.race([MM.playOn.cancel(), new Promise(function (resolve) { setTimeout(resolve, CALL_OFF_MS); })]).then(function () {
          var given = handing && !play() && !gone; // the TV has given it up for the one that was starting
          coming = handing = false;
          render();
          if (given) watchHere(onward(about()) || about());
          else bring();
        });
      },
    });
  }
  function autoplays() {
    try { return global.localStorage.getItem('mediaman.watch.autoplay') !== 'false'; } catch (e) { return true; }
  }

  function busy() { return !!tv && !!starting[tv.id]; }
  function canSteer() {
    var p = play();
    return !!p && !gone && !isOff() && !coming && !leaving && !busy() && tv.on && ['playing', 'paused', 'buffering'].indexOf(p.state) !== -1;
  }
  function toggle() {
    if (!canSteer()) return;
    var to = isPaused() ? 'play' : 'pause';
    // Where it stands does not jump as the wish is shown.
    place = { s: position(), at: now() };
    steer('state', { kind: to }, to);
  }
  function isPaused() { var p = play(); return shown('state', p && p.state === 'paused' ? 'pause' : 'play') === 'pause'; }
  function seekTo(t) {
    dropKeySeek();
    if (!canSteer()) return;
    t = Math.max(0, duration() ? Math.min(duration(), t) : t);
    steer('seek', { kind: 'seek', position_s: t }, t);
  }
  function dropKeySeek() {
    if (keySeek) clearTimeout(keySeek);
    keySeek = null;
  }
  /* Presses in a row are one seek. */
  function skip(d) {
    if (!canSteer()) return;
    var t = position() + d;
    t = Math.max(0, duration() ? Math.min(duration(), t) : t);
    want('seek', t);
    dropKeySeek();
    keySeek = setTimeout(function () { keySeek = null; seekTo(t); }, KEY_SEEK_MS);
    showSum(d);
    render();
  }
  /* How far presses in a row have moved it, floating over the bar. */
  var sum = { s: 0, timer: null };
  function showSum(d) {
    sum.s += d;
    clearTimeout(sum.timer);
    sum.timer = setTimeout(function () { sum.s = 0; }, SUM_MS);
    MM.dom.setText(els.sum, (sum.s < 0 ? '−' : '+') + fmt(Math.abs(sum.s)));
    els.sum.classList.remove('is-on');
    void els.sum.offsetWidth; // the float starts again from its foot
    els.sum.classList.add('is-on');
  }
  function setVolume(level) {
    if (!canSteer()) return;
    steer('volume', { kind: 'volume', level: level }, level);
  }
  function mute() {
    if (!canSteer()) return;
    var to = !shown('mute', !!tv.muted);
    steer('mute', { kind: 'mute', muted: to }, to);
  }

  /* ── drawing ── */

  // Twice the widest each is drawn (the card's 468px picture, the bar's 72px one), as listed by the server.
  var HERO_W = 1280, SMALL_W = 200;
  function thumbUrl(key, w) { return '/api/watch/thumb/' + encodeURIComponent(key) + '?w=' + w; }

  var artOf = null;
  function showArt(p) {
    var key = p && p.rating_key;
    var of = key ? (episode(p) ? 'thumb:' : 'art:') + key : '';
    if (of === artOf) return;
    artOf = of;
    arts.concat(m('[data-mini-art]')).forEach(function (img) {
      img.hidden = true;
      if (!key) return;
      // A backdrop comes at 1280 at the least, so the bar shares the card's.
      img.src = episode(p) ? thumbUrl(key, arts.indexOf(img) < 0 ? SMALL_W : HERO_W) : '/api/poster/' + encodeURIComponent(key) + '?kind=art&w=' + HERO_W;
    });
  }
  arts.concat(m('[data-mini-art]')).forEach(function (img) {
    img.addEventListener('load', function () { img.hidden = false; });
    img.addEventListener('error', function () { img.hidden = true; });
  });

  function setPlayButton(btn, waiting, paused) {
    setHidden(btn.querySelector('.ico'), waiting);
    setHidden(btn.querySelector('.player-btn-ring'), !waiting);
    if (!waiting) MM.dom.setIcon(btn.querySelector('.ico'), paused ? 'i-play' : 'i-pause');
    attr(btn, 'aria-label', waiting ? 'Waiting for the TV' : paused ? 'Play' : 'Pause');
  }

  function isLoading(p) { return busy() || p.state === 'starting' || p.state === 'loading'; }
  // Only a start waits with its button: a stream that buffers or seeks can still be paused.
  function isWaiting(p) { return coming || isLoading(p) || !!leaving; }
  function isLost() { return !!play() && !tv.on && tv.lost_s != null; }

  function render() {
    var p = play();
    showArt(about());
    renderMini(p);
    if (isOpen) renderRemote(p);
    paintTime();
    paintTitles();
  }

  /* A title's own Play on button says whether a TV plays it. */
  var ON = ['starting', 'loading', 'playing', 'paused', 'buffering'];
  function plays(key) {
    return others.filter(function (t) { return !tv || t.id !== tv.id; }).concat(tv || []).some(function (t) {
      return !!t.play && String(t.play.rating_key) === String(key) && ON.indexOf(t.play.state) !== -1;
    });
  }
  function paintTitles() {
    MM.dom.qa('[data-play-on-key]').forEach(function (b) {
      var on = plays(b.getAttribute('data-play-on-key'));
      if (b.classList.contains('is-on') === on) return;
      b.classList.toggle('is-on', on);
      ['aria-label', 'title'].forEach(function (a) { b.setAttribute(a, on ? 'Playing on a TV' : 'Play on a TV'); });
    });
  }

  var miniLeaving = null;
  /* The page says what of it shows, for what makes room for it (_tv_remote.css). */
  function showMini(on, leaving) {
    if (leaving && leans) unlean();
    setHidden(mini, !on);
    mini.classList.toggle('is-leaving', leaving);
    document.documentElement.classList.toggle('has-tv-mini', on);
    document.documentElement.classList.toggle('is-tv-mini-leaving', leaving);
  }
  function showRemote(on) {
    root.hidden = !on;
    document.documentElement.classList.toggle('has-tv-rem', on);
  }
  /* The device this page is on, as the person would name it. */
  function device() { return global.matchMedia('(max-width: 699.98px), (pointer: coarse) and (max-height: 520px)').matches ? 'phone' : 'laptop'; }
  /* How long the TV has not been heard of, in seconds. */
  function lostFor() { return (tv.lost_s || 0) + Math.max(0, now() - place.at) / 1000; }
  function reconnecting() { return isCast() || lostFor() < LOST_LINE_S; }
  /* The state as a dot: steady while it plays, breathing while it waits, red where it is lost. */
  function dotFor(p) {
    if (gone || isOff() || p && p.state === 'failed' || isLost() && !reconnecting()) return 'is-bad';
    if (coming || isLost() || p && isLoading(p)) return 'is-warn';
    // A stream that buffers is still on, and so is a count to the next episode.
    return !p || isPaused() || ['ended', 'still'].indexOf(p.state) !== -1 ? 'is-paused' : '';
  }
  function setDot(el, cls) { attr(el, 'class', 'tv-dot' + (cls ? ' ' + cls : '')); }

  function renderMini(p) {
    if (!hasBar) return;
    var bad = !!gone || isLost();
    var key = gone ? (seen && seen.play_id) || '' : p ? p.play_id : '';
    var away = isOff() && !gone;
    var show = !!tv && (!!p || !!gone) && !(bad && key === dismissed);
    if (!show) {
      if (mini.hidden || miniLeaving) return;
      showMini(true, true);
      miniLeaving = setTimeout(function () { miniLeaving = null; showMini(false, false); }, EXIT_MS);
      return;
    }
    if (miniLeaving) clearTimeout(miniLeaving);
    miniLeaving = null;
    showMini(true, false);

    var what = about();
    var tail = episode(what) ? ' · ' + code(what) : '';
    var title = what.title + tail;
    var n = name();
    var line1 = coming ? 'Bringing it here' : gone ? 'Stopped on ' + n + (onward(gone.last) && !isCast() ? ' · tap to resume' : ' · tap to see why')
      : away ? 'Can’t reach mediaman' : isLost() ? (reconnecting() ? 'Reconnecting to ' + n + '…' : n + ' isn’t answering')
        : p.state === 'failed' ? (wrongTitle(p) ? MM.anotherCopy.WRONG_TITLE.title : failedSay(p, n, 'Can’t play on '))
          : p.state === 'still' ? 'Still watching on ' + n + '?'
            : p.state === 'upnext' && p.upnextAt != null ? 'Next episode in ' + Math.max(0, Math.ceil((p.upnextAt - now()) / 1000)) + ' s'
              : p.state === 'ended' || p.state === 'upnext' ? 'Finished on ' + n
                : isLoading(p) ? 'Starting on ' + n + '…'
                  : p.state === 'buffering' ? 'Buffering on ' + n + '…'
                    : isPaused() && p.paused_by ? 'Paused by ' + p.paused_by
                      : p.mine === false ? (watchedWith(p).length ? 'With ' + namesOf(watchedWith(p)) : whose(p)) + ' · on ' + n
                        : isPaused() ? 'Paused on ' + n : n;
    var dot = dotFor(p);
    mini.classList.toggle('is-bad', dot === 'is-bad');
    mini.classList.toggle('is-warn', dot === 'is-warn' && (isLost() || away));
    mini.classList.toggle('is-film', !episode(what));
    setDot(m('[data-mini-dot]'), dot);
    MM.dom.setText(m('[data-mini-name]'), what.title);
    MM.dom.setText(m('[data-mini-code]'), tail);
    MM.dom.setText(m('[data-mini-say]'), line1);
    attr(m('[data-open]'), 'aria-label', 'Open the remote: ' + title + '. ' + line1);
    MM.dom.setText(m('[data-mini-status]'), bad || away ? line1 : '');
    // Drawn while it plays, faint and out of reach while it cannot be steered; once it is over, the
    // way to put it away stands in their place.
    var steers = !bad && !away && !!p && canSteer();
    var drawn = !gone && !coming;
    ['[data-mini-back]', '[data-mini-play]', '[data-mini-fwd]', '[data-mini-next]'].forEach(function (sel) {
      var b = m(sel);
      setHidden(b, !drawn || sel === '[data-mini-next]' && !(what.next && what.next.rating_key));
      b.disabled = !(steers || sel === '[data-mini-play]' && !!p && isLoading(p) && !bad && !away);
      b.classList.toggle('is-dead', b.disabled);
    });
    if (drawn) setPlayButton(m('[data-mini-play]'), !!p && isWaiting(p), !p || isPaused() || ['still', 'upnext', 'ended'].indexOf(p.state) !== -1);
    if (what.next && what.next.season != null) attr(m('[data-mini-next]'), 'aria-label', 'Next episode, ' + code(what.next) + (what.next.title ? ', ' + what.next.title : ''));
    setHidden(m('[data-mini-up]'), !drawn);
    setHidden(m('[data-dismiss]'), !gone);
    var more = m('[data-other]');
    var all = [tv].concat(elsewhere());
    var order = others.map(function (t) { return t.id; }).indexOf(tv.id);
    setHidden(more, all.length < 2 || coming);
    if (!more.hidden) {
      MM.dom.setText(more, 'TV ' + (Math.max(0, order) + 1) + '/' + all.length);
      attr(more, 'aria-label', 'Show the next TV, ' + all[1].name + ' (TV ' + (Math.max(0, order) + 1) + ' of ' + all.length + ')');
    }
  }

  /* The one line under the picture: what is going on, or why it waits, and what can be done of it.
     {text, strong, tone: 'warn' | 'bad', ico: 'spin' | 'dot', retry} */
  var hinted = false; // the line says once, on the first remote ever opened, that the TV carries on
  try { hinted = !!global.localStorage.getItem(HINTED); } catch (e) { /* no storage: said each time */ }
  var hintNow = false;
  function sayFor(p) {
    var n = name();
    var refused = note && now() < note.until ? note.text : '';
    if (coming) return { text: 'Stopping the TV that was starting.', ico: 'spin' };
    if (refused) return { text: refused, tone: 'bad' };
    if (gone) return { text: 'Stopped on ' + n, tone: 'bad', ico: 'dot' };
    if (isOff()) {
      var off = global.navigator && global.navigator.onLine === false;
      return { text: (off ? 'This device is offline.' : 'Can’t reach mediaman.') + ' The TV keeps playing.', tone: 'bad', retry: tick };
    }
    if (isLost()) {
      if (reconnecting()) return { text: 'Reconnecting to ' + n + '…', tone: 'warn', ico: 'spin' };
      return { text: n + ' isn’t answering · ' + fmt(lostFor()), tone: 'bad', ico: 'dot', retry: tryTv };
    }
    if (p.state === 'failed') return { text: failedSay(p, n, 'Couldn’t play on '), tone: 'bad', ico: 'dot' };
    if (p.state === 'still') return { text: 'Paused · waiting for you' };
    if (p.state === 'upnext') return { text: 'Finished' + (p.episode_title ? ' · ' + p.episode_title : '') };
    if (p.state === 'ended') return { text: '' };
    if (isLoading(p)) return { text: p.replaced ? tookOver(p) + '. ' + keptIn(p.replaced) : 'Starting on ' + n + '…', ico: 'spin' };
    if (p.state === 'buffering') return { text: 'Buffering on ' + n + '…', ico: 'spin' };
    if (isPaused() && p.paused_by) return { text: 'Paused by ' + p.paused_by + ' on ' + n };
    if (p.mine === false && p.via === 'tv' && p.started_by) return { text: 'Started on the TV by ' + p.started_by + '.' };
    if (hintNow && !isPaused()) return { text: 'You can lock this ' + device() + '. ' + (isCast() && p.next ? 'Keep this tab open for the next episode.' : 'The TV carries on.') };
    var c = chapterAt(position());
    if (c) return c.title === chapterLabel(c) ? { text: 'Chapter · ', strong: c.title } : { text: '', strong: chapterLabel(c) };
    return { text: isPaused() ? 'Paused' : '' };
  }
  var retryFn = null;
  var sayOf = '';
  function renderSay(p) {
    var s = sayFor(p);
    retryFn = s.retry || null;
    var key = [s.text, s.strong, s.tone, s.ico, !!s.retry].join('|');
    if (key === sayOf) return;
    sayOf = key;
    els.say.className = 'tv-rem__say' + (s.tone ? ' is-' + s.tone : '') + (s.strong ? ' is-one-line' : '');
    els.sayIco.className = 'tv-rem__say-ico' + (s.ico ? ' is-' + s.ico : '');
    els.hint.textContent = s.text;
    if (s.strong) els.hint.appendChild(document.createElement('b')).textContent = s.strong;
    setHidden(els.retry, !s.retry);
  }

  /* ── whom it is watched with ── */

  var withRow = null; // the line that asks, while it shows: {play, shape, words, timer, heldAt, over, plain, pressed, tells, told}
  var withSet = Object.create(null); // by name: what a press set that the server has not said yet: {play, on, until, sent}
  var withAsked = []; // what was asked already: a play of their own, or another's title
  try { withAsked = (global.sessionStorage.getItem(WITH_ASKED) || '').split('\n').filter(Boolean); } catch (e) { /* asked again on the next page */ }
  /* What is asked once: of their own play, each one; of another's, its title, so that the next
     episode by itself does not ask again whoever let the first go by. */
  function withKey(p) { return p.mine !== false ? p.play_id : 'of ' + (p.show_ref || p.rating_key); }

  /* The TV's other people: whom a play on it can be watched with. */
  function company() {
    if (!tv || isCast() || !tv.people) return [];
    // By name, as the server names those who watch it together: one order wherever they are told.
    return tv.people.filter(function (n) { return n !== me; }).sort(function (a, b) {
      var x = a.toLowerCase(), y = b.toLowerCase();
      return x < y ? -1 : x > y ? 1 : 0;
    });
  }
  function canWatchWith(p) { return !!p && !gone && !coming && p.state !== 'failed' && company().length > 0; }
  function namesOf(list) { return list.length < 3 ? list.join(' and ') : list[0] + ' and ' + (list.length - 1) + ' others'; }
  function faceOf(who) { return (tv && tv.avatars && tv.avatars[who]) || ''; }
  /* Whether *who* watches the play with its person: as last pressed here, till the server says so. */
  function withOn(p, who) {
    var real = who === me ? !!p.joined : (p.together || []).indexOf(who) !== -1;
    var set = withSet[who];
    if (!set) return real;
    if (set.play !== p.play_id || now() > set.until || set.sent && set.on === real) { delete withSet[who]; return real; }
    return set.on;
  }
  /* Everyone whose play it is, as told to one who is not among them: its person, then whoever
     watches it with them. */
  function playedBy(p) { return [p.by].concat(p.together || []); }
  function whose(p) { return namesOf(playedBy(p)) + (playedBy(p).length > 2 ? '’' : '’s'); }
  /* Whom the one who looks watches the play with: its person's company, or its person and theirs. */
  function watchedWith(p) {
    if (p.mine === false) return withOn(p, me) ? playedBy(p) : [];
    return company().filter(function (n) { return withOn(p, n); });
  }

  function holdWith(ms) {
    if (!withRow) return;
    clearTimeout(withRow.timer);
    withRow.timer = setTimeout(function () {
      if (!withRow) return;
      // The keyboard in it holds it, and a mouse that came to it; a finger's press leaves no such
      // focus on a phone's button.
      var at = document.activeElement;
      var held = withRow.over || !!at && els.withRow.contains(at) && at.matches(':focus-visible');
      if (held) holdWith(WITH_HELD_MS);
      else closeWith();
    }, ms || WITH_MS);
  }
  /* Asked of it, or answered on its line: it does not ask by itself again. */
  function noteAsked(p) {
    if (withAsked[withAsked.length - 1] === withKey(p)) return;
    withAsked = withAsked.filter(function (k) { return k !== withKey(p); }).concat(withKey(p)).slice(-WITH_ASKED_MAX);
    try { global.sessionStorage.setItem(WITH_ASKED, withAsked.join('\n')); } catch (e) { /* asked again on the next page */ }
  }
  /* *byItself*: asked of a play once, wherever its remote is open. */
  function openWith(p, byItself) {
    withRow = { play: p.play_id, shape: '', words: '', timer: null, heldAt: 0, over: false, plain: false, pressed: null, tells: !!byItself, told: '' };
    if (byItself) noteAsked(p);
    enter(els.withRow);
    els.mid.classList.add('has-with');
    els.say.inert = true;
    holdWith();
  }
  function closeWith(atOnce) {
    if (!withRow) return;
    clearTimeout(withRow.timer);
    if (withRow.told && els.status.textContent === withRow.told) els.status.textContent = '';
    withRow = null;
    unsay();
    var held = els.withRow.contains(document.activeElement);
    if (atOnce) { enter(els.withRow); els.withRow.hidden = true; } else leave(els.withRow);
    els.mid.classList.remove('has-with');
    els.say.inert = false;
    attr(els.who, 'aria-expanded', 'false');
    if (held && isOpen && !els.who.hidden) els.who.focus({ preventScroll: true });
  }

  /* One of the line's buttons: a face, a name, and the ring a tick is drawn in. */
  function withChip(who) {
    var chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'tv-rem__who';
    chip.setAttribute('data-with-who', who);
    chip.appendChild(document.createElement('span')).setAttribute('data-with-name', '');
    var ring = chip.appendChild(document.createElement('span'));
    ring.className = 'tv-rem__tick';
    ring.setAttribute('aria-hidden', 'true');
    ring.appendChild(MM.dom.icon('i-check-draw', 'tv-rem__check'));
    return chip;
  }
  /* *el*'s face: *who*'s, their picture over their letter. It is made anew only as whose it is
     changes: one that takes another's place comes in as new, and the last one goes as it came. */
  function setFace(el, who) {
    var key = who ? who + '\n' + faceOf(who) : '';
    var was = el.getAttribute('data-face');
    if (was === key) return;
    el.setAttribute('data-face', key);
    MM.dom.qa('.avatar', el).forEach(function (face) {
      if (who || calm() || face.classList.contains('is-leaving')) { face.remove(); return; }
      face.classList.add('is-leaving');
      setTimeout(function () { face.remove(); }, LEAVE_MS);
    });
    if (!who) return;
    var face = el.insertBefore(MM.dom.avatar(who, faceOf(who)), el.firstChild);
    if (was) face.classList.add('is-new');
  }
  /* The words the line said go as its new ones come. What a line that only lost its end no longer
     says is covered by the button that comes over it; other words fade out, and the ones that take
     their place fade in after them. *words* and *button*: how its words and its first button move. */
  function wordsGo(text, said, words, button, kin, how) {
    unsay();
    var was = words.was, is = words.is;
    var lost = Math.max(0, was.width - is.width);
    // Words on two lines, or scrolled, are not ones a line laid over them can stand in for.
    var plain = was.height <= WITH_LINE_PX && is.height <= WITH_LINE_PX && !els.withRow.scrollLeft;
    if (!kin) text.mmFade = text.animate([{ opacity: 0 }, { opacity: 1 }], { duration: WITH_IN_MS, delay: plain ? WITH_OUT_MS : 0, fill: 'backwards' });
    if (!plain || kin && !lost) return;
    var mid = els.mid.getBoundingClientRect();
    var ghost = document.createElement('span');
    ghost.className = 'tv-rem__was';
    ghost.setAttribute('aria-hidden', 'true');
    ghost.textContent = said;
    ghost.style.left = (was.left - mid.left) + 'px';
    ghost.style.top = (was.top - mid.top) + 'px';
    els.mid.appendChild(ghost);
    // Of the same words, only the end that went is drawn: the rest is the line's own.
    var kept = kin ? is.width : 0;
    // A button that grew stands over their end before it has moved at all.
    var under = button ? Math.max(0, was.right - (button.is.left + button.by) + (button.is.left - is.right)) : 0;
    var move = ghost.animate([
      { transform: 'none', clipPath: 'inset(0 ' + under + 'px 0 ' + kept + 'px)' },
      { transform: 'translateX(' + (is.left - was.left) + 'px)', clipPath: 'inset(0 ' + lost + 'px 0 ' + kept + 'px)' },
    ], how);
    move.onfinish = move.oncancel = function () { ghost.remove(); };
    if (!kin) ghost.animate([{ opacity: 1 }, { opacity: 0 }], { duration: WITH_OUT_MS, fill: 'forwards' });
  }
  function unsay() { MM.dom.qa('.tv-rem__was', els.mid).forEach(function (el) { el.remove(); }); }
  /* The line's words and buttons: made anew only as whom it asks of changes, so that a tick is
     drawn on the button pressed. */
  function drawWith(p) {
    var row = els.withRow;
    var mine = p.mine !== false;
    var people = mine ? company() : [me];
    var shape = [mine].concat(people).join('\n');
    if (shape !== withRow.shape) {
      // The keyboard stays in the line as what it holds changes.
      var keyed = row.contains(document.activeElement);
      withRow.shape = shape;
      row.textContent = '';
      unsay();
      row.appendChild(document.createElement('span')).setAttribute('data-with-text', '');
      people.forEach(function (who) { row.appendChild(withChip(who)); });
      // More people than the line holds are scrolled to: it stays one line.
      row.classList.toggle('is-many', people.length > 1);
      row.scrollLeft = 0;
      if (keyed) row.querySelector('button').focus({ preventScroll: true });
    }
    var theirs = playedBy(p);
    var any = false;
    // Where each stands now, before a word of the line changes.
    var text = row.querySelector('[data-with-text]');
    var glides = text.textContent && text.animate && !calm() ? [text].concat(MM.dom.qa('[data-with-who]', row)) : [];
    var was = glides.map(function (el) { return el.getBoundingClientRect(); });
    MM.dom.qa('[data-with-who]', row).forEach(function (chip) {
      var who = chip.getAttribute('data-with-who');
      var on = withOn(p, who);
      any = any || on;
      // Their own button says who they join, and once they have, whom they watch it with.
      var shown = mine ? who : on ? p.by : me;
      setFace(chip, shown);
      MM.dom.setText(chip.querySelector('[data-with-name]'), mine ? who : on ? namesOf(theirs) : 'Me too');
      chip.classList.toggle('is-me', !mine && !on);
      // A tick made while the line is open is one its ring answers; one it opens on is only there.
      if (chip.hasAttribute('aria-pressed') && chip.getAttribute('aria-pressed') !== String(on)) chip.classList.add('is-live');
      attr(chip, 'aria-pressed', String(on));
    });
    var words = any ? 'Watching with' : mine ? 'Watching with someone?'
      : namesOf(theirs) + (theirs.length > 1 ? ' are' : ' is') + ' playing this. You too?';
    if (withRow.words === words) return;
    withRow.words = words;
    // Asked by itself it is read out too, once: it goes by itself, and nothing else says it came.
    if (withRow.tells && !withRow.told) els.status.textContent = withRow.told = any ? words + ' ' + namesOf(watchedWith(p)) : words;
    // Words of another length move what stands beside them: each glides to where it now stands.
    glides.forEach(function (el) { if (el.mmGlide) el.mmGlide.cancel(); });
    if (text.mmFade) text.mmFade.cancel();
    var said = text.textContent;
    MM.dom.setText(text, words);
    // Names too long for its two lines leave the question whole: the line above says whose it is.
    if (!any && !mine && text.scrollHeight > text.clientHeight + 1) MM.dom.setText(text, 'Watching this too?');
    // Words that only lost or gained their end are the same words still: nothing of them fades.
    var kin = said.indexOf(text.textContent) === 0 || text.textContent.indexOf(said) === 0;
    var how = { duration: WITH_GLIDE_MS, easing: 'cubic-bezier(.2, .8, .2, 1)' };
    var moves = glides.map(function (el, i) {
      var is = el.getBoundingClientRect();
      // A button whose own words changed keeps to its far edge, the one that hardly moves.
      var by = el !== text && Math.abs(is.width - was[i].width) > 1 ? was[i].right - is.right : was[i].left - is.left;
      return { el: el, was: was[i], is: is, by: by };
    });
    moves.forEach(function (m) {
      // Words that grew come out from under the button as it goes, not ahead of it.
      var grew = m.el === text ? Math.max(0, m.is.width - m.was.width) : 0;
      if (m.el === text) wordsGo(text, said, m, moves[1], kin, how);
      if (Math.abs(m.by) < 1 && !grew) return;
      m.el.mmGlide = m.el.animate([{ transform: 'translateX(' + m.by + 'px)', clipPath: 'inset(0 ' + grew + 'px 0 0)' }, { transform: 'none', clipPath: 'inset(0 0 0 0)' }], how);
    });
  }

  function renderWith(p) {
    var can = isOpen && canWatchWith(p);
    setHidden(els.who, !can);
    if (!can) { closeWith(true); return; }
    // Why the play waits, or what went wrong, is the line's to say.
    var said = sayFor(p);
    var plain = !said.tone && !said.retry;
    // It gives way to trouble that begins; opened over trouble by its button, it stays.
    if (withRow && plain) withRow.plain = true;
    if (withRow && (withRow.play !== p.play_id || !plain && withRow.plain)) closeWith();
    var unasked = withAsked.indexOf(withKey(p)) === -1 && (p.mine !== false ? !!p.asks : !p.joined);
    if (p.mine === false && p.joined) noteAsked(p);
    if (!withRow && plain && unasked && !els.mid.inert && !hintNow) openWith(p, true);
    if (withRow) drawWith(p);
    var them = watchedWith(p);
    setFace(els.who, them.length ? them[0] : '');
    els.who.classList.toggle('is-on', them.length > 0);
    attr(els.who, 'aria-label', them.length ? 'Watching with ' + namesOf(them) + ', change' : 'Who’s watching');
    attr(els.who, 'title', them.length ? 'Watching with ' + namesOf(them) : 'Who’s watching');
    attr(els.who, 'aria-expanded', String(!!withRow));
  }

  /* The round button: the line that asks, shown or put away. *keyed*: by the keyboard, which goes
     to the line's first button. */
  function toggleWith(keyed) {
    var p = play();
    if (withRow) { closeWith(); return; }
    if (!canWatchWith(p)) return;
    openWith(p, false);
    render();
    var first = keyed && els.withRow.querySelector('button');
    if (first) first.focus({ preventScroll: true });
  }

  function setWith(who) {
    var p = play();
    if (!p || !tv || !withRow || withSet[who] && !withSet[who].sent) return;
    var id = tv.id, playId = p.play_id, at = now();
    var last = withRow.pressed;
    if (last && last.who === who && at - last.at < WITH_TWICE_MS) return;
    withRow.pressed = { who: who, at: at };
    var on = !withOn(p, who);
    var set = withSet[who] = { play: playId, on: on, until: at + ANSWER_MS + WITH_KEPT_MS, sent: false };
    // A press on the line is its answer.
    noteAsked(p);
    holdWith();
    render();
    var stopper = new AbortController();
    var late = setTimeout(function () { stopper.abort(); }, ANSWER_MS);
    MM.api.post(LIST + '/' + encodeURIComponent(id) + '/together', { play_id: playId, person: who, on: on }, { signal: stopper.signal }).then(function (data) {
      clearTimeout(late);
      set.sent = true;
      set.until = now() + WITH_KEPT_MS;
      if (data.tv && tv && tv.id === id) hear(data.tv, at);
      render();
    }, function (err) {
      clearTimeout(late);
      if (withSet[who] === set) delete withSet[who];
      render();
      // Whoever was pressed is no longer one of the TV's people: the TV is asked what is so.
      if (err.status === 404) { tick(); return; }
      refuse(err);
    });
  }

  // A mouse that comes to the line keeps it while it is there; one it opened under does not.
  els.withRow.addEventListener('pointermove', function (e) {
    if (!withRow || e.pointerType !== 'mouse') return;
    withRow.over = true;
    if (now() - withRow.heldAt < 1000) return;
    withRow.heldAt = now();
    holdWith();
  });
  els.withRow.addEventListener('pointerleave', function () { if (withRow) withRow.over = false; });
  // Looked through, it stays; and a wheel that only turns up and down goes along it all the same.
  els.withRow.addEventListener('scroll', function () { holdWith(); }, { passive: true });
  els.withRow.addEventListener('wheel', function (e) {
    var row = els.withRow;
    var room = row.scrollWidth - row.clientWidth;
    if (!withRow || !(room > 0) || Math.abs(e.deltaX) >= Math.abs(e.deltaY)) return;
    var to = Math.max(0, Math.min(room, row.scrollLeft + e.deltaY));
    if (to === row.scrollLeft) return;
    e.preventDefault();
    row.scrollLeft = to;
  }, { passive: false });

  var playIcon = '';
  function renderRemote(p) {
    var what = about();
    if (!what || !p && !gone && !coming) return;
    var bad = !coming && (!!gone || isLost() || isOff());
    var loading = coming || !bad && !!p && isLoading(p);
    MM.dom.setText(els.title, what.title);
    attr(els.title, 'title', what.title || '');
    // Another's play says whose it is, all of them as one; one watched together, with whom.
    var withThem = p && what === p ? watchedWith(p) : [];
    var lead = episode(what) ? code(what, ' · ') + (what.episode_title ? ' · ' + what.episode_title : '') : what.year ? String(what.year) : '';
    var tail = withThem.length ? 'with ' + namesOf(withThem) : what.mine === false && what.by ? whose(what) : '';
    var sub = [lead, tail].filter(Boolean).join(' · ');
    // Whose it is comes after what it is on one line, the first giving way: said as someone is
    // ticked, a second line of it would move the title above.
    if (els.subtitle.mmSays !== sub) {
      els.subtitle.mmSays = sub;
      els.subtitle.textContent = '';
      els.subtitle.classList.toggle('has-tail', !!(lead && tail));
      if (lead && tail) [lead, ' · ' + tail].forEach(function (part) { els.subtitle.appendChild(document.createElement('span')).textContent = part; });
      else els.subtitle.textContent = sub;
    }
    setHidden(els.subtitle, !sub);
    setHidden(els.keysEp, !episode(what));
    root.classList.toggle('is-gone', bad);
    root.classList.toggle('is-load', loading);
    root.classList.toggle('is-upnext', !bad && !loading && !!p && p.state === 'upnext');
    root.classList.toggle('is-paused', !bad && !!p && (isPaused() || p.state === 'still'));
    setHidden(els.ring, !(loading || !bad && !!p && p.state === 'buffering'));
    renderSay(p);
    renderWith(p);

    // Where it plays, and whether it answers.
    var theirs = !!p && p.mine === false;
    // On a phone the pill names the TV alone (_tv_remote.css): whose it is shows under the title.
    MM.dom.setText(els.chipWhose, theirs && !watchedWith(p).length ? whose(p) + ' · ' : '');
    MM.dom.setText(els.chipName, name());
    attr(els.chipIco, 'href', isCast() ? '#play-on-cast' : '#play-on-tv');
    setDot(els.chipDot, dotFor(p));
    attr(els.playOn, 'aria-label', 'Where it plays: ' + name() + (coming ? '' : ', change'));
    setHidden(els.playOn, !MM.playOn);
    els.playOn.classList.toggle('is-on', !!p && !bad);
    els.playOn.classList.toggle('is-dead', coming);
    // Not disabled, which would lose the focus the sheet gives back to it.
    attr(els.playOn, 'aria-disabled', String(coming));

    var steers = canSteer();
    live.forEach(function (el) {
      el.classList.toggle('is-dead', !steers && el !== els.play);
      el.inert = !steers;
    });
    els.play.inert = !steers && !loading;
    els.play.classList.toggle('is-dead', !steers && !loading);
    els.seekRow.classList.toggle('is-dead', !steers);
    els.seek.inert = !steers;
    setHidden(els.seekRow, !duration());
    var paused = !p || isPaused() || p.state === 'still' || p.state === 'upnext';
    var icon = paused ? 'i-play' : 'i-pause';
    if (icon !== playIcon) {
      // The icon turns into the other as it is pressed, not where a poll first draws it.
      if (playIcon && !calm()) {
        els.play.classList.remove('is-morph');
        void els.play.offsetWidth;
        els.play.classList.add('is-morph');
      }
      playIcon = icon;
      MM.dom.setIcon(els.play.querySelector('.ico'), icon);
    }
    attr(els.play, 'aria-label', loading ? 'Waiting for the TV' : paused ? 'Play' : 'Pause');
    setHidden(els.play.querySelector('.player-btn-ring'), !loading);
    els.thumb.classList.toggle('is-pending', !!wanted('seek') && !keySeek && !drag && steers);

    // The episodes either side: kept in their places for a film, where they are not there.
    var series = episode(what);
    [[els.prev, what.previous, 'Previous episode'], [els.next, what.next, 'Next episode']].forEach(function (x) {
      var to = x[1] && x[1].rating_key ? x[1] : null;
      var dead = !steers || !to || x[0] === els.prev && theirs;
      x[0].classList.toggle('is-away', !series && !to);
      x[0].classList.toggle('is-dead', dead);
      x[0].inert = dead;
      attr(x[0], 'aria-label', x[2] + (to && to.season != null ? ', ' + code(to) + (to.title ? ', ' + to.title : '') : to && to.label ? ', ' + to.label : ''));
    });

    setHidden(els.chapters, (what.chapters || []).length < 2);
    showQuality(what);
    showTracks(what, steers);

    var level = shown('volume', tv ? tv.volume : null);
    var muted = shown('mute', !!(tv && tv.muted));
    var volumeKnown = !!tv && tv.can_volume && level != null;
    // A TV that sets it with its own remote has no row: More says so. More is there where it has
    // something: that, or on a keyboard its keys.
    setHidden(els.vol, !volumeKnown);
    setHidden(els.more, !noVolume() && !mouse.matches);
    if (volumeKnown) {
      var pct = Math.round(level * 100);
      if (!dragVolume && Number(els.volume.value) !== pct) els.volume.value = String(pct);
      els.volume.style.setProperty('--fill', (dragVolume ? els.volume.value : pct) + '%');
      MM.dom.setIcon(els.mute.querySelector('.ico'), muted || !pct ? 'i-volume-xmark' : 'i-volume-high');
      attr(els.mute, 'aria-label', muted ? 'Turn the TV’s sound on' : 'Mute the TV');
    }

    // Another person's title is stopped for them, their place kept, and goes on here from one's own.
    var phone = device();
    MM.dom.setText(els.bringText, 'Watch on this ' + phone);
    setHidden(els.bring, !gone && wrongTitle(p));
    attr(els.bringIco, 'href', phone === 'phone' ? '#i-phone' : '#i-laptop');
    els.bring.disabled = els.stop.disabled = !!leaving || coming || !p;
    els.sess.classList.toggle('is-dead', !!gone || isOff() || coming);
    els.sess.inert = !!gone || isOff();
    drawMarks(what);
    showSkip(p);
    renderCard(p);
    reach();
  }

  /* ── skip intro and credits ── */

  /* The intro or credits on the TV's screen, where it does not skip them itself; as the
     player's own button, from a second before their end it is gone. */
  function markerNow(p) {
    if (!p || p.auto_skip !== false || !canSteer()) return null;
    var t = position();
    var m = (p.markers || []).filter(function (x) { return x.start_s <= t; }).pop();
    return m && t < m.end_s - 1 ? m : null;
  }
  /* Only the last credits lead on; a scene may follow the others. */
  function leadsOn(p, m) { return m.kind === 'credits' && m.final && !!p.next && p.next.season != null; }

  /* The Chromecast's count to a skip, with no player to show it. */
  function skipCount(p, m) { return m && p.skip_in_s != null && !leadsOn(p, m) ? p.skip_in_s : null; }

  var skipShown = '';
  function showSkip(p) {
    var m = markerNow(p);
    var n = skipCount(p, m);
    var label = !m ? '' : n != null ? 'Skipping ' + (m.kind === 'intro' ? 'intro' : 'credits') + ' in ' + n + ' · Cancel'
      : leadsOn(p, m) ? 'Next episode' : m.kind === 'intro' ? 'Skip intro' : 'Skip credits';
    els.skip.classList.toggle('is-counting', n != null);
    if (label === skipShown) return;
    skipShown = label;
    if (!m) { leave(els.skip); return; }
    MM.dom.setText(els.skipText, label);
    enter(els.skip);
  }
  function skipOn() {
    var p = play();
    var m = markerNow(p);
    if (!m) return;
    if (skipCount(p, m) != null) {
      sender.keepSkip();
      hearCast();
    } else if (leadsOn(p, m)) start({ kind: 'next' });
    else seekTo(m.end_s);
  }

  /* What had the focus went out of reach: the keys would be the page's again. */
  function keepFocus() {
    if (!isOpen) return;
    var a = document.activeElement;
    var lost = a === document.body || root.contains(a) && a.closest('[inert], [hidden]');
    if (!lost || menuOpen) return;
    (asks ? els.cardActions.firstElementChild : root).focus({ preventScroll: true });
  }

  var marksOf = '';
  function drawMarks(p) {
    var d = p.duration_s || 0;
    var width = els.seek.getBoundingClientRect().width;
    var key = [p.play_id, d, width].join();
    if (key === marksOf || !width) return;
    marksOf = key;
    els.marks.textContent = '';
    if (!d) return;
    function mark(cls, from, to) {
      var el = document.createElement('span');
      el.className = cls;
      el.style.left = from / d * 100 + '%';
      if (to) el.style.width = (to - from) / d * 100 + '%';
      els.marks.appendChild(el);
    }
    (p.markers || []).forEach(function (x) {
      mark('player-band' + (x.start_s / d * width < GAP_APART_PX ? ' is-first' : '') +
        ((d - x.end_s) / d * width < GAP_APART_PX ? ' is-last' : ''), x.start_s, x.end_s);
    });
    var edges = [];
    (p.markers || []).forEach(function (x) { edges.push(x.start_s / d * width, x.end_s / d * width); });
    var last = 0;
    var mask = '#000 0';
    (p.chapters || []).forEach(function (c) {
      var at = c.start_s / d * width;
      var x = at;
      var off = GAP_APART_PX;
      edges.forEach(function (e) { if (Math.abs(e - at) < off) { off = Math.abs(e - at); x = e; } });
      if (x - last < GAP_APART_PX || width - x < GAP_APART_PX) return;
      last = x;
      mask += ', #000 ' + (x - 1).toFixed(1) + 'px, transparent ' + (x - 1).toFixed(1) + 'px ' + (x + 1).toFixed(1) + 'px, #000 ' + (x + 1).toFixed(1) + 'px';
    });
    // Cut out of each layer of the bar, so that the glass shows through on both sides of the thumb.
    var track = els.marks.parentNode;
    track.style.setProperty('--cuts', last ? 'linear-gradient(90deg, ' + mask + ')' : 'none');
    track.style.setProperty('--seek-w', width + 'px');
  }
  global.addEventListener('resize', function () {
    if (grown) placeCard(grown);
    if (isOpen) render();
  });

  function chapterAt(t) {
    var list = (about() && about().chapters) || [];
    if (list.length < 2) return null;
    return list.filter(function (c) { return c.start_s <= t; }).pop() || list[0];
  }

  /* A chapter Plex named only by its number says where it stands among them. */
  function chapterLabel(c) {
    return /^Chapter \d+$/.test(c.title) ? c.title + ' of ' + about().chapters.length : c.title;
  }

  function paintTime() {
    var t = position();
    var d = duration();
    if (!mini.hidden) m('[data-mini-bar]').style.transform = 'scaleX(' + (d ? t / d : 0) + ')';
    if (!isOpen) return;
    var pct = d ? t / d * 100 + '%' : '0%';
    els.played.style.width = pct;
    els.thumb.style.left = pct;
    els.sum.style.left = pct;
    MM.dom.setText(els.elapsed, fmt(t));
    MM.dom.setText(els.remaining, d ? '-' + fmt(d - t) : '');
    attr(els.seek, 'aria-valuemax', String(Math.round(d)));
    attr(els.seek, 'aria-valuenow', String(Math.round(t)));
    var c = chapterAt(t);
    attr(els.seek, 'aria-valuetext', fmt(t) + ' of ' + fmt(d) + (c ? ', ' + chapterLabel(c) : ''));
    attr(els.chapters, 'aria-label', c ? 'Chapters: ' + chapterLabel(c) : 'Chapters');
    var p = play();
    if (p) renderSay(p);
    if (cardKey === 'upnext' && p && p.state === 'upnext') countDown(p);
    showSkip(p);
  }
  setInterval(function () {
    if (!play() || isHidden()) return;
    if (isCast()) hearCast();
    else paintTime();
  }, TICK_MS);

  /* ── what the play waits for, in the place of the controls ── */

  function upnextIn(p) { return p.upnextAt == null ? null : Math.max(0, Math.ceil((p.upnextAt - now()) / 1000)); }

  /* {key, title, line, acts: [[words, fn]], link: [words, fn], ask, upnext} or null. The first act is
     the one to press. */
  function cardFor(p) {
    if (coming) return null;
    var n = name();
    var last = gone && gone.last;
    var here = ['Watch here', bring];
    var close = ['Close', dismiss];
    if (gone) {
      var after = last && last.position_s ? ' at ' + fmt(last.position_s) : '';
      var saved = after ? ' Your place is saved' + after + '.' : '';
      var card = {
        lost: [n + ' stopped answering', 'It was off or away for 2 minutes, so it stopped.' + saved],
        taken: ['Someone else is using ' + n, 'They paired it, and yours stopped' + after + '.'],
        unpaired: [n + ' was unpaired', 'It was unpaired in Settings, or in your Profile, or on the TV. To use it again, pair it.'],
        moved: ['You’re watching on another device', 'It goes on there, so ' + n + ' stopped' + after + '.'],
        still: [n + ' stopped by itself', 'Nobody answered, so it stopped' + after + '.'],
        signed_out: [n + ' stopped', 'You signed out everywhere, which ends what plays on a TV.'],
        restarted: ['mediaman restarted', keptIn(last || {})],
        gap: ['Finished', (last || {}).missing],
      }[gone.reason] || [n + ' stopped', 'Yours stopped' + after + '.'];
      if (isCast() && gone.reason === 'lost') card = [n + ' went off the network', 'It was off or away for 2 minutes, so it stopped.' + saved];
      if (isCast() && gone.reason === 'taken') card = [n + ' plays something else', 'Yours stopped' + after + '.'];
      var mine = ['lost', 'still', 'restarted'].indexOf(gone.reason) !== -1;
      var on = onward(last);
      var resume = gone.reason !== 'lost' ? 'Continue watching' : on && on.next ? 'Play next episode' : 'Resume on TV';
      var acts = mine && !isCast() ? [[resume, playAgain], here] : [here];
      if (!on) acts = [];
      return { key: 'gone' + gone.reason, title: card[0], line: card[1], acts: acts, link: close, ask: true };
    }
    if (!p || leaving || isOff() || isLost()) return null;
    // A press that was just made is being carried out.
    if (busy()) return null;
    // The TV failing to open a converted stream that took the original's place is no better than an unplayable file.
    var convertedFailed = p.error === 'tv' && FELL_BACK[p.original_why];
    if (p.state === 'failed' && (/^unplayable/.test(p.error || '') || convertedFailed)) return copyCard(p, n, here);
    if (p.state === 'failed') {
      var wrong = wrongTitle(p);
      var title = wrong ? MM.anotherCopy.WRONG_TITLE.title : p.error === 'cut_off' ? 'This stopped coming to ' + n : p.error === 'not_coming' ? 'This didn’t start on ' + n : 'This can’t play on ' + n;
      return { key: 'failed' + p.error, title: title, ask: true,
        line: (FAILED[p.error] || FAILED.tv) + ' Your place is kept.',
        acts: (FOR_GOOD[p.error] ? [] : [['Try again', function () { start({ kind: 'again' }); }]]).concat(wrong ? [] : [here]) };
    }
    if (p.state === 'still') {
      var mins = p.still_in_s == null ? 10 : Math.max(1, Math.ceil(p.still_in_s / 60));
      return { key: 'still', title: 'Still watching?', ask: true,
        line: n + ' paused at the end of ' + (p.episode_title || p.title) + '. It stops by itself in ' +
          mins + (mins === 1 ? ' minute' : ' minutes') + ' and keeps your place.',
        acts: [['Continue', function () { start({ kind: 'next' }); }], ['Stop', function () { stop(); }]] };
    }
    var nx = p.next || null;
    // An episode missing before what follows, said by the server or by the Chromecast's page.
    var gap = p.missing || (nx && nx.missing);
    var counting = p.state === 'upnext' && nx && p.upnextAt != null;
    if (counting) counted = p.play_id;
    // Waiting is the default: the next episode starts by itself unless the person says not now.
    // A count seen and gone was held by a Pause, here or on the TV.
    if (counting || (p.state === 'upnext' && nx && !gap && counted === p.play_id)) {
      var when = counting ? 'Starts by itself on ' + n : 'Waits for you on ' + n;
      var acts = [['Play now', function () { start({ kind: 'next' }); }], ['Not now', cancelNext]];
      if (counting) acts.splice(1, 0, ['Pause', holdNext]);
      return { key: counting ? 'upnext' : 'held', upnext: true, counting: counting, when: when,
        title: counting ? 'Next episode in ' + upnextIn(p) + ' s' : 'Next episode',
        line: (nx.season != null ? code(nx) + (nx.title ? ' · ' + nx.title : '') : nx.label || '') + '. ' + when + '.',
        acts: acts };
    }
    if (p.state === 'ended' || p.state === 'upnext') {
      var ended = [];
      if (nx) ended.push(['Next episode', function () { start({ kind: 'next' }); }]);
      if (p.state === 'ended') ended.push(['Play again', function () { start({ kind: 'again' }); }]);
      return { key: 'ended' + p.state, title: 'Finished', ask: true, line: gap || n + ' is ready for something else.',
        acts: ended, link: ['Close', function () { stop(); }] };
    }
    return null;
  }

  function tryTv() {
    tick();
    els.status.textContent = '';
    setTimeout(function () { if (isLost()) els.status.textContent = name() + ' is still not answering.'; }, 1500);
  }
  function cancelNext() {
    var p = play();
    counted = null;
    if (p) post({ kind: 'cancel', play_id: p.play_id }).then(render, refuse);
  }
  function holdNext() {
    var p = play();
    if (p) post({ kind: 'pause', play_id: p.play_id }).then(render, refuse);
  }
  function dismiss() {
    dismissed = gone ? (seen && seen.play_id) || '' : play() ? play().play_id : '';
    try { global.sessionStorage.setItem(DISMISSED, dismissed); } catch (e) { /* no storage */ }
    if (gone) { gone = null; tv = null; }
    close();
    render();
    tick();
  }

  /* The ring round Play now runs down with the count. */
  function countDown(p) {
    var left = upnextIn(p);
    if (left == null) return;
    MM.dom.setText(els.cardTitle, 'Next episode in ' + left + ' s');
    var ring = els.cardActions.querySelector('.tv-rem__count');
    if (!ring) return;
    // Drawn by the stylesheet, so that the button's words are its words alone.
    attr(ring, 'data-n', String(left));
    ring.style.setProperty('--left', String(Math.min(1, left / Math.max(1, p.upnext_in_s || 10))));
  }

  function act(words, fn, i, upnext) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'tv-rem__pp' + (i ? '' : ' is-main');
    if (!i && upnext) {
      var ring = document.createElement('span');
      ring.className = 'tv-rem__count';
      ring.setAttribute('aria-hidden', 'true');
      btn.appendChild(ring);
    }
    btn.appendChild(document.createTextNode(words));
    btn.addEventListener('click', fn);
    return btn;
  }

  var linkFn = null;
  function renderCard(p) {
    var card = cardFor(p);
    // The swap is followed while its card shows, or its toasts are to come.
    if (swap && !swap.aside && !(card && card.copy)) closeSwap();
    var key = card && card.key;
    els.ctl.classList.toggle('has-panel', !!card);
    if (!card) {
      if (cardKey) {
        var held = els.card.contains(document.activeElement);
        cardKey = null;
        asks = false;
        els.status.textContent = '';
        MM.dom.qa('[data-modal-focus]', els.card).forEach(function (el) { el.removeAttribute('data-modal-focus'); });
        leave(els.card);
        reach();
        if (held) (els.play.inert || els.play.hidden ? $('[data-close]') : els.play).focus({ preventScroll: true });
      }
      return;
    }
    MM.dom.setText(els.cardTitle, card.title);
    MM.dom.setText(els.cardLine, card.line);
    MM.dom.setText(els.cardNote, card.note || '');
    setHidden(els.cardNote, !card.note);
    if (key === cardKey) return;
    var refocus = els.card.contains(document.activeElement);
    cardKey = key;
    asks = !!card.ask && card.acts.length + (card.link ? 1 : 0) > 0;
    closeMenu();
    els.card.className = 'tv-rem__panel' + (card.upnext ? ' is-upnext' : '');
    els.card.setAttribute('role', 'group');
    els.card.setAttribute('aria-labelledby', 'tv-card-title');
    els.card.setAttribute('aria-describedby', 'tv-card-line');
    // Up next shows the episode it leads to; its words are the panel's own to a screen reader.
    setHidden(els.cardNext, !card.upnext);
    if (card.upnext) {
      var nx = p.next;
      MM.dom.setText(els.cardWhat, nx.season != null ? code(nx) + (nx.title ? ' · ' + nx.title : '') : nx.label || '');
      MM.dom.setText(els.cardWhen, card.when);
      els.cardPic.hidden = true;
      if (nx.season != null && nx.rating_key) els.cardPic.src = thumbUrl(nx.rating_key, SMALL_W);
    }
    // A button that waits keeps the width it had, so that nothing beside it moves.
    var widths = Array.prototype.map.call(els.cardActions.children, function (b) { return b.offsetWidth; });
    els.cardActions.textContent = '';
    card.acts.forEach(function (a, i) {
      var btn = act(a[0], a[1], i, card.counting);
      btn.disabled = !!a[2];
      if (a[2] && widths[i]) btn.style.minWidth = widths[i] + 'px';
      els.cardActions.appendChild(btn);
    });
    if (card.upnext) countDown(p);
    linkFn = card.link ? card.link[1] : null;
    setHidden(els.cardLink, !card.link);
    if (card.link) MM.dom.setText(els.cardLink, card.link[0]);
    enter(els.card);
    reach();
    // One that waits for nobody does not take the focus: a press meant to pause would start it, so it
    // is said. One that asks is read out as it takes the focus, and the old word goes.
    els.status.textContent = card.upnext ? card.title + ': ' + card.line : '';
    var first = els.cardActions.firstElementChild || (card.link ? els.cardLink : null);
    els.cardLink.toggleAttribute('data-modal-focus', asks && first === els.cardLink);
    // What the remote opens on, where it opens at what asks.
    if (first && asks) first.setAttribute('data-modal-focus', '');
    if (first && (asks || refocus)) first.focus({ preventScroll: true });
  }
  els.cardLink.addEventListener('click', function () { if (linkFn) linkFn(); });
  els.cardPic.addEventListener('load', function () { els.cardPic.hidden = false; });
  els.cardPic.addEventListener('error', function () { els.cardPic.hidden = true; });

  /* What is under a menu is out of reach; the controls, under what the play waits for. */
  function reach() {
    var over = !!menuOpen || choosing;
    var av = !!chooser && chooser.isOpen();
    els.mid.inert = over || av;
    els.bottom.inert = !!cardKey || over;
    els.card.inert = !cardKey || over;
    els.top.inert = over || av;
    els.seekRow.inert = over || av;
    els.sess.inert = over || av || !!gone || isOff();
    els.play.toggleAttribute('data-modal-focus', !asks && !els.play.hidden && !els.play.inert);
    keepFocus();
  }

  /* ── a card grown out of its pill ── */

  /* A card of the remote's (a menu, Audio & subtitles, Play on) grows out of the pill that opens it,
     over the remote lightly dimmed, and goes back into it; with less motion it fades. A shape of its
     own draws its glass as it grows; its words come once the cut to that shape is whole, and go
     before the glass starts back, so no word is ever seen cut. One at a time: a card on its way back is ended at once as another comes, so no press is lost. */
  var CARD_IN_MS = 440;
  var CARD_OUT_MS = 300;
  var CARD_FADE_MS = 160;
  var CARD_FADE_OUT_MS = 120;
  var CARD_BACK = 'cubic-bezier(.32, 0, .18, 1)';
  var CARD_WORDS_IN = 0.16; // of CARD_IN_MS: the words' fade once the cut is whole
  var CARD_WORDS_OUT = 0.15; // of CARD_OUT_MS: the words gone, as the glass waits to go back
  var grown = null; // the card open: {pill, card, veil, width, down, shape, ghost, runs, timer}
  var going = null; // ends at once the card going back into its pill

  function narrow() { return global.innerWidth < 700; }
  function endCard() { if (going) going(); }
  function rectOf(r) { return { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' }; }
  /* The pill's own fill, which the shape starts in: drawn by the pill, or by its ::before. */
  function fillOf(pill) {
    var clear = function (c) { return !c || c === 'transparent' || /[,/]\s*0\)$/.test(c); };
    var a = global.getComputedStyle(pill).backgroundColor;
    var b = global.getComputedStyle(pill, '::before').backgroundColor;
    return !clear(a) ? a : !clear(b) ? b : 'rgba(255, 255, 255, 0.08)';
  }
  function glassPaint(glass) { return { backgroundColor: glass.backgroundColor, borderColor: glass.borderColor, boxShadow: glass.boxShadow }; }
  /* The card's words cut to the pill's box, *pr*, within the card's own, *fr*. */
  function cutToPill(pr, fr) {
    var cut = function (v) { return Math.max(0, v).toFixed(1) + 'px'; };
    return 'inset(' + [pr.top - fr.top, fr.right - pr.right, fr.bottom - pr.bottom, pr.left - fr.left].map(cut).join(' ') + ' round ' + pr.height / 2 + 'px)';
  }
  /* How far through *easing* (a linear() spring, or a cubic-bezier() or keyword one) it first comes
     within *gap* of its end; 1 for an easing it cannot read. */
  var BEZIERS = { ease: [0.25, 0.1, 0.25, 1], 'ease-in': [0.42, 0, 1, 1], 'ease-out': [0, 0, 0.58, 1], 'ease-in-out': [0.42, 0, 0.58, 1], linear: [0, 0, 1, 1] };
  function wholeAt(easing, gap) {
    var m = /^linear\((.*)\)$/.exec(easing);
    if (m && !/%/.test(m[1])) {
      var v = m[1].split(',').map(parseFloat);
      for (var i = 1; i < v.length; i++) {
        if (v[i] >= 1 - gap) return (i - 1 + (1 - gap - v[i - 1]) / (v[i] - v[i - 1])) / (v.length - 1);
      }
      return 1;
    }
    m = /^cubic-bezier\((.*)\)$/.exec(easing);
    var b = m ? m[1].split(',').map(parseFloat) : BEZIERS[easing];
    if (!b || b.length !== 4 || b.some(isNaN)) return 1;
    var at = function (u, p1, p2) { return 3 * (1 - u) * (1 - u) * u * p1 + 3 * (1 - u) * u * u * p2 + u * u * u; };
    for (var u = 0; u <= 1; u += 0.001) {
      if (at(u, b[1], b[3]) >= 1 - gap) return at(u, b[0], b[2]);
    }
    return 1;
  }
  function unlit(shadow) { return (shadow || 'none').replace(/rgba?\([^)]*\)/g, 'rgba(0, 0, 0, 0)'); }

  /* Beside the middle of its pill, in the remote's column of controls, narrowed to it where it is
     wider; from the pill's top down (`down`), else from its foot up, unless there is more room
     under it than over it. */
  function placeCard(g) {
    var pr = g.pill.getBoundingClientRect();
    var sheet = els.sheet.getBoundingClientRect();
    var pad = global.getComputedStyle ? global.getComputedStyle(els.sheet) : {};
    var lo = sheet.left + (parseFloat(pad.paddingLeft) || 0);
    var hi = sheet.right - (parseFloat(pad.paddingRight) || 0);
    var width = Math.min(g.width, hi - lo);
    var s = g.card.style;
    var over = pr.bottom - Math.max(12, sheet.top + 8);
    var under = global.innerHeight - pr.top - 12;
    s.width = width + 'px';
    s.left = Math.max(lo, Math.min(hi - width, pr.left + pr.width / 2 - width / 2)) + 'px';
    s.maxHeight = '';
    var tall = g.card.offsetHeight || 0;
    var down = g.down || tall > over && under > over;
    // Fitting neither over nor under its pill, as on a phone held sideways, it has the remote's height.
    var whole = tall > Math.max(over, under);
    var top = Math.max(12, sheet.top + 8);
    s.maxHeight = (whole ? global.innerHeight - 12 - top : down ? under : over) + 'px';
    s.top = whole ? top + 'px' : down ? pr.top + 'px' : 'auto';
    s.bottom = down || whole ? 'auto' : global.innerHeight - pr.bottom + 'px';
    return pr;
  }

  /* The pill as it is drawn, over the shape as it starts to grow and as it ends going back. */
  function ghostOf(pill, pr) {
    var ghost = pill.cloneNode(true);
    ['id', 'data-menu', 'data-play-on', 'data-av-btn', 'data-live'].forEach(function (k) { ghost.removeAttribute(k); });
    ghost.classList.add('tv-card-ghost');
    ghost.setAttribute('aria-hidden', 'true');
    ghost.inert = true;
    Object.assign(ghost.style, rectOf(pr), { opacity: '' });
    els.sheet.appendChild(ghost);
    return ghost;
  }

  /* o: {width, down, shut: what closes it, as a tap beside it does}. */
  function growCard(pill, card, o) {
    endCard();
    var veil = document.createElement('div');
    veil.className = 'tv-card-veil';
    veil.addEventListener('click', function () { o.shut(); });
    root.appendChild(veil);
    card.classList.add('tv-card');
    card.classList.remove('is-leaving');
    var g = grown = { pill: pill, card: card, veil: veil, width: o.width, down: !!o.down, runs: [], at: now(), settle: calm() ? CARD_FADE_MS : CARD_IN_MS };
    var pr = placeCard(g);
    var ghost = !calm() && typeof card.animate === 'function' ? ghostOf(pill, pr) : null;
    // Under reduced motion the card only fades over it: the pill stays, rather than blink out.
    if (!calm()) pill.style.opacity = '0';
    if (typeof card.animate !== 'function') return;
    if (calm()) {
      g.runs = [veil, card].map(function (el) { return el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: CARD_FADE_MS, easing: 'ease-out' }); });
      return;
    }
    var fr = card.getBoundingClientRect();
    var drawn = global.getComputedStyle(card);
    var glass = {
      backgroundColor: drawn.backgroundColor, borderColor: drawn.borderLeftColor, boxShadow: drawn.boxShadow,
      borderRadius: drawn.borderTopLeftRadius || '20px',
    };
    var shape = document.createElement('div');
    shape.className = 'tv-card-shape';
    Object.assign(shape.style, rectOf(fr), glass);
    shape.style.webkitBackdropFilter = shape.style.backdropFilter = drawn.backdropFilter || drawn.webkitBackdropFilter || 'none';
    root.appendChild(shape);
    card.classList.add('is-bare');
    g.shape = shape;
    g.ghost = ghost;
    card.style.transformOrigin = pr.left + pr.width / 2 - fr.left + 'px ' + (pr.top + pr.height / 2 - fr.top) + 'px';
    var pillPaint = { backgroundColor: fillOf(pill), borderColor: 'rgba(255, 255, 255, 0)', boxShadow: unlit(glass.boxShadow) };
    var spring = springCurve();
    // The cut follows the glass, whatever its easing; it is whole once within half a pixel of it.
    var deepest = Math.max(1, pr.top - fr.top, fr.right - pr.right, fr.bottom - pr.bottom, pr.left - fr.left);
    var whole = wholeAt(spring, 0.5 / deepest);
    // An easing slow to reach its end has the words' fade run on past the glass's.
    var long = CARD_IN_MS * Math.max(1, whole + CARD_WORDS_IN);
    g.runs = [
      shape.animate([Object.assign(rectOf(pr), { borderRadius: pr.height / 2 + 'px' }), Object.assign(rectOf(fr), { borderRadius: glass.borderRadius })],
        { duration: CARD_IN_MS, easing: spring }),
      // Its glass is whole early, so that what is under it never reads through the words.
      shape.animate([pillPaint, glassPaint(glass)], { duration: CARD_IN_MS * 0.2, easing: 'ease-out' }),
      ghost.animate([{ opacity: 1 }, { opacity: 0, offset: 0.3 }, { opacity: 0 }], { duration: CARD_IN_MS, fill: 'forwards' }),
      // The words wait, unseen, until the cut is whole, so no line of them is seen cut.
      card.animate([
        { opacity: 0, transform: 'scale(.94)' },
        { opacity: 0, transform: 'scale(.94)', offset: whole * CARD_IN_MS / long, easing: curve('--ease-out') || 'ease-out' },
        { opacity: 1, transform: 'none', offset: (whole + CARD_WORDS_IN) * CARD_IN_MS / long },
        { opacity: 1, transform: 'none' },
      ], { duration: long }),
      // Cut to the glass as it grows, so nothing in it is drawn past its edge.
      card.animate([{ clipPath: cutToPill(pr, fr) }, { clipPath: 'inset(0px 0px 0px 0px round ' + glass.borderRadius + ')' }],
        { duration: CARD_IN_MS, easing: spring }),
      veil.animate([{ opacity: 0 }, { opacity: 1 }], { duration: CARD_IN_MS * 0.6, easing: 'ease-out' }),
    ];
    g.timer = setTimeout(function () { grownIn(g); }, long);
  }

  /* A press begun as a card grew over its own pill was a second tap of that pill: the row now under
     the finger is left alone. A click with no press (keys, screen readers) has detail 0 and acts. */
  root.addEventListener('click', function (e) {
    var g = grown;
    if (!g || !e.detail || !g.card.contains(e.target) || pressedAt >= g.at + g.settle) return;
    e.stopPropagation();
    e.preventDefault();
  }, true);

  /* Grown: the card draws its own glass again. */
  function grownIn(g) {
    clearTimeout(g.timer);
    g.runs.splice(0).forEach(function (a) { a.cancel(); });
    [g.shape, g.ghost].forEach(function (el) { if (el) el.remove(); });
    g.shape = g.ghost = null;
    g.card.classList.remove('is-bare');
    g.card.style.transformOrigin = '';
  }

  /* Back into its pill, from where it is; then `gone`. What goes lets presses through: a pill pressed
     meanwhile, its own too, opens its card. */
  function shrinkCard(gone) {
    var g = grown;
    if (!g) { if (gone) gone(); return; }
    grown = null;
    var card = g.card;
    var animated = typeof card.animate === 'function';
    var from = g.shape ? g.shape.getBoundingClientRect() : animated && !calm() ? card.getBoundingClientRect() : null;
    // Words still unseen as it grew stay unseen as it goes back.
    var shown = animated ? parseFloat(global.getComputedStyle(card).opacity) : 1;
    grownIn(g);
    card.classList.add('is-leaving');
    card.style.pointerEvents = g.veil.style.pointerEvents = 'none';
    g.veil.inert = true;
    var timer;
    var end = function () {
      clearTimeout(timer);
      going = null;
      g.runs.splice(0).forEach(function (a) { a.cancel(); });
      [g.veil, g.shape, g.ghost].forEach(function (el) { if (el) el.remove(); });
      card.classList.remove('is-leaving', 'is-bare');
      card.style.pointerEvents = card.style.transformOrigin = '';
      g.pill.style.opacity = '';
      if (gone) gone();
    };
    going = end;
    var fade = [{ opacity: 1 }, { opacity: 0 }];
    if (!animated || calm()) {
      if (animated) g.runs = [g.veil, card].map(function (el) { return el.animate(fade, { duration: CARD_FADE_OUT_MS, easing: 'ease-out', fill: 'forwards' }); });
      timer = setTimeout(end, calm() ? CARD_FADE_OUT_MS : CARD_OUT_MS);
      return;
    }
    var pr = g.pill.getBoundingClientRect();
    var drawn = global.getComputedStyle(card);
    var shape = g.shape = document.createElement('div');
    shape.className = 'tv-card-shape';
    shape.style.webkitBackdropFilter = shape.style.backdropFilter = drawn.backdropFilter || drawn.webkitBackdropFilter || 'none';
    root.appendChild(shape);
    var glass = { backgroundColor: drawn.backgroundColor, borderColor: drawn.borderLeftColor, boxShadow: drawn.boxShadow, borderRadius: drawn.borderTopLeftRadius || '20px' };
    card.classList.add('is-bare');
    g.ghost = ghostOf(g.pill, pr);
    g.ghost.style.opacity = '0';
    var big = Object.assign(rectOf(from), { borderRadius: glass.borderRadius });
    g.runs = [
      // The glass waits for the words to go, then goes back into its pill.
      shape.animate([big, Object.assign({ offset: CARD_WORDS_OUT, easing: CARD_BACK }, big), Object.assign(rectOf(pr), { borderRadius: pr.height / 2 + 'px' })],
        { duration: CARD_OUT_MS, fill: 'forwards' }),
      shape.animate([glassPaint(glass), Object.assign(glassPaint(glass), { offset: 0.6 }),
        { backgroundColor: fillOf(g.pill), borderColor: 'rgba(255, 255, 255, 0)', boxShadow: unlit(glass.boxShadow) }],
      { duration: CARD_OUT_MS, fill: 'forwards' }),
      // The words are gone before the glass moves, so none is drawn past its edge or seen cut.
      card.animate([
        { opacity: isNaN(shown) ? 1 : shown, transform: 'none', easing: 'ease-out' },
        { opacity: 0, transform: 'scale(.96)', offset: CARD_WORDS_OUT },
        { opacity: 0, transform: 'scale(.96)' },
      ], { duration: CARD_OUT_MS, fill: 'forwards' }),
      g.ghost.animate([{ opacity: 0 }, { opacity: 0, offset: 0.55 }, { opacity: 1 }], { duration: CARD_OUT_MS, fill: 'forwards' }),
      g.veil.animate(fade, { duration: CARD_OUT_MS, easing: 'ease-out', fill: 'forwards' }),
    ];
    timer = setTimeout(end, CARD_OUT_MS);
  }

  /* ── menus ── */

  var MENU = {
    chapters: function (p) {
      var at = chapterAt(position());
      return { title: 'Chapters', chapters: true, rows: (p.chapters || []).map(function (c, n) {
        return [c.title, fmt(c.start_s), c === at, function () { seekTo(c.start_s); }, false, chapterPic(p, c, n)];
      }) };
    },
    quality: function (p) {
      var steers = canSteer();
      var q = qualityOf(p);
      var rows = q.offered.map(function (row) {
        var on = q.plays === row[0];
        var why = row[0] === 'original' && q.noOriginal;
        // A start that failed once may well play the next time; any other reason would only convert again.
        var off = why && p.original_why !== 'start_failed';
        var side = why ? ROW_WHY[p.original_why] || ROW_NOT_PLAYED : row[2];
        var step = on && !why && stepRow(p);
        var now = step && (row[0] === 'auto' ? p.adapt.from === 'auto' : row[0] === 'original' && p.adapt.from === 'original');
        if (now) side = 'Playing ' + step[1] + ' \u00b7 ' + step[2] + (row[0] === 'auto' ? ' now' : ' for now: connection too slow');
        return [row[1], side, on, function () { if (!on && steers) start({ kind: 'quality', quality: row[0] }); }, off, undefined, !!now];
      });
      return { title: 'Quality', group: 'On ' + name(), rows: rows, stack: true, dead: !steers };
    },
    /* What the TV does of its volume, and on a keyboard its keys: titled Keys when they are all it holds. */
    more: function () {
      var volume = noVolume();
      var keys = mouse.matches;
      return { title: keys && !volume ? 'Keys' : 'More', rows: [], volume: volume, keys: keys };
    },
  };
  function noVolume() { return !!tv && tv.can_volume === false; }

  /* The qualities offered for what plays, and the one it plays: where the server gives a reason the
     picture did not go as it is, Automatic plays. None is offered for a Chromecast's play that has none. */
  function qualityOf(what) {
    var cast = isCast();
    var noOriginal = !cast && !what.copied && !!what.original_why;
    var asked = what.quality || (cast ? 'auto' : 'original');
    return {
      noOriginal: noOriginal,
      plays: asked === 'original' && noOriginal ? 'auto' : asked,
      offered: cast && !what.quality ? [] : QUALITIES.filter(function (q) { return !cast || (q[0] !== 'original' && q[0] !== '1080p-5000' && q[0] !== '720p-2000'); }),
    };
  }
  function showQuality(what) {
    var q = qualityOf(what);
    var on = QUALITIES.filter(function (row) { return row[0] === q.plays; })[0];
    setHidden(els.quality, !q.offered.length || !on);
    if (!on) return;
    // Automatic, or an Original that stepped down, says what it plays now, in a quieter colour.
    var step = !q.noOriginal && (q.plays === 'auto' || q.plays === 'original') && what.adapt && what.adapt.from === q.plays && stepRow(what);
    var name = els.qualityName;
    if (step) {
      name.textContent = on[3] + ' \u00b7 ';
      var res = name.appendChild(document.createElement('span'));
      res.className = 'tv-rem__q-res';
      res.textContent = step[3];
    } else {
      MM.dom.setText(name, on[3]);
    }
    attr(els.quality, 'aria-label', 'Quality: ' + on[1]);
  }

  function openMenu(kind, from) {
    var p = play();
    if (kind === 'more' ? !about() : !p || !canSteer()) return;
    endCard();
    var menu = MENU[kind](p);
    els.poTitle.textContent = menu.title;
    els.poList.textContent = '';
    els.poGroup.textContent = menu.group || '';
    els.poGroup.hidden = !menu.group;
    els.poKeys.hidden = !menu.keys;
    els.poKeysHead.hidden = !menu.volume;
    els.poList.classList.toggle('chapter-list', !!menu.chapters);
    menu.rows.forEach(function (r, i) {
      var btn = document.createElement('button');
      btn.type = 'button';
      if (menu.dead || r[4]) btn.setAttribute('aria-disabled', 'true');
      btn.setAttribute('role', 'menuitemradio');
      btn.setAttribute('aria-checked', r[2] ? 'true' : 'false');
      if (menu.chapters) chapterRow(btn, r, i);
      else menuRow(btn, r, menu.stack);
      btn.addEventListener('click', function () {
        if (r[4]) return;
        closeMenu();
        r[3]();
      });
      els.poList.appendChild(btn);
    });
    els.poNote.hidden = !menu.volume;
    els.po.hidden = els.po.inert = false;
    from.setAttribute('aria-expanded', 'true');
    menuOpen = { kind: kind, from: from };
    follow();
    reach();
    var wide = Math.min(global.innerWidth - (narrow() ? 16 : 24), menu.chapters ? 400 : 340);
    growCard(from, els.po, { width: wide, down: kind === 'more', shut: closeMenu });
    // It opens on the row that is on, in the middle of what shows of the list where the list is long.
    var on = els.poList.querySelector('[aria-checked="true"]');
    els.poBody.scrollTop = on ? on.offsetTop - els.poBody.offsetTop - (els.poBody.clientHeight - on.offsetHeight) / 2 || 0 : 0;
    if (menu.chapters) riseFromTop();
    fadeEnds();
    (on || els.poList.firstElementChild || els.po.querySelector('[data-po-close]')).focus({ preventScroll: true });
  }

  function menuRow(btn, r, stack) {
    btn.className = 'player-menu-item ' + (stack ? 'player-menu-item--stack' : 'player-menu-item--split');
    var main = document.createElement('span');
    main.className = 'player-menu-main';
    main.textContent = r[0];
    var side = document.createElement('span');
    side.className = 'player-menu-side';
    side.textContent = r[1];
    if (r[6]) side.classList.add('is-now');
    btn.append(main, side, MM.dom.icon('i-check', 'player-menu-tick'));
  }

  /* As the Watch player's chapter menu (_player.css): the chapter's picture, or a tile with its
     number while it has none, then its title and where it starts. */
  function chapterRow(btn, r, i) {
    btn.className = 'chapter-row';
    var pic = document.createElement('span');
    pic.className = 'chapter-thumb';
    pic.setAttribute('data-n', String(i + 1));
    if (r[5]) {
      var img = document.createElement('img');
      img.alt = '';
      img.decoding = 'async';
      img.loading = 'lazy';
      img.addEventListener('load', function () { img.classList.add('is-loaded'); });
      img.addEventListener('error', function () { img.remove(); });
      img.src = r[5];
      pic.appendChild(img);
    }
    var text = document.createElement('span');
    text.className = 'chapter-text';
    var title = document.createElement('span');
    title.className = 'chapter-title';
    title.textContent = r[0];
    var time = document.createElement('span');
    time.className = 'chapter-time';
    time.textContent = r[1];
    text.append(title, time);
    btn.append(pic, text);
  }

  /* The picture of a chapter of what plays on a TV, as the TV's own people are given it. */
  function chapterPic(p, c, n) {
    if (!c.has_thumb || !tv || tv.id === CAST || p.rating_key == null) return null;
    return LIST + '/' + encodeURIComponent(tv.id) + '/chapter/' + encodeURIComponent(p.rating_key) + '/' + n + '.jpg';
  }

  /* The rows rise one after another from the first in view, where the list opened. */
  function riseFromTop() {
    var top = els.poBody.getBoundingClientRect().top, first = -1;
    Array.prototype.forEach.call(els.poList.children, function (row, i) {
      if (first < 0 && row.getBoundingClientRect().bottom > top) first = i;
      row.style.setProperty('--i', String(first < 0 ? 0 : Math.min(8, i - first)));
    });
  }

  // What scrolls under the menu's title fades at an end that has more.
  function fadeEnds() { MM.tracks.fadeEnds(els.poBody); }
  els.poBody.addEventListener('scroll', fadeEnds);

  /* ── audio and subtitles ── */

  var avWrap = $('[data-av]');
  var chooser = MM.tracks ? MM.tracks.create({ wraps: [avWrap], opening: openTracks, closed: underTracks, pick: pickTracks, loud: pickLoud }) : null;
  // Each settings pill swells round the pointer, as the top bar's islands do (core/swell.js).
  if (MM.swell) MM.dom.qa('.tv-rem__tools .player-pill', root).forEach(function (pill) { MM.swell.attach(pill, { skin: '::before' }); });

  /* While it is open what is under it is out of reach, as under the remote's menus. */
  function underTracks(open) {
    if (!open && grown && grown.card.classList.contains('player-av')) shrinkCard();
    els.mid.inert = els.top.inert = els.seekRow.inert = !!open;
    MM.dom.qa('.tv-rem__tp > *, .tv-rem__tools > *, .tv-rem__vol, .tv-rem__skip-slot, .tv-rem__sess', root).forEach(function (el) { if (el !== avWrap) el.inert = !!open; });
    if (!open) render();
  }
  /* By title, whether a choice is kept for it, what a change that fails goes back to, what is
     kept for its subtitles as the server gave it, and the person's defaults:
     {remembered, subtitle, defaults}. */
  var keptFor = {};
  function openTracks() {
    closeMenu();
    underTracks(true);
    // The chooser is drawn once this has returned: then it grows out of its pill.
    Promise.resolve().then(function () {
      var box = avWrap.querySelector('.player-av:not(.is-leaving)');
      if (!box || !chooser.isOpen()) return;
      var wide = narrow() ? global.innerWidth - 16 : Math.min(global.innerWidth - 24, 572);
      growCard($('.player-av-btn'), box, { width: wide, shut: function () { chooser.close(true); } });
    });
    var p = play();
    var key = p && String(p.rating_key);
    if (!key || key in keptFor) return;
    MM.api.get(tracksUrl(key)).then(function (data) {
      if (heardKept(key, data)) showTracks(play(), canSteer());
    }, function () { /* not known: what was is kept as a choice */ });
  }

  function heardKept(key, data) {
    if (!data || typeof data.remembered !== 'boolean') return false;
    keptFor[key] = { remembered: data.remembered, subtitle: data.remembered_subtitle_choice || null, defaults: data.defaults || (keptFor[key] || {}).defaults || null };
    heardLoud(data.defaults);
    return true;
  }

  function trackState(p, change) {
    var kept = keptFor[String(p.rating_key)] || {};
    return Object.assign({
      audio: p.audio || null, subtitle: p.subtitle && p.subtitle !== 'off' ? p.subtitle : null,
      audio_tracks: p.audio_tracks || [], subtitle_tracks: p.subtitle_tracks || [],
      remembered: !!kept.remembered, defaults: kept.defaults || null,
      loud: loudState(p),
      title: p.title, series: episode(p), on: name(),
    }, change || {});
  }

  /* Someone else's play on a TV levels as their own setting says, which the play carries. */
  function loudState(p) {
    var busy = loudBusy || !!loudStart;
    if (p.mine !== false) return typeof loudOn === 'boolean' ? { on: loudOn, available: loudAvailable, busy: busy } : null;
    if (isCast() || typeof p.reduce_loud !== 'boolean') return null;
    return { on: busy && loudFor !== null ? loudFor : p.reduce_loud, available: loudAvailable, busy: busy, for: p.by };
  }

  /* What the TV plays, or played; a pick only while it may be steered. */
  var loudAsked = false;
  function showTracks(what, steers) {
    if (!chooser) return;
    // The switch is there when the sheet opens, not after it: asked as soon as a title plays.
    if (what && what.rating_key != null && loudOn === null && !loudAsked) {
      loudAsked = true;
      askLoud(String(what.rating_key), 1);
    }
    chooser.set(what ? trackState(what) : null);
    // While Reduce loud sounds is saved and the picture starts again, the sheet stays open on its busy switch.
    var held = steers || loudBusy || !!loudStart;
    avWrap.inert = !held;
    avWrap.classList.toggle('is-dead', !held);
    if (!held) chooser.close(false);
    else if (chooser.isOpen()) underTracks(true);
  }

  /* A failed ask is asked again a little later, a few times, so that the switch is not missing for
     the whole play. */
  var LOUD_ASKS = 3;
  var LOUD_ASK_MS = 2000; // before the second ask; twice as long before each after it
  function askLoud(key, tries) {
    MM.api.get(tracksUrl(key)).then(function (data) {
      if (heardKept(key, data)) showTracks(play(), canSteer());
    }, function () {
      if (tries >= LOUD_ASKS) return;
      setTimeout(function () {
        if (loudOn === null && !ended) askLoud(key, tries + 1);
      }, LOUD_ASK_MS * Math.pow(2, tries - 1));
    });
  }

  function tracksUrl(key) { return '/api/watch/tracks/' + encodeURIComponent(key); }

  var LOUD_UNSAVED = 'Couldn’t change Reduce loud sounds. Try again.';
  var LOUD_UNSTARTED = 'Couldn’t restart on the TV. Try again.';
  var LOUD_START_MS = 6000; // that a new play is waited for at most
  var LOUD_PLAYING_MS = 20000; // that it is waited for to play, from the press
  var loudOn = null;        // the person's setting as shown; null until the server has said
  var loudSaved = null;     // as the server last confirmed it
  var loudBusy = false;     // a save is not answered yet
  var loudAvailable = true; // whether this server can level at all, as it last said
  var loudStart = null;     // {id, from, at, timer} while a TV started again is waited for
  var loudFor = null;       // what was pressed over someone else's play, shown while it is busy

  function endLoudStart() {
    if (!loudStart) return;
    clearTimeout(loudStart.timer);
    delete starting[loudStart.id];
    loudStart = null;
    loudFor = null;
    render();
  }

  /* A new play shows loading first, for as long as the TV takes: the switch stays busy until it
     can be steered, or until so long after the press. */
  function heardStart(p) {
    if (!p) { endLoudStart(); return; }
    if (p.play_id === loudStart.from) return;
    if (['playing', 'paused', 'buffering'].indexOf(p.state) !== -1) { endLoudStart(); return; }
    if (loudStart.seen) return;
    loudStart.seen = true;
    clearTimeout(loudStart.timer);
    loudStart.timer = setTimeout(loudStartLate, Math.max(0, LOUD_PLAYING_MS - (now() - loudStart.at)));
  }

  /* The TV did not play again in time: the setting is kept, the picture was not started with it. */
  function loudStartLate() {
    endLoudStart();
    global.UIFeedback.error(LOUD_UNSTARTED);
  }

  /* The setting is the person's, so what any answer says holds for every title. */
  function heardLoud(defaults) {
    if (!defaults || typeof defaults.reduce_loud !== 'boolean') return;
    loudAvailable = defaults.loud_available !== false;
    loudSaved = defaults.reduce_loud;
    if (!loudBusy) loudOn = loudSaved;
  }

  /* The picture shows it starting at once, and the sheet stays open on the switch, busy until the
     picture plays again. The server levels the sound of the stream it starts and starts a paired
     TV's again itself; a Chromecast is started again here. */
  function pickLoud(on) {
    var p = play();
    if (p && p.mine === false && !isCast()) { pickTheirLoud(p, on); return; }
    if (!p || loudBusy || loudStart || !loudAvailable || on === loudSaved) { render(); return; }
    var id = tv.id;
    loudBusy = true;
    loudOn = on;
    starting[id] = true;
    render();
    MM.api.put('/api/account/playback', { reduce_loud: on }).then(function () {
      loudBusy = false;
      loudSaved = on;
      if (!tv || tv.id !== id || !canStart(p)) { delete starting[id]; render(); return; }
      // Waited for until its new play shows, and then until it plays.
      loudStart = { id: id, from: p.play_id, at: now(), timer: setTimeout(loudStartLate, LOUD_START_MS) };
      render();
      if (isCast()) {
        return postCast(restartWith(p, 'loud', trackState(p))).then(null, function (err) { refuse(err || {}); }).then(function () {
          endLoudStart();
          schedule();
        });
      }
    }, function () {
      loudBusy = false;
      loudOn = loudSaved;
      delete starting[id];
      render();
      global.UIFeedback.error(LOUD_UNSAVED);
    });
  }

  // Another person's play is not started again by the server.
  function canStart(p) { return p.mine !== false; }

  /* Over someone else's play the TV changes their setting and starts their play again itself; the
     switch is busy as over one's own, until the new play plays. */
  function pickTheirLoud(p, on) {
    if (loudBusy || loudStart || !loudAvailable || on === p.reduce_loud) { render(); return; }
    var id = tv.id;
    loudBusy = true;
    loudFor = on;
    starting[id] = true;
    render();
    post({ kind: 'loud', reduce_loud: on, play_id: p.play_id }).then(function (data) {
      loudBusy = false;
      // No command: the play already levels as asked, and is not started again.
      if (!tv || tv.id !== id || data.id == null) { loudFor = null; delete starting[id]; render(); return; }
      loudStart = { id: id, from: p.play_id, at: now(), timer: setTimeout(loudStartLate, LOUD_START_MS) };
      // The answer may already show the new play.
      heardStart(play());
      render();
    }, function (err) {
      err = err || {};
      loudBusy = false;
      loudFor = null;
      delete starting[id];
      render();
      // Where the TV is gone, was sent elsewhere or moved on to another play, that is what is said.
      if (sentTo(err) || isGone(err) || PASSING.indexOf(err.error) !== -1) refuse(err);
      else global.UIFeedback.error(LOUD_UNSAVED);
    });
  }

  /* Kept for the title, then the TV or Chromecast starts the picture again where it is, with what
     the server says now plays for the person. Only a change to tracks it cannot play goes back to
     what was; on any other failure the choice stays, for the next start. */
  function pickTracks(change) {
    var p = play();
    if (!p || !canSteer()) return;
    var id = tv.id;
    var key = String(p.rating_key);
    var what = change.reset ? 'reset' : change.audio !== undefined ? 'audio' : 'subtitle';
    var before = trackState(p);
    chooser.changing(true);
    if (what !== 'reset' && !isCast()) { playThenKeep(p, what, change, before); return; }
    var kept = what === 'reset' ? MM.api.delete(tracksUrl(key)) : MM.api.put(tracksUrl(key), what === 'audio' ? { audio: change.audio } : { subtitle: change.subtitle });
    kept.then(function (data) {
      var was = keptFor[key] && keptFor[key].remembered;
      var wasSubtitle = keptFor[key] && keptFor[key].subtitle;
      heardKept(key, data);
      var after = trackState(p, { audio: data.audio || null, subtitle: data.subtitle || null });
      if (after.audio === before.audio && after.subtitle === before.subtitle) {
        say(MM.tracks.said(what, after, false));
        return null;
      }
      var body = restartWith(p, what, after);
      starting[id] = true;
      render();
      return (isCast() ? postCast(body) : post(body)).then(function () {
        say(MM.tracks.said(what, after, false));
      }, function (err) {
        if (!err || err.error !== 'track_unavailable') { refuse(err || {}); return; }
        // The subtitles kept, given back as they were; not known, none is named, as Off would
        // hide every episode's signs and songs. A reset puts back the audio that played as well.
        var subtitles = wasSubtitle ? { subtitle_choice: wasSubtitle } : { subtitle: null };
        var back = was === false || (what === 'reset' && !was) ? null : what === 'audio' ? { audio: before.audio }
          : what === 'subtitle' ? subtitles : Object.assign({ audio: before.audio }, subtitles);
        (back ? MM.api.put(tracksUrl(key), back) : MM.api.delete(tracksUrl(key))).then(function (d) {
          heardKept(key, d);
        }, function () { /* said below */ });
        global.UIFeedback.error(MM.tracks.said(what, before, true));
      }).then(function () {
        delete starting[id];
        render();
        schedule();
      });
    }, function () {
      global.UIFeedback.error(MM.tracks.said(what, before, true));
    }).then(function () {
      chooser.changing(false);
    });
  }

  /* On a TV, audio or subtitles picked play first and are kept for the title once they do: kept
     first, a restart of mediaman before the TV had them would leave tracks Plex refuses kept. The
     audio is named, and the server picks the person's subtitles for it. A change refused for
     another reason is kept all the same, for the next start. */
  function playThenKeep(p, what, change, before) {
    var id = tv.id;
    var key = String(p.rating_key);
    var audio = what === 'audio';
    var subtitle = change.subtitle && change.subtitle !== 'off' ? change.subtitle : null;
    var keep = function () { return MM.api.put(tracksUrl(key), audio ? { audio: change.audio } : { subtitle: change.subtitle }); };
    var saidOf = function (data) { return MM.tracks.said(what, trackState(p, { audio: data.audio || null, subtitle: data.subtitle || null }), false); };
    var done = function () { chooser.changing(false); };
    if (audio ? change.audio === before.audio : subtitle === before.subtitle) {
      keep().then(function (data) { heardKept(key, data); say(saidOf(data)); }, function () {
        global.UIFeedback.error(MM.tracks.said(what, before, true));
      }).then(done);
      return;
    }
    var body = audio ? { kind: 'subtitles', subtitle: null, audio: change.audio, play_id: p.play_id }
      : { kind: 'subtitles', subtitle: subtitle || 'off', play_id: p.play_id };
    starting[id] = true;
    render();
    post(body).then(function () {
      return keep().then(function (data) { heardKept(key, data); say(saidOf(data)); }, function () { /* plays, not kept */ });
    }, function (err) {
      if (err && err.error === 'track_unavailable') { global.UIFeedback.error(MM.tracks.said(what, before, true)); return; }
      refuse(err || {});
      return keep().then(function (data) { heardKept(key, data); }, function () { /* said above */ });
    }).then(function () {
      delete starting[id];
      render();
      schedule();
      done();
    });
  }

  /* What starts the picture again with the tracks the server now picks for the person. "off" is
     sent only for Off picked: it is kept on to the next episodes, and hides their signs and songs.
     Otherwise the subtitle that is to play is named, or null clears the TV's own choice, so the
     server goes back to the person's. */
  function restartWith(p, what, after) {
    var body = { kind: 'subtitles', subtitle: after.subtitle || (what === 'subtitle' ? 'off' : null), play_id: p.play_id };
    if (isCast() && after.audio) body.audio = after.audio;
    return body;
  }

  function closeMenu() {
    if (!menuOpen) return;
    var from = menuOpen.from;
    var held = els.po.contains(document.activeElement);
    menuOpen = null;
    follow();
    els.po.inert = true;
    shrinkCard(function () { els.po.hidden = true; });
    from.setAttribute('aria-expanded', 'false');
    reach();
    if (held) from.focus({ preventScroll: true });
  }

  /* ── the seek bar ── */

  function timeAt(x) {
    var r = els.seek.getBoundingClientRect();
    return r.width ? Math.max(0, Math.min(1, (x - r.left) / r.width)) * duration() : 0;
  }
  function bubble(t) {
    var d = duration();
    var c = chapterAt(t);
    els.bubble.hidden = els.hover.hidden = false;
    els.hover.style.width = t / d * 100 + '%';
    els.bubbleTitle.textContent = c ? chapterLabel(c) : '';
    els.bubbleTitle.hidden = !c;
    els.bubbleTime.textContent = fmt(t);
    // How far a drag moves it, from where it was.
    var by = drag ? t - drag.from : null;
    els.bubbleBy.textContent = by == null || Math.abs(by) < 1 ? '' : (by < 0 ? '−' : '+') + fmt(Math.abs(by));
    var w = els.seek.getBoundingClientRect().width;
    var b = els.bubble.offsetWidth;
    els.bubble.style.transform = 'translateX(' + Math.round(Math.max(-40, Math.min(w - b + 40, t / d * w - b / 2))) + 'px)';
  }
  function endDrag(commit) {
    if (!drag) return;
    var t = drag.t;
    drag = null;
    els.seek.classList.remove('is-dragging');
    els.bubble.hidden = els.hover.hidden = true;
    if (commit) seekTo(t);
    else paintTime();
  }
  els.seek.addEventListener('pointerdown', function (e) {
    if (e.button || !canSteer() || !duration()) return;
    dropKeySeek();
    drag = { t: timeAt(e.clientX), from: position() };
    els.seek.setPointerCapture(e.pointerId);
    els.seek.classList.add('is-dragging');
    bubble(drag.t);
    paintTime();
  });
  els.seek.addEventListener('pointermove', function (e) {
    if (!duration() || !canSteer() && !drag) return;
    var t = timeAt(e.clientX);
    if (drag) { drag.t = t; paintTime(); } else if (e.pointerType !== 'mouse') return;
    bubble(t);
  });
  els.seek.addEventListener('pointerup', function () { endDrag(true); });
  els.seek.addEventListener('pointercancel', function () { endDrag(false); });
  els.seek.addEventListener('pointerleave', function () { if (!drag) els.bubble.hidden = els.hover.hidden = true; });

  var dragVolume = false;
  els.volume.addEventListener('input', function () {
    dragVolume = true;
    setVolume(Number(els.volume.value) / 100);
  });
  els.volume.addEventListener('change', function () {
    dragVolume = false;
    setVolume(Number(els.volume.value) / 100);
  });

  /* ── presses and keys ── */

  root.addEventListener('click', function (e) {
    function hit(sel) { return e.target.closest(sel); }
    if (hit('.play-on')) return; // Play on's own
    var pill = hit('[data-menu]');
    // The second press of a double click on the bar lands on the card as it opens: a press that
    // began before the card settled does nothing on it, nor beside it where the bar stood. A key
    // acts at once.
    // A slow double tap's second press comes later still: as a second click it is let pass only once
    // the card has stood a while.
    if (e.detail >= 2 && pressedAt >= openedAt && pressedAt < openedAt + DOUBLE_MS && !hit('[data-close]')) return;
    if (e.detail && pressedAt >= openedAt && pressedAt < openedAt + SETTLE_MS && !hit('[data-close]')) {
      var b = e.target === els.veil && openBar;
      if (!b || e.clientX >= b.left && e.clientX <= b.right && e.clientY >= b.top && e.clientY <= b.bottom) return;
    }
    if (hit('[data-close]') || e.target === els.veil) close();
    else if (hit('[data-po-close]')) closeMenu();
    else if (hit('[data-play]')) toggle();
    else if (hit('[data-back10]')) skip(-BACK_S);
    else if (hit('[data-fwd30]')) skip(FWD_S);
    else if (hit('[data-mute]')) mute();
    else if (pill) openMenu(pill.getAttribute('data-menu'), pill);
    else if (hit('[data-prev]')) stepTo(-1);
    else if (hit('[data-next]')) stepTo(1);
    else if (hit('[data-skip]')) skipOn();
    else if (hit('[data-retry]')) { if (retryFn) retryFn(); }
    else if (hit('[data-who]')) toggleWith(!e.detail);
    else if (hit('[data-with-who]')) setWith(hit('[data-with-who]').getAttribute('data-with-who'));
    else if (hit('[data-play-on]')) choose();
    else if (hit('[data-bring]')) bring();
    else if (hit('[data-stop]')) { if (!MM.dom.tooSoon(e)) stop(); }
  });

  root.addEventListener('pointerdown', function (e) {
    pressedAt = now();
    pressed(e.target && e.target.closest && e.target.closest('.tv-rem__btn, .tv-rem__round'));
  }, true);

  /* A press answers at once: the button gives, and a ring spreads from under the finger. */
  function pressed(btn) {
    if (!btn || calm()) return;
    btn.classList.remove('is-pressed');
    void btn.offsetWidth;
    btn.classList.add('is-pressed');
  }
  // Pressed stays until the ring has spread, however short the touch: then it comes back.
  ['animationend', 'animationcancel'].forEach(function (type) {
    root.addEventListener(type, function (e) {
      if (e.animationName === 'tv-press') e.target.classList.remove('is-pressed');
    });
  });

  root.addEventListener('keydown', function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (chooser && chooser.key(e)) {
      e.stopPropagation();
      return;
    }
    if (menuOpen) {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        closeMenu();
        return;
      }
      if (e.key === 'Tab') {
        var all = MM.dom.qa('button', els.po);
        var at = all.indexOf(document.activeElement);
        var step = e.shiftKey ? -1 : 1;
        e.preventDefault();
        all[at < 0 ? (step > 0 ? 0 : all.length - 1) : (at + step + all.length) % all.length].focus();
        return;
      }
      var rows = MM.dom.qa('[role="menuitemradio"]', els.poList);
      var i = rows.indexOf(document.activeElement);
      var to = { ArrowDown: (i + 1) % rows.length, ArrowUp: (i - 1 + rows.length) % rows.length, Home: 0, End: rows.length - 1 }[e.key];
      if (to !== undefined && rows.length) {
        e.preventDefault();
        e.stopPropagation();
        rows[to].focus();
      }
      return;
    }
    if (e.key === 'Escape') {
      if (!drag) return;
      e.preventDefault();
      e.stopPropagation();
      endDrag(false);
      return;
    }
    if (e.key === 'Tab') return;
    e.stopPropagation(); // the page's own keys are not the remote's
    if (e.target === els.volume || els.card.contains(e.target)) return;
    if (e.key === ' ' && !(e.target.closest && e.target.closest('button'))) {
      e.preventDefault();
      pressed(els.play);
      toggle();
      return;
    }
    var key = { n: 1, N: 1, p: -1, P: -1 }[e.key];
    if (key) { e.preventDefault(); stepTo(key); return; }
    if (e.key === 'm' || e.key === 'M') { e.preventDefault(); mute(); return; }
    if (e.key === '?' && !els.more.hidden) { e.preventDefault(); openMenu('more', els.more); return; }
    var step = { ArrowLeft: -BACK_S, ArrowRight: FWD_S }[e.key];
    if (e.target === els.seek) {
      if (step === undefined) step = { ArrowDown: -BACK_S, ArrowUp: BACK_S, PageDown: -60, PageUp: 60, Home: -Infinity, End: Infinity }[e.key];
    }
    if (step === undefined) return;
    e.preventDefault();
    skip(step);
  });

  mini.addEventListener('click', function (e) {
    function hit(sel) { return e.target.closest(sel); }
    if (hit('[data-mini-play]')) toggle();
    else if (hit('[data-mini-back]')) skip(-BACK_S);
    else if (hit('[data-mini-fwd]')) skip(FWD_S);
    else if (hit('[data-mini-next]')) stepTo(1);
    else if (hit('[data-mini-up]') && tv) open(tv);
    else if (hit('[data-dismiss]')) dismiss();
    else if (hit('[data-other]')) nextTv();
    else if (hit('[data-open]') && tv) open(tv);
  });
  // Over a title's page, which takes the focus back from what is no part of it.
  mini.addEventListener('focusin', function (e) { e.stopPropagation(); });
  /* The other TVs with something playing, from the one after this round to it. */
  function elsewhere() {
    var at = others.map(function (t) { return t.id; }).indexOf(tv && tv.id);
    return others.slice(at + 1).concat(others.slice(0, Math.max(0, at)));
  }
  function nextTv() {
    var next = elsewhere()[0];
    if (!next) return;
    tv = null;
    heardAt = 0;
    wants = {};
    line = [];
    hear(next, now());
    render();
    tick();
  }

  /* ── Back ── */

  /* The remote, and a menu in it, are each an entry of the history, so that Back closes them. Each is
     a copy of the entry the remote was opened on, whose mark (base) it carries: a step between those
     changes nothing of the page, which does not hear of it. */
  function mine() { return (global.history.state || {}).mmTv || null; }
  function level() { var t = mine(); return t ? t.level : 0; }
  var at = level();
  var base = mine() && mine().base;
  var moving = null; // a step of this page's own, not made yet
  var after = []; // what waits for it

  function write(how, tvMark) {
    global.history[how](Object.assign({}, global.history.state, { mmTv: tvMark }), '');
  }

  /* Brings the history into line with what is open. */
  function follow() {
    if (moving) return;
    var to = isOpen ? (menuOpen ? 2 : 1) : 0;
    if (level() === to) return;
    if (level() > to) {
      moving = setTimeout(arrived, STEP_MS); // a step the browser never makes
      global.history.go(to - level());
      return;
    }
    if (!level()) {
      base = Math.random().toString(36).slice(2, 10);
      write('replaceState', { level: 0, base: base });
    }
    while (level() < to) write('pushState', { level: level() + 1, base: base, id: tv.id });
    at = level();
  }

  function arrived() {
    clearTimeout(moving);
    moving = null;
    at = level();
    follow();
    if (!moving) after.splice(0).forEach(function (fn) { fn(); });
  }
  function settled(fn) {
    if (moving) after.push(fn);
    else fn();
  }

  global.addEventListener('popstate', function (e) {
    // A question open over the remote goes with the step back: no yes can come of it after.
    // With the remote shut it is the page's own, such as whether to discard what Back would lose.
    if (isOpen && global.UIFeedback && global.UIFeedback.dismissConfirm) global.UIFeedback.dismissConfirm();
    var was = at;
    var t = mine();
    at = level();
    if (t && t.base === base && (was || at)) e.stopImmediatePropagation();
    base = t && t.base;
    if (moving) { arrived(); return; }
    if (at < 2) closeMenu();
    if (!at) close();
    else if (!isOpen) reopen();
    else follow();
  });

  /* Forward leads to the remote: open where its TV still plays, else no longer there. */
  function reopen() {
    var id = mine().id;
    getOne(id).then(function (heard) {
      if (!level() || isOpen) return;
      if (heard.play) open(heard);
    }, function () {}).then(function () {
      follow();
      if (!isOpen) tick();
    });
  }

  /* ── the card growing out of the bar, and back into it ── */

  /* The card is laid out where it ends, and drawn from where it starts. Its glass is one surface that
     grows out of the bar's box into its own: a layer with nothing in it, so its place, size and
     corners are what move, and its edge, blur and shadow stay true all the way, where a stretch would
     squash them. The bar's picture, title and line travel to the card's by transform, the bar's title
     beside the card's as one fades into the other; the rest comes in row after row from the foot up,
     the transport first, where the thumb is, and usable as the glass gets there. Each part moves over a stretch of the whole: opening (`span`), from how it looks
     at the bar (`shut`) to how it is drawn; closing (`back`), the other way and quicker, where what
     came in last goes first. A move turned round starts from where it is. */
  var GROW_MS = 560;
  var SHRINK_MS = 340;
  var FADE_MS = 150;
  var ROW_AT = 0.12; // of the opening, when the first row of the rest comes in
  var ROW_STEP = 0.05;
  var ROW_FOR = 0.28;
  var SIDE_ROW_AT = 0.3;
  var ART_IN = [0.3, 0.55]; // of the opening, when the picture and its title show, after the rows under them
  var HOME_AT = 0.75; // of the closing, when what travels is home: the bar comes back over the last of it
  var PULL_PX = 110; // a sheet pulled down this far closes as it is let go
  var FLICK_PX_MS = 0.5; // and so does one flicked down faster than this
  var LIFT_PX = 24; // a bar drawn up this far opens
  var SETTLE_MS = 200; // that a press on the card must begin after it opens to act, as the transport comes
  var DOUBLE_MS = 600; // within which the second click of a double tap on the bar still lands on the card
  var LEAN_MS = 440;
  var UNLEAN_MS = 260;
  var moves = [];
  var moveId = 0;
  var spring = null;

  function calm() { return global.matchMedia('(prefers-reduced-motion: reduce)').matches; }
  function box(el) {
    var r = el && el.getBoundingClientRect();
    return r && r.width && r.height ? r : null;
  }
  /* The bar where it can be seen, which the card grows out of. */
  function barBox() { return hasBar && !mini.hidden && !miniLeaving ? box(mini) : null; }
  function curve(name) { return global.getComputedStyle(root).getPropertyValue(name).trim(); }
  function springCurve() {
    if (spring === null) {
      var s = curve('--rem-spring');
      spring = s && global.CSS && global.CSS.supports && global.CSS.supports('transition-timing-function', s) ? s : curve('--ease-push') || 'ease-out';
    }
    return spring;
  }
  /* The transform that draws box *to* in the place of box *from*: stretched, or (`even`, a scale
     of words, as their sizes are) the same both ways, its line on the same middle. */
  function fit(from, to, even) {
    if (even) {
      var dy = from.top + from.height / 2 - to.top - to.height * even / 2;
      return 'translate(' + (from.left - to.left) + 'px, ' + dy + 'px) scale(' + even + ', ' + even + ')';
    }
    return 'translate(' + (from.left - to.left) + 'px, ' + (from.top - to.top) + 'px) scale(' + from.width / to.width + ', ' + from.height / to.height + ')';
  }
  /* How wide the words of *el* are drawn: as long as they run, up to its own width. */
  function shownWidth(el) {
    var range = document.createRange && document.createRange();
    if (!range) return box(el).width;
    range.selectNodeContents(el);
    var run = 0;
    Array.prototype.forEach.call(range.getClientRects(), function (r) { run = Math.max(run, r.right - box(el).left); });
    return Math.min(run || box(el).width, box(el).width);
  }
  /* How much larger the words of *to* are than those of *from*. */
  function wordsOf(from, to) {
    var a = parseFloat(global.getComputedStyle(from).fontSize);
    var b = parseFloat(global.getComputedStyle(to).fontSize);
    return a && b ? a / b : box(from).height / box(to).height;
  }
  function corners(el) { return global.getComputedStyle(el).borderRadius || ''; }

  function tracksFrom(bar, dropBy) {
    // With less motion it only fades, part by part: glass under a fading parent would blur nothing.
    if (calm()) {
      return [els.veil, els.glass, els.top, els.hero, els.mid, els.seekRow, els.ctl, els.sess].map(function (el) { return { el: el, k: 'opacity', shut: '0', open: '1', span: [0, 1] }; });
    }
    // Closing, the page clears as evenly as the card goes, not all in its first frames.
    var veil = { el: els.veil, k: 'opacity', shut: '0', open: '1', span: [0, 0.5], back: [0, 0.9], backEase: 'cubic-bezier(.45, 0, .55, 1)' };
    var sheet = box(els.sheet);
    if (dropBy !== undefined && sheet) {
      // Let go of, the sheet goes on down from where the finger left it, and the bar comes back.
      return [
        { el: els.sheet, k: 'transform', shut: 'translateY(' + Math.ceil(global.innerHeight - sheet.top + dropBy) + 'px)', open: 'translateY(' + dropBy + 'px)', span: [0, 1] },
        veil, { el: mini, k: 'opacity', shut: '1', open: '0', span: [0, 0.6] },
      ];
    }
    if (!bar || !sheet) {
      // The sheet rises; its parts fade each on its own, as glass under a fading parent blurs nothing.
      return [veil, { el: els.sheet, k: 'transform', shut: 'translateY(48px)', open: 'none', span: [0, 1], spring: true }]
        .concat([els.glass, els.top, els.hero, els.mid, els.seekRow, els.ctl, els.sess].map(function (el) { return { el: el, k: 'opacity', shut: '0', open: '1', span: [0, 0.5] }; }));
    }
    // The glass stands on the bar, as the bar, and takes its place before the bar goes. Closing, the
    // bar is back under it before it goes, once all is within a few pixels of home: the card's
    // picture and line are left on the bar's, which they are, until the card is hidden.
    var t = [veil];
    var onBar = { top: bar.top - sheet.top, left: bar.left - sheet.left, width: bar.width, height: bar.height };
    var whole = { top: 0, left: 0, width: sheet.width, height: sheet.height };
    Object.keys(onBar).forEach(function (k) {
      t.push({ el: els.glass, k: k, shut: onBar[k] + 'px', open: whole[k] + 'px', span: [0, 1], spring: true });
    });
    if (corners(mini) && corners(els.glass)) t.push({ el: els.glass, k: 'borderRadius', shut: corners(mini), open: corners(els.glass), span: [0, 1], spring: true });
    t.push({ el: els.glass, k: 'opacity', shut: '0', open: '1', span: [0, 0.1], back: [0.72, 0.92] });
    t.push({ el: mini, k: 'opacity', shut: '1', open: '0', span: [0.1, 0.2], back: [0.6, 0.8] });
    function travel(from, to, even) {
      var a = box(from);
      var b = box(to);
      if (a && b) t.push({ el: to, k: 'transform', shut: fit(a, b, even && wordsOf(from, to)), open: 'none', span: [0, 1], spring: true });
      return a && b;
    }
    var shared = [];
    var art = box(els.art);
    var pic = box(m('.tv-mini__pic'));
    if (travel(m('.tv-mini__pic'), els.art)) {
      shared.push(els.art);
      // Its corners stay the size they are drawn as it is stretched, from the bar's to its own.
      var r = parseFloat(corners(m('.tv-mini__pic')));
      if (r && corners(els.art)) {
        t.push({ el: els.art, k: 'borderRadius', shut: r * art.width / pic.width + 'px / ' + r * art.height / pic.height + 'px', open: corners(els.art), span: [0, 1], spring: true });
      }
      t.push({ el: $('.tv-rem__shade'), k: 'opacity', shut: '0', open: '1', span: [0.15, 0.55], back: [0, 0.4] });
      // It shows once the rows under it are in, so that on its way it is never drawn over them.
      t.push({ el: els.art, k: 'opacity', shut: '0', open: '1', span: ART_IN, back: [0.6, 0.9] });
      // What stands on the picture rides on it, as if drawn on it, and comes in as it lands.
      [els.subtitle].forEach(function (el) {
        var at = box(el);
        if (!at) return;
        t.push({ el: el, k: 'transform', shut: fit(pic, art), open: 'none', span: [0, 1], spring: true, origin: (art.left - at.left) + 'px ' + (art.top - at.top) + 'px' });
        t.push({ el: el, k: 'opacity', shut: '0', open: '1', span: [0.3, 0.6], back: [0, 0.08] });
        shared.push(el);
      });
    }
    // A title that would run past the bar's at the bar's size comes and goes on the card instead.
    var barTitle = m('[data-mini-title]');
    var words = box(barTitle);
    var fits = words && box(els.title) && shownWidth(els.title) * wordsOf(barTitle, els.title) <= words.width + 8;
    // A phone on its side lays the card out beside the bar, not over it: what would travel there
    // would cross the window outside the glass, so it comes in with the rows.
    var side = global.matchMedia('(max-height: 520px)').matches;
    if (!side && fits && travel(barTitle, els.title, true)) {
      shared.push(els.title);
      // The bar's words go along with the card's, so that one fades into the other in one place.
      t.push({ el: barTitle, k: 'transform', shut: 'none', open: fit(box(els.title), words, wordsOf(els.title, barTitle)), span: [0, 1], spring: true });
      t.push({ el: els.title, k: 'opacity', shut: '0', open: '1', span: [0, 0.12], back: [0.7, 0.85] });
    }
    var track = els.seek.querySelector('.player-seek-track');
    if (!side && travel(m('.tv-mini__bar'), track)) {
      shared.push(track, els.thumb);
      t.push({ el: els.thumb, k: 'opacity', shut: '0', open: '1', span: [0.45, 0.75], back: [0, 0.08] });
    }
    // The rest is not stretched: it comes in on the glass row by row, rising a little, and goes at once.
    [MM.dom.qa('.tv-rem__tp > *', root).concat(els.card), [els.chapters, els.quality, $('.player-av-btn')], [els.vol],
      [els.sess, $('.tv-rem__keys')], [$('.tv-rem__skip-slot')], [$('.tv-rem__times'), track, els.thumb], [els.mid], MM.dom.qa('.tv-rem__head > *, .tv-rem__grab', root),
      [els.art, els.subtitle, els.title]].filter(function (row) {
      return row.some(function (el) { return el && !el.hidden && shared.indexOf(el) === -1; });
    }).forEach(function (row, i) {
      // On its side the glass grows across the window from the bar: the rows wait for it to be there.
      var at = (side ? SIDE_ROW_AT : ROW_AT) + i * ROW_STEP;
      var span = [at, at + ROW_FOR];
      row.forEach(function (el) {
        if (!el || el.hidden || shared.indexOf(el) !== -1) return;
        // A control out of reach is drawn faint: it comes in to that, not to full and then back.
        t.push({ el: el, k: 'opacity', shut: '0', open: global.getComputedStyle(el).opacity || '1', span: span, back: [0, 0.08] });
        if (el !== track) t.push({ el: el, k: 'transform', shut: 'translateY(12px)', open: 'none', span: span, back: [0, 0.08], spring: true });
      });
    });
    return t;
  }

  function stopMoves() {
    moves.splice(0).forEach(function (a) {
      a.onfinish = null;
      a.cancel();
      if (a.effect && a.effect.target) a.effect.target.style.transformOrigin = '';
    });
  }
  /* Opens (*opening*) or closes the card, then calls *done*. */
  function move(opening, done, opts) {
    opts = opts || {};
    var id = ++moveId;
    // Without animations the card still takes the time a move would.
    if (typeof root.animate !== 'function') { setTimeout(function () { if (id === moveId) done(); }, opening ? 0 : SHRINK_MS); return; }
    // Where a move is turned round, each part starts from where it is now; what it moves to is
    // measured once the move is stopped, as the parts are laid out and not as they are drawn.
    var now = moves.map(function (a) { return { el: a.track.el, k: a.track.k, at: global.getComputedStyle(a.track.el)[a.track.k] }; });
    stopMoves();
    var tracks = tracksFrom(opts.bar, opts.dropBy);
    // The bar's title leaves its box as it goes with the card's; its line is drawn by the card's.
    mini.classList.toggle('is-morphing', !!opts.bar && opts.dropBy === undefined && !calm());
    var whole = calm() ? FADE_MS : opening ? GROW_MS : SHRINK_MS;
    var smooth = curve('--ease-out') || 'ease-out';
    var left = tracks.length;
    tracks.forEach(function (tr) {
      var span = opening ? tr.span : tr.back || (tr.spring ? [0, HOME_AT] : [1 - tr.span[1], 1 - tr.span[0]]);
      var a = {};
      var b = {};
      var was = now.filter(function (x) { return x.el === tr.el && x.k === tr.k; })[0];
      a[tr.k] = was && was.at ? was.at : opening ? tr.shut : tr.open;
      b[tr.k] = opening ? tr.open : tr.shut;
      if (tr.origin) tr.el.style.transformOrigin = tr.origin;
      var anim = tr.el.animate([a, b], {
        duration: whole * (span[1] - span[0]),
        delay: whole * span[0],
        easing: tr.spring ? (opening ? springCurve() : curve('--ease-push') || 'ease-out') : !opening && tr.backEase || smooth,
        fill: 'both',
      });
      anim.track = tr;
      anim.onfinish = function () { if (--left === 0) finish(); };
      moves.push(anim);
    });
    function finish() {
      mini.classList.remove('is-morphing');
      done();
      stopMoves();
    }
  }

  /* A sheet pulled down by a finger anywhere but on a control closes as it is let go far enough
     down, or flicked; else it springs back. Where it is taller than the screen and scrolls, it is
     pulled by its picture alone. */
  var pull = null;
  function pulled(by) {
    pull.by = by;
    // Pulled up, it gives a little, as a rubber band.
    var give = by < 0 ? -12 * (1 - 1 / (1 - by / 40)) : by;
    els.sheet.style.transform = 'translateY(' + Math.round(give) + 'px)';
    els.veil.style.opacity = String(Math.max(0, Math.min(1, 1 - by / (els.sheet.offsetHeight || 1))));
  }
  function letGoOf(e) {
    if (!pull || e.pointerId !== pull.id) return;
    var by = pull.by;
    var fast = by > 30 && by / Math.max(1, e.timeStamp - pull.t) > FLICK_PX_MS;
    pull = null;
    els.sheet.style.transform = '';
    els.veil.style.opacity = '';
    if (!isOpen) return;
    if (e.type === 'pointerup' && (by > PULL_PX || fast)) { close({ dropBy: Math.max(0, by) }); return; }
    if (by && els.sheet.animate) {
      els.sheet.animate([{ transform: 'translateY(' + Math.max(0, by) + 'px)' }, { transform: 'none' }], { duration: SHRINK_MS, easing: springCurve() });
    }
  }
  els.sheet.addEventListener('pointerdown', function (e) {
    if (!isOpen || e.pointerType !== 'touch' || moves.length || !e.target.closest) return;
    if (e.target.closest('button, input, [data-seek], .player-av')) return;
    if (root.scrollHeight > root.clientHeight + 1 && !els.hero.contains(e.target)) return;
    pull = { id: e.pointerId, y: e.clientY, t: e.timeStamp, by: 0 };
    // A pointer the browser no longer has (lifted already) cannot be held: the pull goes on without.
    try { els.sheet.setPointerCapture(e.pointerId); } catch (err) { /* not held */ }
  });
  els.sheet.addEventListener('pointermove', function (e) { if (pull && e.pointerId === pull.id) pulled(e.clientY - pull.y); });
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(function (type) { els.sheet.addEventListener(type, letGoOf); });

  /* A finger drawn up the bar opens it. */
  var lift = null;
  mini.addEventListener('pointerdown', function (e) {
    lift = e.pointerType === 'touch' && !(e.target.closest && e.target.closest('.player-btn')) ? { id: e.pointerId, y: e.clientY } : null;
  });
  mini.addEventListener('pointermove', function (e) {
    if (!lift || e.pointerId !== lift.id || lift.y - e.clientY < LIFT_PX) return;
    lift = null;
    if (tv && !isOpen) open(tv);
  });
  ['pointerup', 'pointercancel'].forEach(function (type) { mini.addEventListener(type, function () { lift = null; }); });

  /* ── the bar leaning towards the card ── */

  /* Under the mouse the bar swells towards the card it opens into, as if pushing to open, then holds
     back; it goes back as the mouse goes, each from wherever it is. Its glass is stretched up and
     out from its foot, which rounds its corners on the way, and what is on it is drawn back to its
     own size (_tv_remote.css holds how far, and the curve). A finger, and less motion, get none
     of it. Opened, the bar is held as it was, so the card grows from where it is seen, and leans
     again as it closes under a mouse still on it. */
  var mouse = global.matchMedia('(hover: hover) and (pointer: fine)');
  var leans = [];
  var lastMouse = null;
  function leanParts() { return [mini].concat(MM.dom.qa('.tv-mini__pic, .tv-mini__t, .tv-mini > .player-btn', mini)); }
  function leanTo(on) {
    if (typeof mini.animate !== 'function' || isOpen || mini.style.transform) return;
    if (on ? !mouse.matches || calm() || mini.classList.contains('is-leaving') : !leans.length) return;
    var drawn = global.getComputedStyle(mini);
    var bend = drawn.getPropertyValue('--mini-lean-curve').trim();
    var to = { bar: drawn.getPropertyValue('--mini-lean').trim(), part: drawn.getPropertyValue('--mini-lean-part').trim() };
    var parts = leanParts();
    var from = parts.map(function (el) { return global.getComputedStyle(el).transform; });
    unlean();
    leans = parts.map(function (el, i) {
      return el.animate([{ transform: from[i] }, { transform: on ? (el === mini ? to.bar : to.part) : 'none' }], {
        duration: on ? LEAN_MS : UNLEAN_MS,
        easing: on && bend && global.CSS && global.CSS.supports && global.CSS.supports('transition-timing-function', bend) ? bend : 'ease-out',
        fill: 'forwards',
      });
    });
    var mine = leans;
    if (!on) mine[0].onfinish = function () { if (leans === mine) unlean(); };
  }
  function unlean() {
    leans.splice(0).forEach(function (a) { a.cancel(); });
  }
  function holdBar(on) {
    var parts = leanParts();
    if (on) {
      var at = global.getComputedStyle ? parts.map(function (el) { return global.getComputedStyle(el).transform; }) : [];
      unlean();
      parts.forEach(function (el, i) {
        if (!at[i] || at[i] === 'none') return;
        el.style.transition = 'none';
        el.style.transform = at[i];
      });
      return;
    }
    // It eases back from there, on its own transition, or leans again where the mouse still is.
    parts.forEach(function (el) {
      el.style.transition = '';
      el.style.transform = '';
    });
    var over = lastMouse && document.elementFromPoint && document.elementFromPoint(lastMouse.x, lastMouse.y);
    if (over && over.closest && over.closest('[data-open]') === m('[data-open]')) leanTo(true);
  }
  m('[data-open]').addEventListener('pointerenter', function (e) { if (e.pointerType === 'mouse') leanTo(true); });
  m('[data-open]').addEventListener('pointerleave', function (e) { if (e.pointerType === 'mouse') leanTo(false); });
  document.addEventListener('pointermove', function (e) {
    if (e.pointerType === 'mouse') lastMouse = { x: e.clientX, y: e.clientY };
  }, { passive: true });

  /* ── opening and closing ── */

  var exit = null; // the card on its way out
  var openedAt = -Infinity;
  var openBar = null; // where the bar stood as the card opened
  var pressedAt = -Infinity; // when the last press on the remote began
  function open(which) {
    var id = typeof which === 'object' ? which.id : which;
    if (!tv || tv.id !== id) {
      wants = {};
      line = [];
      gone = null;
      heardAt = 0;
      tv = null;
    }
    if (typeof which === 'object' && which !== tv) {
      hear(which, now());
    } else if (!tv) {
      getOne(id).then(open, refuseOpen);
      return;
    }
    if (!play() && !gone) { sayGone('Nothing is playing on ' + name() + ' now.'); return; }
    ended = false;
    var opening = !isOpen;
    // Measured before this draws the bar: one that was not in sight has nothing to grow out of.
    var bar = opening && barBox();
    if (opening) {
      holdBar(true);
      isOpen = true;
      openedAt = now();
      MM.dom.placed(root);
      openBar = bar || null;
      root.classList.add('is-growing');
      follow();
      exit = null;
      sayHeld();
      root.classList.remove('is-leaving');
      root.inert = false;
      showRemote(true);
      root.scrollTop = 0;
      letGo = MM.dom.holdPage();
      document.documentElement.classList.add('has-tv-remote');
      global.ModalA11y.onOpened('tv-remote'); // before a card takes the focus, so that it goes back where it was
      sayOf = '';
      if (!hinted) {
        hinted = hintNow = true;
        try { global.localStorage.setItem(HINTED, '1'); } catch (e) { /* said again next time */ }
        setTimeout(function () { hintNow = false; render(); }, HINT_MS);
      }
    }
    render();
    if (opening) move(true, function () { root.classList.remove('is-growing'); }, { bar: bar });
    if (play()) tick();
  }
  function refuseOpen(err) { global.UIFeedback.error(MM.api.messageOf(err, 'That TV can’t be reached now.')); }

  /* opts.dropBy: how far down a finger has pulled the sheet. */
  function close(opts) {
    if (!isOpen) return;
    opts = opts && typeof opts === 'object' ? opts : {};
    if (chooser) chooser.close(false);
    isOpen = false;
    if (MM.playOn && MM.playOn.isOpen()) MM.playOn.close();
    closeMenu();
    endCard(); // the card goes with the remote, not after it
    follow();
    endDrag(false);
    cardKey = null;
    asks = false;
    leave(els.card);
    els.ctl.classList.remove('has-panel');
    closeWith(true);
    hintNow = false;
    reach();
    document.documentElement.classList.remove('has-tv-remote');
    letGo();
    render();
    var bar = barBox();
    root.classList.remove('is-growing');
    root.classList.add('is-leaving');
    global.ModalA11y.onClosed('tv-remote');
    root.inert = true;
    // A button clicked in Safari takes no focus, so there was none to give back.
    if ((document.activeElement === document.body || root.contains(document.activeElement)) && !mini.hidden && !miniLeaving) m('[data-open]').focus({ preventScroll: true });
    exit = true;
    move(false, function () { exit = null; showRemote(false); holdBar(false); sayHeld(); }, { bar: bar, dropBy: opts.dropBy });
    schedule();
  }
  global.ModalA11y.register('tv-remote', close);

  document.addEventListener('visibilitychange', function () {
    if (isHidden()) schedule();
    else tick();
  });
  global.addEventListener('pageshow', function (e) { if (e.persisted) tick(); });
  global.addEventListener('online', function () { if (play()) tick(); });

  function drop(id) {
    others = others.filter(function (t) { return String(t.id) !== String(id); });
    if (!tv || String(tv.id) !== String(id)) return;
    tv = null;
    gone = null;
    wants = {};
    line = [];
    close();
    render();
    tick();
  }

  MM.tvRemote = { open: open, drop: drop, plays: plays, listed: listed };
  // What else a page loaded on the remote's entry stands on opens first: it goes back to that.
  follow();
  tick();
})(window);
