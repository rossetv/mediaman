/**
 * panel/libraries/folders.js — the libraries there are and how one is set up, what a person has to
 * do about one of its folders, and what is fetched of what is new in it. mediaman picks the folder:
 * a set-up takes the one the library's files are in.
 *
 *   F.libs                the libraries Plex lists and the ones set up, and setting one up
 *   F.folders.typed(text, kind) → {root}, {path} or null
 *   F.folderNotes(id) → {el, sync}
 *   F.newBlock(id) → {content, sync}
 */
(function () {
  'use strict';

  var MM = window.MM;
  var F = MM.panel.libraries;
  var el = MM.dom.el;
  var API = '/api/engine/quality-files';
  var FOLDER = { movie: 'films', tv: 'TV', anime: 'anime' };

  function places() { return MM.panel.places; }

  function rulesKind(kind) { return kind === 'movie' ? 'movie' : 'tv'; }

  /* ── The libraries ── */

  function listed(id) {
    return F.plex.libraries.filter(function (l) { return String(l.plex_library_id) === String(id); })[0] || null;
  }

  function ids() {
    var out = F.plex.libraries.map(function (l) { return String(l.plex_library_id); });
    // Of any type, so each can be looked after; and one that is, listed or not, can be turned off.
    F.draft.libraries.map(function (l) { return String(l.plex_library_id); })
      .concat(places().list().map(function (l) { return String(l.id); }), places().lookedAfter()).forEach(function (id) {
      if (out.indexOf(id) === -1) out.push(id);
    });
    return out;
  }

  function inside(path, root) { return path === root || path.indexOf(root.replace(/\/?$/, '/')) === 0; }

  /* What the folder *text* stands for as a library of titles *kind*'s own, or null where it can't
     be one: folders don't nest, and films and shows don't share one. */
  function typed(text, kind) {
    var path = text.trim().replace(/(.)\/+$/, '$1');
    if (path.charAt(0) !== '/' || /\/\.\.(\/|$)/.test(path)) return null;
    var roots = F.data.roots.map(function (r) { return { path: r.path, kind: r.kind, id: r.id }; }).concat(
      F.draft.libraries.filter(function (l) { return l.new_folder; }).map(function (l) {
        return { path: l.new_folder, kind: l.kind, id: null };
      }));
    var same = roots.filter(function (r) { return r.path === path; })[0];
    if (same) {
      if (rulesKind(same.kind) !== kind) return null;
      return same.id === null ? { path: path } : { root: same.id };
    }
    return roots.some(function (r) { return inside(path, r.path) || inside(r.path, path); }) ? null : { path: path };
  }

  function guess(id) {
    var plex = listed(id) || {};
    var kind = plex.guess_kind || plex.suggested_kind || 'tv';
    // The folder stored for its files counts before Plex's guess, where new titles can go there.
    var own = listed(id) ? places().folderOf(id) : '';
    var as = own ? typed(own, rulesKind(kind)) : null;
    if (!as) return { kind: kind, path: plex.guess_path || null };
    var root = F.data.roots.filter(function (r) { return r.id === as.root; })[0];
    return { kind: kind, path: root ? root.path : as.path };
  }

  /* Gives the library rules in the draft where it has none; true when that changed the draft. One
     that no folder is known for is left to the server, which finds it as it is ticked. */
  function setUp(id) {
    var entry = F.library(id);
    if (entry && F.profile(entry.profile_id)) return false;
    var as = entry ? { kind: entry.kind, path: null } : guess(id);
    if (!entry && !as.path) return false;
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
    var was = F.savedLibrary(id);
    if (was) entry.profile_id = was.profile_id;
    else F.draft.libraries = F.draft.libraries.filter(function (l) { return l !== entry; });
  }

  /* Where the library's own folder is: {path, root} (root null for one not added yet). */
  function folder(entry) {
    var root = F.data.roots.filter(function (r) { return r.id === entry.root_folder_id; })[0];
    if (root) return { path: root.path, root: root };
    return entry.new_folder ? { path: entry.new_folder, root: null } : null;
  }

  /* The folders of the library that wait for a person: {root, what}, *what* being 'closed',
     'missing' or 'empty'. A missing or empty one is told only of a library with one folder: on
     several disks it may be a disk that is away, which Disk space tells. */
  function faults(id) {
    var saved = F.savedLibrary(id);
    var served = F.data.libraries.filter(function (l) { return String(l.plex_library_id) === String(id); })[0] || {};
    return F.data.roots.filter(function (r) {
      return String(r.plex_library_id) === String(id) || (r.libraries || []).indexOf(String(id)) !== -1;
    }).map(function (r) {
      if (r.unmarked) return { root: r, what: 'closed' };
      if (!r.away || r.exists === null || served.shared || !saved || saved.root_folder_id !== r.id) return null;
      return { root: r, what: r.exists ? 'empty' : 'missing' };
    }).filter(Boolean);
  }

  function folderName(id) {
    var entry = F.library(id);
    return FOLDER[(entry && entry.kind) || 'tv'] + ' folder';
  }

  function titleOf(id, fault) {
    if (fault.what === 'closed') return 'mediaman can’t write to its ' + folderName(id);
    return 'Its ' + folderName(id) + (fault.what === 'empty' ? ' is empty' : ' can’t be found');
  }

  /* What is wrong with a library, or ''. */
  function trouble(id) {
    var entry = F.library(id);
    var plex = listed(id);
    // One of a type mediaman fetches nothing for has no rules or folder of its own to fault.
    if (!entry && !plex) return F.plex.plex_available && !places().lib(id) ? 'Plex no longer has this library' : '';
    if (!entry) return guess(id).path ? '' : 'Not set up, so nothing is downloaded';
    if (F.plex.plex_available && plex && plex.title === null) return 'Plex no longer has this library';
    if (!folder(entry)) return 'Not set up, so nothing is downloaded';
    var fault = faults(id)[0];
    if (!fault) return '';
    return titleOf(id, fault);
  }

  F.libs = {
    has: function (id) { return !!(listed(id) || F.library(id) || places().lib(id)) || places().selected(id); },
    listed: listed,
    ids: ids,
    guess: guess,
    setUp: setUp,
    drop: drop,
    folder: folder,
    trouble: trouble,
    rulesKind: rulesKind
  };
  F.folders = { typed: typed };

  /* ── What a person has to do about a folder ── */

  function tryAgain(root) {
    var failed = null;
    return MM.api.post('/api/engine/roots/' + root.id + '/connected').catch(function (err) {
      failed = err;
    }).then(F.load).then(function () {
      if (failed) MM.parts.say(MM.api.messageOf(failed, 'mediaman didn’t answer. Try again.'), { error: true });
      else {
        // A folder that was moved has another path by now.
        var now = F.data.roots.filter(function (r) { return r.id === root.id; })[0] || root;
        MM.parts.say('mediaman uses ' + now.path + ' now.');
      }
    });
  }

  /* Names the folder a library is saved with once more, in a save of its own: the server takes that
     as the word that it is right as it is. */
  function useAsItIs(id, root) {
    var body = { profiles: [], libraries: [{ plex_library_id: F.savedLibrary(id).plex_library_id, root_folder_id: root.id }] };
    return MM.save.through({
      send: function () { return MM.api.post(API, body); },
      undo: false,
      said: 'mediaman uses ' + root.path + ' as it is.'
    }).then(F.load);
  }

  function folderNotes(id) {
    var box = el('div', 'lb-alerts');
    var told = null;

    function note(fault) {
      var root = fault.root;
      var title = titleOf(id, fault);
      if (fault.what === 'missing') {
        return MM.parts.note({
          title: title,
          text: root.path + '. If its disk isn’t connected, wait: nothing is lost, and it goes on by itself. If you moved or renamed the folder, choose the new one in Plex, then look again.',
          action: { label: 'Look again', changes: true, onPress: function () { tryAgain(root); } }
        });
      }
      if (fault.what === 'empty') {
        return MM.parts.note({
          title: title,
          text: 'If its disk isn’t connected, wait: it goes on by itself. If you moved its files, choose the new folder in Plex. If you emptied it yourself, use it as it is.',
          action: { label: 'Use it as it is', changes: true, onPress: function () { useAsItIs(id, root); } }
        });
      }
      return MM.parts.note({
        title: title,
        text: 'Check the permissions of ' + root.path + ', then try again.',
        action: { label: 'Try again', changes: true, onPress: function () { tryAgain(root); } }
      });
    }

    function sync() {
      var found = faults(id);
      var signature = JSON.stringify([folderName(id), found.map(function (f) { return [f.root.id, f.root.path, f.what]; })]);
      if (signature === told) return;
      told = signature;
      box.replaceChildren.apply(box, found.map(note));
    }

    return { el: box, sync: sync };
  }

  F.folderNotes = folderNotes;

  /* ── What is new in a library ── */

  function row(label, sub, control) {
    return el('div', 'setg-row', [
      el('div', null, [el('div', 'setg-row-lbl', label), sub ? el('div', 'setg-row-sub', sub) : null]),
      el('div', null, control || null)
    ]);
  }

  function follows(entry) {
    return entry.monitor_new || (F.data.follow_new ? (entry.kind !== 'movie' ? 'future' : 'none') : 'all');
  }

  function newBlock(id) {
    var shows = F.library(id).kind !== 'movie';
    var requests = row('New requests', '', null);
    var seg = null;
    var get;
    var kindChoice = null;
    if (shows) {
      get = MM.controls.choice({
        label: 'Episodes to get',
        options: [['all', 'Every one'], ['future', 'Only new ones'], ['none', 'None']],
        onChange: function (value) {
          F.library(id).monitor_new = value;
          F.changed();
        }
      });
      kindChoice = MM.controls.choice({
        label: 'Kind',
        options: [['tv', 'TV'], ['anime', 'Anime']],
        onChange: function (kind) {
          var entry = F.library(id);
          var was = F.savedLibrary(id);
          entry.kind = kind;
          entry.series_type_default = was && was.kind === kind ? was.series_type_default : kind === 'anime' ? 'anime' : 'standard';
          F.changed('It is ' + (kind === 'anime' ? 'anime' : 'TV') + ' now.');
        }
      });
      seg = kindChoice.el;
    } else {
      get = MM.controls.toggle({
        label: 'Get films when they are added',
        onChange: function (on) {
          F.library(id).monitor_new = on ? 'all' : 'none';
          F.changed();
        }
      });
    }

    var stay = el('p', 'gl-note', 'Shows you already have keep how they count.');
    var content = [
      el('h3', 'yo-group__head', shows ? 'New episodes' : 'New films'),
      el('div', 'gl-group', [
        requests,
        shows ? row('Episodes to get', 'From Plex. What people ask for is always fetched.', get.el)
          : row('Get films when they are added', 'From Plex. What people ask for is always fetched.', get.el),
        seg ? row('Kind', 'Changes how episodes count.', seg) : null
      ].filter(Boolean)),
      stay
    ];

    function sync() {
      var entry = F.library(id);
      var saved = F.savedLibrary(id);
      var taker = F.data.libraries.filter(function (l) { return l.kind === entry.kind && l.takes_requests; })[0];
      var twins = F.draft.libraries.filter(function (l) { return l.kind === entry.kind; }).length > 1;
      requests.hidden = !(twins && saved && saved.kind === entry.kind && taker);
      if (!requests.hidden) {
        MM.dom.q('.setg-row-sub', requests) || MM.dom.q('.setg-row-lbl', requests).parentNode.appendChild(el('div', 'setg-row-sub'));
        MM.dom.q('.setg-row-sub', requests).textContent = String(taker.plex_library_id) === id ? 'Come to this library.'
          : 'Go to ' + F.libraryName(taker.plex_library_id) + '.';
      }
      if (shows) {
        get.set(follows(entry));
        kindChoice.set(entry.kind);
      } else {
        get.set(follows(entry) !== 'none');
      }
      stay.hidden = !(shows && saved && F.data.stock.some(function (r) { return String(r.library) === id && r.files; }));
    }

    return { content: content, sync: sync };
  }

  F.newBlock = newBlock;
})();
