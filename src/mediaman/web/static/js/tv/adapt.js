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
 * TV.adapt.buffer(ahead_s, now) a sample for the native-HLS estimate: the fill rate after a
 *                              restart decides a climb, the last seconds decide a step down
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
  var SLIDE_MS = 12000;      // the native step-down estimate looks at this much recent time
  var WINDOW_MS = 5000;      // ...and needs at least this long a span
  var FILL_MIN_MS = 2000;    // the fill rate needs this long since the restart
  var PLATEAU_MS = 3000;     // the buffer stopped growing when it grew < PLATEAU_GROWTH per s over this
  var PLATEAU_GROWTH = 0.2;
  var FULL_AHEAD_S = 5;      // this much buffered and not draining: the TV is keeping up

  var cfg = null, run = null, step = null, upAfter = FIRST_UP_S, trial = null, climbed = null;
  var cleanFrom = 0, stalls = [], inStall = false, startup = true, decided = false;
  var hls = null, fill = null, samples = [], played = 0, stalledNow = false;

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
    hls = fill = null;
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

  /* What decides a climb: a full buffer shows no spare speed, so on native HLS it is the fill
   * rate seen after the last restart. */
  function climbEstimate() {
    if (hls > 0) return round(hls);
    var k = stepKbps(step);
    return fill && fill.rate > 0 && k ? round(fill.rate * k) : null;
  }

  /* What picks the step to fall to: the recent download rate on native HLS, never below the
   * playing step while the buffer is full and not draining. */
  function downEstimate() {
    if (hls > 0) return round(hls);
    var k = stepKbps(step), n = samples.length;
    if (!k || n < 2) return null;
    var a = samples[0], b = samples[n - 1], span = b.at - a.at;
    if (span < WINDOW_MS) return null;
    var rate = Math.max(0, (b.end - a.end) / (span / 1000)) * k;
    var keepingUp = b.ahead >= FULL_AHEAD_S && (b.ahead - a.ahead) / (span / 1000) >= -PLATEAU_GROWTH;
    return round(keepingUp ? Math.max(rate, k) : rate);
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
      fill = null;
      samples = [];
    },

    speed: function (kbps) {
      hls = kbps > 0 ? kbps : null;
    },

    buffer: function (ahead_s, now) {
      if (!cfg) return;
      var cur = { at: now, ahead: ahead_s, end: ahead_s + played };
      samples.push(cur);
      while (samples.length > 1 && now - samples[0].at > SLIDE_MS) samples.shift();
      if (!fill) { fill = { at: now, end: cur.end, rate: null, done: false }; return; }
      if (fill.done) return;
      var old = null;
      for (var i = samples.length - 1; i >= 0; i -= 1) {
        if (now - samples[i].at >= PLATEAU_MS) { old = samples[i]; break; }
      }
      var upto = cur;
      if (old && (ahead_s - old.ahead) / ((now - old.at) / 1000) < PLATEAU_GROWTH) {
        fill.done = true;
        if (old.at - fill.at >= FILL_MIN_MS) upto = old;
      }
      var wall = (upto.at - fill.at) / 1000;
      if (wall * 1000 >= FILL_MIN_MS) fill.rate = Math.max(0, (upto.end - fill.end) / wall);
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
