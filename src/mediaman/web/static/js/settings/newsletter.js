/**
 * settings/newsletter.js — the weekly email in Settings > Email: when the next one goes, who gets
 * it, Send now.
 *
 * Responsibilities:
 *   - The top card: the date of the next one, or what email still lacks, from what is saved
 *   - Who gets it: everyone (GET /api/users) against those who get it and those who turned it off
 *     (GET /api/subscribers)
 *   - "Sent with": headed by the provider saved, open while it is not set up
 *   - Send panel (#newsletter-send-panel): users with an email by name, those who turned it
 *     off shown but not pickable
 *     - Open/close toggle (#btn-send-newsletter, #btn-cancel-newsletter)
 *     - Recipient checkbox list with Select all / Select none, read again each time the
 *       panel opens; a list that cannot be read says so, with Try again
 *     - Send (#btn-confirm-newsletter, a dialog naming how many people get it,
 *       then POST /api/newsletter/send, which sends in the background; the send is
 *       followed through GET /api/newsletter/send/status and its outcome toasted)
 *     - When the last one went and to how many (GET /api/newsletter/last)
 *
 * Cross-module dependencies:
 *   MM.api  (core/api.js)
 *   MM.dom  (core/dom.js)
 *   window.UIFeedback (confirm dialog, toasts)
 *   MM.settings.rows (settings/rows.js)
 *   MM.settings.integrations.mailFields, .mailOwn, .mailKeys (settings/integrations.js)
 *   MM.settings.savebar.savedValue, .isEdited
 *
 * Tells: mm:email-standing on document, when what standing() returns changes
 *
 * Exposes:
 *   MM.settings.newsletter.init()
 *   MM.settings.newsletter.follow(values) — called by general.js with the settings as saved
 *   MM.settings.newsletter.refresh(sent) — called by general.js after a save or Discard
 *   MM.settings.newsletter.standing() — { lacks, day, date, time, people }
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var DAYS = { mon: 'Monday', tue: 'Tuesday', wed: 'Wednesday', thu: 'Thursday', fri: 'Friday', sat: 'Saturday', sun: 'Sunday' };
  var WEEKDAYS = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'];
  var PROVIDERS = { mailgun: 'Mailgun', ses: 'Amazon SES', smtp: 'SMTP' };

  // The schedule as the server has it; a blank day means no weekly email is scheduled.
  var SCHEDULE = { scan_day: '', scan_time: '', scan_timezone: '' };
  var people = null; // how many get it; null until read
  var told = '';

  // A value that is absent was not sent; a blank one is the server's answer.
  function setSchedule(values) {
    Object.keys(SCHEDULE).forEach(function (key) {
      if (values[key] !== undefined && values[key] !== null) SCHEDULE[key] = values[key];
    });
  }

  // The day of the next weekly email, by the clock of its own timezone, as midnight UTC of that
  // date; null where it cannot be told.
  function nextDay(day, time, zone) {
    var at = /^(\d{1,2}):(\d{2})/.exec(time);
    var index = WEEKDAYS.indexOf(String(day).trim().toLowerCase());
    if (!at || index === -1) return null;
    try {
      var now = {};
      new Intl.DateTimeFormat('en-GB', {
        timeZone: zone || 'UTC', year: 'numeric', month: 'numeric', day: 'numeric',
        hour: 'numeric', minute: 'numeric', hourCycle: 'h23',
      }).formatToParts(new Date()).forEach(function (part) { now[part.type] = parseInt(part.value, 10); });
      var today = Date.UTC(now.year, now.month - 1, now.day);
      var ahead = (index - new Date(today).getUTCDay() + 7) % 7;
      if (ahead === 0 && now.hour * 60 + now.minute >= Number(at[1]) * 60 + Number(at[2])) ahead = 7;
      return new Date(today + ahead * 86400000);
    } catch (_err) {
      return null;
    }
  }

  function saved(id) {
    var sb = MM.settings.savebar;
    var value = sb && sb.savedValue ? sb.savedValue(id) : undefined;
    if (value === undefined) {
      var el = document.getElementById(id);
      value = el ? el.value : '';
    }
    return String(value || '').trim();
  }

  // What the weekly email still lacks to be sent, as { to, say }, or null.
  function mailLacks() {
    var integrations = MM.settings.integrations;
    if (!integrations) return null;
    // The provider's own settings first: the Web address alone sends nothing.
    if (!integrations.mailFields(saved).every(saved)) return { to: '#intg-email', say: 'Set up email' };
    return saved('base_url') ? null : { to: '#setg-connections', say: 'Add a Web address' };
  }

  function standing() {
    var tokens = String(SCHEDULE.scan_day).split(',').map(function (t) { return t.trim(); }).filter(Boolean);
    var names = tokens.map(function (t) { return DAYS[t.toLowerCase()] || t; });
    // Several days are named short.
    var day = names.length > 1 ? names.map(function (n) { return n.slice(0, 3); }).join(', ') : names[0] || '';
    var next = names.length === 1 ? nextDay(tokens[0], SCHEDULE.scan_time, SCHEDULE.scan_timezone) : null;
    var date = next ? next.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' }).replace(' ', '\u00a0') : '';
    return { lacks: mailLacks(), day: day, date: date, time: SCHEDULE.scan_time, people: people };
  }

  function byId(id) { return document.getElementById(id); }

  function paintHeading(now) {
    var head = byId('newsletter-next');
    if (!head) return;
    var next = now.date ? nextDay(SCHEDULE.scan_day, SCHEDULE.scan_time, SCHEDULE.scan_timezone) : null;
    if (now.lacks) head.textContent = 'Not set up';
    else if (!now.day) head.textContent = 'Not scheduled';
    else {
      var long = next && next.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long', timeZone: 'UTC' });
      head.textContent = (long ? long.replace(',', '') : now.day) + ', ' + now.time;
    }
    var waits = byId('newsletter-lacks');
    if (waits) {
      waits.hidden = !now.lacks;
      waits.replaceChildren();
      if (now.lacks) {
        var link = document.createElement('a');
        link.href = now.lacks.to;
        link.setAttribute('href', now.lacks.to);
        link.textContent = now.lacks.say;
        waits.appendChild(link);
        waits.appendChild(document.createTextNode(' to send it.'));
      }
    }
    var goes = byId('newsletter-goes');
    if (goes) goes.hidden = !!now.lacks;
    var mark = byId('newsletter-mark');
    if (mark) {
      var off = !!now.lacks || !now.day;
      mark.classList.toggle('is-none', off);
      var tick = mark.querySelector('i');
      if (tick) tick.hidden = off;
    }
  }

  // The "Sent with" card is named by the provider saved, and the address row says the saved one.
  function paintSentWith() {
    var card = byId('intg-email');
    var title = card && card.querySelector('.intg-fold');
    var provider = PROVIDERS.hasOwnProperty(saved('mail_provider')) ? saved('mail_provider') : 'mailgun';
    if (title && title.textContent.trim() !== PROVIDERS[provider]) title.textContent = PROVIDERS[provider];
    var sub = byId('intg-sub-email');
    if (sub) {
      var from = saved(provider + '_from_address');
      sub.textContent = from
        ? 'From ' + from + '. Also sends word that a download is ready, and deletion notices.'
        : 'Sends the weekly email, word that a download is ready, and deletion notices.';
    }
    var address = byId('newsletter-address');
    if (address) address.textContent = saved('base_url') || 'No web address yet';
  }

  function paint() {
    var now = standing();
    paintHeading(now);
    paintSentWith();
    var said = JSON.stringify(now);
    if (said === told) return;
    told = said;
    if (typeof CustomEvent === 'function' && document.dispatchEvent) {
      document.dispatchEvent(new CustomEvent('mm:email-standing', { detail: now }));
    }
  }

  MM.settings.newsletter = {

    standing: standing,

    follow: function (values) {
      setSchedule(values || {});
      paint();
    },

    // A field changed since the last save was sent shows something else than the server has.
    refresh: function (sent) {
      var values = {};
      Object.keys(SCHEDULE).forEach(function (key) {
        var el = byId(key);
        if (!el) return;
        values[key] = MM.settings.savebar.isEdited(el) ? sent && sent[key] : el.value;
      });
      setSchedule(values);
      paint();
    },

    init: function () {

      var rows = MM.settings.rows;

      var summary = document.getElementById('newsletter-summary');
      // Who gets the next weekly email: users with an address who haven't turned it off.
      function paintSummary(data) {
        var n = (data.recipients || []).length;
        people = n;
        paint();
        if (!summary) return;
        summary.textContent = !n
          ? 'Nobody gets the weekly email yet.'
          : (n === 1 ? '1 person gets' : n + ' people get') + ' the weekly email.';
        var news = byId('newsletter-news');
        if (news) news.hidden = !n;
      }

      function loadSummary() {
        return MM.api.get('/api/subscribers').then(paintSummary, function () {
          var news = byId('newsletter-news');
          if (news) news.hidden = true;
          if (summary) summary.replaceChildren(rows.note('Couldn’t load who gets it.', 'err', loadSummary));
        });
      }

      var everyone = byId('newsletter-people');

      function person(name, detail, word, off) {
        var item = document.createElement('li');
        var glyph = document.createElement('span');
        glyph.className = 'dt-glyph';
        glyph.setAttribute('aria-hidden', 'true');
        glyph.textContent = name.charAt(0).toUpperCase();
        var words = document.createElement('div');
        words.textContent = name;
        var small = document.createElement('small');
        small.textContent = detail;
        words.appendChild(small);
        var gets = document.createElement('em');
        if (off) gets.className = 'is-off';
        gets.textContent = word;
        item.appendChild(glyph);
        item.appendChild(words);
        item.appendChild(gets);
        return item;
      }

      // Each address gets one email, so a user in neither list has none, or another's address.
      function paintPeople(data, users) {
        var owners = {}, off = {}, gets = {};
        (data.recipients || []).forEach(function (r) {
          gets[r.username] = true;
          owners[r.email.toLowerCase()] = r.username;
        });
        (data.turned_off || []).forEach(function (r) { off[r.username] = true; });
        var list = document.createElement('ul');
        list.className = 'ppl';
        users.slice().sort(function (x, y) { return x.username.localeCompare(y.username); }).forEach(function (u) {
          var email = u.email || '';
          var owner = owners[email.toLowerCase()];
          var row;
          if (gets[u.username]) row = person(u.username, email, 'Gets it');
          else if (off[u.username]) row = person(u.username, email, 'Turned off', true);
          else if (!email) row = person(u.username, 'No address', 'Doesn’t get it', true);
          else if (owner) row = person(u.username, 'Shares ' + owner + '’s address', 'Gets it');
          else row = person(u.username, email, 'Doesn’t get it', true);
          list.appendChild(row);
        });
        everyone.replaceChildren(list);
      }

      var peopleToken = 0;
      function loadPeople() {
        if (!everyone) return;
        var token = ++peopleToken;
        if (!everyone.firstChild) everyone.replaceChildren(rows.note('Loading who gets it…'));
        return Promise.all([MM.api.get('/api/subscribers'), MM.api.get('/api/users')]).then(function (both) {
          if (token === peopleToken) paintPeople(both[0], both[1].users || []);
        }, function () {
          if (token === peopleToken) everyone.replaceChildren(rows.note('Couldn’t load who gets it.', 'err', loadPeople));
        });
      }

      // Users and their addresses are changed elsewhere, so both are read again on each visit.
      document.addEventListener('mm:you-shown', function (e) {
        var d = e.detail || {};
        if (d.group !== 'settings' || d.view !== 'settings/email') return;
        loadSummary();
        loadPeople();
        showLast();
      });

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
        loadLast(0);
      }
      function closeNewsletter() {
        if (!newsletterPanel) return;
        paintToggle(false);
        rows.close(newsletterPanel, clearStatus);
      }

      // A send needs Email, from the provider chosen, and a Web address; say what is missing in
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
          needs.push('set up the mail service');
        }
        var url = baseUrlField ? baseUrlField.value.trim() : '';
        if (baseUrlField && !url) needs.push('set a Web address under Connections');
        else if (url && !/^https?:\/\//i.test(url)) needs.push('make the Web address start with http:// or https://');
        if (needs.length) {
          var text = needs.join(' and ') + ' first';
          return text.charAt(0).toUpperCase() + text.slice(1);
        }
        var sb = MM.settings.savebar;
        var unsaved = sb && sb.isEdited && setupFields.some(function (f) { return f && sb.isEdited(f); });
        return unsaved ? 'Save Settings first, so the new email or Web address settings are used' : '';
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
      MM.settings.newsletter.settingsSaved = function () { noteBaseUrl(); paint(); };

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

      function loadRecipients() {
        var list = document.getElementById('newsletter-recipient-list');
        if (!list) return;
        var token = ++_recipientFetchToken;
        return MM.api.get('/api/subscribers')
          .then(function (data) {
            // Bail if the user has closed the panel or re-opened it (new fetch).
            if (token !== _recipientFetchToken) return;
            if (!newsletterPanel || !rows.isOpen(newsletterPanel)) return;
            var there = MM.dom.inView(newsletterPanel) &&
              (document.activeElement === btnSendNL || MM.dom.focusStillIn(newsletterPanel));
            paintSummary(data);
            paintRecipients(list, data);
            if (there) rows.bringIntoView(newsletterPanel);
          })
          .catch(function () {
            if (token !== _recipientFetchToken) return;
            list.replaceChildren(rows.note('Couldn’t load recipients.', 'err', loadRecipients));
          });
      }

      function openRecipients() {
        var list = document.getElementById('newsletter-recipient-list');
        if (list) list.replaceChildren();
        loadRecipients();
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

      // key: the row's id; email: shown under the name.
      function buildRecipient(r) {
        var item = document.createElement('div');
        item.className = 'recipient-item';
        var cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.id = 'recipient-' + r.key.replace(/[^\w-]/g, '_');
        cb.value = r.email;
        cb.checked = !r.off;
        cb.disabled = !!r.off;
        var lbl = document.createElement('label');
        lbl.htmlFor = cb.id;
        lbl.textContent = r.username || r.email;
        if (r.username) {
          var who = document.createElement('small');
          who.className = 'recipient-who';
          who.textContent = r.email;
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

      // By username, each ticked unless they turned it off.
      function paintRecipients(list, data) {
        var users = [];
        (data.recipients || []).forEach(function (r) {
          users.push({ key: 'u-' + r.email.toLowerCase(), email: r.email, username: r.username });
        });
        (data.turned_off || []).forEach(function (r) {
          users.push({ key: 'u-' + r.email.toLowerCase(), email: r.email, username: r.username, off: true });
        });
        users.sort(function (x, y) { return x.username < y.username ? -1 : x.username > y.username ? 1 : 0; });
        if (!users.length) {
          var hadFocus = list.contains(document.activeElement);
          list.replaceChildren(rows.note('Nobody gets the weekly email yet.'));
          if (hadFocus) btnSendNL.focus({ preventScroll: true });
          return;
        }
        list.replaceChildren(buildToggles(list));
        users.forEach(function (r) { list.appendChild(buildRecipient(r)); });
        clearUnlessSending();
      }

      // Says how a send went, which the new words may make taller.
      function answer(text, tone) {
        var there = MM.dom.stillAt(newsletterStatus, newsletterPanel);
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

      var lastLine = document.getElementById('newsletter-last');
      var lastToken = 0;
      // *retries*: how many more times to ask while mediaman does not answer.
      function loadLast(retries) {
        if (!lastLine) return;
        var token = ++lastToken;
        MM.api.get('/api/newsletter/last').then(function (data) {
          if (token !== lastToken) return;
          var last = data.last;
          lastLine.textContent = !last ? '' : 'Last sent ' + MM.dom.lately(last.at).replace(', ', ' at ') +
            ' to ' + (last.to === 1 ? '1 person' : last.to + ' people') + '.';
        }, function () {
          // An older send left on show would read as if this one had not gone.
          if (token !== lastToken) return;
          lastLine.textContent = '';
          if (retries > 0) setTimeout(MM.api.poll(function () { if (token === lastToken) loadLast(retries - 1); }), 5000);
        });
      }
      // Long enough for a restart.
      var LAST_RETRIES = 12;
      // The top card says it before the panel is ever opened.
      function showLast() { if (byId('newsletter-next')) loadLast(0); }

      // The server sends in the background: its answer says a send is under way, and the
      // status read says how it went once it is over.
      var POLL_MS = 1500;
      var MAX_FAILURES = 4;
      var STATUS_URL = '/api/newsletter/send/status';

      function lostSince(at) {
        var when = at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
        return 'This started at ' + when + ' and may already have gone out.';
      }

      // Resolves with the send's outcome; once the send is accepted, losing track of it is never
      // put as "try again", which could mail everyone twice.
      function followSend(sendId) {
        var url = STATUS_URL + '?send_id=' + encodeURIComponent(sendId);
        var failures = 0;
        var LOST = lostSince(new Date());
        return new Promise(function (resolve) {
          function tick() {
            MM.api.get(url).then(function (st) {
              failures = 0;
              if (st.status === 'running') { setTimeout(MM.api.poll(tick), POLL_MS); return; }
              resolve(st.status === 'done' && st.result ? st.result : { ok: false, message: LOST });
            }, function () {
              failures += 1;
              if (failures < MAX_FAILURES) { setTimeout(MM.api.poll(tick), POLL_MS * failures); return; }
              resolve({ ok: false, message: LOST });
            });
          }
          setTimeout(MM.api.poll(tick), POLL_MS);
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
        loadLast(LAST_RETRIES);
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
        var lost = lostSince(new Date());
        MM.api.post('/api/newsletter/send', { recipients: recipients })
          .then(function (data) {
            return data.status === 'started' ? followSend(data.send_id) : data;
          })
          .then(told, function (err) {
            // The request went and its answer did not come back: it may be sending.
            if (MM.reach && err && err.message === MM.reach.DOUBT) return told({ ok: false, message: lost });
            enableConfirm();
            failed(MM.api.messageOf(err, 'Couldn’t send. Try again.'));
          });
      }

      paint();
      loadSummary();
      loadPeople();
      showLast();

      // With no way to send yet, the card that sets one up starts open.
      var card = byId('intg-email');
      var fold = card && card.querySelector('.intg-fold');
      var lacks = mailLacks();
      if (fold && fold.click && lacks && lacks.to === '#intg-email' && card.classList.contains('is-collapsed')) fold.click();
    },
  };

})();
