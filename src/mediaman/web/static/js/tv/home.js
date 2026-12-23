/**
 * The TV app's Home: a hero that follows the focus, over the rows of app/home.
 *
 * Continue watching has 16:9 cards with their progress; every other row has posters (rows.js).
 * The hero changes once the focus has rested on a card for HERO_REST_MS, cross-fading its picture:
 * the card's backdrop across the screen, or else its poster over a wash of its colours. A row the
 * server marks pending (it was late) is fetched from app/row and put in its place as it comes.
 * OK on a card opens its title screen; Play on a card in the library plays it on this TV. A row
 * that is not well formed is left out, never Home with it. After IDLE_MS with nothing pressed,
 * Home dims and drifts a little each DRIFT_MS against burn-in, as tv.js's own screens do; the
 * first press only wakes it. As a film ends or is stopped, and every few minutes while Home is
 * left alone, the rows are read again and taken in where they are, the focus left on its card; after
 * a film, before Home shows again. Back on Home after a Get or a Stop, the Downloads row is read.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var HERO_REST_MS = 300;
  var FADE_MS = 300;             // as long as the hero's cross-fade in tv-rows.css
  var IDLE_MS = 600000;
  var DRIFT_MS = 60000;
  var NEAR = 2;                  // rows either side of the focus whose pictures are kept
  var SLIDE_MS = 250;            // as long as tv-rows.css's slide of the rows
  // Stage lines, as tv-rows.css draws them: the first row's top, and where a lower row comes to.
  var FIRST_LINE = 510, TOP_LINE = 170, STAGE_HEIGHT = 1080;
  var KIND = { movie: 'Film', show: 'Show' };
  var LOOKS = ['tv-rest', 'tv-d1', 'tv-d2', 'tv-d3'];
  var NO_VIEWER = { viewer_gone: 1, no_viewer: 1 };
  var BUSY_MS = 8000;            // a title asked to play is not asked for again this long, while the player comes
  var MOVES = { left: 1, right: 1, up: 1, down: 1 };
  // After a film, Home is read once it has had READ_AFTER_MS to save where the film got to, and once
  // more after AGAIN_MS.
  var READ_AFTER_MS = 1000, AGAIN_MS = 6000;
  // Home open this long is read again, once nothing has been pressed for STILL_MS.
  var FRESH_MS = 180000, STILL_MS = 30000;

  var home = null;               // the Home on the screen, while there is one
  // After a Get or a Stop, until Home reads its Downloads row: the refs of each title got.
  var due = null;

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }
  function move(node, how) { node.style.webkitTransform = node.style.transform = how; }
  var raf = window.requestAnimationFrame || window.webkitRequestAnimationFrame || function (fn) { return setTimeout(fn, 16); };

  /* ── the hero ── */

  /* `still`: the same title, drawn again where it is, with no move. */
  function heroText(h, card, kick, still) {
    var text = h.text;
    text.textContent = '';
    if (kick) {
      var shared = TV.rows.withMark(card, 'tvh-with');
      var line = text.appendChild(element('div', 'tvh-kick', kick));
      if (shared) line.appendChild(shared);
    }
    text.appendChild(element('h1', 'tvh-title', String(card.title || '')));
    var meta = text.appendChild(element('div', 'tvh-meta'));
    var bits = [card.year, KIND[card.kind], TV.rows.coming(card)];
    for (var i = 0; i < bits.length; i++) if (bits[i]) meta.appendChild(element('span', '', String(bits[i])));
    if (typeof card.progress === 'number' && card.progress > 0) {
      text.appendChild(element('div', 'tvh-bar')).appendChild(element('i')).style.width = Math.round(Math.min(1, card.progress) * 100) + '%';
    }
    if (still) return;
    // The words rise in again, as the picture fades.
    text.className = 'tvh-txt';
    void text.offsetWidth;
    text.className = 'tvh-txt is-swap';
  }

  /* A soft wash of the poster's colours behind it: drawn tiny and stretched, which costs no blur. */
  function wash(canvas, img) {
    var paint = canvas.getContext && canvas.getContext('2d');
    if (!paint) return;
    try { paint.drawImage(img, 0, 0, canvas.width, canvas.height); } catch (e) { /* It stays dark. */ }
  }

  /* A picture in `layer`; `loaded` once it is there and decoded, `broken` where it never will be. */
  function picture(layer, className, src, loaded, broken) {
    var img = layer.appendChild(element('img', className)), done = false;
    function came() {
      if (done) return;
      done = true;
      var go = TV.safe(function () { loaded(img); });
      // Decoded off the main thread first, so that the cross-fade does not stall on it.
      if (img.decode) img.decode().then(go, go);
      else go();
    }
    img.alt = '';
    img.onload = TV.safe(came);
    img.onerror = TV.safe(function () {
      if (done) return;
      done = true;
      if (img.parentNode) layer.removeChild(img);
      broken();
    });
    img.src = String(src);
    if (img.complete && img.naturalWidth) came();
  }

  /* `came()` once its picture is in, or is known not to come. */
  function heroArt(h, card, came) {
    var layer = element('div', 'tvh-art is-new');
    var shown = false;
    function show() {
      if (shown || h.gone) return;
      // The focus has rested on another card since: this one's picture never shows under its words.
      if (!ofHero(h, card)) { if (layer.parentNode) layer.parentNode.removeChild(layer); return; }
      shown = true;
      raf(TV.safe(function () {
        layer.className = 'tvh-art';
        var old = h.art.children;
        for (var i = old.length - 1; i >= 0; i--) {
          if (old[i] === layer || old[i].className === 'tvh-art is-old') continue;
          var gone = old[i];
          gone.className = 'tvh-art is-old';
          setTimeout(function (node) { return function () { if (node.parentNode) node.parentNode.removeChild(node); }; }(gone), FADE_MS);
        }
      }));
    }
    function done() { show(); came(); }
    /* With no picture to show, the hero stands in on purpose: a wash in the title's tint, and a
       poster of it where the poster goes. */
    function none() {
      var isShow = card.kind === 'show';
      layer.setAttribute('data-noart', '');
      TV.rows.standIn(layer, card.title, isShow);
      TV.rows.standIn(layer.appendChild(element('span', 'tvh-poster tvh-blank is-none')), card.title, isShow);
      done();
    }
    function poster() {
      if (!card.poster) { none(); return; }
      var canvas = layer.appendChild(element('canvas', 'tvh-wash'));
      canvas.width = 32;
      canvas.height = 18;
      picture(layer, 'tvh-poster', card.poster, function (img) { wash(canvas, img); done(); }, none);
    }
    h.art.appendChild(layer);
    if (card.backdrop) picture(layer, 'tvh-back', card.backdrop, done, poster);
    else poster();
    // A slow picture does not hold up the words: the old one fades all the same.
    if (!shown) setTimeout(TV.safe(show), FADE_MS * 3);
  }

  /* The backdrop of the next card the way the focus went along its row, or to the right where it
     came from another, fetched while the focus rests on `button` so that the next rest shows its
     picture at once. Each once; held, so that the browser keeps it in memory. */
  function ahead(h, button) {
    if (h.gone || !button) return;
    var was = h.restedOn, track = button.parentNode;
    h.restedOn = button;
    var left = was && was.parentNode === track && indexIn(track.children, was) > indexIn(track.children, button);
    var sides = [button, left ? button.previousElementSibling : button.nextElementSibling];
    for (var i = 0; i < sides.length; i++) {
      var card = sides[i] && sides[i].mmCard, src = card && card.backdrop ? String(card.backdrop) : '';
      if (!src || h.fetched[src]) continue;
      h.fetched[src] = true;
      if (!i) continue;
      var img = element('img');
      img.src = src;
      h.ahead.push(img);
      if (h.ahead.length > 4) h.ahead.shift();
    }
  }

  /* Whether `card` is the one the hero is of: Home read again brings the same title as a new card. */
  function ofHero(h, card) {
    return h.heroCard === card || Boolean(h.heroCard && card.ref && h.heroCard.ref === card.ref);
  }

  /* `button`: the card of the row the hero is of, if any. */
  function hero(h, card, kick, button) {
    if (!card || ofHero(h, card)) return;
    h.heroCard = card;
    h.heroKick = kick;
    // Its neighbours' pictures wait for its own, never taking from it.
    heroArt(h, card, function () { if (ofHero(h, card)) ahead(h, button); });
    heroText(h, card, kick);
  }

  function follow(h, card, kick, button) {
    clearTimeout(h.heroTimer);
    h.heroTimer = setTimeout(TV.safe(function () { hero(h, card, kick, button); }), HERO_REST_MS);
  }

  /* ── the rows ── */

  /* `held`: row `at` stands on the first line, under the hero, with the rows above it out of sight:
     rows came above the row on the first line, and it stays where it showed. It stays held until
     the rows scroll to another. */
  function scrollTo(h, at, held) {
    var first = held || at === h.first ? at : 0;
    if (h.rowAt === at && h.first === first) return;
    h.rowAt = at;
    h.first = first;
    var top = 0;
    for (var i = 0; i < h.sections.length; i++) {
      if (i < at) top += TV.rows.height(h.sections[i]);
      h.sections[i].className = h.sections[i].className.replace(/ is-past/g, '') + (i < at ? ' is-past' : '');
    }
    move(h.rows, 'translateY(' + (at === first ? -top : TOP_LINE - FIRST_LINE - top) + 'px)');
    h.box.className = at > first ? 'tvh is-deep' : 'tvh';
  }
  /* What `fn` moves of the rows happens at once: rows came or went under the focus, nobody moved it. */
  function still(h, fn) {
    var all = [h.rows], i;
    for (i = 0; i < h.sections.length; i++) all.push(h.sections[i], h.sections[i].mmRow.track);
    for (i = 0; i < all.length; i++) all[i].style.webkitTransition = all[i].style.transition = 'none';
    fn();
    // Read, so that the browser takes the moves in before their transitions are back.
    void h.rows.offsetWidth;
    for (i = 0; i < all.length; i++) all[i].style.webkitTransition = all[i].style.transition = '';
  }
  /* The rows scrolled to row `at` anew, at once. */
  function rescroll(h, at) {
    still(h, function () {
      h.rowAt = -1;
      scrollTo(h, at);
    });
  }

  /* A focus that a scroll took out of sight comes to the row scrolled to, on its card nearest the
     focus's place across, so that something shows the focus and the next arrow starts from there. */
  function seen(h) {
    var now = TV.focus.current();
    if (!now || !h.el.contains(now)) return;
    var at = rowOf(h, now), line = h.rowAt > h.first ? TOP_LINE : FIRST_LINE;
    for (var i = h.rowAt; i < at; i++) line += TV.rows.height(h.sections[i]);
    if (at === h.rowAt || (at > h.rowAt && line + TV.rows.height(h.sections[at]) <= STAGE_HEIGHT)) return;
    var cards = TV.rows.cards(h.sections[h.rowAt]), x = middle(now), best = cards[0], least = Infinity;
    for (i = 0; i < cards.length; i++) {
      var off = Math.abs(middle(cards[i]) - x);
      if (off < least) { least = off; best = cards[i]; }
    }
    TV.focus.to(best, 'pointer');
  }
  function middle(node) {
    var box = node.getBoundingClientRect();
    return box.left + box.width / 2;
  }

  function wakeNear(h, at) {
    for (var i = 0; i < h.sections.length; i++) TV.rows.wake(h.sections[i], Math.abs(i - at) <= NEAR);
  }
  /* The rows beside the focus at once, as a move brings them into sight; the rest, woken or
     emptied, once the slide is over, so that the move's own frame draws only what it shows. */
  function wakeSoon(h, at) {
    for (var i = Math.max(0, at - 1); i <= at + 1 && i < h.sections.length; i++) TV.rows.wake(h.sections[i], true);
    clearTimeout(h.wakeTimer);
    h.wakeTimer = setTimeout(TV.safe(function () { if (!h.gone) wakeNear(h, at); }), SLIDE_MS);
  }

  /* Which row a card is in, counted from the top: rows come and go as Home is read again. */
  function rowOf(h, node) {
    for (; node; node = node.parentNode) {
      var at = h.sections.indexOf(node);
      if (at >= 0) return at;
    }
    return 0;
  }

  function opts(h, row) {
    var title = String(row.title || '');
    return {
      wide: row.id === 'continue',
      chip: row.id === 'tonight' ? 'AI' : '',
      open: function (card) { if (card.ref) TV.screen.push('title', { ref: card.ref, title: card.title, kind: card.kind }); },
      onFocus: function (card, button, how) {
        var at = rowOf(h, button);
        if (how !== 'pointer') scrollTo(h, at);
        wakeSoon(h, at);
        follow(h, card, title, button);
      },
    };
  }

  function message(h, title, words, button, go) {
    h.msg.textContent = '';
    h.msg.className = 'tvh-msg';
    h.msg.appendChild(element('h2', '', title));
    h.msg.appendChild(element('p', '', words));
    if (!button) return null;
    var row = TV.focus.row(h.msg.appendChild(element('div', 'tvh-btns')));
    var press = row.appendChild(element('button', 'tvh-btn', button));
    press.setAttribute('type', 'button');
    press.setAttribute('data-f', '');
    press.onclick = TV.safe(go);
    return press;
  }

  /* The focus comes down from the top bar to what has come, unless someone has moved it since; and
     from what is no longer there whatever they did. */
  function land(h, node) {
    if (!node || TV.screen.top() !== 'home') return;
    var now = TV.focus.current();
    if (now && h.touched) return;
    if (!now || !h.el.contains(now)) TV.focus.to(node);
  }

  function skeleton(h) {
    h.msg.textContent = '';
    h.msg.className = 'tvh-sk';
    for (var r = 0; r < 2; r++) {
      var row = h.msg.appendChild(element('div', 'tvh-sk-row'));
      for (var i = 0; i < 7; i++) row.appendChild(element('span', 'tvh-sk-card'));
    }
  }

  function failed(h, status, error) {
    var words = 'Something went wrong on the server. Try again in a moment.';
    if (error === 'timeout') words = 'mediaman is taking too long to answer. Try again in a moment.';
    else if (status === 0) words = 'Can’t reach mediaman. Try again in a moment.';
    var press = message(h, 'Home didn’t load', words, 'Try again', function () { load(h); });
    land(h, press);
  }

  function emptied(h) {
    h.empty = true;
    var search = document.getElementById('tva-search');
    var can = Boolean(search && search.getAttribute('hidden') === null);
    var press = message(h, 'Nothing to watch yet', can
      ? 'The library is empty. Find a film or a show and ask for it: it shows here as it downloads.'
      : 'The library is empty. Ask for a film or a show from your phone: it shows here as it downloads.',
    can ? 'Find' : '', function () { TV.screen.push('search'); });
    land(h, press);
  }

  /* The rows of an answer that are well formed and hold a card, each made by `make(row)`. */
  function sections(got, make) {
    var kept = [];
    for (var i = 0; i < got.rows.length; i++) {
      var row = got.rows[i];
      try {
        if (!row || !Array.isArray(row.items)) continue;
        var section = make(row);
        if (!section || !TV.rows.cards(section).length) continue;
        kept.push({ section: section, row: row });
      } catch (e) {
        if (window.console && console.error) console.error(e);
      }
    }
    return kept;
  }

  /* The first rows are in: the hero, the focus, and the skeleton gone. */
  function opened(h, lead, title) {
    h.msg.textContent = '';
    h.msg.className = 'tvh-msg is-off';
    h.empty = false;
    var first = TV.rows.cards(h.sections[0])[0];
    lead = lead && typeof lead === 'object' ? lead : first.mmCard;
    var ofFirst = lead === first.mmCard || (lead.ref && lead.ref === first.mmCard.ref);
    // The hero's picture is asked for before the cards' posters, which would queue it behind them.
    hero(h, lead, ofFirst ? String(title || '') : '', ofFirst ? first : null);
    wakeNear(h, 0);
    land(h, first);
    TV.screen.ready(h.el);
  }

  /* A row in its place among the others, as app/home ordered them; the focus stays on its card. */
  function put(h, section) {
    var at = h.order[section.mmRow.id], i = 0;
    while (i < h.sections.length && !(h.order[h.sections[i].mmRow.id] > at)) i += 1;
    h.rows.insertBefore(section, h.sections[i] || null);
    h.sections.splice(i, 0, section);
    if (h.sections.length < 2) return;
    var now = TV.focus.current();
    rescroll(h, now && h.el.contains(now) ? rowOf(h, now) : Math.max(h.rowAt, 0));
  }

  /* The rows the server was too slow to make in time, asked for on their own. */
  function fetchLate(h, late) {
    if (!h.waiting) h.lateFailed = null;
    h.waiting += late.length;
    for (var i = 0; i < late.length; i++) {
      TV.api.get('app/row/' + encodeURIComponent(late[i].id), lateCame(h, late[i], ++h.asks));
    }
  }
  function lateCame(h, row, turn) {
    return function (status, got) {
      h.waiting -= 1;
      if (h.gone) return;
      var answered = status === 200 && got && Array.isArray(got.items);
      if (!answered) h.lateFailed = { status: status, error: got && got.error };
      var made = answered ? sections({ rows: [{
        id: row.id, title: row.title, items: got.items, after: got.after || null,
      }] }, function (whole) { return TV.rows.make(whole, opts(h, whole)); }) : [];
      if (made.length && !hasRow(h, row.id) && (row.id !== 'downloads' || newest(h, turn))) {
        put(h, made[0].section);
        if (h.sections.length === 1) opened(h, null, row.title);
        else wakeNear(h, h.rowAt);
      }
      if (h.sections.length || h.waiting) return;
      // Nothing came, and a row that failed may hold what there is: not an empty library.
      if (h.lateFailed) failed(h, h.lateFailed.status, h.lateFailed.error);
      else emptied(h);
    };
  }
  function hasRow(h, id) {
    for (var i = 0; i < h.sections.length; i++) if (h.sections[i].mmRow.id === id) return true;
    return false;
  }
  /* Whether the answer to the *turn*th asking may set the Downloads row: not once that to a later
     one has, or the row would go back to how it was. */
  function newest(h, turn) {
    if (turn < h.rowTurn) return false;
    h.rowTurn = turn;
    return true;
  }
  /* app/home's *got*, its Downloads row left as it shows where a later asking has set it. */
  function inTurn(h, got, turn) {
    function id(row) { return row && row.id; }
    var pending = got.rows.some(function (row) { return id(row) === 'downloads' && row.pending === true; });
    if (pending || newest(h, turn)) return got;
    var rows = got.rows.filter(function (row) { return id(row) !== 'downloads'; });
    if (hasRow(h, 'downloads')) rows.splice(rows.map(id).indexOf('continue') + 1, 0, { id: 'downloads', items: [], pending: true });
    return { rows: rows, hero: null };
  }
  /* app/home's order of its rows, and those of them it marks pending. */
  function ordered(h, got) {
    var late = [];
    h.order = {};
    for (var i = 0; i < got.rows.length; i++) {
      var row = got.rows[i];
      if (!row || typeof row.id !== 'string') continue;
      h.order[row.id] = i;
      if (row.pending === true) late.push({ id: row.id, title: String(row.title || '') });
    }
    return late;
  }

  function drawn(h, got) {
    var late = ordered(h, got);
    var kept = sections(got, function (row) { return TV.rows.make(row, opts(h, row)); }), i;
    for (i = 0; i < kept.length; i++) put(h, kept[i].section);
    if (kept.length) { opened(h, got.hero, kept[0].row.title); TV.mark('home'); }
    else if (!late.length) emptied(h);
    fetchLate(h, late);
  }

  /* Home read again: each row taken in where it is, a new one made, one now empty gone. */
  function renewed(h, got) {
    var was = TV.focus.current(), mine = was && h.el.contains(was) ? was : null;
    var fromRow = mine ? rowOf(h, mine) : h.rowAt, byId = {}, i;
    // The row on the first line, under the hero, stays there as rows come or go above it.
    var onFirst = h.rowAt === h.first;
    var fromAt = mine ? indexIn(TV.rows.cards(h.sections[fromRow]), mine) : 0;
    for (i = 0; i < h.sections.length; i++) byId[h.sections[i].mmRow.id] = h.sections[i];
    var late = ordered(h, got), missing = [];
    for (i = 0; i < late.length; i++) if (!byId[late[i].id]) missing.push(late[i]);
    var kept = sections(got, function (row) {
      var old = byId[String(row.id || '')];
      // A row late this time keeps what it showed.
      if (row.pending === true) { byId[String(row.id)] = null; return old || null; }
      if (!old) return TV.rows.make(row, opts(h, row));
      byId[String(row.id || '')] = null;
      TV.rows.update(old, row);
      return old;
    });
    if (!kept.length) {
      cleared(h);
      if (!missing.length) emptied(h);
      fetchLate(h, missing);
      // The focus was on a card now gone, and there may be no button to take it.
      if (mine && !TV.focus.current()) TV.focus.settle();
      return;
    }
    var next = [];
    for (i = 0; i < kept.length; i++) next.push(kept[i].section);
    for (i = 0; i < h.sections.length; i++) if (next.indexOf(h.sections[i]) < 0) h.rows.removeChild(h.sections[i]);
    for (i = 0; i < next.length; i++) if (h.rows.children[i] !== next[i]) h.rows.insertBefore(next[i], h.rows.children[i] || null);
    var row = mine ? next.indexOf(h.sections[fromRow]) : -1;
    h.sections = next;
    still(h, function () {
      if (mine && !h.el.contains(mine)) {
        // Its card went: the one now in its place in its row; its row went: where the row now in
        // its place was left, or the first card that row shows where it was not left or was paged since.
        var into = next[row >= 0 ? row : Math.min(fromRow, next.length - 1)];
        var cards = TV.rows.cards(into), track = into.mmRow.track;
        var left = row >= 0 || (track.mmLast >= 0 && into.mmRow.look < 0), at = row >= 0 ? fromAt : left ? track.mmLast : TV.rows.shown(into);
        // A card that shows already is not slid to its place.
        TV.focus.to(cards[Math.min(at, cards.length - 1)], left ? 'key' : 'pointer');
      }
      var now = TV.focus.current();
      h.rowAt = -1;
      scrollTo(h, now && h.el.contains(now) ? rowOf(h, now) : Math.min(Math.max(fromRow, 0), next.length - 1), onFirst);
    });
    wakeNear(h, h.rowAt);
    var same = h.heroCard && cardFor(next, h.heroCard.ref);
    if (same) { h.heroCard = same; heroText(h, same, h.heroKick, true); }
    fetchLate(h, missing);
  }
  /* Every row gone, with the hero over them. */
  function cleared(h) {
    for (var i = 0; i < h.sections.length; i++) h.rows.removeChild(h.sections[i]);
    h.sections = [];
    clearTimeout(h.heroTimer);
    h.heroCard = null;
    h.art.textContent = '';
    h.text.textContent = '';
    h.rowAt = -1;
    scrollTo(h, 0);
  }
  function indexIn(list, item) {
    for (var i = 0; i < list.length; i++) if (list[i] === item) return i;
    return 0;
  }
  function cardFor(list, ref) {
    for (var i = 0; ref && i < list.length; i++) {
      var cards = TV.rows.cards(list[i]);
      for (var j = 0; j < cards.length; j++) if (cards[j].mmCard.ref === ref) return cards[j].mmCard;
    }
    return null;
  }

  /* How many of what the person asked for are ready, on the Find tab. */
  function counted(got) { if (TV.asked) TV.asked.count(got.ready, got.ready_complete); }

  /* `then()` once it is answered, whatever the answer. */
  function reread(h, then) {
    h.readAt = Date.now();
    var turn = ++h.asks;
    TV.api.get('app/home', function (status, got) {
      if (!h.gone && status === 200 && got && Array.isArray(got.rows)) {
        counted(got);
        h.fetched = {};
        // An empty Home takes in what has come since; one that failed keeps its own way to try again.
        if (h.sections.length || h.empty) {
          var taken = inTurn(h, got, turn);
          if (h.sections.length) renewed(h, taken);
          else if (taken.rows.some(holds)) drawn(h, taken);
        }
      }
      if (then) then();
    });
  }

  function holds(row) { return Boolean(row) && (row.pending === true || (Array.isArray(row.items) && row.items.length > 0)); }

  /* The Downloads row read on its own and taken in as Home read again is, every other row kept as
     it is. */
  function readDownloads(h, then) {
    var turn = ++h.asks;
    TV.api.get('app/row/downloads', function (status, got) {
      if (h.gone) return;
      // A row marked pending could not be made yet: what shows is kept.
      if (status === 200 && got && Array.isArray(got.items) && got.pending !== true) downloadsCame(h, got.items, turn);
      if (then) then();
    });
  }

  function downloadsCame(h, items, turn) {
    var row = { id: 'downloads', title: 'Downloads', items: items, after: null };
    // While Home is not drawn there is no row to set.
    if (!(h.sections.length || h.empty) || !newest(h, turn)) return;
    if (!h.sections.length) {
      if (items.length) drawn(h, { rows: [row], hero: null });
      return;
    }
    var ids = Object.keys(h.order).filter(function (id) { return id !== 'downloads'; });
    ids.sort(function (a, b) { return h.order[a] - h.order[b]; });
    // Where app/home has it: an empty one was left out of its answer.
    ids.splice(ids.indexOf('continue') + 1, 0, 'downloads');
    // A row marked pending keeps what it shows; one not shown is not asked for.
    renewed(h, { rows: ids.map(function (id) {
      return id === 'downloads' ? row : { id: id, items: [], pending: hasRow(h, id) };
    }) });
  }

  /* The row read at once; once more a moment later where it does not list a title got yet. */
  function catchUp(h) {
    var wanted = due;
    if (!wanted) return;
    due = null;
    clearTimeout(h.rowTimer);
    readDownloads(h, function () {
      var rows = h.sections.filter(function (section) { return section.mmRow.id === 'downloads'; });
      if (wanted.every(function (refs) { return refs.some(function (ref) { return cardFor(rows, ref); }); })) return;
      h.rowTimer = setTimeout(TV.safe(function () {
        // Under another screen by then, it is read as Home shows.
        if (TV.screen.top() === 'home') readDownloads(h);
        else due = due || [];
      }), AGAIN_MS);
    });
  }

  /* The title of `refs` was got (`got`), or its request taken back. */
  TV.homeDue = function (refs, got) {
    due = (due || []).filter(function (other) {
      return !other.some(function (ref) { return refs.indexOf(ref) >= 0; });
    });
    if (got) due.push(refs);
    if (home && TV.screen.top() === 'home') catchUp(home);
  };

  /* `again`: once more after a wait too long, the skeleton still up. */
  function load(h, again) {
    if (!again) skeleton(h);
    TV.api.get('app/home', function (status, got) {
      if (h.gone) return;
      if (status === 200 && got && Array.isArray(got.rows)) { counted(got); drawn(h, got); }
      else if (got && got.error === 'timeout' && !again) load(h, true);
      else failed(h, status, got && got.error);
    });
  }

  /* ── playing from Home ── */

  function said(status, error) {
    if (status === 0) return 'Can’t reach mediaman. Try again.';
    if (error === 'too_many_streams') return 'Too much is playing on this account. Stop something, then try again.';
    if (status === 429) return 'Too many in a short time. Wait a moment, then try again.';
    if (status === 404) return 'That title is no longer in the library.';
    return 'That didn’t start. Try again in a moment.';
  }

  var asking = null;             // the timer of a play asked for whose film has not come yet
  var sought = null, sending = false;  // its title, and whether mediaman has yet to answer
  function answered() {
    clearTimeout(asking);
    sought = null;
    sending = false;
  }
  if (window.MMTV && window.MMTV.onPlayStart) window.MMTV.onPlayStart(answered);

  function play(card, confirm) {
    var key = String(card.rating_key);
    // One at a time to mediaman, which plays the last to reach it.
    if (sending || key === sought) return;
    clearTimeout(asking);
    sought = key;
    sending = true;
    asking = setTimeout(answered, BUSY_MS);
    TV.api.post('play', { rating_key: key, confirm: confirm }, function (status, got) {
      sending = false;
      if (status !== 200 || !got.ok) answered();
      if (status === 200 && got.ok) {
        // The film comes with the next poll: this one now.
        if (window.MMTV && window.MMTV.tell) window.MMTV.tell();
        return;
      }
      if (status === 409 && got.error === 'in_use') {
        TV.stopFirst(got, function () { play(card, true); });
        return;
      }
      // people.js has it: who is watching is asked again.
      if (status === 409 && NO_VIEWER[got.error]) return;
      // The dialog over the screen says these, and what can be done.
      if (status === 422 && /^(another_title|unplayable)/.test(got.error || '')) return;
      TV.toast(said(status, got.error));
    });
  }

  /* For Find's list too: plays the title of *card* on this TV. */
  TV.play = function (card) { play(card, false); };

  /* ── resting, against burn-in ── */

  var restTimer = null, resting = false, drift = 0, stirred = 0;

  function idle() { return (window.MMTV && window.MMTV.mode ? window.MMTV.mode() : 'idle') === 'idle'; }

  function look(name) {
    var root = document.documentElement;
    for (var i = 0; i < LOOKS.length; i++) root.classList.remove(LOOKS[i]);
    if (name) root.classList.add('tv-rest');
    if (name && name !== 'tv-rest') root.classList.add(name);
  }
  function rest() {
    if (home && TV.screen.top() === 'home' && idle()) {
      resting = true;
      look(drift % 4 ? LOOKS[drift % 4] : 'tv-rest');
      drift += 1;
    }
    restTimer = setTimeout(TV.safe(rest), DRIFT_MS);
  }
  function stir() {
    stirred = Date.now();
    clearTimeout(restTimer);
    restTimer = null;
    if (resting) { resting = false; drift = 0; look(''); }
    if (home) restTimer = setTimeout(TV.safe(rest), IDLE_MS);
  }

  /* Home on the screen is read again while it is left alone, its focus and its cards kept as they
     were: Downloads move on and titles come. `woke`: the TV is back from standby, and Home is read at once. */
  function freshen(woke) {
    var h = home;
    if (!h) return;
    clearTimeout(h.freshTimer);
    var now = Date.now();
    var wait = woke === true ? 0 : Math.max(FRESH_MS - (now - h.readAt), stirred + STILL_MS - now);
    if (wait <= 0) {
      // Out of sight, under another screen or a film, it waits to be looked at again.
      var seen = !document.hidden && TV.screen.top() === 'home' && idle();
      if (seen) reread(h);
      wait = seen ? FRESH_MS : STILL_MS;
    }
    h.freshTimer = setTimeout(TV.safe(freshen), wait);
  }

  document.addEventListener('visibilitychange', TV.safe(function () {
    if (document.hidden || !home) return;
    freshen(true);
  }), false);
  document.addEventListener('keydown', TV.safe(stir), true);
  // A drift of a remote held still leaves Home to rest.
  document.addEventListener('mousemove', TV.safe(function (e) { if (window.MMTV.moved(e)) stir(); }), false);
  if (window.MMTV && window.MMTV.onMode) window.MMTV.onMode(TV.safe(stir));
  if (window.MMTV && window.MMTV.onPlayEnd) {
    window.MMTV.onPlayEnd(TV.safe(function () {
      var h = home;
      if (!h) return;
      // The film goes before the app shows again: Home on top waits for its rows, the focus on its card.
      setTimeout(TV.safe(function () { reread(h); }), READ_AFTER_MS);
      setTimeout(TV.safe(function () { reread(h); }), AGAIN_MS);
    }));
  }

  /* ── the screen ── */

  TV.screen.add('home', {
    draw: function (el) {
      var box = el.appendChild(element('div', 'tvh'));
      var top = box.appendChild(element('div', 'tvh-hero'));
      var h = {
        el: el, box: box, art: top.appendChild(element('div', 'tvh-arts')), text: top.appendChild(element('div', 'tvh-txt')),
        rows: box.appendChild(element('div', 'tvh-rows')), msg: box.appendChild(element('div', 'tvh-msg is-off')),
        sections: [], order: {}, waiting: 0, asks: 0, rowTurn: 0, rowAt: 0, heroCard: null, heroTimer: null, wakeTimer: null, touched: false, gone: false, first: 0,
        empty: false, fetched: {}, ahead: [], restedOn: null, readAt: Date.now(), freshTimer: null, rowTimer: null,
      };
      el.appendChild(element('div', 'tvh-dim'));
      home = h;
      due = null;
      stir();
      load(h);
      freshen();
    },
    key: function (what) {
      var h = home;
      if (!h) return false;
      // The first press only wakes a resting Home: Home's own keydown listener, which runs after
      // this one, stirs it.
      if (resting) return true;
      // Only a move keeps the focus where the person put it as the rows come.
      if (MOVES[what]) h.touched = true;
      if (what === 'play' || what === 'playpause') {
        var item = TV.focus.current();
        if (item && item.mmCard && item.mmCard.rating_key && h.el.contains(item)) { play(item.mmCard, false); return true; }
      }
      return false;
    },
    /* From a lower row, Back goes to the first row before it asks to leave. */
    back: function () {
      var h = home;
      if (!h || !h.rowAt || !h.sections.length) return false;
      var first = h.sections[0], all = TV.rows.cards(first), track = all[0] && all[0].parentNode;
      TV.focus.to(all[track && track.mmLast >= 0 && track.mmLast < all.length ? track.mmLast : 0]);
      return true;
    },
    /* A row up or down for a pointer resting at the top or foot, the focus where it is. */
    scroll: function (dir) {
      var h = home;
      if (!h || resting || !h.sections.length) return false;
      var at = Math.max(0, Math.min(h.sections.length - 1, h.rowAt + dir));
      if (at === h.rowAt) return false;
      scrollTo(h, at);
      wakeNear(h, at);
      seen(h);
      return true;
    },
    /* Back on Home from a screen over it. */
    shown: function () { if (home) catchUp(home); },
    leave: function () {
      if (!home) return;
      home.gone = true;
      clearTimeout(home.heroTimer);
      clearTimeout(home.freshTimer);
      clearTimeout(home.wakeTimer);
      clearTimeout(home.rowTimer);
      home = null;
      stir();
    },
  });
})();
