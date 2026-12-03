/**
 * The TV app's title screen: a film or a show, its seasons and episodes, Play, Keep and Request,
 * and its cast, a face opening the person (person.js).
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
  var VIEW_TOP = 150;         // under the top bar
  var VIEW_BOTTOM = 1026;     // above the overscan margin
  var EDGE = 1728;            // a row's width inside the 96 px margins
  var BIG_LINE = 120;         // taller than one line of an 84 px name (94 px), short of two (181)
  var BUSY_MS = 8000;         // a play asked for holds its buttons this long, while the player comes
  var RETRY_MS = 800;         // a Try again shows it is asking at least this long
  var KEEP_DAYS = [7, 30, 90];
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
    move(track, 'translateX(' + x + 'px)');
  }

  /* The pictures of the cards near `at`; the rest wait, so a long row costs a weak TV little. */
  function wake(track, at) {
    var cards = track.children;
    for (var i = Math.max(0, at - LIVE); i < cards.length && i <= at + LIVE; i++) {
      if (cards[i].mmSrc) {
        show(cards[i].mmPic, cards[i].mmSrc);
        cards[i].mmSrc = null;
      }
    }
  }

  /* A row of cards under `heading`, on `page`: {section, track}. `fill(track)` adds the cards. */
  function strip(page, parent, heading, className) {
    var section = parent.appendChild(node('section', 'tvt-sec' + (className ? ' ' + className : '')));
    if (heading) section.appendChild(node('h2', 'tvt-h', heading));
    var holder = section.appendChild(node('div', 'tvt-strip'));
    var track = holder.appendChild(node('div', 'tvt-track'));
    track.mmPager = TV.rows.pager(holder, track, function () { return measure(track); }, function (first, whole) {
      wake(track, first + Math.floor(whole / 2));
    });
    TV.focus.row(track, {
      onFocus: function (item, at, how) {
        // A page moved under a pointer would bring another row under it.
        if (how !== 'pointer') page.reach(section);
        slide(track, item, how);
        wake(track, at);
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
    var look = track.style;
    look.webkitTransition = look.transition = 'none';
    track.mmPager.shift(0);
    move(track, 'translateX(0px)');
    if (at > 0 && track.children[at]) {
      track.mmLast = at;
      slide(track, track.children[at], 'key');
    } else {
      track.mmLast = -1;
    }
    void track.offsetWidth;
    look.webkitTransition = look.transition = '';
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
    var s = { el: el, args: args || {}, gone: false, data: null, seasons: {} };
    el.mmTitle = s;
    titles.push(s);
    open(s);
  }

  function leave(el) {
    var s = el.mmTitle;
    s.gone = true;
    clearTimeout(s.rest);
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
    if (ok) {
      s.args.ref = HELD.test(held) && held === got.ref ? held : ref;
      fill(s, got);
      return;
    }
    // The library's title failing, the title opens as it was listed.
    if (listed) { fill(s, listed); return; }
    if (quiet) return;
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
      key: String(key), resume: resume, label: p.label || (resume ? 'Resume' : 'Play'),
      left: p.minutes_left ? '· ' + minutes(p.minutes_left) + ' left' : '',
    };
  }

  function fill(s, d) {
    var refresh = Boolean(s.data) && !unplaced() && s.el.contains(TV.focus.current());
    // Drawn again, the focus goes back to what it was on, found by what it is: a button may have come before it.
    var key = refresh ? TV.focus.current().mmKey : null, place = refresh ? TV.focus.place() : -1;
    s.data = d;
    s.seasons = {};
    s.ahead = {};
    s.waiting = null;
    s.leaving = d.kind === 'show' ? (d.leaving_seasons || []).slice() : d.leaving ? [d.leaving] : [];
    s.go = playOf(d);
    s.next = d.kind === 'show' && s.go ? s.go.key : null;
    s.el.textContent = '';

    var art = s.el.appendChild(node('div', 'tvt-art'));
    var backdrop = usable(d.backdrop_url) || usable(d.poster_url);
    TV.rows.standIn(art, d.title || s.args.title, d.kind === 'show');
    if (backdrop) show(art, backdrop);
    else art.classList.add('is-none');
    s.page = new Page(s.el);

    var head = s.page.node.appendChild(node('div', 'tvt-head is-set'));
    var kick = kickOf(d.kind);
    head.appendChild(node('div', 'tvt-kick', d.in_library ? kick : kick + ' · Not in your library'));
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
    if (d.kind === 'show' && shown.length) seasons(s, low, shown, d);
    cast(s, low, d.cast || []);
    // The head rises only where it moves, between the top and the foot; drawn again in place it stays still.
    var bare = !low.firstChild;
    s.page.node.className += (bare ? ' is-bare' : '') + (bare !== s.bare ? ' is-rise' : '');
    s.bare = bare;
    actions(s);

    var same = key ? keyed(s.el, key) : null;
    if (same) TV.focus.to(same);
    else if (refresh && place >= 0) TV.focus.settle(place);
    else if (unplaced() && titles[titles.length - 1] === s && TV.screen.top() === 'title') {
      var first = s.el.querySelector('[data-f]');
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

  /* ── the buttons: play, request, keep ── */

  /* The title's buttons, drawn again; `undone`, the Keep button a keep was made from, takes the focus to its Undo if the focus is still on it. */
  function actions(s, undone) {
    var d = s.data, row = s.btns;
    var was = indexIn(row, TV.focus.current());
    row.textContent = '';
    if (s.go) {
      var go = s.go;
      button(row, go.label, go.left, function () { play(s, go.key, null); }, 'is-pri');
      if (go.resume) button(row, 'Start over', '', function () { play(s, go.key, 0); });
    } else if (d.in_library && d.plex_error === 'unreachable') {
      // Only Plex not answering can change by asking again.
      button(row, 'Try again', '', function () { retry(s, this); }, 'is-pri');
    }
    var picks = pickable(s);
    var flight = !d.in_library && d.download && d.download.state;
    // A show whose seasons are all on their way has nothing to press: its state stands in the row,
    // so that the focus starts on the buttons and not on a face of the cast.
    var coming = !s.go && !flight && !picks.length ? seasonsComing(d) : '';
    if (s.asked || flight || coming) {
      // It takes the focus, so that a button it stands for leaves the focus on the row.
      row.appendChild(node('span', 'tvt-state', s.asked || (flight ? stateOf(d.download) : coming))).setAttribute('data-f', '');
    } else if (picks.length) {
      button(row, d.in_library ? 'Download seasons' : 'Request', '', function () { pickSeasons(s); }, s.go ? '' : 'is-pri');
    } else if (!d.in_library && d.download && d.kind === 'movie') {
      button(row, 'Request', '', function () { askFilm(s); }, 'is-pri');
    }
    var going = leavingNow(s);
    if (going) button(row, going.season !== undefined && going.season !== null ? 'Keep season ' + going.season : 'Keep', '', function () { keep(s); });
    var undo = s.undo ? button(row, s.undo.season !== undefined && s.undo.season !== null ? 'Undo keep season ' + s.undo.season : 'Undo keep', '', function () { unkeep(s); }) : null;
    s.note.textContent = noteOf(s) || (s.asked || flight || coming ? '' : untabbedComing(d));
    if (was >= 0) {
      var items = row.querySelectorAll('[data-f]');
      // Where Keep stood, the Keep of another season may stand now: a second OK would keep it too.
      var onKeep = undone && (TV.focus.current() === undone.el || (!row.contains(undone.el) && was === undone.at));
      var then = onKeep ? undo || items[0] : items.length ? items[Math.min(was, items.length - 1)] : s.el.querySelector('[data-f]');
      if (then) TV.focus.to(then);
    }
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

  /* What the first of a show's seasons on its way is doing, or '' where none is. */
  function seasonsComing(d) {
    var all = d.kind === 'show' ? (d.seasons || []).concat(d.more_seasons || []) : [];
    for (var i = 0; i < all.length; i++) if (COMING[all[i].status]) return STATES[all[i].status];
    return '';
  }

  function seasonName(season) { return season.name || (season.number ? 'Season ' + season.number : 'Specials'); }

  /* The first season on its way that has no tab to say so, as 'Season 3 · Downloading'; or ''. */
  function untabbedComing(d) {
    var listed = d.seasons || [], keyed = 0;
    for (var k = 0; k < listed.length; k++) if (listed[k].key) keyed++;
    var all = d.kind === 'show' ? listed.concat(d.more_seasons || []) : [];
    for (var i = 0; i < all.length; i++) {
      // A show of one season has no tabs, only its heading.
      var tabbed = keyed > 1 && i < listed.length && all[i].key;
      if (COMING[all[i].status] && !tabbed) return seasonName(all[i]) + ' · ' + STATES[all[i].status];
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
    var d = s.data, going = leavingShown(s);
    if (!s.go && d.in_library && d.plex_error) return PLEX_SAYS[d.plex_error] || PLEX_SAYS.unreachable;
    var kept = s.kept ? (s.kept.season !== undefined && s.kept.season !== null ? 'Season ' + s.kept.season + ' kept' : 'Kept') + ' for ' + s.kept.days + ' days' : '';
    if (!going || going.days === undefined || going.days === null) return kept;
    var when = going.days <= 0 ? 'today' : going.days === 1 ? 'tomorrow' : 'in ' + going.days + ' days';
    var warn = going.season !== undefined && going.season !== null ? 'Season ' + going.season + ' leaves ' + when : 'Leaving ' + when;
    return kept ? kept + ' · ' + warn : warn;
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

  /* A show's seasons as tabs over its episodes; one season alone needs no tab, only its heading. */
  function seasons(s, low, shown, d) {
    s.tabs = null;
    s.season = null;
    var picked = shown[0], at = 0;
    for (var i = 0; i < shown.length; i++) if (shown[i].selected) { picked = shown[i]; at = i; }
    if (shown.length > 1) tabsOf(s, low, shown, at);
    s.eps = strip(s.page, low, '', 'is-eps');
    s.seasons[picked.number] = d.episodes || [];
    choose(s, picked);
  }

  function tabsOf(s, low, shown, at) {
    var holder = low.appendChild(node('section', 'tvt-sec is-tabs')).appendChild(node('div', 'tvt-strip'));
    var tabs = TV.focus.row(holder.appendChild(node('div', 'tvt-track tvt-tabs')), {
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
      var coming = COMING[shown[i].status] ? ' · ' + STATES[shown[i].status] : '';
      var tab = button(tabs, seasonName(shown[i]) + coming, '', chooser(s, shown[i]), shown[i].watched ? 'tvt-tab is-seen' : 'tvt-tab');
      tab.mmNumber = shown[i].number;
      tab.mmKey = 'season ' + shown[i].number;
    }
    // A pointer pages the tabs as it does a row of cards.
    tabs.mmPager = TV.rows.pager(holder, tabs, function () { return spread(tabs); }, function () {});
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
    else askSeason(s, season);
    actions(s);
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
      if (ep.key) play(s, String(ep.key), going ? null : 0);
    });
    made.mmKey = 'episode ' + ep.key;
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

  /* ── request ── */

  function pickable(s) {
    var d = s.data, out = [];
    if (s.asked || (!d.seasons_request && !d.download) || d.kind !== 'show') return out;
    var all = (d.seasons || []).concat(d.more_seasons || []);
    for (var i = 0; i < all.length; i++) {
      var one = all[i];
      var open = !d.in_library && d.download && (one.status === null || one.status === undefined) && !one.in_library;
      if (one.askable === true || open) out.push(one);
    }
    return out;
  }

  /* What app/request is sent; null when the title says too little to ask for it. */
  function requestBody(d, numbers) {
    var source = (numbers && d.seasons_request) || (d.download && d.download.request) || {};
    var given = source.body || {};
    var body = {
      media_type: given.media_type || (d.kind === 'movie' ? 'movie' : 'tv'),
      tmdb_id: given.tmdb_id || (d.download && d.download.tmdb_id),
      title: String(given.title || d.title || '').slice(0, 256),
    };
    if (numbers) {
      body.search_seasons = numbers;
      if (!d.in_library) body.monitored_seasons = numbers;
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

  function pickSeasons(s) {
    var list = pickable(s), chosen = [];
    if (!list.length) return;
    var dim = node('div', 'tvx-dim');
    var box = dim.appendChild(node('div', 'tvx-dlg tvt-pick'));
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.appendChild(node('h2', '', s.data.in_library ? 'Download seasons' : 'Request ' + s.data.title));
    box.appendChild(node('p', '', 'Choose the seasons to ask for.'));
    var chips = TV.focus.row(box.appendChild(node('div', 'tvt-chips')));
    var buttons = TV.focus.row(box.appendChild(node('div', 'tvx-btns')));
    var ask = null;
    var count = function () {
      ask.textContent = chosen.length ? 'Ask for ' + plural(chosen.length, 'season', 'seasons') : 'Choose a season';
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
      button(chips, seasonName(list[i]), '', toggle, 'tvt-chip is-on').mmNumber = list[i].number;
      chosen.push(list[i].number);
    }
    ask = button(buttons, '', '', function () {
      if (!chosen.length) return;
      var numbers = chosen.slice().sort(function (a, b) { return a - b; });
      TV.close(function () { request(s, numbers); });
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

  /* What came of a request: words for the person, and what the title is now, where it changed. */
  function askedOf(status, got, title) {
    var sentence = typeof got.message === 'string' && got.message.length < 200 ? got.message : '';
    var outcome = got.outcome;
    if (status === 409 && NO_VIEWER[got.error]) return null;
    if (status === 200 && outcome === 'already_asked') return { state: 'Already asked for', words: sentence || title + ' was asked for already.' };
    if (status === 200) return { state: 'Asked for', words: sentence || title + ' is asked for. It shows in Downloads on Home.' };
    if (outcome === 'season_leaving') return { words: 'That season is about to be deleted. Keep it first, then ask for it.' };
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

  /* ── keep ── */

  /* What is leaving, as said under the title: the leaving season shown, or the first; the film. */
  function leavingShown(s) {
    for (var i = 0; i < s.leaving.length; i++) if (s.leaving[i].season === s.season) return s.leaving[i];
    return s.leaving[0] || null;
  }

  /* What a Keep keeps now. */
  function leavingNow(s) {
    return s.data.keep_allowed ? leavingShown(s) : null;
  }

  function keep(s) {
    var item = leavingNow(s);
    if (!item || !item.keep_id || s.keeping) return;
    var pressed = { el: TV.focus.current() };
    pressed.at = indexIn(s.btns, pressed.el);
    var buttons = [];
    for (var i = 0; i < KEEP_DAYS.length; i++) buttons.push({ label: KEEP_DAYS[i] + ' days', go: keepFor(s, item, KEEP_DAYS[i], pressed) });
    buttons.push({ label: 'Cancel' });
    var what = item.season !== undefined && item.season !== null ? 'season ' + item.season + ' of ' + s.data.title : s.data.title;
    TV.dialog({ title: 'Keep ' + what + '?', text: 'It is not cleaned up for as long as you choose.', buttons: buttons, focus: 1 });
  }

  function keepFor(s, item, days, pressed) {
    return function () {
      if (s.keeping) return;
      s.keeping = true;
      TV.api.post('app/keep', { media_item_id: item.keep_id, days: days }, function (status, got) {
        s.keeping = false;
        if (status === 409 && NO_VIEWER[got.error]) return;
        if (status === 200) {
          for (var i = s.leaving.length - 1; i >= 0; i--) if (s.leaving[i] === item) s.leaving.splice(i, 1);
          s.undo = got.undo ? item : null;
          s.kept = { season: item.season, days: days };
          // The title's note says so where it is still on screen.
          if (s.gone) TV.toast('Kept for ' + days + ' days.'); else actions(s, pressed);
          return;
        }
        TV.toast(status === 409 ? 'It was kept already.' : status === 404 ? 'It is not leaving any more.'
          : status === 429 ? 'Too many tries. Wait a moment.' : status === 0 ? OFFLINE : 'Couldn’t keep it. Try again.');
      });
    };
  }

  function unkeep(s) {
    var item = s.undo;
    if (!item || s.keeping) return;
    s.keeping = true;
    TV.api.post('app/unkeep', { media_item_id: item.keep_id }, function (status, got) {
      s.keeping = false;
      if (status === 409 && NO_VIEWER[got.error]) return;
      if (status === 200) {
        s.undo = null;
        s.kept = null;
        s.leaving.unshift(item);
        TV.toast('No longer kept.');
      } else if (status === 409) {
        s.undo = null;
        TV.toast('It can no longer be undone.');
      } else {
        TV.toast(status === 0 ? OFFLINE : 'Couldn’t undo it. Try again.');
      }
      if (!s.gone) actions(s);
    });
  }

  TV.screen.add('title', {
    draw: draw,
    leave: leave,
    key: function (what) {
      var s = titles[titles.length - 1];
      if (!s || !s.go || (what !== 'play' && what !== 'playpause')) return false;
      play(s, s.go.key, null);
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
