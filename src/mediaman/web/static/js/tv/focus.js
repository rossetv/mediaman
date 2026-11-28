/**
 * The TV app's focus: one engine for the D-pad and the pointer.
 *
 * What can take the focus carries a data-f attribute and sits in a row: TV.focus.row(el, opts).
 * Left and right move within a row, up and down between rows; a row given {vertical: true} is a
 * list, where up and down move within it first. Coming back into a row lands where it was left
 * ({column: true}: under the focus it comes from, as on a keyboard; {entry: fn}: on what fn() gives,
 * whatever it was on before). opts.onFocus(item, index, how)
 * is told of each move into the row, `how` being 'key' or 'pointer', so a row can scroll itself.
 * Nothing is measured but the row moved into, and only where it has no last focus.
 *
 * The focused element has the class is-f. OK presses it with click(), as a pointer does.
 */
(function () {
  'use strict';

  var TV = window.TV = window.TV || {};
  var roots = [];            // where the focus may go now, the rows found in them in this order
  var current = null;
  var pending = null, frame = 0;
  var raf = window.requestAnimationFrame || window.webkitRequestAnimationFrame;

  function rowOf(node) {
    for (; node && node.nodeType === 1; node = node.parentNode) if (node.mmRow) return node;
    return null;
  }
  function itemsOf(row) {
    var found = row.querySelectorAll('[data-f]'), out = [];
    for (var i = 0; i < found.length; i++) {
      if (rowOf(found[i]) === row && found[i].getAttribute('hidden') === null) out.push(found[i]);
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
    if (!opts.column && row.mmLast >= 0 && row.mmLast < items.length) return items[row.mmLast];
    if (!from || items.length < 2) return items[0];
    var x = middle(from), best = items[0], least = Infinity;
    for (var i = 0; i < items.length; i++) {
      var off = Math.abs(middle(items[i]) - x);
      if (off < least) { least = off; best = items[i]; }
    }
    return best;
  }

  function move(dir) {
    if (!current || !inScope(current)) { settle(); return; }
    var row = rowOf(current);
    if (!row) return;
    var items = itemsOf(row), at = indexOf(items, current);
    var vertical = Boolean(row.mmRow.vertical);
    var ahead = dir === 'right' || dir === 'down' ? 1 : -1;
    var along = (dir === 'up' || dir === 'down') === vertical;
    if (along && items[at + ahead]) { to(items[at + ahead]); return; }
    if (dir === 'left' || dir === 'right') return;
    var all = rows(), next = all[indexOf(all, row) + ahead];
    if (next) to(landing(next, current, dir));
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
      return el;
    },
    /* The elements the focus may move in, in order; shell.js sets this for each level. */
    scope: function (list) { roots = list; },
    to: to,
    settle: settle,
    current: function () { return current && inScope(current) ? current : null; },
    all: every,
    /* Its place among every focusable of the scope, or -1. */
    place: function () { return indexOf(every(), current); },
    /* A key held down sends presses faster than a TV draws: one move per frame. */
    press: function (dir) {
      pending = dir;
      if (frame) return;
      frame = raf.call(window, TV.safe(function () {
        frame = 0;
        var d = pending;
        pending = null;
        move(d);
      }));
    },
    move: move,
    ok: function () {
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
