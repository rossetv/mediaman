/**
 * settings/disks.js — the disks: one card, on Overview and at the top of Cleanup.
 *
 * Responsibilities:
 *   - Read /api/dashboard/stats, ask again while newer figures are read, and draw the card
 *     in #ov-disks (with the totals by kind) and #set-disks. Each disk is a row: its folders,
 *     free space, a bar of what stays and what is reclaimable, and how much more fits.
 *   - Say which disks mediaman cannot make room on by itself, and which are only nearly full.
 *   - Unfold Cleanup's "Permission to delete" (#perm-how).
 *
 * Cross-module dependencies:
 *   MM.api  (core/api.js)
 *   MM.dom  (core/dom.js)
 *
 * Exposes:
 *   MM.settings.disks.init() / refresh()  — refresh() after a save
 *   MM.settings.disks.repaint()           — the eviction switch was turned and not saved
 *   MM.settings.disks.retry()             — ask for newer figures, as a row's Try again does
 *   MM.settings.disks.data()              — the last answer, or null
 *   MM.settings.disks.of(path)            — the disk whose folders hold path, or null
 *   MM.settings.disks.near(disk)          — nearly full
 *   MM.settings.disks.trouble(disk)       — null, or { case, title, text, act: 'storage' | 'cleanup' }
 *   MM.settings.disks.troubles()          — those of all disks, worst first
 *   MM.settings.disks.holding()           — eviction is on and held on every disk
 *   MM.settings.disks.lead(key)           — Overview's card has a button to Storage for this disk
 *   MM.settings.disks.bar(disk), size(bytes)
 *
 * Sends 'mm:disks-read' on the document after each answer, and each failure to get one.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var el = MM.dom.el;

  /* A disk is nearly full when less than this share of it is left above what is kept free. */
  var NEARLY = 0.02;
  // What downloads always leave free on a disk, whatever eviction is set to.
  var LEAST_FREE = 100 * (1 << 20);
  var READING = 'Reading the disks…';
  var UNREAD = 'Couldn’t read the disks.';
  var KINDS = [['movie', 'Films'], ['tv', 'TV'], ['anime', 'Anime'], ['other', 'Other']];

  var shown = null;
  var led = ''; // the disk Overview's top card has its own button to Storage for
  var stale = false; // the figures on show could not be read again

  // A size the way the storage panel writes it ("1.17 TB", "5 GB"), as the panel can open over this page.
  function size(n) {
    var gb = (n || 0) / (1 << 30);
    if (gb >= 1024 * 1000) return (gb / 1024 / 1024).toFixed(2).replace(/\.?0+$/, '') + ' PB';
    if (gb >= 1000) return (gb / 1024).toFixed(2).replace(/\.?0+$/, '') + ' TB';
    if (gb >= 100) return Math.round(gb) + ' GB';
    return (Math.round(gb * 10) / 10) + ' GB';
  }

  // A figure keeps its unit with it when the line wraps.
  function nb(n) { return size(n).replace(/ /g, '\u00a0'); }

  // What the eviction switch says, or null with no switch to read.
  function switchOn() {
    var tog = document.querySelector('[data-toggle][data-target="eviction_mode"]');
    return tog ? tog.getAttribute('aria-checked') === 'true' : null;
  }

  // What holds eviction where it is switched on and does not run.
  var HELD = {
    downloads_off: 'Downloads are off, so nothing is evicted.',
    not_moved_in: 'A library is being brought in, so nothing is evicted.',
  };

  // Whether eviction is switched on: the switch, turned and not yet saved, says how it will be.
  function wanted() {
    var on = switchOn();
    return on === null ? !!shown && shown.mode === 'on' : on;
  }

  // Why eviction, switched on, does not run on *disk*, or ''.
  function held(disk) { return (wanted() && HELD[disk.held_by]) || ''; }

  // Whether mediaman evicts from *disk*.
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

  // Whether eviction, switched on, is held on every disk.
  function holding() {
    var disks = (figures() && figures().disks) || [];
    return disks.length > 0 && disks.every(held);
  }

  function near(disk) {
    return !!disk && disk.readable !== false && evicts(disk) &&
      disk.free_bytes - disk.keep_free_bytes < NEARLY * disk.total_bytes;
  }

  function trouble(disk) {
    if (!disk) return null;
    var on = evicts(disk);
    var who = 'the ' + disk.path + ' disk';
    var Who = 'The ' + disk.path + ' disk';
    function say(name, title, text, act) { return { case: name, title: title, text: text, act: act || 'storage', disk: disk.key }; }

    if (disk.readable === false) {
      return say('unread', Who + ' can’t be read', 'Nothing is evicted or filed there until it answers.');
    }
    if (isShort(disk, on)) {
      if (disk.state === 'stopped') {
        return say('stopped', 'Eviction has stopped on ' + who, 'Evicting gave no space back. Open Storage to check the disk again.');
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
      var free = size(disk.free_bytes) + ' is free, mediaman keeps ' + size(keep);
      if (disk.free_bytes <= keep) {
        return say('full', Who + ' is full', free + ', and too little can be evicted to make up the rest.');
      }
      return say('full', Who + ' is almost full', free + ', and too little is left to evict. After ' +
        size(disk.free_bytes - keep) + ' more, downloads for it wait.');
    }
    if (!on && disk.free_bytes < NEARLY * disk.total_bytes) {
      return say('off', Who + ' is almost full',
        size(disk.free_bytes) + ' is free. ' +
          (held(disk) || 'Eviction is off, so downloads for it wait once it is full.'), 'cleanup');
    }
    return null;
  }

  function figures() { return (shown && shown.storage) || null; }

  // The room above what is kept free, as a share of the disk.
  function room(disk) {
    if (disk.readable === false) return -Infinity;
    return (disk.free_bytes - (evicts(disk) ? disk.keep_free_bytes : 0)) / (disk.total_bytes || 1);
  }

  // Disks in trouble first, then the one with the least room.
  function sorted() {
    var disks = (figures() && figures().disks) || [];
    return disks.map(function (d) { return { disk: d, trouble: trouble(d) }; }).sort(function (a, b) {
      return (b.trouble ? 1 : 0) - (a.trouble ? 1 : 0) || room(a.disk) - room(b.disk);
    });
  }

  function troubles() {
    return sorted().map(function (row) { return row.trouble; }).filter(Boolean);
  }

  function of(path) {
    var at = String(path || '').replace(/\/+$/, '');
    var disks = (figures() && figures().disks) || [];
    return disks.filter(function (d) {
      return (d.folders || []).some(function (folder) {
        var root = folder.replace(/\/+$/, '');
        return at === root || at.indexOf(root + '/') === 0;
      });
    })[0] || null;
  }

  function full(disk) { return Math.round((1 - disk.free_bytes / (disk.total_bytes || 1)) * 100); }

  function bar(disk) {
    var node = el('div', 'space-disk__bar');
    node.setAttribute('role', 'img');
    node.setAttribute('aria-label', full(disk) + '% full');
    var total = disk.total_bytes || 1;
    [['space-disk__part space-disk__part--stays', disk.stays_bytes],
      ['space-disk__part space-disk__part--room space-hatch', disk.reclaimable_bytes]].forEach(function (part) {
      var seg = el('i', part[0]);
      seg.style.setProperty('--w', (part[1] || 0) / total);
      node.appendChild(seg);
    });
    return node;
  }

  /* ── The card ── */

  function tryAgain(onPress) {
    var again = el('button', 'dsk-again', 'Try again');
    again.type = 'button';
    again.addEventListener('click', onPress);
    return again;
  }

  function fits(disk) {
    var on = evicts(disk);
    if (!on) return 'Room for ' + nb(disk.free_bytes) + ' more.';
    var spare = disk.free_bytes - disk.keep_free_bytes;
    if (!near(disk) && spare > 0) return 'Room for ' + nb(spare) + ' more before anything is evicted.';
    var line = full(disk) + '% full. ' +
      (spare > 0 ? 'Room for ' + nb(spare) + ' more before titles are evicted' : 'Titles are evicted as room is needed');
    return line + (disk.reclaimable_bytes ? '; up to ' + nb(disk.reclaimable_bytes) + ' is reclaimable.' : '.');
  }

  function beside(disk) {
    var folders = disk.folders || [];
    if (folders.length > 1) {
      return 'One disk: ' + folders.slice(0, -1).join(', ') + ' and ' + folders[folders.length - 1];
    }
    return folders[0] !== disk.path ? folders[0] || '' : '';
  }

  function row(disk, found) {
    var unread = disk.readable === false;
    var node = el('div', 'dsk-row' + (found ? ' is-low' : ''));
    var line = el('div', 'dsk-row__l');
    var name = el('span', 'dsk-row__n', disk.path);
    if (beside(disk)) name.appendChild(el('small', '', beside(disk)));
    var figure = el('span', 'dsk-row__f');
    if (unread) figure.appendChild(el('b', '', 'Can’t be read'));
    else {
      figure.appendChild(el('b', '', nb(disk.free_bytes) + '\u00a0free'));
      figure.appendChild(document.createTextNode(' of ' + nb(disk.total_bytes)));
    }
    line.appendChild(name);
    line.appendChild(figure);
    node.appendChild(line);
    if (!unread) node.appendChild(bar(disk));
    node.appendChild(el('p', 'dsk-row__w', found ? found.text : fits(disk)));
    if (!unread && disk.leaving_bytes) {
      node.appendChild(el('p', 'dsk-row__w', nb(disk.leaving_bytes) + ' of removed files is still on its way.'));
    }
    if (unread) node.appendChild(tryAgain(retry));
    if (found && found.act === 'storage') node.appendChild(openStorage(disk));
    return node;
  }

  function openStorage(disk) {
    var acts = el('div', 'dlg-acts');
    var open = el('button', 'btn btn--ghost btn--sm', 'Open Storage');
    open.type = 'button';
    open.setAttribute('data-space-open', 'storage');
    open.setAttribute('data-space-disk', disk.key);
    acts.appendChild(open);
    return acts;
  }

  function headline(free, total, words) {
    var node = el('div', 'dsk-sum');
    node.appendChild(el('b', '', nb(free) + '\u00a0free'));
    node.appendChild(el('span', '', 'of ' + nb(total) + words));
    return node;
  }

  function saying(words) {
    var node = el('div', 'dsk-sum');
    node.appendChild(el('span', '', words));
    return node;
  }

  function foot(parts) {
    var node = el('div', 'dsk-foot');
    parts.forEach(function (part) {
      var item = el('span');
      if (part[2]) item.appendChild(el('i', part[2]));
      item.appendChild(document.createTextNode(part[0] + ' '));
      item.appendChild(el('b', '', size(part[1])));
      node.appendChild(item);
    });
    return node;
  }

  function byKind(s) {
    return foot(KINDS.filter(function (kind) {
      return s.kinds && s.kinds[kind[0]] && (kind[0] !== 'other' || s.kinds.other.size_bytes);
    }).map(function (kind) { return [kind[1], s.kinds[kind[0]].size_bytes]; }));
  }

  // What the headline adds: what evicting would free, or why what could go does not now.
  function freeable(disks, reclaimable) {
    if (reclaimable) return '. Evicting everything reclaimable would free ' + nb(reclaimable) + ' more.';
    var going = disks.filter(function (d) { return evicts(d) && d.evictable_bytes; });
    if (!going.length) return '. Nothing is reclaimable.';
    var bytes = nb(going.reduce(function (n, d) { return n + d.evictable_bytes; }, 0));
    return going.some(function (d) { return d.held_by === 'stopped'; })
      ? '. Eviction has stopped; evicting could free ' + bytes + ' more once it runs again.'
      : '. Today’s limit is reached; from tomorrow, evicting could free ' + bytes + ' more.';
  }

  // The card's parts; *kinds* says whether it ends with the totals by kind.
  function card(kinds) {
    var s = figures();
    if (!s) {
      var failed = saying(UNREAD + ' ');
      failed.appendChild(tryAgain(again));
      return [failed];
    }
    var out = [];
    if (!s.configured) {
      if (s.readable) out.push(headline(s.free_bytes, s.total_bytes, '.'));
      var line = el('div', 'dsk-row');
      var link = el('a', 'dsk-link', 'Give each library a folder in Libraries to see its disk.');
      link.href = '#setg-libraries';
      line.appendChild(link);
      out.push(line);
      if (s.readable && kinds) out.push(byKind(s));
      return out;
    }
    var rows = sorted();
    var read = rows.filter(function (r) { return r.disk.readable !== false; }).map(function (r) { return r.disk; });
    function sum(key) { return read.reduce(function (n, d) { return n + (d[key] || 0); }, 0); }
    var on = read.some(evicts);
    var reclaimable = sum('reclaimable_bytes');
    if (read.length) {
      var off = '. ' + (held(read[0]) || 'Eviction is off.');
      out.push(headline(sum('free_bytes'), sum('total_bytes'), on ? freeable(read, reclaimable) : off));
    } else {
      var unread = saying(UNREAD + ' ');
      unread.appendChild(tryAgain(again));
      out.push(unread);
    }
    rows.forEach(function (r) { out.push(row(r.disk, r.trouble)); });
    if (read.length) {
      // An empty part is left out, as in the storage panel.
      out.push(foot([['Stays', sum('stays_bytes'), 'space-sw'],
        [on ? 'Reclaimable' : 'Would be reclaimable', reclaimable, 'space-sw space-hatch'],
        ['Free', sum('free_bytes'), 'space-sw space-sw--free']].filter(function (p) { return p[1] > 0; })));
      // By kind counts every title, so beside sums that leave a disk out it would not add up.
      if (kinds && read.length === rows.length) out.push(byKind(s));
    }
    return out;
  }

  var BOXES = [['ov-disks', true], ['set-disks', false]];

  function boxes() {
    return BOXES.map(function (b) { return document.getElementById(b[0]); }).filter(Boolean);
  }

  /* A card as it was served, while the disks were read, is never made smaller by what comes of it:
     what is under it would jump up. One not on screen has no height to keep. */
  function draw() {
    BOXES.forEach(function (b) {
      var box = document.getElementById(b[0]);
      if (!box) return;
      if (box.classList.contains('is-loading') && box.offsetHeight) box.style.minHeight = box.offsetHeight + 'px';
      box.classList.remove('is-loading');
      var parts = card(b[1]);
      if (stale) {
        var line = saying('Couldn’t read them again. ');
        line.appendChild(tryAgain(function () { dim(true); read(); }));
        parts.push(line);
      }
      box.replaceChildren.apply(box, parts);
    });
    spare();
  }

  // A row on Overview has no way to Storage of its own where the card above has one for its disk.
  function spare() {
    var box = document.getElementById('ov-disks');
    if (!box) return;
    box.querySelectorAll('[data-space-disk]').forEach(function (button) {
      button.parentNode.hidden = button.getAttribute('data-space-disk') === led;
    });
  }

  function lead(key) { led = key || ''; spare(); }

  function paintLoading() {
    drawn = '';
    boxes().forEach(function (box) {
      box.classList.add('is-loading');
      box.replaceChildren(saying(READING));
    });
  }

  function again() { paintLoading(); read(); }

  // Figures from before what the person did last, or old ones.
  function dim(on) {
    boxes().forEach(function (box) { box.classList.toggle('is-outdated', !!on); });
  }

  // Ask for newer figures, those on show dimmed until they come.
  function retry() { dim(true); read(1); }

  /* ── Reading ── */

  var asked = 0;
  var AGAIN_MS = [2000, 5000, 15000, 60000]; // from one ask to the next while newer figures are read
  var againTimer = null;
  var onShow = null; // watches for either card to be on show
  var drawn = ''; // the figures both cards show, 'none' when they could not be read

  /* Ask for the figures and draw them in both places; *count* counts the asks since, while newer
     ones are on their way or there are none to tell. */
  function read(count) {
    var mine = ++asked;
    count = count || 0;
    clearTimeout(againTimer);
    if (onShow) onShow.disconnect();

    function take(data) {
      dim(data && data.outdated);
      shown = data;
      if (stale) { stale = false; drawn = ''; }
      var now = data ? JSON.stringify([data.storage, data.mode, data.notices]) : 'none';
      if (now === drawn) return; // so what has the focus stays
      drawn = now;
      draw();
    }
    function told() { document.dispatchEvent(new CustomEvent('mm:disks-read', { detail: {} })); }
    function askAgain() {
      againTimer = setTimeout(MM.api.poll(function () { whenOnShow(function () { read(count + 1); }); }),
        AGAIN_MS[Math.min(count, AGAIN_MS.length - 1)]);
    }

    // The meter and the storage panel ask for the same figures as the page opens.
    MM.api.get('/api/dashboard/stats', count ? undefined : { recent: true })
      .then(function (data) {
        if (mine !== asked) return;
        take(data);
        if (data.reading || data.outdated) askAgain();
        told();
      }, function (err) {
        if (mine !== asked) return;
        // A first reading still being taken has not failed: what is on show stays.
        if (err.status === 503 && err.data && err.data.detail && err.data.detail.reading) {
          askAgain();
          return;
        }
        var silent = err.status === 503;
        var kept = !silent && drawn !== '' && drawn !== 'none';
        if (!kept) take(null);
        else if (!count) {
          dim(true); // they may lack what was just saved
          if (!stale) { stale = true; draw(); }
        }
        if (silent || kept || count) askAgain();
        told();
      });
  }

  // *go* once either card is on the screen; a page in the background shows none.
  function whenOnShow(go) {
    onShow = new IntersectionObserver(function (entries) {
      if (!entries.some(function (e) { return e.isIntersecting; })) return;
      onShow.disconnect();
      go();
    });
    boxes().forEach(function (box) { onShow.observe(box); });
  }

  function refresh() { read(); }

  function repaint() {
    if (shown) draw();
  }

  function wirePermission() {
    var card = document.querySelector('.perm-row');
    if (!card) return;
    // The button comes and goes with the line to add.
    card.addEventListener('click', function (e) {
      var press = e.target.closest('[data-perm-how]');
      var how = document.getElementById('perm-how');
      if (!press || !how) return;
      how.hidden = !how.hidden;
      press.setAttribute('aria-expanded', how.hidden ? 'false' : 'true');
    });
  }

  function init() {
    wirePermission();
    read();
  }

  MM.settings.disks = {
    init: init,
    refresh: refresh,
    retry: retry,
    repaint: repaint,
    data: function () { return shown; },
    of: of,
    near: near,
    trouble: trouble,
    troubles: troubles,
    holding: holding,
    lead: lead,
    bar: bar,
    size: size,
  };
})();
