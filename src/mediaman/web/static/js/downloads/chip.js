/* The header's download chip, always there. Its ring is the next title to arrive, with how long; a
 * tick says one of this person's own is ready and not yet seen, "!" that an admin is needed or
 * downloads are out of order, in the colour of the list's own note. A press opens the Downloads panel
 * (panel.js), as every link to /?dl=1 does. It also says when one of theirs becomes ready: a
 * message, and a line in the profile menu. What was seen is kept in this browser, by the
 * download's key, while it is still ready.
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
  var shown = null; // the last state drawn

  var name = button.getAttribute('aria-label');
  // Kept for each person, since people share a browser.
  var who = button.querySelector('.profile-btn-name');
  var SEEN_KEY = 'mm:ready-seen:' + (who ? who.textContent.trim() : '');

  // The menu's line of what is ready, there only while some is new: Downloads is not in the menu.
  var readyLine = el('a', 'profile-item', null, { id: 'profile-ready', role: 'menuitem', tabindex: '-1', href: '/?dl=1', 'data-dl-open': '', hidden: '' });
  readyLine.appendChild(window.MM.dom.icon('i-play'));
  var readyWords = readyLine.appendChild(el('span'));
  var menuItems = document.getElementById('profile-menu-items');
  if (menuItems) menuItems.insertBefore(readyLine, menuItems.firstChild);

  var seen = (function () {
    try {
      var kept = JSON.parse(window.localStorage.getItem(SEEN_KEY));
      return Array.isArray(kept) ? kept : [];
    } catch (e) { return []; }
  })();

  function keepSeen(keys) {
    seen = keys;
    try { window.localStorage.setItem(SEEN_KEY, JSON.stringify(keys)); } catch (e) { /* not kept */ }
  }

  // Only what this person asked for: everybody's is in the panel.
  function ownOf(state) {
    return (state.items || []).filter(function (item) { return item.mine === true; });
  }

  function playable(item) { return item.state === 'ready' && item.playable !== false; }

  // The title open now, by the address the Watch page gives it, or its own page's.
  function isOpenNow(item) {
    var address = window.MMWatch && window.MMWatch.address;
    var at = /^#title=([^&]+)/.exec((address ? address.location() : window.location).hash || '');
    var ref = null;
    try { ref = at && decodeURIComponent(at[1]); } catch (e) { /* not a title */ }
    if (ref && (ref === item.ref || ref === item.tmdb_ref)) return true;
    return !!item.href && item.href.indexOf('#') < 0 && item.href === window.location.pathname;
  }

  /* How many of this person's own that are ready have not been seen, among those the answer lists. */
  function unseenOf(state) {
    var ready = ownOf(state).filter(playable);
    var keys = ready.map(function (item) { return item.key; });
    var now = seen.concat(ready.filter(isOpenNow).map(function (item) { return item.key; }));
    // An answer that lists nothing while some are there says nothing of what is no longer ready.
    var listed = !state.lost && Array.isArray(state.items) && (state.items.length > 0 || !state.summary.total);
    if (listed) now = now.filter(function (key) { return keys.indexOf(key) >= 0; });
    now = now.filter(function (key, i) { return now.indexOf(key) === i; });
    if (now.join('\n') !== seen.join('\n')) keepSeen(now);
    return keys.filter(function (key) { return seen.indexOf(key) < 0; }).length;
  }

  function see(keys) {
    var more = (keys || []).filter(function (key) { return seen.indexOf(key) < 0; });
    if (!more.length) return;
    keepSeen(seen.concat(more));
    if (shown) draw(shown);
  }

  /* The panel lists what is ready, so opening it is seeing it. */
  function open(from) {
    panel.open(chip, admin, from);
    if (shown) see(ownOf(shown).filter(playable).map(function (item) { return item.key; }));
  }

  /* ── The chip ── */

  var ring = chip.querySelector('.dl-chip__fill');
  var say = chip.querySelector('.dl-chip__say');
  var words = say.firstElementChild;
  var was = '';

  /* *state*: downloading.js's, whose chip is the strip's {next: {state, percent, minutes, left, soon}, needs}:
   * the title that is all in first, its `left` only where several downloads of a show come, until all are in,
   * or null where none can say; `soon` is when the next one of any title lands. */
  function drawChip(state, fresh) {
    var off = !!(state.lost || state.outage);
    // With nothing moving, the server names one that only waits: that is no arrival to show.
    var first = off || !state.chip ? null : state.chip.next;
    var next = first && (first.state === 'downloading' || first.state === 'almost_ready') ? first : null;
    var c = state.chip || {};
    // The list's own notes, for their colour: the badge and the triangle are one rule.
    var notes = state.lost ? [] : D.notes(c.outage || '', c.stops || [], admin);
    var tones = notes.map(function (note) { return note.tone; });
    var tone = tones.indexOf('bad') !== -1 ? 'bad' : tones.indexOf('care') !== -1 ? 'care' : tones.length ? 'off' : '';
    var titles = c.needs || 0;
    // What stops all downloading needs an admin too.
    var needs = titles + (admin && c.stops && c.stops.length ? 1 : 0);
    var there = !!next && next.state === 'almost_ready';
    var timeOf = function (minutes) { return typeof minutes === 'number' ? D.time(minutes) : ''; };
    var all = !next || there ? '' : timeOf(next.left === undefined ? next.minutes : next.left);
    var soon = there ? 'nearly there' : next && (timeOf(next.soon) || timeOf(next.minutes));
    var time = there ? 'Nearly there' : all;
    var word = off ? '' : fresh ? 'Ready' : time || (needs && (!next || next.left === null) ? 'Needs you' : '');
    var label = ['Downloads',
      off && 'not available',
      fresh && fresh + ' ready to watch',
      soon && 'next one ' + (there ? soon : 'in ' + soon),
      all && all !== soon && 'all of it in ' + all,
      needs && needs + (needs > 1 ? ' need you' : ' needs you')
    ].filter(Boolean).join(', ');
    chip.setAttribute('aria-label', label);
    chip.classList.toggle('is-going', !!next);
    var share = !next ? 0 : there ? 100 : next.percent || 0;
    ring.style.setProperty('--dl-p', String(share));
    // The page's own first drawing has no chip: a badge from it would change colour under the eye.
    var mark = !state.chip && !state.lost ? '' : tone === 'bad' ? 'stopped' : tone === 'care' ? 'off' : tone === 'off' ? (titles ? 'needs' : 'unset')
      : off ? 'off' : needs ? 'needs' : fresh ? 'ready' : '';
    chip.setAttribute('data-mark', mark);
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

  function draw(state) {
    shown = state;
    var fresh = state.lost ? 0 : unseenOf(state);
    button.setAttribute('aria-label', name + (fresh ? ', ' + fresh + ' ready to watch' : ''));
    readyLine.toggleAttribute('hidden', !fresh);
    if (fresh) readyWords.textContent = fresh + ' ready to watch';
    drawChip(state, fresh);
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
  // Read once as the pointer or the keyboard comes to it, so that it opens drawn.
  chip.addEventListener('pointerenter', function () { panel.prefetch(); });
  chip.addEventListener('focus', function () { panel.prefetch(); });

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

  document.addEventListener('mm:ready-shown', function (e) { see(e.detail && e.detail.keys); });
  function looked() { if (shown) draw(shown); }
  window.addEventListener('hashchange', looked);
  window.addEventListener('popstate', looked);
  // A title opened on Watch changes the address with no event of its own.
  document.addEventListener('click', function () { window.setTimeout(looked, 0); });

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
