/**
 * settings/overview.js — the storage figures, the weekly email's day, and the services.
 *
 * Responsibilities:
 *   - Paint the "Next weekly email" line (#ov-scan-big / #ov-scan-when) from the saved
 *     day and time, on load and after a save or Discard.
 *   - Read /api/dashboard/stats and draw its storage figures twice: the storage bar and its key on Overview
 *     (#ov-storage-*) and the "Right now" strip above Cleanup's settings (#set-now), at the
 *     same times. Solid is what stays, hatched is reclaimable, and free is an empty track.
 *   - Keep Cleanup's side line to the switch, and its "only what can be downloaded again"
 *     switch off while neither Radarr nor Sonarr is entered.
 *   - Paint each service's tile (#ov-status) as its check answers, and the line above them.
 *
 * Cross-module dependencies:
 *   MM.api  (core/api.js)
 *   MM.settings.savebar.isEdited, MM.settings.savebar.markDirty
 *
 * Exposes:
 *   MM.settings.overview.init({ boot })
 *   MM.settings.overview.refreshOverviewHero(sent) — `sent`: the values of the last save, by id
 *   MM.settings.overview.paintService(service, tone, word) — called by integrations.js
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var DAYS = { mon: 'Monday', tue: 'Tuesday', wed: 'Wednesday', thu: 'Thursday', fri: 'Friday', sat: 'Saturday', sun: 'Sunday' };

  // The schedule as the server has it; a blank day means no weekly email is scheduled.
  var SCHEDULE = { scan_day: '', scan_time: '', scan_timezone: '' };

  // A value that is absent was not sent; a blank one is the server's answer.
  function setSchedule(values) {
    Object.keys(SCHEDULE).forEach(function (key) {
      if (values[key] !== undefined && values[key] !== null) SCHEDULE[key] = values[key];
    });
  }

  var WEEKDAYS = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'];

  // The date of the next weekly email, by the clock of its own timezone, as "19 Dec"; empty where it cannot be told.
  function nextDate(day, time, zone) {
    var at = /^(\d{1,2}):(\d{2})/.exec(time);
    var index = WEEKDAYS.indexOf(String(day).trim().toLowerCase());
    if (!at || index === -1) return '';
    try {
      var now = {};
      new Intl.DateTimeFormat('en-GB', {
        timeZone: zone || 'UTC', year: 'numeric', month: 'numeric', day: 'numeric',
        hour: 'numeric', minute: 'numeric', hourCycle: 'h23',
      }).formatToParts(new Date()).forEach(function (part) { now[part.type] = parseInt(part.value, 10); });
      var today = Date.UTC(now.year, now.month - 1, now.day);
      var ahead = (index - new Date(today).getUTCDay() + 7) % 7;
      if (ahead === 0 && now.hour * 60 + now.minute >= Number(at[1]) * 60 + Number(at[2])) ahead = 7;
      return new Date(today + ahead * 86400000)
        .toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
    } catch (_err) {
      return '';
    }
  }

  function paintSchedule() {
    var big = document.getElementById('ov-scan-big');
    var when = document.getElementById('ov-scan-when');
    if (!big || !when) return;
    var scheduled = !!String(SCHEDULE.scan_day).trim();
    // How often it runs says nothing while it never runs.
    var support = document.getElementById('ov-scan-support');
    if (support) support.hidden = !scheduled;
    if (!scheduled) {
      big.textContent = 'Not scheduled';
      when.replaceChildren();
      return;
    }
    var days = String(SCHEDULE.scan_day).split(',').map(function (token) {
      return DAYS[token.trim().toLowerCase()] || token.trim();
    });
    // Several days are named short.
    var day = days.length > 1 ? days.map(function (name) { return name.slice(0, 3); }).join(', ') : days[0];
    big.replaceChildren();
    big.appendChild(document.createTextNode(day + ' '));
    var small = document.createElement('small');
    var date = days.length === 1 ? nextDate(SCHEDULE.scan_day, SCHEDULE.scan_time, SCHEDULE.scan_timezone) : '';
    small.textContent = (date ? date + ', ' : '') + SCHEDULE.scan_time;
    big.appendChild(small);
    when.replaceChildren();
    when.appendChild(document.createTextNode('Timezone: '));
    var strong = document.createElement('b');
    strong.textContent = SCHEDULE.scan_timezone;
    when.appendChild(strong);
  }

  var storageAsked = 0;

  // A figure keeps its unit with it when the line wraps.
  function nb(text) { return String(text).replace(/ /g, '\u00a0'); }

  // A size the way the storage panel writes it ("1.17 TB", "5 GB"), as the panel can open over this page.
  function size(n) {
    var gb = (n || 0) / (1 << 30);
    if (gb >= 1000) return (gb / 1024).toFixed(2).replace(/\.?0+$/, '') + ' TB';
    if (gb >= 100) return Math.round(gb) + ' GB';
    return (Math.round(gb * 10) / 10) + ' GB';
  }

  var el = MM.dom.el;

  function span(style, className) {
    var node = el('span', className);
    node.style.flex = '0 0 ' + style.pct + '%';
    if (style.bg) node.style.background = style.bg;
    if (style.hatch) node.style.setProperty('--c', style.hatch);
    return node;
  }

  var KINDS = [
    { key: 'movie', label: 'Movies', colour: 'var(--orange)' },
    { key: 'tv', label: 'TV Shows', colour: 'var(--accent)' },
    { key: 'anime', label: 'Anime', colour: 'var(--purple)' },
    { key: 'other', label: 'Other', colour: 'var(--set-other)' },
  ];

  var NOTES = {
    on: 'Automatic eviction is on: reclaimable titles are evicted only when a disk needs room.',
    off: 'Automatic eviction is off: nothing is evicted, and a download waits when its disk is full.',
  };

  // The dashboard's figures, as a figure of this page: `f` is its `storage`, `mode` the eviction mode.
  function paintOverviewStorage(f, mode) {
    var bar   = document.getElementById('ov-storage-bar');
    var chips = document.getElementById('ov-storage-chips');
    var big   = document.getElementById('ov-storage-big');
    var key   = document.getElementById('ov-storage-key');
    var note  = document.getElementById('ov-storage-note');
    if (!bar || !chips || !big || !key || !note) return;
    bar.replaceChildren();
    chips.replaceChildren();
    big.replaceChildren();
    note.textContent = '';
    var shown = !!f && f.readable;
    key.hidden = !shown;
    if (!shown) {
      big.textContent = f && !f.configured ? 'Not set up' : '—';
      chips.appendChild(el('span', 'chip-note', f && !f.configured
        ? 'Set library paths under Libraries & Paths to populate this view.'
        : 'Couldn’t read the disks. Reload to try again.'));
      return;
    }
    big.appendChild(document.createTextNode(nb(size(f.available_bytes)) + ' '));
    big.appendChild(el('small', '', 'available of ' + nb(size(f.total_bytes))));

    var total = f.total_bytes || 1;
    KINDS.forEach(function (kind) {
      var k = f.kinds[kind.key];
      var solid = k.size_bytes - k.reclaimable_bytes;
      if (solid > 0) bar.appendChild(span({ pct: solid / total * 100, bg: kind.colour }));
      if (k.reclaimable_bytes > 0) {
        bar.appendChild(span({ pct: k.reclaimable_bytes / total * 100, hatch: kind.colour }, 'ov-hatch'));
      }
      if (kind.key === 'other' && !k.size_bytes) return;
      var row = el('span');
      var dot = el('span', 'chip-dot');
      dot.style.background = kind.colour;
      row.appendChild(dot);
      row.appendChild(document.createTextNode(kind.label + ' '));
      row.appendChild(el('b', '', size(k.size_bytes)));
      chips.appendChild(row);
    });

    document.getElementById('ov-key-stays').textContent = size(f.stays_bytes);
    document.getElementById('ov-key-reclaimable').textContent = size(f.reclaimable_bytes);
    document.getElementById('ov-key-reclaimable-word').textContent = f.configured && f.would_be ? 'Would be reclaimable' : 'Reclaimable';
    document.getElementById('ov-key-free').textContent = size(f.free_bytes);
    note.textContent = f.configured
      ? NOTES[mode] || ''
      : 'Whole media folder. Give each library a folder under Libraries & Paths to see what is reclaimable.';
  }

  var shownStorage = null;

  // What the eviction switch on the page says, or null with no switch to read.
  function evictionOn() {
    var tog = document.querySelector('[data-toggle][data-target="eviction_mode"]');
    return tog ? tog.getAttribute('aria-checked') === 'true' : null;
  }

  // The same figures in words, above Cleanup's settings.
  function paintNow(f) {
    shownStorage = f;
    var box = document.getElementById('set-now');
    var bar = document.getElementById('set-now-bar');
    var words = document.getElementById('set-now-words');
    if (!box || !bar || !words) return;
    box.classList.remove('is-loading');
    bar.replaceChildren();
    words.replaceChildren();
    if (!f || !f.readable) {
      words.textContent = f && !f.configured
        ? 'Not set up: give the libraries a folder under Libraries & Paths to see their disks here.'
        : 'Couldn’t read the disks. Reload to try again.';
      return;
    }
    // The switch turned and not yet saved: read as it will once saved. Off, only the free space is
    // available; on, each disk's free space above what it keeps free plus what it could reclaim.
    if (f.configured && !f.would_be && evictionOn() === false) {
      f = Object.assign({}, f, { would_be: true, available_bytes: f.free_bytes, above_keep_free_bytes: f.free_bytes, short_of_keep_free_bytes: 0 });
    } else if (f.configured && f.would_be && evictionOn() === true) {
      var above = 0, available = 0;
      (f.disks || []).forEach(function (d) {
        above += Math.max(d.free_bytes - d.keep_free_bytes, 0);
        available += Math.max(d.free_bytes + d.reclaimable_bytes - d.keep_free_bytes, 0);
      });
      f = Object.assign({}, f, {
        would_be: false, available_bytes: available, above_keep_free_bytes: above,
        short_of_keep_free_bytes: Math.max(above + f.reclaimable_bytes - available, 0),
      });
    }
    box.classList.toggle('is-idle', f.would_be);
    var total = f.total_bytes || 1;
    var stays = el('i');
    stays.style.setProperty('--w', f.stays_bytes / total * 100 + '%');
    var hatch = el('i', 'is-hatch');
    hatch.style.setProperty('--w', f.reclaimable_bytes / total * 100 + '%');
    bar.appendChild(stays);
    bar.appendChild(hatch);
    words.appendChild(el('b', '', 'Right now: ' + nb(size(f.available_bytes)) + ' available'));
    var rest;
    if (!f.configured) {
      rest = ' of ' + nb(size(f.total_bytes)) + ', all of it free space. Give each library a folder under Libraries & Paths and mediaman can tell what is reclaimable. ';
    } else if (f.would_be) {
      rest = ' of ' + nb(size(f.total_bytes)) + ', only what is free. ' + nb(size(f.reclaimable_bytes)) + ' would be reclaimable with eviction\u00a0on. ';
    } else {
      var short = f.short_of_keep_free_bytes || 0;
      var above = f.above_keep_free_bytes || 0;
      var sum = short
        ? (above ? nb(size(above)) + ' free above what each disk keeps free, plus ' : '') + nb(size(f.reclaimable_bytes)) +
          ' reclaimable, less ' + nb(size(short)) + ' to get back to ' +
          (f.disks && f.disks.length > 1 ? 'what each disk keeps' : nb(size(f.keep_free_bytes))) + ' free'
        : nb(size(above)) + ' free above what each disk keeps free, plus ' + nb(size(f.reclaimable_bytes)) + ' reclaimable';
      rest = ' of ' + nb(size(f.total_bytes)) + ': ' + sum + '. ';
    }
    words.appendChild(document.createTextNode(rest));
    var open = el('button', 'set-now__link', 'Open the storage panel');
    open.type = 'button';
    open.setAttribute('data-space-open', 'storage');
    words.appendChild(open);
  }

  function paintStorage() {
    var mine = ++storageAsked;
    MM.api.get('/api/dashboard/stats')
      .then(function (data) {
        if (mine !== storageAsked) return;
        paintOverviewStorage(data.storage, data.mode);
        paintNow(data.storage);
      }, function () { if (mine === storageAsked) { paintOverviewStorage(null); paintNow(null); } });
  }

  var SIDE_LINES = {
    on: 'Evict only when a disk needs room',
    off: 'Automatic eviction is off',
  };

  // The side list says what the switch is set to, as it is turned.
  function paintSideLine() {
    var tog = document.querySelector('[data-toggle][data-target="eviction_mode"]');
    var line = document.querySelector('.stx-link[data-sec="cleanup"] .stx-link__sub');
    if (tog && line) line.textContent = SIDE_LINES[tog.getAttribute('aria-checked') === 'true' ? 'on' : 'off'];
    if (shownStorage) paintNow(shownStorage);
  }

  // Whether Radarr or Sonarr has both its address and its key entered on the page.
  function arrEntered() {
    function has(id) { var node = document.getElementById(id); return !!node && node.value.trim() !== ''; }
    return (has('radarr_url') && has('radarr_api_key')) || (has('sonarr_url') && has('sonarr_api_key'));
  }

  // A row's words, as its control gives them for Radarr or Sonarr being entered or not.
  function sayRow(control, entered) {
    var row = control && control.closest('.setg-row');
    var sub = row && row.querySelector('.setg-row-sub');
    var words = control && control.getAttribute(entered ? 'data-sub-arr' : 'data-sub-noarr');
    if (sub && words) sub.textContent = words;
  }

  // Only what can be downloaded again needs somewhere to ask: with none entered it is off and stays off.
  function paintRecoverable(edited) {
    var tog = document.querySelector('[data-toggle][data-target="evict_only_recoverable"]');
    var input = document.getElementById('evict_only_recoverable');
    if (!tog || !input) return;
    var entered = arrEntered();
    sayRow(tog, entered);
    sayRow(document.querySelector('[data-toggle][data-target="eviction_mode"]'), entered);
    tog.setAttribute('aria-disabled', entered ? 'false' : 'true');
    if (!entered && tog.classList.contains('on')) {
      tog.classList.remove('on');
      tog.setAttribute('aria-checked', 'false');
      input.value = 'false';
      if (edited && MM.settings.savebar) MM.settings.savebar.markDirty();
    }
  }

  function wireCleanup() {
    ['radarr_url', 'radarr_api_key', 'sonarr_url', 'sonarr_api_key'].forEach(function (id) {
      var node = document.getElementById(id);
      if (node) node.addEventListener('input', function () { paintRecoverable(true); });
    });
    paintSideLine();
  }

  // A field changed since the last save was sent shows something else than the server has.
  function refreshOverviewHero(sent) {
    var saved = {};
    Object.keys(SCHEDULE).forEach(function (key) {
      var el = document.getElementById(key);
      if (!el) return;
      saved[key] = MM.settings.savebar.isEdited(el) ? sent && sent[key] : el.value;
    });
    setSchedule(saved);
    paintSchedule();
    paintStorage();
    paintSideLine();
  }

  function init(opts) {
    setSchedule((opts && opts.boot) || {});
    paintSchedule();
    paintStorage();
    wireCleanup();
  }

  /* A tile says its word only for a problem; a service unset but needed is amber, as one not answering is red.
     One mediaman can do without (data-optional), left unset, says so quietly beside a grey dot. */
  var DOT = { ok: 'ok', warn: 'warn', off: 'warn', err: 'err', refused: 'err' };

  function paintService(service, tone, word) {
    var tile = document.querySelector('[data-ov-service="' + service + '"]');
    if (!tile) return;
    var spare = tone === 'off' && tile.hasAttribute('data-optional');
    var bad = tone !== 'ok' && tone !== 'untested' && !spare;
    tile.setAttribute('data-tone', tone);
    var link = tile.querySelector('.ov-svc');
    if (link) {
      link.classList.toggle('is-bad', bad);
      link.classList.toggle('is-spare', spare);
      // The word beside a tile already says it.
      if (bad || spare) link.removeAttribute('title'); else link.setAttribute('title', word);
    }
    var said = tile.querySelector('[data-ov-word]');
    if (said) {
      said.textContent = bad || spare ? word : '';
      said.hidden = !(bad || spare);
    }
    var dot = tile.querySelector('.conn-dot');
    if (dot) {
      dot.classList.remove('ok', 'warn', 'err', 'off');
      if (spare) dot.classList.add('off');
      else if (DOT[tone]) dot.classList.add(DOT[tone]);
      dot.setAttribute('role', 'img');
      dot.setAttribute('aria-label', word);
    }
    paintSummary();
  }

  /* "All 9 services connected"; "7 connected · 2 not set up"; a problem first, by name when it is
     the only one: "Radarr not answering · 8 of 9 connected". */
  function paintSummary() {
    var line = document.getElementById('ov-services-sum');
    if (!line) return;
    var tiles = Array.prototype.slice.call(document.querySelectorAll('[data-ov-service]'));
    var tone = function (tile) { return tile.getAttribute('data-tone'); };
    var ok = tiles.filter(function (t) { return tone(t) === 'ok'; }).length;
    var unset = tiles.filter(function (t) { return tone(t) === 'off'; }).length;
    var bad = tiles.filter(function (t) { return ['ok', 'off'].indexOf(tone(t)) === -1; });
    var text;
    if (tiles.some(function (t) { return !tone(t) || tone(t) === 'untested'; })) text = 'Checking services…';
    else if (ok === tiles.length) text = 'All ' + ok + ' services connected';
    else if (!ok && !bad.length) text = 'None set up yet';
    else {
      var counts = unset ? ok + ' connected · ' + unset + ' not set up' : ok + ' of ' + tiles.length + ' connected';
      var problem = '';
      if (bad.length === 1) {
        var name = bad[0].querySelector('.nm');
        var word = bad[0].querySelector('[data-ov-word]');
        problem = (name ? name.textContent : '') + ' ' + (word ? word.textContent.toLowerCase() : 'has a problem');
      } else if (bad.length) {
        problem = bad.length + ' services need attention';
      }
      text = problem ? problem + ' · ' + counts : counts;
    }
    line.textContent = text;
    line.classList.toggle('is-bad', bad.length > 0);
  }

  MM.settings.overview = {
    init: init,
    refreshOverviewHero: refreshOverviewHero,
    paintService: paintService,
    paintSideLine: paintSideLine,
  };
})();
