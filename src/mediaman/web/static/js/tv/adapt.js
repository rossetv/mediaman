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
 * TV.adapt.buffer(ahead_s, now) a sample for the native-HLS estimate: the fastest recent download
 *                              since a restart or speed stall decides a climb, the latest decides
 *                              a step down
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
  var KEEP_MS = 20000;       // native samples older than this are dropped
  var WINDOW_MS = 12000;     // the native rate looks at this much recent time...
  var MIN_SPAN_MS = 8000;    // ...and needs at least this long a span

  var cfg = null, run = null, step = null, upAfter = FIRST_UP_S, trial = null, climbed = null;
  var cleanFrom = 0, stalls = [], inStall = false, startup = true, decided = false;
  var hls = null, peak = null, rate = null, samples = [], played = 0, stalledNow = false;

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
    hls = peak = rate = null;
    samples = [];
    played = 0;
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

  /* What decides a climb: a full buffer shows no spare speed, so on native HLS it is the fastest
   * download seen since the stream last (re)started or stalled for speed, when the buffer fills
   * as fast as the link allows. */
  function climbEstimate() {
    if (hls > 0) return round(hls);
    var k = stepKbps(step);
    return peak > 0 && k ? round(peak * k) : null;
  }

  /* What picks the step to fall to: the download rate over the last seconds on native HLS. */
  function downEstimate() {
    if (hls > 0) return round(hls);
    var k = stepKbps(step);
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
      peak = rate = null;
      samples = [];
    },

    speed: function (kbps) {
      hls = kbps > 0 ? kbps : null;
    },

    buffer: function (ahead_s, now) {
      if (!cfg) return;
      samples.push({ at: now, ahead: ahead_s, end: ahead_s + played });
      while (samples.length > 1 && now - samples[0].at > KEEP_MS) samples.shift();
      rate = null;
      var old = null;
      for (var i = 0; i < samples.length; i += 1) {
        if (now - samples[i].at <= WINDOW_MS) { old = samples[i]; break; }
      }
      // Before the first segment lands there is nothing downloaded to measure.
      if (!old || old.ahead <= 0 || now - old.at < MIN_SPAN_MS) return;
      rate = Math.max(0, (samples[samples.length - 1].end - old.end) / ((now - old.at) / 1000));
      if (peak === null || rate > peak) peak = rate;
    },

    tick: function (t) {
      if (!cfg || decided) return null;
      played = t.played_s;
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
      var measured = downEstimate();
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
