/* Watch: the menus that open under a button, and the motion of a card or a row
 * leaving the page. Needs watch/core.js.
 */
(function () {
  'use strict';

  var core = window.MMWatch.core;
  var toArray = core.toArray;
  var reduceMotion = core.reduceMotion;
  var token = core.token;
  var tokenMs = core.tokenMs;
  var cardExit = core.cardExit;
  var clearArea = core.clearArea;

  var EXIT_FALLBACK_MS = 400; // past the slowest motion token, for a transition that never runs

  /* How a card leaves its row (sideways) or a row leaves the page
     (downwards), gap included, so nothing beside it jumps. A card fades and
     shrinks in place while its slot closes behind it. */
  function shrinkMotion(node, sideways) {
    var box = node.parentNode;
    var parentStyle = getComputedStyle(box);
    while (parentStyle.display === 'contents') { // its children stand in the box around it
      box = box.parentNode;
      parentStyle = getComputedStyle(box);
    }
    var ease = token('--ease-out', 'ease-out');
    if (sideways) {
      var w = node.offsetWidth + 'px';
      var gap = parseFloat(parentStyle.columnGap) || 0;
      var t = cardExit();
      var open = { flexBasis: w, width: w, marginRight: '0px' };
      // Each property eases only between the keyframes that name it, so the
      // fade and the close overlap.
      return {
        duration: t.total,
        frames: [
          Object.assign({ offset: 0, opacity: 1, transform: 'none', easing: ease }, open),
          Object.assign({ offset: t.closeAt / t.total, easing: ease }, open),
          { offset: t.fade / t.total, opacity: 0, transform: 'scale(.92)', easing: ease },
          { offset: 1, opacity: 0, transform: 'scale(.92)', flexBasis: '0px', width: '0px', marginRight: -gap + 'px', easing: ease }
        ]
      };
    }
    var h = node.offsetHeight + 'px';
    var rowGap = parseFloat(parentStyle.rowGap) || 0;
    var side = node.previousElementSibling ? 'marginTop' : 'marginBottom';
    var from = { offset: 0, height: h, opacity: 1, easing: ease };
    var to = { offset: 1, height: '0px', opacity: 0, easing: ease };
    // What would hold it open, or go all at once as it does.
    var own = getComputedStyle(node);
    ['minHeight', 'paddingTop', 'paddingBottom', 'marginTop', 'marginBottom'].forEach(function (name) {
      from[name] = parseFloat(own[name]) ? own[name] : '0px';
      to[name] = '0px';
    });
    to[side] = -rowGap + 'px';
    return { duration: tokenMs('--dur-slow', 250), frames: [from, to] };
  }

  /* While a card's slot opens or closes, its poster, title and Keep keep
     their own widths, never squeezed. Returns the undo. */
  function pinContent(node, sideways) {
    if (!sideways) return noop;
    var kids = toArray(node.children);
    kids.forEach(function (kid) { kid.style.minWidth = kid.offsetWidth + 'px'; });
    return function () { kids.forEach(function (kid) { kid.style.minWidth = ''; }); };
  }

  /* Shrink *node* away, then take it off the page. Returns a cancel function
     that leaves it where it is (an Undo pressed mid-way). */
  function collapseAway(node, sideways) {
    if (reduceMotion() || !node.animate) {
      node.remove();
      return function () {};
    }
    var motion = shrinkMotion(node, sideways);
    var unpin = pinContent(node, sideways);
    if (!sideways) node.style.overflow = 'hidden'; // a card's raised poster and its buttons stand out of it
    var anim = node.animate(motion.frames, { duration: motion.duration, fill: 'forwards' });
    anim.onfinish = function () {
      node.remove();
      anim.cancel();
      node.style.overflow = '';
      unpin();
    };
    return function () {
      anim.onfinish = null;
      anim.cancel();
      node.style.overflow = '';
      unpin();
    };
  }

  /* Grow a node that was just put back from nothing to its own size: the
     same motion played backwards. *done*: called once it has its size. */
  function growIn(node, sideways, done) {
    if (reduceMotion() || !node.animate) return;
    var motion = shrinkMotion(node, sideways);
    var frames = motion.frames.reverse().map(function (f) {
      return Object.assign({}, f, { offset: 1 - f.offset });
    });
    var unpin = pinContent(node, sideways);
    if (!sideways) node.style.overflow = 'hidden'; // a card's raised poster and its buttons stand out of it
    var anim = node.animate(frames, { duration: motion.duration });
    anim.onfinish = anim.oncancel = function () {
      node.style.overflow = '';
      unpin();
      if (done) done();
    };
  }

  /* The same for a card of *row*: its See all is fitted to the cards' width,
     which the new one has only at the end. */
  function growCard(card, row) {
    growIn(card, true, function () {
      if (window.MMWatch.expand) window.MMWatch.expand.row(row);
    });
  }

  /* Where a node is: its parent and every node after it, so it can go back
     before the first of those still there, whatever else has gone since. */
  function spotOf(node) {
    var after = [];
    for (var n = node.nextSibling; n; n = n.nextSibling) after.push(n);
    return { node: node, parent: node.parentNode, after: after };
  }

  function putBack(spot) {
    var next = null;
    for (var i = 0; i < spot.after.length && !next; i++) {
      if (spot.after[i].parentNode === spot.parent) next = spot.after[i];
    }
    spot.parent.insertBefore(spot.node, next);
  }

  function noop() {}

  /* ── Menus ──
     The small menu every one of the page's shares: Keep for N days, a grid's
     order, a title's More and the others. Fixed under its trigger, so a scrolling row never clips
     it; arrow keys, Home, End, Esc and Tab; it follows its trigger through
     any scroll and closes once the trigger is out of sight. */

  /* Whether the trigger can still be seen: on the screen, and inside the
     visible part of its row or list. */
  function inView(trigger) {
    if (!document.body.contains(trigger)) return false;
    var r = trigger.getBoundingClientRect();
    if (r.bottom <= 0 || r.top >= window.innerHeight || r.right <= 0 || r.left >= window.innerWidth) {
      return false;
    }
    var box = trigger.closest('.watch-row__scroll, .space-pane');
    if (!box) return true;
    var b = box.getBoundingClientRect();
    return r.right > b.left && r.left < b.right && r.bottom > b.top && r.top < b.bottom;
  }

  /* *opts*: trigger (selector), choose(trigger, item), canOpen(trigger),
     fill(trigger) (what the menu holds for it), spare() (where focus goes when the trigger has left the page). */
  function makeMenu(node, opts) {
    var openTrigger = null;
    var hideTimer = null;

    function items() {
      return toArray(node.querySelectorAll('.watch-keep-menu__item'));
    }

    /* Open below the trigger, or above it when that is where the room is,
       and stay clear of the sticky top bar and the phone's bottom tab bar.
       A menu taller than the room scrolls inside it, cut through the middle
       of a row so that it plainly goes on. Right-aligned to a
       trigger at the right of the screen, and to one at a pane's or a
       Downloading card's end, so it stays on its side. */
    function place(trigger) {
      var gap = 6;
      var edge = 8;
      var rect = trigger.getBoundingClientRect();
      var area = clearArea();
      var scrolled = node.scrollTop;
      node.style.maxHeight = '';
      var w = node.offsetWidth;
      var h = node.offsetHeight;
      var below = area.bottom - edge - (rect.bottom + gap);
      var room = rect.top - gap - (area.top + edge);
      var above = h > below && room > below;
      var fits = Math.max(0, Math.floor(above ? room : below));
      if (h > fits) {
        h = halfRow(fits);
        node.style.maxHeight = h + 'px';
        node.scrollTop = scrolled;
      }
      var top = above ? rect.top - gap - h : rect.bottom + gap;
      var at = trigger.closest('.space-pane') ? rect.right - w : rect.left;
      var left = Math.max(edge, Math.min(at, window.innerWidth - w - edge));
      node.classList.toggle('is-above', above);
      node.style.top = top + 'px';
      node.style.left = left + 'px';
    }

    /* The tallest height up to *fits* that ends halfway down a row, or *fits* if none does. */
    function halfRow(fits) {
      var cut = 0;
      items().forEach(function (item) {
        var mid = node.clientTop + item.offsetTop + item.offsetHeight / 2;
        if (mid <= fits && mid > cut) cut = mid;
      });
      return cut ? Math.floor(cut) : fits;
    }

    /* Focus *item* and scroll the menu, not the page, just enough to show it. */
    function focusItem(item) {
      item.focus({ preventScroll: true });
      var box = node.getBoundingClientRect();
      var inset = (parseFloat(getComputedStyle(node).paddingTop) + node.clientTop) || 0;
      var r = item.getBoundingClientRect();
      if (r.top < box.top + inset) node.scrollTop -= box.top + inset - r.top;
      else if (r.bottom > box.bottom - inset) node.scrollTop += r.bottom - (box.bottom - inset);
    }

    function close(refocus) {
      if (!openTrigger) return;
      var trigger = openTrigger;
      openTrigger = null;
      trigger.setAttribute('aria-expanded', 'false');
      if (refocus && document.body.contains(trigger)) {
        trigger.focus();
      } else if (node.contains(document.activeElement)) {
        // Closed without a press (scrolled away, swapped out): focus must not stay on a hidden item.
        var spare = document.body.contains(trigger) ? trigger : (opts.spare && opts.spare());
        if (spare) spare.focus({ preventScroll: true }); else document.activeElement.blur();
      }
      node.classList.remove('is-open');
      clearTimeout(hideTimer);
      hideTimer = setTimeout(function () { node.hidden = true; }, reduceMotion() ? 0 : EXIT_FALLBACK_MS);
    }

    function open(trigger) {
      close(false);
      clearTimeout(hideTimer);
      openTrigger = trigger;
      if (opts.fill) opts.fill(trigger);
      node.hidden = false;
      // Opened from a preview over the search sheet, it stands over that preview, sheet or none.
      node.classList.toggle('pv-menu--over', !!trigger.closest('.pv--over'));
      trigger.setAttribute('aria-expanded', 'true');
      place(trigger);
      MM.dom.placed(node);
      void node.offsetWidth; // start the entrance from the closed look
      node.classList.add('is-open');
      var list = items();
      var first = list.filter(function (i) { return i.getAttribute('aria-checked') === 'true'; })[0] || list[0];
      if (first) focusItem(first);
    }

    /* A finger's press elsewhere only shuts the menu: the click it ends in opens nothing. */
    var dismissing = false;
    document.addEventListener('pointerdown', function (e) {
      dismissing = !!openTrigger && e.pointerType !== 'mouse' && !!e.target.closest && !node.contains(e.target) && !e.target.closest(opts.trigger);
    }, true);
    ['pointercancel', 'keydown'].forEach(function (name) {
      document.addEventListener(name, function () { dismissing = false; }, true);
    });
    document.addEventListener('click', function (e) {
      if (!dismissing) return;
      dismissing = false;
      e.preventDefault();
      e.stopImmediatePropagation();
      close(false);
    }, true);

    document.addEventListener('click', function (e) {
      var target = e.target;
      if (!target.closest) return;
      var trigger = target.closest(opts.trigger);
      if (trigger) {
        if (opts.canOpen && !opts.canOpen(trigger)) return;
        if (openTrigger === trigger) close(false); else open(trigger);
        return;
      }
      var item = target.closest('.watch-keep-menu__item');
      if (item && openTrigger && node.contains(item)) {
        var chosen = openTrigger;
        close(true);
        opts.choose(chosen, item);
        return;
      }
      close(false);
    });

    // Captured, so an open menu takes its Escape before a panel under it can.
    document.addEventListener('keydown', function (e) {
      if (!openTrigger) return;
      if (e.key === 'Escape') { e.preventDefault(); close(true); return; }
      // Back on the trigger first, so Tab carries on from there.
      if (e.key === 'Tab') { close(true); return; }
      var list = items();
      var idx = list.indexOf(document.activeElement);
      if (e.key === 'ArrowDown') focusItem(list[(idx + 1) % list.length]);
      else if (e.key === 'ArrowUp') focusItem(list[(idx - 1 + list.length) % list.length]);
      else if (e.key === 'Home') focusItem(list[0]);
      else if (e.key === 'End') focusItem(list[list.length - 1]);
      else return;
      e.preventDefault();
    }, true);

    var queued = false;
    function follow(e) {
      if (!openTrigger || queued || (e && e.target === node)) return;
      queued = true;
      window.requestAnimationFrame(function () {
        queued = false;
        if (!openTrigger) return;
        if (inView(openTrigger)) place(openTrigger); else close(false);
      });
    }
    window.addEventListener('resize', follow);
    document.addEventListener('scroll', follow, { capture: true, passive: true });

    return {
      node: node,
      open: open,
      close: close,
      trigger: function () { return openTrigger; },
      // Again where its trigger now stands, as one that moves of itself tells.
      place: function () { if (openTrigger) place(openTrigger); }
    };
  }

  /* Where focus goes when a card leaves its row: the next card's *control* (what
     was pressed, as the other cards have it), else the one before's, so a run of
     presses needs no Tab between them; when the row goes, the next row, else the
     search box. */
  function focusAfterCard(card, control) {
    var sibling = card.nextElementSibling;
    while (sibling && sibling.classList.contains('is-kept')) sibling = sibling.nextElementSibling;
    if (!sibling) {
      sibling = card.previousElementSibling;
      while (sibling && sibling.classList.contains('is-kept')) sibling = sibling.previousElementSibling;
    }
    return sibling ? sibling.querySelector(control) || sibling.querySelector('.watch-card__link') : null;
  }

  function focusAfterRow(row) {
    function other(step) {
      var found = null;
      for (var n = row[step]; n && !found; n = n[step]) found = n.querySelector('.watch-row__scroll[tabindex]');
      return found;
    }
    return other('nextElementSibling') || other('previousElementSibling') || core.spareFocus();
  }

  /* A card taken out of its row waits on the cancel of its own collapse. The one
     that emptied its row stays in it (holdsRow), and the row waits on its
     spot and the cancel of its collapse, until an Undo brings it back. */
  var keptCards = new WeakMap();
  var goneRows = new WeakMap();

  function away(node, sideways, shown) {
    if (shown) return collapseAway(node, sideways);
    node.remove();
    return noop;
  }

  /* Shrink a kept (or dismissed) card out of its row, or the row out of the
     page when it was the last. Behind search results the row is hidden: it
     just goes. Returns { undo, focus }: undo puts it back and returns its *control*,
     focus is where focus should go now. */
  function keepFromRow(card, row, shown, control) {
    // In a row opened as a grid, the grid closes up around it.
    var grid = window.MMWatch.grid;
    var taken = grid && grid.take && grid.take(card, control);
    if (taken) return taken;
    var scroller = card.parentNode;
    var left = toArray(scroller.children).filter(function (c) {
      return c !== card && !c.classList.contains('is-kept');
    });
    var focus = left.length ? focusAfterCard(card, control) : focusAfterRow(row);
    var spot = spotOf(card);
    // What went before it may come back after it, so its place is marked.
    var mark = scroller.insertBefore(document.createTextNode(''), card);
    var state = { cancel: noop, holdsRow: !left.length };
    card.classList.add('is-kept');
    card.inert = true;
    keptCards.set(card, state);
    if (left.length) {
      state.cancel = away(card, true, shown);
    } else {
      goneRows.set(row, { spot: spotOf(row), cancel: away(row, false, shown) });
    }
    return {
      focus: focus,
      undo: function () {
        var own = keptCards.get(card);
        if (own) own.cancel();
        keptCards.delete(card);
        card.classList.remove('is-kept');
        card.inert = false;
        var rowBack = false;
        var gone = goneRows.get(row);
        if (gone) {
          goneRows.delete(row);
          gone.cancel();
          if (!row.parentNode) { putBack(gone.spot); rowBack = true; }
          // A kept card that emptied the row is still in it: it goes now,
          // at once when the row is only now coming back.
          toArray(scroller.children).forEach(function (c) {
            var other = keptCards.get(c);
            if (c === card || !other || !other.holdsRow) return;
            other.holdsRow = false;
            other.cancel = away(c, true, !rowBack && c.getClientRects().length > 0);
          });
        }
        var cardBack = card.parentNode !== scroller;
        if (cardBack && mark.parentNode === scroller) mark.replaceWith(card);
        else if (cardBack) putBack(spot);
        mark.remove();
        if (rowBack) {
          if (row.getClientRects().length) growIn(row, false);
        } else if (cardBack && card.getClientRects().length) {
          growCard(card, row);
        }
        var twin = grid && grid.bring && grid.bring(card);
        return (twin || card).querySelector(control);
      }
    };
  }

  /* Shrink *node* out of the page. Returns what puts it back. */
  function foldAway(node) {
    var spot = spotOf(node);
    var cancel = away(node, false, node.getClientRects().length > 0);
    return function () {
      cancel();
      if (node.parentNode) return;
      putBack(spot);
      growIn(node, false);
    };
  }

  window.MMWatch.keep = {
    menu: makeMenu,
    fromRow: keepFromRow,
    foldAway: foldAway,
    growIn: growIn,
    growCard: growCard,
    closeMenu: noop // the title's page still asks; no menu of this file's own is left to close
  };
})();
