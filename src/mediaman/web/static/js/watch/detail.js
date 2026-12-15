/* Watch page: the title detail overlay at #title=<ref>, on window.MMWatch.detail.
 * Opens from any [data-title-ref] and from the address; Back closes it, and
 * finds a title left for another page as it was left.
 * Needs watch/core.js, watch/address.js and watch/cast.js; uses watch/explore.js
 * for the genres, ratings.js for the person's own rating, watch/keep.js for a
 * viewer's Keep and MMWatch.admin, when loaded, for the admin facts' Keep and Delete.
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
  var PICK_RE = /^(rec|pick)-[0-9]{1,10}$/;
  var TRAILER_ORIGIN = 'https://www.youtube-nocookie.com';
  var YOUTUBE_KEY_RE = /^[A-Za-z0-9_-]{11}$/;
  var POLL_MS = 5000;
  var DETAIL_RETRY_MS = [3000, 8000, 20000]; // when a title that came without TMDB's details is read again
  /* A download that has not moved for this long is polled at POLL_SLOW_MS. */
  var POLL_BACKOFF_AFTER_MS = 120000;
  var POLL_SLOW_MS = 30000;
  /* How often an open title asks again whether a download the Arr no longer
     queues was removed or has not reached the Arr yet. */
  var RECHECK_MS = 60000;
  /* How long after this page's own Download a reply that knows nothing of it
     is the Arr catching up rather than the download being gone. */
  var DOWNLOAD_GRACE_MS = 30000;
  var PENDING_MS = 2000;  // between readings of a title whose seasons' states are still to come
  var PENDING_ASKS = 5;
  var ARR_LATE_ASKS = 3;
  var ARR_LATE_MS = 2000; // till a title the Arr had not answered for is asked again, and then twice as long, ARR_LATE_ASKS times
  var PLAY_MS = 1300;     // Ready stands this long before the button becomes Play, as on a card
  var LATER_MS = 5000;    // till what another request is said to ask for is looked for again
  var CHECK_MS = 600;     // how long a check that was asked for shows at least
  var COPIED_MS = 2000;
  var KEPT_MOST = 50; // titles left that Back brings back as they were left
  /* How long a title waits for its picture, which settles the hero's height, for why it is a pick and for whether it can be rated. */
  var PICTURE_WAIT_MS = 400;
  var FRAME_MS = 34;      // two frames at 60 a second
  var SEASON_WAIT_MS = 1500;
  /* What a title asked for before it was opened said is still true. */
  var AHEAD_FRESH_MS = 60000;
  /* How many are asked for a minute: each can cost Plex several calls. */
  var AHEAD_MOST = 10;
  /* How long the server's refusal of what is asked ahead holds. */
  var AHEAD_REFUSED_MS = 60000;
  /* How long after a close the next press of a double click can still come. */
  var DOUBLE_CLICK_MS = 600;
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
  var closedAt = 0;
  var leaving = null;  // the close still animating, finished early by a new open
  var pictures = '';   // the addresses the hero shows or is trying
  var trying = false;  // the hero's picture is not known yet
  var onSettled = null;
  var trailerLeftAt = 0;
  var drawnFor = null; // the title whose content stands in the body
  var pageWork = null; // work for the page under a title still loading, done once the title is on screen
  var cameBack = null; // the title Back or Forward has just brought back, while the address settles
  var trailerStuck = null;
  var heroEase = null; // the hero's height, easing as the trailer comes or goes
  var ghost = null;    // a copy of the title just left, under the one taking its place as that fades in
  var fadeIn = null;   // the sheet's own fade in over that copy
  var morph = null;    // the sheet growing out of its card or shrinking into it: its animations
  var seq = 0;
  var pollTimer = null;
  var seasonTimer = null;
  /* What this page knows of a title's download, by ref: it outlives the
     overlay, so a title reopened mid-download still shows its state. */
  var known = {};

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

  function day(iso) {
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
  }

  function hide(node, on) { node.hidden = !!on; }

  function apiUrl(ref) { return '/api/watch/title/' + encodeURIComponent(ref); }

  /* Cards of the title under another ref (a pick, a result) are found by what
     they print: its title, kind and year, whichever title is open by now. */
  function fire(ref, state, pct) {
    if (typeof CustomEvent !== 'function') return;
    var k = stateOf(ref);
    telling = true;
    try {
      document.dispatchEvent(new CustomEvent('mm:title-changed', {
        detail: {
          ref: ref, download_state: state, download_pct: pct === undefined ? null : pct,
          title: k.title, kind: k.kind, year: k.year
        }
      }));
    } finally {
      telling = false;
    }
  }

  function learn(ref, data) {
    var k = stateOf(ref);
    k.title = data.title;
    k.kind = data.kind;
    k.year = data.year;
    if (data.title) address.name(ref, data.title, data.year, data.kind);
  }

  /* Queued from elsewhere on the page: the title's panel follows it as its own. */
  document.addEventListener('mm:title-changed', function (e) {
    var k = stateOf(e.detail.ref);
    if (e.detail.download_state !== 'queued' || k.state || k.busy) return;
    k.state = 'queued';
    k.sentAt = Date.now();
    redrawActions(e.detail.ref);
    if (isOpen && cur && cur.ref === e.detail.ref) {
      schedulePoll(POLL_MS);
      if (cur.data && cur.data.kind !== 'movie') readSeasons(cur);
    }
  });

  function nowInLibrary(ref) {
    var k = stateOf(ref);
    k.state = 'in_library';
    k.pct = null;
    k.tracked = false;
    fire(ref, 'in_library', null);
  }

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

  /* The sheet grows out of the card that opened it (desktop only). */
  function growFrom(origin) {
    sheet.style.transformOrigin = '';
    if (!origin || !document.body.contains(origin) || !wide()) return;
    var from = (origin.querySelector && origin.querySelector('.watch-card__poster')) || origin;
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
    var from = origin.querySelector('.watch-card__poster');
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

  function lockPage(on) {
    var html = document.documentElement;
    if (on) {
      // The scrollbar goes with the page's scroll; its width is held so nothing shifts.
      var bar = window.innerWidth - html.clientWidth;
      if (bar > 0) html.style.paddingRight = bar + 'px';
      html.classList.add('has-ttl');
    } else {
      html.classList.remove('has-ttl');
      html.style.paddingRight = '';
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
    stopPolling();
    dropRatings();
    cur = titleOf(ref, opts, wasOpen && cur ? cur.origin : null);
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

  function titleOf(ref, opts, origin) {
    return {
      ref: ref,
      origin: opts.origin || origin,
      card: opts.origin || null, // its own, that it shrinks back into: not the one of the title it was opened from
      // Not out yet, so Radarr or Sonarr only waits for it: true, false, null while asked, undefined till then.
      soon: undefined,
      title: opts.title || '',
      kind: kindOf(ref, opts.kind),
      data: null,
      facts: null,
      factsError: null,  // 'failed', or 'unknown' for a title no scan has seen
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
      recId: /^rec-/.test(ref) ? ref.slice(4) : null,
      picks: null,         // the seasons ticked, for what *picksFor* says
      picksFor: null,
      ask: null,           // seasons asked for: { busy, text, bad, failed }
      asks: 0,
      pendingAsks: 0,
      detailTries: 0,
      season: null,
      chosen: false,        // the person picked the season, or their link named it
      pressed: false,       // something has been pressed since it came
      picked: null,         // the episodes of the season on show, when not the title's own
      pickedAbout: null,    // what is said of that season: { summary, year, words_pending }
      words: null,          // the season whose words are asked for: { number }
      opened: {},           // the texts opened by More, by what they are of
      seasonLoading: null,  // the season being loaded: { number }
      room: 0,              // what is left above the seasons, for them to stay where they were
      shareUrl: null,
      shareMsg: null,
      shareState: null,  // null, 'busy' or 'copied'
      shareTimer: null,  // till 'copied' goes back to null
      justAdded: false,
      addedNow: false,
      movedAt: 0,
      checkedAt: 0,
      openedAs: ref,     // a title scanned meanwhile goes on under its library ref
      marksAsked: 0,
      ratings: null,     // those that come after the title: { early, came, asked }; early came with it, asked is the request
      // On its way back from an eviction since it opened: Ready and the place kept are said then.
      cameBack: false,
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
      takeDownload(ref, downloadOf(d), !!full);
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
    cur.focus = focusKey();
    cur.ring = !!document.activeElement && document.activeElement.matches(':focus-visible');
    var list = drawnFor === cur && body.querySelector('.watch-episodes');
    cur.rows = list && list.place ? list.place() : null;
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
    afterClose = false;
    if (leaving) leaving(); // it turns round from where it is
    closeDialogs();
    if (wasOpen) {
      crossFade();
      keepPlace();
    }
    if (cur && cur.ctrl) cur.ctrl.abort();
    stopPolling();
    dropRatings();
    cur = c;
    c.ctrl = null;
    c.seasonLoading = null;
    c.langs = null; // what it has may have changed while it was left: read once more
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
    renderContent(false);
    root.scrollTop = c.at;
    aboutMiddle();
    void root.offsetWidth; // it comes back from where it went
    root.classList.remove('is-aside');
    cast.land(c.focus);
    if (c.focus) restoreFocus(c.focus, c.ring);
    else titleEl.focus({ preventScroll: true });
    refresh(true);
    if (pollable()) schedulePoll(0);
    if (c.data && c.data.download && c.data.download.answered === false && !c.arrQuiet) askLate(c);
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
    closedAt = Date.now();
    stopPolling();
    closeTrailer(false);
    closeAdminMenu(false);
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
            afterSeason(c, data, function () { if (c === cur && isOpen) arrive(c, data); });
          });
        });
      });
    }).catch(function (err) {
      if (err && err.name === 'AbortError') return;
      if (c !== cur || !isOpen) return;
      renderFailed(err);
    });
  }

  /* The episodes of the season the link named, where the show opens on another: on its
     own one if they cannot be had, or take long: they then come in their own time. */
  function afterSeason(c, data, then) {
    var s = (data.seasons || []).filter(function (one) { return one.number === c.opensOn && !one.selected; })[0];
    if (!s) { then(); return; }
    var late = false;
    function go() {
      clearTimeout(timer);
      if (!late) then();
      late = true;
    }
    var timer = setTimeout(go, SEASON_WAIT_MS);
    get(apiUrl(c.ref) + '/season/' + s.number, c.ctrl).then(function (got) {
      if (late) {
        comeLate(c, s, got);
        return;
      }
      takeSeason(c, s, got);
      go();
    }).catch(go);
  }

  /* The link's season, once the show stands open on its own: it takes over unless the person
     has begun something there (a menu or dialog only opens by a press). */
  function comeLate(c, s, got) {
    if (c !== cur || !isOpen || c.pressed || !body.querySelector('.ttl__seasonsec')) return;
    var active = document.activeElement;
    if (active && active.closest && active.closest('.ttl__season')) return;
    var now = numbered(c.data, s.number);
    if (!now) return;
    var sec = body.querySelector('.ttl__seasonsec');
    markSeason(sec, s.number);
    var line = sec.querySelector('.watch-seasons');
    if (line) showPill(line, 'auto');
    showSeason(c, now, got, root.scrollTop ? null : titleEl);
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
      var fresh = pickBox(c.pick, c.pickRef);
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

  /* The AI label, the reason and the titles behind it; *pick* null: not known yet. A
     person's own pick (*pickRef* "pick-…") says why they will like it. */
  function pickBox(pick, pickRef) {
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
    if (pick.reason || pick.because.length) head.appendChild(el('span', '', /^pick-/.test(pickRef || '') ? 'Why you’ll like it' : 'Why it’s here'));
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
      if (old) c.picks = null;
      c.data = data;
      c.title = data.title || c.title;
      if (c === cur) address.retitle();
      learn(c.ref, data);
      takeDownload(c.ref, downloadOf(data), true);
      settleHero();
      renderContent(true, old);
    }
    // Its cards may have been drawn before it was marked elsewhere; under the title, they wait for it to be drawn.
    if (core.markOf(data) && window.MMWatch.marks) {
      afterPaint(function () { if (c.data === data) window.MMWatch.marks.paint(core.markOf(data), !!data.watched); });
    }
    if (c.atEpisodes) toEpisodes();
    if (c.withTrailer && !data.draft) {
      c.withTrailer = '';
      if (c === cur && trailerKey(data) && !trailerOn()) {
        address.push('trailer', address.url({}));
        keepPick();
        openTrailer();
      }
    }
    if (data.download && data.download.answered === false && !c.askedLate) askLate(c);
    if (hasFacts(c)) loadFacts(c);
    if (pollable()) schedulePoll(0);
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
    if (cur.readLangs) {
      cur.readLangs();
      cur.readLangs = null;
    }
    var slot = body.querySelector('[data-ttl-part="films"]');
    if (slot) {
      var had = body.children.length;
      window.MMWatch.collection.into(body, cur.ref, cur.data.kind, cur.data.in_collection);
      if (body.children.length > had) slot.replaceWith(body.children[had]);
      else slot.remove();
    }
    if (body.querySelector('.ttl__season')) askWords(cur);
    scheduleSeasons();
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
    var sec = body.querySelector('.ttl__seasonsec');
    if (!sec || root.scrollTop || document.activeElement !== titleEl) return;
    var heading = sec.querySelector('.ttl__sec-title');
    heading.setAttribute('tabindex', '-1');
    heading.focus({ preventScroll: true });
    // Not by its box, which is off while the sheet grows.
    root.scrollTo({ top: sheet.offsetTop + sec.offsetTop - bar.offsetHeight - 8, behavior: core.reduceMotion() ? 'auto' : 'smooth' });
  }

  /* A title with no picture has a short head. */
  function settleHero() {
    root.classList.toggle('is-short', [heroSkel, art, fill, poster].every(function (n) { return n.hidden; }));
  }

  /* What a title reply says of its download, into what this page knows. A
     null state counts only when the Arr answered, and not just after this
     page's own Download, which the Arr may not list yet. *opened*: the title
     was just opened, so its cards are brought into line even with no change.
     Says whether the panel has changed. */
  function takeDownload(ref, dl, opened) {
    if (!dl) return false;
    var k = stateOf(ref);
    var was = k.state + ':' + k.pct;
    var wasTracked = k.tracked;
    var st = dl.state || null;
    if (st) {
      k.state = st;
      k.pct = st === 'downloading' && typeof dl.pct === 'number' ? wholePct(dl.pct)
        : st === 'downloading' ? k.pct : null;
      k.tracked = false;
    } else if (dl.answered === true && !inGrace(k)) {
      if (inFlight(k)) {
        k.state = null;
        k.pct = null;
      }
      k.tracked = false;
    }
    var moved = k.state + ':' + k.pct !== was;
    if (moved || (opened && (k.state || dl.answered === true))) fire(ref, k.state, k.pct);
    return moved || k.tracked !== wasTracked;
  }

  /* A later reply of a title asked for again, into the panel's facts and what
     this page knows. Says whether the panel has changed. */
  function takeReply(ref, data) {
    var mine = cur && cur.ref === ref && cur.data ? cur : null;
    if (data.library_ref && data.library_ref !== ref && !libraryRefOf(data.library_ref)) {
      // Evicted since: it is the TMDB title now, which refresh opens.
      if (mine) refresh();
      return false;
    }
    var back = !!mine && (isBack(mine, data) || (!!mine.wholeBack && !mine.cameBack && !wholeShowEvicted(data)));
    if (back) noteBack(mine);
    if (data.in_library || data.library_ref) {
      nowInLibrary(ref);
      return true;
    }
    // The details TMDB had not given at first come with this reply: drawn now, not when the retry next looks.
    var filled = !!mine && lacksDetails(mine.data) && !lacksDetails(data);
    if (mine) mine.data = data;
    if (filled) refresh();
    return takeDownload(ref, downloadOf(data)) || back;
  }

  /* Load the title again without the skeleton (after a Keep or a finished
     download); what changed is swapped in where it is. *quiet*: nothing is
     drawn again when the title is as it was. */
  function refresh(quiet) {
    var c = cur;
    if (!c || !isOpen || !c.data) return;
    var asks = c.asks;
    var marks = c.marksAsked;
    get(apiUrl(c.ref)).then(function (data) {
      if (c !== cur || !isOpen || marks !== c.marksAsked) return; // a mark's own answer is newer
      if (asks !== c.asks) { refresh(quiet); return; } // seasons were asked for meanwhile
      if (data.library_ref && data.library_ref !== c.ref && REF_RE.test(data.library_ref)) {
        if (libraryRefOf(data.library_ref)) c.justAdded = true;
        else c.outOfLibrary = true;
        if (hashRef() === c.ref) readdress(data.library_ref);
        // Rated still by its TMDB ref, which can always be rated: the library's may have no TMDB match yet.
        if (/^tmdb-/.test(c.ref)) c.rateRef = c.ref;
        c.ref = data.library_ref;
        refresh();
        return;
      }
      keepStates(allSeasons(c.data), data);
      var same = quiet && JSON.stringify(data) === JSON.stringify(c.data);
      c.data = data;
      noteSeasonsBack(c);
      if (!same) renderContent(false);
      if (hasFacts(c)) loadFacts(c);
    }).catch(function (err) {
      if (c === cur && isOpen && err && err.status === 404 && /^(movie|show)-/.test(c.ref)) leftLibrary(c.ref);
    });
  }

  /* Deleted from under the overlay: nothing left to show. */
  function leftLibrary(ref) {
    drop(ref);
    if (isOpen && cur && cur.ref === ref) requestClose();
  }

  /* A library title has them, and so has a film evicted, from its eviction. */
  function hasFacts(c) {
    return isAdmin && (/^(movie|show)-/.test(c.ref) || (/^tmdb-movie-/.test(c.ref) && !!c.data && !!c.data.evicted));
  }

  function loadFacts(c) {
    // Asked twice in a row, only the last answer is drawn: the first would only be drawn over.
    var asked = c.factsAsked = (c.factsAsked || 0) + 1;
    get('/api/watch/admin/title/' + encodeURIComponent(c.ref)).then(function (facts) {
      if (c !== cur || !isOpen || asked !== c.factsAsked) return;
      c.facts = facts;
      c.factsError = null;
      renderFacts(true);
    }).catch(function (err) {
      if (c !== cur || !isOpen || asked !== c.factsAsked) return;
      var gone = !!err && err.status === 404;
      if (gone && c.facts) {
        // An evicted film's facts go once it is in the library again; its page stays.
        if (/^(movie|show)-/.test(c.ref)) leftLibrary(c.ref);
        return;
      }
      c.factsError = gone ? 'unknown' : 'failed';
      renderFacts(false);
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
    root.classList.toggle('ttl--admin', isAdmin && held);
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
    if (isAdmin && held) {
      var facts = factsCard();
      factsToCome(facts);
      lead.appendChild(facts.aside);
    }
    body.appendChild(lead);
    sectionsToCome(held);
  }

  /* What is under the title's first part, until it is known. */
  function sectionsToCome(held) {
    if (!held && (cur.kind === 'show' || /^tmdb-tv-/.test(cur.ref))) {
      var some = el('section', 'ttl__askseasons');
      some.setAttribute('aria-hidden', 'true');
      some.appendChild(skel('skel--line ttl__sec-skel'));
      var chips = el('div', 'season-pick__list');
      for (var n = 0; n < 4; n++) chips.appendChild(skel('season-chip__skel'));
      some.appendChild(chips);
      body.appendChild(some);
    }
    if (held && cur.kind !== 'movie') {
      var eps = el('section', 'ttl__seasonsec');
      eps.setAttribute('aria-hidden', 'true');
      eps.appendChild(skel('skel--line ttl__sec-skel'));
      eps.appendChild(episodeSkels(3));
      body.appendChild(eps);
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
      waitOnDownload();
      if (hasFacts(cur)) loadFacts(cur);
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
        sectionsToCome(cur.data.in_library);
        cur.failed = false;
        waitOnDownload();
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

  /* "Evicted" stays until it is back. */
  function kindLabel(d) {
    var name = d.kind === 'movie' ? 'Movie' : 'TV series';
    if (d.kind === 'movie') return evictedNow(d) ? name + ' · Evicted' : name;
    var n = cur.justAdded ? 0 : seasonsEvicted(d).length;
    if (!n) return name;
    return name + ' · ' + (wholeShowEvicted(d) ? 'Evicted' : plural(n, 'season', 'seasons') + ' evicted');
  }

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

  /* ── Languages: what the film has, and a way to add one before it is played ── */
  function languagesLine(key, title, ofShow) {
    var line = el('p', 'ttl__credit lp-langs');
    if (!window.MM.tracks || !window.MM.languages) {
      line.hidden = true;
      return line;
    }
    var url = '/api/watch/tracks/' + encodeURIComponent(key);
    var words = el('span', 'lp-langs-words');
    var add = button('ttl__retry lp-langs-add', 'Add a language');
    add.setAttribute('aria-haspopup', 'dialog');
    var again = button('ttl__retry lp-langs-again', 'Try again');
    again.hidden = true;
    line.appendChild(el('span', 'ttl__credit-label', 'Languages'));
    line.appendChild(words);
    line.appendChild(add);
    line.appendChild(again);
    var chooser = window.MM.tracks.create({ wraps: [], host: root, pick: pick });
    var c = cur;
    function show(data) {
      c.langs = { key: key, data: data };
      var state = Object.assign({ key: key, title: title, series: ofShow, wholeSeason: ofShow }, data);
      chooser.set(state);
      var has = window.MM.languages.summary(data);
      /* Audio counted past a few languages, as subtitles are, so the line keeps to its two rows:
         read as subtitles, the audio tracks give their names, folded the same way. */
      var heard = window.MM.languages.summary({ subtitle_tracks: (data.audio_tracks || []).filter(function (t) { return !t.commentary; }) }).all;
      var audio = heard ? 'audio in ' + heard.length + ' languages' : has.audio;
      var said = (audio || 'audio language not marked') + ' · ' + has.subtitles;
      // Its last word never wraps to a line of its own.
      words.textContent = said.charAt(0).toUpperCase() + said.slice(1).replace(/ (\S+)$/, '\u00a0$1');
      shown('read');
    }
    /* One that could not be read says so, quietly; one Plex has nothing to play of, too. */
    function failed(err) {
      var gone = !!err && err.status === 404;
      words.textContent = gone ? 'Not found in Plex.' : 'Couldn’t load the languages.';
      shown(gone ? 'gone' : 'failed');
    }
    /* The line keeps its rows whatever comes (see .lp-langs), so nothing under it moves. */
    function shown(state) {
      var hadFocus = document.activeElement === again || document.activeElement === words;
      words.removeAttribute('tabindex');
      line.classList.remove('is-reading');
      line.removeAttribute('aria-busy');
      line.classList.toggle('is-failed', state !== 'read');
      add.hidden = state !== 'read';
      again.hidden = state !== 'failed';
      c.langsSaid = { words: words.textContent, state: state };
      if (hadFocus && state === 'read') add.focus({ preventScroll: true });
      else if (hadFocus && state === 'gone') titleEl.focus({ preventScroll: true });
      else if (hadFocus) again.focus({ preventScroll: true });
    }
    /* A bar stands in for the words while Plex is asked; the focus on a Try again waits on it. */
    function waiting() {
      var hadFocus = document.activeElement === again;
      words.textContent = '';
      words.appendChild(skel('skel--line lp-langs-skel'));
      words.appendChild(el('span', 'sr-only', 'Loading'));
      line.classList.add('is-reading');
      line.classList.remove('is-failed');
      line.setAttribute('aria-busy', 'true');
      again.hidden = true;
      if (hadFocus) {
        words.setAttribute('tabindex', '-1');
        words.focus({ preventScroll: true });
      }
    }
    var reading = false;
    function read() {
      if (reading) return;
      reading = true;
      window.MM.api.get(url).then(function (data) { reading = false; show(data); }, function (err) { reading = false; failed(err); });
    }
    function refused() {
      if (window.UIFeedback) window.UIFeedback.error('Couldn’t keep that choice. Try again.');
    }
    /* A language already on the film, or subtitles just added: kept as this person's choice. */
    function pick(change) {
      var body = change.audio !== undefined ? { audio: change.audio } : { subtitle: change.subtitle };
      if (change.reset) { window.MM.api.delete(url).then(show, refused); return; }
      window.MM.api.put(url, body).then(function (data) {
        show(data);
        if (window.UIFeedback && !change.added) window.UIFeedback.success(window.MM.tracks.said(change.audio !== undefined ? 'audio' : 'subtitle', Object.assign({ title: title }, data)));
      }, refused);
    }
    again.addEventListener('click', function (e) {
      e.stopPropagation();
      if (reading) return;
      waiting();
      read();
    });
    add.addEventListener('click', function (e) {
      e.stopPropagation();
      chooser.openLanguages(add, e.detail === 0);
    });
    // Read once while the title is open (Plex is asked for each), and not while it is only drawn.
    c.readLangs = null;
    if (c.langs && c.langs.key === key) {
      show(c.langs.data);
      return line;
    }
    // Drawn again, it says what it said until it is read anew; else a bar stands in for the words.
    if (c.langsSaid) {
      words.textContent = c.langsSaid.words;
      shown(c.langsSaid.state);
    } else {
      waiting();
    }
    if (drawn) c.readLangs = read;
    else read();
    return line;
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

  /* *standing*: a card's poster standing in stays. */
  function clearPictures(standing) {
    pictures = '';
    trying = false;
    onSettled = null;
    var copy = hero.querySelector('.ttl__again');
    if (copy) copy.remove();
    hero.classList.remove('is-evicted', 'is-back');
    hero.style.removeProperty('--ttl-got');
    [art, fill, poster].forEach(function (img) {
      // One standing in that loads late settles nothing: the title's own pictures are waited for.
      img.onload = img.onerror = null;
      if (standing && img !== art) return;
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
    if (cur && cur.data) paintBack();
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

  /* The poster of the card *card*, loaded already, in the hero of the title growing out of it, till the title's
     own pictures come. */
  function standIn(card) {
    var img = card.querySelector('.watch-card__poster img');
    var src = img && img.complete && img.naturalWidth && !img.hasAttribute('data-broken') && (img.currentSrc || img.getAttribute('src'));
    if (src) showPoster(src);
  }

  /* The first picture that loads and is wide, else the poster as a poster. A card's poster standing in
     stays till one is on show. */
  function showPictures(d) {
    var wide = widePictures(d);
    var last = safePath(d.poster_url);
    var wanted = wide.concat(last || '').join(' ');
    var standing = !pictures && !poster.hidden;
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
    var line = body.querySelector('.watch-seasons');
    var lineAt = line ? line.scrollLeft : null;
    // A title come back to stands where it stood when it was left.
    var rows = drawnFor === cur && body.querySelector('.ttl__season:not(.is-gone) .watch-episodes');
    var rowsAt = rows ? rows.place && rows.place() : cur.rows;
    var firstDraw = drawnFor !== cur;
    cur.rows = null;
    // A long season drawn again in place keeps its rows where they stand: laid out anew, they would hold the page up.
    var keep = !fresh && !old && rows && rows.renew ? rows.closest('.ttl__seasonsec') : null;
    root.removeAttribute('aria-busy');
    renderHead(d, fresh, old);
    // Drawn again where it stands: what is still true stays in view, and the facts shown stay till they are read anew.
    var view = !fresh && !old && drawnFor === cur && body.firstElementChild ? viewNow() : null;
    var facts = view && cur.facts ? body.querySelector('.ttl-facts') : null;
    var factsWere = view ? body.querySelector('.ttl-facts') : null;
    var factsEased = factsWere && easedFor(factsWere);
    var castWas = view ? body.querySelector('.ttl__castsec') : null;
    // Kept for the page drawn again: it glides on from where it is seen, not by a slide begun before.
    if (castWas && castWas.getAnimations) castWas.getAnimations().forEach(function (a) { a.cancel(); });
    emptyBody(keep);
    var lead = el('div', 'ttl__lead');
    var main = el('div', 'ttl__main');
    lead.appendChild(main);
    var actions = el('div', 'ttl__actions');
    actions.setAttribute('data-ttl-part', 'actions');
    var under = el('div', 'ttl__under');
    under.setAttribute('data-ttl-part', 'under');
    main.appendChild(actions);
    main.appendChild(under);
    fillActions(actions, under);
    hide(under, !under.children.length);
    mountThumbs(main);
    var ratings = ratingsRow(d);
    if (ratings) main.appendChild(ratings);
    askRatings(cur);
    if (cur.pickRef || cur.pick) main.appendChild(pickBox(cur.pick, cur.pickRef));
    var words = cur.said || d.overview;
    if (words) main.appendChild(el('p', 'ttl__overview', words));
    if (d.draft && d.kind === 'movie') main.appendChild(el('p', 'ttl__credit')).appendChild(skel('skel--line', '200px'));
    if (d.director && d.kind === 'movie') {
      var credit = el('p', 'ttl__credit');
      credit.appendChild(el('span', 'ttl__credit-label', 'Director'));
      credit.appendChild(d.director_id ? directorLink(d) : document.createTextNode(d.director));
      main.appendChild(credit);
    }
    if (d.in_library && d.kind === 'movie' && /^movie-[0-9]+$/.test(cur.ref)) main.appendChild(languagesLine(cur.ref.slice(6), d.title, false));
    /* A show's, by the episode it plays next: subtitles for it, audio for its whole season. */
    var next = d.in_library && d.kind !== 'movie' && d.play && /\/watch\/play\/([0-9]+)/.exec(d.play.href || '');
    if (next) main.appendChild(languagesLine(next[1], d.title, true));
    if (keep) keep.before(lead);
    else body.appendChild(lead);
    if (d.draft) {
      if (keep) keep.remove();
      if (hasFacts(cur)) renderFacts(false);
      sectionsToCome(d.in_library);
      return;
    }
    if (!d.in_library) placeSeasons();
    // Drawn for the first time, the rows out of sight come once it is on screen.
    var soon = fresh && firstDraw && !rowsAt;
    var sec = d.in_library && d.kind !== 'movie' && d.episodes && d.episodes.length ? episodesSection(d, rowsAt, keep, soon) : null;
    if (keep && sec !== keep) keep.remove();
    if (!sec) cur.seasonLoading = null;
    else if (sec !== keep) body.appendChild(sec);
    if (d.in_library) placeSeasons();
    if (window.MMWatch.collection && drawn) {
      var films = d.kind === 'movie' && window.MMWatch.collection.skeleton(cur.ref, d.in_collection);
      var slot = body.appendChild(films || el('div'));
      slot.setAttribute('data-ttl-part', 'films');
      slot.hidden = !films;
    } else if (window.MMWatch.collection) window.MMWatch.collection.into(body, cur.ref, d.kind, d.in_collection);
    if (d.cast && d.cast.length) body.appendChild(castSection(d.cast, castWas));
    if (facts) {
      body.querySelector('.ttl__lead').appendChild(facts);
      easeOn(facts, factsEased);
      root.classList.add('ttl--admin');
    } else if (hasFacts(cur)) {
      renderFacts(false);
      easeOn(body.querySelector('.ttl-facts'), factsEased);
    } else root.classList.remove('ttl--admin');
    startSeasonLine(lineAt);
    var season = body.querySelector('.ttl__season');
    if (season) fitTexts(season, keep && sec === keep ? season.querySelector('.ttl__season-about') : null);
    if (fresh) {
      if (season) arriving(season);
      (old ? [] : toArray(main.children)).concat(toArray(body.children).slice(1)).forEach(function (n) {
        n.classList.add('is-swapping-in');
      });
      if (old) goOn(old);
    }
    if (season && !drawn) askWords(cur);
    scheduleSeasons();
    paintBack();
    restoreFocus(key);
    drawnFor = cur;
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
    var facts = body.querySelector('.ttl__lead > .ttl-facts');
    if (facts) own.push(facts);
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
    // What is new comes once what moves through its place has passed, not over it; so does a facts box only just
    // come.
    var facts = body.querySelector('.ttl-facts');
    var factsEased = facts ? easedFor(facts) : null;
    if (factsEased !== null && factsEased <= 0 && coming.indexOf(facts) < 0) coming.push(facts);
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

  /* A dialog opened from a button drawn anew gives the focus back to the one there is. */
  function handOnDialogs() {
    if (!window.ModalA11y) return;
    window.ModalA11y.handOn(function (from) {
      var act = !from.isConnected && from.getAttribute('data-ttl-act');
      return act ? byAct(act) || titleEl : null;
    });
  }

  /* ── Actions ── */

  function fillActions(actions, under) {
    var d = cur.data;
    shownLooked = saysLooked();
    actions.classList.remove('has-play-on');
    if (d.in_library && d.play && cur.cameBack && !holdingReady(cur)) {
      // Back from an eviction: Play where the way back stood, at its size, and the place kept.
      actions.appendChild(playLink(d.play)).classList.add('ttl__asking');
      if (cur.keptPlace) under.appendChild(placeLine(cur.keptPlace));
      else if (d.play.progress_pct) under.appendChild(progressLine(d.play));
    } else if (d.in_library && d.play && !cur.justAdded) {
      actions.appendChild(playLink(d.play));
      if (window.MM.playOn) {
        var tv = actions.appendChild(window.MM.playOn.button(d.play.href, 'btn btn--lg watch-btn--grey ttl__play-on'));
        tv.setAttribute('data-ttl-act', 'play-on');
        actions.classList.add('has-play-on');
      }
      if (d.play.progress_pct) under.appendChild(progressLine(d.play));
      else if (d.kept_place) under.appendChild(placeLine(d.kept_place));
    } else if (!d.in_library || cur.justAdded) {
      downloadPart(actions, under);
    } else if (PLEX_SAYS[d.plex_error]) {
      under.appendChild(statusLine(PLEX_SAYS[d.plex_error], 'i-circle-exclamation'));
    }
    var like = likeButton(d);
    if (like) actions.appendChild(like);
    var trailer = trailerButton(d);
    if (trailer) actions.appendChild(trailer);
    var share = shareButton();
    if (share) actions.appendChild(share);
    // Round, beside the first button after Play, as Play on a TV is beside Play.
    var mark = titleMark(d);
    var beside = like || trailer || share;
    if (mark && beside) beside.after(mark);
    else if (mark) actions.appendChild(mark);
    if (cur.shareMsg) under.appendChild(note(cur.shareMsg));
    if (cur.shareUrl) under.appendChild(shareField(cur.shareUrl));
  }

  /* How far it was watched. */
  function progressLine(play) {
    var progress = el('div', 'ttl__progress');
    var bar = el('progress', 'watch-bar watch-bar--banner');
    bar.max = 100;
    bar.value = play.progress_pct;
    bar.setAttribute('aria-hidden', 'true');
    progress.appendChild(bar);
    if (play.minutes_left) progress.appendChild(el('span', '', dur(play.minutes_left) + ' left'));
    return progress;
  }

  /* Why a library title has no Play, by what Plex answered. */
  var PLEX_SAYS = {
    unreachable: 'Can’t reach Plex right now, so this can’t be played. Check back in a moment.',
    not_set_up: 'Plex isn’t set up yet, so this can’t be played.',
    gone: 'This is not in the library any more.'
  };

  function playLink(play) {
    var a = el('a', 'btn btn--lg watch-btn--play');
    a.setAttribute('href', safePath(play.href) || '#');
    a.setAttribute('data-ttl-act', 'primary');
    a.appendChild(icon('i-play'));
    a.appendChild(document.createTextNode(play.label || 'Play'));
    return a;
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
  document.addEventListener('mm:search-assist', function () { if (cur) redrawActions(cur.ref); });

  var shownLooked = ''; // what was last drawn of it

  function saysLooked() {
    var k = cur && cur.data ? stateOf(cur.ref) : null;
    var looked = k && k.state === 'queued' ? lookedFor(cur, ['searching', 'stuck']) : null;
    var trouble = k && inFlight(k) ? troubleOf(cur) : null;
    return (looked ? cur.ref + looked.state + looked.line : '') + (trouble ? trouble.state + fixOf(trouble) : '');
  }

  if (window.MM.downloading) {
    window.MM.downloading.subscribe(function () {
      if (cur && saysLooked() !== shownLooked) redrawActions(cur.ref);
    });
  }

  /* ── Watched marks: watch/marks.js works them, then says so. ── */

  function markRef() { return cur.data.library_ref || cur.ref; }

  function titleMark(d) {
    var mark = core.markOf(d);
    if (!mark || d.plex_error === 'gone') return null; // Plex refuses a mark of what it no longer has
    return markAgain('mark', mark, d.watched, function () {
      return core.markButton(mark, d.watched, d.title || cur.title, d.kind === 'movie' ? 'Mark as watched' : 'Mark show as watched');
    });
  }

  function seasonMark(s, episodes) {
    var mark = s && core.markOf({ mark_kind: 'season', mark_key: s.key });
    if (!mark) return null;
    var b = markAgain('mark-season', mark, s.watched, function () { return core.markWords(mark, s.watched, seasonName(s), episodes); });
    b.setAttribute('data-mark-ref', markRef());
    return b;
  }

  function episodeMark(e) {
    var mark = core.markOf({ mark_kind: 'episode', mark_key: e.key });
    if (!mark) return null;
    var b = markAgain('mark-' + e.key, mark, e.watched, function () { return core.markToggle(mark, e.watched, e.title || 'Episode ' + e.number); });
    b.setAttribute('data-mark-ref', markRef());
    return b;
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
    var busy = toArray(root.querySelectorAll('.mk[aria-busy="true"]'));
    var due = turns.filter(function (t) { return (t[0].getAttribute('aria-pressed') === 'true') !== t[1] && !onItsWay(t[0], busy); });
    if (!due.length) return;
    void root.offsetWidth; // each as it stood, for it to change from
    due.forEach(function (t, i) {
      t[0].style.setProperty('--delay', Math.min(i, TURN_STEPS) * TURN_STEP_MS + 'ms');
      t[0].setAttribute('aria-pressed', t[1] ? 'true' : 'false');
      if (t[1]) t[0].classList.add('is-popped');
    });
  }

  /* A mark whose change, or a change of what covers it, is still on its way already shows what it
     will be; an answer to an earlier one does not know of it yet. */
  function onItsWay(b, busy) {
    return (busy || toArray(root.querySelectorAll('.mk[aria-busy="true"]'))).some(function (m) {
      return m === b || m.classList.contains('mk-title') || (m.classList.contains('mk-season') && m.closest('.ttl__season').contains(b));
    });
  }

  /* What a mark still on its way changed beside it, drawn anew from an answer that does not know
     of it yet: the rows follow their episodes' marks, and the pills a busy show or season mark. */
  function besideOnItsWay() {
    toArray(root.querySelectorAll('.mk-ep')).forEach(function (b) {
      var row = b.closest('.watch-eprow');
      if (row) core.rowWatched(row, b.getAttribute('aria-pressed') === 'true');
    });
    toArray(root.querySelectorAll('.mk[aria-busy="true"]')).forEach(function (b) {
      core.pillsOf(b).forEach(function (p) { core.pillWatched(p, b.getAttribute('aria-pressed') === 'true'); });
    });
  }

  /* Once what the marks are drawing is drawn: drawn anew sooner, the one just pressed would jump
     to its end. */
  function marksDrawn() {
    return Promise.all(toArray(root.querySelectorAll('.mk')).reduce(function (all, b) {
      return all.concat(b.getAnimations ? b.getAnimations({ subtree: true }) : []);
    }, []).map(function (a) { return a.finished.catch(function () {}); }));
  }

  /* A mark changes what Play plays and what the seasons and episodes say. The season on
     show stays, whichever the show would now open on, and so does what was pressed. */
  function reloadMarks(c) {
    var asked = ++c.marksAsked;
    var season = c.season;
    var asks = c.asks;
    Promise.all([get(apiUrl(c.ref)), season === null ? null : get(apiUrl(c.ref) + '/season/' + encodeURIComponent(season)), marksDrawn()])
      .then(function (got) {
        if (c !== cur || !isOpen || asked !== c.marksAsked) return;
        if (asks !== c.asks) { reloadMarks(c); return; } // seasons were asked for meanwhile
        keepStates(allSeasons(c.data), got[0]);
        c.data = got[0];
        if (got[1] && c.season === season) {
          takeEpisodes(c, got[1]);
          // The title's answer knows a season it did not read only as the last scan counted it.
          var shown = numbered(c.data, season);
          if (shown) {
            shown.key = got[1].key;
            shown.watched = got[1].watched;
          }
        }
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
        besideOnItsWay();
        if (core.markOf(c.data)) window.MMWatch.marks.paint(core.markOf(c.data), c.data.watched);
      }).catch(function () {});
  }

  document.addEventListener('mm:watch-marked', function (e) {
    if (isOpen && cur && cur.data && e.detail.refs.indexOf(markRef()) >= 0) reloadMarks(cur);
  });

  /* A line of how the title stands, under the actions: each the same but for its colour (*cls*,
     first, as what tells the lines apart when they are drawn again). *words*: text, or its span. */
  function statusLine(words, iconName, cls) {
    var p = el('p', (cls ? cls + ' ' : '') + 'ttl__status');
    p.appendChild(icon(iconName));
    p.appendChild(typeof words === 'string' ? el('span', '', words) : words);
    return p;
  }

  function note(text, iconName, iconClass) {
    var p = el('p', 'ttl__note');
    if (iconName) p.appendChild(icon(iconName, iconClass));
    p.appendChild(el('span', '', text));
    return p;
  }

  /* ── The way back from an eviction ── */

  /* Whether the title was evicted for room, and Download again brings it back: a film, or a
     show of which every season was, until they are back; once asked for, the show no longer
     reads download_again, but its seasons are still on their way back. */
  function comesBack(d) {
    if (!d) return false;
    if (d.kind === 'movie') return !!d.evicted;
    return !!d.download_again || (wholeShowEvicted(d) && seasonsEvicted(d).some(function (e) { return e.step !== 'evicted'; }));
  }

  /* Whether the open film was evicted and is not back yet. */
  function evictedNow(d) {
    return d.kind === 'movie' && !!d.evicted && !cur.justAdded && stateOf(cur.ref).state !== 'in_library';
  }

  function seasonOf(d, number) { return allSeasons(d).filter(function (s) { return s.number === number; })[0] || null; }

  /* A show's evicted seasons that are not back yet, as its reply says each. */
  function seasonsEvicted(d) {
    if (d.kind === 'movie') return [];
    return (d.evicted_seasons || []).filter(function (e) {
      var s = seasonOf(d, e.season);
      return e.step !== 'ready' && !(s && held(s));
    });
  }

  function evictedSeason(d, s) { return seasonsEvicted(d).filter(function (e) { return e.season === s.number; })[0] || null; }

  /* Whether every season of the show that is out was evicted and none is back yet. */
  function wholeShowEvicted(d) {
    var gone = seasonsEvicted(d).map(function (e) { return e.season; });
    var out = allSeasons(d).filter(function (s) { return s.number && !toCome(s); });
    return gone.length > 0 && out.length > 0 && out.every(function (s) { return gone.indexOf(s.number) >= 0; });
  }

  /* Its picture is drained while it is evicted: a film, or a show with nothing on disk. */
  function drained(d) {
    if (cur.justAdded) return false;
    return d.kind === 'movie' ? evictedNow(d) : comesBack(d) && wholeShowEvicted(d);
  }

  /* What a reply says of the download, with an evicted title's own step where Radarr or Sonarr
     names none: of a film its own, of a whole show its seasons' together. */
  function downloadOf(d) {
    var dl = d && d.download;
    if (!dl || !comesBack(d)) return dl;
    // Downloading with nothing downloaded is the Arr having it queued: the way back says which.
    if (dl.state && !(dl.state === 'downloading' && !dl.pct)) return dl;
    var steps = d.kind === 'movie' ? [d.evicted] : seasonsEvicted(d);
    // A file in that the library does not hold yet is a download whole: it reads Almost ready.
    var going = steps.filter(function (e) { return e.step === 'downloading' || e.step === 'arriving'; });
    if (going.length) {
      var pct = going.reduce(function (all, e) { return all + (e.step === 'arriving' ? 100 : e.pct || 1); }, 0) / going.length;
      return Object.assign({}, dl, { state: 'downloading', pct: Math.max(1, pct) });
    }
    return steps.some(function (e) { return e.step === 'queued'; }) ? Object.assign({}, dl, { state: 'queued', pct: null }) : dl;
  }

  /* Whether the reply *data* says that the evicted title *c* was on its way back is back. */
  function isBack(c, data) {
    if (c.cameBack || !comesBack(c.data) || !inFlight(stateOf(c.ref))) return false;
    if (data.in_library || libraryRefOf(data.library_ref)) return true;
    return c.data.kind === 'movie' ? !data.evicted || data.evicted.step === 'ready' : !wholeShowEvicted(data);
  }

  /* Seasons that were on their way back from an eviction and are all in the library now. */
  function noteSeasonsBack(c) {
    var d = c.data;
    if (!c.wayBack || d.kind === 'movie') return;
    var still = c.wayBack.filter(function (n) { var s = seasonOf(d, n); return !(s && held(s)); });
    if (still.length) return;
    c.wayBack = null;
    c.seasonsCameBack = true; // they stay listed, plain again, where they came back
    if (c.wholeBack) noteBack(c);
    else core.toast((d.title || c.title) + ' is ready to watch.', { variant: 'success' });
  }

  /* Where the person left the film before it was evicted, *seconds* in. */
  function placeLine(seconds) {
    var line = note('Your place is kept: ' + plural(Math.max(1, Math.round(seconds / 60)), 'minute', 'minutes') + ' in.', 'i-circle-check');
    line.classList.add('ttl__note-ok');
    return line;
  }

  function queuedAgain(title, d) { return (title + ' is queued to download again. ' + core.mailLine(d && d.download && d.download.mail)).trim(); }

  /* Whether Ready is still to stand before Play takes its place. */
  function holdingReady(c) { return !!c.readyAt && Date.now() - c.readyAt < PLAY_MS; }

  /* Ready, once: the toast says so, and the page says Ready until Play takes its place. */
  function noteBack(c) {
    if (c.cameBack) return;
    c.cameBack = true;
    c.readyAt = Date.now();
    setTimeout(function () { if (c === cur && isOpen) redrawActions(c.ref); }, PLAY_MS);
    c.keptPlace = c.data.evicted ? c.data.evicted.kept_place : null;
    c.justAdded = true;
    var k = stateOf(c.ref);
    k.state = 'in_library';
    k.pct = null;
    fire(c.ref, 'in_library', null);
    core.toast((c.data.title || c.title) + ' is ready to watch.', { variant: 'success' });
  }

  /* Of a day, how many days before today it is, on the person's own clock. */
  function daysAgo(iso) {
    var then = new Date(iso);
    if (isNaN(then.getTime())) return null;
    var today = new Date(Date.now());
    return Math.round((new Date(today.getFullYear(), today.getMonth(), today.getDate()) -
      new Date(then.getFullYear(), then.getMonth(), then.getDate())) / 86400000);
  }

  /* How long ago a day was, as the facts of an evicted film say it: "yesterday", "3 weeks ago". */
  function ago(iso) {
    var d = daysAgo(iso);
    if (d === null) return '';
    if (d < 1) return 'today';
    if (d === 1) return 'yesterday';
    if (d < 7) return d + ' days ago';
    if (d < 14) return 'last week';
    if (d < 61) return Math.round(d / 7) + ' weeks ago';
    var months = Math.round(d / 30.44);
    return months < 24 ? months + ' months ago' : Math.floor(d / 365.25) + ' years ago';
  }

  /* Who last watched an evicted film, where it is the person looking, and how far they got. */
  function lastWatchSub(f) {
    if (!f.last_watched_by_you) return '';
    var at = f.last_watched_place;
    return at ? 'by you, ' + plural(Math.max(1, Math.round(at / 60)), 'minute', 'minutes') + ' in' : 'by you';
  }

  function whenEvicted(iso) {
    var n = daysAgo(iso);
    return n === 0 ? 'Today' : n === 1 ? 'Yesterday' : day(iso);
  }

  /* "To make room for Quiet Engines" as the facts say it: "room for Quiet Engines". */
  function roomFor(words) { return (words || '').replace(/^To make /, '').replace(/^To /, 'to '); }

  /* What one press does of a show whose every season was evicted, as the picks stand. */
  function wholeShowLine(d) {
    var open = allSeasons(d).filter(function (s) { return canPick(d, s); }).length;
    var n = pickedSeasons(d).length;
    return n === open ? 'One press downloads every season again, or pick the ones you want below.'
      : n ? 'One press downloads the ' + (n === 1 ? 'season' : 'seasons') + ' you picked.' : 'Pick the seasons you want below.';
  }

  /* Why an evicted film is not here, and that one press brings it back. */
  function evictedLine(e) {
    var n = daysAgo(e.at);
    var at = new Date(e.at);
    var when = n === null ? '' : n === 0 ? ' today' : n === 1 ? ' yesterday'
      : ' on ' + at.toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: at.getFullYear() === new Date(Date.now()).getFullYear() ? undefined : 'numeric' });
    var room = /^To make room for (.+)$/.exec(e['for'] || '');
    var why = room ? 'Its space went to ' + room[1] + when + '.' : 'Its space was needed' + when + '.';
    return statusLine(why + ' One press downloads it again.', 'i-eject', 'ttl__evicted');
  }

  /* Where to follow the way back, and that it can be left to itself. */
  function againNote(under, d) {
    var p = under.appendChild(el('p', 'ttl__note'));
    var words = p.appendChild(el('span', '', 'Follow it in '));
    var link = words.appendChild(el('a', '', 'Downloads'));
    link.setAttribute('href', '/?dl=1');
    link.setAttribute('data-dl-open', '');
    var mail = d && d.download && d.download.mail;
    if (mail === 'on') { words.appendChild(document.createTextNode('. You can close this: you’ll get an email when it’s ready.')); return; }
    if (!mail) { words.appendChild(document.createTextNode('.')); return; }
    words.appendChild(document.createTextNode('. You can close this. '));
    var set = words.appendChild(el('a', '', mail === 'none' ? 'Add your email to hear when it’s ready.' : 'Turn on ready emails.'));
    set.setAttribute('href', core.settingsUrl);
  }

  /* Its picture drained of colour while it is evicted; the colour rises from the foot as it
     downloads, a copy of the picture over it showing as much as has come. */
  function paintBack() {
    var d = cur && cur.data;
    var was = hero.classList.contains('is-evicted');
    var gone = !!d && drained(d);
    if (!gone && !was) return;
    var k = stateOf(cur.ref);
    var got = !gone ? 1 : k.state === 'downloading' ? Math.max(1, k.pct || 0) / 100 : 0;
    var from = [art, fill].filter(function (img) { return !img.hidden; })[0];
    var copy = hero.querySelector('.ttl__again');
    if (gone && from) {
      if (!copy || copy.getAttribute('data-of') !== from.getAttribute('data-ttl-part')) {
        if (copy) copy.remove();
        copy = el('img', from.className.replace(/\bis-loaded\b/, '') + ' ttl__again is-loaded');
        copy.setAttribute('alt', '');
        copy.setAttribute('aria-hidden', 'true');
        copy.setAttribute('data-of', from.getAttribute('data-ttl-part'));
        copy.setAttribute('src', from.getAttribute('src'));
        from.after(copy);
      }
    }
    hero.classList.toggle('is-evicted', gone || got < 1);
    hero.classList.toggle('is-back', !gone);
    hero.style.setProperty('--ttl-got', String(got));
    if (!gone) {
      // Whole, the copy goes once the colour under it has come back too.
      var left = copy;
      setTimeout(function () {
        if (left && left.isConnected && hero.classList.contains('is-back')) {
          left.remove();
          hero.classList.remove('is-evicted', 'is-back');
          hero.style.removeProperty('--ttl-got');
        }
      }, core.reduceMotion() ? 0 : core.tokenMs('--dur-draw', 550));
    }
  }

  /* ── Download ── */

  /* The latest KEPT_MOST are known, the one asked of last the latest. */
  function stateOf(ref) {
    var k = known[ref] || { state: null, pct: null, sizeDone: '', sizeTotal: '', eta: '', busy: false, error: null, sentAt: 0, tracked: false, title: null, kind: null, year: null };
    delete known[ref];
    known[ref] = k;
    var refs = Object.keys(known);
    if (refs.length <= KEPT_MOST) return k;
    // The oldest goes, but for one being sent, just sent or followed: it would offer its Download again.
    var spare = refs.filter(function (r) { var o = known[r]; return r !== ref && !o.busy && !o.tracked && !inGrace(o); })[0];
    if (spare) delete known[spare];
    return k;
  }

  /* A whole percent, 100 only once all of it is in: 99.5 still says Downloading 99%. */
  function wholePct(raw) { return raw >= 100 ? 100 : Math.max(0, Math.min(99, Math.round(raw))); }

  function inFlight(k) { return k.state === 'queued' || k.state === 'downloading' || k.state === 'needs_attention'; }

  function inGrace(k) { return !!k.sentAt && Date.now() - k.sentAt < DOWNLOAD_GRACE_MS; }

  /* Whether the Download button of a title not in the library is on show. */
  function offersDownload(d) {
    var k = stateOf(cur.ref);
    if (d.in_library || cur.justAdded || !d.download || k.state || k.tracked) return false;
    // Until the Arr has said whether it holds the title, Download could ask for what it already has.
    if (d.download.answered === false && !cur.arrQuiet) return false;
    if (d.kind === 'movie') return true;
    return (!d.sonarr_tracked || !!d.download_again) && !allHeld(d);
  }

  function allHeld(d) {
    return !!d.seasons && d.seasons.length > 0 && d.seasons.every(function (s) { return s.in_library; });
  }

  function seasonPickable(d) {
    return d.kind !== 'movie' && d.download && d.download.request && d.seasons && d.seasons.length;
  }

  /* A show's seasons, those Plex has and those only TMDB knows, by number; and an evicted one
     that neither names, as it asks to be brought back, so that it is listed when TMDB gave none. */
  function allSeasons(d) {
    var list = (d.seasons || []).concat(d.more_seasons || []);
    (d.evicted_seasons || []).forEach(function (e) {
      if (list.some(function (s) { return s.number === e.season; })) return;
      e.stub = e.stub || { number: e.season, name: 'Season ' + e.season, episode_count: null, in_library: false, selected: false,
        key: null, watched: false, summary: '', year: null, status: 'not_asked', asked: false, askable: true, refusal: null };
      list.push(e.stub);
    });
    return list.sort(function (a, b) { return a.number - b.number; });
  }

  /* Whether a season can be ticked: with the Download button every one not here, until
     Sonarr says otherwise; else those that can be asked for. */
  function canPick(d, s) {
    var e = evictedSeason(d, s);
    if (e && (e.step !== 'evicted' || comes(s))) return false; // on its way back already
    if (offersDownload(d) && seasonPickable(d)) return s.status ? !!s.askable : !s.in_library;
    return !!d.seasons_request && s.askable === true;
  }

  /* With the Download button those that are out are ticked to begin with, else none. */
  function picksOf(d) {
    var whole = offersDownload(d);
    if (!cur.picks || cur.picksFor !== whole) {
      cur.picks = {};
      cur.picksFor = whole;
      if (whole) allSeasons(d).forEach(function (s) { if (canPick(d, s) && !toCome(s)) cur.picks[s.number] = true; });
    }
    return cur.picks;
  }

  function pickedSeasons(d) {
    var picks = picksOf(d);
    return allSeasons(d).filter(function (s) { return canPick(d, s) && picks[s.number]; })
      .map(function (s) { return s.number; });
  }

  /* *text*, with the seasons of a show that are on their way: "Queued · Seasons 2–3". */
  function withSeasons(text, d) {
    if (d.kind === 'movie') return text;
    var which = core.seasonsText(allSeasons(d).filter(comes).map(function (s) { return s.number; }));
    return which ? text + ' · ' + which : text;
  }

  function statePill(cls, text, iconName, spinner) {
    var s = el('span', 'dl-state ' + cls);
    s.setAttribute('role', 'status');
    s.setAttribute('tabindex', '-1');
    s.setAttribute('data-ttl-act', 'primary');
    if (spinner) {
      var sp = el('span', 'btn-spinner');
      sp.setAttribute('aria-hidden', 'true');
      s.appendChild(sp);
    } else if (iconName) {
      s.appendChild(icon(iconName));
    }
    s.appendChild(document.createTextNode(text));
    return s;
  }

  /* The download of the title *c* while it is looked for, as its card in the row says it; else null. */
  function lookedFor(c, states) {
    var state = window.MM.downloading && window.MM.downloading.last();
    var refs = [c.ref, c.openedAs, c.data && c.data.library_ref];
    return (state && state.items.filter(function (item) {
      return states.indexOf(item.state) >= 0 && item.ref && refs.indexOf(item.ref) >= 0;
    })[0]) || null;
  }

  /* The card in the row of a download that Radarr or Sonarr will not import, or that is looked for again. */
  function troubleOf(c) { return lookedFor(c, ['needs_attention', 'finding_copy']); }

  /* What an admin is told of it, as the card tells it; a viewer's card holds none, but what mediaman does about it. */
  function fixOf(item) {
    return [item.attention, item.fixing || (item.retrying ? 'mediaman will look for another copy' : item.attention_hint)].filter(Boolean).join(' · ');
  }

  /* What else is said of a download, and where to follow it. */
  function followNote(under, text) {
    var p = under.appendChild(el('p', 'ttl__note'));
    var words = p.appendChild(el('span', '', text + 'Follow it in '));
    var link = words.appendChild(el('a', '', 'Downloading'));
    link.setAttribute('href', '/?dl=1');
    link.setAttribute('data-dl-open', '');
    words.appendChild(document.createTextNode('.'));
  }

  /* Whether the title *c* is coming soon, whoever asked for it: the server says so of its refs alone. */
  function askSoon(c) {
    c.soon = null;
    var ref = c.ref;
    var refs = [c.ref, c.openedAs, c.data && c.data.library_ref].filter(function (r, i, all) { return !!r && all.indexOf(r) === i; });
    get('/api/downloads?' + refs.map(function (r) { return 'soon=' + encodeURIComponent(r); }).join('&')).then(function (data) {
      c.soon = !!data && data.soon === true;
    }, function () { c.soon = false; }).then(function () {
      // Drawn already as it is unless it is not out yet, or was left blank till now.
      if (c === cur && (c.soon || root.querySelector('[data-ttl-asking]'))) redrawActions(ref);
    });
  }

  function downloadPart(actions, under) {
    var d = cur.data;
    var k = stateOf(cur.ref);
    var rec = !!cur.pickRef;
    var back = comesBack(d) || cur.cameBack;
    if (k.state === 'in_library' || cur.justAdded) {
      if (d.play && d.in_library && !holdingReady(cur)) actions.appendChild(playLink(d.play));
      else if (back) {
        actions.appendChild(statePill('dl-state--done ttl__asking', 'Ready', 'i-circle-check'));
        // Where it was left stands until Play takes Ready's place, so nothing under it moves twice.
        if (cur.keptPlace) under.appendChild(placeLine(cur.keptPlace));
      }
      else actions.appendChild(statePill('dl-state--done', 'Ready to watch', 'i-circle-check'));
      if (cur.addedNow && !back) under.appendChild(note('In your library. Added just now.', 'i-circle-check', 'ttl__note-ok'));
      return;
    }
    if (back && k.busy) {
      // Queued at once on the press.
      actions.appendChild(statePill('dl-state--queued', 'Queued', 'i-clock'));
      againNote(under, d);
      return;
    }
    var held = k.state === 'needs_attention';
    // The row may not list it yet, or ever, being somebody else's: the last poll said what it knew.
    var trouble = inFlight(k) ? troubleOf(cur) || (held ? k.trouble || { unknown: true } : null) : null;
    if (trouble) {
      // Nothing to press: a line of how it stands, where the in-progress states have a pill.
      var stuck = held || trouble.state === 'needs_attention';
      var status = statusLine(stuck ? trouble.fixing || window.MM.downloading.label.needs_attention : window.MM.downloading.label.finding_copy,
        stuck ? 'i-triangle-exclamation' : 'i-magnifying-glass', 'ttl__status--warn');
      status.setAttribute('role', 'status');
      status.setAttribute('tabindex', '-1');
      status.setAttribute('data-ttl-act', 'primary');
      under.appendChild(status);
      // Who mends it is not claimed before it is known.
      var why = !stuck || trouble.unknown ? '' : trouble.fixing ? trouble.attention || ''
        : fixOf(trouble) || 'It won’t finish until an admin sorts it out';
      // What Radarr or Sonarr says may end with its own full stop.
      followNote(under, why ? why.replace(/\.$/, '') + '. ' : '');
      if (rec && d.download && d.download.mail) under.appendChild(emailHint(d));
      return;
    }
    if (k.state === 'queued' && back) {
      actions.appendChild(statePill('dl-state--queued', 'Queued', 'i-clock'));
      againNote(under, d);
      return;
    }
    if (k.state === 'downloading' && back) {
      // The pill alone, as Queued was, so nothing under it moves; it fills as it comes in.
      var going = actions.appendChild(statePill('dl-state--downloading', k.pct >= 100 ? 'Almost ready' : 'Downloading ' + Math.max(1, k.pct || 0) + '%'));
      var fillBar = going.insertBefore(el('progress', 'dl-state__fill'), going.firstChild);
      fillBar.max = 100;
      fillBar.value = Math.max(1, k.pct || 0);
      fillBar.setAttribute('aria-label', 'Download progress');
      againNote(under, d);
      return;
    }
    if (k.state === 'queued') {
      if (cur.soon === undefined) askSoon(cur);
      var looked = lookedFor(cur, ['searching', 'stuck']);
      if (!looked && cur.soon) {
        var soon = statusLine('Not yet released. ' + (d.kind === 'movie' ? 'Radarr' : 'Sonarr') + ' downloads it when it comes out.', 'i-clock');
        soon.setAttribute('role', 'status');
        soon.setAttribute('tabindex', '-1');
        soon.setAttribute('data-ttl-act', 'primary');
        under.appendChild(soon);
        followNote(under, '');
        if (rec && d.download && d.download.mail) under.appendChild(emailHint(d));
        return;
      }
      if (!looked && cur.soon === null && !inGrace(k)) {
        // Queued would be the wrong word for a title not out yet; this holds the focus till it is
        // known, and the place of the pill that most often comes.
        var asking = actions.appendChild(el('span', 'skel skel--pill ttl__asking'));
        asking.setAttribute('tabindex', '-1');
        asking.setAttribute('data-ttl-act', 'primary');
        asking.setAttribute('data-ttl-asking', '');
        return;
      }
      actions.appendChild(looked ? statePill('dl-state--queued', withSeasons(window.MM.downloading.label.searching, d), 'i-magnifying-glass')
        : statePill('dl-state--queued', withSeasons('Queued', d), 'i-clock'));
      followNote(under, !looked ? 'Waiting for a download slot. '
        : looked.state === 'stuck' ? window.MMWatch.downloading.line(looked) + '. ' : '');
      if (rec && d.download && d.download.mail) under.appendChild(emailHint(d));
      return;
    }
    if (k.state === 'downloading') {
      var pct = k.pct || 0;
      // All of it is in and still in the queue: the import is all that is left.
      var importing = pct >= 100;
      var said = importing ? 'Importing' : 'Downloading ' + pct + '%';
      // One block across the row: the pill fills as it comes in, its figures under it.
      var box = actions.appendChild(el('div', 'dl-progress'));
      var pill = box.appendChild(statePill('dl-state--downloading', withSeasons(said, d), null, true));
      var bar = pill.insertBefore(el('progress', 'dl-state__fill'), pill.firstChild);
      bar.max = 100;
      bar.value = pct;
      bar.setAttribute('aria-label', 'Download progress');
      var line = box.appendChild(el('div', 'dl-progress__line'));
      line.appendChild(el('span', '', k.sizeDone && k.sizeTotal ? k.sizeDone + ' of ' + k.sizeTotal : ''));
      line.appendChild(el('span', '', importing ? '' : k.eta || ''));
      followNote(under, '');
      if (rec && d.download && d.download.mail) under.appendChild(emailHint(d));
      return;
    }
    if (!d.download) {
      if (!d.in_library) under.appendChild(statusLine('Not in your library', 'i-circle-info'));
      return;
    }
    var tv = d.kind !== 'movie';
    if (k.tracked || (tv && d.sonarr_tracked && !d.download_again)) {
      actions.appendChild(statePill('dl-state--done', 'Already added', 'i-circle-check'));
      return;
    }
    if (tv && allHeld(d)) {
      actions.appendChild(statePill('dl-state--done', 'All seasons ready to watch', 'i-circle-check'));
      return;
    }
    if (d.download.answered === false && !cur.arrQuiet) {
      // Asked again meanwhile (askLate): Download waits for what the Arr says.
      var wait = statusLine('Checking if it is asked for', 'i-clock');
      wait.setAttribute('role', 'status');
      wait.setAttribute('tabindex', '-1');
      wait.setAttribute('data-ttl-act', 'primary');
      under.appendChild(wait);
      return;
    }
    var dl = button(back ? 'btn btn--lg watch-btn--play ttl__download ttl__asking' : 'btn btn--lg btn--primary ttl__download', '', 'i-download');
    dl.setAttribute('data-ttl-act', 'primary');
    dl.appendChild(el('span', 'ttl__download-label'));
    if (k.busy) {
      dl.textContent = '';
      var spin = el('span', 'btn-spinner');
      spin.setAttribute('aria-hidden', 'true');
      dl.appendChild(spin);
      dl.appendChild(el('span', 'ttl__download-label', 'Adding…'));
      dl.setAttribute('aria-disabled', 'true');
    }
    dl.addEventListener('click', submitDownload);
    actions.appendChild(dl);
    if (!k.busy) labelDownload(dl, d);
    if (back && !k.busy && !k.error && d.kind === 'movie' && evictedNow(d)) under.appendChild(evictedLine(d.evicted));
    if (back && !k.busy && !k.error && tv && wholeShowEvicted(d)) {
      under.appendChild(statusLine(wholeShowLine(d), 'i-eject', 'ttl__evicted'));
    }
    if (d.draft && seasonPickable(d)) {
      // Which seasons are out is the page's to say.
      dl.setAttribute('aria-disabled', 'true');
      if (!cur.failed) dl.setAttribute('aria-busy', 'true');
    }
    if (d.download.answered === false && !k.error && !k.busy) {
      under.appendChild(statusLine('The downloader isn’t answering right now', 'i-circle-info'));
    }
    if (k.error) {
      var err = el('p', 'ttl__error');
      err.setAttribute('role', 'alert');
      err.appendChild(icon('i-circle-exclamation'));
      err.appendChild(el('span', '', k.error));
      if (!k.errorFinal) {
        var again = button('ttl__retry', 'Try again');
        again.setAttribute('data-ttl-act', 'retry');
        again.addEventListener('click', submitDownload);
        err.appendChild(again);
      }
      under.appendChild(err);
    }
  }

  /* A drawn page's Download whose seasons are not known yet waits for them, or for a try again. */
  function waitOnDownload() {
    var dl = byAct('primary');
    if (!dl || !cur.data.draft || !seasonPickable(cur.data)) return;
    if (cur.failed) dl.removeAttribute('aria-busy');
    else dl.setAttribute('aria-busy', 'true');
  }

  function labelDownload(dl, d) {
    var label = dl.querySelector('.ttl__download-label');
    if (!seasonPickable(d)) {
      label.textContent = comesBack(d) ? 'Download again' : 'Download';
      return;
    }
    var n = pickedSeasons(d).length;
    var every = comesBack(d) && n === allSeasons(d).filter(function (s) { return canPick(d, s); }).length;
    label.textContent = every ? 'Download again' : n ? 'Download ' + plural(n, 'season', 'seasons') : 'Pick seasons';
    if (n) dl.removeAttribute('aria-disabled'); else dl.setAttribute('aria-disabled', 'true');
  }

  /* For a pick being downloaded: whether it will be emailed, as the server says; when it
     will not, where to change that. */
  function emailHint(d) {
    var mail = d.download.mail;
    var what = d.kind === 'movie' ? 'the movie' : 'the show';
    if (mail === 'on') return note("You can close this — you’ll get an email when " + what + " is ready.", 'i-envelope');
    var p = el('p', 'ttl__note');
    p.appendChild(icon('i-envelope'));
    var words = p.appendChild(el('span', '', 'You can close this. '));
    var a = words.appendChild(el('a', '', mail === 'none' ? 'Add your email to hear when it’s ready.' : 'Turn on ready emails.'));
    a.setAttribute('href', core.settingsUrl);
    return p;
  }

  /* ── A show's seasons: the state of each, and asking for more ── */

  var ON_THE_WAY = { downloading: 1, needs_attention: 1, finding_copy: 1, queued: 1, asked: 1 };
  var REFUSED = { removed: 'Deleted', not_listed: 'Can’t be asked for yet', show_unmonitored: 'Downloads are off' };

  function held(s) { return s.status ? s.status === 'held' : !!s.in_library; }

  function comes(s) { return !!ON_THE_WAY[s.status] || (!!s.asked && (s.status === 'partly_held' || s.status === 'not_out')); }

  /* TMDB's day, which is of no time zone. */
  function airs(s) { return new Date(/^\d{4}-\d{2}-\d{2}$/.test(s.air_date || '') ? s.air_date + 'T12:00:00Z' : NaN); }

  /* Whether a season is still to come out; without its status, as TMDB has it. */
  function toCome(s) {
    if (s.status) return s.status === 'not_out';
    var at = airs(s).getTime();
    return isNaN(at) ? s.episode_count === 0 : at > Date.now();
  }

  function outOn(s) {
    var d = airs(s);
    if (isNaN(d.getTime()) || d.getTime() < Date.now()) return 'Not out yet';
    return 'Out ' + d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
  }

  /* What a season's chip says under its name, and the icon of it. */
  function seasonState(d, s) {
    var count = s.episode_count ? plural(s.episode_count, 'episode', 'episodes') : '';
    var no = REFUSED[s.refusal] || '';
    function lead(text, after) { return after ? text + ' · ' + after : text; }
    if (held(s)) return { name: 'held', icon: 'i-check', text: 'In library' };
    if (s.status === 'needs_attention') return { name: 'queued', icon: 'i-triangle-exclamation', text: window.MM.downloading.label.needs_attention };
    if (s.status === 'finding_copy') return { name: 'queued', icon: 'i-magnifying-glass', text: window.MM.downloading.label.finding_copy };
    var e = evictedSeason(d, s);
    if (e) {
      // On its way back it says each step once; a percent only from 1, once it is known.
      if (e.step === 'downloading' || s.status === 'downloading') {
        var pct = e.step === 'downloading' ? Math.max(1, e.pct || 1) : null;
        return { name: 'coming', icon: 'i-arrow-down', text: pct ? 'Downloading ' + pct + '%' : 'Downloading', pct: pct };
      }
      if (e.step === 'arriving') return { name: 'coming', icon: 'i-clock', text: 'Almost ready', pct: 100 };
      if (e.step === 'queued' || comes(s)) return { name: 'queued', icon: 'i-clock', text: 'Queued' };
      return { name: 'none', icon: 'i-check', text: 'Evicted', evicted: true };
    }
    if (s.status === 'downloading') return { name: 'coming', icon: 'i-arrow-down', text: 'Downloading' };
    if (s.status === 'queued') return { name: 'queued', icon: 'i-clock', text: 'Queued' };
    if (s.status === 'asked') return { name: 'queued', icon: 'i-clock', text: 'Asked for' };
    if (s.status === 'partly_held') {
      return { name: s.asked ? 'queued' : 'none', icon: s.asked ? 'i-clock' : no ? 'i-lock' : 'i-check',
        text: lead('Partly here', s.asked ? 'asked for' : no || (s.askable ? 'get the rest' : '')) };
    }
    if (s.status === 'not_out') {
      return { name: s.asked ? 'queued' : 'none', icon: s.asked ? 'i-clock' : no ? 'i-lock' : 'i-check', text: lead(outOn(s), s.asked ? 'asked for' : no) };
    }
    if (no) return { name: 'none', icon: 'i-lock', text: no };
    if (d.seasons_pending && !s.status) return { name: 'none', icon: 'i-check', text: 'Checking…' };
    if (!s.status && toCome(s)) return { name: 'none', icon: 'i-check', text: outOn(s) };
    return { name: 'none', icon: 'i-check', text: count || (s.status || canPick(d, s) ? '' : 'Not here') };
  }

  /* The seasons the section names: of a show in the library, those not wholly here, where they
     can be asked for or something is known of them; all of them where some were evicted, so
     that what is on disk stands beside what can come back. */
  function listed(d) {
    var every = !d.in_library || seasonsEvicted(d).length > 0 || cur.seasonsCameBack;
    return d.kind === 'movie' ? [] : allSeasons(d).filter(function (s) {
      return every || (!held(s) && (d.seasons_request || s.status));
    });
  }

  /* What the section is headed, and the link to it says. */
  function listedName(d) {
    if (!d.in_library || seasonsEvicted(d).length || cur.seasonsCameBack) return 'Seasons';
    return listed(d).every(function (s) { return d.seasons.indexOf(s) >= 0; }) ? 'Missing episodes' : 'More seasons';
  }

  function placeSeasons() {
    var wrap = listed(cur.data).length ? body.appendChild(seasonsSection(cur.data)) : null;
    // A show's episodes come first; the line of them says what there is below.
    linkSeasons(wrap);
  }

  /* On the line that says how many episodes a season has, so that no episode moves for it. */
  function linkSeasons(wrap) {
    var line = body.querySelector('.ttl__season:not(.is-gone) .ttl__season-line');
    if (!line) return;
    var link = line.querySelector('.ttl__season-more');
    if (!wrap) {
      if (link) link.remove();
      return;
    }
    if (!link) {
      link = button('ttl__season-more', '');
      link.setAttribute('data-ttl-act', 'to-seasons');
      link.addEventListener('click', function () {
        var sec = body.querySelector('.ttl__askseasons');
        sec.querySelector('#ttl-pick-label').focus({ preventScroll: true });
        root.scrollTo({ top: sheet.offsetTop + sec.offsetTop - bar.offsetHeight - 8, behavior: core.reduceMotion() ? 'auto' : 'smooth' });
      });
      line.querySelector('.ttl__season-facts').after(link);
      core.fadeIn(link);
    }
    link.textContent = listedName(cur.data);
  }

  function seasonsSection(d) {
    var wrap = el('section', 'ttl__askseasons season-pick');
    wrap.setAttribute('role', 'group');
    wrap.setAttribute('aria-labelledby', 'ttl-pick-label');
    var head = el('div', 'season-pick__head');
    var label = el('h3', 'ttl__sec-title');
    label.id = 'ttl-pick-label';
    label.setAttribute('tabindex', '-1');
    head.appendChild(label);
    var all = button('season-pick__all', 'Select all');
    all.setAttribute('data-ttl-act', 'pick-all');
    var none = button('season-pick__all season-pick__clear', 'Clear');
    none.setAttribute('data-ttl-act', 'pick-none');
    head.appendChild(all);
    head.appendChild(none);
    wrap.appendChild(head);
    wrap.appendChild(el('div', 'season-pick__list'));
    var foot = el('div', 'season-pick__foot');
    var words = el('div', 'season-pick__words');
    var summary = el('p', 'season-pick__summary');
    summary.setAttribute('aria-live', 'polite');
    words.appendChild(summary);
    hide(words.appendChild(el('p', 'season-pick__why')), true);
    foot.appendChild(words);
    var go = button('btn btn--lg watch-btn--grey season-pick__go');
    go.setAttribute('data-ttl-act', 'ask-seasons');
    go.addEventListener('click', function () { askSeasons(pickedSeasons(cur.data)); });
    foot.appendChild(go);
    wrap.appendChild(foot);
    wrap.appendChild(el('div', 'season-pick__out'));
    function setAll(on) {
      var now = cur.data;
      if (asking()) return;
      var picks = picksOf(now);
      allSeasons(now).forEach(function (s) { if (canPick(now, s)) picks[s.number] = on; });
      changedPicks();
    }
    all.addEventListener('click', function () { setAll(true); });
    none.addEventListener('click', function () { setAll(false); });
    fillSeasons(wrap, d, true);
    return wrap;
  }

  function asking() { return stateOf(cur.ref).busy || !!(cur.ask && cur.ask.busy); }

  function seasonChip(number) {
    var chip = el('button', 'season-chip');
    chip.type = 'button';
    chip.setAttribute('role', 'checkbox');
    chip.setAttribute('data-season', String(number));
    chip.setAttribute('data-ttl-act', 'season-' + number);
    var box = el('span', 'season-chip__box');
    box.setAttribute('aria-hidden', 'true');
    chip.appendChild(box);
    chip.appendChild(el('span', 'season-chip__name'));
    chip.appendChild(el('span', 'season-chip__sub'));
    chip.addEventListener('click', function () {
      var s = allSeasons(cur.data).filter(function (one) { return one.number === number; })[0];
      if (!s || !canPick(cur.data, s) || asking()) return;
      var picks = picksOf(cur.data);
      picks[number] = !picks[number];
      changedPicks();
    });
    return chip;
  }

  /* Picking changes the chips, the summary and the button's count in place. An
     error about the picks before goes, its space kept so nothing moves. */
  function changedPicks() {
    var wrap = root.querySelector('.ttl__askseasons');
    var d = cur.data;
    var under = root.querySelector('[data-ttl-part="under"]');
    var actions = root.querySelector('[data-ttl-part="actions"]');
    if (!wrap || !under || !actions) return;
    var changed = false;
    // What a tick takes away or brings, in the line above and under the chips, slides what is below.
    slideUnder(actions, under, function () {
      changed = fillSeasons(wrap, d, false);
      var line = under.querySelector('.ttl__evicted > span');
      if (changed && line && d.kind !== 'movie' && wholeShowEvicted(d)) line.textContent = wholeShowLine(d);
    }, true);
    if (!changed) return;
    var dl = root.querySelector('.ttl__download');
    if (dl && offersDownload(d)) labelDownload(dl, d);
    stateOf(cur.ref).error = null;
    var err = root.querySelector('[data-ttl-part="under"] .ttl__error');
    if (err) err.setAttribute('inert', '');
    if (cur.ask && cur.ask.bad) {
      var out = wrap.querySelector('.season-pick__out > p');
      if (out) out.setAttribute('inert', '');
      cur.ask = null;
    }
  }

  /* The section as the title on show now is, changed in place. Says whether a tick changed. */
  function fillSeasons(wrap, d, first) {
    var seasons = listed(d);
    var list = wrap.querySelector('.season-pick__list');
    var picks = picksOf(d);
    var changed = false;
    var old = toArray(list.children);
    if (old.length !== seasons.length || old.some(function (chip, i) { return chip.getAttribute('data-season') !== String(seasons[i].number); })) {
      // Those that stay are kept, so that they can slide to their places and keep the focus.
      old = seasons.map(function (s) {
        var kept = old.filter(function (chip) { return chip.getAttribute('data-season') === String(s.number); })[0];
        return kept || seasonChip(s.number);
      });
      toArray(list.children).forEach(function (chip) { if (old.indexOf(chip) < 0) chip.remove(); });
      old.forEach(function (chip, i) {
        if (list.children[i] === chip) return;
        list.insertBefore(chip, list.children[i] || null);
        if (!first) core.fadeIn(chip);
      });
    }
    var name = wrap.querySelector('#ttl-pick-label');
    if (name.textContent !== listedName(d)) name.textContent = listedName(d);
    seasons.forEach(function (s, i) {
      var chip = old[i];
      var pick = canPick(d, s);
      var state = seasonState(d, s);
      var on = held(s) || (pick && picks[s.number]) ? 'true' : 'false';
      if (chip.getAttribute('aria-checked') !== on) changed = true;
      chip.setAttribute('aria-checked', on);
      if (pick) {
        chip.removeAttribute('aria-disabled');
        chip.removeAttribute('tabindex');
      } else {
        chip.setAttribute('aria-disabled', 'true');
        chip.setAttribute('tabindex', '-1');
      }
      chip.setAttribute('data-state', pick ? 'pick' : state.name);
      var glyph = pick ? 'i-check' : state.icon;
      if (chip.getAttribute('data-icon') !== glyph) {
        chip.setAttribute('data-icon', glyph);
        var box = chip.querySelector('.season-chip__box');
        box.textContent = '';
        box.appendChild(icon(glyph));
      }
      var trouble = s.status === 'needs_attention' ? troubleOf(cur) : null;
      if (trouble && fixOf(trouble)) chip.setAttribute('title', fixOf(trouble));
      else chip.removeAttribute('title');
      chip.querySelector('.season-chip__name').textContent = seasonName(s);
      chip.classList.toggle('is-evicted', !!state.evicted);
      chip.classList.toggle('is-filling', !!state.pct);
      if (state.pct) chip.style.setProperty('--got', String(state.pct / 100));
      else chip.style.removeProperty('--got');
      var sub = chip.querySelector('.season-chip__sub');
      var said = trouble && trouble.fixing ? 'Fixing' : state.text;
      if (sub.textContent !== said || !!sub.querySelector('.ico') !== !!state.evicted) {
        sub.textContent = '';
        if (state.evicted) sub.appendChild(icon('i-eject'));
        sub.appendChild(document.createTextNode(said));
        // A percent that moves on is counted, not faded in again.
        if (!first && !(state.pct && /^Downloading/.test(sub.getAttribute('data-was') || ''))) core.fadeIn(sub);
      }
      sub.setAttribute('data-was', said);
      // Its two lines are read as one name otherwise: "Season 1 8 episodes".
      chip.setAttribute('aria-label', seasonName(s) + (said ? ', ' + said : ''));
    });
    if (d.seasons_pending) wrap.classList.add('has-wait'); // their room is kept once the states are there
    var open = seasons.filter(function (s) { return canPick(d, s); });
    var all = wrap.querySelector('[data-ttl-act="pick-all"]');
    var none = wrap.querySelector('[data-ttl-act="pick-none"]');
    var ticked = open.filter(function (s) { return picks[s.number]; }).length;
    hide(all, open.length < 2);
    hide(none, open.length < 2);
    // Each is lit only while it has something to do.
    all.setAttribute('aria-disabled', String(ticked === open.length));
    none.setAttribute('aria-disabled', String(ticked === 0));
    fillSummary(wrap, d, seasons, open);
    fillAsk(wrap, d, open);
    // Nothing to say and nothing to press: its room goes too, unless more is to come.
    hide(wrap.querySelector('.season-pick__foot'), !wrap.querySelector('.season-pick__summary').textContent &&
      wrap.querySelector('.season-pick__go').hidden && wrap.querySelector('.season-pick__why').hidden &&
      !wrap.classList.contains('has-ask') && !wrap.classList.contains('has-starts'));
    return changed;
  }

  function fillSummary(wrap, d, seasons, open) {
    var summary = wrap.querySelector('.season-pick__summary');
    var parts = [];
    function part(n, after) { if (n) parts.push([plural(n, 'season', 'seasons'), after]); }
    var picked = allSeasons(d).filter(function (s) { return pickedSeasons(d).indexOf(s.number) >= 0; });
    var later = picked.filter(toCome).length;
    var when = later === 1 ? ' when it is out' : ' when they are out';
    part(picked.length - later, ' will be downloaded');
    if (later && later < picked.length) parts.push([later + ' more', when]);
    else part(later, ' will be downloaded' + when);
    // Seasons brought back are said by the button alone.
    if (picked.length && picked.every(function (s) { return evictedSeason(d, s); })) parts = [];
    var also = picked.length ? startsToo(d, picked) : '';
    wrap.classList.toggle('has-starts', (d.also_starts || []).length > 0); // its room is kept
    if (also) parts.push([also, '']);
    // What is to be asked for stands alone beside its button, so that ticking adds no line.
    if (!parts.length || offersDownload(d)) {
      part(seasons.filter(held).length, ' in library');
      // Those on their way back say so on their chips and the button.
      // A show with nothing on disk has no button of the seasons' own to say it.
      var back = wayBack(d);
      part(seasons.filter(function (s) {
        var gone = evictedSeason(d, s);
        return !(back && gone) && (comes(s) || (!!gone && gone.step !== 'evicted'));
      }).length, ' on the way');
    }
    var said = parts.map(function (p) { return p.join(''); }).join(' · ') || (open.length && !picked.length ? 'No seasons picked' : '');
    if (summary.textContent !== said) {
      summary.textContent = parts.length ? '' : said;
      parts.forEach(function (p, i) {
        if (i) summary.appendChild(document.createTextNode(' · '));
        summary.appendChild(el('strong', '', p[0]));
        summary.appendChild(document.createTextNode(p[1]));
      });
    }
    var why = wrap.querySelector('.season-pick__why');
    var told = whyNot(d, seasons);
    if (why.textContent !== told) {
      why.textContent = told;
      hide(why, !told);
      core.fadeIn(why);
    }
  }

  /* The seasons that start with those *picked* of a show whose downloads are off. */
  function startsToo(d, picked) {
    var others = (d.also_starts || []).filter(function (n) { return picked.every(function (s) { return s.number !== n; }); });
    if (!others.length) return '';
    if (others.length > 2) return others.length + ' other seasons start too';
    return others.map(function (n) {
      var s = allSeasons(d).filter(function (x) { return x.number === n; })[0];
      return s ? seasonName(s) : n === 0 ? 'Specials' : 'Season ' + n;
    }).join(' and ') + (others.length === 1 && others[0] ? ' starts too' : ' start too');
  }

  /* Why seasons that are not here cannot be asked for. */
  function whyNot(d, seasons) {
    var has = {};
    seasons.forEach(function (s) { if (s.refusal) has[s.refusal] = true; });
    return [
      has.removed && 'Only an admin can bring back a deleted season.',
      has.not_listed && 'A season that isn’t listed for download yet can be asked for once it is.',
      has.show_unmonitored && (isAdmin ? 'Downloads are off for this show, and turning them on would also start a season that was deleted.'
        : 'Downloads are off for this show, and turning them on would also start other seasons. Ask an admin.'),
      unknown(d) && 'Can’t tell what else can be asked for right now.'
    ].filter(Boolean).join(' ');
  }

  /* A season that is not here, and nobody could say whether it is wanted. */
  function unknown(d) {
    return !!d.seasons_request && !offersDownload(d) && allSeasons(d).some(function (s) { return s.status === null && !s.in_library; }) &&
      (!d.seasons_pending || cur.pendingAsks >= PENDING_ASKS || !!(cur.ask && cur.ask.checks));
  }

  function fillAsk(wrap, d, open) {
    var go = wrap.querySelector('.season-pick__go');
    var ask = cur.ask || {};
    var lost = unknown(d) && !open.length;
    var n = pickedSeasons(d).length;
    // Seasons brought back: the button says their way back, Queued at once on the press.
    var way = ask.busy && ask.back ? { state: 'queued', text: 'Queued' } : !ask.busy && !n ? wayBack(d) : null;
    // Its room is kept, so that nothing moves when it comes or goes.
    var shown = !offersDownload(d) && (open.length > 0 || lost || !!ask.busy || !!way || !!cur.seasonsCameBack);
    if (shown || (d.seasons_pending && (d.more_seasons || []).length)) wrap.classList.add('has-ask');
    if (!shown && document.activeElement === go) wrap.querySelector('#ttl-pick-label').focus({ preventScroll: true });
    if (shown && go.hidden && wrap.isConnected) core.fadeIn(go);
    hide(go, !shown);
    var label = way ? way.text : ask.checks ? 'Checking…' : ask.busy ? 'Adding…' : lost ? 'Check again' : n ? 'Download ' + plural(n, 'season', 'seasons') : 'Pick seasons';
    go.classList.toggle('is-queued', !!way && way.state === 'queued');
    go.classList.toggle('is-downloading', !!way && way.state === 'downloading');
    // White once there is something to press, as Play is.
    go.classList.toggle('watch-btn--play', !way && n > 0 && !ask.busy);
    go.classList.toggle('watch-btn--grey', !(!way && n > 0 && !ask.busy));
    if (way && way.pct) go.style.setProperty('--got', String(way.pct / 100));
    else go.style.removeProperty('--got');
    if (go.textContent !== label) {
      go.textContent = '';
      if (way) go.appendChild(el('span', 'season-pick__fill')).setAttribute('aria-hidden', 'true');
      if (way && way.state === 'queued') go.appendChild(icon('i-clock'));
      else if (ask.busy) go.appendChild(el('span', 'btn-spinner')).setAttribute('aria-hidden', 'true');
      else if (!way) go.appendChild(icon(lost ? 'i-rotate-right' : 'i-download'));
      go.appendChild(document.createTextNode(label));
    }
    if (way || ask.busy || (!n && !lost)) go.setAttribute('aria-disabled', 'true'); else go.removeAttribute('aria-disabled');
    var out = wrap.querySelector('.season-pick__out');
    var said = out.firstElementChild;
    if (!ask.text) {
      // While more is asked for its room is kept, so that nothing moves twice.
      if (said && ask.busy) said.setAttribute('inert', '');
      else if (said && !said.hasAttribute('inert')) said.remove();
      return;
    }
    if (said && cur.ask === out.said) return;
    out.said = cur.ask;
    out.textContent = '';
    var line = out.appendChild(el('p', ask.bad ? 'ttl__error' : 'ttl__note ttl__note-ok'));
    line.appendChild(icon(ask.bad ? 'i-circle-exclamation' : 'i-circle-check'));
    line.appendChild(el('span', '', ask.text));
    if (ask.failed && ask.failed.length && !ask.final) {
      var again = button('ttl__retry', 'Try again');
      again.setAttribute('data-ttl-act', 'ask-again');
      again.addEventListener('click', function () {
        askSeasons(ask.failed);
        restoreFocus('ask-seasons');
      });
      line.appendChild(again);
    }
    core.fadeIn(line);
  }

  /* Of a show in the library, its evicted seasons on their way back, together: Queued, or
     Downloading with the percent they have come to; null when none is. */
  function wayBack(d) {
    if (!d.in_library) return null; // a show with nothing on disk says it at the top
    var going = allSeasons(d).filter(function (s) { return evictedSeason(d, s); }).map(function (s) { return seasonState(d, s); })
      .filter(function (st) { return st.text === 'Queued' || st.name === 'coming'; });
    if (!going.length) return null;
    var pcts = going.filter(function (st) { return st.pct; }).map(function (st) { return st.pct; });
    if (pcts.length) {
      var pct = Math.max(1, Math.round(pcts.reduce(function (a, b) { return a + b; }, 0) / pcts.length));
      return { state: 'downloading', pct: pct, text: pct >= 100 ? 'Almost ready' : 'Downloading ' + pct + '%' };
    }
    return going.some(function (st) { return st.name === 'coming'; }) ? { state: 'downloading', text: 'Downloading' } : { state: 'queued', text: 'Queued' };
  }

  /* *within*: what stands below is slid by the caller. */
  function drawSeasons(within) {
    if (!isOpen || !cur || !cur.data) return;
    var wrap = body.querySelector('.ttl__askseasons');
    var key = focusKey();
    var label = wrap && document.activeElement === wrap.querySelector('#ttl-pick-label');
    var before = wrap || body.querySelector('.ttl__seasonsec');
    if (!before) return;
    (within ? function (node, change) { change(); } : slideBelow)(before, function () {
      if (!listed(cur.data).length) {
        if (wrap) wrap.remove();
        wrap = null;
      } else if (wrap) {
        fillSeasons(wrap, cur.data, false);
      } else {
        before.after(seasonsSection(cur.data));
        wrap = before.nextElementSibling;
        core.fadeIn(wrap);
      }
      linkSeasons(wrap);
    });
    if ((key && !byAct(key)) || (label && !wrap)) (wrap ? wrap.querySelector('#ttl-pick-label') : titleEl).focus({ preventScroll: true });
    else if (key && focusKey() !== key) restoreFocus(key);
  }

  /* What stands below slides as the section grows or shrinks, and once the section is out of
     sight above, stays where it is. */
  function slideBelow(wrap, change) {
    var next = wrap.nextElementSibling;
    if (next && next.getBoundingClientRect().top < root.getBoundingClientRect().top) {
      holdStill(function () { return next; }, change);
      return;
    }
    var slide = slideOf(partsBelow(wrap.previousElementSibling));
    change();
    slide();
  }

  /* What stands below *node*, of the seasons each part. */
  function partsBelow(node) {
    return followers(node).reduce(function (out, n) {
      if (!n.classList.contains('ttl__askseasons')) return out.concat(n);
      return out.concat(toArray(n.querySelectorAll('.season-pick__head, .season-chip, .season-pick__summary, .season-pick__why, .season-pick__go, .season-pick__out')));
    }, []).filter(function (n) { return n.getClientRects().length; });
  }

  /* As core.flip, but a season that comes into another row, and would cross the rest, eases in there. */
  function slideOf(nodes) {
    var was = seasonRows();
    var moves = nodes.map(function (n) { return core.flip([n]); });
    return function () {
      var now = seasonRows();
      nodes.forEach(function (n, i) {
        var number = n.getAttribute('data-season');
        if (number !== null && was[number] !== now[number]) core.fadeIn(n); else moves[i]();
      });
    };
  }

  /* The row each season stands in, by its number. */
  function seasonRows() {
    var tops = [];
    var rows = {};
    toArray(body.querySelectorAll('.season-chip')).forEach(function (chip) {
      if (tops.indexOf(chip.offsetTop) < 0) tops.push(chip.offsetTop);
      rows[chip.getAttribute('data-season')] = tops.indexOf(chip.offsetTop);
    });
    return rows;
  }

  /* An answer may come below the edge of what is in view. */
  function reveal(line) {
    if (line) line.scrollIntoView({ block: 'nearest', behavior: core.reduceMotion() ? 'auto' : 'smooth' });
  }

  /* Ask for seasons of a show that Sonarr has, or that the library holds. */
  function askSeasons(numbers) {
    var c = cur;
    var d = c.data;
    if (asking()) return;
    if (!numbers.length) {
      if (!unknown(d)) return;
      c.pendingAsks = 0;
      c.ask = { busy: true, checks: Date.now() };
      statusEl.textContent = '';
      drawSeasons();
      readSeasons(c);
      return;
    }
    var req = d.seasons_request;
    var url = req && safePath(req.url);
    if (!url) return;
    var back = numbers.every(function (n) { return evictedSeason(d, { number: n }); });
    c.ask = { busy: true, back: back };
    c.asks++;
    drawSeasons();
    MM.api.post(url, Object.assign({}, req.body, { search_seasons: numbers })).then(function (r) {
      var ok = r || {};
      tookSeasons(c, numbers, ok.seasons, back ? queuedAgain(d.title || c.title, d) : ok.message || plural(numbers.length, 'season', 'seasons') + ' asked for.', true, false, back);
    }, function (err) {
      if (err && err.data && err.data.duplicate) {
        // The same request is on its way, or was taken a moment ago: the title says what of it.
        c.asks++;
        var told = c.ask = { busy: false, text: 'Already being asked for.', twice: numbers };
        if (c !== cur || !isOpen) return;
        statusEl.textContent = told.text;
        drawSeasons();
        c.pendingAsks = 0;
        readSeasons(c);
        setTimeout(function () {
          if (c !== cur || !isOpen || c.ask !== told) return;
          told.late = true;
          readSeasons(c);
        }, LATER_MS);
        return;
      }
      var said = err && err.data && err.data.seasons;
      tookSeasons(c, numbers, said, failedAsking(err), false, refusedOutright(err));
    });
  }

  /* Why seasons were not asked for: a viewer is not told which service failed. */
  function failedAsking(err) {
    var why = err && err.status === 0 ? 'No answer came.' : core.viewerRefusal(err) || MM.api.messageOf(err, '');
    return 'Couldn’t add those.' + (why ? ' ' + why : '');
  }

  /* The Arr refused the request itself, or the server answered 4xx (a 429 aside): asking the same
     again would be refused again. */
  function refusedOutright(err) {
    if (!err) return false;
    if (err.data && err.data.retry === false) return true;
    return err.status >= 400 && err.status < 500 && err.status !== 429;
  }

  /* What came of asking for *numbers*: each season's own result, or, without one, *ok* for all.
     *final*: the refusal would come again, so it is not offered again. */
  function tookSeasons(c, numbers, results, text, ok, final, back) {
    var got = results || numbers.map(function (n) { return { number: n, result: ok ? 'asked' : 'failed' }; });
    var failed = [];
    var refused = false;
    c.asks++;
    got.forEach(function (one) {
      var s = allSeasons(c.data).filter(function (x) { return x.number === one.number; })[0];
      if (one.result === 'failed' || one.result === 'unrecorded') failed.push(one.number);
      else if (REFUSED[one.result]) refused = true;
      if (!s || one.result === 'failed') return;
      s.askable = false;
      if (c.picks) c.picks[one.number] = false;
      if (one.result === 'held') s.status = 'held';
      else if (REFUSED[one.result]) s.refusal = one.result;
      else takenSeason(s);
    });
    var unnoted = got.some(function (one) { return one.result === 'unrecorded'; });
    c.ask = { busy: false, text: text, bad: !ok || failed.length > 0 || refused, failed: failed, unnoted: unnoted, final: !!final };
    if (back && !c.ask.bad) {
      // Brought back: the toast says so, and the button and the chips say each step.
      core.toast(text, core.queuedAgainOpts(c.data && c.data.download && c.data.download.mail));
      c.ask.text = '';
      c.wayBack = numbers;
    }
    if (c !== cur || !isOpen) {
      if (c.ask.text) core.toast(text, c.ask.bad ? undefined : { variant: 'success' });
      return;
    }
    statusEl.textContent = text;
    drawSeasons();
    var out = body.querySelector('.season-pick__out');
    if (c.ask.bad && out) reveal(out.firstElementChild);
    c.pendingAsks = 0;
    readSeasons(c);
  }

  function takenSeason(s) {
    s.asked = true;
    s.askable = false;
    if (s.status !== 'partly_held' && s.status !== 'not_out') s.status = 'asked';
  }

  /* States known stay while Sonarr's are still to come. */
  function keepStates(was, data) {
    if (!data.seasons_pending) return;
    var old = {};
    was.forEach(function (s) { old[s.number] = s; });
    allSeasons(data).forEach(function (s) {
      var o = old[s.number];
      if (o && o.status && s.status !== 'held') ['status', 'asked', 'askable', 'refusal'].forEach(function (key) { s[key] = o[key]; });
    });
  }

  /* Read the title again for its seasons' states alone; the rest of it stays as it is. */
  function readSeasons(c) {
    clearTimeout(seasonTimer);
    var ref = c.ref;
    var asks = c.asks;
    var checks = c.ask && c.ask.checks;
    function ended(then) {
      var left = checks ? checks + CHECK_MS - Date.now() : 0;
      function end() {
        var still = checks && c.ask && c.ask.checks === checks; // else something was asked for since
        if (still) c.ask = null;
        if (c !== cur || !isOpen || c.ref !== ref) return;
        then();
        if (still) sayChecked(c);
      }
      if (left > 0) setTimeout(end, left); else end();
    }
    get(apiUrl(ref)).then(function (data) {
      if (c === cur && isOpen && checks && data.seasons_pending && c.pendingAsks < PENDING_ASKS) takeSeasons(c, data);
      else ended(function () { if (asks !== c.asks) scheduleSeasons(); else takeSeasons(c, data); });
    }).catch(function () {
      if (c.ask && c.ask.late) c.ask = null;
      ended(function () { drawSeasons(); scheduleSeasons(); });
    });
  }

  function sayChecked(c) {
    var n = allSeasons(c.data).filter(function (s) { return canPick(c.data, s); }).length;
    statusEl.textContent = unknown(c.data) ? 'Still can’t tell what can be asked for.'
      : n ? plural(n, 'season', 'seasons') + ' can be asked for.' : 'Nothing more can be asked for.';
  }

  function takeSeasons(c, data) {
    var d = c.data;
    function again() {
      if (c.ask && c.ask.checks) c.ask = null;
      refresh();
    }
    if (data.library_ref && data.library_ref !== c.ref) { again(); return; }
    function same(a, b) {
      return (a || []).map(function (s) { return s.number; }).join() === (b || []).map(function (s) { return s.number; }).join();
    }
    if (d.in_library && !same(d.seasons, data.seasons)) { again(); return; }
    keepStates(allSeasons(d), data);
    if (d.in_library) {
      d.seasons.forEach(function (s) {
        var fresh = numbered(data, s.number);
        ['status', 'asked', 'askable', 'refusal'].forEach(function (key) { s[key] = fresh[key]; });
      });
    } else {
      d.seasons = data.seasons;
      d.sonarr_tracked = data.sonarr_tracked;
    }
    d.more_seasons = data.more_seasons;
    d.seasons_pending = data.seasons_pending;
    d.seasons_request = data.seasons_request;
    d.also_starts = data.also_starts;
    d.evicted_seasons = data.evicted_seasons;
    noteSeasonsBack(c);
    if (!d.in_library && takeDownload(c.ref, downloadOf(data))) {
      redrawActions(c.ref);
      schedulePoll(POLL_MS);
    }
    noteTaken(c);
    drawSeasons();
    scheduleSeasons();
  }

  /* What failed may have reached Sonarr all the same: then that is what is said. */
  function noteTaken(c) {
    var ask = c.ask;
    // The other request came to nothing.
    if (ask && ask.late && !allSeasons(c.data).some(function (s) { return ask.twice.indexOf(s.number) >= 0 && (comes(s) || held(s)); })) c.ask = null;
    if (!ask || ask.unnoted || !ask.failed || !ask.failed.length) return;
    function names(list) { return list.map(seasonName).join(', '); }
    var failed = allSeasons(c.data).filter(function (s) { return ask.failed.indexOf(s.number) >= 0; });
    var taken = failed.filter(function (s) { return comes(s) || held(s); });
    if (!taken.length) return;
    var not = failed.filter(function (s) { return taken.indexOf(s) < 0; });
    var text = names(taken) + (taken.length === 1 ? ' is' : ' are') + ' asked for.' +
      (not.length ? ' Couldn’t add ' + names(not) + '.' : '');
    if (text === ask.text) return;
    c.ask = { busy: false, text: text, bad: not.length > 0, failed: ask.failed, final: ask.final };
    statusEl.textContent = text;
  }

  /* Read again soon while the states are still to come, and now and then while one moves or nobody could tell. */
  function scheduleSeasons() {
    clearTimeout(seasonTimer);
    var c = cur;
    if (!isOpen || !c || !c.data || c.data.kind === 'movie' || document.hidden) return;
    var wait = 0;
    if (c.data.seasons_pending) {
      if (c.pendingAsks < PENDING_ASKS) wait = PENDING_MS;
    } else if (wayBack(c.data) || c.wayBack) {
      wait = POLL_MS; // the chips and the button follow it as it comes
    } else if (unknown(c.data) || allSeasons(c.data).some(function (s) { return !!ON_THE_WAY[s.status] && s.status !== 'asked'; })) {
      wait = POLL_SLOW_MS;
    }
    if (!wait) return;
    seasonTimer = setTimeout(function () {
      if (c !== cur || !isOpen) return;
      c.pendingAsks++;
      readSeasons(c);
    }, wait);
  }

  function submitDownload() {
    var c = cur;
    var d = c && c.data;
    if (!d || !d.download || !d.download.request) return;
    if (d.draft && seasonPickable(d)) return; // which of them are out is not known yet
    var k = stateOf(c.ref);
    if (k.busy || k.state) return;
    var req = d.download.request;
    var url = safePath(req.url);
    if (!url) return;
    var payload = req.body && Object.assign({}, req.body);
    var ticked = [];
    if (seasonPickable(d)) {
      ticked = pickedSeasons(d);
      if (!ticked.length) return;
      // A pick with all ticked that can be is asked for as the whole show, with what is still to be announced.
      if (req.body || d.seasons.some(function (s) { return canPick(d, s) && ticked.indexOf(s.number) < 0; })) {
        payload = Object.assign({}, payload);
        payload.monitored_seasons = ticked.concat(d.seasons.filter(function (s) { return s.in_library; }).map(function (s) { return s.number; }));
        payload.search_seasons = ticked;
      }
    }
    var ref = c.ref;
    var title = d.title || c.title;
    k.busy = true;
    k.error = null;
    c.asks++;
    redrawActions(ref);
    MM.api.post(url, payload).then(function (r) {
      k.busy = false;
      k.state = 'queued';
      k.pct = null;
      k.sentAt = Date.now();
      fire(ref, 'queued', null);
      var each = r && r.seasons;
      c.asks++;
      // A show with every season evicted says Ready, then Play, once they are all back, as a film does.
      if (d.kind !== 'movie' && comesBack(d)) c.wholeBack = true;
      if (each && each.length) {
        tookSeasons(c, ticked, each, comesBack(d) ? queuedAgain(title, d) : r.message || title + ' is queued.', true, false, comesBack(d));
      } else {
        if (comesBack(d)) core.toastQueuedAgain(title, d.download && d.download.mail);
        else core.toast(title + ' is queued.', { variant: 'success' });
        (d.seasons || []).forEach(function (s) { if (ticked.indexOf(s.number) >= 0) takenSeason(s); });
      }
      redrawActions(ref);
      if (cur && cur.ref === ref && isOpen) {
        cur.movedAt = Date.now();
        schedulePoll(POLL_MS);
        if (cur.pickRef) askNotify(cur);
        else if (ticked.length) readSeasons(cur);
      }
    }).catch(function (err) {
      var each = err && err.data && err.data.seasons;
      if (each) {
        // The show is there, and each season has its own answer.
        k.busy = false;
        k.tracked = true;
        redrawActions(ref);
        tookSeasons(c, ticked, each, MM.api.messageOf(err, 'That didn’t work.'), false, refusedOutright(err));
        return;
      }
      // 409: the Arr already has it, so trying again can only fail again. The
      // title asked for again says whether it is queued, coming in or in the
      // library. A movie's panel stays busy until it answers; a show is already
      // in Sonarr whatever of it is downloaded, and says so meanwhile.
      if (err && err.status === 409) {
        var movie = d.kind === 'movie';
        core.toast(MM.api.messageOf(err, title + ' has already been added.'));
        if (!movie) {
          k.busy = false;
          k.tracked = true;
          redrawActions(ref);
        }
        settleExisting(ref, k);
        return;
      }
      k.busy = false;
      if (err && err.data && err.data.duplicate) {
        core.toast(title + ' is already being added.');
        redrawActions(ref);
        askAgain(c).then(function () { redrawActions(ref); }).catch(function () {});
        return;
      }
      // A viewer is not told which service failed.
      var why = err && err.status === 0 ? 'No answer came.' : core.viewerRefusal(err) || MM.api.messageOf(err, 'Something went wrong.');
      k.error = 'Couldn’t add ' + title + '. ' + why;
      // The Arr refused the request itself: the same press would be refused again.
      k.errorFinal = refusedOutright(err);
      redrawActions(ref);
      if (c === cur && isOpen) reveal(root.querySelector('[data-ttl-part="under"] .ttl__error'));
    });
  }

  /* Whether an accepted download of a pick will be emailed to this person is
     the title's own reply to say; until it does, nothing is promised. */
  function askNotify(c) {
    var ref = c.ref;
    var asks = c.asks;
    get(apiUrl(ref)).then(function (data) {
      if (c !== cur || !isOpen || c.ref !== ref) return;
      if (data.kind !== 'movie' && asks === c.asks) takeSeasons(c, data);
      if (!data.download || !data.download.mail) return;
      c.data.download.mail = data.download.mail;
      redrawActions(ref);
    }).catch(function () {});
  }

  /* A title the Arr already has: what its reply says is the title's state, on
     the panel and on every card of it. */
  function settleExisting(ref, k) {
    var c = cur;
    var asks = c && c.asks;
    get(apiUrl(ref)).then(function (data) {
      k.busy = false;
      if (c && c === cur && asks !== c.asks) takeDownload(ref, downloadOf(data));
      else takeReply(ref, data);
      // The Arr has it yet lists nothing: pressing Download again can only 409 again.
      k.tracked = !k.state;
      redrawActions(ref);
      if (!cur || cur.ref !== ref || !isOpen) return;
      if (data.library_ref) refresh();
      else {
        cur.movedAt = Date.now();
        schedulePoll(POLL_MS);
      }
    }).catch(function () {
      k.busy = false;
      k.tracked = true;
      redrawActions(ref);
      if (cur && cur.ref === ref) schedulePoll(POLL_SLOW_MS);
    });
  }

  /* Swap the actions and the line under them for the title's current state,
     in place: the state takes the button's spot at the button's size. */
  function redrawActions(ref) {
    if (!isOpen || !cur || cur.ref !== ref || !cur.data) return;
    var actions = root.querySelector('[data-ttl-part="actions"]');
    var under = root.querySelector('[data-ttl-part="under"]');
    if (!actions || !under) return;
    var key = focusKey();
    var before = actions.querySelector('[data-ttl-act="primary"]');
    var lines = toArray(under.children).map(function (n) { return n.className.split(' ')[0]; });
    var room = under.offsetHeight;
    slideUnder(actions, under, function () {
      actions.textContent = '';
      var drawn = el('div');
      fillActions(actions, drawn);
      keepFading(under, drawn);
      hide(under, !under.children.length);
      drawSeasons(true);
    });
    kindEl.textContent = kindLabel(cur.data);
    // From Ready the facts of an evicted film say it is on disk, as the kind line does.
    if (cur.facts && cur.facts.evicted && cur.factsGone !== evictedNow(cur.data)) renderFacts(false);
    paintBack();
    // One state takes the place of another at once: a fade would leave the spot empty between them.
    var after = actions.querySelector('[data-ttl-act="primary"]');
    if (after && !before) core.fadeIn(after);
    var opened = under.offsetHeight > room;
    toArray(under.children).forEach(function (n) {
      if (lines.indexOf(n.className.split(' ')[0]) >= 0) return;
      n.classList.toggle('is-after-room', opened);
      core.fadeIn(n);
    });
    restoreFocus(key);
  }

  /* The lines *drawn* take the place of those under the actions; a line that is still easing in and
     is drawn the same again stays as it is, since taking it out and putting it back would start its fade over. */
  function keepFading(under, drawn) {
    var old = toArray(under.children).filter(function (n) {
      return n.getAnimations && n.getAnimations().some(function (a) { return a.animationName === 'fade-in' && a.playState !== 'finished'; });
    });
    var keep = toArray(drawn.children).map(function (n) {
      var same = old.filter(function (o) { return o.className.replace(' is-after-room', '').replace(' fade-in', '') === n.className && o.textContent === n.textContent; })[0];
      if (same) old.splice(old.indexOf(same), 1);
      return same || n;
    });
    toArray(under.children).forEach(function (n) { if (keep.indexOf(n) < 0) n.remove(); });
    keep.forEach(function (n, i) { if (under.children[i] !== n) under.insertBefore(n, under.children[i] || null); });
  }

  /* What stands below the actions slides in one motion as the line under them comes or goes, and once
     they are out of sight above, what is in view stays where it is. */
  function slideUnder(actions, under, change, whole) {
    // *whole*: the seasons section moves as one, when nothing inside it moves but what it holds at its foot.
    var below = whole ? followers(under).filter(function (n) { return n.getClientRects().length; }) : partsBelow(under);
    var top = root.getBoundingClientRect().top;
    if (actions.getBoundingClientRect().bottom < top) {
      var seen = below.filter(function (n) { return n.getBoundingClientRect().bottom > top; })[0];
      if (seen) {
        holdStill(function () { return seen.isConnected ? seen : null; }, change);
        return;
      }
    }
    var slide = slideOf(below);
    change();
    slide();
  }

  /* ── Download progress ── */

  function pollable() {
    if (!cur || !cur.data || !isOpen) return false;
    // Back from an eviction: asked again until the library lists it, for Play.
    if (cur.cameBack && !cur.data.in_library) return true;
    if (!cur.data.download) return false;
    var k = stateOf(cur.ref);
    return inFlight(k) || k.tracked;
  }

  function stopPolling() {
    clearTimeout(pollTimer);
    pollTimer = null;
  }

  function schedulePoll(delay) {
    stopPolling();
    if (!pollable() || document.hidden) return;
    if (!cur.movedAt) cur.movedAt = Date.now();
    pollTimer = setTimeout(poll, inFlight(stateOf(cur.ref)) || cur.cameBack ? delay : POLL_SLOW_MS);
  }

  /* Every 5 s while the download moves, every 30 s once it has sat still
     for two minutes. */
  function nextPoll() {
    return Date.now() - cur.movedAt < POLL_BACKOFF_AFTER_MS ? POLL_MS : POLL_SLOW_MS;
  }

  /* The Arr no longer queues the download: ask the title again, whose reply
     says whether the Arr still holds it. */
  function recheck(c) {
    var k = stateOf(c.ref);
    if (k.state !== 'queued' || inGrace(k)) return;
    if (c.checkedAt && Date.now() - c.checkedAt < RECHECK_MS) return;
    c.checkedAt = Date.now();
    askAgain(c).catch(function () {});
  }

  /* The open title's first answer came before the Arr's: what it knows of the download comes
     on one more, unless a Download pressed meanwhile has said more. Begun again when the title
     comes back, as one left meanwhile asks no more. */
  function askLate(c, n, run) {
    n = n || 0;
    run = run || (c.askedLate = (c.askedLate || 0) + 1);
    var ref = c.ref;
    var k = stateOf(ref);
    var sent = k.sentAt;
    var unpressed = function () { return k.sentAt === sent; };
    var next = function (data) {
      if (run !== c.askedLate || (data && !(data.download && data.download.answered === false))) return;
      if (n + 1 < ARR_LATE_ASKS) return askLate(c, n + 1, run);
      // Given up on: Download is offered, and pressing it says what fails.
      if (c !== cur || !isOpen || c.ref !== ref || !unpressed()) return;
      c.arrQuiet = true;
      redrawActions(ref);
    };
    setTimeout(function () {
      if (run !== c.askedLate || c !== cur || !isOpen || c.ref !== ref || !unpressed()) return;
      askAgain(c, unpressed).then(next, function () { next(); });
    }, ARR_LATE_MS * Math.pow(2, n));
  }

  /* Ask the open title again and show what its reply says, if *still* (when given) holds. */
  function askAgain(c, still) {
    var ref = c.ref;
    var asks = c.asks;
    var marks = c.marksAsked;
    return get(apiUrl(ref)).then(function (data) {
      if (c !== cur || !isOpen || c.ref !== ref || asks !== c.asks || marks !== c.marksAsked || (still && !still())) return;
      var waited = !!c.data && !!c.data.download && c.data.download.answered === false && !!data.download && data.download.answered !== false;
      var moved = takeReply(ref, data);
      if (moved || waited) {
        c.movedAt = Date.now();
        redrawActions(ref);
        if (data.library_ref) refresh();
      }
      return data;
    });
  }

  function poll() {
    pollTimer = null;
    if (!pollable()) return;
    var c = cur;
    var ref = c.ref;
    // An evicted title's own reply says its step and percent, and when it is back.
    if (!inFlight(stateOf(ref)) || comesBack(c.data) || c.cameBack) {
      // Already in the Arr with no download to follow: the title may yet be
      // queued there, or removed from it.
      askAgain(c).then(function () {
        if (c === cur && c.ref === ref) schedulePoll(POLL_MS);
      }, function (err) { pollFailed(err, c, ref); });
      return;
    }
    var dl = c.data.download;
    var url = '/api/download/status?service=' + encodeURIComponent(dl.service) +
      '&tmdb_id=' + encodeURIComponent(dl.tmdb_id);
    MM.api.get(url).then(function (r) {
      var k = stateOf(ref);
      var was = k.state + ':' + k.pct;
      var said = function () { return k.sizeDone + k.sizeTotal + k.eta + JSON.stringify(k.trouble || null); };
      var sizes = said();
      // 'unknown' is an Arr that did not answer: no news, so nothing changes.
      if (r.state === 'ready') {
        k.state = 'in_library';
        k.pct = null;
      } else if (r.state === 'downloading' || r.state === 'almost_ready') {
        k.state = 'downloading';
        k.pct = r.state === 'almost_ready' ? 100 : wholePct(r.progress || 0);
        k.sizeDone = r.size_done || '';
        k.sizeTotal = r.size_total || '';
        k.eta = r.eta || '';
      } else if (r.state === 'queued' || r.state === 'searching') {
        k.state = 'queued';
        k.pct = null;
      } else if (r.state === 'needs_attention') {
        k.state = 'needs_attention';
        k.pct = null;
        k.trouble = { state: r.state, fixing: r.fixing || '', retrying: !!r.retrying, attention: r.attention || '', attention_hint: r.attention_hint || '' };
      }
      if (k.state + ':' + k.pct !== was) {
        if (c === cur) c.movedAt = Date.now();
        fire(ref, k.state, k.pct);
        if (k.state === 'in_library' && c === cur) {
          c.justAdded = true;
          c.addedNow = !!k.sentAt;
          redrawActions(ref);
          refresh();
        } else {
          redrawActions(ref);
        }
      } else if (said() !== sizes) redrawActions(ref);
      if (c !== cur || c.ref !== ref) return;
      if (r.state === 'searching') recheck(c);
      schedulePoll(r.state === 'unknown' ? POLL_SLOW_MS : nextPoll());
    }).catch(function (err) { pollFailed(err, c, ref); });
  }

  function pollFailed(err, c, ref) {
    if (err && (err.status === 401 || err.status === 403)) return;
    if (c === cur && c.ref === ref) schedulePoll(POLL_SLOW_MS);
  }

  document.addEventListener('visibilitychange', function () {
    if (document.hidden) stopPolling();
    else if (pollable()) schedulePoll(0);
    scheduleSeasons();
  });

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
    b.addEventListener('click', function (e) {
      if (e.detail > 1) return; // the rest of a double click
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
    trailerLeftAt = Date.now();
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

  /* ── Share (admins, Recommended picks) ── */

  /* The button is drawn from cur.shareState, so a redraw mid-share (a poll)
     keeps it as it was. */
  function shareButton() {
    if (!isAdmin || !cur.recId) return null;
    var st = cur.shareState;
    var b = button('btn btn--lg watch-btn--grey ttl__share');
    b.setAttribute('data-ttl-act', 'share');
    // The longest label, laid out unseen beside the icon, holds the button's width in
    // every state; the icon and the label sit centred together inside it.
    b.setAttribute('data-widest', 'Sharing…');
    var group = el('span', 'ttl__share-group');
    group.appendChild(icon(st === 'copied' ? 'i-check' : 'i-share-nodes'));
    group.appendChild(el('span', 'ttl__share-label', st === 'busy' ? 'Sharing…' : st === 'copied' ? 'Copied' : 'Share'));
    b.appendChild(group);
    if (st === 'busy') b.setAttribute('aria-disabled', 'true');
    b.addEventListener('click', share);
    return b;
  }

  function setShare(c, st) {
    c.shareState = st;
    if (c !== cur || !isOpen) return;
    if (st) statusEl.textContent = st === 'copied' ? 'Link copied.' : '';
    var b = root.querySelector('[data-ttl-act="share"]');
    var fresh = shareButton();
    if (b && fresh) {
      var focused = document.activeElement === b;
      b.replaceWith(fresh);
      if (focused) fresh.focus({ preventScroll: true });
    }
  }

  function share() {
    var c = cur;
    if (!c || c.shareState === 'busy') return;
    clearTimeout(c.shareTimer);
    var stale = c.shareMsg || c.shareUrl;
    c.shareMsg = null;
    c.shareUrl = null;
    setShare(c, 'busy');
    if (stale) redrawActions(c.ref);
    MM.api.post('/api/recommended/' + encodeURIComponent(c.recId) + '/share-token').then(function (data) {
      var url = data && data.share_url;
      if (!url) throw new Error('no link');
      var copy = navigator.clipboard && navigator.clipboard.writeText
        ? navigator.clipboard.writeText(url) : Promise.reject(new Error('no clipboard'));
      return copy.then(function () {
        setShare(c, 'copied');
        c.shareTimer = setTimeout(function () { setShare(c, null); }, COPIED_MS);
      }, function () {
        c.shareUrl = url;
        setShare(c, null);
        redrawActions(c.ref);
        if (c !== cur) return;
        var field = root.querySelector('.ttl-share__input');
        if (field) { field.focus({ preventScroll: true }); field.select(); }
      });
    }).catch(function (err) {
      var status = err && err.status;
      c.shareMsg = status === 422 ? "This pick can’t be shared: it has no TMDB id."
        : status === 503 ? 'Set the public address in Settings before sharing links.'
        : "Couldn’t make a share link. Try again.";
      setShare(c, null);
      redrawActions(c.ref);
      if (c === cur && isOpen) statusEl.textContent = c.shareMsg;
    });
  }

  function shareField(url) {
    var wrap = el('div', 'ttl-share');
    var label = el('label', 'ttl-share__label', 'Copy this link');
    label.setAttribute('for', 'ttl-share-url');
    var input = el('input', 'inp ttl-share__input');
    input.id = 'ttl-share-url';
    input.type = 'text';
    input.readOnly = true;
    input.value = url;
    input.setAttribute('data-ttl-act', 'share-field');
    input.addEventListener('focus', function () { input.select(); });
    wrap.appendChild(label);
    wrap.appendChild(input);
    return wrap;
  }

  /* ── Seasons and episodes (library shows) ── */

  /* The episode Play plays, unless it has been seen: the show then starts over. */
  function isNext(e) {
    var play = cur.data && cur.data.play;
    return !!play && play.href === e.href && !e.watched;
  }

  /* *node* says an episode's facts, each one kept whole. */
  function episodeFacts(node, e) {
    var facts = [];
    if (e.minutes) facts.push(dur(e.minutes));
    // A date alone is read as UTC midnight, the day before west of it.
    var at = e.aired ? new Date(e.aired + 'T12:00:00') : null;
    var said = at ? day(at) : '';
    if (said) facts.push(at > Date.now() ? 'Airs ' + said : said);
    if (e.state === 'in_progress' && e.minutes_left) facts.push(dur(e.minutes_left) + ' left');
    node.textContent = '';
    facts.forEach(function (fact, i) {
      if (i) node.appendChild(document.createTextNode(' '));
      node.appendChild(el('span', 'watch-ep__fact', fact));
    });
    return node;
  }

  function episodeRow(e) {
    var next = isNext(e);
    var begun = e.state === 'in_progress';
    var name = e.title || 'Episode ' + e.number;
    var li = el('li', 'watch-eprow');
    var a = el('a', 'watch-ep' + (begun ? ' watch-ep--in-progress' : '') + (next ? ' watch-ep--next' : ''));
    a.setAttribute('href', safePath(e.href) || '#');
    a.appendChild(el('span', 'watch-ep__num', String(e.number)));
    var thumb = el('span', 'watch-ep__thumb');
    thumb.appendChild(icon('i-film', 'watch-ep__noart'));
    var src = safePath(e.thumb_url);
    if (src) {
      var img = el('img');
      img.alt = '';
      img.loading = 'lazy';
      img.setAttribute('src', src);
      img.setAttribute('data-broken-on-error', '');
      thumb.appendChild(img);
    }
    var play = el('span', 'watch-ep__play');
    play.appendChild(icon('i-play'));
    thumb.appendChild(play);
    if (begun && e.progress_pct) {
      var bar = el('progress', 'watch-bar');
      bar.max = 100;
      bar.value = e.progress_pct;
      bar.setAttribute('aria-hidden', 'true');
      thumb.appendChild(bar);
    }
    a.appendChild(thumb);
    var text = el('span', 'watch-ep__text');
    if (next || begun) {
      text.appendChild(el('span', 'watch-ep__state watch-ep__state--active',
        next ? (begun ? 'Continue' : 'Next up') : 'In progress'));
      text.appendChild(el('span', 'sr-only', ', '));
    }
    text.appendChild(el('span', 'watch-ep__title', name));
    text.appendChild(episodeFacts(el('span', 'watch-ep__meta'), e));
    a.appendChild(text);
    li.appendChild(a);
    core.rowWatched(li, !!e.watched);
    describe(li, e);
    var mark = episodeMark(e);
    if (mark) li.appendChild(mark);
    li.drawnAs = rowSig(e);
    return li;
  }

  /* All a row shows of episode *e* but its mark and where it leads, which a season's own answer
     tells apart from the show's. */
  function rowSig(e) {
    return JSON.stringify(e, function (k, v) { return k === 'watched' || k === 'href' ? undefined : v; }) + isNext(e);
  }

  /* How many of *list*'s rows what is on screen needs: down to the last in sight, or to the one
     with the focus. */
  function rowsNeeded(list) {
    var rows = list.children;
    var bottom = root.getBoundingClientRect().bottom;
    var lo = 0;
    var hi = rows.length;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (rows[mid].getBoundingClientRect().top < bottom) lo = mid + 1;
      else hi = mid;
    }
    var focus = document.activeElement && list.contains(document.activeElement) && document.activeElement.closest('.watch-eprow');
    return Math.max(lo, focus ? toArray(rows).indexOf(focus) + 1 : 0);
  }

  /* Put what episode *e* is about into its row. */
  function describe(li, e) {
    var a = li.querySelector('.watch-ep');
    if (!e.summary || a.querySelector('.watch-ep__about')) return null;
    // The link's description, not a part of its name.
    var about = el('span', 'watch-ep__about ttl-clamp', e.summary);
    about.id = 'ttl-ep-' + (++seq);
    about.setAttribute('aria-hidden', 'true');
    a.setAttribute('aria-describedby', about.id);
    a.appendChild(about);
    a.after(moreButton('watch-ep__more', about, li, e.title || 'Episode ' + e.number, 'ep-' + e.number));
    return about;
  }

  /* Opens the rest of *text* by a press: *holder* is open meanwhile, and again when it is drawn
     anew as *key*. */
  function moreButton(cls, text, holder, name, key) {
    var c = cur;
    var b = button('ttl-more ' + cls, 'More');
    b.setAttribute('aria-controls', text.id);
    b.setAttribute('data-ttl-act', 'more-' + key);
    function show() {
      var open = !!c.opened[key];
      holder.classList.toggle('is-open', open);
      b.textContent = open ? 'Less' : 'More';
      b.setAttribute('aria-label', (open ? 'Less' : 'More') + ' about ' + name);
      b.setAttribute('aria-expanded', open ? 'true' : 'false');
    }
    b.addEventListener('click', function () {
      c.opened[key] = !c.opened[key];
      show();
    });
    show();
    return b;
  }

  /* Which texts in *within* (a node, or a list of them) are cut off, and how high each is in full,
     for it to ease open. */
  function fitNow(within) {
    [].concat(within).reduce(function (all, n) {
      return all.concat(toArray(n.querySelectorAll('.ttl-clamp')));
    }, []).map(function (text) {
      return [text, text.scrollHeight, parseFloat(getComputedStyle(text).lineHeight)];
    }).forEach(function (one) {
      one[0].style.setProperty('--full', one[1] + 'px');
      one[0].parentNode.classList.toggle('is-long', one[1] > 2 * one[2] + 2);
    });
  }

  /* *within*: the texts new to a panel already fitted, which are all that are fitted then. */
  function fitTexts(panel, within) {
    if (typeof ResizeObserver !== 'function') return;
    function fit() { fitNow(panel); }
    var width = panel.offsetWidth;
    fitNow(within || panel);
    // A text open from the start, as under the mark just pressed, is drawn open.
    panel.classList.add('is-still');
    if (panel.fitter) { // looked at again, it tells of the panel as it stands now
      panel.fitter.unobserve(panel);
      panel.fitter.observe(panel);
      return;
    }
    panel.fitter = new ResizeObserver(function () {
      requestAnimationFrame(function () { panel.classList.remove('is-still'); });
      if (panel.offsetWidth === width) return; // a text opening, not the screen
      width = panel.offsetWidth;
      requestAnimationFrame(fit);
    });
    panel.fitter.observe(panel);
  }

  /* A season's rows are drawn this many at a time: a season up to that whole, and a longer one's
     rest as the list's end nears the screen or the focus nears its last rows. A longer one lets go
     of the rows this far out of sight, those above leaving their room, and draws them again as
     they near it: rows kept on the page by the thousand would hold up every change to it. */
  var ROWS_AT_ONCE = 100;
  var ROWS_NEAR = 10;
  var ROWS_NEAR_PX = 1500;
  var ROWS_KEPT_PX = 3000;
  // No row is shorter than this: a list drawn afresh draws as many as fit the window before its first frame.
  var ROW_LEAST_PX = 48;

  /* *at*: the rows to draw at once, as the list's place() told them when it is drawn anew.
     *soon*: only the rows the window can show are drawn now, the rest once it is on screen. */
  function episodeList(episodes, label, at, soon) {
    var ol = el('ol', 'watch-episodes');
    ol.setAttribute('aria-label', label);
    var whole = episodes.length <= ROWS_AT_ONCE || typeof IntersectionObserver !== 'function';
    if (at && at.key !== episodes[0].key) at = null; // another season's
    var first = whole || !at ? 0 : Math.min(at.from, episodes.length - 1); // the first row drawn
    var drawn = first; // and the one after the last
    var pad = first ? at.pad : 0; // the room the rows above leave
    function row(i) {
      var li = episodeRow(episodes[i]);
      if (!whole) {
        // Those still to come are counted all the same.
        li.setAttribute('aria-posinset', String(i + 1));
        li.setAttribute('aria-setsize', String(episodes.length));
      }
      return li;
    }
    function more(n) {
      var to = Math.min(episodes.length, drawn + n);
      var fresh = [];
      for (; drawn < to; drawn++) fresh.push(ol.appendChild(row(drawn)));
      return fresh;
    }
    var n = whole ? episodes.length : Math.max(ROWS_AT_ONCE, (at ? at.to : 0) - first);
    var upTo = first + n;
    more(soon ? Math.min(n, Math.ceil(window.innerHeight / ROW_LEAST_PX)) : n);
    if (drawn < upTo) {
      afterPaint(function () {
        if (!ol.isConnected) return;
        var fresh = more(upTo - drawn);
        if (fresh.length && typeof ResizeObserver === 'function') fitNow(fresh);
        if (!whole) watch();
      });
    }
    if (whole) return ol;
    if (pad) ol.style.paddingTop = pad + 'px';
    /* Where the list stands: the rows drawn down to the last in sight, and the room above them. */
    ol.place = function () { return { key: episodes[0].key, from: first, to: first + rowsNeeded(ol), pad: pad }; };
    /* Takes *told*, the same episodes as now told, if it is (true): a row drawn is drawn anew only
       where it shows something else, and follows its mark where only that has changed. */
    ol.renew = function (told) {
      if (told.length !== episodes.length || told.some(function (e, i) { return e.key !== episodes[i].key; })) return false;
      episodes = told;
      ol.inert = false;
      ol.removeAttribute('aria-busy');
      var redrawn = [];
      toArray(ol.children).forEach(function (li, i) {
        var e = episodes[first + i];
        var b = li.querySelector('.mk-ep');
        var kept = b && cur.keptMarks && cur.keptMarks[b.getAttribute('data-ttl-act')] === b;
        if (li.drawnAs !== rowSig(e) || (b && !kept && (b.getAttribute('aria-pressed') === 'true') !== !!e.watched)) {
          var fresh = row(first + i);
          li.replaceWith(fresh);
          redrawn.push(fresh);
          return;
        }
        li.querySelector('.watch-ep').setAttribute('href', safePath(e.href) || '#');
        core.rowWatched(li, !!e.watched);
        if (kept) markAgain(b.getAttribute('data-ttl-act'), b.getAttribute('data-mark-toggle'), e.watched);
      });
      if (redrawn.length && typeof ResizeObserver === 'function') fitNow(redrawn);
      return true;
    };
    function shown() { return ol.isConnected && !ol.closest('.is-gone'); }
    /* A row let go of with the focus in it leaves the focus with the list, which gives it back
       once the row is drawn again, unless it has gone elsewhere meanwhile. */
    var held = null; // { at: the row's place, n: which of its controls had it }
    function hold(gone) {
      var a = document.activeElement;
      var li = a && ol.contains(a) && a.closest('.watch-eprow');
      if (!li || gone.indexOf(li) < 0) return;
      held = { at: Number(li.getAttribute('aria-posinset')), n: toArray(li.querySelectorAll('a, button')).indexOf(a) };
      ol.tabIndex = -1;
      ol.style.outline = 'none'; // a stand-in, not a stop of its own
      ol.focus({ preventScroll: true });
    }
    function giveBack() {
      if (!held) return;
      if (document.activeElement !== ol) {
        held = null;
        return;
      }
      var li = ol.querySelector('[aria-posinset="' + held.at + '"]');
      var to = li && li.querySelectorAll('a, button')[Math.max(0, held.n)];
      if (!to) return;
      held = null;
      to.focus({ preventScroll: true });
    }
    /* Tab from the list holding the focus goes to the rows on screen, not to its first drawn,
       screens away: forward to the first, back to the last. */
    ol.addEventListener('keydown', function (e) {
      if (e.key !== 'Tab' || e.target !== ol || e.altKey || e.ctrlKey || e.metaKey) return;
      var view = root.getBoundingClientRect();
      // Not under the bar that stays at the top on a phone.
      var top = view.top + (parseFloat(getComputedStyle(root).scrollPaddingTop) || 0);
      var seen = toArray(ol.children).filter(function (li) {
        var r = li.getBoundingClientRect();
        return r.top >= top && r.bottom <= view.bottom;
      });
      var li = seen[e.shiftKey ? seen.length - 1 : 0];
      var stops = li ? toArray(li.querySelectorAll('a, button')).filter(function (n) { return n.getClientRects().length; }) : [];
      if (!stops.length) return;
      e.preventDefault();
      held = null;
      stops[e.shiftKey ? stops.length - 1 : 0].focus({ preventScroll: true });
    });
    function drop(gone) {
      hold(gone);
      gone.forEach(function (li) { li.remove(); });
    }
    /* Lets go of the rows further out of sight than ROWS_KEPT_PX above (*above*) or below. */
    function letGo(above) {
      var view = root.getBoundingClientRect();
      var rows = toArray(ol.children);
      var n = 0;
      if (above) {
        while (n < rows.length - 1 && rows[n].getBoundingClientRect().bottom < view.top - ROWS_KEPT_PX) n++;
        if (!n) return;
        pad += rows[n].getBoundingClientRect().top - rows[0].getBoundingClientRect().top;
        drop(rows.slice(0, n));
        first += n;
        ol.style.paddingTop = pad + 'px';
        return;
      }
      n = rows.length;
      while (n > 1 && rows[n - 1].getBoundingClientRect().top > view.bottom + ROWS_KEPT_PX) n--;
      drop(rows.slice(n));
      drawn = first + n;
    }
    var near = new IntersectionObserver(function (seen) {
      if (seen.some(function (one) { return one.isIntersecting; })) grow();
    }, { root: root, rootMargin: '0px 0px ' + ROWS_NEAR_PX + 'px 0px' });
    /* The first row come within reach of the screen from above, or below its top as by a jump:
       an engine may tell a scroll frames late, and the rows there are wanted at once. */
    var head = new IntersectionObserver(function (seen) {
      if (seen.some(function (one) { return one.isIntersecting; })) lookUp();
    }, { root: root, rootMargin: ROWS_NEAR_PX + 'px 0px 1000000px 0px' });
    function watch() {
      near.disconnect();
      if (drawn < episodes.length) near.observe(ol.lastElementChild);
      head.disconnect();
      if (first) head.observe(ol.firstElementChild);
    }
    function grow() {
      near.disconnect();
      if (!shown()) return;
      if (ol.inert) { // another season loads: looked at again once it has come, or has failed
        setTimeout(watch, 500);
        return;
      }
      var fresh = more(ROWS_AT_ONCE);
      if (typeof ResizeObserver === 'function') fitNow(fresh);
      giveBack();
      letGo(true);
      watch();
    }
    /* The rows let go of above drawn again, those on screen staying where they stand; true if
       any were. */
    function back() {
      if (!first || !shown() || ol.inert) return false;
      var anchor = ol.firstElementChild;
      var was = anchor.getBoundingClientRect().top;
      var from = Math.max(0, first - ROWS_AT_ONCE);
      var fresh = [];
      for (var i = from; i < first; i++) {
        var li = row(i);
        anchor.before(li);
        fresh.push(li);
      }
      first = from;
      if (typeof ResizeObserver === 'function') fitNow(fresh);
      pad = first ? Math.max(0, pad - (anchor.getBoundingClientRect().top - fresh[0].getBoundingClientRect().top)) : 0;
      ol.style.paddingTop = pad ? pad + 'px' : '';
      var moved = anchor.getBoundingClientRect().top - was;
      if (moved) root.scrollTop += moved;
      giveBack();
      letGo(false);
      watch();
      return true;
    }
    /* A drawn row's height with the gap after it, on average. */
    function rowHeight() {
      var rows = ol.children;
      return (rows[rows.length - 1].getBoundingClientRect().bottom - rows[0].getBoundingClientRect().top) / rows.length;
    }
    /* Scrolled far into the room of the rows let go of above, as by the scroll bar: the rows
       there, as near as their height tells, are drawn at once in place of those drawn. */
    function jump() {
      if (!shown() || ol.inert) return false;
      var rows = ol.children;
      var tall = rowHeight();
      var into = root.getBoundingClientRect().top - ol.getBoundingClientRect().top;
      var from = Math.max(0, Math.min(first - 1, Math.floor(into / tall) - ROWS_NEAR));
      drop(toArray(rows));
      first = drawn = from;
      pad = from * tall;
      ol.style.paddingTop = pad ? pad + 'px' : '';
      var fresh = more(ROWS_AT_ONCE);
      if (typeof ResizeObserver === 'function') fitNow(fresh);
      giveBack();
      watch();
      return true;
    }
    var looking = false;
    function lookUp() {
      looking = false;
      if (!ol.isConnected) {
        root.removeEventListener('scroll', onScroll);
        head.disconnect();
        return;
      }
      if (!first) return;
      var top = ol.firstElementChild.getBoundingClientRect().top;
      var view = root.getBoundingClientRect();
      // Rows one draw back reaches are drawn back, those drawn staying where they stand, however
      // far a scroll a slow engine tells late has gone; only further does the list start afresh.
      var far = top - view.top > ROWS_AT_ONCE * rowHeight();
      if (far ? jump() : top > view.top - ROWS_NEAR_PX && back()) onScroll();
    }
    function onScroll() {
      if (looking) return;
      looking = true;
      requestAnimationFrame(lookUp);
    }
    root.addEventListener('scroll', onScroll, { passive: true });
    ol.addEventListener('focusin', function (e) {
      var li = e.target.closest('.watch-eprow');
      var at = li ? Number(li.getAttribute('aria-posinset')) : 0;
      if (!at) return;
      if (drawn - at < ROWS_NEAR && drawn < episodes.length) grow();
      else if (at - 1 - first < ROWS_NEAR) back();
    });
    watch();
    return ol;
  }

  /* The season on show: what is said of it, and its episodes. *was*: the panel on show, which
     stays with its list where that takes these episodes. *soon*: as episodeList takes it. */
  function seasonPanel(s, episodes, at, was, soon) {
    var about = (cur.picked && cur.pickedAbout) || s || {};
    var name = s ? seasonName(s) : 'Season';
    var list = was && was.querySelector('.watch-episodes');
    var panel = el('div', 'ttl__season');
    var box = el('div', 'ttl__season-about');
    var line = el('div', 'ttl__season-line');
    line.appendChild(el('p', 'ttl__season-facts', seasonFacts(about, episodes)));
    var mark = seasonMark(s, episodes.length);
    if (mark) line.appendChild(mark);
    box.appendChild(line);
    sayOfSeason(box, about, name);
    if (list && list.renew && list.renew(episodes)) {
      was.classList.remove('is-waiting');
      toArray(was.children).forEach(function (n) { if (n !== list) n.remove(); });
      list.before(box);
      return was;
    }
    panel.appendChild(box);
    panel.appendChild(episodeList(episodes, name + ' episodes', at, soon));
    return panel;
  }

  function seasonFacts(about, episodes) {
    var facts = [plural(episodes.length, 'episode', 'episodes')];
    if (about.year) facts.unshift(String(about.year));
    return facts.join(' · ');
  }

  function sayOfSeason(box, about, name) {
    if (!about.summary || about.summary === cur.data.overview || box.querySelector('.ttl__season-text')) return null;
    var text = el('p', 'ttl__season-text ttl-clamp', about.summary);
    text.id = 'ttl-season-' + (++seq);
    box.appendChild(text);
    box.appendChild(moreButton('', text, box, name, 'season'));
    return text;
  }

  /* ── Words that come after their season ── */

  function askWords(c) {
    var n = c.season;
    if (!(c.picked ? c.pickedAbout : c.data).words_pending || (c.words && c.words.number === n)) return;
    var w = c.words = { number: n };
    get(apiUrl(c.ref) + '/season/' + encodeURIComponent(n) + '?words=1', c.ctrl).then(function (data) {
      betweenPresses(function () {
        if (c.words !== w) return;
        c.words = null;
        if (c === cur && isOpen && c.data && c.season === n) takeWords(c, data);
      });
    }, function () { if (c.words === w) c.words = null; });
  }

  /* Run *fn* now, or once what is being pressed has been let go of and has answered. A press
     whose end never comes, such as one that opened a menu, is waited for 3 s. */
  function betweenPresses(fn, waited) {
    waited = waited || 0;
    if (!pressing || waited >= 3000) { fn(); return; }
    setTimeout(function () { betweenPresses(fn, waited + 100); }, 100);
  }

  var pressing = false;
  document.addEventListener('pointerdown', function () { pressing = true; }, true);
  ['pointerup', 'pointercancel'].forEach(function (type) {
    document.addEventListener(type, function () { pressing = false; }, true);
  });

  /* The words into the rows on show, which make room for them: what is pointed at or has the
     focus stays where it is, and the rest slides. What was seen is as held: a mark may have
     been made since the words were asked for. */
  function takeWords(c, data) {
    var s = numbered(c.data, c.season);
    if (!s) return;
    var episodes = c.picked || c.data.episodes || [];
    var about = c.picked ? c.pickedAbout : s;
    var told = {};
    (data.episodes || []).forEach(function (e) { told[e.key] = e; });
    episodes.forEach(function (e) {
      var t = told[e.key] || {};
      e.summary = t.summary || e.summary;
      e.aired = t.aired || e.aired;
    });
    about.summary = data.summary || about.summary;
    about.year = data.year || about.year;
    delete (c.picked ? c.pickedAbout : c.data).words_pending;
    var sec = body.querySelector('.ttl__seasonsec');
    var panel = sec && sec.querySelector('.ttl__season');
    if (!panel) return;
    var rows = toArray(panel.querySelectorAll('.watch-eprow'));
    var still = keptStill(sec, rows);
    var others = toArray(body.children).concat(toArray(sec.children), toArray(panel.children));
    var slide = core.flip(rows.concat(others.filter(function (n) { return n !== sec && n !== panel && !n.contains(rows[0]); })));
    function say() {
      var box = panel.querySelector('.ttl__season-about');
      box.querySelector('.ttl__season-facts').textContent = seasonFacts(about, episodes);
      var fresh = [sayOfSeason(box, about, seasonName(s))];
      rows.forEach(function (li, i) {
        var e = episodes[li.hasAttribute('aria-posinset') ? li.getAttribute('aria-posinset') - 1 : i];
        episodeFacts(li.querySelector('.watch-ep__meta'), e);
        fresh.push(describe(li, e));
        li.drawnAs = rowSig(e);
      });
      if (typeof ResizeObserver === 'function') fitNow(panel);
      fresh.filter(Boolean).forEach(function (text) {
        core.fadeIn(text);
        core.fadeIn(panel.querySelector('[aria-controls="' + text.id + '"]'));
      });
    }
    if (still) holdStill(function () { return still; }, say);
    else say();
    slide();
  }

  /* What of the seasons must not move: what the pointer is on, what has the focus, or, with their
     top out of sight, the first row to be seen. */
  function keptStill(sec, rows) {
    function stays(node) { return node && sec.contains(node) && (node.closest('.watch-eprow') || node.closest('button')); }
    var at = stays(toArray(sec.querySelectorAll(':hover')).pop()) || stays(document.activeElement);
    if (at) return at;
    var top = root.getBoundingClientRect().top;
    if (!rows.length || rows[0].getBoundingClientRect().top >= top) return null;
    return rows.filter(function (li) { return li.getBoundingClientRect().bottom > top; })[0] || sec.nextElementSibling;
  }

  function episodeSkels(n) {
    var box = el('div', 'ttl-epskels');
    box.setAttribute('aria-hidden', 'true');
    for (var i = 0; i < n; i++) {
      var row = el('div', 'ttl-epskel');
      row.appendChild(skel('ttl-epskel__thumb'));
      var lines = el('div', 'ttl-skel-lines');
      ['38%', '22%', '94%', '70%'].forEach(function (w) { lines.appendChild(skel('skel--line', w)); });
      row.appendChild(lines);
      box.appendChild(row);
    }
    return box;
  }

  /* While another season loads, rows still to come stand over those of the one on show, which
     takes no press unseen. */
  function seasonWaits(panel, on) {
    var list = panel.querySelector('.watch-episodes');
    var about = panel.querySelector('.ttl__season-about');
    list.setAttribute('aria-busy', on ? 'true' : 'false');
    list.inert = about.inert = on;
    panel.classList.toggle('is-waiting', on);
    toArray(panel.querySelectorAll('.ttl__season-wait')).forEach(function (n) { n.remove(); });
    if (!on) return;
    var head = el('div', 'ttl__season-wait ttl-aboutskel ttl-skel-lines');
    head.setAttribute('aria-hidden', 'true');
    ['130px'].concat(about.querySelector('.ttl__season-text') ? ['100%', '84%'] : []).forEach(function (w) {
      head.appendChild(skel('skel--line', w));
    });
    panel.appendChild(head);
    var rows = episodeSkels(6);
    rows.classList.add('ttl__season-wait');
    panel.appendChild(rows);
  }

  /* *season* eases in, and once in is let be: else a row the list draws again, or that comes to
     be among its first, would ease in anew, off its place as the list measures it. */
  function arriving(season) {
    season.classList.add('is-arriving');
    function end(e) {
      if (e.animationName !== 'ttl-ep-in') return;
      var easing = season.getAnimations && season.getAnimations({ subtree: true }).some(function (a) {
        return a.animationName === 'ttl-ep-in';
      });
      if (easing) return;
      season.classList.remove('is-arriving');
      season.removeEventListener('animationend', end);
      season.removeEventListener('animationcancel', end);
    }
    season.addEventListener('animationend', end);
    season.addEventListener('animationcancel', end);
  }

  /* The season that leaves fades out over the one that comes, which eases in once it has gone
     (--ttl-after). It is never taken off the page before: what is easing in it would start over. */
  function crossfade(old, fresh) {
    var last = old.parentNode.querySelector('.ttl__season.is-gone');
    if (last) last.remove();
    old.before(fresh);
    fitTexts(fresh);
    if (!old.animate || core.reduceMotion()) {
      arriving(fresh);
      old.remove();
      return;
    }
    var out = core.tokenMs('--dur-fast', 150);
    // Eased out, the old is all but gone two thirds of the way through.
    fresh.style.setProperty('--ttl-after', Math.round(out * 2 / 3) + 'ms');
    arriving(fresh);
    old.style.top = fresh.offsetTop + 'px';
    old.classList.add('is-gone');
    old.setAttribute('aria-hidden', 'true');
    old.inert = true;
    var fade = old.animate([{ opacity: 1 }, { opacity: 0 }], { duration: out, easing: core.token('--ease-out', 'ease-out'), fill: 'forwards' });
    fade.onfinish = fade.oncancel = function () { old.remove(); };
  }

  function numbered(d, n) { return (d.seasons || []).filter(function (s) { return s.number === n; })[0]; }

  /* The season a show opens on by itself. */
  function ownSeason(d) { return d.seasons.filter(function (s) { return s.selected; })[0] || d.seasons[0]; }

  function seasonName(s) { return s.name || 'Season ' + s.number; }

  /* *at*: where the season on show stands, for it to be drawn anew there. *was*: the section on
     show, which stays, with its season's rows, where it shows these episodes. *soon*: as
     episodeList takes it. */
  function episodesSection(d, at, was, soon) {
    var sec = el('section', 'ttl__seasonsec');
    sec.style.marginTop = cur.room ? cur.room + 'px' : '';
    var head = el('div', 'ttl__sec-head');
    head.appendChild(el('h3', 'ttl__sec-title', 'Episodes'));
    sec.appendChild(head);
    var shown = cur.picked && numbered(d, cur.season);
    if (!shown) {
      shown = ownSeason(d);
      cur.season = shown ? shown.number : null;
      cur.picked = null;
      cur.pickedAbout = null;
      cur.chosen = false;
    }
    if (cur.seasonLoading && !numbered(d, cur.seasonLoading.number)) cur.seasonLoading = null;
    var pressed = cur.seasonLoading ? cur.seasonLoading.number : cur.season;
    if (d.seasons.length > 1) {
      var nav = el('div', 'watch-seasons');
      nav.classList.add('watch-row__scroll');
      nav.setAttribute('role', 'toolbar');
      nav.setAttribute('aria-label', 'Seasons');
      nav.addEventListener('keydown', pillKeys);
      d.seasons.forEach(function (s) {
        var pill = button('watch-pill', seasonName(s));
        var on = s.number === pressed;
        pill.classList.toggle('on', on);
        pill.setAttribute('aria-pressed', on ? 'true' : 'false');
        pill.tabIndex = on ? 0 : -1;
        pill.setAttribute('data-season', String(s.number));
        var mark = core.markOf({ mark_kind: 'season', mark_key: s.key });
        if (mark) pill.setAttribute('data-season-mark', mark);
        core.pillWatched(pill, !!s.watched);
        pill.setAttribute('data-ttl-act', 'pill-' + s.number);
        pill.addEventListener('click', function () { pickSeason(s); });
        nav.appendChild(pill);
      });
      var viewport = el('div', 'watch-row__viewport ttl-seasons');
      viewport.appendChild(nav);
      sec.appendChild(viewport);
    }
    var panel = seasonPanel(shown, cur.picked || d.episodes, at, was && was.querySelector('.ttl__season:not(.is-gone)'), soon);
    if (cur.seasonLoading) seasonWaits(panel, true);
    if (was && panel.parentNode === was) {
      was.style.marginTop = sec.style.marginTop;
      toArray(was.children).forEach(function (n) { if (n !== panel) n.remove(); });
      toArray(sec.children).forEach(function (n) { panel.before(n); });
      return was;
    }
    sec.appendChild(panel);
    return sec;
  }

  /* The seasons stand on one line that scrolls. Once it is on the page it gets
     the rows' arrows and fades, and stands where it stood (*at*) or shows the
     picked season. */
  function startSeasonLine(at) {
    var line = body.querySelector('.watch-seasons');
    if (!line) return;
    if (at === null) showPill(line, 'auto');
    else line.scrollLeft = at;
    if (window.MMWatch.rows) window.MMWatch.rows.init(line.parentNode);
  }

  /* The pills are one Tab stop, the pressed one's at first; the arrows, Home and End move the focus
     along them and the stop with it, and Enter or Space picks. */
  function pillKeys(e) {
    var line = e.target.closest('.watch-seasons');
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || !line) return;
    var pills = toArray(line.querySelectorAll('.watch-pill'));
    var i = pills.indexOf(e.target);
    var to = e.key === 'ArrowRight' ? i + 1 : e.key === 'ArrowLeft' ? i - 1
      : e.key === 'Home' ? 0 : e.key === 'End' ? pills.length - 1 : null;
    if (i < 0 || to === null) return;
    e.preventDefault();
    var pill = pills[Math.max(0, Math.min(to, pills.length - 1))];
    pills.forEach(function (p) { p.tabIndex = p === pill ? 0 : -1; });
    pill.focus({ preventScroll: true });
    showPill(line, core.reduceMotion() ? 'auto' : 'smooth', pill);
  }

  /* *pill*: the one to show, the pressed one if not given. */
  function showPill(line, behavior, pill) {
    pill = pill || line.querySelector('[aria-pressed="true"]');
    if (!pill) return;
    var left = pill.offsetLeft - (line.scrollLeft || 0);
    if (left >= 0 && left + pill.offsetWidth <= line.clientWidth) return;
    line.scrollTo({ left: pill.offsetLeft - (line.clientWidth - pill.offsetWidth) / 2, behavior: behavior });
  }

  function markSeason(sec, number) {
    toArray(sec.querySelectorAll('.watch-pill')).forEach(function (p) {
      var on = Number(p.getAttribute('data-season')) === number;
      p.classList.toggle('on', on);
      p.setAttribute('aria-pressed', on ? 'true' : 'false');
      p.tabIndex = on ? 0 : -1;
    });
  }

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
    var sec = body.querySelector('.ttl__seasonsec');
    cur.room = px >= 1 ? px : 0; // a scroll stops at a whole pixel
    if (sec) sec.style.marginTop = cur.room ? cur.room + 'px' : '';
  }

  function takeEpisodes(c, data) {
    c.picked = data.episodes || [];
    c.pickedAbout = { summary: data.summary, year: data.year, words_pending: data.words_pending };
  }

  function takeSeason(c, s, data) {
    c.season = s.number;
    c.chosen = true;
    takeEpisodes(c, data);
    s.key = data.key;
    s.watched = data.watched;
    addressSeason(c);
  }

  /* The address names the season on show, so a reload or Back from the player opens on it. */
  function addressSeason(c) {
    if (c !== cur || hashRef() !== c.ref || !/^show-/.test(c.ref) || hashSeason() === c.season) return;
    address.replace('title', address.url({}, 'title=' + encodeURIComponent(c.ref) + '&season=' + c.season));
  }

  /* Draw season *s* in place of the one on show. *still*: what stays where it stands, the
     season's pill if not given. */
  function showSeason(c, s, data, still) {
    takeSeason(c, s, data);
    c.opened = {};
    var fresh = seasonPanel(s, c.picked);
    var sec = body.querySelector('.ttl__seasonsec');
    // Of the season that leaves, only the rows in sight fade out: all of them would hold the page up.
    var leaving = sec.querySelector('.ttl__season:not(.is-gone) .watch-episodes');
    var inSight = leaving ? rowsNeeded(leaving) : 0;
    while (leaving && leaving.children.length > inSight) leaving.lastElementChild.remove();
    still = still || sec.querySelector('.watch-pill[data-season="' + s.number + '"]') || sec;
    holdStill(function () { return still; }, function () {
      crossfade(sec.querySelector('.ttl__season'), fresh);
      linkSeasons(body.querySelector('.ttl__askseasons'));
    });
    askWords(c);
  }

  /* A season pill swaps the list in place; focus stays on the pill. When the
     season will not load, the one on show stays and offers a retry. The section
     may be drawn again meanwhile, so it is looked up when the reply comes. */
  function pickSeason(s) {
    var c = cur;
    if (!c || (s.number === c.season && !c.seasonLoading)) return;
    var token = { number: s.number };
    c.seasonLoading = token;
    var sec = body.querySelector('.ttl__seasonsec');
    markSeason(sec, s.number);
    showPill(sec.querySelector('.watch-seasons'), core.reduceMotion() ? 'auto' : 'smooth');
    var oldErr = sec.querySelector('.ttl__error');
    if (oldErr) oldErr.remove();
    seasonWaits(sec.querySelector('.ttl__season'), true);
    get(apiUrl(c.ref) + '/season/' + encodeURIComponent(s.number)).then(function (data) {
      if (c !== cur || c.seasonLoading !== token) return;
      c.seasonLoading = null;
      showSeason(c, s, data);
    }).catch(function () {
      if (c !== cur || c.seasonLoading !== token) return;
      c.seasonLoading = null;
      var sec = body.querySelector('.ttl__seasonsec');
      var list = sec.querySelector('.watch-episodes');
      markSeason(sec, c.season);
      seasonWaits(sec.querySelector('.ttl__season'), false);
      var err = el('p', 'ttl__error');
      err.setAttribute('role', 'alert');
      err.appendChild(el('span', '', 'Couldn’t load ' + seasonName(s) + '.'));
      var again = button('ttl__retry', 'Try again');
      again.addEventListener('click', function () {
        var pill = body.querySelector('.ttl__seasonsec .watch-pill[data-season="' + s.number + '"]');
        pickSeason(s);
        if (pill) pill.focus({ preventScroll: true });
      });
      err.appendChild(again);
      list.before(err);
    });
  }

  /* ── Admin facts ── */

  var adminMenu = null;

  function factsCard() {
    var aside = el('aside', 'ttl-facts');
    aside.setAttribute('aria-label', 'Library facts, admins only');
    var eyebrow = el('p', 'ttl-facts__eyebrow');
    eyebrow.appendChild(icon('i-lock'));
    eyebrow.appendChild(document.createTextNode('Admin only'));
    aside.appendChild(eyebrow);
    var dl = el('dl', 'ttl-facts__list');
    return {
      aside: aside,
      dl: dl,
      row: function (label, value, cls, sub) {
        dl.appendChild(el('dt', '', label));
        var dd = el('dd', cls || '', value);
        if (sub) dd.appendChild(el('span', 'ttl-facts__sub', sub));
        dl.appendChild(dd);
        return dd;
      }
    };
  }

  /* The same rows as the facts have, so that nothing below moves when they come: the title says ahead which of them
     take a second line, and whether an evicted film's date it came is kept. */
  function factsToCome(card) {
    var gone = !!cur.data && evictedNow(cur.data);
    var ahead = (cur.data && cur.data.facts_ahead) || { kept: false, watched_by_you: false, added: false, evicted_for: true };
    var why = { 'Last watched': ahead.watched_by_you, Cleanup: !ahead.kept, Evicted: ahead.evicted_for };
    card.aside.setAttribute('aria-busy', 'true');
    // An evicted film's facts have a date it came only while its old row is kept, on disk again or not.
    var added = ahead.added || !(cur.data && cur.data.evicted) ? ['Added'] : [];
    (gone ? ['Size when evicted'].concat(added, ['Last watched', 'Evicted'])
      : ['Size on disk'].concat(added, ['Last watched', 'Cleanup', 'Keep'])).forEach(function (label) {
      var dd = card.row(label, '', 'is-pending');
      dd.appendChild(skel('skel--line ttl-facts__skel'));
      if (!why[label]) return;
      // The words an evicted film's second line will say, as the title has them, laid out unseen so that they wrap as they will.
      var words = label === 'Evicted' && cur.data && cur.data.evicted ? roomFor(cur.data.evicted['for']) : '';
      if (words) {
        var hold = el('span', 'ttl-facts__sub');
        hold.setAttribute('aria-hidden', 'true');
        hold.appendChild(el('span', 'ttl-facts__hold', words));
        dd.appendChild(hold);
      } else dd.appendChild(el('span', 'ttl-facts__sub')).appendChild(skel('skel--line ttl-facts__skel', '120px'));
    });
    card.aside.appendChild(card.dl);
    if (gone || !window.MMWatch.admin) return;
    var foot = el('div', 'ttl-facts__foot');
    foot.appendChild(skel('skel--pill'));
    foot.appendChild(skel('skel--pill'));
    card.aside.appendChild(foot);
  }

  function renderFacts(fresh) {
    var f = cur.facts;
    var pending = !f && !cur.factsError;
    var lead = body.querySelector('.ttl__lead');
    if (!lead) return;
    if (adminMenu) closeAdminMenu(adminMenu.menu.contains(document.activeElement));
    var key = focusKey();
    var old = lead.querySelector('.ttl-facts');
    var card = factsCard();
    var aside = card.aside;
    var dl = card.dl;
    var row = card.row;
    if (pending) factsToCome(card);
    if (f) {
      // For the placeholder of facts asked again, as the title said them ahead.
      if (cur.data) cur.data.facts_ahead = { kept: !!f.keep && f.keep.state !== 'none', watched_by_you: !!f.last_watched_by_you,
        added: !!f.added, evicted_for: !!f.evicted && !!roomFor(f.evicted['for']) };
      // An evicted film is on disk again from Ready, though no scan has seen it yet.
      var gone = cur.factsGone = !!f.evicted && evictedNow(cur.data);
      row(gone ? 'Size when evicted' : 'Size on disk', f.size || '—');
      if (f.added || !f.evicted) row('Added', f.added ? day(f.added) : '—');
      if (f.last_watched) row('Last watched', ago(f.last_watched).replace(/^./, function (c) { return c.toUpperCase(); }), '', lastWatchSub(f));
      else row('Last watched', 'Never', 'is-warning');
      if (gone) row('Evicted', whenEvicted(f.evicted.at), '', roomFor(f.evicted['for']));
      else {
        var cleanup = f.evicted ? { label: 'Stays at least a day', sub: 'downloaded again today' } : f.cleanup;
        if (cleanup) row('Cleanup', cleanup.label, '', cleanup.sub);
        var keep = f.keep || { state: 'none', label: 'Not kept' };
        row('Keep', keep.label, keep.state !== 'none' ? 'is-success' : '');
      }
      aside.appendChild(dl);
    }
    if (cur.factsError) aside.appendChild(factsErrorLine());
    var foot = f && factsFooter(f);
    if (foot) aside.appendChild(foot);
    if (old) {
      // What stands below glides to its place if the box is not as tall as it was.
      var below = followers(lead).filter(function (n) { return n.getClientRects().length; });
      var was = below.map(function (n) { return placeOf(n, true); });
      // So does the box, and in it the rows that were there and its foot, as far as a row come or gone moves them.
      var boxWas = placeOf(old, true);
      var inBox = function (n) {
        var at = placeOf(n, true);
        return { top: at.top - boxWas.top, left: at.left - boxWas.left, height: at.bottom - at.top };
      };
      var rowsWere = {};
      toArray(old.querySelectorAll('dt')).forEach(function (dt) {
        var dd = dt.nextElementSibling;
        rowsWere[dt.textContent] = [inBox(dt), inBox(dd), easedFor(dt), easedFor(dd)];
      });
      var oldFoot = old.querySelector('.ttl-facts__foot');
      var footWas = oldFoot && oldFoot.getClientRects().length ? inBox(oldFoot) : null;
      var eased = easedFor(old);
      old.replaceWith(aside);
      below.forEach(function (n, i) { glide(n, was[i]); });
      glide(aside, boxWas);
      // As the box is seen, its glide's start and all: the rows ride on it.
      var box = placeOf(aside, true);
      var from = function (n, at) {
        glide(n, { top: box.top + at.top, left: box.left + at.left, bottom: box.top + at.top + at.height });
      };
      toArray(dl.querySelectorAll('dt')).forEach(function (dt) {
        var row = rowsWere[dt.textContent];
        if (!row) return;
        from(dt, row[0]);
        from(dt.nextElementSibling, row[1]);
        easeOn(dt, row[2]);
        easeOn(dt.nextElementSibling, row[3]);
      });
      if (footWas && foot) from(foot, footWas);
      easeOn(aside, eased);
    } else lead.appendChild(aside);
    root.classList.add('ttl--admin');
    if (fresh || old) {
      var had = {};
      if (old) toArray(old.querySelectorAll('dt')).forEach(function (dt) { had[dt.textContent] = true; });
      // A value that was shown reads its new words at once, as one that eased in would be blank at first; a row
      // that was not there comes in whole, its label with it.
      var coming = old ? toArray(dl.querySelectorAll('dt')).filter(function (dt) { return !had[dt.textContent]; })
        .reduce(function (all, dt) { return all.concat([dt, dt.nextElementSibling]); }, []) : [aside];
      if (old && foot && !old.querySelector('.ttl-facts__foot')) coming.push(foot);
      coming.forEach(function (n) {
        n.classList.add('is-swapping-in');
        comeClear(n);
      });
    }
    if (key === 'facts-retry' && !cur.factsError) key = 'admin-keep';
    restoreFocus(key);
    handOnDialogs();
  }

  /* How far into easing in *n* (the facts box, or one of its rows) is, in ms, below 0 while it waits to; null when it
     is not easing in. */
  function easedFor(n) {
    var cls = n.classList.contains('fade-in') || n.classList.contains('is-swapping-in');
    var easing = cls && n.getAnimations ? n.getAnimations().filter(function (a) {
      return !!a.animationName && a.playState === 'running';
    })[0] : null;
    return easing ? (easing.currentTime || 0) - (easing.effect ? easing.effect.getTiming().delay : 0) : null;
  }

  /* *n*, drawn in place of one *eased* ms into easing in, goes on from there, not from nothing. */
  function easeOn(n, eased) {
    if (eased === null || eased === undefined) return;
    n.style.animationDelay = -eased + 'ms';
    n.classList.add('fade-in');
  }

  /* What an admin sees in place of the facts, or under ones that may be old. */
  function factsErrorLine() {
    var line = el('p', 'ttl__error ttl-facts__error');
    line.setAttribute('role', 'alert');
    if (cur.factsError === 'unknown') {
      line.appendChild(el('span', '', 'No scan has seen this title yet.'));
      return line;
    }
    line.appendChild(el('span', '', cur.facts ? "Couldn’t load the facts again; these may be old." : "Couldn’t load the library facts."));
    var again = button('ttl__retry', 'Try again');
    again.setAttribute('data-ttl-act', 'facts-retry');
    again.addEventListener('click', function () {
      if (again.getAttribute('aria-disabled') === 'true') return;
      again.setAttribute('aria-disabled', 'true');
      loadFacts(cur);
    });
    line.appendChild(again);
    return line;
  }

  function factsFooter(f) {
    var api = window.MMWatch.admin;
    var actions = f.actions || {};
    if (!api) return null;
    var foot = el('div', 'ttl-facts__foot');
    var kept = !!(f.keep && f.keep.state !== 'none');
    var wrapper = actions.keep_wrapper && Object.assign({}, actions.keep_wrapper, {
      title: actions.keep_wrapper.show_title || cur.title, kept: kept, deletion: !!f.deletion
    });
    if (api.keep && actions.keep_wrapper) {
      var wrap = el('div', 'ttl-facts__keep');
      var trigger = button('btn watch-btn--keep ttl-facts__btn', '', null);
      trigger.setAttribute('data-ttl-act', 'admin-keep');
      trigger.setAttribute('aria-haspopup', 'menu');
      trigger.setAttribute('aria-expanded', 'false');
      trigger.classList.toggle('is-kept', kept);
      if (kept) trigger.appendChild(icon('i-check'));
      trigger.appendChild(document.createTextNode(kept ? 'Kept' : 'Keep'));
      trigger.appendChild(icon('i-chevron-down', 'watch-keep__chev'));
      var menu = el('div', 'ttl-facts__menu');
      menu.setAttribute('role', 'menu');
      menu.setAttribute('aria-label', 'Keep for');
      menu.hidden = true;
      [['7 days', 'Keep 7 days'], ['30 days', 'Keep 30 days'], ['90 days', 'Keep 90 days'], ['forever', 'Keep forever']]
        .forEach(function (opt) {
          var item = button('watch-keep-menu__item', opt[1]);
          item.setAttribute('role', 'menuitem');
          item.setAttribute('tabindex', '-1');
          item.addEventListener('click', function () {
            closeAdminMenu(true);
            api.keep(Object.assign({}, wrapper, { season_id: '' }), opt[0]);
          });
          menu.appendChild(item);
        });
      if (kept && api.removeKeep) {
        var remove = button('watch-keep-menu__item', 'Remove keep');
        remove.setAttribute('role', 'menuitem');
        remove.setAttribute('tabindex', '-1');
        remove.addEventListener('click', function () {
          closeAdminMenu(true);
          // A show's keeps can sit on several seasons and on the show; the dialog's Remove all clears them.
          if (wrapper.is_tv) api.keep(Object.assign({}, wrapper, { season_id: '' }));
          else api.removeKeep(wrapper);
        });
        menu.appendChild(remove);
      }
      trigger.addEventListener('click', function () {
        if (adminMenu) closeAdminMenu(false); else openAdminMenu(trigger, menu);
      });
      wrap.appendChild(trigger);
      wrap.appendChild(menu);
      foot.appendChild(wrap);
    }
    var del = actions.delete;
    var canDelete = del && (del.kind === 'movie' ? api.confirmDelete : api.pickSeasonDelete);
    if (canDelete) {
      var delBtn = button('btn btn--danger ttl-facts__btn', 'Delete', 'i-trash');
      delBtn.setAttribute('data-ttl-act', 'admin-delete');
      if (del.kind !== 'movie') delBtn.setAttribute('aria-haspopup', 'dialog');
      delBtn.addEventListener('click', function () {
        delBtn.focus({ preventScroll: true }); // as Safari does not on a click, for when the dialog closes
        if (del.kind === 'movie') api.confirmDelete(del.id, del.title, { kind: 'movie', size: f.size });
        else api.pickSeasonDelete(del.show_rk, del.title, (actions.keep_wrapper || {}).seasons);
      });
      foot.appendChild(delBtn);
    }
    return foot.children.length ? foot : null;
  }

  /* The admin actions announce what they did; one on this title redraws the
     facts and actions, and a deleted movie closes the overlay (a show whose
     last season went closes once its facts are gone). */
  document.addEventListener('mm:watch-admin', function (e) {
    var d = e.detail || {};
    if (d.phase !== 'done') return;
    if (d.action === 'delete') {
      if (!d.showRk) {
        leftLibrary('movie-' + d.id);
        return;
      }
      // Closed meanwhile, or another title: was it the show's last season?
      if (!isOpen || !cur || cur.ref !== 'show-' + d.showRk) {
        get(apiUrl('show-' + d.showRk)).catch(function (err) {
          if (err && err.status === 404) leftLibrary('show-' + d.showRk);
        });
        return;
      }
    }
    if (!isOpen || !cur || !cur.facts) return;
    var a = cur.facts.actions || {};
    var w = a.keep_wrapper || {};
    var del = a.delete || {};
    var ids = [w.id, del.id].filter(function (x) { return x != null; }).map(String);
    var showRk = w.show_rk || del.show_rk || '';
    var mine = (d.id && ids.indexOf(String(d.id)) >= 0) || (showRk && d.showRk === showRk);
    if (mine) refresh();
  });

  function menuItems(menu) { return toArray(menu.querySelectorAll('[role="menuitem"]')); }

  /* Over the facts, the menu reaches up to the edge between two rows, or above the panel's label,
     so that no row shows cut in half; with no such edge above its own top it opens under the buttons.
     Whichever way fits on the screen wins: under the buttons when its top would be above the screen
     or under the bar, over them when under would run off the screen's foot or past the sheet's end. */
  function placeAdminMenu(menu) {
    menu.style.minHeight = '';
    menu.classList.remove('is-below');
    var panel = menu.closest('.ttl-facts');
    var foot = menu.parentNode.closest('.ttl-facts__foot');
    if (!panel || !foot) return;
    var at = foot.getBoundingClientRect();
    var bottom = at.top - 8;
    var top = bottom - menu.offsetHeight;
    var edge = null;
    toArray(panel.querySelectorAll('.ttl-facts__eyebrow, .ttl-facts__list > dt')).forEach(function (row) {
      var rowTop = row.getBoundingClientRect().top - 4;
      if (rowTop <= top && (edge === null || rowTop > edge)) edge = rowTop;
    });
    var view = root.getBoundingClientRect();
    var viewTop = view.top + (parseFloat(getComputedStyle(root).scrollPaddingTop) || 0);
    var viewBottom = Math.min(view.bottom, window.innerHeight);
    var belowEnd = at.bottom + 8 + menu.offsetHeight;
    var upFits = (edge === null ? top : edge) >= viewTop;
    var belowFits = belowEnd <= viewBottom;
    var sheet = menu.closest('.ttl__sheet');
    var reachable = !sheet || belowEnd <= sheet.getBoundingClientRect().bottom;
    var below = edge === null ? belowFits || (!upFits && reachable) : !upFits && belowFits;
    if (below) menu.classList.add('is-below');
    else if (edge !== null) menu.style.minHeight = (bottom - edge) + 'px';
  }

  function openAdminMenu(trigger, menu) {
    adminMenu = { trigger: trigger, menu: menu };
    menu.hidden = false;
    trigger.setAttribute('aria-expanded', 'true');
    // Pressed by a key, it may have been scrolled off the screen; at once, as the menu is placed by
    // where it then stands.
    trigger.scrollIntoView({ block: 'nearest', behavior: 'instant' });
    placeAdminMenu(menu);
    void menu.offsetWidth; // start the entrance from the closed look
    menu.classList.add('is-open');
    menu.scrollIntoView({ block: 'nearest', behavior: core.reduceMotion() ? 'auto' : 'smooth' });
    var first = menuItems(menu)[0];
    if (first) first.focus({ preventScroll: true });
  }

  function closeAdminMenu(refocus) {
    if (!adminMenu) return;
    var m = adminMenu;
    adminMenu = null;
    m.menu.classList.remove('is-open');
    m.menu.hidden = true;
    m.trigger.setAttribute('aria-expanded', 'false');
    if (refocus && document.body.contains(m.trigger)) m.trigger.focus({ preventScroll: true });
  }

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
      if (adminMenu) closeAdminMenu(true);
      else if (cast.dismiss()) return;
      else if (trailerOn()) leaveTrailer();
      else requestClose();
      return;
    }
    if (adminMenu && adminMenu.menu.contains(target)) {
      var items = menuItems(adminMenu.menu);
      var i = items.indexOf(target);
      if (e.key === 'ArrowDown') items[(i + 1) % items.length].focus();
      else if (e.key === 'ArrowUp') items[(i - 1 + items.length) % items.length].focus();
      else if (e.key === 'Home') items[0].focus();
      else if (e.key === 'End') items[items.length - 1].focus();
      else if (e.key === 'Tab') { closeAdminMenu(true); return; }
      else return;
      e.preventDefault();
      return;
    }
  });

  document.addEventListener('focusin', function (e) {
    if (!isOpen || root.contains(e.target) || allowedOutside(e.target)) return;
    titleEl.focus({ preventScroll: true });
  });

  root.addEventListener('click', function () { if (cur && cur.data) cur.pressed = true; }, true);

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
    if (adminMenu && !adminMenu.menu.contains(t) && !adminMenu.trigger.contains(t)) closeAdminMenu(false);
    var toggle = t.closest && t.closest('[data-mark-toggle]');
    if (toggle) toggle.focus({ preventScroll: true }); // Safari leaves a pressed button without it
    if (t.closest && t.closest('[data-ttl-close]')) {
      e.preventDefault();
      if (trailerOn()) leaveTrailer();
      // The rest of a double click that closed the trailer leaves the title.
      else if (!(e.detail > 1) || Date.now() - trailerLeftAt > DOUBLE_CLICK_MS) requestClose();
    }
  });

  /* The rest of a double click on Close, which would press what is under it. */
  document.addEventListener('click', function (e) {
    if (isOpen || !(e.detail > 1) || Date.now() - closedAt > DOUBLE_CLICK_MS) return;
    e.preventDefault();
    e.stopPropagation();
  }, true);

  /* A toast goes with the press of its button, and would take the focus too. After the
     Undo of a Keep it goes to the Keep button once that is back. */
  document.addEventListener('click', function (e) {
    if (!isOpen || !e.target.closest || !e.target.closest('.ui-toast__action')) return;
    var active = document.activeElement;
    // The action has moved it already; from behind the overlay it only came back to the title.
    if (active !== titleEl && root.contains(active)) return;
    var to = byAct('admin-keep') || root.querySelector('[data-ttl-part="actions"] > *') || titleEl;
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
    // A person's own pick opened is part of what their taste portrait is made from.
    var pick = /^pick-(\d{1,12})$/.exec(card.getAttribute('data-pick-ref') || '');
    if (pick && window.MM && MM.api) MM.api.post('/api/watch/picks/' + pick[1] + '/opened').catch(function () {});
    var season = /(?:[?&]season=|^\/show\/[^/?#]+\/season-)([0-9]{1,4})(?:[&?#]|$)/.exec(card.getAttribute('href') || '');
    open(card.getAttribute('data-title-ref'), { origin: card, title: cardTitle(card), kind: card.getAttribute('data-kind'), pick: card.getAttribute('data-pick-ref'),
      why: card.getAttribute('data-ai-why'), season: season ? Number(season[1]) : undefined, atEpisodes: card.getAttribute('data-title-at') === 'episodes', push: true });
  }

  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var card = cardPressed(e.target);
    if (!card) return;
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
    if (card) openCard(card);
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
