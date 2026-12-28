/**
 * settings/disk_thresholds.js — Plex library pills + per-library folder cards.
 *
 * Responsibilities:
 *   - Fetch /api/plex/libraries once the section is first shown, and paint the picker, a toggle
 *     button for each
 *   - Maintain the selected-library set
 *   - Build each library's "dt-card": its folder and how full the disk behind it is
 *   - Say which libraries share a disk, and so one line of what is evicted next
 *   - Warn of a folder that is not the library's, of titles mediaman cannot place on its disks,
 *     and of a folder mediaman may not delete in
 *   - Keep each library's folder, as saved and as typed, through every redraw,
 *     whether or not the library is selected
 *   - Work out which libraries' folders a save has to send
 *
 * With the engine on there are no pills and no cards: each library's page holds a block of its
 * own, with the same switch, field and warnings, and the disk the folder is on.
 *
 * A library's entry is {path}: its folder.
 *
 * Cross-module dependencies:
 *   MM.api                    (core/api.js)
 *   MM.settings.rows.note, .bytes (settings/rows.js)
 *   MM.settings.savebar.markDirty
 *   MM.settings.disks         (settings/disks.js)
 *   MM.settings.files         (settings/files/*.js), only where a block is asked for
 *
 * Exposes:
 *   MM.settings.diskThresholds.block(id)                — {el, sync()}: one library's switch and
 *                                                         folder; the page puts more under its
 *                                                         [data-slot]
 *   MM.settings.diskThresholds.folderOf(id)             — its folder as saved or typed, or ''
 *   MM.settings.diskThresholds.selected(id)             — whether it is looked after
 *   MM.settings.diskThresholds.lookedAfter()            — the ids of those that are
 *   MM.settings.diskThresholds.lib(id)                  — Plex's library, or null
 *   MM.settings.diskThresholds.listedIds()              — the ids of all Plex lists, of any type
 *   MM.settings.diskThresholds.init({ selectedLibs, diskThresholds })
 *   MM.settings.diskThresholds.state() / restore(state) — for save and Discard
 *   MM.settings.diskThresholds.show(state)              — draws it round what is being typed
 *   MM.settings.diskThresholds.changes(from, to)        — for collectSettings
 *   MM.settings.diskThresholds.fromServer(data)         — a state, from what the server has
 *   MM.settings.diskThresholds.things(state)            — each library's selection and folder by its own key
 *   MM.settings.diskThresholds.rebase(mine, stored, keep) — `stored` with the kept things of `mine`
 *   MM.settings.diskThresholds.titleOf(id)
 *   MM.settings.diskThresholds.loadLibraries()          — asks Plex for its libraries again, once
 *                                                         the section has been shown
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var PLEX_LIBRARIES = [];
  var LOADED = false;
  // Whether the section has been on show: until then nothing is asked for it.
  var WANTED = false;
  var SELECTED_LIBS = [];
  // Every library's entry: what was saved, with what is typed kept over it.
  var DISK_THRESHOLDS = {};
  // What the picker says in place of the libraries, and whether a Try again follows it.
  var NO_LIBRARIES = { text: 'No libraries found. Check the Plex URL and token.', retry: true };
  var asking = 0;
  // How alike two readings must be to be of one disk: as the server counts them.
  var SAME_FREE_CAP = 256 * 1024 * 1024;
  // The most folders the disk-usage check judges for deletion in one call.
  var MAX_FILES = 16;

  function markDirty() {
    if (MM.settings.savebar && MM.settings.savebar.markDirty) {
      MM.settings.savebar.markDirty();
    }
  }

  function renderLibraryPills() {
    var container = document.getElementById('plex-library-pills');
    if (!container) return;
    container.replaceChildren();
    if (!PLEX_LIBRARIES.length) {
      container.appendChild(MM.settings.rows.note(NO_LIBRARIES.text, NO_LIBRARIES.tone, NO_LIBRARIES.retry && function () { loadPlexLibraries(); }));
      updateLibPillCount();
      return;
    }
    // Ticked, and not in the list Plex has just given: it has no name left, only a tick to take away.
    var listed = PLEX_LIBRARIES.map(function (l) { return String(l.id); });
    var gone = SELECTED_LIBS.filter(function (id) { return listed.indexOf(id) === -1; })
      .map(function (id) { return { id: id, title: 'No longer in Plex' }; });
    PLEX_LIBRARIES.concat(gone).forEach(function (lib) {
      var pill = document.createElement('button');
      pill.type = 'button';
      pill.className = 'lib-pill';
      pill.textContent = lib.title;
      pill.dataset.libId = String(lib.id);
      pill.addEventListener('click', function () {
        var idx = SELECTED_LIBS.indexOf(pill.dataset.libId);
        if (idx === -1) SELECTED_LIBS.push(pill.dataset.libId);
        else SELECTED_LIBS.splice(idx, 1);
        keepTyped();
        renderDiskRows();
        paintPills();
        markDirty();
      });
      container.appendChild(pill);
    });
    paintPills();
  }

  function paintPills() {
    document.querySelectorAll('#plex-library-pills .lib-pill').forEach(function (pill) {
      var on = SELECTED_LIBS.indexOf(pill.dataset.libId) !== -1;
      pill.classList.toggle('on', on);
      pill.setAttribute('aria-pressed', String(on));
    });
    updateLibPillCount();
  }

  function updateLibPillCount() {
    var el = document.getElementById('lib-pill-count');
    if (!el) return;
    if (!PLEX_LIBRARIES.length) { el.textContent = SELECTED_LIBS.length + ' selected'; return; }
    var pills = document.querySelectorAll('#plex-library-pills .lib-pill');
    var on = document.querySelectorAll('#plex-library-pills .lib-pill.on');
    el.textContent = on.length + ' of ' + pills.length + ' selected';
  }

  // The blocks on library pages; one whose page is gone holds nothing any more.
  var blocks = [];

  function cards() {
    var container = document.getElementById('disk-threshold-rows');
    var out = container ? Array.prototype.slice.call(container.querySelectorAll('.dt-card')) : [];
    return out.concat(blocks.filter(function (b) { return b.isConnected; }));
  }

  function renderDiskRows() {
    var container = document.getElementById('disk-threshold-rows');
    if (!container) return;
    var selected = PLEX_LIBRARIES.filter(function (l) { return SELECTED_LIBS.indexOf(String(l.id)) !== -1; });
    // A card that already shows its folder stays, with the caret and whatever is being typed in it.
    var kept = {};
    Array.prototype.slice.call(container.children).forEach(function (card) {
      var id = card.dataset.libId;
      if (SELECTED_LIBS.indexOf(id) !== -1 && pathOf(card) === shown(DISK_THRESHOLDS[id]).path) kept[id] = card;
      else card.remove();
    });
    if (!selected.length) {
      var hint = document.createElement('div');
      hint.className = 'fld-sub';
      hint.textContent = 'Select Plex libraries above to set their paths.';
      container.appendChild(hint);
      return;
    }
    var next = container.firstChild;
    selected.forEach(function (lib) {
      var id = String(lib.id);
      if (kept[id]) {
        kept[id].lib = lib;
        kept[id].folders = foldersOf(lib);
        kept[id].placed = placedOf(lib);
        kept[id].read();
        next = kept[id].nextSibling;
        return;
      }
      container.insertBefore(buildLibPathCard(lib, DISK_THRESHOLDS[id] || {}), next);
    });
    paintCards();
  }

  function buildLibPathCard(lib, cfg) {
    var card = document.createElement('div');
    card.className = 'dt-card';
    card.dataset.libId = String(lib.id);

    var head = document.createElement('div');
    head.className = 'dt-head';
    var glyph = document.createElement('div');
    glyph.className = 'dt-glyph';
    glyph.textContent = (lib.title || '?').charAt(0).toUpperCase();
    head.appendChild(glyph);

    var title = document.createElement('div');
    title.className = 'dt-title';
    var nameTxt = document.createElement('div');
    nameTxt.className = 'dt-name';
    nameTxt.textContent = lib.title;
    var kind = document.createElement('div');
    kind.className = 'dt-kind';
    kind.textContent = 'Plex library' + (lib.type ? ' · ' + lib.type : '');
    title.appendChild(nameTxt);
    title.appendChild(kind);
    head.appendChild(title);

    var usage = document.createElement('div');
    usage.className = 'dt-usage';
    var pct = document.createElement('span');
    pct.className = 'pct';
    pct.dataset.role = 'pct';
    pct.textContent = '—';
    var bytes = document.createElement('span');
    bytes.className = 'bytes';
    bytes.dataset.role = 'bytes';
    bytes.textContent = ' ';
    usage.appendChild(pct);
    usage.appendChild(bytes);
    head.appendChild(usage);
    card.appendChild(head);

    var body = document.createElement('div');
    body.className = 'dt-body';
    var pathFld = document.createElement('div');
    pathFld.className = 'fld';
    var pathLbl = document.createElement('div');
    pathLbl.className = 'fld-lbl';
    pathLbl.textContent = 'Filesystem path';
    var pathInput = document.createElement('input');
    pathInput.className = 'inp inp--mono';
    pathInput.type = 'text';
    // A sample path here read as one already saved.
    pathInput.placeholder = 'Not set';
    pathInput.value = shown(cfg).path;
    pathInput.id = 'dt-path-' + lib.id;
    pathInput.setAttribute('aria-label', 'Filesystem path, ' + lib.title);
    pathInput.dataset.field = 'path';
    pathFld.appendChild(pathLbl);
    pathFld.appendChild(pathInput);
    var note = document.createElement('div');
    note.className = 'fld-sub';
    note.id = 'dt-path-help-' + lib.id;
    note.dataset.role = 'note';
    var warn = document.createElement('div');
    warn.className = 'fld-sub is-warn';
    warn.id = 'dt-path-warn-' + lib.id;
    warn.dataset.role = 'warn';
    warn.hidden = true;
    // Told once an edited folder is checked, so a live region from the first edit on: what the
    // page opens with is not read out. Kept in the page while empty, to be heard.
    var warnDelete = document.createElement('div');
    warnDelete.className = 'fld-sub is-warn';
    warnDelete.id = 'dt-path-warn-delete-' + lib.id;
    warnDelete.dataset.role = 'warn-delete';
    pathInput.setAttribute('aria-describedby', note.id + ' ' + warn.id + ' ' + warnDelete.id);
    pathFld.appendChild(note);
    pathFld.appendChild(warn);
    pathFld.appendChild(warnDelete);
    body.appendChild(pathFld);
    card.appendChild(body);

    wire(card, lib);
    pathInput.addEventListener('input', function () {
      warnDelete.setAttribute('role', 'status');
      markDirty();
      paintNote(card);
    });
    pathInput.addEventListener('blur', card.read);
    card.read();

    return card;
  }

  // What a folder field knows of its library, and how it asks about the disk behind what is typed.
  function wire(card, lib) {
    // What the disk behind the folder last asked about says: undefined while it is read, null when it cannot be.
    card.asked = null;
    card.reading = undefined;
    card.problem = null;
    card.lib = lib;
    card.folders = foldersOf(lib);
    card.placed = placedOf(lib);
    card.read = function () {
      var path = pathOf(card);
      var files = filesOf(card);
      var asked = path + '\n' + files.join('\n');
      if (card.asked === asked) return;
      card.asked = asked;
      card.reading = path ? undefined : null;
      card.problem = null;
      paintCards();
      if (!path) return;
      usageOf(path, files)
        .then(function (data) { if (card.asked === asked) { card.reading = data; paintCards(); } },
          function (err) { if (card.asked === asked) { card.reading = null; card.problem = problemOf(err); paintCards(); } });
    };
  }

  /* ── The block on a library's page ── */

  function nameOf(id) {
    var F = MM.settings.files;
    return F && F.libs ? F.libs.name(id) : titleOf(id);
  }

  function libOf(id) {
    return PLEX_LIBRARIES.filter(function (l) { return String(l.id) === id; })[0] || null;
  }

  function block(libraryId) {
    var id = String(libraryId);
    var F = MM.settings.files;
    var el = document.createElement('div');
    el.className = 'stxf-own';
    el.dataset.libId = id;
    el.innerHTML = '<div class="setg-card" data-look><div class="setg-card-bd">' +
      F.row('Look after this library', 'Off, mediaman leaves it alone and nothing in it is ever evicted.',
        F.tog('look', selected(id), 'Look after this library')) + '</div></div>' +
      '<h3 class="yo-group__head">Folder</h3><div class="setg-card"><div class="setg-card-bd">' +
      F.row('Where its files are', 'As mediaman sees it; Plex may see it at another path.',
        '<input class="inp inp--fluid inp--mono" type="text" data-field="path" id="dt-path-' + F.esc(id) +
        '" aria-label="Where its files are" placeholder="Not set" autocapitalize="off" autocomplete="off" spellcheck="false"' +
        ' aria-describedby="dt-path-help-' + F.esc(id) + ' dt-path-warn-' + F.esc(id) + ' dt-path-warn-delete-' + F.esc(id) + '">' +
        '<p class="fld-sub" data-role="note" id="dt-path-help-' + F.esc(id) + '"></p>' +
        '<p class="fld-sub is-warn" data-role="warn" id="dt-path-warn-' + F.esc(id) + '" hidden></p>' +
        // Kept in the page while empty, to be heard once an edited folder is checked.
        '<p class="fld-sub is-warn" data-role="warn-delete" id="dt-path-warn-delete-' + F.esc(id) + '"></p>') +
      '<div class="dsk-in" data-role="disk" hidden></div><div data-slot></div></div></div>';
    var input = el.querySelector('[data-field="path"]');
    var toggle = el.querySelector('[data-tog="look"]');
    wire(el, libOf(id) || { id: id, title: nameOf(id) });
    el.isBlock = true;
    input.value = shown(DISK_THRESHOLDS[id]).path;

    el.sync = function () {
      var lib = libOf(id) || { id: id, title: nameOf(id) };
      el.lib = lib;
      el.folders = foldersOf(lib);
      el.placed = placedOf(lib);
      var path = shown(DISK_THRESHOLDS[id]).path;
      if (input.value.trim() !== path) input.value = path;
      F.setTog(toggle, selected(id));
      // Not while it is typed in: half a path is not asked about.
      if (document.activeElement !== input) el.read();
      paintNote(el);
      paintDisk(el);
    };
    input.addEventListener('input', function () {
      el.querySelector('[data-role="warn-delete"]').setAttribute('role', 'status');
      keepTyped();
      markDirty();
      F.changed();
      paintNote(el);
      paintDisk(el);
    });
    input.addEventListener('blur', function () { el.read(); });
    F.wireTog(toggle, function (on) {
      var at = SELECTED_LIBS.indexOf(id);
      if (on && at === -1) SELECTED_LIBS.push(id);
      else if (!on && at !== -1) SELECTED_LIBS.splice(at, 1);
      markDirty();
      F.changed();
      syncBlocks();
    });
    blocks = blocks.filter(function (b) { return b.isConnected; }).concat(el);
    el.sync();
    return { el: el, sync: el.sync };
  }

  function syncBlocks() {
    blocks.forEach(function (b) { if (b.isConnected) b.sync(); });
  }

  // The disk the typed folder is on: its bar, its room and who shares it.
  function paintDisk(card) {
    var box = card.querySelector('[data-role="disk"]');
    var disks = MM.settings.disks;
    var path = pathOf(card);
    var disk = path && disks ? disks.of(path) : null;
    var line = '';
    box.textContent = '';
    if (disk && disk.readable !== false) {
      box.appendChild(disks.bar(disk));
      var mates = SELECTED_LIBS.filter(function (other) {
        var folder = shown(DISK_THRESHOLDS[other]).path;
        return other !== card.dataset.libId && folder && disks.of(folder) === disk;
      }).map(nameOf);
      line = disks.size(disk.free_bytes) + ' free of ' + disks.size(disk.total_bytes) +
        (mates.length ? ', shared with ' + listed(mates) : '');
    } else if (disks && card.reading && !card.problem && card.asked === path + '\n' + filesOf(card).join('\n')) {
      line = disks.size(card.reading.free_bytes) + ' free of ' + disks.size(card.reading.total_bytes);
    }
    if (line) {
      var p = document.createElement('p');
      p.textContent = line;
      box.appendChild(p);
    }
    box.hidden = !line;
  }

  // Libraries on one folder share one question while it is out.
  var inFlight = {};
  function usageOf(path, files) {
    var url = '/api/settings/disk-usage?path=' + encodeURIComponent(path) +
      files.map(function (f) { return '&files=' + encodeURIComponent(f); }).join('');
    if (!inFlight[url]) {
      var done = function () { delete inFlight[url]; };
      inFlight[url] = MM.api.get(url);
      inFlight[url].then(done, done);
    }
    return inFlight[url];
  }

  function isObject(value) { return !!value && typeof value === 'object' && !Array.isArray(value); }

  // One library's entry as the page shows it.
  function shown(cfg) {
    cfg = isObject(cfg) ? cfg : {};
    return { path: String(cfg.path || '').trim() };
  }

  function pathOf(card) {
    return card.querySelector('[data-field="path"]').value.trim();
  }

  // An entry whose folder was not touched stays exactly as it was saved.
  function entryOf(card) {
    var entry = DISK_THRESHOLDS[card.dataset.libId];
    var path = pathOf(card);
    return path === shown(entry).path ? entry : { path: path };
  }

  function keepTyped() {
    cards().forEach(function (card) {
      var entry = entryOf(card);
      if (entry !== undefined) DISK_THRESHOLDS[card.dataset.libId] = entry;
    });
  }

  function problemOf(err) {
    var code = err && err.error;
    if (code === 'not_allowed') return { text: 'This page can’t check this folder. If mediaman can’t read it either, nothing in this library is evicted.', unread: true };
    var text = MM.api.messageOf(err, 'Couldn’t check this folder. Try again.');
    if (code === 'not_found') text += ' While its disk can’t be read, nothing in this library is evicted.';
    return { text: text, bad: true, unread: code === 'not_found' };
  }

  // Two readings of one disk: their totals are equal and their free bytes close.
  function sameDisk(a, b) {
    return a.total_bytes === b.total_bytes &&
      Math.abs(a.free_bytes - b.free_bytes) <= Math.min(a.total_bytes * 0.001, SAME_FREE_CAP);
  }

  // The words under a folder: what is wrong with it, or which libraries share its disk.
  function noteOf(card) {
    if (!pathOf(card)) return { text: 'Empty: nothing in this library is evicted.' };
    if (card.problem) return card.problem;
    if (card.reading === undefined) return { text: 'Checking…' };
    // A block says which libraries share the disk under its bar.
    if (card.reading === null || card.isBlock) return { text: '' };
    var mates = cards().filter(function (other) {
      return other !== card && other.reading && sameDisk(card.reading, other.reading);
    }).map(function (other) { return titleOf(other.dataset.libId); });
    if (!mates.length) return { text: 'Alone on its disk, with its own line of what is evicted next.' };
    return { text: 'On the same disk as ' + listed(mates) + ': they share one line of what is evicted next.' };
  }

  // The library's folders where mediaman has them, or as Plex names them where that is the same
  // or cannot be told.
  function foldersOf(lib) {
    var folders = Array.isArray(lib.folders_here) ? lib.folders_here : lib.folders;
    return Array.isArray(folders) ? folders.map(String) : [];
  }

  // Of a library Plex keeps at paths of its own, the folders mediaman knows the place of and
  // those it does not; null for one that no folder of is mapped.
  function placedOf(lib) {
    var here = foldersOf(lib);
    var theirs = Array.isArray(lib.folders) ? lib.folders.map(String) : [];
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

  function listed(names) {
    return names.length > 1 ? names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1] : names[0];
  }

  // Plex's folders the typed one holds: where the files it evicts are. No more than the server
  // judges at once, or the folder's disk would not be read either.
  function filesOf(card) {
    var path = pathOf(card);
    return (card.folders || []).filter(function (f) { return holds(path, f); }).slice(0, MAX_FILES);
  }

  // What Plex's folders say of the typed one; a guess is never made.
  function plexWarningOf(card) {
    var path = pathOf(card);
    var folders = card.folders || [];
    var placed = card.placed;
    if (!path || !folders.length) return '';
    var isPlexs = folders.some(function (f) { return norm(f) === norm(path); });
    if (card.lib.lost || (isPlexs && !placed && card.problem && card.problem.unread)) {
      var enter = card.lib.found_in && norm(card.lib.found_in) !== norm(path) ? card.lib.found_in : '';
      return 'Delete and making room can’t work for this library: mediaman doesn’t find its files in ' + listed(folders) + ', where Plex keeps them. ' +
        (enter ? 'Enter ' + enter + ' here: they are there.' : 'Enter their folder as mediaman sees it.');
    }
    if (filesOf(card).length) {
      return placed && placed.unknown.length ? 'Plex also keeps this library in ' + listed(placed.unknown) +
        '. mediaman can’t tell where that is here, so Delete refuses the titles there and making room can’t use them.' : '';
    }
    if (folders.some(function (f) { return holds(f, path); })) {
      return 'This library is in ' + listed(folders) + '; only titles inside this folder can be evicted.';
    }
    if (placed) return 'This library is in ' + listed(placed.known) + ' here. Use that folder, or making room can’t find its files.';
    return 'Plex keeps this library in ' + listed(folders) + '. Use ' +
      (folders.length > 1 ? 'one of those folders' : 'that folder') +
      ' if mediaman sees it too; if not, Delete refuses its titles and making room can’t use them.';
  }

  // Where mediaman may not delete, once the folder as it stands has been checked.
  function deleteWarningOf(card) {
    var path = pathOf(card);
    var files = filesOf(card);
    if (!path || card.asked !== path + '\n' + files.join('\n') || !card.reading) return '';
    var states = isObject(card.reading.deletable) ? card.reading.deletable : {};
    var judged = files.length ? files : [path];
    var bad = judged.filter(function (f) { return states[f] === 'no' || states[f] === 'unusable' || states[f] === 'other_disk'; });
    if (!bad.length) return '';
    var here = files.length ? 'in ' + listed(bad) + ', so nothing there' : 'in this folder, so nothing here';
    if (bad.some(function (f) { return states[f] === 'other_disk'; })) {
      return 'mediaman can’t delete ' + here + ' is ever evicted: it is on a different disk from the allowed folder. Add that disk’s own folder to MEDIAMAN_DELETE_ROOTS.';
    }
    if (bad.some(function (f) { return states[f] === 'unusable'; })) {
      return 'mediaman can’t delete ' + here + ' is ever evicted: a folder in MEDIAMAN_DELETE_ROOTS can’t be used. Each must be a full path to a real folder, not a link or a system folder.';
    }
    return 'mediaman isn’t allowed to delete ' + here + ' is ever evicted. Add it to MEDIAMAN_DELETE_ROOTS.';
  }

  function paintNote(card) {
    var note = card.querySelector('[data-role="note"]');
    var what = noteOf(card);
    note.textContent = what.text;
    note.classList.toggle('is-bad', !!what.bad);
    var warn = card.querySelector('[data-role="warn"]');
    warn.textContent = plexWarningOf(card);
    warn.hidden = !warn.textContent;
    var warnDelete = card.querySelector('[data-role="warn-delete"]');
    var said = deleteWarningOf(card);
    // Set only when it changes, so a live region is not told the same thing at each keystroke.
    if (warnDelete.textContent !== said) warnDelete.textContent = said;
  }

  function paintCards() {
    cards().forEach(function (card) {
      var reading = card.reading;
      if (card.isBlock) { paintNote(card); paintDisk(card); return; }
      card.querySelector('[data-role="pct"]').textContent = reading ? Math.round(reading.usage_pct) + '% used' : '—';
      card.querySelector('[data-role="bytes"]').textContent = reading
        ? MM.settings.rows.bytes(reading.used_bytes) + ' of ' + MM.settings.rows.bytes(reading.total_bytes)
        : ' ';
      paintNote(card);
    });
  }

  // The entries whose folder differs, or null. A cleared one is blank, not left out: the
  // server keeps the entry of a library it is not sent.
  function changes(from, to) {
    var out = null;
    Object.keys(Object.assign({}, from, to)).forEach(function (libId) {
      var now = shown(to[libId]);
      if (shown(from[libId]).path === now.path) return;
      out = out || {};
      out[libId] = now;
    });
    return out;
  }

  // Asked again when a save changes the Plex URL or token, or from Try again; only the latest answer is drawn.
  function loadPlexLibraries(how) {
    var ask = ++asking;
    return MM.api.get('/api/plex/libraries', how)
      .then(function (data) {
        if (ask !== asking) return;
        PLEX_LIBRARIES = data.libraries || [];
        LOADED = true;
        NO_LIBRARIES = { text: 'No libraries found. Check the Plex URL and token.', retry: true };
        renderLibraryPills();
        renderDiskRows();
        listRead();
      })
      .catch(function (err) {
        if (ask !== asking) return;
        var notSetUp = !!err && err.error === 'plex_not_configured';
        PLEX_LIBRARIES = [];
        LOADED = false;
        NO_LIBRARIES = notSetUp
          ? { text: 'Save the Plex URL and token to see the libraries.', retry: false }
          : { text: 'Couldn’t load the Plex libraries. Check the Plex URL and token.', tone: 'err', retry: true };
        renderLibraryPills();
        var rows = document.getElementById('disk-threshold-rows');
        if (rows) {
          rows.replaceChildren(MM.settings.rows.note(notSetUp
            ? 'Paths are set here once Plex is.'
            : 'Couldn’t load the Plex libraries; paths are unchanged.'));
        }
        listRead();
      });
  }

  // Names and Plex's folders for what is on the engine's pages.
  function listRead() {
    syncBlocks();
    var F = MM.settings.files;
    if (F && F.home) F.home.paint();
  }

  function init(opts) {
    var stored = fromServer({
      plex_libraries: opts && opts.selectedLibs,
      disk_thresholds: opts && opts.diskThresholds,
    });
    SELECTED_LIBS = stored.libs;
    DISK_THRESHOLDS = stored.disk;
    document.addEventListener('mm:disks-read', syncBlocks);
    document.addEventListener('mm:you-shown', function (e) {
      if (WANTED || !/^settings\/libraries(\/|$)/.test(String((e.detail || {}).view))) return;
      WANTED = true;
      loadPlexLibraries({ recent: true });
    });
  }

  function copy(value) { return JSON.parse(JSON.stringify(value)); }

  // The library selection and folders as they stand, for a save to send and Discard to go back to.
  function state() {
    keepTyped();
    return copy({ libs: SELECTED_LIBS, disk: DISK_THRESHOLDS });
  }

  function restore(saved) {
    SELECTED_LIBS = copy(saved.libs);
    DISK_THRESHOLDS = copy(saved.disk);
    syncBlocks();
    if (!LOADED) return;
    renderLibraryPills();
    var rows = document.getElementById('disk-threshold-rows');
    if (rows) rows.replaceChildren();
    renderDiskRows();
  }

  // What is stored as no object of entries holds no folder: it is taken for none.
  function fromServer(data) {
    var thresholds = isObject(data.disk_thresholds) ? data.disk_thresholds : {};
    return {
      libs: Array.isArray(data.plex_libraries) ? data.plex_libraries.map(String) : [],
      disk: copy(thresholds),
    };
  }

  // `lib:<id>` for each library selected and `path:<id>` for each folder set.
  function things(state) {
    var out = {};
    state.libs.forEach(function (id) { out['lib:' + id] = true; });
    Object.keys(state.disk).forEach(function (id) {
      var path = shown(state.disk[id]).path;
      if (path) out['path:' + id] = path;
    });
    return out;
  }

  function rebase(mine, stored, keep) {
    function kept(id) { return keep('lib:' + id); }
    var disk = {};
    Object.keys(Object.assign({}, mine.disk, stored.disk)).forEach(function (id) {
      var entry = (keep('path:' + id) ? mine : stored).disk[id];
      if (entry !== undefined) disk[id] = entry;
    });
    return {
      libs: stored.libs.filter(function (id) { return !kept(id); }).concat(mine.libs.filter(kept)),
      disk: copy(disk),
    };
  }

  function show(state) {
    SELECTED_LIBS = copy(state.libs);
    DISK_THRESHOLDS = copy(state.disk);
    syncBlocks();
    if (!LOADED) return;
    paintPills();
    renderDiskRows();
  }

  function titleOf(id) {
    var lib = libOf(id);
    return lib ? lib.title : 'library ' + id;
  }

  function selected(id) { return SELECTED_LIBS.indexOf(String(id)) !== -1; }

  MM.settings.diskThresholds = {
    init: init,
    state: state,
    restore: restore,
    changes: changes,
    show: show,
    things: things,
    rebase: rebase,
    fromServer: fromServer,
    titleOf: titleOf,
    block: block,
    folderOf: function (id) { return shown(DISK_THRESHOLDS[id]).path; },
    selected: selected,
    lookedAfter: function () { return SELECTED_LIBS.slice(); },
    lib: function (id) { return libOf(String(id)); },
    norm: norm,
    listedIds: function () { return PLEX_LIBRARIES.map(function (l) { return String(l.id); }); },
    loadLibraries: function () { if (WANTED) loadPlexLibraries(); },
  };
})();
