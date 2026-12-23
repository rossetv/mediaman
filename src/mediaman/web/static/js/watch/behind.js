/* Watch, loaded at the address of a pane or a title: the home behind it waits (watch.html's
 * is-behind), its pictures held by _watch.css, its Discover rows by watch/browse.js and its Asked row
 * by watch/asked.js, so what was asked for has the line. It comes as that closes, or once it is drawn
 * and nothing has landed for a moment. Runs after watch.js, which opens what the address names.
 *
 *   mm:home-shown   on document, as the home no longer waits
 */
(function () {
  'use strict';

  var page = document.getElementById('watch-page');
  if (!page || !page.classList.contains('is-behind')) return;

  var QUIET_MS = 600; // longer than a pane's next request takes to answer
  var MOST_MS = 5000; // for a pane that keeps asking

  var title = document.getElementById('ttl');
  var panes = ['you', 'space', 'ttl'].map(function (id) { return document.getElementById(id); }).filter(Boolean);
  var timer = null;
  var drawnAt = null;

  function up(n) {
    if (n !== title) return n.classList.contains('is-open');
    return !n.hidden && !n.classList.contains('is-leaving') && !n.classList.contains('is-aside');
  }

  /* The title is drawn before its wide picture or poster has landed, which alone may take longer
     than the quiet. */
  function busy(n) {
    if (n !== title) return n.classList.contains('is-loading');
    return n.getAttribute('aria-busy') === 'true' || [].some.call(n.querySelectorAll('.ttl__hero img[src]'), function (img) { return !img.complete; });
  }

  function show() {
    clearTimeout(timer);
    landing.disconnect();
    closing.disconnect();
    page.classList.remove('is-behind');
    document.dispatchEvent(new CustomEvent('mm:home-shown'));
  }

  function wait() {
    clearTimeout(timer);
    var loading = panes.some(busy);
    if (!loading && drawnAt === null) drawnAt = Date.now();
    if (!loading && Date.now() - drawnAt >= MOST_MS) { show(); return; }
    timer = setTimeout(loading ? wait : show, QUIET_MS);
  }

  var landing = new PerformanceObserver(wait);
  var closing = new MutationObserver(function () { if (!panes.some(up)) show(); });
  landing.observe({ entryTypes: ['resource'] });
  panes.forEach(function (n) { closing.observe(n, { attributes: true, attributeFilter: ['class', 'hidden'] }); });
  wait();
})();
