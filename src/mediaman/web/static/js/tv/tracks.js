/**
 * The player's Audio & subtitles panel, which has its quality too, and the toast that says a phone took the TV over.
 *
 * tv.js keeps the player and its keys. It asks TV.tracks.can(play, viewer) whether to offer the
 * panel, and opens it with TV.tracks.open(play, viewer, closed), which answers
 * {id, kept, key(action), has(node), close(), busy()}: while it is open tv.js hands it 'up',
 * 'down', 'left', 'right', 'ok' and 'back', and `closed()` is called once, as it goes. busy() is
 * true while a change is asked for; where Plex refused it, `id` becomes the play that goes on and
 * `kept` is true until tv.js has it, so that the panel stays as the picture starts again. It sits in tv.js's notes
 * layer (#k), which tv.js scales to the window on every browser.
 *
 * A change goes to /api/tv/device/tracks and restarts the picture where it is, but for a subtitle
 * the TV draws itself, which is swapped over the picture as it plays. On a play someone
 * else started it is for that play alone: the server keeps nobody's choices for it.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var ROW_PX = 104;          // an option and the space under it, as tv.css draws them
  var ROWS = 5;              // seen at once in a column; the rest scroll into view
  var OUT_MS = 200;          // as long as tv.css takes to slide it away
  var CHANNELS = { 1: 'Mono', 2: 'Stereo', 6: '5.1', 8: '7.1' };
  var WHY = {
    stale: 'Something else started meanwhile. Try again.',
    not_playing: 'This isn’t playing any more.',
    track_unavailable: 'That one isn’t there any more. Choose another.',
    rate_limited: 'Too many changes just now. Wait a moment, then try again.',
    no_viewer: 'Choose who is watching first.',
    viewer_gone: 'Choose who is watching first.',
    refused: 'mediaman couldn’t change that just now. Try again.',
    silent: 'mediaman isn’t answering. Try again in a moment.',
  };
  /* Plex would not play the change, and what played goes on. */
  var KEPT = {
    audio: 'That audio can’t be played. Kept the one you had.',
    subtitle: 'Those subtitles can’t be played. Kept the ones you had.',
    quality: 'That quality can’t be played. Kept the one you had.',
  };
  /* As the remote offers them, in its words. */
  var QUALITIES = [
    ['original', 'Original', 'As it is, where the TV plays it'],
    // A word joiner keeps Wi-Fi from breaking at its hyphen.
    ['auto', 'Automatic', 'Converted, smoother on weak Wi-\u2060Fi'],
    ['best', '1080p', '8 Mbps'],
    ['1080p-5000', '1080p', '5 Mbps'],
    ['medium', '720p', '4 Mbps'],
    ['720p-2000', '720p', '2 Mbps'],
    ['low', '480p', '1.5 Mbps'],
  ];
  /* The row's ladder label for the step a play is on, or null for the original or an unknown one. */
  function stepLabel(id) {
    for (var i = 0; i < QUALITIES.length; i++) {
      if (QUALITIES[i][0] === id && id !== 'original' && id !== 'auto') return QUALITIES[i][1] + ' \u00b7 ' + QUALITIES[i][2];
    }
    return null;
  }
  /* Why Original plays converted, where the person can change it. */
  var NOT_ORIGINAL = {
    too_big_to_level: 'Too big to level: turn off Reduce loud sounds',
    cannot_level: 'Can’t level its sound: turn off Reduce loud sounds',
    image_subtitles: 'Not with these subtitles: turn them off',
    subtitle_unreadable: 'Not with these subtitles: turn them off',
  };

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }
  function tracksOf(play, kind) {
    var list = play && play[kind + '_tracks'];
    return list && list.length ? list : [];
  }

  /* Its name, and a line on what sets it apart from others of the same language. A track Plex
     gives no name is named by its language, as is audio whose layout the line says: Plex's name
     for it, "Français (AC3 Stereo)", would say the layout twice. Subtitles go by language alone. */
  function about(track, audio) {
    var nameless = /^Track \d+$/.test(track.label || '');
    var unnamed = nameless || !audio || Boolean(CHANNELS[track.channels]);
    var language = nameless || !audio ? ownName(track) : track.language_name;
    var label = audio ? track.label : String(track.label || '').replace(/\s*\([^()]*\)$/, '');
    var name = (unnamed && language) || label || language || track.title || (audio ? 'Audio' : 'Subtitles');
    var more = [];
    if (track.title && track.title !== name) more.push(track.title);
    if (audio && CHANNELS[track.channels]) more.push(CHANNELS[track.channels]);
    if (track.forced) more.push('Forced');
    // Short enough to fit the column's line beside a title and Forced.
    if (track.hearing_impaired) more.push('Hard of hearing');
    if (track.commentary) more.push('Commentary');
    return [name, more.join(' · ')];
  }

  /* Rows that would read the same get their format, or their place where that is the same too. */
  function apart(words, tracks) {
    var key = function (j, more) { return words[j].join('|') + (more ? '|' + formatOf(tracks[j]) : ''); };
    var twin = function (at, more) {
      for (var j = 0; j < words.length; j++) if (j !== at && key(j, more) === key(at, more)) return true;
      return false;
    };
    var extra = [], i;
    for (i = 0; i < words.length; i++) extra.push(!twin(i) ? '' : twin(i, true) ? 'Track ' + (i + 1) : formatOf(tracks[i]));
    for (i = 0; i < words.length; i++) if (extra[i]) words[i][1] = words[i][1] ? words[i][1] + ' · ' + extra[i] : extra[i];
  }

  function formatOf(track) {
    var named = /\(([^()]*)\)$/.exec(track.label || '');
    return named ? named[1] : String(track.codec || '').toUpperCase();
  }

  /* A language in its own words, as Plex names languages: "Deutsch", not "German". A browser
     that cannot say it has the name the server gave. */
  function ownName(track) {
    try {
      var own = new Intl.DisplayNames([track.language], { type: 'language' }).of(track.language);
      if (own && own !== track.language) return own.charAt(0).toUpperCase() + own.slice(1);
    } catch (e) { /* Not known here. */ }
    return track.language_name;
  }

  /* A person by their name as the rest of the TV writes it. */
  function whose(name) {
    name = String(name);
    return name + (/s$/i.test(name) ? '’' : '’s');
  }

  TV.tracks = {
    // Its quality can be changed whatever tracks it has.
    can: function (play, viewer) {
      return Boolean(play && play.play_id && viewer && TV.api && document.getElementById('k'));
    },
    open: open,
  };

  function open(play, viewer, closed) {
    var box = element('div', 'tk is-in');
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-label', 'Audio and subtitles');
    box.appendChild(element('h2', '', 'Audio & subtitles'));
    box.appendChild(element('p', 'tk-s', play.title));
    var cols = box.appendChild(element('div', 'tk-cols'));
    var columns = [], col = 0, busy = false, gone = false, playId = play.play_id;

    function column(head, kind, choices) {
      var node = cols.appendChild(element('div', 'tk-col tk-col-' + kind));
      node.appendChild(element('h3', '', head));
      var view = node.appendChild(element('div', 'tk-view'));
      var list = view.appendChild(element('div', 'tk-list'));
      var c = { view: view, list: list, items: [], row: 0 };
      for (var i = 0; i < choices.length; i++) {
        var words = choices[i].words;
        var button = list.appendChild(element('button', 'tk-o'));
        button.setAttribute('type', 'button');
        button.appendChild(element('i', 'tk-tick'));
        var label = button.appendChild(element('span', 'tk-n', words[0]));
        if (words[1]) label.appendChild(element('small', words[2] ? 'tk-now' : '', words[1]));
        var item = { node: button, kind: kind, id: choices[i].id, on: choices[i].on, col: columns.length, row: c.items.length };
        if (item.on) c.row = item.row;
        button.onclick = clicked(item);
        button.mmItem = item;
        c.items.push(item);
      }
      columns.push(c);
    }

    var audio = tracksOf(play, 'audio'), subtitles = tracksOf(play, 'subtitle'), choices = [], i;
    if (audio.length) {
      for (i = 0; i < audio.length; i++) {
        choices.push({ id: String(audio[i].id), words: about(audio[i], true), on: play.audio !== undefined ? String(play.audio) === String(audio[i].id) : Boolean(audio[i].selected) });
      }
      column('Audio', 'audio', choices);
    }
    if (subtitles.length) {
      var none = play.subtitle === null || play.subtitle === 'off' || (play.subtitle === undefined && !anySelected(subtitles));
      choices = [{ id: 'off', words: ['Off', ''], on: none }];
      // Those the TV cannot draw over the picture itself are burned into a converted one.
      var drawn = typeof window.VTTCue === 'function' && play.text_subtitles;
      var named = [];
      for (i = 0; i < subtitles.length; i++) {
        var words = about(subtitles[i], false);
        if (drawn && drawn.indexOf(String(subtitles[i].id)) < 0) words[1] = (words[1] ? words[1] + ' · ' : '') + 'Plays converted';
        named.push(words);
      }
      apart(named, subtitles);
      for (i = 0; i < subtitles.length; i++) {
        choices.push({ id: String(subtitles[i].id), words: named[i], on: play.subtitle !== undefined ? String(play.subtitle) === String(subtitles[i].id) : Boolean(subtitles[i].selected) });
      }
      column('Subtitles', 'subtitle', choices);
    }
    choices = [];
    for (i = 0; i < QUALITIES.length; i++) {
      var q = QUALITIES[i], on = (play.quality || 'original') === q[0], side = q[2], now = false;
      var adapt = play.adapt, plays = adapt ? stepLabel(adapt.step) : null;
      // Null once the stream has started without its video as it is.
      if (on && q[0] === 'original' && play.copied === null) {
        side = NOT_ORIGINAL[play.original_why] || 'Plays as Automatic on this TV';
      }
      if (on && plays && q[0] === 'auto' && adapt.from === 'auto') {
        side = 'Playing ' + plays + ' now';
        now = true;
      } else if (on && plays && q[0] === 'original' && adapt.from === 'original' && !(play.copied === null && play.original_why)) {
        side = 'Playing ' + plays + ' for now: connection too slow';
        now = true;
      }
      choices.push({ id: q[0], words: [q[1], side, now], on: on });
    }
    column('Quality', 'quality', choices);
    // Three columns take a wider panel, so that each is as wide as two are.
    var look = 'tk' + (columns.length > 2 ? ' tk-wide' : '');
    box.className = look + ' is-in';

    var own = viewer && viewer.name === play.by;
    var series = play.season !== null && play.season !== undefined;
    // A quality is kept for the person chosen here, on this TV alone, whoever's play it is.
    var line = box.appendChild(element('p', 'tk-k', (own ?
      whose(viewer.name) + ' audio and subtitles, kept for ' + (series ? 'every episode of ' : '') + play.title + '.' :
      'Audio and subtitles for this play only' + (play.by ? '; ' + whose(play.by) + ' stay as they are.' : '.')) +
      ' Quality, kept as ' + whose(viewer.name) + ' on this TV.'));
    line.setAttribute('role', 'status');

    function anySelected(list) {
      for (var n = 0; n < list.length; n++) if (list[n].selected) return true;
      return false;
    }

    /* `held`: the lists stay where they are, as under a pointer, which would otherwise find the
       next option slid under it and walk down the list. */
    function paint(held) {
      for (var c = 0; c < columns.length; c++) {
        var at = columns[c], items = at.items;
        for (var r = 0; r < items.length; r++) {
          var lit = c === col && r === at.row;
          items[r].node.className = 'tk-o' + (items[r].on ? ' on' : '') + (lit ? ' f' : '') + (lit && busy ? ' is-busy' : '');
          if (lit && items[r].node.focus) focusStill(items[r].node);
        }
        // The focused option is kept in view, two from the top where the list goes on; a column
        // the focus has left shows the one ticked in it.
        var shift = held ? at.shift || 0 : Math.max(0, Math.min((c === col ? at.row : ticked(at)) - 2, items.length - ROWS)) * ROW_PX;
        at.shift = shift;
        at.list.style.webkitTransform = at.list.style.transform = shift ? 'translateY(' + -shift + 'px)' : '';
        // A fade at an edge with more beyond it.
        at.view.className = 'tk-view' + (shift ? ' is-up' : '') + (shift < (items.length - ROWS) * ROW_PX ? ' is-down' : '');
      }
    }

    function ticked(at) {
      for (var r = 0; r < at.items.length; r++) if (at.items[r].on) return r;
      return at.row;
    }

    /* A browser that scrolls to what takes the focus all the same, as those before preventScroll
       do, is put back where it was: the list moves alone. */
    function focusStill(node) {
      var held = [];
      for (var up = node.parentNode; up && up.nodeType === 1; up = up.parentNode) held.push([up, up.scrollTop, up.scrollLeft]);
      node.focus({ preventScroll: true });
      for (var n = 0; n < held.length; n++) {
        if (held[n][0].scrollTop !== held[n][1]) held[n][0].scrollTop = held[n][1];
        if (held[n][0].scrollLeft !== held[n][2]) held[n][0].scrollLeft = held[n][2];
      }
    }

    function say(words) { line.textContent = words; }

    function pick(item, held) {
      if (busy || gone) return;
      col = item.col;
      columns[col].row = item.row;
      if (item.on) { close(); return; }
      busy = true;
      paint(held);
      var body = { play_id: playId };
      body[item.kind] = item.id;
      TV.api.post('tracks', body, function (status, got) {
        busy = false;
        var ok = status === 200 && got.ok !== false;
        if (ok && !gone) {
          close();
          // The next poll carries the change: the picture starts again with it, or a drawn subtitle is swapped.
          if (window.MMTV) window.MMTV.tell();
        }
        if (ok) return;
        var why = got.kept ? KEPT[item.kind] : WHY[got.error] || (status ? WHY.refused : WHY.silent);
        // What played goes on as a new play: a change picked next is for that one.
        if (got.kept && got.play_id) { playId = handle.id = got.play_id; handle.kept = true; }
        // The picture starting again may have closed the panel before the answer came.
        if (gone) { if (TV.toast) TV.toast(why); return; }
        say(why);
        paint(held);
      });
    }

    function clicked(item) {
      return function () { pick(item, true); };
    }

    function key(action) {
      var at = columns[col];
      if (action === 'back') close();
      else if (action === 'ok') { if (at) pick(at.items[at.row]); }
      else if (action === 'up' && at && at.row > 0) at.row -= 1;
      else if (action === 'down' && at && at.row < at.items.length - 1) at.row += 1;
      else if (action === 'left' && col > 0) col -= 1;
      else if (action === 'right' && col < columns.length - 1) col += 1;
      if (!gone) paint();
      return true;
    }

    function itemAt(node) {
      for (; node && node !== box; node = node.parentNode) if (node.mmItem) return node.mmItem;
      return null;
    }
    // Hover is focus, as everywhere on the TV; a pointer that has not gone anywhere moves nothing.
    box.onmousemove = function (e) {
      if (window.MMTV && !window.MMTV.moved(e)) return;
      var item = itemAt(e.target);
      if (!item || (item.col === col && item.row === columns[col].row)) return;
      col = item.col;
      columns[col].row = item.row;
      paint(true);
    };

    function has(node) {
      for (; node; node = node.parentNode) if (node === box) return true;
      return false;
    }

    function close() {
      if (gone) return;
      gone = true;
      box.className = look + ' is-out';
      setTimeout(function () { if (box.parentNode) box.parentNode.removeChild(box); }, OUT_MS);
      closed();
    }

    var handle = { id: play.play_id, kept: false, key: key, has: has, close: close, busy: function () { return busy; } };
    document.getElementById('k').appendChild(box);
    paint();
    // Drawn where it starts from first, so that it slides in.
    void box.offsetWidth;
    box.className = look;
    return handle;
  }

  /* ── a phone takes the TV over ── */

  var lastVia = null;        // of what played last, while it played

  function tookOver(play) {
    var root = document.documentElement;
    var browsing = Boolean(root.classList) && root.classList.contains('is-app');
    var was = lastVia;
    lastVia = play.via || null;
    // What the TV started, or what goes on from the same phone, needs no word.
    if (play.via === 'tv' || !play.by || !TV.toast || !(browsing || was === 'tv')) return;
    TV.toast('<b>' + TV.esc(play.by) + '</b> sent <em>' + TV.esc(play.title) + '</em> from their phone', true);
  }

  if (window.MMTV) {
    window.MMTV.onPlayStart(tookOver);
    window.MMTV.onPlayEnd(function () { lastVia = null; });
  }
})();
