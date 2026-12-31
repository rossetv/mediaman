/**
 * panel/libraries/core.js — Libraries: what the server holds, the changes made to it, saved as they
 * are made, and the places of the page. All of it is MM.panel.libraries (F below).
 *
 *   F.register(name, {
 *     title(v),     its heading, from v.arg alone
 *     build(v),     fills v.body, once what the server holds has been read
 *     sync(v),      shows what the server and the draft hold now, keeping what is typed
 *     exists(v),    optional: false sends a gone id back to Libraries
 *     leave(v)      optional
 *   })
 *   v = {name, arg, path, body}
 *
 * The address picks the view: `settings/libraries` is home, `…/library-<id>` library,
 * `…/title-<movie|tv>-<tmdb id>` title, and choose, paths, not-taken by name.
 *
 * Read F.data (the GET body), F.plex (GET /api/engine/libraries), F.saved and F.draft (both
 * {profiles, libraries} as the server has them) afresh each time. To change something, change
 * F.draft and call F.changed(said): what differs from F.saved is sent, a change of the finer rules
 * only, never what stayed as it was, with Undo. F.save(true) also sends the set-ups that opening a
 * library made and nobody touched (F.marks, by library id). F.checks take the draft about to be
 * sent and give a message to stop it. New rules: F.addProfile(fields) returns their id; rules with
 * `_title` {ref, name, was} are given to that title once stored.
 */
(function () {
  'use strict';

  var MM = window.MM;
  MM.panel = MM.panel || {};

  var BASE = 'settings/libraries';
  var API = '/api/engine/quality-files';
  var SOON_MS = 300;
  var TYPED_MS = 800;
  // Rules' fields that are the server's to say.
  var SERVERS = ['id', 'own_of', 'libraries', 'titles', 'for_titles'];
  var SAID = 'Saved. Counts from the next search.';

  var F = MM.panel.libraries = { data: null, plex: null, saved: null, draft: null, marks: {}, checks: [], engine: true };

  var views = {};
  var mounted = []; // by view element: the view drawn in it
  var current = null;
  var lost = false;
  var reading = null;
  var added = 0;
  var fresh = {}; // new rules as they were added, by id
  var chain = Promise.resolve();
  var timer = null;
  var told = null; // what the next save says
  var root = null;

  /* ── Small parts ── */

  function esc(text) {
    return String(text === null || text === undefined ? '' : text)
      .replace(/[&<>"']/g, function (c) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
      });
  }

  function ico(name) { return '<svg class="ico" aria-hidden="true" focusable="false"><use href="#' + name + '"/></svg>'; }

  function plural(n, word) { return n.toLocaleString('en-GB') + ' ' + word + (n === 1 ? '' : 's'); }

  function join(list) {
    return list.length < 2 ? list.join('') : list.slice(0, -1).join(', ') + ' and ' + list[list.length - 1];
  }

  /* ── The draft ── */

  function clone(value) { return JSON.parse(JSON.stringify(value)); }
  function same(a, b) { return JSON.stringify(a === undefined ? null : a) === JSON.stringify(b === undefined ? null : b); }
  function picked(data) { return { profiles: clone(data.profiles), libraries: clone(data.libraries) }; }
  function isNew(id) { return /^new-/.test(String(id)); }
  function manage(ref) { return '/api/watch/manage/' + encodeURIComponent(ref) + '/profile'; }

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

  function untouched(profile) { return fresh[profile.id] === JSON.stringify(profile); }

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

  function nothing(diff) { return !diff.profiles.length && !diff.libraries.length; }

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

  /* *name*, or with a number after it where rules are called that already: names must differ, and
     nobody is shown them. */
  function freeName(name) {
    var taken = F.saved.profiles.concat(F.draft.profiles).map(function (p) { return p.name; });
    var short = name.slice(0, 90);
    var out = short;
    for (var n = 2; taken.indexOf(out) !== -1; n++) out = short + ' ' + n;
    return out;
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
    var places = MM.panel.places;
    if (places && places.lib(id)) return places.lib(id).title;
    var entry = F.draft ? libraryIn(F.draft.libraries, id) : null;
    var kind = entry ? entry.kind : listed && listed.suggested_kind;
    return { movie: 'Film library', tv: 'TV library', anime: 'Anime library' }[kind] || 'Library';
  }

  /* ── Saving ── */

  function marked(entry) { return JSON.stringify([entry, profileIn(F.draft.profiles, entry.profile_id)]); }

  /* The libraries set up only by opening their page, which nothing has changed since. */
  function offered() {
    return Object.keys(F.marks).filter(function (id) {
      var entry = libraryIn(F.draft.libraries, id);
      return !!entry && !libraryIn(F.saved.libraries, id) && marked(entry) === F.marks[id];
    });
  }

  function toSend(all) {
    var left = all ? [] : offered();
    var draft = clone(F.draft);
    draft.libraries = draft.libraries.filter(function (l) { return left.indexOf(String(l.plex_library_id)) === -1; });
    return draft;
  }

  /* What a save of *sent* over *before* says of the files already there. */
  function effect(before, sent) {
    var result = F.effect.work({ stock: F.data.stock, qualities: F.data.qualities, saved: before, draft: sent });
    var out = [];
    if (result.unknown) return '';
    if (result.newly) out.push('Up to ' + plural(result.newly, 'more file') + ' can be replaced by better copies.');
    else if (result.waiting) out.push(plural(result.waiting, 'file') + ' still waiting now follow this.');
    if (result.done) out.push(plural(result.done, 'file') + ' now count' + (result.done === 1 ? 's' : '') + ' as good enough.');
    var short = F.effect.short(result, function (id) {
      var library = libraryIn(sent.libraries, id);
      return library && F.data.roots.filter(function (r) { return r.id === library.root_folder_id; })[0];
    });
    if (short && short.free !== null) {
      out.push('That can take ' + F.effect.range(result.low, result.high) + ', and ' + libraryName(short.library) +
        ' has ' + F.effect.size(short.free) + ' left.');
    }
    return out.join(' ');
  }

  /* What puts *body* back, or null where part of it cannot be: a library that was not set up. */
  function inverse(before, sent, body, made) {
    if (body.libraries.some(function (l) { return !libraryIn(before.libraries, l.plex_library_id); })) return null;
    var profiles = [];
    body.profiles.forEach(function (change) {
      var was = profileIn(before.profiles, change.key);
      if (!was) return;
      var back = { key: String(was.id) };
      Object.keys(change).forEach(function (key) { if (key !== 'key') back[key] = was[key]; });
      profiles.push(back);
    });
    var libraries = [];
    body.libraries.forEach(function (change) {
      var was = libraryIn(before.libraries, change.plex_library_id);
      var out = { plex_library_id: was.plex_library_id };
      if ('kind' in change) out.kind = was.kind;
      if ('profile' in change && was.profile_id) out.profile = String(was.profile_id);
      if ('root_folder_id' in change && was.root_folder_id) out.root_folder_id = was.root_folder_id;
      ['series_type_default', 'monitor_new'].forEach(function (key) {
        if (key in change && was[key]) out[key] = was[key];
      });
      if (Object.keys(out).length > 1) libraries.push(out);
    });
    var titles = made.map(function (p) { return { ref: p._title.ref, was: p._title.was }; });
    if (!profiles.length && !libraries.length && !titles.length) return null;
    return { profiles: profiles, libraries: libraries, titles: titles, before: before };
  }

  function take(data) {
    var next = picked(data);
    // A set-up the page only offered gives way to the one the server has made meanwhile.
    offered().forEach(function (id) {
      if (!libraryIn(next.libraries, id)) return;
      F.draft.libraries = F.draft.libraries.filter(function (l) { return String(l.plex_library_id) !== id; });
      delete F.marks[id];
    });
    F.draft = F.saved ? stillThere(rebase(F.saved, F.draft, next), next, data.roots) : clone(next);
    F.saved = next;
    F.data = data;
  }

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

  function stored(sent, answer, ids) {
    F.draft = rebase(sent, F.draft, picked(answer), ids);
    F.saved = picked(answer);
    F.data = answer;
    Object.keys(F.marks).forEach(function (id) { if (libraryIn(F.saved.libraries, id)) delete F.marks[id]; });
    renderAll();
  }

  function assign(ref, choice) { return MM.api.post(manage(ref), choice); }

  /* Sends the rules and then, once they are stored, gives them to their titles. */
  function post(sent, body, made) {
    return MM.api.post(API, body).then(function (answer) {
      var ids = idsOf(sent, answer);
      var ours = made.filter(function (p) { return ids[p.id] !== undefined; });
      if (!ours.length) return stored(sent, answer, ids);
      return Promise.all(ours.map(function (p) {
        var choice = { profile_id: ids[p.id] };
        if (p._title.overridden) choice.overrides = {}; // the new rules hold what they said
        return assign(p._title.ref, choice);
      })).then(function () { return MM.api.get(API); }).then(function (now) {
        stored(sent, now, ids);
      }, function (err) {
        // The rules are stored and no title has them: they are unused, and go.
        return Promise.all(ours.map(function (p) { return MM.api['delete'](API + '/rules/' + ids[p.id]).catch(function () {}); }))
          .then(load).then(function () { throw err; });
      });
    });
  }

  function putBack(undo) {
    var body = { profiles: undo.profiles.slice(), libraries: undo.libraries.map(function (l) { return Object.assign({}, l); }) };
    // Rules that were only a library's went with it: they are made again as they were.
    body.libraries.forEach(function (l) {
      if (l.profile === undefined || profileIn(F.saved.profiles, l.profile)) return;
      var was = profileIn(undo.before.profiles, l.profile);
      if (!was) { delete l.profile; return; }
      var key = 'new-' + (++added);
      body.profiles.push(Object.assign({ key: key, for_library: l.plex_library_id }, fieldsOf(was)));
      l.profile = key;
    });
    return Promise.all(undo.titles.map(function (t) {
      var choice = { profile_id: t.was.profile_id };
      if (t.was.overrides) choice.overrides = t.was.overrides;
      return assign(t.ref, choice);
    })).then(function () {
      return nothing(body) ? MM.api.get(API) : MM.api.post(API, body);
    }).then(function (answer) {
      F.saved = picked(answer);
      F.draft = clone(F.saved);
      F.data = answer;
    });
  }

  /* Whether something that a save changed, *before* to *after*, has been changed again by *now*. */
  function changedSince(before, after, now) {
    var ours = changes(before, after);
    var later = changes(after, now);
    function again(list, id) {
      return ours[list].some(function (mine) {
        return later[list].some(function (theirs) {
          return String(theirs[id]) === String(mine[id]) &&
            Object.keys(mine).some(function (key) { return key !== id && key in theirs; });
        });
      });
    }
    return again('profiles', 'key') || again('libraries', 'plex_library_id') || after.profiles.some(function (made) {
      if (profileIn(before.profiles, made.id)) return false;
      var here = profileIn(now.profiles, made.id);
      return !here || !same(here.titles, made.titles);
    });
  }

  function revert() {
    var keep = offered();
    var mine = F.draft;
    F.draft = clone(F.saved);
    keep.forEach(function (id) {
      var entry = libraryIn(mine.libraries, id);
      F.draft.libraries.push(entry);
      var rules = profileIn(mine.profiles, entry.profile_id);
      if (rules && !profileIn(F.draft.profiles, rules.id)) F.draft.profiles.push(rules);
    });
    renderAll();
  }

  function flush(all, said) {
    if (!F.saved) return Promise.resolve({ saved: false });
    var sent = toSend(all);
    var body = changes(F.saved, sent);
    if (nothing(body)) return Promise.resolve({ saved: true });
    for (var i = 0; i < F.checks.length; i++) {
      var no = F.checks[i](sent);
      if (no) {
        MM.parts.say(no, { error: true });
        return Promise.resolve({ saved: false });
      }
    }
    // Rules made since, from elsewhere, may have taken the name.
    sent.profiles.forEach(function (p) {
      if (p._title && F.saved.profiles.some(function (q) { return q.name === p.name; })) p.name = freeName(p._title.name);
    });
    body = changes(F.saved, sent);
    var before = clone(F.saved);
    var made = sent.profiles.filter(function (p) {
      return body.profiles.some(function (c) { return c.key === String(p.id); }) && p._title;
    });
    var undo = inverse(before, sent, body, made);
    var note = effect(before, sent);
    var after = null;
    return MM.save.through({
      send: function () { return post(sent, body, made).then(function () { after = clone(F.saved); }); },
      back: undo ? function () {
        return MM.api.get(API).then(function (data) {
          if (!after || !changedSince(before, after, picked(data))) return putBack(undo);
          take(data);
          renderAll();
          return MM.save.CHANGED;
        });
      } : null,
      undo: !!undo,
      said: [said || SAID, note].filter(Boolean).join(' '),
      revert: revert,
      ask: function () {
        return load().then(function () {
          var is = nothing(changes(F.saved, sent));
          if (is) after = clone(F.saved);
          return is;
        });
      }
    }).then(function (result) {
      // Without an answer nothing can be told of what is stored, so it is read again.
      if (result.unsure) return load().then(function () { return result; });
      return result;
    });
  }

  function save(all) {
    clearTimeout(timer);
    timer = null;
    var said = told;
    told = null;
    chain = chain.then(function () { return flush(all, said); }, function () { return flush(all, said); });
    return chain;
  }

  function changed(said, typed) {
    told = said || told;
    clearTimeout(timer);
    timer = setTimeout(function () { save(false); }, typed ? TYPED_MS : SOON_MS);
    renderAll();
  }

  /* ── Reading ── */

  function load() {
    if (reading) return reading;
    lost = false;
    if (!F.engine) return Promise.resolve();
    reading = Promise.all([
      MM.api.get(API),
      MM.api.get('/api/engine/libraries').catch(function () { return { libraries: [], plex_available: false }; })
    ]).then(function (got) {
      reading = null;
      take(got[0]);
      F.plex = got[1];
      renderAll();
    }, function () {
      reading = null;
      lost = true;
      renderAll();
    });
    return reading;
  }

  /* Reads anew: a read already on its way may be older than what was just saved. */
  function reload() { return reading ? reading.then(load) : load(); }

  /* ── The page ── */

  function pathOf(path) {
    var rest = path === BASE ? '' : path.slice(BASE.length + 1);
    var last = rest.split('/').pop();
    var m = /^(library|title)-(.+)$/.exec(last);
    if (m) return { name: m[1], arg: m[2], path: path };
    return { name: last || 'home', arg: null, path: path };
  }

  function elementFor(path) {
    var all = Array.prototype.slice.call(root.querySelectorAll('.you-view'));
    var exact = all.filter(function (v) { return v.getAttribute('data-view') === path; })[0];
    // As the shell chooses: the view that names the place, else the one whose * stands for its end.
    return exact || all.filter(function (v) {
      var view = v.getAttribute('data-view');
      return view.indexOf('*') !== -1 && new RegExp('^' + view.replace('*', '[^/]+') + '$').test(path);
    })[0] || null;
  }

  function waiting(v) {
    if (lost) {
      v.body.innerHTML = '<div class="gl-group"><div class="setg-row"><div><div class="setg-row-lbl">These didn’t load.</div></div>' +
        '<div><button type="button" class="gl-btn" data-retry>Try again</button></div></div></div>';
      return;
    }
    v.body.innerHTML = '<p class="gl-note" role="status">Loading</p>';
  }

  function render(v) {
    var view = views[v.name];
    if (!view) return;
    if (F.engine && !F.data) { v.built = false; waiting(v); return; }
    if (view.exists && !view.exists(v)) {
      setTimeout(function () { if (current === v) MM.you.go(BASE, { replace: true }); }, 0);
      return;
    }
    if (!v.built) {
      v.built = true;
      view.build(v);
    }
    if (view.sync) view.sync(v);
  }

  function renderAll() {
    if (current) render(current);
    if (current && MM.you) MM.you.retitle();
  }

  function leaving() {
    if (!current) return;
    var view = views[current.name];
    if (current.built && view && view.leave) view.leave(current);
  }

  function shown(e) {
    var d = e.detail || {};
    if (d.group !== 'libraries') return;
    var at = pathOf(d.path);
    var el = elementFor(d.path);
    if (!el || !views[at.name]) return;
    var body = el.querySelector('[data-files]');
    var v = mounted.filter(function (m) { return m.body === body; })[0];
    if (current && current !== v) leaving();
    if (!v || v.path !== at.path) {
      mounted = mounted.filter(function (m) { return m !== v; });
      v = { name: at.name, arg: at.arg, path: at.path, body: body };
      body.textContent = '';
      mounted.push(v);
    }
    current = v;
    render(v);
    load();
  }

  function hidden(e) {
    if (!e.detail || e.detail.group !== 'libraries') return;
    leaving();
    current = null;
    if (timer) save(false);
  }

  function title(path) {
    if (path !== BASE && path.indexOf(BASE + '/') !== 0) return '';
    var at = pathOf(path);
    var view = views[at.name];
    return view ? view.title(at) : '';
  }

  function init() {
    root = document.querySelector('[data-you-group="libraries"]');
    if (!root) return;
    F.engine = !!root.querySelector('[data-engine="on"]');
    root.addEventListener('click', function (e) {
      if (!e.target.closest('[data-retry]')) return;
      lost = false;
      if (current) current.built = false;
      renderAll();
      load();
    });
    MM.you.frame(BASE, { title: title });
    document.addEventListener('mm:you-shown', shown);
    document.addEventListener('mm:you-hidden', hidden);
    // The disks and the folders are read after the page is drawn.
    ['mm:disks-read', 'mm:places'].forEach(function (name) { document.addEventListener(name, renderAll); });
    document.addEventListener('mm:saved', function (e) {
      var keys = e.detail.keys;
      if (keys.indexOf('plex_libraries') !== -1 || keys.indexOf('disk_thresholds') !== -1) renderAll();
    });
    window.addEventListener('pagehide', function () { if (timer) save(false); });
  }

  Object.assign(F, {
    BASE: BASE,
    init: init,
    register: function (name, view) { views[name] = view; },
    renderAll: renderAll,
    load: load,
    reload: reload,
    changed: changed,
    save: save,
    changes: changes,
    addProfile: addProfile,
    untouched: untouched,
    freeName: freeName,
    marked: marked,
    manage: manage,
    profile: function (id) { return profileIn(F.draft.profiles, id); },
    library: function (id) { return libraryIn(F.draft.libraries, id); },
    savedLibrary: function (id) { return libraryIn(F.saved.libraries, id); },
    savedProfile: function (id) { return profileIn(F.saved.profiles, id); },
    libraryName: libraryName,
    esc: esc,
    ico: ico,
    plural: plural,
    join: join
  });
})();
