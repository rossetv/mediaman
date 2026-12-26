/* Loaded in <head>, not deferred: a browser that cannot use a passkey is marked before the first
   paint, so no button is drawn and then taken away (css/_passkey.css). The test is MM.passkey.works's. */
(function () {
  'use strict';
  if (!(window.PublicKeyCredential && window.isSecureContext && navigator.credentials)) {
    document.documentElement.className += ' no-passkeys';
  }
})();
