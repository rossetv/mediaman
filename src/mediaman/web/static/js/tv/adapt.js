/**
 * Decides, from what the player sees, when an automatic TV stream should drop to a lower quality
 * and when it may climb back. It holds no timers and touches nothing but the wait before a climb,
 * which this TV keeps in its storage: tv.js feeds it and acts on what it answers.
 *
 * TV.adapt.start(adapt, now)   the play's `adapt` payload (null: stay silent); the same `run` as
 *                              before keeps the trial
 * TV.adapt.restarted(now)      the stream (re)started or the viewer sought
 * TV.adapt.tick({now, played_s, media_s, ahead_s, stalled_ms, seeking, paused, left_s})
 *                              null, or one {what: 'down'|'up'|'proven', to, kbps}; after a
 *                              'down' or 'up' the stream restarts and start() is called again
 * TV.adapt.speed(kbps)         hls.js's bandwidth estimate; without one, the download is measured
 *                              from how fast the media held (media_s + ahead_s) grows
 * TV.adapt.accepted(what)      the server took a 'down' or 'up': only now does a fall from a climb
 *                              on trial set the wait before the next climb longer
 * TV.adapt.refused(what, now, final)
 *                              the server did not take it: the next stall may ask again after a
 *                              back-off, unless the play does not adapt at all (final)
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var WAIT_KEY = 'mediaman.tv.upAfter';
  var FIRST_UP_S = 300;      // played, clean, before a climb
  var MAX_UP_S = 3600;
  var SPEED_AHEAD_S = 2;     // less buffered than this when it stalls: the connection, not the decoder
  var LONG_STALL_MS = 6000;
  var PAIR_S = 60;           // two speed stalls this close, played, step down
  var PROVEN_S = 120;        // a climb this long without a stall is no longer on trial...
  var KEPT_S = 600;          // ...and this long without a step down sets the wait back
  var MAX_AHEAD_S = 120;     // more buffered than this is a player reporting the whole file
  var MIN_LEFT_S = 120;
  var DOWN_FIT = 0.8;
  var UP_FIT = 1.5;
  var RATE_MS = 15000;       // the download rate is measured over about this much wall time...
  var MIN_RATE_MS = 6000;    // ...and not over less
  var LAG_MS = 30000;        // freezes too short to be stalls, adding up to LAG_S behind the wall
  var LAG_S = 3;             // clock within this long, count as one speed stall
  var BACK_MS = 10000;       // a step the server did not take is asked for again after this long...
  var MAX_BACK_MS = 120000;  // ...doubling with each no, to this

  var cfg = null, run = null, step = null, upAfter = FIRST_UP_S, trial = null, climbed = null;
  var kept = false, viaHls = false, aheadKnown = true;
  var cleanFrom = 0, stalls = [], inStall = false, startup = true, decided = false;
  var hls = null, held = [], lag = [];
  var clock = 0, retryAt = 0, refusals = 0, doubleOnAccept = false;

  function savedWait() {
    var s;
    try { s = parseInt(window.localStorage.getItem(WAIT_KEY), 10); } catch (e) { s = NaN; }
    return s >= FIRST_UP_S ? Math.min(MAX_UP_S, s) : FIRST_UP_S;
  }

  function saveWait(s) {
    upAfter = s;
    try {
      window.localStorage.setItem(WAIT_KEY, String(s));
    } catch (e) {
      // An old wait that cannot be overwritten would be read again on every play.
      try { window.localStorage.removeItem(WAIT_KEY); } catch (e2) { /* this play only */ }
    }
  }

  function begin() {
    cleanFrom = 0;
    stalls = [];
    inStall = false;
    startup = true;
    decided = false;
    hls = null;
    held = [];
    lag = [];
  }

  function index(id) {
    for (var i = 0; i < cfg.ladder.length; i += 1) if (cfg.ladder[i].id === id) return i;
    return -1;
  }

  function stepKbps(id) {
    if (id === 'original') return cfg.file_kbps || null;
    var i = index(id);
    return i < 0 ? null : cfg.ladder[i].kbps;
  }

  /* Media downloaded per second of wall time over the last RATE_MS: what is held grows as it
   * lands, and as it plays out with nothing held, so a link that stops reads 0. */
  function rate(now) {
    if (held.length < 2 || now - held[0].at < MIN_RATE_MS) return null;
    var last = held[held.length - 1];
    var r = (last.d - held[0].d) / ((now - held[0].at) / 1000);
    return r >= 0 ? r : null;
  }

  /* kbps, or null when there is no estimate. 0 is a link that brings nothing. */
  function downEstimate(now) {
    if (hls > 0) return Math.round(hls);
    var k = stepKbps(step), r = rate(now);
    return r !== null && k ? Math.round(r * k) : null;
  }

  function lowerThan(id) {
    return id === 'original' ? 0 : index(id) + 1;
  }

  /* The step to fall to, or null at the lowest. */
  function downTarget(measured) {
    var from = lowerThan(step), ladder = cfg.ladder;
    if (from < 0 || from >= ladder.length) return null;
    if (measured === null) return ladder[from].id;
    for (var i = from; i < ladder.length; i += 1) {
      if (ladder[i].kbps <= measured * DOWN_FIT) return ladder[i].id;
    }
    return ladder[ladder.length - 1].id;
  }

  /* The step above, if a climb to it is allowed at all. */
  function upTarget() {
    if (step === 'original') return null;
    var i = index(step);
    if (i < 0) return null;
    if (i > 0) return cfg.ladder[i - 1].id;
    return cfg.from === 'original' && cfg.original_ok && cfg.file_kbps ? 'original' : null;
  }

  /* Only a step restarts the stream and so blocks further decisions until start(). */
  function decide(what, to, measured) {
    if (what !== 'proven') {
      if (clock < retryAt) return null;
      decided = true;
    }
    return { what: what, to: to, kbps: measured };
  }

  /* A stall or a run of freezes the connection caused: back down at once from a climb on trial,
   * otherwise down once it is more than a hiccup. */
  function speedStall(t, measured) {
    if (trial) {
      var back = decide('down', trial.from, measured);
      if (back) doubleOnAccept = true;
      return back;
    }
    if (inStall !== 'speed') {
      inStall = 'speed';
      stalls.push(t.played_s);
      cleanFrom = t.played_s;
    }
    var recent = 0;
    for (var i = 0; i < stalls.length; i += 1) if (t.played_s - stalls[i] <= PAIR_S) recent += 1;
    if (recent < 2 && t.stalled_ms < LONG_STALL_MS) return null;
    var to = downTarget(measured);
    if (!to) return null;
    var down = decide('down', to, measured);
    if (down && kept) doubleOnAccept = true;
    return down;
  }

  /* Whether short freezes, none long enough to be a stall, have put the picture LAG_S behind the
   * wall clock within LAG_MS of playing. */
  function stuttered(t) {
    lag.push({ at: t.now, m: t.media_s });
    while (lag.length > 1 && t.now - lag[0].at > LAG_MS) lag.shift();
    var behind = (t.now - lag[0].at) / 1000 - (t.media_s - lag[0].m);
    if (!(behind >= LAG_S)) return false;
    lag = [];
    return true;
  }

  TV.adapt = {
    start: function (adapt, now) {
      var same = adapt && cfg && adapt.run === run;
      if (!same) {
        trial = climbed = null;
        doubleOnAccept = false;
        upAfter = adapt ? savedWait() : FIRST_UP_S;
      }
      retryAt = refusals = 0;
      cfg = adapt || null;
      run = adapt ? adapt.run : null;
      if (!adapt) return;
      step = adapt.step;
      kept = false;
      viaHls = false;
      if (same && climbed && climbed.to === step) trial = { from: climbed.from, since: 0 };
      else trial = null;
      climbed = null;
      begin();
    },

    restarted: function (now) {
      startup = true;
      inStall = false;
      held = [];
      lag = [];
    },

    speed: function (kbps) {
      viaHls = true;
      hls = kbps > 0 ? kbps : null;
    },

    accepted: function (what) {
      refusals = retryAt = 0;
      if (what === 'down' && doubleOnAccept) saveWait(Math.min(MAX_UP_S, upAfter * 2));
      doubleOnAccept = false;
    },

    refused: function (what, now, final) {
      doubleOnAccept = false;
      if (what !== 'down' && what !== 'up') return;
      climbed = null;
      if (final) return;
      decided = false;
      retryAt = now + Math.min(MAX_BACK_MS, BACK_MS * Math.pow(2, refusals));
      refusals += 1;
    },

    tick: function (t) {
      clock = t.now;
      if (!cfg || decided) return null;
      if (t.seeking) { inStall = false; held = []; lag = []; return null; }
      // Some built-in players report the whole film as buffered: then how much is ahead is unknown.
      // hls.js holds only what it fetched, so its buffer reaching the end is real.
      var whole = t.ahead_s > MAX_AHEAD_S || (!viaHls && t.left_s > 0 && t.ahead_s >= t.left_s);
      var ahead = whole ? null : t.ahead_s;
      var thin = ahead === null || ahead < SPEED_AHEAD_S;
      // Held media jumps when the buffer turns known or unknown: measure the rate afresh.
      if (whole === aheadKnown) { held = []; aheadKnown = !whole; }
      // What is held only ever grows; a smaller reading is the browser's buffer report, not media lost.
      var top = held.length ? held[held.length - 1].d : 0;
      held.push({ at: t.now, d: Math.max(top, t.media_s + (ahead || 0)) });
      while (held.length > 2 && t.now - held[1].at >= RATE_MS) held.shift();
      var stalledNow = t.stalled_ms > 0;
      if (!stalledNow) {
        inStall = false;
        startup = false;
      } else if (startup) {
        return null;
      }
      var measured = downEstimate(t.now);
      if (stalledNow) {
        lag = [];
        if (trial || inStall === 'speed' || (!inStall && thin)) {
          return speedStall(t, measured);
        }
        inStall = 'decode';
        return null;
      }
      if (t.paused) { lag = []; return null; }
      if (stuttered(t) && (trial || thin)) {
        var d = speedStall(t, measured);
        inStall = false;
        if (d) return d;
      }

      if (trial && t.played_s - trial.since >= PROVEN_S) {
        trial = null;
        kept = true;
        return decide('proven', step, measured);
      }
      if (kept && t.played_s >= KEPT_S) {
        kept = false;
        saveWait(FIRST_UP_S);
      }
      if (trial || t.left_s < MIN_LEFT_S || t.played_s - cleanFrom < upAfter) return null;
      var to = upTarget();
      if (!to || (hls > 0 && hls < stepKbps(to) * UP_FIT)) return null;
      var up = decide('up', to, hls > 0 ? Math.round(hls) : null);
      if (up) climbed = { from: step, to: to };
      return up;
    },
  };
})();
