/**
 * panel/pair.js — pairing a TV from the TVs page, in two steps in one dialog: the six numbers the
 * TV shows, then the two it shows once it has been asked. Left half way, the code is ended.
 *
 *   MM.panel.pair.open({address, paired(tv), find()})
 *
 * find() promises the TV paired since the dialog opened, or nothing.
 *
 * Needs core/api.js, core/dom.js and panel/parts.js.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.panel = MM.panel || {};

  var PAIR = '/api/tvs/pair';
  var LATER = 'Something went wrong. Try again.';
  var NEAR = 'Only if the TV is in front of you, type the two digits it shows now.';
  var RAN_OUT = 'The code ran out, so nothing was paired. The TV shows a new one: type it to try again.';
  var WHY = {
    wrong_code: 'That code isn’t right, or it has run out. Type the one on the TV now.',
    wrong_match: 'That wasn’t the number, so nothing was paired. The TV shows a new code: type it to try again.',
    too_many_tries: 'Too many wrong codes. Wait five minutes, then use a new code.',
    too_many_tvs: 'You have as many TVs as you can. Unpair one here, then try again.',
  };

  function open(how) {
    var el = MM.dom.el;
    var first = 'Open ' + how.address + ' on the TV, then type the six digits it shows.';
    var row = el('div', 'tv-code');
    var why = el('p', 'st-said', null, { role: 'alert' });
    var fields = [];
    var step = 1;
    var code = '';
    var busy = false;
    var closed = false;
    var timer = null;
    var sheet;
    var say;

    function digits(n) {
      fields = [];
      for (var i = 0; i < n; i++) {
        fields.push(el('input', 'gl-field', null, {
          type: 'text', inputmode: 'numeric', maxlength: '1', autocomplete: 'off', 'aria-label': 'Digit ' + (i + 1) + ' of ' + n,
          'aria-describedby': 'tv-say', 'data-changes': '', autofocus: i ? null : '',
        }));
      }
      row.style.setProperty('--n', n);
      row.replaceChildren.apply(row, fields);
    }

    function typed() { return fields.map(function (f) { return f.value; }).join(''); }

    function see() { sheet.ok.disabled = typed().length < fields.length; }

    function still(on) {
      busy = on;
      fields.forEach(function (f) { f.readOnly = on; });
    }

    function complain(words) {
      why.replaceChildren.apply(why, words ? [MM.dom.icon('i-triangle-exclamation'), document.createTextNode(words)] : []);
    }

    function stop() { MM.api.post(PAIR + '/stop', { code: code }).catch(function () { /* it runs out by itself */ }); }

    // Back to the first step, or on to the second.
    function show(n) {
      step = n;
      clearTimeout(timer);
      say.textContent = n === 1 ? first : NEAR;
      digits(n === 1 ? 6 : 2);
      sheet.ok.textContent = n === 1 ? 'Next' : 'Pair';
      see();
      fields[0].focus();
    }

    function ask(done) {
      code = typed();
      MM.api.post(PAIR + '/open', { code: code }).then(function (data) {
        done();
        still(false);
        if (closed) return stop();
        show(2);
        // The number lives no longer than its code.
        timer = setTimeout(function () {
          if (busy || closed) return;
          show(1);
          complain(RAN_OUT);
        }, data.expires_in_s * 1000);
      }, function (err) {
        done();
        still(false);
        if (closed) return;
        var kind = err && err.error;
        // A code that may still be good stays, to be sent again.
        if (WHY[kind]) digits(6);
        complain(WHY[kind] || MM.api.messageOf(err, LATER));
        see();
        fields[0].focus();
      });
    }

    function finish(done, tv) {
      done();
      step = 0;
      if (!closed) sheet.close();
      how.paired(tv);
    }

    function pair(done) {
      clearTimeout(timer);
      MM.api.post(PAIR, { code: code, match: typed() }).then(function (data) {
        finish(done, data.tv);
      }, function (err) {
        if (!err || err.error !== 'network_error') return unpaired(done, err);
        // With the answer lost, the list of TVs says whether it paired.
        how.find().then(function (tv) {
          if (tv) finish(done, tv);
          else unpaired(done, err);
        }, function () { unpaired(done, err); });
      });
    }

    function unpaired(done, err) {
      done();
      still(false);
      var kind = err && err.error;
      if (closed) {
        if (kind !== 'wrong_code' && kind !== 'wrong_match') stop();
        return;
      }
      // At this step a code that is gone has run out.
      show(1);
      complain(kind === 'wrong_code' ? RAN_OUT : WHY[kind] || MM.api.messageOf(err, LATER));
    }

    function submit() {
      if (busy || typed().length < fields.length) return false;
      complain('');
      still(true);
      var done = MM.parts.wait(sheet.ok, step === 1 ? 'Asking the TV…' : 'Pairing…');
      (step === 1 ? ask : pair)(done);
      return false;
    }

    digits(6);
    sheet = MM.parts.sheet({
      title: 'Pair a TV', text: first, ok: 'Next', body: [row, why],
      onClose: function () {
        closed = true;
        clearTimeout(timer);
        // One in the air is ended, or not, by its answer.
        if (step === 2 && !busy) stop();
      },
    }, submit);
    say = sheet.el.querySelector('p');
    say.id = 'tv-say';
    see();

    sheet.el.addEventListener('input', function (e) {
      var at = fields.indexOf(e.target);
      if (at < 0 || busy) return;
      e.target.value = e.target.value.replace(/\D/g, '').slice(-1);
      complain('');
      see();
      if (!e.target.value) return;
      if (fields[at + 1]) fields[at + 1].focus();
      else if (!sheet.ok.disabled) sheet.ok.focus();
    });
    sheet.el.addEventListener('keydown', function (e) {
      var at = fields.indexOf(e.target);
      if (e.key !== 'Backspace' || at < 1 || e.target.value || busy) return;
      e.preventDefault();
      fields[at - 1].value = '';
      fields[at - 1].focus();
      see();
    });
    sheet.el.addEventListener('paste', function (e) {
      var got = e.clipboardData.getData('text').replace(/\D/g, '').slice(0, fields.length);
      if (got.length < 2 || busy) return;
      e.preventDefault();
      fields.forEach(function (f, i) { f.value = got.charAt(i); });
      complain('');
      see();
      if (!sheet.ok.disabled) sheet.ok.focus();
    });
  }

  MM.panel.pair = { open: open };
})();
