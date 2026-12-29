/**
 * core/reach.js — whether mediaman answers, and the only words that say it does not. On MM.reach:
 *
 *   answered()       a request got an answer of mediaman's own, an error of it too
 *   failed()         a request got none: it failed, hung, or a proxy answered in its place
 *   none(status, data)  whether an answer of *status*, whose JSON is *data* or null, is a proxy's
 *   gap()            whether the last thing heard was silence: nothing is said of it yet
 *   began()          when the latest silence began, by Date.now()
 *   heard()          when mediaman last answered, the page itself counted as an answer
 *   lost()           whether the silence has gone on long enough to be said
 *   words(asOf)      what is said then: {title, line}; *asOf*: when what is shown was read, if it was
 *   when(fn, hold, now)  fn(true) once mediaman answers, or fn(false) once it is lost; with *hold*
 *                    it waits on until it answers; with *now* it is not spread out among the
 *                    others. Returns what gives the wait up
 *   ask(fn, sure)    looks now, and calls fn once that look has ended; without *sure*, only where
 *                    the last thing heard was silence
 *   listen()         from now on it asks nothing itself: the page's own asks, which never end, tell it
 *   watch(fn)        fn() as lost() changes, and now and then while it is lost, for its words' age
 *   DOUBT, SILENT    what a write, and a read, are told that got no answer
 *   UNSENT           what a press is told that is of its moment only, and so was not sent
 *
 * A restart takes a minute at most, so a silence is said only after LOST_MS of it, FAILS failed
 * asks and one just now. Time asleep, hidden or offline does not count. While there is silence, one
 * light ask of /healthz looks for the end of it. Written in ES5, for old TVs.
 */
(function (window) {
  'use strict';

  var document = window.document;

  var LOST_MS = 90000;
  var FAILS = 3;
  var OFFLINE_MS = 3000; // navigator.onLine is wrong for a moment, as on a change of network
  var ASLEEP_MS = 25000; // no two failures of a page that is awake are this far apart
  var LIGHT_MS = 5000;
  var SPREAD_MS = 500; // those that waited do not all ask in the same instant

  var gap = false;
  var since = 0;
  var last = 0;
  var heard = Date.now();
  var fails = 0;
  var given = false; // up: nobody waits on but who holds
  var said = false;
  var timer = null;
  var looking = null; // the light ask under way
  var light = true; // whether it makes any
  var waits = []; // {fn, hold}
  var asks = [];
  var watchers = [];

  function none(status, data) {
    if (status >= 520 && status <= 527) return true;
    return !status || (status >= 502 && status <= 504 && !(data && typeof data === 'object'));
  }

  function each(list, value) {
    for (var i = 0; i < list.length; i++) {
      try { list[i](value); } catch (e) { console.error(e); }
    }
  }

  function say(now) {
    var was = said;
    said = now;
    if (was || now) each(watchers.slice());
  }

  function begin() {
    since = last = Date.now();
    fails = 0;
    given = false;
  }

  /* Those that stop waiting are told *ok*. */
  function release(ok) {
    var go = waits.filter(function (w) { return ok || !w.hold; });
    waits = waits.filter(function (w) { return go.indexOf(w) < 0; });
    for (var i = 0; i < go.length; i++) tell(go[i], ok);
  }

  function tell(wait, ok) {
    if (ok) wait.late = setTimeout(function () { wait.fn(true); }, wait.now ? 0 : Math.random() * SPREAD_MS);
    else wait.fn(false);
  }

  function answered() {
    heard = Date.now();
    if (!gap) return;
    gap = given = false;
    clearTimeout(timer);
    timer = null;
    drop();
    release(true);
    say(false);
    asked();
  }

  function failed() {
    var now = Date.now();
    if (!gap) {
      gap = true;
      begin();
      next(0);
    } else if (!given && now - last > ASLEEP_MS) begin();
    if (document.hidden) return;
    last = now;
    fails += 1;
    given = given || (now - since >= LOST_MS && fails >= FAILS);
    var offline = window.navigator.onLine === false && now - since >= OFFLINE_MS;
    say(given || offline);
    if (given) release(false);
  }

  /* ── The light ask ── */

  function pace() {
    var gone = Date.now() - since;
    return (gone < 300000 ? 3000 : 10000) * (0.8 + Math.random() * 0.4);
  }

  function next(ms) {
    clearTimeout(timer);
    timer = light && gap && !document.hidden ? setTimeout(look, ms) : null;
  }

  function asked() {
    var told = asks;
    asks = [];
    each(told);
  }

  function drop() {
    var one = looking;
    looking = null;
    if (!one) return;
    clearTimeout(one.limit);
    one.request.abort();
  }

  function look() {
    timer = null;
    if (looking) return;
    var request = new window.XMLHttpRequest();
    var mine = looking = { request: request, limit: setTimeout(function () { over(false); }, LIGHT_MS) };
    function over(ok) {
      if (looking !== mine) return;
      drop();
      if (ok) { answered(); asked(); return; }
      failed();
      next(pace());
      asked();
    }
    request.onload = function () {
      var data = null;
      try { data = JSON.parse(request.responseText); } catch (e) { /* not mediaman's */ }
      over(!none(request.status, data));
    };
    request.onerror = function () { over(false); };
    request.open('GET', '/healthz');
    request.send();
  }

  function ask(fn, sure) {
    if (!light || !gap && !sure) { fn(); return; }
    asks.push(fn);
    clearTimeout(timer);
    look();
  }

  /* The page is back from sleep, a hidden tab or a lost network: what went before says nothing. */
  function again() {
    if (!gap) return;
    begin();
    say(false);
    drop();
    next(0);
  }

  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) { again(); return; }
    clearTimeout(timer);
    drop();
    asked();
  });
  window.addEventListener('online', again);
  window.addEventListener('pageshow', again);

  /* ── Who waits ── */

  function when(fn, hold, now) {
    var wait = { fn: fn, hold: !!hold, now: !!now, late: null };
    waits.push(wait);
    // Somebody asks anew though it is lost: a look now says whether that still holds.
    if (given && !hold) ask(function () {});
    return function () {
      clearTimeout(wait.late);
      waits = waits.filter(function (w) { return w !== wait; });
    };
  }

  function watch(fn) {
    watchers.push(fn);
    return function () { watchers = watchers.filter(function (w) { return w !== fn; }); };
  }

  /* ── Words ── */

  function ago(ms) {
    var minutes = Math.floor(ms / 60000);
    if (minutes < 1) return 'a moment ago';
    if (minutes < 60) return minutes + ' min ago';
    var hours = Math.floor(minutes / 60);
    return hours < 48 ? hours + ' h ago' : Math.floor(hours / 24) + ' days ago';
  }

  function words(asOf) {
    return {
      title: window.navigator.onLine === false ? 'You’re offline' : 'Can’t reach mediaman',
      line: asOf ? 'As it was ' + ago(Date.now() - asOf) + '.' : 'It tries again by itself.'
    };
  }

  window.MM = window.MM || {};
  window.MM.reach = {
    answered: answered,
    failed: failed,
    none: none,
    gap: function () { return gap; },
    began: function () { return since; },
    heard: function () { return heard; },
    lost: function () { return said; },
    words: words,
    when: when,
    ask: ask,
    listen: function () { light = false; },
    watch: watch,
    DOUBT: 'mediaman didn’t answer. This may or may not have gone through.',
    SILENT: 'mediaman didn’t answer. Try again.',
    UNSENT: 'That wasn’t sent. mediaman isn’t answering right now.'
  };
})(window);
