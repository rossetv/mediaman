/**
 * core/reauth.js — the "Confirm it’s you" dialog and a request wrapper that opens it on demand.
 *
 * Public surface (global MM.reauth):
 *
 *   MM.reauth.openModal({ what, onConfirmed, onCancel, onSubmit })
 *       Asks /api/auth/touch/options which proof is due, then opens the dialog: a passkey
 *       (asked of the device at once), a password, or either. `what` fits after "to"; with
 *       none, "go on". onConfirmed(data) runs once the proof is taken. onCancel() runs on
 *       Cancel / Escape / backdrop click, and onCancel(err) where the options never came.
 *       onSubmit(pw), returning Promise<{ok, error?}>, takes the place of the password's own
 *       sending, for a caller with more to do on that press.
 *
 *   MM.reauth.run(requestFn, { what })
 *       Call requestFn() and return its promise. If it rejects with a 403 whose data has
 *       reauth_required, open the dialog; once confirmed, call requestFn() once more and
 *       resolve with that. A cancel rejects with an APIError whose .error is
 *       'reauth_cancelled', to tell "backed out" from "request failed".
 *
 *   MM.reauth.asking()
 *       Whether a proof is being asked for: from the refusal until the dialog shuts, its field
 *       then empty.
 *
 *   MM.reauth.confirm()
 *       The dialog as a promise, shared by all who ask while it is open (core/api.js, for a
 *       write no run() wraps).
 *
 *   MM.reauth.running()      whether a run() is making its request this very moment
 *   MM.reauth.refused(err)   whether the server refused for want of a proof
 *
 * Depends on:
 *   MM.api          (core/api.js — APIError type, fetch wrapper)
 *   MM.dom          (core/dom.js — holdPage)
 *   MM.modal        (core/modal.js — Escape, backdrop click and the fade out)
 *   MM.passkey      (core/passkey.js)
 *
 * Load after core/api.js, before any script that asks for a proof.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};

  /* A sheet no press asked for that is refused sooner than this was never shown. */
  var AT_ONCE_MS = 500;
  var NOT_CONFIRMED = 'Not confirmed. Try again.';

  /* Closes the dialog that is open or on its way, so a second one cancels the first instead of
     orphaning it. */
  var closeOpen = null;

  function make(tag, className, text) {
    var el = document.createElement(tag);
    el.className = className;
    if (text) el.textContent = text;
    return el;
  }

  function button(className, text) {
    var el = make('button', className, text);
    el.type = 'button';
    return el;
  }

  function signOut() {
    var form = document.createElement('form');
    form.method = 'post';
    form.action = '/api/auth/logout';
    document.body.appendChild(form);
    form.submit();
  }

  function openModal(opts) {
    opts = opts || {};
    if (closeOpen) closeOpen();
    /* The dialog keeps its own focus, so on close it hands it back to what had it. */
    var opener = document.activeElement;
    var gone = false;
    function drop() {
      if (gone) return;
      gone = true;
      if (closeOpen === drop) closeOpen = null;
      if (opts.onCancel) opts.onCancel();
    }
    closeOpen = drop;
    MM.api.post('/api/auth/touch/options', undefined, { ask: false }).then(function (due) {
      if (gone) return;
      closeOpen = null;
      build(opts, due, opener);
    }, function (err) {
      if (gone) return;
      gone = true;
      if (closeOpen === drop) closeOpen = null;
      if (opts.onCancel) opts.onCancel(err);
    });
  }

  function build(opts, due, opener) {
    var what = opts.what || 'go on';
    var method = due.method;
    var works = MM.passkey && MM.passkey.works();
    /* A passkey works at one address only: where the page is at another, none is asked for. */
    var site = due.publicKey && due.publicKey.rpId;
    var here = window.location && window.location.hostname;
    var elsewhere = !!(site && here && site !== here);
    if (method === 'either' && (!works || elsewhere)) method = 'password';
    if (method === 'passkey' && elsewhere) method = 'elsewhere';
    /* 'none': a passkey is what counts and this browser has none to give. */
    if ((method === 'passkey' || method === 'make') && !works) method = 'none';
    var shut = method === 'none' || method === 'elsewhere';

    document.querySelectorAll('.modal-backdrop.reauth-backdrop').forEach(function (n) { n.remove(); });
    var backdrop = make('div', 'modal-backdrop reauth-backdrop');
    backdrop.style.alignItems = 'center';
    var sheet = make('div', 'modal-sheet reauth-sheet');
    sheet.setAttribute('role', 'dialog');
    sheet.setAttribute('aria-modal', 'true');
    sheet.setAttribute('aria-labelledby', 'reauth-title');
    sheet.setAttribute('aria-describedby', 'reauth-desc');

    var title = make('h2', 'reauth-title', 'Confirm it’s you');
    title.id = 'reauth-title';
    sheet.appendChild(title);
    var desc = make('p', 'reauth-desc');
    desc.id = 'reauth-desc';
    sheet.appendChild(desc);

    var other = null;
    if (method === 'either') {
      var line = make('p', 'pk-other');
      other = button('', 'Use your password instead');
      line.appendChild(other);
      sheet.appendChild(line);
    }

    var field = make('label', 'reauth-field');
    field.appendChild(make('span', 'reauth-field-lbl', 'Your password'));
    var input = make('input', 'inp gl-field');
    input.type = 'password';
    input.autocomplete = 'current-password';
    field.appendChild(input);
    field.hidden = method !== 'password';
    sheet.appendChild(field);

    var actions = make('div', 'reauth-actions');
    var msg = make('span', 'reauth-msg');
    msg.setAttribute('aria-live', 'polite');
    actions.appendChild(msg);
    var cancelBtn = button('btn btn--ghost btn--sm gl-btn', shut ? 'Close' : 'Cancel');
    actions.appendChild(cancelBtn);
    var confirmBtn = null;
    if (!shut) {
      confirmBtn = button('btn btn--primary btn--sm gl-btn gl-btn--main',
        method === 'password' ? 'Confirm' : method === 'make' ? 'Sign in again' : 'Use passkey');
      actions.appendChild(confirmBtn);
    }
    sheet.appendChild(actions);

    if (method === 'none') {
      desc.textContent = 'This needs your passkey, and this browser can’t use one. Open mediaman in another browser to ' + what + '.';
    } else if (method === 'elsewhere') {
      desc.textContent = 'Your passkey works at ' + site + '. Open mediaman there to ' + what + '.';
    } else if (method === 'make') {
      desc.textContent = 'Admins confirm with a passkey, and you don’t have one for this address yet. Sign in again to make one, then you can ' + what + '.';
    } else if (method === 'password') {
      desc.textContent = 'Enter your password to ' + what + '.' + (elsewhere ? ' Your passkey works at ' + site + '.' : '');
    } else {
      /* Only an admin's passkey holds for the day. */
      desc.textContent = 'Use your passkey to ' + what + '.' +
        (method === 'passkey' ? ' For most changes, mediaman won’t ask again today on this ' + MM.passkey.device() + '.' : '');
    }

    backdrop.appendChild(sheet);
    var letGo = MM.dom.holdPage();
    document.body.appendChild(backdrop);
    var first = method === 'password' ? input : confirmBtn || cancelBtn;
    setTimeout(function () { first.focus(); }, 0);

    /* The shared modal owns Escape, backdrop clicks and the fade out; its
       onClose runs for every route, so a close that is not a success is a cancel. */
    var done = false;
    var closed = false;
    /* Escape closes this dialog alone: what it was opened over, the pane over Watch among them,
       leaves an Escape that was already taken. */
    function escapeTaken(e) { if (e.key === 'Escape') e.preventDefault(); }
    document.addEventListener('keydown', escapeTaken, true);
    var modal = MM.modal.setupDetail(backdrop, {
      useModalA11y: false,
      onClose: function () {
        if (closed) return;
        closed = true;
        document.removeEventListener('keydown', escapeTaken, true);
        input.value = '';
        letGo();
        if (opener && opener !== document.body && opener.focus) opener.focus();
        /* Safari scrolls the page to its end when the field that has the keyboard is removed. Left on
           Cancel, the focus would go to nothing as the dialog goes, where the asker cannot see it lost. */
        if (sheet.contains(document.activeElement)) document.activeElement.blur();
        if (closeOpen === modal.close) closeOpen = null;
        /* The exit is 150 ms and the modal gives up waiting for it at 250 ms; 400 is past both. */
        setTimeout(function () { backdrop.remove(); }, 400);
        if (!done) {
          done = true;
          if (opts.onCancel) opts.onCancel();
        }
      },
    });
    modal.open();
    closeOpen = modal.close;
    cancelBtn.addEventListener('click', modal.close);

    /* The line is always laid out; showing it only fades it, so nothing moves.
       The old words stay until the fade has gone, so it never empties mid-fade. */
    var clearTimer = null;
    function say(text) {
      clearTimeout(clearTimer);
      if (text) {
        msg.textContent = text;
        msg.classList.add('is-shown');
      } else {
        msg.classList.remove('is-shown');
        clearTimer = setTimeout(function () { msg.textContent = ''; }, 200);
      }
    }

    function confirmed(data) {
      done = true;
      if (opts.onConfirmed) opts.onConfirmed(data);
      modal.close();
    }

    function sendPassword(pw) {
      if (opts.onSubmit) return opts.onSubmit(pw);
      return MM.api.post('/api/auth/reauth', { password: pw }, { ask: false }).then(function (data) {
        return { ok: true, data: data };
      }, function (err) {
        return { ok: false, error: MM.api.messageOf(err, 'Couldn’t check the password. Try again.') };
      });
    }

    function submit() {
      if (confirmBtn.disabled) return;
      var pw = input.value;
      if (!pw) { say('Password required.'); return; }
      confirmBtn.disabled = true;
      say('');
      Promise.resolve(sendPassword(pw)).then(function (res) {
        /* Closed while the password was checked: the answer is for nobody. */
        if (closed) return;
        if (res && res.ok) {
          /* A caller with its own sending has done the rest already. */
          if (opts.onSubmit) { done = true; modal.close(); } else confirmed(res.data);
        } else {
          confirmBtn.disabled = false;
          say((res && res.error) || 'Failed');
          input.focus();
          input.select();
        }
      });
    }

    var passkey = due;
    var asking = false;
    /* A challenge is good for one answer. */
    function renew() {
      MM.api.post('/api/auth/touch/options', undefined, { ask: false }).then(function (next) {
        if (next.publicKey) passkey = next;
      }, function () {});
    }

    function touch(byItself) {
      if (asking || closed) return;
      asking = true;
      say('');
      var id = passkey.id;
      MM.passkey.use(passkey.publicKey).then(function (credential) {
        if (closed) return;
        confirmBtn.disabled = true;
        MM.api.post('/api/auth/touch', { id: id, credential: credential }, { ask: false }).then(function (data) {
          if (!closed) confirmed(data);
        }, function (err) {
          if (closed) return;
          asking = false;
          confirmBtn.disabled = false;
          say(MM.api.messageOf(err, NOT_CONFIRMED));
          renew();
        });
      }, function (err) {
        asking = false;
        /* Refused after the person went over to the password: not theirs to hear. */
        if (closed || method === 'password') return;
        if (byItself && err.ms < AT_ONCE_MS) return;
        say(NOT_CONFIRMED);
      });
    }

    if (method === 'make') {
      confirmBtn.addEventListener('click', function () {
        confirmBtn.disabled = true;
        signOut();
      });
    } else if (confirmBtn) {
      confirmBtn.addEventListener('click', function () {
        if (method === 'password') submit();
        else touch(false);
      });
      /* A key held down is one press. */
      confirmBtn.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' && e.repeat) e.preventDefault();
      });
    }
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.repeat) submit();
    });
    if (other) {
      other.addEventListener('click', function () {
        method = 'password';
        other.parentNode.hidden = true;
        field.hidden = false;
        desc.textContent = 'Enter your password to ' + what + '.';
        confirmBtn.textContent = 'Confirm';
        say('');
        input.focus();
      });
    }

    if (method === 'passkey' || method === 'either') touch(true);
  }

  function refused(err) {
    return !!(err &&
      err.name === 'APIError' &&
      err.status === 403 &&
      err.data &&
      err.data.reauth_required === true);
  }

  function cancelled() {
    return new MM.api.APIError('reauth_cancelled', 'Cancelled', 0, null, {});
  }

  var running = 0;

  function run(requestFn, words) {
    var what = words && words.what;
    function request() {
      running += 1;
      try { return Promise.resolve(requestFn()); } finally { running -= 1; }
    }
    return new Promise(function (resolve, reject) {
      request().then(resolve, function (err) {
        if (!refused(err)) { reject(err); return; }
        openModal({
          what: what,
          onConfirmed: function () { request().then(resolve, reject); },
          onCancel: function (failed) { reject(failed || cancelled()); },
        });
      });
    });
  }

  var shared = null;

  function confirm() {
    if (!shared) {
      shared = new Promise(function (resolve, reject) {
        openModal({
          onConfirmed: function () { shared = null; resolve(); },
          onCancel: function (failed) { shared = null; reject(failed || cancelled()); },
        });
      });
    }
    return shared;
  }

  MM.reauth = {
    openModal: openModal,
    run: run,
    confirm: confirm,
    asking: function () { return closeOpen !== null; },
    running: function () { return running > 0; },
    refused: refused,
  };
})();
