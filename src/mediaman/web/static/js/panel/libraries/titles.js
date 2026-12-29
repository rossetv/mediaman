/**
 * panel/libraries/titles.js — the titles with a quality of their own: their rows on the first view,
 * the search that chooses a title, the menu of the four steps and a title's finer rules.
 *
 * A title's own quality is rules of its own (`profile_id`), given to it as its own page does, and
 * what is laid over its rules (`overrides`). Rules that others follow too are never changed from
 * here: the title gets a copy, which then holds what they said.
 *
 *   F.titles.paint(box) draws the first view's group into *box*
 */
(function () {
  'use strict';

  var MM = window.MM;
  var F = MM.panel.libraries;
  var el = MM.dom.el;
  var LISTED = 8;
  var TYPED_MS = 200; // the pause after typing that asks
  var NO_ANSWER = 'mediaman didn’t answer. Try again.';

  var chosen = {}; // what a search, a press or its address told of a title the read does not list, by its arg
  var all = false;

  function arg(t) { return t.ref.replace(/^tmdb-/, ''); }

  /* The title an address names: {ref, kind, name, year, library, profile_id, overrides}, or null. */
  function info(at) {
    return (F.data ? F.data.own.filter(function (t) { return arg(t) === at; })[0] : null) || chosen[at] || null;
  }

  function libraryOf(t) { return t.library ? F.savedLibrary(t.library) : null; }

  /* The rules a title gets today, or null where nothing says. */
  function gets(t) {
    var library = libraryOf(t);
    var set = F.profile(t.profile_id || (library && library.profile_id));
    return set ? Object.assign({}, set, t.overrides) : null;
  }

  function named(rules) { return !rules ? 'Not set' : F.bars.pickOf(rules) ? F.bars.word(rules) : 'Your own'; }

  /* A title with no picture, or one that fails, is stood in for as everywhere else. */
  function poster(t) {
    var box = el('span', 'gl-poster', t.poster ? el('img', null, null, { src: t.poster, alt: '', loading: 'lazy', 'data-broken-on-error': '' }) : null,
      { 'aria-hidden': 'true' });
    var core = window.MMWatch && window.MMWatch.core;
    if (core && core.standIn) core.standIn(box, { title: t.name, ref: t.ref }, t.poster ? 'art' : '');
    return box;
  }

  /* ── The quality of one title ── */

  /* Rules only this title follows, so that a change to them is a change to it alone. */
  function alone(rules) {
    function uses(l) { return String(l.profile_id) === String(rules.id); }
    return rules.titles.length === 1 && !F.rules.isDefault(rules) && !F.saved.libraries.some(uses) && !F.draft.libraries.some(uses);
  }

  /* The rules to change for *t*: its own where no other follows them and nothing is laid over
     them, else new ones that start at what it gets today and are not stored unless changed. */
  function rulesFor(t) {
    var own = t.profile_id && F.profile(t.profile_id);
    if (own && !t.overrides && alone(own)) return own.id;
    var draft = F.draft.profiles.filter(function (p) { return p._title && p._title.ref === t.ref; })[0];
    if (draft) return draft.id;
    var library = libraryOf(t);
    var today = F.savedProfile(t.profile_id || (library && library.profile_id));
    var fields = today ? F.rules.fieldsOf(today) : F.rules.starting(t.kind);
    return F.addProfile(Object.assign(fields, t.overrides, { kind: t.kind, name: F.freeName(t.name),
      _title: { ref: t.ref, name: t.name, overridden: !!t.overrides, was: { profile_id: t.profile_id, overrides: t.overrides } } }));
  }

  function without(pid) {
    F.draft.profiles = F.draft.profiles.filter(function (p) { return p.id !== pid; });
  }

  function choose(t, pick) {
    var pid = rulesFor(t);
    var rules = F.profile(pid);
    var list = F.data.qualities[t.kind];
    Object.assign(rules, F.bars.pick(rules, list, pick.id));
    // Choosing the step it stands on is a choice too.
    if (rules._title) rules._title.picked = true;
    F.changed(t.name + ' is looked for in ' + pick.name + '.');
  }

  /* A change to what a title is fetched by. */
  function assign(ref, id, overrides) {
    var choice = { profile_id: id };
    if (overrides) choice.overrides = overrides;
    return MM.api.post(F.manage(ref), choice);
  }

  /* Back to what the library gets, with Undo. */
  function takeBack(t) {
    var was = t.profile_id;
    var over = t.overrides;
    var library = F.libraryName(t.library);
    var drafts = F.draft.profiles.filter(function (p) { return p._title && p._title.ref === t.ref; });
    drafts.forEach(function (p) { without(p.id); });
    return MM.save.through({
      send: function () {
        return assign(t.ref, null, over && {}).then(function () {
          chosen[arg(t)] = Object.assign({}, t, { profile_id: null, overrides: null });
          return F.load();
        });
      },
      back: function () { return assign(t.ref, was, over).then(F.load); },
      still: function () {
        return MM.api.get('/api/engine/quality-files').then(function (data) {
          var own = data.own.some(function (o) { return o.ref === t.ref && (o.profile_id || o.overrides); });
          return own ? F.load().then(function () { return false; }) : true;
        });
      },
      said: t.name + ' gets the same as ' + library + ' now'
    });
  }

  /* The four steps, the library's own, and the finer rules one page deeper. */
  function menu(button, t, then) {
    var rules = gets(t);
    var library = libraryOf(t);
    var theirs = library && F.profile(library.profile_id);
    var common = theirs && F.bars.pickOf(theirs);
    var own = !!(t.profile_id || t.overrides);
    var mine = rules && F.bars.pickOf(rules);
    var items = F.bars.picks.map(function (p) {
      return { value: p.id, label: p.name, sub: common && common.id === p.id ? 'As the library' : '', changes: true };
    });
    if (own && theirs) items.push({ value: 'library', label: 'Use the library’s', changes: true });
    items.push({ value: 'more', label: 'Finer rules' });
    MM.parts.menu(button, items, own && mine ? mine.id : '-', function (value) {
      if (value === 'library') { takeBack(t); return; }
      if (value === 'more') {
        chosen[arg(t)] = t;
        MM.you.go(F.BASE + '/title-' + arg(t));
        return;
      }
      choose(t, F.bars.picks.filter(function (p) { return p.id === value; })[0]);
      if (then) then();
    });
  }

  /* A title's row, which opens its menu; *icon* shows whether it has a quality of its own. */
  function row(t, value, icon, then) {
    var library = libraryOf(t);
    var theirs = library && F.profile(library.profile_id);
    var sub = library ? F.libraryName(t.library) + (icon === 'i-chevron-down' && theirs ? ', others are ' + named(theirs) : '')
      : t.kind === 'movie' ? 'Film' : 'Show';
    if (t.year && !library) sub = t.year + ' · ' + sub;
    var button = el('button', 'gl-row', [
      poster(t),
      el('span', 'gl-row__t', [t.name, el('small', null, sub)]),
      el('span', 'gl-row__v', value),
      MM.dom.icon(icon)
    // Back from its finer rules, the keyboard comes to this row again.
    ], { type: 'button', 'data-ref': t.ref, 'data-you-from': F.BASE + '/title-' + arg(t) });
    button.addEventListener('click', function () { menu(button, info(arg(t)) || t, then); });
    return button;
  }

  /* ── The first view's group ── */

  function paint(box) {
    var own = F.data.own.filter(gets);
    var show = all || own.length <= LISTED ? own : own.slice(0, LISTED);
    var signature = JSON.stringify([all, show.map(function (t) { return [t, named(gets(t)), F.libraryName(t.library)]; })]);
    if (box.getAttribute('data-shown') === signature) return;
    box.setAttribute('data-shown', signature);
    var held = box.contains(document.activeElement) && document.activeElement.getAttribute('data-ref');
    var rows = show.map(function (t) { return row(t, named(gets(t)), 'i-chevron-down'); });
    if (show.length < own.length) {
      var rest = el('button', 'gl-row', el('span', 'gl-row__t', 'Show all ' + own.length), { type: 'button' });
      rest.addEventListener('click', function () {
        all = true;
        paint(box);
        var next = box.querySelectorAll('[data-ref]')[LISTED];
        if (next) next.focus({ preventScroll: true });
      });
      rows.push(rest);
    }
    rows.push(el('button', 'gl-row lb-add', [
      el('span', 'gl-ico', MM.dom.icon('i-plus')), el('span', 'gl-row__t', 'Choose a title'), MM.dom.icon('i-chevron-right')
    ], { type: 'button', 'data-you-go': F.BASE + '/choose' }));
    box.replaceChildren.apply(box, rows);
    var back = held && box.querySelector('[data-ref="' + held + '"]');
    if (back) back.focus({ preventScroll: true });
  }

  F.titles = { paint: paint };

  /* ── Choosing a title ── */

  F.register('choose', {
    title: function () { return 'Choose a title'; },
    build: function (v) {
      var found = [];
      var more = false;
      var asked = 0;
      var timer = null;
      var input = el('input', 'gl-field', null, {
        type: 'text', maxlength: '100', 'aria-label': 'Search your titles', placeholder: 'Search your titles', autocomplete: 'off', spellcheck: 'false'
      });
      var out = el('div', 'gl-group lb-found');
      var none = el('p', 'gl-note', null, { role: 'status' });
      v.body.textContent = '';
      v.body.append(el('label', 'lb-find', [MM.dom.icon('i-magnifying-glass'), input]), out, none);
      out.hidden = none.hidden = true;

      function say(words) {
        none.textContent = words;
        none.hidden = !words;
      }

      /* The titles with no quality of their own. Drawn anew only where they changed, so the
         keyboard keeps its row. */
      function show() {
        var hit = found.filter(function (t) {
          var own = info(arg(t));
          return !own || !(own.profile_id || own.overrides);
        });
        var signature = JSON.stringify([more, hit.map(function (t) { return [t.ref, named(gets(t)), F.libraryName(t.library)]; })]);
        out.hidden = !hit.length && !more;
        if (out.getAttribute('data-shown') === signature) return;
        out.setAttribute('data-shown', signature);
        var rows = hit.map(function (t) {
          return row(t, named(gets(t)), 'i-plus', function () {
            input.value = '';
            ask();
            MM.you.up();
          });
        });
        if (more) {
          var next = el('button', 'gl-row', el('span', 'gl-row__t', 'Show more'), { type: 'button' });
          next.addEventListener('click', function () { further(next); });
          rows.push(next);
        }
        out.replaceChildren.apply(out, rows);
      }

      function read(offset) {
        return MM.api.get('/api/engine/quality-files/titles?q=' + encodeURIComponent((input.value || '').trim()) + '&offset=' + offset);
      }

      function keep(titles) {
        titles.forEach(function (t) { chosen[arg(t)] = t; });
      }

      function further(button) {
        var turn = ++asked;
        var from = out.querySelectorAll('[data-ref]').length;
        var done = MM.parts.wait(button, 'Loading…');
        read(found.length).then(function (got) {
          if (turn !== asked) return;
          done();
          keep(got.titles);
          found = found.concat(got.titles);
          more = !!got.more;
          show();
          say('');
          var first = out.querySelectorAll('[data-ref]')[from];
          if (first) first.focus({ preventScroll: true });
        }, function () {
          if (turn !== asked) return;
          done();
          say(NO_ANSWER);
        });
      }

      function ask() {
        var term = (input.value || '').trim();
        var turn = ++asked;
        if (!found.length) say('Loading');
        read(0).then(function (got) {
          if (turn !== asked) return; // typed on since
          found = got.titles;
          more = !!got.more;
          keep(found);
          show();
          say(found.length ? '' : term ? 'No title of yours is called that.' : 'No titles to choose from yet.');
        }, function () {
          if (turn === asked) say(NO_ANSWER);
        });
      }

      input.addEventListener('input', function () {
        clearTimeout(timer);
        timer = setTimeout(ask, TYPED_MS);
      });
      v.show = show;
      v.focus = function () {
        if (!window.matchMedia('(pointer: coarse)').matches) input.focus({ preventScroll: true });
      };
      setTimeout(v.focus, 300);
      ask();
    },
    sync: function (v) { v.show(); }
  });

  /* ── A title's finer rules ── */

  /* Given a set since this page was read, on another device say. */
  function unknown(t) { return !!t.profile_id && !F.profile(t.profile_id); }

  function say(v, words, retry) {
    v.form = null;
    v.body.textContent = '';
    v.body.appendChild(el('p', 'gl-note', words, { role: 'status' }));
    if (retry) v.body.appendChild(el('button', 'gl-btn', 'Try again', { type: 'button', 'data-retry': '' }));
  }

  /* A title opened by its address that neither the read nor a search told of. */
  function seek(v) {
    if (v.asking) return;
    v.asking = true;
    say(v, 'Loading');
    MM.api.get('/api/engine/quality-files/titles/tmdb-' + v.arg).then(function (got) {
      v.asking = false;
      chosen[v.arg] = got.title;
      v.built = false;
      F.renderAll();
    }, function (err) {
      v.asking = false;
      say(v, err && err.status === 404 ? 'This title isn’t in your library or asked for.' : 'This title didn’t load.', !(err && err.status === 404));
    });
  }

  function ladder(v, t) {
    v.pid = rulesFor(t);
    var form = v.form = F.rulesForm({ pid: function () { return v.pid; } });
    v.unset = el('p', 'gl-note');
    v.same = el('button', 'gl-btn', '', { type: 'button', 'data-changes': '' });
    v.same.addEventListener('click', function () {
      takeBack(info(v.arg)).then(function (result) {
        if (result.saved) MM.you.up();
      });
    });
    v.body.textContent = '';
    v.body.append.apply(v.body, [form.alerts, v.unset, el('div', 'gl-group', [form.quality, form.language])]
      .concat(F.more(form.more), v.same));
    // With nothing set, a press on the choice the page starts at is a choice too.
    form.quality.addEventListener('click', function (e) {
      var now = info(v.arg);
      var button = e.target.closest('.aio-seg-b');
      if (!button || !now || gets(now)) return;
      choose(now, F.bars.picks.filter(function (p) { return p.id === button.getAttribute('data-v'); })[0]);
    });
  }

  F.register('title', {
    title: function (v) {
      var t = info(v.arg);
      return t ? t.name : 'Libraries';
    },
    build: function (v) {
      v.form = null;
      var t = info(v.arg);
      if (!t) seek(v);
      else if (unknown(t)) {
        say(v, 'This title’s quality couldn’t be read. Try again.', true);
        F.load();
      } else ladder(v, t);
    },
    sync: function (v) {
      var t = info(v.arg);
      if (!t) return;
      if (!v.form) {
        if (!unknown(t)) ladder(v, t);
        else return;
      }
      // Saved, or given other rules elsewhere since.
      var rules = F.profile(v.pid);
      if (!rules || (!rules._title && (t.overrides || String(t.profile_id) !== String(v.pid)))) v.pid = rulesFor(t);
      var library = libraryOf(t);
      v.unset.textContent = gets(t) ? '' : 'Not set yet, so nothing is downloaded. Choose a quality to set it.';
      v.unset.hidden = !v.unset.textContent;
      v.same.hidden = !((t.profile_id || t.overrides) && library && library.profile_id);
      v.same.textContent = library ? 'Same as ' + F.libraryName(t.library) : '';
      v.form.sync();
    },
    leave: function (v) {
      if (F.draft) F.rules.mendSizes();
      var rules = F.draft && F.profile(v.pid);
      if (rules && rules._title && F.untouched(rules)) {
        without(v.pid);
        v.built = false;
      }
    }
  });
})();
