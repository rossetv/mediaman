/* The one place that talks to the browser about passkeys.
 *
 *   MM.passkey.works()        whether this browser can use one here
 *   MM.passkey.make(options)  makes one; options is the server's publicKey object. Resolves to the
 *                             credential as JSON
 *   MM.passkey.use(options)   the same, for one that exists
 *   MM.passkey.offer(options) the browser's own offer in a username field (autocomplete
 *                             "username webauthn"). Resolves to the credential, or to null where
 *                             there is no offer or it ended without one; never rejects
 *   MM.passkey.stop()         ends an offer; make and use do it themselves
 *   MM.passkey.device()       the word after "on this"
 *   MM.passkey.sayNext(which) the next signed-in page says it once: 'again' or 'second'
 *
 * make and use reject, whatever the browser's reason, with an Error 'failed' that has .exists (this
 * device already holds one) and .ms (how long the browser took).
 */
(function () {
  'use strict';
  window.MM = window.MM || {};

  var NEXT = 'mm.passkey.next';
  var turn = 0;
  var offering = null; // the AbortController of the offer that is waiting

  function works() {
    return !!(window.PublicKeyCredential && window.isSecureContext && navigator.credentials);
  }

  function toBytes(text) {
    var raw = window.atob(text.replace(/-/g, '+').replace(/_/g, '/'));
    var bytes = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
    return bytes.buffer;
  }

  function toText(buffer) {
    var bytes = new Uint8Array(buffer);
    var raw = '';
    for (var i = 0; i < bytes.length; i++) raw += String.fromCharCode(bytes[i]);
    return window.btoa(raw).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function copy(from) {
    var to = {};
    for (var key in from) to[key] = from[key];
    return to;
  }

  function withBytes(list) {
    return (list || []).map(function (one) {
      var out = copy(one);
      out.id = toBytes(one.id);
      return out;
    });
  }

  function read(making, json) {
    var native = window.PublicKeyCredential[making ? 'parseCreationOptionsFromJSON' : 'parseRequestOptionsFromJSON'];
    if (native) return native.call(window.PublicKeyCredential, json);
    var out = copy(json);
    out.challenge = toBytes(json.challenge);
    if (making) {
      out.user = copy(json.user);
      out.user.id = toBytes(json.user.id);
      out.excludeCredentials = withBytes(json.excludeCredentials);
    } else {
      out.allowCredentials = withBytes(json.allowCredentials);
    }
    return out;
  }

  function write(credential) {
    if (!credential) throw new Error('no credential');
    // Some password managers hand over a credential whose own toJSON throws.
    if (credential.toJSON) {
      try { return credential.toJSON(); } catch (e) { /* written out by hand below */ }
    }
    var from = credential.response;
    var response = {};
    ['clientDataJSON', 'attestationObject', 'authenticatorData', 'signature', 'userHandle'].forEach(function (key) {
      if (from[key]) response[key] = toText(from[key]);
    });
    if (from.getTransports) response.transports = from.getTransports();
    var out = {
      id: credential.id,
      rawId: toText(credential.rawId),
      type: credential.type,
      response: response,
      clientExtensionResults: credential.getClientExtensionResults ? credential.getClientExtensionResults() : {}
    };
    if (credential.authenticatorAttachment) out.authenticatorAttachment = credential.authenticatorAttachment;
    return out;
  }

  function stop() {
    turn++;
    if (offering) offering.abort();
    offering = null;
  }

  function ask(making, options) {
    stop();
    var started = Date.now();
    // The browser is asked before this returns: some allow it only straight from a press.
    return new Promise(function (resolve) {
      resolve(navigator.credentials[making ? 'create' : 'get']({ publicKey: read(making, options) }));
    }).then(write).catch(function (reason) {
      var error = new Error('failed');
      error.exists = making && !!reason && reason.name === 'InvalidStateError';
      error.ms = Date.now() - started;
      throw error;
    });
  }

  function offer(options) {
    stop();
    var mine = turn;
    var can = works() && window.PublicKeyCredential.isConditionalMediationAvailable;
    if (!can) return Promise.resolve(null);
    return window.PublicKeyCredential.isConditionalMediationAvailable().then(function (yes) {
      if (!yes || mine !== turn) return null;
      offering = new window.AbortController();
      return navigator.credentials.get({
        publicKey: read(false, options), mediation: 'conditional', signal: offering.signal
      }).then(write);
    }).catch(function () { return null; });
  }

  // The names and the order of the sign-ins list's labels (session_store/_device.py).
  function device() {
    var agent = navigator.userAgent || '';
    if (/iPhone/.test(agent)) return 'iPhone';
    if (/iPad/.test(agent)) return 'iPad';
    if (/Android/.test(agent)) return 'phone';
    if (/CrOS|Windows/.test(agent)) return 'computer';
    // Safari on an iPad sends a Mac's User-Agent; no Mac has a touch screen.
    if (/Macintosh|Mac OS X/.test(agent)) return navigator.maxTouchPoints > 1 ? 'iPad' : 'Mac';
    return /Linux|X11/.test(agent) ? 'computer' : 'device';
  }

  function sayNext(which) {
    try { window.sessionStorage.setItem(NEXT, which); } catch (e) { /* storage blocked: not said */ }
  }

  function openSecurity() {
    if (window.MM.you) window.MM.you.go('profile/security');
    else window.location.assign('/?you=profile/security');
  }

  function say() {
    // Only a signed-in page has the TV's bar (base.html); the pages on the way in keep the note.
    if (!window.UIFeedback || !document.getElementById('tv-mini')) return;
    var which = null;
    try {
      which = window.sessionStorage.getItem(NEXT);
      window.sessionStorage.removeItem(NEXT);
    } catch (e) { return; }
    if (which === 'again') {
      window.UIFeedback.toast('Your old passkeys still work. If you lost a device, remove its passkey.', {
        variant: 'success', stay: true, action: { label: 'Open Security', onClick: openSecurity }, close: function () {}
      });
    } else if (which === 'second') {
      window.UIFeedback.toast('Second passkey added. You’re all set.', { variant: 'success' });
    }
  }

  window.MM.passkey = {
    works: works,
    make: function (options) { return ask(true, options); },
    use: function (options) { return ask(false, options); },
    offer: offer,
    stop: stop,
    device: device,
    sayNext: sayNext
  };
  say();
})();
