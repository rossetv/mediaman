/* MM.panel.email: the Email page. The next weekly email, its preview and Send now; when it goes
   out; who gets it; the service that sends it. Day and time are saved as they are chosen, the
   sender, the server and the keys when their Save is pressed.

   Needs core/api.js, core/dom.js, panel/save.js, panel/parts.js, panel/controls.js,
   panel/services.js and panel/letter.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;

  var DAYS = { mon: 'Monday', tue: 'Tuesday', wed: 'Wednesday', thu: 'Thursday', fri: 'Friday', sat: 'Saturday', sun: 'Sunday' };
  var WEEKDAYS = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'];
  var NAMES = { mailgun: 'Mailgun', ses: 'Amazon SES', smtp: 'SMTP' };
  // What each provider needs before a mail can be sent.
  var NEEDS = {
    mailgun: ['mailgun_domain', 'mailgun_api_key', 'mailgun_from_address'],
    ses: ['ses_region', 'ses_access_key_id', 'ses_secret_access_key', 'ses_from_address'],
    smtp: ['smtp_host', 'smtp_from_address'],
  };
  // Each provider's rows of fields.
  var FIELDS = {
    mailgun: [
      [{ key: 'mailgun_domain', label: 'Mailgun domain', hint: 'mg.example.com' },
        { key: 'mailgun_from_address', label: 'From address', name: 'Mailgun from address', hint: 'mediaman@example.com' }],
      [{ key: 'mailgun_api_key', label: 'Mailgun API key', secret: true, hint: 'key-…' }],
    ],
    ses: [
      [{ key: 'ses_region', label: 'Region', name: 'Amazon SES region', hint: 'eu-west-1', sub: 'Where the sending identity is verified.' },
        { key: 'ses_from_address', label: 'From address', name: 'Amazon SES from address', hint: 'mediaman@example.com', sub: 'A verified address, or one at a verified domain.' }],
      [{ key: 'ses_access_key_id', label: 'Access key ID', name: 'Amazon SES access key ID', hint: 'AKIA…', sub: 'Of an IAM user allowed ses:SendEmail.' },
        { key: 'ses_secret_access_key', label: 'Secret access key', name: 'Amazon SES secret access key', secret: true, hint: 'Secret access key' }],
    ],
    smtp: [
      [{ key: 'smtp_host', label: 'Server', name: 'SMTP server', hint: 'smtp.example.com' },
        { key: 'smtp_port', label: 'Port', name: 'SMTP port', hint: '587', optional: true, sub: 'Empty for 587 with STARTTLS, 465 with TLS.' }],
      [{ key: 'smtp_security', label: 'Security', name: 'SMTP security', options: [['starttls', 'STARTTLS'], ['tls', 'TLS']] },
        { key: 'smtp_from_address', label: 'From address', name: 'SMTP from address', hint: 'mediaman@example.com' }],
      [{ key: 'smtp_username', label: 'User name', name: 'SMTP user name', hint: 'mediaman@example.com', optional: true },
        { key: 'smtp_password', label: 'Password', name: 'SMTP password', secret: true, hint: 'SMTP password', optional: true }],
    ],
  };
  var SCHEDULE = { scan_day: 'em-day', scan_time: 'em-time', scan_timezone: 'em-zone' };
  // The fields a test of the mail service reads besides its secret.
  var TESTED = ['mailgun_domain', 'ses_region', 'ses_access_key_id', 'ses_from_address', 'smtp_host',
    'smtp_port', 'smtp_security', 'smtp_username', 'smtp_from_address'];
  var TIME_MS = 800;
  var POLL_MS = 1500;
  var MAX_FAILURES = 4;
  var LAST_RETRIES = 12; // long enough for a restart
  var COULD_NOT_SEND = 'Couldn’t send. Try again.';

  var fields = {}; // by key: {control, secret, shown}
  var values = null; // the settings as last read
  var schedule = null; // the three controls of When it goes out
  var chosen = null; // the provider whose fields are shown
  var card = null;
  var built = false;
  var letterToken = 0;
  var peopleToken = 0;
  var lastToken = 0;

  var KEYS = ['scan_day', 'scan_time', 'scan_timezone', 'mail_provider', 'mailgun_domain',
    'mailgun_from_address', 'mailgun_api_key', 'ses_region', 'ses_access_key_id',
    'ses_secret_access_key', 'ses_from_address', 'smtp_host', 'smtp_port', 'smtp_security',
    'smtp_username', 'smtp_password', 'smtp_from_address'];
  MM.save.keys('email', KEYS);

  function $(id) { return D.getElementById(id); }

  function providerOf(v) { return NEEDS.hasOwnProperty(v.mail_provider) ? v.mail_provider : 'mailgun'; }

  function isSet(provider, v) { return NEEDS[provider].every(function (key) { return !!v[key]; }); }

  /* ── When it goes ── */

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
      }).formatToParts(new Date(Date.now())).forEach(function (part) { now[part.type] = parseInt(part.value, 10); });
      var today = Date.UTC(now.year, now.month - 1, now.day);
      var ahead = (index - new Date(today).getUTCDay() + 7) % 7;
      if (ahead === 0 && now.hour * 60 + now.minute >= Number(at[1]) * 60 + Number(at[2])) ahead = 7;
      return new Date(today + ahead * 86400000);
    } catch (_err) {
      return null;
    }
  }

  function dayNames(scanDay) {
    return String(scanDay || '').split(',').map(function (t) { return t.trim(); }).filter(Boolean)
      .map(function (t) { return DAYS[t.toLowerCase()] || t; });
  }

  // Several days are named short.
  function dayWords(scanDay) {
    var names = dayNames(scanDay);
    return names.length > 1 ? names.map(function (n) { return n.slice(0, 3); }).join(', ') : names[0] || '';
  }

  /* What the weekly email still lacks to be sent, as {say, to}, or null. */
  function lacks() {
    var url = String(values.base_url || '').trim();
    // The provider's own settings first: the Web address alone sends nothing.
    if (!isSet(providerOf(values), values)) return { say: 'Set up email', to: '#intg-email', why: 'Set up the mail service first' };
    if (!url) return { say: 'Add a Web address', to: '/?you=settings/connections', why: 'Set a Web address under Connections first' };
    if (!/^https?:\/\//i.test(url)) {
      return { say: 'Make the Web address start with http:// or https://', to: '/?you=settings/connections', why: 'Make the Web address start with http:// or https:// first' };
    }
    return null;
  }

  function paintHead() {
    var missing = lacks();
    var names = dayNames(values.scan_day);
    var next = names.length === 1 ? nextDay(values.scan_day, values.scan_time, values.scan_timezone) : null;
    var when;
    if (missing) when = 'Not set up';
    else if (!names.length) when = 'Not scheduled';
    else {
      var long = next && next.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long', timeZone: 'UTC' });
      when = (long ? long.replace(',', '') : dayWords(values.scan_day)) + ', ' + values.scan_time;
    }
    $('em-when').textContent = when;
    $('em-lacks').hidden = !missing;
    $('em-who').hidden = !!missing;
    if (missing) {
      $('em-lacks-to').textContent = missing.say;
      $('em-lacks-to').setAttribute('href', missing.to);
    }
    $('em-address').textContent = values.base_url || 'No web address yet';
  }

  /* ── Who gets it ── */

  function names(list) {
    if (list.length < 2) return list.join('');
    var shown = list.length > 4 ? list.slice(0, 3).concat((list.length - 3) + ' others') : list;
    return shown.slice(0, -1).join(', ') + ' and ' + shown[shown.length - 1];
  }

  function face(user) {
    var url = user && user.avatar_url;
    if (url && url.indexOf('/api/avatars/') === 0) url += '&s=224';
    var box = MM.dom.avatar(user && user.username, url);
    box.classList.add('gl-face');
    return box;
  }

  // Each address gets one email, so a person in neither list has none, or another's address.
  function standingOf(user, data) {
    var is = function (r) { return r.username === user.username; };
    if ((data.recipients || []).some(is)) return { word: 'Gets it', off: false };
    if ((data.turned_off || []).some(is)) return { word: 'Turned off', off: true };
    var email = String(user.email || '').toLowerCase();
    if (!email) return { word: 'No address', off: true };
    var shared = (data.recipients || []).filter(function (r) { return r.email.toLowerCase() === email; })[0];
    return shared ? { word: 'Shares ' + shared.username + '’s address', off: false } : { word: 'Doesn’t get it', off: true };
  }

  function readPeople() {
    return Promise.all([MM.api.get('/api/subscribers'), MM.api.get('/api/users')]).then(function (both) {
      return { subscribers: both[0], users: both[1].users || [] };
    });
  }

  function paintPeople(read) {
    var users = read.users.slice().sort(function (x, y) { return x.username.localeCompare(y.username); });
    var list = $('em-ppl');
    list.replaceChildren.apply(list, users.map(function (user) {
      var now = standingOf(user, read.subscribers);
      return el('li', now.off ? 'is-off' : '', [face(user), user.username, el('small', null, now.word)]);
    }));
    var gets = (read.subscribers.recipients || []).map(function (r) { return r.username; });
    $('em-who').textContent = gets.length ? 'Goes to ' + names(gets) + ', when something is new.' : 'Nobody gets it yet.';
  }

  function loadPeople() {
    var token = ++peopleToken;
    return readPeople().then(function (read) {
      if (token !== peopleToken) return;
      $('em-ppl-said').replaceChildren();
      paintPeople(read);
    }, function () {
      if (token !== peopleToken) return;
      $('em-ppl').replaceChildren();
      $('em-who').textContent = '';
      $('em-ppl-said').replaceChildren(MM.parts.note({
        tone: 'line', title: 'Couldn’t load who gets it.', action: { label: 'Try again', onPress: loadPeople },
      }));
    });
  }

  /* ── The last one and the next ── */

  // *retries*: how many more times to ask while mediaman does not answer.
  function loadLast(retries) {
    var token = ++lastToken;
    MM.api.get('/api/newsletter/last').then(function (data) {
      if (token !== lastToken) return;
      var last = data.last;
      $('em-last').textContent = !last ? '' : 'Last sent ' + MM.dom.lately(last.at).replace(', ', ' at ') +
        ' to ' + (last.to === 1 ? '1 person' : last.to + ' people') + '.';
    }, function () {
      // An older send left on show would read as if this one had not gone.
      if (token !== lastToken) return;
      $('em-last').textContent = '';
      if (retries > 0) setTimeout(MM.api.poll(function () { if (token === lastToken) loadLast(retries - 1); }), 5000);
    });
  }

  function showLetter(letter, failed) {
    var none = failed ? 'Couldn’t load the next email.' : 'Nothing new to send yet.';
    $('em-letter').hidden = !letter;
    $('em-full').hidden = !letter;
    $('em-none').hidden = $('em-full-none').hidden = !!letter;
    $('em-none').textContent = $('em-full-none').textContent = letter ? '' : none;
    $('em-subject').textContent = letter ? letter.subject : '';
    if (!letter) return;
    $('em-letter').setAttribute('aria-label', 'Read the next email: ' + letter.subject);
    MM.panel.letter.draw($('em-preview'), letter.html);
    MM.panel.letter.draw($('em-full'), letter.html);
  }

  function loadLetter() {
    var token = ++letterToken;
    return MM.api.get('/api/newsletter/next').then(function (data) {
      if (token === letterToken) showLetter(data.letter);
    }, function () {
      if (token === letterToken) showLetter(null, true);
    });
  }

  /* ── Send now ── */

  function lostSince(at) {
    var when = at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    return 'This started at ' + when + ' and may already have gone out.';
  }

  // Resolves with the send's outcome; once the send is accepted, losing track of it is never
  // put as "try again", which could mail everyone twice.
  function followSend(sendId) {
    var url = '/api/newsletter/send/status?send_id=' + encodeURIComponent(sendId);
    var failures = 0;
    var lost = lostSince(new Date(Date.now()));
    return new Promise(function (resolve) {
      function tick() {
        MM.api.get(url).then(function (st) {
          failures = 0;
          if (st.status === 'running') { setTimeout(MM.api.poll(tick), POLL_MS); return; }
          resolve(st.status === 'done' && st.result ? st.result : { ok: false, message: lost });
        }, function () {
          failures += 1;
          if (failures < MAX_FAILURES) { setTimeout(MM.api.poll(tick), POLL_MS * failures); return; }
          resolve({ ok: false, message: lost });
        });
      }
      setTimeout(MM.api.poll(tick), POLL_MS);
    });
  }

  function outcome(data, done) {
    loadLast(LAST_RETRIES);
    var sentTo = data.sent_to;
    var fail = function (text) { done(); MM.parts.say(text, { error: true }); };
    if (data.ok === false || typeof sentTo !== 'number') return fail(data.message || COULD_NOT_SEND);
    if (data.failed) return fail('Sent to ' + sentTo + ' of ' + (sentTo + data.failed) + ' (' + data.failed + ' failed)');
    if (!sentTo) { done(); return MM.parts.say(data.message || 'Nothing to send'); }
    done('Sent to ' + sentTo);
    MM.parts.say('Sent to ' + sentTo + (sentTo === 1 ? ' person' : ' people'));
  }

  function send(recipients) {
    var done = MM.parts.wait($('em-send'), 'Sending…');
    var lost = lostSince(new Date(Date.now()));
    MM.api.post('/api/newsletter/send', { recipients: recipients }).then(function (data) {
      return data.status === 'started' ? followSend(data.send_id) : data;
    }).then(function (data) { outcome(data, done); }, function (err) {
      // The request went and its answer did not come back: it may be sending.
      if (MM.reach && err && err.message === MM.reach.DOUBT) return outcome({ ok: false, message: lost }, done);
      done();
      MM.parts.say(MM.api.messageOf(err, COULD_NOT_SEND), { error: true });
    });
  }

  /* Asks to whom, those who turned it off shown but not to be picked. */
  function askWhom(read) {
    var pick = [];
    (read.subscribers.recipients || []).forEach(function (r) { pick.push({ r: r, off: false }); });
    (read.subscribers.turned_off || []).forEach(function (r) { pick.push({ r: r, off: true }); });
    pick.sort(function (x, y) { return x.r.username.localeCompare(y.r.username); });
    var byName = {};
    read.users.forEach(function (u) { byName[u.username] = u; });
    var boxes = [];
    var rows = pick.map(function (p) {
      var box = el('input', null, null, { type: 'checkbox' });
      box.value = p.r.email;
      box.checked = !p.off;
      box.disabled = p.off;
      boxes.push(box);
      return el('label', p.off ? 'is-off' : '', [face(byName[p.r.username] || { username: p.r.username }),
        el('span', null, [p.r.username, el('small', null, p.off ? 'Turned off' : p.r.email)]), box]);
    });
    var picked = function () { return boxes.filter(function (b) { return b.checked && !b.disabled; }); };
    function every(on) {
      boxes.forEach(function (b) { if (!b.disabled) b.checked = on; });
      dialog.ok.disabled = !picked().length;
    }
    function quick(words, on) {
      var b = el('button', 'gl-link', words, { type: 'button' });
      b.addEventListener('click', function () { every(on); });
      return b;
    }
    var body = rows.length
      ? [el('p', 'em-quick', [quick('Select all', true), quick('Select none', false)]), el('div', 'em-pick', rows)]
      : [el('p', null, 'Nobody gets the weekly email yet.')];
    var dialog = MM.parts.sheet({
      title: 'Send the weekly email now',
      text: 'The scheduled one still goes as usual.',
      body: body,
      ok: 'Send',
    }, function () {
      var recipients = picked().map(function (b) { return b.value; });
      if (!recipients.length) return false;
      send(recipients);
    });
    dialog.ok.disabled = !picked().length;
    dialog.el.addEventListener('change', function () { dialog.ok.disabled = !picked().length; });
  }

  function pressSend() {
    var button = $('em-send');
    if (button.getAttribute('aria-disabled') === 'true' || !values) return;
    var missing = lacks();
    if (missing) return MM.parts.say(missing.why, { error: true });
    var done = MM.parts.wait(button, 'Loading…');
    readPeople().then(function (read) {
      done();
      askWhom(read);
    }, function () {
      done();
      MM.parts.say('Couldn’t load who gets it. Try again.', { error: true });
    });
  }

  /* ── The schedule ── */

  // What MM.save shows an earlier value through, for a control of the template.
  function bound(input) {
    return {
      el: input,
      set: function (value) {
        if (input.tagName === 'SELECT' && value && !MM.dom.q('option[value="' + value + '"]', input)) {
          input.appendChild(el('option', null, dayWords(value) || value, { value: value }));
        }
        input.value = value;
      },
      rest: function (on) {
        if (on) input.setAttribute('aria-disabled', 'true');
        else input.removeAttribute('aria-disabled');
        input.readOnly = on;
      },
    };
  }

  function saveSchedule(key, control, said) {
    var wanted = {};
    wanted[key] = control.el.value;
    MM.save.put(wanted, { said: said, control: control });
  }

  function wireSchedule() {
    var day = bound($('em-day'));
    var zone = bound($('em-zone'));
    var time = bound($('em-time'));
    var timer = null;
    day.el.addEventListener('change', function () { saveSchedule('scan_day', day, 'Weekly email goes on ' + dayWords(day.el.value)); });
    zone.el.addEventListener('change', function () { saveSchedule('scan_timezone', zone, 'Times are in ' + zone.el.value + ' now'); });
    function sendTime() {
      clearTimeout(timer);
      timer = null;
      if (time.el.value) saveSchedule('scan_time', time, 'Weekly email goes at ' + time.el.value);
    }
    time.el.addEventListener('change', function () {
      clearTimeout(timer);
      timer = setTimeout(sendTime, TIME_MS);
    });
    time.el.addEventListener('focusout', function () {
      if (timer) sendTime();
      else if (!time.el.value) time.set(values.scan_time);
    });
    return { scan_day: day, scan_time: time, scan_timezone: zone };
  }

  /* ── The service that sends it ── */

  // The field's control shows a secret as saved or not, never its value.
  function shownAs(key, value) {
    var f = fields[key];
    f.control.set(f.secret ? !!value : value || '');
    f.shown = f.control.get();
  }

  // A secret is stored only once it passes a test, where its provider has enough to be tried.
  function saveSecret(key, value) {
    var services = MM.panel.services;
    var wanted = {};
    wanted[key] = value;
    if (!services.testable(chosen, Object.assign({}, values, wanted))) return put(key, value);
    // What else is typed for the test is saved with it, so that what is stored is what passed.
    var now = typed();
    TESTED.forEach(function (name) {
      if (String(now[name] || '').trim()) wanted[name] = now[name];
    });
    var tried = {};
    if (chosen !== providerOf(values)) {
      tried.mail_provider = chosen;
      if (isSet(chosen, Object.assign({}, values, wanted))) wanted.mail_provider = chosen;
    }
    var box = fields[key].control.el;
    var input = box.querySelector('input');
    services.save('email', wanted, {
      input: input,
      button: box.querySelector('.gl-btn--main'),
      said: fields[key].label + ' saved',
      tried: tried,
    }).then(function (done) {
      if (!done.saved && !done.maybe) return;
      Object.keys(wanted).forEach(function (name) {
        if (fields[name]) shownAs(name, wanted[name]);
      });
      read();
    });
  }

  function save(key, value) {
    if (!fields[key].secret || value === '__CLEAR__') return put(key, value);
    if (value.trim()) saveSecret(key, value);
  }

  function put(key, value) {
    var wanted = {};
    wanted[key] = value;
    var held = Object.assign({}, values, wanted);
    // A provider not set up yet takes over with the Save that completes it.
    var removed = value === '__CLEAR__';
    if (!removed && chosen !== providerOf(values) && isSet(chosen, held)) wanted.mail_provider = chosen;
    var f = fields[key];
    var control = {
      set: function (now) {
        shownAs(key, wanted.mail_provider && now && typeof now === 'object' ? now[key] : now);
      },
      rest: f.control.rest,
    };
    MM.save.put(wanted, {
      said: (removed ? f.label + ' removed' : f.label + ' saved'),
      control: control,
      undo: removed ? false : undefined,
    }).then(function (result) {
      if (!result.unsure) read();
    });
  }

  function field(f) {
    var label = f.name || f.label;
    var control;
    if (f.secret) {
      control = MM.controls.secret({
        label: label, placeholder: f.hint,
        onSave: function (v) { save(f.key, v); },
        onRemove: function () {
          MM.parts.confirm({ title: 'Remove the saved ' + label + '?', text: 'Email stops until another is saved.', ok: 'Remove', danger: true })
            .then(function (yes) { if (yes) save(f.key, '__CLEAR__'); });
        },
      });
    } else if (f.options) {
      control = MM.controls.choice({ label: label, options: f.options, onChange: function (v) { save(f.key, v); } });
    } else {
      control = MM.controls.field({ label: label, placeholder: f.hint, onSave: function (v) { save(f.key, v); } });
    }
    fields[f.key] = { control: control, secret: !!f.secret, label: label, shown: control.get() };
    return el('div', 'fld', [
      el('div', 'fld-lbl', [f.label, f.optional && el('span', 'opt', ' optional')]),
      control.el,
      f.sub && el('div', 'fld-sub', f.sub),
    ]);
  }

  function buildFields() {
    $('em-fields').replaceChildren.apply($('em-fields'), Object.keys(FIELDS).map(function (provider) {
      var set = el('div', 'em-set', FIELDS[provider].map(function (row) {
        return el('div', row.length === 1 ? 'fld-row fld-row--full' : 'fld-row', row.map(field));
      }), { 'data-provider': provider });
      set.hidden = true;
      return set;
    }));
  }

  function paintCard() {
    var saved = providerOf(values);
    MM.dom.qa('[data-provider]', $('em-fields')).forEach(function (set) {
      set.hidden = set.getAttribute('data-provider') !== chosen;
    });
    var fold = MM.dom.q('.intg-fold', $('intg-email'));
    fold.textContent = NAMES[saved];
    var from = values[saved + '_from_address'];
    $('intg-sub-email').textContent = from
      ? 'From ' + from + '. Also sends word that a download is ready, and deletion notices.'
      : 'Sends the weekly email, word that a download is ready, and deletion notices.';
    var glyph = MM.dom.q('.glyph', $('intg-email'));
    var mark = saved === 'mailgun' ? 'mailgun' : 'email';
    glyph.className = 'glyph gy-' + mark;
    MM.dom.q('use', glyph).setAttribute('href', '#logo-' + mark);
    $('em-still').hidden = chosen === saved;
    $('em-still').textContent = 'Mail still goes with ' + NAMES[saved] + '. ' + NAMES[chosen] + ' takes over once it is set up.';
    if (card) card.paint();
  }

  function choose(provider) {
    chosen = provider;
    paintCard();
    if (provider === providerOf(values) || !isSet(provider, values)) return;
    MM.save.put({ mail_provider: provider }, {
      said: 'Email goes with ' + NAMES[provider] + ' now',
      control: {
        set: function (now) {
          chosen = NEEDS.hasOwnProperty(now) ? now : 'mailgun';
          paintCard();
        },
      },
    }).then(read);
  }

  // What is typed and not saved, for Test to try in place of what is.
  function typed() {
    var out = {};
    FIELDS[chosen].forEach(function (row) {
      row.forEach(function (f) {
        var now = fields[f.key];
        if (now.control.get() !== now.shown) out[f.key] = now.control.get();
      });
    });
    if (values && chosen !== providerOf(values)) out.mail_provider = chosen;
    return out;
  }

  /* ── Reading and drawing ── */

  // Draws what is saved; what somebody has typed, and not saved, stays.
  function fill() {
    Object.keys(schedule).forEach(function (key) {
      if (D.activeElement !== schedule[key].el) schedule[key].set(values[key]);
    });
    Object.keys(fields).forEach(function (key) {
      var f = fields[key];
      var now = f.control.get();
      var want = f.secret ? !!values[key] : values[key] || '';
      if (f.secret ? !now && want !== f.saved : now === f.shown) {
        shownAs(key, values[key]);
        f.saved = want;
      }
    });
    paintHead();
    paintCard();
  }

  function read() {
    return MM.save.values().then(function (now) {
      values = now;
      if (chosen === null) chosen = providerOf(values);
      fill();
      if (!card) wireCard();
    }, function () {
      // The next time the page is shown reads again.
    });
  }

  function wireCard() {
    card = MM.panel.services.card($('intg-email'), {
      service: 'email',
      typed: typed,
      providers: { chosen: function () { return chosen; }, choose: choose },
    });
    // With no way to send yet, the card that sets one up starts open.
    if (!isSet(providerOf(values), values)) card.open(true);
  }

  function build() {
    built = true;
    buildFields();
    schedule = wireSchedule();
    // Choosing a provider that is set up saves it.
    MM.dom.qa('[data-prov]', $('intg-email')).forEach(function (radio) { radio.setAttribute('data-changes', ''); });
    $('em-send').addEventListener('click', pressSend);
    $('em-lacks-to').addEventListener('click', function (e) {
      if (e.currentTarget.getAttribute('href') !== '#intg-email') return;
      e.preventDefault();
      card.open(true);
      $('intg-email').scrollIntoView({ block: 'nearest' });
      MM.dom.q('.intg-fold', $('intg-email')).focus({ preventScroll: true });
    });
  }

  D.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    if (d.group !== 'email') return;
    var again = d.again;
    if (!built) build();
    // A fresh visit starts at the provider in use.
    else if (!again && !d.back && d.path === 'settings/email') chosen = null;
    read();
    loadPeople();
    loadLast(0);
    loadLetter();
  });
  D.addEventListener('mm:saved', function () { if (built) read(); });

  MM.panel = MM.panel || {};
  MM.panel.email = { nextDay: nextDay };
})();
