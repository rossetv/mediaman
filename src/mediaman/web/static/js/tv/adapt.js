/**
 * Decides, from what the player sees, when an automatic TV stream should drop to a lower quality
 * and when it may climb back. It holds no timers and touches nothing: tv.js feeds it and acts on
 * what it answers.
 *
 * TV.adapt.start(adapt, now)   the play's `adapt` payload (null: stay silent); the same `run` as
 *                              before keeps the trial and the wait before a climb
 * TV.adapt.restarted(now)      the stream (re)started or the viewer sought
 * TV.adapt.tick({now, played_s, ahead_s, stalled_ms, seeking, left_s})
 *                              null, or one {what: 'down'|'up'|'proven', to, kbps}; after a
 *                              'down' or 'up' the stream restarts and start() is called again
 * TV.adapt.speed(kbps)         hls.js's bandwidth estimate
 * TV.adapt.buffer(ahead_s, now) the stream plays natively: tick() then measures the download from
 *                              when segments land, the fastest since a restart or speed stall
 *                              deciding a climb and the latest a step down
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var FIRST_UP_S = 300;      // played, clean, before the first climb
  var MAX_UP_S = 3600;
  var SPEED_AHEAD_S = 2;     // less buffered than this when it stalls: the connection, not the decoder
  var LONG_STALL_MS = 6000;
  var PAIR_S = 60;           // two speed stalls this close, played, step down
  var PROVEN_S = 120;
  var MIN_LEFT_S = 120;
  var DOWN_FIT = 0.8;
  var UP_FIT = 1.5;
  var KEEP_MS = 30000;       // native landings older than this are dropped, bar the last two
  var WINDOW_MS = 12000;     // a climb is measured over landings this close together...
  var MIN_SPAN_MS = 6000;    // ...and any rate over landings at least this far apart
  // Played time is counted on the wall clock and moves a part of a tick out of step with the
  // picture as it stops or starts, so a smaller rise of what is downloaded is no segment.
  var LAND_S = 0.75;

  var cfg = null, run = null, step = null, upAfter = FIRST_UP_S, trial = null, climbed = null;
  var cleanFrom = 0, stalls = [], inStall = false, startup = true, decided = false;
  var hls = null, peak = null, native = false, top = null, lands = [], stalledNow = false;

  function reset(c) {
    cfg = c;
    run = c ? c.run : null;
    step = c ? c.step : null;
    upAfter = FIRST_UP_S;
    trial = climbed = null;
  }

  function begin() {
    cleanFrom = 0;
    stalls = [];
    inStall = false;
    startup = true;
    decided = false;
    hls = peak = top = null;
    native = false;
    lands = [];
    stalledNow = false;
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

  function round(k) {
    return k > 0 ? Math.round(k) : null;
  }

  /* On native HLS, what is downloaded (played + ahead) only rises as each segment lands, so speed
   * is the media landed after one landing up to a later one, over the time between them. The
   * first look after a restart only sets where landings count from: media held then came before. */
  function sample(now, d) {
    if (top === null) { top = d; return; }
    if (d < top + LAND_S) return;
    lands.push({ at: now, d: d, got: d - top });
    top = d;
    while (lands.length > 2 && now - lands[1].at > KEEP_MS) lands.shift();
    var k = lands.length - 1;
    while (k > 0 && now - lands[k - 1].at <= WINDOW_MS) k -= 1;
    if (now - lands[k].at < MIN_SPAN_MS) return;
    var r = (d - lands[k].d) / ((now - lands[k].at) / 1000);
    if (peak === null || r > peak) peak = r;
  }

  /* The latest native rate: over the last landings at least a span apart, and no more than the
   * next segment landing this instant would give, so a link that stops shows before any slow
   * landing does. */
  function recentRate(now) {
    var n = lands.length - 1;
    if (n < 0) return null;
    var last = lands[n], k = n - 1;
    while (k >= 0 && last.at - lands[k].at < MIN_SPAN_MS) k -= 1;
    var from = k < 0 ? last : lands[k], got = last.d - from.d;
    if (now - from.at < MIN_SPAN_MS) return null;
    var open = (got + last.got) / ((now - from.at) / 1000);
    return k < 0 ? open : Math.min(open, got / ((last.at - from.at) / 1000));
  }

  /* What decides a climb: a full buffer shows no spare speed, so on native HLS it is the fastest
   * download seen since the stream last (re)started or stalled for speed, when the buffer fills
   * as fast as the link allows. */
  function climbEstimate() {
    if (hls > 0) return round(hls);
    var k = stepKbps(step);
    return peak > 0 && k ? round(peak * k) : null;
  }

  /* What picks the step to fall to: the latest download rate on native HLS. */
  function downEstimate(now) {
    if (hls > 0) return round(hls);
    var k = stepKbps(step), rate = recentRate(now);
    return rate !== null && k ? round(rate * k) : null;
  }

  function lowerThan(id) {
    return id === 'original' ? 0 : index(id) + 1;
  }

  /* The step to fall to, or null at the lowest. */
  function downTarget(measured) {
    var from = lowerThan(step), ladder = cfg.ladder;
    if (from < 0 || from >= ladder.length) return null;
    if (measured) {
      for (var i = from; i < ladder.length; i += 1) {
        if (ladder[i].kbps <= measured * DOWN_FIT) return ladder[i].id;
      }
      return ladder[ladder.length - 1].id;
    }
    return ladder[from].id;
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
    if (what !== 'proven') decided = true;
    return { what: what, to: to, kbps: measured };
  }

  function stallDecision(t, measured) {
    if (trial) {
      var back = trial.from;
      upAfter = Math.min(MAX_UP_S, upAfter * 2);
      return decide('down', back, measured);
    }
    var recent = 0;
    for (var i = 0; i < stalls.length; i += 1) if (t.played_s - stalls[i] <= PAIR_S) recent += 1;
    if (recent < 2 && t.stalled_ms < LONG_STALL_MS) return null;
    var to = downTarget(measured);
    return to ? decide('down', to, measured) : null;
  }

  TV.adapt = {
    start: function (adapt, now) {
      var same = adapt && cfg && adapt.run === run;
      if (!same) reset(adapt || null);
      if (!adapt) { cfg = null; run = null; return; }
      cfg = adapt;
      step = adapt.step;
      if (same && climbed && climbed.to === step) trial = { from: climbed.from, since: 0 };
      else trial = null;
      climbed = null;
      begin();
    },

    restarted: function (now) {
      startup = true;
      inStall = false;
      peak = top = null;
      lands = [];
    },

    speed: function (kbps) {
      hls = kbps > 0 ? kbps : null;
    },

    buffer: function () {
      native = true;
    },

    tick: function (t) {
      if (!cfg || decided) return null;
      if (native) sample(t.now, t.played_s + t.ahead_s);
      stalledNow = t.stalled_ms > 0;
      if (t.seeking) { inStall = false; return null; }
      if (!stalledNow) {
        inStall = false;
        startup = false;
      } else if (startup) {
        return null;
      } else if (!inStall && t.ahead_s < SPEED_AHEAD_S) {
        inStall = 'speed';
        stalls.push(t.played_s);
        peak = null;
        cleanFrom = t.played_s;
      } else if (!inStall) {
        inStall = 'decode';
      }
      var measured = downEstimate(t.now);
      if (inStall === 'speed') return stallDecision(t, measured);
      if (stalledNow || startup) return null;

      if (trial && t.played_s - trial.since >= PROVEN_S) {
        trial = null;
        return decide('proven', step, measured);
      }
      if (trial || t.left_s < MIN_LEFT_S || t.played_s - cleanFrom < upAfter) return null;
      var fast = climbEstimate(), to = upTarget();
      if (!fast || !to || fast < stepKbps(to) * UP_FIT) return null;
      climbed = { from: step, to: to };
      return decide('up', to, fast);
    },
  };
})();
