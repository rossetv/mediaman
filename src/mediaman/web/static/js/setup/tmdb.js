/**
 * setup/tmdb.js — the TMDB part: the Read Access Token, checked with TMDB before it is saved.
 */
(function () {
  'use strict';

  var MM = window.MM;
  var ui = MM.setup.ui;

  var API_PAGE = 'https://www.themoviedb.org/settings/api';
  /* TMDB's other key, which is not the one mediaman uses. */
  var SHORT_KEY = /^[0-9a-f]{32}$/i;
  /* This much arriving in one keystroke was pasted: a keyboard's clipboard key says it typed it. */
  var PASTED = 20;

  function why(err) {
    if (err.error === 'reauth_cancelled') return 'Not saved: confirm it’s you to save the token.';
    if (err.status === 429) return 'Too many tries in a row. Wait a minute, then try again.';
    if (String(err.error).indexOf('auth_failed') === 0) return 'TMDB didn’t accept this token. Copy all of it, from “eyJ” to the end.';
    if (err.error === 'network_error') return ui.say(err);
    return 'mediaman couldn’t reach TMDB. Check its internet connection, then press Enter to try again.';
  }

  function ask(body) {
    var check = null;
    function wire(form) {
      var input = form.querySelector('[name="tok"]');
      var box = form.querySelector('[data-field="tok"]');
      var help = box.querySelector('.fs-help');
      var forget = ui.draft(form, 'tmdb');
      var length = input.value.length, tried = '', busy = false, again = false, unasked = help.textContent;

      check = function (asked) {
        var token = input.value.trim();
        if (busy) { if (asked) again = true; return; }
        if (!token) {
          if (asked) ui.refuse(form, 'tok', 'Paste the token first.');
          return;
        }
        if (!asked && token === tried) return;
        tried = token;
        if (SHORT_KEY.test(token)) { select(); ui.refuse(form, 'tok', 'That’s the short API key. The one you need is called API Read Access Token.'); return; }
        if (token.length < 40) { ui.refuse(form, 'tok', 'That’s too short. The token is long and starts with eyJ.'); return; }
        send(token);
      };

      /* So that the next paste takes this one's place. Not from elsewhere: that would take the focus. */
      function select() { if (document.activeElement === input) input.select(); }

      function send(token) {
        var live = body.live(), typed = { tmdb_read_token: token };
        busy = true;
        again = false;
        select();
        box.classList.add('is-busy');
        input.removeAttribute('aria-invalid');
        help.classList.remove('is-bad');
        help.textContent = 'Checking with TMDB…';
        var saving = false;
        /* A key that slipped replaces the selected token too: only a paste or Enter counts as another. */
        function replaced() { return again && input.value.trim() !== token; }
        function over() {
          busy = false;
          box.classList.remove('is-busy');
        }
        /* The field holds another token by now: this answer is not shown. */
        function drop() {
          over();
          help.textContent = unasked;
          check(true);
        }
        var ask = { what: 'connect TMDB' };
        MM.reauth.run(function () { return MM.api.post('/api/settings/test/tmdb', typed); }, ask)
          .then(function () {
            if (replaced()) return;
            saving = true;
            return MM.reauth.run(function () { return MM.api.put('/api/settings', typed); }, ask);
          })
          .then(function () {
            if (replaced()) {
              /* This one is saved all the same: the page reads what is. */
              if (saving) body.ctx.reload().catch(function () {});
              drop();
              return;
            }
            forget();
            input.value = '';
            input.readOnly = true;
            input.setAttribute('placeholder', 'Saved');
            box.classList.remove('is-busy');
            box.classList.add('is-ok');
            help.textContent = 'TMDB accepts it.';
            /* The page reads its state again as the part is done. */
            if (live()) body.after(450, function () { body.done('Titles and posters are ready'); });
            else body.ctx.reload().catch(function () {});
          }, function (err) {
            if (replaced()) { drop(); return; }
            over();
            /* Keys that slipped over the selected token are not what was refused. */
            if (input.value && input.value.trim().length < 40) {
              input.value = token;
              forget();
            }
            if (live()) ui.refuse(form, 'tok', why(err));
          });
      }

      input.addEventListener('input', function (e) {
        var grew = input.value.length - length;
        length = input.value.length;
        /* Where the browser does not say what was done, one character more or less was typed. */
        var pasted = e.inputType ? /^insert(From|Replacement)/.test(e.inputType) || String(e.data || '').length >= PASTED
          : Math.abs(grew) !== 1;
        if (!pasted) return;
        if (busy) again = true;
        tried = '';
        /* After the page has cleared the field's last refusal, which this same event does. */
        body.after(0, check);
      });
      input.addEventListener('change', function () { check(); });
      /* A click drops the selection: a paste still replaces what was checked, not adds to it. */
      input.addEventListener('paste', function () { if (busy || input.value.trim() === tried) input.select(); });
    }
    return {
      lead: 'mediaman looks up every film and show at TMDB. It’s free, and nothing can be asked for without it.',
      html: '<ol class="fs-how"><li><span>Sign in to TMDB, or make a free account, and open its API page.</span>' +
        '<a class="btn btn--secondary btn--lg" href="' + API_PAGE + '" target="_blank" rel="noreferrer noopener">Open TMDB<span aria-hidden="true">↗</span><span class="sr-only"> in a new tab</span></a></li>' +
        '<li><span>Copy the <b>API Read Access Token</b>, the long one.</span></li><li class="fs-how__f">' +
        ui.field({ name: 'tok', label: 'Paste it here', type: 'password', help: 'It’s checked as soon as you paste it.' }) + '</li></ol>',
      wire: wire,
      submit: function () { check(true); },
    };
  }

  /* What the page's own check of the saved token says. */
  function verdict(check) {
    if (!check) return ui.msg('Checking the saved token', '', 'now');
    if (check.ok) return ui.msg('TMDB accepts the saved token', '', 'ok');
    return String(check.error || '').indexOf('auth_failed') === 0
      ? ui.msg('TMDB doesn’t accept the saved token', 'Replace it with a new one.')
      : ui.msg('mediaman couldn’t check the saved token', ui.esc(check.message || 'TMDB didn’t answer.'), 'warn');
  }

  /* A token is saved: whether TMDB still takes it. */
  function done(body) {
    return {
      html: '<div data-said></div>',
      acts: '<button type="button" class="btn btn--secondary btn--lg" data-go="ask" data-dir="1">Replace the token</button>',
      wire: function (form) {
        var said = form.querySelector('[data-said]'), drawn = '';
        body.watch(function (ctx) {
          var now = verdict(ctx.tmdb);
          if (now !== drawn) said.innerHTML = drawn = now;
        });
      },
    };
  }

  MM.setup.part('tmdb', {
    start: function (ctx) { return ctx.state.tmdb ? 'done' : 'ask'; },
    stages: { ask: ask, done: done },
  });
})();
