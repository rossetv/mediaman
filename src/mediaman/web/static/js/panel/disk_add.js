/* Adding a disk: which one, what mediaman sets up, and how far it has got. The server sets up by
   itself and says which disks it is setting up; the tab remembers only the one on show.

   MM.panel.diskAdd.share(id) takes a disk in use to step 2, to be used for every library, and
   open(d) picks a disk being set up before a link to step 2 is followed.

   Needs core/api.js, core/dom.js, core/reauth.js, panel/parts.js and panel/disks.js. */
(function () {
  'use strict';

  var MM = window.MM;
  var D = document;
  var el = MM.dom.el;
  var icon = MM.dom.icon;
  var root = D.querySelector('[data-you-group="disk"] [data-dk="add"]');
  if (!root) return;

  var POLL_MS = 2000;
  var PICK = 'mm-disk-pick';
  var STEPS = ['folders', 'plex', 'nzbget'];
  var KIND_WORDS = { movie: 'films', tv: 'TV', anime: 'anime' };
  var NOT_HERE = 'Not here? Where mediaman runs, add a line like this under volumes, with the folder above your ' +
    'media disks on both sides, keep the lines already there, and restart it. That folder should hold media disks only.';
  var VOLUME_LINE = '- /disks:/disks:rslave';
  var BUSY_WORDS = {
    nzbget_busy: 'NZBGet is downloading. This goes on once it is done.',
    nzbget_paused: 'NZBGet’s unpacking or folder scan is paused. Resume it in NZBGet, and this goes on.',
    plex_silent: 'Plex isn’t answering. This goes on once it does.',
    plex_waiting: 'Plex hasn’t taken the folder yet. mediaman tries again.',
  };
  var REFUSED = {
    name_taken: 'Another disk has that name.',
    bad_name: 'Give the disk a name.',
    bad_path: 'Give the whole path, as Plex has it.',
    not_listed: 'mediaman doesn’t see that disk any more.',
    read_only: 'mediaman can’t write to it. Check the permissions of the disk.',
    one_folder: 'mediaman sees only one folder of it. Give mediaman the folder above your media disks.',
    accent: 'Its path has a special character, which NZBGet’s settings can’t take. Rename the folder.',
    plex_silent: 'Plex isn’t answering. Try again once it does.',
  };

  var at = null; // the address on show, one of ours
  var found = null; // the last answer of the candidates
  var lost = ''; // why that answer did not come
  var setup = null; // the last answer of the disk's setup
  var timer = null;
  var turn = 0; // counts each show, so an answer for an earlier one is dropped
  var refused = null; // {code, folders, line, words} of the last press
  var typed = ''; // where Plex sees it, as typed
  var sending = false;
  var droppable = false; // the disk on show was never in use, so it need not be added
  var mark = '';

  /* ── The disk on show ── */

  // {path, disk_id, name} while it is being picked; {adding: its id, ...} once it is being set up.
  function recall() {
    try { return JSON.parse(window.sessionStorage.getItem(PICK)); } catch (e) { return null; }
  }

  function remember(value) {
    try {
      if (value === null) window.sessionStorage.removeItem(PICK);
      else window.sessionStorage.setItem(PICK, JSON.stringify(value));
    } catch (e) { /* only a reload loses it */ }
  }

  function settingUp() { var pool = MM.panel.disks.pool(); return (pool && pool.adding) || []; }

  function record(d) { return { adding: d.id, name: d.name, path: d.path, total: d.total, free: d.free }; }

  /* ── Words ── */

  function size(n) { return MM.panel.disks.size(n).replace(/ /g, '\u00a0'); }
  function joined(names) { return MM.panel.disks.joined(names); }

  function kindWords(kinds) {
    return ['movie', 'tv', 'anime'].filter(function (k) { return kinds.indexOf(k) !== -1; })
      .map(function (k) { return KIND_WORDS[k]; });
  }

  function roomWords(d) { return size(d.free) + ' free of ' + size(d.total); }

  function whyWords(d) {
    if (d.why_not === 'read_only') return 'mediaman can’t write to it. Check the permissions of ' + d.path + '.';
    if (d.why_not === 'accent') return REFUSED.accent;
    var held = kindWords(d.holds || []);
    return 'mediaman sees only ' + (held.length === 1 ? 'its ' + held[0] + ' folder' : 'one folder of it') +
      '. Give mediaman the folder above your media disks, as said below.';
  }

  /* ── Parts ── */

  function lead(title, words) {
    return el('div', 'gl-lead', [el('h3', null, title), words && el('p', null, words)]);
  }

  function spin(words) {
    return el('p', 'gl-note ad-wait', [el('i', 'gl-spin', null, { 'aria-hidden': 'true' }), words], { role: 'status' });
  }

  function row(label, sub, control) {
    return el('div', 'setg-row', [
      el('div', null, [el('div', 'setg-row-lbl', label), sub && el('div', 'setg-row-sub', sub)]),
      el('div', null, control || null),
    ]);
  }

  function press(label, key, main, then) {
    var b = el('button', 'gl-btn' + (main ? ' gl-btn--main' : ''), label, { type: 'button', 'data-k': key, 'data-changes': '' });
    b.addEventListener('click', function () { if (b.getAttribute('aria-disabled') !== 'true') then(b); });
    return b;
  }

  function foot(kids) { return el('div', 'ad-foot', kids); }

  function field(label, value, key, extra) {
    return el('input', 'inp ad-name', null, Object.assign(
      { type: 'text', 'aria-label': label, value: value, 'data-k': key, autocomplete: 'off', spellcheck: 'false' }, extra || {}));
  }

  var SIGNS = { done: ['i-check', 'Done', ' is-ok'], failed: ['i-triangle-exclamation', 'Failed', ' gl-amber'] };

  function sign(state) {
    if (!state) return null;
    if (state === 'doing') return el('span', 'ad-st', el('i', 'gl-spin', null, { 'aria-hidden': 'true' }), { role: 'img', 'aria-label': 'Working' });
    var s = SIGNS[state];
    return el('span', 'ad-st' + s[2], icon(s[0]), { role: 'img', 'aria-label': s[1] });
  }

  // The three rows, each with its sign and, where a step waits, what it waits for.
  function stepRows(disk, states) {
    var libraries = disk.libraries || [];
    var words = kindWords(libraries.map(function (l) { return l.kind; }));
    var titles = libraries.map(function (l) { return l.name; });
    var rows = {
      folders: ['Folders for ' + (joined(words) || 'your libraries'), 'What is on the disk already stays as it is. ' +
        'On a disk you add again, of a title you now have twice the better copy stays; the other is deleted a day later.'],
      plex: ['Plex', 'Adds the folders to ' + (joined(titles) || 'your libraries') + '.'],
      nzbget: ['NZBGet', 'Downloads for this disk finish on it.'],
    };
    return el('div', 'gl-group', STEPS.map(function (step) {
      var s = states[step] || {};
      return row(rows[step][0], (s.sign === 'doing' && BUSY_WORDS[s.code]) || rows[step][1], sign(s.sign));
    }));
  }

  // The first step that is not done spins or says it failed; those after it wait their turn.
  function signs() {
    var out = {};
    var running = true;
    STEPS.forEach(function (name) {
      var step = (setup && setup.steps && setup.steps[name]) || { state: 'todo' };
      var shown = step.state === 'done' || (setup && setup.ready) ? 'done'
        : running ? (step.state === 'failed' ? 'failed' : 'doing') : null;
      if (shown !== 'done') running = false;
      out[name] = { sign: shown, code: step.code };
    });
    return out;
  }

  function failedStep() {
    var steps = (setup && setup.steps) || {};
    var name = STEPS.filter(function (s) { return steps[s] && steps[s].state === 'failed'; })[0];
    return name ? steps[name] : null;
  }

  /* *closed*: {folders, line, words}; the server has no line where no folder is named or one
     cannot stand in it. */
  function noLeaveNote(disk, closed) {
    var folders = closed.folders || [];
    var text = closed.line ? 'Where mediaman runs, add this line, in place of the one of that name if there is one, and restart it.'
      : folders.length ? 'Where mediaman runs, add its folders to MEDIAMAN_DELETE_ROOTS and restart it: ' + folders.join(', ') + '.'
        : closed.words;
    var note = MM.parts.note({ title: 'mediaman may not delete on ' + disk.name, text: text });
    if (closed.line) note.appendChild(MM.panel.disks.line(closed.line));
    return note;
  }

  function failNote(disk, step) {
    var code = step.code;
    var said = step.said;
    if (code === 'no_leave') return noLeaveNote(disk, { folders: step.folders, line: step.line, words: said });
    var title = 'mediaman couldn’t set up ' + disk.name;
    var text = said || 'Something went wrong. Try again.';
    if (code === 'plex_cannot_find') {
      title = 'Plex can’t find ' + disk.name;
      // The server names the path it tried, which may be one somebody typed.
      text = said || (disk.path ? 'Plex has no folder ' + disk.path : 'Plex can’t see its folder') +
        '. It may know the disk by another path.';
    } else if (code === 'plex_silent') {
      title = 'Plex isn’t answering';
      text = 'Try again once it does.';
    } else if (String(code).indexOf('nzbget_') === 0) {
      title = code === 'nzbget_cannot_find' ? 'NZBGet can’t find ' + disk.name : 'NZBGet couldn’t be set up';
      text = code === 'nzbget_busy' ? BUSY_WORDS.nzbget_busy : said || 'Check NZBGet, then try again.';
    }
    return MM.parts.note({ title: title, text: text });
  }

  function alertLine(words) { return words ? el('p', 'gl-note gl-amber ad-refused', words, { role: 'alert' }) : null; }

  /* ── Drawing ── */

  function draw(key, nodes) {
    if (key === mark) return;
    mark = key;
    // A press that redraws its own button leaves the focus on the one now in its place.
    MM.panel.disks.redraw(root, nodes, '.ad-foot button');
  }

  function diskRow(d) {
    var held = d.disk_id !== null && d.disk_id !== undefined;
    var sub = d.why_not ? whyWords(d)
      : held ? 'Holds only ' + (joined(kindWords(d.holds || [])) || 'its own libraries') + ' now' : d.path;
    var words = el('span', 'gl-row__t', [d.name, el('small', d.why_not ? 'gl-amber' : null, sub)]);
    var value = el('span', 'gl-row__v', d.why_not ? size(d.total) : roomWords(d));
    if (d.why_not) return el('div', 'gl-row is-not', [words, value]);
    var b = el('button', 'gl-row', [words, value, icon('i-chevron-right')],
      { type: 'button', 'data-k': 'disk ' + d.path, 'data-you-go': 'storage/add/what' });
    b.addEventListener('click', function () {
      remember({ path: d.path, disk_id: held ? d.disk_id : null });
    });
    return b;
  }

  // A disk being set up is not among the candidates, so it keeps a row of its own.
  function pendingRow(d) {
    var b = el('button', 'gl-row', [
      el('span', 'gl-row__t', [d.name, el('small', null, 'Being set up')]), icon('i-chevron-right'),
    ], { type: 'button', 'data-k': 'adding ' + d.id, 'data-you-go': 'storage/add/what' });
    b.addEventListener('click', function () { remember(record(d)); });
    return b;
  }

  function drawList() {
    var head = lead('Which disk?', 'These are the ones mediaman can see and does not use yet.');
    if (!found) {
      return draw('list wait ' + lost, lost
        ? [head, alertLine(lost), foot([press('Try again', 'retry', true, function () { lost = ''; drawList(); look(); })])]
        : [head, spin('Looking for disks…')]);
    }
    var rows = settingUp().map(pendingRow).concat(found.disks.map(diskRow));
    draw(JSON.stringify(['list', found, settingUp()]), [
      head,
      rows.length ? el('div', 'gl-group', rows) : el('p', 'gl-note', 'mediaman sees no disk it does not use.'),
      el('p', 'gl-note', NOT_HERE),
      MM.panel.disks.line(VOLUME_LINE),
    ]);
  }

  function candidate(pick) {
    var shared = pick.disk_id !== null && pick.disk_id !== undefined;
    return found && found.disks.filter(function (d) {
      return shared ? d.disk_id === pick.disk_id : d.path === pick.path && (d.disk_id === null || d.disk_id === undefined);
    })[0];
  }

  function drawWhat(pick, d) {
    var share = d.disk_id !== null && d.disk_id !== undefined;
    var closed = d.no_leave && d.no_leave.length ? { folders: d.no_leave, line: d.delete_line } : null;
    var leave = closed || (refused && refused.code === 'no_leave' ? refused : null);
    var name = pick.name !== undefined ? pick.name : d.name;
    var shown = { name: name || d.name, path: d.path, libraries: found.libraries };
    var input = !share && field('Name', name, 'name', { maxlength: '64' });
    if (input) {
      input.addEventListener('input', function () {
        pick.name = input.value;
        remember(pick);
      });
    }
    var label = share ? 'Use it for everything' : 'Add this disk';
    var button = leave
      ? press('Look again', 'add', false, function (b) {
        var done = MM.parts.wait(b, 'Looking…');
        refused = null;
        look().then(done);
      })
      : press(label, 'add', true, function (b) { send(pick, d, b); });
    if (input) {
      input.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); button.click(); }
      });
    }
    draw(JSON.stringify(['what', d, found.libraries, refused]), [
      leave && noLeaveNote(shown, leave),
      lead(d.name, roomWords(d)),
      input && el('div', 'gl-group', row('Name', null, input)),
      el('h3', 'gl-title', 'What mediaman sets up'),
      stepRows(shown, leave ? { folders: { sign: 'failed' } } : {}),
      refused && !leave ? alertLine(refused.words) : null,
      foot([button]),
    ]);
  }

  function drawProgress(adding) {
    var libraries = (found && found.libraries) || adding.libraries;
    var disk = { name: adding.name, path: adding.path, libraries: libraries };
    var done = at === 'storage/add/ready';
    var fail = !done && failedStep();
    var cannotFind = fail && fail.code === 'plex_cannot_find';
    var where = cannotFind && field('Where Plex sees it', typed, 'where');
    if (where) where.addEventListener('input', function () { typed = where.value; });
    var button;
    if (done) {
      button = press('Done', 'done', true, function () { MM.panel.diskActions.toSpace(); });
      button.removeAttribute('data-changes');
    } else if (fail) {
      button = press('Try again', 'retry', true, function (b) { retry(adding, b); });
      if (where) {
        where.addEventListener('keydown', function (e) {
          if (e.key === 'Enter') { e.preventDefault(); button.click(); }
        });
      }
    } else {
      button = el('button', 'gl-btn gl-btn--main', null, { type: 'button', 'data-k': 'busy' });
      MM.parts.wait(button, 'Adding…');
    }
    draw(JSON.stringify(['progress', at, adding.adding, libraries, setup, refused, droppable]), [
      fail && failNote(disk, fail),
      done ? lead(adding.name + ' is ready', 'New titles can go there from now on. There is nothing else to do.')
        // No total: the server could not read it just now.
        : lead(adding.name, adding.total ? roomWords(adding) : adding.total === 0 ? 'Can’t be read right now' : ''),
      where && el('div', 'gl-group', row('Where Plex sees it', 'As you would type it in Plex.', where)),
      el('h3', 'gl-title', done ? 'Set up' : 'Setting up'),
      stepRows(disk, done ? { folders: { sign: 'done' }, plex: { sign: 'done' }, nzbget: { sign: 'done' } } : signs()),
      refused ? alertLine(refused.words) : null,
      foot([button]),
      !done && droppable && foot([press('Don’t add it', 'drop', false, function (b) { drop(adding, b); })]),
    ].filter(Boolean));
  }

  /* ── Asking ── */

  function onShow() { return at !== null && MM.you.shown('disk'); }

  function go(place) {
    var mine = turn;
    setTimeout(function () { if (mine === turn && onShow()) MM.you.go(place, { replace: true }); }, 0);
  }

  function look() {
    var mine = turn;
    return MM.api.get('/api/disks/candidates').then(function (data) {
      if (mine !== turn) return;
      found = data;
      lost = '';
      show();
    }, function (err) {
      if (mine !== turn) return;
      found = null;
      lost = MM.api.messageOf(err, 'Couldn’t look for disks.');
      show();
    });
  }

  function poll() {
    clearTimeout(timer);
    var mine = turn;
    var adding = recall();
    if (!adding || !adding.adding || adding.done) return;
    MM.api.get('/api/disks/' + adding.adding + '/setup').then(function (data) {
      if (mine !== turn || sending) return;
      setup = data;
      droppable = data.can_cancel;
      if (data.ready) {
        refused = null;
        adding.done = true;
        remember(adding);
        MM.panel.disks.again();
        return go('storage/add/ready');
      }
      show();
      if (!failedStep()) later();
    }, function (err) {
      if (mine !== turn || sending) return;
      if (err && err.status === 404) {
        remember(null);
        return go('storage/add');
      }
      later();
    });
  }

  function later() {
    clearTimeout(timer);
    var mine = turn;
    timer = setTimeout(MM.api.poll(function () {
      if (mine !== turn || !onShow()) return;
      if (D.hidden) return later();
      poll();
    }), POLL_MS);
  }

  function refusal(err, fallback) {
    var code = err && err.error;
    var data = (err && err.data) || {};
    return {
      code: code,
      folders: data.folders,
      line: data.line,
      words: REFUSED[code] || MM.api.messageOf(err, fallback),
    };
  }

  function post(path, body, what) {
    return MM.reauth.run(function () { return MM.api.post(path, body); }, { what: what });
  }

  function send(pick, d, button) {
    if (sending) return;
    var share = d.disk_id !== null && d.disk_id !== undefined;
    var name = (share ? d.name : pick.name !== undefined ? pick.name : d.name).trim();
    if (!name) {
      refused = refusal({ error: 'bad_name' });
      return show();
    }
    sending = true;
    var done = MM.parts.wait(button, 'Adding…');
    var mine = turn;
    var libraries = found.libraries;
    var sent = share ? post('/api/disks/' + d.disk_id + '/share', undefined, 'use this disk for everything')
      : post('/api/disks', { path: d.path, name: name }, 'add a disk');
    sent.then(function (data) {
      sending = false;
      done();
      remember({
        adding: share ? d.disk_id : data.id, name: name, path: d.path, total: d.total, free: d.free, libraries: libraries,
      });
      MM.panel.disks.again();
      if (mine !== turn) return;
      refused = null;
      setup = null;
      typed = '';
      show();
      poll();
    }, function (err) {
      sending = false;
      done();
      if (mine !== turn || (err && err.error === 'reauth_cancelled')) return;
      refused = refusal(err, 'Couldn’t add the disk. Try again.');
      show();
    });
  }

  function retry(adding, button) {
    if (sending) return;
    sending = true;
    var done = MM.parts.wait(button, 'Trying…');
    var mine = turn;
    var path = typed.trim();
    post('/api/disks/' + adding.adding + '/setup', path ? { plex_path: path } : {}, 'try setting up the disk again').then(function () {
      sending = false;
      done();
      if (mine !== turn) return;
      refused = null;
      setup = null;
      show();
      poll();
    }, function (err) {
      sending = false;
      done();
      if (mine !== turn || (err && err.error === 'reauth_cancelled')) return;
      refused = refusal(err, 'Couldn’t try again. Try again.');
      // Still no leave: the note is told as the step's own is.
      if (refused.code === 'no_leave' && failedStep()) {
        failedStep().folders = refused.folders;
        failedStep().line = refused.line;
        failedStep().code = 'no_leave';
        refused = null;
      }
      show();
    });
  }

  function drop(adding, button) {
    if (sending) return;
    sending = true;
    clearTimeout(timer);
    var done = MM.parts.wait(button, 'Removing…');
    var mine = turn;
    var target = '/api/disks/' + adding.adding;
    MM.reauth.run(function () { return MM.api.delete(target); }, { what: 'not add a disk' }).then(function () {
      sending = false;
      done();
      MM.parts.say(adding.name + ' was not added');
      var stay = mine !== turn;
      if (!stay) {
        remember(null);
        leave();
      }
      MM.panel.disks.again();
      if (!stay) MM.panel.diskActions.toSpace();
    }, function (err) {
      sending = false;
      done();
      if (mine !== turn || (err && err.error === 'reauth_cancelled')) return;
      refused = refusal(err, 'Couldn’t stop adding the disk. Try again.');
      show();
      poll();
    });
  }

  /* ── The page ── */

  function show() {
    if (at === 'storage/add') return drawList();
    var pick = recall();
    if (at === 'storage/add/ready') {
      if (pick && pick.done) return drawProgress(pick);
      return go(pick && pick.adding ? 'storage/add/what' : 'storage/add');
    }
    if (pick && pick.done) return go('storage/add/ready');
    if (pick && pick.adding) return drawProgress(pick);
    if (pick) {
      if (!found) return draw('what wait ' + lost, lost
        ? [alertLine(lost), foot([press('Try again', 'retry', true, function () { lost = ''; show(); look(); })])]
        : [spin('Looking…')]);
      var d = candidate(pick);
      if (d && !d.why_not) return drawWhat(pick, d);
      remember(null);
      return go('storage/add');
    }
    // Opened with nothing picked: the disk the server is setting up, if there is one.
    if (!MM.panel.disks.pool()) return draw('what wait', [spin('Looking…')]);
    if (!settingUp().length) return go('storage/add');
    remember(record(settingUp()[0]));
    drawProgress(recall());
    poll();
  }

  function leave() {
    at = null;
    turn += 1;
    clearTimeout(timer);
  }

  D.addEventListener('mm:you-shown', function (e) {
    if (e.detail.group !== 'disk') return;
    var path = e.detail.path;
    if (path !== 'storage/add' && path !== 'storage/add/what' && path !== 'storage/add/ready') return leave();
    at = path;
    turn += 1;
    clearTimeout(timer);
    refused = null;
    sending = false;
    typed = '';
    setup = null;
    droppable = false;
    // What was drawn stands until the newer answer is in.
    if (lost) found = null;
    lost = '';
    show();
    look();
    MM.panel.disks.read();
    if (path === 'storage/add/what') poll();
  });
  D.addEventListener('mm:pool-read', function () { if (at !== null) show(); });
  D.addEventListener('mm:you-hidden', function (e) { if (e.detail.group === 'disk') leave(); });

  MM.panel.diskAdd = {
    // The disk whose steps the next visit to step 2 shows.
    open: function (d) { remember(record(d)); },
    share: function (id) {
      remember({ disk_id: id });
      MM.you.go('storage/add/what');
    },
  };
})();
