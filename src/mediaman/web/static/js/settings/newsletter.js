/**
 * settings/newsletter.js — the Weekly email card in Settings > Users: who gets it, guests, Send now.
 *
 * Responsibilities:
 *   - Subscriber list rendering, adds and confirmed removals applied to the
 *     rows in place (GET/POST/DELETE /api/subscribers)
 *   - Add subscriber form (#btn-add-subscriber, #new-subscriber-email)
 *   - Summary of who gets the next one, from the same read of /api/subscribers
   - Send panel (#newsletter-send-panel): users who get it, users who turned it off (shown, not
     pickable), then guests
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
          subList.replaceChildren(rows.note('No guests yet. Users with an email already get it.'));
        }
      }

      var summary = document.getElementById('newsletter-summary');
      function plural(n, one, many) { return n + ' ' + (n === 1 ? one : many); }
      // Who gets the next weekly email: users with an address who haven't turned it off, and guests.
      function paintSummary(data) {
        if (!summary) return;
        var who = data.recipients || [];
        var users = who.filter(function (r) { return r.username; }).length;
        var guests = who.length - users;
        summary.textContent = !who.length
          ? 'Nobody gets the weekly email yet.'
          : (who.length === 1 ? '1 person gets' : who.length + ' people get') + ' the weekly email: ' +
            (users ? users : 'none') + ' with an account, ' + (guests ? plural(guests, 'guest', 'guests') : 'no guests') + '.';
      }

      function loadSubscribers() {
        return MM.api.get('/api/subscribers')
          .then(function (data) { paintSummary(data); renderSubscribers(data.subscribers || []); })
          .catch(function () {
            if (subList) subList.replaceChildren(rows.note('Couldn’t load guests.', 'err', loadSubscribers));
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
          paintSummary(data);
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
              refreshPeople();
            })
            .catch(function (err) {
              var keepFocus = MM.dom.focusStillIn(btn);
              btn.disabled = false;
              btn.textContent = 'Remove';
              btn.setAttribute('aria-label', 'Remove: ' + s.email);
              if (keepFocus) btn.focus({ preventScroll: true });
              window.UIFeedback.error(MM.api.messageOf(err, "Couldn’t remove the guest."));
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
            addSubError(err && err.error === 'is_user'
              ? 'That address belongs to a user in the list above. They already get the weekly email unless they turned it off.'
              : MM.api.messageOf(err, "Couldn’t add the guest."));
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

      // Send now keeps its name open, as Add user does: Cancel inside is the panel's one dismiss.
      function paintToggle(open) {
        if (!btnSendNL) return;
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
            paintSummary(data);
            paintRecipients(list, data);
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
      // Anything that changes who gets the email keeps the summary and an open panel in step.
      function refreshPeople() {
        if (newsletterPanel && rows.isOpen(newsletterPanel)) { loadRecipients(false); return; }
        MM.api.get('/api/subscribers').then(paintSummary, function () {});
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
            // A user who turned it off cannot be picked.
            list.querySelectorAll('input[type="checkbox"]').forEach(function (cb) { if (!cb.disabled) cb.checked = pair[1]; });
            clearUnlessSending();
          });
          toggleRow.appendChild(b);
        });
        return toggleRow;
      }

      // key: the row's id; name: the username under a user's address, empty for a guest.
      function buildRecipient(r, checked) {
        var item = document.createElement('div');
        item.className = 'recipient-item';
        item.dataset.key = r.key;
        var cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.id = 'recipient-' + r.key.replace(/[^\w-]/g, '_');
        cb.value = r.email;
        cb.checked = r.off ? false : checked;
        cb.disabled = !!r.off;
        var lbl = document.createElement('label');
        lbl.htmlFor = cb.id;
        lbl.textContent = r.email;
        if (r.username) {
          var who = document.createElement('small');
          who.className = 'recipient-who';
          who.textContent = r.username;
          lbl.appendChild(who);
        }
        item.appendChild(cb);
        item.appendChild(lbl);
        if (r.off) {
          var tag = document.createElement('span');
          tag.className = 'recipient-off';
          tag.textContent = 'Turned off';
          item.appendChild(tag);
        }
        return item;
      }

      function heading(text) {
        var h = document.createElement('div');
        h.className = 'recipient-group';
        h.textContent = text;
        return h;
      }

      // Users first, then guests. Those already listed keep their place, their tick and the focus.
      function paintRecipients(list, data) {
        recipientsPainted = true;
        noteRecipients('');
        var users = [];
        var guests = [];
        (data.recipients || []).forEach(function (r) {
          (r.username ? users : guests).push({ key: (r.username ? 'u-' : 'g-') + r.email.toLowerCase(), email: r.email, username: r.username });
        });
        (data.turned_off || []).forEach(function (r) {
          users.push({ key: 'u-' + r.email.toLowerCase(), email: r.email, username: r.username, off: true });
        });
        users.sort(function (x, y) { return x.username < y.username ? -1 : x.username > y.username ? 1 : 0; });
        if (!users.length && !guests.length) {
          var hadFocus = list.contains(document.activeElement);
          list.replaceChildren(rows.note('Nobody gets the weekly email yet.'));
          if (hadFocus) btnSendNL.focus({ preventScroll: true });
          return;
        }
        if (!list.querySelector('.recipient-toggles')) list.replaceChildren(buildToggles(list));
        var listed = {};
        var leftOut = false;
        Array.prototype.forEach.call(list.querySelectorAll('.recipient-item'), function (item) {
          var cb = item.querySelector('input');
          listed[item.dataset.key] = item;
          if (!cb.checked && !cb.disabled) leftOut = true;
        });
        // Once someone is left out, nobody new is put in unasked.
        var before = list.querySelector('.recipient-toggles');
        function place(group, label) {
          Array.prototype.forEach.call(list.querySelectorAll('.recipient-group[data-for="' + label + '"]'), function (h) { h.remove(); });
          if (!group.length) return;
          var head = heading(label);
          head.dataset.for = label;
          list.insertBefore(head, before.nextSibling);
          before = head;
          group.forEach(function (r) {
            var item = listed[r.key];
            delete listed[r.key];
            if (item) {
              var cb = item.querySelector('input');
              if (!!r.off !== cb.disabled) { var fresh = buildRecipient(r, !leftOut); item.replaceWith(fresh); item = fresh; }
              else if (item.previousElementSibling !== before) list.insertBefore(item, before.nextSibling);
            } else {
              item = buildRecipient(r, !leftOut);
              list.insertBefore(item, before.nextSibling);
            }
            before = item;
          });
        }
        place(users, 'Users');
        place(guests, 'Guests');
        Object.keys(listed).forEach(function (key) {
          var item = listed[key];
          var hadFocus = item.contains(document.activeElement);
          var beside = item.nextElementSibling || item.previousElementSibling;
          item.remove();
          if (hadFocus && beside) (beside.querySelector('input, button') || btnSendNL).focus({ preventScroll: true });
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
