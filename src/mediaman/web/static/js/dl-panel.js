/* What the download pill opens (nav.js): the downloads, grouped as Downloading, Importing, Needs
 * attention and Waiting to download, then Coming up from Radarr's and Sonarr's calendars. An admin
 * sees everybody's, with who asked; a viewer only their own. While open it reads /api/downloads
 * every few seconds, first drawing what the pill already knows; Coming up is read once an opening.
 *
 *   MM.dlPanel.open(list, admin)   fill *list* and keep it filled
 *   MM.dlPanel.close()             stop asking
 */
(function () {
  'use strict';

  var POLL_MS = 3000;
  var DAY_MS = 86400000;
  var DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var ADMIN_FIX = 'Won’t finish until an admin sorts it out';

  var list = null;
  var admin = false;
  var page = null; // the last /api/downloads answer
  var coming = null; // the last Coming up, or null while unread
  var failed = false;
  var timer = null;
  var asking = 0; // the opening whose asking is under way
  var drawn = '';
  var opening = 0; // which opening an answer belongs to

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }

  function icon(name) {
    return window.MM && window.MM.dom ? window.MM.dom.icon(name) : el('span');
  }

  // Only an address of this site: what an answer says is opened as a link.
  function safe(href) {
    return typeof href === 'string' && href.charAt(0) === '/' && href.charAt(1) !== '/' && href.charAt(1) !== '\\' ? href : '';
  }

  function importing(item) {
    return window.MM.downloading ? window.MM.downloading.importing(item.state, item.progress) : item.state === 'almost_ready';
  }

  /* "<1m left", "20 min left", "1 h 5 min left", as the pill and the row say it. */
  function left(minutes) {
    if (minutes < 1) return '<1m left';
    if (minutes < 60) return minutes + ' min left';
    return Math.floor(minutes / 60) + ' h' + (minutes % 60 ? ' ' + minutes % 60 + ' min' : '') + ' left';
  }

  /* "2.8 of 4.4 GB"; "" when the size is not known. */
  function sizeOf(item) {
    var done = String(item.size_done || '');
    var total = String(item.size_total || '');
    if (!total || /^0 /.test(total)) return '';
    var a = done.split(' ');
    var b = total.split(' ');
    if (!done) return total;
    return (a[1] === b[1] ? a[0] : done) + ' of ' + total;
  }

  /* "S1 E6", "S2 E1–3", or how many episodes; "" of a film. */
  function episodesOf(item) {
    var eps = (item.episodes || []).map(function (e) { return /S(\d+)\s*E(\d+)/i.exec(String(e.label || '')); }).filter(Boolean);
    if (!eps.length) return '';
    var season = Number(eps[0][1]);
    var nums = eps.map(function (m) { return Number(m[2]); }).sort(function (x, y) { return x - y; });
    if (eps.some(function (m) { return Number(m[1]) !== season; })) return eps.length + ' episodes';
    var run = nums[nums.length - 1] - nums[0] === nums.length - 1;
    if (nums.length === 1) return 'S' + season + ' E' + nums[0];
    return run ? 'S' + season + ' E' + nums[0] + '–' + nums[nums.length - 1] : eps.length + ' episodes';
  }

  /* The colour a person's initials have on their avatar (_avatar.html), for the dot by their name. */
  function hue(name) {
    var abc = 'abcdefghijklmnopqrstuvwxyz0123456789._-@';
    var n = 0;
    String(name).toLowerCase().split('').forEach(function (ch) { n = (n * 31 + abc.indexOf(ch) + 2) % 9973; });
    return n % 6;
  }

  function askedOf(item) {
    var others = Array.isArray(item.asked_by) ? item.asked_by : [];
    var names = (item.mine ? ['you'] : []).concat(others);
    if (!names.length) return null;
    var words = names.length === 1 ? names[0] : names.length === 2 ? names[0] + ' and ' + names[1] : names[0] + ' and ' + (names.length - 1) + ' others';
    var node = el('span', 'dl-pop__who');
    var dot = node.appendChild(el('i', 'dl-pop__dot ' + (item.mine ? 'is-you' : 'avatar--' + hue(names[0]))));
    dot.setAttribute('aria-hidden', 'true');
    node.appendChild(document.createTextNode('Asked by ' + words));
    return node;
  }

  /* The download as a row: [group, the line under its name, a second line, its share or ""]. */
  function sayOf(item) {
    var state = item.state;
    if (state === 'needs_attention') {
      if (admin) return ['attention', item.attention || 'Needs attention', item.fixing || item.attention_hint || item.stopped || ''];
      return ['attention', item.fixing || ADMIN_FIX, ''];
    }
    if (importing(item)) return ['importing', 'Moving into your library', ''];
    if (state === 'downloading') {
      var time = typeof item.minutes_left === 'number' ? left(item.minutes_left) : '';
      return ['downloading', [time, sizeOf(item)].filter(Boolean).join(' · ') || 'Downloading', '', (item.progress || 0) + '%'];
    }
    if (state === 'queued') return ['waiting', ['Waiting its turn', sizeOf(item) && String(item.size_total)].filter(Boolean).join(' · '), ''];
    if (state === 'paused') return ['waiting', item.state_label || 'Paused', ''];
    if (state === 'finding_copy') return ['waiting', 'Finding another copy', '', '', true];
    if (state === 'searching' || state === 'stuck') {
      var hint = String(item.search_hint || item.line || '').split(' · ')[0];
      return ['waiting', 'Looking for a copy' + (hint ? ' · ' + hint.charAt(0).toLowerCase() + hint.slice(1) : ''), '', '', true];
    }
    return null;
  }

  function canTryAgain(item) { return admin && item.state === 'needs_attention' && !!item.stopped && !!item.id; }
  function canAbandon(item) {
    return admin && !!item.abandon_visible && !!item.id && !!(window.MM && window.MM.dlAbandon) && item.state !== 'downloading' && item.state !== 'almost_ready';
  }

  /* The poster at the size the list draws it; an answer from before there was one, at its own. */
  function smallOf(item) { return item.small_poster_url || item.poster_url; }

  function posterOf(url) {
    var art = el('span', 'dl-pop__poster');
    if (safe(url)) {
      var img = art.appendChild(document.createElement('img'));
      img.alt = '';
      img.loading = 'lazy';
      img.src = url;
    }
    return art;
  }

  function rowOf(item, say) {
    var row = el('li', 'dl-pop__row');
    var href = item.title_ref ? '/#title=' + encodeURIComponent(item.title_ref) : safe(item.href);
    var link = row.appendChild(el(href ? 'a' : 'div', 'dl-pop__item'));
    if (href) link.setAttribute('href', href);
    link.setAttribute('data-dl-key', String(item.id || item.key || item.title));
    link.appendChild(posterOf(smallOf(item)));
    var text = link.appendChild(el('span', 'dl-pop__text'));
    var top = text.appendChild(el('span', 'dl-pop__top'));
    var name = top.appendChild(el('span', 'dl-pop__name', item.title || 'A download'));
    var eps = episodesOf(item);
    if (eps) name.appendChild(el('span', 'dl-pop__ep', eps));
    if (say[3]) top.appendChild(el('span', 'dl-pop__pct', say[3]));
    text.appendChild(el('span', 'dl-pop__line' + (say[0] === 'attention' ? ' is-alert' : say[4] ? ' is-looking' : ''), say[1]));
    if (say[2]) text.appendChild(el('span', 'dl-pop__hint', say[2]));
    var who = admin ? askedOf(item) : null;
    if (who) text.appendChild(who);
    if (say[0] === 'downloading' || say[0] === 'importing') {
      var bar = text.appendChild(el('span', 'dl-pop__bar' + (say[0] === 'importing' ? ' is-importing' : '')));
      bar.appendChild(el('i')).style.width = (say[0] === 'importing' ? 100 : Math.max(0, Math.min(100, item.progress || 0))) + '%';
    }
    var acts = null;
    function act(cls, glyph, words) {
      acts = acts || row.appendChild(el('div', 'dl-pop__acts'));
      var b = acts.appendChild(el('button', 'dl-pop__act ' + cls));
      b.type = 'button';
      b.appendChild(icon(glyph));
      b.appendChild(document.createTextNode(words));
      return b;
    }
    if (canTryAgain(item)) {
      act('is-again', 'i-rotate-right', 'Try again').addEventListener('click', function () { tryAgain(item); });
    }
    if (canAbandon(item)) {
      var stop = act('is-danger', 'i-xmark', 'Abandon');
      stop.setAttribute('data-dl-id', String(item.id));
      stop.setAttribute('data-arr-id', String(item.arr_id || 0));
      stop.setAttribute('data-kind', item.media_type === 'movie' ? 'movie' : 'series');
      stop.setAttribute('data-title', item.title || '');
      stop.setAttribute('data-stuck-seasons', JSON.stringify(item.stuck_seasons || []));
      stop.setAttribute('data-poster', safe(smallOf(item)));
      stop.setAttribute('data-fact', String(item.search_hint || ''));
      stop.setAttribute('aria-label', 'Abandon ' + (item.title || 'this title'));
      stop.addEventListener('click', function () { window.MM.dlAbandon.open(stop); });
    }
    return row;
  }

  function tryAgain(item) {
    var title = item.title || 'this download';
    window.MM.api.post('/api/downloads/' + encodeURIComponent(String(item.id)) + '/try-again', { arr_id: item.arr_id || null }).then(function () {
      window.UIFeedback.toast('mediaman will try ' + title + ' again within the hour', { variant: 'success' });
      ask();
    }, function (err) {
      window.UIFeedback.error(window.MM.api.messageOf(err, 'Couldn’t try it again. Try again.'));
    });
  }

  function groupOf(key, words, n, extra) {
    var group = el('section', 'dl-pop__group is-' + key);
    var head = group.appendChild(el('h3', 'dl-pop__label'));
    head.appendChild(el('span', '', words));
    head.appendChild(el('span', 'dl-pop__n', String(n)));
    if (extra) head.appendChild(el('span', 'dl-pop__rate', extra));
    return group;
  }

  /* A day from the calendar, in this browser's own time: a film's is a day, an episode's an instant. */
  function dayOf(at) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(at || ''));
    var d = m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : new Date(String(at || ''));
    return isNaN(d.getTime()) ? null : d;
  }

  function daysFromToday(d) {
    var now = new Date(Date.now());
    var a = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    var b = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    return Math.round((b - a) / DAY_MS);
  }

  /* "Today", "Tomorrow", "Tue" within the week, else "Fri 4 Dec". */
  function whenOf(d) {
    var n = daysFromToday(d);
    if (n <= 0) return 'Today';
    if (n === 1) return 'Tomorrow';
    if (n < 7) return DAYS[d.getDay()];
    return DAYS[d.getDay()] + ' ' + d.getDate() + ' ' + MONTHS[d.getMonth()];
  }

  function comingRow(item, d) {
    var row = el('li', 'dl-pop__row');
    var href = safe(item.href);
    var link = row.appendChild(el(href ? 'a' : 'div', 'dl-pop__item is-coming'));
    if (href) link.setAttribute('href', href);
    link.setAttribute('data-dl-key', 'soon:' + (item.href || item.title));
    link.appendChild(posterOf(smallOf(item)));
    var text = link.appendChild(el('span', 'dl-pop__text'));
    var top = text.appendChild(el('span', 'dl-pop__top'));
    top.appendChild(el('span', 'dl-pop__name', item.title || ''));
    var ep = typeof item.season === 'number' && typeof item.episode === 'number' ? 'S' + item.season + ' E' + item.episode + ' · ' : '';
    top.appendChild(el('span', 'dl-pop__date', ep + whenOf(d)));
    var who = admin ? askedOf(item) : null;
    if (who) text.appendChild(who);
    return row;
  }

  function comingGroup(items) {
    var dated = items.map(function (i) { return [i, dayOf(i.date)]; }).filter(function (p) { return p[1]; });
    if (!dated.length) return null;
    var group = groupOf('coming', 'Coming up', dated.length);
    [['This week', function (n) { return n < 7; }], ['Later', function (n) { return n >= 7; }]].forEach(function (part) {
      var these = dated.filter(function (p) { return part[1](daysFromToday(p[1])); });
      if (!these.length) return;
      group.appendChild(el('p', 'dl-pop__when', part[0]));
      var ul = group.appendChild(el('ul', 'dl-pop__rows'));
      these.forEach(function (p) { ul.appendChild(comingRow(p[0], p[1])); });
    });
    return group;
  }

  /* What the pill already knows, in the shape /api/downloads gives, until its answer is in. */
  function fromStrip() {
    var known = window.MM.downloading && window.MM.downloading.last();
    if (!known || !Array.isArray(known.items)) return null;
    return {
      outage: known.outage || '',
      items: known.items.filter(function (i) { return i.state !== 'ready'; }).map(function (i) {
        return {
          key: i.key, title: i.title, state: i.state, progress: i.percent, minutes_left: i.minutes_left,
          poster_url: i.poster_url, small_poster_url: i.small_poster_url, title_ref: i.ref, mine: i.mine, line: i.line,
          fixing: i.fixing, attention: i.attention, attention_hint: i.attention_hint
        };
      })
    };
  }

  function itemsOf(answer) {
    var all = answer.items || [].concat(answer.hero ? [answer.hero] : [], answer.queue || []);
    return admin ? all : all.filter(function (i) { return i.mine === true; });
  }

  function draw() {
    if (!list) return;
    var answer = page || fromStrip();
    var model = JSON.stringify([answer, coming, failed, new Date(Date.now()).toDateString()]);
    if (model === drawn) return;
    drawn = model;
    // What had the focus comes back after the redraw: the same control of the same download.
    var focused = document.activeElement && list.contains(document.activeElement) ? document.activeElement : null;
    var owner = focused && focused.closest('.dl-pop__row');
    var focusKey = owner && owner.querySelector('[data-dl-key]').getAttribute('data-dl-key');
    var focusAct = focused && focused.classList.contains('dl-pop__act') ? focused.className : '';
    list.textContent = '';
    if (answer && answer.outage) list.appendChild(el('p', 'dl-pop__note', answer.outage));
    else if (failed && !page) list.appendChild(el('p', 'dl-pop__note', 'Can’t check downloads right now.'));
    var groups = { downloading: [], importing: [], attention: [], waiting: [] };
    itemsOf(answer || {}).forEach(function (item) {
      var say = sayOf(item);
      if (say) groups[say[0]].push([item, say]);
    });
    var rate = admin && page && page.rate > 0 ? (page.rate / 1048576).toFixed(1) + ' MB/s' : '';
    var any = false;
    [['downloading', 'Downloading', rate], ['importing', 'Importing'], ['attention', 'Needs attention'], ['waiting', 'Waiting to download']].forEach(function (g) {
      var rows = groups[g[0]];
      if (!rows.length) return;
      any = true;
      var group = list.appendChild(groupOf(g[0], g[1], rows.length, g[0] === 'downloading' && rows.some(function (r) { return !importing(r[0]); }) ? g[2] : ''));
      var ul = group.appendChild(el('ul', 'dl-pop__rows'));
      rows.forEach(function (r) { ul.appendChild(rowOf(r[0], r[1])); });
    });
    if (!any && !answer && !failed) {
      list.appendChild(el('p', 'dl-pop__note is-quiet', 'Checking downloads…'));
    } else if (!any) {
      var empty = list.appendChild(el('div', 'dl-pop__empty'));
      empty.appendChild(el('span', 'dl-pop__tick')).appendChild(icon('i-check'));
      var words = empty.appendChild(el('span', 'dl-pop__empty-words'));
      words.appendChild(el('b', '', 'Nothing downloading'));
      words.appendChild(el('span', '', admin ? 'Anything anyone asks for shows up here.' : 'Anything you ask for shows up here.'));
    }
    var soon = coming && comingGroup(coming);
    if (soon) list.appendChild(soon);
    if (focusKey) {
      var link = Array.prototype.filter.call(list.querySelectorAll('[data-dl-key]'), function (n) { return n.getAttribute('data-dl-key') === focusKey; })[0];
      var act = link && focusAct ? Array.prototype.filter.call(link.closest('.dl-pop__row').querySelectorAll('.dl-pop__act'), function (n) { return n.className === focusAct; })[0] : null;
      (act || link || list.closest('.dl-pop__panel') || list).focus({ preventScroll: true });
    }
  }

  function ask() {
    if (!list || asking === opening) return;
    var mine = asking = opening;
    window.MM.api.get('/api/downloads').then(function (answer) {
      if (mine !== opening) return;
      page = answer;
      failed = false;
    }, function () {
      if (mine === opening) failed = true;
    }).then(function () {
      if (asking === mine) asking = 0;
      if (mine !== opening || !list) return;
      draw();
      timer = window.setTimeout(ask, POLL_MS);
    });
  }

  function open(node, isAdmin) {
    list = node;
    admin = !!isAdmin;
    opening += 1;
    drawn = '';
    failed = false;
    var mine = opening;
    draw();
    ask();
    window.MM.api.get('/api/downloads/coming-up').then(function (answer) {
      if (mine !== opening) return;
      coming = Array.isArray(answer && answer.items) ? answer.items : [];
      draw();
    }, function () { /* Coming up is left out */ });
  }

  function close() {
    opening += 1;
    window.clearTimeout(timer);
    list = null;
  }

  // An abandon or a retry elsewhere changes what is listed.
  document.addEventListener('mediaman:downloads:refresh', function () { if (list) { window.clearTimeout(timer); ask(); } });

  window.MM = window.MM || {};
  window.MM.dlPanel = { open: open, close: close };
})();
