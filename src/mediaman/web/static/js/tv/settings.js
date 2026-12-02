/**
 * The TV's settings for who is watching: who that is, their playback on TVs, the people paired
 * with this TV, and the TV itself. Nothing of an admin's: those stay on the phone and computer.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  if (!window.MMTV || !TV.screen || !TV.people) return;

  var SWITCHES = [
    { key: 'auto_skip', label: 'Skip intros and credits', note: 'By itself, where the film marks them' },
    { key: 'reduce_loud', label: 'Reduce loud sounds', note: 'Quieter explosions, clearer speech · Stereo while on',
      none: 'Not available on this server', can: 'loud_available' },
    // Of the TV itself, whoever watches: for a TV that shows HDR badly, or sound that goes astray.
    { key: 'hdr_surround', label: 'HDR and surround sound', note: 'Where this TV plays them · Off plays SDR and stereo', tv: true },
  ];

  var READ_TRIES = 3;      // the first read of the switches is tried this often, a few seconds apart
  var READ_GAP_MS = 2500;

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }
  function button(parent, className, text, go) {
    var node = parent.appendChild(element('button', className, text));
    node.setAttribute('type', 'button');
    node.setAttribute('data-f', '');
    node.onclick = TV.safe(go);
    return node;
  }
  function section(el, title) {
    var part = el.appendChild(element('section', 'tvs-part'));
    part.appendChild(element('h2', 'tvs-h', title));
    return part;
  }

  /* A switch's look follows `on`; null while it is not known yet. */
  function shown(node, on) {
    // Classes, not className, so that the focus ring stays on a switch flipped under it.
    node.classList[on === null ? 'add' : 'remove']('is-wait');
    node.classList[on ? 'add' : 'remove']('is-on');
    node.setAttribute('aria-checked', on ? 'true' : 'false');
    node.mmOn = on;
  }

  /* The person's switches go in `part`, the TV's own in `tvPart`. */
  function drawSwitches(part, tvPart) {
    var nodes = {};
    for (var i = 0; i < SWITCHES.length; i++) {
      var row = TV.focus.row((SWITCHES[i].tv ? tvPart : part).appendChild(element('div', 'tvs-row')));
      var node = button(row, 'tvs-switch', '', flip(SWITCHES[i]));
      node.setAttribute('role', 'switch');
      var words = node.appendChild(element('span', 'tvs-words'));
      words.appendChild(element('span', 'tvs-label', SWITCHES[i].label));
      node.mmNote = words.appendChild(element('span', 'tvs-note', SWITCHES[i].note));
      node.appendChild(element('span', 'tvs-knob'));
      shown(node, null);
      node.mmFrom = 0;
      nodes[SWITCHES[i].key] = node;
    }
    /* Where the server says it cannot do what a switch asks, the switch shows off and says so. */
    function can(which, got) {
      var node = nodes[which.key], off = Boolean(which.can) && got[which.can] === false;
      node.mmOff = off;
      node.classList[off ? 'add' : 'remove']('is-off');
      if (off) node.setAttribute('aria-disabled', 'true'); else node.removeAttribute('aria-disabled');
      node.mmNote.textContent = off ? which.none : which.note;
    }
    // Every question sent is counted, and each switch keeps the count of what it shows: an answer
    // that crossed a later one on the way, or a later press, is not taken. It keeps its own last press
    // too, whose failure is said even where a later answer already showed what is set.
    var asks = 0;
    function took(ask, status, got) {
      for (var i = 0; i < SWITCHES.length; i++) {
        var key = SWITCHES[i].key;
        if (ask < nodes[key].mmFrom) continue;
        if (status === 200) { nodes[key].mmFrom = ask; can(SWITCHES[i], got); }
        shown(nodes[key], nodes[key].mmOff ? false : status === 200 && typeof got[key] === 'boolean' ? got[key] : nodes[key].mmOn);
      }
      return status === 200;
    }
    function flip(which) {
      return function () {
        var node = nodes[which.key];
        if (node.mmOn === null && unread) { say(false); read(0); return; }
        if (node.mmOn === null || node.mmOff) return;
        var was = node.mmOn, body = {};
        body[which.key] = !was;
        shown(node, !was);
        var ask = node.mmFrom = node.mmPressed = asks += 1;
        TV.api.post('settings', body, function (status, got) {
          if (took(ask, status, got)) return;
          if (ask === node.mmFrom) shown(node, was);
          if (ask === node.mmPressed && status !== 409) TV.toast('That wasn’t saved. Try again.');
        });
      };
    }
    // An empty body changes nothing and answers what is set. Where it is not answered, it is asked
    // again quietly; after that the switches say so, and a press on one asks once more.
    var unread = false;
    function say(failed) {
      unread = failed;
      for (var i = 0; i < SWITCHES.length; i++) nodes[SWITCHES[i].key].mmNote.textContent = failed ? 'Couldn’t load · Press to try again' : SWITCHES[i].note;
    }
    function read(tried) {
      var ask = asks += 1;
      TV.api.post('settings', {}, function (status, got) {
        if (took(ask, status, got)) return;
        if (tried + 1 < READ_TRIES) setTimeout(TV.safe(function () { read(tried + 1); }), READ_GAP_MS);
        else say(true);
      });
    }
    read(0);
  }

  function drawPeople(part, list) {
    var row = part.appendChild(element('div', 'tvs-people'));
    for (var i = 0; i < list.length; i++) {
      var one = row.appendChild(element('div', 'tvs-person'));
      one.appendChild(TV.people.face(list[i], 'tvp-av--s'));
      one.appendChild(element('span', 'tvs-person-n', list[i].name));
    }
  }

  /* The rows of `col` that have something to focus, top to bottom. */
  function rowsIn(col) {
    var found = col.querySelectorAll('.tv-row'), out = [];
    for (var i = 0; i < found.length; i++) {
      var items = found[i].querySelectorAll('[data-f]');
      for (var j = 0; j < items.length; j++) if (items[j].getAttribute('hidden') === null) { out.push(found[i]); break; }
    }
    return out;
  }
  function middle(node) {
    var box = node.getBoundingClientRect();
    return box.top + box.height / 2;
  }

  /* The page is two columns: Up and Down keep to the focus's column, Up from its top going to the
     top bar and Down from its foot to the other column's row below, if any; Left and Right, with nothing further in the row, cross to the other column's row
     level with it, and straight back to where they came from. Where there is nowhere to go, the
     focus nudges. */
  var crossed = null;   // {from, to, what}: the last move across from one column to the other
  function moveIn(el, what) {
    var at = TV.focus.current(), cols = el.querySelectorAll('.tvs-col'), back = crossed;
    crossed = null;
    if (!at || cols.length < 2 || !el.contains(at)) return false;
    var mine = cols[0].contains(at) ? 0 : 1, rows = rowsIn(cols[mine]), row = null, i;
    for (i = 0; i < rows.length; i++) if (rows[i].contains(at)) row = rows[i];
    if (!row) return false;
    if (what === 'up' || what === 'down') {
      var next = rows[rows.indexOf(row) + (what === 'down' ? 1 : -1)];
      // Down at the foot of a column goes on to the nearest row below it in the other column.
      var across = what === 'down' && !next ? rowsIn(cols[1 - mine]) : [], below = Infinity;
      for (i = 0; i < across.length; i++) {
        var drop = middle(across[i]) - middle(row);
        if (drop > 0 && drop < below) { below = drop; next = across[i]; }
      }
      TV.focus.into(next || (what === 'up' ? document.getElementById('tva-bar') : null), what);
      return true;
    }
    var items = row.querySelectorAll('[data-f]'), shown = [];
    for (i = 0; i < items.length; i++) if (items[i].getAttribute('hidden') === null) shown.push(items[i]);
    var place = shown.indexOf(at);
    if (shown[place + (what === 'right' ? 1 : -1)]) return false;
    if (back && back.to === at && back.what !== what && el.contains(back.from) && back.from.getAttribute('hidden') === null) {
      TV.focus.to(back.from);
      return true;
    }
    var other = (what === 'right') === (mine === 0) ? rowsIn(cols[1 - mine]) : [], best = null, off = Infinity;
    for (i = 0; i < other.length; i++) {
      var gap = Math.abs(middle(other[i]) - middle(row));
      if (gap < off) { off = gap; best = other[i]; }
    }
    TV.focus.into(best, what);
    if (TV.focus.current() !== at) crossed = { from: at, to: TV.focus.current(), what: what };
    return true;
  }

  var shownIn = null;   // the settings screen's element

  TV.screen.add('settings', {
    key: function (what) {
      return Boolean(shownIn) && (what === 'up' || what === 'down' || what === 'left' || what === 'right') && moveIn(shownIn, what);
    },
    draw: function (el) {
      shownIn = el;
      var page = el.appendChild(element('div', 'tvs tvs-page'));
      page.appendChild(element('h1', 'tvs-title', 'Settings'));
      var cols = page.appendChild(element('div', 'tvs-cols'));
      var left = cols.appendChild(element('div', 'tvs-col'));
      var right = cols.appendChild(element('div', 'tvs-col'));

      var signed = section(left, 'Signed in as');
      var who = TV.focus.row(signed.appendChild(element('div', 'tvs-row tvs-who')));
      var pic = who.appendChild(element('span'));
      var name = who.appendChild(element('span', 'tvs-who-n'));
      var swap = button(who, 'tvs-btn', 'Switch person', function () { TV.screen.push('who', {}); });
      var playback = section(left, 'Playback');
      var shownAs = null;
      // Who is watching may be known only once `me` answers, as after a reload.
      function signedIn(count) {
        var now = TV.people.viewer();
        var key = now ? now.id + ' ' + now.name : '';
        if (key !== shownAs) {
          shownAs = key;
          var face = now ? TV.people.face(now, 'tvp-av--m') : element('span');
          who.insertBefore(face, pic);
          who.removeChild(pic);
          pic = face;
          name.textContent = now ? now.name : 'Nobody yet';
          var heading = playback.firstChild;
          heading.textContent = now ? 'Playback for ' : 'Playback';
          if (now) heading.appendChild(element('span', 'tvs-h-n', now.name));
        }
        // With one person paired there is nobody to switch to; until `me` says, it stays.
        var alone = count < 2;
        if (alone === (swap.getAttribute('hidden') !== null)) return;
        if (alone) swap.setAttribute('hidden', ''); else swap.removeAttribute('hidden');
        if (alone && TV.focus.current() === swap) TV.focus.settle();
      }
      signedIn();

      var here = section(right, 'People on this TV');
      var listed = here.appendChild(element('div', 'tvs-list'));
      TV.people.me(function (got) {
        // Where the server does not answer, the people already drawn stay.
        if (!got && listed.firstChild) return;
        while (listed.firstChild) listed.removeChild(listed.firstChild);
        drawPeople(listed, got ? got.people : []);
        if (got) signedIn(got.people.length);
      });
      var pair = TV.focus.row(here.appendChild(element('div', 'tvs-row')));
      button(pair, 'tvs-btn', 'Pair another person', function () { window.MMTV.tell('pair'); });

      var thisTv = section(right, 'This TV');
      drawSwitches(playback, thisTv);
      // Coming into the row, the focus lands on Leave, never on Unpair by where it came from.
      var tv = TV.focus.row(thisTv.appendChild(element('div', 'tvs-row')), { entry: function () { return leave; } });
      var leave = button(tv, 'tvs-btn', 'Leave the app', function () { TV.leave(); });
      button(tv, 'tvs-btn tvs-btn--warn', 'Unpair this TV', function () { window.MMTV.tell('unpair'); });
    },
  });
})();
