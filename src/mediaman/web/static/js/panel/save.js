/**
 * panel/save.js — saves each change as it is made, offers Undo, and asks before a change that lets
 * more be evicted.
 *
 *   MM.save.keys(page, names, defaults)   a page names the settings it saves, once; put() refuses
 *       any other. *defaults* gives the value of a setting nobody has saved, where DEFAULTS has none.
 *   MM.save.values()                      a Promise of the settings as saved, defaults filled in
 *   MM.save.put(values, {said, control, undo, seen})
 *       Sends what differs from the saved values and resolves {saved}. *control* is {set(value)},
 *       with el and rest(on) where it has them, and is left showing the saved value: the one value
 *       of a call with one key, else an object of them. *seen* is the would-go answer the page
 *       already shows for exactly these values: a yes to the titles it says go because of them. Where a
 *       secret's save got no answer and the server cannot tell whether it has the new one,
 *       {maybe: true} says to offer Test.
 *   MM.save.through({send, back, revert, said, evicts, ask, still})
 *       The same for a save by another route. send() and back() make the request and its Undo,
 *       revert() shows the earlier value again, and *evicts* is {from, to} in settings' terms
 *       where the save may let more be evicted. back() resolves MM.save.CHANGED to leave a later
 *       change alone. After a lost answer ask() says whether the new
 *       value is stored; without it the result is {unsure: true} and the page reads again. still()
 *       says, before an Undo, whether the server holds what was saved; where it does not, nothing
 *       is sent, so it shows what is held where the page does not.
 *
 * `mm:saved` on document, detail {keys}, says what was stored.
 *
 * Every save and every Undo passes the one gate here. A change that can make a title go is sent only
 * with a yes, unless the server says that nothing would go. One that asks for less can too, where
 * it frees a line that was blocked. A yes is to the titles the person was shown: the server is asked
 * anew as the change is sent, and where another title would go by then, or more bytes, so is the person.
 *
 * Needs core/api.js, core/reauth.js and panel/parts.js.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};

  var SOON_MS = 300; // changes this close together go in one PUT
  var NUMBER_MS = 800; // a number or a stepper is still being pressed until this long after
  var ANSWER_MS = 8000; // what would go, waited for no longer
  var RETRY_MS = 5000; // the server asked again what it holds

  var MASK = '****';
  var CLEAR = '__CLEAR__';
  var SECRETS = ['plex_token', 'mailgun_api_key', 'ses_secret_access_key', 'smtp_password',
    'tmdb_read_token', 'openai_api_key', 'anthropic_api_key', 'omdb_api_key'];
  var NUMBERS = ['daily_limit_gb', 'ai_questions_per_day', 'ai_everyone_per_day', 'ai_monthly_budget',
    'ai_picks_per_person', 'ai_people_per_scan', 'ai_refresh_every_days', 'ai_refreshes_per_day',
    'ai_history_titles', 'ai_answer_titles', 'ai_phrases'];
  var EVICTION = ['eviction_mode', 'keep_free_gb', 'daily_limit_gb', 'daily_limit_on',
    'evict_only_recoverable', 'plex_libraries', 'disk_thresholds'];

  // What the server goes by where a setting was never saved.
  var DEFAULTS = {
    eviction_mode: 'off', keep_free_gb: 20, daily_limit_gb: 250, daily_limit_on: true,
    evict_only_recoverable: true, plex_libraries: [], disk_thresholds: {},
    scan_day: 'mon', scan_time: '09:00', scan_timezone: 'UTC', library_sync_interval: '30',
    suggestions_enabled: true, google_cast_enabled: false, keep_signed_in: 'anywhere',
    mail_provider: 'mailgun', smtp_security: 'starttls', ai_provider: 'openai',
    ai_questions_per_day: 20, ai_everyone_per_day: 100, ai_monthly_budget: 200,
    ai_picks_per_person: 14, ai_people_per_scan: 10, ai_refresh_every_days: 7,
    ai_refreshes_per_day: 10, ai_picks_every_days: 1, ai_history_titles: 50, ai_answer_titles: 24,
    ai_phrases: 6,
    plex_url: '', base_url: '', mailgun_domain: '', mailgun_from_address: '', ses_region: '',
    ses_access_key_id: '', ses_from_address: '', smtp_host: '', smtp_port: '', smtp_username: '',
    smtp_from_address: '', openai_search_model: '', anthropic_search_model: '', overview_hidden: [],
  };

  var SINCE = 'Nothing to undo: it has been changed since.';
  var CHANGED = {}; // back() resolves it where it left a later change alone
  var BUSY = 'mediaman takes no more changes for a moment. Try again in a minute.';
  var NOT_SAVED = 'That wasn’t saved. Try again.';
  var TURNED_DOWN = { error: 'reauth_cancelled' }; // as MM.reauth.run says it

  var named = {};
  var saved = null; // the settings as the server last told them
  var stale = false; // the panel has closed, or something else was saved, since they were read
  var reading = null;
  var renewing = null; // the changes under way are let finish before the settings are read anew
  var writes = 0; // a read begun before a save is of the values before it
  var batch = null; // changes not sent yet
  var chain = Promise.resolve(); // saves go one after another
  var latest = {}; // by key: the ticket of its newest change
  var tickets = 0;

  /* ── Values ── */

  function copy(data) { return JSON.parse(JSON.stringify(data)); }

  function whole(data) { return Object.assign(copy(DEFAULTS), copy(data || {})); }

  function has(list, item) { return list.indexOf(item) !== -1; }

  function list(value) { return Array.isArray(value) ? value.map(String) : []; }

  function folder(entry) { return String((entry && entry.path) || '').trim(); }

  function same(a, b) {
    if (Array.isArray(a) || Array.isArray(b)) return list(a).sort().join('\n') === list(b).sort().join('\n');
    return a === b || (a !== undefined && b !== undefined && String(a) === String(b));
  }

  function read(options) {
    var at = writes;
    return MM.api.get('/api/settings', options).then(function (data) {
      if (at !== writes) return read(options);
      saved = data;
      stale = false;
    });
  }

  function values() {
    if (saved && !stale) return Promise.resolve(whole(saved));
    if (!reading) {
      var done = function () { reading = null; };
      reading = read();
      reading.then(done, done);
    }
    return reading.then(function () { return whole(saved); });
  }

  // What of *wanted* is not as *from* has it: what a save would change.
  function differing(wanted, from) {
    var out = {};
    Object.keys(wanted).forEach(function (key) {
      var to = wanted[key];
      if (to === undefined || to === null) return;
      // The server tells no secret, and keeps the one it has when sent a blank or the mask.
      if (has(SECRETS, key)) {
        if (to !== '' && to !== MASK) out[key] = to;
      } else if (key === 'disk_thresholds') {
        var changed = {};
        Object.keys(to).forEach(function (library) {
          if (folder(to[library]) !== folder((from[key] || {})[library])) changed[library] = to[library];
        });
        if (Object.keys(changed).length) out[key] = changed;
      } else if (!same(to, from[key])) out[key] = to;
    });
    return out;
  }

  // Whether the server, holding *now*, has what was *sent* over *before*; 'maybe' where it cannot say.
  function holds(key, sent, before, now) {
    if (has(SECRETS, key)) {
      if (sent === CLEAR) return !now[key];
      if (!now[key]) return false;
      return before[key] ? 'maybe' : true;
    }
    if (key === 'disk_thresholds') {
      return Object.keys(sent).every(function (library) {
        return folder(sent[library]) === folder((now[key] || {})[library]);
      });
    }
    if (key === 'plex_libraries') {
      var was = list(before[key]);
      var to = list(sent);
      var is = list(now[key]);
      return to.every(function (id) { return has(was, id) || has(is, id); }) &&
        was.every(function (id) { return has(to, id) || !has(is, id); });
    }
    return same(sent, now[key]);
  }

  // The libraries as the server would store them, which keeps what another page added.
  function merged(stored, sent, base) {
    var kept = list(stored).filter(function (id) { return has(list(sent), id) || !has(list(base), id); });
    return kept.concat(list(sent).filter(function (id) { return !has(list(base), id) && !has(kept, id); }));
  }

  /* ── The gate ── */

  function isOn(value) { return has(['true', '1', 'on', 'yes'], String(value).toLowerCase()); }

  function isOff(value) { return has(['false', '0', 'off', 'no'], String(value).toLowerCase()); }

  // Whether the change can make nothing go: eviction switched off, or a limit that lets less go a day.
  // Any other may, one that asks for less too.
  function letsNoneGo(key, to, from) {
    if (key === 'eviction_mode') return to !== 'on' || from === 'on';
    if (key === 'daily_limit_gb') return Number(to) <= Number(from);
    return key === 'daily_limit_on' && (isOn(to) || isOff(from));
  }

  function counted(n) { return typeof n === 'number' && n >= 0 && n % 1 === 0; }

  // Whether an answer of would-go says what would go; anything else is no answer.
  function known(a) {
    return !!a && a.known === true && counted(a.count) && counted(a.bytes) &&
      Array.isArray(a.titles) && (a.count === 0) === (a.titles.length === 0) &&
      (Array.isArray(a.ids) ? a.ids.length : 0) === a.count &&
      a.titles.every(function (t) { return !!t && typeof t.title === 'string'; }) &&
      !!a.today && counted(a.today.count) && a.today.count <= a.count;
  }

  function wouldGo(changes) {
    var stop = window.AbortController ? new window.AbortController() : null;
    return new Promise(function (resolve) {
      var timer = setTimeout(function () {
        if (stop) stop.abort();
        resolve(null);
      }, ANSWER_MS);
      function done(answer) {
        clearTimeout(timer);
        resolve(answer);
      }
      MM.api.post('/api/dashboard/would-go', { values: changes }, { ask: false, signal: stop ? stop.signal : undefined })
        .then(done, function () { done(null); });
    });
  }

  function size(bytes) {
    var units = ['MB', 'GB', 'TB'];
    var n = bytes / 1048576;
    var i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
    return (n < 100 ? Math.round(n * 10) / 10 : Math.round(n)) + ' ' + units[i];
  }

  function question(answer, undoing) {
    var verb = undoing ? 'Undo' : 'Save';
    if (!answer) {
      return {
        title: verb + ' without knowing what would go?',
        text: 'mediaman can’t tell what would go. Titles may be evicted if you do this.',
        ok: verb + ' anyway',
      };
    }
    var names = answer.titles.slice(0, 3).map(function (t) { return t.title; });
    if (answer.count > names.length) names.push((answer.count - names.length) + ' more');
    var last = names.pop();
    var today = answer.today.count;
    var about = answer.about ? 'about ' : '';
    var count = about + answer.count + (answer.count === 1 ? ' title' : ' titles');
    var stopped = answer.stopped || [];
    var several = stopped.length > 1;
    var goes = today === 1 ? ' goes' : ' go';
    // A stopped disk's titles are not in today's count, and may go today all the same.
    var when = stopped.length
      ? 'Eviction has stopped on the ' + stopped.join(' and ') + (several ? ' disks' : ' disk') +
        ' and goes on once ' + (several ? 'their' : 'its') + ' space comes back. ' +
        (several ? 'Their' : 'Its') + ' titles may then go at once.' +
        (today ? ' At least ' + today + ' of them' + goes + ' today.' : '')
      : today === answer.count ? (today === 1 ? 'It goes' : 'All of them go') + ' today.'
        : (today ? today + ' of them' + goes : 'None of them goes') + ' today.';
    return {
      title: verb + ' and evict ' + count + '?',
      text: (names.length ? names.join(', ') + ' and ' : '') + last +
        ' would go, ' + about + size(answer.bytes) + '. ' + when,
      ok: verb + ' and evict',
    };
  }

  // Whether what would go now is nothing, or only titles that *shown*, which the person has seen,
  // said go because of the change, and no more bytes than those. It may list others, which were to
  // go anyway: to have them go sooner is no part of that yes.
  function covers(shown, now) {
    if (!now.count) return true;
    if (!known(shown)) return false;
    var ids = shown.sooner || shown.ids;
    var bytes = shown.sooner ? shown.sooner_bytes : shown.bytes;
    return now.bytes <= bytes && now.ids.every(function (id) { return has(ids, id); });
  }

  /* Resolves true where the change may go: nothing more can be evicted by it, or the server, asked
     now, says that nothing would go but what the person has said yes to. *yes* holds that,
     from one passing to the next: {shown} the answer they saw, {any} once they went on without one.
     The question may stand open a while, so after a yes the change passes again, by *pass*.
     *answered* hears that the server is waited for no more. */
  function gate(to, from, undoing, yes, pass, answered) {
    var keys = Object.keys(to || {}).filter(function (key) { return has(EVICTION, key); });
    // A change said to evict in terms nothing here reads is asked about.
    var unread = !keys.length;
    if (!unread && keys.every(function (key) { return letsNoneGo(key, to[key], (from || {})[key]); })) {
      return Promise.resolve(true);
    }
    if (yes.any) return Promise.resolve(true);
    var changes = {};
    keys.forEach(function (key) { changes[key] = to[key]; });
    return (unread ? Promise.resolve(null) : wouldGo(changes)).then(function (answer) {
      if (answered) answered();
      var told = known(answer) ? answer : null;
      if (told && covers(yes.shown, told)) return true;
      var words = question(told, undoing);
      words.danger = true;
      return MM.parts.confirm(words).then(function (said) {
        if (said !== true) return false;
        if (told) yes.shown = told;
        else yes.any = true;
        return pass();
      });
    });
  }

  /* Makes *request* once *pass* has let it. "Confirm it's you" may stand open a while too, so what is
     sent again after it passes again, each time: refused outside a run() of its own, MM.api would
     send it again by itself. */
  function sendPassed(request, pass, what) {
    var again = false;
    return MM.reauth.run(function () {
      if (!again) {
        again = true;
        return request();
      }
      return pass().then(function (yes) {
        if (!yes) throw TURNED_DOWN;
        return sendPassed(request, pass, what);
      });
    }, { what: what });
  }

  /* ── Messages ── */

  function say(text, undo) { MM.parts.say(text, undo ? { undo: undo } : {}); }

  function fail(text) { MM.parts.say(text, { error: true }); }

  function why(err) {
    var status = err && err.status;
    var data = (err && err.data) || {};
    // The server's words for a day's limit say how long; a minute's are said here.
    if (status === 429) return data.retry_after > 60 && data.message ? data.message : BUSY;
    if (status === 403) return data.message || 'You no longer have admin access. Reload the page.';
    if (Array.isArray(data.detail)) {
      var lines = data.detail.map(function (d) { return d && d.text; }).filter(Boolean);
      return lines.join(' ') || data.message || 'That value can’t be saved.';
    }
    return MM.api.messageOf(err, NOT_SAVED);
  }

  // With no answer, or the server's own failure, it may be stored all the same.
  function lost(err) { return !err || !err.status || err.status >= 500; }

  function cancelled(err) { return !!err && err.error === 'reauth_cancelled'; }

  /* Asks until the server answers: a refusal is an answer too. */
  function untilTold(ask) {
    return ask().catch(function (err) {
      if (err && err.status >= 400 && err.status < 500) throw err;
      return new Promise(function (resolve) { setTimeout(resolve, RETRY_MS); })
        .then(function () { return untilTold(ask); });
    });
  }

  function tell(keys) {
    document.dispatchEvent(new CustomEvent('mm:saved', { detail: { keys: keys } }));
  }

  function enqueue(task) {
    var done = chain.then(task);
    chain = done.catch(function () {});
    return done;
  }

  /* ── Settings ── */

  function claim(keys) {
    tickets += 1;
    keys.forEach(function (key) { latest[key] = tickets; });
    return tickets;
  }

  // Each control shows the saved value, unless it has been changed again since.
  function show(job) {
    if (!saved) return;
    var now = whole(saved);
    job.shows.forEach(function (s) {
      if (s.keys.some(function (key) { return latest[key] !== s.ticket; })) return;
      var out = {};
      s.keys.forEach(function (key) { out[key] = key in now || !has(SECRETS, key) ? now[key] : ''; });
      var value = s.keys.length === 1 ? out[s.keys[0]] : out;
      if (value !== undefined) s.control.set(value);
    });
  }

  function rest(job, on) {
    job.shows.forEach(function (s) { if (s.control.rest) s.control.rest(on); });
  }

  function refused(job, message) {
    show(job);
    if (message) fail(message);
    return { saved: false };
  }

  // The Undo of a save of *sent* over *before*, or null where there is no putting it back.
  function undoOf(job, sent, before) {
    var keys = Object.keys(sent);
    var back = function (key) { return before[key] !== undefined && !has(SECRETS, key); };
    if (!job.undo || !keys.every(back)) return null;
    return function () {
      flush();
      var ticket = claim(job.shows.reduce(function (all, s) { return all.concat(s.keys); }, keys));
      var shows = job.shows.map(function (s) { return { control: s.control, keys: s.keys, ticket: ticket }; });
      return enqueue(function () {
        // Another device may have saved since: what is put back is held against the server's own.
        stale = true;
        return values().then(function (now) {
          var wanted = {};
          keys.forEach(function (key) {
            // What something else has changed since is left as it is.
            if (holds(key, sent[key], before, now) !== true) return;
            if (key === 'disk_thresholds') {
              wanted[key] = {};
              Object.keys(sent[key]).forEach(function (library) {
                wanted[key][library] = before[key][library] || { path: '' };
              });
            } else if (key === 'plex_libraries') {
              var was = list(before[key]);
              var added = list(sent[key]).filter(function (id) { return !has(was, id); });
              var removed = was.filter(function (id) { return !has(list(sent[key]), id); });
              wanted[key] = list(now[key]).filter(function (id) { return !has(added, id) && !has(removed, id); })
                .concat(removed);
            } else wanted[key] = before[key];
          });
          var undo = { wanted: wanted, shows: shows, undo: false, undoing: true };
          if (Object.keys(wanted).length) return send(undo);
          show(undo);
          say(SINCE);
          return { saved: false };
        }, function (err) {
          return refused(job, why(err));
        });
      });
    };
  }

  function stored(job, to, before) {
    tell(Object.keys(to));
    show(job);
    if (job.undoing) say('Undone.');
    else say(job.said || 'Saved.', undoOf(job, to, before));
    return { saved: true };
  }

  function send(job) {
    var seenBy; // the settings as the page had them, which its list of libraries was made from
    var now;
    var payload;
    var to; // as they would be saved
    var yes = { shown: job.seen };
    var evicting;
    function pass() {
      if (!evicting) {
        to = payload;
        return Promise.resolve(true);
      }
      var waiting = true;
      var answered = function () {
        if (waiting) rest(job, false);
        waiting = false;
      };
      rest(job, true);
      // Another tab may have saved since: what evicts is judged against what the server holds now.
      return read().then(function () {
        now = whole(saved);
        to = Object.assign({}, payload);
        if (to.plex_libraries) to.plex_libraries = merged(now.plex_libraries, payload.plex_libraries, seenBy.plex_libraries);
        return gate(to, now, job.undoing, yes, pass, answered);
      }).then(function (may) {
        answered();
        return may;
      }, function (err) {
        answered();
        throw err;
      });
    }
    return values().then(function (cached) {
      seenBy = now = cached;
      payload = differing(job.wanted, cached);
      if (!Object.keys(payload).length) {
        show(job);
        return { saved: true };
      }
      evicting = Object.keys(payload).some(function (key) { return has(EVICTION, key); });
      return pass().then(function (may) {
        return may ? deliver() : refused(job);
      });
    }).catch(function (err) {
      return refused(job, why(err));
    });

    function deliver() {
      var body = Object.assign({}, payload);
      if (body.plex_libraries) body.plex_libraries_base = list(seenBy.plex_libraries);
      return sendPassed(function () { return MM.api.put('/api/settings', body); }, pass, 'save these settings').then(function (data) {
        writes += 1;
        Object.keys(payload).forEach(function (key) {
          if (has(SECRETS, key)) {
            if (payload[key] === CLEAR) delete saved[key];
            else saved[key] = MASK;
          } else saved[key] = key in data ? data[key] : payload[key];
        });
        return stored(job, to, now);
      }, function (err) {
        if (cancelled(err)) return refused(job);
        if (!lost(err)) return refused(job, why(err));
        // It may be stored: the control rests until the server says what it holds.
        writes += 1;
        stale = true;
        rest(job, true);
        return untilTold(function () { return read({ hold: true }); }).then(function () {
          rest(job, false);
          var is = whole(saved);
          var took = Object.keys(to).map(function (key) { return holds(key, to[key], now, is); });
          if (took.every(function (t) { return t === true; })) return stored(job, to, now);
          if (took.indexOf(false) === -1) {
            tell(Object.keys(to));
            show(job);
            fail('mediaman may have the new key. Test it to be sure.');
            return { saved: false, maybe: true };
          }
          return refused(job, 'That wasn’t saved: mediaman didn’t answer. It is as it was.');
        }, function (refusal) {
          // It cannot be asked, so the control goes on resting rather than show a guess.
          fail(why(refusal));
          return { saved: false, unsure: true };
        });
      });
    }
  }

  function flush() {
    var job = batch;
    if (!job) return;
    batch = null;
    clearTimeout(job.timer);
    enqueue(function () { return send(job); }).then(job.resolve);
  }

  function newBatch() {
    var job = { wanted: {}, shows: [], undo: true };
    job.done = new Promise(function (resolve) { job.resolve = resolve; });
    return job;
  }

  function put(wanted, options) {
    options = options || {};
    var keys = Object.keys(wanted);
    var nobody = keys.filter(function (key) { return !named[key]; });
    if (nobody.length) {
      console.error('MM.save.put: no page has named ' + nobody.join(', ') + ' with MM.save.keys');
      var job = { shows: options.control ? [{ control: options.control, keys: keys, ticket: claim(keys) }] : [] };
      return Promise.resolve(refused(job, 'That wasn’t saved: mediaman doesn’t know this setting. Reload the page.'));
    }
    // What the page has already said would go is about this change alone.
    var answered = options.seen !== undefined;
    if (answered) flush();
    batch = batch || newBatch();
    var mine = batch;
    var ticket = claim(keys);
    Object.assign(mine.wanted, wanted);
    mine.said = options.said;
    mine.seen = options.seen;
    if (options.undo === false) mine.undo = false;
    var control = options.control;
    if (control) {
      var all = keys.slice();
      mine.shows = mine.shows.filter(function (s) {
        if (s.control !== control) return true;
        s.keys.forEach(function (key) { if (!has(all, key)) all.push(key); });
        return false;
      });
      all.forEach(function (key) { latest[key] = ticket; });
      mine.shows.push({ control: control, keys: all, ticket: ticket });
    }
    clearTimeout(mine.timer);
    // The space to keep free has its own Save button: it is not being pressed any more.
    if (answered || has(keys, 'keep_free_gb')) flush();
    else {
      var numbers = Object.keys(mine.wanted).some(function (key) { return has(NUMBERS, key); });
      mine.timer = setTimeout(flush, numbers ? NUMBER_MS : SOON_MS);
    }
    return mine.done;
  }

  /* ── A save by another route ── */

  function through(how) {
    flush();
    return enqueue(function () { return go(how, false); });
  }

  function go(how, undoing) {
    var revert = function () { if (how.revert) how.revert(); };
    // A refused save leaves the earlier value standing; a refused Undo leaves the saved one.
    var no = function (message) {
      if (!undoing) revert();
      if (message) fail(message);
      return { saved: false };
    };
    function done(data) {
      writes += 1;
      stale = true;
      if (undoing && data === CHANGED) {
        say(SINCE);
        return { saved: false };
      }
      if (undoing) {
        revert();
        say('Undone.');
      } else {
        say(how.said || 'Saved.', how.undo !== false && how.back ? function () {
          flush();
          return enqueue(function () { return go(how, true); });
        } : null);
      }
      return { saved: true, data: data };
    }
    var evicts = how.evicts;
    var yes = {};
    function pass() {
      return !evicts ? Promise.resolve(true)
        : gate(undoing ? evicts.from : evicts.to, undoing ? evicts.to : evicts.from, undoing, yes, pass);
    }
    // An Undo of a value changed since, here or elsewhere, would put an old one over the new.
    var stands = undoing && how.still ? how.still() : Promise.resolve(true);
    return stands.then(function (holds) {
      if (holds) return pass().then(attempt);
      say(SINCE);
      return { saved: false };
    }).catch(function (err) {
      return no(why(err));
    });

    function attempt(may) {
      if (!may) return no();
      return sendPassed(undoing ? how.back : how.send, pass, 'save this').then(done, function (err) {
        if (cancelled(err)) return no();
        if (!lost(err)) return no(why(err));
        writes += 1;
        stale = true;
        if (!how.ask) {
          fail('mediaman didn’t answer, so this may or may not be saved.');
          return { saved: false, unsure: true };
        }
        return untilTold(how.ask).then(function (isNew) {
          // ask() is of the new value: after an Undo, its absence is what was wanted.
          if (isNew !== undoing) return done();
          return no('That wasn’t saved: mediaman didn’t answer. It is as it was.');
        }, function (refusal) {
          return no(why(refusal));
        });
      });
    }
  }

  /* ── The page ── */

  // A number goes as soon as the person leaves it.
  document.addEventListener('focusout', function (e) {
    if (!batch) return;
    var left = batch.shows.some(function (s) {
      var el = s.control.el;
      return !!el && s.keys.some(function (key) { return has(NUMBERS, key); }) &&
        el.contains(e.target) && !el.contains(e.relatedTarget);
    });
    if (left) flush();
  });

  // The settings are read again each time the panel opens.
  document.addEventListener('mm:you-hidden', function () {
    flush();
    setTimeout(function () {
      if (!document.documentElement.classList.contains('has-you')) stale = true;
    }, 0);
  });
  window.addEventListener('pagehide', flush);

  // mediaman answers again: the settings are read anew, after the changes already made, whose lists
  // came of the settings as they were. Before the pages hear of it, as they read at once.
  document.addEventListener('mm:you-shown', function (e) {
    if (!e.detail || !e.detail.again) return;
    flush();
    var mine = renewing = enqueue(function () {
      writes += 1;
      stale = true;
      if (renewing === mine) renewing = null;
    });
  }, true);

  MM.save = {
    CHANGED: CHANGED,
    keys: function (page, names, defaults) {
      names.forEach(function (key) { named[key] = page; });
      Object.assign(DEFAULTS, defaults);
    },
    values: function () { return renewing ? renewing.then(values) : values(); },
    put: put,
    through: through,
  };
})();
