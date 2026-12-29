/* What the Downloads page of the panel shows of what is waited for: it asks for nothing itself,
 * it draws what downloading.js last heard, as the header does, so that both always say the same.
 * While it is on show the order of its titles stays, and one that finishes says Ready until the
 * panel is closed. On MM.downloads.panel:
 *
 *   show(box, opts)   draws into *box* from now on. opts: {admin, copies, off, room(row), drawn(), title}:
 *                     *off* where the pane says itself that downloads are switched off,
 *                     *copies* where other copies can be asked for, *room* gives what stands
 *                     with a title waiting for room, *drawn* is told after each drawing, *title* is
 *                     the key an address names, to stand open
 *   hide(closed)      it is no longer on show; *closed*, the next show starts afresh
 *   isOpen()
 *   keep(), put(v)    the open title and what is unfolded, for coming back
 *   row(key)          the row as it was last drawn
 *   loaded()          whether what is waited for is known yet
 *   chosen(key)       another copy was just chosen of it
 *   redraw()
 *   returnTo(fn)      told once as the panel closes, for what it was opened over
 *
 * Needs core/reach.js and dom.js, downloading.js, and say.js, list.js and act.js beside it.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  var D = window.MM.downloads = window.MM.downloads || {};
  var el = window.MM.dom.el;

  var box = null;
  var live = null; // says aloud what has landed
  var opts = {};
  var shown = false;
  var state = null; // what downloading.js last told
  var asOf = 0; // when mediaman last answered
  var back = null; // what the panel was opened over
  // Of this opening:
  var order, seen, done, chosen, errors, pressed, openKey, season, all, quietOpen;
  var view = null; // what was last drawn

  function fresh() {
    order = []; // every row's key seen: none changes places, and one that comes back takes its own
    seen = {}; // by key, each row as it was last shown
    done = {}; // by key, those that finished
    chosen = {}; // by key, those a copy was just chosen of, until the next answer
    errors = {}; // by key, why a press failed
    pressed = {}; // by key, those being looked for since a press: the row as it stood, and whether that is answered
    openKey = null; // the open title; null until one is pressed
    season = {}; // by key, the season shown of several
    all = false; // those waiting their turn are unfolded
    quietOpen = false;
    view = null;
  }
  fresh();

  function withKey(list, key) { return list.filter(function (one) { return one.key === key; })[0]; }

  /* The list's row of the title *key*, where an item of the strip says it can be watched: the
     answer's rows drop a title once it can. */
  function here(news, key) {
    var listed = (news.items || []).map(function (item) { return item.listed; })
      .filter(function (row) { return row && row.key === key; })[0];
    return listed && listed.state === 'ready' && !listed.arriving ? listed : null;
  }

  /* *row*, which has left the answer's rows because it is here as *listed* has it, as the page
     goes on showing it. Of several seasons the list's counts are of one alone. */
  function finished(row, listed) {
    var counted = row.kind === 'show' && (row.seasons || []).length < 2;
    return Object.assign({}, row, {
      state: 'ready', percent: 100, left: null, press: '', look: false, copies: false, eps: listed.episodes || [],
      ready: counted ? listed.ready : 0, of: counted ? listed.of : 0, play: listed.play || row.play
    });
  }

  function said(words) { if (live) live.textContent = words; }

  function heard(news) {
    var newer = !state || news.at !== state.at;
    state = news;
    if (!news.lost) asOf = news.at || Date.now();
    if (newer) chosen = {};
    // Answered, a press stands while lists say its title is being found; one that cannot be read says nothing.
    if (newer || news.lost) {
      Object.keys(pressed).forEach(function (key) {
        var row = withKey(news.rows || [], key);
        if (pressed[key].answered && (news.lost || !row || row.state !== 'finding' || row.found)) delete pressed[key];
      });
    }
    if (!shown) return;
    (news.rows || []).forEach(function (row) {
      delete done[row.key];
      // The header keeps quiet while the page is on show: what has landed is said here.
      if (seen[row.key] && row.ready > seen[row.key].ready) said(row.title + ': ' + D.ready(row));
    });
    Object.keys(seen).forEach(function (key) {
      var listed = !withKey(news.rows || [], key) && here(news, key);
      if (!listed) return;
      done[key] = finished(seen[key], listed);
      said(seen[key].title + ' is ready');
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

  var NZBGET = /^(no_nzbget$|nzbget_(?!full$))/;

  /* What stands over the row: what stops all of it, as this person is told. */
  function notesOf(outage, stops, over) {
    // The line over the whole panel says it already (panel/offline.js).
    if (outage === 'unreached' && window.MM.parts) return [];
    if (over.quota && !outage && /^used_up/.test(stops[0])) {
      var again = 'Looking starts again ' + D.when(over.quota) + '.';
      var comes = 'What is on its way still comes.';
      return [{ icon: 'i-clock-regular', title: opts.admin ? 'Today’s searches are used up' : again, line: opts.admin ? again + ' ' + comes : comes }];
    }
    if (opts.admin && stops.length === 1 && stops[0] === 'nzbget_full') {
      return [{ title: 'The disk is full', line: 'Nothing is lost. Downloads carry on once there is room.', go: { place: 'storage', text: 'Open Disk space' } }];
    }
    if (opts.admin && outage !== 'signedout' && stops.some(function (code) { return NZBGET.test(code); })) {
      var paused = stops.indexOf('nzbget_paused') >= 0;
      return [{
        title: paused ? 'NZBGet is paused' : 'NZBGet isn’t answering',
        line: 'Nothing can download until it ' + (paused ? 'goes on.' : 'does.'),
        go: { place: 'downloads/nzbget', text: 'Open NZBGet' }
      }];
    }
    return D.notes(outage, stops, opts.admin, asOf);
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
    var notes = signedOut || opts.off ? [] : notesOf(outage, stops, over);
    var setup = (state && state.setup) || '';
    if (setup && !notes.length && rows.some(looked)) notes = [{ title: 'Not looking yet', line: setup }];
    var quiet = opts.admin && !signedOut ? (state && state.quiet) || [] : [];
    var moving = quiet.length || rows.some(function (row) { return row.state === 'downloading'; });
    // The first is open from the start, and stays so as more come; closed, it stays closed.
    if (openKey === null && rows.length) openKey = D.sorted(rows, { admin: opts.admin, over: over })[0].key;
    return {
      rows: rows,
      quiet: quiet,
      admin: opts.admin,
      over: over,
      notes: notes,
      off: opts.off,
      speed: opts.admin && !over.stopped && moving && state.rate > 0 ? window.MM.dom.rate(state.rate) : '',
      signedOut: signedOut,
      loading: (!state || state.unread) && !outage,
      open: openKey,
      all: all,
      quietOpen: quietOpen,
      season: season,
      busy: pressed,
      errors: errors,
      copies: !!(opts.copies && D.copies),
      room: opts.room
    };
  }

  function home() {
    var title = document.getElementById('you-title');
    if (title) title.focus({ preventScroll: true });
  }

  function draw(quiet) {
    if (!shown) return;
    view = viewOf();
    view.rows.forEach(function (row) { if (row.state !== 'ready') seen[row.key] = row; });
    // A title that went had the keyboard.
    if (!D.draw(box, view, quiet)) home();
    if (opts.drawn) opts.drawn();
  }

  function rowShown(key) { return view && withKey(view.rows, key); }

  var host = {
    failed: function (key, why, title) {
      errors[key] = why;
      // The reason is said in the title's tray: with none open, as after a Stop, it opens.
      if (!openKey) openKey = key;
      // Out of sight, or another title open, the row cannot say it.
      if (!shown) window.UIFeedback.error(why);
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
      if (shown) home();
    }
  };

  /* Watch has its search on the page; elsewhere Watch is where it is. */
  function search() {
    var go = function () {
      var input = document.querySelector('.watch-search__input');
      // The pane, once gone, still moves the keyboard: the field takes it after that.
      if (input) window.setTimeout(function () { input.focus(); }, 300);
      else window.location.assign('/');
    };
    if (window.MM.you) window.MM.you.close().then(function (closed) { if (closed) go(); });
    else go();
  }

  function onClick(e) {
    var button = e.target.closest('[data-act]');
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
    } else if (act === 'copies') {
      // The shell takes the step (data-you-go).
      delete errors[key];
    } else if (row && (act === 'stop' || act === 'look' || act === 'another')) {
      delete errors[key];
      if (act === 'look') D.look(row, host, ((state && state.chip) || {}).stops);
      else if (act === 'another') D.another(row, host);
      else {
        // Gone by a press, it is not one that finished.
        delete seen[key];
        delete pressed[key];
        openKey = '';
        D.stop(row, host);
      }
    }
  }

  function show(into, options) {
    opts = options || {};
    if (opts.title) openKey = opts.title;
    if (into !== box) {
      box = into;
      box.addEventListener('click', onClick);
      live = box.parentNode.appendChild(el('p', 'sr-only dl-said', null, { role: 'status' }));
    }
    var was = shown;
    shown = true;
    if (!was && window.MM.downloading) window.MM.downloading.panel(true);
    draw(!was);
  }

  function hide(closed) {
    var was = shown;
    shown = false;
    if (was && window.MM.downloading) window.MM.downloading.panel(false);
    if (!closed) return;
    fresh();
    var fn = back;
    back = null;
    if (fn) fn(false);
  }

  window.MM.reach.watch(function () { draw(); });

  D.panel = {
    show: show,
    hide: hide,
    redraw: function () { draw(); },
    isOpen: function () { return shown; },
    keep: function () { return { open: openKey, season: season, all: all, quiet: quietOpen }; },
    put: function (value) {
      openKey = value.open;
      season = value.season || {};
      all = !!value.all;
      quietOpen = !!value.quiet;
      draw(true);
    },
    row: rowShown,
    loaded: function () { return !!state && !state.unread; },
    chosen: function (key) {
      chosen[key] = true;
      delete pressed[key];
      order = [key].concat(order.filter(function (k) { return k !== key; }));
      openKey = key;
      window.MM.downloading.now();
      draw();
    },
    returnTo: function (fn) { back = fn; }
  };
  if (window.MM.downloading) window.MM.downloading.subscribe(heard);
})();
