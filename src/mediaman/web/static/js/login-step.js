/**
 * The second step's own parts: the six boxes, the focus on a laptop, and the address's hash and the
 * page asked for, kept through its links and posts. login.js does the rest.
 *
 * Loaded after login.js at the end of <body>. Needs passkey-parts.js once the document is parsed.
 */
(function () {
  'use strict';

  var d = document;
  var page = d.querySelector('.login-page--signin');
  if (!page) return;

  Array.prototype.forEach.call(page.querySelectorAll('form'), function (f) {
    f.setAttribute('action', f.getAttribute('action') + window.location.hash);
  });

  Array.prototype.forEach.call(page.querySelectorAll('[data-next-link]'), function (link) {
    link.setAttribute('href', link.getAttribute('href') + window.location.hash);
  });

  var back = d.getElementById('step-back');
  var next = '';
  try { next = window.sessionStorage.getItem('mm.signin.next') || ''; } catch (e) { /* storage blocked */ }
  if (back && next) {
    var field = d.createElement('input');
    field.setAttribute('type', 'hidden');
    field.setAttribute('name', 'next');
    field.value = next;
    back.appendChild(field);
  }

  d.addEventListener('DOMContentLoaded', function () {
    var input = d.getElementById('code');
    if (!input) return;
    var form = page.querySelector('form.login-form');
    var root = d.getElementById('code-boxes');

    if (d.getElementById('login-refused') && input.getAttribute('aria-invalid')) {
      input.setAttribute('aria-describedby', 'login-refused');
    }

    if (root) {
      var boxes = window.MM.codes.boxes(root, { onFull: function () { form.requestSubmit(); } });
      // After login.js, which stops a post that cannot go.
      form.addEventListener('submit', function (e) {
        if (e.defaultPrevented) return;
        boxes.busy(true);
        // submit-guard.js lets the form go after as long.
        window.setTimeout(function () { boxes.busy(false); }, 10000);
      });
      window.addEventListener('pageshow', function (e) {
        if (!e.persisted) return;
        boxes.busy(false);
        boxes.clear();
      });
    }

    // On a phone the keyboard would cover the words.
    if (!input.disabled && window.matchMedia('(pointer: fine)').matches) input.focus();
  });
})();
