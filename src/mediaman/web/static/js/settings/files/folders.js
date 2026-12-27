/**
 * settings/files/folders.js — the folder a library's new titles go to: the one in use with its
 * room and what is wrong with it, the others to choose from and a path typed by hand. A typed
 * folder is looked for before it is taken; the save adds it.
 *
 *   F.folderBlock(libraryId, open) → {el, sync(why), picker(on), refused(message)}
 */
(function () {
  'use strict';

  var F = window.MM.settings.files;
  var OFFERED = 5;
  var TICK_MS = 220; // the tick is seen before the list shuts

  /* Folders the server has forgotten, until a read no longer has them. */
  var forgotten = {};
  /* Those asked about and not answered yet. */
  var asking = {};

  function kept() { return F.data.roots.filter(function (r) { return !forgotten[r.id]; }); }

  function inside(path, root) { return path === root || path.indexOf(root.replace(/\/?$/, '/')) === 0; }

  /* The draft libraries that put their titles in the root *id* or the new folder *path*. */
  function using(id, path, but) {
    return F.draft.libraries.filter(function (l) {
      if (String(l.plex_library_id) === but) return false;
      return id !== null ? l.root_folder_id === id : l.new_folder === path;
    }).map(function (l) { return F.libraryName(l.plex_library_id); });
  }

  /* What a path typed for a library of titles *kind* stands for: {root}, {path} or {error}. */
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
      if (F.libs.rulesKind(same.kind) !== kind) return { error: path + ' already holds ' + (same.kind === 'movie' ? 'films' : 'shows') + '.' };
      return same.id === null ? { path: path } : { root: same.id };
    }
    var around = roots.filter(function (r) { return inside(path, r.path); })[0];
    if (around) return { error: 'That is inside ' + around.path + '. A folder can’t sit in another one.' };
    var within = roots.filter(function (r) { return inside(r.path, path); })[0];
    if (within) return { error: within.path + ' is inside it. A folder can’t sit in another one.' };
    return { path: path };
  }

  function act(attr, words) { return '<button type="button" class="btn-test" ' + attr + '>' + words + '</button>'; }

  var CHECK = act('data-again', 'Check again');

  function note(tone, text, acts) {
    return '<div class="stxf-note is-' + tone + '" role="status"><p>' + text + '</p>' + (acts || '') + '</div>';
  }

  function againOrChoose(retry, saved) {
    // Only a saved folder can be named once more, in a save of its own.
    return saved ? '<div class="dlgf-two">' + retry + act('data-choose', 'Choose it again') + '</div>' : retry;
  }

  /* What is wrong with the folder in use, or ''; *saved* where the library is saved with it. */
  function state(root, saved) {
    if (!root) return '';
    if (root.exists === false) {
      return note('bad', '<b>This folder can’t be found.</b> Finished downloads wait until its disk is back. Nothing is lost.', CHECK);
    }
    if (root.exists === null) return note('warn', '<b>This folder’s disk didn’t answer.</b> mediaman can’t tell how it is.', CHECK);
    if (root.unmarked) {
      // Trying again writes nothing where files are recorded, as the folder may be a bare mount point.
      return note('warn', '<b>mediaman can’t write to this folder.</b> Check its permissions, then try again.' +
        (saved ? ' If it can be written now and you emptied it yourself, choose it again.' : ''),
        againOrChoose(act('data-retry="' + root.id + '"', 'Try again'), saved));
    }
    if (root.away) {
      return note('warn', '<b>This folder isn’t connected.</b> Downloads for it wait until its disk is back. Nothing is lost. If you emptied it yourself, choose it again.',
        againOrChoose(CHECK, saved));
    }
    var full = root.free_bytes !== null && root.free_bytes < F.libs.FULL;
    var why = {
      no: 'mediaman may not delete in this folder, so better copies can’t replace what you have. To allow it, add the folder to <code>MEDIAMAN_DELETE_ROOTS</code> where mediaman is set up on your server.',
      other_disk: 'This folder is on a different disk from the allowed one, so better copies can’t replace what you have. Add that disk’s own folder to <code>MEDIAMAN_DELETE_ROOTS</code>.',
      unusable: 'A folder in <code>MEDIAMAN_DELETE_ROOTS</code> can’t be used, so better copies can’t replace what you have. Each must be a full path to a real folder, not a link or a system folder.'
    }[root.deletable];
    if (why) return note('warn', '<b>' + (full ? 'The disk is full, and old copies can’t be deleted.' : 'Old copies can’t be deleted.') + '</b> ' + why);
    return full ? note('warn', '<b>The disk is full.</b> Downloads wait until there is room.') : '';
  }

  function space(root) {
    // An away folder's figures are of whatever disk its empty place is on.
    if (!root || root.away || root.free_bytes === null || !root.total_bytes) return '';
    var free = root.free_bytes / root.total_bytes;
    return '<span class="stxf-disk" aria-hidden="true"><i style="transform:scaleX(' + (1 - free).toFixed(3) + ')"' +
      (free < 0.05 ? ' class="is-full"' : '') + '></i></span>' + (root.free_bytes >= F.libs.FULL
      ? F.effect.size(root.free_bytes) + ' free of ' + F.effect.size(root.total_bytes) : 'Full, ' + F.effect.size(root.total_bytes) + ' used');
  }

  /* Says what a second look at a folder found; *read* is false where nothing answered. */
  F.checked = function (read, path, exists) {
    if (!read) window.UIFeedback.error('mediaman didn’t answer. Try again.');
    else if (exists) window.UIFeedback.success(path + ' is back');
    else window.UIFeedback.error(exists === null ? 'The disk of ' + path + ' still didn’t answer' : path + ' still can’t be found');
  };

  function folderRow(checked, attr, path, sub, bin) {
    return '<div class="stxf-fr"><button type="button" class="yo-pick-row" role="radio" aria-checked="' + checked + '" ' + attr + '>' +
      '<span class="yo-pick-row__text">' + F.esc(path) + (sub ? '<small>' + F.esc(sub) + '</small>' : '') + '</span>' +
      F.ico('i-check', 'yo-pick-row__tick') + '</button>' +
      (bin ? '<button type="button" class="btn btn--icon stxf-del" aria-label="Forget ' + F.esc(path) + '" data-forget="' + bin + '">' + F.ico('i-trash-can') + '</button>' : '') +
      '</div>';
  }

  function rows(id, kind) {
    var entry = F.library(id);
    var out = kept().filter(function (r) { return F.libs.rulesKind(r.kind) === kind; }).map(function (r) {
      var others = using(r.id, null, id);
      var room = r.exists === false ? 'Can’t be found' : r.away ? 'Not connected' : r.free_bytes === null ? '' : r.free_bytes >= F.libs.FULL ? F.effect.size(r.free_bytes) + ' free' : 'Full';
      var sub = [room, others.length ? 'used by ' + F.join(others) : ''].filter(Boolean).join(', ');
      var unused = !r.libraries.length && !r.titles && !using(r.id, null).length;
      return folderRow(entry.root_folder_id === r.id, 'data-root="' + r.id + '"', r.path, sub, unused ? r.id : null);
    });
    var chosen = [];
    F.draft.libraries.forEach(function (l) {
      if (l.new_folder && F.libs.rulesKind(l.kind) === kind && chosen.indexOf(l.new_folder) === -1) chosen.push(l.new_folder);
    });
    chosen.forEach(function (path) {
      var others = using(null, path, id);
      out.push(folderRow(entry.new_folder === path, 'data-path="' + F.esc(path) + '"', path,
        'Not added yet' + (others.length ? ', used by ' + F.join(others) : '')));
    });
    F.data.found.filter(function (path) {
      return chosen.indexOf(path) === -1 && !kept().some(function (r) { return r.path === path; });
    }).slice(0, OFFERED).forEach(function (path) {
      out.push(folderRow(false, 'data-path="' + F.esc(path) + '"', path, 'Not used yet'));
    });
    return out.join('');
  }

  function addBack(root) {
    MM.reauth.run(function () {
      return MM.api.post('/api/engine/roots', { kind: root.kind, path: root.path });
    }, { what: 'add this folder back' }).then(F.reload, function (err) {
      window.UIFeedback.error(MM.api.messageOf(err, 'The folder couldn’t be added back.'));
    });
  }

  function forget(rootId, redraw) {
    var root = F.data.roots.filter(function (r) { return r.id === rootId; })[0];
    if (asking[rootId]) return;
    asking[rootId] = true;
    function gone() {
      delete asking[rootId];
      forgotten[rootId] = true;
      redraw();
      F.reload().then(function () { delete forgotten[rootId]; });
    }
    MM.reauth.run(function () {
      return MM.api.delete('/api/engine/roots/' + rootId);
    }, { what: 'forget this folder' }).then(function () {
      gone();
      // Adding takes a folder as it is now, so only a sound one is offered back.
      var sound = root.exists === true && !root.away && !root.unmarked;
      window.UIFeedback.toast(root.path + ' forgotten. Its files are still there.', {
        variant: 'success',
        action: sound ? { label: 'Undo', onClick: function () { addBack(root); } } : null
      });
    }, function (err) {
      // Forgotten by someone else meanwhile.
      if (err && err.status === 404) { gone(); return; }
      delete asking[rootId];
      if (err && err.error === 'reauth_cancelled') return;
      window.UIFeedback.error(MM.api.messageOf(err, 'The folder couldn’t be forgotten.'));
    });
  }

  function folderBlock(id, open) {
    var el = document.createElement('div');
    el.innerHTML = '<button type="button" class="stxf-pick" aria-expanded="false"><span class="stxf-pick__t"><span class="setg-row-lbl" data-label></span>' +
      '<span class="stxf-path" data-shown></span><span class="stxf-space" data-space></span></span>' + F.ico('i-chevron-down') + '</button>' +
      '<div data-state></div>' +
      F.foldHtml('<div class="stxf-folders" role="radiogroup" aria-label="Folder"></div>' +
        '<form class="stxf-addf" novalidate><input class="inp inp--mono" type="text" aria-label="Another folder" placeholder="/media/another-folder" autocapitalize="off" autocomplete="off" spellcheck="false">' +
        '<button type="submit" class="btn btn--secondary">Add</button></form><p class="stxf-err" role="alert" hidden></p>', false);
    var button = el.querySelector('.stxf-pick');
    var fold = el.querySelector('.setg-fold');
    var list = el.querySelector('.stxf-folders');
    var form = el.querySelector('form');
    var input = form.querySelector('input');
    var addButton = form.querySelector('button');
    var looking = false;
    var about = el.querySelector('[data-state]');
    var error = el.querySelector('.stxf-err');
    var drawn = {};

    function set(open, now) {
      button.setAttribute('aria-expanded', String(open));
      F.fold(fold, open, now);
    }

    function paint(name, node, html) {
      if (drawn[name] === html) return false;
      drawn[name] = html;
      node.innerHTML = html;
      return true;
    }

    function inSight() {
      var shown = about.querySelector('.stxf-note');
      if (shown) shown.scrollIntoView({ block: 'nearest' });
    }

    function say(message) {
      error.textContent = message;
      error.hidden = !message;
      input.setAttribute('aria-invalid', String(!!message));
      // On a short screen it can fall below the fold.
      if (message) error.scrollIntoView({ block: 'nearest' });
    }

    function sync(why) {
      var entry = F.library(id);
      var kind = F.libs.rulesKind(entry.kind);
      var at = F.libs.folder(entry);
      el.querySelector('[data-label]').textContent = 'Folder for new ' + (entry.kind === 'movie' ? 'films' : 'ones');
      var shown = el.querySelector('[data-shown]');
      shown.textContent = at ? at.path : 'Choose one';
      shown.classList.toggle('is-none', !at);
      paint('space', el.querySelector('[data-space]'), space(at && at.root));
      paint('rows', list, rows(id, kind));
      var saved = F.saved.libraries.filter(function (l) { return String(l.plex_library_id) === id; })[0];
      var news = paint('state', about, state(at && at.root, !!(saved && at && at.root && saved.root_folder_id === at.root.id)));
      // A save brought the note: the person may be looking elsewhere on the page.
      if (news && why === 'saved') inSight();
    }

    /* Puts the library's titles in *choice*: {root} or {path}. */
    function choose(choice) {
      var entry = F.library(id);
      entry.root_folder_id = choice.root === undefined ? null : choice.root;
      entry.new_folder = choice.root === undefined ? choice.path : null;
      say('');
      input.value = '';
      F.changed();
      sync();
      var picked = list.querySelector('[aria-checked="true"]');
      if (picked) {
        picked.classList.add('is-picked');
        picked.focus({ preventScroll: true });
      }
      setTimeout(function () {
        set(false);
        button.focus({ preventScroll: true });
        inSight();
      }, window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : TICK_MS);
    }

    button.addEventListener('click', function () { set(button.getAttribute('aria-expanded') !== 'true'); });
    list.addEventListener('click', function (e) {
      var bin = e.target.closest('[data-forget]');
      if (bin) {
        // The row goes once the server has said so, and takes the keyboard with it.
        forget(+bin.getAttribute('data-forget'), function () {
          var held = MM.dom.focusStillIn(list);
          var still = MM.dom.moving();
          sync();
          still();
          if (held) input.focus({ preventScroll: true });
        });
        return;
      }
      var row = e.target.closest('.yo-pick-row');
      if (!row) return;
      // The one ticked already only shuts the list: a press to close it says nothing of the folder.
      if (row.getAttribute('aria-checked') === 'true') {
        set(false);
        button.focus({ preventScroll: true });
        return;
      }
      choose(row.hasAttribute('data-root') ? { root: +row.getAttribute('data-root') } : { path: row.getAttribute('data-path') });
    });
    list.addEventListener('keydown', function (e) {
      var by = { ArrowDown: 1, ArrowUp: -1 }[e.key];
      if (!by) return;
      e.preventDefault();
      var all = Array.prototype.slice.call(list.querySelectorAll('.yo-pick-row'));
      var next = all[(all.indexOf(document.activeElement) + by + all.length) % all.length];
      if (next) next.focus();
    });
    function refuse(message) {
      input.focus({ preventScroll: true });
      say(message);
    }

    /* The server looks for a folder that is new to the page, so a wrong one is said here and not
       at the save. */
    function look(path) {
      var text = input.value;
      function done() {
        looking = false;
        addButton.disabled = false;
        addButton.textContent = 'Add';
      }
      looking = true;
      addButton.disabled = true;
      addButton.innerHTML = '<span class="btn-spinner"></span>Add';
      MM.api.get('/api/engine/folder?path=' + encodeURIComponent(path)).then(function (got) {
        done();
        // Left, or typed over, while it was looked for.
        if (!el.isConnected || !F.library(id) || input.value !== text) return;
        if (got.found) choose({ path: path });
        else {
          refuse(got.found === null ? 'That disk didn’t answer, so mediaman can’t look for the folder. Try again.'
            : 'mediaman can’t find that folder. Check the path, and that it is there on the server.');
        }
      }, function () {
        done();
        refuse('mediaman didn’t answer. Try again.');
      });
    }

    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (looking) return;
      var read = typed(input.value, F.libs.rulesKind(F.library(id).kind));
      if (read.error) refuse(read.error);
      else if (read.root !== undefined) choose(read);
      else look(read.path);
    });
    input.addEventListener('input', function () { say(''); });
    /* What a press on the note ends with: the note drawn anew, and the keyboard on it or the row. */
    function redrawn() {
      drawn.state = null;
      sync();
      (about.querySelector('button') || button).focus({ preventScroll: true });
    }

    /* Has the server try to write to the folder once more. */
    function retry(rootId) {
      var path = F.libs.folder(F.library(id)).path;
      var failed = null;
      MM.api.post('/api/engine/roots/' + rootId + '/connected').catch(function (err) {
        failed = err;
      }).then(F.reload).then(function () {
        redrawn();
        // The server's reason alone: the note, drawn from the new read, says what can be done.
        if (failed) window.UIFeedback.error(MM.api.messageOf(failed, 'mediaman didn’t answer. Try again.'));
        else window.UIFeedback.success('mediaman uses ' + path + ' now.');
      });
    }

    about.addEventListener('click', function (e) {
      var pressed = e.target.closest('button');
      if (!pressed) return;
      pressed.disabled = true;
      if (pressed.hasAttribute('data-retry')) { retry(pressed.getAttribute('data-retry')); return; }
      if (pressed.hasAttribute('data-choose')) {
        pressed.innerHTML = '<span class="btn-spinner"></span>Choose it again';
        F.chooseAgain(id).then(redrawn);
        return;
      }
      var again = pressed;
      again.innerHTML = '<span class="btn-spinner"></span>Checking…';
      var before = F.data;
      F.reload().then(function () {
        var entry = F.library(id);
        if (!entry) return;
        var at = F.libs.folder(entry);
        if (at && at.root && F.data !== before && at.root.exists && at.root.away) window.UIFeedback.error(at.path + ' still isn’t connected');
        else if (at && at.root) F.checked(F.data !== before, at.path, at.root.exists);
        drawn.state = null;
        sync();
      });
    });

    sync();
    if (open) set(true, true);
    return {
      el: el,
      sync: sync,
      // Off, the chooser is put away and what is wrong with the folder is still told.
      picker: function (on) {
        if (!on) set(false, true);
        button.hidden = !on;
        fold.hidden = !on;
      },
      refused: function (message) {
        set(true, true); // whole at once, so that the message has its place
        say(message);
      }
    };
  }

  F.checks.push(function (draft) {
    var lost = draft.libraries.filter(function (l) {
      var was = F.saved.libraries.filter(function (s) { return s.plex_library_id === l.plex_library_id; })[0];
      return !l.root_folder_id && !l.new_folder && (!was || !!was.root_folder_id);
    })[0];
    return lost ? { message: 'Choose a folder for ' + F.libraryName(lost.plex_library_id) + ' first.', at: { library: String(lost.plex_library_id) } } : null;
  });

  F.folders = { typed: typed, forget: forget, wrong: function (root) { return !!state(root, false); } };
  F.folderBlock = folderBlock;
})();
