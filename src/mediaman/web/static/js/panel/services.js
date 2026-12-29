/* MM.panel.services: how each service stands, testing it, and saving its key or address.

   A service is 'plex', 'tmdb', 'omdb', 'email', 'openai' or 'anthropic'. The mail providers
   'mailgun', 'ses' and 'smtp' have a standing too, for the choice between them.

   state(service) -> {tone, word, message}   tone: 'ok' | 'err' | 'refused' | 'warn' | 'off' |
                                             'untested' (not known yet)
   test(service, {typed, auto, button}) -> Promise<{ok, tone, word, message, cancelled}>
       Never rejects. *typed* is the settings as the fields hold them, tested in place of the saved
       ones and not kept as the service's standing. *auto* is the page's own check of what is
       saved: a service not set up is not asked, and one that fails is asked again later.
   save(service, values, {input, button, said, undo, tried}) -> Promise<{saved, maybe, answer}>
       Tests *values* and saves them only where the test passes; else says why under *input*.
       *tried* holds settings that are tested with them and not saved.
   testable(service, values) -> whether *values* hold all a test of the service needs
   save(service, key, {title, text, label, also, said}) -> the same
       Asks for that one setting in a dialog with "Check and save".
   save({name, send}, key, o)   for a key checked and saved by another route: send(value) does both
   card(root, {service, typed, providers: {chosen, choose}}) -> {el, paint, open}
       Wires one .intg-card: its fold, its Test, its dot, why it failed and its provider cards,
       and makes the page's own check of its service.

   `mm:service` on document, detail {service, state}, says that a standing has changed.
   The page names the settings it saves with MM.save.keys.

   Needs core/api.js, core/dom.js, core/reauth.js, panel/save.js, panel/parts.js and
   panel/controls.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;

  /* What each mail provider needs to be checked: Mailgun's from address is not. Never chosen,
     the provider is Mailgun. */
  var MAIL_NEEDS = {
    mailgun: ['mailgun_domain', 'mailgun_api_key'],
    ses: ['ses_region', 'ses_access_key_id', 'ses_secret_access_key', 'ses_from_address'],
    smtp: ['smtp_host', 'smtp_from_address'],
  };
  var MAIL_KEYS = ['mail_provider', 'mailgun_domain', 'mailgun_api_key', 'mailgun_from_address',
    'ses_region', 'ses_access_key_id', 'ses_secret_access_key', 'ses_from_address', 'smtp_host',
    'smtp_from_address', 'smtp_port', 'smtp_security', 'smtp_username', 'smtp_password'];
  var NEEDS = {
    plex: ['plex_url', 'plex_token'],
    tmdb: ['tmdb_read_token'],
    omdb: ['omdb_api_key'],
    openai: ['openai_api_key'],
    anthropic: ['anthropic_api_key'],
  };
  var NAMES = {
    plex: 'Plex', tmdb: 'TMDB', omdb: 'OMDb', openai: 'OpenAI', anthropic: 'Claude',
    mailgun: 'Mailgun', ses: 'Amazon SES', smtp: 'SMTP',
  };
  var WORDS = {
    ok: 'Connected', err: 'Not answering', refused: 'Key refused', warn: 'Rate limited',
    off: 'Not set up', untested: 'Testing…',
  };
  var WAIT_MINUTES = [1, 2, 5, 10];
  var MINUTE = 60000;
  var HOUR = 3600000;

  var saved = {}; // the settings as last read
  var standing = {}; // by service: {tone, message}
  var newest = {}; // by service: the latest request made of it
  var watched = {}; // by service the page checks itself: {due, failures}, due null while asked
  var chain = Promise.resolve(); // the page's own checks go one after another
  var timer = null;
  var boxes = 0;

  function read() {
    return MM.save.values().then(function (values) {
      saved = values;
      return values;
    });
  }

  function mailProvider(values) {
    return MAIL_NEEDS.hasOwnProperty(values.mail_provider) ? values.mail_provider : 'mailgun';
  }

  function needs(service, values) {
    if (MAIL_NEEDS[service]) return MAIL_NEEDS[service];
    return service === 'email' ? MAIL_NEEDS[mailProvider(values)] : NEEDS[service] || [];
  }

  function isSet(service, values) {
    return needs(service, values).every(function (key) { return !!values[key]; });
  }

  function nameOf(service, values) {
    return NAMES[service === 'email' ? mailProvider(values) : service] || service;
  }

  function word(service, tone, values) {
    var smtp = service === 'smtp' || (service === 'email' && mailProvider(values) === 'smtp');
    return tone === 'refused' && smtp ? 'Login refused' : WORDS[tone];
  }

  function shape(service, tone, message, values) {
    values = values || saved;
    return { ok: tone === 'ok', tone: tone, word: word(service, tone, values), message: message || '' };
  }

  function state(service) {
    if (MAIL_NEEDS[service]) {
      if (!isSet(service, saved)) return shape(service, 'off');
      var inUse = mailProvider(saved) === service;
      var mail = inUse && standing.email;
      if (mail && mail.tone !== 'untested') return shape(service, mail.tone, mail.message);
      var out = shape(service, 'untested');
      out.word = inUse ? 'In use' : 'Not in use';
      out.tone = inUse ? 'untested' : 'off';
      return out;
    }
    var now = standing[service];
    return shape(service, now ? now.tone : 'untested', now && now.message);
  }

  function stand(service, tone, message) {
    standing[service] = { tone: tone, message: message || '' };
    D.dispatchEvent(new CustomEvent('mm:service', { detail: { service: service, state: state(service) } }));
  }

  // A throttled service is not a disconnected one, and one that turns the key away does answer.
  function failed(service, err, values) {
    var tone = err && err.status === 429 ? 'warn'
      : err && typeof err.error === 'string' && /^auth_failed\b/.test(err.error) ? 'refused' : 'err';
    return shape(service, tone, MM.api.messageOf(err, (err && err.message) || 'Connection failed'), values);
  }

  // mediaman not answering, or turning its own test down, says nothing of the service.
  function silent(err) { return !!err && (err.error === 'network_error' || err.status === 429); }

  function url(service) { return '/api/settings/test/' + encodeURIComponent(service); }

  function isBad(tone) { return tone === 'err' || tone === 'refused' || tone === 'warn'; }

  function settle(service, answer, err) {
    var known = standing[service] && standing[service].tone !== 'untested';
    if (!(known && silent(err))) stand(service, answer.tone, answer.message);
    var w = watched[service];
    if (!w) return;
    if (err && err.error === 'network_error') {
      w.due = Date.now() + MINUTE;
    } else if (err || isBad(answer.tone)) {
      w.due = Date.now() + WAIT_MINUTES[Math.min(w.failures, WAIT_MINUTES.length - 1)] * MINUTE;
      w.failures += 1;
    } else {
      w.failures = 0;
      w.due = Date.now() + HOUR;
    }
    look();
  }

  /* One request of the saved settings; only the latest of a service says how it stands. */
  function ask(service, auto) {
    var run = newest[service] = (newest[service] || 0) + 1;
    if (watched[service]) watched[service].due = null;
    function done(res, err) {
      var answer = err ? failed(service, err) : shape(service, 'ok', res && res.message);
      if (newest[service] === run) settle(service, answer, err);
      return answer;
    }
    return MM.api.post(url(service) + (auto ? '?auto=1' : ''))
      .then(function (res) { return done(res); }, function (err) { return done(null, err); });
  }

  // The settings could not be read, so nothing was asked of the service.
  function unread(service, err) {
    var answer = failed(service, err);
    settle(service, answer, err);
    return answer;
  }

  function check(service) {
    return read().then(function (values) {
      if (!isSet(service, values)) {
        newest[service] = (newest[service] || 0) + 1;
        delete watched[service];
        stand(service, 'off');
        return state(service);
      }
      watched[service] = watched[service] || { failures: 0 };
      watched[service].due = null;
      if (!standing[service] || standing[service].tone === 'off') stand(service, 'untested');
      var done = chain.then(function () { return ask(service, true); });
      chain = done;
      return done;
    }, function (err) {
      watched[service] = watched[service] || { failures: 0 };
      return unread(service, err);
    });
  }

  /* While the panel is looked at, a service that failed is asked again, less often while it goes
     on failing as each test counts towards the day's limit, and the others each hour. */
  function look() {
    clearTimeout(timer);
    if (D.hidden || !D.documentElement.classList.contains('has-you')) return;
    var now = Date.now();
    var next = Infinity;
    Object.keys(watched).forEach(function (service) {
      var due = watched[service].due;
      if (due === null) return;
      if (due <= now) {
        watched[service].due = null;
        check(service);
      } else next = Math.min(next, due);
    });
    if (next < Infinity) timer = setTimeout(look, next - now);
  }

  // What was typed: spaces alone are no value, and the server keeps a saved secret for an empty one.
  function tidy(typed) {
    var out = {};
    Object.keys(typed).forEach(function (key) {
      var value = typed[key];
      out[key] = typeof value === 'string' && !value.trim() ? '' : value;
    });
    return out;
  }

  function testTyped(service, typed) {
    return read().then(function (values) {
      var held = Object.assign({}, values, typed);
      return MM.reauth.run(function () { return MM.api.post(url(service), tidy(typed)); },
        { what: 'test ' + nameOf(service, held) + ' with what you typed' })
        .then(function (res) { return shape(service, 'ok', res && res.message, held); }, function (err) {
          if (err && err.error === 'reauth_cancelled') {
            var out = shape(service, 'untested', '', held);
            out.cancelled = true;
            return out;
          }
          return failed(service, err, held);
        });
    }, function (err) {
      return failed(service, err, Object.assign({}, saved, typed));
    });
  }

  function test(service, o) {
    o = o || {};
    if (o.auto) return check(service);
    var done = o.button && MM.parts.wait(o.button, 'Testing…');
    var typed = o.typed && Object.keys(o.typed).length ? o.typed : null;
    var asked = typed ? testTyped(service, typed) : read().then(function () { return ask(service); },
      function (err) { return unread(service, err); });
    return asked.then(function (answer) {
      if (done) done(answer.ok ? 'Connected' : undefined);
      return answer;
    });
  }

  /* ── Saving after a good test ── */

  function saidBox() {
    boxes += 1;
    return el('div', 'st-said', null, { role: 'status', id: 'st-said-' + boxes });
  }

  function unrefuse(input) {
    input.classList.remove('st-refused');
    input.removeAttribute('aria-invalid');
    if (input.mmSaid) input.mmSaid.textContent = '';
  }

  // Under the field, or under the box that holds the field and its buttons.
  function under(input) {
    if (!input.mmSaid) {
      var at = input.closest('.inp-secret, .gl-typed') || input;
      input.mmSaid = saidBox();
      at.parentNode.insertBefore(input.mmSaid, at.nextSibling);
      input.setAttribute('aria-describedby', input.mmSaid.id);
      input.addEventListener('input', function () { unrefuse(input); });
    }
    return input.mmSaid;
  }

  function noun(service, values) {
    if (service === 'plex' || service === 'tmdb') return 'token';
    var mail = service === 'email' ? mailProvider(values) : service;
    return mail === 'smtp' ? 'login' : 'key';
  }

  function refuse(input, target, answer, values) {
    var named = typeof target === 'string';
    var name = named ? nameOf(target, values) : target.name;
    var what = answer.tone === 'refused'
      ? name + ' refused this ' + (named ? noun(target, values) : 'key') + '.' : answer.message;
    input.classList.add('st-refused');
    input.setAttribute('aria-invalid', 'true');
    // Said once: what the server says may end by saying it itself.
    what = what.replace(/, so nothing was (saved|changed)\.$/, '.');
    var tail = /nothing (is|was) (saved|changed)\.$/i.test(what) ? '' : ' Nothing is saved.';
    var line = el('span', null, [el('b', null, what), tail]);
    under(input).replaceChildren(MM.dom.icon('i-triangle-exclamation'), line);
    input.focus();
  }

  /* Tests *values*, or has target.send check and store its one value; says a refusal under
     *input*. *gone* says that the person has given up meanwhile. */
  function checkAndSave(target, values, o, input, gone) {
    if (typeof target !== 'string') {
      var value = values[Object.keys(values)[0]];
      return MM.reauth.run(function () { return target.send(value); }, { what: 'save this' })
        .then(function () { return { saved: true }; }, function (err) {
          if (err && err.error === 'reauth_cancelled') return { saved: false };
          var answer = failed(target.name, err);
          refuse(input, target, answer, saved);
          return { saved: false, answer: answer };
        });
    }
    var typed = Object.assign({}, o.tried, values);
    return test(target, { typed: typed, button: o.button }).then(function (answer) {
      if (answer.cancelled || (gone && gone())) return { saved: false };
      var held = Object.assign({}, saved, typed);
      if (!answer.ok) {
        if (input) refuse(input, target, answer, held);
        return { saved: false, answer: answer };
      }
      if (input) unrefuse(input);
      var said = o.said || answer.message || nameOf(target, held) + ' is connected';
      return MM.save.put(values, { said: said, undo: o.undo }).then(function (result) {
        return { saved: result.saved, maybe: result.maybe, answer: answer };
      });
    });
  }

  function dialog(target, key, o) {
    var label = o.label || o.title;
    var input = el('input', 'gl-field', null, {
      type: 'password', autocomplete: 'off', spellcheck: 'false', 'aria-label': label, autofocus: ''
    });
    input.mmSaid = saidBox();
    input.setAttribute('aria-describedby', input.mmSaid.id);
    input.addEventListener('input', function () {
      input.classList.remove('is-wrong');
      unrefuse(input);
    });
    return new Promise(function (resolve) {
      var closed = false;
      var result = { saved: false };
      MM.parts.sheet({
        title: o.title,
        text: o.text,
        body: [MM.controls.eye(input, label), input.mmSaid],
        ok: 'Check and save',
        onClose: function () {
          closed = true;
          resolve(result);
        },
      }, function () {
        if (!input.value.trim()) {
          input.classList.add('is-wrong');
          input.focus();
          return false;
        }
        var values = Object.assign({}, o.also);
        values[key] = input.value;
        input.readOnly = true;
        return checkAndSave(target, values, o, input, function () { return closed; }).then(function (done) {
          input.readOnly = false;
          result = done;
          // Closed, it has already answered: what was stored meanwhile is still told.
          if (closed) resolve(done);
          return done.saved || !!done.maybe;
        });
      });
    });
  }

  function save(target, what, o) {
    o = o || {};
    if (typeof what === 'string') return dialog(target, what, o);
    return checkAndSave(target, what, o, o.input);
  }

  /* ── The card ── */

  var painters = []; // what draws each card again

  D.addEventListener('mm:service', function () { painters.forEach(function (paint) { paint(); }); });

  var STEP = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 };

  function off(node) { return node.getAttribute('aria-disabled') === 'true' || node.disabled; }

  function card(root, o) {
    var typedAnswer = null; // of what the fields hold, until they are edited
    var q = function (selector) { return MM.dom.qa(selector, root); };
    var service = function () { return typeof o.service === 'function' ? o.service() : o.service; };
    var toggle = MM.dom.q('.intg-fold', root);
    var body = MM.dom.q('.intg-card-bd', root);
    var radios = q('.ai2-prov');

    function open(on) {
      root.classList.toggle('is-collapsed', !on);
      toggle.setAttribute('aria-expanded', String(on));
      var rows = MM.settings && MM.settings.rows;
      if (rows) (on ? rows.open : rows.close)(body);
      else body.hidden = !on;
    }

    function paintProviders() {
      var chosen = o.providers.chosen();
      radios.forEach(function (radio) {
        var p = radio.getAttribute('data-prov');
        var st = state(p);
        radio.setAttribute('aria-checked', String(p === chosen));
        radio.tabIndex = p === chosen ? 0 : -1;
        var line = MM.dom.q('.ai2-prov-st', radio);
        line.className = 'ai2-prov-st' + (isBad(st.tone) ? ' is-err' : st.tone === 'off' ? ' is-off' : '');
        line.replaceChildren(el('i'), el('span', null, st.word));
        radio.setAttribute('aria-label', radio.getAttribute('data-name') + ': ' + st.word);
      });
    }

    function paint() {
      var st = typedAnswer || state(service());
      var bad = isBad(st.tone);
      q('[data-conn]').forEach(function (conn) {
        conn.classList.remove('ok', 'warn', 'err', 'off', 'untested', 'is-refused');
        conn.classList.add(st.tone === 'refused' ? 'err' : st.tone);
        if (st.tone === 'refused') conn.classList.add('is-refused');
        conn.setAttribute('title', st.word);
        MM.dom.qa('.conn-dot', conn).forEach(function (dot) {
          dot.setAttribute('role', 'img');
          dot.setAttribute('aria-label', st.word);
        });
        MM.dom.qa('[data-conn-label]', conn).forEach(function (label) {
          label.textContent = st.word;
          label.hidden = !bad && st.tone !== 'off';
          label.setAttribute('aria-hidden', 'true');
        });
      });
      var why = MM.dom.q('.intg-why', root);
      var said = bad ? st.message || st.word : '';
      if (!why && said) {
        why = el('p', 'intg-why', null, { role: 'status' });
        var inner = MM.dom.q('.setg-fold-inner', body) || body;
        inner.insertBefore(why, inner.firstChild);
      }
      if (why) {
        why.classList.toggle('is-warn', st.tone === 'warn');
        why.textContent = said;
        why.hidden = !said;
      }
      var note = MM.dom.q('.intg-said', root);
      var left = st.tone === 'ok' ? st.message : '';
      var acts = MM.dom.q('.intg-acts', root);
      if (!note && left && acts) {
        note = el('p', 'intg-said fld-sub', null, { role: 'status' });
        acts.parentNode.insertBefore(note, acts.nextSibling);
      }
      if (note) {
        note.textContent = left;
        note.hidden = !left;
      }
      if (radios.length) paintProviders();
    }

    MM.dom.qa('[data-intg-toggle]', root).forEach(function (head) {
      head.addEventListener('click', function (e) {
        var other = e.target.closest('button, a, .conn');
        if (other && other !== toggle) return;
        open(root.classList.contains('is-collapsed'));
      });
    });
    q('[data-test-service]').forEach(function (button) {
      button.setAttribute('data-changes', '');
      button.addEventListener('click', function () {
        if (off(button)) return;
        var typed = o.typed && o.typed();
        var edited = !!typed && Object.keys(typed).length > 0;
        test(service(), { typed: typed, button: button }).then(function (answer) {
          typedAnswer = edited && !answer.cancelled ? answer : null;
          paint();
        });
      });
    });
    function edited() {
      if (!typedAnswer) return;
      typedAnswer = null;
      paint();
    }
    root.addEventListener('input', edited);
    root.addEventListener('change', edited);
    radios.forEach(function (radio, i) {
      function choose(at, focus) {
        if (off(radio)) return;
        typedAnswer = null;
        o.providers.choose(at.getAttribute('data-prov'), focus);
        paint();
        if (focus) at.focus();
      }
      radio.addEventListener('click', function () { choose(radio); });
      radio.addEventListener('keydown', function (e) {
        var step = STEP[e.key];
        if (!step || e.altKey || e.shiftKey || e.ctrlKey || e.metaKey) return;
        e.preventDefault();
        choose(radios[(i + step + radios.length) % radios.length], true);
      });
    });
    painters.push(paint);
    check(service()).then(paint);
    paint();
    return { el: root, paint: paint, open: open };
  }

  D.addEventListener('mm:saved', function (e) {
    var keys = e.detail.keys;
    read().then(function (values) {
      Object.keys(standing).forEach(function (service) {
        var reads = service === 'email' ? MAIL_KEYS : needs(service, values);
        if (!reads.some(function (key) { return keys.indexOf(key) !== -1; })) return;
        if (watched[service]) watched[service].failures = 0;
        check(service);
      });
    });
  });
  D.addEventListener('mm:you-shown', look);
  D.addEventListener('visibilitychange', look);

  MM.panel = MM.panel || {};
  MM.panel.services = { state: state, test: test, testable: isSet, save: save, card: card };
})();
