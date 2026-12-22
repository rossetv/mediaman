/**
 * settings/engine_media.js — the Media management section: the engine's root folders, the
 * download client's path mappings, the fixed file names, the numbering conflicts, and the files
 * that are another show's of the same name.
 *
 * Each form saves on its own through /api/engine; every field sits in an .inline-form or a
 * .tv-list, which the save bar leaves alone. The module starts itself as its script loads and
 * reads its lists each time the section is shown. What the server says of a path or a series
 * is only ever set as text.
 *
 * Cross-module dependencies:
 *   MM.api, MM.reauth, MM.dom (el, icon), MM.settings.rows, window.UIFeedback
 *
 * Exposes:
 *   MM.settings.engineMedia.acceptBody(episode, season, number)  — the accept's body, or a refusal
 *   MM.settings.engineMedia.sxe(season, episode)
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};
  if (MM.settings.engineMedia) return;

  var KINDS = [['movie', 'Movies'], ['tv', 'TV'], ['anime', 'Anime']];
  // How many shows, and how many episodes of one, are drawn at a time.
  var SHOW_PART = 10, EPISODE_PART = 20;

  function pad(n) { return (n < 10 ? '0' : '') + n; }

  // What the password sheet says when a change to the path mappings asks for it.
  var REAUTH_WORDS = { descText: 'Confirm your password to change where downloads are found.' };

  function sxe(season, episode) { return 'S' + pad(season) + 'E' + pad(episode); }

  // The server's reasons are lower-case phrases; on the page they stand as sentences.
  function sentence(text) {
    text = String(text || '').trim();
    if (!text) return '';
    text = text.charAt(0).toUpperCase() + text.slice(1);
    return /[.!?]$/.test(text) ? text : text + '.';
  }

  function sourceDiffers(ep) {
    return ep.source_season != null && ep.source_episode != null &&
      (ep.source_season !== ep.season_number || ep.source_episode !== ep.episode_number);
  }

  // The body of an accept: none settles the episode where it is; a move gives both numbers.
  // With season and number left out, the source's numbers are taken where they differ.
  function acceptBody(ep, season, number) {
    if (season === undefined && number === undefined) {
      return sourceDiffers(ep) ? { body: { season_number: ep.source_season, episode_number: ep.source_episode } } : { body: null };
    }
    var s = String(season == null ? '' : season).trim(), e = String(number == null ? '' : number).trim();
    if (!/^\d+$/.test(s) || !/^\d+$/.test(e) || Number(e) < 1) {
      return { error: 'Give a season of 0 or more and an episode of 1 or more.' };
    }
    return { body: { season_number: Number(s), episode_number: Number(e) } };
  }

  /* ── small parts ── */

  var el = function (tag, cls, content, attrs) { return MM.dom.el(tag, cls, content, attrs); };
  var uid = 0;
  function nextId() { return 'engm-m' + (++uid); }

  function button(text, kind, press) {
    var b = el('button', 'btn btn--' + kind + ' btn--sm', text);
    b.type = 'button';
    b.addEventListener('click', press);
    return b;
  }

  function iconButton(icon, tip, kind, press) {
    var b = button('', kind, press);
    b.classList.add('btn--icon');
    b.setAttribute('title', tip);
    b.appendChild(MM.dom.icon(icon));
    return b;
  }

  function setBusy(b, text) {
    b.setAttribute('aria-disabled', text ? 'true' : 'false');
    if (text) { b.dataset.label = b.textContent; b.textContent = text; }
    else if (b.dataset.label) b.textContent = b.dataset.label;
  }

  function isBusy(b) { return b.getAttribute('aria-disabled') === 'true'; }

  function field(label, control, sub) {
    var id = control.id || (control.id = nextId());
    var lbl = el('label', 'fld-lbl', label);
    lbl.setAttribute('for', id);
    var box = el('div', 'fld', [lbl, control]);
    if (sub) {
      var note = el('div', 'fld-sub', sub, { id: id + '-sub' });
      control.setAttribute('aria-describedby', note.id);
      box.appendChild(note);
    }
    return box;
  }

  function select(options, value) {
    var s = el('select', 'inp inp--fluid');
    options.forEach(function (o) {
      var opt = el('option', '', o[1]);
      opt.value = o[0];
      s.appendChild(opt);
    });
    s.value = value;
    return s;
  }

  function input(type, value, attrs) {
    var i = el('input', 'inp inp--fluid', null, attrs);
    i.type = type;
    i.value = value == null ? '' : String(value);
    i.autocomplete = 'off';
    i.spellcheck = false;
    return i;
  }

  function errLine() {
    var p = el('p', 'inline-form-msg err');
    p.setAttribute('role', 'alert');
    return p;
  }

  function empty(head, words) { return el('div', 'tv-empty', [el('b', '', head), words]); }

  // Asks under a row before it goes; a refusal is said in its place.
  function ask(li, opener, words, yesLabel, run) {
    var shown = li.querySelector('.tv-sure');
    if (shown) { shown.querySelector('.btn--ghost').focus(); return; }
    // Only one row asks at a time; one whose removal is under way is left to finish.
    Array.prototype.forEach.call(document.querySelectorAll('.tv-sure'), function (other) {
      if (other.parentNode !== li && !other.querySelector('.btn--danger[aria-disabled="true"]')) other.remove();
    });
    var sure = el('div', 'tv-sure', null, { role: 'alertdialog', 'aria-label': words });
    var yes = button(yesLabel, 'danger', go);
    var no = button('Cancel', 'ghost', cancel);
    var status = el('p', 'tv-err');
    status.setAttribute('role', 'alert');
    sure.appendChild(el('p', '', words));
    sure.appendChild(el('div', '', [no, yes]));
    sure.appendChild(status);
    function cancel() { sure.remove(); opener.focus(); }
    function go() {
      if (isBusy(yes)) return;
      setBusy(yes, 'Removing…');
      status.textContent = '';
      run().catch(function (err) {
        setBusy(yes, '');
        if (err && err.error === 'reauth_cancelled') return;
        status.textContent = err.words || MM.api.messageOf(err, 'Couldn’t remove it. Try again.');
      });
    }
    sure.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { e.preventDefault(); cancel(); }
    });
    li.appendChild(sure);
    no.focus();
  }

  // An Add button that folds its form open under the card's header, and shut again.
  function adder(btnId, foldId, holderId, makeForm) {
    var btn = document.getElementById(btnId);
    var fold = document.getElementById(foldId);
    var holder = document.getElementById(holderId);
    if (!btn || !fold || btn.dataset.bound) return;
    btn.dataset.bound = '1';
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-controls', foldId);
    btn.addEventListener('click', function () {
      if (MM.settings.rows.isOpen(fold)) {
        var open = fold.querySelector('.engm-form');
        if (open) open.firstFocus.focus();
        return;
      }
      var form = makeForm(function () {
        btn.setAttribute('aria-expanded', 'false');
        btn.focus({ preventScroll: true });
        MM.settings.rows.close(fold, function () { holder.replaceChildren(); });
      });
      holder.replaceChildren(form);
      btn.setAttribute('aria-expanded', 'true');
      MM.settings.rows.openInView(fold);
      if (form.firstFocus) form.firstFocus.focus({ preventScroll: true });
    });
  }

  function openForm(fold) { return MM.settings.rows.isOpen(document.getElementById(fold)); }

  /* ── root folders ── */

  // opened: how many episodes each unfolded show has drawn, by series id.
  var state = { roots: [], mappings: [], clients: [], episodes: [], others: [], othersShown: EPISODE_PART, opened: {}, shows: SHOW_PART, notes: {} };
  var wraps = {};

  function rootForm(done) {
    var form = el('form', 'inline-form engm-form');
    form.noValidate = true;
    form.setAttribute('aria-label', 'New root folder');
    var kind = select(KINDS, 'movie');
    var path = input('text', '', { maxlength: '4096', placeholder: '/media/movies', class: 'inp inp--fluid inp--mono' });
    var status = errLine();
    var save = el('button', 'btn btn--primary btn--sm', 'Add folder');
    save.type = 'submit';
    form.appendChild(el('div', 'fld-row engm-row-path', [
      field('For', kind), field('Folder', path, 'The full path, as mediaman sees it.'),
    ]));
    form.appendChild(el('div', 'inline-form-actions', [button('Cancel', 'ghost', done), save, status]));
    form.addEventListener('keydown', function (e) { if (e.key === 'Escape') { e.preventDefault(); done(); } });
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (isBusy(save)) return;
      var p = path.value.trim();
      path.removeAttribute('aria-invalid');
      if (p.charAt(0) !== '/') {
        status.textContent = 'Give the full path, starting with /.';
        path.setAttribute('aria-invalid', 'true');
        path.focus();
        return;
      }
      setBusy(save, 'Adding…');
      status.textContent = '';
      MM.api.post('/api/engine/roots', { kind: kind.value, path: p }).then(function (got) {
        setBusy(save, '');
        state.roots.push(got.root);
        drawRoots();
        window.UIFeedback.success('The folder is added.');
        done();
      }, function (err) {
        setBusy(save, '');
        status.textContent = MM.api.messageOf(err, 'Couldn’t add the folder. Try again.');
        path.setAttribute('aria-invalid', 'true');
        path.focus();
      });
    });
    form.firstFocus = kind;
    return form;
  }

  function rootRow(root) {
    var li = el('li', 'tv-li');
    var sum = root.exists ? null : el('div', 'engm-sum is-warn', 'This folder can’t be found. Check the disk is mounted.');
    var txt = el('div', 'tv-txt', [el('div', 'engm-title', el('span', 'tv-lbl engm-path', root.path)), sum]);
    var del = iconButton('i-trash-can', 'Remove', 'danger', function () {
      ask(li, del, 'Remove ' + root.path + '? What is in it stays; nothing new is put there.', 'Remove folder', function () {
        return MM.api.delete('/api/engine/roots/' + root.id).catch(function (err) {
          if (err.error === 'not_found') return;
          if (err.error === 'in_use') err.words = MM.api.messageOf(err, '') + ' Give it another folder first.';
          throw err;
        }).then(function () {
          state.roots = state.roots.filter(function (r) { return r.id !== root.id; });
          MM.settings.rows.leave(li, {
            focusSelector: '.tv-acts .btn--danger', fallback: wraps.roots,
            done: function () {
              if (!state.roots.some(function (r) { return r.kind === root.kind; })) drawRoots();
            },
          });
          window.UIFeedback.success('The folder is removed.');
        });
      });
    });
    del.setAttribute('aria-label', 'Remove ' + root.path);
    li.appendChild(el('div', 'tv-in', [el('span', 'tv-ico', MM.dom.icon('i-folder-tree')), txt, el('div', 'tv-acts', del)]));
    return li;
  }

  function drawRoots() {
    var held = wraps.roots.contains(document.activeElement) && document.activeElement !== wraps.roots;
    var parts = KINDS.map(function (k) {
      var mine = state.roots.filter(function (r) { return r.kind === k[0]; });
      var head = el('h4', 'engm-group', k[1]);
      if (!mine.length) return el('div', 'engm-kind', [head, el('div', 'fld-sub engm-none', 'No folder yet.')]);
      var ul = el('ul', 'tv-list');
      mine.forEach(function (r) { ul.appendChild(rootRow(r)); });
      return el('div', 'engm-kind', [head, ul]);
    });
    wraps.roots.replaceChildren.apply(wraps.roots, parts);
    if (held) wraps.roots.focus({ preventScroll: true });
  }

  /* ── path mappings ── */

  function clientName(id) {
    for (var i = 0; i < state.clients.length; i++) if (state.clients[i].id === id) return state.clients[i].name;
    return 'A download client';
  }

  function mappingForm(done) {
    var form = el('form', 'inline-form engm-form');
    form.noValidate = true;
    form.setAttribute('aria-label', 'New path mapping');
    if (!state.clients.length) {
      form.appendChild(el('p', 'fld-sub', 'Add a download client first: a mapping belongs to one.'));
      var close = button('Close', 'ghost', done);
      form.appendChild(el('div', 'inline-form-actions', close));
      form.firstFocus = close;
      return form;
    }
    var client = select(state.clients.map(function (c) { return [String(c.id), c.name]; }), String(state.clients[0].id));
    var remote = input('text', '', { maxlength: '4096', placeholder: '/downloads/complete', class: 'inp inp--fluid inp--mono' });
    var local = input('text', '', { maxlength: '4096', placeholder: '/data/downloads/complete', class: 'inp inp--fluid inp--mono' });
    var status = errLine();
    var save = el('button', 'btn btn--primary btn--sm', 'Add mapping');
    save.type = 'submit';
    form.appendChild(el('div', 'fld-row fld-row--full', [field('Download client', client)]));
    form.appendChild(el('div', 'fld-row', [
      field('Path the client gives', remote), field('Same folder here', local, 'The full path, as mediaman sees it.'),
    ]));
    form.appendChild(el('div', 'inline-form-actions', [button('Cancel', 'ghost', done), save, status]));
    form.addEventListener('keydown', function (e) { if (e.key === 'Escape') { e.preventDefault(); done(); } });
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (isBusy(save)) return;
      var r = remote.value.trim(), l = local.value.trim();
      remote.removeAttribute('aria-invalid');
      local.removeAttribute('aria-invalid');
      if (!r) { status.textContent = 'Give the path the client gives.'; remote.setAttribute('aria-invalid', 'true'); remote.focus(); return; }
      if (l.charAt(0) !== '/') { status.textContent = 'Give the full local path, starting with /.'; local.setAttribute('aria-invalid', 'true'); local.focus(); return; }
      setBusy(save, 'Adding…');
      status.textContent = '';
      // Adding one moves where finished downloads are read from, so it needs a recent password check.
      MM.reauth.run(function () {
        return MM.api.post('/api/engine/path-mappings', { client_id: Number(client.value), remote_prefix: r, local_prefix: l });
      }, REAUTH_WORDS).then(function (got) {
        setBusy(save, '');
        state.mappings.push(got.mapping);
        drawMappings();
        window.UIFeedback.success('The mapping is added.');
        done();
      }, function (err) {
        setBusy(save, '');
        if (err && err.error === 'reauth_cancelled') return;
        status.textContent = MM.api.messageOf(err, 'Couldn’t add the mapping. Try again.');
      });
    });
    form.firstFocus = client;
    return form;
  }

  function mappingRow(m) {
    var li = el('li', 'tv-li');
    var line = el('div', 'engm-map', [
      el('span', 'engm-path', m.remote_prefix),
      el('span', 'engm-arrow', '→', { 'aria-hidden': 'true' }),
      el('span', 'sr-only', ' is found here at '),
      el('span', 'engm-path', m.local_prefix),
    ]);
    var txt = el('div', 'tv-txt', [line, el('div', 'engm-sum', clientName(m.client_id))]);
    var del = iconButton('i-trash-can', 'Remove', 'danger', function () {
      ask(li, del, 'Remove this mapping? Downloads at ' + m.remote_prefix + ' are looked for there again.', 'Remove mapping', function () {
        return MM.reauth.run(function () {
          return MM.api.delete('/api/engine/path-mappings/' + m.id);
        }, REAUTH_WORDS).catch(function (err) {
          if (err.error !== 'not_found') throw err;
        }).then(function () {
          state.mappings = state.mappings.filter(function (x) { return x.id !== m.id; });
          MM.settings.rows.leave(li, {
            focusSelector: '.tv-acts .btn--danger', fallback: wraps.mappings,
            done: function () { if (!state.mappings.length) drawMappings(); },
          });
          window.UIFeedback.success('The mapping is removed.');
        });
      });
    });
    del.setAttribute('aria-label', 'Remove the mapping of ' + m.remote_prefix);
    li.appendChild(el('div', 'tv-in', [el('span', 'tv-ico', MM.dom.icon('i-hard-drive')), txt, el('div', 'tv-acts', del)]));
    return li;
  }

  function drawMappings() {
    if (!state.mappings.length) {
      wraps.mappings.replaceChildren(empty('No mappings', 'None is needed while the client and mediaman see the same paths.'));
      return;
    }
    var ul = el('ul', 'tv-list');
    state.mappings.forEach(function (m) { ul.appendChild(mappingRow(m)); });
    wraps.mappings.replaceChildren(ul);
  }

  /* ── naming ── */

  function namingRow(label, format, example) {
    var right = el('div', 'engm-name', [el('code', 'engm-format', format)]);
    if (example) right.appendChild(el('div', 'setg-row-sub', ['For example ', el('span', 'engm-path', example)]));
    return el('div', 'setg-row engm-naming-row', [el('div', '', el('div', 'setg-row-lbl', label)), right]);
  }

  function drawNaming(n) {
    wraps.naming.replaceChildren(
      namingRow('Episodes', n.episode.format, n.episode.example),
      namingRow('Several episodes in one file', n.episode.multi_episode),
      namingRow('Specials folder', n.episode.specials_folder),
      namingRow('Movies', n.movie.format, n.movie.example)
    );
  }

  /* ── numbering conflicts ── */

  // The server's refusal names episodes by id; the person needs to know only what is in the way.
  function acceptRefusal(err, moved) {
    if (err.error === 'numbering_taken') {
      return moved ? 'Another episode of this series is at that number already.'
        : 'Another episode has this number. Move this one to another number.';
    }
    return MM.api.messageOf(err, 'Couldn’t settle it. Try again.');
  }

  function counted(n) { return n === 1 ? '1 episode' : n + ' episodes'; }

  // The flagged episodes as shows, in the order the server gives them.
  function shows() {
    var found = [], by = {};
    state.episodes.forEach(function (ep) {
      var show = by[ep.series_id];
      if (!show) {
        show = by[ep.series_id] = { id: ep.series_id, title: ep.series_title || 'A series', episodes: [] };
        found.push(show);
      }
      show.episodes.push(ep);
    });
    return found;
  }

  function episodesOf(id) { return state.episodes.filter(function (x) { return x.series_id === id; }); }

  function episodeRow(ep, settled) {
    var li = el('li', 'engm-ep');
    var here = sxe(ep.season_number, ep.episode_number);
    var reason = sentence(ep.reason);
    var theirs = sourceDiffers(ep) ? sxe(ep.source_season, ep.source_episode) : '';
    // Said once: a reason that names the source's number already tells it.
    if (theirs && reason.indexOf(theirs) === -1) reason += ' The source numbers it ' + theirs + '.';
    var what = el('span', 'engm-ep-what', here + (ep.title ? ' · ' + ep.title : ''));
    var status = el('p', 'tv-err');
    status.setAttribute('role', 'alert');
    var name = (ep.series_title || 'this series') + ' ' + here;
    function act(text, kind, label, press) {
      var b = button(text, kind, press);
      b.setAttribute('aria-label', label);
      return b;
    }
    var move = act('Move…', 'ghost', 'Move ' + name + ' to another number', openMove);
    var keep = act('Keep', theirs ? 'ghost' : 'secondary', 'Keep ' + name + ' at its number',
      function () { settle(keep, { body: null }); });
    var acts = [move, keep];
    if (theirs) {
      var take = act('Use ' + theirs, 'secondary', 'Use the source’s number for ' + name + ': ' + theirs,
        function () { settle(take, acceptBody(ep)); });
      acts.push(take);
    }
    li.appendChild(el('div', 'engm-ep-line', [
      el('div', 'engm-ep-txt', [what, el('span', 'engm-reason', reason)]),
      el('div', 'engm-review-acts', acts),
    ]));
    li.appendChild(status);

    function settle(btn, made, after) {
      if (isBusy(btn)) return Promise.resolve();
      setBusy(btn, 'Saving…');
      status.textContent = '';
      var url = '/api/engine/numbering-review/' + ep.episode_id + '/accept';
      var sent = made.body ? MM.api.post(url, made.body) : MM.api.post(url);
      return sent.catch(function (err) {
        // Settled already is what was asked for.
        if (err.error !== 'not_found') throw err;
      }).then(function () {
        state.episodes = state.episodes.filter(function (x) { return x.episode_id !== ep.episode_id; });
        MM.settings.rows.leave(li, {
          focusSelector: '.engm-review-acts .btn--secondary', fallback: wraps.review, done: settled,
        });
        window.UIFeedback.success(name + ' is settled.');
      }, function (err) {
        setBusy(btn, '');
        (after || status).textContent = acceptRefusal(err, !!made.body);
      });
    }

    function openMove() {
      var open = li.querySelector('.engm-form');
      if (open) { open.firstFocus.focus(); return; }
      var form = el('form', 'inline-form engm-form engm-move');
      form.noValidate = true;
      form.setAttribute('aria-label', 'Move ' + name);
      var to = theirs ? [ep.source_season, ep.source_episode] : [ep.season_number, ep.episode_number];
      var season = input('number', to[0], { min: '0', step: '1', inputmode: 'numeric' });
      var number = input('number', to[1], { min: '1', step: '1', inputmode: 'numeric' });
      var err = errLine();
      var save = el('button', 'btn btn--primary btn--sm', 'Move and accept');
      save.type = 'submit';
      function close() { form.remove(); move.setAttribute('aria-expanded', 'false'); move.focus(); }
      form.appendChild(el('div', 'fld-row', [field('Season', season), field('Episode', number)]));
      form.appendChild(el('div', 'inline-form-actions', [button('Cancel', 'ghost', close), save, err]));
      form.addEventListener('keydown', function (e) { if (e.key === 'Escape') { e.preventDefault(); close(); } });
      form.addEventListener('submit', function (e) {
        e.preventDefault();
        var made = acceptBody(ep, season.value, number.value);
        if (made.error) { err.textContent = made.error; season.focus(); return; }
        err.textContent = '';
        settle(save, made, err);
      });
      form.firstFocus = season;
      move.setAttribute('aria-expanded', 'true');
      li.insertBefore(form, status);
      season.focus();
    }
    return li;
  }

  // One show, folded: its episodes are drawn when it is opened, a part at a time.
  function showRow(show) {
    var li = el('li', 'tv-li engm-show');
    var count = el('span', 'engm-sum', counted(show.episodes.length));
    var listId = nextId();
    var toggle = button('', 'ghost', function () {
      if (state.opened[show.id]) delete state.opened[show.id];
      else state.opened[show.id] = EPISODE_PART;
      unfold();
    });
    toggle.className = 'engm-show-btn';
    toggle.setAttribute('aria-controls', listId);
    toggle.appendChild(MM.dom.icon('i-chevron-right'));
    toggle.appendChild(el('span', 'engm-show-name', [el('span', 'tv-lbl', show.title), count]));
    var status = el('p', 'tv-err engm-show-err');
    status.setAttribute('role', 'alert');
    var all = button('', 'ghost', keepAll);
    var list = el('ul', 'engm-eps', null, { id: listId });
    var more = button('', 'ghost', function () {
      state.opened[show.id] += EPISODE_PART;
      draw();
    });
    var foot = el('div', 'engm-foot', [more, all]);
    var drawn = {};

    function settled() {
      var left = episodesOf(show.id).length;
      if (!state.episodes.length) { drawReview(); return; }
      if (!left) { li.remove(); return; }
      count.textContent = counted(left);
    }

    function draw() {
      var eps = episodesOf(show.id);
      var room = state.opened[show.id] - Object.keys(drawn).length;
      eps.filter(function (ep) { return !drawn[ep.episode_id]; }).slice(0, Math.max(0, room)).forEach(function (ep) {
        drawn[ep.episode_id] = true;
        list.appendChild(episodeRow(ep, settled));
      });
      var rest = eps.filter(function (ep) { return !drawn[ep.episode_id]; }).length;
      more.hidden = !rest;
      more.textContent = 'Show ' + Math.min(rest, EPISODE_PART) + ' more';
      var seen = shownIds().length;
      all.textContent = rest ? 'Keep these ' + seen + ' as they are' : 'Keep all as they are';
      all.setAttribute('aria-label', (rest ? 'Keep the ' + seen + ' shown of ' : 'Keep all of ') + show.title + ' as they are');
    }

    // Only what is on the page is settled: the person has seen why each is held.
    function shownIds() {
      return episodesOf(show.id).filter(function (ep) { return drawn[ep.episode_id]; })
        .map(function (ep) { return ep.episode_id; });
    }

    function unfold() {
      var open = !!state.opened[show.id];
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
      list.hidden = foot.hidden = !open;
      if (open) draw();
      else { list.replaceChildren(); drawn = {}; }
    }

    function keepAll() {
      if (isBusy(all)) return;
      setBusy(all, 'Saving…');
      status.textContent = '';
      MM.api.post('/api/engine/numbering-review/series/' + show.id + '/keep', { episode_ids: shownIds() }).then(function (got) {
        state.episodes = state.episodes.filter(function (x) { return got.kept.indexOf(x.episode_id) === -1; });
        if (got.left) {
          state.notes[show.id] = got.left === 1
            ? 'One can’t stay: another episode has its number. Move it to a free one.'
            : got.left + ' can’t stay: other episodes have their numbers. Move them to free ones.';
          state.opened[show.id] = state.opened[show.id] || EPISODE_PART;
        }
        drawReview();
        if (got.kept.length) window.UIFeedback.success(counted(got.kept.length) + ' of ' + show.title + ' kept.');
      }, function (err) {
        setBusy(all, '');
        status.textContent = MM.api.messageOf(err, 'Couldn’t keep them. Try again.');
      });
    }

    status.textContent = state.notes[show.id] || '';
    li.appendChild(el('div', 'engm-show-hd', toggle));
    li.appendChild(list);
    li.appendChild(foot);
    li.appendChild(status);
    unfold();
    return li;
  }

  // With no conflict there is nothing to say: the card is not shown.
  function drawReview() {
    var card = document.getElementById('engm-review-card');
    if (card) card.hidden = !state.episodes.length;
    var found = shows();
    if (!found.length) { wraps.review.replaceChildren(); return; }
    var held = wraps.review.contains(document.activeElement) && document.activeElement !== wraps.review;
    var ul = el('ul', 'tv-list');
    found.slice(0, state.shows).forEach(function (show) { ul.appendChild(showRow(show)); });
    var parts = [ul];
    if (found.length > state.shows) {
      var more = button('Show more shows', 'ghost', function () { state.shows += SHOW_PART; drawReview(); });
      more.className += ' engm-more';
      parts.push(more);
    }
    wraps.review.replaceChildren.apply(wraps.review, parts);
    if (held) wraps.review.focus({ preventScroll: true });
  }

  /* ── files of another show ── */

  function otherRow(ep) {
    var li = el('li', 'engm-ep');
    var here = sxe(ep.season_number, ep.episode_number);
    var name = (ep.series_title || 'this series') + ' ' + here;
    var status = el('p', 'tv-err');
    status.setAttribute('role', 'alert');
    function act(text, kind, label, replace, done) {
      var b = button(text, kind, function () {
        if (isBusy(b)) return;
        setBusy(b, 'Saving…');
        status.textContent = '';
        MM.api.post('/api/engine/other-shows/' + ep.file_id, { replace: replace }).catch(function (err) {
          // Dealt with already is what was asked for.
          if (err.error !== 'not_found') throw err;
        }).then(function () {
          window.UIFeedback.success(name + done);
          state.others = state.others.filter(function (x) { return replace || x.file_id !== ep.file_id; });
          state.others.forEach(function (x) {
            if (x.file_id !== ep.file_id) return;
            x.asks = false;
            x.reason = 'The right one replaces it once it is in.';
          });
          drawOthers();
        }, function (err) {
          setBusy(b, '');
          status.textContent = MM.api.messageOf(err, 'Couldn’t save it. Try again.');
        });
      });
      b.setAttribute('aria-label', label);
      return b;
    }
    var acts = [act('Keep', 'ghost', 'Keep the file of ' + name, false, ' is kept.')];
    if (ep.asks) {
      acts.push(act('Replace', 'secondary', 'Replace the file of ' + name + ' once the right one is in', true,
        ' will be replaced once the right one is in.'));
    }
    li.appendChild(el('div', 'engm-ep-line', [
      el('div', 'engm-ep-txt', [
        el('span', 'engm-ep-what', name + (ep.title ? ' · ' + ep.title : '')),
        el('span', 'engm-reason', ep.reason),
      ]),
      el('div', 'engm-review-acts', acts),
    ]));
    li.appendChild(status);
    return li;
  }

  // With no such file there is nothing to say: the card is not shown.
  function drawOthers() {
    var card = document.getElementById('engm-others-card');
    if (card) card.hidden = !state.others.length;
    if (!wraps.others) return;
    var held = wraps.others.contains(document.activeElement) && document.activeElement !== wraps.others;
    var ul = el('ul', 'engm-eps');
    state.others.slice(0, state.othersShown).forEach(function (ep) { ul.appendChild(otherRow(ep)); });
    var parts = state.others.length ? [ul] : [];
    var rest = state.others.length - state.othersShown;
    if (rest > 0) {
      var more = button('Show ' + Math.min(rest, EPISODE_PART) + ' more', 'ghost', function () {
        state.othersShown += EPISODE_PART;
        drawOthers();
      });
      more.className += ' engm-more';
      parts.push(more);
    }
    wraps.others.replaceChildren.apply(wraps.others, parts);
    if (held && state.others.length) wraps.others.focus({ preventScroll: true });
  }

  /* ── loading ── */

  function busy(wrap, fold) {
    return !!wrap.querySelector('.engm-form, .tv-sure') || (fold && openForm(fold));
  }

  function loadRoots() {
    if (busy(wraps.roots, 'engm-root-fold')) return Promise.resolve();
    return MM.api.get('/api/engine/roots').then(function (got) {
      state.roots = got.roots;
      drawRoots();
    }, function () {
      wraps.roots.replaceChildren(MM.settings.rows.note('Couldn’t load the folders.', 'err', loadRoots));
    });
  }

  function loadMappings() {
    if (busy(wraps.mappings, 'engm-mapping-fold')) return Promise.resolve();
    // Without the clients a mapping still shows; it is only named less well.
    var clients = MM.api.get('/api/engine/clients').then(function (got) { return got.clients; }, function () { return []; });
    return Promise.all([MM.api.get('/api/engine/path-mappings'), clients]).then(function (got) {
      state.mappings = got[0].mappings;
      state.clients = got[1];
      drawMappings();
    }, function () {
      wraps.mappings.replaceChildren(MM.settings.rows.note('Couldn’t load the mappings.', 'err', loadMappings));
    });
  }

  function loadNaming() {
    if (wraps.naming.querySelector('.engm-naming-row')) return Promise.resolve();
    return MM.api.get('/api/engine/naming').then(drawNaming, function () {
      wraps.naming.replaceChildren(el('div', 'setg-row', MM.settings.rows.note('Couldn’t load the file names.', 'err', loadNaming)));
    });
  }

  function loadReview() {
    if (busy(wraps.review)) return Promise.resolve();
    return MM.api.get('/api/engine/numbering-review').then(function (got) {
      state.episodes = got.episodes;
      state.others = got.others || [];
      state.notes = {};
      drawReview();
      drawOthers();
    }, function () {
      var card = document.getElementById('engm-review-card');
      if (card) card.hidden = false;
      wraps.review.replaceChildren(MM.settings.rows.note('Couldn’t load the numbering conflicts.', 'err', loadReview));
    });
  }

  function shown() {
    wraps = {
      roots: document.getElementById('engm-root-list'),
      mappings: document.getElementById('engm-mapping-list'),
      naming: document.getElementById('engm-naming'),
      review: document.getElementById('engm-review-list'),
      others: document.getElementById('engm-others-list'),
    };
    if (!wraps.roots || !wraps.mappings || !wraps.naming || !wraps.review) return;
    adder('engm-add-root', 'engm-root-fold', 'engm-root-new', rootForm);
    adder('engm-add-mapping', 'engm-mapping-fold', 'engm-mapping-new', mappingForm);
    loadRoots();
    loadMappings();
    loadNaming();
    loadReview();
  }

  document.addEventListener('mm:you-shown', function (e) {
    var d = e.detail || {};
    if (d.group === 'settings' && d.view === 'settings/media') shown();
  });

  MM.settings.engineMedia = { acceptBody: acceptBody, sxe: sxe };
})();
