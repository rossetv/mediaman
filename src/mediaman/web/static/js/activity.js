/* Activity over Watch (panes/_activity.html): read again each time it is shown, as the pane keeps
 * its markup for as long as the page is open. What cannot be read leaves it as it was.
 */
(function () {
  'use strict';

  function refresh() {
    fetch('/history?pane=1', { credentials: 'same-origin' }).then(function (resp) {
      if (!resp.ok || resp.redirected) throw new Error(String(resp.status));
      return resp.text();
    }).then(function (html) {
      var now = new DOMParser().parseFromString(html, 'text/html').querySelector('[data-activity]');
      var was = document.querySelector('[data-activity]');
      if (now && was && now.innerHTML !== was.innerHTML) was.replaceWith(document.adoptNode(now));
    }).catch(function () { /* as it was */ });
  }

  document.addEventListener('mm:you-shown', function (e) {
    if (e.detail && e.detail.group === 'history') refresh();
  });
})();
