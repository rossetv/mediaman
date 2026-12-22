/**
 * settings/files/core.js — Quality & Files: the state, the views, the save bar, sending late
 * and the small parts the views are made of. All of it is MM.settings.files (F below).
 *
 * A view registers under a name, and its address picks it (v.arg is the id):
 *   home `settings/files`, library `…/library-<id>` (also under `…/turned`), rules `…/rules-<id>`,
 *   new, doubts, turned, paths.
 *
 *   F.register(name, {
 *     title(v),                 its heading and the bar's title, from v.arg alone
 *     draw(v),                  fills v.body, only once what the server holds has been read
 *     exists(v),                optional: false sends a gone id back to the home view
 *     redraw(v, why, ids),      optional ('back', 'data', 'discard', 'saved'); else draw again
 *     shown(v), gone(v),        optional: on screen after its first draw; left
 *     refused(v, at, message),  optional: a save was refused; at is {profile} or {library}
 *   })
 *   v = {name, arg, path, body, el (what scrolls), state}
 *
 * Draw: start with F.head(v, sub). A button with data-you-go="settings/files/…" opens a view and
 * gets the focus back; F.open(path, state) does the same and hands the view v.state. F.up() goes
 * back one view.
 *
 * Read F.data (the GET body), F.plex (GET /api/engine/libraries), F.saved and F.draft (both
 * {profiles, libraries} as the server has them) afresh each time: a read or a save replaces the
 * objects. To change something, change F.draft and call F.changed(); the bar and the save are
 * core's. F.save() is the bar's Save for a button in a view: it resolves true once stored, false
 * where it was not (the bar says why). F.reload() reads again and resolves once that has ended,
 * well or not. New rules: F.addProfile(fields) returns their id. A library set up by the draft is a new
 * entry in F.draft.libraries. A key starting with _ is never sent. `ids` in redraw('saved') maps
 * the ids of new rules to those the server gave them. F.checks takes functions that return
 * {message, at} to stop a save.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var BASE = 'settings/files';
  var API = '/api/engine/quality-files';
  var LEAVE_MS = 270; // a view's slide (--dur-slow) has ended
  var SAVED_MS = 1400;
  var KEEPALIVE_MAX = 60000; // the browser refuses more than 64 KB of a request that outlives its page
  var NO_ANSWER = 'mediaman didn’t answer. Your changes are still here.';
  // Rules' fields that are the server's to say.
  var SERVERS = ['id', 'own_of', 'libraries', 'titles', 'for_titles'];
  var LIBRARY = ['kind', 'profile_id', 'root_folder_id', 'new_folder', 'series_type_default', 'monitor_new'];

  var F = MM.settings.files = { data: null, plex: null, saved: null, draft: null, checks: [] };

  var views = {};
  var stack = []; // the views on show, the home view first
  var states = {}; // what F.open handed to a view not yet drawn, by its path
  var fresh = {}; // new rules as they were added, by id
  var added = 0;
  var pending = []; // what waits for its toast to go
  var root = null;
  var bar = null;
  var showing = false;
  var loading = null;
  var failed = false;
  var saving = false;
  var underWay = null; // the save the bar is on, a Promise of whether it was stored
  var hideTimer = null;
  var lastIn = null;

  /* ── Small parts ── */

  function esc(text) {
    return String(text === null || text === undefined ? '' : text)
      .replace(/[&<>"']/g, function (c) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
      });
  }

  function ico(name, cls) {
    return '<svg class="ico' + (cls ? ' ' + cls : '') + '" aria-hidden="true" focusable="false"><use href="#' + name + '"/></svg>';
  }

  function plural(n, word) { return n.toLocaleString('en-GB') + ' ' + word + (n === 1 ? '' : 's'); }

  function join(list) {
    return list.length < 2 ? list.join('') : list.slice(0, -1).join(', ') + ' and ' + list[list.length - 1];
  }

  function still() { return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches); }
  function wide() { return !!(window.matchMedia && window.matchMedia('(min-width: 1000px)').matches); }

  function row(label, sub, control, attrs) {
    return '<div class="setg-row"' + (attrs ? ' ' + attrs : '') + '><div><div class="setg-row-lbl">' + label + '</div>' +
      (sub ? '<div class="setg-row-sub">' + sub + '</div>' : '') + '</div><div>' + control + '</div></div>';
  }

  function tog(key, on, label) {
    return '<span class="tog' + (on ? ' on' : '') + '" role="switch" tabindex="0" aria-checked="' + !!on +
      '" aria-label="' + esc(label) + '" data-tog="' + key + '"></span>';
  }

  function setTog(el, on) {
    el.classList.toggle('on', !!on);
    el.setAttribute('aria-checked', String(!!on));
  }

  function wireTog(el, changed) {
    function flip() {
      var on = !el.classList.contains('on');
      setTog(el, on);
      changed(on);
    }
    el.addEventListener('click', flip);
    el.addEventListener('keydown', function (e) {
      if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); flip(); }
    });
  }

  /* A choice of a few; *options* are [value, label]. A value none of them has lights none. */
  function seg(key, options, value, label) {
    var at = options.map(function (o) { return o[0]; }).indexOf(value);
    return '<div class="aio-seg stx-seg" role="radiogroup" aria-label="' + esc(label) + '" data-seg="' + key +
      '" style="--c:' + options.length + ';--i:' + Math.max(0, at) + '"' + (at < 0 ? ' data-none' : '') +
      '><span class="aio-seg-thumb" aria-hidden="true"></span>' + options.map(function (o, i) {
        return '<button type="button" class="aio-seg-b" role="radio" data-v="' + esc(o[0]) + '" aria-checked="' + (i === at) +
          '" tabindex="' + (i === Math.max(0, at) ? 0 : -1) + '">' + esc(o[1]) + '</button>';
      }).join('') + '</div>';
  }

  function setSeg(el, value) {
    var buttons = Array.prototype.slice.call(el.querySelectorAll('.aio-seg-b'));
    var at = buttons.map(function (b) { return b.getAttribute('data-v'); }).indexOf(value);
    if (at < 0) el.setAttribute('data-none', '');
    else { el.removeAttribute('data-none'); el.style.setProperty('--i', at); }
    buttons.forEach(function (b, i) {
      b.setAttribute('aria-checked', String(i === at));
      b.setAttribute('tabindex', i === Math.max(0, at) ? '0' : '-1');
    });
  }

  function wireSeg(el, changed) {
    el.addEventListener('click', function (e) {
      var b = e.target.closest('.aio-seg-b');
      if (!b) return;
      setSeg(el, b.getAttribute('data-v'));
      changed(b.getAttribute('data-v'));
    });
    el.addEventListener('keydown', function (e) {
      var by = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
      if (!by) return;
      e.preventDefault();
      var buttons = Array.prototype.slice.call(el.querySelectorAll('.aio-seg-b'));
      var next = buttons[(buttons.indexOf(document.activeElement) + by + buttons.length) % buttons.length];
      next.focus();
      next.click();
    });
  }

  function foldHtml(inner, open, attrs) {
    return '<div class="setg-fold' + (open ? '' : ' is-shut') + '"' + (attrs ? ' ' + attrs : '') +
      '><div class="setg-fold-inner">' + inner + '</div></div>';
  }

  function fold(el, open, now) {
    if (el.classList.contains('is-shut') === !open) return;
    if (now || still()) { el.classList.toggle('is-shut', !open); return; }
    el.classList.add('is-moving');
    void el.offsetHeight;
    el.classList.toggle('is-shut', !open);
    clearTimeout(el.foldTimer);
    el.foldTimer = setTimeout(function () { el.classList.remove('is-moving'); }, LEAVE_MS);
  }

  /* Folds a row or card away and takes it out; the Promise settles once it is gone. */
  function leave(node) {
    return new Promise(function (done) {
      if (still()) { node.remove(); done(); return; }
      node.style.height = node.offsetHeight + 'px';
      node.classList.add('stx-leaving');
      void node.offsetHeight;
      node.style.height = 0;
      setTimeout(function () { node.remove(); done(); }, LEAVE_MS);
    });
  }

  /* ── The draft ── */

  function clone(value) { return JSON.parse(JSON.stringify(value)); }
  function same(a, b) { return JSON.stringify(a === undefined ? null : a) === JSON.stringify(b === undefined ? null : b); }
  function picked(data) { return { profiles: clone(data.profiles), libraries: clone(data.libraries) }; }
  function isNew(id) { return /^new-/.test(String(id)); }

  function profileIn(list, id) {
    return list.filter(function (p) { return String(p.id) === String(id); })[0] || null;
  }

  function libraryIn(list, id) {
    return list.filter(function (l) { return String(l.plex_library_id) === String(id); })[0] || null;
  }

  function fieldsOf(profile, was) {
    var out = {};
    Object.keys(profile).forEach(function (key) {
      if (SERVERS.indexOf(key) === -1 && key.charAt(0) !== '_' && (!was || !same(profile[key], was[key]))) {
        out[key] = profile[key];
      }
    });
    return out;
  }

  function libraryOut(entry) {
    return {
      plex_library_id: entry.plex_library_id,
      kind: entry.kind,
      profile: entry.profile_id === null || entry.profile_id === undefined ? null : String(entry.profile_id),
      root_folder_id: entry.root_folder_id === undefined ? null : entry.root_folder_id,
      new_folder: entry.new_folder || null,
      series_type_default: entry.series_type_default || 'standard',
      monitor_new: entry.monitor_new || 'all'
    };
  }

  /* What a save of *mine* over *base* sends. New rules nobody uses are not sent while they have no
     name and are a library's copy, or are still as they were added. */
  function changes(base, mine) {
    var profiles = [];
    mine.profiles.forEach(function (p) {
      var was = profileIn(base.profiles, p.id);
      if (was) {
        var changed = fieldsOf(p, was);
        if (Object.keys(changed).length) profiles.push(Object.assign({ key: String(p.id) }, changed));
        return;
      }
      var used = mine.libraries.some(function (l) { return String(l.profile_id) === String(p.id); });
      if (!used && !String(p.name || '').trim() && (p.for_library || fresh[p.id] === JSON.stringify(p))) return;
      profiles.push(Object.assign({ key: String(p.id) }, fieldsOf(p)));
    });
    var libraries = mine.libraries.filter(function (l) {
      var was = libraryIn(base.libraries, l.plex_library_id);
      return !was || LIBRARY.some(function (key) { return !same(l[key], was[key]); });
    }).map(libraryOut);
    return { profiles: profiles, libraries: libraries };
  }

  /* *onto*, with what *mine* changed since *base*. *ids* names what new rules *base* sent are now. */
  function rebase(base, mine, onto, ids) {
    var next = clone(onto);
    function now(id) { return ids && ids[id] !== undefined ? ids[id] : id; }
    var diff = changes(base, mine);
    diff.profiles.forEach(function (change) {
      var target = profileIn(next.profiles, now(change.key));
      if (!target) return;
      var fields = Object.assign({}, change);
      delete fields.key;
      Object.assign(target, fields);
    });
    mine.profiles.forEach(function (p) {
      if (isNew(p.id) && !(ids && ids[p.id] !== undefined) && !profileIn(next.profiles, p.id)) next.profiles.push(clone(p));
    });
    diff.libraries.forEach(function (change) {
      var entry = clone(libraryIn(mine.libraries, change.plex_library_id));
      entry.profile_id = now(entry.profile_id);
      var had = libraryIn(next.libraries, change.plex_library_id);
      if (had) Object.assign(had, entry);
      else next.libraries.push(entry);
    });
    return next;
  }

  /* The ids the server gave the new rules that *sent* held: by the library that uses them, else by name. */
  function idsOf(sent, answer) {
    var ids = {};
    sent.profiles.forEach(function (p) {
      if (!isNew(p.id)) return;
      var user = sent.libraries.filter(function (l) { return l.profile_id === p.id; })[0];
      var entry = user && libraryIn(answer.libraries, user.plex_library_id);
      var named = !entry && answer.profiles.filter(function (q) {
        return q.kind === p.kind && q.name === String(p.name || '').trim();
      })[0];
      if (entry) ids[p.id] = entry.profile_id;
      else if (named) ids[p.id] = named.id;
    });
    return ids;
  }

  function isDirty() {
    if (!F.saved) return false;
    var diff = changes(F.saved, F.draft);
    return !!(diff.profiles.length || diff.libraries.length);
  }

  function addProfile(fields) {
    added += 1;
    var profile = Object.assign({ id: 'new-' + added, own_of: null, libraries: [], titles: [], for_titles: false }, fields);
    F.draft.profiles.push(profile);
    fresh[profile.id] = JSON.stringify(profile);
    return profile.id;
  }

  /* A library's name: Plex's, or what it is while Plex is away. */
  function libraryName(id) {
    var listed = F.plex ? libraryIn(F.plex.libraries, id) : null;
    if (listed && listed.title) return listed.title;
    var entry = F.draft ? libraryIn(F.draft.libraries, id) : null;
    var kind = entry ? entry.kind : listed && listed.suggested_kind;
    var word = { movie: 'Film library', tv: 'TV library', anime: 'Anime library' }[kind] || 'Library';
    var alike = (F.draft ? F.draft.libraries : []).filter(function (l) { return l.kind === kind; });
    var at = alike.indexOf(entry);
    return at > 0 ? word + ' ' + (at + 1) : word;
  }

  /* ── The entry in the list of sections ── */

  function nav() {
    var sub = root && root.querySelector('.stx-link[data-sec="files"] .stx-link__sub');
    if (!sub || !F.data) return;
    var lost = F.data.roots.filter(function (r) { return r.exists === false && r.libraries.length; })[0];
    var doubts = F.data.doubts.episodes;
    var unset = !F.saved.libraries.length && F.plex && F.plex.libraries.length;
    sub.textContent = lost ? lost.path + ' can’t be found'
      : doubts ? plural(doubts, 'episode') + ' to check'
        : unset ? 'Not set up yet' : 'How good, and where it goes';
    sub.classList.toggle('is-bad', !!lost);
    sub.classList.toggle('is-warn', !lost && !!doubts);
  }

  /* ── The views ── */

  function register(name, view) { views[name] = view; }

  /* The views a path stands for, the home view first; null where it names one there is not. */
  function chainOf(path) {
    var parts = String(path).split('/').slice(2);
    var at = BASE;
    var chain = [{ name: 'home', arg: null, path: BASE }];
    for (var i = 0; i < parts.length; i++) {
      var m = /^(library|rules)-(.+)$/.exec(parts[i]);
      at += '/' + parts[i];
      chain.push({ name: m ? m[1] : parts[i], arg: m ? m[2] : null, path: at });
    }
    return chain.every(function (v) { return views[v.name]; }) ? chain : null;
  }

  function title(path) {
    var chain = chainOf(path);
    var v = chain && chain[chain.length - 1];
    if (!v || v.name === 'home' || !F.data) return 'Quality & Files';
    return views[v.name].title(v);
  }

  function head(v, sub) {
    var above = v.path === BASE ? '' : v.path.split('/').slice(0, -1).join('/');
    return '<div class="setg-block-hd">' +
      (above ? '<button type="button" class="stx-up" data-files-up>' + ico('i-chevron-left') + '<span>' + esc(title(above)) + '</span></button>' : '') +
      '<h2 tabindex="-1">' + esc(title(v.path)) + '</h2>' + (sub ? '<span class="sub">' + sub + '</span>' : '') + '</div>';
  }

  function waiting(v) {
    if (failed) {
      return head(v) + '<div class="setg-card"><div class="tv-empty"><b>These didn’t load.</b>' +
        '<button type="button" class="setg-retry" data-files-retry>Try again</button></div></div>';
    }
    return head(v) + '<div class="yo-group" aria-busy="true">' + [90, 130, 110].map(function (width) {
      return '<div class="yo-row stx-skel"><span class="skel yo-row__ico"></span><span class="yo-row__label">' +
        '<span class="skel skel--line" style="width:' + width + 'px"></span>' +
        '<span class="skel skel--line" style="width:' + (width + 60) + 'px"></span></span></div>';
    }).join('') + '</div><span class="sr-only" role="status">Loading</span>';
  }

  function render(v, why, ids) {
    var view = views[v.name];
    if (!F.data) {
      v.body.innerHTML = waiting(v);
      v.drawn = false;
      return;
    }
    if (view.exists && !view.exists(v)) {
      // After the step under way: the pane takes one at a time.
      setTimeout(function () { if (showing && stack.indexOf(v) !== -1) MM.you.go(BASE, { replace: true }); }, 0);
      return;
    }
    v.body.closest('.stx-sec').setAttribute('aria-label', title(v.path));
    if (!v.drawn) {
      v.drawn = true;
      view.draw(v);
      if (view.shown) window.requestAnimationFrame(function () { view.shown(v); });
    } else if (view.redraw) {
      view.redraw(v, why, ids);
    } else {
      var at = v.el.scrollTop;
      view.draw(v);
      v.el.scrollTop = at;
    }
  }

  function renderAll(why, ids) {
    stack.forEach(function (v) { render(v, why, ids); });
    if (showing && MM.you) MM.you.retitle();
  }

  function push(spec, animate) {
    var v = { name: spec.name, arg: spec.arg, path: spec.path, state: states[spec.path] || {} };
    delete states[spec.path];
    if (!stack.length) {
      v.el = root.querySelector('.stx__body');
      v.body = root.querySelector('.stx-sec[data-sec="files"] [data-files]');
    } else {
      var panel = document.createElement('div');
      panel.className = 'stx__body stx__body--view' + (animate ? ' is-ahead' : '');
      panel.innerHTML = '<section class="stx-sec is-on"><div data-files></div></section>';
      root.insertBefore(panel, stack[stack.length - 1].el.nextSibling);
      v.el = panel;
      v.body = panel.querySelector('[data-files]');
    }
    stack.push(v);
    render(v);
    if (animate && stack.length > 1) {
      void v.el.offsetWidth;
      v.el.classList.remove('is-ahead');
    }
  }

  function pop(animate) {
    var v = stack.pop();
    if (views[v.name].gone && v.drawn) views[v.name].gone(v);
    v.el.inert = true;
    if (!animate || still()) { v.el.remove(); return; }
    v.el.classList.add('is-ahead');
    setTimeout(function () { v.el.remove(); }, LEAVE_MS);
  }

  function sync(chain, animate) {
    var had = stack.length;
    var kept = 0;
    while (kept < stack.length && kept < chain.length && stack[kept].path === chain[kept].path) kept++;
    while (stack.length > Math.max(kept, 1)) pop(animate);
    var back = animate && had > stack.length && chain.length === stack.length;
    chain.slice(stack.length).forEach(function (spec) { push(spec, animate); });
    var top = stack[stack.length - 1];
    if (back) render(top, 'back');
    stack.forEach(function (v) {
      v.el.classList.toggle('is-under', v !== top);
      // The section list keeps the home view's panel inert while another section shows.
      if (showing) v.el.inert = v !== top;
    });
    // On a wide screen the pane's title says Settings, so the focus goes to the view's own.
    var heading = animate && wide() && stack.length > had && top.el.querySelector('h2');
    if (heading) heading.focus({ preventScroll: true });
  }

  function open(path, state) {
    states[path] = state;
    MM.you.go(path);
  }

  /* ── The save bar ── */

  function part(sel) { return bar.querySelector(sel); }

  function button(label, busy) {
    var b = part('[data-save]');
    b.textContent = label;
    if (busy) b.insertAdjacentHTML('afterbegin', '<span class="btn-spinner"></span>');
    b.disabled = !!busy;
    part('[data-discard]').hidden = !!busy;
  }

  function say(message, note) {
    part('.sb-msg').textContent = message;
    part('.stx-save__note').textContent = note;
  }

  function tellPage() {
    if (MM.settings.savebar && MM.settings.savebar.tellPage) MM.settings.savebar.tellPage();
  }

  function hideBar() {
    if (!bar.classList.contains('on')) return;
    bar.classList.remove('on', 'is-error');
    bar.classList.add('is-leaving');
    hideTimer = setTimeout(function () { bar.classList.remove('is-leaving', 'is-saved'); }, still() ? 0 : 210);
  }

  function changedNames(diff) {
    var profiles = diff.profiles.map(function (p) { return p.key; });
    var entries = diff.libraries.map(function (l) { return String(l.plex_library_id); });
    var out = F.draft.libraries.filter(function (l) {
      return entries.indexOf(String(l.plex_library_id)) !== -1 || profiles.indexOf(String(l.profile_id)) !== -1;
    }).map(function (l) { return libraryName(l.plex_library_id); });
    F.draft.profiles.forEach(function (p) {
      var used = F.draft.libraries.some(function (l) { return String(l.profile_id) === String(p.id); });
      if (!used && profiles.indexOf(String(p.id)) !== -1) out.push(String(p.name || '').trim() || 'New rules');
    });
    return out;
  }

  function isSetup(diff) {
    return diff.libraries.some(function (l) { return !libraryIn(F.saved.libraries, l.plex_library_id); });
  }

  /* The bar as the draft has it now. */
  function changed() {
    if (!bar || saving || !F.saved) return;
    var diff = changes(F.saved, F.draft);
    if (diff.profiles.length || diff.libraries.length) {
      clearTimeout(hideTimer);
      bar.classList.remove('is-leaving', 'is-saved', 'is-error');
      bar.classList.add('on');
      var names = changedNames(diff);
      var setup = isSetup(diff);
      say(setup ? 'Ready to set up' : 'Unsaved changes',
        names.length > 2 ? names[0] + ' and ' + (names.length - 1) + ' more' : join(names));
      button(setup ? 'Set Up' : 'Save Settings');
    } else if (!bar.classList.contains('is-saved')) {
      hideBar();
    }
    tellPage();
  }

  function fail(message, label, at) {
    bar.classList.add('is-error', 'on');
    say('Not saved', message);
    button(label || 'Try Again');
    var v = stack[stack.length - 1];
    if (at && v && v.drawn && views[v.name].refused) views[v.name].refused(v, at, message);
    tellPage();
  }

  function howLong(seconds) {
    return seconds < 5400 ? plural(Math.ceil(seconds / 60), 'minute') : plural(Math.round(seconds / 3600), 'hour');
  }

  function countDown(seconds, done) {
    if (seconds <= 0) { saving = false; done(); return; }
    say('A lot of changes at once', 'Saving in ' + seconds + ' s');
    setTimeout(function () { countDown(seconds - 1, done); }, 1000);
  }

  // A save leaves nothing in the bar to press: a keyboard's focus goes back where it was working.
  function giveFocusBack() {
    var active = document.activeElement;
    if (active && active !== document.body && !bar.contains(active)) return;
    var top = stack[stack.length - 1];
    var to = lastIn && document.body.contains(lastIn) ? lastIn : top && top.el.querySelector('h2');
    if (to) to.focus({ preventScroll: true });
  }

  function save(fromKeyboard) {
    if (!saving) underWay = send(fromKeyboard);
    return underWay;
  }

  function send(fromKeyboard) {
    if (!F.saved) return Promise.resolve(false);
    for (var i = 0; i < F.checks.length; i++) {
      var no = F.checks[i]();
      if (no) { fail(no.message, part('[data-save]').textContent, no.at); return Promise.resolve(false); }
    }
    var sent = clone(F.draft);
    var body = changes(F.saved, sent);
    if (!body.profiles.length && !body.libraries.length) { changed(); return Promise.resolve(true); }
    var setup = isSetup(body);
    saving = true;
    clearTimeout(hideTimer);
    bar.classList.remove('is-leaving', 'is-saved', 'is-error');
    bar.classList.add('on');
    say(setup ? 'Ready to set up' : 'Unsaved changes', part('.stx-save__note').textContent);
    button('Saving…', true);
    tellPage();
    return MM.reauth.run(function () { return MM.api.post(API, body); }, { title: 'Confirm it’s you' }).then(function (answer) {
      var ids = idsOf(sent, answer);
      F.draft = rebase(sent, F.draft, picked(answer), ids);
      F.data = answer;
      F.saved = picked(answer);
      saving = false;
      // Before the views redraw: one that calls changed() must not take the bar away.
      bar.classList.add('is-saved');
      renderAll('saved', ids);
      nav();
      if (isDirty()) { changed(); return true; }
      say('Saved', answer.trial ? 'Nothing is downloaded on trial.' : 'Counts from the next search.');
      button('Saved ✓');
      part('[data-save]').disabled = true;
      part('[data-discard]').hidden = true;
      if (fromKeyboard) giveFocusBack();
      hideTimer = setTimeout(function () { hideBar(); tellPage(); }, SAVED_MS);
      return true;
    }).catch(function (err) {
      var wait = err && err.status === 429 && err.data && err.data.retry_after;
      if (wait && wait <= 60) {
        return new Promise(function (done) {
          countDown(Math.ceil(wait), function () { done(send(fromKeyboard)); });
        });
      }
      saving = false;
      if (err && err.error === 'reauth_cancelled') fail('Confirm it’s you to save.', setup ? 'Set Up' : 'Save Settings');
      else if (wait) fail('Too many changes. Try again in ' + howLong(wait) + '.');
      else if (!err || !err.status || err.status >= 500) fail(NO_ANSWER);
      else fail(MM.api.messageOf(err, NO_ANSWER), null, err.data && err.data.at);
      return false;
    });
  }

  function discard() {
    if (saving || !F.saved) return;
    F.draft = clone(F.saved);
    renderAll('discard');
    changed();
  }

  /* ── Reading ── */

  /* Settles once the views have redrawn, or the read has failed; the one under way serves them all. */
  function load() {
    if (loading) return loading;
    // A save's answer is a read too, but not of Plex's libraries.
    if (saving) return underWay.then(load);
    failed = false;
    if (!F.data) renderAll();
    loading = Promise.all([
      MM.api.get(API),
      MM.api.get('/api/engine/libraries').catch(function () { return { libraries: [], plex_available: false }; })
    ]).then(function (got) {
      loading = null;
      var next = picked(got[0]);
      F.draft = F.saved ? rebase(F.saved, F.draft, next) : clone(next);
      F.saved = next;
      F.data = got[0];
      F.plex = got[1];
      renderAll('data');
      nav();
      changed();
    }, function () {
      loading = null;
      failed = true;
      // What was read before stays on show.
      if (!F.data) renderAll();
    });
    return loading;
  }

  /* ── Sending late ── */

  function request(method, url, body, keepalive) {
    if (!keepalive) {
      return method === 'DELETE' ? MM.api.delete(url) : MM.api[method.toLowerCase()](url, body);
    }
    return window.fetch(url, {
      method: method,
      credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body || undefined,
      keepalive: true
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (res.ok && data.ok !== false) return data;
        throw new MM.api.APIError(data.error, data.message, res.status, null, data);
      });
    });
  }

  /* Says *message* with Undo, and sends once the toast goes, or at once when the pane or the page
     does. Resolves with the answer, or with null where it was undone (*undo* has run by then). */
  function later(message, what, undo) {
    var body = what.body === undefined ? null : JSON.stringify(what.body);
    return new Promise(function (resolve, reject) {
      var item = { toast: null, send: null };
      var done = false;
      function settle() {
        done = true;
        pending.splice(pending.indexOf(item), 1);
      }
      item.send = function (keepalive) {
        if (done) return;
        settle();
        request(what.method, what.url, body, keepalive).then(resolve, reject);
      };
      pending.push(item);
      if (body && body.length > KEEPALIVE_MAX) {
        window.UIFeedback.success(message);
        item.send(false);
        return;
      }
      item.toast = window.UIFeedback.toast(message, {
        variant: 'success',
        action: { label: 'Undo', onClick: function () { if (done) return; settle(); undo(); resolve(null); } }
      });
      // The toast says nothing when it goes, and it goes later than its time while it is pointed at.
      var watch = new window.MutationObserver(function () {
        if (!item.toast.classList.contains('is-leaving')) return;
        watch.disconnect();
        item.send(false);
      });
      watch.observe(item.toast, { attributes: true, attributeFilter: ['class'] });
    });
  }

  function flush() {
    pending.slice().forEach(function (item) {
      item.send(true);
      if (item.toast) window.UIFeedback.dismiss(item.toast);
    });
  }

  /* ── The pane ── */

  function onShown(e) {
    var d = e.detail || {};
    if (d.group !== 'settings') return;
    var on = d.view === BASE || d.view.indexOf(BASE + '/') === 0;
    var was = showing;
    showing = on;
    if (MM.settings.savebar && MM.settings.savebar.standAside) MM.settings.savebar.standAside(on);
    bar.hidden = !on;
    if (on) {
      var chain = chainOf(d.view);
      if (chain) sync(chain, was);
      else setTimeout(function () { MM.you.go(BASE, { replace: true }); }, 0);
      if (!was) load();
    } else if (stack.length) {
      sync([stack[0]], false);
    }
    tellPage();
  }

  function onHidden(e) {
    if (!e.detail || e.detail.group !== 'settings') return;
    showing = false;
    flush();
    tellPage();
  }

  function init() {
    root = document.querySelector('.setg-pg[data-stx]');
    bar = document.getElementById('setg-files-bar');
    if (!root || !bar) return;
    root.addEventListener('click', function (e) {
      if (e.target.closest('[data-files-up]')) MM.you.up();
      else if (e.target.closest('[data-files-retry]')) load();
    });
    root.addEventListener('focusin', function (e) {
      if (e.target.closest('[data-files]')) lastIn = e.target;
    });
    part('[data-save]').addEventListener('click', function (e) { save(e.detail === 0); });
    part('[data-discard]').addEventListener('click', function () {
      // Safari gives a pressed button no focus, and the dialog hands the focus back to what had it.
      part('[data-discard]').focus({ preventScroll: true });
      window.UIFeedback.confirm({
        title: 'Discard unsaved changes?',
        body: 'Quality & Files goes back to how it was last saved.',
        confirmLabel: 'Discard',
        confirmVariant: 'danger'
      }).then(function (yes) { if (yes) discard(); });
    });
    document.addEventListener('mm:you-shown', onShown);
    document.addEventListener('mm:you-hidden', onHidden);
    window.addEventListener('pagehide', flush);
  }

  Object.assign(F, {
    init: init,
    register: register,
    open: open,
    up: function () { MM.you.up(); },
    title: title,
    head: head,
    changed: changed,
    isDirty: isDirty,
    discard: discard,
    reload: load,
    save: save,
    addProfile: addProfile,
    profile: function (id) { return profileIn(F.draft.profiles, id); },
    library: function (id) { return libraryIn(F.draft.libraries, id); },
    libraryName: libraryName,
    nav: nav,
    later: later,
    esc: esc,
    ico: ico,
    plural: plural,
    join: join,
    row: row,
    tog: tog,
    setTog: setTog,
    wireTog: wireTog,
    seg: seg,
    setSeg: setSeg,
    wireSeg: wireSeg,
    foldHtml: foldHtml,
    fold: fold,
    leave: leave
  });
})();
