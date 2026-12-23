/**
 * setup/page.js — /setup: the door while there is no account, then the list of parts that open in
 * place, the heading over it, the first title beside it and the way out.
 *
 * An open row is the address's hash, so a reload opens it again and Back shuts it.
 *
 * Requires: setup/state.js, setup/ui.js, the parts, setup/door.js, setup/leave.js.
 */
(function () {
  'use strict';

  var setup = window.MM.setup, ui = setup.ui, el = window.MM.dom.el;
  var TILES = { plex: 'plex', tmdb: 'tmdb', library: 'pair', nzbget: 'nzbget', indexer: 'indexer' };

  var ctx = setup.context('setup');
  var rows = {}, open = null, title = null, parts = null;
  var list, heading, lead, want, foot, leave;

  function find(s) { return document.querySelector(s); }

  function openRow(name, o) {
    if (!setup.has(name)) return;
    if (open && open !== name) rows[open].shut();
    open = name;
    rows[name].open(ctx, o);
  }

  function shutRow() {
    if (open) rows[open].shut();
    open = null;
  }

  /* Opening a row adds one step to the history, opening another takes its place. */
  function ours() { return !!(window.history.state && window.history.state.fs); }

  function noHash() {
    if (ours()) window.history.back();
    else if (window.location.hash) window.history.replaceState(null, '', window.location.pathname);
  }

  function press(name, byPointer) {
    if (open === name) {
      shutRow();
      noHash();
      return;
    }
    if (!setup.has(name)) return;
    window.history[ours() ? 'replaceState' : 'pushState']({ fs: 1 }, '', '#' + name);
    openRow(name);
    rows[name].look();
    if (!byPointer || !ui.fine()) return;
    /* A press with a mouse lands in the first empty field; the keyboard stays on the row. */
    setTimeout(function () {
      if (open !== name) return;
      var fields = Array.prototype.slice.call(rows[name].el.querySelectorAll('.inp'));
      var empty = fields.filter(function (i) { return !i.value; })[0];
      if (empty) empty.focus({ preventScroll: true });
    }, 230);
  }

  function fromAddress() {
    var name = window.location.hash.slice(1);
    if (!rows[name]) shutRow();
    else if (open !== name) {
      openRow(name);
      rows[name].look();
    }
  }

  /* The row that is wanted next, with the keyboard where it can go on. */
  function onward(name, quick) {
    openRow(name, { quick: quick });
    if (open !== name) return;
    if (quick) return;
    rows[name].hd.focus({ preventScroll: true });
    rows[name].look();
    if (ui.fine()) setTimeout(function () { if (open === name) rows[name].body.focus(); }, 260);
  }

  function connected(name, note) {
    /* A move says what came over; the other parts say enough by their tick. */
    if (name === 'library' && note) window.UIFeedback.toast(note, { variant: 'success' });
    if (open === name) shutRow();
    ctx.reload().then(function () {
      /* Another row opened meanwhile is where the person is. */
      if (open) return;
      var next = setup.next(parts, ctx.state);
      if (next) {
        if (ours()) window.history.replaceState({ fs: 1 }, '', '#' + next);
        onward(next);
        return;
      }
      noHash();
      heading.focus({ preventScroll: true });
      if (title && !ctx.state.first) want.scrollIntoView({ block: 'nearest', behavior: ui.still() ? 'auto' : 'smooth' });
    }, unreachable);
  }

  function unreachable(err) {
    window.UIFeedback.error(ui.say(err, 'Couldn’t reach mediaman. Check your connection and try again.'));
  }

  /* The first title needs Plex and TMDB and nothing else: it can be picked before the rest. */
  function drawTitle(state) {
    var can = !!state.first || (parts.plex.ok && parts.tmdb.ok && state.mode === 'on' && state.kinds.length > 0);
    if (can && !title && setup.has('title')) {
      title = new setup.Body('title', ctx);
      want.querySelector('.fs-want__in').appendChild(title.box);
    } else if (!can && title) {
      title.end();
      title.box.remove();
      title = null;
    }
    want.hidden = !title;
    list.classList.toggle('has-want', !!title);
  }

  function draw() {
    var state = ctx.state;
    if (!state.admin) { window.location.assign('/login?next=%2Fsetup'); return; }
    if (state.finished) { window.location.replace('/'); return; }
    parts = setup.partsOf(state, ctx.downloading, ctx.job, { libraries: ctx.libraries, tmdb: ctx.tmdb, busy: ctx.busy });
    Object.keys(rows).forEach(function (name) {
      var p = parts[name];
      if (p) rows[name].set({ title: p.title, line: p.line, state: p.state, bad: p.state === 'bad' });
    });
    var words = setup.heading(parts, state, ctx.first);
    ui.text(heading, words[0]);
    ui.text(lead, words[1]);
    drawTitle(state);
    var phase = ctx.first && ctx.first.phase;
    var shown = parts.plex.ok && phase !== 'ready';
    var forward = !parts.missing.length && !!phase && phase !== 'failed';
    foot.classList.toggle('is-on', shown);
    foot.inert = !shown;
    leave.classList.toggle('btn--primary', forward);
    leave.classList.toggle('btn--ghost', !forward);
  }

  /* With downloading switched off there is nothing to connect for it, and one line says why. */
  function offRow() {
    var row = el('div', 'fs-item');
    row.innerHTML = '<div class="fs-item__hd">' + ui.tile('off') + '<span class="fs-item__t"><span class="fs-item__n">Downloading is switched off</span>' +
      '<span class="fs-item__s">Where mediaman runs, take out MEDIAMAN_ENGINE and restart it.</span></span></div>';
    return row;
  }

  function build() {
    list = find('#fs-list');
    heading = list.querySelector('.fs-h');
    lead = list.querySelector('.fs-top .fs-lead');
    want = list.querySelector('.fs-want');
    foot = list.querySelector('.fs-end');
    leave = foot.querySelector('button');
    var panel = list.querySelector('.fs-need'), off = ctx.state.mode === 'off';
    ['plex', 'tmdb', 'library', 'nzbget', 'indexer'].forEach(function (name) {
      if (off && (name === 'nzbget' || name === 'indexer')) return;
      var row = new setup.Row({ name: name, tile: ui.tile(TILES[name]), onPress: function (byPointer) { press(name, byPointer); } });
      rows[name] = row;
      panel.appendChild(row.el);
    });
    if (off) panel.appendChild(offRow());

    ctx.done = connected;
    /* Read again first, so that the row opens on what is wrong now. */
    ctx.show = function (name) {
      ctx.reload().catch(function () {}).then(function () {
        if (open !== name) press(name, false);
        else rows[name].look();
        rows[name].hd.focus({ preventScroll: true });
      });
    };
    ctx.finish = function (to) {
      var back = ui.keeper(leave);
      leave.disabled = true;
      setup.leave(ctx, parts, to).then(function () {
        leave.disabled = false;
        back();
      });
    };
    leave.addEventListener('click', function () { ctx.finish(); });

    var door = find('#fs-door');
    door.hidden = true;
    list.hidden = false;
    list.classList.add('is-quick');
    ctx.on(draw);
    draw();

    var asked = window.location.hash.slice(1);
    if (rows[asked]) {
      /* Arrived at the row by a link: Back still shuts it before it leaves. */
      if (!ours()) {
        window.history.replaceState(null, '', window.location.pathname);
        window.history.pushState({ fs: 1 }, '', '#' + asked);
      }
      onward(asked, true);
      rows[asked].look();
    } else {
      var next = setup.first(parts, ctx.state);
      if (next) onward(next, true);
      if (asked === 'title' && title) want.scrollIntoView({ block: 'nearest' });
    }
    requestAnimationFrame(function () { requestAnimationFrame(function () { list.classList.remove('is-quick'); }); });
    heading.focus({ preventScroll: true });

    window.addEventListener('popstate', fromAddress);
    /* What was connected in another tab or from another screen shows on coming back. */
    function again() { if (!document.hidden) ctx.reload(true).catch(function () {}); }
    document.addEventListener('visibilitychange', again);
    window.addEventListener('pageshow', function (e) { if (e.persisted) again(); });
  }

  function signedIn() {
    ctx.reload().then(function () {
      if (!ctx.state.admin) setup.refused('cookie');
      else if (ctx.state.finished) window.location.replace('/');
      else build();
    }, function () { setup.refused('offline'); });
  }

  window.MM.api.get('/api/setup/state').then(function (state) {
    if (state.admin) signedIn();
    else setup.door(state, signedIn);
  }, function (err) {
    var host = err && err.data && err.data.error === 'host';
    setup.refused(host ? 'host' : 'offline');
  });
})();
