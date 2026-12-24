/**
 * The TV app's talk with mediaman: /api/tv/device/* with the TV's token alone, as tv.js does.
 *
 * TV.api.get(path, done, wanted) and TV.api.post(path, body, done, waitMs): `path` is under /api/tv/device/,
 * and `done(status, answer)` is given 0 where nothing came back, or where a proxy's own page did (a
 * 500 stays one: mediaman's own crash says nothing more). A get waits in silence while mediaman does
 * not answer (core/reach.js), and is asked again once it does, TRIES times at most: once for all who
 * wait for the same path, not while something plays, and not where `wanted()`, if given, is false by
 * then, when `done` is never called. A post is sent once. The answer is {error: 'timeout'} where mediaman took longer than WAIT_MS, or `waitMs` where given, so
 * as to say it is slow rather than out of reach; a 429's answer has its Retry-After as retry_after.
 * Each ask says the screen's width (X-TV-Width), which the pictures mediaman gives are sized to;
 * TV.api.width() is that width.
 * Only tv.js's poll decides that the TV is unpaired: a 404 here never forgets the token. A 409
 * viewer_gone or no_viewer (the chosen person is no longer one of this TV's) goes to
 * TV.people.gone(error) as well, where people.js has set it.
 * TV.api.ahead(path) asks for `path` at once, for the next get of it to take, unless TV.api.forget()
 * came between or the answer is older than EARLY_MS; one that is not a 200 is asked for again, and
 * says nothing to TV.people.gone.
 *
 * ES5 and XMLHttpRequest only, as tv.js.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var BASE = '/api/tv/device/';
  var WAIT_MS = 15000;
  var NO_VIEWER = { viewer_gone: 1, no_viewer: 1 };
  var EARLY_MS = 30000;
  var TRIES = 4;
  var IDLE_MS = 1000;        // until a held read looks again whether the app shows
  var held = {};             // by path: those who wait for it while mediaman does not answer, [{done, wanted}]
  var early = {};            // path: {at, status, got, waiting}, asked for ahead of its get

  function token() {
    try { return localStorage.getItem('mm-tv'); } catch (e) { return null; }
  }

  // The screen's width in its own pixels: a smaller screen is sent smaller pictures.
  function width() { return Math.round((window.innerWidth || 0) * (window.devicePixelRatio || 1)); }

  function send(method, path, body, done, waitMs, quiet) {
    var xhr = new XMLHttpRequest(), over = false;
    // Some TVs have no xhr.timeout.
    var late = setTimeout(function () {
      if (over) return;
      over = true;
      try { xhr.abort(); } catch (e) { /* Gone already. */ }
      // Slow is not silent: that the poll tells.
      answer(0, { error: 'timeout' });
    }, waitMs || WAIT_MS);
    function answer(status, got) {
      if (!quiet && status === 409 && NO_VIEWER[got.error] && TV.people && TV.people.gone) TV.safe(TV.people.gone)(got.error);
      if (done) TV.safe(done)(status, got);
    }
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4 || over) return;
      over = true;
      clearTimeout(late);
      var got = null;
      try { got = JSON.parse(xhr.responseText); } catch (e) { got = null; }
      if (window.MM.reach.none(xhr.status, got)) window.MM.reach.failed(); else window.MM.reach.answered();
      // mediaman's own crash is bare words, and still an answer from it.
      if (!got || typeof got !== 'object') answer(xhr.status === 500 ? 500 : 0, {});
      else {
        if (xhr.status === 429) got.retry_after = Number(xhr.getResponseHeader('Retry-After')) || 0;
        answer(xhr.status, got);
      }
    };
    xhr.open(method, BASE + path, true);
    xhr.setRequestHeader('X-TV-Token', token() || '');
    xhr.setRequestHeader('X-TV-Width', String(width()));
    if (method === 'POST') {
      xhr.setRequestHeader('Content-Type', 'application/json');
      xhr.send(JSON.stringify(body || {}));
    } else {
      xhr.send(null);
    }
  }

  function ahead(path) {
    var entry = early[path] = { waiting: [] };
    send('GET', path, null, function (status, got) {
      entry.at = Date.now();
      entry.status = status;
      entry.got = got;
      var waiting = entry.waiting;
      entry.waiting = null;
      for (var i = 0; i < waiting.length; i++) waiting[i]();
    }, null, true);
  }

  function wantedOf(ones) { return ones.filter(function (one) { return !one.wanted || one.wanted(); }); }

  function ask(path, ones, tries) {
    send('GET', path, null, function (status, got) {
      if (!status && tries < TRIES && window.MM.reach.gap()) { hold(path, ones, tries); return; }
      // Each its own copy, as a screen changes what it is given.
      var text = ones.length > 1 ? JSON.stringify(got) : '';
      for (var i = 0; i < ones.length; i++) if (ones[i].done) TV.safe(ones[i].done)(status, i ? JSON.parse(text) : got);
    });
  }

  function hold(path, ones, tries) {
    if (held[path]) { held[path] = held[path].concat(ones); return; }
    held[path] = ones;
    window.MM.reach.when(function go() {
      if (window.MMTV && window.MMTV.mode() !== 'idle') { setTimeout(go, IDLE_MS); return; }
      var left = wantedOf(held[path]);
      delete held[path];
      if (left.length) ask(path, left, tries + 1);
    }, true);
  }

  function get(path, done, wanted) {
    var entry = early[path], ones = [{ done: done, wanted: wanted }];
    if (!entry) { ask(path, ones, 1); return; }
    delete early[path];
    var take = function () {
      if (entry.status === 200 && Date.now() - entry.at < EARLY_MS) { if (done) TV.safe(done)(200, entry.got); }
      else ask(path, ones, 1);
    };
    if (entry.waiting) entry.waiting.push(take); else take();
  }

  TV.api = {
    // What a press or a screen that got no answer says; "Can't reach mediaman" is tv.js's page to say.
    SILENT: 'mediaman didn’t answer.',
    get: get,
    width: width,
    ahead: ahead,
    forget: function () { early = {}; },
    post: function (path, body, done, waitMs) { send('POST', path, body, done, waitMs); },
  };
})();
