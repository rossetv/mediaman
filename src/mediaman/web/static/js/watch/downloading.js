/* Watch page: how a title of what is downloading is told and where it leads, for the search's
 * results (MMWatch.downloading). Its words are those of the title's page, read from each item's
 * `listed`: the item of GET /api/downloads of its title, with the list's `setup` and `outage`.
 * Needs downloads/say.js and watch/core.js.
 */
(function () {
  'use strict';

  var core = window.MMWatch.core;

  var REF_RE = /^(movie|show)-[0-9]{1,18}$|^tmdb-(movie|tv)-[0-9]{1,10}$/;
  var HREF = '/?dl=1';
  var HEADS = [['ready', 'Ready to watch'], ['downloading', 'Downloading'], ['way', 'On the way'], ['looking', 'Still looking'], ['coming', 'Coming up']];

  /* The title as Downloads has it; where it has no row of it, what the item itself tells. */
  function listed(item) {
    if (item.listed) return item.listed;
    var waits = (item.state === 'searching' || item.state === 'stuck') && item.looking === false;
    return { state: item.state, group: waits ? 'looking' : 'way', kind: item.kind === 'movie' ? 'film' : 'show', percent: item.percent, minutes: item.minutes_left, looking: item.looking, can: [] };
  }

  /* Whether *item* is done and listed: one that is done but not listed yet is still on its way. */
  function isReady(item) { return item.state === 'ready' && !(item.listed && item.listed.arriving); }

  /* The heading *item* stands under. */
  function group(item) {
    if (isReady(item)) return 'ready';
    var row = listed(item);
    if (row.state === 'downloading' && !(row.percent >= 100) && !row.outage && row.told !== 'news_server') return 'downloading';
    return row.group === 'back' || row.group === 'needs' ? 'way' : row.group;
  }

  /* *items* under their headings, as [{key, title, items}], each title once as Downloads lists
     it; what is ready of it is said beside what is still to come. */
  function sections(items) {
    var under = {};
    var seen = {};
    items.forEach(function (item) {
      // Without its row of the list, the title it is of says as much.
      var title = item.state !== 'ready' && (item.listed ? item.listed.key : item.tmdb_ref);
      if (title && seen[title]) return;
      if (title) seen[title] = true;
      var key = group(item);
      (under[key] = under[key] || []).push(item);
    });
    return HEADS.filter(function (head) { return under[head[0]]; })
      .map(function (head) { return { key: head[0], title: head[1], items: under[head[0]] }; });
  }

  /* What *item* is at, in the words of the title's page. */
  function line(item) {
    var D = window.MM.downloads;
    if (isReady(item)) return item.line || 'Ready to watch';
    // What of it is here plays, which is no news of what is to come.
    var row = Object.assign({}, listed(item), { play: null, episodes: [] });
    return D.pill(row, row.outage, { percent: true }).text;
  }

  function ref(item) { return REF_RE.test(item.ref || '') ? item.ref : ''; }

  function href(item) { return (ref(item) && core.safePath(item.href)) || HREF; }

  window.MMWatch.downloading = { picture: core.safePath, sections: sections, line: line, ref: ref, href: href };
})();
