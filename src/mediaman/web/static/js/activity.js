/* Activity over Watch (panes/_activity.html): read again each time it is shown, as the pane keeps
 * its markup for as long as the page is open. Where mediaman gave no answer it is read once it is
 * back (core/reach.js), if Activity is still on show; an error of its own leaves it as it was.
 */
(function () {
  'use strict';

  var giveUp = null; // ends the wait for mediaman to be back

  function silent(resp, text) {
    var data = null;
    try { data = JSON.parse(text); } catch (e) { /* no answer of mediaman's own */ }
    return MM.reach.none(resp.status, data);
  }

  function draw(html) {
    var now = new DOMParser().parseFromString(html, 'text/html').querySelector('[data-activity]');
    var was = document.querySelector('[data-activity]');
    if (now && was && now.innerHTML !== was.innerHTML) was.replaceWith(document.adoptNode(now));
  }

  function later() {
    MM.reach.failed();
    stop();
    if (MM.you.shown('history')) giveUp = MM.reach.when(refresh, true);
  }

  function stop() {
    if (giveUp) giveUp();
    giveUp = null;
  }

  function refresh() {
    stop();
    fetch('/history?pane=1', { credentials: 'same-origin' }).then(function (resp) {
      return resp.text().then(function (text) { return { resp: resp, text: text }; });
    }).then(function (got) {
      if (silent(got.resp, got.text)) later();
      else if (got.resp.ok && !got.resp.redirected) draw(got.text);
    }, later);
  }

  document.addEventListener('mm:you-shown', function (e) {
    if (e.detail && e.detail.group === 'history') refresh();
  });
  document.addEventListener('mm:you-hidden', function (e) {
    if (e.detail && e.detail.group === 'history') stop();
  });
})();
