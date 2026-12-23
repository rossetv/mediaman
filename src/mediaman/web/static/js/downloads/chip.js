/* The header's download chip, always there: how many titles are arriving, how long until they are
 * here, with a ring that fills as they come; and a mark where downloads are out of order. It tells
 * of the very rows the Downloads panel (panel.js) lists, from the same answer. A press opens the
 * panel, as every link to /?dl=1 does. It also says when one of this person's own becomes ready.
 *
 * Needs core/dom.js, downloading.js, ui-feedback.js, and say.js and panel.js beside it.
 */
(function () {
  'use strict';

  var chip = document.querySelector('.dl-chip');
  var button = document.querySelector('.profile-btn');
  if (!chip || !button) return;

  var D = window.MM.downloads;
  var panel = D.panel;
  var el = window.MM.dom.el;
  var admin = chip.hasAttribute('data-admin');
  var pane = document.getElementById('you');

  // Only what this person asked for.
  function ownOf(state) {
    return (state.items || []).filter(function (item) { return item.mine === true; });
  }

  function playable(item) { return item.state === 'ready' && item.playable !== false; }

  function open(from) { panel.open(chip, admin, from); }

  /* ── The chip ── */

  var ring = chip.querySelector('.dl-chip__fill');
  var say = chip.querySelector('.dl-chip__say');
  var words = say.firstElementChild;
  var was = '';

  function minutesOf(row) { return typeof row.minutes === 'number' ? row.minutes : Infinity; }

  function draw(state) {
    var c = state.chip || {};
    // Not set up yet is nothing out of order.
    var stopped = !state.lost && D.notes(c.outage || '', c.stops || [], admin).some(function (note) { return note.tone === 'bad'; });
    var rows = state.lost ? [] : state.arriving || [];
    var there = rows.length > 0 && rows.every(function (row) { return row.state === 'almost_ready'; });
    var next = rows.reduce(function (least, row) { return Math.min(least, minutesOf(row)); }, Infinity);
    var time = there ? 'Nearly there' : next < Infinity ? D.time(next) : '';
    var word = [rows.length > 1 ? String(rows.length) : '', time].filter(Boolean).join(' · ');
    chip.setAttribute('aria-label', ['Downloads',
      (stopped || state.lost) && 'not available',
      rows.length && rows.length + ' arriving',
      time && (there ? 'nearly there' : (rows.length > 1 ? 'the next one in ' : 'here in ') + time)
    ].filter(Boolean).join(', '));
    chip.classList.toggle('is-going', rows.length > 0);
    var share = rows.reduce(function (sum, row) { return sum + row.percent; }, 0) / (rows.length || 1);
    ring.style.setProperty('--dl-p', String(Math.round(share)));
    chip.toggleAttribute('data-stopped', stopped);
    if (word === was) return;
    var turned = !!was && !!word && /(min|h)$/.test(was) !== /(min|h)$/.test(word);
    was = word;
    if (word) words.textContent = word;
    // Sized to its words, so the bar beside it eases aside; where the words are not shown there is no width to take.
    say.style.width = !word ? '0' : words.offsetWidth ? words.offsetWidth + 'px' : 'auto';
    chip.classList.toggle('has-say', !!word);
    if (turned && words.animate && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      words.animate({ opacity: [0, 1], transform: ['translateY(4px)', 'none'] }, { duration: 200, easing: 'ease-out' });
    }
  }

  /* ── One just ready ── */

  var before = null; // key -> whether it was ready to play, as the last answer had it

  // Only an address of this site: what the answer says is opened as a link.
  function safeHref(href) {
    return typeof href === 'string' && /^\/(?![\/\\])[^\t\n\r]*$/.test(href) ? href : '/?dl=1';
  }

  var DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

  /* When they asked, by the day: "today", "yesterday", "on Tuesday" within the week, else
     "on 3 November"; "" when not known. */
  function askedOn(iso) {
    var at = new Date(typeof iso === 'string' ? iso : NaN);
    if (isNaN(at.getTime())) return '';
    var now = new Date(Date.now());
    var day = function (d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime(); };
    var ago = Math.round((day(now) - day(at)) / 86400000);
    if (ago <= 0) return 'today';
    if (ago === 1) return 'yesterday';
    if (ago < 7) return 'on ' + DAYS[at.getDay()];
    return 'on ' + at.getDate() + ' ' + MONTHS[at.getMonth()];
  }

  /* The link the panel's Play has for this title, or null: the server tells it of one's own, by
     the title's key, which a strip item's tmdb_ref holds after "tmdb-". */
  function playOf(state, item) {
    var key = String(item.tmdb_ref || '').replace(/^tmdb-/, '');
    var mine = (state.own || []).filter(function (o) { return o.key === key; })[0];
    return mine && mine.play && safeHref(mine.play) === mine.play ? mine.play : null;
  }

  /* The ready toast as the bar shows it: the title's poster, when they asked for it, and a way to
     close it besides its button. */
  function dressToast(node, item, plays) {
    var feedback = window.UIFeedback;
    var said = node && node.querySelector && node.querySelector('.ui-toast__msg');
    if (!said) return;
    node.classList.add('ui-toast--ready');
    var play = plays && node.querySelector('.ui-toast__action');
    if (play) play.insertBefore(window.MM.dom.icon('i-play'), play.firstChild);
    if (item.poster_url && safeHref(item.poster_url) === item.poster_url) {
      var img = el('img', 'ui-toast__poster');
      img.alt = '';
      img.src = item.poster_url;
      node.insertBefore(img, node.firstChild);
    }
    var when = askedOn(item.asked_at);
    if (when) said.appendChild(el('span', 'ui-toast__sub', 'You asked for it ' + when));
    var shut = node.appendChild(el('button', 'ui-toast__close'));
    shut.type = 'button';
    shut.setAttribute('aria-label', 'Close');
    shut.appendChild(window.MM.dom.icon('i-xmark'));
    shut.addEventListener('click', function () { if (feedback.dismiss) feedback.dismiss(node); });
  }

  /* One of this person's own that this tab saw on its way and that is now ready: a toast offers
     to play it, or where there is nothing to play yet, to open its page. */
  function noticeReady(state) {
    if (state.lost) return;
    var own = ownOf(state);
    var now = {};
    own.forEach(function (item) { now[item.key] = playable(item); });
    var done = before ? own.filter(function (item) { return now[item.key] && before[item.key] === false; }) : [];
    before = now;
    var item = done[0];
    var feedback = window.UIFeedback;
    if (!item || !feedback) return;
    var play = playOf(state, item);
    dressToast(feedback.toast(item.title + ' is ready', {
      variant: 'success',
      action: { label: play ? 'Play' : 'Open title', onClick: function () { window.location.assign(play || safeHref(item.href)); } }
    }), item, !!play);
  }

  /* ── The ways in ── */

  chip.addEventListener('click', function () {
    if (panel.isOpen()) panel.close(true);
    else open(chip);
  });

  // Every way to Downloads, <a href="/?dl=1" data-dl-open>, opens the panel over the page.
  document.addEventListener('click', function (e) {
    var link = e.target && e.target.closest ? e.target.closest('[data-dl-open]') : null;
    if (!link || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    panel.close(false);
    // Opened under the Profile pane it would show nothing: the pane goes first, then the panel.
    // Kept open over unsaved changes, it opens no panel when it shuts later.
    if (pane && window.MM.you && pane.classList.contains('is-open')) {
      var later = function () {
        document.removeEventListener('mm:you-hidden', later);
        open(link);
      };
      document.addEventListener('mm:you-hidden', later);
      window.MM.you.close().then(function (goes) {
        if (!goes) document.removeEventListener('mm:you-hidden', later);
      });
      return;
    }
    open(link);
  });

  // Back brings the page as it was left; the first showing may be one that opened it.
  window.addEventListener('pageshow', function (e) { if (e.persisted) panel.close(false); });

  if (window.MM.downloading) {
    window.MM.downloading.subscribe(function (state) {
      noticeReady(state);
      draw(state);
    });
  }

  // The old address of Downloads, /?dl=1, and its own, /downloads, open the panel, and leave the address as the page's own.
  var onPath = window.location.pathname === '/downloads';
  if (onPath || /[?&]dl=1(&|$)/.test(window.location.search || '')) {
    // Profile, History and Settings open over Watch as its scripts run, after this one: the panel
    // waits for them, so as to stand over them.
    var sheet = pane && (/^\/(account|history|settings)$/.test(window.location.pathname) || /[?&]you=/.test(window.location.search || ''));
    if (window.history && window.history.replaceState) {
      var rest = (window.location.search || '').slice(1).split('&').filter(function (p) { return p && p !== 'dl=1'; }).join('&');
      window.history.replaceState(window.history.state, '', (onPath ? '/' : window.location.pathname) + (rest ? '?' + rest : '') + (window.location.hash || ''));
    }
    if (sheet) document.addEventListener('DOMContentLoaded', function () { open(null); });
    else open(null);
  }
})();
