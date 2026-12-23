/* Watch page: how a title that is downloading is told and where it leads, for the search's
 * results and a title's card (MMWatch.downloading).
 * Needs downloading.js and watch/core.js.
 */
(function () {
  'use strict';

  var core = window.MMWatch.core;

  var REF_RE = /^(movie|show)-[0-9]{1,18}$|^tmdb-(movie|tv)-[0-9]{1,10}$/;
  var HREF = '/?dl=1';

  /* What *item* is at, in words: what stands out, then the rest. */
  function line(item) {
    var shared = window.MM.downloading;
    var label = shared.label;
    if (item.state === 'ready') return item.line || 'Ready to watch';
    if (shared.importing(item.state, item.percent)) return item.line || 'Nearly there';
    // One mediaman stopped replacing says so alone: the reason is in the grid's menu.
    if (item.state === 'needs_attention' && item.line) return item.line;
    if (item.state === 'needs_attention') return label.needs_attention + (item.attention ? ' · ' + item.attention : '');
    // One paused in NZBGet says so on its line.
    if (item.state === 'queued') return item.line || label.queued;
    var idle = item.looking === false && 'Wanted';  // no search runs for it just now
    if (item.state === 'stuck') return (idle || label.stuck) + (item.line ? ' · ' + item.line : '');
    if (item.state === 'searching') return idle || label.searching;
    return item.percent + '%' + (typeof item.minutes_left === 'number' ? ' · ' + shared.left(item.minutes_left) : '');
  }

  function ref(item) { return REF_RE.test(item.ref || '') ? item.ref : ''; }

  function href(item) { return (ref(item) && core.safePath(item.href)) || HREF; }

  window.MMWatch.downloading = { picture: core.safePath, line: line, ref: ref, href: href };
})();
