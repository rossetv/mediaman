/* Allow with a passkey (templates/oauth_consent.html): the browser is asked, then the form posts
   its answer. A post by script would not be let back to Claude's own address. */
(function () {
  'use strict';
  var button = document.getElementById('allow-passkey');
  if (!button) return;
  var form = button.form;
  var req = form.querySelector('input[name="req"]').value;
  var answer = form.querySelector('input[name="passkey"]');
  var cancelled = document.getElementById('allow-cancelled');
  var down = document.getElementById('allow-down');
  var asking = false;

  function say(line) {
    cancelled.hidden = line !== cancelled;
    down.hidden = line !== down;
  }

  function rest() {
    asking = false;
    answer.value = '';
    button.removeAttribute('data-busy');
  }

  function failed(reason) {
    // Signed out: MM.api is already on its way to the sign-in page.
    if (reason.status === 401) return;
    // The request ran out, or what Allow takes has changed: the page says which.
    if (reason.status === 409 || reason.status === 410) {
      window.location.assign('/oauth/consent?req=' + encodeURIComponent(req));
      return;
    }
    rest();
    say(reason.message === 'failed' ? cancelled : down);
  }

  form.addEventListener('submit', function (e) {
    // With the answer in, this is the post itself.
    if (answer.value) return;
    e.preventDefault();
    // Not yet a send: submit-guard would mark the form busy.
    e.stopPropagation();
    if (asking) return;
    asking = true;
    say(null);
    button.setAttribute('data-busy', '');
    window.MM.api.post('/oauth/consent/options', { req: req }).then(function (options) {
      return window.MM.passkey.use(options.publicKey).then(function (credential) {
        answer.value = JSON.stringify({ id: options.id, credential: credential });
        form.requestSubmit(button);
      });
    }).catch(failed);
  });

  // Back from Claude's page, restored as it was left.
  window.addEventListener('pageshow', function (e) {
    if (e.persisted) rest();
  });
})();
