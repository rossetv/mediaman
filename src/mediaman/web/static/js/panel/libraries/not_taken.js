/**
 * panel/libraries/not_taken.js — Copies not taken: the titles still missing because of a setting,
 * and letting one of them through.
 *
 *   F.notTaken.paintRow(box)  asks GET /api/engine/turned-down and puts the first view's row in
 *                             *box*, or nothing where there is none
 */
(function () {
  'use strict';

  var MM = window.MM;
  var F = MM.panel.libraries;
  var el = MM.dom.el;
  var API = '/api/engine/turned-down';
  var PATH = F.BASE + '/not-taken';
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

  function paintRow(box) {
    MM.api.get(API).then(function (got) {
      var count = got.items.length;
      box.replaceChildren();
      if (!count) return;
      box.appendChild(el('div', 'gl-group', el('button', 'gl-row', [
        el('span', 'gl-row__t', ['Copies not taken', el('small', null, missing(count))]),
        MM.dom.icon('i-chevron-right')
      ], { type: 'button', 'data-you-go': PATH })));
    }, function () { /* no row is better than a wrong number */ });
  }

  /* ── The view ── */

  function mini(item) {
    return el('span', 'gl-poster', item.poster ? el('img', null, null, { src: item.poster, alt: '', loading: 'lazy', 'data-broken-on-error': '' }) : null,
      { 'aria-hidden': 'true' });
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

  function groups(list) {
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
        var inside = [
          el('span', 'gl-row__t', [setting(one), el('small', null, whose + ' · ' + words(one).only)]),
          el('span', 'gl-row__v', F.plural(held.length, 'title'))
        ];
        if (!to) return el('div', 'gl-row', inside);
        // Below this view's address, so that going back comes here.
        return el('button', 'gl-row', inside.concat(MM.dom.icon('i-chevron-right')), { type: 'button', 'data-you-go': PATH + '/' + to });
      });
    return [el('h3', 'gl-title', 'What keeps them out'), el('div', 'gl-group', rows)];
  }

  function itemRow(item) {
    var say = words(item);
    var done = !!allowed[item.ref];
    var kind = item.kind === 'movie' ? 'Film' : 'TV' + (item.what ? ' · ' + item.what : '');
    var after = done ? 'looking for it now' : when(item.next);
    if (done && !allowed[item.ref].looking) after = 'looks for it soon';
    var button = el('button', 'gl-btn', done ? 'Undo' : say.allow, {
      type: 'button', 'data-allow': item.ref, 'data-changes': '',
      'aria-label': (done ? 'Undo: ' : '') + say.allow + ' for ' + item.title
    });
    button.disabled = !!busy[item.ref];
    button.addEventListener('click', function () {
      if (allowed[item.ref]) undo(item.ref, allowed[item.ref]);
      else allow(item.ref);
    });
    return el('div', 'gl-row lb-missed', [
      mini(item),
      el('span', 'gl-row__t', [item.title,
        el('small', null, done ? say.done + ', for this title' : say.only),
        el('small', null, kind + (after ? ' · ' + after : ''))]),
      button
    ]);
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
    var rows = (cut ? found.slice(0, FIRST) : found).map(itemRow);
    if (!found.length) rows.push(el('p', 'gl-note', 'No missing title has that name'));
    if (cut) {
      var rest = el('button', 'gl-row', el('span', 'gl-row__t', 'Show all ' + found.length.toLocaleString('en-GB')), { type: 'button' });
      rest.addEventListener('click', function () { view.all = true; paintList(); });
      rows.push(rest);
    }
    box.replaceChildren.apply(box, rows);
  }

  function paintTop() {
    var list = still();
    var line = view.body.querySelector('[data-line]');
    line.textContent = list.length ? missing(list.length) + '. mediaman keeps looking by itself.'
      : Object.keys(allowed).length ? 'mediaman is looking for what you allowed.'
      : 'No title is missing because of a setting.';
    var box = view.body.querySelector('[data-groups]');
    box.replaceChildren.apply(box, items.length >= GROUPED_FROM && list.length ? groups(list) : []);
  }

  function paint() {
    if (!view || !view.body.isConnected) return;
    var body = view.body;
    body.textContent = '';
    if (!items) {
      body.appendChild(el('p', 'gl-note', lost ? 'These didn’t load.' : 'Loading', { role: 'status' }));
      if (lost) {
        var again = el('button', 'gl-btn', 'Try again', { type: 'button' });
        again.addEventListener('click', function () { read(); paint(); });
        body.appendChild(again);
      }
      return;
    }
    body.append(el('p', 'gl-note', null, { 'data-line': '', role: 'status' }), el('div', null, null, { 'data-groups': '' }));
    if (items.length) {
      body.appendChild(el('h3', 'gl-title', items.length === 1 ? 'The title' : 'The titles'));
      if (items.length >= SEARCHED_FROM) {
        var find = el('input', 'gl-field lb-search', null, {
          type: 'text', maxlength: '100', placeholder: 'Find a title', 'aria-label': 'Find a title', autocomplete: 'off', spellcheck: 'false'
        });
        find.value = view.q;
        find.addEventListener('input', function () { view.q = find.value; view.all = false; paintList(); });
        body.appendChild(find);
      }
      body.appendChild(el('div', 'gl-group', null, { 'data-rows': '' }));
    }
    paintTop();
    paintList();
  }

  /* ── The press ── */

  function refresh(ref) {
    // The view may have been left, or be reading again, by the time a press is answered.
    if (!view || !view.body.isConnected || !items) return;
    paintTop();
    paintList();
    var button = view.body.querySelector('[data-allow="' + ref + '"]');
    var free = !document.activeElement || document.activeElement === document.body;
    if (free && button && !button.disabled) button.focus({ preventScroll: true });
  }

  function failed(ref, err) {
    delete busy[ref];
    MM.parts.say(MM.api.messageOf(err, NO_ANSWER), { error: true });
    // What was listed no longer holds.
    if (err && (err.status === 404 || err.status === 409)) read();
    else refresh(ref);
  }

  /* *press* outlives the list it was made from, so that its message's Undo still works. */
  function undo(ref, press) {
    if (press.undone || busy[ref]) return;
    busy[ref] = true;
    refresh(ref);
    MM.api.post(API + '/undo', press.undo).then(function (got) {
      if (got.coming) MM.parts.say(press.title + ' is as before. The copy ' + (got.here ? 'that came stays.' : 'already found still arrives.'));
      press.undone = true;
      delete busy[ref];
      delete allowed[ref];
      refresh(ref);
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
      MM.parts.say(words(item).done + ' for ' + item.title + '. ' + (got.looking ? 'Looking for it now.' : 'mediaman looks for it soon.'),
        { undo: function () { undo(ref, press); } });
    }, function (err) { failed(ref, err); });
  }

  F.register('not-taken', {
    title: function () { return 'Copies not taken'; },
    build: function (v) {
      view = v;
      v.q = '';
      v.all = false;
      // Read afresh each time the view is opened.
      items = null;
      read();
      paint();
    },
    // Left, so that the next visit reads anew: a setting may have changed meanwhile.
    leave: function (v) { v.built = false; }
  });

  F.notTaken = { paintRow: paintRow };
})();
