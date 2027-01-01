/* MM.panel.disks: what each disk holds, what is wrong with it and its bar.

   read() -> Promise<data|null>   asks /api/dashboard/stats; while newer figures are on their way,
                                  or none came, it goes on asking while the panel is looked at
   again() -> Promise<data|null>  Look again and Try again
   data()      the last answer of the stats, or null
   list()      the disks, those in trouble first and then the one with the least room
   of(path)    the disk whose folders hold *path*, or null
   last(disk)  {at, available_bytes, total_bytes} of the last time its folder was read here
   kinds(disk) which of 'movie', 'tv', 'anime' have titles on it
   near(disk), holding()          nearly full; eviction is on and held on every disk
   trouble(disk) -> null or {case, title, text, disk}; troubles() those of all, worst first
   fits(disk)  the sentence of how much more fits
   bar(disk)   a .dk-bar of each kind's stays and reclaimable, then Other
   size(bytes) "1.17 TB"
   redraw(root, nodes, otherwise)  puts *nodes* in *root*, the focus and the caret staying put
   line(text)  a line to add where mediaman runs, with its Copy
   joined(names) "Media, Archive and Flash"
   pool()      the last answer of /api/disks, or null; read along with the stats
   many()      two or more disks are listed there
   listed(id)  the one with that id, or undefined
   unpluggable(d) whether all that can move off that one has
   replaced    what is said of one that is away while another is mounted in its place
   waits       and of one an admin said is coming back
   asked(d)    whether an admin is asked about that one, which is away
   speed(d)    "Fast, 690 MB/s" of one as listed, or "Not measured yet"
   order(a, b) the order of the listed disks: fastest first, then those not measured, then those gone
   way()       the sentence that says which way titles go between the disks, or ''
   without()   the names of the disks left out of the total where several are listed

   `mm:disks-read` on document, detail {data, failed}, follows each answer and each failure;
   data.outdated says that the figures lack what was done last. `mm:pool-read` follows each
   answer of /api/disks.

   Needs core/api.js and core/dom.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;

  /* A disk is nearly full when less than this share of it is left above what is kept free. */
  var NEARLY = 0.02;
  // What downloads always leave free on a disk, whatever eviction is set to.
  var LEAST_FREE = 100 * (1 << 20);
  var AGAIN_MS = [2000, 5000, 15000, 60000]; // from one ask to the next while newer figures are read
  var READ_AT = 'mm-disks-read';
  var EVICTING = ['eviction_mode', 'keep_free_gb', 'daily_limit_gb', 'daily_limit_on',
    'evict_only_recoverable', 'plex_libraries', 'disk_thresholds'];
  var NAMES = { movie: 'Films', tv: 'TV', anime: 'Anime', other: 'Other' };
  var COLOURS = { movie: 'space-c--movies', tv: 'space-c--tv', anime: 'space-c--anime', other: 'space-c--other' };
  // What holds eviction where it is switched on and does not run.
  var HELD = {
    downloads_off: 'Downloads are off, so nothing is evicted.',
    not_moved_in: 'A library is being brought in, so nothing is evicted.',
  };

  var shown = null;
  var pooled = null;
  var asked = 0;
  var timer = null;
  var waiting = 0; // the ask that came due while nobody was looking

  function size(n) {
    var gb = (n || 0) / (1 << 30);
    if (gb >= 1024 * 1000) return (gb / 1024 / 1024).toFixed(2).replace(/\.?0+$/, '') + ' PB';
    if (gb >= 1000) return (gb / 1024).toFixed(2).replace(/\.?0+$/, '') + ' TB';
    if (gb >= 100) return Math.round(gb) + ' GB';
    return (Math.round(gb * 10) / 10) + ' GB';
  }

  // A figure keeps its unit with it when the line wraps.
  function nb(n) { return size(n).replace(/ /g, '\u00a0'); }

  function figures() { return (shown && shown.storage) || null; }

  function all() { return (figures() && figures().disks) || []; }

  function wanted() { return !!shown && shown.mode === 'on'; }

  function held(disk) { return (wanted() && HELD[disk.held_by]) || ''; }

  function evicts(disk) { return wanted() && !HELD[disk.held_by]; }

  function notice(disk, kind) {
    return ((shown && shown.notices) || []).filter(function (n) { return n.kind === kind && n.disk === disk.key; })[0];
  }

  // The first download the disk's notice tells of, or '': short of what it keeps free is not a wait.
  function queued(disk) {
    var n = notice(disk, disk.state);
    return (n && (n.title || (n.waiting || [])[0])) || '';
  }

  // With eviction off nothing is kept free, so only a download that waits, or that last room, tells.
  function isShort(disk, on) {
    if (disk.state === 'waiting' && queued(disk)) return true;
    if (!on) {
      var stopped = disk.state === 'stopped' && notice(disk, 'stopped');
      return disk.free_bytes < LEAST_FREE || !!(stopped && (stopped.waiting || []).length);
    }
    return disk.state === 'stopped' || (disk.state === 'limit' && !!queued(disk));
  }

  function holding() { return all().length > 0 && all().every(held); }

  function near(disk) {
    return !!disk && disk.readable !== false && evicts(disk) &&
      disk.free_bytes - disk.keep_free_bytes < NEARLY * disk.total_bytes;
  }

  function trouble(disk) {
    if (!disk) return null;
    var on = evicts(disk);
    var who = 'the ' + disk.path + ' disk';
    var Who = 'The ' + disk.path + ' disk';
    function say(name, title, text) { return { case: name, title: title, text: text, disk: disk.key }; }

    if (disk.readable === false) {
      return say('unread', Who + ' can’t be read', 'Nothing is evicted or filed there until it answers.');
    }
    if (isShort(disk, on)) {
      if (disk.state === 'stopped') {
        return say('stopped', 'Eviction has stopped on ' + who, 'Evicting gave no space back. Check the disk again under Disk space.');
      }
      var one = (disk.state === 'waiting' || disk.state === 'limit') && queued(disk);
      if (one) {
        var waits = one + ' is waiting.';
        var text = disk.state === 'limit' ? waits + ' Today’s limit is reached.' : waits;
        return say(disk.state === 'limit' ? 'limit' : 'waiting', 'A download waits for room on ' + who, text);
      }
    }
    var keep = disk.keep_free_bytes;
    if (near(disk) && disk.free_bytes + disk.evictable_bytes - keep < NEARLY * disk.total_bytes) {
      var free = size(disk.free_bytes) + ' is free, mediaman keeps ' + (disk.for_new_bytes ? 'at least ' : '') + size(keep);
      if (disk.free_bytes <= keep) {
        return say('full', Who + ' is full', free + ', and too little can be evicted to make up the rest.');
      }
      return say('full', Who + ' is almost full', free + ', and too little is left to evict. After ' +
        size(disk.free_bytes - keep) + ' more, downloads for it wait.');
    }
    if (!on && disk.free_bytes < NEARLY * disk.total_bytes) {
      return say('off', Who + ' is almost full',
        size(disk.free_bytes) + ' is free. ' +
          (held(disk) || 'Eviction is off, so downloads for it wait once it is full.'));
    }
    return null;
  }

  // The room above what is kept free, as a share of the disk.
  function room(disk) {
    if (disk.readable === false) return -Infinity;
    return (disk.free_bytes - (evicts(disk) ? disk.keep_free_bytes : 0)) / (disk.total_bytes || 1);
  }

  function list() {
    return all().slice().sort(function (a, b) {
      return (trouble(b) ? 1 : 0) - (trouble(a) ? 1 : 0) || room(a) - room(b);
    });
  }

  function troubles() { return list().map(trouble).filter(Boolean); }

  function of(path) {
    var at = String(path || '').replace(/\/+$/, '');
    return all().filter(function (d) {
      return (d.folders || []).some(function (folder) {
        var root = folder.replace(/\/+$/, '');
        return at === root || at.indexOf(root + '/') === 0;
      });
    })[0] || null;
  }

  function full(disk) { return Math.round((1 - disk.free_bytes / (disk.total_bytes || 1)) * 100); }

  function fits(disk) {
    if (!evicts(disk)) return 'Room for ' + nb(disk.free_bytes) + ' more.';
    var spare = disk.free_bytes - disk.keep_free_bytes;
    if (!near(disk) && spare > 0) return 'Room for ' + nb(spare) + ' more before anything is evicted.';
    var line = full(disk) + '% full. ' +
      (spare > 0 ? 'Room for ' + nb(spare) + ' more before titles are evicted' : 'Titles are evicted as room is needed');
    return line + (disk.reclaimable_bytes ? '; up to ' + nb(disk.reclaimable_bytes) + ' is reclaimable.' : '.');
  }

  function kinds(disk) {
    var by = (figures() && figures().kinds) || {};
    return Object.keys(COLOURS).filter(function (kind) {
      if (kind === 'other') return false;
      return by[kind] && (by[kind].disks || []).indexOf(disk.key) !== -1;
    });
  }

  // Each kind's stays and reclaimable bytes in the order drawn, Other last, cut off at the disk's size.
  function byKind(disk, total) {
    var left = total;
    function take(bytes) {
      var got = Math.min(Math.max(bytes || 0, 0), left);
      left -= got;
      return got;
    }
    return Object.keys(NAMES).map(function (kind) {
      var k = disk.kinds[kind] || {};
      var size = take(k.size_bytes);
      var room = Math.min(k.reclaimable_bytes || 0, size);
      return { kind: kind, size: size, parts: [[COLOURS[kind], size - room], [COLOURS[kind] + ' space-hatch', room]] };
    }).filter(function (k) { return k.size; });
  }

  function bar(disk) {
    var total = disk.total_bytes || 1;
    var label = full(disk) + '% full';
    var parts;
    if (disk.kinds) {
      var split = byKind(disk, total);
      parts = [].concat.apply([], split.map(function (k) { return k.parts; }));
      label = split.map(function (k) { return NAMES[k.kind] + ' ' + size(k.size); }).concat(label).join(', ');
    } else {
      // An answer not split by kind: only a disk of one kind takes its colour.
      var held = kinds(disk);
      var colour = (held.length === 1 && COLOURS[held[0]]) || COLOURS.other;
      parts = [[colour, disk.stays_bytes], [colour + ' space-hatch', disk.reclaimable_bytes]];
    }
    var node = el('span', 'dk-bar', null, { role: 'img', 'aria-label': label });
    parts.forEach(function (part) {
      if (!part[1]) return;
      var seg = el('i', part[0]);
      seg.style.width = (part[1] / total * 100) + '%';
      node.appendChild(seg);
    });
    return node;
  }

  /* ── The last reading of each folder, for a disk that can't be read ── */

  function kept() {
    try { return JSON.parse(window.localStorage.getItem(READ_AT)) || {}; } catch (e) { return {}; }
  }

  function keep(disks) {
    var out = kept();
    disks.forEach(function (disk) {
      if (disk.readable === false) return;
      (disk.folders || []).forEach(function (folder) {
        out[folder] = { at: Date.now(), available_bytes: disk.available_bytes, total_bytes: disk.total_bytes };
      });
    });
    try { window.localStorage.setItem(READ_AT, JSON.stringify(out)); } catch (e) { /* only the time is lost */ }
  }

  function last(disk) {
    var read = kept();
    var folder = (disk.folders || []).filter(function (f) { return read[f]; })[0];
    return folder ? read[folder] : null;
  }

  /* ── The disks as listed ── */

  function joined(names) {
    return names.length < 2 ? names.join('') : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1];
  }

  function many() { return !!pooled && pooled.disks.length > 1; }

  function listed(id) { return pooled && pooled.disks.filter(function (d) { return d.id === id; })[0]; }

  // A disk's speed in the units its maker prints on it, and the word for it.
  function speed(d) {
    if (!d.speed) return 'Not measured yet';
    var mb = Math.round(d.speed / 1e6);
    var word = mb >= 1000 ? 'Very fast' : mb >= 300 ? 'Fast' : mb >= 100 ? 'Medium' : 'Slow';
    return word + ', ' + (mb >= 1000 ? (mb / 1000).toFixed(1).replace(/\.0$/, '') + '\u00a0GB/s' : Math.max(mb, 1) + '\u00a0MB/s');
  }

  // What a disk keeps free in all, with the room a fast one keeps for new titles; '' where it keeps none.
  function keeps(disk) {
    if (!disk || disk.readable === false || !evicts(disk)) return '';
    var fresh = disk.for_new_bytes || 0;
    return (fresh ? 'up to ' : '') + nb(disk.keep_free_bytes + fresh);
  }

  function order(a, b) {
    function last(d) { return d.state === 'gone' ? 2 : d.speed ? 0 : 1; }
    return last(a) - last(b) || (b.speed || 0) - (a.speed || 0) || (b.size || b.total) - (a.size || a.total) ||
      a.name.localeCompare(b.name);
  }

  var NAMED_STEPS = 4; // speeds named one by one

  function way() {
    var groups = ((pooled && pooled.tiers) || []).map(function (ids) { return ids.map(listed).filter(Boolean); });
    var unknown = [].concat.apply([], groups).filter(function (d) { return !d.speed; });
    var steps = groups.map(function (g) { return g.filter(function (d) { return d.speed; }); })
      .filter(function (g) { return g.length; });
    if (!steps.length || [].concat.apply([], groups).length < 2) return '';
    function either(g) {
      var names = g.map(function (d) { return d.name; });
      if (names.length > 3) return 'one of ' + names.length + ' disks';
      return names.length < 2 ? names[0] : names.slice(0, -1).join(', ') + ' or ' + names[names.length - 1];
    }
    var on = steps.slice(1);
    // A disk kept to its own libraries takes new titles first, so only the moves are told.
    var kept = pooled.kept_first;
    if (!on.length && kept) return '';
    if (!on.length && !unknown.length) {
      return joined(steps[0].map(function (d) { return d.name; })) +
        ' are about equally fast, so new titles go to the one with the most room.';
    }
    var several = steps[0].length > 1;
    var said = kept ? '' : 'New titles go to ' + either(steps[0]) + ' first.';
    if (on.length) {
      var then = on.length < NAMED_STEPS ? on.map(either).join(', then to ') : either(on[0]) + ', and so on down the list';
      // None moves before all of the first step are low on room.
      var full = steps[0].length > 3 ? 'the ' + steps[0].length + ' fastest shared disks'
        : joined(steps[0].map(function (d) { return d.name; }));
      said += kept ? 'As ' + full + (several ? ' fill, their' : ' fills, its') + ' titles'
        : ' As ' + (several ? 'they fill' : 'it fills') + ', those';
      said += ' untouched longest move to ' + then + '.';
    }
    if (unknown.length) {
      said += ' ' + joined(unknown.map(function (d) { return d.name; })) + (unknown.length > 1 ? ' count' : ' counts') +
        ' as the slowest until measured.';
    }
    return said;
  }

  function unpluggable(d) { return d.state === 'empty' || (d.state === 'emptying' && !!d.emptying.rest_moved); }

  function askedOf(d) {
    var away = d.state === 'away' && d.away;
    return !!away && away.asked && away.answer !== 'coming' && !away.restart;
  }

  function without() {
    if (!many()) return [];
    return pooled.disks.filter(function (d) {
      var read = all().filter(function (s) { return s.id === d.id; })[0];
      return d.state === 'away' || (d.state !== 'gone' && !!read && read.readable === false);
    }).map(function (d) { return d.name; });
  }

  function askPool(mine) {
    MM.api.get('/api/disks').then(function (answer) {
      if (mine !== asked || !answer || !Array.isArray(answer.disks)) return;
      pooled = answer;
      D.dispatchEvent(new CustomEvent('mm:pool-read', { detail: null }));
    }, function () { /* the page stands as the figures alone draw it */ });
  }

  /* ── Parts of the pages ── */

  /* The one that had the focus, by its data-k, has it again, or what *otherwise* selects. */
  function redraw(root, nodes, otherwise) {
    var had = D.activeElement && root.contains(D.activeElement) ? D.activeElement : null;
    var key = had && had.getAttribute('data-k');
    var from = had && had.selectionStart;
    var to = had && had.selectionEnd;
    root.replaceChildren.apply(root, nodes.filter(Boolean));
    if (!key) return;
    var back = root.querySelector('[data-k="' + key + '"]') || root.querySelector(otherwise);
    if (!back) return;
    back.focus({ preventScroll: true });
    if (typeof from === 'number' && back.setSelectionRange) back.setSelectionRange(from, to);
  }

  function line(text) {
    var copy = el('button', 'gl-link', 'Copy', { type: 'button', 'aria-label': 'Copy the line' });
    copy.addEventListener('click', function () {
      MM.dom.copyText(text).then(function () { copy.textContent = 'Copied'; }, function () { copy.textContent = 'Couldn’t copy'; });
    });
    return el('div', 'dk-how', [el('code', null, text), copy]);
  }

  /* ── Reading ── */

  function looking() { return !D.hidden && D.documentElement.classList.contains('has-you'); }

  function told(failed) {
    D.dispatchEvent(new CustomEvent('mm:disks-read', { detail: { data: shown, failed: failed } }));
  }

  /* *count* counts the asks since the first, while newer figures are on their way or none came. */
  function ask(count) {
    var mine = ++asked;
    clearTimeout(timer);
    waiting = 0;

    askPool(mine);

    function later() {
      timer = setTimeout(MM.api.poll(function () {
        if (mine !== asked) return;
        if (looking()) ask(count + 1);
        else waiting = count + 1;
      }), AGAIN_MS[Math.min(count, AGAIN_MS.length - 1)]);
    }

    return MM.api.get('/api/dashboard/stats', count ? undefined : { recent: true }).then(function (data) {
      if (mine !== asked) return shown;
      shown = data;
      keep(all());
      if (data.reading || data.outdated) later();
      told(false);
      return shown;
    }, function (err) {
      if (mine !== asked) return shown;
      var silent = err.status === 503;
      // A first reading still being taken has not failed.
      if (silent && err.data && err.data.detail && err.data.detail.reading) {
        later();
        return shown;
      }
      if (silent || count) later();
      told(true);
      return shown;
    });
  }

  function look() { if (waiting && looking()) ask(waiting); }

  D.addEventListener('mm:you-shown', look);
  D.addEventListener('visibilitychange', look);
  D.addEventListener('mm:saved', function (e) {
    if (asked && e.detail.keys.some(function (key) { return EVICTING.indexOf(key) !== -1; })) ask(1);
  });

  MM.panel = MM.panel || {};
  MM.panel.disks = {
    read: function () { return ask(0); },
    again: function () { return ask(1); },
    data: function () { return shown; },
    list: list,
    of: of,
    last: last,
    kinds: kinds,
    near: near,
    holding: holding,
    trouble: trouble,
    troubles: troubles,
    fits: fits,
    bar: bar,
    size: size,
    joined: joined,
    redraw: redraw,
    line: line,
    pool: function () { return pooled; },
    many: many,
    listed: listed,
    speed: speed,
    keeps: keeps,
    order: order,
    way: way,
    unpluggable: unpluggable,
    replaced: 'Another disk is mounted in its place, and can be added once this one is gone for good.',
    waits: 'You said it is coming back, so mediaman waits.',
    asked: askedOf,
    without: without,
  };
})();
