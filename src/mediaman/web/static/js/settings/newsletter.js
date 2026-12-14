/**
 * settings/newsletter.js — Newsletter settings module.
 *
 * Responsibilities:
 *   - Subscriber list rendering, adds and confirmed removals applied to the
 *     rows in place (GET/POST/DELETE /api/subscribers)
 *   - Add subscriber form (#btn-add-subscriber, #new-subscriber-email)
 *   - Newsletter send panel (#newsletter-send-panel)
 *     - Open/close toggle (#btn-send-newsletter, #btn-cancel-newsletter)
 *     - Recipient checkbox list with Select all / Select none, kept in step with
 *       the subscribers while the panel is open; a list that cannot be read again
 *       stays as it was, and says so (#newsletter-recipient-note)
 *     - Send (#btn-confirm-newsletter, a dialog naming how many people get it,
 *       then POST /api/newsletter/send, which sends in the background; the send is
 *       followed through GET /api/newsletter/send/status and its outcome toasted)
 *
 * Cross-module dependencies:
 *   MM.api  (core/api.js)
 *   MM.dom  (core/dom.js)
 *   window.UIFeedback (confirm dialog, toasts)
 *   MM.settings.rows (settings/rows.js)
 *   MM.settings.integrations.mailFields, .mailOwn, .mailKeys (settings/integrations.js)
 *
 * Exposes:
 *   MM.settings.newsletter.init()
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  MM.settings.newsletter = {

    init: function () {

      var rows = MM.settings.rows;
      var subList = document.getElementById('subscriber-list');

      function showEmpty() {
        if (subList && !subList.querySelector('.sub-row')) {
          subList.replaceChildren(rows.note('No subscribers yet.'));
        }
      }

      function loadSubscribers() {
        return MM.api.get('/api/subscribers')
          .then(function (data) { renderSubscribers(data.subscribers || []); })
          .catch(function () {
            if (subList) subList.replaceChildren(rows.note('Couldn’t load subscribers.', 'err', loadSubscribers));
          });
      }

      function renderSubscribers(subs) {
        if (!subList) return;
        subList.replaceChildren();
        subs.forEach(function (s) { subList.appendChild(buildRow(s)); });
        showEmpty();
      }

      // A new subscriber joins the list as it stands, so nothing else moves.
      function appendNewSubscribers() {
        return MM.api.get('/api/subscribers').then(function (data) {
          if (!subList) return;
          // Each new row goes right after the row the server lists before it.
          var prev = null;
          (data.subscribers || []).forEach(function (s) {
            var existing = subList.querySelector('.sub-row[data-id="' + s.id + '"]');
            if (existing) { prev = existing; return; }
            Array.prototype.forEach.call(subList.querySelectorAll('.fld-sub'), function (m) { m.remove(); });
            var row = buildRow(s);
            subList.insertBefore(row, prev ? prev.nextSibling : subList.firstChild);
            prev = row;
            MM.settings.rows.enter(row);
          });
        });
      }

      function buildRow(s) {
        var row = document.createElement('div');
        row.className = 'sub-row';
        row.dataset.id = String(s.id);

        var av = document.createElement('div');
        av.className = 'av';
        av.textContent = (s.email || '?').charAt(0).toUpperCase();
        row.appendChild(av);

        var em = document.createElement('div');
        em.className = 'em';
        em.textContent = s.email;
        row.appendChild(em);

        var stat = document.createElement('span');
        stat.className = 'sub-stat' + (s.active ? ' active' : '');
        stat.textContent = s.active ? 'Active' : 'Unsubscribed';
        row.appendChild(stat);

        var rm = document.createElement('button');
        rm.type = 'button';
        rm.className = 'link-danger';
        rm.textContent = 'Remove';
        rm.setAttribute('aria-label', 'Remove: ' + s.email);
        rm.addEventListener('click', function () { removeSubscriber(s, row, rm); });
        row.appendChild(rm);
        return row;
      }

      function removeSubscriber(s, row, btn) {
        rows.holdFocus(btn);
        window.UIFeedback.confirm({
          title: 'Remove ' + s.email + '?',
          body: s.active
            ? 'They stop getting the weekly email. You can add them again later.'
            : 'They have unsubscribed. Removing them forgets that, so the address could be added again.',
          confirmLabel: 'Remove',
          confirmVariant: 'danger',
        }).then(function (ok) {
          if (!ok) return;
          btn.disabled = true;
          btn.textContent = 'Removing…';
          btn.setAttribute('aria-label', 'Removing…: ' + s.email);
          MM.api.delete('/api/subscribers/' + s.id)
            .then(function () {
              MM.settings.rows.leave(row, {
                focusSelector: '.link-danger',
                fallback: addSubInp,
                done: showEmpty,
              });
              window.UIFeedback.success('Removed ' + s.email);
              refreshRecipients();
            })
            .catch(function (err) {
              var keepFocus = MM.dom.focusStillIn(btn);
              btn.disabled = false;
              btn.textContent = 'Remove';
              btn.setAttribute('aria-label', 'Remove: ' + s.email);
              if (keepFocus) btn.focus({ preventScroll: true });
              window.UIFeedback.error(MM.api.messageOf(err, "Couldn’t remove subscriber."));
            });
        });
      }

      var addSubBtn = document.getElementById('btn-add-subscriber');
      var addSubInp = document.getElementById('new-subscriber-email');

      var addSubLabel = addSubBtn ? addSubBtn.textContent : '';
      var addingSubscriber = false;

      // A refusal stands under the field until it is edited or tried again, as in the Users form.
      var addSubNote = null;
      function clearAddSubError() {
        if (addSubNote) addSubNote.remove();
        addSubNote = null;
        addSubInp.removeAttribute('aria-invalid');
        addSubInp.removeAttribute('aria-describedby');
      }
      function addSubError(text) {
        clearAddSubError();
        addSubNote = rows.note(text, 'err');
        addSubNote.id = 'new-subscriber-note';
        addSubNote.setAttribute('role', 'alert');
        var box = addSubInp.parentNode;
        box.parentNode.insertBefore(addSubNote, box.nextSibling);
        addSubInp.setAttribute('aria-invalid', 'true');
        addSubInp.setAttribute('aria-describedby', addSubNote.id);
      }

      function submitSubscriber() {
        if (!addSubInp || addingSubscriber) return;
        var email = addSubInp.value.trim();
        if (!email) {
          addSubError('Type an email address to add.');
          addSubInp.focus();
          return;
        }
        clearAddSubError();
        addingSubscriber = true;
        if (addSubBtn) { addSubBtn.disabled = true; addSubBtn.textContent = 'Adding…'; }
        // The endpoint takes form-urlencoded (FastAPI ``Form(...)``) so
        // we use postForm rather than post (which sends JSON).
        MM.api.postForm('/api/subscribers', { email: email })
          .then(function () {
            addSubInp.value = '';
            refreshRecipients();
            return appendNewSubscribers().catch(appendNewSubscribers).catch(function () {
              window.UIFeedback.error('Added ' + email + ', but the list couldn’t be updated. Reload to see them.');
            });
          })
          .catch(function (err) {
            addSubError(MM.api.messageOf(err, "Couldn’t add subscriber."));
          })
          .then(function () {
            addingSubscriber = false;
            if (!addSubBtn) return;
            // Disabling the focused button drops focus to the body; give it back unless the person moved on.
            var keepFocus = MM.dom.focusStillIn(addSubBtn);
            addSubBtn.disabled = false; addSubBtn.textContent = addSubLabel;
            if (keepFocus) addSubBtn.focus({ preventScroll: true });
          });
      }

      if (addSubBtn) addSubBtn.addEventListener('click', function () {
        rows.holdFocus(addSubBtn);
        submitSubscriber();
      });
      if (addSubInp) addSubInp.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); submitSubscriber(); }
      });
      if (addSubInp) addSubInp.addEventListener('input', clearAddSubError);

      var newsletterPanel   = document.getElementById('newsletter-send-panel');
      var btnSendNL         = document.getElementById('btn-send-newsletter');
      var btnCancelNL       = document.getElementById('btn-cancel-newsletter');
      var btnConfirmNL      = document.getElementById('btn-confirm-newsletter');
      var newsletterStatus  = document.getElementById('newsletter-send-status');

      function clearStatus() {
        if (!newsletterStatus) return;
        newsletterStatus.textContent = '';
        newsletterStatus.className = 'inline-form-msg';
      }

      function paintToggle(open) {
        if (!btnSendNL) return;
        btnSendNL.textContent = open ? 'Close' : 'Select recipients';
        btnSendNL.setAttribute('aria-expanded', open ? 'true' : 'false');
      }
      if (btnSendNL && newsletterPanel) {
        btnSendNL.setAttribute('aria-controls', newsletterPanel.id);
        paintToggle(false);
      }

      function openNewsletter() {
        if (!newsletterPanel) return;
        rows.openInView(newsletterPanel);
        paintToggle(true);
        noteBaseUrl();
        openRecipients();
      }
      function closeNewsletter() {
        if (!newsletterPanel) return;
        paintToggle(false);
        rows.close(newsletterPanel, clearStatus);
      }

      // A send needs Email, from the provider chosen, and a Base URL; say what is missing in
      // the words the server answers with, or that a change waits for Save Settings.
      function field(id) { return document.getElementById(id); }
      function fieldText(id) { var f = field(id); return f ? f.value : ''; }
      function mailFields() {
        return MM.settings.integrations.mailFields(fieldText).map(field);
      }
      var baseUrlField = field('base_url');
      var baseNote = document.getElementById('newsletter-base-note');
      function setupNeeds() {
        var needs = [];
        var setupFields = MM.settings.integrations.mailOwn(fieldText).map(field).concat([baseUrlField]);
        if (mailFields().some(function (f) { return f && !f.value.trim(); })) {
          needs.push('set up Email under Integrations');
        }
        var url = baseUrlField ? baseUrlField.value.trim() : '';
        if (baseUrlField && !url) needs.push('set Base URL under General & Schedule');
        else if (url && !/^https?:\/\//i.test(url)) needs.push('make Base URL start with http:// or https://');
        if (needs.length) {
          var text = needs.join(' and ') + ' first';
          return text.charAt(0).toUpperCase() + text.slice(1);
        }
        var sb = MM.settings.savebar;
        var unsaved = sb && sb.isEdited && setupFields.some(function (f) { return f && sb.isEdited(f); });
        return unsaved ? 'Save Settings first, so the new email or Base URL settings are used' : '';
      }
      function noteBaseUrl() {
        if (!baseNote) return;
        baseNote.replaceChildren();
        var text = setupNeeds();
        if (!text) return;
        var msg = rows.note(text, 'err');
        baseNote.appendChild(msg);
      }
      // The save bar calls this when a save has stored the settings the note was waiting on.
      MM.settings.newsletter.settingsSaved = noteBaseUrl;

      // A changed setting makes the last answer stale. A save happens away from the panel, so the
      // note is read again when the person comes back to it.
      MM.settings.integrations.mailKeys.concat(['base_url']).map(field).forEach(function (f) {
        if (!f) return;
        f.addEventListener(f.tagName === 'SELECT' ? 'change' : 'input', function () { noteBaseUrl(); clearUnlessSending(); });
      });

      // A panel that is sending cannot be closed from its own buttons.
      function sending() { return !!(btnConfirmNL && btnConfirmNL.disabled); }
      if (btnSendNL) btnSendNL.addEventListener('click', function () {
        if (sending()) return;
        rows.holdFocus(btnSendNL);
        rows.isOpen(newsletterPanel) ? closeNewsletter() : openNewsletter();
      });
      if (btnCancelNL) btnCancelNL.addEventListener('click', function () {
        if (sending()) return;
        closeNewsletter();
        if (btnSendNL) btnSendNL.focus();
      });
      // Escape shuts the panel from inside it, and from the button that opened it.
      function escapeCloses(e) {
        if (e.key !== 'Escape' || sending() || !rows.isOpen(newsletterPanel)) return;
        closeNewsletter();
        if (btnSendNL) btnSendNL.focus();
      }
      if (newsletterPanel) newsletterPanel.addEventListener('keydown', escapeCloses);
      if (btnSendNL && newsletterPanel) btnSendNL.addEventListener('keydown', escapeCloses);
      // A changed choice of recipients makes the last message stale, unless a send is under way.
      function clearUnlessSending() { if (!sending()) clearStatus(); }
      if (newsletterPanel) newsletterPanel.addEventListener('change', clearUnlessSending);
      if (newsletterPanel) ['focusin', 'pointerdown'].forEach(function (type) {
        newsletterPanel.addEventListener(type, function () { if (!sending()) noteBaseUrl(); });
      });

      // Fetch-token guards against a race where the user closes and re-opens
      // the panel before the previous /api/subscribers response arrives.
      var _recipientFetchToken = 0;
      var recipientNote = document.getElementById('newsletter-recipient-note');
      var recipientsPainted = false;

      function noteRecipients(text) {
        if (!recipientNote) return;
        recipientNote.replaceChildren();
        if (!text) return;
        var msg = rows.note(text, 'err');
        recipientNote.appendChild(msg);
      }

      function loadRecipients(first) {
        var list = document.getElementById('newsletter-recipient-list');
        if (!list) return;
        var token = ++_recipientFetchToken;
        return MM.api.get('/api/subscribers')
          .then(function (data) {
            // Bail if the user has closed the panel or re-opened it (new fetch).
            if (token !== _recipientFetchToken) return;
            if (!newsletterPanel || !rows.isOpen(newsletterPanel)) return;
            var there = first && rows.inView(newsletterPanel) &&
              (document.activeElement === btnSendNL || MM.dom.focusStillIn(newsletterPanel));
            paintRecipients(list, (data.subscribers || []).filter(function (s) { return s.active; }));
            if (there) rows.bringIntoView(newsletterPanel);
          })
          .catch(function () {
            if (token !== _recipientFetchToken) return;
            if (recipientsPainted) noteRecipients('Couldn’t update this list, so it may be out of date.');
            else list.replaceChildren(rows.note('Couldn’t load recipients.', 'err', function () { return loadRecipients(true); }));
          });
      }

      function openRecipients() {
        var list = document.getElementById('newsletter-recipient-list');
        if (list) list.replaceChildren();
        recipientsPainted = false;
        noteRecipients('');
        loadRecipients(true);
      }

      // The recipients follow the subscribers while the panel is open.
      function refreshRecipients() {
        if (newsletterPanel && rows.isOpen(newsletterPanel)) loadRecipients(false);
      }

      function buildToggles(list) {
        var toggleRow = document.createElement('div');
        toggleRow.className = 'recipient-toggles';
        [['Select all', true], ['Select none', false]].forEach(function (pair) {
          var b = document.createElement('button');
          b.type = 'button';
          b.className = 'btn btn--ghost btn--sm';
          b.textContent = pair[0];
          b.addEventListener('click', function () {
            list.querySelectorAll('input[type="checkbox"]').forEach(function (cb) { cb.checked = pair[1]; });
            clearUnlessSending();
          });
          toggleRow.appendChild(b);
        });
        return toggleRow;
      }

      function buildRecipient(s, checked) {
        var item = document.createElement('div');
        item.className = 'recipient-item';
        var cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.id = 'recipient-' + s.id;
        cb.value = s.email;
        cb.checked = checked;
        var lbl = document.createElement('label');
        lbl.htmlFor = 'recipient-' + s.id;
        lbl.textContent = s.email;
        item.appendChild(cb);
        item.appendChild(lbl);
        return item;
      }

      // Those already listed keep their place, their tick and the focus.
      function paintRecipients(list, subs) {
        recipientsPainted = true;
        noteRecipients('');
        if (!subs.length) {
          var hadFocus = list.contains(document.activeElement);
          list.replaceChildren(rows.note('No active subscribers.'));
          if (hadFocus) btnSendNL.focus({ preventScroll: true });
          return;
        }
        if (!list.querySelector('.recipient-toggles')) list.replaceChildren(buildToggles(list));
        var listed = {};
        var leftOut = false;
        Array.prototype.forEach.call(list.querySelectorAll('.recipient-item'), function (item) {
          var cb = item.querySelector('input');
          listed[cb.id] = item;
          if (!cb.checked) leftOut = true;
        });
        // Once someone is left out, nobody new is put in unasked.
        var before = list.querySelector('.recipient-toggles');
        subs.forEach(function (s) {
          var id = 'recipient-' + s.id;
          var item = listed[id];
          delete listed[id];
          if (!item) {
            item = buildRecipient(s, !leftOut);
            list.insertBefore(item, before.nextSibling);
          }
          before = item;
        });
        Object.keys(listed).forEach(function (id) {
          var item = listed[id];
          var hadFocus = item.contains(document.activeElement);
          var beside = item.nextElementSibling || item.previousElementSibling;
          item.remove();
          if (hadFocus) beside.querySelector('input, button').focus({ preventScroll: true });
        });
        clearUnlessSending();
      }

      // Says how a send went, which the new words may make taller.
      function answer(text, tone) {
        var there = rows.stillAt(newsletterStatus, newsletterPanel);
        newsletterStatus.textContent = text;
        newsletterStatus.className = 'inline-form-msg ' + tone;
        if (there) rows.reveal(newsletterStatus);
      }

      function enableConfirm() {
        var keepFocus = MM.dom.focusStillIn(newsletterPanel);
        btnConfirmNL.disabled = false;
        if (keepFocus) btnConfirmNL.focus({ preventScroll: true });
      }

      var asking = false;
      if (btnConfirmNL) btnConfirmNL.addEventListener('click', function () {
        var list = document.getElementById('newsletter-recipient-list');
        var recipients = [];
        list.querySelectorAll('input[type="checkbox"]:checked').forEach(function (cb) { recipients.push(cb.value); });
        rows.holdFocus(btnConfirmNL, newsletterPanel);
        if (!recipients.length) {
          newsletterStatus.textContent = 'Select at least one recipient';
          newsletterStatus.className = 'inline-form-msg err';
          rows.reveal(newsletterStatus);
          return;
        }
        if (asking) return;
        asking = true;
        window.UIFeedback.confirm({
          title: 'Send the weekly email to ' + recipients.length + (recipients.length === 1 ? ' person?' : ' people?'),
          body: 'It goes out now. The scheduled weekly email is still sent as usual.',
          confirmLabel: 'Send weekly email',
        }).then(function (ok) {
          asking = false;
          if (ok) sendNewsletter(recipients);
        });
      });

      // The server sends in the background: its answer says a send is under way, and the
      // status read says how it went once it is over.
      var POLL_MS = 1500;
      var MAX_FAILURES = 4;
      var STATUS_URL = '/api/newsletter/send/status';

      // The server puts the send in History as it starts, so the time it began finds it there.
      function lostSince(at) {
        var when = at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        return 'A send started at ' + when + '. Check History before sending again.';
      }

      // Resolves with the send's outcome; once the send is accepted, losing track of it is never
      // put as "try again", which could mail everyone twice.
      // An older server names no send; its status read then follows the latest one.
      function followSend(sendId) {
        var url = sendId ? STATUS_URL + '?send_id=' + encodeURIComponent(sendId) : STATUS_URL;
        var failures = 0;
        var LOST = lostSince(new Date());
        return new Promise(function (resolve) {
          function tick() {
            MM.api.get(url).then(function (st) {
              failures = 0;
              if (st.status === 'running') { setTimeout(tick, POLL_MS); return; }
              resolve(st.status === 'done' && st.result ? st.result : { ok: false, message: LOST });
            }, function (err) {
              failures += 1;
              if (failures < MAX_FAILURES) { setTimeout(tick, POLL_MS * failures); return; }
              resolve({ ok: false, message: MM.api.messageOf(err, LOST) });
            });
          }
          setTimeout(tick, POLL_MS);
        });
      }

      function failed(said) {
        btnConfirmNL.textContent = 'Send weekly email';
        // The note above the buttons already says it: say it once, where it was.
        if (said === setupNeeds()) { clearStatus(); noteBaseUrl(); return; }
        answer(said, 'err');
        window.UIFeedback.error(said);
        noteBaseUrl();
      }

      function told(data) {
        enableConfirm();
        var sentTo = data.sent_to;
        if (data.ok === false || typeof sentTo !== 'number') {
          failed(data.message || 'Couldn’t send. Try again.');
        } else if (sentTo === 0) {
          btnConfirmNL.textContent = 'Send weekly email';
          clearStatus();
          window.UIFeedback.toast(data.message || 'Nothing to send');
        } else if (data.failed) {
          failed('Sent to ' + sentTo + ' of ' + (sentTo + data.failed) + ' (' + data.failed + ' failed)');
        } else {
          btnConfirmNL.textContent = 'Sent ✓';
          clearStatus();
          window.UIFeedback.success('Sent to ' + sentTo + ' recipient' + (sentTo !== 1 ? 's' : ''));
          setTimeout(function () { btnConfirmNL.textContent = 'Send weekly email'; }, 2400);
        }
      }

      function sendNewsletter(recipients) {
        btnConfirmNL.disabled = true;
        btnConfirmNL.textContent = 'Sending…';
        newsletterStatus.textContent = '';
        rows.reveal(newsletterStatus);
        MM.api.post('/api/newsletter/send', { recipients: recipients })
          .then(function (data) {
            return data.status === 'started' ? followSend(data.send_id) : data;
          })
          .then(told, function (err) {
            enableConfirm();
            failed(MM.api.messageOf(err, 'Couldn’t send. Try again.'));
          });
      }

      loadSubscribers();
    },
  };

})();
