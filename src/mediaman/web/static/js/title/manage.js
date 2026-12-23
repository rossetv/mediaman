/* What an admin looks after on a title's page: a short list of how it stands, beside the text on a wide
 * screen and behind one Manage row on a narrow one, whose rows open the views of the page's sheet: its
 * keep, quality, files, refused copies, and what of it to delete. On MM.title.manage:
 *
 *   draw(host)               draws the list in *host*, an <aside> of the page's, and again in place;
 *                            the page calls it, and MM.title.sheet.render(), as anything it shows changes
 *   keep(number, opener)     how long to keep the season *number*, or with null the title: a promise of
 *                            {ok: true}, {ok: false} or {cancelled: true}
 *   file(season, episode)    {sub, open(opener)} of a held episode's file, or with no season the film's; null where
 *                            there is none to show
 *
 * All it says is read from MM.title.page: data(), now(), and facts(), the answer of
 * GET /api/watch/admin/title/{ref}: undefined until it is read, null where there is none, and false
 * where it could not be read. page.refresh() is called after every change to the title.
 *
 * Requires: core/api.js, core/dom.js, core/later.js, ui-feedback.js, title/sheet.js, watch/admin.js.
 */
(function (global) {
  'use strict';

  var MM = global.MM;
  var T = MM.title = MM.title || {};
  var sheet = T.sheet;
  var admin = global.MMWatch.admin;
  var el = MM.dom.el;
  var icon = MM.dom.icon;
  var DAY_MS = 864e5;
  var PICKED_MS = 200;  // the tick is seen before the sheet goes on
  var NOT_SET = 'Not set'; // the library's profile where none is chosen
  var KEEPS = [[0, 'Not kept'], [7, '7 days'], [30, '30 days'], [90, '90 days'], ['forever', 'Forever']];

  /* What is only so on this page, of the title on show. */
  var own = { ref: null };
  function mine() {
    var ref = T.page.ref();
    if (own.ref !== ref) own = { ref: ref, looking: false, looked: '', stopping: false, saving: false, picks: {}, files: {}, why: '' };
    return own;
  }

  function facts() { return T.page.facts() || {}; }
  function engine() { return facts().engine || null; }
  function heldSeasons() { return ((engine() || {}).seasons || []).filter(function (s) { return s.id !== null && s.id !== undefined; }); }
  function isShow() { return T.page.data().kind === 'show'; }
  function wrapper() { return (facts().actions || {}).keep_wrapper || null; }
  function isKept() { return !!facts().keep && facts().keep.state !== 'none'; }
  function isHere() { return !!wrapper(); }
  function url(what) { return '/api/watch/manage/' + encodeURIComponent(T.page.ref()) + '/' + what; }
  function many(n, one, more) { return n.toLocaleString('en-GB') + ' ' + (n === 1 ? one : more || one + 's'); }

  function season(number) { return heldSeasons().filter(function (s) { return s.number === number; })[0] || null; }
  function seasonName(number) {
    var d = T.page.data();
    var said = d.seasons.concat(d.more_seasons).filter(function (s) { return s.number === number; })[0];
    return (said && said.name) || (number === 0 ? 'Specials' : 'Season ' + number);
  }

  function changed() {
    T.page.changed();
    sheet.render();
  }

  /* On from inside the sheet, or by what opened it. */
  function open(view, opener) {
    if (sheet.top() && opener && opener.closest('.tl-sheet')) sheet.push(view);
    else sheet.show(view, opener);
  }

  function group(kids, attrs) { return el('div', 'tl-group', kids, attrs); }
  function note(text, top) { return el('p', 'tl-note' + (top ? ' tl-note--top' : ''), text); }

  /* Why a delete was refused, under what it was pressed in. */
  function whyLine() { return mine().why ? el('p', 'tl-note adm-why', mine().why, { role: 'alert' }) : null; }

  function forgetWhy() {
    if (!mine().why) return;
    mine().why = '';
    changed();
  }

  /* A delete's *say* (watch/admin.js): the reason is written under Keep and Delete, where a message
     would lie over Play. False where the title has been left, for a message to say it after all. */
  function sayWhy() {
    var me = mine();
    return function (words) {
      if (own !== me) return false;
      me.why = words;
      changed();
      var shown = MM.dom.qa('.adm-why').filter(function (n) { return n.getClientRects().length; });
      if (!shown.length) {
        me.why = '';
        return false;
      }
      shown[shown.length - 1].scrollIntoView({ block: 'nearest' });
      return true;
    };
  }

  function button(cls, kids, key, press) {
    var b = el('button', cls, kids, { type: 'button', 'data-k': key });
    b.addEventListener('click', function () { if (b.getAttribute('aria-disabled') !== 'true') press(b); });
    return b;
  }

  function label(text, sub) { return el('span', 'yo-row__label', [text, sub && el('span', 'yo-row__sub', sub)]); }

  /* A row of the list: how it stands, and a press that changes it. */
  function row(key, text, value, sub, press, end) {
    return button('yo-row adm-row', [
      label(text, sub), value && el('span', 'yo-row__value', value), end || icon('i-chevron-right', 'yo-row__chev')
    ], key, press);
  }

  /* One of a few: *list* of [value, words, small]. */
  function radios(name, list, now, press) {
    var on = list.some(function (o) { return o[0] === now; }) ? now : null;
    var box = group(list.map(function (o, i) {
      var b = button('yo-pick-row', [
        el('span', 'yo-pick-row__text', [o[1], o[2] && el('small', '', o[2])]), icon('i-check', 'yo-pick-row__tick')
      ], 'pick-' + o[0], function (b) { if (o[0] === now) leave(); else press(o[0], b); });
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', String(o[0] === on));
      b.tabIndex = o[0] === on || (on === null && !i) ? 0 : -1;
      return b;
    }), { role: 'radiogroup', 'aria-label': name });
    box.addEventListener('keydown', function (e) {
      var step = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      var all = MM.dom.qa('[role="radio"]', box);
      var to = all[all.indexOf(document.activeElement) + step];
      if (to) to.focus();
    });
    return box;
  }

  /* Back to where the choice was asked for, once its tick has been seen. */
  function leave() {
    var at = sheet.top();
    setTimeout(function () { if (at && sheet.top() === at) sheet.pop(); }, PICKED_MS);
  }

  /* Reads *path* for a view: view.got once it is there, view.lost where it is not. */
  function load(view, path) {
    view.got = view.lost = null;
    MM.api.get(path).then(function (data) { view.got = data; }, function () { view.lost = true; }).then(sheet.render);
  }

  /* What stands in a view until it is read. */
  function unread(view, path) {
    if (!view.lost) {
      return el('div', 'tl-group', [0, 1, 2].map(function () { return el('span', 'yo-row adm-row', el('span', 'skel skel--line')); }), { 'aria-busy': 'true', role: 'status', 'aria-label': 'Loading' });
    }
    return el('div', 'tl-say', [el('p', '', 'Couldn’t load this.', { role: 'alert' }), button('btn btn--secondary', 'Try again', 'retry', function () {
      load(view, path);
      sheet.render();
    })]);
  }

  /* ── The list ── */

  function rows() {
    var f = facts();
    var e = f.engine;
    var show = isShow();
    var now = T.page.now() || {};
    var out = [];
    if (!now.item) mine().stopping = false;
    if (isHere()) {
      out.push(row('keep', 'Keep', upper(f.keep.label.replace(/^Kept /, '').replace('seasons kept', 'seasons')),
        isKept() ? (forever(f.keep.label) ? 'Stays for good' : 'Stays until then') : cleanup(f.cleanup),
        function (b) { keep(null, b); }));
      out[0].setAttribute('data-opens', 'keep');
    }
    if (e) {
      out.push(opens(row('quality', 'Quality', profileName(e), '', function (b) { open(qualityView(), b); }), 'quality'));
      if (e.files) {
        out.push(opens(row('files', 'On disk', f.size || many(e.files, 'file'), '', function (b) { open(show ? seasonsView() : filesView(null), b); }), 'files'));
      } else if (isHere()) {
        // The engine does not track it: only the library's size is known.
        out.push(el('div', 'yo-row adm-row', [label('On disk'), el('span', 'yo-row__value', f.size)]));
      }
      if (waits(now)) out.push(lookRow(now));
      if (!show && now.item && now.item.can.indexOf('stop') !== -1) out.push(fetchRow(now.item.key));
      if (e.refused) out.push(opens(row('refused', 'Refused copies', String(e.refused), '', function (b) { open(refusedView(), b); }), 'refused'));
    }
    if (isHere()) out.push(deleteRow(show, e, now));
    return out;
  }

  function opens(b, id) {
    b.setAttribute('data-opens', id);
    b.setAttribute('aria-haspopup', 'dialog');
    return b;
  }

  function upper(text) { return text.charAt(0).toUpperCase() + text.slice(1); }
  function forever(text) { return /forever$/.test(text); }
  function cleanup(c) { return c ? c.label + (c.sub ? ': ' + c.sub : '') : ''; }

  function profileName(e) {
    var set = e.profiles.filter(function (p) { return p.id === e.profile_id; })[0];
    return set ? set.name : e.library_profile;
  }

  /* Whether something of it is asked for and not here, that a look could find. */
  function waits(now) {
    if (!isShow()) return !!now.item && (now.item.looking || now.item.can.indexOf('look') !== -1);
    return (now.seasons || []).some(function (s) { return s.asked && s.have < s.out; });
  }

  function isLooking(now) {
    return mine().looking || (now.item && now.item.looking) || (now.seasons || []).some(function (s) { return s.part && s.part.looking; });
  }

  function lookRow(now) {
    var on = isLooking(now);
    var last = (now.item && now.item.last_look) || (now.seasons || []).reduce(function (at, s) {
      return s.part && s.part.last_look > at ? s.part.last_look : at;
    }, '');
    var b = row('look', on ? 'Looking…' : isShow() ? 'Look for what’s missing' : 'Look for it now', '',
      mine().had && downloading(now) ? 'It’s already downloading.' : on ? '' : mine().looked || (last ? 'Last looked ' + MM.dom.lately(last) : ''), look,
      on ? el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }) : icon('i-magnifying-glass', 'adm-row__ico'));
    if (on) b.setAttribute('aria-disabled', 'true');
    return b;
  }

  /* Whether all of it that is waited for is downloading already. */
  function downloading(now) {
    function busy(x) { return !!x && (x.state === 'downloading' || x.state === 'almost_ready'); }
    if (!isShow()) return busy(now.item);
    var waited = (now.seasons || []).filter(function (s) { return s.asked && s.have < s.out; });
    return waited.length > 0 && waited.every(function (s) { return busy(s.part); });
  }

  function look() {
    var me = mine();
    me.looking = true;
    me.looked = '';
    me.had = downloading(T.page.now() || {});
    changed();
    MM.api.post(url('search'), {}).then(function (got) {
      if (got.searching === false) me.looked = 'Nothing is missing.';
    }, function (err) {
      global.UIFeedback.error(MM.api.messageOf(err, 'Couldn’t look just now. Try again.'));
    }).then(function () {
      me.looking = false;
      if (own !== me) return;
      T.page.refresh();
      changed();
    });
  }

  /* Off, it stops looking for a film, once the message that says so has gone. */
  function fetchRow(key) {
    var on = !mine().stopping;
    var tog = el('button', 'tog' + (on ? ' on' : ''), null, {
      type: 'button', role: 'switch', 'aria-checked': String(on), 'aria-label': 'Keep looking for ' + T.page.data().title, 'data-k': 'fetch'
    });
    tog.addEventListener('click', function () { if (on && !mine().stopping) stop(key); });
    return el('div', 'yo-row adm-row', [label('Keep looking', 'Until a copy is here'), tog]);
  }

  function stop(key) {
    var me = mine();
    function over() {
      me.stopping = false;
      if (own === me) changed();
    }
    /* The Undo goes with its message: the focus goes back to the switch, in the sheet or on the page. */
    function undone() {
      over();
      if (own === me) backTo('[data-k="fetch"]');
    }
    me.stopping = true;
    changed();
    MM.later('No longer looking for ' + T.page.data().title, { method: 'POST', url: '/api/downloads/' + encodeURIComponent(key) + '/stop', body: {} }, undone)
      .then(function (sent) {
        if (sent && own === me) T.page.refresh();
      }, function (err) {
        global.UIFeedback.error(MM.api.messageOf(err, 'Couldn’t stop it. Try again.'));
        over();
      });
  }

  /* A deletion is the download engine's work: without it the server refuses one. */
  function deleteRow(show, e, now) {
    var kept = isKept();
    var off = !kept && !e;
    var b = row('delete', show ? 'Delete…' : 'Delete', '',
      kept ? 'Kept. Stop keeping it first' : off ? (now.outage === 'starting' ? 'Not while mediaman starts up' : 'Not while downloading is off') : '',
      function (b) {
        if (isKept()) keep(null, b);
        else if (isShow()) {
          mine().picks = {};
          forgetWhy();
          open(deleteView(), b);
        } else deleteFilm(b);
      }, show ? null : el('span'));
    b.classList.add(kept || off ? 'is-held' : 'is-bad');
    if (off) b.setAttribute('aria-disabled', 'true');
    return show || kept ? opens(b, kept ? 'keep' : 'delete') : b;
  }

  function summary() {
    var e = engine();
    return [e && profileName(e) !== NOT_SET && profileName(e), isHere() && facts().keep.label, e && e.refused && many(e.refused, 'refused copy', 'refused copies')]
      .filter(Boolean).join(' · ');
  }

  /* Whether the facts, once read, should have something to manage: till then their place is held. */
  function expected() {
    var d = T.page.data();
    if (!d || d.draft) return /^(movie|show)-/.test(T.page.ref() || '');
    var now = d.now || {};
    return !!(d.in_library || now.tracked || now.item || now.evicted);
  }

  /* The one row of a phone, and before the facts are read its place. */
  function oneRow(f) {
    function face(title, sub) {
      return [el('span', 'adm-one__ico', icon('i-sliders')), el('span', 'adm-one__text', [el('b', '', title), el('small', '', sub)])];
    }
    if (f === undefined) return el('div', 'adm-one is-wait', face('Manage', '\u00a0'), { 'aria-hidden': 'true' });
    if (f === false) return button('adm-one', face('Couldn’t load this.', 'Try again'), 'retry-one', function () { T.page.refresh(); });
    return opens(button('adm-one', face('Manage', summary()).concat(icon('i-chevron-right', 'yo-row__chev')),
      'manage', function (b) { open(manageView, b); }), 'manage');
  }

  function draw(host) {
    // Drawn anew on a title opened again, where an old reason has no place.
    if (mine().host !== host) {
      mine().host = host;
      mine().why = '';
    }
    var f = T.page.facts();
    var list = f && rows();
    // Nothing to look after yet, as while the engine starts and all there is of the title is a wish.
    host.hidden = f === null || (list ? !list.length : f === undefined && !expected());
    if (host.hidden) return;
    host.classList.add('adm-side');
    host.setAttribute('aria-label', 'Manage');
    sheet.redraw(host, function (node) {
      var shown = list || (f === false ? [el('div', 'yo-row adm-row', [label('Couldn’t load this.'), button('yo-mini', 'Try again', 'retry', function () { T.page.refresh(); })])]
        : [0, 1, 2, 3].map(function () { return el('span', 'yo-row adm-row', el('span', 'skel skel--line')); }));
      node.appendChild(el('div', 'adm-card', [el('h2', 'yo-group__head', 'Only admins see this'), group(shown, { 'aria-busy': f === undefined ? 'true' : null })]));
      node.appendChild(oneRow(f));
      var why = whyLine();
      if (why) node.appendChild(why);
    });
  }

  var manageView = { id: 'manage', wide: 400, title: function () { return 'Manage'; }, draw: function (node) {
    var list = rows();
    node.appendChild(list.length ? group(list) : note('Nothing to manage right now.', true));
    var why = whyLine();
    if (why) node.appendChild(why);
  } };

  /* Keeps, deletes and their Undos say here that they are done, wherever they were pressed. */
  document.addEventListener('mm:watch-admin', function (e) {
    var d = e.detail || {};
    if (d.phase !== 'done' || !T.page || !T.page.ref()) return;
    var ref = T.page.ref();
    var ofIt = heldSeasons().some(function (s) { return String(s.id) === String(d.id); });
    if ((d.showRk && ref === 'show-' + d.showRk) || ref === 'movie-' + d.id || ofIt) T.page.refresh();
  });

  /* ── Keep ── */

  function keep(number, opener) {
    // A season of a show that is kept is let go with the show, not alone.
    var alone = number !== null && number !== undefined && (facts().keep || {}).state !== 'show_kept' ? number : null;
    return new Promise(function (resolve) {
      var saving = null;
      open({
        id: 'keep',
        title: function () { return alone === null ? 'Keep' : 'Keep ' + seasonName(alone); },
        closed: function () { resolve(saving || { cancelled: true }); },
        draw: function (node) {
          var is = keepNow(alone);
          var chosen = mine().keeping === undefined ? is.value : mine().keeping;
          var f = facts();
          var why = is.value === 0 ? 'Not kept, it may be evicted if its disk needs room.' : is.label + '. It stays, however full the disk gets.';
          if (alone === null && is.value === 0) why = 'Last watched: ' + (f.last_watched ? MM.dom.lately(f.last_watched) : 'never') + '. ' + why;
          node.appendChild(note(why, true));
          node.appendChild(radios('How long', KEEPS.map(function (k) {
            return [k[0], k[1], typeof k[0] === 'number' && k[0] ? 'Until ' + MM.dom.day(Date.now() + k[0] * DAY_MS) : ''];
          }), chosen, function (value, b) {
            if (mine().keeping !== undefined) return;
            saving = saveKeep(alone, value, b);
          }));
          if (alone === null && isShow()) {
            var kept = heldSeasons().filter(function (s) { return s.keep; });
            node.appendChild(note('Covers every season, new ones too.' + (!isKept() && kept.length ? ' ' + many(kept.length, 'season') + (kept.length > 1 ? ' are' : ' is') + ' also kept alone.' : '')));
          }
        }
      }, opener);
    });
  }

  /* {value, label} of the keep there is: value null where it is for a time. */
  function keepNow(number) {
    var is = number === null ? (isKept() ? facts().keep.label : '') : ((season(number) || {}).keep || {}).label || '';
    return { value: !is ? 0 : forever(is) ? 'forever' : null, label: is };
  }

  function saveKeep(number, value, b) {
    var me = mine();
    var title = T.page.data().title;
    var asks = isShow() && number === null && value === 0;
    var saved;
    me.keeping = value;
    if (number !== null) saved = admin.keepShow(season(number).id, title, value, number, b);
    else if (isShow()) saved = admin.keepShow(wrapper().show_rk, title, value, null, b);
    else {
      var w = Object.assign({}, wrapper(), { title: title, kept: isKept() });
      saved = (value ? admin.keep(w, value === 'forever' ? value : value + ' days') : admin.removeKeep(w, null, { undo: true }))
        .then(function (ok) { return { ok: ok }; });
    }
    sheet.render();
    if (!asks) leave();
    return saved.then(function (out) {
      me.keeping = undefined;
      if (asks && out.ok) leave();
      sheet.render();
      return out;
    });
  }

  /* ── Quality ── */

  function qualityView() {
    return {
      id: 'quality', title: function () { return 'Quality'; },
      draw: function (node) {
        var e = engine();
        if (!e) return;
        var others = e.profiles.filter(function (p) { return p.name !== e.library_profile || p.id === e.profile_id; });
        node.appendChild(radios('Quality', [e.library_profile === NOT_SET ? [null, 'What the library uses', NOT_SET] : [null, e.library_profile, 'What the library uses']].concat(others.map(function (p) { return [p.id, p.name]; })),
          e.profile_id, setProfile));
        var set = e.profiles.filter(function (p) { return p.name === profileName(e); })[0];
        node.appendChild(note(!e.files ? 'Used from the next search on.'
          : set && set.upgrades ? 'Used from the next search on. A better copy may then take the place of what is here.'
            : 'Used the next time something is fetched. What is here stays as it is.'));
      }
    };
  }

  function setProfile(id) {
    var e = engine();
    var was = e.profile_id;
    var path = url('profile'); // the Undo may be pressed on another title's page
    if (mine().saving) return;
    e.profile_id = id;
    changed();
    leave();
    save(path, { profile_id: id }, function () {
      global.UIFeedback.toast('Quality set to ' + profileName(engine()), {
        variant: 'success', dialog: document.getElementById('ttl'),
        action: { label: 'Undo', onClick: function () { save(path, { profile_id: was }, function () {}); if (path === url('profile')) backToQuality(); } }
      });
    }, function () { e.profile_id = was; });
  }

  /* An Undo goes with its message: the focus goes back to the row it was of, or to the choice where that is open. */
  function backTo(at) {
    var to = MM.dom.qa(at).filter(function (n) { return n.getClientRects().length; })[0];
    if (to) to.focus({ preventScroll: true });
  }

  function backToQuality() { backTo('[data-k="quality"], #title-sheet [role="radio"][aria-checked="true"]'); }

  /* One change at a time, whose answer is the facts as they are after it. */
  function save(path, body, done, failed) {
    var me = mine();
    me.saving = true;
    MM.api.post(path, body).then(function (data) {
      me.saving = false;
      if (own !== me || path.indexOf(url('')) !== 0) return;
      if (T.page.facts()) Object.assign(T.page.facts(), data);
      done();
      changed();
    }, function (err) {
      me.saving = false;
      global.UIFeedback.error(MM.api.messageOf(err, 'Couldn’t save that. Try again.'));
      if (failed) failed();
      if (own !== me) return;
      changed();
      T.page.refresh();
    });
  }

  /* ── Files ── */

  function filesUrl(number) { return url('files') + (number === null ? '' : '?season=' + number); }

  function seasonsView() {
    return {
      id: 'files', wide: 400, title: function () { return 'Files'; },
      draw: function (node) {
        var held = heldSeasons();
        node.appendChild(held.length ? group(held.map(function (s) {
          var now = ((T.page.now() || {}).seasons || []).filter(function (n) { return n.number === s.number; })[0];
          return opens(row('files-' + s.number, seasonName(s.number), s.bytes ? admin.sizeOf(s.bytes) : '', now && now.have ? many(now.have, 'episode') : '',
            function (b) { open(filesView(s.number), b); }), 'files-' + s.number);
        })) : note('Nothing is here yet.', true));
      }
    };
  }

  /* The files of a season, or of a film: one alone is shown at once. */
  function filesView(number) {
    var view = {
      id: number === null ? 'files' : 'files-' + number, wide: number === null ? 440 : 400,
      title: function () { return number !== null ? seasonName(number) : view.got && view.got.files.length > 1 ? 'Files' : 'The file'; },
      draw: function (node) {
        var list = view.got && view.got.files;
        if (!list) node.appendChild(unread(view, filesUrl(number)));
        else if (!list.length) node.appendChild(note('No file is known here.', true));
        else if (number === null && list.length === 1) fileFacts(node, list[0]);
        else {
          node.appendChild(group(list.map(function (f, i) {
            return opens(row('file-' + i, fileName(f), admin.sizeOf(f.bytes), MM.dom.quality(f.quality), function (b) { open(fileView(f, 'file-' + i), b); }), 'file-' + i);
          })));
        }
      }
    };
    load(view, filesUrl(number));
    return view;
  }

  function fileView(f, id) {
    return { id: id, wide: 440, title: function () { return fileName(f); }, draw: function (node) { fileFacts(node, f); } };
  }

  function episodes(list) {
    return list.length === 1 ? 'Episode ' + list[0]
      : 'Episodes ' + (list.length > 2 && list[list.length - 1] - list[0] === list.length - 1 ? list[0] + ' to ' + list[list.length - 1]
        : list.slice(0, -1).join(', ') + ' and ' + list[list.length - 1]);
  }
  function fileName(f) { return f.episodes && f.episodes.length ? episodes(f.episodes) : 'The file'; }

  function fileFacts(node, f) {
    node.appendChild(el('dl', 'tl-facts', [
      ['Quality', MM.dom.quality(f.quality)], ['Size', admin.sizeOf(f.bytes)],
      ['Arrived', f.arrived && upper(MM.dom.lately(f.arrived))], ['Came from', f.from],
      ['Kept on', [f.disk, f.library].filter(Boolean).join(', in ')]
    ].filter(function (r) { return r[1]; }).map(function (r) { return el('div', '', [el('dt', '', r[0]), el('dd', '', r[1])]); })));
    node.appendChild(el('div', 'tl-raw', [el('span', '', 'File name'), el('code', '', f.file)]));
  }

  /* The file of one episode, or of the film: what it is said to be is read once it is asked for. */
  function file(number, episode) {
    var e = engine();
    var one = number !== null && number !== undefined;
    if (!e || (one ? !season(number) : !e.files)) return null;
    var me = mine();
    var from = one ? number : 'film';
    function found() {
      return (me.files[from] || []).filter(function (f) { return !one || f.episodes.indexOf(episode) !== -1; })[0] || null;
    }
    return {
      get sub() {
        if (!me.files[from]) {
          me.files[from] = [];
          MM.api.get(filesUrl(one ? number : null)).then(function (data) { me.files[from] = data.files; sheet.render(); }, function () { delete me.files[from]; });
        }
        var f = found();
        return f ? MM.dom.quality(f.quality).split(',')[0] + ' · ' + admin.sizeOf(f.bytes) : '';
      },
      open: function (opener) {
        var view = {
          id: 'file', wide: 440, title: function () { return one ? 'Episode ' + episode : 'The file'; },
          draw: function (node) {
            var f = view.got && view.got.files.filter(function (x) { return !one || x.episodes.indexOf(episode) !== -1; })[0];
            if (!view.got) node.appendChild(unread(view, filesUrl(one ? number : null)));
            else if (f) fileFacts(node, f);
            else node.appendChild(note('No file is known here.', true));
          }
        };
        load(view, filesUrl(one ? number : null));
        open(view, opener);
      }
    };
  }

  /* ── Refused copies ── */

  function refusedView() {
    var openRow = {};
    var view = {
      id: 'refused', wide: 440, title: function () { return 'Refused copies'; },
      draw: function (node) {
        var list = view.got && view.got.items;
        if (!list) { node.appendChild(unread(view, url('refused'))); return; }
        if (!list.length) { node.appendChild(note('None left. They can be picked again the next time it looks.', true)); return; }
        node.appendChild(note('These went wrong once, so they aren’t tried again unless you allow it.', true));
        node.appendChild(group(list.map(function (r) { return refusedRow(view, r, openRow); })));
        if (list.length > 1) {
          node.appendChild(button('tl-more', 'Allow all ' + list.length, 'allow-all', function () { allow(view, list); }));
        }
      }
    };
    load(view, url('refused'));
    return view;
  }

  function refusedName(r) {
    if (isShow() ? r.season === null : !r.quality) return r.release;
    if (!isShow()) return MM.dom.quality(r.quality);
    var name = r.season === 0 ? 'Specials' : 'Season ' + r.season;
    return r.episodes.length ? name + ', ' + episodes(r.episodes).replace(/^E/, 'e') : 'All of ' + name;
  }

  function refusedRow(view, r, openRow) {
    var words = el('span', 'tl-fold', el('span', '', [el('code', '', r.release), r.from && el('small', '', 'From ' + r.from)]));
    var on = !!openRow[r.id];
    words.classList.toggle('is-open', on);
    var b = button('rf__t', [
      el('b', '', refusedName(r)),
      el('small', '', [r.why, isShow() && r.quality && MM.dom.quality(r.quality).split(',')[0], MM.dom.day(r.at)].filter(Boolean).join(' · ')),
      words
    ], 'refused-' + r.id, function () {
      on = openRow[r.id] = !openRow[r.id];
      words.classList.toggle('is-open', on);
      b.setAttribute('aria-expanded', String(on));
    });
    b.setAttribute('aria-expanded', String(on));
    var go = button('yo-mini', 'Allow', 'allow-' + r.id, function () { allow(view, [r]); });
    go.setAttribute('aria-label', 'Allow ' + refusedName(r));
    return el('div', 'rf', [b, go]);
  }

  /* Those shown and named, not whatever has been refused since. */
  function allow(view, list) {
    if (mine().saving) return;
    var ids = list.map(function (r) { return r.id; });
    save(url('unblock'), { ids: ids }, function () {
      view.got.items = view.got.items.filter(function (r) { return ids.indexOf(r.id) === -1; });
      global.UIFeedback.success(list.length > 1 ? 'All of them may be used again' : 'That copy may be used again');
    });
  }

  /* ── Delete ── */

  function deleteFilm(opener) {
    var d = facts().actions.delete;
    if (!d) return;
    opener.focus({ preventScroll: true });
    forgetWhy();
    admin.confirmDelete(d.id, d.title, { kind: 'movie', body: admin.goesBody(facts().size_bytes), bytes: facts().size_bytes, started: sheet.close, say: sayWhy() });
  }

  /* The seasons held, to tick: a kept one cannot be. */
  function deleteView() {
    var busy = false;
    var deleting = false; // 'asking' the server, then true as it is sent; not while the question is open
    var drop = null;      // gives up the question still being asked about
    return {
      id: 'delete', wide: 420, title: function () { return 'Delete'; },
      closed: function () { if (drop) drop(); },
      draw: function (node) {
        var picks = mine().picks;
        var held = heldSeasons();
        // "All of it" only where the server says nothing of the show would stay, and "all that is
        // here" only where none of what stays is here.
        var stays = (engine() || {}).stays;
        var counted = ((engine() || {}).here || []).length ? many(held.length, 'season') : '';
        var allOfIt = stays && !stays.length ? 'all of it' : counted || 'all that is here';
        var can = isKept() ? [] : held.filter(function (s) { return !s.keep; });
        var on = can.filter(function (s) { return picks[s.id]; });
        var all = on.length > 0 && on.length === can.length;
        var bytes = function (list) { return list.reduce(function (sum, s) { return sum + (s.bytes || 0); }, 0); };
        function tick(key, name, sub, value, checked, off, press) {
          var box = el('input', '', null, { type: 'checkbox', 'data-k': key, checked: checked ? '' : null, disabled: off || busy ? '' : null });
          box.addEventListener('change', function () { press(box.checked); sheet.render(); });
          return el('label', 'recipient-item tk' + (off ? ' is-off' : ''), [
            box, el('span', 'tk__t', [name, sub && el('small', '', sub)]), el('span', 'tk__v', value ? admin.sizeOf(value) : '')
          ]);
        }
        var list = held.map(function (s) {
          return tick('season-' + s.id, seasonName(s.number), s.keep || isKept() ? (s.keep && s.keep.label) || 'Kept' : '', s.bytes, !!picks[s.id] && can.indexOf(s) !== -1, can.indexOf(s) === -1,
            function (checked) { picks[s.id] = checked; });
        });
        if (can.length > 1) {
          var every = tick('all', can.length === held.length ? (counted ? 'All ' + counted : upper(allOfIt)) : 'All that isn’t kept', '', bytes(can), all, false, function (checked) {
            can.forEach(function (s) { picks[s.id] = checked; });
          });
          every.classList.add('tk--all');
          list.unshift(every);
        }
        node.appendChild(group(list));
        var go = button('btn tl-solid-danger tl-wide', deleting === 'asking' ? [el('span', 'btn-spinner', null, { 'aria-hidden': 'true' }), 'Asking…']
          : deleting ? 'Deleting…' : !on.length ? 'Choose what to delete'
          : 'Delete ' + (on.length === held.length ? allOfIt : many(on.length, 'season')) + (bytes(on) ? ' · ' + admin.sizeOf(bytes(on)) : ''),
        'go', function (b) {
          busy = true;
          forgetWhy();
          admin.deleteSeasons(wrapper().show_rk, T.page.data().title, on.map(function (s) { return { id: s.id, number: s.number }; }), b, on.length === held.length, function (state, giveUp) {
            deleting = state;
            drop = giveUp || null;
            sheet.render();
          }, sayWhy()).then(function (out) {
            busy = deleting = false;
            if (out.ok) {
              mine().picks = {};
              sheet.close();
            } else sheet.render();
          });
        });
        if (busy || !on.length) go.setAttribute('aria-disabled', 'true');
        if (deleting) go.setAttribute('aria-busy', 'true');
        var why = whyLine();
        if (why) node.appendChild(why);
        node.appendChild(el('div', 'tl-foot', go));
      }
    };
  }

  T.manage = { draw: draw, keep: keep, file: file };
})(window);
