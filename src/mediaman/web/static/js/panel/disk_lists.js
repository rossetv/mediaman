/* The panel's lists behind Disk space: the titles that can go, what was evicted in the last few
   days, and each kind's titles, heaviest first. Keep, Delete and Re-download act from the rows.

   Needs core/api.js, core/dom.js, core/reauth.js, panel/parts.js, panel/controls.js, panel/disks.js,
   watch/core.js, watch/address.js and watch/admin.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;
  var icon = MM.dom.icon;
  var watch = window.MMWatch;
  var core = watch.core;
  var pane = D.querySelector('[data-you-group="disk"]');
  if (!pane) return;

  var LINE = 100; // titles of each disk's line
  var HEAVIEST = 8;
  var ASK_MS = 5000; // how long the question before a delete may take to be read
  var LIVE_MS = 2000; // between readings while room is made or a title comes back
  var IDLE_MS = 15000; // and otherwise, while a list is looked at
  var DONE_MS = 150; // keeps and deletes that end within this of each other ask for the figures once
  var AGAIN_FAST_MS = 5 * 60 * 1000; // how long a title asked for again is asked after often
  var PLAY_MS = 1300; // from Ready to Play
  var LEAVE_MS = 1400; // from Play to the row leaving the list
  var FADE_MS = 200; // a kept row fades before it goes
  var DAY = 86400000;
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
    'October', 'November', 'December'];
  var KINDS = {
    movie: { name: 'Films', unit: 'film', cls: 'space-c--movies', type: 'movies', word: 'Film' },
    tv: { name: 'TV', unit: 'show', cls: 'space-c--tv', type: 'tv', word: 'TV' },
    anime: { name: 'Anime', unit: 'show', cls: 'space-c--anime', type: 'anime', word: 'Anime' },
  };
  var PLACES = {
    'storage/reclaimable': 'reclaimable', 'storage/evicted': 'evicted', 'storage/films': 'movie',
    'storage/tv': 'tv', 'storage/anime': 'anime', 'storage/other': 'other',
  };
  var KEEP_FOR = [
    ['7 days', 'For 7 days'], ['30 days', 'For 30 days'], ['90 days', 'For 90 days'], ['forever', 'For good'],
  ];
  var WHY = {
    none_found: 'No copy found', hand_picked: 'Hand-picked copy', error: 'Couldn’t check',
    later_season_stays: 'A later season stays', hardlinked: 'Hardlinked: removing it frees no space',
    shared_file: 'Another title uses its files',
    unchecked: 'Not checked yet', not_tracked: 'Can’t be downloaded again',
    downloading: 'Downloading', queue_unreadable: 'Couldn’t check downloads',
    unreadable: 'Can’t be read', dates_unread: 'Dates can’t be read',
    cannot_delete: 'mediaman can’t delete its files', outside_folders: 'In a folder mediaman may not delete from',
    playing: 'Being watched now',
  };
  // The steps of a title on its way back at which nothing comes in yet.
  var HELD = { queued: true, searching: true, waiting_for_space: true, needs_attention: true };

  var at = null; // the list on show, by its name in PLACES
  var frames = {}; // each list's frame, built the first time it is shown
  var got = {}; // what each list was last answered, by its key
  var failed = {};
  var lost = false; // the disks' own reading did not come
  var mark = ''; // the reading the lists on show go with
  var asked = 0;
  var cut = { movie: 'all', tv: 'all', anime: 'all' };
  var keeping = {};
  var deleting = {};
  var said = {}; // by title: why nothing was deleted
  var undone = {}; // by kind: an id of each title a delete did not finish, listed however small it is now
  var again = {}; // the evicted rows on their way back, by id
  var asking = false; // a question before a delete is being read: one at a time
  var pollTimer = null;
  var doneTimer = 0;

  /* ── Words ── */

  function nb(text) { return String(text).replace(/ /g, '\u00a0'); }
  function size(n) { return nb(MM.panel.disks.size(n)); }
  function plural(n, one) { return Number(n).toLocaleString('en-GB') + ' ' + (n === 1 ? one : one + 's'); }
  function capital(s) { return s.charAt(0).toUpperCase() + s.slice(1); }
  function dayOf(d) { return d.getDate() + '\u00a0' + MONTHS[d.getMonth()]; }
  function sameDay(a, b) { return a.toDateString() === b.toDateString(); }

  function whenOf(iso) {
    var d = new Date(iso);
    var now = new Date(Date.now());
    if (sameDay(d, now)) return 'Today';
    return sameDay(d, new Date(now.getTime() - DAY)) ? 'Yesterday' : dayOf(d);
  }

  function ago(iso) {
    var days = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / DAY));
    if (days < 1) return 'today';
    if (days === 1) return 'yesterday';
    if (days < 7) return days + '\u00a0days ago';
    if (days < 14) return 'last week';
    if (days < 61) return Math.round(days / 7) + '\u00a0weeks ago';
    var months = Math.round(days / 30.44);
    return months < 24 ? months + '\u00a0months ago' : Math.floor(days / 365.25) + '\u00a0years ago';
  }

  function whyWords(code) { return WHY[code] || 'Can’t be downloaded again'; }
  function watched(iso) { return iso ? 'Watched ' + ago(iso) : 'Never watched'; }
  function seasonWord(n) { return n ? 'Season ' + n : 'Specials'; }
  function joined(title) { return String(title).replace(/ · Season (\d+)/g, '\u00a0·\u00a0Season\u00a0$1'); }

  /* ── The disks' figures ── */

  function stats() { return MM.panel.disks.data(); }
  function disks() { return (stats() && stats().storage.disks) || []; }
  function diskOf(key) { return disks().filter(function (d) { return d.key === key; })[0] || null; }
  function idle() { return !!stats().storage.would_be; }

  function said503() {
    return JSON.stringify(stats(), function (k, v) { return k === 'reading' || k === 'outdated' ? undefined : v; });
  }

  /* ── Rows ── */

  function poster(item) {
    var box = el('span', 'gl-poster');
    var src = core.safePath(item.poster_url);
    if (src) box.appendChild(el('img', null, null, { src: src, alt: '', loading: 'lazy', 'data-broken-on-error': '' }));
    return box;
  }

  function titleLink(node, ref, title) {
    watch.address.name(ref, title);
    node.setAttribute('href', watch.address.path('/#title=' + encodeURIComponent(ref)));
    node.setAttribute('data-title-ref', ref);
    node.setAttribute('data-title', title);
    return node;
  }

  /* A row: the poster and words, which lead to the title where it has a page, then the rest. */
  function row(key, item, name, part, line, after) {
    var words = el('span', 'gl-row__t', [joined(name), part && el('em', null, part), el('small', null, line)]);
    var what = item.ref ? titleLink(el('a', 'dk-what'), item.ref, item.show_title || name)
      : el('span', 'dk-what');
    if (item.ref) what.setAttribute('data-f', 'title:' + key);
    what.append(poster(item), words);
    return el('li', null, [what].concat(after), { 'data-id': key });
  }

  function sizeCell(bytes) { return el('span', 'gl-row__v', size(bytes)); }

  // The size stands by the words as well, for a screen too narrow for its own column.
  function sized(line, bytes) { return [line, el('span', 'dk-psize', size(bytes))]; }

  function press(cls, label, key, fn, attrs) {
    var b = el('button', cls, label, Object.assign({ type: 'button', 'data-changes': '', 'data-f': key }, attrs));
    b.addEventListener('click', function () { if (b.getAttribute('aria-disabled') !== 'true') fn(b); });
    return b;
  }

  function keepButton(key, title, fn) {
    var b = press('gl-btn dk-keep', 'Keep', 'keep:' + key, function () { keepMenu(b, fn); },
      { 'aria-label': 'Keep ' + title });
    if (keeping[key]) {
      b.setAttribute('aria-disabled', 'true');
      b.setAttribute('aria-busy', 'true');
    }
    return b;
  }

  function group(rows) { return el('ul', 'gl-group dk-list', rows); }

  function title(words, sum) {
    return el('h3', 'gl-title', [el('span', null, words), sum && el('span', 'dk-sum', sum)]);
  }

  function skeleton() {
    var rows = [];
    for (var i = 0; i < 5; i++) rows.push(el('li', null, [el('i', 'skel dk-skel'), el('i', 'skel dk-skel--line')]));
    return el('ul', 'gl-group dk-list', rows, { 'aria-busy': 'true', 'aria-label': 'Loading titles' });
  }

  function failure(words, retry) {
    return MM.parts.note({ title: words, action: { label: 'Try again', onPress: retry } });
  }

  /* Draws *nodes* into *box*, unless it shows them already, and keeps the focus where it was. */
  function fill(box, nodes, drawn) {
    if (box.__drawn === drawn) return;
    box.__drawn = drawn;
    var held = D.activeElement;
    var inside = held && box.contains(held);
    var key = inside && held.getAttribute('data-f');
    var index = inside ? rowsOf(box).indexOf(held.closest('li')) : -1;
    box.replaceChildren.apply(box, nodes);
    if (!inside) return;
    var to = key && box.querySelector('[data-f="' + key + '"]');
    if (!to && index >= 0) {
      var rows = rowsOf(box);
      var next = rows[Math.min(index, rows.length - 1)];
      // The same button of the next row, where it has one.
      var same = key && '[data-f^="' + key.split(':')[0] + ':"]';
      to = next && ((same && next.querySelector(same)) || next.querySelector('[data-f]'));
    }
    (to || box.parentNode.querySelector('h3')).focus({ preventScroll: true });
  }

  function rowsOf(box) { return Array.prototype.slice.call(box.querySelectorAll('li')); }

  /* ── The frames ── */

  function lead(cls) {
    var h = el('h3', null, null, { tabindex: '-1' });
    var p = el('p');
    return { el: el('div', 'gl-lead' + (cls ? ' ' + cls : ''), [h, p]), h: h, p: p };
  }

  function sectionOf(name) {
    return pane.querySelector('[data-dkl="' + name + '"]');
  }

  function frame(name) {
    if (frames[name]) return frames[name];
    var kind = KINDS[name];
    var f = { lead: lead(kind ? kind.cls : name === 'other' ? 'space-c--other' : ''), body: el('div') };
    var parts = [f.lead.el];
    if (kind) {
      f.bar = el('span', 'gl-bar dk-kbar ' + kind.cls, el('i'), { 'aria-hidden': 'true' });
      f.cut = MM.controls.segments({
        label: 'Show', value: cut[name], options: [['all', 'All'], ['room', 'Can go'], ['stays', 'Stays']],
        onChange: function (v) {
          cut[name] = v;
          draw();
          load();
        },
      });
      // Cutting the list changes nothing, so it works while mediaman isn't answering.
      f.cut.el.querySelectorAll('[data-changes]').forEach(function (b) { b.removeAttribute('data-changes'); });
      var library = el('a', 'gl-link', 'Library settings', { href: '/?you=settings/libraries' });
      parts.push(f.bar, el('div', 'dk-bar2', [f.cut.el, library]));
      f.lead.dot = el('i', 'space-dot', null, { 'aria-hidden': 'true' });
    }
    parts.push(f.body);
    if (name === 'other') f.lead.dot = el('i', 'space-dot', null, { 'aria-hidden': 'true' });
    sectionOf(name).replaceChildren.apply(sectionOf(name), parts);
    frames[name] = f;
    return f;
  }

  function say(node, words) { if (node.textContent !== words) node.textContent = words; }

  function headline(f, words) {
    if (f.lead.h.__words === words) return;
    f.lead.h.__words = words;
    f.lead.h.replaceChildren.apply(f.lead.h, f.lead.dot ? [f.lead.dot, D.createTextNode(words)] : [D.createTextNode(words)]);
  }

  /* ── Each kind, heaviest first ── */

  function heavyKey(k) { return k + '|' + cut[k]; }

  // A kind that lies only on disks that cannot be read.
  function unreadKind(kind) {
    var keys = kind.disks || [];
    return keys.length > 0 && keys.every(function (key) { var d = diskOf(key); return d && d.readable === false; });
  }

  // Why eviction is held on the disks a kind lies on, each reason once.
  function holdWords(kind) {
    var words = (kind.disks || []).map(function (key) {
      var d = diskOf(key);
      var who = d && 'the ' + d.path + ' disk';
      switch (d && d.held_by) {
        case 'limit': return 'The day’s limit holds eviction on ' + who + '.';
        case 'stopped': return 'Eviction has stopped on ' + who + '.';
        case 'untrusted': return capital(who) + ' can’t be read, so nothing on it is evicted.';
        case 'downloads_off': return 'Downloads are off, so nothing is evicted.';
        case 'not_moved_in': return 'A library is being brought in, so nothing is evicted.';
        default: return '';
      }
    });
    return words.filter(function (w, i) { return w && words.indexOf(w) === i; }).join(' ');
  }

  function roomWords(kind) {
    var room = kind.reclaimable_bytes || 0;
    if (idle()) return room ? size(room) + ' would go if automatic eviction were on.' : 'Nothing would go.';
    var holds = holdWords(kind);
    if (room) return size(room) + ' can go when a disk needs room.' + (holds && ' ' + holds);
    return holds || 'Nothing can go now.';
  }

  function heavyLine(item) {
    if (said[item.media_item_id]) return [el('b', 'gl-amber', 'Not deleted. '), said[item.media_item_id]];
    if (item.tag === 'kept') return sized('Kept', item.size_bytes);
    if (item.tag === 'arrived_today') return sized('Arrived today, so it stays at least a day', item.size_bytes);
    if (item.tag === 'not_reclaimable') return sized(whyWords(item.why), item.size_bytes);
    return sized(watched(item.last_watched_at), item.size_bytes);
  }

  function heavyRow(k, item) {
    var key = String(item.media_item_id);
    var after = [sizeCell(item.size_bytes)];
    if (item.tag === 'reclaimable') {
      after.push(keepButton(key, item.title, function (duration) { keep(item, duration); }));
    } else {
      after.push(el('span', 'dk-keep-gap', null, { 'aria-hidden': 'true' }));
    }
    if (item.media_ids.length) {
      var del = press('dk-del', icon('i-trash'), 'del:' + key, function () { askDelete(k, item); },
        { 'aria-label': 'Delete ' + item.title, title: 'Delete' });
      after.push(del);
    }
    var part = item.seasons ? plural(item.seasons, 'season') : '';
    var li = row(key, item, item.title, part, heavyLine(item), after);
    if (deleting[key]) {
      li.classList.add('is-deleting');
      li.setAttribute('aria-busy', 'true');
    }
    return li;
  }

  function noneWords(k) {
    var units = KINDS[k].unit + 's';
    if (cut[k] === 'room') return 'No ' + units + ' can go now.';
    if (cut[k] === 'stays') return 'Every one of these ' + units + ' can go.';
    return 'No ' + units + ' in the library yet.';
  }

  function drawKind(k) {
    var f = frame(k);
    var s = stats();
    var kind = s.storage.kinds[k] || { size_bytes: 0, titles: 0 };
    var unread = unreadKind(kind);
    var room = unread ? 0 : kind.reclaimable_bytes || 0;
    headline(f, unread ? 'Can’t be read' : size(kind.size_bytes));
    var count = plural(kind.titles || 0, KINDS[k].unit) + (kind.kept ? ', ' + kind.kept + ' kept' : '') + '. ';
    say(f.lead.p, unread ? 'Nothing on it is evicted until it answers.'
      : kind.titles ? count + roomWords(kind) : 'No ' + KINDS[k].unit + 's in the library yet.');
    f.bar.hidden = unread; // a share of what can't be read says nothing
    f.bar.firstChild.style.width = kind.size_bytes ? 100 - 100 * room / kind.size_bytes + '%' : '0';
    var key = heavyKey(k);
    var data = got[key];
    if (!data) {
      if (failed[key]) return fill(f.body, [failure('Couldn’t load the titles.', load)], 'failed');
      return fill(f.body, [skeleton()], 'loading');
    }
    var nodes = [data.items.length ? group(data.items.map(function (i) { return heavyRow(k, i); }))
      : el('p', 'gl-note', noneWords(k))];
    if (data.titles > data.items.length && cut[k] !== 'room') {
      var note = el('p', 'gl-note', 'The heaviest of ' + data.titles + (cut[k] === 'stays' ? ' that stay' : '') + ', first. ');
      if (cut[k] === 'all') {
        note.appendChild(el('a', 'gl-link dk-in', 'See all ' + data.titles + ' by size',
          { href: '/?all=library&type=' + KINDS[k].type + '&sort=size' }));
      }
      nodes.push(note);
    }
    fill(f.body, nodes, JSON.stringify([data, keeping, deleting, said]));
  }

  /* ── Other ── */

  function drawOther() {
    var f = frame('other');
    var kind = stats().storage.kinds.other || { size_bytes: 0 };
    headline(f, size(kind.size_bytes));
    say(f.lead.p, 'Extras, subtitles and files Plex does not list. mediaman never evicts these.');
    var rows = disks().filter(function (d) { return d.readable === false || d.other_bytes > 0; }).map(function (d) {
      return el('li', 'gl-row', [el('span', 'gl-row__t', d.path),
        el('span', 'gl-row__v', d.readable === false ? 'Can’t be read' : size(d.other_bytes))]);
    });
    fill(f.body, rows.length ? [title('Where it is'), el('ul', 'gl-group dk-where', rows)] : [],
      JSON.stringify(disks().map(function (d) { return [d.path, d.readable, d.other_bytes]; })));
  }

  /* ── Every title that can go ── */

  function lineWhen(it) {
    if (it.after_season !== null && it.after_season !== undefined) return 'Goes after season ' + it.after_season;
    if (it.last_watched_at) return 'Watched ' + ago(it.last_watched_at);
    return 'Never watched' + (it.added_at ? '\u00a0·\u00a0added ' + ago(it.added_at) : '');
  }

  function making(key) {
    return (stats().notices || []).some(function (n) { return n.kind === 'making_room' && n.disk === key; });
  }

  function lineRow(it, front, key) {
    var id = String(it.media_item_id);
    var line = front ? (making(key) ? 'Evicting now' : 'Goes next. ' + lineWhen(it)) : lineWhen(it);
    var part = it.season_number === null || it.season_number === undefined ? '' : seasonWord(it.season_number);
    return row(id, it, it.show_title || it.title, part, sized(line, it.size_bytes), [
      sizeCell(it.size_bytes), keepButton(id, it.title, function (duration) { keep(it, duration); }),
    ]);
  }

  // Why a disk has no line.
  function noLine(d) {
    var disk = diskOf(d.key);
    if (disk && disk.readable === false) return 'This disk can’t be read, so nothing on it is evicted.';
    var holds = Object.keys(KINDS).some(function (k) {
      return (((stats().storage.kinds[k] || {}).disks) || []).indexOf(d.key) >= 0;
    });
    return holds ? 'Nothing here can go: what is left is kept, being watched, arrived today or can’t be deleted.'
      : 'Nothing of your library is on this disk yet.';
  }

  function diskSum(d) {
    var disk = diskOf(d.key) || d;
    if (disk.readable === false) return 'can’t be read';
    if (disk.held_by === 'limit') return 'held for today';
    if (disk.held_by) return 'eviction stopped';
    return d.items.length ? size(idle() ? d.evictable_bytes : d.reclaimable_bytes) : '';
  }

  function diskPart(d) {
    var disk = diskOf(d.key);
    var stuck = idle() || (disk && ['untrusted', 'stopped', 'downloads_off'].indexOf(disk.held_by) >= 0);
    var out = [title(d.path, diskSum(d))];
    if (!d.items.length) return out.concat(el('p', 'gl-note', noLine(d)));
    out.push(group(d.items.map(function (it, i) { return lineRow(it, i === 0 && !stuck, d.key); })));
    if (d.more > 0) {
      out.push(el('p', 'gl-note', el('a', 'gl-link dk-in', 'and ' + d.more + ' more',
        { href: '/?all=library&sort=next' })));
    }
    return out;
  }

  function neverRow(it) {
    var line = it.status === 'unchecked' ? WHY.unchecked : whyWords(it.reason);
    if (it.copy_found_at || it.reason === 'none_found') {
      line += '\u00a0·\u00a0checked ' + ago(it.copy_found_at || it.untouched_at || it.added_at);
    }
    var part = it.season_number === null || it.season_number === undefined ? '' : seasonWord(it.season_number);
    return row(String(it.media_item_id), it, it.show_title || it.title, part, sized(line, it.size_bytes),
      [sizeCell(it.size_bytes)]);
  }

  function drawReclaimable() {
    var f = frame('reclaimable');
    var data = got.reclaimable;
    if (!data) {
      headline(f, 'Next to go');
      say(f.lead.p, '');
      if (failed.reclaimable) return fill(f.body, [failure('Couldn’t load what can go.', load)], 'failed');
      return fill(f.body, [skeleton()], 'loading');
    }
    var n = data.summary.titles;
    headline(f, n ? plural(n, 'title') + (idle() ? ' would go, ' : ' can go, ') + size(data.summary.bytes)
      : 'Nothing can go now');
    var off = idle() || (stats().foot || {}).state === 'downloads_off';
    say(f.lead.p, off ? 'Nothing is evicted now. This is the order it would go in, the longest untouched first.'
      : 'The longest untouched goes first, and only when a disk needs room.');
    var nodes = [].concat.apply([], data.disks.map(diskPart));
    if (data.not_reclaimable.length) {
      nodes.push(title('Never evicted'), group(data.not_reclaimable.map(neverRow)));
    }
    fill(f.body, nodes, JSON.stringify([data, keeping, disks(), stats().notices]));
  }

  /* ── Evicted ── */

  function groupKey(g) {
    return [g.day, g.for_title || '', g.keep_free_disk || '', g.reason || '', !!g.for_new].join('|');
  }

  function groupWords(g) {
    if (g.reason) return g.reason;
    if (g.for_title) return 'for ' + joined(g.for_title);
    if (g.for_new) return 'to keep room for new titles';
    if (!g.keep_free_disk) return '';
    return 'to keep ' + (g.keep_free_bytes ? size(g.keep_free_bytes) + ' free' : 'space free') + ' on ' + g.keep_free_disk;
  }

  /* The groups to show: the server's, and those on their way back it no longer lists. */
  function groupsShown() {
    // A title that is back is not evicted any more, whatever an answer asked for earlier says.
    var back = function (it) { var a = again[String(it.id)]; return a && a.gone; };
    var groups = got.evicted.groups.map(function (g) {
      return Object.assign({}, g, { items: g.items.filter(function (it) { return !back(it); }) });
    });
    Object.keys(again).forEach(function (id) {
      var a = again[id];
      if (a.gone) return;
      var g = groups.filter(function (x) { return groupKey(x) === a.group; })[0];
      if (!g) {
        g = Object.assign({}, a.groupData, { items: [] });
        groups.push(g);
        groups.sort(function (x, y) { return Date.parse(y.at) - Date.parse(x.at); });
      }
      if (!g.items.some(function (it) { return String(it.id) === id; })) g.items.push(a.item);
    });
    return groups.filter(function (g) { return g.items.length; });
  }

  function lastLine(it) {
    if (it.minutes_in) return 'Your place is kept: ' + plural(it.minutes_in, 'minute') + ' in';
    if (it.last_watched_at) return (it.kind === 'movie' ? 'Last watched ' : 'Show last watched ') + ago(it.last_watched_at);
    return (KINDS[it.kind] || KINDS.tv).word;
  }

  function stepWords(a) {
    if (a.step === 'queued') return 'Queued';
    if (HELD[a.step]) return MM.downloading.label[a.step];
    if (a.step === 'downloading') return 'Downloading ' + a.pct + '%';
    if (a.step === 'arriving') return 'Almost ready';
    return a.step === 'ready' ? 'Ready' : 'Play';
  }

  function paintGo(b, a, name) {
    var words = stepWords(a);
    say(b, words);
    b.setAttribute('aria-label', a.step === 'play' ? 'Play ' + name : name + ': ' + words);
    b.setAttribute('aria-disabled', String(a.step !== 'play'));
    // Playing changes nothing, so it works while mediaman isn't answering.
    if (a.step === 'play') b.removeAttribute('data-changes');
  }

  function goButton(id, it) {
    var a = again[id];
    var b = el('button', 'gl-btn dk-go', 'Re-download', {
      type: 'button', 'data-changes': '', 'data-f': 'again:' + id, 'aria-label': 'Re-download ' + it.title,
    });
    b.addEventListener('click', function () {
      if (again[id]) {
        if (again[id].step === 'play') play(again[id]);
      } else if (b.getAttribute('aria-disabled') !== 'true') {
        redownload(id);
      }
    });
    if (a) paintGo(b, a, it.title);
    return b;
  }

  function evictedRow(it) {
    var id = String(it.id);
    var after = [sizeCell(it.size_bytes)];
    if (it.redownload) after.push(goButton(id, it));
    return row(id, it, it.title, '', sized(lastLine(it), it.size_bytes), after);
  }

  function drawEvicted() {
    var f = frame('evicted');
    var data = got.evicted;
    var link = el('a', 'gl-link dk-in', 'Activity', { href: '/?you=history' });
    if (!data) {
      headline(f, 'Evicted');
      say(f.lead.p, '');
      if (failed.evicted) return fill(f.body, [failure('Couldn’t load what was evicted.', load)], 'failed');
      return fill(f.body, [skeleton()], 'loading');
    }
    var groups = groupsShown();
    var rows = [].concat.apply([], groups.map(function (g) { return g.items; }));
    var off = stats() && stats().mode === 'off';
    var bytes = rows.reduce(function (n, it) { return n + (it.size_bytes || 0); }, 0);
    // A group with a reason of its own left with its disk.
    var left = groups.some(function (g) { return g.reason; }) ? ' not here any more, ' : ' evicted, ';
    var words = rows.length ? plural(rows.length, 'title') + left + size(bytes)
      : off ? 'Nothing has been evicted' : 'Nothing in the last ' + data.days + ' days';
    headline(f, words);
    // With nothing listed, the headline has said how far back that is.
    var note = rows.length ? 'In the last ' + data.days + ' days. Your place in each is kept. '
      : off ? 'Automatic eviction is off, so nothing is evicted to make room. ' : '';
    if (f.lead.p.__note !== note) {
      f.lead.p.__note = note;
      f.lead.p.replaceChildren(D.createTextNode(note), link);
    }
    var nodes = [].concat.apply([], groups.map(function (g) {
      return [title(whenOf(g.at), groupWords(g)), group(g.items.map(evictedRow))];
    }));
    fill(f.body, nodes, JSON.stringify(groups));
  }

  /* ── Drawing and loading ── */

  function draw() {
    if (!at) return;
    var section = sectionOf(at);
    if (!stats()) {
      frames[at] = null;
      section.replaceChildren(lost
        ? failure('Couldn’t load storage', function () { MM.panel.disks.again(); })
        : skeleton());
      return;
    }
    if (at === 'reclaimable') drawReclaimable();
    else if (at === 'evicted') drawEvicted();
    else if (at === 'other') drawOther();
    else drawKind(at);
  }

  function urlOf(name) {
    if (name === 'reclaimable') return ['reclaimable', '/api/dashboard/reclaimable?limit=' + LINE];
    if (name === 'evicted') return ['evicted', '/api/dashboard/evicted'];
    if (!KINDS[name]) return null;
    var url = '/api/dashboard/heaviest?kind=' + name + '&limit=' + HEAVIEST +
      (cut[name] === 'all' ? '' : '&part=' + cut[name]) +
      (undone[name] || []).map(function (id) { return '&also=' + encodeURIComponent(id); }).join('');
    return [heavyKey(name), url];
  }

  function load() {
    var want = at && urlOf(at);
    if (!want) return;
    var key = want[0];
    var mine = ++asked;
    failed[key] = false;
    MM.api.get(want[1]).then(function (data) {
      if (mine !== asked) return;
      got[key] = data;
      draw();
      if (data.reading) setTimeout(function () { if (mine === asked && looked()) load(); }, LIVE_MS);
    }, function (err) {
      if (mine !== asked) return;
      // A first reading still under way is waited for, not said to have failed.
      if (err && err.data && err.data.detail && err.data.detail.reading) {
        setTimeout(function () { if (mine === asked && looked()) load(); }, LIVE_MS);
        return;
      }
      failed[key] = !got[key];
      // Asked again with the next reading of the disks.
      mark = '';
      draw();
    });
  }

  function reload() {
    mark = '';
    MM.panel.disks.again();
  }

  /* ── Keep ── */

  function keepMenu(button, then) {
    MM.parts.menu(button, KEEP_FOR.map(function (o) { return { value: o[0], label: o[1], changes: true }; }),
      null, then);
  }

  function readOf(keep) {
    return keep ? { action: keep.action, execute_at: keep.execute_at, kept_at: keep.kept_at } : null;
  }

  function seasonsRead(rk) {
    return MM.api.get('/api/show/' + rk + '/seasons').then(function (data) {
      var seasons = {};
      data.seasons.forEach(function (s) { seasons[s.id] = readOf(s.keep); });
      return { show: readOf(data.show_kept), seasons: seasons };
    });
  }

  function confirmed(url, body, what) {
    return MM.reauth.run(function () { return MM.api.post(url, body); }, { what: what });
  }

  // Kept too late: its files may be gone already, and the server says so.
  function tooLate(data) { return data && data.deletion_running && data.message; }

  /* A show listed as one is kept whole: the seasons that have a keep of their own keep it. Resolves
     as sendKeep does, with no undo where what it wrote can't be read. */
  function keepWhole(item, duration) {
    var rk = encodeURIComponent(item.show_rating_key);
    var ids;
    return seasonsRead(rk).then(function (was) {
      ids = Object.keys(was.seasons).filter(function (id) { return !was.seasons[id]; });
      return confirmed('/api/show/' + rk + '/keep', { duration: duration, season_ids: ids }, 'shorten this keep');
    }).then(function (data) {
      if (tooLate(data)) return { late: data.message };
      // The show is kept by now: only the reading for its Undo may fail unsaid.
      return seasonsRead(rk).then(function (made) {
        return { undo: function () { return unkeepWhole(rk, ids, made); } };
      }, function () { return {}; });
    });
  }

  /* The show's keep goes, and then each keep this one gave a season: the others stay as they were. */
  function unkeepWhole(rk, ids, made) {
    var what = 'stop keeping this';
    return ids.reduce(function (chain, id) {
      return chain.then(function () {
        return confirmed('/api/media/' + encodeURIComponent(id) + '/unprotect', { read: made.seasons[id] }, what);
      });
    }, confirmed('/api/show/' + rk + '/remove', { read: made }, what));
  }

  /* Keeps *item* and resolves {undo, late}: what takes the keep off again, where that is known, and
     what to say where it may have come too late. */
  function sendKeep(item, duration) {
    if (item.seasons) return keepWhole(item, duration);
    var id = encodeURIComponent(item.media_item_id);
    return MM.api.postForm('/api/media/' + id + '/keep', { duration: duration, read_action: 'none' }).then(function (data) {
      if (tooLate(data)) return { late: data.message };
      var made = data && data.keep;
      return { undo: made && function () { return confirmed('/api/media/' + id + '/unprotect', { read: made }, 'stop keeping this'); } };
    });
  }

  function keep(item, duration) {
    var id = String(item.media_item_id);
    if (keeping[id]) return;
    keeping[id] = true;
    draw();
    var name = item.title;
    var span = duration === 'forever' ? 'for good' : 'for ' + duration;
    sendKeep(item, duration).then(function (kept) {
      if (kept.late) MM.parts.say(kept.late);
      else MM.parts.say(name + ' stays ' + span, kept.undo ? { undo: function () { unkeep(name, kept.undo); } } : {});
      // A kept title leaves what can go, and stays in its kind's list, marked kept.
      var li = at === 'reclaimable' && sectionOf(at).querySelector('li[data-id="' + id + '"]');
      if (!li) return leave();
      li.classList.add('is-going');
      setTimeout(leave, FADE_MS);
      function leave() {
        delete keeping[id];
        if (got.reclaimable) {
          got.reclaimable.disks.forEach(function (d) {
            d.items = d.items.filter(function (it) { return String(it.media_item_id) !== id; });
          });
        }
        draw();
        reload();
      }
    }, function (err) {
      delete keeping[id];
      draw();
      if (err && err.error === 'reauth_cancelled') return;
      MM.parts.say(MM.api.messageOf(err, 'Couldn’t keep ' + name + '. Try again.'), { error: true });
    });
  }

  function unkeep(name, undo) {
    undo().then(function () {
      MM.parts.say('Keep undone for ' + name + '.');
      reload();
    }, function (err) {
      reload();
      if (err && err.error === 'reauth_cancelled') return;
      MM.parts.say(MM.api.messageOf(err, 'Couldn’t undo for ' + name + '. It stays kept.'), { error: true });
    });
  }

  /* ── Delete ── */

  function adminSays(phase, id) {
    D.dispatchEvent(new CustomEvent('mm:watch-admin', { detail: { phase: phase, action: 'delete', id: String(id) }, bubbles: true }));
  }

  /* What a Delete of *item* would take, read now: its row may be older than the library.
     Rejects when that cannot be had in time. */
  function readQuestion(item) {
    var of = item.show_rating_key ? 'show=' + encodeURIComponent(item.show_rating_key)
      : 'media_id=' + encodeURIComponent(item.media_ids[0]);
    return new Promise(function (resolve, reject) {
      var late = setTimeout(reject, ASK_MS);
      MM.api.get('/api/dashboard/delete-question?' + of).then(function (data) {
        clearTimeout(late);
        resolve(data);
      }, function (err) { clearTimeout(late); reject(err); });
    });
  }

  function refused(key, words) {
    said[key] = words;
    draw();
  }

  function askDelete(k, item) {
    var key = String(item.media_item_id);
    if (asking || deleting[key]) return;
    asking = true;
    delete said[key];
    deleting[key] = true;
    draw();
    readQuestion(item).then(function (read) {
      asking = false;
      delete deleting[key];
      draw();
      // Never a question over a list that has gone meanwhile.
      if (at !== k) return;
      if (!read.items.length) {
        refused(key, 'No longer in the library.');
        reload();
        return;
      }
      confirmDelete(k, item, read);
    }, function () {
      asking = false;
      delete deleting[key];
      refused(key, 'Couldn’t check it. Try again.');
    });
  }

  function deleteBody(seasons, bytes) {
    var what = seasons > 1 ? 'all ' + seasons + ' seasons of the show and their '
      : seasons ? 'the show and its ' : 'the film and its ';
    return 'This deletes ' + what + size(bytes) + ' of files. It can’t be undone.';
  }

  /* Off every list of its kind at once, so the next answer only adds what moves up into its place. */
  function forget(k, key) {
    ['all', 'room', 'stays'].forEach(function (part) {
      var data = got[k + '|' + part];
      if (!data) return;
      var rest = data.items.filter(function (item) { return String(item.media_item_id) !== key; });
      if (rest.length === data.items.length) return;
      data.items = rest;
      data.titles = Math.max(0, data.titles - 1);
    });
  }

  function confirmDelete(k, item, read) {
    var key = String(item.media_item_id);
    var found = read.items;
    var showKeep = read.show_keep || null;
    var ids = found.map(function (f) { return f.id; });
    var seasons = found[0].season === null ? null : found.length;
    var shown = found.map(function (f) { return { id: f.id, number: f.season, bytes: f.bytes, keep: f.keep }; });
    var bytes = found.reduce(function (sum, f) { return sum + f.bytes; }, 0);
    MM.parts.confirm({
      title: 'Delete ' + item.title + '?',
      text: watch.admin.keptWords(item.title, showKeep, shown, read.partly) + deleteBody(seasons, bytes),
      ok: 'Delete',
      danger: true,
    }).then(function (yes) {
      if (!yes) return;
      deleting[key] = true;
      draw();
      ids.forEach(function (id) { adminSays('busy', id); });
      function leave() {
        delete deleting[key];
        ids.forEach(function (id) { adminSays('done', id); });
        forget(k, key);
        draw();
        reload();
      }
      watch.admin.postDelete(ids[0], ids.slice(1).map(String), shown, seasons > 0, false, item.title,
        watch.admin.keptReads(shown, showKeep)).then(function (data) {
        leave();
        core.sayDeleted(item.title, data);
      }, function (err) {
        // Of several seasons maybe only one is gone, so there the server's list says what is left.
        var away = err && (err.error === 'already_deleted' || err.error === 'not_in_library');
        if (away && ids.length === 1) {
          leave();
          core.sayNotDeleted(item.title, err);
          return;
        }
        delete deleting[key];
        // The seasons the server deleted before it stopped are not to be asked again.
        var gone = (err && err.data && err.data.deleted) || [];
        ids.forEach(function (id) { adminSays(gone.indexOf(String(id)) >= 0 ? 'done' : 'failed', id); });
        if (gone.length) forget(k, key);
        draw();
        if (watch.admin.backedOut(err)) return;
        // Marked Keep since it was asked about: the question is put again, and says so.
        if (err && err.error === 'kept' && !gone.length) return askDelete(k, item);
        // It may be to delete again, and too small now to be among the heaviest.
        var rest = ids.filter(function (id) { return gone.indexOf(String(id)) < 0; })[0];
        if (rest !== undefined) (undone[k] = undone[k] || []).push(rest);
        core.sayNotDeleted(item.title, err, ids.length);
        reload();
      });
    });
  }

  /* ── Re-download ── */

  function find(id) {
    var out = null;
    got.evicted.groups.forEach(function (g) {
      g.items.forEach(function (it) { if (String(it.id) === id) out = { g: g, it: it }; });
    });
    return out;
  }

  function redownload(id) {
    var found = find(id);
    if (!found || !found.it.redownload) return;
    again[id] = {
      item: found.it, group: groupKey(found.g), groupData: Object.assign({}, found.g, { items: [] }),
      step: 'queued', pct: 0, since: Date.now(),
    };
    var name = found.it.title;
    var button = sectionOf('evicted').querySelector('[data-f="again:' + id + '"]');
    paintGo(button, again[id], name);
    function unqueue() {
      delete again[id];
      frames.evicted.body.__drawn = null;
      draw();
    }
    MM.api.post('/api/media/redownload', found.it.redownload).then(function (r) {
      if (r && r.setup) {
        unqueue();
        core.toast(r.setup, { variant: 'info', duration: 10000 });
        return;
      }
      core.toastQueuedAgainAsking(name);
      again[id].asked = true;
      schedule();
    }, function (err) {
      unqueue();
      core.toast(MM.api.messageOf(err, 'Couldn’t ask for ' + name + ' again. Try again.'),
        { variant: 'error', duration: err.data && err.data.setup ? 10000 : 0 });
    });
  }

  function coming() {
    return Object.keys(again).filter(function (id) { return again[id].asked && !again[id].done; });
  }

  /* Asks after each title on its way back, all in one: a film by its TMDB id, a season by its
     show's TVDB id. */
  function againUrl(ids) {
    var movie = [], tvdb = [];
    ids.forEach(function (id) {
      var r = again[id].item.redownload;
      if (r.tvdb_id) { if (tvdb.indexOf(r.tvdb_id) < 0) tvdb.push(r.tvdb_id); }
      else if (r.tmdb_id && movie.indexOf(r.tmdb_id) < 0) movie.push(r.tmdb_id);
    });
    var q = [];
    if (movie.length) q.push('movie=' + movie.join(','));
    if (tvdb.length) q.push('tvdb=' + tvdb.join(','));
    return '/api/watch/again?' + q.join('&');
  }

  function showOf(s) { return String(s).replace(/ · Season \d+$/, ''); }

  /* The server names the titles still evicted, each with its step: one it no longer names is back,
     and one an admin has deleted since is gone. The downloads say how far one has come. */
  function follow() {
    var ids = coming();
    if (!ids.length) return;
    var downloads = MM.api.get('/api/downloads').then(function (data) { return data.items || []; }, function () { return []; });
    Promise.all([MM.api.get(againUrl(ids)), downloads]).then(function (both) {
      ids.forEach(function (id) {
        var a = again[id];
        var r = a.item.redownload;
        var left = (both[0].titles || []).filter(function (t) {
          return r.tvdb_id ? t.tvdb_id === r.tvdb_id && t.season === r.season_number : t.season === null && t.tmdb_id === r.tmdb_id;
        })[0];
        if (!left || left.step === 'ready') return step(id, 'ready');
        // Deleted by an admin since, it is not coming back nor evicted: its row leaves, unannounced.
        if (left.step === 'gone') { a.done = true; return backOnDisk(id); }
        var d = both[1].filter(function (x) {
          if (!r.tmdb_id) return x.kind === 'show' && x.title === showOf(r.title);
          return x.key === (r.season_number === null || r.season_number === undefined ? 'movie-' : 'tv-') + r.tmdb_id;
        })[0];
        if (d) a.ref = 'tmdb-' + d.key;
        if (d && d.state === 'downloading' && d.percent >= 1) step(id, 'downloading', Math.min(100, Math.round(d.percent)));
        else if (left.step === 'downloading') step(id, 'downloading', Math.min(100, left.pct || 1));
        else if (left.step === 'arriving') step(id, 'arriving');
        else if (HELD[left.step]) step(id, left.step);
      });
    }, function () {});
  }

  function step(id, to, pct) {
    var a = again[id];
    if (!a || a.done || (to === a.step && (pct || 0) === a.pct)) return;
    a.step = to;
    a.pct = pct || 0;
    repaint(id);
    if (to !== 'ready') return;
    a.done = true;
    MM.parts.say(a.item.title + ' is ready to watch.');
    setTimeout(function () {
      a.step = 'play';
      repaint(id);
      // It is back, so no longer evicted: after a beat on Play its row leaves.
      setTimeout(function () { backOnDisk(id); }, LEAVE_MS);
    }, PLAY_MS);
  }

  function repaint(id) {
    var button = sectionOf('evicted').querySelector('[data-f="again:' + id + '"]');
    if (button) paintGo(button, again[id], again[id].item.title);
  }

  function backOnDisk(id) {
    var a = again[id];
    if (!a || a.gone) return;
    a.gone = true;
    if (got.evicted) {
      got.evicted.groups.forEach(function (g) {
        g.items = g.items.filter(function (it) { return String(it.id) !== id; });
      });
    }
    draw();
  }

  function play(a) {
    var r = a.item.redownload;
    var ref = a.ref || (r.tmdb_id ? 'tmdb-movie-' + r.tmdb_id : '');
    var link = el('a', null, null, { hidden: '' });
    if (ref) titleLink(link, ref, a.item.title);
    else link.setAttribute('href', '/?q=' + encodeURIComponent(showOf(r.title)));
    sectionOf('evicted').appendChild(link);
    link.click();
    link.remove();
  }

  /* ── The page ── */

  function looked() {
    return D.documentElement.classList.contains('has-you') && !D.hidden && MM.you.shown('disk');
  }

  function schedule() {
    clearTimeout(pollTimer);
    if (!at) return;
    var s = stats();
    var now = Date.now();
    var busy = (s && (s.notices || []).some(function (n) { return n.kind === 'making_room'; })) ||
      coming().some(function (id) { return now - again[id].since < AGAIN_FAST_MS; });
    pollTimer = setTimeout(MM.api.poll(function () {
      if (looked()) {
        follow();
        MM.panel.disks.again();
      }
      schedule();
    }), busy ? LIVE_MS : IDLE_MS);
  }

  D.addEventListener('mm:disks-read', function (e) {
    lost = e.detail.failed;
    if (!at) return;
    var now = e.detail.data && said503();
    var moved = now && now !== mark;
    if (moved) mark = now;
    draw();
    if (moved) load();
  });

  D.addEventListener('mm:you-shown', function (e) {
    if (e.detail.group !== 'disk' || !PLACES[e.detail.path]) return;
    at = PLACES[e.detail.path];
    said = {};
    mark = stats() ? said503() : '';
    draw();
    // With no figures yet, the list is asked for as they come.
    if (stats()) load();
    MM.panel.disks.read();
    schedule();
  });

  D.addEventListener('mm:you-hidden', function (e) {
    if (e.detail.group !== 'disk') return;
    at = null;
    asked += 1;
    clearTimeout(pollTimer);
  });

  // A keep or a delete in a title's own page changes the lists: those that end together ask once.
  D.addEventListener('mm:watch-admin', function (e) {
    if (!at || !e.detail || e.detail.phase !== 'done') return;
    clearTimeout(doneTimer);
    doneTimer = setTimeout(reload, DONE_MS);
  });
})();
