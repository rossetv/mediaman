/* What is downloading, asked for once per tab for whoever shows it: the
 * Watch page's row and the header's download chip. On MM.downloading:
 *
 *   subscribe(fn)  fn({ summary, items, arriving, looked, setup, rate, chip, own, outage, lost, at })
 *                  now, when something is known, and on every answer; returns
 *                  what ends it. The first one starts the asking. chip, own and
 *                  the rows of Downloads, arriving and looked, are the answer's, null
 *                  and [] where it has none, each row with an id; at is when it came.
 *   last()         the same, or null.
 *   now()          ask soon: something was just asked for.
 *   hide(id)       take a row out at once, as it is being cancelled.
 *   look(id)       have a row say at once that it is looked for.
 *   settle(id, went)  the press is answered: where it *went*, the row stays so in
 *                  every answer asked for before that, else it is as it was.
 *
 *   importing(state, percent)   all of it is in and the import is all that is
 *                  left, which every page says as "Importing", with no time left.
 *
 *   label[state]   what every page calls a download in that state.
 *
 * lost: mediaman itself has stopped answering, and the rest is as it last was;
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
  var HUNG_MS = 60000;
  var LOST_AFTER = 2; // failures in a row

  var readers = [];
  var state = null;
  var timer = null;
  var inFlight = null;
  var again = false; // asked for while an answer was on its way
  var failures = 0;
  var eagerUntil = 0;
  var age = 0; // how old the answer was as it came
  var rows = [[], []]; // arriving and looked, as they were answered
  var hidden = {}; // by id: from when on an answer may have the row again
  var pressed = {}; // the same of a row being looked for since a press
  var started = false;
  var ended = false;

  function tell() {
    readers.slice().forEach(function (fn) {
      try { fn(state); } catch (err) { console.error(err); }
    });
  }

  function busy() {
    var sum = state.summary;
    return sum.active > 0 || Date.now() < eagerUntil ||
      state.items.some(function (item) { return item.state === 'queued'; }) ||
      state.arriving.length > 0 ||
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
    rows = [data.arriving, data.looked].map(function (list) {
      return (list || []).map(function (row) { return Object.assign({ id: row.key }, row); });
    });
    [hidden, pressed].forEach(function (since) {
      Object.keys(since).forEach(function (id) { if (asked > since[id]) delete since[id]; });
    });
    state = { summary: data.summary, items: data.items, chip: data.chip || null, own: data.own || [], arriving: showing(0), looked: showing(1), setup: data.setup || '', rate: data.rate || 0, outage: data.outage || '', soon: data.soon || 0, lost: false, at: Date.now() };
    return true;
  }

  function showing(which) {
    return rows[which].filter(function (row) { return hidden[row.id] === undefined; }).map(function (row) {
      return pressed[row.id] === undefined ? row : Object.assign({}, row, { looking: true, look: false });
    });
  }

  function hide(id) {
    hidden[id] = Infinity;
    redraw();
  }

  function look(id) {
    pressed[id] = Infinity;
    redraw();
  }

  function settle(id, went) {
    [hidden, pressed].forEach(function (since) {
      if (since[id] === undefined) return;
      if (went) since[id] = Date.now();
      else delete since[id];
    });
    redraw();
    now();
  }

  function redraw() {
    if (!state) return;
    state = Object.assign({}, state, { arriving: showing(0), looked: showing(1) });
    tell();
  }

  /* An older answer misses what has started since it was made. */
  function idle() {
    if (age <= SOON_MS || state.outage) return IDLE_MS;
    return age < HOLD_MS ? Math.max(SOON_MS, HOLD_MS - age) : BUSY_MS;
  }

  function lose(how) {
    if (!state || (state.lost && !how)) return;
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
    if (failures === LOST_AFTER) lose();
    wait(Math.min(FAIL_MS * Math.pow(2, failures - 1), FAIL_MAX_MS));
  }

  /* Not MM.api: its 401 leads to the login page, which nobody here asked for. */
  function get(signal) {
    return fetch(URL, { credentials: 'same-origin', signal: signal }).then(function (resp) {
      if (!resp.ok) throw Object.assign(new Error('http'), { status: resp.status });
      return resp.json();
    });
  }

  function ask() {
    timer = null;
    if (inFlight || ended) return;
    var request = inFlight = new AbortController();
    var late = false;
    var asked = Date.now();
    var hung = setTimeout(function () { late = true; request.abort(); }, HUNG_MS);
    function over() {
      clearTimeout(hung);
      inFlight = null;
      var soon = again;
      again = false;
      return soon;
    }
    get(request.signal).then(function (data) {
      var soon = over();
      if (!take(data, asked)) { failed(null); return; }
      failures = 0;
      tell();
      wait(soon ? SOON_MS : busy() ? BUSY_MS : idle());
    }, function (err) {
      var soon = over();
      if (!request.signal.aborted || late) failed(err);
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
    hide: hide,
    look: look,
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
