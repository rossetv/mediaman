/**
 * settings/files/not_taken.js — Copies not taken: the titles still missing because of a setting,
 * and letting one of them through.
 *
 *   F.notTaken.row(data)  the first view's row for them, or null where there is none; data is the
 *                         read of GET /api/engine/turned-down
 *   F.notTaken.open()     opens their view, at settings/libraries/not-taken
 */
(function () {
  'use strict';

  var F = window.MM.settings.files;
  var API = '/api/engine/turned-down';
  var PATH = 'settings/libraries/not-taken';
  var NO_ANSWER = 'mediaman didn’t answer. Try again.';
  var GROUPED_FROM = 9;
  var SEARCHED_FROM = 20;
  var FIRST = 6;
  var SETTINGS = {
    lo: 'Lowest', hi: 'Highest', dv: 'Dolby Vision', terms: 'Refused words', language: 'Language',
    big: 'Largest file', small: 'Smallest file'
  };

  var items = null; // as last read
  var lost = false;
  var reads = 0;
  var allowed = {}; // by ref: what undoes each press made since that read
  var busy = {};
  var said = {}; // by ref: the message on show about its press
  var view = null;

  function picture(quality) {
    if (/^Remux/.test(quality)) return 'untouched';
    if (/2160p/.test(quality)) return '4K';
    var lines = /(1080|720)p/.exec(quality);
    return lines ? lines[0] : /^DVD/.test(quality) ? 'DVD quality' : 'SD';
  }

  function quoted(item) { return F.join(item.words.map(function (w) { return '“' + w + '”'; })); }

  /* What is said of a title, by the setting that keeps it out. */
  function words(item) {
    var pic = picture(item.quality);
    if (item.rule === 'lo' || item.rule === 'hi') {
      return {
        only: pic === 'untouched' ? 'Only untouched from the disc' : 'Only in ' + pic,
        allow: 'Allow ' + pic,
        done: (pic === 'untouched' ? 'Untouched' : pic) + ' allowed'
      };
    }
    if (item.rule === 'terms') {
      var word = quoted(item);
      return { only: 'Only ' + word + ' copies', allow: 'Allow ' + word, done: word + ' allowed' };
    }
    return {
      dv: { only: 'Only in Dolby Vision', allow: 'Allow Dolby Vision', done: 'Dolby Vision allowed' },
      language: { only: 'Only in another language', allow: 'Allow any language', done: 'Any language allowed' },
      big: { only: 'Only as a very large file', allow: 'Allow this size', done: 'This size allowed' },
      small: { only: 'Only as a very small file', allow: 'Allow this size', done: 'This size allowed' }
    }[item.rule];
  }

  function still() { return (items || []).filter(function (i) { return !allowed[i.ref]; }); }

  function missing(count) {
    return F.plural(count, 'title') + (count === 1 ? ' is' : ' are') + ' missing because of a setting';
  }

  /* ── Reading ── */

  function read() {
    var mine = ++reads;
    lost = false;
    return MM.api.get(API).then(function (got) {
      if (mine !== reads) return;
      items = got.items;
      allowed = {};
      paint();
    }, function () {
      if (mine !== reads) return;
      lost = true;
      paint();
    });
  }

  /* ── The first view's row ── */

  function row(data) {
    var count = data.items.length;
    if (!count) return null;
    var group = document.createElement('div');
    group.className = 'yo-group';
    group.style.marginTop = '12px';
    group.innerHTML = '<button type="button" class="yo-row stxf-row" id="stxf-not-taken" data-you-go="' + PATH + '">' +
      '<span class="yo-row__ico yo-ico--grey">' + F.ico('i-film') + '</span><span class="yo-row__label">Copies not taken' +
      '<span class="yo-row__sub">' + missing(count) + '</span></span>' + F.ico('i-chevron-right', 'yo-row__chev') + '</button>';
    return group;
  }

  /* ── The view ── */

  function mini(item) {
    return '<span class="space-mini">' + (item.poster
      ? '<img src="' + F.esc(item.poster) + '" alt="" loading="lazy" decoding="async" data-broken-on-error>' : '') + '</span>';
  }

  function when(minutes) {
    if (minutes === null || minutes === undefined) return '';
    if (minutes < 1) return 'looks again now';
    return 'looks again in ' + (minutes < 60 ? minutes + ' min'
      : minutes < 2880 ? Math.round(minutes / 60) + ' h' : Math.round(minutes / 1440) + ' days');
  }

  /* The setting that keeps these out, with the value it has in their library. */
  function setting(item) {
    var entry = item.library === null ? null : F.library(item.library);
    var rules = entry && F.profile(entry.profile_id);
    var value = item.rule === 'terms' ? quoted(item)
      : !rules ? '' : item.rule === 'lo' ? picture(rules.min_quality) : item.rule === 'hi' ? picture(rules.max_quality)
      : item.rule === 'dv' ? 'off' : '';
    return SETTINGS[item.rule] + (value ? ': ' + value : '');
  }

  function groupsHtml(list) {
    var by = {};
    list.forEach(function (i) {
      var key = [i.rule, i.library, i.words, words(i).only].join('|');
      (by[key] = by[key] || []).push(i);
    });
    var rows = Object.keys(by).map(function (key) { return by[key]; })
      .sort(function (a, b) { return b.length - a.length; }).map(function (held) {
        var one = held[0];
        var own = one.library === null;
        var single = own && held.length === 1;
        var whose = !own ? F.libraryName(one.library) : single ? one.title + '’s own quality' : 'Titles with their own quality';
        // Several titles with their own quality have no one ladder to change them on.
        var to = !own ? 'library-' + one.library : single ? 'title-' + one.ref.replace(/^tmdb-/, '') : '';
        var inside = '<span class="yo-row__label"><span class="dlg-row__n">' + F.esc(setting(one)) + '</span>' +
          '<span class="yo-row__sub">' + F.esc(whose + ' · ' + words(one).only) +
          '</span></span><span class="space-peek" aria-hidden="true">' + held.slice(0, 3).map(mini).join('') + '</span>' +
          '<span class="yo-row__value">' + F.plural(held.length, 'title') + '</span>';
        // Below this view's address, so that going back comes here.
        return !to ? '<div class="yo-row dlg-row">' + inside + '</div>'
          : '<button type="button" class="yo-row dlg-row" data-you-go="' + PATH + '/' + F.esc(to) + '">' +
            inside + F.ico('i-chevron-right', 'yo-row__chev') + '</button>';
      }).join('');
    return '<h3 class="yo-group__head">What keeps them out</h3><div class="yo-group">' + rows + '</div>';
  }

  function itemHtml(item) {
    var say = words(item);
    var done = !!allowed[item.ref];
    var kind = item.kind === 'movie' ? 'Film' : 'TV' + (item.what ? ' · ' + item.what : '');
    var after = done ? 'looking for it now' : when(item.next);
    if (done && !allowed[item.ref].looking) after = 'looks for it soon';
    return '<div class="yo-row space-item stxf-title">' + mini(item) + '<div class="space-item__text">' +
      '<span class="space-item__title"><span>' + F.esc(item.title) + '</span></span>' +
      '<small class="space-item__when">' + (done ? F.ico('i-check') + '<span>' + F.esc(say.done) + ', for this title</span>'
        : '<span>' + F.esc(say.only) + '</span>') + '</small>' +
      '<small>' + F.esc(kind + (after ? ' · ' + after : '')) + '</small></div>' +
      '<button type="button" class="btn btn--secondary btn--sm" data-allow="' + F.esc(item.ref) + '" aria-label="' +
      F.esc((done ? 'Undo: ' : '') + say.allow + ' for ' + item.title) + '"' + (busy[item.ref] ? ' disabled' : '') + '>' +
      F.esc(done ? 'Undo' : say.allow) + '</button></div>';
  }

  function hits() {
    var q = view.q.trim().toLowerCase();
    return q ? items.filter(function (i) { return i.title.toLowerCase().indexOf(q) !== -1; }) : items;
  }

  function paintList() {
    var box = view.body.querySelector('[data-rows]');
    if (!box) return;
    var found = hits();
    var cut = !view.all && items.length >= SEARCHED_FROM && found.length > FIRST;
    box.innerHTML = (found.length ? (cut ? found.slice(0, FIRST) : found).map(itemHtml).join('')
      : '<div class="tv-empty"><b>No missing title has that name</b></div>') +
      (cut ? '<button type="button" class="yo-row stxf-link" data-all><span class="yo-row__label">Show all ' +
        found.length.toLocaleString('en-GB') + '</span></button>' : '');
  }

  function paintTop() {
    var list = still();
    var line = view.body.querySelector('[data-line]');
    line.textContent = list.length ? missing(list.length) + '. mediaman keeps looking by itself.'
      : Object.keys(allowed).length ? 'mediaman is looking for what you allowed.'
      : 'No title is missing because of a setting.';
    view.body.querySelector('[data-groups]').innerHTML = items.length >= GROUPED_FROM && list.length ? groupsHtml(list) : '';
  }

  /* Redraws all of it, and leaves a keyboard where it was: on the heading or a setting's row. */
  function paint() {
    if (!view || !view.body.isConnected) return;
    var at = view.body.contains(document.activeElement) ? document.activeElement : null;
    var to = at && at.getAttribute('data-you-go');
    var held = !at ? null : at.tagName === 'H2' ? 'h2' : to ? '[data-you-go="' + to + '"]' : null;
    draw();
    var next = held && view.body.querySelector(held);
    if (next) next.focus({ preventScroll: true });
  }

  function draw() {
    if (!items) {
      view.body.innerHTML = F.head(view) + (lost
        ? '<div class="setg-card"><div class="tv-empty"><b>These didn’t load.</b>' +
          '<button type="button" class="setg-retry" data-again>Try again</button></div></div>'
        : '<p class="stxf-foot" role="status">Loading</p>');
      return;
    }
    view.body.innerHTML = F.head(view, '<span data-line role="status"></span>') + '<div data-groups></div>' + (items.length
      ? '<h3 class="yo-group__head">' + (items.length === 1 ? 'The title' : 'The titles') + '</h3>' +
        (items.length >= SEARCHED_FROM ? '<input class="inp inp--fluid stxf-search" type="search" maxlength="100"' +
          ' placeholder="Find a title" aria-label="Find a title" autocomplete="off" spellcheck="false" data-find>' : '') +
        '<div class="yo-group" data-rows></div>'
      : '');
    var find = view.body.querySelector('[data-find]');
    if (find) {
      find.value = view.q;
      find.addEventListener('input', function () { view.q = find.value; view.all = false; paintList(); });
    }
    paintTop();
    paintList();
  }

  /* ── The press ── */

  function refresh(ref) {
    // The view may have been left, or be reading again, by the time a press is answered.
    if (!view.body.isConnected || !items) return;
    paintTop();
    paintList();
    var button = view.body.querySelector('[data-allow="' + ref + '"]');
    var free = !document.activeElement || document.activeElement === document.body;
    if (free && button && !button.disabled) button.focus({ preventScroll: true });
  }

  function unsay(ref) {
    if (said[ref]) window.UIFeedback.dismiss(said[ref]);
    delete said[ref];
  }

  /* One message about a title at a time. */
  function tell(ref, message, how) {
    unsay(ref);
    said[ref] = window.UIFeedback.toast(message, how);
  }

  function failed(ref, err) {
    delete busy[ref];
    window.UIFeedback.error(MM.api.messageOf(err, NO_ANSWER));
    // What was listed no longer holds.
    if (err && (err.status === 404 || err.status === 409)) read();
    else refresh(ref);
  }

  /* *press* outlives the list it was made from, so that its message's Undo still works. */
  function undo(ref, press) {
    if (press.undone || busy[ref]) return;
    busy[ref] = true;
    unsay(ref);
    refresh(ref);
    MM.api.post(API + '/undo', press.undo).then(function (got) {
      if (got.coming) tell(ref, press.title + ' is as before. The copy ' + (got.here ? 'that came stays.' : 'already found still arrives.'));
      press.undone = true;
      delete busy[ref];
      delete allowed[ref];
      refresh(ref);
      // The message's Undo may be pressed on the first view, which has counted without this title.
      F.reload();
    }, function (err) { failed(ref, err); });
  }

  function allow(ref) {
    var item = items.filter(function (i) { return i.ref === ref; })[0];
    if (!item || busy[ref]) return;
    busy[ref] = true;
    refresh(ref);
    MM.api.post(API + '/allow', { ref: ref, rule: item.rule, quality: item.quality, words: item.words }).then(function (got) {
      delete busy[ref];
      var press = allowed[ref] = { undo: got.undo, looking: got.looking, title: item.title };
      refresh(ref);
      tell(ref, words(item).done + ' for ' + item.title + '. ' +
        (got.looking ? 'Looking for it now.' : 'mediaman looks for it soon.'),
      { variant: 'success', action: { label: 'Undo', onClick: function () { undo(ref, press); } } });
    }, function (err) { failed(ref, err); });
  }

  function pressed(e) {
    var button = e.target.closest('button');
    if (!button) return;
    var ref = button.getAttribute('data-allow');
    if (ref) {
      if (allowed[ref]) undo(ref, allowed[ref]);
      else allow(ref);
    } else if (button.hasAttribute('data-all')) {
      view.all = true;
      paintList();
    } else if (button.hasAttribute('data-again')) {
      read();
      paint();
    }
  }

  F.register('not-taken', {
    title: function () { return 'Copies not taken'; },
    draw: function (v) {
      view = v;
      v.q = '';
      v.all = false;
      v.body.addEventListener('click', pressed);
      // Read afresh each time the view is opened.
      items = null;
      read();
      paint();
    },
    // Coming back from a ladder, a setting may have changed.
    redraw: function (v, why) { if (why === 'back' || why === 'saved') read(); }
  });

  F.notTaken = { row: row, open: function () { F.open(PATH); } };
})();
