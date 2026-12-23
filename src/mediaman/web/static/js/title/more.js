/* What one film or episode can do that its page has no button for: its languages and another copy
 * of it, and for an admin its file. On MM.title.more:
 *
 *   open(item, opener)    the More sheet
 *   line(item)            a button that says in one line what it has, and opens its languages
 *   langs(item, opener)   its languages alone, over the page
 *
 * item: {key: its Plex rating key, title: the film's or the show's name, episode: null or
 * {number, title}, art, file: for an admin, {sub, open(button)}, season: {name, keys} where it
 * stands for every episode of its season, whose keys these are: then its languages alone}
 *
 * Requires: core/api.js, core/dom.js, watch/tracks.js, watch/languages.js, watch/another-copy.js,
 * title/sheet.js.
 */
(function (global) {
  'use strict';

  var MM = global.MM = global.MM || {};
  var T = MM.title = MM.title || {};
  var WIDE = 440;      // the chooser's width beside what opened it, as _player.css has it
  var ROOM = 380;      // with less than this under its opener, the chooser sits higher
  var TALL = 560;      // the tallest of its views

  var el = function (tag, cls, text) { return MM.dom.el(tag, cls, text); };
  var icon = function (name, cls) { return MM.dom.icon(name, cls); };

  var MOST = 60;       // of the last titles and episodes opened, what is kept of them

  var made = {};       // by rating key: what was read of the title's tracks, and its chooser
  var order = [];      // its keys, the last used at the end
  var follower = null; // of the swap the open sheet speaks of

  function button(cls, text) {
    var b = el('button', cls, text);
    b.type = 'button';
    return b;
  }

  function of(item) {
    var id = item.key + (item.season ? ':season' : '');
    var m = made[id] = made[id] || { data: null, failed: null, asking: null, chooser: null, paint: function () {} };
    m.item = item;
    order = order.filter(function (k) { return k !== id; }).concat(id);
    if (order.length > MOST) {
      var old = order.shift();
      if (made[old].chooser) made[old].chooser.close(false);
      delete made[old];
    }
    return m;
  }

  /* Read anew at each asking: a copy that has come in since changes what it has. */
  function read(m) {
    if (m.asking) return m.asking;
    m.failed = null;
    m.asking = MM.api.get('/api/watch/tracks/' + encodeURIComponent(m.item.key)).then(function (data) {
      m.asking = null;
      m.data = data;
      if (m.chooser) m.chooser.set(state(m));
      told(m);
    }, function (err) {
      m.asking = null;
      m.failed = err && err.status === 404 ? 'Not found in Plex.' : 'Couldn’t load the languages.';
      told(m);
    });
    return m.asking;
  }

  function state(m) {
    var item = m.item;
    return Object.assign({ key: item.key, title: item.title, series: !!item.episode, wholeSeason: item.season, art: item.art }, m.data);
  }

  /* The line under the button and the sheet's row both say what was read. */
  function told(m) {
    m.paint();
    T.sheet.render();
  }

  function said(m) {
    return m.data ? MM.languages.line(m.data) : m.failed || 'Reading its languages…';
  }

  /* ── The chooser, beside what opened it where the screen has a side to spare ── */

  function place(box, opener) {
    if (!opener.getClientRects().length) return;
    var by = opener.getBoundingClientRect();
    var width = Math.min(WIDE, global.innerWidth - 24);
    var left = by.left + by.width / 2 > global.innerWidth / 2 ? by.right - width : by.left;
    var top = global.innerHeight - by.bottom - 20 >= ROOM ? by.bottom + 8 : Math.max(12, global.innerHeight - TALL - 12);
    box.style.setProperty('--lp-left', Math.max(12, Math.min(global.innerWidth - width - 12, left)) + 'px');
    box.style.setProperty('--lp-top', top + 'px');
  }

  function langs(item, opener, byKey, from) {
    var m = of(item);
    var asked = m.asked = {};
    m.under = from ? 1 : 0; // the menu it took the place of
    function back() {
      if (m.chooser && m.chooser.isOpen()) { m.chooser.back(); return; }
      // Back before its languages were read: it is not to open.
      m.asked = null;
      T.sheet.deep(0);
      if (from) from();
    }
    // Here, in the press itself, though the languages may still be on their way.
    T.sheet.deep(m.under + 1, back);
    function show() {
      if (m.asked !== asked) return;
      if (!m.data) { T.sheet.deep(0); return; }
      if (!m.chooser) {
        m.chooser = MM.tracks.create({
          wraps: [],
          host: document.getElementById('ttl') || document.body,
          placed: function (box) { place(box, m.by); },
          pick: function (change) { keep(m, change); },
          changed: function () { read(m); },
          depth: function (views) { T.sheet.deep(views && m.under + views, m.back); }
        });
        m.back = m.chooser.back;
      }
      m.by = opener;
      m.chooser.set(state(m));
      m.chooser.openLanguages(opener, byKey, from);
    }
    if (m.data) show();
    else read(m).then(show);
  }

  /* A choice of audio or subtitles is kept as this person's own; a reset puts their defaults back. */
  function keep(m, change) {
    var url = '/api/watch/tracks/' + encodeURIComponent(m.item.key);
    var sent = change.reset ? MM.api.delete(url)
      : MM.api.put(url, change.audio !== undefined ? { audio: change.audio } : { subtitle: change.subtitle });
    sent.then(function (data) {
      m.data = data;
      m.chooser.set(state(m));
      told(m);
      // Subtitles just added are already said to play.
      if (!global.UIFeedback || change.reset || change.added) return;
      global.UIFeedback.success(MM.tracks.said(change.audio !== undefined ? 'audio' : 'subtitle', Object.assign({ title: m.item.title }, data)));
    }, function () {
      if (global.UIFeedback) global.UIFeedback.error('Couldn’t keep that choice. Try again.');
    });
  }

  // A chooser is not left open over another title.
  global.addEventListener('hashchange', function () {
    Object.keys(made).forEach(function (key) { if (made[key].chooser) made[key].chooser.close(false); });
  });

  function line(item) {
    var m = of(item);
    var b = button('lp-door');
    b.setAttribute('aria-haspopup', 'dialog');
    b.appendChild(icon('i-captions'));
    var words = el('span', 'lp-door-words');
    b.appendChild(words);
    b.appendChild(icon('i-chevron-right', 'lp-door-go'));
    m.paint = function () {
      var again = !m.data && m.failed;
      words.textContent = said(m) + (again && m.failed !== 'Not found in Plex.' ? ' Try again' : '');
      b.classList.toggle('is-failed', !!again);
    };
    b.addEventListener('click', function (e) {
      e.stopPropagation();
      if (!m.data && m.failed) {
        read(m);
        m.paint();
        return;
      }
      langs(item, b, e.detail === 0);
    });
    read(m);
    m.paint();
    return b;
  }

  /* ── Another copy ── */

  function admin() { return !!(T.page && T.page.admin); }

  /* A film's copy on its way has its percent in what the page reads. */
  function percent(item, v) {
    var copy = !item.episode && T.page && T.page.now() && T.page.now().copy;
    return v.kind === 'run' && v.at === 1 && !v.waits && copy && copy.percent != null ? ', ' + Math.round(copy.percent) + '%' : '';
  }

  /* *failed*: the copy the swap brought did not play either, so another may be asked for. */
  function follow(m, failed) {
    if (follower) follower.close();
    follower = MM.anotherCopy.follow(m.item.key, function (v) {
      m.swap = v;
      T.sheet.render();
    }, { poor: true, admin: admin(), failed: failed });
  }

  function copyView(m) {
    var since = Date.now();
    /* A second press meant for the row that was here is not a yes. */
    function meant() { return Date.now() - since >= 300; }
    function press(label, cls, run) {
      var b = button(cls + ' lp-wide', label);
      b.setAttribute('data-k', 'copy-press');
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        if (meant()) run();
      });
      return b;
    }
    return {
      id: 'copy',
      title: function () { return 'Another copy'; },
      draw: function (node) {
        var v = m.swap;
        var box = el('div', 'lp-copy');
        box.setAttribute('role', 'status');
        if (!v) {
          var wait = el('div', 'play-on__wait');
          wait.appendChild(el('span', 'play-on__ring'));
          wait.appendChild(document.createTextNode('Looking…'));
          box.appendChild(wait);
        } else if (v.kind === 'offer') {
          box.appendChild(el('p', '', v.line + ' ' + v.note));
          if (v.error) box.appendChild(el('p', 'copy-error', v.error));
          box.appendChild(press(v.label, 'btn btn--primary', function () { follower.press(); }));
        } else if (v.kind === 'run') {
          var steps = MM.anotherCopy.steps(v.at, v.steps);
          var more = percent(m.item, v);
          if (more) steps.querySelector('.is-now span').textContent += more;
          box.appendChild(steps);
          box.appendChild(el('p', '', v.note));
        } else {
          box.appendChild(el('b', '', v.title));
          box.appendChild(el('p', '', v.line));
          if (v.note) box.appendChild(el('p', '', v.note));
          if (v.again) {
            box.appendChild(press(v.again, 'btn btn--secondary', function () {
              follow(m, true);
              follower.press();
            }));
          }
        }
        node.appendChild(box);
      }
    };
  }

  /* ── The sheet ── */

  function row(glyph, name, sub, key, press) {
    var b = button('play-on__row');
    b.setAttribute('data-k', key);
    var dot = el('span', 'play-on__icon');
    dot.appendChild(icon(glyph));
    b.appendChild(dot);
    var words = el('span', 'play-on__text');
    words.appendChild(el('b', '', name));
    words.appendChild(el('small', '', sub));
    b.appendChild(words);
    var end = el('span', 'play-on__end');
    end.appendChild(icon('i-chevron-right'));
    b.appendChild(end);
    b.addEventListener('click', function (e) {
      e.stopPropagation();
      press(b, e);
    });
    return b;
  }

  function heading(item) {
    if (item.season) return item.season.name;
    var ep = item.episode;
    if (!ep) return 'More';
    return 'E' + ep.number + (ep.title ? ' · ' + ep.title : '');
  }

  function open(item, opener) {
    var m = of(item);
    m.swap = null;
    T.sheet.show({
      id: 'more',
      title: function () { return heading(item); },
      /* The swap goes on without the sheet; the asking after it does not. */
      closed: function () { if (!item.season) follower.close(); },
      draw: function (node) {
        var list = el('div', 'play-on__list lp-deeds');
        list.appendChild(row('i-captions', 'Languages and subtitles', item.season && !m.failed ? 'For all its episodes' : said(m), 'lang', function (b, e) {
          /* The chooser takes the sheet's place, and hands the focus back to what opened the sheet. */
          T.sheet.close();
          langs(item, opener, e.detail === 0, function () { open(item, opener); });
        }));
        node.appendChild(list);
        if (item.season) return;
        var copy = row('i-rotate-right', 'It won’t play properly', m.swap ? m.swap.short + percent(item, m.swap) : 'Get another copy', 'copy', function () {
          T.sheet.push(copyView(m));
        });
        copy.setAttribute('data-opens', 'copy');
        list.appendChild(copy);
        if (item.file) {
          var file = row('i-film', 'The file', item.file.sub, 'file', function (b) { item.file.open(b); });
          file.setAttribute('data-opens', 'file');
          list.appendChild(file);
        }
      }
    }, opener);
    read(m);
    if (!item.season) follow(m);
  }

  T.more = { open: open, line: line, langs: langs };
})(window);
