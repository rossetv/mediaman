/** Profile › What mediaman thinks you like: the person's own note to their taste portrait, and the
 *  portrait put in again once the update the note asked for is made. Requires: core/api.js (MM.api),
 *  ui-feedback.js (UIFeedback).
 *
 *   GET /api/account/taste       → the portrait's HTML (panes/_taste.html), data-made the time it was
 *                                  made, data-updating while an update is on its way
 *   PUT /api/account/taste/note  {note} → {note, updating}
 */
(function () {
  'use strict';

  var pane = document.querySelector('[data-you-group="profile"]');
  if (!pane || !window.MM || !MM.api) return;
  var form = pane.querySelector('#taste-note-form');
  var input = pane.querySelector('#taste-note');
  var save = pane.querySelector('#taste-note-save');
  var result = pane.querySelector('#taste-note-result');
  if (!form || !input || !save || !result) return;

  var URL_ = '/api/account/taste';
  var POLL_MS = 4000;
  var POLLS = 45; // three minutes: a model's answer takes one at most
  var saved = input.value.trim();
  var polls = 0;
  var timer = null;
  var saving = false;

  function portrait() { return pane.querySelector('#taste-portrait'); }

  function say(text, tone) {
    result.className = 'me-msg' + (tone ? ' ' + tone : '');
    result.textContent = text;
  }

  /* Never `disabled` once the page is up: Save has the focus when it is saved, and a disabled
     button would drop it to the page. */
  function follow() {
    save.disabled = false;
    if (input.value.trim() !== saved) save.removeAttribute('aria-disabled');
    else save.setAttribute('aria-disabled', 'true');
  }

  function busy(on) {
    saving = on;
    if (on) {
      save.setAttribute('aria-disabled', 'true');
      save.textContent = '';
      var spinner = document.createElement('span');
      spinner.className = 'btn-spinner';
      spinner.setAttribute('aria-hidden', 'true');
      save.appendChild(spinner);
      save.appendChild(document.createTextNode('Saving…'));
    } else {
      save.textContent = 'Save';
    }
  }

  /* The portrait as it is now, put in place of the one shown; whether it is still on its way. */
  function reload() {
    return fetch(URL_, { credentials: 'same-origin', headers: { Accept: 'text/html' } }).then(function (resp) {
      if (!resp.ok) throw new Error('not loaded');
      return resp.text();
    }).then(function (html) {
      var got = new DOMParser().parseFromString(html, 'text/html').querySelector('#taste-portrait');
      var old = portrait();
      if (!got || !old) return false;
      var fresh = document.importNode(got, true);
      var made = old.getAttribute('data-made') !== fresh.getAttribute('data-made');
      old.replaceWith(fresh);
      var still = fresh.hasAttribute('data-updating');
      if (made) say('Updated from what you wrote.', 'ok');
      else if (!still && old.hasAttribute('data-updating')) say('Couldn’t update it this time. It’ll try again after the next library scan.');
      return still;
    });
  }

  function poll() {
    clearTimeout(timer);
    if (polls >= POLLS) return;
    polls += 1;
    timer = setTimeout(function () {
      reload().then(function (still) { if (still) poll(); }, function () { poll(); });
    }, POLL_MS);
  }

  input.addEventListener('input', function () {
    if (saving) return;
    say('');
    follow();
  });

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    if (saving || input.value.trim() === saved) return;
    busy(true);
    say('');
    MM.api.put(URL_ + '/note', { note: input.value }).then(function (data) {
      busy(false);
      saved = (data && typeof data.note === 'string' ? data.note : input.value).trim();
      input.value = saved;
      follow();
      if (data && data.updating) {
        say('Saved. Updating what mediaman thinks you like…', 'ok');
        polls = 0;
        reload().then(function () { poll(); }, function () { poll(); });
      } else {
        say('Saved. It’s used at the next update.', 'ok');
      }
    }, function (err) {
      busy(false);
      follow();
      say(MM.api.messageOf(err, 'Couldn’t save that. Try again.'), 'err');
    });
  });

  follow();
  var shown = portrait();
  if (shown && shown.hasAttribute('data-updating')) poll();
})();
