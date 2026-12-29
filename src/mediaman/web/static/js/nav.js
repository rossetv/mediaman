/* Profile menu. On Watch the profile button opens the pane over it (watch/you.js) instead, and
 * the storage meter opens Disk space there.
 * Elsewhere, a press on the profile button, or an arrow
 * key on it, opens the menu; arrows, Home and End move in it; Escape, Tab, a press
 * outside, focus moving away and the sheet's Close button close it. Below 700 px it
 * is a bottom sheet: the rest of the page is inert and does not scroll under it. The
 * fade is CSS; the open state changes at once, and a closed menu is inert while it fades.
 * The download chip beside the button, and what the menu says is ready, are downloads/chip.js. */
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

  // The storage meter opens Disk space in the pane, ahead of any other listener of its press.
  // Without the pane, the press is left to them.
  document.addEventListener('click', function (e) {
    var meter = e.target && e.target.closest ? e.target.closest('.space-meter') : null;
    if (!meter || !window.MM.you) return;
    e.preventDefault();
    e.stopPropagation();
    window.MM.you.go('storage', { opener: meter });
  }, true);

  // A shared page's pill swells round the pointer as the bar's islands do (core/swell.js).
  var sharePill = document.querySelector('.share-bar .btn');
  if (sharePill && window.MM.swell) window.MM.swell.attach(sharePill);

  // The page says when the focus is in a bar that stays in sight, whose scroll padding would
  // scroll the page for it (_watch_search.css, _panel_activity.css).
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
  var dropDrag = dragShut(handle, panel, isOpen, function () { close(true); });
  window.MM.dragShut = dragShut; // the Downloads sheet's too (downloads/panel.js)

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
    atRest(panel);
    menu.inert = false;
    // A phone's sheet comes up under the finger, Log out near where the button was.
    if (phone.matches) window.MM.dom.placed(menu);
    menu.setAttribute('open', '');
    button.setAttribute('aria-expanded', 'true');
    if (phone.matches) holdPage();
    var list = items();
    list[last ? list.length - 1 : 0].focus();
  }

  function close(returnFocus) {
    if (!isOpen()) return;
    dropDrag();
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

  /* A phone sheet's *handle* drags its *panel* down after the finger: shut past a distance or a
     flick, back otherwise. Returns what lets go of a drag under way, for a sheet shut another way. */
  function dragShut(handle, panel, shown, shut) {
    var drag = null;
    function letGo() { if (drag) { drag = null; panel.style.transition = ''; panel.style.transform = ''; } }
    if (!handle) return letGo;
    handle.addEventListener('pointerdown', function (e) {
      if (!shown() || !phone.matches || e.button) return;
      drag = { id: e.pointerId, y: e.clientY, pts: [{ y: e.clientY, t: Date.now() }] };
      panel.style.transition = 'none';
      if (handle.setPointerCapture) handle.setPointerCapture(e.pointerId);
    });
    handle.addEventListener('pointermove', function (e) {
      if (!drag || e.pointerId !== drag.id) return;
      drag.pts.push({ y: e.clientY, t: Date.now() });
      panel.style.transform = 'translateY(' + Math.max(0, e.clientY - drag.y) + 'px)';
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
        // Reduced motion: it is gone from where it was let go, never springing back up first.
        if (!calm.matches) panel.style.transform = 'translateY(100%)';
        shut();
      } else {
        panel.style.transform = '';
      }
    };
    handle.addEventListener('pointerup', lift);
    handle.addEventListener('pointercancel', lift);
    handle.addEventListener('lostpointercapture', lift); // a release that never came
    return letGo;
  }

  /* A drag-close leaves a panel far below: put it back unseen, so every opening rises alike. */
  function atRest(node) {
    node.style.transition = 'none';
    node.style.transform = '';
    void node.offsetWidth;
    node.style.transition = '';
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

  // Each island swells round what the pointer is on (core/swell.js): the brand, the way back to
  // Watch or the search field while it is shut, and at the end the item under a mouse, else the
  // keyboard's, else one whose panel is open below the bar. Never under a sheet or the pane over
  // the bar, as the page goes, or while the search field has the focus.
  if (bar && window.MM.swell && window.MutationObserver) swellIn();

  function swellIn() {
    var html = document.documentElement;
    var end = bar.querySelector('.nav-end');
    var search = bar.querySelector('.watch-search');
    function barred() {
      var focus = document.activeElement;
      return html.classList.contains('is-leaving') || html.classList.contains('has-nav-sheet') ||
        (pane && pane.classList.contains('is-open')) || !!(focus && focus.closest && focus.closest('.watch-search'));
    }
    var swells = [];
    var brand = bar.querySelector('.brand');
    if (brand) swells.push(window.MM.swell.attach(brand, { skin: '::before', barred: barred }));
    var back = bar.querySelector('.nav-back');
    if (back) swells.push(window.MM.swell.attach(back, { barred: barred }));
    if (search) {
      swells.push(window.MM.swell.attach(search, {
        skin: '::before',
        barred: function () { return barred() || search.classList.contains('is-open'); },
      }));
    }
    if (end) {
      swells.push(window.MM.swell.attach(end, {
        items: function () { return Array.prototype.slice.call(end.querySelectorAll('.space-meter, .dl-chip, .profile-btn')); },
        held: function () { return phone.matches ? null : end.querySelector('[aria-expanded="true"]'); },
        barred: barred,
      }));
    }
    function update() { swells.forEach(function (s) { s.update(); }); }
    var watch = new window.MutationObserver(update);
    if (end) watch.observe(end, { attributes: true, subtree: true, attributeFilter: ['aria-expanded', 'class'] });
    if (search) watch.observe(search, { attributes: true, attributeFilter: ['class'] });
    watch.observe(html, { attributes: true, attributeFilter: ['class'] });
    if (pane) watch.observe(pane, { attributes: true, attributeFilter: ['class'] });
    if (phone.addEventListener) phone.addEventListener('change', update);
  }

  if (pane) {
    var button = document.querySelector('.profile-btn');
    button.setAttribute('aria-haspopup', 'dialog');
    button.setAttribute('aria-controls', 'you');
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
