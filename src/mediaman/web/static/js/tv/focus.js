/**
 * The TV app's focus: one engine for the D-pad and the pointer.
 *
 * What can take the focus carries a data-f attribute and sits in a row: TV.focus.row(el, opts).
 * Left and right move within a row, up and down between rows; a row given {vertical: true} is a
 * list, where up and down move within it first. Coming back into a row lands where it was left
 * ({column: true}: under the focus it comes from, as on a keyboard; {entry: fn}: on what fn() gives,
 * whatever it was on before). opts.onFocus(item, index, how)
 * is told of each move into the row, `how` being 'key' or 'pointer', so a row can scroll itself.
 * opts.beyond(dir, item) says where a move past the row's own items goes: an item, false for
 * nowhere, or null for the row above or below.
 * Nothing is measured but the row moved into, and only where it has no last focus.
 * A move with nowhere to go nudges the focused item that way and back. TV.focus.into(row, dir) moves
 * the focus into a row of a screen's own choosing, landing as a move into it would.
 *
 * The focused element has the class is-f. OK presses it with click(), as a pointer does.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var roots = [];            // where the focus may go now, the rows found in them in this order
  var current = null;
  var pressed = [], frame = 0;  // the presses not yet moved, and the frame that moves them
  var repeated = {};            // the directions a held key's repeat already waits in
  var raf = window.requestAnimationFrame || window.webkitRequestAnimationFrame;

  function rowOf(node) {
    for (; node && node.nodeType === 1; node = node.parentNode) if (node.mmRow) return node;
    return null;
  }
  /* Whether changes under a row may have changed its items: one that adds or takes away a focusable,
     or hides or shows one. A picture coming into a card changes nothing. */
  function stale(records) {
    for (var i = 0; i < records.length; i++) {
      if (records[i].type === 'attributes') return true;
      var lists = [records[i].addedNodes, records[i].removedNodes];
      for (var l = 0; l < 2; l++) {
        for (var n = 0; n < lists[l].length; n++) {
          var node = lists[l][n];
          if (node.nodeType === 1 && (node.getAttribute('data-f') !== null || node.querySelector('[data-f]'))) return true;
        }
      }
    }
    return false;
  }
  /* A row's items, kept until a change under it may have changed them: a season of thousands is not
     searched afresh at each press. */
  function itemsOf(row) {
    var seen = row.mmSeen;
    if (row.mmItems && seen && !stale(seen.takeRecords())) return row.mmItems;
    var found = row.querySelectorAll('[data-f]'), out = [];
    for (var i = 0; i < found.length; i++) {
      if (rowOf(found[i]) === row && found[i].getAttribute('hidden') === null) out.push(found[i]);
    }
    var Watch = window.MutationObserver;
    if (!seen && Watch && Watch.prototype && Watch.prototype.takeRecords) {
      seen = row.mmSeen = new Watch(function (records) { if (stale(records)) row.mmItems = null; });
      seen.observe(row, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-f', 'hidden'] });
    }
    if (seen) {
      seen.takeRecords();
      row.mmItems = out;
    }
    return out;
  }
  function rows() {
    var out = [];
    for (var r = 0; r < roots.length; r++) {
      if (roots[r].mmRow) out.push(roots[r]);
      var found = roots[r].querySelectorAll('.tv-row');
      for (var i = 0; i < found.length; i++) if (itemsOf(found[i]).length) out.push(found[i]);
    }
    return out;
  }
  function inScope(node) {
    for (var r = 0; r < roots.length; r++) if (roots[r] === node || roots[r].contains(node)) return true;
    return false;
  }
  function indexOf(list, item) {
    for (var i = 0; i < list.length; i++) if (list[i] === item) return i;
    return -1;
  }
  function middle(node) {
    var box = node.getBoundingClientRect();
    return box.left + box.width / 2;
  }

  /* Whether a row's items wrap onto more than one line (the seasons' chips). */
  function wrapped(items) {
    return items.length > 1 && items[items.length - 1].getBoundingClientRect().top > items[0].getBoundingClientRect().bottom;
  }

  /* The items on the first line of a wrapped row, or on its last. */
  function lineOf(items, last) {
    var edge = items[0].getBoundingClientRect().top, i, tops = [];
    for (i = 0; i < items.length; i++) tops.push(items[i].getBoundingClientRect().top);
    for (i = 0; i < tops.length; i++) if (last ? tops[i] > edge : tops[i] < edge) edge = tops[i];
    var out = [];
    for (i = 0; i < items.length; i++) if (Math.abs(tops[i] - edge) < items[i].getBoundingClientRect().height / 2) out.push(items[i]);
    return out;
  }

  /* The item of a wrapped row nearest `from` by centre on the line next to its own, `ahead` -1 for
     up and 1 for down; null at the first and last line. */
  function nextLine(items, from, ahead) {
    // A line is told by half an item's height, as lineOf does: the focus scale lifts the focused
    // chip's rect by a pixel or two, which must not make its own line look like the next.
    var box = from.getBoundingClientRect(), top = box.top, slack = box.height / 2, line = null, i, t;
    for (i = 0; i < items.length; i++) {
      t = items[i].getBoundingClientRect().top;
      if ((t - top) * ahead > slack && (line === null || (t - line) * ahead < 0)) line = t;
    }
    if (line === null) return null;
    var same = [];
    for (i = 0; i < items.length; i++) if (Math.abs(items[i].getBoundingClientRect().top - line) < slack) same.push(items[i]);
    return nearest(same, middle(from));
  }

  /* The item whose centre is nearest `x`; of those within a pixel of the nearest, the leftmost, so
     that sub-pixel layout differences between engines do not decide a tie. */
  function nearest(items, x) {
    var least = Infinity, best = null, i, off;
    for (i = 0; i < items.length; i++) least = Math.min(least, Math.abs(middle(items[i]) - x));
    for (i = 0; i < items.length; i++) {
      off = Math.abs(middle(items[i]) - x);
      if (off <= least + 1 && (!best || middle(items[i]) < middle(best))) best = items[i];
    }
    return best;
  }

  function to(item, how) {
    if (!item || item === current) return;
    if (current && current.classList) current.classList.remove('is-f');
    current = item;
    item.classList.add('is-f');
    var row = rowOf(item);
    if (!row) return;
    var at = indexOf(itemsOf(row), item);
    row.mmLast = at;
    if (row.mmRow.onFocus) row.mmRow.onFocus(item, at, how || 'key');
  }

  function entryOf(row, items) {
    var named = row.mmRow.entry && row.mmRow.entry();
    return named && indexOf(items, named) >= 0 ? named : null;
  }

  /* Where the focus lands in a row it comes into, from `from` going `dir`. */
  function landing(row, from, dir) {
    var items = itemsOf(row), opts = row.mmRow, named = entryOf(row, items);
    if (named) return named;
    if (opts.vertical) return items[row.mmLast >= 0 && row.mmLast < items.length ? row.mmLast : dir === 'up' ? items.length - 1 : 0];
    // Into a row wrapped onto several lines: its nearest line, by the centre.
    if (from && (dir === 'up' || dir === 'down') && wrapped(items)) return nearest(lineOf(items, dir === 'up'), middle(from));
    if (!opts.column && row.mmLast >= 0 && row.mmLast < items.length) return items[row.mmLast];
    if (!from || items.length < 2) return items[0];
    // Down from the first of a row of several, the first under it that starts where it starts,
    // though a narrower one's centre lies nearer: the rows share a left edge. A row's one wide item,
    // and Up, as on a keyboard, take the nearest centre.
    var source = dir === 'down' && rowOf(from) ? itemsOf(rowOf(from)) : [];
    var edge = source.length > 1 && source[0] === from ? from.getBoundingClientRect() : null;
    for (var j = 0; edge && j < items.length; j++) {
      var box = items[j].getBoundingClientRect();
      if (box.right <= edge.left) continue;
      if (box.left < edge.right && Math.abs(box.left - edge.left) < edge.width / 2) return items[j];
      break;
    }
    return nearest(items, middle(from));
  }

  function moves() {
    frame = 0;
    var dirs = pressed;
    pressed = [];
    repeated = {};
    for (var i = 0; i < dirs.length; i++) move(dirs[i]);
  }

  function move(dir) {
    if (!current || !inScope(current)) { settle(); return; }
    var row = rowOf(current);
    if (!row) return;
    var items = itemsOf(row), at = items[row.mmLast] === current ? row.mmLast : indexOf(items, current);
    var vertical = Boolean(row.mmRow.vertical);
    var ahead = dir === 'right' || dir === 'down' ? 1 : -1;
    var along = (dir === 'up' || dir === 'down') === vertical;
    if (along && items[at + ahead]) { to(items[at + ahead]); return; }
    // Up and down in a row wrapped onto several lines go to the line beside, before another row.
    var beside = !along && (dir === 'up' || dir === 'down') && wrapped(items) ? nextLine(items, current, ahead) : null;
    if (beside) { to(beside); return; }
    var past = row.mmRow.beyond ? row.mmRow.beyond(dir, current) : null;
    if (past) { to(past); return; }
    if (past === false) { bump(current, dir); return; }
    var all = rows(), next = dir === 'left' || dir === 'right' ? null : all[indexOf(all, row) + ahead];
    if (next) to(landing(next, current, dir));
    else bump(current, dir);
  }

  /* At a row's end, or past the last row, the focused item nudges that way and back: the press was
     heard, and there is nothing further. Its own transform is kept under the nudge. */
  var BUMP_PX = 12, BUMP_MS = 120;
  var SHIFT = { left: [-1, 0], right: [1, 0], up: [0, -1], down: [0, 1] };
  /* How long a change of its transform takes, in ms; 0 with no transition of it. */
  function glides(look) {
    var props = (look.transitionProperty || look.webkitTransitionProperty || 'all').split(',');
    var times = (look.transitionDuration || look.webkitTransitionDuration || '0s').split(',');
    for (var i = 0; i < props.length; i++) {
      var prop = props[i].replace(/\s/g, '');
      var time = times[i % times.length], ms = parseFloat(time) * (/ms\s*$/.test(time) ? 1 : 1000);
      if ((prop === 'all' || /transform$/.test(prop)) && ms > 0) return ms;
    }
    return 0;
  }
  function bump(item, dir) {
    var look = window.getComputedStyle && window.getComputedStyle(item);
    // Under reduced motion its transform has no transition, and would jump: it stays still.
    var glide = look ? glides(look) : 0;
    if (!glide) return;
    // Until it is back the computed transform holds the nudge, or part of it: the look under it is kept.
    if (item.mmBump === undefined || item.mmOwn === undefined) item.mmOwn = look.transform || look.webkitTransform;
    var own = item.mmOwn;
    var by = 'translate(' + SHIFT[dir][0] * BUMP_PX + 'px,' + SHIFT[dir][1] * BUMP_PX + 'px)';
    item.style.webkitTransform = item.style.transform = by + (own && own !== 'none' ? ' ' + own : '');
    clearTimeout(item.mmBump);
    item.mmBump = setTimeout(function () {
      item.style.webkitTransform = item.style.transform = '';
      // A slow TV starts the glide back late: that much more is allowed for it.
      item.mmBump = setTimeout(function () { item.mmBump = item.mmOwn = undefined; }, glide + BUMP_MS);
    }, BUMP_MS);
  }

  /* Every focusable of the scope, in order. */
  function every() {
    var all = rows(), items = [];
    for (var i = 0; i < all.length; i++) items = items.concat(itemsOf(all[i]));
    return items;
  }

  /* The focus on the `want`th focusable of the scope, or kept where it is, or on the first. */
  function settle(want) {
    var all = rows(), items = every(), i;
    if (want >= 0 && items[want]) { to(items[want]); return; }
    if (current && inScope(current) && indexOf(items, current) >= 0) return;
    // Below the top bar first, where there is anything below it.
    for (i = 0; i < all.length; i++) {
      if (all[i] !== roots[0] || all.length === 1) { to(entryOf(all[i], itemsOf(all[i])) || itemsOf(all[i])[0]); return; }
    }
  }

  TV.focus = {
    row: function (el, opts) {
      el.mmRow = opts || {};
      el.classList.add('tv-row');
      // Its items are no longer the items of a row it sits in.
      for (var up = el.parentNode; up && up.nodeType === 1; up = up.parentNode) up.mmItems = null;
      return el;
    },
    /* The elements the focus may move in, in order; shell.js sets this for each level. */
    scope: function (list) {
      roots = list;
      // Presses made for the screen that went do not move on the one that came.
      pressed = [];
      repeated = {};
    },
    to: to,
    settle: settle,
    current: function () { return current && inScope(current) ? current : null; },
    all: every,
    /* Its place among every focusable of the scope, or -1. */
    place: function () { return indexOf(every(), current); },
    /* Presses come faster than a slow TV draws: the presses since the last frame all move at the
       next, each of them, so none is lost. A held key's repeats count once a frame each way, so a
       frame that is slow to draw is not made slower by the repeats that came while it drew. */
    press: function (dir, repeat) {
      if (repeat) {
        if (repeated[dir]) return;
        repeated[dir] = true;
      }
      pressed.push(dir);
      if (!frame) frame = raf.call(window, TV.safe(moves));
    },
    move: move,
    /* The focus into `row`, going `dir`, landing as a move into it would; with no row to go to, the
       focused item nudges as at an end. */
    into: function (row, dir) {
      if (row && row.mmRow && itemsOf(row).length) to(landing(row, current, dir));
      else if (current) bump(current, dir);
    },
    ok: function () {
      // OK presses where the presses before it took the focus.
      if (pressed.length) moves();
      var item = TV.focus.current();
      if (item && item.click) item.click();
    },
    /* The focusable a pointer is over, if the focus may go there. */
    under: function (node) {
      for (; node && node.nodeType === 1; node = node.parentNode) {
        if (node.getAttribute('data-f') !== null) return inScope(node) ? node : null;
      }
      return null;
    },
  };
})();
