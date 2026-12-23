/* Watch page: how a title of what is downloading is told and where it leads, for the search's
 * results (MMWatch.downloading). Its words and headings are Downloads' own, read from each item's
 * `listed`: the item of GET /api/downloads of its title.
 * Needs downloading.js, downloads/say.js, downloads/list.js and watch/core.js.
 */
(function () {
  'use strict';

  var core = window.MMWatch.core;

  var REF_RE = /^(movie|show)-[0-9]{1,18}$|^tmdb-(movie|tv)-[0-9]{1,10}$/;
  var HREF = '/?dl=1';

  /* The title as Downloads has it; where it has no row of it, what the item itself tells. */
  function listed(item) {
    if (item.listed) return item.listed;
    var waits = (item.state === 'searching' || item.state === 'stuck') && item.looking === false;
    return { state: item.state, group: waits ? 'looking' : 'way', kind: item.kind === 'movie' ? 'film' : 'show', percent: item.percent, minutes: item.minutes_left, looking: item.looking, can: [] };
  }

  /* The heading *item* stands under: Downloads' own, but that what is coming in right now is
     "downloading". */
  function group(item, outage) {
    if (item.state === 'ready') return 'ready';
    var row = listed(item);
    if (window.MM.downloads.holds(row)) return 'needs';
    var held = (!!outage && outage !== 'filing') || row.told === 'news_server';
    if (!held && (row.state === 'downloading' || row.state === 'almost_ready')) return 'downloading';
    return row.group === 'back' ? 'way' : row.group;
  }

  /* *items* under their headings, as [{key, title, items}], each title once as Downloads lists
     it; what is ready of it is said beside what is still to come. */
  function sections(items, outage) {
    var under = {};
    var seen = {};
    items.forEach(function (item) {
      var title = item.state !== 'ready' && item.listed && item.listed.key;
      if (title && seen[title]) return;
      if (title) seen[title] = true;
      var key = group(item, outage);
      (under[key] = under[key] || []).push(item);
    });
    var heads = window.MM.downloads.GROUPS.slice();
    heads.splice(2, 0, ['downloading', 'Downloading']);
    return heads.filter(function (head) { return under[head[0]]; })
      .map(function (head) { return { key: head[0], title: head[1], items: under[head[0]] }; });
  }

  /* What *item* is at, in the words of Downloads and the title's page. */
  function line(item, outage) {
    var D = window.MM.downloads;
    if (item.state === 'ready') return item.line || 'Ready to watch';
    if (window.MM.downloading.importing(item.state, item.percent)) return item.line || 'Nearly there';
    // What of it is here plays, which is no news of what is to come.
    var row = Object.assign({}, listed(item), { play: null, episodes: [] });
    return D.why(row) || D.pill(row, outage, { percent: true }).text;
  }

  function ref(item) { return REF_RE.test(item.ref || '') ? item.ref : ''; }

  function href(item) { return (ref(item) && core.safePath(item.href)) || HREF; }

  window.MMWatch.downloading = { picture: core.safePath, sections: sections, line: line, ref: ref, href: href };
})();
