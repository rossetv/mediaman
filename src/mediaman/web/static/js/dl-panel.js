/* What the download pill opens (nav.js): the downloads, grouped as Ready, Downloading, Importing,
 * Needs attention, Waiting to download, Finished and, for an admin, those kept
 * because nobody could place their video, then Coming up from the calendar. An admin
 * sees everybody's, with who asked; a viewer only their own. While open it reads /api/downloads
 * every few seconds and Coming up once. While shut it reads both ahead, and /api/downloads again
 * whenever the pill's downloads change, so that it opens drawn in its final shape at once.
 *
 *   MM.dlPanel.open(list, admin)   fill *list* and keep it filled
 *   MM.dlPanel.close()             stop asking
 */
(function () {
  'use strict';

  var POLL_MS = 3000;
  var STALE_MS = 60000; // a held answer older than this is read again while the panel is shut
  var FAIL_MS = 10000; // after a failed read ahead, the first wait before the next; it doubles
  var FAIL_MAX_MS = 300000;
  // A read nobody asked for never takes the page to the sign-in.
  var QUIET = { stay: true };
  var DAY_MS = 86400000;
  var DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var ADMIN_FIX = 'Won’t finish until an admin sorts it out';
  var NO_ROOM = 'There’s no room on the disk for it';
  // A viewer is told no disk, only that it carries on by itself.
  var SPACE = {
    waiting: ['Waiting for space', 'It carries on by itself once there is room. An admin has been told.'],
    making_room: ['Making room', 'A moment: older titles are being evicted']
  };

  var list = null;
  var edged = null; // the list that already tells its panel when it has scrolled
  var admin = false;
  var page = null; // the last /api/downloads answer, kept from one opening to the next
  var coming = null; // the last Coming up, or null while unread
  var ahead = ''; // the pill's downloads as they were when *page* was read
  var aheadAt = 0; // when *page* was read
  var failWait = 0; // how long a read ahead that failed waits, while they fail
  var retryAt = 0; // no read ahead before this
  var reading = false; // a read ahead is under way
  var comingAhead = false; // Coming up has been read ahead, once a page
  var failed = false;
  var timer = null;
  var asking = 0; // the opening whose asking is under way
  var drawn = '';
  var opening = 0; // which opening an answer belongs to
  var armed = ''; // the download whose Try again asks to be pressed again
  var again = {}; // id -> true: tried again here, until the server's next answer says so itself
  var sending = {}; // id -> true: its Try again is on its way
  var LOOKING = 'Looking for another copy';

  var el = window.MM.dom.el;
  var icon = window.MM.dom.icon;
  var LABEL = window.MM.downloading.label;

  // Only an address of this site: what an answer says is opened as a link.
  function safe(href) {
    return typeof href === 'string' && href.charAt(0) === '/' && href.charAt(1) !== '/' && href.charAt(1) !== '\\' && !/[\t\n\r]/.test(href) ? href : '';
  }

  function importing(item) {
    return window.MM.downloading ? window.MM.downloading.importing(item.state, item.progress) : item.state === 'almost_ready';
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

  /* The words of what waits for room: a season is waited for as a whole, so it is named so. */
  function spaceOf(item) {
    return Object.prototype.hasOwnProperty.call(SPACE, item.space) ? SPACE[item.space] : null;
  }

  function seasonOf(item) {
    var seasons = {};
    (item.episodes || []).forEach(function (e) { var m = /S(\d+)\s*E/i.exec(String(e.label || '')); if (m) seasons[Number(m[1])] = true; });
    var each = Object.keys(seasons);
    return each.length === 1 ? 'Season ' + each[0] : '';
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

  /* The download as a row: [group, the line under its name, a second line, its share or "", whether it is looked for]. */
  function sayOf(item) {
    var state = item.state;
    if (state === 'ready' && item.playable === false) return ['importing', item.line || 'In your library soon', ''];
    if (state === 'ready') return ['ready', item.line || 'Ready to watch', ''];
    if (item.kept) return ['kept', item.attention, item.stopped];
    // A try for another copy that is over: nothing waits on it.
    if (item.finished) return ['finished', item.other_copy, item.other_copy_hint || ''];
    if ((state === 'needs_attention' || item.held_for_room) && searchingSoon(item)) return ['attention', LOOKING, admin ? item.attention || '' : '', '', true];
    if (state === 'needs_attention') {
      if (admin) return ['attention', item.attention || LABEL.needs_attention, item.attention_hint || item.stopped || ''];
      return item.held_for_room ? ['attention', NO_ROOM, item.stopped || ''] : ['attention', ADMIN_FIX, ''];
    }
    var space = spaceOf(item);
    if (space) return ['importing', space[0], admin ? item.attention_hint || '' : space[1], '', true];
    if (importing(item)) return ['importing', 'Moving into your library', ''];
    if (state === 'downloading') {
      var time = typeof item.minutes_left === 'number' ? window.MM.downloading.left(item.minutes_left) : '';
      return ['downloading', [time, sizeOf(item)].filter(Boolean).join(' · ') || 'Downloading', '', (item.progress || 0) + '%'];
    }
    if (state === 'queued') return ['waiting', ['Waiting its turn', sizeOf(item) && String(item.size_total)].filter(Boolean).join(' · '), ''];
    if (state === 'paused') return ['waiting', item.state_label || 'Paused', ''];
    if (state === 'searching' || state === 'stuck') {
      if (item.other_copy === 'looking') return ['waiting', LOOKING, '', '', true];
      if (item.other_copy) return ['waiting', item.other_copy, item.other_copy_hint || 'mediaman keeps looking'];
      var hint = String(item.search_hint || item.line || '').split(' · ')[0];
      return ['waiting', LABEL.searching + (hint ? ' · ' + hint.charAt(0).toLowerCase() + hint.slice(1) : ''), '', '', true];
    }
    return null;
  }

  function searchingSoon(item) { return !!again[item.id] || !!sending[item.id]; }
  /* One held for want of room may be swapped for another copy, or stopped, whether or not it is
     waited for. */
  function canTryAgain(item) {
    var stuck = item.kept || item.held_for_room || (item.state === 'needs_attention' && !!item.stopped);
    return admin && !!stuck && !!item.id && !searchingSoon(item);
  }
  // Abandon stops a search, so it is offered on what is searched for, and what is held for room.
  function canAbandon(item) {
    var searched = !!item.abandon_visible && (item.state === 'searching' || item.state === 'stuck');
    return admin && (searched || (!!item.held_for_room && !searchingSoon(item))) && !!item.id && !!(window.MM && window.MM.dlAbandon);
  }

  /* The poster at the size the list draws it; an answer from before there was one, at its own. */
  function smallOf(item) { return item.small_poster_url || item.poster_url; }

  /* With no picture, or one that fails (broken-poster.js), the box is the tinted stand-in with a
     glyph of its kind that a card draws (_watch.css). */
  function posterOf(item) {
    var art = el('span', 'dl-pop__poster');
    var url = safe(smallOf(item));
    art.setAttribute('data-tint', String(hue(item.title || '')));
    if (item.media_type === 'series' || item.media_type === 'tv' || item.kind === 'tv' || item.kind === 'show' || typeof item.season === 'number') art.setAttribute('data-tv', '');
    if (!url) {
      art.setAttribute('data-noart', '');
      return art;
    }
    var img = art.appendChild(document.createElement('img'));
    img.alt = '';
    img.loading = 'lazy';
    img.setAttribute('data-broken-on-error', '');
    img.src = url;
    return art;
  }

  /* A title's readable address, as Watch writes it (/movie/dune-tmdb438631): its number decides,
     the name before it is only for people. */
  function titleHref(ref, title) {
    var m = /^(movie|show)-([0-9]{1,18})$|^tmdb-(movie|tv)-([0-9]{1,10})$/.exec(ref);
    if (!m) return '';
    var name = String(title || '').normalize('NFKD').replace(/\p{Mn}/gu, '').toLowerCase()
      .replace(/[^a-z0-9]+/g, '-').replace(/^-+/, '').slice(0, 60).replace(/-+$/, '');
    var kind = m[1] || (m[3] === 'tv' ? 'show' : 'movie');
    return '/' + kind + '/' + (name ? name + '-' : '') + (m[2] || 'tmdb' + m[4]);
  }

  function rowOf(item, say) {
    var row = el('li', 'dl-pop__row');
    var href = titleHref(item.title_ref || '', item.title) || safe(item.href);
    var link = row.appendChild(el(href ? 'a' : 'div', 'dl-pop__item'));
    if (href) link.setAttribute('href', href);
    link.setAttribute('data-dl-key', String(item.id || item.key || item.title));
    link.appendChild(posterOf(item));
    var text = link.appendChild(el('span', 'dl-pop__text'));
    var top = text.appendChild(el('span', 'dl-pop__top'));
    var name = top.appendChild(el('span', 'dl-pop__name', item.title || 'A download'));
    var eps = spaceOf(item) ? seasonOf(item) : episodesOf(item);
    if (eps) name.appendChild(el('span', 'dl-pop__ep', eps));
    if (say[3]) top.appendChild(el('span', 'dl-pop__pct', say[3]));
    text.appendChild(el('span', 'dl-pop__line' + (say[4] ? ' is-looking' : say[0] === 'attention' ? ' is-alert' : say[0] === 'ready' ? ' is-ready' : ''), say[1]));
    if (say[2]) text.appendChild(el('span', 'dl-pop__hint', say[2]));
    var who = admin ? askedOf(item) : null;
    if (who) text.appendChild(who);
    if (say[0] === 'downloading' || (say[0] === 'importing' && !spaceOf(item))) {
      var bar = text.appendChild(el('span', 'dl-pop__bar' + (say[0] === 'importing' ? ' is-importing' : '')));
      bar.appendChild(el('i')).style.width = (say[0] === 'importing' ? 100 : Math.max(0, Math.min(100, item.progress || 0))) + '%';
    }
    // Its controls are icons at the row's end, named for a screen reader and under the pointer.
    var acts = null;
    function act(name, glyph, label, tip) {
      acts = acts || row.appendChild(el('div', 'dl-pop__acts'));
      var b = acts.appendChild(el('button', 'dl-pop__act is-' + name));
      b.type = 'button';
      b.setAttribute('data-act', name);
      b.setAttribute('aria-label', label);
      b.setAttribute('title', tip);
      b.appendChild(icon(glyph));
      return b;
    }
    var title = item.title || 'this download';
    // Play goes where the pill's Play goes; a link, so the panel closes as it is followed (nav.js).
    var play = item.state === 'ready' && item.playable !== false ? safe(item.href) : '';
    if (play) {
      acts = row.appendChild(el('div', 'dl-pop__acts'));
      var go = acts.appendChild(el('a', 'dl-pop__act is-play'));
      go.setAttribute('href', play);
      go.setAttribute('aria-label', 'Play ' + title);
      go.setAttribute('title', 'Play');
      go.appendChild(icon('i-play'));
    }
    if (canTryAgain(item)) {
      var redo = act('again', item.kept ? 'i-trash' : 'i-rotate-right', '', '');
      redo.setAttribute('data-title', title);
      if (item.kept) redo.setAttribute('data-removes', '');
      question(redo, armed === String(item.id));
      redo.addEventListener('click', function () {
        if (armed === String(item.id)) {
          disarm();
          if (item.kept) send(item, 'remove', 'Couldn’t remove it. Try again.', 'Removed the download of ' + title);
          else tryAgain(item);
          return;
        }
        disarm();
        armed = String(item.id);
        question(redo, true);
        redo.focus({ preventScroll: true });
      });
      // Safari would move the focus to the panel as it is pressed again, which lets the question go.
      redo.addEventListener('mousedown', function (e) { if (armed === String(item.id)) e.preventDefault(); });
    }
    if (item.finished && admin) act('clear', 'i-xmark', 'Clear ' + title, 'Clear').addEventListener('click', function () { send(item, 'clear', 'Couldn’t clear it. Try again.'); });
    if (canAbandon(item)) {
      var word = item.held_for_room ? 'Stop' : 'Abandon';
      var stop = act('abandon', 'i-xmark', word + ' ' + title, word);
      if (item.held_for_room) stop.setAttribute('data-held', '');
      stop.setAttribute('data-dl-id', String(item.id));
      stop.setAttribute('data-kind', item.media_type === 'movie' ? 'movie' : 'series');
      stop.setAttribute('data-title', item.title || '');
      stop.setAttribute('data-stuck-seasons', JSON.stringify(item.stuck_seasons || []));
      stop.setAttribute('data-poster', safe(smallOf(item)));
      stop.setAttribute('data-hue', String(hue(item.title || '')));
      stop.setAttribute('data-fact', String(item.search_hint || ''));
      stop.addEventListener('click', function () { window.MM.dlAbandon.open(stop); });
    }
    return row;
  }

  /* Try again is pressed twice: the first press turns its icon into the question, in place, so
     what is pressed next is still there to take the press. */
  function question(button, on) {
    var title = button.getAttribute('data-title');
    var removes = button.hasAttribute('data-removes');
    var named = removes ? 'Remove ' + title : 'Try ' + title + ' again';
    var word = removes ? 'Remove' : 'Try again';
    button.classList.toggle('is-armed', on);
    button.setAttribute('aria-label', on ? 'Confirm: ' + named.charAt(0).toLowerCase() + named.slice(1) : named);
    button.setAttribute('title', on ? 'Press again to ' + (removes ? 'remove it' : 'try it again') : word);
    var words = button.querySelector('.dl-pop__sure');
    if (on && !words) button.appendChild(el('span', 'dl-pop__sure', word));
    if (!on && words) words.remove();
  }

  function disarm() {
    var sure = armed && list && list.querySelector('.dl-pop__act.is-armed');
    armed = '';
    if (sure) question(sure, false);
  }

  // The row says what is happening, and drops its button, as soon as it is pressed.
  function tryAgain(item) {
    var title = item.title || 'this download';
    var id = String(item.id);
    function redraw() { drawn = ''; draw(); }
    sending[id] = true;
    redraw();
    window.MM.api.post('/api/downloads/' + encodeURIComponent(id) + '/try-again', {}).then(function () {
      delete sending[id];
      again[id] = true;
      redraw();
      window.UIFeedback.toast('Looking for another copy of ' + title, { variant: 'success' });
      window.clearTimeout(timer);
      ask();
    }, function (err) {
      delete sending[id];
      redraw();
      window.UIFeedback.error(window.MM.api.messageOf(err, 'Couldn’t try it again. Try again.'));
    });
  }

  /* Has the server do *what* with a row nothing comes of any more, which goes with it. */
  function send(item, what, sorry, said) {
    window.MM.api.post('/api/downloads/' + encodeURIComponent(String(item.id)) + '/' + what, {}).then(function () {
      if (said) window.UIFeedback.toast(said, { variant: 'success' });
      window.clearTimeout(timer);
      ask();
    }, function (err) {
      window.UIFeedback.error(window.MM.api.messageOf(err, sorry));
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
    link.appendChild(posterOf(item));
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

  /* What the pill knows, in the shape /api/downloads gives: *ready* those it says are done,
     which that answer leaves out, else the rest, until that answer is in. */
  function fromStrip(ready) {
    var known = window.MM.downloading && window.MM.downloading.last();
    if (!known || !Array.isArray(known.items)) return null;
    return {
      outage: known.outage || '',
      items: known.items.filter(function (i) { return (i.state === 'ready') === ready; }).map(function (i) {
        return {
          key: i.key, title: i.title, state: i.state, progress: i.percent, minutes_left: i.minutes_left,
          poster_url: i.poster_url, small_poster_url: i.small_poster_url, title_ref: i.ref, mine: i.mine, line: i.line,
          kind: i.kind, space: i.space, attention: i.attention, attention_hint: i.attention_hint, href: i.href, playable: i.playable
        };
      })
    };
  }

  function itemsOf(answer) {
    var all = answer.items || [].concat(answer.hero ? [answer.hero] : [], answer.queue || []);
    return admin ? all : all.filter(function (i) { return i.mine === true; });
  }

  /* The panel draws an edge under its header while the rows have scrolled up under it. */
  function edge() {
    if (list) list.parentNode.classList.toggle('is-scrolled', list.scrollTop > 0);
  }

  function draw() {
    if (!list) return;
    // What the pill knows of the rest has no Asked by and no controls: drawn, its rows would change
    // shape under the reader as the panel's own answer came in. It stands in only where that fails.
    var answer = page || (failed ? fromStrip(false) : null);
    var done = fromStrip(true);
    var model = JSON.stringify([answer, done, coming, failed, again, sending, new Date(Date.now()).toDateString()]);
    if (model === drawn) return;
    drawn = model;
    // What had the focus comes back after the redraw: the same control of the same download.
    var focused = document.activeElement && list.contains(document.activeElement) ? document.activeElement : null;
    var owner = focused && focused.closest('.dl-pop__row');
    var focusKey = owner && owner.querySelector('[data-dl-key]').getAttribute('data-dl-key');
    var focusAct = focused && focused.getAttribute('data-act');
    list.textContent = '';
    if (answer && answer.outage) list.appendChild(el('p', 'dl-pop__note', answer.outage));
    else if (failed) list.appendChild(el('p', 'dl-pop__note', 'Can’t check downloads right now.'));
    var groups = { ready: [], downloading: [], importing: [], attention: [], waiting: [], finished: [], kept: [] };
    // Ready lists only the reader's own, an admin's too: those the pill announces.
    var mine = done ? done.items.filter(function (i) { return i.mine === true; }) : [];
    itemsOf(answer || {}).concat(mine, (page && page.kept) || []).forEach(function (item) {
      var say = sayOf(item);
      if (say) groups[say[0]].push([item, say]);
    });
    var rate = admin && page && page.rate > 0 ? window.MM.dom.rate(page.rate) : '';
    var any = false;
    [['ready', 'Ready'], ['downloading', 'Downloading', rate], ['importing', 'Importing'], ['attention', LABEL.needs_attention], ['waiting', 'Waiting to download'], ['finished', 'Finished'], ['kept', 'Couldn’t be placed']].forEach(function (g) {
      var rows = groups[g[0]];
      if (!rows.length) return;
      any = true;
      var group = list.appendChild(groupOf(g[0], g[1], rows.length, g[0] === 'downloading' && rows.some(function (r) { return !importing(r[0]); }) ? g[2] : ''));
      var ul = group.appendChild(el('ul', 'dl-pop__rows'));
      rows.forEach(function (r) { ul.appendChild(rowOf(r[0], r[1])); });
    });
    // Where the downloads are not all known, the note above says so and nothing claims there are none.
    var unknown = (answer && answer.outage) || failed;
    if (!any && !answer && !failed) {
      list.appendChild(el('p', 'dl-pop__note is-quiet', 'Checking downloads…'));
    } else if (!any && !unknown) {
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
      var act = link && focusAct ? link.closest('.dl-pop__row').querySelector('[data-act="' + focusAct + '"]') : null;
      // A control that went with the redraw, as a confirmed Try again does, hands the focus to the
      // panel: on its row's link, Safari would draw the whole row as focused.
      (act || (focusAct ? null : link) || list.closest('.dl-pop__panel') || list).focus({ preventScroll: true });
    }
    edge();
  }

  function ask() {
    if (!list || asking === opening) return;
    var mine = asking = opening;
    // Marked before this asking, the server's answer has heard of the Try again and speaks for it.
    var heard = Object.keys(again);
    window.MM.api.get('/api/downloads').then(function (answer) {
      if (mine !== opening) return;
      page = answer;
      ahead = signOf(window.MM.downloading && window.MM.downloading.last());
      aheadAt = Date.now();
      failWait = retryAt = 0;
      failed = false;
      heard.forEach(function (id) { delete again[id]; });
    }, function () {
      if (mine === opening) failed = true;
    }).then(function () {
      if (asking === mine) asking = 0;
      if (mine !== opening || !list) return;
      draw();
      if (!document.hidden) timer = window.setTimeout(window.MM.api.poll(ask), POLL_MS);
    });
  }

  function signOf(known) {
    var items = (known && known.items) || [];
    return JSON.stringify([known && known.outage, items.map(function (i) { return [i.key, i.state]; })]);
  }

  /* Read while the panel is shut: at first, again whenever the pill's downloads come or go or
     change state or the answer held is a minute old, and as the pointer or the focus comes to the
     pill, so that what it opens on is the full answer, and is that of the moment. An answer read
     within *within* ms is not read again. */
  function readAhead(known, within) {
    if (list || reading || !document.getElementById('dl-pop') || Date.now() < retryAt) return;
    var sign = signOf(known);
    if (coming === null && !comingAhead) {
      comingAhead = true;
      window.MM.api.get('/api/downloads/coming-up', QUIET).then(function (answer) {
        if (coming === null) coming = Array.isArray(answer && answer.items) ? answer.items : [];
      }, function () { /* read when it opens */ });
    }
    if (sign === ahead && Date.now() - aheadAt < (within || STALE_MS)) return;
    reading = true;
    var mine = opening;
    window.MM.api.get('/api/downloads', QUIET).then(function (answer) {
      if (mine !== opening) return;
      page = answer;
      ahead = sign;
      aheadAt = Date.now();
      failWait = retryAt = 0;
    }, function () {
      failWait = Math.min(FAIL_MAX_MS, Math.max(FAIL_MS, failWait * 2));
      retryAt = Date.now() + failWait;
    }).then(function () {
      reading = false;
      // The pill may have heard more while this was read.
      if (mine === opening && ahead === sign) readAhead(window.MM.downloading.last());
    });
  }

  function open(node, isAdmin) {
    list = node;
    if (edged !== node) {
      edged = node;
      node.addEventListener('scroll', edge, { passive: true });
    }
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
    if (list) list.parentNode.classList.remove('is-scrolled');
    list = null;
    armed = '';
    failed = false;
    readAhead(window.MM.downloading && window.MM.downloading.last());
  }

  // Not asked while the tab is hidden; shown again, asked at once.
  document.addEventListener('visibilitychange', function () {
    if (!list) return;
    window.clearTimeout(timer);
    if (!document.hidden) ask();
  });

  // Escape lets a Try again that asks go, before the panel hears it and closes (nav.js).
  window.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || !armed || !list) return;
    e.preventDefault();
    e.stopPropagation();
    disarm();
  }, true);
  document.addEventListener('pointerdown', function (e) {
    if (armed && !(e.target && e.target.closest && e.target.closest('.dl-pop__act.is-armed'))) disarm();
  }, true);
  document.addEventListener('focusin', function (e) {
    if (armed && !(e.target && e.target.closest && e.target.closest('.dl-pop__act.is-armed'))) disarm();
  });

  // What the pill hears is drawn as it hears it: a title it says is ready is listed at once.
  if (window.MM.downloading && window.MM.downloading.subscribe) window.MM.downloading.subscribe(function (known) {
    if (list) draw();
    else readAhead(known);
  });

  // About to be opened, maybe: what it holds is brought up to date, unless it was just read.
  function nearPill(e) {
    if (!list && e.target && e.target.closest && e.target.closest('.dl-chip')) readAhead(window.MM.downloading && window.MM.downloading.last(), POLL_MS);
  }
  ['pointerover', 'pointerdown', 'focusin'].forEach(function (type) { document.addEventListener(type, nearPill, true); });

  // An abandon or a retry elsewhere changes what is listed.
  document.addEventListener('mediaman:downloads:refresh', function () { if (list) { window.clearTimeout(timer); ask(); } });

  window.MM = window.MM || {};
  window.MM.dlPanel = { open: open, close: close };
})();
