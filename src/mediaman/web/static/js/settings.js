/**
 * settings.js — Settings bootstrap.
 *
 * The settings/<area>.js modules each expose `MM.settings.<area>.init()`; this file starts
 * them once the Settings markup is in the page: at once when the pane loads its scripts after
 * inserting the fragment, or on DOMContentLoaded. The root is marked `data-mounted`, so a
 * second load starts nothing twice. It also tells the pane when leaving would lose edits.
 *
 * Lives outside an inline <script> because
 * page-level inline scripts have no CSP nonce — the browser refuses to
 * execute them under the strict script-src policy.
 * See web/middleware/security_headers.py.
 */
(function () {
  'use strict';

  function start() {
    if (!window.MM || !MM.settings) return;
    var root = document.querySelector('[data-you-group="settings"]') || document.querySelector('.setg-pg');
    if (!root || root.hasAttribute('data-mounted')) return;
    root.setAttribute('data-mounted', '');
    if (MM.settings.general)      MM.settings.general.init();
    if (MM.settings.integrations) MM.settings.integrations.init();
    if (MM.settings.aiOptions)    MM.settings.aiOptions.init();
    if (MM.settings.users)        MM.settings.users.init();
    if (MM.settings.tvs)          MM.settings.tvs.init();
    if (MM.settings.newsletter)   MM.settings.newsletter.init();
    if (MM.settings.sections)     MM.settings.sections.init();
    // After the sections, which place what these views are drawn in.
    if (MM.settings.files)        MM.settings.files.init();
    if (MM.settings.downloading)  MM.settings.downloading.init();
    if (MM.you && MM.you.guard) {
      var leaves = function (to) { return String(to || '').split('/')[0] !== 'settings'; };
      MM.you.guard('settings', {
        // A step to another section keeps the edits; only leaving Settings would lose them. Those
        // of a view of Downloading go with the view, so any step from it asks.
        dirty: function (from, to) {
          var files = MM.settings.files;
          var downloading = MM.settings.downloading;
          if (!leaves(to)) return !!downloading && downloading.loses(to);
          return MM.settings.savebar.isDirty() || !!(files && files.isDirty()) ||
            !!(downloading && downloading.isDirty());
        },
        discard: function (to) {
          if (MM.settings.downloading) MM.settings.downloading.discard();
          if (!leaves(to)) return;
          MM.settings.savebar.discardNow();
          if (MM.settings.files) MM.settings.files.discard();
        },
        title: function (to) { return leaves(to) ? 'Discard unsaved changes?' : 'Discard your changes?'; },
        body: function (to) {
          return leaves(to) ? 'Every setting goes back to how it was last saved.' : 'You haven’t saved them yet.';
        },
      });
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
