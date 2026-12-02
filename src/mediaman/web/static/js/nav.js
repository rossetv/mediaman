/* Profile menu. On Watch the profile button opens the pane over it (watch/you.js) instead.
 * Elsewhere, a press on the profile button, or an arrow
 * key on it, opens the menu; arrows, Home and End move in it; Escape, Tab, a press
 * outside, focus moving away and the sheet's Close button close it. Below 700 px it
 * is a bottom sheet: the rest of the page is inert and does not scroll under it. The
 * fade is CSS; the open state changes at once, and a closed menu is inert while it fades.
 * The button's label and the menu's first line say how many of this person's own requests are
 * ready that they have not seen yet: in Downloading, or by opening the title. What was seen is
 * kept in this browser, by the download's key, while the title is still ready.
 * Beside the button, the download pill: a viewer's shows while one of their own downloads (a ring
 * round an arrow, with how far along and how long is left) or is looked for (a magnifier); an
 * admin's is always there, for everybody's. A red dot says one needs attention. It opens the
 * downloads panel (dl-panel.js), as every link to /?dl=1 does, and says when one is ready. */
(function () {
  'use strict';

  // iOS Safari only applies :active when a touchstart listener exists on the
  // document or body; this empty one switches the pressed states on.
  document.addEventListener('touchstart', function () {}, { passive: true });

  // Pressed again on the address it already led to, the skip link moves the focus
  // but leaves the page where it was: scroll it here. Any other press is the browser's own.
  document.addEventListener('click', function (e) {
    var link = e.target && e.target.closest ? e.target.closest('a.skip-link') : null;
    if (!link || e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    var href = link.getAttribute('href');
    var target = href && href.charAt(0) === '#' ? document.getElementById(href.slice(1)) : null;
    if (!target || window.location.hash !== href) return;
    e.preventDefault();
    target.focus({ preventScroll: true });
    target.scrollIntoView();
  });

  // The page says when the focus is in a bar that stays in sight, whose scroll padding would
  // scroll the page for it (_watch_search.css, _history.css).
  var BARS = '.nav-glass, .hx-tools, .watch-all__head';
  function inBar(node) {
    document.documentElement.classList.toggle('is-bar-focus', !!(node && node.closest && node.closest(BARS)));
  }
  document.addEventListener('focusin', function (e) { inBar(e.target); });
  document.addEventListener('focusout', function (e) { inBar(e.relatedTarget); });

  // Log out. The POST goes at once, the request the form itself makes, and the page leaves around
  // it (is-leaving: _nav.css, _watch.css, _you.css, _ui_feedback.css), ending on the sign-in page's
  // own first frame; once the answer is in and the leaving played, the sign-in page opens.
  var LEAVE_MS = 980;
  var LEAVE_CALM_MS = 150;     // under reduced motion the page only fades
  var LEAVE_LATEST_MS = 2000;  // a page that never heard back leaves anyway, not sitting dark
  var SIGNED_OUT = '/login?out=1';

  // *panel* folds back into the avatar: the way there, for the fold's keyframes. False where the
  // avatar is out of sight, and the panel only fades.
  function foldInto(panel) {
    var ava = document.querySelector('.nav-glass .profile-ava');
    if (!panel || !ava) return false;
    var a = ava.getBoundingClientRect();
    var p = panel.getBoundingClientRect();
    var seen = a.width > 0 && a.bottom > 0 && a.right > 0 && a.top < window.innerHeight && a.left < window.innerWidth;
    if (!seen || !p.width || !p.height) return false;
    var s = Math.max(a.width / p.width, 0.06);
    panel.style.setProperty('--fs', String(s));
    panel.style.setProperty('--fx', (a.left + a.width / 2 - p.left - p.width * s / 2) + 'px');
    panel.style.setProperty('--fy', (a.top + a.height / 2 - p.top - p.height * s / 2) + 'px');
    return true;
  }

  function logOut(form, panel) {
    var html = document.documentElement;
    if (html.classList.contains('is-leaving')) return;
    // keepalive: the POST still lands if the page leaves before its answer.
    var answer = window.fetch(form.action, { method: 'POST', credentials: 'same-origin', redirect: 'manual', keepalive: true });
    var played = false;
    var out = false;
    var gone = false;
    function leave(how) {
      if (gone) return;
      gone = true;
      how();
    }
    function signIn() { window.location.replace(SIGNED_OUT); }
    function both() { if (played && out) leave(signIn); }
    function asToday() { form.submit(); }
    html.classList.toggle('is-leaving-flat', !foldInto(panel));
    html.classList.add('is-leaving');
    var calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    window.setTimeout(function () { played = true; both(); }, calm ? LEAVE_CALM_MS : LEAVE_MS);
    // Unanswered, the session may still stand: the home page shows which, sending a signed-out
    // person to sign in, where "Signed out" could be untrue.
    window.setTimeout(function () {
      leave(out ? signIn : function () { window.location.replace('/'); });
    }, LEAVE_LATEST_MS);
    answer.then(function (res) {
      // The redirect is the session ended; a 401, one that had already ended.
      if (res.ok || res.type === 'opaqueredirect' || res.status === 401) {
        out = true;
        both();
      } else {
        leave(asToday);
      }
    }, function () { leave(asToday); });
  }
  window.MM = window.MM || {};
  window.MM.logOut = logOut;

  // Back from the history after log-out: what it took away comes back. On every page, Watch too,
  // which has no menu.
  window.addEventListener('pageshow', function (e) {
    if (e.persisted) document.documentElement.classList.remove('is-leaving', 'is-leaving-flat');
  });

  var menu = document.getElementById('profile-menu');
  if (!menu) return;

  var phone = window.matchMedia('(max-width: 699.98px)');
  var pane = document.getElementById('you');
  var opener = null;
  var held = false;
  var openedAt = 0;
  var SETTLE_MS = 450; // a second tap of the one that opened the sheet comes within this

  var panel = menu.querySelector('.profile-panel');
  var handle = menu.querySelector('.profile-handle');
  var outForm = menu.querySelector('form[action="/api/auth/logout"]');
  if (outForm) {
    outForm.addEventListener('submit', function (e) {
      e.preventDefault();
      logOut(outForm, panel);
    });
  }
  var calm = window.matchMedia('(prefers-reduced-motion: reduce)');
  var SHUT_PX = 80;      // dragged this far down, the sheet shuts
  var FLICK_PX_MS = 0.5; // or flicked down this fast, from 20 px on, over the last bit of the drag
  var FLICK_WINDOW_MS = 80;

  function items() {
    return Array.prototype.slice.call(menu.querySelectorAll('[role="menuitem"]')).filter(function (n) { return !n.hasAttribute('hidden'); });
  }
  function buttonOf(target) {
    return target && target.closest ? target.closest('.profile-btn') : null;
  }
  function isOpen() { return menu.hasAttribute('open'); }

  // A phone's sheet over the whole screen: the bar under it takes no blur (_nav.css).
  function sheet(on) { document.documentElement.classList.toggle('has-nav-sheet', on); }

  function holdPage() {
    held = true;
    window.MM.inertPage.hold(menu);
    document.body.style.overflow = 'hidden';
    sheet(true);
  }

  function releasePage() {
    if (!held) return;
    held = false;
    window.MM.inertPage.release(menu);
    document.body.style.overflow = '';
    sheet(false);
  }

  function open(button, last) {
    opener = button;
    // A drag-close leaves the panel far below: put it back unseen, so every opening rises alike.
    panel.style.transition = 'none';
    panel.style.transform = '';
    void panel.offsetWidth;
    panel.style.transition = '';
    menu.inert = false;
    openedAt = Date.now();
    menu.setAttribute('open', '');
    button.setAttribute('aria-expanded', 'true');
    if (phone.matches) holdPage();
    var list = items();
    list[last ? list.length - 1 : 0].focus();
  }

  function close(returnFocus) {
    if (!isOpen()) return;
    if (drag) { drag = null; panel.style.transition = ''; panel.style.transform = ''; }
    menu.removeAttribute('open');
    releasePage();
    // CSS keeps the menu visible for the fade, so only this keeps it out of focus and the tree.
    menu.inert = true;
    opener.setAttribute('aria-expanded', 'false');
    if (returnFocus) opener.focus({ preventScroll: true });
  }

  document.addEventListener('click', function (e) {
    var button = buttonOf(e.target);
    if (button && pane) {
      window.MM.you.go('profile');
      return;
    }
    if (button) {
      if (isOpen()) close(true); else open(button, false);
      return;
    }
    if (!isOpen()) return;
    // The sheet comes up under the finger, Log out near where the button was.
    if (phone.matches && e.detail && Date.now() - openedAt < SETTLE_MS && menu.contains(e.target)) {
      e.preventDefault();
      return;
    }
    // The sheet's backdrop is the menu's own box around the panel.
    if (e.target === menu || (e.target.closest && e.target.closest('.profile-close'))) close(true);
    else if (e.target.closest && e.target.closest('a[role="menuitem"]')) close(false);
  });

  // iOS sends a tap on the dimmed page to the document's click handler only if the menu has a handler of its own.
  menu.addEventListener('click', function () {});

  document.addEventListener('pointerdown', function (e) {
    if (isOpen() && !menu.contains(e.target) && !buttonOf(e.target)) close(false);
  }, true);

  document.addEventListener('focusin', function (e) {
    if (isOpen() && !menu.contains(e.target) && !buttonOf(e.target)) close(false);
  });

  // Capture, so the page's own shortcuts do not act on a key the menu took.
  document.addEventListener('keydown', function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    // An Escape a layer over the menu has already taken is that layer's alone.
    if (e.key === 'Escape' && e.defaultPrevented) return;
    if (!isOpen()) {
      var button = buttonOf(e.target);
      if (!button || pane || (e.key !== 'ArrowDown' && e.key !== 'ArrowUp')) return;
      e.preventDefault();
      e.stopPropagation();
      open(button, e.key === 'ArrowUp');
      return;
    }
    // Focus goes on from the button, as if the menu had not been there.
    if (e.key === 'Tab') { close(true); return; }
    var list = items();
    var at = list.indexOf(document.activeElement);
    var to = null;
    if (e.key === 'ArrowDown') to = at + 1;
    else if (e.key === 'ArrowUp') to = at < 0 ? list.length - 1 : at - 1;
    else if (e.key === 'Home') to = 0;
    else if (e.key === 'End') to = list.length - 1;
    if (to !== null) list[(to + list.length) % list.length].focus();
    else if (e.key === 'Escape') close(true);
    // A link answers Enter by itself, but not the space bar.
    else if (e.key === ' ' && at >= 0 && list[at].tagName === 'A') list[at].click();
    else return;
    e.preventDefault();
    e.stopPropagation();
  }, true);

  // The handle drags the sheet down after the finger: shut past a distance or a flick, back otherwise.
  var drag = null;
  function dragTo(y) { panel.style.transform = 'translateY(' + Math.max(0, y - drag.y) + 'px)'; }
  if (handle) {
    handle.addEventListener('pointerdown', function (e) {
      if (!isOpen() || !phone.matches || e.button) return;
      drag = { id: e.pointerId, y: e.clientY, pts: [{ y: e.clientY, t: Date.now() }] };
      panel.style.transition = 'none';
      if (handle.setPointerCapture) handle.setPointerCapture(e.pointerId);
    });
    handle.addEventListener('pointermove', function (e) {
      if (!drag || e.pointerId !== drag.id) return;
      drag.pts.push({ y: e.clientY, t: Date.now() });
      dragTo(e.clientY);
    });
    var lift = function (e) {
      if (!drag || e.pointerId !== drag.id) return;
      var far = Math.max(0, e.clientY - drag.y);
      var now = Date.now();
      var pts = drag.pts;
      var ref = pts[pts.length - 1];
      for (var i = 0; i < pts.length; i++) {
        if (pts[i].t >= now - FLICK_WINDOW_MS) { ref = pts[i]; break; }
      }
      var speed = (e.clientY - ref.y) / Math.max(1, now - ref.t);
      var flick = far > 20 && speed > FLICK_PX_MS;
      var back = speed < -FLICK_PX_MS; // flicked back up: keep it open, however far down it was
      drag = null;
      panel.style.transition = '';
      if (e.type === 'pointerup' && !back && (far > SHUT_PX || flick)) {
        if (calm.matches) panel.style.transform = '';
        else panel.style.transform = 'translateY(100%)';
        close(true);
      } else {
        panel.style.transform = '';
      }
    };
    handle.addEventListener('pointerup', lift);
    handle.addEventListener('pointercancel', lift);
    handle.addEventListener('lostpointercapture', lift); // a release that never came
  }

  // A menu becomes a sheet, or a sheet a menu.
  phone.addEventListener('change', function () { close(true); });

  // Once the page has moved under the bar, the brand takes an island of its own.
  // Until the person moves the page it stands where the browser put it back, on a reload or a
  // return: the bar is as it was there at once, with no fade. A press, a touch or a key moves it;
  // so does any scroll once the page has loaded and the frame after (the scrollbar, a jump).
  var bar = document.querySelector('.nav-glass');
  var MOVES = ['wheel', 'touchstart', 'pointerdown', 'keydown'];
  var settled = false;
  function scrolled() { bar.classList.toggle('is-scrolled', window.scrollY > 4); }
  function moved() {
    bar.classList.remove('is-still');
    MOVES.forEach(function (type) { window.removeEventListener(type, moved, true); });
    window.removeEventListener('scroll', scrolledBy);
    window.removeEventListener('load', settle);
  }
  function scrolledBy() { if (settled) moved(); }
  function settle() { window.requestAnimationFrame(function () { settled = true; }); }
  if (bar) {
    bar.classList.add('is-still');
    MOVES.forEach(function (type) {
      window.addEventListener(type, moved, { capture: true, passive: true });
    });
    window.addEventListener('scroll', scrolled, { passive: true });
    window.addEventListener('scroll', scrolledBy, { passive: true });
    if (document.readyState === 'complete') settle(); else window.addEventListener('load', settle);
    scrolled();
  }

  // The island at the end swells round the item lit in it, its edge growing out into one outline
  // with the item's (.nav-swell, _nav.css): the item under a mouse, else the keyboard's, else one
  // whose panel is open below the bar. Never with reduced motion or forced colours, under a
  // sheet or the pane over the bar, or while the search field has the focus.
  var swellLayer = bar && bar.querySelector('.nav-swell');
  var swellIsle = bar && bar.querySelector('.nav-end');
  if (swellLayer && swellIsle && window.ResizeObserver && window.MutationObserver) swellIn(swellLayer, swellIsle);

  function swellIn(layer, isle) {
    var LIT = '.space-meter, .dl-chip, .profile-btn';
    var html = document.documentElement;
    var forced = window.matchMedia('(forced-colors: active)');
    var blob = layer.querySelector('.nav-swell__blob');
    var body = layer.querySelector('.nav-swell__isle');
    var goo = layer.querySelector('filter');
    // A spring a little under critical: a few per cent past, at rest in about a third of a second.
    var K = 380;
    var C = 2 * 0.68 * Math.sqrt(K);
    var x = spring();
    var w = spring();
    var h = spring();
    var hover = null;
    var keyed = null;
    var on = false;
    var frame = 0;
    var last = 0;
    var placed = '';

    function spring() { return { v: 0, vel: 0, to: 0 }; }
    function step(s, dt) {
      s.vel += (K * (s.to - s.v) - C * s.vel) * dt;
      s.v += s.vel * dt;
    }
    function snap(s, v) { s.v = s.to = v; s.vel = 0; }
    function resting(s) { return Math.abs(s.to - s.v) < 0.05 && Math.abs(s.vel) < 0.05; }
    function itemOf(node) {
      var item = node && node.closest ? node.closest(LIT) : null;
      return item && isle.contains(item) ? item : null;
    }
    // Under a still mouse the chip's slot may close, or an item leave the page: it is no longer lit.
    function gone(item) { return !item.isConnected || !!item.closest('.dl-chip-slot:not(.is-on)'); }

    // Where the island fades, or something covers it, the swell goes at once rather than sinking back.
    function barred() {
      var focus = document.activeElement;
      return calm.matches || forced.matches || html.classList.contains('is-leaving') || html.classList.contains('has-nav-sheet') ||
        (pane && pane.classList.contains('is-open')) || !!(focus && focus.closest && focus.closest('.watch-search'));
    }
    function target() {
      if (hover && gone(hover)) hover = null;
      if (hover || keyed) return hover || keyed;
      return phone.matches ? null : isle.querySelector('[aria-expanded="true"]');
    }

    function schedule() {
      if (!frame) frame = window.requestAnimationFrame(tick);
    }

    function off() {
      on = false;
      last = 0;
      bar.classList.remove('is-swelled');
    }

    function px(n) { return n.toFixed(2) + 'px'; }
    function rect(el, left, top, width, height) {
      el.setAttribute('x', left.toFixed(2));
      el.setAttribute('y', top.toFixed(2));
      el.setAttribute('width', width.toFixed(2));
      el.setAttribute('height', height.toFixed(2));
      el.setAttribute('rx', (Math.min(width, height) / 2).toFixed(2));
    }

    function tick(now) {
      frame = 0;
      if (barred()) { if (on) off(); return; }
      var t = target();
      if (!t && !on) return;
      // Every measure before any change, so a frame lays the page out once.
      var B = bar.getBoundingClientRect();
      var R = isle.getBoundingClientRect();
      var T = t ? t.getBoundingClientRect() : null;
      if (!R.width || (T && !T.width)) { off(); return; }
      var dt = last ? Math.min(0.05, (now - last) / 1000) : 1 / 60;
      last = now;
      var hidden = Math.max(8, R.height - 24);
      var grown = R.height + 10;
      if (T) {
        var mid = T.left + T.width / 2 - B.left;
        // Out of sight inside the island, it starts under its item; once out, it slides to the next.
        if (!on || h.v <= hidden + 1) {
          snap(x, mid);
          snap(w, Math.max(T.width - 14, hidden));
          snap(h, hidden);
        }
        x.to = mid;
        w.to = Math.max(T.width + 10, grown);
        h.to = grown;
      } else {
        w.to = hidden;
        h.to = hidden;
      }
      // Four short steps: one of a slow frame's whole length shakes before it rests.
      for (var n = 0; n < 4; n++) { step(x, dt / 4); step(w, dt / 4); step(h, dt / 4); }
      if (!T && h.v <= hidden + 0.5) { off(); return; }

      var ix = R.left - B.left;
      var iy = R.top - B.top;
      var bh = h.v;
      var bw = Math.max(w.v, bh);
      var bx = x.v - bw / 2;
      var by = iy + R.height / 2 - bh / 2;
      var at = [ix, iy, R.width, R.height].join();
      if (at !== placed) {
        placed = at;
        layer.style.setProperty('--ix', px(ix));
        layer.style.setProperty('--iy', px(iy));
        layer.style.setProperty('--iw', px(R.width));
        layer.style.setProperty('--ih', px(R.height));
        rect(body, ix, iy, R.width, R.height);
        goo.setAttribute('x', ix - 40);
        goo.setAttribute('y', iy - 30);
        goo.setAttribute('width', R.width + 80);
        goo.setAttribute('height', R.height + 60);
      }
      layer.style.setProperty('--bx', px(bx));
      layer.style.setProperty('--by', px(by));
      layer.style.setProperty('--bw', px(bw));
      layer.style.setProperty('--bh', px(bh));
      rect(blob, bx, by, bw, bh);
      if (!on) {
        on = true;
        bar.classList.add('is-swelled');
      }
      // At rest the frames stop, and the next move's first frame starts its clock afresh.
      if (resting(x) && resting(w) && resting(h)) last = 0;
      else schedule();
    }

    // A mouse's alone: a finger's tap lights its item as it presses (:active).
    document.addEventListener('pointerover', function (e) {
      if (e.pointerType !== 'mouse' && e.pointerType !== 'pen') return;
      // Between two items the island keeps the last; off it, it lets go.
      var item = isle.contains(e.target) ? itemOf(e.target) || hover : null;
      if (item !== hover) { hover = item; schedule(); }
    });
    document.addEventListener('pointerout', function (e) {
      if (!e.relatedTarget && hover) { hover = null; schedule(); }
    });
    document.addEventListener('focusin', function (e) {
      var item = itemOf(e.target);
      keyed = item && item === e.target && item.matches(':focus-visible') ? item : null;
      schedule();
    });
    document.addEventListener('focusout', function () {
      if (keyed) { keyed = null; schedule(); }
    });
    var watch = new window.MutationObserver(schedule);
    watch.observe(isle, { attributes: true, subtree: true, attributeFilter: ['aria-expanded'] });
    watch.observe(html, { attributes: true, attributeFilter: ['class'] });
    if (pane) watch.observe(pane, { attributes: true, attributeFilter: ['class'] });
    var moved = new window.ResizeObserver(function () { if (on) schedule(); });
    moved.observe(isle);
    moved.observe(bar);
    [phone, calm, forced].forEach(function (query) {
      if (query.addEventListener) query.addEventListener('change', schedule);
    });
  }

  var button = document.querySelector('.profile-btn');
  var name = button.getAttribute('aria-label');
  if (pane) {
    button.setAttribute('aria-haspopup', 'dialog');
    button.setAttribute('aria-controls', 'you');
  }

  // Kept for each person, since people share a browser.
  var who = button.querySelector('.profile-btn-name');
  var SEEN_KEY = 'mm:ready-seen:' + (who ? who.textContent.trim() : '');
  // The menu's line of what is ready, there only while some is new: Downloading is not in the menu.
  var readyLine = document.createElement('a');
  readyLine.className = 'profile-item';
  readyLine.id = 'profile-ready';
  readyLine.setAttribute('role', 'menuitem');
  readyLine.setAttribute('tabindex', '-1');
  readyLine.setAttribute('href', '/?dl=1');
  readyLine.setAttribute('data-dl-open', '');
  readyLine.setAttribute('hidden', '');
  if (window.MM && window.MM.dom) readyLine.appendChild(window.MM.dom.icon('i-play'));
  var readyWords = readyLine.appendChild(document.createElement('span'));
  var menuItems = document.getElementById('profile-menu-items');
  menuItems.insertBefore(readyLine, menuItems.firstChild);
  var shown = null; // the last state drawn
  var seen = (function () {
    try {
      var kept = JSON.parse(window.localStorage.getItem(SEEN_KEY));
      return Array.isArray(kept) ? kept : [];
    } catch (e) { return []; }
  })();

  function keepSeen(keys) {
    seen = keys;
    try { window.localStorage.setItem(SEEN_KEY, JSON.stringify(keys)); } catch (e) { /* not kept */ }
  }

  // Only what this person asked for: everybody's is on Watch and Downloads.
  function ownOf(state) {
    return (state.items || []).filter(function (item) { return item.mine === true; });
  }

  function playable(item) { return item.state === 'ready' && item.playable !== false; }

  // The title open now, by the address the Watch page gives it, or its own page's.
  function isOpenNow(item) {
    var address = window.MMWatch && window.MMWatch.address;
    var at = /^#title=([^&]+)/.exec((address ? address.location() : window.location).hash || '');
    var ref = null;
    try { ref = at && decodeURIComponent(at[1]); } catch (e) { /* not a title */ }
    if (ref && (ref === item.ref || ref === item.tmdb_ref)) return true;
    return !!item.href && item.href.indexOf('#') < 0 && item.href === window.location.pathname;
  }

  /* How many of this person's own that are ready have not been seen. Only those the answer lists
     are counted, since Downloading shows no more than that. */
  function unseenOf(state) {
    var ready = ownOf(state).filter(playable);
    var keys = ready.map(function (item) { return item.key; });
    var now = seen.concat(ready.filter(isOpenNow).map(function (item) { return item.key; }));
    // An answer that lists nothing while some are there says nothing of what is no longer ready.
    var listed = !state.lost && Array.isArray(state.items) && (state.items.length > 0 || !state.summary.total);
    if (listed) now = now.filter(function (key) { return keys.indexOf(key) >= 0; });
    now = now.filter(function (key, i) { return now.indexOf(key) === i; });
    if (now.join('\n') !== seen.join('\n')) keepSeen(now);
    return keys.filter(function (key) { return seen.indexOf(key) < 0; }).length;
  }

  function see(keys) {
    var more = (keys || []).filter(function (key) { return seen.indexOf(key) < 0; });
    if (!more.length) return;
    keepSeen(seen.concat(more));
    if (shown) drawDownloads(shown);
  }
  document.addEventListener('mm:ready-shown', function (e) { see(e.detail && e.detail.keys); });
  function looked() { if (shown) drawDownloads(shown); }
  window.addEventListener('hashchange', looked);
  window.addEventListener('popstate', looked);
  // A title opened on Watch changes the address with no event of its own.
  document.addEventListener('click', function () { window.setTimeout(looked, 0); });

  /* ── The download pill: a viewer's only while one of their own is on its way; an admin's always,
     lit while anything is. It opens the downloads panel (dl-panel.js). ── */

  var chipSlot = document.querySelector('.dl-chip-slot');
  var chip = chipSlot && chipSlot.querySelector('.dl-chip');
  var pop = document.getElementById('dl-pop');
  var popList = pop && pop.querySelector('.dl-pop__list');
  var popPanel = pop && pop.querySelector('.dl-pop__panel');
  var admin = !!pop && pop.hasAttribute('data-admin');
  var READY_MS = 10000; // how long the chip says one is ready
  var COMING = ['downloading', 'almost_ready', 'queued', 'needs_attention', 'finding_copy'];
  var LOOKING = ['searching', 'stuck'];
  var before = null; // key -> whether it was ready to play, as the last answer had it
  var moment = null; // the one just ready, while the chip says so
  var momentTimer = null;
  var popHeld = false;
  var popOpener = null;

  // Only an address of this site: what the answer says is opened as a link.
  function safeHref(href) {
    return typeof href === 'string' && href.charAt(0) === '/' && href.charAt(1) !== '/' && href.charAt(1) !== '\\' ? href : '/?dl=1';
  }

  /* The pill's time left: "<1m", "12 min", "1 h 5 min". */
  function short(minutes) {
    if (minutes < 1) return '<1m';
    if (minutes < 60) return minutes + ' min';
    return Math.floor(minutes / 60) + ' h' + (minutes % 60 ? ' ' + minutes % 60 + ' min' : '');
  }

  var el = window.MM.dom.el;

  function popOpen() { return !!pop && pop.hasAttribute('open'); }

  // A dialog opened from the panel, such as Abandon's, holds it inert while it is over it.
  function popCovered() {
    for (var node = pop; node && node.nodeType === 1; node = node.parentNode) if (node.inert) return true;
    return false;
  }

  function openPop(opener) {
    if (!pop || popOpen()) return;
    if (isOpen()) close(false);
    popOpener = opener;
    pop.inert = false;
    pop.setAttribute('open', '');
    chip.setAttribute('aria-expanded', 'true');
    if (phone.matches) {
      popHeld = true;
      window.MM.inertPage.hold(pop);
      document.body.style.overflow = 'hidden';
      sheet(true);
    }
    if (window.MM.dlPanel && popList) window.MM.dlPanel.open(popList, admin);
    (popPanel || pop).focus({ preventScroll: true });
  }

  function closePop(returnFocus) {
    if (!popOpen()) return;
    pop.removeAttribute('open');
    pop.inert = true;
    chip.setAttribute('aria-expanded', 'false');
    if (window.MM.dlPanel) window.MM.dlPanel.close();
    if (popHeld) {
      popHeld = false;
      window.MM.inertPage.release(pop);
      document.body.style.overflow = '';
      sheet(false);
    }
    var back = popOpener && popOpener !== chip && popOpener.isConnected ? popOpener : chipSlot.classList.contains('is-on') ? chip : null;
    if (returnFocus && back) back.focus({ preventScroll: true });
  }

  function go(href) { window.location.assign(safeHref(href)); }

  function plainClick(e) { return !e.defaultPrevented && !e.button && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey; }

  if (chip && pop) {
    chip.addEventListener('click', function (e) {
      if (moment && e.target.closest && e.target.closest('.dl-chip__play')) { go(moment.href); return; }
      if (popOpen()) closePop(true); else openPop(chip);
    });
    pop.addEventListener('click', function (e) {
      // The sheet's dim is the box round its panel.
      if (e.target === pop || (e.target.closest && e.target.closest('.dl-pop__close'))) closePop(true);
      else {
        // A link out to another tab leaves the panel as it is.
        var followed = e.target.closest && e.target.closest('a');
        if (followed && followed.getAttribute('target') !== '_blank') closePop(false);
      }
    });
    // Every way to Downloads, <a href="/?dl=1" data-dl-open>, opens the panel over the page.
    document.addEventListener('click', function (e) {
      var link = e.target && e.target.closest ? e.target.closest('[data-dl-open]') : null;
      if (!link || pop.contains(link) || !plainClick(e)) return;
      e.preventDefault();
      if (popOpen()) closePop(false);
      // Opened under the Profile pane it would show nothing: the pane goes first, then the panel.
      // The pane may ask about unsaved changes first; a press or a key anywhere but on that
      // question's answer means it was kept open, and the panel is no longer wanted.
      if (pane && window.MM.you && pane.classList.contains('is-open')) {
        var later = function () { forget(); openPop(link); };
        var kept = function (ev) { if (!(ev.target && ev.target.closest && ev.target.closest('.ui-confirm-overlay'))) forget(); };
        var forget = function () {
          document.removeEventListener('mm:you-hidden', later);
          document.removeEventListener('pointerdown', kept, true);
          document.removeEventListener('keydown', kept, true);
        };
        document.addEventListener('mm:you-hidden', later);
        document.addEventListener('pointerdown', kept, true);
        document.addEventListener('keydown', kept, true);
        window.MM.you.close();
        return;
      }
      openPop(link);
    });
    document.addEventListener('pointerdown', function (e) {
      if (popOpen() && !popCovered() && !pop.contains(e.target) && !chip.contains(e.target)) closePop(false);
    }, true);
    document.addEventListener('focusin', function (e) {
      if (popOpen() && !popCovered() && !pop.contains(e.target) && !chip.contains(e.target) && e.target !== popOpener) closePop(false);
    });
    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape' || e.defaultPrevented || !popOpen() || popCovered()) return;
      e.preventDefault();
      e.stopPropagation();
      closePop(true);
    }, true);
    phone.addEventListener('change', function () { closePop(false); });
    // Back brings the page as it was left; the first showing may be one that opened it.
    window.addEventListener('pageshow', function (e) { if (e.persisted) closePop(false); });
    // The old address of Downloads, /?dl=1, and its own, /downloads, open the panel, and leave the address as the page's own.
    var onPath = window.location.pathname === '/downloads';
    var asked = onPath || /[?&]dl=1(&|$)/.test(window.location.search || '');
    if (asked) {
      if (window.history && window.history.replaceState) {
        var rest = (window.location.search || '').slice(1).split('&').filter(function (p) { return p && p !== 'dl=1'; }).join('&');
        window.history.replaceState(window.history.state, '', (onPath ? '/' : window.location.pathname) + (rest ? '?' + rest : '') + (window.location.hash || ''));
      }
      openPop(null);
    }
  }

  /* *overall*: how far along all that still downloads is, and the time of the last to finish, as
     the answer's summary says it of every one of them, listed or not. */
  function drawChip(own, overall) {
    if (!chip) return;
    var going = own.filter(function (item) { return COMING.indexOf(item.state) >= 0; });
    var looking = own.filter(function (item) { return LOOKING.indexOf(item.state) >= 0; });
    var kind = moment ? 'ready' : going.length ? 'dl' : looking.length ? 'look' : '';
    var importing = function (item) { return window.MM.downloading.importing(item.state, item.percent); };
    // What still downloads, and its share: the words say it, and the ring draws it.
    var down = going.filter(function (item) { return item.state === 'downloading' && !importing(item); });
    var share = down.length && overall ? overall.percent : 0;
    var alert = own.some(function (item) { return item.state === 'needs_attention'; });
    var some = admin ? ' titles' : ' of yours';
    var words = '';
    if (kind === 'ready') words = moment.title + ' is ready to watch';
    else if (kind === 'dl') {
      // Each part is said apart: what downloads, with its share, what imports, what waits its
      // turn and what Radarr or Sonarr will not import.
      var parts = [];
      // [the group, how it is said first, after another, of several after another, of several first]
      [
        [down, 'Downloading {}, ' + share + '%', null, null],
        [going.filter(importing), 'Importing {}', '{} is importing', '{} are importing'],
        [going.filter(function (item) { return item.state === 'queued'; }),
          'Waiting to download {}', '{} is waiting to download', '{} are waiting to download'],
        [going.filter(function (item) { return item.state === 'finding_copy'; }),
          'Finding another copy of {}', 'finding another copy of {}', 'finding other copies of {}', 'Finding other copies of {}'],
        [going.filter(function (item) { return item.state === 'needs_attention'; }), null, '{} needs attention', '{} need attention']
      ].forEach(function (g) {
        var list = g[0];
        if (!list.length) return;
        var who = list.length === 1 ? list[0].title : list.length + some;
        var form = parts.length || !g[1] ? (list.length === 1 ? g[2] : g[3]) : list.length > 1 && g[4] || g[1];
        parts.push(form.replace('{}', who));
      });
      words = parts.join('; ');
      if (looking.length) words += '; still searching for ' + looking.length;
    } else if (kind === 'look') words = 'Searching for ' + (looking.length === 1 ? looking[0].title : looking.length + some) + ', no copy found yet';
    else if (admin) words = 'Nothing downloading';
    ['ready', 'dl', 'look'].forEach(function (k) { chip.classList.toggle('is-' + k, kind === k); });
    chip.classList.toggle('is-alert', alert && kind !== 'ready');
    chip.querySelector('.dl-chip__name').textContent = moment ? moment.title : '';
    // Overall, as the row says each: "64% · 12 min", the time of the last to finish.
    var say = chip.querySelector('.dl-chip__say');
    if (say) {
      say.textContent = '';
      if (kind === 'dl' && down.length && overall) {
        say.appendChild(el('b', '', share + '%'));
        if (typeof overall.minutes_left === 'number') say.appendChild(el('span', '', ' · ' + short(overall.minutes_left)));
      }
    }
    // A little at least, so the ring shows it has begun; none where nothing downloads.
    chip.style.setProperty('--dl-p', String(kind === 'dl' && down.length ? Math.max(share, 4) : 0));
    var on = !!kind || admin;
    // A chip about to go takes the focus with it: it goes on to the profile button beside it, once
    // the list is closed, as the phone's sheet holds the rest of the page inert while open.
    var focus = document.activeElement;
    var had = !on && focus && (chip.contains(focus) || (pop && pop.contains(focus) && popOpener === chip));
    if (!on && popOpener === chip) closePop(false);
    if (had) button.focus({ preventScroll: true });
    chipSlot.classList.toggle('is-on', on);
    chip.tabIndex = on ? 0 : -1;
    if (on) {
      var told = words + (alert && kind !== 'dl' && kind !== 'ready' ? '; needs attention' : '');
      chip.setAttribute('aria-label', told + (admin ? '. Downloads' : '. Your downloads'));
      chip.setAttribute('title', told);
      chipSlot.style.width = '';
      chipSlot.style.width = chip.offsetWidth + 'px';
    } else {
      chip.removeAttribute('title');
      chip.removeAttribute('aria-label');
      chipSlot.style.width = '';
    }
  }

  function endMoment() {
    window.clearTimeout(momentTimer);
    moment = null;
    if (shown) drawDownloads(shown);
  }

  var DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

  /* When they asked, by the day: "today", "yesterday", "on Tuesday" within the week, else
     "on 3 November"; "" when not known. */
  function askedOn(iso) {
    var at = new Date(typeof iso === 'string' ? iso : NaN);
    if (isNaN(at.getTime())) return '';
    var now = new Date(Date.now());
    var day = function (d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime(); };
    var ago = Math.round((day(now) - day(at)) / 86400000);
    if (ago <= 0) return 'today';
    if (ago === 1) return 'yesterday';
    if (ago < 7) return 'on ' + DAYS[at.getDay()];
    return 'on ' + at.getDate() + ' ' + MONTHS[at.getMonth()];
  }

  /* The ready toast as the bar shows it: the title's poster, when they asked for it, and a way to
     close it besides Play. */
  function dressToast(node, item) {
    var feedback = window.UIFeedback;
    var words = node && node.querySelector && node.querySelector('.ui-toast__msg');
    if (!words) return;
    node.classList.add('ui-toast--ready');
    var play = node.querySelector('.ui-toast__action');
    if (play && window.MM && window.MM.dom) play.insertBefore(window.MM.dom.icon('i-play'), play.firstChild);
    if (item.poster_url && safeHref(item.poster_url) === item.poster_url) {
      var img = el('img', 'ui-toast__poster');
      img.alt = '';
      img.src = item.poster_url;
      node.insertBefore(img, node.firstChild);
    }
    var when = askedOn(item.asked_at);
    if (when) words.appendChild(el('span', 'ui-toast__sub', 'You asked for it ' + when));
    var shut = node.appendChild(el('button', 'ui-toast__close'));
    shut.type = 'button';
    shut.setAttribute('aria-label', 'Close');
    if (window.MM && window.MM.dom) shut.appendChild(window.MM.dom.icon('i-xmark'));
    shut.addEventListener('click', function () { if (feedback.dismiss) feedback.dismiss(node); });
  }

  /* One of this person's own that this tab saw on its way and that is now ready: the chip says
     so for a while, and a toast offers to play it. */
  function noticeReady(state) {
    if (state.lost) return;
    var own = ownOf(state);
    var now = {};
    own.forEach(function (item) { now[item.key] = playable(item); });
    var done = before ? own.filter(function (item) { return now[item.key] && before[item.key] === false; }) : [];
    before = now;
    var item = done[0];
    if (!item) return;
    window.clearTimeout(momentTimer);
    moment = { title: item.title, href: item.href };
    momentTimer = window.setTimeout(endMoment, READY_MS);
    var feedback = window.UIFeedback;
    if (feedback) {
      dressToast(feedback.toast(item.title + ' is ready', {
        variant: 'success',
        action: { label: 'Play', onClick: function () { go(item.href); } }
      }), item);
    }
  }

  function drawDownloads(state) {
    shown = state;
    var fresh = unseenOf(state);
    var told = fresh > 0 && !state.lost;
    var words = fresh + ' ready to watch';
    button.setAttribute('aria-label', name + (told ? ', ' + words : ''));
    readyLine.toggleAttribute('hidden', !told);
    if (told) readyWords.textContent = words;
    drawChip(state.signedOut ? [] : admin ? state.items || [] : ownOf(state), state.summary && state.summary.downloading);
  }
  if (window.MM && window.MM.downloading) {
    window.MM.downloading.subscribe(function (state) {
      noticeReady(state);
      drawDownloads(state);
    });
  }

  // A changed picture is loaded, at the size each place draws it, before it takes the place of the one on show; the last change wins.
  var newest = null;
  document.addEventListener('mm:avatar', function (e) {
    var change = newest = {};
    var url = e.detail.url;
    document.querySelectorAll('.profile-btn .avatar, .profile-who .avatar').forEach(function (avatar) {
      var picture = new Image();
      picture.onload = function () {
        if (change !== newest) return;
        var img = document.createElement('img');
        img.alt = '';
        img.src = picture.src;
        img.className = 'is-new';
        avatar.className = 'avatar avatar--pic';
        avatar.textContent = '';
        avatar.appendChild(img);
      };
      // The sizes the server keeps: 96 for the bar's button, 224 for the menu's head.
      var size = avatar.closest('.profile-btn') ? 96 : 224;
      picture.src = url.indexOf('/api/avatars/') === 0 ? url + (url.indexOf('?') < 0 ? '?' : '&') + 's=' + size : url;
    });
  });

  // Back brings the page as it was left, open menu and all.
  window.addEventListener('pageshow', function () { close(false); });
})();
