/**
 * panel/libraries/folders.js — the libraries there are and the folder each puts new titles in: the
 * folders to choose from, a path typed by hand that waits for Save, and what is wrong with the one
 * in use. A typed folder is looked for before it is taken; the save adds it.
 *
 *   F.libs                the libraries Plex lists and the ones set up, and setting one up
 *   F.folders.typed(text, kind) → {root}, {path} or {error}
 *   F.folderBlock(id) → {alerts, content, sync}
 */
(function () {
  'use strict';

  var MM = window.MM;
  var F = MM.panel.libraries;
  var el = MM.dom.el;
  var OFFERED = 5;
  var FULL = 100 * 1024 * 1024; // what the engine leaves free on a disk
  var API = '/api/engine/quality-files';

  /* Folders the server has forgotten, until a read no longer has them. */
  var forgotten = {};

  function places() { return MM.panel.places; }

  function size(bytes) { return MM.panel.disks.size(bytes); }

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

  function kept() { return F.data.roots.filter(function (r) { return !forgotten[r.id]; }); }

  function inside(path, root) { return path === root || path.indexOf(root.replace(/\/?$/, '/')) === 0; }

  /* What a path typed for a library of titles *kind* stands for. */
  function typed(text, kind) {
    var path = text.trim().replace(/(.)\/+$/, '$1');
    if (path.charAt(0) !== '/') return { error: 'Type the whole path, starting with a slash.' };
    if (/\/\.\.(\/|$)/.test(path)) return { error: 'Type the path without “..” in it.' };
    var roots = kept().map(function (r) { return { path: r.path, kind: r.kind, id: r.id }; }).concat(
      F.draft.libraries.filter(function (l) { return l.new_folder; }).map(function (l) {
        return { path: l.new_folder, kind: l.kind, id: null };
      }));
    var same = roots.filter(function (r) { return r.path === path; })[0];
    if (same) {
      if (rulesKind(same.kind) !== kind) return { error: path + ' already holds ' + (same.kind === 'movie' ? 'films' : 'shows') + '.' };
      return same.id === null ? { path: path } : { root: same.id };
    }
    var around = roots.filter(function (r) { return inside(path, r.path); })[0];
    if (around) return { error: 'That is inside ' + around.path + '. A folder can’t sit in another one.' };
    var within = roots.filter(function (r) { return inside(r.path, path); })[0];
    if (within) return { error: within.path + ' is inside it. A folder can’t sit in another one.' };
    return { path: path };
  }

  function guess(id) {
    var plex = listed(id) || {};
    var kind = plex.guess_kind || plex.suggested_kind || 'tv';
    // The folder stored for its files counts before Plex's guess, where new titles can go there.
    var own = listed(id) ? places().folderOf(id) : '';
    var as = own ? typed(own, rulesKind(kind)) : { error: true };
    if (as.error) return { kind: kind, path: plex.guess_path || null };
    var root = F.data.roots.filter(function (r) { return r.id === as.root; })[0];
    return { kind: kind, path: root ? root.path : as.path };
  }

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
    var was = F.savedLibrary(id);
    if (was) entry.profile_id = was.profile_id;
    else F.draft.libraries = F.draft.libraries.filter(function (l) { return l !== entry; });
  }

  /* Where the library's titles go: {path, root} (root null for a folder not added yet). */
  function folder(entry) {
    var root = F.data.roots.filter(function (r) { return r.id === entry.root_folder_id; })[0];
    if (root) return { path: root.path, root: root };
    return entry.new_folder ? { path: entry.new_folder, root: null } : null;
  }

  /* What is wrong with a library, or ''. */
  function trouble(id) {
    var entry = F.library(id);
    var plex = listed(id);
    // One of a type mediaman fetches nothing for has no rules or folder of its own to fault.
    if (!entry && !plex) return F.plex.plex_available && !places().lib(id) ? 'Plex no longer has this library' : '';
    if (!entry) return guess(id).path ? '' : 'Not set up, so nothing is downloaded';
    if (F.plex.plex_available && plex && plex.title === null) return 'Plex no longer has this library';
    var at = folder(entry);
    if (!at) return 'No folder, so nothing can be added';
    var root = at.root;
    if (!root) return '';
    if (root.exists === false) return root.path + ' can’t be found';
    if (root.unmarked) return 'mediaman can’t write to ' + root.path + '. Check its permissions.';
    if (root.away) return root.path + ' isn’t connected';
    if (root.free_bytes !== null && root.free_bytes < FULL) return 'The disk is full';
    return root.deletable && root.deletable !== 'yes' ? 'Old copies can’t be deleted' : '';
  }

  /* Whether new titles go where the library's files are. */
  function matches(id) {
    var entry = F.library(id);
    var at = entry && folder(entry);
    var path = places().folderOf(id);
    return !!(path && at) && places().norm(at.path) === places().norm(path);
  }

  /* Puts the folder for new titles where the files are; the reason where it cannot. */
  function follow(id) {
    var entry = F.library(id);
    var path = places().folderOf(id);
    if (!entry) return '';
    if (!path) return 'Fill in where its files are first.';
    var was = F.savedLibrary(id) || entry;
    var had = { root_folder_id: entry.root_folder_id, new_folder: entry.new_folder };
    // As saved first, so that the folder it follows now is not in the way of the next.
    entry.root_folder_id = was.root_folder_id || null;
    entry.new_folder = was.new_folder || null;
    var got = typed(path, rulesKind(entry.kind));
    if (got.error) {
      Object.assign(entry, had);
      return got.error;
    }
    entry.root_folder_id = got.root === undefined ? null : got.root;
    entry.new_folder = got.root === undefined ? got.path : null;
    F.changed('New ones go to ' + path + '.');
    return '';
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
    matches: matches,
    follow: follow,
    rulesKind: rulesKind,
    FULL: FULL
  };
  F.folders = { typed: typed };

  F.checks.push(function (draft) {
    var lost = draft.libraries.filter(function (l) {
      var was = F.savedLibrary(l.plex_library_id);
      return !l.root_folder_id && !l.new_folder && (!was || !!was.root_folder_id);
    })[0];
    return lost ? 'Choose a folder for ' + F.libraryName(lost.plex_library_id) + ' first.' : null;
  });

  /* ── What is wrong with the folder in use ── */

  function wrong(root, saved) {
    if (!root) return null;
    if (root.exists === false) {
      return { title: 'This folder can’t be found', text: root.path + '. Finished downloads wait until its disk is back. Nothing is lost.', check: true };
    }
    if (root.exists === null) return { title: 'This folder’s disk didn’t answer', text: 'mediaman can’t tell how ' + root.path + ' is.', check: true };
    if (root.unmarked) {
      return { title: 'mediaman can’t write to this folder', text: 'Check the permissions of ' + root.path + ', then try again.' +
        (saved ? ' If it can be written now and you emptied it yourself, choose it again.' : ''), retry: true, choose: saved };
    }
    if (root.away) {
      return { title: 'This folder isn’t connected', text: root.path + '. Downloads for it wait until its disk is back. Nothing is lost. If you emptied it yourself, choose it again.',
        check: true, choose: saved };
    }
    var full = root.free_bytes !== null && root.free_bytes < FULL;
    var why = {
      no: 'mediaman may not delete in ' + root.path + ', so better copies can’t replace what you have. To allow it, add the folder to MEDIAMAN_DELETE_ROOTS where mediaman is set up on your server.',
      other_disk: root.path + ' is on a different disk from the allowed one, so better copies can’t replace what you have. Add that disk’s own folder to MEDIAMAN_DELETE_ROOTS.',
      unusable: 'A folder in MEDIAMAN_DELETE_ROOTS can’t be used, so better copies can’t replace what you have. Each must be a full path to a real folder, not a link or a system folder.'
    }[root.deletable];
    if (why) return { title: full ? 'The disk is full, and old copies can’t be deleted' : 'Old copies can’t be deleted', text: why };
    return full ? { title: 'The disk is full', text: 'Downloads wait until there is room.' } : null;
  }

  function said(read, path, exists) {
    if (!read) MM.parts.say('mediaman didn’t answer. Try again.', { error: true });
    else if (exists) MM.parts.say(path + ' is back');
    else MM.parts.say(exists === null ? 'The disk of ' + path + ' still didn’t answer' : path + ' still can’t be found', { error: true });
  }

  function checkAgain(id) {
    var before = F.data;
    return F.load().then(function () {
      var entry = F.library(id);
      var at = entry && folder(entry);
      if (at && at.root && F.data !== before && at.root.exists && at.root.away) MM.parts.say(at.path + ' still isn’t connected', { error: true });
      else if (at && at.root) said(F.data !== before, at.path, at.root.exists);
    });
  }

  function tryAgain(id, root) {
    var failed = null;
    return MM.api.post('/api/engine/roots/' + root.id + '/connected').catch(function (err) {
      failed = err;
    }).then(F.load).then(function () {
      if (failed) MM.parts.say(MM.api.messageOf(failed, 'mediaman didn’t answer. Try again.'), { error: true });
      else MM.parts.say('mediaman uses ' + root.path + ' now.');
    });
  }

  /* Names the folder a library is saved with once more, in a save of its own: the server takes that
     as the word that it is right as it is. */
  function chooseAgain(id, root) {
    var body = { profiles: [], libraries: [{ plex_library_id: F.savedLibrary(id).plex_library_id, root_folder_id: root.id }] };
    return MM.save.through({
      send: function () { return MM.api.post(API, body); },
      undo: false,
      said: 'mediaman uses ' + root.path + ' again.'
    }).then(F.load);
  }

  /* ── The folders to choose from ── */

  function addBack(root) {
    MM.reauth.run(function () {
      return MM.api.post('/api/engine/roots', { kind: root.kind, path: root.path });
    }, { what: 'add this folder back' }).then(F.load, function (err) {
      MM.parts.say(MM.api.messageOf(err, 'The folder couldn’t be added back.'), { error: true });
    });
  }

  function forget(rootId, redraw) {
    var root = F.data.roots.filter(function (r) { return r.id === rootId; })[0];
    function gone() {
      forgotten[rootId] = true;
      redraw();
      F.load().then(function () { delete forgotten[rootId]; });
    }
    return MM.reauth.run(function () {
      return MM.api['delete']('/api/engine/roots/' + rootId);
    }, { what: 'forget this folder' }).then(function () {
      gone();
      // Adding takes a folder as it is now, so only a sound one is offered back.
      var sound = root.exists === true && !root.away && !root.unmarked;
      MM.parts.say(root.path + ' forgotten. Its files are still there.', { undo: sound ? function () { addBack(root); } : null });
    }, function (err) {
      // Forgotten by someone else meanwhile.
      if (err && err.status === 404) { gone(); return; }
      if (err && err.error === 'reauth_cancelled') return;
      MM.parts.say(MM.api.messageOf(err, 'The folder couldn’t be forgotten.'), { error: true });
    });
  }

  /* The folders there are for this library: {path, sub, forget}. */
  function choices(id, kind) {
    function using(rootId, path) {
      return F.draft.libraries.filter(function (l) {
        if (String(l.plex_library_id) === id) return false;
        return rootId !== null ? l.root_folder_id === rootId : l.new_folder === path;
      }).map(function (l) { return F.libraryName(l.plex_library_id); });
    }
    var out = kept().filter(function (r) { return rulesKind(r.kind) === kind; }).map(function (r) {
      var others = using(r.id, null);
      var room = r.exists === false ? 'Can’t be found' : r.away ? 'Not connected' : r.free_bytes === null ? '' : r.free_bytes >= FULL ? size(r.free_bytes) + ' free' : 'Full';
      var unused = !r.libraries.length && !r.titles && !others.length && F.library(id).root_folder_id !== r.id;
      return { path: r.path, sub: [room, others.length ? 'used by ' + F.join(others) : ''].filter(Boolean).join(', '), forget: unused ? r.id : null };
    });
    var taken = out.map(function (o) { return o.path; });
    F.draft.libraries.forEach(function (l) {
      if (!l.new_folder || rulesKind(l.kind) !== kind || taken.indexOf(l.new_folder) !== -1) return;
      var others = using(null, l.new_folder);
      taken.push(l.new_folder);
      out.push({ path: l.new_folder, sub: 'Not added yet' + (others.length ? ', used by ' + F.join(others) : '') });
    });
    F.data.found.filter(function (path) {
      return taken.indexOf(path) === -1 && !kept().some(function (r) { return r.path === path; });
    }).slice(0, OFFERED).forEach(function (path) { out.push({ path: path, sub: 'Not used yet' }); });
    return out;
  }

  /* ── The rows of a library's page ── */

  function row(label, sub, control) {
    return el('div', 'setg-row', [
      el('div', null, [el('div', 'setg-row-lbl', label), sub ? el('div', 'setg-row-sub', sub) : null]),
      el('div', null, control || null)
    ]);
  }

  function follows(entry, shows) {
    return entry.monitor_new || (F.data.follow_new ? (shows ? 'future' : 'none') : 'all');
  }

  function folderBlock(id) {
    var shows = F.library(id).kind !== 'movie';
    var off = false; // turned off here, where the two folders are one all the same
    var why = '';
    var alerts = el('div', 'lb-alerts');
    var toldAlerts = null;

    var same = MM.controls.toggle({
      label: 'Put new ones in the same folder',
      onChange: function (on) {
        off = !on;
        why = on ? follow(id) : '';
        if (why) off = true;
        sync();
      }
    });
    var field = MM.controls.field({ label: 'Folder for new ones', placeholder: '/media/new-ones', onSave: add });
    field.el.classList.add('lb-folder');
    var input = MM.dom.q('input', field.el);
    var error = el('p', 'gl-note gl-amber', null, { role: 'alert' });
    var list = el('div', 'lb-choices');
    var newRow = row('Folder for new ones', 'As mediaman sees it.', field.el);
    var looking = false;
    var shown = ''; // the folder the field was last given

    function refuse(message) {
      why = message;
      sync();
      input.focus({ preventScroll: true });
    }

    function choose(choice, path) {
      var entry = F.library(id);
      entry.root_folder_id = choice.root === undefined ? null : choice.root;
      entry.new_folder = choice.root === undefined ? choice.path : null;
      why = '';
      F.changed('New ones go to ' + path + '.');
    }

    /* The server looks for a folder that is new to the page, so a wrong one is said here. */
    function add(text) {
      if (looking) return;
      var read = typed(text, rulesKind(F.library(id).kind));
      if (read.error) return refuse(read.error);
      if (read.root !== undefined) return choose(read, text.trim());
      looking = true;
      var done = MM.parts.wait(MM.dom.q('button', field.el), 'Looking…');
      MM.api.get('/api/engine/folder?path=' + encodeURIComponent(read.path)).then(function (got) {
        done();
        looking = false;
        if (got.found) choose(read, read.path);
        else {
          refuse(got.found === null ? 'That disk didn’t answer, so mediaman can’t look for the folder. Try again.'
            : 'mediaman can’t find that folder. Check the path, and that it is there on the server.');
        }
      }, function () {
        done();
        looking = false;
        refuse('mediaman didn’t answer. Try again.');
      });
    }

    var drawnList = null;
    function paintList() {
      var found = choices(id, rulesKind(F.library(id).kind));
      var at = folder(F.library(id));
      var chosen = at && at.path;
      var signature = JSON.stringify([found, chosen]);
      if (signature === drawnList) return;
      drawnList = signature;
      list.replaceChildren.apply(list, found.map(function (c) {
        var use = el('button', 'gl-row', el('span', 'gl-row__t', [c.path, c.sub ? el('small', null, c.sub) : null]), { type: 'button', 'data-path': c.path, 'aria-current': c.path === chosen ? 'true' : null });
        if (c.path === chosen) use.appendChild(MM.dom.icon('i-check'));
        use.addEventListener('click', function () {
          input.value = c.path;
          input.dispatchEvent(new Event('input', { bubbles: true }));
          MM.dom.q('button', field.el).focus({ preventScroll: true });
        });
        var bin = null;
        if (c.forget) {
          bin = el('button', 'gl-link', 'Forget', { type: 'button', 'aria-label': 'Forget ' + c.path, 'data-changes': '' });
          bin.addEventListener('click', function () {
            forget(c.forget, function () { drawnList = null; paintList(); });
          });
        }
        return el('div', 'lb-choice', [use, bin]);
      }));
    }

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

    var stay = el('p', 'gl-note');
    var rows = [
      row('Put new ones in the same folder', 'Off, choose another folder for new ones. What you have stays where it is.', same.el),
      newRow, list, requests,
      shows ? row('Episodes to get', 'From Plex. What people ask for is always fetched.', get.el)
        : row('Get films when they are added', 'From Plex. What people ask for is always fetched.', get.el),
      seg ? row('Kind', 'Changes how episodes count.', seg) : null
    ].filter(Boolean);
    var content = [
      el('h3', 'yo-group__head', shows ? 'New episodes' : 'New films'),
      el('div', 'gl-group', rows),
      error,
      stay
    ];

    function paintAlerts(root, saved) {
      var note = wrong(root, saved);
      var signature = JSON.stringify(note && [note, root.id]);
      if (signature === toldAlerts) return;
      toldAlerts = signature;
      alerts.textContent = '';
      if (!note) return;
      var action = note.retry ? { label: 'Try again', changes: true, onPress: function () { tryAgain(id, root); } }
        : note.check ? { label: 'Check again', onPress: function () { checkAgain(id); } } : null;
      var node = MM.parts.note({ title: note.title, text: note.text, action: action });
      if (note.choose) {
        var again = el('button', 'gl-link', 'Choose it again', { type: 'button', 'data-changes': '' });
        again.addEventListener('click', function () { chooseAgain(id, root); });
        node.appendChild(again);
      }
      alerts.appendChild(node);
    }

    function sync() {
      var entry = F.library(id);
      var at = folder(entry);
      var isSame = !off && matches(id);
      if (isSame) why = '';
      same.set(isSame);
      newRow.hidden = list.hidden = isSame;
      var path = (at && at.path) || '';
      // What is typed and not saved stays.
      if (input.value === shown || input.value.trim() === path) {
        shown = path;
        field.set(path);
      }
      error.textContent = why;
      error.hidden = !why;
      paintList();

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
        get.set(follows(entry, true));
        kindChoice.set(entry.kind);
      } else {
        get.set(follows(entry, false) !== 'none');
      }
      var has = saved && F.data.stock.some(function (r) { return String(r.library) === id && r.files; });
      stay.textContent = !has ? '' : shows ? 'Shows you already have stay where they are, and keep how they count.' : 'Films you already have stay where they are.';
      stay.hidden = !stay.textContent;
      var shared = !!(saved && at && at.root && saved.root_folder_id === at.root.id);
      paintAlerts(at && at.root, shared);
    }

    return { alerts: alerts, content: content, sync: sync };
  }

  F.folderBlock = folderBlock;
})();
