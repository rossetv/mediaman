/* Watch, loaded at the address of a pane: the home behind it waits (watch.html's is-behind), its
 * pictures held by _watch.css and its Discover rows by watch/browse.js, so the pane's own files have
 * the line. It comes as the pane closes, or once the pane is drawn and nothing has landed for a
 * moment. Runs after watch.js, which opens what the address names.
 *
 *   mm:home-shown   on document, as the home no longer waits
 */
(function () {
  'use strict';

  var page = document.getElementById('watch-page');
  if (!page || !page.classList.contains('is-behind')) return;

  var QUIET_MS = 600; // longer than a pane's next request takes to answer
  var MOST_MS = 5000; // for a pane that keeps asking

  var panes = ['you', 'space'].map(function (id) { return document.getElementById(id); }).filter(Boolean);
  var timer = null;
  var drawnAt = null;

  function has(name) { return panes.some(function (n) { return n.classList.contains(name); }); }

  function show() {
    clearTimeout(timer);
    landing.disconnect();
    closing.disconnect();
    page.classList.remove('is-behind');
    document.dispatchEvent(new CustomEvent('mm:home-shown'));
  }

  function wait() {
    clearTimeout(timer);
    var loading = has('is-loading');
    if (!loading && drawnAt === null) drawnAt = Date.now();
    if (!loading && Date.now() - drawnAt >= MOST_MS) { show(); return; }
    timer = setTimeout(loading ? wait : show, QUIET_MS);
  }

  var landing = new PerformanceObserver(wait);
  var closing = new MutationObserver(function () { if (!has('is-open')) show(); });
  landing.observe({ entryTypes: ['resource'] });
  panes.forEach(function (n) { closing.observe(n, { attributes: true, attributeFilter: ['class'] }); });
  wait();
})();
