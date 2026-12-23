/* Reads a title's `now` for as long as something of it may change. MM.title.now.watch(url,
 * first, changed, arrived): *first* is the one the title's own answer came with, *changed* is
 * told of each one that differs and *arrived* once something of the title has landed, which
 * is when the whole title is worth reading again. It answers:
 *
 *   get()      the latest
 *   set(now)   takes the one a title read again came with, unless a press is out, and answers
 *              the one that holds
 *   press()    a press is being sent: nothing asked before it counts. Call what this returns
 *              once the press is answered, and it reads again, giving a downloader still
 *              starting its tries again.
 *   stop()     the title is closed
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var T = window.MM.title = window.MM.title || {};

  var MOVING = { downloading: true, almost_ready: true, queued: true, waiting_for_space: true };
  var SOON_MS = 2000;
  var MOVING_MS = 5000;
  var WAITING_MS = 30000;
  var MINUTE_MS = 60000;
  var STARTING_READS = 5;

  function brought(now) {
    return [now.item, now.copy].concat(now.seasons.map(function (s) { return s.part; })).filter(Boolean);
  }

  function looking(x) { return !!x.looking || (x.state === 'searching' && !x.told); }

  /* A copy that took the place of a file changes no count: that it is over is its landing. */
  function landed(was, now) {
    if (was.copy && !now.copy) return true;
    var had = {};
    was.seasons.forEach(function (s) { had[s.number] = s; });
    return now.seasons.some(function (s) {
      var before = had[s.number];
      return !!before && (s.have > before.have || (!!before.part && !s.part));
    });
  }

  function watch(url, first, changed, arrived) {
    var now = first;
    var timer = null;
    var turn = 0;
    var presses = 0;
    var pressedAt = -MINUTE_MS;
    var starts = 0;
    var readAt = Date.now();
    var stopped = false;
    var waiting = null; // aborts the read under way

    /* How long until the next read, or null for none. */
    function pace() {
      if (now.outage === 'starting') return starts < STARTING_READS ? SOON_MS : WAITING_MS;
      // Nothing of it is listed while the downloader is out, wanted or not.
      if (now.outage === 'off' || now.outage === 'engine' || now.outage === 'unavailable') return WAITING_MS;
      var all = brought(now);
      // What was pressed may take a moment to be on its way; Plex may be put right at any time.
      if (!all.length) return Date.now() - pressedAt < MINUTE_MS ? MOVING_MS : now.plex ? WAITING_MS : null;
      if (Date.now() - pressedAt < MINUTE_MS && all.some(looking)) return SOON_MS;
      return all.some(function (x) { return MOVING[x.state]; }) ? MOVING_MS : WAITING_MS;
    }

    function wait(ms) {
      clearTimeout(timer);
      timer = null;
      if (ms !== null && !stopped && !presses && !document.hidden) timer = setTimeout(window.MM.api.poll(read), ms);
    }

    function take(next) {
      // Evicted as it was read, the title goes by another ref: the whole of it says which.
      // In the library now, it plays once the whole of it is read: till then it stands as it did, and
      // a read that fails is made again, as this one is.
      if (!next.seasons || (next.library_ref && next.library_ref !== now.library_ref)) { arrived(); return; }
      var was = now;
      if (next.outage !== 'starting') starts = 0;
      else if (++starts >= STARTING_READS) next.stalled = true;
      now = next;
      if (JSON.stringify(was) !== JSON.stringify(next)) changed(next);
      if (landed(was, next)) arrived();
    }

    function read() {
      clearTimeout(timer);
      if (stopped || presses) return;
      var mine = ++turn;
      // A read held while mediaman is away would otherwise be joined by one more at each look.
      if (waiting) waiting.abort();
      waiting = new AbortController();
      window.MM.api.get(url, { hold: true, signal: waiting.signal }).then(function (next) {
        if (mine !== turn || stopped) return;
        readAt = Date.now();
        take(next);
        wait(pace());
      }, function (err) {
        if (mine !== turn || stopped) return;
        // The title is gone, or not this person's to ask about.
        if (err.status >= 400 && err.status < 500 && err.status !== 429) return;
        wait(err.status === 429 ? WAITING_MS : MOVING_MS);
      });
    }

    function shown() {
      if (document.hidden) clearTimeout(timer);
      else read();
    }

    // *now*.lost and .readAt: mediaman does not answer, and this is from then.
    var unwatch = window.MM.reach.watch(function () {
      now.lost = window.MM.reach.lost();
      now.readAt = readAt;
      changed(now);
    });
    document.addEventListener('visibilitychange', shown);
    wait(pace());

    return {
      get: function () { return now; },
      set: function (next) {
        if (!presses) {
          turn++;
          now = next;
          wait(pace());
        }
        return now;
      },
      press: function () {
        turn++;
        presses++;
        clearTimeout(timer);
        return function () {
          if (--presses) return;
          pressedAt = Date.now();
          starts = 0;
          read();
        };
      },
      stop: function () {
        stopped = true;
        if (waiting) waiting.abort();
        clearTimeout(timer);
        unwatch();
        document.removeEventListener('visibilitychange', shown);
      }
    };
  }

  T.now = { watch: watch };
})();
