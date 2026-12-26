/* The Downloads panel: the app's pane (_you.css), at the side or as a sheet on a phone. It asks
 * for nothing itself: it draws what downloading.js last heard, as the header does, so that both
 * always say the same. While it is open the order of its titles stays, and one that finishes says
 * Ready until it is shut. Open, it stands on a history entry of its own at the page's address, so
 * that the browser's Back shuts it and stays on the page; the copies of a title stand on another.
 * On MM.downloads.panel:
 *
 *   open(chip, admin, from)
 *                        *chip* gets aria-expanded; shut by the keyboard, the focus goes back to
 *                        *from* (the link that was pressed) while that shows, else to the chip,
 *                        else to where it was.
 *   close(returnFocus)
 *   isOpen()
 *   returnTo(fn)         told once as the panel has gone, for what it was opened over
 *
 * Needs core/reach.js and dom.js, downloading.js, modal-a11y.js, nav.js for the drag, and say.js,
 * list.js and act.js beside it; with copies.js a title's copies open in it.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};
  var el = window.MM.dom.el;

  var root = null;
  var parts = {};
  var chip = null;
  var opener = null;
  var before = null; // what had the keyboard as it opened
  var solid = false; // the bar was solid as it opened, under a sheet
  var drops = []; // what lets go of a drag of the sheet under way
  var unhold = null;
  var admin = false;
  var state = null; // what downloading.js last told
  var asOf = 0; // when mediaman last answered
  // Of this opening:
  var order = []; // every row's key seen: none changes places, and one that comes back takes its own
  var seen = {}; // by key, each row as it was last shown
  var done = {}; // by key, those that finished
  var chosen = {}; // by key, those a copy was just chosen of, until the next answer
  var errors = {}; // by key, why a press failed
  var pressed = {}; // by key, those being looked for since a press: the row as it stood, and whether that is answered
  var openKey = null; // the open title; null until one is pressed
  var season = {}; // by key, the season shown of several
  var all = false; // those waiting their turn are unfolded
  var quietOpen = false;
  var copying = ''; // the key whose copies are shown
  var view = null; // what was last drawn

  var phone = window.matchMedia('(max-width: 699.98px)');
  var calm = window.matchMedia('(prefers-reduced-motion: reduce)');

  function isOpen() { return !!root && root.classList.contains('is-open'); }
  // A dialog over the panel holds it inert.
  function covered() { return !!root.inert; }

  // Whether the keyboard can be given to *node*, and be seen there.
  function reachable(node) {
    return !!node && node.isConnected && node.getClientRects().length > 0 &&
      getComputedStyle(node).visibility !== 'hidden' && !node.closest('[inert]');
  }

  function withKey(list, key) { return list.filter(function (one) { return one.key === key; })[0]; }

  /* The list's row of the title *key*, where an item of the strip says it can be watched: the
     answer's rows drop a title once it can. */
  function here(news, key) {
    var listed = (news.items || []).map(function (item) { return item.listed; })
      .filter(function (row) { return row && row.key === key; })[0];
    return listed && listed.state === 'ready' && !listed.arriving ? listed : null;
  }

  /* *row*, which has left the answer's rows because it is here as *listed* has it, as the panel
     goes on showing it. Of several seasons the list's counts are of one alone. */
  function finished(row, listed) {
    var counted = row.kind === 'show' && (row.seasons || []).length < 2;
    return Object.assign({}, row, {
      state: 'ready', percent: 100, left: null, press: '', look: false, copies: false, eps: listed.episodes || [],
      ready: counted ? listed.ready : 0, of: counted ? listed.of : 0, play: listed.play || row.play
    });
  }

  function heard(news) {
    var fresh = !state || news.at !== state.at;
    state = news;
    if (!news.lost) asOf = news.at || Date.now();
    if (fresh) chosen = {};
    // Answered, a press stands while lists say its title is being found; one that cannot be read says nothing.
    if (fresh || news.lost) {
      Object.keys(pressed).forEach(function (key) {
        var row = withKey(news.rows || [], key);
        if (pressed[key].answered && (news.lost || !row || row.state !== 'finding' || row.found)) delete pressed[key];
      });
    }
    if (!isOpen()) return;
    (news.rows || []).forEach(function (row) {
      delete done[row.key];
      // The header keeps quiet while the panel is open: what has landed is said here.
      if (seen[row.key] && row.ready > seen[row.key].ready) parts.live.textContent = row.title + ': ' + D.ready(row);
    });
    Object.keys(seen).forEach(function (key) {
      var listed = !withKey(news.rows || [], key) && here(news, key);
      if (!listed) return;
      done[key] = finished(seen[key], listed);
      parts.live.textContent = seen[key].title + ' is ready';
      delete seen[key];
    });
    draw();
  }

  /* The rows in their places: those that were there first, then the new ones. */
  function placed() {
    var rows = ((state && state.rows) || []).map(function (row) {
      if (chosen[row.key]) return Object.assign({}, row, { state: 'finding', percent: 0, left: null, hand: true });
      // A pressed look starts the title's searches over, so while it runs the list calls it one being found.
      return row.state === 'finding' && !row.found && pressed[row.key] ? pressed[row.key].row : row;
    });
    Object.keys(done).forEach(function (key) { if (!withKey(rows, key)) rows.push(done[key]); });
    rows.forEach(function (row) { if (order.indexOf(row.key) < 0) order.push(row.key); });
    return order.map(function (key) { return withKey(rows, key); }).filter(Boolean);
  }

  /* What stands over the list: what stops all of it, as this person is told. */
  function notesOf(outage, stops, over) {
    if (over.quota && !outage && /^used_up/.test(stops[0])) {
      var again = 'Looking starts again ' + window.MM.downloads.when(over.quota) + '.';
      var comes = 'What is on its way still comes.';
      return [{ icon: 'i-clock-regular', title: admin ? 'Today’s searches are used up' : again, line: admin ? again + ' ' + comes : comes }];
    }
    if (admin && stops.length === 1 && stops[0] === 'nzbget_full') {
      return [{ title: 'The disk is full', line: 'Nothing is lost. Downloads carry on once there is room.', space: !!document.getElementById('space') }];
    }
    return D.notes(outage, stops, admin, asOf);
  }

  function viewOf() {
    var chipSays = (state && state.chip) || {};
    var lost = window.MM.reach.lost();
    // Lost while mediaman answers: it answers, but not this.
    var outage = state && state.signedOut ? 'signedout' : lost ? 'unreached' : state && state.lost ? 'unavailable' : chipSays.outage || '';
    var stops = chipSays.stops || [];
    // Where mediaman only answers wrongly, the rows keep their last words, as the header does.
    var over = D.over({ outage: state && state.lost ? 'unreached' : outage, stops: stops });
    var signedOut = outage === 'signedout';
    var rows = signedOut ? [] : placed();
    var looked = function (row) { return row.state === 'looking' || row.state === 'later'; };
    var notes = signedOut ? [] : notesOf(outage, stops, over);
    var setup = (state && state.setup) || '';
    if (setup && !notes.length && rows.some(looked)) notes = [{ title: 'Not looking yet', line: setup }];
    var quiet = admin && !signedOut ? (state && state.quiet) || [] : [];
    var moving = quiet.length || rows.some(function (row) { return row.state === 'downloading'; });
    // The only one is open from the start, and stays so as more come.
    if (openKey === null && rows.length === 1) openKey = rows[0].key;
    return {
      come: rows.filter(function (row) { return !looked(row); }),
      look: rows.filter(looked),
      quiet: quiet,
      admin: admin,
      over: over,
      notes: notes,
      speed: admin && !over.stopped && moving && state.rate > 0 ? window.MM.dom.rate(state.rate) : '',
      signedOut: signedOut,
      loading: (!state || state.unread) && !outage,
      open: openKey,
      all: all,
      quietOpen: quietOpen,
      season: season,
      busy: pressed,
      errors: errors,
      copies: !!(D.copies && D.copies.open)
    };
  }

  function draw(quiet) {
    if (!isOpen()) return;
    view = viewOf();
    view.come.concat(view.look).forEach(function (row) { if (row.state !== 'ready') seen[row.key] = row; });
    // A title that went had the keyboard.
    if (!D.draw(parts.main, view, quiet)) parts.title.focus({ preventScroll: true });
  }

  function rowShown(key) { return view && withKey(view.come.concat(view.look), key); }

  var host = {
    failed: function (key, why, title) {
      errors[key] = why;
      // The reason is said in the title's tray: with none open, as after a Stop, it opens.
      if (!openKey) openKey = key;
      // With the panel shut, or another title open, the row cannot say it.
      if (!isOpen()) window.UIFeedback.error(why);
      else if (openKey !== key) window.UIFeedback.error(title + ': ' + why);
      draw();
    },
    // Too late to stop, it is watched for again: an answer will say it is here.
    finished: function (row) { seen[row.key] = row; draw(); },
    busy: function (key, on) {
      if (on) pressed[key] = { row: rowShown(key) };
      else delete pressed[key];
      draw();
    },
    looked: function (key) { if (pressed[key]) pressed[key].answered = true; },
    returned: function (key) { openKey = key; draw(); },
    /* Undo goes with its message, and the keyboard would be left on nothing. */
    refocus: function () {
      var at = document.activeElement;
      if (at !== document.body && !at.closest('#ui-toast-host')) return;
      if (isOpen()) parts.title.focus({ preventScroll: true });
      else if (reachable(chip)) chip.focus({ preventScroll: true });
    }
  };

  /* ── The copies of a title ── */

  function step(copies) {
    parts.main.classList.toggle('is-on', !copies);
    parts.copies.classList.toggle('is-on', copies);
    parts.main.inert = copies;
    parts.copies.inert = !copies;
    parts.main.style.setProperty('--dir', copies ? '-1' : '1');
    parts.back.classList.toggle('is-off', !copies);
    parts.back.inert = !copies;
    // Unseen, the way back would still take its words' room from the title.
    parts.backWords.textContent = copies ? 'Downloads' : '';
    parts.title.textContent = copies ? 'Copies' : 'Downloads';
  }

  function openCopies(key) {
    var row = rowShown(key);
    if (!row || !D.copies) return;
    var missing = (row.eps || []).filter(function (e) { return e.state === 'missing'; });
    copying = key;
    openKey = key;
    step(true);
    window.history.pushState(Object.assign({}, window.history.state, { mmDl: true, mmDlCopies: true }), '');
    D.copies.open(Object.assign({}, row, { episode: missing.length === 1 ? missing[0].n : undefined }), {
      box: parts.copies,
      back: leaveCopies,
      wide: function (on) { root.classList.toggle('is-wide', on); },
      // Chosen, it is on its way, and first.
      chosen: function () {
        chosen[key] = true;
        delete pressed[key];
        order = [key].concat(order.filter(function (k) { return k !== key; }));
        window.MM.downloading.now();
        draw();
      }
    });
  }

  function mainAgain() {
    var key = copying;
    copying = '';
    D.copies.close();
    root.classList.remove('is-wide');
    step(false);
    var from = parts.main.querySelectorAll('[data-act="copies"]');
    var button = Array.prototype.filter.call(from, function (b) { return b.closest('[data-row]').getAttribute('data-row') === key; })[0];
    // A title that offers its copies no longer: its poster it is.
    if (!button) {
      button = Array.prototype.filter.call(parts.main.querySelectorAll('[data-act="row"]'), function (b) {
        return b.closest('[data-row]').getAttribute('data-row') === key;
      })[0];
    }
    (button || parts.title).focus({ preventScroll: true });
  }

  function onCopiesEntry() { var s = window.history.state; return !!(s && s.mmDlCopies); }

  function leaveCopies() {
    if (!copying) return;
    if (onCopiesEntry()) window.history.back();
    else mainAgain();
  }

  /* Watch has its search on the page; elsewhere Watch is where it is. */
  function search() {
    var input = document.querySelector('.watch-search__input');
    onward = true;
    close(false, !input);
    if (input) input.focus();
    else window.location[onEntry() ? 'replace' : 'assign']('/');
  }

  function onClick(e) {
    var target = e.target;
    if (target.closest('.you__close') || target.closest('.you__veil')) { close(true); return; }
    if (target.closest('.you__back')) { leaveCopies(); return; }
    var away = target.closest('a, [data-space-open]');
    if (away) {
      // Followed, the page goes on without the panel; in another tab it stays.
      if (!e.button && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
        // The panel's history entry is left before the link is followed: under the page it leads
        // to, it would stand in the way of Forward. To where the page already is, nothing follows.
        var here = away.href === window.location.href;
        var entered = onEntry();
        if (here || entered) {
          e.preventDefault();
          e.stopPropagation();
        }
        close(false);
        if (entered && !here) waiting = away;
      }
      return;
    }
    var button = target.closest('[data-act]');
    if (!button || button.getAttribute('aria-disabled') === 'true') return;
    var act = button.getAttribute('data-act');
    var of = button.closest('[data-row]');
    var key = of && of.getAttribute('data-row');
    var row = key && rowShown(key);
    if (act === 'search') search();
    else if (act === 'reach') {
      // The read that waits for mediaman is made as soon as this finds it.
      if (window.MM.reach.lost()) window.MM.reach.ask(draw);
      else window.MM.downloading.now();
    } else if (act === 'row') {
      openKey = view.open === key ? '' : key;
      draw();
    } else if (act === 'season') {
      season[key] = Number(button.getAttribute('data-season'));
      draw();
    } else if (act === 'all') {
      all = true;
      draw();
    } else if (act === 'quiet') {
      quietOpen = !quietOpen;
      draw();
    } else if (act === 'quietstop') {
      var one = withKey(view.quiet, button.getAttribute('data-title-key'));
      if (one) D.stopCopy(one);
    } else if (row && act === 'copies') {
      delete errors[key];
      openCopies(key);
    } else if (row && (act === 'stop' || act === 'look')) {
      delete errors[key];
      if (act === 'look') D.look(row, host, ((state && state.chip) || {}).stops);
      else {
        // Gone by a press, it is not one that finished.
        delete seen[key];
        delete pressed[key];
        openKey = '';
        D.stop(row, host);
      }
    }
  }

  function build() {
    var icon = window.MM.dom.icon;
    var shut = el('button', 'you__close', icon('i-xmark'), { type: 'button', 'aria-label': 'Close' });
    parts.backWords = el('span', 'you__back-label');
    parts.back = el('button', 'you__back is-off', [icon('i-chevron-left'), parts.backWords], { type: 'button' });
    parts.back.inert = true;
    parts.title = el('h2', 'you__title', 'Downloads', { id: 'dlp-title', tabindex: '-1' });
    parts.grab = el('div', 'you__grab', null, { 'aria-hidden': 'true' });
    parts.main = el('div', 'you-view is-on dl-main');
    parts.copies = el('div', 'you-view dlp__copies', null, { 'data-wide': '' });
    parts.copies.inert = true;
    parts.live = el('p', 'sr-only dlp__said', null, { role: 'status' });
    parts.bar = el('header', 'you__bar', [parts.back, parts.title, shut]);
    // A press of its buttons is no drag: the drag would take the click with it.
    [parts.back, shut].forEach(function (b) { b.addEventListener('pointerdown', function (e) { e.stopPropagation(); }); });
    parts.panel = el('section', 'you__panel', [
      parts.grab, parts.bar, el('div', 'you__views', [parts.main, parts.copies]), parts.live
    ], { role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'dlp-title' });
    root = el('div', 'you dlp', [el('div', 'you__veil'), parts.panel], { id: 'dlp' });
    root.inert = true;
    root.hidden = true;
    document.body.appendChild(root);
    // Pulled down by its handle or its bar, the sheet shuts, as the Profile sheet does (nav.js).
    if (window.MM.dragShut) {
      drops = [parts.grab, parts.bar].map(function (handle) {
        return window.MM.dragShut(handle, parts.panel, isOpen, function () { close(true); });
      });
    }
    root.addEventListener('click', onClick);
  }

  var held = false;

  /* ── Back ── */

  var stoodAt = ''; // the address under the panel's history entry, until that entry has been left
  var going = false; // on the way back off it
  var late = null;
  var waiting = null; // what was pressed meanwhile
  var back = null; // what the panel was opened over, to be told once it has gone
  var onward = false; // it was left for the page's search
  var parsed = document.readyState === 'complete';
  document.addEventListener('DOMContentLoaded', function () { parsed = true; });

  function onEntry() { var s = window.history.state; return !!(s && s.mmDl); }

  function enter() {
    if (onEntry()) return;
    window.history.pushState(Object.assign({}, window.history.state, { mmDl: true }), '');
    stoodAt = window.location.href;
  }

  function leave() {
    if (going) return;
    going = true;
    stoodAt = window.location.href;
    late = window.setTimeout(gone, 1000); // a browser that never answers must not keep the presses
    if (onCopiesEntry()) window.history.go(-2);
    else window.history.back();
  }

  /* *fn* runs once, when the panel has gone from the history as well, with whether it led on to
     the page's search: for what it was opened over. */
  function returnTo(fn) { back = fn; }

  function gone() {
    going = false;
    window.clearTimeout(late);
    var press = waiting;
    waiting = null;
    if (press) press.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    if (isOpen() || onEntry() || !back) return;
    var fn = back;
    back = null;
    fn(onward);
  }

  // Ahead of the page's own listeners: under the panel nothing changed, and they hear nothing.
  window.addEventListener('popstate', function (e) {
    // Back from a title's copies to the list.
    if (isOpen() && onEntry() && !going) {
      if (copying && !onCopiesEntry()) mainAgain();
      e.stopImmediatePropagation();
      return;
    }
    // An entry of the panel's with the panel shut, as after Forward: it is passed over.
    if (onEntry()) {
      gone();
      if (!isOpen()) leave();
      return;
    }
    if (window.location.href === stoodAt) e.stopImmediatePropagation();
    stoodAt = '';
    if (!going) close(true);
    else if (isOpen()) enter(); // opened again before the browser had gone back
    gone();
  }, true);

  // A press that comes before the browser has gone back waits for it: the page it opened would
  // be the one gone back from.
  window.addEventListener('click', function (e) {
    if (!going) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    waiting = e.target.closest('a, button, input, label, summary') || e.target;
  }, true);

  // Loaded again on the panel's entry, which the panel is no longer on.
  window.addEventListener('pageshow', function () { if (!isOpen() && onEntry()) leave(); });

  function open(fromChip, asAdmin, from) {
    if (!root) build();
    if (isOpen()) return;
    onward = false;
    chip = fromChip || null;
    opener = from || null;
    before = document.activeElement;
    if (asAdmin !== undefined) admin = !!asAdmin;
    order = [];
    seen = {};
    done = {};
    errors = {};
    openKey = null;
    season = {};
    all = false;
    quietOpen = false;
    root.inert = false;
    root.hidden = false;
    // Dragged shut, it was left far below: put back unseen, so that every opening rises alike.
    parts.panel.style.transition = 'none';
    parts.panel.style.transform = '';
    void parts.panel.offsetWidth;
    parts.panel.style.transition = '';
    root.classList.add('is-open');
    window.MM.dom.placed(root);
    if (window.MM.downloading) window.MM.downloading.panel(true);
    draw(true);
    // From the top each time: it keeps its place only while it is read again.
    parts.main.scrollTop = 0;
    if (chip) chip.setAttribute('aria-expanded', 'true');
    var page = document.documentElement;
    page.classList.add('has-dlp');
    solid = page.classList.contains('has-nav-sheet');
    window.MM.inertPage.hold(root);
    unhold = window.MM.dom.holdPage();
    if (phone.matches) {
      held = true;
      page.classList.add('has-nav-sheet');
    }
    parts.title.focus({ preventScroll: true });
    // Shown with the page, its own address is not yet settled.
    if (parsed) enter();
    else document.addEventListener('DOMContentLoaded', function () { if (isOpen()) enter(); });
  }

  function close(returnFocus) {
    if (!isOpen()) return;
    drops.forEach(function (letGo) { letGo(); });
    if (copying) mainAgain();
    root.classList.remove('is-open');
    root.inert = true;
    // With motion reduced nothing plays out: its veil would only fade over the page.
    if (calm.matches) root.hidden = true;
    else window.setTimeout(function () { if (!isOpen()) root.hidden = true; }, 300);
    if (window.MM.downloading) window.MM.downloading.panel(false);
    window.MM.inertPage.release(root);
    unhold();
    var page = document.documentElement;
    page.classList.remove('has-dlp');
    if (held) {
      held = false;
      if (!solid) page.classList.remove('has-nav-sheet');
    }
    if (chip) chip.setAttribute('aria-expanded', 'false');
    var back = returnFocus && [opener, chip, before].filter(reachable)[0];
    if (back) back.focus({ preventScroll: true });
    if (onEntry()) leave();
  }

  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || e.defaultPrevented || !isOpen() || covered()) return;
    e.preventDefault();
    e.stopPropagation();
    if (copying) leaveCopies();
    else close(true);
  }, true);
  /* Tab goes round the panel and on to a message's buttons, its Undo among them, which stand
     outside it. With no message up, modal-a11y.js goes round the panel alone. */
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Tab' || e.defaultPrevented || !isOpen() || covered()) return;
    var said = document.querySelectorAll('#ui-toast-host .ui-toast:not(.is-leaving) button');
    if (!said.length) return;
    var stops = Array.prototype.filter.call(root.querySelectorAll('a[href], button:not([disabled]), select, input, [tabindex="0"]'), reachable)
      .concat(Array.prototype.slice.call(said));
    var at = stops.indexOf(document.activeElement);
    if (e.shiftKey) at = at <= 0 ? stops.length - 1 : at - 1;
    else at = (at + 1) % stops.length;
    e.preventDefault();
    stops[at].focus();
  }, true);
  // Turned, the sheet becomes a pane at the side.
  phone.addEventListener('change', function () { if (isOpen()) close(root.contains(document.activeElement)); });

  D.panel = { open: open, close: close, isOpen: isOpen, returnTo: returnTo };
  if (window.MM.downloading) window.MM.downloading.subscribe(heard);
  window.MM.reach.watch(function () { draw(); });
})();
