/**
 * settings/overview.js — the weekly email's day, Cleanup's rows, and the services.
 *
 * Responsibilities:
 *   - Paint the "Next weekly email" line (#ov-scan-big / #ov-scan-when) from the saved
 *     day and time, on load and after a save or Discard.
 *   - Have the disks card (settings/disks.js) read on load and after a save, and drawn again as
 *     the eviction switch is turned.
 *   - Keep Cleanup's side line, rows and their words to its switches.
 *   - Paint each service's tile (#ov-status) as its check answers.
 *
 * Cross-module dependencies:
 *   MM.settings.disks (settings/disks.js)
 *   MM.settings.integrations.mailFields (settings/integrations.js) — what sending an email needs
 *   MM.settings.savebar.isEdited
 *
 * Exposes:
 *   MM.settings.overview.init({ boot })
 *   MM.settings.overview.paintSchedule() — once the fields hold what is saved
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
    // The provider's own settings first: the Web address alone sends nothing.
    if (!MM.settings.integrations.mailFields(kept).every(kept)) return { to: '#intg-email', say: 'Set up email' };
    return kept('base_url') ? null : { to: '#setg-general', say: 'Add a Web address' };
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

  // What a switch on the page says, or null with no switch to read.
  function switchOn(target) {
    var tog = document.querySelector('[data-toggle][data-target="' + target + '"]');
    return tog ? tog.getAttribute('aria-checked') === 'true' : null;
  }

  var SIDE_LINES = {
    on: 'Evict only when a disk needs room',
    off: 'Automatic eviction is off',
  };

  // Rows and words that hang on a switch. A number that can't be saved stays on show, to be put right.
  function paintRows() {
    var eviction = switchOn('eviction_mode');
    if (eviction === null) return;
    var limit = switchOn('daily_limit_on') !== false;
    Array.prototype.forEach.call(document.querySelectorAll('[data-row]'), function (row) {
      var key = row.getAttribute('data-row');
      var shown = eviction && (key !== 'daily_limit_gb' || limit);
      var field = document.getElementById(key);
      if (!shown && field && field.type === 'number') {
        var n = Number(field.value);
        shown = field.value === '' || n < Number(field.getAttribute('min')) || n > Number(field.getAttribute('max'));
      }
      row.hidden = !shown;
    });
    ['while', 'unless'].forEach(function (when) {
      Array.prototype.forEach.call(document.querySelectorAll('[data-' + when + ']'), function (node) {
        if (switchOn(node.getAttribute('data-' + when)) === (when === 'while')) node.removeAttribute('data-away');
        else node.setAttribute('data-away', '');
      });
    });
  }

  // The side list and the rows say what the switches are set to, as they are turned.
  function paintSideLine() {
    var tog = document.querySelector('[data-toggle][data-target="eviction_mode"]');
    var line = document.querySelector('.stx-link[data-sec="cleanup"] .stx-link__sub');
    if (tog && line) line.textContent = SIDE_LINES[tog.getAttribute('aria-checked') === 'true' ? 'on' : 'off'];
    paintRows();
    if (MM.settings.disks) MM.settings.disks.repaint();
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
    if (MM.settings.disks) MM.settings.disks.refresh();
    paintSideLine();
  }

  function init(opts) {
    setSchedule((opts && opts.boot) || {});
    if (MM.settings.disks) MM.settings.disks.init();
    paintSideLine();
  }

  /* A tile's dot, and its word under the name. */
  var DOT = { ok: 'ok', warn: 'warn', err: 'err', refused: 'err' };

  function paintService(service, tone, word) {
    var tile = document.querySelector('[data-ov-service="' + service + '"]');
    if (!tile) return;
    tile.setAttribute('data-tone', tone);
    var said = tile.querySelector('[data-ov-word]');
    if (said) said.textContent = word;
    var dot = tile.querySelector('.conn-dot');
    if (dot) {
      dot.classList.remove('ok', 'warn', 'err', 'off');
      dot.classList.add(DOT[tone] || 'off');
      dot.setAttribute('aria-hidden', 'true');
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
