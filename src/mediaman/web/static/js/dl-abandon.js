// The confirm dialog of the downloads panel's Abandon (dl-panel.js): MM.dlAbandon.open(button)
// reads what it is of from the button's data-* and sends the abandon once confirmed.
//
// Requires: core/api.js (MM.api), core/dom.js (MM.dom), core/modal.js (MM.modal).

(function () {
  'use strict';

  var modal = document.getElementById('abandon-modal');
  if (!modal) return;

  var titleEl     = document.getElementById('abandon-modal-title');
  var copyEl      = document.getElementById('abandon-modal-copy');
  var listEl      = document.getElementById('abandon-season-list');
  var confirmBtn  = MM.dom.q('[data-abandon-confirm]', modal);
  var confirmLabel = MM.dom.q('[data-confirm-label]', confirmBtn);
  var spin = confirmBtn.querySelector('[data-confirm-spin]');
  /* What it is of: its poster, its name and how long it has been looked for. */
  var who = document.getElementById('abandon-modal-who');

  var inflight = {};   // dlId -> true while its abandon request runs
  var current = null;  // { dlId, kind, title, stuckSeasons, trigger, and gone once done }
  var letGo = null;    // gives the page back once the dialog has closed

  /* setupDetail owns the display/aria-hidden lifecycle and registers with
     ModalA11y, which supplies the focus trap, ESC and focus return to the
     opener. */
  var _abandonModal = MM.modal.setupDetail(modal, {
    manageBodyOverflow: false, /* _ui_feedback.css holds the page */
    closeSelectors: ['[data-abandon-cancel]'],
    onClose: function () {
      var was = current;
      current = null;
      if (letGo) { letGo(); letGo = null; }
      /* The focus goes back to the button that opened this; a poll may have taken it away. */
      setTimeout(function () {
        var active = document.activeElement;
        if (!current && was && (was.gone || !active || active === document.body || modal.contains(active))) refocus(was);
      }, 0);
    },
  });

  function shown(node) {
    return !!node && node.isConnected && node.getClientRects().length > 0 && !node.closest('[inert]');
  }

  /* The button that opened the dialog, or the one a poll has drawn in its place; once what it
     was of is gone, the downloads pill, else the panel it was in. */
  function refocus(was) {
    var id = was.trigger.getAttribute('data-dl-id');
    var again = Array.prototype.filter.call(document.querySelectorAll('[data-dl-id]'), function (node) {
      return node.getAttribute('data-dl-id') === id;
    });
    var to = (was.gone ? [] : [was.trigger].concat(again))
      .concat([document.querySelector('.dl-chip'), document.querySelector('.dl-pop__panel')])
      .filter(shown)[0];
    if (to) to.focus({ preventScroll: true });
  }

  function open(trigger) {
    var dlId = trigger.dataset.dlId;
    var kind = trigger.dataset.kind || 'movie';
    var title = trigger.dataset.title || '';
    var stuck = [];
    try {
      stuck = JSON.parse(trigger.dataset.stuckSeasons || '[]');
    } catch (e) { stuck = []; }

    // A download held for want of room is stopped as it stands: it is not searched for.
    var held = trigger.hasAttribute('data-held');
    current = { dlId: dlId, kind: kind, title: title, stuckSeasons: stuck, trigger: trigger, held: held };

    // Where the dialog names it above, its heading need not.
    var named = !!who && !!title;
    if (who) {
      who.hidden = !named;
      var pic = who.querySelector('.abandon-who__pic');
      var poster = /^\/(?![\/\\])\S*$/.test(trigger.dataset.poster || '') ? trigger.dataset.poster : ''; // only mediaman's own
      pic.replaceChildren();
      // With no picture, or one that fails (broken-poster.js), the tinted stand-in of its kind (_watch.css).
      pic.setAttribute('data-tint', trigger.dataset.hue || '0');
      pic.toggleAttribute('data-tv', kind === 'series');
      pic.toggleAttribute('data-noart', !poster);
      if (poster) {
        var img = document.createElement('img');
        img.setAttribute('alt', '');
        img.setAttribute('data-broken-on-error', '');
        img.setAttribute('src', poster);
        pic.appendChild(img);
      }
      who.querySelector('.abandon-who__name').textContent = title;
      var fact = who.querySelector('.abandon-who__fact');
      fact.textContent = trigger.dataset.fact || '';
      fact.hidden = !fact.textContent;
    }
    if (held) titleEl.textContent = named ? 'Stop this download?' : 'Stop downloading ' + title + '?';
    else titleEl.textContent = named ? 'Abandon the search?' : 'Abandon search for ' + title + '?';

    listEl.replaceChildren();

    if (!isPicker()) {
      copyEl.textContent = (held
        ? 'mediaman drops this download and stops looking for it. Nothing in your library is deleted. '
        : 'mediaman stops searching for it. Nothing is deleted from disk. ') +
        'Ask for it again any time.';
      listEl.hidden = true;
    } else {
      copyEl.textContent =
        'Pick which seasons to stop chasing. Already-downloaded seasons ' +
        'stay put — only the seasons you tick are no longer searched for.';
      listEl.hidden = false;
      stuck.forEach(function (s) { listEl.appendChild(buildSeasonRow(s)); });
    }
    showConfirmState();

    if (!letGo) letGo = MM.dom.holdPage();
    _abandonModal.open();
  }

  function buildSeasonRow(s) {
    var missing = s.missing_episodes || 0;
    /* Only what is being searched for in vain is ticked to begin with. */
    var on = missing > 0 && s.number !== 0;
    var row = document.createElement('div');
    row.className = 'setg-row';
    row.dataset.seasonRow = '';
    row.dataset.season = String(s.number);

    var left = document.createElement('div');
    var lbl = document.createElement('div');
    lbl.className = 'setg-row-lbl';
    lbl.id = 'abandon-season-lbl-' + s.number;
    lbl.textContent = s.number === 0 ? 'Specials' : 'Season ' + s.number;
    var sub = document.createElement('div');
    sub.className = 'setg-row-sub';
    sub.textContent = missing === 0 && s.aired === false
      ? 'Not aired yet'
      : (missing || 'No') + ' missing episode' + (missing === 1 ? '' : 's');
    left.appendChild(lbl);
    left.appendChild(sub);

    var right = document.createElement('div');
    var tog = document.createElement('span');
    tog.className = on ? 'tog on' : 'tog';
    tog.setAttribute('role', 'switch');
    tog.setAttribute('tabindex', '0');
    tog.setAttribute('aria-checked', on ? 'true' : 'false');
    tog.setAttribute('aria-labelledby', lbl.id);
    function flip() {
      if (isBusy()) return;
      tog.classList.toggle('on');
      tog.setAttribute(
        'aria-checked',
        tog.classList.contains('on') ? 'true' : 'false'
      );
      showConfirmState();
    }
    tog.addEventListener('click', flip);
    tog.addEventListener('keydown', function (e) {
      if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); flip(); }
    });
    right.appendChild(tog);

    row.appendChild(left);
    row.appendChild(right);
    return row;
  }

  function close() { _abandonModal.close(); }

  function selectedSeasons() {
    return Array.from(listEl.querySelectorAll('[data-season-row]'))
      .filter(function (row) {
        return row.querySelector('.tog').classList.contains('on');
      })
      .map(function (row) { return parseInt(row.dataset.season, 10); });
  }

  function isBusy() { return !!(current && inflight[current.dlId]); }

  /* One season still to air is not what is being searched for in vain: it is asked about,
     never sent as if it had been picked. */
  function needsPicker(stuck) {
    return stuck.length > 1 ||
      (stuck.length === 1 && !stuck[0].missing_episodes && stuck[0].aired === false);
  }

  function isPicker() {
    return !current.held && current.kind === 'series' && needsPicker(current.stuckSeasons);
  }

  /* The button and the season switches follow the current selection and
     whether this item has a request running. */
  function showConfirmState() {
    if (!current) return;
    var busy = isBusy();
    if (spin) spin.hidden = !busy;
    Array.from(listEl.querySelectorAll('.tog')).forEach(function (tog) {
      tog.setAttribute('aria-disabled', busy ? 'true' : 'false');
      tog.setAttribute('tabindex', busy ? '-1' : '0');
    });
    if (busy) {
      confirmLabel.textContent = current.held ? 'Stopping…' : 'Abandoning…';
      confirmBtn.setAttribute('aria-disabled', 'true');
    } else if (isPicker()) {
      var n = selectedSeasons().length;
      confirmLabel.textContent = n === 0 ? 'Abandon' :
        'Abandon ' + n + ' season' + (n === 1 ? '' : 's');
      confirmBtn.setAttribute('aria-disabled', n === 0 ? 'true' : 'false');
    } else {
      confirmLabel.textContent = current.held ? 'Stop download' : 'Abandon search';
      confirmBtn.setAttribute('aria-disabled', 'false');
    }
  }

  /* Safari gives a button that is clicked no focus: without it here and where the dialog
     is opened, the focus would stay or come back on the page behind. */
  function doConfirm() {
    confirmBtn.focus();
    if (!current || isBusy()) return;
    if (confirmBtn.getAttribute('aria-disabled') === 'true') return;

    var seasons = [];
    if (current.kind === 'series') {
      seasons = isPicker() ? selectedSeasons()
        : current.stuckSeasons.map(function (s) { return s.number; });
    }

    var dlId = current.dlId;
    var title = current.title;
    var held = current.held;
    var message = held ? 'Stopped ' + title
      : 'Stopped searching for ' + (isPicker() ? seasons.length + ' season' + (seasons.length === 1 ? '' : 's') + ' of ' : '') + title;
    inflight[dlId] = true;
    showConfirmState();

    /* The dialog may be closed or reopened for another item while the request
       runs, so only touch it when it still shows this item. */
    var showsThis = function () { return current && current.dlId === dlId; };
    var endpoint = '/api/downloads/' + encodeURIComponent(dlId) + '/abandon';
    function finish(text, variant) {
      if (showsThis()) {
        current.gone = true;
        close();
      }
      document.dispatchEvent(new CustomEvent('mediaman:downloads:refresh'));
      window.UIFeedback.toast(text, { variant: variant });
    }
    MM.api.post(endpoint, { seasons: seasons })
      .then(function () {
        delete inflight[dlId];
        finish(message, 'success');
      })
      .catch(function (err) {
        delete inflight[dlId];
        if (err.status === 404) { finish('Already gone: ' + title, 'info'); return; }
        // Refused as it has started downloading, or stopped searching: the refresh shows which.
        if (err.status === 409) { finish(title + (held ? ' has changed. Look again.' : ' is no longer stuck searching.'), 'info'); return; }
        if (showsThis()) showConfirmState();
        window.UIFeedback.error(MM.api.messageOf(err, 'Couldn’t abandon. Try again.'));
      });
  }

  confirmBtn.addEventListener('click', doConfirm);

  window.MM.dlAbandon = {
    open: function (trigger) {
      trigger.focus();
      open(trigger);
    }
  };

  /* The pill asks again at once after an abandon, without waiting for its next poll. */
  document.addEventListener('mediaman:downloads:refresh', function () {
    document.dispatchEvent(new CustomEvent('mediaman:poll:now'));
  });
}());
