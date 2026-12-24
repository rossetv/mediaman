/**
 * core/dom.js — lightweight DOM query and mutation helpers.
 *
 * Public surface (under the global MM.dom namespace):
 *
 *   MM.dom.q(selector, ctx?)
 *     querySelector against ctx (default: document).
 *     Returns the first matching element or null.
 *
 *   MM.dom.qa(selector, ctx?)
 *     querySelectorAll against ctx (default: document).
 *     Always returns a plain Array (never a NodeList).
 *
 *   MM.dom.setText(el, text)
 *     Sets el.textContent only when it differs from the current value.
 *     Guards against unnecessary reflows on hot paths.
 *
 *   MM.dom.findByAttr(container, attr, value)
 *     Returns the first descendant of container where
 *     getAttribute(attr) === value, or null if none found.
 *
 *   MM.dom.el(tag, className?, content?, attrs?)
 *     A new element with its class, and its words where content is a
 *     string or number, or the nodes (and strings) it holds where content
 *     is a node or an array; attrs is an object of attributes to set.
 *     Content, a child or an attribute that is false, null or undefined
 *     is left out, as is empty content; 0 is written.
 *
 *   MM.dom.icon(name, className?)
 *     A new icon, the markup of the icon macro in _components.html.
 *     name is a symbol id from _icons.html; a name is always written whole
 *     in the source, never put together, so tests can match it to its symbol.
 *
 *   MM.dom.setIcon(svg, name)
 *     Shows another symbol in an icon.
 *
 *   MM.dom.avatar(name, url?)
 *     A person's avatar: their picture at url over the first letter of their
 *     name, which shows where there is no url or the picture fails to load.
 *     Decorative, so the name must stand beside it.
 *
 *   MM.dom.minutes(n)
 *     "40 min", "2 h", "1 h 5 min": how long, as every page writes it.
 *
 *   MM.dom.quality(name)
 *     "HD 1080p, from the web" of a release's "WEBDL-1080p": a copy's quality, as every page writes it.
 *
 *   MM.dom.rate(bytesPerSecond)
 *     "850 KB/s", "3 MB/s", "1.25 GB/s", the number and its unit kept together: a transfer's speed; "—" where it is not a number.
 *
 *   MM.dom.copyText(text)
 *     Puts text on the clipboard; the promise rejects where it could not.
 *
 *   MM.dom.mount(root, name)
 *     Marks a pane's root as wired by name; false where it already was.
 *
 *   MM.dom.reducedMotion()
 *     Whether the person asked for less motion.
 *
 *   MM.dom.day(date)
 *     "3 Mar", and "3 Mar 2025" for a day of another year. date is a Date or an ISO string.
 *
 *   MM.dom.dayTime(date)
 *     day(date) and its time: "3 Mar, 14:05".
 *
 *   MM.dom.lately(date)
 *     How long ago a moment was: "today, 14:05", "Tuesday, 14:05" within the week, else its day.
 *
 *   MM.dom.fold(details, toggle)
 *     Makes a <details> (class fold-more) open and shut smoothly when its
 *     summary, toggle, is pressed; with reduced motion the browser does it.
 *     A [data-shut-label] in toggle, with its data-open-label, reads the
 *     one for the state pressed to, at the press. Returns a function that
 *     opens it from script at once, also while it is shutting.
 *
 *   MM.dom.focusStillIn(el)
 *     True while focus is inside el or nowhere in particular. Used after a
 *     slow request so a user who has moved on keeps their place.
 *
 *   MM.dom.inView(el)
 *     Whether some of el shows between the bars at the top and bottom.
 *
 *   MM.dom.stillAt(status, scope)
 *     Whether the reader is still where they pressed, so a late answer in
 *     status does not pull the page back.
 *
 *   MM.dom.refuse(field, reason)
 *     Puts the cursor in the field to put right and brings both it and the
 *     element with its reason into view.
 *
 *   MM.dom.holdPage()
 *     For a dialog that stops the page scrolling behind it. Returns the function
 *     that lets go.
 *
 *   MM.dom.placed(el, how)
 *     el was drawn just now, maybe under a finger that is still tapping. *how*
 *     is 'mine' where the press itself brought it, as the page under what it
 *     closed, and not an answer that came when it came; and 'question' where a
 *     yes in it does harm.
 *
 *   MM.dom.moving(how, box)
 *     The page's buttons begin to slide, or a list is drawn again, as when a
 *     row goes from it. Returns the function to call once they are still.
 *     *how* as above; *box* where only what is in it moves.
 *
 * What is told to these two takes no press that was not meant for it, anywhere
 * on the page and with no more to do: neither within a moment of being drawn,
 * or of coming to a stop, unless it is 'mine', nor by the second tap of a
 * double tap that began before it came. A tap refused so starts no wait of its
 * own: a third quick tap is timed from the one before it that was heard, and
 * the wait is over for good after that, however quick the taps go on. A question
 * takes no click of a double click that began before it, however slow. Only the
 * buttons that did move wait, not those beside them, and none that only opens
 * what is folded.
 *
 * A button marked data-final settles something for good. Where it came under
 * the finger while taps followed one another, it takes none until 700 ms have
 * passed since the last of them or since it came, whichever is later.
 *
 * One press of Enter or Space acts once: held down, it does nothing more until
 * it is let go, wherever the focus has gone. What repeats on purpose is typing,
 * scrolling with Space, and a button marked data-repeats: a stepper, or a skip
 * in a player.
 *
 * No external dependencies. Safe to load in any order relative to other
 * core modules — no cross-module calls.
 */
(function (global) {
  'use strict';

  global.MM = global.MM || {};

  var SVG_NS = 'http://www.w3.org/2000/svg';

  var holders = 0;     // dialogs holding the page
  var barHeld = false; // whether the page had a scrollbar to keep the width of

  // The second press of a double tap begins within this of the first.
  var DOUBLE_TAP_MS = 400;
  // Nobody has read, by then, what was drawn or came to a stop just now.
  var UNREAD_MS = 300;
  // Taps closer than this are one run, which a button marked data-final that came during it waits out.
  var FINAL_MS = 700;
  // A click this long after the last press seen had none of its own, as some screen readers send it.
  var PRESS_MS = 1000;
  var PRESSED = 'button, a, [role="switch"]';
  // What Space presses where it would scroll elsewhere.
  var CONTROLS = 'input, select, ' + ['button', 'switch', 'checkbox', 'radio', 'option', 'menuitem', 'menuitemradio', 'tab', 'link']
    .map(function (role) { return '[role="' + role + '"]'; }).join(', ');
  var drawnAt = new WeakMap(); // each: { at, how }
  var movedAt = new WeakMap(); // the same
  var sliding = []; // where all stood as each slide under way began, and its how
  var NEVER = { at: -Infinity };
  // The last press: when it began, the one before it, a key or not, and what the key went down on.
  var press = { at: -Infinity, before: NEVER, key: false, on: null };
  var clicksFrom = -Infinity; // when the first click of a double click began
  // When the last pointer went down, the one before it, and the first of their run.
  var taps = { last: -Infinity, before: -Infinity, run: -Infinity };

  document.addEventListener('pointerdown', function () {
    var now = global.performance.now();
    taps = { last: now, before: taps.last, run: now - taps.last < FINAL_MS ? taps.run : now };
    press = { at: now, before: press.key ? NEVER : { at: press.at }, key: false, on: null };
  }, true);
  // A repeat stopped here makes no click, so nothing is kept of it that a release never heard would leave behind.
  document.addEventListener('keydown', function (e) {
    if (!e.repeat) {
      press = { at: global.performance.now(), before: NEVER, key: true, on: e.target };
    } else if ((e.key === 'Enter' || e.key === ' ') && !repeats(e)) {
      e.preventDefault();
      e.stopPropagation();
    }
  }, true);
  document.addEventListener('click', function (e) {
    if (!tooSoon(e)) return;
    e.preventDefault();
    e.stopPropagation();
  }, true);

  /* Whether Enter or Space held down is meant to go on: only on what it went down on. */
  function repeats(e) {
    var on = e.target;
    if (on !== press.on || !on.closest) return false;
    if (on.closest('[data-repeats]') || on.isContentEditable || on.tagName === 'TEXTAREA') return true;
    if (e.key !== ' ' || on.closest('button, a, summary')) return false;
    return !on.matches(CONTROLS) || (on.tagName === 'INPUT' && !/^(button|checkbox|radio|submit|reset|file|color|range)$/.test(on.type));
  }

  function nameOf(button) { return button.getAttribute('aria-label') || button.textContent; }

  function places(box) {
    var at = new WeakMap();
    var named = Object.create(null);
    global.MM.dom.qa(PRESSED, box).forEach(function (b) {
      var place = b.getBoundingClientRect();
      at.set(b, place);
      var name = nameOf(b);
      (named[name] = named[name] || []).push(place);
    });
    return { at: at, named: named, box: box };
  }

  /* Keeps when *button* was last seen to move in the slide *was*. A crawl is seen once it has gone a pixel. */
  function note(was, button) {
    var place = button.getBoundingClientRect();
    var before = was.seen.get(button) || was.at.get(button);
    if (before && Math.abs(place.top - before.top) <= 1 && Math.abs(place.left - before.left) <= 1) return;
    was.seen.set(button, place);
    was.last.set(button, global.performance.now());
  }

  function look(was) { global.MM.dom.qa(PRESSED, was.box).forEach(function (b) { note(was, b); }); }

  /* Looks at every frame until the slide is over: what is held on to after it has stopped counts from
     when it stopped, not from when it was let go. */
  function watch(was) {
    if (!global.requestAnimationFrame) return;
    var asking = true;
    global.requestAnimationFrame(function () {
      // A stand-in that calls at once would never end.
      if (asking || sliding.indexOf(was) === -1) return;
      look(was);
      watch(was);
    });
    asking = false;
  }

  /* Whether *button* stands elsewhere than it did in *was*. One drawn anew where the same one was has not moved. */
  function moved(button, was) {
    if (was.box && !was.box.contains(button)) return false;
    var now = button.getBoundingClientRect();
    function here(place) { return Math.abs(now.top - place.top) <= 1 && Math.abs(now.left - place.left) <= 1; }
    var own = was.at.get(button);
    if (own) return !here(own);
    // What settles for good may be another's under the same name: drawn anew, it has come.
    return button.hasAttribute('data-final') || !(was.named[nameOf(button)] || []).some(here);
  }

  /* Whether the click *e* is not meant for what it landed on. */
  function tooSoon(e) {
    // A key's, a screen reader's or a script's own.
    if (!e.detail) return false;
    var now = global.performance.now();
    var own = !press.key && now - press.at <= PRESS_MS;
    var began = own ? press.at : now;
    var before = own ? press.before : press.key ? NEVER : press;
    if (e.detail === 1) clicksFrom = began;
    var came = -Infinity;
    var unread = -Infinity;
    function brought(at, how) {
      came = Math.max(came, at);
      if (how !== 'mine') unread = Math.max(unread, at);
    }
    for (var node = e.target; node; node = node.parentNode) {
      var its = drawnAt.get(node);
      if (its) brought(its.at, its.how);
      if (its && its.how === 'question' && e.detail > 1 && its.at >= clicksFrom) return true;
    }
    var button = e.target.closest ? e.target.closest(PRESSED) : null;
    // What only opens what is folded does no harm.
    if (button && button.getAttribute('aria-expanded') === null) {
      if (movedAt.has(button)) brought(movedAt.get(button).at, movedAt.get(button).how);
      sliding.forEach(function (was) {
        if (!moved(button, was)) return;
        note(was, button);
        brought(was.last.get(button), was.how);
      });
    }
    var soon = began < unread + UNREAD_MS || (began - before.at < DOUBLE_TAP_MS && came >= before.at) ||
      (own && !!button && button.hasAttribute('data-final') && came >= taps.run && began - Math.max(came, taps.before) < FINAL_MS);
    // The next tap is timed from the one heard: else a third would answer what the second could not.
    if (soon && own) press.at = before.at;
    return soon;
  }

  function clock(date) { return new Date(date).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }); }

  global.MM.dom = {

    quality: function (name) {
      var q = name || '';
      var size = /2160/.test(q) ? '4K' : /1080/.test(q) ? 'HD 1080p' : /720/.test(q) ? 'HD 720p' : q || 'Not known';
      var from = /web/i.test(q) ? ', from the web' : /blu-?ray|remux/i.test(q) ? ', from a disc' : /hdtv/i.test(q) ? ', from TV' : '';
      return size + (size === q ? '' : from);
    },

    minutes: function (n) {
      if (n < 60) return n + ' min';
      var rest = n % 60;
      return Math.floor(n / 60) + ' h' + (rest ? ' ' + rest + ' min' : '');
    },

    rate: function (b) {
      if (typeof b !== 'number' || !isFinite(b)) return '—';
      var mb = b / 1048576;
      if (mb >= 1000) return (mb / 1024).toFixed(2) + '\u00a0GB/s';
      if (mb >= 100) return Math.round(mb) + '\u00a0MB/s';
      if (mb >= 1) return mb.toFixed(1).replace(/\.0$/, '') + '\u00a0MB/s';
      return Math.round(b / 1024) + '\u00a0KB/s';
    },

    /* The clipboard API needs a secure page; a Mediaman reached over plain http on a
       home network is not one, so fall back to a selected hidden textarea. */
    copyText: function (text) {
      if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
      return new Promise(function (resolve, reject) {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.className = 'sr-only';
        document.body.appendChild(ta);
        ta.select();
        var ok = false;
        try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
        ta.remove();
        if (ok) resolve(); else reject(new Error('copy failed'));
      });
    },

    mount: function (root, name) {
      var on = (root.getAttribute('data-mounted') || '').split(' ').filter(Boolean);
      if (on.indexOf(name) >= 0) return false;
      root.setAttribute('data-mounted', on.concat(name).join(' '));
      return true;
    },

    reducedMotion: function () {
      return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    },

    day: function (date) {
      var at = new Date(date);
      var parts = { day: 'numeric', month: 'short' };
      if (at.getFullYear() !== new Date(Date.now()).getFullYear()) parts.year = 'numeric';
      // The day and month stay on one line.
      return at.toLocaleDateString('en-GB', parts).replace(' ', '\u00a0');
    },

    // Safari puts "at" between a date and its time made in one, so they are made apart.
    dayTime: function (date) {
      return global.MM.dom.day(date) + ', ' + clock(date);
    },

    lately: function (date) {
      var at = new Date(date);
      if (isNaN(at)) return '';
      var today = new Date(Date.now()).setHours(0, 0, 0, 0);
      var days = Math.round((today - new Date(at).setHours(0, 0, 0, 0)) / 864e5);
      if (days <= 0) return 'today, ' + clock(at);
      if (days < 7) return at.toLocaleDateString('en-GB', { weekday: 'long' }) + ', ' + clock(at);
      return global.MM.dom.day(at);
    },

    // A count of 0 is written; false, null, undefined and '' (as `cond && x` gives) are left out.
    el: function (tag, className, content, attrs) {
      var node = document.createElement(tag);
      if (className) node.className = className;
      [].concat(content).forEach(function (kid) {
        if (kid == null || kid === false || kid === '') return;
        node.appendChild(typeof kid === 'object' ? kid : document.createTextNode(String(kid)));
      });
      Object.keys(attrs || {}).forEach(function (name) {
        if (attrs[name] != null && attrs[name] !== false) node.setAttribute(name, attrs[name]);
      });
      return node;
    },

    /** querySelector with optional context element. */
    q: function (selector, ctx) {
      return (ctx || document).querySelector(selector);
    },

    icon: function (name, className) {
      var svg = document.createElementNS(SVG_NS, 'svg');
      svg.setAttribute('class', className ? 'ico ' + className : 'ico');
      svg.setAttribute('aria-hidden', 'true');
      svg.setAttribute('focusable', 'false');
      var use = document.createElementNS(SVG_NS, 'use');
      use.setAttribute('href', '#' + name);
      svg.appendChild(use);
      return svg;
    },

    avatar: function (name, url) {
      var face = document.createElement('span');
      face.className = url ? 'avatar avatar--pic' : 'avatar avatar--letter';
      face.setAttribute('aria-hidden', 'true');
      var letter = document.createElement('b');
      letter.className = 'avatar__letter';
      letter.textContent = String(name || '?').charAt(0).toUpperCase();
      face.appendChild(letter);
      if (url) {
        var img = document.createElement('img');
        img.setAttribute('src', url);
        img.setAttribute('alt', '');
        img.setAttribute('data-broken-on-error', '');
        face.appendChild(img);
      }
      return face;
    },

    setIcon: function (svg, name) {
      svg.querySelector('use').setAttribute('href', '#' + name);
    },

    // By steps of its height, as what is below it moves with it.
    fold: function (details, toggle) {
      var sizing = null;
      var label = toggle.querySelector('[data-shut-label]');
      function say(open) {
        if (label) label.textContent = label.getAttribute(open ? 'data-open-label' : 'data-shut-label');
      }
      // A fold opened by script (a refused save) says so too.
      details.addEventListener('toggle', function () { say(details.open && !details.classList.contains('is-shutting')); });
      function openNow() {
        if (sizing) sizing.cancel();
        sizing = null;
        details.classList.remove('is-shutting');
        details.open = true;
        say(true);
      }
      toggle.addEventListener('click', function (e) {
        if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) { say(!details.open); return; }
        e.preventDefault();
        var opens = !details.open || details.classList.contains('is-shutting');
        say(opens);
        var from = details.offsetHeight;
        if (sizing) sizing.cancel();
        details.open = true;
        details.classList.toggle('is-shutting', !opens);
        var to = opens ? details.offsetHeight : toggle.offsetHeight;
        var tokens = getComputedStyle(document.documentElement);
        var mine = sizing = details.animate(
          [{ height: from + 'px', overflowY: 'clip' }, { height: to + 'px', overflowY: 'clip' }],
          { duration: parseFloat(tokens.getPropertyValue('--dur-slow')) * 1000, easing: tokens.getPropertyValue('--ease-out').trim() }
        );
        mine.onfinish = function () {
          if (sizing !== mine) return;
          sizing = null;
          details.open = opens;
          details.classList.remove('is-shutting');
        };
      });
      return openNow;
    },

    /** True while focus is inside el, or on the body (nowhere in particular). */
    focusStillIn: function (el) {
      var active = document.activeElement;
      return !active || active === document.body || el.contains(active);
    },

    inView: function (el) {
      var root = document.documentElement;
      var bars = getComputedStyle(root);
      var box = el.getBoundingClientRect();
      return box.bottom > (parseFloat(bars.scrollPaddingTop) || 0) &&
        box.top < root.clientHeight - (parseFloat(bars.scrollPaddingBottom) || 0);
    },

    // A button clicked in Safari takes no focus, what is around it does: that is not somewhere else.
    stillAt: function (status, scope) {
      var at = document.activeElement || document.body;
      return (scope.contains(at) || at.contains(scope)) && global.MM.dom.inView(status);
    },

    // Safari scrolls to a focused field only later, which would take the reason out of view again.
    refuse: function (field, reason) {
      field.focus({ preventScroll: true });
      field.scrollIntoView({ block: 'nearest' });
      reason.scrollIntoView({ block: 'nearest' });
    },

    /**
     * The page stops scrolling behind an open dialog (html.page-held, for the
     * rule in _ui_feedback.css), which takes its scrollbar away: a page that had one
     * is marked (html.page-bar, with the bar's width in --page-bar) so that a
     * browser without scrollbar-gutter keeps the page's width. It is measured by
     * the first holder, before the bar goes, and stays until the last has
     * let go.
     */
    holdPage: function () {
      var root = document.documentElement;
      if (!holders) {
        var bar = global.innerWidth - root.clientWidth;
        barHeld = bar > 0;
        if (barHeld) {
          root.style.setProperty('--page-bar', bar + 'px');
          root.classList.add('page-bar');
        }
        root.classList.add('page-held');
      }
      holders += 1;
      var holding = true;
      return function () {
        if (!holding) return;
        holding = false;
        holders -= 1;
        if (!holders) root.classList.remove('page-held');
        if (!holders && barHeld) {
          root.style.removeProperty('--page-bar');
          root.classList.remove('page-bar');
        }
      };
    },

    /** querySelectorAll — always returns a plain Array. */
    qa: function (selector, ctx) {
      return Array.prototype.slice.call(
        (ctx || document).querySelectorAll(selector)
      );
    },

    /**
     * Write textContent only when it has changed, avoiding needless
     * layout invalidation on elements updated on every poll tick.
     */
    setText: function (el, text) {
      if (!el) return;
      var s = text == null ? '' : String(text);
      if (el.textContent !== s) el.textContent = s;
    },

    /**
     * Walk all descendants of container looking for the first element
     * where getAttribute(attr) === value.  Useful when a CSS selector
     * would require escaping (e.g. numeric data-* values).
     */
    findByAttr: function (container, attr, value) {
      if (!container) return null;
      var all = container.querySelectorAll('[' + attr + ']');
      for (var i = 0; i < all.length; i++) {
        if (all[i].getAttribute(attr) === value) return all[i];
      }
      return null;
    },

    placed: function (el, how) {
      drawnAt.set(el, { at: global.performance.now(), how: how });
    },

    moving: function (how, box) {
      var was = places(box);
      was.how = how;
      was.seen = new WeakMap(); // where each was last seen to have moved to
      was.last = new WeakMap(); // and when
      sliding.push(was);
      watch(was);
      return function () {
        look(was);
        sliding.splice(sliding.indexOf(was), 1);
        global.MM.dom.qa(PRESSED, box).forEach(function (b) {
          if (!moved(b, was)) return;
          // Another slide may have seen it move later than this one did.
          var had = movedAt.get(b);
          var at = was.last.get(b);
          if (!had || had.at < at) movedAt.set(b, { at: at, how: how });
        });
      };
    },

  };

})(window);
