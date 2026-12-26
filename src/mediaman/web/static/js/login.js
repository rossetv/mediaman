/**
 * The sign-in page and its second step: makes room for a line, keeps a post that cannot go, signs
 * in with a passkey, and tells Watch where the lights were, so its first frame is the one this
 * page leaves.
 *
 * Loaded at the end of <body>, not deferred, so the room is made and the passkey's button is drawn
 * before the page is first drawn. The passkey needs core/passkey.js, which the deferred bundle
 * holds, so it is asked for only once the document is parsed.
 */
(function () {
  'use strict';

  var ARRIVE = 'mm.arrive';
  var FROM = 'mm.signin.next'; // the page asked for, for the second step's Back
  var HOLD_MS = 1200; // a sign-in still unanswered this long says the library is on its way
  var FRESH_MS = 4 * 60 * 1000; // a challenge lasts five minutes, so it is asked for again before
  var BUSY_RETRY_MS = 60 * 1000;
  var ANSWER_MS = 20000;
  var UNREACHED = 'Couldn’t reach mediaman. Check your connection and try again.';
  var d = document;
  var page = d.querySelector('.login-page--signin');
  if (!page) return;
  var card = page.querySelector('.login-card');
  var form = page.querySelector('form.login-form'); // the admin's step has none
  var below = form || page.querySelector('.login-form'); // what eases to make room
  var down = d.getElementById('login-down');
  var blank = d.getElementById('login-empty');
  var user = d.getElementById('username');
  var pass = d.getElementById('password');
  var code = d.getElementById('code');
  var pbox = pass && pass.closest('.login-box');
  var said = d.getElementById('login-said');
  var hold = form && form.querySelector('.btn-hold');

  // A flag left by a sign-in that was refused, or that went elsewhere, would play Watch's arrival later.
  try { window.sessionStorage.removeItem(ARRIVE); } catch (e) { /* storage blocked */ }

  function stored() {
    try { return window.sessionStorage.getItem(FROM) || ''; } catch (e) { return ''; }
  }

  var query = new URLSearchParams(window.location.search);
  // A second step left too long ends at a plain sign-in page: the page asked for is put back.
  var restore = !!pass && query.has('again') && !query.has('next') && !!stored();
  if (restore) query.set('next', stored());
  // A signed-out line is said once: the address goes back to the plain sign-in page.
  var spent = query.has('out');
  if (spent) query.delete('out');
  if (spent || restore) {
    var rest = query.toString();
    window.history.replaceState(window.history.state, '',
      window.location.pathname + (rest ? '?' + rest : '') + window.location.hash);
  }

  // Said once the page is up: words a live region is drawn with are not read out.
  var out = page.querySelector('.sub-out');
  if (out) {
    window.requestAnimationFrame(function () {
      out.appendChild(d.createTextNode(out.getAttribute('data-said')));
    });
  }

  // Lays the page out as *change* leaves it, and has the card and the form ease there from where they were.
  function makeRoom(change) {
    var c0 = card.getBoundingClientRect().top, f0 = below ? below.getBoundingClientRect().top : 0;
    change();
    var c1 = card.getBoundingClientRect().top, f1 = below ? below.getBoundingClientRect().top : 0;
    page.style.setProperty('--dc', (c0 - c1) + 'px');
    page.style.setProperty('--df', ((f0 - c0) - (f1 - c1)) + 'px');
    page.classList.remove('is-room');
    void page.offsetWidth; // restarts the motion when the line changes again
    page.classList.add('is-room');
  }

  var refused = page.querySelector('#login-refused, .login-msg[role="status"]');
  if (refused) {
    refused.hidden = true;
    makeRoom(function () { refused.hidden = false; });
  }

  // Puts *line* in the place of the page's other lines.
  function say(line) {
    var again = !line.hidden;
    makeRoom(function () {
      Array.prototype.forEach.call(page.querySelectorAll('.login-msg'), function (m) { m.hidden = m !== line; });
      if (pbox) pbox.classList.remove('is-bad');
    });
    if (again) {
      // The same words, put in afresh, so the alert is read out again.
      var words = line.querySelector('span');
      window.requestAnimationFrame(function () { words.replaceWith(words.cloneNode(true)); });
    }
  }

  // A field is invalid, and tied to the line that says why, only while that line shows.
  function unmark() {
    [user, pass].forEach(function (f) {
      if (!f) return;
      f.removeAttribute('aria-invalid');
      f.removeAttribute('aria-describedby');
    });
  }
  function mark(field, line) {
    unmark();
    field.setAttribute('aria-invalid', 'true');
    field.setAttribute('aria-describedby', line.id);
  }

  if (pass && pbox) pass.addEventListener('input', function () { pbox.classList.remove('is-bad'); pass.removeAttribute('aria-invalid'); });
  if (user) user.addEventListener('input', function () { user.removeAttribute('aria-invalid'); });

  // Only Watch, at the landing page, plays the arrival.
  function toWatch(next) {
    return !next || next.split(/[?#]/)[0] === '/';
  }

  function leaveFlag() {
    var sky = Array.prototype.map.call(page.querySelectorAll('.mm-sky > i'), function (i) {
      return window.getComputedStyle(i).transform;
    });
    try {
      window.sessionStorage.setItem(ARRIVE, JSON.stringify({ t: Date.now(), sky: sky }));
    } catch (e) { /* storage blocked: Watch opens as on any load */ }
  }

  // The page fades into Watch's first frame (_watch.css), and into the page that refuses a sign-in:
  // a page that moves away opted in, and the one it moves to must too, or Chromium logs an error
  // and cuts. Asked for as the sign-in is sent, and by watch/arrive.js and fade-in.js as those
  // pages arrive, not in a stylesheet, where it would fade every move between two pages of the app.
  var fading = false;
  function fadeOut() {
    if (fading) return;
    fading = true;
    try {
      var sheet = new window.CSSStyleSheet();
      sheet.replaceSync('@view-transition { navigation: auto; }');
      d.adoptedStyleSheets = d.adoptedStyleSheets.concat(sheet);
    } catch (e) { /* no sheets made in script: the page cuts */ }
  }

  var holding = 0;
  // On the form itself, so it runs before submit-guard.js, which listens on the document.
  if (form) form.addEventListener('submit', function (e) {
    var missing = user && !user.value.trim() ? user : pass && !pass.value ? pass
      : code && code.value.trim().length < (code.getAttribute('maxlength') === '6' ? 6 : 1) ? code : null;
    if (missing) {
      // Nothing is sent: the server would only call it a wrong password or a wrong code.
      e.preventDefault();
      e.stopPropagation();
      if (blank) {
        say(blank);
        mark(missing, blank);
      }
      missing.focus();
      return;
    }
    if (window.navigator.onLine === false) {
      // Nothing is sent, so the password stays in its field and the form is not marked busy.
      e.preventDefault();
      e.stopPropagation();
      say(down);
      unmark();
      var last = pass || code;
      if (last) last.focus();
      return;
    }
    if (form.hasAttribute('data-busy')) return;
    var next = pass ? query.get('next') : stored();
    if (pass) {
      try {
        if (next) window.sessionStorage.setItem(FROM, next);
        else window.sessionStorage.removeItem(FROM);
      } catch (error) { /* storage blocked: Back forgets the page asked for */ }
    }
    if (toWatch(next)) {
      leaveFlag();
      fadeOut();
    }
    form.removeAttribute('data-hold');
    if (said) said.textContent = '';
    window.clearTimeout(holding);
    holding = window.setTimeout(function () {
      if (!form.hasAttribute('data-busy') || !hold) return;
      form.setAttribute('data-hold', '');
      if (said) said.textContent = hold.textContent;
    }, HOLD_MS);
  });

  /* The passkey. Its parts are drawn hidden, so that a browser without passkeys, or without this
     script, has the page as it was. */
  var signIn = d.getElementById('signin-pk');
  var button = signIn || d.getElementById('step-pk');
  var none = d.documentElement && d.documentElement.classList.contains('no-passkeys');
  if (!button) return;
  if (none) {
    if (signIn && user) (user.value ? pass : user).focus();
    return;
  }
  Array.prototype.forEach.call(page.querySelectorAll('[data-passkey]'), function (el) { el.hidden = false; });
  Array.prototype.forEach.call(page.querySelectorAll('[data-no-passkey]'), function (el) { el.hidden = true; });
  var quiet = signIn && form && form.querySelector('.login-btn');
  if (quiet) quiet.classList.add('login-btn--quiet');

  var optionsUrl = signIn ? '/api/auth/passkey/options' : '/login/step/passkey';
  var notThrough = d.getElementById('login-passkey');
  var limit = d.getElementById('login-limit');
  var working = false;
  var ready = null; // the server's {id, publicKey}, and when it was given
  var renewing = 0;

  function call(url, body) {
    var stop = window.AbortController ? new window.AbortController() : null;
    var timer = window.setTimeout(function () { if (stop) stop.abort(); }, ANSWER_MS);
    function done() { window.clearTimeout(timer); }
    return window.fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
      signal: stop ? stop.signal : undefined
    }).then(function (response) {
      return response.json().then(null, function () { return {}; }).then(function (data) {
        done();
        if (response.ok) return data;
        var error = new Error(data.error || 'refused');
        error.status = response.status;
        error.code = data.error;
        error.wait = +response.headers.get('Retry-After') || 0;
        throw error;
      });
    }, function (error) { done(); throw error; });
  }

  function options() {
    return call(optionsUrl).then(function (given) {
      given.at = Date.now();
      ready = given;
      return given;
    });
  }

  function fresh() {
    return ready && Date.now() - ready.at < FRESH_MS ? ready : null;
  }

  function busy(on) {
    if (on) button.setAttribute('data-busy', '');
    else button.removeAttribute('data-busy');
    button.setAttribute('aria-busy', String(on));
  }

  // The address's hash is never sent to the server, so it is put back here.
  function go(next) {
    window.location.assign(next + (next.indexOf('#') < 0 ? window.location.hash : ''));
  }

  function send(id, credential) {
    busy(true);
    var box = d.getElementById('remember');
    return call('/api/auth/passkey', {
      id: id, credential: credential, remember: !!(box && box.checked), next: query.get('next') || ''
    }).then(function (answer) {
      if (toWatch(answer.next)) {
        leaveFlag();
        fadeOut();
      }
      go(answer.next);
    });
  }

  function failed(error) {
    busy(false);
    working = false;
    // A refusal of the server's has used the challenge up.
    if (error.status) ready = null;
    if (error.code === 'step_over') {
      go('/login?again=1');
      return;
    }
    if (error.status === 429) {
      var minutes = Math.max(1, Math.ceil(error.wait / 60));
      limit.querySelector('span').textContent =
        'Too many tries with a passkey. Try again in ' + minutes + ' minute' + (minutes === 1 ? '.' : 's.');
      say(limit);
    } else if (error.message === 'failed' || (error.status >= 400 && error.status < 500)) {
      unmark();
      say(notThrough);
    } else {
      down.querySelector('span').textContent = UNREACHED;
      say(down);
    }
    offer();
  }

  // Keeps a challenge at hand, so the browser is asked straight from the press, and on the sign-in
  // page has the browser offer the passkey in the username field.
  function offer() {
    var have = fresh();
    (have ? Promise.resolve(have) : options()).then(function (given) {
      window.clearTimeout(renewing);
      renewing = window.setTimeout(renew, FRESH_MS - (Date.now() - given.at));
      if (working || !signIn || !window.MM.passkey) return null;
      return window.MM.passkey.offer(given.publicKey).then(function (credential) {
        if (!credential || working) return null;
        working = true;
        return send(given.id, credential).catch(failed);
      });
    }).catch(function () { /* the press asks again, and says what went wrong */ });
  }

  function renew() {
    if (working) {
      renewing = window.setTimeout(renew, BUSY_RETRY_MS);
      return;
    }
    ready = null;
    offer();
  }

  function use(given) {
    return window.MM.passkey.use(given.publicKey).then(function (credential) {
      return send(given.id, credential);
    });
  }

  button.addEventListener('click', function () {
    if (working) return;
    if (window.navigator.onLine === false) {
      say(down);
      return;
    }
    working = true;
    var have = fresh();
    if (!have) busy(true);
    // The executor runs at once: some browsers allow the ask only straight from the press.
    new Promise(function (resolve) {
      resolve(have ? use(have) : options().then(function (given) { busy(false); return use(given); }));
    }).catch(failed);
  });

  d.addEventListener('DOMContentLoaded', offer);
  window.addEventListener('pageshow', function (e) {
    if (!e.persisted) return;
    working = false;
    busy(false);
    ready = null;
    offer();
  });
})();
