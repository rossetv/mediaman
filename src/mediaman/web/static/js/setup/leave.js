/**
 * setup/leave.js — finishing setup: it says what would really be lost, then asks the server once.
 *
 *   MM.setup.leave(ctx, parts, to) → a Promise; goes to `to` (the app) once setup is finished
 *
 * Requires: setup/state.js, ui-feedback.js, core/reauth.js.
 */
(function () {
  'use strict';

  var setup = window.MM.setup;

  setup.leave = function (ctx, parts, to) {
    var lines = setup.losses(parts, ctx.state, ctx.job);
    var sure = !lines.length ? Promise.resolve(true) : window.UIFeedback.confirm({
      title: 'Finish setup now?', body: lines.join('\n\n'), confirmLabel: 'Finish', cancelLabel: 'Keep going',
    });
    return sure.then(function (yes) {
      if (!yes) return null;
      return window.MM.reauth.run(function () { return window.MM.api.post('/api/setup/finish', {}); }, { what: 'finish setup' }).then(function () {
        window.location.assign(to || '/');
      }, function (err) {
        if (err && err.error === 'reauth_cancelled') return;
        window.UIFeedback.error(setup.ui.say(err, 'Couldn’t finish setup. Try again.'));
      });
    });
  };
})();
