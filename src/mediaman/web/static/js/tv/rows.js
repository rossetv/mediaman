/**
 * The TV app's rows of cards.
 *
 * TV.rows.make(row, opts) builds one: a heading over a track of cards that moves sideways by
 * transform alone, keeping the focused card in the second slot. `row` is app/home's
 * {id, title, items: [card], after}, a card {ref, rating_key, title, year, kind, poster, progress,
 * state}. opts: {wide: true} for 16:9 cards, chip (words beside the heading), open(card) as a card
 * is pressed, onFocus(card, button, how) as one takes the focus. A row with `after` fetches more
 * from app/row/{id} as the focus nears its end.
 *
 * Only the cards within LIVE of the row's focus, or of what a pointer paged to, hold their picture,
 * so a long row costs a weak TV little; TV.rows.wake(section, false) empties a whole row far from
 * the focus. A pointer moves the focus without sliding the row, so that nothing moves under it; in
 * pointer mode an arrow at each end with more that way pages the row, clicked or rested on.
 * TV.rows.update(section, row) takes in the row as the server has it now: a card still there keeps
 * its element, and so the focus, drawn anew with what it says now.
 * TV.rows.height(section) is the row's height in stage pixels, as tv-rows.css draws it.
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

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }
  function move(node, how) { node.style.webkitTransform = node.style.transform = how; }

  function card(data, state) {
    var button = element('button', 'tvc' + (state.wide ? ' tvc-w' : ''));
    button.setAttribute('type', 'button');
    button.setAttribute('data-f', '');
    button.onclick = TV.safe(function () { if (state.opts.open) state.opts.open(button.mmCard); });
    dress(button, data);
    return button;
  }
  function dress(button, data) {
    button.mmCard = data;
    button.setAttribute('aria-label', String(data.title || ''));
    if (data.state === 'downloading') button.classList.add('tvc-dl'); else button.classList.remove('tvc-dl');
  }

  /* The card's picture, words and marks, as it comes near the focus. */
  function fill(button) {
    if (button.mmLive) return;
    button.mmLive = true;
    var data = button.mmCard, title = String(data.title || '');
    var pic = button.appendChild(element('span', 'tvc-pic'));
    // Under the picture, and all there is where it is missing or broken.
    pic.appendChild(element('span', 'tvc-ph', title));
    if (data.poster) {
      var img = element('img', 'tvc-img');
      img.alt = '';
      img.onerror = function () { if (img.parentNode) img.parentNode.removeChild(img); };
      img.src = String(data.poster);
      pic.appendChild(img);
    }
    if (data.state === 'downloading') pic.appendChild(element('span', 'tvc-st', 'Downloading'));
    if (typeof data.progress === 'number' && data.progress > 0) {
      var bar = pic.appendChild(element('span', 'tvc-bar'));
      bar.appendChild(element('i')).style.width = Math.round(Math.min(1, data.progress) * 100) + '%';
    }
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
  function most(state) { return Math.max(0, cards(state).length * step(state) - SPACE - WIDTH); }

  /* The track at `x`; whether it moved. The arrows show where there is more each way. */
  function shift(state, x) {
    x = Math.max(0, Math.min(most(state), x));
    var moved = x !== state.x;
    state.x = x;
    if (moved) move(state.track, 'translateX(' + -x + 'px)');
    if (x > 0) state.section.classList.add('can-l'); else state.section.classList.remove('can-l');
    if (x < most(state)) state.section.classList.add('can-r'); else state.section.classList.remove('can-r');
    return moved;
  }

  /* Sideways, the focus in the second slot. */
  function slide(state, at) { shift(state, (at - 1) * step(state)); }

  /* A page along the row, as many cards as show whole; whether it moved. */
  function page(state, dir) {
    var size = step(state), whole = Math.max(1, Math.floor((WIDTH + SPACE) / size));
    if (!shift(state, (Math.round(state.x / size) + dir * whole) * size)) return false;
    var first = Math.ceil(state.x / size), all = cards(state);
    state.look = first + Math.floor(whole / 2);
    live(state);
    more(state);
    // A focus of this row's that went out of sight comes to the nearest card that shows whole.
    if (TV.focus.current() === all[state.at] && (state.at < first || state.at >= first + whole)) {
      TV.focus.to(all[Math.max(first, Math.min(first + whole - 1, all.length - 1, state.at))], 'pointer');
    }
    return true;
  }

  function arrow(state, dir) {
    var button = element('button', 'tvr-pg ' + (dir < 0 ? 'tvr-pg-l' : 'tvr-pg-r'));
    button.setAttribute('type', 'button');
    button.setAttribute('tabindex', '-1');
    button.setAttribute('aria-label', dir < 0 ? 'Earlier in the row' : 'Later in the row');
    button.mmPage = TV.safe(function () { return page(state, dir); });
    button.onclick = TV.safe(function () { page(state, dir); });
    button.appendChild(element('i')).innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="' +
      (dir < 0 ? 'M15 4l-8 8 8 8' : 'M9 4l8 8-8 8') + '" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    return button;
  }

  function more(state) {
    var after = state.after;
    var far = Math.max(state.at, state.look);
    if (!after || state.asking || Date.now() < state.retryAt || far < cards(state).length - MORE_AHEAD) return;
    state.asking = true;
    TV.api.get('app/row/' + encodeURIComponent(state.id) + '?after=' + encodeURIComponent(after), function (status, got) {
      state.asking = false;
      if (status !== 200 || !got || !Array.isArray(got.items)) { state.retryAt = Date.now() + RETRY_MS; return; }
      add(state, got.items);
      state.after = got.after || null;
      live(state);
      shift(state, state.x);
    });
  }

  function focused(state, item, at, how) {
    state.at = at;
    state.awake = true;
    if (how !== 'pointer') { state.look = -1; slide(state, at); }
    live(state);
    more(state);
    if (state.opts.onFocus) state.opts.onFocus(item.mmCard, item, how);
  }

  TV.rows = {
    make: function (row, opts) {
      opts = opts || {};
      var section = element('section', 'tvr' + (opts.wide ? ' tvr-w' : ''));
      var head = section.appendChild(element('h2', 'tvr-h', String(row.title || '')));
      if (opts.chip) head.appendChild(element('span', 'tvr-chip', opts.chip));
      var track = section.appendChild(element('div', 'tvr-vp')).appendChild(element('div', 'tvr-trk'));
      var state = { id: String(row.id || ''), opts: opts, wide: Boolean(opts.wide), track: track, at: 0, x: 0, look: -1,
        after: row.after || null, asking: false, retryAt: 0, awake: false, section: section };
      section.mmRow = state;
      section.appendChild(arrow(state, -1));
      section.appendChild(arrow(state, 1));
      add(state, row.items || []);
      shift(state, 0);
      TV.focus.row(track, { onFocus: function (item, at, how) { focused(state, item, at, how); } });
      return section;
    },
    wake: function (section, on) {
      var state = section.mmRow;
      if (state.awake === on) return;
      state.awake = on;
      live(state);
    },
    height: function (section) { return HEIGHT[section.mmRow.wide ? 'wide' : 'poster']; },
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
          dress(button, data);
          empty(button);
        } else button = card(data, state);
        want.push(button);
      }
      var was = old[state.at];
      for (i = 0; i < old.length; i++) if (want.indexOf(old[i]) < 0) state.track.removeChild(old[i]);
      for (i = 0; i < want.length; i++) state.track.appendChild(want[i]);
      // The row's focus follows its card where that moved, or stays in its place where it went.
      state.at = Math.max(0, Math.min(want.length - 1, want.indexOf(was) >= 0 ? want.indexOf(was) : state.at));
      if (state.track.mmLast >= 0) state.track.mmLast = state.at;
      state.after = row.after || null;
      state.look = -1;
      live(state);
      slide(state, state.at);
    },
  };
})();
