/* The panel's Disk space page: what is available, what goes next, each disk and the eviction
   settings. The settings save as they change, through MM.save; the space to keep free says what
   would go first and is saved by its own Save.

   Needs core/api.js, core/dom.js, core/reauth.js, panel/save.js, panel/parts.js,
   panel/controls.js and panel/disks.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;
  var icon = MM.dom.icon;
  var page = D.querySelector('[data-you-group="disk"] .dk-page');
  if (!page) return;

  var ASK_MS = 400; // after the last key, before the server is asked what would go
  var LIVE_MS = 2000; // between readings while room is made
  var IDLE_MS = 15000; // and otherwise, while the page is looked at
  var SHOWN = 5; // titles in the row of what goes next
  var DAY = 86400000;
  var WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
    'October', 'November', 'December'];
  var KINDS = [
    { kind: 'movie', name: 'Films', cls: 'space-c--movies', to: 'films', one: 'Film' },
    { kind: 'tv', name: 'TV', cls: 'space-c--tv', to: 'tv', one: 'TV' },
    { kind: 'anime', name: 'Anime', cls: 'space-c--anime', to: 'anime', one: 'Anime' },
    { kind: 'other', name: 'Other', cls: 'space-c--other', to: 'other' },
  ];
  var KEEP_FOR = [
    ['7 days', 'For 7 days'], ['30 days', 'For 30 days'], ['90 days', 'For 90 days'], ['forever', 'For good'],
  ];

  MM.save.keys('disk', ['eviction_mode', 'keep_free_gb', 'daily_limit_gb', 'daily_limit_on',
    'evict_only_recoverable']);

  function part(name) { return page.querySelector('[data-dk="' + name + '"]'); }

  var view = {
    note: part('note'), body: part('body'), fig: part('fig'), track: part('track'), key: part('key'),
    say: part('say'), next: part('next'), all: part('all'), row: part('row'), none: part('none'),
    last: part('last'), disks: part('disks'), lines: part('lines'), form: part('keep'),
    field: part('field'), save: part('save'), would: part('would'), keepRow: part('keep-row'),
    onlyOn: part('only-on'), limitRow: part('limit-row'), enough: part('enough'), perm: part('perm'),
    more: part('more'), add: part('add-disk'), way: part('way'),
  };

  var values = null; // the settings as saved
  var stats = null; // the disks' last reading
  var line = null; // /api/dashboard/reclaimable
  var lineMark = null; // the reading its titles go with
  var lineAsked = 0;
  var permission = null; // what mediaman may delete
  var downloads = null; // 'off' where this server has no downloads
  var held = {}; // by disk: the smallest limit that lets its download start, or null
  var heldMark = null;
  var answer = null; // {v, a} of the space to keep free as typed
  var askTimer = null;
  var asked = 0;
  var saving = {}; // switches and numbers with a save on its way, by key
  var failed = false;
  var lookedAt = null; // when Look again found the disk unreadable still
  var looking = false;
  var pollTimer = null;
  var keeping = {}; // titles whose Keep is on its way, by id

  /* ── Words ── */

  function nb(text) { return String(text).replace(/ /g, '\u00a0'); }
  function size(n) { return nb(MM.panel.disks.size(n)); }
  function gb(n) { return nb(n + ' GB'); }
  function clock(d) { return ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2); }
  function dayOf(d) { return d.getDate() + '\u00a0' + MONTHS[d.getMonth()]; }
  function sameDay(a, b) { return a.toDateString() === b.toDateString(); }
  function truthy(v) { return ['false', '0', 'off', 'no', ''].indexOf(String(v).toLowerCase()) === -1; }

  // "today at 04:40", "yesterday at 21:10", "on 8 December".
  function at(iso) {
    var d = new Date(iso);
    var now = new Date();
    if (sameDay(d, now)) return 'today at ' + clock(d);
    if (sameDay(d, new Date(now.getTime() - DAY))) return 'yesterday at ' + clock(d);
    return 'on ' + dayOf(d);
  }

  function ago(iso) {
    var days = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / DAY));
    if (days < 1) return 'today';
    if (days === 1) return 'yesterday';
    if (days < 7) return days + ' days ago';
    if (days < 14) return 'last week';
    if (days < 61) return Math.round(days / 7) + ' weeks ago';
    var months = Math.round(days / 30.44);
    return months < 24 ? months + ' months ago' : Math.floor(days / 365.25) + ' years ago';
  }

  function joined(names) { return MM.panel.disks.joined(names); }
  function many() { return MM.panel.disks.many(); }
  // Libraries share several disks, so one full disk holds nothing up by itself.
  function shared() { return many() && MM.panel.disks.pool().shared; }
  function count(n, one, several) { return n + ' ' + (n === 1 ? one : several); }

  // "20:46", "yesterday at 20:46", "8 December".
  function since(iso) { return at(iso).replace(/^(on |today at )/, ''); }

  // The disks that keep room for new titles also once all are full.
  function forNew() { return disks().filter(function (d) { return d.for_new_bytes; }); }

  function forNewWords() {
    var fast = forNew();
    if (!fast.length) return '';
    return (fast.length === 1 ? fast[0].path + ' also keeps up to ' : 'The fastest disks also keep up to ') +
      size(fast.reduce(function (sum, d) { return sum + d.for_new_bytes; }, 0)) + ' free for new titles.';
  }

  function disks() { return (stats && stats.storage.disks) || []; }
  function diskOf(key) { return disks().filter(function (d) { return d.key === key; })[0] || null; }
  function unread() { return disks().filter(function (d) { return d.readable === false; }); }
  function on() { return !!values && values.eviction_mode === 'on'; }
  function set(node, text) { if (node.textContent !== text) node.textContent = text; }

  function link(cls, place, children, attrs) {
    return el('a', cls, children, Object.assign({ href: '/?you=' + place }, attrs || {}));
  }

  function changes(cls, label, press) {
    var b = el('button', cls, label, { type: 'button', 'data-changes': '' });
    b.addEventListener('click', function () { if (b.getAttribute('aria-disabled') !== 'true') press(b); });
    return b;
  }

  /* ── The headline, the bar and its key ── */

  // A kind lies on disks that can't be read alone.
  function lost(kind) {
    var k = stats.storage.kinds[kind];
    var keys = (k && k.disks) || [];
    return keys.length > 0 && keys.every(function (key) {
      var d = diskOf(key);
      return d && d.readable === false;
    });
  }

  function drawFigure() {
    var s = stats.storage;
    var words = ' available of ' + size(s.total_bytes);
    var left = MM.panel.disks.without();
    if (shared()) {
      if (left.length) words += ', without ' + joined(left);
    } else if (unread().length) {
      words += ' on ' + joined(disks().filter(function (d) { return d.readable !== false; })
        .map(function (d) { return d.path; }));
    }
    view.fig.textContent = '';
    view.fig.append(el('b', null, size(s.available_bytes)), D.createTextNode(words));
  }

  function shownKinds() {
    return KINDS.filter(function (k) {
      var kind = stats.storage.kinds[k.kind];
      return !!kind && (kind.size_bytes > 0 || kind.titles > 0);
    });
  }

  function drawBar() {
    var s = stats.storage;
    var total = s.total_bytes || 1;
    var parts = shownKinds().map(function (k, i) {
      var kind = s.kinds[k.kind];
      var gone = k.kind !== 'other' && lost(k.kind);
      var room = gone ? 0 : (kind.reclaimable_bytes || 0);
      var label = k.name + ': ' + (gone ? 'can’t be read'
        : size(kind.size_bytes) + (k.kind === 'other' ? '' : ', ' + size(room) + ' can go'));
      var seg = link('space-seg space-seg--' + k.kind + ' ' + k.cls + (i ? '' : ' space-seg--first') +
        (gone ? ' is-lost' : ''), 'storage/' + k.to, null, { 'aria-label': label, 'data-k': k.kind });
      seg.style.setProperty('--v', (kind.size_bytes / total * 1000) || 0);
      seg.style.setProperty('--part', room / (kind.size_bytes || 1));
      if (k.kind !== 'other' && !gone) seg.appendChild(el('i', 'space-seg__room space-hatch'));
      return seg;
    });
    var free = el('span', 'space-seg space-seg--free space-c--free space-seg--last', null,
      { role: 'img', 'aria-label': 'Free: ' + size(s.free_bytes), 'data-k': 'free' });
    free.style.setProperty('--v', s.free_bytes / total * 1000);
    view.track.replaceChildren.apply(view.track, parts.concat(free));
    view.key.replaceChildren.apply(view.key, shownKinds().map(function (k) {
      var gone = k.kind !== 'other' && lost(k.kind);
      return link('dk-key__i ' + k.cls + (gone ? ' is-lost' : ''), 'storage/' + k.to, [
        el('i', 'space-dot'), k.name,
        el('small', null, gone ? 'Can’t be read' : size(s.kinds[k.kind].size_bytes)),
      ]);
    }));
  }

  function drawSay() {
    var off = stats.mode !== 'on' && !on();
    var server = (stats.notices || []).some(function (n) { return n.kind === 'downloads_off'; });
    set(view.say, server ? 'Downloads are switched off on this server, so nothing is evicted.'
      : off ? 'Nothing is evicted. Downloads wait when ' + (shared() ? 'no disk has room.' : 'their disk is full.')
        : 'The dimmer part goes only when ' + (forNew().length ? 'the disks are full.'
          : shared() ? 'no disk has room.' : 'a disk needs room.') + ' Kept titles always stay.');
  }

  /* ── What goes next ── */

  function nextTitles() {
    var all = [];
    ((line && line.disks) || []).forEach(function (d) {
      var disk = diskOf(d.key);
      if (disk && disk.readable === false) return;
      all = all.concat(d.items);
    });
    all.sort(function (a, b) { return String(a.untouched_at || '').localeCompare(String(b.untouched_at || '')); });
    return all.slice(0, SHOWN);
  }

  function poster(t) {
    var box = el('span', 'gl-poster');
    if (t.poster_url) {
      box.appendChild(el('img', null, null, {
        src: t.poster_url.replace('?w=100', '?w=300'), alt: '', loading: 'lazy', 'data-broken-on-error': '',
      }));
    }
    return box;
  }

  function titleRow(t) {
    var kind = KINDS.filter(function (k) { return k.kind === t.kind; })[0];
    var what = t.season_number === null || t.season_number === undefined ? kind.one
      : t.season_number ? 'Season ' + t.season_number : 'Specials';
    var name = t.show_title || t.title;
    var when = t.last_watched_at ? 'Watched ' + ago(t.last_watched_at) : 'Never watched';
    var small = el('small', null, [what + ', ' + size(t.size_bytes), el('br'), when]);
    var keep = changes('gl-btn dk-keep', 'Keep', function (b) { keepMenu(b, t); });
    keep.setAttribute('aria-label', 'Keep ' + t.title);
    if (keeping[t.media_item_id]) {
      keep.setAttribute('aria-disabled', 'true');
      keep.setAttribute('aria-busy', 'true');
    }
    return el('li', null, [poster(t), el('b', null, name, { title: t.title }), small, keep],
      { 'data-id': t.media_item_id });
  }

  var rowMark = '';

  function drawNext() {
    var titles = nextTitles();
    var mark = JSON.stringify([titles, Object.keys(keeping)]);
    // As the list's own headline counts them: a held disk's titles are listed there, not counted.
    var count = line ? line.summary.titles : 0;
    view.next.hidden = !line;
    view.all.hidden = !titles.length;
    set(view.all, count ? 'All ' + count + (count === 1 ? ' title' : ' titles') : 'See all');
    view.none.hidden = !line || !!titles.length;
    if (mark === rowMark) return;
    rowMark = mark;
    var held = D.activeElement && view.row.contains(D.activeElement) &&
      D.activeElement.closest('li').getAttribute('data-id');
    view.row.replaceChildren.apply(view.row, titles.map(titleRow));
    if (held) {
      var back = view.row.querySelector('li[data-id="' + held + '"] .dk-keep');
      if (back) back.focus({ preventScroll: true });
    }
  }

  function loadLine() {
    var mine = ++lineAsked;
    MM.api.get('/api/dashboard/reclaimable?limit=' + (SHOWN + 1)).then(function (data) {
      if (mine !== lineAsked) return;
      line = data;
      drawNext();
      if (data.reading) setTimeout(function () { if (mine === lineAsked && looked()) loadLine(); }, LIVE_MS);
    }, function () {
      // Asked again with the next reading of the disks.
      if (mine === lineAsked) lineMark = null;
    });
  }

  function keepMenu(button, t) {
    MM.parts.menu(button, KEEP_FOR.map(function (o) { return { value: o[0], label: o[1], changes: true }; }),
      null, function (duration) { keep(t, duration); });
  }

  function keep(t, duration) {
    var id = t.media_item_id;
    if (keeping[id]) return;
    keeping[id] = true;
    drawNext();
    var span = duration === 'forever' ? 'for good' : 'for ' + duration;
    MM.api.postForm('/api/media/' + encodeURIComponent(id) + '/keep',
      { duration: duration, read_action: 'none' }).then(function (data) {
      delete keeping[id];
      var li = view.row.querySelector('li[data-id="' + id + '"]');
      if (li) li.classList.add('is-going');
      var made = data && data.keep;
      // Kept too late: its files may be gone already.
      if (data && data.deletion_running && data.message) MM.parts.say(data.message);
      else MM.parts.say(t.title + ' stays ' + span, made ? { undo: function () { unkeep(t, made); } } : {});
      again();
    }, function (err) {
      delete keeping[id];
      drawNext();
      MM.parts.say(MM.api.messageOf(err, 'Couldn’t keep ' + t.title + '. Try again.'), { error: true });
    });
  }

  function unkeep(t, made) {
    MM.reauth.run(function () {
      return MM.api.post('/api/media/' + encodeURIComponent(t.media_item_id) + '/unprotect', { read: made });
    }, { what: 'stop keeping this' }).then(function () {
      MM.parts.say('Keep undone for ' + t.title + '.');
      again();
    }, function (err) {
      if (err && err.error === 'reauth_cancelled') return;
      MM.parts.say(MM.api.messageOf(err, 'Couldn’t undo for ' + t.title + '. It stays kept.'), { error: true });
    });
  }

  function drawLast() {
    var last = stats.last_evicted;
    view.last.hidden = !last;
    if (!last) return;
    var why = last.for_title ? ', to make room for ' + last.for_title
      : last.for_new ? ', to keep room for new titles'
      : last.keep_free_disk ? ', to keep ' + (last.keep_free_bytes ? size(last.keep_free_bytes) + ' free' : 'room free') +
        (shared() ? '' : ' on ' + last.keep_free_disk)
        : '';
    view.last.replaceChildren(link('gl-link dk-in', 'storage/evicted', 'Last evicted ' + at(last.at) + ': ' + last.title + why));
  }

  /* ── The disks ── */

  function speedLine(d, keeps) {
    return d && d.state !== 'gone' && el('span', 'dk-speed',
      [el('span', null, MM.panel.disks.speed(d)), keeps && el('span', null, 'Keeps ' + keeps + ' free')]);
  }

  function diskCard(disk) {
    var lostDisk = disk.readable === false;
    var was = lostDisk && MM.panel.disks.last(disk);
    var read = '';
    if (was) {
      var when = new Date(was.at);
      read = 'Last read ' + (sameDay(when, new Date()) ? 'at ' + clock(when) : 'on ' + dayOf(when));
    }
    var av = lostDisk ? read : size(disk.available_bytes) + ' available of ' + size(disk.total_bytes);
    var trouble = !lostDisk && MM.panel.disks.trouble(disk);
    var bar = lostDisk ? el('span', 'dk-bar is-lost', null, { role: 'img', 'aria-label': 'Can’t be read' })
      : MM.panel.disks.bar(disk);
    return el('div', 'dk-disk' + (lostDisk ? ' is-lost' : ''), [
      el('span', 'dk-disk__l', [el('b', null, disk.path), el('span', 'dk-av', av), speedLine(MM.panel.disks.listed(disk.id))]),
      bar,
      was && el('p', 'dk-was', size(was.available_bytes) + ' was available of ' + size(was.total_bytes)),
      trouble && (trouble.case === 'full' || trouble.case === 'off') && el('p', 'dk-was', trouble.text),
    ]);
  }

  /* ── The disks as listed, where there are several ── */

  function readingOf(id) { return disks().filter(function (d) { return d.id === id; })[0]; }

  // What the list alone says of a disk, in the shape of a reading, for one with no figures.
  function listedReading(d) {
    var mayGo = 0;
    var kinds = {};
    Object.keys(d.by_kind || {}).forEach(function (k) {
      var one = d.by_kind[k];
      mayGo += one.may_go || 0;
      kinds[k] = { size_bytes: one.bytes, reclaimable_bytes: one.may_go };
    });
    return { total_bytes: d.total, free_bytes: d.free, available_bytes: d.free + mayGo, kinds: kinds };
  }

  // Its counts are those of the day it counted as gone, so these words hold before and after they are back.
  function goneWords(gone) {
    var again = [];
    if (gone.kept) again.push(count(gone.kept, 'kept title', 'kept titles'));
    if (gone.partly) again.push(count(gone.partly, 'season that is partly on other disks', 'seasons that are partly on other disks'));
    var n = gone.others;
    var asked = ' when somebody asks for ' + (n === 1 ? 'it' : 'them');
    var said = '';
    if (again.length) {
      said = joined(again) + (gone.kept + (gone.partly || 0) === 1 ? ' comes back by itself' : ' come back by themselves') +
        (n ? ', the other ' + (n === 1 ? 'one' : n) + asked : '');
    } else if (n) {
      said = count(n, 'title comes back', 'titles come back') + asked;
    }
    return 'On ' + dayOf(new Date(gone.at)) + (gone.by === 'week' ? ', after a week away' : '') + '.' +
      (said ? ' ' + said + '.' : '');
  }

  function spin(words) { return [el('i', 'gl-spin', null, { 'aria-hidden': 'true' }), words]; }

  // A full disk is told on its card, but where the libraries share only once no disk can take more.
  function fullWords(d, reading) {
    var short = function (one) {
      var t = one && one.readable !== false && MM.panel.disks.trouble(one);
      return !!t && (t.case === 'full' || t.case === 'off') && t.text;
    };
    var text = reading && short(reading);
    if (text && d.shared && !disks().every(short)) return '';
    return text;
  }

  var KIND_WORDS = { movie: 'films', tv: 'TV', anime: 'anime' };

  // Each disk of before the sharing keeps its own libraries until somebody says so on its page.
  function unsharedWords(d) {
    var kinds = ['movie', 'tv', 'anime'].filter(function (k) { return (d.holds || []).indexOf(k) !== -1; });
    if (d.shared !== false || !d.can_share || !kinds.length) return null;
    var verb = kinds.length === 1 && kinds[0] !== 'movie' ? 'goes' : 'go';
    return ['Only ' + joined(kinds.map(function (k) { return KIND_WORDS[k]; })) + ' ' + verb +
      ' here. Open it to use it for everything.'];
  }

  // The one line under a card's bar, the weightiest that holds.
  function cardLine(d, reading) {
    var lost = d.state === 'gone' ? d.gone : d.state === 'away' ? d.away : null;
    if (lost && lost.restart) {
      return [el('span', 'gl-amber', d.name + ' is back, but mediaman can’t see it yet'), el('br'),
        'Restart mediaman and it is there again.'];
    }
    if (d.state === 'gone') return [goneWords(d.gone)];
    if (d.state === 'away') {
      if (d.away.was === 'empty') return ['Empty. It leaves the list by itself.'];
      if (d.away.replaced) return [MM.panel.disks.replaced];
      return [d.away.answer === 'coming' ? MM.panel.disks.waits
        : 'Its titles are back once it is. Nothing is deleted.'];
    }
    if (d.state === 'empty') return ['Empty. You can unplug it now.'];
    if (d.emptying) {
      return d.emptying.rest_moved ? ['The rest has moved. You can unplug it now.']
        : spin('Moving its titles to the other disks, ' + d.emptying.percent + '%');
    }
    if (d.errors) return ['Giving errors, so no new titles go there'];
    var m = d.moving;
    if (m) {
      var season = m.season === null || m.season === undefined ? '' : m.season ? ', Season ' + m.season : ', Specials';
      return spin('Moving ' + m.title + season + ' to ' + m.to);
    }
    var full = fullWords(d, reading);
    if (full) return [full];
    return reading && reading.readable === false ? null : unsharedWords(d);
  }

  function listedCard(d) {
    var reading = readingOf(d.id);
    var away = d.state === 'away' || d.state === 'gone';
    var unreadable = !away && !!reading && reading.readable === false;
    var figures = reading && reading.readable !== false ? reading : listedReading(d);
    var av = d.state === 'gone' ? 'Counted as gone'
      : away ? (d.away.restart ? '' : 'Away since ' + since(d.away.since))
        : unreadable ? 'Can’t be read right now'
          // Just added: no reading of it has been made yet.
          : figures.total_bytes ? size(figures.available_bytes) + ' available of ' + size(figures.total_bytes) : '';
    var line = cardLine(d, reading);
    var bar = away || unreadable ? el('span', 'dk-bar is-lost', null,
      { role: 'img', 'aria-label': d.state === 'gone' ? 'Counted as gone' : away ? 'Away' : 'Can’t be read' })
      : figures.total_bytes ? MM.panel.disks.bar(figures) : null;
    var bad = d.errors && !d.emptying && d.state !== 'empty';
    var keeps = !away && !d.errors && !d.emptying && d.state !== 'empty' && MM.panel.disks.keeps(reading);
    return link('dk-disk' + (away || unreadable ? ' is-lost' : '') + (bad ? ' is-bad' : ''), 'storage/disk/' + d.id, [
      el('span', 'dk-disk__l', [el('b', null, d.name), el('span', 'dk-av', [av, icon('i-chevron-right')]), speedLine(d, keeps)]),
      bar,
      line && el('p', 'dk-was', line),
    ], { 'data-k': 'disk ' + d.id });
  }

  // Who said that a disk is gone need not be told of it, until something can read it again.
  function hasCard(d) { return d.state !== 'gone' || d.gone.by !== 'person' || d.gone.restart; }

  var SETUP = {
    working: 'Setting it up',
    waiting: 'Waiting for NZBGet to finish downloading',
    needs_you: 'It needs you. Open it to see why.',
  };

  // A disk being set up leads to its steps.
  function setupCard(a) {
    var needs = a.state === 'needs_you';
    var card = link('dk-disk' + (needs ? ' is-bad' : ''), 'storage/add/what', [
      el('span', 'dk-disk__l', [el('b', null, a.name), el('span', 'dk-av', ['Being set up', icon('i-chevron-right')])]),
      el('p', 'dk-was', needs ? SETUP.needs_you : spin(SETUP[a.state] || SETUP.working)),
    ], { 'data-k': 'setup ' + a.id });
    card.addEventListener('click', function () { MM.panel.diskAdd.open(a); });
    return card;
  }

  var disksMark = '';

  function drawDisks() {
    var pool = MM.panel.disks.pool();
    view.add.hidden = !pool;
    var cards;
    var adding = (pool && pool.adding) || [];
    var setting = adding.map(function (a) { return a.id; });
    var idle = function (d) { return setting.indexOf(d.id) === -1; };
    var mark = JSON.stringify([pool, adding, disks(), on(), new Date().toDateString()]);
    if (mark === disksMark) return;
    disksMark = mark;
    if (many()) {
      cards = pool.disks.filter(idle).filter(hasCard).sort(MM.panel.disks.order)
        .map(listedCard);
    } else {
      var rank = function (d) { var k = MM.panel.disks.kinds(d); return k.length ? ['movie', 'tv', 'anime'].indexOf(k[0]) : 3; };
      // The one disk in use keeps its card while it is set up for every library.
      var listed = ((pool && pool.disks) || []).map(function (d) { return d.id; });
      cards = disks().filter(function (d) { return listed.indexOf(d.id) !== -1 || idle(d); })
        .sort(function (a, b) { return rank(a) - rank(b); }).map(diskCard);
    }
    MM.panel.disks.redraw(view.disks, cards.concat(adding.map(setupCard)), 'a');
    var way = many() ? MM.panel.disks.way() : '';
    set(view.way, way);
    view.way.hidden = !way;
    page.querySelector('[data-dk="making"]').hidden = !cards.length && !adding.length;
  }

  /* ── Stopping the use of a disk, and counting one as gone ── */

  function sayFailed(err, words) { MM.parts.say(MM.api.messageOf(err, words), { error: true }); }

  // Resolves true once the server took it, false where the password was given up.
  function sendDisk(path, body, what, failed) {
    return MM.reauth.run(function () { return MM.api.post(path, body); }, { what: what }).then(function () {
      MM.panel.disks.again();
      return true;
    }, function (err) {
      if (err && err.error === 'reauth_cancelled') return false;
      MM.panel.disks.again();
      sayFailed(err, (err && failed[err.error]) || failed.any);
      return true;
    });
  }

  // Whose question was last answered "coming back": the focus goes to its card.
  var answered = null;

  function coming(disk, button) {
    answered = disk.id;
    var done = MM.parts.wait(button, 'Saving…');
    sendDisk('/api/disks/' + disk.id + '/coming', undefined, 'answer for this disk',
      { any: 'Couldn’t save that. Try again.' }).then(done);
  }

  function goneAsk(counts) {
    var again = [];
    if (counts.kept) again.push(count(counts.kept, 'kept title', 'kept titles'));
    if (counts.partly) again.push(count(counts.partly, 'season that is partly on other disks', 'seasons that are partly on other disks'));
    var one = (counts.kept || 0) + (counts.partly || 0) === 1;
    var said = again.length ? [joined(again) + (one ? ' is' : ' are') + ' downloaded again by ' + (one ? 'itself.' : 'themselves.')] : [];
    var n = counts.others;
    if (n) {
      said.push((again.length ? (n === 1 ? 'The other one leaves' : 'The other ' + n + ' leave')
        : count(n, 'title leaves', 'titles leave')) + ' the library until somebody asks for ' + (n === 1 ? 'it.' : 'them.'));
    }
    var short = 'If there is no room for what is downloaded again, ';
    said.push(!again.length ? 'Nothing on your other disks changes.'
      : counts.evicts ? short + 'the longest untouched titles on your other disks go.'
        : short + 'it waits until there is.');
    return said.join(' ');
  }

  function gone(disk, button) {
    var done = MM.parts.wait(button, 'Looking…');
    MM.api.get('/api/disks/' + disk.id + '/gone').then(function (counts) {
      done();
      MM.parts.sheet({
        title: 'Is ' + disk.name + ' gone for good?', text: goneAsk(counts), ok: 'Gone for good', danger: true,
        waiting: 'Saving…',
      }, function () {
        return sendDisk('/api/disks/' + disk.id + '/gone', undefined, 'count a disk as gone',
          { any: 'Couldn’t count ' + disk.name + ' as gone. Try again.' });
      });
    }, function (err) {
      done();
      MM.panel.disks.again();
      sayFailed(err, 'Couldn’t ask about ' + disk.name + '. Try again.');
    });
  }

  function stop(disk, button) {
    var done = MM.parts.wait(button, 'Looking…');
    var failed = {
      changed: 'What is on the disks has changed. Try again.',
      last: disk.name + ' is the only disk in use.',
      away: disk.name + ' is away.',
      kept_too_large: 'What has to stay on ' + disk.name + ' doesn’t fit on the other disks.',
      any: 'Couldn’t stop using ' + disk.name + '. Try again.',
    };
    function send(evict, seen) {
      return sendDisk('/api/disks/' + disk.id + '/stop', { evict: evict, seen: seen }, 'stop using a disk', failed);
    }
    MM.api.get('/api/disks/' + disk.id + '/stop').then(function (would) {
      if (would.fits) return send(false, would.seen).then(done);
      done();
      if (!would.kept_fit) {
        return MM.parts.sheet(would.stays ? {
          title: 'The other disks have too little room',
          text: 'No title on ' + disk.name + ' fits on them, and nothing can be deleted from ' + disk.name +
            ', so nothing can be evicted. Add a disk, or make room on the others.',
          ok: null, no: 'Close',
        } : would.may_evict ? {
          title: 'What has to stay on ' + disk.name + ' doesn’t fit on the other disks',
          text: 'Titles that are kept, or have no copy to be found, can’t be evicted. Add a disk, or make room on the others.',
          ok: null, no: 'Close',
        } : {
          title: 'The other disks have too little room',
          text: size(would.short) + ' of what is on ' + disk.name + ' doesn’t fit, and nothing on it can be evicted now. ' +
            'Add a disk, or make room on the others.',
          ok: null, no: 'Close',
        });
      }
      MM.parts.sheet(would.stays ? {
        title: 'The other disks have too little room',
        text: size(would.short) + ' of what is on ' + disk.name + ' doesn’t fit. Nothing can be deleted from ' +
          disk.name + ', so nothing is evicted: about ' + count(would.stays, 'title stays', 'titles stay') +
          ' on it, and the rest moves. You can also add a disk first.',
        ok: 'Move the rest', waiting: 'Saving…',
      } : {
        title: 'The other disks have too little room',
        text: size(would.short) + ' of what is on ' + disk.name + ' doesn’t fit. mediaman would evict about ' +
          count(would.evicts, 'title', 'titles') + ', the longest untouched first, and move the rest. Kept titles ' +
          'always stay. You can also add a disk first.',
        ok: 'Evict ' + would.evicts + ' and move the rest', danger: true, waiting: 'Saving…',
      }, function () { return send(true, would.seen); });
    }, function (err) {
      done();
      MM.panel.disks.again();
      sayFailed(err, failed[err && err.error] || failed.any);
    });
  }

  // A finished page is no step on the way back.
  function toSpace() { MM.you.go('storage', { replace: true, past: true }); }

  // A disk's own page asks the same questions.
  MM.panel.diskActions = { stop: stop, gone: gone, question: question, toSpace: toSpace };

  /* ── What is wrong ── */

  function lookAgain(button) {
    if (looking) return;
    looking = true;
    var done = MM.parts.wait(button, 'Looking…');
    var finish = function (data) {
      // The answer at once is the one from before: the disks' newer figures are waited for.
      if (data && data.reading) return;
      D.removeEventListener('mm:disks-read', told);
      looking = false;
      done();
      lookedAt = !data || unread().length ? clock(new Date()) : null;
      drawNote();
    };
    var told = function (e) { finish(e.detail.failed ? null : e.detail.data); };
    D.addEventListener('mm:disks-read', told);
    MM.panel.disks.again();
  }

  function unreadWords(disk) {
    var kinds = MM.panel.disks.kinds(disk);
    var what = kinds.length === 1 ? { movie: 'New films', tv: 'New shows', anime: 'New anime' }[kinds[0]]
      : 'New downloads for it';
    var told = ((stats && stats.notices) || []).filter(function (n) {
      return n.kind === 'untrusted' && n.disk === disk.key && n.reason;
    })[0];
    return (told ? 'mediaman can’t trust it: ' + told.reason + '. ' : '') + what + ' wait, and nothing is evicted from it.';
  }

  var noteMark = '';

  // What is asked of a disk that has been away for a while.
  function question(d) {
    var text = 'It has been away since ' + since(d.away.since) + '.';
    if (d.away.counts_on) {
      var on = new Date(d.away.counts_on);
      text += ' Without an answer, mediaman counts it as gone on ' + WEEKDAYS[on.getDay()] + ' ' + dayOf(on) +
        ' at ' + clock(on) + '.';
    }
    return { title: 'Is ' + d.name + ' coming back?', text: text, actions: [
      { label: 'Coming back', changes: true, onPress: function (b) { coming(d, b); } },
      { label: 'Gone for good', changes: true, onPress: function (b) { gone(d, b); } },
    ] };
  }

  // The question of each disk that is away, then each that gives errors.
  function listedNotes() {
    var pool = MM.panel.disks.pool();
    var notes = [];
    ((pool && pool.disks) || []).forEach(function (d) {
      if (MM.panel.disks.asked(d)) notes.push(question(d));
    });
    ((pool && pool.disks) || []).forEach(function (d) {
      if (!d.errors) return;
      var next = MM.panel.disks.unpluggable(d) ? ' You can unplug it now.'
        : d.emptying ? ' mediaman is moving what it can still read to the other disks.'
          : d.can_stop ? ' Stop using it, and mediaman moves what it can still read to the other disks.' : '';
      notes.push({
        title: d.name + ' is giving errors',
        text: 'It may be failing.' + next,
        actions: d.can_stop
          ? [{ label: 'Stop using this disk', changes: true, onPress: function (b) { stop(d, b); } }] : [],
      });
    });
    return notes;
  }

  function plainNote(title, text, label, place) {
    return { title: title, text: text, actions: [{ label: label, onPress: place ? function () { MM.you.go(place); } : lookAgain }] };
  }

  function drawNote() {
    var notes = listedNotes();
    var s = stats && stats.storage;
    if (!stats && failed) notes.push(plainNote('Couldn’t load storage', '', 'Try again'));
    if (s && !s.total_bytes && !unread().length) {
      if (s.configured) notes.push(plainNote('Can’t read the disks right now', '', 'Look again'));
      // Only with downloads off is a library's folder set by hand.
      else if (stats.show_storage) notes.push(plainNote('No library paths are set', (downloads === 'off' ? 'Set a folder' : 'Look after a library') +
        ' in Libraries to see the room on its disk.', 'Open Libraries', 'settings/libraries'));
      else notes.push(plainNote('Connect Plex to get started', '', 'Open Connections', 'settings/connections'));
    }
    unread().forEach(function (d) {
      var here = many() && MM.panel.disks.listed(d.id);
      // Its question, or for a shared disk its card, tells of one that is away.
      if (here && (here.state === 'gone' || (here.state === 'away' && (here.shared || MM.panel.disks.asked(here))))) return;
      var text = unreadWords(d);
      if (lookedAt) text = 'Still can’t be read. Looked at ' + lookedAt + '. ' + text;
      notes.push(plainNote('The ' + d.path + ' disk can’t be read', text, 'Look again'));
    });
    var mark = JSON.stringify(notes);
    if (mark === noteMark || looking) return;
    noteMark = mark;
    var had = view.note.contains(D.activeElement);
    // A click or a tap gives its button the focus too; only the keyboard is shown where it goes.
    var keyed = had && D.activeElement.matches(':focus-visible');
    view.note.replaceChildren.apply(view.note, notes.map(function (n) {
      return MM.parts.note({ title: n.title, text: n.text, action: n.actions });
    }));
    // A question answered by the keyboard goes with its buttons.
    var card = Array.prototype.filter.call(view.disks.children, function (c) { return c.getAttribute('data-k') === 'disk ' + answered; })[0];
    answered = null;
    // Another question comes first; with none left, the card of the disk answered for.
    var next = had && (view.note.querySelector('button') || card || view.disks.querySelector('a'));
    // The card lies far below the question, so the keyboard is scrolled to it.
    if (next) next.focus({ preventScroll: !(keyed && next === card) });
  }

  function allow(button, n) {
    var done = MM.parts.wait(button, 'Allowing…');
    MM.reauth.run(function () {
      return MM.api.post('/api/eviction/allow', { disk_key: n.disk, seen: n.seen });
    }, { what: 'let deleting go on' }).then(function (data) {
      done();
      MM.parts.say('Allowed ' + gb(data.allowed_gb) + ' more today on ' + n.name + '.');
      again();
    }, function (err) {
      done();
      if (err && err.error === 'reauth_cancelled') return;
      again();
      if (err && err.status === 409 && err.error !== 'limit_changed') {
        return MM.parts.say('The daily limit is off, so nothing needs allowing.');
      }
      MM.parts.say(MM.api.messageOf(err, 'Couldn’t allow more. Try again.'), { error: true });
    });
  }

  function check(button, n) {
    var done = MM.parts.wait(button, 'Checking…');
    MM.reauth.run(function () {
      return MM.api.post('/api/eviction/check-again', { disk_key: n.disk });
    }, { what: 'let deleting go on' }).then(function () {
      done();
      MM.parts.say(n.name + ' is fine again.');
      again();
    }, function (err) {
      done();
      if (err && err.error === 'reauth_cancelled') return;
      again();
      if (err && err.status === 409) return MM.parts.say(n.name + ' is not stopped any more.');
      MM.parts.say(MM.api.messageOf(err, 'Couldn’t check the disk. Try again.'), { error: true });
    });
  }

  function raise() {
    MM.parts.more(view.more).set(true);
    var input = view.limitRow.querySelector('input');
    var calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    // The fold has to open before there is a place to scroll to.
    setTimeout(function () {
      input.closest('.setg-row').scrollIntoView({ block: 'center', behavior: calm ? 'auto' : 'smooth' });
      input.focus({ preventScroll: true });
      input.select();
    }, calm ? 0 : 260);
  }

  function limitWords(n) {
    var day = gb(n.allow_gb);
    var words = n.title ? n.title + ' waits: ' : '';
    var disk = 'the ' + n.name + ' disk';
    if (n.next_bytes) {
      words += 'the next title to go on ' + disk + ' is ' + size(n.next_bytes) + ', more than the ' + day + ' a day.';
    } else if (n.title && !n.goes_on) {
      words += 'it needs ' + size(n.need_bytes) + ' on ' + disk + ', more than the ' + day + ' a day.';
    } else {
      words += disk + ' has evicted its ' + day + ' for today.';
    }
    words = words.charAt(0).toUpperCase() + words.slice(1);
    if (n.title && n.disk in held) {
      words += held[n.disk] === null ? ' Only switching the limit off lets it start.'
        : ' ' + gb(held[n.disk]) + ' a day would let it start.';
    } else if (n.goes_on) words += ' It goes on by itself tomorrow.';
    return words;
  }

  function heldFiles(n) {
    var files = n.files || [];
    var paths = files.map(function (f) { return (files.length === 1 ? '' : f.title + ': ') + f.path; }).join('; ');
    var whose = files.length === 1 ? files[0].title : files.length + ' titles';
    return n.kind === 'held_newer'
      ? 'mediaman kept the old copies of ' + whose + ' apart. A newer copy is in the library. Delete them if you don’t need them: ' + paths + '.'
      : 'mediaman holds the only copy of ' + whose + ' and couldn’t put it back. Move it back by hand from ' + paths + '.';
  }

  // Each as {words, quiet, acts: [[label, press]] or [label, place] links}.
  function wrong() {
    var out = [];
    (stats.notices || []).forEach(function (n) {
      var name = n.name || n.disk;
      var waiting = (n.waiting || []).length ? ' ' + joined(n.waiting) + (n.waiting.length === 1 ? ' is' : ' are') + ' waiting.' : '';
      switch (n.kind) {
        case 'limit':
          out.push({ title: n.title, words: limitWords(n), acts: [['Raise the limit', raise]],
            changes: [['Allow ' + gb(n.allow_gb) + ' more today', function (b) { allow(b, n); }]] });
          break;
        case 'stopped':
          out.push({ words: 'Eviction has stopped on the ' + name + ' disk: ' +
            (n.reason === 'no_rise' || !n.reason ? 'its free space did not rise after ' + (n.title || 'a title') + ' was evicted.'
              : 'something went wrong evicting ' + (n.title || 'a title') + '.') +
            ' A recycle bin or a snapshot may be holding the files.' + waiting,
          changes: [['Check the disk again', function (b) { check(b, n); }]] });
          break;
        case 'making_room':
          out.push({ quiet: true, words: 'Making room' + (n.title ? ' for ' + n.title : ' on ' + name) + ': ' +
            n.evicted + (n.evicted === 1 ? ' title' : ' titles') + ' evicted, ' + size(n.freed_bytes) + ' freed, ' +
            size(n.need_bytes) + ' still short.' });
          break;
        case 'waiting':
          out.push({ words: (n.title ? n.title + ' waits' : 'A download waits') + ' for ' + size(n.need_bytes) + ' more on the ' + name + ' disk.' });
          break;
        case 'waits':
          out.push({ quiet: true, words: n.say });
          break;
        case 'no_folder':
          out.push({ words: (n.libraries || []).length + ((n.libraries || []).length === 1 ? ' library has' : ' libraries have') +
            ' no folder set, so nothing in ' + ((n.libraries || []).length === 1 ? 'it' : 'them') + ' is evicted.',
          acts: [['Libraries', 'settings/libraries']] });
          break;
        case 'plex_server':
          out.push({ words: 'mediaman is deleting nothing. ' + n.reason, acts: [['Connections', 'settings/connections']] });
          break;
        case 'cannot_tell':
          out.push({ words: 'mediaman can’t tell if ' + (n.title || 'a download') + ' fits.' + (n.detail ? ' ' + n.detail : '') });
          break;
        case 'held_file':
        case 'held_newer':
          out.push({ words: heldFiles(n) });
          break;
      }
    });
    // Health says nothing of leave to delete for libraries that share disks.
    var closed = noLeave();
    if (closed.length) {
      var toAdd = MM.panel.disks.pool().delete_line;
      out.push({ line: toAdd, words: 'mediaman may not delete in ' + joined(closed) + '. ' + (toAdd
        ? 'Where mediaman runs, add this line, in place of the one of that name if there is one, and restart it.'
        : 'Where mediaman runs, add ' + (closed.length === 1 ? 'it' : 'them') + ' to MEDIAMAN_DELETE_ROOTS and restart it.') });
    }
    disks().forEach(function (d) {
      if (d.held_by === 'not_moved_in' && on()) {
        out.push({ quiet: true, words: 'A library is being brought in, so nothing is evicted on the ' + d.path + ' disk.' });
      }
    });
    return out;
  }

  var linesMark = '';

  function drawLines() {
    var found = wrong();
    var mark = JSON.stringify(found, function (k, v) { return typeof v === 'function' ? '' : v; });
    if (mark === linesMark) return;
    linesMark = mark;
    view.lines.replaceChildren.apply(view.lines, found.map(function (w) {
      var acts = (w.acts || []).map(function (a) {
        if (typeof a[1] === 'string') return link('gl-link dk-in', a[1], a[0]);
        var b = el('button', 'gl-link dk-in', a[0], { type: 'button' });
        b.addEventListener('click', a[1]);
        return b;
      }).concat((w.changes || []).map(function (a) { return changes('gl-link dk-in', a[0], a[1]); }));
      // The download's name leads to it.
      var words = w.title && w.words.indexOf(w.title) === 0
        ? [link('dk-title', 'downloads', w.title), w.words.slice(w.title.length)] : [w.words];
      var said = el('p', 'dk-wait ' + (w.quiet ? 'is-quiet' : 'gl-amber'), [el('span', null, words)].concat(acts));
      return w.line ? el('div', null, [said, MM.panel.disks.line(w.line)]) : said;
    }));
    view.lines.hidden = !found.length;
  }

  // The limit that would let a held download start: asked where a disk is held by today's limit.
  function askHeld() {
    var at = (stats.notices || []).filter(function (n) { return n.kind === 'limit' && n.title; });
    var mark = JSON.stringify(at.map(function (n) { return [n.disk, n.title, n.need_bytes, n.seen]; })) +
      JSON.stringify(values && values.daily_limit_gb);
    if (mark === heldMark) return;
    heldMark = mark;
    held = {};
    if (!at.length) return;
    MM.api.post('/api/dashboard/would-go', { values: {} }, { ask: false }).then(function (data) {
      if (mark !== heldMark || !data.known) return;
      data.held.forEach(function (h) { held[h.disk] = h.limit_gb; });
      drawLines();
      drawEnough();
    }, function () {});
  }

  function drawEnough() {
    var found = disks().filter(function (d) { return d.key in held && held[d.key] !== null; })[0];
    set(view.enough, found ? gb(held[found.key]) + ' lets what waits start today.' : '');
  }

  /* ── The settings ── */

  function control(key, ctl, read) {
    return {
      el: ctl.el, rest: ctl.rest,
      set: function (v) { ctl.set(read ? read(v) : v); },
    };
  }

  function save(key, value, said, ctl) {
    saving[key] = true;
    var wanted = {};
    wanted[key] = value;
    return MM.save.put(wanted, { said: said, control: ctl }).then(function () {
      delete saving[key];
      return MM.save.values().then(function (now) {
        values = now;
        paint();
      });
    });
  }

  function toggle(slot, label, key, words, read) {
    var ctl = MM.controls.toggle({
      label: label, value: false,
      onChange: function (v) {
        save(key, key === 'eviction_mode' ? (v ? 'on' : 'off') : v, words[v ? 0 : 1], wrapper);
      },
    });
    var wrapper = control(key, ctl, read || truthy);
    part(slot).replaceWith(ctl.el);
    return ctl;
  }

  var evict = toggle('tog-evict', 'Automatic eviction', 'eviction_mode',
    ['Automatic eviction is on', 'Automatic eviction is off'], function (v) { return v === 'on'; });
  var onlyAgain = toggle('tog-again', 'Only evict what can be downloaded again', 'evict_only_recoverable',
    ['Only what can be downloaded again is evicted', 'Anything may be evicted']);
  var limited = toggle('tog-limit', 'Limit evictions per day', 'daily_limit_on',
    ['Evictions are limited each day', 'No limit on evictions each day']);

  var limit = MM.controls.number({
    label: 'Most per disk each day, in GB', value: 250, min: 10, max: 10000, unit: 'GB',
    onChange: function (n) { save('daily_limit_gb', n, 'Each disk evicts at most ' + n + ' GB a day', limit); },
  });
  part('num-limit').replaceWith(limit.el);

  function paint() {
    if (!values) return;
    var isOn = on();
    var cap = truthy(values.daily_limit_on);
    var only = truthy(values.evict_only_recoverable);
    if (!saving.eviction_mode) evict.set(isOn);
    if (!saving.evict_only_recoverable) onlyAgain.set(only);
    if (!saving.daily_limit_on) limited.set(cap);
    if (!saving.daily_limit_gb && !limit.el.contains(D.activeElement)) limit.set(Number(values.daily_limit_gb));
    set(part('sub-evict'), isOn ? 'Deletes the longest untouched titles when ' +
      (forNew().length ? 'the disks are full.' : shared() ? 'no disk has room.' : 'a disk runs short.') : 'Nothing is deleted.');
    set(part('sub-again'), only ? 'If no other copy is found, the title stays.' : 'An evicted title may be gone for good.');
    set(part('sub-limit'), cap ? 'A download that needs more waits.' : 'A disk evicts as much as it needs.');
    view.keepRow.hidden = !isOn;
    view.onlyOn.hidden = !isOn;
    view.limitRow.hidden = !(isOn && cap);
    drawPermission();
    if (D.activeElement !== view.field && !typed()) view.field.value = values.keep_free_gb;
    if (stats) drawSay();
    drawWould();
  }

  /* ── Keep free: says what would go, then saves ── */

  function typed() {
    return view.field.value !== '' && values && Number(view.field.value) !== Number(values.keep_free_gb) &&
      !view.save.hidden;
  }

  function wanted() {
    var n = Math.round(Number(view.field.value));
    return view.field.value === '' || isNaN(n) ? null : Math.min(1000, Math.max(1, n));
  }

  // Whether a save of what was answered for makes a title go that would not go without it.
  function evicts(a) { return !!a && a.known === true && a.sooner.length > 0; }

  function wouldWords(a) {
    if (!a || a.known !== true) {
      return 'mediaman can’t tell what would go.' + (a && a.reason ? ' ' + a.reason : '');
    }
    if (!a.count) return 'Nothing would go.';
    var names = a.titles.slice(0, a.count > 2 ? 2 : a.count).map(function (t) { return t.title; });
    if (a.count > names.length) names.push((a.count - names.length) + ' more');
    var several = a.stopped.length > 1;
    var stopped = a.stopped.length ? 'Eviction has stopped on the ' + joined(a.stopped) + (several ? ' disks' : ' disk') +
      ' and goes on once ' + (several ? 'their' : 'its') + ' space comes back. ' +
      (several ? 'Their' : 'Its') + ' titles may then go at once. ' : '';
    var words = stopped + joined(names) + (evicts(a) ? ' would go, ' : ' would still go, ') + (a.about ? 'about ' : '') + size(a.bytes) + '.';
    var today = a.today.count;
    // A stopped disk's titles may go today or not, so no count for today would be true.
    if (stopped || today === a.count) return words;
    return words + (today ? ' ' + today + ' of them today.' : ' None of them today.');
  }

  function drawWould() {
    if (saving.keep_free_gb) return;
    var v = wanted();
    var changed = v !== null && values && v !== Number(values.keep_free_gb);
    view.save.hidden = !changed;
    var a = answer && answer.v === v ? answer.a : null;
    view.save.textContent = evicts(a) ? 'Save and evict ' + (a.about ? 'about ' : '') + a.count : 'Save';
    var words = changed && answer && answer.v === v ? wouldWords(answer.a) : '';
    if (!words && !changed) words = forNewWords();
    if (Number(view.field.value) > 1000) words = ('1000 GB is the most it keeps free. ' + words).trim();
    set(view.would, words);
  }

  // *anew* asks again for the number already answered, whose answer stands until the new one comes.
  function ask(anew) {
    clearTimeout(askTimer);
    var v = wanted();
    var mine = ++asked;
    drawWould();
    if (v === null || !values || v === Number(values.keep_free_gb) || (!anew && answer && answer.v === v)) return;
    askTimer = setTimeout(function () {
      // All that has to go for it; the save itself asks only about what goes sooner.
      MM.api.post('/api/dashboard/would-go', { values: { keep_free_gb: v }, every: true }, { ask: false }).then(function (a) {
        // An answer for an older number says nothing of the one now typed.
        if (mine !== asked || wanted() !== v) return;
        answer = { v: v, a: a };
        drawWould();
      }, function () {
        if (mine !== asked || wanted() !== v) return;
        answer = { v: v, a: null };
        drawWould();
      });
    }, ASK_MS);
  }

  function reckon() {
    answer = null;
    ask();
  }

  // What would go hangs on every other setting and on the day, so the answer is asked for anew once
  // one is saved or the page is shown again.
  function askAnew() {
    reckon();
    return MM.save.values().then(function (now) {
      values = now;
      paint();
      ask();
    }, function () {});
  }

  view.field.addEventListener('input', function () { ask(); });
  view.field.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || !typed()) return;
    e.stopPropagation();
    e.preventDefault();
    view.field.value = values.keep_free_gb;
    ask();
  });

  view.form.addEventListener('submit', function (e) {
    e.preventDefault();
    var v = wanted();
    if (v === null || !values || view.save.getAttribute('aria-disabled') === 'true') return;
    if (v === Number(values.keep_free_gb)) return;
    // Where the button said Save alone, nothing was said yes to.
    var seen = answer && answer.v === v && evicts(answer.a) ? answer.a : undefined;
    view.field.value = v;
    var ctl = { el: view.form, set: function (x) { view.field.value = x; drawWould(); }, rest: function (on) { view.field.readOnly = on; } };
    var label = view.save.textContent;
    var done = MM.parts.wait(view.save, 'Saving…');
    clearTimeout(askTimer);
    asked += 1;
    saving.keep_free_gb = true;
    MM.save.put({ keep_free_gb: v }, { seen: seen, control: ctl, said: 'Keeps ' + v + ' GB free on each disk' }).then(function (result) {
      done();
      view.save.textContent = label;
      delete saving.keep_free_gb;
      return MM.save.values().then(function (now) {
        values = now;
        answer = null;
        if (result.saved) view.field.value = now.keep_free_gb;
        ask();
        paint();
      });
    });
  });

  /* ── Permission to delete ── */

  function folders() {
    var thresholds = values.disk_thresholds || {};
    var found = [];
    (values.plex_libraries || []).forEach(function (id) {
      var path = thresholds[id] && thresholds[id].path;
      if (path && found.indexOf(path) === -1) found.push(path);
    });
    return found;
  }

  // The folders on shared disks mediaman may not delete in; setup knows one for each library.
  function noLeave() {
    if (!shared()) return [];
    return [].concat.apply([], MM.panel.disks.pool().disks.map(function (d) { return d.no_leave || []; }));
  }

  function mayDelete() {
    var line = permission && permission.line;
    if (!permission) return '';
    if (permission.state === 'ok' && noLeave().length) return 'mediaman may not delete in every library’s folder yet.';
    if (permission.state === 'cannot') return 'A library’s folder is one mediaman may not delete from. Put its files in a folder of their own.';
    if (permission.state === 'some') return 'mediaman may not delete in every library’s folder yet.';
    if (line) return 'mediaman may not delete in your libraries’ folders yet.';
    var named = folders();
    // With several disks the folders typed are only some of those deleted in.
    if (permission.state === 'ok') return named.length && !many() ? 'In ' + joined(named) : 'mediaman may delete in your libraries’ folders.';
    return 'Once a library has a folder, the line to add shows here.';
  }

  var permMark = '';

  function drawPermission() {
    if (!permission || !values) return;
    var words = mayDelete();
    var mark = words + permission.line;
    if (mark === permMark) return;
    permMark = mark;
    var head = el('span', 'gl-row__t', ['Permission to delete', el('small', null, words)]);
    if (!permission.line) {
      return view.perm.replaceChildren(link('gl-row', 'settings/libraries',
        [head, el('span', 'gl-row__v', 'Libraries'), icon('i-chevron-right')]));
    }
    var how = MM.panel.disks.line(permission.line);
    how.id = 'dk-how';
    how.insertBefore(el('p', null, 'Where mediaman runs, add this line, in place of the one of that name if there is one, and restart it.'), how.firstChild);
    how.hidden = true;
    var show = el('button', 'gl-btn', 'Show how', { type: 'button', 'aria-expanded': 'false', 'aria-controls': 'dk-how' });
    show.addEventListener('click', function () {
      how.hidden = !how.hidden;
      show.setAttribute('aria-expanded', String(!how.hidden));
    });
    view.perm.replaceChildren(el('div', 'gl-row dk-perm', [head, show]), how);
  }

  function loadPermission() {
    MM.api.get('/api/setup/state').then(function (data) {
      permission = data.delete || null;
      downloads = data.mode;
      drawPermission();
      if (stats) {
        drawNote();
        drawLines();
      }
    }, function () {});
  }

  /* ── The page ── */

  function draw() {
    drawNote();
    var s = stats && stats.storage;
    view.body.hidden = !stats;
    if (!stats) return;
    view.fig.hidden = !s.total_bytes;
    page.querySelector('[data-dk="bar"]').hidden = view.key.hidden = !s.total_bytes;
    if (s.total_bytes) {
      drawFigure();
      drawBar();
    }
    drawSay();
    drawNext();
    drawLast();
    drawDisks();
    askHeld();
    drawLines();
    drawEnough();
  }

  function read(data) {
    stats = data;
    var mark = JSON.stringify([data.lines, data.storage.reclaimable_bytes, data.storage.disks.map(function (d) { return d.state; })]);
    if (mark !== lineMark) {
      // A title kept or deleted elsewhere changes what would go as well.
      if (lineMark) ask(true);
      lineMark = mark;
      loadLine();
    }
    paint();
    draw();
  }

  function looked() {
    return D.documentElement.classList.contains('has-you') && !D.hidden && MM.you.shown('disk');
  }

  function schedule() {
    clearTimeout(pollTimer);
    var busy = stats && (stats.notices || []).some(function (n) { return n.kind === 'making_room'; });
    pollTimer = setTimeout(MM.api.poll(function () {
      if (!looked()) return schedule();
      MM.panel.disks.again();
      schedule();
    }), busy ? LIVE_MS : IDLE_MS);
  }

  function again() {
    lineMark = null;
    reckon();
    MM.panel.disks.again();
  }

  function shown() {
    askAnew().then(function () { if (stats) draw(); });
    MM.panel.disks.read();
    loadPermission();
    schedule();
  }

  D.addEventListener('mm:disks-read', function (e) {
    failed = e.detail.failed;
    if (e.detail.data) read(e.detail.data);
    else draw();
  });
  D.addEventListener('mm:pool-read', function () {
    if (!stats) return draw();
    paint();
    draw();
    drawPermission();
  });
  D.addEventListener('mm:you-shown', function (e) {
    if (e.detail.group !== 'disk' || e.detail.path !== 'storage') return;
    if (e.detail.again) lineMark = null;
    shown();
  });
  D.addEventListener('mm:you-hidden', function (e) {
    if (e.detail.group !== 'disk') return;
    clearTimeout(pollTimer);
    lookedAt = null;
    // An amount left without Save is not kept for the next visit.
    if (!values || saving.keep_free_gb) return;
    view.field.value = values.keep_free_gb;
    ask();
  });
  D.addEventListener('mm:saved', askAnew);
})();
