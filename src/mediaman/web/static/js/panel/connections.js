/* The Connections page: whether everything answers, the web address, Plex, TMDB and OMDb each with
   a test, and the way to the services set up where they are used. The places of one service show
   this same page with that card open.

   Needs core/api.js, core/dom.js, panel/save.js, panel/parts.js, panel/controls.js and
   panel/services.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var services = MM.panel.services;
  var SERVICES = ['plex', 'tmdb', 'omdb'];
  var NAMES = { plex: 'Plex', tmdb: 'TMDB', omdb: 'OMDb' };
  var NOUNS = { plex: 'token', tmdb: 'token', omdb: 'key' };
  var SECRET = { plex: 'plex_token', tmdb: 'tmdb_read_token', omdb: 'omdb_api_key' };
  var DIALOGS = {
    plex: { title: 'New Plex token', label: 'Plex token', text: 'In Plex’s settings, or in Preferences.xml.' },
    tmdb: { title: 'New TMDB read token', label: 'TMDB read token', text: 'From themoviedb.org, under Settings, API.' },
    omdb: { title: 'New OMDb API key', label: 'OMDb API key', text: 'Free, from omdbapi.com.' },
  };
  var SETUP_OMDB = { title: 'Set up OMDb', label: 'API key', text: 'Adds Rotten Tomatoes ratings. The key is free, from omdbapi.com.', said: 'OMDb is connected' };
  var FORGOTTEN = {
    plex: 'Nothing plays or syncs until you add one again.',
    tmdb: 'Search, posters and title pages go until you add one again.',
    omdb: 'Rotten Tomatoes ratings go until you add one again.',
  };
  var MAIL = { ses: 'Amazon SES', smtp: 'SMTP' };

  MM.save.keys('connections', ['plex_url', 'plex_token', 'tmdb_read_token', 'omdb_api_key', 'base_url']);

  var page = D.getElementById('cn-page');
  var root = D.getElementById('cn');
  var $ = function (id) { return D.getElementById(id); };
  var q = function (selector) { return MM.dom.q(selector, root); };
  var values = {};
  var held = {}; // what the server knows and the settings do not hold
  var cards = null;
  var asked = 0;

  /* ── Web address and Plex address ── */

  var address = MM.controls.field({
    label: 'Web address', placeholder: 'https://mediaman.example.com',
    onSave: function (v) {
      MM.save.put({ base_url: v.trim() }, { said: 'Web address saved', control: address });
    },
  });
  var plexUrl = MM.controls.field({
    label: 'Plex address', placeholder: 'http://plex:32400',
    onSave: function (v) {
      var typed = v.trim();
      if (!typed) {
        MM.save.put({ plex_url: '' }, { said: 'Plex address removed', control: plexUrl });
        return;
      }
      services.save('plex', { plex_url: typed }, {
        input: plexUrl.el.querySelector('input'),
        button: plexUrl.el.querySelector('button'),
        said: 'Plex address saved',
      }).then(function (done) { if (done.saved) show(plexUrl, typed); });
    },
  });
  $('cn-address').appendChild(address.el);
  $('cn-plex-url').appendChild(plexUrl.el);

  // What has been typed and not saved stays.
  function show(control, value) {
    if (control.mmShown === undefined || control.get() === control.mmShown || control.get() === value) {
      control.set(value);
    }
    control.mmShown = value;
  }

  /* ── What the page says ── */

  function bad(tone) { return tone === 'err' || tone === 'refused' || tone === 'warn'; }

  function clock(iso) {
    var at = new Date(iso);
    var time = at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    return (at.toDateString() === new Date().toDateString() ? ''
      : 'on ' + at.toLocaleDateString('en-GB', { day: 'numeric', month: 'long' }) + ' ') + 'at ' + time;
  }

  function wrong() {
    return SERVICES.filter(function (s) { return bad(services.state(s).tone); })[0];
  }

  function outage() {
    var last = MM.downloading && MM.downloading.last();
    return !!(last && last.chip && last.chip.outage === 'client');
  }

  function aiInUse() { return values.ai_provider === 'anthropic' ? 'anthropic' : 'openai'; }

  // What is wrong, the services set up here before those set up elsewhere.
  function fault() {
    var own = wrong();
    if (own) {
      var tone = services.state(own).tone;
      return {
        service: own,
        title: NAMES[own] + (tone === 'refused' ? ' refused the ' + NOUNS[own]
          : tone === 'warn' ? ' is limiting requests' : ' isn’t answering'),
      };
    }
    if (outage()) {
      return { title: 'NZBGet isn’t answering', open: 'Open NZBGet', to: 'downloads/nzbget' };
    }
    var failing = held.failing || {};
    if (failing.email) {
      var mail = MAIL[values.mail_provider] || 'Mailgun';
      var noun = values.mail_provider === 'smtp' ? 'login' : 'key';
      return {
        title: mail + (failing.email === 'refused' ? ' refused the ' + noun : ' isn’t answering'),
        open: 'Open Email', to: 'settings/email',
      };
    }
    var ai = aiInUse();
    if (failing[ai]) {
      return {
        title: (ai === 'anthropic' ? 'Claude' : 'OpenAI')
          + (failing[ai] === 'refused' ? ' refused the key' : ' isn’t answering'),
        open: 'Open AI', to: 'settings/ai',
      };
    }
    return null;
  }

  function headline() {
    var found = fault();
    if (found) return found.title;
    var unset = ['plex', 'tmdb'].filter(function (s) { return services.state(s).tone === 'off'; })[0];
    if (unset) return NAMES[unset] + ' isn’t set up';
    var waiting = SERVICES.some(function (s) { return services.state(s).tone === 'untested'; });
    return waiting ? 'Checking…' : 'Everything answers';
  }

  var open = MM.dom.el('a', 'gl-btn gl-btn--main', null, { id: 'cn-open', hidden: '' });
  $('cn-again').parentNode.appendChild(open);

  function paintLead() {
    var title = headline();
    MM.dom.setText($('cn-t'), title);
    var found = fault();
    var first = found && found.service;
    $('cn-t').classList.toggle('gl-amber', !!found);
    var when = '';
    if (first === 'plex' && services.state('plex').tone === 'err') {
      if (held.plex_reached_at) when = 'mediaman last reached it ' + clock(held.plex_reached_at) + '.';
    } else if (!found && held.checked_at && title !== 'Checking…') {
      when = 'Last checked ' + clock(held.checked_at) + '.';
    }
    MM.dom.setText($('cn-when'), when);
    $('cn-when').hidden = !when;
    $('cn-again').hidden = !first;
    open.hidden = !(found && found.to);
    if (found && found.to) {
      open.setAttribute('href', '/?you=' + found.to);
      MM.dom.setText(open, found.open);
    }
  }

  function subOf(service) {
    var st = services.state(service);
    if (bad(st.tone)) {
      return st.tone === 'refused' ? NOUNS[service].charAt(0).toUpperCase() + NOUNS[service].slice(1) + ' refused'
        : st.tone === 'warn' ? 'Rate limited' : 'Isn’t answering';
    }
    if (st.tone === 'off' && service !== 'omdb') return 'Not set up';
    return null;
  }

  function paintCards() {
    SERVICES.forEach(function (service) {
      var card = $('cn-' + service);
      var sub = MM.dom.q('.sub', card);
      var said = subOf(service);
      MM.dom.setText(sub, said || sub.getAttribute('data-says'));
      sub.classList.toggle('gl-amber', !!said);
      var kept = !!values[SECRET[service]];
      MM.dom.setText(q('[data-kept="' + service + '"]'), kept ? 'Saved' : 'Not set up');
      MM.dom.setText(q('[data-newkey="' + service + '"]'), kept ? 'Replace' : 'Add');
      q('[data-forget="' + service + '"]').hidden = !kept;
    });
    var fresh = !values.omdb_api_key;
    var omdb = $('cn-omdb');
    omdb.classList.toggle('is-new', fresh);
    $('cn-set').hidden = !fresh;
    MM.dom.q('.intg-chev', omdb).classList.toggle('is-gone', fresh);
    if (fresh && cards) cards.omdb.open(false);
  }

  function paintLeads() {
    MM.dom.setText($('cn-mail'), MAIL[values.mail_provider] || 'Mailgun');
    MM.dom.setText($('cn-ai'), values.ai_provider === 'anthropic' ? 'Claude' : 'OpenAI');
    var failing = held.failing || {};
    var down = {
      email: failing.email,
      ai: failing[aiInUse()],
      downloads: outage() ? 'down' : '',
    };
    var names = { email: 'Email', ai: 'AI', downloads: 'Downloads' };
    MM.dom.qa('[data-leads]', root).forEach(function (value) {
      var at = value.getAttribute('data-leads');
      var how = down[at];
      var words = (how ? (how === 'refused' ? 'Key refused · ' : 'Isn’t answering · ') : '') + names[at];
      var amber = MM.dom.q('.gl-amber', value);
      // In a span of its own, as the row's own colour wins over one set on the value.
      if (how && !amber) value.replaceChildren(amber = MM.dom.el('span', 'gl-amber'));
      else if (!how && amber) value.replaceChildren();
      MM.dom.setText(how ? amber : value, words);
    });
  }

  function paintTrouble() {
    var box = $('cn-trouble');
    if (box.mmSaid === held.trouble) return;
    box.mmSaid = held.trouble;
    box.replaceChildren();
    if (!held.trouble) return;
    box.appendChild(MM.parts.note({
      title: 'Nothing is deleted from Plex’s libraries', text: held.trouble,
      action: { label: 'Open Libraries', go: 'settings/libraries' },
    }));
  }

  function paint() {
    paintLead();
    paintCards();
    paintLeads();
    paintTrouble();
  }

  /* ── Reading ── */

  function readHeld() {
    var token = ++asked;
    return MM.api.get('/api/panel/connections').then(function (data) {
      if (token !== asked) return;
      held = data;
      paint();
    }, function () {});
  }

  function read() {
    return MM.save.values().then(function (now) {
      values = now;
      show(address, now.base_url || '');
      show(plexUrl, now.plex_url || '');
      wire();
      paint();
      return readHeld();
    });
  }

  function wire() {
    if (cards) return;
    cards = {};
    SERVICES.forEach(function (service) {
      cards[service] = services.card($('cn-' + service), { service: service });
    });
  }

  /* ── Presses ── */

  function newKey(service, options) {
    var said = options.said || NAMES[service] + ' ' + NOUNS[service] + ' saved';
    services.save(service, SECRET[service], Object.assign({}, options, { said: said }))
      .then(function (done) { if (done.saved || done.maybe) read(); });
  }

  function forget(service) {
    var noun = NOUNS[service];
    MM.parts.confirm({ title: 'Remove the ' + NAMES[service] + ' ' + noun + '?', text: FORGOTTEN[service], ok: 'Remove', danger: true })
      .then(function (yes) {
        if (!yes) return;
        var wanted = {};
        wanted[SECRET[service]] = '__CLEAR__';
        MM.save.put(wanted, { said: 'Removed the ' + NAMES[service] + ' ' + noun, undo: false })
          .then(function (done) { if (done.saved) read(); });
      });
  }

  function off(node) { return node.getAttribute('aria-disabled') === 'true'; }

  root.addEventListener('click', function (e) {
    var t = e.target;
    var key = t.closest('[data-newkey]');
    if (key && !off(key)) return newKey(key.getAttribute('data-newkey'), DIALOGS[key.getAttribute('data-newkey')]);
    var gone = t.closest('[data-forget]');
    if (gone && !off(gone)) return forget(gone.getAttribute('data-forget'));
    // Not set up yet, the whole line asks for the key, so it never opens on an empty form.
    var head = t.closest('#cn-omdb.is-new .intg-card-hd');
    if (head) {
      e.stopPropagation();
      var set = $('cn-set');
      if (!off(set)) newKey('omdb', SETUP_OMDB);
    }
  }, true);

  $('cn-again').addEventListener('click', function () {
    var button = $('cn-again');
    var service = wrong();
    if (off(button) || !service) return;
    services.test(service, { button: button }).then(function () {
      paint();
      readHeld();
    });
  });

  /* ── The page ── */

  function arrive(e) {
    if (!e.detail || e.detail.group !== 'connections') return;
    var place = e.detail.path;
    var view = MM.dom.q('#you .you-view[data-view="' + place + '"]');
    if (view && page.parentNode !== view) view.appendChild(page);
    read().then(function () {
      var one = place.split('/')[2];
      if (one && cards[one] && (one !== 'omdb' || values.omdb_api_key)) cards[one].open(true);
    });
  }

  D.addEventListener('mm:you-shown', arrive);
  if (MM.downloading) {
    MM.downloading.subscribe(function () {
      paintLead();
      paintLeads();
    });
  }
  D.addEventListener('mm:service', function (e) {
    paint();
    if (e.detail.state.tone !== 'untested') readHeld();
  });
  D.addEventListener('mm:saved', function () {
    MM.save.values().then(function (now) {
      values = now;
      show(address, now.base_url || '');
      show(plexUrl, now.plex_url || '');
      paint();
    });
  });
})();
