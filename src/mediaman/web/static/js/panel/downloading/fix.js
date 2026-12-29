/**
 * panel/downloading/fix.js — one field and one press for what is wrong, under the words that
 * say it: a key, a password, an address or a folder.
 *
 *   D.fix(spec) → the <form>
 *   spec = {id, field: 'secret'|'url'|'path', label, value, help, submit, scheme, send}
 *
 * send(value) returns a Promise: of nothing once accepted, which clears the field, or of the
 * words for why not, which keeps what was typed. A rejection is said the same way, except a
 * password box that was closed.
 *
 * Load after core.js.
 */
(function () {
  'use strict';

  var D = MM.panel.downloading;
  var NO_ANSWER = 'mediaman didn’t answer. Nothing was changed.';

  var esc = D.esc;

  var CHECKS = {
    url: function (value) {
      // A pasted API address is taken apart as it is sent, its query with it.
      var parts = MM.settings.downloadingConnect.split(value);
      return MM.settings.downloadingConnect.badUrl(parts ? parts.base_url : value);
    },
    secret: function (value) { return value ? '' : 'It’s empty. Type or paste it here.'; },
    path: function (value) { return value.charAt(0) === '/' ? '' : 'Type the whole path, starting with a slash.'; }
  };

  function fix(spec) {
    var secret = spec.field === 'secret';
    var id = spec.id;
    var form = document.createElement('form');
    form.className = 'dl-fix';
    form.setAttribute('novalidate', '');
    form.innerHTML = '<label for="' + id + '">' + esc(spec.label) + '</label>' +
      '<div class="dl-fix__line"><input class="inp" id="' + id + '" type="' + (secret ? 'password' : 'text') + '"' +
      (spec.field === 'url' ? ' inputmode="url"' : '') + ' data-changes autocomplete="' + (secret ? 'new-password' : 'off') +
      '" autocapitalize="off" spellcheck="false">' +
      (secret ? '<button type="button" class="gl-link" data-reveal aria-label="Show ' + esc(spec.label) + '">Show</button>' : '') +
      '<button type="submit" class="gl-btn gl-btn--main" data-changes>Check and save</button></div>' +
      (spec.help ? '<p class="dl-fix__help">' + esc(spec.help) + '</p>' : '');

    var input = form.querySelector('input');
    var button = form.querySelector('[type="submit"]');
    var busy = false;
    input.value = spec.value || '';

    form.addEventListener('click', function (e) {
      var reveal = e.target.closest('[data-reveal]');
      if (!reveal) return;
      var hidden = input.type === 'password';
      input.type = hidden ? 'text' : 'password';
      reveal.textContent = hidden ? 'Hide' : 'Show';
    });
    function addScheme() {
      var value = input.value.trim();
      if (spec.scheme && value && !/^[a-z]+:\/\//i.test(value)) input.value = spec.scheme + '://' + value;
    }
    form.addEventListener('change', addScheme);
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (busy) return;
      // Here too: what was carried over into the field has had no change of its own.
      addScheme();
      var value = input.value.trim();
      var why = CHECKS[spec.field](value);
      if (why) { D.refuse(input, why); return; }
      busy = true;
      input.readOnly = true;
      var done = MM.parts.wait(button, 'Checking…');
      function over() {
        busy = false;
        input.readOnly = false;
        done();
      }
      spec.send(value).then(function (refused) {
        over();
        if (refused) { D.refuse(input, refused); return; }
        input.value = '';
        input.removeAttribute('data-typed');
      }, function (err) {
        over();
        if (err && err.error === 'reauth_cancelled') return;
        D.refuse(input, MM.api.messageOf(err, NO_ANSWER));
      });
    });
    return form;
  }

  D.fix = fix;
})();
