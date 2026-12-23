/**
 * Who is watching: the picker, the avatar menu, leaving the app and coming back to it.
 *
 * TV.people.cold() runs on a cold open, once tv.js has polled and settled any film to pick up:
 * with two or more people paired it asks who is watching, the face last picked on this TV in
 * focus (localStorage mm-tv-who); with one, it goes straight to Home, as it does after a film
 * the page opened on (one picked up after a restart) while someone is chosen. TV.people.menu() is the
 * top bar's avatar menu. TV.people.gone(error) is api.js's word that the chosen person is no
 * longer one of this TV's: the picker again, or the one person left, picked.
 * For settings.js: TV.people.face(person, className), TV.people.me(done).
 *
 * "Leave the app" is kept across reloads (localStorage mm-tv-left); tv.js's remote-only screen
 * then carries a pill, and Up or a press on it brings the app back.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  if (!window.MMTV || !TV.screen) return;

  var WHO = 'mm-tv-who';
  var LEFT = 'mm-tv-left';
  var ONE = 'mm-tv-one';     // the last poll had one person here, chosen: a cold open goes straight to Home
  var HINT_MS = 8000;        // the way back fades after this long with no key, as the idle screen dims

  var seen = null;           // the last poll that said the TV is ready
  var known = null;          // the last answer of `me`: the people with their ids
  var waiting = false;       // a cold open came before the first poll was taken in
  var fixing = false;        // a person who left is being replaced
  var queued = null;         // what to draw, asked for while that was under way, should it fail
  var whoEl = null;          // the picker, while it is up
  var whoCold = false;       // the picker came up on a cold open, not from Settings or a removal
  var opened = false;        // the app has opened on this page
  var played = false;        // a film played on this page before the app opened
  var watching = null;       // the name of who was watching, as last known
  var unpicked = false;      // choosing the one person here has just failed

  function stored(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }
  function store(key, value) {
    try {
      if (value === null) localStorage.removeItem(key); else localStorage.setItem(key, value);
    } catch (e) { /* It is forgotten on the next reload. */ }
  }

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }
  function button(className, text, go) {
    var node = element('button', className, text);
    node.setAttribute('type', 'button');
    node.setAttribute('data-f', '');
    node.onclick = TV.safe(go);
    return node;
  }

  /* A person's picture over their letter, which shows where there is none or it fails to load. */
  function face(person, className) {
    var disc = element('span', 'tvp-av' + (className ? ' ' + className : ''));
    disc.setAttribute('data-l', window.MMTV.initials(person.name));
    disc.setAttribute('aria-hidden', 'true');
    if (person.avatar) {
      var picture = element('img');
      picture.setAttribute('alt', '');
      picture.onerror = function () { picture.className = 'gone'; };
      picture.src = person.avatar;
      disc.appendChild(picture);
    }
    return disc;
  }

  function people() { return (known && known.people) || []; }
  function avatarOf(name) {
    var list = people();
    for (var i = 0; i < list.length; i++) if (list[i].name === name) return list[i].avatar;
    return seen && seen.avatars ? seen.avatars[name] : null;
  }
  /* Who is watching now, {id, name, avatar}, or null. */
  function viewer() {
    var chosen = (known && known.viewer) || (seen && seen.viewer);
    return chosen ? { id: chosen.id, name: chosen.name, avatar: avatarOf(chosen.name) } : null;
  }

  function me(done) {
    TV.api.get('me', function (status, got) {
      if (status === 200 && got.people) { known = got; paintMe(); }
      done(status === 200 && got.people ? got : null);
    });
  }

  /* The top bar's avatar: the face of who is watching; while the picker is up, nobody's. */
  function paintMe() {
    var node = document.getElementById('tva-me');
    if (!node) return;
    var now = viewer();
    if (now) watching = now.name;
    if (whoEl) now = null;
    var key = now ? now.id + ' ' + now.name + ' ' + (now.avatar || '') : '';
    if (node.mmShows === key) return;
    node.mmShows = key;
    node.textContent = now ? window.MMTV.initials(now.name) : '';
    if (now && now.avatar) {
      var picture = element('img');
      picture.setAttribute('alt', '');
      picture.onerror = function () { picture.className = 'gone'; };
      picture.src = now.avatar;
      node.appendChild(picture);
    }
    node.setAttribute('aria-label', now ? 'Watching as ' + now.name + '. Switch person or settings' : 'Who is watching');
  }

  /* Watch as `person`; `then` runs once the server has it, `after` whatever came of it, told whether
     it went, and returns true where it has told of a failure itself. */
  function choose(person, then, after) {
    // Home asked for ahead was asked as whoever watched before.
    TV.api.forget();
    if (TV.asked) TV.asked.change();
    TV.api.post('viewer', { user_id: person.id }, function (status, got) {
      var went = status === 200 && Boolean(got.people);
      if (went) known = got;
      // It went on as whoever watched before where it did not go.
      if (TV.asked) TV.asked.watch(viewer() ? viewer().id : null);
      var told = after ? after(went) : false;
      if (went) {
        store(WHO, String(person.id));
        paintMe();
        if (then) then();
      } else if (status !== 409 && !told) {
        // A 409 brings the picker back by itself, through gone().
        TV.toast('Couldn’t switch to ' + person.name + '. Try again.');
      }
    });
  }

  /* ── Who's watching ── */

  /* `list` null: the heading alone, while the people are asked for. */
  function fillWho(el, list) {
    var was = TV.focus.current(), now = viewer() ? String(viewer().id) : '';
    // A cold open starts on the face picked last on this TV; Switch person, on who is watching.
    var want = was && was.mmId !== undefined && el.contains(was) ? String(was.mmId) : whoCold ? stored(WHO) || now : now || stored(WHO);
    while (el.firstChild) el.removeChild(el.firstChild);
    el.appendChild(element('h1', 'tvp-who-h', 'Who’s watching?'));
    if (!list) return;
    var row = TV.focus.row(el.appendChild(element('div', 'tvp-faces')));
    var at = null;
    for (var i = 0; i < list.length; i++) {
      var pick = row.appendChild(button('tvp-pick', '', picked(list[i])));
      pick.mmId = list[i].id;
      pick.appendChild(face(list[i]));
      pick.appendChild(element('span', 'tvp-name', list[i].name));
      if (!at || String(list[i].id) === want) at = pick;
      if (String(list[i].id) === want) want = null;
    }
    if (!list.length) el.appendChild(element('p', 'tvp-note', 'Can’t reach mediaman. Trying again by itself.'));
    if (at) TV.focus.to(at);
  }
  function picked(person) {
    return function () { choose(person, function () { TV.screen.root('home'); }); };
  }

  /* The picker as it is now: drawn from what is known, then from the server. */
  function refreshWho() {
    if (!whoEl) return;
    var el = whoEl;
    if (!el.firstChild) fillWho(el, null);
    me(function (got) {
      if (el !== whoEl) return;
      if (got) fillWho(el, got.people);
      else {
        // Faces already drawn stay, focus and all; the server's silence is only told where there are none.
        if (!el.querySelector('.tvp-pick')) fillWho(el, []);
        setTimeout(TV.safe(refreshWho), 3000);
      }
      TV.focus.settle();
    });
  }

  TV.screen.add('who', {
    // Home or Search from here would go on as whoever watched last, never asked.
    alone: true,
    draw: function (el, args) {
      // The shell owns the screen's own classes, which move it in.
      whoEl = el.appendChild(element('div', 'tvp-who'));
      whoCold = Boolean(args.cold);
      paintMe();
      if (known) fillWho(whoEl, people());
      refreshWho();
    },
    leave: function (el) {
      if (whoEl && whoEl.parentNode === el) whoEl = null;
      paintMe();
    },
  });

  /* tv.js's own splash, held while the first screen is not yet known: nothing bare shows meanwhile. */
  TV.screen.add('wait', {
    alone: true,
    draw: function (el) {
      el.innerHTML = '<div class="page">' + window.MMTV.splash + '</div>';
      document.documentElement.classList.add('tv-wait');
    },
    leave: function () { document.documentElement.classList.remove('tv-wait'); },
    back: function () { return true; },
  });

  function decide() {
    var count = (seen.people || []).length;
    if (count >= 2 && !(played && seen.viewer)) {
      if (TV.screen.top() === 'who') refreshWho(); else TV.screen.root('who', { cold: true });
      return;
    }
    // Home asked for with nobody chosen would be refused: the one person is chosen first.
    if (count === 1 && !seen.viewer) pickOne();
    else home();
  }
  function pickOne() {
    if (TV.screen.top() !== 'wait') TV.screen.root('wait');
    replace(function () {
      if (viewer()) { home(); return; }
      unpicked = true;
      TV.screen.root('unpicked');
    });
  }

  /* The one person here could not be chosen: Home, asked for with nobody chosen, would be refused. */
  TV.screen.add('unpicked', {
    alone: true,
    draw: function (el) {
      // Put back by a reload, it was no failure of this page's: the choice is made again.
      if (!unpicked) { setTimeout(TV.safe(pickOne), 0); return; }
      unpicked = false;
      var name = people().length ? people()[0].name : (seen && seen.people && seen.people[0]) || '';
      var msg = el.appendChild(element('div', 'tvp-who')).appendChild(element('div', 'tvh-msg'));
      msg.appendChild(element('h2', '', name ? name + '’s profile didn’t open' : 'Your profile didn’t open'));
      msg.appendChild(element('p', '', 'mediaman couldn’t open it just now. Try again in a moment.'));
      var row = TV.focus.row(msg.appendChild(element('div', 'tvh-btns')));
      TV.focus.to(row.appendChild(button('tvh-btn', 'Try again', pickOne)));
    },
  });
  function home() {
    TV.screen.root('home');
    // The empty picker that waited for the poll left the focus in the top bar.
    TV.focus.settle(barItems());
  }
  function barItems() {
    var bar = document.getElementById('tva-bar');
    var items = bar ? bar.querySelectorAll('[data-f]') : [], n = 0;
    for (var i = 0; i < items.length; i++) if (items[i].getAttribute('hidden') === null) n += 1;
    return n;
  }

  /* The chosen person is no longer one of this TV's: the picker again, or the one person left,
     chosen. `orElse` draws what is to show where neither came of it. */
  function replace(orElse) {
    // One asked for meanwhile is not made twice: where this one comes to nothing, its `orElse` draws.
    if (fixing) { if (orElse) queued = orElse; return; }
    fixing = true;
    var was = watching;
    var settle = function () {
      fixing = false;
      var also = queued;
      queued = null;
      return orElse || also;
    };
    me(function (got) {
      if (!got) { var failed = settle(); if (failed) failed(); return; }
      // Who left is told, and who watches now, where the TV moved on by itself.
      var said = was ? '<b>' + TV.esc(was) + '</b> is no longer on this TV.' : '';
      if (got.people.length === 1) {
        var next = got.people[0];
        choose(next, function () {
          if (orElse) orElse(); else TV.screen.root('home');
          if (said && next.name !== was) TV.toast(said + ' <b>' + TV.esc(next.name) + '</b> is watching now.', true);
        }, function (went) {
          var failed = settle();
          if (went || !failed) return false;
          failed();
          return true;
        });
        return;
      }
      var none = settle();
      paintMe();
      if (got.people.length > 1) {
        if (TV.screen.top() === 'who') fillWho(whoEl, got.people);
        else TV.screen.root('who', {});
        if (said) TV.toast(said, true);
      } else if (none) none();
    });
  }

  /* ── the avatar menu ── */

  function openMenu() {
    var box = element('div', 'tvp-menu');
    box.setAttribute('role', 'menu');
    var now = viewer();
    if (now) {
      var head = box.appendChild(element('div', 'tvp-menu-me'));
      head.appendChild(face(now, 'tvp-av--m'));
      var words = head.appendChild(element('div', 'tvp-menu-who'));
      words.appendChild(element('span', 'tvp-menu-k', 'Watching as'));
      words.appendChild(element('span', 'tvp-menu-n', now.name));
    }
    var list = TV.focus.row(box.appendChild(element('div', 'tvp-menu-list')), { vertical: true });
    var all = people();
    for (var i = 0; i < all.length; i++) {
      if (now && all[i].id === now.id) continue;
      var other = list.appendChild(button('tvp-item tvp-item--p', '', switchTo(all[i])));
      other.appendChild(face(all[i], 'tvp-av--s'));
      other.appendChild(element('span', 'tvp-item-n', all[i].name));
    }
    list.appendChild(button('tvp-item', 'Settings', function () { TV.close(function () { TV.screen.push('settings'); }); }));
    list.appendChild(button('tvp-item', 'Leave the app', function () { TV.close(TV.leave); }));
    list.appendChild(button('tvp-item', 'Unpair this TV', function () { TV.close(function () { window.MMTV.tell('unpair'); }); }));
    var dim = element('div', 'tvp-veil');
    dim.appendChild(box);
    dim.onclick = TV.safe(function (e) { if (e && e.target === dim) TV.close(); });
    TV.layer(dim, { focus: 0 });
  }
  function switchTo(person) {
    return function () {
      TV.close(function () {
        choose(person, function () {
          TV.toast('Watching as <b>' + TV.esc(person.name) + '</b>', true);
          TV.screen.root('home');
        });
      });
    };
  }

  /* ── leaving the app, and the way back from tv.js's remote-only screen ── */

  var away = false, hintTimer = null;
  var hint = document.createElement('button');
  hint.className = 'tvp-in';
  hint.setAttribute('type', 'button');
  hint.appendChild(element('span', 'tvp-in-k', '▲'));
  hint.appendChild(element('span', '', 'Open the mediaman app'));
  hint.onclick = TV.safe(function () { TV.enter(); });
  var over = document.getElementById('tvx');
  if (over) over.appendChild(hint);

  function showHint() {
    clearTimeout(hintTimer);
    var want = away && window.MMTV.mode() === 'idle';
    hint.className = want ? 'tvp-in on' : 'tvp-in';
    if (want) hintTimer = setTimeout(TV.safe(function () { hint.className = 'tvp-in'; }), HINT_MS);
  }

  var leave = TV.leave, enter = TV.enter;
  TV.leave = function () { away = true; store(LEFT, '1'); leave(); showHint(); };
  TV.enter = function () { away = false; store(LEFT, null); enter(); showHint(); };

  document.addEventListener('keydown', TV.safe(function (e) {
    if (!away || window.MMTV.mode() !== 'idle') return;
    if (TV.keyOf(e) !== 'up') { showHint(); return; }
    if (e.preventDefault) e.preventDefault();
    if (e.stopPropagation) e.stopPropagation();
    TV.enter();
  }), true);
  document.addEventListener('mousemove', TV.safe(function (e) { if (window.MMTV.moved(e) && away && hint.className === 'tvp-in') showHint(); }), false);
  window.MMTV.onMode(TV.safe(showHint));

  /* ── what each poll says ── */

  function sameList(a, b) {
    return JSON.stringify([a.people, a.avatars]) === JSON.stringify([b.people, b.avatars]);
  }

  window.MMTV.onPoll(TV.safe(function (got) {
    if (!got || got.state !== 'ready') return;
    var before = seen;
    seen = got;
    var one = (got.people || []).length === 1 && got.viewer ? '1' : null;
    if (one !== stored(ONE)) store(ONE, one);
    if (waiting) { waiting = false; decide(); }
    else if (before && !sameList(before, got)) {
      // A phone paired this TV or left it: the picker shows who is here now.
      known = null;
      refreshWho();
    }
    if (before && before.viewer && !got.viewer && TV.screen.top()) TV.people.gone('viewer_gone');
    paintMe();
  }));

  /* Someone says on their phone that they watch what plays too: the TV says so as it happens, for
     the film's own screen names them only while its controls show. Not while it loads: that page
     names them all as it is, and what is said then is who sent the film. */
  var JOIN_FACES = 3;        // as many faces as the words can name: any more are its "others"
  /* What the toast says of them: their faces, then the words. *told* are those it shows already,
     whose faces stay as they are while the others land beside them. */
  function joinCard(came, told) {
    var card = element('div', 'tvp-join' + (told.length ? ' is-more' : ''));
    var faces = element('span', 'tvp-join-faces');
    for (var i = 0; i < came.length && i < JOIN_FACES; i++) {
      faces.appendChild(face({ name: came[i], avatar: avatarOf(came[i]) }, 'tvp-av--s' + (told.indexOf(came[i]) === -1 ? '' : ' was')));
    }
    var say = element('span', 'tvp-join-say');
    say.innerHTML = TV.namesOf(came.map(function (n) { return '<b>' + TV.esc(n) + '</b>'; })) + (came.length > 1 ? ' are' : ' is') + ' watching too';
    card.appendChild(faces);
    card.appendChild(say);
    return card;
  }
  var playSeen = null;
  var cameLately = [];
  var cameAt = 0;
  window.MMTV.onPoll(TV.safe(function (got) {
    var was = playSeen;
    var now = playSeen = got && got.play ? { id: got.play.play_id, people: got.play.together || [] } : null;
    if (!was || !now || was.id !== now.id) return;
    var came = now.people.filter(function (n) { return was.people.indexOf(n) === -1; });
    if (!came.length || window.MMTV.mode() === 'load') return;
    // Those who came while the last were still being told are told with them.
    var told = Date.now() - cameAt < TV.TOAST_MS ? cameLately.filter(function (n) { return now.people.indexOf(n) !== -1 && came.indexOf(n) === -1; }) : [];
    came = cameLately = told.concat(came);
    cameAt = Date.now();
    var card = joinCard(came, told);
    TV.toast(card, false, 'is-over is-join');
    // One more beside those it shows: it swells once about them all, each time anew.
    var pill = told.length ? card.parentNode : null;
    if (pill) { void pill.offsetWidth; pill.className += ' is-more'; }
  }));

  window.MMTV.onPlayStart(function () { if (!opened) played = true; });

  TV.people = {
    avatarOf: avatarOf,
    cold: function () {
      opened = true;
      if (seen) decide();
      else { waiting = true; TV.screen.root('wait'); }
    },
    menu: function () {
      if (known) { openMenu(); return; }
      me(function () { openMenu(); });
    },
    gone: function () { replace(null); },
    face: face,
    // `done` is given what is known at once, where anything is, then the server's answer.
    me: function (done) { if (known) done(known); me(done); },
    viewer: viewer,
  };

  if (stored(LEFT)) { away = true; leave(); }
  // Home is asked for alongside tv.js's first poll, where that poll will most likely open it.
  else if (stored(ONE) && stored('mm-tv')) TV.api.ahead('app/home');
})();
