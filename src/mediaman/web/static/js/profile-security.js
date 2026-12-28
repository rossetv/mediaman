/**
 * Security in the Profile pane (templates/_profile_security.html): the passkeys, two-step sign-in
 * and the recovery codes, and what the hub's Security row says.
 *
 * Requires: core/api.js (MM.api), core/dom.js (MM.dom), core/passkey.js (MM.passkey),
 * core/reauth.js (MM.reauth), passkey-parts.js (MM.codes), core/qr.js (MM.qr),
 * settings/rows.js (MM.settings.rows), ui-feedback.js (UIFeedback), watch/you.js (MM.you).
 */
(function () {
  'use strict';

  var ADDRESS = '/api/account/security';
  var PASSKEYS = '/api/account/passkeys';
  var TWO_STEP = '/api/account/two-step';
  var CODES = '/api/account/recovery-codes';
  var VIEW = 'profile/security';
  var TWO_VIEW = 'profile/security/two-step';
  var CODES_VIEW = 'profile/security/codes';
  var COPIED_MS = 1600;
  var UNREACHED = 'Couldn’t reach mediaman. Check your connection and try again.';
  var WRONG_CODE = 'That code isn’t right, or it has run out. Type the one your app shows now.';
  var NOT_ADDED = 'No passkey was added.';
  var LEFT_UNSAVED = 'Your recovery codes weren’t saved. Make new ones in Security to see a set.';
  // The refusals the server gives no words for.
  var WORDS = {
    already_made: 'This sign-in has already made its passkey. Sign out and in again to add another.',
    already_on: 'Two-step sign-in is already on.',
    codes_replaced: 'Those codes were replaced and no longer work. Use the newest ones, or make new ones.',
    not_found: 'That passkey is no longer there.',
    not_now: 'That can’t be done from this sign-in. Sign out and in again.',
    not_on: 'Two-step sign-in is already off.',
  };

  function words(err, fallback) {
    return WORDS[err && err.error] || MM.api.messageOf(err, fallback || UNREACHED);
  }

  function given(err) { return !!err && err.error === 'reauth_cancelled'; }

  function lastUsed(iso) {
    if (!iso) return 'never used';
    var midnight = function (at) { return new Date(at).setHours(0, 0, 0, 0); };
    var days = Math.round((midnight(Date.now()) - midnight(iso)) / 864e5);
    if (days <= 0) return 'used today';
    return days === 1 ? 'used yesterday' : 'last used ' + MM.dom.day(iso);
  }

  // The control takes no second press and keeps its size. A small one shows the spinner alone.
  function busy(button, saying, bare) {
    var kept = [].slice.call(button.childNodes);
    var name = button.getAttribute('aria-label');
    if (bare) button.style.width = button.offsetWidth + 'px';
    else button.style.minWidth = button.offsetWidth + 'px';
    button.setAttribute('aria-disabled', 'true');
    button.textContent = '';
    button.appendChild(MM.dom.el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }));
    if (bare) button.setAttribute('aria-label', saying);
    else button.appendChild(document.createTextNode(saying));
    return function () {
      button.removeAttribute('aria-disabled');
      button.style.width = button.style.minWidth = '';
      if (bare && name) button.setAttribute('aria-label', name);
      button.textContent = '';
      kept.forEach(function (node) { button.appendChild(node); });
    };
  }

  function isBusy(button) { return button.getAttribute('aria-disabled') === 'true'; }

  function start() {
    var root = document.querySelector('[data-you-group="profile"]');
    if (!root || !MM.dom.mount(root, 'security')) return;
    function byId(id) { return document.getElementById(id); }
    var list = byId('sec-keys');
    var add = byId('sec-add');
    var note = byId('sec-keys-note');
    var tog = byId('sec-two-tog');
    var fresh = byId('account-new-codes');
    var form = byId('sec-two-form');
    var turnOn = byId('sec-turn-on');
    var said = byId('sec-said');
    var codeRoot = byId('sec-code-boxes');
    var copyKey = byId('sec-key-copy');
    var codesBox = byId('sec-new-codes');
    var codesDone = byId('sec-codes-done');
    var codesList = byId('sec-codes-list');
    if (!list || !add || !form || !codesBox) return;
    var head = root.querySelector('.yo-name');
    var username = head ? head.getAttribute('title') : '';

    var data = null; // the server's last answer
    var view = null; // the view of Profile on show
    var asked = 0; // only the newest answer is drawn
    var naming = null; // the public_id of the passkey just made, whose row asks its name
    var secret = null; // two-step being turned on: {secret, uri}
    var shown = null; // recovery codes to show once: {id, codes, note, what}
    var sending = false;
    var boxes = MM.codes.boxes(codeRoot, { onFull: confirmCode });

    /* -- what is on show -- */

    function rowValue() {
      var row = document.querySelector('#account-row-security [data-row-value]');
      if (!row || !data) return;
      var n = data.site ? data.passkeys.length : 0;
      row.textContent = n ? n + (n === 1 ? ' passkey' : ' passkeys') : data.two_step ? 'Two-step on' : 'Password only';
    }

    function render() {
      if (!data) return;
      var admin = data.role !== 'viewer';
      var site = !!data.site;
      var works = MM.passkey.works();
      var listed = site ? data.passkeys : [];
      rowValue();
      // On show first: the name field takes the focus as its row is drawn.
      list.hidden = !listed.length;
      drawList(listed);
      var elsewhere = site && !data.at_site;
      add.hidden = !site || elsewhere || !works;
      var label = add.querySelector('[data-add-label]');
      if (label) label.textContent = listed.length ? 'Add another passkey' : 'Add a passkey';
      note.hidden = false;
      note.textContent = !site ? 'Passkeys need mediaman to have an https address.'
        : !works ? 'This browser can’t make a passkey. Open mediaman in another one to add it.'
        : admin ? 'Admins always sign in with a passkey, so one has to stay.'
        : 'Your face, fingerprint or screen lock instead of a password. It never needs a code.';
      if (elsewhere) sayElsewhere();

      byId('sec-two').hidden = admin && site;
      tog.classList.toggle('on', !!data.two_step);
      tog.setAttribute('aria-checked', String(!!data.two_step));
      byId('sec-two-sub').textContent = data.two_step
        ? 'On. Asks for a code after your password.' : 'Optional. Asks for a code after your password.';

      var left = data.codes_left;
      byId('sec-codes').hidden = admin ? !(site || data.two_step || left > 0) : !data.two_step;
      // Codes made and never said to be saved are counted all the same.
      var lost = left > 0 && !data.codes_saved;
      byId('sec-codes-left').textContent = lost ? 'Codes not saved'
        : !left ? 'No codes left' : left === 1 ? '1 code left' : left + ' codes left';
      byId('sec-codes-why').textContent = lost ? 'Make new ones, and save them this time.'
        : !left ? 'Make new ones, so you can always get back in.'
        : admin && site ? 'For when you’ve lost your passkeys.' : 'For when you don’t have your phone.';
    }

    // A passkey is made at one address only, so the note links to this same page there.
    function sayElsewhere() {
      var here = window.location;
      var link = MM.dom.el('a', 'yo-link', data.site, { href: data.origin + here.pathname + here.search + here.hash });
      note.textContent = 'Passkeys for mediaman are made at ';
      note.appendChild(link);
      note.appendChild(document.createTextNode('. Open it there.'));
    }

    function drawList(passkeys) {
      list.removeAttribute('aria-busy');
      // A name being typed, or a press on its way, is left alone.
      if (list.querySelector('form') || list.querySelector('[aria-disabled="true"]')) return;
      var held = document.activeElement && list.contains(document.activeElement);
      list.textContent = '';
      var ordered = passkeys.filter(function (p) { return p.this_device; })
        .concat(passkeys.filter(function (p) { return !p.this_device; }));
      // The name being asked for stands last, where its new row came in.
      ordered.sort(function (a, b) { return (a.public_id === naming) - (b.public_id === naming); });
      var focusName = null;
      ordered.forEach(function (p) {
        var row = list.appendChild(MM.dom.el('li', p.this_device ? 'dev here' : 'dev'));
        if (p.public_id === naming) focusName = nameForm(row, p);
        else fill(row, p);
      });
      if (focusName) focusName();
      else if (held) (passkeys.length ? list : add).focus({ preventScroll: true });
    }

    function fill(row, p) {
      row.textContent = '';
      row.appendChild(MM.dom.el('span', 'dev-ico pk-ico', MM.dom.icon('i-passkey')));
      var name = MM.dom.el('div', 'me-lbl', p.name);
      if (p.this_device) {
        name.appendChild(document.createTextNode(' '));
        name.appendChild(MM.dom.el('span', 'dev-here', 'Used for this sign-in'));
      }
      row.appendChild(MM.dom.el('div', 'me-txt', [
        name, MM.dom.el('div', 'me-sub', 'Added ' + MM.dom.day(p.added) + ', ' + lastUsed(p.last_used)),
      ]));
      if (!p.can_remove) return;
      var button = MM.dom.el('button', 'btn btn--ghost btn--sm', 'Remove', { type: 'button', 'aria-label': 'Remove: ' + p.name, 'data-changes': '' });
      button.addEventListener('click', function () { remove(p, row, button); });
      row.appendChild(button);
    }

    // Returns what puts the keyboard in the field, for once the row is in the page.
    function nameForm(row, p) {
      var box = MM.dom.el('form', 'dev-edit', null, { novalidate: '' });
      var input = MM.dom.el('input', 'inp', null, { 'aria-label': 'Passkey name', autocomplete: 'off', maxlength: '40' });
      input.value = p.name;
      var cancel = MM.dom.el('button', 'btn btn--ghost btn--sm', 'Cancel', { type: 'button' });
      var save = MM.dom.el('button', 'btn btn--primary btn--sm', 'Save', { type: 'submit', 'data-changes': '' });
      [input, cancel, save].forEach(function (node) { box.appendChild(node); });
      row.appendChild(box);

      function shut() {
        var held = MM.dom.focusStillIn(row);
        naming = null;
        box.remove();
        fill(row, p);
        MM.dom.placed(row);
        if (held) (row.querySelector('button') || add).focus({ preventScroll: true });
      }
      cancel.addEventListener('click', function () { if (!isBusy(save)) shut(); });
      box.addEventListener('keydown', function (e) {
        if (e.key !== 'Escape') return;
        // The pane is left as it is.
        e.preventDefault();
        if (!isBusy(save)) shut();
      });
      input.addEventListener('input', function () { input.removeAttribute('aria-invalid'); });
      box.addEventListener('submit', function (e) {
        e.preventDefault();
        if (isBusy(save)) return;
        var name = input.value.trim();
        if (!name) {
          input.setAttribute('aria-invalid', 'true');
          input.focus();
          return;
        }
        var done = busy(save, 'Saving…');
        MM.api.put(PASSKEYS + '/' + encodeURIComponent(p.public_id) + '/name', { name: name }).then(function () {
          done();
          p.name = name;
          shut();
          UIFeedback.toast('Saved as ' + name + '.', { variant: 'success' });
        }, function (err) {
          done();
          UIFeedback.error(words(err, 'Couldn’t save that. Try again.'));
          if (err && err.error === 'bad_name') input.setAttribute('aria-invalid', 'true');
          else if (err && (err.error === 'too_late' || err.error === 'not_found')) {
            shut();
            load();
          }
        });
      });
      return function () {
        MM.dom.placed(row);
        input.focus({ preventScroll: true });
        input.select();
      };
    }

    function load() {
      var mine = (asked += 1);
      return MM.api.get(ADDRESS).then(function (answer) {
        if (mine !== asked) return;
        data = answer;
        render();
      }, function () {
        if (mine !== asked || data) return;
        list.removeAttribute('aria-busy');
        list.textContent = '';
        list.appendChild(MM.dom.el('li', 'dev dev--note', UNREACHED));
      });
    }

    /* -- passkeys -- */

    add.addEventListener('click', function () {
      if (isBusy(add)) return;
      var done = busy(add, 'Adding…');
      var what = { what: 'add a passkey' };
      MM.reauth.run(function () { return MM.api.post(PASSKEYS + '/options'); }, what).then(function (ask) {
        return MM.passkey.make(ask.publicKey).then(function (credential) {
          return MM.reauth.run(function () {
            return MM.api.post(PASSKEYS, { id: ask.id, credential: credential });
          }, what);
        });
      }).then(function (made) {
        done();
        if (view === VIEW) naming = made.passkey.public_id;
        load();
      }, function (err) {
        done();
        if (given(err)) return;
        // The browser's own refusals carry no .error.
        if (err && err.exists) UIFeedback.error('There is already a passkey here for this account.');
        else UIFeedback.error(err && err.error ? words(err, NOT_ADDED) : NOT_ADDED);
      });
    });

    function remove(p, row, button) {
      if (isBusy(button)) return;
      var last = data.role === 'viewer' && data.passkeys.length === 1;
      UIFeedback.confirm({
        title: 'Remove the passkey on ' + p.name + '?',
        body: 'It will no longer sign you in; your ' + (last ? 'password' : 'other passkeys') +
          ' still will. Other browsers signed in with it are signed out.',
        confirmLabel: 'Remove',
        confirmVariant: 'danger',
      }).then(function (yes) {
        if (!yes || isBusy(button)) return;
        var done = busy(button, 'Removing…', true);
        MM.reauth.run(function () {
          return MM.api.delete(PASSKEYS + '/' + encodeURIComponent(p.public_id));
        }, { what: 'remove a passkey' }).then(function () {
          UIFeedback.toast('Removed the passkey on ' + p.name + '.', { variant: 'success' });
          // A row on its way out takes no press.
          row.inert = true;
          MM.settings.rows.leave(row, {
            focusSelector: '.btn', fallback: add,
            done: function () {
              if (!list.children.length) list.hidden = true;
              load();
            },
          });
        }, function (err) {
          done();
          if (given(err)) return;
          UIFeedback.error(words(err, 'Couldn’t remove it. Try again.'));
          if (err && err.error === 'not_found') load();
        });
      });
    }

    /* -- two-step -- */

    tog.addEventListener('click', function () {
      if (!data || isBusy(tog)) return;
      if (data.two_step) turnOff();
      else begin();
    });

    function hold(control) {
      control.setAttribute('aria-disabled', 'true');
      return function () { control.removeAttribute('aria-disabled'); };
    }

    function begin() {
      var done = hold(tog);
      MM.reauth.run(function () { return MM.api.post(TWO_STEP); }, { what: 'turn on two-step' }).then(function (started) {
        done();
        if (view !== VIEW) return;
        secret = started;
        MM.you.go(TWO_VIEW);
      }, function (err) {
        done();
        if (given(err)) return;
        UIFeedback.error(words(err));
        load();
      });
    }

    function turnOff() {
      UIFeedback.confirm({
        title: 'Turn off two-step sign-in?',
        body: 'Your password alone will sign you in.',
        confirmLabel: 'Turn off',
        confirmVariant: 'danger',
      }).then(function (yes) {
        if (!yes || isBusy(tog)) return;
        var done = hold(tog);
        MM.reauth.run(function () { return MM.api.delete(TWO_STEP); }, { what: 'turn off two-step' }).then(function () {
          done();
          load();
        }, function (err) {
          done();
          if (given(err)) return;
          UIFeedback.error(words(err));
          load();
        });
      });
    }

    function say(text) {
      said.textContent = text;
      said.hidden = !text;
    }

    function openTwoStep() {
      var key = secret.secret;
      byId('sec-key').textContent = key.replace(/(.{4})/g, '$1 ').trim();
      byId('sec-open-app').setAttribute('href', secret.uri);
      var qr = byId('sec-qr');
      qr.innerHTML = MM.qr.svg(secret.uri, 'QR code');
      var picture = qr.querySelector('svg');
      if (picture) {
        // The white box around it is the quiet margin, so the picture drops its own.
        var side = Number(picture.getAttribute('viewBox').split(' ')[2]) - 8;
        picture.setAttribute('viewBox', '4 4 ' + side + ' ' + side);
      }
      qr.hidden = !picture;
      sending = false;
      boxes.busy(false);
      boxes.off(false);
      boxes.clear();
      turnOn.disabled = false;
      say('');
      form.hidden = false;
    }

    function closeTwoStep() {
      secret = null;
      form.hidden = true;
      byId('sec-qr').textContent = '';
      byId('sec-key').textContent = '';
      byId('sec-open-app').removeAttribute('href');
    }

    function confirmCode(digits) {
      if (sending) return;
      sending = true;
      say('');
      boxes.busy(true);
      var done = busy(turnOn, 'Turning on…');
      MM.reauth.run(function () {
        return MM.api.post(TWO_STEP + '/confirm', { code: digits });
      }, { what: 'turn on two-step' }).then(function (answer) {
        done();
        sending = false;
        if (data) data.two_step = true;
        if (view !== TWO_VIEW) {
          UIFeedback.toast(LEFT_UNSAVED, { variant: 'info' });
          load();
          return;
        }
        shown = {
          id: answer.id,
          codes: answer.codes,
          note: 'Two-step is on. If you lose your phone, one of these gets you in instead. Each works once.',
          what: 'turn on two-step',
        };
        MM.you.go(CODES_VIEW, { replace: true });
        load();
      }, function (err) {
        done();
        sending = false;
        boxes.busy(false);
        if (err && err.error === 'locked') {
          boxes.off(true);
          turnOn.disabled = true;
          var n = err.data && err.data.minutes;
          say('Too many wrong codes. Try again in ' + n + (n === 1 ? ' minute.' : ' minutes.'));
          return;
        }
        if (err && err.error === 'wrong_code') {
          boxes.bad();
          say(WRONG_CODE);
          return;
        }
        boxes.clear();
        if (!given(err)) say(words(err));
      });
    }

    codeRoot.querySelector('input').addEventListener('input', function () { say(''); });

    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var input = codeRoot.querySelector('input');
      if (input.value.length === 6) confirmCode(input.value);
      else input.focus();
    });

    copyKey.addEventListener('click', function () {
      if (!secret) return;
      MM.dom.copyText(secret.secret).then(function () {
        if (copyKey.textContent === 'Copied') return;
        copyKey.style.minWidth = copyKey.offsetWidth + 'px';
        copyKey.textContent = 'Copied';
        setTimeout(function () {
          copyKey.textContent = 'Copy';
          copyKey.style.minWidth = '';
        }, COPIED_MS);
      }, function () {
        UIFeedback.error('Couldn’t copy. Select the key and copy it.');
      });
    });

    /* -- recovery codes -- */

    fresh.addEventListener('click', function () {
      if (!data || isBusy(fresh)) return;
      var left = data.codes_left;
      var sure = !left ? Promise.resolve(true) : UIFeedback.confirm({
        title: 'Make new recovery codes?',
        body: left === 1 ? 'The one you have now stops working at once.' : 'The ' + left + ' you have now stop working at once.',
        confirmLabel: 'Make new ones',
        confirmVariant: 'danger',
      });
      sure.then(function (yes) {
        if (!yes || isBusy(fresh)) return;
        var done = busy(fresh, 'Making…', true);
        MM.reauth.run(function () { return MM.api.post(CODES); }, { what: 'make new recovery codes' }).then(function (answer) {
          done();
          data.codes_saved = false;
          load();
          if (view !== VIEW) {
            UIFeedback.toast(LEFT_UNSAVED, { variant: 'info' });
            return;
          }
          shown = {
            id: answer.id,
            codes: answer.codes,
            note: 'Your old codes no longer work. Save these somewhere safe; each works once.',
            what: 'make new recovery codes',
          };
          MM.you.go(CODES_VIEW);
        }, function (err) {
          done();
          if (given(err)) return;
          UIFeedback.error(words(err));
          load();
        });
      });
    });

    function openCodes() {
      byId('sec-new-codes-note').textContent = shown.note;
      MM.codes.show(codesList, shown.codes, { username: username });
      codesBox.hidden = false;
    }

    function closeCodes() {
      if (shown) UIFeedback.toast(LEFT_UNSAVED, { variant: 'info' });
      shown = null;
      codesBox.hidden = true;
      codesList.querySelector('.pk-codes').textContent = '';
    }

    // Back to Security, as the pane's own Back goes.
    function goBack() { document.querySelector('[data-you-back]').click(); }

    codesDone.addEventListener('click', function () {
      if (!shown || isBusy(codesDone)) return;
      var done = busy(codesDone, 'Saving…');
      var id = shown.id;
      MM.reauth.run(function () { return MM.api.post(CODES + '/saved', { id: id }); }, { what: shown.what }).then(function () {
        done();
        data.codes_saved = true;
        shown = null;
        render();
        load();
        if (view === CODES_VIEW) goBack();
      }, function (err) {
        done();
        if (given(err)) return;
        UIFeedback.error(words(err));
        if (!err || err.error !== 'codes_replaced') return;
        shown = null;
        load();
        if (view === CODES_VIEW) goBack();
      });
    });

    /* -- the pane -- */

    function moved(next) {
      if (view === TWO_VIEW && next !== TWO_VIEW) closeTwoStep();
      if (view === CODES_VIEW && next !== CODES_VIEW) {
        closeCodes();
        render();
      }
      // A name left unsaved: the suggested one stands.
      if (view === VIEW && next !== VIEW && naming) {
        naming = null;
        list.textContent = '';
        render();
      }
      view = next;
    }

    document.addEventListener('mm:you-shown', function (e) {
      if (!e.detail || e.detail.group !== 'profile') return;
      var next = e.detail.view;
      // A code being typed, or codes on show, are not opened afresh.
      if (e.detail.again && (next === TWO_VIEW || next === CODES_VIEW)) return;
      moved(next);
      // These two are opened by what they show; by their address alone, Security stands in their place.
      if (next === TWO_VIEW) {
        if (secret) openTwoStep();
        else MM.you.go(VIEW, { replace: true });
      } else if (next === CODES_VIEW) {
        if (shown) openCodes();
        else MM.you.go(VIEW, { replace: true });
      } else if (next === VIEW || next === 'profile') {
        render();
        load();
      }
    });
    document.addEventListener('mm:you-hidden', function (e) {
      if (!e.detail || e.detail.group !== 'profile') return;
      moved(null);
    });

    // The count of sign-ins is the one the hub's Devices & TVs row says.
    var devices = document.querySelector('#account-row-devices [data-row-value]');
    function copyDevices() { byId('sec-devices').textContent = devices.textContent; }
    if (devices) {
      copyDevices();
      if (window.MutationObserver) {
        new window.MutationObserver(copyDevices).observe(devices, { childList: true, characterData: true, subtree: true });
      }
    }

    load();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
