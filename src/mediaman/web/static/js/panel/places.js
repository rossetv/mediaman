/* MM.panel.places: whether a library is looked after and which folder it is in. Saved through
   MM.save, which asks first where titles would go.

   load({fresh}) -> Promise<{libraries, error, message}>   Plex's libraries and the saved settings;
                    error: '' | 'plex_not_configured' | 'fetch_failed', message: what to say
                    where there is no library to show
   list()           Plex's libraries, and {id, title, gone: true} for a ticked one Plex no longer has
   lib(id), title(id), selected(id), lookedAfter(), folderOf(id)
   look(id, on, {control, said}) -> Promise<{saved}>
   setFolder(id, path, {control, said}) -> Promise<{saved}>   '' clears it
   check(id, path) -> Promise<{note: {text, bad}, warning, deletes, reading}>   of a folder
   block(id) -> {el, sync}   one library's switch and folder; more goes under its [data-slot]
   norm(path)

   `mm:places` on document says that the libraries have been read.

   Needs core/api.js, core/dom.js, panel/save.js, panel/parts.js, panel/controls.js and
   panel/disks.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;

  // The most folders the disk-usage check judges for deletion in one call.
  var MAX_FILES = 16;
  var SAID = {
    none: 'No libraries found. Check the Plex URL and token.',
    plex_not_configured: 'Save the Plex URL and token to see the libraries.',
    fetch_failed: 'Couldn’t load the Plex libraries. Check the Plex URL and token.',
  };

  var saved = {}; // the settings as last read
  var libraries = [];
  var listed = false; // whether Plex has given its list
  var loading = 0;
  var ticks = {}; // by id: {on}, of a change not answered yet
  var paths = {}; // by id: {path}, likewise
  var blocks = [];
  var chain = Promise.resolve(); // the changes go one after another

  MM.save.keys('places', ['plex_libraries', 'disk_thresholds']);

  function read() {
    return MM.save.values().then(function (values) { saved = values; });
  }

  function savedPath(id) {
    var entry = (saved.disk_thresholds || {})[id];
    return String((entry && entry.path) || '').trim();
  }

  function folderOf(id) { return paths[id] ? paths[id].path : savedPath(id); }

  // The saved libraries with *changes*, as ticks, made.
  function libraryIds(changes) {
    var ids = (saved.plex_libraries || []).map(String);
    Object.keys(changes).forEach(function (id) {
      var at = ids.indexOf(id);
      if (changes[id].on && at === -1) ids.push(id);
      else if (!changes[id].on && at !== -1) ids.splice(at, 1);
    });
    return ids;
  }

  function only(id, entry) {
    var out = {};
    out[id] = entry;
    return out;
  }

  function lookedAfter() { return libraryIds(ticks); }

  function selected(id) { return lookedAfter().indexOf(String(id)) !== -1; }

  function lib(id) {
    return libraries.filter(function (l) { return String(l.id) === String(id); })[0] || null;
  }

  function title(id) {
    var found = lib(id);
    return found ? found.title : 'library ' + id;
  }

  function list() {
    if (!libraries.length) return [];
    var gone = lookedAfter().filter(function (id) { return !lib(id); })
      .map(function (id) { return { id: id, title: 'No longer in Plex', gone: true }; });
    return libraries.concat(gone);
  }

  function sync() {
    blocks.forEach(function (b) { b.sync(); });
  }

  function load(o) {
    var mine = ++loading;
    var error = '';
    MM.panel.disks.read();
    return Promise.all([
      read(),
      MM.api.get('/api/plex/libraries', o && o.fresh ? undefined : { recent: true }).then(
        function (data) { return data.libraries || []; },
        function (err) {
          error = err && err.error === 'plex_not_configured' ? err.error : 'fetch_failed';
          return [];
        }),
    ]).then(function (got) {
      if (mine === loading) {
        libraries = got[1];
        listed = !error;
        sync();
        D.dispatchEvent(new CustomEvent('mm:places', { detail: {} }));
      }
      return { libraries: list(), error: error, message: list().length ? '' : SAID[error || 'none'] };
    });
  }

  // A change stays on show until it is answered. The next one waits for that and is worked out
  // from the settings as they then are, so that each question names all that its save changes.
  function send(map, id, entry, values, o) {
    map[id] = entry;
    function put() { return MM.save.put(values(), { control: o.control, said: o.said }); }
    function done(result) {
      function settled() {
        if (map[id] === entry) delete map[id];
        sync();
        return result;
      }
      return read().then(settled, settled);
    }
    // Where the settings cannot be read, put() says so.
    var sent = chain.then(read).then(put, put).then(done);
    chain = sent;
    return sent;
  }

  function look(id, on, o) {
    id = String(id);
    o = Object.assign({ said: title(id) + (on ? ' is looked after' : ' is left alone') }, o);
    var tick = { on: on };
    return send(ticks, id, tick, function () { return { plex_libraries: libraryIds(only(id, tick)) }; }, o);
  }

  // A cleared folder is sent blank, not left out: the server keeps the entry of a library not sent.
  function setFolder(id, path, o) {
    id = String(id);
    o = Object.assign({ said: 'Folder saved' }, o);
    var entry = { path: path.trim() };
    return send(paths, id, entry, function () { return { disk_thresholds: only(id, entry) }; }, o);
  }

  /* ── What a folder is ── */

  // The library's folders where mediaman has them, or as Plex names them where that is the same
  // or cannot be told.
  function foldersOf(library) {
    var folders = library && (Array.isArray(library.folders_here) ? library.folders_here : library.folders);
    return Array.isArray(folders) ? folders.map(String) : [];
  }

  // Of a library Plex keeps at paths of its own, the folders mediaman knows the place of and
  // those it does not; null for one that no folder of is mapped.
  function placedOf(library) {
    var here = foldersOf(library);
    var theirs = library && Array.isArray(library.folders) ? library.folders.map(String) : [];
    var known = here.filter(function (f, i) { return f !== theirs[i]; });
    return known.length ? { known: known, unknown: here.filter(function (f, i) { return f === theirs[i]; }) } : null;
  }

  // A folder as the server's os.path.normpath writes it: no `.`, `..`, doubled or trailing `/`.
  function norm(path) {
    if (path.indexOf('/') === -1) return path.replace(/\\+$/, '') || path;
    var abs = path.charAt(0) === '/';
    var parts = [];
    path.split('/').forEach(function (part) {
      if (!part || part === '.') return;
      if (part === '..' && parts.length && parts[parts.length - 1] !== '..') parts.pop();
      else if (part !== '..' || !abs) parts.push(part);
    });
    return (abs ? '/' : '') + parts.join('/') || (abs ? '/' : '.');
  }

  // Whether *folder* is *path* or holds it: eviction finds a title by the folder its file is in.
  function holds(folder, path) {
    var f = norm(folder), p = norm(path);
    if (p === f) return true;
    if (p.indexOf(f) !== 0) return false;
    return /[\\/]$/.test(f) || /[\\/]/.test(p.charAt(f.length));
  }

  function names(all) {
    return all.length > 1 ? all.slice(0, -1).join(', ') + ' and ' + all[all.length - 1] : all[0];
  }

  // Plex's folders the typed one holds: where the files it evicts are. No more than the server
  // judges at once, or the folder's disk would not be read either.
  function filesOf(path, folders) {
    return folders.filter(function (f) { return holds(path, f); }).slice(0, MAX_FILES);
  }

  // What Plex's folders say of the typed one; a guess is never made.
  function plexWarning(path, library, problem) {
    var folders = foldersOf(library);
    var placed = placedOf(library);
    if (!path || !folders.length) return '';
    var isPlexs = folders.some(function (f) { return norm(f) === norm(path); });
    if (library.lost || (isPlexs && !placed && problem && problem.unread)) {
      var enter = library.found_in && norm(library.found_in) !== norm(path) ? library.found_in : '';
      return 'Delete and making room can’t work for this library: mediaman doesn’t find its files in ' + names(folders) + ', where Plex keeps them. ' +
        (enter ? 'Enter ' + enter + ' here: they are there.' : 'Enter their folder as mediaman sees it.');
    }
    if (filesOf(path, folders).length) {
      return placed && placed.unknown.length ? 'Plex also keeps this library in ' + names(placed.unknown) +
        '. mediaman can’t tell where that is here, so Delete refuses the titles there and making room can’t use them.' : '';
    }
    if (folders.some(function (f) { return holds(f, path); })) {
      return 'This library is in ' + names(folders) + '; only titles inside this folder can be evicted.';
    }
    if (placed) return 'This library is in ' + names(placed.known) + ' here. Use that folder, or making room can’t find its files.';
    return 'Plex keeps this library in ' + names(folders) + '. Use ' +
      (folders.length > 1 ? 'one of those folders' : 'that folder') +
      ' if mediaman sees it too; if not, Delete refuses its titles and making room can’t use them.';
  }

  // Where mediaman may not delete.
  function deleteWarning(path, files, reading) {
    if (!reading) return '';
    var states = reading.deletable || {};
    var judged = files.length ? files : [path];
    var bad = judged.filter(function (f) { return states[f] === 'no' || states[f] === 'unusable' || states[f] === 'other_disk'; });
    if (!bad.length) return '';
    var here = files.length ? 'in ' + names(bad) + ', so nothing there' : 'in this folder, so nothing here';
    if (bad.some(function (f) { return states[f] === 'other_disk'; })) {
      return 'mediaman can’t delete ' + here + ' is ever evicted: it is on a different disk from the allowed folder. Add that disk’s own folder to MEDIAMAN_DELETE_ROOTS.';
    }
    if (bad.some(function (f) { return states[f] === 'unusable'; })) {
      return 'mediaman can’t delete ' + here + ' is ever evicted: a folder in MEDIAMAN_DELETE_ROOTS can’t be used. Each must be a full path to a real folder, not a link or a system folder.';
    }
    return 'mediaman isn’t allowed to delete ' + here + ' is ever evicted. Add it to MEDIAMAN_DELETE_ROOTS.';
  }

  function problemOf(err) {
    var code = err && err.error;
    if (code === 'not_allowed') return { text: 'This page can’t check this folder. If mediaman can’t read it either, nothing in this library is evicted.', unread: true };
    var text = MM.api.messageOf(err, 'Couldn’t check this folder. Try again.');
    if (code === 'not_found') text += ' While its disk can’t be read, nothing in this library is evicted.';
    return { text: text, bad: true, unread: code === 'not_found' };
  }

  function check(id, path) {
    path = path.trim();
    var library = lib(id);
    if (!path) {
      return Promise.resolve({ note: { text: 'Empty: nothing in this library is evicted.' }, warning: '', deletes: '', reading: null });
    }
    var files = filesOf(path, foldersOf(library));
    var url = '/api/settings/disk-usage?path=' + encodeURIComponent(path) +
      files.map(function (f) { return '&files=' + encodeURIComponent(f); }).join('');
    return MM.api.get(url, { recent: true }).then(function (reading) {
      return { note: { text: '' }, warning: plexWarning(path, library, null), deletes: deleteWarning(path, files, reading), reading: reading };
    }, function (err) {
      var problem = problemOf(err);
      return { note: problem, warning: plexWarning(path, library, problem), deletes: '', reading: null };
    });
  }

  /* ── One library's switch and folder ── */

  function row(label, sub, control) {
    return el('div', 'setg-row', [
      el('div', null, [el('div', 'setg-row-lbl', label), el('div', 'setg-row-sub', sub)]),
      el('div', null, control)
    ]);
  }

  // The disk the folder is on: its bar, its room and who shares it.
  function paintDisk(box, id, path, reading) {
    var disks = MM.panel.disks;
    var disk = path ? disks.of(path) : null;
    var line = '';
    box.replaceChildren();
    if (disk && disk.readable !== false) {
      box.appendChild(disks.bar(disk));
      var mates = lookedAfter().filter(function (other) {
        var folder = folderOf(other);
        return other !== id && folder && disks.of(folder) === disk;
      }).map(title);
      line = disks.size(disk.free_bytes) + ' free of ' + disks.size(disk.total_bytes) +
        (mates.length ? ', shared with ' + names(mates) : '');
    } else if (reading) {
      line = disks.size(reading.free_bytes) + ' free of ' + disks.size(reading.total_bytes);
    }
    if (line) box.appendChild(el('p', 'setg-row-sub', line));
    box.hidden = !line;
  }

  function block(libraryId) {
    var id = String(libraryId);
    var was = folderOf(id); // the folder the field was last given
    var found = null; // what check() said, and of which folder
    var checked = null;

    var tick = MM.controls.toggle({
      label: 'Look after this library',
      value: selected(id),
      onChange: function (on) { look(id, on, { control: tickShown }); },
    });
    var tickShown = {
      el: tick.el,
      set: function (ids) { tick.set(ids.map(String).indexOf(id) !== -1); },
      rest: tick.rest,
    };
    var field = MM.controls.field({
      label: 'Where its files are',
      value: was,
      placeholder: 'Not set',
      onSave: function (path) { setFolder(id, path, { control: fieldShown }); },
    });
    var input = MM.dom.q('input', field.el);
    var fieldShown = {
      el: field.el,
      set: function (folders) {
        was = String((folders[id] && folders[id].path) || '');
        field.set(was);
        ask();
      },
      rest: field.rest,
    };
    var note = el('p', 'setg-row-sub', null, { 'data-role': 'note', id: 'pl-note-' + id });
    var warning = el('p', 'setg-row-sub gl-amber', null, { 'data-role': 'warn', id: 'pl-warn-' + id });
    // Kept in the page while empty, to be heard once an edited folder is checked.
    var deletes = el('p', 'setg-row-sub gl-amber', null, { 'data-role': 'warn-delete', id: 'pl-delete-' + id });
    var disk = el('div', 'dsk-in', null, { 'data-role': 'disk' });
    input.setAttribute('aria-describedby', note.id + ' ' + warning.id + ' ' + deletes.id);
    var node = el('div', 'stxf-own', [
      el('div', 'yo-group', row('Look after this library', 'Off, mediaman leaves it alone and nothing in it is ever evicted.', tick.el)),
      el('h3', 'yo-group__head', 'Folder'),
      el('div', 'yo-group', [
        row('Where its files are', 'As mediaman sees it; Plex may see it at another path.', field.el),
        note, warning, deletes, disk
      ]),
      el('div', null, null, { 'data-slot': '' })
    ], { 'data-lib-id': id });

    function paint() {
      var path = field.get().trim();
      var told = found && found.path === path ? found : null;
      note.textContent = !path ? 'Empty: nothing in this library is evicted.' : told ? told.note.text : 'Checking…';
      note.classList.toggle('is-bad', !!(told && told.note.bad));
      warning.textContent = told ? told.warning : '';
      warning.hidden = !warning.textContent;
      // Set only when it changes, so a live region is not told the same thing twice.
      var says = told ? told.deletes : '';
      if (deletes.textContent !== says) deletes.textContent = says;
      paintDisk(disk, id, path, told && told.reading);
    }

    // Asked once for a folder and Plex's folders of the library: half a typed path is not asked about.
    function ask() {
      var path = field.get().trim();
      var of = path + '\n' + foldersOf(lib(id)).join('\n');
      if (of === checked) return paint();
      checked = of;
      found = null;
      paint();
      check(id, path).then(function (answer) {
        if (checked !== of) return;
        answer.path = path;
        found = answer;
        paint();
      });
    }

    function mine() {
      tick.set(selected(id));
      // What is typed and not saved stays.
      if (field.get() === was || field.get().trim() === folderOf(id)) {
        was = folderOf(id);
        field.set(was);
      }
      if (D.activeElement === input) paint();
      else ask();
    }

    input.addEventListener('input', function () {
      deletes.setAttribute('role', 'status');
      paint();
    });
    input.addEventListener('blur', ask);
    blocks = blocks.filter(function (b) { return b.el.isConnected; });
    blocks.push({ el: node, sync: mine });
    mine();
    return { el: node, sync: mine };
  }

  D.addEventListener('mm:disks-read', sync);
  D.addEventListener('mm:saved', function (e) {
    var keys = e.detail.keys;
    if (listed && (keys.indexOf('plex_url') !== -1 || keys.indexOf('plex_token') !== -1)) load({ fresh: true });
    // Any save may have read what another admin changed.
    else read().then(sync, sync);
  });

  MM.panel = MM.panel || {};
  MM.panel.places = {
    load: load,
    list: list,
    lib: lib,
    title: title,
    selected: selected,
    lookedAfter: lookedAfter,
    folderOf: function (id) { return folderOf(String(id)); },
    look: look,
    setFolder: setFolder,
    check: check,
    block: block,
    norm: norm,
  };
})();
