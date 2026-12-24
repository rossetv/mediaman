/* Watch page: a card rested on with the mouse grows into a short preview of its
 * title. It works from what every poster card carries
 * (.watch-card__link, data-title-ref or a Continue watching card's
 * data-dismiss-ref), so a row or grid that draws cards needs nothing more; a downloading
 * card (.dw__link) opens one the same way, and so does a card at the lead's foot
 * (.watch-lead__go). One of those that plays (data-play) shows the title itself from the
 * saved place (watch/hover-play.js), where the others show a trailer.
 * A finger held still on a card opens it too, as wide as a phone allows; it stays once the
 * finger lifts, and a tap outside it, a scroll or Escape closes it. A keyboard or a screen
 * reader has what is in it from the card and the title detail. Find more like this is in the
 * detail alone, which a Continue watching card, as it plays, does not open.
 * A scroll down over it opens it into the title's page, which follows the hand.
 * Needs watch/core.js, watch/keep.js, watch/card-tools.js, watch/marks.js, watch/spotlight.js (whose
 * Get button it draws), watch/detail.js, watch/carry.js, watch/hover-play.js and ratings.js.
 */
(function () {
  'use strict';

  var watch = window.MMWatch;
  var core = watch && watch.core;
  if (!core || !window.matchMedia) return;

  var el = core.el;
  var icon = window.MM.dom.icon;
  var safePath = core.safePath;

  var LINK = '.watch-card__link, .dw__link, .watch-lead__go'; // what a mouse rests on and a finger holds
  var PICTURE = '.watch-card__poster, .watch-lead__pic';
  var PLAYS = 'a[href^="/watch/play/"], [data-play-on]';
  var REF_RE = /^[a-z]+(-[a-z]+)?-[0-9]{1,18}$/;
  var PICK_RE = /^(rec|pick)-[0-9]{1,10}$/;
  var LIBRARY_RE = /^(?:movie|show)-([0-9]+)$/;
  var YOUTUBE_KEY_RE = /^[A-Za-z0-9_-]{11}$/;
  var TRAILER_ORIGIN = 'https://www.youtube-nocookie.com';
  var TRAILERS_OFF = 'mm.watch.hover-trailers';
  var SCROLLED = 'mm.watch.preview-scrolled'; // one was scrolled open, so the hint is not needed

  var INTENT_MS = 350;      // how long the mouse rests on a card
  var WARM_MS = 160;        // the same, just after another preview
  var WARM_FOR_MS = 500;
  var FAST = 0.35;          // px per ms: passing over, not resting
  var SPEED_OVER_MS = 120;
  var WAIT_MS = 200;        // how long the opening waits for the reply
  var GRACE_MS = 110;       // how long the mouse may be off it
  var SETTLE_MS = 200;      // after a scroll, cards move under a mouse that does not
  var TRAILER_AFTER_MS = 1200;
  var TRAILER_STUCK_MS = 4000; // without its player moving on
  var LISTEN_MS = 250;
  var FADE_MS = 100;        // the stream's picture gives way to the still (_watch_preview.css)
  var HOLD_MS = 1500;       // how long the detail keeps the preview's picture, at most
  var FAILED_FOR_MS = 60000;
  var KEPT_FOR_MS = 300000; // what a title says of its progress and download goes stale
  var DWELL_MS = 130;       // a mouse resting on the thumb
  var OWN_CLICK_MS = 500;   // a press on it once it has opened by itself
  var LOWER_MS = 420;       // a mouse off the levels
  var HELD = 100;           // titles remembered
  var SLACK_MS = 60;        // past a motion's own length, for one a busy page starts late
  var GAP_MS = 180;         // wheel events less apart are one scroll
  var READY_MS = 100;       // how long it has stood open, to have been seen, before a scroll opens it
  var REST_MS = 170;        // a scroll that has stopped short of opening it
  var NOTCH_REST_MS = 520;  // the same of a wheel, whose next notch may be half a second away
  var PRESS_MS = 450;       // a finger held on a poster, short of the phone's own long press
  var PRESS_PX = 10;        // a finger that moves further is scrolling
  var FINGER_W = 430;       // the widest a finger's preview is
  var NARROW_W = 370;       // narrower, its buttons take two rows

  var live = null;     // the preview open
  var closing = null;  // the one folding back into its card
  var armed = null;    // the card about to be previewed
  var armTimer = null;
  var waitTimer = null;
  var closeTimer = null;
  var warmUntil = 0;
  var scrolledAt = -SETTLE_MS;
  var pos = null;      // where the mouse was last, unless the view has changed since
  var trail = [];
  var flight = null;   // the one request on its way: { ref, ctrl, promise }
  var kept = new Map();   // replies by ref: { data, at }
  var failedAt = new Map();
  var refusedAt = 0;   // the server asked for a pause
  var badTrailers = new Map();
  var carried = null;  // the preview on its way to its title's page, or back: { p, motion, stage }
  var held = null;     // the one whose picture stays over the page it became
  var shown = [];      // every one on the page, those fading or handed over with it
  var swallow = false; // the click of a press that hurried it
  var telling = false; // this preview is saying that its title was asked for
  var stream = null;   // the scroll under way: see ownerOf
  var touch = null;    // a finger on a poster, not yet held long enough: { link, id, x, y, timer }
  var eat = false;     // the click of a finger that held, or of the tap that closed its preview

  function now() { return performance.now(); }

  /* A page may be open for days: the latest of each are enough. */
  function hold(map, key, value) {
    map.delete(key);
    map.set(key, value);
    if (map.size > HELD) map.delete(map.keys().next().value);
  }

  function mouse() { return window.matchMedia('(hover: hover) and (pointer: fine)').matches; }

  /* Something is open over *link*'s card (the detail, a dialog or a menu), or a grid carries the
     cards. The detail covers the page's cards, not its own. */
  function covered(link) {
    return (detailOpen() && !(link && inDetail(link))) || document.documentElement.classList.contains('is-grid-moving') ||
      !!document.querySelector('.modal-backdrop:not([hidden]), .ui-confirm-overlay, .watch-keep-menu.is-open, #title-sheet, .play-on[open], #tv-remote:not([hidden])');
  }

  /* ── What a card says ── */

  function cardOf(link) { return link.closest('.watch-card, .dw'); }

  /* What it grows out of: a downloading card's link is its picture, whole. */
  function posterOf(link) {
    return link.querySelector(PICTURE) || (link.classList.contains('dw__link') ? link : null);
  }

  function onPicture(link, target) { return link === posterOf(link) || !!target.closest(PICTURE); }

  /* A card of Recommended's top row, which grows into a preview of its own (watch/top-picks.js). */
  function ownPreview(link) { return !!link.closest('.rec-top__card'); }

  function refOf(link) {
    var card = cardOf(link);
    var ref = link.getAttribute('data-title-ref') || (card && card.getAttribute('data-dismiss-ref')) || '';
    return REF_RE.test(ref) ? ref : '';
  }

  /* The pick a card shows, also where its title is the library's and opens by that. */
  function pickOf(link) {
    var given = link.getAttribute('data-pick-ref') || refOf(link);
    return PICK_RE.test(given) ? given : '';
  }

  /* What a card's preview is asked by: the pick, which has why it is one. */
  function askedOf(link) { return pickOf(link) || refOf(link); }

  function textOf(root, selector) {
    var node = root.querySelector(selector);
    return node ? node.textContent.trim() : '';
  }

  function readCard(link) {
    var poster = posterOf(link);
    var bar = poster.querySelector('progress');
    var img = poster.querySelector('img');
    var ref = refOf(link);
    var sub = textOf(link, '.watch-card__sub, .watch-lead__text span');
    var season = /^(?:Season (\d+)$|S(\d+) · E)/.exec(sub);
    var src = img && !img.hasAttribute('data-broken') ? img.getAttribute('src') : '';
    // The picture of a card at the lead's foot is a wide one: the title's poster is its own.
    var library = link.classList.contains('watch-lead__go') && LIBRARY_RE.exec(ref);
    var stream = link.getAttribute('data-play') || '';
    return {
      ref: ref,
      title: textOf(link, '.watch-card__title, .dw__title, .watch-lead__text b'),
      href: link.getAttribute('href'),
      stream: stream, // what its preview plays
      plays: !!stream || !link.hasAttribute('data-title-ref'), // the card is a play link
      sub: sub,
      season: season ? Number(season[1] || season[2]) : null,
      pct: bar ? bar.value : 0,
      poster: src,
      upright: library ? '/api/poster/' + library[1] : src,
      pick: pickOf(link),
      why: link.getAttribute('data-ai-why') || link.getAttribute('data-why') || '', // what the AI said of it, where a search's AI picked it
      // Why Watch next shows it, where that is not the AI: its words and icon.
      said: link.getAttribute('data-ai-why') ? '' : link.getAttribute('data-why-label') || '',
      saidIcon: /^i-[a-z-]{1,40}$/.test(link.getAttribute('data-why-icon') || '') ? link.getAttribute('data-why-icon') : ''
    };
  }

  /* ── The reply ──
     One request at a time. A card left before its reply drops it. */

  function drop(error) { return Promise.reject(error || new Error('not asked')); }

  function ask(ref) {
    var had = kept.get(ref);
    if (had && Date.now() - had.at < KEPT_FOR_MS) return Promise.resolve(had.data);
    var since = Math.max(failedAt.get(ref) || 0, refusedAt);
    if (since && Date.now() - since < FAILED_FOR_MS) return drop();
    if (flight && flight.ref === ref) return flight.promise;
    forget();
    var f = { ref: ref, ctrl: new AbortController(), promise: null };
    flight = f;
    f.promise = MM.api.get('/api/watch/preview/' + encodeURIComponent(ref), { signal: f.ctrl.signal }).then(function (data) {
      if (flight !== f) return drop();
      flight = null;
      if (f.stale) return ask(ref);
      hold(kept, ref, { data: data, at: Date.now() });
      return data;
    }, function (err) {
      if (flight === f) {
        flight = null;
        hold(failedAt, ref, Date.now());
        if (err && err.status === 429) refusedAt = Date.now();
      }
      throw err;
    });
    return f.promise;
  }

  /* Give up the request on its way. */
  function forget() {
    if (!flight) return;
    var f = flight;
    flight = null;
    f.ctrl.abort();
  }

  function unkeep(ref) {
    kept.forEach(function (had, key) {
      if (key === ref || had.data.library_ref === ref) kept.delete(key);
    });
  }

  /* The title of *refs* has changed, or any has: what was said of it, or is on its way, is from before.
     Returns the preview open of it that is to say it again. */
  function outOfDate(refs) {
    if (refs) refs.forEach(unkeep);
    else kept.clear();
    if (flight) flight.stale = true;
    var p = live;
    if (!p || !p.data || !p.data.library_ref || (refs && refs.indexOf(p.data.library_ref) < 0)) return null;
    if (!armed) return p;
    close(p); // the one request is the next card's
    return null;
  }

  /* What was said of every title may be from before: the open one is said again. */
  function allOutOfDate() {
    var p = outOfDate(null);
    if (!p) return;
    ask(askedOf(p.link)).then(function (data) {
      if (live === p) sayAgain(p, data);
    }, function () {});
  }

  /* Marked as watched or not, or that undone. */
  function marked(refs) {
    var p = outOfDate(refs);
    if (!p) return;
    ask(askedOf(p.link)).then(function (data) {
      if (live === p) sayAgain(p, data);
    }, function () {
      if (live === p) close(p); // it would go on offering to resume
    });
  }

  function sayAgain(p, data) {
    closeMenus(p);
    p.data = data;
    p.card = readCard(p.link);
    p.body.querySelectorAll('.pv__meta')[1].replaceWith(where(p, data));
    actions(p);
    progress(p);
  }

  /* ── Resting on a card ── */

  function speed() {
    var t = now();
    trail = trail.filter(function (p) { return t - p.t < SPEED_OVER_MS; });
    if (trail.length < 2) return 0;
    var a = trail[0];
    var b = trail[trail.length - 1];
    return Math.sqrt((b.x - a.x) * (b.x - a.x) + (b.y - a.y) * (b.y - a.y)) / SPEED_OVER_MS;
  }

  function arm(link) {
    disarm();
    armed = link;
    function fire() {
      if (armed !== link) return;
      if (speed() > FAST) {
        armTimer = setTimeout(fire, SPEED_OVER_MS);
        return;
      }
      // A busy page runs this late, with moves still queued: they are taken in first.
      window.requestAnimationFrame(function () {
        if (armed !== link) return;
        armTimer = setTimeout(function () { if (armed === link) begin(link); }, 0);
      });
    }
    armTimer = setTimeout(fire, now() < warmUntil ? WARM_MS : INTENT_MS);
  }

  function disarm() {
    clearTimeout(armTimer);
    clearTimeout(waitTimer);
    if (armed && !(live && live.link === armed)) forget();
    armed = null;
  }

  /* *finger*: held by one, which, where no preview can be had, gets what a tap gets. */
  function begin(link, finger) {
    if (document.hidden || covered(link) || !posterOf(link)) {
      disarm();
      return;
    }
    var ref = refOf(link);
    var first = ownArt(ref);
    if (first) el('img').setAttribute('src', first); // so that it is mostly there when the preview opens
    function go(data) {
      clearTimeout(waitTimer);
      armed = null;
      if (open(link, data, finger)) return;
      if (!data) forget();
      if (finger) tapped(link);
    }
    waitTimer = setTimeout(function () { go(null); }, WAIT_MS);
    ask(askedOf(link)).then(function (data) {
      if (armed === link) go(data);
      else if (live && live.link === link && !live.data) fillIn(live, data);
    }, function () {
      // It stays a lifted card, as if it had never been rested on.
      if (armed === link) {
        disarm();
        if (finger) tapped(link);
      } else if (live && live.link === link && !live.data) close(live);
    });
  }

  /* What a tap on *link* does. A card of Up next asks its click whose it was (watch/lead.js),
     and follows any other to the player. */
  function tapped(link) {
    if (link.classList.contains('watch-lead__go')) link.dispatchEvent(new PointerEvent('click', { bubbles: true, cancelable: true, pointerType: 'touch' }));
    else link.click();
  }

  /* ── Opening ── */

  function ownArt(ref) {
    var key = LIBRARY_RE.exec(ref);
    if (!key) return '';
    var path = '/api/poster/' + key[1] + '?kind=art';
    // The banner's own title reuses the picture it already holds, at whatever width it picked.
    var banner = document.querySelector('.watch-banner__bg--art');
    var held = banner && (banner.currentSrc || banner.getAttribute('src'));
    return held && held.indexOf(path) === 0 ? held : path + '&w=1280';
  }

  function width() { return window.innerWidth >= 1600 ? 480 : window.innerWidth >= 1000 ? 400 : 360; }

  /* Where a preview may be: clear of the window's edges, the bars and an open grid's header. */
  function room() {
    var area = core.clearArea();
    var head = document.querySelector('.watch-all__head');
    var top = head ? Math.max(area.top, head.getBoundingClientRect().bottom) : area.top;
    // The phone's notch and home bar, which the layer's scroll padding is set to.
    var safe = getComputedStyle(layerNode);
    function inset(side) { return parseFloat(safe['scrollPadding' + side]) || 0; }
    return {
      top: top + 8, bottom: area.bottom - 8 - inset('Bottom'),
      left: 12 + inset('Left'), right: document.documentElement.clientWidth - 12 - inset('Right')
    };
  }

  function halfShown(r, box) {
    var across = Math.min(r.right, window.innerWidth) - Math.max(r.left, 0);
    var down = Math.min(r.bottom, box.bottom) - Math.max(r.top, box.top);
    return across >= r.width / 2 && down >= r.height / 2;
  }

  function layer(link, w, finger) {
    var p = { link: link, card: readCard(link), w: w, data: null, closing: false, timer: null, frame: null, muted: true, finger: !!finger };
    var n = p.n = el('div', 'pv is-placing' + (finger ? ' pv--finger' : '') + (finger && w < NARROW_W ? ' pv--narrow' : ''));
    n.setAttribute('aria-hidden', 'true');
    n.style.width = w + 'px';
    n.appendChild(el('div', 'pv__shadow'));
    var shell = p.shell = n.appendChild(el('div', 'pv__shell'));
    var media = p.media = shell.appendChild(el('div', 'pv__media'));
    var picture = p.picture = media.appendChild(el('a', 'pv__picture'));
    picture.setAttribute('href', p.card.href);
    picture.setAttribute('tabindex', '-1');
    picture.setAttribute('draggable', 'false');
    if (p.card.poster) picture.appendChild(image('pv__still', p.card.poster));
    // Its card's stand-in, until a wide picture comes.
    var box = link.querySelector('.watch-card__poster[data-tint], .watch-lead__pic[data-tint]');
    if (box && !p.card.poster) {
      ['data-tint', 'data-tv'].forEach(function (name) { if (box.hasAttribute(name)) picture.setAttribute(name, box.getAttribute(name)); });
      picture.setAttribute('data-noart', '');
    }
    p.body = shell.appendChild(el('div', 'pv__body'));
    if (p.card.pick) n.classList.add('pv--reason');
    if (link.closest('.watch-sheet')) n.classList.add('pv--over');
    else if (inDetail(link)) n.classList.add('pv--ttl');
    if (!finger && !known(SCROLLED)) p.hint = shell.appendChild(hint()); // a finger's scroll closes it
    shell.appendChild(posterCopy(p));
    if (watch.marks && watch.marks.canRate(p.card.ref, link)) rating(p);
    n.addEventListener('mousedown', function (e) { e.preventDefault(); }); // the focus stays where it was
    n.addEventListener('focusin', function (e) {
      focusCard(p);
    });
    shell.addEventListener('click', function (e) { pressed(p, e); });
    return p;
  }

  /* That more lies below. */
  function hint() {
    var n = el('span', 'pv__hint');
    n.appendChild(icon('i-chevron-down'));
    return n;
  }

  function image(cls, src) {
    var img = el('img', cls);
    img.setAttribute('alt', '');
    img.setAttribute('draggable', 'false');
    img.setAttribute('decoding', 'sync');
    img.setAttribute('src', src);
    return img;
  }

  /* The card's poster as it is, badges and all, to grow out of and back into. */
  function posterCopy(p) {
    var poster = posterOf(p.link);
    p.cardW = poster.offsetWidth;
    p.cardH = poster.offsetHeight;
    var box = el('div', 'pv__poster');
    var copy = poster.cloneNode(true);
    if (poster === p.link) {
      // What a downloading card shows hangs on its card's state and its --p.
      var card = cardOf(p.link).cloneNode(false);
      card.appendChild(copy);
      copy = card;
    }
    core.toArray(copy.querySelectorAll('img')).forEach(function (img) {
      img.setAttribute('loading', 'eager');
      img.setAttribute('decoding', 'sync');
    });
    box.style.width = p.cardW + 'px';
    box.appendChild(copy);
    return box;
  }

  function there(p) { return document.body.contains(p.link) && p.link.getClientRects().length > 0; }

  /* With the mouse at rest, the card of the preview that is open may go, or the keyboard open something over it. */
  var watcher = new MutationObserver(function () {
    if (!live) return;
    if (carried ? !live.link.isConnected : !there(live)) close(live, 'fade');
    else if (carried) return;
    else if (covered(live.link)) setTimeout(closeUnder); // a press on its card hands it over first
  });

  function closeUnder() {
    if (live && !carried && covered(live.link) && !pinned(live)) fadeLive();
  }

  function setLive(p) {
    live = p;
    if (p) watcher.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['hidden'] });
    else watcher.disconnect();
  }

  /* Open *link*'s preview, with *data* or while it is on its way. */
  function open(link, data, finger) {
    var box = room();
    var w = finger ? Math.min(FINGER_W, box.right - box.left) : width();
    var r = posterOf(link).getBoundingClientRect();
    // A finger held on an Up next card meant it, and on a phone the row's next card is mostly off its side.
    var meant = finger && link.classList.contains('watch-lead__go');
    if ((!meant && !halfShown(r, box)) || w > box.right - box.left) return false;
    var p = layer(link, w, finger);
    content(p, data);
    layerNode.appendChild(p.n);
    p.h = p.shell.offsetHeight;
    if (finger && p.h > box.bottom - box.top) sideBySide(p, box);
    if (p.h > box.bottom - box.top) {
      p.n.remove();
      return false;
    }
    var x = Math.round(Math.max(box.left, Math.min(box.right - p.w, r.left + r.width / 2 - p.w / 2)));
    var y = Math.round(Math.max(box.top, Math.min(box.bottom - p.h, r.top + r.height / 2 - p.h / 2)));
    p.n.style.setProperty('--pv-to', 'translate(' + x + 'px,' + (y + window.scrollY) + 'px)');
    p.shell.style.height = p.h + 'px'; // what arrives later never moves it
    fold(p);
    link.classList.add('is-previewed');
    shown.push(p);
    setLive(p);
    // Back closes what a finger opened.
    if (finger && watch.address) watch.address.push('preview', watch.address.url({}));
    void p.n.offsetWidth; // start from the card's own look
    p.n.classList.remove('is-placing');
    unfold(p);
    if (data) planTrailer(p);
    return true;
  }

  /* A phone on its side: the picture beside the words, as wide as a 16:9 picture of their height
     would be, or as the room allows. Too narrow for both, it does not fit. */
  function sideBySide(p, box) {
    p.n.classList.remove('pv--narrow');
    p.n.classList.add('pv--side');
    p.w = box.right - box.left;
    p.n.style.width = p.w + 'px';
    p.h = p.shell.offsetHeight;
    p.w = Math.min(p.w, p.body.offsetWidth + Math.round(p.h * 16 / 9));
    p.n.style.width = p.w + 'px';
    p.mediaW = p.w - p.body.offsetWidth;
    if (p.mediaW < p.body.offsetWidth / 2) p.h = Infinity; // no room for a picture beside them either
  }

  function unfold(p) {
    p.closing = false;
    p.spent = false; // its stream failed, or gave way to a full play: not begun again by itself
    p.n.classList.add('is-open');
    later(p, growMs(), function () {
      p.n.classList.add('is-settled');
      p.settledAt = now();
      askFilm(p);
      if (p.card.stream) planTrailer(p);
    });
  }

  function growMs() { return core.reduceMotion() ? core.tokenMs('--dur-fast', 150) : core.tokenMs('--dur-fast', 150) * 2; }

  function later(p, ms, fn) {
    clearTimeout(p.timer);
    p.timer = setTimeout(fn, ms + SLACK_MS);
  }

  /* The folded look: how the final box is moved, shrunk and cut to be the card.
     Opening starts on the card as it shows, lifted; closing ends on it once it has settled back, unscaled. */
  function fold(p, settled) {
    var poster = posterOf(p.link);
    var r = poster.getBoundingClientRect();
    if (settled && poster.offsetWidth && poster.offsetHeight) {
      var cx = r.left + r.width / 2;
      var cy = r.top + r.height / 2;
      r = { left: cx - poster.offsetWidth / 2, top: cy - poster.offsetHeight / 2, width: poster.offsetWidth, height: poster.offsetHeight };
    }
    var s = Math.max(r.width / p.w, r.height / p.h);
    var ix = (p.w - r.width / s) / 2;
    var iy = (p.h - r.height / s) / 2;
    var grown = (p.mediaW || p.w) / p.cardW; // the poster grows into the picture
    function set(name, value) { p.n.style.setProperty(name, value); }
    set('--pv-from', 'translate(' + (r.left - ix * s) + 'px,' + (r.top + window.scrollY - iy * s) + 'px) scale(' + s + ')');
    set('--pv-ix', ix + 'px');
    set('--pv-iy', iy + 'px');
    set('--pv-r', 10 / s + 'px');
    set('--pv-poster-from', 'translate(' + ix + 'px,' + iy + 'px) scale(' + r.width / s / p.cardW + ')');
    set('--pv-poster-to', 'translate(0,' + Math.min(0, (p.h - p.cardH * grown) / 2) + 'px) scale(' + grown + ')');
  }

  /* ── Closing ──
     *how*: 'fade' where it stands (the page or its row has moved), 'hand' over
     to the detail, 'cut' at once, else back into its card. */
  function close(p, how) {
    if (p.closing) return;
    if (carried && carried.p === p) putDown();
    p.closing = true;
    p.settledAt = 0;
    if (live === p) setLive(null);
    if (p.finger && watch.address && watch.address.value('preview') !== null) watch.address.close('preview');
    if (!p.data) forget();
    clearTimeout(closeTimer);
    closeTimer = null;
    warmUntil = now() + WARM_FOR_MS;
    if (holdsFocus(p)) focusCard(p);
    closeMenus(p);
    clearTimeout(p.trailerTimer);
    tell(p, 'mute');
    if (p.player) p.trailerTimer = setTimeout(function () { stopTrailer(p); }, FADE_MS);
    p.n.classList.remove('is-playing', 'is-settled');
    p.link.classList.remove('is-previewed');
    if (how === 'cut') {
      remove(p);
      return;
    }
    if (!how && !there(p)) how = 'fade';
    var ms = core.tokenMs('--dur', 200);
    if (how === 'fade') p.n.classList.add('is-fading');
    else if (how === 'hand') p.n.classList.add('is-handed');
    else {
      fold(p, true);
      p.n.classList.remove('is-open');
      closing = p;
    }
    later(p, ms, function () { remove(p); });
  }

  function remove(p) {
    clearTimeout(p.timer);
    if (closing === p) closing = null;
    stopTrailer(p);
    if (p.rating) p.rating.destroy();
    p.n.remove();
    shown = shown.filter(function (q) { return q !== p; });
  }

  /* Back on the card before it has folded up: it opens again from where it is. */
  function reopen(p) {
    if (live) close(live);
    disarm();
    closing = null;
    setLive(p);
    stopTrailer(p);
    p.link.classList.add('is-previewed');
    unfold(p);
    if (p.data) {
      planTrailer(p);
      return;
    }
    ask(askedOf(p.link)).then(function (data) {
      if (live === p && !p.data) fillIn(p, data);
    }, function () {
      if (live === p) close(p);
    });
  }

  function fadeLive() {
    letTouchGo();
    disarm();
    if (live) close(live, 'fade');
  }

  function viewChanged() {
    pos = null;
    fadeLive();
    letGo();
  }

  /* ── What it holds ── */

  function button(cls, label, iconName) {
    var b = el('button', 'btn ' + cls);
    b.type = 'button';
    b.setAttribute('tabindex', '-1');
    if (iconName) b.appendChild(icon(iconName));
    if (label) b.appendChild(document.createTextNode(label));
    return b;
  }

  function round(label, iconName) {
    var b = button('watch-btn--grey pv__round', '', iconName);
    name(b, label);
    return b;
  }

  function name(b, label) {
    b.setAttribute('aria-label', label);
    b.setAttribute('title', label);
  }

  function skel(width, cls) {
    var s = el('span', cls || 'skel skel--line');
    if (width) s.style.width = width;
    return s;
  }

  var dur = window.MM.dom.minutes;

  function addPart(line, cls, text, strong) {
    if (!text && !strong) return;
    var part = line.appendChild(el('span', cls, text));
    if (strong) part.appendChild(el('b', '', strong));
  }

  /* Year, length, certificate, ratings. */
  function facts(p, d) {
    var line = el('div', 'pv__meta');
    addPart(line, '', d.year ? d.year + (d.year_end && d.year_end !== d.year ? '–' + d.year_end : '') : '');
    if (d.kind === 'movie') addPart(line, '', d.runtime_min ? dur(d.runtime_min) : '');
    else addPart(line, '', d.season_count ? d.season_count + (d.season_count === 1 ? ' season' : ' seasons') : '');
    addPart(line, 'pv__cert', d.certificate);
    var r = d.ratings || {};
    if (r.imdb) addPart(line, '', 'IMDb ', r.imdb);
    else if (typeof r.tmdb === 'number' && r.tmdb > 0) addPart(line, '', 'TMDB ', r.tmdb.toFixed(1));
    if (r.rt) addPart(line, '', 'RT ', r.rt);
    return line;
  }

  /* What is left of it to watch, its genres. */
  function where(p, d) {
    var line = el('div', 'pv__meta');
    var left = '';
    if (p.card.plays) left = p.card.sub.replace(/^(Movie|TV)( · |$)/, '').replace(/ · ([^·]* left)$/, ', $1');
    else if (d.play && d.play.minutes_left) left = dur(d.play.minutes_left) + ' left';
    else if (d.play) left = d.play.label.replace(/^\S+ ?/, ''); // "Resume S2 · E4"
    addPart(line, 'pv__grow', [left, (d.genres || []).slice(0, 3).join(', ')].filter(Boolean).join(' · '));
    return line;
  }

  function content(p, d) {
    p.data = d;
    var head = el('div', 'pv__head');
    head.appendChild(el('p', 'pv__title', (d && d.title) || p.card.title));
    if (d) {
      head.appendChild(facts(p, d));
      head.appendChild(where(p, d));
    } else {
      ['62%', '34%'].forEach(function (w) { head.appendChild(el('div', 'pv__meta')).appendChild(skel(w)); });
    }
    p.body.textContent = '';
    p.body.appendChild(head);
    p.actions = p.body.appendChild(el('div', (p.actions && p.actions.className) || 'pv__actions'));
    actions(p);
    if (p.rating) p.body.appendChild(p.rating.line);
    var why = (d && (d.why || d.reason)) || p.card.why;
    if (!d && p.card.pick && !why) p.body.appendChild(reason('', p.card.pick)).appendChild(lines(['92%', '60%']));
    else if (why || (d && p.card.pick)) p.body.appendChild(reason(why || '', p.card.pick, p.card));
    p.n.classList.toggle('pv--reason', !!p.card.pick || !!why);
    var words = d && (d.overview || d.tagline);
    if (words) p.body.appendChild(el('p', 'pv__text', words));
    else if (!d) p.body.appendChild(lines(p.card.pick ? ['96%', '70%'] : ['100%', '94%', '58%']));
    progress(p);
    if (d) showArt(p, d);
    giveWay(p);
  }

  function lines(widths) {
    var box = el('div', 'pv__skels');
    widths.forEach(function (w) { box.appendChild(skel(w)); });
    return box;
  }

  /* The AI label and why it is a pick; a person's own (*pick* "pick-…") says why they will like it.
     A card that says why it is shown otherwise (*card*.said) has its own label. */
  function reason(text, pick, card) {
    var box = el('div', 'pv__reason');
    var head = box.appendChild(el('p', 'pv__reason-head'));
    if (!pick && card && card.said) {
      var label = head.appendChild(el('span', 'pv__label'));
      if (card.saidIcon) label.appendChild(icon(card.saidIcon));
      label.appendChild(document.createTextNode(card.said));
    } else {
      head.appendChild(core.aiLabel('AI pick'));
    }
    if (/^pick-/.test(pick || '')) head.appendChild(el('span', '', 'Why you’ll like it'));
    if (text) box.appendChild(el('p', '', text));
    return box;
  }

  function progress(p) {
    var old = p.body.querySelector('.pv__progress');
    if (old) old.remove();
    var pct = p.card.pct || (p.data && p.data.play && p.data.play.progress_pct);
    if (!pct) return;
    var bar = el('progress', 'watch-bar pv__progress');
    bar.max = 100;
    bar.value = pct;
    p.body.appendChild(bar);
  }

  /* The reply came after it opened: everything takes its place where it stands. */
  function fillIn(p, data) {
    content(p, data);
    core.toArray(p.body.querySelectorAll('.pv__meta, .pv__text, .pv__reason, .pv__first, .pv__trailerbtn'))
      .forEach(core.fadeIn);
    planTrailer(p);
    if (p.settledAt) askFilm(p);
  }

  /* ── Its picture ──
     The card's poster, until a wide picture has loaded over it. */

  function showArt(p, d) {
    var tries = [ownArt(d.library_ref || ''), safePath(d.backdrop_url)].filter(Boolean);
    function next() {
      var src = tries.shift();
      if (!src) {
        if (p.card.poster) standIn(p);
        return;
      }
      var img = image('pv__art', src);
      img.onload = function () {
        if (img.naturalWidth < 1.2 * img.naturalHeight) {
          img.onerror();
          return;
        }
        p.art = img;
        img.classList.add('is-loaded');
      };
      img.onerror = function () {
        img.remove();
        next();
      };
      p.picture.appendChild(img);
    }
    next();
  }

  /* No wide picture: the poster whole, on a blur of itself. */
  function standIn(p) {
    var box = el('span', 'pv__art pv__standin');
    box.appendChild(image('pv__blur', p.card.poster));
    box.appendChild(image('pv__whole', p.card.poster));
    p.picture.appendChild(box);
    void box.offsetWidth; // fade it in
    box.classList.add('is-loaded');
  }

  /* ── Buttons ── */

  function actions(p) {
    var d = p.data;
    p.actions.textContent = '';
    var first = primary(p);
    if (first) {
      first.classList.add('pv__first');
      p.actions.appendChild(first);
    }
    p.actions.appendChild(el('span', 'pv__gap'));
    var plays = p.card.plays ? p.card.href : d && d.in_library && d.play && safePath(d.play.href);
    if (plays && window.MM.playOn) {
      // Its sheet may be open, which goes on with what it was opened for.
      if (!p.playOn || p.plays !== plays && p.playOn.getAttribute('aria-expanded') !== 'true') {
        p.plays = plays;
        p.playOn = window.MM.playOn.button(plays, 'btn watch-btn--grey pv__round');
        p.playOn.setAttribute('tabindex', '-1');
      }
      p.actions.appendChild(p.playOn);
    }
    p.trailerButton = null;
    if (p.card.stream ? watch.hoverPlay.can() : d && trailerKey(d)) {
      p.trailerButton = p.actions.appendChild(round('', 'i-film'));
      p.trailerButton.classList.add('pv__trailerbtn');
      p.trailerButton.addEventListener('click', function () { pressTrailer(p); });
      faceTrailer(p);
    }
    p.eye = p.eye || eye(p);
    if (p.eye) p.actions.appendChild(p.eye);
    if (p.rating) p.actions.appendChild(p.rate);
    // Kept through every redraw: its menu may be open.
    p.more = p.more || moreButton();
    p.actions.appendChild(p.more);
    underline(p);
  }

  function underline(p) {
    var old = p.body.querySelector('.pv__line');
    if (old) old.remove();
    var line = p.data && watch.asking.line(p.data, 'pv__line', function (seasons) { askFor(p, seasons); });
    if (!line) return;
    core.toArray(line.querySelectorAll('a, button')).forEach(function (n) { n.setAttribute('tabindex', '-1'); });
    p.actions.after(line);
  }

  /* ── Rate and mark ──
     A mouse that rests on the thumb, or a press, has the four rise over the picture, as they
     do over a card. */

  function rating(p) {
    p.rating = window.MM.ratings.mount(p.card.ref, {
      variant: 'lift',
      onName: function (b, words) { p.named = [b, words]; giveWay(p); },
    });
    p.rating.line.classList.add('pv__said');
    p.lift = p.n.appendChild(el('div', 'pv__lift'));
    p.lift.appendChild(p.rating.node);
    p.rate = round('Rate');
    p.rate.classList.add('pv__rate');
    var opened = 0;
    p.rate.addEventListener('click', function () {
      if (now() - opened < OWN_CLICK_MS) return;
      if (lifted(p)) lower(p);
      else lift(p);
    });
    p.rate.addEventListener('mouseenter', function () {
      clearTimeout(p.dwell);
      p.dwell = setTimeout(function () {
        if (lifted(p) || live !== p) return;
        opened = now();
        lift(p);
      }, DWELL_MS);
    });
    p.rate.addEventListener('mouseleave', function () { clearTimeout(p.dwell); });
    [p.rate, p.rating.node].forEach(function (n) {
      n.addEventListener('mouseenter', function () { clearTimeout(p.lowering); });
      n.addEventListener('mouseleave', function () {
        clearTimeout(p.lowering);
        p.lowering = setTimeout(function () { lower(p); }, LOWER_MS);
      });
    });
    faceRate(p);
  }

  /* The lines of the title's words the name of a level lies over give way to it, those of a head
     drawn anew under it too. */
  function giveWay(p) {
    if (p.named) watch.cardTools.cover(p.named[0], p.named[1], core.toArray(p.n.querySelectorAll('.pv__head > *')));
  }

  function lifted(p) { return p.rating.node.classList.contains('is-open'); }

  function lift(p) {
    var x = 0;
    var y = 0;
    for (var n = p.rate; n && n !== p.n; n = n.offsetParent) {
      x += n.offsetLeft;
      y += n.offsetTop;
    }
    p.lift.style.left = x + (p.rate.offsetWidth - 44) / 2 + 'px';
    p.lift.style.top = y - 180 - 8 + 'px';
    void p.lift.offsetWidth;
    p.rating.node.classList.add('is-open');
  }

  function lower(p) {
    clearTimeout(p.lowering);
    p.rating.node.classList.remove('is-open');
    p.rating.pointAt(null);
  }

  /* The eye: what the card's own does. */
  function eye(p) {
    var card = cardOf(p.link);
    var mark = card && card.getAttribute('data-mark');
    if (!mark) return null;
    var b = round(core.markLabel(mark), 'i-eye');
    b.classList.add('pv__eye');
    b.setAttribute('data-mark-toggle', mark);
    b.setAttribute('data-mark-name', p.card.title + whichOf(p));
    b.setAttribute('data-mark-ref', p.card.ref);
    b.setAttribute('aria-pressed', seen(p) ? 'true' : 'false');
    b.setAttribute('title', core.markAction(seen(p)));
    return b;
  }

  function whichOf(p) {
    var which = /^(S\d+ · E\d+|Season \d+)/.exec(p.card.sub);
    return which ? ', ' + which[1] : '';
  }

  function faceRate(p) {
    p.rate.hidden = window.MM.ratings.canRate(p.card.ref) === false;
    if (p.rate.hidden) lower(p);
    watch.cardTools.faceOf(p.rate, p.card.ref);
  }

  function moreButton() {
    var b = round('More', 'i-ellipsis');
    b.setAttribute('data-preview-more', '');
    b.setAttribute('aria-haspopup', 'menu');
    b.setAttribute('aria-expanded', 'false');
    return b;
  }

  function playLink(label, href) {
    var a = el('a', 'btn watch-btn--play');
    a.setAttribute('href', href);
    a.setAttribute('tabindex', '-1');
    a.appendChild(icon('i-play'));
    a.appendChild(document.createTextNode(label));
    return a;
  }

  /* Whether a film, or a show, can be downloaded here. */
  var canDownload = (function () {
    var node = document.getElementById('watch-page-data');
    try { return (JSON.parse(node ? node.textContent : '{}') || {}).can_download || {}; } catch (e) { return {}; }
  })();

  /* Whether the card's title may be offered for download before its reply says: not where its
     kind cannot be, nor where it could be either kind and one of them cannot. */
  function mayDownload(p) {
    var m = /^tmdb-(movie|tv)-/.exec(p.card.ref || '');
    var kind = m ? (m[1] === 'tv' ? 'show' : 'movie') : p.link.getAttribute('data-kind');
    if (kind === 'movie' || kind === 'show') return canDownload[kind] !== false;
    return canDownload.movie !== false && canDownload.show !== false;
  }

  /* Play or Resume, or what the title's page would have in its place. */
  function primary(p) {
    var d = p.data;
    if (p.card.plays) return playLink(p.card.pct ? 'Resume' : 'Play', p.card.href);
    if (!d) {
      var held = LIBRARY_RE.test(p.card.ref) || !!posterOf(p.link).querySelector('.watch-badge--in');
      if (!held && !mayDownload(p)) return null;
      var b = button('pv__waiting skel skel--pill', held ? p.card.pct ? 'Resume' : 'Play' : 'Get this film', held ? 'i-play' : 'i-download');
      b.setAttribute('aria-disabled', 'true');
      return b;
    }
    var stand = watch.asking.stand(d);
    if (!stand || stand.mode === 'none') return null;
    if (stand.mode === 'play') {
      // One word, beside the round buttons: the episode is in the line above.
      var href = safePath(stand.href);
      return href ? playLink(stand.text.split(' ')[0], href) : null;
    }
    var downloads = stand.listed && (stand.mode === 'way' || stand.mode === 'stuck');
    var go = el(downloads ? 'a' : 'button');
    if (downloads) go.setAttribute('href', '/?dl=1');
    else go.setAttribute('type', 'button');
    go.setAttribute('tabindex', '-1');
    watch.asking.dress(go, '', stand, stand.text);
    if (stand.mode !== 'get') return go;
    if (p.sending || d.sent) go.setAttribute('aria-disabled', 'true');
    go.addEventListener('click', function () { askFor(p, stand.seasons); });
    return go;
  }

  function unkeepCard(p) {
    unkeep(p.card.ref);
    if (p.card.pick) unkeep(p.card.pick);
  }

  /* Ask for it, then read once how it stands. */
  function askFor(p, seasons) {
    var d = p.data;
    if (p.sending || d.sent) return;
    p.sending = true;
    var first = p.actions.querySelector('.pv__first');
    if (first) {
      first.setAttribute('aria-busy', 'true');
      first.setAttribute('aria-disabled', 'true');
    }
    watch.asking.send(d, seasons).then(function (r) {
      if (!r.asked) return unkeepCard(p);
      if (!r.setup) {
        telling = true;
        document.dispatchEvent(new CustomEvent('mm:title-changed', {
          detail: { ref: p.card.ref, download_state: 'queued', download_pct: null, title: d.title, kind: d.kind, year: d.year, tmdb_ref: cardOf(p.link).getAttribute('data-tmdb-ref') }
        }));
        telling = false;
      }
      // A preview that has shut asks nothing more.
      if (live !== p) return unkeepCard(p);
      return watch.asking.read(d).then(null, function () {
        d.sent = true; // not to be pressed again on what was said before
        unkeepCard(p);
      });
    }).then(function () {
      p.sending = false;
      if (live === p) actions(p);
    });
  }

  /* ── To the card and the detail ── */

  function focusCard(p) {
    if (document.body.contains(p.link)) p.link.focus({ preventScroll: true });
  }

  /* A press on the picture or the words is a press on the card. */
  function pressed(p, e) {
    if (e.target.closest('[data-dl-open]')) close(p); // Downloads opens over the page
    // A press that redrew its button has left a target that is in nothing.
    if (e.target.closest('button, .btn, .ttl-link') || !p.n.contains(e.target)) return;
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return; // the picture is a real link
    e.preventDefault();
    p.link.click();
  }

  function detailOpen() { return document.documentElement.classList.contains('has-ttl'); }

  function inDetail(node) {
    var root = page();
    return !!root && root.contains(node);
  }

  function openDetail(p) {
    if (!watch.detail) return;
    if (inDetail(p.link)) {
      p.link.click(); // its row knows where its card leads: the detail stays, with this title or the next
      return;
    }
    watch.detail.open(p.card.ref, { origin: p.link, title: p.card.title, kind: p.link.getAttribute('data-kind'), pick: p.card.pick, why: p.card.why, grow: false });
    if (detailOpen()) handOver(p);
  }

  /* The detail grows out of the preview, its picture starting on the preview's. */
  function handOver(p) {
    var r = p.shell.getBoundingClientRect();
    close(p, 'hand');
    var root = document.getElementById('ttl');
    var sheet = root && root.querySelector('.ttl__sheet');
    if (!sheet || !sheet.animate || core.reduceMotion() || window.innerWidth < 700) return;
    var ease = core.token('--ease-out', 'ease-out');
    var ms = growMs();
    var s = r.width / sheet.offsetWidth;
    var below = Math.max(0, sheet.offsetHeight - r.height / s);
    sheet.animate([
      {
        transformOrigin: '0 0', opacity: 1,
        transform: 'translate(' + (r.left - sheet.offsetLeft) + 'px,' + (r.top - sheet.offsetTop) + 'px) scale(' + s + ')',
        clipPath: 'inset(0 0 ' + below + 'px round ' + 12 / s + 'px)'
      },
      { transformOrigin: '0 0', opacity: 1, transform: 'none', clipPath: 'inset(-60px -60px -60px round 12px)' }
    ], { duration: ms, easing: ease });
    core.toArray(sheet.querySelectorAll('.ttl__head, .ttl__body')).forEach(function (part) {
      part.animate([{ opacity: 0 }, { opacity: 1 }], { duration: core.tokenMs('--dur', 200), delay: 100, easing: ease, fill: 'backwards' });
    });
    if (p.art) holdPicture(sheet, p.art);
  }

  /* The detail reads its title before it shows a picture: until then it keeps this one. */
  function holdPicture(sheet, art) {
    var own = sheet.querySelector('.ttl__art');
    if (!own) return;
    var held = image('pv__held', art.getAttribute('src'));
    own.before(held);
    var gone = false;
    function go() {
      if (gone) return;
      gone = true;
      own.removeEventListener('load', go);
      var fade = held.animate([{ opacity: 1 }, { opacity: 0 }], { duration: core.tokenMs('--dur-slow', 250), delay: core.tokenMs('--dur-slow', 250), fill: 'forwards' });
      fade.onfinish = function () { held.remove(); };
    }
    own.addEventListener('load', go);
    setTimeout(go, HOLD_MS);
  }

  /* ── More ── */

  function known(key) {
    try { return window.localStorage.getItem(key); } catch (e) { return null; }
  }

  function remember(key, value) {
    try {
      if (value) window.localStorage.setItem(key, value);
      else window.localStorage.removeItem(key);
    } catch (e) {
      // Not kept past this page.
    }
  }

  function trailersOn() { return known(TRAILERS_OFF) !== 'off'; }

  function setTrailers(on) { remember(TRAILERS_OFF, on ? null : 'off'); }

  var menuNode = null;
  var menu = null;

  function item(act, iconName, label) {
    var b = el('button', 'watch-keep-menu__item');
    b.type = 'button';
    b.setAttribute('role', 'menuitem');
    b.setAttribute('tabindex', '-1');
    b.setAttribute('data-act', act);
    b.appendChild(icon(iconName));
    b.appendChild(document.createTextNode(label));
    menuNode.appendChild(b);
    return b;
  }

  function seen(p) { return !!posterOf(p.link).querySelector('.watch-badge--watched'); }

  /* The title a Dismiss on this card takes out of Up next, or null. */
  function dismissOf(card) {
    return card && (card.getAttribute('data-dismiss-ref') || card.getAttribute('data-lead-dismiss'));
  }

  function fillMenu() {
    menuNode.textContent = '';
    if (!live) return;
    var card = cardOf(live.link);
    menuNode.setAttribute('aria-label', 'More for ' + live.card.title);
    if (watch.marks && watch.marks.likeRef(live.card.ref, live.link)) item('like', 'i-sparkles', 'Find more like this');
    if (dismissOf(card)) item('dismiss', 'i-xmark', 'Dismiss');
    item('details', 'i-circle-info', 'Details');
    menuNode.appendChild(el('hr', 'pv-menu__line'));
    var trailers = item('trailers', 'i-check', 'Play trailers on hover');
    trailers.setAttribute('role', 'menuitemcheckbox');
    trailers.setAttribute('aria-checked', trailersOn() ? 'true' : 'false');
  }

  /* Press what watch/marks.js listens for. */
  function press(attrs) {
    var b = el('button');
    b.type = 'button';
    b.hidden = true;
    Object.keys(attrs).forEach(function (k) { b.setAttribute(k, attrs[k]); });
    document.body.appendChild(b);
    b.click();
    b.remove();
  }

  function choose(trigger, chosen) {
    var p = live;
    if (!p) return;
    var card = cardOf(p.link);
    var act = chosen.getAttribute('data-act');
    if (act === 'trailers') {
      var on = !trailersOn();
      setTrailers(on);
      if (on) planTrailer(p);
      else stopTrailer(p);
    } else if (act === 'dismiss') {
      var upNext = card.hasAttribute('data-lead-dismiss');
      // An Up next card goes at once, which would leave it nothing to fold back into.
      close(p, upNext ? 'fade' : undefined);
      var said = { 'data-watch-dismiss': dismissOf(card), 'data-mark-name': p.card.title };
      if (upNext) said['data-up-next'] = '';
      press(said);
    } else if (act === 'like') {
      close(p);
      watch.search.like(watch.marks.likeRef(p.card.ref, p.link), p.card.title, p.card.upright);
    } else if (act === 'details') {
      openDetail(p);
    }
  }

  /* A menu opened from the preview is open: it stays, wherever the mouse is. */
  function pinned(p) { return !!p.n.querySelector('[aria-expanded="true"]'); }

  function holdsFocus(p) {
    var active = document.activeElement;
    return !!active && (p.n.contains(active) || (pinned(p) && !!active.closest('.watch-keep-menu')));
  }

  function closeMenus(p) {
    if (menu && menu.trigger() === p.more) menu.close(false);
  }

  function makeMenu() {
    menuNode = el('div', 'watch-keep-menu watch-more-menu pv-menu');
    menuNode.setAttribute('role', 'menu');
    menuNode.hidden = true;
    // In the preview's layer, which stays in reach when the search sheet holds the page.
    layerNode.appendChild(menuNode);
    menu = watch.keep.menu(menuNode, {
      trigger: '[data-preview-more]',
      fill: fillMenu,
      choose: choose,
      spare: core.spareFocus
    });
  }

  /* ── Trailer ──
     YouTube's own player, muted, only once the preview has been looked at. Nothing
     lies over it: the player fades in over the art once it says it plays. A card
     that plays has its title's own stream in the trailer's place. */

  function trailerKey(d) {
    return d.trailer_key && YOUTUBE_KEY_RE.test(d.trailer_key) ? d.trailer_key : null;
  }

  function planTrailer(p) {
    clearTimeout(p.trailerTimer);
    // A finger's has its still until the trailer is asked for; a title of its own plays by itself.
    if ((p.finger && !p.card.stream) || !trailersOn() || core.reduceMotion() || saving()) return;
    if (p.card.stream) {
      // Once it stands grown, so that a mouse passing along the row begins none.
      if (p.settledAt && !p.spent && watch.hoverPlay.can()) startTrailer(p);
      return;
    }
    if (!p.data || !trailerKey(p.data) || badTrailers.has(p.card.ref)) return;
    p.trailerTimer = setTimeout(function () { if (live === p && !carried) startTrailer(p); }, TRAILER_AFTER_MS);
  }

  function saving() { return !!(window.navigator.connection && window.navigator.connection.saveData); }

  function say(frame, message) {
    if (frame.contentWindow) frame.contentWindow.postMessage(JSON.stringify(message), TRAILER_ORIGIN);
  }

  function tell(p, func) {
    if (p.player) p.player.mute(func === 'mute');
    else if (p.frame) say(p.frame, { event: 'command', func: func, args: [] });
  }

  function startStream(p) {
    p.muted = true;
    p.player = watch.hoverPlay.start(p.media, {
      href: p.card.stream,
      cls: 'pv__frame',
      onPlaying: function () {
        if (p.closing) return;
        p.n.classList.add('is-playing');
        faceTrailer(p);
      },
      onGone: function () {
        p.player = null;
        p.spent = true;
        p.n.classList.remove('is-playing');
        // hls.js, come since the button was made, may say it cannot play here.
        if (p.trailerButton && !watch.hoverPlay.can()) {
          p.trailerButton.remove();
          p.trailerButton = null;
        }
        faceTrailer(p);
        if (held === p) melt();
      }
    });
  }

  function startTrailer(p) {
    if (p.frame || p.player) return;
    clearTimeout(p.trailerTimer);
    if (p.card.stream) {
      startStream(p);
      return;
    }
    var frame = p.frame = el('iframe', 'pv__frame');
    frame.setAttribute('src', TRAILER_ORIGIN + '/embed/' + trailerKey(p.data) +
      '?autoplay=1&mute=1&playsinline=1&controls=0&rel=0&enablejsapi=1&origin=' + encodeURIComponent(window.location.origin));
    frame.setAttribute('title', 'Trailer: ' + p.card.title);
    frame.setAttribute('tabindex', '-1');
    frame.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox');
    frame.setAttribute('allow', 'autoplay; encrypted-media');
    frame.setAttribute('referrerpolicy', 'strict-origin');
    // YouTube's player reports its state only to a page that has asked, and only once it listens.
    frame.addEventListener('load', function () {
      if (p.frame !== frame) return;
      p.listen = setInterval(function () { say(frame, { event: 'listening' }); }, LISTEN_MS);
      say(frame, { event: 'listening' });
    });
    p.state = null;
    waitForTrailer(p);
    p.muted = true;
    p.media.appendChild(frame);
  }

  function waitForTrailer(p) {
    clearTimeout(p.stuck);
    p.stuck = setTimeout(function () { badTrailer(p); }, TRAILER_STUCK_MS);
  }

  function stopTrailer(p) {
    clearTimeout(p.trailerTimer);
    clearTimeout(p.stuck);
    clearInterval(p.listen);
    p.listen = null;
    if (p.player) {
      p.player.stop();
      p.player = null;
    } else if (p.frame) {
      p.frame.remove();
      p.frame = null;
    } else return;
    p.n.classList.remove('is-playing');
    faceTrailer(p);
  }

  /* It cannot play here, so it is not tried again by itself. */
  function badTrailer(p) {
    hold(badTrailers, p.card.ref, true);
    stopTrailer(p);
  }

  function pressTrailer(p) {
    // A stream can be seconds in coming: the button says so until it plays or fails.
    p.awaited = !!p.card.stream;
    if (!p.frame && !p.player) startTrailer(p);
    else if (p.n.classList.contains('is-playing')) {
      p.muted = !p.muted;
      tell(p, p.muted ? 'mute' : 'unMute');
    }
    faceTrailer(p);
  }

  function faceTrailer(p) {
    if (!p.trailerButton) return;
    var playing = p.n.classList.contains('is-playing');
    if (playing || !p.player) p.awaited = false;
    if (p.awaited) p.trailerButton.setAttribute('aria-busy', 'true');
    else p.trailerButton.removeAttribute('aria-busy');
    window.MM.dom.setIcon(p.trailerButton.querySelector('svg'), !playing ? 'i-film' : p.muted ? 'i-volume-xmark' : 'i-volume-high');
    name(p.trailerButton, !playing ? p.card.stream ? 'Play preview' : 'Play trailer' : p.muted ? 'Turn sound on' : 'Turn sound off');
  }

  window.addEventListener('message', function (e) {
    var p = live || held;
    if (!p || !p.frame || e.source !== p.frame.contentWindow || e.origin !== TRAILER_ORIGIN) return;
    var m;
    try { m = JSON.parse(e.data); } catch (err) { return; }
    if (!m) return;
    if (m.event === 'onError' || m.event === 'onAutoplayBlocked') {
      badTrailer(p);
      melt();
      return;
    }
    clearInterval(p.listen);
    var state = m.event === 'onStateChange' ? m.info
      : m.info && typeof m.info === 'object' ? m.info.playerState : null;
    if (state === 1) {
      clearTimeout(p.stuck);
      if (!p.n.classList.contains('is-playing')) {
        p.n.classList.add('is-playing');
        faceTrailer(p);
      }
    } else if (state === 0) {
      stopTrailer(p);
      melt();
    } else if (typeof state === 'number' && state !== p.state && !p.n.classList.contains('is-playing')) {
      p.state = state;
      waitForTrailer(p);
    }
  });

  /* ── The mouse ── */

  function onMove(e) {
    if (e.pointerType !== 'mouse' || !mouse()) return;
    // A browser says again where a mouse at rest is when what is under it changes.
    var moved = !!pos && (e.clientX !== pos.x || e.clientY !== pos.y);
    pos = { x: e.clientX, y: e.clientY };
    trail.push({ x: pos.x, y: pos.y, t: now() });
    if (trail.length > 40) trail.shift();
    var target = e.target && e.target.closest ? e.target : null;
    var link = target && target.closest(LINK);
    if (live && ((target && live.n.contains(target)) || link === live.link)) {
      clearTimeout(closeTimer);
      closeTimer = null;
      disarm();
      return;
    }
    if (live && !pinned(live) && !closeTimer) {
      closeTimer = setTimeout(function () {
        closeTimer = null;
        if (live && !pinned(live)) close(live);
      }, GRACE_MS);
    }
    // From the picture alone, and not once a level was given or while the levels are over it.
    var of = link && onPicture(link, target) ? cardOf(link) : null;
    if (!of || !refOf(link) || ownPreview(link) || of.classList.contains('is-lifted') || of.classList.contains('is-quiet')) {
      disarm();
      return;
    }
    if (!moved) return; // a card that came under a mouse at rest
    if (closing && closing.link === link) reopen(closing);
    else if (armed !== link && !e.buttons && now() - scrolledAt > SETTLE_MS && !covered(link)) arm(link);
  }

  function leave(e) {
    if (e && e.pointerType && e.pointerType !== 'mouse') return; // a finger leaves as it lifts
    if (carried) {
      pos = null;
      return;
    }
    disarm();
    if (live && !pinned(live)) close(live);
  }

  /* ── A finger ──
     Held still on a poster, it opens the preview, the phone's own menu of the link kept off. A
     finger that moves, a scroll, or a row still gliding when it came down is not holding. */

  function fingerDown(e) {
    eat = false;
    letTouchGo();
    if (e.pointerType !== 'touch') return;
    var target = e.target && e.target.closest ? e.target : null;
    if (live && live.finger && !carried) {
      if (target && !live.n.contains(target) && !target.closest('.watch-keep-menu, .play-on, .modal-backdrop, .ui-confirm-overlay')) {
        eat = !target.closest('.brand'); // the tap that closes it opens nothing, but the name's leads home
        disarm();
        close(live);
      }
      return;
    }
    var link = target && target.closest(LINK);
    if (!link || !e.isPrimary || !onPicture(link, target) || !refOf(link) || ownPreview(link)) return;
    var card = cardOf(link);
    if (live || card.classList.contains('is-lifted') || card.classList.contains('is-quiet') ||
      now() - scrolledAt < SETTLE_MS || covered()) return;
    touch = { link: link, id: e.pointerId, x: e.clientX, y: e.clientY };
    touch.timer = setTimeout(fingerHeld, PRESS_MS);
    // Half way there, its reply is asked for, so that it opens filled in.
    touch.asking = setTimeout(function () { ask(askedOf(link)).then(null, function () {}); }, PRESS_MS / 2);
  }

  function fingerMove(e) {
    if (touch && e.pointerId === touch.id && Math.hypot(e.clientX - touch.x, e.clientY - touch.y) > PRESS_PX) letTouchGo();
  }

  function fingerUp(e) {
    if (touch && e.pointerId === touch.id) letTouchGo();
  }

  function letTouchGo() {
    if (!touch) return;
    clearTimeout(touch.timer);
    clearTimeout(touch.asking);
    touch = null;
  }

  function fingerHeld() {
    var link = touch.link;
    touch = null;
    eat = true; // what the browser makes of the finger lifting is not a tap
    if (live) close(live);
    disarm();
    armed = link;
    begin(link, true);
  }

  /* ── The wheel ──
     Wheel events less than GAP_MS apart are one scroll. Its first says whose it is, and it stays
     theirs to its last, momentum and all: a browser hands over only a whole one.
     'card': it opens the preview. 'row': it moves the preview's row, as it would over the card.
     'page': the browser's own. 'over': nobody's any more. */

  /* The first frames of a page can hold a momentum up. */
  function gapOf(s) { return s.opened ? GAP_MS * 2 : GAP_MS; }

  function px(e, delta) { return delta * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? window.innerHeight : 1); }

  function ownerOf(e, dx, dy) {
    if (carried) return 'card';
    var p = live;
    if (!p || !p.n.contains(e.target)) return 'page';
    if (Math.abs(dx) > Math.abs(dy)) return 'row';
    var zoom = e.ctrlKey || e.metaKey; // a pinch is the browser's zoom
    var ready = dy > 0 && !e.shiftKey && !zoom && !pinned(p) && !(p.rating && lifted(p)) &&
      p.settledAt && now() - p.settledAt >= READY_MS;
    if (ready) return 'card';
    // Over a preview in the detail, the scroll the card does not take is the detail's, which the layer hides from the browser.
    return detailOpen() && !zoom ? 'detail' : 'page';
  }

  /* Every wheel event of the page, before anything answers it. */
  function heard(e) {
    var dx = px(e, e.deltaX);
    var dy = px(e, e.deltaY);
    var t = e.timeStamp; // a busy page hears it late
    if (!stream || t - stream.at > gapOf(stream)) {
      glideTo = null;
      stream = {
        owner: ownerOf(e, dx, dy), p: live, at: t, sum: 0, way: 0, side: 0, row: null,
        notches: e.deltaMode === 1 || Math.abs(dy) >= 60, opened: 0, reading: false, hist: [], last: 0
      };
    } else if (t - stream.at > 70 && Math.abs(dy) >= 50 && stream.last >= 50) stream.notches = true; // not a flick heard late as one
    stream.at = t;
    stream.last = Math.abs(dy);
    stream.sum += dy;
    stream.way += Math.abs(dy);
    stream.side += Math.abs(dx);
    if (stream.row) freeRow(stream.row, dx);
  }

  /* Over a preview, and over the page one becomes. */
  function wheeled(e) {
    var s = stream;
    if (s.owner === 'page') return;
    if (s.owner === 'row') {
      slideRow(s, px(e, e.deltaX), e);
      return;
    }
    if (s.owner === 'detail') {
      // Over a preview in the detail, a scroll is the detail's, as over its card: the preview goes with it.
      if (e.cancelable) e.preventDefault();
      page().scrollTop += px(e, e.deltaY);
      return;
    }
    if (e.cancelable) e.preventDefault();
    if (s.owner === 'over') return;
    if (s.opened) readOn(s, e.timeStamp, px(e, e.deltaY));
    else scrollOpen(s, px(e, e.deltaY));
  }

  function scrollOpen(s, dy) {
    if (!carried) {
      if (!live || dy <= 0) return; // all the way back: the rest of this scroll moves nothing
      if (s.way < 14 && s.side > s.way) {
        s.owner = 'row';
        return;
      }
      if (plain() || detailOpen()) {
        // Nothing moves to show it is under way: a notch, its own scroll, is enough. A card of the open detail leads on within it.
        if (s.sum < watch.carry.OPENS && !s.notches) return;
        openPlainly(s);
        return;
      }
      if (!pickUp(live)) return;
      if (!carried) {
        openPlainly(s);
        return;
      }
    }
    carried.motion.push(dy, s.notches ? NOTCH_REST_MS : REST_MS);
  }

  function openPlainly(s) {
    s.owner = 'over';
    remember(SCROLLED, 'yes');
    openDetail(live);
    page().addEventListener('wheel', wheeled, { passive: false });
    untilStill();
  }

  /* It opens without following the hand: what it would follow with is asked not to move, or is not drawn. */
  function plain() {
    return core.reduceMotion() || window.matchMedia('(forced-colors: active)').matches || window.innerWidth < 700 || window.innerHeight <= 500;
  }

  /* What is left of the push that opened the page stops at its top. A fresh one, or a finger that
     does not slow down, reads on: a momentum loses a third of its speed every 130 ms. Neither is
     told by one measure alone, as a busy page hears some events late and some as one. */
  function readOn(s, t, dy) {
    var before = s.hist.slice(-6);
    s.hist.push([t, dy]);
    if (!s.reading && dy > 0) s.reading = s.notches ? t - s.opened > 120 : before.length > 2 && reads(s.hist, before, t, dy);
    if (!s.reading) return;
    if (s.notches) glide(dy);
    else page().scrollTop += dy;
  }

  function reads(hist, before, t, dy) {
    function sum(from, to) {
      return hist.reduce(function (n, h) { return t - h[0] >= from && t - h[0] < to ? n + h[1] : n; }, 0);
    }
    var all = before.reduce(function (n, h) { return n + h[1]; }, 0);
    var last = before[before.length - 1];
    var long = t - hist[0][0];
    var most = Math.max.apply(null, before.slice(-3).map(function (h) { return h[1]; }));
    var faster = dy * (last[0] - before[0][0]) > 1.2 * (all - before[0][1]) * (t - last[0]);
    if (long > 160 && dy >= most && faster && sum(0, 80) > sum(80, 160) * 1.4 + 20) return true;
    return long > 320 && dy * before.length > 0.85 * all && sum(160, 320) > 24 && sum(0, 160) > sum(160, 320) * 0.9;
  }

  var glideTo = null;

  /* A notch at a time would jump. */
  function glide(dy) {
    var root = page();
    var going = glideTo !== null;
    glideTo = Math.max(0, Math.min(root.scrollHeight - root.clientHeight, (going ? glideTo : root.scrollTop) + dy));
    if (going) return;
    var last = now();
    function step(t) {
      if (glideTo === null) return;
      var left = glideTo - root.scrollTop;
      var by = left * (1 - Math.exp(-20 * Math.max(0.001, t - last) / 1000));
      last = t;
      if (Math.abs(left) < 1) {
        root.scrollTop = glideTo;
        glideTo = null;
        return;
      }
      root.scrollTop += Math.abs(by) < 1 ? (by < 0 ? -1 : 1) : by;
      window.requestAnimationFrame(step);
    }
    window.requestAnimationFrame(step);
  }

  /* Its snapping would pull every small step back. The row moves, so the preview over it fades.
     A notch takes it a card on, as over the card. */
  function slideRow(s, dx, e) {
    var row = s.p && s.p.link.closest('.watch-row__scroll');
    if (!row) return;
    e.preventDefault();
    if (notched(e, dx)) {
      notchRow(row, dx);
      return;
    }
    if (s.row !== row) {
      s.row = row;
      s.left = row.scrollLeft;
    }
    freeRow(row, dx);
    s.left = Math.max(0, Math.min(row.scrollWidth - row.clientWidth, s.left + dx));
    row.scrollLeft = s.left;
  }

  function notched(e, dx) { return e.deltaMode === 1 || Math.abs(dx) >= 60; }

  /* The row notches are taking on: { row, to }. Those that come over its cards once the preview has
     gone are counted too, each from where the one before is going, so that none is lost on the way. */
  var rowGoing = null;

  function notchRow(row, dx) {
    if (rowGoing && rowGoing.row !== row) letRowGo();
    if (!rowGoing) {
      rowGoing = { row: row, to: row.scrollLeft, timer: null };
      row.addEventListener('wheel', rowWheel, { passive: false });
    }
    rowGoing.to = cardFrom(row, rowGoing.to + dx, dx);
    row.scrollTo({ left: rowGoing.to, behavior: core.reduceMotion() ? 'auto' : 'smooth' });
    clearTimeout(rowGoing.timer);
    rowGoing.timer = setTimeout(letRowGo, NOTCH_REST_MS);
  }

  function rowWheel(e) {
    var dx = px(e, e.deltaX);
    if (Math.abs(dx) <= Math.abs(px(e, e.deltaY)) || !notched(e, dx)) return;
    e.preventDefault();
    notchRow(rowGoing.row, dx);
  }

  function letRowGo() {
    if (!rowGoing) return;
    clearTimeout(rowGoing.timer);
    rowGoing.row.removeEventListener('wheel', rowWheel);
    rowGoing = null;
  }

  var snapTimer = null;

  var rowWay = 0; // which way the small steps went

  function freeRow(row, dx) {
    clearTimeout(snapTimer);
    if (dx) rowWay = dx;
    row.style.scrollSnapType = 'none';
    snapTimer = setTimeout(function () {
      if (stream && stream.row === row) stream.row = null;
      // On to the card it was going to, at its own pace, and never back.
      var left = row.scrollLeft;
      var to = cardFrom(row, left, rowWay);
      if (Math.abs(to - left) < 1 || core.reduceMotion()) {
        if (core.reduceMotion()) row.scrollLeft = to;
        row.style.scrollSnapType = '';
        return;
      }
      row.scrollTo({ left: to, behavior: 'smooth' });
      snapTimer = setTimeout(function () { row.style.scrollSnapType = ''; }, core.tokenMs('--dur-slow', 250) * 2);
    }, GAP_MS);
  }

  /* Where the first card of *row* at or past *at* the way *dx* goes starts. */
  function cardFrom(row, at, dx) {
    var first = row.firstElementChild;
    var starts = core.toArray(row.children).map(function (n) { return n.offsetLeft - first.offsetLeft; });
    var card = dx > 0 ? starts.filter(function (x) { return x >= at - 1; })[0] : starts.filter(function (x) { return x <= at + 1; }).pop();
    return Math.max(0, Math.min(row.scrollWidth - row.clientWidth, card >= 0 ? card : at));
  }

  /* ── Scrolled open ── */

  function page() { return document.getElementById('ttl'); }

  function askFilm(p) {
    if (p.data && p.data.kind === 'movie' && !saving()) watch.detail.ahead(p.card.ref);
  }

  /* The page is drawn under it, not yet open, and it goes with the hand. */
  function pickUp(p) {
    var tmdb = cardOf(p.link).getAttribute('data-tmdb-ref');
    var drawn = watch.detail.draw(p.card.ref, {
      origin: p.link, title: p.card.title, kind: p.link.getAttribute('data-kind'), pick: p.card.pick, why: p.card.why,
      preview: p.data, poster: p.card.upright, noWide: !!p.media.querySelector('.pv__standin'), watched: seen(p), tmdbRef: tmdb || p.card.ref
    });
    if (!drawn) return false;
    clearTimeout(closeTimer);
    closeTimer = null;
    clearTimeout(p.trailerTimer);
    disarm();
    var stage = null;
    try {
      stage = watch.carry.stage(p);
      carried = { p: p, stage: stage, motion: watch.carry.motion(stage.draw, function (at) { if (at) arrive(); else giveBack(); }) };
    } catch (err) {
      carried = null;
      if (stage) stage.end(0);
      watch.detail.undraw();
      return true;
    }
    page().addEventListener('wheel', wheeled, { passive: false });
    return true;
  }

  /* It stands at the page, which opens as by a press. */
  function arrive() {
    var p = carried.p;
    remember(SCROLLED, 'yes');
    carried.stage.end(1);
    setLive(null);
    p.link.classList.remove('is-previewed');
    p.n.classList.remove('is-carried');
    keepOver(p, carried.stage.heroFoot);
    carried = null;
    if (stream) {
      stream.opened = now();
      stream.hist = [];
    }
    watch.detail.openDrawn();
    untilStill();
  }

  /* The page takes its wheel over from the scroll that opened it. */
  function untilStill() {
    setTimeout(function () {
      if (stream && now() - stream.at <= gapOf(stream)) untilStill();
      else if (!carried) page().removeEventListener('wheel', wheeled);
    }, GAP_MS);
  }

  /* Back at the card. */
  function giveBack() {
    var p = carried.p;
    var r = p.shell.getBoundingClientRect(); // before the page goes, which a read after would wait for
    putDown();
    if (live !== p) return;
    if (pos && pos.x >= r.left && pos.x <= r.right && pos.y >= r.top && pos.y <= r.bottom) planTrailer(p);
    else close(p);
  }

  /* The preview as it was, and no page. */
  function putDown() {
    var p = carried.p;
    carried.motion.stop();
    carried.stage.end(0);
    carried = null;
    page().removeEventListener('wheel', wheeled);
    if (stream && now() - stream.at > GAP_MS) stream = null;
    p.n.classList.remove('is-carried');
    p.media.style.transform = p.media.style.clipPath = '';
    watch.detail.undraw();
  }

  /* What it shows lies on under the page's words: a trailer that plays until the person goes on,
     a picture, or the title's own stream, until the page's own has come. */
  function keepOver(p, foot) {
    held = p;
    p.n.classList.add('is-held');
    page().style.setProperty('--ttl-hero', foot - 1 + 'px');
    page().classList.add('is-film');
    p.heldTimer = setTimeout(function () { if (!staysOn(p)) melt(); }, HOLD_MS);
    p.whenShown = function () { if (held === p && !staysOn(p)) melt(); };
    // One already there comes over it as it does once it loads, from where it is not yet drawn.
    if (page().querySelector('.ttl__art.is-loaded, .ttl__fill.is-loaded')) window.requestAnimationFrame(function () { window.requestAnimationFrame(p.whenShown); });
    else page().querySelector('.ttl__hero').addEventListener('load', p.whenShown, true);
  }

  function staysOn(p) { return !p.player && p.n.classList.contains('is-playing'); }

  /* The page's own picture comes over it. */
  function melt() {
    var p = held;
    if (!p || p.melting) return;
    p.melting = true;
    tell(p, 'mute');
    page().classList.add('is-melting');
    later(p, core.tokenMs('--dur-slow', 250), function () { if (held === p) letGo(); });
  }

  function letGo() {
    if (carried) putDown();
    var p = held;
    if (!p) return;
    held = null;
    glideTo = null;
    clearTimeout(p.heldTimer);
    page().querySelector('.ttl__hero').removeEventListener('load', p.whenShown, true);
    page().classList.remove('is-film', 'is-melting');
    page().style.removeProperty('--ttl-hero');
    remove(p);
  }

  var layerNode = document.body.appendChild(el('div', 'pv-layer'));
  makeMenu();

  window.addEventListener('wheel', heard, { passive: true, capture: true });
  // Not passive only over a preview, and over the page while one becomes it.
  layerNode.addEventListener('wheel', wheeled, { passive: false });
  if (page()) {
    page().addEventListener('scroll', function () {
      if (!held) return;
      held.n.style.transform = 'translateY(' + -page().scrollTop + 'px) var(--pv-to)';
      if (page().scrollTop > 8) melt();
    }, { passive: true });
    page().addEventListener('pointerdown', melt);
    page().addEventListener('click', melt, true); // a key that presses something too
  }

  /* A press anywhere takes it the rest of the way. */
  document.addEventListener('pointerdown', function (e) {
    swallow = !!carried && e.button === 0;
    if (swallow) carried.motion.go(1);
  }, true);
  document.addEventListener('click', function (e) {
    if (!swallow || !e.detail) return;
    swallow = false;
    e.preventDefault();
    e.stopPropagation();
  }, true);

  document.addEventListener('pointerdown', fingerDown, true);
  document.addEventListener('pointermove', fingerMove, { capture: true, passive: true });
  document.addEventListener('pointerup', fingerUp, true);
  document.addEventListener('pointercancel', fingerUp, true);
  document.addEventListener('click', function (e) {
    if (!eat || !e.detail) return;
    eat = false;
    e.preventDefault();
    e.stopPropagation();
  }, true);
  // Of a finger: on a card, the link's own menu; on the preview, the picture's.
  document.addEventListener('contextmenu', function (e) {
    if ((e.pointerType === 'touch' || touch || (live && live.finger)) && e.target.closest && e.target.closest(LINK + ', .pv')) e.preventDefault();
  });

  document.addEventListener('pointermove', onMove);
  document.documentElement.addEventListener('pointerleave', leave);
  document.addEventListener('pointerdown', function (e) {
    if (!(live && live.n.contains(e.target))) disarm();
  });
  document.addEventListener('dragstart', function () {
    disarm();
    if (live) close(live);
  });
  document.addEventListener('scroll', function (e) {
    if (carried || (e.target.closest && e.target.closest('.watch-keep-menu, .play-on'))) return;
    scrolledAt = now();
    fadeLive();
  }, { capture: true, passive: true });
  window.addEventListener('resize', function () {
    fadeLive();
    letGo();
  });
  /* A finger's preview goes to the player by a step back in the history: that step closes nothing. */
  function handingOn() { return !!live && live.finger && !!live.frozen; }

  window.addEventListener('popstate', function () {
    // Back from a finger's preview: the address closes it, back into its card.
    if (live && live.finger && !carried && watch.address && watch.address.value('preview') !== null) {
      letTouchGo();
      disarm();
      letGo();
    } else if (!handingOn()) viewChanged();
    core.toArray(document.querySelectorAll('.pv__held')).forEach(function (n) { n.remove(); });
  });
  document.addEventListener('input', function (e) {
    if (!e.target.closest('.play-on')) fadeLive();
  });
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) return;
    cut();
  });
  window.addEventListener('pagehide', cut);

  function cut() {
    disarm();
    if (live) close(live, 'cut');
    letGo();
    // One folding, fading or handed over has its stream until its timers run, which a page left may never do.
    shown.forEach(function (p) { if (p.player) remove(p); });
  }

  /* A full play begun from the page ends the preview's stream at once, not only as the page is
     left. Where this page goes to the player, the picture stands as it is until it has gone. */
  function playBegun(e) {
    if (e.button === 2 || !e.target.closest || !e.target.closest(PLAYS)) return;
    var leaves = !e.button && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey && !!e.target.closest('a[href^="/watch/play/"]');
    // Held back, it goes nowhere: what goes instead is a press of its own.
    if (leaves && e.defaultPrevented) return;
    shown.forEach(function (p) {
      if (!p.card.stream) return;
      p.spent = true;
      if (leaves && p.player) {
        p.player.freeze();
        p.frozen = true;
      } else stopTrailer(p);
    });
  }
  document.addEventListener('click', playBegun);
  document.addEventListener('auxclick', playBegun);

  /* Esc is the preview's before the search box's, the grid's or the panel's under it, but not
     before that of a menu or a dialog over it, nor one a layer over it has already taken. */
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing || !live) return;
    if (carried) {
      e.preventDefault();
      e.stopPropagation();
      if (stream) stream.owner = 'over';
      carried.motion.go(0);
      return;
    }
    if (covered(live.link)) return;
    e.preventDefault();
    e.stopPropagation();
    disarm();
    close(live);
  }, true);

  document.addEventListener('keydown', function (e) {
    if (e.defaultPrevented || e.isComposing || (detailOpen() && !(live && inDetail(live.link)))) return;
    if (e.key !== 'Escape' && e.key !== 'Tab') return;
    disarm();
    if (live) close(live);
  });

  /* The menu lines up with the preview's own edge, and starts at its first item
     (a menu starts at its ticked one). */
  document.addEventListener('click', function (e) {
    var trigger = menu.trigger();
    if (!trigger || !trigger.contains(e.target)) return;
    menuNode.style.left = trigger.getBoundingClientRect().right - menuNode.offsetWidth + 'px';
    menuNode.querySelector('.watch-keep-menu__item').focus({ preventScroll: true });
    menuNode.scrollTop = 0;
  });

  /* A card pressed, with its preview open or not: the detail opened with it. */
  document.addEventListener('click', function (e) {
    var link = e.target.closest && e.target.closest(LINK);
    if (!link) return;
    disarm();
    if (!live || !detailOpen()) return;
    if (inDetail(live.link)) close(live, 'fade'); // a card of the detail's own leads on by itself
    else if (live.link === link) handOver(live);
    else close(live);
  });

  /* To the player from a finger's preview: its entry goes first, so that Back and Forward lead
     between the page and the player. Late, so that the link has the address it leads back to. */
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href^="/watch/play/"]');
    if (!a || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    if (!live || !live.finger || !(live.n.contains(a) || a === live.link)) return;
    if (!watch.address || watch.address.value('preview') === null) return;
    e.preventDefault();
    var went = false;
    function go() {
      if (went) return;
      went = true;
      window.location.assign(a.getAttribute('href'));
    }
    watch.address.back('preview', go);
    setTimeout(go, 1000); // a step the browser never makes
  });

  document.addEventListener('mm:title-changed', function (e) {
    var d = e.detail || {};
    unkeep(d.ref);
    if (flight) flight.stale = true;
    var p = live;
    if (telling || !p || p.card.ref !== d.ref || !p.data || !p.data.now) return;
    watch.asking.read(p.data).then(function () {
      if (live !== p) return;
      actions(p);
      core.fadeIn(p.actions.querySelector('.pv__first') || p.actions);
    }, function () {});
  });

  document.addEventListener('mm:rating', function (e) {
    if (!live || !live.rating || e.detail.refs.indexOf(live.card.ref) < 0) return;
    var p = live;
    if (e.detail.phase === 'pending' && e.detail.from === p.rating.node) {
      clearTimeout(p.lowering);
      p.lowering = setTimeout(function () { lower(p); }, watch.cardTools.SHOW_MS);
    }
    faceRate(p);
  });

  /* An admin's Keep or Delete. */
  document.addEventListener('mm:watch-admin', function (e) { if (e.detail.phase === 'done') allOutOfDate(); });

  document.addEventListener('mm:watch-marked', function (e) { marked(e.detail.refs); });

  watch.preview = { close: viewChanged, letGo: letGo };

  if (watch.address) {
    watch.address.layer({
      name: 'preview',
      depth: 40,
      params: [],
      heading: function () { return live && ((live.data && live.data.title) || live.card.title); },
      read: function (here) { return here.entry === 'preview' ? 'on' : null; },
      // Forward to a preview that is gone: on through.
      open: function () { if (!live) watch.address.back('preview'); },
      close: function () {
        if (live && live.finger && !handingOn()) close(live);
        return true; // the page stays where the person left it
      }
    });
  }
})();
