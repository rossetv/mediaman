/**
 * settings/overview.js — overview hero refresh + storage bar.
 *
 * Responsibilities:
 *   - Paint the "Next scan" line (#ov-scan-big / #ov-scan-when) from the saved
 *     schedule, on load and after a save or Discard.
 *   - Render the storage stack bar (#ov-storage-bar / -chips / -big) by
 *     calling /api/dashboard/stats, at the same times — shown only when at
 *     least one disk threshold is saved.
 *   - Paint each service's tile (#ov-status) as its check answers, and the line above them.
 *
 * Cross-module dependencies:
 *   MM.api  (core/api.js)
 *   MM.settings.savebar.isEdited, MM.settings.diskThresholds.stored
 *
 * Exposes:
 *   MM.settings.overview.init({ boot, diskThresholds })
 *   MM.settings.overview.refreshOverviewHero(sent) — `sent`: the values of the last save, by id
 *   MM.settings.overview.paintService(service, tone, word, optional) — called by integrations.js
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var DAYS = { mon: 'Monday', tue: 'Tuesday', wed: 'Wednesday', thu: 'Thursday', fri: 'Friday', sat: 'Saturday', sun: 'Sunday' };

  // The schedule as the server has it; a blank day means no scan is scheduled.
  var SCHEDULE = { scan_day: '', scan_time: '', scan_timezone: '' };

  // A value that is absent was not sent; a blank one is the server's answer.
  function setSchedule(values) {
    Object.keys(SCHEDULE).forEach(function (key) {
      if (values[key] !== undefined && values[key] !== null) SCHEDULE[key] = values[key];
    });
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
    small.textContent = SCHEDULE.scan_time;
    big.appendChild(small);
    when.replaceChildren();
    when.appendChild(document.createTextNode('Timezone: '));
    var strong = document.createElement('b');
    strong.textContent = SCHEDULE.scan_timezone;
    when.appendChild(strong);
  }

  var storageAsked = 0;

  function paintStorageBar(diskThresholds) {
    var bar   = document.getElementById('ov-storage-bar');
    var chips = document.getElementById('ov-storage-chips');
    var big   = document.getElementById('ov-storage-big');
    if (!bar || !chips || !big) return;

    function addNote(text) {
      var note = document.createElement('span');
      note.className = 'chip-note';
      note.textContent = text;
      chips.appendChild(note);
    }

    function renderUnconfigured() {
      big.textContent = 'Not configured';
      bar.replaceChildren();
      chips.replaceChildren();
      addNote('Set library paths under Libraries & Paths to populate this view.');
    }

    function renderStorage(s) {
      big.replaceChildren();
      // Non-breaking spaces keep each figure with its unit, and the dot with
      // the figure after it, so a wrapped line can start with "·" but never end with it.
      var nb = function (v) { return String(v).replace(/ /g, '\u00a0'); };
      big.appendChild(document.createTextNode(nb(s.used) + ' '));
      var small = document.createElement('small');
      small.textContent = 'of ' + nb(s.total) + ' used ·\u00a0' + nb(s.free) + ' free';
      big.appendChild(small);

      bar.replaceChildren();
      var segs = [
        { pct: s.movies_pct, bg: 'var(--orange)' },
        { pct: s.tv_pct,     bg: 'var(--accent)' },
        { pct: s.anime_pct,  bg: 'var(--purple)' },
        { pct: s.other_pct,  bg: 'var(--t4)' },
      ];
      segs.forEach(function (seg) {
        if (!seg.pct || seg.pct <= 0) return;
        var span = document.createElement('span');
        span.style.flex = '0 0 ' + seg.pct + '%';
        span.style.background = seg.bg;
        bar.appendChild(span);
      });

      chips.replaceChildren();
      var legend = [
        { bg: 'var(--orange)',        label: 'Movies',   val: s.movies_label, pct: s.movies_pct },
        { bg: 'var(--accent)',        label: 'TV Shows', val: s.tv_label,     pct: s.tv_pct     },
        { bg: 'var(--purple)',        label: 'Anime',    val: s.anime_label,  pct: s.anime_pct  },
      ];
      if (s.other_bytes) legend.push({ bg: 'rgba(255,255,255,.3)', label: 'Other', val: s.other_label, pct: s.other_pct });
      // Types that add up to more than is used are drawn to fit it: their shares are not real.
      var shares = !(s.movies_bytes + s.tv_bytes + s.anime_bytes > s.used_bytes);
      legend.forEach(function (item) {
        var row = document.createElement('span');
        var dot = document.createElement('span');
        dot.className = 'chip-dot';
        dot.style.background = item.bg;
        row.appendChild(dot);
        row.appendChild(document.createTextNode(item.label + ' '));
        var b = document.createElement('b');
        b.textContent = shares ? item.val + ' (' + item.pct + '%)' : item.val;
        row.appendChild(b);
        chips.appendChild(row);
      });
    }

    var mine = ++storageAsked;
    // With no path per library the server reads the whole media folder, as the top bar does.
    var wholeFolder = !Object.keys(diskThresholds || {}).length;

    MM.api.get('/api/dashboard/stats')
      .then(function (data) {
        if (mine !== storageAsked) return;
        var s = data && data.storage;
        // A folder that could not be read says nothing worth showing.
        if (wholeFolder && !(s && s.total_bytes)) { renderUnconfigured(); return; }
        if (!s) return;
        renderStorage(s);
        if (wholeFolder) addNote('Whole media folder. Set a path per library for a breakdown.');
      })
      .catch(function () {
        if (mine === storageAsked && wholeFolder) renderUnconfigured();
      });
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
    paintStorageBar(MM.settings.diskThresholds.stored());
  }

  function init(opts) {
    setSchedule((opts && opts.boot) || {});
    paintSchedule();
    paintStorageBar((opts && opts.diskThresholds) || {});
  }

  /* A tile says its word only for a problem; a service unset but needed is amber, as one not answering is red. */
  var DOT = { ok: 'ok', warn: 'warn', off: 'warn', err: 'err', refused: 'err' };

  function paintService(service, tone, word, optional) {
    var tile = document.querySelector('[data-ov-service="' + service + '"]');
    if (!tile) return;
    var bad = tone !== 'ok' && tone !== 'untested';
    tile.setAttribute('data-tone', tone);
    tile.hidden = optional && tone === 'off';
    var link = tile.querySelector('.ov-svc');
    if (link) {
      link.classList.toggle('is-bad', bad);
      // The word beside a problem already says it.
      if (bad) link.removeAttribute('title'); else link.setAttribute('title', word);
    }
    var said = tile.querySelector('[data-ov-word]');
    if (said) {
      said.textContent = bad ? word : '';
      said.hidden = !bad;
    }
    var dot = tile.querySelector('.conn-dot');
    if (dot) {
      dot.classList.remove('ok', 'warn', 'err');
      if (DOT[tone]) dot.classList.add(DOT[tone]);
      dot.setAttribute('role', 'img');
      dot.setAttribute('aria-label', word);
    }
    paintSummary();
  }

  /* "All 9 services connected" once every shown tile has answered well, else how many are. */
  function paintSummary() {
    var line = document.getElementById('ov-services-sum');
    if (!line) return;
    var shown = Array.prototype.filter.call(document.querySelectorAll('[data-ov-service]'), function (tile) { return !tile.hidden; });
    var tones = shown.map(function (tile) { return tile.getAttribute('data-tone'); });
    var ok = tones.filter(function (t) { return t === 'ok'; }).length;
    line.textContent = tones.some(function (t) { return !t || t === 'untested'; }) ? 'Checking services…'
      : ok === shown.length ? 'All ' + ok + ' services connected'
      : ok + ' of ' + shown.length + ' connected';
  }

  MM.settings.overview = {
    init: init,
    refreshOverviewHero: refreshOverviewHero,
    paintService: paintService,
  };
})();
