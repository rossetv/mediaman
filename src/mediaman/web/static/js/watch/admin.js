/* Watch: the admin actions shared by All titles and the title detail, on
 * window.MMWatch.admin: Keep (and the TV Keep dialog), Remove keep, Delete
 * with its confirm, and the per-season Delete dialog. Needs watch/core.js and core/reauth.js.
 *
 * A title's own page keeps and deletes without a dialog listing the seasons: keepShow and deleteSeasons, which
 * ask, say how it went and answer {ok: true}, {cancelled: true}, or {ok: false} for what was refused.
 *
 * Nothing here reloads the page. Each action announces itself on the
 * document as an `mm:watch-admin` event, {phase: 'busy'|'done'|'failed',
 * action: 'keep'|'unkeep'|'show'|'delete'|'changed', id, ids, showRk, keep}
 * (ids: the seasons, where it is of several), and whatever shows
 * the title (a card, the detail) updates itself in place.
 *
 * A wrapper is the title's `actions.keep_wrapper` object ({id, is_tv, show_rk, has_rk,
 * show_title, keep, seasons}).
 */
(function () {
  'use strict';

  var core = window.MMWatch.core;
  var el = core.el;
  var toArray = core.toArray;

  var KEEP_DAYS = { '7 days': 7, '30 days': 30, '90 days': 90 };
  var REMOVE_ALL_LABEL = 'Remove all keeps';

  /* The item ids with a keep, remove keep or delete in flight; a second
     press on the same item sends nothing. */
  var _busy = {};

  /* picked: the ids of the seasons ticked when they are read again, or null at the opening. */
  var _keepDialogState = { showRk: '', hasRk: false, showKept: null, seasons: [], picked: null, showTitle: '', seasonId: '', duration: '30 days', expected: 2 };
  var _keepDialogModal = null;
  var _seasonDeleteModal = null;

  /* Each dialog's season fetch is numbered; a response that is not the
     latest belongs to a show no longer open and is dropped. */
  var _keepDialogRequest = 0;
  var _seasonDeleteRequest = 0;

  /* Keep chains still running, by show. A dialog opened for such a show keeps
     Keep disabled until its chain settles, so two chains never interleave. */
  var _keepChains = {};

  function emit(phase, detail) {
    detail.phase = phase;
    document.dispatchEvent(new CustomEvent('mm:watch-admin', { detail: detail, bubbles: true }));
  }

  function info(wrapper) {
    var w = wrapper || {};
    return {
      id: w.id == null ? '' : String(w.id),
      isTv: !!w.is_tv,
      showRk: w.show_rk || '',
      hasRk: !!w.has_rk,
      showTitle: w.show_title || '',
      title: w.title || w.show_title || '',
      kept: !!w.kept,
      keep: w.keep || null,
      hasKeeps: !!w.has_keeps,
      seasons: typeof w.seasons === 'number' ? w.seasons : 2
    };
  }

  function chainKeyFor(showRk, showTitle) {
    return showRk || 'title:' + showTitle;
  }

  function keepChainKey() {
    return chainKeyFor(_keepDialogState.showRk, _keepDialogState.showTitle);
  }

  function trackKeepChain(key, chain) {
    var tracked = chain.then(function () {}, function () {});
    _keepChains[key] = tracked;
    return tracked.then(function () { if (_keepChains[key] === tracked) delete _keepChains[key]; });
  }

  function keptMessage(title, duration) {
    var name = title || 'it';
    return duration === 'forever' ? 'Kept ' + name + ' forever.' : 'Kept ' + name + ' for ' + duration + '.';
  }

  /* A keep as it was read, sent with a change to it: the server refuses the
     change (keep_changed) when the keep is no longer that one. */
  function readOf(keep) {
    return keep ? { action: keep.action, execute_at: keep.execute_at || null, kept_at: keep.kept_at || null } : null;
  }

  function keepUrl(id) { return '/api/media/' + encodeURIComponent(id) + '/keep'; }

  function keepAsRead(id, duration, keep) {
    var form = { duration: duration, read_action: keep ? keep.action : 'none' };
    if (keep) {
      form.read_execute_at = keep.execute_at || '';
      form.read_kept_at = keep.kept_at || '';
    }
    return mayShorten(function () { return MM.api.postForm(keepUrl(id), form); });
  }

  /* The server has an admin confirm a keep that makes one end sooner, and each removal of one. */
  function mayShorten(send) { return MM.reauth.run(send, { what: 'shorten this keep' }); }
  function stopKeeping(send) { return MM.reauth.run(send, { what: 'stop keeping this' }); }

  function unprotect(id, keep) {
    return stopKeeping(function () {
      return MM.api.post('/api/media/' + encodeURIComponent(id) + '/unprotect', { read: readOf(keep) || { action: 'none' } });
    });
  }

  function keepShowAs(rk, body) {
    return mayShorten(function () { return MM.api.post('/api/show/' + encodeURIComponent(rk) + '/keep', body); });
  }

  function removeShowKeep(rk, body) {
    return stopKeeping(function () { return MM.api.post('/api/show/' + encodeURIComponent(rk) + '/remove', body); });
  }

  /* Saved: *keep* is the keep there is now, where that is known. */
  function saved(detail, keep) { emit('done', Object.assign({}, detail, keep === undefined ? null : { keep: keep })); }

  function changedMeanwhile(err) { return !!err && err.error === 'keep_changed'; }

  /* The keep an Undo is of is not there to undo. */
  function notToUndo(err) { return changedMeanwhile(err) || (!!err && err.error === 'too_late'); }

  /* A request that was refused or failed. Where the keep is another than the one
     read, nothing was saved but what shows the title has to be read again. */
  function notSaved(detail, changed) {
    if (changed) emit('done', Object.assign({}, detail, { action: 'changed' }));
    else emit('failed', detail);
  }

  var STILL_SAVING = 'Still saving the last change to this title. Try again in a moment.';
  var STILL_ASKING = 'Still asking about deleting this. Try again in a moment.';
  var _asks = {};   // by id: the delete still being asked about, {visit, drop}

  /* Whether the question about any of *ids* is still being asked about, then said. One asked in a
     title since left is never put, and is given up here. */
  function beingAsked(ids) {
    ids.forEach(function (id) {
      if (_asks[id] && _asks[id].visit !== onShow()) _asks[id].drop();
    });
    var held = ids.some(function (id) { return _asks[id]; });
    if (held) window.UIFeedback.toast(STILL_ASKING);
    return held;
  }
  var KEEP_CHANGED = 'Its keep was changed meanwhile, so it was left as it is now.';

  /* The toast of each title's last keep change, taken away as a later one starts: it
     would say what is no longer so, and its Undo would undo the wrong thing. */
  var _keepToasts = {};

  /* *ids*: what the keep is of. */
  function tellKeep(ids, message, opts) {
    ids.forEach(retireToast);
    var entry = { spent: false, node: window.UIFeedback.toast(message, opts) };
    ids.forEach(function (id) { _keepToasts[id] = entry; });
    return entry;
  }

  /* *run* undoes the keep. */
  function offerUndo(ids, message, run) {
    var entry = tellKeep(ids, message, {
      variant: 'success',
      dialog: document.documentElement.classList.contains('has-ttl') ? byId('ttl') : null,
      action: { label: 'Undo', onClick: function () {
        ids.forEach(function (id) { if (_keepToasts[id] === entry) delete _keepToasts[id]; });
        if (!entry.spent) run();
      } }
    });
  }

  function retireToast(id) {
    var entry = _keepToasts[id];
    if (!entry) return;
    delete _keepToasts[id];
    entry.spent = true;
    window.UIFeedback.dismiss(entry.node);
  }

  /* ── Keep ── */

  /* A movie (or a lone season) is kept at once. An item that was not kept can be put back by
     removing the keep; changing an existing keep has no undo. */
  function keep(wrapper, duration) {
    var w = info(wrapper);
    if (w.isTv) {
      if (_busy[w.id]) {
        window.UIFeedback.toast('Still removing the keep for this show. Try again in a moment.');
        return Promise.resolve(false);
      }
      openKeepDialog(w, duration);
      return Promise.resolve(false);
    }
    if (!w.id) return Promise.resolve(false);
    if (_busy[w.id]) {
      window.UIFeedback.toast(STILL_SAVING);
      return Promise.resolve(false);
    }
    _busy[w.id] = 'keep';
    var id = w.id;
    retireToast(id);
    var detail = { action: 'keep', id: id, showRk: '' };
    emit('busy', detail);
    return keepAsRead(id, duration, w.keep).then(function (data) {
      delete _busy[id];
      saved(detail, data && data.keep);
      if (data && data.deletion_running && data.message) {
        /* Saved, but its files may already be gone: say so, with no undo. */
        tellKeep([id], data.message, { duration: 8000 });
        return true;
      }
      var undo = !w.kept && data && data.keep ? function () { return unprotect(id, data.keep); } : null;
      if (undo) offerUndo([id], keptMessage(w.title, duration), function () { undoKeep(id, undo, w.title); });
      else tellKeep([id], keptMessage(w.title, duration), { variant: 'success' });
      return true;
    }, function (err) {
      delete _busy[id];
      var changed = changedMeanwhile(err);
      notSaved(detail, changed);
      if (!backedOut(err)) window.UIFeedback.error(failedWords("Couldn’t save keep. ", err, changed ? KEEP_CHANGED : MM.api.messageOf(err, 'Try again.')));
      return false;
    });
  }

  /* Guarded like a keep, on the same flag, so an item never has two requests
     in flight. */
  function undoKeep(id, undo, title) {
    if (_busy[id]) return;
    _busy[id] = 'undo';
    var detail = { action: 'unkeep', id: id, showRk: '' };
    emit('busy', detail);
    undo().then(function () {
      delete _busy[id];
      saved(detail, null);
      tellKeep([id], 'Keep undone' + (title ? ' for ' + title : '') + '.');
    }, function (err) {
      delete _busy[id];
      notSaved(detail, notToUndo(err));
      if (!backedOut(err)) window.UIFeedback.error(failedWords("Couldn’t undo the keep. ", err, MM.api.messageOf(err, 'Try again.')));
    });
  }

  /* What a keep that failed says: one refused for too many, the server's words alone. */
  function failedWords(lead, err, why) {
    return err && err.status === 429 ? MM.api.messageOf(err, lead + why) : lead + why;
  }

  /* The shortest keep offered that lasts at least as long as *keep* had left. */
  function noShorter(keep) {
    var left = (endOf(keep) - Date.now()) / 864e5;
    return Object.keys(KEEP_DAYS).filter(function (d) { return KEEP_DAYS[d] >= left; })[0] || 'forever';
  }

  /* opts.undo: say what may become of it now, with an Undo that keeps it again, never for less long
     than it was kept. */
  function removeKeep(wrapper, opts) {
    var w = info(wrapper);
    var id = w.id;
    if (!id || _busy[id]) return Promise.resolve(false);
    /* Nor while a keep from the dialog is still saving for this show. */
    if (w.isTv && _keepChains[chainKeyFor(w.showRk, w.showTitle)]) {
      window.UIFeedback.toast('Still saving the keep for this show. Try again in a moment.');
      return Promise.resolve(false);
    }
    _busy[id] = 'unkeep';
    retireToast(id);
    var detail = { action: 'unkeep', id: id, showRk: w.isTv ? w.showRk : '' };
    emit('busy', detail);
    return unprotect(id, w.keep)
      .then(function () {
        delete _busy[id];
        saved(detail, null);
        if (opts && opts.undo && w.keep) {
          offerUndo([id], (w.title || 'It') + ' is no longer kept. It may be evicted when its disk needs room.', function () {
            keep({ id: id, title: w.title }, noShorter(w.keep));
          });
        } else tellKeep([id], 'Removed the keep on ' + (w.title || 'it') + '.');
        return true;
      }, function (err) {
        delete _busy[id];
        var changed = changedMeanwhile(err);
        notSaved(detail, changed);
        if (!backedOut(err)) window.UIFeedback.error(failedWords("Couldn’t remove keep. ", err, changed ? KEEP_CHANGED : MM.api.messageOf(err, 'Try again.')));
        return false;
      });
  }

  /* ── The TV Keep dialog ── */

  function button(className, text, attrs) {
    var b = el('button', className, text);
    b.type = 'button';
    Object.keys(attrs || {}).forEach(function (k) { b.setAttribute(k, attrs[k]); });
    return b;
  }

  function overlay(id, titleId, title) {
    var root = el('div', 'keep-dialog-overlay wl-dialog');
    root.id = id;
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    root.setAttribute('aria-labelledby', titleId);
    root.setAttribute('aria-hidden', 'true');
    var card = el('div', 'keep-dialog');
    var heading = el('h3', null, title);
    heading.id = titleId;
    card.appendChild(heading);
    root.appendChild(card);
    /* A click inside the card must not reach the overlay's backdrop close. */
    card.addEventListener('click', function (e) { e.stopPropagation(); });
    return { root: root, card: card, heading: heading };
  }

  function buildKeepDialog() {
    var d = overlay('keep-dialog-overlay', 'keep-dialog-title', 'Keep Show');
    var bar = el('div', 'keep-duration-bar');
    bar.id = 'keep-duration-bar';
    bar.setAttribute('role', 'group');
    bar.setAttribute('aria-label', 'Keep for');
    ['7 days', '30 days', '90 days', 'forever'].forEach(function (dur) {
      var b = button('keep-dur-btn', dur === 'forever' ? 'Forever' : dur, { 'data-dur': dur });
      b.addEventListener('click', function () { selectDuration(b); });
      bar.appendChild(b);
    });
    var list = el('div', 'keep-season-list');
    list.id = 'keep-season-list';
    var actions = el('div', 'keep-dialog-actions');
    var remove = button('btn btn--danger btn--sm', REMOVE_ALL_LABEL, { id: 'keep-dialog-remove' });
    var confirm = button('btn btn--primary btn--sm', 'Update', { id: 'keep-dialog-confirm' });
    actions.appendChild(remove);
    actions.appendChild(el('div', 'u-flex-1'));
    actions.appendChild(button('btn btn--ghost btn--sm', 'Cancel', { 'data-action': 'close-keep-dialog' }));
    actions.appendChild(confirm);
    d.card.appendChild(bar);
    d.card.appendChild(statusLine(list));
    d.card.appendChild(list);
    var note = el('p', 'keep-dialog-note'); // above the buttons
    note.id = 'keep-dialog-note';
    note.setAttribute('role', 'status');
    d.card.appendChild(note);
    d.card.appendChild(actions);
    document.body.appendChild(d.root);
    remove.addEventListener('click', removeAllKeeps);
    confirm.addEventListener('click', confirmKeepDialog);
    _keepDialogModal = MM.modal.setupDetail(d.root, {
      activeClass: 'active',
      onClose: function () { letGo(_keepDialogModal); },
      closeSelectors: ['[data-action="close-keep-dialog"]']
    });
  }

  function buildSeasonDeleteDialog() {
    var d = overlay('season-delete-overlay', 'season-delete-title', 'Delete seasons');
    // It opens at its heading: the first control there is Close, at its end.
    d.heading.tabIndex = -1;
    d.heading.setAttribute('data-modal-focus', '');
    var list = el('div', 'keep-season-list');
    list.id = 'season-delete-list';
    var actions = el('div', 'keep-dialog-actions');
    actions.appendChild(el('div', 'u-flex-1'));
    actions.appendChild(button('btn btn--ghost btn--sm', 'Close', { 'data-action': 'close-season-delete' }));
    d.card.appendChild(statusLine(list));
    d.card.appendChild(list);
    d.card.appendChild(actions);
    document.body.appendChild(d.root);
    _seasonDeleteModal = MM.modal.setupDetail(d.root, {
      activeClass: 'active',
      onClose: function () { letGo(_seasonDeleteModal); },
      closeSelectors: ['[data-action="close-season-delete"]']
    });
  }

  var byId = core.byId;

  /* A dialog holds the page while it is open, and gives it back as it closes. */
  function openHolding(modal) {
    if (!modal.held) modal.held = MM.dom.holdPage();
    modal.open();
  }

  function letGo(modal) {
    if (modal.held) { modal.held(); modal.held = null; }
  }

  /* A dialog's own line for a screen reader, outside its list, which is busy while it loads.
     Many hear only what changes in a line that was there, so it is filled a moment after. */
  var SAY_MS = 100;
  var _saying = {};

  function statusLine(list) {
    var line = el('p', 'sr-only');
    line.id = list.id + '-status';
    line.setAttribute('role', 'status');
    return line;
  }

  function saySeasons(list, text) {
    var line = byId(list.id + '-status');
    clearTimeout(_saying[list.id]);
    line.textContent = '';
    if (text) _saying[list.id] = setTimeout(function () { line.textContent = text; }, SAY_MS);
  }

  /* Rows where the seasons will be, as many as are expected; the list then keeps their
     height until the seasons are in, whatever it says meanwhile. */
  function seasonSkeleton(list, rows) {
    list.style.minHeight = '';
    list.replaceChildren();
    list.setAttribute('aria-busy', 'true');
    for (var i = 0; i < rows; i++) {
      var row = el('div', 'keep-season-item keep-season-item--skel');
      row.setAttribute('aria-hidden', 'true');
      row.appendChild(el('span', 'skel skel--line'));
      list.appendChild(row);
    }
    saySeasons(list, 'Loading the seasons…');
    list.style.minHeight = list.offsetHeight + 'px';
  }

  /* The seasons, or what is said in their place. */
  function seasonsIn(list) {
    list.removeAttribute('aria-busy');
    saySeasons(list, '');
    list.replaceChildren();
  }

  function seasonsFailed(list, retry) {
    seasonsIn(list);
    var line = el('p', 'keep-season-note', "Couldn’t load the seasons.");
    saySeasons(list, line.textContent);
    list.appendChild(line);
    list.appendChild(retry);
    core.fadeIn(line);
    retry.focus();
  }

  /* While a chain for this show runs, neither Keep/Update nor Remove all may
     start another. When it settles, a dialog still showing the show reads the
     seasons again, since the chain changed them; focusAfter, if given, says
     what to focus once they are back. removing: the chain is this dialog's
     own Remove all, which says so on its button instead of in the note. */
  function holdKeepWhileSaving(request, focusAfter, removing) {
    var note = byId('keep-dialog-note');
    var chain = _keepChains[keepChainKey()];
    var confirmBtn = byId('keep-dialog-confirm');
    var removeBtn = byId('keep-dialog-remove');
    note.textContent = chain && !removing ? 'Saving the previous change…' : '';
    removeBtn.textContent = chain && removing ? 'Removing…' : REMOVE_ALL_LABEL;
    removeBtn.disabled = !!chain;
    if (!chain) return;
    confirmBtn.disabled = true;
    chain.then(function () {
      if (request !== _keepDialogRequest) return;
      confirmBtn.disabled = false;
      removeBtn.disabled = false;
      removeBtn.textContent = REMOVE_ALL_LABEL;
      note.textContent = '';
      loadKeepSeasons(focusAfter);
    });
  }

  /* An Undo that starts while the dialog is open for its show. */
  function holdOpenDialog() {
    if (!byId('keep-dialog-overlay').classList.contains('active')) return;
    holdKeepWhileSaving(_keepDialogRequest, function () { return byId('keep-season-list').querySelector('input'); });
  }

  function park(list) {
    list.tabIndex = -1;
    list.focus();
  }

  function openKeepDialog(w, duration) {
    if (!_keepDialogModal) buildKeepDialog();
    _keepDialogState.showRk = w.showRk;
    _keepDialogState.hasRk = w.hasRk;
    _keepDialogState.showTitle = w.showTitle;
    _keepDialogState.seasonId = w.id;
    _keepDialogState.picked = null;
    _keepDialogState.duration = duration || '30 days';
    _keepDialogState.expected = w.seasons;
    byId('keep-season-list').classList.toggle('has-keeps', w.hasKeeps);
    _keepDialogState.seasons = [];
    byId('keep-dialog-title').textContent = 'Keep ' + (w.showTitle || 'Show');
    selectDurationByValue(_keepDialogState.duration);
    openHolding(_keepDialogModal);
    loadKeepSeasons();
  }

  function seasonsUrl() {
    var rk = _keepDialogState.showRk || '_by_title';
    var url = '/api/show/' + encodeURIComponent(rk) + '/seasons';
    if (!_keepDialogState.showRk && _keepDialogState.showTitle) {
      url += '?title=' + encodeURIComponent(_keepDialogState.showTitle);
    }
    return url;
  }

  /* focusAfter returns the element to focus once the seasons are shown; it
     is used only while focus is still in the list or nowhere. */
  function loadKeepSeasons(focusAfter) {
    var expected = _keepDialogState.seasons.length || _keepDialogState.expected;
    _keepDialogState.showKept = null;
    _keepDialogState.seasons = [];
    var list = byId('keep-season-list');
    seasonSkeleton(list, expected + (_keepDialogState.hasRk ? 1 : 0));
    byId('keep-dialog-remove').classList.remove('is-visible');
    var confirmBtn = byId('keep-dialog-confirm');
    confirmBtn.textContent = 'Keep';
    confirmBtn.disabled = true;
    var request = ++_keepDialogRequest;
    holdKeepWhileSaving(request);
    MM.api.get(seasonsUrl())
      .then(function (data) {
        if (request !== _keepDialogRequest) return;
        byId('keep-dialog-title').textContent = 'Keep ' + (data.show_title || _keepDialogState.showTitle || 'Show');
        _keepDialogState.showKept = data.show_kept || null;
        _keepDialogState.seasons = data.seasons;
        var hasKeeps = data.show_kept || data.seasons.some(function (s) { return s.kept; });
        list.classList.toggle('has-keeps', !!hasKeeps);
        byId('keep-dialog-remove').classList.toggle('is-visible', hasKeeps);
        if (hasKeeps) confirmBtn.textContent = 'Update';
        renderSeasonPicker(data.seasons, _keepDialogState.showKept);
        /* A keep still running for this show holds Keep until it settles. */
        confirmBtn.disabled = !!_keepChains[keepChainKey()];
        if (focusAfter && MM.dom.focusStillIn(list)) {
          var target = focusAfter();
          if (target) target.focus();
        }
      })
      .catch(function () {
        if (request !== _keepDialogRequest) return;
        showSeasonsLoadFailure(list, confirmBtn);
      });
  }

  /* Keep stays off until the seasons load, so it can never report an empty
     pick; Retry reads them again. */
  function showSeasonsLoadFailure(list, confirmBtn) {
    confirmBtn.disabled = true;
    var retry = button('btn btn--secondary btn--sm', 'Retry', { id: 'keep-seasons-retry' });
    retry.addEventListener('click', function () {
      /* The button goes with the message; park focus on the list meanwhile. */
      park(list);
      loadKeepSeasons(function () { return list.querySelector('input'); });
    });
    seasonsFailed(list, retry);
  }

  function closeKeepDialog() {
    if (_keepDialogModal) _keepDialogModal.close();
  }

  function selectDuration(btn) {
    selectDurationByValue(btn.dataset.dur);
    _keepDialogState.duration = btn.dataset.dur;
    document.querySelectorAll('#keep-season-list [data-keep-set]').forEach(labelSet);
  }

  function selectDurationByValue(dur) {
    document.querySelectorAll('.keep-dur-btn').forEach(function (b) {
      var on = b.dataset.dur === dur;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', String(on));
      b.toggleAttribute('data-modal-focus', on);
    });
  }

  function seasonName(s) { return s.season_number != null ? 'Season ' + s.season_number : s.title; }

  function seasonDetails(s) {
    var parts = [];
    if (s.file_size) parts.push(s.file_size);
    parts.push(s.last_watched ? 'watched ' + s.last_watched : 'never watched');
    return el('span', 'keep-season-details', parts.join(' · '));
  }

  /* When a keep ends. */
  function endOf(keep) {
    if (!keep) return -Infinity;
    return keep.action === 'protected_forever' ? Infinity : Date.parse(keep.execute_at);
  }

  function lastsLonger(keep, duration) {
    if (!KEEP_DAYS[duration]) return false;
    return keep.action === 'protected_forever' || keep.days > KEEP_DAYS[duration];
  }

  /* Whether a season's keep was written by its show's keep. Two that are
     forever end alike, so they must have been made together too. */
  function isOfShow(keep, showKept) {
    return keep.action === showKept.action &&
      (keep.action === 'protected_forever' ? keep.kept_at === showKept.kept_at : keep.execute_at === showKept.execute_at);
  }

  /* A keep there is changes only by this button, so that a tick alone never
     shortens one. */
  function setButton(id, name) {
    var b = button('btn btn--ghost btn--sm', '', { 'data-keep-set': id, 'data-name': name, 'aria-pressed': 'false' });
    labelSet(b);
    b.addEventListener('click', function () { pressSet(b, b.getAttribute('aria-pressed') !== 'true'); });
    return b;
  }

  function labelSet(b) {
    var dur = _keepDialogState.duration;
    b.textContent = 'Set to ' + dur;
    b.setAttribute('aria-label', 'Set to ' + dur + ', ' + b.dataset.name);
  }

  function pressSet(b, on) {
    b.setAttribute('aria-pressed', String(on));
    b.classList.toggle('btn--primary', on);
    b.classList.toggle('btn--ghost', !on);
  }

  function renderSeasonPicker(seasons, showKept) {
    var list = byId('keep-season-list');
    seasonsIn(list);
    list.style.minHeight = '';
    var picked = _keepDialogState.picked || [];

    /* A tick that goes takes the change to its keep with it. */
    function row(className, cb, labelText, set) {
      var item = el('div', className);
      var label = el('label', null, labelText);
      cb.type = 'checkbox';
      label.htmlFor = cb.id;
      item.appendChild(cb);
      item.appendChild(label);
      if (set) {
        cb.addEventListener('change', function () { holdSet(set, cb.checked); });
      }
      list.appendChild(item);
      return item;
    }
    function holdSet(set, on) {
      set.disabled = !on;
      if (!on) pressSet(set, false);
    }
    function keptPart(item, keep, set) {
      var part = el('span', 'keep-season-keep');
      part.appendChild(el('span', 'pill pill--kept', (keep && keep.label) || 'Kept'));
      if (set) part.appendChild(set);
      item.classList.add('keep-season-item--kept');
      item.appendChild(part);
    }

    /* A show keyed by its title has no rating key to keep the whole show
       under, so only per-season keeps are offered. */
    var allCb = el('input');
    allCb.id = 'keep-all-seasons';
    allCb.checked = !!showKept;
    var allSet = showKept ? setButton('all', 'All seasons') : null;
    if (_keepDialogState.hasRk) {
      var allRow = row('keep-season-item keep-all-row', allCb, 'All seasons', allSet);
      allRow.appendChild(el('span', 'keep-all-note', 'Including new seasons'));
      if (showKept) keptPart(allRow, showKept, allSet);
      allCb.addEventListener('change', function () {
        list.querySelectorAll('input[data-season-id]').forEach(function (cb) {
          cb.checked = allCb.checked;
          var set = cb.parentNode.querySelector('[data-keep-set]');
          if (set) holdSet(set, cb.checked);
        });
      });
    }

    /* A lone season is all a show row can mean. */
    var lone = seasons.length === 1 && !_keepDialogState.picked && !showKept && !seasons[0].kept;
    if (lone) allCb.checked = true;

    seasons.forEach(function (s) {
      var cb = el('input');
      cb.id = 'keep-season-' + s.id;
      cb.dataset.seasonId = s.id;
      cb.checked = !!showKept || s.kept || lone || picked.indexOf(s.id) >= 0;
      var set = s.kept && !showKept ? setButton(s.id, seasonName(s)) : null;
      var item = row('keep-season-item', cb, seasonName(s), set);
      cb.addEventListener('change', function () {
        if (cb.checked || !allCb.checked) return;
        allCb.checked = false;
        if (allSet) holdSet(allSet, false);
      });
      item.appendChild(seasonDetails(s));
      if (s.kept) keptPart(item, s.keep, set);
    });
  }

  /* The dialog's keep is saved: the dialog closes, if it is still the one
     that was open, and the show's row updates where it is. */
  function showKeepSaved(state, data, message, undo) {
    if (state.isOpen()) closeKeepDialog();
    emit('done', { action: 'show', id: state.seasonId, showRk: state.showRk });
    if (data && data.deletion_running && data.message) {
      tellKeep(state.ids, state.say(data.message), { duration: 8000 });
    } else if (undo) {
      offerUndo(state.ids, message, undo);
    } else {
      tellKeep(state.ids, message, { variant: 'success' });
    }
  }

  function listNames(names) {
    return names.length > 1 ? names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1] : names[0];
  }

  /* What the ticks and the pressed buttons change of the keeps there are:
     all: the whole show is kept; keeps: the seasons kept for the duration
     chosen; endsShow: the show's own keep goes; drops: the seasons no longer
     kept; fresh: nothing but seasons that had no keep. */
  function chosenChanges() {
    var showKept = _keepDialogState.showKept;
    var list = byId('keep-season-list');
    var allCb = byId('keep-all-seasons');
    var all = !!allCb && allCb.checked;
    function isSet(id) {
      return toArray(list.querySelectorAll('[data-keep-set]')).some(function (b) {
        return b.getAttribute('data-keep-set') === id && b.getAttribute('aria-pressed') === 'true';
      });
    }
    var ticked = {};
    list.querySelectorAll('input[data-season-id]').forEach(function (cb) { ticked[cb.dataset.seasonId] = cb.checked; });
    var showSet = isSet('all');
    var duration = _keepDialogState.duration;
    var c = { all: all && (!showKept || showSet), keeps: [], endsShow: !!showKept && !all, drops: [], fresh: !showKept && !all, ticked: 0 };
    _keepDialogState.seasons.forEach(function (s) {
      if (!ticked[s.id]) {
        if (s.kept || showKept) c.drops.push(s);
        return;
      }
      c.ticked++;
      if (showKept) {
        /* A season's own keep that outlasts the show's is no part of it, nor
           is one that would be shortened. */
        if (showSet && (!s.keep || isOfShow(s.keep, showKept) ||
            (endOf(s.keep) <= endOf(showKept) && !lastsLonger(s.keep, duration)))) c.keeps.push(s);
      } else if (!s.kept || isSet(s.id)) {
        c.keeps.push(s);
        if (s.kept) c.fresh = false;
      }
    });
    if (c.drops.length) c.fresh = false;
    return c;
  }

  function nothingChosen(c) {
    if (!c.ticked) return 'Select at least one season to continue.';
    if (c.all && !c.keeps.length) {
      return _keepDialogState.showKept
        ? 'Every season has a longer keep of its own.'
        : 'Every season has a keep of its own. Press “Set to” on one to change it.';
    }
    if (!c.keeps.length && !c.drops.length && !c.endsShow) {
      return 'Nothing to change yet. Tick a season, or press “Set to” on a kept one.';
    }
    return '';
  }

  /* Says which seasons a save kept and which it let go. */
  function savedMessage(showTitle, c, duration) {
    var title = showTitle || 'the show';
    var names = c.keeps.map(seasonName).concat(c.all ? ['new seasons'] : []);
    var dropped = c.drops.map(seasonName);
    if (names.length) {
      return keptMessage(title + ', ' + listNames(names), duration) +
        (dropped.length ? ' Removed the keep on ' + listNames(dropped) + '.' : '');
    }
    return 'Removed the keep on ' + title + (dropped.length ? ', ' + listNames(dropped) : ' for new seasons') + '.';
  }

  /* Undo for seasons that had no keep before; null when one cannot be put
     back. made: the keeps this save wrote, by season. */
  function seasonsUndo(c, duration, state, chainKey, made) {
    if (!c.fresh) return null;
    if (!c.keeps.every(function (s) { return made[s.id]; })) return null;
    var detail = { action: 'unkeep', id: state.seasonId, ids: state.ids, showRk: state.showRk };
    function undoOne(s) {
      return unprotect(s.id, made[s.id]);
    }
    /* One at a time with every other change to this show. */
    function run() {
      var failed = [];
      var changed = false;
      var undone = 0;
      var stopped = false; // a turned-down confirmation ends the rest too
      var before = _keepChains[chainKey] || Promise.resolve();
      emit('busy', detail); // at once: the focus has to leave the toast that goes
      trackKeepChain(chainKey, before.then(function () {
        return c.keeps.reduce(function (chain, s) {
          return chain.then(function () {
            return stopped ? null : undoOne(s).then(function () { undone++; });
          }).catch(function (err) {
            if (backedOut(err)) {
              stopped = true;
              return;
            }
            changed = changed || notToUndo(err);
            failed.push(seasonName(s) + ': ' + MM.api.messageOf(err, 'Try again.'));
          });
        }, Promise.resolve());
      }).then(function () {
        emit(changed || undone ? 'done' : 'failed', detail);
        if (failed.length) window.UIFeedback.error("Couldn’t undo the keep. " + failed.join(' '));
        else if (!stopped) tellKeep(state.ids, 'Keep undone for ' + (state.showTitle || 'the show') + ', ' + listNames(c.keeps.map(seasonName)) + '.');
      }));
      holdOpenDialog();
    }
    return run;
  }

  function idsOf(seasons) { return seasons.map(function (s) { return s.id; }); }

  /* Every keep of the show as the dialog read it. */
  function showAsRead() {
    var seasons = {};
    _keepDialogState.seasons.forEach(function (s) { seasons[s.id] = readOf(s.keep); });
    return { show: readOf(_keepDialogState.showKept), seasons: seasons };
  }

  var SHOW_CHANGED = 'The seasons or keeps of this show changed while this was open, so nothing was saved.';

  function changedMessage(names) {
    return listNames(names) + ' changed while this was open, so ' +
      (names.length > 1 ? 'they were left as they are now.' : 'it was left as it is now.');
  }

  function confirmKeepDialog() {
    var c = chosenChanges();
    var refusal = nothingChosen(c);
    if (refusal) {
      window.UIFeedback.error(refusal);
      return;
    }

    var btn = byId('keep-dialog-confirm');
    var btnLabel = btn.textContent;
    /* Disabling the focused button would drop focus out of the dialog; park
       it on the season list, as Retry does, until the button is back. Safari
       does not focus a button that is clicked, so wherever it is. */
    var list = byId('keep-season-list');
    park(list);
    btn.disabled = true;
    btn.textContent = 'Keeping…';
    var removeAllBtn = byId('keep-dialog-remove');
    if (removeAllBtn) removeAllBtn.disabled = true;

    /* The requests below outlive this click: the dialog may be closed and
       opened for another show meanwhile, so everything they need is read
       now, and the dialog's buttons are touched only while it is still the
       one that was open. */
    var rk = _keepDialogState.showRk;
    var read = showAsRead();
    var dur = _keepDialogState.duration || '30 days';
    var request = _keepDialogRequest;
    var chainKey = keepChainKey();
    var showTitle = _keepDialogState.showTitle;
    var state = {
      showRk: rk,
      seasonId: _keepDialogState.seasonId,
      showTitle: showTitle,
      ids: idsOf(c.all || c.endsShow ? _keepDialogState.seasons : c.keeps.concat(c.drops)),
      isOpen: function () { return request === _keepDialogRequest; },
      /* A toast from a dialog no longer shown must say whose keep it is. */
      say: function (msg) { return state.isOpen() || !showTitle ? msg : showTitle + ': ' + msg; }
    };
    var say = state.say;
    var rowDetail = { action: 'show', id: state.seasonId, ids: state.ids, showRk: rk };
    /* The Undo of an earlier keep this changes would undo the wrong thing. */
    state.ids.forEach(retireToast);
    emit('busy', rowDetail);
    function done(data, undo) {
      showKeepSaved(state, data, savedMessage(showTitle, c, dur), undo);
    }
    /* Read the seasons again, with the seasons *picked* ticked. */
    function readAgain(picked) {
      var refocus = document.activeElement === list || MM.dom.focusStillIn(btn);
      _keepDialogState.picked = picked;
      if (refocus) park(list);
      loadKeepSeasons(refocus ? function () { return btn; } : undefined);
    }

    /* What touches the show's own keep is one change on the server: all of it
       or none. Ending it, the server keeps the seasons left ticked at least
       as long as it lasted. */
    if (c.all || c.endsShow) {
      var failure = null;
      trackKeepChain(chainKey, (c.all
        ? keepShowAs(rk, { duration: dur, season_ids: idsOf(c.keeps), read: read })
        : removeShowKeep(rk, { read: read, drops: idsOf(c.drops) })
      ).then(done).catch(function (err) {
        failure = err;
        if (!backedOut(err)) window.UIFeedback.error(say(changedMeanwhile(err)
          ? SHOW_CHANGED
          : failedWords("Couldn’t save keep. ", err, MM.api.messageOf(err, 'Try again.'))));
        emit(changedMeanwhile(err) ? 'done' : 'failed', rowDetail);
      })).then(function () {
        if (!failure || !state.isOpen()) return;
        if (changedMeanwhile(failure)) {
          readAgain([]);
          return;
        }
        asBefore();
      });
      return;
    }

    /* The dialog as it was before Keep was pressed. */
    function asBefore() {
      var refocus = document.activeElement === list || MM.dom.focusStillIn(btn);
      btn.disabled = false;
      btn.textContent = btnLabel;
      if (removeAllBtn) removeAllBtn.disabled = false;
      if (refocus) btn.focus();
    }

    /* Sequential loop — accumulates failures, continues after each one. */
    var keepChain = Promise.resolve();
    var failed = [];
    var changed = [];
    var unsaved = [];
    var made = {};
    var saved = 0;
    var running = null;
    var stopped = false; // a turned-down confirmation: nothing more is sent
    c.keeps.forEach(function (s) {
      keepChain = keepChain.then(function () {
        if (stopped) {
          unsaved.push(s.id);
          return null;
        }
        return keepAsRead(s.id, dur, s.keep).then(function (data) {
          saved++;
          made[s.id] = data && data.keep;
          if (data && data.deletion_running) running = data;
        }).catch(function (err) {
          if (backedOut(err)) {
            stopped = true;
            unsaved.push(s.id);
            return;
          }
          if (changedMeanwhile(err)) {
            changed.push(seasonName(s));
            return;
          }
          failed.push(seasonName(s));
          unsaved.push(s.id);
        });
      });
    });
    /* Once every ticked season is kept, an unticked season loses its keep. */
    keepChain = keepChain.then(function () {
      if (failed.length || changed.length) return null;
      return c.drops.reduce(function (chain, s) {
        return chain.then(function () {
          return stopped ? null : unprotect(s.id, s.keep).then(function () { saved++; });
        }).catch(function (err) {
          if (backedOut(err)) stopped = true;
          else (changedMeanwhile(err) ? changed : failed).push(seasonName(s));
        });
      }, Promise.resolve());
    });
    var chain = keepChain.then(function () {
      if (!failed.length && !changed.length && !stopped) {
        done(running, seasonsUndo(c, dur, state, chainKey, made));
        return;
      }
      var said = failed.length ? ['Keep failed for: ' + failed.join(', ') + '.'] : [];
      if (changed.length) said.push(changedMessage(changed));
      if (said.length) window.UIFeedback.error(say(said.join(' ')));
      if (running && running.message) {
        tellKeep(state.ids, say(running.message), { duration: 8000 });
      }
      emit(saved || changed.length ? 'done' : 'failed', rowDetail);
    });
    trackKeepChain(chainKey, chain).then(function () {
      /* Some of it may be saved: show what is, with the rest still ticked. */
      if (!state.isOpen()) return;
      if (failed.length || changed.length || (stopped && saved)) readAgain(unsaved);
      else if (stopped) asBefore();
    });
  }

  /* Takes away every keep of the show *rk* as *read*: its own with those of all *seasons* as one change,
     or, where it has none, each season's in turn. Resolves with what was not taken away, by name. */
  function dropAllKeeps(rk, read, seasons) {
    var sends = read.show ? [{
      name: 'the show keep',
      send: function () { return removeShowKeep(rk, { read: read, drops: idsOf(seasons) }); }
    }] : seasons.filter(function (s) { return s.kept; }).map(function (s) {
      return { name: seasonName(s), send: function () { return unprotect(s.id, s.keep); } };
    });
    var out = { failed: [], changed: [], done: 0, stopped: false };
    return sends.reduce(function (chain, one) {
      return chain.then(function () {
        return out.stopped ? null : one.send().then(function () { out.done++; });
      }).catch(function (err) {
        if (backedOut(err)) out.stopped = true;
        else (changedMeanwhile(err) ? out.changed : out.failed).push(one.name);
      });
    }, Promise.resolve()).then(function () { return out; });
  }

  function removeAllKeeps() {
    /* Disabled until the requests settle, so a second click cannot resend them. */
    var removeBtn = byId('keep-dialog-remove');
    var list = byId('keep-season-list');
    park(list); // a disabled button cannot take the focus back from the confirm
    removeBtn.disabled = true;
    window.UIFeedback.confirm({
      title: 'Remove all keeps for this show?',
      body: 'Its seasons can then be evicted when their disk needs the room.',
      confirmLabel: 'Remove all',
      confirmVariant: 'danger'
    }).then(function (ok) {
      /* Like a keep, the requests outlive the dialog, so what they need is
         read now and the dialog is touched only while it is the same one. */
      var request = _keepDialogRequest;
      var chainKey = keepChainKey();
      var before = _keepChains[chainKey];
      if (!ok) {
        removeBtn.disabled = !!before;
        if (!before && MM.dom.focusStillIn(list)) removeBtn.focus();
        return;
      }
      var showTitle = _keepDialogState.showTitle;
      var rk = _keepDialogState.showRk;
      var seasons = _keepDialogState.seasons;
      var state = {
        showRk: rk,
        seasonId: _keepDialogState.seasonId,
        ids: idsOf(seasons),
        isOpen: function () { return request === _keepDialogRequest; },
        say: function (msg) { return state.isOpen() || !showTitle ? msg : showTitle + ': ' + msg; }
      };
      var rowDetail = { action: 'unkeep', id: state.seasonId, ids: state.ids, showRk: rk };
      state.ids.forEach(retireToast);
      emit('busy', rowDetail);
      var read = showAsRead();
      if (!rk) read.show = null;
      var out = null;
      var chain = (before || Promise.resolve()).then(function () { return dropAllKeeps(rk, read, seasons); }).then(function (o) {
        out = o;
        if (o.failed.length || o.changed.length || o.stopped) {
          emit(o.changed.length || o.done ? 'done' : 'failed', rowDetail);
          if (o.failed.length || o.changed.length) window.UIFeedback.error(state.say(notDropped(o, !!read.show)));
        } else {
          showKeepSaved(state, null, 'Removed the keeps on ' + (showTitle || 'the show') + '.');
        }
      });
      trackKeepChain(chainKey, chain);
      /* Holds Keep and Remove all, then reads the seasons again, so a retry
         sends only what is still kept. The focus, parked on the list, goes back
         to Remove all after a failure. */
      holdKeepWhileSaving(request, function () {
        return out.failed.length || out.changed.length || out.stopped ? removeBtn : null;
      }, true);
    });
  }

  function notDropped(o, whole) {
    var said = o.failed.length ? ['Remove failed for: ' + o.failed.join(', ') + '.'] : [];
    if (o.changed.length) said.push(whole ? SHOW_CHANGED : changedMessage(o.changed));
    return said.join(' ');
  }

  /* ── From a title's own page ── */

  var DONE = { ok: true };
  var CANCELLED = { cancelled: true };
  var REFUSED = { ok: false };

  function days(n) { return n === 'forever' ? n : n + ' days'; }

  /* The seasons in the library, as the open title's page last read them. */
  function heldHere() {
    var page = MM.title && MM.title.page;
    var facts = page && page.facts();
    return ((facts && facts.engine && facts.engine.seasons) || []).filter(function (s) { return s.id !== null && s.id !== undefined; });
  }

  /* The season *id* of those, or null. */
  function onPage(id) {
    return heldHere().filter(function (s) { return String(s.id) === String(id); })[0] || null;
  }

  /* As Safari does not on a press: a question then closes back to it. */
  function takeFocus(opener) {
    if (opener) opener.focus({ preventScroll: true });
  }

  /* The focus after a question: back on *opener*, or on the title where that is gone. */
  function giveBack(opener) {
    var at = document.activeElement;
    if (!opener || (at && at !== document.body && at !== opener)) return;
    var to = document.documentElement.contains(opener) ? opener : byId('ttl-title');
    if (to) to.focus({ preventScroll: true });
  }

  /* Keeps the show *rk*, its new seasons too, or, with *number*, the one season whose id *rk* is: for
     *n* days, or 'forever'. 0 takes the keep away; of a show, every season's own goes with it, so it asks
     first. With *n* null the person chooses, in the page's sheet. */
  function keepShow(rk, title, n, number, opener) {
    if (n === null || n === undefined) return MM.title.manage.keep(number, opener);
    if (number !== null && number !== undefined) return keepOneSeason(String(rk), title, n, number);
    var key = chainKeyFor(rk, title);
    if (_keepChains[key]) {
      window.UIFeedback.toast(STILL_SAVING);
      return Promise.resolve(REFUSED);
    }
    takeFocus(opener);
    var detail = { action: n ? 'show' : 'unkeep', id: '', ids: [], showRk: rk };
    var chain = MM.api.get('/api/show/' + encodeURIComponent(rk) + '/seasons').then(function (data) {
      var read = { show: readOf(data.show_kept), seasons: {} };
      data.seasons.forEach(function (s) { read.seasons[s.id] = readOf(s.keep); });
      detail.ids = idsOf(data.seasons);
      return n ? keepWhole(rk, title, days(n), data, read, detail) : unkeepWhole(rk, title, data, read, detail, opener);
    }).catch(function (err) {
      var changed = changedMeanwhile(err);
      notSaved(detail, changed);
      if (backedOut(err)) return CANCELLED;
      window.UIFeedback.error(changed ? SHOW_CHANGED : failedWords('Couldn’t save keep. ', err, MM.api.messageOf(err, 'Try again.')));
      return REFUSED;
    });
    trackKeepChain(key, chain);
    return chain;
  }

  function keepOneSeason(id, title, n, number) {
    var s = onPage(id);
    var wrapper = { id: id, title: seasonName({ season_number: number }) + ' of ' + title, kept: !!(s && s.keep), keep: s && s.keep };
    return (n ? keep(wrapper, days(n)) : removeKeep(wrapper, { undo: true })).then(function (ok) { return ok ? DONE : REFUSED; });
  }

  function keepWhole(rk, title, duration, data, read, detail) {
    /* A season's own keep that lasts longer is not cut short. */
    var seasons = data.seasons.filter(function (s) {
      return !s.keep || (data.show_kept && isOfShow(s.keep, data.show_kept)) || !lastsLonger(s.keep, duration);
    });
    if (!seasons.length) {
      window.UIFeedback.toast('Every season has a longer keep of its own.');
      return REFUSED;
    }
    detail.ids.forEach(retireToast);
    emit('busy', detail);
    return keepShowAs(rk, { duration: duration, season_ids: idsOf(seasons), read: read }).then(function (got) {
      emit('done', detail);
      if (got.deletion_running && got.message) tellKeep(detail.ids, got.message, { duration: 8000 });
      else tellKeep(detail.ids, keptMessage(title, duration), { variant: 'success' });
      return DONE;
    });
  }

  function unkeepWhole(rk, title, data, read, detail, opener) {
    var kept = data.seasons.filter(function (s) { return s.kept; });
    if (!data.show_kept && !kept.length) return DONE;
    return window.UIFeedback.confirm({
      title: 'Stop keeping ' + title + '?',
      body: (kept.length ? (seasonNames(kept.map(function (s) { return s.season_number; })) || 'Its seasons') + (kept.length > 1 ? ' lose their own keeps' : ' loses its own keep') + ' too. ' : '') +
        'Every season can then be evicted when its disk needs the room.',
      confirmLabel: 'Stop keeping',
      confirmVariant: 'danger'
    }).then(function (ok) {
      if (!ok) {
        giveBack(opener);
        return CANCELLED;
      }
      detail.ids.forEach(retireToast);
      emit('busy', detail);
      return dropAllKeeps(rk, read, data.seasons).then(function (o) {
        var missed = o.failed.length + o.changed.length;
        emit(o.changed.length || o.done ? 'done' : 'failed', detail);
        if (missed) {
          window.UIFeedback.error(notDropped(o, !!read.show));
          return REFUSED;
        }
        if (o.stopped) {
          giveBack(opener);
          return CANCELLED;
        }
        tellKeep(detail.ids, 'Removed the keeps on ' + title + '.');
        return DONE;
      });
    });
  }

  /* "Season 1", "Season 1 and Season 3", "Specials and Seasons 1 to 4, 7 and 9": every one is named, in
     words short enough for a question about sixty. */
  function seasonNames(numbers) {
    var all = numbers.filter(function (n) { return typeof n === 'number'; }).sort(function (a, b) { return a - b; });
    var told = all.filter(function (n) { return n > 0; });
    var runs = [];
    told.forEach(function (n) {
      var last = runs[runs.length - 1];
      if (last && n === last[1] + 1) last[1] = n;
      else runs.push([n, n]);
    });
    var names = told.length < 3 ? told.map(function (n) { return 'Season ' + n; })
      : ['Seasons ' + listNames(runs.map(function (r) { return r[0] === r[1] ? String(r[0]) : r[0] + ' to ' + r[1]; }))];
    return listNames((all[0] === 0 ? ['Specials'] : []).concat(names)) || '';
  }

  /* "350 MB", "2.6 GB", "124 GB", as the server writes a size. */
  function sizeOf(bytes) {
    var units = ['MB', 'GB', 'TB'];
    var n = bytes / 1048576;
    while (n >= 1023.5 && units.length > 1) {
      n /= 1024;
      units.shift();
    }
    var whole = n >= 100 || units[0] === 'MB';
    return (whole ? Math.round(n) : n.toFixed(1).replace('.0', '')) + ' ' + units[0];
  }

  /* What a delete is asked about with: *bytes*, said as the page says them; *stays*: the numbers of
     the seasons it leaves, of which *here* are in already and the rest still to come; *ends*: what is
     fetched no more, as fetchedNoMore gives it; *what*: the names of what goes, where the question's
     title does not give them. */
  function goesBody(bytes, many, stays, ends, here, what) {
    function left(list, one, more) { return list.length ? seasonNames(list) + (list.length > 1 ? more : one) : ''; }
    var isHere = function (n) { return (here || []).indexOf(n) !== -1; };
    return (what || (many ? 'They' : 'It')) + (many ? ' go' : ' goes') + ' for everyone' + (bytes ? ', and ' + sizeOf(bytes) + ' comes free' : '') + '. ' +
      left((stays || []).filter(function (n) { return !isHere(n); }), ' is still on its way and stays. ', ' are still on their way and stay. ') +
      left((stays || []).filter(isHere), ' is here already and stays. ', ' are here already and stay. ') +
      noMore(ends) + 'This can’t be undone.';
  }

  function calledKept(keep) { return keep ? keep.label || 'Kept' : null; }

  /* What a delete says of the keeps it ends; nothing where nothing of it is kept. *showKeep*: the
     keep of the whole show *title*, or null; *items*: what goes, {number, keep}, number null for
     what *title* names, keep its own, as the server says one, or null; *partly*: some of the show
     stays. A keep that another copy holds is not ended. */
  function keptWords(title, showKeep, items, partly) {
    function stands(name, many, label) { return name + (many ? ' are ' : ' is ') + label.charAt(0).toLowerCase() + label.slice(1) + '. '; }
    function named(list) { return typeof list[0].number === 'number' ? seasonNames(list.map(function (i) { return i.number; })) : title; }
    var ofShow = calledKept(showKeep);
    var own = items.filter(function (i) { return i.keep && calledKept(i.keep) !== ofShow; });
    var labels = own.map(function (i) { return calledKept(i.keep); }).filter(function (l, n, all) { return all.indexOf(l) === n; });
    var words = (showKeep ? stands(title, false, ofShow) : '') + labels.map(function (label) {
      var those = own.filter(function (i) { return calledKept(i.keep) === label; });
      return stands(named(those), those.length > 1, label);
    }).join('');
    if (!words) return '';
    var ending = own.filter(function (i) { return !i.keep.elsewhere; });
    var held = own.length - ending.length + (showKeep && showKeep.elsewhere ? 1 : 0);
    if (showKeep && !showKeep.elsewhere) {
      var ownEnd = ending.length ? 'Deleting ' + named(ending) + (ending.length > 1 ? ' ends their own keeps. ' : ' ends its own keep. ') : '';
      // A season still to come holds the show's keep, which the page is not told of.
      if (!partly) return words + ownEnd + (ownEnd ? 'The show’s keep ends too' : 'Its keep ends with it') + ', unless a season is still to come. ';
      words += 'The show’s keep stays for the rest of it. ' + ownEnd;
    } else if (ending.length) {
      words += ending.length > 1 ? 'Deleting them ends their keeps. ' : 'Deleting it ends its keep. ';
    }
    return held ? words + (held > 1 ? 'Other copies hold those keeps, which stay. ' : 'Another copy holds that keep, which stays. ') : words;
  }

  /* For each of the *items* a question called kept, the keeps it was told of, as they were read:
     the server deletes over those alone. Null where none is kept. */
  function keptReads(items, showKeep) {
    var read = function (keep) { return keep && keep.action ? readOf(keep) : null; };
    var told = items.filter(function (i) { return showKeep || i.keep; });
    if (!told.length) return null;
    var reads = {};
    told.forEach(function (i) { reads[i.id] = { own: read(i.keep), show: read(showKeep) }; });
    return reads;
  }

  /* What a delete says of *ends*: true for every new episode, else the numbers of the seasons. */
  function noMore(ends) {
    if (ends === true) return 'New episodes are no longer fetched. ';
    return ends && ends.length ? 'New episodes of ' + seasonNames(ends) + ' are no longer fetched. ' : '';
  }

  /* Which opening of a title is on show, to tell whether it still is once the server has answered. */
  function onShow() {
    var page = MM.title && MM.title.page;
    return page && page.visit ? page.visit() : null;
  }

  /* What the server says the engine holds of the title, read as a delete is asked about: nothing
     where it cannot say, and the question then makes no claim. */
  function engineNow() {
    var page = MM.title && MM.title.page;
    if (!page) return Promise.resolve({});
    return MM.api.get('/api/watch/admin/title/' + encodeURIComponent(page.ref()))
      .then(function (facts) { return facts.engine || {}; }, function () { return {}; });
  }

  /* What deleting *seasons* ends the fetching of, by what *engine* says: true for the new episodes of
     a show that goes, else the numbers of those among them with more to come. */
  function fetchedNoMore(engine, seasons, all) {
    var page = MM.title && MM.title.page;
    var now = (page && page.now()) || {};
    var more = (engine.seasons || []).filter(function (s) { return s.more; }).map(function (s) { return s.number; });
    var ids = seasons.map(function (s) { return String(s.id); });
    // A season that came to the library since the page read it is not named, so the show goes on.
    var unnamed = (engine.seasons || []).some(function (s) { return s.id !== null && ids.indexOf(String(s.id)) === -1; });
    if (all && !unnamed && engine.stays && !engine.stays.length && (now.follows || more.length)) return true;
    return seasons.map(function (s) { return s.number; }).filter(function (n) { return more.indexOf(n) !== -1; });
  }

  /* Deletes *seasons* ({id, number}) of the show *showRk*, after one question that names them all, by one
     request: the password and "it is playing" are asked for the whole. What is sent are the ids the
     question was asked for, and nothing where the page has read since that one of them is no longer
     the season named; the server refuses one kept that the question did not call kept. *all* says
     they are all there is of the show here: the show is then
     meant, not its seasons, and the server works out what of it stays. *working* hears 'asking' while
     the server is asked about them, with what gives the question up, then false, and true as the
     delete is sent. */
  function deleteSeasons(showRk, title, seasons, opener, all, working, say) {
    var whole = !!all;
    var visit = onShow();
    var ids = seasons.map(function (s) { return String(s.id); });
    var names = seasonNames(seasons.map(function (s) { return s.number; }));
    if (!ids.length) return Promise.resolve(CANCELLED);
    if (beingAsked(ids)) return Promise.resolve(REFUSED);
    if (_keepChains[chainKeyFor(showRk, title)] || ids.some(function (id) { return _busy[id]; })) {
      window.UIFeedback.toast(STILL_SAVING);
      return Promise.resolve(REFUSED);
    }
    var onIt = seasons.map(function (s) { return onPage(s.id); });
    if (onIt.indexOf(null) !== -1) {
      window.UIFeedback.toast('This title is still being read. Try again in a moment.');
      return Promise.resolve(REFUSED);
    }
    var detail = { action: 'delete', id: ids[0], ids: ids, showRk: showRk };
    function done(out) {
      ids.forEach(function (id) { delete _busy[id]; });
      giveBack(opener);
      return out;
    }
    function refused(why) {
      if (!say || !say(why)) window.UIFeedback.error(why);
    }
    function changed(why) {
      refused(why);
      emit('done', Object.assign({}, detail, { action: 'changed' }));
      return done(REFUSED);
    }
    takeFocus(opener);
    ids.forEach(function (id) { _busy[id] = 'delete'; });
    var dropped = false;
    function answered() { ids.forEach(function (id) { delete _asks[id]; }); }
    /* What was pressed in is closed while the server is asked: nothing is asked then. */
    function drop() {
      dropped = true;
      answered();
      ids.forEach(function (id) { delete _busy[id]; });
    }
    /* *items*: the seasons as they are shown in this question; *showKeep*: the show's keep, or
       null; *again*: why they are asked about once more. */
    function ask(items, showKeep, again) {
      var ends;
      core.clearErrors();
      ids.forEach(function (id) { _asks[id] = { visit: visit, drop: drop }; });
      if (working) working('asking', drop);
      return engineNow().then(function (engine) {
        if (dropped) return null;
        answered();
        if (working) working(false);
        // Never a question about a title that is closed, or over another.
        if (onShow() !== visit) return null;
        ends = fetchedNoMore(engine, seasons, whole);
        var allOfIt = whole && !!engine.stays && !engine.stays.length;
        return window.UIFeedback.confirm({
          title: 'Delete ' + (allOfIt ? '' : names + ' of ') + title + '?',
          body: (again ? again + ' ' : '') + keptWords(title, showKeep, items, othersHere(engine)) + goesBody(items.reduce(function (sum, i) { return sum + i.bytes; }, 0), items.length > 1,
            whole && engine.stays, ends, engine.here, allOfIt ? names : ''),
          confirmLabel: 'Delete',
          confirmVariant: 'danger'
        });
      }).then(function (ok) {
        // A yes already given is not left looking as if it went through.
        if (ok === null && again) refused(again + ' Look at ' + title + ' again.');
        // What was dropped is free already, and may be a later press's by now.
        if (dropped) return CANCELLED;
        if (!ok) return done(CANCELLED);
        if (!stillAsNamed(seasons)) return changed(title + ' changed while this was open, so nothing was deleted.');
        ids.forEach(retireToast);
        emit('busy', detail);
        if (working) working(true);
        return postDelete(ids[0], ids.slice(1), items, whole, ends === true, names + ' of ' + title, keptReads(items, showKeep)).then(function (data) {
          emit('done', detail);
          core.sayDeleted(names + ' of ' + title, data);
          return done(DONE);
        }, function (err) {
          if (backedOut(err)) {
            emit('failed', detail);
            return done(CANCELLED);
          }
          if (!askedAnew(err)) return failed(err);
          return readAgain(items, showRk).then(function (now) {
            if (!now) return changed(sinceOf(err) + ' Look at ' + title + ' again.');
            emit('done', Object.assign({}, detail, { action: 'changed' }));
            return ask(now.items, now.showKeep, sinceOf(err));
          });
        });
      });
    }
    /* Whether some of the show stays: a season still to come, or another in the library, by
       *engine* or else as the page read it. */
    function othersHere(engine) {
      return !!(engine.stays || []).length ||
        (engine.seasons || heldHere()).some(function (s) { return s.id !== null && ids.indexOf(String(s.id)) === -1; });
    }
    function failed(err) {
      var unknown = err.error === 'network_error' || (err.status >= 500 && !(err.data && err.data.message));
      if (unknown) refused('mediaman didn’t answer, so ' + names + ' may or may not be gone. Look at what is here before you try again.');
      // Of several, the server's words name the season they are about.
      else core.sayNotDeleted(ids.length > 1 ? title : names + ' of ' + title, err, ids.length, say);
      /* Some of it may be gone: the title is read again. */
      emit('done', detail);
      return done(err.error === 'already_deleted' && ids.length === 1 ? DONE : REFUSED);
    }
    return ask(seasons.map(function (s, i) { return { id: String(s.id), number: s.number, bytes: onIt[i].bytes || 0, keep: onIt[i].keep || null }; }),
      MM.title.page.facts().show_keep || null, '');
  }

  var CHANGED_SINCE = 'The library has changed since you were asked, so nothing was deleted.';
  var KEPT_SINCE = 'It was marked Keep since you were asked, so nothing was deleted.';

  function sinceOf(err) { return err.error === 'kept' ? KEPT_SINCE : CHANGED_SINCE; }

  /* Whether a delete was refused for what the person was not told, with nothing gone: it is asked about anew. */
  function askedAnew(err) {
    return !!err && (err.error === 'plan_changed' || (err.error === 'kept' && !((err.data && err.data.deleted) || []).length));
  }

  /* The *items* ({id, number, bytes}, number undefined where it is not known) as the library has them
     now, {items, showKeep, partly} as keptWords takes them; null where one of them is gone, is another
     season, or cannot be read. */
  function readAgain(items, showRk) {
    return MM.api.get(showRk ? '/api/show/' + encodeURIComponent(showRk) + '/seasons'
      : '/api/watch/admin/title/movie-' + encodeURIComponent(items[0].id)).then(function (data) {
      if (!showRk) {
        var wrapper = data.actions.keep_wrapper || {};
        var keep = data.keep && data.keep.state !== 'none' ? Object.assign({}, wrapper.keep, { label: data.keep.label }) : null;
        return data.actions.delete ? { items: [{ id: items[0].id, number: null, bytes: data.size_bytes, keep: keep }], showKeep: null, partly: false } : null;
      }
      var now = items.map(function (i) {
        var s = data.seasons.filter(function (x) { return String(x.id) === i.id; })[0];
        return s && (i.number === undefined || s.season_number === i.number)
          ? { id: i.id, number: s.season_number, bytes: s.file_size_bytes, keep: s.keep || null } : null;
      });
      return now.indexOf(null) !== -1 ? null : { items: now, showKeep: data.show_kept || null, partly: data.seasons.length > now.length };
    }).catch(function () { return null; });
  }

  function stillAsNamed(seasons) {
    var page = MM.title && MM.title.page;
    var facts = page && page.facts();
    if (!page) return true;
    if (!facts || !facts.engine) return false;
    return seasons.every(function (s) {
      var is = onPage(s.id);
      return !!is && is.number === s.number;
    });
  }

  /* ── Delete ── */

  function deleteBody(opts) {
    var what = opts.kind === 'season' ? 'the season' : (opts.kind === 'movie' ? 'the film' : 'this title');
    var files = opts.size ? ' and its ' + opts.size + ' of files' : ' and its files';
    return 'This deletes ' + what + files + '. ' + noMore(opts.ends) + 'It can’t be undone.';
  }

  /* A confirmation or a delete's second yes was turned down: that was not done, and nothing is wrong. */
  function backedOut(err) {
    return !!err && (err.error === 'reauth_cancelled' || err.error === 'delete_declined');
  }

  /* POSTs the delete of one item, and with it of the *others*, seasons of the same show, after the person
     has confirmed it. A few deletes in a day ask who you are again, and a title that plays now is
     deleted only after a second yes. Rejects with reauth_cancelled or delete_declined (see backedOut)
     when either is turned down. *items* ({id, number, bytes}, number null for a film) are what the
     person was shown as they were asked: with them the server deletes nothing that is no longer
     that, and refuses with plan_changed. *whole*: of the show nothing more is wanted after.
     *endsFollowing*: the person was told so; where the show would stay followed, plan_changed too.
     *name*: what "Confirm it’s you" says is to be deleted. *kept*: the keeps the person was told
     of, as keptReads gives them; the server refuses an item kept any other way. */
  function postDelete(mediaId, others, items, whole, endsFollowing, name, kept) {
    var url = '/api/media/' + encodeURIComponent(mediaId) + '/delete';
    var what = {};
    if (others && others.length) what.seasons = others;
    if (whole) what.whole_show = true;
    if (endsFollowing) what.ends_following = true;
    if (kept) what.even_if_kept = kept;
    if (items) {
      what.shown = {};
      items.forEach(function (i) { what.shown[i.id] = { season: i.number, bytes: i.bytes }; });
    }
    function send(more) {
      var body = Object.assign({}, what, more);
      if (!Object.keys(body).length) body = undefined;
      return MM.reauth.run(function () { return MM.api.post(url, body); }, { what: 'delete ' + (name || 'this') });
    }
    return send().catch(function (err) {
      if (!err || err.error !== 'playing') throw err;
      return window.UIFeedback.confirm({
        title: err.data && err.data.plex_unreadable ? 'Couldn’t check Plex' : 'Playing now',
        body: MM.api.messageOf(err, 'It is playing now. Delete it anyway?'),
        confirmLabel: 'Delete anyway',
        confirmVariant: 'danger'
      }).then(function (ok) {
        if (!ok) throw new MM.api.APIError('delete_declined', 'Declined', 0);
        return send({ even_if_playing: true });
      });
    });
  }

  /* opts: {kind: 'movie'|'season', size, showRk, started, body, number, bytes, ends, say, kept, reads}, started
     being called once the person has confirmed, body the question's words in place of kind's, size's
     and ends', ends what is fetched no more once it is gone, as goesBody takes it,
     say writing why it was refused in place of a message (false where it cannot), kept what the
     question says of the keep it ends, as keptWords gives it, and reads that keep, as keptReads does. With
     bytes, the size they are shown, and number, a season's, it is deleted only while it still is
     that; else they are asked anew. Resolves true once the item is gone. */
  function confirmDelete(mediaId, title, opts) {
    opts = opts || {};
    var id = mediaId == null ? '' : String(mediaId);
    if (!id) return Promise.resolve(false);
    if (beingAsked([id])) return Promise.resolve(false);
    if (_busy[id]) {
      window.UIFeedback.toast(STILL_SAVING);
      return Promise.resolve(false);
    }
    var detail = { action: 'delete', id: id, showRk: opts.showRk || '' };
    var visit = onShow();
    function ask(items, kept, reads, body) {
      core.clearErrors();
      return window.UIFeedback.confirm({
        title: 'Delete ' + (title || 'this item') + '?',
        body: kept + body,
        confirmLabel: 'Delete',
        confirmVariant: 'danger'
      }).then(function (ok) {
        if (!ok || _busy[id]) return false;
        if (opts.started) opts.started();
        _busy[id] = 'delete';
        retireToast(id);
        emit('busy', detail);
        return postDelete(id, null, items, false, false, title, reads).then(function (data) {
          delete _busy[id];
          emit('done', detail);
          core.sayDeleted(title || 'the item', data);
          return true;
        }, function (err) {
          delete _busy[id];
          var code = err && err.error;
          var gone = code === 'already_deleted' || code === 'not_in_library';
          if (gone) emit('done', detail);
          else notSaved(detail, ['plan_changed', 'kept', 'delete_unconfirmed'].indexOf(code) !== -1);
          if (askedAnew(err)) {
            return readAgain(items || [{ id: id }], opts.showRk).then(function (now) {
              // Never a question about a title that is closed, or over another.
              if (now && onShow() === visit) {
                var kept = keptWords(now.showKeep ? 'The show' : title || 'It', now.showKeep, [{ number: now.items[0].number === undefined ? null : now.items[0].number, keep: now.items[0].keep }], now.partly);
                return ask(now.items, '', keptReads(now.items, now.showKeep), sinceOf(err) + ' ' + kept + goesBody(now.items[0].bytes, false, null, opts.ends));
              }
              var why = sinceOf(err) + ' Look at ' + (title || 'the item') + ' again.';
              if (!opts.say || !opts.say(why)) window.UIFeedback.error(why);
              return false;
            });
          }
          if (!backedOut(err)) core.sayNotDeleted(title || 'the item', err, undefined, opts.say);
          return gone;
        });
      });
    }
    return ask(typeof opts.bytes === 'number' ? [{ id: id, number: typeof opts.number === 'number' ? opts.number : null, bytes: opts.bytes }] : null,
      opts.kept || '', opts.reads || null, opts.body || deleteBody(opts));
  }

  /* The per-season Delete list for a grouped show. Nothing is deleted from
     here: each season's own Delete goes through confirmDelete. */
  function pickSeasonDelete(showRk, showTitle, seasons) {
    if (!_seasonDeleteModal) buildSeasonDeleteDialog();
    byId('season-delete-title').textContent = 'Delete from ' + (showTitle || 'show');
    core.clearErrors();
    openHolding(_seasonDeleteModal);
    loadSeasonDeletes(showRk, showTitle, seasons);
  }

  /* focusAfter: whether the focus goes on to the first season once they are in. */
  function loadSeasonDeletes(showRk, showTitle, seasons, focusAfter) {
    var list = byId('season-delete-list');
    var title = byId('season-delete-title');
    var request = ++_seasonDeleteRequest;
    if (!showRk) { list.textContent = "Couldn’t load seasons."; return; }
    seasonSkeleton(list, seasons || 2);
    MM.api.get('/api/show/' + encodeURIComponent(showRk) + '/seasons')
      .then(function (data) {
        if (request !== _seasonDeleteRequest) return;
        renderSeasonDeleteList(data, showRk, showTitle);
        var first = list.querySelector('button');
        if (focusAfter && first && (document.activeElement === title || MM.dom.focusStillIn(list))) first.focus();
      })
      .catch(function () {
        if (request !== _seasonDeleteRequest) return;
        var retry = button('btn btn--secondary btn--sm', 'Retry', { id: 'season-delete-retry' });
        retry.addEventListener('click', function () {
          /* The button goes with the message; park focus on the heading meanwhile. */
          title.focus();
          loadSeasonDeletes(showRk, showTitle, seasons, true);
        });
        seasonsFailed(list, retry);
      });
  }

  function renderSeasonDeleteList(data, showRk, showTitle) {
    var list = byId('season-delete-list');
    seasonsIn(list);
    list.style.minHeight = '';
    if (!data.seasons.length) { list.textContent = 'No seasons found.'; return; }
    var title = data.show_title || showTitle;

    data.seasons.forEach(function (s) {
      var row = el('div', 'keep-season-item');
      var name = el('span', 'keep-season-name', seasonName(s));
      row.appendChild(name);
      row.appendChild(seasonDetails(s));
      var kept = s.kept || data.show_kept;
      if (kept) row.appendChild(el('span', 'pill pill--kept', 'Kept'));
      var del = button('btn btn--danger btn--sm', 'Delete');
      del.setAttribute('aria-label', 'Delete ' + name.textContent);
      del.addEventListener('click', function () {
        del.focus(); // Safari does not focus a button that is clicked, so a cancel would lose the place
        var told = [{ id: String(s.id), number: s.season_number, keep: s.keep || null }];
        confirmDelete(String(s.id), title + ' — ' + name.textContent,
          { kind: 'season', size: s.file_size, number: s.season_number, bytes: s.file_size_bytes, showRk: showRk, ends: s.fetching ? [s.season_number] : null,
            kept: keptWords(title, data.show_kept || null, told, data.seasons.length > 1), reads: keptReads(told, data.show_kept || null),
            started: function () { _seasonDeleteModal.close(); } });
      });
      row.appendChild(del);
      list.appendChild(row);
    });
  }

  window.MMWatch.admin = {
    keep: keep,
    removeKeep: removeKeep,
    confirmDelete: confirmDelete,
    postDelete: postDelete,
    backedOut: backedOut,
    pickSeasonDelete: pickSeasonDelete,
    keepShow: keepShow,
    deleteSeasons: deleteSeasons,
    giveBack: giveBack,
    goesBody: goesBody,
    keptWords: keptWords,
    keptReads: keptReads,
    sizeOf: sizeOf
  };
})();
