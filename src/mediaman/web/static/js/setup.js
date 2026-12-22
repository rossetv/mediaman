/**
 * setup.js — the first-time setup at /setup: one step on show, the step in the address
 * (/setup/plex) so Back and Forward work, each step saved on Continue with only its own keys,
 * Skip for now on the optional ones, then All set. The Downloads step saves the download client,
 * as Settings → Download clients does.
 *
 * With no users yet the welcome step takes the setup code from the log and the account step
 * makes the first admin; the server says first whether setup may start from here at all. Once
 * signed in, the steps save through PUT /api/settings and check what is typed through
 * POST /api/settings/test/{service}; a save or a check that needs the password again asks for it.
 * `?single=1` is one step on its own, which goes back to Settings → Overview once saved.
 *
 * The Bring your library step starts an import or an adoption on the server and polls it
 * (GET /api/setup/import/{id}), as the Plex sign-in is polled; the keys typed for Sonarr and
 * Radarr go to the server once, for that job only, and are never kept in the page or saved.
 *
 * Exposes MM.setup.checkWords(svc, answer, typed), MM.setup.baseUrl(text),
 * MM.setup.testBody(svc, read), MM.setup.clientBody(read, client, anime),
 * MM.setup.clientWords(results), MM.setup.parse(text), MM.setup.importBody(read),
 * MM.setup.doneLede(missing, done, left),
 * MM.setup.importWords(code, paths) and MM.setup.importPhase(phase, done, total): what a
 * check's answer, a web address, the typed fields and an import's words come to,
 * without the page. MM.setup.watcher(ask) is the polling both the Plex sign-in and an import use.
 *
 * Requires: core/api.js (MM.api), core/dom.js (MM.dom), core/reauth.js (MM.reauth) and
 * password-form.js (MM.password.read).
 */
(function () {
  'use strict';

  window.MM = window.MM || {};

  var APPS = {
    plex: { name: 'Plex', key: 'token', where: 'Copy it again from Plex Web: Get Info → View XML.' }
  };
  var MAIL_NAMES = { mailgun: 'Mailgun', ses: 'Amazon SES', smtp: 'SMTP' };
  /* What each provider needs before it can check or save; the rest of its fields are optional. */
  var MAIL_NEEDS = {
    mailgun: ['mailgun_domain', 'mailgun_from_address', 'mailgun_api_key'],
    ses: ['ses_region', 'ses_from_address', 'ses_access_key_id', 'ses_secret_access_key'],
    smtp: ['smtp_host', 'smtp_from_address']
  };
  var MAIL_KEYS = {
    mailgun: MAIL_NEEDS.mailgun,
    ses: MAIL_NEEDS.ses,
    smtp: ['smtp_host', 'smtp_port', 'smtp_security', 'smtp_from_address', 'smtp_username', 'smtp_password']
  };
  var APP_KEYS = { plex: ['plex_url', 'plex_token'] };
  var SWITCHED_OFF = 'Downloads are switched off on this server. You can skip this.';
  var URL_REFUSED = ['invalid_url', 'ssrf_blocked', 'url_too_long', 'ssrf_refused'];
  var CANT_USE = 'mediaman can’t use that address. Use http:// or https:// and the machine’s name or IP.';
  var OFFLINE = 'Couldn’t reach mediaman. Check your connection and try again.';
  var WAIT = 'Too many checks in a row. Wait a minute and try again.';

  /* ── What does not need the page ── */

  function parse(raw) {
    var text = String(raw || '').trim();
    if (!text) return { empty: true };
    var typedScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(text);
    if (!typedScheme) text = 'http://' + text;
    try {
      var u = new URL(text);
      return {
        scheme: u.protocol.replace(':', ''),
        host: u.hostname,
        port: u.port || (u.protocol === 'https:' ? '443' : '80'),
        creds: Boolean(u.username || u.password),
        typedScheme: typedScheme
      };
    } catch (e) {
      return { bad: true };
    }
  }

  function isLocal(host) {
    return /^(localhost|127\.\d+\.\d+\.\d+|::1|\[::1\])$/i.test(host || '');
  }

  function fail(text, tone) { return { ok: false, tone: tone || 'bad', text: text }; }

  /* "1.41" from Plex's "1.41.0.8992-8463ad060". */
  function plexVersion(v) { return v ? 'Plex Media Server ' + String(v).split('.').slice(0, 2).join('.') : ''; }

  /* Whether a refused save or check says the name in *key* has no address. */
  function notFound(err, key) {
    var detail = err && err.data && Array.isArray(err.data.detail) ? err.data.detail : [];
    return detail.some(function (d) { return d && d.why === 'not_found' && d.loc && d.loc[d.loc.length - 1] === key; });
  }

  function notFoundWords(host) {
    return 'mediaman couldn’t reach that name. Check the spelling of ' + host + ', or use the machine’s IP address, like 192.168.1.20.';
  }

  /* The keys of *svc* as they are typed, for its check and its save. `read(key)` is a field's value. */
  function testBody(svc, read) {
    var keys = svc === 'email' ? ['mail_provider'].concat(MAIL_KEYS[read('mail_provider')] || []) : APP_KEYS[svc];
    var body = {};
    keys.forEach(function (key) {
      var value = String(read(key) || '').trim();
      if (value || key === 'mail_provider') body[key] = value;
    });
    return body;
  }

  /* What one check comes to, for the line under it: {ok, text, sub} or {ok: false, tone, text}.
     `answer` is the reply, or the APIError the call rejected with; `typed` the values it sent. */
  function checkWords(svc, answer, typed) {
    typed = typed || {};
    if (svc === 'email') return mailWords(answer, typed);
    var app = APPS[svc];
    var a = parse(typed[svc + '_url']);
    var where = a.host ? a.host + ':' + a.port : 'that address';
    if (answer && answer.ok === true) return { ok: true, text: 'Connected to ' + (answer.name || 'Plex'), sub: plexVersion(answer.version) };
    var err = answer || {};
    var code = String(err.error || '');
    if (err.status === 429) return fail(WAIT, 'wait');
    if (code === 'network_error') return fail(OFFLINE, 'wait');
    if (code === 'reauth_cancelled') return fail('Not checked: the saved key goes to a new address only once you enter your password.', 'wait');
    if (a.host && isLocal(a.host) && (code === 'connection_refused' || URL_REFUSED.indexOf(code) >= 0)) {
      return fail('Couldn’t reach ' + app.name + ' at ' + where + '. Inside mediaman, localhost is mediaman itself: use the machine’s address, like 192.168.1.20.');
    }
    if (a.host && notFound(err, svc + '_url')) return fail(notFoundWords(a.host));
    if (URL_REFUSED.indexOf(code) >= 0) return fail(CANT_USE);
    if (code === 'connection_refused') return fail('Couldn’t reach ' + app.name + ' at ' + where + '. Check the address and port, and that ' + app.name + ' is running.');
    if (code === 'timeout') return fail(app.name + ' didn’t answer in time. Is the address right, and is the machine on?');
    if (code.indexOf('auth_failed') === 0) return fail(app.name + ' didn’t accept that ' + app.key + '. ' + app.where);
    if (code === 'not_plex' || code === 'bad_reply') return fail('Something answered at that address, but it isn’t ' + app.name + '. Check the port.');
    if (code === 'plex_error') return fail('Plex answered with an error. Try again in a moment.');
    if (code.indexOf('decrypt_failed') === 0) return fail('The saved ' + app.key + ' couldn’t be read. Type it again, then check.');
    var http = /^other: HTTP (\d+)/.exec(code);
    if (http) return fail(app.name + ' answered with an error (HTTP ' + http[1] + '). Check the address, and that it is ' + app.name + '’s.');
    return fail('The check didn’t work. Check the address and ' + app.key + ', then try again.');
  }

  function mailWords(answer, typed) {
    var provider = typed.mail_provider || 'mailgun';
    var name = MAIL_NAMES[provider];
    var host = typed.smtp_host || 'the server';
    var port = typed.smtp_port || (typed.smtp_security === 'tls' ? '465' : '587');
    if (answer && answer.ok === true) {
      if (provider === 'smtp') {
        return typed.smtp_username ? { ok: true, text: 'Signed in to ' + host, sub: 'port ' + port } : { ok: true, text: 'Connected to ' + host, sub: 'port ' + port };
      }
      return { ok: true, text: name + ' is ready to send', sub: 'from ' + (provider === 'ses' ? typed.ses_from_address : typed.mailgun_from_address) };
    }
    var err = answer || {};
    var code = String(err.error || '');
    if (err.status === 429) return fail(WAIT, 'wait');
    if (code === 'network_error') return fail(OFFLINE, 'wait');
    if (code === 'reauth_cancelled') return fail('Not checked: the saved password goes to a new server only once you enter your own.', 'wait');
    if (URL_REFUSED.indexOf(code) >= 0) return fail('mediaman can’t use that server. Use the mail server’s name or IP.');
    if (code === 'host_not_found') return fail('Couldn’t find ' + host + '. Check the server name.');
    if (code === 'timeout') return fail((provider === 'smtp' ? host : name) + ' didn’t answer in time. Is the address right, and is the machine on?');
    if (code === 'connection_refused') {
      return fail(provider === 'smtp' ? 'Couldn’t reach ' + host + ' on port ' + port + '. Check the server and port.' : 'Couldn’t reach ' + name + '. Check mediaman’s internet connection.');
    }
    if (code === 'tls_failed') return fail('Couldn’t make a secure connection to ' + host + '. Check the port and the security setting.');
    if (code === 'not_supported') return fail(host + ' doesn’t offer STARTTLS, or a login. Try TLS on port 465.');
    if (code === 'clock_skew') return fail('This server’s clock is off, so Amazon SES refused the signature. Set the clock right, then check again.');
    if (code === 'invalid_settings') return fail('One of these settings can’t be used. Check the region and the from address.');
    if (code.indexOf('auth_failed') === 0) {
      return fail(provider === 'smtp' ? host + ' didn’t accept that user name and password.' : name + ' didn’t accept that key. Copy it again from your ' + name + ' account.');
    }
    if (code.indexOf('decrypt_failed') === 0) return fail('The saved key couldn’t be read. Type it again, then check.');
    var http = /^other: HTTP (\d+)/.exec(code);
    if (http) return fail(name + ' answered with an error (HTTP ' + http[1] + '). Check the settings, then try again.');
    return fail('The check didn’t work. Check the fields above, then try again.');
  }

  /* What the Downloads step sends for the download client, or null when the saved one already
     holds what is typed. `client` is the saved one, if any; `anime` whether there is an anime
     folder. A blank password is left out, so the saved one is kept. A new client is given the
     categories releases are sent in. */
  function clientBody(read, client, anime) {
    var body = { url: String(read('client_url') || '').trim(), username: String(read('client_username') || '').trim() };
    var password = String(read('client_password') || '').trim();
    if (password) body.password = password;
    if (client) {
      if (!client.enabled) body.enabled = true;
      else if (!password && body.url === client.url && body.username === client.username) return null;
      return body;
    }
    body.kind = 'nzbget';
    body.name = 'NZBGet';
    body.category_movie = 'mm-movies';
    body.category_tv = 'mm-tv';
    if (anime) body.category_anime = 'mm-anime';
    return body;
  }

  /* What the saved client's test comes to: {ok, tone, lines}, the problems and warnings alone. */
  function clientWords(results) {
    var bad = (results || []).filter(function (r) { return r.level !== 'ok'; });
    var problem = bad.some(function (r) { return r.level === 'problem'; });
    if (!bad.length) return { ok: true, lines: ['Saved. Connected to NZBGet'] };
    return { ok: !problem, tone: problem ? 'bad' : 'wait', lines: ['Saved.'].concat(bad.map(function (r) { return r.text; })) };
  }

  /* The web address: its form only, never resolved. */
  function baseUrl(raw) {
    var a = parse(raw);
    if (a.empty) return { ok: false, text: 'Enter the address people open mediaman at, or skip this for now.' };
    if (!a.typedScheme) return { ok: false, text: 'Start it with http:// or https://, like https://mediaman.example.com.' };
    if (a.bad || (a.scheme !== 'http' && a.scheme !== 'https')) return { ok: false, text: 'That isn’t a web address mediaman can use. Start it with http:// or https://.' };
    if (a.creds) return { ok: false, text: 'Leave out the user name and password: just the address.' };
    return { ok: true };
  }

  /* ── What an import says: its progress, its refusals and what it is sent ── */

  var PHASES = { sync: 'Reading your Plex libraries', adopt: 'Adding titles from Plex' };
  var UNITS = { adopt: 'libraries', 'Adding titles': 'titles' };

  /* The words for a phase and its count: {text, count, pct}; pct is null while the total is not known. */
  function importPhase(phase, done, total) {
    var text = PHASES[phase] || String(phase || 'Working').replace(/…$/, '');
    var n = Number(done) || 0, t = Number(total) || 0;
    if (t > 0 && n > t) n = t;
    function num(x) { return x.toLocaleString('en-GB'); }
    return {
      text: text + '…',
      count: t > 0 ? num(n) + ' of ' + num(t) + (UNITS[phase] ? ' ' + UNITS[phase] : '') : '',
      pct: t > 0 ? Math.round((n / t) * 100) : null
    };
  }

  var IMPORT_WORDS = {
    unreachable: 'mediaman couldn’t read Sonarr or Radarr, or one of them didn’t accept its API key. Check each address and key, and that they are running, then try again.',
    bad_url: 'mediaman can’t use one of those addresses. Use http:// or https:// and the machine’s name or IP, with no user name in it.',
    bad_root_map: 'mediaman can’t use that folder map. Put one pair on each line, like /tv=/media/tv.',
    no_room: 'There isn’t enough free space next to mediaman’s database to try the import first. Free some space on the data volume, then try again.',
    schema: 'mediaman’s database can’t take this import yet. Restart mediaman so it can update itself, then try again.',
    busy: 'Another import is already running. Wait for it to finish, then try again.',
    setup_done: 'Setup has already been finished, so a library can’t be brought in from here.',
    expired: 'That import stopped, most likely because mediaman restarted. Try again: what was already brought in is kept.',
    paused: 'Progress isn’t shown because you didn’t enter your password. The import carries on; try again to see it.',
    needs_password: 'Not started: this needs your password.',
    no_app: 'Fill in Sonarr, Radarr or both.',
    no_plex: 'Plex isn’t connected yet. Go back and connect it first.',
    failed: 'The import stopped partway. Try again: what was already brought in is kept.',
    limit: 'Too many tries in a row. Wait a minute and try again.',
    offline: OFFLINE
  };

  /* An import's refusal in plain words; `paths` are the folders mediaman can't see, and `listed`
     says the page shows them already, so they are pointed to rather than named again. */
  function importWords(code, paths, listed) {
    if (code === 'missing_roots') {
      var list = (paths || []).filter(Boolean), one = list.length === 1;
      var which = listed ? (one ? 'the folder marked above' : 'the folders marked above')
        : (one ? 'this folder' : 'these folders') + (list.length ? ': ' + list.join(', ') : '');
      return 'mediaman can’t see ' + which + '. Mount ' + (one ? 'it' : 'each one') + ' in mediaman’s container at the same path ' + (one ? 'it has' : 'they have') + ' in Sonarr or Radarr, or say in the folder map where mediaman sees ' + (one ? 'it' : 'them') + ', then check again.';
    }
    return IMPORT_WORDS[code] || 'The import didn’t work. Try again.';
  }

  /* A refusal the server words itself: which app it could not reach or why an address or a choice
     of folders was refused. Those words name the app and the reason, never a key. Any other code
     gets the page's own words. The command line shares them, and its "run it again" is this
     page's Try again. */
  var OWN_WORDS = ['unreachable', 'bad_url', 'bad_choice', 'bad_root_map'];
  function importError(code, error) {
    var text = error && typeof error.message === 'string' ? error.message.trim() : '';
    if (OWN_WORDS.indexOf(code) < 0 || !text) return importWords(code);
    return text.replace(/\b([Rr])un (?:it )?again\b/g, function (m, r) { return (r === 'R' ? 'T' : 't') + 'ry again'; });
  }

  /* What the Check sends from the typed fields: {body, problem}. Either app, or both; a half-filled one is a problem.
     The folder map goes only when something is typed in it; the server reads it a line at a time. */
  function importBody(read) {
    var body = {}, problem = null, typed = 0;
    ['sonarr', 'radarr'].forEach(function (app) {
      var url = String(read('src-' + app + '-url') || '').trim(), key = String(read('src-' + app + '-key') || '').trim();
      if (!url && !key) return;
      typed += 1;
      var name = app === 'sonarr' ? 'Sonarr' : 'Radarr';
      if (!url && !problem) problem = { id: 'src-' + app + '-url', text: 'Enter the address of ' + name + '.' };
      else if (!key && !problem) problem = { id: 'src-' + app + '-key', text: 'Enter ' + name + '’s API key. You’ll find it in ' + name + ', under Settings → General.' };
      else body[app] = { url: url, key: key };
    });
    if (!typed) problem = { id: 'src-sonarr-url', text: 'Fill in Sonarr, Radarr or both.' };
    var map = String(read('src-root-map') || '').trim();
    if (map) body.root_map = map;
    return { body: body, problem: problem };
  }

  /* The folders a summary says mediaman can't see. */
  function missingRoots(summary) {
    return ((summary && summary.roots) || []).filter(function (r) { return r && r.present === false; }).map(function (r) { return r.path; });
  }

  /* Asks again and again, never with two calls out at once and never while the page is hidden.
     `ask()` makes one call and gives a promise of the wait in ms before the next, or 0 to stop.
     `poke()` asks now unless a call is out or a wait is set, as when the page comes back into view;
     `after(ms)` asks once the wait is over; `stop()` ends it. */
  function watcher(ask) {
    var w = { timer: 0, out: false, over: false };
    function end() {
      w.over = true;
      clearTimeout(w.timer);
      w.timer = 0;
      document.removeEventListener('visibilitychange', w.poke);
    }
    w.poke = function () {
      if (w.over || w.out || w.timer || document.visibilityState === 'hidden') return;
      w.out = true;
      new Promise(function (done) { done(ask()); }).then(function (wait) {
        w.out = false;
        if (w.over) return;
        if (wait > 0) w.after(wait); else end();
      }, function () { w.out = false; end(); });
    };
    w.after = function (ms) {
      clearTimeout(w.timer);
      w.timer = setTimeout(function () { w.timer = 0; w.poke(); }, ms);
    };
    w.stop = end;
    document.addEventListener('visibilitychange', w.poke);
    return w;
  }

  /* The last page's line. *missing* is what the server says downloading lacks, *done* the steps
     done since, and *left* how many of the listed ones are not. */
  function doneLede(missing, done, left) {
    var lacking = { indexer: 'no indexer is set up (Settings, Indexers)', client: 'no download client is set up (Settings, Download clients)', indexer_off: 'no indexer is switched on (Settings, Indexers)', client_off: 'the download client is switched off (Settings, Download clients)', tmdb: 'no TMDB key is saved (Settings, Integrations)' };
    var gaps = (missing || []).filter(function (g) { return g.indexOf('client') !== 0 || !done.apps; }).map(function (g) { return lacking[g]; });
    if (gaps.length) return { gaps: true, text: 'Downloads aren’t ready: ' + gaps.join(', ') + '.' };
    if (!left) return { gaps: false, text: 'Everything is connected.' };
    return { gaps: false, text: (left === 1 ? 'One thing is' : ['', '', 'Two', 'Three', 'Four', 'Five'][left] + ' things are') + ' waiting for you in Settings. mediaman works without them.' };
  }

  MM.setup = {
    doneLede: doneLede,
    checkWords: checkWords, baseUrl: baseUrl, testBody: testBody, clientBody: clientBody, clientWords: clientWords, parse: parse,
    importBody: importBody, importWords: importWords, importError: importError, importPhase: importPhase, missingRoots: missingRoots,
    watcher: watcher
  };

  var card = document.getElementById('su-card');
  if (!card) return;

  /* ── The page ── */

  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  var ORDER = ['welcome', 'account', 'plex', 'libraries', 'source', 'apps', 'email', 'address', 'done'];
  var BAR = ['account', 'plex', 'libraries', 'source', 'apps', 'email', 'address'];
  var NAMES = { account: 'Account', plex: 'Plex', libraries: 'Libraries', source: 'Import', apps: 'Downloads', email: 'Email', address: 'Web address' };
  var REAUTH = { title: 'Enter your password to keep going' };
  var POLL_MS = 2000;
  var TICK = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="m4 8.4 2.6 2.6L12 5.4"/></svg>';
  var BANG = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5M12 16.4v.1"/></svg>';
  var CLOCK = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.2 2"/></svg>';
  var reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
  var single = card.hasAttribute('data-single');
  /* Where a step on its own goes back to: Overview, or Watch when Watch opened it. */
  var RETURN = card.getAttribute('data-return') || '/settings/overview';
  var cur = null;
  var S = {
    code: '', hasUsers: false, done: {}, skipped: [], saved: {},
    plex: null, server: '', version: '', libs: [], chosen: {}, libsState: 'new',
    client: null, clientRead: null, clientRes: null, mail: 'mailgun', mailRes: null,
    src: { view: 'choose', flow: '', kind: '', job: '', state: '', summary: null, done: false, poll: null, rows: null, stopping: null, asked: false, retry: '', empty: false }
  };

  function esc(t) { return String(t).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function say(t) { var el = $('#su-said'); el.textContent = ''; setTimeout(function () { el.textContent = t; }, 50); }
  function stepEl(n) { return $('.su-step[data-step="' + n + '"]'); }
  function val(key) {
    var el = document.getElementById(key);
    if (el) return el.value;
    var seg = $('[role="radiogroup"][data-key="' + key + '"] [aria-checked="true"]');
    return seg ? seg.getAttribute('data-value') : '';
  }
  function put(body) { return MM.reauth.run(function () { return MM.api.put('/api/settings', body); }, REAUTH); }

  /* ── Showing a step: the old one lifts out, the new one rises in ── */
  function show(name, instant) {
    var next = stepEl(name), prev = cur && cur !== next && !cur.hidden ? cur : null;
    function swap() {
      if (prev) { prev.hidden = true; prev.classList.remove('is-out', 'is-in'); }
      next.classList.remove('is-in');
      next.hidden = false;
      void next.offsetWidth;
      if (!instant && !reduce.matches) next.classList.add('is-in');
      cur = next;
      head(name);
      enter(name);
      if (instant) return;
      var focus = name === 'account' ? $('#su-user') : name === 'welcome' ? $('#su-code') : $('.su-title', next);
      if (focus === $('.su-title', next)) focus.setAttribute('tabindex', '-1');
      focus.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
    if (prev && !instant && !reduce.matches) { prev.classList.add('is-out'); setTimeout(swap, 150); } else swap();
  }

  function go(name, replace) {
    var url = '/setup/' + name + (single ? '?single=1' + (RETURN === '/' ? '&back=watch' : '') : '');
    if (location.pathname + location.search !== url) history[replace ? 'replaceState' : 'pushState']({ step: name }, '', url);
    show(name);
  }

  function head(name) {
    var i = BAR.indexOf(name);
    card.setAttribute('data-now', name);
    $('#su-brand').hidden = single || ['welcome', 'stop', 'done'].indexOf(name) < 0;
    $('#su-bar').hidden = single || i < 0;
    $('#su-single').hidden = !single;
    $$('.su-dots > li').forEach(function (li) {
      var s = li.getAttribute('data-for');
      li.classList.toggle('is-now', s === name);
      li.classList.toggle('is-done', s !== name && Boolean(S.done[s]));
      li.classList.toggle('is-skipped', s !== name && !S.done[s] && S.skipped.indexOf(s) >= 0);
      if (s === name) li.setAttribute('aria-current', 'step'); else li.removeAttribute('aria-current');
    });
    if (i >= 0) {
      $('#su-bar-n').textContent = 'Step ' + (i + 1) + ' of ' + BAR.length;
      $('#su-bar-name').textContent = NAMES[name];
      $('#su-track').style.setProperty('--p', ((i + 1) / BAR.length) * 100 + '%');
    }
    $$('[data-back], [data-skip]', stepEl(name)).forEach(function (b) { b.hidden = single; });
    document.title = (NAMES[name] ? NAMES[name] + ' · ' : '') + 'Set up · mediaman';
    refreshNext(name);
  }

  /* Continue: off until the step has something to save; "Save anyway" after a failed check. */
  function refreshNext(name) {
    var btn = $('.su-next', stepEl(name));
    if (!btn) return;
    var lbl = $('.btn-label', btn);
    if (!lbl.getAttribute('data-base')) lbl.setAttribute('data-base', lbl.textContent);
    /* The library step on its own has nothing to save: the import saved what it brought. */
    var text = single ? (name === 'source' ? 'Done' : 'Save') : lbl.getAttribute('data-base'), can = true;
    if (name === 'plex') can = Boolean(S.plex);
    if (name === 'libraries') can = S.libsState === 'ready' && chosenIds().length > 0;
    if (name === 'source') can = S.src.done || Boolean(S.sourceMarker);
    if (name === 'apps') can = Boolean(val('client_url').trim());
    if (name === 'email') { can = mailFilled(); if (S.mailRes === 'err') text = 'Save anyway'; }
    btn.disabled = !can;
    lbl.textContent = text;
  }

  function enter(name) {
    if (name === 'libraries' && S.libsState !== 'ready' && S.libsState !== 'loading') loadLibs();
    if (name === 'plex') plexEnter();
    if (name === 'source') srcEnter();
    if (name === 'apps') clientEnter();
    if (name === 'done') {
      renderDone();
      MM.api.get('/api/settings').then(function (saved) { S.saved = saved || S.saved; renderDone(); }, function () {});
      MM.api.get('/api/setup/state').then(function (state) {
        S.missing = (state.progress && state.progress.missing) || S.missing;
        renderDone();
      }, function () {});
      if (S.done.plex && (!S.server || !S.libs.length)) plexInfo().then(renderDone);
    }
  }

  /* A line at the top of a step for what no one field can put right. */
  function stepMsg(form, text, tone) {
    var msg = $('.su-step-msg', form);
    if (!text) { if (msg) msg.hidden = true; return; }
    if (!msg) {
      msg = document.createElement('div');
      msg.className = 'login-msg su-step-msg';
      msg.setAttribute('role', 'alert');
      var body = $('.su-body', form);
      body.insertBefore(msg, $('.su-lede', body).nextSibling);
    }
    msg.classList.toggle('is-wait', tone === 'wait');
    msg.innerHTML = (tone === 'wait' ? CLOCK : BANG) + '<span>' + esc(text) + '</span>';
    msg.hidden = false;
  }

  function busy(form, on) {
    if (on) form.setAttribute('data-busy', ''); else form.removeAttribute('data-busy');
    $$('.su-next, .su-reload', form).forEach(function (b) {
      if (on) b.setAttribute('aria-disabled', 'true'); else b.removeAttribute('aria-disabled');
    });
  }

  /* The words for a save that did not go, with each refused address marked where it was typed. */
  function saveFailed(form, err) {
    var refused = err && err.data && Array.isArray(err.data.detail) ? err.data.detail : [];
    var first = null;
    refused.forEach(function (d) {
      var key = d && d.loc && d.loc[d.loc.length - 1];
      var input = key && document.getElementById(key);
      if (!input) return;
      var host = d.why === 'not_found' && parse(input.value).host;
      markField(input, key === 'base_url' ? baseUrl(input.value).text || 'That isn’t a web address mediaman can use.' : host ? notFoundWords(host) : CANT_USE);
      first = first || input;
    });
    if (first) { stepMsg(form, ''); first.focus(); return; }
    var code = err && err.error;
    var text = code === 'network_error' ? OFFLINE
      : code === 'reauth_cancelled' ? 'Not saved: saving needs your password. Save again, or skip this for now.'
      : err && err.status === 429 ? 'Too many saves in a row. Wait a minute and try again.'
      : 'Couldn’t save this step. Try again.';
    stepMsg(form, text, code === 'reauth_cancelled' || (err && err.status === 429) ? 'wait' : 'bad');
  }

  function markField(input, text) {
    var box = input.closest('.login-box');
    var hint = input.closest('.login-field').querySelector('.su-hint');
    box.classList.add('is-bad');
    input.setAttribute('aria-invalid', 'true');
    if (!hint) {
      hint = document.createElement('p');
      hint.className = 'su-hint';
      hint.setAttribute('data-made', '');
      box.parentNode.appendChild(hint);
    }
    if (!hint.id) hint.id = input.id + '-hint';
    input.setAttribute('aria-describedby', hint.id);
    if (!hint.hasAttribute('data-base') && !hint.hasAttribute('data-made')) hint.setAttribute('data-base', hint.innerHTML);
    hint.classList.remove('is-warn');
    hint.classList.add('is-bad');
    hint.textContent = text;
  }

  function unmarkField(input) {
    var box = input.closest('.login-box');
    var field = input.closest('.login-field');
    var hint = field && field.querySelector('.su-hint');
    if (box) box.classList.remove('is-bad');
    input.removeAttribute('aria-invalid');
    if (input.getAttribute('aria-describedby') === 'acct-msg') input.removeAttribute('aria-describedby');
    if (!hint || !hint.classList.contains('is-bad')) return;
    hint.classList.remove('is-bad');
    if (hint.hasAttribute('data-made')) hint.textContent = '';
    else hint.innerHTML = hint.getAttribute('data-base');
  }

  /* Saved, so on to the next step; on its own, back to Overview. */
  function saved(name) {
    S.done[name] = true;
    if (name === 'source') S.sourceMarker = true;
    S.skipped = S.skipped.filter(function (s) { return s !== name; });
    if (single) { location.href = RETURN; return; }
    go(ORDER[ORDER.indexOf(name) + 1]);
  }

  function save(form, name, body) {
    busy(form, true);
    stepMsg(form, '');
    put(body).then(function () {
      busy(form, false);
      saved(name);
    }, function (err) {
      busy(form, false);
      saveFailed(form, err);
    });
  }

  function skip(name) {
    var form = stepEl(name);
    var list = S.skipped.indexOf(name) >= 0 ? S.skipped : S.skipped.concat(name);
    busy(form, true);
    put({ setup_skipped: list }).then(function () {
      busy(form, false);
      S.skipped = list;
      delete S.done[name];
      go(ORDER[ORDER.indexOf(name) + 1]);
    }, function (err) {
      busy(form, false);
      saveFailed(form, err);
    });
  }

  /* ── Step 0: whether setup may start from here, and the code from the log ── */
  var RESTART = 'docker compose restart mediaman';
  var STOPS = {
    http: { tone: 'warn', title: 'Can’t sign you in here',
      text: 'You opened mediaman over plain http from another machine, and your browser won’t keep a secure sign-in there. Add this line to the environment section of your compose file, then restart mediaman.',
      code: 'MEDIAMAN_FORCE_SECURE_COOKIES: "false"', fine: 'Or open it at http://localhost and the port you published, on the machine mediaman runs on. Take the line out once you use https.' },
    closed: { tone: 'warn', title: 'Setup has closed',
      text: 'Setup has closed to keep mediaman safe. Restart mediaman (in your Docker app, or docker compose restart), then reload this page and type the new setup code from its log.',
      code: RESTART, fine: 'Setup stays open for 30 minutes after mediaman starts with no account.', btn: 'Reload' },
    spent: { tone: 'warn', title: 'That code no longer works',
      text: 'The setup code was typed wrong too many times, so it stopped working. Wait a minute, then reload this page and type the new code from mediaman’s log. For a new code at once, restart mediaman:',
      code: RESTART, fine: 'mediaman writes a new code in its log a minute after one stops working, and at each start.', btn: 'Reload' },
    taken: { tone: 'bad', title: 'mediaman already has an admin',
      text: 'Someone has already set it up. If that wasn’t you, stop mediaman, delete its mediaman-data volume and start again.',
      code: '', fine: 'The account’s creation is in the audit history, with the address it came from.', btn: 'Go to sign in' },
    away: { tone: 'warn', title: 'Open mediaman at its home address',
      text: 'To finish setup, open mediaman at its home address on your network, not through a proxy or tunnel. Fill in this pattern with the address of the machine mediaman runs on and the port you published for it:',
      code: 'http://<machine’s address>:<published port>', pattern: true, fine: 'Once your account is made, the proxy works as before.' },
    host: { tone: 'warn', title: 'Open mediaman by its IP address',
      text: 'Setup only opens at an IP address, or at localhost on the machine mediaman runs on, so another site can’t reach it through your browser. Fill in this pattern with the address of the machine mediaman runs on and the port you published for it:',
      code: 'http://<machine’s address>:<published port>', pattern: true, fine: 'To set up at a name instead, add it to MEDIAMAN_ALLOWED_HOSTS in your compose file and restart mediaman.' }
  };
  var stopKind = '';
  function stop(kind) {
    var s = STOPS[kind];
    stopKind = kind;
    $('#su-stop-ico').classList.toggle('is-bad', s.tone === 'bad');
    $('#su-stop-title').textContent = s.title;
    $('#su-stop-text').textContent = s.text;
    $('#su-stop-code').hidden = !s.code;
    $('#su-stop-code-text').textContent = s.code;
    /* A pattern is filled in, not pasted: mediaman can't see its address or published port from behind a proxy. */
    $('#su-copy').hidden = Boolean(s.pattern);
    $('#su-stop-fine').textContent = s.fine;
    $('#su-reload .btn-label').textContent = s.btn || 'Check again';
    show('stop', true);
  }

  function codeHint(text) {
    var input = $('#su-code'), hint = $('#su-code-hint');
    input.closest('.login-box').classList.toggle('is-bad', Boolean(text));
    hint.classList.toggle('is-bad', Boolean(text));
    hint.textContent = text || hint.getAttribute('data-base');
    if (text) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid');
  }

  function wrongCode(err) {
    var left = err.data && err.data.tries_left;
    return 'That isn’t the setup code. Check it in mediaman’s log and type it again.' +
      (typeof left === 'number' && left <= 3 ? (left === 1 ? ' One try left.' : ' ' + left + ' tries left.') : '');
  }

  /* A refusal, a wrong code or a dropped connection, from either of the first two steps. */
  function firstStepFailed(form, err, onWrongCode) {
    var why = err && err.data && err.data.error;
    if (err && (err.status === 403 || err.status === 409) && STOPS[why]) { stop(why); return; }
    if (err && err.error === 'wrong_code') { onWrongCode(wrongCode(err)); return; }
    if (err && err.error === 'too_many_tries') return 'Too many wrong codes from this device. Wait a minute, then type it again.';
    return err && err.error === 'network_error' ? OFFLINE : 'Something went wrong. Try again.';
  }

  function sendCode(form) {
    var input = $('#su-code');
    var typed = input.value.trim();
    if (!typed) { codeHint('Type the setup code from mediaman’s log.'); input.focus(); return; }
    busy(form, true);
    MM.api.post('/api/setup/code', { code: typed }).then(function () {
      busy(form, false);
      S.code = typed;
      go('account');
    }, function (err) {
      busy(form, false);
      var text = firstStepFailed(form, err, function (words) { codeHint(words); input.select(); });
      if (text) codeHint(text);
    });
  }

  /* ── Step 1: the account, with the live rules of Change password ── */
  var LINE_OF = { length: 'length', mix: 'mix', repeats: 'guess', username: 'guess', sequence: 'guess', common: 'common' };
  var refusedLines = {};

  function rule(key, state, text, more) {
    var line = $('.pwd-rule[data-rule="' + key + '"]', stepEl('account'));
    if (!line) return;
    line.className = 'pwd-rule' + (state ? ' is-' + state : '');
    $('.sr-only', line).textContent = state === 'met' ? ', met' : state === 'off' || state === 'bad' ? ', not met' : '';
    if (key === 'mix') return;
    var words = $('.pwd-rule-w', line);
    words.textContent = text || words.getAttribute('data-rest');
    $('.pwd-rule-n', line).textContent = more || '';
  }

  function pwRules() {
    var pw = $('#su-pass').value, user = $('#su-user').value.trim();
    var r = MM.password.read(pw, user), bad = refusedLines.pw === pw ? refusedLines : {};
    var guess = r.holdsUser ? 'It has your username in it' : r.inOrder ? 'Mostly in order, like 12345' : r.different < 6 && r.ok.length ? 'The same few characters repeat' : '';
    rule('length', bad.length ? 'bad' : r.ok.length ? 'met' : r.tooLong ? 'off' : '', r.tooLong ? '1024 bytes at most' : '',
      r.empty || r.tooLong || r.ok.length ? '' : ', ' + r.length + ' so far');
    rule('mix', bad.mix ? 'bad' : r.ok.mix ? 'met' : '');
    $$('.pwd-kinds i, [data-kind="phrase"]', stepEl('account')).forEach(function (k) {
      var name = k.getAttribute('data-kind');
      k.classList.toggle('is-on', Boolean(name === 'phrase' ? r.phrase : r.kinds[name]));
    });
    rule('guess', bad.guess ? 'bad' : r.ok.guess ? 'met' : guess ? 'off' : '', guess || bad.guessText || '');
    rule('common', bad.common ? 'bad' : 'later', bad.common ? 'On the common-password list' : '');
    return { ok: !r.tooLong && r.ok.length && (r.ok.mix || r.unsure.mix) && (r.ok.guess || r.unsure.guess), r: r };
  }

  function why(text) {
    var w = $('#su-pass-why');
    w.textContent = text;
    w.setAttribute('role', text ? 'alert' : 'status');
    w.parentNode.classList.toggle('is-wrong', Boolean(text));
    if (text) $('#su-pass').setAttribute('aria-invalid', 'true'); else $('#su-pass').removeAttribute('aria-invalid');
  }

  function acctMsg(text) {
    var msg = $('#acct-msg');
    $('span', msg).textContent = text || '';
    msg.hidden = !text;
    var user = $('#su-user');
    if (!text && user.getAttribute('aria-describedby') === 'acct-msg') user.removeAttribute('aria-describedby');
  }

  // The username's own refusals say why in #acct-msg, so the field is tied to it while it shows.
  function markUser(user, text) {
    user.closest('.login-box').classList.add('is-bad');
    user.setAttribute('aria-invalid', 'true');
    user.setAttribute('aria-describedby', 'acct-msg');
    acctMsg(text);
    user.focus();
  }

  function createAccount(form) {
    var user = $('#su-user'), pass = $('#su-pass');
    var name = user.value.trim();
    acctMsg('');
    if (name.length < 3) {
      markUser(user, name ? 'Choose a username of 3 characters or more.' : 'Choose a username.');
      return;
    }
    var check = pwRules();
    if (!pass.value) { why('Enter a password.'); pass.focus(); return; }
    if (!check.ok) { why('Pick a password that meets the rules below.'); pass.focus(); return; }
    if (!S.code) { show('welcome'); return; }
    busy(form, true);
    $$('input', form).forEach(function (i) { i.readOnly = true; });
    var sent = pass.value;
    MM.api.post('/api/setup/account', { code: S.code, username: name, password: sent, remember: $('#su-remember').checked }).then(function () {
      busy(form, false);
      S.hasUsers = true;
      S.done.account = true;
      S.user = name;
      pass.value = '';
      return loadProgress().then(function () { go(progressNext()); });
    }, function (err) {
      busy(form, false);
      $$('input', form).forEach(function (i) { i.readOnly = false; });
      var data = (err && err.data) || {};
      if (err && err.error === 'weak_password') {
        var names = data.rules || [];
        refusedLines = { pw: sent };
        names.forEach(function (n) {
          var line = LINE_OF[n];
          if (!line) return;
          refusedLines[line] = true;
          if (line === 'guess' && !refusedLines.guessText) {
            refusedLines.guessText = n === 'username' ? 'It has your username in it' : n === 'sequence' ? 'Mostly in order, like 12345' : 'The same few characters repeat';
          }
        });
        pwRules();
        var issues = data.issues || [];
        why(names.indexOf('common') >= 0 ? 'This password is on the common-password list.' : issues.length === 1 ? String(issues[0]) : 'This password doesn’t meet the rules below.');
        pass.focus();
        return;
      }
      if (err && err.error === 'invalid_username') {
        markUser(user, 'Choose a username of 3 to 64 characters.');
        return;
      }
      var text = firstStepFailed(form, err, function (words) {
        S.code = '';
        go('welcome', true);
        codeHint(words);
      });
      if (text) acctMsg(text);
    });
  }

  /* ── Step 2: Plex ── */
  var signIn = null;

  function plexView(view) {
    $('#plex-signin').hidden = view !== 'idle';
    $('#plex-note').hidden = view !== 'idle';
    $('#plex-wait').hidden = view !== 'wait';
    $('#plex-found').hidden = view !== 'found';
    $('#plex-or').hidden = view === 'found';
    if (view !== 'idle') $('#plex-fail').hidden = true;
  }

  /* The found card: the server's name, its address as saved, and its version where known. */
  function plexFound() {
    var a = parse(S.saved.plex_url);
    $('#plex-found-name').textContent = S.server || 'Your Plex server';
    $('#plex-found-sub').textContent = a.host ? a.host + ':' + a.port : '';
    $('#plex-found-ver').textContent = plexVersion(S.version);
    $('#plex-found-ver').hidden = !S.version;
  }

  /* The server's name and its libraries, from Plex, for a step that names them after a reload. */
  var plexAsked = null;
  function plexInfo() {
    if (!plexAsked) {
      plexAsked = MM.api.get('/api/plex/libraries').then(function (r) {
        if (r && r.server) S.server = r.server;
        if (r && Array.isArray(r.libraries) && !S.libs.length) S.libs = r.libraries.filter(function (l) { return l && l.id !== undefined; });
      }, function () { plexAsked = null; });
    }
    return plexAsked;
  }

  function plexEnter() {
    if (signIn || !$('#plex-manual').hidden) return;
    if (S.done.plex && S.saved.plex_url) {
      S.plex = S.plex || 'saved';
      plexFound();
      plexView('found');
      refreshNext('plex');
      if (!S.server) plexInfo().then(function () { if (cur === stepEl('plex') && !$('#plex-found').hidden) plexFound(); });
    }
  }

  function plexFail(text) {
    plexView('idle');
    $('span', $('#plex-fail')).textContent = text;
    $('#plex-fail').hidden = false;
    say(text);
  }

  function stopSignIn() {
    if (!signIn) return;
    if (signIn.watch) signIn.watch.stop();
    signIn = null;
  }

  /* Opened by the press itself, before the server has answered, or a pop-up blocker stops it. */
  function openTab() {
    var tab = window.open('', '_blank');
    if (!tab) return null;
    tab.opener = null;
    try {
      tab.document.title = 'Opening Plex…';
      tab.document.documentElement.style.colorScheme = 'dark';
      tab.document.body.style.font = '16px system-ui, sans-serif';
      tab.document.body.style.margin = '24px';
      tab.document.body.textContent = 'Opening Plex…';
    } catch (e) { /* A browser that keeps the new tab apart: it opens blank until it is sent on. */ }
    return tab;
  }

  function sendTab(tab, url) {
    if (!tab || tab.closed) return false;
    try {
      /* A link, as setting its location would tell Plex the address of this page. */
      var link = tab.document.createElement('a');
      link.rel = 'noreferrer';
      link.href = url;
      tab.document.body.appendChild(link);
      link.click();
      return true;
    } catch (e) {
      return false;
    }
  }

  var PLEX_FAILED = {
    expired: 'The Plex sign-in ran out of time. Sign in again.',
    no_server: 'That Plex account has no server of its own. Sign in with the account that runs your Plex server, or type the address and token instead.',
    unreachable: 'mediaman found your server but couldn’t reach it at any of its addresses. Type the address and token instead.',
    signin_rejected: 'Plex didn’t accept the sign-in. Sign in again.',
    plex_unavailable: 'Couldn’t reach plex.tv. Check mediaman’s internet connection, then sign in again.',
    save_failed: 'mediaman found your server but couldn’t save it. Sign in again.'
  };

  function startSignIn() {
    stopSignIn();
    var tab = openTab();
    plexView('wait');
    $('#plex-wait').focus({ preventScroll: true });
    $('#plex-wait-h').textContent = 'Opening Plex…';
    $('#plex-wait-s').textContent = 'Plex’s page opens in a new tab.';
    var mine = signIn = { id: '', watch: null };
    MM.reauth.run(function () { return MM.api.post('/api/setup/plex/pin', {}); }, REAUTH).then(function (pin) {
      if (signIn !== mine) { if (tab) tab.close(); return; }
      if (!sendTab(tab, pin.url)) {
        if (tab) tab.close();
        stopSignIn();
        plexFail('Your browser didn’t open the Plex tab. Allow pop-ups for mediaman and sign in again, or type the address and token instead.');
        return;
      }
      $('#plex-wait-h').textContent = 'Waiting for Plex…';
      $('#plex-wait-s').textContent = 'Approve mediaman in the Plex tab, then come back here.';
      say('Waiting for Plex');
      mine.id = pin.id;
      mine.watch = watcher(function () { return poll(mine); });
      mine.watch.after(POLL_MS);
    }, function (err) {
      if (tab) tab.close();
      if (signIn !== mine) return;
      stopSignIn();
      if (err && err.error === 'reauth_cancelled') { plexView('idle'); return; }
      plexFail(err && err.status === 429 ? 'Too many sign-ins in a row. Wait a while, then sign in again.'
        : err && err.error === 'network_error' ? OFFLINE : PLEX_FAILED.plex_unavailable);
    });
  }

  /* One ask of the sign-in; the wait before the next, or 0 once it is over. */
  function poll(mine) {
    return MM.reauth.run(function () { return MM.api.get('/api/setup/plex/pin/' + encodeURIComponent(mine.id)); }, REAUTH).then(function (r) {
      if (signIn !== mine) return 0;
      if (r.state === 'ok') {
        stopSignIn();
        S.plex = 'auto';
        S.server = r.server || '';
        S.version = r.version || '';
        S.done.plex = true;
        plexFound();
        $('#plex-found-sub').textContent = 'Found through your Plex sign-in';
        /* The address it saved is in the settings, as Settings shows it. */
        MM.api.get('/api/settings').then(function (saved) {
          S.saved = saved || S.saved;
          if (S.plex === 'auto' && !$('#plex-found').hidden) plexFound();
        }, function () {});
        plexView('found');
        $('#plex-manual').hidden = true;
        refreshNext('plex');
        say('Connected to ' + (S.server || 'Plex'));
        /* The waiting status is gone; unless the person went elsewhere, Continue is next. */
        var at = document.activeElement;
        if (!at || at === document.body || $('#plex-wait').contains(at)) $('.su-next', stepEl('plex')).focus({ preventScroll: true });
        return 0;
      }
      if (r.state === 'failed') { stopSignIn(); plexFail(PLEX_FAILED[r.reason] || PLEX_FAILED.expired); return 0; }
      if (r.state === 'testing') {
        $('#plex-wait-h').textContent = 'Finding your server…';
        $('#plex-wait-s').textContent = r.servers && r.servers.length ? 'Trying ' + r.servers.join(', ') : 'Trying its addresses';
      }
      return POLL_MS;
    }, function (err) {
      if (signIn !== mine) return 0;
      if (err && err.error === 'reauth_cancelled') { stopSignIn(); plexView('idle'); return 0; }
      /* A dropped answer is asked again; a refused one ends the sign-in. */
      if (err && (err.error === 'network_error' || err.status === 429)) return POLL_MS * 2;
      stopSignIn();
      plexFail('The Plex sign-in stopped. Sign in again.');
      return 0;
    });
  }

  function plexManual(open) {
    var m = $('#plex-manual'), t = $('#plex-manual-toggle');
    m.hidden = !open;
    t.setAttribute('aria-expanded', String(open));
    t.textContent = open ? 'Sign in with Plex instead' : 'Type the address and token instead';
    $('#plex-auto').hidden = open;
    if (open) {
      stopSignIn();
      plexView('idle');
      if (S.plex !== 'manual') S.plex = null;
      $('#plex_url').focus();
    } else if (S.plex === 'manual') {
      S.plex = null;
    }
    plexEnter();
    refreshNext('plex');
  }

  /* ── Step 3: libraries ── */
  function chosenIds() { return S.libs.filter(function (l) { return S.chosen[l.id]; }).map(function (l) { return String(l.id); }); }

  function loadLibs() {
    S.libsState = 'loading';
    $('#lib-fail').hidden = true;
    $('#lib-none').hidden = true;
    $('#lib-pills').innerHTML = [96, 108, 84, 76].map(function (w) { return '<span class="lib-pill is-skel" style="--w:' + w + 'px" aria-hidden="true">·</span>'; }).join('');
    $('#lib-count').textContent = 'Loading…';
    libFrom();
    refreshNext('libraries');
    MM.api.get('/api/plex/libraries?counts=1').then(function (r) {
      if (r.server) S.server = r.server;
      libFrom();
      S.libs = (r.libraries || []).filter(function (l) { return l && l.id !== undefined; });
      var saved = Array.isArray(S.saved.plex_libraries) ? S.saved.plex_libraries.map(String) : [];
      S.chosen = {};
      if (saved.length) {
        S.libs.forEach(function (l) { if (saved.indexOf(String(l.id)) >= 0) S.chosen[l.id] = true; });
      } else {
        /* Films and TV to start with: the first library of each. */
        ['movie', 'show'].forEach(function (type) {
          var first = S.libs.filter(function (l) { return l.type === type; })[0];
          if (first) S.chosen[first.id] = true;
        });
      }
      S.libsState = 'ready';
      renderLibs();
    }, function (err) {
      S.libsState = 'fail';
      $('#lib-pills').innerHTML = '';
      $('#lib-count').textContent = '';
      $('#lib-fail-t').textContent = err && err.error === 'plex_not_configured'
        ? 'Plex isn’t connected yet. Go back and connect it first.'
        : err && err.error === 'network_error' ? OFFLINE : 'Couldn’t load your libraries from Plex. Plex may be busy.';
      $('#lib-retry').hidden = err && err.error === 'plex_not_configured';
      $('#lib-fail').hidden = false;
      refreshNext('libraries');
    });
  }

  function libFrom() {
    $('#lib-from').innerHTML = S.server ? 'From <b>' + esc(S.server) + '</b>' : 'From your Plex server';
  }

  function renderLibs() {
    if (!S.libs.length) {
      $('#lib-pills').innerHTML = '';
      $('#lib-count').textContent = '';
      $('#lib-fail-t').textContent = 'Plex has no libraries yet. Add one in Plex, then try again.';
      $('#lib-retry').hidden = false;
      $('#lib-fail').hidden = false;
      S.libsState = 'fail';
      refreshNext('libraries');
      return;
    }
    $('#lib-pills').innerHTML = S.libs.map(function (l) {
      var on = Boolean(S.chosen[l.id]);
      var ico = l.type === 'movie' ? 'i-film' : l.type === 'show' ? 'i-tv' : 'i-folder-tree';
      var n = typeof l.count === 'number' ? '<span class="lib-pill-count">' + esc(l.count.toLocaleString('en-GB')) + '</span>' : '';
      return '<button type="button" class="lib-pill' + (on ? ' on' : '') + '" aria-pressed="' + on + '" data-lib="' + esc(l.id) + '"><svg class="ico" aria-hidden="true"><use href="#' + ico + '"/></svg>' + esc(l.title) + n + '</button>';
    }).join('');
    libCount();
  }

  function libCount() {
    var n = chosenIds().length;
    $('#lib-count').textContent = n + ' of ' + S.libs.length + ' chosen';
    $('#lib-none').hidden = n > 0;
    refreshNext('libraries');
  }

  /* ── Step 4: bring your library ── */
  var src = S.src;
  var KINDS = [['movie', 'Films'], ['tv', 'TV shows'], ['anime', 'Anime']];
  var FOLDER_EXAMPLES = { movie: '/media/films', tv: '/media/tv', anime: '/media/anime' };
  var WAITING = ['paused', 'needs_password', 'limit', 'offline', 'busy'];

  function srcSay(t) { if (cur === stepEl('source')) say(t); }

  /* The code a refused call comes to: the server's own, or one for a dropped connection, a wait or a cancelled password. */
  function errCode(err) {
    if (!err) return '';
    if (err.status === 429) return 'limit';
    if (err.error === 'network_error') return 'offline';
    if (err.error === 'reauth_cancelled') return 'needs_password';
    return typeof err.error === 'string' && !/^http_/.test(err.error) ? err.error : '';
  }

  /* A line for what went wrong; `retry` names what its Try again does, or '' for none. */
  function srcFail(code, retry, paths, text) {
    var words = text || importWords(code, paths);
    src.retry = retry;
    $('#src-fail-t').textContent = words;
    $('#src-retry').hidden = !retry;
    $('#src-fail').classList.toggle('is-wait', WAITING.indexOf(code) >= 0);
    $('#src-fail').hidden = false;
    srcSay(words);
  }

  function srcFailClear() { $('#src-fail').hidden = true; }

  function srcStopPoll() {
    if (!src.poll) return;
    src.poll.stop();
    src.poll = null;
  }

  function srcForget() {
    srcStopPoll();
    src.job = '';
    src.state = '';
    src.kind = '';
    src.summary = null;
  }

  function srcView(view) {
    src.view = view;
    $('#src-choose').hidden = view !== 'choose';
    $('#src-arr').hidden = view !== 'arr';
    $('#src-plex').hidden = view !== 'plex';
    $('#src-lede').hidden = view !== 'choose';
    if (view !== 'choose') srcTmdbShow();
    /* The Plex folders serve adopting and starting empty, which reads no token. */
    $$('[data-adopt]', stepEl('source')).forEach(function (el) { el.hidden = src.empty; });
    $$('[data-empty]', stepEl('source')).forEach(function (el) { el.hidden = !src.empty; });
    $('#src-tmdb').hidden = src.empty;
    srcRender();
  }

  /* What is on show follows the job's state: the form, its progress, or what it came to. */
  function srcRender() {
    var st = src.state, running = st === 'running' || st === 'applying';
    $$('.su-src-in, .su-src-top', stepEl('source')).forEach(function (el) { el.hidden = Boolean(st); });
    $('#src-job').hidden = !st || src.view === 'choose';
    $('#src-prog').hidden = !running;
    /* Reading Plex can't stop part way, so a scan offers no Cancel; Back still leaves it running. */
    $('#src-cancel').hidden = Boolean(src.stopping) || src.kind === 'scan';
    $('#src-result').hidden = running || !st;
    if (st === 'ready' || st === 'done') srcResult();
    refreshNext('source');
  }

  function srcProgress(r) {
    var p = importPhase(r.phase, r.done, r.total), title = $('#src-prog-t'), bar = $('#src-prog-bar');
    var changed = title.textContent !== p.text;
    title.textContent = p.text;
    $('#src-prog-n').textContent = p.count;
    bar.classList.toggle('is-wait', p.pct === null);
    if (p.pct === null) bar.removeAttribute('aria-valuenow'); else bar.setAttribute('aria-valuenow', String(p.pct));
    $('#src-prog-fill').style.setProperty('--p', (p.pct === null ? 100 : p.pct) + '%');
    if (changed) srcSay(p.text);
  }

  function srcStat(label, n) { return '<div><dt>' + esc(label) + '</dt><dd>' + esc(Number(n || 0).toLocaleString('en-GB')) + '</dd></div>'; }

  function srcResult() {
    var sum = src.summary || {}, done = src.state === 'done', arr = src.flow === 'arr';
    var missing = arr ? missingRoots(sum) : [];
    var found = (Number(sum.series) || 0) + (Number(sum.movies) || 0);
    var skipped = sum.skipped || [], skippedN = sum.skipped_total || skipped.length;
    /* Finished with nothing in: not a success, so no tick; what was left out, and a way back, are offered. */
    var none = done && found === 0;
    var html = '<h3 class="su-res-h">' + (none ? 'Nothing came across' : done ? '<span class="su-ok">' + TICK + '<span>Brought in</span></span>' : 'Here’s what would come across') + '</h3>';
    if (none) {
      html += '<div class="login-msg is-wait" role="status">' + BANG + '<span>' + (skippedN
        ? 'None of your titles could be brought in. The list below says why for each one. Go back to choose another folder, or continue and start empty.'
        : 'There was nothing in the folders you chose to bring in. Go back to choose another folder, or continue and start empty.') + '</span></div>';
    }
    html += '<dl class="su-stats">' + srcStat('Shows', sum.series) + srcStat('Films', sum.movies) +
      (arr ? srcStat('Episodes with files', sum.episodes_with_files) : '') + srcStat('Still wanted', sum.wanted) + '</dl>';
    if (!done) html += '<p class="su-fine">Still wanted: marked in your apps, but with no file yet.</p>';
    if (arr && sum.profiles && sum.profiles.length) {
      html += '<p class="su-fine">Quality profiles: ' + esc(sum.profiles.map(function (p) { return p && p.name || p; }).join(', ')) + '</p>';
    }
    if (arr && sum.roots && sum.roots.length) {
      html += '<ul class="su-roots" aria-label="Root folders">' + sum.roots.map(function (r) {
        return '<li><code>' + esc(r.path) + '</code>' + (r.present ? '<span class="su-tag is-ok">' + TICK + 'Found</span>' : '<span class="su-tag is-warn">Can’t see it</span>') + '</li>';
      }).join('') + '</ul>';
    }
    if (missing.length && !done) html += '<div class="login-msg is-wait">' + CLOCK + '<span>' + esc(importWords('missing_roots', missing, true)) + '</span></div>';
    if (skippedN) {
      html += '<details class="su-skipped"' + (none ? ' open' : '') + '><summary>' + skippedN.toLocaleString('en-GB') + (skippedN === 1 ? ' title' : ' titles') + ' can’t come across</summary><ul>' +
        skipped.map(function (s) { return '<li><b>' + esc(s.title) + '</b><span>' + esc(s.reason) + '</span></li>'; }).join('') +
        (skippedN > skipped.length ? '<li class="su-more">and ' + (skippedN - skipped.length).toLocaleString('en-GB') + ' more</li>' : '') + '</ul></details>';
    }
    /* Titles that did come across, less some files: a note of their own, not among those that couldn't. */
    var partial = sum.partial || [], partialN = sum.partial_total || partial.length;
    if (partialN) {
      html += '<details class="su-skipped"><summary>' + partialN.toLocaleString('en-GB') + (partialN === 1 ? ' title came' : ' titles came') + ' across with some files left out</summary><ul>' +
        partial.map(function (s) { return '<li><b>' + esc(s.title) + '</b><span>' + esc(s.reason) + '</span></li>'; }).join('') +
        (partialN > partial.length ? '<li class="su-more">and ' + (partialN - partial.length).toLocaleString('en-GB') + ' more</li>' : '') + '</ul></details>';
    }
    var notes = sum.notes || [], notesMore = (sum.notes_total || notes.length) - notes.length;
    if (done && arr) html += '<p class="su-fine">Now stop Sonarr and Radarr, or they download again what mediaman deletes.</p>';
    notes.forEach(function (n) { html += '<p class="su-fine">' + esc(n) + '</p>'; });
    if (notesMore > 0) html += '<p class="su-fine">and ' + notesMore.toLocaleString('en-GB') + ' more ' + (notesMore === 1 ? 'note' : 'notes') + '</p>';
    if (none) html += '<div class="su-res-acts"><button type="button" class="su-link" id="src-back">' + (src.flow === 'plex' ? 'Back to choose another folder' : 'Back') + '</button></div>';
    if (!done) {
      var stuck = missing.length > 0 || found === 0;
      html += '<div class="su-res-acts"><button type="button" class="login-btn su-go" id="src-apply"' + (stuck ? ' disabled' : '') + '>Import</button>' +
        '<button type="button" class="su-link" id="src-redo"' + (missing.length ? ' data-again' : '') + '>' + (missing.length ? 'Check again' : 'Start over') + '</button></div>';
      if (!missing.length && found === 0) html += '<p class="su-fine">There is nothing to bring across.</p>';
    }
    $('#src-result').innerHTML = html;
  }

  /* The cancelling is over: the form is back, and what was to follow it goes on. */
  function srcStopped() {
    var next = src.stopping && src.stopping.next;
    src.stopping = null;
    srcForget();
    srcFailClear();
    srcRender();
    if (next) next();
  }

  function srcStatus(r) {
    var st = r.state, running = st === 'running' || st === 'applying';
    var code = (r.error && r.error.code) || '';
    if (r.kind) src.kind = r.kind === 'scan' ? 'scan' : '';
    if (running) {
      src.state = st;
      /* A scan's one step has no count worth showing: the bar waits instead. */
      srcProgress(src.stopping ? { phase: 'Stopping' } : src.kind === 'scan' ? { phase: 'sync' } : r);
      srcRender();
      return;
    }
    if (src.kind === 'scan') { srcScanned(r); return; }
    if (st !== 'done' && (src.stopping || code === 'cancelled')) { srcStopped(); return; }
    if (st === 'ready' || st === 'done') {
      src.state = st;
      src.summary = r.summary || src.summary || {};
      if (st === 'done') {
        src.done = true;
        src.stopping = null;
        S.done.source = true;
        ['src-sonarr-key', 'src-radarr-key'].forEach(function (id) { $('#' + id).value = ''; });
        head('source');
        srcSay((Number(src.summary.series) || 0) + (Number(src.summary.movies) || 0) ? 'Brought in' : 'Nothing came across');
      } else srcSay('Here is what would come across');
      srcRender();
      if (cur === stepEl('source')) $('#src-result').focus({ preventScroll: true });
      return;
    }
    /* Failed, or a state this page does not know: the form is back, with the reason above it. */
    var paths = (r.error && r.error.paths) || missingRoots(src.summary);
    /* Some refusals are said in the server's own words; a refused choice of folders is put right, not tried again. */
    var own = code === 'missing_roots' ? '' : importError(code, r.error);
    srcForget();
    srcRender();
    srcFail(code || 'failed', code === 'bad_choice' ? '' : 'run', paths, own);
  }

  /* Plex has been read: its folders fill the list to put right, or the reason it couldn't be read shows. */
  function srcScanned(r) {
    var code = (r.error && r.error.code) || 'failed';
    srcForget();
    srcRender();
    if (r.state === 'done') {
      var list = (r.summary && r.summary.libraries) || [];
      plexInfo().then(function () { srcPlexRows(list); });
      srcSay('Libraries read');
      return;
    }
    srcFail(code, 'load', null, code === 'no_plex' || code === 'setup_done' ? '' : 'Couldn’t read your Plex libraries. Check that Plex is running, then try again.');
  }

  /* One ask of the job's state; the wait before the next, or 0 once watching is over. */
  function srcPoll(mine) {
    return MM.reauth.run(function () { return MM.api.get('/api/setup/import/' + encodeURIComponent(mine.id)); }, REAUTH).then(function (r) {
      if (src.poll !== mine) return 0;
      srcStatus(r);
      if (r.state === 'running' || r.state === 'applying') return POLL_MS;
      if (src.poll === mine) srcStopPoll();
      return 0;
    }, function (err) {
      if (src.poll !== mine) return 0;
      var code = errCode(err);
      if (code === 'needs_password') { srcStopPoll(); srcFail('paused', 'poll'); return 0; }
      /* A dropped answer is asked again; a refused one ends the watching. */
      if (code === 'offline' || code === 'limit') return POLL_MS * 2;
      if (src.stopping && err && err.status === 404) { srcStopped(); return 0; }
      var scan = src.kind === 'scan';
      srcForget();
      srcRender();
      srcFail(err && err.status === 404 ? 'expired' : code, scan ? 'load' : 'run');
      return 0;
    });
  }

  /* Watch a job from here on: now, and again whenever the page comes back into view. `kind` is 'scan' for a read of Plex. */
  function srcAttach(id, flow, state, kind) {
    srcStopPoll();
    src.job = id;
    src.flow = flow;
    src.kind = kind || '';
    src.state = state || 'running';
    srcFailClear();
    srcProgress({ phase: src.stopping ? 'Stopping' : src.kind === 'scan' ? 'sync' : 'Starting' });
    srcView(flow);
    var mine = src.poll = watcher(function () { return srcPoll(mine); });
    mine.id = id;
    mine.poke();
  }

  /* On arriving: a job the server still holds for this session is picked up, wherever the page was left. */
  function srcEnter() {
    if (!src.job && !src.asked) {
      src.asked = true;
      MM.api.get('/api/setup/import').then(function (r) {
        var job = r && r.job;
        if (!job || !job.id || src.job || job.state === 'failed') return;
        /* A read of Plex that is over has nothing to show: the list asks for what it read. */
        if (job.kind === 'scan') { if (job.state === 'running') srcAttach(String(job.id), 'plex', 'running', 'scan'); return; }
        srcAttach(String(job.id), job.kind === 'plex' ? 'plex' : 'arr', job.state === 'ready' || job.state === 'done' || job.state === 'applying' ? job.state : 'running');
      }, function () {});
    }
    srcView(src.view);
    if (src.view === 'plex' && !src.state) srcPlexLoad();
  }

  /* One press starts a job: the busy button, then the page watches what the server says. */
  function srcStart(box, url, body, flow) {
    if (box.classList.contains('is-busy') || src.state) return;
    var btn = $('.su-check-btn', box);
    function over() { box.classList.remove('is-busy'); btn.removeAttribute('aria-disabled'); }
    box.classList.add('is-busy');
    btn.setAttribute('aria-disabled', 'true');
    srcFailClear();
    srcSaveTmdb().then(function () {
      return MM.reauth.run(function () { return MM.api.post(url, body); }, REAUTH).then(function (r) {
        over();
        srcAttach(String(r.id), flow);
      }, function (err) {
        over();
        var code = errCode(err);
        var app = code === 'bad_url' && err.data && err.data.app;
        if (app === 'sonarr' || app === 'radarr') {
          var input = document.getElementById('src-' + app + '-url');
          markField(input, importError('bad_url', err));
          input.focus();
          return;
        }
        if (code === 'bad_root_map') {
          var map = document.getElementById('src-root-map');
          markField(map, importError(code, err));
          map.focus();
          return;
        }
        srcFail(code, '', null, importError(code, err));
      });
    }, function (err) {
      over();
      srcTmdbFailed(err);
    });
  }

  /* The TMDB Read Token typed on this step is saved as Settings saves it, before the job starts,
     so the job reads it. A blank field keeps what is saved. */
  function srcSaveTmdb() {
    var input = $('#src-tmdb-token'), token = input.value.trim();
    if (!token) return Promise.resolve();
    return put({ tmdb_read_token: token }).then(function () {
      S.saved.tmdb_read_token = '****';
      input.value = '';
      srcTmdbShow();
    });
  }

  function srcTmdbFailed(err) {
    var input = $('#src-tmdb-token'), code = err && err.error;
    markField(input, code === 'reauth_cancelled' ? 'Not saved: saving the token needs your password.'
      : code === 'network_error' ? OFFLINE
      : err && err.status === 429 ? 'Too many saves in a row. Wait a minute and try again.'
      : 'mediaman couldn’t save that token. Check it is the API Read Token, not the API key.');
    input.focus();
  }

  /* One token field serves both ways in: it sits above the button of the one on show. */
  function srcTmdbShow() {
    var field = $('#src-tmdb'), panel = src.view === 'plex' ? '#src-plex' : '#src-arr';
    var check = $(panel + ' .su-check');
    if (check.previousElementSibling !== field) check.parentNode.insertBefore(field, check);
    var saved = S.saved && S.saved.tmdb_read_token;
    $('#src-tmdb-token').placeholder = saved ? 'Saved. Type a new one to change it' : 'eyJhbGci…';
  }

  function srcCheck() {
    var r = importBody(function (id) { return document.getElementById(id).value; });
    if (r.problem) {
      var input = document.getElementById(r.problem.id);
      markField(input, r.problem.text);
      input.focus();
      return;
    }
    srcStart($('#src-arr .su-check'), '/api/setup/import/arr/dry-run', r.body, 'arr');
  }

  function srcApply() {
    var btn = $('#src-apply');
    if (!btn || btn.disabled || !src.job) return;
    btn.disabled = true;
    srcFailClear();
    MM.reauth.run(function () { return MM.api.post('/api/setup/import/' + encodeURIComponent(src.job) + '/apply', {}); }, REAUTH).then(function () {
      srcAttach(src.job, src.flow, 'applying');
    }, function (err) {
      btn.disabled = false;
      var code = errCode(err);
      srcFail(code, '', code === 'missing_roots' ? missingRoots(src.summary) : null, code === 'missing_roots' ? '' : importError(code, err));
    });
  }

  /* Ask the server to stop the job; it says "Stopping…" until the job has, then `next` runs with the form back. */
  function srcCancel(next) {
    var id = src.job;
    if (!id) { srcStopped(); if (next) next(); return; }
    MM.api.post('/api/setup/import/' + encodeURIComponent(id) + '/cancel', {}).then(function () {
      src.stopping = { next: next };
      if (src.poll) { src.state = 'running'; srcProgress({ phase: 'Stopping' }); srcRender(); }
      else srcAttach(id, src.flow, 'running');
    }, function (err) {
      srcFail(errCode(err), '');
    });
  }

  function srcRedo() {
    if ($('#src-redo').hasAttribute('data-again')) srcCancel(srcCheck);
    else srcCancel(function () { $('#src-check').focus(); });
  }

  /* From a result that brought nothing: the form is back, as it was left, to try another folder. */
  function srcBack() {
    src.done = false;
    srcForget();
    srcFailClear();
    srcRender();
    var first = $(src.flow === 'plex' ? '#plib-f-0' : '#src-sonarr-url');
    if (first) first.focus({ preventScroll: true });
  }

  function srcRetry() {
    var how = src.retry;
    srcFailClear();
    if (how === 'poll') srcAttach(src.job, src.flow, src.state);
    else if (how === 'load') { src.rows = null; srcPlexLoad(); }
    else if (src.flow === 'plex') srcPlexRun();
    else srcCheck();
  }

  function srcPick(which) {
    srcFailClear();
    src.empty = which === 'empty';
    src.flow = src.empty ? 'plex' : which;
    srcView(src.flow);
    if (src.flow === 'plex') { srcPlexLoad(); $('#src-plex-h').focus({ preventScroll: true }); }
    else $('#src-sonarr-url').focus({ preventScroll: true });
  }

  function srcOther() {
    var from = src.empty ? 'empty' : src.view;
    srcFailClear();
    srcView('choose');
    $('.su-src-card[data-src="' + from + '"]').focus({ preventScroll: true });
  }

  /* Start empty: the folders are set up and nothing is brought in. */
  function srcEmpty(choices) {
    var box = $('#src-plex .su-check'), btn = $('.su-check-btn', box);
    if (box.classList.contains('is-busy')) return;
    function over() { box.classList.remove('is-busy'); btn.removeAttribute('aria-disabled'); }
    box.classList.add('is-busy');
    btn.setAttribute('aria-disabled', 'true');
    srcFailClear();
    MM.reauth.run(function () { return MM.api.post('/api/setup/import/empty', { choices: choices }); }, REAUTH).then(function () {
      over();
      saved('source');
    }, function (err) {
      over();
      var code = errCode(err);
      srcFail(code, '', null, code === 'bad_choice' ? importError(code, err)
        : WAITING.indexOf(code) >= 0 ? '' : 'Couldn’t save your folders. Try again.');
    });
  }

  /* The Plex libraries to adopt: each with its kind and folder, as suggested, for the person to put right. */
  function srcPlexLoad() {
    if (src.rows || src.loading) { srcPlexRender(); return; }
    src.loading = true;
    $('#src-plex-load').hidden = false;
    $('#src-plex-list').innerHTML = '';
    $('#src-plex-run').disabled = true;
    Promise.all([MM.reauth.run(function () { return MM.api.get('/api/setup/import/plex/libraries'); }, REAUTH), plexInfo()]).then(function (both) {
      var r = both[0] || {};
      /* A chosen library not read yet: Plex is read first, as a job the page watches, since it can take minutes. */
      if (r.state === 'unscanned') { srcScan(); return; }
      src.loading = false;
      srcPlexRows(r.libraries || []);
    }, function (err) {
      srcLoadFailed(err);
    });
  }

  function srcLoadFailed(err) {
    src.loading = false;
    $('#src-plex-load').hidden = true;
    var code = errCode(err);
    srcFail(code, 'load', null, code === 'offline' || code === 'no_plex' || code === 'needs_password' || code === 'setup_done' || code === 'busy' ? '' : 'Couldn’t load your libraries. Plex may be busy.');
  }

  function srcScan() {
    MM.reauth.run(function () { return MM.api.post('/api/setup/import/plex/scan', {}); }, REAUTH).then(function (r) {
      src.loading = false;
      /* The progress card says it now; the line would stay behind the form if the read fails. */
      $('#src-plex-load').hidden = true;
      srcAttach(String(r.id), 'plex', 'running', 'scan');
    }, srcLoadFailed);
  }

  /* The rows to put right, from what the server suggests for each library it has read. */
  function srcPlexRows(list) {
    var title = {};
    S.libs.forEach(function (l) { title[String(l.id)] = l; });
    function name(id) { return title[id] ? title[id].title : 'Library ' + id; }
    src.rows = list.map(function (s) {
      var id = String(s.plex_library);
      return { id: id, title: name(id), kind: s.kind, folder: s.folder || '', present: s.folder_present };
    });
    /* A library the server has not read yet has no suggestion: its kind from Plex, its folder to type. */
    (Array.isArray(S.saved.plex_libraries) ? S.saved.plex_libraries : []).map(String).forEach(function (id) {
      if (src.rows.some(function (row) { return row.id === id; })) return;
      src.rows.push({ id: id, title: name(id), kind: title[id] && title[id].type === 'show' ? 'tv' : 'movie', folder: '', present: null });
    });
    srcPlexRender();
  }

  function srcPlexRender() {
    var rows = src.rows || [];
    if (!src.rows) return;
    $('#src-plex-load').hidden = true;
    $('#src-plex-list').innerHTML = rows.map(function (r, i) {
      var mark = r.present === true ? '<span class="su-tag is-ok">' + TICK + 'Folder found</span>'
        : r.present === false && r.folder ? '<span class="su-tag is-warn">Can’t see the folder</span>' : '';
      var options = KINDS.map(function (k) { return '<option value="' + k[0] + '"' + (k[0] === r.kind ? ' selected' : '') + '>' + k[1] + '</option>'; }).join('');
      return '<li class="su-plib" data-i="' + i + '"><div class="su-plib-hd"><b>' + esc(r.title) + '</b><span class="su-plib-mark">' + mark + '</span></div>' +
        '<div class="su-plib-f"><div class="login-field"><label for="plib-k-' + i + '">Holds</label><select class="su-sel" id="plib-k-' + i + '">' + options + '</select></div>' +
        '<div class="login-field"><label for="plib-f-' + i + '">Folder</label><div class="login-box"><input id="plib-f-' + i + '" type="text" autocomplete="off" autocapitalize="none" spellcheck="false" placeholder="' + FOLDER_EXAMPLES[r.kind] + '" value="' + esc(r.folder) + '"></div></div></div></li>';
    }).join('');
    srcPlexReady();
  }

  function srcPlexReady() {
    var rows = src.rows || [], note = $('#src-plex-note');
    var ok = rows.length > 0 && rows.every(function (r) { return /^\//.test(r.folder.trim()); });
    $('#src-plex-run').disabled = !ok;
    note.hidden = ok;
    note.textContent = rows.length ? 'Give each library’s full folder, starting with /, to go on.' : 'No libraries are picked yet. Go back and pick some.';
  }

  function srcPlexEdit(t) {
    var li = t.closest('.su-plib'), row = src.rows[Number(li.getAttribute('data-i'))];
    if (t.matches('select')) {
      row.kind = t.value;
      $('input', li).placeholder = FOLDER_EXAMPLES[row.kind];
    }
    else {
      row.folder = t.value;
      row.present = null;
      $('.su-plib-mark', li).innerHTML = '';
    }
    srcPlexReady();
  }

  function srcPlexRun() {
    var choices = (src.rows || []).map(function (r) { return { plex_library: r.id, kind: r.kind, folder: r.folder.trim() }; });
    if (src.empty) srcEmpty(choices);
    else srcStart($('#src-plex .su-check'), '/api/setup/import/plex', { choices: choices }, 'plex');
  }

  /* ── Checks: the shared Check button and its one line of answer ── */
  function check(svc) {
    if (svc === 'nzbget') { checkClient(); return; }
    var box = $('.su-check[data-svc="' + svc + '"]'), res = $('.su-res', box), btn = $('.su-check-btn', box);
    if (box.classList.contains('is-busy')) return;
    var typed = testBody(svc, val);
    var need = svc === 'email' ? MAIL_NEEDS[typed.mail_provider].filter(function (k) { return !typed[k]; })
      : APP_KEYS[svc].filter(function (k) { return !typed[k]; });
    if (need.length) {
      answer(svc, fail(svc === 'email' ? 'Fill in the fields above first, then check.'
        : 'Enter the address and ' + APPS[svc].key + ' first, then check.', 'wait'), true);
      var first = document.getElementById(need[0]);
      if (first) first.focus();
      return;
    }
    box.classList.add('is-busy');
    btn.setAttribute('aria-disabled', 'true');
    res.innerHTML = '';
    say('Checking…');
    function done(out) {
      box.classList.remove('is-busy');
      btn.removeAttribute('aria-disabled');
      answer(svc, out);
    }
    MM.reauth.run(function () { return MM.api.post('/api/settings/test/' + svc, typed); }, REAUTH).then(function (r) {
      if (svc === 'plex' && r && r.ok === true) { S.server = r.name || ''; S.version = r.version || ''; }
      done(checkWords(svc, r, typed));
    }, function (err) {
      done(checkWords(svc, err, typed));
    });
  }

  function answer(svc, out, early) {
    var res = $('.su-check[data-svc="' + svc + '"] .su-res');
    res.innerHTML = out.ok
      ? '<span class="su-ok">' + TICK + '<span>' + esc(out.text) + (out.sub ? ' <small>· ' + esc(out.sub) + '</small>' : '') + '</span></span>'
      : '<div class="login-msg' + (out.tone === 'wait' ? ' is-wait' : '') + '">' + (out.tone === 'wait' ? CLOCK : BANG) + '<span>' + esc(out.text) + '</span></div>';
    var r = out.ok ? 'ok' : out.tone === 'wait' ? null : 'err';
    if (!early) say(out.text);
    if (svc === 'plex') { S.plex = out.ok ? 'manual' : null; refreshNext('plex'); }
    else { S.mailRes = r; refreshNext('email'); }
  }

  function clearAnswer(svc) {
    var res = $('.su-check[data-svc="' + svc + '"] .su-res');
    if (res) res.innerHTML = '';
    if (svc === 'plex') { if (S.plex === 'manual') S.plex = null; }
    else if (svc === 'email') S.mailRes = null;
    else if (svc === 'nzbget') { S.clientRes = null; clientState(); }
  }

  /* The live hint under an address: amber for localhost before Check is pressed. */
  function addrHint(input) {
    var hint = $('[data-hint-for="' + input.id + '"]');
    var box = input.closest('.login-box');
    var a = parse(input.value);
    var local = !a.empty && !a.bad && isLocal(a.host);
    if (hint && !hint.classList.contains('is-bad')) {
      if (!hint.hasAttribute('data-base')) hint.setAttribute('data-base', hint.innerHTML);
      hint.classList.toggle('is-warn', local);
      if (local) hint.textContent = 'That’s localhost: inside mediaman it means mediaman itself. Use the machine’s address instead, like 192.168.1.20.';
      else hint.innerHTML = hint.getAttribute('data-base');
    }
    if (box) box.classList.toggle('is-warn', local);
  }

  /* ── Step 4: the download client, saved as Settings → Download clients saves it ── */

  /* The saved client, the one switched on if there is one; asked once. */
  function readClient() {
    if (!S.clientRead) {
      S.clientRead = MM.api.get('/api/engine/clients').then(function (r) {
        var list = (r && r.clients) || [];
        S.client = list.filter(function (c) { return c.enabled; })[0] || list[0] || null;
      });
      S.clientRead.catch(function () { S.clientRead = null; });
    }
    return S.clientRead;
  }

  function clientEnter() {
    readClient().then(function () {
      var c = S.client;
      if (!c) return;
      if (!$('#client_url').value) { $('#client_url').value = c.url; $('#client_username').value = c.username; }
      clientKept();
      refreshNext('apps');
    }, function (err) {
      if (err && err.status === 404) stepMsg(stepEl('apps'), SWITCHED_OFF, 'wait');
    });
  }

  function clientKept() {
    if (S.client && S.client.has_password) $('#client_password').placeholder = 'Saved';
  }

  /* Adds the client or changes the saved one; resolves once the server holds what is typed. */
  function saveClient() {
    return readClient().then(function () {
      var roots = S.client ? Promise.resolve([]) : MM.api.get('/api/engine/roots').then(function (r) { return (r && r.roots) || []; });
      return roots.then(function (list) {
        var body = clientBody(val, S.client, list.some(function (f) { return f.kind === 'anime'; }));
        if (!body) return null;
        return MM.reauth.run(function () {
          return S.client ? MM.api.put('/api/engine/clients/' + S.client.id, body) : MM.api.post('/api/engine/clients', body);
        }, REAUTH);
      });
    }).then(function (got) {
      if (got) S.client = got.client;
      $('#client_password').value = '';
      clientKept();
      S.done.apps = true;
    });
  }

  /* Why the client was not saved, in words; a refused field is marked. */
  function clientRefused(err) {
    var detail = err && err.data && Array.isArray(err.data.detail) ? err.data.detail : [];
    var field = detail.map(function (d) { return d && d.loc && d.loc[d.loc.length - 1]; })
      .filter(function (k) { return k === 'url' || k === 'username' || k === 'password'; })[0];
    if (field) {
      var input = document.getElementById('client_' + field);
      markField(input, field === 'url' ? CANT_USE : 'mediaman can’t use that ' + (field === 'username' ? 'user name' : 'password') + '. Leave out spaces at either end and line breaks.');
      input.focus();
      return '';
    }
    var code = err && err.error;
    if (err && err.status === 404) return SWITCHED_OFF;
    if (code === 'network_error') return OFFLINE;
    if (code === 'reauth_cancelled') return 'Not saved: saving needs your password.';
    if (err && err.status === 429) return WAIT;
    return code === 'invalid' && err.message ? err.message : 'Couldn’t save the download client. Try again.';
  }

  function clientState() {
    var el = $('.su-app[data-app="nzbget"] .su-state'), st = S.clientRes;
    el.setAttribute('data-state', st || 'none');
    el.innerHTML = st === 'ok' ? TICK + 'Connected' : st === 'err' ? 'Needs a look' : '';
  }

  function clientAnswer(out) {
    var res = $('.su-check[data-svc="nzbget"] .su-res');
    var text = out.lines.map(esc).join('<br>');
    res.innerHTML = out.ok && !out.tone
      ? '<span class="su-ok">' + TICK + '<span>' + text + '</span></span>'
      : '<div class="login-msg' + (out.tone === 'wait' ? ' is-wait' : '') + '">' + (out.tone === 'wait' ? CLOCK : BANG) + '<span>' + text + '</span></div>';
    say(out.lines.join(' '));
  }

  /* Saves what is typed, then runs the saved client's test. */
  function checkClient() {
    var box = $('.su-check[data-svc="nzbget"]'), btn = $('.su-check-btn', box);
    if (box.classList.contains('is-busy')) return;
    if (!val('client_url').trim()) {
      clientAnswer({ ok: false, tone: 'wait', lines: ['Enter the address first, then check.'] });
      $('#client_url').focus();
      return;
    }
    box.classList.add('is-busy');
    btn.setAttribute('aria-disabled', 'true');
    $('.su-res', box).innerHTML = '';
    say('Checking…');
    function done(state, out) {
      box.classList.remove('is-busy');
      btn.removeAttribute('aria-disabled');
      S.clientRes = state;
      clientState();
      if (out) clientAnswer(out);
    }
    saveClient().then(function () {
      return MM.api.post('/api/engine/clients/' + S.client.id + '/test').then(function (got) {
        return got.results;
      }, function (err) {
        if (err && err.data && err.data.error === 'test_failed') return err.data.results;
        throw err;
      }).then(function (results) {
        var out = clientWords(results);
        done(out.ok ? 'ok' : 'err', out);
      }, function (err) {
        done(null, { ok: false, tone: 'wait', lines: ['Saved, but the check didn’t run. ' + (err && err.status === 429 ? WAIT : 'Try again.')] });
      });
    }, function (err) {
      var why = clientRefused(err);
      done('err', why ? { ok: false, tone: 'bad', lines: [why] } : null);
    });
  }

  function saveApps(form) {
    busy(form, true);
    stepMsg(form, '');
    saveClient().then(function () {
      busy(form, false);
      saved('apps');
    }, function (err) {
      busy(form, false);
      var why = clientRefused(err);
      if (why) stepMsg(form, why, 'bad');
    });
  }

  /* ── Step 5: email ── */
  function mailFilled() {
    var typed = testBody('email', val);
    return MAIL_NEEDS[typed.mail_provider].every(function (k) { return typed[k]; });
  }

  function choose(group, button) {
    $$('[role="radio"]', group).forEach(function (b) {
      var on = b === button;
      b.setAttribute('aria-checked', String(on));
      b.setAttribute('tabindex', on ? '0' : '-1');
    });
    if (group.getAttribute('data-key') === 'mail_provider') {
      S.mail = button.getAttribute('data-value');
      $$('.su-mail').forEach(function (m) { m.hidden = m.getAttribute('data-mail-for') !== S.mail; });
    }
    clearAnswer('email');
    refreshNext('email');
  }

  /* ── Step 7: All set ── */
  function renderDone() {
    var s = S.saved;
    var libIds = Array.isArray(s.plex_libraries) ? s.plex_libraries.map(String) : [];
    var libNames = S.libs.filter(function (l) { return libIds.indexOf(String(l.id)) >= 0; }).map(function (l) { return l.title; });
    var mail = s.mail_provider || 'mailgun';
    var plexHost = parse(s.plex_url).host;
    function list(names) { return names.length > 1 ? names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1] : names[0] || ''; }
    var rows = [
      { id: 'plex', tile: 'gy-plex', logo: 'logo-plex', name: 'Plex', on: [S.server, plexHost].filter(Boolean).join(' · '), why: 'Plays and looks after your library.', tag: 'Connected' },
      { id: 'libraries', ico: 'i-film', name: 'Libraries', on: libNames.length ? list(libNames) : libIds.length + (libIds.length === 1 ? ' library' : ' libraries'), why: 'Which libraries mediaman looks after.', tag: libIds.length + ' chosen' },
      { id: 'apps', tile: 'gy-nzbget', logo: 'logo-nzbget', name: 'Downloads', on: 'NZBGet', why: 'Lets people ask for films and shows.', tag: 'Connected' },
      { id: 'email', tile: mail === 'mailgun' ? 'gy-mailgun' : 'gy-email', logo: mail === 'mailgun' ? 'logo-mailgun' : 'logo-email', name: 'Email', on: 'Sends with ' + MAIL_NAMES[mail], why: 'The weekly email, and a note when a download is ready.', tag: 'Connected' },
      { id: 'address', ico: 'i-globe', name: 'Web address', on: s.base_url || '', why: 'Links in emails and on TVs point here.', tag: 'Saved' }
    ];
    var left = rows.filter(function (r) { return !S.done[r.id]; }).length;
    $('#done-list').innerHTML = rows.map(function (r) {
      var ok = Boolean(S.done[r.id]);
      var tile = r.logo
        ? '<span class="glyph ' + r.tile + '" aria-hidden="true"><svg class="logo"><use href="#' + r.logo + '"/></svg></span>'
        : '<span class="glyph su-glyph-plain" aria-hidden="true"><svg class="ico"><use href="#' + r.ico + '"/></svg></span>';
      return '<li>' + tile + '<span><b>' + r.name + '</b><small>' + esc(ok ? r.on : r.why) + '</small></span>' +
        (ok ? '<span class="su-tag is-ok">' + TICK + esc(r.tag) + '</span>' : '<span class="su-tag is-skip">' + (S.skipped.indexOf(r.id) >= 0 ? 'Skipped' : 'Not set up') + '</span>') + '</li>';
    }).join('');
    var lede = doneLede(S.missing, S.done, left);
    $('#done-lede').textContent = lede.text;
    $('#done-rest').hidden = !left && !lede.gaps;
  }

  function finish(form) {
    busy(form, true);
    stepMsg(form, '');
    put({ setup_finished: true }).then(function () {
      location.href = '/';
    }, function (err) {
      busy(form, false);
      saveFailed(form, err);
    });
  }

  /* ── What the server knows ── */
  function loadProgress() {
    return Promise.all([MM.api.get('/api/setup/state'), MM.api.get('/api/settings')]).then(function (both) {
      var state = both[0], saved = both[1] || {};
      S.hasUsers = Boolean(state.has_users);
      S.saved = saved;
      S.done = {};
      S.skipped = [];
      ((state.progress && state.progress.steps) || []).forEach(function (s) {
        if (s.state === 'done') S.done[s.name] = true;
        if (s.state === 'skipped') S.skipped.push(s.name);
      });
      S.next = state.progress ? state.progress.next : null;
      S.missing = (state.progress && state.progress.missing) || [];
      S.sourceMarker = Boolean(state.source || state.progress && state.progress.finished);
      prefill(saved);
    });
  }

  /* The offer comes once, between Libraries and Downloads, as the server sends a plain /setup: until it is answered. */
  function progressNext() {
    var next = S.next || 'done';
    return ORDER.indexOf(next) > ORDER.indexOf('source') && !S.sourceMarker ? 'source' : next;
  }

  /* The saved values in their fields; a saved secret shows as the mask the server keeps it under. */
  function prefill(saved) {
    $$('[data-key]').forEach(function (el) {
      var key = el.getAttribute('data-key'), v = saved[key];
      if (v === undefined || v === null || v === '') return;
      if (el.getAttribute('role') === 'radiogroup') {
        var b = $('[data-value="' + v + '"]', el);
        if (b) choose(el, b);
      } else if (!el.value) {
        el.value = String(v);
      }
    });
    var base = $('#base_url');
    if (!base.value) base.value = location.origin;
  }

  function stepFromPath() {
    var m = /^\/setup\/([a-z]+)/.exec(location.pathname);
    return m && ORDER.indexOf(m[1]) >= 0 ? m[1] : 'welcome';
  }

  function route(instant) {
    var step = stepFromPath();
    if (S.hasUsers && (step === 'welcome' || step === 'account')) step = progressNext();
    if (!S.hasUsers && step !== 'welcome' && (step !== 'account' || !S.code)) step = 'welcome';
    show(step, instant);
  }

  /* Whether *err* is a refusal of the whole page, as one opened by a name setup won't take. */
  function stoppedBy(err) {
    var why = err && err.status === 403 && err.data && err.data.error;
    if (!why || !STOPS[why]) return false;
    stop(why);
    return true;
  }

  function boot() {
    MM.api.get('/api/setup/state').then(function (state) {
      if (state.has_users) {
        if (!state.admin) { location.href = '/login'; return; }
        return loadProgress().then(function () { route(true); });
      }
      if (state.refused) { stop(state.refused); return; }
      if (!state.cookie_kept) { stop('http'); return; }
      $('#base_url').value = location.origin;
      route(true);
    }, function (err) {
      if (stoppedBy(err)) return;
      show('welcome', true);
      codeHint(err && err.error === 'network_error' ? OFFLINE : 'Couldn’t check whether setup may start. Reload the page.');
    });
  }

  /* ── Wiring ── */
  var NEXT = {
    welcome: sendCode,
    account: createAccount,
    plex: function (form) {
      if (S.plex !== 'manual') { saved('plex'); return; }
      save(form, 'plex', testBody('plex', val));
    },
    libraries: function (form) {
      var base = Array.isArray(S.saved.plex_libraries) ? S.saved.plex_libraries.map(String) : [];
      var ids = chosenIds();
      busy(form, true);
      stepMsg(form, '');
      put({ plex_libraries: ids, plex_libraries_base: base }).then(function () {
        busy(form, false);
        S.saved.plex_libraries = ids;
        src.rows = null;
        saved('libraries');
      }, function (err) { busy(form, false); saveFailed(form, err); });
    },
    source: function () { saved('source'); },
    apps: saveApps,
    email: function (form) { save(form, 'email', testBody('email', val)); },
    address: function (form) {
      var input = $('#base_url'), r = baseUrl(input.value);
      if (!r.ok) { markField(input, r.text); input.focus(); return; }
      var body = { base_url: input.value.trim() };
      busy(form, true);
      stepMsg(form, '');
      put(body).then(function () {
        busy(form, false);
        S.saved.base_url = body.base_url;
        saved('address');
      }, function (err) { busy(form, false); saveFailed(form, err); });
    },
    done: finish,
    stop: function () {
      if (stopKind === 'taken') location.href = '/login';
      else if (stopKind === 'closed' || stopKind === 'spent') location.reload();
      else {
        var form = stepEl('stop');
        busy(form, true);
        MM.api.get('/api/setup/state').then(function (state) {
          busy(form, false);
          if (state.refused) stop(state.refused);
          else if (!state.cookie_kept) stop('http');
          else show('welcome');
        }, function (err) { busy(form, false); stoppedBy(err); });
      }
    }
  };

  function wire() {
    $$('form.su-step').forEach(function (f) {
      f.addEventListener('submit', function (e) {
        e.preventDefault();
        var btn = $('.su-next, .su-reload', f);
        if (f.hasAttribute('data-busy') || (btn && btn.disabled)) return;
        NEXT[f.getAttribute('data-step')](f);
      });
    });

    card.addEventListener('click', function (e) {
      var t = e.target.closest('button');
      if (!t) return;
      var step = cur && cur.getAttribute('data-step');
      if (t.matches('[data-back]')) go(ORDER[ORDER.indexOf(step) - 1]);
      else if (t.matches('[data-skip]')) { if (!cur.hasAttribute('data-busy')) skip(step); }
      else if (t.matches('.su-src-card')) srcPick(t.getAttribute('data-src'));
      else if (t.matches('[data-src-other]')) srcOther();
      else if (t.id === 'src-check') srcCheck();
      else if (t.id === 'src-plex-run') srcPlexRun();
      else if (t.id === 'src-apply') srcApply();
      else if (t.id === 'src-redo') srcRedo();
      else if (t.id === 'src-back') srcBack();
      else if (t.id === 'src-cancel') srcCancel();
      else if (t.id === 'src-retry') srcRetry();
      else if (t.matches('.su-check-btn')) check(t.closest('.su-check').getAttribute('data-svc'));
      else if (t.id === 'plex-signin') startSignIn();
      else if (t.id === 'plex-cancel') { stopSignIn(); plexView('idle'); say('Sign-in cancelled'); $('#plex-signin').focus(); }
      else if (t.id === 'plex-manual-toggle') plexManual($('#plex-manual').hidden);
      else if (t.matches('.lib-pill[data-lib]')) {
        var id = t.getAttribute('data-lib'), lib = S.libs.filter(function (l) { return String(l.id) === id; })[0];
        if (!lib) return;
        S.chosen[lib.id] = !S.chosen[lib.id];
        t.classList.toggle('on', S.chosen[lib.id]);
        t.setAttribute('aria-pressed', String(S.chosen[lib.id]));
        libCount();
      }
      else if (t.id === 'lib-retry') loadLibs();
      else if (t.matches('[role="radio"]')) choose(t.closest('[role="radiogroup"]'), t);
      else if (t.id === 'su-copy') copy(t);
      else if (t.matches('.pwd-eye')) eye(t);
    });

    /* Arrow keys move along a group of choices, as in any radio group. */
    /* An eye keeps the cursor in its field. */
    card.addEventListener('mousedown', function (e) { if (e.target.closest('.pwd-eye')) e.preventDefault(); });

    card.addEventListener('keydown', function (e) {
      var t = e.target;
      /* Enter in the import's fields runs its Check, as the form's own Continue is off until it is done. */
      if (e.key === 'Enter' && t.matches && t.matches('#src-arr input')) { e.preventDefault(); srcCheck(); return; }
      if (e.key === 'Enter' && t.matches && t.matches('#src-plex input')) { e.preventDefault(); if (!$('#src-plex-run').disabled) srcPlexRun(); return; }
      if (!t.matches || !t.matches('[role="radio"]')) return;
      var step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      var all = $$('[role="radio"]', t.closest('[role="radiogroup"]'));
      var next = all[(all.indexOf(t) + step + all.length) % all.length];
      choose(t.closest('[role="radiogroup"]'), next);
      next.focus();
    });

    card.addEventListener('input', function (e) {
      var t = e.target;
      if (t.hasAttribute('data-addr')) addrHint(t);
      if (t.closest('.login-box') && t.getAttribute('aria-invalid') === 'true' && t.id !== 'su-pass') unmarkField(t);
      if (t.id === 'su-code') codeHint('');
      if (t.closest('.su-plib')) srcPlexEdit(t);
      if (t.closest('[data-step="account"]')) {
        pwRules();
        if (t.id === 'su-pass') why('');
        acctMsg('');
      }
      var app = t.closest('.su-app');
      var svc = app ? app.getAttribute('data-app') : t.closest('[data-step="plex"]') ? 'plex' : t.closest('[data-step="email"]') ? 'email' : '';
      if (svc) clearAnswer(svc);
      if (cur) { stepMsg(cur, ''); refreshNext(cur.getAttribute('data-step')); }
    });

    window.addEventListener('popstate', function () { if (cur && cur.getAttribute('data-step') !== 'stop') route(); });
  }

  function eye(button) {
    var input = document.getElementById(button.getAttribute('aria-controls'));
    var on = button.getAttribute('aria-pressed') !== 'true';
    button.setAttribute('aria-pressed', String(on));
    button.title = on ? 'Hide' : 'Show';
    input.type = on ? 'text' : 'password';
  }

  /* Plain http has no clipboard API: the text is selected and copied the old way. */
  function copy(button) {
    var text = $('#su-stop-code-text').textContent;
    function copied() {
      button.textContent = 'Copied';
      say('Copied');
      setTimeout(function () { button.textContent = 'Copy'; }, 1600);
    }
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(copied, function () {});
      return;
    }
    var range = document.createRange();
    range.selectNodeContents($('#su-stop-code-text'));
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    try { if (document.execCommand('copy')) copied(); } catch (e) { /* Left selected for the person to copy. */ }
  }

  if (!reduce.matches) {
    card.classList.add('is-arriving');
    $('#su-brand').classList.add('login-brand--drawn');
  }
  wire();
  pwRules();
  boot();
})();
