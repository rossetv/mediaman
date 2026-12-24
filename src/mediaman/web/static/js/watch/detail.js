/* Watch page: the title detail overlay at #title=<ref>, on window.MMWatch.detail.
 * Opens from any [data-title-ref] and from the address; Back closes it, and
 * finds a title left for another page as it was left.
 * Needs watch/core.js, watch/address.js and watch/cast.js; uses watch/explore.js
 * for the genres, ratings.js for the person's own rating, watch/keep.js for a
 * viewer's Keep. Its button, the line under it, its seasons and an admin's card are drawn by
 * js/title/, which read it on MM.title.page.
 */
(function () {
  'use strict';

  var core = window.MMWatch && window.MMWatch.core;
  var root = document.getElementById('ttl');
  if (!core || !root) return;

  var address = window.MMWatch.address;
  var cast = window.MMWatch.cast;
  var el = core.el;
  var icon = window.MM.dom.icon;
  var toArray = core.toArray;
  var safePath = core.safePath;

  var REF_RE = /^(movie|show)-[0-9]{1,18}$|^tmdb-(movie|tv)-[0-9]{1,10}$|^(rec|pick)-[0-9]{1,10}$/;
  var PICK_RE = /^pick-[0-9]{1,10}$/;
  var TRAILER_ORIGIN = 'https://www.youtube-nocookie.com';
  var YOUTUBE_KEY_RE = /^[A-Za-z0-9_-]{11}$/;
  var DETAIL_RETRY_MS = [3000, 8000, 20000]; // when a title that came without TMDB's details is read again
  var ASK_LATE_ASKS = 3;
  var ASK_LATE_MS = 2000; // till a title the server had not answered for is asked again, and then twice as long, ASK_LATE_ASKS times
  var KEPT_MOST = 50; // titles left that Back brings back as they were left
  /* How long a title waits for its picture, which settles the hero's height, for why it is a pick and for whether it can be rated. */
  var PICTURE_WAIT_MS = 400;
  var FRAME_MS = 34;      // two frames at 60 a second
  /* What a title asked for before it was opened said is still true. */
  var AHEAD_FRESH_MS = 60000;
  /* How many are asked for a minute: each can cost Plex several calls. */
  var AHEAD_MOST = 10;
  /* How long the server's refusal of what is asked ahead holds. */
  var AHEAD_REFUSED_MS = 60000;
  /* How long after a close the next press of a double click can still come. */
  /* How long a trailer's player has to answer once its frame has loaded, and how long a frame
     that never loads is waited for, before the trailer is taken to have failed. */
  var TRAILER_STUCK_MS = 8000;
  var TRAILER_LOAD_MS = 12000;
  var LISTEN_MS = 250;
  var EXIT_FALLBACK = 80; // past an animation's own length, for one that never ends
  /* A title grows out of the card that opened it, and shrinks back into it, as the remote's cards do from their pills. */
  var GROW_MS = 400;
  var SHRINK_MS = 360;
  var SHADE_PX = 48; // past the sheet's edges, so its shadow is not cut as it lands
  var SOLID_MS = 60;  // the growing sheet's glass is whole by then, over the page's words, and its own come after

  var sheet = root.querySelector('.ttl__sheet');
  var bar = root.querySelector('.ttl__bar');
  var hero = root.querySelector('.ttl__hero');
  var head = root.querySelector('.ttl__head');
  var titleEl = root.querySelector('#ttl-title');
  var part = function (name) { return root.querySelector('[data-ttl-part="' + name + '"]'); };
  var heroSkel = part('hero-skel');
  var art = part('art');
  var fill = part('fill');
  var poster = part('poster');
  var player = part('player');
  var closeBtn = root.querySelector('.ttl__close');
  var dim = document.querySelector('.ttl__dim');
  var kindEl = part('kind');
  var taglineEl = part('tagline');
  var metaEl = part('meta');
  var body = part('body');
  var statusEl = part('status');

  var isAdmin = false;
  try {
    var dataNode = document.getElementById('watch-page-data');
    isAdmin = !!(dataNode && JSON.parse(dataNode.textContent).is_admin);
  } catch (e) { isAdmin = false; }

  var thumbs = null;   // the set of thumbs on show
  var cur = null;      // the title on show: { ref, data, facts, ... }
  var drawn = null;    // while the title on show is only drawn: { was }, the one before it
  var ahead = null;    // the title asked for before it is opened: { ref, at, ctrl, promise, data, failed }
  var aheadAt = [];    // when those of the last minute were
  var aheadRefusedAt = -Infinity;
  var telling = false; // this page is saying what it knows of a title
  var isOpen = false;
  var kept = {};       // the titles left, by ref, as they were left: the latest KEPT_MOST, oldest first
  var leaving = null;  // the close still animating, finished early by a new open
  var pictures = '';   // the addresses the hero shows or is trying
  var trying = false;  // the hero's picture is not known yet
  var onSettled = null;
  var drawnFor = null; // the title whose content stands in the body
  var pageWork = null; // work for the page under a title still loading, done once the title is on screen
  var cameBack = null; // the title Back or Forward has just brought back, while the address settles
  var trailerStuck = null;
  var heroEase = null; // the hero's height, easing as the trailer comes or goes
  var ghost = null;    // a copy of the title just left, under the one taking its place as that fades in
  var fadeIn = null;   // the sheet's own fade in over that copy
  var morph = null;    // the sheet growing out of its card or shrinking into it: its animations
  var seq = 0;
  var reader = null;   // reads the open title's `now` (js/title/now.js)
  var known = {};      // by ref: {title, kind, year}, for what is said of it to the page's cards

  /* ── Small builders ── */

  function button(cls, label, iconName) {
    var b = el('button', cls);
    b.type = 'button';
    if (iconName) b.appendChild(icon(iconName));
    if (label) b.appendChild(document.createTextNode(label));
    return b;
  }

  function skel(cls, width) {
    var s = el('span', 'skel ' + (cls || ''));
    if (width) s.style.width = width;
    s.setAttribute('aria-hidden', 'true');
    return s;
  }

  var plural = core.plural;

  var dur = window.MM.dom.minutes;

  function hide(node, on) { node.hidden = !!on; }

  function apiUrl(ref) { return '/api/watch/title/' + encodeURIComponent(ref); }

  /* Cards of the title under another ref (a pick, a result) are found by its TMDB ref,
     else by the title, kind and year they print, whichever title is open by now. */
  function fire(ref, state, pct, says) {
    if (typeof CustomEvent !== 'function') return;
    var k = known[ref] || {};
    telling = true;
    try {
      document.dispatchEvent(new CustomEvent('mm:title-changed', {
        detail: {
          ref: ref, download_state: state, download_pct: pct === undefined ? null : pct, download_says: says || null,
          title: k.title, kind: k.kind, year: k.year, tmdb_ref: k.tmdbRef
        }
      }));
    } finally {
      telling = false;
    }
  }

  function learn(ref, data) {
    known[ref] = { title: data.title, kind: data.kind, year: data.year, tmdbRef: data.tmdb_ref || (known[ref] || {}).tmdbRef };
    if (data.title) address.name(ref, data.title, data.year, data.kind);
  }

  /* Asked for from elsewhere on the page: the open title is read again. */
  document.addEventListener('mm:title-changed', function (e) {
    if (!telling && reader && cur && cur.ref === e.detail.ref && e.detail.download_state === 'queued') reader.press()();
  });

  /* Something of Downloads was pressed: how the open title stands is read at once. */
  document.addEventListener('mediaman:poll:now', function (e) {
    if ((e.detail || {}).by !== 'title' && isOpen && reader) reread();
  });

  /* ── Address ── */

  /* A show's address may name the season it opens on: #title=show-1&season=2. */
  function hashRef() {
    var m = /^#title=([^&]+)(?:&season=[0-9]{1,4})?$/.exec(address.location().hash);
    if (!m) return null;
    var ref;
    try { ref = decodeURIComponent(m[1]); } catch (e) { return null; }
    return REF_RE.test(ref) ? ref : null;
  }

  function hashSeason() {
    var m = /^#title=show-[0-9]{1,18}&season=([0-9]{1,4})$/.exec(address.location().hash);
    return m ? Number(m[1]) : undefined;
  }

  function titleUrl(ref) {
    if (cur && cur.ref === ref && cur.title) address.name(ref, cur.title, cur.data && cur.data.year, cur.kind);
    return address.url({}, 'title=' + encodeURIComponent(ref));
  }

  /* The entry keeps the pick it was opened as: opened again from it, it is still one. */
  function keepPick() {
    if (!cur.pickRef || cur.pickRef === cur.ref) return;
    window.history.replaceState(Object.assign({}, window.history.state, { mmPick: cur.pickRef }), '');
  }

  /* ── Motion ── */

  function wide() { return window.matchMedia('(min-width: 700px)').matches; }

  /* Run *fn* once *node*'s animation ends, or after *ms* if it never does. */
  function afterAnimation(node, ms, fn) {
    var done = false;
    function go() {
      if (done) return;
      done = true;
      node.removeEventListener('animationend', onEnd);
      fn();
    }
    function onEnd(e) { if (e.target === node) go(); }
    node.addEventListener('animationend', onEnd);
    setTimeout(go, ms + EXIT_FALLBACK);
    return go;
  }

  /* A card's picture: a poster card's, or that of one at the lead's foot. */
  var PICTURE = '.watch-card__poster, .watch-lead__pic';

  /* The sheet grows out of the card that opened it (desktop only). */
  function growFrom(origin) {
    sheet.style.transformOrigin = '';
    if (!origin || !document.body.contains(origin) || !wide()) return;
    var from = (origin.querySelector && origin.querySelector(PICTURE)) || origin;
    var r = from.getBoundingClientRect();
    var s = sheet.getBoundingClientRect();
    sheet.style.transformOrigin = Math.round(r.left + r.width / 2 - s.left) + 'px ' +
      Math.round(r.top + r.height / 2 - s.top) + 'px';
  }

  function canMorph() {
    return !!sheet.animate && !core.reduceMotion() && !!window.CSS && CSS.supports('clip-path', 'rect(0px 1px 1px 0px round 1px)');
  }

  /* The box of the poster of the card *origin*, while it is on the screen; else null. A row of words (a search
     suggestion) has none to grow out of. */
  function cardBox(origin) {
    if (!origin || !origin.hasAttribute || !origin.hasAttribute('data-title-ref') || !document.body.contains(origin) || origin.closest('.is-leaving')) return null;
    var from = origin.querySelector(PICTURE);
    if (!from) return null;
    var r = from.getBoundingClientRect();
    var x = r.left + r.width / 2;
    var y = r.top + r.height / 2;
    if (!(r.width > 0 && r.height > 0) || x < 0 || y < 0 || x > window.innerWidth || y > window.innerHeight) return null;
    return { left: r.left, top: r.top, width: r.width, height: r.height, round: parseFloat(getComputedStyle(from).borderTopLeftRadius) || 0 };
  }

  /* The sheet drawn in the card's box *c*: the top left of what of it is in sight, where its title is, cut to the
     card's shape and scaled to it. */
  function inCard(c) {
    var s = sheet.getBoundingClientRect();
    var top = Math.max(0, -s.top);
    var k = Math.max(c.width / s.width, c.height / (Math.min(s.bottom, window.innerHeight) - Math.max(s.top, 0)));
    return {
      transformOrigin: '0 0',
      transform: 'translate(' + (c.left - s.left) + 'px, ' + (c.top - s.top - k * top) + 'px) scale(' + k + ')',
      clipPath: 'rect(' + top + 'px ' + c.width / k + 'px ' + (top + c.height / k) + 'px 0px round ' + c.round / k + 'px)'
    };
  }

  /* What of the sheet is on the screen, *out* px past those of its edges that are, and *past* px past the
     screen's top and foot: the screen's, not the sheet's, which grows as its content comes. */
  function inSight(out, past) {
    var s = sheet.getBoundingClientRect();
    var round = parseFloat(getComputedStyle(sheet).borderTopLeftRadius) || 0;
    var top = Math.max(-out, -s.top - past);
    var bottom = window.innerHeight - s.top + past;
    return 'rect(' + top + 'px ' + (s.width + out) + 'px ' + bottom + 'px ' + -out + 'px round ' + (round + out) + 'px)';
  }

  /* What carries the sheet's words: they show only over its whole glass, never over the page's. */
  function wordParts() { return [bar, head, body]; }

  function grow(box) {
    root.classList.add('is-growing');
    var from = inCard(box);
    // Cut a fifth of the screen past its top and foot, so that cut stays out of sight while it still moves.
    var past = window.innerHeight / 5;
    var glass = sheet.animate([{ opacity: 0 }, { opacity: 1 }], { duration: SOLID_MS });
    var words = { duration: core.tokenMs('--dur-fast', 150), delay: SOLID_MS, easing: core.token('--ease-out', 'ease-out'), fill: 'backwards' };
    morph = [
      // Its edges reach the sheet's a little before it settles, then let its shadow out.
      sheet.animate([from, { clipPath: inSight(0, past), offset: 0.85 }, { transformOrigin: '0 0', transform: 'none', clipPath: inSight(SHADE_PX, past) }],
        { duration: GROW_MS, easing: core.token('--ease-spring', '') || core.token('--ease-out', 'ease-out') }),
      glass
    ].concat(wordParts().map(function (n) { return n.animate([{ opacity: 0 }, { opacity: 1 }], words); }));
    var mine = morph;
    // Whole, it takes presses where it is drawn, over the cards under it.
    glass.onfinish = function () { if (morph === mine) root.classList.add('is-solid'); };
    afterMorph(GROW_MS, function () {});
  }

  /* Shrink into the card's box *box*, from where a grow still under way has got to; then *done*. Its words go
     first, its glass last, as the card shows through. */
  function shrink(box, done) {
    var now = morph && getComputedStyle(sheet);
    var from = now ? { transformOrigin: '0 0', transform: now.transform, clipPath: now.clipPath } : null;
    var seen = now ? Number(now.opacity) : 1;
    var said = wordParts().map(function (n) { return morph ? Number(getComputedStyle(n).opacity) : 1; });
    stopMorph();
    root.classList.add('is-shrinking');
    // Cut at the screen's edges: only what is on it goes into the card.
    var frames = from ? [from, inCard(box)]
      : [{ transformOrigin: '0 0', transform: 'none', clipPath: inSight(SHADE_PX, 0) }, { clipPath: inSight(0, 0), offset: 0.15 }, inCard(box)];
    morph = [
      sheet.animate(frames, { duration: SHRINK_MS, easing: core.token('--ease-push', 'ease-out'), fill: 'forwards' }),
      // Bare glass over the card the moment its words are gone would read as a blank card: it fades as they go.
      sheet.animate([{ opacity: seen }, { opacity: seen, offset: 0.25 }, { opacity: 0 }], { duration: SHRINK_MS, fill: 'forwards' })
    ].concat(wordParts().map(function (n, i) {
      return n.animate([{ opacity: said[i] }, { opacity: 0 }], { duration: SHRINK_MS * 0.25, easing: core.token('--ease-out', 'ease-out'), fill: 'forwards' });
    }));
    return afterMorph(SHRINK_MS, done);
  }

  /* Run *fn* once the motion begun ends, or is ended early by the function returned. */
  function afterMorph(ms, fn) {
    var mine = morph;
    var done = false;
    function go() {
      if (done) return;
      done = true;
      if (morph === mine) stopMorph();
      fn();
    }
    mine[0].onfinish = go;
    setTimeout(go, ms + EXIT_FALLBACK);
    return go;
  }

  function stopMorph() {
    if (morph) morph.forEach(function (a) { a.cancel(); });
    morph = null;
    root.classList.remove('is-growing', 'is-shrinking', 'is-solid');
  }

  /* One title takes another's place in the open sheet: the new one fades in over a still copy of
     the old, which goes once it is covered, so the page neither cuts nor shows the dim between. */
  function crossFade() {
    dropGhost();
    stopMorph();
    if (!sheet.animate) return;
    var g = ghostOf();
    var ms = core.tokenMs(core.reduceMotion() ? '--dur-fast' : '--dur', 200);
    fadeIn = sheet.animate([{ opacity: 0 }, { opacity: 1 }], { duration: ms, easing: core.token('--ease-out', 'ease-out') });
    // It holds while the new one comes, so what is behind both never shows through.
    g.animate([{ opacity: 1 }, { opacity: 1, offset: 0.6 }, { opacity: 0 }], { duration: ms }).onfinish = function () {
      if (ghost === g) dropGhost();
    };
  }

  /* A still copy of the open title, under it, as *ghost*. */
  function ghostOf() {
    var g = ghost = el('div', root.className);
    g.classList.remove('is-entering', 'is-leaving', 'is-aside', 'is-trailer', 'ttl--admin', 'is-growing', 'is-shrinking', 'is-solid');
    g.classList.add('ttl--ghost');
    g.setAttribute('aria-hidden', 'true');
    g.inert = true;
    var copy = sheet.cloneNode(true);
    toArray(copy.querySelectorAll('iframe, video')).forEach(function (n) { n.remove(); });
    toArray(copy.querySelectorAll('[id]')).forEach(function (n) { n.removeAttribute('id'); });
    g.appendChild(copy);
    var at = root.scrollTop;
    root.before(g);
    g.scrollTop = at;
    return g;
  }

  /* A title still growing gives way to one growing out of another card: a still copy of it, as far as it has
     got, fades out under the new one, so the page under both never shows bare. */
  function giveWay() {
    dropGhost();
    var now = getComputedStyle(sheet);
    var said = wordParts().map(function (n) { return getComputedStyle(n).opacity; });
    var g = ghostOf();
    var copy = g.firstChild;
    copy.style.transformOrigin = '0 0';
    copy.style.transform = now.transform;
    copy.style.clipPath = now.clipPath;
    copy.style.opacity = now.opacity;
    copy.style.animation = 'none';
    ['.ttl__bar', '.ttl__head', '.ttl__body'].forEach(function (sel, i) {
      var n = copy.querySelector(sel);
      if (n) n.style.opacity = said[i];
    });
    g.animate([{ opacity: 1 }, { opacity: 0 }], { duration: core.tokenMs('--dur-fast', 150), easing: core.token('--ease-out', 'ease-out'), fill: 'forwards' }).onfinish = function () {
      if (ghost === g) dropGhost();
    };
  }

  function dropGhost() {
    if (ghost) ghost.remove();
    if (fadeIn) fadeIn.cancel();
    ghost = null;
    fadeIn = null;
  }

  /* ── Opening and closing ── */

  var letPageGo = null;

  function lockPage(on) {
    var html = document.documentElement;
    if (on) {
      if (!letPageGo) letPageGo = MM.dom.holdPage();
      html.classList.add('has-ttl');
    } else {
      html.classList.remove('has-ttl');
      if (letPageGo) letPageGo();
      letPageGo = null;
    }
  }

  /* What holds the cards: made inert, every card on the page would be restyled as a title opens
     and closes, so it is only hidden from assistive tech under the title, which covers it. */
  function cardHolders() {
    return ['watch-browse', 'watch-results', 'watch-all'].map(function (id) { return document.getElementById(id); }).filter(Boolean);
  }

  function unveil() {
    root.hidden = false;
    unpull();
    root.classList.remove('is-leaving', 'is-aside', 'is-trailer');
    nameClose();
    lockPage(true);
  }

  function show(origin, box) {
    unveil();
    MM.inertPage.hold(root, cardHolders);
    isOpen = true;
    MM.dom.placed(root, 'mine');
    growFrom(origin);
    root.classList.add('is-entering');
    if (box) grow(box);
    var ms = Math.max(core.tokenMs('--dur-slow', 250), core.tokenMs('--dur', 200));
    afterAnimation(sheet, ms, function () { root.classList.remove('is-entering'); });
  }

  /* Open the title *ref*. opts: origin (the card), title (what the card
     already knows), pick (the AI pick it was listed as, when *ref* is the
     library's), why (what an AI that picked it in a search said of it), push (add a history entry),
     atEpisodes (show its episodes), season (the number of the season it opens on, if not the show's own choice),
     grow (false: whoever opens it moves it in itself). */
  function open(ref, opts) {
    opts = opts || {};
    if (!REF_RE.test(ref)) return;
    if (isOpen && cur && cur.ref === ref) return;
    dropPicture();
    afterClose = false; // another title takes the place: the press is no longer wanted
    if (leaving) leaving();
    letGo();
    var wasOpen = isOpen;
    // A card pressed beside a title still growing grows its own in its place.
    var box = (!wasOpen || morph) && opts.grow !== false && canMorph() ? cardBox(opts.origin) : null;
    closeDialogs();
    if (wasOpen && box) {
      giveWay();
      stopMorph();
    }
    if (wasOpen) {
      if (!box) crossFade();
      keepPlace();
      if (cur.ctrl) cur.ctrl.abort();
    }
    stopNow();
    dropRatings();
    cur = titleOf(ref, opts, wasOpen && cur ? cur.origin : null);
    notePickOpened(cur);
    if (opts.push) {
      address.push('title', titleUrl(ref));
      keepPick();
    }
    closeTrailer(false);
    renderLoading();
    if (box) standIn(cur.origin);
    if (!wasOpen) show(cur.origin, box);
    else if (box) grow(box);
    // The overlay is the scroller and keeps its offset across closes.
    root.scrollTop = 0;
    titleEl.focus({ preventScroll: true });
    load(cur);
  }

  /* A person's own pick opened, however it was, is part of what their taste portrait is made from, and is
     their use of mediaman. Told once a page: the server keeps only the first. */
  var picksOpened = {};
  function notePickOpened(c) {
    var pick = /^pick-(\d{1,12})$/.exec(c.pickRef || '');
    if (!pick || picksOpened[pick[1]] || !(window.MM && MM.api)) return;
    picksOpened[pick[1]] = true;
    MM.api.post('/api/watch/picks/' + pick[1] + '/opened').catch(function () {});
  }

  function titleOf(ref, opts, origin) {
    return {
      ref: ref,
      origin: opts.origin || origin,
      card: opts.origin || null, // its own, that it shrinks back into: not the one of the title it was opened from
      title: opts.title || '',
      kind: kindOf(ref, opts.kind),
      data: null,
      facts: undefined,    // an admin's: undefined till read, null where there are none, false where unread
      pickRef: PICK_RE.test(ref) ? ref : PICK_RE.test(opts.pick || '') ? opts.pick : null,
      // why it is a pick, once known: { reason, because, early }; early: its preview's or its card's, which names no titles
      pick: opts.why ? { reason: String(opts.why), because: [], early: true } : null,
      said: '',            // the words of it its preview was read by: they go on as they are
      noWide: false,       // its preview has tried its wide pictures: there is none
      onPick: null,
      onThumbs: null,
      atEpisodes: !!opts.atEpisodes,
      withTrailer: opts.trailer || '', // the YouTube key of the trailer that starts once the title is in
      opensOn: opts.season,
      asks: 0,             // presses sent: a title read before one is read again
      detailTries: 0,
      room: 0,             // what is left above the seasons, for them to stay where they were
      go: null,            // its button and line, kept while it is drawn again
      seasons: null,       // where its seasons are drawn, likewise
      aside: null,         // and the admin's card
      told: undefined,     // what the page's cards were last told of its download
      openedAs: ref,     // a title scanned meanwhile goes on under its library ref
      marksAsked: 0,
      ratings: null,     // those that come after the title: { early, came, asked }; early came with it, asked is the request
      outOfLibrary: false, // opened as a library title that was evicted since
      ctrl: null,
      seq: ++seq
    };
  }

  /* ── Drawn before it is open ──
     A preview scrolled open draws its title's page at the first of the scroll, and opens it
     as it arrives there, or takes it back: until then it is in no history, and has no focus. */

  /* The title *ref* as it would open: in full where it has been asked for and has come, else
     what its preview says of it (opts.preview, with the card's opts.poster, opts.watched and
     opts.tmdbRef; opts.noWide: it has no wide picture). */
  function draw(ref, opts) {
    if (isOpen || drawn || !REF_RE.test(ref)) return false;
    afterClose = false; // another title takes the place: the press is no longer wanted
    if (leaving) leaving();
    letGo();
    closeDialogs();
    drawn = { was: cur };
    cur = titleOf(ref, opts, null);
    var full = (askAhead(ref, true) || {}).data;
    if (full && full.library_ref && full.library_ref !== ref) full = null; // it opens as that one
    var d = full || (opts.preview && draftOf(opts));
    if (opts.preview) cur.said = opts.preview.overview || '';
    cur.noWide = !!opts.noWide;
    closeTrailer(false);
    unveil();
    renderLoading();
    if (d) {
      cur.data = d;
      cur.title = d.title || cur.title;
      address.retitle();
      cur.kind = d.kind;
      if (full && ref === cur.pickRef) takePick(cur, full);
      else if (opts.preview && (opts.preview.why || opts.preview.reason)) cur.pick = { reason: opts.preview.why || opts.preview.reason, because: [], early: true };
      learn(ref, d);
      renderContent(false);
      settleHero();
    }
    return true;
  }

  /* The preview's reply as the title's own, for what both of them show. */
  function draftOf(opts) {
    var p = opts.preview;
    var d = Object.assign({ draft: true, poster_url: opts.poster, ratings_pending: true, watched: !!opts.watched }, p);
    var held = /^(movie|show)-([0-9]+)$/.exec(p.library_ref || '');
    if (held) Object.assign(d, { mark_kind: held[1], mark_key: held[2] });
    else d.tmdb_ref = opts.tmdbRef;
    if (p.download) {
      var body = (p.download.request || {}).body || {};
      d.download = Object.assign({ service: p.kind === 'movie' ? 'radarr' : 'sonarr', tmdb_id: body.tmdb_id }, p.download);
    }
    return d;
  }

  /* Open the title that is drawn. */
  function openDrawn() {
    var c = cur;
    drawn = null;
    isOpen = true;
    MM.dom.placed(root, 'mine');
    notePickOpened(c);
    address.push('title', titleUrl(c.ref));
    keepPick();
    MM.inertPage.hold(root, cardHolders);
    growFrom(c.origin);
    if (!c.data || c.data.draft) root.setAttribute('aria-busy', 'true');
    titleEl.focus({ preventScroll: true });
    load(c);
  }

  function undraw() {
    cur = drawn.was;
    drawn = null;
    shut();
  }

  /* Ask for the title *ref*, which may be about to open. One on its way is let be, unless
     this one is *wanted* now. Returns what is asked of it, or null. */
  function askAhead(ref, wanted) {
    var now = Date.now();
    if (ahead && (ahead.failed || now - ahead.at >= AHEAD_FRESH_MS)) ahead = null;
    if (ahead && ahead.ref === ref) return ahead;
    if (ahead && !ahead.data && !wanted) return null;
    aheadAt = aheadAt.filter(function (at) { return now - at < 60000; });
    if (!REF_RE.test(ref) || aheadAt.length >= AHEAD_MOST) return null;
    if (!wanted && now - aheadRefusedAt < AHEAD_REFUSED_MS) return null;
    aheadAt.push(now);
    var a = ahead = { ref: ref, at: now, ctrl: new AbortController(), promise: null, data: null, failed: false };
    a.promise = get(apiUrl(ref) + (wanted ? '' : '?ahead=1'), a.ctrl);
    a.promise.then(function (data) { a.data = data; }, function (err) {
      a.failed = true;
      if (!wanted && err && err.status === 429) aheadRefusedAt = Date.now();
    });
    return a;
  }

  /* What was asked ahead of *ref*, for the one who opens it. */
  function takeAhead(ref) {
    var a = ahead;
    if (!a || a.ref !== ref || a.failed || Date.now() - a.at >= AHEAD_FRESH_MS) return null;
    ahead = null;
    return a;
  }

  /* Something has changed that a title asked for ahead does not know of. A page drawn from
     it is asked for again as it opens; what the drawn page tells of itself is no change. */
  ['mm:title-changed', 'mm:watch-marked', 'mm:watch-kept', 'mm:watch-admin'].forEach(function (name) {
    document.addEventListener(name, function (e) {
      if (drawn && telling) return;
      if (name === 'mm:title-changed' && !(ahead && e.detail.ref === ahead.ref) && !(drawn && e.detail.ref === cur.ref)) return;
      ahead = null;
      if (drawn) cur.stale = true;
    });
  });

  /* The preview's picture over the hero. */
  function dropPicture() {
    if (window.MMWatch.preview) window.MMWatch.preview.letGo();
  }

  /* What the title on show needs to be found as it is left. */
  function keepPlace() {
    if (!cur || !cur.data || cur.data.draft || cur.gone) return;
    cur.at = root.scrollTop;
    cur.seasonsOpen = window.MM.title.seasons.kept();
    cur.focus = focusKey();
    cur.row = focused() && focused().getAttribute('data-k');
    cur.ring = !!document.activeElement && document.activeElement.matches(':focus-visible');
    delete kept[cur.ref];
    kept[cur.ref] = cur;
    var refs = Object.keys(kept);
    if (refs.length > KEPT_MOST) delete kept[refs[0]];
  }

  /* A card off the page takes no focus, and would keep all it stood among. */
  function letGo() {
    Object.keys(kept).map(function (ref) { return kept[ref]; }).concat(cur || []).forEach(function (c) {
      if (c.origin && !document.body.contains(c.origin)) c.origin = null;
      if (c.card && !document.body.contains(c.card)) c.card = null;
    });
  }

  /* Show a title left earlier as it was left, then bring it up to date. */
  function comeBack(c) {
    dropPicture();
    var wasOpen = isOpen;
    isOpen = true;
    MM.dom.placed(root, 'mine');
    afterClose = false;
    if (leaving) leaving(); // it turns round from where it is
    closeDialogs();
    if (wasOpen) {
      crossFade();
      keepPlace();
    }
    if (cur && cur.ctrl) cur.ctrl.abort();
    stopNow();
    dropRatings();
    cur = c;
    c.ctrl = null;
    closeTrailer(false);
    root.hidden = false;
    root.classList.remove('is-entering', 'is-leaving', 'is-trailer', 'ttl--admin');
    nameClose();
    if (!wasOpen) root.classList.add('is-aside');
    lockPage(true);
    MM.inertPage.hold(root, cardHolders);
    statusEl.textContent = '';
    body.style.marginBottom = '';
    showPictures(c.data);
    if (trying) {
      root.classList.remove('is-short', 'is-late');
      afterPictures(function () { if (c === cur && isOpen) settleHero(); });
    }
    window.MM.title.seasons.comeBack(c.seasonsOpen);
    renderContent(false);
    root.scrollTop = c.at;
    aboutMiddle();
    void root.offsetWidth; // it comes back from where it went
    root.classList.remove('is-aside');
    cast.land(c.focus);
    if (c.focus) restoreFocus(c.focus, c.ring);
    else if (byRow(c.row)) byRow(c.row).focus({ preventScroll: true, focusVisible: c.ring });
    else titleEl.focus({ preventScroll: true });
    watchNow(c);
    refresh(true);
    if (c.data && c.data.download && c.data.download.answered === false) askLate(c, 0);
    cameBack = c;
    Promise.resolve().then(function () { cameBack = null; });
  }

  /* What shrinks or grows does it about the middle of what is in sight. */
  function aboutMiddle() {
    sheet.style.transformOrigin = '50% ' + Math.round(root.scrollTop + window.innerHeight / 2 - sheet.offsetTop) + 'px';
  }

  /* 'movie', 'show' or '' while the title loads: from the ref, else from
     whoever opened it or a card of it on the page (a pick's ref says neither). */
  function kindOf(ref, given) {
    var m = /^(movie|tmdb-movie|show|tmdb-tv)-/.exec(ref);
    if (m) return /movie/.test(m[1]) ? 'movie' : 'show';
    if (given === 'movie' || given === 'show') return given;
    var card = document.querySelector('[data-title-ref="' + ref + '"][data-kind]');
    var kind = card ? card.getAttribute('data-kind') : '';
    return kind === 'movie' || kind === 'show' ? kind : '';
  }

  /* Where focus goes from a title no card opened, or whose card has gone: the first of *selector* on the screen, as
     one off it would send the next Tab far from where the person is. */
  function onScreen(selector) {
    return toArray(document.querySelectorAll(selector)).filter(function (n) {
      var r = n.getBoundingClientRect();
      return n.getClientRects().length && r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth &&
        !n.closest('.is-leaving');
    })[0];
  }

  function cardOf(ref) { return onScreen('[data-title-ref="' + ref + '"]'); }

  /* What the title on show has asked or opened must not outlive it, over a page that
     would have the focus. */
  function closeDialogs() {
    if (window.MM.title.sheet) window.MM.title.sheet.close();
    if (window.ModalA11y) window.ModalA11y.closeFrom(root);
  }

  function requestClose() { address.close('title'); }

  /* The link to Downloads inside the title: the panel opens over the page, so the title shuts
     first, and its own close puts the focus, the scroll and the address right; the press is
     then made again, on a link of the page, once the title has shut. */
  var afterClose = false;
  var presses = 0;
  root.addEventListener('click', function (e) {
    var link = e.target.closest && e.target.closest('[data-dl-open]');
    if (!link || !isOpen || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    e.stopPropagation();
    afterClose = true;
    var press = ++presses;
    // A close that never comes must not leave the press waiting for some later one: once the
    // address is done with it, a title still open is staying; one that has begun to shut keeps
    // the press however long its close takes.
    // A press waiting behind another step drops the earlier one's close: only the latest may clear.
    address.close('title', function () { if (isOpen && press === presses) afterClose = false; });
  });

  /* *aside*: another page takes the place of what is under the title, which
     Back will bring back. */
  function close(aside) {
    if (!isOpen) return;
    dropGhost();
    closeDialogs();
    dropPicture();
    keepPlace();
    isOpen = false;
    letPageOn();
    // What is under Close comes under the finger.
    MM.dom.placed(document.body, 'mine');
    stopNow();
    closeTrailer(false);
    MM.inertPage.release(root);
    cast.drop();
    if (cur && cur.ctrl) cur.ctrl.abort();
    dropRatings();
    if (window.MMWatch.keep) window.MMWatch.keep.closeMenu(false);
    var origin = cur && cur.origin;
    seq++;
    root.classList.remove('is-entering');
    if (aside) {
      aboutMiddle();
      lockPage(false);
    }
    root.classList.add(aside ? 'is-aside' : 'is-leaving');
    var to = aside ? null : origin && document.body.contains(origin) && !origin.closest('.is-leaving') ? origin
      : cur && (cur.fallback || cardOf(cur.ref) || cardOf(cur.openedAs) || onScreen('.watch-card__link') || core.byId('main-content'));
    // A card of the search sheet, shut now, takes no focus: the spare does, as for the sheet's own picks.
    var inSheet = to && to.closest && to.closest('.watch-sheet');
    if (inSheet && !inSheet.classList.contains('is-on')) to = core.spareFocus();
    var flicked = parseFloat(sheet.style.getPropertyValue('--pull-ms'));
    // Back into the card it came from, where that is in sight; one pulled down goes on down.
    var box = !aside && !flicked && to && to === cur.card && canMorph() ? cardBox(to) : null;
    if (!box) stopMorph();
    var after = function () {
      leaving = null;
      if (isOpen) return;
      // Set here, where it costs nothing, not where a page is drawn.
      root.scrollTop = 0;
      shut();
    };
    leaving = box ? shrink(box, after)
      : afterAnimation(sheet, aside ? core.tokenMs('--dur-slow', 250) : flicked || core.tokenMs('--dur', 200), after);
    if (to && document.body.contains(to)) to.focus({ preventScroll: true });
    else if (root.contains(document.activeElement)) document.activeElement.blur();
  }

  function shut() {
    letPageOn(); // a preview taken back never drew the title its held work waited on
    stopMorph();
    root.hidden = true;
    unpull();
    root.classList.remove('is-leaving', 'is-aside', 'ttl--admin');
    root.removeAttribute('aria-busy');
    emptyBody();
    lockPage(false);
    if (afterClose) {
      afterClose = false;
      var link = document.body.appendChild(el('a'));
      link.setAttribute('href', '/?dl=1');
      link.setAttribute('data-dl-open', '');
      link.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
      link.remove();
    }
  }

  /* The title left the library: its cards and banner go from the library's rows, and those
     of what can be had lead to it there. The focus goes on from what it was on. */
  function drop(ref) {
    function was(c) { return c && (c.ref === ref || c.openedAs === ref); }
    Object.keys(kept).forEach(function (key) { if (was(kept[key])) delete kept[key]; });
    var mine = was(cur) ? cur : null;
    if (mine) mine.gone = true; // not to be kept as it closes
    /* Where the focus goes from *node*, as *take* takes it away. */
    function leave(node, take) {
      var lost = node.contains(document.activeElement);
      var from = cur && cur.origin && node.contains(cur.origin);
      var to = take() || core.spareFocus();
      if (from) {
        cur.origin = null;
        cur.fallback = to;
      }
      if (lost && to) to.focus({ preventScroll: true });
    }
    toArray(document.querySelectorAll('.watch-banner')).forEach(function (banner) {
      var link = banner.querySelector('[data-title-ref]');
      if (banner.hasAttribute('inert') || (banner.getAttribute('data-dismiss-ref') !== ref &&
          !(link && link.getAttribute('data-title-ref') === ref))) return;
      leave(banner, function () {
        if (!(window.scrollY > 0)) {
          window.MMWatch.keep.foldAway(banner);
          banner.setAttribute('inert', '');
          return;
        }
        // Above what is on the screen, which stays where it is.
        var below = banner.nextElementSibling;
        var top = below && below.getBoundingClientRect().top;
        banner.remove();
        if (below) window.scrollBy({ top: below.getBoundingClientRect().top - top, behavior: 'instant' });
      });
    });
    toArray(document.querySelectorAll('.watch-card')).forEach(function (card) {
      var link = card.querySelector('.watch-card__link');
      if (!link || root.contains(card) || card.classList.contains('is-kept') || card.classList.contains('is-gone')) return;
      var own = link.getAttribute('data-title-ref');
      if (own !== ref && card.getAttribute('data-dismiss-ref') !== ref && libraryRef(link.getAttribute('href')) !== ref) return;
      var tmdb = link.getAttribute('data-tmdb-id');
      var there = /^tmdb-/.test(own || '') ? own
        : tmdb ? (/^movie-/.test(ref) ? 'tmdb-movie-' : 'tmdb-tv-') + tmdb : null;
      if (link.hasAttribute('data-in-library') && there) {
        link.removeAttribute('data-in-library');
        link.setAttribute('data-title-ref', there);
        address.name(there, cardTitle(link), mine && mine.data && mine.data.year);
        link.setAttribute('href', address.path('/#title=' + there));
        toArray(card.querySelectorAll('.watch-badge--in')).forEach(function (b) { b.remove(); });
        return;
      }
      leave(card, function () {
        if (card.parentNode.querySelector('[data-results-head]')) return dropResult(card);
        return window.MMWatch.keep.fromRow(card, card.closest('.watch-row'), card.getClientRects().length > 0, '.watch-card__link').focus;
      });
    });
    // Opened from what stays but leads nowhere now, such as a suggestion.
    if (!mine || mine.fallback) return;
    var from = mine.origin && mine.origin.closest('[data-title-ref]');
    if (!from || from.getAttribute('data-title-ref') === ref) {
      mine.origin = null;
      mine.fallback = core.spareFocus();
    }
  }

  /* The library title ("movie-<key>", "show-<key>") a link's address names, in its path or its
     old forms; a card the library holds may open as its TMDB title, and is found by this. */
  function libraryRef(href) {
    var old = /^\/watch\/(movie|show)\/([0-9]{1,18})(?:\?|$)/.exec(href || '');
    if (old) return old[1] + '-' + old[2];
    var at = href ? /#title=((?:movie|show)-[0-9]{1,18})(?:&|$)/.exec(address.plain(href)) : null;
    return at ? at[1] : null;
  }

  /* Out of the search results: its group's heading counts one fewer, and goes with the last. */
  function dropResult(card) {
    var grid = card.parentNode;
    function isCard(n) { return n && n.classList.contains('watch-card'); }
    var before = card.previousElementSibling;
    var after = card.nextElementSibling;
    var head = before;
    while (head && !head.hasAttribute('data-results-head')) head = head.previousElementSibling;
    card.remove();
    if (head && (isCard(before) || isCard(after))) {
      var count = head.querySelector('.results-group__count');
      count.textContent = count.textContent.replace(/\d+/g, function (n) { return n - 1; }).replace(/^1 titles/, '1 title');
    } else if (head) head.remove();
    var next = isCard(after) ? after : isCard(before) ? before : grid.querySelector('.watch-card');
    if (next) return next.querySelector('.watch-card__link');
    if (!grid.querySelector('.results-none')) grid.insertBefore(el('p', 'results-none', 'No title matches'), grid.children[0] || null);
    return null;
  }

  /* ── Loading ── */

  function get(url, ctrl) {
    return MM.api.get(url, ctrl ? { signal: ctrl.signal } : undefined);
  }

  function load(c) {
    if (c.ctrl) c.ctrl.abort();
    var early = takeAhead(c.ref);
    var ctrl = early ? early.ctrl : typeof AbortController === 'function' ? new AbortController() : null;
    c.ctrl = ctrl;
    // Asked for with the title, so that it is mostly known when the title arrives.
    var first = ownPicture(c.ref);
    if (first) el('img').setAttribute('src', first);
    if (c.pickRef && c.pickRef !== c.ref) askPick(c, ctrl);
    // It may have been rated since, in another tab.
    if (window.MM.ratings) window.MM.ratings.read([c.ref], { again: true });
    // What was asked for ahead may be refused by its own limit, which a title opened is not.
    var asked = early ? early.promise.catch(function (err) {
      if (err && (err.name === 'AbortError' || err.status === 404)) throw err;
      return get(apiUrl(c.ref), ctrl);
    }) : get(apiUrl(c.ref), ctrl);
    asked.then(function (data) {
      if (c !== cur || !isOpen) return;
      if (c.ref === c.pickRef) takePick(c, data);
      if (data.library_ref && data.library_ref !== c.ref && REF_RE.test(data.library_ref)) {
        switchTo(c, data);
        return;
      }
      showPictures(data);
      afterPictures(function () {
        afterPick(c, function () {
          afterThumbs(c, function () {
            if (c === cur && isOpen) arrive(c, data);
          });
        });
      });
    }).catch(function (err) {
      if (err && err.name === 'AbortError') return;
      if (c !== cur || !isOpen) return;
      renderFailed(err);
    });
  }

  /* A TMDB title found in the library opens as the library title; a library title evicted
     since opens as its TMDB title, which is not in the library. */
  function switchTo(c, data) {
    var arrived = libraryRefOf(data.library_ref);
    learn(c.ref, data);
    if (arrived) fire(c.ref, 'in_library', null);
    if (hashRef() === c.ref) readdress(data.library_ref);
    var wasHeld = libraryRefOf(c.ref);
    c.ref = data.library_ref;
    if (wasHeld && !arrived) {
      c.outOfLibrary = true;
      renderLoading();
    }
    load(c);
  }

  function libraryRefOf(ref) { return /^(movie|show)-/.test(ref || ''); }

  /* The entry the address is at is the same title's, under another ref. */
  function readdress(ref) { address.replace('title', titleUrl(ref)); }

  /* ── Why it is a pick ── */

  function takePick(c, data) {
    c.pick = { reason: data.why || data.reason || '', because: data.because_of || [] };
  }

  /* A title open under its library ref says nothing of the pick it was listed as. */
  function askPick(c, ctrl) {
    if (c.pick && !c.pick.early) return;
    function known(data) {
      takePick(c, data);
      if (c !== cur || !isOpen) return;
      if (c.onPick) c.onPick();
      var box = c.data && body.querySelector('.ttl__reason');
      if (!box) return;
      var fresh = pickBox(c.pick);
      if (fresh.textContent === box.textContent) return;
      var slide = core.flip(followers(box));
      box.replaceWith(fresh);
      slide();
    }
    get(apiUrl(c.pickRef), ctrl).then(known, function (err) {
      if (!(err && err.name === 'AbortError') && !c.pick) known({});
    });
  }

  /* Run *fn* once why the title is a pick is known, or that takes too long: it
     then comes into a box that waits for it. */
  function afterPick(c, fn) {
    if (!c.pickRef || c.pick) { fn(); return; }
    function go() {
      if (c.onPick !== go) return;
      c.onPick = null;
      clearTimeout(timer);
      fn();
    }
    var timer = setTimeout(go, PICTURE_WAIT_MS);
    c.onPick = go;
  }

  /* The AI label, the reason and the titles behind it; *pick* null: not known yet. */
  function pickBox(pick) {
    var box = el('section', 'ttl__reason');
    box.setAttribute('aria-label', 'Why it’s here');
    var head = el('p', 'ttl__reason-head');
    head.appendChild(core.aiLabel('AI pick'));
    box.appendChild(head);
    if (!pick) {
      box.setAttribute('aria-busy', 'true');
      box.appendChild(skel('skel--line'));
      box.appendChild(skel('skel--line', '62%'));
      return box;
    }
    if (pick.reason || pick.because.length) head.appendChild(el('span', '', 'Why you’ll like it'));
    if (pick.reason) box.appendChild(el('p', '', pick.reason));
    var named = pick.because.some(function (title) { return pick.reason.indexOf(title) >= 0; });
    if (pick.because.length && !named) {
      var because = el('p', 'ttl__because', 'Because you played ');
      pick.because.forEach(function (title, i) {
        if (i) because.appendChild(document.createTextNode(i === pick.because.length - 1 ? ' and ' : ', '));
        because.appendChild(el('b', '', title));
      });
      box.appendChild(because);
    }
    return box;
  }


  /* ── The person's own rating ── */

  /* Run *fn* once it is known whether the title can be rated, or that takes too long. One
     named by TMDB always can. */
  function afterThumbs(c, fn) {
    var ratings = window.MM.ratings;
    function known() { return ratings.canRate(c.ref) !== undefined; }
    if (!ratings || /^tmdb-/.test(c.ref) || known()) { fn(); return; }
    function go() {
      if (c.onThumbs !== told) return;
      c.onThumbs = null;
      clearTimeout(timer);
      fn();
    }
    function told() { if (known()) go(); }
    var timer = setTimeout(go, PICTURE_WAIT_MS);
    c.onThumbs = told;
  }

  document.addEventListener('mm:rating', function () { if (cur && cur.onThumbs) cur.onThumbs(); });

  function mountThumbs(main) {
    var ratings = window.MM.ratings;
    var ref = cur.rateRef || cur.ref;
    if (!ratings || ratings.canRate(ref) === false) return;
    thumbs = ratings.mount(ref);
    toArray(thumbs.node.querySelectorAll('button')).forEach(function (b, i) {
      b.setAttribute('data-ttl-act', 'rate-' + ratings.LEVELS[i].level);
    });
    main.appendChild(thumbs.node);
  }

  function dropThumbs() {
    if (thumbs) thumbs.destroy();
    thumbs = null;
  }

  function arrive(c, data) {
    // The pick's own trailer, where what is known of the title has none.
    if (c.withTrailer && !data.draft && !trailerKey(data) && trailerKey({ trailer_key: c.withTrailer })) data.trailer_key = c.withTrailer;
    if (c.data === data) settleDrawn();
    else {
      var old = c.data && (c.data.draft || c.stale) ? leadParts() : null;
      c.stale = false;
      if (old && c.ratings) c.ratings = { early: c.ratings.early, came: data.ratings_pending ? null : {}, asked: null };
      c.data = data;
      c.title = data.title || c.title;
      if (c === cur) address.retitle();
      learn(c.ref, data);
      settleHero();
      renderContent(true, old);
    }
    // Its cards may have been drawn before it was marked elsewhere; under the title, they wait for it to be drawn.
    if (core.markOf(data) && window.MMWatch.marks) {
      afterPaint(function () { if (c.data === data) window.MMWatch.marks.paint(core.markOf(data), !!data.watched); });
    }
    if (c.atEpisodes) toEpisodes();
    if (c.opensOn !== undefined && data.kind === 'show') {
      window.MM.title.seasons.open(c.opensOn);
      c.opensOn = undefined;
    }
    if (c.withTrailer && !data.draft) {
      c.withTrailer = '';
      if (c === cur && trailerKey(data) && !trailerOn()) {
        address.push('trailer', address.url({}));
        keepPick();
        openTrailer();
      }
    }
    watchNow(c);
    if (data.download && data.download.answered === false) askLate(c, 0);
    if (isAdmin) loadFacts(c);
    retryDetails(c);
  }

  /* TMDB gave nothing the first time (it was busy or down): no tagline, cast or genres. It is
     asked again a few times, so that the page fills in as it answers. */
  function lacksDetails(d) {
    return !!d && !d.draft && d.tmdb_configured !== false && !(d.cast || []).length && !(d.genres || []).length && !d.tagline;
  }

  function retryDetails(c) {
    clearTimeout(c.detailTimer);
    var wait = DETAIL_RETRY_MS[c.detailTries || 0];
    if (!wait || !lacksDetails(c.data)) return;
    c.detailTimer = setTimeout(function () {
      if (c !== cur || !isOpen || !lacksDetails(c.data)) return;
      c.detailTries++;
      refresh();
      retryDetails(c);
    }, wait);
  }

  /* A title drawn in full asks for nothing until it is open. */
  function settleDrawn() {
    askRatings(cur);
    var slot = body.querySelector('[data-ttl-part="films"]');
    if (slot) {
      var had = body.children.length;
      window.MMWatch.collection.into(body, cur.ref, cur.data.kind, cur.data.in_collection);
      if (body.children.length > had) slot.replaceWith(body.children[had]);
      else slot.remove();
    }
  }

  /* What the title's first part shows: each piece by what it is, what it says and where it
     stands. A row of them, or the box of why it is a pick, says nothing of its own. */
  function leadParts() {
    var out = [];
    function add(n, box) {
      var r = n.getBoundingClientRect();
      out.push({ node: n, name: n.className.split(' ').slice(0, 3).join(' ') + (n.getAttribute('data-ttl-act') || ''),
        box: box, text: box ? '' : n.textContent, left: r.left, top: r.top });
    }
    add(kindEl, false);
    add(taglineEl, false);
    toArray(metaEl.children).forEach(function (n) { add(n, false); });
    toArray(body.querySelectorAll('.ttl__main')).forEach(function (main) {
      toArray(main.children).forEach(function (n) {
        if (n.hidden) return;
        var box = ['ttl__actions', 'ttl__ratings', 'ttl__reason'].some(function (c) { return n.classList.contains(c); });
        add(n, box);
        if (box) toArray(n.children).forEach(function (inner) { add(inner, false); });
      });
    });
    return out;
  }

  /* What says the same as it did stays, or goes on from where that stood; the rest fades in. */
  function goOn(old) {
    var opts = { duration: core.tokenMs('--dur', 200), easing: core.token('--ease-out', 'ease-out') };
    leadParts().forEach(function (now) {
      var was = old.filter(function (o) { return o.name === now.name && o.text === now.text; })[0];
      if (!was) {
        core.fadeIn(now.node);
        return;
      }
      var dx = was.left - now.left;
      var dy = was.top - now.top;
      if (now.box || (!dx && !dy) || core.reduceMotion() || !now.node.animate) return;
      now.node.animate([{ transform: 'translate(' + dx + 'px, ' + dy + 'px)' }, { transform: 'none' }], opts);
    });
  }

  /* To the show's episodes, unless the person has scrolled or moved the focus meanwhile. */
  function toEpisodes() {
    var sec = cur.seasons;
    var heading = sec && sec.querySelector('.ttl__sec-title');
    if (!heading || root.scrollTop || document.activeElement !== titleEl) return;
    heading.setAttribute('tabindex', '-1');
    heading.focus({ preventScroll: true });
    // Not by its box, which is off while the sheet grows.
    root.scrollTo({ top: sheet.offsetTop + sec.offsetTop - bar.offsetHeight - 8, behavior: core.reduceMotion() ? 'auto' : 'smooth' });
  }

  /* A title with no picture has a short head. */
  function settleHero() {
    root.classList.toggle('is-short', [heroSkel, art, fill, poster].every(function (n) { return n.hidden; }));
  }

  /* Load the title again without the skeleton (after a Keep, or once something of it has
     landed); what changed is swapped in where it is. *quiet*: nothing is drawn again when
     the title is as it was. */
  function refresh(quiet) {
    var c = cur;
    if (!c || !isOpen || !c.data) return;
    var asks = c.asks;
    var marks = c.marksAsked;
    get(apiUrl(c.ref)).then(function (data) {
      if (c !== cur || !isOpen || marks !== c.marksAsked) return; // a mark's own answer is newer
      if (asks !== c.asks) { refresh(quiet); return; } // something was asked for meanwhile
      if (data.library_ref && data.library_ref !== c.ref && REF_RE.test(data.library_ref)) {
        if (libraryRefOf(data.library_ref)) fire(c.ref, 'in_library', null);
        else c.outOfLibrary = true;
        if (hashRef() === c.ref) readdress(data.library_ref);
        // Rated still by its TMDB ref, which can always be rated: the library's may have no TMDB match yet.
        if (/^tmdb-/.test(c.ref)) c.rateRef = c.ref;
        c.ref = data.library_ref;
        stopNow();
        refresh();
        return;
      }
      offerAgain(c, data);
      if (reader) data.now = reader.set(data.now);
      var same = quiet && JSON.stringify(data) === JSON.stringify(c.data);
      c.data = data;
      if (!same) renderContent(false);
      if (!reader) watchNow(c);
      if (isAdmin) loadFacts(c);
    }).catch(function (err) {
      if (c !== cur || !isOpen || !err || err.status !== 404) return;
      if (/^(movie|show)-/.test(c.ref) && c.data.tmdb_ref) titleGone(c);
      else if (/^(movie|show)-/.test(c.ref)) leftLibrary(c.ref);
    });
  }

  /* Deleted from under the overlay: nothing left to show. */
  function leftLibrary(ref) {
    drop(ref);
    if (isOpen && cur && cur.ref === ref) requestClose();
  }

  /* A title deleted from under its page stays, as the one it is known by, with Get. */
  function titleGone(c) {
    var there = c.data.tmdb_ref;
    drop(c.ref);
    c.gone = false;
    stopNow();
    if (hashRef() === c.ref) readdress(there);
    c.ref = there;
    c.outOfLibrary = true;
    c.data = null;
    c.facts = undefined;
    // The question's button had the focus, and what opened it is gone.
    var had = focused() || document.activeElement === document.body;
    renderLoading();
    if (had) titleEl.focus({ preventScroll: true });
    load(c);
  }

  function loadFacts(c) {
    // Asked twice in a row, only the last answer is drawn: the first would only be drawn over.
    var asked = c.factsAsked = (c.factsAsked || 0) + 1;
    function took(facts) {
      if (c !== cur || !isOpen || asked !== c.factsAsked) return;
      c.facts = facts;
      // The seasons and an open sheet stand on them too.
      drawParts();
    }
    get('/api/watch/admin/title/' + encodeURIComponent(page.ref())).then(took, function (err) {
      // 404: neither the library nor the downloader knows it. Else what was read before stays.
      took(err && err.status === 404 ? null : c.facts || false);
    });
  }

  /* ── Rendering ── */

  /* *keep*: a part left where it stands. */
  function emptyBody(keep) {
    cast.drop(); // it stands on the people in there
    dropThumbs();
    if (keep) toArray(body.childNodes).forEach(function (n) { if (n !== keep) n.remove(); });
    else body.textContent = '';
    drawnFor = null;
  }

  function renderLoading() {
    pageWork = pageWork || [];
    root.setAttribute('aria-busy', 'true');
    root.classList.remove('is-short', 'is-late');
    var origin = cur.origin && cur.origin.closest ? cur.origin : null;
    var card = origin && origin.closest('.watch-card');
    var held = !cur.outOfLibrary && (libraryRefOf(cur.ref) ||
      !!(origin && (origin.closest('[data-in-library]') || (card && card.querySelector('[data-in-library]')))));
    root.classList.toggle('ttl--admin', isAdmin);
    if (heroEase) heroEase.cancel();
    hide(heroSkel, false);
    clearPictures();
    kindEl.textContent = cur.kind ? kindLabel({ kind: cur.kind }) : '';
    titleEl.textContent = cur.title;
    if (!cur.title) titleEl.appendChild(skel('skel--line ttl__title-skel'));
    hide(taglineEl, false);
    taglineEl.textContent = '';
    taglineEl.appendChild(skel('skel--line ttl__tagline-skel'));
    metaEl.textContent = '';
    metaEl.appendChild(skel('skel--line ttl__meta-skel'));
    player.textContent = '';
    statusEl.textContent = '';

    emptyBody();
    body.style.marginBottom = '';
    var lead = el('div', 'ttl__lead');
    var main = el('div', 'ttl__main');
    var actions = el('div', 'ttl__actions');
    actions.appendChild(skel('skel--pill', '150px'));
    if (held && window.MM.playOn) {
      actions.classList.add('has-play-on');
      actions.appendChild(skel('skel--pill ttl__play-on'));
    }
    var search = window.MMWatch.search;
    var like = search && search.canLike && search.canLike(cur.ref) && actions.appendChild(skel('skel--pill', '205px'));
    if (like) like.style.minWidth = '181px'; // as its words are on a phone
    // Most titles have a trailer: room is kept for one unless what is known of it already says not.
    var early = cur.data || (ahead && ahead.ref === cur.ref ? ahead.data : null);
    var trailer = !early || trailerKey(early) ? actions.appendChild(skel('skel--pill', '158px')) : null;
    // Watched: round, beside the first button after Play, as fillActions puts it.
    var mark = held && skel('skel--pill mk-title');
    if (mark && (like || trailer)) (like || trailer).after(mark);
    else if (mark) actions.appendChild(mark);
    main.appendChild(actions);
    var under = el('div', 'ttl__under');
    // Its card says how far it was watched, as the page is about to.
    if (held && card && card.querySelector('.watch-bar')) {
      var progress = el('div', 'ttl__progress');
      progress.appendChild(skel('skel--line', '240px'));
      under.appendChild(progress);
    }
    if (under.children.length) main.appendChild(under);
    if (window.MM.ratings && window.MM.ratings.canRate(cur.ref) !== false) {
      var thumbsSkel = el('div', 'ttl__rate-skel');
      thumbsSkel.appendChild(skel('skel--pill'));
      main.appendChild(thumbsSkel);
    }
    var pills = el('div', 'ttl__ratings ttl__ratings-skel');
    pills.appendChild(skel('skel--line', '220px'));
    main.appendChild(pills);
    var lines = el('div', 'ttl-skel-lines');
    lines.appendChild(skel('skel--line'));
    lines.appendChild(skel('skel--line'));
    lines.appendChild(skel('skel--line', '72%'));
    main.appendChild(lines);
    if (held && cur.kind === 'movie') main.appendChild(el('p', 'ttl__credit')).appendChild(skel('skel--line', '200px'));
    lead.appendChild(main);
    if (isAdmin) {
      // Its rows are drawn as places until the facts are in.
      cur.facts = undefined;
      cur.aside = el('aside');
      lead.appendChild(cur.aside);
      window.MM.title.manage.draw(cur.aside);
    }
    body.appendChild(lead);
    sectionsToCome();
  }

  /* What is under the title's first part, until it is known. */
  function sectionsToCome() {
    if (cur.kind === 'show' || /^tmdb-tv-/.test(cur.ref)) {
      var sec = el('section', 'ttl__seasons');
      sec.setAttribute('aria-hidden', 'true');
      sec.appendChild(skel('skel--line ttl__sec-skel'));
      var rows = sec.appendChild(el('div', 'sl--wait'));
      for (var n = 0; n < 3; n++) rows.appendChild(skel(''));
      body.appendChild(sec);
    }
    var films = window.MMWatch.collection && (cur.kind === 'movie' || /^(tmdb-)?movie-/.test(cur.ref)) &&
      window.MMWatch.collection.skeleton(cur.ref);
    if (films) body.appendChild(films);
    var strip = el('section', 'ttl__castsec');
    strip.setAttribute('aria-hidden', 'true');
    strip.appendChild(skel('skel--line ttl__sec-skel'));
    var grid = el('div', 'ttl-cast');
    for (var i = 0; i < 8; i++) {
      var item = el('div', 'ttl-cast__item');
      item.appendChild(skel('skel--circle ttl-cast__avatar'));
      item.appendChild(skel('skel--line ttl-cast__name-skel'));
      grid.appendChild(item);
    }
    strip.appendChild(grid);
    body.appendChild(strip);
  }

  function renderFailed(err) {
    letPageOn();
    root.removeAttribute('aria-busy');
    if (cur.data && cur.data.draft) {
      // What its preview says of it stays.
      toArray(body.children).slice(1).concat(toArray(body.querySelectorAll('.ttl__ratings-wait, .ttl__credit'))).forEach(function (n) { n.remove(); });
      body.appendChild(failedBox(err));
      cur.failed = true;
      if (isAdmin) loadFacts(cur);
      return;
    }
    hide(heroSkel, true);
    clearPictures();
    root.classList.add('is-short');
    hide(taglineEl, true);
    metaEl.textContent = '';
    if (!cur.title) titleEl.textContent = 'Details';
    emptyBody();
    body.appendChild(failedBox(err));
  }

  /* When the day's lookups come back, on the person's own clock; the day too if it is over 12 hours off. */
  function backAt(seconds) {
    var s = Number(seconds);
    if (!(s > 0) || !isFinite(s)) return 'Try again tomorrow.';
    var at = new Date(Date.now() + s * 1000);
    var time = { hour: 'numeric', minute: '2-digit' };
    if (s <= 12 * 3600) return 'Back at ' + at.toLocaleTimeString(undefined, time) + '.';
    return 'Back ' + at.toLocaleString(undefined, { weekday: 'long', hour: time.hour, minute: time.minute }) + '.';
  }

  function failedBox(err) {
    var box = el('div', 'ttl__failed fade-in');
    box.setAttribute('role', 'alert');
    box.appendChild(icon('i-circle-exclamation'));
    var dayUsed = !!err && err.status === 429 && err.error === 'title_day_limit';
    box.appendChild(el('p', 'ttl__failed-line', dayUsed ? "Today’s lookups are used up" : "Couldn’t load details"));
    var why = dayUsed ? backAt(err.data && err.data.retry_after)
      : err && err.status === 404 ? 'This title is not available any more.'
      : err && err.status === 429 ? 'Too many lookups for now. Try again in a while.'
      : err && err.error === 'tmdb_not_configured' ? 'Titles outside the library need TMDB, which is not set up.'
      : err && err.error === 'network_error' ? err.message
      : 'Something went wrong. Try again in a moment.';
    box.appendChild(el('p', 'ttl__failed-why', why));
    var row = el('div', 'ttl__failed-actions');
    var retry = button('btn btn--lg watch-btn--grey', 'Try again');
    retry.addEventListener('click', function () {
      if (!cur) return;
      if (cur.data && cur.data.draft) {
        box.remove();
        sectionsToCome();
        cur.failed = false;
      } else renderLoading();
      titleEl.focus({ preventScroll: true });
      load(cur);
    });
    if (!err || err.status !== 404) row.appendChild(retry);
    var shut = button('btn btn--lg btn--ghost', 'Close');
    shut.addEventListener('click', requestClose);
    row.appendChild(shut);
    box.appendChild(row);
    return box;
  }

  function kindLabel(d) { return d.kind === 'movie' ? 'Movie' : 'TV series'; }

  function metaParts(d) {
    var parts = [];
    if (d.year) parts.push(d.year_end && d.year_end !== d.year ? d.year + '–' + d.year_end : String(d.year));
    if (d.kind === 'movie' && d.runtime_min) parts.push(dur(d.runtime_min));
    if (d.kind !== 'movie' && d.season_count) parts.push(plural(d.season_count, 'season', 'seasons'));
    return parts;
  }

  /* Those Explore has open there; the rest are words. */
  function genresPart(d) {
    var part = el('span');
    d.genres.slice(0, 3).forEach(function (name, i) {
      if (i) part.appendChild(document.createTextNode(', '));
      var ref = (d.genre_refs || []).filter(function (r) { return r.name === name; })[0];
      part.appendChild(ref ? genreLink(name, ref.genre) : document.createTextNode(name));
    });
    return part;
  }

  function genreLink(name, id) {
    return exploreLink('ttl__genre', name, 'genre=' + encodeURIComponent(id), 'genre-' + id, function (explore) {
      explore.openGenre(id, null, null);
    });
  }

  function directorLink(d) {
    return exploreLink('ttl__director', d.director, 'person=' + encodeURIComponent(d.director_id), 'director', function (explore) {
      explore.openPerson({ person_id: d.director_id, name: d.director, job: 'Director', profile_url: null }, null);
    });
  }

  /* A link to a page of Explore, which a plain press opens in place. */
  function exploreLink(cls, text, query, act, open) {
    var a = el('a', cls, text);
    a.setAttribute('href', '/?' + query);
    a.setAttribute('data-ttl-act', act);
    a.addEventListener('click', function (e) {
      if (e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || !window.MMWatch.explore) return;
      e.preventDefault();
      a.focus({ preventScroll: true }); // Safari leaves a pressed link without it
      open(window.MMWatch.explore);
    });
    return a;
  }

  /* ── The hero's picture ── */

  /* *standing*: a card's picture standing in stays. */
  function clearPictures(standing) {
    pictures = '';
    trying = false;
    onSettled = null;
    [art, fill, poster].forEach(function (img) {
      // One standing in that loads late settles nothing: the title's own pictures are waited for.
      img.onload = img.onerror = null;
      if (standing && !img.hidden) return;
      hide(img, true);
      img.removeAttribute('src');
      img.removeAttribute('data-broken');
      img.classList.remove('is-loaded');
    });
  }

  function ownPicture(ref) {
    var key = /^(?:movie|show)-([0-9]+)$/.exec(ref || '');
    // The width the banner's srcset picks, so the picture it already holds is the one reused.
    return key && '/api/poster/' + key[1] + '?kind=art&w=' + (window.innerWidth * (window.devicePixelRatio || 1) > 1280 ? 1920 : 1280);
  }

  /* Wide pictures to try in turn. For a title in the library the first is the
     banner's own, so opening the banner's title does not change its picture. */
  function widePictures(d) {
    if (cur.noWide) return [];
    return [d.in_library && ownPicture(d.library_ref), safePath(d.backdrop_url)].filter(Boolean);
  }

  function pictureSettled() {
    trying = false;
    var fn = onSettled;
    onSettled = null;
    if (fn) fn();
  }

  /* Run *fn* once the hero's picture has loaded or is known to be missing, or
     when that takes too long: the hero then keeps its full height. */
  function afterPictures(fn) {
    if (!trying) { fn(); return; }
    var timer = setTimeout(function () {
      if (onSettled !== go) return;
      onSettled = null;
      root.classList.add('is-late');
      fn();
    }, PICTURE_WAIT_MS);
    function go() {
      clearTimeout(timer);
      fn();
    }
    onSettled = go;
  }

  /* The picture of the card *card*, loaded already, in the hero of the title growing out of it, till the title's
     own pictures come. */
  function standIn(card) {
    var img = card.querySelector('.watch-card__poster img, .watch-lead__pic img');
    var src = img && img.complete && img.naturalWidth && !img.hasAttribute('data-broken') && (img.currentSrc || img.getAttribute('src'));
    if (!src) return;
    if (!img.closest('.watch-lead__pic')) return showPoster(src);
    // That picture is a wide one: it stands where the title's wide one comes, not as a poster.
    hide(heroSkel, true);
    hide(art, false);
    art.setAttribute('src', src);
    art.classList.add('is-loaded');
  }

  /* The first picture that loads and is wide, else the poster as a poster. A card's picture standing in
     stays till one is on show. */
  function showPictures(d) {
    var wide = widePictures(d);
    var last = safePath(d.poster_url);
    var wanted = wide.concat(last || '').join(' ');
    var standing = !pictures && !(poster.hidden && art.hidden);
    if (wanted === pictures) {
      // None at all: nothing will come to take the skeleton's place.
      if (!wanted) {
        if (standing) clearPictures();
        hide(heroSkel, true);
      }
      return;
    }
    // The one on show is still the first of them.
    if (!trying && !art.hidden && art.getAttribute('src') === wide[0]) {
      pictures = wanted;
      return;
    }
    clearPictures(standing);
    pictures = wanted;
    trying = true;
    hide(heroSkel, standing);
    tryNext();

    function tryNext() {
      var src = wide.shift();
      if (!src) { showPoster(last); return; }
      art.removeAttribute('data-broken');
      art.onload = function () {
        // Loaded but marked: no wide picture (broken-poster.js).
        if (art.hasAttribute('data-broken')) { tryNext(); return; }
        [heroSkel, fill, poster].forEach(function (n) { hide(n, true); });
        art.classList.add('is-loaded');
        pictureSettled();
      };
      art.onerror = tryNext;
      hide(art, false);
      art.setAttribute('src', src);
    }
  }

  /* Sharp and whole at its own shape, over a blurred copy that fills the hero. */
  function showPoster(src) {
    hide(art, true);
    hide(heroSkel, true);
    if (!src) {
      hide(fill, true);
      hide(poster, true);
      pictureSettled();
      return;
    }
    var left = 2;
    function done() { if (!--left) pictureSettled(); }
    [fill, poster].forEach(function (img) {
      img.onload = function () { img.onload = null; img.classList.add('is-loaded'); done(); };
      img.onerror = function () { hide(img, true); done(); };
      hide(img, false);
      img.setAttribute('src', src);
      if (img.complete && img.naturalWidth && img.onload) img.onload(); // its card's: it has been here
    });
  }

  function renderHead(d, fresh, old) {
    kindEl.textContent = kindLabel(d);
    var name = d.title || cur.title;
    titleEl.textContent = name;
    titleEl.classList.toggle('ttl__title--long', name.length > 40);
    // With no picture, the hero stands in as the title's cards do.
    hero.setAttribute('data-tint', core.tint(name));
    if (core.isTv(d)) hero.setAttribute('data-tv', '');
    else hero.removeAttribute('data-tv');
    taglineEl.textContent = d.tagline || '';
    metaEl.textContent = '';
    metaParts(d).forEach(function (p) { metaEl.appendChild(el('span', '', p)); });
    if (d.genres && d.genres.length) metaEl.appendChild(genresPart(d));
    if (d.certificate) {
      var cert = el('span', 'ttl__cert', d.certificate);
      cert.setAttribute('aria-label', 'Rated ' + d.certificate);
      metaEl.appendChild(cert);
    }
    showPictures(d);
    if (fresh && !old) [kindEl, metaEl, taglineEl].forEach(core.fadeIn);
  }

  /* Re-render the content, keeping focus on the same control when it is
     drawn again (or on the first action when it is gone). *old*: what a draft of it showed. */
  function renderContent(fresh, old) {
    var d = cur.data;
    var key = focusKey();
    var had = focused();
    root.removeAttribute('aria-busy');
    renderHead(d, fresh, old);
    // Drawn again where it stands: what is still true stays in view. Its seasons stay as they are, open ones and all.
    var again = !fresh && !old && drawnFor === cur;
    var view = again && body.firstElementChild ? viewNow() : null;
    var seasons = drawnFor === cur && cur.seasons && cur.seasons.parentNode === body ? cur.seasons : null;
    var castWas = view ? body.querySelector('.ttl__castsec') : null;
    // Kept for the page drawn again: it glides on from where it is seen, not by a slide begun before.
    if (castWas && castWas.getAnimations) castWas.getAnimations().forEach(function (a) { a.cancel(); });
    emptyBody(seasons);
    var lead = el('div', 'ttl__lead');
    var main = el('div', 'ttl__main');
    lead.appendChild(main);
    var actions = el('div', 'ttl__actions');
    actions.setAttribute('data-ttl-part', 'actions');
    cur.go = cur.go || goFor(cur);
    main.appendChild(actions);
    main.appendChild(cur.go.under);
    fillActions(actions);
    mountThumbs(main);
    var ratings = ratingsRow(d);
    if (ratings) main.appendChild(ratings);
    askRatings(cur);
    if (cur.pickRef || cur.pick) main.appendChild(pickBox(cur.pick));
    var words = cur.said || d.overview;
    if (words) main.appendChild(el('p', 'ttl__overview', words));
    if (d.draft && d.kind === 'movie') main.appendChild(el('p', 'ttl__credit')).appendChild(skel('skel--line', '200px'));
    if (d.director && d.kind === 'movie') {
      var credit = el('p', 'ttl__credit');
      credit.appendChild(el('span', 'ttl__credit-label', 'Director'));
      credit.appendChild(d.director_id ? directorLink(d) : document.createTextNode(d.director));
      main.appendChild(credit);
    }
    if (isAdmin) {
      cur.aside = cur.aside || el('aside');
      lead.appendChild(cur.aside);
    }
    if (seasons) seasons.before(lead);
    else body.appendChild(lead);
    if (d.draft) {
      // A preview names no seasons: they come with the title's own answer.
      if (seasons) seasons.remove();
      sectionsToCome();
      drawParts();
      return;
    }
    if (d.kind === 'show' && !seasons) cur.seasons = body.appendChild(el('div', 'ttl__seasons'));
    if (window.MMWatch.collection && drawn) {
      var films = d.kind === 'movie' && window.MMWatch.collection.skeleton(cur.ref, d.in_collection);
      var slot = body.appendChild(films || el('div'));
      slot.setAttribute('data-ttl-part', 'films');
      slot.hidden = !films;
    } else if (window.MMWatch.collection) window.MMWatch.collection.into(body, cur.ref, d.kind, d.in_collection);
    if (d.cast && d.cast.length) body.appendChild(castSection(d.cast, castWas));
    drawnFor = cur;
    drawParts();
    if (fresh) {
      (old ? [] : toArray(main.children)).concat(toArray(body.children).slice(1)).forEach(function (n) {
        n.classList.add('is-swapping-in');
      });
      if (old) goOn(old);
    }
    restoreFocus(key);
    refocus(had);
    if (view) settleView(view);
    letPageOn();
  }

  /* *fn* once the frame being drawn is on screen. */
  function afterPaint(fn) {
    requestAnimationFrame(function () { setTimeout(fn, 0); });
  }

  /* *fn*, work for the page under the title: at once, or, while a title loads, once it is drawn,
     as that is what is looked at and what would wait on it. */
  function underTitle(fn) {
    if (pageWork) pageWork.push(fn);
    else fn();
  }

  function letPageOn() {
    var fns = pageWork;
    pageWork = null;
    if (fns && fns.length) afterPaint(function () { fns.forEach(function (fn) { fn(); }); });
  }

  var castShown = null; // the cast section drawn last, and of whom

  /* The cast section of *list*, where *was* stood on a page drawn again in place: kept, pictures and all, while
     it shows the same people; one of others takes its place once their pictures have come. */
  function castSection(list, was) {
    var key = JSON.stringify(list);
    if (was) {
      // On the page already: it does not ease in again.
      was.classList.remove('is-swapping-in', 'fade-in');
      was.style.animationDelay = '';
    }
    if (was && castShown && castShown.node === was && castShown.key === key) return was;
    var sec = cast.section(list);
    castShown = { node: sec, key: key };
    if (!was) return sec;
    var timer = setTimeout(swap, PICTURE_WAIT_MS);
    function swap() {
      clearTimeout(timer);
      if (castShown.node === sec && body.contains(was)) was.replaceWith(sec);
    }
    Promise.all(toArray(sec.querySelectorAll('img')).map(function (img) {
      return new Promise(function (done) {
        var ahead = el('img');
        ahead.onload = ahead.onerror = done;
        ahead.setAttribute('src', img.getAttribute('src'));
      });
    })).then(swap);
    return was;
  }

  /* The parts of the title that stand in its body and in its lead's main, but for the buttons and the lines under them. */
  function glideParts() {
    var main = body.querySelector('.ttl__main');
    var own = main ? toArray(main.children).filter(function (n) {
      return ['actions', 'under'].indexOf(n.getAttribute('data-ttl-part')) < 0;
    }) : [];
    var aside = body.querySelector('.ttl__lead > aside');
    if (aside) own.push(aside);
    return own.concat(toArray(body.children).filter(function (n) { return !n.classList.contains('ttl__lead'); }));
  }

  function glideKeys(nodes) {
    var seen = {};
    return nodes.map(function (n) {
      var k = (n.className.split(' ')[0] || n.tagName) + '/' + (n.getAttribute('data-ttl-part') || '');
      seen[k] = (seen[k] || 0) + 1;
      return k + '#' + seen[k];
    });
  }

  /* The glides of nodes drawn again. A browser draws a glide's start as soon as it is asked for, before its first
     frame, so what a glide has still to go is in the node's box already. */
  var glides = new WeakMap();

  /* How far *n* stands off its place by a glide of its own; one that leaves and arrives is off till it has left. */
  function glidePart(n) {
    var g = glides.get(n);
    var over = !g || !g.anim.effect || g.anim.playState === 'finished' || g.anim.playState === 'idle';
    if (over) return { x: 0, y: 0 };
    var p = g.anim.effect.getComputedTiming().progress || 0;
    var off = g.leave ? (p < g.leave ? 1 : 0) : 1 - p;
    return { x: g.dx * off, y: g.dy * off };
  }

  /* Where *n* stands (*seen*: as it is seen, glide and all), as top, left and bottom. */
  function placeOf(n, seen) {
    var r = n.getBoundingClientRect();
    var off = seen ? piecesOff(n) : glidePart(n);
    return { top: r.top - off.y, left: r.left - off.x, bottom: r.bottom - off.y };
  }

  /* The seasons picker's pieces slide on their own as the line under the actions comes or goes (partsBelow), so
     it is seen where they are: off its box by as much as its head is. One leaving is held where its box is, and
     its pieces slide on in it. */
  function piecesOff(n) {
    var g = glides.get(n);
    if (g && g.leave && g.anim.playState !== 'finished') return { x: 0, y: 0 };
    var head = n.classList.contains('ttl__askseasons') && n.querySelector('.season-pick__head');
    var m = head && /^matrix\(([^)]+)\)$/.exec(getComputedStyle(head).transform || '');
    var v = m ? m[1].split(',').map(parseFloat) : null;
    return v ? { x: -v[4], y: -v[5] } : { x: 0, y: 0 };
  }

  /* *n* slides from where it was seen to where it stands, once; one moved further than half the screen leaves and
     arrives instead, and one leaving goes on leaving from where it is in that. */
  function glide(n, was) {
    if (!n.animate || core.reduceMotion()) return;
    var now = placeOf(n, false);
    var dx = was.left - now.left;
    var dy = was.top - now.top;
    var g = glides.get(n);
    if (g && g.leave && g.anim.playState !== 'finished' && g.anim.effect.setKeyframes) {
      // Still leaving: the same leave, on its own clock, from where it is seen now.
      g.anim.effect.setKeyframes(leaveFrames(dx, dy, g.leave));
      g.dx = dx;
      g.dy = dy;
      return;
    }
    if (g) g.anim.cancel();
    glides.delete(n);
    if (Math.abs(dy) > root.clientHeight / 2) {
      leaveAndArrive(n, dx, dy);
      return;
    }
    if (!dx && !dy) return;
    var anim = n.animate([{ transform: 'translate(' + dx + 'px, ' + dy + 'px)' }, { transform: 'none' }],
      { duration: core.tokenMs('--dur', 200), easing: core.token('--ease-out', 'ease-out') });
    glides.set(n, { anim: anim, dx: dx, dy: dy });
    moving.push(n);
  }

  function leaveMs() { return core.tokenMs('--dur-fast', 150); }

  /* *n* fades out where it was seen, *dx* and *dy* off, then in where it stands. */
  function leaveAndArrive(n, dx, dy) {
    var out = leaveMs();
    var all = out + core.tokenMs('--dur', 200);
    var anim = n.animate(leaveFrames(dx, dy, out / all), { duration: all, easing: 'linear' });
    glides.set(n, { anim: anim, dx: dx, dy: dy, leave: out / all });
    moving.push(n);
  }

  /* Out where it was, *dx* and *dy* off, till *gone* of the way, then in where it stands. */
  function leaveFrames(dx, dy, gone) {
    var there = 'translate(' + dx + 'px, ' + dy + 'px)';
    return [
      { transform: there, opacity: 1 },
      { transform: there, opacity: 0, offset: gone },
      { transform: 'none', opacity: 0, offset: gone },
      { transform: 'none', opacity: 1 }
    ];
  }

  var moving = []; // what glides or leaves now, which what comes where it passes waits for

  /* How long till nothing gliding or leaving is drawn over *n*: a glide passes all along its way, and one leaving
     stands where it was seen till it has left. */
  function clearIn(n) {
    var r = n.getBoundingClientRect();
    if (!r.width && !r.height) return 0;
    moving = moving.filter(function (m) {
      var g = glides.get(m);
      return !!g && g.anim.playState === 'running' && root.contains(m);
    });
    return moving.reduce(function (wait, m) {
      if (m.contains(n) || n.contains(m)) return wait;
      var g = glides.get(m);
      var seen = m.getBoundingClientRect();
      var to = g.leave ? seen : placeOf(m, false);
      var top = Math.min(seen.top, to.top);
      var bottom = Math.max(seen.bottom, to.bottom);
      var left = Math.min(seen.left, to.left);
      var right = Math.max(seen.right, to.left + seen.width);
      if (bottom <= r.top || top >= r.bottom || right <= r.left || left >= r.right) return wait;
      var timing = g.anim.effect.getTiming();
      var end = g.leave ? timing.duration * g.leave : timing.duration;
      return Math.max(wait, end - (g.anim.currentTime || 0));
    }, 0);
  }

  /* *n*, new, eases in once nothing gliding or leaving is drawn over it, and two frames on: a slide asked for starts
     only with the next frame drawn. */
  function comeClear(n) {
    var wait = clearIn(n);
    if (wait > 0) n.style.animationDelay = Math.round(wait + FRAME_MS) + 'ms';
  }

  /* Where each part stands now, and the one the view is on. */
  function viewNow() {
    var top = root.getBoundingClientRect().top;
    var nodes = glideParts();
    var keys = glideKeys(nodes);
    var rects = {};
    var anchor = null;
    nodes.forEach(function (n, i) {
      rects[keys[i]] = placeOf(n, true);
      if (!anchor && root.scrollTop > 0 && rects[keys[i]].bottom > top + 1) anchor = keys[i];
    });
    return { top: top, rects: rects, anchor: anchor };
  }

  /* Drawn again: the view stays on what it was on, what moved glides to its place once, what is new eases in. */
  function settleView(v) {
    var nodes = glideParts();
    var keys = glideKeys(nodes);
    var at = keys.indexOf(v.anchor);
    if (at >= 0) {
      var off = placeOf(nodes[at], false).top - v.rects[v.anchor].top;
      if (off) root.scrollTo({ top: root.scrollTop + off, behavior: 'instant' });
    }
    if (core.reduceMotion()) return;
    var top = root.getBoundingClientRect().top;
    var bottom = top + root.clientHeight;
    var coming = [];
    nodes.forEach(function (n, i) {
      var was = v.rects[keys[i]];
      var r = placeOf(n, false);
      var shown = r.bottom > top && r.top < bottom;
      if (!was) {
        if (shown) coming.push(n);
      } else if (shown || (was.bottom > top && was.top < bottom)) glide(n, was);
    });
    coming.forEach(core.fadeIn);
    // What is new comes once what moves through its place has passed, not over it.
    coming.forEach(comeClear);
  }

  var RATINGS = ['imdb', 'rt', 'tmdb', 'metascore'];

  function ratingPill(key, value) {
    var glyph = { imdb: '★', rt: '🍅', tmdb: '★' }[key];
    var text = key === 'imdb' ? 'IMDb ' + value : key === 'rt' ? 'RT ' + value
      : key === 'tmdb' ? 'TMDB ' + value.toFixed(1) : ' ' + String(value).replace(/\/100$/, '');
    var p = el('span', 'ttl-rating ttl-rating--' + (key === 'metascore' ? 'meta' : key));
    p.setAttribute('data-rating', key);
    if (glyph) {
      var g = el('span', 'ttl-rating__icon', glyph);
      g.setAttribute('aria-hidden', 'true');
      p.appendChild(g);
    }
    var words = p.appendChild(el('span', 'ttl-rating__words'));
    if (key === 'metascore') {
      words.appendChild(el('span', 'ttl-rating__full', 'Metascore'));
      var brief = words.appendChild(el('span', 'ttl-rating__brief'));
      brief.setAttribute('data-brief', 'Meta');
      brief.setAttribute('aria-hidden', 'true');
    }
    words.appendChild(document.createTextNode(text));
    return p;
  }

  /* Those *r* has. */
  function ratingKeys(r) {
    return RATINGS.filter(function (key) { return key === 'tmdb' ? typeof r.tmdb === 'number' && r.tmdb > 0 : !!r[key]; });
  }

  function pillsRow(keys, r) {
    var row = el('div', 'ttl__ratings');
    keys.forEach(function (key) { row.appendChild(ratingPill(key, r[key])); });
    return row;
  }

  function ratingsRow(d) {
    var r = d.ratings || {};
    if (d.ratings_pending && !cur.ratings) cur.ratings = { early: r, came: null, asked: null };
    var w = cur.ratings;
    if (!w) return ratingKeys(r).length ? pillsRow(ratingKeys(r), r) : null;
    // What was here first keeps its place.
    var early = ratingKeys(w.early);
    var all = Object.assign({}, w.early);
    [r, w.came || {}].forEach(function (more) {
      ratingKeys(more).forEach(function (key) { all[key] = more[key]; });
    });
    var keys = early.concat(ratingKeys(all).filter(function (key) { return early.indexOf(key) === -1; }));
    if (w.came && !keys.length) return null;
    var row = pillsRow(keys, all);
    row.setAttribute('data-ttl-part', 'ratings');
    // The line is held for what is to come; nothing says which the title has.
    if (!w.came) row.appendChild(el('div', 'ttl__ratings-wait'));
    return row;
  }

  /* Ratings that take their time are asked for once the title is on show. */
  function askRatings(c) {
    var w = c.ratings;
    if (!w || w.asked || w.came || drawn || c.data.draft) return;
    var asked = w.asked = new AbortController();
    function take(ratings) {
      if (w.asked !== asked || c !== cur || !isOpen) return;
      w.came = ratings;
      var was = part('ratings');
      if (was) drawRatings(was, ratingsRow(c.data));
    }
    get(apiUrl(c.ref) + '/ratings', asked).then(function (reply) { take((reply && reply.ratings) || {}); }, function () { take({}); });
  }

  /* Those that came in the place held for them. What follows is slid to where more lines, or none,
     put it, or stays where it is when they are out of sight above. */
  function drawRatings(was, row) {
    var below = followers(was);
    function swap() {
      if (!row) { was.remove(); return; }
      was.replaceWith(row);
      toArray(row.children).forEach(function (p) {
        if (!was.querySelector('[data-rating="' + p.getAttribute('data-rating') + '"]')) core.fadeIn(p);
      });
    }
    if (below.length && was.getBoundingClientRect().bottom < root.getBoundingClientRect().top) {
      holdStill(function () { return below[0]; }, swap);
      return;
    }
    var slide = core.flip(below);
    swap();
    slide();
  }

  /* What stands after *node* in the body, by its largest parts. */
  function followers(node) {
    var out = [];
    for (; node && node !== body; node = node.parentNode) {
      for (var n = node.nextElementSibling; n; n = n.nextElementSibling) out.push(n);
    }
    return out;
  }

  /* For when the title is come back to, they are asked for again. */
  function dropRatings() {
    var w = cur && cur.ratings;
    if (!w || !w.asked || w.came) return;
    w.asked.abort();
    w.asked = null;
  }

  /* ── Focus ── */

  function focusKey() {
    var a = document.activeElement;
    if (!a || !root.contains(a)) return null;
    var keyed = a.closest && a.closest('[data-ttl-act]');
    return keyed ? keyed.getAttribute('data-ttl-act') : null;
  }

  function byAct(key) { return key && root.querySelector('[data-ttl-act="' + key + '"]'); }

  /* *ring*: whether it is shown to have it; left to the browser when not given. */
  function restoreFocus(key, ring) {
    if (!key) return;
    var target = byAct(key) ||
      root.querySelector('[data-ttl-part="actions"] > *');
    if (target) target.focus(Object.assign({ preventScroll: true }, ring === undefined ? null : { focusVisible: ring }));
    else titleEl.focus({ preventScroll: true });
  }

  /* ── Actions ── */

  /* The row of a title: its one button first, which js/title/go.js keeps up to date. */
  function fillActions(actions) {
    var d = cur.data;
    actions.classList.remove('has-play-on');
    actions.appendChild(cur.go.button);
    actions.appendChild(cur.go.cancel);
    var trailer = trailerButton(d);
    if (trailer) actions.appendChild(trailer);
    var mark = titleMark(d);
    if (mark) actions.appendChild(mark);
    if (d.in_library && d.play && window.MM.playOn) {
      var tv = actions.appendChild(window.MM.playOn.button(d.play.href, 'btn btn--lg watch-btn--grey ttl__play-on'));
      tv.setAttribute('data-ttl-act', 'play-on');
      actions.classList.add('has-play-on');
    }
    var like = likeButton(d);
    if (like) actions.appendChild(like);
    actions.appendChild(cur.go.more);
  }

  /* Titles like it, where there is an AI to find them. */
  function likeButton(d) {
    var search = window.MMWatch.search || {};
    var byId = d.download && d.download.tmdb_id ? 'tmdb-' + (d.kind === 'movie' ? 'movie-' : 'tv-') + d.download.tmdb_id : '';
    var ref = [d.library_ref, d.ref, cur.ref, d.tmdb_ref, byId].filter(function (r) { return search.canLike && search.canLike(r); })[0];
    if (!ref) return null;
    var b = button('btn btn--lg ttl__like', 'Find more like this', 'i-sparkles');
    b.setAttribute('data-ttl-act', 'like');
    b.addEventListener('click', function () { search.like(ref, d.title || cur.title, d.poster_url); });
    b.addEventListener('pointerenter', function () { twinkle(b); });
    b.addEventListener('focus', function () { if (b.matches(':focus-visible')) twinkle(b); });
    // Once as a title opens, not each time its buttons are drawn again.
    if (likeTwinkled !== cur) {
      likeTwinkled = cur;
      b.classList.add('is-twinkle');
    }
    return b;
  }

  var likeTwinkled = null; // the title opened it last twinkled for

  function twinkle(b) {
    b.classList.remove('is-twinkle');
    void b.offsetWidth; // so that it starts again
    b.classList.add('is-twinkle');
  }

  // It may come to be known after the title has opened.
  document.addEventListener('mm:search-assist', function () { if (isOpen && cur && cur.data) renderContent(false); });

  /* ── Watched marks: watch/marks.js works them, then says so. ── */

  function markRef() { return cur.data.library_ref || cur.ref; }

  function titleMark(d) {
    var mark = core.markOf(d);
    if (!mark || d.plex_error === 'gone') return null; // Plex refuses a mark of what it no longer has
    return markAgain('mark', mark, d.watched, function () {
      return core.markButton(mark, d.watched, d.title || cur.title, d.kind === 'movie' ? 'Mark as watched' : 'Mark show as watched');
    });
  }

  /* While the page is drawn anew after a mark, a mark already on it is taken into it, not made
     again: the one just pressed goes on as it was, and the rest change as a pressed one does
     once the page stands (turnMarks). */
  function markAgain(act, mark, watched, make) {
    var b = cur.keptMarks && cur.keptMarks[act];
    if (b && b.getAttribute('data-mark-toggle') === mark) {
      delete cur.keptMarks[act];
      cur.turns.push([b, !!watched]);
    } else b = make();
    b.setAttribute('data-ttl-act', act);
    return b;
  }

  /* Down the page, one a moment after another. */
  var TURN_STEP_MS = 28;
  var TURN_STEPS = 12;

  function turnMarks(turns) {
    // A mark whose change is still on its way already shows what it will be.
    var due = turns.filter(function (t) { return (t[0].getAttribute('aria-pressed') === 'true') !== t[1] && t[0].getAttribute('aria-busy') !== 'true'; });
    if (!due.length) return;
    void root.offsetWidth; // each as it stood, for it to change from
    due.forEach(function (t, i) {
      t[0].style.setProperty('--delay', Math.min(i, TURN_STEPS) * TURN_STEP_MS + 'ms');
      t[0].setAttribute('aria-pressed', t[1] ? 'true' : 'false');
      if (t[1]) t[0].classList.add('is-popped');
    });
  }

  /* Once what the marks are drawing is drawn: drawn anew sooner, the one just pressed would jump
     to its end. */
  function marksDrawn() {
    return Promise.all(toArray(root.querySelectorAll('.mk')).reduce(function (all, b) {
      return all.concat(b.getAnimations ? b.getAnimations({ subtree: true }) : []);
    }, []).map(function (a) { return a.finished.catch(function () {}); }));
  }

  /* A mark changes what Play plays; the seasons read it for themselves. */
  function reloadMarks(c) {
    var asked = ++c.marksAsked;
    var asks = c.asks;
    Promise.all([get(apiUrl(c.ref)), marksDrawn()]).then(function (got) {
      if (c !== cur || !isOpen || asked !== c.marksAsked) return;
      if (asks !== c.asks) { reloadMarks(c); return; } // something was asked for meanwhile
      if (reader) got[0].now = reader.set(got[0].now);
      offerAgain(c, got[0]);
      c.data = got[0];
      var key = focusKey();
      c.keptMarks = {};
      c.turns = [];
      toArray(root.querySelectorAll('.mk[data-ttl-act]')).forEach(function (b) { c.keptMarks[b.getAttribute('data-ttl-act')] = b; });
      try {
        if (byAct(key)) holdStill(function () { return byAct(key); }, function () { renderContent(false); });
        else renderContent(false);
      } finally {
        c.keptMarks = null;
      }
      turnMarks(c.turns);
      if (core.markOf(c.data)) window.MMWatch.marks.paint(core.markOf(c.data), c.data.watched);
    }).catch(function () {});
  }

  document.addEventListener('mm:watch-marked', function (e) {
    if (isOpen && cur && cur.data && e.detail.refs.indexOf(markRef()) >= 0) reloadMarks(cur);
  });

  /* ── What js/title/ draws, and the presses it sends ── */

  var page = window.MM.title.page = {
    admin: isAdmin,
    ref: function () { return cur ? (cur.data && (cur.data.library_ref || cur.data.tmdb_ref)) || cur.ref : null; },
    data: function () { return cur && cur.data; },
    now: function () { return cur && cur.data && cur.data.now; },
    facts: function () { return cur ? cur.facts : undefined; },
    // Which opening of a title is on show; null while none is.
    visit: function () { return isOpen && cur ? cur.seq : null; },
    // What its button says of it on its way, {text, icon}, for its cards.
    says: function () { return cur && cur.says; },
    changed: function () { drawParts(); },
    // After a change to the title: it is read again, and so is how it stands.
    refresh: function () {
      reread();
      document.dispatchEvent(new CustomEvent('mediaman:poll:now', { detail: { by: 'title' } }));
    },
    ask: function (numbers) { return ask(cur, numbers); }
  };

  function reread() {
    var done = reader && reader.press();
    refresh();
    if (done) done();
  }

  function goFor(c) {
    var go = window.MM.title.go.make({
      admin: isAdmin,
      ref: page.ref,
      data: function () { return c.data; },
      now: function () { return c.data.now; },
      ask: function (numbers) { return ask(c, numbers); },
      refresh: page.refresh
    });
    go.under.setAttribute('data-ttl-part', 'under');
    return go;
  }

  /* What had the focus before some of the page was drawn anew has it still, or what was drawn in its
     place, or else the title's name: it is never dropped to the page. */
  function refocus(was) {
    if (!was || was === root || !root.hidden && root.contains(document.activeElement)) return;
    function shown(n) { return n && root.contains(n) && n.getClientRects().length ? n : null; }
    var to = shown(was) || byRow(was.getAttribute && was.getAttribute('data-k')) || titleEl;
    to.focus({ preventScroll: true });
  }

  /* The control with the data-k *k* that is on show, as both an admin's list and its one row can be drawn. */
  function byRow(k) {
    return k && toArray(root.querySelectorAll('[data-k="' + k + '"]')).filter(function (n) { return n.getClientRects().length; })[0];
  }

  function focused() { return root.contains(document.activeElement) ? document.activeElement : null; }

  /* What stands on `now` and on the admin's facts, drawn over in place. */
  function drawParts() {
    if (!cur || !cur.data || !cur.go || root.hidden) return;
    var had = focused();
    cur.go.draw();
    if (cur.seasons && cur.seasons.parentNode === body && !cur.data.draft) window.MM.title.seasons.draw(cur.seasons);
    drawAdmin(cur);
    window.MM.title.sheet.render();
    refocus(had);
    tell(cur);
  }

  function drawAdmin(c) {
    if (!isAdmin || !c.aside || !c.data) return;
    window.MM.title.manage.draw(c.aside);
    root.classList.toggle('ttl--admin', !c.aside.hidden);
  }

  /* The page's cards hear how a title not in the library stands, as it changes. */
  function tell(c) {
    var d = c.data;
    // With the downloader out, nothing of it is listed: no news, not that it is gone.
    if (d.draft || d.in_library || d.now.outage) return;
    var item = d.now.item;
    var state = !item ? null : item.state === 'downloading' || item.state === 'almost_ready' ? 'downloading'
      : item.state === 'needs_attention' || item.state === 'waiting_for_space' ? item.state : 'queued';
    var pct = state !== 'downloading' ? null : item.state === 'almost_ready' ? 100 : Math.floor(item.percent || 0);
    // Its cards say it as its button does, or shorter; how far a download is has a number of its own.
    var stand = window.MM.title.words.stand(d, d.now, isAdmin);
    var says = state && (state !== 'downloading' || pct === 100) ? { text: stand.badge || stand.text, icon: stand.icon } : null;
    // Its files are here and do not play: no card of it may say Ready, or offer to get it.
    if (d.now.plex && d.now.plex.badge) {
      state = 'in_library';
      pct = null;
      says = { text: d.now.plex.badge, icon: 'i-circle-exclamation' };
    }
    c.says = says;
    var told = [state, pct, says && says.text].join(':');
    var first = c.told === undefined;
    if (c.told === told) return;
    c.told = told;
    // Opened on a title nothing brings, its cards are told too, where the server has answered for it.
    if (state || !first || (d.download && d.download.answered === true)) fire(c.ref, state, pct, says);
  }

  function stopNow() {
    if (reader) reader.stop();
    reader = null;
  }

  function watchNow(c) {
    stopNow();
    if (!isOpen || !c.data || c.data.draft) return;
    reader = window.MM.title.now.watch(apiUrl(c.ref) + '/now', c.data.now, function (now) {
      var followed = now.tracked !== c.data.now.tracked;
      c.data.now = now;
      drawParts();
      if (isAdmin && followed) loadFacts(c);
    }, refresh);
  }

  /* The title's first answer came while the server had not answered for it: it is read a few
     more times, and then Get is offered, whose press says what fails. */
  function askLate(c, n) {
    clearTimeout(c.lateTimer);
    c.lateTimer = setTimeout(function () {
      var dl = c.data && c.data.download;
      if (c !== cur || !isOpen || !dl || dl.answered !== false) return;
      if (n >= ASK_LATE_ASKS) {
        c.lateGivenUp = true;
        dl.answered = true;
        drawParts();
        return;
      }
      refresh();
      askLate(c, n + 1);
    }, ASK_LATE_MS * Math.pow(2, n));
  }

  function offerAgain(c, data) {
    if (c.lateGivenUp && data.download) data.download.answered = true;
  }

  /* ── Asking ── */

  var MANY = 5; // more seasons at once than this are asked about first

  function seasonNumber(s) { return s.number; }

  /* Seasons come one after another: many at once take days, and an admin is told what they take. */
  function sureOfMany(c, numbers) {
    var d = c.data;
    if (d.kind === 'movie') return Promise.resolve(true);
    var picked = d.now.seasons.filter(function (s) {
      // One on its way already is only joined.
      return numbers ? numbers.indexOf(s.number) >= 0 && !s.part : s.number && s.askable && s.status !== 'not_out';
    });
    if (picked.length <= MANY) return Promise.resolve(true);
    var counted = {};
    (d.seasons || []).concat(d.more_seasons || []).forEach(function (s) { counted[s.number] = s.episode_count; });
    var eps = picked.reduce(function (n, s) { return n + (s.all || s.out || counted[s.number] || 0); }, 0);
    var size = !isAdmin ? Promise.resolve('')
      : get('/api/watch/admin/title/' + encodeURIComponent(page.ref()) + '/size?seasons=' + picked.map(seasonNumber).join(','))
        .then(window.MM.title.words.room, function () { return ''; });
    return size.then(function (room) {
      return window.UIFeedback.confirm({
        title: 'Get ' + picked.length + ' seasons?',
        body: (eps ? plural(eps, 'episode', 'episodes') + ' in ' + picked.length + ' seasons. ' : '') +
          'It can take days.' + (room ? ' ' + room : ''),
        confirmLabel: 'Get all ' + picked.length
      });
    });
  }

  /* The request itself was refused, or the server answered 4xx (a 429 aside): asking the same
     again would be refused again. */
  function refusedOutright(err) {
    if (err.data && err.data.retry === false) return true;
    return err.status >= 400 && err.status < 500 && err.status !== 429;
  }

  /* Ask for the film, or for the seasons *numbers* of the show (null for all of it). Answers as
     js/title/ takes a press: {ok}, {cancelled}, or a refusal {text, final}. */
  function ask(c, numbers) {
    var d = c.data;
    return sureOfMany(c, numbers).then(function (yes) {
      if (!yes) return { cancelled: true };
      var req = core.askRequest(d, numbers);
      var url = req && safePath(req.url);
      if (!url) return Promise.reject({ text: 'It can’t be asked for just now.' });
      var done = c === cur && reader ? reader.press() : null;
      var title = d.title || c.title;
      function sent() {
        c.asks++;
        if (done) done();
        // What an admin looks after of it begins with the asking.
        if (isAdmin && c === cur && isOpen) loadFacts(c);
      }
      c.asks++;
      return MM.api.post(url, req.body).then(function (r) {
        sent();
        // Somebody else's asking has it on its way already: said, as nothing on the page would be.
        if (r.joined) core.toast(core.takenLine(r, title, d.download && d.download.mail), { variant: 'success' });
        // A lost file that is there again.
        if (r.back) core.toast(r.message, { variant: 'info' });
        else if (c !== cur || !isOpen) {
          fire(c.ref, 'queued', null);
          c.told = 'queued:null';
        }
        if ((r.seasons || []).some(function (s) { return s.result === 'failed' || s.result === 'unrecorded'; })) {
          throw { text: r.message || 'Couldn’t add all of those.' };
        }
        return { ok: true };
      }, function (err) {
        sent();
        var said = err.data || {};
        // Sent twice: how it stands says the rest.
        if (said.duplicate) return { ok: true };
        // The disk of a lost file was away or not to be read, or the title at work: that may pass.
        if (said.unchanged) throw { text: said.message, final: said.retry === false };
        // A viewer is not told which service failed.
        var why = err.status === 0 ? 'No answer came.' : core.viewerRefusal(err) || MM.api.messageOf(err, 'Something went wrong.');
        throw { text: said.setup || 'Couldn’t add ' + title + '. ' + why, final: !!said.setup || refusedOutright(err) };
      });
    });
  }

  /* ── Trailer ── */

  function trailerKey(d) {
    return d && d.trailer_key && YOUTUBE_KEY_RE.test(d.trailer_key) ? d.trailer_key : null;
  }

  function trailerOn() { return root.classList.contains('is-trailer'); }

  /* Both its labels are laid out, so it keeps its width; the one in force shows. */
  function trailerButton(d) {
    if (!trailerKey(d)) return null;
    var b = button('btn btn--lg watch-btn--grey ttl__trailer');
    b.setAttribute('data-ttl-act', 'trailer');
    [['ttl__trailer-off', 'Trailer', 'i-film'], ['ttl__trailer-on', 'Stop trailer', 'i-stop']].forEach(function (f) {
      var face = el('span', f[0]);
      face.appendChild(icon(f[2]));
      face.appendChild(document.createTextNode(f[1]));
      b.appendChild(face);
    });
    b.addEventListener('click', function () {
      MM.dom.placed(b); // it does the other thing from here on
      if (trailerOn()) {
        leaveTrailer();
        return;
      }
      address.push('trailer', address.url({}));
      keepPick();
      openTrailer();
    });
    return b;
  }

  /* Make a *change* that alters the hero's height, and ease between the heights
     measured before and after: the text can hold it taller than its CSS asks. */
  function easeHero(change) {
    var from = hero.offsetHeight;
    if (heroEase) heroEase.cancel();
    change();
    var to = hero.offsetHeight;
    if (from === to || !hero.animate || core.reduceMotion()) return;
    heroEase = hero.animate([{ minHeight: from + 'px' }, { minHeight: to + 'px' }], {
      duration: core.tokenMs('--dur-slow', 250),
      easing: core.token('--ease-out', 'ease-out')
    });
  }

  function tellFrame(frame, message) {
    if (frame.contentWindow) frame.contentWindow.postMessage(JSON.stringify(message), TRAILER_ORIGIN);
  }

  /* Over the frame, so its own error page never shows, until the player first speaks or the trailer ends. */
  function trailerWait() {
    var w = el('div', 'ttl__wait');
    w.setAttribute('role', 'status');
    var spin = el('span', 'btn-spinner');
    spin.setAttribute('aria-hidden', 'true');
    w.appendChild(spin);
    var said = el('span', 'sr-only');
    said.textContent = 'Loading trailer';
    w.appendChild(said);
    return w;
  }

  function dropTrailerWait() {
    var w = player.querySelector('.ttl__wait');
    if (w) w.remove();
  }

  /* The player takes the hero's box, so nothing below it moves; a hero too small
     for it grows. */
  function openTrailer() {
    var key = cur && trailerKey(cur.data);
    if (!key || trailerOn()) return;
    dropPicture();
    player.textContent = '';
    var frame = el('iframe', 'ttl__frame');
    frame.setAttribute('src', TRAILER_ORIGIN + '/embed/' + key + '?autoplay=1&rel=0&playsinline=1&enablejsapi=1&origin=' +
      encodeURIComponent(window.location.origin));
    frame.setAttribute('title', 'Trailer: ' + (cur.data.title || cur.title));
    frame.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-presentation allow-popups allow-popups-to-escape-sandbox');
    frame.setAttribute('allow', 'autoplay; encrypted-media; fullscreen');
    frame.setAttribute('referrerpolicy', 'strict-origin');
    frame.setAttribute('allowfullscreen', '');
    // YouTube's player reports its state only to a page that has asked, and may not be ready to hear it at once.
    function listen() {
      if (!trailerStuck || !player.contains(frame)) return;
      tellFrame(frame, { event: 'listening' });
      setTimeout(listen, LISTEN_MS);
    }
    frame.addEventListener('load', function () {
      if (!trailerStuck || !player.contains(frame)) return;
      clearTimeout(trailerStuck);
      trailerStuck = setTimeout(failTrailer, TRAILER_STUCK_MS);
      listen();
    });
    trailerStuck = setTimeout(failTrailer, TRAILER_LOAD_MS);
    player.appendChild(frame);
    player.appendChild(trailerWait());
    player.setAttribute('aria-hidden', 'false');
    easeHero(function () { root.classList.add('is-trailer'); });
    nameClose();
    closeBtn.focus({ preventScroll: true });
    root.scrollTo({ top: 0, behavior: core.reduceMotion() ? 'auto' : 'smooth' });
  }

  /* Close the trailer and nothing else. *refocus*: move focus from what goes
     with it to the Trailer button, and let the video fade into the artwork. */
  function closeTrailer(refocus) {
    clearTimeout(trailerStuck);
    trailerStuck = null;
    dropTrailerWait();
    if (!trailerOn()) return;
    var active = document.activeElement;
    var lost = !root.contains(active) || player.contains(active) || active === closeBtn || active === titleEl; // out of sight under a trailer
    easeHero(function () { root.classList.remove('is-trailer'); });
    player.setAttribute('aria-hidden', 'true');
    nameClose();
    MM.dom.placed(root);
    var frame = player.querySelector('iframe');
    if (frame) {
      tellFrame(frame, { event: 'command', func: 'pauseVideo', args: [] });
      if (refocus && !core.reduceMotion()) setTimeout(function () { frame.remove(); }, core.tokenMs('--dur', 200));
      else frame.remove();
    }
    var b = root.querySelector('[data-ttl-act="trailer"]');
    if (refocus && lost && b) b.focus({ preventScroll: true });
  }

  /* Close takes the trailer first. */
  function nameClose() {
    closeBtn.setAttribute('aria-label', trailerOn() ? 'Close trailer' : 'Close');
    if (trailerOn()) closeBtn.setAttribute('title', 'Close trailer');
    else closeBtn.removeAttribute('title');
  }

  /* Leave the trailer at the person's request, or at its end. */
  function leaveTrailer() {
    if (trailerOn()) address.back('trailer');
  }

  function failTrailer() {
    if (!trailerOn()) return;
    leaveTrailer();
    core.toast('Trailer unavailable.');
  }

  window.addEventListener('message', function (e) {
    var frame = player.querySelector('iframe');
    if (!frame || e.source !== frame.contentWindow || e.origin !== TRAILER_ORIGIN) return;
    clearTimeout(trailerStuck);
    trailerStuck = null;
    dropTrailerWait();
    var m;
    try { m = JSON.parse(e.data); } catch (err) { return; }
    if (!m) return;
    if (m.event === 'onError') {
      failTrailer();
      return;
    }
    var state = m.event === 'onStateChange' ? m.info
      : m.event === 'infoDelivery' && m.info ? m.info.playerState : null;
    if (state === 0) leaveTrailer();
  });

  /* ── Holding the view still ── */

  /* Make a *change* without moving what *find* finds before and after it: the overlay
     scrolls as far as that moved, and where it cannot, room is left at the page's end, or
     above the seasons. */
  function holdStill(find, change) {
    var from = flowTop(find());
    change();
    body.style.marginBottom = '';
    leaveRoom(0);
    var node = find();
    var moved = node ? flowTop(node) - from : 0;
    if (!moved) return;
    if (moved > 0) body.style.marginBottom = moved + 'px';
    var was = root.scrollTop;
    root.scrollTop += moved;
    leaveRoom(root.scrollTop - was - moved);
  }

  /* Where *node* stands but for what lifts it on a hover: a row drawn anew under the pointer is
     lifted again only once the browser finds the pointer over it. */
  function flowTop(node) {
    var top = node.getBoundingClientRect().top;
    for (var n = node; n && n.nodeType === 1 && n !== root; n = n.parentNode) {
      var m = /^matrix(3d)?\((.*)\)$/.exec(getComputedStyle(n).transform || '');
      if (m) top -= parseFloat(m[2].split(',')[m[1] ? 13 : 5]);
    }
    return top;
  }

  function leaveRoom(px) {
    cur.room = px >= 1 ? px : 0; // a scroll stops at a whole pixel
    if (cur.seasons) cur.seasons.style.marginTop = cur.room ? cur.room + 'px' : '';
  }

  /* A film deleted with its page shut, or a show's last season, takes its cards with it; the
     open title is read again by its admin's card. */
  document.addEventListener('mm:watch-admin', function (e) {
    var d = e.detail || {};
    if (d.phase !== 'done' || d.action !== 'delete') return;
    var ref = d.showRk ? 'show-' + d.showRk : 'movie-' + d.id;
    if (isOpen && cur && cur.ref === ref) return;
    if (!d.showRk) leftLibrary(ref);
    else get(apiUrl(ref)).catch(function (err) { if (err && err.status === 404) leftLibrary(ref); });
  });

  /* ── A Keep made elsewhere (keep.js announces what it saved, such as an Undo pressed in a
     toast from before the title was opened): the overlay loads the title again. ── */

  var keptAsked = false;

  /* Once for a Keep, however many ways it is heard of. */
  function keptChanged() {
    if (!isOpen || !cur || keptAsked) return;
    keptAsked = true;
    Promise.resolve().then(function () {
      keptAsked = false;
      refresh(true);
    });
  }

  document.addEventListener('mm:watch-kept', keptChanged);

  /* ── Keys and focus ── */

  /* Elsewhere focus may go while the overlay is open: menus, dialogs and
     toasts opened over it, and the bar of what plays on a TV. */
  function allowedOutside(node) {
    return !!(node && node.closest &&
      node.closest('[role="menu"], [role="dialog"], [role="alertdialog"], .modal-backdrop, .ui-toast, .ui-toast-host, #tv-mini'));
  }

  document.addEventListener('keydown', function (e) {
    if (!isOpen) return;
    var target = e.target;
    var inside = root.contains(target) || target === document.body || target === document.documentElement || !target ||
      !!target.closest('#tv-mini');
    if (e.key === 'Escape') {
      if (e.defaultPrevented || !inside) return;
      e.preventDefault();
      if (cast.dismiss()) return;
      else if (trailerOn()) leaveTrailer();
      else requestClose();
      return;
    }
  });

  document.addEventListener('focusin', function (e) {
    if (!isOpen || root.contains(e.target) || allowedOutside(e.target)) return;
    titleEl.focus({ preventScroll: true });
  });

  /* Where Close stays on screen, what scrolls under it is out of sight and of reach. */
  function markPast() {
    if (!isOpen) return;
    root.classList.toggle('is-past', root.scrollTop > 0 &&
      head.getBoundingClientRect().top <= bar.getBoundingClientRect().bottom);
  }
  root.addEventListener('scroll', markPast, { passive: true });
  window.addEventListener('resize', markPast);

  /* ── Clicks ── */

  root.addEventListener('click', function (e) {
    var t = e.target;
    var toggle = t.closest && t.closest('[data-mark-toggle]');
    if (toggle) toggle.focus({ preventScroll: true }); // Safari leaves a pressed button without it
    if (t.closest && t.closest('[data-ttl-close]')) {
      e.preventDefault();
      if (trailerOn()) leaveTrailer();
      else requestClose();
    }
  });

  /* A toast goes with the press of its button, and would take the focus too. */
  document.addEventListener('click', function (e) {
    if (!isOpen || !e.target.closest || !e.target.closest('.ui-toast__action')) return;
    var active = document.activeElement;
    // The action has moved it already; from behind the overlay it only came back to the title.
    if (active !== titleEl && root.contains(active)) return;
    var to = root.querySelector('[data-ttl-part="actions"] > *') || titleEl;
    to.focus({ preventScroll: true });
  });

  function cardTitle(node) {
    var named = node.getAttribute('data-title') || node.getAttribute('aria-label') || '';
    if (named) return named;
    var caption = node.querySelector('.watch-card__title, .watch-card__name');
    return caption ? caption.textContent.trim() : '';
  }

  /* The card of the page that a press on *t* opens the title of, or null. */
  function cardPressed(t) {
    var card = t && t.closest && t.closest('[data-title-ref]');
    if (!card || root.contains(card) || !REF_RE.test(card.getAttribute('data-title-ref'))) return null;
    // A control inside the card (Keep) does its own thing.
    var control = t.closest('button, input, select, textarea, [data-watch-keep]');
    return control && control !== card && card.contains(control) ? null : card;
  }

  function openCard(card) {
    var season = /(?:[?&]season=|^\/show\/[^/?#]+\/season-)([0-9]{1,4})(?:[&?#]|$)/.exec(card.getAttribute('href') || '');
    open(card.getAttribute('data-title-ref'), { origin: card, title: cardTitle(card), kind: card.getAttribute('data-kind'), pick: card.getAttribute('data-pick-ref'),
      why: card.getAttribute('data-ai-why'), season: season ? Number(season[1]) : undefined, atEpisodes: card.getAttribute('data-title-at') === 'episodes', push: true });
  }

  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var card = cardPressed(e.target);
    // A card that plays is followed as a link, except by a finger.
    if (!card || (card.hasAttribute('data-play') && !window.MMWatch.lead.touched(e))) return;
    e.preventDefault();
    openCard(card);
  });

  /* While the sheet grows or shrinks, a press on it or beside it does nothing and reaches nothing under it, but
     for one on a card in sight, under the glass while that is still clear: that card's title grows in its place. */
  root.addEventListener('click', function (e) {
    if (!morph) return;
    e.preventDefault();
    e.stopPropagation();
    if (sheet.contains(e.target) || !document.elementsFromPoint) return;
    var under = document.elementsFromPoint(e.clientX, e.clientY).filter(function (n) { return !root.contains(n); })[0];
    var card = cardPressed(under);
    if (!card) return;
    // A new tab or window was asked for, which card.click() would lose.
    if ((e.metaKey || e.ctrlKey || e.shiftKey) && card.hasAttribute('href')) window.open(card.getAttribute('href'), '_blank', 'noopener');
    // As at rest: a card that plays is followed as a link, except by a finger.
    else if (card.hasAttribute('data-play') && !window.MMWatch.lead.touched(e)) card.click();
    else openCard(card);
  }, true);

  /* ── Pulled down ── */

  /* Phones: the sheet at its top is pulled down by its handle or its content, and closes as Close
     does. One pulled shut goes on down from where it was let go. */
  core.sheetPull({
    panel: sheet,
    veil: dim,
    handles: [root.querySelector('.ttl__grab')],
    area: root,
    // Not over a trailer, which Close leaves first.
    on: function () { return isOpen && !morph && !wide() && !trailerOn() && !root.classList.contains('is-leaving') && !(root.scrollTop > 0); },
    top: function (node) { return sheet.contains(node) ? root : null; },
    close: requestClose,
    hold: true
  });

  function unpull() {
    sheet.style.transform = '';
    sheet.style.removeProperty('--pull-ms');
    sheet.style.removeProperty('--pull-ease');
    if (dim) dim.style.opacity = '';
  }

  /* ── The address ── */

  /* A title the address opens: as it was left when Back leads to it. */
  function openAt(ref, how) {
    if (how === 'pop' && kept[ref]) comeBack(kept[ref]);
    else open(ref, { pick: window.history.state && window.history.state.mmPick, season: hashSeason() });
  }

  address.layer({
    name: 'title',
    depth: 50,
    params: [],
    hash: true,
    read: hashRef,
    heading: function () { return cur && cur.title; },
    // Back with a question open over the title takes the question away, and only that.
    leave: function () {
      return window.UIFeedback && window.UIFeedback.dismissConfirm && window.UIFeedback.dismissConfirm() ? Promise.resolve(false) : null;
    },
    open: function (ref, how) {
      // The title's own entry, left as it was when its trailer's took the library ref.
      if (isOpen && ref === cur.openedAs && ref !== cur.ref) readdress(cur.ref);
      else if (!isOpen || cur.ref !== ref) openAt(ref, how);
    },
    close: function (how) {
      close(how === 'push');
      if (!cur || !cur.gone || how !== 'pop') return false;
      // The page has been put right for what left it. Safari moves it as it steps back.
      var y = window.scrollY;
      Promise.resolve().then(function () {
        window.scrollTo({ top: y, behavior: 'instant' });
        address.hold(root);
      });
      return true;
    }
  });

  /* In no address: a title opened by a link, or again, starts without it. */
  address.layer({
    name: 'trailer',
    depth: 60,
    params: [],
    read: function (here) { return here.entry === 'trailer' && hashRef() ? 'on' : null; },
    open: function (value, how) {
      // A title come back to from another starts without it, as one opened does.
      if (how === 'start' || !cur || !cur.data || cameBack === cur) address.back('trailer');
      else openTrailer();
    },
    close: function (how) { closeTrailer(how === 'pop' && !!hashRef()); }
  });

  var old = /^#recommendation-([0-9]{1,10})$/.exec(window.location.hash || '');
  if (old) address.replace(null, address.url({}, 'title=rec-' + old[1]));

  window.MMWatch.detail = {
    open: function (ref, opts) {
      opts = opts || {};
      open(ref, { origin: opts.origin, title: opts.title, kind: opts.kind, pick: opts.pick, why: opts.why,
        season: opts.season, atEpisodes: opts.atEpisodes, grow: opts.grow, trailer: opts.trailer, push: true });
    },
    close: requestClose,
    ahead: askAhead,
    draw: draw,
    openDrawn: openDrawn,
    undraw: undraw,
    // Whether the address leads back to a title left earlier, which comes back as it was.
    waiting: function () { var ref = hashRef(); return !!ref && !!kept[ref]; },
    underTitle: underTitle
  };
})();
