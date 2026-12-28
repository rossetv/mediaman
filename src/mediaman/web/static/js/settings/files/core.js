/**
 * settings/files/core.js — Libraries: the state and the save, on the frame of
 * views, bar and parts in settings/views.js. All of it is MM.settings.files (F below).
 *
 * A view registers under a name, and its address picks it (v.arg is the id):
 *   home `settings/libraries`, library `…/library-<id>`, title `…/title-<movie|tv>-<tmdb id>`,
 *   choose, paths.
 *
 *   F.register(name, {
 *     title(v),                 its heading and the bar's title, from v.arg alone
 *     draw(v),                  fills v.body, only once what the server holds has been read
 *     exists(v),                optional: false sends a gone id back to the home view
 *     redraw(v, why, ids),      optional ('back', 'data', 'discard', 'saved'); else draw again
 *     shown(v), gone(v),        optional: on screen after its first draw; left
 *     refused(v, at, message),  optional: a save was refused; at is {profile} or {library}
 *   })
 *   v = {name, arg, path, body, el (what scrolls), state}
 *
 * Draw: start with F.head(v, sub). A button with data-you-go="settings/libraries/…" opens a view and
 * gets the focus back; F.open(path, state) does the same and hands the view v.state. F.up() goes
 * back one view.
 *
 * Read F.data (the GET body), F.plex (GET /api/engine/libraries), F.saved and F.draft (both
 * {profiles, libraries} as the server has them) afresh each time: a read or a save replaces the
 * objects. To change something, change F.draft and call F.changed(); the bar and the save are
 * core's. F.save() is the bar's Save for a button in a view: it resolves true once stored, false
 * where it was not (the bar says why). F.pending() names what that save would carry. F.reload()
 * reads again and resolves once that has ended, well or not. New rules: F.addProfile(fields)
 * returns their id. A library set up by the draft is a new
 * entry in F.draft.libraries. A key starting with _ is never sent. New rules with `_title`
 * {ref, name} are given to that title once stored, and are not sent while they are as they were
 * added. `ids` in redraw('saved') maps the ids of new rules to those the server gave them.
 * F.checks takes functions that, given the draft a save would send, return {message, at} to
 * stop it. F.before takes functions run before a save is built, F.discarding those run when the
 * draft is put back. F.offered(), where set, names
 * the libraries whose set-up only opening their page has made. F.passed marks those a save has
 * left out.
 *
 * The bar stands for the general save bar too (settings/savebar.js: which libraries are looked
 * after, their folders, the sync interval, and what else is unsaved there), which is hidden here:
 * Save sends that first and the views' own changes only once it is stored, and Discard puts back
 * both. It does so before, or without, the views' data being read. A Discard confirmed while a save
 * is out (on leaving Settings) puts back the draft at once, and that save sends nothing more.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var API = '/api/engine/quality-files';
  var NO_ANSWER = 'mediaman didn’t answer. Your changes are still here.';
  // Rules' fields that are the server's to say.
  var SERVERS = ['id', 'own_of', 'libraries', 'titles', 'for_titles'];
  var SLOW_MS = 10000; // then a save says that it takes longer than it should

  var frame = MM.settings.views({ base: 'settings/libraries', name: 'libraries', attr: 'data-files', ids: ['library', 'title'], load: load });
  var F = MM.settings.files = frame.page;
  MM.settings.libraries = F; // a section's frame is looked up by the section's id
  Object.assign(F, { plex: null, saved: null, draft: null, checks: [], before: [], discarding: [], passed: {} });
  var bar = frame.bar;
  var plural = F.plural;

  var fresh = {}; // new rules as they were added, by id
  var added = 0;
  var kept = {}; // sets a save stored and could not give to their title: id by the new rules' own
  var ready = false; // init found the section and its bar
  var loading = null;
  var saving = false;
  var discarded = 0; // Discards confirmed while a save was out
  var underWay = null; // the save the bar is on, a Promise of whether it was stored
  var seen = false; // the bar holds, or failed over, changes of the general save bar

  /* ── The draft ── */

  function clone(value) { return JSON.parse(JSON.stringify(value)); }
  function same(a, b) { return JSON.stringify(a === undefined ? null : a) === JSON.stringify(b === undefined ? null : b); }
  function picked(data) { return { profiles: clone(data.profiles), libraries: clone(data.libraries) }; }
  function isNew(id) { return /^new-/.test(String(id)); }
  function untouched(profile) { return fresh[profile.id] === JSON.stringify(profile); }
  function manage(ref) { return '/api/watch/manage/' + encodeURIComponent(ref) + '/profile'; }

  /* *name*, or with a number after it where rules are called that already: names must differ, and
     nobody is shown them. */
  function free(name) {
    var taken = F.saved.profiles.concat(F.draft.profiles).map(function (p) { return p.name; });
    var short = name.slice(0, 90);
    var out = short;
    for (var n = 2; taken.indexOf(out) !== -1; n++) out = short + ' ' + n;
    return out;
  }

  function profileIn(list, id) {
    return list.filter(function (p) { return String(p.id) === String(id); })[0] || null;
  }

  function libraryIn(list, id) {
    return list.filter(function (l) { return String(l.plex_library_id) === String(id); })[0] || null;
  }

  function fieldsOf(profile, was) {
    var out = {};
    Object.keys(profile).forEach(function (key) {
      if (SERVERS.indexOf(key) === -1 && key.charAt(0) !== '_' && (!was || !same(profile[key], was[key]))) {
        out[key] = profile[key];
      }
    });
    return out;
  }

  /* What of a library differs from *was*, as a save takes it; all of one that is not saved. A save
     holds nothing else, so it puts back nothing that someone else has changed meanwhile. */
  function libraryOut(entry, was) {
    function differs(key) { return !was || !same(entry[key], was[key]); }
    var out = { plex_library_id: entry.plex_library_id };
    if (differs('kind')) out.kind = entry.kind;
    if (differs('profile_id')) {
      out.profile = entry.profile_id === null || entry.profile_id === undefined ? null : String(entry.profile_id);
    }
    // The folder is one choice, of one there is or a new one.
    if (differs('root_folder_id') || differs('new_folder')) {
      out.root_folder_id = entry.root_folder_id === undefined ? null : entry.root_folder_id;
      out.new_folder = entry.new_folder || null;
    }
    // What nobody chose is the server's to say: it goes by the library's kind.
    ['series_type_default', 'monitor_new'].forEach(function (key) {
      if (entry[key] && differs(key)) out[key] = entry[key];
    });
    return out;
  }

  /* What a save of *mine* over *base* sends. New rules nobody uses are not sent while they are a
     library's copy, or a title's still as they were added. */
  function changes(base, mine) {
    var profiles = [];
    mine.profiles.forEach(function (p) {
      var was = profileIn(base.profiles, p.id);
      if (was) {
        var changed = fieldsOf(p, was);
        if (Object.keys(changed).length) profiles.push(Object.assign({ key: String(p.id) }, changed));
        return;
      }
      var used = mine.libraries.some(function (l) { return String(l.profile_id) === String(p.id); });
      if (!used && (p._title ? untouched(p) : p.for_library)) return;
      profiles.push(Object.assign({ key: String(p.id) }, fieldsOf(p)));
    });
    var libraries = mine.libraries.map(function (l) {
      return libraryOut(l, libraryIn(base.libraries, l.plex_library_id));
    }).filter(function (out) { return Object.keys(out).length > 1; });
    return { profiles: profiles, libraries: libraries };
  }

  /* *onto*, with what *mine* changed since *base*. *ids* names what new rules *base* sent are now. */
  function rebase(base, mine, onto, ids) {
    var next = clone(onto);
    function now(id) { return ids && ids[id] !== undefined ? ids[id] : id; }
    var diff = changes(base, mine);
    diff.profiles.forEach(function (change) {
      var target = profileIn(next.profiles, now(change.key));
      if (!target) return;
      var fields = Object.assign({}, change);
      delete fields.key;
      Object.assign(target, fields);
    });
    mine.profiles.forEach(function (p) {
      if (isNew(p.id) && !(ids && ids[p.id] !== undefined) && !profileIn(next.profiles, p.id)) next.profiles.push(clone(p));
    });
    diff.libraries.forEach(function (change) {
      var entry = clone(libraryIn(mine.libraries, change.plex_library_id));
      entry.profile_id = now(entry.profile_id);
      var had = libraryIn(next.libraries, change.plex_library_id);
      if (!had) { next.libraries.push(entry); return; }
      Object.keys(change).forEach(function (key) {
        var field = key === 'profile' ? 'profile_id' : key;
        if (field !== 'plex_library_id') had[field] = entry[field];
      });
    });
    return next;
  }

  /* The ids the server gave the new rules that *sent* held: by the library that uses them, else by name. */
  function idsOf(sent, answer) {
    var ids = {};
    sent.profiles.forEach(function (p) {
      if (!isNew(p.id)) return;
      var user = sent.libraries.filter(function (l) { return l.profile_id === p.id; })[0];
      var entry = user && libraryIn(answer.libraries, user.plex_library_id);
      var named = !entry && answer.profiles.filter(function (q) {
        return q.kind === p.kind && q.name === String(p.name || '').trim();
      })[0];
      if (entry) ids[p.id] = entry.profile_id;
      else if (named) ids[p.id] = named.id;
    });
    return ids;
  }

  function isDirty() {
    if (!F.saved) return false;
    var diff = changes(F.saved, toSave());
    return !!(diff.profiles.length || diff.libraries.length);
  }

  function addProfile(fields) {
    added += 1;
    var profile = Object.assign({ id: 'new-' + added, own_of: null, libraries: [], titles: [], for_titles: false }, fields);
    F.draft.profiles.push(profile);
    fresh[profile.id] = JSON.stringify(profile);
    return profile.id;
  }

  /* A library's name: Plex's, or what it is while Plex is away. */
  function libraryName(id) {
    var listed = F.plex ? libraryIn(F.plex.libraries, id) : null;
    if (listed && listed.title) return listed.title;
    var entry = F.draft ? libraryIn(F.draft.libraries, id) : null;
    var kind = entry ? entry.kind : listed && listed.suggested_kind;
    var word = { movie: 'Film library', tv: 'TV library', anime: 'Anime library' }[kind] || 'Library';
    var alike = (F.draft ? F.draft.libraries : []).filter(function (l) { return l.kind === kind; });
    var at = alike.indexOf(entry);
    return at > 0 ? word + ' ' + (at + 1) : word;
  }

  /* ── The entry in the list of sections ── */

  function nav() {
    var sub = document.querySelector('.setg-pg .stx-link[data-sec="libraries"] .stx-link__sub');
    if (!sub || !F.data) return;
    var lost = F.data.roots.filter(function (r) { return r.exists === false && r.libraries.length; })[0];
    var shut = F.data.roots.filter(function (r) { return r.unmarked && r.libraries.length; })[0];
    var away = F.data.roots.filter(function (r) { return r.away && r.libraries.length; })[0];
    var unset = !F.saved.libraries.length && F.plex && F.plex.libraries.length;
    sub.textContent = lost ? lost.path + ' can’t be found'
      : shut ? 'Can’t write to ' + shut.path
      : away ? away.path + ' isn’t connected'
      : unset ? 'Not set up yet' : 'Folders, quality, sync';
    sub.classList.toggle('is-bad', !!lost);
    sub.classList.toggle('is-warn', !lost && !!(shut || away));
  }

  /* ── The save bar ── */

  function changedNames(diff) {
    var profiles = diff.profiles.map(function (p) { return p.key; });
    var entries = diff.libraries.map(function (l) { return String(l.plex_library_id); });
    var out = F.draft.libraries.filter(function (l) {
      return entries.indexOf(String(l.plex_library_id)) !== -1 || profiles.indexOf(String(l.profile_id)) !== -1;
    }).map(function (l) { return libraryName(l.plex_library_id); });
    F.draft.profiles.forEach(function (p) {
      if (profiles.indexOf(String(p.id)) === -1) return;
      var its = p._title ? [p._title] : ((F.data && F.data.own) || []).filter(function (t) { return t.profile_id === p.id; });
      its.forEach(function (t) { out.push(t.name); });
    });
    return out;
  }

  function isSetup(diff) {
    return diff.libraries.some(function (l) { return !libraryIn(F.saved.libraries, l.plex_library_id); });
  }

  /* The sections with changes of the general save bar. */
  function general() {
    var sb = MM.settings.savebar;
    return sb && sb.names ? sb.names() : [];
  }

  /* What is unsaved, by name: the views' own *diff*, then the general bar's sections *also*. */
  function allNames(diff, also) {
    var names = diff.profiles.length || diff.libraries.length ? changedNames(diff) : [];
    return names.concat(also.filter(function (name) { return names.indexOf(name) === -1; }));
  }

  /* The draft a save sends: without the set-ups nobody has touched, while there is anything else
     to save. Alone, such a set-up is what the bar offers, until a save has gone by it. */
  function toSave() {
    var only = F.offered ? F.offered() : [];
    if (!only.length) return F.draft;
    function without(ids) {
      var draft = clone(F.draft);
      draft.libraries = draft.libraries.filter(function (l) { return ids.indexOf(String(l.plex_library_id)) === -1; });
      return draft;
    }
    var rest = changes(F.saved, without(only));
    if (rest.profiles.length || rest.libraries.length || general().length) return without(only);
    return without(only.filter(function (id) { return F.passed[id]; }));
  }

  function saveLabel(diff) {
    return !!diff.libraries.length && isSetup(diff) ? 'Set Up' : 'Save Settings';
  }

  /* The bar as the draft and the general bar have it now. */
  function changed() {
    if (!ready || saving) return;
    var diff = F.saved ? changes(F.saved, toSave()) : { profiles: [], libraries: [] };
    var also = general();
    seen = also.length > 0;
    if (!diff.profiles.length && !diff.libraries.length && !also.length) { bar.clear(); return; }
    var names = allNames(diff, also);
    var label = saveLabel(diff);
    bar.unsaved(label === 'Set Up' ? 'Ready to set up' : 'Unsaved changes',
      names.length > 2 ? names[0] + ' and ' + (names.length - 1) + ' more' : F.join(names), label);
  }

  /* *partly* where some of what was to be saved is stored. */
  function fail(message, label, at, partly) {
    bar.failed(message, label);
    if (partly) bar.say('Partly saved', message);
    seen = general().length > 0;
    frame.refused(at, message);
  }

  /* What is said first of a save whose general part, *got*, is stored; '' where it sent nothing. */
  function storedSoFar(got) {
    var keys = got.sent || [];
    var chosen = keys.indexOf('plex_libraries') !== -1 || keys.indexOf('disk_thresholds') !== -1;
    var often = keys.indexOf('library_sync_interval') !== -1;
    var others = (got.sections || []).filter(function (name) { return name !== 'Libraries'; });
    var said = [];
    if (chosen && often) said.push('Which libraries, their folders and how often they are synced were saved.');
    else if (chosen) said.push('Which libraries and their folders were saved.');
    else if (often) said.push('How often libraries are synced was saved.');
    if (others.length) said.push((said.length ? 'So were your' : 'Your') + ' changes to ' + F.join(others) + (said.length ? '.' : ' were saved.'));
    return said.join(' ');
  }

  /* A read that starts now, not one that was out before what was just stored. */
  function again() { return loading ? loading.then(load) : load(); }

  function howLong(seconds) {
    return seconds < 5400 ? plural(Math.ceil(seconds / 60), 'minute') : plural(Math.round(seconds / 3600), 'hour');
  }

  function countDown(seconds, dropped, done) {
    if (seconds <= 0 || dropped()) { saving = false; done(); return; }
    bar.say('A lot of changes at once', 'Saving in ' + seconds + ' s');
    setTimeout(function () { countDown(seconds - 1, dropped, done); }, 1000);
  }

  function save(fromKeyboard) {
    if (!saving) underWay = send(fromKeyboard);
    return underWay;
  }

  /* What of a save's answer is said: every line but one about the folder whose note the person is
     looking at, and the folders among them that take no writing, to try once more. */
  function news(answer) {
    var top = frame.top();
    var open = top && top.name === 'library' ? libraryIn(F.draft.libraries, top.arg) : null;
    function about(line, r) {
      return line.indexOf('folder ' + r.path + ' ') !== -1 || line.indexOf('folder ' + r.path + ',') !== -1;
    }
    var seen = answer.roots.filter(function (r) { return open && r.id === open.root_folder_id && (r.away || r.unmarked); });
    var lines = (answer.said || []).filter(function (line) {
      return !seen.some(function (r) { return about(line, r); });
    });
    var stuck = answer.roots.filter(function (r) {
      return r.unmarked && lines.some(function (line) { return about(line, r); });
    });
    return { words: lines.join(' '), stuck: stuck };
  }

  /* Says *said*; one of a folder that takes no writing is no good news, and can be tried again. */
  function tell(said) {
    if (!said.words) return;
    if (!said.stuck.length) { window.UIFeedback.toast(said.words); return; }
    window.UIFeedback.toast(said.words, {
      variant: 'error',
      action: { label: 'Try again', onClick: function () { said.stuck.forEach(tryAgain); } }
    });
  }

  function tryAgain(root) {
    var failed = null;
    MM.api.post('/api/engine/roots/' + root.id + '/connected').catch(function (err) {
      failed = err;
    }).then(load).then(function () {
      if (failed) window.UIFeedback.error(MM.api.messageOf(failed, 'mediaman didn’t answer. Try again.'));
      else window.UIFeedback.success('mediaman uses ' + root.path + ' now.');
    });
  }

  /* Gives each title its new rules, and reads again so that the page says who has which. */
  function assign(made, ids, dropped) {
    // One dialog for them all, where the save's own confirmation has since run out.
    return MM.reauth.run(function () {
      if (dropped()) return Promise.reject(new Error('discarded'));
      return Promise.all(made.map(function (p) {
        var choice = { profile_id: ids[p.id] };
        if (p._title.overridden) choice.overrides = {}; // the new rules hold what they said
        return MM.api.post(manage(p._title.ref), choice);
      }));
    }, { what: 'save these settings' }).then(function () { return MM.api.get(API); });
  }

  /* Deletes the rules made for titles by a save that was discarded, and resolves to the ids gone.
     The server keeps those that are in use. */
  function unmake() {
    var made = Object.keys(kept).map(function (key) { return kept[key]; });
    kept = {};
    return Promise.all(made.map(function (id) {
      return MM.api.delete(API + '/rules/' + id).then(function () { return id; }, function () { return null; });
    }));
  }

  /* Sends the general bar's changes, then, once they are stored, the views'. *before* says what an
     earlier try of this save has stored. */
  function send(fromKeyboard, before) {
    var sent = null;
    var body = { profiles: [], libraries: [] };
    // With nothing read there is nothing of the views' to send, and the general changes still go.
    if (F.saved) {
      F.before.forEach(function (bring) { bring(); });
      var draft = toSave();
      for (var i = 0; i < F.checks.length; i++) {
        var no = F.checks[i](draft);
        if (no) { failRest(no.message, no.at, bar.label()); return Promise.resolve(false); }
      }
      // Rules made since, from elsewhere, have taken the name.
      F.draft.profiles.forEach(function (p) {
        var taken = p._title && !kept[p.id] && !untouched(p) && F.saved.profiles.some(function (q) { return q.name === p.name; });
        if (taken) p.name = free(p._title.name);
      });
      sent = clone(toSave());
      body = changes(F.saved, sent);
    }
    var goneBy = sent && F.offered ? F.offered().filter(function (id) { return !libraryIn(sent.libraries, id); }) : [];
    function passBy() { goneBy.forEach(function (id) { F.passed[id] = true; }); }
    var holds = !!(body.profiles.length || body.libraries.length);
    var also = general();
    if (!holds && !also.length) { changed(); return Promise.resolve(!!F.saved); }
    // A set a try has made is changed where it is, never made again.
    body.profiles = body.profiles.map(function (change) {
      var was = profileIn(F.saved.profiles, kept[change.key]);
      return was ? Object.assign({ key: String(was.id) }, fieldsOf(profileIn(sent.profiles, change.key), was)) : change;
    });
    var setup = holds && isSetup(body);
    var half = false; // the rules are stored, and no title has them yet
    var slow;
    var started = discarded;
    function dropped() { return discarded !== started; }
    saving = true;
    bar.saving(setup ? 'Ready to set up' : 'Unsaved changes');
    slow = setTimeout(function () { bar.say('Saving…', 'This is taking longer than usual.'); }, SLOW_MS);
    if (!also.length) return ofViews();
    return MM.settings.savebar.save().then(function (got) {
      if (dropped()) {
        if (got.ok || got.partly) before = storedSoFar(got) || before;
        return abandon();
      }
      if (!got.ok) return refusedGeneral(got);
      before = storedSoFar(got) || before;
      if (got.message) window.UIFeedback.toast(got.message);
      return holds ? ofViews() : generalOnly(got.nothing);
    });

    /* Nothing of the views' is sent; the general bar's words say why. */
    function refusedGeneral(got) {
      clearTimeout(slow);
      saving = false;
      if (!got.message) { changed(); return false; }
      if (!got.partly) {
        fail(got.message);
        if (got.unsure) bar.say('Not sure it saved', got.message);
        return false;
      }
      // Read again first, as a read takes the words off the bar.
      var folders = body.libraries.some(function (l) { return l.new_folder || l.root_folder_id; });
      var rest = folders ? ' Quality rules, title choices and folders for new titles were not sent.'
        : ' Quality rules and title choices were not sent.';
      return again().then(function () {
        fail(got.message + (holds ? rest : ''), null, null, true);
        return false;
      });
    }

    function generalOnly(nothing) {
      clearTimeout(slow);
      saving = false;
      // With nothing sent, nothing is said to be saved.
      if (nothing) { changed(); return true; }
      passBy();
      bar.stored();
      if (general().length) changed();
      else { seen = false; bar.saved('Saved', '', fromKeyboard); }
      return again().then(function () { return true; });
    }

    /* Ends a save whose changes were discarded while it was out: what is stored by now is said, and
       read again. */
    function abandon() {
      clearTimeout(slow);
      saving = false;
      changed();
      if (before) window.UIFeedback.toast(before);
      return unmake().then(again).then(function () { return false; });
    }

    function ofViews() {
      // Asked again once the password is given, by when the changes may be discarded.
      function post() { return dropped() ? Promise.reject(new Error('discarded')) : MM.api.post(API, body); }
      return MM.reauth.run(post, { what: 'save these settings' }).then(function (answer) {
        var ids = Object.assign(idsOf(sent, answer), kept);
        var made = sent.profiles.filter(function (p) { return p._title && ids[p.id] !== undefined; });
        if (!made.length) return stored(answer, ids);
        made.forEach(function (p) { kept[p.id] = ids[p.id]; });
        if (dropped()) {
          return unmake().then(function (gone) {
            answer.profiles = answer.profiles.filter(function (p) { return gone.indexOf(p.id) === -1; });
            return stored(answer, ids);
          });
        }
        half = true;
        return assign(made, ids, dropped).then(function (now) {
          now.said = answer.said;
          return stored(now, ids);
        });
      }).catch(function (err) {
        if (dropped()) return abandon();
        clearTimeout(slow);
        var wait = err && err.status === 429 && err.data && err.data.retry_after;
        if (wait && wait <= 60 && !half) {
          return new Promise(function (done) {
            countDown(Math.ceil(wait), dropped, function () { done(dropped() ? abandon() : send(fromKeyboard, before)); });
          });
        }
        saving = false;
        // Gone since the page was read: until it is read again, every try and Discard meet the same answer.
        if (half || (err && err.status === 404 && err.data && err.data.at)) {
          return load().then(function () {
            var words = MM.api.messageOf(err, NO_ANSWER) + (half ? '' : ' Someone changed the settings meanwhile.');
            if (isDirty()) failRest(words, null, bar.label());
            else window.UIFeedback.error(before ? before + ' The rest was not: ' + words : words);
            return false;
          });
        }
        // The password box was shut: that was the person's own doing, and needs no word unless
        // something is stored by now.
        if (err && err.error === 'reauth_cancelled') {
          if (before) failRest('you didn’t confirm it’s you.');
          else changed();
          return false;
        }
        if (wait) failRest('Too many changes. Try again in ' + howLong(wait) + '.');
        else if (!err || !err.status || err.status >= 500) {
          // It may be stored: nothing is said to be.
          if (before) fail(before + ' mediaman didn’t answer about the rest. Your changes are still here.', null, null, true);
          else fail(NO_ANSWER);
        } else failRest(MM.api.messageOf(err, NO_ANSWER), err.data && err.data.at);
        return false;
      });
    }

    function failRest(message, at, label) {
      if (before) fail(before + ' The rest was not: ' + message, label, at, true);
      else fail(message, label, at);
    }

    function stored(answer, ids) {
      clearTimeout(slow);
      // After a Discard the draft is what was saved and what was changed since, not what was sent.
      F.draft = rebase(dropped() ? F.saved : sent, F.draft, picked(answer), ids);
      F.data = answer;
      F.saved = picked(answer);
      saving = false;
      kept = {};
      passBy();
      bar.stored();
      frame.renderAll('saved', ids);
      nav();
      var left = changes(F.saved, toSave());
      if (left.profiles.length || left.libraries.length || general().length) { changed(); return true; }
      seen = false;
      bar.saved('Saved', 'Counts from the next search.', fromKeyboard);
      tell(news(answer));
      return true;
    }
  }

  /* Names the folder a library is saved with once more, in a save of its own: the server takes that
     as the word that it is right as it is. What else is unsaved stays so. */
  function chooseAgain(id) {
    if (saving) return underWay;
    var was = libraryIn(F.saved.libraries, id);
    var body = { profiles: [], libraries: [{ plex_library_id: was.plex_library_id, root_folder_id: was.root_folder_id }] };
    saving = true;
    underWay = MM.reauth.run(function () { return MM.api.post(API, body); }, { what: 'use this folder again' }).then(function (answer) {
      saving = false;
      take(answer);
      frame.renderAll('data');
      nav();
      changed();
      var root = answer.roots.filter(function (r) { return r.id === was.root_folder_id; })[0];
      var said = news(answer);
      if (root && root.away) window.UIFeedback.error(root.path + ' still isn’t connected');
      else if (root && root.unmarked) tell({ words: answer.said.join(' '), stuck: [root] });
      else if (root && root.exists) window.UIFeedback.success(['mediaman uses ' + root.path + ' again.', said.words].join(' ').trim());
      else tell(said);
      return false; // nothing of the draft was stored
    }, function (err) {
      saving = false;
      changed();
      if (err && err.error === 'reauth_cancelled') return false;
      window.UIFeedback.error(MM.api.messageOf(err, 'mediaman didn’t answer. Try again.'));
      return false;
    });
    return underWay;
  }

  function putBack() {
    F.discarding.forEach(function (forget) { forget(); });
    if (F.saved) {
      F.draft = clone(F.saved);
      frame.renderAll('discard');
    }
    changed();
  }

  function discard() {
    // What is on its way can't be taken back; nothing more of that save is sent.
    // The general bar says no to this while it is sending itself.
    if (saving) {
      discarded += 1;
      putBack();
      if (general().length) MM.settings.savebar.discardNow();
      return;
    }
    // No save is out, so what an earlier one made for a title and could not give it goes too.
    function all() {
      putBack();
      if (Object.keys(kept).length) unmake().then(load);
    }
    if (!general().length) { all(); return; }
    MM.settings.savebar.discardNow().then(function (got) {
      // Where the server couldn't be asked what it holds, everything stays.
      if (!got.ok && got.message) {
        fail(got.message, saveLabel(F.saved ? changes(F.saved, toSave()) : { libraries: [] }));
      } else all();
    });
  }

  /* What Discard's question says where it puts back more than Libraries. */
  function discards() {
    var more = general().some(function (name) { return name !== 'Libraries'; });
    return more ? 'Every setting goes back to how it was last saved.' : null;
  }

  /* ── Reading ── */

  /* A choice of rules or of a folder that a new read no longer holds goes back to how the library
     is saved: no save that names it would be taken. */
  function stillThere(draft, saved, roots) {
    draft.libraries.forEach(function (l) {
      var was = libraryIn(saved.libraries, l.plex_library_id) || {};
      if (l.profile_id && !profileIn(draft.profiles, l.profile_id)) l.profile_id = was.profile_id || null;
      if (l.root_folder_id && !roots.some(function (r) { return r.id === l.root_folder_id; })) {
        l.root_folder_id = was.root_folder_id || null;
      }
    });
    return draft;
  }

  /* What the server holds now, under what is unsaved. */
  function take(data) {
    var next = picked(data);
    F.draft = F.saved ? stillThere(rebase(F.saved, F.draft, next), next, data.roots) : clone(next);
    F.saved = next;
    F.data = data;
  }

  /* Settles once the views have redrawn, or the read has failed; the one under way serves them all. */
  function load() {
    if (loading) return loading;
    // A save's answer is a read too, but not of Plex's libraries.
    if (saving) return underWay.then(load);
    frame.lost = false;
    if (!F.data) frame.renderAll();
    changed();
    loading = Promise.all([
      MM.api.get(API),
      MM.api.get('/api/engine/libraries').catch(function () { return { libraries: [], plex_available: false }; })
    ]).then(function (got) {
      loading = null;
      take(got[0]);
      F.plex = got[1];
      frame.renderAll('data');
      nav();
      changed();
    }, function () {
      loading = null;
      frame.lost = true;
      // What was read before stays on show.
      if (!F.data) frame.renderAll();
      changed();
    });
    return loading;
  }

  /* ── The pane ── */

  function init() {
    ready = frame.init();
    if (!ready) return;
    bar.wire(save, discard, discards);
    document.addEventListener('mm:settings-edited', function () {
      if (saving) return;
      // Its line on what else a press there saves.
      if (F.home) F.home.paint();
      // The general bar also tells of its own success fading, which is no news here.
      if (seen || general().length) changed();
    });
  }

  Object.assign(F, {
    init: init,
    changed: changed,
    isDirty: isDirty,
    discard: discard,
    reload: load,
    save: save,
    chooseAgain: chooseAgain,
    pending: function () { return allNames(changes(F.saved, toSave()), general()); },
    addProfile: addProfile,
    untouched: untouched,
    freeName: free,
    manage: manage,
    profile: function (id) { return profileIn(F.draft.profiles, id); },
    library: function (id) { return libraryIn(F.draft.libraries, id); },
    libraryName: libraryName,
    nav: nav
  });
})();
