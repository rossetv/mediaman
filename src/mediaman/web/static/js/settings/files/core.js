/**
 * settings/files/core.js — Quality & Files: the state, the save and sending late, on the frame of
 * views, bar and parts in settings/views.js. All of it is MM.settings.files (F below).
 *
 * A view registers under a name, and its address picks it (v.arg is the id):
 *   home `settings/files`, library `…/library-<id>`, title `…/title-<movie|tv>-<tmdb id>`,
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
 * Draw: start with F.head(v, sub). A button with data-you-go="settings/files/…" opens a view and
 * gets the focus back; F.open(path, state) does the same and hands the view v.state. F.up() goes
 * back one view.
 *
 * Read F.data (the GET body), F.plex (GET /api/engine/libraries), F.saved and F.draft (both
 * {profiles, libraries} as the server has them) afresh each time: a read or a save replaces the
 * objects. To change something, change F.draft and call F.changed(); the bar and the save are
 * core's. F.save() is the bar's Save for a button in a view: it resolves true once stored, false
 * where it was not (the bar says why). F.pending() names what that save would carry. F.reload() reads again and resolves once that has ended,
 * well or not. New rules: F.addProfile(fields) returns their id. A library set up by the draft is a new
 * entry in F.draft.libraries. A key starting with _ is never sent. New rules with `_title`
 * {ref, name} are given to that title once stored, and are not sent while they are as they were
 * added. `ids` in redraw('saved') maps the ids of new rules to those the server gave them.
 * F.checks takes functions that return {message, at} to stop a save.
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

  var frame = MM.settings.views({ base: 'settings/files', name: 'files', attr: 'data-files', ids: ['library', 'title'], load: load });
  var F = MM.settings.files = frame.page;
  Object.assign(F, { plex: null, saved: null, draft: null, checks: [] });
  var bar = frame.bar;
  var plural = F.plural;

  var fresh = {}; // new rules as they were added, by id
  var added = 0;
  var kept = {}; // sets a save stored and could not give to their title: id by the new rules' own
  var ready = false; // init found the section and its bar
  var loading = null;
  var saving = false;
  var underWay = null; // the save the bar is on, a Promise of whether it was stored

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
    var diff = changes(F.saved, F.draft);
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
    var sub = document.querySelector('.setg-pg .stx-link[data-sec="files"] .stx-link__sub');
    if (!sub || !F.data) return;
    var lost = F.data.roots.filter(function (r) { return r.exists === false && r.libraries.length; })[0];
    var shut = F.data.roots.filter(function (r) { return r.unmarked && r.libraries.length; })[0];
    var away = F.data.roots.filter(function (r) { return r.away && r.libraries.length; })[0];
    var unset = !F.saved.libraries.length && F.plex && F.plex.libraries.length;
    sub.textContent = lost ? lost.path + ' can’t be found'
      : shut ? 'Can’t write to ' + shut.path
      : away ? away.path + ' isn’t connected'
      : unset ? 'Not set up yet' : 'How good, and where it goes';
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

  /* The bar as the draft has it now. */
  function changed() {
    if (!ready || saving || !F.saved) return;
    var diff = changes(F.saved, F.draft);
    if (!diff.profiles.length && !diff.libraries.length) { bar.clear(); return; }
    var names = changedNames(diff);
    var setup = isSetup(diff);
    bar.unsaved(setup ? 'Ready to set up' : 'Unsaved changes',
      names.length > 2 ? names[0] + ' and ' + (names.length - 1) + ' more' : F.join(names),
      setup ? 'Set Up' : 'Save Settings');
  }

  function fail(message, label, at) {
    bar.failed(message, label);
    frame.refused(at, message);
  }

  function howLong(seconds) {
    return seconds < 5400 ? plural(Math.ceil(seconds / 60), 'minute') : plural(Math.round(seconds / 3600), 'hour');
  }

  function countDown(seconds, done) {
    if (seconds <= 0) { saving = false; done(); return; }
    bar.say('A lot of changes at once', 'Saving in ' + seconds + ' s');
    setTimeout(function () { countDown(seconds - 1, done); }, 1000);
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
  function assign(made, ids) {
    return Promise.all(made.map(function (p) {
      var choice = { profile_id: ids[p.id] };
      if (p._title.overridden) choice.overrides = {}; // the new rules hold what they said
      return MM.api.post(manage(p._title.ref), choice);
    })).then(function () { return MM.api.get(API); });
  }

  function send(fromKeyboard) {
    if (!F.saved) return Promise.resolve(false);
    for (var i = 0; i < F.checks.length; i++) {
      var no = F.checks[i]();
      if (no) { fail(no.message, bar.label(), no.at); return Promise.resolve(false); }
    }
    // Rules made since, from elsewhere, have taken the name.
    F.draft.profiles.forEach(function (p) {
      var taken = p._title && !kept[p.id] && !untouched(p) && F.saved.profiles.some(function (q) { return q.name === p.name; });
      if (taken) p.name = free(p._title.name);
    });
    var sent = clone(F.draft);
    var body = changes(F.saved, sent);
    if (!body.profiles.length && !body.libraries.length) { changed(); return Promise.resolve(true); }
    // A set a try has made is changed where it is, never made again.
    body.profiles = body.profiles.map(function (change) {
      var was = profileIn(F.saved.profiles, kept[change.key]);
      return was ? Object.assign({ key: String(was.id) }, fieldsOf(profileIn(sent.profiles, change.key), was)) : change;
    });
    var setup = isSetup(body);
    var half = false; // the rules are stored, and no title has them yet
    saving = true;
    bar.saving(setup ? 'Ready to set up' : 'Unsaved changes');
    var slow = setTimeout(function () { bar.say('Saving…', 'This is taking longer than usual.'); }, SLOW_MS);
    return MM.reauth.run(function () { return MM.api.post(API, body); }, { what: 'save these settings' }).then(function (answer) {
      var ids = Object.assign(idsOf(sent, answer), kept);
      var made = sent.profiles.filter(function (p) { return p._title && ids[p.id] !== undefined; });
      if (!made.length) return stored(answer, ids);
      half = true;
      made.forEach(function (p) { kept[p.id] = ids[p.id]; });
      return assign(made, ids).then(function (now) {
        now.said = answer.said;
        return stored(now, ids);
      });
    }).catch(function (err) {
      clearTimeout(slow);
      var wait = err && err.status === 429 && err.data && err.data.retry_after;
      if (wait && wait <= 60 && !half) {
        return new Promise(function (done) {
          countDown(Math.ceil(wait), function () { done(send(fromKeyboard)); });
        });
      }
      saving = false;
      // Gone since the page was read: until it is read again, every try and Discard meet the same answer.
      if (half || (err && err.status === 404 && err.data && err.data.at)) {
        return load().then(function () {
          var words = MM.api.messageOf(err, NO_ANSWER) + (half ? '' : ' Someone changed the settings meanwhile.');
          if (isDirty()) fail(words, bar.label());
          else window.UIFeedback.error(words);
          return false;
        });
      }
      // The password box was shut: that was the person's own doing, and needs no word.
      if (err && err.error === 'reauth_cancelled') { changed(); return false; }
      if (wait) fail('Too many changes. Try again in ' + howLong(wait) + '.');
      else if (!err || !err.status || err.status >= 500) fail(NO_ANSWER);
      else fail(MM.api.messageOf(err, NO_ANSWER), null, err.data && err.data.at);
      return false;
    });

    function stored(answer, ids) {
      clearTimeout(slow);
      F.draft = rebase(sent, F.draft, picked(answer), ids);
      F.data = answer;
      F.saved = picked(answer);
      saving = false;
      bar.stored();
      frame.renderAll('saved', ids);
      nav();
      if (isDirty()) { changed(); return true; }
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

  function discard() {
    if (saving || !F.saved) return;
    F.draft = clone(F.saved);
    frame.renderAll('discard');
    changed();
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
    });
    return loading;
  }

  /* ── The pane ── */

  // What waits for its toast to go is sent as the pane does.
  function onHidden(e) {
    if (e.detail && e.detail.group === 'settings') MM.later.flush();
  }

  function init() {
    ready = frame.init();
    if (!ready) return;
    bar.wire(save, discard);
    document.addEventListener('mm:you-hidden', onHidden);
  }

  Object.assign(F, {
    init: init,
    changed: changed,
    isDirty: isDirty,
    discard: discard,
    reload: load,
    save: save,
    chooseAgain: chooseAgain,
    pending: function () { return changedNames(changes(F.saved, F.draft)); },
    addProfile: addProfile,
    untouched: untouched,
    freeName: free,
    manage: manage,
    profile: function (id) { return profileIn(F.draft.profiles, id); },
    library: function (id) { return libraryIn(F.draft.libraries, id); },
    libraryName: libraryName,
    nav: nav,
    later: function (message, what, undo) { return MM.later(message, what, undo); }
  });
})();
