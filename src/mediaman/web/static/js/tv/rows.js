/**
 * The TV app's rows of cards.
 *
 * TV.rows.make(row, opts) builds one: a heading over a track of cards that moves sideways by
 * transform alone, keeping the focused card in the second slot. `row` is app/home's
 * {id, title, items: [card], after}, a card {ref, rating_key, title, year, kind, poster, progress,
 * state: downloading, importing, queued, needs_attention, searching, stuck, wanted or null}. opts:
 * {wide: true} for 16:9 cards, chip (words beside the heading), open(card) as a card is pressed,
 * onFocus(card, button, how) as one takes the focus. A row with `after` fetches more from
 * app/row/{id} as the focus nears its end. TV.rows.coming(card) is what a card on its way is doing,
 * in words.
 *
 * Only the cards within LIVE of the row's focus, or of what a pointer paged to, hold their picture,
 * so a long row costs a weak TV little; TV.rows.wake(section, false) empties a whole row far from
 * the focus. A pointer moves the focus without sliding the row, so that nothing moves under it; in
 * pointer mode an arrow at each end with more that way pages the row, clicked or rested on.
 * TV.rows.update(section, row) takes in the row as the server has it now: a card still there keeps
 * its element, and so the focus, drawn anew only where what it shows has changed.
 * TV.rows.height(section) is the row's height in stage pixels, as tv-rows.css draws it;
 * TV.rows.shown(section) the place of its first card that shows whole.
 * TV.rows.pager(holder, track, measure, paged) gives the title and person screens' rows the same
 * pointer arrows and paging: {x, shift(x)}, the track moved by shift() alone.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var LIVE = 10;
  var MORE_AHEAD = 6;            // cards from the end at which the next page is asked for
  var RETRY_MS = 30000;          // after a page that did not come
  var WIDTH = 1728;              // the stage between its 96 px margins
  // As tv-rows.css draws them: a card's width, and the space to the next.
  var CARD = { poster: 240, wide: 420 }, SPACE = 28;
  var HEIGHT = { poster: 540, wide: 420 };
  // What a card on its way says it is doing where the server gives no words of its page, by its state.
  var COMING = { downloading: 'Downloading', importing: 'Nearly there', queued: 'Up next', needs_attention: 'Delayed', waiting_for_space: 'Waiting for space', searching: 'Looking for a copy', stuck: 'Looking for a copy', wanted: 'Wanted' };

  function coming(card) { return COMING[card.state] ? card.says || COMING[card.state] : ''; }

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }
  function move(node, how) { node.style.webkitTransform = node.style.transform = how; }

  /* Which of six tints a title's stand-in takes: the hash of its letters the site's own cards take
     (watch/core.js tint()), so a title keeps one tint wherever it is drawn. */
  var TINT_LETTERS = ' 0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ';
  function tint(title) {
    var s = String(title || ''), h = 0;
    for (var i = 0; i < s.length; i++) {
      var code = s.charCodeAt(i);
      // A letter past U+FFFF is one letter to the site, not two halves.
      if (code >= 0xd800 && code < 0xdc00 && i + 1 < s.length) i += 1;
      h = (h * 31 + TINT_LETTERS.indexOf(s.charAt(i)) + 2) % 9973;
    }
    return String(h % 6);
  }
  /* Readies `box` to stand in for the picture of `title`, a show or a film, where it has none
     or it fails: the app's CSS draws it in the title's tint with the glyph of its kind. */
  function standIn(box, title, show) {
    box.setAttribute('data-tint', tint(title));
    if (show) box.setAttribute('data-tv', '');
    return box;
  }

  /* Whom the person watches a title with: the first one's face, where this TV has it, and the
     words. Null where they watch it with nobody. */
  function withMark(data, className) {
    var shared = data.together;
    if (!shared || !shared.label) return null;
    var mark = element('span', className);
    var face = TV.people && TV.people.avatarOf ? TV.people.avatarOf(String((shared.names || [])[0] || '')) : null;
    if (face) {
      var img = element('img');
      img.alt = '';
      img.onerror = function () { if (img.parentNode) img.parentNode.removeChild(img); mark.classList.add('is-plain'); };
      img.src = String(face);
      mark.appendChild(img);
    } else mark.classList.add('is-plain');
    // The count of the others is a part of its own, kept whole where the name before it is cut.
    var words = String(shared.label);
    var cut = (shared.names || []).length > 1 ? words.lastIndexOf(' +') : -1;
    mark.appendChild(element('span', '', cut > 0 ? words.slice(0, cut + 1) : words));
    if (cut > 0) mark.appendChild(element('span', 'tvc-more', words.slice(cut + 1)));
    return mark;
  }

  function card(data, state) {
    var button = element('button', 'tvc' + (state.wide ? ' tvc-w' : ''));
    button.setAttribute('type', 'button');
    button.setAttribute('data-f', '');
    button.onclick = TV.safe(function () { if (state.opts.open) state.opts.open(button.mmCard); });
    dress(button, data);
    return button;
  }
  /* What a card draws of its data: one that still draws the same is not drawn again. */
  function looks(data) { return [data.title, data.poster, data.state, data.progress, data.together && data.together.label].join('|'); }
  function dress(button, data) {
    button.mmCard = data;
    button.setAttribute('aria-label', String(data.title || '') + (data.together && data.together.label ? ', ' + String(data.together.label).replace(/^W/, 'w') : ''));
    if (COMING[data.state]) button.classList.add('tvc-dl'); else button.classList.remove('tvc-dl');
  }

  /* The card's picture, words and marks, as it comes near the focus. */
  function fill(button) {
    if (button.mmLive) return;
    button.mmLive = true;
    var data = button.mmCard, title = String(data.title || '');
    var pic = standIn(button.appendChild(element('span', 'tvc-pic')), title, data.kind === 'show');
    // Under the picture, and all there is where it is missing or broken: the caption then goes.
    pic.appendChild(element('span', 'tvc-ph', title));
    if (!data.poster) pic.classList.add('is-none');
    else {
      var img = element('img', 'tvc-img');
      img.alt = '';
      img.onerror = function () {
        if (img.parentNode) img.parentNode.removeChild(img);
        pic.classList.add('is-none');
      };
      img.src = String(data.poster);
      pic.appendChild(img);
    }
    if (COMING[data.state]) pic.appendChild(element('span', 'tvc-st', coming(data)));
    if (typeof data.progress === 'number' && data.progress > 0) {
      var bar = pic.appendChild(element('span', 'tvc-bar'));
      bar.appendChild(element('i')).style.width = Math.round(Math.min(1, data.progress) * 100) + '%';
    }
    var shared = withMark(data, 'tvc-with');
    if (shared) pic.appendChild(shared);
    button.appendChild(element('span', 'tvc-cap', title));
  }
  function empty(button) {
    if (!button.mmLive) return;
    button.mmLive = false;
    button.textContent = '';
  }

  function cards(state) { return state.track.children || state.track.childNodes; }

  function live(state) {
    var all = cards(state);
    for (var i = 0; i < all.length; i++) {
      var near = Math.abs(i - state.at) <= LIVE || (state.look >= 0 && Math.abs(i - state.look) <= LIVE);
      if (state.awake && near) fill(all[i]); else empty(all[i]);
    }
  }

  function add(state, items) {
    for (var i = 0; i < items.length; i++) {
      if (items[i] && typeof items[i] === 'object') state.track.appendChild(card(items[i], state));
    }
  }

  function step(state) { return CARD[state.wide ? 'wide' : 'poster'] + SPACE; }

  function indexOf(list, item) {
    for (var i = 0; i < list.length; i++) if (list[i] === item) return i;
    return -1;
  }

  /* The sideways place of `track`, a row of cards of one width, with an arrow for a pointer at each
     end of `holder` where there is more that way. measure() gives [the step from card to card, a
     card's width]; paged(first, whole) hears of each page: the first card that shows whole, and how
     many do. A focus of the row's that a page takes out of sight comes to the nearest card that
     shows whole. `mover`, where given, is what slides in place of the track. */
  function pager(holder, track, measure, paged, mover) {
    var p = { x: 0 };
    function all() { return track.children || track.childNodes; }
    function most() {
      var m = measure(), count = all().length;
      return count ? Math.max(0, (count - 1) * m[0] + m[1] - WIDTH) : 0;
    }
    /* The track at `x`; whether it moved. */
    p.shift = function (x) {
      var end = most();
      x = Math.max(0, Math.min(end, x));
      var moved = x !== p.x;
      p.x = x;
      if (moved) move(mover || track, 'translateX(' + -x + 'px)');
      if (x > 0) holder.classList.add('can-l'); else holder.classList.remove('can-l');
      if (x < end) holder.classList.add('can-r'); else holder.classList.remove('can-r');
      return moved;
    };
    /* A page along the row, as many cards as show whole; whether it moved. */
    function page(dir) {
      var m = measure(), size = m[0];
      if (!(size > 0)) return false;
      var whole = Math.max(1, Math.floor((WIDTH - m[1]) / size) + 1);
      if (!p.shift((Math.round(p.x / size) + dir * whole) * size)) return false;
      var first = Math.ceil(p.x / size), cards = all();
      paged(first, whole);
      var at = indexOf(cards, TV.focus.current());
      if (at >= 0 && (at < first || at >= first + whole)) {
        TV.focus.to(cards[Math.max(first, Math.min(first + whole - 1, cards.length - 1, at))], 'pointer');
      }
      return true;
    }
    holder.appendChild(arrow(page, -1));
    holder.appendChild(arrow(page, 1));
    return p;
  }

  /* Sideways, the focus in the second slot. */
  function slide(state, at) { state.pager.shift((at - 1) * step(state)); }

  function arrow(page, dir) {
    var button = element('button', 'tvr-pg ' + (dir < 0 ? 'tvr-pg-l' : 'tvr-pg-r'));
    button.setAttribute('type', 'button');
    button.setAttribute('tabindex', '-1');
    button.setAttribute('aria-label', dir < 0 ? 'Earlier in the row' : 'Later in the row');
    button.mmPage = TV.safe(function () { return page(dir); });
    button.onclick = TV.safe(function () { page(dir); });
    button.appendChild(element('i')).innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="' +
      (dir < 0 ? 'M15 4l-8 8 8 8' : 'M9 4l8 8-8 8') + '" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    return button;
  }

  function more(state) {
    var after = state.after;
    var far = Math.max(state.at, state.look);
    if (!after || state.asking || Date.now() < state.retryAt || far < cards(state).length - MORE_AHEAD) return;
    state.asking = true;
    var from = state.from;
    TV.api.get('app/row/' + encodeURIComponent(state.id) + '?after=' + encodeURIComponent(after), function (status, got) {
      // A page asked for before the row was read anew follows cards it no longer has.
      if (from !== state.from) return;
      state.asking = false;
      if (status !== 200 || !got || !Array.isArray(got.items)) { state.retryAt = Date.now() + RETRY_MS; return; }
      add(state, got.items);
      state.after = got.after || null;
      live(state);
      state.pager.shift(state.pager.x);
    });
  }

  function focused(state, item, at, how) {
    state.at = at;
    state.awake = true;
    state.pointed = how === 'pointer';
    if (how !== 'pointer') { state.look = -1; slide(state, at); }
    live(state);
    more(state);
    if (state.opts.onFocus) state.opts.onFocus(item.mmCard, item, how);
  }

  TV.rows = {
    standIn: standIn,
    withMark: withMark,
    coming: coming,
    make: function (row, opts) {
      opts = opts || {};
      var section = element('section', 'tvr' + (opts.wide ? ' tvr-w' : ''));
      var head = section.appendChild(element('h2', 'tvr-h', String(row.title || '')));
      if (opts.chip) head.appendChild(element('span', 'tvr-chip', opts.chip));
      var track = section.appendChild(element('div', 'tvr-vp')).appendChild(element('div', 'tvr-trk'));
      var state = { id: String(row.id || ''), opts: opts, wide: Boolean(opts.wide), track: track, at: 0, look: -1,
        after: row.after || null, from: 0, asking: false, retryAt: 0, awake: false };
      section.mmRow = state;
      state.pager = pager(section, track, function () { return [step(state), CARD[state.wide ? 'wide' : 'poster']]; }, function (first, whole) {
        state.look = first + Math.floor(whole / 2);
        live(state);
        more(state);
      });
      add(state, row.items || []);
      state.page = cards(state).length;
      state.pager.shift(0);
      TV.focus.row(track, { onFocus: function (item, at, how) { focused(state, item, at, how); } });
      return section;
    },
    wake: function (section, on) {
      var state = section.mmRow;
      if (state.awake === on) return;
      state.awake = on;
      live(state);
    },
    /* For another screen's row of cards: see pager() above. */
    pager: pager,
    height: function (section) { return HEIGHT[section.mmRow.wide ? 'wide' : 'poster']; },
    /* The first card of a row that shows whole. */
    shown: function (section) { return Math.ceil(section.mmRow.pager.x / step(section.mmRow)); },
    /* The focusable cards of a row, in order. */
    cards: function (section) { return cards(section.mmRow); },
    update: function (section, row) {
      var state = section.mmRow, old = [], kept = {}, want = [], i;
      for (i = 0; i < cards(state).length; i++) old.push(cards(state)[i]);
      for (i = 0; i < old.length; i++) if (old[i].mmCard.ref && !kept[old[i].mmCard.ref]) kept[old[i].mmCard.ref] = old[i];
      var items = row.items || [];
      for (i = 0; i < items.length; i++) {
        var data = items[i];
        if (!data || typeof data !== 'object') continue;
        var button = data.ref && kept[data.ref];
        if (button) {
          kept[data.ref] = null;
          if (looks(button.mmCard) !== looks(data)) empty(button);
          dress(button, data);
        } else button = card(data, state);
        want.push(button);
      }
      var page = want.length, last = -1;
      // A row fetched past its first page keeps the cards after the last one that page still has,
      // and its place in the pages, so that the focus far along it stays where it is.
      if (old.length > state.page) for (i = 0; i < old.length; i++) if (want.indexOf(old[i]) >= 0) last = i;
      for (i = last + 1; last >= 0 && i < old.length; i++) {
        var ref = old[i].mmCard.ref;
        if (want.indexOf(old[i]) < 0 && !(ref && kept[ref] === null)) want.push(old[i]);
      }
      // The first card a pointer's page showed whole, still there, to keep it in its place.
      var size = step(state), anchor = null;
      for (i = Math.ceil(state.pager.x / size); state.look >= 0 && i < old.length && !anchor; i++) if (want.indexOf(old[i]) >= 0) anchor = old[i];
      var was = old[state.at];
      for (i = 0; i < old.length; i++) if (want.indexOf(old[i]) < 0) state.track.removeChild(old[i]);
      for (i = 0; i < want.length; i++) if (cards(state)[i] !== want[i]) state.track.insertBefore(want[i], cards(state)[i] || null);
      // The row's focus follows its card where that moved, or stays in its place where it went.
      state.at = Math.max(0, Math.min(want.length - 1, want.indexOf(was) >= 0 ? want.indexOf(was) : state.at));
      if (state.track.mmLast >= 0) state.track.mmLast = state.at;
      state.page = page;
      if (last < 0) {
        state.after = row.after || null;
        state.from += 1;
        state.asking = false;
      }
      var shifted = anchor ? want.indexOf(anchor) - indexOf(old, anchor) : 0;
      if (state.look >= 0) state.look = Math.max(0, state.look + shifted);
      // A row a pointer lies on has no page: its focused card is what stays under the pointer.
      else if (state.pointed && want.indexOf(was) >= 0) shifted = want.indexOf(was) - indexOf(old, was);
      live(state);
      // Put in its new place at once: the cards came or went under it, nobody moved it.
      var look = state.track.style;
      look.webkitTransition = look.transition = 'none';
      // A row a pointer paged, or lies on, stays on the cards it was paged to.
      if (state.look < 0 && !state.pointed) slide(state, state.at);
      else state.pager.shift(state.pager.x + shifted * size);
      // Read, so that the browser takes the move in before its transition is back.
      void state.track.offsetWidth;
      look.webkitTransition = look.transition = '';
      // The page dropped above was the one a focus near the row's end waited for: asked anew, it comes.
      if (last < 0) more(state);
    },
  };
})();
