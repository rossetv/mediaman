/**
 * settings/files/home.js — the first view of Quality & Files: a card for each library and what
 * it takes, the rules for single titles and the doors to the other views.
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
  var LISTED = 5;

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
    if (root.asks) {
      var named = 'the ' + ({ movie: 'films', anime: 'anime' }[entry.kind] || 'TV') + ' folder';
      return { warn: root.unmarked ? 'mediaman can’t write to ' + named + '. Check its permissions.'
        : 'T' + named.slice(1) + ' is empty. Say whether its disk is connected.' };
    }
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

  function to(path) { return 'data-you-go="settings/files/' + path + '"'; }

  function libraryRow(id) {
    var entry = F.library(id);
    var as = entry ? { kind: entry.kind, path: null } : guess(id);
    var kind = rulesKind(as.kind);
    var rules = (entry && F.profile(entry.profile_id)) || Object.assign(F.rules.starting(kind), { kind: kind });
    var at = entry ? folder(entry) : as.path && { path: as.path, root: null };
    var wrong = trouble(id);
    var sub = wrong ? '<span class="' + (wrong.bad ? 'stxf-bad' : 'stxf-warn') + '">' + F.esc(wrong.bad || wrong.warn) + '</span>'
      : F.esc(F.bars.word(rules, F.data.qualities[kind]) + ' · ' + (at ? at.path : ''));
    var root = at && at.root;
    var free = !wrong && root && root.free_bytes !== null ? '<span class="stxf-free">' + F.effect.size(root.free_bytes) + ' free</span>' : '';
    var look = TILES[as.kind] || TILES.tv;
    return row('id="stxf-lib-' + F.esc(id) + '" ' + to('library-' + F.esc(id)), tile(look[0], look[1]),
      '<span class="stxf-name">' + F.esc(F.libraryName(id)) + '</span>', sub,
      free + (entry || as.path ? F.bars.mini(rules, F.data.qualities[kind]) : '') + chev(), !wrong);
  }

  function rulesRow(rules) {
    var used = F.rules.users(rules.id).map(F.libraryName);
    if (rules.titles.length) used.push(F.plural(rules.titles.length, 'title'));
    var list = F.data.qualities[rules.kind];
    var door = /^new-/.test(String(rules.id))
      ? 'data-open-new="' + F.esc(rules.id) + '" data-you-from="settings/files/new"' : to('rules-' + F.esc(rules.id));
    return row(door, tile('grey', rules.kind === 'movie' ? 'i-film' : 'i-tv'),
      '<span class="stxf-name">' + F.esc(F.rules.label(rules)) + '</span>',
      F.esc(F.bars.word(rules, list) + ' · ' + (used.length ? F.join(used) : 'Not used yet')),
      F.bars.mini(rules, list) + chev(), true);
  }

  function group(title, body, first) {
    return '<h3 class="yo-group__head' + (first ? ' stxf-h1' : '') + '">' + title + '</h3><div class="yo-group">' + body + '</div>';
  }

  /* *asks*: it waits for the person, and is marked so; what is being done by itself is not. */
  function askRow(title, sub, asks, attrs) {
    return row(attrs, asks ? '<span class="yo-row__ico stxf-ico--ask">' + F.ico('i-circle-exclamation') + '</span>' : tile('grey', 'i-rotate-right'),
      '<span class="stxf-name">' + title + '</span>', '<span class="stxf-name">' + sub + '</span>', chev());
  }

  function doubtsRow() {
    var doubts = F.data.doubts;
    var out = '';
    // Both rows open one view: the way back from it is to the one that did.
    var from = doubts.episodes && (view.from !== 'titles' || !doubts.other_files) ? 'episodes' : 'titles';
    function opens(at) { return 'data-doubts="' + at + '"' + (at === from ? ' data-you-from="settings/files/doubts"' : ''); }
    if (doubts.episodes) {
      var shows = doubts.shows;
      var names = doubts.show_count > shows.length || doubts.show_count > 3
        ? shows.slice(0, 2).join(', ') + ' and ' + (doubts.show_count - 2) + ' others' : F.join(shows);
      out += askRow(F.plural(doubts.episodes, 'episode') + ' to check', F.esc(names), true, opens('episodes'));
    }
    if (doubts.other_files) {
      var asks = doubts.files_to_check;
      out += askRow(asks ? F.plural(asks, 'title') + ' to check' : F.plural(doubts.other_files, 'title') + ' being put right', asks ? 'Files that may be another title’s' : 'Files of another title', asks, opens('titles'));
    }
    return out ? '<div class="yo-group stxf-top">' + out + '</div>' : '';
  }

  function libraries(first) {
    var all = ids();
    var rows = all.length ? all.map(libraryRow).join('')
      : '<div class="tv-empty"><b>No libraries yet</b>Connect Plex, and its film and TV libraries show up here.' +
        '<div class="stxf-empty-act"><button type="button" class="btn btn--secondary btn--sm" data-you-go="settings/integrations/plex">Connect Plex</button></div></div>';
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
    return group('Libraries', rows, first) + accept + away;
  }

  function singles() {
    var named = F.draft.profiles.filter(F.rules.named);
    var show = view.all || named.length <= LISTED ? named : named.slice(0, LISTED - 1);
    var rows = show.map(rulesRow).join('') +
      (show.length < named.length ? '<button type="button" class="yo-row stxf-link" data-all><span class="yo-row__label">Show all ' + named.length + '</span></button>' : '') +
      '<button type="button" class="yo-row stxf-link stxf-link--ico" ' + to('new') + '><span class="stxf-plus">' + F.ico('i-plus') +
      '</span><span class="yo-row__label">New rules</span></button>';
    return group('Rules for single titles', rows) + '<p class="stxf-foot">' + (named.length
      ? 'Pick one on a title’s own page.' : 'For a title that needs something different, such as a small copy of a long show.') + '</p>';
  }

  function tree(icon, top, middle, file) {
    return '<div class="stxf-tree"><span>' + F.ico(icon) + top + '</span>' + (middle ? '<span>' + middle + '</span>' : '') + '<span>' + file + '</span></div>';
  }

  function files() {
    var data = F.data;
    var lost = data.mappings.filter(function (m) { return m.exists === false; })[0];
    var found = lost ? '<span class="stxf-bad">' + F.esc(lost.local_prefix) + ' can’t be found</span>'
      : F.esc(data.mappings.length ? 'Found in ' + data.mappings[0].local_prefix : 'Found where the download client puts them');
    var rows = (data.turned_down ? row(to('turned'), tile('grey', 'i-link-slash'), 'Turned down lately', 'Copies mediaman didn’t take, and why', chev()) : '') +
      // Only a path is cut short: the other two are sentences, read whole.
      row(to('paths'), tile('grey', 'i-download'), 'Finished downloads', found, chev(), !lost && data.mappings.length > 0) +
      '<button type="button" class="yo-row stxf-row" aria-expanded="' + view.names + '" data-names>' + tile('grey', 'i-pencil') +
      '<span class="yo-row__label">How files are named</span>' + chev('i-chevron-down') + '</button>' +
      F.foldHtml('<div class="stxf-names">' + tree('i-tv', 'Harbour Lights', 'Season 2', 'Harbour Lights - S02E05 - The Ferry WEBDL-1080p.mkv') +
        tree('i-film', 'The Glass Orchard (2019)', '', 'The Glass Orchard 2019.mkv') +
        '<p>Specials go in a folder called Specials. A title that already has a folder keeps it.</p></div>', view.names, 'data-namesf');
    return group('Files', rows);
  }

  function paint() {
    if (!view || !view.body.isConnected) return;
    var top = doubtsRow();
    var out = F.head(view, F.data.trial ? 'On trial: you can change the rules, and nothing is downloaded yet.'
      : 'How good a copy must be, and where it goes.') +
      top + libraries(!top) + (ids().length ? singles() + files() : '');
    if (out === view.html) return;
    var held = view.body.contains(document.activeElement) && document.activeElement.id;
    view.html = out;
    view.body.innerHTML = out;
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
      var rows = view.body.querySelectorAll('[data-you-go^="settings/files/rules-"], [data-open-new]');
      if (rows[LISTED - 1]) rows[LISTED - 1].focus({ preventScroll: true });
    } else if (button.hasAttribute('data-names')) {
      view.names = !view.names;
      button.setAttribute('aria-expanded', String(view.names));
      F.fold(view.body.querySelector('[data-namesf]'), view.names);
      view.html = null;
    } else if (button.hasAttribute('data-doubts')) {
      view.from = button.getAttribute('data-doubts');
      paint();
      F.open('settings/files/doubts', { titles: view.from === 'titles' });
    } else if (button.hasAttribute('data-open-new')) F.open('settings/files/new', { pid: button.getAttribute('data-open-new') });
  }

  F.register('home', {
    title: function () { return 'Quality & Files'; },
    draw: function (v) {
      view = v;
      v.all = false;
      v.names = false;
      v.from = '';
      v.html = null;
      v.body.addEventListener('click', pressed);
      paint();
    },
    redraw: paint
  });

  F.home = { paint: paint };
})();
