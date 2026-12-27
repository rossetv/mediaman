/**
 * settings/files/home.js — the first view of Libraries: a card for each library and what
 * it takes, what needs a person's hand, and the titles with their own quality.
 *
 *   F.libs        the libraries Plex lists and the ones set up, and setting one up
 *   F.home.paint() draws the view again, when it is on show
 */
(function () {
  'use strict';

  var F = window.MM.settings.files;
  var FULL = 100 * 1024 * 1024; // what the engine leaves free on a disk
  var TILES = { movie: ['orange', 'i-film'], tv: ['blue', 'i-tv'], anime: ['purple', 'i-star'] };
  var COUNTS = ['', 'one', 'two', 'three', 'four', 'five'];
  var LISTED = 8; // the titles shown before Show all

  /* ── The libraries ── */

  function listed(id) {
    return F.plex.libraries.filter(function (l) { return String(l.plex_library_id) === String(id); })[0] || null;
  }

  function saved(id) {
    return F.saved.libraries.filter(function (l) { return String(l.plex_library_id) === String(id); })[0] || null;
  }

  function ids() {
    var out = F.plex.libraries.map(function (l) { return String(l.plex_library_id); });
    F.draft.libraries.forEach(function (l) {
      if (out.indexOf(String(l.plex_library_id)) === -1) out.push(String(l.plex_library_id));
    });
    return out;
  }

  function guess(id) {
    var plex = listed(id) || {};
    return { kind: plex.guess_kind || plex.suggested_kind || 'tv', path: plex.guess_path || null };
  }

  function rulesKind(kind) { return kind === 'movie' ? 'movie' : 'tv'; }

  /* Gives the library rules in the draft where it has none; true when that changed the draft. */
  function setUp(id) {
    var entry = F.library(id);
    if (entry && F.profile(entry.profile_id)) return false;
    var as = entry ? { kind: entry.kind, path: null } : guess(id);
    var kind = rulesKind(as.kind);
    var rules = F.addProfile(Object.assign(F.rules.starting(kind), { kind: kind, for_library: String(id) }));
    if (entry) {
      entry.profile_id = rules;
      return true;
    }
    var root = F.data.roots.filter(function (r) { return r.path === as.path && rulesKind(r.kind) === kind; })[0];
    F.draft.libraries.push({
      plex_library_id: String(id), kind: as.kind, profile_id: rules,
      root_folder_id: root ? root.id : null, new_folder: root ? null : as.path
    });
    return true;
  }

  /* Takes back what setUp did. */
  function drop(id) {
    var entry = F.library(id);
    var was = saved(id);
    if (was) entry.profile_id = was.profile_id;
    else F.draft.libraries = F.draft.libraries.filter(function (l) { return l !== entry; });
  }

  /* Where the library's titles go: {path, root} (root null for a folder not added yet). */
  function folder(entry) {
    var root = F.data.roots.filter(function (r) { return r.id === entry.root_folder_id; })[0];
    if (root) return { path: root.path, root: root };
    return entry.new_folder ? { path: entry.new_folder, root: null } : null;
  }

  /* What is wrong with a library, as {bad} or {warn}; null for none. */
  function trouble(id) {
    var entry = F.library(id);
    var plex = listed(id);
    if (!entry) return plex && plex.guess_path ? null : { warn: 'Not set up, so nothing is downloaded' };
    if (F.plex.plex_available && plex && plex.title === null) return { warn: 'Plex no longer has this library' };
    var at = folder(entry);
    if (!at) return { warn: 'No folder, so nothing can be added' };
    var root = at.root;
    if (!root) return null;
    if (root.exists === false) return { bad: root.path + ' can’t be found' };
    if (root.unmarked) {
      return { warn: 'mediaman can’t write to the ' + ({ movie: 'films', anime: 'anime' }[entry.kind] || 'TV') + ' folder. Check its permissions.' };
    }
    if (root.away) return { bad: root.path + ' isn’t connected' };
    if (root.free_bytes !== null && root.free_bytes < FULL) return { bad: 'The disk is full' };
    return root.deletable && root.deletable !== 'yes' ? { warn: 'Old copies can’t be deleted' } : null;
  }

  /* What is unsaved besides setting up the libraries *set*, by name: a save carries it too. */
  function besides(set) {
    var these = set.map(F.libraryName);
    return F.pending().filter(function (name) { return these.indexOf(name) === -1; });
  }

  F.libs = {
    besides: besides,
    has: function (id) { return !!(listed(id) || F.library(id)); },
    listed: listed,
    ids: ids,
    setUp: setUp,
    drop: drop,
    folder: folder,
    trouble: trouble,
    rulesKind: rulesKind,
    FULL: FULL
  };

  /* ── The view ── */

  var view = null;

  function chev(name) { return F.ico(name || 'i-chevron-right', 'yo-row__chev'); }

  function tile(tone, icon) { return '<span class="yo-row__ico yo-ico--' + tone + '">' + F.ico(icon) + '</span>'; }

  function row(attrs, start, name, sub, end, one) {
    return '<button type="button" class="yo-row stxf-row" ' + attrs + '>' + start + '<span class="yo-row__label">' + name +
      (sub ? '<span class="yo-row__sub' + (one ? ' yo-row__sub--one' : '') + '">' + sub + '</span>' : '') + '</span>' + end + '</button>';
  }

  function to(path) { return 'data-you-go="settings/libraries/' + path + '"'; }

  function libraryRow(id) {
    var entry = F.library(id);
    var as = entry ? { kind: entry.kind, path: null } : guess(id);
    var kind = rulesKind(as.kind);
    var rules = (entry && F.profile(entry.profile_id)) || Object.assign(F.rules.starting(kind), { kind: kind });
    var at = entry ? folder(entry) : as.path && { path: as.path, root: null };
    var wrong = trouble(id);
    var sub = wrong ? '<span class="' + (wrong.bad ? 'stxf-bad' : 'stxf-warn') + '">' + F.esc(wrong.bad || wrong.warn) + '</span>'
      : F.esc(F.bars.word(rules) + ' · ' + (at ? at.path : ''));
    var root = at && at.root;
    var free = !wrong && root && root.free_bytes !== null ? '<span class="stxf-free">' + F.effect.size(root.free_bytes) + ' free</span>' : '';
    var look = TILES[as.kind] || TILES.tv;
    return row('id="stxf-lib-' + F.esc(id) + '" ' + to('library-' + F.esc(id)), tile(look[0], look[1]),
      '<span class="stxf-name">' + F.esc(F.libraryName(id)) + '</span>', sub,
      free + (entry || as.path ? F.bars.mini(rules, F.data.qualities[kind]) : '') + chev(), !wrong);
  }

  function group(title, body, first) {
    return '<h3 class="yo-group__head' + (first ? ' stxf-h1' : '') + '">' + title + '</h3><div class="yo-group">' + body + '</div>';
  }

  function libraries() {
    var all = ids();
    var rows = all.length ? all.map(libraryRow).join('')
      : '<div class="tv-empty"><b>No libraries yet</b>Connect Plex, and its film and TV libraries show up here.' +
        '<div class="stxf-empty-act"><button type="button" class="btn btn--secondary btn--sm" data-you-go="settings/connections/plex">Connect Plex</button></div></div>';
    var guesses = all.filter(function (id) { return !saved(id) && guess(id).path; });
    var accept = '';
    if (guesses.length) {
      var what = guesses.length === 1 ? F.esc(F.libraryName(guesses[0]))
        : (guesses.length === all.length ? 'all ' : 'these ') + (COUNTS[guesses.length] || guesses.length);
      var also = besides(guesses);
      accept = '<div class="stxf-accept"><p>Worked out from Plex. Open one to change it.' +
        (also.length ? ' This also saves your unsaved changes to ' + F.esc(F.join(also)) + '.' : '') + '</p>' +
        '<button type="button" class="btn btn--primary" data-accept>Use ' + what + '</button></div>';
    }
    var away = !F.plex.plex_available && all.length
      ? '<p class="stxf-foot">Plex can’t be reached, so the names are missing. <button type="button" class="setg-retry" data-plex>Try again</button></p>' : '';
    return group('Libraries', rows, true) + accept + away;
  }

  /* While mediaman cannot find where NZBGet puts finished downloads. */
  function finished() {
    if (!F.finished.wrong()) return '';
    return '<div class="yo-group stxf-mend">' + row(to('paths'), tile('grey', 'i-download'), 'Finished downloads',
      '<span class="stxf-warn">mediaman can’t find NZBGet’s finished folder</span>', chev()) + '</div>';
  }

  /* The titles a setting keeps missing, asked for as the view is come to. */
  var turned = null;
  var turns = 0;

  function ask() {
    MM.api.get('/api/engine/turned-down').then(function (got) {
      turned = got;
      turns += 1;
      paint();
    }, function () { /* no row is better than a wrong number */ });
    F.finished.read().then(paint);
  }

  function paint() {
    if (!view || !view.body.isConnected) return;
    var out = F.head(view, 'What mediaman looks after, where the files are, and how good a copy must be.') +
      libraries() + finished() + (ids().length ? F.titles.group(view.all) : '') +
      // Last, as it arrives after the rest: nothing moves when it does.
      '<div data-not-taken="' + turns + '"></div>';
    if (out === view.html) return;
    var held = view.body.contains(document.activeElement) && document.activeElement.id;
    view.html = out;
    view.body.innerHTML = out;
    var missing = turned && F.notTaken && F.notTaken.row(turned);
    if (missing) view.body.querySelector('[data-not-taken]').appendChild(missing);
    F.titles.dress(view.body);
    if (held && document.getElementById(held)) document.getElementById(held).focus({ preventScroll: true });
  }

  /* Sets up every library Plex could be read for, and saves. */
  function accept(button) {
    var done = ids().filter(function (id) { return !saved(id) && guess(id).path; });
    button.style.minWidth = button.offsetWidth + 'px';
    button.disabled = true;
    button.innerHTML = '<span class="btn-spinner"></span>Setting up…';
    done.forEach(setUp);
    F.changed();
    F.save().then(function (stored) {
      view.html = null;
      paint();
      if (stored) window.UIFeedback.success(F.join(done.map(F.libraryName)) + (done.length > 1 ? ' are' : ' is') + ' ready');
    });
  }

  function pressed(e) {
    var button = e.target.closest('button');
    if (!button) return;
    if (button.hasAttribute('data-accept')) accept(button);
    else if (button.hasAttribute('data-plex')) {
      button.setAttribute('aria-disabled', 'true');
      button.textContent = 'Trying…';
      F.reload().then(function () { view.html = null; paint(); });
    } else if (button.hasAttribute('data-all')) {
      view.all = true;
      paint();
      var rows = view.body.querySelectorAll('[data-you-go^="settings/libraries/title-"]');
      if (rows[LISTED]) rows[LISTED].focus({ preventScroll: true });
    }
  }

  F.register('home', {
    title: function () { return 'Libraries'; },
    draw: function (v) {
      view = v;
      v.all = false;
      v.html = null;
      v.body.addEventListener('click', pressed);
      paint();
      ask();
    },
    redraw: function (v, why) {
      // A view above, or a press taken back, may have changed what is here: the new read comes as 'data'.
      if (why === 'back') F.reload();
      else if (why === 'data' || why === 'saved') ask();
      paint();
    }
  });

  F.home = { paint: paint };
})();
