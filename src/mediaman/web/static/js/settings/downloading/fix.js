/**
 * settings/downloading/fix.js — one field and one press inside a card, for what is wrong
 * there: a key, a password, an address or a folder.
 *
 *   D.fix(spec) → the <form>, ready to put in the card
 *   spec = {id, field: 'secret'|'url'|'path', label, value, help, submit, scheme, check, send}
 *
 * send(value) returns a Promise: of nothing once accepted, which clears the field, or of the
 * words for why not, which keeps what was typed. A rejection is said the same way, except a
 * password box that was closed. check(value) returns such words before anything is sent.
 *
 *   D.fix.split(address, whole) → {base_url, api_path, api_key} of a pasted API address, or
 *   null for an address to keep as it is; with `whole` any path is taken apart.
 *
 * Load after core.js; connect.js, which reads addresses, is used once a field is sent.
 */
(function () {
  'use strict';

  var D = MM.settings.downloading;
  var NO_ANSWER = 'mediaman didn’t answer. Nothing was changed.';

  var esc = D.esc;

  function split(address, whole) { return MM.settings.downloadingConnect.split(address, whole); }

  var CHECKS = {
    url: function (value) {
      // A pasted API address is taken apart as it is sent, its query with it.
      var parts = split(value);
      return MM.settings.downloadingConnect.badUrl(parts ? parts.base_url : value);
    },
    secret: function (value) { return value ? '' : 'It’s empty. Type or paste it here.'; },
    path: function (value) { return value.charAt(0) === '/' ? '' : 'Type the whole path, starting with a slash.'; }
  };

  function fix(spec) {
    var secret = spec.field === 'secret';
    var id = spec.id;
    var form = document.createElement('form');
    form.className = 'dlg-fix';
    form.setAttribute('novalidate', '');
    form.innerHTML = '<label class="fld-lbl" for="' + id + '">' + esc(spec.label) + '</label>' +
      '<div class="dlg-fix__line"><div class="inp-wrap' + (secret ? ' inp-secret' : '') + '">' +
      '<input class="inp" id="' + id + '" type="' + (secret ? 'password' : 'text') + '"' +
      (spec.field === 'url' ? ' inputmode="url"' : '') +
      ' autocomplete="' + (secret ? 'new-password' : 'off') + '" autocapitalize="off" spellcheck="false" aria-describedby="' + id + '-help">' +
      (secret ? '<span class="inp-secret-acts"><button type="button" class="inp-reveal" aria-label="Show ' + esc(spec.label) + '">Show</button></span>' : '') +
      '</div><button type="submit" class="btn btn--primary">' + esc(spec.submit) + '</button></div>' +
      '<p class="fld-sub" id="' + id + '-help">' + esc(spec.help || '') + '</p>';

    var wrap = form.querySelector('.inp-wrap');
    var input = form.querySelector('.inp');
    var button = form.querySelector('.btn');
    var help = form.querySelector('.fld-sub');
    var busy = false;
    input.value = spec.value || '';
    help.hidden = !spec.help;

    function say(why) {
      input.setAttribute('aria-invalid', 'true');
      help.textContent = why;
      help.hidden = false;
      help.classList.add('is-err');
      help.setAttribute('role', 'alert');
      input.focus();
      if (secret && input.select) input.select();
    }

    function unsay() {
      if (!input.hasAttribute('aria-invalid')) return;
      input.removeAttribute('aria-invalid');
      help.textContent = spec.help || '';
      help.hidden = !spec.help;
      help.classList.remove('is-err');
      help.removeAttribute('role');
    }

    function wait(on) {
      busy = on;
      input.readOnly = on;
      button.setAttribute('aria-disabled', String(on));
      button.innerHTML = on ? '<span class="btn-spinner" aria-hidden="true"></span>Checking…' : esc(spec.submit);
    }

    form.addEventListener('input', function () {
      unsay();
      wrap.classList.toggle('is-typed', !!input.value);
    });
    function addScheme() {
      var value = input.value.trim();
      if (spec.scheme && value && !/^[a-z]+:\/\//i.test(value)) input.value = spec.scheme + '://' + value;
    }
    form.addEventListener('change', addScheme);
    form.addEventListener('click', function (e) {
      var reveal = e.target.closest('.inp-reveal');
      if (!reveal) return;
      var hidden = input.type === 'password';
      input.type = hidden ? 'text' : 'password';
      reveal.textContent = hidden ? 'Hide' : 'Show';
    });
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (busy) return;
      // Here too: what was carried over into the field has had no change of its own.
      addScheme();
      var value = input.value.trim();
      var why = (spec.check || CHECKS[spec.field])(value);
      if (why) { say(why); return; }
      unsay();
      wait(true);
      spec.send(value).then(function (refused) {
        wait(false);
        if (refused) { say(refused); return; }
        input.value = '';
      }, function (err) {
        wait(false);
        if (err && err.error === 'reauth_cancelled') return;
        say(MM.api.messageOf(err, NO_ANSWER));
      });
    });
    return form;
  }

  fix.split = split;
  D.fix = fix;
})();
