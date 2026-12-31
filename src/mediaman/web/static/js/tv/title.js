/**
 * The TV app's title screen: a film or a show, as the web's title page says and does it for a
 * viewer. One button that turns from Get into Play where it stands, one line under it, a show's
 * seasons as tiles with what is under them following the focus (its episodes, or how it stands
 * where it is not here), a panel to ask for several, and the cast, a face opening the person
 * (person.js).
 *
 * The words are js/title/words.js's, with what is asked for said as Find's list says it
 * (TV.rows.told). How the title stands is its `now`, read again on its own while it may change and
 * the screen is seen; the whole title only once something has arrived.
 *
 * TV.screen.push('title', {ref, title}): `title` is shown while the title is asked for.
 * TV.detail.showing(ref) says whether the screen on top is that title's.
 * TV.detail holds what person.js draws with too: a page that scrolls to the focused row, rows of
 * cards that slide sideways, and pictures that load only near the focus. As on Home (rows.js), a
 * pointer moves the focus without sliding a row of cards, and pages it by the arrows at its ends.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  if (!TV.screen || !TV.focus || !TV.rows) return;
  var W = window.MM.title.words;

  var REST_MS = 300;          // focus rests this long on a season before its episodes are asked for
  var LIVE = 10;              // pictures loaded either side of the focus in a row
  var NEAR = 30;              // cards drawn either side of the focus in a row; the rest are hidden
  var VIEW_TOP = 150;         // under the top bar
  var VIEW_BOTTOM = 1026;     // above the overscan margin
  var EDGE = 1728;            // a row's width inside the 96 px margins
  var LONG_NAME = 30;         // letters past which a title's name is drawn smaller
  var BUSY_MS = 8000;         // how long a play asked for has to come, and holds its buttons till it does
  var RETRY_MS = 800;         // a Try again shows it is asking at least this long
  var DEAF_MS = 500;          // OK does nothing this long where the button under the focus became another
  var SOON_MS = 2000;         // `now` while a search answers a press
  var NEARLY_MS = 5000;       // ... while something is nearly there, so that Play comes soon
  var MOVING_MS = 10000;      // ... while something downloads or waits its turn
  var WAITING_MS = 30000;     // ... while something is only looked for
  var MINUTE_MS = 60000;
  var STARTING_READS = 5;
  var MOVING = { downloading: 1, almost_ready: 1, queued: 1, waiting_for_space: 1 };
  // The steps of a swap for another copy that are not its end.
  var SWAPPING = { looking: 'Looking for another copy.', downloading: 'Another copy is coming.', replacing: 'Replacing the old copy.' };
  var NO_OTHER = 'No other copy was found yet. The one you have stays.';
  var ROW = 88;               // a season's row in the panel
  var ROWS = 8;               // rows of the panel in view
  var NO_VIEWER = { viewer_gone: 1, no_viewer: 1 };
  var CRASHED = 'Something went wrong. Try again in a moment.';
  // A TV is everyone's in the room: it says where the title turns up, not whom an email goes to.
  var MAILED = /You’ll get an email when it’s ready\.$/;
  var TURNS_UP = 'You’ll find it under Find when it’s ready.';
  var SHARED = 'Still coming. Someone else asked for it too.';
  var ONCE_OUT = 'It’s looked for by itself once it’s out.';
  var HELD = /^(movie|show)-[0-9]+$/;   // a library title's ref

  /* ── what person.js shares ── */

  function node(tag, className, text) {
    var made = document.createElement(tag);
    if (className) made.className = className;
    if (text !== undefined && text !== null && text !== '') made.textContent = String(text);
    return made;
  }

  /* The icon *name* before the words of a button; none where it has none. */
  function icon(button, name, before) {
    if (button.mmIcon === name) return;
    button.mmIcon = name;
    var old = button.querySelector('.tvt-ico');
    if (old) button.removeChild(old);
    var made = TV.rows.glyph(name);
    if (!made) return;
    made.className += ' tvt-ico';
    button.insertBefore(made, before);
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
    this.slack = 0;           // how far it may move before what is at its top dims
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
      if (this.slack && end - VIEW_BOTTOM <= this.slack) y = Math.min(0, VIEW_BOTTOM - end);
    }
    if (y === this.y) return;
    this.y = y;
    move(this.node, 'translateY(' + y + 'px)');
    this.node.className = y < -this.slack ? 'tvt-page is-deep' : 'tvt-page';
  };

  /* The focused card or tile at the second place of its row; under a pointer the row stays still,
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

  /* A row of cards under `heading`, on `page`: {section, track}. `fill(track)` adds the cards.
     `more.still`: a row the screen shows whole without moving; `more.onFocus` is told of the focus
     too. */
  function strip(page, parent, heading, className, more) {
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
        if (how !== 'pointer') page.reach(more && more.still ? null : section);
        // The cards about it drawn first: a card far along was out of the layout, with no place.
        wake(track, at);
        slide(track, item, how);
        if (more && more.onFocus) more.onFocus(item, at, how);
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

  /* Why a read failed, for the person. *error* is what the answer named: one that names nothing is
     mediaman's own trouble. */
  function trouble(status, words, error) {
    if (status === 0) return TV.api.SILENT;
    if (status >= 500 && !error) return CRASHED;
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
    plural: plural, showing: showing,
  };

  /* ── the title ── */

  var titles = [];   // the title screens open, the top one last

  function draw(el, args) {
    var s = {
      el: el, args: args || {}, gone: false, data: null, now: null, parts: null, season: null,
      seasons: {}, ahead: {}, turn: 0, presses: 0, pressedAt: 0, starts: 0, deafTill: 0,
    };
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

  function top() { return titles[titles.length - 1]; }

  /* Every ref the title of `s` goes by. */
  function refsOf(s) {
    var d = s.data || {};
    return [s.args.ref, d.ref, d.library_ref, d.tmdb_ref, s.now && s.now.library_ref].filter(Boolean);
  }

  function showing(ref) {
    var s = top();
    return Boolean(s) && refsOf(s).indexOf(ref) >= 0;
  }

  function nameClass(name) { return name.length > LONG_NAME ? 'tvt-name is-long' : 'tvt-name'; }

  /* A head with nothing but the name: while the title is asked for, and where it cannot be read. */
  function bareHead(s, className) {
    var head = s.page.node.appendChild(node('div', 'tvt-head tvt-top ' + className + (s.args.kind === 'movie' ? ' is-film' : '')));
    var lead = head.appendChild(node('div', 'tvt-lead'));
    var name = String(s.args.title || '');
    if (name) lead.appendChild(node('h1', nameClass(name), name));
    return lead;
  }

  function open(s) {
    s.parts = null;
    s.el.textContent = '';
    s.art = s.el.appendChild(node('div', 'tvt-art'));
    s.page = new Page(s.el);
    var lead = bareHead(s, 'is-wait');
    lead.appendChild(node('div', 'tvt-bone'));
    lead.appendChild(node('div', 'tvt-bone is-short'));
    load(s, false);
  }

  /* Plex asked again; the button is busy until the answer is shown. */
  function retry(s) {
    if (s.trying) return;
    s.hold = Date.now() + RETRY_MS;
    s.trying = true;
    paint(s);
    load(s, false);
  }

  /* `listed` is what the title's own ref answered, where `ref` is the library's title it is in. */
  function load(s, quiet, ref, listed) {
    ref = ref || s.args.ref || '';
    TV.api.get('app/title/' + encodeURIComponent(ref), function (status, got) {
      var wait = (s.hold || 0) - Date.now();
      if (wait > 0) setTimeout(TV.safe(function () { loaded(s, quiet, ref, listed, status, got); }), wait);
      else loaded(s, quiet, ref, listed, status, got);
    }, function () { return !s.gone; });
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
    s.trying = false;
    // An evicted film's old library address answers only where it is now.
    if (ok && held && held !== ref && !got.kind && !got.title) {
      load(s, quiet, held, listed);
      return;
    }
    if (ok) {
      s.args.ref = HELD.test(held) && held === got.ref ? held : ref;
      fill(s, got);
      return;
    }
    // The library's title failing, the title opens as it was listed.
    if (listed) { fill(s, listed); return; }
    // Read again behind the screen, a failure leaves it as it is, to be read again later.
    if (quiet) { soon(s); return; }
    clearTimeout(s.tick);
    s.parts = null;
    s.data = null;
    s.page.node.textContent = '';
    var lead = bareHead(s, 'is-set');
    var why = got && got.error === 'tmdb_not_configured' ? 'This title cannot be looked up: the film database is not set up.'
      : trouble(status, { gone: 'This title is not here any more.', other: 'This title couldn’t be opened.',
        down: got && got.error === 'tmdb_request_failed' ? '' : 'Plex is not answering. Try again soon.' }, got && got.error);
    failed(lead, why, function () { open(s); });
  }

  /* What the title's own play is, the episode of a show or the film; null when nothing can play. */
  function playOf(d) {
    var p = d.play;
    if (!p) return null;
    var href = String(p.href || '');
    var key = p.rating_key || keyIn(href) || (d.kind === 'movie' && /^movie-/.test(d.library_ref || '') ? d.library_ref.slice(6) : null);
    if (!key) return null;
    var resume = /[?&]resume=1/.test(href) || /^Resume/.test(p.label || '');
    return {
      key: String(key), resume: resume, at: typeof p.kept_place === 'number' ? p.kept_place : null,
      left: p.minutes_left ? minutes(p.minutes_left) + ' left' : '',
    };
  }

  function keyIn(href) {
    var found = /\/watch\/play\/([A-Za-z0-9]+)/.exec(href || '');
    return found ? found[1] : null;
  }

  /* Where a film was left, remembered from before it was evicted, for the library may not give it
     back at once; an answer for a film it already held stands: it may have been finished elsewhere. */
  function remember(s, d) {
    var gone = d.now && d.now.evicted;
    if (gone && gone.kept_place > 0) s.kept = gone.kept_place;
    else if (d.kept_place > 0) s.kept = d.kept_place;
    else if (s.data && s.data.in_library && d.in_library) s.kept = null;
  }

  /* The whole title drawn, or drawn over where it stands already. */
  function fill(s, d) {
    var first = !s.parts;
    var at = TV.focus.current();
    var refresh = Boolean(s.parts && at && s.el.contains(at));
    var key = refresh ? at.mmKey : null;
    remember(s, d);
    // With a press out, what it was answered before it does not count.
    s.now = (s.presses && s.now) || d.now || { seasons: [] };
    d.now = s.now;
    s.data = d;
    s.stale = false;
    s.seasons = {};
    s.ahead = {};
    s.waiting = null;
    s.failedSeason = null;
    s.playGo = null;
    s.go = playOf(d);
    var film = d.kind === 'movie';
    if (film && d.in_library && s.kept) {
      d.kept_place = s.kept;
      if (s.go && !s.go.resume) {
        s.go.resume = true;
        s.go.at = s.kept;
        if (d.runtime_min) s.go.left = minutes(Math.max(1, Math.round(d.runtime_min - s.kept / 60))) + ' left';
      }
    }
    s.next = !film && s.go ? s.go.key : null;
    if (!s.parts) build(s);
    identity(s);
    var list = seasonsOf(s), shown = opened(list);
    if (s.season === null || !byNumber(list, s.season)) s.season = shown ? shown.number : null;
    // The episodes of the season Plex's answer is opened on come with it; a partly held one is
    // asked for, which also tells which are not there.
    if (shown && shown.selected && !(shown.now && shown.now.status === 'partly_held')) s.seasons[shown.number] = { episodes: d.episodes || [], missing: [] };
    // Cards drawn from an answer before this one are drawn again from it.
    if (s.seasons[s.season]) s.drawn = null;
    paint(s);
    cast(s, d.cast || []);
    var now = TV.focus.current();
    if (refresh) {
      if (!now || !s.el.contains(now)) TV.focus.to(keyed(s.el, key) || s.parts.main);
    } else if (unplaced() && top() === s && TV.screen.top() === 'title') {
      TV.focus.to(s.parts.main);
    }
    TV.screen.ready(s.el);
    soon(s);
    if (first && film && s.playGo) pickUp(s);
  }

  function keyed(el, key) {
    var items = el.querySelectorAll('[data-f]');
    for (var i = 0; i < items.length; i++) if (items[i].mmKey === key) return items[i];
    return null;
  }

  /* The screen's parts, made once: what changes is changed in them, so the focus stays. */
  function build(s) {
    var film = s.data.kind === 'movie', p = {};
    s.el.textContent = '';
    s.art = s.el.appendChild(node('div', 'tvt-art'));
    s.page = new Page(s.el);
    p.head = s.page.node.appendChild(node('div', 'tvt-head tvt-top is-set' + (film ? ' is-film' : '')));
    var said = p.head.appendChild(node('div', 'tvt-lead'));
    p.name = said.appendChild(node('h1', 'tvt-name'));
    p.meta = said.appendChild(node('div', 'tvt-meta'));
    p.about = film ? said.appendChild(node('p', 'tvt-ov')) : null;
    p.note = said.appendChild(node('p', 'tvt-note'));
    p.note.setAttribute('role', 'status');
    p.btns = TV.focus.row(p.head.appendChild(node('div', 'tvt-btns')), {
      onFocus: function (item, at, how) {
        if (how !== 'pointer') s.page.reach(null);
        content(s);
      },
    });
    p.main = p.btns.appendChild(node('button', 'tvt-btn tvt-main'));
    p.main.setAttribute('type', 'button');
    p.main.setAttribute('data-f', '');
    p.main.mmKey = 'main';
    p.fill = p.main.appendChild(node('i', 'tvt-fill'));
    p.say = p.main.appendChild(node('span', 'tvt-say'));
    p.main.onclick = TV.safe(function () { press(s); });
    p.extras = {};
    // Coming back up into the buttons never lands on Stop.
    p.btns.mmRow.entry = function () { return p.btns.children[p.btns.mmLast] === p.extras.stop ? p.main : null; };
    p.blank = p.head.appendChild(node('span', 'tvt-blank is-none'));
    p.low = s.page.node.appendChild(node('div', 'tvt-low'));
    p.tiles = strip(s.page, p.low, '', 'is-tiles', { still: true, onFocus: function (item, at, how) { onTile(s, item, how); } });
    p.tiles.track.mmRow.entry = function () { return tileOf(s, s.season); };
    p.eps = strip(s.page, p.low, '', 'is-eps', { still: true });
    p.old = p.eps.section.appendChild(node('p', 'tvt-old'));
    p.none = p.low.appendChild(node('section', 'tvt-sec tvt-none'));
    p.noneName = p.none.appendChild(node('h2'));
    p.noneSaid = p.none.appendChild(node('p'));
    hide(p.tiles.section, true);
    hide(p.eps.section, true);
    hide(p.none, true);
    s.parts = p;
    s.castKey = '';
    s.drawn = null;
    s.tileKey = '';
  }

  function hide(el, yes) {
    if (yes) el.setAttribute('hidden', '');
    else el.removeAttribute('hidden');
  }

  function facts(line, d) {
    line.textContent = '';
    var add = function (text, className) { if (text) line.appendChild(node('span', className || '', text)); };
    add(d.year ? d.year + (d.year_end ? '–' + d.year_end : '') : '');
    add(d.kind === 'show' ? (d.season_count ? plural(d.season_count, 'season', 'seasons') : '') : d.runtime_min ? minutes(d.runtime_min) : '');
    add((d.genres || []).slice(0, 2).join(' · '));
    add(d.certificate, 'tvt-cert');
    var r = d.ratings || {};
    add(r.imdb ? 'IMDb ' + r.imdb : r.tmdb ? '★ ' + r.tmdb : '');
  }

  /* What of the title does not change with how it stands: its pictures, name and facts. */
  function identity(s) {
    var d = s.data, p = s.parts, film = d.kind === 'movie';
    var name = String(d.title || s.args.title || '');
    var backdrop = usable(d.backdrop_url) || usable(d.poster_url);
    // The same picture drawn again is the one shown, still: a new one would fade in from black.
    if (s.art.mmSrc !== backdrop) {
      var was = s.art;
      if (was.mmSrc !== undefined) {
        s.art = s.el.insertBefore(node('div', 'tvt-art'), was);
        was.parentNode.removeChild(was);
      }
      s.art.mmSrc = backdrop;
      TV.rows.standIn(s.art, name, !film);
      if (backdrop) show(s.art, backdrop);
      else s.art.classList.add('is-none');
    }
    p.name.textContent = name;
    p.name.className = nameClass(name);
    facts(p.meta, d);
    if (p.about) p.about.textContent = d.overview || '';
    // A film's poster stands beside its words; a show's only where it has no art (the CSS).
    var poster = film ? usable(d.poster_url) : null;
    if (p.blank.mmSrc !== poster) {
      p.blank.mmSrc = poster;
      p.blank.textContent = '';
      p.blank.className = poster ? 'tvt-blank' : 'tvt-blank is-none';
      if (poster) show(p.blank, poster);
    }
    TV.rows.standIn(p.blank, name, !film);
  }

  /* What stands with how the title does now: the buttons, the line, the seasons. */
  function paint(s) {
    if (!s.parts) return;
    var stand = W.stand(s.data, s.now, !!s.data.admin);
    s.playGo = null;
    if (stand.mode === 'play') {
      var key = keyIn(stand.href);
      s.playGo = s.go || (key ? { key: key, resume: false, at: null, left: '' } : null);
    }
    paintMain(s, mainOf(s, stand));
    paintExtras(s, stand);
    paintLine(s, stand);
    if (s.data.kind === 'movie') TV.rows.veil(s.parts.blank, come(s));
    paintTiles(s);
    content(s);
  }

  /* How much of a film's colour has come: none of one only asked for, all of one that is here or was not asked for. */
  function come(s) {
    var item = s.now.item;
    if (!item || s.data.in_library || item.arriving || item.state === 'almost_ready') return 100;
    return typeof item.percent === 'number' ? item.percent : 0;
  }

  /* The one button: the web's, but that something is always there for the focus to stand on. */
  function mainOf(s, stand) {
    if (stand.mode === 'way') {
      // Home and Find say how far, with no word for it.
      stand.text = TV.rows.told(stand.text, s.now.outage).replace(/% · Downloading$/, '%');
      if (stand.text === 'On hold') stand.icon = 'i-clock';
    }
    // A lost file is got again from the web alone; one whose disk is away here too.
    if (stand.mode !== 'none' && !(stand.mode === 'get' && !stand.away && s.now.plex && s.now.plex.request)) return stand;
    // Only Plex not answering can change by asking again.
    if (s.data.in_library && s.data.plex_error === 'unreachable') return { mode: 'retry', text: 'Try again', pct: null };
    return { mode: 'back', text: 'Back', pct: null };
  }

  function paintMain(s, m) {
    var p = s.parts, b = p.main, was = s.main && s.main.mode;
    // A second OK meant for Get, or for the progress, must not land on what took its place.
    if (was !== m.mode && TV.focus.current() === b && (was === 'get' || (m.mode === 'play' && (was === 'way' || was === 'stuck')))) deafen(s);
    if (was && was !== m.mode) b.classList.remove('is-' + was);
    s.main = m;
    b.classList.add('is-' + m.mode);
    b.classList[s.trying || (s.asking && m.mode === 'get') ? 'add' : 'remove']('is-busy');
    if (m.mode === 'off') b.setAttribute('aria-disabled', 'true');
    else b.removeAttribute('aria-disabled');
    move(p.fill, 'scaleX(' + (m.pct > 0 ? Math.min(m.pct, 100) / 100 : 0) + ')');
    // A percent counts up in place; any other change of words rises in.
    var kind = m.mode + '|' + (m.pct === null ? m.text : '');
    var fresh = p.say.mmKind !== undefined && p.say.mmKind !== kind;
    p.say.mmKind = kind;
    var text = s.trying ? 'Trying…' : m.text;
    icon(b, s.trying ? null : m.icon || null, p.say);
    if (p.say.textContent !== text) p.say.textContent = text;
    if (!fresh) return;
    p.say.className = 'tvt-say';
    void p.say.offsetWidth;
    p.say.className = 'tvt-say is-new';
  }

  function deafen(s) { s.deafTill = Date.now() + DEAF_MS; }

  function seasonsAsked(s) {
    var d = s.data;
    return d.kind === 'show' && (d.download || d.seasons_request) && W.takes(s.now) ? askable(seasonsOf(s)) : [];
  }

  /* The buttons after the first, each there only while it can be pressed. */
  function paintExtras(s, stand) {
    var p = s.parts, d = s.data, want = [p.main];
    function extra(name, label, go, glyph) {
      var made = p.extras[name];
      if (!made) {
        made = p.extras[name] = node('button', 'tvt-btn');
        made.setAttribute('type', 'button');
        made.setAttribute('data-f', '');
        made.mmKey = name;
        made.mmSay = made.appendChild(node('span', 'tvt-say'));
        icon(made, glyph || null, made.mmSay);
        made.onclick = TV.safe(go);
      }
      if (made.mmSay.textContent !== label) made.mmSay.textContent = label;
      want.push(made);
    }
    if (s.now.stop) extra('stop', 'Stop', function () { stop(s); });
    if (s.playGo && s.playGo.resume) extra('over', 'Start over', function () { play(s, s.playGo.key, 0); });
    var can = stand.mode === 'play' ? seasonsAsked(s) : [];
    if (can.length) extra('more', can.length === 1 ? 'Get ' + can[0].name + (deleted(can[0]) ? ' back' : '') : 'Get more seasons', function () { askMore(s); }, 'i-download');
    if (stand.mode !== 'play' && s.main.mode !== 'retry' && d.in_library && d.plex_error === 'unreachable') {
      extra('again', 'Try again', function () { retry(s); });
    }
    // Films only: an episode's file has no button of its own here.
    if (d.kind === 'movie' && s.playGo && !s.now.copy && !swapping(s)) {
      extra('wrong', 'Wrong film or language', function () { askCopy(s); });
      p.extras.wrong.classList.add('is-quiet');
    }
    var row = p.btns, i;
    for (i = row.children.length - 1; i > 0; i--) {
      var old = row.children[i];
      if (want.indexOf(old) >= 0) continue;
      var had = TV.focus.current() === old;
      row.removeChild(old);
      if (had) {
        TV.focus.to(p.main);
        if (old === p.extras.stop || old === p.extras.wrong) deafen(s);
      }
    }
    for (i = 1; i < want.length; i++) if (row.children[i] !== want[i]) row.insertBefore(want[i], row.children[i] || null);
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

  function paintLine(s, stand) {
    var text = '', bad = false;
    // Said until the title stands otherwise than when it was pressed.
    if (s.refused && s.refused.mode !== stand.mode) s.refused = null;
    if (s.trying) {
      text = 'Asking Plex again…';
    } else if (s.refused) {
      text = s.refused.text;
      bad = true;
    } else if (s.swap && !s.now.copy) {
      // A copy on its way is listed by `now`; before that, and at the end, only the swap says.
      text = swapSaid(s.swap);
    } else {
      // Where the web says that an email comes, whether this person gets one or not.
      var told = {};
      for (var name in s.now) if (s.now.hasOwnProperty(name)) told[name] = s.now[name];
      told.mail = 'on';
      told.mailed = true;
      told.seasons = s.now.seasons.map(function (n) { return n.askable ? plain(n) : n; });
      var line = W.line(s.data, told, !!s.data.admin);
      if (line) { text = line.text.replace(MAILED, TURNS_UP); bad = line.bad; }
      if (!text && s.playGo) text = s.playGo.left;
      // The web's words offer the show "now", as if seasons were on their way.
      var only = onlyNotOut(s);
      if (only.length) { text = who(only) + (only.length > 1 ? ' are' : ' is') + ' asked for. You can get the others below.'; bad = false; }
    }
    say(s.parts.note, text, 'tvt-note' + (bad ? ' is-err' : ''));
    s.parts.head.classList[s.now.plex ? 'add' : 'remove']('is-told');
  }

  /* The seasons asked for where none of them is out, nothing of the show is here or on its way
     and others can be got; else none. */
  function onlyNotOut(s) {
    var now = s.now, asked = [];
    if (now.setup || now.outage || now.plex || !seasonsAsked(s).length) return asked;
    for (var i = 0; i < now.seasons.length; i++) {
      var n = now.seasons[i];
      if (n.status === 'held' || n.status === 'partly_held' || (n.part && n.part.state !== 'coming')) return [];
      if (n.part) asked.push(n.number);
    }
    return asked;
  }

  /* ── its presses ── */

  function press(s) {
    var mode = s.main.mode;
    if (Date.now() < s.deafTill) return;
    if (mode === 'play') {
      if (s.playGo) play(s, s.playGo.key, s.playGo.at);
    } else if (mode === 'get') {
      var can = seasonsAsked(s);
      // A film's press is its note's; a season's comes with what the button says.
      var away = s.main.again || s.main.away && s.data.kind === 'movie' && s.now.plex && s.now.plex.request;
      if (away) {
        getAway(s, away);
      } else if (s.data.kind === 'movie') {
        if (s.now.evicted) again(s); else request(s, null);
      } else if (can.length > 1 && can.every(deleted)) request(s, can.map(function (season) { return season.number; }));
      else askMore(s);
    } else if (mode === 'off') readNow(s);
    else if (mode === 'retry') retry(s);
    else if (mode === 'back') TV.screen.pop();
    else whenSaid(s);
  }

  /* OK on a state: when it can be watched. */
  function whenSaid(s) {
    if (s.now.setup) TV.toast(s.now.setup);
    else if (s.main.mode === 'stuck') {
      TV.toast((W.line(s.data, s.now, !!s.data.admin) || {}).text || s.data.title + ' is delayed.');
    }
    else if (s.now.airs) TV.toast(ONCE_OUT);
    else TV.toast(s.data.title + ': ' + s.main.text + '. You can watch it here as soon as it’s ready.');
  }

  /* ── how it stands, read again ── */

  function seen(s) {
    var tv = window.MMTV;
    return top() === s && TV.screen.top() === 'title' && !document.hidden && (!tv || !tv.mode || tv.mode() === 'idle');
  }

  function looking(x) { return Boolean(x.looking) || (x.state === 'searching' && !x.told); }

  /* What of the title is on its way. */
  function brought(now) {
    var all = [now.item, now.copy], out = [], i;
    for (i = 0; i < now.seasons.length; i++) all.push(now.seasons[i].part);
    for (i = 0; i < all.length; i++) if (all[i]) out.push(all[i]);
    return out;
  }

  /* How long until `now` is read again, or null for never. */
  function pace(s) {
    var now = s.now;
    if (!s.data) return null;
    if (s.stale) return NEARLY_MS;
    if (swapping(s) && !now.copy) return s.swap.step === 'looking' && Date.now() - s.pressedAt < MINUTE_MS ? SOON_MS : MOVING_MS;
    if (now.outage === 'starting') return s.starts < STARTING_READS ? SOON_MS : WAITING_MS;
    // Nothing of it is listed while the downloader is out, wanted or not.
    if (now.outage === 'off' || now.outage === 'engine' || now.outage === 'unavailable') return WAITING_MS;
    var all = brought(now);
    // Plex may be put right at any time.
    if (!all.length) return now.plex ? WAITING_MS : null;
    if (Date.now() - s.pressedAt < MINUTE_MS && all.some(looking)) return SOON_MS;
    if (all.some(function (x) { return x.state === 'almost_ready' || (x.state === 'downloading' && x.percent >= 100); })) return NEARLY_MS;
    return all.some(function (x) { return MOVING[x.state]; }) ? MOVING_MS : WAITING_MS;
  }

  function wait(s, ms) {
    clearTimeout(s.tick);
    if (ms !== null && !s.gone && !s.presses) s.tick = setTimeout(TV.safe(function () { readNow(s); }), ms);
  }

  function soon(s) { wait(s, pace(s)); }

  /* Whether something of the title has landed, which is when the whole title is read again. */
  function landed(was, now) {
    if (now.library_ref && now.library_ref !== was.library_ref) return true;
    var had = {}, i;
    for (i = 0; i < was.seasons.length; i++) had[was.seasons[i].number] = was.seasons[i].have;
    return now.seasons.some(function (season) { return season.have > had[season.number]; });
  }

  function readNow(s) {
    clearTimeout(s.tick);
    if (s.gone || !s.data || s.presses) return;
    // Covered, or the TV playing: it waits, and asks nothing.
    if (!seen(s)) { soon(s); return; }
    if (swapping(s) && !s.now.copy) readSwap(s);
    else readTitle(s);
  }

  function readTitle(s) {
    if (s.stale) { load(s, true, s.now.library_ref || s.args.ref); return; }
    var mine = ++s.turn;
    var ref = s.data.library_ref || s.data.tmdb_ref || s.args.ref;
    TV.api.get('app/title/' + encodeURIComponent(ref) + '/now', function (status, got) {
      if (mine !== s.turn || s.gone || !s.data) return;
      if (status === 200 && got.ok !== false && got.seasons) {
        take(s, got);
        return;
      }
      // The title is gone, or not this person's to ask about.
      if (status >= 400 && status < 500 && status !== 429) return;
      wait(s, status === 429 ? WAITING_MS : MOVING_MS);
    }, function () { return mine === s.turn && !s.gone; });
  }

  function take(s, got) {
    var was = s.now;
    if (got.outage !== 'starting') s.starts = 0;
    else if (++s.starts >= STARTING_READS) got.stalled = true;
    s.now = got;
    s.data.now = got;
    // Something arrived: the whole title says what to do with it, and is drawn with this.
    if (landed(was, got)) {
      s.stale = true;
      load(s, true, got.library_ref || s.args.ref);
      return;
    }
    if (JSON.stringify(was) !== JSON.stringify(got)) paint(s);
    soon(s);
  }

  /* ── another copy, followed ── */

  /* The web's words for a search that found nothing speak of a copy that plays, as if the one
     here did not. */
  function swapSaid(swap) { return SWAPPING[swap.step] || (swap.step !== 'waiting' && swap.reason) || NO_OTHER; }

  function swapping(s) { return Boolean(s.swap && SWAPPING[s.swap.step]); }

  function copyPath(key) { return 'app/another-copy/' + encodeURIComponent(key); }

  /* A swap under way as the title opens is followed on. */
  function pickUp(s) {
    var mine = s.turn, key = s.playGo.key;
    TV.api.get(copyPath(key), function (status, got) {
      if (mine !== s.turn || s.gone || status !== 200 || !SWAPPING[got.step]) return;
      s.swap = got;
      s.swapKey = key;
      paint(s);
      soon(s);
    });
  }

  /* While it is looked for `now` lists nothing of it, so it alone is asked. */
  function readSwap(s) {
    var mine = ++s.turn;
    TV.api.get(copyPath(s.swapKey), function (status, got) {
      if (mine !== s.turn || s.gone || !s.data) return;
      if (status === 200 && got.ok !== false) {
        s.swap = got;
        // The file is another one now.
        if (got.step === 'done') s.stale = true;
        paint(s);
        if (got.step === 'looking') { soon(s); return; }
      } else if (status >= 400 && status < 500 && status !== 429) {
        s.swap = null;
        paint(s);
      }
      readTitle(s);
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
    // A press is under way only until a play comes. `starts` is read before asking: a poll can
    // bring the play in before the answer does.
    if (s.playing && s.playing.since === starts) return;
    var press = s.playing = { since: starts };
    TV.api.post('play', { rating_key: key, position_s: from, confirm: Boolean(sure) }, function (status, got) {
      if (status === 200) {
        s.kept = null;
        setTimeout(TV.safe(function () {
          if (s.playing !== press) return;
          s.playing = null;
          if (starts === press.since && !s.gone && window.MMTV.mode() === 'idle') TV.toast(PLAY_TROUBLE.tv_off);
        }), BUSY_MS);
        return;
      }
      if (s.playing === press) s.playing = null;
      if (status === 409 && NO_VIEWER[got.error]) return;
      if (status === 409 && got.error === 'in_use') {
        TV.stopFirst(got, function () { play(s, key, from, true); });
        return;
      }
      // The TV's own page says these, and what can be done.
      if (status === 422 && /^(another_title|unplayable)/.test(got.error || '')) return;
      TV.toast(PLAY_TROUBLE[got.error] || (status === 0 ? TV.api.SILENT : status >= 500 && !got.error ? CRASHED : status >= 500 ? 'Plex is not answering. Try again in a moment.' : 'Couldn’t start it. Try again.'));
    });
  }

  /* ── seasons ── */

  function seasonsOf(s) {
    var d = s.data, by = {}, numbers = [], i;
    function at(number) {
      if (!by[number]) {
        by[number] = { number: number, name: number ? 'Season ' + number : 'Specials' };
        numbers.push(number);
      }
      return by[number];
    }
    if (d.kind !== 'show') return [];
    var listed = (d.seasons || []).concat(d.more_seasons || []);
    for (i = 0; i < listed.length; i++) {
      var one = listed[i];
      // Plex may give a season no number: there is nothing to ask for its episodes by.
      if (typeof one.number !== 'number') continue;
      var season = at(one.number);
      season.key = one.key;
      season.selected = one.selected;
      season.watched = one.watched;
      season.count = one.episode_count;
      season.own = one.name && !/^(Season \d+|Specials)$/.test(one.name) ? one.name : '';
    }
    for (i = 0; i < s.now.seasons.length; i++) at(s.now.seasons[i].number).now = s.now.seasons[i];
    // Specials come last.
    numbers.sort(function (a, b) { return (a || 1e9) - (b || 1e9); });
    return numbers.map(function (n) { return by[n]; });
  }

  function byNumber(list, number) {
    for (var i = 0; i < list.length; i++) if (list[i].number === number) return list[i];
    return null;
  }

  /* The season the screen opens on. */
  function opened(list) {
    for (var i = 0; i < list.length; i++) if (list[i].selected) return list[i];
    for (var j = 0; j < list.length; j++) if (list[j].key) return list[j];
    return list[0] || null;
  }

  /* Whether it has episodes to show. */
  function here(season) {
    var n = season.now;
    return Boolean(season.key) && !(n && n.have === 0 && n.status !== 'held' && n.status !== 'partly_held');
  }

  function askable(list) {
    var out = [];
    for (var i = 0; i < list.length; i++) if (list[i].number && list[i].now && list[i].now.askable) out.push(list[i]);
    return out;
  }

  function countOf(season) {
    var n = season.now;
    return (n && (n.all || n.out)) || season.count || 0;
  }

  function episodesSaid(n) { return plural(n, 'episode', 'episodes'); }

  /* "Evicted on 9 December" as a tile has room for it, "Evicted 9 Dec". */
  function dayInShort(text) { return text.replace(/^Evicted on (\d+) ([A-Z][a-z]{2})[a-z]*/, 'Evicted $1\u00a0$2'); }

  /* The page's words that are too long for a tile, said shorter. */
  function inShort(text) {
    return text.replace('Can’t be asked for yet', 'Can’t ask yet').replace('Can’t be filed yet', 'Can’t file yet')
      .replace(/^Episode (\d+) · (?!\d+%)/, 'E$1 · ')
      .replace(/^(\d+) episodes? can’t be played right now$/, '$1 can’t play now')
      .replace('Can’t be played right now', 'Can’t play now');
  }

  /* The few words a tile has room for. */
  function tileWords(s, season) {
    var n = season.now && plain(season.now);
    if (!n) return '';
    var row = W.season(n, !!s.data.admin, s.now);
    if (row.mark === 'away') return inShort(row.text);
    // Its number says more than which episode it is of.
    if (row.mark === 'dl') return inShort(row.text.replace(/^(Episode \d+ · \d+%).*$/, '$1'));
    // The rest of the words has no room.
    if (row.mark === 'off' && n.status !== 'not_out') return inShort(dayInShort(W.run([n], s.now).text));
    if (n.status === 'held' && n.airs && n.out) return episodesSaid(n.out);
    var text = row.text.split(/ · |\. | to make | because /)[0];
    return toldOf(s, n, row, text);
  }

  /* *text* of the row of a season asked for, in the words of Find's list. */
  function toldOf(s, n, row, text) {
    if (!n.asked && !n.part) return text;
    return TV.rows.told(text, n.part && /^(look|lost|wait|room)$/.test(row.mark) ? s.now.outage : null);
  }

  function tileOf(s, number) {
    var tiles = s.parts ? s.parts.tiles.track.children : [];
    for (var i = 0; i < tiles.length; i++) if (tiles[i].mmNumber === number) return tiles[i];
    return null;
  }

  function paintTiles(s) {
    var list = seasonsOf(s), track = s.parts.tiles.track, i;
    hide(s.parts.tiles.section, !list.length);
    var key = list.map(function (season) { return season.number; }).join(' ');
    var redrawn = key !== s.tileKey, held = null;
    if (redrawn) {
      held = TV.focus.current();
      held = held && track.contains(held) ? held.mmNumber : null;
      s.tileKey = key;
      track.textContent = '';
      for (i = 0; i < list.length; i++) tile(s, track, list[i]);
    }
    var at = 0;
    for (i = 0; i < list.length; i++) {
      var season = list[i], made = track.children[i], small = made.children[1];
      var said = tileWords(s, season);
      if (small.textContent !== said) small.textContent = said;
      made.classList[here(season) ? 'remove' : 'add']('is-away');
      made.classList[season.watched ? 'add' : 'remove']('is-seen');
      made.classList[season.number === s.season ? 'add' : 'remove']('is-at');
      if (season.number === s.season) at = i;
    }
    if (!redrawn || !list.length) return;
    ready(track, at);
    track.mmLast = at;
    if (held !== null) TV.focus.to(tileOf(s, held) || s.parts.main);
  }

  function tile(s, track, season) {
    var made = track.appendChild(node('button', 'tvt-tile'));
    made.setAttribute('type', 'button');
    made.setAttribute('data-f', '');
    made.appendChild(node('b', '', season.name));
    made.appendChild(node('small'));
    made.mmNumber = season.number;
    made.mmKey = 'season ' + season.number;
    made.onclick = TV.safe(function () { okTile(s, season.number); });
  }

  /* A tile the focus rests on is the season shown; a pointer paging the tiles, or resting on one,
     picks none: a click or OK does. */
  function onTile(s, item, how) {
    clearTimeout(s.rest);
    content(s);
    if (how === 'pointer') return;
    s.rest = setTimeout(TV.safe(function () {
      var list = seasonsOf(s), at = list.indexOf(byNumber(list, item.mmNumber));
      choose(s, item.mmNumber);
      askAhead(s, list[at - 1]);
      askAhead(s, list[at + 1]);
    }), REST_MS);
  }

  function choose(s, number) {
    if (s.season === number) return;
    s.season = number;
    s.drawn = null;
    s.waiting = null;
    s.failedSeason = null;
    var tiles = s.parts.tiles.track.children;
    for (var i = 0; i < tiles.length; i++) tiles[i].classList[tiles[i].mmNumber === number ? 'add' : 'remove']('is-at');
    content(s);
  }

  function okTile(s, number) {
    clearTimeout(s.rest);
    var season = byNumber(seasonsOf(s), number);
    if (!season) return;
    choose(s, number);
    if (here(season)) TV.focus.into(s.parts.eps.track, 'down');
    else if (byNumber(seasonsAsked(s), number)) request(s, [number]);
    else if (season.now) {
      TV.toast(season.name + ': ' + W.season(plain(season.now), !!s.data.admin, s.now).text);
    }
  }

  function dot(text) { return /[.!?…]$/.test(text) ? text : text + '.'; }

  /* How a season that has no episodes here stands, and what OK on its tile does. */
  function seasonSaid(s, season) {
    var n = season.now && plain(season.now);
    if (!n) return 'Not in your library.';
    var row = W.season(n, !!s.data.admin, s.now), said;
    if (n.evicted && row.mark === 'off') said = n.evicted.said;
    else if (n.status === 'not_asked' && !n.refusal && !n.part) said = 'Not here yet.' + (row.text ? ' ' + dot(row.text) : '');
    else said = row.text ? dot(toldOf(s, n, row, row.text)) : '';
    if (n.part && row.mark === 'lost') said += ' ' + W.told(n.part, !!s.data.admin, s.now.outage);
    var count = countOf(season);
    if (count && !/\bepisodes?\b/.test(said)) said += ' ' + episodesSaid(count) + '.';
    if (n.status === 'not_out' && n.asked) said += ' ' + ONCE_OUT;
    var at = TV.focus.current();
    if (at && at === tileOf(s, season.number) && byNumber(seasonsAsked(s), season.number)) {
      said += ' Press OK to ' + (n.evicted || deleted(season) ? 'get it back' : n.status === 'not_out' ? 'get it when it’s out' : 'get it') + '.';
    }
    return said;
  }

  /* What stands under the tiles: the season's episodes, or where it stands. */
  function content(s) {
    if (!s.parts) return;
    var p = s.parts, track = p.eps.track;
    var season = byNumber(seasonsOf(s), s.season);
    var away = Boolean(season) && !here(season);
    hide(p.none, !away);
    hide(p.eps.section, !season || away);
    var old = season ? W.unlisted(season.now, s.now) : '';
    if (p.old.textContent !== old) p.old.textContent = old;
    if (away) {
      var name = season.own || season.name, said = seasonSaid(s, season) + (old ? ' ' + old : '');
      if (p.noneName.textContent !== name) p.noneName.textContent = name;
      if (p.noneSaid.textContent !== said) p.noneSaid.textContent = said;
    }
    if (!season || away) {
      var held = track.contains(TV.focus.current());
      track.textContent = '';
      // An answer still out must not draw cards into the row that is hidden.
      s.drawn = s.waiting = null;
      if (held) TV.focus.to(tileOf(s, s.season) || p.main);
      return;
    }
    var got = s.seasons[season.number];
    if (got && s.drawn === season.number) missingSaid(s, season);
    else if (got) episodes(s, season);
    else if (s.failedSeason !== season.number) readSeason(s, season);
  }

  function seasonPath(s, number) { return 'app/title/' + encodeURIComponent(s.args.ref) + '/season/' + number; }

  function kept(got) { return { episodes: got.episodes || [], missing: got.missing || [] }; }

  function readSeason(s, season) {
    var track = s.parts.eps.track, number = season.number;
    if (s.waiting === number) return;
    // Set first: the focus moved below draws the content again, which must not ask twice.
    s.waiting = number;
    // Cards of this season already drawn stay until the new ones are in.
    if (s.drawn !== number) {
      // Try again, pressed, goes with the words it stood in: the focus goes back to the season's tile.
      var back = track.contains(TV.focus.current());
      track.textContent = '';
      track.appendChild(node('p', 'tvt-wait', 'Loading the episodes…'));
      // The last season's row may have been slid along: the words stand at its start.
      ready(track, 0);
      s.drawn = number;
      if (back) TV.focus.to(tileOf(s, number) || s.parts.main);
    }
    // Asked ahead and still out: that answer draws it.
    if (s.ahead[number]) return;
    var asked = s.ahead;
    TV.api.get(seasonPath(s, number), function (status, got) {
      // An answer to a season asked for twice, the first already in, would redraw it from under the focus.
      if (s.gone || s.ahead !== asked || s.drawn !== number || s.seasons[number]) return;
      s.waiting = null;
      if (status === 200 && got.ok !== false) {
        s.seasons[number] = kept(got);
        episodes(s, season);
        return;
      }
      s.failedSeason = number;
      var held = track.contains(TV.focus.current());
      track.textContent = '';
      // As tall as the episodes would be, so that nothing under it moves.
      var again = retryIn(track.appendChild(node('div', 'tvt-wait')), status === 0 ? TV.api.SILENT : 'Couldn’t load this season.', function () {
        s.failedSeason = null;
        s.drawn = null;
        content(s);
      });
      TV.focus.row(again.parentNode, { onFocus: function (item, at, how) { if (how !== 'pointer') s.page.reach(null); } });
      if (held) TV.focus.to(again);
    });
  }

  /* What is looked for has changed, so what the seasons kept say of their missing episodes is
     old. The season shown is read again, its cards' words changed where they stand. */
  function readAgain(s) {
    var number = s.drawn, had = number !== null && s.seasons[number];
    // An answer still out says how it was before: it is dropped.
    s.ahead = {};
    for (var other in s.seasons) if (other !== String(number) && s.seasons[other].missing.length) delete s.seasons[other];
    if (!had) {
      s.waiting = null;
      content(s);
      return;
    }
    if (!had.missing.length) return;
    TV.api.get(seasonPath(s, number), function (status, got) {
      if (s.gone || status !== 200 || got.ok === false) return;
      s.seasons[number] = kept(got);
      if (s.drawn !== number) return;
      var cards = s.parts.eps.track.children, missing = s.seasons[number].missing;
      for (var i = 0; i < cards.length; i++) {
        for (var j = 0; cards[i].mmEpisode && j < missing.length; j++) {
          if (missing[j].number === cards[i].mmEpisode.number) cards[i].mmEpisode = missing[j];
        }
      }
      missingSaid(s, byNumber(seasonsOf(s), number));
    });
  }

  /* A season beside the one rested on, asked for before the focus comes to it; a failure leaves
     it to be asked again then. */
  function askAhead(s, season) {
    if (!season || !here(season) || s.seasons[season.number] || s.ahead[season.number]) return;
    var asked = s.ahead, number = season.number;
    asked[number] = true;
    TV.api.get(seasonPath(s, number), function (status, got) {
      if (s.gone || s.ahead !== asked || s.seasons[number]) return;
      var waited = s.waiting === number;
      if (status !== 200 || got.ok === false) {
        asked[number] = false;
        // Chosen while it was out: asked again, so that its failure is said where the person is.
        if (waited) { s.waiting = null; content(s); }
        return;
      }
      s.seasons[number] = kept(got);
      // Chosen while it was out and still waiting: it stands in for the ask that was not made.
      // Anything else on screen, a Try again or an episode of another season, is left as it is.
      if (waited) {
        s.waiting = null;
        episodes(s, season);
      }
    });
  }

  /* ── episodes ── */

  function numbered(e) { return typeof e.number === 'number' ? e.number : 1e9; }

  function episodes(s, season) {
    var track = s.parts.eps.track, at = 0, i;
    var held = TV.focus.current();
    // A Try again focused, from an answer that failed before this one, goes with the redraw.
    var back = Boolean(held && track.contains(held)), was = back ? held.mmKey : null;
    var got = s.seasons[season.number];
    var list = got.episodes.map(function (e) { return { number: e.number, here: e }; })
      .concat(got.missing.map(function (e) { return { number: e.number, away: e }; }));
    list.sort(function (a, b) { return numbered(a) - numbered(b); });
    track.textContent = '';
    s.drawn = season.number;
    if (!list.length) track.appendChild(node('p', 'tvt-wait', 'No episodes here yet.'));
    for (i = 0; i < list.length; i++) {
      var made = list[i].here ? episode(s, track, list[i].here) : missing(s, track, season, list[i].away);
      if (list[i].here && list[i].here.key && list[i].here.key === s.next) at = i;
    }
    awayMarks(s, season);
    for (i = 0; was && i < track.children.length; i++) if (track.children[i].mmKey === was) at = i;
    ready(track, at);
    if (list.length) track.mmLast = at;
    if (back) TV.focus.to(list.length ? track.children[at] : tileOf(s, s.season) || s.parts.main);
  }

  function isAwayEpisode(season, number) {
    return Boolean(season && season.now && (season.now.away || []).indexOf(number) >= 0);
  }

  /* The cards of *season* as they stand: one that can't be played just now is dimmed and never
     next up. */
  function awayMarks(s, season) {
    var cards = s.parts.eps.track.children;
    for (var i = 0; i < cards.length; i++) {
      var made = cards[i];
      if (made.mmNumber === undefined) continue;
      var away = isAwayEpisode(season, made.mmNumber);
      made.classList[away ? 'add' : 'remove']('is-away');
      var mark = made.mmPic.querySelector('.tvt-next');
      var next = !away && made.mmPlays === s.next;
      if (next && !mark) made.mmPic.appendChild(node('span', 'tvt-next', 'Next up'));
      else if (!next && mark) made.mmPic.removeChild(mark);
    }
  }

  function episodeName(number) { return number === null || number === undefined ? 'Special' : 'Episode ' + number; }

  function numberOn(pic, number) {
    if (number !== null && number !== undefined) pic.appendChild(node('span', 'tvt-num', number));
  }

  function episode(s, track, ep) {
    var going = ep.state === 'in_progress';
    var name = ep.title || episodeName(ep.number);
    var made = card(track, 'wide', ep.thumb_url, name, name, '', function () {
      if (isAwayEpisode(byNumber(seasonsOf(s), s.season), ep.number)) TV.toast('This can’t be played right now.');
      else if (ep.key) play(s, String(ep.key), going ? (typeof ep.kept_place === 'number' ? ep.kept_place : null) : 0);
    });
    made.mmKey = 'episode ' + ep.number;
    made.mmNumber = ep.number;
    made.mmPlays = ep.key ? String(ep.key) : '';
    TV.rows.standIn(made.mmPic, s.data.title || s.args.title, true);
    numberOn(made.mmPic, ep.number);
    if (ep.watched) made.mmPic.appendChild(node('span', 'tvt-tick'));
    if (going && ep.progress_pct) {
      made.className += ' has-bar';
      var bar = made.mmPic.appendChild(node('span', 'tvt-bar')).appendChild(node('i'));
      move(bar, 'scaleX(' + Math.max(0, Math.min(100, ep.progress_pct)) / 100 + ')');
    }
    return made;
  }

  /* An episode that is not here: where it stands, in its picture's place. */
  function missing(s, track, season, ep) {
    var made = card(track, 'wide', null, '', ep.title || episodeName(ep.number), '', function () {
      // One that is held and does not play is here already: why is said, as on its card.
      // Its episode as last read.
      var why = made.mmEpisode.why;
      TV.toast(why ? why + '.' : 'That one isn’t here yet.');
    });
    made.className += ' is-miss';
    made.mmKey = 'episode ' + ep.number;
    made.mmEpisode = ep;
    made.mmSaid = made.mmPic.appendChild(node('span', 'tvt-miss', W.episode(ep, season.now || {}, s.now)));
    numberOn(made.mmPic, ep.number);
    return made;
  }

  function missingSaid(s, season) {
    awayMarks(s, season);
    var cards = s.parts.eps.track.children;
    for (var i = 0; i < cards.length; i++) {
      if (!cards[i].mmEpisode) continue;
      var said = W.episode(cards[i].mmEpisode, season.now || {}, s.now);
      if (cards[i].mmSaid.textContent !== said) cards[i].mmSaid.textContent = said;
    }
  }

  /* ── cast ── */

  function cast(s, people) {
    var faces = [], i;
    for (i = 0; i < people.length && faces.length < 20; i++) if (people[i].person_id && people[i].name) faces.push(people[i]);
    var key = faces.map(function (who) { return who.person_id; }).join(' ');
    if (key === s.castKey) return;
    s.castKey = key;
    if (s.parts.cast) s.parts.low.removeChild(s.parts.cast);
    s.parts.cast = null;
    if (!faces.length) return;
    var row = strip(s.page, s.parts.low, 'Cast', 'is-cast', { onFocus: function () { content(s); } });
    s.parts.cast = row.section;
    // Down from a lone wide button would otherwise land on the face nearest its centre, the second.
    row.track.mmRow.entry = function () { return row.track.querySelector('[data-f]'); };
    for (i = 0; i < faces.length; i++) face(row.track, faces[i]);
    ready(row.track, 0);
  }

  function face(track, who) {
    var made = card(track, 'face', who.profile || who.profile_url, window.MMTV.initials(who.name, 2), who.name, who.character, function () {
      TV.screen.push('person', { id: who.person_id, name: who.name });
    });
    made.mmKey = 'person ' + who.person_id;
    return made;
  }

  /* ── asking ── */

  /* A season an admin deleted, which only a press that says so brings back. */
  function deleted(season) { return season.now.refusal === 'removed'; }

  /* The season's standing *n* as its words are made of it: one an admin deleted reads as any other. */
  function plain(n) {
    if (n.refusal !== 'removed') return n;
    var out = {};
    for (var key in n) if (n.hasOwnProperty(key)) out[key] = n[key];
    out.refusal = null;
    return out;
  }

  /* A panel of the seasons that may be asked for, ticked, with the focus on the list. A long show is
     ticked at its first season alone, and none that an admin deleted is. One season is asked for at
     once. */
  function askMore(s) {
    var can = seasonsAsked(s);
    if (!can.length) return;
    if (can.length === 1) { request(s, [can[0].number]); return; }
    var kept = can.filter(function (season) { return !deleted(season); });
    var out = kept.filter(function (season) { return season.now.status !== 'not_out'; });
    var chosen = (out.length > 5 ? [out[0]] : kept).map(function (season) { return season.number; });
    var dim = node('div', 'tvx-dim');
    var box = dim.appendChild(node('div', 'tvt-pn'));
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.appendChild(node('h2', '', s.data.in_library ? 'Get more' : 'Get it'));
    box.appendChild(node('p', '', s.data.title));
    var list = box.appendChild(node('div', 'tvt-vp')).appendChild(node('div', 'tvt-list'));
    var above = 0;
    TV.focus.row(list, {
      vertical: true,
      onFocus: function (item, at, how) {
        // A list moved under a pointer would bring another row under it.
        if (how === 'pointer') return;
        above = Math.max(0, Math.min(can.length - ROWS, Math.max(at - (ROWS - 2), Math.min(above, at - 1))));
        move(list, 'translateY(' + -above * ROW + 'px)');
      },
    });
    var go = TV.focus.row(box.appendChild(node('div', 'tvt-go')));
    var ask = null;
    // All of a show not followed yet is asked for whole, so that later seasons come too.
    var whole = function () { return !s.now.tracked && chosen.length === can.length; };
    var count = function () {
      ask.textContent = !chosen.length ? 'Choose at least one' : whole() ? 'Get the whole show'
        : 'Get ' + (chosen.length === 1 ? byNumber(can, chosen[0]).name : plural(chosen.length, 'season', 'seasons'));
      ask.classList[chosen.length ? 'remove' : 'add']('is-off');
      ask.setAttribute('aria-disabled', chosen.length ? 'false' : 'true');
    };
    // Pressed, a row is `this`.
    var toggle = function () {
      var at = chosen.indexOf(this.mmNumber);
      if (at >= 0) chosen.splice(at, 1); else chosen.push(this.mmNumber);
      this.setAttribute('aria-checked', at >= 0 ? 'false' : 'true');
      count();
    };
    for (var i = 0; i < can.length; i++) {
      var season = can[i];
      var row = list.appendChild(node('button', 'tvt-k'));
      row.setAttribute('type', 'button');
      row.setAttribute('data-f', '');
      row.setAttribute('role', 'checkbox');
      row.setAttribute('aria-checked', chosen.indexOf(season.number) >= 0 ? 'true' : 'false');
      row.appendChild(node('i', '', '✓'));
      row.appendChild(node('span', '', season.name));
      row.appendChild(node('small', '', season.now.status === 'not_out' ? W.season(plain(season.now), !!s.data.admin, s.now).text
        : countOf(season) ? episodesSaid(countOf(season)) : ''));
      row.mmNumber = season.number;
      row.onclick = TV.safe(toggle);
    }
    ask = go.appendChild(node('button', 'tvx-btn'));
    ask.setAttribute('type', 'button');
    ask.setAttribute('data-f', '');
    ask.onclick = TV.safe(function () {
      if (!chosen.length) return;
      var numbers = whole() ? null : chosen.slice().sort(function (a, b) { return a - b; });
      TV.close(function () { request(s, numbers); });
    });
    count();
    TV.layer(dim, { focus: 0 });
  }

  /* 'Season 3', 'Seasons 2 and 3', 'Seasons 1, 2 and 3'. */
  function who(numbers) {
    if (numbers.length === 1) return 'Season ' + numbers[0];
    return 'Seasons ' + numbers.slice(0, -1).join(', ') + ' and ' + numbers[numbers.length - 1];
  }

  /* What app/request is sent for the film, or for the seasons `numbers` of the show (null for all
     of it); null when the title says too little to ask for it. */
  function requestBody(s, numbers) {
    var d = s.data, download = d.download || {};
    var source = (numbers ? d.seasons_request || download.request : download.request || d.seasons_request) || {};
    var given = source.body || {};
    var body = {
      media_type: given.media_type || (d.kind === 'movie' ? 'movie' : 'tv'),
      tmdb_id: given.tmdb_id || download.tmdb_id,
      title: String(given.title || d.title || '').slice(0, 256),
    };
    if (numbers) {
      body.search_seasons = numbers;
      // A show not followed yet is followed for these, and for those the library holds.
      if (!s.now.tracked) {
        body.monitored_seasons = numbers.concat((d.seasons || []).filter(function (season) {
          return season.in_library && season.number && numbers.indexOf(season.number) < 0;
        }).map(function (season) { return season.number; }));
      }
    }
    return body.tmdb_id ? body : null;
  }

  /* One press sent: nothing asked before it counts, and how the title stands is read once it is
     answered. `said(status, got)` gives {words, ok} of the answer, null where nothing is said. */
  function send(s, path, body, said) {
    if (s.asking) return;
    s.asking = true;
    s.refused = null;
    s.turn++;
    s.presses++;
    clearTimeout(s.tick);
    paint(s);
    TV.api.post(path, body, function (status, got) {
      s.asking = false;
      s.presses--;
      s.pressedAt = Date.now();
      s.starts = 0;
      var told = said(status, got);
      if (told && told.ok) {
        // Until how it stands is read, its button still says what was just pressed.
        deafen(s);
        if (told.words) TV.toast(told.words);
      } else if (told && s.parts) {
        // Said under the title, with its button as it was.
        var again = s.main.mode === 'get' && status !== 429 && got.retry !== false ? ' Press OK to try again.' : '';
        s.refused = { text: dot(told.words) + again, mode: W.stand(s.data, s.now, !!s.data.admin).mode };
      }
      if (s.gone) return;
      paint(s);
      readNow(s);
    });
  }

  /* Home's Downloads row is old after this press. */
  function homeDue(s, got) { if (TV.homeDue) TV.homeDue(refsOf(s), got); }

  function request(s, numbers) {
    if (s.now.setup) { TV.toast(s.now.setup); return; }
    var body = requestBody(s, numbers);
    if (!body) { TV.toast('It can’t be asked for just now.'); return; }
    var title = s.data.title + (numbers ? ' · ' + who(numbers) : '');
    send(s, 'app/request', body, function (status, got) {
      var told = askedOf(status, got, title);
      if (told && told.ok) homeDue(s, true);
      return told;
    });
  }

  /* An evicted film comes back by Re-download, which anyone may press. */
  function again(s) {
    if (s.now.setup) { TV.toast(s.now.setup); return; }
    var asked = s.now.evicted && s.now.evicted.request, body = asked && asked.body;
    if (!body || !body.tmdb_id) { TV.toast('It can’t be asked for just now.'); return; }
    send(s, 'app/redownload', { title: String(body.title || s.data.title || '').slice(0, 256), tmdb_id: body.tmdb_id }, function (status, got) {
      if (status === 200 && got.ok !== false) {
        homeDue(s, true);
        return { words: got.setup || '', ok: true };
      }
      if (status === 409 && NO_VIEWER[got.error]) return null;
      var told = got.setup || (typeof got.message === 'string' && got.message.length < 200 ? got.message : '');
      return { words: status === 0 ? TV.api.SILENT : told || (status === 429 ? 'Too many tries. Wait a moment.' : 'Couldn’t get it. Try again.') };
    });
  }

  /* Gets again what can't be played while its disk is away, by the request the title carries. */
  function getAway(s, again) {
    if (s.now.setup) { TV.toast(s.now.setup); return; }
    send(s, again.url.replace('/api/watch/', 'app/'), again.body, function (status, got) {
      if (status === 409 && NO_VIEWER[got.error]) return null;
      if (status === 200 && got.ok !== false) {
        if (!s.gone) readAgain(s);
        homeDue(s, true);
        // Said where there was less to get than was asked.
        return { words: got.setup || (got.back || got.joined ? got.message : ''), ok: true };
      }
      var told = got.setup || (typeof got.message === 'string' && got.message.length < 200 ? got.message : '');
      return { words: status === 0 ? TV.api.SILENT : told || (status === 429 ? 'Too many tries. Wait a moment.' : 'Couldn’t get it. Try again.') };
    });
  }

  /* Takes back this person's own request of the title. */
  function stop(s) {
    if (Date.now() < s.deafTill) return;
    send(s, 'app/stop', { key: s.now.stop }, function (status, got) {
      if (status === 200 && got.ok !== false) {
        if (!s.gone) readAgain(s);
        homeDue(s, false);
        return { words: got.outcome === 'shared' ? SHARED : '', ok: true };
      }
      if (status === 409 && NO_VIEWER[got.error]) return null;
      return { words: status === 0 ? TV.api.SILENT : got.message || 'Couldn’t stop it. Try again.' };
    });
  }

  /* Another copy of the film's file, asked for on the route a failed play uses. */
  function askCopy(s) {
    var key = s.playGo.key;
    TV.dialog({
      title: 'Wrong film or language?',
      text: 'The file you have stays until the new one is checked.',
      buttons: [{ label: 'Get another copy', go: function () {
        send(s, copyPath(key), {}, function (status, got) {
          if (status === 409 && NO_VIEWER[got.error]) return null;
          if (status !== 200) return { words: status === 0 ? TV.api.SILENT : got.message || 'Couldn’t start it. Nothing changed. Try again in a moment.' };
          var under = Boolean(SWAPPING[got.step]);
          s.swap = under ? got : null;
          s.swapKey = key;
          return { words: under ? SWAPPING.looking : swapSaid(got), ok: true };
        });
      } }, { label: 'Back' }],
    });
  }

  function waitSaid(seconds) {
    if (seconds > 1 && seconds < 60) return seconds + ' seconds';
    return seconds > 60 ? Math.ceil(seconds / 60) + ' minutes' : 'a minute';
  }

  /* What came of a request: words for the person, and whether the server took it. */
  function askedOf(status, got, title) {
    var sentence = typeof got.message === 'string' && got.message.length < 200 ? got.message : '';
    var outcome = got.outcome;
    if (status === 409 && NO_VIEWER[got.error]) return null;
    if (got.setup) return { words: got.setup, ok: true };
    if (status === 200) {
      // Its button and its line say that it is asked for.
      return { words: sentence || (outcome === 'already_asked' ? title + ' was asked for already.' : ''), ok: true };
    }
    if (outcome === 'already_downloading') return { words: title + ' is downloading already.', ok: true };
    if (outcome === 'already_asked' || (!outcome && (status === 409 || (status === 429 && got.duplicate)))) {
      return { words: title + ' was asked for already.', ok: true };
    }
    // The TV's own limit says when in Retry-After alone; the server's other refusals say it in words.
    if (status === 429) return { words: sentence || 'Too many requests from this TV. Try again in ' + waitSaid(got.retry_after) + '.' };
    if (status === 0) return { words: TV.api.SILENT };
    return { words: sentence ? 'Not asked for: ' + sentence : 'Couldn’t ask for it.' };
  }

  TV.screen.add('title', {
    draw: draw,
    leave: leave,
    key: function (what) {
      var s = top();
      if (!s || !s.playGo || (what !== 'play' && what !== 'playpause')) return false;
      play(s, s.playGo.key, s.playGo.at);
      return true;
    },
  });

  // Back from standby, the screen on top is read at once.
  document.addEventListener('visibilitychange', TV.safe(function () {
    var s = top();
    if (s && !document.hidden) readNow(s);
  }), false);

  /* As a film ends, the title beneath shows where it got to. */
  if (window.MMTV && window.MMTV.onPlayEnd) {
    window.MMTV.onPlayEnd(TV.safe(function () {
      var s = top();
      if (s && s.data && TV.screen.top() === 'title' && !unplaced() && s.el.contains(TV.focus.current())) load(s, true);
    }));
  }
})();
