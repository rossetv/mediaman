/**
 * email-prompt.js — the Add your email dialog (_email_prompt.html), for someone with no email on a
 * server that can send mail. It opens on load the first time in a session; Save and Not now both
 * tell the server the session has answered, so it does not come back before the next sign-in.
 *
 * Public surface: MM.emailPrompt.open() opens it from anywhere on the page and returns a promise
 * of the address saved, or null when put off. Once an address is saved MM.emailPrompt is gone, and
 * `mm:email-added` is sent on the document with the address as its detail.
 *
 * Requires: core/api.js (MM.api), core/dom.js (MM.dom), core/reauth.js (MM.reauth),
 * modal-a11y.js (ModalA11y), ui-feedback.js (UIFeedback).
 */
(function () {
  'use strict';

  var root = document.getElementById('email-prompt');
  if (!root) return;

  var panel = root.querySelector('.ep__panel');
  var form = document.getElementById('ep-form');
  var input = document.getElementById('ep-email');
  var msg = document.getElementById('ep-msg');
  var save = document.getElementById('ep-save');
  var switches = Array.prototype.slice.call(root.querySelectorAll('.tog[data-choice]'));
  var HINT = msg.textContent;
  var EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
  // The exit plays out after the dialog has closed: nothing waits for it.
  var EXIT_MS = 300;
  var reduced = window.matchMedia('(prefers-reduced-motion: reduce)');

  var isOpen = false;
  var busy = false;
  var letGo = null;
  var settle = null;
  var hideTimer = 0;

  function say(text) {
    msg.textContent = text || HINT;
    msg.classList.toggle('is-err', !!text);
    input.setAttribute('aria-invalid', text ? 'true' : 'false');
  }

  function setSwitch(btn, on) {
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-checked', on ? 'true' : 'false');
  }

  // Not `disabled` on Save: that would drop the focus the password dialog hands back to it.
  function setBusy(on) {
    busy = on;
    root.classList.toggle('is-saving', on);
    save.setAttribute('aria-disabled', on ? 'true' : 'false');
    save.querySelector('.btn-spinner').hidden = !on;
    save.querySelector('.ep__save-label').textContent = on ? 'Saving…' : 'Save';
    input.readOnly = on;
    switches.forEach(function (b) { b.disabled = on; });
  }

  function answered() {
    MM.api.post('/api/users/me/email-prompt').catch(function () { /* asked again next page: no harm */ });
  }

  function open() {
    if (isOpen) return Promise.resolve(null);
    clearTimeout(hideTimer);
    input.value = '';
    say('');
    switches.forEach(function (b) { setSwitch(b, true); });
    panel.style.transform = '';
    root.classList.remove('is-closing', 'is-open');
    root.hidden = false;
    void root.offsetWidth; // the sheet's start, so it slides from there
    root.classList.add('is-open');
    isOpen = true;
    letGo = MM.dom.holdPage();
    ModalA11y.onOpened(root.id);
    return new Promise(function (resolve) { settle = resolve; });
  }

  function close(address) {
    if (!isOpen) return;
    isOpen = false;
    root.classList.remove('is-open');
    root.classList.add('is-closing');
    panel.classList.remove('is-dragged');
    panel.style.transform = '';
    ModalA11y.onClosed(root.id);
    letGo();
    hideTimer = setTimeout(function () {
      root.hidden = true;
      root.classList.remove('is-closing');
    }, reduced.matches ? 0 : EXIT_MS);
    settle(address);
  }

  function later() {
    if (!isOpen || busy) return;
    answered();
    close(null);
  }

  ModalA11y.register(root.id, later);
  root.addEventListener('click', function (e) {
    if (e.target.closest('[data-ep-later]')) later();
    var sw = e.target.closest('.tog[data-choice]');
    if (sw && !sw.disabled) setSwitch(sw, !sw.classList.contains('on'));
  });
  input.addEventListener('input', function () {
    if (input.getAttribute('aria-invalid') === 'true') say('');
  });

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    if (busy) return;
    var email = input.value.trim();
    var wrong = !email ? 'Enter your email address, or choose Not now.'
      : !EMAIL.test(email) ? 'That doesn’t look like an email address.' : '';
    if (wrong) { say(wrong); input.focus(); return; }
    say('');
    setBusy(true);
    var choices = {};
    switches.forEach(function (b) { choices[b.getAttribute('data-choice')] = b.classList.contains('on'); });
    MM.reauth.run(function () {
      return MM.api.patch('/api/users/me/email', { email: email });
    }, {
      title: 'Confirm it’s you',
      descText: 'Enter your mediaman password to add your email.',
      confirmLabel: 'Continue',
    }).then(function () {
      answered();
      return MM.api.patch('/api/users/me/notifications', choices).then(
        function () { return true; },
        function () { return false; }
      );
    }).then(function (chosen) {
      setBusy(false);
      close(email);
      delete MM.emailPrompt;
      document.dispatchEvent(new CustomEvent('mm:email-added', { detail: email }));
      if (chosen) UIFeedback.toast('We’ll email you at ' + email, { variant: 'success' });
      else UIFeedback.error('Your email is saved, but not which emails you want. Choose them in Profile.');
    }, function (err) {
      setBusy(false);
      if (!isOpen) return;
      input.focus();
      if (err && err.error === 'reauth_cancelled') return;
      say(MM.api.messageOf(err, 'Couldn’t save. Try again.'));
    });
  });

  // On a phone the sheet is pulled down by its handle, as Not now.
  (function () {
    var grab = root.querySelector('.ep__grab');
    var y0 = null;
    var dy = 0;
    var t0 = 0;
    grab.addEventListener('pointerdown', function (e) {
      if (busy) return;
      y0 = e.clientY; dy = 0; t0 = e.timeStamp;
      grab.setPointerCapture(e.pointerId);
      panel.classList.add('is-dragged');
    });
    grab.addEventListener('pointermove', function (e) {
      if (y0 === null) return;
      dy = Math.max(0, e.clientY - y0);
      panel.style.transform = 'translateY(' + dy + 'px)';
    });
    function end(e) {
      if (y0 === null) return;
      y0 = null;
      var flung = dy / Math.max(1, e.timeStamp - t0) > 0.5;
      panel.classList.remove('is-dragged');
      if (dy > 90 || (flung && dy > 30)) later();
      else panel.style.transform = '';
    }
    grab.addEventListener('pointerup', end);
    grab.addEventListener('pointercancel', end);
  })();

  window.MM.emailPrompt = { open: open };

  // After the page's own scripts have run, so nothing they do on load takes the focus from it.
  if (root.getAttribute('data-due') === 'true') {
    document.addEventListener('DOMContentLoaded', function () { open(); });
  }
})();
