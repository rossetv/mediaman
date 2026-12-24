/**
 * settings/downloading/core.js — Downloading: the read, what is sent and the open view's draft, on
 * the frame of views, bar and parts in settings/views.js. All of it is MM.settings.downloading (D).
 *
 * A view registers under a name, and its address picks it (v.arg is the id):
 *   home `settings/downloading`, indexer `…/indexer-<id>` (or `indexer-new`), nzbget,
 *   library `…/library-<kind>`.
 *
 *   D.register(name, {title(v), draw(v), exists(v), redraw(v, why), shown(v), gone(v), waiting(v)})
 *
 * All but title and draw are optional; waiting(v) is the markup that shows until the first read.
 * Draw only from D.data (the body of GET /api/engine/downloading), read afresh each time, and start
 * with D.head(v, sub). D.open(path) opens a view, as a button with
 * data-you-go="settings/downloading/…" does; D.up() goes back. D.reload() reads again.
 *
 * D.act(request, {title, descText}) runs a request, asking for the password where the server
 * wants it, and draws what came of it. It resolves with the answer, and rejects as MM.api does or
 * with error 'reauth_cancelled'.
 *
 * D.edit(v, {read, save}): call once a draw has filled v's fields; it gives the function to call
 * after every edit. read() returns what the fields hold. save(values) is the bar's Save: it returns
 * false where it sent nothing and showed why, else a Promise, such as D.act's. A step elsewhere
 * that follows a save is a function that Promise resolves with: taken sooner, it would be asked
 * about. A view with a draft has a redraw that leaves its fields alone while D.isDirty(), and else
 * draws them afresh and calls D.edit again. D.drop() forgets the draft, as before a removal.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var API = '/api/engine/downloading';
  var NO_ANSWER = 'mediaman didn’t answer. Your changes are still here.';

  var frame = MM.settings.views({
    base: 'settings/downloading',
    name: 'downloading',
    attr: 'data-downloading',
    ids: ['indexer', 'library'],
    load: load
  });
  var D = MM.settings.downloading = frame.page;
  var bar = frame.bar;
  // Sent with the page, so that the first view and what is said outside it need no wait.
  var sent = document.querySelector('[data-downloading][data-known]');
  if (sent) D.known = JSON.parse(sent.getAttribute('data-known'));

  // A folder still being checked is asked about again until it answers, for about a minute.
  var AGAIN_MS = 4000;
  var AGAIN_TIMES = 15;
  // A disk that is away is asked about for as long as it is, as often as the list asks while idle.
  var AWAY_MS = 30000;
  var again = null; // the timer of the next such ask
  var asked = 0;

  var reads = 0; // what was asked or answered last is what shows
  var draft = null; // the open view's: {v, read, save, was, saving}

  /* ── Reading and sending ── */

  // What is said of downloading outside this section follows the read (summary.js).
  function told() {
    document.dispatchEvent(new CustomEvent('mm:downloading-read'));
    lookAgain();
  }

  function onShow() { return !document.hidden && MM.you.shown('settings'); }

  function askAgain() {
    again = null;
    if (!onShow()) return;
    asked += 1;
    load();
  }

  function said(code) { return !!D.data && (D.data.problems || []).some(function (p) { return p.code === code; }); }

  function readAgain() {
    again = null;
    if (onShow()) load();
  }

  function lookAgain() {
    clearTimeout(again);
    again = null;
    var checking = said('folder_checking');
    if (!checking) asked = 0;
    if (!(checking || said('library_away')) || !onShow()) return;
    if (checking && asked >= AGAIN_TIMES && !D.data.gaveUp) {
      // Said once: the next read is a new body.
      D.data.gaveUp = true;
      frame.renderAll('data');
      told();
      return;
    }
    var next = checking && asked < AGAIN_TIMES ? askAgain : said('library_away') ? readAgain : null;
    if (next) again = setTimeout(MM.api.poll ? MM.api.poll(next) : next, next === askAgain ? AGAIN_MS : AWAY_MS);
  }

  function paint(data) {
    reads += 1;
    D.data = data;
    frame.lost = false;
    frame.renderAll('data');
    told();
  }

  function load() {
    var mine = ++reads;
    frame.lost = false;
    if (!D.data) {
      frame.renderAll();
      // The first view need not wait for NZBGet to show what is set up. With no view drawn,
      // as when the read is for the list or Overview, there is none to show it in.
      if (frame.top() && !D.known) {
        MM.api.get(API + '?known=true').then(function (known) {
          if (mine !== reads || frame.lost || !known.checking) return;
          D.known = known;
          frame.renderAll();
        }, function () {});
      }
    }
    return MM.api.get(API).then(function (data) {
      if (mine === reads) paint(data);
    }, function () {
      if (mine !== reads) return;
      frame.lost = true;
      // What was read before stays on show, drawn again: it may name what was never saved.
      frame.renderAll('data');
      told();
    });
  }

  function act(request, words) {
    return MM.reauth.run(request, words).then(function (answer) {
      // A press starts the minute over.
      asked = 0;
      // Most routes answer with their own record, not with the whole page.
      if (!answer || !answer.problems) return load().then(function () { return answer; });
      paint(answer);
      return answer;
    });
  }

  /* Writes *html* where it differs, keeping the focus on the same button or link. */
  function put(el, html) {
    if (el.dlgHtml === html) return;
    var had = el.contains(document.activeElement) ? document.activeElement : null;
    var name = had && ['data-act', 'data-you-go'].filter(function (a) { return had.hasAttribute(a); })[0];
    el.dlgHtml = html;
    el.innerHTML = html;
    if (!name) return;
    var again = el.querySelector('[' + name + '="' + had.getAttribute(name) + '"]');
    if (again) again.focus({ preventScroll: true });
  }

  /* Whether *q* still concerns the folder *path*; another folder's trouble is no refusal. */
  function asksFor(q, path) {
    return q.path === path || (q.folders || []).some(function (f) { return f[1] === path; });
  }

  /* ── The draft and its bar ── */

  function isDirty() { return !!draft && JSON.stringify(draft.read()) !== draft.was; }

  function changed() {
    if (!draft || draft.saving) return;
    if (isDirty()) bar.unsaved('Unsaved changes', '', 'Save');
    else bar.clear();
  }

  function edit(v, how) {
    draft = { v: v, read: how.read, save: how.save, was: JSON.stringify(how.read()), saving: false };
    changed();
    return changed;
  }

  function drop() {
    draft = null;
    bar.clear();
  }

  /* What was to be saved is no longer there: said, and the section's first view shows what is. */
  function removed() {
    draft = null;
    bar.clear();
    window.UIFeedback.error('It has been removed, so nothing was saved.');
    if (frame.top().name !== 'home') MM.you.go('settings/downloading', { replace: true });
    load();
  }

  function why(err) {
    if (err && err.error === 'reauth_cancelled') return 'Confirm it’s you to save.';
    if (err && err.status === 429) return 'Too many changes at once. Wait a minute, then try again.';
    // As api.js's toast for it says.
    if (err && err.status === 401) return 'Your session has expired. Log in again in a new tab, then save.';
    if (!err || !err.status || err.status >= 500) return NO_ANSWER;
    return MM.api.messageOf(err, NO_ANSWER);
  }

  function save(fromKeyboard) {
    var mine = draft;
    if (!mine || mine.saving) return;
    var sent = mine.save(mine.read());
    if (sent === false) return;
    mine.saving = true;
    bar.saving('Unsaved changes');
    sent.then(function (next) {
      if (draft !== mine) return;
      draft = null;
      bar.stored();
      frame.renderAll('saved');
      bar.saved('Saved', '', fromKeyboard);
      if (typeof next === 'function') next();
    }, function (err) {
      mine.saving = false;
      if (err && err.status === 404 && draft === mine) removed();
      else if (draft === mine) bar.failed(why(err));
      else window.UIFeedback.error('Your changes on Downloading weren’t saved.');
    });
  }

  /* Puts the open view's fields back to what was read. */
  function discard() {
    if (!draft) return;
    draft = null;
    frame.renderAll('discard');
    bar.clear();
  }

  /* ── The pane ── */

  function init() {
    if (!frame.init()) return;
    bar.wire(save, function () {
      discard();
      // A narrow screen shows no heading: the button nearest the bar, at the foot, takes its place.
      var body = frame.top().body;
      function shown(el) { return el && !el.disabled && el.getClientRects().length; }
      function far(el) { return Math.abs(window.innerHeight - el.getBoundingClientRect().bottom); }
      var heading = body.querySelector('h2');
      var to = shown(heading) ? heading : Array.prototype.filter.call(body.querySelectorAll('button'), shown)
        .sort(function (a, b) { return far(a) - far(b); })[0];
      if (to) to.focus({ preventScroll: true });
    });
    // Enter in a field of the draft's view is the bar's Save. A form has an Enter of its own.
    document.addEventListener('keydown', function (e) {
      var input = e.target;
      if (e.key !== 'Enter' || e.repeat || e.isComposing || !draft || draft.saving) return;
      if (input.tagName !== 'INPUT' || input.closest('form') || !draft.v.body.contains(input)) return;
      e.preventDefault();
      // Leaving the field, as a press on Save does, is what puts a typed address right.
      input.blur();
      input.focus({ preventScroll: true });
      if (isDirty()) save(true);
    });
    // After the frame's own listener: a view that was stepped from takes its draft with it.
    document.addEventListener('mm:you-shown', function (e) {
      var d = e.detail || {};
      if (d.group !== 'settings') return;
      if (draft && d.view !== draft.v.path) drop();
      // Each visit has its own minute.
      asked = 0;
      lookAgain();
    });
    document.addEventListener('visibilitychange', lookAgain);
  }

  Object.assign(D, {
    put: put,
    removed: removed,
    init: init,
    reload: load,
    why: why,
    act: act,
    asksFor: asksFor,
    edit: edit,
    drop: drop,
    discard: discard,
    isDirty: isDirty,
    /* Whether a step to the path *to* would lose the open view's edits. */
    loses: function (to) { return isDirty() && to !== draft.v.path; }
  });
})();
