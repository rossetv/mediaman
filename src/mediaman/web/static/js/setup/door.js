/**
 * setup/door.js — what stands before the setup list: the code from the log, the first account, and
 * the refusals that say why neither can be had from here.
 *
 *   MM.setup.door(state, done)  state: GET /api/setup/state for someone not signed in; done() once
 *                               the account is made and signed in
 *   MM.setup.refused(why, words)
 *
 * The code is kept in memory only, so a reload asks for it again.
 */
(function () {
  'use strict';

  var setup = window.MM.setup, ui = setup.ui, el = window.MM.dom.el;
  var LOGIN = '/login?next=%2Fsetup';
  var ADDRESS = 'http://<machine’s address>:<published port>';

  var REFUSALS = {
    closed: ['Setup has closed', 'It stays open for 30 minutes after mediaman starts. Restart mediaman, then use the new code in its log.', 'I’ve restarted it'],
    away: ['Open this at home', 'The first account can only be made from the network mediaman runs on, not through a proxy or tunnel.', 'Try again'],
    host: ['Use mediaman’s IP address', 'The first setup doesn’t open by name. Go to an address such as ' + ADDRESS + ', or add the name to MEDIAMAN_ALLOWED_HOSTS and restart mediaman.', 'Try again'],
    spent: ['This code no longer works', 'It was tried too many times. In a minute there’s a new one in mediaman’s log.', 'Enter the new code'],
    cookie: ['Your browser won’t keep you signed in', 'It refuses to over plain http. Open mediaman at its https address, or add this line, in place of the one of that name if there is one, in mediaman’s compose file and restart it.', 'Try again', 'MEDIAMAN_FORCE_SECURE_COOKIES: "false"'],
    taken: ['mediaman already has an account', 'Sign in with it to carry on. If that wasn’t you, stop mediaman, delete its mediaman-data volume and start again.', 'Sign in'],
    offline: ['Setup didn’t load', 'Something went wrong in mediaman.', 'Try again'],
  };

  function card() { return document.getElementById('fs-door'); }

  /* One question gives way to the next inside the same card. */
  function show(node, refusal) {
    var box = card();
    box.hidden = false;
    box.querySelector('.fs-card').classList.toggle('err-card', !!refusal);
    ui.swap(box.querySelector('.fs-door__in'), node, 1);
  }

  function land(node) { node.focus({ preventScroll: true }); }

  setup.refused = function (why, words) {
    var r = REFUSALS[why] || REFUSALS.offline;
    if (why === 'offline' && window.MM.reach.lost()) {
      var away = window.MM.reach.words();
      r = [away.title, away.line, r[2]];
      window.MM.reach.when(function () { window.location.reload(); }, true);
    }
    var node = el('div', 'fs-in');
    node.innerHTML = '<h1 class="err-title" tabindex="-1">' + r[0] + '</h1><p class="err-msg">' + ui.esc(words || r[1]) + '</p>' +
      (r[3] ? ui.copy(r[3], 'Copy the line') : '') +
      '<div class="err-actions"><button type="button" class="btn btn--primary btn--lg">' + r[2] + '</button></div>';
    node.querySelector('.err-actions button').addEventListener('click', function () {
      if (why === 'taken') window.location.assign(LOGIN);
      else window.location.reload();
    });
    show(node, true);
    land(node.querySelector('.err-title'));
  };

  /* A refusal the server answered with, where it is one; false where it is something else. */
  function turnedAway(err) {
    var why = err && err.data && err.data.error;
    if (!err || (err.status !== 403 && err.status !== 409) || !REFUSALS[why]) return false;
    setup.refused(why);
    return true;
  }

  /* As the server reads a code: capitals, no dashes or spaces, O as 0 and I or L as 1. */
  function meant(typed) { return typed.toUpperCase().replace(/[^A-Z0-9]/g, '').replace(/O/g, '0').replace(/[IL]/g, '1').slice(0, 8); }

  function askCode(done, why) {
    var node = el('form', 'fs-in', null, { novalidate: '' });
    node.innerHTML = '<h1 class="fs-h" tabindex="-1">Welcome</h1><p class="fs-lead">Enter the setup code from mediaman’s log.</p>' +
      '<div class="fs-code"><input class="fs-code__in" aria-label="Setup code, 8 letters and numbers" aria-describedby="fs-code-say" autocomplete="one-time-code" autocapitalize="characters" autocorrect="off" spellcheck="false" maxlength="12">' +
      '<div class="fs-code__cells" aria-hidden="true"><i></i><i></i><i></i><i></i><b></b><i></i><i></i><i></i><i></i></div></div>' +
      '<p class="fs-code__say" id="fs-code-say" role="status"></p>' +
      '<div class="fs-where"><span>To read the log, run this where mediaman runs:</span>' + ui.copy('docker logs mediaman', 'Copy the command') +
      '<span>In Docker Desktop or Portainer: Containers, mediaman, Logs.</span></div>';
    var wrap = node.querySelector('.fs-code'), input = node.querySelector('.fs-code__in'), said = node.querySelector('.fs-code__say');
    var cells = Array.prototype.slice.call(node.querySelectorAll('.fs-code__cells i'));
    /* The same eight are never sent twice running: a slip costs one try, not two. */
    var sent = '', sending = false;

    function draw() {
      var typed = input.value.toUpperCase().replace(/[^A-Z0-9]/g, '');
      var at = document.activeElement === input && !sending ? Math.min(typed.length, 7) : -1;
      cells.forEach(function (cell, i) {
        cell.textContent = typed[i] || '';
        cell.className = i === at ? 'is-at' : '';
      });
    }
    function bad(words) {
      wrap.classList.add('is-bad');
      input.setAttribute('aria-invalid', 'true');
      said.textContent = words;
    }
    function good() {
      wrap.classList.remove('is-bad');
      input.removeAttribute('aria-invalid');
      said.textContent = '';
    }
    /* Refused for a while: the field waits it out, counting down, then takes the next try. */
    function wait(seconds) {
      var left = Math.max(1, Math.ceil(seconds));
      sent = '';
      input.disabled = true;
      (function count() {
        if (!node.isConnected) return;
        if (left < 1) {
          input.disabled = false;
          input.value = '';
          good();
          land(input);
          draw();
          return;
        }
        bad('Too many tries. You can try again in ' + left + ' s.');
        left -= 1;
        setTimeout(count, 1000);
      })();
    }
    function check() {
      var code = meant(input.value);
      if (code.length < 8 || sending || code === sent) return;
      sent = code;
      sending = true;
      good();
      wrap.classList.add('is-busy');
      said.textContent = 'Checking…';
      draw();
      window.MM.api.post('/api/setup/code', { code: code }).then(function () {
        wrap.classList.remove('is-busy');
        wrap.classList.add('is-ok');
        said.textContent = '';
        setTimeout(function () { askAccount(code, done); }, ui.still() ? 0 : 280);
      }, function (err) {
        sending = false;
        wrap.classList.remove('is-busy');
        if (turnedAway(err)) return;
        var data = (err && err.data) || {};
        if (err && err.error === 'wrong_code') {
          var left = data.tries_left;
          bad('That isn’t the code.' + (typeof left !== 'number' ? '' : left < 1 ? ' No tries left this minute.' : ' ' + left + (left === 1 ? ' try' : ' tries') + ' left this minute.'));
          if (!ui.still() && wrap.animate) {
            wrap.animate([0, -7, 6, -4, 2, 0].map(function (x) { return { transform: 'translateX(' + x + 'px)' }; }), 320);
          }
          input.select();
        } else if (err && err.error === 'too_many_tries') {
          wait(data.retry_after || 60);
        } else {
          sent = '';
          bad(ui.say(err, 'Something went wrong. Try again.'));
        }
        draw();
      });
    }

    input.addEventListener('input', function () {
      if (wrap.classList.contains('is-bad')) good();
      draw();
      check();
    });
    ['focus', 'blur', 'keyup'].forEach(function (type) { input.addEventListener(type, draw); });
    node.addEventListener('submit', function (e) { e.preventDefault(); check(); });
    show(node);
    if (why) bad(why);
    land(input);
    draw();
  }

  function askAccount(code, done) {
    var node = document.getElementById('fs-account').content.firstElementChild.cloneNode(true);
    var user = node.querySelector('#su-user');
    function name() { return user.value.trim(); }
    show(node);
    var form = window.MM.password.form(node, {
      username: name,
      before: function () {
        if (name().length >= 3) return true;
        form.refuse(user, name() ? 'A user name is 3 characters or more.' : 'Choose a user name.');
        return false;
      },
      send: function (values) {
        window.MM.api.post('/api/setup/account', { code: code, username: name(), password: values.pw, remember: true }).then(function () {
          form.forget();
          done();
        }, function (err) {
          form.free();
          if (turnedAway(err)) return;
          var data = (err && err.data) || {};
          if (err.error === 'wrong_code' || err.error === 'spent') askCode(done, 'That code has changed. Enter the one in mediaman’s log now.');
          else if (err.error === 'weak_password') form.refuseNew(values.pw, 'Choose a stronger password.', err.issues, data.rules);
          else if (data.field === 'username') form.refuse(user, ui.say(err, 'Choose another user name.'));
          else if (err.error === 'too_many_tries') form.refuseWhole('Too many tries. Wait ' + (data.retry_after || 60) + ' s, then try again.');
          else form.refuseWhole(ui.say(err, 'Something went wrong. Try again.'));
        });
      },
    });
    land(ui.fine() ? user : node.querySelector('.fs-h'));
  }

  setup.door = function (state, done) {
    if (state.has_users) setup.refused('taken');
    else if (state.refused) setup.refused(state.refused);
    else if (!state.cookie_kept) setup.refused('cookie');
    else askCode(done);
  };
})();
