/**
 * Profile pane — its hub, the change-password and notification-settings views, the lists of sign-ins and TVs, and the
 * use of the person's history by the AI. Typing left in the email or password view is guarded.
 *
 * Requires: core/api.js (MM.api), core/dom.js (MM.dom), core/reauth.js (MM.reauth),
 * settings/rows.js (MM.settings.rows), password-form.js (MM.password), ui-feedback.js (UIFeedback),
 * watch/you.js (MM.you); downloading.js (MM.downloading) where it is on the page.
 */
(function () {
  'use strict';

  // `what` ends the sentence that asks who you are. The Plex card asks only where it is due.
  function confirmed(what, action) {
    function tell() { document.dispatchEvent(new Event('mm:reauth')); }
    var run = MM.reauth.run(action, { what: what });
    run.then(tell, tell);
    return run;
  }

  // Not `disabled`: that would drop the focus, which the password dialog returns to its button.
  // With `keepWidth` the words are for a screen reader, so what is beside the button does not move.
  function setBusy(button, words, keepWidth) {
    if (words) {
      var width = button.offsetWidth;
      button.setAttribute('aria-disabled', 'true');
      if (button._label === undefined) button._label = button.textContent;
      button.textContent = '';
      var spinner = document.createElement('span');
      spinner.className = 'btn-spinner';
      spinner.setAttribute('aria-hidden', 'true');
      button.appendChild(spinner);
      if (keepWidth) {
        button.style.width = width + 'px';
        button._name = button.getAttribute('aria-label');
        button.setAttribute('aria-label', words);
      } else {
        button.appendChild(document.createTextNode(words));
      }
    } else {
      button.removeAttribute('aria-disabled');
      button.style.width = '';
      if (button._name) button.setAttribute('aria-label', button._name);
      if (button._label !== undefined) button.textContent = button._label;
    }
  }
  function isBusy(button) { return button.getAttribute('aria-disabled') === 'true'; }

  // Within the view, the one thing in the pane that scrolls; a status may wrap under the foot that stays.
  function reveal(result) { result.scrollIntoView({ block: 'nearest' }); }

  // Say an answer in a status, which the new words may make taller.
  function answer(result, scope, text, tone) {
    var there = MM.dom.stillAt(result, scope);
    result.className = 'me-msg ' + tone;
    result.textContent = text;
    if (there) reveal(result);
  }

  function done(text) { UIFeedback.toast(text, { variant: 'success' }); }

  // What a row of the hub says of the view it opens.
  function rowSays(row, text) { row.querySelector('[data-row-value]').textContent = text; }

  // Said to a screen reader; the button shows it to everyone else.
  function working(result, text) {
    result.className = 'sr-only';
    result.textContent = text;
  }

  // What saving a new password will do, and what it did. `others` and `tvs` are how many there are.
  function willSignOut(others, tvs) {
    var what = [];
    if (others) what.push(others === 1 ? 'your other device' : 'your ' + others + ' other devices');
    if (tvs) what.push(tvs === 1 ? 'your TV' : 'your ' + tvs + ' TVs');
    return what.length ? 'Signs out ' + what.join(' and ') + '.' : 'You have no other device to sign out.';
  }
  function signedOut(others, tvs) {
    var what = [];
    if (others) what.push((others === 1 ? 'Your other device was' : 'Your ' + others + ' other devices were') + ' signed out');
    if (tvs) what.push((others ? 'your ' : 'Your ') + (tvs === 1 ? 'TV was' : tvs + ' TVs were') + ' unpaired');
    return what.length ? what.join(', and ') + '.' : 'You had no other device to sign out.';
  }

  // `devices.others()` and `devices.tvs()` are what the lists below hold, null where they did not load.
  // Returns whether anything is typed, what empties the form, and what says afresh what a new password signs out.
  function initPassword(devices) {
    var form = document.getElementById('account-password-form');
    var sub = document.getElementById('account-password-sub');
    var live = document.getElementById('account-password-live');
    var none = { typed: function () { return false; }, clear: function () {}, sayDevices: function () {}, opened: function () {} };
    if (!form || !sub || !live) return none;
    var submit = form.querySelector('[type="submit"]');
    var row = document.getElementById('account-open-password');
    var changed = document.getElementById('account-password-changed');
    if (changed) {
      changed.textContent = MM.dom.day(changed.getAttribute('datetime'));
      if (row) rowSays(row, 'Changed ' + changed.textContent);
    }
    // Its script did not load: the rest of the pane works without it.
    if (!MM.password) {
      submit.disabled = true;
      return none;
    }
    var effect = sub.lastElementChild;
    var unknown = effect.textContent;
    var fresh = false;

    var pw = MM.password.form(form, { send: send, hold: true });

    function sayDevices() {
      if (fresh) return;
      var others = devices.others(), tvs = devices.tvs();
      effect.textContent = others && tvs !== null ? willSignOut(others.length, tvs) : unknown;
    }

    // This device and those that go out with the change, as many as there is room for.
    function deviceRow() {
      var others = devices.others();
      var tvs = devices.tvs();
      if (!others || tvs === null || !(others.length + tvs)) return null;
      var line = el('div', 'pwd-dev-row');
      line.setAttribute('aria-hidden', 'true');
      function add(icon, cls) { line.appendChild(el('span', 'pwd-dev-i' + cls)).appendChild(MM.dom.icon(icon)); }
      add(devices.here(), ' is-here');
      var total = others.length + tvs;
      var room = total > 5 ? 4 : total;
      var sets = Math.min(tvs, Math.max(room - others.length, total > 5 ? 1 : 0));
      others.slice(0, room - sets).forEach(function (label) { add(deviceIcon(label), ''); });
      for (var i = 0; i < sets; i++) add('i-tv', '');
      if (total > room) line.appendChild(el('span', 'pwd-dev-n', '+' + (total - room)));
      return line;
    }

    function send(values) {
      reveal(pw.submit);
      confirmed('change it', function () {
        return MM.api.post('/api/users/change-password', { old_password: values.old, new_password: values.pw });
      }).then(function (data) { saved(data || {}); }, function (err) { refused(values, err); });
    }

    function saved(data) {
      var words = signedOut(data.signed_out, data.unpaired.length);
      pw.forget();
      fresh = true;
      live.textContent = 'Password changed. ' + words;
      sub.textContent = '';
      var now = sub.appendChild(el('span', 'is-fresh'));
      now.appendChild(MM.dom.icon('i-check'));
      now.appendChild(document.createTextNode('Changed just now.'));
      sub.appendChild(document.createTextNode(' '));
      sub.appendChild(el('span', '', words));
      sub.classList.remove('is-new');
      void sub.offsetHeight;
      sub.classList.add('is-new');
      if (row) rowSays(row, 'Changed just now');
      MM.password.celebrate(form.parentNode, form, 'Password changed', words, deviceRow()).then(function (undo) {
        // Long enough to be read before the form is back, empty.
        setTimeout(function () {
          var held = MM.dom.focusStillIn(form.parentNode);
          devices.reload();
          undo();
          pw.reset();
          if (held) pw.old.focus({ preventScroll: true });
        }, 2000);
      });
    }

    function refused(values, err) {
      pw.free();
      var code = err && err.error;
      if (code === 'reauth_cancelled') return;
      var there = MM.dom.stillAt(pw.submit, form);
      var text = MM.api.messageOf(err, 'Something went wrong. Try again.');
      if (code === 'wrong_password') pw.refuse(pw.old, text, !there);
      else if (code === 'weak_password' || code === 'same_password') {
        pw.refuseNew(values.pw, text, err.issues, err.data && err.data.rules, !there);
      } else pw.refuseWhole(text, !there);
    }

    return {
      typed: function () { return Boolean(pw.old.value || pw.fresh.value); },
      clear: function () { if (!pw.isBusy()) pw.reset(); },
      sayDevices: sayDevices,
      opened: function () { if (!pw.isBusy() && form.isConnected) pw.old.focus({ preventScroll: true }); },
    };
  }

  var NOTIFY_URL = '/api/users/me/notifications';
  var NOT_SAVED = 'Couldn’t save that. Try again.';

  // The notification switches, each saved as it is flipped; `row` is the hub's, which says how many are on.
  // Returns what the email form calls when the address is saved.
  function initNotify(row) {
    var group = document.getElementById('account-notify');
    var why = document.getElementById('account-notify-why');
    var saved = document.getElementById('account-notify-saved');
    var sub = document.getElementById('account-email-sub');
    var input = document.getElementById('account-email');
    if (!group || !why || !saved || !input) return { addressChanged: function () {}, shownAgain: function () {}, reread: function () {} };
    var switches = [].slice.call(group.querySelectorAll('[data-notify]'));
    var hasEmail = Boolean(input.defaultValue);
    var timer = 0;
    var asked = 0; // requests sent; an older answer may not overwrite a newer one
    var applied = 0;

    function on(button) { return button.getAttribute('aria-checked') === 'true'; }
    function draw(button, wanted) {
      button.classList.toggle('on', wanted);
      button.setAttribute('aria-checked', String(wanted));
    }
    function summary() {
      if (!hasEmail) return why.hasAttribute('data-no-address') ? 'No email' : 'Add an email';
      var n = switches.filter(on).length;
      return n === switches.length ? 'All on' : n === 0 ? 'All off' : n + ' of ' + switches.length + ' on';
    }
    function tell() {
      if (row) rowSays(row, summary());
      group.classList.toggle('is-off', !hasEmail);
      why.textContent = hasEmail ? 'Each one saves as you switch it.' :
        why.hasAttribute('data-no-address') ? 'These go to your email.' : 'Add an email to get these.';
      // An admin is told where the day of the weekly email is set instead.
      if (hasEmail && why.hasAttribute('data-admin')) {
        why.textContent = 'When the weekly email goes out is set in ';
        why.appendChild(el('a', 'yo-link', 'Email', { href: '/?you=settings/email' }));
        why.appendChild(document.createTextNode('.'));
      }
      if (sub && sub.hasAttribute('data-live')) {
        sub.textContent = hasEmail ? 'Where your emails go.' : 'Add the address you want these sent to.';
      }
    }
    function flash() {
      saved.lastElementChild.textContent = 'Saved';
      saved.classList.add('is-shown');
      clearTimeout(timer);
      timer = setTimeout(function () {
        saved.classList.remove('is-shown');
        saved.lastElementChild.textContent = '';
      }, 1800);
    }
    function take(data) {
      switches.forEach(function (b) {
        if (!isBusy(b)) draw(b, hasEmail && data[b.getAttribute('data-notify')] === true);
        b.disabled = !hasEmail;
      });
      tell();
    }
    // An answer newer than every one applied is the whole state; an older one, arriving late,
    // says only its own switch, so it cannot undo a newer one.
    function answer(mine, data) {
      if (mine > applied) {
        applied = mine;
        take(data);
        return;
      }
      return false;
    }

    switches.forEach(function (button) {
      button.addEventListener('click', function () {
        if (button.disabled || isBusy(button)) return;
        var was = on(button);
        var key = button.getAttribute('data-notify');
        var body = {};
        body[key] = !was;
        var mine = ++asked;
        button.setAttribute('aria-disabled', 'true');
        draw(button, !was);
        tell();
        MM.api.patch(NOTIFY_URL, body).then(function (data) {
          button.removeAttribute('aria-disabled');
          if (answer(mine, data) === false) {
            draw(button, hasEmail && data[key] === true);
            tell();
          }
          flash();
        }, function (err) {
          button.removeAttribute('aria-disabled');
          draw(button, was);
          tell();
          UIFeedback.error(MM.api.messageOf(err, NOT_SAVED));
        });
      });
    });

    function reread() {
      var mine = ++asked;
      MM.api.get(NOTIFY_URL).then(function (data) { answer(mine, data); }, function () { /* The switches stay. */ });
    }

    return {
      reread: reread,
      // The address was saved: the switches come on for a person who had none, with what the server holds.
      // A web address saved in Settings since lifts what this pane says of there being none.
      shownAgain: function () {
        if (!sub || !why.hasAttribute('data-no-address')) return;
        window.fetch('/pane/profile', { credentials: 'same-origin' }).then(function (res) {
          return res.ok && !res.redirected ? res.text() : '';
        }).then(function (html) {
          var now = new DOMParser().parseFromString(html, 'text/html');
          var note = now.getElementById('account-email-sub');
          var still = now.getElementById('account-notify-why');
          if (!note || !still || still.hasAttribute('data-no-address')) return;
          sub.textContent = '';
          Array.prototype.slice.call(note.childNodes).forEach(function (n) { sub.appendChild(n); });
          sub.toggleAttribute('data-live', note.hasAttribute('data-live'));
          why.removeAttribute('data-no-address');
          tell();
        }).catch(function () { /* The note stays as the page had it. */ });
      },
      addressChanged: function (email) {
        var had = hasEmail;
        hasEmail = Boolean(email);
        switches.forEach(function (b) { b.disabled = !hasEmail; });
        tell();
        if (had || !hasEmail) return;
        var mine = ++asked;
        MM.api.get(NOTIFY_URL).then(function (data) { answer(mine, data); }, function () { /* The switches stay as the page had them. */ });
      },
    };
  }

  // Returns whether the field differs from what is saved, and what puts it back.
  function initEmail(notify) {
    var form = document.getElementById('account-email-form');
    var input = document.getElementById('account-email');
    var submit = document.getElementById('account-submit-email');
    var result = document.getElementById('account-email-result');
    if (!form || !input || !submit || !result) return { changed: function () { return false; }, undo: function () {}, reread: function () {} };
    var head = document.getElementById('account-head-email');
    var saved = input.defaultValue;
    var wait = document.getElementById('account-email-pending');
    var waitTo = document.getElementById('account-email-pending-to');
    var resend = document.getElementById('account-email-resend');
    var cancel = document.getElementById('account-email-cancel');

    function changed() { return input.value.trim() !== saved; }

    function say(text, tone) {
      result.className = 'me-msg' + (tone ? ' ' + tone : '');
      result.textContent = text;
      input.setAttribute('aria-invalid', String(tone === 'err'));
    }

    // Save is there to press only for a change; a press it takes away leaves the focus in the field.
    // Safari does not focus a button on a press, so the focus may be on the panel the form sits in.
    function follow() {
      if (isBusy(submit)) return;
      var off = !changed();
      var at = document.activeElement;
      if (off && at && (at === submit || at === form.closest('.you__panel'))) input.focus({ preventScroll: true });
      submit.disabled = off;
    }

    function shown(email) {
      notify.addressChanged(email);
      if (!head) return;
      head.textContent = email;
      head.hidden = !email;
    }

    function refuse(text, there) {
      say(text, 'err');
      if (there) MM.dom.refuse(input, result);
    }

    // The new address that waits for its link; '' for none. The address in use stays in the field.
    function waiting(email) {
      if (!wait) return;
      waitTo.textContent = email;
      wait.hidden = !email;
    }

    // The two links of the waiting address are pressed one at a time, each saying it is at work.
    function waitBusy() { return isBusy(resend) || isBusy(cancel); }
    function waitHold(button, on) {
      if (on) button.setAttribute('aria-disabled', 'true');
      else button.removeAttribute('aria-disabled');
    }

    if (wait && waitTo && resend && cancel) {
      resend.addEventListener('click', function () {
        if (waitBusy()) return;
        var to = waitTo.textContent;
        waitHold(resend, true);
        working(result, 'Sending…');
        confirmed('send the link again', function () {
          return MM.api.post('/api/users/me/email/resend');
        }).then(function (data) {
          waitHold(resend, false);
          say('');
          waiting((data && data.pending) || to);
          done('Sent again to ' + ((data && data.pending) || to) + '.');
        }).catch(function (err) {
          waitHold(resend, false);
          say('');
          if (err && err.error === 'reauth_cancelled') return;
          if (err && err.error === 'nothing_pending') {
            waiting('');
            input.focus({ preventScroll: true });
          }
          UIFeedback.error(MM.api.messageOf(err, 'Couldn’t send it. Try again.'));
        });
      });

      cancel.addEventListener('click', function () {
        if (waitBusy()) return;
        waitHold(cancel, true);
        MM.api.delete('/api/users/me/email/pending').then(function () {
          waitHold(cancel, false);
          waiting('');
          input.focus({ preventScroll: true });
          done(saved ? 'Change cancelled. Your email stays ' + saved + '.' : 'Change cancelled.');
        }, function (err) {
          waitHold(cancel, false);
          UIFeedback.error(MM.api.messageOf(err, 'Couldn’t cancel it. Try again.'));
        });
      });
    }

    form.addEventListener('input', function () {
      if (isBusy(submit)) return;
      say('');
      follow();
    });

    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var email = input.value.trim();
      if (isBusy(submit)) return;
      if (!email) {
        refuse(saved ? 'An email address can be changed but not removed.' : 'Enter an email address.', true);
        return;
      }
      if (!changed()) return;
      if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
        refuse('That is not an email address.', true);
        return;
      }
      say('');
      setBusy(submit, 'Saving…');
      working(result, 'Saving…');
      reveal(submit);
      var first = !saved;
      confirmed('change your email', function () {
        return MM.api.patch('/api/users/me/email', { email: email });
      }).then(function (data) {
        setBusy(submit, '');
        say('');
        if (data && data.pending) {
          // Nothing changes until the link is opened: the field goes back to the address in use.
          input.value = saved;
          follow();
          waiting(data.pending);
          done('We’ve sent a link to ' + data.pending + '. Open it to finish the change.');
          return;
        }
        saved = email;
        follow();
        waiting('');
        shown(email);
        done(first ? 'We’ll email you at ' + email + '.' : 'Email saved.');
      }).catch(function (err) {
        setBusy(submit, '');
        say('');
        follow();
        if (err && err.error === 'reauth_cancelled') return;
        refuse(MM.api.messageOf(err, 'Couldn’t save. Try again.'), MM.dom.stillAt(submit, form));
      });
    });

    // The address and the one waiting for its link as they stand now; what is typed stays.
    function reread() {
      window.fetch('/pane/profile', { credentials: 'same-origin' }).then(function (res) {
        return res.ok && !res.redirected ? res.text() : '';
      }).then(function (html) {
        if (!html || isBusy(submit) || (resend && cancel && waitBusy())) return;
        var now = new DOMParser().parseFromString(html, 'text/html');
        var field = now.getElementById('account-email');
        var pending = now.getElementById('account-email-pending');
        if (!field || !pending) return;
        var typed = changed();
        saved = field.getAttribute('value') || '';
        if (!typed) input.value = saved;
        waiting(pending.hidden ? '' : now.getElementById('account-email-pending-to').textContent);
        follow();
        shown(saved);
      }).catch(function () { /* Stays as it is. */ });
    }

    // A reload may keep what was typed.
    follow();
    return {
      changed: changed,
      reread: reread,
      undo: function () {
        if (isBusy(submit)) return;
        input.value = saved;
        say('');
        follow();
      },
    };
  }

  function deviceIcon(label) {
    if (/ on (iPhone|Android)$/.test(label)) return 'i-phone';
    if (/ on iPad$/.test(label)) return 'i-tablet';
    if (/ on (macOS|ChromeOS)$/.test(label)) return 'i-laptop';
    if (/ on (Windows|Linux)$/.test(label)) return 'i-desktop';
    return 'i-globe';
  }

  var el = window.MM.dom.el;

  /* The Claude connections the person approved, each with a Revoke button, above the Connect Claude row. */
  function initConnections() {
    var section = document.getElementById('account-apps');
    var list = document.getElementById('account-apps-list');
    if (!section || !list) return { load: function () {} };
    var asked = 0;

    function since(iso) {
      var days = Math.round((new Date(Date.now()).setHours(0, 0, 0, 0) - new Date(iso).setHours(0, 0, 0, 0)) / 864e5);
      if (days <= 0) return 'today';
      if (days === 1) return 'yesterday';
      return days < 60 ? days + ' days ago' : MM.dom.day(iso);
    }

    function note(c) {
      var words = 'Connected ' + MM.dom.day(c.created_at);
      return words + ' · ' + (c.last_used_at ? 'Last used ' + since(c.last_used_at) : 'Never used');
    }

    function connectRow() { return list.querySelector('[data-claude-row]'); }

    // What the Connect row and the note say depends on whether anything is connected.
    function count() {
      var some = !!list.querySelector('.yo-apps__row');
      var name = list.querySelector('[data-claude-name]');
      if (name) name.textContent = some ? 'Connect another Claude' : 'Connect Claude';
      var why = section.querySelector('.yo-apps__note');
      if (why) why.hidden = !some;
    }

    function fill(c) {
      var row = el('div', 'yo-row yo-apps__row');
      row.appendChild(el('span', 'yo-row__ico', MM.dom.icon('i-globe')));
      row.appendChild(el('span', 'yo-row__label', [c.display_name, el('span', 'yo-row__sub', note(c))]));
      var button = el('button', 'btn btn--ghost btn--sm', 'Revoke');
      button.setAttribute('data-changes', '');
      button.type = 'button';
      button.setAttribute('aria-label', 'Revoke: ' + c.display_name);
      button.addEventListener('click', function () { revoke(c, row, button); });
      row.appendChild(button);
      return row;
    }

    function revoke(c, row, button) {
      if (isBusy(button)) return;
      UIFeedback.confirm({
        title: 'Revoke ' + c.display_name + '?',
        body: 'It is cut off at once. To get it back, connect it again.',
        confirmLabel: 'Revoke',
        confirmVariant: 'danger',
      }).then(function (yes) { if (yes && !isBusy(button)) cutOff(c, row, button); });
    }

    function cutOff(c, row, button) {
      setBusy(button, 'Revoking…', true);
      confirmed('disconnect ' + c.display_name, function () {
        return MM.api.delete('/api/account/connections/' + encodeURIComponent(c.public_id));
      }).then(function () {
        done('Disconnected ' + c.display_name + '.');
        row.inert = true;
        MM.settings.rows.leave(row, {
          focusSelector: '.btn',
          fallback: connectRow(),
          done: count,
        });
      }, function (err) {
        setBusy(button, '');
        if (err && err.error === 'reauth_cancelled') return;
        // Already gone elsewhere: the list is simply stale.
        if (err && err.error === 'not_found') { load(); return; }
        UIFeedback.error(MM.api.messageOf(err, 'Couldn’t disconnect that app. Try again.'));
      });
    }

    function load() {
      var mine = (asked += 1);
      // Where mediaman has no web address this answers 404, and there is nothing to list.
      return MM.api.get('/api/account/connections').then(function (data) {
        if (mine !== asked) return;
        list.querySelectorAll('.yo-apps__row').forEach(function (old) { old.remove(); });
        var before = connectRow();
        ((data && data.connections) || []).forEach(function (c) { list.insertBefore(fill(c), before); });
        count();
      }).catch(function () { /* The list stays as it was. */ });
    }

    load();
    return { load: load };
  }

  /* `told` runs as the list changes. Returns the function that loads it afresh, with the labels of the
     other devices on it (null where it did not load) and the icon of this one. */
  function initSessions(told) {
    var list = document.getElementById('account-sessions');
    var revoke = document.getElementById('account-revoke-others');
    var result = document.getElementById('account-revoke-result');
    var why = document.getElementById('account-revoke-why');
    if (!list || !revoke || !result) return { load: function () {}, count: function () { return null; }, others: function () { return null; }, here: function () { return 'i-globe'; } };
    /* The sign-ins on show by the same names as their rows. */
    var shown = {};
    /* The rows on show by the session each is of. */
    var rows = {};
    var loaded = false;
    /* Only the list asked for last is shown, without what was signed out since it was asked. */
    var asked = 0;
    var gone = {};

    function keyOf(s) { return s.current ? 'here' : s.public_id || s.created_at; }

    function nameOf(s) { return s.device_label || 'Signed in ' + MM.dom.dayTime(s.created_at); }

    function fill(row, s) {
      row.className = s.current ? 'dev here' : 'dev';
      row.textContent = '';
      var icon = el('span', 'dev-ico');
      icon.appendChild(MM.dom.icon(deviceIcon(s.device_label || '')));
      row.appendChild(icon);
      var text = el('div', 'me-txt');
      var name = el('div', 'me-lbl', nameOf(s));
      if (s.current) {
        name.appendChild(document.createTextNode(' '));
        name.appendChild(el('span', 'dev-here', 'This device'));
      }
      text.appendChild(name);
      // A line of its own, so it sits the same in every row, however long the name.
      if (s.remembered) text.appendChild(el('div', 'dev-tags')).appendChild(el('span', 'dev-here dev-kept', 'Kept signed in'));
      var dates = el('div', 'me-sub');
      // One line each, so every row stacks them, with a Sign out button beside it or none.
      function date(words, iso) {
        var line = dates.appendChild(el('div', '', words + ' '));
        line.appendChild(el('span', 'dev-date', MM.dom.dayTime(iso)));
      }
      date('Last active', s.last_used_at || s.created_at);
      if (s.device_label) date('Signed in', s.created_at);
      text.appendChild(dates);
      row.appendChild(text);
      if (s.current || !s.public_id) return;
      var button = el('button', 'btn btn--ghost btn--sm', 'Sign out');
      button.type = 'button';
      button.setAttribute('aria-label', 'Sign out: ' + nameOf(s));
      button.setAttribute('data-changes', '');
      button.addEventListener('click', function () { signOut(s, row, button); });
      row.appendChild(button);
    }

    function drop(key) {
      var row = rows[key];
      delete rows[key];
      delete shown[key];
      // A row on its way out takes no press.
      row.inert = true;
      MM.settings.rows.leave(row, { focusSelector: '.btn', fallback: list });
    }

    function tellAlone() {
      var alone = Object.keys(rows).length < 2;
      if (alone && document.activeElement === revoke) list.focus({ preventScroll: true });
      revoke.disabled = alone;
      why.hidden = !alone || Boolean(result.textContent);
      told();
    }

    function load() {
      var mine = asked += 1;
      return MM.api.get('/api/users/sessions').then(function (data) {
        if (mine !== asked) return;
        // A sign-in that ran out stays listed until it is next used.
        var live = data.sessions.filter(function (s) { return new Date(s.expires_at) > Date.now() && !gone[keyOf(s)]; });
        live.sort(function (a, b) { return Number(b.current || false) - Number(a.current || false); });
        if (!loaded) list.textContent = '';
        loaded = true;
        var still = {};
        live.forEach(function (s) {
          var key = keyOf(s);
          still[key] = true;
          shown[key] = s;
          if (!rows[key]) rows[key] = list.appendChild(el('li', ''));
          // A row being signed out keeps the button pressed.
          else if (rows[key].querySelector('[aria-disabled="true"]') || rows[key].contains(document.activeElement)) return;
          fill(rows[key], s);
        });
        Object.keys(rows).forEach(function (key) { if (!still[key]) drop(key); });
        tellAlone();
      }).catch(function () {
        if (mine !== asked) return;
        rows = {};
        shown = {};
        loaded = false;
        list.textContent = '';
        list.appendChild(el('li', 'dev dev--note', 'Couldn’t load your sign-ins. Reload the page to try again.'));
        // They can still be ended without being listed.
        revoke.disabled = false;
        why.hidden = true;
        told();
      }).then(function () {
        if (mine === asked) list.removeAttribute('aria-busy');
      });
    }

    function signOut(s, row, button) {
      if (isBusy(button)) return;
      UIFeedback.confirm({
        title: 'Sign out a device?',
        body: (s.device_label || 'It') + ' will need to sign in again.',
        confirmLabel: 'Sign out',
        confirmVariant: 'danger',
      }).then(function (yes) { if (yes && !isBusy(button)) end(s, row, button); });
    }

    function end(s, row, button) {
      setBusy(button, 'Signing out…', true);
      confirmed('sign out a device', function () {
        return MM.api.delete('/api/users/sessions/' + encodeURIComponent(s.public_id));
      }).then(function () {
        gone[keyOf(s)] = true;
        done('Signed out ' + nameOf(s) + '.');
        // The list may have been loaded afresh meanwhile, without it.
        if (rows[keyOf(s)] !== row) return;
        drop(keyOf(s));
        tellAlone();
      }, function (err) {
        setBusy(button, '');
        if (err && err.error === 'reauth_cancelled') return;
        UIFeedback.error(MM.api.messageOf(err, 'Couldn’t sign that device out. Try again.'));
      });
    }

    function say(text, tone) {
      result.className = 'me-msg' + (tone ? ' ' + tone : '');
      result.textContent = text;
    }

    revoke.addEventListener('click', function () {
      if (isBusy(revoke)) return;
      UIFeedback.confirm({
        title: 'Sign out other devices?',
        body: 'They will need to sign in again. This device stays signed in.',
        confirmLabel: 'Sign out',
        confirmVariant: 'danger',
      }).then(function (yes) { if (yes && !isBusy(revoke)) signOutOthers(); });
    });

    function signOutOthers() {
      setBusy(revoke, 'Signing out…');
      working(result, 'Signing out…');
      reveal(revoke);
      confirmed('sign out your other devices', function () {
        return MM.api.post('/api/users/sessions/revoke-others');
      }).then(function () {
        answer(result, revoke.parentNode, 'Signed out everywhere else.', 'ok');
        return load();
      }).then(function () {
        setBusy(revoke, '');
      }, function (err) {
        setBusy(revoke, '');
        if (err && err.error === 'reauth_cancelled') { say(''); return; }
        answer(result, revoke.parentNode, MM.api.messageOf(err, 'Couldn’t sign the others out. Try again.'), 'err');
      });
    }

    function listed() { return Object.keys(shown).map(function (key) { return shown[key]; }); }

    load();
    return {
      load: load,
      count: function () { return loaded ? listed().length : null; },
      others: function () {
        if (!loaded) return null;
        return listed().filter(function (s) { return !s.current; }).map(function (s) { return s.device_label || ''; });
      },
      here: function () {
        var here = listed().filter(function (s) { return s.current; })[0];
        return deviceIcon((here && here.device_label) || '');
      },
    };
  }


  /* The person's TVs and, for an admin, everyone else's. A list with no TV is not shown. `told` runs as
     the person's own change. Returns the function that loads them afresh, with how many of their own
     there are (null where they did not load). */
  function initTvs(told) {
    var mine = document.getElementById('account-tvs');
    var others = document.getElementById('account-tvs-all');
    if (!mine) return { load: function () {}, count: function () { return null; } };
    var known = false;
    var asked = 0;
    var gone = {};

    function namesOf(people) {
      return people.length > 1 ? people.slice(0, -1).join(', ') + ' and ' + people[people.length - 1] : people[0];
    }

    // Everyone else it is paired with, as the list gives them.
    function othersOn(tv) {
      return (tv.people || []).filter(function (who) { return who !== me; });
    }

    // One's own TV that others are paired with too goes on for them: one only leaves it.
    function leaves(tv) {
      return !(others && others.contains(tv.row)) && othersOn(tv).length > 0;
    }

    function stateOf(tv) {
      var seen = tv.on ? 'On now' : tv.last_seen_at ? 'Last seen ' + MM.dom.lately(tv.last_seen_at) : 'Not seen yet';
      var theirs = others && others.contains(tv.row);
      var withThem = othersOn(tv);
      if (theirs && withThem.length) return seen + '. Paired with ' + namesOf(withThem) + '.';
      if (withThem.length) return seen + '. Shared with ' + namesOf(withThem) + '.';
      return seen + '. Paired' + (theirs ? ' by ' + tv.owner : '') + ' ' + MM.dom.day(tv.paired_at) + '.';
    }

    function action(words, kind, tv, run) {
      var button = el('button', 'btn btn--' + kind + ' btn--sm', words);
      button.type = 'button';
      button.setAttribute('aria-label', words + ': ' + tv.name);
      button.setAttribute('data-changes', '');
      button.addEventListener('click', function () { if (!isBusy(button)) run(button); });
      return button;
    }

    function fill(tv) {
      var row = tv.row;
      row.textContent = '';
      var icon = el('span', 'dev-ico');
      icon.appendChild(MM.dom.icon('i-tv'));
      row.appendChild(icon);
      var text = el('div', 'me-txt');
      text.appendChild(el('div', 'me-lbl', tv.name));
      text.appendChild(el('div', 'me-sub', stateOf(tv)));
      row.appendChild(text);
      var acts = el('div', 'dev-acts');
      var rename = action('Rename', 'ghost', tv, function () { edit(tv); });
      acts.appendChild(rename);
      acts.appendChild(action(leaves(tv) ? 'Leave' : 'Unpair', 'ghost', tv, function (button) { unpair(tv, button); }));
      row.appendChild(acts);
      return rename;
    }

    function edit(tv) {
      var row = tv.row;
      row.textContent = '';
      var form = el('form', 'dev-edit');
      form.noValidate = true;
      var input = el('input', 'inp');
      input.value = tv.name;
      input.maxLength = 40;
      input.setAttribute('aria-label', 'TV name');
      input.autocomplete = 'off';
      var save = el('button', 'btn btn--primary btn--sm', 'Save');
      save.type = 'submit';
      save.setAttribute('data-changes', '');
      var cancel = el('button', 'btn btn--ghost btn--sm', 'Cancel');
      cancel.type = 'button';
      [input, cancel, save].forEach(function (node) { form.appendChild(node); });
      row.appendChild(form);
      MM.dom.placed(row);
      function shut() {
        if (isBusy(save)) return;
        var held = MM.dom.focusStillIn(row);
        var opener = fill(tv);
        MM.dom.placed(row);
        if (held) opener.focus({ preventScroll: true });
      }
      cancel.addEventListener('click', shut);
      form.addEventListener('keydown', function (e) {
        if (e.key !== 'Escape') return;
        // The pane is left as it is.
        e.preventDefault();
        shut();
      });
      input.addEventListener('input', function () { input.removeAttribute('aria-invalid'); });
      form.addEventListener('submit', function (e) {
        e.preventDefault();
        if (isBusy(save)) return;
        var name = input.value.trim();
        if (!name) { input.setAttribute('aria-invalid', 'true'); input.focus(); return; }
        if (name === tv.name) { shut(); return; }
        setBusy(save, 'Saving…', true);
        MM.api.patch('/api/tvs/' + tv.id, { name: name }).then(function (data) {
          setBusy(save, '');
          tv.name = data.tv.name;
          shut();
          done('Renamed to ' + tv.name + '.');
        }, function (err) {
          setBusy(save, '');
          if (err && err.status === 404) { drop(tv); UIFeedback.error(tv.name + ' is no longer paired.'); return; }
          UIFeedback.error(MM.api.messageOf(err, 'Couldn’t rename it. Try again.'));
        });
      });
      input.focus({ preventScroll: true });
      input.select();
    }

    function drop(tv) {
      gone[tv.id] = true;
      if (!tv.row.parentNode) return;
      var list = tv.row.parentNode;
      var section = list === mine.querySelector('.dev-list') ? mine : others;
      tv.row.inert = true;
      MM.settings.rows.leave(tv.row, {
        focusSelector: '.btn', fallback: list,
        done: function () {
          told();
          if (list.children.length) return;
          var held = MM.dom.focusStillIn(section);
          section.hidden = true;
          if (held) document.getElementById('account-sessions').focus({ preventScroll: true });
        },
      });
    }

    function unpair(tv, button) {
      var theirs = others && others.contains(tv.row);
      var sure = UIFeedback.confirm(theirs ? {
        title: 'Unpair ' + tv.name + '?',
        body: (othersOn(tv).length ? namesOf(othersOn(tv)) : tv.owner) + ' won’t be able to play on it until it is paired again.',
        confirmLabel: 'Unpair',
        confirmVariant: 'danger',
      } : leaves(tv) ? {
        title: 'Leave ' + tv.name + '?',
        body: namesOf(othersOn(tv)) + ' can still play on it. To use it again, pair it with a new code.',
        confirmLabel: 'Leave',
        confirmVariant: 'danger',
      } : {
        title: 'Unpair ' + tv.name + '?',
        body: 'It stops playing at once and is gone from everyone’s list. To use it again, pair it with a new code.',
        confirmLabel: 'Unpair',
        confirmVariant: 'danger',
      });
      sure.then(function (yes) {
        if (!yes || isBusy(button)) return;
        setBusy(button, leaves(tv) ? 'Leaving…' : 'Unpairing…', true);
        var stopped = '';
        // Asked now, not from the list: one's own film may have begun on it since.
        (leaves(tv) ? MM.api.get('/api/tvs/' + tv.id).then(function (data) {
          var p = data && data.tv && data.tv.play;
          if (p && p.mine && ['ended', 'failed'].indexOf(p.state) === -1) stopped = p.title;
        }, function () { /* Left all the same. */ }) : Promise.resolve()).then(function () {
          return MM.api.delete('/api/tvs/' + tv.id);
        }).then(function () { return true; }, function (err) {
          if (err && err.status === 404) return true;
          setBusy(button, '');
          UIFeedback.error(MM.api.messageOf(err, leaves(tv) ? 'Couldn’t leave it. Try again.' : 'Couldn’t unpair it. Try again.'));
          return false;
        }).then(function (ok) {
          if (!ok) return;
          if (MM.tvRemote) MM.tvRemote.drop(tv.id);
          drop(tv);
          done(leaves(tv) ? 'You left ' + tv.name + '. ' + (stopped ? stopped + ' stopped; your place is saved. ' : '') + namesOf(othersOn(tv)) + ' can still play on it.'
            : 'Unpaired. That TV now says it was signed out.');
        });
      });
    }

    function draw(section, tvs) {
      var list = section.querySelector('.dev-list');
      // A name being typed, or a press on its way, is left alone.
      if (list.querySelector('form') || list.querySelector('[aria-disabled="true"]')) return;
      var held = document.activeElement && list.contains(document.activeElement);
      list.textContent = '';
      tvs.forEach(function (tv) {
        tv.row = list.appendChild(el('li', 'dev dev--tv'));
        fill(tv);
      });
      section.hidden = !tvs.length;
      if (held) (tvs.length ? list : document.getElementById('account-sessions')).focus({ preventScroll: true });
    }

    function ask(coming, section, take) {
      var turn = asked;
      return coming.then(function (data) {
        if (turn !== asked) return;
        draw(section, data.tvs.filter(function (tv) {
          return !gone[tv.id] && (!take || take(tv));
        }));
        if (section !== mine) return;
        known = true;
        told();
      }, function () { /* A list that was not shown stays so. */ });
    }

    // *first*: as the page loads, when the TV bar has just asked for the person's own.
    function load(first) {
      asked += 1;
      ask((first && MM.tvRemote && MM.tvRemote.listed()) || MM.api.get('/api/tvs'), mine);
      if (others) ask(MM.api.get('/api/tvs/all'), others, function (tv) { return tv.kind === 'page' && tv.owner && (tv.people || [tv.owner]).indexOf(me) < 0; });
    }

    var me = mine.getAttribute('data-me');
    load(true);
    return {
      load: load,
      count: function () { return known ? mine.querySelector('.dev-list').children.length : null; },
    };
  }

  function initAi() {
    var section = document.getElementById('account-ai');
    var toggle = document.getElementById('account-history');
    var clear = document.getElementById('account-clear-searches');
    if (!section || !toggle || !clear) return function () {};
    var more = document.getElementById('account-history-more');
    if (more) MM.dom.fold(more, document.getElementById('account-history-more-toggle'));
    var HISTORY = '/api/search/assist/history';
    var on = false;
    var tonight = document.getElementById('account-tonight');

    function drawTonight(shown) {
      tonight.classList.toggle('on', shown);
      tonight.setAttribute('aria-checked', String(shown));
    }

    function draw(enabled) {
      toggle.classList.toggle('on', enabled);
      toggle.setAttribute('aria-checked', String(enabled));
    }

    function take(enabled) {
      on = enabled;
      draw(on);
    }

    function saved() {
      done(on ? 'The AI uses your history.' : 'The AI no longer uses your history.');
    }

    function read() {
      MM.api.get(HISTORY).then(function (data) {
        if (!isBusy(toggle)) take(Boolean(data.enabled));
        if (tonight && !isBusy(tonight)) drawTonight(data.tonight !== false);
        section.hidden = !data.available;
      }, function () { /* Stays as it is. */ });
    }
    read();

    toggle.addEventListener('click', function () {
      if (isBusy(toggle)) return;
      var wanted = !on;
      toggle.setAttribute('aria-disabled', 'true');
      draw(wanted);
      MM.api.put(HISTORY, { enabled: wanted }).then(function () {
        take(wanted);
        saved();
      }, function (err) {
        draw(on);
        // Where the answer was lost it may have been saved all the same.
        return MM.api.get(HISTORY).then(function (data) {
          take(Boolean(data.enabled));
        }, function () {}).then(function () {
          if (on === wanted) saved();
          else UIFeedback.error(MM.api.messageOf(err, 'Couldn’t save. Try again.'));
        });
      }).then(function () { toggle.removeAttribute('aria-disabled'); });
    });

    var auto = document.getElementById('account-auto');
    var drawAuto = function (enabled) {
      auto.classList.toggle('on', enabled);
      auto.setAttribute('aria-checked', String(enabled));
    };
    if (auto) {
      auto.addEventListener('click', function () {
        if (isBusy(auto)) return;
        var was = auto.getAttribute('aria-checked') === 'true';
        auto.setAttribute('aria-disabled', 'true');
        drawAuto(!was);
        MM.api.put(HISTORY, { auto: !was }).then(function () {
          // An open search asks, or waits for Return, as the new setting says.
          var ask = window.MMWatch && window.MMWatch.ask;
          if (ask && ask.load) ask.load();
        }, function (err) {
          drawAuto(was);
          UIFeedback.error(MM.api.messageOf(err, 'Couldn’t save. Try again.'));
        }).then(function () { auto.removeAttribute('aria-disabled'); });
      });
    }

    if (tonight) {
      tonight.addEventListener('click', function () {
        if (isBusy(tonight)) return;
        var was = tonight.getAttribute('aria-checked') === 'true';
        tonight.setAttribute('aria-disabled', 'true');
        drawTonight(!was);
        MM.api.put(HISTORY, { tonight: !was }).then(function () {
          // An open search shows, or leaves out, Tonight as the new setting says.
          var ask = window.MMWatch && window.MMWatch.ask;
          if (ask && ask.load) ask.load();
        }, function (err) {
          drawTonight(was);
          UIFeedback.error(MM.api.messageOf(err, 'Couldn’t save. Try again.'));
        }).then(function () { tonight.removeAttribute('aria-disabled'); });
      });
    }

    clear.addEventListener('click', function () {
      if (isBusy(clear)) return;
      UIFeedback.confirm({
        title: 'Clear your recent searches?',
        body: 'The phrases and answers the AI made for you go too.',
        confirmLabel: 'Clear',
        confirmVariant: 'danger',
      }).then(function (ok) {
        if (!ok) return;
        setBusy(clear, 'Clearing…', true);
        MM.api.delete('/api/search/assist/searches').then(function () {
          // With the question the search remembers for this tab.
          try { window.sessionStorage.removeItem('mm.watch.ask'); } catch (e) { /* storage blocked */ }
          done('Recent searches cleared.');
        }, function (err) {
          UIFeedback.error(MM.api.messageOf(err, 'Couldn’t clear them. Try again.'));
        }).then(function () { setBusy(clear, ''); });
      });
    });
    return read;
  }

  // How many sign-ins and TVs there are, on the hub's row of them.
  function devicesSay(sessions, tvs) {
    var n = sessions.count(), t = tvs.count();
    if (n === null) return '';
    return n + (n === 1 ? ' sign-in' : ' sign-ins') + (t ? '\u00a0\u00b7\u00a0' + t + (t === 1 ? ' TV' : ' TVs') : '');
  }

  function initLogout() {
    var form = document.getElementById('account-logout');
    if (!form) return;
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      // Already logging out: asking again would only stand a second confirm over the page leaving.
      if (document.documentElement.classList.contains('is-leaving')) return;
      UIFeedback.confirm({
        title: 'Sign out?',
        body: 'You will need to sign in again to come back.',
        confirmLabel: 'Sign out',
        confirmVariant: 'danger',
        leave: true,
      }).then(function (yes) { if (yes) window.MM.logOut(form, form.closest('.you__panel')); });
    });
  }

  /* The hub's tile of Settings, an admin's: how the services stood when Settings last checked them. The
     hub never checks a service itself: the checks share one rate limit with Settings.
     It is said again as the hub shows; the newest answer wins. */

  function initTiles() {
    var settings = document.getElementById('account-tile-settings');
    if (!settings) return function () {};
    var neutral = settings.textContent;
    var asked = 0;

    // From the pills Settings' own checks left in the page. A check refused for the rate limit, or not yet
    // answered, says nothing either way; with any such, or Settings not yet loaded, the tile keeps its line.
    // Nor is all connected while *missing*, what setup says downloading lacks, holds anything.
    function saySettings(missing) {
      var tones = {};
      Array.prototype.forEach.call(document.querySelectorAll('[data-conn]'), function (pill) {
        var tone = ['ok', 'err', 'off'].filter(function (t) { return pill.classList.contains(t); })[0] || 'unknown';
        // A service that answered and turned the key away is not one that does not answer.
        if (tone === 'err' && pill.classList.contains('is-refused')) tone = 'refused';
        tones[pill.getAttribute('data-conn')] = tone;
      });
      var known = Object.keys(tones).map(function (k) { return tones[k]; });
      var down = known.filter(function (t) { return t === 'err'; }).length;
      var refused = known.filter(function (t) { return t === 'refused'; }).length;
      var bad = down + refused;
      var keys = refused + (refused === 1 ? ' key refused' : ' keys refused');
      var text = down && refused ? down + ' not answering, ' + keys
        : refused ? keys
        : down ? (down === 1 ? '1 service is not answering' : down + ' services are not answering')
        : !known.length || known.indexOf('unknown') !== -1 ? neutral
        : known.indexOf('ok') === -1 ? 'No services are set up yet'
        : !missing ? neutral
        : missing.length ? 'Downloads aren’t set up yet'
        : 'Everything is connected';
      settings.textContent = text;
      settings.classList.toggle('is-bad', !!bad);
    }

    return function () {
      var me = ++asked;
      MM.api.get('/api/setup/state').then(function (state) {
        if (me === asked) saySettings((state.progress && state.progress.missing) || []);
      }, function () {
        // Setup unknown: a service that fails is still said, and nothing is said to be connected.
        if (me === asked) saySettings(null);
      });
    };
  }

  function start() {
    var root = document.querySelector('[data-you-group="profile"]');
    if (!root || !MM.dom.mount(root, 'account')) return;
    var devicesRow = document.getElementById('account-row-devices');
    var password = null;
    function told() {
      if (password) password.sayDevices();
      if (devicesRow) rowSays(devicesRow, devicesSay(sessions, tvs));
    }
    var sessions = initSessions(told);
    var tvs = initTvs(told);
    var apps = initConnections();
    password = initPassword({
      others: sessions.others, here: sessions.here, tvs: tvs.count,
      reload: function () {
        sessions.load();
        tvs.load();
      },
    });
    var notify = initNotify(document.getElementById('account-row-email'));
    var email = initEmail(notify);
    var tiles = initTiles();
    var ai = initAi();
    initLogout();

    // The first view shown comes with the lists just read above.
    var fresh = true;
    document.addEventListener('mm:you-shown', function (e) {
      if (!e.detail || e.detail.group !== 'profile') return;
      var justRead = fresh;
      fresh = false;
      // Mediaman answers again: what was read is read anew, and what is typed stays.
      if (e.detail.again) {
        apps.load();
        sessions.load();
        tvs.load();
        notify.reread();
        email.reread();
        ai();
        return;
      }
      if (!justRead) notify.shownAgain();
      if (e.detail.view === 'profile') {
        tiles();
        if (!justRead) apps.load();
      } else if (e.detail.view === 'profile/password') password.opened();
      else if (e.detail.view === 'profile/devices' && !justRead) {
        // A device signed in or a TV paired since is in the lists.
        sessions.load();
        tvs.load();
      }
    });

    MM.you.guard('profile', {
      dirty: function (from, to) {
        if (to === from) return false;
        return (from === 'profile/notifications' && email.changed()) || (from === 'profile/password' && password.typed());
      },
      discard: function () {
        email.undo();
        password.clear();
      },
      title: 'Discard what you typed?',
      body: 'Your email and password stay as they were.',
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
