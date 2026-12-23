/* What is downloading, asked for once per tab for whoever shows it: the
 * Watch page's row and the header's download chip. On MM.downloading:
 *
 *   subscribe(fn)  fn({ summary, items, rows, quiet, setup, rate, chip, own, outage, lost, at })
 *                  now, when something is known, and on every answer; returns
 *                  what ends it. The first one starts the asking. chip, own, rows
 *                  (what is waited for) and quiet (the copies fetched by itself) are the
 *                  answer's, null and [] where it has none; unread where it has no rows at
 *                  all, as what a page is drawn with; at is when it came.
 *   last()         the same, or null.
 *   now()          ask soon: something was just asked for.
 *   panel(open)    while the Downloads panel is open, ask for the episodes too.
 *   hide(key)      take a row (of quiet: "quiet:" and its key) out at once, as it is stopped.
 *   settle(key, went)  the press is answered: where it *went*, the row stays out of
 *                  every answer asked for before that, else it is back.
 *
 *   importing(state, percent)   all of it is in and the import is all that is
 *                  left, which every page says as "Importing", with no time left.
 *
 *   label[state]   what every page calls a download in that state.
 *
 * lost: mediaman itself has stopped answering (core/reach.js), or answers wrongly, and the rest is as it last was;
 * signedOut: because nobody is signed in any more.
 */
(function () {
  'use strict';

  var URL = '/api/downloads/strip';
  var BUSY_MS = 5000;
  var IDLE_MS = 30000;
  var HOLD_MS = 4000; // how long the server gives everybody one answer
  var SOON_MS = 1000;
  var EAGER_MS = 60000; // after now(): what was asked for takes a while to be queued
  var FAIL_MS = 10000;
  var FAIL_MAX_MS = 60000;

  var readers = [];
  var state = null;
  var timer = null;
  var inFlight = null;
  var again = false; // asked for while an answer was on its way
  var failures = 0;
  var eagerUntil = 0;
  var age = 0; // how old the answer was as it came
  var answered = { rows: [], quiet: [] }; // as the answer had them
  var hidden = {}; // by key: from when on an answer may have the row again
  var withEps = false; // whether the panel is open
  var started = false;
  var ended = false;

  function tell() {
    readers.slice().forEach(function (fn) {
      try { fn(state); } catch (err) { console.error(err); }
    });
  }

  function busy() {
    var sum = state.summary;
    // Somebody looking at the panel is told soon of what another device asks for.
    return withEps || sum.active > 0 || Date.now() < eagerUntil ||
      state.items.some(function (item) { return item.state === 'queued'; }) ||
      state.rows.some(function (row) { return row.state !== 'looking' && row.state !== 'later'; }) ||
      state.quiet.length > 0 ||
      // One of the person's own that the titles and their count leave out.
      state.own.some(function (item) { return item.state === 'downloading'; });
  }

  function wait(ms) {
    clearTimeout(timer);
    timer = null;
    if (ended || document.hidden) return;
    timer = setTimeout(MM.api.poll(ask), ms);
  }

  /* *asked*: when the answer was asked for. */
  function take(data, asked) {
    if (!data || !data.summary || !Array.isArray(data.items)) return false;
    age = data.age_ms || 0;
    answered = { rows: data.rows || [], quiet: data.quiet || [] };
    Object.keys(hidden).forEach(function (key) { if (asked > hidden[key]) delete hidden[key]; });
    state = { summary: data.summary, items: data.items, chip: data.chip || null, own: data.own || [], rows: showing('rows', ''), quiet: showing('quiet', 'quiet:'), setup: data.setup || '', unread: !data.rows, rate: data.rate || 0, outage: data.outage || '', soon: data.soon || 0, lost: false, at: Date.now() };
    return true;
  }

  function showing(which, prefix) {
    return answered[which].filter(function (row) { return hidden[prefix + row.key] === undefined; });
  }

  function hide(key) {
    hidden[key] = Infinity;
    redraw();
  }

  function settle(key, went) {
    if (hidden[key] !== undefined) {
      if (went) hidden[key] = Date.now();
      else delete hidden[key];
    }
    redraw();
    now();
  }

  function redraw() {
    if (!state) return;
    state = Object.assign({}, state, { rows: showing('rows', ''), quiet: showing('quiet', 'quiet:') });
    tell();
  }

  function panel(open) {
    if (withEps === open) return;
    withEps = open;
    if (!open) return;
    if (inFlight) again = true;
    else if (started) wait(0);
  }

  /* An older answer misses what has started since it was made. */
  function idle() {
    if (age <= SOON_MS || state.outage) return IDLE_MS;
    return age < HOLD_MS ? Math.max(SOON_MS, HOLD_MS - age) : BUSY_MS;
  }

  function lose(how) {
    // Before any answer too: the panel would wait on for one that does not come.
    state = state || { summary: { active: 0 }, items: [], rows: [], quiet: [], chip: null, own: [], setup: '', unread: true, rate: 0, outage: '', soon: 0, lost: false, at: Date.now() };
    if (state.lost && !how) return;
    state = Object.assign({}, state, { lost: true }, how);
    tell();
  }

  function failed(err) {
    if (err && (err.status === 401 || err.status === 403)) {
      ended = true;
      lose({ signedOut: err.status === 401 });
      return;
    }
    failures += 1;
    if (failures > 1) lose(); // it answers, but not this
    wait(Math.min(FAIL_MS * Math.pow(2, failures - 1), FAIL_MAX_MS));
  }

  function ask() {
    timer = null;
    if (inFlight || ended) return;
    var request = inFlight = new AbortController();
    var asked = Date.now();
    function over() {
      inFlight = null;
      var soon = again;
      again = false;
      return soon;
    }
    // Signed out, nobody here asked to go to the sign-in page.
    MM.api.get(withEps ? URL + '?panel=1' : URL, { stay: true, hold: true, signal: request.signal }).then(function (data) {
      var soon = over();
      if (!take(data, asked)) { failed(null); return; }
      failures = 0;
      tell();
      wait(soon ? SOON_MS : busy() ? BUSY_MS : idle());
    }, function (err) {
      var soon = over();
      if (!request.signal.aborted) failed(err);
      else if (soon) wait(0); // given up by a tab that was hidden, and is shown again
    });
  }

  /* The Watch page comes with the answer it was drawn from. */
  function drawn() {
    var from = document.getElementById('watch-page-data');
    try { return JSON.parse(from.textContent).downloading; } catch (e) { return null; }
  }

  function start() {
    started = true;
    // It may be half a minute old, so it is only what is shown first.
    wait(take(drawn(), 0) ? SOON_MS : 0);
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) {
        wait(0);
        if (inFlight) inFlight.abort();
        return;
      }
      ended = false; // signed in again elsewhere, maybe
      if (inFlight) again = true;
      else wait(0);
    });
    MM.reach.watch(function () {
      if (MM.reach.lost()) lose();
      else if (state && state.lost && !ended) {
        state = Object.assign({}, state, { lost: false });
        tell();
      }
    });
    ['mm:title-changed', 'mediaman:poll:now'].forEach(function (name) {
      document.addEventListener(name, now);
    });
  }

  function now() {
    eagerUntil = Date.now() + EAGER_MS;
    if (inFlight) again = true;
    else if (started) wait(SOON_MS);
  }

  function subscribe(fn) {
    readers.push(fn);
    if (!started) start();
    if (state) fn(state);
    return function () {
      readers = readers.filter(function (other) { return other !== fn; });
    };
  }

  window.MM = window.MM || {};
  window.MM.downloading = {
    subscribe: subscribe,
    last: function () { return state; },
    now: now,
    panel: panel,
    hide: hide,
    settle: settle,
    label: {
      needs_attention: 'Needs attention',
      waiting_for_space: 'Waiting for space',
      searching: 'Looking for a copy',
      stuck: 'Not available yet',
      queued: 'Getting it'
    },
    importing: function (state, percent) { return state === 'almost_ready' || (state === 'downloading' && percent >= 100); }
  };
})();
