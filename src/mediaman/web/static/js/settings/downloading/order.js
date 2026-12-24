/**
 * settings/downloading/order.js — "Who goes first": the indexers as places, the highest first;
 * those that share a place take turns. A row is dragged onto a card to join it, or between cards
 * for a place of its own; pressing it opens the same moves as words. Each change saves itself,
 * one request at a time with the latest order last, and Undo steps back through the visit.
 *
 * An order is a list of places, each a list of indexer ids. It is D.order for home.js.
 *
 * Load after core.js and words.js.
 */
(function () {
  'use strict';

  var D = MM.settings.downloading;
  var W = MM.settings.downloadingWords;
  var URL_ORDER = '/api/engine/indexers/order';
  var WHY = 'Your password makes sure nobody else can change where your downloads go.';
  var STEP_MS = 600; // steps pressed quickly are saved as one
  var HOLD_MS = 450; // on a lone card this long, a row joins it; sooner, it goes past it
  var LIFT_PX = 4; // a mouse moved less is a press
  var EDGE_PX = 72; // this near the top or bottom, the page scrolls
  var SCROLL_PX = 12; // at most, in one frame
  var PAST_PX = 56; // how far beyond the list a row held can go
  var ROOM_PX = 10; // how far the others make way for a new place
  var MOVE_MS = 220;
  var EASE = 'cubic-bezier(.2,.8,.2,1)';
  var TOP_LINE = 'Every indexer is searched. When several have the same release, ';

  var esc = D.esc;

  /* ── Orders ── */

  function byName(a, b) { return String(a.name).localeCompare(String(b.name)) || a.id - b.id; }

  function nameOf(data, id) {
    var row = data.indexers.filter(function (i) { return i.id === id; })[0];
    return row ? String(row.name) : '';
  }

  function levelsOf(indexers) {
    var levels = [];
    indexers.slice().sort(function (a, b) { return a.priority - b.priority || byName(a, b); }).forEach(function (row, i, all) {
      if (!i || row.priority !== all[i - 1].priority) levels.push([]);
      levels[levels.length - 1].push(row.id);
    });
    return levels;
  }

  /* *levels* as it stands for the indexers there are now: one gone is left out, a new one goes
     last, or with the rest where all are level. */
  function fit(levels, indexers) {
    var here = indexers.map(function (i) { return i.id; });
    var seen = [];
    var out = levels.map(function (level) {
      return level.filter(function (id) {
        if (here.indexOf(id) < 0) return false;
        seen.push(id);
        return true;
      });
    }).filter(function (level) { return level.length; });
    var fresh = here.filter(function (id) { return seen.indexOf(id) < 0; });
    if (!fresh.length) return out;
    if (out.length === 1) return [out[0].concat(fresh)];
    return out.concat([fresh]);
  }

  function same(a, b) {
    function plain(levels) {
      return JSON.stringify(levels.map(function (level) { return level.slice().sort(function (x, y) { return x - y; }); }));
    }
    return plain(a) === plain(b);
  }

  function placeOf(levels, id) {
    for (var i = 0; i < levels.length; i++) if (levels[i].indexOf(id) >= 0) return i;
    return -1;
  }

  /* *id* taken to `{join: place}` or `{gap: n}`, a place of its own before the nth. */
  function move(levels, id, to) {
    var out = levels.map(function (level) { return level.filter(function (x) { return x !== id; }); });
    if (to.join !== undefined) out[to.join].push(id);
    else out.splice(to.gap, 0, [id]);
    return out.filter(function (level) { return level.length; });
  }

  /* The order after one step of the menu, or null where that step is not there. */
  function step(levels, id, how) {
    var at = placeOf(levels, id);
    var alone = levels[at].length === 1;
    var last = levels.length - 1;
    var to = null;
    if (how === 'up') to = !alone ? { gap: at } : at > 0 ? { join: at - 1 } : null;
    else if (how === 'down') to = !alone ? { gap: at + 1 } : at < last ? { join: at + 1 } : null;
    else if (how === 'first') to = alone && at === 0 ? null : { gap: 0 };
    else to = alone && at === last ? null : { gap: last + 1 };
    return to && move(levels, id, to);
  }

  /* ── Words ── */

  function short(name) { return name.length > 28 ? name.slice(0, 26) + '…' : name; }

  function others(data, level, id) {
    var names = level.filter(function (x) { return x !== id; })
      .map(function (x) { return nameOf(data, x); }).sort(function (a, b) { return a.localeCompare(b); });
    return names.length > 2 ? names.length + ' others' : D.join(names.map(short));
  }

  function ordinal(n) {
    var tail = n % 100 > 10 && n % 100 < 14 ? 'th' : ['th', 'st', 'nd', 'rd'][n % 10] || 'th';
    return n + tail;
  }

  function caption(levels, i) {
    var shared = levels[i].length > 1;
    if (levels.length === 1 && shared) return 'All take turns';
    return ordinal(i + 1) + (shared ? ', taking turns' : '');
  }

  /* Where *id* stands, as it is said. */
  function standing(data, levels, id) {
    var at = placeOf(levels, id);
    var level = levels[at];
    if (level.length === 1) return ordinal(at + 1) + ', on its own';
    var whole = levels.length === 1 ? 'all take turns' : ordinal(at + 1) + ', taking turns with ' + others(data, level, id);
    return whole;
  }

  /* What letting go, or a step, would do. */
  function outcome(data, before, after, id) {
    if (same(before, after)) return 'Stays where it is';
    var at = placeOf(after, id);
    return after[at].length > 1 ? 'Takes turns with ' + others(data, after[at], id) : 'Goes ' + ordinal(at + 1);
  }

  function stepName(data, after, id) {
    var at = placeOf(after, id);
    return after[at].length > 1 ? 'take turns with ' + others(data, after[at], id) : ordinal(at + 1) + ', on its own';
  }

  /* The answer in the row that leads here. */
  function answer(data) {
    var levels = pending ? fit(pending, data.indexers) : levelsOf(data.indexers);
    // One switched off is not asked, so it is not named as going first.
    var off = data.indexers.filter(function (i) { return !i.enabled; }).map(function (i) { return i.id; });
    var on = levels.map(function (level) { return level.filter(function (id) { return off.indexOf(id) < 0; }); })
      .filter(function (level) { return level.length; });
    if (!on.length) return 'All switched off';
    if (on.length === 1 && on[0].length === 1) return 'Only ' + short(nameOf(data, on[0][0])) + ' is on';
    if (levels.length < 2) return 'All take turns';
    var top = on[0];
    if (top.length === 1) {
      var allAlone = on.every(function (level) { return level.length === 1; });
      return allAlone && on.length > 2 ? 'One after another' : short(nameOf(data, top[0])) + ' first';
    }
    return (top.length > 2 ? top.length + ' take turns first' : others(data, top, null) + ' first, taking turns');
  }

  function line(levels) {
    var shared = levels.length === 1 && levels[0].length > 1;
    return TOP_LINE + (shared ? 'the one with the most of its day left hands it over' : 'the highest one here hands it over') +
      ', or the next if it can’t. Changes save at once.';
  }

  /* ── Saving ── */

  var view = null; // the view on show
  var pending = null; // the order not yet known to be saved
  var sending = false;
  var sent = null; // the order in the request under way
  var timer = null;

  function levelsNow() { return pending ? fit(pending, D.data.indexers) : levelsOf(D.data.indexers); }

  function stored(levels) {
    levels.forEach(function (level, i) {
      level.forEach(function (id) {
        D.data.indexers.forEach(function (row) {
          // As the server numbers them: with one place only, the number a new indexer starts at.
          if (row.id === id) row.priority = levels.length === 1 ? 25 : i + 1;
        });
      });
    });
  }

  function send(leaving) {
    if (sending || !pending) return;
    var out = sent = pending;
    var from = view;
    var steps = from && from.history.slice();
    sending = true;
    D.act(function () { return MM.api.put(URL_ORDER, { levels: out }, { keepalive: leaving === true }); }, { title: 'Save the order?', descText: WHY }).then(function () {
      sending = false;
      stored(out);
      // The steps Undo goes back to should a later save fail.
      if (from) from.kept = steps;
      if (pending === out) pending = null;
      else if (!timer) send();
      repaint();
    }, function (err) { failed(err, out, from, steps); });
  }

  function unqueue() {
    pending = null;
    clearTimeout(timer);
    timer = null;
  }

  /* Not known to be saved: what is stored is read before anything is said of it. */
  function failed(err, out, from, steps) {
    var stale = err && err.status === 409;
    var refused = err && (err.error === 'reauth_cancelled' || (err.status && err.status < 500));
    unqueue();
    D.reload().then(function () {
      sending = false;
      // Where what is stored is what was sent, only the answer was lost.
      if (!stale && same(levelsOf(D.data.indexers), out)) {
        if (from) from.kept = steps;
        if (!timer) send();
      } else {
        unqueue();
        window.UIFeedback.error(stale ? 'Your indexers have changed, so the list was read again. The order was not saved.'
          : refused ? D.why(err) : 'Could not save. The order is as it was.');
        if (view) view.history = stale ? [] : view.kept.slice();
      }
      repaint();
    });
  }

  function save(levels, wait) {
    pending = levels;
    clearTimeout(timer);
    timer = null;
    if (wait) timer = setTimeout(function () { timer = null; send(); }, wait);
    else send();
  }

  /* The page may be going, with no other word: what is not yet sent goes now, to outlive it. */
  function flush() {
    if (!pending || (sending && pending === sent)) return;
    clearTimeout(timer);
    timer = null;
    if (!sending) send(true);
    else MM.api.put(URL_ORDER, { levels: pending }, { keepalive: true }).catch(function () {});
  }

  window.addEventListener('pagehide', flush);
  document.addEventListener('visibilitychange', function () { if (document.hidden) flush(); });

  /* ── Drawing ── */

  function still() { return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches); }

  function part(name) { return view.body.querySelector('[data-' + name + ']'); }

  function menuHtml(data, levels, id) {
    var taken = [];
    var buttons = [['up', 'Up'], ['down', 'Down'], ['first', 'Go first'], ['last', 'Go last']].map(function (pair) {
      var after = step(levels, id, pair[0]);
      if (!after || taken.some(function (t) { return same(t, after); })) return '';
      taken.push(after);
      var label = pair[0] === 'up' || pair[0] === 'down' ? pair[1] + ': ' + stepName(data, after, id) : pair[1];
      return '<button type="button" class="dlgo-step" data-act="step:' + pair[0] + ':' + id + '">' + esc(label) + '</button>';
    }).join('');
    return '<div class="dlgo-menu" role="group" aria-label="Move ' + esc(nameOf(data, id)) + '">' + buttons + '</div>';
  }

  function rowHtml(data, levels, row) {
    var id = Number(row.id);
    var open = view.open === id;
    var off = !row.enabled;
    var label = row.name + ', ' + standing(data, levels, id) + (off ? ', switched off' : '') + '. Change place';
    return '<li class="dlgo-row' + (off ? ' is-off' : '') + (open ? ' is-open' : '') + '" data-k="r' + id + '" data-id="' + id + '">' +
      '<div class="dlgo-top"><button type="button" class="dlgo-main" data-act="row:' + id + '" aria-expanded="' + open +
      '" aria-label="' + esc(label) + '"><span class="dlgo-n">' + esc(row.name) + '</span><span class="dlgo-s"' +
      (off ? '' : ' hidden') + '>' + (off ? 'Switched off' : '') + '</span></button>' +
      (data.indexers.length > 1 ? '<span class="dlgo-grip" aria-hidden="true"><i></i></span>' : '') + '</div>' +
      (open ? menuHtml(data, levels, id) : '') + '</li>';
  }

  function placeHtml(key, text) {
    return '<div class="dlgo-place" data-k="' + key + '" data-place="' + key + '" aria-hidden="true">' + text + '</div>';
  }

  /* A card keeps its key as long as one of its own stays in it, so that it moves and does not
     appear anew. *moved* is the row that just changed place. */
  function keys(levels, moved) {
    var before = view.keys;
    var used = {};
    var after = {};
    levels.forEach(function (level) {
      var key = level.filter(function (id) { return id !== moved || level.length === 1; })
        .map(function (id) { return before[id]; }).filter(function (k) { return k && !used[k]; })[0] || ++view.made;
      used[key] = true;
      level.forEach(function (id) { after[id] = key; });
    });
    view.keys = after;
    return levels.map(function (level) { return after[level[0]]; });
  }

  function boardHtml(data, levels, moved) {
    var allLevel = levels.length === 1 && levels[0].length > 1;
    var alone = levels.length > 1 && levels.every(function (level) { return level.length === 1; });
    var cards = keys(levels, moved);
    return (allLevel ? placeHtml('first', 'Drag one here to go first') : '') + levels.map(function (level, i) {
      var rows = data.indexers.filter(function (row) { return level.indexOf(row.id) >= 0; }).sort(byName);
      return '<h3 class="dlgo-cap" data-k="c' + cards[i] + '">' + esc(caption(levels, i)) + '</h3>' +
        '<div class="dlgo-card" data-k="k' + cards[i] + '" data-card="' + i + '"><i class="dlgo-bg" aria-hidden="true"></i><ul>' +
        rows.map(function (row) { return rowHtml(data, levels, row); }).join('') + '</ul>' +
        (alone && !i ? placeHtml('turns', 'Drag one here to take turns with it') : '') + '</div>';
    }).join('') + (allLevel ? placeHtml('last', 'Drag one here to go last') : '');
  }

  function rects() {
    var out = {};
    Array.prototype.forEach.call(view.body.querySelectorAll('[data-k]'), function (el) {
      if (el.getBoundingClientRect) out[el.getAttribute('data-k')] = el.getBoundingClientRect();
    });
    return out;
  }

  /* From where each part was to where it is now, *moved* riding above the rest. */
  function glide(before, moved) {
    if (still()) return;
    Array.prototype.forEach.call(view.body.querySelectorAll('[data-k]'), function (el) {
      if (!el.animate) return;
      var was = before[el.getAttribute('data-k')];
      var timing = { duration: MOVE_MS, easing: EASE };
      if (!was) { el.animate([{ opacity: 0 }, { opacity: 1 }], timing); return; }
      var is = el.getBoundingClientRect();
      if (el.className.indexOf('dlgo-card') === 0) {
        // Its ground alone stretches: the rows in it glide for themselves.
        var ground = el.querySelector('.dlgo-bg');
        ground.animate([{ top: (was.top - is.top) + 'px', bottom: (is.bottom - was.bottom) + 'px', left: (was.left - is.left) + 'px' },
          { top: '0px', bottom: '0px', left: '0px' }], timing);
      } else if (Math.abs(was.top - is.top) > 0.5) {
        var gliding = el.animate([{ transform: 'translateY(' + (was.top - is.top) + 'px)' }, { transform: 'none' }], timing);
        if (el.getAttribute('data-k') === 'r' + moved) {
          el.classList.add('is-settling');
          gliding.onfinish = function () { el.classList.remove('is-settling'); };
        }
      }
    });
  }

  /* Draws what is so. Where nothing differs, nothing is touched. *from*: where the parts were. */
  function draw(moved, from) {
    var data = D.data;
    var levels = levelsNow();
    var shared = levels.some(function (level) { return level.length > 1; });
    var ordered = levels.length > 1;
    var board = part('board');
    var held = view.body.contains(document.activeElement) && document.activeElement.getAttribute('data-act');
    // Before anything is written: the foot's button moves with the cards.
    var before = from || (board.dlgHtml ? rects() : null);
    var all = ordered ? '<button type="button" class="btn btn--ghost btn--sm" data-act="all">Let all take turns</button>' : '';
    var sub = view.body.querySelector('.setg-block-hd .sub');
    if (sub.textContent !== line(levels)) sub.textContent = line(levels);
    set(part('top'), shared ? '' : all);
    set(part('foot'), shared ? all : '');
    var undo = view.body.querySelector('[data-act="undo"]');
    undo.hidden = !view.history.length;
    var html = boardHtml(data, levels, moved);
    if (board.dlgHtml !== html) {
      set(board, html);
      if (before) glide(before, moved);
    }
    if (held) refocus(held, moved, undo);
  }

  /* Where the button pressed has gone or hidden, another in the view takes the keyboard. */
  function refocus(act, moved, undo) {
    var now = document.activeElement;
    if (view.body.contains(now) && !now.hidden) return;
    var next = act === 'all' ? view.body.querySelector('[data-act="all"]') || (!undo.hidden && undo)
      : view.body.querySelector('[data-act="row:' + moved + '"]');
    (next || view.body.querySelector('.dlgo-main')).focus({ preventScroll: true });
  }

  /* Writes *html* where it differs, keeping the focus on the same control, or on its row. */
  function set(el, html) {
    if (el.dlgHtml === html) return;
    var had = el.contains(document.activeElement) ? document.activeElement : null;
    var act = had && had.getAttribute('data-act');
    el.dlgHtml = html;
    el.innerHTML = html;
    if (!act) return;
    var id = act.split(':').pop();
    var again = el.querySelector('[data-act="' + act + '"]') || el.querySelector('[data-act="row:' + id + '"]');
    if (again) again.focus({ preventScroll: true });
  }

  function repaint() {
    // A row held stays where the finger has it: what was read meanwhile is drawn at the drop.
    if (view && D.data && !(view.drag && view.drag.lifted)) draw();
  }

  function say(text) {
    var el = part('say');
    if (el) el.textContent = text;
  }

  /* Takes the order to *after*, saved after *wait*, with *moved* the row that went. */
  function change(after, moved, wait, from) {
    var before = levelsNow();
    if (same(before, after)) {
      draw(moved, from);
      return;
    }
    view.history.push({ levels: before, id: moved });
    save(after, wait);
    draw(moved, from);
    say(moved ? nameOf(D.data, moved) + ', ' + standing(D.data, after, moved) + '.' : 'All take turns.');
  }

  function undo() {
    var last = view.history.pop();
    if (!last) return;
    var levels = fit(last.levels, D.data.indexers);
    save(levels, STEP_MS);
    draw(last.id);
    var name = last.id && nameOf(D.data, last.id);
    say(!last.id ? 'Undone “Let all take turns”.' : 'Undone. ' + (name ? name + ', ' + standing(D.data, levels, last.id) + '.' : ''));
  }

  function press(el) {
    var act = el.getAttribute('data-act').split(':');
    var levels = levelsNow();
    if (act[0] === 'row') {
      var id = Number(act[1]);
      view.open = view.open === id ? null : id;
      draw();
    } else if (act[0] === 'step') {
      var after = step(levels, Number(act[2]), act[1]);
      if (after) change(after, Number(act[2]), STEP_MS);
    } else if (act[0] === 'all') {
      change([[].concat.apply([], levels)], null, STEP_MS);
    } else if (act[0] === 'undo') {
      undo();
    }
  }

  /* ── Dragging ── */

  function scroller(el) {
    for (var at = el; at; at = at.parentElement) {
      if (/auto|scroll/.test(window.getComputedStyle(at).overflowY) && at.scrollHeight > at.clientHeight) return at;
    }
    return document.scrollingElement || document.documentElement;
  }

  /* The places as they were when the row was lifted, from the board's top: they do not move under
     the finger. */
  function measure(board) {
    var top = board.getBoundingClientRect().top;
    function box(el) {
      var r = el.getBoundingClientRect();
      return { el: el, top: r.top - top, bottom: r.bottom - top };
    }
    var turns = board.querySelector('[data-place="turns"]:not(.is-void)');
    return {
      cards: Array.prototype.map.call(board.querySelectorAll('[data-card]'), box),
      turns: turns && box(turns)
    };
  }

  function lift(drag) {
    var row = drag.row;
    var menu = row.querySelector('.dlgo-menu');
    if (menu) {
      menu.remove();
      view.open = null;
      part('board').dlgHtml = null;
      row.classList.remove('is-open');
    }
    var board = part('board');
    var r = row.getBoundingClientRect();
    drag.lifted = true;
    drag.board = board;
    drag.from = levelsNow();
    drag.at = placeOf(drag.from, drag.id);
    var turns = board.querySelector('[data-place="turns"]');
    if (turns && drag.at === 0) turns.classList.add('is-void');
    drag.zones = measure(board);
    var list = board.getBoundingClientRect();
    drag.mid = r.top + r.height / 2 - list.top;
    // Held further out than the list, the row would lengthen the page and scroll it for ever.
    drag.min = list.top - r.top - PAST_PX;
    drag.max = list.bottom - r.bottom + PAST_PX;
    drag.scroll = scroller(board);
    drag.scrolled = drag.scroll.scrollTop;
    row.style.height = r.height + 'px';
    var hole = document.createElement('div');
    hole.className = 'dlgo-hole';
    hole.setAttribute('aria-hidden', 'true');
    var b = board.getBoundingClientRect();
    hole.style.cssText = 'top:' + (r.top - b.top) + 'px;left:' + (r.left - b.left) + 'px;width:' + r.width + 'px;height:' + r.height + 'px';
    var gap = document.createElement('div');
    gap.className = 'dlgo-gap';
    gap.setAttribute('aria-hidden', 'true');
    gap.style.height = (r.height + 8) + 'px';
    board.appendChild(hole);
    board.appendChild(gap);
    drag.hole = hole;
    drag.gap = gap;
    row.classList.add('is-lifted');
    board.classList.add('is-dragging');
    row.querySelector('.dlgo-s').hidden = false;
    try { row.setPointerCapture(drag.pointer); } catch (e) { /* the pointer has already gone */ }
    drag.frame = window.requestAnimationFrame(function tick() { drag.frame = window.requestAnimationFrame(tick); edge(drag); });
    say(nameOf(D.data, drag.id) + ' lifted.');
  }

  function edge(drag) {
    var r = drag.scroll === document.scrollingElement ? { top: 0, bottom: window.innerHeight } : drag.scroll.getBoundingClientRect();
    var by = drag.y < r.top + EDGE_PX ? drag.y - r.top - EDGE_PX : drag.y > r.bottom - EDGE_PX ? drag.y - r.bottom + EDGE_PX : 0;
    if (!by) return;
    var was = drag.scroll.scrollTop;
    drag.scroll.scrollTop += Math.max(-SCROLL_PX, Math.min(SCROLL_PX, by / 6));
    if (drag.scroll.scrollTop !== was) follow(drag);
  }

  /* What is under the row's middle *y*, as measured at the lift. */
  function under(drag, y) {
    var zones = drag.zones;
    if (zones.turns && y >= zones.turns.top && y <= zones.turns.bottom) return { join: 0, place: true };
    var gap = 0;
    for (var i = 0; i < zones.cards.length; i++) {
      if (y >= zones.cards[i].top && y <= zones.cards[i].bottom) return { card: i };
      if (y > zones.cards[i].bottom) gap = i + 1;
    }
    return { gap: gap };
  }

  /* The row under the finger, and what letting go would do. */
  function follow(drag) {
    var dy = Math.max(drag.min, Math.min(drag.max, drag.y - drag.startY + drag.scroll.scrollTop - drag.scrolled));
    drag.row.style.transform = 'translate3d(0,' + dy + 'px,0) scale(1.02)';
    var hit = under(drag, drag.mid + dy);
    var lone = hit.card !== undefined && hit.card !== drag.at && drag.from[hit.card].length === 1;
    var key = lone ? hit.card : null;
    if (drag.over !== key) {
      clearTimeout(drag.holding);
      drag.over = key;
      drag.held = false;
      if (lone) drag.holding = setTimeout(function () { drag.held = true; follow(drag); }, HOLD_MS);
    }
    var to = hit;
    if (hit.card !== undefined) {
      if (hit.card === drag.at) to = { join: drag.at };
      else if (lone && !drag.held) to = { gap: hit.card > drag.at ? hit.card + 1 : hit.card };
      else to = { join: hit.card };
    }
    var after = move(drag.from, drag.id, to);
    drag.after = after;
    var words = outcome(D.data, drag.from, after, drag.id);
    var el = drag.row.querySelector('.dlgo-s');
    if (el.textContent !== words) el.textContent = words;
    show(drag, same(drag.from, after) ? null : to);
  }

  /* Lights the card or opens the place that *to* names; never both. */
  function show(drag, to) {
    var board = drag.board;
    var cards = drag.zones.cards;
    var place = null;
    if (to && to.place) place = board.querySelector('[data-place="turns"]');
    else if (to && to.gap === 0) place = board.querySelector('[data-place="first"]');
    else if (to && to.gap === cards.length) place = board.querySelector('[data-place="last"]');
    var lit = to && to.join !== undefined && !to.place ? cards[to.join].el : null;
    var gap = to && to.gap !== undefined && !place ? to.gap : null;
    Array.prototype.forEach.call(board.querySelectorAll('.is-lit, .is-open-place'), function (el) {
      if (el !== lit && el !== place) el.classList.remove('is-lit', 'is-open-place');
    });
    if (lit) lit.classList.add('is-lit');
    if (place) place.classList.add('is-open-place');
    var mid = null;
    if (gap !== null) {
      mid = gap === 0 ? cards[0].top - 22 : gap === cards.length ? cards[gap - 1].bottom + 22
        : (cards[gap - 1].bottom + cards[gap].top) / 2;
      drag.gap.style.top = (mid - drag.gap.offsetHeight / 2) + 'px';
    }
    drag.gap.classList.toggle('is-on', gap !== null);
    Array.prototype.forEach.call(board.querySelectorAll('[data-card], .dlgo-cap, .dlgo-board > .dlgo-place'), function (el) {
      var i = el.getAttribute('data-card');
      var room = '';
      if (mid !== null) {
        var card = i !== null ? Number(i) : null;
        var above = card !== null ? card < gap : el.offsetTop + el.offsetHeight / 2 < mid;
        // Nothing above the first place can give way: the bar is there.
        room = above ? (gap === 0 ? '' : -ROOM_PX + 'px') : ROOM_PX + 'px';
      }
      // The row held is not to be carried along by its own card.
      if (el.contains(drag.row)) {
        el.querySelector('.dlgo-bg').style.translate = room ? '0 ' + room : '';
      } else {
        el.style.translate = room ? '0 ' + room : '';
      }
      if (el.classList.contains('dlgo-cap')) el.classList.toggle('is-under', mid !== null && Math.abs(el.offsetTop + el.offsetHeight / 2 - mid) < 30);
    });
  }

  /* Lets go: with *take*, where the row says; else back where it was. */
  function drop(take) {
    var drag = view && view.drag;
    if (!drag) return;
    view.drag = null;
    document.removeEventListener('pointermove', drag.moved);
    document.removeEventListener('pointerup', drag.up);
    document.removeEventListener('pointercancel', drag.cancel);
    document.removeEventListener('keydown', drag.escape, true);
    document.removeEventListener('scroll', drag.scrolls, true);
    if (!drag.lifted) return;
    clearTimeout(drag.holding);
    window.cancelAnimationFrame(drag.frame);
    // The press that ends a mouse's drag is not one on the row.
    var mine = view;
    mine.dragged = true;
    setTimeout(function () { mine.dragged = false; }, 0);
    var from = rects();
    var board = part('board');
    // Drawn anew from what is so now, which a read may have changed while it was held.
    board.dlgHtml = null;
    var after = take && drag.after ? fit(drag.after, D.data.indexers) : null;
    if (after && !same(drag.from, drag.after) && placeOf(after, drag.id) >= 0) {
      change(after, drag.id, 0, from);
    } else {
      draw(drag.id, from);
      say(nameOf(D.data, drag.id) + ' stays where it was.');
    }
    board.classList.remove('is-dragging');
  }

  function grab(e) {
    var row = e.target.closest && e.target.closest('.dlgo-row');
    if (!row || view.drag || e.button || !e.isPrimary || D.data.indexers.length < 2) return;
    var mouse = e.pointerType === 'mouse';
    if (!e.target.closest(mouse ? '.dlgo-top' : '.dlgo-grip')) return;
    var drag = view.drag = {
      pointer: e.pointerId, row: row, id: Number(row.getAttribute('data-id')), startY: e.clientY, y: e.clientY, lifted: false, over: null
    };
    drag.moved = function (ev) {
      if (ev.pointerId !== drag.pointer) return;
      drag.y = ev.clientY;
      if (!drag.lifted) {
        if (Math.abs(drag.y - drag.startY) < LIFT_PX) return;
        lift(drag);
      }
      ev.preventDefault();
      follow(drag);
    };
    drag.up = function (ev) { if (ev.pointerId === drag.pointer) drop(true); };
    drag.cancel = function (ev) { if (ev.pointerId === drag.pointer) drop(false); };
    // On the document: a press by mouse focuses nothing. Taken before the pane, which would go back.
    drag.escape = function (ev) {
      if (ev.key !== 'Escape' || !drag.lifted) return;
      ev.preventDefault();
      drop(false);
    };
    // A second finger can scroll the page under a row held still.
    drag.scrolls = function () { if (drag.lifted) follow(drag); };
    document.addEventListener('keydown', drag.escape, true);
    document.addEventListener('scroll', drag.scrolls, true);
    document.addEventListener('pointermove', drag.moved);
    document.addEventListener('pointerup', drag.up);
    document.addEventListener('pointercancel', drag.cancel);
    // Without it a mouse drag selects the page's words, and a held finger calls up a menu.
    e.preventDefault();
    if (!mouse) { lift(drag); follow(drag); }
  }

  /* Escape shuts the row's menu. */
  function keydown(e) {
    if (e.key !== 'Escape' || e.defaultPrevented || !view || view.open === null) return;
    e.preventDefault();
    var id = view.open;
    view.open = null;
    draw();
    var row = view.body.querySelector('[data-act="row:' + id + '"]');
    if (row) row.focus({ preventScroll: true });
  }

  /* ── The view ── */

  D.register('order', {
    title: function () { return 'Who goes first'; },
    exists: function () { return D.data.indexers.length > 1; },
    draw: function (v) {
      view = v;
      v.open = null;
      v.history = [];
      v.kept = [];
      v.keys = {};
      v.made = 0;
      v.drag = null;
      v.body.innerHTML = '<div class="setg-block dlg dlgo">' + D.head(v, '&nbsp;') +
        '<div class="dlgo-bar"><div data-top></div><button type="button" class="btn btn--ghost btn--sm dlgo-undo" data-act="undo" hidden>Undo</button></div>' +
        '<div class="dlgo-board" data-board></div><div class="dlgo-foot" data-foot data-k="foot"></div>' +
        '<p class="sr-only" role="status" data-say></p></div>';
      v.body.addEventListener('click', function (e) {
        var el = e.target.closest('[data-act]');
        if (el && !(v.dragged && e.detail)) press(el);
      });
      v.body.addEventListener('pointerdown', grab);
      // A finger on a grip is the row's: it must not pull the phone's sheet down with it.
      v.body.addEventListener('touchstart', function (e) {
        if (e.target.closest('.dlgo-grip')) e.stopPropagation();
      }, { passive: true });
      v.body.addEventListener('keydown', keydown);
      draw();
    },
    redraw: function () { repaint(); },
    gone: function () {
      drop(false);
      view = null;
      // What waits for more steps is sent now.
      if (timer) {
        clearTimeout(timer);
        timer = null;
        send();
      }
    }
  });

  D.order = { answer: answer, levelsOf: levelsOf, fit: fit, move: move, step: step };
})();
