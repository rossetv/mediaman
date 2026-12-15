/**
 * The TV app's title screen: a film or a show, its seasons and episodes, Play, Request and Download
 * again, and its cast, a face opening the person (person.js).
 *
 * A film or a season evicted to make room keeps its screen: its picture drained of colour, and
 * Download again, which anyone may press. The screen then follows it back, read again every few
 * seconds, as Queued, Downloading N% and Ready, its colour rising as it downloads, until it plays.
 *
 * TV.screen.push('title', {ref, title}): `title` is shown while the title is asked for.
 * TV.detail holds what person.js draws with too: a page that scrolls to the focused row, rows of
 * cards that slide sideways, and pictures that load only near the focus. As on Home (rows.js), a
 * pointer moves the focus without sliding a row of cards, and pages it by the arrows at its ends.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  if (!TV.screen || !TV.focus || !TV.rows) return;

  var REST_MS = 300;          // focus rests this long on a season before its episodes are asked for
  var LIVE = 10;              // pictures loaded either side of the focus in a row
  var NEAR = 30;              // cards drawn either side of the focus in a row; the rest are hidden
  var VIEW_TOP = 150;         // under the top bar
  var VIEW_BOTTOM = 1026;     // above the overscan margin
  var EDGE = 1728;            // a row's width inside the 96 px margins
  var BIG_LINE = 120;         // taller than one line of an 84 px name (94 px), short of two (181)
  var BUSY_MS = 8000;         // a play asked for holds its buttons this long, while the player comes
  var RETRY_MS = 800;         // a Try again shows it is asking at least this long
  var AGAIN_MS = 5000;        // a title on its way back is read again this often while on screen
  // How far the colour of an evicted backdrop rises: from low in the part of the screen its shade
  // leaves showing, so the first of a download shows at once; and an episode's, its height.
  var ART_RISE = 840;
  var PIC_RISE = 236;
  var NO_VIEWER = { viewer_gone: 1, no_viewer: 1 };
  var OFFLINE = 'mediaman is not answering. Check the TV’s connection.';
  var HELD = /^(movie|show)-[0-9]+$/;   // a library title's ref

  /* ── what person.js shares ── */

  function node(tag, className, text) {
    var made = document.createElement(tag);
    if (className) made.className = className;
    if (text !== undefined && text !== null && text !== '') made.textContent = String(text);
    return made;
  }

  function move(target, how) {
    target.style.webkitTransform = how;
    target.style.transform = how;
  }

  /* Only a picture of this site: an address from elsewhere is never loaded. */
  function usable(src) {
    return typeof src === 'string' && src.charAt(0) === '/' && src.charAt(1) !== '/' ? src : null;
  }

  /* A picture in `holder`, faded in once loaded; a broken one leaves the holder's own placeholder. */
  function show(holder, src) {
    var img = document.createElement('img');
    img.setAttribute('alt', '');
    img.onload = function () { holder.classList.add('is-in'); };
    img.onerror = function () {
      if (img.parentNode) img.parentNode.removeChild(img);
      holder.classList.add('is-none');
    };
    img.src = src;
    holder.appendChild(img);
    return img;
  }

  /* `holder`'s picture drained of colour, with a copy in colour over it that rises from its foot as
     `back` goes from 0 to 1: a layer slides up while the copy in it slides down as far, so the
     picture never moves, only the edge. `rise`: how far it rises, in px. */
  function drain(holder, src, rise, back) {
    var layer = holder.mmRise, made = !layer;
    if (made) {
      layer = holder.mmRise = holder.appendChild(node('span', 'tvt-rise'));
      layer.setAttribute('aria-hidden', 'true');
      var copy = layer.mmCopy = layer.appendChild(document.createElement('img'));
      copy.setAttribute('alt', '');
      copy.src = src;
      holder.mmRiseBy = rise;
    }
    holder.classList[back >= 1 ? 'remove' : 'add']('is-gone');
    var by = (1 - Math.max(0, Math.min(1, back))) * holder.mmRiseBy;
    move(layer, 'translate3d(0,' + by + 'px,0)');
    move(layer.mmCopy, 'translate3d(0,' + -by + 'px,0)');
    // At nought nothing of it shows, not even its soft edge.
    layer.style.opacity = back > 0 ? '1' : '0';
    if (!made) return;
    // Drawn where it is at once: only what comes back after is seen to rise.
    var looks = [layer.style, layer.mmCopy.style];
    for (var i = 0; i < looks.length; i++) looks[i].webkitTransition = looks[i].transition = 'none';
    void layer.offsetWidth;
    for (var j = 0; j < looks.length; j++) looks[j].webkitTransition = looks[j].transition = '';
  }

  function button(row, label, small, go, className) {
    var made = row.appendChild(node('button', 'tvt-btn' + (className ? ' ' + className : ''), label));
    made.setAttribute('type', 'button');
    made.setAttribute('data-f', '');
    if (small) made.appendChild(node('small', '', small));
    made.mmKey = 'button ' + label;
    made.onclick = TV.safe(go);
    return made;
  }

  /* The screen's content, moved up just enough to show the focused row whole; a veil over it, under
     the top bar, hides what has moved up there. */
  function Page(el) {
    this.y = 0;
    this.node = el.appendChild(node('div', 'tvt-page'));
    el.appendChild(node('div', 'tvt-veil'));
  }
  Page.prototype.reach = function (section) {
    var y = this.y;
    if (!section) y = 0;
    else {
      var top = section.offsetTop || 0, end = top + (section.offsetHeight || 0);
      if (end + y > VIEW_BOTTOM) y = VIEW_BOTTOM - end;
      if (top + y < VIEW_TOP) y = Math.min(0, VIEW_TOP - top);
    }
    if (y === this.y) return;
    this.y = y;
    move(this.node, 'translateY(' + y + 'px)');
    this.node.className = y < 0 ? 'tvt-page is-deep' : 'tvt-page';
  };

  /* The focused card or tab at the second place of its row; under a pointer the row stays still,
     even for one cut off at an end: a row moved there would bring the next one under the pointer. */
  function slide(track, item, how) {
    if (how === 'pointer') return;
    var cards = track.children, left = item.offsetLeft || 0;
    var slot = cards.length > 1 ? (cards[1].offsetLeft || 0) - (cards[0].offsetLeft || 0) : 0;
    var last = cards[cards.length - 1];
    var most = Math.max(0, (last.offsetLeft || 0) + (last.offsetWidth || 0) - EDGE);
    var x = -Math.min(most, Math.max(0, left - slot));
    if (track.mmPager) { track.mmPager.shift(-x); return; }
    if (x === (track.mmX || 0)) return;
    track.mmX = x;
    move(track.parentNode, 'translateX(' + x + 'px)');
  }

  /* The pictures of the cards near `at`; the rest wait, so a long row costs a weak TV little. */
  function wake(track, at) {
    var cards = track.children;
    near(track, at);
    for (var i = Math.max(0, at - LIVE); i < cards.length && i <= at + LIVE; i++) {
      if (cards[i].mmSrc) {
        show(cards[i].mmPic, cards[i].mmSrc);
        if (cards[i].mmDrain !== undefined) drain(cards[i].mmPic, cards[i].mmSrc, PIC_RISE, cards[i].mmDrain);
        cards[i].mmSrc = null;
      }
    }
  }

  /* Only the cards near `at` are drawn: painting every card of a season of thousands took seconds
     a frame. Each move touches only the cards that come near or go far. The far ones but the first
     two and the last are also taken out of the layout, a margin standing in for them, so that what a
     move changes lays out a few dozen cards, not thousands; those three keep their places measured
     (slide, measure). */
  function near(track, at) {
    var cards = track.children, n = cards.length, was = track.mmNear, i;
    var lo = Math.max(0, at - NEAR), hi = Math.min(n - 1, at + NEAR);
    if (!was) {
      track.mmStep = n > 1 ? measure(track)[0] : 0;
      for (i = 0; i < n; i++) {
        far(cards[i], i < lo || i > hi, i > 1 && i < n - 1);
        cards[i].style.marginLeft = '';
      }
    } else {
      for (i = was[0]; i <= was[1] && i < n; i++) if (i < lo || i > hi) far(cards[i], true, i > 1 && i < n - 1);
      for (i = lo; i <= hi; i++) far(cards[i], false, false);
      if (cards[was[0]]) cards[was[0]].style.marginLeft = '';
    }
    if (lo > 2) cards[lo].style.marginLeft = (lo - 2) * track.mmStep + 'px';
    if (n > 1) cards[n - 1].style.marginLeft = hi < n - 2 ? (n - 2 - hi) * track.mmStep + 'px' : '';
    track.mmNear = [lo, hi];
  }
  function far(card, hidden, out) {
    card.classList[hidden ? 'add' : 'remove']('is-far');
    card.classList[hidden && out ? 'add' : 'remove']('is-out');
  }

  /* A row of cards under `heading`, on `page`: {section, track}. `fill(track)` adds the cards. */
  function strip(page, parent, heading, className) {
    var section = parent.appendChild(node('section', 'tvt-sec' + (className ? ' ' + className : '')));
    if (heading) section.appendChild(node('h2', 'tvt-h', heading));
    var holder = section.appendChild(node('div', 'tvt-strip'));
    // The cards slide on a holder of their own: WebKit styles every child of an element whose
    // transform changes afresh, thousands in a long season.
    var track = holder.appendChild(node('div', 'tvt-slide')).appendChild(node('div', 'tvt-track'));
    track.mmPager = TV.rows.pager(holder, track, function () { return measure(track); }, function (first, whole) {
      wake(track, first + Math.floor(whole / 2));
    }, track.parentNode);
    TV.focus.row(track, {
      onFocus: function (item, at, how) {
        // A page moved under a pointer would bring another row under it.
        if (how !== 'pointer') page.reach(section);
        // The cards about it drawn first: a card far along was out of the layout, with no place.
        wake(track, at);
        slide(track, item, how);
      },
    });
    return { section: section, track: track };
  }

  /* [the step from card to card, a card's width], as laid out. */
  function measure(track) {
    var cards = track.children, width = cards.length ? cards[0].offsetWidth || 0 : 0;
    return [cards.length > 1 ? (cards[1].offsetLeft || 0) - (cards[0].offsetLeft || 0) : width, width];
  }

  /* After the cards are in: pictures near `at` load, and coming into the row lands on it, at once. */
  function ready(track, at) {
    var slider = track.parentNode, look = slider.style;
    look.webkitTransition = look.transition = 'none';
    track.mmPager.shift(0);
    move(slider, 'translateX(0px)');
    if (at > 0 && track.children[at]) {
      track.mmLast = at;
      slide(track, track.children[at], 'key');
    } else {
      track.mmLast = -1;
    }
    void slider.offsetWidth;
    look.webkitTransition = look.transition = '';
    track.mmNear = null;
    wake(track, at);
  }

  /* A card: a picture of `shape` ('poster', 'wide' or 'face'), loaded when near the focus. Where
     there is no picture, `alt` stands in its place, and the line under it saying the same goes. */
  function card(track, shape, src, alt, cap, sub, go) {
    var made = track.appendChild(node('button', 'tvt-card is-' + shape));
    made.setAttribute('type', 'button');
    made.setAttribute('data-f', '');
    var pic = made.appendChild(node('span', 'tvt-pic'));
    pic.appendChild(node('span', 'tvt-ph', alt));
    made.mmPic = pic;
    made.mmSrc = usable(src);
    if (!made.mmSrc) pic.classList.add('is-none');
    var said = made.appendChild(node('span', 'tvt-cap', cap));
    var more = sub ? made.appendChild(node('span', 'tvt-sub', sub)) : null;
    var same = alt === cap ? said : alt === sub ? more : null;
    if (same) same.classList.add('is-same');
    made.onclick = TV.safe(go);
    return made;
  }

  /* A title's card, opening it. */
  function titleCard(track, item, sub) {
    var ref = item.library_ref || item.ref;
    var made = card(track, 'poster', item.poster || item.poster_url, item.title, item.title, sub, function () {
      if (ref) TV.screen.push('title', { ref: ref, title: item.title, kind: item.kind });
    });
    TV.rows.standIn(made.mmPic, item.title, item.kind === 'show' || item.kind === 'tv');
    return made;
  }

  /* Whether the app's focus is lost to the top bar, or nowhere: a screen whose content came late
     then takes it. */
  function unplaced() {
    var at = TV.focus.current(), bar = document.getElementById('tva-bar');
    return !at || Boolean(bar && bar.contains(at));
  }

  /* Why a read failed, for the person. */
  function trouble(status, words) {
    if (status === 0) return OFFLINE;
    if (status === 404) return words.gone;
    if (status === 429) return 'Too many lookups just now. Try again in a minute.';
    if (status >= 500) return words.down || 'The film database is not answering. Try again soon.';
    return words.other;
  }

  /* Why something could not be read, and its Try again button. */
  function retryIn(parent, words, again) {
    var box = parent.appendChild(node('div', 'tvt-fail'));
    box.appendChild(node('p', '', words));
    return button(TV.focus.row(box.appendChild(node('div', 'tvt-btns'))), 'Try again', '', again, 'is-pri');
  }

  /* What stands where a screen could not be read: why, and Try again. */
  function failed(parent, words, again) {
    var retry = retryIn(parent, words, again);
    if (unplaced()) TV.focus.to(retry);
  }

  function minutes(n) {
    n = Math.round(n);
    return n >= 60 ? Math.floor(n / 60) + ' h' + (n % 60 ? ' ' + n % 60 + ' min' : '') : n + ' min';
  }

  function plural(n, one, many) { return n + ' ' + (n === 1 ? one : many); }

  TV.detail = {
    node: node, Page: Page, strip: strip, ready: ready, titleCard: titleCard,
    show: show, usable: usable, unplaced: unplaced, trouble: trouble, failed: failed,
    plural: plural,
  };

  /* ── the title ── */

  var titles = [];   // the title screens open, the top one last

  function draw(el, args) {
    // `pressed`: Download again pressed for the film; `picked`, for these seasons; each counts as
    // queued until the server says more. `returned`: the seasons seen to come back, said ready.
    var s = { el: el, args: args || {}, gone: false, data: null, seasons: {}, pressed: false, picked: {}, returned: {} };
    el.mmTitle = s;
    titles.push(s);
    open(s);
  }

  function leave(el) {
    var s = el.mmTitle;
    s.gone = true;
    clearTimeout(s.rest);
    clearTimeout(s.tick);
    for (var i = titles.length - 1; i >= 0; i--) if (titles[i] === s) titles.splice(i, 1);
  }

  function nameOf(head, name) {
    // Past about 24 letters a name wraps at 84 px, and two lines of it with a note push the cast row low.
    var big = name.length <= 24, named = head.appendChild(node('h1', big ? 'tvt-name' : 'tvt-name is-long', name));
    // Wide letters wrap sooner; read before the first paint, so the name never shows at the big size.
    if (big && (named.offsetHeight || 0) > BIG_LINE) named.className = 'tvt-name is-long';
    return named;
  }

  function kickOf(kind) { return kind === 'show' ? 'Show' : 'Film'; }

  function open(s) {
    s.bare = false;
    s.el.textContent = '';
    s.el.appendChild(node('div', 'tvt-art'));
    s.page = new Page(s.el);
    var head = s.page.node.appendChild(node('div', 'tvt-head is-wait'));
    // The kicker's line is held so the name does not move down when it arrives; a non-breaking space where the kind is not known yet.
    head.appendChild(node('div', 'tvt-kick', s.args.kind ? kickOf(s.args.kind) : '\u00a0'));
    nameOf(head, s.args.title || '');
    head.appendChild(node('div', 'tvt-bone'));
    head.appendChild(node('div', 'tvt-bone is-short'));
    load(s, false);
  }

  /* Plex asked again; its button is busy until the answer is shown. */
  function retry(s, btn) {
    if (s.hold) return;
    s.hold = Date.now() + RETRY_MS;
    btn.textContent = 'Trying…';
    btn.className += ' is-busy';
    s.note.textContent = 'Asking Plex again…';
    load(s, false);
  }

  /* `listed` is what the title's own ref answered, where `ref` is the library's title it is in. */
  function load(s, quiet, ref, listed) {
    ref = ref || s.args.ref || '';
    TV.api.get('app/title/' + encodeURIComponent(ref), function (status, got) {
      var wait = (s.hold || 0) - Date.now();
      if (wait > 0) setTimeout(TV.safe(function () { loaded(s, quiet, ref, listed, status, got); }), wait);
      else loaded(s, quiet, ref, listed, status, got);
    });
  }

  function loaded(s, quiet, ref, listed, status, got) {
    if (s.gone) return;
    var ok = status === 200 && got.ok !== false;
    var held = ok && typeof got.library_ref === 'string' ? got.library_ref : '';
    // Found in the library since it was listed: it opens as the library's title, which plays.
    if (held !== ref && held !== got.ref && HELD.test(held) && !HELD.test(ref)) {
      load(s, quiet, held, got);
      return;
    }
    s.hold = 0;
    // An evicted film's old library address answers only where it is now.
    if (ok && held && held !== ref && !got.kind && !got.title) {
      load(s, quiet, held, listed);
      return;
    }
    if (ok) {
      s.args.ref = HELD.test(held) && held === got.ref ? held : ref;
      // Read again as it comes back, it changes in place where nothing but its way back moved.
      var shape = quiet && s.data ? shapeOf(s, got) : '';
      if (shape && shape === shapeOf(s, s.data)) follow(s, got);
      else fill(s, got);
      return;
    }
    // The library's title failing, the title opens as it was listed.
    if (listed) { fill(s, listed); return; }
    // Read again while it comes back, a failure leaves the screen as it is, to be read again later.
    if (quiet) { soon(s); return; }
    s.page.node.textContent = '';
    var head = s.page.node.appendChild(node('div', 'tvt-head is-set'));
    head.appendChild(node('div', 'tvt-kick', s.args.kind ? kickOf(s.args.kind) : '\u00a0'));
    if (s.args.title) nameOf(head, s.args.title);
    var why = got && got.error === 'tmdb_not_configured' ? 'This title cannot be looked up: the film database is not set up.'
      : trouble(status, { gone: 'This title is not here any more.', other: 'This title couldn’t be opened.',
        down: got && got.error === 'tmdb_request_failed' ? '' : 'mediaman or Plex is not answering. Try again soon.' });
    failed(head, why, function () { open(s); });
  }

  /* The episode a show's main button plays, or the film; null when nothing can play. */
  function playOf(d) {
    var p = d.play;
    if (!p) return null;
    var href = String(p.href || '');
    var found = /\/watch\/play\/([A-Za-z0-9]+)/.exec(href);
    var key = p.rating_key || (found && found[1]) || (d.kind === 'movie' && /^movie-/.test(d.library_ref || '') ? d.library_ref.slice(6) : null);
    if (!key) return null;
    var resume = /[?&]resume=1/.test(href) || /^Resume/.test(p.label || '');
    return {
      key: String(key), resume: resume, label: p.label || (resume ? 'Resume' : 'Play'), at: typeof p.kept_place === 'number' ? p.kept_place : null,
      left: p.minutes_left ? '· ' + minutes(p.minutes_left) + ' left' : '',
    };
  }

  function fill(s, d) {
    var refresh = Boolean(s.data) && !unplaced() && s.el.contains(TV.focus.current());
    // Drawn again, the focus goes back to what it was on, found by what it is: a button may have come before it.
    var key = refresh ? TV.focus.current().mmKey : null, place = refresh ? TV.focus.place() : -1;
    // A film that was evicted and is back in the library: it says so until its screen is left.
    var arrived = Boolean(s.data && filmBack(s, s.data) && !filmBack(s, d) && d.kind === 'movie');
    if (arrived) s.back = true;
    // Seasons that come back are no longer listed as evicted: they are said ready until the screen is left.
    var came = s.data ? cameBack(s, s.data, d) : [];
    for (var c = 0; c < came.length; c++) {
      s.returned[came[c]] = true;
      s.picked[came[c]] = false;
    }
    // The first season back is the one shown.
    if (came.length) s.season = came[0];
    // Where they left a film that is away is remembered, for the library may not give it back at once.
    if (keptPlace(d)) s.kept = d.evicted.kept_place;
    else if (typeof d.kept_place === 'number' && d.kept_place > 0) s.kept = d.kept_place;
    // Once the library answers again with no place, it is that answer that stands: the film may have been finished elsewhere.
    else if (d.kind === 'movie' && d.in_library && !arrived) s.kept = null;
    var was = s.art;
    s.data = d;
    s.seasons = {};
    s.ahead = {};
    s.waiting = null;
    s.go = playOf(d);
    if (s.kept && s.go && !s.go.resume && d.kind === 'movie' && d.in_library) {
      s.go.resume = true;
      s.go.label = 'Resume';
      s.go.at = s.kept;
      if (d.runtime_min) s.go.left = '· ' + minutes(Math.max(1, Math.round(d.runtime_min - s.kept / 60))) + ' left';
    }
    s.next = d.kind === 'show' && s.go ? s.go.key : null;
    s.el.textContent = '';

    var backdrop = usable(d.backdrop_url) || usable(d.poster_url);
    // The same picture drawn again is the one shown, still: a new one would fade in from black.
    var art = s.art = was && backdrop && was.mmSrc === backdrop ? s.el.appendChild(was) : s.el.appendChild(node('div', 'tvt-art'));
    if (art !== was) {
      art.mmSrc = backdrop;
      TV.rows.standIn(art, d.title || s.args.title, d.kind === 'show');
      if (backdrop) show(art, backdrop);
      else art.classList.add('is-none');
    }
    s.page = new Page(s.el);

    var head = s.page.node.appendChild(node('div', 'tvt-head is-set'));
    var kick = kickOf(d.kind);
    s.kick = head.appendChild(node('div', 'tvt-kick', d.in_library ? kick : kick + ' · Not in your library'));
    var name = String(d.title || s.args.title || '');
    // Shown by the CSS once the art is missing or broken, as Home's hero shows one.
    TV.rows.standIn(head.appendChild(node('span', 'tvt-blank is-none')), name, d.kind === 'show');
    nameOf(head, name);
    head.appendChild(facts(d));
    if (d.overview) head.appendChild(node('p', 'tvt-ov', d.overview));
    s.note = head.appendChild(node('p', 'tvt-note'));
    s.note.setAttribute('role', 'status');
    s.btns = TV.focus.row(head.appendChild(node('div', 'tvt-btns')), { onFocus: function (item, at, how) { if (how !== 'pointer') s.page.reach(null); } });

    var low = s.page.node.appendChild(node('div', 'tvt-low'));
    var shown = [];
    for (var i = 0; i < (d.seasons || []).length; i++) if (d.seasons[i].key) shown.push(d.seasons[i]);
    if (d.kind === 'show' && shown.length) seasons(s, low, withGone(s, d, shown), d);
    cast(s, low, d.cast || []);
    // The head rises only where it moves, between the top and the foot; drawn again in place it stays still.
    var bare = !low.firstChild;
    s.page.node.className += (bare ? ' is-bare' : '') + (bare !== s.bare ? ' is-rise' : '');
    s.bare = bare;
    actions(s);
    paint(s);
    soon(s);

    // Back in the library, the focus leaves the cast it waited on for the film's own buttons, or
    // goes to the tab of the season back.
    var same = came.length && refresh ? tabOf(s, came[0]) || s.btns.querySelector('[data-f]')
      : arrived && refresh ? s.btns.querySelector('[data-f]') : key ? (key === 'again' && castLanding(s)) || keyed(s.el, key) : null;
    if (same) TV.focus.to(same);
    else if (refresh && place >= 0) TV.focus.settle(place);
    else if (unplaced() && titles[titles.length - 1] === s && TV.screen.top() === 'title') {
      var first = castLanding(s) || s.el.querySelector('[data-f]');
      if (first) TV.focus.to(first);
    }
    TV.screen.ready(s.el);
  }

  function keyed(el, key) {
    var items = el.querySelectorAll('[data-f]');
    for (var i = 0; i < items.length; i++) if (items[i].mmKey === key) return items[i];
    return null;
  }

  function facts(d) {
    var line = node('div', 'tvt-meta');
    var add = function (text, className) { if (text) line.appendChild(node('span', className || '', text)); };
    add(d.year ? d.year + (d.year_end ? '–' + d.year_end : '') : '');
    add(d.kind === 'show' ? (d.season_count ? plural(d.season_count, 'season', 'seasons') : '') : d.runtime_min ? minutes(d.runtime_min) : '');
    add((d.genres || []).slice(0, 2).join(' · '));
    add(d.certificate, 'tvt-cert');
    var r = d.ratings || {};
    add(r.imdb ? 'IMDb ' + r.imdb : r.tmdb ? '★ ' + r.tmdb : '');
    return line;
  }

  /* ── the buttons: play, request, download again ── */

  /* The title's buttons, drawn again, the focus kept at its place in the row. */
  function actions(s) {
    var d = s.data, row = s.btns;
    var was = indexIn(row, TV.focus.current());
    row.textContent = '';
    if (s.go) {
      var go = s.go;
      button(row, go.label, go.left, function () { play(s, go.key, go.at); }, 'is-pri');
      if (go.resume) button(row, 'Start over', '', function () { play(s, go.key, 0); });
    } else if (d.in_library && d.plex_error === 'unreachable') {
      // Only Plex not answering can change by asking again.
      button(row, 'Try again', '', function () { retry(s, this); }, 'is-pri');
    }
    var film = filmBack(s, d), gone = seasonsBack(s, d), going = film || showGoing(gone);
    if (film && film.step === 'evicted') {
      button(row, 'Download again', '', function () { againFilm(s); }, 'is-pri tvt-main').mmKey = 'again';
    } else if (going) {
      stateIn(row, going, function () { onItsWaySaid(s); });
    } else if (againNumbers(s, d).length) {
      button(row, 'Download again', '', function () { pickSeasons(s, true); }, s.go ? 'tvt-main' : 'is-pri tvt-main').mmKey = 'again';
    }
    var picks = pickable(s);
    var flight = !film && !d.in_library && d.download && d.download.state;
    // A show whose seasons are all on their way has nothing to press: its state stands in the row,
    // so that the focus starts on the buttons and not on a face of the cast.
    var coming = !s.go && !flight && !going && !picks.length ? seasonsComing(d, gone) : '';
    if (s.asked || flight || coming) {
      // It takes the focus, so that a button it stands for leaves the focus on the row.
      row.appendChild(node('span', 'tvt-state', s.asked || (flight ? stateOf(d.download) : coming))).setAttribute('data-f', '');
    } else if (picks.length) {
      button(row, d.in_library ? 'Download seasons' : 'Request', '', function () { pickSeasons(s, false); }, s.go || going ? '' : 'is-pri');
    } else if (!film && !d.in_library && d.download && d.kind === 'movie') {
      button(row, 'Request', '', function () { askFilm(s); }, 'is-pri');
    }
    s.quiet = Boolean(s.asked || flight || coming);
    if (was >= 0) {
      var items = row.querySelectorAll('[data-f]');
      var then = castLanding(s) || (items.length ? items[Math.min(was, items.length - 1)] : s.el.querySelector('[data-f]'));
      if (then) TV.focus.to(then);
    }
  }

  /* A film on its way back has nothing to press but its state, so the focus waits on the first
     face of its cast; null where it has no cast, and the state keeps the focus. */
  function castLanding(s) {
    var film = filmBack(s, s.data);
    return film && film.step !== 'evicted' ? s.el.querySelector('.is-cast [data-f]') : null;
  }

  function indexIn(row, item) {
    var items = row.querySelectorAll('[data-f]');
    for (var i = 0; i < items.length; i++) if (items[i] === item) return i;
    return -1;
  }

  var STATES = {
    downloading: 'Downloading', queued: 'Queued', searching: 'Looking for a copy', stuck: 'Looking for a copy',
    needs_attention: 'Needs attention', in_library: 'Arriving soon', partial: 'Partly downloaded',
    finding_copy: 'Finding another copy', asked: 'Asked for', importing: 'Importing', wanted: 'Wanted',
  };
  var COMING = { downloading: 1, queued: 1, needs_attention: 1, finding_copy: 1, stuck: 1, asked: 1, searching: 1, importing: 1, wanted: 1 };
  function stateOf(dl) {
    var said = STATES[dl.state] || 'On its way';
    if (dl.state !== 'downloading' || typeof dl.pct !== 'number') return said;
    // All of it is in and still in the queue: the import is all that is left.
    return dl.pct >= 100 ? 'Importing' : said + ' · ' + Math.min(99, Math.round(dl.pct)) + '%';
  }

  /* What the first of a show's seasons on its way is doing, or '' where none is; a season coming
     back from an eviction says so as such. */
  function seasonsComing(d, gone) {
    var all = d.kind === 'show' ? (d.seasons || []).concat(d.more_seasons || []) : [];
    for (var i = 0; i < all.length; i++) if (COMING[all[i].status] && !gone[all[i].number]) return STATES[all[i].status];
    return '';
  }

  function seasonName(season) { return season.name || (season.number ? 'Season ' + season.number : 'Specials'); }

  /* The first season on its way that has no tab to say so, as 'Season 3 · Downloading'; or ''. */
  function untabbedComing(d, gone) {
    var listed = d.seasons || [], keyed = 0;
    for (var k = 0; k < listed.length; k++) if (listed[k].key) keyed++;
    var all = d.kind === 'show' ? listed.concat(d.more_seasons || []) : [];
    for (var i = 0; i < all.length; i++) {
      // A show of one season has no tabs, only its heading.
      var tabbed = keyed > 1 && i < listed.length && all[i].key;
      if (COMING[all[i].status] && !tabbed && !gone[all[i].number]) return seasonName(all[i]) + ' · ' + STATES[all[i].status];
    }
    return '';
  }

  /* Why a library title has no Play, by what Plex answered, as the web's title page says it. */
  var PLEX_SAYS = {
    unreachable: 'Plex is not answering, so this can’t play now.',
    not_set_up: 'Plex isn’t set up yet, so this can’t be played.',
    gone: 'This is not in the library any more.',
  };

  function noteOf(s) {
    var d = s.data;
    return !s.go && d.in_library && d.plex_error ? PLEX_SAYS[d.plex_error] || PLEX_SAYS.unreachable : '';
  }

  /* ── what was evicted, and its way back ── */

  // arriving: Radarr or Sonarr has the file and Plex is yet to list it.
  var BACK_SAYS = { evicted: 'Evicted', queued: 'Queued', downloading: 'Downloading', arriving: 'Almost ready', ready: '' };

  /* How much of it is back, from 0 to 1. */
  function gotOf(back) {
    if (back.step === 'ready') return 1;
    return back.step === 'downloading' ? pctOf(back) / 100 : back.step === 'arriving' ? 0.99 : 0;
  }

  function pctOf(back) {
    return Math.max(1, Math.min(99, Math.round(typeof back.pct === 'number' ? back.pct : 1)));
  }

  /* An evicted film's way back as the screen shows it, {step, pct}; null for a film not evicted.
     A press counts as queued until the server says more. */
  function filmBack(s, d) {
    var e = d.kind === 'movie' ? d.evicted : null;
    if (!e || typeof e !== 'object') return null;
    var step = BACK_SAYS[e.step] === undefined ? 'evicted' : e.step;
    return { step: step === 'evicted' && s.pressed ? 'queued' : step, pct: e.pct };
  }

  /* A show's evicted seasons by number, each {step, pct}, as filmBack. */
  function seasonsBack(s, d) {
    var out = {}, list = d.kind === 'show' ? d.evicted_seasons || [] : [];
    for (var i = 0; i < list.length; i++) {
      var e = list[i];
      if (!e || typeof e.season !== 'number') continue;
      var step = BACK_SAYS[e.step] === undefined ? 'evicted' : e.step;
      out[e.season] = { step: step === 'evicted' && s.picked[e.season] ? 'queued' : step, pct: e.pct };
    }
    if (d.kind !== 'show') return out;
    for (var n in s.returned) if (s.returned.hasOwnProperty(n) && !out[n]) out[n] = { step: 'ready', pct: null };
    return out;
  }

  /* The seasons on their way back in `was` that `now` lists as evicted no more: the library holds
     them again. */
  function cameBack(s, was, now) {
    var going = numbersAt(seasonsBack(s, was), ['queued', 'downloading', 'arriving']), listed = {}, out = [];
    var list = now.kind === 'show' ? now.evicted_seasons || [] : [];
    for (var i = 0; i < list.length; i++) if (list[i]) listed[list[i].season] = true;
    for (var j = 0; j < going.length; j++) if (!listed[going[j]]) out.push(going[j]);
    return out;
  }

  /* The numbers of the seasons of `gone` at one of `steps`, in order. */
  function numbersAt(gone, steps) {
    var out = [];
    for (var n in gone) if (gone.hasOwnProperty(n) && steps.indexOf(gone[n].step) >= 0) out.push(Number(n));
    return out.sort(function (a, b) { return a - b; });
  }

  /* Where the seasons on their way back are, together: downloading, at the most of any, or queued. */
  function showGoing(gone) {
    var down = numbersAt(gone, ['downloading']), most = 0;
    for (var i = 0; i < down.length; i++) most = Math.max(most, pctOf(gone[down[i]]));
    if (down.length) return { step: 'downloading', pct: most };
    if (numbersAt(gone, ['queued']).length) return { step: 'queued', pct: null };
    return numbersAt(gone, ['arriving']).length ? { step: 'arriving', pct: null } : null;
  }

  /* 'Season 3', 'Seasons 2 and 3', 'Seasons 1, 2 and 3'. */
  function who(numbers) {
    if (numbers.length === 1) return 'Season ' + numbers[0];
    return 'Seasons ' + numbers.slice(0, -1).join(', ') + ' and ' + numbers[numbers.length - 1];
  }

  function isAre(numbers) { return numbers.length === 1 ? ' is' : ' are'; }

  /* The kicker and the line under the title while something was evicted or has just come back:
     {kick, note, tone}; null where nothing was. */
  function backWords(s) {
    var d = s.data, film = filmBack(s, d);
    if (film && film.step === 'arriving') return { kick: 'Film · Evicted', note: 'Almost ready. It plays here in a moment.', tone: 'is-dl' };
    if (film && film.step === 'evicted') return { kick: 'Film · Evicted', note: 'Evicted to make room. One press downloads it again.', tone: '' };
    if (film) return { kick: 'Film · Evicted', note: (keptPlace(d) ? 'Your place is kept. ' : '') + 'It also shows in Downloads on Home.', tone: 'is-dl' };
    if (s.back && d.kind === 'movie') return { kick: 'Film', note: placeOf(s), tone: 'is-ok' };
    var gone = seasonsBack(s, d), out = numbersAt(gone, ['evicted']), going = numbersAt(gone, ['queued', 'downloading', 'arriving']);
    var ready = numbersAt(gone, ['ready']), left = out.length + going.length;
    if (!left && !ready.length) return null;
    // The kicker keeps what is evicted until it is ready: the button carries the step.
    var kick = left ? 'Show · ' + (d.download_again ? 'Evicted' : plural(left, 'season', 'seasons') + ' evicted') : 'Show';
    if (going.length) return { kick: kick, note: who(going) + (going.length === 1 ? ' also shows' : ' also show') + ' in Downloads on Home.', tone: 'is-dl' };
    if (ready.length) return { kick: kick, note: who(ready) + isAre(ready) + ' ready.' + (out.length ? ' ' + who(out) + isAre(out) + ' still evicted.' : ''), tone: 'is-ok' };
    return { kick: kick, note: who(out) + (out.length === 1 ? ' was evicted to make room. One press downloads it again.'
      : ' were evicted to make room. One press downloads them again.'), tone: '' };
  }

  function keptPlace(d) { return d.evicted && typeof d.evicted.kept_place === 'number' && d.evicted.kept_place > 0; }

  /* Where a film that came back was left, as its Resume says it. */
  function placeOf(s) {
    var p = s.data.play || {}, whole = s.data.runtime_min;
    if (!s.go || !s.go.resume) return 'Ready to watch.';
    var n = s.go.at ? Math.max(1, Math.round(s.go.at / 60)) : whole && p.minutes_left ? Math.max(1, Math.round(whole - p.minutes_left)) : 0;
    if (!n) return 'Ready to watch.';
    return 'Ready. You were ' + (n < 60 ? plural(n, 'minute', 'minutes') : minutes(n)) + ' in.';
  }

  /* Words that change in place: the new ones rise in, unless they are the first drawn. */
  function say(el, text, className) {
    if (el.textContent === text && el.className.replace(' is-new', '') === className) return;
    var moved = el.mmSaid !== undefined && el.mmSaid !== text && text !== '';
    el.mmSaid = text;
    el.textContent = text;
    el.className = className;
    if (!moved) return;
    // Read between the two, so the rise starts again for each change.
    void el.offsetWidth;
    el.className = className + ' is-new';
  }

  /* The way back drawn on what is on screen: the kicker, the line, and the pictures' colour. */
  function paint(s) {
    var d = s.data, film = filmBack(s, d), words = backWords(s), plex = noteOf(s);
    var kick = kickOf(d.kind);
    say(s.kick, words ? words.kick : d.in_library ? kick : kick + ' · Not in your library', 'tvt-kick');
    var line = plex || (words ? words.note : s.quiet ? '' : untabbedComing(d, seasonsBack(s, d)));
    say(s.note, line, 'tvt-note' + (!plex && words && words.tone ? ' ' + words.tone : ''));
    var art = s.art;
    if (art && art.mmSrc && ((film && film.step !== 'ready') || art.mmRise)) drain(art, art.mmSrc, ART_RISE, film ? gotOf(film) : 1);
    pictures(s);
  }

  /* The episodes of the season on screen, drained while it is evicted, their colour rising as it
     comes back; or the words standing where a season with no episodes left would have them. */
  function pictures(s) {
    if (!s.eps || s.data.kind !== 'show') return;
    var gone = seasonsBack(s, s.data)[s.season], cards = s.eps.track.children;
    for (var i = 0; i < cards.length; i++) {
      var c = cards[i];
      if (c.mmGone) c.textContent = goneWords(s, s.season);
      if (c.mmDrain === undefined) continue;
      c.mmDrain = gone ? gotOf(gone) : 1;
      if (c.mmPic.mmRise) drain(c.mmPic, null, PIC_RISE, c.mmDrain);
    }
  }

  /* What stands in a season's row where it was evicted and Plex has none of its episodes. */
  function goneWords(s, number) {
    var gone = seasonsBack(s, s.data)[number], step = gone ? gone.step : 'ready';
    if (step === 'evicted') return 'Evicted to make room. Download again brings it back.';
    if (step === 'ready') return 'Ready. Its episodes show here once Plex has them.';
    return 'On its way back. Its episodes show here once it is ready.';
  }

  /* Where a title on its way back is, as a state in place of its button, with a fill that grows
     as it downloads. */
  function stateIn(row, back, go) {
    var made = row.appendChild(node('span', 'tvt-state tvt-main'));
    made.setAttribute('data-f', '');
    // As the button it stands for: drawn again, the focus finds it.
    made.mmKey = 'again';
    made.mmFill = made.appendChild(node('i', 'tvt-fill'));
    made.mmSay = made.appendChild(node('span', 'tvt-say'));
    made.onclick = TV.safe(go);
    setState(made, back);
    return made;
  }

  function setState(el, back) {
    var words = back.step === 'downloading' ? 'Downloading ' + pctOf(back) + '%' : back.step === 'arriving' ? 'Almost ready' : back.step === 'ready' ? 'Ready' : 'Queued';
    var said = el.mmSay;
    // The words rise in as the step changes, not as the count goes up.
    if (said.mmStep !== undefined && said.mmStep !== back.step) {
      said.className = 'tvt-say';
      void said.offsetWidth;
      said.className = 'tvt-say is-new';
    }
    said.mmStep = back.step;
    if (said.textContent !== words) said.textContent = words;
    move(el.mmFill, 'scaleX(' + gotOf(back) + ')');
  }

  /* OK on the state: where else to follow it. */
  function onItsWaySaid(s) {
    var d = s.data, title = d.title || s.args.title;
    if (d.kind === 'movie') { TV.toast(title + ' is downloading again. You can watch it here as soon as it’s ready.'); return; }
    var going = numbersAt(seasonsBack(s, d), ['queued', 'downloading', 'arriving']);
    if (!going.length) return;
    var one = going.length === 1;
    TV.toast(title + ' · ' + who(going) + (one ? ' is' : ' are') + ' downloading again. You can watch ' + (one ? 'it' : 'them')
      + ' here as soon as ' + (one ? 'it’s' : 'they’re') + ' ready.');
  }

  /* Whether anything is on its way back, so that the screen reads it again soon. */
  function onItsWay(s) {
    var film = filmBack(s, s.data);
    if (film) return film.step !== 'evicted';
    // Saved as in the library before the index lists it: no Play yet, so it is read again until it has one.
    var dl = s.data.download;
    if (dl && dl.state === 'in_library' && !s.data.library_ref) return true;
    var gone = seasonsBack(s, s.data);
    return numbersAt(gone, ['queued', 'downloading', 'arriving']).length > 0;
  }

  function soon(s) {
    clearTimeout(s.tick);
    if (s.gone || !onItsWay(s)) return;
    s.tick = setTimeout(TV.safe(function () {
      if (s.gone) return;
      // Under another screen it waits until it is on top again.
      if (titles[titles.length - 1] !== s || TV.screen.top() !== 'title') { soon(s); return; }
      load(s, true);
    }), AGAIN_MS);
  }

  /* What the screen holds besides the way back: while it is the same, an answer read again
     changes only that, in place; '' where nothing was evicted. */
  function shapeOf(s, d) {
    var film = filmBack(s, d), gone = seasonsBack(s, d), numbers = numbersAt(gone, ['evicted', 'queued', 'downloading', 'arriving', 'ready']);
    if (!film && !numbers.length) return '';
    var go = playOf(d), keys = [];
    for (var i = 0; i < (d.seasons || []).length; i++) if (d.seasons[i].key) keys.push(d.seasons[i].key);
    var main = film ? (film.step === 'evicted' ? 'again' : 'state') : showGoing(gone) ? 'state' : againNumbers(s, d).length ? 'again' : '';
    return JSON.stringify([d.kind, d.ref, d.library_ref, Boolean(d.in_library), go && go.key, go && go.label, main, keys, numbers]);
  }

  /* An answer read again where only the way back moved. */
  function follow(s, d) {
    s.data = d;
    var main = s.btns.querySelector('.tvt-main');
    var going = filmBack(s, d) || showGoing(seasonsBack(s, d));
    if (main && going && main.tagName !== 'BUTTON') setState(main, going);
    var tabs = s.tabs ? s.tabs.children : [];
    for (var i = 0; i < tabs.length; i++) {
      var label = tabLabel(s, tabs[i].mmSeason);
      if (tabs[i].textContent !== label) tabs[i].textContent = label;
    }
    paint(s);
    soon(s);
  }

  /* Download again, pressed for a film: Queued at once, then followed. */
  function againFilm(s) {
    var d = s.data, e = d.evicted || {}, body = e.request && e.request.body;
    if (!body || !body.tmdb_id || s.asking) return;
    s.asking = true;
    s.pressed = true;
    actions(s);
    paint(s);
    var title = d.title;
    TV.api.post('app/redownload', { title: String(body.title || title || '').slice(0, 256), tmdb_id: body.tmdb_id }, function (status, got) {
      s.asking = false;
      if (status === 200 && got.ok !== false) {
        if (!s.gone) soon(s);
        return;
      }
      s.pressed = false;
      if (!(status === 409 && NO_VIEWER[got.error])) {
        var told = typeof got.message === 'string' && got.message.length < 200 ? got.message : '';
        TV.toast(status === 0 ? OFFLINE : told || (status === 429 ? 'Too many tries. Wait a moment.' : 'Couldn’t download it again. Try again.'));
      }
      if (!s.gone) { actions(s); paint(s); }
    });
  }

  /* ── play ── */

  var PLAY_TROUBLE = {
    too_many_streams: 'You are watching on as many screens as you may. Stop one, then play this.',
    track_unavailable: 'The audio or subtitles chosen for this are not in it any more. Choose others in Audio & subtitles.',
    superseded: 'Something else was started here at the same moment.',
    tv_off: 'The TV did not answer in time. Try again.',
    rate_limited: 'Too many tries. Wait a moment, then play.',
    not_found: 'This is not in the library any more.',
  };

  var starts = 0;
  if (window.MMTV && window.MMTV.onPlayStart) window.MMTV.onPlayStart(function () { starts += 1; });

  function play(s, key, from, sure) {
    if (s.playing) return;
    s.playing = true;
    // Read before asking: a poll can bring the play in before the answer does.
    var was = starts;
    TV.api.post('play', { rating_key: key, position_s: from, confirm: Boolean(sure) }, function (status, got) {
      if (status === 200) {
        s.back = false;
        s.kept = null;
        s.returned = {};
        setTimeout(TV.safe(function () {
          s.playing = false;
          if (starts === was && !s.gone && window.MMTV.mode() === 'idle') TV.toast(PLAY_TROUBLE.tv_off);
        }), BUSY_MS);
        return;
      }
      s.playing = false;
      if (status === 409 && NO_VIEWER[got.error]) return;
      if (status === 409 && got.error === 'in_use') {
        TV.stopFirst(got, function () { play(s, key, from, true); });
        return;
      }
      TV.toast(PLAY_TROUBLE[got.error] || (status === 0 ? OFFLINE : status >= 500 ? 'Plex is not answering. Try again in a moment.' : 'Couldn’t start it. Try again.'));
    });
  }

  /* ── seasons and episodes ── */

  /* The seasons Plex has, and those evicted that it has no more, in order: each has its tab. */
  function withGone(s, d, shown) {
    var gone = numbersAt(seasonsBack(s, d), ['evicted', 'queued', 'downloading', 'arriving', 'ready']), all = shown.slice(), held = {};
    for (var i = 0; i < shown.length; i++) held[shown[i].number] = true;
    var listed = (d.seasons || []).concat(d.more_seasons || []);
    for (var j = 0; j < gone.length; j++) {
      if (held[gone[j]]) continue;
      var found = { number: gone[j], name: 'Season ' + gone[j] };
      for (var k = 0; k < listed.length; k++) if (listed[k].number === gone[j]) found = listed[k];
      all.push({ number: found.number, name: found.name, episode_count: found.episode_count, key: null, in_library: false, status: null });
    }
    return all.sort(function (a, b) { return a.number - b.number; });
  }

  /* A season's tab: its name, and where it is, as it comes back or as it is on its way. */
  function tabLabel(s, season) {
    var gone = seasonsBack(s, s.data)[season.number];
    var says = gone ? BACK_SAYS[gone.step] : COMING[season.status] ? STATES[season.status] : '';
    return seasonName(season) + (says ? ' · ' + says : '');
  }

  /* A show's seasons as tabs over its episodes; one season alone needs no tab, only its heading. */
  function seasons(s, low, shown, d) {
    // Drawn again as it comes back, the season that was on screen stays on it.
    var was = s.season;
    s.tabs = null;
    s.season = null;
    var picked = shown[0], at = 0;
    for (var i = 0; i < shown.length; i++) if (shown[i].selected) { picked = shown[i]; at = i; }
    s.seasons[picked.number] = d.episodes || [];
    for (var j = 0; j < shown.length; j++) if (shown[j].number === was) { picked = shown[j]; at = j; }
    if (shown.length > 1) tabsOf(s, low, shown, at);
    s.eps = strip(s.page, low, '', 'is-eps');
    choose(s, picked);
  }

  function tabsOf(s, low, shown, at) {
    var holder = low.appendChild(node('section', 'tvt-sec is-tabs')).appendChild(node('div', 'tvt-strip'));
    var tabs = TV.focus.row(holder.appendChild(node('div', 'tvt-slide')).appendChild(node('div', 'tvt-track tvt-tabs')), {
      onFocus: function (item, at, how) {
        if (how !== 'pointer') s.page.reach(s.eps.section);
        slide(tabs, item, how);
        clearTimeout(s.rest);
        // A pointer paging the tabs, or resting on one, picks no season: a click or OK does.
        if (how === 'pointer') return;
        s.rest = setTimeout(TV.safe(function () {
          choose(s, shown[at]);
          askAhead(s, shown[at - 1]);
          askAhead(s, shown[at + 1]);
        }), REST_MS);
      },
    });
    s.tabs = tabs;
    for (var i = 0; i < shown.length; i++) {
      var tab = button(tabs, tabLabel(s, shown[i]), '', chooser(s, shown[i]), shown[i].watched ? 'tvt-tab is-seen' : 'tvt-tab');
      tab.mmNumber = shown[i].number;
      tab.mmSeason = shown[i];
      tab.mmKey = 'season ' + shown[i].number;
    }
    // A pointer pages the tabs as it does a row of cards.
    tabs.mmPager = TV.rows.pager(holder, tabs, function () { return spread(tabs); }, function () {}, tabs.parentNode);
    tabs.mmPager.shift(0);
    if (at > 0) slide(tabs, tabs.children[at], 'key');
  }

  /* [the mean step from tab to tab, and what is left for the last], so that a page of tabs, which
     differ in width, ends where the last one does. */
  function spread(track) {
    var tabs = track.children, n = tabs.length;
    if (!n) return [0, 0];
    var first = tabs[0].offsetLeft || 0, last = tabs[n - 1];
    var whole = (last.offsetLeft || 0) + (last.offsetWidth || 0) - first;
    var step = n > 1 ? ((last.offsetLeft || 0) - first) / (n - 1) : whole;
    return [step, whole - (n - 1) * step];
  }

  function chooser(s, season) {
    return function () { clearTimeout(s.rest); choose(s, season); };
  }

  function choose(s, season) {
    if (!season || s.season === season.number) return;
    s.season = season.number;
    var tabs = s.tabs ? s.tabs.children : [];
    for (var i = 0; i < tabs.length; i++) tabs[i].classList[tabs[i].mmNumber === season.number ? 'add' : 'remove']('is-on');
    var heading = s.eps.section.querySelector('.tvt-h') || s.eps.section.insertBefore(node('h2', 'tvt-h'), s.eps.section.firstChild);
    heading.textContent = (season.name || 'Season ' + season.number) + (season.episode_count ? ' · ' + plural(season.episode_count, 'episode', 'episodes') : '');
    s.waiting = null;
    if (s.seasons[season.number]) episodes(s, s.seasons[season.number]);
    else if (!season.key) goneRow(s, season);
    else askSeason(s, season);
    actions(s);
  }

  /* A season evicted that Plex has no episodes of: why, in their place. */
  function goneRow(s, season) {
    var track = s.eps.track, back = track.contains(TV.focus.current());
    track.textContent = '';
    track.appendChild(node('p', 'tvt-wait', goneWords(s, season.number))).mmGone = true;
    ready(track, 0);
    if (back) TV.focus.to(tabOf(s, season.number) || s.el.querySelector('[data-f]'));
  }

  function askSeason(s, season) {
    var track = s.eps.track;
    // Try again, pressed, goes with the words it stood in: the focus goes back to the season's tab.
    var back = track.contains(TV.focus.current());
    track.textContent = '';
    track.appendChild(node('p', 'tvt-wait', 'Loading the episodes…'));
    // The last season's row may have been slid along: the words stand at its start.
    ready(track, 0);
    if (back) TV.focus.to(tabOf(s, season.number) || s.el.querySelector('[data-f]'));
    s.waiting = season.number;
    // Asked ahead and still out: that answer draws it.
    if (s.ahead[season.number]) return;
    TV.api.get('app/title/' + encodeURIComponent(s.args.ref) + '/season/' + season.number, function (status, got) {
      // An answer to a season asked for twice, the first already in, would redraw it from under the focus.
      if (s.gone || s.season !== season.number || s.seasons[season.number]) return;
      s.waiting = null;
      if (status === 200 && got.ok !== false) {
        s.seasons[season.number] = got.episodes || [];
        episodes(s, s.seasons[season.number]);
        return;
      }
      var back = track.contains(TV.focus.current());
      track.textContent = '';
      // As tall as the episodes would be, so that nothing under it moves.
      var retry = retryIn(track.appendChild(node('div', 'tvt-wait')), status === 0 ? OFFLINE : 'Couldn’t load this season.',
        function () { askSeason(s, season); });
      TV.focus.row(retry.parentNode, { onFocus: function (item, at, how) { if (how !== 'pointer') s.page.reach(s.eps.section); } });
      if (back) TV.focus.to(retry);
    });
  }

  /* A season beside the one rested on, asked for before the focus comes to it; a failure leaves
     it to be asked again then. */
  function askAhead(s, season) {
    if (!season || season.in_library === false || s.seasons[season.number] || s.ahead[season.number]) return;
    var asked = s.ahead;
    asked[season.number] = true;
    TV.api.get('app/title/' + encodeURIComponent(s.args.ref) + '/season/' + season.number, function (status, got) {
      if (s.gone || s.ahead !== asked || s.seasons[season.number]) return;
      var waited = s.waiting === season.number;
      if (status !== 200 || got.ok === false) {
        asked[season.number] = false;
        // Chosen while it was out: asked again, so that its failure is said where the person is.
        if (waited) askSeason(s, season);
        return;
      }
      s.seasons[season.number] = got.episodes || [];
      // Chosen while it was out and still waiting: it stands in for the ask that was not made.
      // Anything else on screen, a Try again or an episode of another season, is left as it is.
      if (waited) {
        s.waiting = null;
        episodes(s, s.seasons[season.number]);
      }
    });
  }

  function tabOf(s, number) {
    var tabs = s.tabs ? s.tabs.children : [];
    for (var i = 0; i < tabs.length; i++) if (tabs[i].mmNumber === number) return tabs[i];
    return null;
  }

  function episodes(s, list) {
    var track = s.eps.track, at = 0;
    // A Try again focused, from an answer that failed before this one, goes with the redraw.
    var back = track.contains(TV.focus.current());
    track.textContent = '';
    if (!list.length) track.appendChild(node('p', 'tvt-wait', 'No episodes here yet.'));
    for (var i = 0; i < list.length; i++) {
      var ep = list[i], made = episode(s, track, ep);
      if (ep.key && ep.key === s.next) {
        at = i;
        made.mmPic.appendChild(node('span', 'tvt-next', 'Next up'));
      }
    }
    ready(track, at);
    if (back) TV.focus.to(track.children[at].mmPic ? track.children[at] : tabOf(s, s.season) || s.el.querySelector('[data-f]'));
  }

  function episode(s, track, ep) {
    var going = ep.state === 'in_progress';
    var said = going && ep.minutes_left ? minutes(ep.minutes_left) + ' left' : ep.watched ? 'Watched' : ep.minutes ? minutes(ep.minutes) : '';
    var label = (ep.number !== null && ep.number !== undefined ? 'E' + ep.number : 'Special') + (said ? ' · ' + said : '');
    var made = card(track, 'wide', ep.thumb_url, label, ep.title || label, ep.title ? label : '', function () {
      if (ep.key) play(s, String(ep.key), going ? (typeof ep.kept_place === 'number' ? ep.kept_place : null) : 0);
    });
    made.mmKey = 'episode ' + ep.key;
    var gone = seasonsBack(s, s.data)[s.season];
    // Of a season evicted that Plex still lists: drained until it is back.
    if (gone) made.mmDrain = gotOf(gone);
    TV.rows.standIn(made.mmPic, s.data.title || s.args.title, true);
    if (ep.watched) made.mmPic.appendChild(node('span', 'tvt-tick'));
    if (going && ep.progress_pct) {
      var bar = made.mmPic.appendChild(node('span', 'tvt-bar')).appendChild(node('i'));
      move(bar, 'scaleX(' + Math.max(0, Math.min(100, ep.progress_pct)) / 100 + ')');
    }
    return made;
  }

  /* ── cast ── */

  function cast(s, low, people) {
    var faces = [];
    for (var i = 0; i < people.length && faces.length < 20; i++) if (people[i].person_id && people[i].name) faces.push(people[i]);
    if (!faces.length) return;
    var row = strip(s.page, low, 'Cast', 'is-cast');
    // Down from a lone wide button would otherwise land on the face nearest its centre, the second.
    row.track.mmRow.entry = function () { return row.track.querySelector('[data-f]'); };
    for (var j = 0; j < faces.length; j++) face(row.track, faces[j]);
    ready(row.track, 0);
  }

  function face(track, who) {
    var made = card(track, 'face', who.profile || who.profile_url, window.MMTV.initials(who.name, 2), who.name, who.character, function () {
      TV.screen.push('person', { id: who.person_id, name: who.name });
    });
    made.mmKey = 'person ' + who.person_id;
    return made;
  }

  /* ── request, and download again ── */

  /* The seasons that may be asked for; a season evicted is downloaded again instead. */
  function pickable(s) {
    var d = s.data, out = [];
    if (s.asked || (!d.seasons_request && !d.download) || d.kind !== 'show') return out;
    var all = (d.seasons || []).concat(d.more_seasons || []), gone = seasonsBack(s, d);
    for (var i = 0; i < all.length; i++) {
      var one = all[i];
      if (gone[one.number]) continue;
      var open = !d.in_library && d.download && (one.status === null || one.status === undefined) && !one.in_library;
      if (one.askable === true || open) out.push(one);
    }
    return out;
  }

  /* The seasons evicted and not yet asked for again. */
  /* The evicted seasons Download again can ask for: none where the title says too little to ask. */
  function againNumbers(s, d) {
    var numbers = numbersAt(seasonsBack(s, d), ['evicted']);
    return numbers.length && requestBody(d, numbers, true) ? numbers : [];
  }

  function againable(s) {
    var numbers = againNumbers(s, s.data), out = [];
    for (var i = 0; i < numbers.length; i++) out.push({ number: numbers[i], name: 'Season ' + numbers[i] });
    return out;
  }

  /* What app/request is sent; null when the title says too little to ask for it. Seasons
     downloaded `again` are watched for again, as they were before they were evicted. */
  function requestBody(d, numbers, again) {
    var source = (numbers && d.seasons_request) || (d.download && d.download.request) || {};
    var given = source.body || {};
    var body = {
      media_type: given.media_type || (d.kind === 'movie' ? 'movie' : 'tv'),
      tmdb_id: given.tmdb_id || (d.download && d.download.tmdb_id),
      title: String(given.title || d.title || '').slice(0, 256),
    };
    if (numbers) {
      body.search_seasons = numbers;
      if (!d.in_library || again) body.monitored_seasons = numbers;
    }
    return body.tmdb_id ? body : null;
  }

  function askFilm(s) {
    TV.dialog({
      title: 'Request ' + s.data.title + '?',
      text: 'mediaman looks for a copy. It shows in Downloads on Home.',
      buttons: [{ label: 'Request', go: function () { request(s, null); } }, { label: 'Cancel' }],
    });
  }

  /* The season picker, every season in it ticked: those to ask for, or those evicted, to download
     `again`. */
  function pickSeasons(s, again) {
    var list = again ? againable(s) : pickable(s), chosen = [];
    if (!list.length) return;
    var dim = node('div', 'tvx-dim');
    var box = dim.appendChild(node('div', 'tvx-dlg tvt-pick'));
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.appendChild(node('h2', '', again ? 'Download again' : s.data.in_library ? 'Download seasons' : 'Request ' + s.data.title));
    box.appendChild(node('p', '', again ? 'Choose the seasons to download again.' : 'Choose the seasons to ask for.'));
    var chips = TV.focus.row(box.appendChild(node('div', 'tvt-chips')));
    var buttons = TV.focus.row(box.appendChild(node('div', 'tvx-btns')));
    var ask = null;
    var count = function () {
      var n = plural(chosen.length, 'season', 'seasons');
      ask.textContent = !chosen.length ? 'Choose a season' : again ? 'Download ' + n + ' again' : 'Ask for ' + n;
      ask.classList[chosen.length ? 'remove' : 'add']('is-off');
      ask.setAttribute('aria-disabled', chosen.length ? 'false' : 'true');
    };
    // Pressed, a chip is `this`.
    var toggle = function () {
      var at = chosen.indexOf(this.mmNumber);
      if (at >= 0) chosen.splice(at, 1); else chosen.push(this.mmNumber);
      this.classList[at >= 0 ? 'remove' : 'add']('is-on');
      count();
    };
    for (var i = 0; i < list.length; i++) {
      var chip = button(chips, seasonName(list[i]), '', toggle, 'tvt-chip is-on');
      chip.mmNumber = list[i].number;
      if (again) chip.appendChild(node('span', 'tvt-chip-k', ' · Evicted'));
      chosen.push(list[i].number);
    }
    ask = button(buttons, '', '', function () {
      if (!chosen.length) return;
      var numbers = chosen.slice().sort(function (a, b) { return a - b; });
      TV.close(function () { if (again) askAgain(s, numbers); else request(s, numbers); });
    }, 'tvx-btn');
    button(buttons, 'Cancel', '', function () { TV.close(); }, 'tvx-btn');
    count();
    TV.layer(dim, { focus: list.length });
  }

  function request(s, numbers) {
    var body = requestBody(s.data, numbers);
    if (!body || s.asking) return;
    s.asking = true;
    var title = s.data.title;
    TV.api.post('app/request', body, function (status, got) {
      s.asking = false;
      var said = askedOf(status, got, title);
      if (!said) return;
      TV.toast(said.words);
      if (said.state && !s.gone) {
        s.asked = said.state;
        actions(s);
      }
    });
  }

  /* Seasons evicted, downloaded again: Queued at once, then followed. */
  function askAgain(s, numbers) {
    var body = requestBody(s.data, numbers, true);
    if (!body || s.asking) return;
    s.asking = true;
    for (var i = 0; i < numbers.length; i++) s.picked[numbers[i]] = true;
    actions(s);
    follow(s, s.data);
    var title = s.data.title + ' · ' + who(numbers);
    TV.api.post('app/request', body, function (status, got) {
      s.asking = false;
      var said = askedOf(status, got, title);
      if (said && said.state) {
        if (status !== 200 || got.outcome === 'already_asked') TV.toast(said.words);
        if (!s.gone) soon(s);
        return;
      }
      for (var j = 0; j < numbers.length; j++) s.picked[numbers[j]] = false;
      if (said) TV.toast(said.words);
      if (!s.gone) { actions(s); follow(s, s.data); }
    });
  }

  /* What came of a request: words for the person, and what the title is now, where it changed. */
  function askedOf(status, got, title) {
    var sentence = typeof got.message === 'string' && got.message.length < 200 ? got.message : '';
    var outcome = got.outcome;
    if (status === 409 && NO_VIEWER[got.error]) return null;
    if (status === 200 && outcome === 'already_asked') return { state: 'Already asked for', words: sentence || title + ' was asked for already.' };
    if (status === 200) return { state: 'Asked for', words: sentence || title + ' is asked for. It shows in Downloads on Home.' };
    if (outcome === 'downloads_off') return { words: 'Downloads are off for this show. Ask an admin to turn them on.' };
    if (outcome === 'already_downloading') return { state: 'Already downloading', words: title + ' is downloading already.' };
    if (outcome === 'already_asked' || (!outcome && (status === 409 || (status === 429 && got.duplicate)))) {
      return { state: 'Already asked for', words: title + ' was asked for already.' };
    }
    if (status === 429 && got.error === 'rate_limited') return { words: 'Too many requests from this TV. Wait a moment.' };
    if (outcome === 'over_quota' || status === 429) return { words: sentence || 'You have asked for as many as you may for now.' };
    if (status === 0) return { words: OFFLINE };
    return { words: 'Not asked for: ' + (sentence || 'the download service said no.') };
  }

  TV.screen.add('title', {
    draw: draw,
    leave: leave,
    key: function (what) {
      var s = titles[titles.length - 1];
      if (!s || !s.go || (what !== 'play' && what !== 'playpause')) return false;
      play(s, s.go.key, s.go.at);
      return true;
    },
  });

  /* As a film ends, the title beneath shows where it got to. */
  if (window.MMTV && window.MMTV.onPlayEnd) {
    window.MMTV.onPlayEnd(TV.safe(function () {
      var s = titles[titles.length - 1];
      if (s && s.data && TV.screen.top() === 'title' && !unplaced() && s.el.contains(TV.focus.current())) load(s, true);
    }));
  }
})();
