/**
 * The page that makes a passkey: an admin's first one, the recovery codes and a second one, or a
 * new one after a recovery code. templates/make_passkey.html draws the step the server is at.
 *
 * Requires: core/api.js, core/passkey.js, passkey-parts.js.
 */
(function () {
  'use strict';

  var card = document.getElementById('mkp');
  if (!card) return;

  var NOT_MADE = 'No passkey was made. Try again when you’re ready.';
  var ALREADY = 'There is already a passkey here for this account. Use another device or a security key.';
  var REPLACED = 'These codes were replaced. Save the ones shown now.';
  var UNREACHED = 'Couldn’t reach mediaman. Check your connection and try again.';
  var step = card.getAttribute('data-step');
  var next = card.getAttribute('data-next');
  var working = false;

  function $(id) { return document.getElementById(id); }

  function leave() { window.location.assign(next + window.location.hash); }

  function arrive() {
    if (step === 'make-again') window.MM.passkey.sayNext('again');
    leave();
  }

  function say(line, text) {
    line.querySelector('span').textContent = text;
    line.hidden = !text;
  }

  // The button keeps its look while it waits; a second press does nothing.
  function wait(button, on) {
    working = on;
    if (on) button.setAttribute('data-busy', '');
    else button.removeAttribute('data-busy');
    button.setAttribute('aria-busy', String(on));
  }

  /* What a refused call leads to: true where the page is on its way somewhere else. */
  function movedOn(error) {
    if (error.status === 401) window.location.assign('/login');
    // The server is at another step than this page: it draws the right one.
    else if (/^(already_made|not_now)$/.test(error.error)) window.location.reload();
    else return false;
    return true;
  }

  function words(error, fallback) {
    if (error.error === 'network_error') return UNREACHED;
    if (error.error === 'passkey_refused') return fallback;
    return window.MM.api.messageOf(error, fallback);
  }

  function show(name) {
    [].forEach.call(card.querySelectorAll('[data-screen]'), function (screen) {
      screen.hidden = screen.getAttribute('data-screen') !== name;
    });
    card.querySelector('[data-screen="' + name + '"] h1').focus();
  }

  /* -- making one -- */

  function make(button, line, made) {
    if (working) return;
    wait(button, true);
    say(line, '');
    window.MM.api.post('/api/account/passkeys/options').then(function (asked) {
      return window.MM.passkey.make(asked.publicKey).then(function (credential) {
        return window.MM.api.post('/api/account/passkeys', { id: asked.id, credential: credential });
      });
    }).then(made, function (error) {
      if (movedOn(error)) return;
      wait(button, false);
      // The browser's own refusals carry no .error.
      say(line, error.exists ? ALREADY : error.error ? words(error, NOT_MADE) : NOT_MADE);
    });
  }

  /* -- the recovery codes -- */

  var tick = $('mkp-saved');
  var go = $('mkp-continue');
  var codesLine = $('mkp-codes-said');
  var codes = $('mkp-codes');
  var shown = null; // the id of the set on show
  var replaced = false;

  function loadCodes() {
    var list = codes.querySelector('.pk-codes');
    var buttons = codes.querySelectorAll('button');
    shown = null;
    tick.checked = false;
    tick.disabled = true;
    // Eight empty places, so the card does not jump as the codes land.
    list.textContent = '';
    for (var i = 0; i < 8; i++) list.appendChild(document.createElement('li')).textContent = '\u00a0';
    codes.hidden = false;
    tick.parentNode.hidden = false;
    [].forEach.call(buttons, function (b) { b.disabled = true; });
    go.querySelector('.btn-label').textContent = 'Continue';
    go.disabled = true;
    say(codesLine, '');
    window.MM.api.post('/api/account/recovery-codes').then(function (data) {
      window.MM.codes.show(codes, data.codes, { username: card.getAttribute('data-username') });
      [].forEach.call(buttons, function (b) { b.disabled = false; });
      shown = data.id;
      tick.disabled = false;
      if (replaced) say(codesLine, REPLACED);
      replaced = false;
    }, function (error) {
      if (movedOn(error)) return;
      codes.hidden = true;
      tick.parentNode.hidden = true;
      say(codesLine, words(error, 'The codes didn’t arrive. Try again.'));
      go.querySelector('.btn-label').textContent = 'Try again';
      go.disabled = false;
    });
  }

  function toCodes() {
    show('codes');
    loadCodes();
  }

  tick.addEventListener('change', function () { go.disabled = !tick.checked; });

  go.addEventListener('click', function () {
    if (working) return;
    if (!shown) { loadCodes(); return; }
    if (!tick.checked) return;
    wait(go, true);
    say(codesLine, '');
    window.MM.api.post('/api/account/recovery-codes/saved', { id: shown }).then(function () {
      // A second passkey is offered only to who has just made the first.
      if ($('mkp-name') && $('mkp-name').textContent) {
        wait(go, false);
        show('second');
      } else arrive();
    }, function (error) {
      if (movedOn(error)) return;
      wait(go, false);
      if (error.error === 'codes_replaced') {
        replaced = true;
        loadCodes();
        return;
      }
      say(codesLine, words(error, 'That didn’t go through. Try again.'));
    });
  });

  /* -- the steps' buttons -- */

  var first = $('mkp-make');
  if (first) {
    first.addEventListener('click', function () {
      make(first, $('mkp-said'), function (data) {
        if (data.next !== 'codes') { arrive(); return; }
        wait(first, false);
        var name = $('mkp-name');
        if (name) name.textContent = data.passkey.name;
        toCodes();
      });
    });
  }

  var again = $('mkp-again');
  if (again) {
    again.addEventListener('click', function () {
      make(again, $('mkp-second-said'), function () {
        window.MM.passkey.sayNext('second');
        leave();
      });
    });
    $('mkp-open').addEventListener('click', leave);
  }

  [].forEach.call(card.querySelectorAll('[data-next-link]'), function (link) {
    link.href += window.location.hash;
  });

  [].forEach.call(card.querySelectorAll('[data-signout]'), function (link) {
    link.addEventListener('click', function (e) {
      e.preventDefault();
      window.MM.api.post('/api/auth/logout')
        .catch(function () {})
        .then(function () { window.location.assign('/login'); });
    });
  });

  // Back from the browser's cache, nothing is still waiting.
  window.addEventListener('pageshow', function (e) {
    if (!e.persisted) return;
    [first, again, go].forEach(function (button) { if (button) wait(button, false); });
  });

  if (step === 'codes') loadCodes();
})();
