/**
 * settings/overview.js — the storage figures, the weekly email's day, and the services.
 *
 * Responsibilities:
 *   - Paint the "Next weekly email" line (#ov-scan-big / #ov-scan-when) from the saved
 *     day and time, on load and after a save or Discard.
 *   - Read /api/dashboard/stats and draw its storage figures twice: the storage bar and its key on Overview
 *     (#ov-storage-*) and the strip above Cleanup's settings (#set-now), at the same times. Solid is
 *     what stays, hatched is reclaimable, and free is an empty track. The strip is drawn with the
 *     storage panel's own bar and swatches (_watch_space.css), as the panel can open over it.
 *   - Keep Cleanup's side line to the switch.
 *   - Paint each service's tile (#ov-status) as its check answers.
 *
 * Cross-module dependencies:
 *   MM.api  (core/api.js)
 *   MM.settings.integrations.mailFields (settings/integrations.js) — what sending an email needs
 *   MM.settings.savebar.isEdited
 *
 * Exposes:
 *   MM.settings.overview.init({ boot })
 *   MM.settings.overview.paintSchedule() — once the fields hold what is saved
 *   MM.settings.overview.refreshOverviewHero(sent) — `sent`: the values of the last save, by id
 *   MM.settings.overview.paintService(service, tone, word, optional) — called by integrations.js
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
        .toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' }).replace(' ', '\u00a0');
    } catch (_err) {
      return '';
    }
  }

  // What the weekly email still lacks to be sent, as { to, say }, or null.
  function mailLacks() {
    var sb = MM.settings.savebar;
    function kept(id) {
      var value = sb && sb.savedValue ? sb.savedValue(id) : undefined;
      if (value === undefined) {
        var el = document.getElementById(id);
        value = el ? el.value : '';
      }
      return String(value || '').trim();
    }
    // The provider's own settings first: the Base URL alone sends nothing.
    if (!MM.settings.integrations.mailFields(kept).every(kept)) return { to: '#intg-email', say: 'Set up email' };
    return kept('base_url') ? null : { to: '#setg-general', say: 'Add a Base URL' };
  }

  function paintSchedule() {
    var big = document.getElementById('ov-scan-big');
    var when = document.getElementById('ov-scan-when');
    if (!big || !when) return;
    var lacks = mailLacks();
    var scheduled = !!String(SCHEDULE.scan_day).trim();
    // How often it runs says nothing while it never runs.
    var support = document.getElementById('ov-scan-support');
    if (support) support.hidden = !!lacks || !scheduled;
    if (lacks) {
      big.textContent = 'Not set up';
      var link = document.createElement('a');
      link.href = lacks.to;
      link.textContent = lacks.say;
      when.replaceChildren();
      when.appendChild(link);
      when.appendChild(document.createTextNode(' to send it.'));
      return;
    }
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
  var READING = 'Reading the disks…';
  var UNREAD = 'Couldn’t read the disks.';

  // A figure keeps its unit with it when the line wraps.
  function nb(text) { return String(text).replace(/ /g, '\u00a0'); }

  // A size the way the storage panel writes it ("1.17 TB", "5 GB"), as the panel can open over this page.
  function size(n) {
    var gb = (n || 0) / (1 << 30);
    if (gb >= 1024 * 1000) return (gb / 1024 / 1024).toFixed(2).replace(/\.?0+$/, '') + ' PB';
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
    downloads_off: 'Downloads are switched off on this server, so nothing is evicted.',
    not_moved_in: 'Nothing is evicted until your library is brought in.',
  };

  // The dashboard's figures, as a figure of this page: `f` is its `storage`, `mode` the eviction mode,
  // `foot` what holds eviction up, whatever it is set to.
  function paintOverviewStorage(f, mode, foot) {
    var bar   = document.getElementById('ov-storage-bar');
    var chips = document.getElementById('ov-storage-chips');
    var big   = document.getElementById('ov-storage-big');
    var key   = document.getElementById('ov-storage-key');
    var note  = document.getElementById('ov-storage-note');
    if (!bar || !chips || !big || !key || !note) return;
    keepRoom(bar.closest('.ov-storage'), bar.classList.contains('skel'));
    bar.classList.remove('skel');
    bar.replaceChildren();
    chips.replaceChildren();
    big.replaceChildren();
    note.textContent = '';
    var sum = document.getElementById('ov-storage-sum');
    if (sum) sum.textContent = '';
    var shown = !!f && f.readable;
    // An empty track says all of it is free.
    bar.hidden = key.hidden = !shown;
    if (!shown) {
      var unset = f && !f.configured;
      if (unset) big.textContent = 'Not set up';
      else big.appendChild(el('small', '', UNREAD));
      var said = el('span', 'chip-note', unset ? 'Set library paths under Libraries & Paths to populate this view.' : '');
      if (!unset) said.appendChild(tryAgain());
      chips.appendChild(said);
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
    // The key's parts add up to the total; this says how the available figure comes out of them.
    if (sum && f.configured) {
      sum.textContent = 'Available: ' + (f.would_be ? 'only what is free, with eviction off.' : nowSum(f).trim());
    }
    note.textContent = f.configured
      ? NOTES[foot && foot.state] || NOTES[mode] || ''
      : 'Whole media folder. Give each library a folder under Libraries & Paths to see what is reclaimable.';
  }

  var shownStorage = null;

  /* *box* as it was served, while the disks were read, is never made smaller by what comes of it:
     what is under it would jump up. One not on screen has no height to keep. */
  function keepRoom(box, reading) {
    if (box && reading && box.offsetHeight) box.style.minHeight = box.offsetHeight + 'px';
  }

  // What the eviction switch on the page says, or null with no switch to read.
  function evictionOn() {
    var tog = document.querySelector('[data-toggle][data-target="eviction_mode"]');
    return tog ? tog.getAttribute('aria-checked') === 'true' : null;
  }

  // The strip's parts in the storage panel's order and words, each with the panel's bar part and swatch.
  var NOW_PARTS = [
    { key: 'stays_bytes', label: 'Stays', seg: '', sw: 'space-sw' },
    { key: 'reclaimable_bytes', label: 'Reclaimable', seg: '', sw: 'space-sw space-hatch' },
    { key: 'free_bytes', label: 'Free', seg: 'space-seg--free space-c--free', sw: 'space-sw space-sw--free' },
  ];

  // What makes up the figure, from each disk's own figures. A disk counts its free space and what it
  // can reclaim less what it keeps free, and nothing below that, so a disk under its mark by more than
  // it can reclaim is named rather than the sum made to balance. A disk that cannot be read is in none
  // of the figures.
  function nowSum(f) {
    var room = f.reclaimable_bytes || 0;
    var free = f.free_bytes || 0;
    var disks = f.disks || [];
    var kept = 0, short = 0, under = 0, uncovered = 0;
    var read = disks.filter(function (d) { return d.readable !== false; });
    read.forEach(function (d) {
      var keep = d.keep_free_bytes || 0, gap = keep - (d.free_bytes || 0);
      kept += keep;
      if (gap > 0) {
        short += gap;
        under += 1;
        if ((d.reclaimable_bytes || 0) < gap) uncovered += 1;
      }
    });
    var parts = [room && nb(size(room)) + ' reclaimable', free && nb(size(free)) + ' free'].filter(Boolean);
    var line = parts.length ? parts.join(' and ') : 'nothing is reclaimable or free';
    if (kept) line += ', less the ' + nb(size(kept)) + (read.length > 1 ? ' the disks keep' : ' the disk keeps') + ' free';
    if (!room && free) line += '; nothing is reclaimable';
    line += '. ';
    if (under === 1) {
      line += (read.length === 1 ? 'The disk is ' : 'A disk is ') + nb(size(short)) + ' under what it keeps free' +
        (uncovered ? ', more than it can reclaim' : '') + '. ';
    } else if (under > 1) {
      line += under + ' disks are ' + nb(size(short)) + ' under what they keep free' +
        (uncovered === 0 || uncovered === under ? ', between them' : '') +
        (uncovered === under ? ', more than they can reclaim'
          : uncovered ? '; ' + (uncovered === 1 ? 'one' : uncovered) + ' cannot reclaim enough to cover it' : '') + '. ';
    }
    return line;
  }

  // The same figures as a bar, its key and a line, above Cleanup's settings.
  function paintNow(f) {
    shownStorage = f;
    var box = document.getElementById('set-now');
    var bar = document.getElementById('set-now-bar');
    var key = document.getElementById('set-now-key');
    var words = document.getElementById('set-now-words');
    if (!box || !bar || !key || !words) return;
    keepRoom(box, box.classList.contains('is-loading'));
    box.classList.remove('is-loading');
    bar.classList.remove('skel');
    bar.replaceChildren();
    key.replaceChildren();
    key.hidden = true;
    words.replaceChildren();
    bar.hidden = !f || !f.readable;
    if (bar.hidden) {
      words.textContent = f && !f.configured
        ? 'Not set up: give the libraries a folder under Libraries & Paths to see their disks here.'
        : UNREAD + ' ';
      if (!f || f.configured) words.appendChild(tryAgain());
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
    // A part with nothing in it is left out, so the bar's round ends are those of the parts it has.
    var parts = NOW_PARTS.filter(function (p) { return f[p.key] > 0; });
    parts.forEach(function (p, i) {
      var seg = el('span', ['space-seg', p.seg, i === 0 && 'space-seg--first', i === parts.length - 1 && 'space-seg--last']
        .filter(Boolean).join(' '));
      seg.style.setProperty('--v', f[p.key] / total * 1000);
      if (p.key === 'reclaimable_bytes') {
        seg.style.setProperty('--part', 1);
        seg.appendChild(el('i', 'space-seg__room space-hatch'));
      }
      bar.appendChild(seg);
    });
    key.hidden = false;
    // As in the panel, an empty part is said in words, never as "0 GB".
    parts.forEach(function (p) {
      var item = el('span');
      item.appendChild(el('i', p.sw));
      var label = p.key === 'reclaimable_bytes' && f.configured && f.would_be ? 'Would be reclaimable' : p.label;
      item.appendChild(document.createTextNode(label + ' '));
      item.appendChild(el('b', '', nb(size(f[p.key]))));
      key.appendChild(item);
    });
    words.appendChild(el('b', '', nb(size(f.available_bytes)) + ' available'));
    var rest = ' of ' + nb(size(f.total_bytes));
    if (!f.configured) {
      rest += ', all of it free space. Give each library a folder under Libraries & Paths and mediaman can tell what is reclaimable. ';
    } else if (f.would_be) {
      rest += ': only what is free, with eviction off. ';
    } else {
      rest += ': ' + nowSum(f);
    }
    words.appendChild(document.createTextNode(rest));
    var open = el('button', 'set-now__link', 'Open the storage panel');
    open.type = 'button';
    open.setAttribute('data-space-open', 'storage');
    words.appendChild(open);
  }

  // Both drawings as they were served, until the disks have been read.
  function paintLoading() {
    var big = document.getElementById('ov-storage-big');
    var bar = document.getElementById('ov-storage-bar');
    var chips = document.getElementById('ov-storage-chips');
    var box = document.getElementById('set-now');
    var now = document.getElementById('set-now-bar');
    var words = document.getElementById('set-now-words');
    if (big) big.replaceChildren(el('small', '', READING));
    if (chips) chips.replaceChildren();
    var sum = document.getElementById('ov-storage-sum');
    if (sum) sum.textContent = '';
    if (words) words.textContent = READING;
    if (box) box.classList.add('is-loading');
    [bar, now].forEach(function (node) {
      if (!node) return;
      node.hidden = false;
      node.classList.add('skel');
    });
  }

  function tryAgain() {
    var again = el('button', 'set-now__link', 'Try again');
    again.type = 'button';
    again.addEventListener('click', function () { paintLoading(); paintStorage(); });
    return again;
  }

  function paintStorage() {
    var mine = ++storageAsked;
    // The meter and the storage panel ask for the same figures as the page opens.
    MM.api.get('/api/dashboard/stats', { recent: true })
      .then(function (data) {
        if (mine !== storageAsked) return;
        paintOverviewStorage(data.storage, data.mode, data.foot);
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

  /* Sonarr and Radarr no longer used, or their move given up: their saved addresses and keys go,
     so deleting works again. */
  function wireArrForget() {
    var card = document.querySelector('[data-arr-card]');
    var btn = card && card.querySelector('[data-arr-forget]');
    if (!btn) return;
    var msg = card.querySelector('[data-arr-msg]');
    var moving = card.getAttribute('data-arr-card') === 'move';
    var asking = false;
    btn.addEventListener('click', function () {
      if (asking) return;
      asking = true;
      window.UIFeedback.confirm(moving ? {
        title: 'Give up the move and turn deleting back on?',
        body: 'mediaman stops waiting for what Sonarr and Radarr still hold, and deletes and evicts again. What hasn\u2019t been brought in stays out. If either app still runs, it can download again what mediaman deletes.',
        confirmLabel: 'Give up the move',
      } : {
        title: 'Remove the Sonarr and Radarr settings?',
        body: 'If either is still running, it can download again what mediaman deletes or evicts. Their addresses and keys cannot be brought back from here.',
        confirmLabel: 'Remove their settings',
      }).then(function (ok) {
        if (!ok) { asking = false; return; }
        msg.hidden = true;
        MM.reauth.run(function () { return MM.api.delete('/api/settings/arr'); }, {
          title: 'Confirm it\u2019s you',
          descText: moving ? 'Turning deleting back on needs your password.' : 'Removing saved keys needs your password.',
          confirmLabel: moving ? 'Give up' : 'Remove',
        }).then(function () { card.remove(); }, function (err) {
          asking = false;
          if (err && err.error === 'reauth_cancelled') return;
          msg.textContent = MM.api.messageOf(err, 'Couldn\u2019t remove them. Try again.');
          msg.hidden = false;
        });
      });
    });
  }

  function init(opts) {
    wireArrForget();
    setSchedule((opts && opts.boot) || {});
    paintStorage();
    paintSideLine();
  }

  /* A tile says its word only for a problem; a service unset but needed is amber, as one not answering is red.
     An optional one left unset says so quietly beside a grey dot. */
  var DOT = { ok: 'ok', warn: 'warn', off: 'off', err: 'err', refused: 'err' };

  function paintService(service, tone, word, optional) {
    var tile = document.querySelector('[data-ov-service="' + service + '"]');
    if (!tile) return;
    var spare = tone === 'off' && !!optional;
    var bad = tone !== 'ok' && tone !== 'untested' && !spare;
    var says = bad || spare;
    tile.setAttribute('data-tone', tone);
    var link = tile.querySelector('.ov-svc');
    if (link) {
      link.classList.toggle('is-bad', bad);
      link.classList.toggle('is-spare', spare);
      // The word beside a tile already says it.
      if (says) link.removeAttribute('title'); else link.setAttribute('title', word);
    }
    var said = tile.querySelector('[data-ov-word]');
    if (said) {
      said.textContent = says ? word : '';
      said.hidden = !says;
    }
    var dot = tile.querySelector('.conn-dot');
    if (dot) {
      dot.classList.remove('ok', 'warn', 'err', 'off');
      dot.classList.add(spare ? 'off' : DOT[tone] || 'off');
      // Named only where no word beside it says the same.
      if (says) {
        dot.removeAttribute('role');
        dot.removeAttribute('aria-label');
        dot.setAttribute('aria-hidden', 'true');
      } else {
        dot.removeAttribute('aria-hidden');
        dot.setAttribute('role', 'img');
        dot.setAttribute('aria-label', word);
      }
    }
  }

  MM.settings.overview = {
    init: init,
    paintSchedule: paintSchedule,
    refreshOverviewHero: refreshOverviewHero,
    paintService: paintService,
    paintSideLine: paintSideLine,
  };
})();
