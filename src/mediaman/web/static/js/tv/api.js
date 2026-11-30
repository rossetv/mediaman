/**
 * The TV app's talk with mediaman: /api/tv/device/* with the TV's token alone, as tv.js does.
 *
 * TV.api.get(path, done) and TV.api.post(path, body, done, waitMs): `path` is under /api/tv/device/,
 * and `done(status, answer)` is given 0 where nothing came back, or where a proxy's own page did; the
 * answer is {error: 'timeout'} where mediaman took longer than WAIT_MS, or `waitMs` where given, so
 * as to say it is slow rather than out of reach.
 * Only tv.js's poll decides that the TV is unpaired: a 404 here never forgets the token. A 409
 * viewer_gone or no_viewer (the chosen person is no longer one of this TV's) goes to
 * TV.people.gone(error) as well, where people.js has set it.
 *
 * ES5 and XMLHttpRequest only, as tv.js.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var BASE = '/api/tv/device/';
  var WAIT_MS = 15000;
  var NO_VIEWER = { viewer_gone: 1, no_viewer: 1 };

  function token() {
    try { return localStorage.getItem('mm-tv'); } catch (e) { return null; }
  }

  function send(method, path, body, done, waitMs) {
    var xhr = new XMLHttpRequest(), over = false;
    // Some TVs have no xhr.timeout.
    var late = setTimeout(function () {
      if (over) return;
      over = true;
      try { xhr.abort(); } catch (e) { /* Gone already. */ }
      answer(0, { error: 'timeout' });
    }, waitMs || WAIT_MS);
    function answer(status, got) {
      if (status === 409 && NO_VIEWER[got.error] && TV.people && TV.people.gone) TV.safe(TV.people.gone)(got.error);
      if (done) TV.safe(done)(status, got);
    }
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4 || over) return;
      over = true;
      clearTimeout(late);
      var got = null;
      try { got = JSON.parse(xhr.responseText); } catch (e) { got = null; }
      if (!got || typeof got !== 'object') answer(0, {});
      else answer(xhr.status, got);
    };
    xhr.open(method, BASE + path, true);
    xhr.setRequestHeader('X-TV-Token', token() || '');
    if (method === 'POST') {
      xhr.setRequestHeader('Content-Type', 'application/json');
      xhr.send(JSON.stringify(body || {}));
    } else {
      xhr.send(null);
    }
  }

  TV.api = {
    get: function (path, done) { send('GET', path, null, done); },
    post: function (path, body, done, waitMs) { send('POST', path, body, done, waitMs); },
  };
})();
