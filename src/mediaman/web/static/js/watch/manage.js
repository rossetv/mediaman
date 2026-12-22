/* Watch: the Manage dialog of a title, for admins while the download engine is on, on
 * window.MMWatch.manage: the title's quality profile, which seasons and episodes it fetches, its
 * files, the releases it refuses, and a search at once. The page has the dialog's frame
 * (#manage-overlay) only then; without it nothing here shows.
 *
 *   MMWatch.manage.button(ref) → the Manage button of the title page, or null
 *   MMWatch.manage.open(ref)   → opens the dialog on the title and reads it
 */
(function () {
  'use strict';

  window.MMWatch = window.MMWatch || {};

  var REF = /^(movie|show)-\d+$|^tmdb-(movie|tv)-\d+$/;
  var DAY = { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' };

  var view = null;   // { ref, data, gen, open: {season: true}, busy }
  var modal = null;

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function button(cls, text, key) {
    var b = el('button', cls, text);
    b.type = 'button';
    if (key) b.setAttribute('data-mg-key', key);
    return b;
  }

  function frame() { return document.getElementById('manage-overlay'); }
  function part(name) { return frame().querySelector('[data-mg="' + name + '"]'); }

  function url(ref, what) {
    return '/api/watch/manage/' + encodeURIComponent(ref) + (what ? '/' + what : '');
  }

  function day(iso) {
    try { return new Date(iso).toLocaleDateString('en-GB', DAY); } catch (e) { return ''; }
  }

  function seasonName(n) { return n === 0 ? 'Specials' : 'Season ' + n; }

  function say(text) {
    var line = part('status');
    line.textContent = '';
    if (text) setTimeout(function () { line.textContent = text; }, 100);
  }

  function tell(text, variant) {
    if (window.UIFeedback) window.UIFeedback.toast(text, variant ? { variant: variant } : undefined);
  }

  /* ── The frame ── */

  function setUp() {
    var root = frame();
    if (modal || !root) return !!root;
    // Out of the title's sheet: that is made inert while a dialog over it is open.
    document.body.appendChild(root);
    root.querySelector('.keep-dialog').addEventListener('click', function (e) { e.stopPropagation(); });
    part('search').addEventListener('click', searchNow);
    modal = MM.modal.setupDetail(root, {
      activeClass: 'active',
      manageBodyOverflow: false, // _ui_feedback.css holds the page
      onClose: function () {
        if (modal.held) { modal.held(); modal.held = null; }
        view = null;
      },
      closeSelectors: ['[data-action="close-manage"]']
    });
    return true;
  }

  function button_(ref) {
    if (!REF.test(ref || '') || !frame()) return null;
    var b = button('btn btn--ghost ttl-facts__btn ttl-facts__manage', 'Manage downloads');
    b.setAttribute('data-ttl-act', 'admin-manage');
    b.setAttribute('aria-haspopup', 'dialog');
    b.addEventListener('click', function () {
      b.focus({ preventScroll: true }); // as Safari does not on a click, for when the dialog closes
      open(ref);
    });
    return b;
  }

  function open(ref) {
    if (!REF.test(ref || '') || !setUp()) return;
    view = { ref: ref, data: null, gen: 0, open: {}, busy: false };
    part('name').textContent = '';
    loading();
    if (!modal.held) modal.held = MM.dom.holdPage();
    modal.open();
    read();
  }

  function loading() {
    var body = part('body');
    body.textContent = '';
    body.setAttribute('aria-busy', 'true');
    for (var i = 0; i < 3; i++) {
      var row = el('div', 'keep-season-item keep-season-item--skel');
      row.setAttribute('aria-hidden', 'true');
      row.appendChild(el('span', 'skel skel--line'));
      body.appendChild(row);
    }
    part('search').hidden = true;
    say('Loading…');
  }

  function read() {
    var v = view;
    var gen = ++v.gen;
    MM.api.get(url(v.ref)).then(function (data) {
      if (view !== v || gen !== v.gen) return;
      draw(data);
    }).catch(function (err) {
      if (view !== v || gen !== v.gen) return;
      failed(err);
    });
  }

  function failed(err) {
    var body = part('body');
    body.removeAttribute('aria-busy');
    body.textContent = '';
    var status = err && err.status;
    var text = status === 404 ? 'The download engine does not have this title.'
      : status === 503 ? (err.message || 'The download engine is starting. Try again in a minute.')
      : 'Couldn’t load what is downloaded for this title.';
    var line = el('p', 'keep-season-note', text);
    body.appendChild(line);
    say(text);
    if (status !== 404) {
      var again = button('btn btn--ghost btn--sm', 'Try again', 'retry');
      again.addEventListener('click', function () { loading(); read(); });
      body.appendChild(again);
      again.focus();
    }
  }

  /* ── Drawing ── */

  function draw(data) {
    var root = frame();
    var key = root.contains(document.activeElement) && document.activeElement.getAttribute('data-mg-key');
    view.data = data;
    part('name').textContent = data.title;
    var body = part('body');
    body.removeAttribute('aria-busy');
    body.textContent = '';
    body.appendChild(profileSection(data));
    body.appendChild(data.kind === 'tv' ? seasonsSection(data) : filmSection(data));
    body.appendChild(blockedSection(data));
    body.appendChild(filesSection(data));
    part('search').hidden = false;
    say('');
    var again = key && root.querySelector('[data-mg-key="' + key + '"]');
    if (again) again.focus();
    else if (key) part('search').focus();
  }

  function section(title, id) {
    var sec = el('section', 'mg__sec');
    var head = el('h4', 'mg__head', title);
    head.id = id;
    sec.setAttribute('aria-labelledby', id);
    sec.appendChild(head);
    return sec;
  }

  function note(text) { return el('p', 'keep-season-note', text); }

  function profileSection(data) {
    var sec = section('Quality', 'mg-quality');
    var label = el('label', 'mg__label', 'Quality profile');
    label.htmlFor = 'mg-profile';
    var pick = el('select', 'inp mg__select');
    pick.id = 'mg-profile';
    pick.setAttribute('data-mg-key', 'profile');
    pick.appendChild(option('', 'Library’s profile', data.profile_id == null));
    data.profiles.forEach(function (p) {
      pick.appendChild(option(String(p.id), p.name, p.id === data.profile_id));
    });
    pick.addEventListener('change', function () {
      var id = pick.value === '' ? null : Number(pick.value);
      write(pick, 'profile', { profile_id: id }, 'Quality profile saved.');
    });
    sec.appendChild(label);
    sec.appendChild(pick);
    return sec;
  }

  function option(value, text, chosen) {
    var o = el('option', null, text);
    o.value = value;
    if (chosen) o.selected = true;
    return o;
  }

  function toggle(on, label, key) {
    var t = button('tog' + (on ? ' on' : ''), null, key);
    t.setAttribute('role', 'switch');
    t.setAttribute('aria-checked', on ? 'true' : 'false');
    t.setAttribute('aria-label', label);
    return t;
  }

  function againButton(key, label, body, done) {
    var b = button('btn btn--primary btn--sm', 'Download again', key);
    b.setAttribute('aria-label', label);
    b.addEventListener('click', function () { write(b, 'wanted', body, done); });
    return b;
  }

  function seasonsSection(data) {
    var sec = section('What to download', 'mg-seasons');
    if (!data.seasons.length) sec.appendChild(note('No seasons are known yet.'));
    data.seasons.forEach(function (s) { sec.appendChild(seasonRow(s)); });
    return sec;
  }

  function seasonRow(s) {
    var name = seasonName(s.number);
    var wrap = el('div', 'mg__season');
    var row = el('div', 'keep-season-item mg__row');
    var had = s.episodes.filter(function (e) { return e.has_file; }).length;
    var words = el('div', 'mg__words');
    words.appendChild(el('span', 'keep-season-name', name));
    words.appendChild(el('span', 'mg__sub', s.evicted ? 'Deleted to free space'
      : had + ' of ' + s.episodes.length + ' downloaded'));
    if (s.evicted) {
      row.appendChild(words);
      row.appendChild(againButton('season-' + s.number, 'Download ' + name + ' again',
        { wanted: true, season: s.number }, name + ' will download again.'));
      wrap.appendChild(row);
      return wrap;
    }
    var t = toggle(s.wanted, 'Download ' + name, 'season-' + s.number);
    t.addEventListener('click', function () {
      var on = t.getAttribute('aria-checked') !== 'true';
      write(t, 'wanted', { wanted: on, season: s.number },
        on ? name + ' will download.' : name + ' won’t download any more.');
    });
    row.appendChild(t);
    row.appendChild(words);
    var opened = !!view.open[s.number];
    var more = button('btn btn--ghost btn--sm mg__more', 'Episodes', 'eps-' + s.number);
    more.setAttribute('aria-expanded', opened ? 'true' : 'false');
    more.setAttribute('aria-label', 'Episodes of ' + name);
    row.appendChild(more);
    wrap.appendChild(row);
    var list = el('div', 'mg__eps');
    list.id = 'mg-eps-' + s.number;
    more.setAttribute('aria-controls', list.id);
    list.hidden = !opened;
    // A long show has a thousand episodes: the rows of a season are made when it is opened.
    function fill() {
      if (!list.firstChild) s.episodes.forEach(function (e) { list.appendChild(episodeRow(s, e)); });
    }
    if (opened) fill();
    more.addEventListener('click', function () {
      view.open[s.number] = list.hidden;
      if (list.hidden) fill();
      list.hidden = !list.hidden;
      more.setAttribute('aria-expanded', list.hidden ? 'false' : 'true');
    });
    wrap.appendChild(list);
    return wrap;
  }

  function episodeRow(s, e) {
    var label = 'Episode ' + e.number + (e.title ? ', ' + e.title : '');
    var row = el('div', 'mg__ep');
    var t = toggle(e.wanted, 'Download ' + seasonName(s.number) + ' ' + label, 'ep-' + s.number + '-' + e.number);
    t.addEventListener('click', function () {
      var on = t.getAttribute('aria-checked') !== 'true';
      write(t, 'wanted', { wanted: on, season: s.number, episodes: [e.number] },
        (on ? label + ' will download.' : label + ' won’t download.'));
    });
    row.appendChild(t);
    var words = el('span', 'mg__ep-name');
    words.appendChild(el('span', 'mg__ep-num', String(e.number)));
    words.appendChild(el('span', 'mg__ep-title', e.title || 'Episode ' + e.number));
    row.appendChild(words);
    var aired = !e.air_date || new Date(e.air_date + 'T23:59:59Z') < new Date();
    var state = e.has_file ? (e.quality || 'Downloaded')
      : !aired ? 'Airs ' + day(e.air_date + 'T00:00:00Z')
      : e.wanted ? 'Missing' : 'Not downloading';
    row.appendChild(el('span', 'mg__ep-state' + (e.has_file ? ' is-there' : ''), state));
    return row;
  }

  function filmSection(data) {
    var sec = section('What to download', 'mg-film');
    if (!data.evicted) {
      sec.appendChild(note(data.files.length ? 'This film is downloaded.' : 'This film downloads when a release is found.'));
      return sec;
    }
    var row = el('div', 'keep-season-item mg__row');
    var words = el('div', 'mg__words');
    words.appendChild(el('span', 'keep-season-name', 'This film'));
    words.appendChild(el('span', 'mg__sub', 'Deleted to free space'));
    row.appendChild(words);
    row.appendChild(againButton('film', 'Download this film again', { wanted: true }, 'The film will download again.'));
    sec.appendChild(row);
    return sec;
  }

  function filesSection(data) {
    var sec = section('Files', 'mg-files');
    if (!data.files.length) sec.appendChild(note('No files yet.'));
    var list = el('div', 'mg__files');
    data.files.forEach(function (f) {
      var row = el('div', 'mg__ep mg__filerow');
      var name = el('span', 'mg__ep-name', f.name);
      name.title = f.name;
      row.appendChild(name);
      row.appendChild(el('span', 'mg__ep-state is-there', [f.quality, f.size].filter(Boolean).join(' · ')));
      list.appendChild(row);
    });
    if (data.files.length) sec.appendChild(list);
    return sec;
  }

  function blockedSection(data) {
    var sec = section('Blocked releases', 'mg-blocked');
    if (!data.blocked.length) {
      sec.appendChild(note('No releases are blocked. A release is blocked when its download fails.'));
      return sec;
    }
    data.blocked.forEach(function (b) {
      var row = el('div', 'keep-season-item mg__row');
      var words = el('div', 'mg__words');
      words.appendChild(el('span', 'mg__file', b.release));
      words.appendChild(el('span', 'mg__sub', [b.reason, b.indexer, day(b.at)].filter(Boolean).join(' · ')));
      row.appendChild(words);
      var go = button('btn btn--ghost btn--sm', 'Unblock', 'unblock-' + b.id);
      go.setAttribute('aria-label', 'Unblock ' + b.release);
      go.addEventListener('click', function () { write(go, 'unblock', { ids: [b.id] }, 'Unblocked. A later search may take it.'); });
      row.appendChild(go);
      sec.appendChild(row);
    });
    if (data.blocked.length > 1) {
      var all = button('btn btn--ghost btn--sm mg__all', 'Unblock all', 'unblock-all');
      all.addEventListener('click', function () { write(all, 'unblock', { ids: null }, 'All unblocked. A later search may take them.'); });
      sec.appendChild(all);
    }
    return sec;
  }

  /* ── Changes ── */

  /* One change at a time: the dialog is drawn again from what the server says after each. */
  function write(control, what, body, done) {
    var v = view;
    if (!v || v.busy) return;
    v.busy = true;
    control.setAttribute('aria-disabled', 'true');
    frame().querySelector('.keep-dialog').setAttribute('aria-busy', 'true');
    MM.api.post(url(v.ref, what), body).then(function (data) {
      if (view !== v) return;
      draw(data);
      say(done);
    }).catch(function (err) {
      if (view !== v) return;
      tell((err && err.message) || 'Couldn’t save that. Try again.', 'error');
      // A refusal for a stale state (409) means the page is out of date: read it afresh.
      if (err && err.status === 409) read();
      else draw(v.data);
    }).then(function () {
      v.busy = false;
      frame().querySelector('.keep-dialog').removeAttribute('aria-busy');
    });
  }

  function searchNow() {
    var v = view;
    var go = part('search');
    if (!v || v.busy || go.getAttribute('aria-disabled') === 'true') return;
    go.setAttribute('aria-disabled', 'true');
    MM.api.post(url(v.ref, 'search'), {}).then(function (data) {
      tell(data.searching ? 'Searching now.' : 'Nothing is missing, so there is nothing to search for.',
        data.searching ? 'success' : undefined);
    }).catch(function (err) {
      tell((err && err.message) || 'Couldn’t start a search. Try again.', 'error');
    }).then(function () { go.removeAttribute('aria-disabled'); });
  }

  window.MMWatch.manage = { button: button_, open: open };
})();
