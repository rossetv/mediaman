/**
 * settings/files/titles.js — the titles with a quality of their own: their rows on the first view,
 * the search that chooses a title, and a title's ladder.
 *
 * A title's own quality is rules of its own (`profile_id`), given to it as its own page does, and
 * what is laid over its rules (`overrides`). Rules that others follow too are never changed from
 * here: the title gets a copy, as one with overrides does, which then holds what they said.
 *
 *   F.titles.group(all) → the first view's group, as markup; F.titles.dress(node) draws its posters
 */
(function () {
  'use strict';

  var F = window.MM.settings.files;
  var LISTED = 8;
  var TYPED_MS = 200; // the pause after typing that asks
  var NO_ANSWER = 'mediaman didn’t answer. Try again.';
  var UNREAD = 'This title’s quality couldn’t be read. Try again.';

  var chosen = {}; // what a search, a press or its address told of a title the read does not list, by its arg

  function arg(t) { return t.ref.replace(/^tmdb-/, ''); }

  /* The title an address names: {ref, kind, name, year, library, profile_id, overrides}, or null. */
  function info(at) {
    return F.data.own.filter(function (t) { return arg(t) === at; })[0] || chosen[at] || null;
  }

  function saved(list, key, id) {
    return F.saved[list].filter(function (x) { return String(x[key]) === String(id); })[0] || null;
  }

  /* Whether nothing says what the title gets: neither it nor its library has rules. */
  function unset(t) {
    var library = libraryOf(t);
    return !t.profile_id && !(library && library.profile_id);
  }

  function libraryOf(t) { return t.library ? saved('libraries', 'plex_library_id', t.library) : null; }

  function poster(t) {
    return '<span class="space-mini" data-poster="' + F.esc(t.ref) + '" data-title="' + F.esc(t.name) + '">' +
      (t.poster ? '<img src="' + F.esc(t.poster) + '" alt="" loading="lazy" data-broken-on-error>' : '') + '</span>';
  }

  /* A title with no picture, or one that fails, is stood in for as everywhere else. */
  function dress(node) {
    var core = window.MM.watch && window.MM.watch.core;
    if (!core || !core.standIn) return;
    Array.prototype.forEach.call(node.querySelectorAll('[data-poster]'), function (box) {
      core.standIn(box, { title: box.getAttribute('data-title'), ref: box.getAttribute('data-poster') },
        box.querySelector('img') ? 'art' : '');
    });
  }

  function titleRow(t, attrs, sub, end) {
    return '<button type="button" class="yo-row space-item stxf-title" ' + attrs + '>' + poster(t) +
      '<span class="space-item__text"><span class="space-item__title"><span>' + F.esc(t.name) + '</span></span>' +
      '<small class="stxf-line">' + sub + '</small></span><span class="stxf-end-cell">' + end + F.ico('i-chevron-right', 'yo-row__chev') + '</span></button>';
  }

  function quoted(words) { return F.join(words.map(function (w) { return '“' + w + '”'; })); }

  /* What a title takes that its library does not, or the other way, where the bounds don't say. */
  function beyond(rules, theirs) {
    var out = [];
    var mine = rules.refused_terms || [];
    var held = theirs.refused_terms || [];
    var allowed = held.filter(function (w) { return mine.indexOf(w) === -1; });
    var refused = mine.filter(function (w) { return held.indexOf(w) === -1; });
    if (allowed.length) out.push(quoted(allowed) + ' allowed');
    if (refused.length) out.push(quoted(refused) + ' refused');
    if (!!rules.dolby_vision_allowed !== !!theirs.dolby_vision_allowed) {
      out.push('Dolby Vision ' + (rules.dolby_vision_allowed ? 'on' : 'off'));
    }
    if (theirs.refuse_without_preferred && !rules.refuse_without_preferred) out.push('any language');
    var sizes = ['min_mb_per_min', 'max_mb_per_min'].filter(function (k) { return (rules[k] || null) !== (theirs[k] || null); });
    if (sizes.length) out.push(sizes.every(function (k) { return !rules[k]; }) ? 'any size' : 'other sizes');
    return out;
  }

  function ownRow(t) {
    var library = libraryOf(t);
    var set = F.profile(t.profile_id || (library && library.profile_id));
    if (!set) return '';
    var rules = Object.assign({}, set, t.overrides);
    var list = F.data.qualities[t.kind];
    var theirs = library && F.profile(library.profile_id);
    var sub = [F.bars.word(rules)].concat(theirs ? beyond(rules, theirs) : []).join(', ');
    return titleRow(t, 'data-you-go="settings/libraries/title-' + F.esc(arg(t)) + '"', F.esc(sub), F.bars.mini(rules, list));
  }

  function group(all) {
    var own = F.data.own;
    var show = all || own.length <= LISTED ? own : own.slice(0, LISTED);
    return '<h3 class="yo-group__head">Titles with their own quality</h3><div class="yo-group">' + show.map(ownRow).join('') +
      (show.length < own.length ? '<button type="button" class="yo-row stxf-link" data-all><span class="yo-row__label">Show all ' + own.length + '</span></button>' : '') +
      '<button type="button" class="yo-row stxf-link stxf-link--ico" data-you-go="settings/libraries/choose"><span class="stxf-plus">' + F.ico('i-plus') +
      '</span><span class="yo-row__label">Choose a title</span></button></div>';
  }

  /* ── Choosing a title ── */

  F.register('choose', {
    title: function () { return 'Choose a title'; },
    draw: function (v) {
      var found = [];
      var asked = 0;
      var timer = null;
      v.body.innerHTML = F.head(v) + '<input class="inp inp--fluid stxf-search" type="search" maxlength="100" aria-label="Search your titles"' +
        ' placeholder="Search your titles" autocomplete="off" spellcheck="false"><div data-found role="status"></div>';
      var input = v.body.querySelector('input');
      var out = v.body.querySelector('[data-found]');

      function say(words) { out.innerHTML = '<p class="stxf-foot">' + words + '</p>'; }

      function show() {
        out.innerHTML = '<div class="yo-group">' + found.map(function (t, i) {
          var what = (t.year ? t.year + ' · ' : '') + (t.kind === 'movie' ? 'Film' : 'Show');
          return titleRow(t, 'data-found-at="' + i + '"', what, '');
        }).join('') + '</div>';
        dress(out);
      }

      function ask() {
        var term = input.value.trim();
        var turn = ++asked;
        if (!term) { out.innerHTML = ''; return; }
        MM.api.get('/api/engine/quality-files/titles?q=' + encodeURIComponent(term)).then(function (got) {
          if (turn !== asked) return; // typed on since
          found = got.titles;
          if (found.length) show();
          else say('Nothing in your library or asked for goes by that.');
        }, function () {
          if (turn === asked) say(NO_ANSWER);
        });
      }

      input.addEventListener('input', function () {
        clearTimeout(timer);
        timer = setTimeout(ask, TYPED_MS);
      });
      out.addEventListener('click', function (e) {
        var row = e.target.closest('[data-found-at]');
        if (!row) return;
        var t = found[Number(row.getAttribute('data-found-at'))];
        chosen[arg(t)] = t;
        F.open('settings/libraries/title-' + arg(t), { chosen: true });
      });
    },
    redraw: function () {},
    shown: function (v) {
      if (!window.matchMedia('(pointer: coarse)').matches) v.body.querySelector('input').focus({ preventScroll: true });
    }
  });

  /* ── A title's ladder ── */

  /* Rules only this title follows, so that a change to them is a change to it alone. */
  function alone(rules) {
    function uses(l) { return String(l.profile_id) === String(rules.id); }
    return rules.titles.length === 1 && !F.rules.isDefault(rules) && !F.saved.libraries.some(uses) && !F.draft.libraries.some(uses);
  }

  /* The rules the view changes: the title's own where no other follows them and nothing is laid
     over them, else new ones that start at what it gets today and are not stored unless changed. */
  function rulesFor(t) {
    var own = t.profile_id && F.profile(t.profile_id);
    if (own && !t.overrides && alone(own)) return own.id;
    var draft = F.draft.profiles.filter(function (p) { return p._title && p._title.ref === t.ref; })[0];
    if (draft) return draft.id;
    var library = libraryOf(t);
    var today = saved('profiles', 'id', t.profile_id || (library && library.profile_id));
    var fields = today ? F.rules.fieldsOf(today) : F.rules.starting(t.kind);
    return F.addProfile(Object.assign(fields, t.overrides, { kind: t.kind, name: F.freeName(t.name),
      _title: { ref: t.ref, name: t.name, overridden: !!t.overrides } }));
  }

  function without(pid) {
    F.draft.profiles = F.draft.profiles.filter(function (p) { return p.id !== pid; });
  }

  /* What the title's address takes; overrides only where they are to change. */
  function choice(id, overrides) {
    return overrides ? { profile_id: id, overrides: overrides } : { profile_id: id };
  }

  /* A change to what a title is fetched by, which an admin confirms. */
  function assign(ref, id, overrides) {
    return MM.reauth.run(function () { return MM.api.post(F.manage(ref), choice(id, overrides)); }, { what: 'change this title’s quality' });
  }

  function give(ref, id, overrides) {
    return assign(ref, id, overrides).then(function () {
      // Its page may be on show again by now.
      var page = MM.title && MM.title.page;
      if (page && page.visit()) page.refresh();
      return F.reload();
    });
  }

  // Turning the dialog down is not a failure.
  function failed(err) { if (!err || err.error !== 'reauth_cancelled') window.UIFeedback.error(MM.api.messageOf(err, NO_ANSWER)); }

  /* Back to what the library gets, with Undo. What was changed here and not saved goes too. */
  function takeBack(v, button) {
    var t = info(v.arg);
    var was = t.profile_id;
    var over = t.overrides;
    var library = F.libraryName(t.library);
    button.disabled = true;
    var pid = v.pid;
    assign(t.ref, null, over && {}).then(function () {
      var rules = F.profile(pid);
      if (rules._title) without(pid);
      else Object.assign(rules, F.rules.fieldsOf(saved('profiles', 'id', pid)));
      F.changed();
      chosen[v.arg] = Object.assign({}, t, { profile_id: null, overrides: null });
      F.up();
      F.reload();
      window.UIFeedback.toast(t.name + ' gets the same as ' + library + ' now', {
        variant: 'success',
        action: { label: 'Undo', onClick: function () { give(t.ref, was, over).catch(failed); } }
      });
    }, function (err) {
      button.disabled = false;
      // Disabling it let go of the keyboard.
      button.focus({ preventScroll: true });
      failed(err);
    });
  }

  function back(v) {
    var t = info(v.arg);
    var library = libraryOf(t);
    v.body.querySelector('[data-unset]').textContent = unset(t) ? 'Not set yet, so nothing is downloaded. Choose a quality to set it.' : '';
    v.body.querySelector('[data-back]').innerHTML = (t.profile_id || t.overrides) && library && library.profile_id
      ? '<button type="button" class="btn yo-wide-btn" data-same-as>Same as ' + F.esc(F.libraryName(t.library)) + '</button>' : '';
  }

  /* Given a set since this page was read, on another device say. */
  function unknown(t) { return !!t.profile_id && !F.profile(t.profile_id); }

  function ladder(v) {
    v.pid = rulesFor(info(v.arg));
    v.body.innerHTML = F.head(v) + '<p class="stxf-foot stxf-foot--top" data-unset></p><div data-rules></div><div data-back></div>';
    v.card = F.rulesCard({ pid: function () { return v.pid; } });
    v.body.querySelector('[data-rules]').replaceWith(v.card.el);
    // With nothing set, a press on the choice the card starts at is a choice too.
    v.card.el.addEventListener('click', function (e) {
      if (!e.target.closest('[data-seg="pick"] button') || !unset(info(v.arg))) return;
      F.profile(v.pid)._picked = true;
      F.changed();
    });
    v.body.querySelector('[data-back]').addEventListener('click', function (e) {
      var button = e.target.closest('[data-same-as]');
      if (button) takeBack(v, button);
    });
    back(v);
  }

  /* No ladder: it would start from rules the title does not have, and Save would store them. */
  function unread(v) {
    v.card = null;
    v.body.innerHTML = F.head(v) + '<p class="stxf-foot" role="status">' + UNREAD + '</p>';
  }

  /* What stands in a view with no ladder, whose heading keeps the focus where the old one had it. */
  function put(v, draw) {
    var had = v.body.contains(document.activeElement);
    draw();
    if (had && !v.body.contains(document.activeElement)) v.body.querySelector('h2').focus({ preventScroll: true });
  }

  /* A title opened by its address, as its own page does, that neither the read nor a search told of. */
  function seek(v) {
    if (v.asking) return;
    v.asking = true;
    v.body.innerHTML = F.waiting(v);
    MM.api.get('/api/engine/quality-files/titles/tmdb-' + v.arg).then(function (got) {
      v.asking = false;
      chosen[v.arg] = got.title;
      put(v, function () { F.renderAll('data'); });
    }, function (err) {
      v.asking = false;
      put(v, function () {
        v.body.innerHTML = F.head(v) + (err && err.status === 404
          ? '<p class="stxf-foot" role="status">This title isn’t in your library or asked for.</p>'
          : '<div class="setg-card"><div class="tv-empty"><b>This title didn’t load.</b>' +
            '<button type="button" class="setg-retry" data-view-retry>Try again</button></div></div>');
      });
    });
  }

  F.register('title', {
    title: function (v) { var t = F.data && info(v.arg); return t ? t.name : F.title('settings/libraries'); },
    draw: function (v) {
      v.card = null;
      if (!info(v.arg)) { seek(v); return; }
      if (!unknown(info(v.arg))) { ladder(v); return; }
      v.body.innerHTML = F.head(v);
      F.reload().then(function () {
        if (!v.card && info(v.arg) && unknown(info(v.arg))) unread(v);
      });
    },
    /* A title picked from the search takes its place, so the frame sees no view opened and leaves
       the focus alone. The view can take it only once it is on its way in. */
    shown: function (v) {
      if (v.state.chosen && window.matchMedia('(min-width: 1000px)').matches) v.body.querySelector('h2').focus({ preventScroll: true });
    },
    redraw: function (v, why, ids) {
      var t = info(v.arg);
      if (!t) { seek(v); return; }
      if (unknown(t)) { unread(v); return; }
      if (!v.card) { ladder(v); return; }
      if (ids && ids[v.pid] !== undefined) v.pid = ids[v.pid];
      // Discarded, or given other rules elsewhere since.
      var rules = F.profile(v.pid);
      if (!rules || (!rules._title && (t.overrides || String(t.profile_id) !== String(v.pid)))) v.pid = rulesFor(t);
      v.card.sync();
      back(v);
    },
    gone: function (v) {
      var rules = F.draft && F.profile(v.pid);
      if (!rules || !rules._title || !F.untouched(rules)) return;
      without(v.pid);
      F.changed();
    }
  });

  F.titles = { group: group, dress: dress };
})();
